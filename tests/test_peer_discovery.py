"""Each worker reads only the boards of employers it owns; a silent peer's boards come back."""
import time

from hireme import discovery, peer
from tests.test_peer import company_owned_by, exchange, pair  # noqa: F401 (fixture)


def board_job(store, company, board):
    url = f'https://job-boards.greenhouse.io/{board}/jobs/1'
    store.upsert_job({'id': url, 'url': url, 'host': 'job-boards.greenhouse.io', 'company': company,
                      'title': 'Software Engineer Intern', 'location': 'Remote', 'description': 'x', 'source': 'gh:' + board})


def test_boards_of_peer_owned_employers_are_left_to_the_peer(pair, monkeypatch):
    alpha, beta, box = pair
    mine, theirs = company_owned_by('alpha'), company_owned_by('beta')
    board_job(alpha, mine, 'mineboard'); board_job(alpha, theirs, 'theirboard')
    assert discovery.peer_boards(alpha) == set()  # the peer has not published yet: read everything
    exchange(beta, box); exchange(alpha, box)
    assert discovery.peer_boards(alpha) == {('gh', 'theirboard')}
    later = time.time() + 13 * 3600
    monkeypatch.setattr(peer.time, 'time', lambda: later)
    assert discovery.peer_boards(alpha) == set()  # silent peer: take its boards back


def test_mixed_and_unknown_boards_stay_with_every_worker(pair):
    alpha, beta, box = pair
    board_job(alpha, company_owned_by('beta'), 'shared')
    url = 'https://job-boards.greenhouse.io/shared/jobs/2'
    alpha.upsert_job({'id': url, 'url': url, 'host': 'job-boards.greenhouse.io', 'company': company_owned_by('alpha'),
                      'title': 'Intern', 'location': 'Remote', 'description': 'x', 'source': 'gh:shared'})
    exchange(beta, box); exchange(alpha, box)
    assert discovery.peer_boards(alpha) == set()


def test_sweep_skips_peer_boards(pair, monkeypatch, tmp_path):
    alpha, beta, box = pair
    board_job(alpha, company_owned_by('beta'), 'theirboard')
    board_job(alpha, company_owned_by('alpha'), 'mineboard')
    exchange(beta, box); exchange(alpha, box)
    probed = []
    monkeypatch.setattr(discovery, 'board_sources', lambda *a, **k: [('gh', 'theirboard'), ('gh', 'mineboard'), ('gh', 'fresh')])
    monkeypatch.setattr(discovery, 'probe', lambda net, ats, slug: probed.append(slug) or [])
    discovery.sweep_boards(alpha, tmp_path, deadline_seconds=30)
    assert sorted(probed) == ['fresh', 'mineboard']


def test_disabled_coordination_reads_every_board(store):
    board_job(store, 'Acme', 'acme')
    assert discovery.peer_boards(store) == set()


def test_prepare_cli_refills_peer_crowded_screening_window(pair, monkeypatch, capsys):
    import json
    from hireme import cli
    from tests.test_peer import applied, posting

    local, other, mailbox = pair
    mine, theirs = company_owned_by('alpha'), company_owned_by('beta')
    # The top 192 stale feed rows used to fill the entire screening window.
    with local.transaction():
        for number in range(192):
            job = posting(local, theirs, suffix=str(number))
            local.db.execute('UPDATE jobs SET score=1000 WHERE id=?', (job['id'],))
        for number in range(6):
            job = posting(local, mine, title=f'Software Engineer Intern Summer 2027 Team {number}')
            local.upsert_job({**job, 'description': 'Build Python and TypeScript software.'})
        claimed = posting(local, mine, title='Software Engineer Intern Summer 2027 Other')
    applied(other, posting(other, mine, title=claimed['title']), state='unknown')
    exchange(other, mailbox)
    exchange(local, mailbox)

    class FixtureBrowser:
        def __init__(self, store): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def apply(self, job, live):
            assert not live and job['company'] == mine and job['id'] != claimed['id']
            return 'prepared'

    monkeypatch.setattr('hireme.platform_browser.ConnectedBrowser', FixtureBrowser)
    cli.main(['--data-dir', str(local.root), 'run', '--prepare-only', '--no-discovery',
              '--max-attempts', '6', '--limit', '6'])
    result = json.loads(capsys.readouterr().out)
    assert result['eligible'] == result['attempts'] == result['prepared'] == 6, json.dumps(result)
    assert result['confirmed'] == 0
    assert result['by_ats'] == {'discovered': {}, 'eligible': {'ashby': 6},
                                'attempted': {'ashby': 6}, 'confirmed': {}}
    assert result['screening_skips'] == {'peer_owned': 192, 'peer_applied': 1}
    assert result['screening_deferred'] == 0


def test_peer_exclusions_refill_rotating_holds_and_advance_the_cursor(pair):
    from collections import Counter
    from hireme.worker import SCREENING_QUERY, _application_ids

    local, other, mailbox = pair
    exchange(other, mailbox)
    exchange(local, mailbox)
    mine, theirs = company_owned_by('alpha'), company_owned_by('beta')
    for n, company in enumerate([theirs] * 6 + [mine] * 8):
        jid = f'held-{n:02}'
        url = f'https://jobs.lever.co/{company}/{n}'
        local.upsert_job({'id': jid, 'url': url, 'host': 'jobs.lever.co', 'company': company,
                          'title': 'Engineering Intern', 'location': 'Remote', 'description': 'Summer', 'source': 'test'})
        local.db.execute("UPDATE jobs SET status='blocked' WHERE id=?", (jid,))
    skips = Counter()
    options = dict(budget=4, peer_filter=peer.screening_filter(local, local.settings()), peer_skips=skips)
    first, _, deferred, cursor = _application_ids(local, SCREENING_QUERY, (), [], **options)
    assert first == ['held-06', 'held-07', 'held-08', 'held-09']
    assert deferred == 4 and skips == {'peer_owned': 6}
    local.event('screening_backlog_cursor', 'worker', cursor)
    second, _, _, _ = _application_ids(local, SCREENING_QUERY, (), [], **options)
    assert second == ['held-10', 'held-11', 'held-12', 'held-13']


def test_peer_saturated_new_prefix_resumes_at_next_ranked_posting(pair):
    from collections import Counter
    from hireme.worker import SCREENING_QUERY, _application_ids
    from tests.test_peer import posting

    local, other, mailbox = pair
    exchange(other, mailbox)
    exchange(local, mailbox)
    mine, theirs = company_owned_by('alpha'), company_owned_by('beta')
    expected = []
    for n in range(20):
        job = posting(local, theirs if n < 16 else mine, suffix=str(n))
        local.db.execute('UPDATE jobs SET score=? WHERE id=?', (100-n, job['id']))
        if n >= 16: expected.append(job['id'])
    options = dict(budget=4, peer_filter=peer.screening_filter(local, local.settings()), peer_skips=Counter())
    first, _, deferred, cursor = _application_ids(local, SCREENING_QUERY, (), [], **options)
    assert first == [] and deferred == 4 and cursor
    local.event('screening_backlog_cursor', 'worker', cursor)
    second, _, _, _ = _application_ids(local, SCREENING_QUERY, (), [], **options)
    assert second == expected


def test_board_owner_keeps_reading_when_the_label_would_be_left_to_a_peer(pair):
    alpha,beta,box=pair
    board_job(alpha,company_owned_by('beta'),company_owned_by('alpha'))
    exchange(beta,box)
    exchange(alpha,box)
    assert discovery.peer_boards(alpha)==set()

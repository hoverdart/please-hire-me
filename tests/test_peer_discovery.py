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

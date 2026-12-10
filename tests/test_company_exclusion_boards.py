import json

import pytest

from hireme import cli, discovery
from hireme.company_controls import allow_company, skip_company
from hireme.company_exclusions import excluded
from hireme.util import Blocked


BOARDS = ('smartsheet', 'smartsheetjobads', 'smartsheetur')
SETTINGS = {'company_aliases': {board: 'Smartsheet' for board in BOARDS},
            'skip_companies': ['Smartsheet']}


def board_posting(job, board, embedded):
    path = f'embed/job_app?token=9071&for={board}' if embedded else f'{board}/jobs/9072'
    return discovery.posting(f'https://boards.greenhouse.io/{path}', 'Campus Recruiting',
                             job['title'], job['location'], 'test', job['description'])


def test_exclusion_through_discovery_and_prepare_cli(store, job, monkeypatch, capsys):
    store.update_settings(SETTINGS)
    rows = [board_posting(job, board, embedded) for board in BOARDS for embedded in (False, True)]
    monkeypatch.setattr(discovery, 'board_sources', lambda *a, **kw: [('gh', 'fixture')])
    monkeypatch.setattr(discovery, 'probe', lambda *a: rows)
    cli.main(['--data-dir', str(store.root), 'discover', '--source', 'delta', '--ats', 'gh'])
    capsys.readouterr()
    holds = dict(store.db.execute('SELECT job_id,reason FROM job_holds'))
    assert holds == {row['id']: 'company_blocked' for row in rows}
    monkeypatch.setattr('hireme.platform_browser.ConnectedBrowser',
                        lambda *a: pytest.fail('An excluded listing reached the browser'))
    selected = [part for row in rows for part in ('--job-id', row['id'])]
    cli.main(['--data-dir', str(store.root), 'run', '--no-discovery', '--prepare-only', *selected])
    result = json.loads(capsys.readouterr().out)
    assert result['eligible'] == result['attempts'] == result['confirmed'] == 0
    assert not store.db.execute('SELECT 1 FROM applications').fetchone()


@pytest.mark.parametrize('board', BOARDS)
@pytest.mark.parametrize('embedded', [False, True])
def test_new_exclusion_blocks_existing_prepared_reservation(store, job, package, board, embedded):
    row = board_posting(job, board, embedded)
    store.upsert_job(row)
    aid = store.prepare(row, {**package, 'job_id': row['id'], 'url': row['url']})
    store.update_settings(SETTINGS)
    with pytest.raises(Blocked, match='company_blocked'):
        store.begin_submit(aid)
    with pytest.raises(Blocked, match='company_blocked'):
        store._check_budget(row, store.settings())
    state = store.db.execute('SELECT state,attempted FROM applications WHERE id=?', (aid,)).fetchone()
    assert tuple(state) == ('prepared', None)
    assert not store.db.execute("SELECT 1 FROM events WHERE kind='submit_intent'").fetchone()


@pytest.mark.parametrize('url', [
    'https://job-boards.greenhouse.io/smartsheetjobadspartner/jobs/9072',
    'https://job-boards.greenhouse.io/smartsheet-ur/jobs/9072',
    'https://job-boards.greenhouse.io/other/jobs/9072?for=smartsheetjobads',
    'https://job-boards.greenhouse.io/embed/job_app?for=other&token=9071&for=smartsheetur',
    'https://job-boards.greenhouse.io.example.invalid/smartsheetjobads/jobs/9072',
    'https://job-boards.eu.greenhouse.io/smartsheetjobads/jobs/9072',
])
def test_unrelated_or_ambiguous_link_does_not_bind_an_employer(store, job, url):
    settings = store.update_settings(SETTINGS)
    assert not excluded({**job, 'company': 'Smartsheet Integration Partners', 'url': url}, settings)


def test_dashboard_exclusion_is_reversible_across_verified_board_names(store, job):
    store.update_settings({'company_aliases': SETTINGS['company_aliases'], 'skip_companies': ['Elsewhere']})
    first, second = (board_posting(job, board, True) for board in BOARDS[1:])
    for row in (first, second):
        store.upsert_job(row)
    skip_company(store, first['id'])
    assert store.settings()['skip_companies'] == ['Elsewhere', 'Smartsheet']
    assert {row[0] for row in store.db.execute("SELECT id FROM jobs WHERE reason='company_blocked'")} == {first['id'],second['id']}
    assert allow_company(store, second['id'])['removed'] == 1
    assert store.settings()['skip_companies'] == ['Elsewhere']

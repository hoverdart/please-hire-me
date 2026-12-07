"""Employer boards linked from Hacker News "Who is hiring?" posts join the board sweep."""
from hireme import discovery
from hireme.util import Blocked

THREAD = {'children': [
    {'text': 'Fixture Labs | Remote | Apply: <a href="https:&#x2F;&#x2F;jobs.ashbyhq.com&#x2F;fixturelabs">jobs.ashbyhq.com/fixturelabs</a>'},
    {'text': 'Quiet Data | NYC | https://job-boards.greenhouse.io/quietdata/jobs/123 and https://jobs.lever.co/quiet-data'},
    {'text': 'Embed only: https://boards.greenhouse.io/embed/job_app?for=x'},
    {'text': None},
]}


class Net:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def json(self, url, data=None, retry=True):
        self.calls.append(url)
        if self.fail:
            raise Blocked('network_error')
        if 'search_by_date' in url:
            return {'hits': [{'title': 'Ask HN: Who wants to be hired? (December 2026)', 'objectID': '1'},
                             {'title': 'Ask HN: Who is hiring? (December 2026)', 'objectID': '900'}]}
        return THREAD


def test_links_become_board_slugs():
    assert discovery.hn_board_links(THREAD['children'][0]['text']) == {('ash', 'fixturelabs')}
    assert discovery.hn_board_links(THREAD['children'][1]['text']) == {('gh', 'quietdata'), ('lv', 'quiet-data')}
    assert discovery.hn_board_links(THREAD['children'][2]['text']) == set()


def test_sweep_records_boards_twice_a_day_and_feeds_board_sources(store, tmp_path):
    net = Net()
    assert discovery.sweep_hn_boards(store, net) == 3
    assert net.calls[1].endswith('/items/900')
    assert discovery.sweep_hn_boards(store, net) == 0 and len(net.calls) == 2  # not due again yet
    (tmp_path / 'data').mkdir()
    sources = set(discovery.board_sources(tmp_path, store=store))
    assert {('ash', 'fixturelabs'), ('gh', 'quietdata'), ('lv', 'quiet-data')} <= sources


def test_a_failed_read_keeps_earlier_boards_and_retries_later(store):
    discovery.sweep_hn_boards(store, Net())
    store.db.execute("UPDATE sources SET payload=json_set(payload,'$.next_check',0) WHERE id=?", (discovery.HN_BOARDS,))
    discovery.sweep_hn_boards(store, Net(fail=True))
    row = store.db.execute('SELECT status, payload FROM sources WHERE id=?', (discovery.HN_BOARDS,)).fetchone()
    import json
    assert row[0] == 'error' and len(json.loads(row[1])['boards']) == 3

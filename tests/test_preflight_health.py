import json
from pathlib import Path

import pytest
from hireme.health import check_health
from hireme.util import Blocked
from hireme.worker import cycle


@pytest.mark.parametrize('reason,enabled', [
    ('provider_unavailable', True), ('provider_unavailable', False),
    ('gmail_reconnect_required', True), ('rollout_stale', True),
])
def test_preflight_blocks_are_visible_without_opening_a_browser(store, monkeypatch, reason, enabled):
    store.update_settings({'rollout_stage':'restricted','live_enabled':True,'gmail_reports':enabled})
    def unavailable(*a,**kw):
        raise Blocked(reason, 'private login details')
    monkeypatch.setattr('hireme.rollout.check', unavailable)
    monkeypatch.setattr('hireme.reports.flush_reports',lambda s: None)
    for _ in range(2):
        with pytest.raises(Blocked,match=reason):
            cycle(store,Path('.'),browser_factory=lambda *_: pytest.fail('browser opened'))
    runs=list(store.db.execute('SELECT * FROM runs'))
    assert len(runs)==2
    for run in runs:
        assert run['status']=='blocked' and run['submitted']==0 and run['finished']
        assert 'private login details' not in run['detail']
        assert json.loads(run['detail'])['attempts']==0
    health=check_health(store.root,services=False,verify_login=False)
    assert health['latest_run']['reason']==reason and reason in health['failures']
    reports=list(store.db.execute('SELECT * FROM report_outbox'))
    if reason=='provider_unavailable' and enabled:
        assert [r['state'] for r in reports]==['pending','suppressed']
        assert 'model connection' in reports[0]['subject'] and 'before screening' in reports[0]['body']
        assert 'private login details' not in reports[0]['body']
    else:
        assert not reports
    assert not store.db.execute('SELECT 1 FROM applications').fetchone()

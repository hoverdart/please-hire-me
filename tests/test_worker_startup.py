"""A busy SQLite journal at startup should not lose the next scheduled run."""
import sqlite3

import pytest

from hireme import cli


def test_worker_can_start_after_sqlite_lock_clears(tmp_path, monkeypatch):
    path = tmp_path / 'ledger.sqlite3'
    locker = sqlite3.connect(path)
    locker.execute('BEGIN EXCLUSIVE')
    connect = sqlite3.connect
    handles = []

    def fast_connection(path, **kwargs):
        db = connect(path, **{**kwargs, 'timeout': 0})
        handles.append(db)
        return db

    monkeypatch.setattr(sqlite3, 'connect', fast_connection)
    monkeypatch.setattr(cli.time, 'sleep', lambda seconds: locker.rollback())
    try:
        store = cli._open_store(tmp_path, 'run')
        try:
            assert len(handles) == 2
            with pytest.raises(sqlite3.ProgrammingError):
                handles[0].execute('SELECT 1')
            assert store.db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
            assert not store.db.execute('SELECT 1 FROM applications').fetchone()
        finally:
            store.close()
    finally:
        locker.close()


@pytest.mark.parametrize('command,code,count', [
    ('run', sqlite3.SQLITE_BUSY, 3),
    ('run', sqlite3.SQLITE_BUSY_RECOVERY, 3),
    ('run', sqlite3.SQLITE_IOERR, 1),
    ('dashboard', sqlite3.SQLITE_BUSY, 1),
])
def test_startup_retry_only_for_bounded_worker_open(monkeypatch, tmp_path, command, code, count):
    calls = []
    def busy(path):
        calls.append(path)
        error = sqlite3.OperationalError('busy')
        error.sqlite_errorcode = code
        raise error
    monkeypatch.setattr(cli, 'Store', busy)
    monkeypatch.setattr(cli.time, 'sleep', lambda seconds: None)
    with pytest.raises(sqlite3.OperationalError):
        cli._open_store(tmp_path, command)
    assert calls == [tmp_path] * count


def test_never_sent_is_not_an_employer_rejection(store, job, package):
    aid = store.prepare(job, package)
    store.begin_submit(aid)
    store.event('native_submission_not_dispatched', aid, {'platform': 'lever'})
    store.finish(aid, 'not_submitted')
    row = store.db.execute('SELECT status,reason FROM jobs WHERE id=?', (job['id'],)).fetchone()
    assert row['status'] == 'not_submitted'
    assert 'reject' not in row['reason'].lower()
    assert not store.db.execute('SELECT 1 FROM retry_authorizations').fetchone()

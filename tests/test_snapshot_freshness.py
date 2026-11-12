"""Only successful reads publish; consumers keep using the last result regardless of age."""

import json

import pytest

import seu_reserve.app as app
from seu_reserve.app import Settings
from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
from test_app import (FakePoller, School, execute, interrupted, moment, native_activity,
                      seed_opening_selection)


@pytest.mark.parametrize('age', [0.0, 2.0, 2.001, 300.0])
def test_fast_opening_uses_the_last_success_regardless_of_age(
        tmp_path, monkeypatch, age):
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    seed_opening_selection(tmp_path, start='2026-10-18T12:00:00+08:00')
    rows = [native_activity(SFKSYY=1)]
    FakePoller.instances.clear()
    FakePoller.next_rows = [dict(row) for row in rows]
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.at_offset = -age
    FakePoller.on_timeout = None
    school = School()
    school.activities = [dict(row) for row in rows]
    now = moment('2026-10-18 12:00:00').timestamp()
    assert execute(school, tmp_path, background_poller=True, clock=lambda: now,
                   sleep=interrupted,
                   settings=Settings(state_dir=tmp_path, prewarm=False,
                                     captcha_prefetch=False)) == 130
    assert school.submitted == ['one']
    assert not any(url.endswith('queryActivityList.do') for _, url, _ in school.requests)


def test_slow_success_is_fresh_on_completion_and_failure_keeps_its_age():
    now = [100.0]

    def query():
        now[0] += 1.5
        if now[0] > 102:
            raise RemoteError('network_timeout')
        return [{'WID': 'one'}]

    reader = ActivityPoller(query, interval=.1, clock=lambda: now[0])
    assert reader.poll_once()
    success = reader.snapshot()
    assert success is not None
    assert success.at == 101.5 and success.started == 100.0 and success.seconds == 1.5
    assert now[0] - success.at == 0
    # A failed attempt publishes nothing: the previous success (and its age) is preserved.
    assert not reader.poll_once()
    failed = reader.snapshot()
    assert failed is not None
    assert failed.at == success.at and failed.rows == success.rows
    assert reader.polls == 2


def test_using_old_results_does_not_report_query_recovery_or_repeat_errors(tmp_path, monkeypatch):
    class FailedAfterSuccess(FakePoller):
        def snapshot_for_scan(self):
            # A real poller retains one publication version throughout an outage.
            if self.on_error is not None:
                self.on_error(RemoteError('network_timeout'))
            return self._snapshot, 1

    row = native_activity(YYRS=1, HDZRS=1)
    for key, value in dict(instances=[], next_rows=[row], rows_override=None,
                           next_error=None, persistent_error=None, withhold=False,
                           at_offset=0, publish_on_start=True, on_timeout=None).items():
        monkeypatch.setattr(FakePoller, key, value)
    monkeypatch.setattr(app, 'ActivityPoller', FailedAfterSuccess)
    school = School()
    school.activities = [row]
    start = moment('2026-10-18 12:00:00').timestamp()
    now, waits = [start], []

    def wait(seconds):
        waits.append(seconds)
        now[0] += 60
        if len(waits) == 8:
            raise KeyboardInterrupt

    assert execute(school, tmp_path, background_poller=True, clock=lambda: now[0],
                   sleep=wait, settings=Settings(state_dir=tmp_path, prewarm=False,
                                                captcha_prefetch=False)) == 130
    saved = json.loads((tmp_path / 'task.json').read_text())
    errors = [row for row in saved['run_log']
              if row['kind'] == 'request_error' and row.get('endpoint') == 'queryActivityList.do']
    assert len(errors) == 1
    assert saved['query_failure_since'] == start
    assert 'event=query_failure' in (tmp_path / 'events.log').read_text()

"""Snapshot freshness rules: only successful reads publish, age is judged by the reader policy."""

import pytest

import seu_reserve.app as app
from seu_reserve.app import Settings
from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
from test_app import (FakePoller, School, execute, interrupted, moment, native_activity,
                      seed_opening_selection)


@pytest.mark.parametrize(('age', 'allowed'), [
    (0.0, True),
    (1.0, True),
    (2.0, True),
    (2.001, False),
])
def test_fast_opening_uses_the_last_success_within_the_reader_timeout(
        tmp_path, monkeypatch, age, allowed):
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
    assert school.submitted == (['one'] if allowed else [])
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

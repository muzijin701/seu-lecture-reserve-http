"""Opening recovery: reader failures stay local and never become main-thread queries."""
import pytest
import requests

import seu_reserve.app as app
from seu_reserve.app import Settings
from seu_reserve.client import RemoteError
from test_app import (FakeHistoryPoller, FakePoller, School, execute, interrupted, moment,
                      native_activity, seed_opening_selection, saved_task)


@pytest.fixture
def opening(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:00:00').timestamp()
    now = [start]
    seed_opening_selection(tmp_path, start='2026-10-18T12:00:04+08:00')
    row = native_activity(opens='2026-10-18 12:00:04')
    row.update(YYRS=0, HDZRS=10)
    FakePoller.instances.clear()
    FakePoller.next_rows = [row]
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.persistent_error = None
    FakePoller.at_offset = 0.0
    FakePoller.withhold = False
    FakePoller.on_timeout = None
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    FakeHistoryPoller.starts = 0
    FakeHistoryPoller.events = []
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeHistoryPoller)
    monkeypatch.setattr(app.random, 'uniform', lambda low, high: (low + high) / 2)
    school = School()
    school.activities = [row]
    waits = []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(0, seconds)
        if school.submitted or now[0] >= start + 10:
            raise KeyboardInterrupt

    return start, now, school, wait


def test_busy_reader_is_not_bypassed_by_a_main_thread_query(opening, tmp_path):
    start, now, school, wait = opening
    FakePoller.withhold = True

    def wait_and_release(seconds):
        if now[0] >= start + .3:
            FakePoller.withhold = False
        wait(seconds)

    try:
        assert execute(school, tmp_path, clock=lambda: now[0], sleep=wait_and_release,
                       background_poller=True, settings=Settings(
                           state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    finally:
        FakePoller.withhold = False
    assert not any(url.endswith('queryActivityList.do') for _, url, _ in school.requests)
    assert school.submitted == ['one']


def test_busy_history_reader_never_triggers_a_main_thread_query(opening, tmp_path):
    start, now, school, wait = opening

    class BusyHistory(FakeHistoryPoller):
        def snapshot(self):
            return None if now[0] < start + .3 else super().snapshot()

    app.new_history_poller = BusyHistory
    try:
        assert execute(school, tmp_path, clock=lambda: now[0], sleep=wait,
                       background_poller=True, settings=Settings(
                           state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    finally:
        app.new_history_poller = FakeHistoryPoller
    assert not any(url.endswith('queryMyActivityList.do') for _, url, _ in school.requests)
    assert school.submitted == ['one']


def test_reader_error_keeps_both_owners_alive(opening, tmp_path):
    start, now, school, wait = opening
    # The first list poll fails; the reader keeps running and the failure is only reported.
    FakePoller.next_error = requests.Timeout('constructed failure')
    assert execute(school, tmp_path, clock=lambda: now[0], sleep=wait,
                   background_poller=True, settings=Settings(
                       state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    saved = saved_task(tmp_path)
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert any(entry.get('endpoint') == 'queryActivityList.do' for entry in errors)
    assert FakeHistoryPoller.starts == 1
    assert len(FakePoller.instances) == 1
    assert FakeHistoryPoller.events.count('history_stop') == 1  # final cleanup only
    assert not school.submitted
    # A failed reader never makes the main thread issue its own list/history query.
    assert not any(url.endswith(('queryActivityList.do', 'queryMyActivityList.do'))
                   for _, url, _ in school.requests)


def test_failed_history_refresh_keeps_the_list_owner_and_never_reads_synchronously(
        opening, tmp_path):
    start, now, school, wait = opening
    FakeHistoryPoller.error = RemoteError('network_timeout')
    assert execute(school, tmp_path, clock=lambda: now[0], sleep=wait,
                   background_poller=True, settings=Settings(
                       state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    assert not school.submitted
    assert not any(url.endswith('queryMyActivityList.do') for _, url, _ in school.requests)
    assert len(FakePoller.instances) == 1
    saved = saved_task(tmp_path)
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert any(entry.get('endpoint') == 'queryMyActivityList.do' for entry in errors)


def test_an_old_snapshot_can_still_be_used_for_a_submission(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    seed_opening_selection(tmp_path, start='2026-10-18T12:00:30+08:00')
    FakePoller.instances.clear()
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.next_rows = [native_activity(opens='2026-10-18 12:00:30', SFKSYY=1)]
    FakePoller.at_offset = -2.5
    school = School()
    school.activities = list(FakePoller.next_rows)
    now = [moment('2026-10-18 12:00:10').timestamp()]
    assert execute(school, tmp_path, clock=lambda: now[0], sleep=interrupted,
                   background_poller=True, settings=Settings(
                       state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    assert school.submitted == ['one']
    assert not any(url.endswith('queryActivityList.do') for _, url, _ in school.requests)

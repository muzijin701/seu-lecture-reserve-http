"""Opening schedules, preparation events, keepalive/budget policies, client rounds, and recovery."""

import json
import threading
import time
import math
from datetime import datetime
from urllib.parse import urlsplit
from unittest.mock import patch

import pytest
import requests

import seu_reserve.app as app
from seu_reserve.client import AuthenticationExpired, BusinessRejected, Client, RemoteError
from seu_reserve.poller import ActivityPoller, EVENT_ATTEMPTS
from seu_reserve.runtime import CaptchaSupply, PreparedCaptcha
from seu_reserve.model import SHANGHAI
from seu_reserve.client import AuthenticationExpired, RemoteError
from seu_reserve.state import Task
from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
from seu_reserve.app import Settings

from fakes import FakeMyActivitiesPoller, FakePoller, School, diagnostics_rows, execute, install_reader_sessions, interrupted, lecture, moment, native_activity, run_constructed_opening, saved_task, seed_opening_selection

def wait_for(predicate):
    deadline = time.monotonic() + 1
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.002)
    assert predicate()

def test_head_prewarm_accepts_an_empty_200_without_parsing_json():
    class HeadOnly:
        def request(self, method, url, **kwargs):
            assert method == 'HEAD' and url.endswith('queryActivityList.do')
            response = requests.Response()
            response.status_code = 200
            response._content = b''
            return response

    client = Client(HeadOnly(), {}, lambda _: '', lambda _: None)
    assert client.business('queryActivityList.do', method='HEAD') == {}

def test_head_prewarm_does_not_replace_the_last_business_response():
    records = []

    class HeadOnly:
        def request(self, method, url, **kwargs):
            response = requests.Response()
            response.status_code = 200
            response._content = b''
            return response

    client = Client(HeadOnly(), {}, lambda _: '', lambda _: None,
                    diagnostic=lambda event, **fields: records.append((event, fields)))
    assert client.business('queryActivityList.do', method='HEAD') == {}
    assert not any(event == 'school_response' for event, _ in records)

def test_main_prewarm_retries_head_at_most_three_times_per_event(tmp_path, monkeypatch):
    class FailedWarm(School):
        heads = 0
        budgets = []

        def request(self, method, url, **kwargs):
            if method == 'HEAD':
                self.heads += 1
                self.budgets.append(kwargs['timeout'])
                raise requests.Timeout('constructed warm failure')
            return super().request(method, url, **kwargs)

    school = FailedWarm()
    result, _ = run_constructed_opening(school, tmp_path, monkeypatch, stop_after=12)
    assert result == 130 and school.heads == 3
    assert len(school.budgets) == 3 and all(9.0 < budget <= 10.0 for budget in school.budgets)
    assert EVENT_ATTEMPTS == 3

def test_history_auth_failure_parks_without_an_authentication_flag():
    calls = []

    def query():
        calls.append(1)
        raise AuthenticationExpired('business_authentication_expired')

    reader = app.new_history_poller(query, interval=None, clock=time.monotonic)
    reader.start()
    try:
        wait_for(lambda: reader.exhausted or not reader.running)
        assert reader.exhausted and not reader.auth_expired and reader.running
        time.sleep(.02)
        assert len(calls) == 1
        assert reader.request_refresh() == 0
        time.sleep(.02)
        assert len(calls) == 1
        assert not reader.auth_expired
    finally:
        reader.stop()

def test_business_rejection_does_not_repeat_the_event_query():
    client = Client(None, {}, lambda _: '', lambda _: None)
    calls = []

    def query():
        calls.append(1)
        return client.dataset({'code': -1, 'datas': None}, 'wdhdList')[1]

    reader = ActivityPoller(query, interval=None)
    reader.start()
    try:
        wait_for(lambda: reader.exhausted)
        assert len(calls) == 1
    finally:
        reader.stop()

def test_captcha_auth_failure_parks_without_reaching_the_main_thread():
    calls = []

    def fetch(_):
        calls.append(1)
        raise AuthenticationExpired('business_authentication_expired')

    supply = CaptchaSupply(fetch, clock=time.time, refresh_interval=270,
                           on_update=None, on_exit=lambda: None)
    try:
        wait_for(lambda: supply.exhausted or supply.error is not None)
        assert supply.exhausted and supply.error is None and len(calls) == 1
    finally:
        supply.stop()
        supply.join()

def test_main_prewarm_stops_when_the_remaining_time_to_T_is_used(tmp_path, monkeypatch):
    import fakes
    original = fakes.run
    elapsed = [0.0]
    budgets = []

    def run(*args, **kwargs):
        clock = kwargs['clock']
        kwargs['clock'] = lambda: clock() + elapsed[0]
        return original(*args, **kwargs)

    business = Client.business

    def fail(self, endpoint, *, method='POST', **kwargs):
        if method == 'HEAD':
            budgets.append(self.timeout)
            elapsed[0] += self.timeout
            raise RemoteError('network_timeout')
        return business(self, endpoint, method=method, **kwargs)

    monkeypatch.setattr(fakes, 'run', run)
    monkeypatch.setattr(Client, 'business', fail)
    start = moment('2026-10-18 12:00:10').timestamp()
    assert run_constructed_opening(School(), tmp_path, monkeypatch,
                                   clock_start=start - 1, stop_after=3)[0] == 130
    assert len(budgets) == 1 and 0 < budgets[0] <= 1

def test_activity_auth_recovery_uses_a_new_captcha_and_waits_for_fresh_history(tmp_path, monkeypatch):
    history_waiting, release, stopped = threading.Event(), threading.Event(), threading.Event()
    trace = {'logins': 0, 'codes': 0, 'expired': False}
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    request, authenticate = school.request, Client.authenticate

    def login(self):
        result = authenticate(self)
        trace['logins'] += 1
        return result

    def route(self, method, url, **kwargs):
        if url.endswith('queryActivityList.do') and method == 'POST':
            if trace['codes'] and trace['logins'] == 1 and not trace['expired']:
                trace['expired'] = True
                raise AuthenticationExpired('business_authentication_expired')
        if url.endswith('queryMyActivityList.do') and trace['logins'] >= 2:
            history_waiting.set()
            assert release.wait(3)
        if url.endswith('addReservation.do'):
            assert release.is_set()
            assert kwargs['data']['vcode'] == '2222'
            stopped.set()
        return request(method, url, **kwargs)

    def recognize(_):
        trace['codes'] += 1
        if trace['codes'] >= 2:
            school.activities = [lecture()]
        return '1111' if trace['codes'] == 1 else '2222'

    opening = time.time()+4
    task = app.Task(tmp_path, 'test-user')
    task.data['selection'] = dict(updated_at=0, activities=[dict(
        wid='window-only', title='', reason='reservation_not_started',
        reservation_start=app.datetime.fromtimestamp(opening, app.SHANGHAI).isoformat(timespec='seconds'),
        reservation_end=app.datetime.fromtimestamp(opening+60, app.SHANGHAI).isoformat(timespec='seconds'))])
    task.save()
    task.close()
    monkeypatch.setattr(Client, 'authenticate', login)
    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .02)
    results = []
    runner = threading.Thread(target=lambda: results.append(app.run(
        app.Settings(state_dir=tmp_path), environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
        recognize=recognize, stop=stopped.is_set)))
    runner.start()
    try:
        assert history_waiting.wait(3)
        time.sleep(.05)
        assert not school.submitted
        release.set()
        runner.join(3)
        assert results == [130] and school.submitted == ['one']
        assert trace['logins'] == 2
    finally:
        stopped.set()
        release.set()
        runner.join(3)

def test_consumption_is_one_refill_event_even_if_all_refill_attempts_fail_quickly(tmp_path, monkeypatch):
    rearmed = []

    class Supply(CaptchaSupply):
        def used(self):
            super().used()
            wait_for(lambda: self.exhausted)

        def request_refresh(self):
            if self.exhausted:
                rearmed.append(True)
            super().request_refresh()

    school = School()
    school.activities = [
        lecture(),
        lecture('two', KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00'),
    ]
    request = school.request
    fetched = []

    def route(self, method, url, **kwargs):
        if url.endswith('vcode.do'):
            fetched.append(True)
            if len(fetched) > 1:
                raise requests.Timeout('constructed refill failure')
        return request(method, url, **kwargs)

    monkeypatch.setattr(app, 'CaptchaSupply', Supply)
    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .01)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=False, captcha_prefetch=False),
                   environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
                   recognize=lambda _: '1234', stop=lambda: bool(school.submitted)) == 130
    assert len(fetched) == 4 and not rearmed

def test_main_head_keepalive_runs_before_t30_stops_in_gap_and_prewarms_at_t10(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:02:00').timestamp()
    head_times = []

    class RecordingSchool(School):
        def request(self, method, url, **kwargs):
            if method == 'HEAD':
                assert url.endswith('queryActivityList.do')
                head_times.append((now_ref[0] - start, kwargs['timeout']))
                if len(head_times) == 1:
                    raise requests.Timeout('keepalive timeout waits next 30s')
            return super().request(method, url, **kwargs)

    now_ref = [start - 70.0]
    school = RecordingSchool()
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda low, high: 30.0 if high >= 25.0 else 5.0 if high >= 5.0 else .3 if high >= .2 else .075)
    # Run from T-70s through T+0.1s; main keepalive fires at T-70s (fails, waits 30s) and T-40s,
    # stops during [T-30s, T-10s), and prewarms once at T-10s.
    import fakes
    orig_run = fakes.run

    def tracked_run(*args, **kwargs):
        orig_clock = kwargs['clock']
        def wrapped_clock():
            now_ref[0] = orig_clock()
            return now_ref[0]
        kwargs['clock'] = wrapped_clock
        return orig_run(*args, **kwargs)

    monkeypatch.setattr(fakes, 'run', tracked_run)
    result, _ = run_constructed_opening(school, tmp_path, monkeypatch,
                                        opening='2026-10-18 12:02:00',
                                        clock_start=start - 70.0)
    assert result == 130 and school.submitted == ['one']
    # Two keepalives before T-30s (at ~T-70 and ~T-40), ZERO in [T-30, T-10), one prewarm at T-10.
    assert len(head_times) == 3
    assert head_times[0][0] <= -65.0 and head_times[0][1] == 10.0
    assert -45.0 <= head_times[1][0] < -30.0 and head_times[1][1] == 10.0
    assert -10.5 <= head_times[2][0] <= -9.5 and 9.0 < head_times[2][1] <= 10.0

def test_history_head_keepalive_runs_before_t30_and_parks_on_auth_expiry():
    now = [100.0]
    interval: list[float | None] = [30.0]
    queries = []
    keepalives = []

    def query():
        queries.append(now[0])
        return [{'HD_WID': 'h1', 'FBZT': '1'}]

    def keepalive():
        keepalives.append(now[0])
        if len(keepalives) == 1:
            raise RemoteError('network_timeout')
        if len(keepalives) == 3:
            raise AuthenticationExpired('business_authentication_expired')

    reader = app.new_history_poller(query, interval=None, clock=lambda: now[0],
                                    keepalive=keepalive, keepalive_interval=lambda: interval[0])
    reader.start()
    try:
        wait_for(lambda: len(queries) == 1)
        # First keepalive at +30s fails once (time-driven: no immediate retry).
        now[0] = 130.0
        reader.reschedule()
        wait_for(lambda: len(keepalives) == 1)
        time.sleep(.03)
        assert len(keepalives) == 1 and reader.polls == 1
        # Second keepalive at +60s succeeds.
        now[0] = 160.0
        reader.reschedule()
        wait_for(lambda: len(keepalives) == 2)
        # Entering T-30s..T-10s gap stops keepalive.
        interval[0] = None
        now[0] = 195.0
        reader.reschedule()
        time.sleep(.03)
        assert len(keepalives) == 2
        # Refresh event still works cleanly.
        assert reader.request_refresh() > 0
        wait_for(lambda: len(queries) == 2)
        # Auth expiry during keepalive parks permanently without auth_expired flag.
        interval[0] = 30.0
        now[0] = 230.0
        reader.reschedule()
        wait_for(lambda: len(keepalives) == 3 and reader.exhausted)
        assert not reader.auth_expired
        assert reader.request_refresh() == 0
        now[0] = 300.0
        reader.reschedule()
        time.sleep(.03)
        assert len(keepalives) == 3 and len(queries) == 2
    finally:
        reader.stop()

def test_captcha_head_keepalive_quiet_gap_force_refresh_and_exhaustion():
    now = [100.0]
    mode = ['keepalive']
    keepalives = []
    fetches = []

    def keepalive(_):
        keepalives.append(now[0])
        if len(keepalives) == 1:
            raise RemoteError('network_timeout')

    def fetch(_):
        fetches.append(now[0])
        if len(fetches) == 1:
            return PreparedCaptcha('1111', now[0], .1, .01, None)
        return None

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: mode[0], keepalive=keepalive, keepalive_interval=30.0)
    try:
        # First keepalive runs immediately in keepalive mode and fails once (no immediate retry).
        wait_for(lambda: len(keepalives) == 1)
        time.sleep(.03)
        assert len(keepalives) == 1 and not fetches and supply.peek() is None
        # Second keepalive at +30s.
        now[0] = 130.0
        supply.reschedule()
        wait_for(lambda: len(keepalives) == 2)
        # Quiet gap (T-30s..T-10s): neither keepalive nor fetch runs.
        mode[0] = 'pre_fast_quiet'
        now[0] = 165.0
        supply.reschedule()
        time.sleep(.03)
        assert len(keepalives) == 2 and not fetches
        # Enter fast opening (T-10s): active + force refresh fetches '1111'.
        mode[0] = 'active'
        now[0] = 180.0
        supply.request_refresh(force=True)
        wait_for(lambda: supply.peek() is not None and supply.peek().code == '1111')
        assert fetches == [180.0]
        # 30s after ready, rotates; 3 consecutive failures exhaust and park without timer retry.
        now[0] = 210.0
        supply.reschedule()
        wait_for(lambda: supply.exhausted and len(fetches) == 4)
        now[0] = 250.0
        supply.reschedule()
        time.sleep(.03)
        assert len(fetches) == 4
        # Explicit event re-arms up to 3 attempts.
        supply.request_refresh()
        wait_for(lambda: len(fetches) == 7 and supply.exhausted)
    finally:
        supply.stop()
        supply.join()

def test_captcha_business_rejection_records_failed_since_and_stops_round():
    now = [500.0]
    calls = []

    def fetch(_):
        calls.append(now[0])
        raise BusinessRejected('captcha_rejected')

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None)
    try:
        wait_for(lambda: supply.exhausted)
        assert len(calls) == 1
        assert supply.failed_since == 500.0
    finally:
        supply.stop()
        supply.join()

def test_captcha_keepalive_auth_failure_parks_permanently():
    now = [100.0]
    keepalives = []
    fetches = []

    def keepalive(_):
        keepalives.append(now[0])
        raise AuthenticationExpired('business_authentication_expired')

    def fetch(_):
        fetches.append(now[0])
        return PreparedCaptcha('1234', now[0], .1, .01, None)

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: 'keepalive', keepalive=keepalive, keepalive_interval=30.0)
    try:
        wait_for(lambda: supply.exhausted and len(keepalives) == 1)
        now[0] = 200.0
        supply.request_refresh(force=True)
        supply.request_refresh()
        supply.reschedule()
        time.sleep(.03)
        assert len(keepalives) == 1 and not fetches and supply.error is None
    finally:
        supply.stop()
        supply.join()

def test_unsent_submission_failure_reuses_captcha_without_refilling(tmp_path, monkeypatch):
    school = School()
    school.activities = [
        lecture(),
        lecture('two', KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00'),
    ]
    request = school.request
    vcode_calls = []
    submitted_codes = []

    def route(self, method, url, **kwargs):
        if url.endswith('vcode.do'):
            vcode_calls.append(method)
        if url.endswith('addReservation.do'):
            submitted_codes.append(kwargs['data']['vcode'])
            if len(submitted_codes) == 1:
                raise requests.ConnectTimeout('tcp/tls failed before send')
        return request(method, url, **kwargs)

    codes = iter(['1111', '2222', '3333'])
    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .01)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=False, captcha_prefetch=False),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: next(codes), stop=lambda: bool(school.submitted)) == 130
    # First submit failed with request_not_sent=True, so the exact same code '1111' was reused.
    assert submitted_codes == ['1111', '1111']
    assert school.submitted == ['one']
    # Only the initial fetch ran before the second submission; refill happens after success.
    assert len(vcode_calls) >= 1

def test_sent_submission_timeout_replaces_captcha_before_retrying(tmp_path, monkeypatch):
    school = School()
    school.activities = [
        lecture(),
        lecture('two', KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00'),
    ]
    request = school.request
    submitted_codes = []

    def route(self, method, url, **kwargs):
        if url.endswith('addReservation.do'):
            submitted_codes.append(kwargs['data']['vcode'])
            if len(submitted_codes) == 1:
                raise requests.ReadTimeout('timed out after request sent')
        return request(method, url, **kwargs)

    codes = iter(['1111', '2222', '3333'])
    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .01)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=False, captcha_prefetch=False),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: next(codes), stop=lambda: bool(school.submitted)) == 130
    # Request was already sent (request_not_sent=False), so the next round must use a fresh code.
    assert submitted_codes == ['1111', '2222']
    assert school.submitted == ['one']

def test_captcha_supply_idle_mode_skips_fetches_and_clears_stale_failed_since():
    now = [100.0]
    mode = ['active']
    fetches = []
    keepalives = []

    def fetch(_):
        fetches.append(now[0])
        return None

    def keepalive(_):
        keepalives.append(now[0])

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: mode[0], keepalive=keepalive, keepalive_interval=30.0)
    try:
        wait_for(lambda: supply.exhausted and len(fetches) == 3)
        assert supply.failed_since == 100.0
        mode[0] = 'idle'
        supply.reschedule()
        wait_for(lambda: supply.failed_since is None)
        now[0] = 200.0
        supply.reschedule()
        time.sleep(.04)
        assert len(fetches) == 3 and not keepalives and supply.peek() is None
    finally:
        supply.stop()
        supply.join()

def test_first_candidate_during_in_flight_keepalive_unlocks_exhausted_captcha():
    now = [100.0]
    mode = ['active']
    ka_entered = threading.Event()
    ka_release = threading.Event()
    fetches = []

    def fetch(_):
        fetches.append(now[0])
        if len(fetches) <= 3:
            return None
        return PreparedCaptcha('9999', now[0], .05, .01, None)

    def keepalive(_):
        ka_entered.set()
        ka_release.wait(2.0)

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: mode[0], keepalive=keepalive, keepalive_interval=30.0)
    try:
        wait_for(lambda: supply.exhausted and len(fetches) == 3)
        assert supply.failed_since == 100.0
        mode[0] = 'keepalive'
        now[0] = 200.0
        supply.reschedule()
        assert ka_entered.wait(2.0)
        assert supply.failed_since is None
        # Candidate arrives while keepalive HEAD is still in flight.
        mode[0] = 'active'
        supply.request_refresh()
        supply.reschedule()
        ka_release.set()
        wait_for(lambda: supply.peek() is not None and supply.peek().code == '9999')
        assert len(fetches) == 4 and not supply.exhausted
    finally:
        ka_release.set()
        supply.stop()
        supply.join()

def test_idle_managed_run_with_no_openings_never_fetches_vcode(tmp_path, monkeypatch):
    school = School()
    school.activities = []
    request = school.request
    vcode_calls = []

    def route(self, method, url, **kwargs):
        if url.endswith('vcode.do'):
            vcode_calls.append(method)
        return request(method, url, **kwargs)

    now = [moment('2026-10-18 10:00:00').timestamp()]
    sleeps = [0]

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        sleeps[0] += 1

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: 5.0)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: sleeps[0] >= 10) == 130
    assert vcode_calls == []

def test_managed_captcha_keepalive_avoids_vcode_head_and_records_t10_prefetch(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:02:00').timestamp()
    school = School()
    school.activities = [lecture('one', YYKSSJ='2026-10-18 12:02:00',
                                 YYJSSJ='2026-10-18 12:12:00', SFKSYY=0)]
    request = school.request
    head_urls = []
    vcode_methods = []
    captcha_head_failed = [False]

    def route(self, method, url, **kwargs):
        if method == 'HEAD':
            head_urls.append(url.rsplit('/', 1)[-1])
            # Inject one transient failure on an early keepalive HEAD to verify recovery clears dedupe.
            if len(head_urls) == 2 and not captcha_head_failed[0]:
                captcha_head_failed[0] = True
                raise requests.Timeout('transient keepalive timeout')
        if url.endswith('vcode.do'):
            vcode_methods.append(method)
        return request(method, url, **kwargs)

    now = [start - 70.0]

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        time.sleep(.005)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda lower, upper: 30.0 if upper >= 25.0 else 5.0 if high_is_normal(upper) else .3 if upper >= .2 else .05)

    def high_is_normal(upper):
        return upper >= 5.0

    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: bool(school.submitted) or now[0] > start + 2.0) == 130
    assert school.submitted == ['one']
    # Captcha keepalive must NEVER send HEAD vcode.do (which invalidates server-side session captcha).
    assert 'vcode.do' not in head_urls
    assert 'HEAD' not in vcode_methods
    assert 'queryActivityList.do' in head_urls
    lines = [json.loads(line) for line in (tmp_path / 'diagnostics.jsonl').read_text('utf-8').splitlines() if line]
    started_events = [line for line in lines if line['event'] == 'captcha_prefetch_started']
    prefetched_events = [line for line in lines if line['event'] == 'captcha_prefetched']
    assert len(started_events) == 1
    assert 9.0 <= started_events[0]['lead_seconds'] <= 10.5
    assert len(prefetched_events) == 1
    assert 'lead_seconds' in prefetched_events[0] and prefetched_events[0]['lead_seconds'] > 0
    submitted = [line for line in lines if line['event'] == 'submission_started']
    assert submitted and submitted[0]['captcha_source'] == 'prefetch'

def test_back_to_back_bookings_keep_background_threads_safe(tmp_path, monkeypatch):
    school = School()
    school.activities = [
        lecture('one', JZSJ='2030-01-02 10:00:00', HDJSSJ='2030-01-02 11:00:00'),
        lecture('two', JZSJ='2030-01-02 14:00:00', HDJSSJ='2030-01-02 15:00:00'),
    ]
    request = school.request
    deadline = time.monotonic() + 5.0
    monkeypatch.setattr(requests.Session, 'request', lambda self, m, u, **kw: request(m, u, **kw))
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .01)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: '1234',
                   stop=lambda: len(school.submitted) >= 2 or time.monotonic() > deadline) == 130
    assert school.submitted == ['one', 'two']

def test_keepalive_recovery_clears_run_log_error_dedupe(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:02:00').timestamp()
    school = School()
    school.activities = [lecture('one', YYKSSJ='2026-10-18 12:02:00',
                                 YYJSSJ='2026-10-18 12:12:00', SFKSYY=0)]
    request = school.request
    hist_heads = [0]
    hist_posts = [0]

    def route(self, method, url, **kwargs):
        if method == 'HEAD' and url.endswith('queryMyActivityList.do'):
            hist_heads[0] += 1
            if hist_heads[0] == 1:
                raise requests.Timeout('first keepalive fails')
            return request(method, url, **kwargs)
        if method == 'POST' and url.endswith('queryMyActivityList.do'):
            hist_posts[0] += 1
            if hist_posts[0] == 2:
                # T-10s refresh fails with the exact same network_timeout reason.
                raise requests.Timeout('t10 refresh fails')
        return request(method, url, **kwargs)

    now = [start - 105.0]

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        time.sleep(.01)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda lower, upper: 30.0 if upper >= 25.0 else 5.0 if upper >= 5.0 else .3 if upper >= .2 else .05)
    import seu_reserve.poller as poller_mod
    monkeypatch.setattr(poller_mod, 'WAIT_SLICE', 0.005)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: bool(school.submitted) or now[0] > start + 2.0) == 130
    assert hist_heads[0] >= 2 and hist_posts[0] >= 2
    saved = json.loads((tmp_path / 'task.json').read_text('utf-8'))
    hist_errors = [entry for entry in saved.get('run_log', [])
                   if entry.get('kind') == 'request_error'
                   and entry.get('endpoint') == 'queryMyActivityList.do'
                   and entry.get('message') == 'network_timeout']
    # Both the early keepalive timeout AND the post-recovery T-10s timeout must be logged.
    assert len(hist_errors) >= 2

def test_t10_clock_crossing_before_main_wake_does_not_double_fetch_vcode(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:02:00').timestamp()
    school = School()
    school.activities = [lecture('one', YYKSSJ='2026-10-18 12:02:00',
                                 YYJSSJ='2026-10-18 12:12:00', SFKSYY=0)]
    request = school.request
    vcode_gets = []
    now = [start - 35.0]

    def route(self, method, url, **kwargs):
        if url.endswith('vcode.do'):
            vcode_gets.append(round(now[0] - start, 3))
        return request(method, url, **kwargs)

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        if -10.0 <= now[0] - start < -9.5:
            # Let captcha-worker's 0.2s wait wake up after clock reaches T-10s but before main loop resumes.
            time.sleep(.25)
        else:
            time.sleep(.005)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda lower, upper: 30.0 if upper >= 25.0 else 5.0 if upper >= 5.0 else .3 if upper >= .2 else .05)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: now[0] >= start - 5.0) == 130
    assert len(vcode_gets) == 1

def test_force_refresh_synchronously_withdraws_old_code_before_worker_wakes():
    now = [100.0]
    gate = threading.Event()
    calls = [0]

    def fetch(_):
        calls[0] += 1
        if calls[0] == 1:
            return PreparedCaptcha('1111', now[0], .05, .01, None)
        gate.wait(2.0)
        return PreparedCaptcha('2222', now[0], .05, .01, None)

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: 'active')
    try:
        wait_for(lambda: supply.peek() is not None and supply.peek().code == '1111')
        # Calling request_refresh(force=True) must withdraw the old code synchronously on the caller thread.
        supply.request_refresh(force=True)
        assert supply.peek() is None
        gate.set()
        wait_for(lambda: supply.peek() is not None and supply.peek().code == '2222')
    finally:
        gate.set()
        supply.stop()
        supply.join()

def test_clock_crossing_t10_mid_scan_dispatches_background_before_main_head(tmp_path, monkeypatch):
    start = moment('2026-10-18 12:02:00').timestamp()
    school = School()
    school.activities = [lecture('one', YYKSSJ='2026-10-18 12:02:00',
                                 YYJSSJ='2026-10-18 12:12:00', SFKSYY=0)]
    request = school.request
    now = [start - 10.005]
    head_saw_prefetch_started = []

    def route(self, method, url, **kwargs):
        if method == 'HEAD' and url.endswith('queryActivityList.do'):
            lines = [json.loads(line) for line in (tmp_path / 'diagnostics.jsonl').read_text('utf-8').splitlines() if line]
            head_saw_prefetch_started.append(any(line['event'] == 'captcha_prefetch_started' for line in lines))
        return request(method, url, **kwargs)

    orig_health = app.Task.save

    def slow_save(self):
        # Advance clock across T-10s right after note_opening_events(clock()) but before schedule_opening().
        if start - 10.01 <= now[0] < start - 10.0:
            now[0] = start - 9.99
        return orig_health(self)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(app.Task, 'save', slow_save)
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .05)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + max(s, 0.01)),
                   recognize=lambda _: '1234',
                   stop=lambda: bool(head_saw_prefetch_started) or now[0] >= start) == 130
    assert head_saw_prefetch_started == [True]

def test_no_extra_captcha_refill_after_last_opening_candidate_succeeds(tmp_path, monkeypatch):
    start = moment('2026-10-18 19:00:00').timestamp()
    tomorrow = '2026-10-19 19:00:00'
    school = School()
    school.activities = [
        lecture('one', YYKSSJ='2026-10-18 19:00:00', YYJSSJ='2026-10-19 12:00:00',
                KSSJ='2026-10-19 13:30:00', JSSJ='2026-10-19 15:30:00', SFKSYY=0),
        lecture('two', HDLX_DISPLAY='人文与科学素养系列讲座_法律',
                YYKSSJ='2026-10-18 19:00:00', YYJSSJ='2026-10-19 12:00:00',
                KSSJ='2026-10-19 18:30:00', JSSJ='2026-10-19 20:30:00', SFKSYY=0),
        lecture('tomorrow', HDLX_DISPLAY='人文与科学素养系列讲座-艺术类',
                YYKSSJ=tomorrow, YYJSSJ='2026-10-20 12:00:00',
                KSSJ='2026-10-20 18:30:00', JSSJ='2026-10-20 20:30:00', SFKSYY=0),
    ]
    vcode_gets = []
    request = school.request

    def route(self, method, url, **kwargs):
        if url.endswith('vcode.do'):
            vcode_gets.append(now[0] - start)
        return request(method, url, **kwargs)

    now = [start - 15.0]
    post_finish_sleeps = [0]

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        if len(school.submitted) >= 2:
            post_finish_sleeps[0] += 1
        time.sleep(.005)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda low, high: 30.0 if high >= 25.0 else 5.0 if high >= 5.0 else .3 if high >= .2 else .05)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: post_finish_sleeps[0] >= 3 or now[0] > start + 30.0) == 130
    assert school.submitted == ['one', 'two']
    # 1 prefetch at T-10s + 1 refill after 'one' = 2 fetches; ZERO wasted refill after 'two'.
    assert len(vcode_gets) == 2

def test_captcha_supply_samples_jittered_keepalive_once_per_cycle():
    now = [100.0]
    keepalives = []
    interval_calls = [0]
    delays = iter([26.0, 34.0, 29.0])

    def next_delay():
        interval_calls[0] += 1
        return next(delays, 30.0)

    def keepalive(_):
        keepalives.append(now[0])

    supply = CaptchaSupply(lambda _: None, clock=lambda: now[0], refresh_interval=30.0,
                           on_update=None, on_exit=lambda: None,
                           mode=lambda: 'keepalive', keepalive=keepalive,
                           keepalive_interval=next_delay)
    try:
        wait_for(lambda: len(keepalives) == 1)
        # Wait until cycle 2 has sampled 34.0s and parked on condition wait.
        wait_for(lambda: interval_calls[0] == 2)
        # Advance 33.0s: still before the sampled 34.0s deadline; must NOT resample every 0.2s.
        now[0] = 133.0
        supply.reschedule()
        time.sleep(.04)
        assert len(keepalives) == 1 and interval_calls[0] == 2
        # Reach 134.0s -> fires second keepalive and samples 29.0s for cycle 3.
        now[0] = 134.0
        supply.reschedule()
        wait_for(lambda: len(keepalives) == 2 and interval_calls[0] == 3)
        now[0] = 162.0
        supply.reschedule()
        time.sleep(.04)
        assert len(keepalives) == 2 and interval_calls[0] == 3
        now[0] = 163.0
        supply.reschedule()
        wait_for(lambda: len(keepalives) == 3)
        assert keepalives == [100.0, 134.0, 163.0]
    finally:
        supply.stop()
        supply.join()

def test_keepalive_idle_outside_t30m_window_and_active_inside(tmp_path, monkeypatch):
    start = moment('2026-10-18 19:00:00').timestamp()
    school = School()
    school.activities = [lecture('one', YYKSSJ='2026-10-18 19:00:00',
                                 YYJSSJ='2026-10-19 12:00:00', SFKSYY=0)]
    head_times = []
    vcode_calls = []
    request = school.request

    def route(self, method, url, **kwargs):
        if method == 'HEAD':
            head_times.append((round(now[0] - start, 2), url.rsplit('/', 1)[-1]))
        if url.endswith('vcode.do'):
            vcode_calls.append(now[0] - start)
        return request(method, url, **kwargs)

    now = [start - 7200.0]

    def advance(seconds):
        now[0] += max(seconds, 0.0)
        # Jump from T-7150s straight to T-100s once pre-window idle behavior is observed.
        if -7160.0 <= now[0] - start < -1800.0:
            now[0] = start - 100.0
        time.sleep(.005)

    monkeypatch.setattr(requests.Session, 'request', route)
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda low, high: 28.0 if high >= 25.0 else 5.0 if high >= 5.0 else .3 if high >= .2 else .05)
    assert app.run(app.Settings(state_dir=tmp_path, prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: now[0] >= start - 15.0) == 130
    assert vcode_calls == []
    # ZERO HEAD keepalives before T-30m (-1800s); inside [T-30m, T-30s) keepalives fire and stop at T-30s.
    assert head_times and all(-1800.0 <= rel < -30.0 for rel, _ in head_times)
    main_heads = [rel for rel, ep in head_times if ep == 'queryActivityList.do']
    assert any(rel < -60.0 for rel in main_heads)
    assert not any(-30.0 <= rel < -10.0 for rel, _ in head_times)

def test_main_keepalive_timer_resets_after_submit_reply_but_not_unsent_error(tmp_path, monkeypatch):
    # Case 1: successful submission resets main keepalive timer, so no immediate HEAD when T2 is in [T2-30m, T2-30s).
    t1 = moment('2026-10-18 19:00:00').timestamp()
    t2 = t1 + 600.0
    school = School()
    school.activities = [
        lecture('one', YYKSSJ='2026-10-18 19:00:00', YYJSSJ='2026-10-19 12:00:00', SFKSYY=0),
        lecture('two', KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00',
                YYKSSJ='2026-10-18 19:10:00', YYJSSJ='2026-10-19 12:00:00', SFKSYY=0),
    ]
    main_heads = []
    original_business = app.Client.business

    def track_main_heads(client, endpoint, *, method='POST', **kwargs):
        if client.request_role == 'main' and method == 'HEAD':
            main_heads.append(round(now[0] - t1, 2))
        return original_business(client, endpoint, method=method, **kwargs)

    now = [t1 - 15.0]
    monkeypatch.setattr(app.Client, 'business', track_main_heads)
    monkeypatch.setattr(requests.Session, 'request', lambda self, m, u, **kw: school.request(m, u, **kw))
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda low, high: 30.0 if high >= 25.0 else 5.0 if high >= 5.0 else .3 if high >= .2 else .05)
    assert app.run(app.Settings(state_dir=tmp_path / 'reply', prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=lambda s: (now.__setitem__(0, now[0] + max(s, 0.0)), time.sleep(.005)),
                   recognize=lambda _: '1234',
                   stop=lambda: now[0] >= t1 + 40.0) == 130
    assert school.submitted == ['one']
    post_submit_heads = [rel for rel in main_heads if rel > 0]
    # Submit replied around T1+0.1..0.2s, so next keepalive must wait ~30s, never firing in (0, 20s).
    assert post_submit_heads and all(rel >= 29.0 for rel in post_submit_heads)

    # Case 2: request_not_sent=True on submit does NOT reset main keepalive timer.
    school2 = School()
    school2.activities = [
        lecture('one', YYKSSJ='2026-10-18 19:00:00', YYJSSJ='2026-10-19 12:00:00', SFKSYY=0),
        lecture('two', KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00',
                YYKSSJ='2026-10-18 19:10:00', YYJSSJ='2026-10-19 12:00:00', SFKSYY=0),
    ]
    main_heads2 = []
    submit_failed = [False]
    now2 = [t1 - 40.0]

    def track_main_heads2(client, endpoint, *, method='POST', **kwargs):
        if client.request_role == 'main' and method == 'HEAD':
            main_heads2.append(round(now2[0] - t1, 2))
            if -12.0 <= now2[0] - t1 <= 0.0:
                raise RemoteError('connect_timeout', request_not_sent=True)
        return original_business(client, endpoint, method=method, **kwargs)

    def route2(self, method, url, **kwargs):
        if url.endswith('addReservation.do'):
            submit_failed[0] = True
            school2.activities = [{**school2.activities[0], 'YY_WID': 'booked'}, school2.activities[-1]]
            raise requests.ConnectTimeout('unsent connect failure')
        return school2.request(method, url, **kwargs)

    def advance2(seconds):
        now2[0] += max(seconds, 0.0)
        time.sleep(.005)

    monkeypatch.setattr(app.Client, 'business', track_main_heads2)
    monkeypatch.setattr(requests.Session, 'request', route2)
    assert app.run(app.Settings(state_dir=tmp_path / 'unsent', prewarm=True, captcha_prefetch=True),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now2[0], sleep=advance2, recognize=lambda _: '1234',
                   stop=lambda: any(rel > 0 for rel in main_heads2) or now2[0] >= t1 + 10.0) == 130
    assert any(0 < rel < 10.0 for rel in main_heads2)

def test_initial_post_login_snapshot_wait_uses_short_interval_then_restores_normal(tmp_path, monkeypatch):
    from fakes import FakeMyActivitiesPoller, FakePoller
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    for key, value in dict(instances=[], next_rows=list(school.activities), rows_override=None,
                           at_offset=0.0, next_error=None, persistent_error=None,
                           next_wake_once=False, on_timeout=None, error_retry_after=0.0,
                           error_server_directed=False, publish_on_start=False, withhold=True).items():
        monkeypatch.setattr(FakePoller, key, value)
    for key, value in dict(rows=[], error=None, reason=None, retry_after=0.0, server_directed=False).items():
        monkeypatch.setattr(FakeMyActivitiesPoller, key, value)
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeMyActivitiesPoller)
    FakePoller.instances.clear()
    FakeMyActivitiesPoller.instances.clear()
    monkeypatch.setattr(
        app.random, 'uniform',
        lambda low, high: 30.0 if high >= 25.0 else 5.0 if high >= 5.0 else .3 if high >= .2 else .05)
    now = [1000.0]
    waits = []
    requests_at_start = [None]

    def wait(seconds):
        waits.append(seconds)
        now[0] += seconds
        if len(waits) == 1:
            requests_at_start[0] = len(school.requests)
        if len(waits) == 2:
            # No extra school requests issued while waiting for initial snapshot.
            assert len(school.requests) == requests_at_start[0]
            FakePoller.withhold = False
            FakePoller.instances[-1].poll()
        if len(waits) >= 4:
            raise KeyboardInterrupt

    assert app.run(app.Settings(state_dir=tmp_path), session=school,
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=wait, recognize=lambda _: '1234') == 130
    # First 2 waits while initial snapshot is pending use 0.2-0.5s (mocked 0.3s); after snapshot, normal 5.0s resumes.
    assert waits[:2] == [pytest.approx(0.3), pytest.approx(0.3)]
    assert waits[-1] == pytest.approx(5.0)

def until(predicate, seconds=4):
    end = time.monotonic() + seconds
    while not predicate() and time.monotonic() < end:
        time.sleep(.005)
    assert predicate()

def has_event(directory, name):
    path = directory/'diagnostics.jsonl'
    return path.exists() and any(json.loads(line).get('event') == name
        for line in path.read_text(encoding='utf-8').splitlines())

def test_absolute_wait_subtracts_time_spent_flushing_the_checkpoint(tmp_path, monkeypatch):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    now = [1000.0]
    original = app.Task.save
    saves_in_wait = []
    def save(task):
        result = original(task)
        if task.data.get('health',{}).get('phase')=='waiting':
            now[0] += .1
            saves_in_wait.append(1)
        return result
    monkeypatch.setattr(app.Task,'save',save)
    def sleep(seconds):
        checkpoint = json.loads((tmp_path/'task.json').read_text(encoding='utf-8'))
        assert seconds <= checkpoint['health']['next_check_at'] - now[0] + .00001
        raise KeyboardInterrupt
    assert execute(school,tmp_path,clock=lambda:now[0],monotonic=lambda:now[0],sleep=sleep)==130
    assert saves_in_wait

def test_log_handles_close_before_releasing_the_account_checkpoint_lock(tmp_path, monkeypatch):
    closed = []
    log_close, task_close = app.LocalLogs.close, app.Task.close
    def close_logs(logs):
        result = log_close(logs)
        closed.append(True)
        return result
    def close_task(task):
        assert closed
        return task_close(task)
    monkeypatch.setattr(app.LocalLogs,'close',close_logs)
    monkeypatch.setattr(app.Task,'close',close_task)
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    assert execute(school,tmp_path)==130

def test_missing_list_uses_phase_scans_without_replacing_inflight_reader(tmp_path, monkeypatch):
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    waits = []
    class DelayedList(School):
        def request(self, method, url, **kwargs):
            if url.endswith('queryActivityList.do'):
                entered.set()
                assert release.wait(2)
            return super().request(method,url,**kwargs)
    school, calls, results = DelayedList(), [], []
    task = app.Task(tmp_path,'test-user')
    now = time.time()
    task.data['selection'] = dict(updated_at=now, activities=[dict(wid='one',title='constructed',
        reason='reservation_not_started',
        reservation_start=datetime.fromtimestamp(now-1,SHANGHAI).isoformat(),
        reservation_end=datetime.fromtimestamp(now+60,SHANGHAI).isoformat())])
    task.save()
    task.close()
    install_reader_sessions(monkeypatch,school,calls)
    runner = threading.Thread(target=lambda:results.append(app.run(
        app.Settings(state_dir=tmp_path,prewarm=False,captcha_prefetch=False),session=school,
        environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
        recognize=lambda _:'1234',stop=stopped.is_set,
        sleep=lambda duration: (waits.append(duration), stopped.wait(duration)))))
    runner.start()
    try:
        assert entered.wait(1)
        until(lambda:bool(waits))
        time.sleep(.25)
        assert waits and all(0 < value <= .1 for value in waits)
        assert sum(endpoint=='queryActivityList.do' for endpoint,*_ in calls)==1
    finally:
        stopped.set()
        release.set()
        runner.join(3)
    assert results==[130]

def test_stop_interrupts_the_round_wait_without_sending_more_requests(tmp_path, monkeypatch):
    class FailingSchool(School):
        def request(self, method, url, **kwargs):
            if '/modules/hdyy/' in url:
                response = super().request(method, url, **kwargs)
                response.status_code = 503
                return response
            return super().request(method, url, **kwargs)

    school, calls, results = FailingSchool(), [], []
    install_reader_sessions(monkeypatch, school, calls)
    stopped = threading.Event()
    runner = threading.Thread(target=lambda: results.append(app.run(app.Settings(state_dir=tmp_path),
        session=school, environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
        recognize=lambda _: '1234', stop=stopped.is_set)))
    runner.start()
    try:
        path = tmp_path / 'task.json'

        def waiting():
            try:
                phase = json.loads(path.read_text(encoding='utf-8')).get('health', {}).get('phase')
            except (FileNotFoundError, PermissionError):
                return False
            return phase in ('waiting', 'activities', 'my_activities')
        until(waiting, seconds=8)
        before, started = len(calls), time.monotonic()
        stopped.set()
        runner.join(1)
        assert not runner.is_alive() and time.monotonic() - started < 1
        assert len(calls) == before
    finally:
        stopped.set()
        runner.join(3)
    assert results == [130]

def test_first_history_failure_does_not_block_opening_preparation(tmp_path, monkeypatch):
    from seu_reserve.state import Task
    history_failed, stopped = threading.Event(), threading.Event()
    opening = math.ceil(time.time()) + 4
    stamp = datetime.fromtimestamp(opening, SHANGHAI).strftime('%Y-%m-%d %H:%M:%S')
    closes = datetime.fromtimestamp(opening + 60, SHANGHAI).strftime('%Y-%m-%d %H:%M:%S')
    # A running account has the opening window persisted; preparation must not depend on the
    # first "my activities" snapshot succeeding.
    task = Task(tmp_path, 'test-user')
    task.data['selection'] = dict(updated_at=0, activities=[dict(
        title='测试讲座', reason='reservation_not_started',
        reservation_start=datetime.fromtimestamp(opening, SHANGHAI).isoformat(timespec='seconds'),
        reservation_end=datetime.fromtimestamp(opening + 60, SHANGHAI).isoformat(timespec='seconds'))])
    task.save()
    task.close()
    school = School()
    school.activities = [native_activity(opens=stamp, closes=closes, SFKSYY=0)]
    request = school.request

    def fail_history(method, url, **kwargs):
        if url.endswith('queryMyActivityList.do'):
            history_failed.set()
            raise requests.Timeout('history request timed out')
        return request(method, url, **kwargs)

    monkeypatch.setattr(requests.Session, 'request', lambda self, *args, **kwargs: fail_history(*args, **kwargs))
    results = []
    runner = threading.Thread(target=lambda: results.append(app.run(
        app.Settings(state_dir=tmp_path),
        environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
        recognize=lambda _: '1234', stop=stopped.is_set)))
    runner.start()
    try:
        assert history_failed.wait(1)
        until(lambda: has_event(tmp_path, 'captcha_prefetched')
              and has_event(tmp_path, 'main_session_warmed'), seconds=2)
        assert not has_event(tmp_path, 'history_refreshed')
        assert not school.submitted
    finally:
        stopped.set()
        runner.join(4)
    assert results == [130]

def test_main_keepalive_keeps_its_deadline_without_a_history_snapshot(tmp_path, monkeypatch):
    opening = datetime(2026, 10, 18, 12, tzinfo=SHANGHAI)
    seed_opening_selection(tmp_path, start=opening.isoformat())
    start = opening.timestamp()
    now = [start - 92.0]
    school = School()
    school.activities = [native_activity(opens='2026-10-18 12:00:00',
                                         closes='2026-10-18 13:00:00', SFKSYY=0)]
    main_heads = []
    original_business = app.Client.business

    def track_main_heads(client, endpoint, *, method='POST', **kwargs):
        if client.request_role == 'main' and method == 'HEAD':
            main_heads.append(round(now[0] - start, 3))
        return original_business(client, endpoint, method=method, **kwargs)

    def fail_history(session, method, url, **kwargs):
        if method == 'POST' and url.endswith('queryMyActivityList.do'):
            raise requests.Timeout('history request timed out')
        return school.request(method, url, **kwargs)

    def advance(seconds):
        now[0] += seconds
        time.sleep(.005)

    monkeypatch.setattr(app.Client, 'business', track_main_heads)
    monkeypatch.setattr(requests.Session, 'request', fail_history)
    monkeypatch.setattr(app.random, 'uniform', lambda low, high: 5.3 if high == 6 else (low + high) / 2)
    assert app.run(app.Settings(state_dir=tmp_path),
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   clock=lambda: now[0], sleep=advance, recognize=lambda _: '1234',
                   stop=lambda: now[0] >= start - 9.5) == 130
    assert has_event(tmp_path, 'reader_error') and not has_event(tmp_path, 'history_refreshed')
    assert main_heads == [-92.0, -62.0, -32.0, -10.0]

@pytest.mark.parametrize('error', [
    RemoteError('network_timeout'),
    RemoteError('business_rows_invalid'),
    RemoteError('service_unavailable', http_status=503),
])
def test_history_event_retries_without_waiting_for_the_list_interval(tmp_path, monkeypatch, error):
    school = School()
    request = school.request
    calls = []

    def fail_first_history(method, url, **kwargs):
        if urlsplit(url).path.endswith('queryMyActivityList.do'):
            calls.append(time.monotonic())
            if len(calls) == 1:
                raise error
        return request(method, url, **kwargs)

    monkeypatch.setattr(school, 'request', fail_first_history)
    install_reader_sessions(monkeypatch, school, [])
    monkeypatch.setattr(app.random, 'uniform', lambda *_: 5.0)
    deadline = time.monotonic() + 2
    assert app.run(app.Settings(state_dir=tmp_path), session=school,
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: '1234',
                   stop=lambda: len(calls) >= 2 or time.monotonic() >= deadline) == 130
    assert len(calls) == 2
    assert calls[1] - calls[0] < 1

@pytest.mark.parametrize('endpoint', ['queryActivityList.do', 'queryMyActivityList.do'])
def test_reader_authentication_expiry_requires_a_new_session(tmp_path, monkeypatch, endpoint):
    school = School()
    authenticate = app.Client.authenticate
    request = school.request
    calls = []

    def record_login(client):
        calls.append('login')
        return authenticate(client)

    def expire_first_history(method, url, **kwargs):
        if urlsplit(url).path.endswith(endpoint):
            calls.append('read')
            if calls == ['login', 'read']:
                raise AuthenticationExpired('business_authentication_expired')
        return request(method, url, **kwargs)

    monkeypatch.setattr(app.Client, 'authenticate', record_login)
    monkeypatch.setattr(school, 'request', expire_first_history)
    install_reader_sessions(monkeypatch, school, [])
    # A reader discovers the expired session in-round; the main loop checks reader snapshots at
    # the next round start after the current phase interval (normal period is 4-6 s).
    monkeypatch.setattr(app.random, 'uniform', lambda lower, upper: .03)
    deadline = time.monotonic() + 1
    assert app.run(app.Settings(state_dir=tmp_path), session=school,
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: '1234',
                   stop=lambda: len(calls) >= 4 or time.monotonic() >= deadline) == 130
    if endpoint == 'queryActivityList.do':
        assert calls[:3] == ['login', 'read', 'login'] and 'read' in calls[3:]
    else:
        assert calls == ['login', 'read']

def test_transient_authentication_failure_retries_on_the_next_round(tmp_path, monkeypatch):
    authenticate = app.Client.authenticate
    attempts = []

    def fail_once(client):
        attempts.append(1)
        if len(attempts) == 1:
            raise RemoteError('network_timeout')
        return authenticate(client)

    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(attempts) >= 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(app.Client, 'authenticate', fail_once)
    school = School()
    install_reader_sessions(monkeypatch, school, [])
    assert app.run(app.Settings(state_dir=tmp_path), session=school,
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                   recognize=lambda _: '1234', sleep=sleep) == 130
    # The failed login only costs one round: the next round retries it on the normal cadence.
    assert len(attempts) == 2 and school.authenticated
    assert waits and all(seconds >= 0 for seconds in waits)
    assert not json.loads((tmp_path / 'task.json').read_text(encoding='utf-8')).get('retry_at')

@pytest.mark.parametrize('endpoint', ['queryActivityList.do', 'vcode.do', 'addReservation.do'])
@pytest.mark.parametrize('error', [requests.ConnectionError, lambda _: RemoteError('invalid_json'),
                                   lambda _: RemoteError('http_failure', http_status=500)])
def test_transient_request_errors_never_save_backoff(tmp_path, monkeypatch, endpoint, error):
    school = School()
    school.activities = [lecture()]
    request = school.request

    def fail(method, url, **kwargs):
        if urlsplit(url).path.endswith(endpoint):
            raise error('constructed failure')
        return request(method, url, **kwargs)

    monkeypatch.setattr(school, 'request', fail)

    def stop(_):
        saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
        assert saved['health']['phase'] != 'backoff'
        # No wait/backoff state is persisted: the failure only costs this round.
        assert 'cooldowns' not in saved
        assert not saved.get('retry_at') and not saved.get('retry_server')
        if endpoint == 'addReservation.do':
            assert saved['status'] == 'scanning'
        raise KeyboardInterrupt

    assert execute(school, tmp_path, sleep=stop) == 130

@pytest.mark.parametrize(('opening', 'age'), [(False, 9), (True, 7), (True, 280)])
def test_captcha_result_is_used_without_a_consumer_age_limit(tmp_path, monkeypatch, opening, age):
    start = moment('2026-10-18 12:00:00').timestamp()
    now = [start + 1 if opening else 1000.0]
    row = native_activity() if opening else lecture()
    school = School()
    school.activities = [row]
    for key, value in dict(instances=[], next_rows=[row], rows_override=None, at_offset=0,
                           next_error=None, next_wake_once=False, on_timeout=None,
                           error_retry_after=0, error_server_directed=False).items():
        monkeypatch.setattr(FakePoller, key, value)
    for key, value in dict(rows=[], error=None, reason=None, retry_after=0, server_directed=False).items():
        monkeypatch.setattr(FakeMyActivitiesPoller, key, value)
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeMyActivitiesPoller)
    if opening:
        seed_opening_selection(tmp_path, start='2026-10-18T12:00:00+08:00')

    def recognize(_):
        now[0] += age
        return '1234'

    assert execute(school, tmp_path, background_poller=True, clock=lambda: now[0],
                   recognize=recognize, settings=app.Settings(state_dir=tmp_path,
                   captcha_prefetch=False)) == 130
    assert school.submitted == ['one']

def test_next_candidate_submits_while_confirmed_success_history_is_in_flight(tmp_path, monkeypatch):
    history_started, release, second_submitted, stopped = (threading.Event() for _ in range(4))
    one = lecture()
    two = lecture('two', KSSJ='2030-01-01 12:00:00', JSSJ='2030-01-01 13:00:00')

    class SlowHistorySchool(School):
        history_reads_after_submission = 0

        def request(self, method, url, **kwargs):
            endpoint = urlsplit(url).path.rsplit('/', 1)[-1]
            if endpoint == 'queryMyActivityList.do' and self.submitted:
                self.history_reads_after_submission += 1
                if self.history_reads_after_submission == 1:
                    self.activities = [{**one, }, two]
                    history_started.set()
                    assert release.wait(4)
            result = super().request(method, url, **kwargs)
            if endpoint == 'addReservation.do' and kwargs['data']['wid'] == 'two':
                second_submitted.set()
            return result

    school = SlowHistorySchool()
    school.activities = [one]
    install_reader_sessions(monkeypatch, school, [])
    monkeypatch.setattr(app.random, 'uniform', lambda *_: .02)
    results = []
    runner = threading.Thread(target=lambda: results.append(app.run(
        app.Settings(state_dir=tmp_path, captcha_prefetch=False), session=school,
        environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
        recognize=lambda _: '1234', stop=stopped.is_set)))
    runner.start()
    try:
        assert history_started.wait(2), 'confirmation must notify the history reader'
        assert second_submitted.wait(2), 'an in-flight history refresh must not delay another submission'
    finally:
        stopped.set()
        release.set()
        runner.join(4)
    assert results == [130] and school.submitted == ['one', 'two']

@pytest.mark.parametrize(('reply', 'success'), [
    ({'code': 0, 'datas': 1}, True),
    ({'code': '0', 'datas': '1'}, True),
    ({'code': 0, 'datas': '1'}, True),
    ({'code': 0, 'datas': None}, False),
    ({'code': 0, 'datas': {'field': 1}}, False),
    ({'code': -1, 'datas': 1, 'msg': '名额已满'}, False),
    ({'code': False, 'datas': True}, False),
    ({'code': 0}, False),
    ({'msg': '未知回复'}, False),
])
def test_success_requires_both_school_fields_and_failure_never_locks(tmp_path, reply, success):
    school = School()
    school.activities = [lecture()]
    school.submit_replies = [reply]
    assert execute(school, tmp_path) == 130
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'scanning'
    # A failed receipt creates no lock, hold or pending marker; the next round simply continues.
    assert not any(key in saved for key in ('holds', 'pending_since', 'cooldowns', 'retry_at'))
    assert bool(saved.get('confirmed_reservations')) is success
    rows = [entry for entry in saved['run_log'] if entry.get('kind') == 'submission']
    assert rows and rows[-1]['outcome'] == ('success' if success else
                                            'captcha_wrong' if reply.get('msg') == '验证码错误'
                                            else 'rejected')
    assert saved['school_responses']['addReservation.do']['body'] == reply
    assert school.submitted == ['one']

def test_each_cycle_submits_once_and_reselects_without_a_skip_marker(tmp_path):
    school = School()
    school.activities = [lecture('one'), lecture('two')]
    school.submit_replies = [{'code': -1, 'msg': '名额已满'}] * 3
    rounds = []
    def pause(_):
        rounds.append(list(school.submitted))
        if len(rounds) == 3:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, sleep=pause) == 130
    assert rounds == [['one'], ['one', 'one'], ['one', 'one', 'one']]
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert not any(key in saved for key in ('cooldowns', 'holds', 'pending_since'))

def test_control_changes_during_precommit_are_observed_next_cycle(tmp_path, monkeypatch):
    school = School()
    school.activities = [lecture()]
    checks = []
    stop_requested = False
    original = Task.save

    def save(task):
        nonlocal stop_requested
        original(task)
        if task.data.get('health', {}).get('phase') == 'submitting':
            stop_requested = True

    monkeypatch.setattr(Task, 'save', save)

    def stopped():
        checks.append(stop_requested)
        return stop_requested

    assert execute(school, tmp_path, clock=lambda: 1000, stop=stopped,
                   sleep=lambda _: None) == 130
    # The stop request made while the precommit save happened is seen at the next round start.
    assert checks == [False, True]
    assert school.submitted == ['one']
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'retry_server' not in saved and 'retry_at' not in saved
    assert saved['status'] == 'scanning'

@pytest.mark.parametrize('failure', [requests.ReadTimeout, requests.ConnectTimeout])
def test_transport_failure_retries_next_cycle_without_extra_queries(tmp_path, failure):
    school = School()
    school.activities = [lecture()]
    request = school.request
    attempts = []
    def fail(method, url, **kwargs):
        if url.endswith('addReservation.do'):
            attempts.append(1)
            raise failure('private detail')
        return request(method, url, **kwargs)
    school.request = fail
    rounds = []
    def pause(_):
        rounds.append(len(attempts))
        if len(rounds) == 2:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, sleep=pause) == 130
    assert rounds == [1, 2]
    assert sum(url.endswith('queryMyActivityList.do') for _, url, _ in school.requests) == 1
    assert json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['status'] == 'scanning'

def test_event_reader_has_three_attempts_then_requires_redispatch():
    calls = []
    def query():
        calls.append(1)
        raise RemoteError('network_timeout', request_not_sent=True)
    reader = app.new_history_poller(query, interval=None, clock=time.monotonic)
    reader.start()
    try:
        deadline = time.monotonic() + 1
        while not reader.exhausted and time.monotonic() < deadline:
            time.sleep(.001)
        assert reader.exhausted and len(calls) == 3
        time.sleep(.02)
        assert len(calls) == 3
        reader.request_refresh()
        deadline = time.monotonic() + 1
        while not reader.exhausted and time.monotonic() < deadline:
            time.sleep(.001)
        assert reader.exhausted and len(calls) == 6
    finally:
        reader.stop()

def test_periodic_reader_waits_a_cycle_after_the_request_was_not_sent():
    calls = []

    def query():
        calls.append(time.monotonic())
        raise RemoteError('network_timeout', request_not_sent=True)

    reader = ActivityPoller(query, interval=.15, clock=time.monotonic)
    reader.start()
    try:
        time.sleep(.4)
    finally:
        reader.stop()
    assert 2 <= len(calls) <= 4
    assert all(later - earlier >= .1 for earlier, later in zip(calls, calls[1:]))

def test_captcha_task_rearms_without_a_publication_notification():
    calls = []
    def fetch(_):
        calls.append(1)
        return None if len(calls) <= 3 else PreparedCaptcha('1234', 1000, 0, 0, None)
    supply = CaptchaSupply(fetch, clock=lambda: 1000, refresh_interval=270,
                           on_update=None, on_exit=lambda: None)
    try:
        deadline = time.monotonic() + 1
        while not supply.exhausted and time.monotonic() < deadline:
            time.sleep(.001)
        assert supply.exhausted and len(calls) == 3
        supply.request_refresh()
        deadline = time.monotonic() + 1
        while supply.peek() is None and time.monotonic() < deadline:
            time.sleep(.001)
        assert supply.peek().code == '1234' and len(calls) == 4
    finally:
        supply.stop()
        supply.join()

def test_input_owners_have_no_owner_wakeup_callback(tmp_path, monkeypatch):
    school = School()
    captures = []
    class CapturedReader(ActivityPoller):
        def __init__(self, *args, **kwargs):
            captures.append(kwargs.get('on_update'))
            super().__init__(*args, **kwargs)
    monkeypatch.setattr(app, 'ActivityPoller', CapturedReader)
    def route(_session, method, url, **kwargs):
        return school.request(method, url, **kwargs)
    waits = []
    def pause(seconds):
        waits.append(seconds)
        raise KeyboardInterrupt
    with patch.object(requests.Session, 'request', route):
        assert app.run(app.Settings(state_dir=tmp_path),
                       environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                       recognize=lambda _: '1234', sleep=pause) == 130
    assert len(captures) == 2 and captures == [None, None]
    assert len(waits) == 1 and 4 <= waits[0] <= 6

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
    FakeMyActivitiesPoller.rows = []
    FakeMyActivitiesPoller.error = None
    FakeMyActivitiesPoller.starts = 0
    FakeMyActivitiesPoller.events = []
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeMyActivitiesPoller)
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

    class BusyHistory(FakeMyActivitiesPoller):
        def snapshot(self):
            return None if now[0] < start + .3 else super().snapshot()

    app.new_history_poller = BusyHistory
    try:
        assert execute(school, tmp_path, clock=lambda: now[0], sleep=wait,
                       background_poller=True, settings=Settings(
                           state_dir=tmp_path, prewarm=False, captcha_prefetch=False)) == 130
    finally:
        app.new_history_poller = FakeMyActivitiesPoller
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
    assert FakeMyActivitiesPoller.starts == 1
    assert len(FakePoller.instances) == 1
    assert FakeMyActivitiesPoller.events.count('history_stop') == 1  # final cleanup only
    assert not school.submitted
    # A failed reader never makes the main thread issue its own list/history query.
    assert not any(url.endswith(('queryActivityList.do', 'queryMyActivityList.do'))
                   for _, url, _ in school.requests)

def test_failed_history_refresh_keeps_the_list_owner_and_never_reads_synchronously(
        opening, tmp_path):
    start, now, school, wait = opening
    FakeMyActivitiesPoller.error = RemoteError('network_timeout')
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

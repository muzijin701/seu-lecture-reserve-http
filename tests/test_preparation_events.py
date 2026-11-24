"""Regression checks for event budgets and authentication ownership (ADR-0017)."""
import json
import threading
import time

import pytest
import requests

import seu_reserve.app as app
from seu_reserve.client import AuthenticationExpired, BusinessRejected, Client, RemoteError
from seu_reserve.poller import ActivityPoller, EVENT_ATTEMPTS
from seu_reserve.runtime import CaptchaSupply, PreparedCaptcha
from test_app import School, lecture, moment, run_constructed_opening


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
    import test_app
    original = test_app.run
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

    monkeypatch.setattr(test_app, 'run', run)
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
    import test_app
    orig_run = test_app.run

    def tracked_run(*args, **kwargs):
        orig_clock = kwargs['clock']
        def wrapped_clock():
            now_ref[0] = orig_clock()
            return now_ref[0]
        kwargs['clock'] = wrapped_clock
        return orig_run(*args, **kwargs)

    monkeypatch.setattr(test_app, 'run', tracked_run)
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
    from test_app import FakeHistoryPoller, FakePoller
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    for key, value in dict(instances=[], next_rows=list(school.activities), rows_override=None,
                           at_offset=0.0, next_error=None, persistent_error=None,
                           next_wake_once=False, on_timeout=None, error_retry_after=0.0,
                           error_server_directed=False, publish_on_start=False, withhold=True).items():
        monkeypatch.setattr(FakePoller, key, value)
    for key, value in dict(rows=[], error=None, reason=None, retry_after=0.0, server_directed=False).items():
        monkeypatch.setattr(FakeHistoryPoller, key, value)
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakeHistoryPoller.instances.clear()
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




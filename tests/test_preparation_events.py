"""Regression checks for event budgets and authentication ownership (ADR-0017)."""
import threading
import time

import requests

import seu_reserve.app as app
from seu_reserve.client import AuthenticationExpired, Client, RemoteError
from seu_reserve.poller import ActivityPoller, EVENT_ATTEMPTS
from seu_reserve.runtime import CaptchaSupply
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
    assert school.budgets == [3, 3, 3]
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
        reader.request_refresh()
        wait_for(lambda: len(calls) == 2 and reader.exhausted)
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
    school.activities = [lecture()]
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

import json
import threading
import time
from urllib.parse import urlsplit

import pytest
import requests

import seu_reserve.app as app
from seu_reserve.client import AuthenticationExpired, RemoteError
from seu_reserve.state import Task
from test_app import (FakeHistoryPoller, FakePoller, School, execute, lecture,
                      moment, native_activity, seed_opening_selection)
from test_unified_workers import install_reader_sessions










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
    assert not json.loads((tmp_path / 'task.json').read_text()).get('retry_at')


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
        saved = json.loads((tmp_path / 'task.json').read_text())
        assert saved['health']['phase'] != 'backoff'
        # No wait/backoff state is persisted: the failure only costs this round.
        assert 'cooldowns' not in saved
        assert not saved.get('retry_at') and not saved.get('retry_server')
        if endpoint == 'addReservation.do':
            assert saved['status'] == 'scanning'
        raise KeyboardInterrupt

    assert execute(school, tmp_path, sleep=stop) == 130


@pytest.mark.parametrize(('opening', 'age'), [(False, 9), (True, 7)])
def test_captcha_remains_usable_past_five_seconds_within_phase_timeout(tmp_path, monkeypatch, opening, age):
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
        monkeypatch.setattr(FakeHistoryPoller, key, value)
    monkeypatch.setattr(app, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app, 'new_history_poller', FakeHistoryPoller)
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
                    self.activities = [{**one, 'YYZT': '已预约'}, two]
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

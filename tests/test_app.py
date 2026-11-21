"""Application-level offline tests with an injected school service.

The helpers in this module are shared with other test modules (``from test_app import ...``),
so their names and call signatures are kept stable across the refactors.
"""

import base64
import json
import socket
import sys
import threading
import types
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from seu_reserve.app import (Settings, progress_rows, run, scan_delay)
from seu_reserve.client import (AuthenticationExpired, AuthenticationRejected, RemoteError)
from seu_reserve.model import moment, progress
from seu_reserve.poller import Snapshot


class School:
    """Controlled external HTTP service; never opens a socket."""

    def __init__(self, *, sms=False):
        self.sms = sms
        self.authenticated = False
        self.requests = []
        self.activities = []
        self.mine = []
        self.hdrs = []
        self.server_now = None
        self.submitted = []
        self.submit_timeout = False
        self.query_statuses = []
        self.submit_replies = []
        self.sms_sends = 0
        self.login_reply = None
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        path = urlsplit(url).path
        response = requests.Response()
        response.url = url
        response.status_code = 200
        payload = {"code": 0, "data": {}}
        if path.endswith('index.do') and self.authenticated:
            response._content = b'<script src="indexjsp.js"></script>'
            return response
        if path.endswith('index.do') or path.endswith('/casLogin') and method == 'GET':
            response.status_code = 302
            response.headers['Location'] = 'https://auth.seu.edu.cn/dist/#/login?service=https%3A%2F%2Fvpn.seu.edu.cn%2Fcallback'
        elif path == '/dist/':
            response._content = b'<html>CAS</html>'
            return response
        elif path.endswith('authConfig'):
            payload = {"code": 0, "data": {"security": {"csrfToken": "test-csrf"}, "isLogin": int(self.authenticated)}}
        elif path.endswith('getChiperKey'):
            public = self.key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
            payload = {"success": True, "publicKey": base64.urlsafe_b64encode(public).decode()}
        elif path.endswith('casLogin'):
            encrypted = kwargs['json'].get('mobileVerifyCode')
            if self.sms and encrypted:
                self.sms = self.key.decrypt(base64.b64decode(encrypted), padding.PKCS1v15()).decode() != '654321'
            payload = {"code": 502 if self.sms else 200, "success": not self.sms,
                       "redirectUrl": 'https%3A%2F%2Fvpn.seu.edu.cn%2Fcallback'}
            if self.login_reply is not None:
                payload = self.login_reply
        elif path.endswith('sendStage2Code'):
            assert kwargs['json'] == {'userId': 'test-user'}
            self.sms_sends += 1
            payload = {'code': 200}
        elif path.endswith('loginRedirect'):
            assert parse_qs(urlsplit(url).query)['redirectUrl'] == ['https://vpn.seu.edu.cn/callback']
            self.authenticated = True
        elif path.endswith('queryActivityList.do'):
            if self.query_statuses:
                response.status_code = self.query_statuses.pop(0)
            datas = {'hdlbList': self.activities}
            if self.hdrs:
                datas['hdrsList'] = self.hdrs
            if self.server_now is not None:
                datas['xtdqsj'] = self.server_now
            payload = {'code': 0, 'datas': datas}
        elif path.endswith('queryMyActivityList.do'):
            payload = {'code': 0, 'datas': {'wdhdList': self.mine}}
        elif path.endswith('vcode.do'):
            import io
            from PIL import Image
            image = io.BytesIO()
            Image.new('RGB', (50, 20), 'white').save(image, format='PNG')
            payload = {'code': 0, 'datas': {'vcode': 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()}}
        elif path.endswith('addReservation.do'):
            wid = kwargs['data']['wid']
            self.submitted.append(wid)
            if self.submit_timeout:
                raise requests.Timeout('SECRET must never enter logs')
            if self.submit_replies:
                payload = self.submit_replies.pop(0)
                response._content = json.dumps(payload).encode()
                return response
            self.mine.append({**next(row for row in self.activities if row.get('WID') == wid), 'HD_WID': wid})
            payload = {'code': 0, 'datas': 1}
        elif path.endswith('needCaptcha'):
            payload = {"code": 200}
        response._content = json.dumps(payload).encode()
        return response


def interrupted(_):
    raise KeyboardInterrupt


def lecture(wid='one', **changes):
    # Native school fields; history-oriented keywords are translated here for fixture brevity.
    title = changes.pop('HDMC', '测试讲座')
    category = changes.pop('HDLX_DISPLAY', '人文与科学素养系列讲座_心理健康')
    online = changes.pop('IS_ONLINE', True)
    start = changes.pop('KSSJ', '2030-01-01 10:00:00')
    end = changes.pop('JSSJ', '2030-01-01 11:00:00')
    if isinstance(title, str) and title and not title.startswith(('【线上】', '【线下】')):
        title = ('【线上】' if online is not False else '【线下】') + title
    row = {'WID': wid, 'HD_WID': wid, 'JZMC': title, 'JZXL_DISPLAY': category,
           'JZDD': '线上' if online is not False else '线下',
           'KSSJ': start, 'JSSJ': end, 'JZSJ': start, 'HDJSSJ': end,
           'YYKSSJ': '2029-12-31 19:00:00', 'YYJSSJ': '2030-01-01 09:00:00',
           'FBZT': '1', 'SFKSYY': 1, 'SFDK': '0', 'SFWY': '0'}
    row.update(changes)
    return row


def native_activity(wid='one', *, opens='2026-10-18 12:00:00',
                    closes='2026-10-18 13:00:00', **changes):
    from test_activities import activity
    return activity(wid, YYKSSJ=opens, YYJSSJ=closes, **changes)


def diagnostics_rows(directory):
    path = directory / 'diagnostics.jsonl'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def saved_task(directory):
    return json.loads((directory / 'task.json').read_text())


def seed_opening_selection(directory, *, start='2026-10-18T12:00:10+08:00'):
    from seu_reserve.state import Task
    task = Task(directory, 'test-user')
    task.data['selection'] = dict(updated_at=0, activities=[dict(
        wid='seeded', title='测试讲座', reason='reservation_not_started',
        reservation_start=start, reservation_end='2026-10-18T13:00:00+08:00')])
    task.save()
    task.close()


class FakePoller:
    """Constructed replacement for ``app.ActivityPoller`` (deterministic, no thread).

    The production reader only publishes a successful snapshot: a poll failure calls ``on_error``
    and keeps the previous snapshot. The class attributes are kept because other test modules
    configure the fake through them.
    """

    instances = []
    next_rows = []
    rows_override = None
    at_offset = 0.0
    next_error = None
    persistent_error = None
    next_wake_once = False
    on_timeout = None
    # Inert compatibility knobs for tests written against the old reader contract.
    error_retry_after = 0.0
    error_server_directed = False
    publish_on_start = True
    withhold = False

    def __init__(self, query, *, interval, clock, on_exit=None, on_error=None,
                 name='activity-poller', **_kwargs):
        self.query = query
        self.interval = interval
        self.clock = clock
        self.on_exit = on_exit
        self.on_error = on_error
        self.name = name
        self.running = False
        self.polls = 0
        self.in_flight_since = None
        self.auth_expired = False
        self.exhausted = False
        self._rows = list(FakePoller.next_rows)
        self._snapshot = None
        self._failed = False
        FakePoller.instances.append(self)

    def _take_error(self):
        error = FakePoller.persistent_error
        if error is None:
            error = FakePoller.next_error
            if error is not None:
                FakePoller.next_error = None
        return error

    def poll(self):
        self.polls += 1
        self.in_flight_since = self.clock()
        error = self._take_error()
        if error is not None:
            self.in_flight_since = None
            self._failed = True
            if isinstance(error, (AuthenticationExpired, AuthenticationRejected)):
                self.auth_expired = True
            if self.on_error is not None:
                self.on_error(error)
            return False
        self._failed = False
        rows = list(FakePoller.rows_override if FakePoller.rows_override is not None
                    else self._rows)
        now = self.clock() + FakePoller.at_offset
        self._snapshot = Snapshot(rows=rows, at=now, started=now, seconds=0.0)
        self.in_flight_since = None
        return True

    def snapshot(self):
        if FakePoller.withhold or self._failed:
            return self._snapshot
        rows = FakePoller.rows_override if FakePoller.rows_override is not None else self._rows
        now = self.clock() + FakePoller.at_offset
        self._snapshot = Snapshot(rows=list(rows), at=now, started=now, seconds=0.0)
        return self._snapshot

    def snapshot_with_version(self):
        return self.snapshot(), self.polls

    def snapshot_for_scan(self):
        return self.snapshot_with_version()

    def start(self):
        if self.running:
            return
        self.running = True
        if FakePoller.publish_on_start:
            self.poll()

    def stop(self, *, join=True):
        self.running = False
        if join:
            self.in_flight_since = None
        if self.on_exit is not None:
            self.on_exit()

    def request_refresh(self):
        if not self.running:
            return 0
        self.poll()
        return self.polls

    def reschedule(self):
        pass

    def wait_update(self, timeout, since=None):
        """Legacy helper kept for constructed tests that used the old reader wake-up."""
        if self.next_wake_once:
            self.next_wake_once = False
            return True
        if FakePoller.on_timeout is not None:
            FakePoller.on_timeout(timeout)
        return False


class FakeHistoryPoller:
    """Constructed event-driven "my activities" owner for offline tests.

    A failed refresh keeps the previous snapshot and only reports through ``on_error``; a new
    refresh after the failure succeeds again.
    """

    rows = []
    error = None
    reason = None
    seconds = 0.4
    retry_after = 0.0
    server_directed = False
    starts = 0
    events = []
    instances = []

    def __init__(self, query, *, interval, clock, on_exit=None, on_error=None, **_kwargs):
        self.query = query
        self.interval = interval
        self.clock = clock
        self.on_exit = on_exit
        self.on_error = on_error
        self.running = False
        self.polls = 0
        self.published = None
        self.in_flight_since = None
        self.auth_expired = False
        self.exhausted = False
        FakeHistoryPoller.instances.append(self)

    def start(self):
        if self.running:
            return
        self.running = True
        FakeHistoryPoller.starts += 1
        self.request_refresh()

    def request_refresh(self):
        if not self.running:
            return 0
        self.polls += 1
        error = FakeHistoryPoller.error
        if error is not None:
            if isinstance(error, BaseException):
                exc = error
            else:
                name = FakeHistoryPoller.reason or str(error)
                if name in ('AuthenticationExpired', 'authentication_expired'):
                    exc = AuthenticationExpired('authentication_expired')
                else:
                    exc = RemoteError(name)
            if isinstance(exc, (AuthenticationExpired, AuthenticationRejected)):
                self.auth_expired = True
            if self.on_error is not None:
                self.on_error(exc)
            return self.polls
        self.published = Snapshot(rows=list(FakeHistoryPoller.rows), at=self.clock(),
                                  started=self.clock(), seconds=FakeHistoryPoller.seconds)
        return self.polls

    def snapshot(self):
        return self.published

    def snapshot_with_version(self):
        return self.published, self.polls

    def snapshot_for_scan(self):
        return self.snapshot_with_version()

    def stop(self, *, join=True):
        self.running = False
        FakeHistoryPoller.events.append('history_stop')
        if self.on_exit is not None:
            self.on_exit()

    def reschedule(self):
        pass


def execute(school, directory, **options):
    """Run one scan through the injected school, returning the process exit code.

    Accepted options are the keywords of :func:`seu_reserve.app.run` plus ``settings``. The
    direct adapter (``background_poller=False``) is the default so single-round tests stay
    deterministic; background runs install the constructed pollers above.
    """
    options.setdefault('clock', lambda: moment('2026-10-18 12:00:00').timestamp())
    options.setdefault('sleep', interrupted)
    options.setdefault('notify', lambda _: None)
    options.setdefault('prompt', interrupted)
    options.setdefault('recognize', lambda image: '1234')
    # The background poller adds real threads and requests; tests exercise it explicitly.
    options.setdefault('background_poller', False)
    if options['background_poller'] and options['sleep'] is interrupted:
        def phase_sleep(seconds):
            if FakePoller.on_timeout is not None:
                FakePoller.on_timeout(seconds)
            else:
                interrupted(seconds)
        options['sleep'] = phase_sleep
    session = options.pop('session', school)
    settings = options.pop('settings', Settings(state_dir=directory))
    environ = options.pop(
        'environ', {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'})
    import seu_reserve.app as app_module
    from unittest.mock import patch

    def invoke():
        if (options['background_poller'] and isinstance(app_module.ActivityPoller, type)
                and issubclass(app_module.ActivityPoller, FakePoller)):
            from concurrent.futures import Future
            # Constructed clocks/readers use immediate jobs; production threads get their own
            # real-thread coverage in test_unified_workers.
            class ConstructedCaptcha(app_module.CaptchaWorker):
                def __init__(self, on_update):
                    self.number = 0
                    self._current = None
                    self.on_update = on_update

                def submit(self, prepare, *, generation):
                    self.number += 1
                    self.generation = generation
                    self._current = Future()
                    try:
                        self._current.set_result(prepare())
                    except BaseException as exc:
                        self._current.set_exception(exc)
                    self.on_update()

                def close(self):
                    pass

            with patch.object(app_module, 'CaptchaWorker', ConstructedCaptcha):
                return run(settings, session=session, environ=environ, **options)
        return run(settings, session=session, environ=environ, **options)

    if (options['background_poller'] and isinstance(app_module.ActivityPoller, type)
            and issubclass(app_module.ActivityPoller, FakePoller)
            and app_module.new_history_poller.__module__ == 'seu_reserve.app'):
        class ConstructedHistory(FakeHistoryPoller):
            def __init__(self, query, **kwargs):
                super().__init__(query, **kwargs)
                self.source = app_module.Client(school, {}, interrupted, lambda _: None)

            def request_refresh(self):
                if not self.running:
                    return 0
                self.polls += 1
                try:
                    rows = self.source.mine()
                except Exception as exc:
                    if isinstance(exc, (AuthenticationExpired, AuthenticationRejected)):
                        self.auth_expired = True
                    if self.on_error is not None:
                        self.on_error(exc)
                    return self.polls
                self.published = Snapshot(rows=list(rows), at=self.clock(),
                                          started=self.clock(),
                                          seconds=FakeHistoryPoller.seconds)
                return self.polls

        with patch.object(app_module, 'new_history_poller', ConstructedHistory):
            return invoke()
    return invoke()


def cas_login_payloads(school):
    return [kwargs['json'] for method, url, kwargs in school.requests
            if method == 'POST' and url.endswith('casLogin')]


# --------------------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------------------

def test_sms_authentication_never_queries_or_submits_business(tmp_path):
    school = School(sms=True)
    notifications = []
    result = run(Settings(state_dir=tmp_path), background_poller=False, session=school,
                 environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                 prompt=interrupted, notify=notifications.append)
    assert result == 130
    assert 'authentication_required' in notifications
    assert not any('/modules/hdyy/' in url for _, url, _ in school.requests)


@pytest.mark.parametrize('check_only', [False, True])
def test_initial_gateway_dns_failure_restarts_authentication_through_app(tmp_path, check_only, capsys):
    class GatewaySchool(School):
        def __init__(self):
            super().__init__()
            self.mounts = []
            self.gateway_attempts = []

        def mount(self, prefix, adapter):
            self.mounts.append((prefix, adapter))

        def request(self, method, url, **kwargs):
            if url.startswith('https://vpn.seu.edu.cn/'):
                self.gateway_attempts.append(bool(self.mounts))
                if not self.mounts:
                    raise requests.ConnectionError(socket.gaierror('SECRET DNS failure'))
            return super().request(method, url, **kwargs)

    school = GatewaySchool()
    school.activities = [lecture()]
    school.submit_timeout = True
    options = dict(session=school, background_poller=False,
                   environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password',
                            'SEU_VPN_IP': '192.0.2.1'}, sleep=interrupted, prompt=interrupted,
                   recognize=lambda _: '1234', notify=lambda _: None)
    result = run(Settings(state_dir=tmp_path), check_only=check_only, **options)
    assert result == (0 if check_only else 130)
    assert school.gateway_attempts[0] is False
    assert all(school.gateway_attempts[1:])
    assert [prefix for prefix, _ in school.mounts] == [
        'https://vpn.seu.edu.cn/', 'https://vpn.seu.edu.cn:443/']
    assert school.mounts[0][1] is school.mounts[1][1]
    assert school.submitted == ([] if check_only else ['one'])
    assert 'SECRET' not in capsys.readouterr().out


def test_explicit_bad_credentials_stop_without_repeated_login(tmp_path):
    school = School()
    school.login_reply = {'code': 500, 'info': '用户名或密码错误'}
    events = []
    assert execute(school, tmp_path, notify=events.append) == 1
    assert events == ['authentication_rejected']
    lines = (tmp_path / 'events.log').read_text().splitlines()
    assert sum(line.split(' ', 1)[-1] == 'event=authentication_rejected' for line in lines) == 1
    saved = saved_task(tmp_path)
    assert 'authentication_rejected' in saved['alerts']
    assert 'task_failed' not in saved['alerts']
    assert len([url for method, url, _ in school.requests
                if method == 'POST' and url.endswith('casLogin')]) == 1

    # A restart rejected again writes one event line but sends no duplicate alert mail.
    rejected = School()
    rejected.login_reply = {'code': 500, 'info': '用户名或密码错误'}
    before = (tmp_path / 'events.log').read_text()
    assert execute(rejected, tmp_path, notify=events.append) == 1
    appended = (tmp_path / 'events.log').read_text()[len(before):]
    assert appended.count('event=authentication_rejected') == 1
    assert events == ['authentication_rejected']


def test_sms_is_only_sent_on_user_command_and_challenge_email_is_not_repeated(tmp_path):
    school = School(sms=True)
    school.activities = [lecture()]
    answers = iter(['send', '111111', '654321'])
    events = []
    assert execute(school, tmp_path, prompt=lambda _: next(answers), notify=events.append) == 130
    assert school.sms_sends == 1
    assert events == ['authentication_required']
    assert 'event=reservation_succeeded' in (tmp_path / 'events.log').read_text()


def test_unknown_authentication_challenge_waits_without_business_requests(tmp_path):
    school = School()
    school.login_reply = {'code': 499, 'info': 'unmodeled challenge'}
    events = []
    assert execute(school, tmp_path, notify=events.append) == 130
    assert events == ['authentication_required']
    assert not school.submitted


@pytest.mark.parametrize('mail', [
    {'SMTP_USERNAME': 'sender@gmail.com'},
    {'SMTP_PASSWORD': 'SECRET-app-password'},
    {'SMTP_USERNAME': '@gmail.com', 'SMTP_PASSWORD': 'SECRET-app-password'},
    {'SMTP_USERNAME': 'sender@@gmail.com', 'SMTP_PASSWORD': 'SECRET-app-password'},
    {'SMTP_USERNAME': 'sender@sub.qq.com', 'SMTP_PASSWORD': 'SECRET'},
    {'SMTP_USERNAME': 'sender@qq.com.evil.test', 'SMTP_PASSWORD': 'SECRET'},
    {'SMTP_USERNAME': 'sender@foxmail.com', 'SMTP_PASSWORD': 'SECRET'},
    {'SMTP_USERNAME': 'sender@example.org', 'SMTP_PASSWORD': 'SECRET-app-password'},
    {'SMTP_USERNAME': 'sender@gmail.com', 'SMTP_PASSWORD': 'SECRET-app-password', 'MAIL_TO': 'invalid'},
    {'SMTP_PORT': 'SECRET-invalid-port'},
    {'SMTP_PORT': '587'},
    {'SMTP_HOST': 'smtp.example.org', 'MAIL_FROM': 'sender@example.org',
     'MAIL_TO': 'receiver@example.org', 'SMTP_PORT': 'SECRET-invalid-port'},
    {'SMTP_HOST': 'smtp.example.org', 'MAIL_FROM': 'sender@example.org',
     'MAIL_TO': 'receiver@example.org', 'SMTP_USERNAME': 'SECRET-user'},
])
def test_invalid_mail_configuration_explains_startup_failure_without_network(tmp_path, capsys, mail):
    school = School()
    env = {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'SECRET-password', **mail}
    assert run(Settings(state_dir=tmp_path), background_poller=False, session=school, environ=env) == 1
    output = capsys.readouterr().out
    assert 'event=mail_configuration_invalid' in output
    assert all(key in output for key in ('.env', 'SMTP_HOST', 'MAIL_FROM', 'MAIL_TO'))
    assert 'SECRET' not in output
    assert not school.requests


@pytest.mark.parametrize('mail', [{}, {
    'SMTP_HOST': '', 'SMTP_PORT': '465', 'SMTP_USERNAME': '',
    'SMTP_PASSWORD': '', 'MAIL_FROM': '', 'MAIL_TO': '',
}])
def test_no_mail_configuration_still_books_and_records_success(tmp_path, monkeypatch, capsys, mail):
    def unexpected_smtp(*args, **kwargs):
        pytest.fail('disabled mail must not open an SMTP connection')
    monkeypatch.setattr('smtplib.SMTP_SSL', unexpected_smtp)
    school = School()
    school.activities = [lecture()]
    env = {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password', **mail}
    assert run(Settings(state_dir=tmp_path), background_poller=False, session=school, environ=env,
               recognize=lambda _: '1234', sleep=interrupted, clock=lambda: 1000) == 130
    assert school.submitted == ['one']
    assert saved_task(tmp_path)['status'] == 'scanning'
    assert 'event=reservation_succeeded' in capsys.readouterr().out
    assert 'event=reservation_succeeded' in (tmp_path / 'events.log').read_text()


@pytest.mark.parametrize('username', [None, 'sender@gmail.com', 'sender@qq.com',
                                     'sender@163.com', 'sender@126.com'])
def test_default_email_contains_only_event_and_mail_failure_does_not_repeat_booking(
        tmp_path, monkeypatch, capsys, username):
    messages = []
    logins = []

    class SMTP:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ('smtp.example.org', 2465)
            assert kwargs['context'].check_hostname

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, username, password):
            logins.append((username, password))

        def send_message(self, message):
            messages.append(message)
            raise OSError('SECRET mail password')

    monkeypatch.setattr('smtplib.SMTP_SSL', SMTP)

    class FailedAfterBooking(School):
        fail_activities = True

        def request(self, method, url, **kwargs):
            if self.fail_activities and self.submitted and url.endswith('queryActivityList.do'):
                raise OSError('SECRET disk or network failure')
            return super().request(method, url, **kwargs)

    school = FailedAfterBooking()
    school.activities = [lecture(HDMC='PRIVATE TITLE')]
    env = {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password',
           'SMTP_HOST': 'smtp.example.org', 'SMTP_PORT': '2465',
           'MAIL_FROM': 'sender@example.org', 'MAIL_TO': 'receiver@example.org'}
    if username:
        env.update(SMTP_USERNAME=username, SMTP_PASSWORD='private-mail-password')
    assert run(Settings(state_dir=tmp_path), background_poller=False, session=school, environ=env,
               recognize=lambda _: '1234', sleep=lambda _: None, clock=lambda: 1000) == 1
    assert len(messages) == 1
    assert logins == ([(username, 'private-mail-password')] if username else [])
    assert messages[0]['From'] == 'sender@example.org'
    assert messages[0]['To'] == 'receiver@example.org'
    body = messages[0].get_content()
    assert '不再自动预约' in body and '需要你操作' in body and '进度：' in body
    assert 'PRIVATE TITLE' not in body
    assert '事件：' not in body and '本地状态命令' not in body
    assert 'SECRET' not in capsys.readouterr().out
    assert 'event=notification_failed' in (tmp_path / 'events.log').read_text()
    school.fail_activities = False
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']


def test_success_mail_is_sent_asynchronously_when_enabled(tmp_path):
    school = School()
    school.activities = [lecture()]
    events = []
    sent = threading.Event()

    def notify(event):
        events.append(event)
        sent.set()

    assert execute(school, tmp_path, settings=Settings(state_dir=tmp_path, mail_success=True),
                   notify=notify) == 130
    assert sent.wait(2)
    assert events == ['reservation_succeeded']


# --------------------------------------------------------------------------------------
# Read-only checks
# --------------------------------------------------------------------------------------

def test_read_only_check_fetches_captcha_without_creating_task_or_submitting(tmp_path):
    school = School()
    school.activities = [lecture()]
    directory = tmp_path / 'unused-state'
    assert execute(school, directory, check_only=True) == 0
    assert school.submitted == []
    assert any(urlsplit(url).path.endswith('vcode.do') for _, url, _ in school.requests)
    assert not directory.exists()


@pytest.mark.parametrize('endpoint, stage', [
    ('index.do', 'authentication'),
    ('queryMyActivityList.do', 'my_activities'),
    ('queryActivityList.do', 'activities'),
    ('vcode.do', 'captcha'),
])
def test_read_only_http_failure_reports_stage_and_status_without_response_data(
        tmp_path, capsys, endpoint, stage):
    class FailedSchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if urlsplit(url).path.endswith(endpoint):
                response.status_code = 502
                response._content = b'SECRET response'
            return response

    school = FailedSchool()
    directory = tmp_path / 'unused-state'
    assert execute(school, directory, check_only=True) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        f'event=task_failed stage={stage} reason=http_failure http_status=502')
    assert not directory.exists()
    assert not school.submitted


@pytest.mark.parametrize('error, reason', [
    (requests.exceptions.SSLError, 'tls_failure'),
    (requests.exceptions.ProxyError, 'proxy_failure'),
    (requests.Timeout, 'network_timeout'),
    (requests.ConnectionError, 'connection_failure'),
    (requests.RequestException, 'network_failure'),
])
def test_read_only_network_failure_reports_safe_reason(tmp_path, capsys, error, reason):
    class FailedSchool(School):
        def request(self, method, url, **kwargs):
            assert kwargs['verify'] is True
            raise error('SECRET URL, account, password and ticket')

    directory = tmp_path / 'unused-state'
    assert execute(FailedSchool(), directory, check_only=True) == 1
    extra = ' host=ehall.seu.edu.cn tls_reason=unknown' if error is requests.exceptions.SSLError else ''
    assert capsys.readouterr().out == f'event=task_failed stage=authentication reason={reason}{extra}\n'
    assert not directory.exists()


@pytest.mark.parametrize('tls_reason, proxy_used', [
    ('CERTIFICATE_VERIFY_FAILED', False),
    ('UNSAFE_LEGACY_RENEGOTIATION_DISABLED', False),
    ('UNEXPECTED_EOF_WHILE_READING', True),
    ('DH_KEY_TOO_SMALL', False),
    ('SSLV3_ALERT_HANDSHAKE_FAILURE', True),
    ('TLSV1_ALERT_PROTOCOL_VERSION', False),
    ('WRONG_VERSION_NUMBER', True),
])
def test_read_only_tls_diagnostic_does_not_expose_proxy_or_exception(
        tmp_path, capsys, monkeypatch, tls_reason, proxy_used):
    with requests.Session() as session:
        session.trust_env = False
        if proxy_used:
            session.proxies = {'https': 'http://SECRET:SECRET@proxy.example:1234'}

        def fail(request, **kwargs):
            assert kwargs['verify'] is True
            assert bool(requests.utils.select_proxy(request.url, kwargs['proxies'])) == proxy_used
            raise requests.exceptions.SSLError(f'[SSL: {tls_reason}] SECRET URL and ticket')

        monkeypatch.setattr(session, 'send', fail)
        directory = tmp_path / 'unused-state'
        assert run(Settings(state_dir=directory), background_poller=False, session=session,
                   environ={}, check_only=True) == 1
    assert capsys.readouterr().out == (
        'event=task_failed stage=authentication reason=tls_failure host=ehall.seu.edu.cn '
        f'tls_reason={tls_reason.lower()} proxy_used={str(proxy_used).lower()}\n')
    assert not directory.exists()


@pytest.mark.parametrize('error', [ValueError, OSError])
def test_read_only_local_error_does_not_echo_exception(tmp_path, capsys, monkeypatch, error):
    def fail(_):
        raise error('SECRET input')
    monkeypatch.setattr('seu_reserve.client.Client.mine', fail)
    assert execute(School(), tmp_path / 'unused-state', check_only=True) == 1
    assert capsys.readouterr().out == (
        f'event=task_failed stage=my_activities reason={error.__name__}\n')


def test_read_only_check_passes_cas_browser_user_agent_requirement(tmp_path, capsys):
    class BrowserOnlySchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if urlsplit(url).path == '/dist/':
                if not kwargs.get('headers', {}).get('User-Agent', '').startswith('Mozilla/5.0'):
                    response.status_code = 403
            return response

    school = BrowserOnlySchool()
    assert execute(school, tmp_path / 'unused-state', check_only=True) == 0
    assert 'event=read_only_complete' in capsys.readouterr().out
    assert not school.submitted


# --------------------------------------------------------------------------------------
# Submission results and run log
# --------------------------------------------------------------------------------------

def test_successful_receipt_records_confirmed_reservation_and_views(tmp_path):
    school = School()
    school.activities = [lecture(), lecture('two')]
    events = []
    assert execute(school, tmp_path, notify=events.append) == 130
    assert school.submitted == ['one']
    assert events == []
    saved = saved_task(tmp_path)
    assert saved['version'] == 3
    assert saved['status'] == 'scanning' and saved['activity'] == ''
    confirmed = saved['confirmed_reservations']
    assert set(confirmed) == {'one'}
    assert confirmed['one']['title'] == '【线上】测试讲座'
    assert confirmed['one']['category'] == '人文与科学素养系列讲座_心理健康'
    assert (tmp_path / 'events.log').read_text().count('event=reservation_succeeded') == 1
    my_rows = saved['my_activities_snapshot']['rows']
    assert any(row['wid'] == 'one' and row['status'] == 'reserved' for row in my_rows)
    run_log = saved['run_log']
    assert [entry['kind'] for entry in run_log[:2]] == ['task', 'auth']
    assert run_log[0]['outcome'] == 'started'
    assert run_log[1]['outcome'] == 'success'
    submission = next(entry for entry in run_log if entry['kind'] == 'submission')
    assert submission['outcome'] == 'success'
    assert submission['endpoint'] == 'addReservation.do'
    assert all(entry['kind'] in ('task', 'auth', 'submission', 'notice', 'request_error')
               for entry in run_log)

    # A restart must not resubmit the confirmed lecture.
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']


def test_activities_and_my_activities_snapshots_follow_the_contract(tmp_path):
    school = School()
    activity = native_activity(wid='open', YYRS=3, HDZRS=10)
    school.activities = [activity]
    school.mine = [{**native_activity(wid='booked', YYRS=1, HDZRS=10),
                    'HD_WID': 'booked', 'YY_WID': 'reservation-1',
                    'SFDK': '0', 'SFWY': '0'}]
    assert execute(school, tmp_path) == 130
    saved = saved_task(tmp_path)
    activities = saved['activities_snapshot']
    assert activities['at'] > 0 and len(activities['rows']) == 1
    row = activities['rows'][0]
    assert set(row) == {'wid', 'title', 'category', 'start', 'end', 'location', 'online',
                        'reservation_start', 'reservation_end', 'availability', 'taken',
                        'capacity', 'remaining', 'reserved'}
    assert row['wid'] == 'open' and row['availability'] == 'candidate'
    assert row['taken'] == 3 and row['capacity'] == 10 and row['remaining'] == 7
    mine = saved['my_activities_snapshot']
    assert mine['at'] > 0 and len(mine['rows']) == 1
    booked = mine['rows'][0]
    assert set(booked) == {'wid', 'title', 'category', 'start', 'end', 'location', 'online',
                           'status', 'counted'}
    assert booked['wid'] == 'booked' and booked['status'] == 'reserved' and booked['counted'] is True


@pytest.mark.parametrize('reply, outcome', [
    ({'code': 0, 'datas': 1}, 'success'),
    ({'code': '0', 'datas': '1'}, 'success'),
    ({'code': 0}, 'rejected'),
    ({'datas': 1}, 'rejected'),
    ({'code': 1, 'datas': 1}, 'rejected'),
    ({'code': 0, 'datas': 0}, 'rejected'),
    ({'code': False, 'datas': 1}, 'rejected'),
])
def test_only_code_and_datas_together_confirm_a_reservation(tmp_path, reply, outcome):
    school = School()
    school.activities = [lecture(), lecture('two')]
    school.submit_replies = [reply]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']
    saved = saved_task(tmp_path)
    entry = next(item for item in saved['run_log'] if item['kind'] == 'submission')
    assert entry['outcome'] == outcome
    if outcome == 'success':
        assert 'one' in saved['confirmed_reservations']
    else:
        assert not saved['confirmed_reservations']
        assert saved['status'] == 'scanning' and saved['activity'] == ''


def test_rejected_receipt_keeps_message_private_and_redacts_response(tmp_path):
    school = School()
    school.activities = [native_activity()]
    school.submit_replies = [{'code': -1, 'msg': '学校的新提示',
                              'datas': {'ticket': 'SECRET-ticket', 'count': 2,
                                        'echo': '1234', 'password': 'test-password'},
                              'debugException': None}]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']
    saved = saved_task(tmp_path)
    entry = next(item for item in saved['run_log'] if item['kind'] == 'submission')
    assert entry['outcome'] == 'rejected' and entry['http_status'] == 200
    assert entry['message'] == '学校的新提示'
    stored = saved['school_responses']['addReservation.do']['body']
    assert stored == {'code': -1, 'msg': '学校的新提示',
                      'datas': {'ticket': '[已脱敏]', 'count': 2,
                                'echo': '[已脱敏]', 'password': '[已脱敏]'},
                      'debugException': None}
    assert 'SECRET' not in (tmp_path / 'task.json').read_text()
    assert '验证码' not in json.dumps(saved, ensure_ascii=False)


def test_not_started_receipt_is_retried_on_the_next_round(tmp_path):
    school = School()
    school.activities = [native_activity()]
    school.submit_replies = [{'code': 500, 'msg': '活动尚未开始预约'}]
    assert execute(school, tmp_path,
                   sleep=lambda seconds: None if len(school.submitted) < 2 else interrupted(seconds),
                   stop=lambda: False) == 130
    assert school.submitted == ['one', 'one']
    saved = saved_task(tmp_path)
    outcomes = [entry['outcome'] for entry in saved['run_log'] if entry['kind'] == 'submission']
    assert outcomes[0] == 'not_started'
    assert outcomes[-1] == 'success'
    replies = [row for row in diagnostics_rows(tmp_path) if row['event'] == 'submission_reply']
    assert [row['outcome'] for row in replies] == ['not_started', 'success']


def test_transport_failure_records_request_error_and_does_not_confirm(tmp_path):
    class TimeoutSchool(School):
        attempts = 0

        def request(self, method, url, **kwargs):
            if url.endswith('addReservation.do'):
                type(self).attempts += 1
                raise requests.Timeout('private detail')
            return super().request(method, url, **kwargs)

    school = TimeoutSchool()
    school.activities = [lecture()]
    assert execute(school, tmp_path) == 130
    assert school.attempts == 1
    assert school.submitted == []
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and saved['activity'] == ''
    assert not saved['confirmed_reservations']
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert errors and errors[-1]['endpoint'] == 'addReservation.do'
    assert errors[-1]['message'] == 'network_timeout'
    assert saved.get('retry_at') is None and saved.get('pending') is None


@pytest.mark.parametrize('before_send', [False, True], ids=['tcp-connect-timeout', 'tls-timeout'])
def test_connection_failure_does_not_leave_the_task_pending(tmp_path, before_send):
    class ConnectTimeoutSchool(School):
        attempts = 0

        def request(self, method, url, **kwargs):
            if url.endswith('addReservation.do'):
                self.attempts += 1
                if before_send:
                    raise RemoteError('network_timeout', request_not_sent=True)
                raise requests.exceptions.ConnectTimeout('SECRET connect timeout')
            return super().request(method, url, **kwargs)

    school = ConnectTimeoutSchool()
    school.activities = [lecture()]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    assert school.attempts == 1
    assert school.submitted == []
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and not saved['activity']
    assert not saved['confirmed_reservations']
    error = next(entry for entry in saved['run_log'] if entry['kind'] == 'request_error')
    assert error['request_not_sent'] is True


def test_success_reply_survives_restart_without_resubmission(tmp_path):
    school = School()
    first, conflicting = lecture('one'), lecture('two')
    school.activities = [first, conflicting]
    receipt = {'code': 0, 'msg': '成功', 'datas': 1, 'debugException': None}
    school.submit_replies = [receipt]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    state = tmp_path / 'task.json'
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and not saved.get('holds')
    assert 'one' in saved['confirmed_reservations']
    assert saved['my_activities_snapshot']['rows'][0]['wid'] == 'one'
    assert 'event=reservation_succeeded' in (tmp_path / 'events.log').read_text()

    school.activities = [conflicting]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']
    assert saved_task(tmp_path)['status'] == 'scanning'


# --------------------------------------------------------------------------------------
# Selection, conflicts and response validation
# --------------------------------------------------------------------------------------

def test_school_reservation_fields_preserve_conflicts_including_touching_times(tmp_path):
    school = School()
    school.mine = [{'WID': 'reservation-row', 'HD_WID': 'old', 'YY_WID': 'reservation-id',
                    'FBZT': '1', 'SFDK': '1', 'SFWY': '0',
                    'JZXL_DISPLAY': '人文与科学素养系列讲座_心理健康',
                    'JZSJ': '2030-01-01 09:00:00', 'HDJSSJ': '2030-01-01 10:00:00'}]
    school.activities = [lecture('touching'),
                         lecture('later', KSSJ='2030-01-01 11:00:00', JSSJ='2030-01-01 12:00:00')]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    assert school.submitted == ['later']


def test_school_cancelled_activity_does_not_block_booking(tmp_path):
    school = School()
    school.mine = [{'WID': 'reservation-row', 'HD_WID': 'one', 'FBZT': '-1'}]
    school.activities = [lecture()]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    assert school.submitted == ['one']


@pytest.mark.parametrize('changes', [{'FBZT': 'unknown'}, {'HD_WID': None}, {'HD_WID': None},
                                     {'JZSJ': 'invalid'}, {'HDJSSJ': None}])
def test_unknown_school_reservation_fields_still_block_submission(tmp_path, changes):
    school = School()
    school.mine = [{'WID': 'reservation-row', 'HD_WID': 'old', 'FBZT': '1',
                    'JZSJ': '2030-01-01 09:00:00', 'HDJSSJ': '2030-01-01 10:00:00', **changes}]
    school.activities = [lecture()]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    assert not school.submitted


@pytest.mark.parametrize('payload', [
    {'code': False, 'datas': {'hdlbList': [lecture()]}},
    {'code': 0, 'datas': {'hdlbList': None}},
    {'code': 0, 'datas': {'hdlbList': [lecture()], 'total': 2}},
])
def test_invalid_business_response_never_allows_submission(tmp_path, payload):
    class InvalidSchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if url.endswith('queryActivityList.do'):
                response._content = json.dumps(payload).encode()
            return response

    school = InvalidSchool()
    school.activities = [lecture()]
    assert execute(school, tmp_path, sleep=interrupted) == 130
    assert school.submitted == []


@pytest.mark.parametrize('changes, filters, mine', [
    ({'HDLX_DISPLAY': '未允许类别'}, {'titles': ('测试讲座',)}, []),
    ({'IS_ONLINE': False, 'JZDD': '无锡校区教室'}, {'titles': ('测试讲座',)}, []),
    ({}, {'titles': ('其他标题',)}, []),
    ({}, {'online': False}, []),
    ({'IS_ONLINE': False, 'JZDD': '无锡校区教室'}, {'offline': False, 'campuses': ('无锡校区',)}, []),
    ({'KSSJ': 'invalid'}, {}, []),
    ({}, {}, [{**lecture('old'), 'JSSJ': '2030-01-01 10:00:00',
               'KSSJ': '2030-01-01 09:00:00'}]),
    ({}, {}, [{**lecture('old'), 'KSSJ': 'unknown'}]),
    ({}, {}, [{**lecture('old'), 'HD_WID': None}]),
])
def test_all_filters_and_conflict_uncertainty_block_booking(tmp_path, changes, filters, mine):
    school = School()
    school.activities = [lecture(**changes)]
    school.mine = mine
    assert execute(school, tmp_path, settings=Settings(state_dir=tmp_path, **filters),
                   sleep=interrupted) == 130
    assert school.submitted == []


def test_category_order_precedes_time_and_title_order(tmp_path):
    school = School()
    school.activities = [lecture('early', HDMC='first title',
                                 HDLX_DISPLAY='人文与科学素养系列讲座_法律'),
                         lecture('late', HDMC='second title', KSSJ='2030-01-02 10:00:00',
                                 JSSJ='2030-01-02 11:00:00')]
    settings = Settings(state_dir=tmp_path, titles=('【线上】first title', '【线上】second title'))
    assert execute(school, tmp_path, settings=settings) == 130
    assert school.submitted == ['late']


def test_corrupt_checkpoint_stops_before_any_network_request(tmp_path):
    school = School()
    (tmp_path / 'task.json').write_text('{invalid')
    assert execute(school, tmp_path) == 1
    assert not school.requests


@pytest.mark.parametrize('version', [1, 2, 4])
def test_older_or_unknown_task_versions_are_rejected(tmp_path, version):
    school = School()
    (tmp_path / 'task.json').write_text(json.dumps(
        {'version': version, 'account': 'x', 'status': 'scanning', 'activity': ''}))
    assert execute(school, tmp_path) == 1
    assert not school.requests


@pytest.mark.parametrize('target', [
    'http://auth.seu.edu.cn/unsafe', 'https://attacker.example/collect?ticket=SECRET',
    'https://auth.seu.edu.cn@attacker.example/collect', 'https://auth.seu.edu.cn:8443/collect',
])
def test_redirects_cannot_send_credentials_or_tickets_to_untrusted_origins(tmp_path, target, capsys):
    class RedirectSchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if url.endswith('index.do'):
                response.headers['Location'] = target
            return response

    school = RedirectSchool()
    assert execute(school, tmp_path, sleep=interrupted) == 1
    assert len(school.requests) == 1
    assert 'SECRET' not in capsys.readouterr().out


def test_gateway_steps_and_application_cas_reuse_preserve_service_but_use_https(tmp_path, capsys):
    class GatewaySchool(School):
        application_ready = False

        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            path = urlsplit(url).path
            if path.endswith('loginRedirect'):
                response.status_code = 302
                query = urlencode({'nextService': 'auth/authCheck', 'taskId': 'test-task',
                                   'data': json.dumps({'env': {'need': True},
                                                       'ticket': 'SIMULATED_TICKET'})})
                response.headers['Location'] = 'https://vpn.seu.edu.cn/callback?' + query
            elif (path.endswith('index.do') and self.authenticated
                  and not self.application_ready):
                response.status_code = 302
                response.headers['Location'] = 'https://auth.seu.edu.cn/dist/#/login?' + urlencode(
                    {'service': 'http://ehall.seu.edu.cn/app'})
            elif path.endswith('verifyTgt'):
                assert kwargs['json']['service'] == 'http://ehall.seu.edu.cn/app'
                self.application_ready = True
                response._content = json.dumps(
                    {'code': 201,
                     'redirectUrl': 'http://ehall.seu.edu.cn/gsapp/sys/yddjzxxtjappseu/*default/index.do?ticket=SIMULATED_TICKET'}).encode()
            elif path.endswith('reportEnv'):
                assert kwargs['json']['ticket'] == 'SIMULATED_TICKET'
                assert kwargs['json']['env']['endpoint']['device']['type'] == 'browser'
            return response

    school = GatewaySchool()
    school.activities = [lecture()]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']
    assert any(url.endswith('reportEnv') for _, url, _ in school.requests)
    assert any(url.endswith('auth/authCheck') for _, url, _ in school.requests)
    assert all(url.startswith('https://') and kwargs['verify']
               for _, url, kwargs in school.requests)
    assert 'SIMULATED_TICKET' not in capsys.readouterr().out


def test_withdrawn_record_does_not_block_a_conflicting_candidate(tmp_path):
    school = School()
    school.activities = [lecture('new')]
    school.mine = [{**lecture('old'), 'HD_WID': 'old', 'FBZT': '-1'}]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['new']


def test_ocr_model_is_warmed_once_before_the_first_submission(tmp_path, monkeypatch):
    created = []

    class Engine:
        def __init__(self, show_ad=False):
            assert show_ad is False
            created.append('engine')

        def classification(self, image):
            return '1234'

    fake = types.ModuleType('ddddocr')
    fake.DdddOcr = Engine
    monkeypatch.setitem(sys.modules, 'ddddocr', fake)
    school = School()
    school.activities = [lecture()]
    assert execute(school, tmp_path, recognize=None) == 130
    assert created == ['engine']
    assert school.submitted == ['one']
    lines = [json.loads(line) for line in
             (tmp_path / 'diagnostics.jsonl').read_text().splitlines()]
    warm = [line for line in lines if line['event'] == 'ocr_ready']
    assert len(warm) == 1 and warm[0]['duration_seconds'] >= 0
    started = next(line for line in lines if line['event'] == 'submission_started')
    assert warm[0]['at'] <= started['at']
    assert started['captcha_seconds'] >= 0
    assert started['ocr_seconds'] >= 0


def test_non_ascii_ocr_is_retried_without_submitting(tmp_path):
    school = School()
    school.activities = [lecture()]
    assert execute(school, tmp_path, recognize=lambda _: '中文验证码') == 130
    assert school.submitted == []


# --------------------------------------------------------------------------------------
# Query failure alerts
# --------------------------------------------------------------------------------------

def test_query_failure_alerts_once_after_five_minutes_and_recovery_clears_it(tmp_path):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    school.query_statuses = [503] * 400
    events, delays = [], []
    now = 1000.0

    def wait(seconds):
        nonlocal now
        delays.append(seconds)
        now += seconds
        if events or len(delays) > 200:
            raise KeyboardInterrupt

    assert execute(school, tmp_path, notify=events.append, sleep=wait, clock=lambda: now) == 130
    assert events == ['query_failure']
    assert delays and max(delays) <= 6.5 and 1 not in delays
    saved = saved_task(tmp_path)
    assert saved['query_failure_since'] == 1000 and 'query_failure' in saved['alerts']
    school.query_statuses = []
    delays.clear()

    def stop(seconds):
        delays.append(seconds)
        raise KeyboardInterrupt

    assert execute(school, tmp_path, notify=events.append, sleep=stop, clock=lambda: now) == 130
    assert events == ['query_failure']
    assert 'event=query_recovered' in (tmp_path / 'events.log').read_text()
    recovered = saved_task(tmp_path)
    assert 'query_failure_since' not in recovered
    assert 'query_failure' not in recovered.get('alerts', {})


def test_unsupported_activity_schema_alerts_instead_of_looking_like_empty_list(tmp_path):
    school = School()
    school.activities = [{**lecture(), 'JZMC': 42}]
    events = []
    waits = []

    def stop_after_three(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise KeyboardInterrupt

    assert execute(school, tmp_path, notify=events.append, sleep=stop_after_three) == 130
    assert events == []
    assert school.submitted == []


# --------------------------------------------------------------------------------------
# Opening preparation (constructed readers, deterministic clock)
# --------------------------------------------------------------------------------------

def run_constructed_opening(school, directory, monkeypatch, *, opening='2026-10-18 12:00:10',
                            clock_start=None, stop_after=None, session=None):
    """Run one deterministic opening scan with the constructed readers installed."""
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    seed_opening_selection(directory, start=moment(opening).isoformat(timespec='seconds'))
    FakePoller.instances.clear()
    FakePoller.rows_override = None
    FakePoller.at_offset = 0.0
    FakePoller.next_error = None
    FakePoller.persistent_error = None
    FakePoller.next_wake_once = False
    FakePoller.withhold = False
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    FakeHistoryPoller.events = []
    FakeHistoryPoller.starts = 0
    rows = [native_activity(opens=opening, closes='2030-01-01 09:00:00', SFKSYY=0,
                            YYRS=0, HDZRS=10)]
    FakePoller.next_rows = list(rows)
    school.activities = list(rows)
    now = [clock_start if clock_start is not None else moment(opening).timestamp() - 10]
    waits = []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(seconds, 0.0)
        if stop_after is not None and len(waits) >= stop_after:
            raise KeyboardInterrupt
        if school.submitted:
            raise KeyboardInterrupt

    FakePoller.on_timeout = wait
    try:
        result = execute(school, directory, clock=lambda: now[0], sleep=wait,
                         background_poller=True, settings=Settings(state_dir=directory),
                         **({'session': session} if session is not None else {}))
    finally:
        FakePoller.on_timeout = None
        FakePoller.next_rows = []
        FakePoller.rows_override = None
    return result, waits


def test_fast_opening_warms_the_submission_session_and_prefetches_once(tmp_path, monkeypatch):
    school = School()
    assert run_constructed_opening(school, tmp_path, monkeypatch)[0] == 130
    start = moment('2026-10-18 12:00:10').timestamp()
    lines = diagnostics_rows(tmp_path)
    warmed = [line for line in lines if line['event'] == 'main_session_warmed']
    assert len(warmed) == 1
    assert warmed[0]['at'] - start == pytest.approx(-10.0, abs=.2)
    prefetch = next(line for line in lines if line['event'] == 'captcha_prefetch_started')
    history = next(line for line in lines if line['event'] == 'prewarm_history_requested')
    assert lines.index(history) < lines.index(prefetch) < lines.index(warmed[0])
    submitted = next(line for line in lines if line['event'] == 'submission_started')
    assert submitted['captcha_source'] == 'prefetch'
    # The captcha owner's connection time is separate from the submission's own connection time.
    assert 'captcha_connect_seconds' in submitted
    reply = next(line for line in lines if line['event'] == 'submission_reply')
    assert 'connect_seconds' in reply
    assert school.submitted == ['one']


def test_captcha_prefetch_starts_at_fast_opening_and_keeps_its_budget(tmp_path, monkeypatch):
    timeouts = []

    class TimedSchool(School):
        def request(self, method, url, **kwargs):
            if url.endswith('vcode.do'):
                timeouts.append(kwargs.get('timeout'))
            return super().request(method, url, **kwargs)

    school = TimedSchool()
    assert run_constructed_opening(school, tmp_path, monkeypatch)[0] == 130
    lines = diagnostics_rows(tmp_path)
    started = [line for line in lines if line['event'] == 'captcha_prefetch_started']
    assert len(started) == 1 and started[0]['attempt'] == 1
    assert started[0]['lead_seconds'] == pytest.approx(10.0, abs=0.2)
    assert timeouts and timeouts[0] == pytest.approx(10.0)
    prefetched = [line for line in lines if line['event'] == 'captcha_prefetched']
    assert prefetched and prefetched[0]['lead_seconds'] == pytest.approx(10.0, abs=0.3)
    submitted = [line for line in lines if line['event'] == 'submission_started']
    assert submitted and submitted[0]['captcha_source'] == 'prefetch'
    assert school.submitted == ['one']


def test_captcha_prefetch_failure_is_retried_before_the_opening(tmp_path, monkeypatch):
    attempts = {'vcode': 0}

    class FlakyCaptcha(School):
        def request(self, method, url, **kwargs):
            if url.endswith('vcode.do'):
                attempts['vcode'] += 1
                if attempts['vcode'] == 1:
                    raise requests.Timeout('constructed prefetch failure')
            return super().request(method, url, **kwargs)

    school = FlakyCaptcha()
    assert run_constructed_opening(school, tmp_path, monkeypatch)[0] == 130
    lines = diagnostics_rows(tmp_path)
    failed = [line for line in lines if line['event'] == 'captcha_prefetch_failed']
    assert failed and failed[0]['attempt'] == 1
    assert any(line['event'] == 'captcha_prefetched' for line in lines)
    submitted = [line for line in lines if line['event'] == 'submission_started']
    assert submitted and submitted[0]['captcha_source'] == 'prefetch'
    assert school.submitted == ['one']


def test_rejected_prefetched_captcha_falls_back_to_a_fresh_fetch(tmp_path):
    school = School()
    school.activities = [native_activity(SFKSYY=0)]
    school.submit_replies = [{'code': 1, 'msg': '验证码错误'}]
    now = [moment('2026-10-18 11:59:57').timestamp()]

    def clock():
        return now[0]

    def wait(seconds):
        now[0] += max(seconds, 0.0)
        if len(school.submitted) >= 2 or len(school.requests) > 500:
            raise KeyboardInterrupt

    assert execute(school, tmp_path, clock=clock, sleep=wait) == 130
    lines = diagnostics_rows(tmp_path)
    sources = [line['captcha_source'] for line in lines
               if line['event'] == 'submission_started']
    assert sources[:2] == ['prefetch', 'fresh']
    assert school.submitted == ['one', 'one']
    assert len([1 for _, url, _ in school.requests if url.endswith('vcode.do')]) >= 2


def test_preparation_targets_the_next_not_yet_open_lecture(tmp_path):
    from test_activities import activity
    school = School()
    school.activities = [
        activity('full', HDZRS=100, YYRS=100, YYKSSJ='2026-10-18 12:00:00',
                 YYJSSJ='2026-10-18 12:10:00'),
        activity('open', YYKSSJ='2026-10-18 12:00:05', YYJSSJ='2026-10-18 13:00:00', SFKSYY=0),
    ]
    opening_start = moment('2026-10-18 12:00:00').timestamp()
    open_start = moment('2026-10-18 12:00:05').timestamp()
    now = [moment('2026-10-18 11:59:57').timestamp()]

    def clock():
        return now[0]

    def wait(seconds):
        now[0] += max(seconds, 0.0)
        if school.submitted:
            raise KeyboardInterrupt

    assert execute(school, tmp_path, clock=clock, sleep=wait) == 130
    lines = diagnostics_rows(tmp_path)
    assert school.submitted == ['open']
    assert any(line['event'] == 'captcha_prefetched' for line in lines)
    started = [line for line in lines
               if line['event'] == 'submission_started' and line['wid'] == 'open']
    assert started and started[0]['captcha_source'] == 'prefetch'
    assert started[0]['at'] >= open_start - .1
    assert not any(line['event'] == 'prewarm_history_requested' and line['at'] >= opening_start
                   for line in lines)


# --------------------------------------------------------------------------------------
# Background readers, phase behaviour and reader shutdown
# --------------------------------------------------------------------------------------

def test_normal_background_readers_publish_views_without_main_queries(tmp_path, monkeypatch):
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakePoller.next_rows = [lecture()]
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.at_offset = 0.0
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    FakeHistoryPoller.starts = 0
    school = School()
    school.activities = list(FakePoller.next_rows)
    assert execute(school, tmp_path, background_poller=True,
                   stop=lambda: bool(school.submitted)) == 130
    assert school.submitted == ['one']
    saved = saved_task(tmp_path)
    assert saved['activities_snapshot']['rows'][0]['wid'] == 'one'
    my_rows = saved['my_activities_snapshot']['rows']
    assert any(row['wid'] == 'one' and row['status'] == 'reserved' for row in my_rows)
    # All list reads were served from background owners, not the main thread's session.
    assert not any(url.endswith('queryActivityList.do') for _, url, _ in school.requests)
    assert FakeHistoryPoller.starts == 1


def test_reader_failure_is_only_reported_in_the_run_log(tmp_path, monkeypatch):
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakePoller.next_rows = []
    FakePoller.rows_override = None
    FakePoller.next_error = requests.Timeout('constructed list failure')
    FakePoller.withhold = False
    FakePoller.at_offset = 0.0
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    FakeHistoryPoller.starts = 0
    now = [1000.0]
    waits = []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(seconds, 1.0)
        if len(waits) >= 3:
            raise KeyboardInterrupt

    school = School()
    assert execute(school, tmp_path, background_poller=True, clock=lambda: now[0],
                   sleep=wait, settings=Settings(state_dir=tmp_path, prewarm=False,
                                                 captcha_prefetch=False)) == 130
    assert len(FakePoller.instances) == 1
    assert FakeHistoryPoller.starts == 1
    saved = saved_task(tmp_path)
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert any(entry.get('endpoint') == 'queryActivityList.do' for entry in errors)
    assert saved['status'] == 'scanning'
    assert not saved.get('retry_at')


def test_a_failing_history_owner_never_becomes_a_sync_main_query(tmp_path, monkeypatch):
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakePoller.next_rows = [lecture()]
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.at_offset = 0.0
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = RemoteError('network_timeout')
    now = [1000.0]
    waits = []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(seconds, 1.0)
        if len(waits) >= 4:
            raise KeyboardInterrupt

    school = School()
    assert execute(school, tmp_path, background_poller=True, clock=lambda: now[0],
                   sleep=wait, settings=Settings(state_dir=tmp_path, prewarm=False,
                                                 captcha_prefetch=False)) == 130
    assert not school.submitted
    assert not any(url.endswith('queryMyActivityList.do') for _, url, _ in school.requests)
    assert all(seconds > 0 for seconds in waits)
    saved = saved_task(tmp_path)
    assert not saved.get('retry_at')
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert any(entry.get('endpoint') == 'queryMyActivityList.do' for entry in errors)


def test_phase_change_does_not_add_a_history_query(tmp_path, monkeypatch):
    import seu_reserve.app as app_module

    class CountingHistory(FakeHistoryPoller):
        refreshes = 0

        def request_refresh(self):
            type(self).refreshes += 1
            return super().request_refresh()

    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', CountingHistory)
    FakePoller.instances.clear()
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.at_offset = 0.0
    FakeHistoryPoller.rows = []
    CountingHistory.refreshes = 0
    CountingHistory.starts = 0
    school = School()
    start = moment('2026-10-18 12:04:58').timestamp()
    # The normal phase resumes 5 min after the reservation start, i.e. at 12:05:00 (slow -> normal).
    school.activities = [{**native_activity(opens='2026-10-18 12:00:00',
                                            closes='2030-01-01 09:00:00', SFKSYY=0),
                          'YYRS': '10', 'HDZRS': '10'}]
    FakePoller.next_rows = school.activities
    now, waits = [start], []

    def stop(seconds):
        waits.append(seconds)
        now[0] += max(seconds, 0.0)
        if now[0] > start + 5 or len(waits) >= 10:
            raise KeyboardInterrupt

    FakePoller.on_timeout = stop
    try:
        assert execute(school, tmp_path, clock=lambda: now[0], sleep=stop,
                       background_poller=True,
                       settings=Settings(state_dir=tmp_path, prewarm=False,
                                         captcha_prefetch=False)) == 130
    finally:
        FakePoller.on_timeout = None
    assert now[0] > start + 2
    # Authentication is the only baseline refresh event here (slow -> normal adds none).
    assert CountingHistory.refreshes == 1


def test_old_snapshot_remains_usable_without_a_sync_fallback(tmp_path, monkeypatch):
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.next_rows = [lecture()]
    FakePoller.at_offset = -300
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    seed_opening_selection(tmp_path, start='2026-10-18T12:01:00+08:00')
    school = School()
    school.activities = list(FakePoller.next_rows)
    start = moment('2026-10-18 12:00:40').timestamp()
    now, waits = [start], []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(seconds, 0.0)
        if len(waits) >= 4:
            raise KeyboardInterrupt

    res = execute(school, tmp_path, clock=lambda: now[0], sleep=wait, background_poller=True,
                  settings=Settings(state_dir=tmp_path, prewarm=False, captcha_prefetch=False))
    assert res == 130
    # Only the input owner replaces this result; its age never blocks a main-thread submission.
    assert school.submitted == ['one']
    assert not any(url.endswith('queryActivityList.do') for _, url, _ in school.requests)


def test_in_flight_reader_is_not_replaced_until_its_request_finishes(tmp_path, monkeypatch):
    """An expired reader whose request has not returned keeps the endpoint until it finishes."""
    import seu_reserve.app as app_module

    class ExpiringPoller(FakePoller):
        created = 0

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            ExpiringPoller.created += 1
            self.index = ExpiringPoller.created

    monkeypatch.setattr(app_module, 'ActivityPoller', ExpiringPoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeHistoryPoller)
    FakePoller.instances.clear()
    FakePoller.on_timeout = None
    FakePoller.rows_override = None
    FakePoller.next_rows = []
    FakePoller.next_error = None
    FakePoller.withhold = False
    FakePoller.at_offset = 0.0
    FakeHistoryPoller.rows = []
    FakeHistoryPoller.error = None
    FakeHistoryPoller.starts = 0
    ExpiringPoller.created = 0
    now = [moment('2026-10-18 12:00:00').timestamp()]
    waits = []

    def wait(seconds):
        waits.append(seconds)
        now[0] += max(0, seconds)
        if len(waits) == 1:
            # The first reader discovers the expired login while its request is still in flight.
            assert len(FakePoller.instances) == 1
            FakePoller.instances[0].auth_expired = True
            FakePoller.instances[0].in_flight_since = now[0]
        if len(waits) == 2:
            # The owner re-authenticates but must not replace the draining reader yet.
            assert len(FakePoller.instances) == 1
            FakePoller.instances[0].in_flight_since = None
        if len(waits) >= 5:
            raise KeyboardInterrupt

    FakePoller.on_timeout = wait
    try:
        assert execute(School(), tmp_path, clock=lambda: now[0], sleep=wait,
                       background_poller=True,
                       settings=Settings(state_dir=tmp_path, prewarm=False,
                                         captcha_prefetch=False)) == 130
    finally:
        FakePoller.on_timeout = None
    assert len(FakePoller.instances) >= 2
    assert FakePoller.instances[0].index == 1
    assert FakePoller.instances[1].index == 2


def test_scan_delay_uses_random_phases_and_wakes_at_each_boundary(monkeypatch):
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module.random, 'uniform', lambda low, high: high)
    start = moment('2030-01-01 10:00:00').timestamp()
    details = [dict(title='讲座', reason='reservation_not_started',
                    reservation_start='2030-01-01T10:00:00+08:00',
                    reservation_end='2030-01-01T12:00:00+08:00')]
    assert scan_delay(details, start - 100, 0, 5) == (6, False)
    assert scan_delay(details, start - 31, 0.2, 5) == (5.8, False)
    assert scan_delay(details, start - 30, 0, 5) == (6, False)
    assert scan_delay(details, start - 10.02, 0, 5)[0] == pytest.approx(.02, abs=1e-6)
    assert scan_delay(details, start - 10, 0, 5) == (.10, True)
    assert scan_delay(details, start, 0.4, 5) == (0, True)
    assert scan_delay(details, start + 9.98, 0, 5)[0] == pytest.approx(.02, abs=1e-6)
    assert scan_delay(details, start + 10, 0, 5) == (1.5, True)
    assert scan_delay(details, start + 100, .4, 5) == (1.1, True)
    assert scan_delay(details, start + 299.8, 0, 5)[0] == pytest.approx(.2, abs=1e-6)
    assert scan_delay(details, start + 300, 0, 5) == (6, False)
    assert scan_delay([], start, 0, 5) == (6, False)
    known = [(start, start + 600)]
    assert scan_delay([], start - 10, 0, 5, known) == (.10, True)
    assert scan_delay([], start + 10, 0, 5, known) == (1.5, True)
    assert scan_delay([], start + 300, 0, 5, known) == (6, False)


def test_random_schedule_uses_both_ends_of_each_range_and_prioritizes_overlaps(monkeypatch):
    import seu_reserve.app as app_module
    windows = [(1000, 1300), (1080, 1380)]
    draws = []

    def low(lower, upper):
        draws.append((lower, upper))
        return lower

    monkeypatch.setattr(app_module.random, 'uniform', low)
    assert scan_delay([], 1000, 0, 5, windows) == (.05, True)
    assert scan_delay([], 1040, 0, 5, windows) == (.5, True)
    assert scan_delay([], 1075, 0, 5, windows) == (.05, True)
    assert scan_delay([], 1380, 100, 5, windows) == (0, False)
    assert draws == [(.05, .1), (.5, 1.5), (.05, .1), (4, 6)]
    assert scan_delay([], 1020, 0, 5, [(1000, 1020)]) == (4, False)


def test_opening_targets_retire_only_on_explicit_evidence_and_keep_missing_siblings():
    from seu_reserve.app import merge_openings, opening_windows
    start = moment('2030-01-01 10:00:00').timestamp()
    assert merge_openings({}, None, start) == {}
    base = dict(title='同名讲座', reason='candidate',
                reservation_start='2030-01-01T10:00:00+08:00',
                reservation_end='2030-01-01T12:00:00+08:00')
    known = merge_openings({}, [{**base, 'wid': 'a'}, {**base, 'wid': 'b'}], start)
    known = merge_openings(known, [{**base, 'wid': 'a', 'reason': 'already_reserved'}], start)
    assert opening_windows(list(known.values())) == [(start, start + 300)]
    known = merge_openings(known, [], start)
    assert 'b' in known
    known = merge_openings(known, [{**base, 'wid': 'b', 'reason': 'invalid_activity_time'}], start)
    assert known['b']['reason'] == 'candidate'
    known = merge_openings(known, [{**base, 'wid': 'b', 'reason': 'title_not_selected'}], start)
    assert not opening_windows(list(known.values()))
    assert not merge_openings(known, [], start + 302)


def test_check_reuses_persisted_cas_cookies_without_a_second_sms(tmp_path):
    from seu_reserve.state import TRUST_COOKIES_FILE, load_trust_cookies

    class TrustedCampusSchool(School):
        """Campus-direct CAS SPA: persisted TGT enables the explicit verifyTgt silent login."""

        service = 'http://ehall.seu.edu.cn/gsapp/sys/yddjzxxtjappseu/*default/index.do'
        entry = 'https://ehall.seu.edu.cn/gsapp/sys/yddjzxxtjappseu/*default/index.do'

        def __init__(self):
            super().__init__()
            self.cookies = requests.cookies.RequestsCookieJar()
            self.verify_tgt_calls = 0

        def request(self, method, url, **kwargs):
            path = urlsplit(url).path
            tail = path.rsplit('/', 1)[-1]
            has_tgt = any(cookie.name == 'TGT' for cookie in self.cookies)
            if tail == 'index.do' and method == 'GET':
                self.requests.append((method, url, kwargs))
                response = requests.Response()
                response.url = url
                if self.authenticated:
                    response.status_code = 200
                    response._content = b'<script src="indexjsp.js"></script>'
                else:
                    response.status_code = 302
                    response.headers['Location'] = ('https://auth.seu.edu.cn/dist/#/login?'
                                                    + urlencode({'service': self.service}))
                return response
            if path.startswith('/dist/'):
                self.requests.append((method, url, kwargs))
                response = requests.Response()
                response.url = url
                response.status_code = 200
                response._content = b'<html>CAS</html>'
                return response
            if tail == 'verifyTgt' and method == 'POST':
                self.verify_tgt_calls += 1
                self.requests.append((method, url, kwargs))
                payload = ({'success': 1, 'code': 201,
                            'redirectUrl': quote(self.service, safe='')}
                           if has_tgt else {'success': 0, 'code': 500})
                response = requests.Response()
                response.url = url
                response.status_code = 200
                response._content = json.dumps(payload).encode()
                return response
            if tail == 'loginRedirect':
                self.requests.append((method, url, kwargs))
                self.authenticated = True
                response = requests.Response()
                response.url = url
                response.status_code = 302
                response.headers['Location'] = self.entry + '?ticket=SYNTHETIC'
                return response
            if tail == 'casLogin' and method == 'POST':
                self.requests.append((method, url, kwargs))
                self.cookies.set('TGT', 'tgt-value', domain='auth.seu.edu.cn', path='/',
                                 secure=True)
                self.cookies.set('JSESSIONID', 'jsession-value', domain='ehall.seu.edu.cn',
                                 path='/', expires=moment('2030-01-01 10:00:00').timestamp())
                response = requests.Response()
                response.url = url
                response.status_code = 200
                response._content = json.dumps(
                    {'code': 200, 'redirectUrl': quote(self.service, safe='')}).encode()
                return response
            return super().request(method, url, **kwargs)

    settings = Settings(state_dir=tmp_path, trust_device=True)
    first = TrustedCampusSchool()
    assert execute(first, tmp_path, settings=settings, check_only=True) == 0
    assert first.verify_tgt_calls == 0
    assert cas_login_payloads(first)
    stored = load_trust_cookies(tmp_path, account='test-user')
    assert [item['name'] for item in stored] == ['TGT', 'JSESSIONID']
    assert stored[0]['domain'] == 'auth.seu.edu.cn' and stored[0]['secure'] is True
    assert stored[1]['domain'] == 'ehall.seu.edu.cn'
    assert (tmp_path / TRUST_COOKIES_FILE).exists()

    second = TrustedCampusSchool()
    assert execute(second, tmp_path, settings=settings, check_only=True) == 0
    assert second.verify_tgt_calls == 1
    assert cas_login_payloads(second) == []
    verify = [kwargs['json'] for method, url, kwargs in second.requests
              if method == 'POST' and url.endswith('verifyTgt')]
    assert verify == [{'service': TrustedCampusSchool.service, 'loginType': 'account'}]

    third = TrustedCampusSchool()
    assert execute(third, tmp_path, settings=Settings(state_dir=tmp_path, trust_device=False),
                   check_only=True) == 0
    assert third.verify_tgt_calls == 0
    assert cas_login_payloads(third)

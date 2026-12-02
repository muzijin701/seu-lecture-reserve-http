"""Shared fake school services, readers, web harnesses, and fixture builders for offline tests."""

import base64
import json
import queue
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from seu_reserve.accounts import AccountInput, Accounts
from seu_reserve.admin import hash_password
from seu_reserve.app import Settings, run
from seu_reserve.client import AuthenticationExpired, AuthenticationRejected, Client, RemoteError
from seu_reserve.config import AppConfig, ConfigStore, DataLocation, SmtpConfig
from seu_reserve.manager import Manager
from seu_reserve.model import SERIES_CATEGORIES, moment
from seu_reserve.poller import Snapshot
from seu_reserve.state import Task
from seu_reserve.web import create_app


OPEN = moment('2029-12-31 19:00:00').timestamp()
CLOSE = moment('2030-01-01 09:00:00').timestamp()

SECRET = 'synthetic-school-secret'
ADMIN_PASSWORD = 'synthetic-admin-password'
ADMIN_MAP = {'admin': hash_password(ADMIN_PASSWORD)}
CAMPUSES = ['九龙湖校区', '四牌楼校区', '丁家桥校区', '无锡校区', '苏州校区']
MAIL_SHARED = {'SMTP_HOST': 'smtp.example.com', 'SMTP_PORT': '465',
               'SMTP_USERNAME': 'sender@example.com', 'SMTP_PASSWORD': 'synthetic-mail-secret',
               'MAIL_FROM': 'sender@example.com'}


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


class ActivitySchool(School):
    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        if urlsplit(url).path.endswith('addReservation.do') and self.mine:
            self.mine[-1].update(SFDK='0', SFWY='0')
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


def activity(wid='native', **changes):
    # Constructed values, using the field names and types observed in the school response.
    return {'WID': wid, 'JZMC': '【线上】测试讲座', 'JZXL_DISPLAY': SERIES_CATEGORIES[0],
            'JZDD': '腾讯会议', 'JZSJ': '2030-01-01 10:00:00',
            'HDJSSJ': '2030-01-01 11:00:00', 'FBZT': '1', 'SFKSYY': 1,
            'YYKSSJ': '2029-12-31 19:00:00', 'YYJSSJ': '2030-01-01 09:00:00',
            **changes}


def native_activity(wid='one', *, opens='2026-10-18 12:00:00',
                    closes='2026-10-18 13:00:00', **changes):
    return activity(wid, YYKSSJ=opens, YYJSSJ=closes, **changes)


def attended(count=8):
    """Valid reservations spread across the four formal goal categories."""
    return [lecture(f'mine-{i}', SFDK='1',
                    HDLX_DISPLAY=SERIES_CATEGORIES[i % 4],
                    KSSJ=f'2020-01-{i + 1:02} 10:00:00', JSSJ=f'2020-01-{i + 1:02} 11:00:00')
            for i in range(count)]


def diagnostics_rows(directory):
    path = directory / 'diagnostics.jsonl'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def saved_task(directory):
    return json.loads((directory / 'task.json').read_text(encoding='utf-8'))


def seed_opening_selection(directory, *, start='2026-10-18T12:00:10+08:00'):
    task = Task(directory, 'test-user')
    task.data['selection'] = dict(updated_at=0, activities=[dict(
        wid='seeded', title='测试讲座', reason='reservation_not_started',
        reservation_start=start, reservation_end='2026-10-18T13:00:00+08:00')])
    task.save()
    task.close()


def install_reader_sessions(monkeypatch, school, calls):
    class ReadSession:
        def request(self, method, url, **kwargs):
            endpoint = urlsplit(url).path.rsplit('/', 1)[-1]
            assert endpoint in ('queryActivityList.do', 'queryMyActivityList.do')
            calls.append((endpoint, threading.current_thread().name, threading.get_ident(), kwargs['timeout']))
            return school.request(method, url, **kwargs)

        def close(self):
            pass

    def clone(client):
        return Client(ReadSession(), client.environ, client.prompt, client.notify,
                      diagnostic=client.diagnostic)

    monkeypatch.setattr(Client, 'clone_readonly', clone)


class FakePoller:
    """Constructed replacement for ``app.ActivityPoller`` (deterministic, no thread)."""

    instances = []
    next_rows = []
    rows_override = None
    at_offset = 0.0
    next_error = None
    persistent_error = None
    next_wake_once = False
    on_timeout = None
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


class FakeMyActivitiesPoller:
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
        FakeMyActivitiesPoller.instances.append(self)

    def start(self):
        if self.running:
            return
        self.running = True
        FakeMyActivitiesPoller.starts += 1
        self.request_refresh()

    def request_refresh(self):
        if not self.running:
            return 0
        self.polls += 1
        error = FakeMyActivitiesPoller.error
        if error is not None:
            if isinstance(error, BaseException):
                exc = error
            else:
                name = FakeMyActivitiesPoller.reason or str(error)
                if name in ('AuthenticationExpired', 'authentication_expired'):
                    exc = AuthenticationExpired('authentication_expired')
                else:
                    exc = RemoteError(name)
            if isinstance(exc, (AuthenticationExpired, AuthenticationRejected)):
                self.auth_expired = True
            if self.on_error is not None:
                self.on_error(exc)
            return self.polls
        self.published = Snapshot(rows=list(FakeMyActivitiesPoller.rows), at=self.clock(),
                                  started=self.clock(), seconds=FakeMyActivitiesPoller.seconds)
        return self.polls

    def snapshot(self):
        return self.published

    def snapshot_with_version(self):
        return self.published, self.polls

    def snapshot_for_scan(self):
        return self.snapshot_with_version()

    def stop(self, *, join=True):
        self.running = False
        FakeMyActivitiesPoller.events.append('history_stop')
        if self.on_exit is not None:
            self.on_exit()

    def reschedule(self):
        pass


def execute(school, directory, **options):
    """Run one scan through the injected school, returning the process exit code."""
    options.setdefault('clock', lambda: moment('2026-10-18 12:00:00').timestamp())
    options.setdefault('sleep', interrupted)
    options.setdefault('notify', lambda _: None)
    options.setdefault('prompt', interrupted)
    options.setdefault('recognize', lambda image: '1234')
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

    def invoke():
        if (options['background_poller'] and isinstance(app_module.ActivityPoller, type)
                and issubclass(app_module.ActivityPoller, FakePoller)):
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
        class ConstructedMyActivities(FakeMyActivitiesPoller):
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
                                          seconds=FakeMyActivitiesPoller.seconds)
                return self.polls

        with patch.object(app_module, 'new_history_poller', ConstructedMyActivities):
            return invoke()
    return invoke()


def run_constructed_opening(school, directory, monkeypatch, *, opening='2026-10-18 12:00:10',
                            clock_start=None, stop_after=None, session=None):
    """Run one deterministic opening scan with the constructed readers installed."""
    import seu_reserve.app as app_module
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', FakeMyActivitiesPoller)
    seed_opening_selection(directory, start=moment(opening).isoformat(timespec='seconds'))
    FakePoller.instances.clear()
    FakePoller.rows_override = None
    FakePoller.at_offset = 0.0
    FakePoller.next_error = None
    FakePoller.persistent_error = None
    FakePoller.next_wake_once = False
    FakePoller.withhold = False
    FakeMyActivitiesPoller.rows = []
    FakeMyActivitiesPoller.error = None
    FakeMyActivitiesPoller.events = []
    FakeMyActivitiesPoller.starts = 0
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


def account_data(number='10001', **changes):
    return AccountInput(username=number, name='测试账号 ' + number, password=SECRET, **changes)


class FakeProcess:
    def __init__(self, **kwargs):
        self.alive = False
        self.args = kwargs['args']

    def start(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        if self.args[-1].is_set():
            self.alive = False

    def terminate(self):
        self.alive = False

    kill = terminate

    def close(self):
        pass


class FakeQueue(queue.Queue):
    def close(self):
        pass


class FakeContext:
    Queue = FakeQueue
    Event = threading.Event
    Process = FakeProcess


def make_manager(accounts, shared=None, clock=None):
    manager = Manager(accounts, {} if shared is None else shared) if clock is None else \
        Manager(accounts, {} if shared is None else shared, clock=clock)
    manager.context = FakeContext()
    return manager


def make_config_store(root, *, mode='server', host=None, port=8080, admins=None, shared=None):
    shared = shared or {}
    smtp = SmtpConfig(
        host=shared.get('SMTP_HOST', ''),
        port=int(shared.get('SMTP_PORT') or 465),
        username=shared.get('SMTP_USERNAME', ''),
        password=shared.get('SMTP_PASSWORD', ''),
        mail_from=shared.get('MAIL_FROM', ''),
    )
    config = AppConfig(
        mode=mode,
        host=host if host is not None else ('127.0.0.1' if mode == 'local' else '0.0.0.0'),
        port=port,
        vpn_ip=shared.get('SEU_VPN_IP', '121.249.14.2'),
        smtp=smtp,
        admins={} if mode == 'local' else (dict(ADMIN_MAP) if admins is None else dict(admins)),
    )
    store = ConfigStore(DataLocation(root, 'portable'))
    store._write_locked(config)
    return store, config


@contextmanager
def web_client(tmp_path, shared=None, *, authenticated=True, mode='server', admins=None):
    root = tmp_path / 'data'
    store, config = make_config_store(root, mode=mode, admins=admins, shared=shared)
    accounts = Accounts(root)
    manager = make_manager(accounts, config.shared_environ())
    app = create_app(accounts, store, config=config, manager=manager)
    base_url = 'http://127.0.0.1' if mode == 'local' else 'http://testserver'
    with TestClient(app, base_url=base_url) as client:
        if authenticated:
            if mode == 'local':
                token = app.state.local_auth.launch_token
                redirect = client.get('/?token=' + token, follow_redirects=False)
                assert redirect.status_code == 303
                session = client.get('/api/session')
                assert session.status_code == 200
                client.headers['X-CSRF-Token'] = session.json()['csrf']
            else:
                login = client.post('/api/login', json={'username': 'admin', 'password': ADMIN_PASSWORD})
                assert login.status_code == 200
                client.headers['X-CSRF-Token'] = login.json()['csrf']
        yield client, accounts, manager


def until(check, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.03)
    raise AssertionError('offline worker did not reach its expected state')

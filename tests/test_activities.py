"""Activity parsing, filtering, conflict checks, goal progress, and display projections."""

import json
from urllib.parse import urlsplit
from urllib.parse import quote, urlencode, urlsplit
import hashlib

import pytest
import requests

from seu_reserve.app import Settings
from seu_reserve.model import Lecture, SERIES_CATEGORIES, moment
import seu_reserve.app as app_module
import seu_reserve.client as client_module
from seu_reserve.client import AuthenticationRejected, Client, ENTRY, RemoteError
from seu_reserve.model import moment
from seu_reserve.model import moment, reservation_display
from seu_reserve.model import (COFFEE_CATEGORY, GOAL_CATEGORIES, SERIES_CATEGORIES,
                               category_name, confirmed_reservation, moment, progress,
                               test_notice as is_test_notice)
from seu_reserve.poller import Snapshot

from fakes import ActivitySchool, CLOSE, FakeMyActivitiesPoller, FakePoller, OPEN, School, activity, attended, execute, interrupted, lecture, native_activity, saved_task, seed_opening_selection

def test_native_open_activity_is_submitted_then_confirmed_by_activity_id(tmp_path, capsys):
    school = ActivitySchool()
    school.activities = [activity()]
    events = []
    assert execute(school, tmp_path, clock=lambda: OPEN, notify=events.append) == 130
    assert school.submitted == ['native']
    submits = [kwargs for method, url, kwargs in school.requests if url.endswith('addReservation.do')]
    assert submits and submits[0]['timeout'] == 10
    assert events == []
    assert 'event=reservation_succeeded' in capsys.readouterr().out
    assert not (tmp_path / 'events.log').exists()
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'scanning' and not saved['activity']

def test_confirmed_target_ends_the_opening_window_while_other_categories_are_needed(tmp_path, monkeypatch):
    import seu_reserve.app as app_module
    from seu_reserve.poller import Snapshot
    from fakes import FakeMyActivitiesPoller, FakePoller
    school = ActivitySchool()
    school.activities = [activity()]
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(FakePoller, 'instances', [])
    monkeypatch.setattr(FakePoller, 'snapshot', lambda self: Snapshot(rows=school.activities, at=OPEN))
    monkeypatch.setattr(FakeMyActivitiesPoller, 'snapshot', lambda self: Snapshot(rows=list(school.mine), at=OPEN))
    readers = []
    def history_reader(query, **kwargs):
        reader = FakeMyActivitiesPoller(query, **kwargs)
        readers.append(reader)
        return reader
    monkeypatch.setattr(app_module, 'new_history_poller', history_reader)
    waits = []
    def stop(seconds):
        waits.append(seconds)
        assert FakePoller.instances and readers
        assert all(reader.running for reader in [*FakePoller.instances, *readers])
        raise KeyboardInterrupt
    assert execute(school, tmp_path, clock=lambda: OPEN, sleep=stop, background_poller=True) == 130
    assert len(waits) == 1 and 4 <= waits[0] <= 6
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['selection']['activities'][0]['reason'] == 'candidate'
    assert saved['health']['progress']['missing']

@pytest.mark.parametrize('now, available', [(OPEN - 1, False), (OPEN, True),
                                          (CLOSE, True), (CLOSE + 1, False)])
def test_native_reservation_window_boundaries(tmp_path, now, available):
    school = ActivitySchool()
    school.activities = [activity(SFKSYY=int(now >= OPEN))]
    assert execute(school, tmp_path, clock=lambda: now) == 130
    assert school.submitted == (['native'] if available else [])

@pytest.mark.parametrize('changes', [
    {'JZMC': None}, {'JZMC': '测试讲座'},
    {'JZXL_DISPLAY': None}, {'JZDD': None}, {'YYKSSJ': None},
    {'YYJSSJ': 'invalid'}, {'YYJSSJ': '2029-12-31 18:00:00'}, {'WID': ''},
])
def test_unknown_native_schema_alerts_even_before_opening(tmp_path, changes):
    school = School()
    school.activities = [activity(**changes)]
    events, delays = [], []
    def wait(seconds):
        delays.append(seconds)
        if len(delays) == 3:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, clock=lambda: OPEN - 1,
                   notify=events.append, sleep=wait) == 130
    assert events == []
    assert school.submitted == []
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['health']['last_error'] == 'activity_schema_unknown'
    assert saved['health']['last_query_at'] == 0

def test_completely_unknown_schema_cannot_look_like_successful_empty_scan(tmp_path, capsys):
    school = School()
    school.activities = [{'WID': 'unknown', 'NEW_TITLE_FIELD': 'PRIVATE title'}]
    assert execute(school, tmp_path) == 130
    assert school.submitted == []
    output = capsys.readouterr().out
    assert 'activity_schema_unknown' in output
    assert 'PRIVATE' not in output

@pytest.mark.parametrize('changes, allowed', [
    ({'JZMC': '【线上】测试讲座'}, True),
    ({'JZMC': '【线下】测试讲座', 'JZDD': '无锡校区会议室'}, True),
    ({'JZMC': '【线下】测试讲座', 'JZDD': '九龙湖校区报告厅'}, False),
    ({'FBZT': '-1'}, False),
    ({'YY_WID': 'existing-reservation'}, False),
    ({'JZXL_DISPLAY': '“SEU咖啡间"系列沙龙活动'}, True),
])
def test_native_fields_obey_existing_campus_and_goal_filters(tmp_path, changes, allowed):
    school = ActivitySchool()
    school.activities = [activity(**changes)]
    settings = Settings(state_dir=tmp_path, campuses=('无锡校区',))
    assert execute(school, tmp_path, settings=settings, clock=lambda: OPEN) == 130
    assert school.submitted == (['native'] if allowed else [])

@pytest.mark.parametrize('fbzt', ['unknown', None])
def test_unknown_publication_status_is_tolerated_like_the_frontend(tmp_path, fbzt):
    school = ActivitySchool()
    school.activities = [activity(FBZT=fbzt)]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == ['native']

def test_existing_reservation_marker_tolerates_non_string_values(tmp_path):
    school = ActivitySchool()
    school.activities = [activity(YY_WID=42)]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == []

def test_school_time_can_open_before_host_fallback(tmp_path):
    school = ActivitySchool()
    school.activities = [activity(SFKSYY=0)]
    school.server_now = '2029-12-31 19:00:00'
    assert execute(school, tmp_path, clock=lambda: OPEN - 0.5) == 130
    assert school.submitted == ['native']

def test_school_time_before_open_still_waits_without_other_signals(tmp_path):
    school = ActivitySchool()
    school.activities = [activity(SFKSYY=0)]
    school.server_now = '2029-12-31 18:59:59'
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == []

def test_native_activity_still_obeys_existing_reservation_conflicts(tmp_path):
    school = School()
    school.activities = [activity()]
    school.mine = [lecture('booked')]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert not school.submitted

@pytest.mark.parametrize('clock_now, server_now, available', [
    (OPEN, '2029-12-31 18:59:59', True),
    (OPEN, '2030-01-01 09:00:01', True),
    (OPEN - 1, '2030-01-01 08:00:00', True),
    (CLOSE + 1, '2030-01-01 08:00:00', False),
    (OPEN, 'invalid', True),
])
def test_native_availability_uses_host_clock(tmp_path, clock_now, server_now, available):
    school = ActivitySchool()
    school.activities = [activity()]
    school.server_now = server_now
    assert execute(school, tmp_path, clock=lambda: clock_now) == 130
    assert school.submitted == (['native'] if available else [])

@pytest.mark.parametrize('changes, expected', [
    ({'YYRS': 30, 'HDZRS': '30'}, 'capacity_full'),
    ({'YYRS': '29', 'HDZRS': 30}, 'candidate'),
    ({'YYRS': 1, 'HDZRS': '30'}, 'candidate'),
    ({}, 'candidate'),
])
def test_native_capacity_uses_joined_counts(changes, expected):
    row = activity(**changes)
    assert Lecture.read(row, now=OPEN).availability == expected

@pytest.mark.parametrize('signal, expected', [
    (0, 'reservation_not_started'),
    ('0', 'reservation_not_started'),
    (1, 'candidate'),
    ('1', 'candidate'),
    (None, 'reservation_not_started'),
])
def test_native_school_started_flag_gates_availability(signal, expected):
    row = activity(SFKSYY=signal)
    assert Lecture.read(row, now=OPEN - 0.001).availability == expected
    assert Lecture.read(row, now=OPEN).availability == expected
    assert Lecture.read(row, now=OPEN + 0.049).availability == expected
    assert Lecture.read(row, now=OPEN + 0.050).availability == 'candidate'
    assert Lecture.read(row, now=CLOSE + 0.001).availability == 'reservation_ended'

def test_native_school_started_flag_wins_over_the_host_clock(tmp_path):
    school = ActivitySchool()
    # The host clock says the window is open, but the school has not started taking reservations.
    school.activities = [activity(SFKSYY=0)]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == []
    # The school's started flag also allows submission when the host clock is still behind.
    second = tmp_path / 'second'
    second.mkdir()
    school2 = ActivitySchool()
    school2.activities = [activity(SFKSYY=1)]
    assert execute(school2, second, clock=lambda: OPEN - 0.2) == 130
    assert school2.submitted == ['native']

def test_capacity_full_activity_is_skipped_for_next_candidate(tmp_path):
    school = ActivitySchool()
    school.activities = [activity('full'), activity('open')]
    school.activities[0]['HDZRS'] = '30'
    school.activities[1]['HDZRS'] = '30'
    school.hdrs = [{'HD_WID': 'full', 'YYRS': '30'}, {'HD_WID': 'open', 'YYRS': 0}]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == ['open']

def test_opening_network_failure_retries_at_fast_cadence_without_counting(tmp_path):
    school = ActivitySchool()
    school.activities = [activity(SFKSYY=0)]
    assert execute(school, tmp_path, clock=lambda: OPEN - 31) == 130

    class Flaky(ActivitySchool):
        def request(self, method, url, **kwargs):
            if url.endswith('queryActivityList.do'):
                raise requests.ConnectionError('SECRET network failure')
            return super().request(method, url, **kwargs)
    flaky = Flaky()
    flaky.activities = [activity()]
    waits = []
    def stop(seconds):
        waits.append(seconds)
        raise KeyboardInterrupt
    assert execute(flaky, tmp_path, clock=lambda: OPEN + 15, sleep=stop) == 130
    assert len(waits) == 1 and .5 <= waits[0] <= 1.5
    assert json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['health']['failure_count'] == 0

def test_opening_history_failure_does_not_hide_activity_polling(tmp_path):
    class FlakyHistory(ActivitySchool):
        fail_history = False
        def request(self, method, url, **kwargs):
            if self.fail_history and url.endswith('queryMyActivityList.do'):
                raise requests.Timeout('SECRET history timeout')
            return super().request(method, url, **kwargs)
    school = FlakyHistory()
    school.activities = [activity(SFKSYY=0)]
    # Prime a saved selection so the next run starts inside the fast window.
    assert execute(school, tmp_path, clock=lambda: OPEN - 31) == 130
    school.fail_history = True
    school.requests.clear()
    waits = []
    def stop(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, clock=lambda: OPEN - 1, sleep=stop) == 130
    lists = [url for _, url, _ in school.requests if url.endswith('queryActivityList.do')]
    assert len(lists) >= 2
    assert len(waits) == 2 and all(.05 <= seconds <= .1 for seconds in waits)

def test_known_opening_survives_a_valid_empty_list(tmp_path):
    school = ActivitySchool()
    school.activities = [activity(SFKSYY=0)]
    assert execute(school, tmp_path, clock=lambda: OPEN - 31) == 130

    class EmptyAfterFirst(ActivitySchool):
        served = False
        def request(self, method, url, **kwargs):
            if url.endswith('queryActivityList.do'):
                if self.served:
                    self.activities = []
                self.served = True
            return super().request(method, url, **kwargs)
    empty = EmptyAfterFirst()
    empty.activities = [activity(SFKSYY=0)]
    waits = []
    def stop(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise KeyboardInterrupt
    assert execute(empty, tmp_path, clock=lambda: OPEN - 1, sleep=stop) == 130
    # The retained window keeps the opening cadence even though the latest list was empty.
    assert len(waits) == 2 and all(.05 <= wait <= .10 for wait in waits)

def test_slow_captcha_path_submits_without_an_extra_list_query(tmp_path):
    class StaleActivitySchool(ActivitySchool):
        lists = 0
        def request(self, method, url, **kwargs):
            if url.endswith('queryActivityList.do'):
                self.lists += 1
                if self.lists == 2:
                    self.activities = [activity(FBZT='-1')]
            return super().request(method, url, **kwargs)
    school = StaleActivitySchool()
    school.activities = [activity()]
    now = [OPEN]
    def clock():
        return now[0]
    def recognize(_):
        now[0] += 4
        return '1234'
    assert execute(school, tmp_path, clock=clock, recognize=recognize, sleep=interrupted) == 130
    assert school.submitted == ['native']
    lines = [json.loads(line) for line in (tmp_path / 'diagnostics.jsonl').read_text(encoding='utf-8').splitlines()]
    assert not any(line['event'] == 'candidate_revalidated' for line in lines)

def test_overload_503_is_an_ordinary_failure_that_waits_the_normal_interval(tmp_path):
    class Overloaded(ActivitySchool):
        overloaded = False

        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if self.overloaded and url.endswith('queryActivityList.do'):
                response.status_code = 503
                response._content = b''
            return response

    school = Overloaded()
    school.activities = [activity()]
    school.overloaded = True
    waits = []

    def stop(seconds):
        waits.append(seconds)
        raise KeyboardInterrupt

    assert execute(school, tmp_path, clock=lambda: OPEN, sleep=stop) == 130
    # 503 is not a server-directed wait any more: the next attempt keeps the normal round cadence.
    assert waits and 4 <= waits[0] <= 6
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert not saved.get('retry_at') and not saved.get('retry_server')
    assert 'cooldowns' not in saved
    errors = [row for row in saved['run_log'] if row.get('kind') == 'request_error']
    assert errors and errors[-1].get('http_status') == 503

def test_recent_history_cache_survives_list_failure_and_enables_submission(tmp_path):
    now = [OPEN - 10]
    class CacheSchool(ActivitySchool):
        list_calls = 0
        mine_calls = 0
        def request(self, method, url, **kwargs):
            if url.endswith('queryActivityList.do'):
                self.list_calls += 1
                if self.list_calls == 2:
                    raise requests.Timeout('SECRET list timeout')
            if url.endswith('queryMyActivityList.do'):
                self.mine_calls += 1
                if self.mine_calls >= 2:
                    raise requests.Timeout('SECRET history timeout')
            return super().request(method, url, **kwargs)
    school = CacheSchool()
    school.activities = [activity()]
    waits = []
    def stop(seconds):
        waits.append(seconds)
        now[0] = OPEN
        if len(waits) == 5:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, clock=lambda: now[0], sleep=stop) == 130
    assert school.submitted == ['native']
    assert school.list_calls >= 3

def test_invalid_ocr_retries_on_the_next_scan_without_cooldown(tmp_path):
    school = ActivitySchool()
    school.activities = [activity()]
    waits = []
    def stop(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, clock=lambda: OPEN, sleep=stop, recognize=lambda _: '') == 130
    captchas = [url for _, url, _ in school.requests if url.endswith('vcode.do')]
    assert len(captchas) == 2
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'cooldowns' not in saved and not saved.get('retry_at')
    assert not saved['confirmed_reservations']

def test_slower_phase_keeps_scheduled_snapshots_without_extra_queries(tmp_path, monkeypatch):
    seed_opening_selection(tmp_path)
    start = moment('2026-10-18 12:00:10').timestamp()
    now = [start + 60]
    school = School()
    school.activities = [{**native_activity(opens='2026-10-18 12:00:10'), 'YYRS': '10', 'HDZRS': '10'}]
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller', lambda query, **kw: FakeMyActivitiesPoller(query, **kw))
    monkeypatch.setattr(app_module.random, 'uniform', lambda low, high: high)
    for key, value in dict(instances=[], rows_override=None, at_offset=-1.4,
                           next_rows=school.activities, next_error=None,
                           error_retry_after=0, error_server_directed=False,
                           next_wake_once=False).items():
        monkeypatch.setattr(FakePoller, key, value)
    for key, value in dict(rows=[], error=None, retry_after=0,
                           server_directed=False, seconds=0, events=[]).items():
        monkeypatch.setattr(FakeMyActivitiesPoller, key, value)

    waits = []
    def check_schedule(seconds):
        assert seconds == 1.5
        waits.append(seconds)
        if len(waits) == 1:
            now[0] += seconds
            return
        poller = FakePoller.instances[-1]
        for offset, expected in [(-30, 6), (-10, .1), (-5, .1), (10, 1.5), (300, 6)]:
            now[0] = start + offset
            assert poller.interval() == expected
        raise KeyboardInterrupt

    monkeypatch.setattr(FakePoller, 'on_timeout', check_schedule)
    assert execute(school, tmp_path, clock=lambda: now[0], background_poller=True,
                   sleep=interrupted, settings=Settings(state_dir=tmp_path, prewarm=False,
                                                       captcha_prefetch=False)) == 130
    queries = [url.rsplit('/', 1)[-1] for _, url, _ in school.requests
               if url.endswith(('queryActivityList.do', 'queryMyActivityList.do'))]
    assert waits == [1.5, 1.5]
    assert queries == []  # Both queries belong to the constructed readers, including bootstrap.
    diagnostics = [json.loads(line) for line in (tmp_path / 'diagnostics.jsonl').read_text(encoding='utf-8').splitlines()]
    assert not any(row['event'] == 'opening_sync_fallback' for row in diagnostics)

class CampusSchool(School):
    service = 'http://ehall.seu.edu.cn/gsapp/sys/yddjzxxtjappseu/*default/index.do'

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        if path.endswith('loginRedirect'):
            self.requests.append((method, url, kwargs))
            self.authenticated = True
            response = requests.Response()
            response.url = url
            response.status_code = 302
            response.headers['Location'] = ENTRY + '?ticket=SYNTHETIC'
            return response
        response = super().request(method, url, **kwargs)
        if path.endswith('index.do') and not self.authenticated:
            response.headers['Location'] = 'https://auth.seu.edu.cn/dist/#/login?' + urlencode(
                {'service': self.service})
        elif path.endswith('casLogin') and method == 'POST':
            payload = json.loads(response.content)
            payload['redirectUrl'] = quote(self.service, safe='')
            response._content = json.dumps(payload).encode()
        return response

@pytest.mark.parametrize('sms', [False, True])
def test_campus_cas_login_does_not_visit_vpn(tmp_path, sms):
    school = CampusSchool(sms=sms)
    answers = iter(['send', '654321'])
    assert execute(school, tmp_path, prompt=lambda _: next(answers)) == 130
    assert school.sms_sends == int(sms)
    assert not school.submitted
    assert not any(urlsplit(url).hostname == 'vpn.seu.edu.cn'
                   for _, url, _ in school.requests)
    logins = [kwargs['json'] for method, url, kwargs in school.requests
              if method == 'POST' and url.endswith('casLogin')]
    assert logins and all(login['service'] == school.service for login in logins)
    assert all(url.startswith('https://') and kwargs['verify']
               for _, url, kwargs in school.requests)

def test_campus_rejected_credentials_do_not_fall_back_to_vpn():
    school = CampusSchool()
    school.login_reply = {'code': 500, 'info': '用户名或密码错误'}
    client = Client(school, {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                    interrupted, lambda _: None)
    with pytest.raises(AuthenticationRejected):
        client.authenticate()
    assert not any(urlsplit(url).hostname == 'vpn.seu.edu.cn'
                   for _, url, _ in school.requests)

class CampusDirectUnavailable(CampusSchool):
    def __init__(self):
        super().__init__()
        self.login_redirects = 0

    def request(self, method, url, **kwargs):
        if urlsplit(url).path.endswith('loginRedirect'):
            self.login_redirects += 1
            if self.login_redirects == 1:
                self.requests.append((method, url, kwargs))
                response = requests.Response()
                response.url = url
                response.status_code = 200
                response._content = b'<html>not the application</html>'
                return response
        return super().request(method, url, **kwargs)

def test_campus_direct_failure_falls_back_to_gateway(tmp_path):
    school = CampusDirectUnavailable()
    assert execute(school, tmp_path) == 130
    assert school.login_redirects >= 2
    assert any(urlsplit(url).hostname == 'vpn.seu.edu.cn'
               for _, url, _ in school.requests)

@pytest.mark.parametrize('endpoint', ['queryActivityList.do', 'vcode.do'])
def test_429_is_recorded_as_an_ordinary_failure_without_a_wait(endpoint):
    """The school never returns a trustworthy Retry-After: 429 is a plain http_failure."""

    class RateLimited(CampusSchool):
        calls = 0

        def request(self, method, url, **kwargs):
            if urlsplit(url).path.endswith(endpoint):
                self.calls += 1
                self.requests.append((method, url, kwargs))
                response = requests.Response()
                response.url = url
                response.status_code = 429
                response.headers['Retry-After'] = '30'
                response._content = b''
                return response
            return super().request(method, url, **kwargs)

    school = RateLimited()
    client = Client(school, {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                    interrupted, lambda _: None)
    client.authenticate()
    read = client.activities if endpoint == 'queryActivityList.do' else client.captcha
    with pytest.raises(RemoteError) as first:
        read()
    assert str(first.value) == 'http_failure' and first.value.http_status == 429
    # No client-side pause: the caller decides the next attempt on its own schedule.
    with pytest.raises(RemoteError) as second:
        read()
    assert str(second.value) == 'http_failure' and second.value.http_status == 429
    assert school.calls == 2

class CampusNoService(School):
    def request(self, method, url, **kwargs):
        if method == 'GET' and urlsplit(url).path.endswith('index.do') and not self.authenticated:
            self.requests.append((method, url, kwargs))
            response = requests.Response()
            response.url = url
            response.status_code = 302
            response.headers['Location'] = 'https://auth.seu.edu.cn/dist/#/dist/main/login'
            return response
        return super().request(method, url, **kwargs)

def test_campus_missing_service_falls_back_to_gateway(tmp_path):
    school = CampusNoService()
    assert execute(school, tmp_path) == 130
    assert any(urlsplit(url).hostname == 'vpn.seu.edu.cn'
               for _, url, _ in school.requests)

class CampusSmsSendFails(CampusSchool):
    def __init__(self):
        super().__init__(sms=True)
        self.send_attempts = 0

    def request(self, method, url, **kwargs):
        if urlsplit(url).path.endswith('sendStage2Code'):
            self.send_attempts += 1
            response = requests.Response()
            response.url = url
            response.status_code = 200
            response._content = json.dumps({'code': 500}).encode()
            return response
        return super().request(method, url, **kwargs)

@pytest.mark.parametrize('answers', [['send', '654321'], ['send', 'send', '654321']])
def test_sms_send_failure_does_not_swallow_input(answers):
    school = CampusSmsSendFails()
    pending = list(answers)
    labels = []

    def prompt(label):
        labels.append(label)
        if not pending:
            raise AssertionError('unexpected extra prompt call')
        return pending.pop(0)

    events = []
    client = Client(school, {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                    prompt, events.append)
    client.authenticate()
    assert school.send_attempts == answers.count('send')
    assert any('短信发送失败' in label for label in labels)
    assert 'sms_send_failed' in events
    # Every displayed prompt consumed exactly one user input; no discarded answer.
    assert not pending and len(labels) == len(answers)
    if 'send' in answers[1:]:
        assert not any('等待约' in label for label in labels)

def test_new_background_history_replaces_a_still_cached_history(tmp_path, monkeypatch):
    seed_opening_selection(tmp_path)
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    intervals = []

    def new_history_poller(query, **options):
        intervals.append(options['interval'])
        return FakeMyActivitiesPoller(query, **options)

    monkeypatch.setattr(app_module, 'new_history_poller', new_history_poller)
    school = School()
    school.activities = [native_activity(opens='2026-10-18 12:00:10', SFKSYY=0)]
    for key, value in dict(instances=[], rows_override=None, at_offset=0.0,
                           next_rows=school.activities, next_error=None,
                           error_retry_after=0.0, error_server_directed=False,
                           next_wake_once=False).items():
        monkeypatch.setattr(FakePoller, key, value)
    for key, value in dict(rows=[], error=None, retry_after=0.0,
                           server_directed=False, seconds=0.0, events=[]).items():
        monkeypatch.setattr(FakeMyActivitiesPoller, key, value)
    now = [moment('2026-10-18 11:59:59').timestamp()]
    waits = []

    def advance(seconds):
        waits.append(seconds)
        if len(waits) > 1:
            raise KeyboardInterrupt
        now[0] += 13
        FakeMyActivitiesPoller.rows = [lecture('external')]

    monkeypatch.setattr(FakePoller, 'on_timeout', advance)
    assert execute(school, tmp_path, clock=lambda: now[0], sleep=interrupted,
                   background_poller=True,
                   settings=Settings(state_dir=tmp_path, prewarm=False,
                                     captcha_prefetch=False)) == 130
    assert not school.submitted
    assert intervals and all(interval is None for interval in intervals)
    assert FakePoller.instances and all(.05 <= poller.interval() <= .10 for poller in FakePoller.instances)
    assert not any(url.endswith('queryMyActivityList.do') for _, url, _ in school.requests)
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['selection']['activities'][0]['reason'] == 'time_conflict'

class CampusAppEntryFailure(CampusSchool):
    """Campus CAS login succeeds, but entering the application fails on the first try."""

    def __init__(self, reason):
        super().__init__()
        self.reason = reason

    def request(self, method, url, **kwargs):
        if urlsplit(url).path.endswith('loginRedirect') and self.reason is not None:
            self.requests.append((method, url, kwargs))
            reason, self.reason = self.reason, None
            raise RemoteError(reason)
        return super().request(method, url, **kwargs)

@pytest.mark.parametrize('reason', ['http_failure', 'network_timeout', 'connection_failure',
                                    'tls_failure'])
def test_campus_application_entry_network_failure_falls_back(tmp_path, capsys, reason):
    school = CampusAppEntryFailure(reason)
    assert execute(school, tmp_path) == 130
    output = capsys.readouterr().out
    assert output.count('event=campus_login_fallback') == 1
    assert any(urlsplit(url).hostname == 'vpn.seu.edu.cn' for _, url, _ in school.requests)
    assert not school.submitted

class CampusSmsRetryAcrossFallback(CampusSchool):
    """Campus SMS send is rejected, the campus entry fails and the gateway login needs SMS too."""

    def __init__(self):
        super().__init__(sms=True)
        self.send_attempts = 0
        self.campus_redirects = 0

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        if path.endswith('sendStage2Code'):
            self.send_attempts += 1
            response = requests.Response()
            response.url = url
            response.status_code = 429 if self.send_attempts == 1 else 200
            if self.send_attempts == 1:
                response.headers['Retry-After'] = '60'
            response._content = json.dumps({'code': 500 if self.send_attempts == 1 else 200}).encode()
            return response
        if path.endswith('loginRedirect') and self.campus_redirects == 0:
            self.campus_redirects += 1
            self.requests.append((method, url, kwargs))
            self.sms = True  # the gateway fallback login must ask for SMS again
            response = requests.Response()
            response.url = url
            response.status_code = 200
            response._content = b'<html>not the application</html>'
            return response
        return super().request(method, url, **kwargs)

def test_sms_send_failure_is_retried_on_the_next_input_across_campus_fallback(monkeypatch):
    school = CampusSmsRetryAcrossFallback()
    pending = list(['send', 'send', '654321', 'send', '654321'])
    labels = []

    def prompt(label):
        labels.append(label)
        if not pending:
            raise AssertionError('unexpected extra prompt call')
        return pending.pop(0)

    events = []
    client = Client(school, {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                    prompt, events.append)
    client.authenticate()
    # A failed send is an ordinary reason to prompt again; no countdown is shown and the retry
    # happens on the very next user input, including after the campus-to-gateway fallback.
    assert school.send_attempts == 3
    assert events.count('sms_send_failed') == 1
    assert events.count('campus_login_fallback') == 1
    assert not any('等待约' in label or 'Retry-After' in label for label in labels)
    assert not pending and len(labels) == 5

class CampusSmsSendRaises(CampusSchool):
    def __init__(self):
        super().__init__(sms=True)
        self.send_attempts = 0

    def request(self, method, url, **kwargs):
        if urlsplit(url).path.endswith('sendStage2Code'):
            self.send_attempts += 1
            raise RemoteError('network_timeout')
        return super().request(method, url, **kwargs)

def test_sms_send_remote_error_has_no_cooldown(monkeypatch):
    school = CampusSmsSendRaises()
    pending = ['send', '654321']
    labels = []
    events = []

    def prompt(label):
        labels.append(label)
        if not pending:
            raise AssertionError('unexpected extra prompt call')
        return pending.pop(0)

    client = Client(school, {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
                    prompt, events.append)
    client.authenticate()
    assert school.send_attempts == 1
    assert events.count('sms_send_failed') == 1
    assert any('短信发送失败' in label for label in labels)
    assert not any('等待约' in label or 'Retry-After' in label for label in labels)
    # The next user input was consumed normally instead of being discarded or crashing.
    assert not pending

def test_current_display_keeps_all_future_bookings_including_salons_and_overlap():
    rows = [lecture('one'), lecture('two'),
            lecture('salon', HDLX_DISPLAY='“SEU咖啡间”系列沙龙活动'),
            lecture('cancelled', FBZT='-1'),
            lecture('past', KSSJ='2025-01-01 10:00:00', JSSJ='2025-01-01 11:00:00')]
    now = moment('2026-10-30 10:00:00').timestamp()
    result = reservation_display(rows, now)
    assert {row['wid'] for row in result} == {'one', 'two', 'salon'}
    assert all(set(row) == {'wid', 'title', 'category', 'location', 'online', 'start', 'end', 'status'} for row in result)
    with pytest.raises(ValueError, match='attendance_record_conflict'):
        reservation_display([rows[0], {**rows[0], 'FBZT': '-1'}], now)

def test_engine_persists_minimal_display_without_extra_school_queries_and_preserves_on_failure(tmp_path):
    school = School()
    school.mine = [lecture()]
    assert execute(school, tmp_path) == 130
    saved = saved_task(tmp_path)['my_activities_snapshot']
    assert saved['rows'][0]['wid'] == 'one'
    assert saved['rows'][0]['status'] == 'reserved'
    assert len([url for _, url, _ in school.requests if url.endswith('queryMyActivityList.do')]) == 1

    class BrokenSchool(School):
        def request(self, method, url, **options):
            if url.endswith('queryMyActivityList.do'):
                from requests import Timeout
                raise Timeout('synthetic')
            return super().request(method, url, **options)

    assert execute(BrokenSchool(), tmp_path) == 130
    # A failed refresh keeps the last published view instead of clearing it.
    assert saved_task(tmp_path)['my_activities_snapshot'] == saved
    assert not any(entry['kind'] == 'submission' for entry in saved_task(tmp_path)['run_log'])

def test_display_maps_school_fields_and_orders_rows_by_start_time():
    rows = [
        lecture('later', HDMC='后一场', KSSJ='2030-01-01 14:00:00', JSSJ='2030-01-01 15:00:00',
                JZDD='九龙湖校区', IS_ONLINE=False,
                HDLX_DISPLAY='人文与科学素养系列讲座_心理健康'),
        lecture('earlier', HDMC='【线上】前一场', KSSJ='2030-01-01 08:00:00', JSSJ='2030-01-01 09:00:00',
                JZDD='线上', IS_ONLINE=False,
                HDLX_DISPLAY='人文与科学素养系列讲座-艺术类'),
    ]
    now = moment('2026-10-30 10:00:00').timestamp()
    result = reservation_display(rows, now)
    assert [row['wid'] for row in result] == ['earlier', 'later']
    earlier, later = result
    assert earlier == dict(
        wid='earlier', title='【线上】前一场', category='人文与科学素养系列讲座-艺术类',
        location='线上', online=True, start=moment('2030-01-01 08:00:00').timestamp(),
        end=moment('2030-01-01 09:00:00').timestamp(), status='reserved')
    assert later['title'] == '【线下】后一场' and later['category'] == '人文与科学素养系列讲座_心理健康'
    assert later['online'] is False and later['location'] == '九龙湖校区'
    assert later['start'] == moment('2030-01-01 14:00:00').timestamp()
    assert later['end'] == moment('2030-01-01 15:00:00').timestamp()

PSYCHOLOGY, LAW, ART, OTHER = SERIES_CATEGORIES

def test_eight_valid_reservations_cover_the_reference_target():
    current = progress(attended(8), 0)
    assert current.total == 8
    assert current.complete
    assert not current.missing
    assert current.reserved == {PSYCHOLOGY: 2, LAW: 2, ART: 2, OTHER: 2}

    short = progress(attended(7), 0)
    assert short.total == 7
    assert not short.complete
    # The three required categories are covered; only the total count is short.
    assert not short.missing

def test_reference_target_requires_eight_reservations_and_each_required_category():
    all_psychology = attended(8)
    for row in all_psychology:
        row['JZXL_DISPLAY'] = PSYCHOLOGY
    current = progress(all_psychology, 0)
    assert current.total == 8
    assert not current.complete
    assert current.missing == frozenset({LAW, ART})

    without_art = attended(8)
    for row in without_art:
        if row['JZXL_DISPLAY'] == ART:
            row['JZXL_DISPLAY'] = OTHER
    current = progress(without_art, 0)
    assert current.total == 8
    assert not current.complete
    assert current.missing == frozenset({ART})

@pytest.mark.parametrize('changes', [
    {'SFDK': '1'}, {'SFDK': '0'}, {'SFDK': None}, {'SFDK': ''}, {'SFDK': 'unknown'},
    {'SFDK': None, 'SFWY': None},
])
def test_attendance_fields_no_longer_affect_the_reference_target(changes):
    rows = attended(8)
    for row in rows:
        row.update(changes)
    current = progress(rows, 0)
    assert current.total == 8 and current.complete

def test_breached_reservation_is_not_counted():
    breach = lecture('breach', SFDK='1', SFWY='1')
    current = progress(attended(7) + [breach], 0)
    assert current.total == 7
    assert not current.complete

def test_withdrawn_reservation_is_not_counted():
    withdrawn = lecture('withdrawn', FBZT='-1')
    current = progress(attended(7) + [withdrawn], 0)
    assert current.total == 7
    assert not current.complete

@pytest.mark.parametrize('category', [COFFEE_CATEGORY, '“SEU咖啡间"系列沙龙活动'])
@pytest.mark.parametrize('checked', ['0', '1', None])
def test_salon_reservations_are_not_counted(category, checked):
    assert category_name(category) == COFFEE_CATEGORY
    assert COFFEE_CATEGORY not in GOAL_CATEGORIES
    row = lecture('salon-history', SFDK=checked, HDLX_DISPLAY=category)
    assert progress(attended(7) + [row], 0) == progress(attended(7), 0)
    complete = progress(attended(8) + [row], 0)
    assert complete.total == 8 and complete.complete

@pytest.mark.parametrize('category', ['通知公告', '', None, 42, '未知类别'])
def test_unreadable_or_non_goal_categories_are_ignored(category):
    row = lecture('other', HDLX_DISPLAY=category)
    assert progress([row], 0).total == 0

def test_identical_duplicate_activity_is_counted_once():
    rows = [{'WID': f'booking-{i}', 'HD_WID': f'activity-{i}', 'FBZT': '1',
             'SFDK': '1', 'SFWY': '0', 'JZXL_DISPLAY': SERIES_CATEGORIES[i % 4],
             'JZSJ': f'2020-01-{i + 1:02} 10:00:00', 'HDJSSJ': f'2020-01-{i + 1:02} 11:00:00'}
            for i in range(8)]
    assert progress(rows + [dict(rows[0])], 0) == progress(rows, 0)
    assert progress(rows, 0).total == 8 and progress(rows, 0).complete

@pytest.mark.parametrize('changes', [
    {'SFDK': '0'}, {'SFWY': '1'}, {'HDLX_DISPLAY': LAW}, {'HDMC': 'another title'},
])
def test_conflicting_duplicate_activity_is_rejected(changes):
    row = attended(1)[0]
    with pytest.raises(ValueError, match='attendance_record_conflict'):
        progress([row, {**row, **changes}], 0)

def test_unknown_publication_status_is_treated_as_reserved():
    # The school frontend treats any "my activity" row with HD_WID as a booking and only
    # FBZT '-1' as cancelled; an unknown value must not crash progress or drop the record.
    row = lecture('bad', FBZT='unknown')
    assert confirmed_reservation(row) is True
    # It protects dedup/conflict checks but is not counted toward the reference target.
    assert progress([row], 0).total == 0
    assert progress([native_activity(HD_WID='native-booking', FBZT='unknown')], 0).total == 0

def test_unknown_reservation_status_is_rejected():
    row = lecture('bad')
    row.pop('HD_WID')
    with pytest.raises(ValueError, match='reservation_status_unknown'):
        progress([row], 0)

def test_reaching_the_reference_target_keeps_running_and_booking(tmp_path, capsys):
    school = School()
    school.mine = attended()
    school.activities = [lecture('extra', HDLX_DISPLAY=OTHER)]
    events = []
    # The scan only ends through the injected interruption: a reached reference target must not
    # stop, complete or park the task.
    assert execute(school, tmp_path, notify=events.append) == 130
    assert school.submitted == ['extra']
    assert events == []
    saved = saved_task(tmp_path)
    assert saved['version'] == 3 and saved['status'] == 'scanning'
    snapshot = saved['health']['progress']
    assert set(snapshot) == {'reserved', 'total', 'missing', 'complete', 'at'}
    assert snapshot['reserved'] == {PSYCHOLOGY: 2, LAW: 2, ART: 2, OTHER: 3}
    assert snapshot['total'] == 9 and snapshot['complete'] is True
    assert snapshot['missing'] == []
    assert snapshot['at'] == moment('2026-10-18 12:00:00').timestamp()
    assert saved['health']['phase'] not in ('done', 'waiting_for_attendance')
    log = capsys.readouterr().out
    assert log.count('event=goal_completed') == 1
    assert 'done' not in saved['status']

    # A restart rechecks the school record and keeps scanning; it must not treat the target as a
    # terminal status.
    assert execute(school, tmp_path, notify=events.append) == 130
    assert school.submitted == ['extra']
    assert saved_task(tmp_path)['status'] == 'scanning'

def test_unreadable_category_reservation_is_excluded_but_not_blocking(tmp_path):
    # The unknown-category record cannot count toward the reference target, but its readable
    # interval must still protect the conflict check; a non-overlapping candidate is booked.
    uncertain = lecture('uncertain', HDLX_DISPLAY='未知类别')
    assert progress([uncertain], 0).total == 0
    school = School()
    school.mine = [uncertain]
    school.activities = [lecture('next-law', HDLX_DISPLAY=LAW,
                                 KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00')]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['next-law']

@pytest.mark.parametrize('changes', [
    {'JZSJ': 'invalid'}, {'HD_WID': None},
])
def test_structural_history_errors_still_block_new_submissions(tmp_path, changes):
    row = lecture('uncertain')
    row.update(changes)
    school = School()
    school.mine = [row]
    school.activities = [lecture('next-law', HDLX_DISPLAY=LAW,
                                 KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00')]
    assert execute(school, tmp_path) == 130
    assert not school.submitted

def test_unknown_publication_status_does_not_block_new_submissions(tmp_path):
    row = lecture('uncertain')
    row.update(FBZT='unknown')
    school = School()
    school.mine = [row]
    school.activities = [lecture('next-law', HDLX_DISPLAY=LAW,
                                 KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00')]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['next-law']

def test_conflicting_duplicate_history_blocks_new_submissions(tmp_path, capsys):
    row = lecture('duplicate')
    school = School()
    school.mine = [row, {**row, 'SFWY': '1'}]
    school.activities = [lecture('next-law', HDLX_DISPLAY=LAW,
                                 KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00')]
    assert execute(school, tmp_path) == 130
    assert not school.submitted
    assert 'event=attendance_record_conflict' in capsys.readouterr().out

@pytest.mark.parametrize('category', [COFFEE_CATEGORY, '“SEU咖啡间"系列沙龙活动'])
@pytest.mark.parametrize('enabled', [True, False])
def test_salon_booking_follows_configuration_without_counting(tmp_path, category, enabled):
    school = School()
    school.activities = [lecture(HDLX_DISPLAY=category)]
    settings = Settings(state_dir=tmp_path,
                        categories=GOAL_CATEGORIES + ((category,) if enabled else ()))
    assert execute(school, tmp_path, settings=settings) == 130
    assert school.submitted == (['one'] if enabled else [])
    current = progress(school.mine, 0)
    assert current.total == 0 and not current.complete

def test_salon_reservation_still_blocks_conflicting_lectures(tmp_path):
    school = School()
    salon = lecture('coffee-booked', HDLX_DISPLAY=COFFEE_CATEGORY,
                    SFDK=None, SFWY=None)
    school.mine = [dict(salon)]
    school.activities = [lecture('conflicting'), lecture('safe',
        KSSJ='2030-01-01 12:00:00', JSSJ='2030-01-01 13:00:00')]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['safe']
    assert school.mine[0] == salon
    saved = saved_task(tmp_path)
    assert saved['selection']['activities'][0]['reason'] == 'time_conflict'
    # The salon never counts, but the newly booked formal lecture does.
    assert saved['health']['progress']['reserved'] == {PSYCHOLOGY: 1}

def test_salon_with_unknown_conflict_time_still_blocks_new_submissions(tmp_path):
    school = School()
    school.mine = [lecture('coffee-booked', HDLX_DISPLAY=COFFEE_CATEGORY,
                           KSSJ='unknown')]
    school.activities = [lecture()]
    assert execute(school, tmp_path) == 130
    assert not school.submitted

def test_confirmed_salon_receipt_blocks_conflicting_lectures_without_counting(tmp_path):
    school = School()
    school.activities = [lecture(HDLX_DISPLAY=COFFEE_CATEGORY)]
    settings = Settings(state_dir=tmp_path, categories=GOAL_CATEGORIES + (COFFEE_CATEGORY,))
    assert execute(school, tmp_path, settings=settings) == 130
    assert school.submitted == ['one']
    saved = saved_task(tmp_path)
    assert saved['confirmed_reservations']['one']['category'] == COFFEE_CATEGORY
    assert saved['health']['progress']['total'] == 0

    school.mine = attended(7)
    school.activities = [lecture('conflicting', HDLX_DISPLAY=OTHER),
                         lecture('safe', HDLX_DISPLAY=OTHER,
                                 KSSJ='2030-01-01 12:00:00', JSSJ='2030-01-01 13:00:00')]
    assert execute(school, tmp_path, settings=settings) == 130
    assert school.submitted == ['one', 'safe']
    saved = saved_task(tmp_path)
    reasons = {item.get('wid'): item.get('reason')
               for item in saved['selection']['activities']}
    assert reasons['conflicting'] == 'time_conflict'

@pytest.mark.parametrize('title', ['系统测试讲座', '请勿预约', '购票公告'])
def test_notice_titles_are_excluded_from_progress_and_selection(tmp_path, title):
    row = lecture('notice', HDLX_DISPLAY=COFFEE_CATEGORY, HDMC=title)
    assert is_test_notice(row)
    assert progress(attended(7) + [row], 0).total == 7
    school = School()
    school.activities = [lecture('notice-activity', HDLX_DISPLAY=COFFEE_CATEGORY, HDMC=title)]
    assert execute(school, tmp_path) == 130
    assert not school.submitted
    saved = saved_task(tmp_path)
    assert saved['selection']['activities'][0]['reason'] == 'notice_test_only'

def test_real_school_reservation_fields_are_counted_and_duplicates_are_not():
    rows = [{'WID': f'booking-{i}', 'HD_WID': f'activity-{i}', 'FBZT': '1',
             'SFDK': '1', 'SFWY': '0', 'JZXL_DISPLAY': SERIES_CATEGORIES[i % 4],
             'JZSJ': f'2020-01-{i + 1:02} 10:00:00', 'HDJSSJ': f'2020-01-{i + 1:02} 11:00:00'}
            for i in range(8)]
    assert progress(rows + [dict(rows[0])], 0) == progress(rows, 0)
    assert progress(rows, 0).total == 8 and progress(rows, 0).complete
    rows[-1]['SFWY'] = '1'
    current = progress(rows, 0)
    assert current.total == 7 and not current.complete
    rows[-1].update(SFWY='0', FBZT='-1')
    current = progress(rows, 0)
    assert current.total == 7 and not current.complete

def test_structural_history_errors_record_failure_without_submitting(tmp_path):
    school = School()
    school.mine = [lecture('uncertain', HD_WID=None)]
    school.activities = [lecture('candidate')]
    assert execute(school, tmp_path) == 130
    assert not school.submitted
    saved = saved_task(tmp_path)
    assert saved['health']['last_error'] == 'invalid_activity_data'

def test_done_status_in_a_v3_task_keeps_scanning(tmp_path):
    school = School()
    assert execute(school, tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = saved_task(tmp_path)
    # A v3 task can still carry the old terminal status; the scan must reset it, not stop.
    saved.update(status='done', activity='old-success')
    path.write_text(json.dumps(saved), encoding='utf-8')
    school.activities = [lecture('extra', HDLX_DISPLAY=OTHER)]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['extra']
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and saved['activity'] == ''

class EventHistoryReader:
    """Deterministic event-driven replacement for the background "my activities" reader.

    The production reader answers explicit refresh events only (no periodic schedule); this
    stand-in performs the query synchronously when the scan requests it and records how often a
    refresh was actually asked for.  ``fail_next`` injects one transient request failure.
    """

    rows = []
    queries = 0
    fail_next = False
    instances = []

    def __init__(self, query, *, interval, clock, **_kwargs):
        self.clock = clock
        self.running = True
        self.polls = 0
        self.value = Snapshot(rows=list(type(self).rows), at=clock())
        type(self).instances.append(self)

    def start(self):
        self.running = True
        self.request_refresh()

    def stop(self, *, join=True):
        self.running = False

    def request_refresh(self):
        reader = type(self)
        reader.queries += 1
        self.polls += 1
        if reader.fail_next:
            # A failed refresh publishes nothing; the previous snapshot stays in use.
            reader.fail_next = False
            return self.polls
        self.value = Snapshot(rows=list(reader.rows), at=self.clock(), started=self.clock())
        return self.polls

    def snapshot(self):
        return self.value

    def snapshot_with_version(self):
        return self.value, self.polls

def event_driven_history(monkeypatch, school):
    """Route the scan loop through the deterministic list/history readers."""
    FakePoller.instances.clear()
    FakePoller.next_rows = []
    FakePoller.rows_override = None
    FakePoller.next_error = None
    FakePoller.at_offset = 0.0
    FakePoller.on_timeout = None
    EventHistoryReader.rows = school.mine
    EventHistoryReader.queries = 0
    EventHistoryReader.fail_next = False
    EventHistoryReader.instances.clear()
    monkeypatch.setattr(app_module, 'ActivityPoller', FakePoller)
    monkeypatch.setattr(app_module, 'new_history_poller',
                        lambda query, **kwargs: EventHistoryReader(query, **kwargs))

def background_options(directory):
    return dict(background_poller=True, clock=lambda: 1000.0, sleep=interrupted,
                settings=Settings(state_dir=directory, prewarm=False, captcha_prefetch=False))

def test_history_snapshot_is_reused_without_a_ttl(tmp_path, monkeypatch):
    school = School()
    school.mine = attended(2)
    event_driven_history(monkeypatch, school)
    now = [1000.0]
    waits = []
    def wait(seconds):
        waits.append(seconds)
        now[0] += 100
        if len(waits) == 3:
            raise KeyboardInterrupt
    FakePoller.on_timeout = wait
    options = background_options(tmp_path)
    options['clock'] = lambda: now[0]
    assert execute(school, tmp_path, **options) == 130
    assert len(waits) == 3
    # Three scans over 300 virtual seconds and exactly one baseline history query: the snapshot
    # never expires and no periodic refresh exists.
    assert EventHistoryReader.queries == 1
    snapshot = saved_task(tmp_path)['health']['progress']
    assert snapshot['total'] == 2 and snapshot['complete'] is False
    assert snapshot['at'] == 1000.0

def test_appearing_candidate_submits_without_a_history_refresh(tmp_path, monkeypatch, capsys):
    class WatchingSchool(School):
        queries_after_baseline = None
        queries_at_submit = None

        def request(self, method, url, **kwargs):
            if url.endswith('addReservation.do'):
                WatchingSchool.queries_at_submit = EventHistoryReader.queries
            return super().request(method, url, **kwargs)

    school = WatchingSchool()
    school.mine = attended()
    event_driven_history(monkeypatch, school)
    now = [1000.0]
    waits = []
    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 1:
            candidate = lecture('extra', HDLX_DISPLAY=OTHER)
            school.activities = [candidate]
            FakePoller.rows_override = [candidate]
            now[0] += 10
            WatchingSchool.queries_after_baseline = EventHistoryReader.queries
            return
        raise KeyboardInterrupt
    FakePoller.on_timeout = wait
    options = background_options(tmp_path)
    options['clock'] = lambda: now[0]
    assert execute(school, tmp_path, **options) == 130
    assert WatchingSchool.queries_after_baseline == 1
    assert school.submitted == ['extra']
    # A candidate must use the baseline without issuing or waiting for a history query.
    assert WatchingSchool.queries_at_submit == 1
    assert saved_task(tmp_path)['status'] == 'scanning'
    assert saved_task(tmp_path)['health']['progress']['total'] == 9
    assert capsys.readouterr().out.count('event=goal_completed') == 1

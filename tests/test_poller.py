"""Background reader threads, runtime helpers, captcha worker, snapshot freshness, concurrency, and timeout recovery."""

import threading
import time
import json
from datetime import datetime
from urllib.parse import urlsplit

import pytest
import requests

from seu_reserve.client import AuthenticationExpired, AuthenticationRejected, RemoteError
from seu_reserve.poller import EVENT_ATTEMPTS, ActivityPoller, Snapshot, error_reason
import seu_reserve.app as app
from seu_reserve.client import Client
from seu_reserve.model import SHANGHAI
from seu_reserve.state import Task
from seu_reserve.app import Settings
from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
import seu_reserve.app as app_module
import seu_reserve.client as client_module
from seu_reserve.runtime import CaptchaSupply, CaptchaWorker, LocalLogs, PreparedCaptcha, WorkSignal

from fakes import ActivitySchool, FakeMyActivitiesPoller, FakePoller, OPEN, School, activity, diagnostics_rows, execute, install_reader_sessions, interrupted, lecture, moment, native_activity, seed_opening_selection

def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()

def test_dynamic_poll_interval_is_measured_from_request_start():
    now = [0.0]
    starts, waits = [], []
    intervals = iter([.1, .75, .05])

    def query():
        starts.append(now[0])
        now[0] += .15
        if len(starts) == 3:
            poller._stop.set()
        return []

    class Wake:
        def wait(self, seconds):
            waits.append(seconds)
            now[0] += seconds
            return False

        def clear(self):
            pass

    poller = ActivityPoller(query, interval=lambda: next(intervals), clock=lambda: now[0])
    poller._wake = Wake()
    poller._run()
    # Each schedule is measured from request start: a query that already took .15s leaves no
    # extra wait for a .1s interval, while a .75s interval leaves only the remaining .6s.
    assert starts == pytest.approx([0, .15, .90])
    assert waits == pytest.approx([.6])

def test_success_publishes_a_snapshot_and_failure_keeps_the_previous_one():
    results = iter([[{'WID': 'one'}], RemoteError('network_timeout'), [{'WID': 'two'}]])

    def query():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    errors = []
    poller = ActivityPoller(query, interval=.25, clock=lambda: 55.0, on_error=errors.append)
    assert poller.poll_once() is True
    first, version = poller.snapshot_with_version()
    assert first == Snapshot(rows=[{'WID': 'one'}], at=55.0, started=55.0, seconds=0.0)
    assert version == 1

    assert poller.poll_once() is False
    # A failure publishes nothing: the old snapshot and version stay readable, no error state
    # is attached to them, and the failure only reaches the local error sink.
    assert poller.snapshot() is first
    assert poller.snapshot_for_scan() == (first, 1)
    assert poller.snapshot_with_version() == (first, 1)
    assert poller.polls == 2
    assert [error_reason(exc) for exc in errors] == ['network_timeout']
    assert not hasattr(first, 'error')

    assert poller.poll_once() is True
    latest, version = poller.snapshot_with_version()
    assert latest is not None and latest.rows == [{'WID': 'two'}] and version == 2
    assert latest.at == 55.0 and latest.started == 55.0 and latest.seconds == 0.0

def test_authentication_error_keeps_the_snapshot_and_stops_the_thread():
    calls = []
    errors = []
    exits = []

    def query():
        calls.append(1)
        if len(calls) == 1:
            return [{'WID': 'one'}]
        raise AuthenticationExpired('business_authentication_expired', http_status=401)

    poller = ActivityPoller(query, interval=.01, on_error=errors.append, on_exit=lambda: exits.append(1),
                            name='auth-reader')
    poller.start()
    try:
        assert wait_until(lambda: poller.auth_expired and not poller.running)
    finally:
        poller.stop()
    snapshot, version = poller.snapshot_with_version()
    assert snapshot is not None and snapshot.rows == [{'WID': 'one'}] and version == 1
    assert isinstance(errors[0], AuthenticationExpired)
    assert exits == [1]

@pytest.mark.parametrize('failure', [
    RemoteError('network_timeout'),
    RemoteError('http_failure', http_status=503),
    ValueError('boom'),
])
@pytest.mark.parametrize('interval', [.01, None])
def test_ordinary_failure_never_stops_the_reader(interval, failure):
    errors = []

    def query():
        raise failure

    poller = ActivityPoller(query, interval=interval, on_error=errors.append)
    poller.start()
    try:
        if interval is None:
            assert wait_until(lambda: poller.exhausted)
        else:
            assert wait_until(lambda: len(errors) >= 2)
        assert not poller.auth_expired
        assert poller.snapshot() is None
    finally:
        poller.stop()
    assert errors

@pytest.mark.parametrize('interval', [.01, None])
def test_authentication_rejection_ends_the_reader(interval):
    errors = []

    def query():
        raise AuthenticationRejected('authentication_rejected')

    poller = ActivityPoller(query, interval=interval, on_error=errors.append)
    poller.start()
    try:
        if interval is None:
            assert wait_until(lambda: poller.exhausted)
            assert poller.running and not poller.auth_expired
        else:
            assert wait_until(lambda: poller.auth_expired and not poller.running)
    finally:
        poller.stop()
    assert isinstance(errors[0], AuthenticationRejected)

@pytest.mark.parametrize('error, reason', [
    (RemoteError('network_timeout'), 'network_timeout'),
    (RemoteError('http_failure', http_status=429), 'http_failure'),
    # Only a fixed lowercase code may be copied; anything else stays a class name so response
    # or exception text can never leak into the local diagnostics.
    (RemoteError('PRIVATE server text'), 'RemoteError'),
    (ValueError('boom'), 'ValueError'),
])
def test_error_reason_is_a_fixed_log_safe_code(error, reason):
    assert error_reason(error) == reason

def test_thread_polls_until_stopped():
    called = threading.Event()
    calls = []

    def query():
        calls.append('one')
        called.set()
        return []

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic)
    poller.start()
    assert called.wait(2.0)
    poller.stop()
    assert not poller.running
    assert calls
    snapshot = poller.snapshot()
    assert snapshot is not None and snapshot.rows == []

def test_snapshot_with_version_returns_a_consistent_pair():
    counter = [0]

    def query():
        counter[0] += 1
        return [{'v': counter[0]}]

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic)
    poller.start()
    pairs = []
    try:
        deadline = time.monotonic() + 1.0
        while len(pairs) < 50 and time.monotonic() < deadline:
            snapshot, version = poller.snapshot_with_version()
            if snapshot is not None:
                pairs.append((snapshot.rows[0]['v'], version))
            time.sleep(0.001)
    finally:
        poller.stop()
    assert len(pairs) >= 10
    # Rows from publication N and version N are published under the same lock, so a reader can
    # never mark a version consumed while holding older rows.
    assert all(row == version for row, version in pairs)

def test_request_refresh_polls_immediately_instead_of_waiting_for_the_interval():
    polls = []
    poller = ActivityPoller(lambda: polls.append(time.monotonic()) or [], interval=10.0,
                            clock=time.monotonic)
    poller.start()
    try:
        assert wait_until(lambda: len(polls) == 1)
        before = time.monotonic()
        poller.request_refresh()
        assert wait_until(lambda: len(polls) >= 2, timeout=2.0)
        assert time.monotonic() - before < 5.0
    finally:
        poller.stop()

def test_request_refresh_returns_zero_when_not_running():
    poller = ActivityPoller(lambda: [], interval=1.0)
    assert poller.request_refresh() == 0

def test_stop_without_join_does_not_block_on_a_slow_request_and_closes_on_exit():
    started = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def query():
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic,
                            on_exit=closed.set)
    poller.start()
    assert started.wait(2.0)
    before = time.monotonic()
    poller.stop(join=False)
    assert time.monotonic() - before < 0.2
    assert not closed.is_set()
    assert poller.in_flight_since is not None
    release.set()
    assert closed.wait(2.0)

def test_refresh_request_during_an_in_flight_query_is_coalesced():
    calls = []
    started = threading.Event()
    release = threading.Event()

    def query():
        calls.append(time.monotonic())
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=10.0, clock=time.monotonic)
    poller.start()
    assert started.wait(2.0)
    assert poller.request_refresh() == 1   # the in-flight query satisfies this request
    release.set()
    time.sleep(0.2)
    try:
        assert len(calls) == 1
    finally:
        poller.stop()

def test_stop_during_in_flight_refresh_query_exits_without_the_interval_wait():
    started = threading.Event()
    release = threading.Event()
    exited = threading.Event()
    calls = []

    def query():
        calls.append(time.monotonic())
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=20.0, clock=time.monotonic,
                            on_exit=exited.set)
    poller.start()
    assert started.wait(2.0)
    poller.request_refresh()
    poller.stop(join=False)
    release.set()
    # The refresh clear must not swallow the stop wake: without the stop re-check this would
    # wait the full 20 s interval before the worker closes its session.
    assert exited.wait(2.0)
    assert len(calls) == 1

def test_stop_signal_interrupts_the_interval_wait():
    calls = []
    poller = ActivityPoller(lambda: calls.append(time.monotonic()) or [], interval=60.0)
    poller.start()
    try:
        assert wait_until(lambda: len(calls) == 1)
    finally:
        poller.stop()

def test_time_driven_failure_reports_error_and_retries_next_interval():
    starts = []
    errors = []

    def query():
        starts.append(time.monotonic())
        raise RemoteError('network_timeout', request_not_sent=True)

    poller = ActivityPoller(query, interval=.15, on_error=errors.append)
    poller.start()
    try:
        assert wait_until(lambda: len(starts) >= 3)
    finally:
        poller.stop()
    assert poller.snapshot() is None
    assert len(errors) >= 3
    # A time-driven reader never retries immediately: the next attempt waits a full interval.
    assert all(later - earlier >= .1 for earlier, later in zip(starts, starts[1:]))

def test_event_driven_task_uses_three_immediate_attempts_then_waits_for_a_new_refresh():
    calls = []
    errors = []

    def query():
        calls.append(1)
        raise RemoteError('network_timeout', request_not_sent=True)

    poller = ActivityPoller(query, interval=None, on_error=errors.append)
    poller.start()
    try:
        assert wait_until(lambda: poller.exhausted)
        assert len(calls) == EVENT_ATTEMPTS == 3
        assert len(errors) == EVENT_ATTEMPTS
        time.sleep(.1)
        assert len(calls) == EVENT_ATTEMPTS
        assert not poller.auth_expired
        assert isinstance(errors[0], RemoteError)
        # The next event re-arms exactly one bounded task; it never auto-redispatches.
        assert poller.request_refresh() > 0
        assert wait_until(lambda: len(calls) >= 2 * EVENT_ATTEMPTS and poller.exhausted)
        time.sleep(.1)
        assert len(calls) == 2 * EVENT_ATTEMPTS
    finally:
        poller.stop()

def test_event_driven_success_waits_for_the_next_refresh():
    calls = []

    def query():
        calls.append(1)
        return [{'WID': 'one'}]

    poller = ActivityPoller(query, interval=None)
    poller.start()
    try:
        assert wait_until(lambda: len(calls) == 1 and poller.snapshot() is not None)
        time.sleep(.1)
        assert len(calls) == 1
        poller.request_refresh()
        assert wait_until(lambda: len(calls) == 2)
        time.sleep(.1)
        assert len(calls) == 2
        snapshot = poller.snapshot()
        assert snapshot is not None and snapshot.rows == [{'WID': 'one'}]
    finally:
        poller.stop()

def test_event_driven_refresh_merged_into_an_in_flight_attempt_is_not_replayed():
    """One refresh merged into a failing in-flight query must not replay a whole failure round."""
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def query():
        calls.append(threading.current_thread().name)
        entered.set()
        release.wait(2)
        raise RemoteError('http_failure', http_status=503)

    reader = ActivityPoller(query, interval=None)
    reader.start()
    try:
        assert entered.wait(2)
        assert reader.request_refresh() == 1
        release.set()
        assert wait_until(lambda: reader.exhausted and len(calls) >= EVENT_ATTEMPTS)
        time.sleep(.15)
        # A stale wake from the already-satisfied merged request would immediately start a
        # second three-failure round here.
        assert len(calls) == EVENT_ATTEMPTS
        # A genuinely new refresh event still gets exactly one bounded round.
        reader.request_refresh()
        assert wait_until(lambda: reader.exhausted and len(calls) >= 2 * EVENT_ATTEMPTS)
        time.sleep(.15)
        assert len(calls) == 2 * EVENT_ATTEMPTS
    finally:
        release.set()
        reader.stop()

def test_reschedule_recomputes_the_interval_without_an_extra_query():
    starts = []
    interval = [1.0]
    first = threading.Event()

    def query():
        starts.append(time.monotonic())
        first.set()
        return []

    reader = ActivityPoller(query, interval=lambda: interval[0])
    reader.start()
    try:
        assert first.wait(2)
        interval[0] = .15
        reader.reschedule()
        time.sleep(.04)
        assert len(starts) == 1
        assert wait_until(lambda: len(starts) >= 2, timeout=.7)
        assert .12 <= starts[1] - starts[0] < .7
    finally:
        reader.stop()

def test_event_driven_reader_ignores_reschedule():
    """A phase change updates the budget but must not query an event-driven owner by itself."""
    calls = []
    first = threading.Event()

    def query():
        calls.append(time.monotonic())
        first.set()
        return []

    reader = ActivityPoller(query, interval=None)
    reader.start()
    try:
        assert first.wait(2)
        reader.reschedule()
        time.sleep(.15)
        assert len(calls) == 1
        reader.request_refresh()
        assert wait_until(lambda: len(calls) == 2, timeout=.7)
        time.sleep(.1)
        assert len(calls) == 2
    finally:
        reader.stop()

@pytest.mark.parametrize(('offset','phase','expected'),[
    (-31,'normal',10),(-30,'normal',10),(-10.01,'normal',10),(-10,'fast',10),(-5,'fast',10),
    (9.99,'fast',10),(10,'slow',10),(299.99,'slow',10),(300,'normal',10),
])
def test_shared_read_policy_at_phase_boundaries(offset,phase,expected):
    policy=app.read_policy([(1000,1300)],1000+offset)
    assert (policy.phase, policy.timeout) == (phase, expected)

def test_normal_readers_book_and_mail_does_not_block_scanning(tmp_path, monkeypatch):
    school = School()
    school.activities = [lecture()]
    calls = []
    writers = []
    save = Task.save
    def save_on_owner(task):
        writers.append(threading.current_thread().name)
        return save(task)
    monkeypatch.setattr(Task, 'save', save_on_owner)
    install_reader_sessions(monkeypatch, school, calls)
    monkeypatch.setattr(app.random, 'uniform', lambda low, high: .02)
    mailed, release, stopped = threading.Event(), threading.Event(), threading.Event()
    result = []
    send_threads = []
    def notify(event):
        send_threads.append(threading.current_thread().name)
        mailed.set()
        assert release.wait(3)
    def runner():
        result.append(app.run(app.Settings(state_dir=tmp_path, mail_success=True),
            session=school, environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
            notify=notify, recognize=lambda _: '1234', stop=stopped.is_set))
    thread = threading.Thread(target=runner, name='task-owner')
    thread.start()
    try:
        assert mailed.wait(3)
        before = len(calls)
        deadline = time.monotonic()+2
        while len(calls) <= before and time.monotonic()<deadline:
            time.sleep(.01)
        assert len(calls)>before
    finally:
        release.set()
        stopped.set()
        thread.join(4)
    assert result == [130]
    assert school.submitted == ['one']
    assert send_threads == ['mail-sender']
    assert {name for _,name,_,_ in calls} == {'activities-reader','history-reader'}
    assert all(budget == 10 for _,name,_,budget in calls)
    state = json.loads((tmp_path/'task.json').read_text(encoding='utf-8'))
    assert state['status'] != 'pending'
    assert set(writers) == {'task-owner'}

def test_phase_switch_keeps_both_reader_threads_and_changes_budgets(tmp_path, monkeypatch):
    school = School()
    base=time.time()
    school.server_now = datetime.fromtimestamp(base - 30, SHANGHAI).strftime('%Y-%m-%d %H:%M:%S')
    opening=datetime.fromtimestamp(base+120,SHANGHAI).strftime('%Y-%m-%d %H:%M:%S')
    school.activities=[native_activity(opens=opening,closes='2030-01-01 09:00:00',SFKSYY=0)]
    calls=[]
    install_reader_sessions(monkeypatch,school,calls)
    monkeypatch.setattr(app.random,'uniform',lambda low,high:.02)
    offset=[0.0]
    stopped=threading.Event()
    thread=threading.Thread(target=lambda:app.run(app.Settings(state_dir=tmp_path,prewarm=False,
        captcha_prefetch=False),session=school,environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
        recognize=lambda _:'1234',clock=lambda:time.time()+offset[0],stop=stopped.is_set))
    thread.start()
    try:
        for shift in (0,100,117):
            offset[0]=shift
            count=len(calls)
            deadline=time.monotonic()+2
            while len(calls)<count+2 and time.monotonic()<deadline:
                time.sleep(.01)
            assert len(calls)>=count+2
    finally:
        stopped.set()
        thread.join(4)
    assert not thread.is_alive()
    for name in ('activities-reader','history-reader'):
        assert len({ident for _,role,ident,_ in calls if role==name})==1
    assert {budget for _,name,_,budget in calls if name == 'activities-reader'} == {10}
    assert {budget for _,name,_,budget in calls if name == 'history-reader'} == {10}
    assert not school.submitted

def test_transient_reader_failure_recovers_without_replacing_healthy_threads(tmp_path, monkeypatch):
    class FlakySchool(School):
        failed = False
        def request(self,method,url,**kwargs):
            if url.endswith('queryActivityList.do') and not self.failed:
                self.failed=True
                raise requests.Timeout('constructed failure')
            return super().request(method,url,**kwargs)
    school=FlakySchool()
    calls=[]
    install_reader_sessions(monkeypatch,school,calls)
    monkeypatch.setattr(app.random,'uniform',lambda low,high:.02)
    stopped=threading.Event()
    result=[]
    runner=threading.Thread(target=lambda:result.append(app.run(app.Settings(state_dir=tmp_path),
        session=school,environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
        recognize=lambda _:'1234',stop=stopped.is_set)))
    runner.start()
    try:
        deadline=time.monotonic()+3
        while sum(endpoint=='queryActivityList.do' for endpoint,*_ in calls)<3 and time.monotonic()<deadline:
            time.sleep(.01)
    finally:
        stopped.set();runner.join(4)
    assert result==[130]
    assert sum(endpoint=='queryActivityList.do' for endpoint,*_ in calls)>=3
    for name in ('activities-reader','history-reader'):
        assert len({ident for _,role,ident,_ in calls if role==name})==1

def test_rate_limited_reader_is_an_ordinary_failure_and_keeps_cycling(tmp_path,monkeypatch):
    class LimitedSchool(School):
        limited_at=None
        after=[]
        def request(self,method,url,**kwargs):
            if url.endswith(('queryActivityList.do','queryMyActivityList.do')):
                self.after.append(time.monotonic())
            if url.endswith('queryActivityList.do') and self.limited_at is None:
                self.limited_at=time.monotonic()
                response=requests.Response();response.status_code=429
                response.headers['Retry-After']='1';response._content=b''
                return response
            return super().request(method,url,**kwargs)
    school=LimitedSchool();calls=[]
    install_reader_sessions(monkeypatch,school,calls)
    monkeypatch.setattr(app.random,'uniform',lambda low,high:.02)
    stopped=threading.Event()
    runner=threading.Thread(target=lambda:app.run(app.Settings(state_dir=tmp_path),session=school,
        environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},
        recognize=lambda _:'1234',stop=stopped.is_set))
    runner.start()
    try:
        deadline=time.monotonic()+3
        while sum(endpoint=='queryActivityList.do' for endpoint,*_ in calls)<3 and time.monotonic()<deadline:
            time.sleep(.01)
    finally:
        stopped.set();runner.join(4)
    assert school.limited_at is not None
    # 429 is an ordinary failure: the next read follows on the normal cadence, with no shared wait.
    later=[t for t in school.after if t>school.limited_at]
    assert later and min(later)-school.limited_at<.5
    for name in ('activities-reader','history-reader'):
        assert len({ident for _,role,ident,_ in calls if role==name})==1

def test_opening_alert_queues_immediately_after_its_failure_threshold(tmp_path, monkeypatch, capsys):
    now=time.time()
    task=Task(tmp_path,'test-user')
    task.data['query_failure_since']=now-301
    task.data['selection']=dict(updated_at=now,activities=[dict(title='constructed',reason='reservation_not_started',
        reservation_start=datetime.fromtimestamp(now,SHANGHAI).isoformat(),
        reservation_end=datetime.fromtimestamp(now+300,SHANGHAI).isoformat())])
    task.save();task.close()
    class FailingSchool(School):
        def request(self,method,url,**kwargs):
            if url.endswith('queryActivityList.do'):
                raise requests.Timeout('constructed outage')
            return super().request(method,url,**kwargs)
    school=FailingSchool();calls=[]
    install_reader_sessions(monkeypatch,school,calls)
    sent=threading.Event();messages=[]
    def notify(event):
        messages.append((event,threading.current_thread().name));sent.set()
    stopped=threading.Event()
    runner=threading.Thread(target=lambda:app.run(app.Settings(state_dir=tmp_path),session=school,
        environ={'SEU_USERNAME':'test-user','SEU_PASSWORD':'test-password'},notify=notify,
        recognize=lambda _:'1234',stop=stopped.is_set))
    runner.start()
    try:
        assert sent.wait(2)
    finally:
        stopped.set();runner.join(4)
    assert messages==[('query_failure','mail-sender')]
    state=json.loads((tmp_path/'task.json').read_text(encoding='utf-8'))
    assert 'query_failure' in state['alerts']
    assert 'notification_deferred' not in capsys.readouterr().out
    assert not (tmp_path / 'events.log').exists()

@pytest.mark.parametrize('prewarm', [True, False])
def test_fast_opening_notifies_history_for_login_and_t9(tmp_path,monkeypatch,prewarm):
    start=moment('2026-10-18 12:00:00').timestamp()
    now=[start+4]
    seed_opening_selection(tmp_path,start='2026-10-18T12:00:10+08:00')
    row=native_activity(opens='2026-10-18 12:00:10');row.update(YYRS=1, HDZRS=1)
    monkeypatch.setattr(app,'ActivityPoller',FakePoller)
    notifications = []
    class History(FakeMyActivitiesPoller):
        def request_refresh(self):
            notifications.append(now[0])
            return super().request_refresh()
    monkeypatch.setattr(app,'new_history_poller',History)
    for key,value in dict(instances=[],next_rows=[row],rows_override=None,at_offset=0,
                           next_error=None,next_wake_once=False,withhold=False).items():
        monkeypatch.setattr(FakePoller,key,value)
    for key,value in dict(rows=[],error=None,reason=None,retry_after=0,server_directed=False,starts=0).items():
        monkeypatch.setattr(FakeMyActivitiesPoller,key,value)
    monkeypatch.setattr(app.random,'uniform',lambda lower,upper:.075)
    def wait(seconds):
        now[0]+=seconds
        if now[0]>=start+11:
            raise KeyboardInterrupt
    monkeypatch.setattr(FakePoller,'on_timeout',wait)
    school=School();school.activities=[row]
    assert execute(school,tmp_path,clock=lambda:now[0],sleep=wait,background_poller=True,
        settings=app.Settings(state_dir=tmp_path,prewarm=prewarm,captcha_prefetch=False))==130
    # The login baseline and the T-9 window are the only refresh events in this scan.
    assert len(notifications) == 2
    assert all(abs(value - (start + 4)) < .1 for value in notifications)
    assert not any(url.endswith('queryMyActivityList.do') for _,url,_ in school.requests)

def until(predicate, seconds=4):
    end = time.monotonic() + seconds
    while not predicate() and time.monotonic() < end:
        time.sleep(.005)
    assert predicate()

def test_main_rounds_continue_while_a_fresh_captcha_is_in_flight(tmp_path, monkeypatch):
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    list_calls, submit_threads, ocr_threads = [], [], []

    class SlowCaptcha(School):
        def request(self, method, url, **kwargs):
            endpoint = urlsplit(url).path.rsplit('/', 1)[-1]
            if endpoint == 'queryActivityList.do':
                list_calls.append(threading.get_ident())
            if endpoint == 'vcode.do':
                entered.set()
                assert release.wait(4)
            if endpoint == 'addReservation.do':
                submit_threads.append(threading.current_thread().name)
            return super().request(method, url, **kwargs)

    school = SlowCaptcha()
    school.activities = [lecture()]
    calls = []
    install_reader_sessions(monkeypatch, school, calls)
    monkeypatch.setattr(app.random, 'uniform', lambda *_: .02)
    runner = threading.Thread(name='task-owner', target=lambda: app.run(
        app.Settings(state_dir=tmp_path, captcha_prefetch=False), session=school,
        environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
        recognize=lambda _: ocr_threads.append(threading.get_ident()) or '1111',
        stop=stopped.is_set))
    runner.start()
    try:
        assert entered.wait(3)
        before = len(list_calls)
        # The fetch is blocked, but the main loop keeps scanning rounds instead of waiting.
        until(lambda: len(list_calls) >= before + 2, seconds=3)
        assert not school.submitted
        assert ocr_threads == []
        release.set()
        until(lambda: bool(school.submitted))
    finally:
        stopped.set()
        release.set()
        runner.join(5)
    assert not runner.is_alive()
    assert school.submitted == ['one']
    assert submit_threads == ['task-owner']
    assert len(set(ocr_threads)) == 1 and ocr_threads[0] != threading.get_ident()
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['version'] == 3
    confirmed_ids = set(saved['confirmed_reservations']) | {
        row['wid'] for row in saved.get('my_activities_snapshot', {}).get('rows', [])
    }
    assert confirmed_ids == {'one'}
    assert not any(key in saved for key in ('cooldowns', 'retry_at', 'holds', 'pending_since'))

def test_rejected_captcha_is_replaced_in_the_next_round(tmp_path, monkeypatch):
    stopped = threading.Event()
    school = School()
    school.activities = [lecture()]
    school.submit_replies = [{'code': -1, 'msg': '验证码错误'}, {'code': 0, 'datas': 1}]
    submitted_codes = []
    recognized = []

    def recognize(_):
        code = '1111' if not recognized else '2222'
        recognized.append(code)
        return code

    original_request = school.request

    def observed_request(method, url, **kwargs):
        if urlsplit(url).path.endswith('addReservation.do'):
            submitted_codes.append(kwargs['data']['vcode'])
        return original_request(method, url, **kwargs)

    monkeypatch.setattr(school, 'request', observed_request)
    calls = []
    install_reader_sessions(monkeypatch, school, calls)
    monkeypatch.setattr(app.random, 'uniform', lambda *_: .02)
    runner = threading.Thread(name='task-owner', target=lambda: app.run(
        app.Settings(state_dir=tmp_path, captcha_prefetch=False), session=school,
        environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
        recognize=recognize, stop=stopped.is_set))
    runner.start()
    try:
        until(lambda: len(school.submitted) >= 2)
    finally:
        stopped.set()
        runner.join(5)
    assert not runner.is_alive()
    assert school.submitted == ['one', 'one']
    assert submitted_codes == ['1111', '2222']
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert not any(key in saved for key in ('cooldowns', 'retry_at', 'holds', 'pending_since'))
    outcomes = [row.get('outcome') for row in diagnostics_rows(tmp_path)
                if row.get('event') == 'submission_reply']
    assert outcomes == ['captcha_wrong', 'success']
    assert list(saved.get('confirmed_reservations', {})) == ['one']
    submission_rows = [row for row in diagnostics_rows(tmp_path)
                       if row.get('event') == 'submission_started']
    assert submission_rows[-1]['captcha_source'] == 'fresh'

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

def test_using_old_results_does_not_report_query_recovery_or_repeat_errors(tmp_path, monkeypatch, capsys):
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
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    errors = [row for row in saved['run_log']
              if row['kind'] == 'request_error' and row.get('endpoint') == 'queryActivityList.do']
    assert len(errors) == 1
    assert saved['query_failure_since'] == start
    assert 'event=query_failure' in capsys.readouterr().out

def test_background_poller_reads_list_during_opening(tmp_path, monkeypatch):
    gate = threading.Event()
    calls = []

    class Clone:
        session = None

        def activities(self):
            calls.append('poller')
            gate.set()
            if len(calls) > 1:
                # Keep this fixture limited to one successful list read.
                raise RuntimeError('single-read poller')
            return [activity()]

    monkeypatch.setattr(client_module.Client, 'clone_readonly', lambda self: Clone())
    school = ActivitySchool()
    school.activities = [activity()]

    def wait(seconds):
        assert gate.wait(2.0)
        raise KeyboardInterrupt

    assert execute(school, tmp_path, clock=lambda: OPEN, sleep=wait,
                   background_poller=True) == 130
    assert calls

def test_background_readers_start_outside_openings(tmp_path, monkeypatch):
    clones = []
    class Clone:
        session = None
        def activities(self):
            return []
        def mine(self):
            return []
    def clone(client):
        reader = Clone()
        clones.append(reader)
        return reader
    monkeypatch.setattr(client_module.Client, 'clone_readonly', clone)
    assert execute(School(), tmp_path, background_poller=True) == 130
    assert len(clones) == 2

@pytest.mark.parametrize('endpoint', [
    'queryActivityList.do', 'queryMyActivityList.do', 'vcode.do', 'addReservation.do'])
@pytest.mark.parametrize('timeout', [requests.ReadTimeout, requests.ConnectTimeout])
def test_timeout_never_persists_backoff_or_candidate_cooldown(tmp_path, monkeypatch, endpoint, timeout):
    school = School()
    school.activities = [lecture()]
    request = school.request
    failures = []

    def fail(method, url, **kwargs):
        if urlsplit(url).path.endswith(endpoint):
            failures.append(endpoint)
            raise timeout('constructed timeout')
        return request(method, url, **kwargs)

    monkeypatch.setattr(school, 'request', fail)

    def stop(seconds):
        saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
        assert saved['health']['phase'] != 'backoff'
        # No wait/backoff state is persisted any more: the failure only costs this round.
        assert not saved.get('retry_at') and not saved.get('retry_server')
        assert 'cooldowns' not in saved
        if endpoint == 'addReservation.do' and timeout is requests.ReadTimeout:
            assert saved['status'] == 'scanning'
        raise KeyboardInterrupt

    assert execute(school, tmp_path, sleep=stop) == 130
    assert failures and set(failures) == {endpoint}

def test_list_errors_wait_for_the_normal_interval_and_keep_the_last_snapshot():
    rows = [{'WID': 'one'}]
    calls, errors = [], []

    def query():
        calls.append(time.monotonic())
        if len(calls) <= 2:
            raise RemoteError('network_timeout')
        return list(rows)

    def until(predicate, seconds=3):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.005)
        assert predicate()

    reader = ActivityPoller(query, interval=.08, clock=time.monotonic,
                            on_error=errors.append, name='activity-reader')
    reader.start()
    try:
        assert reader.snapshot() is None
        until(lambda: reader.snapshot() is not None)
    finally:
        reader.stop()
    # A failure is not published as a snapshot and only retries at the normal interval.
    assert len(calls) >= 3
    assert calls[1] - calls[0] >= .05 and calls[2] - calls[1] >= .05
    assert [str(error) for error in errors] == ['network_timeout', 'network_timeout']
    assert reader.snapshot() is not None and reader.snapshot().rows == rows
    assert reader.polls >= 3

def test_publication_between_consumption_and_wait_is_not_lost():
    signal = WorkSignal()
    signal.set('activities')
    signal.clear()
    signal.set('history')
    signal.set('mail')
    assert signal.wait(0)
    assert signal.sources == {'history', 'mail'}
    signal.clear()
    assert not signal.wait(.001)

def test_condition_spurious_notification_does_not_report_new_work():
    signal = WorkSignal()
    result = []
    waiter = threading.Thread(target=lambda: result.append(signal.wait(.05)))
    waiter.start()
    with signal._condition:
        signal._condition.notify_all()
    waiter.join(1)
    assert result == [False]

def test_preparation_publishes_only_after_the_session_is_released():
    release = threading.Event()
    notified = threading.Event()
    def fetch():
        assert release.wait(1)
        return PreparedCaptcha('1234', 10, .1, .01, None)
    job = CaptchaWorker(notified.set)
    job.submit(fetch, generation=1)
    try:
        assert not job.ready
        with pytest.raises(RuntimeError, match='captcha_job_pending'):
            job.submit(fetch, generation=2)
        with pytest.raises(RuntimeError, match='captcha_result_unavailable'):
            job.result()
        release.set()
        assert notified.wait(1)
        with pytest.raises(RuntimeError, match='captcha_job_pending'):
            job.submit(fetch, generation=2)
        assert job.result().code == '1234'
        notified.clear()
        first_thread = job._thread
        job.submit(fetch, generation=2)
        assert notified.wait(1)
        assert job.number == 2 and job.generation == 2
        assert job._thread is first_thread
        assert job.result().code == '1234'
    finally:
        release.set()
        job.close()
    with pytest.raises(RuntimeError, match='captcha_worker_closed'):
        job.submit(fetch, generation=3)

def test_preparation_failure_returns_to_the_owner():
    notified = threading.Event()
    def fetch():
        raise ValueError('constructed_failure')
    job = CaptchaWorker(notified.set)
    job.submit(fetch, generation=1)
    try:
        assert notified.wait(1)
        with pytest.raises(ValueError, match='constructed_failure'):
            job.result()
        notified.clear()
        job.submit(lambda: PreparedCaptcha('1234', 10, .1, .01, None), generation=2)
        assert notified.wait(1)
        assert job.result().code == '1234'
    finally:
        job.close()

def test_captcha_supply_retries_and_refills_after_use_or_scheduled_rotation():
    now = [1000.0]
    fetched = []
    updated = threading.Event()

    def fetch(_):
        fetched.append(threading.current_thread())
        if len(fetched) == 1:
            return None
        return PreparedCaptcha(str(len(fetched)), now[0], 0, 0, None)

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=270,
                           on_update=updated.set, on_exit=lambda: None)
    try:
        assert updated.wait(1)
        code = supply.peek()
        assert code is not None and code.code == '2'
        updated.clear()
        assert supply.take(code)
        assert supply.peek() is None
        supply.used()
        assert updated.wait(1)
        assert supply.peek().code == '3'
        updated.clear()
        # Advance the virtual owner's clock and wake its timer without asking the consumer
        # to reject or refresh anything.
        with supply._condition:
            now[0] += 270
            supply._condition.notify_all()
        assert updated.wait(1)
        assert supply.peek().code == '4'
        assert len(set(fetched)) == 1
    finally:
        supply.stop()
        supply.join()

@pytest.mark.parametrize('clock_shift', [-10, 271])
def test_captcha_consumers_use_the_published_code_without_an_age_check(clock_shift):
    now = [1000.0]
    updated = threading.Event()
    code = PreparedCaptcha('1234', now[0], 0, 0, None)
    supply = CaptchaSupply(lambda _: code, clock=lambda: now[0], refresh_interval=270,
                           on_update=updated.set, on_exit=lambda: None)
    try:
        assert updated.wait(1)
        # Hold the owner's timer while moving the virtual clock: publication, rather than
        # elapsed time at the consumer, determines whether the code can be taken.
        with supply._condition:
            now[0] += clock_shift
            assert supply.peek() is code
            assert supply.take(code)
            assert supply.peek() is None
            assert not supply.take(code)
    finally:
        supply.stop()
        supply.join()

def test_logs_reuse_safe_descriptors_and_flush_complete_concurrent_lines(tmp_path, monkeypatch):
    import seu_reserve.runtime as runtime
    opened = []
    original = runtime.open_nofollow
    def counted(path, flags):
        opened.append(path.name)
        return original(path, flags)
    monkeypatch.setattr(runtime, 'open_nofollow', counted)
    logs = LocalLogs(tmp_path)
    def write(worker):
        for sequence in range(40):
            logs.append('diagnostics.jsonl', json.dumps([worker, sequence]))
    workers = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(2)
        assert not worker.is_alive()
    rows = [json.loads(line) for line in (tmp_path/'diagnostics.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(rows) == 160 and len({tuple(row) for row in rows}) == 160
    assert opened == ['diagnostics.jsonl']
    logs.close()
    (tmp_path/'diagnostics.jsonl').unlink()
    logs.append('diagnostics.jsonl', 'late reader callback')
    assert not (tmp_path/'diagnostics.jsonl').exists()

def test_failed_log_open_can_retry_and_does_not_accept_other_paths(tmp_path, monkeypatch):
    import seu_reserve.runtime as runtime
    original = runtime.open_nofollow
    def fail(path, flags):
        raise OSError('constructed_failure')
    logs = LocalLogs(tmp_path)
    monkeypatch.setattr(runtime, 'open_nofollow', fail)
    with pytest.raises(OSError):
        logs.append('diagnostics.jsonl', 'first')
    monkeypatch.setattr(runtime, 'open_nofollow', original)
    logs.append('diagnostics.jsonl', 'second')
    for rejected in ('events.log', '../task.json'):
        with pytest.raises(ValueError, match='invalid_log_name'):
            logs.append(rejected, 'invalid')
    logs.close()
    assert (tmp_path / 'diagnostics.jsonl').read_text(encoding='utf-8').splitlines() == ['second']

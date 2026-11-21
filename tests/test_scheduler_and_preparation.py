import json
import math
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

import seu_reserve.app as app
import pytest
import requests
from seu_reserve.model import SHANGHAI
from test_app import School, diagnostics_rows, execute, lecture, native_activity, seed_opening_selection
from test_unified_workers import install_reader_sessions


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
        checkpoint = json.loads((tmp_path/'task.json').read_text())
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
                phase = json.loads(path.read_text()).get('health', {}).get('phase')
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

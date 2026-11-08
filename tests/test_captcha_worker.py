"""Round-based captcha wiring: the main loop never waits for a preparation task."""

import json
import threading
import time
from urllib.parse import urlsplit

import seu_reserve.app as app
from test_app import School, diagnostics_rows, lecture
from test_unified_workers import install_reader_sessions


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
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert saved['version'] == 3
    assert list(saved['confirmed_reservations']) == ['one']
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
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert not any(key in saved for key in ('cooldowns', 'retry_at', 'holds', 'pending_since'))
    outcomes = [row.get('outcome') for row in diagnostics_rows(tmp_path)
                if row.get('event') == 'submission_reply']
    assert outcomes == ['captcha_wrong', 'success']
    assert list(saved.get('confirmed_reservations', {})) == ['one']
    submission_rows = [row for row in diagnostics_rows(tmp_path)
                       if row.get('event') == 'submission_started']
    assert submission_rows[-1]['captcha_source'] == 'fresh'

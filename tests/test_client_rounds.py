"""The school-compatible client consumes snapshots on its own schedule."""

import json
import threading
import time
from unittest.mock import patch

import pytest
import requests

import seu_reserve.app as app
from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
from seu_reserve.runtime import CaptchaSupply, PreparedCaptcha
from seu_reserve.state import Task
from test_app import School, execute, lecture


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
    saved = json.loads((tmp_path / 'task.json').read_text())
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
    saved = json.loads((tmp_path / 'task.json').read_text())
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
    saved = json.loads((tmp_path / 'task.json').read_text())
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
    assert json.loads((tmp_path / 'task.json').read_text())['status'] == 'scanning'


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

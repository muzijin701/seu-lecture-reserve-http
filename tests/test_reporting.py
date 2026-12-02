"""Mail notifications, diagnostics logs, run records, and health tracking."""

import json
import smtplib
import socket
import ssl
from unittest.mock import MagicMock
import threading
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest
import requests

from seu_reserve.accounts import AccountInput, Accounts
from seu_reserve.app import Settings, rotate_diagnostics, run
from seu_reserve.mail import MailWorker, mail_history
from seu_reserve.manager import Manager
from seu_reserve.model import SERIES_CATEGORIES, moment
from seu_reserve.state import Task, task_running

from fakes import ActivitySchool, CLOSE, OPEN, School, activity, attended, execute, interrupted, lecture

MAIL = {'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'PRIVATE school password',
        'SMTP_USERNAME': 'sender@gmail.com', 'SMTP_PASSWORD': 'PRIVATE mail password'}

@pytest.fixture
def smtp(monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr('smtplib.SMTP_SSL', connection)
    return connection.return_value.__enter__.return_value

def mailed_run(school, directory, **options):
    options.setdefault('background_poller', False)
    options.setdefault('sleep', interrupted)
    options.setdefault('clock', lambda: 1000)
    options.setdefault('prompt', interrupted)
    return run(Settings(state_dir=directory), session=school, environ=MAIL,
               recognize=lambda _: '1234', **options)

def clear_retry(directory):
    path = directory / 'task.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    saved['retry_at'] = 0
    path.write_text(json.dumps(saved), encoding='utf-8')

def advancing(start, stop_after=5):
    """Advance simulated time until the five-minute query alert is due.

    The bounded short backoff retries every few seconds, so reaching five minutes needs many
    iterations; stop_after is kept for call-site compatibility.
    """
    state = {'now': start}
    waits = []
    def wait(seconds):
        waits.append(seconds)
        state['now'] += seconds
        if state['now'] - start >= 310 or len(waits) >= 300:
            raise KeyboardInterrupt
    return state, waits, wait

def test_booking_and_goal_completion_are_recorded_but_not_mailed(tmp_path, smtp, capsys):
    school = School()
    school.mine = attended(7)
    school.activities = [lecture(SFDK='1')]
    # Reaching the reference target no longer stops the task; it keeps scanning.
    assert mailed_run(school, tmp_path, sleep=interrupted, clock=lambda: 1000) == 130
    assert smtp.send_message.call_count == 0
    log = capsys.readouterr().out
    assert 'event=reservation_succeeded' in log and 'event=goal_completed' in log
    assert json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['status'] == 'scanning'

def test_success_mail_is_short_and_human_readable(tmp_path, smtp):
    school = School()
    school.activities = [lecture()]
    assert run(Settings(state_dir=tmp_path, mail_success=True), session=school,
               environ=MAIL, background_poller=False, sleep=interrupted,
               clock=lambda: 1000, prompt=interrupted, recognize=lambda _: '1234') == 130
    assert smtp.send_message.call_count == 1
    message = smtp.send_message.call_args.args[0]
    body = message.get_content()
    assert message['Subject'].startswith('【东南大学讲座预约·')
    assert '预约成功' in message['Subject']
    assert '本次：' in body and '进度：' in body and '账号：' in body
    assert '账号：user' in body
    assert '不需要你操作' in body
    assert '事件：' not in body and 'uv run' not in body

def test_removed_mail_events_reject_old_state():
    # Removed notification events are intentionally incompatible with old state files.
    with pytest.raises(ValueError):
        mail_history({'last_mail_at': 1000, 'last_mail_status': 'accepted',
                      'last_mail_error': 'none', 'last_mail_event': 'reservation_unconfirmed',
                      'last_mail_duration_seconds': 0.1})

def test_no_daily_report_at_twenty_and_no_report_timestamp(tmp_path, smtp):
    school = School()
    school.mine = attended(5)
    now = moment('2026-10-18 20:00:00').timestamp()
    assert mailed_run(school, tmp_path, clock=lambda: now) == 130
    assert smtp.send_message.call_count == 0
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'last_report_at' not in saved and saved['health']['last_mail_event'] == 'none'

def test_query_failure_mails_once_after_five_minutes_and_recovery_does_not(tmp_path, smtp, capsys):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    school.query_statuses = [503] * 300
    state, waits, wait = advancing(1000.0, 5)
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=wait) == 130
    assert waits and 4 <= waits[0] <= 6
    assert smtp.send_message.call_count == 1
    assert '查询连续失败' in smtp.send_message.call_args.args[0]['Subject']
    message = smtp.send_message.call_args.args[0]
    body = message.get_content()
    assert message['Subject'].startswith('【东南大学讲座预约·')
    assert '一般无需操作' in body
    assert '进度：' in body and '账号：' in body
    assert '事件：' not in body and 'uv run' not in body and '最近业务错误' not in body
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['query_failure_since'] == 1000 and 'query_failure' in saved['alerts']
    clear_retry(tmp_path)
    school.query_statuses = []
    def stop(seconds):
        raise KeyboardInterrupt
    capsys.readouterr()
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop) == 130
    assert smtp.send_message.call_count == 1
    assert 'event=query_recovered' in capsys.readouterr().out
    recovered = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'query_failure_since' not in recovered and 'query_failure' not in recovered['alerts']

def test_new_outage_after_recovery_alerts_again_after_five_minutes(tmp_path, smtp):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    school.query_statuses = [503] * 300
    state, waits, wait = advancing(1000.0, 5)
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=wait) == 130
    clear_retry(tmp_path)
    school.query_statuses = []
    def stop(seconds):
        raise KeyboardInterrupt
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop) == 130
    assert smtp.send_message.call_count == 1
    school.query_statuses = [503] * 300
    state, waits, wait = advancing(state['now'], 5)
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=wait) == 130
    assert smtp.send_message.call_count == 2

def test_partial_recovery_does_not_clear_query_alert(tmp_path, smtp):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    school.query_statuses = [503] * 300
    state, waits, wait = advancing(1000.0, 5)
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=wait) == 130
    assert smtp.send_message.call_count == 1
    clear_retry(tmp_path)
    school.query_statuses = [503]
    def stop_after_one(seconds):
        raise KeyboardInterrupt
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop_after_one) == 130
    assert smtp.send_message.call_count == 1
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'query_failure_since' in saved and 'query_failure' in saved['alerts']
    clear_retry(tmp_path)
    school.query_statuses = []
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop_after_one) == 130
    assert smtp.send_message.call_count == 1
    cleared = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert 'query_failure_since' not in cleared and 'query_failure' not in cleared['alerts']

def test_authentication_alert_attempt_survives_restart_even_if_mail_failed(tmp_path):
    school = School(sms=True)
    events = []
    def notify(event):
        events.append(event)
        raise OSError('PRIVATE SMTP failure')
    for _ in range(2):
        assert execute(school, tmp_path, notify=notify, prompt=interrupted) == 130
    assert events == ['authentication_required']

def test_query_alert_attempt_survives_restart_even_if_mail_failed(tmp_path):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    school.query_statuses = [503] * 300
    events = []
    def notify(event):
        events.append(event)
        raise OSError('PRIVATE SMTP failure')
    state, waits, wait = advancing(1000.0, 5)
    assert execute(school, tmp_path, notify=notify, clock=lambda: state['now'], sleep=wait) == 130
    assert events == ['query_failure']
    clear_retry(tmp_path)
    state, waits, wait = advancing(state['now'], 6)
    assert execute(school, tmp_path, notify=notify, clock=lambda: state['now'], sleep=wait) == 130
    assert events == ['query_failure']

def test_disabling_mail_does_not_consume_a_new_persistent_alert(tmp_path):
    school = School(sms=True)
    assert execute(school, tmp_path, notify=None) == 130
    assert not json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['alerts']
    events = []
    assert execute(school, tmp_path, notify=events.append) == 130
    assert events == ['authentication_required']

def test_mail_history_survives_disabled_restart_and_old_unknown_duration(tmp_path):
    assert execute(School(), tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    saved['health'].update(last_mail_at=900, mail_status='failed', last_mail_status='failed',
                           last_mail_error='tls_failed', last_mail_event='query_failure',
                           last_mail_duration_seconds=1.25)
    path.write_text(json.dumps(saved), encoding='utf-8')
    assert execute(School(), tmp_path, notify=None) == 130
    health = json.loads(path.read_text(encoding='utf-8'))['health']
    assert health['mail_status'] == 'disabled' and health['last_mail_status'] == 'failed'
    assert health['last_mail_error'] == 'tls_failed' and health['last_mail_event'] == 'query_failure'
    assert health['last_mail_duration_seconds'] == 1.25
    saved = json.loads(path.read_text(encoding='utf-8'))
    for key in ('last_mail_error', 'last_mail_event', 'last_mail_duration_seconds', 'last_mail_status'):
        saved['health'].pop(key)
    saved['health']['mail_status'] = 'failed'
    path.write_text(json.dumps(saved), encoding='utf-8')
    assert execute(School(), tmp_path, notify=None) == 130
    health = json.loads(path.read_text(encoding='utf-8'))['health']
    assert health['last_mail_error'] == 'unknown' and health['last_mail_duration_seconds'] is None

@pytest.mark.parametrize('error, reason', [
    (socket.gaierror('PRIVATE'), 'dns_failed'), (ConnectionRefusedError('PRIVATE'), 'connection_failed'),
    (ssl.SSLEOFError('PRIVATE'), 'tls_failed'), (TimeoutError('PRIVATE'), 'timeout'),
    (smtplib.SMTPAuthenticationError(535, b'PRIVATE'), 'authentication_failed'),
    (smtplib.SMTPSenderRefused(550, b'PRIVATE', 'private@example.org'), 'sender_refused'),
    (smtplib.SMTPRecipientsRefused({'private@example.org': (550, b'PRIVATE')}), 'recipient_refused'),
    (smtplib.SMTPDataError(554, b'PRIVATE'), 'message_rejected'),
    (smtplib.SMTPServerDisconnected('PRIVATE'), 'connection_failed'),
    (smtplib.SMTPException('PRIVATE'), 'smtp_failed'), (OSError('PRIVATE'), 'network_failed'),
    (RuntimeError('PRIVATE'), 'unknown'),
])
def test_test_mail_and_runtime_share_safe_failure_classification(tmp_path, smtp, capsys, error, reason):
    accounts = Accounts(tmp_path / 'state')
    account = accounts.create(AccountInput(
        username='10001', name='测试', password='synthetic', recipient='dest@example.com'))
    manager = Manager(accounts, {'SMTP_USERNAME': 'sender@gmail.com', 'SMTP_PASSWORD': 'PRIVATE'})
    try:
        smtp.send_message.side_effect = error
        with pytest.raises(ValueError, match=rf'^mail_{reason}$'):
            manager.test_mail(account['id'])
        assert not list((tmp_path / 'state').glob('accounts/*/task.json'))
    finally:
        manager.close()
    class FailedRuntime(School):
        def request(self, method, url, **kwargs):
            raise error
    school = FailedRuntime()
    assert mailed_run(school, tmp_path / 'runtime') == 1
    output = capsys.readouterr().out
    assert output.count('event=notification_failed reason=' + reason) == 1
    assert 'PRIVATE' not in output and 'private@example.org' not in output
    saved = json.loads((tmp_path / 'runtime' / 'task.json').read_text(encoding='utf-8'))['health']
    assert saved['last_mail_error'] == reason

def test_alert_mail_uses_current_confirmed_progress_without_details(tmp_path, smtp, capsys):
    school = School()
    school.mine = attended(3)
    school.mine[0]['HDMC'] = 'PRIVATE lecture title'
    school.query_statuses = [200] + [503] * 300
    state, waits, wait = advancing(1000.0, 5)
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=wait) == 130
    assert smtp.send_message.call_count == 1
    body = smtp.send_message.call_args.args[0].get_content()
    assert '进度：已预约 3 场（参考目标 8 场）' in body and '类别缺口：' in body
    assert 'PRIVATE' not in body
    assert 'PRIVATE' not in capsys.readouterr().out

def test_disabled_mail_and_goal_completed_tasks_do_not_mail(tmp_path, smtp):
    now = lambda: moment('2026-10-18 21:00:00').timestamp()
    assert run(Settings(state_dir=tmp_path / 'disabled'), background_poller=False, session=School(),
               environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
               clock=now, sleep=interrupted) == 130
    school = School()
    school.mine = attended()
    # Goal completion is informational: the task keeps running instead of stopping as done.
    for _ in range(2):
        assert mailed_run(school, tmp_path / 'completed') == 130
    assert smtp.send_message.call_count == 0
    saved = json.loads((tmp_path / 'completed' / 'task.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'scanning'
    assert 'last_report_at' not in saved and saved['health']['last_mail_event'] == 'none'

@pytest.mark.parametrize('mail_fails', [False, True])
def test_success_mail_updates_health_with_completion_time_without_sending_checkpoint(tmp_path, monkeypatch, mail_fails):
    import seu_reserve.app as app_module
    now = [1000.0]
    done = __import__('threading').Event()

    class TimedSMTP:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def login(self, username, password):
            pass
        def send_message(self, message):
            now[0] += 0.8
            if mail_fails:
                raise TimeoutError('SECRET SMTP timeout')

    orig_publish = app_module.MailWorker._publish

    def record_publish(self, result):
        orig_publish(self, result)
        if result.status in ('accepted', 'failed'):
            done.set()

    monkeypatch.setattr('smtplib.SMTP_SSL', TimedSMTP)
    monkeypatch.setattr(app_module.MailWorker, '_publish', record_publish)
    saved_mail_statuses = []
    orig_save = app_module.Task.save

    def record_saves(self):
        health = self.data.get('health')
        if isinstance(health, dict) and health.get('last_mail_event') == 'reservation_succeeded':
            saved_mail_statuses.append(health.get('mail_status'))
        return orig_save(self)

    monkeypatch.setattr(app_module.Task, 'save', record_saves)
    school = School()
    school.activities = [lecture()]

    # Run two scans after completion so flush_mail() consumes the MailResult at 1005.0 before exit.
    flushes = [0]

    def wait_after_flush(seconds):
        assert done.wait(2.0)
        now[0] = 1005.0
        flushes[0] += 1
        if flushes[0] >= 2:
            raise KeyboardInterrupt

    assert run(Settings(state_dir=tmp_path, mail_success=True), session=school,
               environ=MAIL, background_poller=False, sleep=wait_after_flush,
               clock=lambda: now[0], prompt=interrupted, recognize=lambda _: '1234') == 130
    health = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['health']
    expected = 'failed' if mail_fails else 'accepted'
    assert health['mail_status'] == expected
    assert health['last_mail_status'] == expected
    assert health['last_mail_event'] == 'reservation_succeeded'
    assert health['last_mail_error'] == ('timeout' if mail_fails else 'none')
    assert health['last_mail_at'] == pytest.approx(1000.8)
    assert 'sending' not in saved_mail_statuses

def test_mail_queue_sends_serially_without_blocking_its_owner():
    entered, release = threading.Event(), threading.Event()
    sent = []
    def send(event, details, at):
        entered.set()
        assert release.wait(2)
        sent.append((event, details, at, threading.current_thread().name))
    worker = MailWorker(send, lambda: None)
    worker.submit('authentication_required', 'frozen details', at=123.0)
    assert entered.wait(2)
    worker.submit('reservation_succeeded', 'second', track=False)
    assert not sent
    release.set()
    assert worker.close(2)
    assert [(event, details) for event, details, _, _ in sent] == [
        ('authentication_required', 'frozen details'), ('reservation_succeeded', 'second')]
    assert sent[0][2] == 123.0 and sent[1][2] is None
    assert {name for *_, name in sent} == {'mail-sender'}
    assert [r.status for r in worker.results()] == ['sending', 'accepted', 'sending', 'accepted']

def test_mail_error_is_reported_without_secret_or_automatic_retry():
    calls = []
    def send(event, details, at):
        calls.append(event)
        raise TimeoutError('SECRET SMTP response')
    worker = MailWorker(send, lambda: None)
    worker.submit('query_failure', '')
    assert worker.close(2)
    result = worker.results()[-1]
    assert result.status == 'failed' and result.reason == 'timeout'
    assert 'SECRET' not in repr(result)
    assert calls == ['query_failure']

def test_all_four_responses_are_retained_in_private_logs_and_checkpoint(tmp_path, capsys):
    school = School()
    school.activities = [lecture(HDMC='PRIVATE activity')]
    request = school.request
    received = {}

    def capture(method, url, **kwargs):
        response = request(method, url, **kwargs)
        endpoint = url.rsplit('/', 1)[-1]
        if endpoint in ('queryActivityList.do', 'queryMyActivityList.do', 'vcode.do', 'addReservation.do'):
            payload = response.json()
            payload['extraSchoolField'] = {'value': [False, None, 'PRIVATE response']}
            received[endpoint] = payload
            response._content = json.dumps(payload).encode()
        return response

    school.request = capture
    assert execute(school, tmp_path) == 130
    state = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    records = [json.loads(line) for line in
               (tmp_path / 'diagnostics.jsonl').read_text(encoding='utf-8').splitlines()]
    for endpoint, payload in received.items():
        assert state['school_responses'][endpoint]['body'] == payload
    # Only addReservation.do receipts are persisted to diagnostics.jsonl; read endpoints stay only
    # in task.json['school_responses'] to prevent unbounded diagnostic log bloat.
    diag_responses = [row for row in records if row['event'] == 'school_response']
    assert {row['endpoint'] for row in diag_responses} == {'addReservation.do'}
    assert diag_responses[-1]['response'] == received['addReservation.do']
    assert len(received) == 4
    assert 'PRIVATE' not in capsys.readouterr().out
    assert not (tmp_path / 'events.log').exists()

@pytest.mark.parametrize('excluded', [
    {'JZXL_DISPLAY': '通知公告'},
    {'JZXL_DISPLAY': SERIES_CATEGORIES[1]},
    {'JZXL_DISPLAY': '通知公告', 'JZMC': 42, 'YYKSSJ': 'invalid'},
])
def test_excluded_category_missing_fields_does_not_block_target(tmp_path, excluded):
    school = ActivitySchool()
    school.activities = [excluded, activity()]
    settings = Settings(state_dir=tmp_path, categories=(SERIES_CATEGORIES[0],))
    assert execute(school, tmp_path, settings=settings, clock=lambda: OPEN) == 130
    result = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['selection']['activities']
    assert {k: v for k, v in result[0].items() if k != 'wid'} == dict(
        title='', reason='category_not_allowed', reservation_start=None, reservation_end=None)
    assert result[1]['reason'] == 'candidate'
    assert school.submitted == ['native']

@pytest.mark.parametrize('category', [None, '', ' ', 42, [], SERIES_CATEGORIES[0]])
def test_missing_invalid_or_target_category_still_requires_valid_lecture(tmp_path, capsys, category):
    school = ActivitySchool()
    school.activities = [{'JZXL_DISPLAY': category, 'HDLX_DISPLAY': '通知公告'}]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert not school.submitted
    assert 'activity_schema_unknown' in capsys.readouterr().out

def test_unreadable_activity_row_is_skipped_when_other_rows_are_usable(tmp_path, capsys):
    school = ActivitySchool()
    school.activities = [{'JZXL_DISPLAY': '通知公告', 'HDLX_DISPLAY': '通知公告'}, activity()]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert school.submitted == ['native']
    assert 'activity_schema_unknown' not in capsys.readouterr().out

@pytest.mark.parametrize('changes, filters, now, reason', [
    ({'SFKSYY': 0}, {}, OPEN - 1, 'reservation_not_started'),
    ({}, {}, CLOSE + 1, 'reservation_ended'),
    ({'FBZT': '-1'}, {}, OPEN, 'not_reservable'),
    ({'YY_WID': 'existing'}, {}, OPEN, 'already_reserved'),
    ({'JZXL_DISPLAY': '通知公告'}, {}, OPEN, 'category_not_allowed'),
    ({}, {'titles': ('another title',)}, OPEN, 'title_not_selected'),
    ({}, {'online': False}, OPEN, 'online_disabled'),
    ({'JZMC': '【线下】测试讲座', 'JZDD': '无锡校区会议室'}, {'offline': False}, OPEN, 'offline_disabled'),
    ({'JZMC': '【线下】测试讲座', 'JZDD': '无锡校区会议室'}, {}, OPEN, 'campus_not_selected'),
    ({'JZSJ': 'invalid'}, {}, OPEN, 'invalid_activity_time'),
])
def test_selection_reasons_are_recorded_for_each_rejection_case(tmp_path, changes, filters, now, reason):
    school = ActivitySchool()
    school.activities = [activity(**changes)]
    settings = Settings(state_dir=tmp_path, **filters)
    assert execute(school, tmp_path, settings=settings, clock=lambda: now) == 130
    assert not school.submitted
    stored = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['selection']['activities']
    assert len(stored) == 1 and stored[0]['reason'] == reason
    assert stored[0]['reservation_start'] == '2029-12-31T19:00:00+08:00'
    assert stored[0]['wid'] == 'native'

def test_private_titles_stay_in_task_and_are_never_logged_to_stdout(tmp_path, capsys):
    school = School()
    school.activities = [lecture(HDMC='PRIVATE lecture')]
    school.submit_replies = [{'code': 1, 'msg': '验证码错误'}] * 8
    assert execute(school, tmp_path, clock=lambda: 1000) == 130
    path = tmp_path / 'task.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved['selection']['activities'][0]['reason'] == 'candidate'
    assert execute(school, tmp_path, clock=lambda: 1001) == 130
    normal_out = capsys.readouterr().out
    assert 'PRIVATE' not in normal_out
    assert not (tmp_path / 'events.log').exists()
    assert school.submitted == ['one'] * 2

def test_selection_and_mail_evidence_survive_restart_and_unknown_fields_are_dropped(tmp_path, capsys):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    assert execute(school, tmp_path, clock=lambda: 1000) == 130
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    saved['selection']['activities'][0]['extra'] = 'PRIVATE EXTRA'
    saved['health'].update(last_mail_at=900, mail_status='accepted', last_mail_status='accepted',
                           last_mail_event='query_failure', last_mail_duration_seconds=1.25)
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(saved), encoding='utf-8')
    school.mine = attended(5) + [lecture(f'planned-{i}', HDLX_DISPLAY=SERIES_CATEGORIES[3],
        KSSJ=f'2030-01-0{i + 1} 10:00:00', JSSJ=f'2030-01-0{i + 1} 11:00:00') for i in range(3)]
    assert execute(school, tmp_path, notify=None, clock=lambda: 1100) == 130
    output = capsys.readouterr().out
    reloaded = json.loads(path.read_text(encoding='utf-8'))
    assert reloaded['selection']['updated_at'] == 1100
    assert reloaded['selection']['activities'][0]['reason'] == 'time_conflict'
    assert 'extra' not in reloaded['selection']['activities'][0]
    assert reloaded['health']['last_mail_status'] == 'accepted'
    assert reloaded['health']['last_mail_duration_seconds'] == 1.25
    assert 'PRIVATE EXTRA' not in output

@pytest.mark.parametrize('field, value', [('query_failure_since', float('nan')),
    ('query_failure_since', True), ('query_failure_since', -1),
    ('alerts', []), ('alerts', {'query_failure': float('inf')}),
    ('alerts', {'PRIVATE': 1000}), ('alerts', {'query_failure': -1})])
def test_invalid_alert_metadata_does_not_overwrite_original_or_contact_school(tmp_path, field, value):
    school = School()
    assert execute(school, tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    saved[field] = value
    path.write_text(json.dumps(saved), encoding='utf-8')
    original = path.read_bytes()
    school.requests.clear()
    assert execute(school, tmp_path) == 1
    assert path.read_bytes() == original and not school.requests

def test_rotate_diagnostics_archives_an_oversized_log_without_losing_content(tmp_path):
    active = tmp_path / 'diagnostics.jsonl'
    prev = tmp_path / 'diagnostics.jsonl.prev'
    first = '{"event":"old"}\n' * 4
    active.write_text(first, encoding='utf-8')
    rotate_diagnostics(tmp_path, limit=10)
    assert prev.read_text(encoding='utf-8') == first
    assert not active.exists() and not list(tmp_path.glob('diagnostics-*.jsonl'))

    second = '{"event":"newer"}\n' * 4
    active.write_text(second, encoding='utf-8')
    rotate_diagnostics(tmp_path, limit=10)
    # A subsequent rotation overwrites the single .prev backup rather than accumulating archives.
    assert prev.read_text(encoding='utf-8') == second
    assert not active.exists() and not list(tmp_path.glob('diagnostics-*.jsonl'))

def snapshot(directory):
    return json.loads((directory / 'task.json').read_text(encoding='utf-8'))['health']

def test_successful_scan_is_observable_while_running_and_after_stop(tmp_path):
    def wait(seconds):
        current = snapshot(tmp_path)
        assert current['phase'] == 'waiting'
        assert current['last_query_at'] == 1000
        assert 1004 <= current['next_check_at'] <= 1006
        assert current['next_check_at'] == 1000 + seconds
        assert current['activity_count'] == current['candidate_count'] == 0
        assert task_running(tmp_path)
        raise KeyboardInterrupt
    assert execute(School(), tmp_path, clock=lambda: 1000, sleep=wait) == 130
    assert snapshot(tmp_path)['phase'] == 'stopped'
    assert not task_running(tmp_path)

def test_health_and_selection_snapshot_fields_are_persisted(tmp_path):
    school = School()
    school.activities = [lecture(SFKSYY=0)]
    assert execute(school, tmp_path, clock=lambda: 1000, notify=None) == 130
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'scanning' and not task_running(tmp_path)
    health = saved['health']
    assert health['phase'] == 'stopped'
    assert health['last_query_at'] == 1000 and health['updated_at'] == 1000
    assert health['last_error'] == 'none' and health['failure_count'] == 0
    assert health['last_error_active'] is False and health['mail_status'] == 'disabled'
    assert health['activity_count'] == 1 and health['candidate_count'] == 0
    assert health['last_mail_status'] == 'never' and health['last_mail_error'] == 'none'
    assert health['last_mail_event'] == 'none' and health['last_mail_duration_seconds'] is None
    assert saved['selection']['updated_at'] == 1000

def test_query_failure_mail_failure_and_recovery_are_visible_without_repeats(tmp_path, capsys):
    school = School()
    school.query_statuses = [503] * 300
    states, messages = [], []
    now = 1000.0
    def notify(event):
        messages.append(event)
        raise OSError('SECRET SMTP failure')
    def wait(seconds):
        nonlocal now
        states.append(snapshot(tmp_path))
        now += seconds
        if messages or len(states) > 300:
            raise KeyboardInterrupt
    assert execute(school, tmp_path, notify=notify, sleep=wait, clock=lambda: now) == 130
    assert messages == ['query_failure']
    # 503 is retried at the normal cadence; it does not enter a backoff phase.
    assert all(entry['phase'] != 'backoff' for entry in states)
    assert states[0]['last_error_active'] is True
    assert states[0]['last_query_at'] == 0
    assert snapshot(tmp_path)['mail_status'] == 'failed'
    assert 'SECRET' not in (tmp_path / 'task.json').read_text(encoding='utf-8')
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    saved['retry_at'] = 0
    (tmp_path / 'task.json').write_text(json.dumps(saved), encoding='utf-8')
    school.query_statuses = []
    def stop(seconds):
        raise KeyboardInterrupt
    capsys.readouterr()
    assert execute(school, tmp_path, notify=notify, sleep=stop, clock=lambda: now) == 130
    assert messages == ['query_failure']
    assert 'event=query_recovered' in capsys.readouterr().out
    recovered = snapshot(tmp_path)
    assert recovered['last_query_at'] == now and recovered['phase'] == 'stopped'
    assert recovered['last_error_active'] is False

@pytest.mark.parametrize('error, event', [(OSError, 'task_failed'), (RuntimeError, 'unexpected_failure')])
@pytest.mark.parametrize('mail_fails', [False, True])
def test_fatal_errors_notify_once_and_preserve_safe_failure_state(tmp_path, capsys, error, event, mail_fails):
    class FailedSchool(School):
        def request(self, *args, **kwargs):
            raise error('SECRET credential or response')
    messages = []
    def notify(message):
        messages.append(message)
        if mail_fails:
            raise OSError('SECRET SMTP')
    assert execute(FailedSchool(), tmp_path, notify=notify) == 1
    assert messages == [event]
    current = snapshot(tmp_path)
    assert current['phase'] == 'failed'
    assert current['mail_status'] == ('failed' if mail_fails else 'accepted')
    assert not task_running(tmp_path)
    assert 'SECRET' not in capsys.readouterr().out + (tmp_path / 'task.json').read_text(encoding='utf-8')

def test_invalid_task_notifies_without_overwriting_the_original(tmp_path):
    path = tmp_path / 'task.json'
    path.write_text('invalid SECRET', encoding='utf-8')
    messages = []
    school = School()
    assert execute(school, tmp_path, notify=messages.append) == 1
    assert messages == ['task_failed']
    assert path.read_text(encoding='utf-8') == 'invalid SECRET'
    assert not school.requests

def test_default_mailer_is_available_for_task_initialization_failure(tmp_path, monkeypatch):
    (tmp_path / 'task.json').write_text('invalid', encoding='utf-8')
    messages = []
    class SMTP:
        def __init__(self, host, port, **kwargs):
            assert kwargs['context'].check_hostname
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def login(self, username, password):
            pass
        def send_message(self, message):
            messages.append(message)
    monkeypatch.setattr('smtplib.SMTP_SSL', SMTP)
    assert run(Settings(state_dir=tmp_path), background_poller=False, session=School(), environ={
        'SEU_USERNAME': 'test-user', 'SMTP_USERNAME': 'sender@gmail.com', 'SMTP_PASSWORD': 'SECRET'}) == 1
    assert len(messages) == 1
    assert '程序已停止' in messages[0]['Subject']
    assert 'SECRET' not in messages[0].get_content()

def test_unconfirmed_submissions_are_recorded_but_not_mailed(tmp_path, capsys):
    school = School()
    school.activities = [lecture('one'), lecture('two',
        KSSJ='2030-01-02 10:00:00', JSSJ='2030-01-02 11:00:00')]
    school.submit_replies = [{}, {}]
    events = []
    assert execute(school, tmp_path, notify=events.append) == 130
    assert events == []
    assert school.submitted == ['one']
    school.mine = [{**lecture('one'), 'HD_WID': 'one', }]
    assert execute(school, tmp_path, notify=events.append) == 130
    assert events == []
    assert school.submitted == ['one', 'two']
    log = capsys.readouterr().out
    assert log.count('event=reservation_unconfirmed') == 0
    assert 'event=reservation_succeeded' not in log
    assert snapshot(tmp_path)['phase'] == 'stopped'

@pytest.mark.parametrize('changes', [
    {'last_mail_status': 'SECRET'},
    {'last_mail_event': 'SECRET'},
    {'last_mail_at': float('inf')},
    {'last_mail_duration_seconds': -1},
])
def test_invalid_health_is_isolated_without_leaking_or_overwriting_task(tmp_path, capsys, changes):
    assert execute(School(), tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    saved['health'].update(changes)
    path.write_text(json.dumps(saved), encoding='utf-8')
    original = path.read_text(encoding='utf-8')
    capsys.readouterr()
    assert execute(School(), tmp_path) == 1
    assert 'SECRET' not in capsys.readouterr().out
    assert path.read_text(encoding='utf-8') == original

def test_lock_probe_does_not_create_files_or_hide_permission_errors(tmp_path, monkeypatch):
    missing = tmp_path / 'unused'
    assert not task_running(missing)
    assert not missing.exists()
    def denied(*args):
        raise PermissionError('SECRET denied')
    monkeypatch.setattr('seu_reserve.state.open_nofollow', denied)
    with pytest.raises(PermissionError):
        task_running(tmp_path)

def test_failed_atomic_health_write_keeps_the_previous_task(tmp_path, monkeypatch):
    task = Task(tmp_path, 'test-user')
    original = task.path.read_text(encoding='utf-8')
    def failed_replace(*args):
        raise OSError('simulated disk error')
    monkeypatch.setattr(os, 'replace', failed_replace)
    try:
        task.data['health'] = {'phase': 'waiting'}
        with pytest.raises(OSError):
            task.save()
        assert task.path.read_text(encoding='utf-8') == original
        assert not list(tmp_path.glob('.task-*'))
    finally:
        task.close()

@pytest.mark.skipif(sys.platform == 'win32', reason='Unix signal delivery test')
@pytest.mark.parametrize('graceful', [True, False])
def test_process_exit_releases_lock_and_cannot_report_old_snapshot_as_running(tmp_path, graceful):
    state_dir = tmp_path / 'state'
    tests_directory = Path(__file__).resolve().parent
    code = '\n'.join([
        'import signal, sys',
        'from pathlib import Path',
        f'sys.path.insert(0, {str(tests_directory)!r})',
        'from fakes import School',
        'import requests',
        'School.close = lambda self: None',
        'requests.Session = School',
        'from seu_reserve.app import Settings, run',
        'def stop(*_): raise KeyboardInterrupt',
        'signal.signal(signal.SIGTERM, stop)',
        f'raise SystemExit(run(Settings(state_dir=Path({str(state_dir)!r})), '
        "environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'}, "
        "recognize=lambda _: '1234', background_poller=False))",
    ])
    process = subprocess.Popen([sys.executable, '-c', code], cwd=tmp_path, env={},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if (state_dir / 'task.json').exists():
                saved = json.loads((state_dir / 'task.json').read_text(encoding='utf-8'))
                if saved.get('health', {}).get('phase') == 'waiting':
                    break
            if process.poll() is not None:
                out, err = process.communicate(timeout=5)
                pytest.fail(f'offline worker exited before waiting: {out}{err}')
            time.sleep(0.02)
        else:
            pytest.fail('offline worker did not reach waiting')
        process.send_signal(signal.SIGTERM if graceful else signal.SIGKILL)
        output, errors = process.communicate(timeout=8)
        assert process.returncode == (130 if graceful else -signal.SIGKILL), output + errors
        assert snapshot(state_dir)['phase'] == ('stopped' if graceful else 'waiting')
        assert not task_running(state_dir)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)

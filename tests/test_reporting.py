import json
import smtplib
import socket
import ssl
from unittest.mock import MagicMock

import pytest
import requests

from seu_reserve.app import Settings, run
from seu_reserve.cli import main, show_status
from seu_reserve.mail import mail_history
from seu_reserve.model import moment
from test_app import School, execute, interrupted, lecture
from test_goals import attended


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
    saved = json.loads(path.read_text())
    saved['retry_at'] = 0
    path.write_text(json.dumps(saved))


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


def test_booking_and_goal_completion_are_recorded_but_not_mailed(tmp_path, smtp):
    school = School()
    school.mine = attended(7)
    school.activities = [lecture(SFDK='1')]
    # Reaching the reference target no longer stops the task; it keeps scanning.
    assert mailed_run(school, tmp_path, sleep=interrupted, clock=lambda: 1000) == 130
    assert smtp.send_message.call_count == 0
    log = (tmp_path / 'events.log').read_text()
    assert 'event=reservation_succeeded' in log and 'event=goal_completed' in log
    assert json.loads((tmp_path / 'task.json').read_text())['status'] == 'scanning'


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
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert 'last_report_at' not in saved and saved['health']['last_mail_event'] == 'none'


def test_query_failure_mails_once_after_five_minutes_and_recovery_does_not(tmp_path, smtp):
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
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert saved['query_failure_since'] == 1000 and 'query_failure' in saved['alerts']
    clear_retry(tmp_path)
    school.query_statuses = []
    def stop(seconds):
        raise KeyboardInterrupt
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop) == 130
    assert smtp.send_message.call_count == 1
    assert 'event=query_recovered' in (tmp_path / 'events.log').read_text()
    recovered = json.loads((tmp_path / 'task.json').read_text())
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
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert 'query_failure_since' in saved and 'query_failure' in saved['alerts']
    clear_retry(tmp_path)
    school.query_statuses = []
    assert mailed_run(school, tmp_path, clock=lambda: state['now'], sleep=stop_after_one) == 130
    assert smtp.send_message.call_count == 1
    cleared = json.loads((tmp_path / 'task.json').read_text())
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
    assert not json.loads((tmp_path / 'task.json').read_text())['alerts']
    events = []
    assert execute(school, tmp_path, notify=events.append) == 130
    assert events == ['authentication_required']


def test_mail_history_survives_disabled_restart_and_old_unknown_duration(tmp_path, capsys):
    assert execute(School(), tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = json.loads(path.read_text())
    saved['health'].update(last_mail_at=900, mail_status='failed', last_mail_status='failed',
                           last_mail_error='tls_failed', last_mail_event='query_failure',
                           last_mail_duration_seconds=1.25)
    path.write_text(json.dumps(saved))
    assert execute(School(), tmp_path, notify=None) == 130
    capsys.readouterr()
    show_status(tmp_path)
    output = capsys.readouterr().out
    assert 'mail_status=disabled' in output and 'last_mail_status=failed' in output
    assert 'last_mail_error=tls_failed' in output and 'last_mail_event=query_failure' in output
    assert 'last_mail_duration_seconds=1.25' in output
    saved = json.loads(path.read_text())
    for key in ('last_mail_error', 'last_mail_event', 'last_mail_duration_seconds', 'last_mail_status'):
        saved['health'].pop(key)
    saved['health']['mail_status'] = 'failed'
    path.write_text(json.dumps(saved))
    assert execute(School(), tmp_path, notify=None) == 130
    health = json.loads(path.read_text())['health']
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
def test_test_mail_and_runtime_share_safe_failure_classification(tmp_path, smtp, monkeypatch, capsys, error, reason):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('os.environ', {})
    (tmp_path / '.env').write_text('SMTP_USERNAME=sender@gmail.com\nSMTP_PASSWORD=PRIVATE\n')
    from seu_reserve.accounts import AccountInput, Accounts
    Accounts(tmp_path / 'state').create(AccountInput(username='10001', name='测试', password='synthetic', recipient='dest@example.com'))
    smtp.send_message.side_effect = error
    assert main(['--account', '10001', '--test-mail']) == 1
    assert not list((tmp_path / 'state').glob('accounts/*/task.json'))
    class FailedRuntime(School):
        def request(self, method, url, **kwargs):
            raise error
    school = FailedRuntime()
    assert mailed_run(school, tmp_path / 'runtime') == 1
    output = capsys.readouterr().out
    assert output.count('event=notification_failed reason=' + reason) == 2
    assert 'PRIVATE' not in output and 'private@example.org' not in output
    saved = json.loads((tmp_path / 'runtime' / 'task.json').read_text())['health']
    assert saved['last_mail_error'] == reason


def test_alert_mail_uses_current_confirmed_progress_without_details(tmp_path, smtp):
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
    assert 'PRIVATE' not in (tmp_path / 'events.log').read_text()




def test_disabled_mail_read_only_and_goal_completed_tasks_do_not_mail(tmp_path, smtp):
    now = lambda: moment('2026-10-18 21:00:00').timestamp()
    assert run(Settings(state_dir=tmp_path / 'disabled'), background_poller=False, session=School(),
               environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'test-password'},
               clock=now, sleep=interrupted) == 130
    assert mailed_run(School(), tmp_path / 'check', check_only=True,
                      notify=lambda _: pytest.fail('mail in check')) == 0
    assert not (tmp_path / 'check').exists()
    school = School()
    school.mine = attended()
    # Goal completion is informational: the task keeps running instead of stopping as done.
    for _ in range(2):
        assert mailed_run(school, tmp_path / 'completed') == 130
    assert smtp.send_message.call_count == 0
    saved = json.loads((tmp_path / 'completed' / 'task.json').read_text())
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
    health = json.loads((tmp_path / 'task.json').read_text())['health']
    expected = 'failed' if mail_fails else 'accepted'
    assert health['mail_status'] == expected
    assert health['last_mail_status'] == expected
    assert health['last_mail_event'] == 'reservation_succeeded'
    assert health['last_mail_error'] == ('timeout' if mail_fails else 'none')
    assert health['last_mail_at'] == pytest.approx(1000.8)
    assert 'sending' not in saved_mail_statuses




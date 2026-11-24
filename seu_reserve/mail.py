"""Optional SMTP notifications and aggregate progress, without credentials or lecture details."""

import math
import queue
import re
import smtplib
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Any

from .model import SHANGHAI


MESSAGES = {
    'test_notification': ('测试邮件', '能收到这封邮件，说明邮件配置可用。'),
    'reservation_succeeded': ('预约成功', '学校已确认一场预约成功，记录已保存；不需要你操作。'),
    'authentication_required': ('需要完成登录', '自动预约已暂停，等你在管理台完成短信或验证码认证。'),
    'authentication_rejected': ('账号被学校拒绝', '学校拒绝登录（账号、密码或账号状态），程序已停止自动尝试。'),
    'query_failure': ('查询连续失败', '已连续约 5 分钟无法正常查询学校列表，程序仍在自动重试。'),
    'reservation_step_failure': ('预约步骤连续失败', '已连续约 5 分钟无法完成验证码或提交，程序仍在自动重试。'),
    'task_failed': ('程序已停止', '程序因错误停止，不再自动预约。'),
    'unexpected_failure': ('程序异常退出', '程序遇到未预期错误并停止。'),
}


MAIL_FAILURES = {
    socket.gaierror: 'dns_failed',
    ssl.SSLError: 'tls_failed',
    TimeoutError: 'timeout',
    smtplib.SMTPAuthenticationError: 'authentication_failed',
    smtplib.SMTPSenderRefused: 'sender_refused',
    smtplib.SMTPRecipientsRefused: 'recipient_refused',
    smtplib.SMTPDataError: 'message_rejected',
    smtplib.SMTPConnectError: 'connection_failed',
    smtplib.SMTPServerDisconnected: 'connection_failed',
    smtplib.SMTPException: 'smtp_failed',
    ConnectionError: 'connection_failed',
    OSError: 'network_failed',
}
MAIL_ERROR_REASONS = {'none', 'unknown', *MAIL_FAILURES.values()}


@dataclass(frozen=True)
class MailResult:
    event: str
    status: str
    track: bool
    duration: float | None = None
    reason: str = 'none'
    at: float | None = None


class MailWorker:
    """One sender; results are applied by the task owner, never by this thread."""

    def __init__(self, send: Callable[[str, str, float | None], None],
                 on_update: Callable[[], None],
                 *, clock: Callable[[], float] = time.time):
        self._send = send
        self._on_update = on_update
        self._clock = clock
        self._jobs: queue.Queue[tuple[str, str, bool, bool, float | None] | None] = queue.Queue()
        self._results: queue.Queue[MailResult] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name='mail-sender', daemon=True)
        self._thread.start()

    def submit(self, event: str, details: str, *, track: bool = True,
               track_sending: bool = True, at: float | None = None) -> None:
        """Queue one immutable job; ``at`` is the enqueue time frozen by the task owner."""
        self._jobs.put((event, details, track, track_sending, at))

    def results(self) -> list[MailResult]:
        results = []
        while True:
            try:
                results.append(self._results.get_nowait())
            except queue.Empty:
                return results

    def _publish(self, result: MailResult) -> None:
        self._results.put(result)
        self._on_update()

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            event, details, track, track_sending, at = job
            self._publish(MailResult(event, 'sending', track and track_sending, at=self._clock()))
            started = time.monotonic()
            reason = 'none'
            try:
                self._send(event, details, at)
            except Exception as exc:
                reason = mail_failure_reason(exc)
            finished_at = self._clock()
            self._publish(MailResult(event, 'accepted' if reason == 'none' else 'failed',
                                     track, round(max(0.0, time.monotonic() - started), 3),
                                     reason, at=finished_at))

    def close(self, timeout: float = 5) -> bool:
        self._jobs.put(None)
        self._thread.join(timeout)
        return not self._thread.is_alive()


def mail_history(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    timestamp = snapshot.get('last_mail_at', 0)
    status = snapshot.get('last_mail_status', snapshot.get('mail_status', 'never'))
    if 'last_mail_status' not in snapshot and status in ('disabled', 'ready'):
        status = 'never'
    error = snapshot.get('last_mail_error', 'unknown' if status == 'failed' else 'none')
    event = snapshot.get('last_mail_event', 'unknown' if timestamp else 'none')
    duration = snapshot.get('last_mail_duration_seconds')
    if (type(timestamp) not in (int, float) or not 0 <= timestamp <= 253402214400
            or status not in ('never', 'sending', 'accepted', 'failed')
            or not isinstance(error, str) or error not in MAIL_ERROR_REASONS
            or not isinstance(event, str) or event not in (*MESSAGES, 'none', 'unknown')
            or duration is not None and (type(duration) not in (int, float)
                or duration < 0 or type(duration) is float and not math.isfinite(duration))):
        raise ValueError('invalid_mail_history')
    return dict(last_mail_at=timestamp, last_mail_status=status, last_mail_error=error,
                last_mail_event=event, last_mail_duration_seconds=duration)


def mail_failure_reason(exc: Exception) -> str:
    # Exception messages and SMTP responses can contain credentials or addresses.
    return next((reason for kind, reason in MAIL_FAILURES.items() if isinstance(exc, kind)), 'unknown')


class Mailer:
    @staticmethod
    def configured(environ: Mapping[str, str]) -> bool:
        return (any(environ.get(key) for key in
                    ('SMTP_HOST', 'SMTP_USERNAME', 'SMTP_PASSWORD', 'MAIL_FROM', 'MAIL_TO'))
                or environ.get('SMTP_PORT', '') not in ('', '465'))

    def __init__(self, environ: Mapping[str, str]):
        self.username = environ.get('SMTP_USERNAME', '')
        self.password = environ.get('SMTP_PASSWORD', '')
        self.host = environ.get('SMTP_HOST') or {
            'qq.com': 'smtp.qq.com', '163.com': 'smtp.163.com',
            '126.com': 'smtp.126.com', 'gmail.com': 'smtp.gmail.com',
        }.get(self.username.rpartition('@')[2].lower(), '')
        self.port = int(environ.get('SMTP_PORT') or '465')
        self.sender = environ.get('MAIL_FROM') or self.username
        self.recipient = environ.get('MAIL_TO') or self.sender
        if (not self.host or not 1 <= self.port <= 65535
                or any(not re.fullmatch(r'[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+', address)
                       for address in (self.sender, self.recipient))
                or any(c in self.host + self.sender + self.recipient for c in '\r\n')
                or bool(self.username) != bool(self.password)):
            raise ValueError('mail_configuration_invalid')

    def __call__(self, event: str, details: str = '', *, at: float | None = None) -> None:
        message = EmailMessage()
        message['From'] = self.sender
        message['To'] = self.recipient
        title, explanation = MESSAGES.get(event, ('运行通知', '请查看管理台运行状态。'))
        message['Subject'] = '【东南大学讲座预约·' + title + '】'
        created = (datetime.fromtimestamp(at, SHANGHAI) if at is not None
                   else datetime.now(SHANGHAI))
        lines = [explanation]
        if details.strip():
            lines.append(details.strip())
        lines.append('时间：' + created.strftime('%Y年%m月%d日 %H:%M（北京时间）'))
        message.set_content('\n'.join(lines) + '\n')
        with smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=ssl.create_default_context()) as smtp:
            if self.username:
                smtp.login(self.username, self.password)
            smtp.send_message(message)

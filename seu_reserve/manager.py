"""One supervisor, one spawned process and one private mailbox per school account."""

import contextlib
import errno
import multiprocessing
import os
import queue
import re
import secrets
import signal
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .accounts import MAIL_KEYS, AccountInput, Accounts, account_environ, account_settings, public_account
from .app import run
from .client import BUSINESS_RESPONSE_ENDPOINTS
from .mail import Mailer, mail_failure_reason
from .runtime import rotate_log
from .state import (Task, current_error_active, hold_checkpoint, lock_file, open_nofollow,
                    read_json, task_running)

RUNNER_LOG_MAX_BYTES = 1 * 1024 * 1024
FATAL_ERRORS = {'authentication_rejected', 'credentials_missing', 'configuration_or_state_invalid',
                'state_invalid', 'account_already_running', 'mail_configuration_invalid', 'ocr_unavailable',
                'unexpected_origin', 'violation_restricted'}


def worker_main(account: dict[str, Any], root: str, shared: dict[str, str],
                commands: Any, updates: Any, stopped: Any) -> None:
    """Only primitive configuration crosses spawn; sessions and OCR are created here."""
    directory = Path(root) / 'accounts' / account['id']
    directory.mkdir(parents=True, exist_ok=True)

    def interrupted(*args: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)

    def prompt(label: str) -> str:
        challenge = secrets.token_hex(16)
        updates.put(dict(type='challenge', id=challenge, kind='sms' if '六位' in label else 'manual',
                         label=label[:600]))
        while not stopped.is_set():
            try:
                reply = commands.get(timeout=0.2)
            except queue.Empty:
                continue
            if reply.get('id') == challenge:
                updates.put(dict(type='challenge_clear', id=challenge))
                return str(reply['answer'])
        raise KeyboardInterrupt

    result, reason = 1, 'unexpected_failure'
    try:
        rotate_log(directory / 'runner.log', RUNNER_LOG_MAX_BYTES)
        fd = open_nofollow(directory / 'runner.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        with os.fdopen(fd, 'a') as output, contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            environ = account_environ(account, shared)
            try:
                checkpoint = Task(directory, account['username'])
                checkpoint.close()
            except ValueError as exc:
                if str(exc) == 'state_in_use':
                    raise
                raise ValueError('configuration_or_state_invalid') from None
            except OSError:
                raise ValueError('configuration_or_state_invalid') from None
            if stopped.is_set():
                raise KeyboardInterrupt
            from .app import load_recognizer
            try:
                recognize = load_recognizer()
            except Exception:
                raise ValueError('ocr_unavailable') from None
            result = run(account_settings(account, directory), environ=environ,
                         prompt=prompt, stop=stopped.is_set, recognize=recognize)
            if result == 1:
                try:
                    state = read_json(directory / 'task.json')
                    reason = state.get('health', {}).get('last_error', 'configuration_or_state_invalid')
                except (OSError, ValueError, AttributeError):
                    reason = 'configuration_or_state_invalid'
    except (KeyboardInterrupt, EOFError):
        result, reason = 130, 'stopped'
    except ValueError as exc:
        explicit = str(exc)
        result, reason = 1, explicit if explicit in FATAL_ERRORS or explicit == 'state_in_use' else 'configuration_or_state_invalid'
    except Exception:
        result, reason = 1, 'unexpected_failure'
    updates.put(dict(type='finished', result=result, reason=reason))


@dataclass
class Worker:
    process: Any
    commands: Any
    updates: Any
    stopped: Any
    started: float
    challenge: dict[str, Any] | None = None
    result: int | None = None
    reason: str = 'unexpected_failure'
    stopping: bool = False


class Manager:
    def __init__(self, accounts: Accounts, shared: Mapping[str, str], *,
                 target: Callable[..., None] = worker_main, clock: Callable[[], float] = time.monotonic):
        self.accounts = accounts
        self.shared = {key: shared[key] for key in (*MAIL_KEYS, 'SEU_VPN_IP') if key in shared}
        self.target = target
        self.clock = clock
        self.context = multiprocessing.get_context('spawn')
        self.lock = threading.RLock()
        self.workers: dict[str, Worker] = {}
        self.operations: dict[str, Any] = {}
        self.retries: dict[str, int] = {}
        self.retry_at: dict[str, float] = {}
        self.closed = threading.Event()
        self.thread: threading.Thread | None = None
        self.fd: int | None = None

    def open(self) -> None:
        self.fd = open_nofollow(self.accounts.root / 'manager.lock', os.O_CREAT | os.O_RDWR)
        try:
            try:
                lock_file(self.fd)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    raise ValueError('manager_already_running') from None
                raise
            for account in self.accounts.list():
                if account['desired'] and not account['deleting']:
                    self._start_or_retry(account['id'], manual=False)
            self.thread = threading.Thread(target=self._monitor, name='account-supervisor', daemon=True)
            self.thread.start()
        except BaseException:
            self.close()
            raise

    def _launch(self, account: dict[str, Any]) -> None:
        if account['deleting']:
            raise ValueError('account_deleting')
        environ = account_environ(account, self.shared)
        commands, updates, stopped = self.context.Queue(), self.context.Queue(), self.context.Event()
        process = self.context.Process(target=self.target,
            args=(account, str(self.accounts.root),
                  {key: environ[key] for key in (*MAIL_KEYS, 'SEU_VPN_IP') if key in environ},
                  commands, updates, stopped),
            name='reservation-' + account['id'][:8])
        try:
            process.start()
        except BaseException:
            commands.close()
            updates.close()
            raise
        self.workers[account['id']] = Worker(process, commands, updates, stopped, self.clock())

    @contextmanager
    def operation(self, identifier: str):
        with self.lock:
            gate = self.operations.setdefault(identifier, threading.RLock())
        with gate:
            yield

    def start(self, identifier: str, *, manual: bool = True) -> None:
        with self.operation(identifier), self.lock:
            if self.closed.is_set():
                raise ValueError('service_stopping')
            if identifier in self.workers:
                raise ValueError('account_already_running')
            account = self.accounts.get(identifier)
            if not manual and not account['desired']:
                return
            # Another process may own the same checkpoint and lock; never start a second writer.
            if task_running(self.accounts.state_dir(identifier)):
                raise ValueError('state_in_use')
            self.accounts.runtime(identifier, desired=True)
            try:
                self._launch(account)
            except BaseException:
                self.accounts.runtime(identifier, desired=account['desired'], error=account['error'])
                raise
            self.retry_at.pop(identifier, None)
            if manual:
                self.retries[identifier] = 0

    @staticmethod
    def _drain(worker: Worker) -> None:
        while True:
            try:
                message = worker.updates.get_nowait()
            except (queue.Empty, EOFError, OSError):
                return
            if message['type'] == 'challenge':
                worker.challenge = {key: message[key] for key in ('id', 'kind', 'label')}
            elif message['type'] == 'challenge_clear':
                if worker.challenge and worker.challenge['id'] == message['id']:
                    worker.challenge = None
            elif message['type'] == 'finished':
                worker.result, worker.reason = message['result'], message['reason']

    @staticmethod
    def _dispose(worker: Worker) -> None:
        worker.process.join(timeout=0)
        worker.commands.close()
        worker.updates.close()
        worker.process.close()

    def stop(self, identifier: str, *, preserve: bool = False, timeout: float = 60) -> None:
        with self.operation(identifier):
            with self.lock:
                worker = self.workers.get(identifier)
                if worker is None:
                    # Another process may own the checkpoint; a 200 here would falsely promise a
                    # stop, so refuse instead of pretending success. Holding the checkpoint lock
                    # across the check and the intent write closes the window where another
                    # process could take it between those two steps.
                    self.accounts.get(identifier)
                    with hold_checkpoint(self.accounts.state_dir(identifier)):
                        self.retry_at.pop(identifier, None)
                        if not preserve:
                            self.accounts.runtime(identifier, desired=False)
                    return
                if not preserve:
                    self.accounts.get(identifier)
                    self.accounts.runtime(identifier, desired=False)
                self.retry_at.pop(identifier, None)
                if worker.stopping:
                    raise ValueError('account_stopping')
                worker.stopping = True
                worker.stopped.set()
            worker.process.join(timeout=timeout)
            if worker.process.is_alive():
                worker.process.terminate()
                worker.process.join(timeout=3)
            if worker.process.is_alive():
                worker.process.kill()
                worker.process.join(timeout=3)
            with self.lock:
                if worker.process.is_alive():
                    worker.stopping = False
                    raise ValueError('stop_timeout')
                self._drain(worker)
                self._dispose(worker)
                self.workers.pop(identifier, None)
                if worker.result == 0:
                    self.accounts.runtime(identifier, desired=False)

    def update(self, identifier: str, data: AccountInput) -> dict[str, Any]:
        with self.operation(identifier):
            with self.lock:
                current = self.accounts.get(identifier)
                if data.username != current['username']:
                    raise ValueError('account_identity_immutable')
                if current['deleting']:
                    raise ValueError('account_deleting')
                if data.revision != current['revision']:
                    raise ValueError('configuration_conflict')
                # Refuse before any write only when another process owns the checkpoint. Our own
                # live worker holds the same lock, and stopping it below is the normal
                # safe-restart path, so it must never be mistaken for an external run.
                worker = self.workers.get(identifier)
                own_running = worker is not None and worker.process.is_alive()
                if not own_running and task_running(self.accounts.state_dir(identifier)):
                    raise ValueError('state_in_use')
                candidate = {**current, **data.model_dump(), 'password': data.password or current['password']}
                candidate['mail_enabled'] = bool(data.recipient)
                if current['desired']:
                    account_environ(candidate, self.shared)
                active = current['desired']
            self.stop(identifier, preserve=True)
            # Hold the checkpoint lock across the configuration write: a check followed by a
            # separate write would let an external process take the lock in between, leaving a
            # running worker with stale configuration.
            try:
                with hold_checkpoint(self.accounts.state_dir(identifier)):
                    with self.lock:
                        account = self.accounts.update(identifier, data)
            except ValueError as exc:
                if str(exc) == 'state_in_use':
                    # Another process took the checkpoint after the worker stopped: nothing was written,
                    # so drop the start intent instead of leaving desired=True without a worker
                    # and without a retry (the page would otherwise stay "running" forever).
                    self._note_start_failure(identifier, exc)
                raise
            if active:
                try:
                    self.start(identifier)
                except (ValueError, OSError) as exc:
                    self._note_start_failure(identifier, exc)
                    if str(exc) == 'state_in_use':
                        # The configuration is saved; only the restart is skipped because another
                        # process now owns the checkpoint.
                        return self.accounts.get(identifier)
                    raise
            return account

    def delete(self, identifier: str) -> None:
        with self.operation(identifier):
            self.stop(identifier)
            with self.lock:
                self.accounts.delete(identifier)
                # The account is gone; do not keep its per-account bookkeeping forever.
                self.operations.pop(identifier, None)
                self.retries.pop(identifier, None)
                self.retry_at.pop(identifier, None)

    def answer(self, identifier: str, challenge: str, answer: str) -> None:
        with self.lock:
            worker = self.workers.get(identifier)
            if worker is None or worker.stopping:
                raise ValueError('challenge_expired')
            self._drain(worker)
            if not worker.challenge or worker.challenge['id'] != challenge:
                raise ValueError('challenge_expired')
            kind = worker.challenge['kind']
            if (kind == 'sms' and answer != 'send' and not re.fullmatch('[0-9]{6}', answer)
                    or kind != 'sms' and answer != ''):
                raise ValueError('invalid_answer')
            worker.commands.put(dict(id=challenge, answer=answer))
            worker.challenge = None

    def _note_start_failure(self, identifier: str, exc: BaseException) -> None:
        """Keep the recovery intent unless the failure is explicitly not recoverable."""
        reason = str(exc)
        if reason in ('service_stopping', 'account_already_running', 'account_not_found', 'account_deleting'):
            return
        if reason == 'state_in_use':
            # The checkpoint belongs to another process. Drop the web start intent without burning
            # the restart budget or sending a false "keeps exiting" alert.
            self.retry_at.pop(identifier, None)
            self.accounts.runtime(identifier, desired=False, error='state_in_use')
            return
        if reason in FATAL_ERRORS:
            self.retry_at.pop(identifier, None)
            self.accounts.runtime(identifier, desired=False, error=reason)
            if reason == 'authentication_rejected':
                self._alert_async(identifier)
            return
        count = self.retries.get(identifier, 0)
        if count >= 3:
            self.retry_at.pop(identifier, None)
            self.accounts.runtime(identifier, desired=False, error='restart_exhausted')
            self._alert_async(identifier)
            return
        self.retries[identifier] = count + 1
        self.retry_at[identifier] = self.clock() + 5
        self.accounts.runtime(identifier, desired=True, error='restarting')

    def _start_or_retry(self, identifier: str, *, manual: bool) -> None:
        try:
            self.start(identifier, manual=manual)
        except (ValueError, OSError) as exc:
            self._note_start_failure(identifier, exc)

    def _alert_async(self, identifier: str) -> None:
        try:
            account = self.accounts.get(identifier)
        except ValueError:
            return
        if account['mail_enabled']:
            threading.Thread(target=self._alert, args=(account,), daemon=True).start()

    def tick(self) -> None:
        due = []
        with self.lock:
            for identifier, worker in list(self.workers.items()):
                if worker.stopping:
                    continue
                self._drain(worker)
                if worker.process.is_alive():
                    if self.clock() - worker.started >= 600:
                        self.retries[identifier] = 0
                    continue
                worker.process.join(timeout=0)
                self._drain(worker)
                account = self.accounts.get(identifier)
                self._dispose(worker)
                self.workers.pop(identifier)
                if not account['desired']:
                    continue
                if worker.result == 0:
                    self.accounts.runtime(identifier, desired=False)
                elif worker.reason == 'state_in_use':
                    # Another process took the checkpoint between the pre-launch check and startup.
                    # Do not count it as an abnormal exit or alert on it.
                    self.retry_at.pop(identifier, None)
                    self.accounts.runtime(identifier, desired=False, error='state_in_use')
                elif worker.reason in FATAL_ERRORS:
                    self.accounts.runtime(identifier, desired=False, error=worker.reason)
                    if worker.reason == 'authentication_rejected':
                        self._alert_async(identifier)
                elif self.retries.get(identifier, 0) >= 3:
                    self.accounts.runtime(identifier, desired=False, error='restart_exhausted')
                    self._alert_async(identifier)
                else:
                    self.retries[identifier] = self.retries.get(identifier, 0) + 1
                    self.retry_at[identifier] = self.clock() + 5
                    self.accounts.runtime(identifier, desired=True, error='restarting')
            if not self.closed.is_set():
                for identifier, when in list(self.retry_at.items()):
                    if self.clock() < when:
                        continue
                    self.retry_at.pop(identifier)
                    due.append(identifier)
        for identifier in due:
            self._start_or_retry(identifier, manual=False)

    def _alert(self, account: dict[str, Any]) -> None:
        """Send the fatal-error mail without holding the account operation gate.

        SMTP can block for the socket timeout (and a DNS failure longer), so the gate is held
        only to claim the cross-restart alert and to publish the result. Holding it for the
        send would make stop/save/delete (and shutdown) wait on an unreachable mail server.
        """
        identifier = account['id']
        mailer: Mailer | None = None
        started = 0.0
        try:
            with self.operation(identifier):
                if self.closed.is_set():
                    return
                try:
                    current = self.accounts.get(identifier)
                except ValueError:
                    # Deleted before the alert started: never recreate its directory or send.
                    return
                event = ('authentication_rejected'
                         if current.get('error') == 'authentication_rejected' else 'task_failed')
                with self.lock:
                    shared = dict(self.shared)
                mailer = Mailer(account_environ(current, shared))
                task = Task(self.accounts.state_dir(identifier), current['username'])
                try:
                    alerts = task.data.setdefault('alerts', {})
                    if event in alerts:
                        return
                    alerts[event] = time.time()
                    health = task.data.setdefault('health', {})
                    health.update(mail_status='sending', last_mail_status='sending', last_mail_at=time.time(),
                                  last_mail_error='none', last_mail_event=event, last_mail_duration_seconds=None)
                    task.save()
                finally:
                    task.close()
                started = self.clock()
            if mailer is None:  # unreachable: the gate above either returned or set mailer
                return
            details = ('需要你操作：核对账号、密码和账号状态后重新启动；已成功的预约不受影响。'
                       if event == 'authentication_rejected'
                       else '需要你操作：查看管理台运行记录后重新启动；已成功的预约仍有效。')
            details += '\n账号：' + (current.get('name') or current['username'][-4:])
            try:
                mailer(event, details)
                outcome, error = 'accepted', 'none'
            except Exception as exc:
                outcome, error = 'failed', mail_failure_reason(exc)
            with self.operation(identifier):
                try:
                    current = self.accounts.get(identifier)
                except ValueError:
                    # Deleted while the alert was being sent: never recreate its state directory.
                    return
                task = Task(self.accounts.state_dir(identifier), current['username'])
                try:
                    health = task.data.setdefault('health', {})
                    health.update(mail_status=outcome, last_mail_status=outcome, last_mail_error=error,
                                  last_mail_at=time.time(),
                                  last_mail_duration_seconds=max(0, self.clock() - started))
                    task.save()
                finally:
                    task.close()
        except Exception:
            # The persisted restart_exhausted state remains visible when SMTP is unavailable.
            pass

    def _monitor(self) -> None:
        while not self.closed.wait(0.2):
            try:
                self.tick()
            except BaseException:
                # A supervisor failure must not look healthy to the web page.
                self.closed.set()

    def snapshot(self, account: dict[str, Any]) -> dict[str, Any]:
        identifier = account['id']
        result = public_account(account)
        result.update(activities=None, my_activities=None, run_log=[], school_responses={})
        with self.lock:
            worker = self.workers.get(identifier)
            if worker is not None:
                self._drain(worker)
            try:
                external = worker is None and task_running(self.accounts.state_dir(identifier))
            except (OSError, ValueError):
                # A missing or unsafe (symlink/junction) account directory must hide this one
                # account's external-run flag, never fail the whole account list.
                external = False
            result.update(running=bool(worker and worker.process.is_alive()) or external,
                          external_running=external,
                          stopping=bool(worker and worker.stopping),
                          challenge=worker.challenge if worker and not worker.stopping else None,
                          restart_count=self.retries.get(identifier, 0))
        try:
            state = self.accounts.checkpoint(identifier)
            health = state.get('health', {})
            error_active = False
            if isinstance(health, dict):
                # Older checkpoints do not have the explicit flag; normalize it once here so both
                # the page and the stale marker use the same current-error semantics.
                error_active = current_error_active(health)
                health = {**health, 'last_error_active': error_active}
            result['status'] = state.get('status', 'not_started')
            keys = ('phase', 'updated_at', 'last_query_at', 'next_check_at', 'last_error', 'last_error_at',
                    'last_error_active', 'failure_count',
                    'activity_count', 'candidate_count', 'mail_status', 'last_mail_at', 'last_mail_status',
                    'last_mail_error', 'last_mail_event', 'last_mail_duration_seconds', 'progress')
            result['health'] = {key: health[key] for key in keys if isinstance(health, dict) and key in health}

            def snapshot_rows(name: str, fields: tuple[str, ...], limit: int) -> dict[str, Any] | None:
                value = state.get(name)
                if (not isinstance(value, dict) or type(value.get('at')) not in (int, float)
                        or not 0 <= value['at'] <= 253402214400
                        or not isinstance(value.get('rows'), list)):
                    return None
                rows = []
                for row in value['rows'][:limit]:
                    if not isinstance(row, dict):
                        continue
                    rows.append({key: row[key] for key in fields if key in row})
                return dict(at=value['at'], rows=rows)

            result['activities'] = snapshot_rows(
                'activities_snapshot',
                ('wid', 'title', 'category', 'start', 'end', 'location', 'online',
                 'reservation_start', 'reservation_end', 'availability', 'taken', 'capacity',
                 'remaining', 'reserved'), 500)
            result['my_activities'] = snapshot_rows(
                'my_activities_snapshot',
                ('wid', 'title', 'category', 'start', 'end', 'location', 'online',
                 'status', 'counted'), 500)
            run_log = state.get('run_log', [])
            if isinstance(run_log, list):
                fields = ('at', 'kind', 'message', 'endpoint', 'http_status', 'outcome',
                          'request_not_sent')
                result['run_log'] = [{key: entry[key] for key in fields if key in entry}
                                     for entry in run_log[-50:] if isinstance(entry, dict)]
            responses = state.get('school_responses', {})
            for endpoint, reply in responses.items() if isinstance(responses, dict) else []:
                if (endpoint in BUSINESS_RESPONSE_ENDPOINTS and isinstance(reply, dict)
                        and type(reply.get('at')) in (int, float)
                        and type(reply.get('http_status')) is int and 'body' in reply):
                    result['school_responses'][endpoint] = {
                        key: reply[key] for key in ('at', 'http_status', 'body', 'body_complete')
                        if key in reply}
        except (OSError, ValueError, AttributeError, TypeError):
            result.update(status='invalid', health={}, activities=None, my_activities=None,
                          run_log=[], school_responses={})
        healthy = not self.closed.is_set() and self.thread is not None and self.thread.is_alive()
        result['supervisor_healthy'] = healthy
        return result

    def test_mail(self, identifier: str) -> None:
        account = self.accounts.get(identifier)
        if not account['mail_enabled']:
            raise ValueError('mail_disabled')
        with self.lock:
            shared = dict(self.shared)
        mailer = Mailer(account_environ(account, shared))
        try:
            mailer('test_notification')
        except Exception as exc:
            raise ValueError('mail_' + mail_failure_reason(exc)) from None

    def update_shared(self, shared: Mapping[str, str]) -> list[str]:
        """Apply updated global SMTP/gateway settings and restart active accounts cleanly."""
        normalized = {key: shared[key] for key in (*MAIL_KEYS, 'SEU_VPN_IP') if key in shared}
        with self.lock:
            self.shared = normalized
            if self.closed.is_set():
                return []
            targets = [
                account['id'] for account in self.accounts.list()
                if not account['deleting'] and (account['desired'] or account['id'] in self.workers)
            ]
        restarted: list[str] = []
        for identifier in targets:
            try:
                with self.operation(identifier):
                    with self.lock:
                        if self.closed.is_set():
                            break
                        current = self.accounts.get(identifier)
                        active = current['desired'] or identifier in self.workers
                    if not active:
                        continue
                    self.stop(identifier, preserve=True)
                    try:
                        self.start(identifier, manual=False)
                        restarted.append(identifier)
                    except (ValueError, OSError) as exc:
                        self._note_start_failure(identifier, exc)
            except (ValueError, OSError):
                continue
        return restarted

    def close(self) -> None:
        self.closed.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
        # Wake all accounts first, so ten SMS waits do not turn into ten serial shutdown delays.
        with self.lock:
            identifiers = list(self.workers)
            for worker in self.workers.values():
                worker.stopped.set()
        deadline = time.monotonic() + 60
        try:
            for identifier in identifiers:
                try:
                    self.stop(identifier, preserve=True, timeout=max(0, deadline - time.monotonic()))
                except (OSError, ValueError, sqlite3.Error):
                    # Storage failure must not prevent reaping the other account processes.
                    continue
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None

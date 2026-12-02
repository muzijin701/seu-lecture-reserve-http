"""Versioned wakeups, one CAPTCHA worker, and private append-only logs."""

import os
import stat
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from typing import TextIO

from .client import AuthenticationExpired, AuthenticationRejected, BusinessRejected
from .state import open_nofollow

EVENT_ATTEMPTS = 3


class WorkSignal:
    """Acknowledge before consuming results; publication during consumption stays visible."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._version = 0
        self._seen = 0
        self._sources: set[str] = set()

    def set(self, source: str = 'work') -> None:
        with self._condition:
            self._version += 1
            self._sources.add(source)
            self._condition.notify_all()

    def clear(self) -> None:
        with self._condition:
            self._seen = self._version
            self._sources.clear()

    def is_set(self) -> bool:
        with self._condition:
            return self._version != self._seen

    def wait(self, timeout: float | None = None) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: self._version != self._seen, timeout)

    @property
    def sources(self) -> frozenset[str]:
        with self._condition:
            return frozenset(self._sources)


@dataclass(frozen=True)
class PreparedCaptcha:
    code: str
    at: float
    seconds: float
    ocr_seconds: float
    connect_seconds: float | None
    source: str = 'fresh'


class CaptchaWorker:
    """Owner-only dispatch/consume, one job including its unconsumed result, no retries."""

    def __init__(self, on_update: Callable[[], None]):
        self._jobs: SimpleQueue[tuple[Future[PreparedCaptcha], Callable[[], PreparedCaptcha]] | None] = SimpleQueue()
        self._current: Future[PreparedCaptcha] | None = None
        self._closed = False
        self.number = 0
        self.generation = 0
        def run() -> None:
            while (job := self._jobs.get()) is not None:
                future, prepare = job
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(prepare())
                except BaseException as exc:
                    future.set_exception(exc)
                finally:
                    on_update()
        self._thread = threading.Thread(target=run, name='captcha-worker', daemon=True)
        self._thread.start()

    def submit(self, prepare: Callable[[], PreparedCaptcha], *, generation: int) -> None:
        if self._closed:
            raise RuntimeError('captcha_worker_closed')
        if self._current is not None:
            raise RuntimeError('captcha_job_pending')
        self.number += 1
        self.generation = generation
        self._current = Future()
        self._jobs.put((self._current, prepare))

    @property
    def ready(self) -> bool:
        return self._current is not None and self._current.done()

    def result(self) -> PreparedCaptcha:
        if not self.ready:
            raise RuntimeError('captcha_result_unavailable')
        current, self._current = self._current, None
        assert current is not None
        return current.result()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._current is not None:
            self._current.cancel()
        self._jobs.put(None)
        # HTTP owns a deadline; never close/reuse the lent session while it is still in flight.
        self._thread.join()


class CaptchaSupply:
    """Own one unused code, rotating it on a timer or after a finished submission."""

    def __init__(self, fetch: Callable[[threading.Event], PreparedCaptcha | None], *,
                 clock: Callable[[], float], refresh_interval: float,
                 on_update: Callable[[], None] | None, on_exit: Callable[[], None],
                 mode: Callable[[], str] | None = None,
                 keepalive: Callable[[threading.Event], None] | None = None,
                 keepalive_interval: float | Callable[[], float] = 30.0):
        self._condition = threading.Condition()
        self._code: PreparedCaptcha | None = None
        self._in_use = False
        self._stopped = threading.Event()
        self._clock, self._refresh_interval = clock, refresh_interval
        self.error: Exception | None = None
        self.failed_since: float | None = None
        self.exhausted = False
        self._attempts = 0
        self._auth_parked = False
        self._force_refresh = False
        self._pending_force = False
        self._in_flight_action: str | None = None

        def run() -> None:
            last_keepalive: float | None = None
            next_keepalive_delay: float | None = None
            try:
                while True:
                    action = 'fetch'
                    with self._condition:
                        while not self._stopped.is_set():
                            if self._in_use or self._auth_parked:
                                self._condition.wait()
                                continue
                            current_mode = mode() if mode is not None else 'active'
                            if self._force_refresh and current_mode == 'active':
                                self._force_refresh = False
                                self._code = None
                                self._attempts = 0
                                self.exhausted = False
                                self.failed_since = None
                                action = 'fetch'
                                self._in_flight_action = 'fetch'
                                break
                            if current_mode == 'idle':
                                self._code = None
                                self.failed_since = None
                                next_keepalive_delay = None
                                self._condition.wait(0.2)
                                continue
                            if current_mode == 'keepalive':
                                self._code = None
                                self.failed_since = None
                                if keepalive is None:
                                    self._condition.wait(0.2)
                                    continue
                                if next_keepalive_delay is None:
                                    delay = keepalive_interval() if callable(keepalive_interval) else keepalive_interval
                                    next_keepalive_delay = max(0.0, float(delay))
                                now = clock()
                                if last_keepalive is None or now - last_keepalive >= next_keepalive_delay:
                                    last_keepalive = now
                                    next_keepalive_delay = None
                                    action = 'keepalive'
                                    self._in_flight_action = 'keepalive'
                                    break
                                wait = min(last_keepalive + next_keepalive_delay - now, 0.2)
                                self._condition.wait(max(0.0, wait))
                                continue
                            if current_mode == 'pre_fast_quiet':
                                self.failed_since = None
                                self._condition.wait(0.2)
                                continue
                            if self.exhausted:
                                self._condition.wait(0.2 if mode is not None else None)
                                continue
                            if self._code is not None:
                                remaining = self._code.at + self._refresh_interval - clock()
                                if 0 < remaining <= self._refresh_interval:
                                    self._condition.wait(min(remaining, 0.2) if mode is not None else remaining)
                                    continue
                                self._code = None
                            action = 'fetch'
                            self._in_flight_action = 'fetch'
                            break
                        else:
                            return
                    if action == 'keepalive':
                        assert keepalive is not None
                        try:
                            keepalive(self._stopped)
                        except (AuthenticationExpired, AuthenticationRejected):
                            with self._condition:
                                self._in_flight_action = None
                                self._pending_force = False
                                self._force_refresh = False
                                self._auth_parked = True
                                self.exhausted = True
                            continue
                        except Exception:
                            with self._condition:
                                self._in_flight_action = None
                                if self._pending_force:
                                    self._pending_force = False
                                    self._force_refresh = True
                            continue
                        with self._condition:
                            self._in_flight_action = None
                            if self._pending_force:
                                self._pending_force = False
                                self._force_refresh = True
                        continue
                    try:
                        code = fetch(self._stopped)
                    except (AuthenticationExpired, AuthenticationRejected):
                        with self._condition:
                            self._in_flight_action = None
                            self._pending_force = False
                            self._force_refresh = False
                            self._auth_parked = True
                            self.exhausted = True
                        continue
                    except BusinessRejected:
                        with self._condition:
                            self._in_flight_action = None
                            self._pending_force = False
                            if self.failed_since is None:
                                self.failed_since = clock()
                            self.exhausted = True
                        continue
                    except BaseException:
                        with self._condition:
                            self._in_flight_action = None
                            self._pending_force = False
                        raise
                    with self._condition:
                        self._in_flight_action = None
                        self._pending_force = False
                        if self._stopped.is_set():
                            return
                        self._code = code
                        if code is not None:
                            self.failed_since = None
                            self._attempts = 0
                            self.exhausted = False
                            last_keepalive = code.at
                            next_keepalive_delay = None
                        else:
                            if self.failed_since is None:
                                self.failed_since = clock()
                            self._attempts += 1
                            self.exhausted = self._attempts >= EVENT_ATTEMPTS
                    if code is not None and on_update is not None:
                        on_update()
            except Exception as exc:
                self.error = exc
                if on_update is not None:
                    on_update()
            finally:
                on_exit()

        self._thread = threading.Thread(target=run, name='captcha-worker', daemon=True)
        self._thread.start()

    def peek(self) -> PreparedCaptcha | None:
        with self._condition:
            return self._code

    def request_refresh(self, *, force: bool = False) -> None:
        with self._condition:
            if self._auth_parked:
                return
            if force:
                if not self._in_use:
                    self._code = None
                self._attempts = 0
                self.exhausted = False
                self.failed_since = None
                if self._in_flight_action == 'keepalive':
                    self._pending_force = True
                elif self._in_flight_action == 'fetch':
                    return
                else:
                    self._force_refresh = True
                    self._condition.notify()
                return
            if self.exhausted and self._in_flight_action != 'fetch':
                self._attempts = 0
                self.exhausted = False
                self.failed_since = None
                self._condition.notify()

    def reschedule(self) -> None:
        with self._condition:
            self._condition.notify()

    def take(self, code: PreparedCaptcha) -> bool:
        with self._condition:
            if self._code is not code:
                return False
            self._code = None
            self._in_use = True
            return True

    def used(self) -> None:
        with self._condition:
            self._in_use = False
            self._condition.notify()

    def release(self, code: PreparedCaptcha) -> None:
        """Return an unsent code so the next round can reuse it without refetching."""
        with self._condition:
            if self._in_use:
                self._in_use = False
                if not self._stopped.is_set() and not self._auth_parked and self._code is None:
                    self._code = code
                self._condition.notify()

    def stop(self) -> None:
        with self._condition:
            self._stopped.set()
            self._condition.notify()

    def join(self) -> None:
        self._thread.join()


def rotate_log(path: Path, limit: int) -> None:
    """Replace a single ``.prev`` backup at startup when an append-only log exceeds ``limit``."""
    try:
        info = path.lstat()
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode) or info.st_size <= limit:
        return
    prev = path.with_name(path.name + '.prev')
    try:
        if stat.S_ISLNK(prev.lstat().st_mode):
            return
    except OSError:
        pass
    try:
        os.replace(path, prev)
    except OSError:
        pass


class LocalLogs:
    """Keep safely opened descriptors; flush each line and serialize writes and shutdown."""

    def __init__(self, directory: Path):
        self._directory = directory
        self._files: dict[str, TextIO] = {}
        self._lock = threading.Lock()
        self._closed = False

    def append(self, name: str, line: str) -> None:
        if name != 'diagnostics.jsonl':
            raise ValueError('invalid_log_name')
        with self._lock:
            if self._closed:
                return
            stream = self._files.get(name)
            try:
                if stream is None:
                    fd = open_nofollow(self._directory / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
                    try:
                        stream = os.fdopen(fd, 'a', encoding='utf-8')
                    except BaseException:
                        os.close(fd)
                        raise
                    self._files[name] = stream
                stream.write(line + '\n')
                stream.flush()
            except OSError:
                failed = self._files.pop(name, None)
                if failed is not None:
                    try:
                        failed.close()
                    except OSError:
                        pass
                raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            error: OSError | None = None
            for stream in self._files.values():
                try:
                    stream.close()
                except OSError as exc:
                    error = exc
            self._files.clear()
            if error is not None:
                raise error

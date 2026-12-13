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
from .state import is_unsafe_link, open_nofollow, replace_with_retry

EVENT_ATTEMPTS = 3
LOG_MAX_BYTES = 1 * 1024 * 1024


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


def _rotate_file(path: Path) -> bool:
    """Atomically replace ``path`` into ``<name>.prev``, rejecting symlinks and reparse points."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if is_unsafe_link(info) or not stat.S_ISREG(info.st_mode):
        return False
    prev = path.with_name(path.name + '.prev')
    try:
        prev_info = prev.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    else:
        if is_unsafe_link(prev_info) or not stat.S_ISREG(prev_info.st_mode):
            return False
    try:
        replace_with_retry(str(path), prev)
        return True
    except OSError:
        return False


def rotate_log(path: Path, limit: int = LOG_MAX_BYTES) -> bool:
    """Replace a single ``.prev`` backup when an append-only log reaches ``limit`` bytes."""
    if limit <= 0:
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    if is_unsafe_link(info) or not stat.S_ISREG(info.st_mode) or info.st_size < limit:
        return False
    return _rotate_file(path)


class RotatingLogStream:
    """Thread-safe text stream that rotates to a single ``.prev`` backup at runtime."""

    def __init__(self, path: Path, *, max_bytes: int = LOG_MAX_BYTES):
        self._path = path
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._closed = False
        self._at_line_start = True
        self._stream: TextIO | None = None
        rotate_log(self._path, self._max_bytes)
        self._stream = self._open_stream()

    def _open_stream(self) -> TextIO:
        fd = open_nofollow(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        try:
            return os.fdopen(fd, 'a', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise

    def write(self, text: str) -> int:
        if not text:
            return 0
        incoming = len(text.encode('utf-8', errors='replace'))
        with self._lock:
            if self._closed:
                return 0
            stream = self._stream
            if stream is not None and self._max_bytes > 0:
                current_size = os.fstat(stream.fileno()).st_size
                should_rotate = current_size > 0 and (
                    (self._at_line_start and (current_size >= self._max_bytes
                                              or current_size + incoming > self._max_bytes))
                    or (text != '\n' and current_size >= max(self._max_bytes * 2, 64 * 1024))
                )
                if should_rotate:
                    stream.flush()
                    stream.close()
                    self._stream = None
                    stream = None
                    _rotate_file(self._path)
            if stream is None:
                stream = self._open_stream()
                self._stream = stream
            written = stream.write(text)
            stream.flush()
            self._at_line_start = text.endswith('\n')
            return written

    def flush(self) -> None:
        with self._lock:
            if self._stream is not None and not self._closed:
                self._stream.flush()

    def isatty(self) -> bool:
        return False

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            stream, self._stream = self._stream, None
            if stream is not None:
                stream.close()

    def __enter__(self) -> 'RotatingLogStream':
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class LocalLogs:
    """Keep safely opened descriptors; rotate at runtime, flush each line, and serialize writes."""

    def __init__(self, directory: Path, *, max_bytes: int = LOG_MAX_BYTES):
        self._directory = directory
        self._max_bytes = max_bytes
        self._files: dict[str, TextIO] = {}
        self._lock = threading.Lock()
        self._closed = False

    def _open_stream(self, path: Path) -> TextIO:
        fd = open_nofollow(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        try:
            return os.fdopen(fd, 'a', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise

    def append(self, name: str, line: str) -> None:
        if name != 'diagnostics.jsonl':
            raise ValueError('invalid_log_name')
        payload = line + '\n'
        incoming = len(payload.encode('utf-8'))
        path = self._directory / name
        with self._lock:
            if self._closed:
                return
            stream = self._files.get(name)
            try:
                if stream is not None and self._max_bytes > 0:
                    current_size = os.fstat(stream.fileno()).st_size
                    if current_size > 0 and (current_size >= self._max_bytes
                                             or current_size + incoming > self._max_bytes):
                        stream.flush()
                        stream.close()
                        self._files.pop(name, None)
                        stream = None
                        _rotate_file(path)
                if stream is None:
                    if self._max_bytes > 0:
                        try:
                            info = path.lstat()
                        except OSError:
                            info = None
                        if (info is not None and not is_unsafe_link(info)
                                and stat.S_ISREG(info.st_mode) and info.st_size > 0
                                and (info.st_size >= self._max_bytes
                                     or info.st_size + incoming > self._max_bytes)):
                            _rotate_file(path)
                    stream = self._open_stream(path)
                    self._files[name] = stream
                stream.write(payload)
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

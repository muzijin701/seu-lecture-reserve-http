"""Background read-only activity-list and history polling.

The poller only issues its read-only query on its own authenticated session. It never
submits, updates task state or sends alerts: the scan loop still owns every decision and
every write. Snapshot freshness is judged by the caller.

Only a successful query publishes a snapshot. A failure keeps the previous snapshot, is not
reported to any other thread and only reaches the local diagnostics/run log through
``on_error``. Only the activity-list reader sets ``auth_expired``; an event reader ends the current
task on authentication failure or business rejection and waits for another event.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .client import AuthenticationExpired, AuthenticationRejected, BusinessRejected, RemoteError
from .runtime import EVENT_ATTEMPTS

# Slice of an indefinite wait, so an interrupted wait still notices a stop/refresh promptly.
WAIT_SLICE = 0.2


@dataclass(frozen=True)
class Snapshot:
    """One successful read of the school's list.

    ``at`` is when the response completed, ``started`` when the query began and ``seconds``
    how long it took; callers derive snapshot age from ``at`` and data age from ``started``.
    There is deliberately no error state: a failure keeps the previous snapshot published.
    """

    rows: list[dict[str, Any]]
    at: float
    started: float = 0.0
    seconds: float = 0.0


def error_reason(exc: BaseException) -> str:
    """Fixed, log-safe error code for diagnostics; never the exception message text.

    The client only lets fixed reason codes cross its boundary, so a plain ``[a-z_]+`` code is
    reported as-is; anything else (a localized message, a wrapped failure) is reduced to the
    exception class name so no server or response text can leak into the local log.
    """
    reason = str(exc)
    if isinstance(exc, RemoteError) and re.fullmatch('[a-z_]+', reason):
        return reason
    return type(exc).__name__


class ActivityPoller:
    """Keep one read-only snapshot fresh on its own thread.

    Time-driven (``interval`` is a number or a callable returning one): after a completed
    attempt wait ``interval`` and query again; a success and an ordinary failure follow the
    same cadence. ``reschedule()`` re-reads a callable interval without querying, and
    ``request_refresh()`` starts the next query before the interval elapses.

    Event-driven (``interval`` is ``None``): query immediately after ``start()``; an ordinary
    failure is retried right away up to ``EVENT_ATTEMPTS`` attempts, then ``exhausted`` is set
    and the thread waits for the next ``request_refresh()``. A success waits for the next
    refresh as well.

    A time-driven reader reports authentication expiry and stops. An event-driven reader
    parks on authentication failure or business rejection without an authentication flag.
    No error is published as a snapshot and no other thread is woken.
    """

    def __init__(self, query: Callable[[], list[dict[str, Any]]], *,
                 interval: float | Callable[[], float | None] | None,
                 clock: Callable[[], float] = time.monotonic,
                 on_exit: Callable[[], None] | None = None,
                 on_error: Callable[[BaseException], None] | None = None,
                 keepalive: Callable[[], None] | None = None,
                 keepalive_interval: float | Callable[[], float | None] | None = None,
                 name: str = 'activity-poller'):
        self._query = query
        self._interval = interval
        self._event_driven = interval is None
        self._clock = clock
        self._on_exit = on_exit
        self._on_error = on_error
        self._keepalive = keepalive
        self._keepalive_interval = keepalive_interval
        self._name = name
        self._lock = threading.Lock()
        self._snapshot: Snapshot | None = None
        # Completed query attempts, successful and failed. Gating refresh coalescing on
        # attempts (not publications) lets an in-flight query satisfy a refresh request.
        self._polls = 0
        # Published (successful) snapshots only; exposed as the snapshot version so a caller
        # can tell a new success from a repeated read of the same one.
        self._versions = 0
        self._in_flight_since: float | None = None
        self._auth_expired = False
        # Completion count that satisfies a pending refresh request (0 = none pending).
        self._refresh_target = 0
        self._exhausted = False
        self._auth_parked = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._exit_called = False
        self._thread: threading.Thread | None = None

    # -- published state -----------------------------------------------------------------

    def snapshot(self) -> Snapshot | None:
        """The latest successful snapshot, or None before the first success."""
        with self._lock:
            return self._snapshot

    def snapshot_with_version(self) -> tuple[Snapshot | None, int]:
        """The snapshot and the number of published snapshots, read under one lock.

        Reading them separately races with the poller thread: a caller could take an older
        snapshot and then a newer version, mark the newer version consumed and never notice
        the update it has not seen.
        """
        with self._lock:
            return self._snapshot, self._versions

    def snapshot_for_scan(self) -> tuple[Snapshot | None, int]:
        """The same pair as :meth:`snapshot_with_version`.

        Failures never replace the published snapshot, so the scan path no longer needs a
        separate "last good snapshot" cache.
        """
        return self.snapshot_with_version()

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def in_flight_since(self) -> float | None:
        with self._lock:
            return self._in_flight_since

    @property
    def polls(self) -> int:
        """Completed query attempts, successful and failed."""
        with self._lock:
            return self._polls

    @property
    def exhausted(self) -> bool:
        """An event-driven task ended unsuccessfully; another refresh event is needed."""
        with self._lock:
            return self._exhausted

    @property
    def auth_expired(self) -> bool:
        """The thread stopped because the school rejected the session; re-login and restart."""
        with self._lock:
            return self._auth_expired

    # -- owner controls ------------------------------------------------------------------

    def request_refresh(self) -> int:
        """Ask for one more query task; return the version that satisfies it (0 = not running).

        An in-flight query satisfies the request, so the target is ``max(pending target,
        completed attempts + 1)`` computed under the same lock as the counter. Returning it
        lets the caller record the target atomically: a poll that completes around the request
        is then observed as satisfying it instead of forcing a duplicate query.
        """
        if not self.running:
            return 0
        with self._lock:
            if self._auth_parked:
                return 0
            target = max(self._refresh_target, self._polls + 1)
            self._refresh_target = target
            self._exhausted = False
            self._wake.set()
            return target

    def reschedule(self) -> None:
        """Re-evaluate a changed callable interval without requesting an extra query."""
        self._wake.set()

    # -- worker --------------------------------------------------------------------------

    def poll_once(self) -> bool:
        """Run one query; publish on success only and report a failure through ``on_error``."""
        started = self._clock()
        with self._lock:
            self._in_flight_since = started
        try:
            rows = self._query()
        except (AuthenticationExpired, AuthenticationRejected) as exc:
            self._finish_failure(exc, auth=not self._event_driven)
            if self._event_driven:
                with self._lock:
                    self._exhausted = True
                    self._auth_parked = True
            return False
        except BusinessRejected as exc:
            self._finish_failure(exc, auth=False)
            if self._event_driven:
                with self._lock:
                    self._exhausted = True
            return False
        except Exception as exc:
            self._finish_failure(exc, auth=False)
            return False
        finished = self._clock()
        with self._lock:
            self._polls += 1
            self._versions += 1
            self._snapshot = Snapshot(rows=rows, at=finished, started=started,
                                      seconds=max(0.0, finished - started))
            self._in_flight_since = None
        return True

    def _finish_failure(self, exc: BaseException, *, auth: bool) -> None:
        with self._lock:
            self._polls += 1
            self._in_flight_since = None
            if auth:
                self._auth_expired = True
        self._notify_error(exc)

    def _notify_error(self, exc: BaseException) -> None:
        if self._on_error is None:
            return
        try:
            self._on_error(exc)
        except Exception:
            pass

    def start(self) -> None:
        if self.running:
            return
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._exit_called = False
        with self._lock:
            self._refresh_target = 0
            self._exhausted = False
            self._auth_parked = False
            self._auth_expired = False
            self._in_flight_since = None
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()

    def stop(self, *, join: bool = True) -> None:
        """Signal the thread to stop; with ``join=False`` do not wait for an in-flight request.

        The worker owns the exit callback, so the session is closed only after its request has
        returned. The scan loop therefore never waits on network I/O when a read-only thread
        is being recycled. With ``join=False`` an in-flight attempt leaves
        ``in_flight_since`` set so the owner can drain the thread before reusing its session.
        """
        thread = self._thread
        self._stop.set()
        self._wake.set()
        if join and thread is not None:
            thread.join(timeout=1.0)
        self._thread = None
        if thread is None:
            self._call_exit()

    def _run(self) -> None:
        try:
            if self._event_driven:
                self._run_event_driven()
            else:
                self._run_time_driven()
        finally:
            self._call_exit()

    def _run_time_driven(self) -> None:
        while not self._stop.is_set():
            started = self._clock()
            self.poll_once()
            self._consume_satisfied_refresh()
            if self._stop.is_set() or self.auth_expired:
                return
            self._wait_before_next_poll(self._next_interval(), since=started)

    def _keepalive_once(self) -> None:
        if self._keepalive is None:
            return
        started = self._clock()
        with self._lock:
            self._in_flight_since = started
        try:
            self._keepalive()
        except (AuthenticationExpired, AuthenticationRejected) as exc:
            with self._lock:
                self._in_flight_since = None
                self._exhausted = True
                self._auth_parked = True
            self._notify_error(exc)
        except Exception as exc:
            with self._lock:
                self._in_flight_since = None
            self._notify_error(exc)
        else:
            with self._lock:
                self._in_flight_since = None

    def _run_event_driven(self) -> None:
        last_activity = self._clock()
        while not self._stop.is_set():
            with self._lock:
                parked = self._auth_parked
            if not parked:
                attempts = 0
                while not self._stop.is_set():
                    last_activity = self._clock()
                    succeeded = self.poll_once()
                    self._consume_satisfied_refresh()
                    if self._stop.is_set() or self.auth_expired:
                        return
                    if succeeded or self.exhausted:
                        break
                    attempts += 1
                    if attempts >= EVENT_ATTEMPTS:
                        with self._lock:
                            self._exhausted = True
                        break
            while not self._stop.is_set():
                action = self._wait_for_refresh(since=last_activity)
                if action == 'stop':
                    return
                if action == 'refresh':
                    break
                if action == 'keepalive':
                    if self._next_keepalive_interval() is None:
                        continue
                    last_activity = self._clock()
                    self._keepalive_once()

    def _next_keepalive_interval(self) -> float | None:
        interval = self._keepalive_interval
        if callable(interval):
            interval = interval()
        if interval is None:
            return None
        return max(0.0, float(interval))

    def _next_interval(self) -> float | None:
        interval = self._interval
        if callable(interval):
            interval = interval()
        if interval is None:
            return None
        return max(0.0, float(interval))

    def _refresh_pending(self) -> bool:
        with self._lock:
            return self._refresh_target > self._polls

    def _consume_satisfied_refresh(self) -> None:
        """Drop a refresh request already satisfied by a completed attempt.

        A request made while a query was in flight is satisfied when that query finishes,
        successful or not; leaving the target pending would replay the event as a new round.
        """
        with self._lock:
            if 0 < self._refresh_target <= self._polls:
                self._refresh_target = 0

    def _wait_before_next_poll(self, interval: float | None, *, since: float | None = None) -> None:
        """Wait for the next scheduled poll, an early refresh or a stop.

        ``since`` is the start of the query that produced this schedule, so interval timing is
        measured from request start rather than request completion. ``reschedule()`` re-reads the
        interval from the same schedule start. A callable that returns None means "no schedule
        right now": park until a refresh or a reschedule that provides a numeric interval again.
        """
        wait_started = self._clock() if since is None else since
        while not self._stop.is_set():
            if self._refresh_pending():
                return
            if interval is None:
                self._wake.wait(WAIT_SLICE)
                self._wake.clear()
                interval = self._next_interval()
                wait_started = self._clock()
                continue
            remaining = wait_started + interval - self._clock()
            if remaining <= 0:
                return
            if not self._wake.wait(remaining):
                continue
            self._wake.clear()
            if self._stop.is_set():
                return
            if self._refresh_pending():
                return
            updated = self._next_interval()
            if updated is None:
                interval = None
                wait_started = self._clock()
                continue
            interval = updated

    def _wait_for_refresh(self, *, since: float = 0.0) -> str:
        """Event-driven wait: wake on a refresh event, a periodic HEAD keepalive, or stop."""
        while not self._stop.is_set():
            with self._lock:
                parked = self._auth_parked
            if parked:
                self._wake.wait(WAIT_SLICE)
                self._wake.clear()
                continue
            if self._refresh_pending():
                return 'refresh'
            interval = self._next_keepalive_interval() if self._keepalive is not None else None
            if interval is None:
                wait = WAIT_SLICE
            else:
                remaining = since + interval - self._clock()
                if remaining <= 0:
                    return 'keepalive'
                wait = min(remaining, WAIT_SLICE)
            self._wake.wait(wait)
            self._wake.clear()
        return 'stop'

    def _call_exit(self) -> None:
        if self._exit_called:
            return
        self._exit_called = True
        if self._on_exit is not None:
            self._on_exit()

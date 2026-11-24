"""Application entry point: one task, with replaceable external dependencies."""

import functools
import json
import os
import random
import re
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from getpass import getpass
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Lock
from typing import Any, Literal

import requests

from .client import AuthenticationExpired, AuthenticationRejected, BusinessRejected, Client, RemoteError
from .model import (COFFEE_CATEGORY, GOAL_CATEGORIES, Lecture, Progress,
                    REQUIRED_CATEGORIES, SHANGHAI, activity_id, category_name,
                    confirmed_reservation, conflicting_records, headcount, interval, moment,
                    progress, reserved, test_notice)
from .mail import MailWorker, Mailer, mail_failure_reason, mail_history
from .poller import ActivityPoller, Snapshot
from .runtime import EVENT_ATTEMPTS, CaptchaSupply, CaptchaWorker, LocalLogs, PreparedCaptcha, WorkSignal
from .state import FINGERPRINT_FILE, Task, open_nofollow

DEFAULT_CATEGORIES = GOAL_CATEGORIES + (COFFEE_CATEGORY,)
QUERY_FAILURE_SECONDS = 5 * 60
STEP_FAILURE_SECONDS = 5 * 60
MAJOR_MAIL_EVENTS = {'authentication_required', 'authentication_rejected', 'query_failure', 'task_failed',
                     'unexpected_failure', 'reservation_step_failure'}
SCAN_INTERVAL = 5
FAST_INTERVAL = 0.10
SELECTION_REASONS = {'candidate', 'reservation_not_started', 'reservation_ended', 'capacity_full',
    'not_reservable', 'already_reserved', 'category_not_allowed',
    'title_not_selected', 'online_disabled', 'offline_disabled', 'campus_not_selected',
    'time_conflict', 'invalid_activity_time', 'notice_test_only'}
# The console keeps the last 50 local run-log entries; most recent last.
RUN_LOG_LIMIT = 50
# Read-only snapshot views are capped so task.json stays small even when the school returns a
# long history; the console reads at most this many rows.
SNAPSHOT_ROW_LIMIT = 500


class QueryInFlight(Exception):
    """A required reader snapshot is not ready; wait without recording a query failure."""


REQUEST_TIMEOUT = 10.0
SUBMIT_TIMEOUT = REQUEST_TIMEOUT
OPENING_QUERY_TIMEOUT = REQUEST_TIMEOUT
OPENING_BACKGROUND_TIMEOUT = REQUEST_TIMEOUT
HISTORY_TIMEOUT = REQUEST_TIMEOUT
KEEPALIVE_INTERVAL = 30.0
KEEPALIVE_INTERVAL_BOUNDS = (25.0, 35.0)
KEEPALIVE_START_LEAD_SECONDS = 30 * 60.0
KEEPALIVE_STOP_LEAD_SECONDS = 30.0
INITIAL_SNAPSHOT_WAIT_BOUNDS = (0.2, 0.5)
HISTORY_LIST_REFRESH_AFTER = 0.5
# A concurrent local reader can briefly block the Windows state replace; report such a transient
# health-save failure at most once a minute instead of on every scan.
HEALTH_WARNING_INTERVAL = 60.0
# Health snapshots are not recovery-critical: coalesce the many in-scan updates and flush once at
# each wait boundary (and at shutdown) instead of fsyncing several times per second. --status can
# lag the in-memory state by up to this interval; errors are still written immediately.
HEALTH_WRITE_INTERVAL = 1.0
# Phase changes that an operator must see immediately (long blocking requests happen in these
# phases, so the coalesced wait-boundary flush alone would hide them for seconds).
HEALTH_URGENT_PHASES = frozenset({'authentication', 'captcha', 'submitting',
                                  'manual_required', 'failed'})
CAPTCHA_PREFETCH_TIMEOUT = REQUEST_TIMEOUT
# Fast opening covers a short symmetric window around the advertised time so every owner can warm
# its own connection and the captcha owner can prepare a code. T-10 is
# also one of the "my activities" refresh events.
FAST_OPENING_LEAD_SECONDS = 10.0
FAST_OPENING_TAIL_SECONDS = 10.0
# The captcha owner rotates unused codes at this cadence; consumers never reject them by age.
CAPTCHA_REFRESH_INTERVAL = 30.0
# A used code or a scheduled rotation may be replaced by the captcha owner while the opening is in
# its fast window. A fresh fetch on a candidate remains the fallback.
CAPTCHA_PREFETCH_ATTEMPTS = EVENT_ATTEMPTS
# Open the main session's connection once fast opening starts so submit can reuse it.
MAIN_SESSION_WARM_TIMEOUT = REQUEST_TIMEOUT
# Local diagnostics are append-only and never deleted: an oversized log is renamed once at startup
# so old evidence stays on disk while the active file restarts empty.
DIAGNOSTICS_MAX_BYTES = 8 * 1024 * 1024
# The same request failure can repeat every 0.1 s during an opening outage; one local line per
# (reader, endpoint, reason, stage) per interval is enough for diagnosis. Suppressed repeats are
# counted in the next emitted line.
REQUEST_FAILED_DIAG_INTERVAL = 5.0


def new_history_poller(query: Callable[[], list[dict[str, Any]]], *,
                       interval: float | Callable[[], float | None] | None, clock: Callable[[], float],
                       on_exit: Callable[[], None] | None = None,
                       on_error: Callable[[BaseException], None] | None = None,
                       keepalive: Callable[[], None] | None = None,
                       keepalive_interval: float | Callable[[], float | None] | None = None) -> ActivityPoller:
    """Build the event-driven "my activities" owner (injectable for offline tests).

    Data refreshes are event-driven (up to three attempts per event); an optional HEAD keepalive
    runs on a timer before T-30s to keep the session's connection reusable.
    """
    return ActivityPoller(query, interval=interval, clock=clock, on_exit=on_exit,
                          on_error=on_error, keepalive=keepalive,
                          keepalive_interval=keepalive_interval, name='history-reader')


def terminal_prompt(label: str) -> str:
    if not sys.stdin.isatty():
        print('event=interactive_terminal_required', flush=True)
        raise EOFError
    return getpass(label)


@dataclass(frozen=True)
class Settings:
    state_dir: Path = Path('state')
    alias: str = ''
    titles: tuple[str, ...] = ()
    categories: tuple[str, ...] = DEFAULT_CATEGORIES
    campuses: tuple[str, ...] = ()
    online: bool = True
    offline: bool = True
    mail_success: bool = False
    # Prepare the captcha off the candidate-to-submit path.
    captcha_prefetch: bool = True
    prewarm: bool = True
    # Opt-in trusted device for the SMS second factor: off by default so the login payload keeps
    # its previous (untrusted) shape unless the user explicitly enables it.
    trust_device: bool = False

def record_success(data: dict[str, Any], lecture: Lecture) -> None:
    """Record a receipt-confirmed reservation; nothing else is created for a success."""
    data.setdefault('confirmed_reservations', {})[lecture.wid] = dict(
        start=lecture.start.timestamp(), end=lecture.end.timestamp(),
        category=lecture.category, title=lecture.title, location=lecture.campus,
        online=lecture.online)
    data.update(status='scanning', activity='')


def progress_rows(history: list[dict[str, Any]], bookings: Mapping[str, Any] | None,
                  now: float) -> list[dict[str, Any]]:
    """Merge receipt-confirmed reservations into the local history view."""
    rows = list(history)
    for wid, entry in (bookings or {}).items():
        if not isinstance(entry, dict):
            continue
        category = entry.get('category')
        if not isinstance(category, str):
            # An unknown category cannot count toward the reference goal.
            category = ''
        try:
            start = datetime.fromtimestamp(float(entry['start']), SHANGHAI)
            end = datetime.fromtimestamp(float(entry['end']), SHANGHAI)
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            raise ValueError('confirmed_reservation_time_unknown') from None
        if end.timestamp() <= now:
            continue
        rows = [row for row in rows if activity_id(row) != wid]
        rows.append({'HD_WID': wid, 'FBZT': '1', 'JZXL_DISPLAY': category,
                     'JZMC': entry.get('title', ''), 'JZDD': entry.get('location', ''),
                     'JZSJ': start.strftime('%Y-%m-%d %H:%M:%S'),
                     'HDJSSJ': end.strftime('%Y-%m-%d %H:%M:%S'),
                     'SFDK': '0', 'SFWY': '0'})
    return rows


def _text_field(row: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value:
            return value[:512]
    return ''


def _row_title(row: Mapping[str, Any]) -> str:
    return _text_field(row, 'JZMC')


def _row_category(row: Mapping[str, Any]) -> str:
    value = category_name(row.get('JZXL_DISPLAY'))
    return value[:512] if isinstance(value, str) else ''


def _row_online(row: Mapping[str, Any]) -> bool:
    return _row_title(row).startswith('【线上】')


def _row_moment(row: Mapping[str, Any], key: str) -> float:
    value = row.get(key)
    if value is None:
        return 0.0
    try:
        return moment(value).timestamp()
    except ValueError:
        return 0.0


def _row_reserved(row: Mapping[str, Any]) -> bool:
    return bool(row.get('YY_WID'))


def activity_view(row: Mapping[str, Any], now: float) -> dict[str, Any]:
    """One console row for the read-only activity list; unknown fields stay safe."""
    try:
        wid: str = activity_id(dict(row))
    except ValueError:
        wid = ''
    online = _row_online(row)
    taken = headcount(row.get('YYRS'))
    capacity = headcount(row.get('HDZRS'))
    view: dict[str, Any] = dict(
        wid=wid, title=_row_title(row), category=_row_category(row), start=0.0, end=0.0,
        location=_text_field(row, 'JZDD'), online=online,
        reservation_start=_row_moment(row, 'YYKSSJ'), reservation_end=_row_moment(row, 'YYJSSJ'),
        availability='not_reservable', taken=taken if taken is not None else 0,
        capacity=capacity if capacity is not None else 0,
        remaining=(max(0, capacity - taken) if taken is not None and capacity is not None else 0),
        reserved=_row_reserved(row))
    try:
        lecture = Lecture.read(dict(row), now=now)
    except ValueError as exc:
        reason = str(exc)
        if reason in ('time_missing', 'time_invalid', 'interval_invalid'):
            view['availability'] = 'invalid_activity_time'
        if _row_reserved(row):
            view['availability'] = 'already_reserved'
        try:
            start, end = interval(dict(row))
        except ValueError:
            pass
        else:
            view['start'], view['end'] = start.timestamp(), end.timestamp()
        return view
    view.update(wid=lecture.wid, title=lecture.title, category=lecture.category,
                start=lecture.start.timestamp(), end=lecture.end.timestamp(),
                location=lecture.campus, online=lecture.online,
                reservation_start=(lecture.reservation_start.timestamp()
                                   if lecture.reservation_start is not None else 0.0),
                reservation_end=(lecture.reservation_end.timestamp()
                                 if lecture.reservation_end is not None else 0.0),
                availability=lecture.availability,
                taken=lecture.taken if lecture.taken is not None else 0,
                capacity=lecture.capacity if lecture.capacity is not None else 0,
                remaining=lecture.remaining if lecture.remaining is not None else 0,
                reserved=lecture.availability == 'already_reserved' or _row_reserved(row))
    return view


def reservation_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """One console row for the read-only "my activities" snapshot."""
    try:
        wid: str = activity_id(dict(row))
    except ValueError:
        wid = ''
    try:
        parsed_interval: tuple[datetime, datetime] | None = interval(dict(row))
    except ValueError:
        parsed_interval = None
    category = _row_category(row)
    title = _row_title(row)
    try:
        is_reserved = reserved(dict(row))
    except ValueError:
        status = 'unknown'
    else:
        if row.get('FBZT') == '-1' or not is_reserved:
            status = 'cancelled'
        elif row.get('SFWY') in (1, '1'):
            status = 'violation'
        elif row.get('FBZT') != '1':
            # A booking record exists but the school did not confirm its publication status.
            status = 'unknown'
        else:
            status = 'reserved'
    counted = (status == 'reserved' and category in GOAL_CATEGORIES
               and not test_notice({'JZMC': title}))
    return dict(wid=wid, title=title, category=category,
                start=parsed_interval[0].timestamp() if parsed_interval else 0.0,
                end=parsed_interval[1].timestamp() if parsed_interval else 0.0,
                location=_text_field(row, 'JZDD'), online=_row_online(row),
                status=status, counted=counted)


def activity_snapshot(rows: list[dict[str, Any]], at: float, now: float) -> dict[str, Any]:
    return dict(at=at, rows=[activity_view(row, now) for row in rows[:SNAPSHOT_ROW_LIMIT]])


def my_activities_snapshot(rows: list[dict[str, Any]], at: float) -> dict[str, Any]:
    views = [reservation_view(row) for row in rows]
    views.sort(key=lambda item: (item['start'], item['wid']))
    return dict(at=at, rows=views[-SNAPSHOT_ROW_LIMIT:])


def success_reservation_view(lecture: Lecture) -> dict[str, Any]:
    """The "my activities" row created by a successful receipt."""
    return dict(wid=lecture.wid, title=lecture.title, category=lecture.category,
                start=lecture.start.timestamp(), end=lecture.end.timestamp(),
                location=lecture.campus, online=lecture.online, status='reserved',
                counted=(lecture.category in GOAL_CATEGORIES
                         and not test_notice({'JZMC': lecture.title})))


# Structural errors that make a background "my activities" snapshot unusable. Unresolved
# attendance results no longer block: an ended lecture without a readable result is skipped until
# the school updates it; format-level errors require a new history snapshot.
HISTORY_ROW_FORMAT_ERRORS = frozenset({
    'activity_id_missing', 'attendance_record_conflict', 'publication_status_unknown', 'reservation_status_unknown',
    'time_missing', 'time_invalid', 'interval_invalid'})


def background_history_usable(rows: list[dict[str, Any]], now: float) -> str | None:
    """Return the structural error reason when the background snapshot must be retried.

    A malformed background snapshot used to be accepted and only fail later in ``progress`` or
    in the conflict check, which turned one bad row into a scan-level backoff. Validate it the
    same way the scan will use it before accepting it as reliable history.
    """
    # Conflict protection needs a parseable interval for every existing reservation, including
    # salons and notices that progress() skips when counting goal progress.
    for row in rows:
        try:
            activity_id(row)
            if reserved(row):
                interval(row)
        except ValueError as exc:
            return str(exc)
    try:
        progress(rows, now)
    except ValueError as exc:
        reason = str(exc)
        if reason in HISTORY_ROW_FORMAT_ERRORS:
            return reason
    return None


def select_candidates(rows: list[dict[str, Any]], settings: Settings, current: Progress,
                      mine: list[dict[str, Any]], now: float
                      ) -> tuple[list[Lecture], list[dict[str, Any]]]:
    booked = {activity_id(row) for row in mine if confirmed_reservation(row)}
    conflicts = [interval(row) for row in mine if confirmed_reservation(row)]
    candidates: list[Lecture] = []
    details: list[dict[str, Any]] = []
    # The frontend keeps one row per WID. If two rows with the same WID disagree, neither is
    # trusted (the activity is skipped) instead of failing the whole activity list.
    seen: dict[str, dict[str, Any]] = {}
    conflicting: set[str] = set()
    for row in rows:
        try:
            wid = activity_id(row)
        except ValueError:
            continue
        if wid in seen:
            if seen[wid] != row:
                conflicting.add(wid)
        else:
            seen[wid] = row
    unreadable = 0
    categories = tuple(category_name(value) for value in settings.categories)
    for row in rows:
        try:
            wid = activity_id(row)
        except ValueError:
            identity = {}
        else:
            if wid in conflicting:
                continue
            if seen.get(wid) is not row:
                continue
            identity = {'wid': wid}
        category = category_name(row.get('JZXL_DISPLAY'))
        if test_notice(row):
            title = row.get('JZMC')
            details.append(dict(title=title if isinstance(title, str) else '',
                                reason='notice_test_only',
                                reservation_start=None, reservation_end=None, **identity))
            continue
        if isinstance(category, str) and category.strip() and category not in categories:
            window: dict[str, str | None] = {}
            for key, field in (('reservation_start', 'YYKSSJ'), ('reservation_end', 'YYJSSJ')):
                try:
                    window[key] = (moment(row[field]).isoformat(timespec='seconds')
                                   if row.get(field) is not None else None)
                except ValueError:
                    window[key] = None
            title = row.get('JZMC')
            details.append(dict(title=title if isinstance(title, str) else '',
                                reason='category_not_allowed', **window, **identity))
            continue
        if not identity:
            unreadable += 1
            continue
        try:
            lecture = Lecture.read(row, now=now)
        except ValueError as exc:
            if str(exc) not in ('time_missing', 'time_invalid', 'interval_invalid'):
                # One unreadable row must not invalidate the rest of the activity list.
                unreadable += 1
                continue
            window = {key: moment(row[field]).isoformat(timespec='seconds') if row.get(field) is not None else None
                      for key, field in (('reservation_start', 'YYKSSJ'), ('reservation_end', 'YYJSSJ'))}
            details.append(dict(title=row.get('JZMC'),
                                reason='invalid_activity_time', **window, **identity))
            continue
        if lecture.wid in booked or lecture.availability == 'already_reserved':
            reason = 'already_reserved'
        elif settings.titles and lecture.title not in settings.titles:
            reason = 'title_not_selected'
        elif lecture.online and not settings.online:
            reason = 'online_disabled'
        elif not lecture.online and not settings.offline:
            reason = 'offline_disabled'
        elif not lecture.online and lecture.campus not in settings.campuses:
            reason = 'campus_not_selected'
        elif any(lecture.start <= end and lecture.end >= start for start, end in conflicts):
            reason = 'time_conflict'
        elif lecture.availability != 'candidate':
            reason = lecture.availability
        else:
            reason = 'candidate'
            candidates.append(lecture)
        details.append(dict(wid=lecture.wid, title=lecture.title, reason=reason,
            reservation_start=lecture.reservation_start.isoformat(timespec='seconds') if lecture.reservation_start else None,
            reservation_end=lecture.reservation_end.isoformat(timespec='seconds') if lecture.reservation_end else None))
    candidates.sort(key=lambda row: (categories.index(row.category),
                    not row.online, row.start, row.wid))
    if rows and not details and not candidates and unreadable:
        # An entirely unreadable list must not look like a successful empty scan.
        raise RemoteError('activity_schema_unknown')
    return candidates, details


def opening_windows(details: list[dict[str, Any]]) -> list[tuple[float, float]]:
    openings: list[tuple[float, float]] = []
    for item in details if isinstance(details, list) else []:
        if not isinstance(item, dict) or item.get('reason') not in (
                'reservation_not_started', 'candidate', 'capacity_full'):
            continue
        try:
            start = datetime.fromisoformat(item['reservation_start'])
            end = (datetime.fromisoformat(item['reservation_end']) if item.get('reservation_end')
                   else start + timedelta(minutes=5))
            if start.tzinfo is None or end.tzinfo is None or end <= start:
                continue
            openings.append((start.timestamp(), min(end.timestamp(), start.timestamp() + 300)))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return openings


def merge_openings(known: dict[str | int, dict[str, Any]], details: list[dict[str, Any]],
                   now: float) -> dict[str | int, dict[str, Any]]:
    """Keep missing targets, but retire targets with an explicit reservation/filter result."""
    merged: dict[str | int, dict[str, Any]] = {}
    for key, item in known.items():
        windows = opening_windows([{**item, 'reason': 'candidate'}])
        if windows and windows[0][1] >= now - 1:
            merged[key] = item
    for index, item in enumerate(details if isinstance(details, list) else []):
        if not isinstance(item, dict) or item.get('reason') == 'invalid_activity_time':
            continue
        if not opening_windows([{**item, 'reason': 'candidate'}]):
            continue
        wid = item.get('wid')
        if known and not isinstance(wid, str):
            continue
        key = wid if isinstance(wid, str) and wid else index
        if isinstance(key, str) and key not in merged:
            # Older selection snapshots lack IDs; bind one matching old row, including duplicates.
            legacy = next((old for old, value in merged.items() if isinstance(old, int)
                           and value.get('title') == item.get('title')
                           and value.get('reservation_start') == item.get('reservation_start')
                           and value.get('reservation_end') == item.get('reservation_end')), None)
            if legacy is not None:
                merged.pop(legacy)
        merged[key] = item
    return merged


def in_fast_opening(start: float, end: float, now: float) -> bool:
    return start - FAST_OPENING_LEAD_SECONDS <= now < min(end, start + FAST_OPENING_TAIL_SECONDS)


def opening_intervals(openings: list[tuple[float, float]], now: float) -> tuple[float, float] | None:
    if any(in_fast_opening(start, end, now) for start, end in openings):
        return 0.05, 0.10
    if any(start + FAST_OPENING_TAIL_SECONDS <= now < min(end, start + 300) for start, end in openings):
        return 0.5, 1.5
    return None


ReservationPhase = Literal['normal', 'fast', 'slow']


@dataclass(frozen=True)
class ReadPolicy:
    timeout: float = REQUEST_TIMEOUT
    phase: ReservationPhase = 'normal'


def read_policy(openings: list[tuple[float, float]], now: float) -> ReadPolicy:
    if any(in_fast_opening(start, end, now) for start, end in openings):
        return ReadPolicy(REQUEST_TIMEOUT, 'fast')
    if any(start + FAST_OPENING_TAIL_SECONDS <= now < min(end, start + 300) for start, end in openings):
        return ReadPolicy(REQUEST_TIMEOUT, 'slow')
    return ReadPolicy(REQUEST_TIMEOUT, 'normal')


def scan_delay(details: list[dict[str, Any]], now: float, elapsed: float,
               interval: float, known: list[tuple[float, float]] | None = None) -> tuple[float, bool]:
    openings = opening_windows(details) if known is None else known
    bounds = opening_intervals(openings, now)
    target = random.uniform(*(bounds or (interval - 1, interval + 1)))
    # Every phase measures its interval from the request start: a slow round never adds a full
    # wait on top of the time it already spent.
    delay = max(0, target - elapsed)
    boundaries = [boundary - now for start, end in openings
                  for boundary in (start - FAST_OPENING_LEAD_SECONDS,
                                   min(start + FAST_OPENING_TAIL_SECONDS, end), min(end, start + 300))
                  if boundary > now]
    return min([delay, *boundaries]), bounds is not None


def _state_event(settings: Settings, event: str) -> None:
    print('event=' + event, flush=True)
    try:
        fd = open_nofollow(settings.state_dir / 'events.log', os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        with os.fdopen(fd, 'a') as target:
            target.write(f'{time.time():.0f} event={event}\n')
    except OSError:
        pass


def rotate_diagnostics(directory: Path, limit: int = DIAGNOSTICS_MAX_BYTES) -> None:
    """Rename an oversized local diagnostics log once at startup; old files are never deleted.

    Diagnostics are append-only, so a long-running process can grow the file without bound. The
    operator's cleanup becomes a per-start guarantee instead: the oversized file is renamed to
    ``diagnostics-<stamp>.jsonl`` (numeric suffix on collision) and the next scan starts a new,
    empty active file. Rotation only happens before the scan starts, so nothing appends to a file
    while it moves, and a failed rename must never stop the scan.
    """
    active = directory / 'diagnostics.jsonl'
    try:
        # lstat keeps a symlink from being followed into a file outside the state directory.
        if active.lstat().st_size <= limit:
            return
    except OSError:
        return
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    archived = directory / f'diagnostics-{stamp}.jsonl'
    suffix = 1
    while archived.exists():
        archived = directory / f'diagnostics-{stamp}-{suffix}.jsonl'
        suffix += 1
    try:
        active.rename(archived)
    except OSError:
        pass


def run(settings: Settings, *, session: Any = None,
        environ: Mapping[str, str] | None = None, prompt: Callable[[str], str] = terminal_prompt,
        notify: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        recognize: Callable[[bytes], str] | None = None,
        check_only: bool = False, new_task: bool = False,
        background_poller: bool = True,
        stop: Callable[[], bool] | None = None,
        checkpoint: Task | None = None,
        monotonic: Callable[[], float] | None = None) -> int:
    environ = os.environ if environ is None else environ
    announced: set[str] = set()
    # Alerts this process already recorded (even when a persisted alert suppressed the mail); the
    # authentication-rejected fallback uses it to avoid writing a second event line when the
    # client already announced (and recorded) it.
    announced_here: set[str] = set()
    alerts: dict[str, float] = {}
    mail_worker: MailWorker | None = None
    mailer: Mailer | None = None
    work_updated = WorkSignal()
    timer = monotonic or (time.monotonic if clock is time.time else clock)
    local_logs = LocalLogs(settings.state_dir)
    captcha_worker: CaptchaWorker | None = None
    captcha_client: Client | None = None
    captcha_supply: CaptchaSupply | None = None
    retired_captcha_supplies: list[CaptchaSupply] = []
    preparation: CaptchaWorker | None = None
    preparation_source = 'prefetch'
    authentication_generation = 0
    latest_progress: Progress | None = None
    goal_reported = False
    last_recorded_error: tuple[str, float] | None = None
    task: Task | None = None
    client = None
    activity_poller: ActivityPoller | None = None
    activity_publication: tuple[ActivityPoller | None, int] | None = None
    poller_client: Client | None = None
    # Local time the last consumed list request started, for candidate data-age metrics.
    last_rows_started = 0.0
    # When the consumed list rows were published/fetched, for detecting a newer poller snapshot.
    rows_snapshot_at = 0.0
    # The history owner has its own session; the main loop only consumes its results.
    history_poller: ActivityPoller | None = None
    history_client: Client | None = None
    main_keepalive_started: float | None = None
    main_keepalive_delay: float = KEEPALIVE_INTERVAL
    history_keepalive_delay: float = KEEPALIVE_INTERVAL
    pending_prefetch_opening: float | None = None
    prewarmed_openings: set[float] = set()
    main_warmed_openings: set[float] = set()
    # request_failed repeats are throttled per safe key: last write time and suppressed count.
    request_failed_written: dict[tuple[Any, ...], float] = {}
    request_failed_suppressed: dict[tuple[Any, ...], int] = {}
    draining_readers: dict[str, list[ActivityPoller]] = {'activities': [], 'history': []}
    reader_policies: dict[str, ReadPolicy] = {}
    # Reader-thread failures are collected here and merged into the main-thread run log; a reader
    # never writes task state or changes the main loop's control flow.
    reader_events: SimpleQueue[dict[str, Any]] = SimpleQueue()
    reader_last_error: dict[str, tuple[Any, ...]] = {}

    def close_session(session: Any) -> None:
        close = getattr(session, 'close', None)
        if callable(close):
            close()

    def check_stopped() -> None:
        if stop is not None and stop():
            raise KeyboardInterrupt

    def stop_poller() -> None:
        nonlocal activity_poller, poller_client
        poller = activity_poller
        activity_poller = None
        if poller is not None:
            # Do not wait for an in-flight request: the worker closes its own session on exit.
            poller.stop(join=False)
            if getattr(poller, 'in_flight_since', None) is not None:
                draining_readers['activities'].append(poller)
        elif poller_client is not None:
            close_session(getattr(poller_client, 'session', None))
        poller_client = None

    def stop_history_poller() -> None:
        """Stop the background history refresher; its worker closes the session on exit."""
        nonlocal history_poller, history_client
        poller = history_poller
        history_poller = None
        if poller is not None:
            poller.stop(join=False)
            if getattr(poller, 'in_flight_since', None) is not None:
                draining_readers['history'].append(poller)
        elif history_client is not None:
            close_session(getattr(history_client, 'session', None))
        history_client = None

    def reader_draining(reader: str) -> bool:
        draining_readers[reader] = [p for p in draining_readers[reader]
                                    if p.in_flight_since is not None]
        return bool(draining_readers[reader])

    def log_run(kind: str, message: str = '', *, endpoint: str = '',
                http_status: int | None = None, outcome: str = '',
                request_not_sent: bool = False) -> None:
        """Append one sanitized run-log entry for the console; never secrets or full bodies."""
        if task is None or check_only:
            return
        entry: dict[str, Any] = dict(at=clock(), kind=kind, message=message[:1000])
        if endpoint:
            entry['endpoint'] = endpoint
        if http_status is not None:
            entry['http_status'] = int(http_status)
        if outcome:
            entry['outcome'] = outcome
        if request_not_sent:
            entry['request_not_sent'] = True
        entries = task.data.get('run_log')
        if not isinstance(entries, list):
            entries = []
        task.data['run_log'] = (entries + [entry])[-RUN_LOG_LIMIT:]
        try:
            task.save()
        except (OSError, ValueError):
            # The next health flush retries the same checkpoint, run log included.
            pass

    def public_message(reply: Mapping[str, Any], code: str) -> str:
        """The school's msg, redacted of anything secret before it reaches the run log."""
        message = reply.get('msg', '')
        if not isinstance(message, str):
            return ''
        message = message[:1000]
        redactor = getattr(client, 'private_response', None)
        if callable(redactor):
            try:
                redacted = redactor({'msg': message}, code)
            except Exception:
                redacted = None
            if isinstance(redacted, dict) and isinstance(redacted.get('msg'), str):
                return redacted['msg'][:1000]
        return message

    def reader_failure(reader: str) -> Callable[[BaseException], None]:
        """``on_error`` sink for a reader thread: queue a summary, never touch task state."""
        endpoint = {'activities': 'queryActivityList.do', 'history': 'queryMyActivityList.do',
                    'captcha': 'vcode.do'}[reader]

        def note(exc: BaseException) -> None:
            reason = str(exc)
            if not re.fullmatch('[a-z_]+', reason):
                reason = type(exc).__name__
            http_status = getattr(exc, 'http_status', None)
            status = http_status if type(http_status) is int else None
            reader_events.put(dict(reader=reader, at=clock(), message=reason, endpoint=endpoint,
                                   http_status=status,
                                   request_not_sent=bool(getattr(exc, 'request_not_sent', False))))
            diagnostic('reader_error', reader=reader, reason=reason, http_status=status)

        return note

    def drain_reader_events() -> None:
        """Merge queued reader-thread errors into the main-thread run log (deduplicated)."""
        while True:
            try:
                event = reader_events.get_nowait()
            except Empty:
                return
            reader = str(event.get('reader', ''))
            if event.get('recovered'):
                reader_last_error.pop(reader, None)
                continue
            key: tuple[Any, ...] = (event.get('message'), event.get('http_status'),
                                    event.get('request_not_sent'))
            if reader == 'activities':
                query_failed(float(event['at']))
            if reader_last_error.get(reader) == key:
                continue
            reader_last_error[reader] = key
            log_run('request_error', str(event.get('message', '')),
                    endpoint=str(event.get('endpoint', '')),
                    http_status=event.get('http_status'),
                    request_not_sent=bool(event.get('request_not_sent')))

    mail_state_ready = False
    health_warning_at = 0.0
    final_phase = 'stopped'
    stage = 'configuration'
    snapshot: dict[str, Any] = dict(phase='starting', last_query_at=0, last_error='none',
        last_error_at=0, last_error_active=False, failure_count=0, next_check_at=0,
        mail_status='disabled',
        last_mail_at=0, last_mail_status='never', last_mail_error='none', last_mail_event='none',
        last_mail_duration_seconds=None, activity_count=None, candidate_count=None)
    health_written_at = 0.0
    health_written_phase: str | None = None
    health_dirty = False
    school_responses: dict[str, Any] = {}
    school_response_lock = Lock()
    def publish_activities(rows: list[dict[str, Any]], at: float) -> None:
        """Publish the activity-list view the console reads (read-only snapshot)."""
        nonlocal health_dirty
        if task is None:
            return
        task.data['activities_snapshot'] = activity_snapshot(rows, at, clock())
        health_dirty = True

    def publish_my_activities(rows: list[dict[str, Any]], at: float) -> None:
        """Publish the "my activities" view the console reads (read-only snapshot)."""
        nonlocal health_dirty
        if task is None:
            return
        task.data['my_activities_snapshot'] = my_activities_snapshot(rows, at)
        health_dirty = True

    def publish_success(lecture: Lecture) -> None:
        """Add the just-confirmed reservation to the "my activities" view."""
        nonlocal health_dirty
        if task is None:
            return
        current = task.data.get('my_activities_snapshot')
        rows: list[dict[str, Any]] = []
        if isinstance(current, dict) and isinstance(current.get('rows'), list):
            rows = [dict(row) for row in current['rows']
                    if isinstance(row, dict) and row.get('wid') != lecture.wid]
        rows.append(success_reservation_view(lecture))
        rows.sort(key=lambda item: item.get('start', 0))
        task.data['my_activities_snapshot'] = dict(at=clock(),
                                                   rows=rows[-SNAPSHOT_ROW_LIMIT:])
        health_dirty = True

    def write_health() -> None:
        nonlocal health_warning_at, health_written_at, health_written_phase, health_dirty
        if task is None:
            return
        task.data['health'] = dict(snapshot)
        with school_response_lock:
            task.data.setdefault('school_responses', {}).update(school_responses)
        try:
            task.save()
        except (OSError, ValueError):
            now = clock()
            if now - health_warning_at >= HEALTH_WARNING_INTERVAL:
                health_warning_at = now
                print('event=health_write_failed', flush=True)
            return
        health_dirty = False
        health_written_at = clock()
        health_written_phase = snapshot['phase']
    def health(**changes: Any) -> None:
        nonlocal health_dirty
        if 'last_error' in changes:
            changes['last_error_active'] = changes['last_error'] != 'none'
        elif changes.get('last_query_at'):
            # A completed query clears the current-error flag while the old code/time remains.
            changes['last_error_active'] = False
        snapshot.update(changes, updated_at=clock())
        if task is None:
            return
        health_dirty = True
        urgent = ('last_error' in changes or 'last_error_at' in changes
                  or 'mail_status' in changes or 'last_mail_status' in changes
                  # A phase is urgent when first entered, not on every repeated call in it:
                  # the candidate path calls it several times before submitting.
                  or (snapshot['phase'] in HEALTH_URGENT_PHASES
                      and snapshot['phase'] != health_written_phase))
        if urgent or clock() - health_written_at >= HEALTH_WRITE_INTERVAL:
            write_health()
    def flush_health(force: bool = False) -> None:
        """Write the pending snapshot when the phase changed, the interval elapsed, or forced."""
        if not health_dirty:
            return
        if (force or snapshot['phase'] != health_written_phase
                or clock() - health_written_at >= HEALTH_WRITE_INTERVAL):
            write_health()
    def set_health(**changes: Any) -> None:
        """Update the in-memory snapshot without a write; the next explicit save persists it."""
        nonlocal health_dirty
        snapshot.update(changes, updated_at=clock())
        if task is not None:
            task.data['health'] = dict(snapshot)
            health_dirty = True
    def record(event: str) -> None:
        print(('' if check_only else f'{clock():.0f} ') + 'event=' + event, flush=True)
        if check_only:
            return
        try:
            local_logs.append('events.log', f'{clock():.0f} event={event}')
        except OSError:
            print('event=local_log_failed', flush=True)
    def diagnostic(event: str, **fields: Any) -> None:
        # Detailed history stays in the private state directory, never SMTP or stdout.
        if check_only:
            return
        if event == 'school_response':
            with school_response_lock:
                school_responses[fields['endpoint']] = dict(
                    at=clock(), http_status=fields['http_status'], body=fields['response'],
                    body_complete=fields['body_complete'])
        if event == 'request_failed':
            # A persistent reader fault repeats the same safe fields every retry; keep one local
            # line per interval and report how many repeats were folded into the next line.
            key = (fields.get('reader'), fields.get('endpoint'),
                   fields.get('reason'), fields.get('stage'))
            now = clock()
            last = request_failed_written.get(key)
            if last is not None and 0 <= now - last < REQUEST_FAILED_DIAG_INTERVAL:
                request_failed_suppressed[key] = request_failed_suppressed.get(key, 0) + 1
                return
            suppressed = request_failed_suppressed.pop(key, 0)
            if suppressed:
                fields['suppressed'] = suppressed
            request_failed_written[key] = now
        try:
            line = json.dumps(dict(at=clock(), event=event, **fields),
                              ensure_ascii=False, allow_nan=False)
            local_logs.append('diagnostics.jsonl', line)
        except (OSError, ValueError):
            record('diagnostic_write_failed')
    def load_recognizer() -> Callable[[bytes], str]:
        # Load the OCR model once before an opening: first use inside a submission path costs
        # roughly 1-2 s and is paid exactly at the worst moment.
        started = clock()
        import ddddocr
        engine = ddddocr.DdddOcr(show_ad=False).classification
        diagnostic('ocr_ready', duration_seconds=max(0, clock() - started))
        return engine
    def flush_mail() -> None:
        if mail_worker is None:
            return
        for result in mail_worker.results():
            if result.track:
                health(mail_status=result.status, last_mail_status=result.status,
                       last_mail_at=result.at if result.at is not None else clock(),
                       last_mail_event=result.event,
                       last_mail_error=result.reason, last_mail_duration_seconds=result.duration)
            if result.status == 'failed':
                record('notification_failed reason=' + result.reason)
            if result.status != 'sending':
                record(f'notification_finished mail_event={result.event} duration_seconds={result.duration}')

    def start_mail_worker() -> None:
        nonlocal mail_worker
        if notify is not None and mail_worker is None:
            sender = notify
            smtp = mailer
            # The enqueue time is frozen before the job enters the queue so the body (including
            # its timestamp) is immutable while the single sender thread only performs SMTP I/O.
            mail_worker = MailWorker(
                (lambda ev, details, at: smtp(ev, details, at=at)) if smtp is not None
                else (lambda ev, details, at: sender(ev)),
                functools.partial(work_updated.set, 'mail'),
                clock=clock)
    def send_mail(event: str, *, details: str | None = None, track: bool = True,
                  track_sending: bool = True) -> None:
        if notify is None:
            return
        start_mail_worker()
        assert mail_worker is not None
        if details is None:
            details = notification_details(event) if mailer is not None else ''
        if track and track_sending:
            health(mail_status='sending', last_mail_status='sending', last_mail_error='none',
                   last_mail_at=clock(), last_mail_event=event, last_mail_duration_seconds=None)
        mail_worker.submit(event, details, track=track, track_sending=track_sending, at=clock())

    def emit(event: str, *, details: str | None = None) -> None:
        record(event)
        if check_only:
            return
        if event == 'reservation_succeeded':
            # Success is not a deduplicated major alert: each confirmed reservation may notify.
            # Track completion without an urgent pre-send checkpoint so fast opening stays light.
            if settings.mail_success and notify is not None:
                send_mail(event, details=details, track=True, track_sending=False)
            return
        if event not in MAJOR_MAIL_EVENTS:
            return
        # Each alert keeps its own dedupe key: an unexpected exit must never be swallowed by an
        # earlier task_failed alert, and a rejected account is not a generic task failure.
        alert = event
        # Record that this process already handled the alert before the persisted dedupe can return
        # early: the authentication-rejected fallback must not write a second event line after a
        # restart that reloaded the alert from task.json.
        announced_here.add(alert)
        if alert in announced:
            return
        announced.add(alert)
        if notify and task is not None and mail_state_ready:
            alerts[alert] = clock()
            task.save()
        if notify:
            send_mail(event)

    def clear_alert(event: str) -> None:
        announced.discard(event)
        if task is not None and event in alerts:
            del alerts[event]
            task.save()

    def query_failed(started: float) -> None:
        if task is not None and task.data.get('query_failure_since') is None:
            task.data['query_failure_since'] = started
            task.save()

    def query_recovered() -> None:
        # Consuming a retained result does not mean its owner's requests have recovered.
        if 'activities' in reader_last_error:
            return
        if task is not None and task.data.pop('query_failure_since', None) is not None:
            task.save()
        if 'query_failure' in announced or 'query_failure' in alerts:
            clear_alert('query_failure')
            emit('query_recovered')

    def step_failed(started: float) -> None:
        if task is not None and task.data.get('step_failure_since') is None:
            task.data['step_failure_since'] = started
            task.save()

    def step_recovered() -> None:
        if task is not None and task.data.pop('step_failure_since', None) is not None:
            task.save()
        if 'reservation_step_failure' in announced or 'reservation_step_failure' in alerts:
            clear_alert('reservation_step_failure')
            record('reservation_step_recovered')

    def emit_success(wid: str, source: str, *, lecture: Lecture | None = None) -> None:
        # The single reservation_confirmed diagnostic for a confirmation lives here; callers
        # must not log the same confirmation again.
        diagnostic('reservation_confirmed', wid=wid, source=source)
        step_recovered()
        emit('reservation_succeeded', details=success_mail_details(lecture) if lecture else None)
        # A successful receipt is a "my activities" refresh event (no polling loop waits on it).
        trigger_history_refresh()

    def report_goal_once() -> None:
        """Record the reference target once per task; never stop or pause reservations."""
        nonlocal goal_reported
        if goal_reported:
            return
        goal_reported = True
        if task is not None:
            task.data['goal_reported'] = True
            task.save()
        emit('goal_completed')
        log_run('notice', '参考目标已达成（仅提示，不影响继续预约）')

    def account_label() -> str:
        alias = settings.alias.strip()
        if alias:
            return alias
        username = getattr(task, 'username', '') if task is not None else ''
        if isinstance(username, str) and username:
            return username[-4:] if len(username) >= 4 else username
        return '该账号'

    def progress_text() -> str:
        if latest_progress is None:
            return '进度：下一次查询后更新'
        missing = '、'.join(label for category, label in zip(REQUIRED_CATEGORIES, ('心理健康', '法律', '艺术'))
                           if category in latest_progress.missing) or '无'
        return (f'进度：已预约 {latest_progress.total} 场（参考目标 8 场），'
                f'类别缺口：{missing}')

    def success_mail_details(lecture: Lecture) -> str:
        category = lecture.category or '讲座'
        return '\n'.join([
            f'本次：{category}，{lecture.start.strftime("%m月%d日 %H:%M")}',
            progress_text(),
            '程序继续运行，有新场次会再通知。',
            f'账号：{account_label()}',
        ])

    def notification_details(event: str) -> str:
        lines: list[str] = []
        action = {
            'authentication_required': '需要你操作：打开管理台，选中该账号，按弹框完成短信认证。',
            'authentication_rejected': '需要你操作：核对账号、密码和账号状态后重新启动；已成功的预约不受影响。',
            'query_failure': '一般无需操作；长时间不恢复请检查服务器网络。',
            'reservation_step_failure': '一般无需操作；请检查网络和学校接口，程序会自动继续。',
            'task_failed': '需要你操作：查看管理台运行记录后重新启动；已成功的预约仍有效。',
            'unexpected_failure': '需要你操作：查看管理台运行记录后重新启动；已成功的预约仍有效。',
        }.get(event)
        if action:
            lines.append(action)
        lines.append(progress_text())
        lines.append(f'账号：{account_label()}')
        return '\n'.join(lines)

    def pause(seconds: float, wake: Callable[[float], bool] | None = None) -> None:
        deadline = timer() + max(0, seconds)
        flush_mail()
        for event, field, limit in (
                ('query_failure', 'query_failure_since', QUERY_FAILURE_SECONDS),
                ('reservation_step_failure', 'step_failure_since', STEP_FAILURE_SECONDS)):
            since = task.data.get(field) if task is not None else None
            if notify is not None and since is not None and event not in announced:
                remaining = since + limit - clock()
                if remaining <= 0:
                    emit(event)
                else:
                    deadline = min(deadline, timer() + remaining)
        flush_health()
        duration = max(0, deadline - timer())
        stop_wait = getattr(getattr(stop, '__self__', None), 'wait', None)
        if sleep is time.sleep and callable(stop_wait):
            stop_wait(duration)
        else:
            sleep(duration)
    def ask(label: str) -> str:
        health(phase='manual_required', next_check_at=0)
        return prompt(label)

    def remember_reservations(rows: list[dict[str, Any]], at: float) -> None:
        publish_my_activities(rows, at)

    def pause_for_update(seconds: float, *, wake_at: float | None = None) -> None:
        if wake_at is not None:
            seconds = min(seconds, max(0.0, wake_at - clock()))
        pause(seconds)

    def reader_wait_seconds() -> float:
        return scan_delay([], clock(), 0, SCAN_INTERVAL, known_openings)[0]

    def query_mine() -> list[dict[str, Any]]:
        assert client is not None
        rows = client.mine()
        remember_reservations(rows, clock())
        return rows

    def reader_recovered(reader: str) -> None:
        # A recovered reader may report the same failure reason again later; log it once more then.
        reader_last_error.pop(reader, None)

    def reader_recovered_async(reader: str) -> None:
        # Background threads queue recovery in FIFO order with errors; main thread applies it.
        reader_events.put(dict(reader=reader, recovered=True))

    try:
        if not check_only:
            if notify is None and Mailer.configured(environ):
                try:
                    mailer = Mailer(environ)
                    notify = mailer
                except ValueError:
                    print('event=mail_configuration_invalid', flush=True)
                    print('邮件配置不完整或格式错误。QQ、163、126、Gmail 只需在 .env 中填写 SMTP_USERNAME（完整邮箱地址）'
                          '和 SMTP_PASSWORD（授权码或应用专用密码）；其他邮箱需指定 SMTP_HOST。'
                          '高级配置请检查 SMTP_PORT、MAIL_FROM、MAIL_TO。清空邮件配置可关闭通知。', flush=True)
                    return 1
            snapshot['mail_status'] = 'ready' if notify else 'disabled'
        client = Client(session or requests.Session(), environ, ask, emit,
                        trust_device=settings.trust_device,
                        fingerprint_dir=settings.state_dir,
                        diagnostic=diagnostic)
        if check_only:
            stage = 'authentication'
            client.authenticate()
            stage = 'my_activities'
            mine = client.mine()
            current = progress(mine, clock())
            stage = 'activities'
            _, selection_details = select_candidates(client.activities(), settings, current, mine, clock())
            public_details = [{key: value for key, value in item.items() if key != 'wid'}
                              for item in selection_details]
            print('activity_details=' + json.dumps(public_details, ensure_ascii=False), flush=True)
            stage = 'captcha'
            client.captcha()
            print('event=read_only_complete', flush=True)
            return 0
        task = checkpoint if checkpoint is not None else Task(settings.state_dir, environ.get('SEU_USERNAME', ''))
        goal_reported = bool(task.data.get('goal_reported'))
        # One startup rotation, before the scan writes any diagnostic: never while running.
        rotate_diagnostics(settings.state_dir)
        if settings.trust_device:
            # Opt-in trusted device: the fingerprint itself is created lazily at login. Report
            # only whether one already exists; its value must never reach any log.
            diagnostic('device_trust_enabled',
                       fingerprint_present=(settings.state_dir / FINGERPRINT_FILE).exists())
        alerts = task.data.setdefault('alerts', {})
        if notify:
            announced.update(alerts)
        previous = task.data.get('health', {})
        if isinstance(previous, dict):
            snapshot.update(mail_history(previous))
            if notify and snapshot['last_mail_status'] in ('accepted', 'failed', 'sending'):
                snapshot['mail_status'] = snapshot['last_mail_status']
        mail_state_ready = True
        start_mail_worker()
        health(phase='starting')
        if new_task and task.data['status'] != 'done':
            raise ValueError('active_task_cannot_be_reset')
        record('task_started')
        log_run('task', '任务启动', outcome='started')
        checkpoint = task
        authenticated = False
        failures = 0
        last_timing_at = 0.0
        history: list[dict[str, Any]] | None = None
        mine_at = 0.0
        mine_seconds = 0.0
        refresh_mine = False
        candidates_seen = False

        def next_opening(now: float) -> float | None:
            openings = known_openings
            return min((start for start, _ in openings if start > now), default=None)

        def has_active_candidate() -> bool:
            targets = known_targets
            return candidates_seen or any(
                item.get('reason') == 'candidate' for item in targets.values())

        def keepalive_delay() -> float:
            return random.uniform(*KEEPALIVE_INTERVAL_BOUNDS)

        def mark_main_alive(at: float) -> None:
            nonlocal main_keepalive_started, main_keepalive_delay
            main_keepalive_started = at
            main_keepalive_delay = keepalive_delay()

        def keepalive_active(now: float) -> bool:
            openings = known_openings
            if has_active_candidate() or opening_intervals(openings, now) is not None:
                return False
            start = min((s for s, _ in openings if s > now), default=None)
            return (start is not None
                    and start - KEEPALIVE_START_LEAD_SECONDS <= now < start - KEEPALIVE_STOP_LEAD_SECONDS)

        def captcha_mode() -> str:
            if has_active_candidate():
                return 'active'
            now = clock()
            openings = known_openings
            prewarmed = prewarmed_openings
            if any((in_fast_opening(start, end, now)
                    and ((settings.captcha_prefetch and start in prewarmed) or now >= start))
                   or (start + FAST_OPENING_TAIL_SECONDS <= now < min(end, start + 300))
                   for start, end in openings):
                return 'active'
            start = min((s for s, _ in openings if s > now), default=None)
            if start is None or now < start - KEEPALIVE_START_LEAD_SECONDS:
                return 'idle'
            if now < start - KEEPALIVE_STOP_LEAD_SECONDS:
                return 'keepalive'
            return 'pre_fast_quiet'

        def history_keepalive_interval() -> float | None:
            return history_keepalive_delay if keepalive_active(clock()) else None

        def background_client(reader: str) -> Client:
            clone = client.clone_readonly()
            clone.request_role = reader
            return clone

        def background_read(reader: str, clone: Client) -> list[dict[str, Any]]:
            nonlocal history_keepalive_delay
            clone.timeout = REQUEST_TIMEOUT
            if reader == 'activities':
                return clone.activities()
            try:
                rows = clone.mine()
                invalid = background_history_usable(rows, clock())
                if invalid is not None:
                    raise RemoteError(invalid)
                return rows
            finally:
                history_keepalive_delay = keepalive_delay()

        def history_keepalive(clone: Client) -> None:
            nonlocal history_keepalive_delay
            clone.timeout = REQUEST_TIMEOUT
            started = clock()
            try:
                clone.business('queryMyActivityList.do', method='HEAD')
            except (AuthenticationExpired, AuthenticationRejected):
                raise
            except RemoteError as exc:
                diagnostic('history_session_keepalive_failed', reason=str(exc),
                           seconds=round(max(0.0, clock() - started), 3))
                raise
            else:
                reader_recovered_async('history')
                diagnostic('history_session_kept_alive',
                           seconds=round(max(0.0, clock() - started), 3),
                           connect_seconds=clone.last_connect_seconds)
            finally:
                history_keepalive_delay = keepalive_delay()

        def submission_timeout() -> float:
            return REQUEST_TIMEOUT

        def trigger_history_refresh() -> None:
            """A confirmed receipt is a "my activities" refresh event; never wait for it."""
            poller = history_poller
            if poller is not None and poller.running:
                poller.request_refresh()

        def note_opening_events(now: float) -> None:
            """Entering the T-10 window is one "my activities" and captcha event per opening."""
            nonlocal pending_prefetch_opening
            entering = {start for start, end in known_openings
                        if in_fast_opening(start, end, now)} - prewarmed_openings
            if not entering:
                return
            opening_at = min(entering)
            if managed_captcha and settings.captcha_prefetch:
                pending_prefetch_opening = opening_at
                if captcha_supply is None:
                    prewarmed_openings.update(entering)
                    start_captcha_supply(opening_at)
                else:
                    diagnostic('captcha_prefetch_started', attempt=1,
                               lead_seconds=round(opening_at - clock(), 3))
            # Arm forced refresh (and withdraw any old code) before exposing prewarmed_openings
            # to the background worker so it never observes the window without the refresh event.
            captcha_event('opening_window', force=True)
            prewarmed_openings.update(entering)
            if captcha_supply is not None:
                captcha_supply.reschedule()
            poller = history_poller
            if poller is not None and poller.running:
                poller.request_refresh()
                diagnostic('prewarm_history_requested')
            log_run('notice', '进入开抢准备窗口')

        def accept_background_history(snapshot: Snapshot) -> bool:
            """Consume a structurally valid history snapshot for display and conflict checks."""
            nonlocal history, mine_at, mine_seconds, refresh_mine
            rows = list(snapshot.rows)
            invalid = background_history_usable(rows, clock())
            if invalid is not None:
                diagnostic('history_invalid', reason=invalid)
                return False
            reader_recovered('history')
            history = rows
            bookings = task.data.get('confirmed_reservations', {}) if task is not None else {}
            for row in rows:
                if confirmed_reservation(row):
                    bookings.pop(activity_id(row), None)
            mine_at = snapshot.at
            remember_reservations(rows, mine_at)
            mine_seconds = getattr(snapshot, 'seconds', 0.0) or 0.0
            refresh_mine = True
            diagnostic('history_refreshed', seconds=round(mine_seconds, 3),
                       rows=len(rows), source='event')
            return True

        def sync_poller() -> None:
            """Keep one activity-list owner alive while authenticated."""
            nonlocal activity_poller, poller_client
            if not background_poller or check_only or not authenticated:
                stop_poller()
                return
            if reader_draining('activities'):
                return
            if activity_poller is not None and activity_poller.running:
                update_reader_policy('activities', activity_poller)
                return
            if activity_poller is not None:
                stop_poller()
            if poller_client is None:
                if preparation is not None and captcha_client is None:
                    return
                poller_client = background_client('activities')
            session = getattr(poller_client, 'session', None)
            activity_poller = ActivityPoller(functools.partial(background_read, 'activities', poller_client),
                                             interval=query_interval, clock=clock,
                                             on_exit=functools.partial(close_session, session),
                                             on_error=reader_failure('activities'),
                                             name='activities-reader')
            activity_poller.start()
            reader_last_error.pop('activities', None)
            update_reader_policy('activities', activity_poller)

        def sync_history_poller() -> None:
            """Keep one history owner alive while authenticated (login/T-9/receipt events)."""
            nonlocal history_poller, history_client, history_keepalive_delay
            if not background_poller or check_only or not authenticated:
                stop_history_poller()
                return
            if reader_draining('history'):
                return
            if history_poller is not None and history_poller.running:
                return
            if history_poller is not None:
                stop_history_poller()
            if history_client is None:
                if preparation is not None and captcha_client is None:
                    return
                history_client = background_client('history')
            query = getattr(history_client, 'mine', None)
            if query is None:
                stop_history_poller()
                return
            session = getattr(history_client, 'session', None)
            history_keepalive_delay = keepalive_delay()
            history_poller = new_history_poller(functools.partial(background_read, 'history', history_client),
                                                interval=None,
                                                clock=clock,
                                                on_exit=functools.partial(close_session, session),
                                                on_error=reader_failure('history'),
                                                keepalive=functools.partial(history_keepalive, history_client),
                                                keepalive_interval=history_keepalive_interval)
            history_poller.start()
            reader_last_error.pop('history', None)

        def update_reader_policy(reader: str, poller: ActivityPoller) -> None:
            policy = read_policy(known_openings, clock())
            old = reader_policies.get(reader)
            reader_policies[reader] = policy
            reschedule = getattr(poller, 'reschedule', None)
            if reader == 'activities' and old is not None and old != policy:
                if reschedule is not None:
                    reschedule()
                if history_poller is not None:
                    hist_reschedule = getattr(history_poller, 'reschedule', None)
                    if callable(hist_reschedule):
                        hist_reschedule()
                if captcha_supply is not None:
                    captcha_supply.reschedule()

        def query_interval() -> float:
            return scan_delay([], clock(), 0, SCAN_INTERVAL, known_openings)[0]

        def list_snapshot(*, for_scan: bool) -> tuple[Snapshot | None, int]:
            """The latest successful list snapshot; failures never publish an error snapshot."""
            poller = activity_poller
            if poller is None:
                return None, 0
            reader = getattr(poller, 'snapshot_for_scan' if for_scan else 'snapshot_with_version', None)
            if reader is None:
                return poller.snapshot(), getattr(poller, 'polls', 0)
            result = reader()
            version = getattr(poller, 'polls', 0)
            if isinstance(result, tuple) and len(result) == 2:
                snapshot, polled = result
                return (snapshot if isinstance(snapshot, Snapshot) else None,
                        polled if type(polled) is int else version)
            return (result if isinstance(result, Snapshot) else None), version

        def list_rows() -> tuple[list[dict[str, Any]], float, str, float, float, float]:
            """Consume the latest successful owner snapshot, regardless of its age.

            Returns ``(rows, query_seconds, source, snapshot_age, fetch_seconds, data_age)``:
            snapshot age counts from the poller response, fetch seconds is the query duration and
            data age counts from the request start, which is what a candidate's staleness means.
            """
            nonlocal last_rows_started, rows_snapshot_at
            poller = activity_poller
            snapshot, version = list_snapshot(for_scan=True)
            if poller is not None and snapshot is not None:
                notice_activity_publication(version)
                started = getattr(snapshot, 'started', 0.0) or snapshot.at
                last_rows_started = started
                rows_snapshot_at = snapshot.at
                return (list(snapshot.rows), 0.0, 'poller', max(0.0, clock() - snapshot.at),
                        getattr(snapshot, 'seconds', 0.0) or 0.0, max(0.0, clock() - started))
            if background_poller:
                # A time-driven reader has not published a snapshot yet; wait for its next
                # cycle instead of issuing a main-thread query or retrying inside this round.
                raise QueryInFlight
            started = clock()
            rows = client.activities()  # synchronous adapter for isolated/offline callers
            duration = max(0, clock() - started)
            last_rows_started = started
            rows_snapshot_at = clock()
            return rows, duration, 'query', 0.0, duration, duration

        def notice_activity_publication(version: int) -> None:
            nonlocal activity_publication
            publication = (activity_poller, version)
            if publication != activity_publication:
                activity_publication = publication
                reader_recovered('activities')

        def newer_poller_rows() -> tuple[
                list[dict[str, Any]], str, float, float, float, float, float] | None:
            """Use a newer published result when the owner has replaced the rows in hand."""
            snapshot, version = list_snapshot(for_scan=True)
            if snapshot is None:
                return None
            notice_activity_publication(version)
            age = clock() - snapshot.at
            if snapshot.at <= rows_snapshot_at:
                return None
            started = getattr(snapshot, 'started', 0.0) or snapshot.at
            return (list(snapshot.rows), 'poller', max(0.0, age),
                    getattr(snapshot, 'seconds', 0.0) or 0.0,
                    max(0.0, clock() - started), snapshot.at, started)

        # The captcha owner rotates codes on its own schedule. It uses its own
        # session/connection pool, so fetching or refreshing a code never occupies the main
        # session that submits or checks a reservation.
        prefetched_code: str | None = None
        prefetched_used = False
        prefetched_at = 0.0
        prefetched_seconds = 0.0
        prefetched_ocr_seconds = 0.0
        prefetch_opening = 0.0
        prefetch_attempts: dict[float, int] = {}
        prefetch_skipped: set[float] = set()
        managed_captcha = background_poller and isinstance(client.session, requests.Session)

        def captcha_session() -> Client:
            """Owner of the captcha connection: an independent session sharing login cookies.

            The offline/constructed adapters pass a fake session object, which cannot be cloned
            over HTTP; keep their deterministic single-threaded behaviour.
            """
            nonlocal captcha_client
            if not background_poller or not isinstance(getattr(client, 'session', None), requests.Session):
                return client
            if captcha_client is None:
                captcha_client = client.clone_readonly()
                captcha_client.request_role = 'captcha'
            return captcha_client

        def close_captcha_session() -> None:
            nonlocal captcha_client
            if captcha_client is not None:
                close_session(getattr(captcha_client, 'session', None))
                captcha_client = None

        def captcha_fetch(budget: float, *, owner: Client | None = None,
                          recognizer: Callable[[bytes], str] | None = None) -> Callable[[], PreparedCaptcha]:
            nonlocal recognize
            if recognizer is None:
                if recognize is None:
                    recognize = load_recognizer()
                recognizer = recognize
            read_code = recognizer
            captcha_owner = owner if owner is not None else captcha_session()
            def fetch() -> PreparedCaptcha:
                if budget <= 0:
                    raise RemoteError('network_timeout')
                saved_timeout = captcha_owner.timeout
                captcha_owner.timeout = budget
                try:
                    started = clock()
                    binary = captcha_owner.captcha()
                    fetched_at = clock()
                    seconds = max(0.0, fetched_at - started)
                    ocr_started = clock()
                    try:
                        code = read_code(binary).strip()
                    except Exception:
                        raise RemoteError('ocr_failed') from None
                    if not valid_captcha(code):
                        raise RemoteError('ocr_invalid')
                    ready_at = clock()
                    return PreparedCaptcha(code, ready_at, seconds,
                        max(0.0, ready_at - ocr_started), captcha_owner.last_connect_seconds)
                finally:
                    captcha_owner.timeout = saved_timeout
            return fetch

        def stop_captcha_supply() -> None:
            nonlocal captcha_supply
            if captcha_supply is not None:
                captcha_supply.stop()
                retired_captcha_supplies.append(captcha_supply)
                captcha_supply = None

        def captcha_event(event: str, *, force: bool = False) -> None:
            """Record one captcha supply event; an exhausted supply is retried only on one."""
            diagnostic('captcha_event', trigger=event)
            if captcha_supply is not None:
                if force:
                    captcha_supply.request_refresh(force=True)
                else:
                    captcha_supply.request_refresh()
                    captcha_supply.reschedule()

        def start_captcha_supply(opening_at: float | None = None, *, prefetch: bool = False) -> None:
            nonlocal captcha_supply
            if captcha_supply is not None:
                return
            owner = background_client('captcha')
            recognizer = recognize
            first = True
            failure: str | None = None
            if opening_at is not None:
                diagnostic('captcha_prefetch_started', attempt=1,
                           lead_seconds=round(opening_at - clock(), 3))

            def keepalive(stopped: Event) -> None:
                if stopped.is_set():
                    return
                owner.timeout = REQUEST_TIMEOUT
                started = clock()
                try:
                    # Keep the shared ehall.seu.edu.cn connection pool alive without hitting
                    # vcode.do, because HEAD vcode.do overwrites the server-side session captcha.
                    owner.business('queryActivityList.do', method='HEAD')
                except (AuthenticationExpired, AuthenticationRejected) as exc:
                    reader_failure('captcha')(exc)
                    raise
                except RemoteError as exc:
                    diagnostic('captcha_session_keepalive_failed', reason=str(exc),
                               seconds=round(max(0.0, clock() - started), 3))
                    reader_failure('captcha')(exc)
                    raise
                else:
                    reader_recovered_async('captcha')
                    diagnostic('captcha_session_kept_alive',
                               seconds=round(max(0.0, clock() - started), 3),
                               connect_seconds=owner.last_connect_seconds)

            def fetch(stopped: Event) -> PreparedCaptcha | None:
                nonlocal recognizer, first, failure, pending_prefetch_opening
                if stopped.is_set():
                    return None
                try:
                    if recognizer is None:
                        try:
                            recognizer = load_recognizer()
                        except Exception:
                            raise RemoteError('ocr_failed') from None
                    result = captcha_fetch(CAPTCHA_PREFETCH_TIMEOUT, owner=owner, recognizer=recognizer)()
                except (AuthenticationExpired, AuthenticationRejected, BusinessRejected) as exc:
                    reader_failure('captcha')(exc)
                    raise
                except RemoteError as exc:
                    if failure != str(exc):
                        failure = str(exc)
                        diagnostic('captcha_error', reason=failure)
                        reader_failure('captcha')(exc)
                    return None
                failure = None
                reader_recovered_async('captcha')
                target_opening = pending_prefetch_opening if pending_prefetch_opening is not None else (
                    opening_at if first else None)
                if target_opening is not None and result.at < target_opening:
                    pending_prefetch_opening = None
                    diagnostic('captcha_prefetched',
                               seconds=round(result.seconds, 3),
                               ocr_seconds=round(result.ocr_seconds, 3),
                               lead_seconds=round(target_opening - result.at, 3),
                               connect_seconds=result.connect_seconds)
                    result = replace(result, source='prefetch')
                else:
                    if target_opening is not None and result.at >= target_opening:
                        pending_prefetch_opening = None
                    if not first:
                        diagnostic('captcha_refilled', seconds=round(result.seconds, 3),
                                   ocr_seconds=round(result.ocr_seconds, 3),
                                   connect_seconds=result.connect_seconds)
                first = False
                return result

            captcha_supply = CaptchaSupply(fetch, clock=clock, refresh_interval=CAPTCHA_REFRESH_INTERVAL,
                                           on_update=None,
                                           on_exit=functools.partial(close_session, owner.session),
                                           mode=captcha_mode, keepalive=keepalive,
                                           keepalive_interval=keepalive_delay)

        def valid_captcha(code: str) -> bool:
            return bool(code) and code.isascii() and code.isalnum() and len(code) <= 16

        def dispatch_captcha(fetch: Callable[[], PreparedCaptcha], *, source: str) -> None:
            nonlocal captcha_worker, preparation, preparation_source, prefetched_code
            nonlocal prefetched_used
            if captcha_worker is None:
                captcha_worker = CaptchaWorker(lambda: None)
            captcha_worker.submit(fetch, generation=authentication_generation)
            prefetched_code = None
            prefetched_used = False
            preparation, preparation_source = captcha_worker, source
            diagnostic('captcha_job_started', source=source, job=captcha_worker.number,
                       generation=authentication_generation)

        def fresh_captcha(budget: float) -> PreparedCaptcha:
            nonlocal preparation
            if not background_poller:
                return captcha_fetch(budget)()
            if preparation is None:
                dispatch_captcha(captcha_fetch(budget), source='fresh')
            assert preparation is not None
            if not preparation.ready:
                raise QueryInFlight
            completed, preparation = preparation, None
            return completed.result()

        def collect_preparation(*, discard: bool = False) -> None:
            nonlocal preparation
            if preparation is None or not preparation.ready:
                return
            completed, preparation = preparation, None
            source = preparation_source
            attempt = prefetch_attempts.get(prefetch_opening, 0) or None
            if discard or completed.generation != authentication_generation:
                close_captcha_session()
                discard = True
            if source != 'prefetch' and not discard:
                preparation = completed
                return
            failed_event = 'captcha_prefetch_failed' if source == 'prefetch' else 'captcha_job_discarded'
            try:
                result = completed.result()
                if discard:
                    diagnostic('captcha_job_discarded', source=source,
                               job=completed.number, generation=completed.generation)
                else:
                    accept_preparation(result, prefetch_opening)
            except (RemoteError, ValueError) as exc:
                diagnostic(failed_event, reason=type(exc).__name__, attempt=attempt)
            except Exception as exc:
                diagnostic(failed_event, reason=type(exc).__name__, attempt=attempt)

        def accept_preparation(result: PreparedCaptcha, opening_at: float) -> None:
            nonlocal prefetched_code, prefetched_at, prefetched_seconds, prefetched_ocr_seconds
            nonlocal prefetched_used
            prefetched_code, prefetched_at = result.code, result.at
            prefetched_used = False
            prefetched_seconds, prefetched_ocr_seconds = result.seconds, result.ocr_seconds
            diagnostic('captcha_prefetched', seconds=round(result.seconds, 3),
                ocr_seconds=round(result.ocr_seconds, 3), lead_seconds=round(opening_at-result.at, 3),
                connect_seconds=round(result.connect_seconds, 3) if result.connect_seconds is not None else None)

        def captcha_ready() -> bool:
            return prefetched_code is not None and not prefetched_used

        def prepare_opening(start: float | None) -> float | None:
            """Fetch a captcha when fast opening starts; return a wake time when still ahead.

            The local cache keeps an unused code for the next candidate.
            """
            nonlocal prefetch_opening, pending_prefetch_opening
            if start is None:
                return None
            now = clock()
            fast_start = start - FAST_OPENING_LEAD_SECONDS
            wake = fast_start if now < fast_start else None
            if managed_captcha:
                if settings.captcha_prefetch and fast_start <= now < start and captcha_supply is None:
                    pending_prefetch_opening = start
                    start_captcha_supply(start)
                return wake if settings.captcha_prefetch and captcha_supply is None else None
            if preparation is not None:
                return wake
            if not (fast_start <= now < start):
                return wake
            if captcha_ready():
                return wake
            if not settings.captcha_prefetch:
                return wake
            if recognize is None:
                if start not in prefetch_skipped:
                    prefetch_skipped.add(start)
                    diagnostic('captcha_prefetch_skipped', reason='no_recognizer')
                return wake
            if prefetch_attempts.get(start, 0) >= CAPTCHA_PREFETCH_ATTEMPTS:
                return wake
            prefetch_opening = start
            prefetch_attempts[start] = prefetch_attempts.get(start, 0) + 1
            attempt = prefetch_attempts[start]
            fetch = captcha_fetch(CAPTCHA_PREFETCH_TIMEOUT)
            if background_poller:
                dispatch_captcha(fetch, source='prefetch')
                diagnostic('captcha_prefetch_started', attempt=attempt,
                           lead_seconds=round(start - now, 3))
            else:
                # Direct adapter: deterministic single-threaded fetch.
                try:
                    accept_preparation(fetch(), start)
                except (RemoteError, ValueError) as exc:
                    if isinstance(exc, AuthenticationExpired):
                        raise
                    diagnostic('captcha_prefetch_failed', reason=type(exc).__name__,
                               attempt=attempt)
                except Exception as exc:
                    diagnostic('captcha_prefetch_failed', reason=type(exc).__name__,
                               attempt=attempt)
            return wake

        def keep_main_alive() -> None:
            """Periodic HEAD keepalive on the main session in [T-30m, T-30s) (time-driven, 1 attempt)."""
            if not settings.prewarm or not background_poller or (preparation is not None and captcha_client is None):
                return
            started = clock()
            if not keepalive_active(started):
                return
            if main_keepalive_started is not None and started - main_keepalive_started < main_keepalive_delay:
                return
            mark_main_alive(started)
            saved_timeout = client.timeout
            client.timeout = REQUEST_TIMEOUT
            try:
                client.business('queryActivityList.do', method='HEAD')
            except (AuthenticationExpired, AuthenticationRejected):
                raise
            except RemoteError as exc:
                if str(exc) == 'unexpected_origin':
                    raise
                diagnostic('main_session_keepalive_failed', reason=str(exc),
                           seconds=round(max(0.0, clock() - started), 3))
            else:
                diagnostic('main_session_kept_alive',
                           seconds=round(max(0.0, clock() - started), 3),
                           connect_seconds=client.last_connect_seconds)
            finally:
                client.timeout = saved_timeout

        def warm_main_session(start: float) -> None:
            """One HEAD preparation event, bounded by three attempts and the opening time."""
            saved_timeout = client.timeout
            try:
                for attempt in range(1, EVENT_ATTEMPTS + 1):
                    note_opening_events(clock())
                    budget = min(MAIN_SESSION_WARM_TIMEOUT, start - clock())
                    if budget <= 0:
                        return
                    client.timeout = budget
                    started = clock()
                    try:
                        client.business('queryActivityList.do', method='HEAD')
                    except (AuthenticationExpired, AuthenticationRejected):
                        raise
                    except RemoteError as exc:
                        if str(exc) == 'unexpected_origin':
                            raise
                        diagnostic('main_session_warm_failed', reason=str(exc), attempt=attempt,
                                   seconds=round(max(0.0, clock() - started), 3))
                    else:
                        mark_main_alive(clock())
                        diagnostic('main_session_warmed', attempt=attempt,
                                   seconds=round(max(0.0, clock() - started), 3),
                                   connect_seconds=client.last_connect_seconds)
                        return
                    finally:
                        note_opening_events(clock())
            finally:
                client.timeout = saved_timeout

        def schedule_opening() -> float | None:
            keep_main_alive()
            now = clock()
            note_opening_events(now)
            start = next_opening(now)
            wake = prepare_opening(start)
            if (settings.prewarm and background_poller and start is not None
                    and main_keepalive_started is not None
                    and keepalive_active(now)):
                next_keepalive = main_keepalive_started + main_keepalive_delay
                if next_keepalive < start - KEEPALIVE_STOP_LEAD_SECONDS:
                    wake = next_keepalive if wake is None else min(wake, next_keepalive)
            if (settings.prewarm and background_poller and start is not None
                    and start - FAST_OPENING_LEAD_SECONDS <= now < start
                    and start in prewarmed_openings
                    and start not in main_warmed_openings
                    and (preparation is None or captcha_client is not None)):
                main_warmed_openings.add(start)
                warm_main_session(start)
            return wake

        def invalidate_authentication() -> None:
            nonlocal authenticated, history, mine_at, prefetched_code, prefetched_used, candidates_seen
            nonlocal main_keepalive_started, pending_prefetch_opening
            authenticated = False
            history = None
            mine_at = 0.0
            prefetched_code = None
            prefetched_used = False
            candidates_seen = False
            main_keepalive_started = None
            pending_prefetch_opening = None
            stop_captcha_supply()
            stop_poller()
            stop_history_poller()
            prewarmed_openings.clear()
            main_warmed_openings.clear()

        previous_selection = task.data.get('selection')
        details: list[dict[str, Any]] = (previous_selection.get('activities', [])
                                         if isinstance(previous_selection, dict) else [])
        known_targets = merge_openings({}, details, clock())
        known_openings = sorted(set(opening_windows(list(known_targets.values()))))[:128]

        def remember_openings(selection: list[dict[str, Any]]) -> None:
            nonlocal known_targets, known_openings
            previous_openings = known_openings
            known_targets = merge_openings(known_targets, selection, clock())
            known_openings = sorted(set(opening_windows(list(known_targets.values()))))[:128]
            if known_openings != previous_openings:
                if history_poller is not None:
                    hist_reschedule = getattr(history_poller, 'reschedule', None)
                    if callable(hist_reschedule):
                        hist_reschedule()
                if captcha_supply is not None:
                    captcha_supply.reschedule()

        while True:
            wake_at: float | None = None
            try:
                scan_started = clock()
                work_updated.clear()
                check_stopped()
                # Reader-thread failures are merged here, on the main thread, before any decision.
                drain_reader_events()
                flush_mail()
                if captcha_supply is not None and captcha_supply.error is not None:
                    raise captcha_supply.error
                collect_preparation(discard=not authenticated)
                now = clock()
                known_openings = [window for window in known_openings if window[1] >= now - 1]
                opening_scan = opening_intervals(known_openings, now) is not None
                if preparation is None or captcha_client is not None:
                    client.timeout = OPENING_QUERY_TIMEOUT if opening_scan else 10
                activities_source = 'poller'
                # Only the main thread establishes authentication; a reader only hints that its
                # own session expired. Its error never changes the scan's control flow.
                reader_auth_expired = (activity_poller is not None
                                       and getattr(activity_poller, 'auth_expired', False))
                if reader_auth_expired and authenticated:
                    invalidate_authentication()
                    log_run('notice', '活动列表线程发现登录过期，重新认证')
                if authenticated:
                    note_opening_events(clock())
                sync_poller()
                sync_history_poller()
                if not authenticated:
                    if preparation is not None and captcha_client is None:
                        raise QueryInFlight
                    health(phase='authentication', next_check_at=0)
                    client.authenticate()
                    authenticated = True
                    authentication_generation += 1
                    # Cookies may have changed during login; the next captcha fetch clones the
                    # fresh session instead of reusing a stale one.
                    if preparation is None:
                        close_captcha_session()
                    clear_alert('authentication_required')
                    record('authentication_succeeded')
                    log_run('auth', '认证成功', outcome='success')
                    captcha_event('authentication')
                    if recognize is None and not managed_captcha:
                        try:
                            recognize = load_recognizer()
                        except Exception as exc:
                            # Degrade to the lazy load at the first candidate; the run fails
                            # there only if OCR is genuinely unusable.
                            diagnostic('ocr_unavailable', reason=type(exc).__name__)
                    # Restarting both owners is the login refresh event; their start is an
                    # immediate query, so no explicit refresh request is needed.
                    stop_poller()
                    sync_poller()
                    stop_history_poller()
                    sync_history_poller()
                    if managed_captcha and settings.captcha_prefetch:
                        start_captcha_supply(prefetch=True)
                note_opening_events(clock())
                if background_poller:
                    wake_at = schedule_opening()
                mine_seconds = 0.0
                refresh_mine = False
                background_history = history_poller.snapshot() if history_poller is not None else None
                if (background_poller and background_history is not None
                        and background_history.at > mine_at):
                    accept_background_history(background_history)
                health(phase='activities')
                try:
                    rows, activities_seconds, activities_source, rows_age, rows_fetch_seconds, \
                        rows_data_age = list_rows()
                except (QueryInFlight, RemoteError) as exc:
                    if background_poller and history is not None and not isinstance(
                            exc, (AuthenticationExpired, AuthenticationRejected)):
                        prepare_opening(next_opening(clock()))
                    raise
                rows_fetched_at = clock()
                publish_activities(rows, rows_snapshot_at or clock())
                # Start the list reader before the history step: if resolving history takes
                # seconds, the scan can then consume a newer list snapshot instead of submitting
                # a candidate from the pre-wait rows.
                if opening_scan:
                    sync_poller()
                if history is None:
                    health(phase='my_activities', next_check_at=0,
                           activity_count=None, candidate_count=None)
                    mine_started = clock()
                    if background_poller:
                        # Opening preparation only needs the activity list; conflict checks need history.
                        now = clock()
                        possible, opening_details = select_candidates(rows, settings,
                                                                      progress([], now), [], now)
                        remember_openings(opening_details)
                        sync_poller()
                        sync_history_poller()
                        note_opening_events(clock())
                        if possible and managed_captcha:
                            start_captcha_supply()
                        wake_at = schedule_opening()
                        raise QueryInFlight
                    history = query_mine()
                    if not background_poller:
                        mine_at = clock()
                        mine_seconds = max(0, clock() - mine_started)
                    reader_recovered('history')
                assert history is not None
                if conflicting_records(history):
                    # Conflicting rows cannot be used for selection or progress.
                    raise ValueError('attendance_record_conflict')
                current = progress(progress_rows(history, task.data.get('confirmed_reservations'), clock()),
                                   clock())
                latest_progress = current
                snapshot['progress'] = dict(reserved=dict(current.reserved), total=current.total,
                                            missing=sorted(current.missing), complete=current.complete,
                                            at=mine_at)
                if current.complete:
                    # Reference only: reaching the target never stops new reservations.
                    report_goal_once()
                if task.data['status'] == 'done':
                    # Old state files may still carry the removed terminal status; keep running.
                    task.data.update(status='scanning', activity='')
                    task.save()
                if clock() - rows_fetched_at > HISTORY_LIST_REFRESH_AFTER:
                    # Resolving history may have taken seconds; do not submit a candidate that the
                    # newer background list snapshot has already shown as full or superseded.
                    fresher = newer_poller_rows()
                    if fresher is not None:
                        (rows, activities_source, rows_age, rows_fetch_seconds, rows_data_age,
                         rows_snapshot_at, last_rows_started) = fresher
                        activities_seconds = 0.0
                        publish_activities(rows, rows_snapshot_at)
                candidates, details = select_candidates(rows, settings, current,
                    progress_rows(history, task.data.get('confirmed_reservations'), clock()),
                    clock())
                query_recovered()
                if not candidates:
                    # No submission step can be attempted in this scan; do not keep an old
                    # captcha/submit failure timer alive while only list queries run.
                    step_recovered()
                remember_openings(details)
                note_opening_events(clock())
                opening_scan = opening_intervals(known_openings, clock()) is not None
                if preparation is None:
                    client.timeout = submission_timeout()
                sync_poller()
                sync_history_poller()
                previous_selection = task.data.get('selection')
                if (not isinstance(previous_selection, dict)
                        or previous_selection.get('activities') != details):
                    diagnostic('selection_changed', activities=details)
                task.data['selection'] = dict(updated_at=clock(), activities=details)
                health(last_query_at=clock(), failure_count=0, activity_count=len(rows),
                       candidate_count=len(candidates), phase='captcha' if candidates else 'waiting')
                wake_at = None
                if not candidates:
                    wake_at = schedule_opening()
                    candidates_seen = False
                else:
                    if not candidates_seen:
                        # First appearance of a candidate is a captcha event.
                        candidates_seen = True
                        captcha_event('first_candidate')
                        log_run('notice', '发现可预约活动')
                    if managed_captcha:
                        # An already-open window may be discovered after its prefetch deadline.
                        start_captcha_supply()
                prefetch_ready = False
                if prefetched_code is not None and not prefetched_used:
                    prefetch_ready = True
                if candidates:
                    lecture = candidates[0]
                    supply = captcha_supply
                    captcha_source = 'fresh'
                    attempt_prefetch_age: float | None = None
                    if managed_captcha:
                        assert supply is not None
                        managed_code = supply.peek()
                        if managed_code is None:
                            if supply.failed_since is not None:
                                step_failed(supply.failed_since)
                            raise QueryInFlight
                        if not supply.take(managed_code):
                            raise QueryInFlight
                        result = managed_code
                        captcha_source = result.source
                    elif prefetch_ready and prefetched_code is not None:
                        result = PreparedCaptcha(prefetched_code, prefetched_at,
                            prefetched_seconds, prefetched_ocr_seconds, None, 'prefetch')
                        prefetched_used = True
                        prefetched_code = None
                        captcha_source = 'prefetch'
                    else:
                        try:
                            result = fresh_captcha(float(client.timeout))
                        except RemoteError:
                            step_failed(clock())
                            raise
                    code = result.code
                    if captcha_source == 'prefetch':
                        attempt_prefetch_age = clock() - result.at
                    task.data['activity'] = lecture.wid
                    set_health(phase='submitting')
                    persist_started = clock()
                    task.save()
                    submission_started = clock()
                    diagnostic('submission_started', wid=lecture.wid, attempt=1,
                               captcha_seconds=round(result.seconds, 3),
                               ocr_seconds=round(result.ocr_seconds, 3),
                               captcha_source=captcha_source, prefetch_age=attempt_prefetch_age,
                               captcha_connect_seconds=result.connect_seconds,
                               rows_age=round(rows_age, 3), rows_data_age=round(rows_data_age, 3),
                               yyrs=lecture.taken, hdzrs=lecture.capacity, remaining=lecture.remaining,
                               precommit_save_seconds=max(0, submission_started - persist_started))
                    code_unsent = False
                    try:
                        reply = client.submit(lecture.wid, code)
                    except RemoteError as exc:
                        task.data.update(status='scanning', activity='')
                        step_failed(clock())
                        task.save()
                        diagnostic('submission_error', wid=lecture.wid, reason=str(exc),
                                   http_status=exc.http_status, request_not_sent=exc.request_not_sent,
                                   duration_seconds=max(0, clock() - submission_started))
                        health(last_error=str(exc), last_error_at=clock())
                        log_run('request_error', str(exc), endpoint='addReservation.do',
                                http_status=exc.http_status,
                                request_not_sent=exc.request_not_sent)
                        if isinstance(exc, (AuthenticationExpired, AuthenticationRejected)):
                            raise
                        if str(exc) == 'unexpected_origin':
                            raise
                        if exc.request_not_sent:
                            code_unsent = True
                    else:
                        mark_main_alive(clock())
                        step_recovered()
                        success = (type(reply.get('code')) in (int, float, str)
                                   and reply['code'] in (0, '0')
                                   and type(reply.get('datas')) in (int, float, str)
                                   and reply['datas'] in (1, '1'))
                        message = public_message(reply, code)
                        captcha_wrong = (isinstance(reply.get('msg'), str) and '验证码' in reply['msg']
                            and any(word in reply['msg'] for word in
                                    ('错误', '不正确', '失效', '过期', '无效', '有误')))
                        not_started = (isinstance(reply.get('msg'), str)
                            and any(word in reply['msg'] for word in
                                    ('未开始', '尚未开始', '未开放', '不在预约', '未到预约时间', '预约时间未到')))
                        outcome = ('success' if success else 'captcha_wrong' if captcha_wrong
                                   else 'not_started' if not_started else 'rejected')
                        log_run('submission', message or ('预约成功' if success else '学校未返回消息'),
                                endpoint='addReservation.do', http_status=200, outcome=outcome)
                        if success:
                            record_success(task.data, lecture)
                            publish_success(lecture)
                            latest_progress = progress(progress_rows(history or [],
                                task.data.get('confirmed_reservations'), clock()), clock())
                            snapshot['progress'] = dict(reserved=dict(latest_progress.reserved),
                                 total=latest_progress.total, missing=sorted(latest_progress.missing),
                                 complete=latest_progress.complete, at=clock())
                        else:
                            task.data.update(status='scanning', activity='')
                        task.save()
                        diagnostic('submission_reply', wid=lecture.wid,
                                   outcome=outcome,
                                   code=reply.get('code') if type(reply.get('code')) is int else None,
                                   captcha_source=captcha_source,
                                   connect_seconds=(round(client.last_connect_seconds, 3)
                                                    if client.last_connect_seconds is not None else None),
                                   http_status=200, duration_seconds=max(0, clock() - submission_started))
                        if success:
                            emit_success(lecture.wid, 'submission_reply', lecture=lecture)
                            if latest_progress is not None and latest_progress.complete:
                                report_goal_once()
                            known_targets = {key: value for key, value in known_targets.items()
                                             if key != lecture.wid}
                            known_openings = sorted(set(opening_windows(list(known_targets.values()))))[:128]
                            if not any(item.get('reason') == 'candidate' for item in known_targets.values()):
                                candidates_seen = False
                        elif captcha_wrong and captcha_source == 'prefetch':
                            diagnostic('captcha_prefetch_rejected', attempt=1)
                    finally:
                        if supply is not None:
                            if code_unsent:
                                supply.release(result)
                            else:
                                captcha_event('code_used')
                                supply.used()
                        elif code_unsent and captcha_source == 'prefetch':
                            prefetched_code = code
                            prefetched_used = False
                clear_alert('task_failed')
                elapsed = max(0, clock() - scan_started)
                delay, fast = scan_delay(details, clock(), elapsed, SCAN_INTERVAL,
                                         known_openings)
                if (fast != opening_scan or fast or not last_timing_at
                        or clock() - last_timing_at >= 300):
                    poller = activity_poller
                    diagnostic('scan_timing', mode='opening' if fast else 'normal',
                               duration_seconds=elapsed, wait_seconds=delay,
                               history_reused=not refresh_mine,
                               mine_seconds=mine_seconds, activities_seconds=activities_seconds,
                               rows_source=activities_source, rows_age=round(rows_age, 3),
                               rows_fetch_seconds=round(rows_fetch_seconds, 3),
                               rows_data_age=round(rows_data_age, 3),
                               main_requests=client.requests_made,
                               poller_polls=getattr(poller, 'polls', 0))
                    last_timing_at = clock()
                opening_scan = fast
                if not fast:
                    flush_mail()
                health(phase='waiting', next_check_at=clock() + delay, failure_count=0)
                query_recovered()
                pause_for_update(delay, wake_at=wake_at)
            except AuthenticationRejected:
                raise
            except QueryInFlight:
                delay = reader_wait_seconds()
                if (authenticated and background_poller
                        and (history is None or activity_poller is None
                             or activity_poller.snapshot() is None)):
                    delay = min(delay, random.uniform(*INITIAL_SNAPSHOT_WAIT_BOUNDS))
                health(phase='waiting',
                       next_check_at=clock() + delay)
                pause_for_update(delay, wake_at=wake_at)
            except AuthenticationExpired:
                invalidate_authentication()
                query_failed(scan_started)
                health(last_error='authentication_expired', last_error_at=clock(), failure_count=0)
                log_run('notice', '登录已过期，下一轮重新认证')
            except (RemoteError, ValueError) as exc:
                if isinstance(exc, RemoteError) and str(exc) == 'unexpected_origin':
                    raise
                if not background_poller and isinstance(exc, ValueError):
                    # The direct adapter has no reader to validate history before use.
                    history = None
                reason = str(exc)
                safe_reason = reason if isinstance(exc, RemoteError) or reason in (
                    'attendance_record_conflict',) else 'invalid_activity_data'
                # A repeated failure must not write an event/run-log line on every round.
                now = clock()
                if (last_recorded_error is None or last_recorded_error[0] != safe_reason
                        or now - last_recorded_error[1] >= 1.0):
                    last_recorded_error = (safe_reason, now)
                    record(safe_reason)
                    log_run('request_error', safe_reason,
                            http_status=(exc.http_status if isinstance(exc, RemoteError) else None),
                            request_not_sent=(exc.request_not_sent
                                              if isinstance(exc, RemoteError) else False))
                query_failed(scan_started)
                opening_scan = opening_intervals(known_openings, clock()) is not None
                if not authenticated:
                    health(phase='authentication', last_error=safe_reason, last_error_at=now,
                           failure_count=0, next_check_at=0)
                    # Retry authentication on the normal round cadence, never in a tight loop.
                    pause_for_update(reader_wait_seconds())
                    continue
                if reason == 'activity_schema_unknown' and activity_poller is not None:
                    activity_poller.request_refresh()
                delay = reader_wait_seconds()
                health(last_error=safe_reason, last_error_at=clock(), failure_count=0,
                       phase='waiting',
                       next_check_at=clock() + delay)
                pause_for_update(delay, wake_at=wake_at)
                continue
    except (KeyboardInterrupt, EOFError):
        log_run('notice', '任务已停止')
        return 130
    except (AuthenticationRejected, RemoteError, ValueError, OSError) as exc:
        final_phase = 'failed'
        health(last_error=str(exc) if isinstance(exc, RemoteError) else 'configuration_or_state_invalid',
               last_error_at=clock())
        failure_details = ''
        if check_only:
            reason = str(exc) if isinstance(exc, RemoteError) else type(exc).__name__
            failure_details = f' stage={stage} reason={reason}'
            if isinstance(exc, RemoteError) and exc.http_status is not None:
                failure_details += f' http_status={exc.http_status}'
            if isinstance(exc, RemoteError) and exc.host is not None:
                failure_details += f' host={exc.host}'
            if isinstance(exc, RemoteError) and exc.tls_reason is not None:
                failure_details += f' tls_reason={exc.tls_reason}'
            if isinstance(exc, RemoteError) and exc.proxy_used is not None:
                failure_details += f' proxy_used={str(exc.proxy_used).lower()}'
        if check_only:
            print('event=task_failed' + failure_details, flush=True)
        elif isinstance(exc, AuthenticationRejected):
            # The client normally emitted authentication_rejected before raising. Emit again only
            # when this process has not announced it yet (for example the credentials-missing
            # path), so one rejection does not write a duplicate event line. A persisted alert
            # still dedupes the mail: emit records the event but returns before notifying.
            if 'authentication_rejected' not in announced_here:
                emit('authentication_rejected')
            log_run('auth', '认证被拒绝', outcome='failed')
        else:
            log_run('task',
                    str(exc) if isinstance(exc, RemoteError) else 'configuration_or_state_invalid',
                    outcome='failed',
                    http_status=(exc.http_status if isinstance(exc, RemoteError) else None),
                    request_not_sent=(exc.request_not_sent
                                      if isinstance(exc, RemoteError) else False))
            emit('task_failed')
        if not check_only:
            flush_mail()
        return 1
    except Exception:
        final_phase = 'failed'
        health(last_error='unexpected_failure', last_error_at=clock())
        if check_only:
            print('event=unexpected_failure', flush=True)
        else:
            log_run('task', 'unexpected_failure', outcome='failed')
            emit('unexpected_failure')
            flush_mail()
        return 1
    finally:
        stop_poller()
        stop_history_poller()
        if captcha_supply is not None:
            captcha_supply.stop()
            captcha_supply.join()
        for retired in retired_captcha_supplies:
            retired.join()
        if captcha_worker is not None:
            captcha_worker.close()
        if captcha_client is not None:
            close_session(captcha_client.session)
        if mail_worker is not None:
            if not mail_worker.close():
                record('notification_pending_on_exit')
            flush_mail()
        if task:
            health(phase='manual_required' if snapshot['phase'] == 'manual_required' and final_phase == 'stopped'
                   else final_phase, next_check_at=0)
            flush_health(force=True)
        try:
            local_logs.close()
        except OSError:
            print('event=local_log_failed', flush=True)
        finally:
            # Keep deletion/another writer excluded until persistent Windows log handles close.
            if task:
                task.close()
        if session is None and client is not None:
            client.session.close()

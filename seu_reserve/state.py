"""Atomic task checkpoint with a process lock."""

import hashlib
import errno
import json
import math
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .mail import mail_history


# A backup tool, antivirus scanner or another local reader may briefly hold task.json open on
# Windows; os.replace then fails with a sharing violation. Retry briefly instead of failing the
# checkpoint (and flooding the terminal with health_write_failed).
REPLACE_ATTEMPTS = 4
REPLACE_RETRY_SECONDS = 0.005

# Opt-in trusted-device fingerprint used with the school's SMS second factor. The value is a
# client-generated stable ID: it identifies this state directory to the school, is never sent
# anywhere else and is never logged.
FINGERPRINT_FILE = 'device-fingerprint'
FINGERPRINT_PATTERN = re.compile(r'[A-Za-z0-9_-]{8,128}')
# Opt-in trusted-device CAS cookies (TGT/JSESSIONID, ...). A browser keeps these across sessions,
# which is what lets the school skip the SMS second factor on a later login; the file is private
# and only the fixed cookie fields are stored (never headers, passwords or page content).
TRUST_COOKIES_FILE = 'trust-cookies.json'
TRUST_COOKIE_FIELDS = ('name', 'value', 'domain', 'path', 'secure', 'expires')


PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
_SENSITIVE_ROOT_FILES = (
    'config.json',
    'accounts.sqlite3',
    'accounts.sqlite3-wal',
    'accounts.sqlite3-shm',
    'accounts.sqlite3-journal',
    'manager.lock',
)
_SENSITIVE_ACCOUNT_FILES = (
    'task.json',
    'task.lock',
    FINGERPRINT_FILE,
    TRUST_COOKIES_FILE,
    'runner.log',
    'runner.log.prev',
    'diagnostics.jsonl',
    'diagnostics.jsonl.prev',
)


def is_unsafe_link(info: os.stat_result) -> bool:
    """Identify symlinks and Windows reparse points from an lstat result."""
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def tighten_private_dir(path: Path) -> None:
    """Tighten an existing app-owned directory to at most 0o700 on POSIX without following links."""
    if sys.platform == 'win32':
        return
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_DIRECTORY', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            return
        current = stat.S_IMODE(info.st_mode)
        if current & ~PRIVATE_DIR_MODE:
            os.fchmod(fd, current & PRIVATE_DIR_MODE)
    except OSError:
        pass
    finally:
        os.close(fd)


def tighten_private_file(path: Path) -> None:
    """Tighten an existing app-owned regular file to at most 0o600 on POSIX without following links."""
    if sys.platform == 'win32':
        return
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return
        current = stat.S_IMODE(info.st_mode)
        if current & ~PRIVATE_FILE_MODE:
            os.fchmod(fd, current & PRIVATE_FILE_MODE)
    except OSError:
        pass
    finally:
        os.close(fd)


def ensure_private_dir(path: Path) -> None:
    """Create an app-owned directory with 0o700 permissions on POSIX and tighten if overly broad."""
    path.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
    tighten_private_dir(path)


def tighten_data_dir_permissions(root: Path) -> None:
    """Tighten app-owned sensitive directories and files under ``root`` on macOS/Linux.

    Never follows symlinks and only touches known app-owned paths inside the data directory.
    """
    if sys.platform == 'win32':
        return
    try:
        root_info = root.lstat()
    except OSError:
        return
    if is_unsafe_link(root_info) or not stat.S_ISDIR(root_info.st_mode):
        return
    tighten_private_dir(root)
    for name in _SENSITIVE_ROOT_FILES:
        tighten_private_file(root / name)
    accounts_dir = root / 'accounts'
    try:
        accounts_info = accounts_dir.lstat()
    except OSError:
        return
    if is_unsafe_link(accounts_info) or not stat.S_ISDIR(accounts_info.st_mode):
        return
    tighten_private_dir(accounts_dir)
    try:
        children = list(accounts_dir.iterdir())
    except OSError:
        return
    for child in children:
        try:
            child_info = child.lstat()
        except OSError:
            continue
        if is_unsafe_link(child_info) or not stat.S_ISDIR(child_info.st_mode):
            continue
        tighten_private_dir(child)
        for name in _SENSITIVE_ACCOUNT_FILES:
            tighten_private_file(child / name)


def current_error_active(health: Mapping[str, Any]) -> bool:
    """Whether a health snapshot describes a current failure, not a recovered historical one.

    Newer snapshots carry ``last_error_active`` explicitly; older ones fall back to comparing the
    error and last-query timestamps so a preserved old error is not shown as the current one.
    """
    flag = health.get('last_error_active')
    if isinstance(flag, bool):
        return flag
    last_error_at = health.get('last_error_at')
    last_query_at = health.get('last_query_at')
    return (health.get('last_error') not in (None, 'none')
            and isinstance(last_error_at, (int, float))
            and isinstance(last_query_at, (int, float))
            and last_error_at > last_query_at)


def lock_file(fd: int) -> None:
    if sys.platform == 'win32':
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def task_running(directory: Path) -> bool:
    try:
        fd = open_nofollow(directory / 'task.lock', os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        try:
            lock_file(fd)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return True
            raise
        return False
    finally:
        os.close(fd)


def read_json(path: Path) -> Any:
    fd = open_nofollow(path, os.O_RDONLY)
    with os.fdopen(fd) as source:
        return json.load(source)


@contextmanager
def hold_checkpoint(directory: Path) -> Iterator[None]:
    """Hold the account checkpoint lock for a short critical section.

    Unlike ``Task`` this does not create ``task.json``; it only guarantees that no external
    process owns the checkpoint while the caller mutates the shared account configuration. Raises
    ``ValueError('state_in_use')`` when another process owns it.
    """
    ensure_private_dir(directory)
    fd = open_nofollow(directory / 'task.lock', os.O_CREAT | os.O_RDWR)
    try:
        try:
            lock_file(fd)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise ValueError('state_in_use') from None
            raise
        yield
    finally:
        os.close(fd)


def open_nofollow(path: Path, flags: int, mode: int = PRIVATE_FILE_MODE) -> int:
    if not hasattr(os, 'O_NOFOLLOW') and (path.is_symlink() or path.is_junction()):
        raise OSError('unsafe_state_file')
    fd = os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0), mode)
    try:
        # Windows has no O_NOFOLLOW; check the opened file before reading or writing.
        if not hasattr(os, 'O_NOFOLLOW'):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode)
                    or is_unsafe_link(info)
                    or not os.path.samestat(info, os.fstat(fd))):
                raise OSError('unsafe_state_file')
        return fd
    except BaseException:
        os.close(fd)
        raise


def replace_with_retry(source: str, target: Path) -> None:
    """Publish a same-directory replacement atomically, tolerating brief Windows reader locks."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt + 1 == REPLACE_ATTEMPTS:
                raise
            time.sleep(REPLACE_RETRY_SECONDS * (attempt + 1))


def load_or_create_device_fingerprint(directory: Path) -> str:
    """Stable, private device fingerprint for the opt-in SMS trusted-device flow.

    An existing valid value is reused so the school sees the same device across logins and
    restarts; a missing, unreadable or malformed value is replaced with a freshly generated
    ``stable_<hex>`` ID. The file is never removed by the program.
    I/O problems (unsafe symlink, permissions, read-only state dir) must never fail login, so the
    generated value is returned even when it could not be persisted.
    """
    path = directory / FINGERPRINT_FILE
    try:
        ensure_private_dir(directory)
    except OSError:
        return 'stable_' + secrets.token_hex(16)
    try:
        fd = open_nofollow(path, os.O_RDONLY)
        with os.fdopen(fd) as source:
            value = source.read().strip()
        if FINGERPRINT_PATTERN.fullmatch(value):
            return value
    except (OSError, UnicodeDecodeError):
        pass
    value = 'stable_' + secrets.token_hex(16)
    try:
        fd = open_nofollow(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        with os.fdopen(fd, 'w') as target:
            target.write(value)
    except OSError:
        pass
    return value


def _trust_cookie_record(item: Any) -> dict[str, Any] | None:
    """Normalize one stored cookie to the fixed schema; None when it is not valid.

    Only the fields the school login needs are kept. Values are private local state and are never
    logged; a malformed entry is dropped instead of failing the whole file.
    """
    if not isinstance(item, dict):
        return None
    name = item.get('name')
    value = item.get('value')
    domain = item.get('domain')
    path = item.get('path')
    secure = item.get('secure', False)
    expires = item.get('expires')
    if not (isinstance(name, str) and isinstance(value, str) and isinstance(domain, str)
            and isinstance(path, str) and name and domain):
        return None
    if type(secure) is not bool:
        return None
    if expires is not None and (type(expires) not in (int, float) or not math.isfinite(expires)):
        return None
    return dict(name=name, value=value, domain=domain, path=path, secure=secure,
                expires=float(expires) if expires is not None else None)


def save_trust_cookies(directory: Path, cookies: Iterable[dict], *, account: str = '') -> int:
    """Persist the school's CAS cookies atomically; never fails the login.

    A same-directory temp file is fsynced and published with ``os.replace`` (Windows reader-lock
    retry included), so a crash cannot leave a half-written file. Stored data contains only
    fixed cookie fields and, when supplied, the account ownership hash. Any OSError is swallowed
    and reported as 0 saved cookies.
    """
    records = [record for item in cookies if (record := _trust_cookie_record(item)) is not None]
    try:
        ensure_private_dir(directory)
    except OSError:
        return 0
    name: str | None = None
    try:
        fd, created = tempfile.mkstemp(prefix='.trust-cookies-', dir=directory)
        name = created
        with os.fdopen(fd, 'w') as target:
            payload: Any = {'account': hashlib.sha256(account.encode()).hexdigest(), 'cookies': records} if account else records
            json.dump(payload, target, allow_nan=False)
            target.flush()
            os.fsync(target.fileno())
        replace_with_retry(name, directory / TRUST_COOKIES_FILE)
        name = None
    except OSError:
        return 0
    finally:
        if name is not None:
            try:
                os.unlink(name)
            except OSError:
                pass
    return len(records)


def load_trust_cookies(directory: Path, *, account: str = '') -> list[dict[str, Any]]:
    """Read persisted CAS cookies; missing, unreadable, corrupt or malformed data returns [].

    Expired cookies are dropped so a stale TGT does not suppress the normal password/SMS flow
    with a request that can only fail.
    """
    try:
        fd = open_nofollow(directory / TRUST_COOKIES_FILE, os.O_RDONLY)
        with os.fdopen(fd) as source:
            data = json.load(source)
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if isinstance(data, dict):
        # Bound files must prove the same account; a missing account never loads them.
        if not account or data.get('account') != hashlib.sha256(account.encode()).hexdigest():
            return []
        data = data.get('cookies')
    elif account:
        # Old cookies have no reliable owner; reauthenticate rather than inherit another identity.
        return []
    if not isinstance(data, list):
        return []
    now = time.time()
    cookies: list[dict[str, Any]] = []
    for item in data:
        record = _trust_cookie_record(item)
        if record is None:
            continue
        expires = record['expires']
        if expires is not None and expires <= now:
            continue
        cookies.append(record)
    return cookies


class Task:
    def __init__(self, directory: Path, username: str):
        ensure_private_dir(directory)
        self.directory = directory
        self.username = username
        self.path = directory / 'task.json'
        self.lock = open_nofollow(directory / 'task.lock', os.O_CREAT | os.O_RDWR)
        try:
            try:
                lock_file(self.lock)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    raise ValueError('state_in_use') from None
                raise
            account = hashlib.sha256(username.encode()).hexdigest()
            # Whether this open created task.json rather than loading one that already existed.
            # The flag is decided under the checkpoint lock: a startup cleanup may remove only a
            # checkpoint this process created, never one written by another instance before the
            # lock was acquired.
            self.created_checkpoint = False
            if self.path.exists() or self.path.is_symlink():
                data = read_json(self.path)
                if (not isinstance(data, dict) or type(data.get('version')) is not int
                        or data['version'] != 3
                        or data.get('status') not in ('scanning', 'done')
                        or not isinstance(data.get('account'), str)
                        or not isinstance(data.get('activity'), str)):
                    raise ValueError('state_invalid')
                alerts = data.get('alerts', {})
                if (not isinstance(alerts, dict)
                        or any(key not in ('query_failure', 'authentication_required', 'task_failed',
                                           'reservation_step_failure', 'authentication_rejected',
                                           'unexpected_failure')
                               for key in alerts)
                        or any(type(value) not in (int, float) or not math.isfinite(value)
                               or not 0 <= value <= 253402214400 for value in alerts.values())):
                    raise ValueError('state_invalid')
                for field in ('query_failure_since', 'step_failure_since'):
                    since = data.get(field)
                    if since is not None and (type(since) not in (int, float) or not math.isfinite(since)
                                              or not 0 <= since <= 253402214400):
                        raise ValueError('state_invalid')
                selection = data.get('selection')
                if selection is not None and (
                        not isinstance(selection, dict)
                        or type(selection.get('updated_at')) not in (int, float)
                        or not isinstance(selection.get('activities'), list)
                        or any(not isinstance(item, dict) for item in selection['activities'])):
                    raise ValueError('state_invalid')
                bookings = data.get('confirmed_reservations', {})
                if not isinstance(bookings, dict):
                    raise ValueError('state_invalid')
                for wid, entry in bookings.items():
                    if (not isinstance(wid, str) or not wid or len(wid) > 512
                            or not isinstance(entry, dict)
                            or any(value is not None and (type(value) not in (int, float)
                                   or not math.isfinite(value) or not 0 <= value <= 253402214400)
                                   for value in (entry.get('start'), entry.get('end')))
                            or (entry.get('start') is not None and entry.get('end') is not None
                                and entry['end'] <= entry['start'])
                            or any(not isinstance(entry.get(key, ''), str) for key in ('title', 'location'))
                            or entry.get('category') is not None and not isinstance(entry['category'], str)
                            or entry.get('online') is not None and type(entry['online']) is not bool):
                        raise ValueError('state_invalid')
                for key in ('activities_snapshot', 'my_activities_snapshot'):
                    snapshot = data.get(key)
                    if snapshot is not None and (
                            not isinstance(snapshot, dict)
                            or type(snapshot.get('at')) not in (int, float)
                            or not 0 <= snapshot['at'] <= 253402214400
                            or not isinstance(snapshot.get('rows'), list)
                            or any(not isinstance(row, dict) for row in snapshot['rows'])):
                        raise ValueError('state_invalid')
                responses = data.get('school_responses', {})
                if not isinstance(responses, dict) or any(
                        key not in ('queryActivityList.do', 'queryMyActivityList.do', 'vcode.do',
                                    'addReservation.do')
                        or not isinstance(value, dict)
                        or type(value.get('at')) not in (int, float)
                        or type(value.get('http_status')) is not int
                        or not isinstance(value.get('body_complete'), bool)
                        or 'body' not in value
                        for key, value in responses.items()):
                    raise ValueError('state_invalid')
                run_log = data.get('run_log', [])
                if (not isinstance(run_log, list) or len(run_log) > 50
                        or any(not isinstance(entry, dict)
                               or type(entry.get('at')) not in (int, float)
                               or not isinstance(entry.get('kind'), str)
                               or not isinstance(entry.get('message', ''), str)
                               for entry in run_log)):
                    raise ValueError('state_invalid')
                if username and account != data['account']:
                    raise ValueError('state_account_mismatch')
                if not username and data['status'] != 'done':
                    raise ValueError('credentials_missing')
                if isinstance(data.get('health'), dict):
                    mail_history(data['health'])
                self.data = data
            else:
                if not username:
                    raise ValueError('credentials_missing')
                self.data = {'version': 3, 'account': account, 'status': 'scanning',
                             'activity': '', 'confirmed_reservations': {},
                             'school_responses': {}, 'run_log': []}
                self.created_checkpoint = True
                self.save()
        except BaseException:
            os.close(self.lock)
            raise

    data: dict[str, Any]
    created_checkpoint: bool

    def save(self) -> None:
        fd, name = tempfile.mkstemp(prefix='.task-', dir=self.directory)
        try:
            with os.fdopen(fd, 'w') as target:
                json.dump(self.data, target, allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            self._replace(name)
            if sys.platform != 'win32':
                directory_fd = os.open(self.directory, os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _replace(self, name: str) -> None:
        """Publish the checkpoint atomically, tolerating brief reader locks."""
        replace_with_retry(name, self.path)

    def close(self) -> None:
        os.close(self.lock)

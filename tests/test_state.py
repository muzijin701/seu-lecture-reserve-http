"""Checkpoint persistence, lock safety, trust cookie storage, and malformed state regressions."""

import hashlib
import json
import os
import subprocess
import sys
import time

import pytest

from seu_reserve.state import (FINGERPRINT_FILE, FINGERPRINT_PATTERN, TRUST_COOKIE_FIELDS,
                               TRUST_COOKIES_FILE, Task, load_or_create_device_fingerprint,
                               load_trust_cookies, open_nofollow, save_trust_cookies)
from seu_reserve.state import task_running

from fakes import School, execute, lecture, saved_task

def test_unexpected_failure_alert_key_reloads_as_valid_state(tmp_path):
    # Each major alert keeps its own persisted dedupe key; a reload must accept it.
    task = Task(tmp_path, 'test-user')
    task.data.setdefault('alerts', {})['unexpected_failure'] = 1000
    task.save()
    task.close()
    reopened = Task(tmp_path, 'test-user')
    try:
        assert reopened.data['alerts']['unexpected_failure'] == 1000
    finally:
        reopened.close()

@pytest.mark.parametrize('booking', [
    [], {'start': True}, {'start': float('inf')}, {'online': 'true'},
    {'start': 100, 'end': 99}, {'title': []}, {'category': 1},
])
def test_corrupt_receipt_confirmed_bookings_are_preserved_and_rejected(tmp_path, booking):
    task = Task(tmp_path, 'test-user')
    data = dict(task.data, confirmed_reservations={'one': booking})
    task.close()
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    original = path.read_bytes()
    with pytest.raises(ValueError, match='state_invalid'):
        Task(tmp_path, 'test-user')
    assert path.read_bytes() == original

def test_save_retries_a_transient_file_sharing_violation(tmp_path, monkeypatch):
    from seu_reserve import state
    task = Task(tmp_path, 'test-user')
    calls = []
    original_replace = state.os.replace
    def flaky_replace(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(13, 'sharing violation')
        original_replace(src, dst)
    try:
        monkeypatch.setattr(state.os, 'replace', flaky_replace)
        task.data['status'] = 'scanning'
        task.save()
    finally:
        task.close()
    saved = json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'scanning'
    assert len(calls) == 3
    assert not list(tmp_path.glob('.task-*'))

def test_save_gives_up_after_repeated_file_sharing_violations(tmp_path, monkeypatch):
    from seu_reserve import state
    task = Task(tmp_path, 'test-user')
    calls = []
    def always_blocked(src, dst):
        calls.append(dst)
        raise PermissionError(13, 'sharing violation')
    try:
        monkeypatch.setattr(state.os, 'replace', always_blocked)
        task.data['status'] = 'scanning'
        with pytest.raises(PermissionError):
            task.save()
    finally:
        task.close()
    assert len(calls) == state.REPLACE_ATTEMPTS
    assert not list(tmp_path.glob('.task-*'))

def test_task_lock_excludes_another_process_and_releases_on_close(tmp_path):
    script = """
import sys
from pathlib import Path
from seu_reserve.state import Task
try:
    task = Task(Path(sys.argv[1]), 'test-user')
except (OSError, ValueError):
    sys.exit(3)
task.close()
"""
    task = Task(tmp_path, 'test-user')
    try:
        blocked = subprocess.run([sys.executable, '-c', script, str(tmp_path)],
                                 capture_output=True, text=True, timeout=10)
        assert blocked.returncode == 3, blocked.stderr
    finally:
        task.close()
    resumed = subprocess.run([sys.executable, '-c', script, str(tmp_path)],
                             capture_output=True, text=True, timeout=10)
    assert resumed.returncode == 0, resumed.stderr

@pytest.mark.parametrize('native_nofollow', [True, False])
@pytest.mark.parametrize('existing_target', [True, False])
def test_state_file_symlinks_are_rejected_without_changing_target(
        tmp_path, monkeypatch, native_nofollow, existing_target):
    if not native_nofollow:
        monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    target = tmp_path / 'private'
    if existing_target:
        target.write_text('do not change', encoding='utf-8')
    link = tmp_path / 'diagnostics.jsonl'
    try:
        link.symlink_to(target)
    except OSError:
        if sys.platform == 'win32':
            pytest.skip('Creating symlinks requires Windows Developer Mode or administrator rights')
        raise
    with pytest.raises(OSError):
        open_nofollow(link, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    assert target.exists() == existing_target
    if existing_target:
        assert target.read_text(encoding='utf-8') == 'do not change'

@pytest.mark.skipif(sys.platform == 'win32', reason='Windows open handles prevent this replacement')
def test_state_file_replaced_during_open_is_rejected(tmp_path, monkeypatch):
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    path = tmp_path / 'diagnostics.jsonl'
    original_open = os.open
    opened = []
    def replace_after_open(*args, **kwargs):
        fd = original_open(*args, **kwargs)
        opened.append(fd)
        replacement = tmp_path / 'replacement'
        replacement.write_text('do not change', encoding='utf-8')
        os.replace(replacement, path)
        return fd
    monkeypatch.setattr(os, 'open', replace_after_open)
    with pytest.raises(OSError, match='unsafe_state_file'):
        open_nofollow(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    assert path.read_text(encoding='utf-8') == 'do not change'
    with pytest.raises(OSError):
        os.fstat(opened[0])

def test_device_fingerprint_is_generated_once_and_reused(tmp_path):
    value = load_or_create_device_fingerprint(tmp_path)
    assert value.startswith('stable_')
    assert FINGERPRINT_PATTERN.fullmatch(value)
    path = tmp_path / FINGERPRINT_FILE
    assert path.read_text(encoding='utf-8') == value
    # A new login (new process, same state dir) must send the same device identity.
    assert load_or_create_device_fingerprint(tmp_path) == value

def test_device_fingerprint_creates_a_missing_state_directory(tmp_path):
    nested = tmp_path / 'a' / 'b'
    value = load_or_create_device_fingerprint(nested)
    assert (nested / FINGERPRINT_FILE).read_text(encoding='utf-8') == value

def test_device_fingerprint_regenerates_a_malformed_file(tmp_path):
    path = tmp_path / FINGERPRINT_FILE
    path.write_text('PRIVATE not a valid fingerprint\n', encoding='utf-8')
    value = load_or_create_device_fingerprint(tmp_path)
    assert value != 'PRIVATE not a valid fingerprint'
    assert FINGERPRINT_PATTERN.fullmatch(value)
    assert path.read_text(encoding='utf-8') == value

def test_device_fingerprint_returns_a_generated_value_when_it_cannot_persist(tmp_path, monkeypatch):
    from seu_reserve import state

    def unsafe(path, flags):
        raise OSError('unsafe_state_file')

    monkeypatch.setattr(state, 'open_nofollow', unsafe)
    value = load_or_create_device_fingerprint(tmp_path)
    assert value.startswith('stable_') and FINGERPRINT_PATTERN.fullmatch(value)
    assert not (tmp_path / FINGERPRINT_FILE).exists()

def test_device_fingerprint_survives_an_unusable_state_directory(tmp_path):
    # A path that exists but is not a directory must not fail the login attempt.
    directory = tmp_path / 'not-a-directory'
    directory.write_text('file', encoding='utf-8')
    value = load_or_create_device_fingerprint(directory)
    assert value.startswith('stable_') and FINGERPRINT_PATTERN.fullmatch(value)

def test_device_fingerprint_rejects_a_symlink_without_touching_its_target(tmp_path):
    target = tmp_path / 'private'
    target.write_text('do not change', encoding='utf-8')
    link = tmp_path / FINGERPRINT_FILE
    try:
        link.symlink_to(target)
    except OSError:
        if sys.platform == 'win32':
            pytest.skip('Creating symlinks requires Windows Developer Mode or administrator rights')
        raise
    value = load_or_create_device_fingerprint(tmp_path)
    assert value.startswith('stable_') and FINGERPRINT_PATTERN.fullmatch(value)
    assert target.read_text(encoding='utf-8') == 'do not change'
    assert link.is_symlink()

def school_trust_cookies():
    return [
        dict(name='TGT', value='tgt-value', domain='auth.seu.edu.cn', path='/',
             secure=True, expires=None),
        dict(name='JSESSIONID', value='jsession-value', domain='ehall.seu.edu.cn', path='/',
             secure=False, expires=time.time() + 3600),
    ]

def test_trust_cookies_round_trip_with_only_fixed_fields(tmp_path):
    cookies = school_trust_cookies()
    assert save_trust_cookies(tmp_path, cookies, account='10001') == 2
    path = tmp_path / TRUST_COOKIES_FILE
    assert path.exists()
    stored = load_trust_cookies(tmp_path, account='10001')
    assert [item['name'] for item in stored] == ['TGT', 'JSESSIONID']
    assert set(stored[0]) == set(TRUST_COOKIE_FIELDS)
    assert stored[0] == cookies[0]
    assert stored[1]['secure'] is False and stored[1]['expires'] > time.time()

def test_trust_cookies_overwrite_atomically_and_leave_no_temp_files(tmp_path):
    save_trust_cookies(tmp_path, school_trust_cookies(), account='10001')
    replacement = [dict(name='CASTGC', value='new-ticket', domain='.seu.edu.cn', path='/',
                        secure=True, expires=None)]
    assert save_trust_cookies(tmp_path, replacement, account='10001') == 1
    assert load_trust_cookies(tmp_path, account='10001') == replacement
    assert not list(tmp_path.glob('.trust-cookies-*'))

def test_trust_cookies_retry_a_transient_windows_replace_failure(tmp_path, monkeypatch):
    from seu_reserve import state

    calls = []
    original_replace = state.os.replace
    def flaky_replace(source, target):
        calls.append(target)
        if len(calls) == 1:
            raise PermissionError(13, 'sharing violation')
        original_replace(source, target)

    monkeypatch.setattr(state.os, 'replace', flaky_replace)
    assert save_trust_cookies(tmp_path, school_trust_cookies(), account='10001') == 2
    assert len(calls) == 2
    assert len(load_trust_cookies(tmp_path, account='10001')) == 2

def test_trust_cookies_swallow_write_errors_and_clean_up(tmp_path, monkeypatch):
    from seu_reserve import state

    def always_blocked(source, target):
        raise PermissionError(13, 'sharing violation')

    monkeypatch.setattr(state.os, 'replace', always_blocked)
    assert save_trust_cookies(tmp_path, school_trust_cookies(), account='10001') == 0
    assert not (tmp_path / TRUST_COOKIES_FILE).exists()
    assert not list(tmp_path.glob('.trust-cookies-*'))

def test_trust_cookies_drop_expired_and_skip_invalid_entries(tmp_path):
    expired = dict(name='TGT', value='stale', domain='auth.seu.edu.cn', path='/',
                   secure=True, expires=time.time() - 60)
    future = dict(name='JSESSIONID', value='js', domain='ehall.seu.edu.cn', path='/',
                  secure=False, expires=time.time() + 60)
    save_trust_cookies(tmp_path, [expired, future], account='10001')
    assert [item['name'] for item in load_trust_cookies(tmp_path, account='10001')] == ['JSESSIONID']

    # Malformed entries are skipped, not accepted: the schema is fixed.
    path = tmp_path / TRUST_COOKIES_FILE
    owner = hashlib.sha256(b'10001').hexdigest()
    path.write_text(json.dumps({'account': owner, 'cookies': [
        {'name': 42, 'value': 'x', 'domain': 'a', 'path': '/', 'secure': False, 'expires': None}]}), encoding='utf-8')
    assert load_trust_cookies(tmp_path, account='10001') == []

def test_trust_cookies_corrupt_or_non_list_file_is_ignored(tmp_path):
    path = tmp_path / TRUST_COOKIES_FILE
    path.write_text('PRIVATE not json', encoding='utf-8')
    assert load_trust_cookies(tmp_path, account='10001') == []
    path.write_text(json.dumps({'name': 'TGT', 'value': 'x', 'domain': 'auth.seu.edu.cn',
                                'path': '/', 'secure': True, 'expires': None}), encoding='utf-8')
    assert load_trust_cookies(tmp_path, account='10001') == []
    assert load_trust_cookies(tmp_path / 'missing', account='10001') == []

def test_bound_trust_cookies_never_load_without_the_owning_account(tmp_path):
    cookie = school_trust_cookies()[0]
    save_trust_cookies(tmp_path, [cookie], account='10001')
    assert load_trust_cookies(tmp_path) == []
    assert load_trust_cookies(tmp_path, account='10002') == []
    assert load_trust_cookies(tmp_path, account='10001') == [cookie]

@pytest.mark.parametrize('code', [None, False, True, '1'])
@pytest.mark.parametrize('message', ['验证码错误', '名额已满'])
def test_malformed_submission_reply_does_not_lock_or_confirm(tmp_path, code, message):
    school = School()
    school.activities = [lecture(), lecture('two')]
    reply = {'msg': message} if code is None else {'code': code, 'msg': message}
    school.submit_replies = [reply] * 8
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and saved['activity'] == ''
    assert not saved['confirmed_reservations']
    submission = next(entry for entry in saved['run_log'] if entry['kind'] == 'submission')
    assert submission['outcome'] in ('captcha_wrong', 'rejected')

@pytest.mark.parametrize('version', [1, 2, 4])
def test_old_or_unknown_task_versions_are_rejected_without_overwriting(tmp_path, version):
    school = School()
    assert execute(school, tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = saved_task(tmp_path)
    saved['version'] = version
    path.write_text(json.dumps(saved), encoding='utf-8')
    before = path.read_bytes()
    school.requests.clear()
    assert execute(school, tmp_path) == 1
    assert path.read_bytes() == before
    assert not school.requests and not task_running(tmp_path)

@pytest.mark.parametrize('field, value', [
    ('last_mail_at', -1),
    ('last_mail_status', 'PRIVATE unknown'),
    ('last_mail_error', 'PRIVATE unknown'),
    ('last_mail_event', 'PRIVATE unknown'),
    ('last_mail_duration_seconds', -1),
])
def test_invalid_mail_history_is_rejected_without_overwriting_task(tmp_path, field, value):
    school = School()
    school.activities = [lecture()]
    school.submit_replies = [{}]
    assert execute(school, tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = saved_task(tmp_path)
    saved['health'][field] = value
    path.write_text(json.dumps(saved), encoding='utf-8')
    before = path.read_bytes()
    school.requests.clear()
    assert execute(school, tmp_path) == 1
    assert path.read_bytes() == before
    assert not school.requests and not task_running(tmp_path)

@pytest.mark.parametrize('field, value', [
    ('query_failure_since', -1),
    ('step_failure_since', 1e20),
    ('alerts', {'unknown_event': 1000}),
    ('selection', {'updated_at': 'not-a-time', 'activities': []}),
    ('selection', {'updated_at': 0, 'activities': 'not-a-list'}),
    ('confirmed_reservations', {'one': {'start': 2.0, 'end': 1.0}}),
    ('confirmed_reservations', {'one': {'start': 'not-a-time', 'end': 2.0}}),
    ('activities_snapshot', {'at': 'not-a-time', 'rows': []}),
    ('my_activities_snapshot', {'at': 0, 'rows': ['not-a-row']}),
    ('run_log', [{'at': 'not-a-time', 'kind': 'task'}]),
    ('run_log', 'not-a-list'),
    ('school_responses', {'unknown.do': {'at': 0, 'http_status': 200,
                                        'body_complete': True, 'body': {}}}),
])
def test_invalid_task_fields_are_rejected_without_overwriting(tmp_path, field, value):
    school = School()
    assert execute(school, tmp_path) == 130
    path = tmp_path / 'task.json'
    saved = saved_task(tmp_path)
    saved[field] = value
    path.write_text(json.dumps(saved), encoding='utf-8')
    before = path.read_bytes()
    school.requests.clear()
    assert execute(school, tmp_path) == 1
    assert path.read_bytes() == before
    assert not school.requests and not task_running(tmp_path)

@pytest.mark.parametrize('message', ['人数已满', '该活动不可预约'])
def test_unavailable_message_variants_do_not_stay_active(tmp_path, message):
    school = School()
    school.activities = [lecture()]
    school.submit_replies = [{'code': -1, 'msg': message}]
    assert execute(school, tmp_path) == 130
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning' and not saved['activity']
    assert not saved['confirmed_reservations']
    submission = next(entry for entry in saved['run_log'] if entry['kind'] == 'submission')
    assert submission['outcome'] == 'rejected'
    assert submission['message'] == message

def test_rate_limited_read_is_an_ordinary_failure_without_a_persisted_wait(tmp_path):
    class ThrottledSchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if url.endswith('queryActivityList.do'):
                response.status_code = 429
                response.headers['Retry-After'] = '600'
            return response

    delays = []

    def stop(seconds):
        delays.append(seconds)
        raise KeyboardInterrupt

    assert execute(ThrottledSchool(), tmp_path, sleep=stop, clock=lambda: 1000) == 130
    saved = saved_task(tmp_path)
    assert saved['status'] == 'scanning'
    # 429 is a plain http_failure: one normal-cadence wait, never a persisted rate-limit pause.
    assert delays and max(delays) <= 6.5
    assert saved['health']['last_error'] == 'http_failure'
    assert 'retry_at' not in saved and 'retry_server' not in saved
    assert 'cooldowns' not in saved and 'pending' not in saved and 'holds' not in saved
    errors = [entry for entry in saved['run_log'] if entry['kind'] == 'request_error']
    assert any(entry.get('http_status') == 429 for entry in errors)

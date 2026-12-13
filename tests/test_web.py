"""Offline authenticated console, admin auth, manager supervision, and security regressions."""

import hashlib
import io
import json
import os
import queue
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from seu_reserve import __version__
from seu_reserve.accounts import Accounts, account_environ
from seu_reserve.admin import Administrators, COOKIE_NAME, HASH_PATTERN, LocalSessionAuth, SESSION_SECONDS, hash_password
from seu_reserve.config import AppConfig, ConfigStore
from seu_reserve.manager import Manager
from seu_reserve.state import Task, task_running
from seu_reserve.web import create_app, main

from fakes import (ADMIN_MAP, ADMIN_PASSWORD, CAMPUSES, MAIL_SHARED, SECRET,
                   account_data, make_config_store, make_manager, until, web_client)

@pytest.fixture
def web(tmp_path):
    with web_client(tmp_path) as value:
        yield value

def assert_hardened(response):
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['referrer-policy'] == 'same-origin'
    assert response.headers['x-frame-options'] == 'DENY'
    assert response.headers['cross-origin-opener-policy'] == 'same-origin-allow-popups'
    assert response.headers['cross-origin-resource-policy'] == 'same-origin'
    assert response.headers['permissions-policy'] == 'camera=(), geolocation=(), microphone=()'
    csp = response.headers['content-security-policy']
    assert csp.startswith("default-src 'self'; script-src 'self'")
    assert "require-trusted-types-for 'script'" in csp
    assert 'strict-transport-security' not in response.headers

def test_authenticated_meta_and_public_login_view(web):
    client, _, _ = web
    response = client.get('/api/meta')
    assert response.status_code == 200
    body = response.json()
    assert len(body['categories']) == 5
    assert body['campuses'] == CAMPUSES
    assert_hardened(response)
    page = client.get('/')
    assert page.status_code == 200
    assert_hardened(page)
    assert 'id="dashboard" hidden' in page.text
    assert 'login-view' in page.text and 'admin-name' in page.text
    assert '每一场讲座' not in page.text
    assert 'name="titles"' not in page.text and 'name="trust_device"' not in page.text
    assert 'set-cookie' not in page.headers
    assert client.get('/api/login').status_code == 405
    assert client.post('/api/login', json={}).status_code == 422
    assert client.get('/api/session').json()['username'] == 'admin'
    assert client.get('/docs').status_code == 404

def test_page_has_fixed_areas_and_the_sms_challenge_modal(web):
    client, _, _ = web
    page = client.get('/').text
    # Account sidebar plus the five fixed main areas all live on the same single page.
    for area in ('account-area', 'runlog-area', 'config-area', 'activities-area',
                 'my-activities-area', 'responses-area'):
        assert f'class="area {area}"' in page
    for marker in ('id="run-log"', 'id="school-responses"', 'id="account-form"',
                   'id="activity-list"', 'id="my-activity-list"', '只读区域',
                   'id="responses-updated"', 'sidebar', 'status-bar'):
        assert marker in page
    # Narrow-screen shortcuts stay within the existing dashboard and target focusable headings.
    assert page.count('<nav ') == 1
    assert 'id="area-shortcuts" class="area-shortcuts" aria-label="区域直达" hidden' in page
    for heading in ('runlog-title', 'activities-title', 'mine-title', 'responses-title'):
        assert f'href="#{heading}"' in page
        assert f'id="{heading}" class="area-target" tabindex="-1"' in page
    # The removed decorative heading must not come back.
    assert 'ADMIN WORKSPACE' not in page and '管控台' not in page
    # Activities and "my activities" are read-only: no booking/cancel controls exist.
    assert '取消预约' not in page and '预约按钮' not in page
    # SMS authentication is a dialog with send/resend, code input and a close button.
    assert 'id="challenge-dialog"' in page
    for marker in ('id="send-sms"', 'id="sms-code"', 'id="answer-button"',
                   '发送／重发短信', '暂时关闭', '切回该账号时会再次弹出'):
        assert marker in page

def test_web_sms_challenge_flow_uses_the_answer_route(web):
    client, accounts, manager = web
    identifier = client.post('/api/accounts', json=account_data().model_dump()).json()['id']
    assert client.post(f'/api/accounts/{identifier}/start', json={}).status_code == 200
    worker = manager.workers[identifier]
    challenge = 'c' * 32
    worker.updates.put(dict(type='challenge', id=challenge, kind='sms',
                            label='需要六位短信验证码'))
    listed = client.get('/api/accounts').json()
    entry = next(item for item in listed if item['id'] == identifier)
    assert entry['challenge'] == {'id': challenge, 'kind': 'sms',
                                  'label': '需要六位短信验证码'}
    # "发送／重发短信" is the answer route with answer=send; the modal needs no extra route.
    sent = client.post(f'/api/accounts/{identifier}/answer',
                       json={'challenge': challenge, 'answer': 'send'})
    assert sent.status_code == 200
    assert worker.commands.get_nowait() == {'id': challenge, 'answer': 'send'}
    # One answer consumes the challenge; a later answer or send is a safe conflict.
    expired = client.post(f'/api/accounts/{identifier}/answer',
                          json={'challenge': challenge, 'answer': '654321'})
    assert expired.status_code == 409 and expired.json()['detail'] == 'challenge_expired'
    assert client.post(f'/api/accounts/{identifier}/send-sms', json={}).status_code == 409
    # A malformed code is rejected without reaching the worker; a six-digit answer arrives.
    worker.updates.put(dict(type='challenge', id=challenge, kind='sms',
                            label='需要六位短信验证码'))
    invalid = client.post(f'/api/accounts/{identifier}/answer',
                          json={'challenge': challenge, 'answer': '12'})
    assert invalid.status_code == 409 and invalid.json()['detail'] == 'invalid_answer'
    answered = client.post(f'/api/accounts/{identifier}/answer',
                           json={'challenge': challenge, 'answer': '654321'})
    assert answered.status_code == 200
    assert worker.commands.get_nowait() == {'id': challenge, 'answer': '654321'}

def test_authenticated_requests_never_echo_credentials(web):
    client, _, _ = web
    assert client.get('/api/accounts').json() == []
    payload = account_data().model_dump()
    created = client.post('/api/accounts', json=payload)
    assert created.status_code == 201
    identifier = created.json()['id']
    assert SECRET not in created.text and 'password' not in created.json()
    assert SECRET not in client.get('/api/accounts').text
    payload['password'] = {'bad': SECRET}
    invalid = client.put('/api/accounts/' + identifier, json=payload)
    assert invalid.status_code == 422
    assert invalid.json() == {'detail': 'invalid_request'}
    assert SECRET not in invalid.text
    assert_hardened(invalid)

def test_non_get_requests_enforce_origin_content_type_and_length(web):
    client, _, _ = web
    payload = account_data().model_dump()
    rejected = client.post('/api/accounts', json=payload, headers={'Origin': 'http://evil.example'})
    assert rejected.status_code == 403 and rejected.json()['detail'] == 'origin_rejected'
    assert_hardened(rejected)
    accepted = client.post('/api/accounts', json=payload, headers={'Origin': 'http://testserver'})
    assert accepted.status_code == 201
    rejected = client.post('/api/accounts', content=b'{}', headers={'Content-Type': 'text/plain'})
    assert rejected.status_code == 415 and rejected.json()['detail'] == 'json_required'
    assert_hardened(rejected)
    rejected = client.post('/api/accounts', content=iter([b'{}']),
                           headers={'Content-Type': 'application/json'})
    assert rejected.status_code == 411
    assert_hardened(rejected)
    rejected = client.post('/api/accounts', content=b'x' * 65537,
                           headers={'Content-Type': 'application/json'})
    assert rejected.status_code == 413
    assert_hardened(rejected)
    # A curl-style client sends no Origin header and must still work; GET has no body checks.
    assert client.post('/api/accounts', json=account_data('10002').model_dump()).status_code == 201
    assert client.get('/api/accounts').status_code == 200

def test_account_crud_identity_restart_and_delete_clears_checkpoint(web):
    client, accounts, manager = web
    payload = account_data().model_dump()
    identifier = client.post('/api/accounts', json=payload).json()['id']
    assert client.post('/api/accounts', json=payload).status_code == 409
    assert client.post(f'/api/accounts/{identifier}/start', json={}).status_code == 200
    original = manager.workers[identifier]
    payload.update(password='', name='新名称')
    assert client.put('/api/accounts/' + identifier, json=payload).status_code == 200
    assert manager.workers[identifier] is not original
    assert accounts.get(identifier)['password'] == SECRET
    payload['username'] = '10002'
    before_invalid_edit = manager.workers[identifier]
    edited = client.put('/api/accounts/' + identifier, json=payload)
    assert edited.status_code == 409 and edited.json()['detail'] == 'account_identity_immutable'
    assert manager.workers[identifier] is before_invalid_edit
    assert client.post(f'/api/accounts/{identifier}/stop', json={}).status_code == 200
    # The old pending/protection concept is gone: a stopped account's checkpoint is deleted with
    # the account, while a checkpoint lock held by another writer still refuses the deletion.
    task = Task(accounts.state_dir(identifier), '10001')
    task.data.update(status='scanning', activity='')
    task.save()
    task.close()
    assert client.request('DELETE', f'/api/accounts/{identifier}', json={}).status_code == 200
    assert accounts.list() == []
    assert not accounts.state_dir(identifier).exists()

def test_mail_is_scoped_to_account_and_invalid_configuration_blocks_start(tmp_path):
    shared = {'SMTP_USERNAME': 'sender@qq.com', 'SMTP_PASSWORD': 'synthetic-mail-secret',
              'MAIL_TO': 'wrong@example.com'}
    accounts = Accounts(tmp_path / 'scoped')
    first = accounts.create(account_data(recipient='first@example.com', mail_enabled=True))
    second = accounts.create(account_data('10002', recipient='second@example.com', mail_enabled=True))
    assert account_environ(first, shared)['MAIL_TO'] == 'first@example.com'
    assert account_environ(second, shared)['MAIL_TO'] == 'second@example.com'
    blank = accounts.create(account_data('10003', mail_enabled=True))
    assert blank['mail_enabled'] is False
    assert not any(key.startswith('SMTP_') or key.startswith('MAIL_') for key in account_environ(blank, shared))
    with web_client(tmp_path / 'invalid') as (client, broken_accounts, manager):
        broken = broken_accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
        response = client.post(f'/api/accounts/{broken["id"]}/start', json={})
        assert response.status_code == 409 and response.json()['detail'] == 'mail_configuration_invalid'
        assert manager.workers == {}
        assert broken_accounts.get(broken['id'])['desired'] is False

def test_mail_toggle_and_test_message(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    sent = []
    monkeypatch.setattr(module.Mailer, '__call__',
                        lambda self, event, details='': sent.append((self.recipient, event)))
    with web_client(tmp_path, MAIL_SHARED) as (client, accounts, manager):
        created = client.post('/api/accounts', json=account_data(
            recipient='only@example.com', mail_enabled=True).model_dump())
        assert created.status_code == 201
        identifier = created.json()['id']
        accepted = client.post(f'/api/accounts/{identifier}/test-mail', json={})
        assert accepted.status_code == 200 and accepted.json()['status'] == 'smtp_accepted'
        assert sent == [('only@example.com', 'test_notification')]
        payload = account_data(recipient='', mail_enabled=False).model_dump()
        assert client.put('/api/accounts/' + identifier, json=payload).status_code == 200
        disabled = client.post(f'/api/accounts/{identifier}/test-mail', json={})
        assert disabled.status_code == 409 and disabled.json()['detail'] == 'mail_disabled'

def test_restart_budget_and_fatal_errors(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    now = [1000.0]
    manager = make_manager(accounts, clock=lambda: now[0])
    manager.start(account['id'])
    for attempt in range(4):
        manager.workers[account['id']].process.alive = False
        manager.tick()
        if attempt < 3:
            assert manager.retry_at[account['id']] == now[0] + 5
            now[0] += 5
            manager.tick()
    assert not manager.workers and not accounts.get(account['id'])['desired']
    assert accounts.get(account['id'])['error'] == 'restart_exhausted'
    manager.start(account['id'])
    worker = manager.workers[account['id']]
    worker.updates.put(dict(type='finished', result=1, reason='authentication_rejected'))
    worker.process.alive = False
    manager.tick()
    assert not manager.workers and not manager.retry_at
    assert accounts.get(account['id'])['error'] == 'authentication_rejected'
    manager.start(account['id'])
    worker = manager.workers[account['id']]
    worker.updates.put(dict(type='finished', result=1, reason='violation_restricted'))
    worker.process.alive = False
    manager.tick()
    assert not manager.workers and not manager.retry_at
    assert not accounts.get(account['id'])['desired']
    assert accounts.get(account['id'])['error'] == 'violation_restricted'

def test_stable_run_resets_restart_budget_and_shutdown_preserves_intent(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    now = [1000.0]
    manager = make_manager(accounts, clock=lambda: now[0])
    manager.start(account['id'])
    manager.retries[account['id']] = 3
    now[0] += 600
    manager.tick()
    assert manager.retries[account['id']] == 0
    manager.close()
    assert accounts.get(account['id'])['desired']
    restored = make_manager(accounts)
    restored.open()
    try:
        assert account['id'] in restored.workers
        restored.stop(account['id'])
        restored.close()
        assert not accounts.get(account['id'])['desired']
    finally:
        restored.close()

def test_start_failure_during_retry_keeps_desired_intent_and_exhausts_budget(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    now = [1000.0]
    manager = make_manager(accounts, clock=lambda: now[0])
    manager.start(account['id'])
    manager.workers[account['id']].process.alive = False
    manager.tick()
    assert accounts.get(account['id'])['desired'] is True
    attempts = []

    def failing_launch(current):
        attempts.append(current['id'])
        raise OSError('synthetic launch failure')

    monkeypatch.setattr(manager, '_launch', failing_launch)
    try:
        for _ in range(6):
            if accounts.get(account['id'])['error'] == 'restart_exhausted':
                break
            assert accounts.get(account['id'])['desired'] is True
            now[0] += 5
            manager.tick()
        state = accounts.get(account['id'])
        assert state['desired'] is False and state['error'] == 'restart_exhausted'
        assert 1 <= len(attempts) <= 3
    finally:
        manager.close()

def test_start_failure_during_open_keeps_desired_intent(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    accounts.runtime(account['id'], desired=True)
    manager = make_manager(accounts, clock=lambda: 1000.0)
    attempts = []

    def failing_launch(current):
        attempts.append(current['id'])
        raise OSError('synthetic launch failure')

    monkeypatch.setattr(manager, '_launch', failing_launch)
    manager.open()
    try:
        assert account['id'] in attempts
        state = accounts.get(account['id'])
        assert state['desired'] is True and state['error'] != 'startup_failed'
    finally:
        manager.close()
    assert accounts.get(account['id'])['desired'] is True

def test_start_does_not_launch_worker_when_saving_intent_fails(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    identifier = accounts.create(account_data())['id']
    manager = make_manager(accounts)

    def fail_to_save(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic write failure')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(accounts, 'runtime', fail_to_save)
            with pytest.raises(sqlite3.OperationalError):
                manager.start(identifier)
        assert identifier not in manager.workers
        assert accounts.get(identifier)['desired'] is False
    finally:
        manager.close()

def test_manual_launch_failure_restores_prior_start_intent(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    identifier = accounts.create(account_data())['id']
    accounts.runtime(identifier, desired=False, error='restart_exhausted')
    manager = make_manager(accounts)

    def fail_to_launch(_account):
        raise OSError('synthetic launch failure')

    monkeypatch.setattr(manager, '_launch', fail_to_launch)
    with pytest.raises(OSError):
        manager.start(identifier)
    account = accounts.get(identifier)
    assert account['desired'] is False and account['error'] == 'restart_exhausted'

@pytest.mark.parametrize('reason', ['account_already_running', 'service_stopping'])
def test_benign_start_failures_do_not_change_desired_intent(tmp_path, monkeypatch, reason):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    accounts.runtime(account['id'], desired=True)
    manager = make_manager(accounts, clock=lambda: 1000.0)

    def benign(current):
        raise ValueError(reason)

    monkeypatch.setattr(manager, '_launch', benign)
    manager.open()
    try:
        state = accounts.get(account['id'])
        assert state['desired'] is True
        assert state['error'] in ('', 'restarting')
    finally:
        manager.close()

def test_alert_after_delete_does_not_send_or_recreate_state(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    sent = []
    monkeypatch.setattr(module.Mailer, '__call__',
                        lambda self, event, details='': sent.append((self.recipient, event)))
    manager = make_manager(accounts, MAIL_SHARED)
    accounts.delete(account['id'])
    manager._alert(account)
    assert sent == []
    assert not accounts.state_dir(account['id']).exists()

def test_closed_manager_does_not_send_alerts(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    sent = []
    monkeypatch.setattr(module.Mailer, '__call__',
                        lambda self, event, details='': sent.append((self.recipient, event)))
    manager = make_manager(accounts, MAIL_SHARED)
    manager.start(account['id'])
    manager.workers[account['id']].updates.put(dict(type='finished', result=1,
                                                    reason='authentication_rejected'))
    manager.workers[account['id']].process.alive = False
    manager.close()
    manager._alert(account)
    assert sent == []

def test_second_manager_on_the_same_data_root_is_rejected(tmp_path):
    accounts = Accounts(tmp_path)
    first = make_manager(accounts)
    first.open()
    try:
        second = make_manager(accounts)
        with pytest.raises(ValueError, match='manager_already_running'):
            second.open()
    finally:
        first.close()

def test_state_dir_rejects_malformed_names_and_links(tmp_path):
    accounts = Accounts(tmp_path / 'data')
    with pytest.raises(ValueError):
        accounts.state_dir('not-hex')
    with pytest.raises(ValueError):
        accounts.state_dir('A' * 32)
    identifier = hashlib.sha256(b'synthetic').hexdigest()
    target = tmp_path / 'elsewhere'
    target.mkdir()
    link = accounts.directory / identifier
    if os.name == 'nt':
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            pytest.skip('creating a junction requires local command availability')
    else:
        link.symlink_to(target, target_is_directory=True)
    assert link.is_junction() if os.name == 'nt' else link.is_symlink()
    with pytest.raises(ValueError):
        accounts.state_dir(identifier)

def synthetic_worker(account, root, shared, commands, updates, stopped):
    directory = Path(root) / 'accounts' / account['id']
    task = Task(directory, account['username'])
    (directory / 'synthetic-marker').write_text(str(os.getpid()), encoding='utf-8')
    challenge = account['id']
    updates.put(dict(type='challenge', id=challenge, kind='sms', label='需要六位短信验证码'))
    while not stopped.is_set():
        try:
            message = commands.get(timeout=.05)
        except queue.Empty:
            continue
        if message['id'] == challenge:
            updates.put(dict(type='challenge_clear', id=challenge))
    task.close()
    updates.put(dict(type='finished', result=130, reason='stopped'))

def test_ten_real_spawned_processes_are_isolated(tmp_path):
    accounts = Accounts(tmp_path)
    entries = [accounts.create(account_data(str(20000 + i))) for i in range(10)]
    manager = Manager(accounts, {}, target=synthetic_worker)
    manager.open()
    try:
        for entry in entries:
            manager.start(entry['id'])
        until(lambda: all(manager.snapshot(entry)['challenge'] for entry in entries))
        pids = {(accounts.state_dir(entry['id']) / 'synthetic-marker').read_text(encoding='utf-8') for entry in entries}
        assert len(pids) == 10
        first, second = entries[:2]
        with pytest.raises(ValueError, match='challenge_expired'):
            manager.answer(second['id'], first['id'], '654321')
        manager.answer(first['id'], first['id'], '654321')
        with pytest.raises(ValueError, match='challenge_expired'):
            manager.answer(first['id'], first['id'], '654321')
        # There is deliberately no ten-account hard cap.
        extra = accounts.create(account_data('20010'))
        manager.start(extra['id'])
        until(lambda: manager.snapshot(extra)['challenge'])
        assert len(manager.workers) == 11
        manager.stop(first['id'])
        assert all(manager.workers[entry['id']].process.is_alive() for entry in entries[1:])
        for entry in entries:
            saved = accounts.checkpoint(entry['id'])
            assert saved['account'] == hashlib.sha256(entry['username'].encode()).hexdigest()
    finally:
        manager.close()

def test_stop_during_a_round_is_observed_at_the_next_round(tmp_path):
    from seu_reserve.app import Settings, run
    from fakes import School, lecture
    stopping = [False]

    class StoppingSchool(School):
        def request(self, method, url, **kwargs):
            response = super().request(method, url, **kwargs)
            if url.endswith('queryActivityList.do'):
                stopping[0] = True
            return response

    school = StoppingSchool()
    school.activities = [lecture()]
    result = run(Settings(state_dir=tmp_path), session=school, stop=lambda: stopping[0],
                 environ={'SEU_USERNAME': 'test-user', 'SEU_PASSWORD': 'synthetic'},
                 recognize=lambda _: '1234', background_poller=False)
    # Control state is checked once at the beginning of each round: a stop requested while the
    # list request is in flight is observed at the next round, not inside this one.
    assert result == 130 and school.submitted == ['one']
    assert json.loads((tmp_path / 'task.json').read_text(encoding='utf-8'))['status'] == 'scanning'

def test_parallel_start_cannot_overtake_configuration_restart(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = make_manager(accounts)
    manager.start(account['id'])
    original = manager.workers[account['id']]
    entered, release = threading.Event(), threading.Event()

    def join(timeout=None):
        entered.set()
        assert release.wait(3)
        original.process.alive = False

    original.process.join = join
    results = []

    def update():
        manager.update(account['id'], account_data().model_copy(update={'name': '更新后'}))
        results.append('updated')

    def start():
        try:
            manager.start(account['id'])
        except ValueError as exc:
            results.append(str(exc))

    updater = threading.Thread(target=update)
    starter = threading.Thread(target=start)
    updater.start()
    assert entered.wait(2)
    starter.start()
    assert manager.snapshot(account)['stopping']
    release.set()
    updater.join(3)
    starter.join(3)
    assert sorted(results) == ['account_already_running', 'updated']
    assert len(manager.workers) == 1
    manager.close()

def test_real_engine_sms_bridge_uses_the_current_account_challenge(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    from seu_reserve.app import run
    from fakes import School, interrupted
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data('test-user'))
    commands, updates, stopped = queue.Queue(), queue.Queue(), threading.Event()
    school = School(sms=True)
    monkeypatch.setattr(module.signal, 'signal', lambda *args: None)
    monkeypatch.setattr('seu_reserve.app.load_recognizer', lambda: lambda _: '1234')
    monkeypatch.setattr(module, 'run', lambda settings, **kwargs: run(settings, session=school,
        sleep=interrupted, background_poller=False, **kwargs))
    seen = []

    def answer():
        for value in ('send', '654321'):
            while True:
                message = updates.get(timeout=5)
                if message['type'] == 'challenge':
                    break
            seen.append(message['id'])
            commands.put(dict(id=message['id'], answer=value))

    thread = threading.Thread(target=answer)
    thread.start()
    module.worker_main(account, str(accounts.root), {}, commands, updates, stopped)
    thread.join(5)
    assert school.sms_sends == 1 and school.authenticated and len(set(seen)) == 2
    assert '654321' not in (accounts.state_dir(account['id']) / 'runner.log').read_text(encoding='utf-8')

def test_shutdown_reaps_all_children_even_when_catalogue_is_unavailable(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    manager = make_manager(accounts)
    for number in ('10001', '10002'):
        account = accounts.create(account_data(number))
        manager.start(account['id'])
        manager.workers[account['id']].updates.put(dict(type='finished', result=0, reason='done'))
    processes = [worker.process for worker in manager.workers.values()]

    def broken(*args, **kwargs):
        import sqlite3
        raise sqlite3.OperationalError('synthetic storage failure')

    monkeypatch.setattr(accounts, 'get', broken)
    monkeypatch.setattr(accounts, 'runtime', broken)
    manager.close()
    assert not manager.workers and all(not process.alive for process in processes)

def test_corrupt_task_stops_before_ocr_and_does_not_enter_restart_loop(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    directory = accounts.state_dir(account['id'])
    directory.mkdir()
    (directory / 'task.json').write_text('not json', encoding='utf-8')
    monkeypatch.setattr(module.signal, 'signal', lambda *args: None)

    def unexpected():
        raise AssertionError('OCR must not load for invalid state')

    monkeypatch.setattr('seu_reserve.app.load_recognizer', unexpected)
    updates = queue.Queue()
    module.worker_main(account, str(tmp_path), {}, queue.Queue(), updates, threading.Event())
    result = updates.get_nowait()
    assert result == dict(type='finished', result=1, reason='configuration_or_state_invalid')
    manager = make_manager(accounts)
    manager.start(account['id'])
    worker = manager.workers[account['id']]
    worker.updates.put(result)
    worker.process.alive = False
    manager.tick()
    assert not manager.retry_at and not accounts.get(account['id'])['desired']

def test_supervisor_alert_is_once_per_task_and_uses_account_recipient(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    sent = []

    def deliver(self, event, details=''):
        sent.append((self.recipient, event))

    monkeypatch.setattr(module.Mailer, '__call__', deliver)
    manager = make_manager(accounts, MAIL_SHARED)
    manager._alert(account)
    manager._alert(account)
    assert sent == [('only@example.com', 'task_failed')]
    assert accounts.checkpoint(account['id'])['health']['last_mail_status'] == 'accepted'

def test_plain_http_round_trip_with_login(tmp_path):
    import requests
    import uvicorn
    root = tmp_path / 'data'
    store, config = make_config_store(root, mode='server')
    accounts = Accounts(root)
    app = create_app(accounts, store, config=config)
    uv_config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='critical', access_log=False,
                               timeout_graceful_shutdown=1)
    server = uvicorn.Server(uv_config)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    address = f'http://127.0.0.1:{sock.getsockname()[1]}'
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        until(lambda: server.started)
        with requests.Session() as session:
            session.trust_env = False
            assert session.get(address + '/api/meta', timeout=3).status_code == 401
            login = session.post(address + '/api/login', json={'username': 'admin', 'password': ADMIN_PASSWORD}, timeout=3)
            assert login.status_code == 200
            session.headers['X-CSRF-Token'] = login.json()['csrf']
            meta = session.get(address + '/api/meta', timeout=3)
            assert meta.status_code == 200 and len(meta.json()['categories']) == 5
            created = session.post(address + '/api/accounts',
                                   json=account_data().model_dump(), timeout=3)
            assert created.status_code == 201
            assert SECRET not in created.text and 'password' not in created.json()
            listed = session.get(address + '/api/accounts', timeout=3)
            assert listed.status_code == 200 and len(listed.json()) == 1
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()
    assert not thread.is_alive()

def test_main_reports_safe_configuration_reasons(tmp_path, capsys, monkeypatch):
    import seu_reserve.web as web_module
    root = tmp_path / 'data'
    root.mkdir()
    monkeypatch.setattr(web_module, 'resolve_data_dir', lambda _arg=None, **_kw: root)
    cfg = root / 'config.json'

    cfg.write_text(json.dumps({'version': 2, 'mode': 'local', 'port': 0}), encoding='utf-8')
    assert main([]) == 1
    assert 'reason=invalid_port' in capsys.readouterr().out
    assert not (root / 'accounts.sqlite3').exists()

    cfg.write_text(json.dumps({'version': 2, 'mode': 'local', 'host': '0.0.0.0'}), encoding='utf-8')
    assert main([]) == 1
    assert 'reason=local_mode_requires_loopback' in capsys.readouterr().out

    cfg.write_text(json.dumps({'version': 2, 'unknown_field': 'SIMULATED_SECRET'}), encoding='utf-8')
    assert main([]) == 1
    output = capsys.readouterr().out
    assert 'reason=unknown_configuration_key' in output
    assert 'unknown_field' in output
    assert 'SIMULATED_SECRET' not in output

    cfg.write_text(json.dumps({'version': 99, 'mode': 'local'}), encoding='utf-8')
    assert main([]) == 1
    future_out = capsys.readouterr().out
    assert 'reason=unsupported_config_version' in future_out
    assert '99' in future_out

def test_main_reports_held_manager_lock(tmp_path, capfd, monkeypatch):
    import seu_reserve.web as web_module
    root = tmp_path / 'data'
    make_config_store(root, mode='server', host='127.0.0.1', port=18731)
    accounts = Accounts(root)
    holder = make_manager(accounts)
    holder.open()
    try:
        monkeypatch.setattr(web_module, 'resolve_data_dir', lambda _arg=None, **_kw: root)
        result = {}

        def run_main():
            result['code'] = main([])

        thread = threading.Thread(target=run_main, daemon=True)
        thread.start()
        thread.join(30)
        assert not thread.is_alive(), 'main hung instead of failing on a held manager lock'
        assert result['code'] == 1
        out = capfd.readouterr().out
        assert 'reason=manager_already_running' in out
        assert '--data-dir' in out
    finally:
        holder.close()

def test_delete_refuses_while_another_writer_holds_the_checkpoint(tmp_path):
    accounts = Accounts(tmp_path / 'data')
    account = accounts.create(account_data())
    directory = accounts.state_dir(account['id'])
    task = Task(directory, account['username'])
    try:
        task.data['status'] = 'scanning'
        task.save()
        with pytest.raises(ValueError, match='state_in_use'):
            accounts.delete(account['id'])
        assert accounts.get(account['id'])['deleting'] is False
        assert (directory / 'task.json').exists()
    finally:
        task.close()

def test_delete_marks_tombstone_and_holds_lock_through_cleanup(tmp_path, monkeypatch):
    from seu_reserve import accounts as module
    accounts = Accounts(tmp_path / 'data')
    account = accounts.create(account_data())
    directory = accounts.state_dir(account['id'])
    task = Task(directory, account['username'])
    task.data['status'] = 'scanning'
    task.save()
    task.close()
    observed = {}
    original = module.Accounts._remove_state_files

    def wrapper(self, target):
        observed['deleting'] = accounts.get(account['id'])['deleting']
        # A concurrent CLI writer must not be able to take the checkpoint lock mid-deletion.
        with pytest.raises(ValueError, match='state_in_use'):
            Task(target, account['username'])
        original(target)

    monkeypatch.setattr(module.Accounts, '_remove_state_files', wrapper)
    accounts.delete(account['id'])
    assert observed['deleting'] is True
    assert accounts.list() == []
    assert not directory.exists()

def test_read_only_account_environ_skips_mail_validation(tmp_path):
    accounts = Accounts(tmp_path / 'data')
    account = accounts.create(account_data(recipient='dest@example.com', mail_enabled=True))
    with pytest.raises(ValueError, match='mail_configuration_invalid'):
        account_environ(account, {})
    env = account_environ(account, {}, mail=False)
    assert env['SEU_USERNAME'] == '10001' and env['SEU_PASSWORD'] == SECRET
    assert not any(key.startswith(('SMTP_', 'MAIL_')) for key in env)

def test_delete_locks_before_a_missing_checkpoint(tmp_path, monkeypatch):
    from seu_reserve import accounts as module
    accounts = Accounts(tmp_path / 'data')
    account = accounts.create(account_data())
    directory = accounts.state_dir(account['id'])
    assert not (directory / 'task.json').exists()
    observed = {}
    original = module.Accounts._remove_state_files

    def wrapper(self, target):
        # A first CLI start must not be able to create task.json after the delete's file check.
        with pytest.raises(ValueError, match='state_in_use'):
            Task(target, account['username'])
        observed['locked'] = True
        original(target)

    monkeypatch.setattr(module.Accounts, '_remove_state_files', wrapper)
    accounts.delete(account['id'])
    assert observed.get('locked') is True
    assert accounts.list() == []
    assert not directory.exists()

@pytest.mark.parametrize('plaintext', [False, True])
def test_anonymous_access_csrf_logout_and_expiry(tmp_path, plaintext):
    admins = {'admin': ADMIN_PASSWORD} if plaintext else None
    with web_client(tmp_path, authenticated=False, admins=admins) as (client, accounts, manager):
        assert client.get('/').status_code == 200
        for path in ('meta', 'accounts', 'session'):
            denied = client.get('/api/' + path)
            assert denied.status_code == 401
            assert_hardened(denied)
        assert client.post('/api/accounts', json=account_data().model_dump()).status_code == 401
        login = client.post('/api/login', json={'username': 'admin', 'password': ADMIN_PASSWORD})
        assert login.status_code == 200
        assert 'HttpOnly' in login.headers['set-cookie'] and 'SameSite=strict' in login.headers['set-cookie']
        assert f'Max-Age={SESSION_SECONDS}' in login.headers['set-cookie']
        assert client.post('/api/accounts', json=account_data().model_dump()).status_code == 403
        client.headers['X-CSRF-Token'] = login.json()['csrf']
        assert client.post('/api/accounts', json=account_data().model_dump()).status_code == 201
        account = accounts.list()[0]
        manager.start(account['id'])
        assert client.post('/api/logout', json={}).status_code == 200
        assert manager.workers[account['id']].process.is_alive()
        assert client.get('/api/accounts').status_code == 401
        login = client.post('/api/login', json={'username': 'admin', 'password': ADMIN_PASSWORD})
        auth = client.app.state.administrators
        token = client.cookies.get(COOKIE_NAME)
        auth.sessions[token]['expires'] = 0
        assert client.get('/api/accounts').status_code == 401

def test_stale_configuration_does_not_stop_or_overwrite_running_account(web):
    client, accounts, manager = web
    payload = account_data().model_dump()
    created = client.post('/api/accounts', json=payload).json()
    identifier = created['id']
    payload['name'] = 'first update'
    updated = client.put('/api/accounts/' + identifier, json=payload)
    assert updated.status_code == 200 and updated.json()['revision'] == 1
    manager.start(identifier)
    worker = manager.workers[identifier]
    payload['name'] = 'stale update'
    rejected = client.put('/api/accounts/' + identifier, json=payload)
    assert rejected.status_code == 409 and rejected.json()['detail'] == 'configuration_conflict'
    assert manager.workers[identifier] is worker and worker.process.is_alive()
    assert accounts.get(identifier)['name'] == 'first update'

def test_snapshot_exposes_only_the_five_read_only_areas(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    now = time.time()
    activity_row = dict(
        wid='lecture-1', title='synthetic lecture',
        category='人文与科学素养系列讲座_心理健康', start=now + 300, end=now + 400,
        location='九龙湖校区', online=False, reservation_start=now + 100,
        reservation_end=now + 200, availability='candidate', taken=1, capacity=2,
        remaining=1, reserved=False, password=SECRET)
    mine_row = dict(
        wid='booked', title='synthetic lecture', category='人文与科学素养系列讲座_心理健康',
        start=now + 300, end=now + 400, location='九龙湖校区', online=True,
        status='reserved', counted=True, password=SECRET)
    run_log = [dict(at=now + index, kind='notice', message=f'msg {index}',
                    endpoint='queryActivityList.do', http_status=200, outcome='noted',
                    request_not_sent=False, private=SECRET) for index in range(50)]
    responses = {
        'vcode.do': dict(at=now, http_status=200, body_complete=True,
                         body={'code': 0, 'datas': 'data:image/png;base64,synthetic'},
                         private=SECRET),
        'not-an-endpoint.do': dict(at=now, http_status=200, body_complete=True,
                                   body={'secret': SECRET}),
    }
    task = Task(accounts.state_dir(account['id']), account['username'])
    task.data.update(status='scanning', activity='',
                     activities_snapshot=dict(at=now, rows=[activity_row]),
                     my_activities_snapshot=dict(at=now - 1, rows=[mine_row]),
                     run_log=run_log, school_responses=responses)
    task.save()
    task.close()
    manager = make_manager(accounts)
    snapshot = manager.snapshot(account)
    assert snapshot['activities']['at'] == now
    assert snapshot['activities']['rows'] == [{
        key: activity_row[key] for key in (
            'wid', 'title', 'category', 'start', 'end', 'location', 'online',
            'reservation_start', 'reservation_end', 'availability', 'taken',
            'capacity', 'remaining', 'reserved')}]
    assert snapshot['my_activities'] == dict(at=now - 1, rows=[{
        key: mine_row[key] for key in (
            'wid', 'title', 'category', 'start', 'end', 'location', 'online',
            'status', 'counted')}])
    assert snapshot['run_log'][-1]['message'] == 'msg 49'
    assert all('private' not in entry for entry in snapshot['run_log'])
    assert list(snapshot['school_responses']) == ['vcode.do']
    assert snapshot['school_responses']['vcode.do']['body']['datas'] == 'data:image/png;base64,synthetic'
    assert 'private' not in snapshot['school_responses']['vcode.do']
    for removed in ('reservations', 'protections', 'last_submission_reply', 'last_submission_error'):
        assert removed not in snapshot
    assert SECRET not in json.dumps(snapshot)
    other = manager.snapshot(accounts.create(account_data('10002')))
    assert other['activities'] is None and other['my_activities'] is None
    assert other['run_log'] == [] and other['school_responses'] == {}

def test_existing_catalogue_gains_revision_without_touching_checkpoint(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    task = Task(accounts.state_dir(account['id']), account['username'])
    task.data.update(status='scanning', activity='synthetic-activity')
    task.save()
    task.close()
    before = (accounts.state_dir(account['id']) / 'task.json').read_bytes()
    with accounts.connect() as db:
        db.execute('ALTER TABLE accounts DROP COLUMN revision')
    db.close()
    reopened = Accounts(tmp_path)
    assert reopened.get(account['id'])['revision'] == 0
    assert reopened.get(account['id'])['password'] == SECRET
    assert (accounts.state_dir(account['id']) / 'task.json').read_bytes() == before

def test_web_without_admin_configuration_refuses_before_creating_data(tmp_path, capsys, monkeypatch):
    import seu_reserve.web as web_module
    root = tmp_path / 'data'
    root.mkdir()
    (root / 'config.json').write_text(json.dumps({'version': 2, 'mode': 'server', 'admins': {}}), encoding='utf-8')
    monkeypatch.setattr(web_module, 'resolve_data_dir', lambda _arg=None, **_kw: root)
    assert main([]) == 1
    assert 'reason=admin_configuration_invalid' in capsys.readouterr().out
    assert not (root / 'accounts.sqlite3').exists()

def test_snapshot_views_are_local_snapshots_independent_of_health(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    directory = accounts.state_dir(account['id'])
    now = time.time()
    mine_row = dict(
        wid='booked', title='synthetic lecture', category='人文与科学素养系列讲座_心理健康',
        location='九龙湖校区', online=False, start=now + 300, end=now + 400,
        status='reserved', counted=True)
    task = Task(directory, account['username'])
    task.data['my_activities_snapshot'] = dict(at=now, rows=[mine_row])
    task.save()
    task.close()
    manager = make_manager(accounts)
    manager.start(account['id'])
    try:
        listed = manager.snapshot(account)
        assert listed['running'] is True
        # The console shows the local read-only snapshot; no stale/protection derivation exists.
        assert listed['my_activities']['at'] == now
        assert listed['my_activities']['rows'][0]['wid'] == 'booked'
        assert listed['activities'] is None
        assert 'reservations' not in listed and 'protections' not in listed and 'events' not in listed

        # A current error changes only health; the read-only views keep the school's last rows.
        task = Task(directory, account['username'])
        task.data['health'] = {'last_error': 'network_timeout', 'last_error_active': True,
                               'failure_count': 0}
        task.save()
        task.close()
        errored = manager.snapshot(account)
        assert errored['health']['last_error_active'] is True
        assert errored['my_activities'] == listed['my_activities']

        # A malformed view degrades to null instead of breaking the whole account list.
        task = Task(directory, account['username'])
        task.data['activities_snapshot'] = {'at': 'bad', 'rows': []}
        task.save()
        task.close()
        malformed = manager.snapshot(account)
        assert malformed['activities'] is None
        assert malformed['my_activities'] is not None
    finally:
        manager.close()

def test_console_reads_never_contact_the_school(web, monkeypatch):
    client, _, _ = web
    created = client.post('/api/accounts', json=account_data().model_dump())
    assert created.status_code == 201
    identifier = created.json()['id']

    def forbidden(*args, **kwargs):
        raise AssertionError('console pages must never contact the school')

    monkeypatch.setattr('requests.Session.request', forbidden)
    assert client.get('/').status_code == 200
    assert client.get('/api/meta').json()['campuses'] == CAMPUSES
    listed = client.get('/api/accounts')
    assert listed.status_code == 200 and listed.json()[0]['id'] == identifier

def test_created_account_options_are_forced_to_the_managed_policy(web):
    client, accounts, _ = web
    payload = account_data().model_dump()
    payload['options'] = dict(
        titles=['旧筛选'], categories=['人文与科学素养系列讲座_心理健康', '“SEU咖啡间”系列沙龙活动'],
        campuses=['九龙湖校区'], online=False, offline=True, trust_device=False, prewarm=False,
        captcha_prefetch=False, mail_success=False)
    created = client.post('/api/accounts', json=payload)
    assert created.status_code == 201, created.text
    body = created.json()
    assert set(body['options']) == {'categories', 'campuses', 'online', 'offline'}
    assert body['options'] == {'categories': payload['options']['categories'],
                               'campuses': ['九龙湖校区'], 'online': False, 'offline': True}
    saved = accounts.get(body['id'])
    assert saved['options']['titles'] == []
    assert all(saved['options'][key] is True for key in
               ('trust_device', 'prewarm', 'captcha_prefetch', 'mail_success'))

@pytest.mark.parametrize('changes, status, detail', [
    ({'password': ''}, 409, 'password_required'),
    ({'recipient': 'not-an-address'}, 422, 'invalid_request'),
    ({'options': {'categories': []}}, 422, 'invalid_request'),
])
def test_account_input_validation_never_writes_a_partial_account(web, changes, status, detail):
    client, accounts, manager = web
    payload = account_data().model_dump()
    payload.update(changes)
    response = client.post('/api/accounts', json=payload)
    assert response.status_code == status
    assert response.json() == {'detail': detail}
    assert accounts.list() == [] and manager.workers == {}

def test_login_shell_and_assets_are_public(tmp_path):
    with web_client(tmp_path, authenticated=False) as (client, _, _):
        page = client.get('/')
        assert page.status_code == 200
        assert 'name="viewport"' in page.text
        assert 'id="confirm-dialog"' in page.text
        assert '尚未同步' in page.text
        # Strict CSP sets style-src 'self' without 'unsafe-inline' on all responses (including
        # /assets/*), so the dual-theme logos are pre-rendered 256x256 RGBA PNGs rather than the
        # source Matplotlib SVGs that rely on inline <style>/style attributes.
        logo_bytes = {}
        for path, media_type in (('/assets/app.js', 'text/javascript'),
                                 ('/assets/style.css', 'text/css'),
                                 ('/assets/logo.png', 'image/png'),
                                 ('/assets/logo-dark.png', 'image/png')):
            asset = client.get(path)
            assert asset.status_code == 200
            assert asset.headers['content-type'].startswith(media_type)
            if media_type == 'image/png':
                logo_bytes[path] = asset.content
        import io
        from PIL import Image
        assert logo_bytes['/assets/logo.png'] != logo_bytes['/assets/logo-dark.png']
        for content in logo_bytes.values():
            with Image.open(io.BytesIO(content)) as image:
                assert image.size == (256, 256) and image.mode == 'RGBA'
                for corner in ((0, 0), (255, 0), (0, 255), (255, 255)):
                    assert image.getpixel(corner)[3] == 0

def test_oversized_chunked_body_is_rejected_on_received_bytes(tmp_path):
    import uvicorn

    root = tmp_path / 'data'
    store, config = make_config_store(root, mode='server')
    accounts = Accounts(root)
    app = create_app(accounts, store, config=config)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='critical',
                            access_log=False, timeout_graceful_shutdown=1)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        until(lambda: server.started)
        # A chunked request can declare a tiny Content-Length; h11 prefers Transfer-Encoding, so
        # the body actually delivered is what must be capped.
        body = json.dumps({'username': 'admin', 'password': ADMIN_PASSWORD}).encode()
        body += b' ' * (131133 - len(body))
        # Send headers plus just enough of the declared chunk to cross the cap, then read the
        # rejection before sending the rest; the server closes without draining the socket, so a
        # connection reset is expected on some platforms and must not hide the response.
        head = (f'POST /api/login HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
                f'Content-Type: application/json\r\nOrigin: http://127.0.0.1:{port}\r\n'
                f'Content-Length: 1\r\nTransfer-Encoding: chunked\r\n'
                f'Connection: close\r\n\r\n').encode()
        partial = head + f'{len(body):X}\r\n'.encode() + body[:70000]
        response = b''
        for attempt in range(3):
            response = b''
            with socket.create_connection(('127.0.0.1', port), timeout=5) as client:
                client.sendall(partial)
                try:
                    while True:
                        part = client.recv(65536)
                        if not part:
                            break
                        response += part
                except ConnectionResetError:
                    pass
            if b'413' in response.split(b'\r\n', 1)[0]:
                break
        assert b'413' in response.split(b'\r\n', 1)[0]
        assert b'request_too_large' in response
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()
    assert not thread.is_alive()

def test_frontend_modern_accessibility_dark_mode_and_asset_cleanup(web):
    client, _, _ = web
    assert client.get('/assets/landscape.png').status_code == 404
    assert not (Path(__file__).resolve().parents[1] / 'scripts' / 'render_brand.py').exists()

    page = client.get('/').text
    assert '<meta name="color-scheme" content="light dark">' in page
    assert '<link rel="icon" href="/assets/logo.png" type="image/png" sizes="256x256">' in page
    assert '<link rel="icon" href="/assets/logo-dark.png" type="image/png" sizes="256x256" media="(prefers-color-scheme: dark)">' in page
    assert page.count('<picture ') == 2 and page.count('srcset="/assets/logo-dark.png"') == 2
    repo_url = 'https://github.com/MuZiJin701/seu-lecture-reserve-http'
    login_section, dashboard_section = page.split('id="dashboard"', 1)
    assert repo_url not in login_section
    sidebar_section = dashboard_section.split('</aside>', 1)[0]
    assert repo_url in sidebar_section
    assert 'target="_blank" rel="noopener noreferrer"' in sidebar_section
    assert 'GitHub 项目仓库' in sidebar_section
    svg_fragment = sidebar_section.split('<svg', 1)[1].split('</svg>', 1)[0]
    assert 'style=' not in svg_fragment and '<style' not in svg_fragment
    assert page.count('<main') == 1 and page.count('</main>') == 1
    assert 'popover="manual"' in page and 'id="toast-close"' in page
    assert '<form method="dialog"' in page
    assert '邮件通知' in page and '重大告警邮件' not in page
    assert '<i class="dot" aria-hidden="true">' in page
    assert '<i class="dot amber" aria-hidden="true">' in page
    assert 'surface-card' in page and 'class="glass' not in page and ' glass' not in page
    challenge_section = page.split('id="challenge-dialog"', 1)[1].split('</dialog>', 1)[0]
    assert 'id="challenge-status"' in challenge_section
    for field_id in ('login-username', 'login-password', 'account-name', 'account-username',
                     'account-password', 'account-recipient', 'opt-online', 'opt-offline', 'sms-code'):
        assert f'for="{field_id}"' in page

    css = client.get('/assets/style.css').text
    assert 'color-scheme: light dark' in css
    assert 'light-dark(' in css
    assert '@media (prefers-color-scheme: dark)' in css
    assert '.response-summary::before' in css
    assert ':user-invalid' in css
    assert 'scrollbar-width' not in css
    assert '--logo-plate' not in css
    assert not re.search(r'font-size\s*:\s*[^;}]*px', css, re.IGNORECASE)

    js = client.get('/assets/app.js').text
    assert 'visibilitychange' in js
    assert 'Asia/Shanghai' in js
    assert 'challenge-status' in js
    assert 'busyActions' in js
    assert r'data:image\/(?:png|jpeg|gif|webp);base64,' in js and 'svg+xml' not in js

@pytest.fixture(scope='module')
def shared():
    return {'alice': hash_password('synthetic-password')}

def test_hash_has_random_salt_and_validates_password(shared):
    first = shared['alice']
    second = hash_password('synthetic-password')
    assert first != second and HASH_PATTERN.fullmatch(second)
    auth = Administrators(shared)
    with pytest.raises(ValueError, match='login_rejected'):
        auth.login('alice', 'wrong', 'local')
    with pytest.raises(ValueError, match='login_rejected'):
        auth.login('unknown', 'synthetic-password', 'local')
    token, session = auth.login('alice', 'synthetic-password', 'local')
    assert auth.session(token) == session and session['username'] == 'alice'

@pytest.mark.parametrize('raw_admins', [{}, [], '{"a":""}', {'a': ''}, {'a': None},
                                          {'a': 'x' * 1025}, {'a': 'pbkdf2_sha256$broken'}])
def test_invalid_or_missing_admins_never_enable_anonymous_access(raw_admins):
    with pytest.raises(ValueError, match='admin_configuration_invalid'):
        Administrators(raw_admins)

def test_plaintext_and_hash_admins_load_from_config_json_without_rewriting(tmp_path, shared):
    password = "测试 # ${KEEP_LITERAL} $ space \"quote\" 'single' \\path"
    admins = {'plain': password, 'alice': shared['alice']}
    root = tmp_path / 'data'
    root.mkdir()
    config_path = root / 'config.json'
    original = json.dumps({'version': 2, 'mode': 'server', 'admins': admins}, ensure_ascii=False, indent=2)
    config_path.write_text(original, encoding='utf-8')
    loaded, _ = ConfigStore(root).load()
    auth = Administrators(loaded.admins)
    assert all(HASH_PATTERN.fullmatch(value) for value in auth.admins.values())
    assert auth.admins['plain'] != password and config_path.read_text(encoding='utf-8') == original
    assert auth.login('plain', password, 'local')[1]['username'] == 'plain'
    assert auth.login('alice', 'synthetic-password', 'local')[1]['username'] == 'alice'
    with pytest.raises(ValueError, match='login_rejected'):
        auth.login('plain', 'wrong', 'local')

def test_fixed_expiry_multiple_browsers_logout_and_restart(shared):
    now = [10.0]
    auth = Administrators(shared, clock=lambda: now[0])
    first, _ = auth.login('alice', 'synthetic-password', 'local')
    second, _ = auth.login('alice', 'synthetic-password', 'local')
    auth.logout(first)
    assert auth.session(first) is None and auth.session(second) is not None
    now[0] += SESSION_SECONDS - 1
    assert auth.session(second) is not None
    now[0] += 1
    assert auth.session(second) is None
    token, _ = auth.login('alice', 'synthetic-password', 'local')
    assert Administrators(shared).session(token) is None
    auth.clear()
    assert auth.session(token) is None

def test_login_attempts_are_bounded_and_cool_down(shared):
    now = [1.0]
    auth = Administrators(shared, clock=lambda: now[0])
    for _ in range(5):
        with pytest.raises(ValueError, match='login_rejected'):
            auth.login('alice', 'wrong', 'local')
    with pytest.raises(ValueError, match='login_rate_limited'):
        auth.login('alice', 'synthetic-password', 'local')
    now[0] += 60
    assert auth.login('alice', 'synthetic-password', 'local')[0]

def test_password_hash_command_needs_no_config(tmp_path, monkeypatch, capsys):
    from seu_reserve import web
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web, 'getpass', lambda label: 'synthetic-password')
    assert web.main(['--hash-password']) == 0
    output = capsys.readouterr().out.strip()
    assert HASH_PATTERN.fullmatch(output) and 'synthetic-password' not in output
    assert not list(tmp_path.iterdir())

def test_repeated_successful_logins_never_consume_the_failure_budget(shared):
    now = [100.0]
    auth = Administrators(shared, clock=lambda: now[0])
    tokens = [auth.login('alice', 'synthetic-password', 'local')[0] for _ in range(6)]
    assert len(set(tokens)) == 6
    assert not list(auth.attempts)

def test_a_successful_login_clears_this_sources_failed_attempts(shared):
    now = [100.0]
    auth = Administrators(shared, clock=lambda: now[0])
    for _ in range(4):
        with pytest.raises(ValueError, match='login_rejected'):
            auth.login('alice', 'wrong', 'local')
    auth.login('alice', 'synthetic-password', 'local')
    assert not any(address == 'local' for _, address in auth.attempts)
    # Four failures before the success plus four after would exceed the cap if they were not reset.
    for _ in range(4):
        with pytest.raises(ValueError, match='login_rejected'):
            auth.login('alice', 'wrong', 'local')
    with pytest.raises(ValueError, match='login_rejected'):
        auth.login('alice', 'wrong', 'local')
    with pytest.raises(ValueError, match='login_rate_limited'):
        auth.login('alice', 'synthetic-password', 'local')

def test_global_failure_budget_refuses_a_brand_new_source(shared, monkeypatch):
    import seu_reserve.admin as module
    # 600k PBKDF2 rounds per attempt would make 100 real failures take tens of seconds; the
    # counting logic is what this test pins, the digest comparison is covered elsewhere.
    monkeypatch.setattr(module.hashlib, 'pbkdf2_hmac', lambda *args: b'\x00' * 32)
    now = [10.0]
    auth = Administrators(shared, clock=lambda: now[0])
    for index in range(100):
        with pytest.raises(ValueError, match='login_rejected'):
            auth.login('alice', 'wrong', f'198.51.100.{index}')
    assert len(auth.attempts) == 100
    with pytest.raises(ValueError, match='login_rate_limited'):
        auth.login('alice', 'synthetic-password', '203.0.113.7')

def test_web_login_rate_limit_response_carries_retry_after(tmp_path, shared, monkeypatch):
    import seu_reserve.admin as module
    from fastapi.testclient import TestClient
    from seu_reserve.accounts import Accounts
    from seu_reserve.manager import Manager
    from seu_reserve.web import create_app
    monkeypatch.setattr(module.hashlib, 'pbkdf2_hmac', lambda *args: b'\x00' * 32)
    root = tmp_path / 'data'
    store, config = make_config_store(root, mode='server', admins=shared)
    accounts = Accounts(root)
    app = create_app(accounts, store, config=config, manager=Manager(accounts, {}))
    with TestClient(app, base_url='http://testserver') as client:
        for _ in range(5):
            rejected = client.post('/api/login', json={'username': 'alice', 'password': 'wrong'})
            assert rejected.status_code == 401
            assert rejected.json() == {'detail': 'login_rejected'}
        limited = client.post('/api/login', json={'username': 'alice', 'password': 'synthetic-password'})
        assert limited.status_code == 429
        assert limited.json() == {'detail': 'login_rate_limited'}
        assert limited.headers['retry-after'] == '60'

def test_create_app_reuses_an_injected_administrators_instance(tmp_path, shared):
    from fastapi.testclient import TestClient
    from seu_reserve.accounts import Accounts
    from seu_reserve.manager import Manager
    from seu_reserve.web import create_app
    root = tmp_path / 'data'
    store, config = make_config_store(root, mode='server', admins=shared)
    accounts = Accounts(root)
    auth = Administrators(shared)
    app = create_app(accounts, store, config=config, manager=Manager(accounts, {}), administrators=auth)
    assert app.state.administrators is auth
    with TestClient(app, base_url='http://testserver') as client:
        login = client.post('/api/login', json={'username': 'alice', 'password': 'synthetic-password'})
        assert login.status_code == 200
        assert auth.session(client.cookies.get(COOKIE_NAME)) is not None
        assert client.get('/api/accounts').json() == []

def test_concurrent_failed_logins_cannot_exceed_the_source_budget(shared, monkeypatch):
    import threading

    import seu_reserve.admin as admin_module

    now = [1000.0]
    auth = Administrators(shared, clock=lambda: now[0])
    barrier = threading.Barrier(12)
    results = []
    calls = [0]
    real = admin_module.hashlib.pbkdf2_hmac

    def counted(*args, **kwargs):
        calls[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(admin_module.hashlib, 'pbkdf2_hmac', counted)
    lock = threading.Lock()

    def attempt():
        barrier.wait()
        try:
            auth.login('alice', 'wrong', '10.0.0.9')
            outcome = 'ok'
        except ValueError as exc:
            outcome = str(exc)
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=attempt) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert calls[0] == 5
    assert results.count('login_rejected') == 5
    assert results.count('login_rate_limited') == 7
    assert auth.pending_total == 0 and auth.pending == {}

def test_manager_refuses_while_a_cli_run_holds_the_checkpoint(tmp_path):
    accounts = Accounts(tmp_path / 'data')
    account = accounts.create(account_data())
    manager = make_manager(accounts)
    checkpoint = Task(accounts.state_dir(account['id']), account['username'])
    try:
        with pytest.raises(ValueError, match='state_in_use'):
            manager.start(account['id'])
        with pytest.raises(ValueError, match='state_in_use'):
            manager.stop(account['id'])
        with pytest.raises(ValueError, match='state_in_use'):
            manager.update(account['id'], account_data().model_copy(update={'name': '不应写入'}))
        with pytest.raises(ValueError, match='state_in_use'):
            manager.delete(account['id'])
        saved = accounts.get(account['id'])
        # update must refuse before it writes the rename or restarts anything.
        assert saved['name'] == '测试账号 10001'
        assert saved['revision'] == 0
        assert saved['desired'] is False and saved['deleting'] is False
        assert manager.workers == {} and manager.retries == {} and manager.retry_at == {}
        assert (accounts.state_dir(account['id']) / 'task.json').exists()
    finally:
        checkpoint.close()
    # Once the external run releases the checkpoint, the web supervisor may start again.
    manager.start(account['id'])
    assert account['id'] in manager.workers
    manager.stop(account['id'])
    assert manager.workers == {}
    manager.close()

def test_web_api_maps_an_external_checkpoint_lock_to_409_state_in_use(tmp_path):
    with web_client(tmp_path) as (client, accounts, manager):
        created = client.post('/api/accounts', json=account_data().model_dump())
        assert created.status_code == 201
        identifier = created.json()['id']
        checkpoint = Task(accounts.state_dir(identifier), '10001')
        try:
            payload = account_data().model_dump()
            payload['name'] = '不应写入'
            for method, path, body in (
                    ('PUT', '/api/accounts/' + identifier, payload),
                    ('POST', f'/api/accounts/{identifier}/start', {}),
                    ('POST', f'/api/accounts/{identifier}/stop', {})):
                response = client.request(method, path, json=body)
                assert response.status_code == 409
                assert response.json() == {'detail': 'state_in_use'}
            saved = accounts.get(identifier)
            assert saved['name'] != '不应写入' and saved['revision'] == 0
            assert saved['desired'] is False
            listed = client.get('/api/accounts').json()
            assert listed[0]['external_running'] is True and listed[0]['running'] is True
            assert manager.workers == {}
        finally:
            checkpoint.close()
        assert client.post(f'/api/accounts/{identifier}/start', json={}).status_code == 200
        assert identifier in manager.workers
        assert client.post(f'/api/accounts/{identifier}/stop', json={}).status_code == 200
        assert manager.workers == {}

def test_external_lock_exit_does_not_burn_the_restart_budget_or_alert(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    now = [1000.0]
    manager = make_manager(accounts, MAIL_SHARED, clock=lambda: now[0])
    alerts = []
    monkeypatch.setattr(manager, '_alert_async', alerts.append)
    manager.start(account['id'])
    manager.retries[account['id']] = 2
    worker = manager.workers[account['id']]
    worker.updates.put(dict(type='finished', result=1, reason='state_in_use'))
    worker.process.alive = False
    manager.tick()
    saved = accounts.get(account['id'])
    assert saved['desired'] is False and saved['error'] == 'state_in_use'
    assert manager.retries[account['id']] == 2  # no extra restart attempt consumed
    assert account['id'] not in manager.retry_at and manager.workers == {}
    assert alerts == []
    assert manager.snapshot(account)['restart_count'] == 2

def test_start_failure_on_an_external_checkpoint_lock_clears_intent(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    accounts.runtime(account['id'], desired=True)
    manager = make_manager(accounts)
    alerts = []
    monkeypatch.setattr(manager, '_alert_async', alerts.append)
    checkpoint = Task(accounts.state_dir(account['id']), account['username'])
    try:
        with pytest.raises(ValueError, match='state_in_use'):
            manager.start(account['id'])
        manager._start_or_retry(account['id'], manual=False)
        saved = accounts.get(account['id'])
        assert saved['desired'] is False and saved['error'] == 'state_in_use'
        assert account['id'] not in manager.retry_at
        assert manager.retries.get(account['id'], 0) == 0
        assert alerts == []
    finally:
        checkpoint.close()

def test_retry_that_meets_an_external_checkpoint_lock_stops_retrying(tmp_path, monkeypatch):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    now = [500.0]
    manager = make_manager(accounts, MAIL_SHARED, clock=lambda: now[0])
    alerts = []
    monkeypatch.setattr(manager, '_alert_async', alerts.append)
    manager.start(account['id'])
    manager.workers[account['id']].process.alive = False
    manager.tick()
    assert manager.retries[account['id']] == 1
    assert manager.retry_at[account['id']] == 505.0
    checkpoint = Task(accounts.state_dir(account['id']), account['username'])
    try:
        now[0] += 5
        manager.tick()
        saved = accounts.get(account['id'])
        assert saved['desired'] is False and saved['error'] == 'state_in_use'
        assert manager.retries[account['id']] == 1  # the lock is not another crash
        assert manager.retry_at == {} and manager.workers == {}
        assert alerts == []
    finally:
        checkpoint.close()

def _real_locking_worker(account, root, shared, commands, updates, stopped):
    """Own worker stand-in that really holds the account checkpoint lock, like the Web worker."""
    from pathlib import Path
    from seu_reserve.accounts import Accounts
    from seu_reserve.state import Task
    accounts = Accounts(Path(root))
    checkpoint = Task(accounts.state_dir(account['id']), account['username'])
    updates.put({'type': 'started'})
    while not stopped.wait(0.05):
        pass
    checkpoint.close()
    updates.put({'type': 'finished', 'result': 0, 'reason': 'stopped'})

def test_saving_a_running_web_account_restarts_it_instead_of_refusing(tmp_path):
    import time
    from seu_reserve.manager import Manager
    from seu_reserve.state import task_running

    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = Manager(accounts, {}, target=_real_locking_worker)
    manager.start(account['id'])
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not task_running(accounts.state_dir(account['id'])):
            time.sleep(0.05)
        # The manager's own live worker owns the checkpoint lock; saving must still work.
        assert task_running(accounts.state_dir(account['id']))
        saved = manager.update(account['id'], account_data().model_copy(update={'name': '运行中改名'}))
        assert saved['name'] == '运行中改名'
        assert accounts.get(account['id'])['revision'] == 1
        assert account['id'] in manager.workers
    finally:
        manager.close()

def test_configuration_write_happens_under_the_checkpoint_lock(tmp_path, monkeypatch):
    from seu_reserve.state import hold_checkpoint, task_running

    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = Manager(accounts, {}, target=_real_locking_worker)
    manager.start(account['id'])
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not task_running(accounts.state_dir(account['id'])):
            time.sleep(0.05)
        recorded = {}
        original_update = accounts.update

        def checking_update(identifier, data):
            recorded['locked'] = task_running(accounts.state_dir(identifier))
            return original_update(identifier, data)

        monkeypatch.setattr(accounts, 'update', checking_update)
        saved = manager.update(account['id'], account_data().model_copy(update={'name': '持锁写入'}))
        assert saved['name'] == '持锁写入'
        assert recorded['locked'] is True
    finally:
        manager.close()

def _external_lock_worker(account, root, hold, result):
    """Separate process that tries to own the checkpoint like a CLI `--account` run."""
    from pathlib import Path
    from seu_reserve.accounts import Accounts
    from seu_reserve.state import Task
    accounts = Accounts(Path(root))
    try:
        checkpoint = Task(accounts.state_dir(account['id']), account['username'])
    except ValueError as exc:
        result.put(str(exc))
        return
    result.put('locked')
    hold.wait(20)
    checkpoint.close()

def test_external_lock_taken_between_check_and_write_blocks_the_write(tmp_path, monkeypatch):
    import multiprocessing

    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = Manager(accounts, {}, target=_real_locking_worker)
    manager.start(account['id'])
    context = multiprocessing.get_context('spawn')
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not task_running(accounts.state_dir(account['id'])):
            time.sleep(0.05)
        original_update = accounts.update
        recorded = {}

        def update_racing_with_a_cli(identifier, data):
            # The CLI starts exactly after the manager's check and before the write. Holding the
            # checkpoint lock across the write is what must keep it out until the save is done.
            hold, result = context.Event(), context.Queue()
            process = context.Process(
                target=_external_lock_worker, args=(account, str(tmp_path), hold, result))
            process.start()
            recorded['outcome'] = result.get(timeout=20)
            try:
                return original_update(identifier, data)
            finally:
                hold.set()
                process.join(20)

        monkeypatch.setattr(accounts, 'update', update_racing_with_a_cli)
        saved = manager.update(account['id'], account_data().model_copy(update={'name': '持锁写入'}))
        assert recorded['outcome'] == 'state_in_use'
        assert saved['name'] == '持锁写入' and saved['revision'] == 1
    finally:
        manager.close()

def test_saving_when_the_cli_takes_the_checkpoint_drops_the_start_intent(tmp_path, monkeypatch):
    import seu_reserve.manager as module

    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = Manager(accounts, {}, target=_real_locking_worker)
    manager.start(account['id'])
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not task_running(accounts.state_dir(account['id'])):
            time.sleep(0.05)

        def cli_wins(_directory):
            raise ValueError('state_in_use')

        # The CLI takes the checkpoint after the worker stopped but before the configuration write.
        monkeypatch.setattr(module, 'hold_checkpoint', cli_wins)
        with pytest.raises(ValueError, match='state_in_use'):
            manager.update(account['id'], account_data().model_copy(update={'name': '不应保存'}))
        saved = accounts.get(account['id'])
        assert saved['name'] == '测试账号 10001' and saved['revision'] == 0
        # No worker and no retry would leave desired=True stuck; the intent must be dropped.
        assert saved['desired'] is False and saved['error'] == 'state_in_use'
        assert manager.workers == {} and manager.retry_at == {}
        assert manager.retries.get(account['id'], 0) == 0
    finally:
        manager.close()

def test_snapshot_reports_an_unsafe_account_directory_as_invalid(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = make_manager(accounts)
    target = tmp_path / 'elsewhere'
    target.mkdir()
    link = accounts.state_dir(account['id'])
    if os.name == 'nt':
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            pytest.skip('creating a junction requires local command availability')
    else:
        link.symlink_to(target, target_is_directory=True)
    # One broken account directory must not turn the whole account list into an error.
    snapshot = manager.snapshot(account)
    assert snapshot['status'] == 'invalid'
    assert snapshot['running'] is False

def test_delete_drops_the_account_bookkeeping(tmp_path):
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    manager = make_manager(accounts)
    manager.retries[account['id']] = 2
    manager.retry_at[account['id']] = 999.0
    manager.delete(account['id'])
    assert account['id'] not in manager.operations
    assert account['id'] not in manager.retries
    assert account['id'] not in manager.retry_at

def test_slow_alert_mail_does_not_block_stop(tmp_path, monkeypatch):
    import seu_reserve.manager as module

    accounts = Accounts(tmp_path)
    account = accounts.create(account_data(recipient='only@example.com', mail_enabled=True))
    sent = []

    def slow_deliver(self, event, details=''):
        time.sleep(2)
        sent.append(event)

    monkeypatch.setattr(module.Mailer, '__call__', slow_deliver)
    manager = make_manager(accounts, MAIL_SHARED)
    manager.start(account['id'])
    thread = threading.Thread(target=manager._alert, args=(account,))
    thread.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                if 'task_failed' in (accounts.checkpoint(account['id']).get('alerts') or {}):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        started = time.time()
        manager.stop(account['id'])
        assert time.time() - started < 1.0
    finally:
        thread.join(10)
        manager.close()
    assert sent == ['task_failed']
    assert accounts.checkpoint(account['id'])['health']['last_mail_status'] == 'accepted'


def test_worker_main_rotates_oversized_runner_log_into_single_prev_backup(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    log = accounts.state_dir(account['id']) / 'runner.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    prev = accounts.state_dir(account['id']) / 'runner.log.prev'
    old_content = 'old runner line\n'
    log.write_text(old_content, encoding='utf-8')
    prev.write_text('stale prev\n', encoding='utf-8')

    monkeypatch.setattr(module, 'RUNNER_LOG_MAX_BYTES', 5)
    monkeypatch.setattr(module.signal, 'signal', lambda *args: None)
    monkeypatch.setattr('seu_reserve.app.load_recognizer', lambda: lambda _: '1234')
    monkeypatch.setattr(module, 'run', lambda settings, **kwargs: (print('new runner line'), 0)[1])

    updates = queue.Queue()
    module.worker_main(account, str(tmp_path), {}, queue.Queue(), updates, threading.Event())
    assert prev.read_text(encoding='utf-8') == old_content
    assert 'new runner line' in log.read_text(encoding='utf-8')
    assert updates.get_nowait()['result'] == 0


def test_web_starts_without_system_timezone_data(tmp_path):
    env = {**os.environ, 'PYTHONTZPATH': ''}
    result = subprocess.run([sys.executable, '-m', 'seu_reserve.web', '--help'], cwd=tmp_path,
                            env=env, input='', capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '--hash-password' in result.stdout
    assert '--open' in result.stdout
    assert '--version' in result.stdout
    assert '-v' in result.stdout
    assert '--paths' in result.stdout
    assert '--data-dir' in result.stdout
    for removed in ('--config', '--server', '--host', '--port'):
        assert removed not in result.stdout


def test_cli_version_paths_and_rejected_legacy_flags(tmp_path):
    import tomllib
    pyproject_version = tomllib.loads(
        (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text(encoding='utf-8')
    )['project']['version']
    assert __version__ == pyproject_version

    home = tmp_path / 'home'
    home.mkdir()
    env = {**os.environ, 'HOME': str(home), 'USERPROFILE': str(home), 'PYTHONUTF8': '1'}

    for flag in ('--version', '-v'):
        ver = subprocess.run([sys.executable, '-m', 'seu_reserve.web', flag], cwd=tmp_path,
                             env=env, capture_output=True, text=True, timeout=10)
        assert ver.returncode == 0
        assert ver.stdout.strip() == f'seu-reserve {__version__}'

    # --paths works before first run without creating any directories or files.
    paths = subprocess.run([sys.executable, '-m', 'seu_reserve.web', '--paths'], cwd=tmp_path,
                           env=env, capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert paths.returncode == 0, paths.stderr
    expected_default = (home / '.seu-reserve').resolve()
    assert str(expected_default) in paths.stdout
    assert str(expected_default / 'config.json') in paths.stdout
    assert 'runner.log' in paths.stdout
    assert 'diagnostics.jsonl' in paths.stdout
    assert not expected_default.exists()

    # --data-dir relative path resolves from CWD and works with --paths even with broken or v1 config.
    rel_dir = tmp_path / 'rel-data'
    rel_dir.mkdir()
    broken_cfg = rel_dir / 'config.json'
    broken_cfg.write_text('{not-valid-json', encoding='utf-8')
    rel_paths = subprocess.run(
        [sys.executable, '-m', 'seu_reserve.web', '--data-dir', './rel-data', '--paths'],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding='utf-8', timeout=10,
    )
    assert rel_paths.returncode == 0, rel_paths.stderr
    assert str(rel_dir.resolve()) in rel_paths.stdout
    assert broken_cfg.read_text(encoding='utf-8') == '{not-valid-json'
    assert not (rel_dir / 'accounts.sqlite3').exists()
    assert not (rel_dir / 'manager.lock').exists()

    # --paths does NOT upgrade a legacy v1 config.json.
    v1_raw = json.dumps({'version': 1, 'mode': 'local'})
    broken_cfg.write_text(v1_raw, encoding='utf-8')
    v1_paths = subprocess.run(
        [sys.executable, '-m', 'seu_reserve.web', '--data-dir', str(rel_dir), '--paths'],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding='utf-8', timeout=10,
    )
    assert v1_paths.returncode == 0
    assert broken_cfg.read_text(encoding='utf-8') == v1_raw

    for flag in ('--config', '--server', '--host', '--port'):
        rejected = subprocess.run([sys.executable, '-m', 'seu_reserve.web', flag], cwd=tmp_path,
                                  capture_output=True, text=True, timeout=10)
        assert rejected.returncode == 2


def test_independent_data_dirs_can_run_simultaneous_managers(tmp_path):
    first_dir = tmp_path / 'instance-a'
    second_dir = tmp_path / 'instance-b'
    first = make_manager(Accounts(first_dir))
    second = make_manager(Accounts(second_dir))
    first.open()
    try:
        second.open()
        second.close()
    finally:
        first.close()


def test_windows_outside_home_warning_is_printed_without_blocking_startup(tmp_path, capsys, monkeypatch):
    import seu_reserve.web as web_module
    import uvicorn

    outside = tmp_path / 'outside-data'
    fake_home = tmp_path / 'fake-home'
    fake_home.mkdir()
    monkeypatch.setattr(web_module, 'resolve_data_dir', lambda _arg=None, **_kw: outside)
    monkeypatch.setattr(web_module, 'is_outside_home', lambda path: path == outside)
    monkeypatch.setattr(web_module.sys, 'platform', 'win32')

    ran = []

    class FakeServer:
        started = True

        def __init__(self, _cfg):
            pass

        def run(self, sockets=None):
            ran.append(sockets)

    monkeypatch.setattr(uvicorn, 'Server', FakeServer)
    assert web_module.main(['--data-dir', str(outside)]) == 0
    out = capsys.readouterr().out
    assert '用户主目录之外' in out
    assert len(ran) == 1


def test_worker_main_rotates_runner_log_during_runtime(tmp_path, monkeypatch):
    import seu_reserve.manager as module
    accounts = Accounts(tmp_path)
    account = accounts.create(account_data())
    log = accounts.state_dir(account['id']) / 'runner.log'
    prev = accounts.state_dir(account['id']) / 'runner.log.prev'

    def emit_many_lines(settings, **kwargs):
        print('runtime-line-one-00001')
        print('runtime-line-two-00002')
        print('runtime-line-three-003')
        return 0

    monkeypatch.setattr(module, 'RUNNER_LOG_MAX_BYTES', 20)
    monkeypatch.setattr(module.signal, 'signal', lambda *args: None)
    monkeypatch.setattr('seu_reserve.app.load_recognizer', lambda: lambda _: '1234')
    monkeypatch.setattr(module, 'run', emit_many_lines)

    updates = queue.Queue()
    module.worker_main(account, str(tmp_path), {}, queue.Queue(), updates, threading.Event())
    assert updates.get_nowait()['result'] == 0
    assert prev.read_text(encoding='utf-8') == 'runtime-line-two-00002\n'
    assert log.read_text(encoding='utf-8') == 'runtime-line-three-003\n'


def test_local_mode_launch_token_dns_rebinding_and_ui_controls(tmp_path):
    with web_client(tmp_path, authenticated=False, mode='local') as (client, _, _):
        assert client.get('/api/meta').status_code == 401
        assert client.get('/api/meta').json() == {'detail': 'local_token_required'}
        assert client.post('/api/login', json={'username': 'a', 'password': 'b'}).status_code == 401
        assert client.post('/api/logout', json={}).status_code == 401

        bad_host = client.get('/', headers={'Host': 'evil.example:8080'})
        assert bad_host.status_code == 403 and bad_host.json() == {'detail': 'host_rejected'}

        bad_token = client.get('/?token=wrong-token')
        assert bad_token.status_code == 403 and bad_token.json() == {'detail': 'local_token_required'}

        token = client.app.state.local_auth.launch_token
        redirect = client.get('/?token=' + token, follow_redirects=False)
        assert redirect.status_code == 303 and redirect.headers['location'] == '/'
        assert redirect.headers['referrer-policy'] == 'no-referrer'
        assert 'HttpOnly' in redirect.headers['set-cookie']
        assert 'SameSite=strict' in redirect.headers['set-cookie']

        session = client.get('/api/session')
        assert session.status_code == 200
        assert session.json()['mode'] == 'local'
        assert session.json()['username'] == 'local'

        # CSRF protection remains active in local mode, and login/logout routes return 404 once authenticated.
        assert client.post('/api/accounts', json=account_data().model_dump()).status_code == 403
        client.headers['X-CSRF-Token'] = session.json()['csrf']
        assert client.post('/api/login', json={'username': 'a', 'password': 'b'}).status_code == 404
        assert client.post('/api/logout', json={}).status_code == 404
        created = client.post('/api/accounts', json=account_data().model_dump())
        assert created.status_code == 201

        html = client.get('/').text
        assert 'id="settings-button" class="secondary settings-trigger"' in html
        assert 'id="settings-dialog"' in html
        assert 'id="settings-advanced"' in html
        assert 'command="close" commandfor="settings-dialog"' in html
        assert 'id="local-auth-hint"' in html
        assert 'role="dialog"' not in html and 'aria-modal' not in html


def test_settings_api_updates_config_json_and_hot_restarts_workers(tmp_path):
    with web_client(tmp_path, shared=MAIL_SHARED, mode='local') as (client, accounts, manager):
        account = accounts.create(account_data())
        manager.start(account['id'])
        first_worker = manager.workers[account['id']]

        current = client.get('/api/settings')
        assert current.status_code == 200
        view = current.json()
        assert view['mode'] == 'local'
        assert 'data_source' not in view
        assert view['data_dir']
        assert view['smtp']['has_password'] is True
        assert 'password' not in view['smtp']
        assert 'synthetic-mail-secret' not in current.text
        assert 'admins' not in view

        # Keep existing password when left empty; change gateway IP triggers safe worker restart.
        update = client.put('/api/settings', json={
            'port': view['port'],
            'vpn_ip': '192.0.2.55',
            'smtp': {
                'host': 'smtp.example.com',
                'port': 465,
                'username': 'sender@example.com',
                'password': '',
                'mail_from': 'sender@example.com',
            },
            'revision': view['revision'],
        })
        assert update.status_code == 200
        saved = update.json()
        assert saved['vpn_ip'] == '192.0.2.55'
        assert saved['smtp']['has_password'] is True
        assert saved['restart_required'] is False
        assert saved['restarted_accounts'] == [account['id']]
        assert manager.shared['SEU_VPN_IP'] == '192.0.2.55'
        assert manager.shared['SMTP_PASSWORD'] == 'synthetic-mail-secret'
        assert manager.workers[account['id']] is not first_worker

        # Stale revision returns 409 conflict without overwriting disk.
        stale = client.put('/api/settings', json={
            'port': view['port'],
            'vpn_ip': '192.0.2.99',
            'smtp': {
                'host': '', 'port': 465, 'username': '', 'password': '',
                'mail_from': '',
            },
            'revision': view['revision'],
        })
        assert stale.status_code == 409 and stale.json() == {'detail': 'configuration_conflict'}

        # Replacing the authorization code saves it without returning it to the browser.
        replaced = client.put('/api/settings', json={
            'port': 18081,
            'vpn_ip': '',
            'smtp': {
                'host': 'smtp.example.com', 'port': 465, 'username': 'sender@example.com',
                'password': 'synthetic-replacement-secret', 'mail_from': 'sender@example.com',
            },
            'revision': saved['revision'],
        })
        assert replaced.status_code == 200
        replaced_body = replaced.json()
        assert replaced_body['smtp']['has_password'] is True
        assert 'synthetic-replacement-secret' not in replaced.text
        assert manager.shared['SMTP_PASSWORD'] == 'synthetic-replacement-secret'
        assert replaced_body['restart_required'] is True
        assert replaced_body['port'] == 18081

        # Invalid SMTP configuration is rejected before writing.
        bad_smtp = client.put('/api/settings', json={
            'port': 18081,
            'vpn_ip': '',
            'smtp': {
                'host': 'smtp.example.com', 'port': 465, 'username': '',
                'password': '', 'mail_from': 'sender@example.com',
            },
            'revision': replaced_body['revision'],
        })
        assert bad_smtp.status_code == 409 and bad_smtp.json() == {'detail': 'mail_configuration_invalid'}
        assert client.get('/api/settings').json()['revision'] == replaced_body['revision']


def test_bind_socket_falls_back_in_local_mode_only():
    from seu_reserve.web import _bind_socket
    blocker = socket.socket()
    blocker.bind(('127.0.0.1', 0))
    busy_port = blocker.getsockname()[1]
    try:
        sock, actual = _bind_socket('127.0.0.1', busy_port, auto_fallback=True)
        try:
            assert actual != busy_port and actual > 0
        finally:
            sock.close()
        with pytest.raises(OSError):
            _bind_socket('127.0.0.1', busy_port, auto_fallback=False)
    finally:
        blocker.close()


def test_redirected_windows_stdout_can_emit_startup_message(monkeypatch):
    from seu_reserve import web as web_module

    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding='cp1252') as redirected:
        monkeypatch.setattr(web_module, 'sys', SimpleNamespace(platform='win32', stdout=redirected))
        web_module._configure_redirected_stdout()
        print('数据目录：用户目录', file=redirected, flush=True)
        assert buffer.getvalue().decode('utf-8').splitlines() == ['数据目录：用户目录']

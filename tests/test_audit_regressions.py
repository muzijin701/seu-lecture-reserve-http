"""Regression tests for malformed inputs, state validation and ordinary failures.

The state format is ``task.json`` version 3: removed wait/pending fields no longer exist, so a
legacy file is rejected outright instead of being migrated or silently reused.
"""

import json

import pytest

from seu_reserve.state import task_running
from test_app import School, execute, lecture


def saved_task(directory):
    return json.loads((directory / 'task.json').read_text())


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
    path.write_text(json.dumps(saved))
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
    path.write_text(json.dumps(saved))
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
    path.write_text(json.dumps(saved))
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

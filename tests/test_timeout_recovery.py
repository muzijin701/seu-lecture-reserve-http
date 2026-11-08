"""Time-driven failures only cost one round; no backoff, stop or candidate marker is persisted."""

import json
import time
from urllib.parse import urlsplit

import pytest
import requests

from seu_reserve.client import RemoteError
from seu_reserve.poller import ActivityPoller
from test_app import School, execute, lecture


@pytest.mark.parametrize('endpoint', [
    'queryActivityList.do', 'queryMyActivityList.do', 'vcode.do', 'addReservation.do'])
@pytest.mark.parametrize('timeout', [requests.ReadTimeout, requests.ConnectTimeout])
def test_timeout_never_persists_backoff_or_candidate_cooldown(tmp_path, monkeypatch, endpoint, timeout):
    school = School()
    school.activities = [lecture()]
    request = school.request
    failures = []

    def fail(method, url, **kwargs):
        if urlsplit(url).path.endswith(endpoint):
            failures.append(endpoint)
            raise timeout('constructed timeout')
        return request(method, url, **kwargs)

    monkeypatch.setattr(school, 'request', fail)

    def stop(seconds):
        saved = json.loads((tmp_path / 'task.json').read_text())
        assert saved['health']['phase'] != 'backoff'
        # No wait/backoff state is persisted any more: the failure only costs this round.
        assert not saved.get('retry_at') and not saved.get('retry_server')
        assert 'cooldowns' not in saved
        if endpoint == 'addReservation.do' and timeout is requests.ReadTimeout:
            assert saved['status'] == 'scanning'
        raise KeyboardInterrupt

    assert execute(school, tmp_path, sleep=stop) == 130
    assert failures and set(failures) == {endpoint}


def test_list_errors_wait_for_the_normal_interval_and_keep_the_last_snapshot():
    rows = [{'WID': 'one'}]
    calls, errors = [], []

    def query():
        calls.append(time.monotonic())
        if len(calls) <= 2:
            raise RemoteError('network_timeout')
        return list(rows)

    def until(predicate, seconds=3):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.005)
        assert predicate()

    reader = ActivityPoller(query, interval=.08, clock=time.monotonic,
                            on_error=errors.append, name='activity-reader')
    reader.start()
    try:
        assert reader.snapshot() is None
        until(lambda: reader.snapshot() is not None)
    finally:
        reader.stop()
    # A failure is not published as a snapshot and only retries at the normal interval.
    assert len(calls) >= 3
    assert calls[1] - calls[0] >= .05 and calls[2] - calls[1] >= .05
    assert [str(error) for error in errors] == ['network_timeout', 'network_timeout']
    assert reader.snapshot() is not None and reader.snapshot().rows == rows
    assert reader.polls >= 3

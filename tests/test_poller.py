import threading
import time

import pytest

from seu_reserve.client import AuthenticationExpired, AuthenticationRejected, RemoteError
from seu_reserve.poller import EVENT_ATTEMPTS, ActivityPoller, Snapshot, error_reason


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()


def test_dynamic_poll_interval_is_measured_from_request_start():
    now = [0.0]
    starts, waits = [], []
    intervals = iter([.1, .75, .05])

    def query():
        starts.append(now[0])
        now[0] += .15
        if len(starts) == 3:
            poller._stop.set()
        return []

    class Wake:
        def wait(self, seconds):
            waits.append(seconds)
            now[0] += seconds
            return False

        def clear(self):
            pass

    poller = ActivityPoller(query, interval=lambda: next(intervals), clock=lambda: now[0])
    poller._wake = Wake()
    poller._run()
    # Each schedule is measured from request start: a query that already took .15s leaves no
    # extra wait for a .1s interval, while a .75s interval leaves only the remaining .6s.
    assert starts == pytest.approx([0, .15, .90])
    assert waits == pytest.approx([.6])


def test_success_publishes_a_snapshot_and_failure_keeps_the_previous_one():
    results = iter([[{'WID': 'one'}], RemoteError('network_timeout'), [{'WID': 'two'}]])

    def query():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    errors = []
    poller = ActivityPoller(query, interval=.25, clock=lambda: 55.0, on_error=errors.append)
    assert poller.poll_once() is True
    first, version = poller.snapshot_with_version()
    assert first == Snapshot(rows=[{'WID': 'one'}], at=55.0, started=55.0, seconds=0.0)
    assert version == 1

    assert poller.poll_once() is False
    # A failure publishes nothing: the old snapshot and version stay readable, no error state
    # is attached to them, and the failure only reaches the local error sink.
    assert poller.snapshot() is first
    assert poller.snapshot_for_scan() == (first, 1)
    assert poller.snapshot_with_version() == (first, 1)
    assert poller.polls == 2
    assert [error_reason(exc) for exc in errors] == ['network_timeout']
    assert not hasattr(first, 'error')

    assert poller.poll_once() is True
    latest, version = poller.snapshot_with_version()
    assert latest is not None and latest.rows == [{'WID': 'two'}] and version == 2
    assert latest.at == 55.0 and latest.started == 55.0 and latest.seconds == 0.0


def test_authentication_error_keeps_the_snapshot_and_stops_the_thread():
    calls = []
    errors = []
    exits = []

    def query():
        calls.append(1)
        if len(calls) == 1:
            return [{'WID': 'one'}]
        raise AuthenticationExpired('business_authentication_expired', http_status=401)

    poller = ActivityPoller(query, interval=.01, on_error=errors.append, on_exit=lambda: exits.append(1),
                            name='auth-reader')
    poller.start()
    try:
        assert wait_until(lambda: poller.auth_expired and not poller.running)
    finally:
        poller.stop()
    snapshot, version = poller.snapshot_with_version()
    assert snapshot is not None and snapshot.rows == [{'WID': 'one'}] and version == 1
    assert isinstance(errors[0], AuthenticationExpired)
    assert exits == [1]


@pytest.mark.parametrize('failure', [
    RemoteError('network_timeout'),
    RemoteError('http_failure', http_status=503),
    ValueError('boom'),
])
@pytest.mark.parametrize('interval', [.01, None])
def test_ordinary_failure_never_stops_the_reader(interval, failure):
    errors = []

    def query():
        raise failure

    poller = ActivityPoller(query, interval=interval, on_error=errors.append)
    poller.start()
    try:
        if interval is None:
            assert wait_until(lambda: poller.exhausted)
        else:
            assert wait_until(lambda: len(errors) >= 2)
        assert not poller.auth_expired
        assert poller.snapshot() is None
    finally:
        poller.stop()
    assert errors


@pytest.mark.parametrize('interval', [.01, None])
def test_authentication_rejection_ends_the_reader(interval):
    errors = []

    def query():
        raise AuthenticationRejected('authentication_rejected')

    poller = ActivityPoller(query, interval=interval, on_error=errors.append)
    poller.start()
    try:
        if interval is None:
            assert wait_until(lambda: poller.exhausted)
            assert poller.running and not poller.auth_expired
        else:
            assert wait_until(lambda: poller.auth_expired and not poller.running)
    finally:
        poller.stop()
    assert isinstance(errors[0], AuthenticationRejected)


@pytest.mark.parametrize('error, reason', [
    (RemoteError('network_timeout'), 'network_timeout'),
    (RemoteError('http_failure', http_status=429), 'http_failure'),
    # Only a fixed lowercase code may be copied; anything else stays a class name so response
    # or exception text can never leak into the local diagnostics.
    (RemoteError('PRIVATE server text'), 'RemoteError'),
    (ValueError('boom'), 'ValueError'),
])
def test_error_reason_is_a_fixed_log_safe_code(error, reason):
    assert error_reason(error) == reason


def test_thread_polls_until_stopped():
    called = threading.Event()
    calls = []

    def query():
        calls.append('one')
        called.set()
        return []

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic)
    poller.start()
    assert called.wait(2.0)
    poller.stop()
    assert not poller.running
    assert calls
    snapshot = poller.snapshot()
    assert snapshot is not None and snapshot.rows == []


def test_snapshot_with_version_returns_a_consistent_pair():
    counter = [0]

    def query():
        counter[0] += 1
        return [{'v': counter[0]}]

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic)
    poller.start()
    pairs = []
    try:
        deadline = time.monotonic() + 1.0
        while len(pairs) < 50 and time.monotonic() < deadline:
            snapshot, version = poller.snapshot_with_version()
            if snapshot is not None:
                pairs.append((snapshot.rows[0]['v'], version))
            time.sleep(0.001)
    finally:
        poller.stop()
    assert len(pairs) >= 10
    # Rows from publication N and version N are published under the same lock, so a reader can
    # never mark a version consumed while holding older rows.
    assert all(row == version for row, version in pairs)


def test_request_refresh_polls_immediately_instead_of_waiting_for_the_interval():
    polls = []
    poller = ActivityPoller(lambda: polls.append(time.monotonic()) or [], interval=10.0,
                            clock=time.monotonic)
    poller.start()
    try:
        assert wait_until(lambda: len(polls) == 1)
        before = time.monotonic()
        poller.request_refresh()
        assert wait_until(lambda: len(polls) >= 2, timeout=2.0)
        assert time.monotonic() - before < 5.0
    finally:
        poller.stop()


def test_request_refresh_returns_zero_when_not_running():
    poller = ActivityPoller(lambda: [], interval=1.0)
    assert poller.request_refresh() == 0


def test_stop_without_join_does_not_block_on_a_slow_request_and_closes_on_exit():
    started = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def query():
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=0.01, clock=time.monotonic,
                            on_exit=closed.set)
    poller.start()
    assert started.wait(2.0)
    before = time.monotonic()
    poller.stop(join=False)
    assert time.monotonic() - before < 0.2
    assert not closed.is_set()
    assert poller.in_flight_since is not None
    release.set()
    assert closed.wait(2.0)


def test_refresh_request_during_an_in_flight_query_is_coalesced():
    calls = []
    started = threading.Event()
    release = threading.Event()

    def query():
        calls.append(time.monotonic())
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=10.0, clock=time.monotonic)
    poller.start()
    assert started.wait(2.0)
    assert poller.request_refresh() == 1   # the in-flight query satisfies this request
    release.set()
    time.sleep(0.2)
    try:
        assert len(calls) == 1
    finally:
        poller.stop()


def test_stop_during_in_flight_refresh_query_exits_without_the_interval_wait():
    started = threading.Event()
    release = threading.Event()
    exited = threading.Event()
    calls = []

    def query():
        calls.append(time.monotonic())
        started.set()
        release.wait(3.0)
        return []

    poller = ActivityPoller(query, interval=20.0, clock=time.monotonic,
                            on_exit=exited.set)
    poller.start()
    assert started.wait(2.0)
    poller.request_refresh()
    poller.stop(join=False)
    release.set()
    # The refresh clear must not swallow the stop wake: without the stop re-check this would
    # wait the full 20 s interval before the worker closes its session.
    assert exited.wait(2.0)
    assert len(calls) == 1


def test_stop_signal_interrupts_the_interval_wait():
    calls = []
    poller = ActivityPoller(lambda: calls.append(time.monotonic()) or [], interval=60.0)
    poller.start()
    try:
        assert wait_until(lambda: len(calls) == 1)
    finally:
        poller.stop()


def test_time_driven_failure_reports_error_and_retries_next_interval():
    starts = []
    errors = []

    def query():
        starts.append(time.monotonic())
        raise RemoteError('network_timeout', request_not_sent=True)

    poller = ActivityPoller(query, interval=.15, on_error=errors.append)
    poller.start()
    try:
        assert wait_until(lambda: len(starts) >= 3)
    finally:
        poller.stop()
    assert poller.snapshot() is None
    assert len(errors) >= 3
    # A time-driven reader never retries immediately: the next attempt waits a full interval.
    assert all(later - earlier >= .1 for earlier, later in zip(starts, starts[1:]))


def test_event_driven_task_uses_three_immediate_attempts_then_waits_for_a_new_refresh():
    calls = []
    errors = []

    def query():
        calls.append(1)
        raise RemoteError('network_timeout', request_not_sent=True)

    poller = ActivityPoller(query, interval=None, on_error=errors.append)
    poller.start()
    try:
        assert wait_until(lambda: poller.exhausted)
        assert len(calls) == EVENT_ATTEMPTS == 3
        assert len(errors) == EVENT_ATTEMPTS
        time.sleep(.1)
        assert len(calls) == EVENT_ATTEMPTS
        assert not poller.auth_expired
        assert isinstance(errors[0], RemoteError)
        # The next event re-arms exactly one bounded task; it never auto-redispatches.
        assert poller.request_refresh() > 0
        assert wait_until(lambda: len(calls) >= 2 * EVENT_ATTEMPTS and poller.exhausted)
        time.sleep(.1)
        assert len(calls) == 2 * EVENT_ATTEMPTS
    finally:
        poller.stop()


def test_event_driven_success_waits_for_the_next_refresh():
    calls = []

    def query():
        calls.append(1)
        return [{'WID': 'one'}]

    poller = ActivityPoller(query, interval=None)
    poller.start()
    try:
        assert wait_until(lambda: len(calls) == 1 and poller.snapshot() is not None)
        time.sleep(.1)
        assert len(calls) == 1
        poller.request_refresh()
        assert wait_until(lambda: len(calls) == 2)
        time.sleep(.1)
        assert len(calls) == 2
        snapshot = poller.snapshot()
        assert snapshot is not None and snapshot.rows == [{'WID': 'one'}]
    finally:
        poller.stop()


def test_event_driven_refresh_merged_into_an_in_flight_attempt_is_not_replayed():
    """One refresh merged into a failing in-flight query must not replay a whole failure round."""
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def query():
        calls.append(threading.current_thread().name)
        entered.set()
        release.wait(2)
        raise RemoteError('http_failure', http_status=503)

    reader = ActivityPoller(query, interval=None)
    reader.start()
    try:
        assert entered.wait(2)
        assert reader.request_refresh() == 1
        release.set()
        assert wait_until(lambda: reader.exhausted and len(calls) >= EVENT_ATTEMPTS)
        time.sleep(.15)
        # A stale wake from the already-satisfied merged request would immediately start a
        # second three-failure round here.
        assert len(calls) == EVENT_ATTEMPTS
        # A genuinely new refresh event still gets exactly one bounded round.
        reader.request_refresh()
        assert wait_until(lambda: reader.exhausted and len(calls) >= 2 * EVENT_ATTEMPTS)
        time.sleep(.15)
        assert len(calls) == 2 * EVENT_ATTEMPTS
    finally:
        release.set()
        reader.stop()


def test_reschedule_recomputes_the_interval_without_an_extra_query():
    starts = []
    interval = [1.0]
    first = threading.Event()

    def query():
        starts.append(time.monotonic())
        first.set()
        return []

    reader = ActivityPoller(query, interval=lambda: interval[0])
    reader.start()
    try:
        assert first.wait(2)
        interval[0] = .15
        reader.reschedule()
        time.sleep(.04)
        assert len(starts) == 1
        assert wait_until(lambda: len(starts) >= 2, timeout=.7)
        assert .12 <= starts[1] - starts[0] < .7
    finally:
        reader.stop()


def test_event_driven_reader_ignores_reschedule():
    """A phase change updates the budget but must not query an event-driven owner by itself."""
    calls = []
    first = threading.Event()

    def query():
        calls.append(time.monotonic())
        first.set()
        return []

    reader = ActivityPoller(query, interval=None)
    reader.start()
    try:
        assert first.wait(2)
        reader.reschedule()
        time.sleep(.15)
        assert len(calls) == 1
        reader.request_refresh()
        assert wait_until(lambda: len(calls) == 2, timeout=.7)
        time.sleep(.1)
        assert len(calls) == 2
    finally:
        reader.stop()

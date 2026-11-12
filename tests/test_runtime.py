import json
import threading

import pytest

from seu_reserve.runtime import CaptchaSupply, CaptchaWorker, LocalLogs, PreparedCaptcha, WorkSignal


def test_publication_between_consumption_and_wait_is_not_lost():
    signal = WorkSignal()
    signal.set('activities')
    signal.clear()
    signal.set('history')
    signal.set('mail')
    assert signal.wait(0)
    assert signal.sources == {'history', 'mail'}
    signal.clear()
    assert not signal.wait(.001)


def test_condition_spurious_notification_does_not_report_new_work():
    signal = WorkSignal()
    result = []
    waiter = threading.Thread(target=lambda: result.append(signal.wait(.05)))
    waiter.start()
    with signal._condition:
        signal._condition.notify_all()
    waiter.join(1)
    assert result == [False]


def test_preparation_publishes_only_after_the_session_is_released():
    release = threading.Event()
    notified = threading.Event()
    def fetch():
        assert release.wait(1)
        return PreparedCaptcha('1234', 10, .1, .01, None)
    job = CaptchaWorker(notified.set)
    job.submit(fetch, generation=1)
    try:
        assert not job.ready
        with pytest.raises(RuntimeError, match='captcha_job_pending'):
            job.submit(fetch, generation=2)
        with pytest.raises(RuntimeError, match='captcha_result_unavailable'):
            job.result()
        release.set()
        assert notified.wait(1)
        with pytest.raises(RuntimeError, match='captcha_job_pending'):
            job.submit(fetch, generation=2)
        assert job.result().code == '1234'
        notified.clear()
        first_thread = job._thread
        job.submit(fetch, generation=2)
        assert notified.wait(1)
        assert job.number == 2 and job.generation == 2
        assert job._thread is first_thread
        assert job.result().code == '1234'
    finally:
        release.set()
        job.close()
    with pytest.raises(RuntimeError, match='captcha_worker_closed'):
        job.submit(fetch, generation=3)


def test_preparation_failure_returns_to_the_owner():
    notified = threading.Event()
    def fetch():
        raise ValueError('constructed_failure')
    job = CaptchaWorker(notified.set)
    job.submit(fetch, generation=1)
    try:
        assert notified.wait(1)
        with pytest.raises(ValueError, match='constructed_failure'):
            job.result()
        notified.clear()
        job.submit(lambda: PreparedCaptcha('1234', 10, .1, .01, None), generation=2)
        assert notified.wait(1)
        assert job.result().code == '1234'
    finally:
        job.close()


def test_captcha_supply_retries_and_refills_after_use_or_scheduled_rotation():
    now = [1000.0]
    fetched = []
    updated = threading.Event()

    def fetch(_):
        fetched.append(threading.current_thread())
        if len(fetched) == 1:
            return None
        return PreparedCaptcha(str(len(fetched)), now[0], 0, 0, None)

    supply = CaptchaSupply(fetch, clock=lambda: now[0], refresh_interval=270,
                           on_update=updated.set, on_exit=lambda: None)
    try:
        assert updated.wait(1)
        code = supply.peek()
        assert code is not None and code.code == '2'
        updated.clear()
        assert supply.take(code)
        assert supply.peek() is None
        supply.used()
        assert updated.wait(1)
        assert supply.peek().code == '3'
        updated.clear()
        # Advance the virtual owner's clock and wake its timer without asking the consumer
        # to reject or refresh anything.
        with supply._condition:
            now[0] += 270
            supply._condition.notify_all()
        assert updated.wait(1)
        assert supply.peek().code == '4'
        assert len(set(fetched)) == 1
    finally:
        supply.stop()
        supply.join()


@pytest.mark.parametrize('clock_shift', [-10, 271])
def test_captcha_consumers_use_the_published_code_without_an_age_check(clock_shift):
    now = [1000.0]
    updated = threading.Event()
    code = PreparedCaptcha('1234', now[0], 0, 0, None)
    supply = CaptchaSupply(lambda _: code, clock=lambda: now[0], refresh_interval=270,
                           on_update=updated.set, on_exit=lambda: None)
    try:
        assert updated.wait(1)
        # Hold the owner's timer while moving the virtual clock: publication, rather than
        # elapsed time at the consumer, determines whether the code can be taken.
        with supply._condition:
            now[0] += clock_shift
            assert supply.peek() is code
            assert supply.take(code)
            assert supply.peek() is None
            assert not supply.take(code)
    finally:
        supply.stop()
        supply.join()


def test_logs_reuse_safe_descriptors_and_flush_complete_concurrent_lines(tmp_path, monkeypatch):
    import seu_reserve.runtime as runtime
    opened = []
    original = runtime.open_nofollow
    def counted(path, flags):
        opened.append(path.name)
        return original(path, flags)
    monkeypatch.setattr(runtime, 'open_nofollow', counted)
    logs = LocalLogs(tmp_path)
    def write(worker):
        for sequence in range(40):
            logs.append('diagnostics.jsonl', json.dumps([worker, sequence]))
    workers = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(2)
        assert not worker.is_alive()
    rows = [json.loads(line) for line in (tmp_path/'diagnostics.jsonl').read_text().splitlines()]
    assert len(rows) == 160 and len({tuple(row) for row in rows}) == 160
    assert opened == ['diagnostics.jsonl']
    logs.close()
    (tmp_path/'diagnostics.jsonl').unlink()
    logs.append('diagnostics.jsonl', 'late reader callback')
    assert not (tmp_path/'diagnostics.jsonl').exists()


def test_failed_log_open_can_retry_and_does_not_accept_other_paths(tmp_path, monkeypatch):
    import seu_reserve.runtime as runtime
    original = runtime.open_nofollow
    def fail(path, flags):
        raise OSError('constructed_failure')
    logs = LocalLogs(tmp_path)
    monkeypatch.setattr(runtime, 'open_nofollow', fail)
    with pytest.raises(OSError):
        logs.append('events.log', 'first')
    monkeypatch.setattr(runtime, 'open_nofollow', original)
    logs.append('events.log', 'second')
    with pytest.raises(ValueError):
        logs.append('../task.json', 'invalid')
    logs.close()
    assert (tmp_path/'events.log').read_text().splitlines() == ['second']

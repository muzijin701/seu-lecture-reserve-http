import threading

import seu_reserve.app as app_module
import seu_reserve.client as client_module
from test_activities import ActivitySchool, OPEN, activity
from test_app import School, execute


def test_background_poller_reads_list_during_opening(tmp_path, monkeypatch):
    gate = threading.Event()
    calls = []

    class Clone:
        session = None

        def activities(self):
            calls.append('poller')
            gate.set()
            if len(calls) > 1:
                # Keep this fixture limited to one successful list read.
                raise RuntimeError('single-read poller')
            return [activity()]

    monkeypatch.setattr(client_module.Client, 'clone_readonly', lambda self: Clone())
    school = ActivitySchool()
    school.activities = [activity()]

    def wait(seconds):
        assert gate.wait(2.0)
        raise KeyboardInterrupt

    assert execute(school, tmp_path, clock=lambda: OPEN, sleep=wait,
                   background_poller=True) == 130
    assert calls


def test_background_readers_start_outside_openings(tmp_path, monkeypatch):
    clones = []
    class Clone:
        session = None
        def activities(self):
            return []
        def mine(self):
            return []
    def clone(client):
        reader = Clone()
        clones.append(reader)
        return reader
    monkeypatch.setattr(client_module.Client, 'clone_readonly', clone)
    assert execute(School(), tmp_path, background_poller=True) == 130
    assert len(clones) == 2

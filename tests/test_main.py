"""Entry-point helpers: backup pruning and the sync loop."""

import os
import threading
from types import SimpleNamespace

import pytest

from nginx_proxy_sync import __main__ as entry


def test_prune_keeps_the_newest_backups_and_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "BACKUP_DIR", str(tmp_path))
    for i in range(15):
        (tmp_path / f"npm-backup-{1_700_000_000 + i}.json").touch()
    (tmp_path / "npm-backup-latest.json").touch()
    (tmp_path / "notes.txt").touch()

    entry._prune_backups()

    assert {path.name for path in tmp_path.iterdir()} == {
        *(f"npm-backup-{1_700_000_000 + i}.json" for i in range(5, 15)),
        "npm-backup-latest.json",
        "notes.txt",
    }


class Stop(BaseException):
    """Ends sync_loop, which catches every Exception."""


def run_loop(monkeypatch, during_sync, during_debounce=lambda requested: None):
    """Run sync_loop for four syncs; return the order of syncs and debounce waits.

    `during_sync(requested, n)` runs inside sync n and `during_debounce` inside
    the 2 second wait, so a test can request syncs at those moments. The
    interval is 0, so an unrequested wait returns at once.
    """
    requested = threading.Event()
    calls = []

    def sync():
        calls.append("sync")
        if calls.count("sync") > 3:
            raise Stop
        during_sync(requested, calls.count("sync"))

    def sleep(seconds):
        assert seconds == 2
        calls.append("debounce")
        during_debounce(requested)

    monkeypatch.setattr(entry.time, "sleep", sleep)
    monkeypatch.setattr(entry, "HEARTBEAT", os.devnull)
    with pytest.raises(Stop):
        entry.sync_loop(SimpleNamespace(sync=sync), requested, 0)
    return calls


def test_a_burst_of_events_leads_to_one_sync(monkeypatch):
    def first_event(requested, n):
        if n == 1:
            requested.set()

    def rest_of_burst(requested):
        requested.set()
        requested.set()

    calls = run_loop(monkeypatch, first_event, rest_of_burst)

    assert calls == ["sync", "debounce", "sync", "sync", "sync"]


def test_an_event_during_a_sync_leads_to_exactly_one_more(monkeypatch):
    def event_in_sync_two(requested, n):
        if n == 2:
            requested.set()

    calls = run_loop(monkeypatch, event_in_sync_two)

    assert calls == ["sync", "sync", "debounce", "sync", "sync"]


def test_a_failed_sync_still_writes_the_heartbeat(monkeypatch, tmp_path):
    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setattr(entry, "HEARTBEAT", str(heartbeat))
    syncs = []

    def sync():
        syncs.append(heartbeat.exists())
        if len(syncs) > 1:
            raise Stop
        raise RuntimeError("NPM down")

    with pytest.raises(Stop):
        entry.sync_loop(SimpleNamespace(sync=sync), threading.Event(), 0)
    assert syncs == [False, True]

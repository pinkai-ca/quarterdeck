"""Claude's footer draws a committed allowance reading on its next draw, without waiting out its cache age.

Made-up pools and ledger rows only: the ledger is a real Ledger in a scratch ship, and the footer's qd reading is the
ordinary ledger reading of that same book, run in process. No provider, no native session."""

from contextlib import redirect_stdout
from datetime import timedelta
import fcntl
from io import StringIO
import json
import sqlite3
import sys
import threading
import time

import pytest

from quarterdeck import ledger_reading, output, post
from quarterdeck.harness import claude_statusline as footer
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.ledger import Ledger
from quarterdeck.post import Store
from quarterdeck.ship import Pool, Ship

from .test_order_attribution import turn


class Scene:
    def __init__(self, folder, monkeypatch):
        self.folder = folder
        (folder / "ship.toml").write_text('[pools.claude]\nprovider = "anthropic"\n[seats.engineer]\npool = "claude"\n')
        self.ship = Ship(folder, "demo", "operator", folder, {"claude": Pool("claude", "anthropic")}, {}, {})
        self.cache = folder / "runtime" / "statusline" / "readings.json"
        self.cache.parent.mkdir(parents=True)
        self.ledger = folder / "runtime" / "ledger.sqlite"
        self.ledger_reads, self.status_reads, self.renewals = [], [], []
        monkeypatch.setenv("QD_SHIP", str(folder))
        monkeypatch.setenv("QD_SEAT", "engineer")
        monkeypatch.setenv("QD_STATUSLINE_WIDTH", "100")
        monkeypatch.setattr(sys, "argv", ["claude_statusline.py"])
        monkeypatch.setattr(footer, "qd_reading", self.reading)
        monkeypatch.setattr(footer, "renew_in_background", self.renewals.append)

    def reading(self, _, verb, *timeout):
        if verb == "status":
            self.status_reads.append(timeout)
            return {"seats": [{"name": "engineer", "pool": "claude"}]}
        assert verb == "ledger"
        self.ledger_reads.append(timeout)
        with Ledger.reading(self.ledger) as book:
            return output.value(ledger_reading.collect(book, self.ship))

    def commit(self, *windows, error=None):
        with Ledger(self.ledger) as book:
            book.record_usage("claude", Usage(tuple(windows), post.now(), error))

    def draw(self, *flags):
        capture = StringIO()
        sys.argv[1:] = list(flags)
        with redirect_stdout(capture):
            sys.stdin = StringIO("{}")
            footer.main()
        return footer.ANSI.sub("", capture.getvalue())


def week(used):
    return Window("7d", used, post.now() + timedelta(days=7))


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", StringIO("{}"))
    return Scene(tmp_path, monkeypatch)


def test_a_weekly_reading_committed_inside_the_old_ttl_shows_on_the_very_next_draw(scene):
    """The take's mismatch: qd watch had the current 7d window while the footer still drew Claude unknown."""
    scene.commit(error="fabricated pending usage")
    footer.refresh(scene.folder, scene.cache)  # the ordinary background reading, just now
    assert "Claude unknown" in scene.draw()
    scene.ledger_reads.clear()

    scene.commit(week(0.23))  # well inside the thirty seconds the cache would otherwise be shown
    text = scene.draw()
    assert "Claude unknown" not in text and "23%" in text, text
    assert scene.ledger_reads == [(footer.FRESH_TIMEOUT,)], "the draw read the ledger once, itself"
    assert scene.status_reads == [()], "only the background's first reading asked for seats"
    assert scene.renewals == [], "no background renewal was needed"
    known, = footer.allowances(footer.read_json(scene.cache), footer.ship_file(scene.folder), "claude")
    assert known["span"] == "7d" and known["used"] == 23 and not known["unknown"] and not known["stale"]
    assert footer.read_json(scene.cache)["usage_marker"] == footer.usage_marker(scene.folder)


def test_an_unchanged_ledger_keeps_the_cache_saving_and_a_turn_alone_changes_nothing(scene):
    scene.commit(week(0.4))
    footer.refresh(scene.folder, scene.cache)
    scene.ledger_reads.clear()
    for _ in range(5):
        assert "40%" in scene.draw()
    record = scene.folder / "runtime" / "record"
    record.write_text("synthetic source")
    with Ledger(scene.ledger) as book:
        assert book.ingest("engineer", "claude", record, [turn()], Store(scene.folder / "runtime")) == 1
    assert "40%" in scene.draw()
    assert scene.ledger_reads == [] and scene.renewals == []


def test_a_committed_reading_that_is_unknown_stays_unknown(scene):
    scene.commit(week(0.4))
    footer.refresh(scene.folder, scene.cache)
    assert "40%" in scene.draw()
    scene.commit(error="fabricated failed read")
    text = scene.draw()
    assert "unknown" in text and "Claude 0%" not in text, text
    assert len(scene.ledger_reads) == 2


def test_no_ledger_or_an_older_ledger_without_the_marker_keeps_the_ttl_path(scene):
    assert footer.usage_marker(scene.folder) is None
    assert "ship ledger unavailable" in scene.draw()
    assert scene.ledger_reads == [] and not scene.ledger.exists(), "nothing created, nothing read in the draw"
    db = sqlite3.connect(scene.ledger)
    db.execute("CREATE TABLE pools (pool TEXT)")  # an older book: no usage_commit table
    db.commit()
    db.close()
    assert footer.usage_marker(scene.folder) is None
    scene.draw()
    assert scene.ledger_reads == [] and len(scene.renewals) == 2


def test_an_older_cache_without_a_marker_reads_once_then_keeps_the_saving(scene):
    scene.commit(week(0.4))
    footer.refresh(scene.folder, scene.cache)
    old = footer.read_json(scene.cache)
    for key in ("usage_marker", "usage_marker_tried", "usage_marker_tried_at"):
        del old[key]  # as the footer before this change wrote it
    footer.write_json(scene.cache, old)
    scene.ledger_reads.clear()
    assert "40%" in scene.draw() and "40%" in scene.draw()
    assert scene.ledger_reads == [(footer.FRESH_TIMEOUT,)]


def test_a_display_only_draw_reads_nothing(scene):
    scene.commit(week(0.4))
    scene.draw("--show")
    assert scene.ledger_reads == [] and scene.renewals == []


def test_a_reading_taken_while_a_commit_lands_never_claims_it(scene, monkeypatch):
    """A slow background reader read the marker, then a newer commit landed before it wrote: its write keeps the older
    marker, so the next draw still reads the newer commit instead of trusting the slower write."""
    scene.commit(week(0.1))
    real = scene.reading

    def slow(ship, verb, *timeout):
        value = real(ship, verb, *timeout)
        if verb == "ledger" and not timeout:
            scene.commit(week(0.6))  # lands after the background read the ledger, before it writes
        return value

    monkeypatch.setattr(footer, "qd_reading", slow)
    footer.refresh(scene.folder, scene.cache)
    assert footer.read_json(scene.cache)["usage_marker"] != footer.usage_marker(scene.folder)
    text = scene.draw()
    assert "60%" in text and "10%" not in text, text


def test_a_draw_waits_briefly_for_a_running_reader_and_uses_its_reading(scene, monkeypatch):
    scene.commit(week(0.1))
    footer.refresh(scene.folder, scene.cache)
    scene.commit(week(0.5))
    scene.ledger_reads.clear()
    held = threading.Event()

    def other_reader():
        with open(scene.cache.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            held.set()
            time.sleep(0.3)
            fresh = footer.read_json(scene.cache)
            fresh.update(usage_marker=footer.usage_marker(scene.folder), windows=[
                dict(pool="claude", wall=False, current=True, complete=True, failed=False, window="7d", used=0.5,
                     resets_at=(post.now() + timedelta(days=7)).isoformat(), blocks=True, group=None)])
            footer.write_json(scene.cache, fresh)

    worker = threading.Thread(target=other_reader)
    worker.start()
    held.wait(5)
    text = scene.draw()
    worker.join()
    assert "50%" in text and scene.ledger_reads == [], "the other reader's reading was drawn, not read again"


def test_a_draw_that_cannot_take_the_reader_lock_in_time_draws_what_it_has(scene, monkeypatch):
    scene.commit(week(0.1))
    footer.refresh(scene.folder, scene.cache)
    scene.commit(week(0.5))
    scene.ledger_reads.clear()
    monkeypatch.setattr(footer, "FRESH_WAIT", 0.1)
    with open(scene.cache.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        started = time.monotonic()
        text = scene.draw()
        waited = time.monotonic() - started
    assert "10%?" in text and scene.ledger_reads == [] and waited < 1.0, "an unread commit: the old figure is marked old"
    assert "50%" in scene.draw() and "?" not in scene.draw(), "the next draw reads the commit once the lock is free"
    assert scene.ledger_reads == [(footer.FRESH_TIMEOUT,)]


def test_a_failed_draw_reading_is_shown_retried_within_a_bound_and_never_acknowledged(scene, monkeypatch):
    scene.commit(week(0.1))
    footer.refresh(scene.folder, scene.cache)
    scene.commit(week(0.5))
    monkeypatch.setattr(footer, "FRESH_RETRY", 0.3)
    good, calls = scene.reading, []
    monkeypatch.setattr(footer, "qd_reading", lambda *args: calls.append(args))  # unavailable, as a timeout gives
    text = scene.draw()
    assert "ship ledger unavailable" in text and "10%?" in text, text
    cache = footer.read_json(scene.cache)
    assert cache["usage_marker"] != footer.usage_marker(scene.folder), "a failed reading acknowledges nothing"
    assert "10%?" in scene.draw() and len(calls) == 1, "no second reading inside the retry bound"
    time.sleep(0.4)
    monkeypatch.setattr(footer, "qd_reading", good)
    text = scene.draw()
    assert "50%" in text and "?" not in text and "unavailable" not in text, "a healthy draw reads it, not the TTL"
    assert footer.read_json(scene.cache)["usage_marker"] == footer.usage_marker(scene.folder)


def test_a_failed_background_reading_leaves_the_commit_for_the_next_draw(scene, monkeypatch):
    scene.commit(week(0.1))
    footer.refresh(scene.folder, scene.cache)
    scene.commit(week(0.5))
    monkeypatch.setattr(footer, "FRESH_RETRY", 0.0)
    good = scene.reading
    monkeypatch.setattr(footer, "qd_reading", lambda *args: None)
    cache = footer.read_json(scene.cache)
    cache["ledger_attempted_at"] = 0
    footer.write_json(scene.cache, cache)
    footer.refresh(scene.folder, scene.cache)  # the background's renewal, failed
    monkeypatch.setattr(footer, "qd_reading", good)
    assert "50%" in scene.draw()


@pytest.mark.parametrize("name", ["plain", "with space", "with%percent", "with#hash", "with?question"])
def test_the_marker_reads_any_ship_folder_name_without_creating_a_file(tmp_path, name):
    folder = tmp_path / name
    (folder / "runtime").mkdir(parents=True)
    assert footer.usage_marker(folder) is None and not (folder / "runtime" / "ledger.sqlite").exists()
    with Ledger(folder / "runtime" / "ledger.sqlite") as book:
        book.record_usage("claude", Usage((week(0.2),), post.now()))
        expected, = book.db.execute("SELECT attempt FROM usage_commit WHERE singleton=1").fetchone()
    assert footer.usage_marker(folder) == expected

"""The delivery journal's record window follows the record it was prepared against, through every saved reload.

Proof.begin keeps the joined record's place (record_window). A save that keeps that record keeps its window as it
was; one that clears or replaces the record takes the window with it; a later join binds a record with no window.
A file that holds a window beside no record is contradictory evidence and stays refused on reload."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import pending, post, watch
from quarterdeck.door import Door
from quarterdeck.harness import grok_screen
from quarterdeck.record_owner import register
from quarterdeck.tmux import ControlFrame
from .test_pending_delivery import send, setup  # noqa: F401
from ..contract.test_grok_native_queue import frame, sample


def reloaded(seat, proof):
    """The journal as a later pass reads it from disk: every journal of the seat valid, this one among them."""
    found, errors = pending.journals(seat)
    assert errors == [], "every journal reloads"
    [again] = [p for p in found if p.path == proof.path]
    return again.data


def test_a_save_that_keeps_the_record_keeps_its_window_as_it_was(setup):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    window = dict(proof.data["record_window"])
    with record.open("a") as stream:  # the record grows; the delivery's window is where it was prepared
        stream.write(json.dumps({"type": "event_msg", "timestamp": post.now().isoformat(),
                                 "payload": {"type": "token_count"}}) + "\n")
    proof.save(record=proof.data["record"], phase=proof.data["phase"])
    assert reloaded(seat, proof)["record_window"] == window


@pytest.mark.parametrize("change", ["cleared", "replaced"])
def test_clearing_or_replacing_the_record_takes_its_window_on_reload(setup, change):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    assert proof.data["record_window"]
    other = record.with_name("other.jsonl")
    proof.save(record=None if change == "cleared" else str(other))
    data = reloaded(seat, proof)
    assert "record_window" not in data and data["record"] == (None if change == "cleared" else str(other))


def test_a_later_join_after_clearing_acquires_no_new_window(setup):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    proof.save(record=None)
    assert proof.confirmed(seat) is None  # joins the owned record: no window is invented for it
    data = reloaded(seat, proof)
    assert data["record"] == str(record) and "record_window" not in data


def test_an_explicit_window_given_with_a_new_record_is_kept(setup):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    other = record.with_name("other.jsonl")
    other.write_text(record.read_text())
    window = pending.record_window(other)
    proof.save(record=str(other), record_window=window)
    assert reloaded(seat, proof)["record_window"] == window


def test_a_window_beside_no_record_on_disk_stays_refused(setup):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    data = json.loads(proof.path.read_text())
    data["record"] = None  # written by no writer of this change: contradictory evidence
    proof.path.write_text(json.dumps(data))
    found, errors = pending.journals(seat)
    assert errors == [proof.path.name] and proof.path not in [p.path for p in found]
    assert pending.detached(seat) and "pending delivery journal unreadable" in pending.detached(seat)[0]


# -- a visible Grok queue after the record is cleared: a queue fact, never an unreadable journal ---------------------

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def grok_seat(setup):
    """The settlement case's Grok seat and native record, as test_grok_queue_settlement builds them."""
    svc, old, live, _ = setup
    svc.ship.pools[old.pool.name] = replace(old.pool, provider="xai")
    svc.ship.seats[old.name] = replace(old.spec, harness="grok")
    seat = svc.seat(old.name)
    launch_path = seat.trusted / "launch.json"
    launch = json.loads(launch_path.read_text())
    launch.update(harness="grok", argv=["grok"])
    launch_path.write_text(json.dumps(launch))
    record = seat.home / "sessions/sample/session/updates.jsonl"
    record.parent.mkdir(parents=True)
    at = post.now()
    record.write_text(json.dumps({"timestamp": int((at - timedelta(seconds=1)).timestamp()), "method": "session/update",
                                  "params": {"sessionId": "synthetic-queue", "update": {
                                      "sessionUpdate": "user_message_chunk",
                                      "content": {"type": "text", "text": "Initial fictional turn."}}}}) + "\n")
    (seat.trusted / "record").write_text(str(record) + "\n")
    register(seat.trusted, record, "grok")
    return svc, seat, live, record, at


@pytest.mark.parametrize("queue", ["different", "vanished"])
def test_a_cleared_record_s_visible_queue_change_is_a_queue_fact_not_an_unreadable_journal(setup, monkeypatch, queue):
    svc, seat, live, record, at = grok_seat(setup)
    data = sample("response-256")
    message = svc.store.new("order", "sender", seat.name, "A fictional queued task.")
    payload = post.typed([message])
    queued = [row.replace(grok_screen.queue_preview(data["payloads"][0]), grok_screen.queue_preview(payload))
              for row in data["screens"]["1"]]
    state = {"rows": data["screens"]["0"]}

    def control_frame(_pane):
        rows = state["rows"]
        prompt = next(i for i, row in enumerate(rows) if row.startswith("  │ ❯ "))
        return ControlFrame(live["pane"], frame(rows), True, (6, prompt))
    monkeypatch.setattr(svc.tmux, "capture", lambda *args, **kwargs: frame(state["rows"]))
    monkeypatch.setattr(svc.tmux, "read_control_frame", control_frame, raising=False)
    attempt = svc.attempts.open(message, seat.name, "%1", 123, seat.launched().at)
    proof = pending.Proof.begin(seat, attempt, payload)
    assert proof.data["record_window"], "prepared against the owned record"
    proof.save(phase="submitted", since=at.isoformat())
    svc.attempts.close(attempt, "pending", "synthetic submission")
    proof.save(record=None)  # the pending variant of the settlement case
    assert "record_window" not in reloaded(seat, proof)
    later = at + timedelta(seconds=601)
    monkeypatch.setattr(post, "now", lambda: later)
    if queue == "different":
        other = "qd > answer from sample · " + "-".join(("ans", "f0e1d2"))
        state["rows"] = [row.replace(payload.split("\n", 1)[0], other) for row in queued]
    facts = watch.facts(svc.ship, svc.tmux, walls=[], login=[])
    assert not any("journal unreadable" in reason for reason in facts.pending), "the journal reloads"
    assert pending.detached(seat) == []
    door = Door(seat)
    reading = proof.reading(seat, door.screen(), now=later)
    assert reading is not None and reading[1] == "needs a human", "held: not where it was"
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0, "no retype"

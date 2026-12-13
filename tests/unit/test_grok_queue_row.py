"""A Grok queue row counts only as one proved line: the measured preview, or a complete qd head."""

import json
from datetime import timedelta

import pytest

from quarterdeck import alarms, pending, post, watch
from quarterdeck.door import Door
from quarterdeck.harness import grok_record, grok_screen
from quarterdeck.harness.grok import GrokHarness
from quarterdeck.record_owner import register
from quarterdeck.tmux import ControlFrame
from .test_pending_delivery import setup
from ..contract.test_grok_native_queue import frame, sample


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def _show(rows, payload, replacement):
    preview = grok_screen.queue_preview(payload)
    return [row.replace(preview, replacement) if preview in row else row for row in rows]


def _extra_row(rows, payload):
    """Put the rest of a preview on a following row. That continuation is not a measured form."""
    preview = grok_screen.queue_preview(payload)
    marker = "     #1 "
    out = []
    for row in rows:
        raw = row.rstrip(" ")
        if raw.startswith(marker) and raw[len(marker):] == preview:
            cut = len(preview) // 2
            out.append(marker + preview[:cut])
            out.append("        " + preview[cut:])
        else:
            out.append(row)
    return out


def test_exact_head_preview_and_near_rows_are_distinct():
    data = sample(112)
    harness = GrokHarness()
    payload = data["payloads"][0]
    head = payload.split("\n", 1)[0]
    preview = grok_screen.queue_preview(payload)
    base = data["screens"]["1"]
    head_rows = _show(base, payload, head)
    for rows in (base, head_rows):
        screen = harness.screen(frame(rows))
        assert screen.working is True and screen.box is not None and not screen.box.strip()
        assert harness.queued_waiting(payload, screen)
        assert grok_screen.matches_queue(payload, screen)
        assert harness.queued_input(payload, harness.screen(frame(data["draft"])), screen)
    plain = "A fictional note without an envelope\nAnother line.\n"
    bare = plain.split("\n", 1)[0]
    assert grok_screen.queue_row_texts(plain) == (grok_screen.queue_preview(plain),)
    assert not harness.queued_waiting(plain, harness.screen(frame(_show(base, payload, bare))))
    shown = harness.screen(frame(_show(base, payload, grok_screen.queue_preview(plain))))
    assert harness.queued_waiting(plain, shown)
    assert harness.queued_input(plain, harness.screen(frame(data["draft"])), shown)
    near = head.replace("a1b2", "a1b3", 1)
    prefix = head[:-4]
    extra = preview + " more"
    stopped = head.split(" · re ", 1)[0]
    divided = _extra_row(base, payload)
    assert grok_screen.queue_entries(frame(divided)) is None
    for rows in (
        _show(base, payload, near),
        _show(base, payload, prefix),
        _show(base, payload, extra),
        _show(base, payload, stopped),
        divided,
    ):
        screen = harness.screen(frame(rows))
        assert not harness.queued_waiting(payload, screen)
        assert not grok_screen.matches_queue(payload, screen)
        assert harness.queued_input(payload, harness.screen(frame(data["draft"])), screen) is None
    both = data["screens"]["2"]
    listed = harness.screen(frame(both))
    assert listed.queued == 2
    assert harness.queued_waiting(data["payloads"][0], listed)
    assert harness.queued_waiting(data["payloads"][1], listed)
    assert not harness.queued_waiting(payload.replace("a1b2", "ffff", 1), listed)
    doubled = list(both)
    title = next(i for i, row in enumerate(doubled) if "Queued" in row)
    doubled[title] = doubled[title].replace("Queued 2", "Queued 3")
    doubled.insert(title + 2, doubled[title + 1])
    assert grok_screen.queue_entries(frame(doubled)) is None
    same = grok_screen.queue_preview(payload)
    copied = [row.replace(grok_screen.queue_preview(data["payloads"][1]), same) for row in both]
    assert grok_screen.queue_entries(frame(copied)).count(same) == 2
    assert not harness.queued_waiting(payload, harness.screen(frame(copied)))
    assert not grok_screen.matches_queue(payload, harness.screen(frame(copied)))


def test_visible_head_stays_queued_past_600s_until_the_record_or_the_row_is_lost(setup, monkeypatch):
    svc, old, live, _ = setup
    from dataclasses import replace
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

    def native_input(text, stamp):
        return json.dumps({"timestamp": int(stamp.timestamp()), "method": "session/update", "params": {
            "sessionId": "synthetic-queue", "update": {"sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": text}}}}) + "\n"

    record.write_text(native_input("Initial fictional turn is still running.", at - timedelta(seconds=1)))
    (seat.trusted / "record").write_text(str(record) + "\n")
    register(seat.trusted, record, "grok")
    data = sample("response-256")
    message = svc.store.new("answer", "sender", seat.name, "A fictional queued note.")
    payload = post.typed([message])
    head = payload.split("\n", 1)[0]
    rows = _show(data["screens"]["1"], data["payloads"][0], head)
    divided = _extra_row(_show(data["screens"]["1"], data["payloads"][0], grok_screen.queue_preview(payload)), payload)

    def install(shown):
        def control_frame(_pane):
            prompt = next(i for i, row in enumerate(shown) if row.startswith("  │ ❯ "))
            return ControlFrame(live["pane"], frame(shown), True, (6, prompt))

        monkeypatch.setattr(svc.tmux, "capture", lambda *args, **kwargs: frame(shown))
        monkeypatch.setattr(svc.tmux, "read_control_frame", control_frame, raising=False)

    install(rows)
    attempt = svc.attempts.open(message, seat.name, "%1", 123, seat.launched().at)
    proof = pending.Proof.begin(seat, attempt, payload)
    draft = seat.harness.screen(frame(data["draft"]))
    proof.save(phase="submitted", shown=draft.box.rstrip(" "), since=at.isoformat(), record=str(record))
    later = at + timedelta(seconds=601)
    monkeypatch.setattr(post, "now", lambda: later)
    screen = Door(seat).screen()
    assert screen.box == "" and screen.working is True
    assert proof.reading(seat, screen, now=later) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    facts = watch.facts(svc.ship, svc.tmux, walls=[], login=[])
    assert seat.name not in facts.needs_human
    install(divided)
    divided_screen = Door(seat).screen()
    lost_row = proof.reading(seat, divided_screen, now=later)
    assert lost_row[1] == "needs a human" and lost_row[2] is False
    install(rows)
    screen = Door(seat).screen()
    assert proof.reading(seat, screen, now=later)[1:] == ("record confirmation", True)
    own = {"pane": "%1", "pid": 123, "launch": seat.launched().at, "harness": "grok"}
    proof.save(identity={**own, "pid": 124})
    changed = proof.reading(seat, screen, now=later)
    assert changed[1] == "needs a human" and changed[2] is False
    assert "pane/process/launch" in changed[0]
    proof.save(identity={**own, "pane": "%9"})
    missing = proof.reading(seat, screen, now=later)
    assert missing[1] == "needs a human" and "pane/process/launch" in missing[0]
    proof.save(identity=own)
    assert proof.reading(seat, screen, now=later)[1:] == ("record confirmation", True)
    svc.reconcile()
    proof = pending.active(seat)[0]
    assert proof.data["phase"] == "queued" and proof.data["screen_queue"] is True
    install(data["screens"]["0"])
    gone = Door(seat).screen()
    assert proof.confirmed(seat) is None
    lost = proof.reading(seat, gone, now=later)
    assert lost[1:] == ("needs a human", False)
    assert "cannot be verified" in lost[0]
    before = proof.path.read_bytes()
    monkeypatch.setattr(svc, "alarm_recipients", lambda *_: ["operator"])
    svc.needs_human(seat)
    assert alarms.load(svc.runtime, seat.name, "human")["published"]
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before
    with record.open("a") as stream:
        stream.write(native_input(payload, later + timedelta(seconds=1)))
    assert proof.reading(seat, gone, now=later + timedelta(seconds=6)) is None
    svc.reconcile()
    assert pending.Proof(proof.path, json.loads(proof.path.read_text())).data["phase"] == "delivered"


def test_a_clipped_preview_matches_neither_waiting_nor_settlement():
    data = sample(112)
    harness = GrokHarness()
    payload = data["payloads"][0]
    rows = data["screens"]["1"]
    entry = next(row for row in rows if "#1 " in row)
    head = payload.split("\n", 1)[0]
    edge = next(row.index("╮") for row in rows if row.startswith("  ╭"))
    clipped = entry.rstrip().replace(head, head + "x" * (edge - len(entry.rstrip())))
    extended = payload.replace(head, head + "x" * (edge - len(entry.rstrip())), 1)
    screen = harness.screen(frame([clipped if row == entry else row for row in rows]))
    before = harness.screen(frame(data["draft"]))
    assert screen.working is True and screen.box is not None and not screen.box.strip()
    assert grok_screen.queue_entries(screen.text, complete_previews=True) is None
    assert not harness.queued_waiting(extended, screen)
    assert harness.queued_input(extended, before, screen) is None
    assert not grok_screen.matches_queue(extended, screen)


def test_a_disappeared_row_keeps_five_seconds_and_a_near_row_does_not(tmp_path):
    record = tmp_path / "updates.jsonl"
    started, ended = 1_700_000_000, 1_700_000_010

    def line(stamp, update, method="session/update"):
        return json.dumps({"timestamp": stamp, "method": method, "params": {
            "sessionId": "synthetic-queue", "update": update}}) + "\n"

    record.write_text(
        line(started, {"sessionUpdate": "user_message_chunk", "content": {
            "type": "text", "text": "Initial fictional turn is still running."}})
        + line(ended, {"sessionUpdate": "turn_completed", "prompt_id": "synthetic-initial-prompt"},
               "_x.ai/session/update"))
    state, turns = grok_record.Reader.read(record)
    assert state.turn_open is False and turns[-1].ended is not None
    closed = turns[-1].ended
    data = sample(112)
    harness = GrokHarness()
    payload = data["payloads"][0]
    gone = harness.screen(frame(data["screens"]["0"]))
    assert gone.working is True and gone.box is not None and not gone.box.strip()
    assert grok_screen.queue_entries(gone.text) == ()
    assert harness.queued_waiting(payload, gone, record=record, now=closed + timedelta(seconds=4))
    assert not harness.queued_waiting(payload, gone, record=record, now=closed + timedelta(seconds=5))
    near = _show(data["screens"]["1"], payload, payload.split("\n", 1)[0].replace("a1b2", "a1b3", 1))
    almost = harness.screen(frame(near))
    assert not harness.queued_waiting(payload, almost, record=record, now=closed + timedelta(seconds=1))
    divided = harness.screen(frame(_extra_row(data["screens"]["1"], payload)))
    assert not harness.queued_waiting(payload, divided, record=record, now=closed + timedelta(seconds=1))

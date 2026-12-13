"""A Grok queue row counts only as one proved line: the measured preview, or a complete qd head."""

import json
from datetime import timedelta

import pytest

from quarterdeck import alarms, pending, post, service, watch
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


def _grok_seat(setup):
    from dataclasses import replace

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
    (seat.trusted / "record").write_text(str(record) + "\n")
    register(seat.trusted, record, "grok")
    return svc, seat, live, record


def _native(stamp, update, method="session/update"):
    return json.dumps({"timestamp": int(stamp.timestamp()), "method": method, "params": {
        "sessionId": "synthetic-queue", "update": update}}) + "\n"


def _user_row(text, stamp):
    return _native(stamp, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}})


def _completed(stamp, prompt):
    return _native(stamp, {"sessionUpdate": "turn_completed", "prompt_id": prompt}, "_x.ai/session/update")


def _agent_row(text, stamp):
    return _native(stamp, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


def _tool_row(stamp, call="synthetic-call"):
    return _native(stamp, {"sessionUpdate": "tool_call", "toolCallId": call, "title": "synthetic tool"})


def _turn_hold():
    from quarterdeck.harness.capabilities import screen_queue_turn

    hold = screen_queue_turn("grok")
    assert hold is grok_screen.queue_turn_hold
    return hold


def _show_rows(monkeypatch, svc, live, shown):
    def control_frame(_pane):
        prompt = next(i for i, row in enumerate(shown) if row.startswith("  │ ❯ "))
        return ControlFrame(live["pane"], frame(shown), True, (6, prompt))

    monkeypatch.setattr(svc.tmux, "capture", lambda *args, **kwargs: frame(shown))
    monkeypatch.setattr(svc.tmux, "read_control_frame", control_frame, raising=False)


def _preview_rows(data, payload):
    return _show(data["screens"]["1"], data["payloads"][0], grok_screen.queue_preview(payload))


def _literal_rows(rows, literal):
    """Replace the first numbered row with this exact text. The text is not a preview call."""
    marker = "     #1 "
    out, replaced = [], False
    for row in rows:
        stripped = row.rstrip(" ")
        if stripped.startswith(marker) and not replaced:
            out.append(marker + literal + row[len(stripped):])
            replaced = True
        else:
            out.append(row)
    assert replaced
    return out


def _own_envelope(svc, seat, record, at, *, body="A fictional queued task.", payload=None, phase="submitted"):
    message = svc.store.new("order", "sender", seat.name, body)
    if payload is None:
        payload = post.typed([message])
    attempt = svc.attempts.open(message, seat.name, "%1", 123, seat.launched().at)
    proof = pending.Proof.begin(seat, attempt, payload)
    proof.save(phase=phase, since=at.isoformat(), at=at.isoformat(), record=str(record))
    return message, payload, attempt, proof


def _open_turn(record, at):
    record.write_text(_user_row("Initial fictional turn is still running.", at - timedelta(seconds=30)))


def test_a_late_row_of_this_message_stays_quiet_while_its_turn_is_open(setup, monkeypatch):
    """Confirm looks before the row exists. The later measured preview is this journal's own envelope."""
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    message, payload, attempt, proof = _own_envelope(svc, seat, record, at)
    draft = seat.harness.screen(frame(data["draft"]))
    proof.save(shown=draft.box.rstrip(" "))
    assert proof.late_queue_candidate() is True and "screen_queue" not in proof.data
    _show_rows(monkeypatch, svc, live, data["screens"]["0"])
    door = Door(seat)
    door.proof, door.before_submit = proof, draft
    delivery = door.confirm(payload)  # the fixture's confirm already looks once
    assert delivery.result == "pending"
    proof.finish(delivery.result)
    assert proof.data["phase"] == "submitted" and "screen_queue" not in proof.data
    svc.attempts.close(attempt, "pending", "synthetic submission")
    rows = _preview_rows(data, payload)
    _show_rows(monkeypatch, svc, live, rows)
    later = at + timedelta(seconds=601)
    monkeypatch.setattr(post, "now", lambda: later)
    screen = Door(seat).screen()
    assert screen.working is True and screen.box == ""
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    before = proof.path.read_bytes()
    assert proof.reading(seat, screen, now=later) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    assert proof.path.read_bytes() == before
    facts = watch.facts(svc.ship, svc.tmux, walls=[], login=[])
    assert seat.name not in facts.needs_human
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "queued" and saved["screen_queue"] is True
    assert svc.attempts.latest()[message.id] == "queued"
    assert len(svc.attempts.for_message(message.id)) == 1
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert seat.harness.keys.send_now is None


def test_a_row_whose_payload_names_another_message_is_not_promoted(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    other = svc.store.new("order", "sender", seat.name, "A fictional queued task.")
    _, payload, _, proof = _own_envelope(svc, seat, record, at, payload=post.typed([other]))
    assert proof.data["message"] != other.id
    assert proof.late_queue_candidate() is False
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    later = at + timedelta(seconds=601)
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    missed = proof.reading(seat, screen, now=later)
    assert missed[1:] == ("needs a human", False) and "exceeded 600s" in missed[0]
    before = proof.path.read_bytes()
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "submitted" and "screen_queue" not in saved
    assert proof.path.read_bytes() == before


def test_a_same_shape_row_without_this_id_is_not_this_message(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    body = "A fictional queued task."
    message, payload, _, proof = _own_envelope(svc, seat, record, at, body=body)
    other = svc.store.new("order", "sender", seat.name, body)
    foreign = post.typed([other])
    own_preview, other_preview = grok_screen.queue_preview(payload), grok_screen.queue_preview(foreign)
    suffix = own_preview[own_preview.index(" (+"):]
    assert own_preview != other_preview
    assert own_preview.split(" · ", 1)[0] == other_preview.split(" · ", 1)[0]
    assert other_preview.endswith(suffix) and payload.count("\n") == foreign.count("\n")
    assert proof.late_queue_candidate() is True
    later = at + timedelta(seconds=601)
    truncated = own_preview.split(" · ", 1)[0]
    for shown, text in ((_preview_rows(data, foreign), other_preview),
                        (_show(data["screens"]["1"], data["payloads"][0], truncated), truncated)):
        assert any(text in row for row in shown)
        _show_rows(monkeypatch, svc, live, shown)
        screen = Door(seat).screen()
        assert not proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
        missed = proof.reading(seat, screen, now=later)
        assert missed[1:] == ("needs a human", False) and "exceeded 600s" in missed[0]
    before = proof.path.read_bytes()
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "submitted" and "screen_queue" not in saved
    assert proof.path.read_bytes() == before
    assert message.id != other.id


def test_a_visible_row_in_the_wrong_phase_is_not_a_late_queue(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    rows = _preview_rows(data, payload)
    _show_rows(monkeypatch, svc, live, rows)
    later = at + timedelta(seconds=601)
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    proof.save(phase="prepared")
    prepared = proof.reading(seat, screen, now=later)
    assert prepared[1:] == ("needs a human", False) and "paste/submit outcome uncertain" in prepared[0]
    proof.save(phase="submitting")
    submitting = proof.reading(seat, screen, now=later)
    assert submitting[1:] == ("needs a human", False) and "paste/submit outcome uncertain" in submitting[0]
    proof.save(phase="pasting", look={"at": at.isoformat(), "outcome": "submit raised", "saw": "submit raised"})
    pasting = proof.reading(seat, screen, now=later)
    assert pasting[1:] == ("needs a human", False) and "submit outcome uncertain" in pasting[0]
    assert proof.late_queue_candidate() is False
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "pasting" and "screen_queue" not in saved


def test_a_late_row_on_a_stale_launch_is_refused(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    own = proof.data["identity"]
    proof.save(identity={**own, "pid": own["pid"] + 1})
    later = at + timedelta(seconds=601)
    changed = proof.reading(seat, Door(seat).screen(), now=later)
    assert changed[1:] == ("needs a human", False) and "pane/process/launch" in changed[0]
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "submitted" and "screen_queue" not in saved
    monkeypatch.setattr(post, "now", lambda: later)
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0


def test_an_unproved_turn_uses_the_ordinary_inspection_and_is_not_retyped(setup, monkeypatch):
    queue_turn_hold = _turn_hold()

    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    started = at - timedelta(seconds=30)
    later_user = at + timedelta(seconds=10)
    record.write_text(
        _user_row("Initial fictional turn is still running.", started)
        + _user_row("A later fictional turn.", later_user))
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    assert queue_turn_hold(record, at, at + timedelta(seconds=20)) is None
    early = at + timedelta(seconds=120)
    age = int(max(0, (early - at).total_seconds()))
    assert proof.reading(seat, screen, now=early) == (
        f"queued on screen; waiting for record confirmation ({age}s of 600s)", "record confirmation", True)
    later = at + timedelta(seconds=601)
    unknown = proof.reading(seat, screen, now=later)
    assert unknown[1:] == ("needs a human", False) and "queued in Grok; turn state unknown" in unknown[0]
    assert service.person_only(unknown[0])
    before = proof.path.read_bytes()
    monkeypatch.setattr(post, "now", lambda: later)
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before
    with record.open("a") as stream:
        stream.write(_completed(at + timedelta(seconds=40), "synthetic-later"))
    assert queue_turn_hold(record, at, at + timedelta(seconds=41)) is None
    still = proof.reading(seat, screen, now=at + timedelta(seconds=41))
    assert still[2] is True and "not resent" not in still[0] and "turn state unknown" not in still[0]


def test_recovery_and_a_human_session_are_not_late_promotions(setup, monkeypatch):
    from dataclasses import replace

    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    later = at + timedelta(seconds=601)
    screen = Door(seat).screen()
    assert proof.late_queue_candidate() is True
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    for key in ("recovery", "receipt_refresh", "paste_clear"):
        proof.data[key] = {"marker": True}
        assert proof.late_queue_candidate() is False
        blocked = proof.reading(seat, screen, now=later)
        assert blocked[1:] == ("needs a human", False) and blocked[2] is False
        del proof.data[key]
    assert proof.late_queue_candidate() is True
    seat.ship.sessions[seat.spec.session] = replace(seat.session, human=True)
    human = proof.reading(seat, screen, now=later)
    assert human[1:] == ("needs a human", False) and "exceeded 600s" in human[0]
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "submitted" and "screen_queue" not in saved


def test_a_flagged_row_uses_its_own_turn_end_and_a_later_turn_does_not_move_it(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    started = at - timedelta(seconds=40)
    since = at - timedelta(seconds=20)
    ended = at - timedelta(seconds=10)
    later_started = at
    later_ended = at + timedelta(seconds=15)
    record.write_text(
        _user_row("Initial fictional turn is still running.", started)
        + _completed(ended, "synthetic-prior")
        + _user_row("A later fictional turn.", later_started)
        + _completed(later_ended, "synthetic-later"))
    data = sample(112)
    payload = data["payloads"][0]
    message = svc.store.new("order", "sender", seat.name, "A fictional queued task.")
    attempt = svc.attempts.open(message, seat.name, "%1", 123, seat.launched().at)
    proof = pending.Proof.begin(seat, attempt, payload)
    proof.save(phase="queued", screen_queue=True, since=since.isoformat(), record=str(record))
    assert proof.late_queue_candidate() is False  # the matched flag does not need this journal's envelope
    _show_rows(monkeypatch, svc, live, data["screens"]["1"])
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    before = proof.path.read_bytes()
    grace = ended + timedelta(seconds=4)
    assert proof.reading(seat, screen, now=grace) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    assert proof.reading(seat, screen, now=grace)[2] is True
    expired = proof.reading(seat, screen, now=ended + timedelta(seconds=5))
    assert expired[1:] == ("needs a human", False) and "not resent" in expired[0]
    assert service.person_only(expired[0])
    # The later completion is only one second behind this clock. It must not open a new five seconds.
    again = proof.reading(seat, screen, now=later_ended + timedelta(seconds=1))
    assert again[1:] == ("needs a human", False) and "not resent" in again[0]
    assert proof.path.read_bytes() == before
    monkeypatch.setattr(svc, "alarm_recipients", lambda *_: ["operator"])
    svc.needs_human(seat)
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    own = proof.data["identity"]
    proof.save(identity={**own, "pid": own["pid"] + 1})
    changed = proof.reading(seat, screen, now=grace)
    assert changed[1] == "needs a human" and changed[2] is False
    proof.save(identity=own)
    with record.open("a") as stream:
        stream.write(_user_row(payload, later_ended + timedelta(seconds=2)))
    assert proof.reading(seat, screen, now=later_ended + timedelta(seconds=3)) is None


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


def test_one_extra_line_is_singular_and_other_counts_do_not_match():
    """The measured suffix for one further line is singular. The row text is written out, not taken from the preview."""
    payload = "qd > answer from sender · ans-a1b2 · re ord-abcd\nA fictional queued note.\n"
    assert payload.endswith("\n") and payload.count("\n") == 2
    head = payload.split("\n", 1)[0]
    literal = head + " (+1 line)"
    assert grok_screen.queue_preview(payload) == literal
    assert grok_screen.queue_row_texts(payload) == (literal, head)
    data = sample("response-256")
    harness = GrokHarness()
    shown = harness.screen(frame(_literal_rows(data["screens"]["1"], literal)))
    assert harness.queued_waiting(payload, shown)
    assert grok_screen.matches_queue(payload, shown)
    # The complete head remains a row. A wrong count, a plural for one line, or another suffix is not.
    assert harness.queued_waiting(payload, harness.screen(frame(_literal_rows(data["screens"]["1"], head))))
    for wrong in (
        head + " (+1 lines)",
        head + " (+2 lines)",
        head + " (+2 line)",
        head + " (+3 lines)",
        head + " (+1 Line)",
        head + " (1 line)",
        head + " (+1 line more)",
    ):
        screen = harness.screen(frame(_literal_rows(data["screens"]["1"], wrong)))
        assert not harness.queued_waiting(payload, screen)
        assert not grok_screen.matches_queue(payload, screen)
    plural = (
        "qd > order from sender · ord-a1b2 · re ord-abcd\n"
        "A fictional queued task.\n"
        "qd > reply: qd post report --re ord-a1b2\n"
    )
    assert plural.endswith("\n") and plural.count("\n") == 3
    plural_head = plural.split("\n", 1)[0]
    plural_literal = plural_head + " (+2 lines)"
    assert grok_screen.queue_preview(plural) == plural_literal
    plural_screen = harness.screen(frame(_literal_rows(data["screens"]["1"], plural_literal)))
    assert harness.queued_waiting(plural, plural_screen)
    assert not harness.queued_waiting(payload, plural_screen)
    assert not harness.queued_waiting(plural, shown)
    three = plural_head + "\none\ntwo\nthree\n"
    assert three.count("\n") == 4
    three_literal = plural_head + " (+3 lines)"
    assert grok_screen.queue_preview(three) == three_literal
    assert harness.queued_waiting(three, harness.screen(frame(_literal_rows(data["screens"]["1"], three_literal))))
    assert not harness.queued_waiting(three, harness.screen(frame(_literal_rows(data["screens"]["1"], plural_head + " (+3 line)"))))


def test_a_held_look_on_a_two_line_answer_stays_quiet_on_its_open_turn(setup, monkeypatch):
    """Submitted, unflagged, one look already held. The singular row is this answer, and its own turn is still open."""
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    parent = svc.store.new("order", "captain", seat.name, "A fictional parent order.")
    message = svc.store.new("answer", "sender", seat.name, "A fictional queued note.", re=parent.id)
    payload = post.typed([message])
    assert payload.endswith("\n") and payload.count("\n") == 2
    head = payload.split("\n", 1)[0]
    assert head.startswith("qd > answer from ") and " · re " in head
    literal = head + " (+1 line)"
    assert grok_screen.queue_preview(payload) == literal
    attempt = svc.attempts.open(message, seat.name, "%1", 123, seat.launched().at)
    proof = pending.Proof.begin(seat, attempt, payload)
    proof.save(phase="submitted", since=at.isoformat(), at=at.isoformat(), record=str(record),
               look={"at": at.isoformat(), "outcome": "held", "saw": "typed once more already; never again by itself"})
    assert proof.data["phase"] == "submitted" and "screen_queue" not in proof.data
    assert proof.data["look"]["outcome"] == "held"
    assert proof.late_queue_candidate() is True
    data = sample("response-256")
    _show_rows(monkeypatch, svc, live, _literal_rows(data["screens"]["1"], literal))
    screen = Door(seat).screen()
    assert seat.harness.queued_waiting(payload, screen)
    assert grok_screen.matches_queue(payload, screen)
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    before = proof.path.read_bytes()
    assert proof.reading(seat, screen, now=at) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    later = at + timedelta(seconds=601)
    assert proof.reading(seat, screen, now=later) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    assert proof.path.read_bytes() == before
    facts = watch.facts(svc.ship, svc.tmux, walls=[], login=[])
    assert seat.name not in facts.needs_human
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "queued" and saved["screen_queue"] is True
    assert saved["look"]["outcome"] == "held"
    assert svc.attempts.latest()[message.id] == "queued"
    assert len(svc.attempts.for_message(message.id)) == 1
    monkeypatch.setattr(post, "now", lambda: later)
    svc.reconcile()
    again = json.loads(proof.path.read_text())
    assert again["phase"] == "queued" and again["screen_queue"] is True
    assert len(svc.attempts.for_message(message.id)) == 1
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert seat.harness.keys.send_now is None


def _unknown_clock(proof, seat, screen, at):
    queue_turn_hold = _turn_hold()

    record = proof.data["record"]
    for seconds in (599, 600, 601):
        now = at + timedelta(seconds=seconds)
        assert queue_turn_hold(record, at, now) is None
        got = proof.reading(seat, screen, now=now)
        if seconds < 600:
            assert got == (
                f"queued on screen; waiting for record confirmation ({seconds}s of 600s)",
                "record confirmation", True)
        else:
            assert got[1:] == ("needs a human", False)
            assert "queued in Grok; turn state unknown" in got[0]
            assert "not resent" not in got[0]


def test_a_turn_that_ended_before_submission_keeps_the_ordinary_inspection(setup, monkeypatch):
    """The newest turn that started before submission is not proof of it when that turn had already ended."""
    queue_turn_hold = _turn_hold()

    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    ended = at - timedelta(seconds=10)
    record.write_text(
        _user_row("A fictional turn that already ended.", at - timedelta(seconds=40))
        + _completed(ended, "synthetic-prior"))
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    _, turns = grok_record.Reader.read(record)
    closed = turns[-1].ended
    assert closed < at
    assert queue_turn_hold(record, closed, closed) == "grace"
    assert queue_turn_hold(record, closed, closed + timedelta(seconds=5)) == "expired"
    assert queue_turn_hold(record, closed + timedelta(seconds=1), closed + timedelta(seconds=1)) is None
    _unknown_clock(proof, seat, screen, at)
    before = proof.path.read_bytes()
    monkeypatch.setattr(post, "now", lambda: at + timedelta(seconds=601))
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before
    assert proof.data["phase"] == "submitted" and "screen_queue" not in proof.data


def test_an_unproved_record_keeps_the_ordinary_inspection_and_is_not_retyped(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    owned = str(record)

    def check(prepare):
        prepare()
        _unknown_clock(proof, seat, screen, at)
        before = proof.path.read_bytes()
        monkeypatch.setattr(post, "now", lambda: at + timedelta(seconds=601))
        svc.looks()
        assert live["pasted"] == live["submitted"] == 0
        assert proof.path.read_bytes() == before

    absent = record.parent / "absent.jsonl"
    check(lambda: proof.save(record=str(absent)))
    blocked = record.parent / "blocked"
    blocked.mkdir()
    check(lambda: proof.save(record=str(blocked)))
    check(lambda: (proof.save(record=owned), record.write_text(
        _user_row("A fictional turn that starts after submission.", at + timedelta(seconds=5))
        + _completed(at + timedelta(seconds=20), "synthetic-later"))))
    check(lambda: record.write_text(
        _user_row("Initial fictional turn is still running.", at - timedelta(seconds=30))
        + _user_row("A later fictional turn.", at + timedelta(seconds=10))))
    assert proof.data["phase"] == "submitted" and "screen_queue" not in proof.data


def test_an_uncertain_submit_is_not_promoted(setup, monkeypatch):
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    _open_turn(record, at)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    proof.save(phase="uncertain")
    assert proof.late_queue_candidate() is False
    for seconds in (599, 600, 601):
        got = proof.reading(seat, screen, now=at + timedelta(seconds=seconds))
        assert got[1:] == ("needs a human", False)
        assert "paste/submit outcome uncertain" in got[0]
        assert "turn state unknown" not in got[0]
        assert "record confirmation" not in got[1]
    before = proof.path.read_bytes()
    svc.reconcile()
    saved = json.loads(proof.path.read_text())
    assert saved["phase"] == "uncertain" and "screen_queue" not in saved
    monkeypatch.setattr(post, "now", lambda: at + timedelta(seconds=601))
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before


def _stale_open(record, since):
    """The closed input's time is still on the state, and a turn is open without a new user input."""
    state, turns = grok_record.Reader.read(record)
    assert state.turn_open is True
    assert state.last_input_at is not None and state.last_input_at <= since
    owned = [turn for turn in turns if turn.started == state.last_input_at and turn.input == state.last_input]
    assert len(owned) == 1 and owned[0].timed and owned[0].ended is not None
    return owned[0]


def test_an_agent_or_tool_row_after_the_recorded_close_expires_with_that_close(setup, monkeypatch):
    """ensure_turn after a timed close leaves the closed input's time. That does not keep the queue open."""
    hold = _turn_hold()
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    started = at - timedelta(seconds=30)
    ended = at + timedelta(seconds=5)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    closed = None
    for extra in (
        _agent_row("A fictional reply after the close.", ended + timedelta(seconds=1)),
        _tool_row(ended + timedelta(seconds=1)),
    ):
        record.write_text(
            _user_row("Initial fictional turn is still running.", started)
            + _completed(ended, "synthetic-prior")
            + extra)
        closed = _stale_open(record, at).ended
        assert closed >= at
        assert hold(record, at, closed + timedelta(seconds=4)) == "grace"
        assert hold(record, at, closed + timedelta(seconds=5)) == "expired"
        assert proof.reading(seat, screen, now=closed + timedelta(seconds=4)) == (
            "queued on screen; waiting for record confirmation", "record confirmation", True)
        alarm = proof.reading(seat, screen, now=closed + timedelta(seconds=5))
        assert alarm[1:] == ("needs a human", False) and "not resent" in alarm[0]
        assert "turn state unknown" not in alarm[0]
        assert (closed + timedelta(seconds=5) - at).total_seconds() < 600
    before = proof.path.read_bytes()
    monkeypatch.setattr(post, "now", lambda: closed + timedelta(seconds=5))
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before


def test_an_orphan_row_with_no_enclosing_turn_keeps_the_ordinary_inspection(setup, monkeypatch):
    """A turn that ended before submission stays unknown after an agent or tool row, with no retype."""
    hold = _turn_hold()
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    ended = at - timedelta(seconds=10)
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    assert proof.native_queue_visible(seat, screen, proof.screen_queue_policy())
    for extra in (
        _agent_row("A fictional reply after the close.", ended + timedelta(seconds=1)),
        _tool_row(ended + timedelta(seconds=1)),
    ):
        record.write_text(
            _user_row("A fictional turn that already ended.", ended - timedelta(seconds=30))
            + _completed(ended, "synthetic-prior")
            + extra)
        assert _stale_open(record, at).ended < at
        assert hold(record, at, at) is None
        assert hold(record, at, at + timedelta(seconds=4)) is None
        assert hold(record, at, at + timedelta(seconds=601)) is None
        _unknown_clock(proof, seat, screen, at)
    before = proof.path.read_bytes()
    monkeypatch.setattr(post, "now", lambda: at + timedelta(seconds=601))
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before
    assert proof.data["phase"] == "submitted" and "screen_queue" not in proof.data


def test_output_inside_the_open_user_turn_keeps_the_queue_quiet(setup, monkeypatch):
    """Agent or tool output during the user turn that is still open is that turn, including after an earlier close."""
    hold = _turn_hold()
    svc, seat, live, record = _grok_seat(setup)
    at = post.now()
    record.write_text(
        _user_row("Initial fictional turn is still running.", at - timedelta(seconds=30))
        + _agent_row("A fictional reply inside the open turn.", at - timedelta(seconds=10))
        + _tool_row(at - timedelta(seconds=5), "synthetic-open-call"))
    state, turns = grok_record.Reader.read(record)
    assert state.turn_open is True and turns == []
    assert state.last_input_at is not None and state.last_input_at <= at
    assert hold(record, at, at + timedelta(seconds=601)) == "open"
    data = sample("response-256")
    _, payload, _, proof = _own_envelope(svc, seat, record, at)
    _show_rows(monkeypatch, svc, live, _preview_rows(data, payload))
    screen = Door(seat).screen()
    later = at + timedelta(seconds=601)
    assert proof.reading(seat, screen, now=later) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    record.write_text(
        _user_row("A fictional turn that already ended.", at - timedelta(seconds=40))
        + _completed(at - timedelta(seconds=20), "synthetic-prior")
        + _user_row("A later fictional turn.", at - timedelta(seconds=5))
        + _agent_row("A fictional reply inside the later turn.", at))
    state, turns = grok_record.Reader.read(record)
    assert state.turn_open is True and len(turns) == 1
    assert state.last_input_at is not None and state.last_input_at <= at
    assert all(turn.started != state.last_input_at or turn.input != state.last_input for turn in turns)
    assert hold(record, at, later) == "open"
    assert proof.reading(seat, screen, now=later) == (
        "queued on screen; waiting for record confirmation", "record confirmation", True)
    before = proof.path.read_bytes()
    monkeypatch.setattr(post, "now", lambda: later)
    svc.looks()
    assert live["pasted"] == live["submitted"] == 0
    assert proof.path.read_bytes() == before


def test_the_same_input_in_the_same_second_is_not_treated_as_still_open(tmp_path):
    from datetime import datetime, timezone

    when = datetime.fromtimestamp(1_700_000_100, timezone.utc)
    record = tmp_path / "updates.jsonl"
    record.write_text(
        _user_row("Same fictional line.", when)
        + _completed(when, "synthetic-prior")
        + _user_row("Same fictional line.", when))
    state, turns = grok_record.Reader.read(record)
    assert state.turn_open is True
    assert any(turn.started == state.last_input_at and turn.input == state.last_input for turn in turns)
    assert _turn_hold()(record, when, when) == "grace"

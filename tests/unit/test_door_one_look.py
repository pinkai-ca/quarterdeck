"""The door's one look at a delivery it cannot confirm, and qd submit. Synthetic Codex seat, stand-in tmux."""

from datetime import datetime, timedelta
import json

import pytest

from quarterdeck import idle, pending, post
from .test_pending_delivery import input_row, send, setup  # noqa: F401


def unconfirmed(svc, seat, monkeypatch):
    """A delivery submitted and never confirmed, past the door's wait: what the door cannot confirm."""
    message, proof = send(svc, seat)
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)
    monkeypatch.setattr(post, "now", lambda: later)
    assert proof.reading(seat, None)[1] == "needs a human"
    return message, proof


def looks(proof):
    return pending.Proof(proof.path, json.loads(proof.path.read_text())).data.get("look")


# The look's fixed reason on every real program today: no adapter argues that its record only ever grows.
NO_APPEND_ONLY = ("its program's reader makes no argument that its record is never truncated and grown again, so the "
                  "delivery's window is not proved covered; confirm it in the seat, or deliver it by hand")


def held_silently_after(svc, seat, live, proof, message, reason):
    """The one look held once with REASON, journalled it, typed and pressed nothing, and never acts again by itself."""
    typed = (live["pasted"], live["submitted"])
    assert pending.one_look(svc, seat) == [f"{message.short} to {seat.name}: held · {reason}"]
    assert looks(proof)["outcome"] == "held" and looks(proof)["saw"] == reason[:200]
    assert (live["pasted"], live["submitted"]) == typed, "nothing typed or pressed"
    assert pending.one_look(svc, seat) == [] and (live["pasted"], live["submitted"]) == typed, "never again by itself"


def argues_append_only(seat, monkeypatch):
    """The synthetic seat's adapter states the explicit argument a retype needs: its record only ever grows."""
    monkeypatch.setattr(seat.harness, "append_only_record", "synthetic: this stand-in record is only appended to",
                        raising=False)


def test_the_record_shows_it_so_it_counts_as_delivered(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    input_row(record, post.typed([message], second=(message.id,)), post.now())  # recorded in its second form
    assert pending.one_look(svc, seat) == [f"{message.short} to worker: delivered (the record shows it)"]
    assert looks(proof)["outcome"] == "delivered" and svc.attempts.latest()[message.id] == "delivered"
    assert live["pasted"] == 1 and live["submitted"] == 1, "nothing typed or pressed"


def test_its_exact_text_still_in_the_box_is_submitted_once(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    assert live["box"], "the paste still sits in the box"
    [line] = pending.one_look(svc, seat)
    assert "submitted from the box" in line and live["submitted"] == 2 and live["pasted"] == 1
    assert looks(proof)["outcome"] == "submitted"
    assert pending.one_look(svc, seat) == [] and live["submitted"] == 2, "the one look is never repeated"


def test_an_empty_box_an_idle_seat_and_no_record_types_it_once_more_with_the_same_id(setup, monkeypatch):
    svc, seat, live, record = setup
    argues_append_only(seat, monkeypatch)
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = ""
    monkeypatch.setattr(idle, "reading", lambda seat, **kwargs: (None, None))  # the one idle proof, standing in
    [line] = pending.one_look(svc, seat)
    assert "typed once more" in line and live["pasted"] == 2
    assert live["box"].startswith(f"qd > second delivery of {message.id}; you may have it already: act on it once")
    assert looks(proof)["outcome"] == "retyped"
    second = [p for p in pending.journals(seat)[0] if p.path != proof.path]
    assert second and second[0].data["look"]["outcome"] == "second delivery"
    live["box"] = ""
    pending.one_look(svc, seat)
    assert live["pasted"] == 2, "never typed again by itself"


# -- the record must prove the absence: read whole, unchanged, nothing skipped ----------------------------------

def unread_row(record, stamp):
    """A user row the reader cannot read: no known input text, so it skips it and counts it."""
    with record.open("a") as stream:
        stream.write(json.dumps({"type": "response_item", "timestamp": stamp.isoformat(), "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_image", "image_url": "synthetic"}]}}) + "\n")


def empty_and_idle(setup, monkeypatch, *, argued=True):
    svc, seat, live, record = setup
    if argued:
        argues_append_only(seat, monkeypatch)
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = ""
    monkeypatch.setattr(idle, "reading", lambda seat, **kwargs: (None, None))  # the one idle proof, standing in
    return svc, seat, live, record, message, proof


def held_once(svc, seat, live, proof, words):
    [line] = pending.one_look(svc, seat)
    assert "held · " in line and words in line and "deliver it by hand" in line, line
    assert live["pasted"] == 1, "never typed again"
    assert looks(proof)["outcome"] == "held" and words in looks(proof)["saw"]
    assert pending.one_look(svc, seat) == [] and live["pasted"] == 1, "the one look is never repeated"
    return line


def test_an_input_row_the_reader_could_not_read_holds_the_look_with_what_to_do(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    unread_row(record, post.now())
    line = held_once(svc, seat, live, proof, "its record holds 1 input row(s) the reader could not read")
    assert "response_item: no known input text x1" in line and message.body not in line, "fixed words, no content"


def test_no_joined_record_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    monkeypatch.setattr(seat, "record", lambda: None)
    held_once(svc, seat, live, proof, "no record is joined to this launch")


def test_a_record_that_cannot_be_read_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)

    def refuses(*args, **kwargs):
        raise OSError("synthetic unreadable record")
    monkeypatch.setattr(pending.input_receipt, "receipt", refuses)
    held_once(svc, seat, live, proof, "its record could not be read")


def test_a_record_that_changes_while_read_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    real = pending.input_receipt.receipt

    def grows(*args, **kwargs):
        found = real(*args, **kwargs)
        with record.open("a") as stream:  # a row the reader ignores, written while it read
            stream.write(json.dumps({"type": "event_msg", "timestamp": post.now().isoformat(),
                                                   "payload": {"type": "token_count"}}) + "\n")
        return found
    monkeypatch.setattr(pending.input_receipt, "receipt", grows)
    held_once(svc, seat, live, proof, "its record changed while it was read")


def test_an_emptied_record_s_own_skip_is_said_before_its_truncation(setup, monkeypatch):
    """Diagnostics first: the reader counts an emptied record itself, and that count is the reason."""
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    record.write_text("")
    line = held_once(svc, seat, live, proof, "its record holds 1 input row(s) the reader could not read")
    assert "(record: no recognized native history x1)" in line and "truncated" not in line


def test_a_record_truncated_since_the_delivery_holds_the_look(setup, monkeypatch):
    """With a clean skip account and the stand-in's explicit append-only argument, a shorter record holds."""
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    size = proof.data["record_window"]["size"]
    row = json.loads(record.read_text().splitlines()[0])
    record.write_text(json.dumps(row, separators=(",", ":")) + "\n")  # the same file and row, fewer bytes
    assert 0 < record.stat().st_size < size
    held_once(svc, seat, live, proof, "its record was replaced or truncated since it was delivered")


def test_a_record_replaced_since_the_delivery_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    replacement = record.with_name("replacement.jsonl")
    replacement.write_bytes(record.read_bytes() + record.read_bytes())
    replacement.replace(record)  # another file at the same path, longer than before
    held_once(svc, seat, live, proof, "its record was replaced or truncated since it was delivered")


def test_a_program_whose_reader_makes_no_append_only_argument_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch, argued=False)
    held_once(svc, seat, live, proof, "its program's reader makes no argument that its record is never truncated")


def test_a_partial_last_row_the_reader_counts_is_said_first(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    with record.open("a") as stream:
        stream.write('{"type": "event_msg", "timestamp": "')  # a row still being written
    line = held_once(svc, seat, live, proof, "its record holds 1 input row(s) the reader could not read")
    assert "(json: invalid JSON x1)" in line and "whole line" not in line


def test_a_record_ending_on_a_partial_line_holds_the_look(setup, monkeypatch):
    """With a clean skip account and the stand-in's explicit append-only argument, a partial last line holds."""
    from quarterdeck.harness.types import Inputs
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    with record.open("a") as stream:
        stream.write('{"type": "event_msg", "timestamp": "')
    monkeypatch.setattr(pending.input_receipt, "receipt", lambda *args, **kwargs: (None, Inputs()))
    held_once(svc, seat, live, proof, "its record does not end on a whole line")


def test_a_matching_input_without_a_fresh_timed_receipt_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    earlier = datetime.fromisoformat(proof.data["since"]) - timedelta(minutes=1)
    input_row(record, post.typed([message]), earlier)  # before the delivery: the receipt passes over it
    held_once(svc, seat, live, proof, "a matching input without a fresh timed receipt")


def test_a_journal_without_a_record_window_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    data = json.loads(proof.path.read_text())
    data.pop("record_window")  # as a journal written before the window was kept
    proof.path.write_text(json.dumps(data))
    held_once(svc, seat, live, proof, "its delivery journal keeps no record window")


def test_a_database_record_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    record.with_name(record.name + "-wal").write_bytes(b"")
    held_once(svc, seat, live, proof, "its record is a database")


def test_a_record_other_than_the_one_delivered_against_holds_the_look(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    other = record.with_name("other.jsonl")
    other.write_bytes(record.read_bytes())
    monkeypatch.setattr(seat, "record", lambda: other)
    held_once(svc, seat, live, proof, "the joined record is not the one it was delivered against")


def test_the_delivery_journal_keeps_its_record_window(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    info = record.stat()
    assert proof.data["record_window"] == dict(device=info.st_dev, inode=info.st_ino, size=info.st_size)
    good = proof.data["record_window"]
    for bad in ({"device": 1, "inode": 2}, dict(good, size=-1), dict(good, anchor="extra"), "x"):
        with pytest.raises(ValueError):
            pending.validate(dict(proof.data, record_window=bad), seat.name)


def test_an_unread_row_is_said_first_on_a_program_that_makes_no_append_only_argument(setup, monkeypatch):
    """The default path, no adapter opted in: what the reader skipped is the reason, before the program's."""
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch, argued=False)
    unread_row(record, post.now())
    line = held_once(svc, seat, live, proof, "its record holds 1 input row(s) the reader could not read")
    assert "response_item: no known input text x1" in line and "makes no argument" not in line


@pytest.mark.parametrize("unproved", ["busy", "unreadable idle proof"])
def test_an_undetermined_look_is_journalled_and_said_even_where_the_seat_is_not_proved_idle(setup, monkeypatch, unproved):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch, argued=False)
    if unproved == "busy":
        monkeypatch.setattr(idle, "reading", lambda seat, **kwargs: (None, "a turn is running"))
    else:
        monkeypatch.setattr(idle, "reading", lambda seat, **kwargs: (None, "idle proof unreadable"))
    unread_row(record, post.now())
    held_once(svc, seat, live, proof, "its record holds 1 input row(s) the reader could not read")


class Unaccounted(list):
    """Input evidence whose skip account is missing or malformed."""

    def __init__(self, account):
        super().__init__()
        self.account = account

    def diagnostics(self):
        if self.account == "raises":
            raise RuntimeError("synthetic")
        return self.account


@pytest.mark.parametrize("account", ["absent", "raises", None, {"total": "1", "counts": []}, {"total": 1},
                                     {"total": -1, "counts": []},
                                     {"total": 1, "counts": [{"kind": "k", "reason": 2, "count": 1}]}])
def test_an_absent_or_malformed_skip_account_holds_the_look(setup, monkeypatch, account):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch, argued=False)
    evidence = [] if account == "absent" else Unaccounted(account)
    monkeypatch.setattr(pending.input_receipt, "receipt", lambda *args, **kwargs: (None, evidence))
    held_once(svc, seat, live, proof, "its record's input reader gives no account of what it skipped")


def test_a_receipt_confirms_whatever_else_the_reader_skipped(setup, monkeypatch):
    svc, seat, live, record, message, proof = empty_and_idle(setup, monkeypatch)
    unread_row(record, post.now())
    input_row(record, post.typed([message]), post.now())
    assert pending.one_look(svc, seat) == [f"{message.short} to worker: delivered (the record shows it)"]
    assert live["pasted"] == 1 and looks(proof)["outcome"] == "delivered"


def test_text_still_in_the_box_is_submitted_as_before_even_where_the_record_cannot_prove_absence(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    unread_row(record, post.now())
    assert live["box"], "the paste still sits in the box"
    [line] = pending.one_look(svc, seat)
    assert "submitted from the box" in line and live["submitted"] == 2 and live["pasted"] == 1


def test_receipt_gives_confirmed_s_outcome_with_the_evidence_it_read(setup, monkeypatch):
    from quarterdeck import input_receipt
    svc, seat, live, record = setup
    message, _ = send(svc, seat)
    since = post.now() - timedelta(minutes=5)
    unread_row(record, post.now())
    forms = post.delivered_forms(message)
    outcome, inputs = input_receipt.receipt(seat.harness, record, forms, since)
    assert outcome is None and outcome == input_receipt.confirmed(seat.harness, record, forms, since)
    assert inputs.diagnostics()["total"] == 1
    input_row(record, post.typed([message]), post.now())
    outcome, inputs = input_receipt.receipt(seat.harness, record, forms, since)
    assert outcome == "delivered" == input_receipt.confirmed(seat.harness, record, forms, since)


def test_anything_else_stays_held_and_the_look_is_journalled(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = "synthetic foreign draft"
    held_silently_after(svc, seat, live, proof, message, NO_APPEND_ONLY)
    assert live["pasted"] == 1 and live["submitted"] == 1
    assert proof.reading(seat, None)[1] == "needs a human", "held as today"


def test_qd_submit_presses_only_the_exact_pending_text(setup, monkeypatch):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = "synthetic other text"
    assert pending.submit(svc, seat) == "refused: worker's box shows 'synthetic other text', not exactly a pending message of worker"
    live["box"] = ""
    assert pending.submit(svc, seat) == "refused: worker's box is empty"
    assert live["submitted"] == 1
    live["box"] = proof.data["payload"].rstrip("\n")
    line = pending.submit(svc, seat)
    assert line.startswith(f"{message.short} to worker: submitted from the box") and live["submitted"] == 2


def test_the_service_answers_a_submit_request_through_the_same_path(setup, monkeypatch):
    svc, seat, live, record = setup
    unconfirmed(svc, seat, monkeypatch)
    live["box"] = ""
    assert svc.answer({"kind": "submit", "seat": "worker"}) == "refused: worker's box is empty"



def traced_opens(patch, folder):
    """Every open of a file under the folder, by name, through the ways the code reads a file."""
    import os
    from pathlib import Path
    opened = []
    for method in ("open", "read_text", "read_bytes"):
        def traced(self, *args, _original=getattr(Path, method), **kwargs):
            if folder in self.parents:
                opened.append(self.name)
            return _original(self, *args, **kwargs)
        patch.setattr(Path, method, traced)
    real_open = os.open

    def traced_open(file, flags, *args, **kwargs):
        # A runtime/post read opens the file name from the held directory, not Path.open.
        name = os.fsdecode(file)
        base = Path(name).name
        if base.endswith('.json') and (folder / base).is_file() or folder in Path(name).parents:
            opened.append(base)
        return real_open(file, flags, *args, **kwargs)

    patch.setattr(os, 'open', traced_open)
    return opened


def test_a_pass_with_nothing_unconfirmed_opens_no_journal_and_finds_the_one_that_is(setup, monkeypatch):
    """The look's candidates come from the attempts the pass already holds: settled history is never opened."""
    import json
    svc, seat, live, record = setup
    message, proof = send(svc, seat)
    svc.attempts.close(next(a for a in svc.attempts.all() if a.message == message.id), "delivered", "synthetic")
    proof.finish("delivered")
    folder, template = proof.path.parent, proof.data
    attempt = json.loads((svc.attempts.dir / proof.path.name).read_text())
    for n in range(400):  # many settled deliveries: delivered journals and delivered attempts
        name = f"ord-20261101-0000-desk-{n:04x}-1.json"
        (folder / name).write_text(json.dumps({**template, "attempts": [name]}))
        (svc.attempts.dir / name).write_text(json.dumps({**attempt, "message": name[:-7], "result": "delivered"}))
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)

    svc.reconcile()  # the pass loads the attempts once, in its own reconcile
    with monkeypatch.context() as patch:
        opened = traced_opens(patch, folder)
        patch.setattr(svc.attempts, "all", lambda: pytest.fail("the look loads no attempts of its own"))
        patch.setattr(post, "now", lambda: later)
        svc.looks()
    assert opened == [], "a pass with nothing unconfirmed opens no journal"
    assert live["pasted"] == 1 and live["submitted"] == 1

    live["box"] = ""
    second, unsettled = send(svc, seat, body="a second synthetic payload")  # one the door will not confirm
    svc.reconcile()
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)
    with monkeypatch.context() as patch:
        opened = traced_opens(patch, folder)
        patch.setattr(post, "now", lambda: later)
        svc.looks()
    assert set(opened) == {unsettled.path.name}, "only the journal its unconfirmed attempt names"
    assert looks(unsettled)["outcome"] == "submitted" and live["submitted"] == 3


# -- a retype that did not type is still owed it; one that did is the only one ----------------------------------

def ready_to_retype(setup, monkeypatch):
    svc, seat, live, record = setup
    argues_append_only(seat, monkeypatch)
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = ""
    monkeypatch.setattr(idle, "reading", lambda seat, **kwargs: (None, None))  # the one idle proof, standing in
    return svc, seat, live, message, proof


def typings(live):
    return live["pasted"], live["submitted"]


def retyped_once(svc, seat, live, message, proof):
    """The owed retype on a clear pass: typed once, the old journal cancelled, and never again."""
    [line] = pending.one_look(svc, seat)
    assert "typed once more" in line and typings(live) == (2, 2)
    assert live["box"].startswith(f"qd > second delivery of {message.id}")
    assert looks(proof)["outcome"] == "retyped"
    assert pending.Proof(proof.path, json.loads(proof.path.read_text())).data["phase"] == "cancelled"
    live["box"] = ""
    assert pending.one_look(svc, seat) == [] and typings(live) == (2, 2), "never a third typing"


def owed(proof, svc, message, why):
    data = json.loads(proof.path.read_text())
    assert data["phase"] not in pending.TERMINAL, "the old journal stays as it was"
    assert data["look"]["outcome"] == pending.NOT_TYPED and why in data["look"]["saw"]
    assert all(a.detail != pending.RETYPED for a in svc.attempts.for_message(message.id)), "no attempt closed as retyped"


def test_a_retype_the_door_obstructs_is_still_owed_and_typed_once_on_a_clear_pass(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)
    from quarterdeck.door import Door
    with monkeypatch.context() as patch:
        patch.setattr(Door, "initial_obstruction", lambda self, screen: "synthetic obstruction")
        [line] = pending.one_look(svc, seat)
        assert "retype not typed" in line and "synthetic obstruction" in line and "still owed" in line
        assert typings(live) == (1, 1), "nothing typed"
        owed(proof, svc, message, "synthetic obstruction")
        assert pending.one_look(svc, seat) == [] and typings(live) == (1, 1), "the same reason is said once"
    retyped_once(svc, seat, live, message, proof)


def test_a_retype_withheld_after_its_attempt_opened_is_still_owed(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)
    from quarterdeck import paste_refusal
    calls = []

    def refused(*args, **kwargs):  # passes the look's own check, then refuses inside the door's delivery
        calls.append(1)
        return "synthetic paste refusal" if len(calls) > 1 else None
    with monkeypatch.context() as patch:
        patch.setattr(paste_refusal, "refused", refused)
        [line] = pending.one_look(svc, seat)
        assert "retype not typed" in line and typings(live) == (1, 1)
        assert svc.attempts.latest()[message.id] == "withheld", "the second attempt is the latest"
        owed(proof, svc, message, "withheld")
    retyped_once(svc, seat, live, message, proof)


def test_a_retype_whose_delivery_raises_is_still_owed(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)
    from quarterdeck.door import Door

    def raises(self, *args, **kwargs):
        raise RuntimeError("synthetic failure before the paste")
    with monkeypatch.context() as patch:
        patch.setattr(Door, "deliver", raises)
        [line] = pending.one_look(svc, seat)
        assert "retype not typed" in line and "RuntimeError" in line and typings(live) == (1, 1)
        owed(proof, svc, message, "RuntimeError")
        second = [p for p in pending.journals(seat)[0] if p.path != proof.path]
        assert [p.data["phase"] for p in second] == ["cancelled"], "the reserved second journal never pasted"
    retyped_once(svc, seat, live, message, proof)


def test_a_service_that_dies_between_the_second_typing_and_the_cancel_never_types_a_third_time(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)

    class Death(BaseException):
        pass

    def dies(*args, **kwargs):
        raise Death()
    with monkeypatch.context() as patch:
        patch.setattr(pending, "_settle_retype", dies)
        with pytest.raises(Death):
            pending.one_look(svc, seat)
    assert typings(live) == (2, 2), "the second delivery typed once"
    assert looks(proof)["outcome"] == pending.RETYPING, "the old journal still says it was being retyped"
    assert not pending._RETYPING, "the process's own mark went with it"
    live["box"] = ""
    lines = pending.one_look(svc, seat)  # the next pass, the next service
    assert lines == [f"{message.short} to worker: typed once more (settled after the service ended mid-retype)"]
    assert typings(live) == (2, 2), "no third typing"
    assert looks(proof)["outcome"] == "retyped"
    assert pending.one_look(svc, seat) == [] and typings(live) == (2, 2)


def test_a_service_that_dies_before_the_second_typing_leaves_it_owed_and_typed_once(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)

    class Death(BaseException):
        pass

    def dies(*args, **kwargs):
        raise Death()
    with monkeypatch.context() as patch:
        patch.setattr(svc, "_deliver_claimed", dies)
        with pytest.raises(Death):
            pending.one_look(svc, seat)
    assert typings(live) == (1, 1) and looks(proof)["outcome"] == pending.RETYPING
    [settled, typed] = pending.one_look(svc, seat)
    assert "retype not typed: settled after the service ended mid-retype" in settled
    assert "typed once more" in typed and typings(live) == (2, 2)
    live["box"] = ""
    assert pending.one_look(svc, seat) == [] and typings(live) == (2, 2)

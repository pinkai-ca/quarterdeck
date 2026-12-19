"""Grok 1.0.77 folds a long paste to a chip that names its size, "[Pasted: N KB]", not its lines.

Measured on 28 November 2026 through the door on a throwaway Grok seat at 120 x 30 with truecolor: 16,498 and
204,915 bytes of generated LF prose drew "[Pasted: 16 KB]" and "[Pasted: 204 KB]" in the line chip's palette, and
the door held both as unmeasured text styling; 4,209 and 8,305 bytes still drew "[Pasted: N lines]" and were
delivered. 16,522 characters with 3,595 three-byte marks, 23,710 bytes, drew "[Pasted: 23 KB]": N counts UTF-8
bytes. The frames are those measurements, with the workspace path and message ids made neutral. tmux here is a stand-in that
draws them; no program, server, credential or provider is touched.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
import json
from types import SimpleNamespace

import pytest

from quarterdeck import pending
from quarterdeck.door import Door
from quarterdeck.harness import grok_screen
from quarterdeck.harness.grok import GrokHarness
from quarterdeck.harness.types import Screen
from tests.conftest import FIXTURES
from tests.unit.test_door_one_look import NO_APPEND_ONLY, looks, unconfirmed
from tests.unit.test_pending_delivery import setup  # noqa: F401
from tests.unit.test_grok_empty_box import ordinary  # noqa: F401
from tests.unit.test_grok_seeded_composer import seeded  # noqa: F401

SIZED_204, SIZED_16, IDLE_120 = "folded-size-204kb-120", "folded-size-16kb-120", "idle-120"
SIZED_23_MARKED = "folded-size-23kb-nonascii-120"  # 16,522 characters, 23,710 bytes
COLUMNS = GrokHarness().box_columns(120)


def measured(name: str) -> dict:
    return json.loads((FIXTURES / "grok/1.0.77" / f"{name}.json").read_text())


def frame(name: str) -> str:
    return "\n".join(measured(name)["lines"]) + "\n"


def chip_row(name: str, old: str, new: str) -> str:
    """The measured frame with ``old`` replaced in the chip's row, its padding kept to the measured right edge."""
    rows = measured(name)["lines"]
    at = next(i for i, row in enumerate(rows) if "Pasted:" in row)
    assert old in rows[at]
    row = rows[at].replace(old, new, 1)
    grow = len(grok_screen.SGR.sub("", row)) - len(grok_screen.SGR.sub("", rows[at]))
    border = row.rindex("\x1b[38;2;80;80;88m│")
    padding = row.rindex(" " * 20, 0, border)
    row = row[:padding] + " " * (20 - grow) + row[padding + 20:]
    return "\n".join([*rows[:at], row, *rows[at + 1:]]) + "\n"


def prose(size: int, *, lines: int = 40, tail: str = "") -> str:
    """ASCII LF prose of exactly ``size`` characters, ending in one LF, with ``tail`` before that LF."""
    row = "Synthetic neutral prose for a sized paste; nothing here is an instruction.\n"
    body = (row * (size // len(row) + 1))[:size - len(tail) - 1]
    assert body.count("\n") >= lines - 1
    return body + tail + "\n"


# -- the reader: the measured chip, and nothing beside it ---------------------------------------------------


@pytest.mark.parametrize("name,kilobytes", [(SIZED_204, 204), (SIZED_16, 16)])
def test_the_measured_size_chip_reads_as_an_idle_draft(name, kilobytes):
    screen = grok_screen.read(frame(name))

    assert isinstance(screen, grok_screen.SizedDraft)
    assert screen.box.rstrip(" ") == f"[Pasted: {kilobytes} KB]"
    assert screen.working is False and screen.unknown is None and screen.interruption is None
    assert screen.shows == {"model": "Grok 4.7", "effort": "low"}
    assert screen.draft_evidence == grok_screen.SizedPaste(kilobytes)


@pytest.mark.parametrize("name", [SIZED_204, SIZED_16])
def test_the_measured_payload_sizes_are_the_chip_in_decimal_thousands_rounded_down(name):
    payload = measured(name)["payload"]
    evidence = grok_screen.read(frame(name)).draft_evidence
    # 204,915 bytes read 204: neither 1024-byte units (200) nor rounding to the nearest (205).
    assert payload["bytes"] // 1000 == payload["chars"] // 1000 == evidence.kilobytes
    adapter = GrokHarness()
    same = prose(payload["chars"])
    assert len(same.encode()) // 1000 == evidence.kilobytes
    assert evidence.matches(adapter.box(same), COLUMNS, 0, 30)


@pytest.mark.parametrize("old,new", [
    ("Pasted: 204 KB", "Pasted: 2040 KB"),  # four digits were never seen
    ("Pasted: 204 KB", "Pasted: 204 MB"),
    ("Pasted: 204 KB", "Pasted: 204 kB"),
    ("Pasted: 204 KB", "Pasted: 0204 KB"),
    ("Pasted: 204 KB", "Pasted: 204 KB extra"),
    # The chip's own palette, and the padding after it, are as measured in truecolor.
    ("\x1b[38;2;200;200;200mPasted: 204 KB", "\x1b[38;2;201;201;201mPasted: 204 KB"),
    ("\x1b[38;2;65;65;65m\x1b[48;2;17;17;17m[", "\x1b[38;5;238m\x1b[48;5;233m["),
    ("\x1b[38;2;225;225;225m\x1b[48;2;20;20;20m" + " " * 10, "\x1b[38;2;225;225;225m\x1b[48;2;21;21;21m" + " " * 10),
])
def test_an_unmeasured_size_chip_stays_unknown(old, new):
    screen = grok_screen.read(chip_row(SIZED_204, old, new))

    assert screen.box is None and screen.working is None and screen.unknown
    assert not isinstance(screen, grok_screen.SizedDraft)


@pytest.mark.parametrize("hint", [
    "  Shift+Tab:mode  │  Ctrl+c:cancel  │  Ctrl+x:shortcuts",
    "  Enter:queue  │  Alt+Enter:newline  │  Shift+Tab:mode  │  Ctrl+c:cancel",
    "  Shift+Tab:mode  │  Ctrl+x:shortcuts",
])
def test_the_size_chip_outside_the_measured_idle_draft_hint_stays_unknown(hint):
    rows = measured(SIZED_204)["lines"]
    at = next(i for i, row in enumerate(rows) if "Alt+Enter" in row)
    rows = [*rows[:at], hint, *rows[at + 1:]]

    screen = grok_screen.read("\n".join(rows) + "\n")

    assert screen.box is None and screen.working is None
    assert screen.unknown == grok_screen.SIZED_WORKING


def test_the_line_chip_keeps_its_own_reading():
    screen = grok_screen.read(chip_row(SIZED_204, "Pasted: 204 KB", "Pasted: 9 lines"))
    assert not isinstance(screen, grok_screen.SizedDraft)
    assert screen.box.rstrip(" ") == "[Pasted: 9 lines]" and screen.working is False


# -- the payload comparison ----------------------------------------------------------------------------------


@pytest.mark.parametrize("size,matches", [
    (204_000, True), (204_999, True), (203_999, False), (205_000, False), (204 * 1024, False),
])
def test_the_chip_matches_only_a_payload_of_its_thousands(size, matches):
    evidence = grok_screen.read(frame(SIZED_204)).draft_evidence
    assert evidence.matches(GrokHarness().box(prose(size)), COLUMNS, 0, 30) is matches


def test_the_measured_non_ascii_chip_names_its_bytes_not_its_characters():
    payload = measured(SIZED_23_MARKED)["payload"]
    screen = grok_screen.read(frame(SIZED_23_MARKED))

    assert isinstance(screen, grok_screen.SizedDraft) and screen.working is False and screen.unknown is None
    assert screen.box.rstrip(" ") == "[Pasted: 23 KB]"
    assert payload["bytes"] // 1000 == 23 and payload["chars"] // 1000 == payload["utf16_units"] // 1000 == 16
    assert payload["non_ascii"] > 3000


def test_the_chip_matches_by_utf8_bytes_alone():
    evidence = grok_screen.read(frame(SIZED_23_MARKED)).draft_evidence
    adapter = GrokHarness()
    marked = prose(16_522, tail="\u2014" * 3_595)  # the measured shape: 16 thousand characters, 23 thousand bytes
    assert len(marked) // 1000 == 16 and len(marked.encode()) // 1000 == 23
    assert evidence.matches(adapter.box(marked), COLUMNS, 0, 30)
    # 23 thousand characters whose marks carry the bytes past 24 thousand: the characters alone never match.
    wide = prose(23_100, tail="\u2014" * 600)
    assert len(wide) // 1000 == 23 and len(wide.encode()) // 1000 == 24
    assert not evidence.matches(adapter.box(wide), COLUMNS, 0, 30)
    # One two-byte mark carries 23,999 characters to 24,000 bytes, out of the chip's thousand.
    edge = prose(23_999, tail="\u00b7")
    assert len(edge.encode()) == 24_000 and not evidence.matches(adapter.box(edge), COLUMNS, 0, 30)


def test_a_sized_payload_must_be_lf_prose_of_at_least_four_lines():
    evidence = grok_screen.SizedPaste(204)
    adapter = GrokHarness()
    one_line = "x" * 204_500 + "\n"
    assert not evidence.matches(adapter.box(one_line), COLUMNS, 0, 30)
    carriage = prose(204_500).replace("\n", "\r\n", 1)
    assert not evidence.matches(adapter.box(carriage), COLUMNS, 0, 30)
    assert evidence.matches(adapter.box(prose(204_500)), COLUMNS, 0, 30)


# -- the door: one paste, the chip read, one Enter, the record confirms -----------------------------------


@pytest.fixture
def sized(ordinary, monkeypatch):
    captured = measured(IDLE_120)

    def make(chip: str):
        d = ordinary(frame(IDLE_120), tuple(captured["cursor"]), width=120, height=30)
        drawn = frame(chip)
        monkeypatch.setattr(d.tmux, "frame", lambda: drawn if d.tmux.box else frame(IDLE_120))
        door = Door(d.seat)
        door.observation_seconds = 0
        return d, door

    return make


def test_the_idle_composer_at_120_columns_opens_the_door(sized):
    d, door = sized(SIZED_204)
    screen = door.screen()
    assert screen.box == "" and screen.working is False and screen.unknown is None
    assert door.reading().open


def test_a_sized_paste_is_pasted_once_submitted_once_and_confirmed_by_the_record(sized):
    d, door = sized(SIZED_204)
    payload = prose(204_500)
    shown = d.seat.harness.screen(frame(SIZED_204))
    assert door.matches(d.seat.harness.box(payload), shown)
    # A size names which paste it is only right after the door's own paste into the empty box it read.
    assert not door.held_matches(d.seat.harness.box(payload), shown)

    delivery = door.deliver(payload)

    assert d.tmux.sent == [("paste", payload), ("keys", ("Enter",))]
    recorded = d.seat.harness.inputs(d.record)
    assert [item.text for item in recorded].count(payload) == 1
    assert delivery.result == "delivered"


def test_a_marked_paste_of_the_chips_bytes_is_delivered_once(sized):
    d, door = sized(SIZED_23_MARKED)
    payload = prose(16_522, tail="\u2014" * 3_595)

    delivery = door.deliver(payload)

    assert d.tmux.sent == [("paste", payload), ("keys", ("Enter",))]
    assert [item.text for item in d.seat.harness.inputs(d.record)].count(payload) == 1
    assert delivery.result == "delivered"


def test_a_marked_paste_whose_characters_alone_fit_the_chip_is_never_submitted(sized):
    d, door = sized(SIZED_23_MARKED)
    payload = prose(23_100, tail="\u2014" * 600)

    delivery = door.deliver(payload)

    assert d.tmux.sent == [("paste", payload)]
    assert delivery.result == "blind"


@pytest.mark.parametrize("size", [203_999, 205_000])
def test_a_chip_of_another_size_is_never_submitted_or_typed_again(sized, size):
    d, door = sized(SIZED_204)
    payload = prose(size)

    delivery = door.deliver(payload)

    assert d.tmux.sent == [("paste", payload)]
    assert delivery.result == "blind"


# -- a held size chip: never pressed by qd submit or the door's one look --------------------------------------


def test_qd_submit_refuses_a_held_size_chip_even_of_the_matching_size(sized):
    d, door = sized(SIZED_204)
    payload = prose(204_500)
    screen = d.seat.harness.screen(frame(SIZED_204))
    held = SimpleNamespace(data={"phase": "pasting", "payload": payload}, same_launch=lambda seat: True)

    proof, reason = pending._submit_candidate(door, screen, d.seat.pane(), proofs=[held])

    assert proof is None
    assert reason.startswith("refused: worker-1's box shows '[Pasted: 204 KB]")
    assert reason.endswith("not exactly a pending message of worker-1")
    assert d.tmux.sent == []


@dataclass(frozen=True)
class AnyDraft:
    """Draft evidence that matches any payload: only ``proves_contents`` decides the held paths."""

    proves_contents: bool

    def matches(self, _box, _columns, _slack, _height) -> bool:
        return True


@dataclass(frozen=True, kw_only=True)
class EvidencedScreen(Screen):
    draft_evidence: AnyDraft


def evidenced(monkeypatch, proves: bool) -> None:
    real = Door.screen

    def screen(self):
        shown = real(self)
        if shown is None:
            return None
        return EvidencedScreen(**{field.name: getattr(shown, field.name) for field in fields(shown)},
                               draft_evidence=AnyDraft(proves))

    monkeypatch.setattr(Door, "screen", screen)


@pytest.mark.parametrize("proves", [False, True])
def test_the_one_look_presses_held_draft_evidence_only_where_it_proves_contents(setup, monkeypatch, proves):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = "synthetic size-only chip"
    evidenced(monkeypatch, proves)

    lines = pending.one_look(svc, seat)

    if proves:
        assert len(lines) == 1 and "submitted from the box" in lines[0] and live["submitted"] == 2
    else:
        assert lines == [f"{message.short} to {seat.name}: held · {NO_APPEND_ONLY}"]
        assert looks(proof)["outcome"] == "held" and looks(proof)["saw"] == NO_APPEND_ONLY[:200]
        assert live["submitted"] == 1 and live["pasted"] == 1, "nothing typed or pressed"
        assert pending.one_look(svc, seat) == [] and live["submitted"] == 1 and live["pasted"] == 1
        assert proof.reading(seat, None)[1] == "needs a human"


@pytest.mark.parametrize("proves", [False, True])
def test_qd_submit_presses_held_draft_evidence_only_where_it_proves_contents(setup, monkeypatch, proves):
    svc, seat, live, record = setup
    message, proof = unconfirmed(svc, seat, monkeypatch)
    live["box"] = "synthetic size-only chip"
    evidenced(monkeypatch, proves)

    line = pending.submit(svc, seat)

    if proves:
        assert line.startswith(f"{message.short} to worker: submitted from the box") and live["submitted"] == 2
    else:
        assert line == ("refused: worker's box shows 'synthetic size-only chip', "
                        "not exactly a pending message of worker")
        assert live["submitted"] == 1

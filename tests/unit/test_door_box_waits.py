"""The door waits for the box to show the message, its event, never a guess at how fast a program draws.

A synthetic Codex seat and a stand-in tmux whose box the test draws by an injected clock. The clock moves only by
the door's own waits, so twenty seconds of waiting take no real time. Nothing is typed, resent or cleared while it
waits.
"""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import door as doormod
from quarterdeck import paste_refusal, pending, post
from quarterdeck.door import cannot_become, fold_head
from quarterdeck.harness.types import Box
from .test_door_one_look import NO_APPEND_ONLY
from .test_pending_delivery import input_row, setup  # noqa: F401


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def drawn(setup, monkeypatch):
    """The box shows what ``draw`` gives for the seconds since the paste."""
    svc, seat, live, record = setup
    clock = Clock()
    monkeypatch.setattr(doormod, "_clock", clock)
    monkeypatch.setattr(doormod, "_sleep", clock.sleep)
    state = {"pasted_at": None, "draw": lambda text, since: text}

    def paste(*args):
        live["pasted"] += 1
        state["pasted"], state["text"], state["pasted_at"] = args[1], args[1].rstrip("\n"), clock.now

    def capture(*a, **k):
        box = ""
        if state["pasted_at"] is not None:
            box = state["draw"](state["text"], clock.now - state["pasted_at"])
        return "• Working (1s • esc to interrupt)\n› " + box.replace("\n", "\n  ") + "\n\n  test low · /work\n"

    svc.tmux.paste, svc.tmux.capture = paste, capture
    return svc, seat, live, state, clock


def deliver(svc, seat):
    message = svc.store.new("order", "desk", seat.name, "a precise  payload\nsecond line")
    svc.deliver(seat, [message])
    return message


def box_waits(seat):
    log = seat.ship.runtime / "log" / "service.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [row for row in rows if row.get("event") == "box-wait"]


def test_a_box_drawn_at_2_6_seconds_is_submitted_once(drawn):
    svc, seat, live, state, clock = drawn
    state["draw"] = lambda text, since: text if since >= 2.6 else ""
    message = deliver(svc, seat)
    assert live["pasted"] == 1 and live["submitted"] == 1, "typed once, submitted once, nothing cleared"
    assert svc.attempts.latest()[message.id] != "blind"
    [wait] = box_waits(seat)
    assert wait["seat"] == "worker" and wait["program"] == "codex" and wait["outcome"] == "shown"
    assert 2.6 <= wait["seconds"] <= 2.8


def test_a_box_drawn_at_once_is_not_logged(drawn):
    svc, seat, live, state, clock = drawn
    deliver(svc, seat)
    assert live["submitted"] == 1 and box_waits(seat) == []


def test_a_foreign_box_stops_the_wait_at_once(drawn):
    svc, seat, live, state, clock = drawn
    state["draw"] = lambda text, since: "synthetic foreign draft"
    began = clock.now
    message = deliver(svc, seat)
    assert clock.now - began < 1.0, "not the safety stop"
    assert live["pasted"] == 1 and live["submitted"] == 0
    assert svc.attempts.latest()[message.id] in ("blind", "withheld")
    assert box_waits(seat) == []


def test_an_empty_box_that_never_fills_is_blind_at_the_safety_stop(drawn):
    svc, seat, live, state, clock = drawn
    state["draw"] = lambda text, since: ""
    began = clock.now
    message = deliver(svc, seat)
    assert doormod.PASTE_SHOWN_SECONDS <= clock.now - began < doormod.PASTE_SHOWN_SECONDS + 2
    assert svc.attempts.latest()[message.id] == "blind"
    assert live["pasted"] == 1 and live["submitted"] == 0, "nothing typed again, nothing submitted"
    [wait] = box_waits(seat)
    assert wait["outcome"] == "safety stop" and wait["seconds"] >= doormod.PASTE_SHOWN_SECONDS


@pytest.mark.parametrize('final_frame', ['composer', 'unreadable box', 'missing'])
def test_timeout_evidence_uses_its_last_capture_and_same_capture_dimensions(drawn, monkeypatch, final_frame):
    svc, seat, live, state, clock = drawn
    sample = 'm' * 24
    line = f'partial token={sample}'
    state['draw'] = lambda text, since: text.split('\n' + line, 1)[0] + '\n' + line if since >= 4 else ''
    read_pane = seat.read_pane
    clipped_row = 'x' * pending.SCREEN_COLUMNS
    unreadable_rows = ['earlier screen row'] + ['synthetic redraw'] * pending.SCREEN_ROWS
    unreadable_rows += [line, clipped_row + 'cut at the column limit']

    def capture():
        found = read_pane()
        if clock.now < (state['pasted_at'] or clock.now) + doormod.PASTE_SHOWN_SECONDS:
            return found
        if final_frame == 'missing':
            return None
        pane, text = found
        text = '\n'.join(unreadable_rows) if final_frame == 'unreadable box' else 'an unrelated transcript row\n' + text
        return replace(pane, width=91, height=27), text

    monkeypatch.setattr(seat, 'read_pane', capture)
    message = svc.store.new('order', 'desk', seat.name, f'{line}\nmore input\nlast line')
    svc.deliver(seat, [message])
    evidence = pending.active(seat)[0].data['paste_screen']
    assert evidence['timed_out']
    if final_frame == 'composer':
        assert evidence['geometry'] == [91, 27]
        assert evidence['reading'] == 'box visible'
        assert evidence['rows'][-1] == 'partial [masked]'
        assert all(sample not in row and 'unrelated' not in row for row in evidence['rows'])
    elif final_frame == 'unreadable box':
        assert 'paste_comparison' not in pending.active(seat)[0].data
        assert evidence == {'timed_out': True, 'geometry': [91, 27], 'reading': 'no box',
                            'rows': ['synthetic redraw'] * (pending.SCREEN_ROWS - 2) + ['partial [masked]', clipped_row],
                            'cut': 3}
    else:
        assert 'paste_comparison' not in pending.active(seat)[0].data
        assert evidence == {'timed_out': True, 'geometry': None, 'reading': 'no pane captured',
                            'rows': [], 'cut': 0}


def comparison(proof):
    fields = json.loads(proof.path.read_text())['paste_comparison']
    assert set(fields) == {'at', 'geometry', 'ordinary', 'held', 'expected_chars', 'expected_lines',
                           'shown_chars', 'shown_lines'}
    assert post.datetime.fromisoformat(fields.pop('at')).utcoffset() is not None
    return fields


@pytest.mark.parametrize('case', ['curly quote', 'wrap', 'empty'])
def test_a_visible_mismatch_keeps_fixed_whole_box_results(drawn, monkeypatch, case):
    svc, seat, live, state, _ = drawn
    if case == 'curly quote':
        body, draw = "Here's a unique sentence.", lambda text, _: text.replace("'", '’')
    elif case == 'wrap':
        # The held rule accepts the exact edge before the next logical line. The
        # ordinary editor expects its additional empty row after that edge.
        width = live['pane'].width
        body, draw = 'x' * seat.harness.box_columns(width) + '\nend', lambda text, _: text
    else:
        body, draw = 'Unique message for an empty drawing.', lambda *_: ''
    state['draw'] = draw
    read_pane = seat.read_pane
    captured = []

    def capture():
        pane, raw = read_pane()
        if state['pasted_at'] is not None:
            if case == 'curly quote':
                pane = replace(pane, width=91, height=27)
            captured.append(pane)
        return pane, raw

    monkeypatch.setattr(seat, 'read_pane', capture)
    message = svc.store.new('order', 'desk', seat.name, body)
    svc.deliver(seat, [message])
    proof, = pending.active(seat)
    shown = draw(state['text'], None)
    assert comparison(proof) == dict(ordinary='mismatched', held='matched' if case == 'wrap' else 'mismatched',
                                    geometry=[captured[-1].width, captured[-1].height],
                                    expected_chars=len(state['pasted']),
                                    expected_lines=len(post.typed([message]).splitlines()),
                                    shown_chars=len(shown), shown_lines=len(shown.splitlines()))
    assert svc.attempts.latest()[message.id] == 'blind'
    assert (live['pasted'], live['submitted']) == (1, 0)


def test_a_redraw_then_match_keeps_no_comparison(drawn):
    svc, seat, live, state, _ = drawn
    state['draw'] = lambda text, since: '' if since < 0.5 else text
    deliver(svc, seat)
    proof, = pending.active(seat)
    assert 'paste_comparison' not in proof.data
    assert (live['pasted'], live['submitted']) == (1, 1)


@pytest.mark.parametrize('outcome', ['obstructed', 'cleared', 'clear unconfirmed'])
def test_an_alternative_paste_outcome_skips_the_comparison(drawn, monkeypatch, outcome):
    svc, seat, live, state, _ = drawn
    state['draw'] = lambda *_: 'Synthetic different draft'
    calls = []

    def obstruction(self, screen=doormod.UNCAPTURED):
        if outcome == 'obstructed' and state['pasted_at'] is not None:
            return 'synthetic adapter obstruction'
        return None

    def clear(door, *_):
        calls.append('clear')
        if outcome == 'cleared':
            return 'synthetic cleanup finished'
        door.proof.save(paste_clear={'stage': 'checking_empty'})
        return None

    def keep(*_):
        calls.append('comparison')

    monkeypatch.setattr(doormod.Door, 'adapter_obstruction', obstruction)
    monkeypatch.setattr(paste_refusal, 'clear', clear)
    monkeypatch.setattr(doormod.Door, '_keep_paste_comparison', keep)
    message = deliver(svc, seat)
    assert calls == ([] if outcome == 'obstructed' else ['clear'])
    assert svc.attempts.latest()[message.id] == ('withheld' if outcome == 'cleared' else 'blind')
    assert (live['pasted'], live['submitted']) == (1, 0)


def test_the_comparison_does_not_observe_the_pane_again(drawn, monkeypatch):
    svc, seat, live, state, _ = drawn
    state['draw'] = lambda *_: 'Synthetic different draft'
    original = doormod.Door._keep_paste_comparison
    calls = []

    def observe_later(door, *_):
        door.captured_pane = replace(live['pane'], width=91, height=27)

    def keep(door, *args):
        def unexpected(*_):
            calls.append('observation')
            pytest.fail('diagnostics must use the captured frame')
        with monkeypatch.context() as patch:
            patch.setattr(door, 'screen', unexpected)
            patch.setattr(seat, 'read_pane', unexpected)
            patch.setattr(seat, 'pane', unexpected)
            patch.setattr(seat, 'launched', unexpected)
            original(door, *args)

    monkeypatch.setattr(paste_refusal, 'clear', observe_later)
    monkeypatch.setattr(doormod.Door, '_keep_paste_comparison', keep)
    deliver(svc, seat)
    proof, = pending.active(seat)
    fields = comparison(proof)
    assert calls == [] and fields['ordinary'] == 'mismatched'
    assert fields['geometry'] == [live['pane'].width, live['pane'].height]
    assert live['submitted'] == 0


@pytest.mark.parametrize('failed_observation', [None, 'paste_comparison', 'automatic_look', 'explicit_submit'])
def test_manual_submit_keeps_the_automatic_decision_separately(drawn, monkeypatch, failed_observation):
    svc, seat, live, state, _ = drawn
    record = seat.record()
    state['draw'] = lambda *_: 'Synthetic different draft'
    real_save = pending.Proof.save

    def save(proof, **fields):
        if failed_observation in fields:
            raise OSError('synthetic diagnostic write failure')
        return real_save(proof, **fields)

    monkeypatch.setattr(pending.Proof, 'save', save)
    message = deliver(svc, seat)
    proof, = pending.active(seat)
    automatic_at = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 1)
    monkeypatch.setattr(post, 'now', lambda: automatic_at)
    typed = (live['pasted'], live['submitted'])
    assert pending.one_look(svc, seat) == [f'{message.short} to {seat.name}: held · {NO_APPEND_ONLY}']
    after_look = json.loads(proof.path.read_text())
    assert after_look['look']['outcome'] == 'held' and after_look['look']['saw'] == NO_APPEND_ONLY[:200]
    assert pending.one_look(svc, seat) == [] and (live['pasted'], live['submitted']) == typed, 'nothing typed again'
    if failed_observation != 'automatic_look':
        assert after_look['automatic_look'] == dict(at=automatic_at.isoformat(), outcome='held')
    else:
        assert 'automatic_look' not in after_look

    state['draw'] = lambda text, _: text
    manual_at = automatic_at + timedelta(seconds=1)
    monkeypatch.setattr(post, 'now', lambda: manual_at)
    keys = svc.tmux.keys

    def confirm(*args):
        keys(*args)
        input_row(record, state['pasted'], manual_at)

    monkeypatch.setattr(svc.tmux, 'keys', confirm)
    assert 'submitted from the box' in pending.submit(svc, seat)
    final = json.loads(proof.path.read_text())
    assert final['look']['saw'] == 'qd submit' and final['phase'] == 'delivered'
    assert final.get('automatic_look') == after_look.get('automatic_look')
    assert final.get('paste_comparison') == after_look.get('paste_comparison')
    if failed_observation != 'explicit_submit':
        assert final['explicit_submit'] == dict(at=manual_at.isoformat(), outcome='submitted')
    else:
        assert 'explicit_submit' not in final
    assert svc.attempts.latest()[message.id] == 'delivered'
    assert (live['pasted'], live['submitted']) == (1, 1)


def test_a_box_still_drawing_its_start_keeps_the_wait(drawn):
    """A box showing the start of the message, as a program mid-draw would, is waited for."""
    svc, seat, live, state, clock = drawn
    state["draw"] = lambda text, since: text if since >= 5 else text[:int(len(text) * since / 5)]
    message = deliver(svc, seat)
    assert live["submitted"] == 1 and svc.attempts.latest()[message.id] != "blind"
    assert box_waits(seat)[0]["outcome"] == "shown"


def test_a_torn_read_alone_does_not_stop_the_wait(drawn):
    """One read of a foreign box, as a capture mid-redraw may give, is not enough: it must be read so twice."""
    svc, seat, live, state, clock = drawn
    reads = {"n": 0}

    def draw(text, since):
        reads["n"] += 1
        return "torn" if reads["n"] == 2 else (text if since >= 1.0 else "")
    state["draw"] = draw
    deliver(svc, seat)
    assert live["submitted"] == 1


@pytest.mark.parametrize("box, stops", [
    (None, False), ("", False), ("   \n  ", False),
    ("a precise", False), ("a precise  payload\n  second", False), ("a precise payload second line", False),
    ("a pre\n  cise", False),
    ("synthetic foreign draft", True), ("second line", True), ("a precise  payload\nsecond line!", True),
])
def test_what_cannot_become_the_message(box, stops):
    assert cannot_become(Box("a precise  payload\nsecond line"), box) is stops


def fold_of(seat, text):
    """How the Codex box folds this pasted text: '[Pasted Content N chars]', N the text's length."""
    return seat.harness.box(text).folded.replace("\\[", "[").replace("\\]", "]")


def test_a_fold_drawn_in_two_steps_its_first_half_read_twice_is_waited_for(drawn):
    svc, seat, live, state, clock = drawn

    def draw(text, since):
        fold = fold_of(seat, state["pasted"])  # the fold counts the text as pasted
        return fold if since >= 1.0 else fold[:len(fold) // 2]
    state["draw"] = draw
    message = deliver(svc, seat)
    assert live["pasted"] == 1 and live["submitted"] == 1, "the half-drawn fold was waited for"
    assert svc.attempts.latest()[message.id] != "blind"
    assert box_waits(seat) == [], "drawn within the first two seconds"


def test_a_box_that_starts_neither_the_text_nor_its_fold_is_still_stopped_early(drawn):
    svc, seat, live, state, clock = drawn
    state["draw"] = lambda text, since: "[Pasted Content 9"
    began = clock.now
    message = deliver(svc, seat)
    assert clock.now - began < 1.0 and live["submitted"] == 0
    assert svc.attempts.latest()[message.id] in ("blind", "withheld")


@pytest.mark.parametrize("pattern, head", [
    (r"\[Pasted text #\d+ \+2 lines\]", "[Pasted text #"),
    (r"\[Pasted text #\d+ (?:(?:40) chars|\+(?:2) lines)\]", "[Pasted text #"),
    (r"\[paste #\d+ (?:\+2 lines|40 chars)\]", "[paste #"),
    (r"\[Pasted Content 40 chars\]", "[Pasted Content 40 chars]"),
    (r"\[Pasted ~2 lines\]", "[Pasted ~2 lines]"),
    (r"\[Pasted: 5 lines\]", "[Pasted: 5 lines]"),
    (None, ""),
])
def test_a_folds_literal_head(pattern, head):
    assert fold_head(pattern) == head


@pytest.mark.parametrize("drawn, stops", [
    ("[Pasted text #3 +2 li", False), ("[Pasted te", False), ("[Pasted text #", False),
    ("[Pasted text #3 +2 lines]", False), ("[Copied text #3", True), ("Pasted text", True),
])
def test_a_box_that_starts_a_fold_may_still_become_it(drawn, stops):
    box = Box("first\nsecond\nthird", folded=r"\[Pasted text #\d+ \+2 lines\]")
    assert cannot_become(box, drawn) is stops

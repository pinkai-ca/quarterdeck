"""The measured crew layout, using generated rows and the ordinary Door screen reader."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from quarterdeck.door import Door
from quarterdeck.harness import codex, queue_witness as queue
from quarterdeck.harness.codex_screen_forms import BackgroundCapture
from quarterdeck.harness.types import State, Tokens, Turn

VERSION = '0.180.0'
MODEL = 'gpt-6.3-astra'
AT = datetime(2026, 1, 1, tzinfo=UTC)


def completed():
    turn = Turn(1, AT, AT + timedelta(seconds=2), 'ordinary input', 'reply', MODEL, Tokens())
    return State(last_input=turn.input, last_input_at=AT + timedelta(seconds=1), completed_turns=(turn,),
                 turns=1, model=MODEL, effort='high')


def capture(*, preview=False, initial=False, size=(318, 71)):
    width, height = size
    pane = SimpleNamespace(id='%1', pid=123, dead=False, in_mode=False, width=width, height=height)
    launch = SimpleNamespace(pane=pane.id, pid=pane.pid, start='1', at=AT.isoformat(), version=VERSION)
    rows = [''] * height
    prompt = height - 4
    rows[prompt - 1] = rows[prompt + 1] = '─' * width
    rows[prompt] = '› ' + codex.PLACEHOLDER
    rows[prompt + 2] = '  GPT-6.3 Astra high · ~/example · sample'
    rows[prompt + 3] = '  ' + 'x' * (width - 3)
    if preview:
        rows[prompt - 5] = '  Queued follow-up inputs'
        rows[prompt - 4] = '  ↳ another input'
    if initial:
        rows[prompt - 3] = '  ' + 'x' * 17
    text = '\n'.join(rows) + '\n'
    seat = SimpleNamespace(harness=codex.CodexHarness(), tmux=None, session=SimpleNamespace(human=False),
                           read_pane=lambda: (pane, text), pane=lambda: pane, launched=lambda: launch,
                           lookup_record=lambda: None)
    return seat, pane, launch, Door(seat).screen()


def test_crew_reader_distinguishes_the_follow_up_from_drain():
    assert queue.CODEX_DIGESTS[VERSION] == '046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b'
    assert queue.record_first('codex', VERSION)
    seat, pane, launch, screen = capture(preview=True)
    assert 'queue preview' in queue.preview(seat, screen, pane, VERSION, State(turn_open=True), launch)
    seat, pane, launch, screen = capture()
    assert type(screen) is BackgroundCapture
    assert screen == Door(seat).screen()
    assert queue.preview(seat, screen, pane, VERSION, completed(), launch) is None


def test_no_preview_before_the_first_input_or_before_its_completion():
    seat, pane, launch, screen = capture(initial=True)
    assert type(screen) is BackgroundCapture
    assert queue.preview(seat, screen, pane, VERSION, None, launch)
    assert queue.preview(seat, screen, pane, VERSION, completed(), launch)
    seat, pane, launch, screen = capture()
    assert queue.preview(seat, screen, pane, VERSION, State(turn_open=True), launch)
    later = replace(completed(), last_input_at=AT + timedelta(seconds=3))
    assert queue.preview(seat, screen, pane, VERSION, later, launch)


def test_other_background_size_has_no_queue_measurement():
    seat, pane, launch, screen = capture(size=(319, 77))
    assert type(screen) is BackgroundCapture
    assert queue.preview(seat, screen, pane, VERSION, completed(), launch)

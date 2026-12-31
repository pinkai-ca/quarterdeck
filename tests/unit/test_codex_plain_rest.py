"""Codex 0.177.1's plain empty rest at the crew's size: the one negative form that settles an unknown tool state.

Measured passively on six idle crew seats (structure only, 17 December): the plain composer, no frame, at the Door's
own pane of 319 by 77, the turn closed and the record's tool evidence unknown alone. The bottom six rows, after
their right padding of ASCII spaces, are exactly blank, blank, the placeholder, blank, one standard status row and
the agents footer; the raw cells of those six rows were 1, 319, 319, 319, the status and 32. The status rows
measured 76, 70, 77, 76, 76 and 63 cells; no row was oversize or unmeasurable, no padding was other than ASCII
spaces, and no pane was in a mode (the private structural evidence beside rest.jsonl, geometry.jsonl). Every frame here
is generated from that structure: no captured text.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.door import Door
from quarterdeck.harness import codex, codex_cases, codex_screen_forms as forms, queue_witness
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import ActiveTool, Screen, State, Tokens, Turn

NATIVE = CodexHarness()
WIDTH, HEIGHT = 319, 77
VERSION = '0.177.1'
PLACEHOLDER_ROW = '› ' + codex.PLACEHOLDER
FOOTER = codex.UNFRAMED_FOOTER
BASE_STATUS = '  GPT-6.3-Astra high · ~/workspace · '
MEASURED_STATUS = (76, 70, 77, 76, 76, 63)


def status(cells):
    title = 'Generated title '
    return BASE_STATUS + title + 'x' * (cells - len(BASE_STATUS) - len(title))


def rows(cells=76):
    """77 rows: generated transcript, two earlier prompts at -71 and -59, then the measured bottom, padded as
    measured (the six bottom rows' raw cells 1, 319, 319, 319, status, 32)."""
    lines = ['• Generated reply line.'] * HEIGHT
    lines[-71] = '› Generated earlier prompt'
    lines[-59] = '› Generated later prompt'
    lines[-10:-6] = [''] * 4
    lines[-6:] = [' ', ' ' * WIDTH, PLACEHOLDER_ROW.ljust(WIDTH), ' ' * WIDTH, status(cells), FOOTER]
    return lines


def at():
    return datetime(2032, 4, 5, tzinfo=timezone.utc)


def current_launch():
    return SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())


def idle_state(**changes):
    turn = Turn(0, at(), at() + timedelta(seconds=3), 'synthetic input', 'synthetic reply', None, Tokens())
    return replace(State(turn_open=False, pending_tools=None, last_input_at=at(), completed_turns=(turn,)), **changes)


def seat_with(lines, *, width=WIDTH, height=HEIGHT, version=VERSION, pane_id='%7', pid=4242, dead=False,
              in_mode=False, launch_pane=None, launch_pid=None):
    pane = SimpleNamespace(id=pane_id, pid=pid, width=width, height=height, dead=dead, in_mode=in_mode)
    launch = SimpleNamespace(version=version, pane=launch_pane or pane_id, pid=launch_pid or pid, at=at())
    # The same launch object for idle.second's reading and the Door's: one launch, as on a live seat.
    return SimpleNamespace(harness=NATIVE, tmux=None, launched=lambda: launch,
                           read_pane=lambda: (pane, '\n'.join(lines) + '\n'))


def second(seat, state=None, **options):
    events = {}
    state = idle_state() if state is None else state
    hold = idle.check(state)
    result = idle.second(seat, state, hold, observe=codex_cases._collect(events), **options)
    return result, events


def held(seat, state=None, **options):
    (state_out, hold, _), events = second(seat, state, **options)
    return hold is not None and state_out.pending_tools is None, events


# -- the measured form ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('cells', MEASURED_STATUS)
def test_each_measured_rest_settles_the_unknown_tool_state_to_nothing(cells):
    lines = rows(cells)
    assert codex._cells(lines[-2]) == cells and [codex._cells(r) for r in lines[-6:]] == [1, 319, 319, 319, cells, 32]
    (state, hold, saw), events = second(seat_with(lines))
    screen = events['screen']['screen']
    assert type(screen) is forms.PlainRestCapture and screen.frame_width == WIDTH and screen.version == VERSION
    assert events['background']['names'] is None and events['plain-rest']['names'] == ()
    assert hold is None and saw == 'nothing in the background' and state.pending_tools == ()


def test_the_existing_background_reading_is_unchanged_so_no_other_path_gains_a_rest():
    (_, _, _), events = second(seat_with(rows()))
    screen = events['screen']['screen']
    # The qualification diagnostics read background() alone: still nothing there (queue_witness.preview reads it
    # beside plain_rest_capture, which takes no record).
    assert NATIVE.background(screen, VERSION) is None and NATIVE.background_failure(screen, VERSION) == 'type'
    assert forms.plain_rest(screen, idle_state(), VERSION, current_launch()) == ()  # only with the record beside it


def test_the_queue_is_read_on_both_measured_releases_alone():
    # 0.177.1's preview, record-first steps and executable digest: test_codex_177_queue_witness.
    assert queue_witness.unread('codex', VERSION, 'a fresh start') is None
    assert queue_witness.unread('codex', '0.166.0', 'a fresh start') is None
    why = queue_witness.unread('codex', '0.178.0', 'a fresh start')
    assert why is not None and 'does not show whether input is waiting' in why


def test_the_inbox_watch_alone_is_never_proved_by_this_form():
    assert held(seat_with(rows()), own_watch_only=True)[0]


def test_a_text_only_capture_is_never_read_as_this_form():
    screen = NATIVE.screen('\n'.join(rows()) + '\n')  # no Door, no pane: no width witness
    assert type(screen) is Screen and forms.plain_rest(screen, idle_state(), VERSION, current_launch()) is None
    seat = SimpleNamespace(harness=NATIVE, launched=lambda: SimpleNamespace(version=VERSION))
    state = idle_state()
    _, hold, _ = idle.second(seat, state, idle.check(state), screen=screen)
    assert hold.dimension == 'tools-unknown'


# -- one negative for every condition -------------------------------------------------------------------------------

def changed(index, value):
    lines = rows()
    lines[index] = value
    return lines


@pytest.mark.parametrize('lines', [
    changed(-6, 'x'), changed(-5, 'x'), changed(-3, 'x'),  # a blank row that is not blank
    changed(-4, '› Ask Codex to do something'),  # another placeholder
    changed(-4, PLACEHOLDER_ROW + 'x'),
    changed(-2, ''),  # no status row
    changed(-2, status(76).replace(' high · ', ' high fast · ')),  # the fast tier
    changed(-2, ' ' + status(76)),  # indented three
    changed(-2, '  GPT-6.3-Astra high'),  # not the status line's own form
    changed(-1, '  ? for shortcuts'), changed(-1, FOOTER + ' x'), changed(-1, FOOTER[:-1]),  # another footer
    changed(-1, ''),  # the footer missing
    changed(-6, '─' * WIDTH),  # a rule (a frame) above the composer
    changed(-20, '─' * 40),  # a rule anywhere
    changed(-20, '  1 background terminal running · /ps to view · /stop to close'),  # a count anywhere
    changed(-20, 'The generated terminal word appears here'),  # a terminal word anywhere
    changed(-20, '• Generated task (5s • esc to interrupt)'),  # activity anywhere
    changed(-20, '• Working (5s • esc to interrupt)'),  # a working sign anywhere
    changed(-20, 'Generated row (1m 05s)'),  # an activity time anywhere
    changed(-2, BASE_STATUS + 'Generated (5s) title xxxxxxxxxxxxxxxxx'),  # an activity time in the status row
    changed(-20, '  ' + queue_witness.CODEX_PREVIEW[0]),  # a queue preview
    changed(-20, '  ' + queue_witness.CODEX_ITEM + ' generated item'),  # a queued item
    changed(-3, '\t' + ' ' * (WIDTH - 1)),  # padding that is not ASCII spaces
    changed(-5, ' ' * (WIDTH - 1) + ' '),
])
def test_any_other_row_keeps_the_hold(lines):
    assert held(seat_with(lines))[0]


def test_a_status_row_that_wraps_keeps_the_hold():
    lines = rows()
    lines[-7:] = [' ', ' ' * WIDTH, PLACEHOLDER_ROW.ljust(WIDTH), ' ' * WIDTH, status(76), '  more title', FOOTER]
    lines = lines[-HEIGHT:]
    assert held(seat_with(lines))[0]


def test_a_draft_in_the_box_keeps_the_hold():
    assert held(seat_with(changed(-4, '› generated draft')))[0]


@pytest.mark.parametrize('geometry', [(318, 77), (320, 77), (80, 77), (319, 76), (319, 78), (80, 50)])
def test_another_size_keeps_the_hold(geometry):
    width, height = geometry
    lines = rows()
    if height < HEIGHT:
        lines = lines[HEIGHT - height:]
    elif height > HEIGHT:
        lines = ['• Generated reply line.'] * (height - HEIGHT) + lines
    assert held(seat_with(lines, width=width, height=height))[0]


def test_text_rows_that_disagree_with_the_pane_keep_the_hold():
    assert held(seat_with(rows()[1:], height=HEIGHT))[0]  # 76 rows of text from a 77-row pane


@pytest.mark.parametrize('version', ['0.178.0', '0.166.0', '0.177.0', '0.172.0', None])
def test_another_release_keeps_the_hold(version):
    assert held(seat_with(rows(), version=version))[0]


@pytest.mark.parametrize('options', [dict(dead=True), dict(in_mode=True), dict(launch_pane='%8'),
                                     dict(launch_pid=4343)])
def test_a_pane_not_the_launch_s_own_keeps_the_hold(options):
    assert held(seat_with(rows(), **options))[0]


@pytest.mark.parametrize('state', [
    idle_state(open_tool='exec_command'),  # an open tool
    idle_state(active_tools=(ActiveTool('exec_command', at()),)),  # an active tool
    idle_state(queued=('generated',)),  # input waiting
    idle_state(queue_error='generated'),  # queue unknown
    idle_state(turn_open=True),  # a turn open
    idle_state(completed_turns=()),  # the last input not proved completed
])
def test_a_record_not_otherwise_idle_keeps_its_hold(state):
    (state_out, hold, _), events = second(seat_with(rows()), state)
    assert hold is not None and state_out.pending_tools is None
    assert events.get('plain-rest', {}).get('names') is None


def test_a_known_pending_tool_is_never_lifted():
    state = idle_state(pending_tools=('exec_command',))
    assert idle.check(state).dimension == 'tools-pending'
    (state_out, hold, _), _ = second(seat_with(rows()), state)
    assert hold.dimension == 'tools-pending' and state_out.pending_tools == ('exec_command',)


def test_the_reader_alone_refuses_without_the_record():
    (_, _, _), events = second(seat_with(rows()))
    screen = events['screen']['screen']
    launched = current_launch()
    assert forms.plain_rest(screen, None, VERSION, launched) is None
    assert forms.plain_rest(screen, idle_state(pending_tools=()), VERSION, launched) is None
    assert forms.plain_rest(screen, idle_state(), '0.178.0', launched) is None
    assert forms.plain_rest(replace(screen, working=None), idle_state(), VERSION, launched) is None
    assert forms.plain_rest(replace(screen, box='x'), idle_state(), VERSION, launched) is None
    assert forms.plain_rest(replace(screen, unknown='x'), idle_state(), VERSION, launched) is None


def test_the_door_witnesses_only_its_own_pane_and_launch():
    seat = seat_with(rows())
    assert type(Door(seat).screen()) is forms.PlainRestCapture
    assert type(Door(seat_with(rows(), width=318)).screen()) is Screen
    assert type(Door(seat_with(rows(), version='0.178.0')).screen()) is Screen
    framed = rows()
    framed[-5] = framed[-3] = '─' * WIDTH  # the framed composer keeps its own reading, unchanged
    assert type(Door(seat_with(framed)).screen()) is not forms.PlainRestCapture


# -- the launch: the capture's own, and the current one ------------------------------------------------------------

def launches(first, then):
    """idle.second reads the current launch first; every later reading (the Door's, for its capture) is THEN."""
    calls = []

    def launched():
        calls.append(None)
        return first if len(calls) == 1 else then
    return launched


@pytest.mark.parametrize('changes', [dict(pid=4343), dict(at=at() + timedelta(seconds=1)), dict(pane='%8')])
def test_a_capture_of_another_launch_of_the_same_version_keeps_the_hold(changes):
    current = SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())
    other = SimpleNamespace(**{**vars(current), **changes})
    pane = SimpleNamespace(id=other.pane, pid=other.pid, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)
    seat = SimpleNamespace(harness=NATIVE, tmux=None, launched=launches(current, other),
                           read_pane=lambda: (pane, '\n'.join(rows()) + '\n'))
    (state, hold, _), events = second(seat)
    assert type(events['screen']['screen']) is forms.PlainRestCapture  # the Door's own capture, of the other launch
    assert hold.dimension == 'tools-unknown' and state.pending_tools is None
    assert events['plain-rest']['names'] is None


def test_the_reader_needs_the_exact_current_launch():
    (_, _, _), events = second(seat_with(rows()))
    screen = events['screen']['screen']
    current = SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())
    assert forms.plain_rest(screen, idle_state(), VERSION, current) == ()
    for launched in (None, SimpleNamespace(version=VERSION, pane='%7', pid=4242),
                     SimpleNamespace(**{**vars(current), 'pid': 1}),
                     SimpleNamespace(**{**vars(current), 'at': at() + timedelta(microseconds=1)}),
                     SimpleNamespace(**{**vars(current), 'version': '0.178.0'})):
        assert forms.plain_rest(screen, idle_state(), VERSION, launched) is None


@pytest.mark.parametrize('missing', ['id', 'pid', 'width', 'height', 'dead', 'in_mode'])
def test_a_pane_without_a_fact_is_no_witness_and_raises_nothing(missing):
    facts = dict(id='%7', pid=4242, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)
    del facts[missing]
    pane = SimpleNamespace(**facts)
    screen = NATIVE.screen('\n'.join(rows()) + '\n')
    launch = SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())
    assert forms.plain_capture(screen, pane, lambda: launch) is None
    assert forms.plain_capture(screen, SimpleNamespace(width=80), lambda: launch) is None  # the older fakes' pane


def test_a_launch_without_a_fact_is_no_witness():
    screen = NATIVE.screen('\n'.join(rows()) + '\n')
    pane = SimpleNamespace(id='%7', pid=4242, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)
    for launch in (None, SimpleNamespace(version=VERSION, pane='%7', pid=4242)):
        assert forms.plain_capture(screen, pane, lambda: launch) is None

    def unreadable():
        raise OSError('generated')
    assert forms.plain_capture(screen, pane, unreadable) is None


# -- no new control admission: the unknown tool wait clears, the confirmation still holds -------------------------

from .test_codex_live_settings import world  # noqa: E402,F401  (the live-settings stand-ins: Door, request, clock)


@pytest.mark.parametrize(('name', 'value'), [('effort', 'xhigh'), ('service_tier', 'fast'), ('model', 'gpt-6.3-astra')])
def test_a_live_setting_on_this_form_is_still_held_and_nothing_is_typed(world, monkeypatch, name, value):
    (state, hold, _), events = second(seat_with(rows()))
    capture = events['screen']['screen']
    assert hold is None and state.pending_tools == ()  # the tool wait no longer stops the control here
    monkeypatch.setattr(idle, 'reading', lambda seat: (state, None))
    world.screens = [capture]
    said = world.owner.control(world.seat, name, value)
    # Codex's controls are decisive: only a matched framed status row shows the current value (codex.confirms).
    assert said.startswith(f'{name} held: the screen does not show the current {name} whole; nothing typed')
    assert world.typed == [] and world.saved == []
    assert NATIVE.confirms(NATIVE.control(name), value, capture, state) is None


# -- the release checks hash the screen helpers their reading reaches -------------------------------------------------

import ast  # noqa: E402
import shutil  # noqa: E402
from pathlib import Path  # noqa: E402

from quarterdeck.harness import opencode_cases, reader_stamp  # noqa: E402

PACKAGE = Path(codex.__file__).parents[1]


def dispatched(program):
    """The quarterdeck modules capabilities imports for PROGRAM's branches, as written."""
    tree = ast.parse((PACKAGE / 'harness' / 'capabilities.py').read_text())
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        tests = [n for n in ast.walk(node.test) if isinstance(n, ast.Constant) and n.value == program]
        if not tests:
            continue
        for inner in node.body:
            for imported in ast.walk(inner):
                if isinstance(imported, ast.ImportFrom) and imported.level == 1 and imported.module:
                    found.add(f'harness/{imported.module}.py')
                elif isinstance(imported, ast.ImportFrom) and imported.level == 1:
                    found.update(f'harness/{alias.name}.py' for alias in imported.names)
    return found


@pytest.mark.parametrize(('cases', 'program', 'helpers'), [
    (codex_cases, 'codex', {'harness/capabilities.py', 'harness/codex_screen_forms.py', 'harness/codex_editor.py'}),
    (opencode_cases, 'opencode', {'harness/capabilities.py'}),
])
def test_the_release_contract_hashes_every_screen_helper_its_reading_reaches(cases, program, helpers):
    assert helpers <= set(cases.FILES) and len(set(cases.FILES)) == len(cases.FILES)
    assert dispatched(program) <= set(cases.FILES), dispatched(program) - set(cases.FILES)
    assert all((PACKAGE / name).is_file() for name in cases.FILES)


@pytest.mark.parametrize(('cases', 'helper'), [
    (codex_cases, 'harness/codex_screen_forms.py'), (codex_cases, 'harness/codex_editor.py'),
    (codex_cases, 'harness/codex_census.py'),
    (codex_cases, 'harness/capabilities.py'), (opencode_cases, 'harness/capabilities.py'),
])
def test_an_edit_to_a_helper_alone_moves_the_contract_source(tmp_path, cases, helper):
    for name in cases.FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PACKAGE / name, tmp_path / name)
    before = reader_stamp.files_stamp(cases.FILES, root=tmp_path)
    assert before == reader_stamp.files_stamp(cases.FILES)  # the copy is the package as it stands
    with open(tmp_path / helper, 'a') as stream:
        stream.write('\n# a generated edit\n')
    assert reader_stamp.files_stamp(cases.FILES, root=tmp_path) != before

"""Generated 0.178.0 completion shapes and independent tool lifetime evidence."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.door import Door
from quarterdeck.harness import codex, codex_cases
from .test_codex_background_177 import LONG, ONE, RULE, TWO, unread
from .test_codex_completed_items_ordinary import ITEMS, completed, counted_message, row, summarized, versioned, write


VERSION = '0.178.0'


def test_both_measured_counts_are_metadata(tmp_path):
    rows = versioned(VERSION, counted_message(count=0), counted_message(phase='final_answer'))
    state = codex.state(write(tmp_path, rows))
    assert state.turn_open is False and state.pending_tools == () and idle.check(state) is None


@pytest.mark.parametrize('entry', [
    counted_message(count=True), counted_message(count=-1), counted_message(count='1'),
    counted_message(phase='other'), summarized(), summarized(raw=('generated',)),
])
def test_nearby_shapes_remain_unknown(tmp_path, entry):
    assert codex.state(write(tmp_path, versioned(VERSION, entry))).pending_tools is None


def test_count_requires_exact_shape_and_version(tmp_path):
    assert codex.state(write(tmp_path, versioned('0.178.1', counted_message()))).pending_tools is None
    for entry in (counted_message(), completed(ITEMS[3])):
        if entry['payload']['item']['type'] == 'AgentMessage':
            entry['payload']['extra'] = False
        else:
            entry['payload']['content_token_count'] = 4
        assert codex.state(write(tmp_path, versioned(VERSION, entry))).pending_tools is None


def test_independent_opaque_calls_hold_after_matched_returns(tmp_path):
    middle = [counted_message()]
    for index in range(4):
        call = f'generated-{index}'
        middle.extend([
            row('response_item', dict(type='custom_tool_call', name='exec', call_id=call, input='void 0')),
            completed(dict(ITEMS[3], id=f'command-{index}', status='completed' if index else 'failed',
                           exit_code=0 if index else 1)),
            row('response_item', dict(type='custom_tool_call_output', call_id=call,
                                      output=[{'type': 'text', 'text': 'generated'}])),
        ])
    middle.append(counted_message(phase='final_answer'))
    state, turns = codex.read(write(tmp_path, versioned(VERSION, *middle)))
    assert len(turns) == 1 and len(turns[0].tools) == 4
    assert all(tool.seconds is not None and tool.failed is False for tool in turns[0].tools)
    assert state.turn_open is False and state.pending_tools is None
    assert idle.check(state).dimension == 'tools-unknown'


# Rebuild both measured wraps with generated status fields. The shorter form fits on one row.
UNWRAPPED = ('  GPT-6.2-Sol high · ~/workspace',)
THREE_ROWS = (LONG[0].replace('~/', '~/abc/'), LONG[1].replace('Generated', 'GeneratedTest'), LONG[2])
TWO_ROWS = (THREE_ROWS[0], '  descriptions')


def rows(status=LONG):
    return ['• Generated reply', *([''] * 43), '› Ask Codex to do anything', *([''] * (4 - len(status))),
            *status, '  ← for agents · ? for shortcuts']


def seat_with(lines, width=80, version=VERSION):
    return SimpleNamespace(harness=codex.CodexHarness(), tmux=None,
                           launched=lambda: SimpleNamespace(version=version),
                           read_pane=lambda: (SimpleNamespace(width=width), '\n'.join(lines) + '\n'))


def second(seat, **options):
    events = {}
    state = unread()
    result = idle.second(seat, state, idle.check(state), observe=codex_cases._collect(events), **options)
    return result, events


@pytest.mark.parametrize(('status', 'widths'), [
    (UNWRAPPED, (32,)), (TWO_ROWS, (76, 14)), (THREE_ROWS, (76, 79, 10)), (LONG, (72, 75, 10)),
])
def test_door_reads_live_and_exited_frames_of_one_terminal(status, widths):
    assert tuple(map(codex._cells, status)) == widths
    lines = rows(status)
    lines[41] = ONE
    seat = seat_with(lines)
    (state, hold, _), events = second(seat)
    live = events['screen']['screen']
    assert live.working is None and not idle.at_rest(live)
    assert events['skip']['reason'] == 'not-at-rest' and 'background' not in events
    assert state.pending_tools is None and hold.dimension == 'tools-unknown'
    assert seat.harness.background_failure(live, VERSION) == 'activity'

    lines[41] = ''
    (state, hold, saw), events = second(seat)
    plain = events['screen']['screen']
    assert idle.at_rest(plain) and plain.frame_width == 80
    assert events['background']['names'] == () and state.pending_tools == ()
    assert hold is None and saw == 'nothing in the background'
    assert seat.harness.background_failure(plain, VERSION) == 'passed'
    assert second(seat, own_watch_only=True)[0][1].dimension == 'tools-unknown'
    assert seat.harness.background(plain, '0.177.1') is None
    assert seat.harness.background(seat.harness.screen(plain.text), VERSION) is None


# Both frames use three status rows. The generated title changes the two continuation widths.
EXITED = (THREE_ROWS[0], LONG[1].replace('Generated', 'GeneratedExtra'), '  example')
QUALIFICATION = (THREE_ROWS[0], LONG[1].replace('Generated', 'GeneratedX'), '  descriptions')


def framed_rows(status=EXITED):
    lines = rows()
    lines[43] = lines[45] = RULE
    lines[46:49] = [*status, *([''] * (3 - len(status)))]
    return lines


@pytest.mark.parametrize(('status', 'widths'), [
    (EXITED, (76, 80, 9)), (QUALIFICATION, (76, 76, 14)), (UNWRAPPED, (32,)), (TWO_ROWS, (76, 14)),
])
def test_framed_exit_requires_the_door_width(status, widths):
    lines = framed_rows(status)
    seat = seat_with(lines)
    (state, hold, saw), events = second(seat)
    frame = events['screen']['screen']
    assert isinstance(frame, codex.FramedScreen) and idle.at_rest(frame)
    padding = 3 - len(widths)
    assert lines[46:49] == [*status, *([''] * padding)]
    assert seat.harness.footer_shape(frame) == dict(
        width=80, status=widths[0], count=2,
        rows=[dict(cls='indented-2', cells=n) for n in widths[1:]] + [dict(cls='blank', cells=0)] * padding)
    assert codex._status_wrapped(lines[46:49 - padding], frame.frame_width)
    assert seat.harness.background_failure(frame, VERSION) == 'passed'
    assert events['background']['names'] == () and state.pending_tools == ()
    assert hold is None and saw == 'nothing in the background'
    assert second(seat, own_watch_only=True)[0][1].dimension == 'tools-unknown'

    bare = seat.harness.screen(frame.text)
    assert isinstance(bare, codex.FramedScreen) and vars(bare) == vars(frame)
    assert seat.harness.background_failure(bare, VERSION) == 'width'
    (state, hold, _), events = second(seat, screen=bare)
    assert events['background']['names'] is None and events['skip']['reason'] == 'unmeasured-form'
    assert state.pending_tools is None and hold.dimension == 'tools-unknown'


def test_live_framed_terminal_and_prior_version_readings():
    lines = framed_rows()
    seat = seat_with(lines)
    for count, old in ((ONE, (('terminal', 1),)), (TWO, (('terminal', 2),)), ('', ())):
        lines[41] = count
        screen = Door(seat).screen()
        assert isinstance(screen, codex.FramedScreen) and idle.at_rest(screen)
        assert seat.harness.background(screen, '0.177.1') == old
        assert seat.harness.background(seat.harness.screen(screen.text), '0.177.1') == old
        for version in ('0.166.0', '0.172.0', '0.178.1'):
            assert seat.harness.background(screen, version) is None
        if count:
            assert seat.harness.background_failure(screen, VERSION) == 'count'
            for watch in (True, False):
                (state, hold, _), events = second(seat, own_watch_only=watch)
                assert events['skip']['reason'] == 'unmeasured-form' and events['background']['names'] is None
                assert state.pending_tools is None and hold.dimension == 'tools-unknown'


def assert_held(lines, width=80):
    (state, hold, _), events = second(seat_with(lines, width))
    assert 'screen' in events and state.pending_tools is None
    assert hold.dimension == 'tools-unknown' and events.get('background', {}).get('names') is None


@pytest.mark.parametrize('index,value', [
    (40, '  extra'), (41, '  extra'), (42, '  extra'), (39, ONE), (42, TWO),
    (41, TWO.replace('2', '0')), (41, ONE.replace('terminal', 'terminals')),
    (41, ONE.replace('/ps to view', '/ps to see')), (1, '  1 background'), (1, '  background terminal'),
    (1, '• Working (3s • esc to interrupt)'), (1, '  delayed (5s)'), (41, '  inbox watch'),
    (1, RULE), (39, '  ' + RULE[:20]), (1, '  Terminal running'), (39, '  terminals'),
    (43, ''), (45, ''), (43, RULE[:-1]), (45, ' ' + RULE), (43, '━' * 80),
    (44, '› draft'), (44, '› '), (46, EXITED[0].replace('high', 'high fast')),
    (47, '  short'), (47, ''), (48, '  • Working (5s)'), (48, '   example'), (48, ' example'),
    (48, '  ' + 'x' * 79), (49, '  ? for shortcuts'),
])
def test_framed_near_misses_hold(index, value):
    lines = framed_rows()
    lines[index] = value
    assert_held(lines)


@pytest.mark.parametrize('status', [UNWRAPPED, TWO_ROWS, EXITED])
@pytest.mark.parametrize('index,value', [(1, RULE), (41, ONE), (39, '  terminal'), (1, '  Working (5s)')])
def test_framed_padding_cannot_mask_other_evidence(status, index, value):
    lines = framed_rows(status)
    lines[index] = value
    assert_held(lines)


def test_only_trailing_blanks_in_the_framed_status_area():
    for status in ((), ('', *TWO_ROWS), ('', *UNWRAPPED), ('', '', *UNWRAPPED),
                   (TWO_ROWS[0], '', TWO_ROWS[1]), (*UNWRAPPED, '', '  text'), (*TWO_ROWS, RULE)):
        assert_held(framed_rows(status))
    for status in (UNWRAPPED, TWO_ROWS):
        assert_held(framed_rows(status), None)
        plain = rows()
        plain[46:49] = [*status, *([''] * (3 - len(status)))]
        assert_held(plain)


def test_only_the_measured_framed_placement():
    lines = framed_rows()
    for width in (None, 79, 81):
        assert_held(lines, width)
    for other in (lines[1:], [''] + lines, lines + [''], lines[:43] + [lines[44]] + lines[46:]):
        assert_held(other)
    # A ready composer one row lower with a valid two-row status still has the wrong geometry.
    ready = lines[:43] + ['', RULE, lines[44], RULE, *TWO_ROWS, lines[49]]
    assert len(ready) == 50 and idle.at_rest(Door(seat_with(ready)).screen())
    assert_held(ready)
    lines[39] = lines[41] = ONE
    assert_held(lines)
    lines = framed_rows()
    lines[43] = lines[45] = RULE[:-1]
    assert_held(lines, 79)
    assert_held(lines)


@pytest.mark.parametrize('status', [UNWRAPPED, TWO_ROWS, THREE_ROWS])
@pytest.mark.parametrize('index,value', [
    (39, '  2 background terminals running'), (1, '• Working (3s • esc to interrupt)'),
    (40, '  text'), (45, '  extra'), (49, '  ? for shortcuts'),
])
def test_each_height_preserves_all_other_holds(status, index, value):
    lines = rows(status)
    lines[index] = value
    assert_held(lines)


@pytest.mark.parametrize('status', [TWO_ROWS, THREE_ROWS])
@pytest.mark.parametrize('replacement', ['  x', '   descriptions', ' descriptions', '', '  • Working (5s)'])
def test_continuations_must_be_the_status_wrap(status, replacement):
    lines = rows(status)
    start = 49 - len(status)
    lines[start + 1] = replacement
    assert_held(lines)


@pytest.mark.parametrize('status', [
    (), ('  GPT-6.2-Sol high · nowhere',), ('  GPT-6.2-Sol high fast · ~/workspace',),
    ('  unrelated', *TWO_ROWS), (*TWO_ROWS, ''), (THREE_ROWS[0], '', THREE_ROWS[2]),
    (*THREE_ROWS, '  fourth row'),
])
def test_only_one_complete_standard_status_against_the_footer(status):
    assert_held(rows(status))


@pytest.mark.parametrize('status', [UNWRAPPED, TWO_ROWS, THREE_ROWS])
@pytest.mark.parametrize('width', [None, 79, 81])
def test_door_requires_actual_pane_width(status, width):
    seat = seat_with(rows(status), width)
    (state, hold, _), events = second(seat)
    assert state.pending_tools is None and hold.dimension == 'tools-unknown'
    assert events['skip']['reason'] == 'unmeasured-form'
    assert seat.harness.background_failure(events['screen']['screen'], VERSION) == 'width'


def test_unmeasured_launch_never_reads_the_frame():
    (_, hold, _), events = second(seat_with(rows(), version='0.178.1'))
    assert hold.dimension == 'tools-unknown' and events['skip']['reason'] == 'version'
    assert 'screen' not in events


@pytest.mark.parametrize('index,value', [
    (40, 'text'), (41, '  2 background terminals running'), (42, ONE), (43, ONE), (45, '─' * 80),
    (44, '› draft'), (44, '› '), (46, LONG[0].replace('high', 'high fast')),
    (47, '  short'), (48, '   other'), (49, '  ? for shortcuts'), (39, '  1 background'),
    (1, '• Working (3s • esc to interrupt)'), (48, '  running (5s)'), (39, '  background terminal running'),
])
def test_nearby_unframed_forms_hold(index, value):
    lines = rows()
    lines[index] = value
    (state, hold, _), _ = second(seat_with(lines))
    assert hold.dimension == 'tools-unknown' and state.pending_tools is None


@pytest.mark.parametrize('status', [UNWRAPPED, TWO_ROWS, THREE_ROWS])
def test_exact_row_count_and_last_footer(status):
    lines = rows(status)
    for other in (lines[1:], [''] + lines, lines + ['']):
        seat = seat_with(other)
        assert second(seat)[0][1].dimension == 'tools-unknown'
        assert seat.harness.background_failure(Door(seat).screen(), VERSION) == 'height'


@pytest.mark.parametrize('change', [dict(queued=1), dict(unknown='unknown'), dict(interruption='question'),
                                     dict(fresh='new'), dict(starting=True), dict(box='text'), dict(working=True)])
@pytest.mark.parametrize('layout', [rows, framed_rows])
def test_rest_cannot_override_other_screen_evidence(change, layout):
    seat = seat_with(layout())
    screen = replace(Door(seat).screen(), **change)
    assert seat.harness.background(screen, VERSION) is None
    assert second(seat, screen=screen)[0][1].dimension == 'tools-unknown'

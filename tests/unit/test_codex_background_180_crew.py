"""Codex 0.180.0's resting composer and its background row at the crew's own pane sizes, in generated frames.

Measured once each on the subscription, structure only, in a launch of exactly 318 by 71 and of exactly 319 by 77:
the fresh rest before the first input, two and then one live exec session after the turn ended, and after both
ended. Read relative to the composer: the placeholder four rows above the last; full-width rules directly above and
below it; the background row three rows above it (the 19-cell fresh row, the whole count rows, blank once ended),
blanks at -8 to -4 and -2; one unwrapped status at +2, the crew's high effort with no tier word (86 cells fresh, 108
and 109 after the turn, so its length is read by class and bound); the last row at +3, of the pane's width less one.
The parse read both rests not working and the counts unknown. Every text below is generated to that structure; the
paths are generic, of realistic lengths.
"""
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.door import Door
from quarterdeck.harness import codex, codex_screen_forms as forms
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import _cells
from quarterdeck.seat import LaunchUnreadable
from quarterdeck.tmux import TmuxError
from .test_codex_background_177 import ONE, TWO, unread
from .test_codex_background_180 import at, rows as rows_80, seat_with

NATIVE = CodexHarness()
VERSION = '0.180.0'
SIZES = [(318, 71), (319, 77)]
INITIAL = '  generated notices'  # 19 cells, no terminal named
THREE = '  3 background terminals running · /ps to view · /stop to close'
PATHS = ['~/dev/project', '~/dev/project/work/generated-worktree-name', '/srv/generated/' + 'nested/' * 12]
FORMS = [(INITIAL, (), 'initial'), (TWO, (('terminal', 2),), 'counted'), (ONE, (('terminal', 1),), 'counted'),
         ('', (), 'ended')]


def status(path=PATHS[0], *, effort='high', tier='', title=' · generated title text'):
    return f'  GPT-6.3 Astra {effort}{tier} · {path}{title}'


def last_row(width):
    return ('  generated footer hint ' + 'x' * width)[:width - 1]


def rows(width, height, background='', *, top='• Generated reply.', gap=None, state=None, below=None, last=None,
         rule=None, box='Ask Codex to do anything', wrapped=None):
    """A frame of exactly HEIGHT rows: the transcript, the blanks, the background row at -3, a blank at -2, the frame,
    the status at +2 and the last row at +3. WRAPPED inserts a continuation under the status, as a wrapped status
    would draw it (the prompt then stands five rows from the end)."""
    rule = rule if rule is not None else '─' * width
    tail = [state if state is not None else status(), *([wrapped] if wrapped is not None else []),
            last if last is not None else last_row(width)]
    frame = [background, gap if gap is not None else '', rule, '› ' + box, below if below is not None else rule, *tail]
    return [top, *([''] * (height - 1 - len(frame))), *frame]


def text(width, height, background='', **options):
    return '\n'.join(rows(width, height, background, **options)) + '\n'


def crew_seat(value, width, height, *, after=None, fresh=None, **options):
    """seat_with's stand-in, with the pane as the door reads it afresh after its capture: by default the very pane the
    capture was taken from; AFTER changes some of its facts, or is a callable answering (or raising) for the read;
    FRESH counts the reads."""
    seat = seat_with(value, width=width, height=height, **options)
    before = seat.read_pane()[0]

    def pane():
        if fresh is not None:
            fresh.append(1)
        if callable(after):
            return after()
        return before if after is None else SimpleNamespace(**{**vars(before), **after})
    seat.pane = pane
    return seat


def crew_door(width, height, background='', reads=None, pane=None, after=None, fresh=None, **options):
    pane = pane or {}
    seat = crew_seat(text(width, height, background, **options), pane.get('width', width), pane.get('height', height),
                     reads=reads, after=after, fresh=fresh,
                     **{k: v for k, v in pane.items() if k not in ('width', 'height')})
    return Door(seat).screen()


# -- the measured structure -------------------------------------------------------------------------------------------

@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_the_generated_frame_keeps_the_measured_geometry_and_widths(width, height):
    lines = rows(width, height)
    prompt = height - 4
    assert len(lines) == height and lines[prompt] == '› Ask Codex to do anything'
    assert lines[prompt - 1] == lines[prompt + 1] == '─' * width and _cells(lines[prompt + 3]) == width - 1
    assert _cells(INITIAL) == 19 and forms.observed_class(lines[prompt + 2]) == 'indented-2'
    for path in PATHS:  # realistic lengths, every one unwrapped within the pane less its indent
        assert 1 <= _cells(status(path)[2:]) <= width - 2


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize(('row', 'expected', 'form'), FORMS, ids=['fresh', 'two', 'one', 'ended'])
@pytest.mark.parametrize('path', PATHS, ids=['short', 'worktree', 'long'])
def test_every_measured_form_reads_through_the_door_at_both_sizes(width, height, row, expected, form, path):
    screen = crew_door(width, height, row, state=status(path))
    assert type(screen) is forms.BackgroundCapture and screen.working is False and screen.frame_width == width
    assert screen.version == VERSION and screen.launch_key[3] == VERSION
    assert idle.at_rest(screen)
    assert NATIVE.background(screen, VERSION) == expected
    assert forms.background_180_steps(screen) == (expected, 'passed', form)
    assert NATIVE.background_failure(screen, VERSION) == 'passed'


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_the_status_may_take_any_length_within_the_pane_less_its_indent(width, height):
    base = status('/', title='')
    fits = status('/' + 'p' * (width - 2 - _cells(base[2:])), title='')  # content exactly the pane less its indent
    assert _cells(fits[2:]) == width - 2
    assert forms.crew_180_form(rows(width, height, TWO, state=fits), width, height) == ('counted', 'passed')
    assert forms.crew_180_form(rows(width, height, TWO, state=fits + 'x'), width, height) == (None, 'status')
    second_status = (status('~/a second status ') + 'x' * width)[:width - 1]  # a status in the last row's place
    assert _cells(second_status) == width - 1
    assert forms.crew_180_form(rows(width, height, TWO, last=second_status), width, height) == (None, 'last-row')


# -- holds: never a measured form -------------------------------------------------------------------------------------

def crew_form(width, height, background=TWO, **options):
    return forms.crew_180_form(rows(width, height, background, **options), width, height)


ACCENT = 'é'  # a decomposed accent: its width is not established (types._cells reads None)


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize(('options', 'label'), [
    (dict(state=status(effort='max')), 'status'),
    (dict(state=status(effort='medium')), 'status'),
    (dict(state=status(effort='xhigh')), 'status'),
    (dict(state=status(tier=' fast')), 'status'),
    (dict(state=status(tier=' flex')), 'status'),
    (dict(state='  GPT-6.2-Sol high · ~/generated'), 'status'),  # the standard status form, another class
    (dict(state=status() + ACCENT), 'status'),
    (dict(state='   GPT-6.3 Astra high · ~/generated'), 'status'),
    (dict(wrapped='  generated wrapped tail'), 'placeholder'),
    (dict(last=status()), 'last-row'),
    (dict(last='  GPT-6.3 Astra high · ~/a second status, padded'), 'last-row'),
    (dict(last='x'), 'last-row'),
    (dict(rule='─' * 10), 'rules'),
    (dict(below='─' * 10), 'rules'),
    (dict(gap='  generated'), 'rest-gap'),
    (dict(top='• Working (5s • esc to interrupt)'), 'activity'),
    (dict(top='  generated (1m 05s)'), 'activity'),
    (dict(top='  1 background terminal running · /ps to view · /stop to close'), 'count-location'),
    (dict(background=THREE), 'count-form'),
    (dict(background=THREE.replace('3', '0')), 'count-form'),
    (dict(background=ONE.replace('terminal ', 'terminals ')), 'count-form'),
    (dict(background=TWO[:-3] + '…'), 'count-form'),
    (dict(background=INITIAL[:-1]), 'rest-row'),
    (dict(background=INITIAL + 's'), 'rest-row'),
    (dict(background=INITIAL.lstrip()), 'rest-row'),
    (dict(box='a draft'), 'placeholder'),
], ids=['max', 'medium', 'xhigh', 'fast', 'other tier', 'standard form', 'accent', 'three spaces', 'wrapped',
        'status last', 'second status', 'short last', 'short upper rule', 'short lower rule', 'gap row', 'activity',
        'elapsed', 'count elsewhere', 'three', 'zero', 'plural mismatch', 'cut count', 'initial 18', 'initial 20',
        'initial unindented', 'draft'])
def test_every_other_row_or_status_holds(width, height, options, label):
    assert crew_form(width, height, **options) == (None, label)


# -- widths: only established ones count; a sequence of uncertain width holds -----------------------------------------

UNCERTAIN = {  # each one's drawn width is not established on its own, whatever the general cell count reads
    'variation selector': '\u2764\ufe0f',
    'keycap': '1\ufe0f\u20e3',
    'skin tone': '\U0001F44D\U0001F3FD',
    'flag': '\U0001F1E8\U0001F1E6',
    'hangul jamo': '\u1100\u1161',
}


def test_only_established_widths_count_in_the_crew_reading():
    assert forms._crew_cells('  ~/dev/日本語') == _cells('  ~/dev/日本語') == 14  # single wide characters keep two cells
    assert forms._crew_cells('\U0001F600') == 2 and forms._crew_cells(ACCENT) is None
    for sequence in UNCERTAIN.values():
        assert forms._crew_cells(sequence) is None and _cells(sequence) is not None  # the general count reads one


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('sequence', [*UNCERTAIN.values(), ACCENT], ids=[*UNCERTAIN, 'accent'])
def test_an_uncertain_width_in_the_status_holds(width, height, sequence):
    assert crew_form(width, height, state=status('~/dev/' + sequence)) == (None, 'status')


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('sequence', UNCERTAIN.values(), ids=UNCERTAIN)
def test_a_fresh_or_last_row_padded_to_the_measured_apparent_width_holds(width, height, sequence):
    fresh = '  ' + 'g' * (19 - 2 - _cells(sequence)) + sequence
    assert _cells(fresh) == 19 and crew_form(width, height, fresh) == (None, 'rest-row')
    last = last_row(width)[:width - 1 - _cells(sequence)] + sequence
    assert _cells(last) == width - 1 and crew_form(width, height, last=last) == (None, 'last-row')


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_wide_path_reads_within_its_bound_and_holds_past_it(width, height):
    base = status('~/', title='')
    fits = status('~/' + '日' * ((width - 2 - _cells(base[2:])) // 2), title='')
    if _cells(fits[2:]) < width - 2:
        fits += 'p'
    assert _cells(fits[2:]) == width - 2
    assert crew_form(width, height, state=fits) == ('counted', 'passed')
    assert crew_form(width, height, state=fits + '日') == (None, 'status')
    screen = crew_door(width, height, TWO, state=status('~/dev/日本語のプロジェクト'))
    assert type(screen) is forms.BackgroundCapture and NATIVE.background(screen, VERSION) == (('terminal', 2),)

@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('queued', [
    '  Queued follow-up inputs', '  Messages to be submitted at end of turn', '  ↳ generated follow-up',
    codex.QUEUE_HINT.strip()])
def test_a_queue_preview_item_or_hint_below_the_prompt_holds(width, height, queued):
    row = ('  ' + queued.lstrip() + ' ' + 'x' * width)[:width - 1]
    assert crew_form(width, height, last=row) == (None, 'queue')


@pytest.mark.parametrize(('width', 'height'), [(318, 72), (320, 71), (319, 61), (319, 78), (80, 71)])
def test_an_unmeasured_size_holds_and_gains_no_launch_read(width, height):
    reads = []
    screen = crew_door(width, height, TWO, reads=reads)
    assert type(screen) is not forms.BackgroundCapture and reads == []
    assert NATIVE.background(screen, VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('pane', [dict(height=61), dict(width=320), dict(dead=True), dict(in_mode=True)],
                         ids=['resized rows', 'resized columns', 'dead pane', 'pane in a mode'])
def test_a_pane_that_is_not_the_measured_size_or_live_holds(width, height, pane):
    for row, _, _ in FORMS:
        screen = crew_door(width, height, row, pane=pane)
        assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('launch', [dict(version='0.177.1'), dict(version='0.180.1'), dict(no_launch=True),
                                    dict(launch_pane='%8'), dict(launch_pid=4243)],
                         ids=['0.177.1', '0.180.1', 'no launch', 'another pane', 'another process'])
def test_every_form_rests_only_on_its_own_live_launch(width, height, launch):
    for row, _, _ in FORMS:
        screen = crew_door(width, height, row, pane=launch)
        assert type(screen) is not forms.BackgroundCapture
        assert NATIVE.background(screen, launch.get('version', VERSION)) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_an_unbound_screen_holds_even_in_the_measured_form(width, height):
    for row, _, _ in FORMS:
        plain = NATIVE.screen_at_width(text(width, height, row), width)
        assert type(plain) is codex.FramedScreen and NATIVE.background(plain, VERSION) is None
        assert forms.background_180_steps(plain)[1] == 'launch'
        assert NATIVE.background(NATIVE.screen(text(width, height, row)), VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_the_capture_pairs_each_form_with_the_parse_it_was_measured_with(width, height):
    from dataclasses import replace
    pane = SimpleNamespace(id='%7', pid=4242, width=width, height=height, dead=False, in_mode=False)

    def launch():
        return SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())
    for row, _, form in FORMS:
        plain = NATIVE.screen_at_width(text(width, height, row), width)
        assert type(forms.background_capture(plain, pane, launch, fresh_pane=lambda: pane)) is forms.BackgroundCapture
        assert forms.background_capture(plain, pane, launch) is None  # no fresh pane evidence: never a crew witness
        flipped = replace(plain, working=False if form == 'counted' else None)
        for changed in (flipped, replace(plain, working=True), replace(plain, box='x'), replace(plain, unknown='x'),
                        replace(plain, queued=1), replace(plain, frame_width=width - 1)):
            assert forms.background_capture(changed, pane, launch, fresh_pane=lambda: pane) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_wrong_form_at_a_crew_size_gains_no_launch_read(width, height):
    for options in (dict(state=status(effort='max')), dict(wrapped='  tail'), dict(background=THREE),
                    dict(last='x')):
        reads = []
        crew_door(width, height, options.pop('background', TWO), reads=reads, **options)
        assert reads == []
    reads = []
    assert type(crew_door(width, height, TWO, reads=reads)) is forms.BackgroundCapture
    assert reads == [1, 1]  # the launch once at the match and once more beside the fresh pane


# -- the production verdict, and 80 by 50 unchanged -------------------------------------------------------------------

def second(width, height, background, version=VERSION, **options):
    seat = crew_seat(text(width, height, background), width, height, version=version, **options)
    return idle.second(seat, unread(), idle.Hold('tools-unknown', 'tool state unknown'))


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize(('row', 'hold', 'saw'), [
    (INITIAL, None, 'nothing in the background'),
    (TWO, 'tools-pending', '2 terminals in the background'),
    (ONE, 'tools-pending', '1 terminal in the background'),
    ('', None, 'nothing in the background'),
    (THREE, 'tools-unknown', None),
], ids=['fresh', 'two', 'one', 'ended', 'unmeasured count'])
def test_the_production_verdict_through_the_door(width, height, row, hold, saw):
    """The record leaves the tools unknown (opaque exec, unchanged); the door's screen is read second."""
    state, found, words = second(width, height, row)
    assert (found.dimension if found else None) == hold
    if saw is not None:
        assert words == saw
    assert state.pending_tools == (() if hold is None else None)


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_real_count_is_never_lifted_on_another_launch_or_size(width, height):
    for options in (dict(version='0.180.1'), dict(launch_pid=4243)):
        state, found, _ = second(width, height, TWO, **options)
        assert found.dimension == 'tools-unknown' and state.pending_tools is None


def test_80_by_50_is_read_by_its_own_form_alone():
    assert forms.crew_180_form(rows_80(TWO), 80, 50) == (None, 'height')
    assert forms.background_180_form(rows_80(TWO)) == ('counted', 'passed')
    assert forms.BACKGROUND_180_GEOMETRY == (80, 50) and forms.CREW_180_GEOMETRIES == {(318, 71), (319, 77)}
    for width, height in SIZES:
        assert forms.background_180_form(rows(width, height, TWO))[0] is None


# -- the pane on both sides of the capture: a frame captured across a resize is no crew background ---------------------

CHANGES = {  # the pane as read afresh after the capture: each one differs from the pane the frame was captured from
    'now unmeasured': dict(width=320, height=71), 'now 61 rows': dict(height=61), 'another pane': dict(id='%8'),
    'another process': dict(pid=4243), 'dead': dict(dead=True), 'in a mode': dict(in_mode=True),
    'width unread': dict(width=None),
}
ACROSS = [  # the other measured size, for each size: a resize between the two measured sizes across the capture
    pytest.param(318, 71, dict(width=319, height=77), id='318x71-now-319x77'),
    pytest.param(319, 77, dict(width=318, height=71), id='319x77-now-318x71'),
    *(pytest.param(width, height, change, id=f'{width}x{height}-{name}')
      for width, height in SIZES for name, change in CHANGES.items()),
]


@pytest.mark.parametrize(('width', 'height', 'after'), ACROSS)
def test_a_capture_across_a_resize_or_change_holds_though_the_old_frame_matched_its_pane(width, height, after):
    for row, _, _ in FORMS:
        fresh = []
        holder = Door(crew_seat(text(width, height, row), width, height, after=after, fresh=fresh))
        screen = holder.screen()
        assert fresh == [1] and holder.capture_failed is False
        assert type(screen) is codex.FramedScreen and screen.frame_width == width  # the ordinary captured screen
        assert NATIVE.background(screen, VERSION) is None


def test_a_318x71_frame_with_the_pane_now_319x77_holds():
    for row, _, _ in FORMS:
        screen = crew_door(318, 71, row, after=dict(width=319, height=77))
        assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_whole_new_frame_after_a_resize_reads_at_its_new_measured_size(width, height):
    """The pane resized to a measured size and the program drew its frame there: pane, capture and fresh read agree."""
    for row, expected, form in FORMS:
        screen = crew_door(width, height, row, after=dict(width=width, height=height))
        assert type(screen) is forms.BackgroundCapture and NATIVE.background(screen, VERSION) == expected


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_frame_and_pane_of_different_sizes_hold_with_no_fresh_read(width, height):
    other = (319, 77) if (width, height) == (318, 71) else (318, 71)
    fresh = []
    screen = crew_door(width, height, TWO, pane=dict(width=other[0], height=other[1]), fresh=fresh)
    assert fresh == [] and type(screen) is not forms.BackgroundCapture


@pytest.mark.parametrize(('width', 'height'), SIZES)
@pytest.mark.parametrize('failure', ['absent', 'none', 'tmux', 'os', 'launch unreadable'])
def test_a_missing_or_failed_fresh_read_withholds_only_the_witness(width, height, failure):
    def raising(error):
        def read():
            raise error
        return read
    for row, _, _ in FORMS:
        seat = crew_seat(text(width, height, row), width, height,
                         after={'none': lambda: None, 'tmux': raising(TmuxError('generated')),
                                'os': raising(OSError('generated')),
                                'launch unreadable': raising(LaunchUnreadable('generated'))}.get(failure))
        if failure == 'absent':
            del seat.pane
        holder = Door(seat)
        screen = holder.screen()
        assert holder.capture_failed is False and holder.captured_pane is not None  # never the capture's failure
        assert type(screen) is codex.FramedScreen and screen.box == ''
        assert NATIVE.background(screen, VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_a_launch_that_changed_beside_the_fresh_read_holds(width, height):
    seat = crew_seat(text(width, height, TWO), width, height)
    first = seat.launched()
    later = SimpleNamespace(**{**vars(first), 'pid': first.pid + 1})
    state = {'launch': first}
    seat.launched = lambda: state['launch']
    pane = seat.pane

    def resized_launch():
        state['launch'] = later
        return pane()
    seat.pane = resized_launch
    screen = Door(seat).screen()
    assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


@pytest.mark.parametrize(('width', 'height'), SIZES)
def test_no_fresh_read_for_unmatched_forms_other_versions_or_80_by_50(width, height):
    for options in (dict(state=status(effort='max')), dict(wrapped='  tail'), dict(background=THREE),
                    dict(last='x')):
        fresh = []
        crew_door(width, height, options.pop('background', TWO), fresh=fresh, **options)
        assert fresh == []
    for version in ('0.177.1', '0.180.1'):
        fresh = []
        crew_door(width, height, TWO, pane=dict(version=version), fresh=fresh)
        assert fresh == []
    fresh = []
    seat = seat_with('\n'.join(rows_80(TWO)) + '\n')
    seat.pane = lambda: fresh.append(1)
    assert type(Door(seat).screen()) is forms.BackgroundCapture and fresh == []  # 80 by 50 as before

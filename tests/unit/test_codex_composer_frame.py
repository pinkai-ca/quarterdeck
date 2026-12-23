"""Codex 0.177.1 frames its composer between two full-width rules; generated frames in the measured layout.

The layout was measured credential-free at 120 columns: a column-0 rule of ─ directly above the first `› ` row and
another directly above the status row, the status row naming the model by its display name. Every frame here is
generated; none is a capture.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import check, ship as shipmod
from quarterdeck.door import Door
from quarterdeck.harness import codex
from quarterdeck.harness.base import Join
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.seat import Launched, Seat
from tests.conftest import FIXTURES

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

NATIVE = CodexHarness()
WIDTH = 120
RULE = '─' * WIDTH
STATUS = ['  GPT-6.2-Sol high · /generated/workspace/with/a/long/path/that/wraps/onto/a/second/row/of/the/status/area/',
          '  generated/tail', '  ← for agents · ? for shortcuts']
HEADER = ['╭──────────────────────────────────────────────╮', '│ >_ OpenAI Codex (v0.177.1)                   │',
          '╰──────────────────────────────────────────────╯', '']


def framed(*rows, upper=RULE, lower=RULE, status=STATUS):
    """The measured 0.177.1 layout: header, blank rows, rule, composer rows, rule, status rows."""
    above = [upper] if upper is not None else ['']
    below = [lower] if lower is not None else ['']
    return '\n'.join(HEADER + [''] * 20 + above + list(rows) + below + status) + '\n'


EMPTY = framed('› Ask Codex to do anything')


def test_the_framed_empty_composer_reads_empty_and_idle():
    screen = NATIVE.screen(EMPTY)
    assert (screen.box, screen.working, screen.unknown, screen.interruption) == ('', False, None, None)
    assert screen.shows == {'model': 'gpt-6.2-sol', 'effort': 'high', 'service_tier': 'standard'}


@pytest.mark.parametrize(('rows', 'box'), [
    (['› synthetic draft'], 'synthetic draft'),
    (['› first line', '  second line'], 'first line\nsecond line'),
    (['› above', '  ' + '─' * 40, '  below'], 'above\n' + '─' * 40 + '\nbelow'),  # a rule typed into the draft
    (['› above', '  ' + '─' * 40], 'above\n' + '─' * 40),  # a typed rule as the draft's last row
    (['› ' + '─' * 30], '─' * 30),
])
def test_draft_rows_are_kept_whole_and_only_the_frame_s_lower_rule_is_dropped(rows, box):
    screen = NATIVE.screen(framed(*rows))
    assert screen.box == box and screen.working is False and screen.unknown is None


@pytest.mark.parametrize('frame', {
    'upper rule alone': framed('› Ask Codex to do anything', lower=None),
    'narrow upper rule alone': framed('› Ask Codex to do anything', upper='─' * 20, lower=None),
    'shorter upper rule': framed('› Ask Codex to do anything', upper='─' * (WIDTH - 1)),
    'shorter lower rule': framed('› Ask Codex to do anything', lower='─' * (WIDTH - 1)),
}.values(), ids=['upper rule alone', 'narrow upper rule alone', 'shorter upper rule', 'shorter lower rule'])
def test_a_partial_or_ambiguous_frame_holds(frame):
    screen = NATIVE.screen(frame)
    assert (screen.box, screen.unknown, screen.working) == (None, codex.FRAME_UNMATCHED, None)


@pytest.mark.parametrize('lower', [RULE, '─' * 20, '─' * 50 + ' x'])
def test_a_lone_lower_row_beside_the_placeholder_is_draft_content_and_never_empty(lower):
    screen = NATIVE.screen(framed('› Ask Codex to do anything', upper=None, lower=lower))
    assert screen.box == 'Ask Codex to do anything\n' + lower and screen.unknown is None
    assert screen.shows['model'] == 'GPT-6.2-Sol'  # no matched frame: the name it shows


def test_a_lone_rule_beside_a_draft_keeps_the_unframed_draft_whole():
    """The private box-wrap fixture's form: a short decorative rule above an unframed draft."""
    screen = NATIVE.screen(framed('› ' + 'x' * 30 + 'tail', upper='─' * 20, lower=None))
    assert screen.box == 'x' * 30 + 'tail' and screen.unknown is None


@pytest.mark.parametrize('rule', ['─' * 60, RULE, '─' * 300])
def test_an_identical_pair_is_the_frame_whatever_the_joined_rows_measure(rule):
    """The capture joins soft wraps, so a row may be longer than the pane: the rules' identity is the witness."""
    joined = ['  GPT-6.2-Sol high · /generated/' + 'w' * 250, '  ← for agents · ? for shortcuts']
    for status in (STATUS, joined):
        screen = NATIVE.screen(framed('› Ask Codex to do anything', upper=rule, lower=rule, status=status))
        assert (screen.box, screen.working, screen.unknown) == ('', False, None)
        assert screen.shows['model'] == 'gpt-6.2-sol'


def test_every_measured_0_166_0_frame_reads_as_before(monkeypatch):
    frames = sorted((FIXTURES / 'codex' / '0.166.0').glob('*.txt'))
    assert frames
    now = {path.name: NATIVE.screen(path.read_text()) for path in frames}
    monkeypatch.setattr(codex, '_framed_end', lambda lines, start, status: (status, False))  # the unframed reading alone
    assert now == {path.name: NATIVE.screen(path.read_text()) for path in frames}


def test_the_folder_trust_question_is_never_a_box():
    question = '\n'.join(['', '  Folder access', '  /generated/workspace', '',
                          '  Trust this folder? Codex can read, edit, and run files here,', '',
                          '› 1. Trust and continue', '  2. Quit', '',
                          '  enter continue · esc quit · ^c quit']) + '\n'
    screen = NATIVE.screen(question)
    assert screen.box is None and screen.working is None


# ---- the measured model display name -------------------------------------------------------------------------


def test_the_framed_empty_composer_reads_empty_and_idle_with_the_declared_model():
    assert NATIVE.screen(EMPTY).shows == {'model': 'gpt-6.2-sol', 'effort': 'high', 'service_tier': 'standard'}


@pytest.mark.parametrize(('shown', 'read'), [
    ('GPT-6.2-Sol', 'gpt-6.2-sol'),  # measured on 0.177.1
    ('gpt-6.2-sol', 'gpt-6.2-sol'),  # the slug, as 0.166.0 shows it
    ('GPT-6.2-Astra', 'GPT-6.2-Astra'),  # no inferred alias: read as it stands
    ('GPT-6.3-Astra', 'gpt-6.3-astra'),  # measured on 0.177.1 (11 December)
    ('gpt-6.2-Sol', 'gpt-6.2-Sol'),
    ('GPT-6.2-Sol-Mini', 'GPT-6.2-Sol-Mini'),
])
def test_only_the_measured_display_name_is_read_as_its_model(shown, read):
    frame = framed('› Ask Codex to do anything',
                   status=[STATUS[0].replace('GPT-6.2-Sol', shown), *STATUS[1:]])
    assert NATIVE.screen(frame).shows['model'] == read


UNFRAMED_SOL = ('• Synthetic reply.\n\n\n› Ask Codex to do anything\n\n'
                '  GPT-6.2-Sol high · /generated/workspace\n  ← for agents · ? for shortcuts\n')


@pytest.mark.parametrize(('frame', 'model'), [
    (EMPTY, 'gpt-6.2-sol'),  # the measured framed case
    (UNFRAMED_SOL, 'GPT-6.2-Sol'),  # the same name on an unframed composer keeps the name it shows
    (framed('› Ask Codex to do anything', lower=None), 'GPT-6.2-Sol'),  # a lone rule keeps it too
    (framed('› Ask Codex to do anything', upper='─' * (WIDTH - 1)), 'GPT-6.2-Sol'),  # and two that differ
])
def test_the_display_name_is_read_as_the_model_only_beside_a_matched_frame(frame, model):
    assert NATIVE.screen(frame).shows['model'] == model


def test_the_comparators_are_unchanged():
    assert NATIVE.model_matches('gpt-6.2-sol', 'GPT-6.2-Sol') is False
    assert NATIVE.screen_model_consistent('gpt-6.2-sol', 'GPT-6.2-Sol') is False
    assert NATIVE.model_matches('gpt-6.2-sol', 'gpt-6.2-sol') is True
    assert type(NATIVE).screen_model_consistent is codex.Harness.screen_model_consistent
    assert type(NATIVE).model_matches is codex.Harness.model_matches


# ---- the door and the probe's ready wait -----------------------------------------------------------------------


@pytest.fixture
def seat_on(drydock, monkeypatch):
    def make(text, model='gpt-6.2-sol', version='0.177.1'):
        ship = shipmod.load(drydock)
        spec = replace(ship.seat('worker-1'), harness='codex', model=model, effort='high')
        ship.seats[spec.name] = spec
        pane = SimpleNamespace(id='%1', pid=123, dead=False, width=WIDTH, height=40, in_mode=False)

        def forbidden(*args, **kwargs):
            pytest.fail('nothing is typed while the door is read')

        tmux = SimpleNamespace(capture=lambda *args, **kwargs: text, pane=lambda _: pane, keys=forbidden,
                               paste=forbidden)
        seat = Seat(ship, spec, tmux)
        monkeypatch.setattr(seat, 'pane', lambda: pane)
        monkeypatch.setattr(seat, 'join', lambda: Join(None, 'no record yet'))
        monkeypatch.setattr(seat, 'record', lambda: None)
        launched = Launched('%1', 123, datetime.now(timezone.utc).isoformat(), spec.pools[0], None, ['codex'],
                            version, 'codex')
        monkeypatch.setattr(seat, 'launched', lambda: launched)
        return seat
    return make


def test_the_framed_empty_composer_opens_the_door_and_the_probe_s_wait(seat_on):
    seat = seat_on(EMPTY)
    door = Door(seat)
    reading = door.reading()
    assert reading.open and reading.working is False
    assert check.ready_for_probe(seat, door) is True


def past_start(seat):
    """The unread rule applies only past the launch's start-up bound (law: one-door): startup screens come first."""
    launched = seat.launched()
    old = replace(launched, at=(datetime.now(timezone.utc) - timedelta(seconds=seat.harness.start_seconds + 1)).isoformat())
    seat.launched = lambda: old
    return seat


@pytest.mark.parametrize(('frame', 'reason'), [
    (framed('› Ask Codex to do anything', lower=None), None),
    (framed('› Ask Codex to do anything', upper='─' * (WIDTH - 1)), None),
    (framed('› Ask Codex to do anything', upper=None), 'text in the box'),
    (framed('› synthetic draft'), 'text in the box'),
])
def test_held_frames_keep_the_door_and_the_probe_s_wait_closed(seat_on, frame, reason):
    """A frame the door cannot read is typed into on a crew seat (law: one-door), while the check's probe still
    waits for a known composer; a box it can read with text in it holds as ever."""
    seat = past_start(seat_on(frame))
    door = Door(seat)
    reading = door.reading()
    if reason is None:
        assert reading.open and reading.unread and door._base_reading(door.screen()).reason == (
            f'unknown dialog: {codex.FRAME_UNMATCHED}')
    else:
        assert not reading.open and reading.reason == reason
    assert check.ready_for_probe(seat, door) is False


def test_the_unfixed_reading_is_the_held_wait_that_was_observed(seat_on, monkeypatch):
    """Without the frame, the lower rule is read as a draft: the door stays shut, as the 20:12 attempt waited."""
    monkeypatch.setattr(codex, '_framed_end', lambda lines, start, status: (status, False))
    seat = seat_on(EMPTY)
    door = Door(seat)
    assert door.reading().reason == 'text in the box' and check.ready_for_probe(seat, door) is False


@pytest.mark.parametrize('recorded', ['gpt-6.2-sol', None], ids=['exact record', 'screen before a record joins'])
def test_the_launch_model_check_passes_on_the_measured_sol_footer(seat_on, monkeypatch, recorded):
    seat = seat_on(EMPTY)
    if recorded is not None:
        monkeypatch.setattr(seat, 'record', lambda: Path('synthetic-record'))
        monkeypatch.setattr(seat.harness, 'state', lambda record: SimpleNamespace(model=recorded))
    assert check.model_confirmation(seat, 'gpt-6.2-sol').passed is True


@pytest.mark.parametrize(('shown', 'recorded'), [
    ('GPT-6.2-Astra', None), ('GPT-6.2-Astra', 'gpt-6.2-sol'), ('GPT-6.2-Sol', 'gpt-6.2-astra'),
])
def test_the_launch_model_check_refuses_any_other_name(seat_on, monkeypatch, shown, recorded):
    seat = seat_on(framed('› Ask Codex to do anything', status=[STATUS[0].replace('GPT-6.2-Sol', shown), *STATUS[1:]]))
    if recorded is not None:
        monkeypatch.setattr(seat, 'record', lambda: Path('synthetic-record'))
        monkeypatch.setattr(seat.harness, 'state', lambda record: SimpleNamespace(model=recorded))
    assert check.model_confirmation(seat, 'gpt-6.2-sol').passed is False


def test_every_measured_0_166_0_footer_keeps_the_name_it_shows():
    for path in sorted((FIXTURES / 'codex' / '0.166.0').glob('*.txt')):
        text = path.read_text()
        rows = [codex.STATUS_LINE.match(line) for line in text.split('\n')]
        shown = [row.group(1) for row in rows if row]
        if shown:
            assert NATIVE.screen(text).shows['model'] == shown[-1], path.name


def test_the_unframed_display_name_is_not_the_declared_model_before_a_record_joins(seat_on):
    assert check.model_confirmation(seat_on(UNFRAMED_SOL), 'gpt-6.2-sol').passed is False


def test_a_joined_row_wider_than_a_lone_upper_rule_never_authorizes_an_empty_reading():
    """40 columns: a 44-cell joined transcript row, a 40-cell upper rule, the placeholder, no lower rule."""
    frame = '\n'.join(['• ' + 'y' * 42, '', '─' * 40, '› Ask Codex to do anything', '',
                       '  GPT-6.2-Sol high · /work', '  ← for agents · ? for shortcuts']) + '\n'
    screen = NATIVE.screen(frame)
    assert (screen.box, screen.unknown, screen.working) == (None, codex.FRAME_UNMATCHED, None)


def test_an_ordinary_unframed_screen_measures_no_row(monkeypatch):
    monkeypatch.setattr(codex, '_cells', lambda text: pytest.fail('no row is measured'))
    assert NATIVE.screen(UNFRAMED_SOL).box == ''
    assert NATIVE.screen(EMPTY).box == ''


@pytest.mark.parametrize(('frame', 'width', 'read'), [
    (EMPTY, WIDTH, ''),
    (framed('› Ask Codex to do anything', upper='─' * 60, lower='─' * 60), WIDTH, None),  # short equal decoration
    (EMPTY, WIDTH + 1, None),
    (EMPTY, WIDTH - 1, None),
])
def test_at_the_pane_s_width_only_a_pair_that_spans_it_is_the_frame(frame, width, read):
    screen = NATIVE.screen_at_width(frame, width)
    assert screen.box == read
    if read is None:
        assert screen.unknown == codex.FRAME_UNMATCHED and screen.shows['model'] == 'GPT-6.2-Sol'


JOINED = framed('› Ask Codex to do anything', status=['  GPT-6.2-Sol high · /generated/' + 'w' * 250,
                                                       '  ← for agents · ? for shortcuts'])
JOINED = JOINED.replace('\n\n\n', '\n• ' + 'z' * 300 + '\n\n', 1)  # a transcript row longer than the pane


def test_the_door_opens_on_a_full_width_pair_beside_longer_joined_rows(seat_on):
    assert max(len(line) for line in JOINED.split('\n')) > WIDTH
    seat = seat_on(JOINED)
    door = Door(seat)
    assert door.reading().open and check.ready_for_probe(seat, door) is True


def test_the_door_holds_a_short_equal_pair_at_the_pane_s_larger_width(seat_on):
    """The pair is no frame the door can read: a crew seat is typed into unread, and the probe still waits."""
    seat = past_start(seat_on(framed('› Ask Codex to do anything', upper='─' * 60, lower='─' * 60)))
    door = Door(seat)
    reading = door.reading()
    assert reading.open and reading.unread
    assert door._base_reading(door.screen()).reason == f'unknown dialog: {codex.FRAME_UNMATCHED}'
    assert check.ready_for_probe(seat, door) is False


def test_the_direct_reading_without_a_width_is_unchanged():
    assert NATIVE.screen(EMPTY) == NATIVE.screen_at_width(EMPTY, WIDTH)
    pair = framed('› Ask Codex to do anything', upper='─' * 60, lower='─' * 60)
    assert NATIVE.screen(pair).box == ''  # no width witness: the rules' identity alone, as before


def test_the_width_check_reads_through_the_adapter_s_own_screen(monkeypatch):
    """screen_at_width only narrows what screen() read: a replaced screen() is what the door sees, at any width."""
    monkeypatch.setattr(CodexHarness, 'screen', lambda self, raw: codex.Screen(raw, 'replaced', working=False))
    assert NATIVE.screen_at_width(EMPTY, WIDTH).box == 'replaced'


def test_only_a_matched_frame_is_read_as_framed():
    assert isinstance(NATIVE.screen(EMPTY), codex.FramedScreen) and NATIVE.screen(EMPTY).frame_width == WIDTH
    assert type(NATIVE.screen(UNFRAMED_SOL)) is codex.Screen
    for path in sorted((FIXTURES / 'codex' / '0.166.0').glob('*.txt')):
        assert not isinstance(NATIVE.screen(path.read_text()), codex.FramedScreen), path.name


ASTRA = framed('› Ask Codex to do anything', status=[STATUS[0].replace('GPT-6.2-Sol', 'GPT-6.3-Astra'), *STATUS[1:]])


@pytest.mark.parametrize('recorded', ['gpt-6.3-astra', None], ids=['exact record', 'screen before a record joins'])
def test_the_launch_model_check_passes_on_the_measured_astra_footer(seat_on, monkeypatch, recorded):
    seat = seat_on(ASTRA, model='gpt-6.3-astra')
    if recorded is not None:
        monkeypatch.setattr(seat, 'record', lambda: Path('synthetic-record'))
        monkeypatch.setattr(seat.harness, 'state', lambda record: SimpleNamespace(model=recorded))
    assert NATIVE.screen(ASTRA).shows['model'] == 'gpt-6.3-astra'
    assert check.model_confirmation(seat, 'gpt-6.3-astra').passed is True


@pytest.mark.parametrize(('frame', 'requested'), [
    (ASTRA, 'gpt-6.2-sol'),  # the Astra footer never confirms Sol
    (EMPTY, 'gpt-6.3-astra'),  # nor the Sol footer Astra
    (UNFRAMED_SOL.replace('GPT-6.2-Sol', 'GPT-6.3-Astra'), 'gpt-6.3-astra'),  # unframed: the name as shown
    (framed('› Ask Codex to do anything', status=[STATUS[0].replace('GPT-6.2-Sol', 'GPT-6.3-Astra-Pro'), *STATUS[1:]]),
     'gpt-6.3-astra'),
])
def test_the_astra_alias_is_exact_and_framed(seat_on, frame, requested):
    assert check.model_confirmation(seat_on(frame, model=requested), requested).passed is False


# Generated from the 0.180.0 catalog formatter in the existing composer layout. No capture of that launch.
DISPLAY = [('GPT-6.3 Astra', 'gpt-6.3-astra'), ('GPT-6.2 Sol', 'gpt-6.2-sol')]
CONTROLS = {control.name: control for control in NATIVE.controls()}


def display_frame(label, *, fields='high', row='› Ask Codex to do anything', **rules):
    status = [f'  {label} {fields} · /generated/workspace', codex.UNFRAMED_FOOTER]
    return framed(row, status=status, **rules).replace('v0.177.1', 'v0.180.0')


@pytest.mark.parametrize(('label', 'model'), DISPLAY)
@pytest.mark.parametrize(('fields', 'tier'), [('high', 'standard'), ('high fast', 'fast')])
def test_display_names_confirm_the_declared_launch_and_controls(seat_on, monkeypatch, label, model, fields, tier):
    seat = seat_on(display_frame(label, fields=fields), model=model, version='0.180.0')
    door = Door(seat)
    screen = door.screen()
    assert isinstance(screen, codex.FramedScreen) and screen.shown_model == label
    assert (screen.box, screen.working, screen.unknown) == ('', False, None)
    assert screen.shows == {'model': model, 'effort': 'high', 'service_tier': tier}
    assert NATIVE.background(screen, '0.180.0') is None
    assert NATIVE.background_failure(screen, '0.177.1') == 'status'
    for key, value in screen.shows.items():
        assert NATIVE.confirms(CONTROLS[key], value, screen, None) is True
    other = next(slug for _, slug in DISPLAY if slug != model)
    assert NATIVE.confirms(CONTROLS['model'], other, screen, None) is False
    assert check.ready_for_probe(seat, door) is True
    assert check.model_confirmation(seat, model).passed is True
    assert check.model_confirmation(seat, model, require_record=True).passed is False
    monkeypatch.setattr(seat, 'record', lambda: Path('synthetic-record'))
    monkeypatch.setattr(seat.harness, 'state', lambda record: SimpleNamespace(model=model))
    assert check.model_confirmation(seat, model, require_record=True).passed is True
    monkeypatch.setattr(seat.harness, 'state', lambda record: SimpleNamespace(model=other))
    assert check.model_confirmation(seat, model).passed is False


@pytest.mark.parametrize(('label', 'model'), DISPLAY)
@pytest.mark.parametrize('fields', ['high', 'high fast'])
@pytest.mark.parametrize(('upper', 'lower'), [(None, None), (RULE, None), (None, RULE), (RULE[:-1], RULE)])
def test_display_names_without_a_matching_pair_stay_unread(label, model, fields, upper, lower):
    text = display_frame(label, fields=fields, upper=upper, lower=lower)
    screen = NATIVE.screen(text)
    assert screen.box is None and not screen.shows and not isinstance(screen, codex.FramedScreen)
    assert NATIVE.confirms(CONTROLS['model'], model, screen, None) is None
    assert not codex._unframed_fast(text)


@pytest.mark.parametrize(('label', 'model'), DISPLAY)
@pytest.mark.parametrize('fields', ['high', 'high fast'])
def test_display_names_need_the_pane_width_for_admission(seat_on, label, model, fields):
    text = display_frame(label, fields=fields, upper='─' * 80, lower='─' * 80)
    assert NATIVE.screen_at_width(text, 80).shows['model'] == model
    seat = seat_on(text, model=model, version='0.180.0')
    door = Door(seat)
    screen = door.screen()
    assert (screen.box, screen.unknown, screen.shows['model']) == (None, codex.FRAME_UNMATCHED, label)
    assert NATIVE.confirms(CONTROLS['model'], model, screen, None) is None
    assert check.ready_for_probe(seat, door) is False
    assert check.model_confirmation(seat, model).passed is False


@pytest.mark.parametrize('label', [
    'GPT-6.3 Sol', 'GPT-6.2 Astra', 'GPT-6 Astra', 'GPT-6x3 Astra', 'GPT-6.3 Astra Pro',
    'GPT-6.3 astra', 'GPT-6.3  Astra', 'GPT-6.2\tSol', 'GPT-6.2 Sol+', 'GPT-6.3 high', 'GPT-6.2 fast',
])
def test_only_exact_catalog_labels_can_span_words(label):
    screen = NATIVE.screen(display_frame(label))
    assert screen.box is None and not screen.shows


@pytest.mark.parametrize('fields', ['default', 'persistent', 'fast', 'fast max', 'high flex', 'max Fast', 'max fast fast'])
def test_display_names_do_not_extend_efforts_or_tiers(fields):
    screen = NATIVE.screen(display_frame('GPT-6.3 Astra', fields=fields))
    assert screen.box is None and not screen.shows


def test_display_names_keep_the_effort_glyph_draft_and_status_order():
    text = display_frame('GPT-6.2 Sol', fields='ultra fast', row='» first\n  second')
    screen = NATIVE.screen(EMPTY + text)
    assert screen.box == 'first\nsecond'
    assert screen.shows == {'model': 'gpt-6.2-sol', 'effort': 'ultra', 'service_tier': 'fast'}
    assert NATIVE.screen(text.replace('»', '›')).box is None
    assert NATIVE.screen(text + EMPTY).shows['effort'] == 'high'
    assert NATIVE.screen(EMPTY + '  GPT-6.3 Astra high · /generated\n').shows['model'] == 'gpt-6.2-sol'


def test_an_unframed_row_cannot_hide_a_framed_draft_or_its_activity():
    text = display_frame('GPT-6.3 Astra', fields='max', row='› generated draft')
    text = text.replace('\n' + RULE, '\n• Working (0s • esc to interrupt)\n\n' + RULE, 1)
    screen = NATIVE.screen(text + display_frame('GPT-6.2 Sol', upper=None, lower=None))
    assert screen.box == 'generated draft' and screen.working is True
    assert screen.shows['model'] == 'gpt-6.3-astra'

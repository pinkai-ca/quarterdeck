"""A saved readiness wait names the measured condition that declined the crew's plain Codex 0.180.0 composer.

Every screen is a generated 318 by 71 layout (tests/unit/test_codex_crew_composer.py) captured through the ordinary
Door and read by the real Codex reader and crew composer reader: the word is the reader's own failed step, kept by the
door for that one capture and that launch, and the wait line names it only for the very capture its decision read.
Nothing is named where the composer reads, where another hold declined the screen first, or for another program or
release; the reader's decisions are the same as before, and a word that cannot be made changes nothing.
"""

from dataclasses import replace
import json

import pytest

from quarterdeck import compaction, door as doormod, idle
from quarterdeck.door import Door
from quarterdeck.harness import codex_screen_forms as forms
from quarterdeck.harness.codex import PLACEHOLDER, UNFRAMED_FOOTER

from .test_codex_crew_composer import (INLINE, RIGHT, STATUS, WORKING, layout, plain,  # noqa: F401
                                       setup)
from .test_door_unseen_activity import open_turn

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

LABELS = [
    ('size', dict(pane=dict(width=319))),
    ('status-row', dict(changes={69: STATUS.replace('high', 'low').ljust(318)})),
    ('status-row', dict(changes={68: 'x'})),
    ('widths', dict(changes={70: UNFRAMED_FOOTER.ljust(294) + RIGHT})),
    ('right-field', dict(changes={70: UNFRAMED_FOOTER.ljust(317)})),
    ('placeholder', dict(changes={40: '› ' + PLACEHOLDER})),
    ('gap', dict(changes={65: 'x'})),
    ('activity', dict(changes={20: WORKING})),
    ('activity', dict(changes={64: '  1 background terminal running'})),
    ('clock', dict(changes={15: '', 32: ''})),  # the empty rest with no measured clock in its history
    ('clock', dict(reply=True, changes={60: ('g' * 30).ljust(318)})),  # the reply's clock row
    ('gap', dict(reply=True, changes={61: 'x'.ljust(318)})),  # the reply's spacing, its clock measured
    ('widths', dict(reply=True, changes={61: ''})),  # a reply row not painted the pane's width
]


def shown(seat, live, options):
    """The layout of OPTIONS captured once by a new door: (door, screen)."""
    options = dict(options)
    if pane := options.pop('pane', None):
        live['pane'] = replace(live['pane'], **pane)
    live.update(options)
    d = Door(seat)
    return d, d.screen()


def fields(seat, d, screen, **evidence):
    return compaction._wait_fields(seat, 'rearm', 'composer unreadable', launched=seat.launched(), door=d,
                                   screen=screen, **evidence)


@pytest.mark.parametrize('word, options', LABELS)
def test_each_failed_condition_is_the_reader_s_own_word_on_the_wait_line(plain, word, options):
    svc, seat, live, record = plain
    d, screen = shown(seat, live, options)
    assert screen.box is None and not idle.at_rest(screen)
    assert d.composer_check is not None and d.composer_check[0] == word
    line = fields(seat, d, screen)
    assert line['composer'] == word and line['composer'] in compaction.COMPOSER_CHECKS
    notes = []
    compaction._note_wait(seat, 'rearm', 'composer unreadable', notes, launched=seat.launched(), door=d, screen=screen)
    assert [note['composer'] for note in notes] == [word]


@pytest.mark.parametrize('state', [dict(turn_open=None), dict(queued=('generated',)), dict(completed_turns=())])
def test_a_matched_resting_layout_whose_record_does_not_prove_rest_is_record_rest(plain, monkeypatch, state):
    svc, seat, live, record = plain
    closed = seat.harness.state(record)
    monkeypatch.setattr(seat.harness, 'state', lambda record: replace(closed, **state))
    d, screen = shown(seat, live, {})
    assert screen.box is None and d.composer_check[0] == 'record-rest'
    assert fields(seat, d, screen)['composer'] == 'record-rest'


def test_an_open_turn_before_the_capture_is_record_rest(plain):
    svc, seat, live, record = plain
    open_turn(record)
    d, screen = shown(seat, live, {})
    assert d.composer_check[0] == 'record-rest'


def test_a_composer_that_reads_names_nothing(plain):
    svc, seat, live, record = plain
    d, screen = shown(seat, live, {})
    assert idle.at_rest(screen) and d.composer_check is None
    assert 'composer' not in fields(seat, d, screen)
    live.update(box=INLINE.rstrip('\n'))  # a draft read as occupied is a reading, not a declined form
    d, screen = shown(seat, live, {})
    assert screen.box and d.composer_check is None and 'composer' not in fields(seat, d, screen)


def test_another_hold_or_a_changed_capture_names_nothing(plain, monkeypatch):
    svc, seat, live, record = plain
    held = dict(on=True)
    obstruction = Door.pane_obstruction
    monkeypatch.setattr(Door, 'pane_obstruction', lambda self: 'generated hold' if held['on'] else obstruction(self))
    d, screen = shown(seat, live, {})
    assert screen.box is None and d.composer_check is None
    held['on'] = False
    live['during'] = lambda: open_turn(record)  # the record changed across the capture: no witness, no reader
    d, screen = shown(seat, live, {'changes': {15: '', 32: ''}})
    assert d.composer_check is None and 'composer' not in fields(seat, d, screen)


def test_the_word_is_bound_to_its_capture_and_launch_and_never_reused(plain):
    svc, seat, live, record = plain
    d, first = shown(seat, live, {'changes': {15: '', 32: ''}})
    assert d.composer_check[0] == 'clock'
    other = replace(seat.launched(), pid=seat.launched().pid + 1)
    assert 'composer' not in compaction._wait_fields(seat, 'rearm', 'composer unreadable', launched=other, door=d,
                                                     screen=first)
    live['changes'] = {}
    second = d.screen()  # the same door reads again, and the composer reads
    assert idle.at_rest(second) and d.composer_check is None
    assert 'composer' not in fields(seat, d, first), 'an earlier capture is not the door\'s last'
    live['changes'] = {65: 'x'}
    third = d.screen()
    assert d.composer_check[0] == 'gap' and 'composer' not in fields(seat, d, first)
    assert fields(seat, d, third)['composer'] == 'gap'


def test_another_program_or_release_names_nothing(plain):
    svc, seat, live, record = plain
    file = seat.trusted / 'launch.json'
    file.write_text(json.dumps(dict(json.loads(file.read_text()), version='0.177.1')))
    d, screen = shown(seat, live, {'changes': {15: '', 32: ''}})
    assert d.composer_check is None and 'composer' not in fields(seat, d, screen)
    bare = type('Door', (), {})()  # a door of a program with no crew composer reader keeps no such field
    assert compaction._composer_field(bare, screen, seat.launched()) == {}


def test_a_word_that_cannot_be_made_changes_nothing(plain):
    svc, seat, live, record = plain
    d, screen = shown(seat, live, {'changes': {15: '', 32: ''}})

    class Broken:
        last_frame = (True, screen)

        @property
        def composer_check(self):
            raise RuntimeError('generated')

    assert compaction._composer_field(Broken(), screen, seat.launched()) == {}
    for check in (('free text', d.composer_check[1]), ('clock',), 'clock', ('clock', None)):
        d.composer_check = check
        assert compaction._composer_field(d, screen, seat.launched()) == {}
    line = fields(seat, d, screen)
    assert 'composer' not in line and line['capture'] == 'read'


def test_the_words_are_the_reader_s_checks_and_record_rest():
    assert compaction.COMPOSER_CHECKS == (*forms.CREW_180_CHECKS, 'record-rest')


@pytest.mark.parametrize('word, options', [*LABELS, (None, {}), (None, dict(reply=True)), (None, dict(active=True))])
def test_the_reader_s_decisions_are_unchanged(plain, word, options):
    """The old entry points return exactly the step decisions' result, and the rest step's None is the old True."""
    svc, seat, live, record = plain
    options = dict(options)
    options.pop('pane', None)
    live.update(options)
    raw = layout(live).removesuffix('\n').split('\n')
    found, failed = forms._crew_plain_steps(raw)
    assert forms._crew_plain_rows(raw) == found and (found is None) == (failed is not None)
    rows = [line.rstrip(' ') for line in raw]
    if (box := forms._crew_box(rows, raw)) is not None:
        start, text, _ = box
        assert forms._crew_rest_gap(rows, raw, start, text) == (forms._crew_rest_steps(rows, raw, start, text) is None)


def test_the_door_reader_call_is_the_one_decision(plain, monkeypatch):
    svc, seat, live, record = plain
    calls = []
    steps = forms.crew_composer_steps

    def spy(*args):
        calls.append(args)
        return steps(*args)

    monkeypatch.setattr(forms, 'crew_composer_steps', spy)
    d, screen = shown(seat, live, {'changes': {15: '', 32: ''}})
    assert len(calls) == 1 and d.composer_check[0] == 'clock'
    assert doormod.crew_composer_reader('codex', '0.180.0') is forms.crew_composer

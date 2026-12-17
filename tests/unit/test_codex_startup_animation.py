"""A new Codex launch's start-up animation over its empty composer reads as starting, never as text in the box.

Synthetic frames only: the placeholder with scattered single-dot Braille cells on its row and the rows beside it.
Within the launch's start-up bound the door holds as starting and raises no alarm; past it, or with any other mark
in the box, the frame reads as before, so a person's or a foreign draft still raises 'text in the box'.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import door as doormod, ship as shipmod
from quarterdeck.door import Door
from quarterdeck.harness.codex_screen_forms import SPARKLE, startup_animation
from quarterdeck.seat import Launched, Seat
from quarterdeck.tmux import Pane


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
START = datetime(2032, 5, 1, tzinfo=timezone.utc)
STARTING = 'starting, waiting for the input box'
BOX = 'text in the box'
STATUS = '  gpt-synthetic max · ~/synthetic'
FOOTER = '  ← for agents · ? for shortcuts'
PLACEHOLDER = '› Ask Codex to do anything'


def frame(composer, above='   ⠁       ⠄          ⢀', below=('      ⠠        ⠂    ⡀',), status=STATUS):
    rows = ['  Synthetic earlier output', '', above, composer, *below, status, FOOTER]
    return '\n'.join(rows) + '\n'


ANIMATED = frame(PLACEHOLDER + '      ⠈   ⠁    ⠐')


@pytest.fixture
def observed(drydock, monkeypatch):
    ship = shipmod.load(drydock)
    spec = replace(ship.seat('worker-1'), harness='codex', session='crew')
    ship.seats[spec.name] = spec
    clock = SimpleNamespace(now=START + timedelta(seconds=12), text=ANIMATED)
    pane = Pane('%1', spec.session, 'worker', 123, 319, 78, False, False, None)

    def unexpected(*args, **kwargs):
        pytest.fail('a start-up frame must not be typed, pressed or clicked into')

    tmux = SimpleNamespace(read_pane=lambda *_: (pane, clock.text), pane=lambda _: pane,
                           keys=unexpected, paste=unexpected, click=unexpected)
    seat = Seat(ship, spec, tmux)
    seat.trusted.mkdir(parents=True)
    Launched(pane.id, pane.pid, START.isoformat(), spec.pools[0], None, ['codex'], '0.178.0',
             'codex').write(seat.trusted / 'launch.json')

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now if tz is None else clock.now.astimezone(tz)

    monkeypatch.setattr(doormod, 'datetime', Clock)  # the launch's start-up bound is read on this clock alone
    return SimpleNamespace(seat=seat, clock=clock)


def reading(observed, text):
    observed.clock.text = text
    door = Door(observed.seat)
    screen = door.screen()
    return screen, door.reading(screen)


def test_single_dot_cells_are_the_animation_mark():
    assert len(SPARKLE) == 8 and all(bin(ord(cell) - 0x2800).count('1') == 1 for cell in SPARKLE)
    assert '⣿' not in SPARKLE and '⠃' not in SPARKLE


def test_animation_within_the_start_up_bound_reads_starting_and_holds(observed):
    screen, read = reading(observed, ANIMATED)
    assert screen.box is None and screen.starting is True
    assert not read.open and str(read) == f'obstructed: {STARTING}, time'
    delivery = Door(observed.seat).deliver('Synthetic incoming message')
    assert delivery.result == 'withheld' and BOX not in delivery.detail
    assert Door(observed.seat).human_obstruction()[1] is None  # no alarm: the frame clears by time


def test_the_clean_frame_after_the_animation_is_the_ordinary_empty_composer(observed):
    screen, read = reading(observed, frame(PLACEHOLDER, above='', below=('',)))
    assert screen.box == '' and screen.starting is False
    assert not startup_animation(screen)


def test_past_the_start_up_bound_the_frame_raises_its_alarm_as_before(observed):
    observed.clock.now = START + timedelta(seconds=Door(observed.seat).harness.start_seconds + 1)
    screen, read = reading(observed, ANIMATED)
    assert screen.box and not screen.starting
    assert not read.open and read.reason == BOX and read.clears == 'needs a human'
    assert Door(observed.seat).human_obstruction()[1] == BOX


@pytest.mark.parametrize('text', [
    frame('› Synthetic draft words      ⠈   ⠁'),  # a typed draft: the placeholder is gone
    frame(PLACEHOLDER + ' words  ⠈'),  # a word after the placeholder
    frame(PLACEHOLDER + '      ⣿   ⠁'),  # a fuller Braille cell
    frame(PLACEHOLDER + '      ⠈', below=('  synthetic second line ⠂',)),  # text on the row below
    frame(PLACEHOLDER + '      ⠈', above='  synthetic row above ⠁'),  # text on the row above
    frame(PLACEHOLDER + '      ⠈', above='─' * 40, below=('─' * 40,)),  # a frame's rules
    frame(PLACEHOLDER + '      ⠈', above=''),  # no mark on the row above
    frame(PLACEHOLDER + '      ', below=('      ⠠        ⠂',)),  # no mark after the placeholder
    frame(PLACEHOLDER + '      ⠈', below=('',)),  # no mark on the row below
    frame(PLACEHOLDER + '      ⠈', below=('      ⠠', '   ⠂')),  # an extra row before the status line
    frame(PLACEHOLDER + '      ⠈', below=()),  # the status line right below the composer
    frame(PLACEHOLDER + '      ⠈', status='  gpt-synthetic max fast · ~/synthetic'),  # a fast status
    frame(PLACEHOLDER + '      ⠈', status='  gpt-synthetic ultra · ~/synthetic'),  # an ultra status
    ANIMATED + '  gpt-synthetic max fast · ~/synthetic\n',  # a fast status after the standard one
], ids=['draft', 'word', 'full-cell', 'below', 'above', 'rules', 'no-mark-above', 'no-mark-composer',
        'no-mark-below', 'extra-row', 'no-row-below', 'fast', 'ultra', 'fast-after'])
def test_any_other_mark_keeps_text_in_the_box(observed, text):
    screen, read = reading(observed, text)
    assert not screen.starting
    assert not startup_animation(screen)
    if screen.box is not None:
        assert read.reason == BOX and read.clears == 'needs a human'
        assert Door(observed.seat).human_obstruction()[1] == BOX


def test_only_the_box_the_reader_read_from_that_composer_matches():
    from quarterdeck.harness.codex import CodexHarness
    screen = CodexHarness().screen(ANIMATED)
    assert startup_animation(screen)
    assert not startup_animation(replace(screen, box=screen.box.split('\n')[0]))  # a box without the row below
    assert not startup_animation(replace(screen, box=screen.box + '\n   ⠁'))  # a box with another row
    assert not startup_animation(replace(screen, box='Synthetic other box'))


def test_other_programs_are_not_read_by_the_codex_shape():
    from quarterdeck.harness.capabilities import startup_animation_reader
    assert startup_animation_reader('codex') is startup_animation
    assert all(startup_animation_reader(name) is None for name in ('claude', 'grok', 'pi', 'opencode', 'muse'))

"""A launch's survival watch (Seat._survives): a real program, or a launch with no startup nonce, keeps its original
short watch exactly; a cooperating fake launch is watched until its own nonce and a whole first frame show.

Every case runs on an injected clock and a stand-in tmux: nothing here depends on how busy the machine is."""

from types import SimpleNamespace

import pytest

from quarterdeck import seat as seatmod
from quarterdeck.harness import synthetic_start
from quarterdeck.harness.base import Launch
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.ship import ShipError
from quarterdeck.tmux import TmuxError

RULE = '─' * 20
FRAME = f'{RULE}\n> \n{RULE}\nfake claude · model fake-1 · effort low · idle'
WORKING = f'{RULE}\n> \n{RULE}\nfake claude · model fake-1 · effort low · working'
DIALOG = f'┌ Daybreak ─────┐\n│ notice │\n└───────┘\n{FRAME}'
BRIEFED = 'briefed: 1200 bytes from /synthetic/brief.md'


class Clock:
    """Time in whole microseconds, so that ten sleeps of 0.05 s come to exactly 0.5 s with no float drift."""

    def __init__(self, trace):
        self.ticks, self.trace = 0, trace

    @property
    def now(self):
        return self.ticks / 1_000_000

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.trace.append(('sleep', seconds))
        self.ticks += round(seconds * 1_000_000)


class Panes:
    """The stand-in tmux: what the pane and its capture show, as functions of the injected time."""

    def __init__(self, clock, trace, *, dead_at=None, capture=lambda now: FRAME):
        self.clock, self.trace, self.dead_at, self.shown = clock, trace, dead_at, capture

    def pane(self, pane_id):
        self.trace.append(('pane', pane_id))
        dead = self.dead_at is not None and self.clock.now >= self.dead_at
        return SimpleNamespace(id=pane_id, dead=dead, exit_status=7 if dead else None)

    def capture(self, pane_id, history=None):
        self.trace.append(('capture', pane_id))
        return self.shown(self.clock.now)


class Probe:
    """Only the watch itself, with the attributes it reads from a seat."""

    _survives = seatmod.Seat._survives

    def __init__(self, harness, tmux, home, nonce=None):
        self.harness, self.tmux, self.home, self.name = harness, tmux, home, 'worker'
        self.pool = SimpleNamespace(paid_by_key=False)
        self._start_nonce = nonce


class RealProgram:
    synthetic = False
    start_seconds = 60.0

    def synthetic_ready(self, home):
        raise AssertionError('a real program is never asked for a synthetic acknowledgement')


@pytest.fixture
def watch(monkeypatch, tmp_path):
    def make(harness, nonce=None, **panes):
        trace = []
        clock = Clock(trace)
        monkeypatch.setattr(seatmod, 'time', clock)
        tmux = Panes(clock, trace, **panes)
        return Probe(harness, tmux, tmp_path, nonce), clock, trace
    return make


def acknowledge_at(monkeypatch, clock, home, nonce, at):
    """The fake writes back its nonce at the given instant; read through the module's own check."""
    real = synthetic_start.acknowledged
    written = []

    def acknowledged(folder, value):
        if clock.now >= at and not written:
            (home / synthetic_start.READY_FILE).write_text(nonce)  # once, as the fake writes it once
            written.append(clock.now)
        return real(folder, value)
    monkeypatch.setattr(synthetic_start, 'acknowledged', acknowledged)


def test_a_real_programs_watch_is_its_original_one_exactly(watch, monkeypatch):
    monkeypatch.setattr(synthetic_start, 'acknowledged', lambda *a: pytest.fail('a real program reads no nonce'))
    probe, clock, trace = watch(RealProgram())
    assert probe._survives('%1', 'claude') is None
    # The original watch: a 0.05 s sleep and one pane read, ten times, over 0.5 s; no capture and nothing else.
    assert trace == [('sleep', 0.05), ('pane', '%1')] * 10


def test_a_real_program_that_dies_is_refused_as_before(watch):
    probe, clock, trace = watch(RealProgram(), dead_at=0.2)
    with pytest.raises(ShipError, match='claude exited 7 at once; its pane stays for a look'):
        probe._survives('%1', 'claude')


def test_a_synthetic_launch_without_a_nonce_keeps_the_original_watch(watch, tmp_path):
    harness = FakeHarness()
    harness._startup_token = 'an earlier launch'
    (tmp_path / synthetic_start.READY_FILE).write_text('another value')
    probe, clock, trace = watch(harness)
    probe._survives('%1', 'fake')
    assert trace == [('sleep', 0.01), ('pane', '%1')] * 50  # 0.5 s, the adapter's own token never matched
    assert clock.now == pytest.approx(0.5)


def test_an_opted_in_launch_waits_past_the_short_watch_for_its_own_nonce_and_a_whole_frame(watch, monkeypatch):
    shown = lambda now: '' if now < 3 else BRIEFED if now < 4 else f'{BRIEFED}\n{FRAME}'
    probe, clock, trace = watch(FakeHarness(), nonce='this launch', capture=shown)
    acknowledge_at(monkeypatch, clock, probe.home, 'this launch', at=2.0)
    assert probe._survives('%1', 'fake') is None
    assert 4.0 <= clock.now < 4.05  # neither the blank pane nor the briefed line alone is a frame
    assert ('capture', '%1') in trace


def test_an_earlier_launchs_nonce_never_counts_and_the_bound_fails_in_words(watch, monkeypatch):
    probe, clock, trace = watch(FakeHarness(), nonce='this launch')
    acknowledge_at(monkeypatch, clock, probe.home, 'an earlier launch', at=0.0)
    with pytest.raises(ShipError, match=r'worker: fake did not show that it had started within 60 s'):
        probe._survives('%1', 'fake')
    assert clock.now >= FakeHarness.start_seconds
    assert ('capture', '%1') not in trace  # no acknowledgement, so no frame is taken as proof


def test_an_opted_in_launch_whose_frame_never_completes_fails_in_words(watch, monkeypatch):
    probe, clock, trace = watch(FakeHarness(), nonce='this launch', capture=lambda now: f'{RULE}\n> \n{RULE}\n')
    acknowledge_at(monkeypatch, clock, probe.home, 'this launch', at=0.0)
    with pytest.raises(ShipError, match='did not show that it had started'):
        probe._survives('%1', 'fake')


def test_an_opted_in_launch_that_dies_is_refused_as_before(watch, monkeypatch):
    probe, clock, trace = watch(FakeHarness(), nonce='this launch', dead_at=1.0, capture=lambda now: 'no such model')
    with pytest.raises(ShipError, match='fake exited 7 at once; its pane stays for a look.*It printed: no such model'):
        probe._survives('%1', 'fake')


def test_a_capture_that_fails_for_a_moment_is_read_again(watch, monkeypatch):
    def shown(now):
        if now < 1.0:
            raise TmuxError('the server is busy')
        return FRAME
    probe, clock, trace = watch(FakeHarness(), nonce='this launch', capture=shown)
    acknowledge_at(monkeypatch, clock, probe.home, 'this launch', at=0.0)
    probe._survives('%1', 'fake')
    assert 1.0 <= clock.now < 1.05


@pytest.mark.parametrize('frame', [FRAME, WORKING, DIALOG, f'{BRIEFED}\nresumed abc · 2 turns\n{FRAME}'])
def test_a_whole_frame_is_complete_whether_idle_working_or_under_a_dialog(frame):
    assert synthetic_start.frame_complete(FakeHarness(), frame)


@pytest.mark.parametrize('frame', [None, '', '\n' * 24, BRIEFED, f'{RULE}\n> \n{RULE}', f'{RULE}\n> partial'])
def test_no_frame_or_a_frame_still_being_drawn_is_not_complete(frame):
    assert not synthetic_start.frame_complete(FakeHarness(), frame)


UNKNOWN = ('┌ Something else ─────────────────┐\n│ A notice nobody has seen before │\n'
           '│ Press 1 to continue             │\n└─────────────────────────────────┘')


def test_a_whole_frame_under_an_unknown_dialog_is_complete_though_its_work_state_reads_unknown():
    """The frame the simulator draws under a dialog nobody has seen: whole, with an idle status line. Screen keeps its
    rule that an unknown layout is never read as idle, and the frame is still proof that the program has drawn."""
    screen = FakeHarness().screen(f'{UNKNOWN}\n{FRAME}')
    assert screen.unknown == 'Something else' and screen.working is None and screen.box == ''
    assert synthetic_start.frame_complete(FakeHarness(), f'{UNKNOWN}\n{FRAME}')


@pytest.mark.parametrize('tail', ['', f'{RULE}\n> \n{RULE}', f'{RULE}\n> \n{RULE}\nfake claude · model fake-1 · eff'])
def test_an_unknown_dialog_without_a_whole_status_line_is_not_a_frame(tail):
    assert not synthetic_start.frame_complete(FakeHarness(), f'{UNKNOWN}\n{tail}')


def test_only_a_synthetic_harness_gives_a_launch_nonce():
    launch = Launch(('fake',), {synthetic_start.NONCE_ENV: 'abc'})
    assert synthetic_start.nonce(FakeHarness(), launch) == 'abc'
    assert synthetic_start.nonce(RealProgram(), launch) is None
    assert synthetic_start.nonce(FakeHarness(), Launch(('fake',), {})) is None
    assert synthetic_start.nonce(FakeHarness(), Launch(('fake',), {synthetic_start.NONCE_ENV: ''})) is None
    assert synthetic_start.nonce(FakeHarness(), Launch(('fake',))) is None


def test_the_fake_harness_names_the_same_nonce_variable_it_sets(tmp_path):
    harness = FakeHarness()
    spec = SimpleNamespace(settings={}, model=None, effort=None)
    launch = harness.launch(spec, None, tmp_path, tmp_path / 'brief', None, None)
    assert synthetic_start.nonce(harness, launch) == harness._startup_token
    harness.launch(spec, None, tmp_path, tmp_path / 'brief', None, None)
    assert synthetic_start.nonce(harness, launch) != harness._startup_token  # each launch its own, never the adapter's

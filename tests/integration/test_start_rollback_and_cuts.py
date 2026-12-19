"""The gate against a rollback, a roll forward, a cut at every step of a start, and a window that closes before its
'go': real starts of the fake program on the drydock and the test's private tmux server. The code without the gate is
the parent of the commit that added start_gate.py, found in this repository's history whatever is checked out, taken by
git archive into the test's own folder and loaded beside the new code as ``quarterdeck_base``. A test ends or checks
only what it started itself."""
from __future__ import annotations

import importlib
import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from quarterdeck import seat as seatmod, ship as shipmod, start_attempt as sa
from quarterdeck.seat import LaunchUnreadable
from quarterdeck.ship import ShipError

from .waiting import wait_for

ROOT = Path(__file__).resolve().parents[2]
LOST_START_SECONDS = 1.0  # the synthetic start bound of a launch whose pane is closed before its 'go', alone


class Killed(BaseException):
    pass


@pytest.fixture
def seat(drydock, tmux):
    ship = shipmod.load(drydock)
    return seatmod.Seat(ship, ship.seat('worker-1'), tmux)


def fresh(seat):
    return seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), seat.tmux)


def live_panes(tmux):
    if not tmux.sessions():
        return set()
    rows = tmux.run('list-panes', '-a', '-F', '#{pane_id} #{pane_dead}').splitlines()
    return {row.split()[0] for row in rows if row.split()[1] == '0'}


@pytest.fixture
def base(tmp_path):
    """The code just before the gate, loaded as quarterdeck_base; removed from this process afterwards. Not the branch's
    merge base with main: once the gate is on main, that is gated code, and the rollback would compare the gate with
    itself."""
    added = subprocess.run(['git', '-C', str(ROOT), 'log', '--format=%H', '--diff-filter=A', '--',
                            'src/quarterdeck/start_gate.py'], capture_output=True, text=True,
                           check=True).stdout.split()[-1]
    commit = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', added + '^'], capture_output=True, text=True,
                            check=True).stdout.strip()
    archive = subprocess.run(['git', '-C', str(ROOT), 'archive', commit, 'src/quarterdeck', 'standing-orders'],
                             capture_output=True, check=True).stdout  # its resources, found as in a checkout
    folder = tmp_path / 'base'
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(folder, filter='data')
    (folder / 'src' / 'quarterdeck').rename(folder / 'src' / 'quarterdeck_base')
    folder = folder / 'src'
    sys.path.insert(0, str(folder))
    try:
        yield (importlib.import_module('quarterdeck_base.seat'), importlib.import_module('quarterdeck_base.ship'),
               commit)
    finally:
        sys.path.remove(str(folder))
        for name in [name for name in sys.modules if name == 'quarterdeck_base' or name.startswith('quarterdeck_base.')]:
            del sys.modules[name]


def old(base, drydock, tmux):
    seat_module, ship_module, _ = base
    ship = ship_module.load(drydock)
    return seat_module.Seat(ship, ship.seat('worker-1'), tmux)


def killed_start(seat, monkeypatch):
    real = sa.Attempt.decide

    def killed(self, word, facts=None):
        raise Killed('qd killed before its decision')
    monkeypatch.setattr(sa.Attempt, 'decide', killed)
    with pytest.raises(Killed):
        seat.up(resume=False)
    monkeypatch.setattr(sa.Attempt, 'decide', real)
    return sa.latest(seat.trusted)


# Rollback: main's code reads what the gate wrote.

def test_rollback_reads_a_gated_seat_that_is_up_as_up(seat, base, drydock, tmux):
    seat.up(resume=False)
    launched = seat.launched()
    reader = old(base, drydock, tmux)
    assert reader.launched().pid == launched.pid and reader.is_up, f'main at {base[2][:12]} reads it as up'


def test_rollback_reads_a_gated_seat_that_is_down_as_down(seat, base, drydock, tmux):
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    seat.down()
    reader = old(base, drydock, tmux)
    assert reader.launched() is None and not reader.is_up


def test_rollback_reads_an_undecided_start_as_its_gate_up_and_can_end_it(seat, base, drydock, tmux, monkeypatch):
    """Old code, before 'go', reads the gate's record as a live seat, as it reads any start today. The gate never
    starts the program without 'go', which old code never gives; old code's down ends the gate by its exact pid."""
    first = killed_start(seat, monkeypatch)
    reader = old(base, drydock, tmux)
    assert reader.is_up, 'the gate reads as up to old code'
    gate = live_panes(tmux)
    reader.down()
    wait_for(lambda: not (live_panes(tmux) & gate), 10)
    assert first.decision() is None, 'old code makes no decision'
    # Roll forward: the start is still undecided, so the seat is held until a start or a down settles it.
    with pytest.raises(LaunchUnreadable, match='worker-1: its start is recorded but not yet given its go; nothing is typed into it'):
        fresh(seat).launched()
    assert fresh(seat).down().startswith('worker-1: its undecided start was cancelled; it never started')
    assert fresh(seat).launched() is None


# Roll forward: the gate reads what main's code did meanwhile.

def test_roll_forward_after_old_code_took_a_gated_seat_down_reads_it_down(seat, base, drydock, tmux):
    """Fix 3: older code's retirement removes the record without the mark; the 'go' whose program has ended reads as
    retired, so after the roll forward the seat is down, with no hold, and starts again."""
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    old(base, drydock, tmux).down()
    assert fresh(seat).launched() is None and sa.settle(seat.trusted) == []
    fresh(seat).up(resume=False)
    wait_for(lambda: len(live_panes(tmux)) == 1, 10)
    assert fresh(seat).launched() is not None


def test_roll_forward_after_old_code_started_the_seat_again_reads_its_launch(seat, base, drydock, tmux):
    """Fix 3: the gated start's program has ended, so its 'go' reads as retired; the record older code wrote names no
    attempt, so it is an old one, read as today. Its program runs on, and a down after the roll forward ends it."""
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    reader = old(base, drydock, tmux)
    reader.down()
    reader.up(resume=False)
    running = reader.launched()
    assert fresh(seat).launched().pid == running.pid and sa.settle(seat.trusted) == []
    assert fresh(seat).down().startswith('worker-1 down')
    assert not live_panes(tmux)


def test_roll_forward_after_a_normal_down_and_an_old_start_reads_its_launch(seat, base, drydock, tmux):
    """The newest attempt retired by its mark, and a record on file that no attempt names: no gated start wrote it
    (each names a newer attempt first), so it is an old one, read as today, as settle() reads it."""
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    seat.down()
    assert sa.latest(seat.trusted).retired() is not None
    reader = old(base, drydock, tmux)
    reader.up(resume=False)
    assert fresh(seat).launched().pid == reader.launched().pid and sa.settle(seat.trusted) == []


def test_roll_forward_reads_a_seat_old_code_never_touched_as_ever(seat, base, drydock, tmux):
    seat.up(resume=False)
    old(base, drydock, tmux).launched()  # read only
    assert fresh(seat).launched() is not None and fresh(seat).is_up


# A cut at every step of a start: never two programs, and the next start gives exactly one.

STEPS = ['begin', 'open', 'opened', 'launch', 'go', 'prune']


@pytest.mark.parametrize('step', STEPS)
def test_a_cut_at_every_step_never_starts_two_programs(seat, tmux, monkeypatch, step):
    real_decide = sa.Attempt.decide
    cut = {}

    def after(real):
        def run(*args, **kwargs):
            result = real(*args, **kwargs)
            raise Killed(f'cut after {step}')
        return run

    def no_cancel(self, word, facts=None):
        if word == sa.CANCEL:
            raise Killed('a kill runs no cleanup')  # a real kill: the start's own cancel never runs
        return (after(real_decide) if step == 'go' else real_decide)(self, word, facts)
    with monkeypatch.context() as patch:
        patch.setattr(sa.Attempt, 'decide', no_cancel)
        if step == 'begin':
            patch.setattr(sa, 'begin', after(sa.begin))
        elif step == 'open':
            patch.setattr(seatmod.Seat, '_open_window', after(seatmod.Seat._open_window))
        elif step == 'opened':
            patch.setattr(sa.Attempt, 'mark_opened', after(sa.Attempt.mark_opened))
        elif step == 'launch':
            patch.setattr(seatmod.Seat, '_gated_launch', after(seatmod.Seat._gated_launch))
        elif step == 'prune':
            patch.setattr(sa, 'prune', after(sa.prune))
        with pytest.raises(Killed):
            seat.up(resume=False)
    gone_before = len(live_panes(tmux))
    assert gone_before <= 1, 'at most the one gate or program'
    again = fresh(seat)
    if step in ('go', 'prune'):
        wait_for(lambda: again.is_working() is False)
        assert again.launched() is not None, 'it went: the recorded launch, up'
        with pytest.raises(ShipError):
            again.up(resume=False)  # already up: no second program
    else:
        again.up(resume=False)
        wait_for(lambda: len(live_panes(tmux)) == 1, 10)
    assert len(live_panes(tmux)) == 1, 'exactly one program'
    assert fresh(seat).launched() is not None


def gate_folder(pid):
    """The attempt folder a pane's gate process runs, once its shell has exec'd the gate; None before or after."""
    try:
        words = [word.decode() for word in Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0') if word]
    except OSError:
        return None
    gates = [index for index, word in enumerate(words) if word.endswith('start_gate.py')]
    return words[gates[0] + 1] if gates and gates[0] + 1 < len(words) else None


def test_a_cut_start_whose_shell_reads_its_script_late_runs_its_own_gate_and_the_next_start_gives_one(
        seat, tmux, monkeypatch, tmp_path):
    """The cut at 'open' under load (whole run 20261207-004353-10c8): the cut start's window read its script only after
    the next start had written its own. Each attempt's window runs a script of its own attempt's folder, so the late
    shell runs the cut start's gate, which meets that start's 'cancel'; never the next start's gate, which would refuse
    the next start's 'go' and drop its command, so that its program exits at once. The late read is held by an event
    here (a file the test makes once the next start's window is open), not by machine speed."""
    release = tmp_path / 'release'
    real_open, real_new_window = seatmod.Seat._open_window, type(tmux).new_window
    cut_window = {}

    def late(self, session, name, cwd, command, env=None, **kwargs):
        held = ['sh', '-c', 'until [ -e "$1" ]; do sleep 0.01; done; shift; exec "$@"', 'late', str(release), *command]
        cut_window['pane'] = real_new_window(self, session, name, cwd, held, env, **kwargs)
        return cut_window['pane']

    def cut_after_open(self, *args, **kwargs):
        real_open(self, *args, **kwargs)
        raise Killed('cut after open')

    def no_cancel(self, word, facts=None):
        raise Killed('a kill runs no cleanup')
    with monkeypatch.context() as patch:
        patch.setattr(sa.Attempt, 'decide', no_cancel)
        patch.setattr(seatmod.Seat, '_open_window', cut_after_open)
        patch.setattr(type(tmux), 'new_window', late)
        with pytest.raises(Killed):
            seat.up(resume=False)
    cut = sa.latest(seat.trusted)
    pane = cut_window['pane']
    seen = {}

    def ran_or_ended():
        seen['folder'] = gate_folder(pane.pid) or seen.get('folder')
        now = tmux.pane(pane.id)
        return seen['folder'] is not None or now is None or now.dead

    def open_then_release(self, *args, **kwargs):
        opened = real_open(self, *args, **kwargs)
        release.touch()  # the next start's script is written and its window open: the cut start's shell reads now
        wait_for(ran_or_ended)
        return opened
    refused = None
    with monkeypatch.context() as patch:
        patch.setattr(seatmod.Seat, '_open_window', open_then_release)
        try:
            fresh(seat).up(resume=False)
        except ShipError as error:
            refused = error
    assert seen.get('folder') in (None, str(cut.path)), "the cut start's window ran another start's gate"
    assert refused is None, refused
    wait_for(lambda: tmux.pane(pane.id) is None or tmux.pane(pane.id).dead)  # its own gate met its own 'cancel'
    assert len(live_panes(tmux)) == 1, 'exactly one program'
    assert fresh(seat).launched() is not None


def test_a_window_closed_before_its_go_starts_nothing_and_the_next_start_gives_one(seat, tmux, monkeypatch):
    """The gate's window closes while qd, which opened it, lives on to its 'go': the 'go' finds no gate to read it,
    nothing starts, and the seat never reads as a running program."""
    real_go, real_pane = seatmod.Seat._go, tmux.pane
    ordinary = seat.harness.start_seconds
    lost = {}

    def reading(pane_id):
        found = real_pane(pane_id)
        if pane_id == lost.get('pane'):
            lost['readings'].append(found)
        return found

    with monkeypatch.context() as patch:
        def close_first(self, attempt, pane, launched):
            tmux.run('kill-pane', '-t', pane.id)
            wait_for(lambda: tmux.pane(pane.id) is None or tmux.pane(pane.id).dead, 10)
            made = real_go(self, attempt, pane, launched)
            # The start's own watch reads this pane from here on. For this lost launch alone, its synthetic start
            # bound is LOST_START_SECONDS; the block restores the ordinary bound before the next start.
            lost.update(pane=pane.id, readings=[])
            patch.setattr(self.harness, 'start_seconds', LOST_START_SECONDS)
            return made
        patch.setattr(seatmod.Seat, '_go', close_first)
        patch.setattr(tmux, 'pane', reading)
        with pytest.raises(ShipError, match=rf'did not show that it had started within {LOST_START_SECONDS:g} s'):
            seat.up(resume=False)  # its watch finds the pane gone and refuses: nothing reads as a running program
    assert seat.harness.start_seconds == ordinary, 'the ordinary bound is back before the next start'
    assert lost['readings'] and all(found is None for found in lost['readings']), 'its watch read the pane gone'
    assert not live_panes(tmux), 'no program'
    again = fresh(seat)
    assert not again.is_up
    again.up(resume=False)
    wait_for(lambda: len(live_panes(tmux)) == 1, 10)
    assert len(live_panes(tmux)) == 1

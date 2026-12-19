"""An unjailed seat's program gets its launcher's proxy settings, and a warm tmux server's stale ones never; a proxy
address that holds a user and password passes through the start gate's command file and the exec's environment alone.

Real starts of the fake program on the drydock, on the test's own private tmux server, which each test starts before
any proxy is set (a private server takes its starter's environment; the ship's own takes a declared list without the
proxies). Synthetic values only: no proxy, provider or credential is real, and nothing is sent anywhere."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path

import pytest

from quarterdeck import jail_environment, seat as seatmod, ship as shipmod, start_attempt as sa
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.ship import ShipError

from .waiting import wait_for

SECRET = 'synthetic-user:synthetic-pass-41c9'
ADDRESS = f'http://{SECRET}@127.0.0.1:9/'
STALE = 'http://stale.invalid:1/'
LOST_START_SECONDS = 1.0  # the synthetic start bound of a launch whose window is killed before its 'go', alone


def clear_proxies(monkeypatch):
    for name in jail_environment.PROXY:
        monkeypatch.setenv(name, 'x')  # recorded, so the test's own environment comes back whole
        monkeypatch.delenv(name)


@pytest.fixture
def seat(drydock, tmux, monkeypatch):
    clear_proxies(monkeypatch)
    calls = []
    runner = tmux._runner

    def recording(command, *args, **kwargs):
        calls.append(list(command))
        return runner(command, *args, **kwargs)
    tmux._runner = recording  # every tmux client command this test's qd runs, by its argv
    tmux.new_session('Synthetic bootstrap')  # the private server starts now, before any proxy is set
    ship = shipmod.load(drydock)
    one = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    one.tmux_calls = calls  # worker-1 is unjailed: test_the_command_is_written_whole... reads its environment form
    return one


def program_environment(seat) -> dict[str, str]:
    """The running program's own environment, once the gate has become it (the same pid)."""
    pid = seat.launched().pid

    def became():
        try:
            if b'fakeharness' in Path(f'/proc/{pid}/cmdline').read_bytes():
                return Path(f'/proc/{pid}/environ').read_bytes()
        except OSError:
            return None
    raw = wait_for(became)
    return dict(item.split('=', 1) for item in raw.decode().split('\0') if '=' in item)


def proxies(environment) -> dict[str, str]:
    return {name: environment[name] for name in jail_environment.PROXY if name in environment}


def files_holding_secret(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob('*')
                  if path.is_file() and not path.is_symlink() and SECRET.encode() in path.read_bytes())


def assert_tmux_never_saw_it(seat, tmux):
    assert not [call for call in seat.tmux_calls if any(SECRET in word for word in call)], 'no tmux argv holds it'
    assert SECRET not in tmux.run('show-environment', '-g'), "the server's global environment"
    for session in tmux.sessions():
        assert SECRET not in tmux.run('show-environment', '-t', session), f'session {session!r}'


def test_an_ordinary_launch_gets_its_launchers_proxies_and_a_warm_servers_stale_ones_go(seat, tmux, monkeypatch):
    tmux.run('set-environment', '-g', 'https_proxy', STALE)  # a warm server, started earlier with other settings
    tmux.run('set-environment', '-g', 'NO_PROXY', 'stale.invalid')
    monkeypatch.setenv('HTTP_PROXY', ADDRESS)
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    monkeypatch.setenv('no_proxy', 'localhost')
    seat.up(resume=False)
    environment = program_environment(seat)
    assert proxies(environment) == {'HTTP_PROXY': ADDRESS, 'HTTPS_PROXY': ADDRESS, 'no_proxy': 'localhost'}
    pid = seat.launched().pid
    assert SECRET not in Path(f'/proc/{pid}/cmdline').read_bytes().decode(errors='replace'), 'not on its command line'
    assert not (sa.latest(seat.trusted).path / sa.COMMAND).exists(), 'the gate took its command at go'
    assert_tmux_never_saw_it(seat, tmux)
    assert files_holding_secret(seat.ship.folder) == [], 'no launch record, script, log, status or other file'
    assert SECRET not in str(seat.launched())


def test_a_launcher_with_no_proxies_clears_what_a_warm_server_still_holds(seat, tmux):
    for name in ('HTTP_PROXY', 'https_proxy', 'ALL_PROXY'):
        tmux.run('set-environment', '-g', name, STALE)
    seat.up(resume=False)
    assert proxies(program_environment(seat)) == {}


def test_the_command_is_written_whole_with_exactly_the_eight_names(seat, monkeypatch):
    monkeypatch.setenv('ALL_PROXY', ADDRESS)
    written = []
    real = sa.Attempt.write_command
    monkeypatch.setattr(sa.Attempt, 'write_command', lambda self, command: (written.append(command), real(self, command))[1])
    seat.up(resume=False)
    import json
    (command,) = [json.loads(raw) for raw in written]
    assert set(command) == {'words', 'environment'} and set(command['environment']) == set(jail_environment.PROXY)
    assert command['environment']['ALL_PROXY'] == ADDRESS
    assert all(value is None for name, value in command['environment'].items() if name != 'ALL_PROXY')
    assert not any(SECRET in word for word in command['words'])


class Killed(BaseException):
    pass


def start_cut_short(seat, monkeypatch):
    """A start killed before its decision: its gate waits, and its command, address and all, is on file (0600)."""
    real = sa.Attempt.decide

    def killed(self, word, facts=None):
        raise Killed('qd killed before its decision')
    monkeypatch.setattr(sa.Attempt, 'decide', killed)
    with pytest.raises(Killed):
        seat.up(resume=False)
    monkeypatch.setattr(sa.Attempt, 'decide', real)
    first = sa.latest(seat.trusted)
    command = first.path / sa.COMMAND
    assert SECRET.encode() in command.read_bytes() and (command.stat().st_mode & 0o777) == 0o600
    return first


def test_a_start_cut_short_holds_the_address_only_until_the_next_start_settles_it(seat, tmux, monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    first = start_cut_short(seat, monkeypatch)
    again = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)
    again.up(resume=False)  # settles the first: 'cancel' wins and its command goes; its own command goes at 'go'
    assert not first.path.exists() or not (first.path / sa.COMMAND).exists()
    assert proxies(program_environment(again)) == {'HTTPS_PROXY': ADDRESS}
    assert files_holding_secret(seat.ship.folder) == []
    assert_tmux_never_saw_it(seat, tmux)


def test_a_start_cut_short_and_then_taken_down_leaves_no_address(seat, tmux, monkeypatch):
    monkeypatch.setenv('HTTP_PROXY', ADDRESS)
    first = start_cut_short(seat, monkeypatch)
    seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).down()  # its 'cancel'
    assert first.decision()['word'] == sa.CANCEL and not (first.path / sa.COMMAND).exists()
    assert files_holding_secret(seat.ship.folder) == []


def test_a_start_that_fails_after_its_window_opened_is_cancelled_and_its_command_goes(seat, tmux, monkeypatch):
    monkeypatch.setenv('HTTP_PROXY', ADDRESS)
    real = seatmod.Seat._open_window

    def opened_then_failed(self, *args, **kwargs):
        real(self, *args, **kwargs)
        raise ShipError('synthetic: the start failed after its window opened')
    monkeypatch.setattr(seatmod.Seat, '_open_window', opened_then_failed)
    with pytest.raises(ShipError) as failed:
        seat.up(resume=False)
    assert SECRET not in str(failed.value)
    newest = sa.latest(seat.trusted)
    assert newest.decision()['word'] == sa.CANCEL and not (newest.path / sa.COMMAND).exists()
    assert files_holding_secret(seat.ship.folder) == []
    assert_tmux_never_saw_it(seat, tmux)


@pytest.mark.parametrize('program', [
    '#!/bin/sh\necho "synthetic failure, args: $*"; exit 3\n',  # a program that prints its argv and fails at once
    '#!/nonexistent/synthetic-interpreter\n',  # an exec that fails: env reports it
])
def test_a_failing_launch_keeps_the_address_out_of_what_it_reports(seat, tmux, monkeypatch, tmp_path, program):
    script = tmp_path / 'synthetic-failing-program'
    script.write_text(program)
    script.chmod(0o700)
    real = FakeHarness.launch
    monkeypatch.setattr(FakeHarness, 'launch',
                        lambda self, *args, **kwargs: replace(real(self, *args, **kwargs), argv=(str(script), '--x')))
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    monkeypatch.setenv('ALL_PROXY', ADDRESS)
    with pytest.raises(ShipError) as failed:
        seat.up(resume=False)
    assert 'at once' in str(failed.value) and SECRET not in str(failed.value)
    for row in tmux.run('list-panes', '-a', '-F', '#{pane_id}').split():
        assert SECRET not in tmux.capture(row, history=50), 'nothing the failing program or exec printed'
    assert files_holding_secret(seat.ship.folder) == []
    assert_tmux_never_saw_it(seat, tmux)


def go_after_its_gate_ended(seat, tmux, monkeypatch):
    """A start whose 'go' is made after its gate has ended without taking its command: the window is killed first.
    The 'go' and the launch record stand, and the command, address and all, is left on file.

    The start's own watch then reads its pane gone and refuses at its synthetic start bound. For this one lost
    launch alone that bound is LOST_START_SECONDS, set after the real 'go' and restored as soon as the start ends,
    before anything else of the test starts or ends the seat."""
    real_go, real_pane = seatmod.Seat._go, tmux.pane
    ordinary = seat.harness.start_seconds
    lost = {}

    def reading(pane_id):
        found = real_pane(pane_id)
        if pane_id == lost.get('pane'):
            lost['readings'].append(found)
        return found

    with monkeypatch.context() as patch:
        def go(self, attempt, pane, launched):
            tmux.kill_window(pane.id, expected_pid=pane.pid)
            wait_for(lambda: not seatmod.process_alive(launched.pid, launched.start))
            real_go(self, attempt, pane, launched)
            lost.update(pane=pane.id, readings=[])  # every later reading of this pane is the lost launch's watch
            patch.setattr(self.harness, 'start_seconds', LOST_START_SECONDS)
        patch.setattr(seatmod.Seat, '_go', go)
        patch.setattr(tmux, 'pane', reading)
        with pytest.raises(ShipError, match=rf'did not show that it had started within {LOST_START_SECONDS:g} s'):
            seat.up(resume=False)  # the watch's own refusal, and no other failure, ends this start
    assert seat.harness.start_seconds == ordinary, 'the ordinary bound is back before anything else starts'
    assert lost['readings'] and all(found is None for found in lost['readings']), 'its watch read the pane gone'
    newest = sa.latest(seat.trusted)
    assert newest.decision()['word'] == sa.GO and sa.ended(newest.decision())
    assert SECRET.encode() in (newest.path / sa.COMMAND).read_bytes(), 'the residue this test is about'
    return newest


def test_a_retired_start_whose_gate_never_took_its_command_leaves_no_address(seat, tmux, monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    newest = go_after_its_gate_ended(seat, tmux, monkeypatch)
    seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).down()  # retired by proof, its record removed
    assert newest.retired() is not None and not (newest.path / sa.COMMAND).exists()
    assert files_holding_secret(seat.ship.folder) == []


def test_settling_an_ended_go_whose_record_is_gone_removes_its_command(seat, tmux, monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    newest = go_after_its_gate_ended(seat, tmux, monkeypatch)
    (seat.trusted / 'launch.json').unlink()  # removed without its mark, as older code retires
    assert sa.settle(seat.trusted) == []
    assert newest.retired() is not None and not (newest.path / sa.COMMAND).exists()
    assert files_holding_secret(seat.ship.folder) == []


@pytest.mark.parametrize('retry', ['settle', 'retirement'])
def test_a_retirement_already_recorded_removes_its_command_on_retry(seat, tmux, monkeypatch, retry):
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    newest = go_after_its_gate_ended(seat, tmux, monkeypatch)
    made = newest.decision()
    newest.mark_retired(made['launch'], sa.identity_of(made))  # marked, the command left: a cut, or older code
    if retry == 'settle':
        (seat.trusted / 'launch.json').unlink()
        assert sa.settle(seat.trusted) == []
    else:
        seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)._mark_launch_retired()
    assert not (newest.path / sa.COMMAND).exists()
    assert files_holding_secret(seat.ship.folder) == []


def test_a_live_gate_keeps_its_command(seat, tmux, monkeypatch):
    """Nothing here removes a command its gate can still take: an undecided start's gate is alive and waits."""
    monkeypatch.setenv('HTTPS_PROXY', ADDRESS)
    first = start_cut_short(seat, monkeypatch)
    seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)._mark_launch_retired()
    assert first.decision() is None and SECRET.encode() in (first.path / sa.COMMAND).read_bytes()

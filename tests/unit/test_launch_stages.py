"""A launch's route is recorded from the launch itself, never guessed by its reader: real processes, generated files.

The pane is a real process in the window before its gate: the shell, a copy of this machine's sh with its own inode,
found first on its own PATH, which is not this test process's. Its env is likewise a copy, and its gate is the exact
interpreter word the launch names. Nothing here is run as a seat."""

import json
import os
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from quarterdeck import key_launch, launch_stages


def identity(path):
    info = os.stat(path)
    return [info.st_dev, info.st_ino]


@pytest.fixture
def route(tmp_path):
    folder = tmp_path / 'bin'
    folder.mkdir()
    shell, env = folder / 'sh', folder / 'env'
    shutil.copy2(os.path.realpath(shutil.which('sh')), shell)  # a copy: its own inode, not the reader's sh
    shutil.copy2(os.path.realpath(shutil.which('env')), env)
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    processes = []

    def pane(*argv):
        process = subprocess.Popen(list(argv), cwd=tmp_path, env=dict(PATH=f'{folder}{os.pathsep}/usr/bin:/bin'))
        processes.append(process)
        return SimpleNamespace(pid=process.pid)

    def command(words, **fields):
        return json.dumps(dict(words=words, **fields)).encode()  # the gate command bytes, whole, as the launch wrote

    world = SimpleNamespace(folder=folder, shell=shell, env=env, seat=SimpleNamespace(trusted=trusted),
                            pane=pane, command=command,
                            interpreter=os.path.realpath(sys.executable))
    yield world
    for process in processes:
        process.kill()
        process.wait()


def launched(pane, argv=('/generated/program',)):
    from quarterdeck.seat import process_start
    return SimpleNamespace(pane='%1', pid=pane.pid, start=process_start(pane.pid), at='generated', argv=list(argv))


def wait_running(pane, path):
    deadline = time.monotonic() + 5.0  # a bound in time, not in passes of the scheduler
    while time.monotonic() < deadline:
        try:
            if os.path.samefile(f'/proc/{pane.pid}/exe', path):
                return
        except OSError:
            pass
        time.sleep(0.01)
    raise AssertionError('the generated pane did not start')


def test_the_pre_gate_shell_window_records_the_launchs_own_shell_gate_and_env(route):
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')  # still the shell: its gate is not exec'd yet
    wait_running(pane, route.shell)
    command = route.command(['env', '-u', 'SYNTHETIC', '/generated/program'])
    launch = launched(pane)
    data = launch_stages.record(route.seat, pane, launch, route.interpreter, command)
    roles = {stage['role']: stage['file'] for stage in data['stages']}
    assert roles == dict(shell=identity(route.shell), gate=identity(route.interpreter), env=identity(route.env))
    assert identity(route.shell) != identity(shutil.which('sh')), 'the pane resolved its own sh, not the reader'
    text = (route.seat.trusted / launch_stages.FILE).read_text()
    assert str(route.folder) not in text and 'PATH' not in text, 'identities only: no path or environment'
    assert set(json.loads(text)) == {'version', 'launch', 'stages'}
    found = launch_stages.load(route.seat, launch)
    assert found == {tuple(roles['shell']): 'shell', tuple(roles['gate']): 'gate', tuple(roles['env']): 'env'}
    assert launch_stages.load(route.seat, SimpleNamespace(**{**vars(launch), 'start': '2'})) is None


def test_a_key_launcher_is_recorded_from_the_launchs_own_words(route):
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    command = route.command(['env', route.interpreter])
    argv = [route.interpreter, '-I', '-m', key_launch.MODULE, '--', '/generated/program']
    data = launch_stages.record(route.seat, pane, launched(pane, argv), route.interpreter, command)
    assert {stage['role'] for stage in data['stages']} == {'shell', 'gate', 'env', 'key-launcher'}


def test_a_script_env_is_recorded_as_the_interpreter_the_kernel_runs(route):
    route.env.unlink()
    route.env.write_text(f'#!{route.shell}\nexec /usr/bin/env "$@"\n')
    route.env.chmod(0o700)
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    command = route.command(['env', '/generated/program'])
    data = launch_stages.record(route.seat, pane, launched(pane), route.interpreter, command)
    assert {stage['role']: stage['file'] for stage in data['stages']}['env'] == identity(route.shell)


@pytest.mark.parametrize('case', ['unresolved env', 'relative shebang', 'neither shell nor gate', 'relative gate'])
def test_an_unreadable_route_records_nothing_and_leaves_no_earlier_route(route, case, monkeypatch):
    stale = route.seat.trusted / launch_stages.FILE
    stale.write_text('{"version": 1, "launch": {}, "stages": []}\n')  # an earlier launch's: never inherited
    interpreter = route.interpreter
    monkeypatch.setattr(launch_stages, 'REACH_SECONDS', 0.3)  # a pane that never becomes its shell or gate
    if case == 'neither shell nor gate':
        pane = route.pane('/bin/sleep', '30')
        wait_running(pane, '/bin/sleep')
    else:
        pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
        wait_running(pane, route.shell)
    words = ['env', '/generated/program']
    if case == 'unresolved env':
        words = ['no-such-env', '/generated/program']
    elif case == 'relative shebang':
        route.env.unlink()
        route.env.write_text('#!sh\n')
        route.env.chmod(0o700)
    elif case == 'relative gate':
        interpreter = 'python3'
    assert launch_stages.record(route.seat, pane, launched(pane), interpreter, route.command(words)) is None
    assert not stale.exists()


def test_resolution_follows_execvp_on_the_panes_own_path(route, tmp_path):
    assert launch_stages.resolve('env', f'{tmp_path}/missing{os.pathsep}{route.folder}', '/') == str(route.env)
    # An empty entry is the working directory, searched in its place: here first, as <cwd>/./sh.
    assert launch_stages.resolve('sh', f'{os.pathsep}{route.folder}', str(route.folder)) == os.path.join(
        str(route.folder), '.', 'sh')
    assert launch_stages.resolve('sh', f'{route.folder}{os.pathsep}', '/') == str(route.shell)
    assert launch_stages.resolve('./bin/env', '', str(tmp_path)) == os.path.join(str(tmp_path), './bin/env')


def test_a_whole_gate_command_over_64_kib_is_read_whole(route):
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    opening = 'generated opening ' * 8000  # a large brief or opening, as a real launch can carry
    command = route.command(['env', '/generated/program', opening])
    assert len(command) > 64 * 1024
    data = launch_stages.record(route.seat, pane, launched(pane), route.interpreter, command)
    assert {stage['role'] for stage in data['stages']} == {'shell', 'gate', 'env'}


def test_a_path_the_gate_command_removes_is_searched_as_os_defpath(route, monkeypatch):
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    monkeypatch.setattr(launch_stages.os, 'defpath', str(route.folder))  # the pane's own PATH holds no env of its own
    command = route.command(['env', '/generated/program'], environment=dict(PATH=None))
    data = launch_stages.record(route.seat, pane, launched(pane), route.interpreter, command)
    assert {stage['role']: stage['file'] for stage in data['stages']}['env'] == identity(route.env)
    assert launch_stages._gate_path(dict(PATH=None), dict(PATH='/elsewhere')) == str(route.folder)
    assert launch_stages._gate_path({}, dict(PATH='/elsewhere')) == '/elsewhere'


GATE = r"""
#include <unistd.h>

int main(void) {  /* a stand-in gate under any name: it waits for one byte, or end of input, on its stdin */
    char byte;
    return read(0, &byte, 1) < 0;
}
"""


def test_a_pane_still_its_servers_fork_is_waited_for_until_its_gate_with_the_gates_own_path(route, tmp_path,
                                                                                          monkeypatch):
    """The pane first runs something the route does not know (here this test's own interpreter, standing in for the
    server's fork), with one PATH, then execs its gate with another. The route is taken from the gate once it is
    there, its environment read afresh: the earlier executable is never a stage, and the earlier PATH is never used.

    Every step is an event, never a time: the precursor execs the gate only once the record has read its early PATH
    (the first byte on its stdin), and the gate, a program of the test's own that runs under any name, ends only once
    the record has returned (the second byte, or end of input)."""
    early, late = tmp_path / 'early', tmp_path / 'late'
    for folder in (early, late):
        folder.mkdir()
        shutil.copy2(os.path.realpath(shutil.which('env')), folder / 'env')
        shutil.copy2(route.shell, folder / 'sh')
    gate = tmp_path / 'gate'
    subprocess.run(['cc', '-x', 'c', '-o', gate, '-'], input=GATE, text=True, check=True, capture_output=True)
    program = (f'import os\nos.read(0, 1)\n'
               f'os.execve({str(gate)!r}, [{str(gate)!r}], dict(PATH={str(late)!r}))')
    process = subprocess.Popen([sys.executable, '-I', '-c', program], cwd=tmp_path, env=dict(PATH=str(early)),
                               stdin=subprocess.PIPE)
    observed, real = [], launch_stages._environment

    def environment(pid):
        found = real(pid)
        if pid == process.pid and found.get('PATH') == str(early) and not observed:
            observed.append(found['PATH'])
            process.stdin.write(b'x')  # the record has read the early PATH: now the precursor execs its gate
            process.stdin.flush()
        return found

    monkeypatch.setattr(launch_stages, '_environment', environment)
    try:
        pane = SimpleNamespace(pid=process.pid)
        launch = launched(pane)
        data = launch_stages.record(route.seat, pane, launch, str(gate), route.command(['env', '/generated/program']))
        assert observed == [str(early)], 'the record read the precursor with its early PATH first'
        roles = {stage['role']: stage['file'] for stage in data['stages']}
        assert roles == dict(shell=identity(late / 'sh'), gate=identity(gate), env=identity(late / 'env'))
        assert identity(sys.executable) not in roles.values(), 'the earlier executable is never a stage'
        assert identity(early / 'env') not in roles.values(), 'nor its earlier PATH'
        assert process.poll() is None, 'the gate was still running when the record returned'
    finally:
        try:
            process.stdin.close()  # end of input: a gate still waiting ends now
        except OSError:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def test_another_process_under_the_pid_is_never_classified(route, monkeypatch):
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    launch = launched(pane)
    monkeypatch.setattr('quarterdeck.seat.process_start', lambda pid: 'another start')
    assert launch_stages._reached(pane.pid, launch.start, identity(route.interpreter)) is None


@pytest.fixture
def held_environment(route, monkeypatch):
    """A real pane process for its pid, start and cwd, its environment readings given in turn (the last repeats), and its
    executable read as the launch's gate: the readings an exec's first moments can give, deterministically."""
    pane = route.pane(str(route.shell), '-c', 'sleep 30; :')
    wait_running(pane, route.shell)
    gate = identity(route.interpreter)
    real = launch_stages._identity
    monkeypatch.setattr(launch_stages, '_identity', lambda path: gate if str(path) == f'/proc/{pane.pid}/exe'
                        else real(path))
    readings = []

    def readings_of(*sequence):
        given = list(sequence)
        monkeypatch.setattr(launch_stages, '_environment',
                            lambda pid: readings.append(pid) or dict(given.pop(0) if len(given) > 1 else given[0]))
        return launch_stages._reached(pane.pid, launched(pane).start, gate)

    return SimpleNamespace(read=readings_of, readings=readings)


def test_an_empty_environment_just_after_exec_is_read_again_never_taken_as_os_defpath(route, held_environment):
    found = held_environment.read({}, {}, dict(PATH=str(route.folder)))
    assert found is not None and found[1] == dict(PATH=str(route.folder)) and found[3] == str(route.shell)
    assert len(held_environment.readings) >= 4, 'the empty readings were not taken'


def test_an_environment_only_ever_empty_is_never_reached(route, held_environment, monkeypatch):
    monkeypatch.setattr(launch_stages, 'REACH_SECONDS', 0.2)
    assert held_environment.read({}) is None


def test_two_unequal_path_readings_are_read_again(route, held_environment, tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    shutil.copy2(route.shell, other / 'sh')
    found = held_environment.read(dict(PATH=str(other)), dict(PATH=str(route.folder)), dict(PATH=str(route.folder)))
    assert found is not None and found[1] == dict(PATH=str(route.folder)) and found[3] == str(route.shell)

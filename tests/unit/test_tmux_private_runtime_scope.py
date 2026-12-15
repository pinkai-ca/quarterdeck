"""Generated: a private server born with a runtime folder other than its caller's, as the release check's private home
declares, asks for its systemd scope with the caller's manager variables and is still born with exactly its declared
environment. No real scope, manager or server: the runner answers every command."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from quarterdeck import servicectl
from quarterdeck.tmux import MANAGER_VARIABLES, Tmux, TmuxError
from quarterdeck.tmux_socket import OWNER

from .test_tmux_server_scope import NEW, Runner, systemd_run  # noqa: F401  (systemd_run is a fixture)

OWN_RUNTIME = '/synthetic/run/user/1000'
OWN_BUS = 'unix:path=/synthetic/run/user/1000/bus'
PRIVATE_RUNTIME = '/synthetic/scratch/private-home/xdg_runtime_dir'


@pytest.fixture
def env_program(systemd_run):
    """env(1) found beside the stand-in systemd-run, never run."""
    program = systemd_run.with_name('env')
    program.write_text('#!/bin/sh\nexit 99\n')
    program.chmod(0o755)
    return program


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(servicectl, 'in_service_scope', lambda: True)
    monkeypatch.setenv('XDG_RUNTIME_DIR', OWN_RUNTIME)
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', OWN_BUS)


def private_tmux(tmp_path, runner, declared):
    tmux = Tmux(str(tmp_path / 'private' / 'server'), _owned=SimpleNamespace(nonce='generated'),
                _environment=declared)
    tmux._runner = runner
    return tmux


def exec_environment(words, env):
    """What env(1) gives the command after it: each -u NAME removed, each NAME=VALUE set, then the command."""
    env, words = dict(env), list(words)
    while words and words[0] == '-u':
        env.pop(words[1], None)
        words = words[2:]
    while words and '=' in words[0]:
        name, _, value = words.pop(0).partition('=')
        env[name] = value
    return env, words


def declared_environment(bus):
    declared = {'PATH': os.environ['PATH'], 'HOME': '/synthetic/scratch/private-home/home',
                'XDG_RUNTIME_DIR': PRIVATE_RUNTIME, 'QD_PRIVATE_ROOT': '/synthetic/scratch'}
    if bus is not None:
        declared['DBUS_SESSION_BUS_ADDRESS'] = bus
    return declared


@pytest.mark.parametrize('bus', [OWN_BUS, 'unix:path=/synthetic/other/bus', None],
                         ids=['same-bus', 'other-bus', 'no-bus'])
def test_the_scope_reaches_the_manager_by_the_callers_variables_and_the_server_is_born_private(
        tmp_path, systemd_run, env_program, service, bus):
    runner = Runner()
    declared = declared_environment(bus)
    tmux = private_tmux(tmp_path, runner, declared)
    tmux._run(*NEW, start=True)
    [(probe, probe_env)] = runner.commands('true')
    [(command, run_env)] = runner.commands('new-session')
    for env in (probe_env, run_env):  # systemd-run, probe and launcher alike, reaches the caller's own manager
        assert env['XDG_RUNTIME_DIR'] == OWN_RUNTIME and env['DBUS_SESSION_BUS_ADDRESS'] == OWN_BUS
    assert probe[0] == str(systemd_run) and command[0] == str(systemd_run)
    tail = ['tmux', '-u', '-S', tmux.socket, '-f', '/dev/null', *NEW]
    assert command[-len(tail):] == tail, 'the same tmux command, only wrapped'
    scope_end = command.index('--')
    assert servicectl.scope_unit(command[:scope_end + 1]).startswith('qd-tmux-server-')
    words = command[scope_end + 1:-len(tail)]
    assert words[0] == str(env_program)
    born, rest = exec_environment(words[1:], run_env)
    assert rest == [], 'env(1) words are only unsets and assignments'
    assert born == {**declared, OWNER: 'generated'}, "exactly the declared environment: none of the caller's leaks"
    assert born['XDG_RUNTIME_DIR'] == PRIVATE_RUNTIME
    if bus is None:
        assert 'DBUS_SESSION_BUS_ADDRESS' not in born and words[1:3] == ['-u', 'DBUS_SESSION_BUS_ADDRESS']
    assert not any('setenv' in word for word in command)
    assert tmux.started_server.startswith('tmux server started in its own scope')


def test_equal_runtime_folders_leave_the_argv_and_environment_unchanged(tmp_path, systemd_run, env_program,
                                                                       service):
    runner = Runner()
    declared = {**declared_environment(OWN_BUS), 'XDG_RUNTIME_DIR': OWN_RUNTIME}
    tmux = private_tmux(tmp_path, runner, declared)
    tmux._run(*NEW, start=True)
    [(probe, probe_env)] = runner.commands('true')
    [(command, run_env)] = runner.commands('new-session')
    assert probe_env == run_env == {**declared, OWNER: 'generated'}
    assert str(env_program) not in command
    assert command[command.index('--') + 1:] == ['tmux', '-u', '-S', tmux.socket, '-f', '/dev/null', *NEW]


@pytest.mark.parametrize('unset', ['caller', 'declared'])
def test_an_unset_runtime_folder_is_kept_unset_and_nothing_is_rewritten(tmp_path, systemd_run, env_program,
                                                                       service, monkeypatch, unset):
    runner = Runner()
    declared = declared_environment(OWN_BUS)
    if unset == 'caller':
        monkeypatch.delenv('XDG_RUNTIME_DIR')
    else:
        del declared['XDG_RUNTIME_DIR']
    tmux = private_tmux(tmp_path, runner, declared)
    tmux._run(*NEW, start=True)
    [(_, probe_env)] = runner.commands('true')
    [(command, run_env)] = runner.commands('new-session')
    assert probe_env == run_env == {**declared, OWNER: 'generated'}, 'no folder added, none taken'
    assert str(env_program) not in command
    assert set(MANAGER_VARIABLES) == {'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}


@pytest.mark.parametrize('cause', ['manager', 'env'])
def test_in_the_service_scope_a_server_without_its_own_scope_is_still_refused(tmp_path, systemd_run, service,
                                                                            monkeypatch, cause):
    runner = Runner(manager=1 if cause == 'manager' else 0)
    if cause == 'env':  # PATH holds only the stand-in systemd-run: env(1) cannot restore the server's own folder
        monkeypatch.setenv('PATH', str(systemd_run.parent))
    declared = {**declared_environment(OWN_BUS), 'PATH': os.environ['PATH']}
    tmux = private_tmux(tmp_path, runner, declared)
    with pytest.raises(TmuxError, match='needs a separate scope'):
        tmux._run(*NEW, start=True)
    assert not runner.commands('new-session'), 'nothing started'
    if cause == 'manager':
        [(_, probe_env)] = runner.commands('true')
        assert probe_env['XDG_RUNTIME_DIR'] == OWN_RUNTIME, 'it was asked by the reachable folder, and still refused'

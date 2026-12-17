"""Every daily live check and every daily_live.invoke throwaway runs its program in private roots of its own, judged
before anything runs, with Antigravity as the one named exception. Generated stand-ins only: no program, server,
network or credential."""

from __future__ import annotations

import os
import stat
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, start_gate, version_reading
from quarterdeck.daily_live import CheckRun, Choice


@pytest.fixture
def personal(tmp_path, monkeypatch):
    """A generated personal home, as this process's HOME: nothing of the change may write under it."""
    home = tmp_path / 'personal-home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    for name in daily_live.PRIVATE_XDG:
        monkeypatch.delenv(name, raising=False)
    for name in daily_live.home_names():
        if name not in ('HOME', *daily_live.PRIVATE_XDG):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(version_reading.PRIVATE_ROOT, raising=False)
    monkeypatch.delenv(version_reading.PRIVATE_NAMES, raising=False)
    return home


@pytest.fixture
def scratch(tmp_path):
    parent = tmp_path / 'qd-daily-live-generated'
    parent.mkdir(mode=0o700)
    return parent


def verdicts(parent, stage):
    folder = parent / version_reading.VERDICTS
    return sorted(name.rsplit('-', 2)[0] for name in os.listdir(folder) if name.startswith(stage)) if folder.exists() else []


# -- the roots and the environment -----------------------------------------------------------------------------------

def test_every_program_home_variable_and_xdg_root_has_a_private_folder(scratch):
    names = daily_live.home_names()
    assert {'HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR',
            'CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'PI_CODING_AGENT_DIR', 'GROK_HOME'} <= set(names)
    roots = daily_live.private_roots(scratch)
    assert set(roots) == set(names)
    for value in roots.values():
        info = os.lstat(value)
        assert stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
        assert Path(value).parent.parent == scratch
    with pytest.raises(FileExistsError):
        daily_live.private_roots(scratch)  # made exclusively, never over what is there


def test_the_private_environment_never_touches_this_process(personal, scratch, monkeypatch):
    monkeypatch.setenv('TMUX', '/generated/socket,1,0')
    before = dict(os.environ)
    roots = daily_live.private_roots(scratch)
    env = daily_live.private_environment(scratch, roots)
    assert dict(os.environ) == before, 'a service thread shares this environment with the crew'
    assert {name: env[name] for name in roots} == roots and 'TMUX' not in env
    assert env[version_reading.PRIVATE_ROOT] == str(scratch)
    assert env[version_reading.PRIVATE_NAMES].split(':') == list(roots)
    child = daily_live._child_env(scratch / 'ship', '/generated/socket', env)
    assert child['HOME'] == roots['HOME'] and child['QD_SHIP'] == str(scratch / 'ship')
    assert version_reading.private_verdict(child, roots, str(scratch)) == 'private'


# -- probes, in-process and in a child ------------------------------------------------------------------------------

@pytest.fixture
def probes(monkeypatch):
    ran = []
    monkeypatch.setattr(version_reading, '_read', lambda argv, **options: (ran.append((argv, options)), ('1.0.0', None))[1])
    return ran


def test_an_in_process_probe_gets_the_private_roots_first_and_an_adapter_s_own_win(personal, scratch, probes):
    roots = daily_live.private_roots(scratch)
    own = scratch / 'ship' / 'runtime' / 'versions' / 'grok'
    with version_reading.private_roots(roots, str(scratch)):
        assert version_reading.program_version(('env', '-i', 'PATH=/usr/bin', 'codex', '--version')) == '1.0.0'
        assert version_reading.program_version(('env', 'DISABLE_AUTOUPDATER=1', 'claude', '--version')) == '1.0.0'
        assert version_reading.program_version(('pi', '--version')) == '1.0.0'
        assert version_reading.program_version(('env', '-i', f'HOME={own}', 'grok', '--version')) == '1.0.0'
    first, second, third, fourth = (argv for argv, _ in probes)
    assigned = [f'{name}={value}' for name, value in roots.items()]
    assert first[:2 + len(assigned)] == ('env', '-i', *assigned) and first[-2:] == ('codex', '--version')
    assert second[:1 + len(assigned)] == ('env', *assigned) and 'DISABLE_AUTOUPDATER=1' in second
    assert third[:1 + len(assigned)] == ('env', *assigned) and third[-2:] == ('pi', '--version')
    assert fourth.index(f'HOME={own}') > fourth.index(f"HOME={roots['HOME']}"), "the adapter's own HOME wins"
    assert verdicts(scratch, 'probe') == ['probe-private'] * 4
    assert not any(personal.iterdir())


def test_a_probe_that_would_not_be_private_is_not_run(personal, scratch, probes):
    roots = daily_live.private_roots(scratch)
    with version_reading.private_roots(roots, str(scratch)):
        assert version_reading.program_version(('env', '-i', f'HOME={personal}', 'codex', '--version')) is None
    assert probes == [] and verdicts(scratch, 'probe') == ['probe-not-private']


def test_a_child_qd_s_env_i_probe_gets_the_roots_from_its_markers(personal, scratch, probes, monkeypatch):
    roots = daily_live.private_roots(scratch)
    for name, value in daily_live.private_environment(scratch, roots).items():
        if name in roots or name in (version_reading.PRIVATE_ROOT, version_reading.PRIVATE_NAMES):
            monkeypatch.setenv(name, value)
    assert version_reading.program_version(('env', '-i', 'PATH=/usr/bin', 'codex', '--version')) == '1.0.0'
    [(argv, _)] = probes
    assert f"HOME={roots['HOME']}" in argv and f"CODEX_HOME={roots['CODEX_HOME']}" in argv
    assert verdicts(scratch, 'probe') == ['probe-private']


def test_another_thread_and_the_crew_are_untouched(personal, scratch, probes):
    roots = daily_live.private_roots(scratch)
    seen = []
    with version_reading.private_roots(roots, str(scratch)):
        other = threading.Thread(target=lambda: seen.append(version_reading.program_version(('codex', '--version'))))
        other.start()
        other.join(10)
    assert seen == ['1.0.0'] and probes[0][0] == ('codex', '--version'), 'no private roots outside this context'
    probes.clear()
    assert version_reading.program_version(('env', '-i', 'codex', '--version')) == '1.0.0'
    assert probes[0][0] == ('env', '-i', 'codex', '--version')
    assert verdicts(scratch, 'probe') == []


# -- the gate, before the program runs ------------------------------------------------------------------------------

def marked(scratch, roots, **extra):
    return {**roots, version_reading.PRIVATE_ROOT: str(scratch), version_reading.PRIVATE_NAMES: ':'.join(roots),
            'PATH': '/usr/bin', **extra}


def test_the_gate_judges_the_program_s_own_effective_environment(personal, scratch):
    roots = daily_live.private_roots(scratch)
    seat_home = scratch / 'ship' / 'runtime' / 'seats' / 'check-codex-1' / 'home'
    environ = marked(scratch, roots, CODEX_HOME=str(seat_home))
    plain = ['env', '-u', 'TMUX', 'TMUX_TMPDIR=/generated', 'PATH=/usr/bin', '/pin/bin/codex', '--no-daemon']
    assert start_gate.private_verdict(plain, environ) == 'private'
    own = ['env', f"HOME={scratch / 'ship' / 'grok-user-home'}", 'grok']  # a program's own private HOME inside
    assert start_gate.private_verdict(own, environ) == 'private'
    jailed = ['env', 'PATH=/usr/bin', 'bwrap', '--clearenv', '--setenv', 'HOME', str(seat_home), '--', 'pi']
    assert start_gate.private_verdict(jailed, environ) == 'private'
    assert start_gate.private_verdict(['env', f'HOME={personal}', 'codex'], environ) == 'not private'
    assert start_gate.private_verdict(['env', '-u', 'HOME', 'codex'], environ) == 'not private'
    assert start_gate.private_verdict(['codex'], {**environ, 'CODEX_HOME': str(personal / '.codex')}) == 'not private'
    assert start_gate.private_verdict(['bwrap', '--clearenv', '--', 'pi'], environ) == 'not private'
    assert start_gate.private_verdict(plain, {'HOME': str(personal), 'PATH': '/usr/bin'}) is None, 'a crew seat'


def test_the_gate_refuses_before_exec_and_records_why(personal, scratch, monkeypatch):
    roots = daily_live.private_roots(scratch)
    for name, value in marked(scratch, roots).items():
        monkeypatch.setenv(name, value)
    attempt = scratch / 'attempt'
    attempt.mkdir()
    (attempt / 'command').write_text('[]')
    monkeypatch.setattr(start_gate, '_decision', lambda folder: {'word': 'go'})
    monkeypatch.setattr(start_gate, '_goes', lambda folder, made: True)
    monkeypatch.setattr(start_gate, '_command', lambda raw: (['env', f'HOME={personal}', 'codex'], {}, None))
    monkeypatch.setattr(start_gate.os, 'execvp', lambda *args: pytest.fail('the program never starts'))
    assert start_gate.main([str(attempt)]) == 125
    assert verdicts(scratch, 'launch') == ['launch-not-private']
    monkeypatch.setattr(start_gate, '_command', lambda raw: (['env', 'codex'], {}, None))
    (attempt / 'command').write_text('[]')
    started = []

    def execvp(program, words):
        started.append(words)
        raise OSError('generated: nothing is started')
    monkeypatch.setattr(start_gate.os, 'execvp', execvp)
    assert start_gate.main([str(attempt)]) == 127 and started == [['env', 'codex']]
    assert verdicts(scratch, 'launch') == ['launch-not-private', 'launch-private']
    assert not any(personal.iterdir())


# -- verdicts by stage and the report -------------------------------------------------------------------------------

def test_a_stage_nothing_recorded_is_not_observed_and_one_refusal_is_not_private(scratch):
    assert daily_live.recorded_verdicts(scratch, 'launch') == daily_live.NOT_OBSERVED
    version_reading.record_verdict(str(scratch), 'launch', 'private')
    assert daily_live.recorded_verdicts(scratch, 'launch') == 'private'
    version_reading.record_verdict(str(scratch), 'launch', 'not private')
    assert daily_live.recorded_verdicts(scratch, 'launch') == 'not private'
    assert daily_live.recorded_verdicts(scratch, 'probe') == daily_live.NOT_OBSERVED


def test_the_server_verdict_reads_its_global_environment(personal, scratch):
    from tests.unit.private_server_stand_in import answer
    roots = daily_live.private_roots(scratch)
    born = daily_live.private_environment(scratch, roots)
    assert daily_live.server_verdict(SimpleNamespace(run=answer(born)), roots, scratch) == 'private'
    assert daily_live.server_verdict(SimpleNamespace(run=answer({**born, 'HOME': str(personal)})), roots,
                                     scratch) == 'not private'
    assert daily_live.server_verdict(SimpleNamespace(run=answer({})), roots, scratch) == 'not private'


def report(run):
    made = Choice(run.program, 'check', 'unused', 'a new release')
    return daily_live.report_body(datetime(2026, 12, 14), [made], {run.program: run}, None).splitlines()


def test_each_stage_reaches_the_report_in_fixed_words():
    run = CheckRun('codex', 0, '', home={'server': 'private', 'child': 'private', 'probes': 'private',
                                         'launch': daily_live.NOT_OBSERVED})
    assert '  home: server private · child private · probes private · launch not observed' in report(run)
    assert "ran in the operator's home" not in '\n'.join(report(run))


def test_antigravity_says_it_ran_in_the_operator_s_home_only_when_it_ran():
    ran = CheckRun('antigravity', 0, '', operator_home=True)
    assert "  ran in the operator's home: Antigravity has no home switch" in report(ran)
    assert daily_live.operator_home_line('antigravity') == "ran in the operator's home: Antigravity has no home switch"
    held = CheckRun('antigravity', None, '', not_tested='generated reason')
    assert "ran in the operator's home" not in '\n'.join(report(held))
    from quarterdeck import harness as harnesses
    assert {name for name in harnesses.NAMES if not daily_live.private_for(harnesses.get(name))} == {'antigravity'}


def test_the_exception_is_one_named_program_never_its_metadata():
    """A differently named adapter with exactly Antigravity's home metadata still runs in private roots."""
    from quarterdeck import harness as harnesses
    named = harnesses.get('antigravity')
    stand_in = SimpleNamespace(name='generated-agent', home_variable=named.home_variable, synthetic=named.synthetic,
                               private_version_home=named.private_version_home, display_name='Generated Agent')
    assert (stand_in.home_variable, stand_in.synthetic, stand_in.private_version_home) == (None, False, False)
    assert daily_live.private_for(stand_in) is True and daily_live.private_for(named) is False


def test_every_registered_adapter_s_home_variable_is_private():
    from quarterdeck import harness as harnesses
    assert set(harnesses.NAMES) == set(harnesses.MODULES)
    names = set(daily_live.home_names())
    for name in harnesses.MODULES:
        variable = harnesses.get(name).home_variable
        assert variable is None or variable in names, name
    assert {name for name in harnesses.MODULES if harnesses.get(name).home_variable is None} == {'antigravity', 'muse'}


def test_antigravity_claims_no_run_when_its_check_never_started(tmp_path, monkeypatch):
    """A child that could not be created raised before it ran: no 'ran in the operator's home' for it."""
    from quarterdeck import disposable_lease, install, pool_fence, ship as shipmod
    from quarterdeck.ship import load
    origin_folder = tmp_path / 'origin'
    origin_folder.mkdir()
    (origin_folder / 'ship.toml').write_text('''[ship]
name = "generated"
code = "checkout"

[pools.generated]
provider = "google"

[sessions.generated]

[seats.agy]
session = "generated"
harness = "antigravity"
pool = "generated"
''')
    origin = load(origin_folder)
    monkeypatch.setattr(pool_fence, 'mark', lambda *args, **kwargs: None)
    monkeypatch.setattr(pool_fence, 'stage_copy', lambda *args, **kw: None)
    monkeypatch.setattr(pool_fence, 'bind_socket', lambda *args: None)
    monkeypatch.setattr(shipmod, 'fence', lambda *args: None)
    monkeypatch.setattr(shipmod, 'stage_program_pin', lambda *args: None)
    monkeypatch.setattr(install, 'stage_disposable_copy', lambda *args: tmp_path / 'unused-qd')
    monkeypatch.setattr(daily_live, 'open_private', lambda parent, environment=None: (
        pytest.fail('the named exception is given no private environment') if environment is not None
        else SimpleNamespace(socket='generated', close=lambda: True)))
    monkeypatch.setattr(daily_live, 'start_private', lambda tmux: None)
    monkeypatch.setattr(daily_live, '_release', lambda tmux, folder, **kwargs: None)
    monkeypatch.setattr(disposable_lease, 'admit', lambda *args: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *args: None)

    def cannot_start(argv, **kwargs):
        raise OSError('generated: the child could not be created')
    monkeypatch.setattr(daily_live.subprocess, 'run', cannot_start)
    run = daily_live.invoke(origin, 'antigravity', tmp_path / 'scratch', '/generated/qd')
    assert run.exit_code is None and run.operator_home is False and run.home is None
    assert "ran in the operator's home" not in '\n'.join(report(run))

    monkeypatch.setattr(daily_live.subprocess, 'run', lambda argv, **kwargs: SimpleNamespace(
        returncode=0, stdout='generated check', stderr=''))
    run = daily_live.invoke(origin, 'antigravity', tmp_path / 'scratch', '/generated/qd')
    assert run.exit_code == 0 and run.operator_home is True and run.home is None
    assert "  ran in the operator's home: Antigravity has no home switch" in report(run)


# -- the real jailed launch of a local program check ---------------------------------------------------------------

def jailed_words(tmp_path, monkeypatch, scratch, *, endpoint, argv=('pi', '--version')):
    """The words a jailed seat's gate execs, made by the jail's own builder and the seat's own launch words:
    sandbox.plan and sandbox.command (with the endpoint relay where the pool is an endpoint), then seat.launch_words."""
    from quarterdeck import sandbox, seat as seatmod, ship as shipmod
    personal_home = tmp_path / 'generated-operator-home'
    personal_home.mkdir(exist_ok=True)
    folder = scratch / 'ship'
    folder.mkdir(exist_ok=True)
    (scratch / 'workspace').mkdir(exist_ok=True)
    ship = shipmod.Ship(folder, 'synthetic', 'operator', scratch / 'workspace', {}, {}, {})
    own = ship.runtime / 'seats' / 'check-pi-1'
    monkeypatch.setattr(sandbox, 'available', lambda: True)
    jail = sandbox.plan(ship, 'check-pi-1', own, own / 'home', scratch / 'workspace', '/usr/bin/python3', '/usr/bin',
                        home=personal_home, endpoint=endpoint)
    command = sandbox.command(jail, list(argv), {'PI_CODING_AGENT_DIR': str(own / 'home')})
    words = seatmod.launch_words('/usr/bin', command, socket=None, tmux_tmpdir=own / 'tmux' / 'generated')
    return words, jail


@pytest.mark.parametrize('endpoint', [None, 'http://127.0.0.1:8000/v1'], ids=['jail', 'endpoint-relay'])
def test_a_real_jailed_local_check_is_judged_by_its_jail_s_own_environment(tmp_path, monkeypatch, personal,
                                                                            scratch, endpoint):
    from quarterdeck import sandbox
    roots = daily_live.private_roots(scratch)
    words, jail = jailed_words(tmp_path, monkeypatch, scratch, endpoint=endpoint)
    environ = marked(scratch, roots)
    effective, fresh = start_gate.effective_environment(words, environ)
    assert effective['HOME'] == str(jail.seat_home), "the jail's own HOME, inside the scratch"
    assert effective['XDG_RUNTIME_DIR'] == str(sandbox.runtime_dir()), "the jail's own runtime folder"
    assert '/run' in fresh, 'inside a fresh tmpfs of the jail, private by the jail though outside the scratch'
    assert 'CODEX_HOME' not in effective, 'the jail starts from nothing: no private root of the server passes in'
    assert start_gate.private_verdict(words, environ) == 'private'
    assert start_gate.private_verdict(words, {'HOME': str(personal), 'PATH': '/usr/bin'}) is None, 'a crew seat'


def test_the_jail_s_environment_is_read_up_to_its_own_separator_never_into_the_program(tmp_path, monkeypatch,
                                                                                         personal, scratch):
    roots = daily_live.private_roots(scratch)
    words, _ = jailed_words(tmp_path, monkeypatch, scratch, endpoint='http://127.0.0.1:8000/v1',
                            argv=('pi', '--setenv', 'HOME', str(personal), '--tmpfs', str(personal)))
    effective, fresh = start_gate.effective_environment(words, marked(scratch, roots))
    assert effective['HOME'] != str(personal) and str(personal) not in fresh
    assert start_gate.private_verdict(words, marked(scratch, roots)) == 'private'


def test_a_jail_that_would_not_be_private_is_refused(tmp_path, monkeypatch, personal, scratch):
    roots = daily_live.private_roots(scratch)
    words, jail = jailed_words(tmp_path, monkeypatch, scratch, endpoint=None)
    outside_home = [str(personal) if word == str(jail.seat_home) else word for word in words]
    assert start_gate.private_verdict(outside_home, marked(scratch, roots)) == 'not private'
    at = words.index('XDG_RUNTIME_DIR')
    outside = '/usr/local/generated-runtime'  # /usr is bound read-only, never a fresh tmpfs of the jail
    assert not start_gate._fresh_inside(outside, start_gate.effective_environment(words, marked(scratch, roots))[1])
    outside_runtime = [*words[:at + 1], outside, *words[at + 2:]]
    assert start_gate.private_verdict(outside_runtime, marked(scratch, roots)) == 'not private'
    unknown = ['env', 'PATH=/usr/bin', '/usr/bin/python3', '-I', '-m', 'quarterdeck.jail_environment', 'pi']
    assert start_gate.private_verdict(unknown, marked(scratch, roots)) == 'not private', 'never guessed private'

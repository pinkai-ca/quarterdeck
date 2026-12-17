"""Observe the environment inside a generated executable on each program route."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from quarterdeck import harness, quota, version_reading
from quarterdeck.harness import antigravity
from quarterdeck.harness.antigravity_program import AntigravityProgram
from quarterdeck.harness.base import _version_in_runtime
from quarterdeck.program_bundle import bundle_digest
from quarterdeck.program_rollout import Held
from quarterdeck.seat import Seat
from quarterdeck.ship import Pool, ProgramPin, SeatSpec, Session, Ship, program_adapter


SSH = dict(SSH_CONNECTION='synthetic connection', SSH_CLIENT='synthetic client', SSH_TTY='/dev/pts/99')
UPDATE = 'AGY_CLI_DISABLE_AUTO_UPDATE'
PROGRAM = """import json, os, sys
with open(os.environ['OBSERVATION'], 'w') as stream:
    json.dump([sys.argv, dict(os.environ)], stream)
print('1.2.3' if sys.argv[1:] == ['--version'] else '{}')
"""


def executable(folder, name):
    folder.mkdir(mode=0o700, parents=True)
    entry = folder / name
    entry.write_text(f'#!{sys.executable} -I\n' + PROGRAM)
    entry.chmod(0o500)
    return entry


@pytest.mark.parametrize('pinned', [False, True])
@pytest.mark.parametrize('markers', [{}, SSH], ids=['desktop', 'remote'])
def test_native_environment(tmp_path, monkeypatch, no_real_antigravity_usage, pinned, markers):
    root = tmp_path / 'ship'
    result = tmp_path / 'observed'
    entry = executable(tmp_path / 'bin', 'agy')
    path = str(entry.parent) + os.pathsep + os.defpath
    parent = dict(markers, HOME=str(tmp_path), PATH=path, LC_ALL='C.UTF-8', OBSERVATION=str(result),
                  DBUS_SESSION_BUS_ADDRESS='unix:path=/synthetic/bus', XDG_RUNTIME_DIR='/synthetic/runtime',
                  SSH_AUTH_SOCK='/synthetic/agent', SSH_OTHER='keep', OTHER=' a=b ', EMPTY='', **{UPDATE: 'false'})
    monkeypatch.setattr(antigravity, 'STATE_DIR', tmp_path / 'empty-state')
    pins = {}
    if pinned:
        programs = root / 'runtime/programs'
        programs.mkdir(mode=0o700, parents=True)
        entry = executable(programs / 'bundle', 'antigravity')
        digest = bundle_digest(entry.parent, Path(entry.name))
        pins['antigravity'] = ProgramPin('antigravity', entry, digest, entry.parent)
    pool = Pool('pool', 'google')
    spec = SeatSpec('probe', 'session', 'role', 'antigravity', (pool.name,), cwd=tmp_path, temporary=True)
    ship = Ship(root, 'example', 'owner', tmp_path, {pool.name: pool},
                {'session': Session('session', 'session')}, {spec.name: spec}, program_pins=pins)
    expected = {k: v for k, v in parent.items() if k not in SSH}
    expected[UPDATE] = 'true'

    def check(args, environment):
        argv, observed = json.loads(result.read_text())
        result.unlink()
        assert argv == [str(entry), *args]
        assert observed == environment
        assert dict(os.environ) == parent

    with patch.dict(os.environ, parent, clear=True):
        monkeypatch.setattr(AntigravityProgram, '_default_usage', no_real_antigravity_usage)
        seat = Seat(ship, spec, None)
        adapter = seat.harness
        if not pinned:
            with patch.object(Seat, '_adapter_for', side_effect=Held('unsettled selection')):
                retained = Seat(ship, spec, None)
            assert type(retained.harness) is type(adapter) is AntigravityProgram
        assert adapter.version() == '1.2.3'
        check(['--version'], expected)
        search = seat._path()
        # The check and release probe replace PATH while observing the native executable.
        probe = version_reading.observe(lambda: _version_in_runtime(adapter, ship.runtime), search, tmp_path)
        assert probe.version == '1.2.3'
        check(['--version'], dict(expected, PATH=search))
        private = tmp_path / 'private'
        private.mkdir()
        with version_reading.private_roots({'HOME': str(private)}, str(tmp_path)):
            probe = version_reading.observe(lambda: _version_in_runtime(adapter, ship.runtime), search, tmp_path)
            assert probe.version == '1.2.3'
            check(['--version'], dict(expected, HOME=str(private), PATH=search))

        service = SimpleNamespace(ship=ship, ledger=SimpleNamespace(prepare_usage=lambda: None))
        for reader in (harness.native_for('google'), adapter):
            quota.read_usage(service, pool, reader)
            check(['-p', '/usage', '--output-format', 'json'], expected)

        brief = tmp_path / 'brief'
        brief.write_text('')
        adapter.build_home(seat.home, spec, pool, None)
        for resume in (None, 'earlier'):
            launch = adapter.launch(spec, pool, seat.home, brief, resume, None)
            words = seat._launch_words(list(launch.argv), launch.env, search)
            # Supply session variables at the last moment, as a warm tmux server can.
            pane = dict(parent, **launch.env, TMUX='old', TMUX_PANE='%1')
            subprocess.run(words, env=pane, stdout=subprocess.PIPE, check=True, timeout=10)
            args = ['--dangerously-skip-permissions', '--settings', str(seat.home / 'settings.json')]
            if resume:
                args += ['--conversation', resume]
            command = shlex.quote(str(ship.runtime / 'bin/qd'))
            check(args, {**expected, 'PATH': search, 'TMUX_TMPDIR': str(seat._launch_tmpdir),
                         'BASH_FUNC_qd%%': f'() {{ {command} "$@"; }}'})


def test_other_programs_and_injected_readers_keep_their_environment(tmp_path):
    class Custom(antigravity.AntigravityHarness):
        pass

    for reader in (Custom(), harness.get('fake')):
        assert program_adapter(None, reader) is reader
        assert not set(reader.launch_unset).intersection(SSH)

    result = tmp_path / 'observed'
    entry = executable(tmp_path / 'bin', 'unrelated')
    parent = dict(SSH, PATH=str(entry.parent), HOME=str(tmp_path), LC_ALL='C.UTF-8', OBSERVATION=str(result))
    with patch.dict(os.environ, parent, clear=True):
        def version():
            return version_reading.program_version((str(entry), '--version'))

        assert version() == '1.2.3'
        assert json.loads(result.read_text())[1] == parent
        result.unlink()
        assert version_reading.observe(version, parent['PATH'], tmp_path).version == '1.2.3'
        assert json.loads(result.read_text())[1] == parent

"""The rehearsal's account-free start on a real private tmux server of its own, with stand-in programs staged as
bundles: the screen read as structure, the screens that stop a run, and the proof after every path that no process,
listener, socket or folder of it is left. No real program runs and no account is used.
"""

import os
from pathlib import Path
import shlex
import shutil
import tempfile
from types import SimpleNamespace

import pytest

from quarterdeck import program_bundle, release_rehearsal as rr
from quarterdeck.harness import codex_rehearsal as cr

pytestmark = pytest.mark.skipif(shutil.which('tmux') is None, reason='tmux is not installed')

RULE = '─' * 80
FRAMED = '\n'.join(['', RULE, '› Ask Codex to do anything', RULE, '  rehearsal-local high · /tmp/w/', '  ' + 'p' * 60,
                    '  ← for agents · ? for shortcuts'])
PLAIN = '\n'.join(['', '› Ask Codex to do anything', '', '  rehearsal-local high · /tmp/w/pppp', '  ? for shortcuts'])
LISTENER = ("python3 -c 'import socket, time; s = socket.socket(); s.bind((\"127.0.0.1\", 0)); s.listen(); "
            "time.sleep(600)' &\n")


def program(screen: str, *, before: str = '', after: str = 'exec sleep 600\n') -> str:
    printed = ''.join(f"printf '%s\\n' {shlex.quote(row)}\n" for row in screen.split('\n'))
    return f'#!/bin/sh\n{before}clear\n{printed}{after}'


def stage(runtime: Path, version: str, text: str) -> str:
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = programs / f'staging-{version}'
    (staging / 'bin').mkdir(mode=0o700, parents=True)
    os.chmod(staging, 0o700)
    (staging / 'bin' / 'codex').write_text(text)
    (staging / 'bin' / 'codex').chmod(0o500)
    digest = program_bundle.bundle_digest(staging, Path('bin/codex'))
    staging.rename(programs / f'codex-{version}-x86_64-unknown-linux-musl-{digest}')
    return digest


@pytest.fixture
def short():
    """A short base for the disposable root, as the system's own /tmp gives a real run: a private tmux socket's
    path is bounded, and a test's own folder is too deep for one."""
    base = Path(tempfile.mkdtemp(prefix='qdr-', dir='/tmp'))
    yield base
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def origin(tmp_path):
    folder = tmp_path / 'ships' / 'example'
    (folder / 'runtime').mkdir(parents=True)
    (folder / 'ship.toml').write_text('[ship]\n')
    return SimpleNamespace(folder=folder, runtime=folder / 'runtime', file=folder / 'ship.toml', program_pins={},
                           seats={}, pools={}, workspace=tmp_path)


def start(origin, short, text, version='0.177.1'):
    bundle = rr.bind_bundle(origin, 'codex', stage(origin.runtime, version, text), cr)
    root = rr.disposable_root(short)
    place = root / f'{rr.STARTUP_PREFIX}generated'
    place.mkdir(mode=0o700)
    tracked, sockets = {}, []
    try:
        reading = cr.startup(bundle, cr.Sample(80, 60, 'fixed-80'), place, tracked=tracked, sockets=sockets,
                             servers=rr.Servers(root, place), patience=15)
    finally:
        rr.remove_disposable(place)
    return reading, rr.left(tracked, [place], sockets), tracked


def test_a_framed_start_reads_as_structure_and_leaves_nothing(origin, short):
    reading, left, tracked = start(origin, short, program(FRAMED))
    assert reading['verdict'] == 'passed' and reading['screen']['kind'] == 'framed'
    assert reading['screen']['footer']['count'] == 1
    assert tracked and left == dict(processes=0, listeners=0, folders=0, sockets=0)


def test_a_child_that_listens_is_ended_with_the_start(origin, short):
    reading, left, tracked = start(origin, short, program(FRAMED, before=LISTENER))
    assert reading['verdict'] == 'passed' and len(tracked) >= 3
    assert left == dict(processes=0, listeners=0, folders=0, sockets=0)


@pytest.mark.parametrize(('screen', 'after', 'label'), [
    ('Welcome to Codex\nSign in with ChatGPT', 'exec sleep 600\n', 'sign-in-screen'),
    (FRAMED, 'exit 0\n', 'program-exited'),
    ('loading', 'exec sleep 600\n', 'no-composer-within-patience'),
])
def test_a_screen_that_stops_the_run_is_named_and_nothing_is_left(origin, short, screen, after, label):
    reading, left, _ = start(origin, short, program(screen, after=after))
    assert reading['verdict'] == 'not-reached' and reading['reason'] == label
    assert left == dict(processes=0, listeners=0, folders=0, sockets=0)


def test_the_whole_account_free_run_compares_two_stand_ins(origin, short):
    candidate = stage(origin.runtime, '0.177.1', program(FRAMED))
    baseline = stage(origin.runtime, '0.166.0', program(PLAIN))
    delivered = []
    result = rr.rehearse(origin, 'codex', candidate, baseline, root=short,
                         code=rr.Code('worktree', 'a' * 40, 'b' * 40, '/generated'), deliver=delivered.append)
    assert result.held is None, result.held
    # The stand-ins are scripts, so what runs is their interpreter, never the bound file: under the offline frame the
    # run proves cleanup and structure, and it never calls a comparison 'shared' or 'differs' that the process did
    # not show was the bound bundle's.
    for name in ('framing', 'long-path-status-wrap'):
        assert result.observations[name]['label'] == 'unknown' and 'bound bundle' in result.observations[name]['incomplete']
    assert result.observations['framing']['candidate'] != result.observations['framing']['baseline'], (
        'the structure was read: the two stand-ins drew different composers')
    for side in ('candidate', 'baseline'):
        launched = [reading for reading in result.versions[side]['startup'] if 'left' in reading]
        assert launched and all(reading['left'] == dict(processes=0, listeners=0, folders=0, sockets=0)
                                for reading in launched)
        never = [reading for reading in result.versions[side]['startup'] if 'left' not in reading]
        assert {reading['setting'] for reading in never} == {'theme', 'title'}, 'named, never launched'
    assert result.observations['setting:title']['label'] == 'unknown' and 'outside the pane' in (
        result.observations['setting:title']['prerequisite'])
    assert result.fence['unchanged'] and len(delivered) == 1
    assert sorted(os.listdir(rr.disposable_root(short))) == ['.lock']

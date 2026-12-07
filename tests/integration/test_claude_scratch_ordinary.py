"""Claude launch and scratch status using a local stand-in with generated records."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import cli, ship as shipmod
from quarterdeck.harness import scratch as claude_scratch, scratch_retention
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.seat import Seat
from quarterdeck.ship import ShipError
from tests.unit.test_scratch_retention import claude_closing_rows

from .waiting import wait_for


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


PROGRAM = '''
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sys
from uuid import uuid4

if '--version' in sys.argv:
    print('2.1.331 (Claude Code)')
    raise SystemExit

def option(name):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None

home = Path(os.environ['CLAUDE_CONFIG_DIR'])
resume = option('--resume')
identity = resume or option('--session-id') or str(uuid4())
project = home / 'projects' / 'synthetic'
project.mkdir(parents=True, exist_ok=True)
record = project / (identity + '.jsonl')
with record.open('a') as stream:
    prefix = uuid4().hex
    common = dict(sessionId=identity, version='2.1.331', isSidechain=False)
    rows = (
        dict(type='user', uuid=prefix + '-input', parentUuid=None,
             message=dict(role='user', content='synthetic prompt')),
        dict(type='assistant', uuid=prefix + '-reply', parentUuid=prefix + '-input',
             message=dict(id=prefix, role='assistant', model='synthetic', type='message',
                          stop_reason='end_turn', content=[dict(type='text', text='synthetic reply')])),
        dict(type='system', subtype='turn_duration', uuid=prefix + '-end',
             parentUuid=prefix + '-reply', durationMs=1),
    )
    for row in rows:
        stamp = datetime.now(timezone.utc).isoformat()
        stream.write(json.dumps(dict(row, timestamp=stamp, **common)) + '\\n')
scratch = os.environ.get('CLAUDE_CODE_TMPDIR')
payload = Path(scratch) / 'stand-in-spill' if scratch else None
previous = payload is not None and payload.exists()
if payload is not None and not previous:
    payload.write_text('synthetic spill')
sample = home / 'stand-in-running.json'
temporary = sample.with_suffix('.new')
temporary.write_text(json.dumps(dict(pid=os.getpid(), id=identity, resume=resume,
                                      scratch=scratch, previous=previous, shell_tmp=os.environ.get('TMPDIR'),
                                      config=str(home))))
temporary.replace(sample)
signal.pause()
'''


@pytest.fixture
def synthetic_claude(tmp_path, tmux, monkeypatch):
    program = tmp_path / 'synthetic-claude'
    program.write_text(f'#!{sys.executable}\n' + PROGRAM)
    program.chmod(0o700)
    monkeypatch.setattr(ClaudeHarness, 'selected_program', lambda self: program)
    for name in ('first', 'second'):
        credentials = tmp_path / name
        credentials.mkdir()
        (credentials / '.credentials.json').write_text('{}')
    (tmp_path / 'ship.toml').write_text('''[ship]
name="synthetic"
code="checkout"
[pools.first]
provider="anthropic"
config_dir="first"
[pools.second]
provider="anthropic"
config_dir="second"
[sessions.crew]
title="Synthetic crew"
[seats.worker]
session="crew"
harness="claude"
pool=["first","second"]
role="worker"
up=false
''')
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SHIP', raising=False)
    monkeypatch.delenv('QD_SEAT', raising=False)
    shell_tmp = tmp_path / 'ordinary-shell-temp'
    shell_tmp.mkdir()
    legacy_tmp = tmp_path / 'legacy-program-temp'
    legacy_tmp.mkdir()
    # The private server supplies the inherited environment to every session,
    # including a replacement after the last window ends.
    monkeypatch.setenv('TMPDIR', str(shell_tmp))
    monkeypatch.setenv(claude_scratch.VARIABLE, str(legacy_tmp))
    tmux.new_session('Synthetic crew', env={'QD_SHIP': str(tmp_path)})
    ship = shipmod.load(tmp_path)

    def seat():
        return Seat(ship, ship.seat('worker'), tmux)

    def sample():
        current = seat()
        launch = current.launched()
        path = current.home / 'stand-in-running.json'
        value = json.loads(path.read_text()) if path.exists() else {}
        return value if launch is not None and value.get('pid') == launch.pid else None

    yield seat, lambda: wait_for(sample), shell_tmp, legacy_tmp
    seat().down()


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_legacy_and_fresh_resumes_keep_their_disposition(synthetic_claude, monkeypatch, capsys):
    seat, sample, shell_tmp, legacy_tmp = synthetic_claude
    with monkeypatch.context() as baseline:
        baseline.setattr(claude_scratch, 'choose', lambda *_: None)
        seat().up(resume=False)
        legacy = sample()
    assert legacy['scratch'] == str(legacy_tmp) and legacy['resume'] is None
    assert wait_for(lambda: seat().record())
    seat().restart()
    retained = sample()
    assert retained['id'] == retained['resume'] == legacy['id']
    assert retained['scratch'] == str(legacy_tmp)

    seat().fresh()
    fresh = sample()
    root = Path(fresh['scratch'])
    assert fresh['id'] != legacy['id'] and fresh['resume'] is None and not fresh['previous']
    assert root.parent == seat().folder / claude_scratch.ROOT
    assert root.stat().st_mode & 0o777 == 0o700
    assert Path(fresh['config']) == seat().home
    assert Path(fresh['shell_tmp']) == shell_tmp
    assert wait_for(lambda: seat().record())
    assert claude_scratch.choose(seat(), legacy['id']) is None

    seat().restart()
    resumed = sample()
    assert resumed['id'] == resumed['resume'] == fresh['id']
    assert resumed['scratch'] == fresh['scratch'] and resumed['previous']

    seat().down()
    seat().up(pool='second')
    moved = sample()
    assert seat().launched().pool == 'second'
    assert moved['id'] == moved['resume'] == fresh['id']
    assert moved['scratch'] == fresh['scratch'] and moved['previous']

    assert cli.main(['--ship', str(seat().ship.folder), '--json', 'status']) == 0
    status, = json.loads(capsys.readouterr().out)['seats']
    assert status['scratch']['bytes'] >= (root / 'stand-in-spill').stat().st_blocks * 512
    assert status['scratch']['issue'] is None

    seat().fresh()
    latest = sample()
    assert latest['id'] != fresh['id'] and latest['resume'] is None
    assert latest['scratch'] != fresh['scratch'] and not latest['previous']
    assert (root / 'stand-in-spill').read_text() == 'synthetic spill'


def test_scratch_size_is_detail_and_an_issue_shows_in_the_table(synthetic_claude, monkeypatch, capsys):
    seat, sample, _, _ = synthetic_claude
    seat().up(resume=False)
    sample()
    args = ['--ship', str(seat().ship.folder)]

    assert cli.main([*args, 'status']) == 0
    table = capsys.readouterr().out
    assert 'worker' in table
    assert 'Claude scratch:' not in table

    assert cli.main([*args, '--json', 'status']) == 0
    status, = json.loads(capsys.readouterr().out)['seats']
    size = status['scratch']['bytes']
    assert isinstance(size, int) and size > 0
    assert status['scratch']['issue'] is None

    assert cli.main([*args, 'watch', 'worker']) == 0
    assert f'Claude scratch: {size} bytes' in capsys.readouterr().out

    def full(_):
        return SimpleNamespace(f_bavail=0, f_files=100, f_favail=20)

    monkeypatch.setattr(claude_scratch.os, 'fstatvfs', full)
    assert cli.main([*args, 'status']) == 0
    assert 'Claude scratch: scratch filesystem exhausted' in capsys.readouterr().out


def test_detailed_scratch_status_distinguishes_missing_zero_and_unknown_retention(synthetic_claude, capsys):
    seat_of, _, _, _ = synthetic_claude
    seat = seat_of()
    args = ['--ship', str(seat.ship.folder)]

    assert cli.main([*args, 'watch', 'worker']) == 0
    assert 'Claude scratch:' not in capsys.readouterr().out

    claude_scratch.choose(seat, None).prepare(seat.name)
    assert cli.main([*args, 'watch', 'worker']) == 0
    text = capsys.readouterr().out
    assert '0 retired (0 kept indefinitely)' in text
    assert 'retention unknown' not in text

    (seat.trusted / scratch_retention.JOURNAL).write_bytes(b'generated unavailable journal')
    assert cli.main([*args, 'watch', 'worker']) == 0
    text = capsys.readouterr().out
    assert 'Claude scratch:' in text and 'retention unknown' in text
    assert '0 retired' not in text

    assert cli.main([*args, '--json', 'status']) == 0
    status, = json.loads(capsys.readouterr().out)['seats']
    assert isinstance(status['scratch']['bytes'], int)
    assert status['scratch']['retired'] is None


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_retry_uses_only_the_conversation_that_actually_launches(synthetic_claude, monkeypatch):
    seat, sample, _, _ = synthetic_claude
    with monkeypatch.context() as interruption:
        def stopped(*args, **kwargs):
            raise ShipError('synthetic startup interruption')

        interruption.setattr(Seat, '_open_window', stopped)
        with pytest.raises(ShipError, match='synthetic startup interruption'):
            seat().up(resume=False)
    registry = seat().trusted / claude_scratch.BINDINGS
    abandoned, = registry.iterdir()
    seat().up(resume=False)
    fresh = sample()
    assert Path(fresh['scratch']).name != abandoned.name
    assert wait_for(lambda: seat().record())
    seat().restart()
    resumed = sample()
    assert resumed['id'] == resumed['resume'] == fresh['id']
    assert resumed['scratch'] == fresh['scratch'] and resumed['previous']


def append_closing_rows(record, block_size):
    end = json.loads(record.read_text().splitlines()[-1])
    with record.open('a') as stream:
        for row in claude_closing_rows(end, block_size):
            stream.write(json.dumps(row) + '\n')


@pytest.mark.parametrize('block_size', [None, 1, 6, 7])
@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_retirement_needs_an_ended_owned_launch_and_a_joined_fresh_successor(
        synthetic_claude, monkeypatch, block_size):
    seat, sample, _, _ = synthetic_claude
    sweep = scratch_retention.Sweep()
    seat().up(resume=False)
    first = sample()
    root = Path(first['scratch'])
    assert wait_for(lambda: seat().record())

    seat().restart()
    assert sample()['id'] == first['id']
    record = wait_for(lambda: seat().record())
    if block_size is not None:
        append_closing_rows(record, block_size)
    sweep.visit(seat(), 100)
    assert scratch_retention.counts(seat().trusted)[:2] == (1, 0)

    seat().fresh()
    successor = sample()
    assert successor['id'] != first['id']
    assert scratch_retention.counts(seat().trusted)[:2] == (2, 0)
    assert wait_for(lambda: seat().record())
    sweep.visit(seat(), 101)
    assert scratch_retention.counts(seat().trusted) == (2, 1, 0, {})
    assert (root / 'stand-in-spill').is_file()

    # A fresh attempt which never opens leaves the predecessor in place.
    def interrupted(*args, **kwargs):
        raise ShipError('synthetic startup interruption')

    monkeypatch.setattr(Seat, '_open_window', interrupted)
    with pytest.raises(ShipError, match='synthetic startup interruption'):
        seat().fresh()
    sweep.visit(seat(), 102)
    assert scratch_retention.counts(seat().trusted)[:2] == (3, 1)
    assert (Path(successor['scratch']) / 'stand-in-spill').is_file()


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_interrupted_old_work_keeps_managed_scratch(synthetic_claude):
    seat, sample, _, _ = synthetic_claude
    seat().up(resume=False)
    first = sample()
    record = wait_for(lambda: seat().record())
    with record.open('a') as stream:
        stream.write(json.dumps(dict(type='user', sessionId=first['id'], version='2.1.331',
                                     uuid='unfinished', timestamp=datetime.now(timezone.utc).isoformat(),
                                     message=dict(role='user', content='synthetic unfinished input'))) + '\n')
    seat().fresh()
    sample()
    assert wait_for(lambda: seat().record())
    scratch_retention.Sweep().visit(seat(), 103)
    assert scratch_retention.counts(seat().trusted) == (2, 0, 0, {'old turn open': 1})
    assert Path(first['scratch']).is_dir()



@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_fresh_successor_can_join_and_stop_between_ticks(synthetic_claude):
    seat, sample, _, _ = synthetic_claude
    seat().up(resume=False)
    sample()
    seat().fresh()
    sample()
    assert scratch_retention.counts(seat().trusted)[:2] == (2, 0)
    seat().fresh()
    sample()
    assert scratch_retention.counts(seat().trusted)[:2] == (3, 1)



@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_fresh_successor_does_not_retire_scratch_on_stale_stop_record(synthetic_claude):
    seat, sample, _, _ = synthetic_claude
    seat().up(resume=False)
    first = sample()
    record = wait_for(lambda: seat().record())
    append_closing_rows(record, 6)

    seat().fresh()
    sample()
    assert wait_for(lambda: seat().record())
    with record.open('a') as stream:
        stream.write('new generated evidence after the old stop\n')

    scratch_retention.Sweep().visit(seat(), 103)
    assert scratch_retention.counts(seat().trusted) == (2, 0, 0, {scratch_retention.RECORD_HOLD: 1})
    assert (Path(first['scratch']) / 'stand-in-spill').is_file()

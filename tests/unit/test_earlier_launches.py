"""The proof behind the automatic counted decision's set-aside (earlier_launches): the seat keys, the inbox watch's
whole command line, the census on a stand-in process table and on a generated process folder (an exec caught between
the reads), the order of launches, and the keys as a real launch, its children and a stand-in bare watch carry them
(generated files and this test's own child processes only)."""
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import shutil

import pytest

from quarterdeck import disposable_lease, earlier_launches, seat as seat_module, trusted_files
from quarterdeck.harness import handoff_prefix
from quarterdeck.seat import Seat

AT = datetime(2034, 1, 2, tzinfo=timezone.utc)
NAME = 'quill'


def stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat()


def environ(*entries):
    return io.BytesIO(b''.join(entry + b'\0' for entry in entries))


@pytest.mark.parametrize(('entries', 'expected'), [
    ((b'HOME=/h', b'QD_SHIP=/s/ship', b'QD_SEAT=quill'), (Path('/s/ship'), 'quill')),
    ((b'HOME=/h', b'PATH=/bin'), earlier_launches.NONE),
    ((b'QD_SHIP=/s/ship',), (Path('/s/ship'), earlier_launches.SHIP_ONLY)),
    ((b'QD_SEAT=quill',), earlier_launches.PARTIAL),
    ((b'QD_SHIP=/s/ship', b'QD_SEAT=quill', b'QD_SEAT=other'), earlier_launches.PARTIAL),
    ((b'QD_SHIP=relative', b'QD_SEAT=quill'), earlier_launches.PARTIAL),
    ((b'QD_SHIP=/s/ship', b'QD_SEAT=bad@name'), earlier_launches.PARTIAL),
])
def test_the_two_seat_keys_are_read_and_nothing_else_is_kept(entries, expected):
    assert earlier_launches.keys(environ(*entries)) == expected


def test_an_environment_cut_inside_an_entry_or_past_its_bound_is_unreadable():
    assert earlier_launches.keys(io.BytesIO(b'QD_SHIP=/s/ship\0QD_SEAT=qu')) == earlier_launches.UNREADABLE
    assert earlier_launches.keys(io.BytesIO(b'')) == earlier_launches.UNREADABLE  # zero bytes, as inside an exec
    bound = earlier_launches.inventory_processes.MAX_ENVIRONMENT
    assert earlier_launches.keys(io.BytesIO(b'A=' + b'x' * bound + b'\0')) == earlier_launches.UNREADABLE


def words(*parts):
    return b''.join(part.encode() + b'\0' for part in parts)


@pytest.mark.parametrize(('arguments', 'expected'), [
    (words('/venv/bin/python', '/s/ship/runtime/bin/qd', 'inbox', '--wait'), (None, None)),
    (words('python3', '-I', '-m', 'quarterdeck', '--ship', '/s/ship', 'inbox', 'quill', '--wait'),
     (Path('/s/ship'), 'quill')),
    (words('python3.12', '/s/ship/runtime/bin/qd', '--ship=/s/ship', '--json', 'inbox', '--all'), (Path('/s/ship'), None)),
    (words('python3', '-m', 'quarterdeck', 'inbox'), (None, None)),
    (words('/usr/bin/bash', '-c', 'qd inbox --wait'), False),
    (words('python3', '-m', 'http.server'), False),
    (words('python3', '-m', 'quarterdeck', 'post', 'report'), False),
    (words('python3', '/s/ship/runtime/bin/qd', 'post', 'report'), False),
    (words('python3', '/s/ship/runtime/bin/qd'), False),
    (words('python3', '-m'), False),
    (words('python3'), False),
    (words('python3', 'script.py'), False),
    (words('python3', '-X', 'dev', 'script.py', '--out', 'x'), False),  # an unlisted flag before no qd at all
    (words('python3', '-I', '-c', 'import sys', '/s/ship'), False),
    (b'', False),
    (b'sshd: person [priv]', False),
])
def test_a_watch_is_told_from_its_whole_command_line(arguments, expected):
    assert earlier_launches.target(arguments) == expected


ACCOUNTING_WORKER = words('/s/ship/runtime/venv/bin/python', '-m', 'quarterdeck.accounting_slices', '--worker', '812')
# A test run's seat on the fake program, in FakeHarness.launch's whole shape (harness/fake.py).
FAKE_PROGRAM = words('/usr/bin/python3', '-m', 'quarterdeck.fakeharness', '--as', 'claude', '--brief',
                     '/t/ship/runtime/seats/quill/brief.md', '--model', 'generated', '--effort', 'high',
                     '--resume', 'generated-session', '--first', 'Synthetic first message')


@pytest.mark.parametrize('arguments', [
    ACCOUNTING_WORKER,
    FAKE_PROGRAM,
    words('python3', '-I', '-B', '-m', 'quarterdeck.harness.allowance', '/s/ship', 'pool'),
    *(words('python3', '-I', '-m', module.decode()) for module in sorted(earlier_launches.KNOWN_MODULES)),
])
def test_a_known_non_watch_module_of_the_package_is_no_watch(arguments):
    assert earlier_launches.target(arguments) is False


@pytest.mark.parametrize('arguments', [
    words('python3', '/s/ship/runtime/bin/qd', '--ship', 'enterprise', 'inbox', '--wait'),  # a ship by name
    words('python3', '/s/ship/runtime/bin/qd', '--verbose', 'inbox', '--wait'),  # a global option not classified
    words('python3', '/s/ship/runtime/bin/qd', 'inbox', 'quill', 'other'),  # a second seat
    words('python3', '/s/ship/runtime/bin/qd', 'inbox', '--since', 'x'),  # an option not classified
    b'python3\0/s/ship/runtime/bin/qd\0inbox',  # cut short
    b'/venv/bin/python /s/ship/runtime/bin/qd inbox --wait',  # rewritten in place, its first word Python
    b'python3\0' + b'x' * earlier_launches.ARGUMENTS_BOUND + b'\0',  # past its bound
    words('python3', './qd', 'inbox', '--wait'),  # a relative script path naming qd
    words('python3', 'qd', 'status'),  # a relative qd with another verb: not the classified absolute form
    words('python3', '/s/link/qd-link', 'inbox'),  # through a link under another name: its inbox word
    words('python3', '-X', 'dev', '/s/ship/runtime/bin/qd', 'inbox'),  # an unlisted flag before the qd entry
    words('python3', '-W', 'ignore', '-m', 'quarterdeck', 'inbox'),  # an unlisted flag before the package
    words('python3', '-Im', 'quarterdeck', 'inbox'),  # joined flags: not on the list
    words('python3', '-m', 'quarterdeck.cli', 'status'),  # a package module not on the known list
    words('python3', '-mquarterdeck.accounting_slices', '--worker', '812'),  # -m joined to a module: not the listed form
    words('python3', '-m', 'pdb', '/s/ship/runtime/bin/qd', 'inbox'),  # a wrapper around qd
    words('python3', '-m', 'quarterdeck.key_launch', '--', 'python3', './qd', 'status'),  # a known launcher of qd
    words('python3', 'script.py', 'inbox'),  # an inbox word outside its classified place
    words('python3', '/s/ship/runtime/bin/qd', 'post', 'report', 'inbox'),  # an inbox word past another verb
    words('python3', '/s/ship/runtime/bin/qd', 'inbox', 'inbox'),  # a second inbox word where the seat stands
])
def test_a_command_line_that_cannot_be_told_holds(arguments):
    assert earlier_launches.target(arguments) is None


@pytest.fixture
def ship(tmp_path, monkeypatch):
    runtime = tmp_path / 'ship' / 'runtime'
    seats = {NAME: (3456, '733'), 'ward': (4456, '833')}
    for name, (pid, start) in seats.items():
        trusted = trusted_files.path(runtime, name, trusted_files.LAUNCH)
        trusted.parent.mkdir(parents=True, exist_ok=True)
        trusted.write_text(json.dumps(dict(pid=pid, start=start, at=stamp(-5))))
    label, other = (runtime.parent, NAME), (runtime.parent, 'ward')
    table = {3456: (3456, '733', 1, label, False), 300: (300, '301', 3456, label, False),
             197: (197, '732', 300, label, (None, None)),
             4456: (4456, '833', 1, other, False), 400: (400, '401', 4456, other, False),
             297: (297, '832', 400, other, (runtime.parent, 'ward')),
             500: (500, '501', 1, earlier_launches.UNREADABLE, False),  # an agent outside the tree
             501: (501, '502', 1, (runtime.parent, earlier_launches.SHIP_ONLY), False),  # the ship's own service
             502: (502, '503', 1, earlier_launches.NONE, False)}  # a person's program
    monkeypatch.setattr(earlier_launches, '_table', lambda: dict(table))
    return SimpleNamespace(runtime=runtime, table=table, label=label, other=other)


def read(ship, registered=(197, '732')):
    return earlier_launches.census(ship.runtime, NAME, (3456, '733'), registered)


def test_the_registered_watch_alone_and_every_other_watch_in_its_own_tree_is_proved(ship):
    found = read(ship)
    assert {(pid, seat) for pid, _, _, seat, _ in found} == {(197, NAME), (297, 'ward')}
    assert next(chain for pid, *_, chain in found if pid == 197) == ((197, '732'), (300, '301'), (3456, '733'))


@pytest.mark.parametrize('case', [
    'no-registered-watch-found', 'registered-not-a-watch', 'second-own-watch', 'own-watch-unregistered',
    'other-watch-outside-its-tree', 'other-watch-of-another-target', 'watch-with-no-label', 'watch-with-ship-label',
    'watch-with-unreadable-label', 'partial-label-anywhere', 'command-line-unknown-anywhere',
    'unreadable-inside-the-tree', 'program-not-labelled', 'program-of-another-start', 'other-launch-unreadable',
    'other-program-unreadable', 'other-program-unlabelled', 'other-program-of-another-seat', 'other-program-gone',
])
def test_every_doubt_in_the_census_holds(ship, case):
    table, label = ship.table, ship.label
    registered = (197, '732')
    if case == 'no-registered-watch-found':
        del table[197]
    elif case == 'registered-not-a-watch':
        table[197] = (197, '732', 300, label, False)
    elif case == 'second-own-watch':
        table[198] = (198, '799', 300, label, (None, None))
    elif case == 'own-watch-unregistered':
        registered = None
    elif case == 'other-watch-outside-its-tree':
        table[297] = (297, '832', 1, ship.other, (None, None))
    elif case == 'other-watch-of-another-target':
        table[297] = (297, '832', 400, ship.other, (None, NAME))
    elif case == 'watch-with-no-label':
        table[600] = (600, '601', 300, earlier_launches.NONE, (None, None))
    elif case == 'watch-with-ship-label':
        table[600] = (600, '601', 1, (ship.runtime.parent, earlier_launches.SHIP_ONLY), (None, None))
    elif case == 'watch-with-unreadable-label':
        table[600] = (600, '601', 1, earlier_launches.UNREADABLE, (None, None))
    elif case == 'partial-label-anywhere':
        table[600] = (600, '601', 1, earlier_launches.PARTIAL, False)
    elif case == 'command-line-unknown-anywhere':
        table[600] = (600, '601', 1, earlier_launches.NONE, None)
    elif case == 'unreadable-inside-the-tree':
        table[600] = (600, '601', 300, earlier_launches.UNREADABLE, False)
    elif case == 'program-not-labelled':
        table[3456] = (3456, '733', 1, earlier_launches.NONE, False)
    elif case == 'program-of-another-start':
        table[3456] = (3456, '999', 1, label, False)
    elif case == 'other-program-unreadable':
        table[4456] = (4456, '833', 1, earlier_launches.UNREADABLE, False)
    elif case == 'other-program-unlabelled':
        table[4456] = (4456, '833', 1, earlier_launches.NONE, False)
    elif case == 'other-program-of-another-seat':
        table[4456] = (4456, '833', 1, (ship.runtime.parent, 'ward-two'), False)
    elif case == 'other-program-gone':
        del table[4456]
    else:
        trusted_files.path(ship.runtime, 'ward', trusted_files.LAUNCH).write_text('{')
    assert read(ship, registered) is None


def test_a_seat_with_no_registration_and_no_watch_is_proved(ship):
    del ship.table[197]
    assert read(ship, None) is not None


@pytest.fixture
def seat(ship, monkeypatch):
    record = ship.runtime / 'seats' / NAME / 'home' / 'projects' / 'w' / 'session.jsonl'
    trusted = trusted_files.folder(ship.runtime, NAME)
    launched = SimpleNamespace(at=stamp(-5), pid=3456, start='733')
    alive = {(3456, '733')}
    monkeypatch.setattr(seat_module, 'process_alive', lambda pid, start: (pid, str(start)) in alive)

    def write(lines, teardown=2, ended=stamp(-30)):
        (trusted / trusted_files.LAUNCHES).write_text(''.join(json.dumps(dict(at=at, record=joined)) + '\n'
                                                              for at, joined in lines))
        if teardown is None:
            (trusted / trusted_files.ENDED_LAUNCH).unlink(missing_ok=True)  # no teardown record at all
            return
        (trusted / trusted_files.ENDED_LAUNCH).write_text(json.dumps(dict(format=teardown, launch=ended, pid=4321,
                                                                          start='4322')) + '\n')
    return SimpleNamespace(ship=SimpleNamespace(runtime=ship.runtime), name=NAME, record=lambda: record,
                           launched=launched, write=write, record_path=str(record), alive=alive)


def proved(seat):
    return earlier_launches.proved(seat, seat.launched, (197, '732'))


def test_the_order_of_launches_gives_each_earlier_window_of_this_record(seat):
    record = seat.record_path
    seat.write([(stamp(-90), '/other/record.jsonl'), (stamp(-60), record), (stamp(-30), record), (stamp(-5), record)])
    proof = proved(seat)
    assert proof.windows == ((AT + timedelta(seconds=-60), AT + timedelta(seconds=-30)),
                             (AT + timedelta(seconds=-30), AT + timedelta(seconds=-5)))
    assert proof.ended == (AT + timedelta(seconds=-30), AT + timedelta(seconds=-5))


def test_the_launch_before_on_another_record_names_no_window_for_an_exit(seat):
    record = seat.record_path
    seat.write([(stamp(-60), record), (stamp(-30), '/other/record.jsonl'), (stamp(-5), record)])
    proof = proved(seat)
    assert proof.windows == ((AT + timedelta(seconds=-60), AT + timedelta(seconds=-30)),) and proof.ended is None


@pytest.mark.parametrize('case', ['not-increasing', 'same-time', 'current-not-latest', 'current-on-another-record',
                                  'teardown-format-1', 'teardown-of-another-launch', 'teardown-program-alive',
                                  'program-gone', 'census-changes', 'no-start'])
def test_every_unproved_order_or_end_holds(seat, monkeypatch, case):
    record = seat.record_path
    lines = [(stamp(-60), record), (stamp(-30), record), (stamp(-5), record)]
    options = {}
    if case == 'not-increasing':
        lines = [lines[1], lines[0], lines[2]]
    elif case == 'same-time':
        lines = [lines[0], (stamp(-60), record), lines[2]]
    elif case == 'current-not-latest':
        lines.append((stamp(-1), record))
    elif case == 'current-on-another-record':
        lines[-1] = (stamp(-5), '/other/record.jsonl')
    elif case == 'teardown-format-1':
        options['teardown'] = 1
    elif case == 'teardown-of-another-launch':
        options['ended'] = stamp(-60)
    elif case == 'teardown-program-alive':
        seat.alive.add((4321, '4322'))
    elif case == 'program-gone':
        seat.alive.clear()
    elif case == 'census-changes':
        readings = iter([frozenset({1}), frozenset({2})])
        monkeypatch.setattr(earlier_launches, 'census', lambda *_: next(readings))
    else:
        seat.launched.start = None
    seat.write(lines, **options)
    assert proved(seat) is None


# -- a machine restart as the end of the launch before (ended_by_boot) --------------------------------------------

BOOT = AT + timedelta(seconds=-20)  # the current boot's start: between the launch before (-120) and the current (-5)


def booted(seat, monkeypatch, *, boot=BOOT, rows=7, teardown=None, ended=stamp(-120), before=-120):
    """The launch before at BEFORE, on this record, the current launch at -5 after the boot, and the current launch's
    own prefix proved as the restart's cut (handoff_prefix.restart_cut stood in by ROWS: its own checks are
    test_handoff_prefix's)."""
    record = seat.record_path
    seat.write([(stamp(-300), record), (stamp(before), record), (stamp(-5), record)], teardown=teardown, ended=ended)
    boots = boot if callable(boot) else (lambda: boot)
    monkeypatch.setattr(earlier_launches, 'boot_time', boots)
    asked = []

    def restart_cut(seat_, launched, path, start):
        asked.append((seat_, launched, str(path), start))
        if isinstance(rows, Exception):
            raise rows
        return rows

    monkeypatch.setattr(handoff_prefix, 'restart_cut', restart_cut)
    return asked


@pytest.mark.parametrize('teardown', [None, 'another launch', 'format 1'])
def test_a_restart_proves_the_launch_before_ended_where_no_teardown_names_it(seat, monkeypatch, teardown):
    options = {None: {}, 'another launch': dict(teardown=2, ended=stamp(-300)), 'format 1': dict(teardown=1)}[teardown]
    asked = booted(seat, monkeypatch, **options)
    proof = proved(seat)
    assert proof.ended == (AT + timedelta(seconds=-120), BOOT)  # its window ends at the boot
    assert proof.windows == ((AT + timedelta(seconds=-300), AT + timedelta(seconds=-120)),
                             (AT + timedelta(seconds=-120), AT + timedelta(seconds=-5)))
    current = AT + timedelta(seconds=-5)  # the tail is dated from the current launch's own journal start
    assert asked and all(entry == (seat, seat.launched, seat.record_path, current) for entry in asked)


def test_the_strengthened_teardown_still_decides_where_it_names_the_launch_before(seat, monkeypatch):
    asked = booted(seat, monkeypatch, teardown=2, ended=stamp(-120))
    assert proved(seat).ended == (AT + timedelta(seconds=-120), AT + timedelta(seconds=-5))
    assert asked == []
    seat.alive.add((4321, '4322'))  # the teardown's program still runs: no restart stands in for it
    assert proved(seat) is None


@pytest.mark.parametrize('case', ['no boot time', 'inside the margin', 'at the margin', 'current at the boot',
                                  'current before the boot', 'no prefix', 'prefix unreadable', 'another record',
                                  'boot changes', 'not the latest'])
def test_every_unproved_part_of_the_restart_holds(seat, monkeypatch, case):
    options, record = {}, seat.record_path
    if case == 'no boot time':
        options['boot'] = None
    elif case == 'inside the margin':
        options['before'] = -70  # 50 s before the boot
    elif case == 'at the margin':
        options['before'] = -80  # exactly 60 s before the boot: not strictly more
    elif case == 'current at the boot':
        options['boot'] = AT + timedelta(seconds=-5)
    elif case == 'current before the boot':
        options['boot'] = AT + timedelta(seconds=-1)
    elif case == 'no prefix':
        options['rows'] = 0
    elif case == 'prefix unreadable':
        options['rows'] = ValueError('changing launch prefix')
    elif case == 'boot changes':
        readings = iter([BOOT, BOOT + timedelta(seconds=1)] * 4)
        options['boot'] = lambda: next(readings)
    booted(seat, monkeypatch, **options)
    if case == 'another record':
        seat.write([(stamp(-300), record), (stamp(-120), '/other/record.jsonl'), (stamp(-5), record)], teardown=None)
    elif case == 'not the latest':
        seat.write([(stamp(-300), record), (stamp(-120), record), (stamp(-5), record), (stamp(-1), record)],
                   teardown=None)
    assert proved(seat) is None


def test_the_restart_is_read_again_after_the_census(seat, monkeypatch):
    calls = []
    booted(seat, monkeypatch)
    original = earlier_launches.ended_by_boot

    def second_differs(*args):
        calls.append(1)
        found = original(*args)
        return found if len(calls) == 1 else (found[0], found[1] + timedelta(seconds=1))

    monkeypatch.setattr(earlier_launches, 'ended_by_boot', second_differs)
    assert proved(seat) is None and len(calls) == 2


def test_the_boot_time_is_the_kernels_own_line_exactly_once(monkeypatch):
    def reads(text):
        monkeypatch.setattr(earlier_launches, 'open', lambda *args, **kwargs: io.BytesIO(text), raising=False)
        return earlier_launches.boot_time()

    assert reads(b'cpu 1 2 3\nbtime 2000000000\nprocesses 7\n') == datetime.fromtimestamp(2000000000, timezone.utc)
    for broken in (b'cpu 1\n', b'btime 1\nbtime 2\n', b'btime x\n', b'btime 1 2\n', b'\xff'):
        assert reads(broken) is None


def test_watch_calls_are_set_aside_only_inside_exactly_one_earlier_window():
    windows = ((AT, AT + timedelta(seconds=10)), (AT + timedelta(seconds=10), AT + timedelta(seconds=20)))
    proof = earlier_launches.Proof(windows, windows[1])
    entry = SimpleNamespace
    inventory = (entry(call='one', called_at=AT + timedelta(seconds=5)), entry(call='two', called_at=None),
                 entry(call=None, called_at=AT + timedelta(seconds=6)),
                 entry(call='now', called_at=AT + timedelta(seconds=25)))
    assert earlier_launches.calls_set_aside(inventory, proof) == {'one'}
    assert earlier_launches.calls_set_aside(inventory, earlier_launches.Proof((), None)) == frozenset()
    assert earlier_launches.calls_set_aside(None, proof) == frozenset()


# The keys as a real launch carries them: the window qd opens, an ordinary child, and a bare watch.

def test_the_launched_window_carries_both_seat_keys(tmp_path, monkeypatch):
    folder = tmp_path / 'ship'
    (folder / 'runtime').mkdir(parents=True)
    opened = []
    tmux = SimpleNamespace(ship=False, has_session=lambda title: True,
                           session_environment=lambda title, key: str(folder),
                           new_window=lambda title, display, cwd, argv, env, **_: opened.append(env) or 'pane')
    stub = SimpleNamespace(name=NAME, tmux=tmux, session=SimpleNamespace(title='crew', human=False, window_size=None),
                           ship=SimpleNamespace(folder=folder, runtime=folder / 'runtime', cwd_of=lambda spec: tmp_path),
                           spec=SimpleNamespace(display=NAME, temporary=False), harness=SimpleNamespace(synthetic=True),
                           _launch_words=lambda argv, env, path: ['true'])
    monkeypatch.setattr(disposable_lease, 'require_armed', lambda *_: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *_: None)
    monkeypatch.setattr(seat_module, 'prepare_program_path', lambda *_args, **_kwargs: None)
    assert Seat._open_window(stub, ['program'], {'PATH': '/bin', 'QD_SEAT': 'other'}, '/bin') == 'pane'
    [env] = opened
    assert (env['QD_SHIP'], env['QD_SEAT']) == (str(folder), NAME)


def child(argv, env, **options):
    return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


def ended(*processes):
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait()


def keys_of(pid):
    with open(f'/proc/{pid}/environ', 'rb') as stream:
        return earlier_launches.keys(stream)


def program_identity(path):
    found = os.stat(path)
    return found.st_dev, found.st_ino


def exec_into(pid, path, bound=10.0):
    """Whether PID runs PATH, by the exact device and inode /proc/<pid>/exe resolves to, within BOUND seconds: the
    test asserts only once the exec has happened, and the bound only ends a wait that failed."""
    wanted, deadline = program_identity(path), time.monotonic() + bound
    while time.monotonic() < deadline:
        try:
            if program_identity(f'/proc/{pid}/exe') == wanted:
                return True
        except OSError:
            pass
        time.sleep(.01)
    return False


def test_an_ordinary_child_inherits_both_keys_from_the_launched_program(tmp_path):
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'QD_SHIP': str(tmp_path), 'QD_SEAT': NAME}
    sleep = shutil.which('sleep', path=env['PATH'])
    program = child(['sh', '-c', 'sleep 30 & echo $!; wait'], env, stdout=subprocess.PIPE, text=True)
    try:
        grandchild = int(program.stdout.readline())
        assert exec_into(grandchild, sleep), 'the grandchild never ran sleep within the bound'
        assert keys_of(program.pid) == keys_of(grandchild) == (tmp_path, NAME)
    finally:
        ended(program)
        subprocess.run(['kill', str(grandchild)], check=False)


def test_a_bare_watch_carries_both_keys_and_reads_as_a_watch(tmp_path):
    entry = tmp_path / 'runtime' / 'bin' / 'qd'
    entry.parent.mkdir(parents=True)
    entry.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(30)\n')
    entry.chmod(0o755)
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'QD_SHIP': str(tmp_path), 'QD_SEAT': NAME}
    watch = child([str(entry), 'inbox', '--wait'], env, stdout=subprocess.DEVNULL)
    try:
        directory = Path('/proc') / str(watch.pid)
        deadline = time.monotonic() + 10
        while b'inbox' not in (directory / 'cmdline').read_bytes() and time.monotonic() < deadline:
            time.sleep(.01)
        pid, _, _, label, target = earlier_launches._read(directory, os.getuid())
        assert (pid, label, target) == (watch.pid, (tmp_path, NAME), (None, None))
    finally:
        ended(watch)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A generated process folder in /proc's form, read by the census's own reader: this seat's program and its
    registered watch, each running a program file of its own."""
    runtime = tmp_path / 'ship' / 'runtime'
    trusted = trusted_files.path(runtime, NAME, trusted_files.LAUNCH)
    trusted.parent.mkdir(parents=True)
    trusted.write_text(json.dumps(dict(pid=3456, start='733', at=stamp(-5))))
    proc, programs = tmp_path / 'proc', tmp_path / 'programs'
    programs.mkdir()
    labels = (b'PATH=/bin', b'QD_SHIP=' + os.fsencode(runtime.parent), f'QD_SEAT={NAME}'.encode())
    watch = b'/usr/bin/python3\0' + os.fsencode(runtime / 'bin' / 'qd') + b'\0inbox\0--wait\0'

    def process(pid, start, parent, environment, arguments, program, *, state='S', uid=None):
        directory = proc / str(pid)
        directory.mkdir(parents=True)
        uid = os.getuid() if uid is None else uid
        (directory / 'status').write_text(f'Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n')
        fields = [state, str(parent), str(parent), str(parent)] + ['0'] * 15 + [start] + ['0'] * 5
        (directory / 'stat').write_text(f'{pid} (x) ' + ' '.join(fields) + '\n')
        (directory / 'environ').write_bytes(b''.join(entry + b'\0' for entry in environment))
        (directory / 'cmdline').write_bytes(arguments)
        (programs / program).write_bytes(program.encode())
        (directory / 'exe').symlink_to(programs / program)
        return directory

    process(3456, '733', 1, labels, b'program\0', 'program')
    process(197, '732', 3456, labels, watch, 'python')
    monkeypatch.setattr(earlier_launches.inventory_processes, 'PROC', proc)
    return SimpleNamespace(runtime=runtime, process=process, labels=labels, watch=watch, programs=programs)


def census_of(folder):
    return earlier_launches.census(folder.runtime, NAME, (3456, '733'), (197, '732'))


def test_the_generated_folder_alone_is_proved(folder):
    assert {(pid, seat) for pid, _, _, seat, _ in census_of(folder)} == {(197, NAME)}


def test_the_persistent_accounting_worker_leaves_the_census_proved(folder):
    """The service's accounting worker waits between jobs as a same-user Python -m of the package, with the seat keys
    taken out of its environment: a known non-watch module, it reads as no watch, and the census stands with it."""
    folder.process(812, '900', 1, (b'PATH=/bin',), ACCOUNTING_WORKER, 'worker')
    assert {(pid, seat) for pid, _, _, seat, _ in census_of(folder)} == {(197, NAME)}


def test_a_test_run_s_fake_program_leaves_the_census_proved(folder):
    """A builder run's seat on the package's fake program, labelled with its own test ship and seat and outside this
    seat's tree: a known non-watch module, it reads as no watch, and the census stands with it."""
    folder.process(814, '902', 1, (b'PATH=/bin', b'QD_SHIP=/t/ship', b'QD_SEAT=quill'), FAKE_PROGRAM, 'fake')
    assert {(pid, seat) for pid, _, _, seat, _ in census_of(folder)} == {(197, NAME)}


@pytest.mark.parametrize('arguments', [
    words('/usr/bin/python3', './qd', 'inbox', '--wait'),
    words('/usr/bin/python3', '-X', 'dev', '/s/ship/runtime/bin/qd', 'inbox'),
    words('/usr/bin/python3', '-m', 'quarterdeck.unlisted'),
])
def test_a_python_line_that_may_be_a_watch_holds_the_census_anywhere(folder, arguments):
    """Outside every seat's tree and with no label, a Python command line that may be a watch and cannot be
    classified whole holds the census: a second watch it cannot see would otherwise pass."""
    folder.process(813, '901', 1, (b'PATH=/bin',), arguments, 'other')
    assert census_of(folder) is None


def test_an_empty_environment_inside_the_tree_voids_the_census(folder):
    """A second watch of this seat caught inside its exec: its environment reads zero bytes and its command line is
    still the shell's. Read as no labels it would pass as an ordinary child; it is unreadable, and inside this seat's
    tree that voids the census."""
    directory = folder.process(198, '799', 3456, (), b'sh\0-c\0qd inbox --wait\0', 'shell')
    assert earlier_launches._read(directory, os.getuid())[3] == earlier_launches.UNREADABLE
    assert census_of(folder) is None


def test_an_exec_between_the_reads_voids_the_census(folder, monkeypatch):
    """The ids stay through an exec; the program does not. A process whose program changes between the readings
    before and after its environment and command line is a changed process, and the census holds. The stand-in execs
    during every read of that environment, into whichever program it does not run, so each independent reading (this
    one and the census's own) crosses an exec."""
    directory = folder.process(198, '799', 3456, folder.labels, b'sh\0-c\0sleep 30\0', 'shell')
    (folder.programs / 'sleep').write_bytes(b'sleep')
    original = earlier_launches.keys

    def exec_while_read(stream):
        if os.fspath(stream.name) == os.fspath(directory / 'environ'):
            link = directory / 'exe'
            into = 'shell' if Path(os.readlink(link)).name == 'sleep' else 'sleep'
            link.unlink()
            link.symlink_to(folder.programs / into)
        return original(stream)
    monkeypatch.setattr(earlier_launches, 'keys', exec_while_read)
    with pytest.raises(ValueError):
        earlier_launches._read(directory, os.getuid())
    assert census_of(folder) is None


def test_a_program_that_will_not_show_leaves_the_labels_unreadable(folder):
    """Where /proc/<pid>/exe cannot be resolved, an exec between the reads cannot be excluded: the labels read as
    unreadable, which inside this seat's tree voids the census, and outside it holds only a watch."""
    directory = folder.process(198, '799', 3456, folder.labels, b'sh\0-c\0sleep 30\0', 'shell')
    (folder.programs / 'shell').unlink()  # the link resolves to nothing while the process stands
    assert earlier_launches._read(directory, os.getuid())[3] == earlier_launches.UNREADABLE
    assert census_of(folder) is None
    outside = folder.process(199, '800', 1, folder.labels, b'agent\0', 'agent')
    (folder.programs / 'agent').unlink()
    (directory / 'exe').unlink()
    (directory / 'exe').symlink_to(folder.programs / 'program')
    assert earlier_launches._read(outside, os.getuid())[3] == earlier_launches.UNREADABLE
    assert census_of(folder) is not None


def test_a_program_that_shows_only_after_the_reads_is_a_changed_process(folder, monkeypatch):
    directory = folder.process(198, '799', 3456, folder.labels, b'sh\0-c\0sleep 30\0', 'shell')
    (folder.programs / 'shell').unlink()
    original = earlier_launches.keys

    def appears_while_read(stream):
        if os.fspath(stream.name) == os.fspath(directory / 'environ'):
            (folder.programs / 'shell').write_bytes(b'shell')
        return original(stream)
    monkeypatch.setattr(earlier_launches, 'keys', appears_while_read)
    with pytest.raises(ValueError):
        earlier_launches._read(directory, os.getuid())


def test_a_live_process_showing_no_arguments_holds_the_census_anywhere(folder):
    """Outside this seat's tree, with its program steady across the reads: a live process of this user whose command
    line reads zero bytes cannot be shown to run no watch, so the census holds. The same process with a readable
    command line that is no watch is the control, and proves."""
    control = folder.process(600, '601', 1, (b'PATH=/bin',), b'agent\0--serve\0', 'agent')
    assert earlier_launches._read(control, os.getuid())[4] is False
    assert census_of(folder) is not None
    (control / 'cmdline').write_bytes(b'')
    read = earlier_launches._read(control, os.getuid())
    assert read[4] is None and read[3] == earlier_launches.NONE  # its environment reads, its target cannot be told
    assert census_of(folder) is None


@pytest.mark.parametrize('kind', ['exited', 'another-user'])
def test_an_exited_or_another_user_s_process_with_no_arguments_is_still_passed_over(folder, kind):
    """The filters before the reads are kept: an exited process, or one whose ids are not this user's, is not read at
    all, so its empty command line holds nothing."""
    options = dict(state='Z') if kind == 'exited' else dict(uid=os.getuid() + 1)
    directory = folder.process(600, '601', 1, (), b'', 'gone', **options)
    assert earlier_launches._read(directory, os.getuid()) is None
    assert census_of(folder) is not None

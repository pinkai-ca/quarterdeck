"""``run --builder-checks SITE``: each refusal, each boundary and the pass, on invented slots, a fake /proc, a fake
ship runtime and invented capacity. Nothing reads the machine's own slots, processes, ship or disks."""
import fcntl
import hashlib
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from tests.conftest import git
from tests.testrunner import builder_checks as checks, cli, layout, run
from tests.testrunner.layout import Refused
from .test_run_slots_ordinary import root_at
from .test_testrun_slot_probe import setup_run  # noqa: F401 - the shared fixture

GIB = 1024 ** 3
TIP = 'a' * 40
REAL_GIT = checks.gitops.git  # the fixture's machine fakes git; the copy tests put a real one back
OWNERS = {101: {'boot': 'b', 'start': '11', 'pidns': [1, 1]}, 102: {'boot': 'b', 'start': '12', 'pidns': [1, 1]},
          103: {'boot': 'b', 'start': '13', 'pidns': [1, 1]}}


def note(pid, *, seat='builder', lane='targets', run='20261229-150000-abcd', start=None, admitted=None):
    data = {'verb': 'run', 'run': run, 'change': 'c', 'seat': seat, 'lane': lane, 'pid': pid}
    if admitted is not None:
        data['admitted'] = admitted
    if run is not None:
        data['owner'] = {'boot': 'b', 'start': start or (OWNERS[pid]['start'] if pid in OWNERS else '0'),
                         'pidns': [1, 1]}
    return data


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A quiet machine: a passing site and readings, one own slot, the others free. Tests change one fact each."""
    proc = tmp_path / 'proc'
    (proc / 'pressure').mkdir(parents=True)
    (proc / 'meminfo').write_text(f'MemTotal: {128 * GIB // 1024} kB\nMemAvailable: {40 * GIB // 1024} kB\n')
    write_pressure(proc, 0.1, 0.2)
    (proc / '77').mkdir()
    (proc / '77/comm').write_text('python3\n')
    monkeypatch.setattr(checks, 'PROC', proc)
    runtime = tmp_path / 'runtime'
    (runtime / 'log').mkdir(parents=True)
    (runtime / 'locks').mkdir()
    (runtime / 'installed.json').write_text(json.dumps({'commit': TIP, 'pending': None}))
    (runtime / 'log/service.jsonl').write_text('{"event": "start", "at": "t1"}\n{"event": "pass"}\n'
                                               '{"event": "accounting-caught-up", "at": "t2"}\n{"event": "pass"}\n')
    ledger(runtime, 0)
    project = tmp_path / 'project'
    project.mkdir()
    monkeypatch.setattr(checks.gitops, 'git', lambda cwd, *args, **kw: TIP + '\n')
    free = {'bytes': 100 * GIB}
    monkeypatch.setattr(checks, 'free_bytes', lambda path: free['bytes'])
    root = root_at(tmp_path / 'root')
    slot = layout.Slot(root)
    slot.acquire({'verb': 'run', 'run': None, 'seat': 'me', 'lane': 'targets'})
    keys = [(os.fstat(fd).st_dev, os.fstat(fd).st_ino) for fd in slot.fds]
    table, descriptors = set(), {}
    monkeypatch.setattr(layout, '_flock_files', lambda: {keys[i - 1] for i in table} | {keys[0]})
    monkeypatch.setattr(layout, '_owner_flock', lambda data, key: descriptors.get(data.get('pid'), False))
    monkeypatch.setattr(layout, '_slot_owner', lambda pid: OWNERS.get(pid))
    site = dict(ship_runtime=str(runtime), landing_window=str(tmp_path / 'landing.window'),
                comparison_lock=str(tmp_path / 'compare.lock'), signing_seats=['signer'],
                render_marker=str(tmp_path / 'card.granted'), render_processes=['blender'])
    state = SimpleNamespace(tmp=tmp_path, proc=proc, runtime=runtime, root=root, slot=slot, table=table, free=free,
                            site=site, descriptors=descriptors, target=SimpleNamespace(project=project))

    def peer(index, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        os.ftruncate(slot.fds[index - 1], 0)
        os.pwrite(slot.fds[index - 1], raw, 0)
    state.peer = peer
    yield state
    slot.release()
    os.close(root.fd)


def write_pressure(proc, avg10, avg60):
    (proc / 'pressure/memory').write_text(f'some avg10={avg10} avg60={avg60} avg300=0.10 total=1\n'
                                          'full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n')


def ledger(runtime, value, *, table=True, row=True):
    path = runtime / 'ledger.sqlite'
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    if table:
        db.execute('CREATE TABLE accounting_progress (singleton INTEGER PRIMARY KEY CHECK(singleton=1), '
                   'epoch TEXT NOT NULL, pending INTEGER NOT NULL)')
        if row:
            db.execute('INSERT INTO accounting_progress VALUES (1, ?, ?)', ('e', value))
    db.commit()
    db.close()


def failing(machine):
    return {name: why for name, why in checks.evaluate(machine.site, machine.slot, machine.target) if why}


def holding(path):
    """Another open file description holding an exclusive flock on path, as an install or comparison does."""
    path.write_text('')
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_quiet_machine_passes_every_check_in_order(machine):
    results = checks.evaluate(machine.site, machine.slot, machine.target)
    assert [name for name, _ in results] == list(checks.CHECKS)
    assert all(why is None for _, why in results)
    checks.admit(machine.site, machine.slot, machine.target)


def test_a_refusal_names_each_failing_check_in_fixed_words(machine):
    (machine.tmp / 'landing.window').write_text(str(machine.tmp))
    (machine.proc / 'meminfo').write_text(f'MemAvailable: {10 * GIB // 1024} kB\n')
    with pytest.raises(Refused) as refused:
        checks.admit(machine.site, machine.slot, machine.target)
    assert str(refused.value) == ('builder checks: landing window: a landing window is open; '
                                  'memory: under 30 GiB available')


# -- sync and catch-up ------------------------------------------------------------------------------------------

@pytest.mark.parametrize('installed, words', [
    ({'commit': 'b' * 40, 'pending': None}, 'main is not installed'),
    ({'commit': TIP, 'pending': {'phase': 'copy'}}, 'an install is pending'),
])
def test_sync_refuses_an_unsynced_or_pending_install(machine, installed, words):
    (machine.runtime / 'installed.json').write_text(json.dumps(installed))
    assert failing(machine) == {'sync': words}


def test_sync_refuses_while_an_install_holds_its_lock_whatever_proc_locks_shows(machine):
    fd = holding(machine.runtime / 'locks/install.lock')  # the fixture's /proc/locks shows no line for it
    try:
        assert failing(machine) == {'sync': 'an install holds its lock'}
    finally:
        os.close(fd)
    assert failing(machine) == {}  # released, and the probe left no lock of its own behind
    probe = os.open(machine.runtime / 'locks/install.lock', os.O_RDONLY)
    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.close(probe)


@pytest.mark.parametrize('raw', ['{', json.dumps({'commit': TIP}), json.dumps([TIP])])
def test_an_unreadable_installed_record_or_one_without_its_pending_key_holds(machine, raw):
    (machine.runtime / 'installed.json').write_text(raw)
    assert failing(machine) == {'sync': 'cannot be read'}


PACKAGE = {'src/quarterdeck/__init__.py': 'x = 1\n', 'src/quarterdeck/harness/engine.py': 'y = 2\n',
           'src/quarterdeck/harness/__init__.py': '',  # an empty file is a blob like any other
           'src/quarterdeck/harness.py': 'z = 3\n',  # Path order puts harness/ first; string order would not
           'src/quarterdeck/harness/responses.ts': 'export {}\n', 'src/quarterdeck/harness/LICENSE-tool': 'terms\n'}
INSTANCE = 'c' * 32
GONE = object()


def commit_files(project, files):
    for name, text in files.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text)
    git(project, 'add', '-A')
    git(project, 'commit', '-qm', 'fixture')
    return git(project, 'rev-parse', 'HEAD')


def recorded_digest(package):
    digest = hashlib.sha256()
    for path in sorted(package.rglob('*.py')):
        digest.update(path.relative_to(package).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()


@pytest.fixture
def copy(machine, monkeypatch):
    """A real throwaway repository on main and an installed copy of its first commit, with Python's caches beside
    the package and a good recorded proof. The tests move main or change the copy."""
    project = machine.target.project
    monkeypatch.setattr(checks.gitops, 'git', REAL_GIT)
    git(project, 'init', '-q', '-b', 'main')
    base = commit_files(project, {**PACKAGE, 'src/other/__init__.py': '', 'tests/unit/test_x.py': 'pass\n'})
    venv = machine.runtime / 'venv'
    package = venv / 'lib/python3.14/site-packages/quarterdeck'
    for name, text in PACKAGE.items():
        (package / name.removeprefix('src/quarterdeck/')).parent.mkdir(parents=True, exist_ok=True)
        (package / name.removeprefix('src/quarterdeck/')).write_text(text)
    for cache in ('__pycache__', 'harness/__pycache__'):
        (package / cache).mkdir()
        (package / cache / 'engine.cpython-314.pyc').write_bytes(b'\0cache')
    state = SimpleNamespace(project=project, base=base, venv=venv, package=package)

    def install(commit=base, instance=INSTANCE, **changes):
        record = {'format': 1, 'pending': None, 'commit': commit, 'proof': 'good',
                  'current': {'commit': commit, 'ref': commit, 'at': '2000-01-01T00:00:00+00:00', 'instance': instance,
                              'proof': 'good', 'have_laws': True, 'package_digest': recorded_digest(package)}}
        for key, value in changes.items():
            target = record['current'] if key.startswith('current_') else record
            if value is GONE:
                del target[key.removeprefix('current_')]
            else:
                target[key.removeprefix('current_')] = value
        (machine.runtime / 'installed.json').write_text(json.dumps(record))
        (venv / '.quarterdeck-copy.json').write_text(json.dumps({'commit': commit, 'instance': instance}))
    state.install = install
    install()
    return state


def test_a_copy_behind_main_by_tests_alone_is_admitted_and_its_caches_are_not_files_of_it(machine, copy):
    assert failing(machine) == {}  # the exact tip, as before
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n', 'docs/note.md': 'n\n'})
    assert failing(machine) == {}


@pytest.mark.parametrize('name', ['src/quarterdeck/harness/engine.py', 'src/quarterdeck/harness/responses.ts',
                                  'src/other/__init__.py'])
def test_a_source_change_ahead_of_the_copy_refuses(machine, copy, name):
    commit_files(copy.project, {name: 'changed = 1\n'})
    assert failing(machine) == {'sync': 'main is not installed'}


def test_an_installed_commit_that_is_not_main_s_ancestor_or_not_a_commit_refuses(machine, copy):
    side = git(copy.project, 'commit-tree', copy.base + '^{tree}', '-p', copy.base, '-m', 'side')
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    copy.install(side)  # the same source, but main does not contain it
    assert failing(machine) == {'sync': 'main is not installed'}
    copy.install('d' * 40)
    assert failing(machine) == {'sync': 'main is not installed'}


@pytest.mark.parametrize('changes', [
    dict(format=GONE), dict(proof='failed'), dict(current=None), dict(current_commit='e' * 40),
    dict(current_proof=None), dict(current_instance='short'), dict(current_package_digest='f' * 63),
    dict(current_ref=''), dict(current_ref=GONE), dict(current_at='2000-01-01T00:00:00'), dict(current_at='soon'),
    dict(current_at=None), dict(current_have_laws='yes'), dict(current_have_laws=GONE),
])
def test_malformed_or_stale_proof_of_the_copy_refuses(machine, copy, changes):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    copy.install(**changes)
    assert failing(machine) == {'sync': 'main is not installed'}


@pytest.mark.parametrize('value', [True, 1.0, '1', None, 2])
def test_a_record_format_other_than_the_integer_one_cannot_be_read(machine, copy, value):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    copy.install(format=value)
    assert failing(machine) == {'sync': 'cannot be read'}


def test_an_abbreviated_or_sha256_commit_proves_nothing(machine, copy):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    copy.install(copy.base[:12])
    assert failing(machine) == {'sync': 'main is not installed'}
    copy.install('a' * 64)
    assert failing(machine) == {'sync': 'main is not installed'}


def test_a_copy_whose_marker_or_python_digest_disagrees_with_its_proof_refuses(machine, copy):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    (copy.venv / '.quarterdeck-copy.json').write_text(json.dumps({'commit': copy.base, 'instance': 'b' * 32}))
    assert failing(machine) == {'sync': 'the installed copy does not match its commit'}
    copy.install()
    (copy.package / 'harness/engine.py').write_text('y = 3\n')  # the recorded digest no longer holds
    assert failing(machine) == {'sync': 'the installed copy does not match its commit'}
    copy.install()  # a digest recorded over the drifted bytes still differs from the commit
    assert failing(machine) == {'sync': 'the installed copy does not match its commit'}


@pytest.mark.parametrize('drift', ['changed', 'extra', 'missing', 'link'])
def test_a_drifted_non_python_file_refuses_though_the_python_digest_holds(machine, copy, drift):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    ts = copy.package / 'harness/responses.ts'
    if drift == 'changed':
        ts.write_text('export const drifted = 1\n')
    elif drift == 'extra':
        (copy.package / 'harness/notes.txt').write_text('n\n')
    elif drift == 'missing':
        (copy.package / 'harness/LICENSE-tool').unlink()
    else:
        ts.unlink()
        ts.symlink_to(copy.project / 'src/quarterdeck/harness/responses.ts')
    assert recorded_digest(copy.package) == json.loads((machine.runtime / 'installed.json').read_text())[
        'current']['package_digest']
    assert failing(machine) == {'sync': 'the installed copy does not match its commit'}


@pytest.mark.parametrize('damage', ['no marker', 'no package', 'two packages', 'linked root', 'linked version',
                                    'linked site', 'linked package', 'linked marker'])
def test_a_copy_that_cannot_be_read_or_lies_behind_a_link_holds(machine, copy, damage, tmp_path):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    linked = {'linked root': copy.venv, 'linked version': copy.venv / 'lib/python3.14',
              'linked site': copy.venv / 'lib/python3.14/site-packages', 'linked package': copy.package,
              'linked marker': copy.venv / '.quarterdeck-copy.json'}
    if damage == 'no marker':
        (copy.venv / '.quarterdeck-copy.json').unlink()
    elif damage == 'no package':
        copy.package.rename(copy.package.with_name('elsewhere'))
    elif damage == 'two packages':
        (copy.venv / 'lib/python3.15/site-packages/quarterdeck').mkdir(parents=True)
    else:
        moved = tmp_path / 'moved'
        linked[damage].rename(moved)
        linked[damage].symlink_to(moved)  # the same bytes, reached through a link
    assert failing(machine) == {'sync': 'cannot be read'}


@pytest.mark.skipif(os.geteuid() == 0, reason='root lists any folder')
def test_a_folder_of_the_package_that_cannot_be_listed_holds(machine, copy):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    hidden = copy.package / 'harness/extra'
    hidden.mkdir()
    (hidden / 'unseen.py').write_text('w = 4\n')
    hidden.chmod(0)
    try:
        assert failing(machine) == {'sync': 'cannot be read'}
    finally:
        hidden.chmod(0o700)


@pytest.mark.parametrize('where', ['extra', 'in place'])
def test_a_python_name_that_is_not_a_regular_file_is_never_opened_and_refuses(machine, copy, where):
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    path = copy.package / ('harness/pipe.py' if where == 'extra' else 'harness/engine.py')
    path.unlink(missing_ok=True)
    os.mkfifo(path)  # opening it to read would wait for a writer
    assert failing(machine) == {'sync': 'the installed copy does not match its commit'}


def test_the_whole_package_is_compared_in_a_fixed_number_of_git_calls(machine, copy, monkeypatch):
    calls = []
    real_run = checks.gitops.subprocess.run
    monkeypatch.setattr(checks.gitops.subprocess, 'run', lambda *a, **kw: calls.append(a) or real_run(*a, **kw))

    def counted():
        calls.clear()
        assert failing(machine) == {}
        return len(calls)
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert True\n'})
    few = counted()
    many = {f'src/quarterdeck/more/m{index}.py': f'v = {index}\n' for index in range(30)}
    git(copy.project, 'checkout', '-q', copy.base)
    added = commit_files(copy.project, many)
    git(copy.project, 'branch', '-f', 'main', added)
    git(copy.project, 'checkout', '-q', 'main')
    for name, text in many.items():
        (copy.package / name.removeprefix('src/quarterdeck/')).parent.mkdir(exist_ok=True)
        (copy.package / name.removeprefix('src/quarterdeck/')).write_text(text)
    copy.install(added)
    commit_files(copy.project, {'tests/unit/test_x.py': 'assert 1\n'})
    assert counted() == few


@pytest.mark.parametrize('form', ['pipe', 'folder', 'oversized', 'not utf-8'])
def test_an_installed_record_that_is_not_a_small_regular_utf8_file_holds_without_waiting(machine, form):
    record = machine.runtime / 'installed.json'
    whole = json.dumps({'commit': TIP, 'pending': None})
    record.unlink()
    if form == 'pipe':
        os.mkfifo(record)  # reading it whole would wait for a writer
    elif form == 'folder':
        record.mkdir()
    elif form == 'oversized':
        record.write_text(whole + ' ' * (checks.RECORD_LIMIT + 1 - len(whole)))
    else:
        record.write_bytes(whole.encode()[:-1] + b' \xff}')
    assert failing(machine) == {'sync': 'cannot be read'}


def test_an_installed_record_of_exactly_the_limit_is_read(machine):
    whole = json.dumps({'commit': TIP, 'pending': None})
    (machine.runtime / 'installed.json').write_text(whole + ' ' * (checks.RECORD_LIMIT - len(whole)))
    assert failing(machine) == {}


def test_catch_up_refuses_after_a_start_with_no_catch_up_line(machine):
    with (machine.runtime / 'log/service.jsonl').open('a') as log:
        log.write('{"event": "start", "at": "t3"}\n{"event": "pass"}\n')
    assert failing(machine) == {'catch-up': 'accounting has not caught up since the service started'}


START = dict(event='start')
CAUGHT = dict(event='accounting-caught-up')


def job_start(job, scope=None):
    return dict(event='accounting-job-start', job=job, scope=scope)


def job_end(job, pending=False):
    return dict(event='accounting-job-end', job=job, pending=pending)


def abandoned(job):
    return dict(event='accounting-job-reset', job=job, seats=[], reason='full-scan-due')


def retry(job):
    return dict(event='accounting-job-reset', job=job, seats=['one'])


def service_log(machine, *rows):
    (machine.runtime / 'log/service.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))


@pytest.mark.parametrize('rows', [
    (CAUGHT,),
    (job_start(1), job_end(1)),
    (job_start(1), job_end(1, True), job_start(2, ['one']), dict(event='pass'), job_end(2)),
    (job_start(1), CAUGHT),
    (job_start(1), job_end(1), job_start(1), job_end(1)),
    (job_start(5, ['one']), abandoned(5), job_start(6), job_end(6), CAUGHT),
    (job_start(5), dict(event='accounting-job-end', job=5, error='failed'), job_start(6), job_end(6)),
    (job_start(1), retry(1), job_end(1, True), job_start(2, ['one']), job_end(2)),
    (job_start(1), job_end(1), job_start(2, ['one']), abandoned(2), job_start(3, ['two']), job_end(3)),
    (CAUGHT, job_start(2, ['one']), abandoned(2), job_start(3, ['two']), job_end(3)),
])
def test_catch_up_line_or_completed_accounting_needs_a_clear_ledger(machine, monkeypatch, rows):
    monkeypatch.setattr(checks, 'LOG_CHUNK', 7)
    service_log(machine, START, *rows)
    assert failing(machine) == {}
    ledger(machine.runtime, 1)
    assert failing(machine) == {'catch-up': 'the ledger shows a catch-up pending'}


@pytest.mark.parametrize('proof', [(CAUGHT,), (job_start(1), job_end(1))])
def test_a_complete_proof_never_requests_an_older_event(machine, monkeypatch, proof):
    def events(path):
        yield from reversed(proof)
        pytest.fail('read past the proof')

    monkeypatch.setattr(checks, '_service_events', events)
    assert failing(machine) == {}


@pytest.mark.parametrize('proof', [(CAUGHT,), (job_start(1), job_end(1))])
@pytest.mark.parametrize('older', [b'\xff\n', b'x' * 512 + b'\n'])
def test_bad_lines_only_hold_on_the_newer_side_of_the_proof(machine, monkeypatch, proof, older):
    path = machine.runtime / 'log/service.jsonl'
    service_log(machine, *proof)
    rows = path.read_bytes()
    monkeypatch.setattr(checks, 'LOG_LINE_LIMIT', 80)
    # Leave more than the limit of the older line at the front of the block containing the complete proof.
    monkeypatch.setattr(checks, 'LOG_CHUNK', len(rows) + 100)
    path.write_bytes(older + rows)
    assert failing(machine) == {}
    path.write_bytes(rows + older)
    assert failing(machine) == {'catch-up': 'cannot be read'}


@pytest.mark.parametrize('rows, reason', [
    ((job_start(1),), 'an accounting job has no end'),
    ((CAUGHT, job_start(1, ['one'])), 'an accounting job has no end'),
    ((CAUGHT, job_end(1)), 'an accounting job end has no matching start'),
    ((job_start(1), job_end(1), job_start(2)), 'an accounting job has no end'),
    ((job_start(1), job_start(2, ['one']), job_end(2)), 'an accounting job has no end'),
    ((job_start(1, []), job_end(1)), 'no full accounting job has ended since the service started'),
    ((job_start(1), job_end(1), START, job_start(1, ['one']), job_end(1)),
     'no full accounting job has ended since the service started'),
    ((job_start(1, ['one']), abandoned(1), job_start(2, ['two']), job_end(2)),
     'no full accounting job has ended since the service started'),
    ((job_start(1), START, job_end(1)), 'an accounting job end has no matching start'),
    ((CAUGHT, job_start(1), job_end(2)), 'the accounting job rows do not match'),
    ((job_start(1), job_end(1), job_end(2)), 'the accounting job rows do not match'),
    ((job_start(1), job_end(1), job_start(1, ['one']), job_end(1)), 'the accounting job rows do not match'),
    ((job_start(1), job_end(1), CAUGHT, job_start(2, ['one']), job_end(2, True)),
     'the latest accounting job ended pending'),
])
def test_accounting_proof_cannot_cross_a_restart_or_hide_unfinished_work(machine, rows, reason):
    service_log(machine, START, *rows)
    assert failing(machine) == {'catch-up': reason}


@pytest.mark.parametrize('rows, reason', [
    ((job_start(2, ['one']), abandoned(2)), 'no accounting job has ended since the reset'),
    ((job_start(2, ['one']), abandoned(2), job_start(3)), 'an accounting job has no end'),
    ((job_start(2, ['one']), abandoned(2), job_start(3), job_end(3, True)),
     'the latest accounting job ended pending'),
    ((job_start(2, ['one']), abandoned(2), job_start(3), dict(event='accounting-job-end', job=3, error='failed')),
     'the accounting job end is unproved'),
    ((job_start(2), retry(2)), 'the accounting job rows do not match'),
    ((job_start(2), retry(1), job_end(2)), 'the accounting job rows do not match'),
    ((job_start(2, ['one']), abandoned(1), job_start(3, ['two']), job_end(3)),
     'the accounting job rows do not match'),
    ((job_start(2), abandoned(2), job_start(3, ['two']), job_end(3)), 'the accounting job reset is unproved'),
    ((job_start(2, ['one']), abandoned(2), job_end(2)), 'the accounting job reset is unproved'),
    ((job_start(2), retry(2), retry(2), job_end(2)), 'the accounting job reset is unproved'),
    ((job_start(2), dict(retry(2), seats=[None]), job_end(2)), 'the accounting job reset is unproved'),
    ((job_start(2), dict(retry(2), reason='other'), job_end(2)), 'the accounting job reset is unproved'),
])
def test_reset_cannot_stand_in_for_a_good_end(machine, rows, reason):
    service_log(machine, START, CAUGHT, *rows)
    assert failing(machine) == {'catch-up': reason}


@pytest.mark.parametrize('start, end, reason', [
    (dict(event='accounting-job-start', job=1), job_end(1), 'the accounting job scope is unproved'),
    (job_start(1, False), job_end(1), 'the accounting job scope is unproved'),
    (job_start(1, [None]), job_end(1), 'the accounting job scope is unproved'),
    (job_start(True), job_end(1), 'the accounting job number is invalid'),
    (job_start(1), job_end(1.0), 'the accounting job number is invalid'),
    (job_start(0), job_end(0), 'the accounting job number is invalid'),
    (job_start(1), dict(event='accounting-job-end', job=1), 'the accounting job end is unproved'),
    (job_start(1), job_end(1, 0), 'the accounting job end is unproved'),
    (job_start(1), job_end(1, 'false'), 'the accounting job end is unproved'),
    (job_start(1), dict(job_end(1), error='private text'), 'the accounting job end is unproved'),
])
def test_malformed_job_evidence_holds_even_after_catch_up(machine, start, end, reason):
    service_log(machine, START, CAUGHT, start, end)
    assert failing(machine) == {'catch-up': reason}


def test_only_an_incomplete_proof_needs_older_log_rows(machine, monkeypatch):
    path = machine.runtime / 'log/service.jsonl'
    service_log(machine, job_start(1), job_end(1), CAUGHT)
    assert failing(machine) == {}
    service_log(machine, job_start(1, ['one']), job_end(1))
    assert failing(machine) == {'catch-up': 'the service log shows no start'}
    service_log(machine, START, job_start(1), job_end(1), dict(event='pass', pad='x' * 100))
    monkeypatch.setattr(checks, 'LOG_LINE_LIMIT', 80)
    assert failing(machine) == {'catch-up': 'cannot be read'}
    path.unlink()
    assert failing(machine) == {'catch-up': 'cannot be read'}


def test_an_earlier_catch_up_with_the_ledger_pending_again_holds(machine):
    """A catch-up can begin again without a new start line: the log's last word is still caught up."""
    ledger(machine.runtime, 1)
    assert failing(machine) == {'catch-up': 'the ledger shows a catch-up pending'}


@pytest.mark.parametrize('form', [dict(table=False), dict(row=False), dict(value=2)])
def test_an_unknown_pending_flag_holds(machine, form):
    ledger(machine.runtime, form.pop('value', 0), **form)
    assert failing(machine) == {'catch-up': "the ledger's pending flag is unknown"}


def test_a_missing_ledger_or_an_empty_log_holds(machine):
    (machine.runtime / 'ledger.sqlite').unlink()
    assert failing(machine) == {'catch-up': 'cannot be read'}
    ledger(machine.runtime, 0)
    (machine.runtime / 'log/service.jsonl').write_text('{"event": "pass"}\n')
    assert failing(machine) == {'catch-up': 'the service log shows no start or catch-up'}


@pytest.mark.parametrize('newer', ['{"event": "sta\n', '{"at": "t3"}\n', '[]\n', '{"event": 3}\n',
                                   '{"event": "start", "at": "t3"'])
def test_a_newer_broken_service_line_does_not_uncover_an_older_catch_up(machine, newer):
    with (machine.runtime / 'log/service.jsonl').open('a') as log:
        log.write(newer)
    assert failing(machine) == {'catch-up': 'cannot be read'}


def test_the_log_is_read_backward_across_blocks(machine, monkeypatch):
    monkeypatch.setattr(checks, 'LOG_CHUNK', 7)
    assert failing(machine) == {}
    with (machine.runtime / 'log/service.jsonl').open('a') as log:
        log.write('{"event": "start", "at": "t3"}\n' + '{"event": "pass", "pad": "%s"}\n' % ('x' * 40))
    assert set(failing(machine)) == {'catch-up'}


# -- landing window and comparison ------------------------------------------------------------------------------

def test_a_landing_window_holds_even_as_a_dangling_link(machine):
    (machine.tmp / 'landing.window').symlink_to(machine.tmp / 'nowhere')
    assert failing(machine) == {'landing window': 'a landing window is open'}


def test_a_landing_window_that_cannot_be_looked_at_holds(machine, monkeypatch):
    real = os.lstat

    def denied(path, *args, **kwargs):
        if str(path).endswith('landing.window'):
            raise PermissionError(13, 'denied')
        return real(path, *args, **kwargs)
    monkeypatch.setattr(checks.os, 'lstat', denied)
    assert failing(machine) == {'landing window': 'cannot be read'}


def test_a_held_comparison_lock_holds_and_a_free_or_absent_one_does_not(machine):
    lock = machine.tmp / 'compare.lock'
    assert failing(machine) == {}
    lock.write_text('')
    assert failing(machine) == {}
    fd = holding(lock)
    try:
        assert failing(machine) == {'comparison': 'a comparison holds its lock'}
    finally:
        os.close(fd)


def test_a_comparison_lock_that_is_not_a_file_holds(machine):
    (machine.tmp / 'compare.lock').mkdir()
    assert failing(machine) == {'comparison': 'cannot be read'}


# -- slots ------------------------------------------------------------------------------------------------------

def test_one_peer_builder_passes_and_a_multi_slot_peer_counts_once(machine):
    machine.peer(2, note(101, lane='fast'))
    machine.peer(3, note(101, lane='fast'))
    machine.table.update({2, 3})
    assert failing(machine) == {}


def test_a_third_builder_refuses(machine):
    machine.peer(2, note(101))
    machine.peer(3, note(102))
    machine.table.update({2, 3})
    assert failing(machine) == {'builder runs': 'more than two builder runs would hold slots'}


def test_a_signer_by_its_seat_refuses_without_whole(machine):
    machine.peer(2, note(101, seat='signer', lane='targets'))
    machine.table.add(2)
    assert failing(machine) == {'signing run': 'a signing run holds a slot'}


def test_a_whole_run_counts_as_signing(machine):
    machine.peer(4, note(103, seat='anyone', lane='whole'))
    machine.table.add(4)
    assert failing(machine) == {'signing run': 'a signing run holds a slot'}


@pytest.mark.parametrize('seat, lane', [('signer', 'targets'), ('anyone', 'whole'), (None, 'targets'), (None, 'fast')])
def test_a_non_builder_s_own_stamp_leaves_admission_as_it_was(machine, seat, lane):
    machine.peer(2, note(101, seat=seat, lane=lane))
    machine.table.add(2)
    before = failing(machine)
    machine.peer(2, {**note(101, seat=seat, lane=lane), 'stamped': 5})
    assert failing(machine) == before


@pytest.mark.parametrize('lane', ['absent', None, '', 'nightly', 'map-measure', 3])
def test_a_note_without_a_known_lane_holds_and_is_never_taken_for_a_builder(machine, lane):
    data = note(101)
    if lane == 'absent':
        del data['lane']
    else:
        data['lane'] = lane
    machine.peer(2, data)
    machine.table.add(2)
    assert failing(machine) == {'signing run': 'a slot holder does not say whether it signs'}


@pytest.mark.parametrize('first, second', [
    (dict(lane='fast'), dict(lane='whole')), (dict(lane='whole'), dict(lane='fast')),
    (dict(lane='fast'), dict(lane='fast', seat='signer')), (dict(lane='fast', seat='signer'), dict(lane='fast'))])
def test_a_multi_slot_holder_whose_notes_disagree_cannot_hide_signing(machine, first, second):
    machine.peer(2, note(101, **first))
    machine.peer(3, note(101, **second))
    machine.table.update({2, 3})
    assert failing(machine) == {'signing run': 'a signing run holds a slot'}


def test_a_multi_slot_holder_whose_builder_notes_disagree_is_unproved(machine):
    machine.peer(2, note(101, lane='fast'))
    machine.peer(3, note(101, lane='targets'))
    machine.table.update({2, 3})
    assert failing(machine) == {'signing run': checks.UNPROVED}


def test_a_signer_first_taking_a_slot_during_the_catch_up_read_refuses(machine, monkeypatch):
    """The slots are read last, after the slower readings, just before the decision."""
    real = checks.catch_up

    def slow(runtime):
        machine.peer(2, note(101, seat='signer', run=None))
        machine.table.add(2)
        return real(runtime)
    monkeypatch.setattr(checks, 'catch_up', slow)
    results = checks.evaluate(machine.site, machine.slot, machine.target)
    assert [name for name, _ in results] == list(checks.CHECKS)
    assert {name: why for name, why in results if why} == {'signing run': 'a signing run holds a slot'}


def test_a_peer_admitted_a_moment_ago_counts_before_it_names_its_run(machine):
    """Describe first writes run None and no owner; a third builder starting then is still refused."""
    machine.peer(2, note(101))
    machine.peer(3, note(102, run=None))
    machine.table.update({2, 3})
    assert failing(machine) == {'builder runs': 'more than two builder runs would hold slots'}


def test_a_signer_admitted_between_our_wait_and_our_check_refuses(machine):
    machine.peer(3, note(102, seat='signer', run=None))
    machine.descriptors[102] = True  # its own descriptors show the flock; /proc/locks skipped the line
    assert failing(machine) == {'signing run': 'a signing run holds a slot'}


def test_a_holder_missing_from_proc_locks_is_proved_by_its_own_descriptors(machine):
    machine.peer(2, note(101))
    machine.peer(3, note(102))
    machine.descriptors.update({101: True, 102: True})
    assert failing(machine) == {'builder runs': 'more than two builder runs would hold slots'}


def test_a_running_owner_whose_descriptors_cannot_be_read_holds(machine):
    machine.peer(2, note(101))
    machine.descriptors[101] = None
    assert failing(machine) == {'signing run': checks.UNPROVED, 'builder runs': checks.UNPROVED}


@pytest.mark.parametrize('raw', [b'', b'{"verb": "ru', json.dumps(note(999)).encode()])
def test_a_slot_in_proc_locks_with_an_unprovable_holder_holds(machine, raw):
    machine.peer(2, raw)
    machine.table.add(2)
    assert failing(machine) == {'signing run': checks.UNPROVED, 'builder runs': checks.UNPROVED}


def test_a_reused_pid_on_a_held_slot_holds(machine):
    machine.peer(2, note(101, start='99'))
    machine.table.add(2)
    assert failing(machine) == {'signing run': checks.UNPROVED, 'builder runs': checks.UNPROVED}


def test_a_stale_note_on_a_free_slot_holds_nothing_even_while_its_pid_runs(machine):
    machine.peer(2, note(999))  # its process is gone, so its descriptors cannot be read
    machine.descriptors[999] = None
    machine.peer(3, note(101))  # its process runs, but neither /proc/locks nor its descriptors show the flock
    machine.peer(4, b'')
    assert failing(machine) == {}


def test_unreadable_proc_locks_holds(machine, monkeypatch):
    def unreadable():
        raise PermissionError(13, 'denied')
    monkeypatch.setattr(layout, '_flock_files', unreadable)
    assert failing(machine) == {'signing run': 'cannot be read', 'builder runs': 'cannot be read'}


def test_our_own_slots_are_never_counted(machine):
    """Our own two slots (a fast run) are skipped by their open files."""
    machine.slot.release()
    machine.slot.__init__(machine.root)
    machine.slot.acquire({'verb': 'run', 'run': None, 'seat': 'me', 'lane': 'fast'}, count=2)
    machine.table.update({1, 2})
    machine.peer(3, note(101))
    machine.table.add(3)
    assert failing(machine) == {}


# -- memory, render, pressure and disk --------------------------------------------------------------------------

@pytest.mark.parametrize('gib, refused', [(30, False), (29.999, True)])
def test_memory_boundary(machine, gib, refused):
    (machine.proc / 'meminfo').write_text(f'MemAvailable: {int(gib * GIB) // 1024} kB\n')
    assert failing(machine) == ({'memory': 'under 30 GiB available'} if refused else {})


def test_unreadable_memory_holds(machine):
    (machine.proc / 'meminfo').write_text('MemFree: 1 kB\n')
    assert failing(machine) == {'memory': 'cannot be read'}


def test_a_lent_card_or_a_render_program_holds(machine):
    (machine.tmp / 'card.granted').write_text('')
    assert failing(machine) == {'render': 'a graphics card is lent for a render'}
    (machine.tmp / 'card.granted').unlink()
    (machine.proc / '88').mkdir()
    (machine.proc / '88/comm').write_text('Blender\n')
    assert failing(machine) == {'render': 'a render program is running'}


@pytest.mark.parametrize('avg10, avg60, rising', [
    (0.6, 0.2, True), (0.5, 0.2, True), (0.49, 0.2, False), (3.0, 3.0, False), (2.0, 3.0, False)])
def test_pressure_rising_boundary(machine, avg10, avg60, rising):
    write_pressure(machine.proc, avg10, avg60)
    assert failing(machine) == ({'pressure': 'memory pressure is rising'} if rising else {})


@pytest.mark.parametrize('avg10, avg60', [('nan', '0.2'), ('inf', '0.2'), ('0.6', 'nan'), ('-1', '0.2'), ('x', '0')])
def test_invalid_pressure_readings_hold(machine, avg10, avg60):
    write_pressure(machine.proc, avg10, avg60)
    assert failing(machine) == {'pressure': 'cannot be read'}


@pytest.mark.parametrize('gib, low', [(65, False), (64.99, True)])
def test_disk_boundary(machine, gib, low):
    machine.free['bytes'] = int(gib * GIB)
    assert failing(machine) == ({'disk': 'under 65 GiB free'} if low else {})


# -- disk during the run ---------------------------------------------------------------------------------------

OWN = 500  # this run's admission stamp; a peer stamped later is newer
BOOT = 'this-boot'


class Clock:
    def __init__(self):
        self.now = 1000

    def __call__(self):
        return self.now

    def ns(self):
        return self.now * 10 ** 9


def watching(machine, monkeypatch, *, pid=102):
    """This run as builder pid 102, stamped OWN, reading through an injected clock and printing into a list."""
    said, clock = [], Clock()
    monkeypatch.setattr(checks.procs, 'boot_id', lambda: BOOT)
    watch = checks.Watch(machine.slot, OWN, machine.target.project, pid=pid, clock=clock, ns=clock.ns,
                         say=lambda words, flush: said.append(words))

    def tick(gib):
        machine.free['bytes'] = int(gib * GIB)
        clock.now += int(checks.WATCH_SECONDS)
        return watch.check()
    return watch, tick, said, clock


def newer_peer(machine, *, index=2, pid=103, admitted=OWN + 1, **kw):
    machine.peer(index, note(pid, admitted=admitted, **kw))
    machine.table.add(index)


def leaves(machine, index):
    machine.peer(index, b'')
    machine.table.discard(index)


def recorded(machine, clock, *, pid=103, admitted=OWN + 1, boot=BOOT, at=None):
    """A builder run's own record of its stop for disk, as Watch writes it before its slots are released."""
    layout.write_json(machine.root.fd, checks.MARK, {'admitted': admitted, 'pid': pid, 'boot': boot,
                                                     'at': clock.ns() if at is None else at})


def mark(machine):
    return json.loads((machine.tmp / 'root' / checks.MARK).read_text())


@pytest.mark.parametrize('gib, low', [(57, False), (56.99, True)])
def test_the_notice_threshold_says_once_and_stops_nothing(machine, monkeypatch, gib, low):
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(gib) is None and tick(gib) is None
    assert said == ([checks.LOW] if low else [])


@pytest.mark.parametrize('gib, stops', [(53, False), (52.99, True)])
def test_the_stop_threshold_stops_a_sole_builder_and_records_it(machine, monkeypatch, gib, stops):
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None
    assert tick(gib) == (checks.STOPPED if stops else None)
    assert said == [checks.LOW]
    if stops:
        assert {k: v for k, v in mark(machine).items() if k != 'format'} == {
            'admitted': OWN, 'pid': 102, 'boot': BOOT, 'at': clock.ns()}


def test_with_an_older_peer_this_run_stops(machine, monkeypatch):
    machine.peer(3, note(101, admitted=OWN - 1))
    machine.table.add(3)
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(60) is None and tick(50) == checks.STOPPED


def test_a_newer_run_that_ends_normally_shields_nobody(machine, monkeypatch):
    """Seen at 56 GiB, it finishes at 55 with no stop of its own: at 52 the remaining builder stops."""
    newer_peer(machine)
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(60) is None and tick(56) is None
    leaves(machine, 2)
    assert tick(55) is None and tick(52) == checks.STOPPED


def test_a_newer_run_that_stopped_and_left_before_this_run_looked_means_one_stop(machine, monkeypatch):
    """It stopped at 52 and released its slots before this run read low disk: this run goes on."""
    newer_peer(machine)
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None
    recorded(machine, clock)
    leaves(machine, 2)
    assert tick(52) is None and said == [checks.LOW, checks.NEWER_STOPPED]
    assert tick(51) is None and tick(50) is None  # decided for this crossing


def test_this_run_waits_while_a_newer_run_holds_slots_then_follows_how_it_left(machine, monkeypatch):
    newer_peer(machine)
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None and tick(52) is None and tick(51) is None
    assert said == [checks.LOW, checks.NEWER_HOLDS]
    leaves(machine, 2)  # it ended normally: nothing recorded
    assert tick(51) == checks.STOPPED


def test_waiting_ends_in_going_on_when_the_newer_run_records_its_stop(machine, monkeypatch):
    newer_peer(machine)
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None and tick(52) is None
    recorded(machine, clock)
    leaves(machine, 2)
    assert tick(51) is None and said[-1] == checks.NEWER_STOPPED


@pytest.mark.parametrize('record', [dict(at=OWN + 2), dict(admitted=OWN - 1, pid=101), dict(boot='another-boot'),
                                    dict(admitted=OWN, pid=101)])
def test_a_stop_record_shields_only_a_newer_run_s_stop_in_this_episode_on_this_boot(machine, monkeypatch, record):
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None  # the episode starts at this reading; at=OWN + 2 is an earlier episode's stop
    recorded(machine, clock, **record)
    assert tick(50) == checks.STOPPED


def test_without_a_reading_at_57_the_episode_starts_at_admission(machine, monkeypatch):
    """A newer run's whole record is stopped no earlier than its own admission, so after this one's: it shields."""
    watch, tick, said, clock = watching(machine, monkeypatch)
    recorded(machine, clock, at=OWN + 1)
    assert tick(50) is None and checks.NEWER_STOPPED in said


WHOLE = {'format': layout.FORMAT, 'admitted': OWN + 1, 'pid': 103, 'boot': BOOT, 'at': OWN + 1}


@pytest.mark.parametrize('raw', [
    b'{', b'[]', json.dumps({**WHOLE, 'admitted': 'x'}).encode(),
    json.dumps({key: value for key, value in WHOLE.items() if key != 'format'}).encode(),  # not the tool's format
    json.dumps({**WHOLE, 'pad': 'x' * checks.MARK_LIMIT}).encode(),  # past the bound
])
def test_a_stop_record_that_cannot_be_read_stops_nothing(machine, monkeypatch, raw):
    (machine.tmp / 'root' / checks.MARK).write_bytes(raw)
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed


@pytest.mark.parametrize('kind', ['fifo', 'directory', 'link'])
def test_a_stop_record_that_is_not_a_regular_file_is_never_waited_on(machine, monkeypatch, kind):
    """A writerless fifo would block an ordinary open for ever: the read is nonblocking and refuses it."""
    path = machine.tmp / 'root' / checks.MARK
    if kind == 'fifo':
        os.mkfifo(path)
    elif kind == 'directory':
        path.mkdir()
    else:
        (machine.tmp / 'elsewhere.json').write_text(json.dumps(WHOLE))
        path.symlink_to(machine.tmp / 'elsewhere.json')
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed


@pytest.mark.parametrize('record', [
    dict(boot=None), dict(boot=''), dict(boot=7), dict(admitted=0), dict(admitted=-1), dict(admitted=True),
    dict(pid=0), dict(pid=-5), dict(at=OWN), dict(at=None),  # at=OWN is before its own admission at OWN + 1
])
def test_a_record_without_a_usable_boot_positive_stamp_and_pid_or_a_stop_after_admission_is_unproved(
        machine, monkeypatch, record):
    watch, tick, said, clock = watching(machine, monkeypatch)
    layout.write_json(machine.root.fd, checks.MARK, {**{k: v for k, v in WHOLE.items() if k != 'format'}, **record})
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed


def test_a_record_missing_its_boot_is_unproved_not_another_boot(machine, monkeypatch):
    watch, tick, said, clock = watching(machine, monkeypatch)
    layout.write_json(machine.root.fd, checks.MARK, {k: v for k, v in WHOLE.items() if k not in ('format', 'boot')})
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED]


def test_an_unreadable_own_boot_matches_no_record(machine, monkeypatch):
    watch, tick, said, clock = watching(machine, monkeypatch)
    watch.boot = None
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed


def test_a_crossing_is_decided_once_and_armed_again_only_at_the_notice_level(machine, monkeypatch):
    watch, tick, said, clock = watching(machine, monkeypatch)
    recorded(machine, clock)
    assert tick(50) is None and checks.NEWER_STOPPED in said
    assert tick(55) is None and tick(50) is None  # back above 53, not 57: the same crossing
    assert tick(57) is None and tick(50) == checks.STOPPED  # a new episode: the old record is earlier


def test_ties_in_the_stamp_go_to_the_higher_pid(machine, monkeypatch):
    machine.peer(2, note(101, admitted=OWN))
    machine.table.add(2)
    watch, tick, _, _ = watching(machine, monkeypatch, pid=102)
    assert tick(60) is None and tick(50) == checks.STOPPED  # 102 is newer than 101
    machine.peer(3, note(103, admitted=OWN))
    machine.table.add(3)
    watch, tick, said, _ = watching(machine, monkeypatch, pid=102)
    assert tick(60) is None and tick(50) is None and checks.NEWER_HOLDS in said  # 103 is newer than 102


def test_a_multi_slot_newer_peer_is_seen_across_its_re_description(machine, monkeypatch):
    machine.peer(2, note(103, lane='fast', run=None, admitted=OWN + 1))
    machine.peer(3, note(103, lane='fast', run=None, admitted=OWN + 1))
    machine.table.update({2, 3})
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(52) is None and said[-1] == checks.NEWER_HOLDS
    machine.peer(2, note(103, lane='fast', admitted=OWN + 1))  # its run id named: owner recorded, same stamp
    machine.peer(3, note(103, lane='fast', admitted=OWN + 1))
    assert tick(51) is None and watch.armed
    leaves(machine, 2)
    leaves(machine, 3)
    assert tick(51) == checks.STOPPED


def test_a_signing_run_or_an_unstamped_run_never_counts_and_is_never_touched(machine, monkeypatch):
    machine.peer(2, note(101, seat='signer', lane='whole'))
    machine.peer(4, note(103, lane='targets'))  # an ordinary run, not a watched builder
    machine.table.update({2, 4})
    before = [os.pread(fd, 4096, 0) for fd in machine.slot.fds]
    watch, tick, _, _ = watching(machine, monkeypatch)
    assert tick(60) is None and tick(50) == checks.STOPPED
    assert [os.pread(fd, 4096, 0) for fd in machine.slot.fds] == before


def test_a_non_builder_s_own_stamp_is_never_a_watched_builder(machine, monkeypatch):
    machine.peer(2, {**note(101, seat='signer', lane='whole'), 'stamped': OWN + 5})  # a named signing run
    machine.peer(4, {**note(103, lane='targets'), 'stamped': OWN + 6})  # an ordinary run, newer by its own stamp
    machine.table.update({2, 4})
    watch, tick, _, _ = watching(machine, monkeypatch)
    assert tick(60) is None and tick(50) == checks.STOPPED  # this run is the newest builder, and stops


ABSENT = object()  # the note carries no stamp at all


@pytest.mark.parametrize('first, second', [
    (pair[0], pair[1]) for one, other in [
        (OWN + 1, OWN + 2), (OWN + 1, OWN - 1), (OWN + 1, ABSENT),  # two stamps, or one beside none
        (1, True), (1, 1.0), (OWN + 1, [OWN + 1]), (OWN + 1, {'at': OWN + 1}),  # equal to 1, or unhashable
        (ABSENT, [1]), (ABSENT, 0), (ABSENT, 'later'),
    ] for pair in ((one, other), (other, one))  # both orderings of the holder's slots
])
def test_slots_of_one_holder_that_disagree_or_carry_an_invalid_stamp_are_unproved(machine, monkeypatch, first, second):
    """Neither ordinary nor a provable builder, and never an exception: each stamp is checked before any is compared."""
    for index, stamp in ((2, first), (3, second)):
        data = note(103, lane='fast')
        if stamp is not ABSENT:
            data['admitted'] = stamp
        machine.peer(index, data)
    machine.table.update({2, 3})
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed


def test_a_holder_with_no_stamp_on_any_slot_stays_ordinary(machine, monkeypatch):
    machine.peer(2, note(103, lane='fast'))
    machine.peer(3, note(103, lane='fast'))
    machine.table.update({2, 3})
    watch, tick, _, _ = watching(machine, monkeypatch)
    assert tick(50) == checks.STOPPED


@pytest.mark.parametrize('peer', [b'{"verb": "ru', 'unreadable stamp', 0, -1, True])
def test_a_newest_that_cannot_be_proved_waits(machine, monkeypatch, peer):
    if peer == 'unreadable stamp':
        newer_peer(machine, admitted='later')
    elif not isinstance(peer, bytes):
        newer_peer(machine, admitted=peer)
    else:
        machine.peer(2, peer)
        machine.table.add(2)
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(50) is None and said == [checks.LOW, checks.NEWEST_UNPROVED] and watch.armed
    leaves(machine, 2)
    assert tick(50) == checks.STOPPED


def test_a_stop_that_cannot_be_recorded_still_stops(machine, monkeypatch):
    def unwritable(*args):
        raise OSError(28, 'no space')
    monkeypatch.setattr(checks.layout, 'write_json', unwritable)
    watch, tick, said, _ = watching(machine, monkeypatch)
    assert tick(50) == checks.STOPPED and said == [checks.LOW, checks.UNRECORDED]


def test_free_space_that_cannot_be_read_says_so_once_and_stops_nothing(machine, monkeypatch):
    def unreadable(path):
        raise OSError(5, 'io')
    watch, tick, said, clock = watching(machine, monkeypatch)
    monkeypatch.setattr(checks, 'free_bytes', unreadable)
    assert watch.check() is None
    clock.now += int(checks.WATCH_SECONDS)
    assert watch.check() is None and said == [checks.SPACE_UNREADABLE]


def test_the_watch_reads_at_most_once_an_interval(machine, monkeypatch):
    watch, tick, said, clock = watching(machine, monkeypatch)
    assert tick(60) is None
    machine.free['bytes'] = 10 * GIB
    clock.now += int(checks.WATCH_SECONDS) - 1
    assert watch.check() is None and said == []
    clock.now += 1
    assert watch.check() == checks.STOPPED


# -- the site file ----------------------------------------------------------------------------------------------

def test_the_site_file_names_every_fact(machine, tmp_path):
    path = tmp_path / 'site.json'
    path.write_text(json.dumps(machine.site))
    assert checks.site(str(path)) == machine.site
    whole = 'builder checks: the site file must name every site fact'
    for broken in [{k: v for k, v in machine.site.items() if k != 'signing_seats'}, {**machine.site, 'extra': 1},
                   {**machine.site, 'ship_runtime': None}, {**machine.site, 'landing_window': ''},
                   {**machine.site, 'signing_seats': []}, {**machine.site, 'render_processes': ['']},
                   {**machine.site, 'render_marker': ['x']}, []]:
        path.write_text(json.dumps(broken))
        with pytest.raises(Refused, match=whole):
            checks.site(str(path))
    with pytest.raises(Refused) as refused:
        checks.site(str(tmp_path / 'none.json'))
    assert str(refused.value) == 'builder checks: the site file cannot be read'


# -- in the runner ----------------------------------------------------------------------------------------------

def test_the_runner_checks_at_admission_and_a_refusal_releases_its_slots(setup_run, monkeypatch):  # noqa: F811
    tmp_path, results = setup_run
    seen = {}

    def admit(facts, slot, target):
        seen['held'] = len(slot.held)
        seen['note'] = json.loads(os.pread(slot.held[0], 4096, 0))
        raise Refused('builder checks: memory: under 30 GiB available')
    monkeypatch.setattr(run.builder_checks, 'admit', admit)
    monkeypatch.setattr(run.clean, 'recover', lambda *args: pytest.fail('recovered before the builder checks'))
    args = cli.parser().parse_args(['run', '--builder-checks', 'site.json', '--wait', '1'])
    args.builder_site = {'synthetic': True}
    with pytest.raises(Refused, match='builder checks: memory'):
        run.Runner(args, []).main()
    assert seen['held'] == 2 and seen['note']['lane'] == 'fast' and seen['note']['run'] is None
    assert 'admitted' not in seen['note']  # stamped only once admitted
    assert results() == []
    root = layout.Root(tmp_path)
    try:
        free = layout.Slot(root)
        free.acquire({'verb': 'probe'}, count=layout.SLOT_COUNT)  # every slot was released
        free.release()
    finally:
        root.close()


def test_an_ordinary_run_never_reads_the_builder_checks(setup_run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(run.builder_checks, 'admit', lambda *args: pytest.fail('checked an ordinary run'))

    def refuse(root, target, run_id):
        raise Refused('synthetic registration refusal')
    monkeypatch.setattr(run.clean, 'register', refuse)
    args = cli.parser().parse_args(['run'])
    assert args.builder_checks is None
    with pytest.raises(Refused, match='synthetic registration refusal'):
        run.Runner(args, []).main()


def test_an_ordinary_run_is_stamped_apart_from_any_admission(setup_run, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setattr(run.builder_checks, 'admit', lambda *args: pytest.fail('checked an ordinary run'))
    monkeypatch.setattr(run, 'STAMP_CLOCK', lambda: 9)

    def refuse(root, target, run_id):  # just after the run id is described in its slots
        seen['notes'] = [json.loads(os.pread(fd, 4096, 0)) for fd in runner.slot.held]
        raise Refused('synthetic registration refusal')
    monkeypatch.setattr(run.clean, 'register', refuse)
    runner = run.Runner(cli.parser().parse_args(['run']), [])
    with pytest.raises(Refused, match='synthetic registration refusal'):
        runner.main()
    assert seen['notes'] and all(n['stamped'] == 9 and 'admitted' not in n and type(n['run']) is str
                                 for n in seen['notes'])
    assert runner.disk_watch is None


def test_the_command_line_refuses_an_unreadable_site_before_any_slot(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(run, 'Runner', lambda *args: pytest.fail('a run began'))
    assert cli.main(['run', '--builder-checks', str(tmp_path / 'none.json')], []) == 2
    assert capsys.readouterr().err == 'testrun: refused: builder checks: the site file cannot be read\n'


def test_an_admitted_builder_is_stamped_and_keeps_its_stamp_when_it_names_its_run(setup_run, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setattr(run.builder_checks, 'admit', lambda facts, slot, target: None)
    monkeypatch.setattr(run.time, 'monotonic_ns', lambda: 7)

    def refuse(root, target, run_id):  # just after the run id is described in its slots
        seen['notes'] = [json.loads(os.pread(fd, 4096, 0)) for fd in runner.slot.held]
        raise Refused('synthetic registration refusal')
    monkeypatch.setattr(run.clean, 'register', refuse)
    args = cli.parser().parse_args(['run', '--builder-checks', 'site.json'])
    args.builder_site = {'synthetic': True}
    runner = run.Runner(args, [])
    with pytest.raises(Refused, match='synthetic registration refusal'):
        runner.main()
    assert [(n['admitted'], n['lane'], n['slots'], type(n['run'])) for n in seen['notes']] == [(7, 'fast', 2, str)] * 2
    assert not any('stamped' in n for n in seen['notes'])  # a builder's stamp is its admission time alone
    assert runner.disk_watch.own == (7, os.getpid())


def test_an_ordinary_run_has_no_watch_and_a_watch_stop_is_a_stopped_result(monkeypatch):
    runner = run.Runner(cli.parser().parse_args(['run']), [])
    assert runner.disk_watch is None
    runner.check()  # nothing read
    runner.disk_watch = SimpleNamespace(check=lambda: checks.STOPPED)
    with pytest.raises(run.Stop, match='newest builder run stopped itself'):
        runner.check()
    assert runner.disk_stopped
    found = dict(complete=False, expected=0, counts={})
    assert run.decide(found, False, None, True) == 'stopped' and run.EXIT['stopped'] == 4
    assert run.decide(found, False, None) == 'incomplete'

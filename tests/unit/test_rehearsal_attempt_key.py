"""A candidate's live attempt, keyed by the installed code its rehearsal reads and judges with.

Generated installed copies and a generated local repository stand in for the ship's: the key is taken from the
installed bytes once they match their recorded proof, never from the code that runs; the attempt made before the key
is bound to its saved result and read at its commit from git, never run; a cut spends a key and a rollback finds it;
only a manual rehearsal may use a changed key, and every automatic entry holds on any earlier attempt of the digest.
No program runs and no account is used.
"""

import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, install, release_daily_rehearsal as daily, release_rehearsal as rr
from quarterdeck.harness import claude_rehearsal_expiry as expiry, codex_cases, reader_stamp, release_sources

SOURCE = Path(rr.__file__).resolve().parent  # the code under test: the key's modules are copied from it
DIGEST = 'c' * 64
PROGRAMS = release_sources.REHEARSALS

CODEX_VERDICT = (
    'check.py', 'daily_live.py', 'door.py', 'harness/capabilities.py', 'harness/codex_cases.py',
    'harness/codex_census.py',
    'harness/codex_editor.py', 'harness/codex_linebreak_0177.py', 'harness/codex_linebreak_0177_source.py',
    'harness/codex_program.py', 'harness/codex_qualification_diagnostics.py', 'harness/codex_rehearsal.py',
    'harness/codex_release.py', 'harness/codex_screen_forms.py', 'harness/codex_signature.py',
    'harness/queue_witness.py', 'harness/release_sources.py', 'idle.py', 'key_launch.py', 'ledger.py',
    'order_attribution.py', 'release_qualification.py', 'release_rehearsal.py', 'sandbox.py', 'seat.py')
CLAUDE_VERDICT = (
    'door.py', 'harness/claude_bounded_rehearsal.py', 'harness/claude_qualification.py',
    'harness/claude_qualification_evidence.py', 'harness/claude_qualification_seat.py',
    'harness/claude_rehearsal.py', 'harness/claude_rehearsal_identity.py', 'harness/claude_rehearsal_launch.py',
    'harness/release_sources.py', 'idle.py', 'release_rehearsal.py')


def every_module():
    return sorted({name for program in PROGRAMS for name in rr.attempt_modules(program)})


def framed(program, files):
    """The key, framed independently of the code under test: reader_stamp's own framing, without its interpreter."""
    digest = hashlib.sha256()
    for name in sorted(set(rr.attempt_modules(program))):
        digest.update(name.encode() + b'\0' + files[name] + b'\0')
    return digest.hexdigest()


def source_files():
    return {name: (SOURCE / name).read_bytes() for name in every_module()}


class Ship:
    """A ship folder whose runtime holds an installed copy, laid out and proved as the installer leaves one."""

    def __init__(self, tmp: Path):
        self.folder = tmp / 'project' / 'ships' / 'example'
        self.runtime = self.folder / 'runtime'
        self.runtime.mkdir(parents=True)
        self.file = self.folder / 'ship.toml'
        self.file.write_text('[ship]\nname = "example"\n')
        self.venv = self.runtime / 'venv'
        self.package = self.venv / 'lib' / 'python3.12' / 'site-packages' / 'quarterdeck'
        for name in ('python', 'qd'):
            path = self.venv / 'bin' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
        self.commit, self.instance = 'a' * 40, 'b' * 32
        self.install(source_files())

    def install(self, files, *, extra=None, record=True, **fact):
        """Lay out FILES (and EXTRA, outside every key) as the installed package and record its good proof."""
        if self.package.exists():
            for path in sorted(self.package.rglob('*'), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
        for name, data in {**files, **(extra or {})}.items():
            (self.package / name).parent.mkdir(parents=True, exist_ok=True)
            (self.package / name).write_bytes(data)
        if record:
            self.record(**fact)

    def record(self, **changes):
        fact = dict(commit=self.commit, ref='main', at='2026-12-28T00:00:00+00:00', proof='good',
                    instance=self.instance, package_digest=copy_state.package_digest(self.package), have_laws=False)
        fact.update(changes)
        fact = {key: value for key, value in fact.items() if value is not None}
        if 'instance' in fact:  # the copy's own identity marker, as the installer publishes it
            (self.venv / copy_state.MARKER).write_text(json.dumps(dict(commit=fact['commit'],
                                                                       instance=fact['instance'])))
        (self.runtime / copy_state.RECORD).write_text(json.dumps(dict(format=copy_state.FORMAT, current=fact,
                                                                      pending=None)))

    def attempts(self, program):
        folder = self.runtime / rr.EVIDENCE / program / rr.ATTEMPTS
        return sorted(os.listdir(folder)) if folder.exists() else []


@pytest.fixture
def ship(tmp_path):
    return Ship(tmp_path)


def git(repo, *words):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=generated', '-c', 'user.email=generated@invalid',
                           '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', *words],
                          capture_output=True, text=True, check=True, timeout=60).stdout.strip()


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A local framework repository with one commit of every key's modules, as the source of a legacy attempt."""
    repo = tmp_path / 'repository'
    (repo / 'src' / 'quarterdeck').mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True, capture_output=True, timeout=60)

    def commit(files):
        for name, data in files.items():
            path = repo / 'src' / 'quarterdeck' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'generated', '--allow-empty')
        return git(repo, 'rev-parse', 'HEAD')
    repo_ns = SimpleNamespace(path=repo, commit=commit, head=commit(source_files()))
    monkeypatch.setattr(install, 'source_repo', lambda origin=None: repo)
    return repo_ns


def legacy(ship, program, run='20261227-010203-abcd', *, commit, kind='installed', digest=DIGEST, saved=None,
           claim=None):
    """The attempt file of the time before keys, and its run's saved result, as release_rehearsal wrote them."""
    folder = ship.runtime / rr.EVIDENCE / program
    (folder / rr.ATTEMPTS).mkdir(parents=True, exist_ok=True)
    path = folder / rr.ATTEMPTS / f'{digest}.json'
    path.write_text(json.dumps(claim if claim is not None else dict(run=run, at='2026-12-27T01:02:03+00:00')))
    identity = (dict(digest_kind='executable-sha256', executable_sha256=digest) if program == 'claude'
                else dict(manifest_digest=digest))
    result = dict(run=run, program=program, live=True, versions=dict(candidate=dict(identity=identity)),
                  code=dict(kind=kind, commit=commit, tree=None, where='/generated'))
    if saved is not False:
        (folder / run).mkdir(parents=True, exist_ok=True)
        (folder / run / 'result.json').write_text(json.dumps(saved if saved is not None else result))
    return path


def claim(ship, program, *, manual, run='generated-run'):
    rr._claim(ship, rr.Result(run, program, True), SimpleNamespace(digest=DIGEST), manual=manual)


def changed(files, name, tail=b'# a mend\n'):
    return {**files, name: files[name] + tail}


# -- the modules each key covers --------------------------------------------------------------------------------------

def test_every_rehearsed_program_has_its_exact_set():
    assert set(release_sources.REHEARSAL_VERDICT) == set(PROGRAMS) == {'codex', 'claude'}
    assert rr.attempt_modules('codex') == tuple(sorted({*reader_stamp.MODULES['codex'], *CODEX_VERDICT,
                                                        *release_sources.REHEARSAL_CLOSURE['codex']}))
    assert rr.attempt_modules('claude') == tuple(sorted({*reader_stamp.MODULES['claude'], *CLAUDE_VERDICT,
                                                         *release_sources.REHEARSAL_CLOSURE['claude']}))
    assert set(release_sources.REHEARSAL_CLOSURE) == set(PROGRAMS)
    for program in PROGRAMS:
        names = rr.attempt_modules(program)
        assert list(names) == sorted(set(names)), 'sorted and unique'
        assert {'idle.py', 'release_rehearsal.py'} <= set(names)
        assert set(reader_stamp.MODULES[program]) <= set(names), 'the record readers are all in it'
        assert all((SOURCE / name).is_file() for name in names)
    for program, closure in release_sources.REHEARSAL_CLOSURE.items():
        assert list(closure) == sorted(set(closure)), 'sorted and unique'
        assert all(name.startswith('harness/') for name in closure), 'the closure is of the harness alone'
        own = release_sources.REHEARSAL_VERDICT[program]
        assert not set(closure) & {*reader_stamp.MODULES[program], *rr.VERDICT_COMMON, *own}


def test_codex_covers_its_fixed_case_contract_and_claude_its_cases():
    assert 'harness/queue_witness.py' in codex_cases.FILES
    assert set(codex_cases.FILES) <= set(rr.attempt_modules('codex'))
    assert {'harness/codex_rehearsal.py', 'harness/codex_cases.py'} <= set(rr.attempt_modules('codex'))
    assert {'harness/claude_rehearsal.py', 'harness/claude_bounded_rehearsal.py',
            'harness/claude_rehearsal_launch.py'} <= set(rr.attempt_modules('claude'))


def static_imports(name):
    """Every module of the package that NAME's source names in an import, read with ast and never run: function-local
    imports included, relative ones resolved, and each parent package an import loads."""
    dotted = 'quarterdeck.' + name[:-3].replace('/', '.')
    package = dotted.removesuffix('.__init__') if name.endswith('__init__.py') else dotted.rpartition('.')[0]
    found = set()
    for node in ast.walk(ast.parse((SOURCE / name).read_bytes())):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            stem = importlib.util.resolve_name('.' * node.level + (node.module or ''), package)
            targets = [stem] + [stem + '.' + alias.name for alias in node.names]
        else:
            continue
        for target in targets:
            parts = target.split('.')
            for end in range(2, len(parts) + 1):
                stem = '/'.join(parts[1:end])
                for candidate in (stem + '.py', stem + '/__init__.py'):
                    if parts[0] == 'quarterdeck' and (SOURCE / candidate).is_file() and candidate != name:
                        found.add(candidate)
    return found


@pytest.mark.parametrize('program', PROGRAMS)
def test_every_harness_module_a_covered_module_imports_is_covered(program):
    """A hand-kept list can miss a module. Walk the static imports of every module the key covers, function-local and
    relative ones included, and refuse any module of quarterdeck.harness they import that the key leaves out: a mend
    there could change a verdict without moving the key, and so leave a mended reader with no retest."""
    covered = set(rr.attempt_modules(program))
    missed = {name: sorted(imported for imported in static_imports(name)
                           if imported.startswith('harness/') and imported not in covered)
              for name in sorted(covered)}
    assert {name: found for name, found in missed.items() if found} == {}


def test_the_walk_sees_function_local_relative_and_package_imports():
    found = static_imports('harness/codex_screen_forms.py')
    assert 'harness/queue_witness.py' in found, 'a function-local relative import'
    door = static_imports('door.py')  # 'from .harness.base import ...' at module level
    assert {'harness/base.py', 'harness/__init__.py'} <= door, 'a relative import and the package it loads'
    assert 'door.py' not in door, 'a module is never its own import'


@pytest.mark.parametrize('program', PROGRAMS)
def test_queue_witness_alone_moves_both_keys(ship, program):
    files = source_files()
    assert 'harness/queue_witness.py' in rr.attempt_modules(program)
    mended = changed(files, 'harness/queue_witness.py')
    assert rr.attempt_key(program, mended) != rr.attempt_key(program, files)
    ship.install(mended)
    assert rr.installed_key(ship, program) == framed(program, mended) != framed(program, files)


@pytest.mark.parametrize('program', PROGRAMS)
def test_every_covered_module_alone_moves_the_key(program):
    files = source_files()
    key = rr.attempt_key(program, files)
    keys = {name: rr.attempt_key(program, changed(files, name)) for name in rr.attempt_modules(program)}
    assert key not in keys.values() and len(set(keys.values())) == len(keys)


def test_queue_witness_alone_changes_the_fixed_codex_contract(ship, monkeypatch):
    stamp = reader_stamp.files_stamp
    monkeypatch.setattr(reader_stamp, 'files_stamp',
                        lambda names, root=None: stamp(names, ship.package if names == codex_cases.FILES else root))
    before = codex_cases.contract()
    ship.install(changed(source_files(), 'harness/queue_witness.py'))
    assert codex_cases.contract() != before


def test_the_door_moves_both_keys_and_the_service_neither():
    """The key's limit: the door stands by name in every rehearsed program's own set, so a mend to it moves every key;
    the service is outside the key, so a mend there reopens no release by itself."""
    files = {**source_files(), 'service.py': b'outside'}
    for program in PROGRAMS:
        assert 'door.py' in release_sources.REHEARSAL_VERDICT[program]
        assert 'service.py' not in rr.attempt_modules(program)
        assert rr.attempt_key(program, changed(files, 'door.py')) != rr.attempt_key(program, files)
        assert rr.attempt_key(program, changed(files, 'service.py')) == rr.attempt_key(program, files)


def test_a_program_with_no_set_has_no_key():
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        rr.attempt_modules('pi')


@pytest.mark.parametrize('program', PROGRAMS)
def test_the_key_is_framed_as_reader_stamp_frames_with_no_interpreter(program):
    files = source_files()
    key = rr.attempt_key(program, files)
    assert key == framed(program, files)
    assert key == reader_stamp.files_stamp(rr.attempt_modules(program), SOURCE)[1], 'its digest, not its version'
    assert rr.attempt_key(program, {**files, 'status.py': b'outside'}) == key, 'a module outside the set is no part'


# -- the installed copy, proved ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('program', PROGRAMS)
def test_the_key_is_the_installed_copys_not_the_running_codes(ship, program):
    assert rr.installed_key(ship, program) == framed(program, source_files())
    mended = changed(source_files(), 'idle.py')
    ship.install(mended)
    assert rr.installed_key(ship, program) == framed(program, mended) != framed(program, source_files())


@pytest.mark.parametrize('program', PROGRAMS)
@pytest.mark.parametrize('problem', ['no-record', 'pending', 'no-pending-field', 'failed', 'historical',
                                     'no-instance', 'digest', 'missing-module', 'no-executable', 'marker'])
def test_an_installed_copy_not_proved_holds(ship, program, problem):
    files = source_files()
    if problem == 'no-record':
        (ship.runtime / copy_state.RECORD).unlink()
    elif problem == 'pending':
        data = json.loads((ship.runtime / copy_state.RECORD).read_text())
        data['pending'] = dict(commit='d' * 40)
        (ship.runtime / copy_state.RECORD).write_text(json.dumps(data))
    elif problem == 'no-pending-field':  # nothing rules a pending operation out
        data = json.loads((ship.runtime / copy_state.RECORD).read_text())
        del data['pending']
        (ship.runtime / copy_state.RECORD).write_text(json.dumps(data))
    elif problem == 'failed':
        ship.record(proof='failed')
    elif problem == 'historical':
        (ship.runtime / copy_state.RECORD).write_text(json.dumps(dict(
            commit=ship.commit, ref='main', at='2026-12-28T00:00:00+00:00', proof='good')))
    elif problem == 'no-instance':
        ship.record(instance=None)
    elif problem == 'digest':
        (ship.package / 'idle.py').write_bytes(files['idle.py'] + b'# changed after its proof\n')
    elif problem == 'missing-module':
        ship.install({name: data for name, data in files.items() if name != 'release_rehearsal.py'})
    elif problem == 'no-executable':
        (ship.venv / 'bin' / 'qd').unlink()
    else:
        (ship.venv / copy_state.MARKER).write_text(json.dumps(dict(commit='e' * 40, instance=ship.instance)))
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        rr.installed_key(ship, program)
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        claim(ship, program, manual=True)
    assert ship.attempts(program) == [], 'nothing is claimed while the installed reader is unproved'


def running_copy(tmp_path, name, tail=b'# another set definition\n'):
    """A running package whose MEMBERSHIP files are the code under test's, but NAME is changed by TAIL."""
    root = tmp_path / 'running'
    for member in rr.MEMBERSHIP:
        (root / member).parent.mkdir(parents=True, exist_ok=True)
        (root / member).write_bytes((SOURCE / member).read_bytes() + (tail if member == name else b''))
    return root


@pytest.mark.parametrize('program', PROGRAMS)
@pytest.mark.parametrize('definition', rr.MEMBERSHIP)
def test_a_checkout_with_other_set_definitions_holds_on_an_unchanged_installation(ship, tmp_path, monkeypatch,
                                                                                program, definition):
    claim(ship, program, manual=True)
    before = ship.attempts(program)
    # A checkout that adds a module the installation already has to a set: the shared modules in release_rehearsal.py,
    # the program's own set in harness/release_sources.py, or reader_stamp.MODULES. It loads its own sets, and its
    # files differ from the installed ones; nothing is synced.
    added = next(name for name in sorted(source_files()) if name not in rr.attempt_modules(program))
    if definition == 'release_rehearsal.py':
        monkeypatch.setattr(rr, 'VERDICT_COMMON', (*rr.VERDICT_COMMON, added))
    elif definition == 'harness/release_sources.py':
        own = release_sources.REHEARSAL_VERDICT
        monkeypatch.setitem(own, program, (*own[program], added))
    else:
        monkeypatch.setitem(reader_stamp.MODULES, program, tuple(sorted({*reader_stamp.MODULES[program], added})))
    monkeypatch.setattr(rr, '_RUNNING', running_copy(tmp_path, definition))
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        rr.installed_key(ship, program)
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        claim(ship, program, manual=True)
    assert ship.attempts(program) == before, 'no second attempt without a sync'


@pytest.mark.parametrize('program', PROGRAMS)
def test_the_running_definitions_equal_to_the_installed_ones_keep_the_key(ship, tmp_path, monkeypatch, program):
    key = rr.installed_key(ship, program)
    monkeypatch.setattr(rr, '_RUNNING', running_copy(tmp_path, None))
    assert rr.installed_key(ship, program) == key
    mended = changed(source_files(), 'idle.py')  # an installed verdict change still moves the key as it should
    ship.install(mended)
    assert rr.installed_key(ship, program) == framed(program, mended) != key


@pytest.mark.parametrize('program', PROGRAMS)
@pytest.mark.parametrize('definition', rr.MEMBERSHIP)
def test_an_installation_whose_set_definitions_differ_from_the_running_ones_holds(ship, program, definition):
    ship.install(changed(source_files(), definition))
    with pytest.raises(rr.Refused, match=rr.INSTALLED_UNVERIFIED):
        claim(ship, program, manual=True)
    assert ship.attempts(program) == []


# -- the manual entry: one attempt per key ----------------------------------------------------------------------------

@pytest.mark.parametrize('program', PROGRAMS)
def test_one_manual_attempt_per_key_and_a_changed_reader_gives_one_more(ship, program):
    first = framed(program, source_files())
    claim(ship, program, manual=True, run='first')
    assert ship.attempts(program) == [f'{DIGEST}.{first}.json']
    saved = json.loads((ship.runtime / rr.EVIDENCE / program / rr.ATTEMPTS / f'{DIGEST}.{first}.json').read_text())
    assert saved['run'] == 'first' and saved['key'] == first and set(saved) == {'run', 'at', 'key'}
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    reader = next(name for name in reader_stamp.MODULES[program] if name.startswith(f'harness/{program}'))
    ship.install(changed(source_files(), reader))
    claim(ship, program, manual=True, run='second')
    assert len(ship.attempts(program)) == 2
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)


@pytest.mark.parametrize('program', PROGRAMS)
def test_a_mend_where_the_verdict_is_decided_gives_one_more_and_nothing_else_does(ship, program):
    claim(ship, program, manual=True)
    ship.install(source_files(), extra={'status.py': b'# outside every key\n'})  # a sync that leaves the key as it was
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    ship.record(commit='f' * 40)  # another installed commit, the same bytes: neither commit nor instance is in the key
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    verdict = release_sources.REHEARSAL_VERDICT[program][0]  # the adapter: in no reader set
    assert verdict not in reader_stamp.MODULES[program]
    ship.install(changed(source_files(), verdict))
    claim(ship, program, manual=True)
    ship.install(changed(changed(source_files(), verdict), 'idle.py'))
    claim(ship, program, manual=True)
    assert len(ship.attempts(program)) == 3


@pytest.mark.parametrize('program', PROGRAMS)
def test_a_cut_spends_its_key_and_a_rollback_finds_it_again(ship, program):
    claim(ship, program, manual=True)  # and the run is cut there, before any input: nothing more is written
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    mended = changed(source_files(), 'idle.py')
    ship.install(mended)
    claim(ship, program, manual=True)
    ship.install(source_files())  # rolled back to the code of the first attempt
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    ship.install(mended)
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    assert len(ship.attempts(program)) == 2


@pytest.mark.parametrize('entry', [f'{DIGEST}.json.new', f'{DIGEST}.short.json', f'{DIGEST}.{"E" * 64}.json'])
def test_an_attempt_entry_of_no_known_form_holds_a_manual_entry(ship, entry):
    folder = ship.runtime / rr.EVIDENCE / 'codex' / rr.ATTEMPTS
    folder.mkdir(parents=True)
    (folder / entry).write_text('{}')
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        claim(ship, 'codex', manual=True)
    assert ship.attempts('codex') == [entry]


def test_another_digests_attempts_are_no_part(ship):
    folder = ship.runtime / rr.EVIDENCE / 'codex' / rr.ATTEMPTS
    folder.mkdir(parents=True)
    (folder / f'{"9" * 64}.json').write_text('{}')
    assert not rr.attempted(ship.runtime, 'codex', DIGEST)
    claim(ship, 'codex', manual=False)


# -- the attempt made before keys -------------------------------------------------------------------------------------

@pytest.mark.parametrize('program', PROGRAMS)
def test_the_legacy_attempt_counts_at_its_installed_commit_and_stays_untouched(ship, repository, program):
    path = legacy(ship, program, commit=repository.head)
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert rr.legacy_key(ship, program, DIGEST) == framed(program, source_files())
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)
    ship.install(changed(source_files(), 'idle.py'))
    claim(ship, program, manual=True)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before, 'the legacy file is read, never changed'
    assert ship.attempts(program) == sorted([f'{DIGEST}.json', f'{DIGEST}.{rr.installed_key(ship, program)}.json'])


def test_the_legacy_key_is_read_at_its_commit_not_at_the_installed_one(ship, repository):
    old = repository.head
    mended = changed(source_files(), 'idle.py')
    repository.commit(mended)
    legacy(ship, 'codex', commit=old)
    ship.install(mended)
    assert rr.legacy_key(ship, 'codex', DIGEST) == framed('codex', source_files()) != rr.installed_key(ship, 'codex')
    claim(ship, 'codex', manual=True)


def test_historical_code_is_read_and_never_run(ship, repository, tmp_path):
    marker = tmp_path / 'ran'
    poisoned = {**source_files(), 'idle.py': f'open({str(marker)!r}, "w").write("ran")\n'.encode(),
                'release_rehearsal.py': b'raise SystemExit("historical code ran")\n'}
    commit = repository.commit(poisoned)
    legacy(ship, 'codex', commit=commit)
    assert rr.legacy_key(ship, 'codex', DIGEST) == framed('codex', poisoned)
    claim(ship, 'codex', manual=True)
    assert not marker.exists()


@pytest.mark.parametrize('program', PROGRAMS)
@pytest.mark.parametrize('problem', ['no-result', 'run', 'program', 'not-live', 'candidate', 'worktree', 'short-commit',
                                     'unknown-commit', 'module-missing', 'claim-unreadable', 'claim-no-run',
                                     'claim-link', 'result-link', 'no-repository'])
def test_an_unproved_legacy_attempt_holds(ship, repository, monkeypatch, program, problem):
    commit, kind, saved, claim_value, digest = repository.head, 'installed', None, None, DIGEST
    good = dict(run='20261227-010203-abcd', program=program, live=True,
                versions=dict(candidate=dict(identity=dict(manifest_digest=DIGEST, digest_kind='executable-sha256',
                                                           executable_sha256=DIGEST))),
                code=dict(kind='installed', commit=commit))
    if problem == 'no-result':
        saved = False
    elif problem in ('run', 'program', 'not-live'):
        saved = {**good, **{'run': dict(run='20261227-999999-ffff'), 'program': dict(program='pi'),
                            'not-live': dict(live=False)}[problem]}
    elif problem == 'candidate':
        saved = {**good, 'versions': dict(candidate=dict(identity=dict(manifest_digest='d' * 64)))}
    elif problem == 'worktree':
        kind = 'worktree'
    elif problem == 'short-commit':
        commit = repository.head[:12]
    elif problem == 'unknown-commit':
        commit = '0' * 40
    elif problem == 'module-missing':
        (repository.path / 'src' / 'quarterdeck' / 'idle.py').unlink()
        git(repository.path, 'add', '-A')
        git(repository.path, 'commit', '-q', '-m', 'generated')
        commit = git(repository.path, 'rev-parse', 'HEAD')
    elif problem == 'claim-unreadable':
        claim_value = 'not json'
    elif problem == 'claim-no-run':
        claim_value = dict(at='2026-12-27T01:02:03+00:00')
    elif problem == 'no-repository':
        def none(origin=None):
            raise rr.ShipError('no unambiguous local framework checkout')
        monkeypatch.setattr(install, 'source_repo', none)
    path = legacy(ship, program, commit=commit, kind=kind, saved=saved, digest=digest,
                  claim=claim_value if not isinstance(claim_value, str) else {})
    if problem == 'claim-unreadable':
        path.write_text(claim_value)
    elif problem == 'claim-link':
        real = ship.runtime / 'elsewhere.json'  # outside the attempts folder
        path.rename(real)
        path.symlink_to(real)
    elif problem == 'result-link':
        result = ship.runtime / rr.EVIDENCE / program / '20261227-010203-abcd' / 'result.json'
        real = result.with_name('elsewhere.json')
        result.rename(real)
        result.symlink_to(real)
    before = path.read_bytes() if not path.is_symlink() else None
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        rr.legacy_key(ship, program, DIGEST)
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        claim(ship, program, manual=True)
    assert ship.attempts(program) == [f'{DIGEST}.json'], 'nothing is claimed beside an unproved legacy attempt'
    if before is not None:
        assert path.read_bytes() == before


@pytest.mark.parametrize('which', ['claim', 'result'])
def test_a_legacy_file_that_is_not_regular_is_refused_without_waiting(ship, repository, which):
    path = legacy(ship, 'codex', commit=repository.head)
    if which == 'result':
        path = ship.runtime / rr.EVIDENCE / 'codex' / '20261227-010203-abcd' / 'result.json'
    path.unlink()
    os.mkfifo(path, 0o600)  # an open for reading would wait for a writer that never comes
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        rr.legacy_key(ship, 'codex', DIGEST)
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        claim(ship, 'codex', manual=True)


def test_no_legacy_attempt_reads_as_none(ship, repository):
    assert rr.legacy_key(ship, 'codex', DIGEST) is None


# -- every automatic entry holds on any earlier attempt ---------------------------------------------------------------

@pytest.mark.parametrize('program', PROGRAMS)
@pytest.mark.parametrize('earlier', ['legacy', 'keyed', 'cut', 'mended'])
def test_an_automatic_entry_holds_on_any_earlier_attempt_even_after_a_mend(ship, repository, program, earlier):
    if earlier == 'legacy':
        legacy(ship, program, commit=repository.head)
    else:
        claim(ship, program, manual=earlier != 'cut')  # a cut leaves its claim as a manual or a daily one does
    if earlier in ('mended', 'legacy'):
        ship.install(changed(source_files(), 'idle.py'))  # a landed and synced mend: a new key
    before = ship.attempts(program)
    assert rr.attempted(ship.runtime, program, DIGEST) and daily.attempted(ship.runtime, program, DIGEST)
    if program == 'claude':
        assert expiry.attempted(ship.runtime, DIGEST)
    with pytest.raises(rr.Refused, match=rr.SPENT):
        claim(ship, program, manual=False)
    assert ship.attempts(program) == before
    if earlier in ('mended', 'legacy'):
        claim(ship, program, manual=True)  # only the crew's manual GO uses the changed key


@pytest.mark.parametrize('program', PROGRAMS)
def test_an_automatic_entry_with_no_earlier_attempt_claims_its_key(ship, program):
    assert not rr.attempted(ship.runtime, program, DIGEST) and not daily.attempted(ship.runtime, program, DIGEST)
    claim(ship, program, manual=False)
    assert ship.attempts(program) == [f'{DIGEST}.{rr.installed_key(ship, program)}.json']
    with pytest.raises(rr.Refused, match=rr.SAME_READER):
        claim(ship, program, manual=True)


def test_an_attempt_that_comes_beside_an_automatic_claim_spends_it(ship, monkeypatch):
    real = rr.installed_key

    def beside(origin, program):
        key = real(origin, program)
        folder = origin.runtime / rr.EVIDENCE / program / rr.ATTEMPTS
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{DIGEST}.{"0" * 64}.json').write_text('{}')  # a manual entry claimed in the meantime
        return key
    monkeypatch.setattr(rr, 'installed_key', beside)
    with pytest.raises(rr.Refused, match=rr.SPENT):
        claim(ship, 'codex', manual=False)
    assert len(ship.attempts('codex')) == 2, 'its own claim stands, spent, and nothing is typed'


def test_an_unreadable_attempts_folder_is_never_read_as_none(ship, monkeypatch):
    folder = ship.runtime / rr.EVIDENCE / 'codex' / rr.ATTEMPTS
    listdir = os.listdir

    def unreadable(target='.'):
        if isinstance(target, (str, Path)) and Path(target) == folder:
            raise PermissionError('generated')
        return listdir(target)
    monkeypatch.setattr(rr.os, 'listdir', unreadable)
    with pytest.raises(OSError):
        rr.attempted(ship.runtime, 'codex', DIGEST)
    assert daily.attempted(ship.runtime, 'codex', DIGEST)
    with pytest.raises(rr.Refused, match=rr.SPENT):
        claim(ship, 'codex', manual=False)
    with pytest.raises(rr.Refused, match=rr.UNVERIFIED):
        claim(ship, 'codex', manual=True)


# -- the entries that choose manual or automatic ----------------------------------------------------------------------

def test_only_the_command_passes_manual(ship, monkeypatch):
    from argparse import Namespace
    from quarterdeck import cli
    seen = []

    def rehearse(*args, **kwargs):
        seen.append(kwargs.get('manual'))
        return rr.Result('generated', 'codex', False, held='generated')
    monkeypatch.setattr(rr, 'rehearse', rehearse)
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    cli.cmd_rehearse(Namespace(program='codex', candidate=DIGEST, baseline='d' * 64, live=True, to=None, re=None))
    assert seen == [True]
    gate = rr.LiveGate(ship, None, rr.Result('generated', 'codex', True), SimpleNamespace(digest=DIGEST), None)
    assert gate.manual is False, 'a gate is automatic unless the command says otherwise'


def test_the_daily_run_is_automatic(monkeypatch):
    seen = []
    monkeypatch.setattr(rr, 'rehearse', lambda *args, **kwargs: seen.append(kwargs.get('manual', False)))
    daily.live_run(SimpleNamespace(), 'codex')(SimpleNamespace(digest=DIGEST), SimpleNamespace(digest='d' * 64))
    assert seen == [False]

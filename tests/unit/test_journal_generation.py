"""The journal generation floor at the one boundary every change of active copy passes.

A synthetic git repository stands in for the incident: its first commit stands for 7490b2fa, which cannot read
settled refusal events; the next for f41bc4a89, the first that reads them; then a later copy that predates the guard,
and a guarded copy. Installed copies are inert files plus the archived package, so their recorded digests bind them
to their commits exactly as on a ship. No environment, service or network is used.
"""

import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest

from quarterdeck import copy_state, install, journal_generation as jg, trusted_files
from quarterdeck.ship import ShipError
from tests.unit.own_copy_synthetic import inert_copy, snapshot, transaction, vessel  # noqa: F401

REAL_POPEN = subprocess.Popen
REAL_TAR_OPEN = tarfile.open


def run_real(argv, env=None, check=False):
    """git for the stand-in checkout, past the transaction fixture's guard on new processes."""
    with REAL_POPEN(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
        out, err = process.communicate(timeout=60)
    done = subprocess.CompletedProcess(argv, process.returncode, out, err)
    if check:
        done.check_returncode()
    return done
STAMP = '2026-12-09T00:00:00+00:00'
SETTLED_JOURNAL = {
    'format': 1, 'seat': 'worker', 'events': [
        {'stage': 'held', 'launch': {'pane': '%1', 'pid': 11, 'at': STAMP}, 'record': '/synthetic/record',
         'turn': None, 'quarantined': [], 'notices': []},
        {'stage': 'settled', 'launch': {'pane': '%1', 'pid': 11, 'at': STAMP}, 'record': '/synthetic/record',
         'turn': None, 'quarantined': [], 'notices': [], 'later': {}},
    ]}


def git(repo, *args):
    done = run_real(['git', '-C', str(repo), *args], check=True,
                    env={'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1', 'HOME': str(repo),
                         'PATH': '/usr/bin:/bin', 'GIT_AUTHOR_NAME': 's', 'GIT_AUTHOR_EMAIL': 's@invalid',
                         'GIT_COMMITTER_NAME': 's', 'GIT_COMMITTER_EMAIL': 's@invalid',
                         'GIT_AUTHOR_DATE': STAMP, 'GIT_COMMITTER_DATE': STAMP})
    return done.stdout


GUARD = 'READS = {reads}\nWRITES = {writes}\n'


class History:
    """Commits: old (cannot read settled), first (first reader), legacy (later, no guard), guard, then extras."""

    def __init__(self, root):
        self.repo = root / 'source'
        package = self.repo / 'src/quarterdeck'
        package.mkdir(parents=True)
        git(self.repo, 'init', '-q', '-b', 'main')
        self.commits = {}
        self.commit('old', {'refusal.py': "STAGES = ('claimed', 'launched', 'held', 'noted')\n"})
        self.commit('first', {'refusal.py': "STAGES = ('claimed', 'launched', 'held', 'noted', 'settled')\n"})
        self.commit('legacy', {'other.py': 'LATER = True\n'})
        self.commit('guard', {'journal_generation.py': GUARD.format(reads=1, writes=1)})

    def commit(self, name, files):
        for relative, text in files.items():
            (self.repo / 'src/quarterdeck' / relative).write_text(text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', name)
        self.commits[name] = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        return self.commits[name]

    def archive(self, name):
        return git(self.repo, 'archive', '--format=tar', self.commits[name])

    def package(self, root, commit):
        """Put the commit's own archived package in a copy, replacing any other."""
        package = root / 'lib/python3.12/site-packages/quarterdeck'
        shutil.rmtree(package, ignore_errors=True)
        package.mkdir(parents=True)
        content = git(self.repo, 'archive', '--format=tar', commit, 'src/quarterdeck')
        with REAL_TAR_OPEN(fileobj=io.BytesIO(content)) as archive:
            for member in archive.getmembers():
                if member.isfile():
                    (package / Path(member.name).relative_to('src/quarterdeck')).write_bytes(
                        archive.extractfile(member).read())
        return package

    def install(self, root, name, label):
        """An inert copy whose package is the commit's own archived package, with its recorded fact."""
        inert_copy(root, label)
        package = self.package(root, self.commits[name])
        instance = (name.encode().hex() + '0' * 32)[:32]
        fact = dict(commit=self.commits[name], ref=name, at=STAMP, proof='good', instance=instance,
                    package_digest=copy_state.package_digest(package), have_laws=True)
        (root / copy_state.MARKER).write_text(json.dumps(dict(commit=fact['commit'], instance=instance)))
        return fact


@pytest.fixture
def history(tmp_path, monkeypatch):
    found = History(tmp_path)
    monkeypatch.setattr(jg, 'FIRST_READERS', {1: found.commits['first']})
    monkeypatch.setattr(jg, '_git', lambda repo, *args: run_real(['git', '-C', str(repo), *args]))
    return found


@pytest.fixture
def ship_tx(transaction, history, monkeypatch):
    """The synthetic transaction, reading real archives and the stand-in checkout."""
    monkeypatch.setattr(tarfile, 'open', REAL_TAR_OPEN)
    monkeypatch.setattr(install, 'source_repo', lambda selected: history.repo)
    return transaction


def settle_on_disk(runtime, seat='worker'):
    folder = trusted_files.root(runtime) / seat
    folder.mkdir(parents=True, exist_ok=True)
    (folder / jg.REFUSAL_JOURNAL).write_text(json.dumps(SETTLED_JOURNAL, indent=2) + '\n')
    return folder / jg.REFUSAL_JOURNAL


def seat_copies(tx, history, live, previous=None):
    runtime = tx.ship.runtime
    current = history.install(runtime / 'venv', live, 'original')
    kept = history.install(runtime / 'venv.prev', previous, 'previous') if previous else None
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / 'installed.json').write_text(json.dumps(dict(
        format=1, current=current, previous_copy=kept, pending=None, last_failure=None)) + '\n')
    return current, kept


# -- declarations and the floor -----------------------------------------------------------------------------


def test_this_copy_declares_one_literal_generation_it_reads_and_writes():
    source = Path(jg.__file__).read_bytes()
    assert jg.declared(source) == (jg.READS, jg.WRITES) == (1, 1)
    assert jg.FORMS[1] == 'settled refusal events'
    assert jg.FIRST_READERS[1] == 'f41bc4a89850396a463970c2a984e4bef0626ef3'
    for text in ('READS = 1\n', 'READS = 1\nWRITES = 2\n', 'READS = 1\nWRITES = int(1)\n',
                 'READS = 1\nWRITES = 1\nWRITES = 0\n', "READS = '1'\nWRITES = 1\n"):
        with pytest.raises(ValueError):
            jg.declared(text)


def test_no_floor_file_is_the_base_and_a_damaged_one_is_never_taken_for_it(tmp_path):
    assert jg.read(tmp_path)['floor'] == jg.BASE
    for text in ('not json', '{}', json.dumps(dict(format=1, floor=1, entries=[], copies=[]))):
        jg.path(tmp_path).write_text(text)
        with pytest.raises(jg.FloorError):
            jg.read(tmp_path)
    assert 'unreadable' in jg.doctor(tmp_path)


def test_settled_refusal_events_on_disk_seed_generation_one_and_the_floor_never_falls(tmp_path):
    runtime = tmp_path / 'runtime'
    folder = trusted_files.root(runtime) / 'worker'
    folder.mkdir(parents=True)
    unsettled = dict(SETTLED_JOURNAL, events=SETTLED_JOURNAL['events'][:1])
    (folder / jg.REFUSAL_JOURNAL).write_text(json.dumps(unsettled))
    assert jg.seed(runtime)['floor'] == jg.BASE and not jg.path(runtime).exists()
    journal = settle_on_disk(runtime)
    before = journal.read_bytes()
    data = jg.seed(runtime)
    assert data['floor'] == 1
    assert data['entries'] == [dict(generation=1, form='settled refusal events', by='seed', commit=None,
                                    at=data['entries'][0]['at'])]
    assert journal.read_bytes() == before  # the journal itself is never rewritten
    assert jg.raise_for_writer(runtime, 0, None)['floor'] == 1
    journal.write_bytes(b'{"format": 1, "events": [{"stage": "settled", damaged')
    jg.path(runtime).unlink()
    assert jg.seed(runtime)['floor'] == 1  # damage never hides the form


# -- what a copy proves -------------------------------------------------------------------------------------


def test_pre_guard_support_is_ancestry_bound_to_the_recorded_package(tmp_path, history):
    first = history.install(tmp_path / 'first', 'first', 'first')
    old = history.install(tmp_path / 'old', 'old', 'old')
    legacy = history.install(tmp_path / 'legacy', 'legacy', 'legacy')
    guard = history.install(tmp_path / 'guard', 'guard', 'guard')
    assert jg.of_copy(tmp_path / 'first', first, history.repo).reads == 1
    assert jg.of_copy(tmp_path / 'legacy', legacy, history.repo) == jg.Support(
        1, 1, False, 'ancestry of a copy older than the guard')
    assert jg.of_copy(tmp_path / 'old', old, history.repo).reads == 0
    assert jg.of_copy(tmp_path / 'guard', guard, None) == jg.Support(1, 1, True, 'declared in the installed package')
    # A copied or stale claim gets no more trust than any other copy fact.
    assert jg.of_copy(tmp_path / 'old', dict(old, commit=legacy['commit']), history.repo).reads is None
    claimed = dict(old, commit=legacy['commit'], package_digest=legacy['package_digest'])
    (tmp_path / 'old' / copy_state.MARKER).write_text(json.dumps(dict(commit=legacy['commit'],
                                                                      instance=old['instance'])))
    assert jg.of_copy(tmp_path / 'old', claimed, history.repo).proof == (
        'the installed package differs from its recorded digest')
    assert jg.of_copy(tmp_path / 'legacy', legacy, None).reads is None
    assert jg.of_copy(tmp_path / 'legacy', {k: v for k, v in legacy.items() if k not in ('instance', 'package_digest')},
                      history.repo).proof == 'the copy has no recorded package digest'


def test_archive_support_is_read_from_the_archive_the_installer_unpacks(history):
    assert jg.of_archive(history.repo, history.commits['guard'], history.archive('guard')).guarded
    assert jg.of_archive(history.repo, history.commits['old'], history.archive('old')).reads == 0
    assert jg.of_archive(history.repo, history.commits['legacy'], history.archive('legacy')).reads == 1
    assert jg.of_archive(None, history.commits['legacy'], history.archive('legacy')).reads is None


@pytest.mark.parametrize('text', ['READS = 1\n', 'READS = 2\nWRITES = 3\n', 'not python ('])
def test_a_malformed_declaration_is_never_read_as_a_legacy_copy(tmp_path, history, text):
    broken = history.commit('broken', {'journal_generation.py': text})
    assert jg.of_archive(history.repo, broken, history.archive('broken')) == jg.Support(None, None, False,
                                                                                         jg.MALFORMED)
    fact = history.install(tmp_path / 'broken', 'broken', 'broken')
    assert jg.of_copy(tmp_path / 'broken', fact, history.repo).proof == jg.MALFORMED
    assert jg.of_fact(fact, history.repo).proof == jg.MALFORMED
    assert 'malformed' in jg.refusal(1, broken, jg.of_fact(fact, history.repo), jg.read(tmp_path), history.repo)


def test_floor_one_admits_a_proved_legacy_reader_and_every_higher_floor_needs_the_guard():
    legacy, guarded = jg.Support(1, 1, False, 'x'), jg.Support(2, 1, True, 'x')
    assert legacy.enforces(0) and legacy.enforces(1) and not legacy.enforces(2)
    assert jg.Support(2, 2, False, 'x').enforces(1) and not jg.Support(2, 2, False, 'x').enforces(2)
    assert guarded.enforces(2) and not guarded.enforces(3)
    assert jg.Support(None, None, False, 'x').enforces(0) and not jg.Support(None, None, False, 'x').enforces(1)


def test_way_out_names_the_newest_recorded_compatible_ancestor_or_a_proved_forward_copy(tmp_path, history):
    newer = history.commit('newer', {'later.py': 'X = 1\n'})
    copies = [dict(commit=history.commits[name], reads=reads, writes=reads, guarded=guarded, at=STAMP)
              for name, reads, guarded in (('old', 0, False), ('legacy', 1, False), ('guard', 1, True))]
    data = dict(format=1, floor=1, entries=[], copies=copies)
    assert jg.way_out(data, 1, newer, history.repo) == (
        f'the newest recorded compatible copy older than the target is {history.commits["guard"][:12]}')
    assert jg.way_out(data, 1, history.commits['old'], history.repo) == (
        'no recorded compatible copy is older than the target; sync forward to the proved compatible copy '
        f'{history.commits["guard"][:12]}')
    assert jg.way_out(data, 2, newer, history.repo) == (
        'no recorded compatible copy is older than the target; no proved compatible copy is recorded, '
        'so stay on the running copy or sync a guarded one')


# -- the common boundary --------------------------------------------------------------------------------------


@pytest.mark.parametrize('route', ['explicit target', 'checkout head'])
def test_incident_target_is_refused_with_its_generation_before_any_copy_or_journal_changes(
        ship_tx, history, monkeypatch, route):
    tx = ship_tx
    tx.running = True
    seat_copies(tx, history, 'guard')
    journal = settle_on_disk(tx.ship.runtime)
    journal_bytes, live = journal.read_bytes(), snapshot(tx.ship.runtime / 'venv')
    record = (tx.ship.runtime / 'installed.json').read_bytes()
    old = history.commits['old']
    tx.commit = old
    archive = install.SyncArchive(old, history.archive('old'), False)
    kwargs = dict(target=(history.repo, old)) if route == 'explicit target' else {}
    monkeypatch.setattr(install, 'sync_archive', lambda repo, commit: archive)
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, **kwargs)
    words = str(refused.value)
    assert words == (
        'refused before any copy change: this runtime needs a copy that reads journal generation 1 '
        f'(settled refusal events) and enforces it; target {old[:12]} reads generation 0, writes 0, '
        'predates the guard, so it enforces no floor (ancestry of a copy older than the guard); '
        'no recorded compatible copy is older than the target; '
        f'sync forward to the proved compatible copy {history.commits["guard"][:12]}')
    assert tx.running and not tx.named('stop') and not tx.named('start') and not tx.named('extract')
    assert journal.read_bytes() == journal_bytes and snapshot(tx.ship.runtime / 'venv') == live
    assert (tx.ship.runtime / 'installed.json').read_bytes() == record
    assert not (tx.ship.runtime / 'upgrade').exists() and not (tx.ship.runtime / 'venv.backup').exists()
    floor = jg.read(tx.ship.runtime)
    assert floor['floor'] == 1 and [entry['by'] for entry in floor['entries']] == ['seed']


def test_back_to_the_incident_target_is_refused_and_a_compatible_back_still_goes(ship_tx, history):
    tx = ship_tx
    seat_copies(tx, history, 'guard', 'old')
    settle_on_disk(tx.ship.runtime)
    before = snapshot(tx.ship.runtime)
    with pytest.raises(ShipError, match=f'target {history.commits["old"][:12]} reads generation 0'):
        install.upgrade(tx.ship, back=True)
    after = snapshot(tx.ship.runtime)
    assert {path for path in after if after[path] != before.get(path)} == {jg.FILE}
    assert not tx.named('stop') and not tx.named('proof')


def test_one_step_rollback_from_the_first_guarded_copy_to_its_proved_legacy_predecessor_at_floor_one(
        ship_tx, history):
    tx = ship_tx
    tx.running = True
    current, kept = seat_copies(tx, history, 'guard', 'legacy')
    settle_on_disk(tx.ship.runtime)
    jg.raise_for_writer(tx.ship.runtime, 1, current['commit'])  # the first guarded install published floor 1
    proofs = install.upgrade(tx.ship, back=True)
    assert any(f'returned {kept["commit"][:7]} at runtime/venv' in line for line in proofs)
    assert tx.named('start') == [('start', 'previous')]
    data = tx.read()
    assert (data['current']['commit'], data['previous_copy']['commit']) == (kept['commit'], current['commit'])
    floor = jg.read(tx.ship.runtime)
    assert floor['floor'] == 1
    assert {entry['commit']: (entry['reads'], entry['guarded']) for entry in floor['copies']} == {
        current['commit']: (1, True), kept['commit']: (1, False)}
    # From the legacy copy, the next one-step rollback returns to the guarded copy, which stays proved.
    assert jg.of_copy(tx.ship.runtime / 'venv.prev', data['previous_copy'], None).guarded


@pytest.mark.parametrize('legacy_reads', [1, 2])
def test_floor_two_refuses_a_proved_pre_guard_reader(ship_tx, history, monkeypatch, legacy_reads):
    """Above generation 1 reading is not enough: a pre-guard copy that reads generation 2 is refused as well."""
    tx = ship_tx
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    if legacy_reads == 2:
        monkeypatch.setitem(jg.FIRST_READERS, 2, history.commits['legacy'])
    history.commit('second', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    current, kept = seat_copies(tx, history, 'second', 'legacy')
    jg.raise_for_writer(tx.ship.runtime, 2, current['commit'])
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, back=True)
    assert (f'reads journal generation 2 (synthetic second form) and enforces it; target {kept["commit"][:12]} '
            f'reads generation {legacy_reads}, writes {legacy_reads}, predates the guard, so it enforces no floor'
            ) in str(refused.value)
    assert tx.read()['current']['commit'] == current['commit'] and not tx.named('stop')


def test_unreadable_floor_refuses_every_copy_change(ship_tx, history):
    tx = ship_tx
    seat_copies(tx, history, 'guard', 'legacy')
    jg.path(tx.ship.runtime).write_text('{damaged')
    with pytest.raises(ShipError, match='journal generation floor is unreadable; no copy operation attempted'):
        install.upgrade(tx.ship, back=True)
    assert tx.read()['pending'] is None and not tx.named('stop')


def test_a_guarded_writer_publishes_its_floor_before_its_service_starts(ship_tx, history, monkeypatch):
    tx = ship_tx
    tx.running = True
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    seat_copies(tx, history, 'guard', 'legacy')
    newer = history.commit('second', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    tx.commit = newer
    seen = []
    start = tx.start

    def observed(ship, **kwargs):
        seen.append((jg.read(ship.runtime)['floor'], tx.read()['pending']['journal']['raised']))
        return start(ship, **kwargs)

    monkeypatch.setattr(install.servicectl, 'start', observed)
    install.upgrade(tx.ship, target=(history.repo, newer),
                    archive=install.SyncArchive(newer, history.archive('second'), False))
    assert seen == [(2, True)]
    floor = jg.read(tx.ship.runtime)
    # The copy in charge is a proved writer of generation 1 first; the target's raise follows.
    assert [(entry['generation'], entry['by'], entry['commit']) for entry in floor['entries']] == [
        (1, 'writer', history.commits['guard']), (2, 'writer', newer)]
    assert {entry['commit'] for entry in floor['copies']} >= {newer, history.commits['guard']}


# -- recovery after a newly published floor --------------------------------------------------------------------


def back_onto_writer(tx, history, monkeypatch, *, earlier_reads):
    """The live copy reads ``earlier_reads``; the kept copy writes generation 2; its startup fails."""
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    history.commit('earlier', {'journal_generation.py': GUARD.format(reads=earlier_reads, writes=1)})
    history.commit('writer', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    current, kept = seat_copies(tx, history, 'earlier', 'writer')
    settle_on_disk(tx.ship.runtime)
    tx.running = True

    def start(ship, **kwargs):
        content = (ship.runtime / 'venv/content.txt').read_text()
        tx.calls.append(('start', content))
        if content == 'previous':
            raise ShipError('synthetic startup of the writer failed')
        tx.running = True
        return 'synthetic service started'

    monkeypatch.setattr(install.servicectl, 'start', start)
    return current, kept


def test_failed_startup_restores_a_reader_first_earlier_copy_and_keeps_the_raised_floor(
        ship_tx, history, monkeypatch):
    tx = ship_tx
    current, kept = back_onto_writer(tx, history, monkeypatch, earlier_reads=2)
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship, back=True)
    assert tx.read()['current']['commit'] == current['commit'] and tx.read()['pending'] is None
    assert tx.named('start') == [('start', 'previous'), ('start', 'original')] and tx.running
    assert jg.read(tx.ship.runtime)['floor'] == 2


def test_failed_startup_never_restores_a_copy_that_cannot_read_the_new_floor(ship_tx, history, monkeypatch):
    tx = ship_tx
    current, kept = back_onto_writer(tx, history, monkeypatch, earlier_reads=1)
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, back=True)
    words = str(refused.value)
    assert 'copy operation failed during target_ready' in words
    assert (f'the earlier copy {current["commit"][:12]} reads generation 1, writes 1, enforces the floor '
            '(declared in the installed package), so no earlier copy can be put back in charge of journal '
            'generation 2'
            ) in words
    assert f'the proved {kept["commit"][:12]} stays selected with its service stopped; qd up starts it' in words
    assert 'service started' not in words and 'restored' not in words.replace('was not restored', '')
    data = tx.read()
    assert (data['current']['commit'], data['previous_copy']['commit'], data['pending']) == (
        kept['commit'], current['commit'], None)
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'previous'
    assert tx.named('start') == [('start', 'previous')] and tx.running is False
    assert data['last_failure']['phase'] == 'target_ready'
    # The control plane left in charge is guarded and proved, and the way back refuses the incompatible copy.
    assert jg.of_copy(tx.ship.runtime / 'venv', data['current'], None).enforces(2)


@pytest.mark.parametrize('earlier_reads, kept', [(2, 'earlier'), (1, 'writer')])
def test_interrupted_activation_after_the_raise_recovers_by_the_floor(ship_tx, history, monkeypatch,
                                                                     earlier_reads, kept):
    tx = ship_tx
    current, writer = back_onto_writer(tx, history, monkeypatch, earlier_reads=earlier_reads)
    raised = jg.raise_for_writer

    def cut(runtime, generation, commit):
        found = raised(runtime, generation, commit)
        if generation == 2:
            raise KeyboardInterrupt  # the floor is durable; target_ready was never written
        return found

    monkeypatch.setattr(jg, 'raise_for_writer', cut)
    with pytest.raises(KeyboardInterrupt):
        install.upgrade(tx.ship, back=True)
    assert tx.read()['pending']['journal']['raised'] and tx.read()['pending']['phase'] == 'proving'
    monkeypatch.setattr(jg, 'raise_for_writer', raised)
    if kept == 'earlier':
        assert install.recover(tx.ship)[0] == 'interrupted copy operation undone; earlier copy restored'
        assert tx.read()['current']['commit'] == current['commit']
    else:
        with pytest.raises(install.SettledForward, match='stays selected with its service stopped'):
            install.recover(tx.ship)
        assert tx.read()['current']['commit'] == writer['commit'] and tx.read()['pending'] is None
        assert tx.running is False
    assert jg.read(tx.ship.runtime)['floor'] == 2


def test_a_service_publishes_its_own_writes_before_it_writes(tmp_path, monkeypatch):
    ship = type('Ship', (), dict(runtime=tmp_path, folder=tmp_path, code=None))()
    install._start_writer(ship)
    assert jg.read(tmp_path)['entries'][0]['by'] == 'writer' and jg.read(tmp_path)['floor'] == jg.WRITES
    jg.path(tmp_path).write_text('{damaged')
    with pytest.raises(ShipError, match='no service constructed'):
        install._start_writer(ship)


# -- boundary cases -------------------------------------------------------------------------------------------


def real_packages(tx, history, monkeypatch, commit):
    """A sync whose fake build installs the commit's own package, and a proof that records its digest."""
    run = tx.run

    def installing(argv, doing, **kwargs):
        done = run(argv, doing, **kwargs)
        if argv[1:3] == ['-m', 'pip']:
            history.package(tx.ship.runtime / 'venv.backup', commit)
        return done

    def proof(ship, selected):
        live = ship.runtime / 'venv'
        tx.calls.append(('proof', live.name, selected['commit'], (live / 'content.txt').read_text()))
        selected.update(proof='good', safety=None, package_digest=copy_state.package_digest(
            live / 'lib/python3.12/site-packages/quarterdeck'))
        return 'synthetic-version', []

    monkeypatch.setattr(install, '_run', installing)
    monkeypatch.setattr(install, '_proof', proof)


def test_a_proved_historical_writer_raises_the_floor_before_any_of_its_rows_reach_disk(ship_tx, history):
    tx = ship_tx
    current, _ = seat_copies(tx, history, 'legacy')
    old = history.commits['old']
    with pytest.raises(ShipError, match=f'reads journal generation 1 .settled refusal events. and enforces it; '
                                        f'target {old[:12]} reads generation 0'):
        install.upgrade(tx.ship, target=(history.repo, old),
                        archive=install.SyncArchive(old, history.archive('old'), False))
    assert not (trusted_files.root(tx.ship.runtime)).exists()
    assert [(entry['generation'], entry['by'], entry['commit']) for entry in jg.read(tx.ship.runtime)['entries']] == [
        (1, 'writer', current['commit'])]


def test_recovery_without_the_journal_adjunct_rechecks_the_persisted_floor(ship_tx, history, monkeypatch):
    """An operation journalled without the gate, as an older installer writes it, whose target's own service
    published a higher floor at startup before failing."""
    tx = ship_tx
    current, kept = back_onto_writer(tx, history, monkeypatch, earlier_reads=1)
    monkeypatch.setattr(install, '_journal_gate', lambda *args, **kwargs: None)

    def start(ship, **kwargs):
        tx.calls.append(('start', (ship.runtime / 'venv/content.txt').read_text()))
        jg.raise_for_writer(ship.runtime, 2, kept['commit'])
        raise ShipError('synthetic startup of the writer failed after it published its floor')

    monkeypatch.setattr(install.servicectl, 'start', start)
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, back=True)
    assert (f'the earlier copy {current["commit"][:12]} reads generation 1, writes 1, enforces the floor '
            '(declared at its recorded commit)') in str(refused.value)
    assert tx.read()['current']['commit'] == kept['commit'] and tx.read()['pending'] is None
    assert tx.running is False


def test_recovery_returns_to_a_compatible_retained_previous_copy_when_the_earlier_one_cannot_read(
        ship_tx, history, monkeypatch):
    tx = ship_tx
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    history.commit('reader', {'journal_generation.py': GUARD.format(reads=2, writes=1)})
    history.commit('earlier', {'journal_generation.py': GUARD.format(reads=1, writes=1)})
    writer = history.commit('writer', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    current, kept = seat_copies(tx, history, 'earlier', 'reader')
    settle_on_disk(tx.ship.runtime)
    real_packages(tx, history, monkeypatch, writer)
    tx.running, tx.failure, tx.commit = True, 'start', writer
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, target=(history.repo, writer),
                        archive=install.SyncArchive(writer, history.archive('writer'), False))
    words = str(refused.value)
    assert f'qd sync --back returns to the compatible retained copy {kept["commit"][:12]}; returned to it' in words
    assert 'service not running; qd up starts it' in words
    data = tx.read()
    assert (data['current']['commit'], data['previous_copy']['commit'], data['pending']) == (
        kept['commit'], writer, None)
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'previous'
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'new candidate'
    assert not (tx.ship.runtime / 'venv.backup').exists()  # the copy that cannot read generation 2 is gone
    assert tx.running is False and jg.read(tx.ship.runtime)['floor'] == 2


def test_a_service_proves_it_reads_the_floor_before_it_starts_or_restarts(tmp_path, monkeypatch):
    ship = type('Ship', (), dict(runtime=tmp_path, folder=tmp_path, code=None))()
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    install._start_writer(ship)
    install._start_writer(ship)  # a restart publishes nothing new and passes again
    assert len(jg.read(tmp_path)['entries']) == 1
    jg.raise_for_writer(tmp_path, 2, None)
    with pytest.raises(ShipError, match='reads journal generation 1, below the floor 2 of this runtime; '
                                        'no service constructed'):
        install._start_writer(ship)


def test_the_floor_is_published_with_the_refusal_journals_storage_barrier(tmp_path, monkeypatch):
    forced = []
    monkeypatch.setattr(jg.durable, '_replace_law_record', lambda path, text: forced.append(path))
    monkeypatch.setattr(jg.durable, 'replace_file', lambda *args, **kwargs: pytest.fail('unforced floor write'))
    jg.raise_for_writer(tmp_path, 1, None)
    assert forced == [jg.path(tmp_path)]


def test_the_return_to_a_retained_copy_is_bound_to_the_copy_recovery_chose(ship_tx, history, monkeypatch):
    """A different sync replaces the previous slot between the recovery and its return: nothing is returned."""
    tx = ship_tx
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    history.commit('reader', {'journal_generation.py': GUARD.format(reads=2, writes=1)})
    history.commit('earlier', {'journal_generation.py': GUARD.format(reads=1, writes=1)})
    writer = history.commit('writer', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    seat_copies(tx, history, 'earlier', 'reader')
    settle_on_disk(tx.ship.runtime)
    real_packages(tx, history, monkeypatch, writer)
    tx.running, tx.failure, tx.commit = True, 'start', writer
    inner, seen = install._upgrade, []

    def interleaved(ship, *args, **kwargs):
        if kwargs.get('back'):
            seen.append(kwargs['expect_previous'])
            slot = ship.runtime / 'venv.prev'
            shutil.copytree(slot, ship.runtime / 'replacement', symlinks=True)
            shutil.rmtree(slot)
            (ship.runtime / 'replacement').rename(slot)  # same contents, another directory
        return inner(ship, *args, **kwargs)

    monkeypatch.setattr(install, '_upgrade', interleaved)
    with pytest.raises(ShipError) as refused:
        install.upgrade(tx.ship, target=(history.repo, writer),
                        archive=install.SyncArchive(writer, history.archive('writer'), False))
    assert seen and seen[0]['fact']['commit'] == history.commits['reader']
    assert 'the return to it failed: the retained previous copy changed after recovery selected it' in str(
        refused.value)
    assert tx.read()['current']['commit'] == writer and tx.running is False
    with pytest.raises(ShipError, match='a bound previous copy is returned to only by --back'):
        install._upgrade(tx.ship, expect_previous=seen[0])


@pytest.mark.parametrize('live, kept, bumped', [('earlier', 'writer', 3), ('legacy', 'guard', 2)])
@pytest.mark.parametrize('bootstrap', [False, True])
def test_a_copy_already_restored_is_proved_again_before_its_restart(ship_tx, history, monkeypatch,
                                                                     live, kept, bumped, bootstrap):
    """A journal left marked restored, in the format written before the gate, is not restarted on a copy that
    cannot read the floor as it now stands: guarded or older than the guard alike."""
    tx = ship_tx
    monkeypatch.setitem(jg.FORMS, 2, 'synthetic second form')
    monkeypatch.setitem(jg.FORMS, 3, 'synthetic third form')
    history.commit('earlier', {'journal_generation.py': GUARD.format(reads=2, writes=1)})
    history.commit('writer', {'journal_generation.py': GUARD.format(reads=2, writes=2)})
    current, _ = seat_copies(tx, history, live, kept)
    settle_on_disk(tx.ship.runtime)
    tx.running = True

    def start(ship, **kwargs):
        content = (ship.runtime / 'venv/content.txt').read_text()
        tx.calls.append(('start', content))
        if content == 'previous':
            raise ShipError('synthetic startup of the kept copy failed')
        if len(tx.named('start')) == 2:
            raise KeyboardInterrupt  # the first restart of the restored copy is cut short
        return 'synthetic service started'

    monkeypatch.setattr(install.servicectl, 'start', start)
    with pytest.raises(KeyboardInterrupt):
        install.upgrade(tx.ship, back=True)
    data = tx.read()
    assert data['pending']['restored'] and data['current']['commit'] == current['commit']
    data['pending'].pop('journal')  # as an installer older than the gate journals it
    (tx.ship.runtime / 'installed.json').write_text(json.dumps(data) + '\n')
    jg.raise_for_writer(tx.ship.runtime, bumped, None)
    starts = list(tx.named('start'))
    with pytest.raises(install.HeldDown) as held:
        if bootstrap:
            install._recover(tx.ship, install._state(tx.ship.runtime), bootstrap=True)
        else:
            install.recover(tx.ship)
    guard = 'predates the guard, so it enforces no floor' if live == 'legacy' else 'enforces the floor'
    assert (f'earlier copy restored, but the restored copy {current["commit"][:12]} reads generation '
            f'{2 if live == "earlier" else 1}') in str(held.value)
    assert guard in str(held.value) and f'the floor is journal generation {bumped}' in str(held.value)
    assert 'its service was not restarted' in str(held.value)
    assert tx.named('start') == starts and tx.read()['pending'] is None
    assert tx.read()['current']['commit'] == current['commit']

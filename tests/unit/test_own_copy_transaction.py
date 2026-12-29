"""Synthetic functional transactions; proof and process internals are separate gates."""

import json
from datetime import datetime
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, doctor, install
from quarterdeck.ship import ShipError
from tests.unit.own_copy_synthetic import (
    NEW, OLD, OLDER, fact, snapshot, transaction, unexpected, vessel,
)


def test_first_install_returns_nonempty_proof_at_canonical_path(transaction):
    tx = transaction
    proofs = install.upgrade(tx.ship)
    assert proofs
    assert any(f'installed {NEW[:7]} at runtime/venv' in line for line in proofs)
    assert any('no proven previous copy' in line for line in proofs)
    assert len(tx.named('environment')) == len(tx.named('install')) == len(tx.named('proof')) == 1
    assert tx.named('proof')[0][1] == 'venv'
    assert tx.named('start') == tx.named('stop') == tx.named('copy') == []
    assert tx.read()['current']['commit'] == NEW
    assert tx.read()['pending'] is None
    assert not (tx.ship.runtime / 'venv.prev').exists()
    assert not (tx.ship.runtime / 'venv.backup').exists()


# Every phase a sync can fail in, with the failure that stops it there; 'start' and 'rebrief' need a running ship.
PHASES = [('archive', 'preparing'), ('declaration', 'preparing'), ('stop', 'stopping'),
          ('snapshot', 'snapshotting'), ('copy', 'backing_up'), ('install', 'installing'),
          ('resources', 'resources'), ('proof', 'proving'), ('start', 'target_ready'),
          ('rebrief', 'target_ready')]


@pytest.mark.parametrize('failure, phase, running', [
    (failure, phase, running) for failure, phase in PHASES for running in (False, True)
    if running or failure not in ('stop', 'start')])  # a stopped ship is neither stopped nor started
def test_failed_sync_keeps_both_copies_and_their_record_and_back_still_returns(transaction, failure, phase, running):
    tx = transaction
    tx.seed(previous=True)
    live, previous = snapshot(tx.ship.runtime / 'venv'), snapshot(tx.ship.runtime / 'venv.prev')
    record = tx.read()
    tx.running, tx.failure = running, failure
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship)
    assert snapshot(tx.ship.runtime / 'venv') == live
    assert snapshot(tx.ship.runtime / 'venv.prev') == previous
    assert not (tx.ship.runtime / 'venv.backup').exists() and not (tx.ship.runtime / 'venv.swap').exists()
    assert not (tx.ship.runtime / 'upgrade').exists()
    data = tx.read()
    assert (data['current'], data['previous_copy'], data['pending']) == (
        record['current'], record['previous_copy'], record['pending'])
    assert data['last_failure']['phase'] == phase  # the one field a failure adds: why it failed
    assert tx.running is running
    if running and failure != 'stop':
        assert tx.named('start')[-1] == ('start', 'original')
    tx.failure = None
    proofs = install.upgrade(tx.ship, back=True)
    assert any(f'returned {OLDER[:7]} at runtime/venv' in line for line in proofs)
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'previous'
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'original'
    assert (tx.read()['current']['commit'], tx.read()['previous_copy']['commit']) == (OLDER, OLD)


@pytest.mark.parametrize('failure', ['install', 'resources', 'proof'])
@pytest.mark.parametrize('running', [False, True])
def test_failed_sync_restores_original_at_same_path_and_prior_service(transaction, failure, running):
    tx = transaction
    tx.seed(previous=True)
    before = snapshot(tx.ship.runtime / 'venv')
    tx.running, tx.failure = running, failure
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship)
    assert snapshot(tx.ship.runtime / 'venv') == before
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'previous'
    assert not (tx.ship.runtime / 'venv.swap').exists()
    data = tx.read()
    assert data['current'] == fact(OLD)
    assert data['previous_copy'] == fact(OLDER) and data['pending'] is None
    assert data['last_failure']['phase'] == ('proving' if failure == 'proof' else
                                             'resources' if failure == 'resources' else 'installing')
    assert tx.running is running
    assert tx.named('start') == ([('start', 'original')] if running else [])
    assert len(tx.named('copy')) == 1


@pytest.mark.parametrize('failure', ['install', 'resources', 'proof'])
def test_failed_first_install_leaves_no_half_copy_or_service(transaction, failure):
    tx = transaction
    tx.failure = failure
    with pytest.raises(ShipError, match='incomplete first install removed'):
        install.upgrade(tx.ship)
    assert not (tx.ship.runtime / 'venv').exists()
    assert not (tx.ship.runtime / 'venv.prev').exists()
    assert not (tx.ship.runtime / 'venv.backup').exists()
    assert not (tx.ship.runtime / 'upgrade').exists()
    assert tx.named('start') == tx.named('stop') == []
    assert tx.read()['current'] is None and tx.read()['pending'] is None
    assert tx.read()['last_failure'] is not None


def test_successful_retry_preserves_the_failure_and_doctor_dates_it(transaction, monkeypatch):
    tx = transaction
    tx.seed()
    now = '2002-02-03T04:05:06+00:00'
    monkeypatch.setattr(install, 'datetime', SimpleNamespace(now=lambda zone: datetime.fromisoformat(now)))
    monkeypatch.setattr(install.servicectl, 'service_identity', lambda runtime: None)
    tx.failure = 'proof'
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship)
    failure = tx.read()['last_failure']
    assert failure['at'] == now
    assert f'last copy failure {now}: proving' in doctor.framework_check(tx.ship).detail

    now = '2002-02-03T04:05:07+00:00'
    tx.failure = None
    install.upgrade(tx.ship)
    record = tx.read()
    assert record['current']['at'] == now and record['current']['proof'] == 'good'
    assert record['last_failure'] == failure
    result = doctor.framework_check(tx.ship)
    assert result.passed
    assert f"last copy failure {failure['at']} (past, superseded by the selected copy): proving" in result.detail
    assert tx.read() == record


def test_failed_backup_keeps_current_and_restarts_it(transaction):
    tx = transaction
    tx.seed(previous=True)
    before = snapshot(tx.ship.runtime / 'venv')
    tx.running, tx.failure = True, 'copy'
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship)
    assert snapshot(tx.ship.runtime / 'venv') == before
    assert tx.named('install') == tx.named('proof') == []
    assert tx.named('start') == [('start', 'original')]
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'previous'
    assert not (tx.ship.runtime / 'venv.backup').exists()
    assert tx.read()['current'] == fact(OLD)
    assert tx.read()['previous_copy'] == fact(OLDER)
    assert tx.read()['last_failure']['phase'] == 'backing_up'


def test_same_commit_is_true_noop_before_lock_backup_or_state_write(transaction, monkeypatch):
    tx = transaction
    tx.seed(previous=True)
    tx.commit, tx.running = OLD, True
    before = snapshot(tx.ship.folder)
    for seam in ('install_lock', '_save', '_snapshot_operation', '_proof', 'queue_rebrief'):
        monkeypatch.setattr(install, seam, unexpected)
    proofs = install.upgrade(tx.ship)
    assert proofs[-1] == f'already runs {OLD[:7]}; nothing to do'
    assert snapshot(tx.ship.folder) == before
    assert all(call[0] == 'git' for call in tx.calls)
    assert tx.running is True


def test_force_same_commit_reinstalls_and_replaces_only_backup(transaction):
    tx = transaction
    tx.seed(previous=True)
    tx.commit, tx.running = OLD, True
    proofs = install.upgrade(tx.ship, force=True)
    assert any(f'installed {OLD[:7]} at runtime/venv' in line for line in proofs)
    assert len(tx.named('copy')) == len(tx.named('install')) == len(tx.named('proof')) == 1
    assert tx.named('environment') == []
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'new candidate'
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'original'
    assert not (tx.ship.runtime / 'venv.prev/venv').exists()
    assert not (tx.ship.runtime / 'venv.swap').exists() and not (tx.ship.runtime / 'venv.backup').exists()
    assert tx.read()['previous_copy']['commit'] == OLD
    assert tx.named('start') == [('start', 'new candidate')]
    assert tx.running is True


def test_back_exchanges_contents_proves_live_and_needs_no_source(transaction, monkeypatch):
    tx = transaction
    tx.seed(previous=True)
    moves = []
    exchange = install._exchange

    def record(source, destination):
        moves.append(destination.name)
        assert source.parent == destination.parent == tx.ship.runtime / 'venv'
        exchange(source, destination)

    live = copy_state.root_id(tx.ship.runtime / 'venv')
    monkeypatch.setattr(install, '_exchange', record)
    monkeypatch.setattr(install, 'source_repo', unexpected)
    monkeypatch.setattr(install, 'git', unexpected)
    proofs = install.upgrade(tx.ship, back=True)
    assert moves == ['content.txt', 'share', 'bin']
    assert copy_state.root_id(tx.ship.runtime / 'venv') == live
    assert tx.named('proof') == [('proof', 'venv', OLDER, 'previous')]
    assert tx.named('archive') == tx.named('install') == tx.named('copy') == []
    assert any(f'returned {OLDER[:7]} at runtime/venv' in line and f'was {OLD[:7]}' in line
               for line in proofs)
    assert tx.read()['current']['commit'] == OLDER
    assert tx.read()['previous_copy']['commit'] == OLD
    assert not (tx.ship.runtime / 'venv.swap').exists()


@pytest.mark.parametrize('back', [False, True])
@pytest.mark.parametrize('cut_at', ['before_exchange', 'after_exchange', 'after_proof'])
def test_interrupted_publication_restores_both_roles_without_moving_live(transaction, monkeypatch, back, cut_at):
    tx = transaction
    tx.seed(previous=True)
    if back:
        tx.mark_previous()
    runtime = tx.ship.runtime
    live = runtime / 'venv'
    original = snapshot(live)
    identity = copy_state.root_id(live)
    exchange, activate = install._exchange, install._activate

    def cut_exchange(source, destination):
        if destination != live / 'bin' or cut_at == 'after_proof':
            return exchange(source, destination)
        if cut_at == 'after_exchange':
            exchange(source, destination)
        raise KeyboardInterrupt

    def cut_activation(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(install, '_exchange', cut_exchange)
        if cut_at == 'after_proof':
            patch.setattr(install, '_activate', cut_activation)
        with pytest.raises(KeyboardInterrupt):
            install.upgrade(tx.ship, back=back)
    assert tx.read()['pending']['mutable']
    assert (live / 'bin/qd').is_file() and copy_state.root_id(live) == identity
    assert install.recover(tx.ship) == ['interrupted copy operation undone; earlier copy restored']
    assert snapshot(live) == original and copy_state.root_id(live) == identity
    assert (runtime / 'venv.prev').exists() is not back
    assert not (runtime / 'venv.backup').exists()
    assert tx.read()['pending'] is None


def test_second_back_returns_to_other_copy_without_rebuilding(transaction):
    tx = transaction
    tx.seed(previous=True)
    install.upgrade(tx.ship, back=True)
    proofs = install.upgrade(tx.ship, back=True)
    assert tx.read()['current']['commit'] == OLD
    assert tx.read()['previous_copy']['commit'] == OLDER
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'original'
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'previous'
    assert any(f'returned {OLD[:7]}' in line for line in proofs)
    assert tx.named('install') == tx.named('archive') == tx.named('git') == []
    assert len(tx.named('proof')) == 2


@pytest.mark.parametrize('running', [False, True])
def test_back_failed_proof_restores_original_and_discards_candidate(transaction, running):
    tx = transaction
    tx.seed(previous=True)
    tx.mark_previous()
    before = snapshot(tx.ship.runtime / 'venv')
    tx.failure, tx.running = 'proof', running
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship, back=True)
    assert snapshot(tx.ship.runtime / 'venv') == before
    assert not (tx.ship.runtime / 'venv.prev').exists()
    assert not (tx.ship.runtime / 'venv.swap').exists()
    assert tx.read()['current'] == fact(OLD)
    assert tx.read()['previous_copy'] is None and tx.read()['pending'] is None
    assert tx.read()['last_failure']['phase'] == 'proving'
    assert tx.named('start') == ([('start', 'original')] if running else [])
    assert tx.running is running
    assert tx.named('install') == tx.named('archive') == tx.named('git') == []


REAL_PROOF = install._proof


def copy_entries(root):
    return {p.relative_to(root): (p.lstat().st_dev, p.lstat().st_ino) for p in (root, *root.rglob('*'))}


@pytest.fixture
def legacy_back(transaction, monkeypatch, prior_marker):
    tx = transaction
    tx.seed(previous=True)
    live, previous = (tx.ship.runtime / role for role in ('venv', 'venv.prev'))
    (live / copy_state.MARKER).write_text('generated original live marker')
    if prior_marker:
        (previous / copy_state.MARKER).write_text('generated prior marker')
    original = [(copy_entries(root), snapshot(root)) for root in (live, previous)]
    before = tx.read()
    proved = []

    def package_origin(folder, have_laws):
        assert folder == live and have_laws
        pending = tx.read()['pending']
        journal = pending['legacy_marker']
        marker = live / copy_state.MARKER
        info = marker.lstat()
        assert journal['prepared'] == [info.st_dev, info.st_ino]
        assert pending['publication'][copy_state.MARKER][1] == journal['prepared']
        assert json.loads(marker.read_text()) == dict(commit=OLDER, instance=pending['target']['instance'])
        proved.append(journal['prepared'])
        return live / 'lib/quarterdeck', 'a' * 64

    monkeypatch.setattr(install, '_proof', REAL_PROOF)
    monkeypatch.setattr(install, 'package_origin', package_origin)
    monkeypatch.setattr(install, '_run', lambda *args, **kwargs: SimpleNamespace(stdout='generated version'))

    def restored():
        assert [(copy_entries(root), snapshot(root)) for root in (live, previous)] == original
        data = tx.read()
        assert data['current'] == before['current']
        assert data['previous_copy'] == before['previous_copy']
        assert data['pending'] is None
        assert not (tx.ship.runtime / 'upgrade').exists()

    return SimpleNamespace(tx=tx, restored=restored, proved=proved)


@pytest.mark.parametrize('prior_marker', [False, True])
@pytest.mark.parametrize('failure', ['version proof', 'activation'])
def test_legacy_back_restores_both_original_copies_on_failure(legacy_back, monkeypatch, failure, prior_marker):
    tx = legacy_back.tx
    if failure == 'version proof':
        def fail_proof(argv, *args, **kwargs):
            assert argv[1] == '--version'
            assert legacy_back.proved
            raise ShipError('generated proof failure')
        monkeypatch.setattr(install, '_run', fail_proof)
    else:
        tx.running = True

        def fail_target(ship, **kwargs):
            if (ship.runtime / 'venv/content.txt').read_text() == 'previous':
                assert legacy_back.proved
                raise ShipError('generated activation failure')
            return tx.start(ship, **kwargs)
        monkeypatch.setattr(install.servicectl, 'start', fail_target)

    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship, back=True)
    assert tx.read()['last_failure']['phase'] == ('proving' if failure == 'version proof' else 'target_ready')
    legacy_back.restored()


@pytest.mark.parametrize('prior_marker', [False, True])
@pytest.mark.parametrize('cut', ['during marker restore', 'after marker restore'])
def test_legacy_back_recovery_retries_after_a_marker_restore_cut(legacy_back, monkeypatch, cut, prior_marker):
    tx = legacy_back.tx

    def interrupt(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(install, '_activate', interrupt)
        with pytest.raises(KeyboardInterrupt):
            install.upgrade(tx.ship, back=True)
    assert legacy_back.proved
    settle = install._settle_legacy_marker
    rename = Path.rename

    def cut_after(ship, pending, *, restore):
        assert restore and tx.read()['pending']['legacy_marker']['publication_restored']
        settle(ship, pending, restore=restore)
        raise KeyboardInterrupt

    def cut_during(source, destination):
        result = rename(source, destination)
        if destination.name == '.marker.swap':
            assert tx.read()['pending']['legacy_marker']['publication_restored']
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as patch:
        if cut == 'during marker restore':
            patch.setattr(Path, 'rename', cut_during)
        else:
            patch.setattr(install, '_settle_legacy_marker', cut_after)
        with pytest.raises(KeyboardInterrupt):
            install.recover(tx.ship)

    assert install.recover(tx.ship) == ['interrupted copy operation undone; earlier copy restored']
    legacy_back.restored()
    assert install.recover(tx.ship) == []


@pytest.mark.parametrize('prior_marker', [False, True])
def test_legacy_back_can_undo_partial_marker_preparation(legacy_back, monkeypatch, prior_marker):
    tx = legacy_back.tx
    rename = Path.rename

    def cut(source, destination):
        result = rename(source, destination)
        if destination.name == '.marker.swap':
            pending = tx.read()['pending']
            assert 'publication' not in pending
            info = destination.lstat()
            assert pending['legacy_marker']['prepared'] == [info.st_dev, info.st_ino]
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'rename', cut)
        with pytest.raises(KeyboardInterrupt):
            install.upgrade(tx.ship, back=True)
    assert not legacy_back.proved
    assert install.recover(tx.ship) == ['interrupted copy operation undone; earlier copy restored']
    legacy_back.restored()


def test_legacy_without_backup_refuses_back_and_keeps_record(transaction):
    tx = transaction
    tx.seed(legacy=True)
    before = snapshot(tx.ship.folder)
    with pytest.raises(ShipError, match='first successful sync creates one'):
        install.upgrade(tx.ship, back=True)
    assert snapshot(tx.ship.folder) == before
    assert tx.named('proof') == tx.named('start') == tx.named('install') == []


def test_legacy_same_commit_noop_warns_without_migration_or_reproof(transaction):
    tx = transaction
    tx.seed(legacy=True)
    tx.commit = OLD
    before = snapshot(tx.ship.folder)
    proofs = install.upgrade(tx.ship)
    assert proofs[-1] == f'already runs {OLD[:7]}; nothing to do'
    assert any('historical target' in line and 'old in-place management' in line for line in proofs)
    assert snapshot(tx.ship.folder) == before
    assert tx.named('proof') == tx.named('copy') == tx.named('lock') == []


@pytest.mark.parametrize('failure, cause', [
    ('environment', 'environment could not be made'),
    ('install', 'package build failed'),
    ('resources', 'resource synchronization failed'),
    ('proof', 'proof command failed'),
])
def test_failed_first_copy_names_the_fixed_cause_in_message_and_record(transaction, failure, cause):
    tx = transaction
    tx.failure = failure
    with pytest.raises(ShipError, match=cause):
        install.upgrade(tx.ship)
    assert tx.read()['last_failure']['reason'] == cause
    assert not (tx.ship.runtime / 'venv').exists()


def test_bad_resource_declaration_names_its_fixed_cause(transaction, monkeypatch):
    tx = transaction
    def unavailable(source):
        raise ValueError('synthetic declaration failure')
    monkeypatch.setattr(install.resources, 'plan', unavailable)
    with pytest.raises(ShipError, match='resource declaration invalid'):
        install.upgrade(tx.ship)
    assert tx.read()['last_failure']['reason'] == 'resource declaration invalid'


@pytest.mark.parametrize('back', [False, True])
@pytest.mark.parametrize('command', ['origin', '--version', 'laws', '--help', None])
def test_proof_failure_keeps_both_fixed_category_and_proved_command(transaction, monkeypatch, command, back):
    tx = transaction
    if back:
        tx.seed(previous=True)
        previous = tx.read()
        previous['previous_copy']['proof_command'] = '--help'
        (tx.ship.runtime / 'installed.json').write_text(json.dumps(previous))
    def failed(ship, selected):
        if command is not None:
            selected['proof_command'] = command
        raise ShipError('synthetic proof step failed')
    monkeypatch.setattr(install, '_proof', failed)
    with pytest.raises(ShipError, match='proof command failed' + (f' at {command}' if command else ';')):
        install.upgrade(tx.ship, back=back)
    failure = tx.read()['last_failure']
    assert failure['reason'] == 'proof command failed'
    assert failure.get('step') == command
    assert 'cause' not in failure and 'proof_command' not in failure


def test_backup_becomes_the_previous_copy_only_after_activation_and_a_cut_cleanup_finishes_it(transaction, monkeypatch):
    tx = transaction
    tx.seed(previous=True)
    rename, cut = install._rename, []

    def cut_once(ship, data, source, destination, **kwargs):
        if (source, destination) == ('venv.backup', 'venv.prev') and not cut:
            cut.append(True)
            assert data['pending']['activated'] and data['current']['commit'] == NEW
            assert (ship.runtime / 'venv.backup/content.txt').read_text() == 'original'
            raise ShipError('synthetic cut before the backup takes the previous role')
        return rename(ship, data, source, destination, **kwargs)

    monkeypatch.setattr(install, '_rename', cut_once)
    with pytest.raises(ShipError, match='copy active but cleanup incomplete'):
        install.upgrade(tx.ship)
    assert tx.read()['pending']['activated'] is True
    assert install.recover(tx.ship) == ['completed the activated copy cleanup']
    assert (tx.ship.runtime / 'venv/content.txt').read_text() == 'new candidate'
    assert (tx.ship.runtime / 'venv.prev/content.txt').read_text() == 'original'
    assert not (tx.ship.runtime / 'venv.backup').exists()
    data = tx.read()
    assert (data['current']['commit'], data['previous_copy']['commit'], data['pending']) == (NEW, OLD, None)


@pytest.mark.parametrize('backup', ['venv.prev', 'venv.backup'])
def test_a_saved_in_place_journal_recovers_its_backup(transaction, backup):
    """An interrupted older sync can have used either backup role."""
    tx = transaction
    keeps_previous = backup == 'venv.backup'
    tx.seed(previous=keeps_previous)
    runtime = tx.ship.runtime
    shutil.copytree(runtime / 'venv', runtime / backup)
    (runtime / 'venv/content.txt').write_text('new candidate')  # its interrupted install
    data = tx.read()
    data['pending'] = dict(kind='sync', token='a' * 32, phase='installing', target=fact(NEW),
                           old_current=fact(), old_previous=fact(OLDER),
                           old_live_identity=copy_state.root_id(runtime / 'venv'),
                           old_previous_identity=copy_state.root_id(runtime / 'venv.prev') if keeps_previous else None,
                           was_running=False, mutable=True,
                           backup_started=True, backup_ready=True,
                           backup_identity=copy_state.root_id(runtime / backup),
                           moves=[], rename=None, activated=False, restored=False)
    if keeps_previous:
        data['pending']['backup'] = backup
    (runtime / 'installed.json').write_text(json.dumps(data) + '\n')
    assert install.recover(tx.ship)[0] == 'interrupted copy operation undone; earlier copy restored'
    assert (runtime / 'venv/content.txt').read_text() == 'original'
    assert (runtime / 'venv.prev').exists() is keeps_previous
    data = tx.read()
    assert (data['current'], data['previous_copy'], data['pending']) == (
        fact(), fact(OLDER) if keeps_previous else None, None)


@pytest.mark.parametrize('moves', [1, 2, 3])
def test_a_saved_three_rename_back_journal_still_recovers(transaction, moves):
    tx = transaction
    tx.seed(previous=True)
    live = tx.ship.runtime / 'venv'
    original = snapshot(live)
    data = tx.read()
    install._snapshot_operation(tx.ship, data, 'back', fact(OLDER))
    install._phase(tx.ship, data, 'swapping', mutable=True)
    for source, destination in [('venv', 'venv.swap'), ('venv.prev', 'venv'), ('venv.swap', 'venv.prev')][:moves]:
        install._rename(tx.ship, data, source, destination)
    assert install.recover(tx.ship) == ['interrupted copy operation undone; earlier copy restored']
    assert snapshot(live) == original
    assert not (tx.ship.runtime / 'venv.swap').exists()
    assert not (tx.ship.runtime / 'venv.prev').exists()
    assert tx.read()['pending'] is None


def test_a_stray_backup_without_a_journal_refuses_before_any_change(transaction):
    tx = transaction
    tx.seed(previous=True)
    (tx.ship.runtime / 'venv.backup').mkdir()
    record = tx.read()
    with pytest.raises(ShipError, match='venv.backup exists without a pending operation'):
        install.upgrade(tx.ship)
    assert tx.read() == record


@pytest.mark.parametrize('back', [False, True])
def test_missing_staged_launcher_holds_live_bin_in_place(transaction, monkeypatch, back):
    tx = transaction
    tx.seed(previous=True)
    live = tx.ship.runtime / 'venv'
    (live / 'bin/qd-fakeharness').write_text('inert fake entry point')
    (live / 'bin/qd-fakeharness').chmod(0o700)
    before = snapshot(live)
    if not back:
        current = install._rebase_launchers

        def lose_launcher(candidate, live):
            current(candidate, live)
            (candidate / 'bin/qd-fakeharness').unlink()

        monkeypatch.setattr(install, '_rebase_launchers', lose_launcher)
    monkeypatch.setattr(install, '_exchange', unexpected)
    with pytest.raises(ShipError, match='recovery completed'):
        install.upgrade(tx.ship, back=back)
    assert snapshot(live) == before
    assert (tx.ship.runtime / 'venv.prev').exists()
    assert tx.read()['pending'] is None

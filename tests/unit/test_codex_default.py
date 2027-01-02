"""Default review reads a verified bundle and an existing qualification. No program runs."""

from dataclasses import replace
import hashlib
from types import SimpleNamespace

import pytest

from quarterdeck import cli, program_bundle, release_qualification
from quarterdeck.harness import codex, codex_cases, codex_release, queue_witness
from quarterdeck.ship import SeatSpec, Session, ShipError


@pytest.fixture
def candidate(tmp_path, monkeypatch, request):
    version, target = getattr(request, 'param', '0.177.1'), 'x86_64-unknown-linux-musl'
    runtime = tmp_path / 'runtime'
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True)
    root = programs / 'package'
    root.mkdir(mode=0o700)
    (root / 'bin').mkdir(mode=0o700)
    entry = root / codex_release.ENTRY
    entry.write_bytes(b'synthetic program')
    entry.chmod(0o500)
    executable = hashlib.sha256(entry.read_bytes()).hexdigest()
    digest = program_bundle.bundle_digest(root, codex_release.ENTRY)
    bundle = programs / codex_release.bundle_name(version, target, digest)
    root.rename(bundle)
    row = dict(version=version, target=target, bundle_digest=digest, release_identity='b' * 64,
               path=f'runtime/programs/{bundle.name}/bin/codex')
    seat = SeatSpec('example', 'crew', 'worker', 'codex', ('first',), model='gpt-6.3-astra')
    ship = SimpleNamespace(runtime=runtime, seats={'example': seat},
                           sessions={'crew': Session('crew', 'Crew', window_size=(319, 77))})
    passed = codex_release.release(row, codex_cases.contract())

    def retained(origin, release, campaign):
        if origin is ship and release == passed and campaign == 'codex-release':
            return {'release': release}

    monkeypatch.setattr(release_qualification, 'retained_receipt', retained)
    monkeypatch.setattr(codex_release, '_target', lambda: target)
    monkeypatch.setattr(codex_release, 'saved_candidate', lambda runtime: None)
    monkeypatch.setattr(codex_release, 'authorized_candidates', lambda runtime: [row])
    monkeypatch.setitem(queue_witness.CODEX_DIGESTS, version, executable)
    return ship, row


def test_default_requires_the_exact_current_qualification(candidate, monkeypatch):
    ship, row = candidate
    digest = row['bundle_digest']
    assert codex_cases.default_hold(ship, digest) is None
    assert codex_cases.default_hold(ship, 'a' * 64)
    row['release_identity'] = 'c' * 64
    assert 'qualification' in codex_cases.default_hold(ship, digest)
    row['release_identity'] = 'b' * 64
    monkeypatch.setattr(codex_cases, 'contract', lambda: 'd' * 64)
    assert 'qualification' in codex_cases.default_hold(ship, digest)


def test_a_second_source_must_identify_the_same_candidate(candidate, monkeypatch):
    ship, row = candidate
    digest = row['bundle_digest']
    daily = row.copy()
    monkeypatch.setattr(codex_release, 'saved_candidate',
                        lambda runtime: (daily, codex_release.staged(runtime, daily)))
    assert codex_cases.default_hold(ship, digest) is None
    daily['release_identity'] = 'f' * 64
    assert 'unique' in codex_cases.default_hold(ship, digest)
    daily.update(row)
    monkeypatch.setattr(codex_release, '_target', lambda: 'aarch64-unknown-linux-musl')
    assert 'platform' in codex_cases.default_hold(ship, digest)


def test_queue_digest_is_for_the_entry_and_does_not_grant_a_reader(candidate, monkeypatch):
    ship, row = candidate
    digest = row['bundle_digest']
    monkeypatch.setitem(queue_witness.CODEX_DIGESTS, row['version'], digest)
    assert 'queue executable' in codex_cases.default_hold(ship, digest)
    pin = codex_release.staged(ship.runtime, row)
    ship.sessions['crew'] = Session('crew', 'Crew', window_size=(318, 71))
    version = 'unmeasured'
    assert 'queue executable' in codex_cases._reader_hold(ship, version, pin)
    monkeypatch.setitem(queue_witness.CODEX_DIGESTS, version, hashlib.sha256(pin.path.read_bytes()).hexdigest())
    assert 'completion' in codex_cases._reader_hold(ship, version, pin)
    assert not queue_witness.codex_queue_supported(version, (318, 71), 'gpt-6.3-astra', 'high')


@pytest.mark.parametrize('candidate', ['0.180.0'], indirect=True)
def test_default_needs_the_measured_crew_settings_and_dispatch(candidate, monkeypatch):
    from quarterdeck.harness import capabilities

    ship, row = candidate
    digest = row['bundle_digest']
    ship.seats['example'] = replace(ship.seats['example'], effort='high')
    assert 'queue reader' in codex_cases.default_hold(ship, digest)  # another size can read background alone
    ship.sessions['crew'] = Session('crew', 'Crew', window_size=(318, 71))
    assert codex_cases.default_hold(ship, digest) is None
    ship.seats['example'] = replace(ship.seats['example'], effort='medium')
    assert 'queue reader' in codex_cases.default_hold(ship, digest)
    ship.seats['example'] = replace(ship.seats['example'], effort='high')
    monkeypatch.setattr(capabilities, 'plain_capture_reader', lambda name: None)
    assert 'queue reader' in codex_cases.default_hold(ship, digest)


@pytest.mark.parametrize('table,reason', [('COUNTED_VERSIONS', 'completion'), ('background_versions', 'resting'),
                                          ('background_rest_versions', 'resting')])
def test_required_reader_tables(candidate, monkeypatch, table, reason):
    ship, row = candidate
    monkeypatch.setattr(codex if table == 'COUNTED_VERSIONS' else codex.CodexHarness, table, frozenset())
    assert reason in codex_cases.default_hold(ship, row['bundle_digest'])


def test_check_all_declared_models_and_pane_sizes(candidate):
    ship, row = candidate
    digest = row['bundle_digest']
    ship.seats['example'] = replace(ship.seats['example'], pools=('first', 'next'),
                                    pool_choices={'first': {}, 'next': {'model': 'unmeasured'}})
    assert 'context window' in codex_cases.default_hold(ship, digest)
    ship.seats['example'].pool_choices['next']['harness'] = 'other'
    assert codex_cases.default_hold(ship, digest) is None
    ship.sessions['crew'] = Session('crew', 'Crew', window_size=(318, 71))
    assert 'pane size' in codex_cases.default_hold(ship, digest)
    ship.seats.clear()
    assert codex_cases.default_hold(ship, digest)


def test_default_check_command(candidate, monkeypatch):
    ship, row = candidate
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    parser = cli.build_parser()

    def command(digest):
        args = parser.parse_args(['release-default-check', 'codex', digest])
        return args.run(args), getattr(args, 'exit_code', 0)

    digest = row['bundle_digest']
    result, status = command(digest)
    assert status == 0 and digest in result and 'eligible' in result
    result, status = command('0' * 64)
    assert status == 1 and 'held' in result
    with pytest.raises(ShipError):
        command(digest[:8])

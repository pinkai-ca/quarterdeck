"""qd doctor's checks on the drydock: what passes on a machine that runs the tests, and what a failure names."""

from __future__ import annotations

import sys
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from pathlib import Path

import pytest

from quarterdeck import cli, doctor
from quarterdeck.ledger import Ledger
from quarterdeck.record_location import destination
from quarterdeck.ship import Pool, ShipError, load


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def run(capsys, *argv: str) -> tuple[int, str]:
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out


def test_disk_pressure_is_still_a_named_failure(drydock: Path, monkeypatch):
    monkeypatch.setattr(doctor.watch, 'disks', lambda paths: [('synthetic-root', 95)])
    check = next(c for c in doctor.checks(load(drydock)) if c.name == 'disk')
    assert not check.passed and check.detail == 'nearly full: synthetic-root 95%'


def inventory(rows=0, empty=0, unproved=0, new=0, unreadable=0, spans=0, unknown=0, retired=0):
    return (f'{rows} gone with ledger rows · {empty} gone without ledger rows'
            f' · {unproved} completeness unproved · {new} newly gone · {unreadable} unreadable'
            f' · {spans} gone with unread spans · {unknown} gone with unknown span coverage'
            f' · {retired} gone with its retired seat')


def test_doctor_counts_only_distinct_absent_native_record_sources(drydock, capsys, monkeypatch):
    runtime = load(drydock).runtime
    home = runtime / 'seats' / 'private-seat' / 'home'
    home.mkdir(parents=True)
    existing, missing, retired, unreadable = (home / f'{name}.jsonl' for name in
                                               ('existing', 'absent', 'retired', 'unreadable'))
    existing.write_text('synthetic private content')
    retained = destination(retired)
    assert retained is not None
    retained.parent.mkdir(parents=True)
    retained.write_text('synthetic retained content')
    with Ledger(runtime / 'ledger.sqlite') as book:
        book.db.executemany(
            'INSERT INTO turns (record, turn, seat, pool, order_id) VALUES (?, ?, ?, ?, ?)',
            [(str(path), index, 'private-seat', 'sample', '') for index, path in enumerate(
                (existing, missing, missing, retired, unreadable))])
        book.mark_record(missing, 'private-seat', 'sample', 'synthetic old reading')
        book.mark_unread_span(missing, 'private-seat', 'sample', 10, 8, '2026-11-09T00:00:00+00:00')

    stat = Path.stat

    def read(path, *args, **kwargs):
        if path == unreadable:
            raise PermissionError('synthetic unreadable evidence')
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', read)
    _, out = run(capsys, '--ship', str(drydock), 'doctor')
    [line] = [line for line in out.splitlines() if 'native records' in line]
    assert line == 'FAIL  native records · ' + inventory(rows=1, unproved=1, unreadable=1, spans=1)


def test_doctor_distinguishes_an_unreadable_ledger_from_missing_records(tmp_path):
    (tmp_path / 'ledger.sqlite').write_text('synthetic unreadable ledger')
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == 'ledger record inventory unreadable'


def test_a_missing_record_known_only_from_launches_has_no_ledger_rows(tmp_path):
    source = tmp_path / 'absent.jsonl'
    at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        assert book.provenance.remember(source, 'private-seat', 'sample', at)
        assert book.provenance.remember(source, 'private-seat', 'sample', at + timedelta(hours=1))
    result = doctor.native_record_check(tmp_path)
    assert result.passed and result.detail == inventory(empty=1)


def test_no_unread_span_alone_cannot_prove_complete_counting(tmp_path):
    source = tmp_path / 'absent.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.mark_unread_span(source, 'private-seat', 'sample', 10, 8, '2026-11-09T00:00:00+00:00')
        book.clear_unread_span(source)
        book.db.execute(
            "INSERT INTO turns (record, turn, seat, pool, order_id) VALUES (?, 1, 'private-seat', 'sample', '')",
            (str(source),))
        book.db.commit()
    result = doctor.native_record_check(tmp_path)
    assert result.passed and result.detail == inventory(rows=1, unproved=1)


def test_a_gone_record_with_an_unread_span_stays_missing(tmp_path):
    source = tmp_path / 'absent.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.mark_unread_span(source, 'private-seat', 'sample', 10, 8, '2026-11-09T00:00:00+00:00')
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(empty=1, spans=1)


def test_a_gone_record_with_a_projection_span_stays_missing(tmp_path):
    source = tmp_path / 'absent.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.mark_unread_span(source, 'private-seat', 'sample', 10, 8, '2026-11-09T00:00:00+00:00',
                              resource='physical lines', unit='lines')
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(empty=1, spans=1)


@pytest.mark.parametrize('dropped', ['unread_spans', 'unread_projection_spans'])
def test_a_gone_record_stays_missing_when_the_ledger_cannot_tell_its_span(tmp_path, dropped):
    source = tmp_path / 'absent.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.db.execute(
            "INSERT INTO turns (record, turn, seat, pool, order_id) VALUES (?, 1, 'private-seat', 'sample', '')",
            (str(source),))
        book.db.execute(f'DROP TABLE {dropped}')
        book.db.commit()
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(rows=1, unproved=1, unknown=1)


def test_a_previous_checkpoint_is_reported_without_guessing_why_the_source_is_gone(tmp_path):
    checked = tmp_path / 'absent.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.db.execute(
            "INSERT INTO turns (record, turn, seat, pool, order_id) VALUES (?, 1, 'private-seat', 'sample', '')",
            (str(checked),))
        book.mark_accounted(checked, 'synthetic evidence')
        book.db.commit()
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(rows=1, new=1)


def test_absence_with_and_without_a_checkpoint_is_reported_separately(tmp_path):
    checked, unread = tmp_path / 'checked.jsonl', tmp_path / 'unread.jsonl'
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        book.db.executemany(
            "INSERT INTO turns (record, turn, seat, pool, order_id) VALUES (?, 1, 'private-seat', 'sample', '')",
            [(str(checked),), (str(unread),)])
        book.mark_accounted(checked, 'synthetic evidence')
        book.mark_unread_span(unread, 'private-seat', 'sample', 10, 8, '2026-11-09T00:00:00+00:00')
        book.db.commit()
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(rows=2, unproved=1, new=1, spans=1)


def test_doctor_reads_a_ledger_without_launch_or_accounting_tables(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    source = tmp_path / 'absent.jsonl'
    with sqlite3.connect(path) as book:
        book.execute('CREATE TABLE turns (record TEXT)')
        book.execute('CREATE TABLE records (record TEXT)')
        for table in ('turns', 'records'):
            book.execute(f'INSERT INTO {table} (record) VALUES (?)', (str(source),))
    before = path.read_bytes()
    result = doctor.native_record_check(tmp_path)
    assert not result.passed and result.detail == inventory(rows=1, unproved=1, unknown=1)
    assert path.read_bytes() == before


@pytest.mark.parametrize('retired', [False, True], ids=['original-home', 'retired-home'])
def test_doctor_reports_an_unsupported_codex_representation_as_unreadable(tmp_path, retired):
    runtime = tmp_path / 'runtime'
    path = runtime / 'seats' / 'private-seat' / 'home' / 'rollout-generated.jsonl'
    compressed = path.with_suffix('.jsonl.zst')
    if retired:
        compressed = destination(compressed)
        assert compressed is not None
    compressed.parent.mkdir(parents=True)
    compressed.write_bytes(b'synthetic compressed representation')
    with Ledger(runtime / 'ledger.sqlite') as book:
        book.mark_record(path, 'private-seat', 'sample', 'synthetic old reading')
    result = doctor.native_record_check(runtime)
    assert not result.passed and result.detail == inventory(unreadable=1)


def test_the_drydock_passes_every_check_on_a_machine_that_runs_the_tests(drydock: Path, capsys):
    found = doctor.checks(load(drydock))
    assert all(c.passed for c in found), [str(c) for c in found if not c.passed]
    assert [c.name for c in found][:3] == ["ship file", "tmux", "git"]
    assert next(c.detail for c in found if c.name == "program fake").startswith(sys.executable)
    assert next(c.detail for c in found if c.name == "pool fake").endswith("the program holds its own sign-in")
    assert "service" not in [c.name for c in found], "no runtime yet, so nothing to say about its service"
    code, out = run(capsys, "--ship", str(drydock), "doctor")
    assert code == 0 and out.startswith("PASS  ship file · ship.toml: 3 seats, 1 pools, 3 sessions") and "FAIL" not in out


@pytest.mark.parametrize('source_available', [True, False], ids=['with-source', 'without-source'])
def test_a_ship_before_its_first_copy_passes_with_a_note(drydock: Path, capsys, monkeypatch, source_available):
    declaration = drydock / 'ship.toml'
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', ''))
    if not source_available:
        monkeypatch.setattr(doctor.install, '__file__', str(drydock / 'lib/quarterdeck/install.py'))
    monkeypatch.setattr(doctor, 'fix', lambda *args: pytest.fail('first-copy notice dispatched to a fix seat'))
    check = doctor.framework_check(load(drydock))
    assert check.passed and 'no copy yet; qd up makes one' in check.detail
    assert 'current installed commit unknown' not in check.detail
    assert ('source repository unavailable' in check.detail) == (not source_available)
    for flags in [(), ('--fix',)]:
        code, out = run(capsys, '--ship', str(drydock), 'doctor', *flags)
        assert code == 0 and 'PASS  framework · no copy yet; qd up makes one' in out
    assert not (drydock / 'runtime').exists(), 'doctor does not create the first copy'


@pytest.mark.parametrize('copy_present', [False, True], ids=['missing-copy', 'broken-copy'])
def test_a_recorded_copy_that_is_missing_or_broken_still_fails(drydock: Path, capsys, copy_present):
    declaration = drydock / 'ship.toml'
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', ''))
    ship = load(drydock)
    ship.runtime.mkdir()
    (ship.runtime / 'installed.json').write_text(json.dumps({
        'format': 1,
        'current': {'commit': 'a' * 40, 'ref': 'HEAD', 'at': '2026-01-01T00:00:00+00:00', 'proof': 'good'},
    }))
    if copy_present:
        (ship.runtime / 'venv').mkdir()
    check = doctor.framework_check(ship)
    expected = 'copy executable is missing or not executable' if copy_present else 'copy directory is missing'
    assert not check.passed and expected in check.detail
    assert 'no copy yet' not in check.detail
    code, out = run(capsys, '--ship', str(drydock), 'doctor')
    assert code == 1 and 'FAIL  framework ·' in out and expected in out


def test_a_missing_working_directory_and_a_missing_program_fail_by_name(drydock: Path, tmp_path: Path, monkeypatch, capsys):
    nowhere = tmp_path / "nowhere"
    text = (drydock / "ship.toml").read_text().replace("[seats.captain]\n", f'[seats.captain]\ncwd = "{nowhere}"\n')
    (drydock / "ship.toml").write_text(text)
    failed = [c for c in doctor.checks(load(drydock)) if not c.passed]
    assert [c.name for c in failed] == ["seat captain"] and "does not exist; qd creates nothing outside its folder" in failed[0].detail
    code, out = run(capsys, "--ship", str(drydock), "doctor")
    assert code == 1 and f"FAIL  seat captain · working directory {nowhere} does not exist" in out
    monkeypatch.setattr(doctor.shutil, "which", lambda *args, **kwargs: None)
    failed = {c.name: c.detail for c in doctor.checks(load(drydock)) if not c.passed}
    assert failed["program fake"] == f"{sys.executable} is not on the PATH qd runs with; install it, or put it on that PATH"


def test_a_pool_is_ready_when_its_credential_is_there(tmp_path: Path, monkeypatch):
    absent = doctor.pool_check(Pool("claude-secondary", "claude", config_dir=tmp_path / "nowhere"))
    assert not absent.passed and absent.detail.startswith("no credential at") and "sign in to the program there" in absent.detail
    key = doctor.pool_check(Pool("api", "claude", api_key="keys:synthetic-key"))  # no ship: no key file is opened
    assert not key.passed and key.detail.startswith("key refused: key file: no ship names where it is")
    signed = tmp_path / "signed"
    signed.mkdir()
    (signed / ".credentials.json").write_text('{"claudeAiOauth": {"refreshTokenExpiresAt": 4102444800000}}')
    present = doctor.pool_check(Pool("claude-secondary", "claude", config_dir=signed))
    assert present.passed and present.detail.startswith(f"signed in at {signed}; its grant expires ")
    assert doctor.pool_check(Pool("google", "antigravity")).detail == "the program holds its own sign-in"


def test_a_ship_file_that_does_not_load_is_the_first_failing_check(tmp_path: Path, capsys):
    code, out = run(capsys, "--ship", str(tmp_path), "doctor")
    assert code == 1 and out.startswith("FAIL  ship file · ") and "holds no ship.toml" in out


def test_an_endpoint_pool_is_ready_when_it_answers_and_names_the_server_when_it_does_not(monkeypatch):
    monkeypatch.setattr(doctor.endpoint, "models", lambda url, timeout=0, **kwargs: [doctor.endpoint.Served("a", 4096)])
    ready = doctor.pool_check(Pool("local", "local", endpoint="http://127.0.0.1:8000/v1"))
    assert ready.passed and ready.detail == "http://127.0.0.1:8000/v1 answers; serves a (4,096 tokens)"

    def down(url, timeout=0, **kwargs):
        raise ShipError(f"{url} does not answer: connection refused")

    monkeypatch.setattr(doctor.endpoint, "models", down)
    check = doctor.pool_check(Pool("local", "local", endpoint="http://127.0.0.1:1/v1"))
    assert not check.passed
    assert check.detail == "http://127.0.0.1:1/v1 does not answer: connection refused; start the server, or point the pool at one that answers"


def test_a_jailed_seat_adds_a_bubblewrap_check(drydock: Path, monkeypatch):
    from quarterdeck import ship as shipmod

    (drydock / "ship.toml").write_text(shipmod.edit((drydock / "ship.toml").read_text(), "seats.worker-1", "sandbox", True))
    ship = shipmod.load(drydock)
    monkeypatch.setattr(doctor, "program_version", lambda argv: "0.11.1" if argv[0] == "bwrap" else "1.0")
    check = next(c for c in doctor.checks(ship) if c.name == "sandbox")
    assert check.passed and check.detail == "bubblewrap 0.11.1: jailed seats run in it"
    monkeypatch.setattr(doctor, "program_version", lambda argv: None if argv[0] == "bwrap" else "1.0")
    check = next(c for c in doctor.checks(ship) if c.name == "sandbox")
    assert not check.passed and "install bubblewrap, or set sandbox = false" in check.detail


def test_doctor_and_status_with_old_and_extended_timing_lines(drydock, capsys, monkeypatch):
    from quarterdeck import post, service, service_timing

    monkeypatch.delenv('QD_TMUX_SOCKET', raising=False)
    svc = service.Service.__new__(service.Service)
    svc.ship = load(drydock)
    svc.runtime = svc.ship.runtime
    svc.store = post.Store(svc.runtime)
    svc.log_path = svc.runtime / 'log' / 'service.jsonl'
    svc.pass_had_work = False
    timing = service_timing.Timings()
    svc.service_timings = timing
    for extended in (False, True):
        with timing.measure('inboxes'):
            if extended:
                svc.inboxes()
        timing.since -= service_timing.INTERVAL
        timing.publish(svc.log)
        row = json.loads(svc.log_path.read_text().splitlines()[-1])
        assert row['event'] == 'service-timing' and not svc.pass_had_work
        assert ('inbox_store' in row) is extended
        assert row['duties']['inboxes']['calls'] == 1
        assert set(row['duties']['inboxes']) == {'calls', 'wall', 'cpu', 'max_wall', 'max_cpu'}
        code, out = run(capsys, '--ship', str(drydock), 'doctor')
        assert code == 1 and 'FAIL  service · down' in out
        code, out = run(capsys, '--ship', str(drydock), '--json', 'status')
        assert code == 0 and json.loads(out)['facts']['service'] == 'down'

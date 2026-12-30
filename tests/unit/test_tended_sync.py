"""qd sync --tended, the behind clock and carried program pins. Every program here is synthetic; clocks are injected."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import cli, copy_state, doctor, idle, install, presentation, tended_copies, tended_pins, tended_sync
from quarterdeck import ship as shipmod
from quarterdeck.ship import ShipError

A, B, C, D = ('a' * 40, 'b' * 40, 'c' * 40, 'd' * 40)
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def declaration(name, *, tended=False, pin=None):
    text = f'''[ship]
name = "{name}"
workspace = "."
{'tended_by = "tender"' if tended else ''}
[pools.test]
provider = "anthropic"
[sessions.crew]
title = "Crew {name}"
[seats.worker]
session = "crew"
role = "worker"
harness = "claude"
pool = "test"
up = false
'''
    if pin is not None:
        text += f'\n[programs.claude]\npath = "{pin[0]}"\nsha256 = "{pin[1]}"\n'
    return text


def executable(path, version='1.2.3'):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nprintf "{version}\\n"\n')
    path.chmod(0o500)
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def pair(tmp_path):
    """A tender with a synthetic pinned Claude and a tended ship that runs Claude unpinned, in one project."""
    project = tmp_path / 'project'
    tender_folder = project / 'ships' / 'tender'
    peer_folder = project / 'ships' / 'mission'
    for folder in (tender_folder, peer_folder):
        folder.mkdir(parents=True)
    digest = executable(tender_folder / 'runtime' / 'programs' / 'claude-1.2.3')
    (tender_folder / 'ship.toml').write_text(declaration('tender', pin=('runtime/programs/claude-1.2.3', digest)))
    (peer_folder / 'ship.toml').write_text(declaration('mission', tended=True))
    return SimpleNamespace(tender=shipmod.load(tender_folder), peer=shipmod.load(peer_folder), digest=digest)


def mark(tender, version='1.2.3', digest=None, at='2026-11-28T11:00:00+00:00'):
    proven = tender.runtime / 'proven'
    proven.mkdir(parents=True, exist_ok=True)
    path = proven / f'claude-{version}-{digest or tender.program_pins["claude"].sha256}'
    path.write_text(f'{at}\n{tender.program_pins["claude"].path}\n')
    return path


# -- the behind clock -------------------------------------------------------------------------------------------------


@pytest.fixture
def seen(monkeypatch):
    """What each runtime is observed to run, set by the test."""
    readings = {}

    def observe(runtime):
        return readings[Path(runtime)]
    monkeypatch.setattr(tended_copies, 'observe', observe)
    return readings


def running(commit):
    return dict(commit=commit, source='service', reason=None)


def ancestry(table):
    calls = []

    def relate(repo, peer, tender):
        calls.append((peer, tender))
        return table[(peer, tender)]
    return relate, calls


def test_an_older_ship_is_named_after_one_continuous_hour_and_a_moving_tender_keeps_its_time(pair, seen):
    tender, peer = pair.tender, pair.peer
    relate, calls = ancestry({(A, B): 'older', (A, C): 'older', (A, D): 'older'})
    seen[tender.runtime], seen[peer.runtime] = running(B), running(A)
    tended_copies.update(tender, {'mission': peer}, now=T0, relate=relate)
    entry = tended_copies.read(tender.runtime)['mission']
    assert entry['since'] == T0.isoformat(timespec='seconds') and entry['relation'] == 'older'
    assert tended_copies.alert(B, peer.runtime, entry, now=T0 + timedelta(minutes=59)) is None
    # The tender syncs twice within the hour: the ship stays older, so its time stands.
    for moment, commit in ((T0 + timedelta(minutes=20), C), (T0 + timedelta(minutes=40), D)):
        seen[tender.runtime] = running(commit)
        tended_copies.update(tender, {'mission': peer}, now=moment, relate=relate)
    entry = tended_copies.read(tender.runtime)['mission']
    assert entry['since'] == T0.isoformat(timespec='seconds')
    assert tended_copies.alert(D, peer.runtime, entry, now=T0 + timedelta(minutes=61)) == (
        f'behind the tender 1h: runs {A[:7]}, the tender {D[:7]}')
    # The relation is asked once for each pair of commits.
    tended_copies.update(tender, {'mission': peer}, now=T0 + timedelta(minutes=62), relate=relate)
    assert calls == [(A, B), (A, C), (A, D)]
    # Caught up: the time is cleared.
    seen[peer.runtime] = running(D)
    tended_copies.update(tender, {'mission': peer}, now=T0 + timedelta(minutes=63), relate=relate)
    assert tended_copies.read(tender.runtime) == {}


def test_ahead_divergent_and_unproved_have_their_own_readings_and_no_hour(pair, seen):
    tender, peer = pair.tender, pair.peer
    seen[tender.runtime] = running(B)
    for relation, text in (('newer', 'ahead of the tender'), ('divergent', 'diverged from the tender'),
                           ('unproved', 'ancestry with the tender unproved')):
        (tender.runtime / tended_copies.STATE).unlink(missing_ok=True)
        seen[peer.runtime] = running(A)
        relate, _ = ancestry({(A, B): relation})
        tended_copies.update(tender, {'mission': peer}, now=T0, relate=relate)
        entry = tended_copies.read(tender.runtime)['mission']
        assert 'since' not in entry
        assert tended_copies.alert(B, peer.runtime, entry, now=T0) == f'{text}: runs {A[:7]}, the tender {B[:7]}'


def test_unproved_ancestry_and_an_unreadable_copy_neither_start_nor_clear_the_hour(pair, seen):
    tender, peer = pair.tender, pair.peer
    seen[tender.runtime], seen[peer.runtime] = running(B), running(A)
    tended_copies.update(tender, {'mission': peer}, now=T0, relate=ancestry({(A, B): 'older'})[0])
    seen[tender.runtime] = running(C)
    tended_copies.update(tender, {'mission': peer}, now=T0 + timedelta(minutes=30),
                         relate=ancestry({(A, C): 'unproved'})[0])
    assert tended_copies.read(tender.runtime)['mission']['since'] == T0.isoformat(timespec='seconds')
    seen[peer.runtime] = dict(commit=None, source='service', reason=tended_copies.RUNNING_UNREADABLE)
    tended_copies.update(tender, {'mission': peer}, now=T0 + timedelta(minutes=40), relate=None)
    assert tended_copies.read(tender.runtime)['mission']['since'] == T0.isoformat(timespec='seconds')


def test_a_ship_ahead_is_not_behind_and_its_hour_ends(pair, seen):
    tender, peer = pair.tender, pair.peer
    seen[tender.runtime], seen[peer.runtime] = running(B), running(A)
    tended_copies.update(tender, {'mission': peer}, now=T0, relate=ancestry({(A, B): 'older'})[0])
    seen[peer.runtime] = running(C)
    tended_copies.update(tender, {'mission': peer}, now=T0 + timedelta(minutes=90),
                         relate=ancestry({(C, B): 'newer'})[0])
    assert 'since' not in tended_copies.read(tender.runtime)['mission']


def test_a_reading_names_only_the_pair_the_service_read(pair, seen):
    tender, peer = pair.tender, pair.peer
    seen[tender.runtime], seen[peer.runtime] = running(B), running(A)
    tended_copies.update(tender, {'mission': peer}, now=T0, relate=ancestry({(A, B): 'older'})[0])
    entry = tended_copies.read(tender.runtime)['mission']
    later = T0 + timedelta(hours=3)
    assert tended_copies.alert(C, peer.runtime, entry, now=later) is None  # the tender moved; not yet read
    seen[peer.runtime] = running(D)
    assert tended_copies.alert(B, peer.runtime, entry, now=later) is None  # the ship moved; not yet read


def test_unreadable_running_and_installed_copies_are_named_apart(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    monkeypatch.setattr(tended_copies.servicectl, 'alive', lambda path: True)
    monkeypatch.setattr(tended_copies.servicectl, 'service_identity', lambda path: None)
    assert tended_copies.observe(runtime)['reason'] == 'running copy unreadable'
    assert tended_copies.alert(A, runtime, None, service_ok=False) is None  # a service still starting
    assert tended_copies.alert(A, runtime, None) == 'running copy unreadable'
    monkeypatch.setattr(tended_copies.servicectl, 'alive', lambda path: False)
    (runtime / 'installed.json').write_text('{not json')
    assert tended_copies.observe(runtime)['reason'] == 'installed copy unreadable'
    monkeypatch.setattr(tended_copies.servicectl, 'service_identity',
                        lambda path: dict(copy=dict(commit=A, instance='0' * 32)))
    monkeypatch.setattr(tended_copies.servicectl, 'alive', lambda path: True)
    assert tended_copies.observe(runtime) == dict(commit=A, source='service', reason=None)


def test_the_private_fleet_reading_shows_the_behind_alert(pair, seen, monkeypatch):
    tender, peer = pair.tender, pair.peer
    seen[tender.runtime], seen[peer.runtime] = running(B), running(A)
    tended_copies.update(tender, {'mission': peer}, now=T0, relate=ancestry({(A, B): 'older'})[0])
    monkeypatch.setattr('quarterdeck.fleet.tended_ships', lambda ship: {'mission': peer})
    monkeypatch.setattr(presentation, '_peer_reading', lambda ship: dict(service='service ok', alerts=[]))
    reading = presentation.fleet_reading(tender, now=T0 + timedelta(minutes=30))
    assert 'copy' not in reading['tended_ships']['mission']
    reading = presentation.fleet_reading(tender, now=T0 + timedelta(hours=2))
    groups = presentation.fleet_groups(reading)
    assert [group.summary for group in groups] == [f'mission: behind the tender 2h: runs {A[:7]}, the tender {B[:7]}']


def test_the_service_observes_on_its_period(pair, monkeypatch):
    from quarterdeck.service import Service
    calls = []
    monkeypatch.setattr(tended_copies, 'update', lambda ship, peers, **kw: calls.append(sorted(peers)))
    monkeypatch.setattr('quarterdeck.fleet.tended_ships', lambda ship: {'mission': pair.peer})
    service = Service.__new__(Service)
    service.ship, service.runtime = pair.tender, pair.tender.runtime
    service.loop_stamp = lambda duty: None
    clock = iter([0.0, 10.0, 31.0])
    for _ in range(3):
        service.observe_tended_copies(clock=lambda: next(clock))
    assert calls == [['mission'], ['mission']]


# -- carried pins -----------------------------------------------------------------------------------------------------


def test_inventory_admits_only_a_mark_of_the_exact_executable(pair):
    tender = pair.tender
    with pytest.raises(tended_pins.Untested, match='no qd check passed'):
        tended_pins.tested(tender, 'claude')
    (tender.runtime / 'proven').mkdir(parents=True)
    (tender.runtime / 'proven' / 'claude-1.2.3').write_text('2026-11-28T11:00:00+00:00\n')  # unpinned: no digest
    (tender.runtime / 'proven' / f'claude-1.2.3-{"0" * 64}').write_text('2026-11-28T11:00:00+00:00\n')
    with pytest.raises(tended_pins.Untested):
        tended_pins.tested(tender, 'claude')
    mark(tender)
    pin, version, checked = tended_pins.tested(tender, 'claude')
    assert (pin.sha256, version, checked) == (pair.digest, '1.2.3', '2026-11-28T11:00:00+00:00')
    mark(tender, version='1.2.4')
    with pytest.raises(tended_pins.Untested, match='2 versions'):
        tended_pins.tested(tender, 'claude')


def test_an_untested_pin_selects_nothing(pair):
    rows = tended_pins.carry(pair.tender, pair.peer, quiet=lambda: None)
    assert [row['state'] for row in rows] == ['untested']
    assert shipmod.load(pair.peer.folder).program_pins == {}
    assert not (pair.peer.runtime / 'programs').exists()


def test_a_tested_pin_is_carried_with_its_provenance_and_the_doctor_names_it(pair):
    mark(pair.tender)
    rows = tended_pins.carry(pair.tender, pair.peer, quiet=lambda: None)
    assert rows == [dict(program='claude', state='carried', version='1.2.3', reason=None)]
    peer = shipmod.load(pair.peer.folder)
    pin = peer.program_pins['claude']
    assert (pin.path.name, pin.sha256) == ('claude-1.2.3', pair.digest)
    pin.verified()
    record = tended_pins.carried(peer.runtime, 'claude', '1.2.3', pair.digest)
    assert record['tender'] == 'tender' and record['checked_at'] == '2026-11-28T11:00:00+00:00'
    assert not pin.proof(peer.runtime, '1.2.3').exists()  # never a mark of its own
    assert tended_pins.admitted(peer, 'claude', '1.2.3')['source'] == 'carried'
    check, version = doctor.program_observation('claude', peer.runtime, ship=peer)
    assert version == '1.2.3'
    assert 'proven by qd check on tender at 2026-11-28T11:00:00+00:00, carried with its pin' in check.detail
    assert tended_pins.carry(pair.tender, peer, quiet=lambda: None)[0]['state'] == 'current'


def test_a_busy_moment_leaves_the_pin_staged_and_a_retry_declares_it(pair):
    mark(pair.tender)
    rows = tended_pins.carry(pair.tender, pair.peer, quiet=lambda: 'worker: a turn is open')
    assert rows[0]['state'] == 'staged' and 'worker: a turn is open' in rows[0]['reason']
    assert shipmod.load(pair.peer.folder).program_pins == {}
    assert (pair.peer.runtime / 'programs' / 'claude-1.2.3').is_file()
    rows = tended_pins.carry(pair.tender, shipmod.load(pair.peer.folder), quiet=lambda: None)
    assert rows[0]['state'] == 'carried'


def test_a_different_file_under_the_pins_name_is_never_replaced(pair):
    mark(pair.tender)
    executable(pair.peer.runtime / 'programs' / 'claude-1.2.3', version='6.6.6')
    rows = tended_pins.carry(pair.tender, pair.peer, quiet=lambda: None)
    assert rows[0]['state'] == 'failed' and 'SHA-256 does not match' in rows[0]['reason']
    assert shipmod.load(pair.peer.folder).program_pins == {}


def test_a_changed_tender_executable_is_refused(pair):
    mark(pair.tender)
    path = pair.tender.program_pins['claude'].path
    path.chmod(0o700)
    path.write_text('#!/bin/sh\nprintf "1.2.3\\n" # changed\n')
    path.chmod(0o500)
    rows = tended_pins.carry(pair.tender, pair.peer, quiet=lambda: None)
    assert rows[0]['state'] == 'failed' and shipmod.load(pair.peer.folder).program_pins == {}


def test_a_ship_that_does_not_run_the_program_gets_no_pin(pair):
    mark(pair.tender)
    peer = SimpleNamespace(**{**pair.peer.__dict__, 'seats': {}})
    assert tended_pins.carry(pair.tender, peer, quiet=lambda: None) == []


# -- the quiet proof --------------------------------------------------------------------------------------------------


def test_quiet_names_a_queued_service_request_before_any_seat(pair, monkeypatch):
    monkeypatch.setattr(tended_sync.request_queue, 'pending',
                        lambda runtime: [dict(id='r1', seat='worker', kind='relaunch', claimed=False)])
    assert tended_sync.quiet(pair.peer, None) == ('busy', 'worker: a relaunch request waits in its service')


def test_quiet_reads_each_seat_by_the_relaunch_rule(pair, monkeypatch):
    class FakeSeat:
        def __init__(self, ship, spec, tmux):
            self.name = spec.name
            self.harness = SimpleNamespace(state=lambda record: object())

        def record(self):
            return Path('/nonexistent')

    monkeypatch.setattr('quarterdeck.seat.Seat', FakeSeat)
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: ('live', None))
    monkeypatch.setattr(idle, 'execution', lambda seat, state: state)
    holds = iter([idle.Hold('turn-open', 'a turn is open'),
                  idle.Hold('completion', 'its last input has no recorded completion'), None, None, None])
    monkeypatch.setattr(idle, 'check', lambda state, seat=None, explicit=False: next(holds))
    attempts = SimpleNamespace(latest=lambda name: {})
    monkeypatch.setattr('quarterdeck.post.Attempts', lambda runtime: attempts)
    screens = iter([SimpleNamespace(box='hello'), None])
    monkeypatch.setattr('quarterdeck.door.Door', lambda seat: SimpleNamespace(screen=lambda: next(screens)))
    monkeypatch.setattr(idle, 'at_rest', lambda screen: screen is None)
    assert tended_sync.quiet(pair.peer, None) == ('busy', 'worker: a turn is open')
    assert tended_sync.quiet(pair.peer, None) == ('uncertain', 'worker: its last input has no recorded completion')
    assert tended_sync.quiet(pair.peer, None) == ('busy', f'worker: {idle.BOX.reason}')
    assert tended_sync.quiet(pair.peer, None) == ('quiet', None)
    attempts.latest = lambda name: {'m': 'pending'}
    assert tended_sync.quiet(pair.peer, None) == ('busy', 'worker: a delivery to it is not confirmed')


def test_a_seat_without_a_launch_is_quiet(pair):
    assert tended_sync.quiet(pair.peer, None) == ('quiet', None)


def launch(pane='%1', pid=4242, start='77', harness='claude', argv=('claude',), pool='test'):
    return SimpleNamespace(pane=pane, pid=pid, start=start, harness=harness, argv=list(argv), pool=pool)


def test_down_is_concluded_only_from_checked_launch_evidence(pair, monkeypatch):
    from quarterdeck import seat as seatmod, servicectl
    from quarterdeck.seat import LaunchUnreadable, Seat
    seat = Seat(pair.peer, pair.peer.seats['worker'], SimpleNamespace())
    saved = {'now': None}

    def launched(self):
        if isinstance(saved['now'], Exception):
            raise saved['now']
        return saved['now']
    monkeypatch.setattr(seatmod.Seat, 'launched', launched)
    panes = {'now': None}

    def lifecycle(self, found):
        if isinstance(panes['now'], Exception):
            raise panes['now']
        return panes['now']
    monkeypatch.setattr(seatmod.Seat, '_lifecycle_pane', lifecycle)
    alive = {'now': None}
    monkeypatch.setattr(servicectl, 'process_start', lambda pid: alive['now'])
    assert tended_sync.seat_live(seat) == ('down', None)  # never launched
    saved['now'] = LaunchUnreadable('moved')
    assert tended_sync.seat_live(seat) == ('uncertain', 'its launch record is unreadable')
    saved['now'] = launch()
    panes['now'] = ShipError('worker: launch identity changed; retained for inspection')
    assert tended_sync.seat_live(seat) == ('uncertain', 'its launch does not prove the pane it names')
    panes['now'] = None
    alive['now'] = '77'
    assert tended_sync.seat_live(seat) == ('uncertain', 'its program still runs outside a live pane')
    alive['now'] = '99'  # a later process under the same pid: the launch's program has ended
    assert tended_sync.seat_live(seat) == ('down', None)
    alive['now'] = None
    assert tended_sync.seat_live(seat) == ('down', None)
    saved['now'] = launch(start=None)  # an older launch that saved no process start
    alive['now'] = '12'
    assert tended_sync.seat_live(seat) == (
        'uncertain', 'its launch saved no process start, and a process with its pid still runs')
    alive['now'] = None
    assert tended_sync.seat_live(seat) == ('down', None)  # no process under its pid: proved ended
    saved['now'] = launch()
    panes['now'] = SimpleNamespace(dead=True)
    assert tended_sync.seat_live(seat) == ('down', None)
    panes['now'] = SimpleNamespace(dead=False)
    assert tended_sync.seat_live(seat) == ('live', None)
    monkeypatch.setattr(seatmod.Seat, 'pane', lambda self: None)  # an unproved pane is never taken for a down seat
    panes['now'] = ShipError('identity')
    assert tended_sync.quiet(pair.peer, None) == (
        'uncertain', 'worker: its launch does not prove the pane it names')


# -- the command ------------------------------------------------------------------------------------------------------


def test_a_seat_environment_is_refused_by_name():
    with pytest.raises(ShipError, match='plain environment; unset QD_SEAT, TMUX'):
        tended_sync.require_plain({'QD_SEAT': 'first', 'TMUX': '/tmp/x,1,0', 'HOME': '/h'})
    tended_sync.require_plain({'HOME': '/h'})


def test_the_tenders_commit_needs_its_service_and_its_record_to_agree(pair, monkeypatch):
    monkeypatch.setattr(tended_copies, 'observe', lambda runtime: dict(commit=None, source='copy', reason=None))
    with pytest.raises(ShipError, match='its service is not running'):
        tended_sync.tender_commit(pair.tender)
    monkeypatch.setattr(tended_copies, 'observe', lambda runtime: running(A))
    monkeypatch.setattr(copy_state, 'select', lambda folder: SimpleNamespace(fact=dict(commit=B)))
    with pytest.raises(ShipError, match='does not say so'):
        tended_sync.tender_commit(pair.tender)
    monkeypatch.setattr(copy_state, 'select', lambda folder: SimpleNamespace(fact=dict(commit=A)))
    assert tended_sync.tender_commit(pair.tender) == A


@pytest.fixture
def command(pair, monkeypatch):
    """run() with the installer, the doctor and the clock stood in for; the quiet proof is set by the test."""
    for name in tended_sync.PLAIN:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tended_sync, 'tender_commit', lambda tender: B)
    monkeypatch.setattr(install, 'source_repo', lambda ship: Path('/repo'))
    monkeypatch.setattr(install, 'resolve_target', lambda repo, ref: (repo, ref))
    monkeypatch.setattr(install, 'sync_archive', lambda repo, commit: SimpleNamespace(guarded=False, commit=commit))
    monkeypatch.setattr(tended_sync.fleet, 'tended_ships', lambda tender: {'mission': pair.peer})
    monkeypatch.setattr(tended_sync, 'Tmux', SimpleNamespace(for_ship=lambda ship: None))
    copies = {'now': A}
    monkeypatch.setattr(tended_sync.sync_all, 'observe', lambda folder: (copies['now'], None))
    upgrades = []

    def upgrade(ship, ref, tmux, *, target, archive, quiet):
        if (reason := quiet()) is not None:
            raise install.NotQuiet(reason)
        upgrades.append(target)
        copies['now'] = target[1]
        return [f'installed {target[1][:7]}']
    monkeypatch.setattr(install, 'upgrade', upgrade)
    doctor_result = {'now': dict(ok=False, failed=['sign-in test'], reason=None)}
    monkeypatch.setattr(tended_sync, 'doctor', lambda peer: doctor_result['now'])
    restarts = {'now': [dict(seat='worker', state='scheduled', reason=None)]}
    reconciled = []
    monkeypatch.setattr(tended_sync, 'reconcile_restarts', lambda tender, peer, pins: reconciled.append(
        [pin['state'] for pin in pins]) or restarts['now'])
    return SimpleNamespace(upgrades=upgrades, copies=copies, reconciled=reconciled, doctor=doctor_result,
                           restarts=restarts)


def codex_sync_record(path, *, exec_call=True, with_input=True, unmeasured_item=False, version='0.166.0'):
    identity = {'turn_id': 'generated-turn'} if version == '0.177.1' else {}
    rows = [('session_meta', {'cli_version': version}), ('event_msg', {'type': 'task_started', **identity})]
    if with_input:
        rows.append(('response_item', {'type': 'message', 'role': 'user',
                                       'content': [{'type': 'input_text', 'text': 'Synthetic question'}]}))
    if exec_call:
        rows.extend([
            ('response_item', {'type': 'function_call', 'name': 'functions.exec',
                               'call_id': 'generated-call', 'arguments': '{}'}),
            ('response_item', {'type': 'function_call_output', 'call_id': 'generated-call', 'output': 'Synthetic result'}),
        ])
    rows.append(('event_msg', {'type': 'task_complete', 'last_agent_message': 'Synthetic answer', **identity}))
    if unmeasured_item:
        rows.append(('event_msg', {'type': 'item_completed', 'thread_id': 'thread-example',
                                   'turn_id': 'turn-example', 'started_at_ms': 10, 'completed_at_ms': 20,
                                   'item': {'type': 'Unmeasured', 'id': 'native-example'}}))
    path.write_text(''.join(json.dumps(dict(type=kind, payload=payload,
                                            timestamp=(T0 + timedelta(seconds=n)).isoformat())) + '\n'
                            for n, (kind, payload) in enumerate(rows)))
    return path


@pytest.mark.parametrize(('case', 'version', 'frame', 'expected', 'captures'), [
    ('at-rest', '0.166.0', 'background-none', ('synced', None), 2),
    ('background', '0.166.0', 'background-one',
     ('busy', 'worker: tools pending: its screen shows 1 terminal in the background'), 1),
    ('unmeasured-version', '0.166.1', 'background-none', ('uncertain', 'worker: tool state unknown'), 0),
    ('record-known', '0.166.1', 'background-none', ('synced', None), 2),
    ('no-input-completion', '0.166.0', 'background-none', ('uncertain', 'worker: tool state unknown'), 0),
    ('unsettled-delivery', '0.166.0', 'background-none', ('busy', 'worker: a delivery to it is not confirmed'), 1),
    ('draft', '0.166.0', 'background-none',
     ('uncertain', 'worker: tool state unknown: its screen is not the composer at rest'), 1),
], ids=['at-rest', 'background', 'unmeasured-version', 'record-known', 'no-input-completion', 'unsettled-delivery',
        'draft'])
def test_sync_uses_codex_quiet_evidence(pair, command, monkeypatch, tmp_path, case, version, frame, expected, captures):
    from quarterdeck.harness.codex import CodexHarness

    spec_file = pair.peer.folder / 'ship.toml'
    spec_file.write_text(spec_file.read_text().replace('provider = "anthropic"', 'provider = "openai"')
                         .replace('harness = "claude"', 'harness = "codex"'))
    record = codex_sync_record(tmp_path / 'generated.jsonl', exec_call=case != 'record-known',
                               with_input=case != 'no-input-completion')
    harness = CodexHarness()
    saved = SimpleNamespace(version=version)
    pane = SimpleNamespace(id='%1', pid=4242)
    text = (Path(__file__).parents[1] / 'fixtures' / 'codex' / '0.166.0' / (frame + '.txt')).read_text()
    if case == 'draft':
        text = text.replace('Ask Codex to do anything', 'Synthetic unsent draft')
    read_panes = []

    def read_pane():
        read_panes.append(pane)
        return pane, text

    def seat(peer, spec, tmux):
        assert spec.harness == 'codex'
        return SimpleNamespace(harness=harness, tmux=tmux, record=lambda: record, launched=lambda: saved, read_pane=read_pane)

    monkeypatch.setattr('quarterdeck.seat.Seat', seat)
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: ('live', None))
    if case == 'unsettled-delivery':
        monkeypatch.setattr('quarterdeck.post.Attempts.latest', lambda self, name: {'synthetic-message': 'pending'})
    state = harness.state(record)
    assert state.turn_open is False and state.queued == ()
    assert state.pending_tools == (() if case == 'record-known' else None)
    command.doctor['now'] = dict(ok=True, failed=[], reason=None)
    command.restarts['now'] = []
    result = tended_sync.run(pair.tender, wait=0)
    row, = result['ships']
    assert (row['disposition'], row['reason']) == expected
    assert command.upgrades == ([(Path('/repo'), B)] if expected[0] == 'synced' else [])
    assert len(read_panes) == captures


@pytest.mark.parametrize('exec_call', [False, True])
def test_unmeasured_item_adds_only_tool_uncertainty_to_a_generated_codex_record(tmp_path, exec_call):
    from quarterdeck.harness.codex import CodexHarness

    harness = CodexHarness()
    before = harness.state(codex_sync_record(tmp_path / 'before.jsonl', exec_call=exec_call))
    after = harness.state(codex_sync_record(tmp_path / 'after.jsonl', exec_call=exec_call, unmeasured_item=True))
    assert before.pending_tools == (None if exec_call else ())
    assert after == replace(before, pending_tools=None, last_write=after.last_write)


@pytest.mark.parametrize('case,expected,reads', [
    ('incomplete', ('uncertain', 'worker: tool state unknown'), []),
    ('unmeasured', ('uncertain', 'worker: tool state unknown'), ['launch']),
    ('unreadable', ('uncertain', 'worker: tool state unknown: its screen could not be read'), ['launch']),
    ('rest', ('quiet', None), ['launch', 'screen']),
    ('busy', ('busy', 'worker: tools pending: its screen shows 1 terminal in the background'), ['launch', 'screen']),
])
def test_other_programs_use_only_the_ordinary_second_witness(pair, monkeypatch, case, expected, reads):
    from quarterdeck.harness.types import Screen, State, Tokens, Turn

    turn = Turn(0, T0, T0 + timedelta(seconds=1), 'Question', 'Answer', None, Tokens())
    state = State(turns=1, last_input_at=T0, completed_turns=() if case == 'incomplete' else (turn,),
                  pending_tools=None)
    events = []
    ordinary = idle.second

    def second(seat, state, hold):
        events.append('second')
        return ordinary(seat, state, hold)

    def launched():
        events.append('launch')
        if case == 'unreadable':
            raise OSError
        return SimpleNamespace(version='other' if case == 'unmeasured' else 'measured')

    def screen():
        events.append('screen')
        return Screen('generated', box='', working=False)

    harness = SimpleNamespace(name='claude', state=lambda record: state, background_versions=('measured',),
                              background=lambda frame, version: (('terminal', 1),) if case == 'busy' else ())
    seat = SimpleNamespace(harness=harness, launched=launched, record=lambda: Path('generated'))
    monkeypatch.setattr('quarterdeck.seat.Seat', lambda *args: seat)
    monkeypatch.setattr('quarterdeck.door.Door', lambda seat: SimpleNamespace(screen=screen))
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: ('live', None))
    monkeypatch.setattr(idle, 'second', second)
    assert tended_sync.quiet(pair.peer, None) == expected
    assert events == ['second', *reads]


@pytest.fixture
def small_rest(pair, command, tmp_path, monkeypatch):
    """A retained synthetic launch, opaque execution and one completed reply. Every row is generated."""
    from quarterdeck.harness.codex import CodexHarness
    from quarterdeck.seat import Launched
    from quarterdeck.tmux import Pane

    declaration = pair.peer.folder / 'ship.toml'
    declaration.write_text(declaration.read_text().replace('provider = "anthropic"', 'provider = "openai"')
                           .replace('harness = "claude"', 'harness = "codex"'))
    path = codex_sync_record(tmp_path / 'generated.jsonl', version='0.177.1')
    launch = Launched('%3', 4242, T0.isoformat(), 'test', None, ['codex'], '0.177.1', harness='codex', start='77')
    pane = Pane('%3', 'session', 'window', 4242, 283, 61, False, False, None)
    status = '  Model high · ~/generated · '
    lines = [''] * 61
    lines[10] = '› Synthetic question'
    lines[38] = '• Synthetic answer'
    lines[-6:] = [' ', ' ' * 283, '› Ask Codex to do anything'.ljust(283), ' ' * 283,
                  (status + 'x' * (63 - len(status))).ljust(283), '  ← for agents · ? for shortcuts ']
    case = SimpleNamespace(launch=launch, pane=pane, fresh=pane, retained=True, joined=path,
                           process='77', captures=0, rows=lines, change=lambda: None)

    def capture():
        case.captures += 1
        frame = case.pane, '\n'.join(case.rows) + '\n'
        case.change()
        return frame

    case.seat = SimpleNamespace(harness=CodexHarness(), tmux=None, session=SimpleNamespace(human=False),
                                record=lambda: path, launched=lambda: case.launch, lookup_record=lambda: case.joined,
                                _join_retained=lambda record, saved: case.retained and saved == case.launch,
                                read_pane=capture, pane=lambda: case.fresh)
    monkeypatch.setattr('quarterdeck.seat.Seat', lambda *args: case.seat)
    monkeypatch.setattr('quarterdeck.servicectl.process_start', lambda pid: case.process)
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: ('live', None))
    command.doctor['now'] = dict(ok=True, failed=[], reason=None)
    command.restarts['now'] = []
    return case


def test_small_plain_rest_only_settles_the_tended_wait(pair, command, small_rest):
    from quarterdeck.door import Door
    from quarterdeck.harness import queue_witness
    from quarterdeck.harness.base import record_fingerprint
    from quarterdeck.harness.types import Screen

    case = small_rest
    seat = case.seat
    state = seat.harness.state(seat.record())
    door = Door(seat)
    launch = case.launch
    key = (launch.pane, launch.pid, launch.at, launch.version)
    witness = (key, str(case.joined), record_fingerprint(case.joined))
    assert door.witnessing() and door.closed_witness() == witness
    screen = door.screen()
    assert door.capture_witness == witness == door.closed_witness()
    assert door.captured_pane == case.pane and (case.pane.width, case.pane.height) == (283, 61)
    assert screen == seat.harness.screen_at_width(door.captured_text, 283)
    assert type(screen) is Screen and idle.at_rest(screen)
    assert state.pending_tools is None and state.completed_turns[-1].successful
    assert idle.second(seat, state, idle.check(state), screen=screen)[1].dimension == 'tools-unknown'
    assert seat.harness.background(screen, '0.177.1') is None
    assert queue_witness.preview(seat, screen, case.pane, '0.177.1', state, case.launch)
    case.captures = 0
    row, = tended_sync.run(pair.tender)['ships']
    assert row['disposition'] == 'synced' and command.upgrades == [(Path('/repo'), B)]
    assert case.captures == 2  # first proof, then the installer under its lock


def test_small_rest_rejects_the_same_reply_one_row_earlier(pair, small_rest):
    rows = small_rest.rows
    rows[37], rows[38] = rows[38], rows[37]
    kind, reason = tended_sync.quiet(pair.peer, None)
    assert kind == 'uncertain' and 'tool state unknown' in reason


def test_small_rest_is_proved_again_under_lock(pair, command, small_rest):
    case = small_rest

    def draft():
        case.rows[57] = '› Synthetic draft'
    case.change = draft
    row, = tended_sync.run(pair.tender)['ships']
    assert row['disposition'] == 'busy' and row['reason'].startswith('at the last boundary')
    assert case.captures == 2 and not command.upgrades


def test_small_rest_keeps_unconfirmed_delivery_busy(pair, command, small_rest, monkeypatch):
    monkeypatch.setattr('quarterdeck.post.Attempts.latest', lambda self, name: {'generated': 'blind'})
    row, = tended_sync.run(pair.tender)['ships']
    assert row['disposition'] == 'busy' and 'not confirmed' in row['reason']
    assert small_rest.captures == 1 and not command.upgrades


@pytest.mark.parametrize('index,value', [
    (0, '  • Windows Terminal'), (1, 'terminal'), (1, '  2 background terminals running'), (2, '1 background'),
    (3, '• Working (1s • esc to interrupt)'), (4, 'earlier esc to interrupt'), (5, 'elapsed (12s)'),
    (6, 'Queued follow-up inputs'), (7, '  ↳ pending'), (8, '─' * 283), (9, 'x' * 284), (10, 'bad\t'),
    (13, '  Model high · ~/other'), (14, '  ← for agents · ? for shortcuts'),
    (11, '› Ask Codex to do anything'), (12, '• Synthetic answer'), (38, '• Other reply'),
    (39, '› later question'), (41, 'extra'), (55, ''), (56, ' ' * 282), (57, '› draft'),
    (58, '  continuation'), (59, '  Model high fast · ~/generated'.ljust(283)),
    (59, '  Model high · not-a-path'.ljust(283)), (59, '  Model high · ~/short'.ljust(283)),
    (60, '  ← for agents · ? for shortcuts'), (60, '  changed footer'),
])
def test_small_rest_rejects_competing_signs_and_other_rows(pair, small_rest, index, value):
    small_rest.rows[index] = value
    kind, reason = tended_sync.quiet(pair.peer, None)
    assert kind == 'uncertain' and 'tool state unknown' in reason


@pytest.mark.parametrize('change', [
    'release', 'mode', 'dead', 'width', 'height', 'missing-row', 'pid', 'pane', 'resize', 'absent',
    'retention', 'rejoin', 'append', 'replace', 'restart', 'process', 'old-turn', 'no-start',
    'unretained', 'mode-after', 'changed-after', 'human', 'missing-geometry',
])
def test_small_rest_needs_a_stable_launch_record_and_pane(pair, small_rest, change):
    case = small_rest
    if change == 'release':
        case.launch = replace(case.launch, version='0.178.0')
    elif change == 'missing-row':
        case.rows.pop(0)
    elif change == 'unretained':
        case.retained = False
    elif change == 'human':
        case.seat.session.human = True
    elif change == 'mode-after':
        case.fresh = replace(case.pane, in_mode=True)
    elif change == 'changed-after':
        def fresh():
            case.retained = False
            return case.pane
        case.seat.pane = fresh
    elif change == 'missing-geometry':
        case.pane = case.fresh = replace(case.pane, width=None)
    elif change == 'resize':
        case.fresh = replace(case.pane, width=282)
    elif change == 'absent':
        case.fresh = None
    elif change == 'old-turn':
        case.launch = replace(case.launch, at=(T0 + timedelta(seconds=2)).isoformat())
    elif change == 'no-start':
        case.launch = replace(case.launch, start=None)
    elif change in ('mode', 'dead', 'width', 'height', 'pid', 'pane'):
        edit = dict(mode=dict(in_mode=True), dead=dict(dead=True), width=dict(width=284),
                    height=dict(height=62), pid=dict(pid=4243), pane=dict(id='%4'))
        case.pane = case.fresh = replace(case.pane, **edit[change])
    else:
        def change_during_capture():
            if change == 'retention':
                case.retained = False
            elif change == 'rejoin':
                case.joined = None
            elif change == 'append':
                with case.joined.open('a') as stream:
                    stream.write('\n')
            elif change == 'replace':
                other = case.joined.with_suffix('.other')
                other.write_bytes(case.joined.read_bytes())
                other.replace(case.joined)
            elif change == 'restart':
                case.launch = replace(case.launch, at=(T0 - timedelta(seconds=1)).isoformat())
            elif change == 'process':
                case.process = '78'
        case.change = change_during_capture
    kind, reason = tended_sync.quiet(pair.peer, None)
    assert kind == 'uncertain' and 'tool state unknown' in reason


@pytest.mark.parametrize('change', ['active', 'open', 'queued', 'pending', 'queue-error', 'turn-open', 'missing',
                                    'earlier', 'untimed', 'unsuccessful', 'outside', 'empty', 'no-input'])
def test_small_rest_cannot_settle_a_second_record_hold(pair, small_rest, monkeypatch, change):
    from quarterdeck.harness.types import ActiveTool

    seat = small_rest.seat
    state = seat.harness.state(seat.record())
    last = state.completed_turns[-1]
    changes = {
        'active': dict(active_tools=(ActiveTool('generated', T0),)), 'open': dict(open_tool='generated'),
        'queued': dict(queued=('generated',)), 'pending': dict(pending_tools=('generated',)),
        'queue-error': dict(queue_error='unknown'), 'turn-open': dict(turn_open=True),
        'missing': dict(completed_turns=()), 'earlier': dict(turns=state.turns + 1),
        'untimed': dict(completed_turns=(replace(last, timed=False),)),
        'unsuccessful': dict(completed_turns=(replace(last, successful=None),)),
        'outside': dict(last_input_at=last.ended + timedelta(seconds=1)),
        'empty': dict(completed_turns=(replace(last, reply=''),)),
        'no-input': dict(completed_turns=(replace(last, input=''),)),
    }
    monkeypatch.setattr(seat.harness, 'state', lambda record: replace(state, **changes[change]))
    assert tended_sync.quiet(pair.peer, None)[0] in ('busy', 'uncertain')


def test_a_busy_ship_is_left_undisturbed_then_synced_at_a_later_quiet_moment(pair, command, monkeypatch):
    mark(pair.tender)
    readings = iter([('busy', 'worker: a turn is open')] * 3)
    monkeypatch.setattr(tended_sync, 'quiet', lambda peer, tmux: next(readings))
    moments = iter([0.0, 0.0, 5.0, 10.0])
    sleeps = []
    data = tended_sync.run(pair.tender, wait=10, clock=lambda: next(moments), sleep=sleeps.append)
    assert data['exit'] == 1 and command.upgrades == [] and sleeps == [5.0, 5.0]
    assert tended_sync.render(data) == [f'tender runs {B[:7]}; 1 tended ship',
                                        'mission: busy, left undisturbed after 10s: worker: a turn is open'
                                        ' · no open orders']
    assert shipmod.load(pair.peer.folder).program_pins == {}
    monkeypatch.setattr(tended_sync, 'quiet', lambda peer, tmux: ('quiet', None))
    data = tended_sync.run(pair.tender)
    assert command.upgrades == [(Path('/repo'), B)]
    assert tended_sync.render(data)[1] == (f'mission: synced to {B[:7]} · pins: claude 1.2.3 carried · '
                                           'restarts: worker scheduled · doctor: 1 failed (sign-in test)'
                                           ' · still to do · no open orders')
    assert data['exit'] == 1 and data['ships'][0]['open'] == ['restart worker scheduled', 'doctor']
    # A rerun reconciles again, though the pin is now current: nothing is silently skipped.
    data = tended_sync.run(pair.tender)
    assert command.reconciled == [['carried'], ['current']]
    assert tended_sync.render(data)[1].startswith(f'mission: already on {B[:7]} · pins: claude 1.2.3 current')
    command.restarts['now'] = [dict(seat='worker', state='running', reason=None)]
    command.doctor['now'] = dict(ok=True, failed=[], reason=None)
    data = tended_sync.run(pair.tender)
    assert data['exit'] == 0 and data['ok'] and tended_sync.render(data)[1].endswith(' · done · no open orders')


def test_a_failed_doctor_or_an_unscheduled_restart_keeps_the_result_open(pair, command, monkeypatch):
    mark(pair.tender)
    monkeypatch.setattr(tended_sync, 'quiet', lambda peer, tmux: ('quiet', None))
    command.doctor['now'] = dict(ok=True, failed=[], reason=None)
    command.restarts['now'] = [dict(seat='worker', state='unscheduled', reason='OSError: disk full')]
    data = tended_sync.run(pair.tender)
    assert data['exit'] == 1 and data['ships'][0]['open'] == ['restart worker unscheduled']
    assert 'restarts: worker unscheduled (OSError: disk full)' in tended_sync.render(data)[1]
    command.restarts['now'] = []
    command.doctor['now'] = dict(ok=None, failed=[], reason='doctor output unreadable')
    data = tended_sync.run(pair.tender)
    assert data['exit'] == 1 and data['ships'][0]['open'] == ['doctor']


def test_busy_at_the_installers_last_boundary_changes_nothing(pair, command, monkeypatch):
    readings = iter([('quiet', None), ('uncertain', 'worker: its record is unreadable')])
    monkeypatch.setattr(tended_sync, 'quiet', lambda peer, tmux: next(readings))
    data = tended_sync.run(pair.tender)
    row = data['ships'][0]
    assert (row['disposition'], row['reason']) == ('busy', 'at the last boundary: worker: its record is unreadable')
    assert command.upgrades == [] and data['exit'] == 1


def test_a_failed_ship_does_not_stop_the_next(pair, command, monkeypatch, tmp_path):
    other = SimpleNamespace(folder=tmp_path / 'project' / 'ships' / 'zeta')
    monkeypatch.setattr(tended_sync.fleet, 'tended_ships', lambda tender: {'mission': pair.peer, 'zeta': other})
    monkeypatch.setattr(tended_sync, 'quiet', lambda peer, tmux: ('quiet', None))
    data = tended_sync.run(pair.tender)
    assert [row['disposition'] for row in data['ships']] == ['synced', 'failed']
    assert data['exit'] == 2 and 'cannot load its declaration' in data['ships'][1]['reason']


def test_one_ships_unreadable_evidence_stays_in_its_own_result(pair, command, monkeypatch, tmp_path):
    folder = pair.peer.folder.parent / 'zeta'
    folder.mkdir()
    (folder / 'ship.toml').write_text(declaration('zeta', tended=True))
    zeta = shipmod.load(folder)
    monkeypatch.setattr(tended_sync.fleet, 'tended_ships', lambda tender: {'mission': pair.peer, 'zeta': zeta})

    def quiet(peer, tmux):
        if peer.folder == pair.peer.folder:
            raise PermissionError('requests folder')
        return 'quiet', None
    monkeypatch.setattr(tended_sync, 'quiet', quiet)
    calls = iter([OSError('orders'), dict(count=0, oldest=None, at=None, reason=None)])

    def orders(peer, now=None):
        found = next(calls)
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(tended_sync, 'open_orders', orders)
    data = tended_sync.run(pair.tender)
    assert [row['disposition'] for row in data['ships']] == ['failed', 'synced']
    assert data['ships'][0]['reason'] == 'OSError: orders'
    monkeypatch.setattr(tended_sync, 'open_orders', lambda peer, now=None: dict(count=0, oldest=None, at=None,
                                                                                reason=None))
    data = tended_sync.run(pair.tender)
    assert [(row['disposition'], row['reason']) for row in data['ships']] == [
        ('uncertain', 'its quiet could not be read (PermissionError)'), ('current', None)]


def test_the_wait_is_bounded():
    with pytest.raises(ShipError, match='0 to 1200'):
        tended_sync.run(SimpleNamespace(), wait=1201)


def test_the_installer_refuses_at_its_last_boundary_with_nothing_journalled(tmp_path, monkeypatch):
    folder = tmp_path / 'ship'
    folder.mkdir()
    (folder / 'ship.toml').write_text(declaration('alone'))
    ship = shipmod.load(folder)
    monkeypatch.setattr(install, 'recover', lambda ship: [])
    monkeypatch.setattr(install, '_recover', lambda ship, data, **kw: [])
    monkeypatch.setattr(install.copy_state, 'select', lambda *a, **k: SimpleNamespace(qd=None, fact=None, state=None))
    archive = install.SyncArchive(A, b'', False)
    with pytest.raises(install.NotQuiet, match='worker: a turn is open'):
        install.upgrade(ship, A, None, target=(tmp_path, A), archive=archive, quiet=lambda: 'worker: a turn is open')
    assert (install._state(ship.runtime).get('pending')) is None


def test_the_command_line_keeps_its_routes_apart(capsys):
    for words in (['sync', '--tended', '--all'], ['sync', '--tended', 'HEAD'], ['sync', '--tended', '--back'],
                  ['sync', '--wait', '5']):
        assert cli.main(['--ship', '/nonexistent/ship', *words]) == 2, words
        assert ('--tended' in capsys.readouterr().err)


# -- group rounds and open orders --------------------------------------------------------------------------------------


def notice(**changes):
    found = dict(id='rep-1', kind='report', to='captain', at='2026-11-28T12:00:00+00:00', re='ord-1',
                 body='group reviewers · ord-1 · all filed', subject=None, due=None, speed=None)
    found['from'] = 'ship'
    found.update(changes)
    return found


def journal(runtime, name, notice):
    folder = runtime / 'post' / 'groups'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{name}.json').write_text(json.dumps(dict(format=1, group='reviewers', lead='captain', notice=notice,
                                                         root={}, copies=[])))


def test_only_a_valid_terminal_notice_ends_a_group_round(pair, tmp_path):
    from quarterdeck import post
    assert post.SHIP == 'ship'
    runtime = pair.peer.runtime
    assert tended_sync.open_round(runtime) is None
    journal(runtime, 'ord-1', notice())
    assert tended_sync.open_round(runtime) is None
    for wrong in (dict(kind='order'), dict(to='worker'), dict(re='ord-2'), dict(id=''), {'from': 'captain'},
                  dict(id='ord-1')):
        journal(runtime, 'ord-1', notice(**wrong))
        assert tended_sync.open_round(runtime) == (
            'uncertain', 'group round ord-1: its terminal notice is malformed or does not match its round'), wrong
    journal(runtime, 'ord-1', {'id': 'rep-1'})
    assert tended_sync.open_round(runtime)[0] == 'uncertain'
    for at in ('', 'yesterday', '2026-11-28T12:00:00', 20261128, None):  # empty, not a time, naive, not text
        journal(runtime, 'ord-1', notice(at=at))
        assert tended_sync.open_round(runtime) == (
            'uncertain', 'group round ord-1: its terminal notice is malformed or does not match its round'), at
    for broken in (dict(format=2), dict(format='1'), dict(format=None), dict(format=True), dict(format=1.0)):
        path = runtime / 'post' / 'groups' / 'ord-1.json'
        path.write_text(json.dumps({**dict(group='reviewers', lead='captain', notice=notice(), root={}, copies=[]),
                                    **broken}))
        assert tended_sync.open_round(runtime) == ('uncertain', 'group round ord-1: its journal is malformed'), broken
    journal(runtime, 'ord-1', notice())
    journal(runtime, 'ord-2', None)
    assert tended_sync.open_round(runtime) == ('busy', 'group reviewers round ord-2 has no terminal notice')
    (runtime / 'post' / 'groups' / 'ord-2.json').unlink()
    (runtime / 'post' / 'groups' / 'ord-3.json').symlink_to(tmp_path / 'elsewhere.json')
    (tmp_path / 'elsewhere.json').write_text('{}')
    assert tended_sync.open_round(runtime) == ('uncertain', 'group round ord-3: its journal is unreadable')


def test_quiet_passes_over_only_its_own_pin_restarts_proved_unclaimed(pair, monkeypatch):
    from quarterdeck import request_queue
    path = request_queue.enqueue(pair.peer.runtime, 'relaunch', {'seat': 'worker', 'resume': True,
                                                                'program_pin': dict(program='claude')}, name='pin')
    assert tended_sync.quiet(pair.peer, None) == ('quiet', None)
    for claimed in (True, None):
        monkeypatch.setattr(request_queue, 'claimed', lambda found, value=claimed: value)
        assert tended_sync.quiet(pair.peer, None) == ('busy', 'worker: a restart request waits in its service')
    monkeypatch.undo()
    journal(pair.peer.runtime, 'ord-9', None)
    assert tended_sync.quiet(pair.peer, None) == ('busy', 'group reviewers round ord-9 has no terminal notice')
    path.unlink()


def test_open_orders_are_counted_with_the_oldest_and_never_wait(pair):
    from quarterdeck import post
    store = post.Store(pair.peer.runtime)
    first = store.prepare('order', 'captain', 'worker', 'first thing')
    store.write(first)
    store.write(store.prepare('order', 'captain', 'worker', 'second thing'))
    found = tended_sync.open_orders(pair.peer)
    assert (found['count'], found['oldest']) == (2, first.id)
    assert tended_sync._orders_text(found) == f' · open orders: 2, oldest {first.id} at {found["at"]}'


# -- strict resume ----------------------------------------------------------------------------------------------------


@pytest.fixture
def pinned(pair):
    """The tended ship with the tender's tested Claude pin carried and declared."""
    mark(pair.tender)
    assert tended_pins.carry(pair.tender, pair.peer, quiet=lambda: None)[0]['state'] == 'carried'
    peer = shipmod.load(pair.peer.folder)
    return SimpleNamespace(peer=peer, pin=peer.program_pins['claude'], digest=pair.digest)


@pytest.fixture
def strict_seat(pinned, monkeypatch):
    from quarterdeck import seat as seatmod
    seat = seatmod.Seat(pinned.peer, pinned.peer.seats['worker'], SimpleNamespace())
    world = dict(hand=False, screened=False, walled=None, launched=launch(argv=['claude']), unproved=None)
    monkeypatch.setattr(seatmod.Seat, '_never_resumed', lambda self: world['hand'])
    monkeypatch.setattr(seatmod.Seat, '_screened', lambda self: world['screened'])
    monkeypatch.setattr(seatmod.Seat, '_off_wall_destination', lambda self: world['walled'])
    monkeypatch.setattr(seatmod.Seat, 'launched', lambda self: world['launched'])
    resumes = []

    def require_resume(self, spec=None, *, pool=None, expected=None):
        resumes.append(pool)
        if world['unproved']:
            from quarterdeck.harness import resume_target
            raise resume_target.Unproved(self.name, world['unproved'])
        return 'target'
    monkeypatch.setattr(seatmod.Seat, '_require_resume', require_resume)
    return SimpleNamespace(seat=seat, world=world, resumes=resumes, digest=pinned.digest)


def test_strict_resume_holds_a_hand_a_screened_record_and_another_programs_fallback(strict_seat, monkeypatch):
    from quarterdeck.seat import StrictResumeHeld
    seat, world, digest = strict_seat.seat, strict_seat.world, strict_seat.digest
    assert seat.strict_resume('claude', digest) == (None, 'target')  # same program, own pool: it continues
    assert strict_seat.resumes == [None]
    cases = [(dict(hand=True), 'fresh-only', 'a hand starts fresh on every launch'),
             (dict(screened=True), 'fresh-only', 'a screened pull request'),
             (dict(launched=launch(harness='codex', argv=['codex'])), 'program', 'it runs codex, not claude'),
             (dict(unproved='no saved conversation'), 'continuity', r'not proved resumable \(no saved conversation\)')]
    for change, dimension, words in cases:
        saved = dict(world)
        world.update(change)
        with pytest.raises(StrictResumeHeld, match=words) as held:
            seat.strict_resume('claude', digest)
        assert held.value.dimension == dimension and 'never starts a new conversation' in str(held.value)
        world.update(saved)
    with pytest.raises(StrictResumeHeld, match='no longer 000000000000') as held:
        seat.strict_resume('claude', '0' * 64)
    assert held.value.dimension == 'superseded'
    monkeypatch.setattr(type(seat), 'declaration', property(lambda self: SimpleNamespace(
        for_pool=lambda pool: SimpleNamespace(harness='codex' if pool == 'spare' else 'claude'))))
    world['walled'] = ('spare', 'walled')
    with pytest.raises(StrictResumeHeld, match='next choice, spare, runs another program') as held:
        seat.strict_resume('claude', digest)
    assert held.value.dimension == 'fallback'
    world['walled'] = ('twin', 'walled')  # a walled pool whose choice runs the same program resumes there
    assert seat.strict_resume('claude', digest) == ('twin', 'target')
    assert strict_seat.resumes[-1] == 'twin'


@pytest.fixture
def committing(strict_seat, monkeypatch):
    """Seat.restart's own steps recorded, with the down and the launch stood in for."""
    from contextlib import nullcontext
    from quarterdeck import recovery, relaunch_intent, seat as seatmod
    steps, world = [], strict_seat.world
    hooks = {'selection': lambda: None}
    monkeypatch.setattr(seatmod.Seat, '_lifecycle', lambda self, **kw: (steps.append('claim'), nullcontext())[1])
    monkeypatch.setattr(seatmod.Seat, '_accept_pool', lambda self, *a, **k: None)
    monkeypatch.setattr(recovery, 'require_clear', lambda seat: None)
    monkeypatch.setattr(seatmod.Seat, '_relaunch_off_wall', lambda self, **kw: steps.append('off-wall') and None)

    def observe(self, *args):
        steps.append('selection')
        hooks['selection']()
        return ('v', None)
    monkeypatch.setattr(seatmod.Seat, '_observe_selection', observe)
    monkeypatch.setattr(relaunch_intent, 'record_destination',
                        lambda seat, resume, **kw: steps.append(('destination', resume, kw.get('target'))))
    monkeypatch.setattr(seatmod.Seat, '_relaunch_down', lambda self: steps.append('down') or 'down')
    monkeypatch.setattr(seatmod.Seat, 'move_to', lambda self, pool: steps.append(('move', pool)))
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, resume=True, **kw: steps.append(
        ('up', resume, kw.get('target'))) or 'up')
    return SimpleNamespace(steps=steps, world=world, hooks=hooks, seat=strict_seat.seat, digest=strict_seat.digest)


def test_a_strict_restart_refuses_under_its_claim_before_any_down_or_selection(committing):
    from quarterdeck.seat import StrictResumeHeld
    seat, steps, world = committing.seat, committing.steps, committing.world
    world['hand'] = True
    with pytest.raises(StrictResumeHeld):
        seat.restart(strict=('claude', committing.digest))
    assert steps == ['claim']
    steps.clear()
    assert 'a hand starts fresh' in seat.restart()  # the ordinary restart is unchanged: a hand starts fresh
    assert ('up', False, None) in steps and 'off-wall' in steps
    world['hand'] = False
    steps.clear()
    seat.restart(strict=('claude', committing.digest))
    # The committing branch decides nothing anew: the proved target reaches the destination and the launch.
    assert steps == ['claim', 'selection', ('destination', True, 'target'), 'down', ('up', True, 'target')]


def test_a_strict_restart_commits_the_proved_same_program_pool(committing, monkeypatch):
    seat, steps, world = committing.seat, committing.steps, committing.world
    monkeypatch.setattr(type(seat), 'declaration', property(lambda self: SimpleNamespace(
        for_pool=lambda pool: replace_spec(self.spec))))
    monkeypatch.setattr(type(seat.ship), 'pool', lambda self, name: SimpleNamespace(name=name))  # synthetic 'twin'
    world['walled'] = ('twin', 'walled')
    seat.restart(strict=('claude', committing.digest))
    assert steps == ['claim', 'selection', ('destination', True, 'target'), 'down', ('move', 'twin'),
                     ('up', True, 'target')]


def replace_spec(spec):
    from dataclasses import replace
    return replace(spec)


def test_a_fallback_or_resume_fact_changed_before_retirement_holds_the_restart(committing, monkeypatch):
    from quarterdeck.seat import StrictResumeHeld
    seat, steps, world, hooks = committing.seat, committing.steps, committing.world, committing.hooks
    monkeypatch.setattr(type(seat), 'declaration', property(lambda self: SimpleNamespace(
        for_pool=lambda pool: replace_spec(self.spec))))
    for change in (dict(walled=('twin', 'walled')), dict(unproved='the record was replaced'),
                   dict(walled=('spare', 'walled'))):
        steps.clear()
        hooks['selection'] = lambda change=change: world.update(change)  # changes while the selection is read
        with pytest.raises(StrictResumeHeld) as held:
            seat.restart(strict=('claude', committing.digest))
        assert held.value.dimension in ('changed', 'continuity', 'fallback')
        assert steps == ['claim', 'selection']  # held before any destination, down or launch
        world.update(walled=None, unproved=None)
    hooks['selection'] = lambda: None
    steps.clear()
    seat.restart(strict=('claude', committing.digest))
    assert steps[-1] == ('up', True, 'target')


def test_the_service_applies_a_pin_restart_through_the_real_strict_restart(pinned, pair, tmp_path, monkeypatch):
    """The whole positive path, deterministic: the service's pin request, Service.relaunch and the real strict
    Seat.restart, with only the native window and process and the idle reading of the record stood in for. The
    pinned executable and the conversation record are synthetic."""
    import os
    from quarterdeck import fresh_handoff, record_owner, request_queue
    from quarterdeck.seat import Seat
    from quarterdeck.service import Service
    from quarterdeck.tmux import Pane
    machine = tmp_path / 'bin' / 'claude'
    executable(machine, version='9.9.9')
    monkeypatch.setenv('PATH', f'{machine.parent}{os.pathsep}{os.environ["PATH"]}')
    panes, launches = {}, []

    def open_window(self, argv, env, path, attempt=None):
        pane = Pane(f'%{len(launches) + 1}', 'Crew', self.name, os.getpid(), 100, 25, False, False, None)
        panes[pane.id] = pane
        launches.append(list(argv))
        return pane
    monkeypatch.setattr(Seat, '_open_window', open_window)
    monkeypatch.setattr(Seat, '_path', lambda self: os.environ['PATH'])
    monkeypatch.setattr(Seat, '_survives', lambda *args: None)
    monkeypatch.setattr(Seat, 'fresh', lambda *a, **k: pytest.fail('a fresh start was taken'))
    monkeypatch.setattr(Seat, '_fresh', lambda *a, **k: pytest.fail('a fresh start was taken'))
    monkeypatch.setattr(fresh_handoff, 'resume_unproved', lambda *a, **k: pytest.fail('a new conversation'))
    tmux = SimpleNamespace(pane=panes.get, started=lambda: None)
    spec = pair.peer.seats['worker']
    before = Seat(pair.peer, spec, tmux)  # the ship before its pin: the program on PATH
    before.up(resume=False)
    assert launches[0][0] == 'claude'
    seat = Seat(pinned.peer, spec, tmux)
    previous = seat.launched()
    record = seat.home / 'projects' / 'synthetic' / 'conversation.jsonl'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'type': 'user', 'sessionId': 'conversation', 'timestamp': previous.at,
                                  'message': {'content': 'synthetic question'}}) + '\n')

    def old_process_stops():
        panes.pop(previous.pane)
        return 'synthetic process stopped'
    monkeypatch.setattr(seat, '_relaunch_down', old_process_stops)
    monkeypatch.setattr(idle, 'reading', lambda seat, **kw: (None, None))
    monkeypatch.setattr(Service, 'handoff_quiet', lambda self, seat, state, hold, **kw: None)
    service = Service.__new__(Service)
    service.ship, service.runtime, service.request_wait = pinned.peer, pinned.peer.runtime, None
    answer = service.pin_restart(seat, dict(program='claude', sha256=pinned.digest, version='1.2.3',
                                            tender='tender'))
    assert answer is not None and 'resumed conversa' in answer, answer
    launch = seat.launched()
    assert launches[1][0] == str(pinned.pin.path) and launches[1][-2:] == ['--resume', 'conversation']
    assert launch.resume == 'conversation' and record_owner.launch_reader(launch) == 'claude'
    assert tended_sync.runs_pin(launch, pinned.pin) and pinned.pin.sha256 == pinned.digest
    # Applied once: the bound request now finds the seat on the pin and retires.
    assert service.pin_restart(seat, dict(program='claude', sha256=pinned.digest)) == (
        f'worker already runs the claude pin {pinned.digest[:12]}; nothing to do')


# -- the service's pin restart ----------------------------------------------------------------------------------------


@pytest.fixture
def service(pinned, monkeypatch):
    from quarterdeck.service import Service
    found = Service.__new__(Service)
    found.ship, found.runtime, found.request_wait = pinned.peer, pinned.peer.runtime, None
    relaunched = []
    monkeypatch.setattr(Service, '_relaunch',
                        lambda self, seat, resume, **kw: relaunched.append((resume, kw.get('strict'))) or 'resumed')
    live = {'now': ('live', None)}
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: live['now'])
    return SimpleNamespace(service=found, relaunched=relaunched, live=live, pin=pinned.pin, digest=pinned.digest)


def seat_like(*, human=False, argv=('claude',), harness='claude', strict=None):
    def check(program, digest):
        if strict is not None:
            raise strict
    return SimpleNamespace(name='worker', session=SimpleNamespace(human=human), strict_resume=check,
                           launched=lambda: launch(harness=harness, argv=argv))


def pin_of(service, **changes):
    return {**dict(program='claude', sha256=service.digest, version='1.2.3', tender='tender'), **changes}


def test_a_pin_restart_is_bound_to_its_declared_digest_and_the_running_program(service):
    run = service.service.pin_restart
    assert run(seat_like(), pin_of(service, sha256='0' * 64)) == (
        'worker: superseded: the declared claude pin is no longer 000000000000; not applied')
    assert run(seat_like(harness='codex', argv=['codex']), pin_of(service)) == (
        'worker runs codex, not claude; not applied')
    assert run(seat_like(argv=[str(service.pin.path)]), pin_of(service)) == (
        f'worker already runs the claude pin {service.digest[:12]}; nothing to do')
    service.live['now'] = ('down', None)
    assert run(seat_like(), pin_of(service)) == 'worker is down; its next launch starts the claude pin'
    assert service.relaunched == []


def test_a_pin_restart_names_its_holds_as_measured_waits(service):
    from quarterdeck.seat import StrictResumeHeld
    run = service.service.pin_restart
    assert run(seat_like(human=True), pin_of(service)) is None
    assert service.service.request_wait[0] == 'human-session'
    service.live['now'] = ('uncertain', 'its launch record is unreadable')
    assert run(seat_like(), pin_of(service)) is None
    assert service.service.request_wait == ('launch-unreadable', 'worker: its launch record is unreadable')
    service.live['now'] = ('live', None)
    assert run(seat_like(harness=None, argv=['mystery']), pin_of(service)) is None
    assert service.service.request_wait[0] == 'launch-unreadable'
    assert run(seat_like(strict=StrictResumeHeld('fallback', 'worker: its pool is walled')), pin_of(service)) is None
    assert service.service.request_wait == ('fallback', 'worker: its pool is walled')
    assert service.relaunched == []


def test_a_pin_restart_waits_for_the_group_round_and_the_quiet_rule(pair, service, monkeypatch):
    journal(pair.peer.runtime, 'ord-5', None)
    assert service.service.pin_restart(seat_like(), pin_of(service)) is None
    assert service.service.request_wait == ('group-round', 'group reviewers round ord-5 has no terminal notice')
    (pair.peer.runtime / 'post' / 'groups' / 'ord-5.json').unlink()
    monkeypatch.setattr(idle, 'reading', lambda seat, **kw: (None, None))
    waits = iter([('turn-open', 'claude pin restart waits for the turn in progress'), None])
    monkeypatch.setattr(type(service.service), 'handoff_quiet', lambda self, seat, state, hold, **kw: next(waits))
    assert service.service.pin_restart(seat_like(), pin_of(service)) is None
    assert service.service.request_wait[0] == 'turn-open' and service.relaunched == []
    assert service.service.pin_restart(seat_like(), pin_of(service)) == 'resumed'
    assert service.relaunched == [(True, ('claude', service.digest))]


def test_a_last_boundary_refusal_is_a_cancellable_wait_and_never_a_new_conversation(service, monkeypatch):
    from quarterdeck.harness import resume_target
    from quarterdeck.seat import StrictResumeHeld
    from quarterdeck.service import Service
    refusals = iter([StrictResumeHeld('continuity', 'worker: not resumable now'),
                     resume_target.Unproved('worker', 'no saved conversation')])

    def refused(self, seat, resume, **kw):
        raise next(refusals)
    monkeypatch.setattr(Service, '_relaunch', refused)
    monkeypatch.setattr('quarterdeck.fresh_handoff.resume_unproved',
                        lambda *a, **k: pytest.fail('a new conversation was started'))
    for expected in (('continuity', 'worker: not resumable now'),
                     ('continuity', 'worker: its conversation is not proved resumable (no saved conversation); '
                                    'a pin restart never starts a new conversation')):
        assert service.service.relaunch(seat_like(), True, strict=('claude', service.digest)) is None
        assert service.service.request_wait == expected


# -- reconciling restarts ---------------------------------------------------------------------------------------------


@pytest.fixture
def world(pinned, pair, monkeypatch):
    """Each seat's saved launch and liveness, set by the test; requests are real files in the tended ship."""
    from quarterdeck import request_queue, seat as seatmod
    folder = pinned.peer.folder / 'ship.toml'
    folder.write_text(folder.read_text() + """
[seats.pilot]
session = "crew"
role = "worker"
harness = "claude"
pool = "test"
up = false
""")
    peer = shipmod.load(pinned.peer.folder)
    seats = dict(worker=dict(live=('live', None), launched=launch(pane='%1', argv=['claude'])),
                 pilot=dict(live=('live', None), launched=launch(pane='%2', argv=['claude'])))
    monkeypatch.setattr(tended_sync, 'Tmux', SimpleNamespace(for_ship=lambda ship: None))
    monkeypatch.setattr(tended_sync, 'seat_live', lambda seat: seats[seat.name]['live'])
    monkeypatch.setattr(seatmod.Seat, 'launched', lambda self: seats[self.name]['launched'])
    monkeypatch.setattr(request_queue, 'launch_binding', lambda seat: {'pane': seats[seat.name]['launched'].pane})
    clock = iter(f'12{n:04d}' for n in range(1000))
    monkeypatch.setattr(tended_sync.time, 'strftime', lambda pattern: next(clock))
    current = [dict(program='claude', state='current', version='1.2.3', reason=None)]
    return SimpleNamespace(peer=peer, seats=seats, current=current, pin=pinned.pin, digest=pinned.digest,
                           tender=pair.tender)


def requests_of(peer):
    from quarterdeck import request_queue
    return sorted((request_queue.load(path)['seat'], request_queue.load(path)['program_pin']['sha256'][:6])
                  for path in (peer.runtime / 'requests').glob('*.json'))


def test_a_rerun_after_the_declaration_files_the_restarts_the_first_run_never_reached(world):
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state']) for row in rows] == [('pilot', 'scheduled'), ('worker', 'scheduled')]
    data = tended_sync.request_queue.load(world.peer.runtime / 'requests' / f'{rows[1]["request"]}.json')
    assert data['program_pin'] == dict(program='claude', sha256=world.digest, version='1.2.3', tender='tender')
    # A repeat finds them waiting and files nothing again.
    again = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state']) for row in again] == [('pilot', 'pending'), ('worker', 'pending')]
    assert requests_of(world.peer) == [('pilot', world.digest[:6]), ('worker', world.digest[:6])]


def test_a_scheduling_failure_partway_is_named_and_the_next_run_finishes_it(world, monkeypatch):
    real = tended_sync.request_queue.enqueue
    failures = iter([OSError('disk full')])

    def enqueue(runtime, kind, data, *, name=None):
        if data['seat'] == 'pilot' and (error := next(failures, None)) is not None:
            raise error
        return real(runtime, kind, data, name=name)
    monkeypatch.setattr(tended_sync.request_queue, 'enqueue', enqueue)
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state']) for row in rows] == [('pilot', 'unscheduled'), ('worker', 'scheduled')]
    assert rows[0]['reason'] == 'OSError: disk full'
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state']) for row in rows] == [('pilot', 'scheduled'), ('worker', 'pending')]


def test_seats_on_the_pin_or_another_program_are_not_disturbed(world):
    world.seats['worker']['launched'] = launch(pane='%1', argv=[str(world.pin.path)])  # restarted already
    world.seats['pilot']['launched'] = launch(pane='%2', harness='codex', argv=['codex'])  # a fallback
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state']) for row in rows] == [('worker', 'running')]
    assert requests_of(world.peer) == []


def test_unreadable_launch_and_uncertain_panes_are_named_holds(world):
    world.seats['worker']['live'] = ('uncertain', 'its launch record is unreadable')
    world.seats['pilot']['launched'] = launch(pane='%2', harness=None, argv=['mystery'])
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert [(row['seat'], row['state'], row['reason']) for row in rows] == [
        ('pilot', 'held', 'its launch does not say which program it runs'),
        ('worker', 'held', 'its launch record is unreadable')]
    assert requests_of(world.peer) == []


def test_a_restart_waiting_for_a_superseded_pin_is_not_taken_for_the_new_one(world):
    from quarterdeck import request_queue
    request_queue.enqueue(world.peer.runtime, 'relaunch', {
        'seat': 'worker', 'resume': True, 'origin': {'pane': '%1'},
        'program_pin': dict(program='claude', sha256='0' * 64, version='1.0.0', tender='tender')}, name='old-pin')
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert dict((row['seat'], row['state']) for row in rows)['worker'] == 'scheduled'
    assert ('worker', '000000') in requests_of(world.peer) and ('worker', world.digest[:6]) in requests_of(world.peer)


def test_a_restart_after_a_manual_relaunch_is_filed_for_the_new_launch(world):
    first = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    world.seats['worker']['launched'] = launch(pane='%9', argv=['claude'])  # restarted by hand, not on the pin
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert dict((row['seat'], row['state']) for row in rows)['worker'] == 'scheduled'
    assert first[1]['request'] != rows[1]['request']


def test_a_down_seat_needs_nothing_and_no_target_files_nothing(world):
    world.seats['worker']['live'] = ('down', None)
    world.seats['pilot']['live'] = ('down', None)
    rows = tended_sync.reconcile_restarts(world.tender, world.peer, world.current)
    assert {row['state'] for row in rows} == {'down'}
    assert tended_sync.reconcile_restarts(world.tender, world.peer, [{**world.current[0], 'state': 'untested'}]) == []


# -- bounded evidence and kept pins -----------------------------------------------------------------------------------


def test_oversized_evidence_reads_as_unreadable_without_loading_it(pinned, pair, monkeypatch):
    record = tended_pins.carried_path(pinned.peer.runtime, 'claude', '1.2.3', pinned.digest)
    assert tended_pins.carried(pinned.peer.runtime, 'claude', '1.2.3', pinned.digest) is not None
    record.write_text(' ' * (tended_pins.MAX_BYTES + 1) + '{}')
    monkeypatch.setattr(Path, 'read_bytes', lambda self: pytest.fail('read whole'))
    assert tended_pins.carried(pinned.peer.runtime, 'claude', '1.2.3', pinned.digest) is None
    state = pair.tender.runtime / tended_copies.STATE
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(' ' * (tended_copies.MAX_BYTES + 1))
    assert tended_copies.read(pair.tender.runtime) == {}


def test_a_ships_own_pin_without_matching_tender_evidence_is_named_and_kept(pinned, pair):
    pin = pair.tender.program_pins['claude']
    for path in (pair.tender.runtime / 'proven').iterdir():
        path.unlink()
    rows = tended_pins.carry(pair.tender, pinned.peer, quiet=lambda: None)
    assert rows[0]['state'] == 'untested' and "the ship's own claude pin is kept" in rows[0]['reason']
    tender_file = pair.tender.folder / 'ship.toml'
    tender_file.write_text(tender_file.read_text().split('\n[programs.claude]')[0] + '\n')
    rows = tended_pins.carry(shipmod.load(pair.tender.folder), pinned.peer, quiet=lambda: None)
    assert rows == [dict(program='claude', state='kept', version=None,
                         reason="the tender declares no claude pin; the ship's own pin is kept")]
    assert shipmod.load(pinned.peer.folder).program_pins['claude'].sha256 == pin.sha256


def test_an_uncertain_seat_holds_a_program_it_runs_only_on_a_pool_choice(world, monkeypatch):
    folder = world.peer.folder / 'ship.toml'
    text = folder.read_text().replace('[seats.pilot]\nsession = "crew"\nrole = "worker"\nharness = "claude"\n'
                                      'pool = "test"\n', '[seats.pilot]\nsession = "crew"\nrole = "worker"\n'
                                      'harness = "codex"\npool = [{ pool = "openai", harness = "codex", model = "gpt-6" },'
                                      ' { pool = "test", harness = "claude", model = "claude-test" }]\n')
    folder.write_text(text.replace('[sessions.crew]', '[pools.openai]\nprovider = "openai"\n\n[sessions.crew]', 1))
    peer = shipmod.load(world.peer.folder)
    assert peer.seats['pilot'].harness == 'codex' and peer.seats['pilot'].for_pool('test').harness == 'claude'
    world.seats['pilot']['live'] = ('uncertain', 'its launch saved no process start, and a process with its pid '
                                                 'still runs')
    world.seats['worker']['launched'] = launch(pane='%1', argv=[str(world.pin.path)])
    rows = tended_sync.reconcile_restarts(world.tender, peer, world.current)
    assert [(row['seat'], row['state']) for row in rows] == [('pilot', 'held'), ('worker', 'running')]
    row = dict(disposition='current', pins=world.current, restarts=rows, doctor=dict(ok=True, failed=[], reason=None))
    assert tended_sync.outstanding(row) == ['restart pilot held']  # never reported done


def test_a_format_of_true_is_no_format_in_either_evidence_file(pinned, pair):
    record = tended_pins.carried_path(pinned.peer.runtime, 'claude', '1.2.3', pinned.digest)
    data = json.loads(record.read_text())
    record.write_text(json.dumps({**data, 'format': True}))
    assert tended_pins.carried(pinned.peer.runtime, 'claude', '1.2.3', pinned.digest) is None
    state = pair.tender.runtime / tended_copies.STATE
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(dict(format=True, ships={'mission': dict(commit=A, since='2026-11-28T12:00:00+00:00')},
                                     relations={})))
    assert tended_copies.read(pair.tender.runtime) == {}
    state.write_text(json.dumps(dict(format=1, ships={'mission': dict(commit=A, since='2026-11-28T12:00:00+00:00')},
                                     relations={})))
    assert tended_copies.read(pair.tender.runtime) == {'mission': dict(commit=A, since='2026-11-28T12:00:00+00:00')}

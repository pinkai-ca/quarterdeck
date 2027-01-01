"""Synthetic Claude resumes. Only a confirmed delivery's old physical diagnostics can be put behind it."""

from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, provenance, shutdown, trusted_files
from quarterdeck.harness import admission_keys, claude, handoff_prefix as boundary, record_file
from quarterdeck.seat import Launched, Seat

from .test_claude_handoff_turn_rows import (DELIVERY_UNREAD, forms, person, plain_marked_read,  # noqa: F401
                                            without_marked_rows)


def target(record):
    return SimpleNamespace(record=record, id=record.stem)


def join(world, rows, *, admitted=False):
    """Save the launch and its actual companion before the suffix, then use the ordinary launch reader."""
    seat = world.seat
    seat.folder = seat.ship.runtime / 'seats' / seat.name
    seat.folder.mkdir(parents=True, exist_ok=True)
    record = forms.record(world.tmp_path, rows)
    current = seat.launched()
    prefix = boundary.capture(target(record), None)
    assert prefix is not None
    evidence = dict(sha256='a' * 64, prefix=prefix) if admitted else None
    saved = boundary.capture(target(record), evidence) if admitted else prefix
    launch = Launched(current.pane, current.pid, current.at, current.pool, record.stem, ['claude'], current.version,
                      harness='claude', start='123', provider_route=dict(provider='synthetic', address='default'),
                      program_evidence=evidence, handoff_prefix=saved)
    path = seat.trusted / trusted_files.LAUNCH
    launch.write(path, at_gate=True)
    assert 'handoff_prefix' not in json.loads(path.read_text())
    seat.launched = lambda: Seat._read_launched(seat)
    assert seat.launched() == launch
    (seat.trusted / trusted_files.RECORD).write_text(str(record) + '\n')
    provenance.remember_launch(seat.trusted, record, launch)
    provenance.remember_launch(seat.trusted, record, seat.launched())
    journal = seat.trusted / trusted_files.LAUNCHES
    event, = journal.read_text().splitlines()
    assert json.loads(event) == provenance.launch_event(record, launch)
    assert ('program_evidence' in json.loads(event)) == admitted
    return launch


def answer(world, *, ordinary=True):
    order = world.ask()
    assert order is not None, world.data.get('reason')
    assert world.data['count'] == world.seat.spec.fresh_after_compactions == 2
    handoff = world.answer(order, ordinary=ordinary)
    return order, handoff


def applied(world, order, handoff):
    assert handoff_refresh.check(world.service, world.seat, order.id, world.store) == (handoff, None)
    reply, use, staged = world.act_on(order)
    assert reply.startswith('quill started fresh'), reply
    assert len(staged) == 1 and use['phase'] != 'refused' and use['handoff'] == handoff.id


@pytest.mark.parametrize('admitted', [False, True])
@pytest.mark.parametrize('prior', [False, True])
def test_seven_skips_at_two_compactions(person, admitted, prior):
    # All seven rows are undated. Only their physical positions differ between the two readings.
    person.earlier[3:3] = [plain_marked_read() for _ in range(5)]
    join(person, person.earlier if prior else person.earlier[:3], admitted=admitted)
    order, handoff = answer(person)
    assert [item['line'] for item in claude.inputs(person.record).skipped] == list(range(4, 11))
    if prior:
        applied(person, order, handoff)
    else:
        assert handoff_refresh.check(person.service, person.seat, order.id, person.store) == (None, DELIVERY_UNREAD)


def test_fallback_still_needs_its_independent_tools_proof(person, monkeypatch):
    # The prefix never proves the tools: without the fallback's own reread of the marked rows they stay unproved.
    monkeypatch.setattr(claude._MarkedReadExecution, 'marked_read_bookkeeping', lambda self, entry: False)
    join(person, person.earlier)
    order, _ = answer(person, ordinary=False)
    actual, why = handoff_refresh.check(person.service, person.seat, order.id, person.store)
    assert actual is None and 'The native fallback refused because its tools are open or cannot all be read' in why


@pytest.mark.parametrize('prior', [False, True])
def test_textless_enqueue_is_activity_never_a_receipt(person, prior):
    without_marked_rows(person)
    # A timed completed turn settles the pair before the pause. Even an old timestamp cannot excuse a
    # physical skip after the boundary. No version, session or queue evidence is mocked.
    initial = forms.typed(-2000, 'prompt-initial', 'Synthetic first input')
    initial.update(uuid='initial', parentUuid=None)
    reply = forms.row('assistant', -1999, forms.NEW, uuid='initial-answer', parentUuid='initial',
                      message=dict(role='assistant', id='initial-message', stop_reason='end_turn',
                                   content=[dict(type='text', text='Synthetic first answer')]))
    end = forms.row('system', -1998, forms.NEW, uuid='initial-end', parentUuid='initial-answer',
                    subtype='turn_duration', durationMs=2000)
    person.earlier[:0] = [initial, reply, end, forms.queue('enqueue', -1900), forms.queue('dequeue', -1899)]
    join(person, person.earlier if prior else person.earlier[:3])
    order, handoff = answer(person)
    inputs = claude.inputs(person.record)
    assert [item['line'] for item in inputs.skipped] == [4]
    assert all(item.at.isoformat() != forms.stamp(-1900) for item in inputs)
    assert not person.seat.harness.state(person.record).queued
    assert forms.stamp(-1900) in [stamp.isoformat() for stamp in person.seat.harness.person_inputs(person.record, ())]
    if prior:
        applied(person, order, handoff)
    else:
        assert handoff_refresh.check(person.service, person.seat, order.id, person.store) == (None, DELIVERY_UNREAD)


def readable(world, launch):
    return boundary.receipts_readable(world.seat, launch, world.record, claude.inputs(world.record))


def test_an_omitted_ninth_diagnostic_cannot_hide_current_input(person):
    person.earlier.extend(plain_marked_read() for _ in range(6))
    launch = join(person, person.earlier)
    assert readable(person, launch)
    with person.record.open('a') as stream:
        stream.write(json.dumps(plain_marked_read()) + '\n')
    assert claude.inputs(person.record).diagnostics()['omitted'] == 1
    assert not readable(person, launch)


@pytest.mark.parametrize('change', ['missing', 'new', 'session', 'record', 'device', 'digest', 'boolean', 'shrink',
                                    'partial', 'different', 'replacement', 'raw-limit', 'wrong-program'])
def test_exact_prefix_required(person, change, monkeypatch):
    launch = join(person, person.earlier)
    assert readable(person, launch)
    record = person.record
    inputs = claude.inputs(record)
    raw = record.read_bytes()
    prefix = launch.handoff_prefix
    if change == 'missing':
        launch = replace(launch, handoff_prefix=None)
    elif change == 'new':
        launch = replace(launch, resume=None)
    elif change == 'wrong-program':
        launch = replace(launch, harness='other')
    elif change == 'shrink':
        record.write_bytes(raw[:-1])
    elif change == 'different':
        record.write_bytes(raw.replace(b'Synthetic earlier input', b'Synthetic changed input'))
        assert record.stat().st_size == len(raw) and record.read_bytes() != raw
    elif change == 'replacement':
        other = record.with_suffix('.tmp')
        other.write_bytes(raw)
        other.replace(record)
    elif change == 'partial':
        part = raw[:-1]
        launch = replace(launch, handoff_prefix=dict(prefix, length=len(part), sha256=hashlib.sha256(part).hexdigest()))
    elif change == 'raw-limit':
        monkeypatch.setattr(record_file, 'CLAUDE_STREAM_BOUND', len(raw) - 1)
        assert boundary.capture(target(record), None) is None
    else:
        edits = dict(session=dict(session='other'), record=dict(record='other'), device=dict(device=prefix['device'] + 1),
                     digest=dict(sha256='?'), boolean=dict(length=True))
        launch = replace(launch, handoff_prefix=dict(prefix, **edits[change]))
    if change in ('partial', 'record', 'session', 'boolean', 'device', 'digest', 'missing'):
        launch.write(person.seat.trusted / trusted_files.LAUNCH, at_gate=True)
        assert person.seat.launched() == launch
    assert not boundary.receipts_readable(person.seat, launch, record, inputs)


@pytest.mark.parametrize('change', ['absent', 'duplicate', 'other-record', 'other-instant-form', 'partial',
                                    'malformed', 'limit', 'wrong-pool', 'unprojected'])
def test_journal_must_name_one_exact_launch_across_every_record(person, change, monkeypatch):
    launch = join(person, person.earlier, admitted=True)
    assert readable(person, launch)
    journal = person.seat.trusted / trusted_files.LAUNCHES
    saved = journal.read_text()
    event = json.loads(saved)
    if change == 'absent':
        journal.unlink()
    elif change == 'partial':
        journal.write_text(saved.rstrip())
    elif change == 'malformed':
        journal.write_text(saved + '{\n')
    elif change == 'limit':
        monkeypatch.setattr(boundary, 'JOURNAL_LIMIT', len(saved.encode()) - 1)
    elif change == 'wrong-pool':
        journal.write_text(json.dumps(dict(event, pool='another')) + '\n')
    elif change == 'unprojected':
        del event['program_evidence']
        journal.write_text(json.dumps(event) + '\n')
        assert provenance.retained_launch(person.seat.trusted, person.record, launch)
    else:
        if change != 'duplicate':
            event['record'] = 'another'
        if change == 'other-instant-form':
            event['at'] = launch.at.replace('+00:00', 'Z')
        journal.write_text(saved + json.dumps(event) + '\n')
    assert not readable(person, launch)


def test_only_a_proved_exit_before_a_resume_and_complete_record_can_supply_a_prefix(person, monkeypatch):
    old = SimpleNamespace(pid=123, start='456')
    resume = target(person.record)
    monkeypatch.setattr(shutdown, 'process_gone', lambda identity: False)
    assert not boundary.after_exit('claude', resume, old)
    monkeypatch.setattr(shutdown, 'process_gone', lambda identity: identity == vars(old))
    assert boundary.after_exit('claude', resume, old)
    assert not boundary.after_exit('claude', None, old)
    assert not boundary.after_exit('other', resume, old)
    person.record.write_bytes(b'{}')
    assert boundary.capture(resume, None) is None


@pytest.mark.parametrize('admitted', [True, False])
def test_independent_stream_does_not_increase_the_admitted_bound(person, monkeypatch, admitted):
    monkeypatch.setattr(admission_keys, 'MAX_RECORD_PROOF', 1)
    launch = join(person, person.earlier, admitted=admitted)
    assert readable(person, launch) is (not admitted)


@pytest.mark.parametrize('resume,admitted,line_bytes,side_bytes', [
    (False, False, 198, 205), (True, False, 198, 402), (False, True, 336, 205), (True, True, 471, 243),
])
def test_exact_serialized_sizes_and_unchanged_journal(tmp_path, resume, admitted, line_bytes, side_bytes):
    from pathlib import Path

    record = Path('/synthetic/session.jsonl')  # logical name only
    prefix = dict(record=str(record), session='session', device=8, inode=42, length=3,
                  sha256=hashlib.sha256(b'{}\n').hexdigest())
    evidence = dict(sha256='a' * 64, prefix=prefix if resume else None) if admitted else None
    original = Launched('%3456', 3456, forms.stamp(-5), 'synthetic', 'session' if resume else None,
                        ['claude'], forms.NEW, harness='claude', start='123', program_evidence=evidence,
                        provider_route=dict(provider='synthetic', address='default'))
    current = replace(original, handoff_prefix=(boundary.PROGRAM_REFERENCE if admitted else prefix) if resume else None)
    path = tmp_path / trusted_files.LAUNCH
    side = provenance.launch_route_path(tmp_path, original)
    original.write(path)
    saved = path.read_bytes()
    assert len(side.read_bytes()) == 205
    current.write(path, at_gate=True)
    assert path.read_bytes() == saved
    assert len(side.read_bytes()) == side_bytes
    expected = (json.dumps(provenance.launch_event(record, original)) + '\n').encode()
    assert len(expected) == line_bytes
    assert (json.dumps(provenance.launch_event(record, current)) + '\n').encode() == expected


def test_missing_pin_or_companion_after_the_join_holds(person):
    launch = join(person, person.earlier)
    pin = person.seat.trusted / trusted_files.RECORD
    pin.write_text('other\n')
    assert not readable(person, launch)
    pin.write_text(str(person.record) + '\n')
    assert readable(person, launch)
    provenance.launch_route_path(person.seat.trusted, launch).unlink()
    assert not readable(person, person.seat.launched())


def test_unstable_read_is_not_a_boundary(person, monkeypatch):
    launch = join(person, person.earlier)
    inputs = claude.inputs(person.record)
    read = record_file.Opened.read

    def append(source, size):
        block = read(source, size)
        if source.path == person.record:
            with person.record.open('ab') as stream:
                stream.write(b'{}\n')
        return block

    monkeypatch.setattr(record_file.Opened, 'read', append)
    assert not boundary.receipts_readable(person.seat, launch, person.record, inputs)


def test_first_current_row_holds_even_beside_seven_old_skips(person):
    person.earlier.extend(plain_marked_read() for _ in range(5))
    launch = join(person, person.earlier)
    assert readable(person, launch)
    with person.record.open('a') as stream:
        stream.write(json.dumps(forms.queue('enqueue', -3600)) + '\n')
    assert len(claude.inputs(person.record).skipped) == 8
    assert not readable(person, launch)
    assert claude.UNRECORDED in person.seat.harness.state(person.record).queued


def test_same_launch_update_without_the_optional_field_preserves_the_original(person):
    launch = join(person, person.earlier, admitted=True)
    before = saved_files(person, launch)
    replace(launch, handoff_prefix=None, notice='updated').write(person.seat.trusted / trusted_files.LAUNCH)
    assert person.seat.launched() == replace(launch, notice='updated')
    assert saved_files(person, launch) == before


@pytest.mark.parametrize('tail', [b'{}\r\n', b'{"value":"\\u0000"}\xff\n', b'{}\npartial'])
def test_incomplete_or_ambiguous_physical_layout_is_not_captured(person, tail):
    with person.record.open('ab') as stream:
        stream.write(tail)
    assert boundary.capture(target(person.record), None) is None


def saved_files(world, launch):
    """The immutable route bytes and their file identity, plus the exact join and the original prefix."""
    folder = world.seat.trusted
    route = provenance.launch_route_path(folder, launch)
    prefix = json.loads((folder / trusted_files.LAUNCH).read_text()).get('program_evidence')
    return (route.read_bytes(), route.stat().st_ino, (folder / trusted_files.LAUNCHES).read_bytes(),
            json.dumps(prefix).encode())


@pytest.mark.parametrize('admitted', [False, True])
@pytest.mark.parametrize('opening', [False, True])
def test_initial_gate_writes_the_whole_pre_start_proof(person, monkeypatch, admitted, opening):
    from quarterdeck import durable, launch_opening, seat as seat_module
    from quarterdeck.harness.types import Launch

    seat, record = person.seat, person.record
    seat.folder = seat.ship.runtime / 'seats' / seat.name
    seat.spec.harness = 'claude'
    seat.harness.program_pin = None
    old = SimpleNamespace(pid=222, start='111')
    events = []

    def ended(identity):
        assert identity == vars(old)
        events.append('ended')
        return True

    def executable(ship, name, argv, resume, pin):
        events.append('executable')
        if admitted:
            return dict(sha256='a' * 64, prefix=boundary.capture(resume, None))

    measure = boundary._measure

    def measured(*args):
        events.append('measure')
        return measure(*args)

    monkeypatch.setattr(shutdown, 'process_gone', ended)
    monkeypatch.setattr(admission_keys, 'launch_evidence', executable)
    monkeypatch.setattr(boundary, '_measure', measured)
    monkeypatch.setattr(seat_module, 'process_start', lambda pid: '123')
    argv = ['claude']
    evidence, prefix = boundary.before_start(seat.ship, 'claude', argv, target(record), None, old)
    assert events == ['ended', 'executable', 'measure']
    raw = record.read_bytes()
    with record.open('ab') as stream:
        stream.write(b'{}\n')  # publication cannot extend the pre-start boundary
    current = seat.launched()
    pane = SimpleNamespace(id=current.pane, pid=current.pid)
    pool = SimpleNamespace(name=current.pool, paid_by_key=False)
    plan = Launch(tuple(argv), price=dict(model='synthetic'), notice='initial',
                  deferred_opening='synthetic opening' if opening else None)
    original_replace = durable.os.replace

    def observe(source, destination, *args, **kwargs):
        if getattr(destination, 'parent', None) == seat.trusted / provenance.LAUNCH_ROUTES:
            assert not destination.exists()
            assert source.parent == destination.parent and json.loads(source.read_bytes())['handoff_prefix'] == prefix
            events.append('atomic route')
        return original_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(durable.os, 'replace', observe)
    launch = Seat._gated_launch(seat, pane, current.at, pool, record.stem, argv, current.version, [], plan,
                                dict(provider='synthetic', address='default'), None, (), program_evidence=evidence,
                                handoff_prefix=prefix)
    assert events == ['ended', 'executable', 'measure', 'atomic route']
    assert Seat._read_launched(seat) == launch
    assert launch_opening.path_for(seat, launch).exists() is opening
    proof = launch.program_evidence['prefix'] if admitted else launch.handoff_prefix
    assert (proof['length'], proof['sha256']) == (len(raw), hashlib.sha256(raw).hexdigest())
    assert (launch.handoff_prefix == boundary.PROGRAM_REFERENCE) is admitted
    assert (launch.program_evidence is not None) is admitted


@pytest.mark.parametrize('admitted', [False, True])
@pytest.mark.parametrize('writer', ['answer', 'opening-notice', 'price', 'launch-price'])
def test_each_same_launch_writer_preserves_exact_evidence(person, monkeypatch, admitted, writer):
    from quarterdeck import door, launch_opening, pricing

    seat = person.seat
    launch = join(person, person.earlier, admitted=admitted)
    path = seat.trusted / trusted_files.LAUNCH
    before = saved_files(person, launch)
    if writer == 'answer':
        updated = Seat.record_answer(seat, launch, dict(question='synthetic', answer='yes'))
        assert updated.answered == [dict(question='synthetic', answer='yes')]
    elif writer == 'opening-notice':
        seat.pane = lambda: SimpleNamespace(id=launch.pane, pid=launch.pid)
        seat.home = person.record.parents[2]
        launch_opening.prepare(seat, launch, 'synthetic opening')
        monkeypatch.setattr(door.Door, 'deliver', lambda *args, **kwargs: SimpleNamespace(result='delivered'))
        updated = launch_opening.deliver(seat, launch, readiness=lambda *_: (True, 'synthetic notice'))
        assert updated.notice == 'synthetic notice' and launch_opening.delivered(seat, 'synthetic opening')
    elif writer == 'price':
        pricing.save_price(path, launch.price)
        updated = launch
    else:
        updated = replace(launch, price=dict(model='new'))
        updated.write(path)
    assert seat.launched() == updated
    assert saved_files(person, launch) == before
    if writer == 'launch-price':
        # Byte preservation is not authority for a price that disagrees with the existing journal.
        assert not readable(person, updated)
    else:
        assert boundary.receipt_inputs(seat, updated, person.record) is not None


@pytest.mark.parametrize('admitted', [False, True])
def test_rewrite_during_receipt_collection_even_with_identical_bytes_holds(person, monkeypatch, admitted):
    from quarterdeck import durable

    seat = person.seat
    launch = join(person, person.earlier, admitted=admitted)
    path = provenance.launch_route_path(seat.trusted, launch)
    read = seat.harness.inputs

    def rewrite(record):
        inputs = read(record)
        durable.replace_file(path, path.read_text())
        return inputs

    monkeypatch.setattr(seat.harness, 'inputs', rewrite)
    assert boundary.receipt_inputs(seat, launch, person.record) is None
    assert seat.launched() == launch


def test_same_launch_updates_cannot_restore_or_relabel_a_lost_prefix(person):
    seat = person.seat
    launch = join(person, person.earlier)
    path = provenance.launch_route_path(seat.trusted, launch)
    path.unlink()
    for updated in (replace(launch, notice='updated'), replace(launch, start='other')):
        updated.write(seat.trusted / trusted_files.LAUNCH)
        assert not provenance.launch_route_path(seat.trusted, updated).exists()
        assert seat.launched().handoff_prefix is None
        assert boundary.receipt_inputs(seat, seat.launched(), person.record) is None


@pytest.mark.parametrize('admitted', [False, True])
@pytest.mark.parametrize('already_trusted', [False, True])
def test_migration_preserves_existing_proof_and_never_creates_one(person, monkeypatch, admitted, already_trusted):
    """The ordinary migration API on generated files, with and without a prior trusted join."""
    from quarterdeck import seat as seat_module, seat_migration

    seat = person.seat
    launch = join(person, person.earlier, admitted=admitted)
    before = saved_files(person, launch)
    old = seat.ship.runtime / 'seats' / seat.name
    files = (trusted_files.LAUNCH, trusted_files.PRICE, trusted_files.RECORD, trusted_files.LAUNCHES)
    for name in files:
        (old / name).write_bytes((seat.trusted / name).read_bytes())
    # Only the ordinary legacy files move. A route companion is never adopted from the old folder.
    provenance.save_launch_route(old, launch, at_gate=True)
    if not already_trusted:
        for name in files:
            (seat.trusted / name).unlink()
        provenance.launch_route_path(seat.trusted, launch).unlink()
    spec = SimpleNamespace(name=seat.name, pools=[launch.pool], for_pool=lambda _: SimpleNamespace(harness='claude'))
    seat.ship.pool = lambda _: SimpleNamespace(price=None)
    command = 'sh ' + str(old / trusted_files.LAUNCH_SCRIPT)
    tmux = SimpleNamespace(started_with=lambda: [(launch.pane, launch.pid, False, command)])
    monkeypatch.setattr(seat_module, 'process_start', lambda pid: launch.start)
    seat_migration.migrate(seat.ship, spec, tmux)
    assert seat_migration.done(seat.ship.runtime, seat.name)
    assert (seat.trusted / trusted_files.LAUNCHES).read_bytes() == before[2]
    saved = seat.launched()
    assert saved.program_evidence == launch.program_evidence
    if already_trusted:
        assert saved_files(person, launch) == before
        assert saved == launch and readable(person, saved)
    else:
        assert not provenance.launch_route_path(seat.trusted, launch).exists()
        assert saved.handoff_prefix is None and not readable(person, saved)


@pytest.mark.parametrize('admitted', [False, True])
def test_legacy_route_projection_and_rollback(person, admitted):
    """Read the two fields and optional release artifact used by the old route loader."""
    from quarterdeck import durable
    from quarterdeck.seat import parse_launch

    seat = person.seat
    launch = join(person, person.earlier, admitted=admitted)
    path = provenance.launch_route_path(seat.trusted, launch)
    raw = (seat.trusted / trusted_files.LAUNCH).read_text()
    data = parse_launch(raw, seat.name)
    assert 'handoff_prefix' not in data
    side = json.loads(path.read_text())
    assert side['identity'] == provenance.launch_route_binding(Launched(**data))
    assert side['provider_route'] == launch.provider_route and provenance.valid_provider_route(side['provider_route'])
    assert side.get('release_artifact') == launch.release_artifact
    # An old writer can replace the companion with its own shape. No reader can infer the missing field.
    del side['handoff_prefix']
    durable.replace_file(path, json.dumps(side) + '\n')
    assert seat.launched() == replace(launch, handoff_prefix=None)
    assert not readable(person, seat.launched())


@pytest.mark.parametrize('admitted', [False, True])
def test_cut_at_companion_rename_never_publishes_a_partial_proof(person, monkeypatch, admitted):
    from quarterdeck import durable

    seat = person.seat
    launch = join(person, person.earlier, admitted=admitted)
    before = saved_files(person, launch)
    next_launch = replace(launch, at=forms.stamp(-1), pid=launch.pid + 1, start='124')
    side = provenance.launch_route_path(seat.trusted, next_launch)
    rename = durable.os.replace

    def interrupt(source, destination, *args, **kwargs):
        if destination == side:
            assert json.loads(source.read_bytes())['handoff_prefix'] == next_launch.handoff_prefix
            raise OSError('synthetic cut')
        return rename(source, destination, *args, **kwargs)

    monkeypatch.setattr(durable.os, 'replace', interrupt)
    with pytest.raises(OSError, match='synthetic cut'):
        next_launch.write(seat.trusted / trusted_files.LAUNCH, at_gate=True)
    assert not side.exists() and seat.launched() == launch
    assert saved_files(person, launch) == before


def test_no_prior_exit_means_no_handoff_exception_even_for_an_executable_proof(person, monkeypatch):
    evidence = dict(sha256='a' * 64, prefix=boundary.capture(target(person.record), None))
    monkeypatch.setattr(shutdown, 'process_gone', lambda _: False)
    monkeypatch.setattr(admission_keys, 'launch_evidence', lambda *_: evidence)
    previous = SimpleNamespace(pid=222, start='111')
    assert boundary.before_start(person.seat.ship, 'claude', ['claude'], target(person.record), None,
                                 previous) == (evidence, None)


# -- the same prefix as a restart's physical boundary (earlier_launches.ended_by_boot) -------------------------------

def restarted(world, *, admitted=False, earlier_record=None):
    """The current launch joined with its own pre-gate prefix, and the launch before it, on the same record, journaled
    two hours earlier: the shape of a launch begun before a machine restart and its resume after it."""
    from datetime import datetime, timedelta
    from quarterdeck import earlier_launches

    launch = join(world, world.earlier, admitted=admitted)
    journal = world.seat.trusted / trusted_files.LAUNCHES
    current = datetime.fromisoformat(launch.at)
    before = dict(record=earlier_record or str(world.record), at=(current - timedelta(hours=2)).isoformat(),
                  pool=launch.pool)
    journal.write_text(json.dumps(before) + '\n' + journal.read_text())
    history = earlier_launches._history(world.seat.trusted)
    assert [at for at, _ in history] == [datetime.fromisoformat(before['at']), current]
    return launch, history, current - timedelta(minutes=10)


@pytest.mark.parametrize('admitted', [False, True])
def test_the_resumed_launchs_own_prefix_proves_a_launch_before_the_restart_ended(person, monkeypatch, admitted):
    from quarterdeck import earlier_launches

    launch, history, boot = restarted(person, admitted=admitted)
    monkeypatch.setattr(earlier_launches, 'boot_time', lambda: boot)
    assert earlier_launches.ended_by_boot(person.seat, launch, str(person.record), history) == (history[0][0], boot)


@pytest.mark.parametrize('change', ['record changed inside the prefix', 'no prefix', 'not a resume', 'another record',
                                    'journal names another join', 'boot before the earlier launch'])
def test_a_restart_without_the_exact_prefix_or_order_holds(person, monkeypatch, change):
    from datetime import timedelta
    from quarterdeck import earlier_launches

    launch, history, boot = restarted(person, earlier_record='/other/record.jsonl' if change == 'another record'
                                      else None)
    record = person.record
    if change == 'record changed inside the prefix':
        raw = record.read_bytes()
        record.write_bytes(raw.replace(b'Synthetic earlier input', b'Synthetic changed input'))
        assert record.stat().st_size == len(raw)
    elif change == 'no prefix':
        launch = replace(launch, handoff_prefix=None)
        launch.write(person.seat.trusted / trusted_files.LAUNCH, at_gate=True)
    elif change == 'not a resume':
        launch = replace(launch, resume=None)
    elif change == 'journal names another join':
        journal = person.seat.trusted / trusted_files.LAUNCHES
        lines = journal.read_text().splitlines()
        journal.write_text('\n'.join([*lines, json.dumps(dict(json.loads(lines[-1]), record='another'))]) + '\n')
    elif change == 'boot before the earlier launch':
        boot = history[0][0] - timedelta(minutes=5)
    monkeypatch.setattr(earlier_launches, 'boot_time', lambda: boot)
    history = earlier_launches._history(person.seat.trusted) or history
    assert earlier_launches.ended_by_boot(person.seat, launch, str(record), history) is None


# -- every row after the cut dates itself at or after the current launch's start (restart_cut) -----------------------

def after_start(launch, seconds):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(launch.at) + timedelta(seconds=seconds)).isoformat()


def consumer_row(source, when, session):
    """A row written after the cut, of each kind the counted projection takes a time from, dated WHEN by its own
    top-level 'timestamp'."""
    base = dict(sessionId=session, isSidechain=False, uuid=f'synthetic-{source}', parentUuid=None, timestamp=when)
    call = dict(type='tool_use', id='toolu_SyntheticCall', name='Bash', input=dict(command='true'))
    result = dict(type='tool_result', tool_use_id='toolu_SyntheticCall', content='done')
    return {
        'call (called_at)': dict(base, type='assistant', message=dict(role='assistant', content=[call])),
        'acknowledgement (started, acknowledged_at)': dict(base, type='user', message=dict(role='user',
                                                                                           content=[result])),
        'queue (exit times, latest)': dict(type='queue-operation', operation='enqueue', sessionId=session,
                                           timestamp=when, content='<task-notification>synthetic</task-notification>'),
        'notice (other_evidence_at)': dict(base, type='user', origin=dict(kind='task-notification'),
                                           message=dict(role='user', content='<task-notification>synthetic'
                                                                             '</task-notification>')),
        'agent call (agent.started)': dict(base, type='assistant', message=dict(role='assistant', content=[
            dict(call, id='toolu_SyntheticAgent', name='Agent', input=dict(prompt='synthetic'))])),
        'agent result (agent.acknowledged)': dict(base, type='user', toolUseResult=dict(
            isAsync=True, status='async_launched', agentId='synthetic-child', outputFile='/synthetic/output'),
            message=dict(role='user', content=[dict(result, tool_use_id='toolu_SyntheticAgent')])),
    }[source]


SOURCES = ['call (called_at)', 'acknowledgement (started, acknowledged_at)', 'queue (exit times, latest)',
           'notice (other_evidence_at)', 'agent call (agent.started)', 'agent result (agent.acknowledged)']


def cut(world, launch, history, boot, monkeypatch):
    from quarterdeck import earlier_launches
    monkeypatch.setattr(earlier_launches, 'boot_time', lambda: boot)
    return earlier_launches.ended_by_boot(world.seat, launch, str(world.record), history)


def append(world, *lines):
    with world.record.open('ab') as stream:
        for line in lines:
            stream.write(line if isinstance(line, bytes) else (json.dumps(line) + '\n').encode())


@pytest.mark.parametrize('source', SOURCES)
def test_a_row_after_the_cut_dated_from_the_start_keeps_the_proof(person, monkeypatch, source):
    launch, history, boot = restarted(person)
    append(person, consumer_row(source, after_start(launch, 0), person.record.stem),
           consumer_row(source, after_start(launch, 30), person.record.stem))
    assert cut(person, launch, history, boot, monkeypatch) == (history[0][0], boot)


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('dated', ['in the earlier window', 'between the boot and the start'])
def test_a_row_after_the_cut_dated_before_the_start_holds_whatever_the_consumer_takes_from_it(
        person, monkeypatch, source, dated):
    launch, history, boot = restarted(person)
    seconds = -3600 if dated == 'in the earlier window' else -60  # the boot is ten minutes before the start
    append(person, consumer_row(source, after_start(launch, seconds), person.record.stem))
    assert cut(person, launch, history, boot, monkeypatch) is None


@pytest.mark.parametrize('fault', ['naive time', 'unparseable time', 'numeric time', 'null time',
                                   'row still being written', 'not an object', 'not JSON', 'carriage return',
                                   'tail past its bound'])
def test_a_tail_not_whole_or_dated_in_one_clock_holds(person, monkeypatch, fault):
    launch, history, boot = restarted(person)
    session, good = person.record.stem, after_start(launch, 5)
    row = consumer_row('call (called_at)', good, session)
    if fault == 'naive time':
        append(person, dict(row, timestamp=good[:19]))
    elif fault == 'unparseable time':
        append(person, dict(row, timestamp='not a time'))
    elif fault == 'numeric time':
        append(person, dict(row, timestamp=1234567890))
    elif fault == 'null time':
        append(person, dict(row, timestamp=None))  # present and not a time: invalid, never missing
    elif fault == 'row still being written':
        append(person, json.dumps(row).encode())
    elif fault == 'not an object':
        append(person, b'[1]\n')
    elif fault == 'not JSON':
        append(person, b'{\n')
    elif fault == 'carriage return':
        append(person, (json.dumps(row) + '\r\n').encode())
    else:
        append(person, row)
        monkeypatch.setattr(boundary, 'TAIL_BOUND', 8)
    assert cut(person, launch, history, boot, monkeypatch) is None


@pytest.mark.parametrize('nested', ['non-string', 'old string', 'naive string', 'unparseable string'])
def test_a_nested_attachment_time_is_not_the_cuts_business(person, monkeypatch, nested):
    """The live shape: one row after the cut whose attachment carries a time that is not a string (or any other
    nested time), with a good top-level time of its own. Nested attachment times are matched by other readers and
    place nothing in a window, so the proof stands."""
    launch, history, boot = restarted(person)
    value = {'non-string': {'seconds': 0}, 'old string': after_start(launch, -3600),
             'naive string': after_start(launch, 5)[:19], 'unparseable string': 'not a time'}[nested]
    append(person, dict(type='attachment', sessionId=person.record.stem, timestamp=after_start(launch, 5),
                        attachment=dict(type='queued_command', prompt='synthetic', timestamp=value)))
    assert cut(person, launch, history, boot, monkeypatch) == (history[0][0], boot)


def test_a_row_with_no_time_of_its_own_places_nothing(person, monkeypatch):
    launch, history, boot = restarted(person)
    append(person, dict(type='tools-used', sessionId=person.record.stem, tools=['Bash']))
    assert cut(person, launch, history, boot, monkeypatch) == (history[0][0], boot)


def checkpoint(value, message='synthetic-checkpoint', **changes):
    """The exact empty file-history checkpoint shape (claude_record.file_history_checkpoint): no top-level time, its
    snapshot's own 'timestamp' VALUE, which dates an ordinary relaunch exit."""
    row = dict(type='file-history-snapshot', messageId=message, isSnapshotUpdate=False,
               snapshot=dict(messageId=message, timestamp=value, trackedFileBackups={}))
    row.update(changes)
    return row


@pytest.mark.parametrize(('case', 'kept'), [('good', True), ('old', False), ('between the boot and the start', False),
                                            ('naive', False), ('invalid', False), ('non-string', False)])
def test_a_checkpoint_after_the_cut_is_dated_by_its_snapshot_time(person, monkeypatch, case, kept):
    """The sole nested time a placement takes: the checkpoint is matched by its shape whatever its time is, and that
    time must be a zoned string at or after the start. json_record.when would read a naive one as UTC; the cut never
    does."""
    launch, history, boot = restarted(person)
    value = {'good': after_start(launch, 5), 'old': after_start(launch, -3600),
             'between the boot and the start': after_start(launch, -60), 'naive': after_start(launch, 5)[:19],
             'invalid': 'not a time', 'non-string': 1234567890}[case]
    append(person, checkpoint(value))
    assert cut(person, launch, history, boot, monkeypatch) == ((history[0][0], boot) if kept else None)


@pytest.mark.parametrize('shape', ['a snapshot update', 'tracked backups', 'another message', 'an extra field',
                                   'an extra snapshot field'])
def test_a_snapshot_not_of_the_checkpoint_shape_is_not_read(person, monkeypatch, shape):
    """Only the exact empty checkpoint dates an exit. Any other snapshot's time, old as it may be, restates a file
    backup and places nothing."""
    launch, history, boot = restarted(person)
    old = after_start(launch, -3600)
    row = checkpoint(old)
    if shape == 'a snapshot update':
        row['isSnapshotUpdate'] = True
    elif shape == 'tracked backups':
        row['snapshot']['trackedFileBackups'] = {'synthetic.txt': {'version': 1}}
    elif shape == 'another message':
        row['snapshot']['messageId'] = 'synthetic-other'
    elif shape == 'an extra field':
        row['sessionId'] = person.record.stem
    else:
        row['snapshot']['synthetic'] = True
    append(person, row)
    assert cut(person, launch, history, boot, monkeypatch) == (history[0][0], boot)


def checkpoint_variants():
    """The exact empty checkpoint and its near misses, one change each: every key taken away, one added, and each
    value changed to another type or an equal-looking one. VALUE is the snapshot's time of each."""
    def each(value):
        exact = checkpoint(value)
        yield 'exact', exact
        for key in list(exact):
            yield f'without {key}', {k: v for k, v in exact.items() if k != key}
        yield 'with sessionId', dict(exact, sessionId='synthetic-session')
        yield 'with a top-level time', dict(exact, timestamp=value)
        for name, changed in (('another type', 'file-history-update'), ('type as a list', ['file-history-snapshot'])):
            yield name, dict(exact, type=changed)
        for update in (True, None, 0, 'false'):
            yield f'isSnapshotUpdate {update!r}', dict(exact, isSnapshotUpdate=update)
        for name, snapshot in (('snapshot a list', [exact['snapshot']]), ('snapshot null', None)):
            yield name, dict(exact, snapshot=snapshot)
        for key in list(exact['snapshot']):
            yield f'snapshot without {key}', dict(exact, snapshot={k: v for k, v in exact['snapshot'].items()
                                                                   if k != key})
        yield 'snapshot with an extra key', dict(exact, snapshot=dict(exact['snapshot'], extra=True))
        yield 'snapshot of another message', dict(exact, snapshot=dict(exact['snapshot'], messageId='synthetic-other'))
        yield 'row message not a string', dict(exact, messageId=7, snapshot=dict(exact['snapshot'], messageId=7))
        for backups in ({'synthetic.txt': {}}, [], None):
            yield f'backups {backups!r}', dict(exact, snapshot=dict(exact['snapshot'], trackedFileBackups=backups))
    return each


@pytest.mark.parametrize('name', [name for name, _ in checkpoint_variants()('x')])
def test_the_cut_reads_a_checkpoint_exactly_where_the_reader_does(person, monkeypatch, name):
    """Parity with claude_record.file_history_checkpoint: with an old, zoned snapshot time, the cut holds exactly on the
    rows the reader reads as a checkpoint, and reads no time from any other. If the reader's shape ever widens and
    the cut's does not, a row the reader dates would pass the cut unread: this fails instead."""
    from quarterdeck.harness.claude_record import file_history_checkpoint

    launch, history, boot = restarted(person)
    old = after_start(launch, -3600)
    row = dict(checkpoint_variants()(old))[name]
    dated = file_history_checkpoint(json.loads(json.dumps(row))) is not None
    # A top-level time, old like the snapshot's, holds on its own: that row says nothing of the shape.
    holds_anyway = 'timestamp' in row
    append(person, row)
    kept = cut(person, launch, history, boot, monkeypatch) == (history[0][0], boot)
    assert kept == (not dated and not holds_anyway), (name, dated)
    if name == 'exact':
        assert dated  # the set reaches the reader's own shape


def test_every_placement_takes_its_row_s_own_time_but_an_exits_checkpoint(tmp_path):
    """The counted projection's placements, through the reader itself: each row carries an honest top-level time and
    an old nested 'timestamp'; every placement reads the top-level one. The one exception, which the cut reads too,
    is an ordinary relaunch exit's own time, set by a checkpoint that has no top-level time."""
    from datetime import timedelta
    from tests.contract import test_claude_331_bash_resume as bash_rows, test_claude_own_watch as own

    def at(seconds):
        return own.AT + timedelta(seconds=seconds)

    def reader(name, rows):
        return claude._Reader(own.record(tmp_path / name, rows))

    old = own.stamp(-3600)
    shell = bash_rows.before_restart()
    shell[1]['message']['content'][0]['timestamp'] = old  # inside the call's own block
    shell[2]['toolUseResult']['timestamp'] = old  # inside the result carrying the background task id
    task = reader('task', shell).background.tasks[own.CALL]
    assert task.called_at == at(1)
    assert task.started == task.acknowledged_at == task.latest == task.other_evidence_at == at(2)

    given = own.typed(3, 'prompt-placed', 'Synthetic agent.')
    given.update(uuid='prompt-placed', parentUuid=None)
    block = dict(type='tool_use', id='toolu_AgentPlaced', name='Agent', caller=dict(type='direct'), timestamp=old,
                 input=dict(description='Synthetic', prompt='Synthetic.', subagent_type='example'))
    call = own.row('assistant', 3.1, own.NEW, uuid='placed-call', parentUuid='prompt-placed',
                   message=dict(role='assistant', stop_reason='tool_use', content=[block]))
    launched = own.row('user', 3.2, own.NEW, uuid='placed-launch', parentUuid='placed-call',
                       sourceToolAssistantUUID='placed-call', promptId='prompt-placed', message=dict(
                           role='user', content=[dict(type='tool_result', tool_use_id='toolu_AgentPlaced',
                                                      content=[dict(type='text', text='synthetic launch result')])]),
                       toolUseResult=dict(isAsync=True, status='async_launched', agentId='synthetic-placed',
                                          description='Synthetic', resolvedModel='synthetic-model',
                                          prompt='Synthetic.', outputFile='/synthetic/placed.output',
                                          canReadOutputFile=True, canContinueAgent=True, timestamp=old))
    agent = reader('agent', [given, call, launched]).children.agents['toolu_AgentPlaced']
    assert (agent.started, agent.acknowledged) == (at(3.1), at(3.2))

    killed, killed_dequeue, tools = bash_rows.resume_rows()[:3]
    broken = own.row('system', 5.7, own.NEW, subtype='synthetic-interruption')
    exits = reader('exit', [*bash_rows.before_restart(), killed, killed_dequeue, tools,
                            bash_rows.snapshot('synthetic-placed', 5.5), broken]).bash_relaunch
    (exit, failed), = exits.failures
    assert exit.task.call == own.CALL and failed == at(5.7)  # the breaking row's own time
    assert exit.at == at(5.5)  # the sole exception: the checkpoint's snapshot time


def test_the_ordinary_old_rows_reading_is_unchanged_by_the_tail_rule(person):
    """The receipt exemption's own count (_old_rows) reads no tail: a row after the prefix dated earlier changes it
    not at all; only the restart's cut holds on it."""
    launch = join(person, person.earlier)
    rows = boundary._old_rows(person.seat, launch, person.record)
    append(person, consumer_row('call (called_at)', after_start(launch, -3600), person.record.stem))
    assert rows > 0 and boundary._old_rows(person.seat, launch, person.record) == rows
    assert boundary.restart_cut(person.seat, launch, person.record,
                                __import__('datetime').datetime.fromisoformat(launch.at)) == 0

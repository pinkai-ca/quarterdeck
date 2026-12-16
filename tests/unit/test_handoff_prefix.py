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
    launch.write(path)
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


def test_fallback_still_needs_its_independent_tools_proof(person):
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
        launch.write(person.seat.trusted / trusted_files.LAUNCH)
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
    current.write(path)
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


def test_legacy_admitted_prefix_without_the_after_exit_reference_holds(person):
    launch = join(person, person.earlier, admitted=True)
    assert readable(person, launch)
    replace(launch, handoff_prefix=None).write(person.seat.trusted / trusted_files.LAUNCH)
    old = person.seat.launched()
    assert old.program_evidence == launch.program_evidence and old.handoff_prefix is None
    assert not readable(person, old)


@pytest.mark.parametrize('tail', [b'{}\r\n', b'{"value":"\\u0000"}\xff\n', b'{}\npartial'])
def test_incomplete_or_ambiguous_physical_layout_is_not_captured(person, tail):
    with person.record.open('ab') as stream:
        stream.write(tail)
    assert boundary.capture(target(person.record), None) is None

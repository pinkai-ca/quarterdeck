"""After retirement, with invented process, service and slot observations and private result files."""
import json
import os
from types import SimpleNamespace

import pytest

from tests.testrunner import builder_checks, builder_survivors, clean, layout, procs, run, scratch
from .test_run_slots_ordinary import root_at


RUN = '20300101-010101-abcd'
PEER = '20300101-010101-1234'
PEER2 = '20300101-010101-5678'
OWNER = dict(boot='boot', start='100', pidns=[1, 2])
OTHER = dict(OWNER, start='120')
ADMITTED = 123456


@pytest.fixture
def end(tmp_path, monkeypatch):
    root = root_at(tmp_path / 'private')
    guard = layout.RunGuard(root, RUN, create=True)
    guard.acquire()
    slot = layout.Slot(root)
    me = os.getpid()
    owners = {me: OWNER}
    locks = set()
    live = {}
    proc = tmp_path / 'processes'
    proc.mkdir()
    monkeypatch.setattr(builder_checks, 'PROC', proc)
    monkeypatch.setattr(layout, '_slot_owner', owners.get)
    monkeypatch.setattr(layout, '_owner_flock', lambda note, key: key in locks)
    monkeypatch.setattr(layout, '_flock_files', lambda: locks)
    monkeypatch.setattr(layout, '_process_lifetime', live.get)
    monkeypatch.setattr(procs, '_ours', lambda: [me, *live])
    slot.acquire(dict(verb='run', run=RUN, admitted=ADMITTED, seat='ours', lane='fast'), count=2)
    locks.update(map(builder_checks._key, slot.held))
    state = dict(run=RUN, pid=me, pid_start='100', boot='boot')
    path = str(root.path / layout.RUNS / RUN)
    result = dict(run=RUN, working_storage=dict(kind='disk', path=path),
                  outcome=dict(status='passed', wrapper_exit=0, group_survivors_stopped=0),
                  cleanup=dict(outcome='complete', scratch=path, services=dict(entries=[], servers=[])))
    watch = SimpleNamespace(own=(ADMITTED, me))
    runner = SimpleNamespace(run=RUN, run_guard=guard, root=root, state=state, slot=slot, disk_watch=watch)
    where = root.path / layout.RESULTS / RUN
    layout.write_json(guard.fd, 'ownership.json', state)
    discarded, receipts = [], []
    discard_records = clean.discard_records

    def discard(*args):
        discarded.append(args[1])
        if (where / scratch.RECORD).exists():
            receipts.append(json.loads((where / scratch.RELEASE).read_bytes()))
        return discard_records(*args)
    monkeypatch.setattr(clean, 'discard_records', discard)

    def finish():
        layout.write_json(guard.fd, 'result.json', result)
        run.Runner.finish_builder(runner, result, ['signer'])
        audit = result['cleanup']['builder_survivors']
        if audit['verdict'] == 'held':
            assert not discarded and (where / 'ownership.json').exists()
            assert result['outcome']['wrapper_exit'] != 0
        return audit

    def process(pid, *, start=101, args=b'', cwd='/'):
        live[pid] = ('S', start, 0)
        folder = proc / str(pid)
        folder.mkdir()
        (folder / 'cmdline').write_bytes(args)
        (folder / 'cwd').symlink_to(cwd)

    def change_slot(index, **changes):
        fd = slot.fds[index - 1]
        note = json.loads(os.pread(fd, 4096, 0))
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({**note, **changes}).encode(), 0)

    def peer(index=3, pid=200001, **changes):
        owners[pid] = OTHER
        note = dict(pid=pid, owner=OTHER, run=PEER, verb='run', lane='targets', seat='other',
                    admitted=ADMITTED + 1, slot=index, slots=1)
        fd = slot.fds[index - 1]
        os.pwrite(fd, json.dumps({**note, **changes}).encode(), 0)
        locks.add(builder_checks._key(fd))

    def memory():
        data = dict(run=RUN, pid=me, pid_start='100', pidns=[1, 2], boot='boot', kind='tmpfs',
                    base=str(tmp_path), root='memory', identity=[1, 2, 3], bound_bytes=scratch.BOUND)
        layout.write_json(guard.fd, scratch.RECORD, data)
        path = str(scratch.path(root, RUN))
        result.update(working_storage=dict(data, path=path))
        result['cleanup']['scratch'] = path
        return scratch.record(root, RUN)

    try:
        yield SimpleNamespace(finish=finish, memory=memory, process=process, peer=peer, live=live, me=me, locks=locks,
                              guard=guard, slot=slot, root=root, where=where, state=state, result=result,
                              discarded=discarded, proc=proc, receipts=receipts, change_slot=change_slot, watch=watch,
                              owners=owners)
    finally:
        slot.release()
        guard.release()
        root.close()


def slots(*entries):
    """The recorded unproved slots: (index, condition, run, seat), with None for a run or seat not kept."""
    return [{k: v for k, v in dict(slot=index, condition=condition, run=run, seat=seat).items()
             if v is not None or k == 'slot'} for index, condition, run, seat in entries]


def test_clean_with_controller_and_both_own_slots(end):
    audit = end.finish()
    assert audit['verdict'] == 'clear' and end.discarded == [RUN] and audit['unproved_slots'] == []
    assert audit['controller'] == dict(OWNER, pid=end.me, run=RUN, admitted=ADMITTED)
    assert end.result['outcome']['wrapper_exit'] == 0


@pytest.mark.parametrize('source', ['args', 'cwd', 'server', 'service', 'scratch', 'group', 'admin'])
def test_survivor_holds_and_retains_the_records(end, source):
    cleanup = end.result['cleanup']
    path = cleanup['scratch']
    if source == 'args':
        end.process(101, args=b'private text\0' + path.encode() + b'/checkout\0')
    elif source == 'cwd':
        end.process(101, cwd=path + ' (deleted)')
    elif source in ('server', 'service'):
        end.process(101)
        cleanup['services']['servers' if source == 'server' else 'entries'].append(
            dict(pid=101, start='101', outcome='ended'))
    elif source == 'scratch':
        (end.root.path / layout.RUNS / RUN).mkdir(parents=True)
    elif source == 'group':
        end.result['outcome']['group_survivors_stopped'] = 1
    else:
        cleanup['git_admin'] = dict(removed=False)
    audit = end.finish()
    assert audit['verdict'] == cleanup['outcome'] == 'held'
    assert end.result['outcome']['wrapper_exit'] == run.CLEANUP_HELD
    assert 'private text' not in json.dumps(end.result)
    if source in ('args', 'cwd', 'server', 'service', 'scratch'):
        assert audit['survivors']


def test_only_the_exact_peer_counts_and_own_evidence_wins(end):
    end.peer()
    end.process(200001, start=120)
    end.process(102, cwd='/runs/' + PEER + '/checkout')
    end.process(103, args=b'/runs/' + PEER.encode() + b'extra')
    end.process(104, args=b'/runs/' + RUN.encode() + b'extra')
    audit = end.finish()
    assert audit['verdict'] == 'clear' and audit['peer_processes_exempt'] == 2
    assert audit['peer'] == dict(OTHER, pid=200001, run=PEER, admitted=ADMITTED + 1)


def test_peer_mark_never_clears_a_process_naming_both(end):
    end.peer()
    end.process(105, cwd='/runs/' + PEER, args=b'/runs/' + RUN.encode())
    assert end.finish()['survivors'] == ['pid 105 names this run']


@pytest.mark.parametrize('bad, condition', [
    (dict(owner=OWNER), 'owner'), (dict(owner=dict(OTHER, pidns=[3, 4])), 'owner'),
    (dict(run=RUN), 'run'), (dict(run=None), 'run'), (dict(run='not-a-run'), 'run'), (dict(verb='clean'), 'run'),
    (dict(seat='signer'), 'admission time'),  # a builder's admission time: a signing run is never admitted
    (dict(lane='whole'), 'lane'),
    (dict(admitted=None), 'admission time'), (dict(admitted=0), 'admission time'),
    (dict(admitted=-1), 'admission time'), (dict(admitted=True), 'admission time'),
    (dict(slots=2), 'slot count'), (dict(slot=4), 'slot count'), (dict(slots='1'), 'slot count'),
    (dict(lane='unknown'), 'lane'), (dict(lane='unknown', seat='Not A Seat!'), 'lane')])
def test_unproved_peer_holds(end, bad, condition):
    """Each slot that holds is named by its index and one fixed condition; its run and seat only where well formed."""
    end.peer(**bad)
    audit = end.finish()
    assert 'slot owners unproved' in audit['failures'] and audit['verdict'] == 'held'
    note = {'run': PEER, 'seat': 'other', **bad}
    run = note['run'] if note['run'] in (PEER, RUN) else None
    seat = note['seat'] if note['seat'] in ('other', 'signer') else None
    assert audit['unproved_slots'] == slots((3, condition, run, seat))
    assert 'Not A Seat!' not in json.dumps(end.result) and 'not-a-run' not in json.dumps(end.result)


SIGNED_AT = 654321
SIGNER_PID = 200001


def signing_note(index, pid=SIGNER_PID, slots=1, lane='whole', run=PEER):
    """A named signing run's slot note in the shape Slot.describe writes: its own stamp, never an admission time."""
    return dict(verb='run', run=run, change=None, seat='signer', lane=lane, owner=OTHER, slot=index, slots=slots,
                pid=pid, stamped=SIGNED_AT, since='2030-01-01T01:01:01+0000')


def write_slot(end, index, note):
    fd = end.slot.fds[index - 1]
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(note).encode(), 0)


def run_guard(end, run=PEER):
    """The key of a run's results folder: its flock is that run's guard."""
    fd = end.root.child(layout.RESULTS, run)
    try:
        return builder_checks._key(fd)
    finally:
        os.close(fd)


def signer(end, indices=(3,), *, pid=SIGNER_PID, run=PEER, guarded=True, note=None):
    """A live signing run holding these slots, with its lock on each, and its run guard where guarded. ``run`` is a
    real run id, whose results folder is made; ``note`` changes the written note only, never the folder made."""
    end.owners[pid] = OTHER
    for index in indices:
        write_slot(end, index, {**signing_note(index, pid, len(indices), run=run), **(note or {})})
        end.locks.add(builder_checks._key(end.slot.fds[index - 1]))
    if guarded:
        end.locks.add(run_guard(end, run))


@pytest.mark.parametrize('lane', ['whole', 'targets', 'fast'])
@pytest.mark.parametrize('indices', [(3,), (3, 4)])
def test_one_proved_signing_run_is_the_peer(end, indices, lane):
    signer(end, indices, note=dict(lane=lane))
    end.process(SIGNER_PID, start=120)
    end.process(102, cwd='/runs/' + PEER + '/checkout')
    audit = end.finish()
    assert audit['verdict'] == 'clear' and audit['failures'] == [] and audit['unproved_slots'] == []
    assert audit['peer'] is None and audit['peer_processes_exempt'] == 2
    assert audit['signer'] == dict(OTHER, pid=SIGNER_PID, run=PEER, stamped=SIGNED_AT, seat='signer', lane=lane)


@pytest.mark.parametrize('changes, condition', [
    (dict(seat=None), 'admission time'), (dict(seat='other'), 'admission time'),  # unnamed or not configured: ordinary
    (dict(stamped=None), 'admission time'), (dict(stamped=0), 'admission time'), (dict(stamped=-1), 'admission time'),
    (dict(stamped=True), 'admission time'), (dict(stamped='5'), 'admission time'),
    (dict(admitted=ADMITTED), 'admission time'),
    (dict(verb='clean'), 'run'), (dict(run=None), 'run'), (dict(run='not-a-run'), 'run'), (dict(run=RUN), 'run'),
    (dict(lane='unknown'), 'lane'), (dict(lane=None), 'lane'),
    (dict(slots=2), 'slot count'), (dict(slot=4), 'slot count'), (dict(slots='1'), 'slot count'),
    (dict(owner=OWNER), 'owner'), (dict(owner=dict(OTHER, start='121')), 'owner')])
def test_a_signing_run_missing_any_one_proof_holds(end, changes, condition):
    signer(end, note=changes)  # the run guard stays PEER's: an invalid run id never names a folder
    audit = end.finish()
    assert 'slot owners unproved' in audit['failures'] and audit['verdict'] == 'held' and audit['signer'] is None
    note = {'run': PEER, 'seat': 'signer', **changes}
    run = note['run'] if note['run'] in (PEER, RUN) else None
    seat = note['seat'] if note['seat'] in ('signer', 'other') else None
    assert audit['unproved_slots'] == slots((3, condition, run, seat))
    assert 'not-a-run' not in json.dumps(end.result)


def test_a_signing_run_without_its_run_guard_holds(end):
    signer(end, guarded=False)
    assert end.finish()['unproved_slots'] == slots((3, 'run', PEER, 'signer'))


def test_a_signing_run_whose_results_folder_is_missing_holds(end):
    signer(end, run=PEER2, guarded=False)  # no results folder of that run exists
    assert end.finish()['unproved_slots'] == slots((3, 'run', PEER2, 'signer'))


@pytest.mark.parametrize('owner, condition', [(dict(OTHER, pidns=[3, 4]), 'pid namespace'),
                                              (dict(OTHER, boot='another boot'), 'owner')])
def test_a_signing_run_in_another_pid_namespace_or_boot_holds(end, owner, condition):
    signer(end, note=dict(owner=owner))
    end.owners[SIGNER_PID] = owner  # the note and the live process agree; only this run's own differs
    assert end.finish()['unproved_slots'] == slots((3, condition, PEER, 'signer'))


@pytest.mark.parametrize('shown', [None, False])
def test_a_signing_run_whose_own_descriptors_do_not_show_its_slot_lock_holds(end, monkeypatch, shown):
    signer(end)
    locked = builder_checks._key(end.slot.fds[2])
    monkeypatch.setattr(layout, '_owner_flock', lambda note, key: shown if key == locked else key in end.locks)
    assert end.finish()['unproved_slots'] == slots((3, 'owner', PEER, 'signer'))  # the lock table alone proves nothing


@pytest.mark.parametrize('change', ['owner', 'note'])
def test_a_signing_run_that_changes_while_it_is_proved_holds(end, monkeypatch, change):
    signer(end)
    real = builder_survivors._guarded

    def guarded(root, run_id, note):
        if change == 'owner':
            end.owners[SIGNER_PID] = dict(OTHER, start='121')  # its process replaced, read again after the guard
        else:
            write_slot(end, 3, dict(note, since='later'))
        return real(root, run_id, note)
    monkeypatch.setattr(builder_survivors, '_guarded', guarded)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['unproved_slots'] == slots((3, 'owner', PEER, 'signer'))


@pytest.mark.parametrize('change, condition', [
    (dict(lane='targets'), 'lane'), (dict(stamped=SIGNED_AT + 1), 'admission time'), (dict(run=PEER2), 'run')])
def test_a_signing_run_whose_notes_contradict_each_other_holds(end, change, condition):
    signer(end, (3, 4))
    write_slot(end, 4, {**signing_note(4, slots=2), **change})
    end.locks.add(run_guard(end, PEER2))
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['signer'] is None
    assert audit['unproved_slots'] == slots((3, condition, PEER, 'signer'),
                                            (4, condition, change.get('run', PEER), 'signer'))


def test_two_signing_runs_hold(end):
    signer(end, (3,))
    signer(end, (4,), pid=200002, run=PEER2)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['signer'] is None
    assert audit['unproved_slots'] == slots((3, 'owner', PEER, 'signer'), (4, 'owner', PEER2, 'signer'))


@pytest.mark.parametrize('signer_index, builder_index', [(3, 4), (4, 3)])
def test_a_signing_run_beside_another_peer_holds(end, signer_index, builder_index):
    signer(end, (signer_index,))
    end.peer(index=builder_index, pid=200002)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['peer'] is None and audit['signer'] is None
    assert audit['unproved_slots'] == slots((None, 'owner', None, None))


@pytest.mark.parametrize('signer_index, builder_index', [(3, 4), (4, 3)])
def test_one_process_holding_a_builder_slot_and_a_signer_slot_holds(end, signer_index, builder_index):
    signer(end, (signer_index,), note=dict(slots=2))
    end.peer(index=builder_index, pid=SIGNER_PID, slots=2)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['peer'] is None and audit['signer'] is None
    assert audit['unproved_slots'] == slots((3, 'admission time', PEER, 'signer' if signer_index == 3 else 'other'),
                                            (4, 'admission time', PEER, 'signer' if signer_index == 4 else 'other'))


def test_this_run_s_own_survivor_holds_beside_a_proved_signer(end):
    signer(end)
    end.process(101, args=b'/runs/' + RUN.encode())
    end.process(105, cwd='/runs/' + PEER, args=b'/runs/' + RUN.encode())  # naming both: this run's evidence wins
    audit = end.finish()
    assert audit['signer'] is not None and audit['failures'] == [] and audit['verdict'] == 'held'
    assert sorted(audit['survivors']) == ['pid 101 names this run', 'pid 105 names this run']


def test_this_run_s_own_slot_never_names_a_signing_seat(end):
    end.change_slot(1, seat='signer')
    end.change_slot(2, seat='signer')
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['signer'] is None
    assert audit['unproved_slots'] == slots((1, 'seat', RUN, 'signer'), (2, 'seat', RUN, 'signer'))


@pytest.mark.parametrize('owner_alive', [False, True])
def test_a_stale_signing_note_on_a_free_slot_is_never_attributed(end, owner_alive):
    if owner_alive:
        end.owners[SIGNER_PID] = OTHER  # its owner runs, but holds no lock on the slot
    write_slot(end, 3, signing_note(3))
    audit = end.finish()
    assert audit['verdict'] == 'clear' and audit['failures'] == [] and audit['unproved_slots'] == []
    assert audit['signer'] is None


def test_a_held_signing_note_without_a_live_owner_is_named_by_owner(end):
    end.locks.add(builder_checks._key(end.slot.fds[2]))
    end.locks.add(run_guard(end))
    write_slot(end, 3, signing_note(3))
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['unproved_slots'] == slots((3, 'owner', PEER, 'signer'))


def test_two_slots_of_one_peer_are_one_exemption(end):
    end.peer(index=3, slots=2, lane='fast')
    end.peer(index=4, slots=2, lane='fast')
    end.process(200001, start=120)
    audit = end.finish()
    assert audit['verdict'] == 'clear' and audit['peer_processes_exempt'] == 1


AGREEMENT = {  # (changed slot, change): the slots named, as (index, condition, seat)
    (1, 'seat'): [(1, 'seat', 'different'), (2, 'seat', 'ours')],
    (1, 'lane'): [(1, 'lane', 'ours'), (2, 'lane', 'ours')],
    (1, 'slots'): [(1, 'slot count', 'ours')],
    (1, 'admitted'): [(1, 'admission time', 'ours')],
    (3, 'seat'): [(3, 'seat', 'different'), (4, 'seat', 'other')],
    (3, 'lane'): [(3, 'lane', 'other'), (4, 'lane', 'other')],
    (3, 'slots'): [(3, 'slot count', 'other')],
    (3, 'admitted'): [(3, 'admission time', 'other'), (4, 'admission time', 'other')],
}


@pytest.mark.parametrize('index', [1, 3])
@pytest.mark.parametrize('change', [dict(seat='different'), dict(lane='targets'), dict(slots=1),
                                    dict(admitted=ADMITTED + 2)])
def test_each_holder_needs_agreement_on_every_slot(end, index, change):
    end.peer(index=3, slots=2, lane='fast')
    end.peer(index=4, slots=2, lane='fast')
    end.change_slot(index, **change)
    audit = end.finish()
    assert audit['verdict'] == 'held' and 'slot owners unproved' in audit['failures']
    run = RUN if index == 1 else PEER
    expected = AGREEMENT[index, next(iter(change))]
    assert audit['unproved_slots'] == slots(*((i, word, run, seat) for i, word, seat in expected))


def test_agreeing_own_slots_still_need_the_watch_stamp(end):
    end.watch.own = (ADMITTED + 1, end.me)
    audit = end.finish()
    assert audit['verdict'] == 'held'
    assert audit['unproved_slots'] == slots((1, 'admission time', RUN, 'ours'), (2, 'admission time', RUN, 'ours'))


def test_stamp_before_run_id_does_not_exempt_a_process(end):
    end.peer(run=None, owner=None)
    end.process(200001, start=120)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['peer_processes_exempt'] == 0
    assert audit['unproved_slots'] == slots((3, 'owner', None, 'other'))


def test_no_second_peer(end):
    end.peer()
    end.peer(index=4, pid=200002, run='20300101-010101-ef01')
    audit = end.finish()
    assert audit['verdict'] == 'held'
    assert audit['unproved_slots'] == slots((3, 'owner', PEER, 'other'), (4, 'owner', '20300101-010101-ef01', 'other'))


@pytest.mark.parametrize('raw', [b'{"pid": 200001, "seat": "secret text', b'["secret text"]', b'{"seat": "other"}'])
def test_an_unreadable_peer_slot_is_named_without_its_text(end, raw):
    fd = end.slot.fds[2]
    os.pwrite(fd, raw, 0)
    end.locks.add(builder_checks._key(fd))
    audit = end.finish()
    assert audit['verdict'] == 'held' and 'slot owners unproved' in audit['failures']
    assert audit['unproved_slots'] == slots((3, 'unreadable', None, 'other' if raw == b'{"seat": "other"}' else None))
    assert 'secret' not in json.dumps(end.result)


class FailingRead:
    """builder_checks' own os, with pread failing on the named descriptors only."""

    def __init__(self, *fds):
        self.fds = set(fds)

    def __getattr__(self, name):
        return getattr(os, name)

    def pread(self, fd, *args):
        if fd in self.fds:
            raise OSError(5, 'synthetic read failure')
        return os.pread(fd, *args)


def broken(end, index, raw=b'{"pid": 2'):
    fd = end.slot.fds[index - 1]
    os.pwrite(fd, raw, 0)
    end.locks.add(builder_checks._key(fd))


@pytest.mark.parametrize('failing', [(), (3,), (4,), (3, 4)])
def test_every_unreadable_first_pass_slot_is_named(end, monkeypatch, failing):
    """Two first-pass failures are both named, by their own indices, whether the note is broken or the read fails."""
    for index in (3, 4):
        broken(end, index)
    monkeypatch.setattr(builder_checks, 'os', FailingRead(*(end.slot.fds[index - 1] for index in failing)))
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['failures'] == ['slot owners unproved']
    assert audit['unproved_slots'] == slots((3, 'unreadable', None, None), (4, 'unreadable', None, None))
    assert 'synthetic' not in json.dumps(end.result)


@pytest.mark.parametrize('failing, kind', [((), builder_checks._Unproved), ((4,), builder_checks._Unproved),
                                           ((3,), builder_checks._Unread), ((3, 4), builder_checks._Unread)])
def test_admission_judges_the_first_failing_slot_as_before(end, monkeypatch, failing, kind):
    """Admission reads _Unproved as unproved and anything else as unreadable: the first failing slot decides, as when
    it stopped the read, and every failing slot is still named."""
    for index in (3, 4):
        broken(end, index)
    monkeypatch.setattr(builder_checks, 'os', FailingRead(*(end.slot.fds[index - 1] for index in failing)))
    with pytest.raises((builder_checks._Unproved, builder_checks._Unread)) as raised:
        builder_checks.slot_holders(end.slot)
    assert type(raised.value) is kind and not issubclass(builder_checks._Unread, builder_checks._Unproved)
    assert raised.value.slots == slots((3, 'unreadable', None, None), (4, 'unreadable', None, None))


def test_a_proved_holder_beside_an_unreadable_slot_still_holds(end, monkeypatch):
    end.peer(index=3)
    broken(end, 4)
    monkeypatch.setattr(builder_checks, 'os', FailingRead(end.slot.fds[3]))
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['unproved_slots'] == slots((4, 'unreadable', None, None))


def test_an_empty_held_peer_slot_is_unreadable(end):
    end.locks.add(builder_checks._key(end.slot.fds[3]))
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['unproved_slots'] == slots((4, 'unreadable', None, None))


def test_an_unreadable_own_slot_is_named_without_its_text(end):
    fd = end.slot.held[1]
    os.ftruncate(fd, 0)
    os.pwrite(fd, b'not json, private text', 0)
    audit = end.finish()
    assert audit['verdict'] == 'held' and 'slot owners unproved' in audit['failures']
    assert audit['unproved_slots'] == slots((2, 'unreadable', None, None))
    assert 'private text' not in json.dumps(end.result)


@pytest.mark.parametrize('change', [dict(pid_start='99'), dict(boot='old'), dict(run=PEER)])
def test_controller_identity_must_match(end, change):
    end.state.update(change)
    audit = end.finish()
    assert audit['verdict'] == 'held' and audit['failures'] == ['controller unproved']
    assert audit['unproved_slots'] == []


@pytest.mark.parametrize('now, expected', [(None, 'clear'), (101, 'held')])
def test_vanished_unknown_reported_only_when_gone(end, now, expected):
    folder = end.where / 'services'
    folder.mkdir()
    (folder / 'late.json').write_text(json.dumps(dict(pid=106, start=None)))
    if now:
        end.process(106, start=now)
    audit = end.finish()
    assert audit['verdict'] == expected
    if not now:
        assert audit['notes'] == ['service pid 106 vanished with identity unknown']


def test_reused_and_exited_pids_are_not_the_recorded_servers(end):
    end.process(107, start=202)
    end.live[108] = ('Z', 201, 0)
    end.result['cleanup']['services']['servers'] = [dict(pid=pid, start='201') for pid in (107, 108)]
    assert end.finish()['verdict'] == 'clear'


@pytest.mark.parametrize('start, expected', [(99, 'clear'), (100, 'held'), (101, 'held')])
def test_only_proven_earlier_permission_denials_are_counted_as_preexisting(end, monkeypatch, start, expected):
    end.process(109, start=start)
    original = os.readlink

    def denied(path, *args, **kwargs):
        if path == os.fsencode(end.proc / '109/cwd'):
            raise PermissionError('private text')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, 'readlink', denied)
    audit = end.finish()
    assert audit['verdict'] == expected
    assert audit['preexisting_unreadable'] == int(start < 100)
    assert 'private text' not in json.dumps(audit)


def test_scan_error_does_not_replace_failure_or_extend_the_alarm(end, monkeypatch):
    end.result['outcome'].update(status='failed', wrapper_exit=1)
    monkeypatch.setattr(procs, '_ours', lambda: 1 / 0)
    assert end.finish()['verdict'] == 'held'
    assert end.result['outcome']['wrapper_exit'] == 1


def test_finalization_timeout_escapes(end, monkeypatch):
    def expired():
        raise run.FinalizationTimeout
    monkeypatch.setattr(procs, '_ours', expired)
    with pytest.raises(run.FinalizationTimeout):
        end.finish()
    assert not end.discarded


def test_active_promise_ends_only_after_clean_retirement(end):
    record = end.memory()
    assert end.finish()['verdict'] == 'clear'
    assert end.receipts == [dict(format=layout.FORMAT, storage=record, reason='builder scratch retired')]
    assert not (end.where / scratch.RECORD).exists()
    assert not (end.where / scratch.RELEASE).exists()


@pytest.mark.parametrize('left', [scratch.RECORD, scratch.RELEASE])
def test_incomplete_discard_cannot_report_clear(end, monkeypatch, left):
    end.memory()

    def partial(root, run_id, state, cleanup):
        other = scratch.RECORD if left == scratch.RELEASE else scratch.RELEASE
        (end.where / other).unlink()
        return cleanup
    monkeypatch.setattr(clean, 'discard_records', partial)
    assert end.finish()['verdict'] == 'held'
    assert (end.where / left).exists()


def test_process_hold_preserves_a_live_reservation(end):
    record = end.memory()
    end.process(111, cwd=end.result['cleanup']['scratch'])
    assert end.finish()['verdict'] == 'held'
    assert scratch.record(end.root, RUN) == record and not (end.where / scratch.RELEASE).exists()


@pytest.mark.parametrize('problem', ['different', 'no reason', 'wrong owner', 'not ended', 'held', 'leftover'])
def test_unproved_reservation_or_retirement_retains_records(end, monkeypatch, problem):
    record = end.memory()
    if problem in ('different', 'no reason'):
        layout.write_json(end.guard.fd, scratch.RELEASE,
                          dict(storage=record if problem == 'no reason' else {}, reason='' if problem == 'no reason' else 'done'))
    elif problem == 'wrong owner':
        end.result['working_storage']['pid_start'] = '42'
    elif problem == 'not ended':
        monkeypatch.setattr(scratch, 'end_reservation', lambda *args: None)
    elif problem == 'held':
        end.result['cleanup']['outcome'] = 'held'
    else:
        (end.root.path / layout.RUNS / RUN).mkdir(parents=True)
    assert end.finish()['verdict'] == 'held'
    assert scratch.record(end.root, RUN) == record
    if problem not in ('different', 'no reason'):
        assert not scratch.released(end.root, record)


@pytest.mark.parametrize('builder, stopped', [(False, False), (True, False), (True, True)])
def test_final_result_records_the_builder_hold_only_after_retirement(end, monkeypatch, builder, stopped):
    site = dict(signing_seats=['signer']) if builder else None
    runner = run.Runner(SimpleNamespace(builder_site=site), [])
    runner.root, runner.run, runner.run_guard, runner.slot, runner.state = end.root, RUN, end.guard, end.slot, end.state
    runner.disk_watch = end.watch if builder else None
    runner.disk_stopped = stopped
    runner.console = (end.where / 'console.txt').open('w')
    runner.survivors = 0
    runner.disk_before = runner.io_before = None
    runner.lock, runner.scratch_fd = os.dup(end.guard.fd), os.dup(end.guard.fd)
    found = dict(failures=[], complete=True, expected=1, counts=dict(passed=1, failed=0, error=0))
    monkeypatch.setattr(run.evidence, 'analyse', lambda *args, **kwargs: found)
    monkeypatch.setattr(run.socket_roots, 'sweep', lambda: {})
    monkeypatch.setattr(scratch, 'writes_since', lambda *args: {})
    writes = []

    def write(fd, result, *args):
        layout.write_json(fd, 'result.json', result)
        writes.append(json.loads((end.where / 'result.json').read_bytes()))

    def retire(*args):
        assert writes[-1]['cleanup']['outcome'] == 'pending'
        end.process(110, cwd='/runs/' + RUN)
        return dict(outcome='complete', scratch=end.result['working_storage']['path'])

    monkeypatch.setattr(run.report, 'write', write)
    monkeypatch.setattr(clean, 'retire_run', retire)
    target = SimpleNamespace(head='a' * 40, tree='b' * 40)
    code = runner.finalize(end.root, target, None, None, end.where, end.result,
                           os.dup(end.guard.fd), os.dup(end.guard.fd), 0, None)
    assert writes[-1]['outcome']['status'] == ('stopped' if stopped else 'passed')
    if builder:
        assert writes[-2]['cleanup']['builder_survivors']['verdict'] == 'pending'
        assert writes[-1]['cleanup']['builder_survivors']['verdict'] == 'held'
        assert writes[-1]['cleanup']['builder_survivors']['survivors'] == ['pid 110 names this run']
        assert code == (4 if stopped else run.CLEANUP_HELD) and not end.discarded
    else:
        assert 'builder_survivors' not in writes[-1]['cleanup']
        assert code == 0 and end.discarded == [RUN]

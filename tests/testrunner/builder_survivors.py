"""Builder-only audit after retirement, under the original run guard, slots and finalization alarm.

Only identities, counts and fixed reasons leave the scan. No argument, working directory or exception text does.
"""
from __future__ import annotations

import json
import os
import re

from . import builder_checks, layout, procs, scratch, services


class Unproved(ValueError):
    """The slot owners are unproved. Each entry is builder_checks.unproved_slot: an index, a fixed condition, and
    the note's run id and seat only where well formed."""

    def __init__(self, slots: list[dict]):
        super().__init__()
        self.slots = slots


ENTRY = (('seat', 'seat'), ('lane', 'lane'), ('admitted', 'admission time'))
OTHER = 'other'  # _note's mark: the slot differs from the peer an earlier slot proved


def _differs(identity, expected):
    """The first condition on which a slot's proved holder differs from the one it must be."""
    for condition, keys in (('owner', ('pid', 'boot', 'start')), ('pid namespace', ('pidns',)),
                            ('run', ('run',)), ('admission time', ('admitted',))):
        if any(identity.get(key) != expected.get(key) for key in keys):
            return condition
    return 'owner'


def _entry_differs(entry, expected):
    return next((word for key, word in ENTRY if entry.get(key) != expected.get(key)), 'owner')


def _note(index, fd, note, slot, own, expected, other, signing_seats):
    """(None, None) for a stale note on a free slot; (condition, None) for the first condition it fails, or
    (condition, OTHER) when it fails by differing from the peer an earlier slot proved; (None, (identity, entry)) for
    a proved holder."""
    pid = note['pid']
    held = layout._owner_flock(note, builder_checks._key(fd))
    owner = layout._slot_owner(pid)
    if not held and fd not in slot.held and pid not in expected and (held is False or owner is None):
        return None, None  # a stale note on a free slot
    if not held or not owner or note.get('owner') != owner or owner['boot'] != own['boot']:
        return 'owner', None
    if note.get('seat') in signing_seats:
        return 'seat', None  # a proved signing run; it is never admitted, so its note has no admission time
    stamp = note.get('admitted')
    if note['verb'] != 'run':
        return 'run', None
    if owner['pidns'] != own['pidns']:
        return 'pid namespace', None
    if type(stamp) is not int or stamp <= 0:
        return 'admission time', None
    if type(note['slots']) is not int or type(note['slot']) is not int or note['slot'] != index:
        return 'slot count', None
    # Admission publishes a stamp before it has a run ID. Only a named run proves an exemption.
    try:
        run = layout.run_name(note['run'])
    except (layout.Refused, TypeError):
        return 'run', None
    identity = dict(run=run, pid=pid, admitted=stamp, **owner)
    entry = {key: note[key] for key, _ in ENTRY}
    if fd in slot.held:
        if identity != own:
            return _differs(identity, own), None
        if note['slots'] != len(slot.held):
            return 'slot count', None
    elif pid == own['pid']:
        return 'owner', None
    elif identity['run'] == own['run']:
        return 'run', None
    elif other not in (None, identity):
        return _differs(identity, other), OTHER
    elif pid not in expected:
        return 'owner', None
    elif note['slots'] != len(expected[pid]):
        return 'slot count', None
    return None, (identity, entry)


def _snapshot(holders, entries, expected, slot, own, signing_seats):
    """Apply the admission rules to every note, including ours, then corroborate the full peer snapshot. Returns
    the unproved slots, empty when the snapshot proves."""
    unproved = builder_checks.unproved_slot
    failed = []
    if builder_checks.signing(holders, signing_seats):
        for index, pid, entry, note in entries:
            first = holders[pid][0]
            if entry['seat'] in signing_seats:
                failed.append(unproved(index, 'seat', note))
            elif entry['lane'] == 'whole' or entry['lane'] not in builder_checks.BUILDER_LANES:
                failed.append(unproved(index, 'lane', note))
            elif any(seen != first for seen in holders[pid]):
                # one holder whose notes disagree: every slot of it is named, by the first field that differs
                failed.append(unproved(index, _entry_differs(first, next(seen for seen in holders[pid]
                                                                         if seen != first)), note))
        return failed or [unproved(None, 'owner')]
    ours = holders.pop(own['pid'])
    if len(ours) != len(slot.held):
        failed += [unproved(index, 'slot count', note) for index, pid, _, note in entries if pid == own['pid']]
    if holders != expected:
        for index, pid, entry, note in entries:
            if pid == own['pid']:
                continue
            seen = expected.get(pid)
            if seen is None:
                failed.append(unproved(index, 'owner', note))
            elif len(seen) != len(holders[pid]):
                failed.append(unproved(index, 'slot count', note))
            elif entry not in seen:
                failed.append(unproved(index, _entry_differs(entry, seen[0]), note))
        failed += [unproved(None, 'owner') for _ in expected.keys() - holders.keys()]
        failed = failed or [unproved(None, 'owner')]
    return failed


def peer(slot, own, signing_seats):
    """Prove the exact controller on each held file. Multiple slots may name the same controller. Any slot that
    fails raises Unproved, which names every such slot with the first condition it fails."""
    try:
        expected = builder_checks.slot_holders(slot)
    except (builder_checks._Unproved, builder_checks._Unread) as error:
        raise Unproved(error.slots) from None
    except Exception:  # noqa: BLE001 - the lock table or this run's own slots, which no one slot names
        raise Unproved([builder_checks.unproved_slot(None, 'unreadable')]) from None
    if not slot.held:
        raise Unproved([builder_checks.unproved_slot(None, 'slot count')])
    failed, holders, entries = [], {}, []
    other = other_slot = None
    for index, fd in enumerate(slot.fds, 1):
        note = None
        try:
            raw = os.pread(fd, 4096, 0)
            if not raw and fd not in slot.held:
                continue
            note = json.loads(raw)
            condition, found = _note(index, fd, note, slot, own, expected, other, signing_seats)
        except Exception:  # noqa: BLE001 - a note that cannot be read is named, never quoted
            condition, found = 'unreadable', None
        if condition:
            if found == OTHER:  # the earlier slot that proved the first peer is named beside it, once
                if all(item['slot'] != other_slot[0] for item in failed):
                    failed.append(builder_checks.unproved_slot(other_slot[0], condition, other_slot[1]))
            failed.append(builder_checks.unproved_slot(index, condition, note))
        elif found:
            identity, entry = found
            holders.setdefault(identity['pid'], []).append(entry)
            entries.append((index, identity['pid'], entry, note))
            if fd not in slot.held:
                other_slot = other_slot or (index, note)
                other = identity
    if len(expected) > 1 and not failed:
        failed.append(builder_checks.unproved_slot(None, 'owner'))  # a second peer the admission read saw
    if not failed:
        failed = _snapshot(holders, entries, expected, slot, own, signing_seats)
    if failed:
        raise Unproved(failed)
    return other


def live_start(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError
    life = layout._process_lifetime(pid)
    return None if life is None or life[0] in procs.EXITED else str(life[1])


def recorded(folder, stopped, audit):
    """Include services recorded late and the servers retirement identified, even without a path in their argv."""
    entries = stopped.get('entries', [])
    records = services.records(folder)
    try:
        names = {name for name in os.listdir(folder) if name.endswith('.json')}
    except FileNotFoundError:
        names = set()
    if names != {item['record'] for item in records}:
        raise ValueError
    outcomes = {entry['record']: entry['outcome'] for entry in entries if 'record' in entry}
    for kind, items in [('service', records + [e for e in entries if e.get('record') not in names]),
                        ('server', stopped.get('servers', []))]:
        for item in items:
            pid, start = item['pid'], item.get('start')
            now = live_start(pid)
            if start is not None and (not isinstance(start, str) or not start.isdecimal()):
                raise ValueError
            if now is not None and now == start:
                audit['survivors'].append(f'{kind} pid {pid}')
            elif now is not None and start is None:
                audit['failures'].append(f'{kind} pid {pid} identity unknown')
            elif start is None or ('record' in item and outcomes.get(item['record']) != 'ended'):
                audit['notes'].append(f'{kind} pid {pid} vanished with identity unknown')


def marker(run):
    return re.compile(rb'/runs/' + re.escape(run.encode()) + rb'(?=[/\x00\s]|$)')


def processes(audit):
    own, other = audit['controller'], audit['peer']
    mine = marker(own['run'])
    theirs = marker(other['run']) if other else None
    for pid in procs._ours():
        if pid == own['pid']:
            continue
        folder = builder_checks.PROC / str(pid)
        try:
            args = (folder / 'cmdline').read_bytes()
            if mine.search(args):
                audit['survivors'].append(f'pid {pid} names this run')
                continue
            cwd = os.readlink(os.fsencode(folder / 'cwd'))
        except (FileNotFoundError, ProcessLookupError, PermissionError) as error:
            start = live_start(pid)
            if start is None:
                continue
            if isinstance(error, PermissionError) and int(start) < int(own['start']):
                audit['preexisting_unreadable'] += 1
            else:
                audit['failures'].append(f'pid {pid} unreadable')
            continue
        # Own evidence takes precedence even for a process naming both runs.
        if mine.search(cwd):
            audit['survivors'].append(f'pid {pid} names this run')
        elif other and (theirs.search(args) or theirs.search(cwd)
                        or (pid == other['pid'] and live_start(pid) == other['start'])):
            audit['peer_processes_exempt'] += 1


def reservation(guard, storage, own, clear):
    """An active promise is expected here. End only our exact promise on a clear scan, then verify its receipt
    while the locator and all recovery records are still available."""
    root, run = guard.root, guard.run
    if storage.get('pid', own['pid']) != own['pid']:
        raise ValueError
    record = scratch.record(root, run)
    if record is None:
        if storage['kind'] != 'disk' or builder_checks.present(root.path / layout.RESULTS / run / scratch.RELEASE):
            raise ValueError
        return
    if (record.get('bound_bytes') != storage['bound_bytes']
            or any(storage.get(k) != v for k, v in record.items() if k != 'format')
            or record['pid'] != own['pid'] or record['pid_start'] != own['start']
            or record['pidns'] != own['pidns'] or record['boot'] != own['boot']):
        raise ValueError
    if not scratch.released(root, record):
        if not clear:
            return
        scratch.end_reservation(root, guard, record, 'builder scratch retired')
        if not scratch.released(root, record):
            raise ValueError
    if scratch.record(root, run) != record:
        raise ValueError


def discarded(guard):
    """Prove absence in the very results directory we still hold, including dangling links."""
    for name in (scratch.RECORD, scratch.RELEASE):
        try:
            os.stat(name, dir_fd=guard.fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return True


def check(guard, slot, state, result, signing_seats, watch):
    """A hold must reach the result before any discard of recovery records. FinalizationTimeout escapes."""
    cleanup, run = result['cleanup'], guard.run
    audit = dict(controller=None, peer=None, survivors=[], failures=[], notes=[], unproved_slots=[],
                 peer_processes_exempt=0, preexisting_unreadable=0)
    failures = audit['failures']
    stage = 'controller'
    try:
        pid = os.getpid()
        owner = layout._slot_owner(pid)
        if (not owner or not owner['boot'] or not owner['start'].isdecimal() or state['pid'] != pid
                or state['pid_start'] != owner['start'] or state['boot'] != owner['boot']
                or state['run'] != run or result['run'] != run):
            raise ValueError
        stamp, watched_pid = watch.own
        if watched_pid != pid or type(stamp) is not int or stamp <= 0:
            raise ValueError
        own = audit['controller'] = dict(run=run, pid=pid, admitted=stamp, **owner)
        stage = 'retirement'
        where = guard.root.path / layout.RESULTS / run
        saved = layout.read_json(guard.fd, 'result.json', where / 'result.json')
        storage = result['working_storage']
        if (saved['run'] != run or saved['working_storage'] != storage
                or (saved['cleanup']['outcome'] != cleanup['outcome'] and cleanup['outcome'] != 'held')
                or saved['outcome'] != result['outcome']):
            raise ValueError
        if cleanup['outcome'] != 'complete' or cleanup.get('git_admin', {}).get('removed') is False:
            failures.append('incomplete retirement')
        if result['outcome']['group_survivors_stopped']:
            failures.append('group survivors stopped')
        path = scratch.path(guard.root, run)
        if storage['path'] != str(path) or cleanup.get('scratch', str(path)) != str(path):
            raise ValueError
        if any(builder_checks.present(p) for p in (path, guard.root.path / layout.RUNS / run)):
            audit['survivors'].append('scratch remains')
        stage = 'slot owners'
        audit['peer'] = peer(slot, own, signing_seats)
        stage = 'services and servers'
        recorded(where / 'services', cleanup.get('services', {}), audit)
        stage = 'processes'
        processes(audit)
        stage = 'reservation'
        reservation(guard, storage, own, not failures and not audit['survivors'])
    except Exception as error:  # noqa: BLE001 - a failed observation holds without recording private data
        failures.append(f'{stage} unproved')
        if isinstance(error, Unproved):
            audit['unproved_slots'] = error.slots
    cleanup['builder_survivors'] = audit
    held = bool(failures or audit['survivors'])
    audit['verdict'] = 'held' if held else 'clear'
    if held and cleanup['outcome'] == 'complete':
        cleanup['outcome'] = 'held'

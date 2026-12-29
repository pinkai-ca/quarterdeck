"""Builder-only audit after retirement, under the original run guard, slots and finalization alarm.

Only identities, counts and fixed reasons leave the scan. No argument, working directory or exception text does.
"""
from __future__ import annotations

import json
import os
import re

from . import builder_checks, layout, procs, scratch, services


def peer(slot, own, signing_seats):
    """Prove the exact controller on each held file. Multiple slots may name the same controller."""
    expected = builder_checks.slot_holders(slot)
    if not slot.held or len(expected) > 1:
        raise ValueError
    holders = {}
    other = None
    for index, fd in enumerate(slot.fds, 1):
        raw = os.pread(fd, 4096, 0)
        if not raw and fd not in slot.held:
            continue
        note = json.loads(raw)
        pid = note['pid']
        held = layout._owner_flock(note, builder_checks._key(fd))
        owner = layout._slot_owner(pid)
        if not held and fd not in slot.held and pid not in expected and (held is False or owner is None):
            continue  # a stale note on a free slot
        stamp = note['admitted']
        if (not held or not owner or note.get('owner') != owner or note['verb'] != 'run'
                or owner['boot'] != own['boot'] or owner['pidns'] != own['pidns']
                or type(stamp) is not int or stamp <= 0 or type(note['slots']) is not int
                or type(note['slot']) is not int or note['slot'] != index):
            raise ValueError
        # Admission publishes a stamp before it has a run ID. Only a named run proves an exemption.
        identity = dict(run=layout.run_name(note['run']), pid=pid, admitted=stamp, **owner)
        holders.setdefault(pid, []).append({k: note[k] for k in ('seat', 'lane', 'admitted')})
        if fd in slot.held:
            if identity != own or note['slots'] != len(slot.held):
                raise ValueError
        elif (pid == own['pid'] or identity['run'] == own['run'] or other not in (None, identity)
              or note['slots'] != len(expected[pid])):
            raise ValueError
        else:
            other = identity
    # Apply the admission rules to every note, including ours, then corroborate the full peer snapshot.
    if builder_checks.signing(holders, signing_seats):
        raise ValueError
    ours = holders.pop(own['pid'])
    if len(ours) != len(slot.held) or holders != expected:
        raise ValueError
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
    audit = dict(controller=None, peer=None, survivors=[], failures=[], notes=[],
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
    except Exception:  # noqa: BLE001 - a failed observation holds without recording private data
        failures.append(f'{stage} unproved')
    cleanup['builder_survivors'] = audit
    held = bool(failures or audit['survivors'])
    audit['verdict'] = 'held' if held else 'clear'
    if held and cleanup['outcome'] == 'complete':
        cleanup['outcome'] = 'held'

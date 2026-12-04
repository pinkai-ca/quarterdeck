"""OpenCode compatibility observations, outside the record reader's contract."""

from dataclasses import replace
import hashlib
import json
import os

from .. import key_launch, release_qualification
from . import opencode_record, opencode_release, reader_stamp, sqlite_snapshot

PROGRAM = opencode_release.PROGRAM


def admitted(seat, pin, release, campaign):
    # Measure the actual seat's route, not the first pool in the declaration.
    view = replace(seat.ship, pools={seat.pool.name: seat.pool},
                   program_pins={**seat.ship.program_pins, PROGRAM: pin})
    return opencode_release.admitted(view, release, campaign)


def retained_qualification(seat, release, campaign):
    view = replace(seat.ship, pools={seat.pool.name: seat.pool})
    return opencode_release.retained_qualification(view, release, campaign)


def qualify_route(seat, pin, campaign):
    view = replace(seat.ship, pools={seat.pool.name: seat.pool})
    release = opencode_release.declared_release(view, pin.sha256)
    result = release_qualification.qualify_fixed(seat.ship, seat.ship.runtime / 'release-route-checks',
                                                 release, campaign, pool=seat.pool.name)
    return release, result


def qualified_route(seat, release, campaign):
    view = replace(seat.ship, pools={seat.pool.name: seat.pool})
    opencode_release._local_contract(view, release)
    return release_qualification.retained_receipt(view, release, campaign, pool=seat.pool)


def required_positive_cases(route):
    if route == opencode_release.ROUTE:
        return ('queued-input', 'limit', 'refusal')
    return None


def witness_contract():
    return reader_stamp.files_stamp(('program_rollout.py', 'harness/opencode_rollout.py'))


def verify_native_witness(seat, receipt, legs, positives, *, returning=None):
    """The OpenCode native witness verifier awaits the measured native proof."""
    return None


def launch_selection(launch):
    argv = key_launch.inner(launch.argv)
    if argv.count('--model') != 1:
        return None
    model = argv[argv.index('--model') + 1:][:1]
    return model[0] if model and model[0].startswith(f'{launch.pool}/') else None


def joined(launch, target):
    """The resumed process must have opened the owned database it was asked to continue."""
    argv = key_launch.inner(launch.argv)
    if '--session' not in argv or argv[argv.index('--session') + 1:][:1] != [target.id]:
        return False
    try:
        wanted = target.record.stat()
        with os.scandir(f'/proc/{launch.pid}/fd') as descriptors:
            for count, entry in enumerate(descriptors):
                if count >= 4096:
                    return False
                try:
                    if os.path.samestat(entry.stat(), wanted):
                        return True
                except FileNotFoundError:
                    continue
    except OSError:
        return False
    return False


def history(target, *, prefix=None):
    """Digest the rooted SQLite history rather than the database's physical layout."""
    _, snapshot = sqlite_snapshot.snapshot(target.record)
    sessions, _, _, messages, parts = opencode_record._queried(target.record, snapshot, False)
    owned = {target.id}
    if not any(row[0] == target.id and row[3] is None for row in sessions):
        raise ValueError('the original native conversation is absent')
    for session, _, _, parent in sessions:
        if parent in owned:
            owned.add(session)
    if any(parent in owned and session not in owned for session, _, _, parent in sessions):
        raise ValueError('the native history has an ambiguous child order')
    groups = (
        [(row[0], row[1], row[3]) for row in sessions if row[0] in owned],
        [row for row in messages if row[1] in owned],
        [row for row in parts if row[2] in owned],
    )
    if prefix is not None:
        groups = tuple(rows[:count] for rows, count in zip(groups, prefix, strict=True))
    raw = json.dumps(groups, ensure_ascii=True, separators=(',', ':')).encode()
    return {'digest': hashlib.sha256(raw).hexdigest(), 'span': [len(rows) for rows in groups]}

"""Supplement one release's reactive compaction evidence with a joined trial launch.

Before publication the launch, journal and record must still agree. Once published, the immutable claim
identifies the exact measured range, so rotating the worker does not transfer the proof to its next record.
"""

from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path

from .. import seat_files, ship as ships, trusted_cache, trusted_files
from . import claude_admission as forms, claude_eligibility as eligibility, claude_opening, record_file
from .claude_release import Held
from .claude_worker_compaction_trial import GATE, PROGRAM, active

SIDE = 'trial-launch.jsonl'
MAX_LINE = 1024 * 1024
_TRIAL = trusted_cache.Kept()
_UNREADABLE = (Held, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, ships.ShipError)


def _instance(trial, launch):
    # The join is written later. Include the process identity, exact executable and saved resume prefix.
    identity = [launch.at, launch.pane, launch.pid, launch.start, launch.pool, launch.harness,
                launch.resume, launch.version, launch.argv[0], launch.program_evidence]
    return dict(trial=asdict(trial), at=launch.at, identity=sha256(forms.canonical(identity)).hexdigest())


def note_launch(seat, launch, pin):
    """Keep the generation captured at selection, even if a new trial now names the same bytes."""
    if (launch.harness != PROGRAM or pin.trial.seat != seat.name or not launch.program_evidence
            or launch.program_evidence['sha256'] != pin.sha256 or launch.argv[0] != str(pin.path)):
        raise ships.ShipError('the trial launch could not prove the selected executable and prefix')
    with seat_files.open_append(seat.trusted / SIDE) as stream:
        stream.write(forms.canonical(_instance(pin.trial, launch)).decode())


def _entries(path):
    return [json.loads(line) for line in (seat_files.read_text(path) or '').splitlines() if line.strip()]


def _lift(bound):
    return replace(bound, gates=bound.gates | {GATE})


def _boundary(record, start, bound, launch):
    """Locate an explicit measured row after the proved resume prefix. Never take a version by inheritance."""
    from . import claude

    descriptor, info = record_file.open_record(record)
    with os.fdopen(descriptor, 'rb') as stream:
        if info.st_size > record_file.bound_of(record, PROGRAM):
            return None
        stream.seek(start)
        while stream.tell() < info.st_size:
            offset = stream.tell()
            line = stream.readline(MAX_LINE)
            if not line.endswith(b'\n'):
                while line and not line.endswith(b'\n') and stream.tell() < info.st_size:
                    line = stream.readline(MAX_LINE)
                continue
            if b'compact_boundary' not in line:
                continue
            row = json.loads(line)
            meta = row.get('compactMetadata')
            if (row.get('type') == 'system' and row.get('subtype') == 'compact_boundary'
                    and isinstance(meta, dict) and meta.get('trigger') == 'auto'
                    and row.get('version') == bound.version and row.get('sessionId') == record.stem
                    and claude._auto_boundary_check(row, meta, binding=bound) is None
                    and claude.when(row['timestamp']) >= launch.when):
                return dict(record=str(record), device=info.st_dev, inode=info.st_ino, offset=offset,
                            length=len(line), sha256=sha256(line).hexdigest())
    return None


def _measure(seat, live, record, admission):
    from .. import provenance
    from . import claude

    ship, trusted = seat.ship, seat.trusted
    trial = ship.compaction_trial
    if (live is None or live.harness != PROGRAM or live.version != admission.candidate.version
            or not live.program_evidence or live.program_evidence['sha256'] != trial.sha256
            or record != seat.lookup_record()
            or (live.resume is None and str(record) in live.records_before)):
        return None
    instance = _instance(trial, live)
    if [e for e in _entries(trusted / SIDE) if e['at'] == live.at] != [instance]:
        return None
    events = _entries(trusted / trusted_files.LAUNCHES)
    joined = [e for e in events if e['at'] == live.at]
    if (len(joined) != 1 or not claude_opening.same_launch(provenance.launch_event(record, live), joined[0])
            or not events or events[-1]['at'] != live.at):
        return None
    prefix = live.program_evidence['prefix']
    if (prefix is None) != (live.resume is None) or (prefix and (
            prefix['record'] != str(record) or prefix['session'] != live.resume)):
        return None
    bound = eligibility.bind_record(ship.runtime, trial.pair, trusted, record, live, record)
    if not bound.key:
        return None
    # A previous read may have cached an open suffix. Reprove its prefix against the actual bytes here.
    run = eligibility.ranges(events, record, record.stat())
    if not run or not eligibility.proved(record, run, admission.candidate):
        return None
    lifted = _lift(bound)
    reading = claude.compactions(record, lifted)
    if reading.reason is None and reading.count and reading.conversation == record.stem:
        line = _boundary(record, run[-1].start, lifted, live)
        if line is not None:
            return lifted, dict(instance=instance, boundary=line)
    return bound, None


def _stamps(paths):
    return tuple(trusted_cache.link_stamp(path) for path in paths)


def _current(ship, trial, *, fresh=False):
    """Read the actual worker, including the start decision and the already pinned, registered join."""
    from ..seat import Seat

    admission = active(ship, trial.seat)
    if admission is None:
        return None
    seat = Seat(ship, ship.seat(trial.seat), None)
    live, record = seat.launched(), seat.lookup_record()
    if live is None or record is None or getattr(seat.harness.program_pin, 'trial', None) != trial:
        return None
    paths = [ship.file, record, *(seat.trusted / name for name in (
        SIDE, trusted_files.LAUNCHES, trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.READERS))]
    from .admission_keys import proof_cache
    cache = proof_cache.get()
    key = (str(seat.trusted), trial, live.at, str(record))
    started, before = trusted_cache.now(), _stamps(paths)
    if not fresh:
        if cache is not None and key in cache and cache[key][0] == before:
            return cache[key][1]
        if (kept := _TRIAL.get(key, before)) is not None:
            return kept
    measured = _measure(seat, live, record, admission)
    if measured is None or seat.launched() != live or seat.lookup_record() != record:
        return None
    after = _stamps(paths)
    if before != after:
        return None
    result = (record, live.at, *measured)
    if cache is not None:
        cache[key] = before, result
    _TRIAL.keep(key, before, after, started, result)
    return result


def supplemental(ship, request):
    """A read-only alternative for a first wave. Called under the publication locks, again before claim."""
    trial = getattr(ship, 'compaction_trial', None)
    if trial is None or (request.digest, request.admission_digest, request.attempt) != (*trial.pair, trial.attempt):
        return None
    try:
        current = _current(ship, trial, fresh=True)
        return current[3] if current else None
    except _UNREADABLE:
        return None


def _published(ship, reference):
    from . import admission_keys, claude_publication as publication, claude_qualification as qualification

    digest, admission = reference
    folder = ship.runtime / 'program-releases' / PROGRAM / 'publication' / digest
    claim = qualification._saved_metadata(folder / 'claim.json')
    if 'compaction' not in claim:
        return False
    line = claim['compaction']['boundary']
    record = Path(line['record'])
    pin = ship.program_pins[PROGRAM]
    paths = [ship.file, pin.path, record, *(folder / name for name in (
        'claim.json', 'published.json', 'notified.json', 'reverting.json', 'reverted.json', 'aborted.json'))]
    before = _stamps(paths)
    cache = admission_keys.proof_cache.get()
    key = (folder, reference, record)
    if cache is not None and cache.get(key) == before:
        return True
    notified = qualification._saved_metadata(folder / 'notified.json')
    published = qualification._saved_metadata(folder / 'published.json')
    if (published.get('claim_sha256') != sha256(forms.canonical(claim)).hexdigest()
            or published['commit'] != notified['commit'] or published['state'] != 'published'
            or any(before[-3:]) or not publication.published_for(ship, digest, admission, claim['request']['review'])):
        return False
    if not 0 < line['length'] <= MAX_LINE or line['offset'] < 0:
        return False
    with record_file.Opened(record, MAX_LINE) as source:
        if (source.stat.st_dev, source.stat.st_ino) != (line['device'], line['inode']):
            return False
        source.seek(line['offset'])
        raw = source.read(line['length'])
        if sha256(raw).hexdigest() != line['sha256']:
            return False
    after = _stamps(paths)
    if before != after:
        return False
    if cache is not None:
        cache[key] = before
    return True


def adjust(ship, trusted, record, live, target, bound):
    """Only a joined trial launch or a separately bound published launch may gain the gate."""
    from .admission_keys import reference

    if ship is None or trusted is None or record is None:
        return bound
    pair = reference(ship)
    trial = getattr(ship, 'compaction_trial', None)
    try:
        # A resume can have ranges of both the old default and the trial. The current launch wins.
        if (trial and trial.pair != pair and Path(trusted) == trusted_files.folder(ship.runtime, trial.seat)
                and record == target and live is not None):
            current = _current(ship, trial)
            if current and current[:2] == (record, live.at):
                return current[2]
        if bound.key and pair and bound.sha256 == pair[0] and GATE not in bound.gates and _published(ship, pair):
            return _lift(bound)
    except _UNREADABLE:
        pass
    return bound


def visible_hold(seat, launch, decision=None):
    from . import admission_keys
    from .claude_default_eligibility import decision_for_launch

    ship = getattr(seat, 'ship', None)
    if not admission_keys.trial_context(ship) or launch is None:
        return None
    if decision is None:
        decision = decision_for_launch(ship, launch, seat_name=seat.name)
    trial = getattr(ship, 'compaction_trial', None)
    if decision is None and trial and trial.seat == seat.name and getattr(launch, 'harness', None) == PROGRAM:
        evidence = getattr(launch, 'program_evidence', None) or {}
        if evidence.get('sha256') == trial.sha256 or (not evidence and launch.argv and
                                                     launch.argv[0] != str(ship.program_pins[PROGRAM].path)):
            return f'{GATE}: trial launch or admission unproved'
    if decision and decision.first_wave:
        try:
            bound = admission_keys.bind(seat, seat.lookup_record())
            if GATE in bound.gates and bound.sha256 == launch.program_evidence['sha256']:
                return None
        except _UNREADABLE:
            pass
        return f'{GATE}: {forms.EXCLUSIONS[GATE]}'

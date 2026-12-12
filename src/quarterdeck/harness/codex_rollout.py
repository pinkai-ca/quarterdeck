"""The native Codex release pair for a single crew conversation."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time
from uuid import UUID

from .. import release_qualification, sandbox
from . import codex_cases, codex_release, reader_stamp, record_file, resume_target

PROGRAM = codex_release.PROGRAM
MANUAL_ONLY = True
STABLE, CANDIDATE = '0.166.0', '0.177.1'
JOIN_WAIT = 8
DESCRIPTOR_LIMIT = 4096
DIRECTIONS = (('stable-to-candidate', STABLE, CANDIDATE), ('candidate-to-stable', CANDIDATE, STABLE))


def retained_qualification(seat, release, campaign):
    """Use the candidate's fixed batch receipt and the installed baseline's native witness."""
    pin = seat.ship.artifact(PROGRAM, release.bundle_digest)
    if (pin is None or seat.pool.kind != 'subscription' or seat.pool.provider != 'openai'
            or seat.ship.jailed(seat.spec, seat.pool) or release.program != PROGRAM
            or release.publisher != codex_release.PUBLISHER or release.route != codex_release.ROUTE
            or release.contract != codex_cases.contract()):
        return None
    bundle = codex_release.RELEASE_DIRECTORY.fullmatch(pin.bundle.name) if pin.bundle else None
    if (bundle is None or pin.path.relative_to(pin.bundle) != codex_release.ENTRY
            or bundle.groups() != (release.version, release.platform, release.bundle_digest)):
        return None
    if (release.version == STABLE and pin == seat.ship.program_pins.get(PROGRAM)
            and release.manifest_digest == pin.sha256 and campaign == 'installed-baseline'):
        return {'release': release}
    if (release.version == CANDIDATE and pin == seat.ship.program_candidates.get(PROGRAM)
            and campaign == 'codex-release'):
        # The fixed state can only be produced by the batch that verified this exact publisher
        # receipt. Read it by digest so a later discovery does not invalidate the stable return.
        return release_qualification.retained_receipt(seat.ship, release, campaign)
    return None


def admitted(seat, pin, release, campaign):
    found = retained_qualification(seat, release, campaign)
    if found:
        pin.verified()
    return found


def required_positive_cases(route):
    return ('continued-turn',) if route == codex_release.ROUTE else None


def witness_contract():
    return reader_stamp.files_stamp(('program_rollout.py', 'harness/codex_rollout.py'))


def launch_selection(launch):
    """The selectors supplied by the managed Codex command, before resume or its opening."""
    words = iter(sandbox.program_argv(launch.argv)[1:])
    model = effort = resume = None
    for word in words:
        if word == '--no-daemon':
            continue
        if word == '-m' and model is None:
            model = next(words, None)
        elif word == '-c':
            option = next(words, '')
            if option.startswith('model_reasoning_effort='):
                if effort is not None:
                    return None
                try:
                    effort = json.loads(option.partition('=')[2])
                except ValueError:
                    return None
        elif word == 'resume' and launch.resume is not None:
            resume = next(words, None)
            break  # any opening after the UUID is input, not another selector
        else:
            break
    if resume != launch.resume or not (_label(model) and _label(effort)):
        return None
    return {'model': model, 'effort': effort}


def opened_record(launch, target):
    """The exact Codex process has a writable descriptor for the owned rollout inode."""
    try:
        descriptor, wanted = record_file.open_record(target.record)
        try:
            root = Path(f'/proc/{launch.pid}')
            with os.scandir(root / 'fd') as entries:
                for number, entry in enumerate(entries):
                    if number >= DESCRIPTOR_LIMIT:
                        return False
                    try:
                        if not os.path.samestat(entry.stat(), wanted):
                            continue
                        with (root / 'fdinfo' / entry.name).open() as details:
                            flags = next((value.strip() for name, _, value in
                                          (line.partition(':') for line in details) if name == 'flags'), None)
                        if (flags is not None and (int(flags, 8) & os.O_ACCMODE) in (os.O_WRONLY, os.O_RDWR)
                                and os.path.samestat(entry.stat(), wanted)):
                            return True
                    except FileNotFoundError:
                        continue  # a descriptor closed during the read
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        return False
    return False


def joined(launch, target):
    """Wait for the resumed native writer. A launch record or a resume argument alone proves no join."""
    from ..seat import process_start

    if launch.resume != target.id or launch_selection(launch) is None:
        return False
    deadline = time.monotonic() + JOIN_WAIT
    while process_start(launch.pid) == launch.start:
        if opened_record(launch, target):
            return process_start(launch.pid) == launch.start
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    return False


def history(target, *, prefix=None):
    """Hash an unchanged, complete rollout (or its witnessed byte prefix) without retaining any text."""
    descriptor, opened = record_file.open_record(target.record)
    with os.fdopen(descriptor, 'rb') as stream:
        size = opened.st_size if prefix is None else prefix[0]
        if not 0 < size <= opened.st_size:
            raise ValueError('the Codex rollout span is unproved')
        first_limit = resume_target.FIRST_ROW_BYTES
        if opened.st_size > record_file.LINES_BOUND:
            from . import codex, json_record
            large = codex._stream(target.record)
            if large is None or large.session != target.id or large.stamp != json_record._stamp(opened):
                raise ValueError('the streamed Codex rollout does not name the owned session')
            if size == opened.st_size:
                return dict(digest=large.digest, span=[size], file=[opened.st_dev, opened.st_ino])
            first_limit = codex.ROW_BYTES + 1
        first = stream.readline(min(size, first_limit))
        meta = json.loads(first)
        if (not first.endswith(b'\n') or not isinstance(meta, dict) or meta.get('type') != 'session_meta'
                or not isinstance(meta.get('payload'), dict) or meta['payload'].get('id') != target.id):
            raise ValueError('the Codex rollout does not name the owned session')
        digest = hashlib.sha256(first)
        remaining, last = size - len(first), first[-1:]
        while remaining:
            chunk = stream.read(min(remaining, record_file.MiB))
            if not chunk:
                raise ValueError('the Codex rollout ended before the witnessed boundary')
            digest.update(chunk)
            remaining -= len(chunk)
            last = chunk[-1:]
        with record_file.Opened(target.record, 0) as named:
            from .json_record import _stamp
            if last != b'\n' or not _stamp(opened) == _stamp(named.stat) == _stamp(os.fstat(stream.fileno())):
                raise ValueError('the Codex rollout changed or has a partial final row')
    return dict(digest=digest.hexdigest(), span=[size], file=[opened.st_dev, opened.st_ino])


def _label(value):
    return isinstance(value, str) and release_qualification.LABEL.fullmatch(value) is not None


def _session(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _file_history(value):
    return (set(value) == {'digest', 'span', 'file'}
            and release_qualification.SHA256.fullmatch(value['digest']) is not None
            and len(value['span']) == 1 and type(value['span'][0]) is int
            and 0 < value['span'][0] <= (1 << 63) - 1
            and len(value['file']) == 2 and all(type(part) is int and part > 0 for part in value['file']))


def _observation(value, version, artifact, selection):
    launched, target, kept = value['launch'], value['target'], value['history']
    at = datetime.fromisoformat(launched['at'])
    process = dict(pid=launched['pid'], start=launched['start'], artifact=artifact, writer=kept['file'])
    return (at.tzinfo is not None and launched['version'] == version and launched['artifact'] == artifact
            and type(launched['pid']) is int and launched['pid'] > 0
            and re.fullmatch(r'%[0-9]+', launched['pane']) is not None
            and re.fullmatch(r'[0-9]+', launched['start']) is not None
            and _session(target['id']) and Path(target['record']).is_absolute()
            and value['selection'] == selection and _file_history(kept) and value['process'] == process)


def _continuation(before, after):
    source, destination = before['launch'], after['launch']
    return (before['target'] == after['target'] and before['history'] == after['history']
            and datetime.fromisoformat(source['at']) < datetime.fromisoformat(destination['at'])
            and (source['pid'], source['start']) != (destination['pid'], destination['start'])
            and destination['resume'] == after['target']['id'])


def _turn(case, before, version, artifact, selection):
    after = case['after']
    order = case['order']
    return (case['before'] == before and case['prefix'] == before['history']
            and _observation(after, version, artifact, selection)
            and after['launch'] == before['launch'] and after['target'] == before['target']
            and after['history']['file'] == before['history']['file']
            and after['history']['span'][0] > before['history']['span'][0]
            and after['history']['digest'] != before['history']['digest']
            and _label(order) and order.startswith('ord-') and case['delivered'] == case['closed'] == order
            and case['attributed'] == order and type(case['acceptances']) is int and case['acceptances'] == 1)


def verify_native_witness(seat, receipt, legs, positives, *, returning=None):
    """Check the retained observations, then independently read the actual seat's history for a return."""
    selection = dict(model=seat.spec.model, effort=seat.spec.effort)
    if not all(map(_label, selection.values())):
        return False
    try:
        artifacts = receipt['scope']['artifacts']
        observations = {}
        for direction, source, destination in DIRECTIONS:
            leg = legs[direction]
            before, after = (leg['evidence'][point] for point in ('before', 'after'))
            if (not _observation(before, source, leg['from'], selection)
                    or not _observation(after, destination, leg['to'], selection)
                    or not _continuation(before, after)):
                return False
            observations[direction] = before, after
        _, on_candidate = observations['stable-to-candidate']
        before_return, on_stable = observations['candidate-to-stable']
        candidate_turn = positives['candidate']['cases']['continued-turn']['evidence']
        stable_turn = positives['stable']['cases']['continued-turn']['evidence']
        if (not _turn(candidate_turn, on_candidate, CANDIDATE, artifacts['candidate'], selection)
                or candidate_turn['after'] != before_return
                or not _turn(stable_turn, on_stable, STABLE, artifacts['stable'], selection)
                or candidate_turn['order'] == stable_turn['order']):
            return False
        if returning is not None:
            expected = returning['target']
            target = resume_target.Target(expected['id'], Path(expected['record']))
            return returning['destination'] == artifacts['stable'] and history(target) == returning['history']
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
        return False
    return True

"""Supersede only proved, expired Claude discoveries under the existing admission locks."""

from dataclasses import replace
from datetime import timedelta
import os
from pathlib import Path

from .. import post, release_chain as chain, release_daily_rehearsal as daily, release_rehearsal as rr
from ..ship import ProgramPin
from . import claude_admission, claude_release as releases, claude_rehearsal_identity as identity
from .claude_rehearsal_identity import PROGRAM, require


class Unprojected(Exception):
    """Another discovery still has time to reach FOUND."""


def _folder(runtime, digest):
    return runtime / rr.EVIDENCE / PROGRAM / daily.FOLDER / digest


def orphans(runtime, records, digest):
    """A cut between binding and FOUND can leave more than one digest when another day intervenes."""
    parent = _folder(runtime, digest).parent
    try:
        names = os.listdir(parent)
    except FileNotFoundError:
        return set()
    return {name for name in names if chain.DIGEST.fullmatch(name) and name != digest and name not in records
            and os.listdir(parent / name)}


def _composite(fields, first):
    """Reconstruct discovery metadata only. This grants no authority to use either executable."""
    source, pair = fields['source'], fields['identity']
    require(isinstance(source, dict) and set(source) == {'platform', 'size', 'manifest', 'path', 'admission'}
            and (source['admission'] is None or releases._digest(source['admission'])),
            'the original source fields are incomplete')
    candidate = releases.Candidate(pair['candidate']['version'], source['platform'], first.digest,
                                   source['size'], source['manifest'])
    path = Path(source['path'])
    require(not path.is_absolute() and '..' not in path.parts and len(path.parts) in (1, 2),
            'invalid baseline path')
    pin = ProgramPin(PROGRAM, path, pair['baseline']['digest'],
                     path.parent if len(path.parts) == 2 else None, source['admission'])
    require(pin.program_path == source['path'] and releases._active_version(pin) == pair['baseline']['version']
            and identity._digest(candidate.receipt()) == fields['receipt']
            and identity._digest([pin.program_path, pin.admission_sha256]) == fields['baseline'],
            'the saved pair and receipt disagree')
    return releases._binding(first.look, first.result, candidate, pin, first.look)


def _original(runtime, digest, route, now, *, bare):
    """Use the verified composite saved at projection. Never date an old binding from a later discovery."""
    folder = _folder(runtime, digest)
    chain._check_directory(folder)
    fields = chain._read_json(folder / 'identity.json')
    keys = {'program', 'batch', 'look_at', 'identity', 'receipt', 'baseline', 'instance', 'package',
            'fence', 'subscription', 'discovery', 'result', 'source'}
    require(isinstance(fields, dict) and set(fields) == keys and fields['program'] == PROGRAM
            and fields['result'] in releases.VERIFIED_RESULTS and chain.TOKEN.fullmatch(fields['batch'])
            and isinstance(fields['fence'], dict) and set(fields['fence']) == {'ship', 'claims', 'fleet'}
            and all(releases._digest(fields[name]) for name in ('receipt', 'baseline', 'instance', 'package',
                                                               'subscription', 'discovery'))
            and all(releases._digest(value) for value in fields['fence'].values()),
            'the original rehearsal binding is incomplete')
    pair = fields['identity']
    require(chain._valid_identity(pair, digest) and releases._version(pair['candidate']['version'])
            and releases._version(pair['baseline']['version']) and pair['baseline']['digest'] != digest
            and releases._version_parts(pair['baseline']['version']) < releases._version_parts(pair['candidate']['version'])
            and pair == chain.identity_of(route, candidate=chain.Artifact(**pair['candidate']),
                                          baseline=chain.Artifact(**pair['baseline']), code=pair['code']),
            'the discovery is not bound to the daily pair')
    if bare and now() < chain._moment(fields['look_at']) + timedelta(minutes=chain.DEADLINES['rehearsed']):
        raise Unprojected
    with releases._directory(runtime) as root, releases._state_folder(root) as source:
        first = releases._first(source.path, digest)
    require(first is not None and first.result == fields['result']
            and first.binding == fields['discovery'] == _composite(fields, first)
            and isinstance(first.look, dict) and releases._daily_time(first.look).isoformat() == fields['look_at']
            and first.look['batch'] == fields['batch'], 'the original discovery archive differs')
    return fields


def _intents(runtime, record):
    """Check retained intent identities without finishing any of them or treating posts as completion."""
    root = _folder(runtime, record.digest)
    try:
        names = set(os.listdir(root))
    except FileNotFoundError:
        names = set()
    if record.identity is not None:
        names.remove('identity.json')
    allowed = {f'alarm-{stage}-{token}': daily.alarm_notice(record, stage, token)
               for stage, token in record.timing['alarms'].items()}
    if record.spend and record.timing['delivery_at']:
        allowed[daily.REPORT] = None
    if record.report:
        allowed['hold-' + record.report['key']] = daily.hold_notice(record)
    require(names <= allowed.keys(), 'unexpected rehearsal evidence')
    pairs = record.timing['recipients']
    for name in names:
        folder = root / name
        chain._check_directory(folder)
        entries = set(os.listdir(folder))
        require(entries <= {'lock', 'posted', 'captain.json', 'engineering.json'}, 'unknown delivery evidence')
        bodies = set()
        for label, seat in pairs.items():
            if label + '.json' not in entries:
                continue
            message = daily._saved(folder, label + '.json')
            require(message is not None and message.to == seat and message.sender == post.SHIP
                    and message.kind == 'report' and (allowed[name] is None or message.body == allowed[name]),
                    'the saved intent differs')
            bodies.add(message.body)
        require(len(bodies) <= 1, 'conflicting saved intents')
        if 'posted' in entries:
            posted = chain._read_json(folder / 'posted')
            require({'captain.json', 'engineering.json'} <= entries and isinstance(posted, dict)
                    and set(posted) == {'posted'} and isinstance(posted['posted'], list)
                    and sorted(posted['posted']) == sorted(pairs),
                    'the delivery marker is inconsistent')


def attempted(runtime, digest):
    """Prove absence at both spend locations. A read failure cannot clear either path."""
    for path in (runtime / rr.EVIDENCE / PROGRAM / 'attempts' / f'{digest}.json',
                 claude_admission.location(runtime, digest)):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _markers(runtime, place, record, files):
    """A preclaim record with a marker is disputed. Only an actual held claim can retain its own outcome."""
    digest = record.digest
    if not record.spend:
        require(not files and not attempted(runtime, digest), 'earlier attempt evidence')
        return
    marker = chain._marker_name(digest, chain.REHEARSING)
    claim = chain._read_json(place / marker)
    require(isinstance(claim, dict) and set(claim) == {'stage', 'token'} and claim['stage'] == chain.REHEARSING
            and chain.TOKEN.fullmatch(claim['token']), 'unproved prior rehearsal claim')
    done = chain._completion_name(record, chain.REHEARSING, claim['token'])
    require(files in ({marker}, {marker, done}), 'unexpected claim or delivery marker')
    if done in files:
        outcome = chain._read_json(place / done)
        expected = dict(stage=chain.HELD, hold=record.hold)
        if record.rehearsal is not None:
            expected['rehearsal'] = record.rehearsal
        require(chain._same(outcome, expected), 'the rehearsal completion differs')
    else:
        require(record.rehearsal is None and record.hold['stage'] == chain.REHEARSING,
                'the rehearsal completion is missing')


def closures(runtime, place, records, older, pairs, route, binding, now, guards):
    """Under the program lock, after owner reconciliation. Return validated replacements, writing none."""
    new = binding.fields
    digest = new['identity']['candidate']['digest']
    names = os.listdir(place)
    bare = orphans(runtime, records, digest)
    # Missing journal rows cannot turn stage or delivery markers into a clean discovery.
    for name in names:
        prefix = name.partition('.')[0]
        if chain.DIGEST.fullmatch(prefix):
            require(prefix in records, 'orphaned release journal evidence')
    for row in records.values():
        if row.stage == chain.EXPIRED and row.closure['successor'] not in records:
            # Closure won the crash race against successor FOUND. Never recreate that binding.
            reserved = row.closure['successor']
            saved = chain._read_json(_folder(runtime, reserved) / 'identity.json')
            require(identity._digest(saved) == row.closure['binding'], 'the reserved successor differs')
    replacements = []
    for previous in sorted(set(older) | bare):
        record = records.get(previous)
        fields = None
        if record is None or record.identity is not None:
            fields = _original(runtime, previous, route, now, bare=record is None)
        if record is None:
            prior = 'binding'
            require(os.listdir(_folder(runtime, previous)) == ['identity.json'], 'unclaimed work has other evidence')
            record = chain.Record(PROGRAM, fields['identity']['candidate']['version'], previous,
                                  fields['look_at'], identity=fields['identity'])
        else:
            prior = record.stage
            require(prior in (chain.HELD, chain.FOUND) and record.timing is not None
                    and record.timing['recipients'] == dict(pairs), 'the old discovery is not a bounded rehearsal')
            guards.enter_context(daily.alarm_guard(runtime, record))
            owner = chain._check_owner(place, record, now, chain.current_owner(), chain.process_start)
            require(owner.action in ('gone', chain.FOUND, chain.HELD)
                    and (record.report or {}).get('state') != 'delivered', 'the prior owner or outcome changed')
            if fields is not None:
                require(fields['identity'] == record.identity and fields['look_at'] == record.look_at,
                        'the prior rehearsal record differs from its binding')
            _intents(runtime, record)
        files = {name for name in names if name.startswith(previous + '.') and name != previous + '.json'}
        _markers(runtime, place, record, files)
        require(releases._version(record.version) and releases._version_parts(new['identity']['candidate']['version'])
                > releases._version_parts(record.version), 'the successor release is not newer')
        closure = dict(prior=prior, at=now().isoformat(), batch=fields['batch'] if fields else None,
                       successor=digest, version=new['identity']['candidate']['version'], look_at=new['look_at'],
                       new_batch=new['batch'], binding=identity._digest(new))
        closed = replace(record, stage=chain.EXPIRED, closure=closure)
        replacements.append(chain._validate(chain._fields(closed), PROGRAM, previous))
    return replacements

"""One daily rehearsal of a verified release, on its chain record and no further (disabled: nothing calls it yet).

The entry takes the candidate the day's verified look found, on the program's real chain route and identity, and
runs ``release_chain.advance`` with the rehearsal ceiling: it claims, runs, settles and reports the rehearsal alone,
and a later entry continues the same record into the counted test. It starts nothing while the program's batch is
attempting, keeps the look's own clock, and shares the one live attempt with a manual rehearsal: a candidate whose
live attempt a manual run already spent is held, never rehearsed again.

Its report goes to the recipients the caller names (engineering and the captain), each by an immutable intent saved
before it is published: a cut after the first recipient, or after both before the stage completes, finishes the rest
from the saved intents and never posts one twice. Delivery is proved by each stored message read back exactly. A
hold gets one short notice of its own, the same way, unless the delivered report's text states every one of its
reasons; a hold is delivered only when the report and any notice both are.

Its evidence is the run's own returned result, taken only where its saved result.json and report.txt are exactly the
bytes the rehearsal writes for it. Only a live run of the route's program, whose pool read signed in before, at its use on both sides and after,
can be eligible; anything unread stays unread.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path

from dataclasses import asdict

from . import release_chain as chain
from .harness.release_sources import EXPIRING_REHEARSALS
from .release_rehearsal import EVIDENCE, FILE_BYTES, Evidence, Result, report_text

LABEL = re.compile(r'[a-z][a-z0-9-]{0,31}')
SEAT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@-]{0,127}')
NAME = re.compile(r'rehearsal|hold-[a-f0-9]{32}|alarm-(?:rehearsing|dispatching)-[a-f0-9]{32}')
FOLDER = 'daily'  # under release-rehearsals/<program>: the saved intents of each report, by digest
REPORT = 'rehearsal'  # the rehearsal report's own intents; a hold notice is 'hold-<key>'
VALID_POOL = ('valid', 'renewable')
SIDES = ('candidate', 'baseline')
CASE_REASON = re.compile(r'([a-z0-9][a-z0-9.+-]{0,63}): (failed|not-reached)')


class Refused(ValueError):
    pass


def recipients_of(value) -> tuple[tuple[str, str], ...]:
    """The supplied (label, seat) pairs, at least one, each label once: never a seat name of this module's own."""
    pairs = tuple(tuple(pair) for pair in value or ())
    if (not pairs or len({label for label, _ in pairs}) != len(pairs)
            or not all(len(pair) == 2 and isinstance(pair[0], str) and LABEL.fullmatch(pair[0])
                       and isinstance(pair[1], str) and SEAT.fullmatch(pair[1]) for pair in pairs)):
        raise Refused('a daily rehearsal names its recipients, each by a label and a seat')
    return pairs


# ---- saved intents --------------------------------------------------------------------------------------------------

def _private(runtime: Path, *parts: str) -> Path:
    """The intents' folder, each level private to this user (release_chain's own folder check and durable entry)."""
    path = runtime
    for part in parts:
        path = path / part
        chain._private_directory(path)
    return path


def _read_bounded(path: Path, limit: int = FILE_BYTES) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise Refused(f'{path.name} exceeds its bound')
    return raw


def _saved(folder: Path, name: str):
    """A saved intent, read through release_chain's own bounded, owner-checked reader, or None where absent."""
    from .post import Message
    try:
        return Message.from_json(json.dumps(chain._read_json(folder / name)))
    except FileNotFoundError:
        return None


def deliver(runtime: Path, program: str, digest: str, name: str, body: str | None, recipients, *,
            store=None, timely=None) -> bool:
    """Post BODY once to each recipient by an intent saved before publication, and prove it: True only when every
    recipient's stored message is exactly its saved intent. BODY None only finishes intents already saved. A saved
    intent that names another recipient or other words, a stored message that differs, or anything unreadable, is
    no delivery."""
    from .post import SHIP, Message, Store, post_dir
    pairs = recipients_of(recipients)
    if not chain.DIGEST.fullmatch(digest) or not NAME.fullmatch(name):
        raise Refused('a report is saved by its digest and a plain name')
    store = store or Store(runtime)
    folder = _private(runtime, EVIDENCE, program, FOLDER, digest, name)
    lock = os.open(folder / 'lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if timely or name.startswith('alarm-') else 0))
        except BlockingIOError:
            return False
        if name.startswith('alarm-'):
            try:
                posted = chain._read_json(folder / 'posted')
            except FileNotFoundError:
                pass
            else:
                return posted == dict(posted=sorted(label for label, _ in pairs))
        proved = True
        for label, to in pairs:
            if timely and not timely():
                return False
            intent = f'{label}.json'
            try:
                saved = _saved(folder, intent)
                if saved is None and body is not None:
                    prepared = store.prepare('report', SHIP, to, body)
                    chain._durable(folder, intent, json.loads(prepared.to_json()), exclusive=True)
                    saved = _saved(folder, intent)
            except (OSError, ValueError, chain.Unreadable, chain.Oversized):
                return False
            if saved is None:
                proved = False
                continue
            if saved.to != to or saved.sender != SHIP or saved.kind != 'report' or body is not None and saved.body != body:
                return False  # the saved intent is another delivery: it is never rewritten, and nothing more is sent
            try:
                if not post_dir.exists(store.dir / f'{saved.id}.json'):
                    if timely and not timely():
                        return False
                    store.write(saved)
                proved = proved and store.get(saved.id) == saved
            except Exception:
                proved = False  # this recipient waits for a later entry; the others still get their saved intent
        if proved and not os.path.lexists(folder / 'posted'):
            try:
                labels = [label for label, _ in pairs]
                chain._durable(folder, 'posted', dict(posted=sorted(labels) if name.startswith('alarm-') else labels),
                               exclusive=True)
            except FileExistsError:
                pass
        return proved
    finally:
        os.close(lock)


def saved_body(runtime: Path, program: str, digest: str, name: str, recipients) -> str | None:
    """The body of the intents already saved for NAME, where they agree, or None."""
    folder = runtime / EVIDENCE / program / FOLDER / digest / name
    bodies = set()
    for label, _ in recipients_of(recipients):
        try:
            saved = _saved(folder, f'{label}.json')
        except (OSError, ValueError, chain.Unreadable):
            continue
        if saved is not None:
            bodies.add(saved.body)
    return bodies.pop() if len(bodies) == 1 else None


# ---- the rehearsal's report and its translation ---------------------------------------------------------------------

def report_body(program: str, candidate: chain.Artifact, baseline: chain.Artifact, run: str, text: bytes) -> str:
    """The rehearsal report's one message: the run and the sha256 of its report.txt, then that text."""
    return (f'Daily release rehearsal of {program} {candidate.version} beside {baseline.version}, run {run}, report '
            f'sha256 {hashlib.sha256(text).hexdigest()}.\n\n' + text.decode('utf-8', 'replace'))


def saved_run(result, program: str) -> tuple[dict, bytes] | None:
    """The run's own returned RESULT, as a dict, with the bytes of its report.txt, or None: not a result, of another
    program, or saved files that are not exactly what the rehearsal writes for it (Evidence.encoded of asdict(result)
    and of report_text(result)): absent, unreadable, over their bound, of another run or rendered for another result.
    The saved JSON is never rendered again: its keys are sorted, and the report follows the result's own order."""
    try:
        if not isinstance(result, Result) or result.program != program or not isinstance(result.evidence, str):
            return None
        evidence = Path(result.evidence)
        whole = asdict(result)
        saved, text = _read_bounded(evidence / 'result.json'), _read_bounded(evidence / 'report.txt')
        if saved != Evidence.encoded(whole) or text != Evidence.encoded(report_text(result)):
            return None
    except Exception:
        return None
    return whole, text


def _pool_proved(pool) -> bool:
    """The pool read signed in before the live part, at its use on both sides, and after it, in the saved shape."""
    if not isinstance(pool, dict) or set(pool) != {'before', 'at_use', 'after'}:
        return False
    at_use = pool['at_use']
    return (isinstance(at_use, dict) and set(at_use) == set(SIDES)
            and all(isinstance(value, str) and value in VALID_POOL
                    for value in (pool['before'], pool['after'], *at_use.values())))


def _artifact(version: dict | None, bound: chain.Artifact) -> dict | None:
    """A side's artifact as the chain keeps it: verified only where it is the bound one and its live part ran the
    bound bundle."""
    if not isinstance(version, dict) or not isinstance(version.get('identity'), dict):
        return None
    identity = version['identity']
    digest = identity.get('manifest_digest') if identity.get('digest_kind') != 'executable-sha256' else \
        identity.get('executable_sha256')
    live = version.get('live') if isinstance(version.get('live'), dict) else {}
    verified = (identity.get('version') == bound.version and digest == bound.digest
                and live.get('ran_matches') is True)
    return dict(version=identity.get('version'), digest=digest, verified=verified)


def _teardown(cleanup) -> dict | None:
    """The chain's four teardown counts: only from a whole cleanup with no sweep error; a folder the final sweep
    found counts as left. Anything else is None, which is incomplete."""
    if not isinstance(cleanup, dict):
        return None
    after, left = cleanup.get('after'), cleanup.get('left')
    keys = {*chain.TEARDOWN, 'swept_after'}
    if (not isinstance(after, list) or not all(isinstance(entry, dict) for entry in after)
            or any('error' in entry for entry in after) or not isinstance(left, dict) or set(left) != keys
            or not all(type(left[key]) is int and left[key] >= 0 for key in keys)):
        return None
    counts = {key: left[key] for key in chain.TEARDOWN}
    counts['folders'] += left['swept_after']
    return counts


def translate(route: chain.Route, result: dict | None, delivered: bool | None, *, candidate: chain.Artifact,
              baseline: chain.Artifact, contract: str | None) -> dict:
    """A saved rehearsal result in the fields ``release_chain.normalized`` reads; ``judge`` alone decides. A case
    or label the run did not read stays unread, and an oversized held result, which keeps no cases or cleanup, is
    incomplete by construction."""
    if not isinstance(result, dict):
        return dict(cases={}, teardown=None, fence_unchanged=None, delivered=delivered, held='no saved result',
                    candidate=None, baseline=None, code=None, contract=None)
    versions = result.get('versions') if isinstance(result.get('versions'), dict) else {}
    bound = result.get('bound') is not None

    def live_cases(side):
        version = versions.get(side) if isinstance(versions.get(side), dict) else {}
        live = version.get('live') if isinstance(version.get('live'), dict) else {}
        return live.get('cases') if isinstance(live.get('cases'), dict) else {}

    mine, theirs = ({}, {}) if bound else (live_cases('candidate'), live_cases('baseline'))
    cases = {}
    for name, case in mine.items():
        verdict = case.get('verdict') if isinstance(case, dict) else None
        other = theirs.get(name)
        other = other.get('verdict') if isinstance(other, dict) else None
        cases[name] = dict(verdict=verdict,
                           label='unknown' if verdict is None or other is None else
                           'shared' if verdict == other else 'differs')
    code = result.get('code') if isinstance(result.get('code'), dict) else {}
    fence = result.get('fence') if isinstance(result.get('fence'), dict) else {}
    held = result.get('held')
    if held is None and (result.get('live') is not True or result.get('program') != route.program):
        held = f'not a live rehearsal of {route.program}'
    if held is None and not _pool_proved(result.get('pool')):
        held = 'the pool was not proved signed in before, at each use and after the live part'
    return dict(cases=cases, teardown=None if bound else _teardown(result.get('cleanup')),
                fence_unchanged=fence.get('unchanged') if type(fence.get('unchanged')) is bool else None,
                delivered=delivered, held=held,
                candidate=_artifact(versions.get('candidate'), candidate),
                baseline=_artifact(versions.get('baseline'), baseline),
                code=dict(commit=code.get('commit'), tree=code.get('tree')), contract=contract)


# ---- the entry ------------------------------------------------------------------------------------------------------

def _bounded_pairs(recipients):
    pairs = recipients_of(recipients)
    if set(dict(pairs)) != {'engineering', 'captain'} or len({to for _, to in pairs}) != 2:
        raise Refused('a bounded rehearsal needs distinct engineering and captain recipients')
    return pairs


@contextmanager
def alarm_guard(runtime, record):
    """Serialize closure with previously selected alarms. No sender takes the journal lock here."""
    if record.program not in EXPIRING_REHEARSALS or not (record.timing or {}).get('alarms'):
        yield
        return
    folder = _private(runtime, EVIDENCE, record.program, FOLDER, record.digest)
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def alarm_notice(record, stage, token):
    return (f'Daily rehearsal of {record.program} {record.version} (digest {record.digest}) is overdue '
            f'at {stage} under owner {token}. Check the outstanding work before proceeding.')


def check_owners(runtime: Path, program: str, *, recipients, now=None, owner=None, starts=chain.process_start,
                 store=None) -> list[chain.Step]:
    """Before any early return, reconcile completions and finish both immutable intents for each overdue owner."""
    pairs = _bounded_pairs(recipients)
    steps = chain.check_owners(runtime, program, recipients=pairs, now=now or (lambda: datetime.now(UTC)),
                               owner=owner or chain.current_owner(), starts=starts)
    for step in tuple(steps):
        record = step.record
        if record is None or record.stage == chain.EXPIRED or step.action == 'mismatch':
            continue
        for stage, token in record.timing['alarms'].items():
            body = alarm_notice(record, stage, token)
            try:
                with alarm_guard(runtime, record):
                    if program in EXPIRING_REHEARSALS and chain.read(runtime, program, record.digest) != record:
                        steps.append(chain.Step('changed', record))
                        break
                    sent = deliver(runtime, program, record.digest, f'alarm-{stage}-{token}', body, pairs, store=store)
            except (OSError, ValueError, chain.Unreadable, chain.Oversized):
                sent = False
            if not sent:
                steps.append(chain.Step('alarm-pending', record))
    return steps


def attempted(runtime: Path, program: str, digest: str) -> bool:
    """Whether any live attempt of this candidate stands on the ship, by a manual or a daily rehearsal alike and under
    any key, a cut one or one an installed mend has since passed included: a daily entry holds on it, and only the
    crew's manual GO may use a changed key (release_rehearsal._claim). An unreadable folder counts as an attempt."""
    from .release_rehearsal import attempted as any_attempt
    try:
        return any_attempt(runtime, program, digest)
    except OSError:
        return True


def hold_notice(record):
    hold = record.hold or {}
    return (f'The daily rehearsal of {record.program} {record.version} (digest {record.digest[:12]}) held at '
            f'{hold.get("stage")}: {hold.get("reason")}')


def _reporter(runtime, program, pairs, settlement, now, store, *, bounded):
    """Finish the saved rehearsal intents and any distinct keyed hold in one settlement."""
    def report(record, key):
        if not bounded:
            return finish(record, key)
        deadline = chain.rehearsal_deadline(record)
        with settlement(None, deadline=deadline):
            return finish(record, key, timely=lambda: chain._on_time(record, now()))

    def finish(record, key, timely=None):
        # A rehearsal report whose intents were saved before a cut is finished first, from those intents alone. Its
        # failure is never made good by a hold notice: the hold is delivered only when both are.
        body = saved_body(runtime, program, record.digest, REPORT, pairs)
        recovered = body is None or deliver(runtime, program, record.digest, REPORT, body, pairs, store=store, timely=timely)
        if body is not None and recovered and conveyed(record, body):
            return True  # the delivered rehearsal report states every reason of this hold: no second message
        notice = hold_notice(record)
        noticed = deliver(runtime, program, record.digest, f'hold-{key}', notice, pairs, store=store, timely=timely)
        return recovered and noticed

    return report


def report_held(runtime: Path, record: chain.Record, *, recipients, settlement, now=None, owner=None,
                starts=chain.process_start, store=None) -> chain.Step:
    """Finish delivery for this exact bounded rehearsal hold without entering the chain again.

    A hold can precede the rehearsal identity. Neither a current route nor a new claim is needed.
    The caller checks owners separately. A changed journal needs a fresh reading by the caller.
    """
    pairs = _bounded_pairs(recipients)
    if not callable(settlement):
        raise Refused('bounded delivery needs its settlement timer')
    if (not isinstance(record, chain.Record) or not isinstance(record.program, str)
            or not chain.NAME.fullmatch(record.program) or not isinstance(record.digest, str)
            or not chain.DIGEST.fullmatch(record.digest)):
        return chain.Step('unreadable')
    fields = chain._fields(record)
    if not chain._exact_json(fields):
        return chain.Step('unreadable')
    try:
        record = chain._validate(chain._snapshot(fields), record.program, record.digest)
    except ValueError:
        return chain.Step('unreadable')
    if (record.stage != chain.HELD or record.timing is None or record.hold['stage'] not in chain.REHEARSAL_HOLDS
            or 'counted' in record.spend or record.outcome is not None
            or record.timing['recipients'] != dict(pairs)):
        return chain.Step('mismatch', record)
    now = now or (lambda: datetime.now(UTC))
    report = _reporter(runtime, record.program, pairs, settlement, now, store, bounded=True)
    try:
        return chain._report(runtime, record.program, record, report, owner or chain.current_owner(), starts, now,
                             existing_only=True) or chain.Step('changed')
    except FileNotFoundError:
        return chain.Step('changed')
    except OSError:
        return chain.Step('unreadable')


def enter(runtime: Path, route: chain.Route, *, candidate: chain.Artifact, baseline: chain.Artifact, code: dict,
          look: chain.Look, run, contract, recipients, attempting: bool, pool: str | None = None,
          staged: chain.Staged | None = None, now=None, owner=None, starts=chain.process_start,
          store=None, settlement=None, bounded=False) -> chain.Step:
    """One daily entry for one candidate, no further than its rehearsal.

    ``run(candidate, baseline)`` runs the program's live rehearsal once, with no delivery of its own, and returns its
    own Result, whose saved files are then checked against it; ``contract()`` names the fixed case contract the rehearsal is judged under.
    ``attempting``: the program's batch is still qualifying this day, and the entry starts nothing.
    An optional settlement context bounds delivery and rechecks a completed run before the chain accepts it.
    The adapter opts into bounded work on its own route. It must supply settlement(result, deadline=absolute_utc),
    with result None on recovery.
    The caller checks owners separately if it returns before this entry, including on a busy dispatcher."""
    program = route.program
    pairs = recipients_of(recipients)
    if bounded:
        if not route.supports_bounded_rehearsal:
            raise Refused('this route does not support bounded rehearsal')
        now = now or (lambda: datetime.now(UTC))
        checks = check_owners(runtime, program, recipients=pairs, now=now, owner=owner, starts=starts, store=store)
        for step in checks:
            if step.record is None or step.record.digest == candidate.digest and step.action in (
                    'busy', 'overdue', 'unknown', 'clock-unknown', 'mismatch', 'alarm-pending'):
                return step
    if attempting:
        return chain.Step('deferred')
    if bounded and not callable(settlement):
        raise Refused('bounded delivery needs its settlement timer')

    def rehearse(cand, base, begin=None):
        if attempted(runtime, program, cand.digest):
            raise chain.Declined('its one live attempt was already spent by another rehearsal; held for review')
        before = contract()
        result = run(cand, base)
        after = contract()
        saved = saved_run(result, program)
        delivered = None
        if saved is not None:
            if bounded:
                started, deadline = begin()
                context = settlement(result, deadline=deadline)
            else:
                context = settlement(result) if settlement else nullcontext()
            with context:
                delivered = deliver(runtime, program, cand.digest, REPORT,
                                    report_body(program, cand, base, result.run, saved[1]), pairs, store=store,
                                    timely=(lambda: started <= now() < deadline) if bounded else None)
                if settlement and delivered and saved_run(result, program) != saved:
                    raise chain.Declined('the saved rehearsal changed during report delivery')
        return translate(route, saved[0] if saved else None, delivered, candidate=cand, baseline=base,
                         contract=before if before == after else None)

    report = _reporter(runtime, program, pairs, settlement, now, store, bounded=bounded)
    return chain.advance(runtime, route, candidate=candidate, baseline=baseline, code=code, look=look,
                         rehearse=rehearse, report=report, pool=pool, staged=staged, entry='daily', now=now,
                         owner=owner, starts=starts, ceiling=chain.REHEARSED,
                         bounded_recipients=pairs if bounded else None)


def conveyed(record: chain.Record, body: str) -> bool:
    """Whether BODY, the delivered rehearsal report, states every reason of the record's hold. Only the judged end
    of a rehearsal can be stated there, and only by what its rendered text shows: a hold of the run itself, a case
    the candidate did not pass, something left after cleanup, or a changed ship. Anything else, another code or
    contract, an artifact not verified, a report not delivered, or missing evidence, is not in a finished report, and
    the hold gets its own notice."""
    hold = record.hold or {}
    rehearsal = record.rehearsal if isinstance(record.rehearsal, dict) else {}
    reasons = rehearsal.get('reasons')
    if (hold.get('stage') != chain.REHEARSED or not isinstance(reasons, list) or not reasons
            or hold.get('reason') != chain.held_reason(reasons)):
        return False
    head, _, text = body.partition('\n\n')
    if not head.endswith(f'report sha256 {hashlib.sha256(text.encode()).hexdigest()}.'):
        return False
    lines = text.splitlines()
    return bool(lines) and all(_states(reason, lines) for reason in reasons)


def _states(reason, lines: list[str]) -> bool:
    """Whether the rendered report's LINES state one reason of a judged hold."""
    if reason == 'the rehearsal held':
        return ': held: ' in lines[0]
    if reason == 'the ship changed during the rehearsal':
        return 'Ship file, claims and fleet: CHANGED' in lines
    if reason == 'teardown left something behind':
        prefix = 'Left after cleanup: '
        counts = [line[len(prefix):].split(', ') for line in lines if line.startswith(prefix)]
        return len(counts) == 1 and any(item.rsplit(' ', 1)[-1] not in ('0', 'kept') for item in counts[0])
    found = CASE_REASON.fullmatch(reason) if isinstance(reason, str) else None
    if found is None:
        return False
    name, verdict = found.groups()
    start = next((index for index, line in enumerate(lines) if line.startswith('candidate: ')), None)
    for line in lines[start + 1:] if start is not None else ():
        if not line.startswith('  '):
            break  # the candidate's own lines end here
        if line.startswith(f'  {verdict}: ') and name in line[len(verdict) + 4:].split(', '):
            return True
    return False


def live_run(origin, program: str):
    """The live rehearsal ``enter`` runs: once, by manifest digest, with no delivery of its own."""
    from .release_rehearsal import rehearse

    def run(candidate: chain.Artifact, baseline: chain.Artifact):
        return rehearse(origin, program, candidate.digest, baseline.digest, live=True, deliver=None)
    return run

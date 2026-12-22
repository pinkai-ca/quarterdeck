"""One approved diagnostic observation of a release candidate whose single ordinary rehearsal is spent.

The ordinary route is unchanged: LiveGate claims a candidate digest's one live attempt, and a spent attempt refuses
it as before. This route adds one more observation of that same candidate, once, and only on an approval: a stored
message, named by its exact full id, from the ship's declared approver to its declared operator ([release_diagnostic]
in the ship file; without the table the route refuses whole). The approval holds one fixed line that binds:

- the program and the candidate's bundle digest, which must still be the program's current verified candidate;
- the spent ordinary attempt: its claim file's exact bytes (size and sha256), run and time;
- the spent run's cleanup: its receipt file's exact bytes, with 'left' exactly the four counts of
  release_rehearsal.left, each 0, and 'settled' exactly the keys the approval names, each True;
- the installed copy that verifies all this (commit and package digest), and the reviewed script it runs (sha256);
- one interval, at most MAX_INTERVAL long, within which the whole run, its teardown included, must fall.

Only the operator runs it, from the installed copy. Every binding is checked, then checked again under the
diagnostics lock, and one durable reservation is written (O_EXCL, synced) before the script runs: a candidate has
one diagnostic ever, an interrupted one stays spent, and nothing retries. The script gets one DiagnosticGate,
LiveGate's own bind, admit and take with the reservation in place of the ordinary claim, the clock checked again at
the launch and before each paid input. Nothing here counts toward qualification or touches the ordinary attempt,
the program's release state, the qualification state, the ship file or any declaration; the same fence as a
rehearsal's is read before and after. Reconciliation of an interrupted one records what a sweep can prove and
nothing more, never clears the spend and never runs beside an active diagnostic.

Commands, run by the operator with the installed copy's own python:
    python -I -m quarterdeck.release_diagnostic run --ship SHIP --approval ID --script PATH
    python -I -m quarterdeck.release_diagnostic status --ship SHIP --program P --candidate DIGEST
    python -I -m quarterdeck.release_diagnostic reconcile --ship SHIP --program P --candidate DIGEST
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from . import release_rehearsal
from .release_rehearsal import Bundle, Evidence, LiveGate, Refused, Result

DIAGNOSTICS = 'diagnostics'  # under release-rehearsals/<program>/: reservations, closed records and the lock
LOCK = '.lock'
MAX_INTERVAL = timedelta(hours=2)
TEARDOWN_RESERVE = timedelta(minutes=10)  # no launch and no paid input later than this before the interval's end
LEFT_KEYS = ('folders', 'listeners', 'processes', 'sockets')  # release_rehearsal.left's own four counts
MAX_FILE = 256 * 1024  # a claim or a receipt larger than an evidence file's bound is refused unread
SHA = r'[0-9a-f]{64}'
NAME = r'[a-z0-9][a-z0-9.+-]{0,63}'  # release_rehearsal.LABEL
KEY = r'[a-z][a-z0-9_]{0,63}'
PREFIX = 'release-diagnostic '
LINE = re.compile(
    rf'release-diagnostic program=(?P<program>{NAME}) candidate=(?P<candidate>{SHA}) claim=(?P<claim>{SHA}) '
    rf'claim-bytes=(?P<claim_bytes>[1-9][0-9]{{0,6}}) claim-run=(?P<claim_run>{NAME}) '
    rf'claim-at=(?P<claim_at>[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}\+00:00) '
    rf'receipt=(?P<receipt_run>{NAME})/(?P<receipt_file>{NAME}\.json) receipt-sha256=(?P<receipt>{SHA}) '
    rf'receipt-bytes=(?P<receipt_bytes>[1-9][0-9]{{0,6}}) settled=(?P<settled>{KEY}(?:,{KEY})*) '
    rf'installed=(?P<commit>[0-9a-f]{{40}}):(?P<package>{SHA}) script=(?P<script>{SHA}) '
    rf'from=(?P<start>[0-9]{{10}}) until=(?P<end>[0-9]{{10}})')
FULL_ID = re.compile(r'(?:ord|ans)-[0-9]{8}-[0-9]{4}-[a-z0-9][a-z0-9-]*-[0-9a-f]{6}')


@dataclass(frozen=True)
class Approval:
    """The approval's one binding line, parsed; nothing else of its body is read as a binding."""

    id: str
    program: str
    candidate: str
    claim: str
    claim_bytes: int
    claim_run: str
    claim_at: str
    receipt_file: str
    receipt: str
    receipt_bytes: int
    settled: tuple[str, ...]
    commit: str
    package: str
    script: str
    start: datetime
    end: datetime

    def line_digest(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True, default=str).encode()).hexdigest()


def parse(message_id: str, body: str) -> Approval:
    """The one line that begins 'release-diagnostic ': exactly one, matching the fixed form whole."""
    lines = [line.strip() for line in body.splitlines() if line.strip().startswith(PREFIX)]
    if len(lines) != 1:
        raise Refused(f'the approval holds {len(lines)} release-diagnostic lines; exactly one is required')
    found = LINE.fullmatch(lines[0])
    if found is None:
        raise Refused('the approval line does not have the fixed form')
    if found['receipt_run'] != found['claim_run']:
        raise Refused("the receipt does not lie in the spent claim's run")
    settled = tuple(found['settled'].split(','))
    if len(set(settled)) != len(settled):
        raise Refused('the approval names a settled key twice')
    start, end = (datetime.fromtimestamp(int(found[key]), UTC) for key in ('start', 'end'))
    if not start < end or end - start > MAX_INTERVAL:
        raise Refused(f'the approval interval must be positive and at most {MAX_INTERVAL}')
    return Approval(message_id, found['program'], found['candidate'], found['claim'], int(found['claim_bytes']),
                    found['claim_run'], found['claim_at'], found['receipt_file'], found['receipt'],
                    int(found['receipt_bytes']), settled, found['commit'], found['package'], found['script'], start,
                    end)


# -- the bindings ------------------------------------------------------------------------------------------------

def declared(origin):
    """[release_diagnostic], or a refusal: without it the route is off."""
    table = getattr(origin, 'release_diagnostic', None)
    if table is None:
        raise Refused('this ship declares no [release_diagnostic]; the route is off')
    return table


def operator_check(origin, env=os.environ) -> None:
    table = declared(origin)
    if env.get('QD_SEAT') != table.operator:
        raise Refused('only the declared operator carries out a release diagnostic')
    named = env.get('QD_SHIP')
    if named is None or Path(named).resolve() != origin.folder.resolve():
        raise Refused("the operator's ship is not this ship")


def approval(origin, message_id: str) -> Approval:
    """The stored approval by its exact full id, from the declared approver to the declared operator."""
    from . import post
    table = declared(origin)
    if not FULL_ID.fullmatch(message_id or ''):
        raise Refused('the approval is named by its exact full message id')
    try:
        message = post.Store(origin.runtime).get(message_id)
    except Exception:
        raise Refused('the approval is not in the ship\'s store') from None
    if message.id != message_id:
        raise Refused('the approval is named by its exact full message id')
    if message.sender != table.approver or message.to != table.operator or message.kind not in ('order', 'answer'):
        raise Refused('the approval is not an order or answer from the declared approver to the declared operator')
    found = parse(message.id, message.body)
    if message.at.astimezone(UTC) >= found.start:
        raise Refused('the approval was not given before its interval began')
    return found


def clock(found: Approval, stage: str, now=None) -> None:
    """Inside the interval, with the teardown's reserve still ahead for a launch or a paid input."""
    now = now or datetime.now(UTC)
    if now < found.start:
        raise Refused(f'{stage}: the approved interval has not begun')
    reserve = TEARDOWN_RESERVE if stage in ('launch', 'input', 'reservation') else timedelta(0)
    if now > found.end - reserve:
        raise Refused(f'{stage}: too late in the approved interval')


def installed(origin, found: Approval) -> None:
    """The running code is the installed copy the approval names: recorded, usable, its bytes recomputed."""
    from . import copy_state, journal_generation
    import quarterdeck
    try:
        raw = copy_state.read(origin.runtime)
    except (OSError, ValueError):
        raw = None
    fact = copy_state.current(raw if isinstance(raw, dict) else None) or {}
    if not isinstance(raw, dict) or 'pending' not in raw or raw['pending'] is not None:
        raise Refused('the installed copy has an install pending, or no readable state')
    if fact.get('commit') != found.commit or fact.get('package_digest') != found.package:
        raise Refused('the installed copy is not the one the approval names')
    root = origin.runtime / 'venv'
    try:
        package = journal_generation._package(root)
        recomputed = copy_state.package_digest(package)
    except (OSError, ValueError):
        raise Refused('the installed package cannot be read') from None
    if copy_state.usable(root, fact) is not None or recomputed != found.package:
        raise Refused("the installed package's bytes are not the approved ones")
    if Path(quarterdeck.__file__).resolve().parent != package:
        raise Refused('this route runs only from the installed copy')


def _exact(path: Path, size: int, digest: str, what: str) -> bytes:
    """A regular file of this user, not a link, read once by its descriptor: exactly SIZE bytes with DIGEST."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise Refused(f'the {what} is missing or not a plain file') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > MAX_FILE:
            raise Refused(f'the {what} is not a plain file of this user within its bound')
        data = b''
        while chunk := os.read(fd, MAX_FILE + 1 - len(data)):
            data += chunk
            if len(data) > MAX_FILE:
                break
    finally:
        os.close(fd)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise Refused(f'the {what} is not the approved bytes')
    return data


def spent(origin, found: Approval) -> None:
    """The ordinary attempt is spent, as approved, and its run's cleanup is closed, as approved."""
    evidence = origin.runtime / release_rehearsal.EVIDENCE / found.program
    claim = _exact(evidence / 'attempts' / f'{found.candidate}.json', found.claim_bytes, found.claim, 'spent claim')
    try:
        data = json.loads(claim)
    except ValueError:
        raise Refused('the spent claim is not readable') from None
    if not isinstance(data, dict) or data.get('run') != found.claim_run or data.get('at') != found.claim_at:
        raise Refused("the spent claim's run or time is not the approved one")
    receipt = _exact(evidence / found.claim_run / found.receipt_file, found.receipt_bytes, found.receipt, 'receipt')
    try:
        data = json.loads(receipt)
    except ValueError:
        raise Refused('the receipt is not readable') from None
    if not isinstance(data, dict) or data.get('run') != found.claim_run:
        raise Refused("the receipt is not the spent run's")
    left, settled = data.get('left'), data.get('settled')
    if (not isinstance(left, dict) or set(left) != set(LEFT_KEYS)
            or any(type(left[key]) is not int or left[key] != 0 for key in LEFT_KEYS)):
        raise Refused('the receipt does not show the four left counts, each 0')
    if (not isinstance(settled, dict) or set(settled) != set(found.settled)
            or any(settled[key] is not True for key in found.settled)):
        raise Refused('the receipt does not show the approved settled keys, each True')


def current(origin, found: Approval, rehearsal=None) -> Bundle:
    """The program's current verified candidate is still the approved one, and its bundle verifies whole now."""
    path = origin.runtime / 'program-releases' / found.program / 'state.json'
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        raise Refused("the program's release state cannot be read") from None
    candidate = state.get('candidate') if isinstance(state, dict) else None
    if not isinstance(candidate, dict) or candidate.get('bundle_digest') != found.candidate:
        raise Refused('the approved candidate is no longer the current one')
    return release_rehearsal.bind_bundle(origin, found.program, found.candidate, rehearsal)


def script(path: Path, found: Approval, project: Path) -> bytes:
    """The reviewed script, read once: outside the project's worktrees, exactly the approved bytes."""
    if not path.is_absolute() or path.resolve() != path:
        raise Refused('the script is named by its absolute path, with no link in it')
    project = project.resolve()
    for part in path.parents:
        if part == project or project.is_relative_to(part):
            if part == project and path.relative_to(project).parts[0] in ('src', 'tests', 'docs', 'ships'):
                raise Refused("the script lies inside the framework's own tree")
            continue
        if os.path.lexists(part / '.git'):
            raise Refused('the script lies inside a worktree')
    try:
        size = os.lstat(path).st_size
    except OSError:
        raise Refused('the script is missing') from None
    return _exact(path, size, found.script, 'script')


def folder(origin, program: str) -> Path:
    path = origin.runtime / release_rehearsal.EVIDENCE / program / DIAGNOSTICS
    for part in (path.parent.parent, path.parent, path):
        part.mkdir(mode=0o700, exist_ok=True)
        release_rehearsal._private_directory(part)
    return path


def reservation(origin, program: str, candidate: str) -> tuple[Path, Path]:
    where = folder(origin, program)
    return where / f'{candidate}.json', where / f'{candidate}.closed.json'


# -- the run -----------------------------------------------------------------------------------------------------

class DiagnosticGate(LiveGate):
    """LiveGate's own bind, admit and take, for the one approved candidate, with the reservation already taken in
    place of the ordinary claim: admit never claims, and the clock and the bundle are checked again at the launch
    and before every paid input."""

    def __init__(self, authorized: 'Authorized', result: Result):
        super().__init__(authorized.origin, authorized.rehearsal, result, authorized.bundle, None)
        self.authorized = authorized
        self.claimed = True  # the diagnostic's reservation, taken before the script started

    def bind(self, side: str, bundle: Bundle) -> None:
        if side != 'candidate' or bundle.digest != self.candidate.digest:
            raise Refused('a diagnostic observes only its approved candidate')
        super().bind(side, bundle)

    def admit(self, ran) -> None:
        clock(self.authorized.approval, 'launch')
        release_rehearsal.recheck(self.candidate)
        super().admit(ran)

    def take(self, kind: str) -> None:
        clock(self.authorized.approval, 'input')
        super().take(kind)


@dataclass
class Authorized:
    """What the reviewed script receives: the bound candidate, a fresh run and its evidence, and one gate."""

    origin: object
    program: str
    bundle: Bundle
    run: str
    evidence: Evidence
    approval: Approval
    rehearsal: object
    gates: list = field(default_factory=list)

    def gate(self, result: Result) -> DiagnosticGate:
        if self.gates:
            raise Refused('a diagnostic has one gate; a second is never given')
        if result.run != self.run or result.program != self.program or not result.live:
            raise Refused("the gate's result is not this diagnostic's live run")
        self.gates.append(DiagnosticGate(self, result))
        return self.gates[0]


def bindings(origin, message_id: str, path: Path, project: Path, rehearsal=None, env=os.environ):
    """Every binding, in order; any failure refuses whole."""
    operator_check(origin, env)
    found = approval(origin, message_id)
    clock(found, 'reservation')
    installed(origin, found)
    code = script(path, found, project)
    spent(origin, found)
    bundle = current(origin, found, rehearsal)
    return found, code, bundle


def _sync_folder(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(path: Path, value: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_folder(path.parent)


def locked(origin, program: str):
    """The diagnostics lock of PROGRAM, exclusive and never waited for; the open descriptor, or a refusal."""
    fd = os.open(folder(origin, program) / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Refused('a diagnostic of this program is active') from None
    return fd


def run(origin, message_id: str, path: Path, project: Path, *, rehearsal=None, env=os.environ, execute=None) -> dict:
    """Check every binding, reserve once under the lock with every binding checked again, then run the script."""
    found, _, _ = bindings(origin, message_id, path, project, rehearsal, env)
    rehearsal = rehearsal or release_rehearsal.adapter(found.program)
    fd = locked(origin, found.program)
    try:
        found, code, bundle = bindings(origin, message_id, path, project, rehearsal, env)  # again, under the lock
        reserved, closed = reservation(origin, found.program, found.candidate)
        if os.path.lexists(reserved) or os.path.lexists(closed):
            raise Refused('this candidate has had its one diagnostic; it is never repeated')
        name = 'diagnostic-' + secrets.token_hex(6)
        _write_new(reserved, dict(approval=found.id, operator=env.get('QD_SEAT'), run=name,
                                  reserved_at=datetime.now(UTC).isoformat(timespec='seconds'),
                                  line=found.line_digest()))
        before = release_rehearsal.fence(origin)
        authorized = Authorized(origin, found.program, bundle, name, Evidence(origin.runtime, found.program, name),
                                found, rehearsal)
        outcome, returned = 'raised', None
        try:
            returned = (execute or _execute)(code, path, authorized)
            outcome = 'returned'
        finally:
            after = release_rehearsal.fence(origin)
            gate = authorized.gates[0] if authorized.gates else None
            ended = datetime.now(UTC)
            left = returned.get('left') if isinstance(returned, dict) else None
            record = dict(outcome=outcome, run=name, ended_at=ended.isoformat(timespec='seconds'),
                          within_interval=ended <= found.end, gate=gate is not None,
                          admitted=bool(gate and getattr(gate, 'admitted', False)),
                          paid_turns=gate.result.paid_turns if gate else 0,
                          fence_unchanged=after == before,
                          left=left if isinstance(left, dict) and set(left) == set(LEFT_KEYS)
                          and all(type(value) is int for value in left.values()) else None)
            _write_new(closed, record)
        return record
    finally:
        os.close(fd)


def _execute(code: bytes, path: Path, authorized: Authorized):
    """Exactly the bytes read and checked, compiled and run once; the script's observe(authorized) is called once."""
    space = {'__name__': 'release_diagnostic_script', '__file__': str(path)}
    exec(compile(code, str(path), 'exec'), space)
    observe = space.get('observe')
    if not callable(observe):
        raise Refused('the script defines no observe(authorized)')
    return observe(authorized)


def status(origin, program: str, candidate: str) -> str:
    """'none', 'closed: <outcome>', or 'interrupted: spent, needs reconciliation'."""
    reserved, closed = reservation(origin, program, candidate)
    if not os.path.lexists(reserved):
        return 'none'
    if not os.path.lexists(closed):
        return 'interrupted: spent, needs reconciliation'
    try:
        return 'closed: ' + str(json.loads(closed.read_text()).get('outcome'))
    except (OSError, ValueError):
        return 'closed: unreadable'


def reconcile(origin, program: str, candidate: str, env=os.environ, root: Path | None = None) -> dict:
    """An interrupted diagnostic only, by the operator, never beside an active one or an active rehearsal: sweep the
    disposable root, record what that proves, and close it. The spend stays; no new run is permitted."""
    operator_check(origin, env)
    fd = locked(origin, program)
    try:
        reserved, closed = reservation(origin, program, candidate)
        if not os.path.lexists(reserved) or os.path.lexists(closed):
            raise Refused('there is no interrupted diagnostic of this candidate to reconcile')
        root = release_rehearsal.disposable_root(root)
        with release_rehearsal.owned_root(root):
            swept = release_rehearsal.sweep(root)
            others = sorted(entry for entry in os.listdir(root) if entry != LOCK)
        kept = sum(1 for entry in swept if not entry.get('removed'))
        record = dict(outcome='interrupted', reconciled_at=datetime.now(UTC).isoformat(timespec='seconds'),
                      swept=len(swept), kept=kept, root_otherwise_empty=not others,
                      disposables_settled=kept == 0 and not others,
                      processes='unproved', listeners='unproved')  # an interrupted run's processes were never recorded
        _write_new(closed, record)
        return record
    finally:
        os.close(fd)


def main(argv=None) -> int:
    from . import ship as shipmod
    parser = argparse.ArgumentParser(prog='python -m quarterdeck.release_diagnostic')
    verbs = parser.add_subparsers(dest='verb', required=True)
    go = verbs.add_parser('run')
    go.add_argument('--ship', required=True)
    go.add_argument('--approval', required=True)
    go.add_argument('--script', required=True)
    for name in ('status', 'reconcile'):
        verb = verbs.add_parser(name)
        verb.add_argument('--ship', required=True)
        verb.add_argument('--program', required=True)
        verb.add_argument('--candidate', required=True)
    args = parser.parse_args(argv)
    try:
        origin = shipmod.load(Path(args.ship))
        if args.verb == 'run':
            project = origin.folder.parent.parent
            print(json.dumps(run(origin, args.approval, Path(args.script), project)))
        elif args.verb == 'status':
            print(status(origin, args.program, args.candidate))
        else:
            print(json.dumps(reconcile(origin, args.program, args.candidate)))
    except Refused as error:
        print(f'refused: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

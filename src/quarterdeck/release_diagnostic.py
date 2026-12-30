"""One approved diagnostic observation of a release candidate whose single ordinary rehearsal is spent.

The ordinary route is unchanged: LiveGate claims a candidate digest's one live attempt, and a spent attempt refuses
it as before. This route adds one more observation of that same candidate, once, and only on an approval: a stored
message, named by its exact full id, from the ship's declared approver to its declared operator ([release_diagnostic]
in the ship file; without the table the route refuses whole). The approval holds one fixed line that binds:

- the program and the candidate's bundle digest, which must still be the program's current verified candidate;
- the spent ordinary attempt: the exact claim file the rehearsal wrote for it (release_rehearsal._claim's own name:
  <candidate>.<key>.json for an attempt under the installed reader's key, named by the line's claim-key, or
  <candidate>.json for one made before attempts were keyed, where the line names no key), its exact bytes (size and
  sha256), run, time and, for a keyed attempt, the key it records;
- the spent run's cleanup: its receipt file's exact bytes, with 'left' exactly the four counts of
  release_rehearsal.left, each 0, and 'settled' exactly the keys the approval names, each True;
- the installed copy that verifies all this (commit and package digest), and the reviewed script it runs (sha256);
- one interval, at most MAX_INTERVAL long: nothing starts later than TEARDOWN_RESERVE before its end.

Only the operator runs it, from the installed copy. Every binding is checked, then checked again under the
diagnostics lock with the ship file read again, the clock read once more after those reads, and one reservation is
published before the script runs by the release journal's own writer, as release_retest publishes its spend: whole
and synced, linked to its name only where none stands, into the locked folder, then read back exactly, the folder
and its entry in its parent synced too; a cut at any later moment finds the candidate spent. No sync is made here. A
candidate has one diagnostic ever, an interrupted one stays spent, and nothing retries.

The script contract. The reviewed script defines observe(authorized), called once from the exact bytes checked,
compiled with its own compiler flags only and run as a real module registered under a fresh name while it runs. It
calls authorized.launch() once, immediately before its real launch: that check is consumed before it runs, even when
it fails, and reads the approval, the ship's declaration, the operator, the clock, the installed copy and the
current candidate again. It takes its one gate with authorized.gate(result), for this run's own live Result and the
approved candidate only: LiveGate's own bind, admit and take, the reservation in place of the ordinary claim, admit
refused before a passed launch check and refused a second time, the clock read again at admit and before each paid
input. Its teardown may run past the cutoff. It returns a dict whose 'left' holds release_rehearsal.left's counts.

The closure. Whatever the script does, a closed record follows on every path the process survives: what happened
(returned, refused or raised), the launch check, the gate, its admission and paid turns, whether the fence (ship
file, release claims and fleet) is unchanged, the four left counts as returned, and whether it ended inside the
interval. Its verdict is 'clean' only when the script returned after a passed launch check, the fence is unchanged,
all four counts are 0 and it ended in time; otherwise 'held', with each reason. A closed attempt is not a proved
cleanup. A killed run has no closed record: status reads it as spent and unreconciled. Reconciliation, for a
positively identified interrupted run only, never beside an active diagnostic or rehearsal, removes nothing: it
records what the disposable root holds, closes the record as 'held' and never clears the spend.

Commands, run by the operator with the installed copy's own python (run exits 0 only on 'clean'):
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
import types

from . import release_chain, release_rehearsal
from .release_rehearsal import Bundle, Evidence, LiveGate, Refused, Result

DIAGNOSTICS = 'diagnostics'  # under release-rehearsals/<program>/: reservations, closed records and the lock
LOCK = '.lock'
MAX_INTERVAL = timedelta(hours=2)
TEARDOWN_RESERVE = timedelta(minutes=10)  # no launch and no paid input later than this before the interval's end
LEFT_KEYS = ('folders', 'listeners', 'processes', 'sockets')  # release_rehearsal.left's own four counts
MAX_FILE = 256 * 1024  # a claim or a receipt larger than an evidence file's bound is refused unread
STATE_BYTES = 4 * 1024 * 1024  # the program's release state, read whole or refused
SHA = r'[0-9a-f]{64}'
NAME = r'[a-z0-9][a-z0-9.+-]{0,63}'  # release_rehearsal.LABEL
KEY = r'[a-z][a-z0-9_]{0,63}'
PREFIX = 'release-diagnostic '
# A keyed attempt's line names its attempt key right after the claim's time (claim-key=<64 hex>); a line for an
# attempt made before attempts were keyed names none and keeps its form, and its digest, exactly as before.
LINE = re.compile(
    rf'release-diagnostic program=(?P<program>{NAME}) candidate=(?P<candidate>{SHA}) claim=(?P<claim>{SHA}) '
    rf'claim-bytes=(?P<claim_bytes>[1-9][0-9]{{0,6}}) claim-run=(?P<claim_run>{NAME}) '
    rf'claim-at=(?P<claim_at>[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}\+00:00) '
    rf'(?:claim-key=(?P<claim_key>{SHA}) )?'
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
    claim_key: str | None = None  # the spent attempt's key; None for an attempt made before attempts were keyed

    def line_digest(self) -> str:
        """The digest of the parsed binding. A line that names no key digests exactly as it did before keys, so an
        approval and a reservation made then still agree."""
        fields = dict(self.__dict__)
        if fields['claim_key'] is None:
            del fields['claim_key']
        return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()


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
                    end, found['claim_key'])


# -- the bindings ------------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(UTC)


def declaration(origin):
    """[release_diagnostic] as the ship file holds it now, read again from disk."""
    from . import ship as shipmod
    try:
        return shipmod.load(origin.folder).release_diagnostic
    except Exception:
        raise Refused('the ship file cannot be read again') from None


def declared(origin, fresh: bool = False):
    """[release_diagnostic], or a refusal: without it the route is off. FRESH reads the ship file again."""
    table = declaration(origin) if fresh else getattr(origin, 'release_diagnostic', None)
    if table is None:
        raise Refused('this ship declares no [release_diagnostic]; the route is off')
    return table


def operator_check(origin, env=os.environ, fresh: bool = False) -> None:
    table = declared(origin, fresh)
    if env.get('QD_SEAT') != table.operator:
        raise Refused('only the declared operator carries out a release diagnostic')
    named = env.get('QD_SHIP')
    if named is None or Path(named).resolve() != origin.folder.resolve():
        raise Refused("the operator's ship is not this ship")


def approval(origin, message_id: str, fresh: bool = False) -> Approval:
    """The stored approval by its exact full id, from the declared approver to the declared operator."""
    from . import post
    table = declared(origin, fresh)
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
    """Inside the interval, with the teardown's reserve still ahead: every stage that may start something."""
    now = now or _now()
    if now < found.start:
        raise Refused(f'{stage}: the approved interval has not begun')
    if now > found.end - TEARDOWN_RESERVE:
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


def _read(path: Path, what: str, limit: int = MAX_FILE) -> bytes:
    """A regular file of this user, not a link, opened without blocking and read once by its descriptor."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Refused(f'the {what} is missing or not a plain file') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            raise Refused(f'the {what} is not a plain file of this user within its bound')
        data = b''
        while chunk := os.read(fd, limit + 1 - len(data)):
            data += chunk
            if len(data) > limit:
                raise Refused(f'the {what} exceeds its bound')
    except OSError:
        raise Refused(f'the {what} cannot be read') from None
    finally:
        os.close(fd)
    return data


def _exact(path: Path, size: int, digest: str, what: str) -> bytes:
    """Exactly SIZE bytes with DIGEST, read as _read reads."""
    data = _read(path, what)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise Refused(f'the {what} is not the approved bytes')
    return data


def claim_name(found: Approval) -> str:
    """The spent attempt's own file, by the rule release_rehearsal._claim wrote it with: <candidate>.<key>.json under
    the key the approval names, or <candidate>.json where it names none (an attempt made before attempts were keyed).
    Only the name the approval binds: never a guess, a fallback, a listing or today's installed key. Both parts are
    checked against that rule's own form before the name is used."""
    if not re.fullmatch(SHA, found.candidate or '') or (
            found.claim_key is not None and not re.fullmatch(SHA, found.claim_key)):
        raise Refused('the spent claim is named by its full candidate digest and, keyed, its full attempt key')
    return f'{found.candidate}.json' if found.claim_key is None else f'{found.candidate}.{found.claim_key}.json'


def spent(origin, found: Approval) -> None:
    """The ordinary attempt is spent, as approved, and its run's cleanup is closed, as approved."""
    evidence = origin.runtime / release_rehearsal.EVIDENCE / found.program
    name = claim_name(found)
    claim = _exact(evidence / release_rehearsal.ATTEMPTS / name, found.claim_bytes, found.claim, 'spent claim')
    try:
        data = json.loads(claim)
    except ValueError:
        raise Refused('the spent claim is not readable') from None
    if not isinstance(data, dict) or data.get('run') != found.claim_run or data.get('at') != found.claim_at:
        raise Refused("the spent claim's run or time is not the approved one")
    # A keyed claim records its own key, which must be the approved one; a claim made before keys records none.
    if ('key' in data) != (found.claim_key is not None) or data.get('key') != found.claim_key:
        raise Refused("the spent claim's attempt key is not the approved one")
    receipt = _exact(evidence / found.claim_run / found.receipt_file, found.receipt_bytes, found.receipt, 'receipt')
    try:
        data = json.loads(receipt)
    except ValueError:
        raise Refused('the receipt is not readable') from None
    if not isinstance(data, dict) or data.get('run') != found.claim_run:
        raise Refused("the receipt is not the spent run's")
    left, settled = data.get('left'), data.get('settled')
    if not zeros(left):
        raise Refused('the receipt does not show the four left counts, each 0')
    if (not isinstance(settled, dict) or set(settled) != set(found.settled)
            or any(settled[key] is not True for key in found.settled)):
        raise Refused('the receipt does not show the approved settled keys, each True')


def counts(left) -> bool:
    """Exactly release_rehearsal.left's four keys, each an int (never a bool)."""
    return isinstance(left, dict) and set(left) == set(LEFT_KEYS) and all(type(left[key]) is int for key in LEFT_KEYS)


def zeros(left) -> bool:
    return counts(left) and all(left[key] == 0 for key in LEFT_KEYS)


def current(origin, found: Approval, rehearsal=None) -> Bundle:
    """The program's current verified candidate is still the approved one, and its bundle verifies whole now."""
    path = origin.runtime / 'program-releases' / found.program / 'state.json'
    try:
        state = json.loads(_read(path, "program's release state", STATE_BYTES))
    except (Refused, ValueError):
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


def reservation(origin, program: str, candidate: str) -> tuple[Path, Path]:
    """The reservation and closed record paths, after the program label and the full digest are checked; nothing is
    read, made or opened."""
    if not isinstance(program, str) or not re.fullmatch(NAME, program):
        raise Refused('a diagnostic names its program by its label')
    if not isinstance(candidate, str) or not re.fullmatch(SHA, candidate):
        raise Refused('a diagnostic names its candidate by its full bundle digest')
    where = origin.runtime / release_rehearsal.EVIDENCE / program / DIAGNOSTICS
    return where / f'{candidate}.json', where / f'{candidate}.closed.json'


def _private(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refused(f'{path.name} is not a private folder of this user')
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)


def prepared(origin, program: str) -> Path:
    """The diagnostics folder, made if missing under the program's existing evidence folder (the spent claim needs
    it), then synced, with its entry in that parent synced too, by the release journal's own folder sync: every time,
    so a creation a cut left unsynced is made durable before anything runs. Any failure refuses."""
    where = reservation(origin, program, '0' * 64)[0].parent
    try:
        _private(where.parent)
        try:
            os.mkdir(where, 0o700)
        except FileExistsError:
            pass
        _private(where)
        release_chain._fsync_directory(where)
        release_chain._fsync_directory(where.parent)
    except Refused:
        raise
    except OSError as error:
        raise Refused(f'the diagnostics folder cannot be made durable ({type(error).__name__})') from None
    return where


RESERVATION_BYTES = 4096  # the reservation's own reader bound (_reserved), within the journal's RECORD_BYTES


def _identity(where: Path) -> tuple[int, int]:
    """The locked diagnostics folder's device and inode: every record is published into that folder alone."""
    info = os.lstat(where)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refused('the diagnostics folder is not a private folder of this user')
    return info.st_dev, info.st_ino


def _publish(path: Path, value: dict, identity: tuple[int, int] | None,
             limit: int = release_chain.RECORD_BYTES) -> None:
    """Published by the release journal's own writer (release_chain._durable, exclusive, as release_retest publishes
    its spend): whole and synced in a temporary, linked to its name only where no file stands, the locked folder
    (IDENTITY) synced; then read back exactly. Bound by LIMIT as well as the journal's own. Before the name appears
    nothing is published; once it appears the record stands, so any later failure raises and is treated as spent."""
    if len(release_chain.canonical(value)) + 1 > limit:  # the journal writes its canonical form and one newline
        raise Refused('the record exceeds its bound')
    release_chain._durable(path.parent, path.name, value, exclusive=True, expected=identity)
    try:
        found = release_chain._read_json(path)
    except Exception:
        raise Refused('the record cannot be read back') from None
    if not release_chain._same(found, value):
        raise Refused('the record read back is not the one written')


def locked(where: Path):
    """The diagnostics lock in WHERE, exclusive and never waited for; the open descriptor, or a refusal."""
    try:
        fd = os.open(where / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        raise Refused('the diagnostics lock cannot be opened') from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused('the diagnostics lock is not a plain file')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Refused('a diagnostic of this program is active') from None
    except BaseException:
        os.close(fd)
        raise
    return fd


# -- the run -----------------------------------------------------------------------------------------------------

class DiagnosticGate(LiveGate):
    """LiveGate's own bind, admit and take, for the one approved candidate, with the reservation already taken in
    place of the ordinary claim: admit never claims, needs the passed launch check, is given once, and reads the
    clock and the bundle again; take reads the clock again before every paid input."""

    def __init__(self, authorized: 'Authorized', result: Result):
        super().__init__(authorized.origin, authorized.rehearsal, result, authorized.bundle, None)
        self.authorized = authorized
        self.claimed = True  # the diagnostic's reservation, taken before the script started
        self.admissions = 0

    def bind(self, side: str, bundle: Bundle) -> None:
        if side != 'candidate' or bundle.digest != self.candidate.digest:
            raise Refused('a diagnostic observes only its approved candidate')
        super().bind(side, bundle)

    def admit(self, ran) -> None:
        if self.authorized.launches != ['passed']:
            raise Refused('a diagnostic admits only after its one launch check passed')
        if self.admissions:
            raise Refused('a diagnostic admits its launch once')
        self.admissions += 1  # spent before the checks: a refused admission is never tried again
        clock(self.authorized.approval, 'admit')
        release_rehearsal.recheck(self.candidate)
        super().admit(ran)

    def take(self, kind: str) -> None:
        clock(self.authorized.approval, 'input')
        super().take(kind)


@dataclass
class Authorized:
    """What the reviewed script receives: the bound candidate, a fresh run and its evidence, one launch check and one
    gate."""

    origin: object
    program: str
    bundle: Bundle
    run: str
    evidence: Evidence
    approval: Approval
    rehearsal: object
    env: object = None
    gates: list = field(default_factory=list)
    launches: list = field(default_factory=list)

    def launch(self) -> None:
        """Immediately before the script's real launch, once: consumed before it checks, so a failed check is never
        tried again. The approval, the ship's declaration, the operator, the clock, the installed copy and the
        current candidate are read again."""
        if self.launches:
            raise Refused('a diagnostic launches once')
        self.launches.append('attempted')
        operator_check(self.origin, self.env if self.env is not None else os.environ, fresh=True)
        found = approval(self.origin, self.approval.id, fresh=True)
        if found.line_digest() != self.approval.line_digest():
            raise Refused('the approval changed since the reservation')
        installed(self.origin, found)
        bundle = current(self.origin, found, self.rehearsal)
        if bundle.digest != self.bundle.digest:
            raise Refused('the candidate changed since the reservation')
        clock(found, 'launch')  # last: the slower checks above cannot make a passed check late
        self.launches[0] = 'passed'

    def gate(self, result: Result) -> DiagnosticGate:
        if self.gates:
            raise Refused('a diagnostic has one gate; a second is never given')
        if result.run != self.run or result.program != self.program or not result.live:
            raise Refused("the gate's result is not this diagnostic's live run")
        self.gates.append(DiagnosticGate(self, result))
        return self.gates[0]


def bindings(origin, message_id: str, path: Path, project: Path, rehearsal=None, env=os.environ, fresh=False):
    """Every binding, in order; any failure refuses whole."""
    operator_check(origin, env, fresh)
    found = approval(origin, message_id, fresh)
    clock(found, 'reservation')
    installed(origin, found)
    code = script(path, found, project)
    spent(origin, found)
    bundle = current(origin, found, rehearsal)
    return found, code, bundle


def verdict(record: dict) -> tuple[str, list[str]]:
    """'clean' only when everything closed is proved; otherwise 'held' with each reason."""
    reasons = []
    if record['outcome'] != 'returned':
        reasons.append(f"the script {record['outcome']}")
    if record['launch'] != 'passed':
        reasons.append('no launch check passed')
    if not record['fence_unchanged']:
        reasons.append('the ship file, the release claims or the fleet changed')
    if record['left'] is None:
        reasons.append('the cleanup was not shown')
    elif not zeros(record['left']):
        reasons.append('the cleanup left something')
    if not record['within_interval']:
        reasons.append('it ended after the approved interval')
    return ('held' if reasons else 'clean'), reasons


def run(origin, message_id: str, path: Path, project: Path, *, rehearsal=None, env=os.environ, execute=None) -> dict:
    """Check every binding, reserve once under the lock with every binding checked again, then run the script."""
    found, _, _ = bindings(origin, message_id, path, project, rehearsal, env)
    rehearsal = rehearsal or release_rehearsal.adapter(found.program)
    where = prepared(origin, found.program)
    fd = locked(where)
    try:
        identity = _identity(where)
        found, code, bundle = bindings(origin, message_id, path, project, rehearsal, env, fresh=True)  # again
        reserved, closed = reservation(origin, found.program, found.candidate)
        if os.path.lexists(reserved) or os.path.lexists(closed):
            raise Refused('this candidate has had its one diagnostic; it is never repeated')
        clock(found, 'reservation')  # once more, after the reads above
        name = 'diagnostic-' + secrets.token_hex(6)
        _publish(reserved, dict(approval=found.id, operator=env.get('QD_SEAT'), run=name,
                                reserved_at=_now().isoformat(timespec='seconds'), line=found.line_digest()),
                 identity, RESERVATION_BYTES)
        before = release_rehearsal.fence(origin)
        authorized = Authorized(origin, found.program, bundle, name, Evidence(origin.runtime, found.program, name),
                                found, rehearsal, env)
        outcome, returned = 'raised', None
        try:
            clock(found, 'execution')  # last, after the reservation was read back, before the script
            returned = (execute or _execute)(code, path, authorized)
            outcome = 'returned'
        except Refused:
            outcome = 'refused'
            raise
        finally:
            after = release_rehearsal.fence(origin)
            gate = authorized.gates[0] if authorized.gates else None
            ended = _now()
            left = returned.get('left') if isinstance(returned, dict) else None
            record = dict(outcome=outcome, run=name, ended_at=ended.isoformat(timespec='seconds'),
                          within_interval=ended <= found.end,
                          launch=authorized.launches[0] if authorized.launches else 'not-taken',
                          gate=gate is not None, admitted=bool(gate and getattr(gate, 'admitted', False)),
                          paid_turns=gate.result.paid_turns if gate else 0, fence_unchanged=after == before,
                          left=left if counts(left) else None)
            record['verdict'], record['reasons'] = verdict(record)
            _publish(closed, record, identity)
        return record
    finally:
        os.close(fd)


SCRIPT_MODULE = 'quarterdeck_release_diagnostic_script_'


def _execute(code: bytes, path: Path, authorized: Authorized):
    """Exactly the bytes read and checked, compiled on their own (no future flag of this module is inherited) and run
    once as a real module registered under its own fresh name while it runs, so what reads a class's module (a
    dataclass's postponed annotations) finds it; observe(authorized) is called once. sys.modules is restored on every
    exit."""
    name = SCRIPT_MODULE + secrets.token_hex(6)
    module = types.ModuleType(name)
    module.__file__ = str(path)
    if name in sys.modules:
        raise Refused('the script module name is taken')
    sys.modules[name] = module
    try:
        exec(compile(code, str(path), 'exec', dont_inherit=True), module.__dict__)
        observe = module.__dict__.get('observe')
        if not callable(observe):
            raise Refused('the script defines no observe(authorized)')
        return observe(authorized)
    finally:
        if sys.modules.get(name) is module:
            del sys.modules[name]


RESERVED_KEYS = {'approval', 'operator', 'run', 'reserved_at', 'line'}
RUN = re.compile(r'diagnostic-[0-9a-f]{12}')


def _reserved(path: Path) -> dict | None:
    """The reservation, positively identified, or None: a record that cannot be read whole stays spent."""
    try:
        data = json.loads(_read(path, 'reservation', 4096))
    except (Refused, ValueError):
        return None
    if (not isinstance(data, dict) or set(data) != RESERVED_KEYS or not isinstance(data['run'], str)
            or not RUN.fullmatch(data['run']) or not all(isinstance(value, str) for value in data.values())):
        return None
    return data


def _unheld(where: Path) -> bool | None:
    """Whether no process holds the diagnostics lock: True when a shared lock is had at once (and let go), False when
    one is held, None when the lock file is absent or not a plain file. Nothing is made or written."""
    try:
        fd = os.open(where / LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def status(origin, program: str, candidate: str) -> str:
    """Read only: 'none'; 'closed: <outcome>, <verdict>'; for a reservation with no closed record, 'active: spent'
    while its run holds the lock, 'interrupted: spent, needs reconciliation' only when no process holds it, else
    'unclosed: spent, not proved interrupted'; 'uncertain: spent' for a record that cannot be read whole."""
    reserved, closed = reservation(origin, program, candidate)
    if not os.path.lexists(reserved):
        return 'uncertain: spent' if os.path.lexists(closed) else 'none'
    if _reserved(reserved) is None:
        return 'uncertain: spent'
    if not os.path.lexists(closed):
        unheld = _unheld(reserved.parent)
        if unheld is False:
            return 'active: spent'
        return 'interrupted: spent, needs reconciliation' if unheld else 'unclosed: spent, not proved interrupted'
    try:
        data = json.loads(_read(closed, 'closed record'))
        return f"closed: {data['outcome']}, {data['verdict']}"
    except (Refused, ValueError, KeyError, TypeError):
        return 'uncertain: spent'


def _kind(path: Path) -> str:
    """'absent' (proved by lstat), 'folder' (a real folder of this user, not a link), or 'unsuitable'."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 'absent'
    except OSError:
        return 'unsuitable'
    return 'folder' if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() else 'unsuitable'


def _listing(path: Path) -> list[str] | None:
    try:
        return os.listdir(path)
    except OSError:
        return None


def reconcile(origin, program: str, candidate: str, env=os.environ, base: Path | None = None) -> dict:
    """A positively identified interrupted diagnostic only, by the operator, never beside an active diagnostic or
    rehearsal. It removes nothing: it records what the disposable root holds, a count only from a real listing or a
    proved absence and 'unknown' otherwise, closes the record as 'held' and leaves the spend."""
    reserved, closed = reservation(origin, program, candidate)
    operator_check(origin, env, fresh=True)
    if not os.path.isdir(reserved.parent) or os.path.islink(reserved.parent):
        raise Refused('there is no interrupted diagnostic of this candidate to reconcile')
    fd = locked(reserved.parent)
    try:
        identity = _identity(reserved.parent)
        if os.path.lexists(closed) or _reserved(reserved) is None:
            raise Refused('there is no positively identified interrupted diagnostic of this candidate to reconcile')
        root = (base or Path('/tmp')) / f'{release_rehearsal.ROOT_PREFIX}{os.getuid()}'
        disposables = records = 'unknown'
        kind = _kind(root)
        if kind == 'absent':
            disposables = records = 0
        elif kind == 'folder':
            with release_rehearsal.owned_root(root):  # refused while a rehearsal owns it: never beside one
                names = _listing(root)
                if names is not None:
                    disposables = sum(1 for name in names
                                      if name.startswith((release_rehearsal.STARTUP_PREFIX, release_rehearsal.LIVE_PREFIX)))
                servers = root / release_rehearsal.SERVERS
                found = _kind(servers)
                if found == 'absent':
                    records = 0
                elif found == 'folder' and (listed := _listing(servers)) is not None:
                    records = len(listed)
        record = dict(outcome='interrupted', reconciled_at=_now().isoformat(timespec='seconds'),
                      disposables_present=disposables, server_records_present=records,
                      processes='unproved', listeners='unproved', verdict='held',
                      reasons=['the run was interrupted; its processes were never recorded'])
        _publish(closed, record, identity)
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
            record = run(origin, args.approval, Path(args.script), origin.folder.parent.parent)
            print(json.dumps(record))
            return 0 if record['verdict'] == 'clean' else 1
        if args.verb == 'status':
            print(status(origin, args.program, args.candidate))
        else:
            print(json.dumps(reconcile(origin, args.program, args.candidate)))
    except Refused as error:
        print(f'refused: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

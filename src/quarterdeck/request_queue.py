"""One owner for queued seat requests, their visible waits and terminal answers.

Readers never acquire the writer lock or create files. Writers serialize claim,
dispatch and settlement with cancellation and direct-request supersession.
"""

from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from . import durable, post, post_dir
from .ship import ShipError


SEAT_KINDS = frozenset({'relaunch', 'recover', 'stall-restart', 'control', 'select', 'stop', 'submit', 'press', 'type', 'set-aside', 'refresh',
                        'hold-program', 'release-move', 'release-catch-up', 'release-settle', 'release-depart', 'release-restart-canary'})
# A refresh is never applied after its window and its row offers no cancel: no command cancels it, by any way.
UNCANCELLABLE = frozenset({'refresh'})
SUPERSEDING_KINDS = frozenset({'relaunch', 'select'})
# Taken between duties as well as by the full step. A refresh is among them: it is refused unless taken at the first
# pause between duties after its filing (handoff_refresh), and the full step comes round only once a pass.
QUICK_KINDS = frozenset({'submit', 'resend', 'refresh'})
# A seat's own relaunch request, filed with the proof enqueue records, is taken between duties too, so a message
# that opens a turn just after the asking turn ends cannot supersede it: it is decided at that turn's proved end, by
# every check of the full step (service.relaunch_request). Any other relaunch waits for the full step, as before.
# The service checks the caller and seat before taking an interactive act between duties.
# Dispatch still makes the whole decision from current evidence, just as in the full step.
INTERACTIVE = frozenset({'press', 'type'})
# An explicit stall restart, and the desk's recovery whose request binds a stall, is decided at its first handling
# within its answer time or refused (stalled_restart). So it is taken between duties too, by every check of its act as
# in the full step, and, like a refresh, never ahead of an earlier request for its seat. A recovery with no stall
# bound waits for the full step, as before.
STALL_KINDS = frozenset({'stall-restart', 'recover'})
QUICK_SCAN = QUICK_KINDS | {'relaunch'} | INTERACTIVE | STALL_KINDS


def request_name(kind, now):
    if kind in INTERACTIVE:
        return secrets.token_hex(16)  # even two completed acts by one process in the same second have distinct ids
    return f'{now.strftime("%H%M%S")}-{kind}-{os.getpid()}'


def act_timing(path, kind, phase, *, at=None):
    """A common clock across client and service. Never copy arbitrary filenames, payloads or replies to the log."""
    if kind not in INTERACTIVE:
        return
    from .servicectl import append_log
    try:
        identifier = hashlib.sha256(os.fsencode(path.name)).hexdigest()[:32]
        append_log(path.parent.parent, 'request-timing', request=identifier, kind=kind, phase=phase,
                   at=(at or datetime.now(timezone.utc)).isoformat(timespec='microseconds'))
    except OSError:
        pass  # a log failure cannot change the fate of a published request or its answer


def quick(data, meta) -> bool:
    """Whether the quick lane between duties takes this request: a quick kind, or a seat's own relaunch request,
    claimed so by the metadata enqueue wrote (its caller is the seat, with an own proof), and no program pin. Whether
    that proof holds for the launch the seat still runs is decided at dispatch, as in the full step."""
    kind = data.get('kind') if isinstance(data, dict) else None
    if kind in QUICK_KINDS:
        return True
    if kind in STALL_KINDS:
        return (isinstance(data.get('seat'), str)
                and (kind == 'stall-restart' or isinstance(meta, dict) and isinstance(meta.get('stall'), dict)))
    return (kind == 'relaunch' and isinstance(meta, dict) and isinstance(data.get('seat'), str)
            and meta.get('caller') == data['seat'] and isinstance(meta.get('own'), dict)
            and data.get('program_pin') is None)
NOTICE_RECEIPTS = 'request-notices.json'  # canonical trusted file; service alone writes it
SELECTION_INTERRUPTED = 'unknown: interrupted by a service stop'
LEGACY_RESTART_SETTLEMENT = 'settled without applying: the service that claimed it restarted'
RESTART_SETTLEMENT = ('outcome unknown: the service that claimed this request ended and no recorded answer was found. '
                      'The request is retired and will not run again. Check whether it took effect before asking again.')
CANCEL_ID = re.compile(r'[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*')


def arrival_paths(runtime, *, kinds=None):
    """One in-memory scan, yielding after each file, then paths in arrival order.

    The caller may pause between yields; no writer lock spans that pause. Files
    remain the only queue. A missing or malformed entry still has its ordinary
    dispatch/error path in the full request step.
    """
    ordered, unranked = [], []
    folder = runtime / 'requests'
    try:
        paths = list(folder.iterdir()) if kinds is None else folder.glob('*.json')
    except FileNotFoundError:
        return  # the queue is created on demand
    for path in paths:
        if not path.name.endswith('.json'):
            continue
        try:
            if kinds is None or load(path).get('kind') in kinds:
                try:
                    at = datetime.fromisoformat(created(path, metadata(path)))
                except (OSError, ValueError, TypeError, ShipError):
                    # Preserve a named error through the ordinary writer; sorting
                    # never settles or silently discards an unreadable request.
                    at = datetime.min.replace(tzinfo=timezone.utc)
                ordered.append((at, path.stat().st_mtime_ns, path.name, path))
        except (OSError, ValueError, TypeError, ShipError):
            if kinds is None:
                # The full writer still owns this path and its named outcome;
                # an unreadable sort key never discards or authorizes it.
                unranked.append(path)
            # Unknown kinds/order stay out of the duty-boundary slice.
        yield None  # directory/file inspection is one cooperative scan unit
    for _, _, _, path in sorted(ordered):
        yield path
    yield from unranked


class RequestHold(ShipError):
    """Unproved request ordering is a visible wait, never a failed-request retirement."""

    def __init__(self, dimension, reason):
        super().__init__(reason)
        self.dimension = dimension


def launch_binding(seat):
    launched = seat.launched()
    if launched is None:
        return None
    return dict(pane=launched.pane, pid=launched.pid, at=launched.at, harness=launched.harness,
                start=getattr(launched, 'start', None))


NOT_OWN = 'not the seat\'s own'
ANCESTRY_HOPS = 256  # far deeper than any shell, program and tool chain under a pane


def _parent(pid):
    """A process's parent, from /proc, or None when it cannot be read."""
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return int(fields[1])
    except (OSError, IndexError, ValueError, UnicodeError):
        return None


def own_proof(seat_name, origin):
    """The filing process's proof that it descends from the seat's own pane process, read from /proc now.

    The pane process is the launch's recorded pid with its recorded start time, so a reused pid never counts. A
    request that names the seat as its own caller is filed only with this proof; anything else is refused, with
    the reason, and nothing is filed.
    """
    from .seat import process_start
    if not isinstance(origin, dict) or type(origin.get('pid')) is not int or not origin.get('start'):
        raise ShipError(f'{seat_name}: refused as {NOT_OWN}: its launch records no pane process and start time to '
                        'prove the caller by; no request filed')
    pane, start = origin['pid'], origin['start']
    filer = os.getpid()
    hop = filer
    for _ in range(ANCESTRY_HOPS):
        if hop is None or hop <= 0:
            break
        if hop == pane:
            if process_start(hop) != start:
                break  # the pid is reused by a process with another start
            return dict(pane=pane, pane_start=start, filer=filer, filer_start=process_start(filer))
        if hop == 1:
            break
        hop = _parent(hop)
    raise ShipError(f'{seat_name}: refused as {NOT_OWN}: the filing process {filer} does not descend from '
                    f'{seat_name}\'s pane process {pane} started at {start}; no request filed')


def proved_own(seat_name, data, origin):
    """Whether a request is the seat's own: it names the seat as its caller, and was filed with the proof that its
    filer descended from the pane process of the launch the seat still runs."""
    proof = data.get('own')
    return (data.get('caller') == seat_name and isinstance(proof, dict) and isinstance(origin, dict)
            and data.get('origin') == origin and proof.get('pane') == origin.get('pid')
            and proof.get('pane_start') is not None and proof.get('pane_start') == origin.get('start'))


@contextmanager
def coordination(runtime, *, wait=True):
    """Bound CLI admission; service passes defer immediately when another owner is busy."""
    folder = runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    from . import ship_locks
    path = ship_locks.path(runtime, 'request.lock')  # hidden from every jail
    ship_locks.prepare(path)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ShipError('request coordination is not a regular file; retained')
        from .servicectl import ANSWER_SECONDS
        deadline = time.monotonic() + ANSWER_SECONDS
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not wait:
                    yield False
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ShipError('request owner is busy; coordination wait expired; nothing applied') from None
                time.sleep(min(0.05, remaining))
        current = path.lstat()
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise ShipError('request coordination changed; retained')
        yield True
    finally:
        os.close(descriptor)


def load(path):
    return _payload(path.read_text())


def _payload(raw):
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get('kind'), str):
        raise ShipError('request payload unsupported; retained')
    return data



def notice_path(runtime, seat):
    """Only the service's canonical trusted receipt file, never a filed request."""
    from . import trusted_files
    if (not isinstance(seat, str) or not seat or Path(seat).name != seat
            or seat.startswith('.') or '\\' in seat or not seat.isprintable()):
        raise ShipError('notice seat name unsupported')
    return trusted_files.path(runtime, seat, NOTICE_RECEIPTS)


def notice_stamp(runtime, seat):
    try:
        info = notice_path(runtime, seat).lstat()
    except FileNotFoundError:
        return (None,)
    if not stat.S_ISREG(info.st_mode):
        raise ShipError('notice receipt is not a regular file')
    return ((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode),)


def notice_records(runtime, seat):
    """Read-only terminal evidence; an absent receipt proves no completion."""
    try:
        data = json.loads(notice_path(runtime, seat).read_text())
    except FileNotFoundError:
        return {}
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
            or set(data) != {'version', 'receipts'} or not isinstance(data['receipts'], dict)):
        raise ShipError('notice receipts unsupported')
    for key, row in data['receipts'].items():
        if (not isinstance(row, dict) or set(row) != {'request', 'seat', 'notice', 'state', 'at', 'stamp'}
                or row['seat'] != seat or row['notice'] != key or not isinstance(key, str) or not key
                or not isinstance(row['request'], str) or not row['request']
                or row['state'] not in ('applied', 'withdrawn', 'retired')
                or not isinstance(row['stamp'], list) or len(row['stamp']) != 6
                or any(type(value) is not int for value in row['stamp'])
                or not isinstance(row['at'], str) or datetime.fromisoformat(row['at']).tzinfo is None):
            raise ShipError('notice receipt record unsupported')
    return data['receipts']


def notice_state(runtime, identifier, seat, notice, *, records=None):
    records = notice_records(runtime, seat) if records is None else records
    row = records.get(notice)
    return row['state'] if row is not None and row['request'] == identifier and row['seat'] == seat else None


def record_notice_completion(path, data, meta, state):
    """Service-only completion writer. Clients leave a terminal intent for that service."""
    if data.get('kind') != 'relaunch' or not isinstance(meta.get('told'), str) or not meta['told']:
        return
    from . import post_dir, post_notices, trusted_files
    notice, seat = meta['told'], data.get('seat')
    if Path(notice).name != notice or notice in ('.', '..'):
        raise ShipError('notice name unsupported')
    runtime = path.parent.parent
    try:
        message = post.Message.from_json(post_dir.read_text(runtime / 'post' / 'store' / (notice + '.json')))
    except FileNotFoundError:
        return  # no published notice to bind; never invent a settlement
    if (message.id != notice or message.to != seat or post_notices.held_request(message) != path.stem
            or state not in ('applied', 'withdrawn', 'retired')):
        return  # only the service's exact notice about this request can acquire evidence
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ShipError('notice request is not a regular file')
    stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode]
    records = notice_records(runtime, seat)
    old = records.get(notice)
    if old is not None and (old['request'], old['stamp']) == (path.stem, stamp):
        return  # a previous pass already recorded the outcome for this exact request
    records[notice] = dict(request=path.stem, seat=seat, notice=notice, state=state,
                           at=post.now().isoformat(), stamp=stamp)
    trusted_files.make(runtime, seat)
    durable.replace_file(notice_path(runtime, seat), json.dumps(dict(version=1, receipts=records), sort_keys=True)+'\n')


def prune_notice_records(runtime, seat, launched, *, records):
    """Service-only pruning; a canonical later launch already settles every removed notice."""
    if launched is None:
        return
    kept = {key: row for key, row in records.items() if not datetime.fromisoformat(row['at']) < launched}
    if len(kept) == len(records):
        return
    path = notice_path(runtime, seat)
    if kept:
        durable.replace_file(path, json.dumps(dict(version=1, receipts=kept), sort_keys=True)+'\n')
    else:
        path.unlink()


def created(path, data):
    raw = data.get('created_at')
    if raw is None:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    at = datetime.fromisoformat(raw)
    if at.tzinfo is None:
        raise ValueError('request time has no timezone')
    return at.isoformat()


def state_path(path):
    return path.parent.parent / 'request-state' / path.with_suffix('.state').name


def metadata(path):
    try:
        return _metadata(state_path(path).read_text())
    except FileNotFoundError:
        return dict(version=1, created_at=created(path, {}))


def _metadata(raw):
    return _metadata_fields(json.loads(raw))


def _metadata_fields(data):
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
        raise ShipError('request metadata unsupported; retained')
    return data


def save_metadata(path, data):
    target = state_path(path)
    data.setdefault('version', 1)
    if 'created_at' not in data:
        data['created_at'] = created(path, {})
    text = json.dumps(data, sort_keys=True) + '\n'
    if target.exists() and target.read_text() == text:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def clear_metadata(path):
    target = state_path(path)
    target.unlink(missing_ok=True)


def acknowledged(path):
    """Client acknowledgment must never wait for or replace its complete answer."""
    try:
        if not path.exists():
            clear_metadata(path)
    except OSError:
        pass  # service settlement also retires metadata; answer delivery stays unchanged


def claimed(path):
    try:
        path.with_suffix('.claimed').lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def claim(path, raw, meta):
    """Keep the immutable payload claim, with its process identity recorded first."""
    from .servicectl import process_start
    from . import selection_outcome
    if 'selection' in meta or selection_outcome.REQUEST.fullmatch(path.stem):
        selection_outcome.before_claim(path, raw, meta)
    pid = os.getpid()
    meta['claim_owner'] = dict(pid=pid, start=process_start(pid),
                               digest=hashlib.sha256(raw.encode()).hexdigest())
    save_metadata(path, meta)
    durable.replace_file(path.with_suffix('.claimed'), raw)


def _claim_owner(meta, raw):
    owner = meta.get('claim_owner')
    if (isinstance(owner, dict) and type(owner.get('pid')) is int and owner['pid'] > 0
            and isinstance(owner.get('start'), str) and owner['start'].isdigit()
            and owner.get('digest') == hashlib.sha256(raw).hexdigest()):
        return owner
    return None


def owns_control_claim(path, meta):
    """Check the process owning the request. The continuation separately checks the claim's bytes and binding."""
    from .servicectl import process_start
    try:
        owner = _claim_owner(meta, path.read_bytes())
    except OSError:
        return False
    pid = os.getpid()
    return owner is not None and owner['pid'] == pid and owner['start'] == process_start(pid)


def stale_claim(path, meta=None, *, service_start=None):
    """Only the exact claim's proved-ended process can be settled; unknown stays held."""
    from .shutdown import process_gone
    try:
        if claimed(path) is not True:
            return False
        meta = metadata(path) if meta is None else meta
        claim = path.with_suffix('.claimed')
        raw = claim.read_bytes()
        if raw != path.read_bytes():
            return False
        if 'claim_owner' not in meta:
            # Only startup's newly owned lock supplies this wall-clock boundary.
            # Never infer a departed owner from an old mtime or a caller's PID.
            if service_start is None:
                return False
            info = claim.lstat()
            return (stat.S_ISREG(info.st_mode) and info.st_dev == service_start['device']
                    and 0 < info.st_ctime_ns < service_start['ctime_ns'] - post.POST_TIMESTAMP_TICK_NS)
        owner = _claim_owner(meta, raw)
        return owner is not None and process_gone(owner)
    except (OSError, ValueError, TypeError, ShipError):
        return False


def control_continuation(path, data=None, meta=None):
    """Only the original immutable payload/claim can resume its own consumed control."""
    from .control_confirmation import Continuation
    data = load(path) if data is None else data
    meta = metadata(path) if meta is None else meta
    if 'control_confirmation' not in meta:
        return None
    state = Continuation.from_metadata(meta['control_confirmation'])
    origin = state.origin
    launch, inputs, record = (origin.get(key) for key in ('launch', 'inputs', 'record'))
    digest = lambda value: (isinstance(value, str) and len(value) == 64
                            and all(char in '0123456789abcdef' for char in value))
    if (state.control not in {'model', 'effort'} or not isinstance(launch, dict) or not isinstance(inputs, dict)
            or not isinstance(record, dict) or not isinstance(origin.get('declaration'), list)
            or len(origin['declaration']) != 3 or not isinstance(record.get('display'), dict)
            or any(key not in inputs for key in ('record', 'device', 'inode', 'input_count', 'inputs_digest'))
            or any(key not in record for key in ('path', 'device', 'inode'))
            or any(not isinstance(launch.get(key), str) or not launch[key] for key in ('pane', 'at', 'harness'))
            or type(launch.get('pid')) is not int or launch['pid'] <= 0
            or type(record.get('offset')) is not int or record['offset'] < 0
            or not digest(record.get('prefix'))):
        raise ShipError('control continuation provenance unknown; retained without retyping')
    bound_record = (isinstance(record.get('path'), str) and bool(record['path'])
                    and all(type(record.get(key)) is int and record[key] >= 0 for key in ('device', 'inode')))
    pinned_inputs = (isinstance(inputs.get('record'), str) and bool(inputs['record'])
                     and all(type(inputs.get(key)) is int and inputs[key] >= 0
                             for key in ('device', 'inode', 'input_count'))
                     and digest(inputs.get('inputs_digest')) and bound_record
                     and record['path'] == inputs['record']
                     and all(record[key] == inputs[key] for key in ('device', 'inode')))
    first_inputs = (inputs.get('record') is None and inputs.get('device') is None and inputs.get('inode') is None
                    and type(inputs.get('input_count')) is int and inputs['input_count'] == 0
                    and inputs.get('inputs_digest') == hashlib.sha256(json.dumps([]).encode()).hexdigest()
                    and inputs.get('launch') == launch and record.get('first_record_launch') == launch
                    and record['offset'] == 0 and record['prefix'] == hashlib.sha256(b'').hexdigest()
                    and record['display'].get('synthetic') is True
                    and (bound_record or record.get('path') is None and record.get('device') is None
                         and record.get('inode') is None))
    if not pinned_inputs and (state.control != 'model' or not first_inputs):
        raise ShipError('control continuation record provenance unknown; retained without retyping')
    if (data.get('kind') != 'control' or data.get('name') != state.control
            or str(data.get('value')) != state.value or data.get('seat') != state.origin.get('seat')
            or claimed(path) is not True or path.read_bytes() != path.with_suffix('.claimed').read_bytes()):
        raise ShipError('control continuation owner unknown; retained without retyping')
    return state


# How long a queued model change suppresses the difference it is to settle. It waits for its seat's turn to end:
# of the crew's 16,547 turns from 10 to 17 November 2026 in the ledger, half ended within 28 s, 95% within 8.2 min and
# 99% within 26.3 min. Thirty minutes passes 99% of turns; a request queued longer is stuck, and the difference is told.
QUEUED_MODEL_SECONDS = 1800


def pending_model(seat, expected):
    """Read-only suppression of a declared-against-running model difference while a change to it is pending: a
    well-formed current request-owner continuation, or a well-formed model request for this seat and this value still
    queued, for QUEUED_MODEL_SECONDS from its arrival. Unknown state never suppresses."""
    from . import post
    for path in sorted((seat.ship.runtime / 'requests').glob('*.json')):
        try:
            state = control_continuation(path)
            if (state is not None and state.control == 'model' and state.value == expected
                    and state.origin.get('seat') == seat.name
                    and (state.origin['inputs']['record'] is not None or getattr(seat.harness, 'synthetic', False) is True)
                    and state.origin.get('launch') == launch_binding(seat)
                    and state.origin.get('declaration') == [seat.harness.name, seat.spec.model_mode, seat.spec.model]
                    and datetime.fromisoformat(state.started) <= post.now() < datetime.fromisoformat(state.deadline)):
                return True
            if state is None and _queued_model(seat, path, expected, post.now()):
                return True
        except (OSError, ValueError, TypeError, ShipError):
            continue  # unknown state never suppresses a difference
    return False


def _queued_model(seat, path, expected, now):
    """A model request for this seat, whose value is the declared model, waiting unclaimed and unsettled, and younger
    than QUEUED_MODEL_SECONDS. Its arrival is the request's own (created), the same for every reader and across a
    service's restart."""
    data = load(path)
    if (data.get('kind') != 'control' or data.get('name') != 'model' or data.get('seat') != seat.name
            or not isinstance(data.get('value'), str) or not data['value']):
        return False
    if claimed(path) is not False or 'terminal' in metadata(path):
        return False  # claimed (being applied, or its outcome unknown), settled, or its claim unreadable
    launched = seat.launched()
    if seat.harness.model_identity(data['value'], version=launched.version if launched else None) != expected:
        return False
    arrived = datetime.fromisoformat(created(path, data))
    return arrived <= now and (now - arrived).total_seconds() < QUEUED_MODEL_SECONDS


def view(path, data=None):
    """Operational metadata only, never control arguments or a conversation."""
    data = load(path) if data is None else data
    meta = metadata(path)
    waiting = meta.get('waiting') or {}
    reason = waiting.get('reason') if isinstance(waiting, dict) else None
    reason = reason if isinstance(reason, str) and reason else 'service has not supplied its decision yet'
    reason = ''.join(char for char in reason if char.isprintable())[:512]
    kind = data['kind']
    if kind == 'relaunch':
        kind = 'restart' if data.get('resume') is True else 'fresh' if data.get('resume') is False else 'relaunch'
    row = dict(id=path.stem, seat=data.get('seat'), kind=kind, since=created(path, meta),
                reason=reason, dimension=waiting.get('dimension', 'unknown') if isinstance(waiting, dict) else 'unknown',
                claimed=claimed(path), continuation=control_continuation(path, data, meta) is not None)
    if (row['claimed'] is False and not row['continuation'] and _valid_cancel_id(path.stem)
            and _can_cancel(path, data)):
        row['cancellable'] = True
    return row


def pending(runtime, name=None):
    rows = []
    for path in sorted((runtime / 'requests').glob('*.json')):
        data = None
        try:
            before = path.stat()
            data = load(path)
            if data['kind'] not in SEAT_KINDS or not isinstance(data.get('seat'), str):
                continue
            if name is not None and data['seat'] != name:
                continue
            row = view(path, data)
            after = path.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                row.update(reason='request changed while reading; hold unknown', dimension='unknown')
                row.pop('cancellable', None)
            rows.append(row)
        except FileNotFoundError:
            continue  # a settled request disappeared; never write to repair a reading
        except (OSError, ValueError, TypeError, ShipError):
            target = data.get('seat') if isinstance(data, dict) and isinstance(data.get('seat'), str) else None
            if name is None or target == name:
                rows.append(dict(id=path.stem, seat=target, kind='unknown', since=None,
                                 reason='request metadata unreadable', dimension='unknown', claimed=claimed(path)))
    return rows


def _refresh_row(row):
    """A refresh request's row: its true state, no cancel command and no next step. Taken is proved by its claim."""
    head = f'{row["seat"] or "unknown seat"}: request {row["id"]} refresh since {row["since"] or "unknown"}'
    if row['claimed'] is True:
        return f'{head}; taken by the service; no result yet'
    if row['claimed'] is False:
        from .handoff_refresh import WAIT_SECONDS
        return (f"{head}; not taken yet; it is taken at the service's next pause between duties and within "
                f"{WAIT_SECONDS:.0f} s, or refused and never applied later")
    return f'{head}; whether the service has taken it is not known'


def describe(row, *, cancel=True):
    """A queued request's row, optionally with a separate exact-id command."""
    if row.get('kind') == 'refresh':
        return _refresh_row(row)
    claim = ('; owned control awaiting confirmation' if row.get('continuation') else
             '; outcome unknown, already claimed' if row['claimed'] is True else
             '; claim state unknown' if row['claimed'] is None else '')
    target = row['seat'] or 'unknown seat'
    hint = cancel_hint(row) if cancel else None
    cancel = f'\n  cancel: {hint}' if hint else ''
    return (f'{target}: request {row["id"]} {row["kind"]} since {row["since"] or "unknown"}; '
            f'waiting: {row["reason"]}{claim}{cancel}')


def headline(row):
    if row.get('kind') == 'refresh':
        return _refresh_row(row)
    return f'{row["seat"] or "unknown seat"} {row["kind"]} request waits: {row["reason"]}'


def hold(path, data, dimension, reason):
    if 'created_at' not in data:
        data['created_at'] = created(path, {})
    prior = data.get('waiting')
    if not isinstance(prior, dict) or (prior.get('dimension'), prior.get('reason')) != (dimension, reason):
        data['waiting'] = dict(dimension=dimension, reason=reason, since=post.now().isoformat())
    save_metadata(path, data)


def answer(path, proof):
    """Return the start of successful publication. The client can see the file before replace_file returns."""
    from . import selection_outcome
    at = datetime.now(timezone.utc)
    if selection_outcome.REQUEST.fullmatch(path.stem):
        selection_outcome.publish(path, proof)
    else:
        durable.replace_file(path.with_suffix('.done'), proof + '\n')
    return at


def retire(path, *, clear_claim=False, keep_metadata=False):
    """``keep_metadata``: a counted attempt whose outcome could not be saved keeps its binding as the last evidence that
    it was published and claimed (refresh_attempts reads it as unknown), never as a request to dispatch."""
    path.unlink()
    if clear_claim:
        path.with_suffix('.claimed').unlink(missing_ok=True)
    if not keep_metadata:
        clear_metadata(path)


def retire_answer(path) -> bool:
    """The answer of a request whose one client keeps its outcome elsewhere, removed by that client: only once the
    request is neither waiting nor claimed, and only a regular file. False where nothing was removed."""
    if any(os.path.lexists(path.with_suffix(suffix)) for suffix in ('.json', '.claimed')):
        return False
    answer = path.with_suffix('.done')
    try:
        if not stat.S_ISREG(os.lstat(answer).st_mode):
            return False
        answer.unlink()
    except FileNotFoundError:
        return False
    return True


def settle(path, proof, *, clear_claim=False, kind=None, keep_metadata=False):
    at = answer(path, proof)
    act_timing(path, kind, 'answered', at=at)
    retire(path, clear_claim=clear_claim, keep_metadata=keep_metadata)


def terminal(path, data, proof, *, notice_state='retired', snapshot=None):
    """Durable retirement intent, protected from both new and older service replay."""
    if snapshot is None:
        meta = metadata(path)
        raw = path.read_text()
    else:
        raw, meta = snapshot
    claim(path, raw, meta)
    meta['terminal'] = proof
    if data.get('kind') == 'relaunch' and meta.get('told'):
        meta.setdefault('notice_terminal_state', notice_state)
    save_metadata(path, meta)
    from . import refresh_attempts
    if data.get('kind') == 'relaunch' and refresh_attempts.counted(meta):
        # A counted attempt's outcome is the service's alone to write: a client's cancellation or supersession leaves
        # its durable intent here, the request claimed and unanswered, and the service settles it once
        # (Service.finish_request_terminal), never dispatching it.
        return
    if data.get('kind') == 'relaunch' and meta.get('told'):
        # A client may withdraw or supersede, but never write trusted completion.
        # The payload/intent survives acknowledgment until the service finishes it.
        answer(path, proof)
    else:
        settle(path, proof, clear_claim=True, kind=data['kind'])


def _retire(runtime, name, reason, identifier=None):
    paths = []
    uncertain = False
    for path in sorted((runtime / 'requests').glob('*.json')):
        try:
            data = load(path)
        except (OSError, ValueError, ShipError):
            if identifier == path.stem:
                raise ShipError(f'request {identifier} metadata unknown; retained') from None
            uncertain = True
            continue
        if data.get('seat') != name or data['kind'] not in SEAT_KINDS:
            continue
        if identifier is not None and path.stem != identifier:
            continue
        if identifier is None and data['kind'] != 'relaunch':
            continue
        if reason == 'cancelled' and data['kind'] in UNCANCELLABLE:  # qd restart --cancel R: refused before any change
            raise ShipError(f'Request {path.stem} is of a kind that cannot be cancelled; nothing was cancelled.')
        meta = metadata(path)
        proof = meta.get('terminal') or _retirement_proof(path, data, reason)
        if claimed(path) is not False and not isinstance(meta.get('terminal'), str):
            if 'control_confirmation' in meta:
                raise _claimed_cancellation(path, meta, reason)
            if reason != 'cancelled' or not stale_claim(path, meta):
                raise _claimed_cancellation(path, meta, reason)
            proof += f'; {STALE_CLAIM_ENDED}'
        paths.append((path, data, proof))
    if identifier is None and uncertain:
        raise ShipError('request inventory unreadable; no retirement proved; retained')
    if identifier is not None and not paths:
        raise ShipError(f'no pending request {identifier} for {name}; nothing cancelled')
    for path, data, proof in paths:
        terminal(path, data, proof, notice_state='withdrawn' if reason == 'cancelled' else 'retired')
    return [path.stem for path, _, _ in paths]


STALE_CLAIM_ENDED = 'the earlier claim owner ended without a terminal result'  # a cancelled dead claim: its use unknown


def _retirement_proof(path, data, reason):
    return f'{data["seat"]}: {data["kind"]} request {path.stem} {reason}; never applied by this request'


def _claimed_cancellation(path, meta, reason='cancelled'):
    if 'control_confirmation' in meta:
        return ShipError(f'request {path.stem} not {reason}: its command may already be typed; '
                         'confirmation belongs to the service that claimed it; retained')
    return ShipError(f'request {path.stem} already claimed; outcome unknown; retained')


def _valid_cancel_id(identifier):
    return isinstance(identifier, str) and len(identifier) <= 100 and CANCEL_ID.fullmatch(identifier) is not None


def cancel_hint(row):
    identifier = row['id']
    if row.get('cancellable') and row.get('claimed') is False and _valid_cancel_id(identifier):
        return f'qd cancel {identifier}'
    return None


def _snapshot(path):
    """Read a complete file without links and remember the exact name and bytes read."""
    parent = path.parent
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    runtime_fd = os.open(parent.parent, flags)
    try:
        fd = os.open(parent.name, flags, dir_fd=runtime_fd)
        try:
            before = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if before.st_nlink != 1:
                raise ShipError('request file linked')
            raw = post_dir._read_nofollow(fd, path.name, path, limit=1024 * 1024)
            after = path.lstat()
            if _file_stamp(before) != _file_stamp(after) or after.st_nlink != 1:
                raise ShipError('request file changed')
            return _file_stamp(os.fstat(runtime_fd))[:2], _file_stamp(os.fstat(fd))[:2], _file_stamp(after), raw
        finally:
            os.close(fd)
    finally:
        os.close(runtime_fd)


def _file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _answered(path):
    try:
        path.with_suffix('.done').lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise ShipError(f'Whether request {path.stem} has an answer could not be read; nothing was cancelled.') from None
    return True


def _unsafe_cancel_read(identifier):
    return ShipError(f'Request {identifier} could not be read safely; nothing was cancelled.')


def _cancellation(path):
    identifier = path.stem
    try:
        snapshot = _snapshot(path)
        data = _payload(snapshot[-1].decode())
    except FileNotFoundError:
        if _answered(path):
            raise ShipError(f'Request {identifier} already has an answer; nothing was cancelled.') from None
        raise ShipError(f'No request {identifier} is waiting; nothing was cancelled. '
                        'It may already have been taken or answered.') from None
    except (OSError, ValueError, TypeError, RecursionError, ShipError):
        raise _unsafe_cancel_read(identifier) from None
    if data['kind'] not in SEAT_KINDS or data['kind'] in UNCANCELLABLE:
        raise ShipError(f'Request {identifier} is of a kind that cannot be cancelled; nothing was cancelled.')
    if not isinstance(data.get('seat'), str) or not data['seat']:
        raise ShipError(f'Request {identifier} names no seat; nothing was cancelled.')
    try:
        state = _snapshot(state_path(path))
    except FileNotFoundError:
        state = None
    except (OSError, ShipError):
        raise _unsafe_cancel_read(identifier) from None
    try:
        raw_meta = json.loads(state[-1].decode()) if state else dict(
            version=1, created_at=datetime.fromtimestamp(snapshot[2][3] / 1e9, timezone.utc).isoformat())
    except (ValueError, TypeError, RecursionError):
        raise _unsafe_cancel_read(identifier) from None
    try:
        meta = _metadata_fields(raw_meta)
    except ShipError:
        raise ShipError(f'Request {identifier} is of a form this qd does not know; it was left as it is.') from None
    if _answered(path) or 'terminal' in meta:
        raise ShipError(f'Request {identifier} already has an answer or a recorded result; nothing was cancelled.')
    if 'control_confirmation' in meta:
        raise ShipError(f'request {identifier} not cancelled: its command may already have been typed into the seat; '
                        'confirmation belongs to the service that claimed it; it was left as it is')
    taken = claimed(path)
    if taken is None:
        raise ShipError(f'it is not known whether the service has taken request {identifier}; it was left as it is')
    if taken:
        raise ShipError(f'the service has already taken request {identifier}; its result is unknown; it was left as it is')
    return snapshot, state, data, meta


def _can_cancel(path, data):
    from . import ship_locks, tended_access
    if tended_access.actor() is not None:
        return False
    try:
        lock = ship_locks.path(path.parent.parent, 'request.lock')
        ship_locks.prepare(lock, create=False)
        return (stat.S_ISREG(lock.lstat().st_mode) and os.access(lock, os.R_OK | os.W_OK)
                and _cancellation(path)[2] == data)
    except (OSError, ShipError):
        return False


def _cancel_one(runtime, identifier, seat_allowed):
    from . import ship_locks
    from .servicectl import ANSWER_SECONDS
    if not _valid_cancel_id(identifier):
        raise ShipError('Give the complete request id; nothing was cancelled.')
    path = runtime / 'requests' / f'{identifier}.json'
    snapshot, state, data, _ = _cancellation(path)
    name = data['seat']
    if not seat_allowed(name):
        raise ShipError(f'Request {identifier} names a seat this ship does not declare; nothing was cancelled.')
    lock = ship_locks.path(runtime, 'request.lock')
    with ExitStack() as owner:
        try:
            owner.enter_context(ship_locks.held(lock, 'request cancellation', wait=ANSWER_SECONDS, create=False))
        except (OSError, ShipError):
            raise ShipError(f'Request {identifier} could not be locked, so nothing was cancelled.') from None
        current, current_state, current_data, meta = _cancellation(path)
        if (current, current_state, current_data) != (snapshot, state, data):
            raise ShipError(f'Request {identifier} changed while qd was waiting to cancel it; '
                            'this command cancelled nothing. Check what became of it before asking again.')
        proof = _retirement_proof(path, data, 'cancelled')
        try:
            terminal(path, data, proof, notice_state='withdrawn', snapshot=(snapshot[-1].decode(), meta))
        except (OSError, ValueError, TypeError, ShipError):
            raise ShipError(f'Cancelling request {identifier} did not finish, and its result is unknown. '
                            'Check whether it took effect before asking again.') from None
    return f'cancelled request {identifier} for {name}; it was not applied'


def cancel(runtime, name=None, identifier=None, *, seat_allowed=None):
    if seat_allowed is not None:
        return _cancel_one(runtime, identifier, seat_allowed)
    with coordination(runtime):
        ids = _retire(runtime, name, 'cancelled', identifier)
    return f'{name}: cancelled request(s) {", ".join(ids)}; settled without applying' if ids else f'{name}: no pending relaunch; nothing cancelled'


@contextmanager
def direct(runtime, name, kind):
    """Retire and recheck working state here; transition only after leaving this scope."""
    with coordination(runtime):
        yield _retire(runtime, name, f'superseded by direct {kind}')


def supersede(runtime, path, data):
    """Service-owned retirement, before a pending relaunch or pool selection can dispatch.

    The caller holds writer coordination. Client publication never takes it,
    so a paused publication cannot block a healthy seat's request.
    """
    kind = data.get('kind')
    if kind not in SUPERSEDING_KINDS or not isinstance(data.get('seat'), str):
        return True
    candidates = []
    for other in sorted((runtime / 'requests').glob('*.json')):
        try:
            item = load(other)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, ShipError):
            continue  # unrelated unreadable requests retain their own named outcome
        if item.get('kind') != kind or item.get('seat') != data['seat']:
            continue
        try:
            meta = metadata(other)
            if 'terminal' in meta:
                continue
            at = datetime.fromisoformat(created(other, meta))
        except (OSError, ValueError, TypeError, ShipError):
            raise RequestHold('order-unknown', f'{kind} order unknown; creation time unreadable; retained') from None
        candidates.append((at, other.stem, other, item, meta))
    if not candidates:
        return True
    latest = max(row[0] for row in candidates)
    newest = [row for row in candidates if row[0] == latest]
    if len(newest) != 1:
        raise RequestHold('order-unknown', f'{kind} order unknown; creation times are equal; retained')
    _, _, winner, _, meta = newest[0]
    older = [row for row in candidates if row[2] != winner]
    if not older:
        return True
    for _, _, old, _, _ in older:
        if claimed(old) is not False:
            raise RequestHold('outcome-unknown', f'request {old.stem} already claimed; outcome unknown; retained')
    if kind == 'select':
        from . import selection_outcome
        for _, _, candidate, _, state in candidates:
            if 'selection' in state or selection_outcome.REQUEST.fullmatch(candidate.stem):
                selection_outcome.before_claim(candidate, candidate.read_text(), state)
    meta['retired'] = sorted(set(meta.get('retired', [])) | {old.stem for _, _, old, _, _ in older})
    save_metadata(winner, meta)
    for _, _, old, item, _ in older:
        terminal(old, item, f'{data["seat"]}: {kind} request {old.stem} superseded by '
                 f'{winner.stem}; never applied by this request')
    return path == winner


def earlier_waiting(runtime, path, data):
    """What stands before this request, or None: 'earlier' where a readable request for the same seat, filed before it
    in arrival order (arrival_paths' own), still waits unsettled; 'unknown' where a request, this one included, or its
    time cannot be read, since it may be such a one. The quick lane then leaves this one to the full step, which keeps
    their order."""
    try:
        mine = (datetime.fromisoformat(created(path, metadata(path))), path.stat().st_mtime_ns, path.name)
    except (OSError, ValueError, TypeError, ShipError):
        return 'unknown'
    found = None
    for other in (runtime / 'requests').glob('*.json'):
        if other == path:
            continue
        try:
            item = load(other)
            if not isinstance(item, dict) or item.get('seat') != data.get('seat'):
                continue
            meta = metadata(other)
            if 'terminal' in meta:
                continue
            theirs = (datetime.fromisoformat(created(other, meta)), other.stat().st_mtime_ns, other.name)
        except FileNotFoundError:
            continue  # settled meanwhile
        except (OSError, ValueError, TypeError, ShipError):
            return 'unknown'
        if theirs < mine:
            found = 'earlier'
    return found


def enqueue(runtime, kind, data, *, name=None):
    data = dict(data)
    context = {}
    if kind == 'relaunch':
        # A counted attempt's binding (file_counted) rides in the metadata alone, beside the caller and launch.
        for key in ('caller', 'origin', 'expected_handoff', 'attempt', 'attempt_seat', 'attempt_release',
                    'counted_request', 'counted_record'):
            if key in data:
                context[key] = data.pop(key)
        data.pop('requested_at', None)  # never the filer's: the asked time is stamped here
        data.pop('own', None)  # the proof is made here, into the metadata alone; never carried in the body
        data.pop('caller_proof', None)  # a body's proof is never authority; enqueue makes the one it keeps
        from . import counted_approval
        # An approved route is refused here, before the request folder or either file exists.
        context.update(counted_approval.prepare_enqueue(runtime, data, context))
        if (context.get('caller') is not None and context['caller'] == data.get('seat')
                and 'own' not in context):
            context['own'] = own_proof(data['seat'], context.get('origin'))
    elif kind in ('recover', 'stall-restart'):
        # The caller, its launch and the step (and a stall) bound at filing go into the metadata alone; the caller's
        # proof that this process descends from its own pane process is made here, as a seat's own proof is (own_proof).
        for key in ('caller', 'caller_origin', 'step', 'episode', 'target', 'target_launch', 'stall', 'binding'):
            if key in data:
                context[key] = data.pop(key)
        if context.get('caller') is not None:  # a recovery without a caller is refused: no proof, no act
            context['caller_proof'] = own_proof(context['caller'], context.get('caller_origin'))
    if kind in ('refresh', 'relaunch') and 'posted_reply' in data:
        from . import counted_reply
        caller = context.get('caller') if kind == 'relaunch' else data.get('caller')
        context['posted_reply'] = counted_reply.filing(data.pop('posted_reply'), caller)
        data['bound_reply'] = True
    born = post.now().isoformat()  # the asked time, stamped at enqueue
    folder = runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    reserve_selection = kind == 'select' and name is None
    name = name or request_name(kind, datetime.now())
    path = folder / f'{name}.json'
    if kind == 'relaunch' and 'readiness' in context.get('posted_reply', {}):
        data['self_release'] = counted_reply.bind_self(runtime, context, data, name, born)
    payload = json.dumps(dict(kind=kind, **data)) + '\n'
    if kind == 'select':
        from . import selection_outcome
        if reserve_selection:
            path, context['selection'] = selection_outcome.reserve(runtime, name, data['seat'], payload)
            born = None  # selections keep their publication mtime as the arrival time
        elif selection_outcome.REQUEST.fullmatch(name):
            raise ShipError('selection request ids are assigned at filing')
    if context:
        save_metadata(path, dict(version=1, created_at=born, **context))
    admitted = kind in SEAT_KINDS and isinstance(data.get('seat'), str)
    with post.admission(runtime, data['seat']) if admitted else nullcontext():
        # Dispatch can begin at rename, even before admission is released. Sample on this side
        # of the write, after the admission wait, and log only a successful publication.
        at = datetime.now(timezone.utc)
        durable.replace_file(path, payload)
    act_timing(path, kind, 'published', at=at)
    return path


COUNTED_CONFLICT = ('a counted fresh start of {seat} on handoff {handoff} is already filed as attempt {attempt} '
                    'by another caller, with other options or against another joined record; nothing filed')


def counted_name(runtime, seat, now):
    """A request name for a counted attempt that no queue file, metadata or retained attempt record has used: the
    ordinary name (time of day and pid) repeats across days, so retained identities count as taken. A random part
    keeps a name from repeating one that left no trace at all (a request gone with no record), so that no later attempt
    is ever taken for it."""
    from . import refresh_attempts
    base = f"{request_name('relaunch', now)}-{secrets.token_hex(4)}"

    def taken(candidate):
        return (any(os.path.lexists(runtime / 'requests' / f'{candidate}{suffix}')
                    for suffix in ('.json', '.done', '.claimed'))
                or os.path.lexists(state_path(runtime / 'requests' / f'{candidate}.json'))
                or os.path.lexists(refresh_attempts.path(runtime, seat, candidate)))
    name, number = base, 1
    while taken(name):
        number += 1
        name = f'{base}-{number}'
    return name


def file_counted(runtime, data, context, *, wait=None, join_only=None):
    """File one counted fresh-start attempt, or find the one already filed for the same act, under the seat's own post
    admission: the lookup, the name, the metadata and the publication are one step that no other filer can enter.

    Returns ('filed', name), ('pending', name) for the same act already filed by this same caller with the same options
    and joined record, or ('settled', entry) for the same act already ended (a refusal that left it unspent excepted:
    that act may be filed again, as a new attempt). The same act filed by another caller, with other options or against
    another joined record is refused, and nothing is filed. The caller's own status is proved here, for this filing or
    join, from this process (own_proof); a stored one grants nothing. ``join_only``: the name of the one attempt a repeat
    observed pending. It joins that attempt or files nothing: where it has since ended its own outcome is reported, and
    where it is gone, or names another act, the call holds. Another attempt of the same act is never joined or
    reported in its place, and nothing new is filed on what was observed."""
    from . import refresh_attempts
    seat = data['seat']
    mine = dict(seat=seat, counted_request=context.get('counted_request'), handoff=context.get('expected_handoff'),
                origin=context.get('origin'), joined_record=context.get('counted_record'))
    caller = context.get('caller')
    own = caller is not None and caller == seat and own_proof(seat, context.get('origin')) is not None
    release = data.get('release') is True
    with post.own_admission(runtime, seat, wait=wait):
        entries = refresh_attempts.lookup(runtime, seat)
        if join_only is not None:
            observed = [entry for entry in entries if entry['attempt'] == join_only]
            if len(observed) != 1 or refresh_attempts.target(observed[0]) != refresh_attempts.target(mine):
                raise ShipError(f'{seat}: attempt {join_only}, which this repeat would join, is no longer pending and '
                                'cannot be read; held, nothing filed')
            entry = observed[0]
            if entry['phase'] in refresh_attempts.SETTLED:
                return 'settled', entry
            if (refresh_attempts.identity(entry) != refresh_attempts.identity(mine) or entry.get('caller') != caller
                    or entry.get('own') is not own or entry.get('release') is not release):
                raise ShipError(COUNTED_CONFLICT.format(seat=seat, handoff=mine['handoff'], attempt=entry['attempt']))
            return 'pending', entry['attempt']
        same = [entry for entry in entries if refresh_attempts.target(entry) == refresh_attempts.target(mine)]
        open_ = [entry for entry in same if entry['phase'] not in refresh_attempts.SETTLED]
        if len(open_) > 1:
            raise ShipError(f'{seat}: more than one pending attempt names the same counted fresh start; held, '
                            'nothing filed')
        if open_:
            entry = open_[0]
            if (refresh_attempts.identity(entry) != refresh_attempts.identity(mine) or entry.get('caller') != caller
                    or entry.get('own') is not own or entry.get('release') is not release):
                raise ShipError(COUNTED_CONFLICT.format(seat=seat, handoff=mine['handoff'], attempt=entry['attempt']))
            return 'pending', entry['attempt']
        ended = [entry for entry in same if not (entry['phase'] == 'refused' and entry.get('unspent') is True)]
        if ended:
            return 'settled', ended[-1]
        unresolved = sum(entry['phase'] not in refresh_attempts.PRUNABLE for entry in entries)
        if unresolved >= refresh_attempts.BOUND:
            raise ShipError(f'{seat}: {refresh_attempts.BOUND} counted fresh-start attempts are pending or unknown; '
                            'held, nothing filed')
        name = counted_name(runtime, seat, datetime.now())
        # The metadata repeats the seat and the option beside the binding, so that what the queue keeps past its request
        # (refresh_attempts._state_entries) still names them; the body keeps its own option for the act.
        enqueue(runtime, 'relaunch', {**data, **context, 'attempt': name, 'attempt_seat': seat,
                                      'attempt_release': release}, name=name)
        return 'filed', name

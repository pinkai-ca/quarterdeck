"""Current own-watch registration; native command classification stays in the adapter.

The primary registration retains exactly its existing two pid/time fields. A
companion proof shares the canonical watch generation, never a second identity.
Old or incomplete registrations grant no idle exception.
"""

from contextlib import nullcontext
from datetime import datetime, timedelta
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import secrets
import signal
import stat

from . import durable, harness, post, post_dir, trusted_files
from .harness.base import record_fingerprint
from .procstat import EXITED
from .ship import ShipError


PRINT_BOUND = 1 << 20
EVIDENCE_BOUND = 4096
# The fixed words for a person's seat whose inbox watch cannot be told apart (observe_conflict), and the kept fact
# under runtime/trusted/<seat> that carries them; named here, outside the readers' stamp sets.
RIVALS = 'more than one inbox watch'
UNCERTAIN = 'inbox watch uncertain'
CONFLICT = 'watch-conflict.json'


def batch_digest(names):
    """Bind a print to the exact set of immutable attempt filenames."""
    return hashlib.sha256(json.dumps(sorted(names), separators=(',', ':')).encode('ascii')).hexdigest()


def print_proof(runtime, attempts, document, stream):
    """Remember the emitted document's digest and size after stdout flushes."""
    if not attempts or len(document) > PRINT_BOUND:
        return None
    try:
        token = generation(runtime, attempts[0].seat)
        raw = document.encode(stream.encoding or 'utf-8', stream.errors or 'strict')
    except (OSError, ValueError, LookupError):
        return None
    if not 0 < len(raw) <= PRINT_BOUND:
        return None
    return dict(generation=token, batch=batch_digest(a.path.name for a in attempts), size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest())


def _hex(value, width):
    return isinstance(value, str) and len(value) == width and all(c in '0123456789abcdef' for c in value)


def valid_print(proof, generation):
    return (isinstance(proof, dict) and proof.keys() == {'generation', 'batch', 'size', 'sha256'}
            and _hex(generation, 32) and proof['generation'] == generation
            and type(proof['size']) is int and 0 < proof['size'] <= PRINT_BOUND
            and _hex(proof['batch'], 64) and _hex(proof['sha256'], 64))


def _evidence_folder(runtime, generation):
    # Independent of the attempt's active or retired location. Only the trusted
    # post writer can publish here, including for an offer made by the broker.
    return runtime / 'post' / 'watch-evidence' / generation


def _evidence(attempt, generation, proof=None):
    return dict(attempt=attempt.path.name, seat=attempt.seat, message=attempt.message, at=attempt.at,
                generation=generation, print=proof)


def _read_evidence(path):
    return json.loads(post_dir.read_text(path, limit=EVIDENCE_BOUND))


def retain_open(runtime, attempt, generation):
    """Publish optional evidence before the open attempt leaves the writer's lock."""
    if not _hex(generation, 32):
        return
    try:
        path = _evidence_folder(runtime, generation) / attempt.path.name
        durable.replace_file(path, json.dumps(_evidence(attempt, generation)) + '\n')
    except (OSError, ShipError):
        pass  # this evidence serves only the passive status alert


def retain_print(runtime, attempt, proof):
    """Bind a flushed print to the original opened attempt, before accepting it."""
    token = proof.get('generation') if isinstance(proof, dict) else None
    if not valid_print(proof, token):
        return
    try:
        path = _evidence_folder(runtime, token) / attempt.path.name
        if _read_evidence(path) == _evidence(attempt, token):
            durable.replace_file(path, json.dumps(_evidence(attempt, token, proof)) + '\n')
    except (OSError, ShipError, ValueError, RecursionError):
        pass  # acceptance belongs to the ordinary attempt and receipt


def accepted_batch(runtime, generation, attempts):
    """Find every accepted member of this generation and verify its exact print proof."""
    if not _hex(generation, 32):
        return [], None
    batch, proof = [], None
    try:
        for path in post_dir.json_paths(_evidence_folder(runtime, generation)):
            attempt = attempts.get(path.name)
            evidence = _read_evidence(path)
            candidate = evidence.get('print') if isinstance(evidence, dict) else None
            if (attempt is None or attempt.result != 'watch' or not valid_print(candidate, generation)
                    or evidence != _evidence(attempt, generation, candidate)
                    or (proof is not None and candidate != proof)):
                return [], None
            batch.append(attempt)
            proof = candidate
    except (OSError, ShipError, ValueError, RecursionError):
        return [], None
    if proof is None or proof['batch'] != batch_digest(a.path.name for a in batch):
        return [], None
    return sorted(batch, key=lambda a: (a.at, a.path.name)), proof


def accepted_prints(seat, launched, attempts, candidates):
    """Exact accepted batches containing a requested attempt, printed by a watch of this launch."""
    from . import watch_marker_retirement

    wanted = {one.path.name for one in candidates if one.result == 'watch'}
    if not wanted:
        return
    runtime, name = seat.ship.runtime, seat.name
    source = launch(runtime, name)
    if source is None or (source[0], source[3]['launch_pane'], source[3]['launch_at']) != (
            launched.pid, launched.pane, launched.at):
        return
    by_name = {one.path.name: one for one in attempts if one.result == 'watch' and one.seat == name}
    try:
        generations = post_dir.list_children(runtime / 'post' / 'watch-evidence')
    except FileNotFoundError:
        return
    for token, mode in generations:
        if not _hex(token, 32) or not stat.S_ISDIR(mode):
            continue
        folder = _evidence_folder(runtime, token)
        if not any(post_dir.metadata(folder / filename) is not None for filename in wanted):
            continue
        _, offered = watch_marker_retirement._names(token)
        path = runtime / 'post' / 'attempts' / offered
        archived = watch_marker_retirement.archive(runtime) / offered
        try:
            raw = _read_evidence(path)
        except FileNotFoundError:
            try:
                path = archived
                raw = _read_evidence(path)
            except FileNotFoundError:
                continue
        if (raw['seat'] != name or raw['generation'] != token or raw['launch'] != source[2]
                or any(raw[key] != value for key, value in source[3].items())):
            continue
        registered = datetime.fromisoformat(raw['watch'].split()[1])
        batch, proof = accepted_batch(runtime, token, by_name)
        if (source[1] <= registered and wanted.intersection(one.path.name for one in batch)
                and all(one.seat == name and registered <= one.when for one in batch)
                and _read_evidence(path) == raw and launch(runtime, name) == source):
            yield batch, proof, raw


RECENT_DELIVERY = timedelta(seconds=30)  # a sender's note may say a watch delivered this recently (recent_delivery)
RECENT_MEMBERS = 64  # one generation prints one batch: a larger evidence folder proves nothing here


def _bounded_names(folder, cap):
    """At most cap real *.json names in one evidence folder, listed without reading past cap + 1 entries; None for
    more, for a link anywhere, for a *.json that is no regular file, or when it cannot be opened. The folder itself is
    never followed through a link, and every entry is judged while the folder is still open (an unknown entry type is
    then read relative to it)."""
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        found = []
        with os.scandir(descriptor) as entries:
            for entry in islice(entries, cap + 1):
                if entry.is_symlink():
                    return None
                found.append((entry.name, entry.is_file(follow_symlinks=False)))
    finally:
        os.close(descriptor)
    if len(found) > cap:
        return None
    names = []
    for name, regular in found:
        if not name.endswith('.json'):
            continue
        if not regular:
            return None
        names.append(name)
    return sorted(names)


def _registered_at(field):
    """The registration time of an offered watch's 'pid time' field, exactly two fields: a positive pid and a time
    with its offset. None for anything else."""
    if not isinstance(field, str):
        return None
    parts = field.split()
    if len(parts) != 2 or not parts[0].isdigit() or int(parts[0]) <= 0:
        return None
    at = datetime.fromisoformat(parts[1])
    return at if at.tzinfo is not None else None


def recent_delivery(seat, generation, now):
    """The time of the accepted print of this seat's current watch generation on its current launch, when it is less
    than RECENT_DELIVERY old (0 <= age < bound), for a sender's note alone; None in every other case.

    One generation, by exact names: its offered registration, its own evidence folder (bounded before anything is
    read) and each member's attempt. Never another generation or launch, never a listing of the attempts or of the
    evidence root, and nothing unknown, missing, malformed or ahead of now. The generation and the launch are read
    again at the end and must be the same. The time is the newest member attempt's own time, taken just before the
    print: never later than the delivery."""
    from . import watch_marker_retirement
    if not _hex(generation, 32):
        return None
    runtime, name = seat.ship.runtime, seat.name
    try:
        launched = seat.launched()
        source = launch(runtime, name)
        if launched is None or source is None or (source[0], source[3]['launch_pane'], source[3]['launch_at']) != (
                launched.pid, launched.pane, launched.at):
            return None
        _, offered = watch_marker_retirement._names(generation)
        registration = runtime / 'post' / 'attempts' / offered
        try:
            raw = _read_evidence(registration)
        except FileNotFoundError:
            registration = watch_marker_retirement.archive(runtime) / offered
            raw = _read_evidence(registration)
        if (not isinstance(raw, dict) or raw.get('seat') != name or raw.get('generation') != generation
                or raw.get('launch') != source[2] or any(raw.get(key) != value for key, value in source[3].items())):
            return None
        registered = _registered_at(raw.get('watch'))
        if registered is None or registered < source[1]:
            return None
        folder = _evidence_folder(runtime, generation)
        names = _bounded_names(folder, RECENT_MEMBERS)
        if not names:
            return None  # no proof: missing, empty, too large or linked
        batch, proof = [], None
        for filename in names:
            evidence = _read_evidence(folder / filename)
            location = post.attempt_path(runtime, filename)
            attempt = post.Attempt(**json.loads(post_dir.read_text(location)), path=location)
            candidate = evidence.get('print') if isinstance(evidence, dict) else None
            if (attempt.result != 'watch' or attempt.seat != name or attempt.when < registered
                    or not valid_print(candidate, generation)
                    or evidence != _evidence(attempt, generation, candidate)
                    or (proof is not None and candidate != proof)):
                return None
            batch.append(attempt)
            proof = candidate
        if proof is None or proof['batch'] != batch_digest(attempt.path.name for attempt in batch):
            return None
        delivered = max(attempt.when for attempt in batch)
        if not timedelta(0) <= now - delivered < RECENT_DELIVERY:
            return None
        again = post.watch_reading(runtime, name)
        if again.armed is not False or again.generation != generation or launch(runtime, name) != source:
            return None  # the generation or the launch moved while it was read
        if _read_evidence(registration) != raw:
            return None  # the offered registration vanished or changed while it was read
        return delivered
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ShipError, RecursionError):
        return None


def process(pid):
    """A live process's parent and kernel start marker, without command or environment reads."""
    try:
        if type(pid) is not int or pid <= 0:
            return None
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] in EXITED:
            return None
        return int(fields[1]), fields[19]
    except (OSError, ValueError, IndexError, UnicodeError):
        return None


def launch(runtime, name):
    try:
        raw = trusted_files.path(runtime, name, trusted_files.LAUNCH).read_bytes()
        data = json.loads(raw)
        if type(data['pid']) is not int or data['pid'] <= 0:
            return None
        at = datetime.fromisoformat(data['at'])
        if at.tzinfo is None:
            return None
        identity = {f'launch_{key}': data.get(key) for key in ('at', 'pid', 'pane', 'pool', 'harness')}
        return data['pid'], at, hashlib.sha256(raw).hexdigest(), identity
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def _generation_evidence(seat, token, source, text, process_start):
    return dict(seat=seat, generation=token, launch=source[2], watch=text, process_start=process_start,
                **source[3])


def unoffered_path(runtime, token):
    return runtime / 'post' / 'attempts' / f'.watch-{token}-unoffered'


def _offered_path(marker, token):
    return marker.with_name(f'.watch-{token}-offered')


def _attempt_marker(runtime, token):
    marker = unoffered_path(runtime, token)
    try:
        return _read_evidence(marker)
    except FileNotFoundError:
        return _read_evidence(_offered_path(marker, token))


def _previous_registration(runtime, name, source):
    """An earlier generation of this launch must never claim the same acknowledgement."""
    try:
        token = generation(runtime, name)
    except FileNotFoundError:
        return source[1].isoformat()
    try:
        before = _attempt_marker(runtime, token)
        if before['seat'] != name or before['generation'] != token:
            return None
        if any(before[key] != value for key, value in source[3].items()):
            previous = datetime.fromisoformat(before['launch_at'])
            return source[1].isoformat() if previous < source[1] else None
        return before['watch'].split()[1]
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, ShipError):
        return None


def begin_attempt(runtime, token):
    if not _hex(token, 32):
        return
    marker = unoffered_path(runtime, token)
    try:
        # The initial attempt's existing directory sync also persists this rename.
        # Once it can reach the watch, no restart can resurrect the unoffered name.
        post_dir.rename(marker, _offered_path(marker, token))
    except FileNotFoundError:
        pass  # a legacy, brokered or already offered generation proves no absence


def stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('watch registration is not a regular file')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def generation_path(runtime, name):
    return post.watch_file(runtime, name).with_name('watch-generation')


def proof_path(runtime, name):
    return post.watch_file(runtime, name).with_name('watch-proof.json')


def generation(runtime, name):
    value = generation_path(runtime, name).read_text().strip()
    if len(value) != 32 or any(char not in '0123456789abcdef' for char in value):
        raise ValueError('watch generation unknown')
    return value


def register(runtime, name, *, validate=None, on_registered=None, admitted=True):
    """``admitted=False`` is the jailed wait's: it cannot take the admission lock; its files are its seat folder's."""
    path = post.watch_file(runtime, name)
    with post.admission(runtime, name) if admitted else nullcontext():
        if validate is not None:
            validate()
        # Lock acquisition and validation remain interruptible. Only publication and handing its
        # token to the already guarded waiter defer SIGINT; the caller's mask is restored exactly.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            own = process(os.getpid())
            source = launch(runtime, name)
            text = f'{os.getpid()} {post.now().isoformat(timespec="microseconds")}\n'
            token = secrets.token_hex(16)
            path.parent.mkdir(parents=True, exist_ok=True)
            if admitted and source is not None and own is not None:
                try:
                    adapter = harness.get(source[3]['launch_harness'])
                    if callable(getattr(adapter, 'inbox_watch_binding_dir', None)):
                        evidence = _generation_evidence(name, token, source, text, own[1])
                        evidence['previous'] = _previous_registration(runtime, name, source)
                        durable.replace_file(unoffered_path(runtime, token), json.dumps(evidence) + '\n')
                except (OSError, ShipError):
                    pass  # the ordinary watch can run; only proving no output needs this marker
            # This is the same canonical generation as the waking reader consumes.
            # A partial publication cannot match the companion's complete binding.
            durable.replace_file(generation_path(runtime, name), token + '\n')
            durable.replace_file(path, text)
            info = stamp(path)
            proof = json.dumps(dict(version=1, generation=token, watch=text, stamp=info,
                                    process_start=own[1] if own else None,
                                    launch=source[2] if source else None), sort_keys=True) + '\n'
            durable.replace_file(proof_path(runtime, name), proof)
            registration = dict(watch=text, stamp=info, generation=token, proof=proof)
            if on_registered is not None:
                on_registered(registration)
            return registration
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


def retire(runtime, name, registration, *, admitted=True):
    path = post.watch_file(runtime, name)
    with post.admission(runtime, name) if admitted else nullcontext():
        try:
            if stamp(path) == registration['stamp'] and path.read_text() == registration['watch']:
                try:
                    marker = generation(runtime, name)
                except FileNotFoundError:
                    post.watch_retirement_warning(path, registration['generation'])
                    return
                if marker != registration['generation']:
                    # This is still our watch, not a newer registration. Bind the warning to the
                    # observed marker so its PID cannot turn uncertainty into a not-armed reading.
                    # A later real registration writes a new generation and releases this hold.
                    post.watch_retirement_warning(path, marker)
                    return
                path.unlink()
                companion = proof_path(runtime, name)
                if companion.read_text() == registration['proof']:
                    companion.unlink()
                # The canonical generation survives watch retirement.
        except FileNotFoundError:
            pass


def children(pid):
    """The live processes whose parent is ``pid``, each read from its own stat, or None where the process table
    cannot be read or ``pid`` is no live process. The kernel's per-task list of children is exact only for stopped
    tasks: a sibling that exits during the read can hide a live child, so it is not used."""
    try:
        if type(pid) is not int or pid <= 0 or process(pid) is None:
            return None
        found = set()
        for entry in Path('/proc').iterdir():
            if entry.name.isdigit():
                seen = process(int(entry.name))
                if seen is not None and seen[0] == pid:
                    found.add(int(entry.name))
        return found
    except (OSError, ValueError, UnicodeError):
        return None


def current(seat, called_at, watch_calls=None):
    """Both native candidate and this seat's unchanged live generation must be proved. Where the adapter judges
    rival watch calls (inbox_watch_rivalled), the candidate must also be the one call of WATCH_CALLS, the reading's
    inbox-watch calls, that could own the live registration: a rival, a shared call time or a missing inventory
    proves nothing. An adapter that judges none keeps the time rule alone."""
    if called_at is None or called_at.tzinfo is None:
        return False
    rivalled = _rivalled(seat, watch_calls)
    return _live(seat, lambda launched, registered: launched <= called_at <= registered
                 and not rivalled(called_at, registered))


def _rivalled(seat, watch_calls):
    judge = getattr(getattr(seat, 'harness', None), 'inbox_watch_rivalled', None)
    if not callable(judge):
        return lambda called_at, registered: False
    return lambda called_at, registered: judge(watch_calls, called_at, registered, record=_record(seat))


def _record(seat):
    """The seat's joined record, for the ship's own proof that an old watch ended (inbox_watch_ended); None where
    it cannot be read, so that the reading alone rules."""
    lookup = getattr(seat, 'lookup_record', None)
    try:
        return lookup() if callable(lookup) else None
    except (OSError, ValueError, TypeError, AttributeError, ShipError):
        return None


def alone(seat):
    """This seat's unchanged live generation, proved where no record names its call: the screen's count stands
    for the native candidate, so the process table must show the watch as that count's whole. The registered
    process has no child, its parent is a shell whose only child it is, and that shell's parent is the launched
    program. A watch started beside other work in one shell, or under anything but the program, is not proved."""
    return _live(seat, lambda launched, registered: launched <= registered, shell_of_its_own=True)


def unoffered_registration(seat, launched):
    """Read this launch's current registration only while its durable no-offer marker agrees."""
    runtime, name = seat.ship.runtime, seat.name
    try:
        source = launch(runtime, name)
        if source is None or any(source[3]['launch_' + key] != getattr(launched, key)
                                 for key in ('at', 'pane', 'pid', 'pool')):
            return None
        token = generation(runtime, name)
        path = unoffered_path(runtime, token)
        marker = _read_evidence(path)
        if (marker['seat'] != name or marker['generation'] != token or marker['launch'] != source[2]
                or any(marker[key] != value for key, value in source[3].items())):
            return None
        pid, at = marker['watch'].split()
        registered = datetime.fromisoformat(at)
        if (not pid.isascii() or not pid.isdigit() or not 0 < int(pid) <= 2**31 - 1
                or registered.utcoffset() is None or not source[1] <= registered <= post.now()
                or post_dir.metadata(_offered_path(path, token)) is not None):
            return None
        if generation(runtime, name) == token and launch(runtime, name) == source and _read_evidence(path) == marker:
            return marker
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, ShipError):
        pass
    return None


def completed(seat, called_at, watch_calls=None):
    """This seat's latest watch generation was registered by the call made at ``called_at`` in its current launch,
    and has since ended and retired cleanly: the watch reads not armed, with no retirement warning, and the process
    that registered it is gone. Proved from the generation's own registration marker, bound to this launch by its
    hash and identity, and read twice unchanged. A generation of an earlier launch, a newer arm, a watch still
    running, a warning or any unreadable evidence proves nothing. Where the adapter judges rival watch calls, another
    call of WATCH_CALLS that could own that registration proves nothing either (current): so the job of an
    overwritten registration is never credited to the latest one."""
    if called_at is None or called_at.tzinfo is None:
        return False
    rivalled = _rivalled(seat, watch_calls)
    runtime, name = seat.ship.runtime, seat.name
    try:
        reading = post.watch_reading(runtime, name)
        token = generation(runtime, name)
        if reading.armed is not False or reading.generation != token or reading.reason:
            return False
        marker = _attempt_marker(runtime, token)
        source = launch(runtime, name)
        fields = marker['watch'].split()
        if (source is None or marker['seat'] != name or marker['generation'] != token
                or marker['launch'] != source[2] or any(marker[key] != value for key, value in source[3].items())
                or len(fields) != 2):
            return False
        pid, registered = int(fields[0]), datetime.fromisoformat(fields[1])
        if (registered.tzinfo is None or not source[1] <= called_at <= registered <= post.now()
                or rivalled(called_at, registered)):
            return False
        observed = process(pid)
        if observed is not None and observed[1] == marker['process_start']:
            return False  # the registering process still runs
        return (post.watch_reading(runtime, name) == reading and generation(runtime, name) == token
                and _attempt_marker(runtime, token) == marker and launch(runtime, name) == source)
    except (OSError, ValueError, TypeError, KeyError, IndexError, UnicodeError, RecursionError, ShipError):
        return False


def retain_binding(seat, *, waiter=None):
    """Retain the native acknowledgement's join to the current, live watch. Called under post admission.

    ``waiter`` (pid, process start, generation) is the seat's own waiting process binding its offer (retain_offered):
    then it acts only for that generation, and only where the canonical watch file, its proof companion and the
    generation's unoffered marker, read here, all name that very process. The service passes none.

    Only a well-formed binding of this generation's evidence counts as present, as its reader judges it (the
    adapter's inbox_watch_binding_state): a proved one or a conflicting well-formed one stands, and so does anything
    read in doubt. One that is malformed, empty or cut short, is replaced by a newly proved complete one (_publish)."""
    adapter = seat.harness
    binding_dir = getattr(adapter, 'inbox_watch_binding_dir', None)
    binding_state = getattr(adapter, 'inbox_watch_binding_state', None)
    if not callable(binding_dir) or not callable(binding_state):
        return
    runtime = seat.ship.runtime
    try:
        token = generation(runtime, seat.name)
        evidence = _attempt_marker(runtime, token)
        if waiter is not None and not _own_waiter(runtime, seat.name, token, evidence, waiter):
            return
        previous = evidence['previous']
        record = seat.lookup_record()
        if record is None:
            return
        folder = binding_dir(record)
        if folder is None:
            return
        name = f'{token}.json'
        found, malformed = binding_state(folder / name, evidence)
        if found not in ('absent', 'malformed'):
            return  # a proved or conflicting well-formed binding stands; doubt binds nothing
        launched = seat.launched()
        if launched is None:
            return
        before = record_fingerprint(record)
        if waiter is not None and not (before[0][0] and 0 < before[0][2] <= OFFER_RECORD_BOUND):
            return  # at its offer the waiter parses no record it cannot bound: the delivery goes on unbound
        registered = datetime.fromisoformat(evidence['watch'].split()[1])
        observed = []
        if not _live(seat, lambda at, reg: at == launched.when and reg == registered, observe=observed.append):
            return
        acknowledgement = (adapter.inbox_watch_acknowledgement(record, launched, registered, previous)
                           if waiter is None else  # at its offer the parse itself stops at the bound, on every open
                           adapter.inbox_watch_acknowledgement(record, launched, registered, previous,
                                                               bound=OFFER_RECORD_BOUND))
        pane = seat.pane()
        if (acknowledgement is None or pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid)
                or observed != [{key: value for key, value in evidence.items() if key != 'previous'}]
                or seat.launched() != launched or seat.lookup_record() != record
                or record_fingerprint(record) != before):
            return
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = json.dumps(dict(format=1, **acknowledgement, **evidence)) + '\n'
        if found == 'absent':
            _publish(folder, name, text)
        elif adapter.inbox_watch_binding_proves(text, evidence):  # replace malformed bytes only with a binding
            _publish(folder, name, text, malformed=malformed,
                     reread=lambda: binding_state(folder / name, evidence))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, ShipError):
        return  # incomplete evidence is never a binding


OFFER_RECORD_BOUND = 32 * 1024 * 1024  # the largest record a waiter parses at its offer; the desk's measured 19.7 MB


def _publish(folder, name, text, *, malformed=None, reread=None):
    """Publish NAME in FOLDER whole, under one name in a single step: the folder is opened once, and the complete
    bytes are written to an exclusive temporary file in it (hidden, and no '.json', so no reader lists it), closed,
    then, by names relative to that folder,
    - where NAME was absent (MALFORMED None), renamed to NAME without replacing anything (renameat2's
      RENAME_NOREPLACE, post_dir._rename_noreplace), which fails where any binding is already there, a concurrent
      writer's included, and that first one stands; the binding never has a second name;
    - where NAME held malformed bytes (MALFORMED: the identity of the file read then), renamed over NAME only where
      REREAD, at publication, still finds that very malformed file; where NAME is absent by then, the same
      no-replace rename once, as above; anything else there stands untouched: a well-formed winner, a changed file,
      doubt.
    No hard link is made. The temporary is removed where it is still there. An interrupted write leaves at most a
    temporary, never a partial binding. Like every ordinary write (durable.replace_file) nothing is synced: an
    operating-system crash or power cut can lose a recent binding. Both writers, the service and the seat's own
    waiter, publish under the seat's post admission, so neither replaces what the other wrote between the re-read and
    the rename; a process outside it is not held off."""
    parent = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if malformed is None:
            try:
                os.stat(name, dir_fd=parent, follow_symlinks=False)
                return  # a binding is already there
            except FileNotFoundError:
                pass
        temporary = f'.{name}.{os.getpid()}.{secrets.token_hex(8)}.tmp'
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                             dir_fd=parent)
        try:
            try:
                data = text.encode('utf-8')
                written = 0
                while written < len(data):
                    step = os.write(descriptor, data[written:])
                    if step <= 0:
                        raise OSError('a binding write made no progress')  # never loops on a zero-length write
                    written += step
            finally:
                os.close(descriptor)
            if malformed is not None:
                found, identity = reread()
                if found == 'malformed' and identity == malformed:
                    # that very malformed file, and nothing written since, is replaced
                    os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
                    return
                if found != 'absent':
                    return  # a well-formed winner, a changed file or doubt stands
            try:
                post_dir._rename_noreplace(temporary, name, parent, parent)
            except FileExistsError:
                return  # the first binding stands
        finally:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass
    finally:
        os.close(parent)


def _own_waiter(runtime, name, token, evidence, waiter):
    """Whether the canonical registration of TOKEN is the waiting process WAITER's own: its generation, the watch file
    (pid), its proof companion (start, watch text, generation) and its marker, still unoffered, saying the same."""
    pid, start, wanted = waiter
    text = post.watch_file(runtime, name).read_text()
    proof = json.loads(proof_path(runtime, name).read_text())
    marker = _read_evidence(unoffered_path(runtime, token))
    fields = text.split()
    return (token == wanted and len(fields) == 2 and fields[0] == str(pid)
            and proof.get('generation') == token and proof.get('watch') == text and proof.get('process_start') == start
            and marker == evidence and marker.get('generation') == token and marker.get('watch') == text
            and marker.get('process_start') == start)


def _installed_code(ship) -> bool:
    """Whether this process runs the ship's own usable installed copy: its interpreter that copy's, and the code
    loaded here inside that copy. A checkout ship has no installed copy, and binds nothing here."""
    from . import copy_state, install
    chosen = copy_state.select(ship.folder)
    if chosen.checkout or chosen.warning or chosen.qd is None or not install.running_from(chosen.qd.parent):
        return False
    try:
        return Path(__file__).resolve().is_relative_to(chosen.qd.parent.parent.resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def retain_offered(seat, registration):
    """The seat's own unjailed waiter, under the admission it holds, once, just before it opens attempts on its own live
    offered generation: the existing checked writer (retain_binding), so that a watch shorter than the service's pass
    still leaves its native acknowledgement bound. Only a declared seat's waiter run by the ship's own usable installed
    copy, its interpreter and the code loaded here both (_installed_code; never a checkout ship), only this very process
    as its registration names it (pid and start) and only for the generation that is current; never inside a jail,
    whose watches the service offers.
    retain_binding then proves the rest itself, as for the service, and ties the canonical registration and the
    generation's unoffered marker to this process (_own_waiter): the live watch, its launch, pane, joined record and
    native acknowledgement. Nothing the caller supplies is written; any doubt binds nothing, and delivery goes on."""
    from . import watch_broker
    runtime = seat.ship.runtime
    try:
        if watch_broker.needed(runtime) or seat.name not in seat.ship.seats or not _installed_code(seat.ship):
            return
        fields = registration['watch'].split()
        proof = json.loads(registration['proof'])
        own = process(os.getpid())
        if (len(fields) != 2 or not fields[0].isdigit() or int(fields[0]) != os.getpid() or own is None
                or proof.get('process_start') != own[1] or proof.get('watch') != registration['watch']
                or proof.get('generation') != registration['generation']
                or generation(runtime, seat.name) != registration['generation']):
            return
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ShipError):
        return
    retain_binding(seat, waiter=(os.getpid(), own[1], registration['generation']))


def observe_conflict(seat):
    """On the service's pass for a person's seat, before its deliveries (Service.jailed_watches): keep, or remove,
    the fact that its inbox watch cannot be told apart, from its record's inbox-watch calls (the adapter's
    inbox_watch_inventory), its newest registration and that generation's saved binding (inbox_watch_retained).

    - RIVALS: two or more of the record's watch calls with no proved end, whatever the registration reads: an
      overwritten watch still running after the newest retired is one of them, and an unacknowledged, unknown or
      earlier launch's call counts.
    - UNCERTAIN: one such call while no watch reads armed, where the newest generation's saved binding does not name
      it, or there is no generation at all. No count is claimed.
    - Otherwise none: one watch alone, armed or ending as its binding names, or none running, reads as before.

    Written only where it changes; bound to the launch and the watch generation it was judged under (conflict). An
    adapter that keeps no watch bindings, a seat with no launch or record, or a watch whose reading is unknown keeps
    no fact. A reading that cannot be made, a record not read whole included, leaves the fact as it was: bound to its
    launch and generation, it lapses by itself when either changes. Returns the words kept, or None."""
    path = seat.trusted / CONFLICT
    inventory_of = getattr(seat.harness, 'inbox_watch_inventory', None)
    retained = getattr(seat.harness, 'inbox_watch_retained', None)
    try:
        runtime, name = seat.ship.runtime, seat.name
        launched, record, source = seat.launched(), seat.lookup_record(), launch(runtime, name)
        reading = post.watch_reading(runtime, name)
        if (not callable(inventory_of) or not callable(retained) or launched is None or record is None
                or source is None or reading.armed is None):
            path.unlink(missing_ok=True)
            return None
        try:
            token = generation(runtime, name)
        except FileNotFoundError:
            token = None
        inventory = inventory_of(record, launched)
        if inventory is None:
            return conflict(seat)
        # A call whose saved watch the ship itself proves ended is not running (the adapter's inbox_watch_ended).
        ended_of = getattr(seat.harness, 'inbox_watch_ended', None)
        ended = ended_of(record) if callable(ended_of) else frozenset()
        running = [entry for entry in inventory if entry.gone_at is None and entry.call not in ended]
        words = None
        if len(running) >= 2:
            words = RIVALS
        elif len(running) == 1 and reading.armed is False:
            bound = retained(record, _attempt_marker(runtime, token)) if token is not None else None
            words = None if bound is not None and bound == running[0].call else UNCERTAIN
        if words is None:
            path.unlink(missing_ok=True)
            return None
        text = json.dumps(dict(format=1, words=words, launch=source[2], generation=token), sort_keys=True) + '\n'
        try:
            if path.read_text() == text:
                return words
        except (FileNotFoundError, UnicodeDecodeError):
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        durable.replace_file(path, text)
        return words
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, RecursionError,
            ShipError):
        return None


def conflict(seat) -> str | None:
    """The kept fact's fixed words (RIVALS or UNCERTAIN) where it stands for this seat's current launch and watch
    generation; None where there is none, or it was judged under another launch or generation (the service's next
    pass judges again). A fact that cannot be read is UNCERTAIN: it holds, and claims no count. Metadata only: no
    record is read here, so the status line, the door's own check and the post may ask it. A seat that cannot be read
    is UNCERTAIN too: this never raises."""
    try:
        runtime, name = seat.ship.runtime, seat.name
        raw = (seat.trusted / CONFLICT).read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, AttributeError, ShipError):
        return UNCERTAIN
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or type(data.get('format')) is not int or data['format'] != 1
                or data.get('words') not in (RIVALS, UNCERTAIN)):
            return UNCERTAIN
        source = launch(runtime, name)
        try:
            token = generation(runtime, name)
        except FileNotFoundError:
            token = None
        if source is None or data.get('launch') != source[2] or data.get('generation') != token:
            return None
        return data['words']
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ShipError):
        return UNCERTAIN


def registered_watch(seat, launched):
    """This launch's current watch registration, for the wall move's process proof alone (process_tree.sole_watch):
    (pid, kernel start) of the process that registered itself, bound by the proof companion to the current
    generation and to this launch's own hash and identity (time, pane, pid and pool), and read twice unchanged. None
    where any part is missing, differs or cannot be read. It reads no process: the caller compares the start it
    observes with the one registered here."""
    runtime, name = seat.ship.runtime, seat.name
    path, companion = post.watch_file(runtime, name), proof_path(runtime, name)
    token_path = generation_path(runtime, name)
    try:
        before, text = stamp(path), path.read_text()
        proof_stamp, raw = stamp(companion), companion.read_text()
        proof = json.loads(raw)
        token_stamp, token = stamp(token_path), generation(runtime, name)
        source = launch(runtime, name)
        fields = text.split()
        if (len(fields) != 2 or type(proof['version']) is not int or proof['version'] != 1
                or proof['generation'] != token or proof['watch'] != text or proof['stamp'] != list(before)
                or source is None or source[2] != proof['launch'] or not isinstance(proof['process_start'], str)
                or any(source[3]['launch_' + key] != getattr(launched, key) for key in ('at', 'pane', 'pid', 'pool'))):
            return None
        pid, registered = int(fields[0]), datetime.fromisoformat(fields[1])
        if pid <= 0 or registered.tzinfo is None or not source[1] <= registered <= post.now():
            return None
        stable = (stamp(path) == before and path.read_text() == text and stamp(companion) == proof_stamp
                  and companion.read_text() == raw and stamp(token_path) == token_stamp
                  and generation(runtime, name) == token and launch(runtime, name) == source)
        return (pid, proof['process_start']) if stable else None
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, RecursionError,
            ShipError):
        return None


def _live(seat, admitted, shell_of_its_own=False, *, observe=None):
    path = post.watch_file(seat.ship.runtime, seat.name)
    companion = proof_path(seat.ship.runtime, seat.name)
    token_path = generation_path(seat.ship.runtime, seat.name)
    try:
        before = stamp(path)
        text = path.read_text()
        proof_stamp = stamp(companion)
        raw = companion.read_text()
        proof = json.loads(raw)
        token_stamp = stamp(token_path)
        token = generation(seat.ship.runtime, seat.name)
        fields = text.split()
        if (len(fields) != 2 or type(proof['version']) is not int or proof['version'] != 1
                or proof['generation'] != token or proof['watch'] != text
                or proof['stamp'] != list(before)):
            return False
        pid = int(fields[0])
        registered = datetime.fromisoformat(fields[1])
        source = launch(seat.ship.runtime, seat.name)
        observed = process(pid)
        if (source is None or observed is None or registered.tzinfo is None
                or observed[1] != proof['process_start'] or source[2] != proof['launch']
                or not admitted(source[1], registered) or not registered <= post.now()):
            return False
        root, parent, seen = source[0], observed[0], {pid}
        if shell_of_its_own:
            shell = process(parent)
            if (parent == root or shell is None or shell[0] != root
                    or children(parent) != {pid} or children(pid) != set()):
                return False
        for _ in range(64):
            if parent in seen or parent <= 0:
                return False
            ancestor = process(parent)
            if ancestor is None:
                return False
            if parent == root:
                break
            seen.add(parent)
            parent = ancestor[0]
        else:
            return False
        stable = (process(pid) == observed and launch(seat.ship.runtime, seat.name) == source
                and stamp(path) == before and path.read_text() == text
                and stamp(companion) == proof_stamp and companion.read_text() == raw
                and stamp(token_path) == token_stamp
                and generation(seat.ship.runtime, seat.name) == token)
        if stable and observe is not None:
            observe(_generation_evidence(seat.name, token, source, text, observed[1]))
        return stable
    except (OSError, ValueError, TypeError, KeyError, IndexError, UnicodeError):
        return False

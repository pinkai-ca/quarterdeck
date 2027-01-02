"""Publish one eligible Claude default. No command authorization, retry, launch or seat move lives here.

The immutable claim precedes the declaration edit. An interruption before verified commit completion is
settled backwards, never by applying the edit twice. Once completion is recorded only the notice can resume.
The ship's Git history is the rollback copy.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import subprocess

from .. import post, program_rollout, release_chain, release_discovery, ship as ships
from . import admission_keys, claude_qualification as qualification, claude_release as releases
from . import claude_publication_evidence as evidence
from .claude_admission import PROGRAM, canonical, valid_digest
from .claude_publication_evidence import Hold, Request, require


@dataclass(frozen=True)
class Outcome:
    state: str
    message: str
    commit: str | None = None


def _git(ship, *args):
    return ships._git(ship.folder, *args)


def _head(ship):
    return _git(ship, 'rev-parse', 'HEAD')


def _clean(ship):
    return not _git(ship, 'status', '--porcelain', '--', ship.file.name)


def _isolated(ship, parent, commit):
    return (_git(ship, 'show', '-s', '--format=%P', commit) == parent
            and _git(ship, 'diff', '--name-only', parent, commit) == ship.file.name)


def _prior(ship, commit):
    require(release_chain.OBJECT.fullmatch(commit), 'invalid declaration commit')
    raw = subprocess.check_output(['git', '-C', str(ship.folder), 'show', f'{commit}:{ship.file.name}'], timeout=30)
    return raw, ships._from_text(raw.decode(), ship.folder)


def _readback(ship, expected, *, allow_trial=True):
    current = ships.load(ship.folder)
    require(current.program_pins.get(PROGRAM) == expected and _clean(current),
            'the committed declaration did not reload')
    expected.verified()
    for name, spec in current.seats.items():
        if spec.harness == PROGRAM or any(spec.for_pool(pool).harness == PROGRAM for pool in spec.pools):
            from .claude_worker_compaction_trial import pin_for_seat
            trial_pin = pin_for_seat(current, PROGRAM, name) if allow_trial else None
            if trial_pin is not None:
                trial_pin.verified()
            require(program_rollout.selected_pin(current, PROGRAM, name) == (trial_pin or expected),
                    'an effective launch pin differs from the declaration')
    if expected.admission_sha256 is not None:
        require(admission_keys.snapshot(current) == (expected.sha256, expected.admission_sha256),
                'the reloaded admission is unavailable')
    return current


def _restore(ship, claim):
    """Undo only the exact declaration this claim wrote, including a cut between the write and Git commit."""
    parent = claim['parent']
    original, prior = _prior(ship, parent)
    pin = prior.program_pins[PROGRAM]
    pin.verified()
    head = _head(ship)
    if ship.file.read_bytes() == original and _clean(ship):
        _readback(ship, pin)
        return head
    require(sha256(ship.file.read_bytes()).hexdigest() == claim['after'],
            'the declaration changed independently and needs review')
    if head == parent:
        require(_git(ship, 'rev-parse', ':ship.toml') in {
            _git(ship, 'rev-parse', 'HEAD:ship.toml'), _git(ship, 'hash-object', 'ship.toml')},
            'the staged declaration changed independently')
        _git(ship, 'restore', '--source=HEAD', '--staged', '--worktree', '--', ship.file.name)
    else:
        require(_isolated(ship, parent, head) and _clean(ship), 'the publication commit is no longer isolated')
        _git(ship, 'revert', '--no-edit', head)
    require(ship.file.read_bytes() == original, 'the previous declaration was not restored exactly')
    _readback(ship, pin)
    return _head(ship)


def _saved(folder, name):
    try:
        return qualification._saved_metadata(folder.path / name)
    except FileNotFoundError:
        return None


def _save(folder, name, value):
    qualification._publish(folder, name, canonical(value))


def _announce(ship, folder, result, scope=None):
    """Keep the exact post before sending. A retry after a lost acknowledgement uses its original identity."""
    recipient = ship.release_qualification.desk
    store = post.Store(ship.runtime)
    # Holds share a directory. Completed operations already have their own folder and saved notice key.
    if scope is None:
        key = (recipient + '\n' + result.message).encode()
    else:
        key = canonical([scope, recipient, result.message])
    label = 'publication-' + sha256(key).hexdigest()
    message = qualification._saved_message(folder, label, store, recipient, result.message)
    require((message.sender, message.to, message.kind, message.body)
            == (post.SHIP, recipient, 'report', result.message), 'the desk notice differs')
    if not post.post_dir.exists(store.dir / (message.id + '.json')):
        store.write(message)
    require(store.get(message.id) == message, 'the desk notice could not be confirmed')


def _status(source, outcome):
    release_chain._durable(source.path / 'publication', 'status.json', asdict(outcome))


def _notify(ship, source, folder, outcome, scope=None):
    action = 'rollback' if outcome.state == 'reverted' else 'publication'
    pending = Outcome('held', f'Claude default {action} held pending desk notification.', outcome.commit)
    if outcome.state != 'held':
        _status(source, pending)
    try:
        _announce(ship, folder, outcome, scope)
    except Exception:
        if outcome.state != 'held':
            return pending
        outcome = Outcome('held', outcome.message + ' Desk notice unconfirmed.')
    _status(source, outcome)
    return outcome


def status(ship):
    try:
        with releases._directory(ship.runtime) as root, releases._state_folder(root) as source, \
                releases._directory(source.path / 'publication', 0o700) as folder:
            data = release_chain._read_json(folder.path / 'status.json')
        outcome = Outcome(**data)
        require(outcome.state in ('held', 'published', 'reverted') and isinstance(outcome.message, str)
                and outcome.message.isprintable() and len(outcome.message) <= 512, 'invalid status')
        return outcome
    except FileNotFoundError:
        return None
    except (Hold, releases.Held, OSError, ValueError, TypeError):
        return Outcome('held', 'Claude default publication status is unreadable.')


@contextmanager
def _locked(ship):
    with releases._directory(ship.runtime) as root, releases._state_folder(root, create=True) as source, \
            releases._directory(source.path / 'publication', 0o700, create_in=source) as folder, \
            release_discovery.poll_lock(folder.path / 'publication.lock') as held:
        require(held, 'another publication is in progress')
        yield source, folder


@contextmanager
def _evidence_locks(source):
    with release_discovery.poll_lock(source.path / 'poll.lock') as discovery, \
            releases._directory(source.path / 'qualifications', 0o700) as attempts, \
            release_discovery.poll_lock(attempts.path / 'attempt.lock') as qualification_lock:
        require(discovery and qualification_lock, 'discovery or qualification is still running')
        yield


def _prepare(ship, request):
    require(ship.is_repository and _clean(ship), 'a committed and clean ship declaration is required')
    current = ships.load(ship.folder)
    require(current.release_qualification == ship.release_qualification and current.name == ship.name
            and current.program_pins.get(PROGRAM) == ship.program_pins.get(PROGRAM),
            'the declared qualification or baseline changed')
    require(current.tended_by is None and PROGRAM not in current.program_candidates,
            'a tender or separate candidate already controls the declaration')
    parent = _head(current)
    original, _ = _prior(current, parent)
    require(original == current.file.read_bytes(), 'the declaration is not the committed file')
    _readback(current, current.program_pins[PROGRAM])
    candidate = releases.staged_candidate(current.runtime)
    require(candidate is not None, 'the staged release is unavailable')
    if candidate.sha256 != request.digest:
        raise evidence.Refused('the requested digest differs from the staged release')
    pin = evidence.pin_for(current, candidate, request.admission_digest)
    values = dict(path=str(pin.path.relative_to(current.folder)), sha256=pin.sha256,
                  admission_sha256=pin.admission_sha256)
    edits = [('programs.' + PROGRAM, key, value) for key, value in values.items()]
    text, before, _, _ = ships._edited(current, edits)
    require(before.encode() == original and ships._from_text(text, current.folder).program_pins[PROGRAM] == pin,
            'the pin cannot be edited without another declaration change')
    started, result, daily_claim, proof = evidence.verify(current, request, candidate, pin)
    require(current.file.read_bytes() == original and _head(current) == parent and _clean(current)
            and releases.staged_candidate(current.runtime) == candidate, 'the release or declaration changed')
    claim = dict(request=asdict(request), parent=parent, after=sha256(text.encode()).hexdigest(),
                 started=started, result=result)
    if proof is not None:
        claim['compaction'] = proof
    if daily_claim is not None:
        claim['daily_claim'] = daily_claim
    return current, pin, edits, claim


def _interrupted(ship, folder, claim):
    try:
        restored = _restore(ship, claim)
    except Exception as error:
        raise Hold('publication did not finish and restoration needs review') from error
    _save(folder, 'aborted.json', dict(restored=restored))
    raise Hold('publication did not finish and the previous declaration was verified')


def _apply(ship, folder, request):
    claim = _saved(folder, 'claim.json')
    if claim is not None:
        if claim['request'] != asdict(request):
            raise evidence.Refused('this executable was claimed with different evidence')
        completed = _saved(folder, 'published.json')
        if completed is not None:
            if 'compaction' in claim or 'claim_sha256' in completed:
                require(completed.pop('claim_sha256', None) == sha256(canonical(claim)).hexdigest(),
                        'the compaction claim changed before notification')
            require(_head(ship) == completed['commit'] and _isolated(ship, claim['parent'], completed['commit'])
                    and sha256(ship.file.read_bytes()).hexdigest() == claim['after'], 'the publication changed')
            _readback(ship, ships.load(ship.folder).program_pins[PROGRAM])
            return Outcome(**completed)
        _interrupted(ship, folder, claim)

    current, pin, edits, claim = _prepare(ship, request)
    if 'compaction' in claim:
        from . import claude_trial_proof
        require(claude_trial_proof.supplemental(current, request) == claim['compaction'],
                'the measured compaction changed before publication')
    _save(folder, 'claim.json', claim)
    try:
        ships.set_values(current, edits)
        commit = _head(current)
        require(_isolated(current, claim['parent'], commit)
                and sha256(current.file.read_bytes()).hexdigest() == claim['after'],
                'the declaration commit is not the single requested change')
        _readback(current, pin, allow_trial=False)
        version = releases._active_version(pin)
        outcome = Outcome('published', f'Claude {version} is the default for the next natural launch.', commit)
        completed = asdict(outcome)
        if 'compaction' in claim:
            completed['claim_sha256'] = sha256(canonical(claim)).hexdigest()
        _save(folder, 'published.json', completed)
        return outcome
    except Exception as error:
        if _saved(folder, 'published.json') is not None:
            raise Hold('the publication completion needs reconciliation') from error
        _interrupted(current, folder, claim)


def _undo(ship, folder, commit):
    published = _saved(folder, 'published.json')
    require(published is not None and commit == published['commit'], 'no matching publication commit')
    claim = _saved(folder, 'claim.json')
    previous = _saved(folder, 'reverted.json')
    if previous is not None:
        require(_head(ship) == previous['commit'], 'the reverted declaration has changed')
        _readback(ship, _prior(ship, claim['parent'])[1].program_pins[PROGRAM])
        return Outcome(**previous)
    require(_isolated(ship, claim['parent'], commit), 'the publication commit is not isolated')
    if _saved(folder, 'reverting.json') is None:
        require(_head(ship) == commit and _clean(ship), 'the declaration changed since publication')
        _save(folder, 'reverting.json', dict(commit=commit))
    restored = _restore(ship, claim)
    outcome = Outcome('reverted', 'The previous Claude default was restored and verified for the next launch.', restored)
    _save(folder, 'reverted.json', asdict(outcome))
    return outcome


def _run(ship, *, request=None, rollback=None):
    if getattr(ship, 'release_qualification', None) is None or getattr(ship, 'tended_by', None) is not None:
        return Outcome('refused', 'Claude default publication requires this ship’s own declared qualification.')
    try:
        with _locked(ship) as (source, records):
            label = 'Claude default rollback' if rollback is not None else 'Claude default publication'
            scope = rollback
            try:
                if rollback is not None:
                    _, declared = _prior(ship, rollback)
                    digest = declared.program_pins[PROGRAM].sha256
                else:
                    digest = request.digest
                    if not valid_digest(digest) or not valid_digest(request.admission_digest):
                        raise evidence.Refused('both exact release digests are required')
                    scope = (digest, request.admission_digest)
                with _evidence_locks(source), releases._directory(records.path / digest, 0o700,
                                                                  create_in=records) as folder:
                    consumed = ('notified.json', 'aborted.json', 'reverting.json') if rollback is None else (
                        'revert-notified.json',)
                    if any(_saved(folder, name) is not None for name in consumed):
                        return Outcome('refused', 'This Claude result has already been consumed.')
                    _status(source, Outcome('held', label + ' is awaiting confirmation.'))
                    outcome = (_apply(ship, folder, request) if rollback is None else _undo(ship, folder, rollback))
                    reported = _notify(ship, source, folder, outcome)
                    if reported == outcome:
                        marker = 'notified.json' if rollback is None else 'revert-notified.json'
                        _save(folder, marker, dict(commit=outcome.commit))
                    return reported
            except Exception as error:
                why = str(error) if isinstance(error, Hold) else 'the release, evidence or declaration could not be verified'
                outcome = _notify(ship, source, records, Outcome('held', f'{label} held because {why}.'), scope)
                return Outcome('refused', outcome.message) if isinstance(error, evidence.Refused) else outcome
    except Exception:
        # There may be no usable publication folder in which to retain a notice or write status.
        outcome = Outcome('held', 'Claude default publication storage is busy or unavailable.')
        try:
            store = post.Store(ship.runtime)
            store.write(store.prepare('report', post.SHIP, ship.release_qualification.desk, outcome.message))
        except Exception:
            return Outcome('held', outcome.message + ' Desk notice unconfirmed.')
        return outcome


def publish_reviewed(ship, digest, admission_digest, *, attempt, review):
    """Internal entry for the reviewed command. It owns caller authorization, never the evidence checks here."""
    if type(attempt) is not int or attempt not in (2, 3, 4) or not isinstance(review, str) or not review:
        return Outcome('refused', 'A reviewed retry needs its attempt and original full review ID.')
    return _run(ship, request=Request(digest, admission_digest, attempt, review))


def publish_daily(ship, digest, admission_digest):
    """The daily service supplies the two digests after the counted first attempt."""
    return _run(ship, request=Request(digest, admission_digest, 1, None))


def revert(ship, commit):
    """Revert only the isolated declaration commit, reload and check the previous effective pin."""
    if not isinstance(commit, str) or not release_chain.OBJECT.fullmatch(commit):
        return Outcome('refused', 'A full publication commit is required.')
    return _run(ship, rollback=commit)


def published_for(ship, digest, admission_digest, review):
    """Trial retirement seam. Only the trial owner may retire its matching selection after this readback."""
    if not valid_digest(digest) or not valid_digest(admission_digest):
        return False
    try:
        with releases._directory(ship.runtime) as root, releases._state_folder(root) as source, \
                releases._directory(source.path / 'publication', 0o700) as records, \
                releases._directory(records.path / digest, 0o700) as folder:
            claim = _saved(folder, 'claim.json')
            if (not claim or _saved(folder, 'reverting.json') or not _saved(folder, 'notified.json')
                    or not _saved(folder, 'published.json')):
                return False
            request = claim['request']
            if (request['digest'], request['admission_digest'], request['review']) != (digest, admission_digest, review):
                return False
            attempt = request['attempt']
            if type(attempt) is not int:
                return False
            if attempt == 1:
                if review is not None or not release_chain.TOKEN.fullmatch(claim.get('daily_claim', '')):
                    return False
            elif (attempt not in (2, 3, 4) or not isinstance(review, str) or not review or 'daily_claim' in claim):
                return False
            current = ships.load(ship.folder)
            return (admission_keys.reference(current) == (digest, admission_digest)
                    and _readback(current, current.program_pins[PROGRAM]) is not None)
    except Exception:
        return False

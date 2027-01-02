"""Read a filed pool selection by exact id. Only the request queue can decide its outcome.

The retained file is reserved before publication and is never reused. It carries no answer
text. A report owed after an interrupted claim has one saved identity across service starts.
"""

import hashlib
import json
import os
import re
import secrets
import shlex

from . import durable, post, post_dir, request_answers, request_queue
from .ship import ShipError, valid_name


REQUEST = re.compile(r'(?:[01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]-select-[1-9][0-9]{0,6}-[0-9a-f]{8}')
NOTICE = re.compile(r'rep-[0-9]{8}-[0-9]{4}-ship-[0-9a-f]{4,12}')
DIGEST = re.compile('[0-9a-f]{64}')
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, ShipError)
WORDS = {
    'moved': 'moved to the requested pool',
    'current': 'already on the requested pool',
    'saved': 'already on the requested pool and saved for later starts',
    'staged': 'the move was staged for a handoff, final effect unknown',
    'refused': 'the service refused the selection',
    'held': 'the service reported no move',
    'cancelled': 'the waiting selection was cancelled',
    'superseded': 'a later selection replaced this one',
    'counted': 'applied by a counted fresh start',
    'stale': 'retired as stale by a counted fresh start',
    'unproved': 'outcome unknown because the counted start could not be proved',
    'failed': 'outcome unknown because the service reported a failure',
    'answered': 'the service answered, but the effect is unknown',
    'interrupted': request_queue.SELECTION_INTERRUPTED,
}


class Conflict(ShipError):
    """Never turn conflicting evidence into a failed request and a new answer."""


def _require(ok):
    if not ok:
        raise Conflict('selection evidence conflicts or is unreadable, retained without replay')


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _folder(runtime):
    return runtime / 'post' / 'selection-outcomes'


def _path(runtime, name):
    _require(REQUEST.fullmatch(name))
    return _folder(runtime) / f'{name}.json'


def _requester(runtime):
    """Join the caller's ancestry to one local launch. An environment name alone never counts."""
    from . import caller_seat, post_sender
    if runtime.name != 'runtime':
        return None  # recorded_panes looks under the ship's runtime only
    try:
        ancestry = caller_seat._ancestry()
        if not ancestry:
            return None
        panes = post_sender.recorded_panes([runtime.parent])
        matches = [(name, pid, start) for pid, start in ancestry
                   for _, name, pane, began in panes.get(pid, ()) if pane and began == start]
        if len(matches) != 1:
            return None
        name, pid, start = matches[0]
        if not valid_name(name) or '@' in name or os.environ.get('QD_SEAT') not in (None, '', name):
            return None
        proof = request_queue.own_proof(name, dict(pid=pid, start=start))
        if proof['filer_start']:
            return dict(name=name, **proof)
    except ERRORS:
        pass  # unproved callers have readback alone
    return None


def _save(runtime, row):
    saved = dict(row, check=_digest(json.dumps(row, sort_keys=True)))
    durable.replace_file(_path(runtime, row['request']), json.dumps(saved, sort_keys=True) + '\n')


def reserve(runtime, base, target, payload):
    """No request lock across filing. Exclusive creation also arbitrates simultaneous draws."""
    requester = _requester(runtime)
    for _ in range(16):
        name = f'{base}-{secrets.token_hex(4)}'
        path = runtime / 'requests' / f'{name}.json'
        if any(os.path.lexists(other) for other in (
                path, path.with_suffix('.done'), path.with_suffix('.claimed'),
                path.parent / 'failed' / path.name, request_queue.state_path(path))):
            continue
        try:
            os.close(post_dir.open_lock(_path(runtime, name), extra=os.O_EXCL))
        except FileExistsError:
            continue
        binding = dict(request=name, target=target, payload=_digest(payload), requester=requester)
        stamp = _digest(json.dumps(binding, sort_keys=True))
        _save(runtime, dict(**binding, stamp=stamp, result=None, answer=None, notice=None, posted=False))
        return path, stamp
    raise ShipError('could not reserve a new selection id, nothing filed')


def _read(runtime, name):
    row = json.loads(post_dir.read_text(_path(runtime, name), limit=16384))
    check = row.pop('check')
    _require(check == _digest(json.dumps(row, sort_keys=True)))
    binding = {k: row[k] for k in ('request', 'target', 'payload', 'requester')}
    _require(row.keys() == binding.keys() | {'stamp', 'result', 'answer', 'notice', 'posted'}
             and row['request'] == name and valid_name(row['target']) and DIGEST.fullmatch(row['payload'])
             and row['stamp'] == _digest(json.dumps(binding, sort_keys=True)))
    caller = row['requester']
    if caller is not None:
        _require(set(caller) == {'name', 'pane', 'pane_start', 'filer', 'filer_start'}
                 and valid_name(caller['name']) and '@' not in caller['name']
                 and all(type(caller[k]) is int and caller[k] > 0 for k in ('pane', 'filer'))
                 and all(caller[k].isascii() and caller[k].isdigit() for k in ('pane_start', 'filer_start')))
    _require((row['answer'] is None and row['result'] is None
              or row['result'] in WORDS and DIGEST.fullmatch(row['answer']))
             and type(row['posted']) is bool
             and (row['notice'] is None or caller and row['result'])
             and (not row['posted'] or row['notice'] is not None))
    if row['notice'] is not None:
        _message(row)
    return row


def _prior(path):
    answer = request_answers.read(path.with_suffix('.done'))
    if answer is None:
        return None
    _require(answer.text)
    return answer.text


def _bound(path, data, meta):
    _require('selection_counted_conflict' not in meta)
    row = _read(path.parent.parent, path.stem)
    raw = path.read_text()
    _require(meta.get('selection') == row['stamp'] and data['kind'] == 'select' and json.loads(raw) == data
             and data['seat'] == row['target'] and _digest(raw) == row['payload'])
    claimed = request_queue.claimed(path)
    if claimed is not False:
        _require(claimed is True and path.with_suffix('.claimed').read_text() == raw
                 and meta['claim_owner']['digest'] == row['payload'])
    return row


def before_claim(path, raw, meta):
    """A retained answer or a changed filing cannot become another selection."""
    try:
        row = _bound(path, json.loads(raw), meta)
        _require(request_queue.claimed(path) is False and row['result'] is None and _prior(path) is None)
    except ERRORS:
        raise Conflict('selection filing changed or already answered, retained') from None


def _classify(path, data, proof):
    seat, pool = data['seat'], data.get('pool')
    if (proof in (request_queue.SELECTION_INTERRUPTED, request_queue.RESTART_SETTLEMENT)
            or request_queue.STALE_CLAIM_ENDED in proof):
        return 'interrupted'
    if proof.startswith('outcome unknown: counted subscription start unproved.'):
        return 'unproved'
    if proof.startswith('failed:'):
        return 'failed'
    if proof.startswith('refused:'):
        return 'refused'
    if proof.startswith(f'{seat}: select request {path.stem} cancelled;'):
        return 'cancelled'
    if proof.startswith(f'{seat}: select request {path.stem} superseded by '):
        return 'superseded'
    if proof.startswith(f'{seat} not moved:'):
        return 'held'
    if pool:
        if proof.startswith(f'{seat}: {pool} is not one of its declared choices ('):
            return 'refused'
        if (proof.startswith(f'{seat}: ') and '. The handoff order ' in proof and
                'waits for its report and an idle break before starting a new conversation.' in proof):
            return 'staged'
        if proof.startswith(f'{seat}: selection of {pool} applied by counted fresh start '):
            return 'counted'
        if proof.startswith(f'{seat}: selection of {pool} retired as stale, '):
            return 'stale'
        if proof.startswith(f'{seat} moved to {pool} from '):
            return 'moved'
        if proof.startswith(f'{seat} is already on {pool}, saved for later starts'):
            return 'saved'
        if proof.partition('; retired pending ')[0] == f'{seat} is already on {pool}':
            return 'current'
    return 'answered'


def _line(row):
    return f"{row['target']}: selection request {row['request']} — {WORDS[row['result']]}."


def command(target, name):
    return shlex.join(['qd', 'set', target, '--outcome', name])


def _body(row):
    reason = '' if row['result'] == 'interrupted' else 'A service stop interrupted processing of your request. '
    return (f"{reason}{_line(row)} Check the result before asking again. "
            f"{command(row['target'], row['request'])}")


def _message(row):
    message = post.Message.from_json(row['notice'])
    _require(NOTICE.fullmatch(message.id) and message.at.tzinfo is not None
             and message.kind == 'report' and message.sender == post.SHIP
             and message.to == row['requester']['name'] and message.body == _body(row)
             and message.re is message.subject is message.due is message.speed is None
             and message.to_json() == row['notice'])
    return message


def record(path, data, meta, proof, *, interrupted=False, counted=None, publish=False, store=None):
    """Bind the answer before retirement. No post admission while the request lock is held."""
    runtime = path.parent.parent
    try:
        row = _bound(path, data, meta)
        prior = _prior(path)
        if prior is not None:
            _require(proof is None or prior == proof.strip())
            proof = prior
        _require(isinstance(proof, str) and proof.strip())
        answer = _digest(proof.strip())
        result = _classify(path, data, proof.strip())
        if counted and _classify(path, data, counted) in ('counted', 'stale') and proof.strip() != counted:
            # The next launch may displace the proof. Its disappearance cannot settle
            # the contradiction. Keep only the digest alongside the original evidence.
            meta['selection_counted_conflict'] = _digest(counted)
            request_queue.save_metadata(path, meta)
            raise Conflict('counted selection contradicts its answer')
        prepare = interrupted and row['requester'] is not None and row['notice'] is None
        if row['result'] is not None:
            _require((row['answer'], row['result']) == (answer, result))
        if 'terminal' in meta:
            _require(meta['terminal'].strip() == proof.strip())
        if publish and prior is None:
            # A cut between these saves leaves the complete answer. The client cannot remove
            # it until both the request and its claim have retired.
            durable.replace_file(path.with_suffix('.done'), proof + '\n')
        if row['result'] is None or prepare:
            row.update(answer=answer, result=result)
            if prepare:
                # The saved message itself is the debt. There is no second write to lose
                # between the interrupted outcome and the identity of its report.
                if not isinstance(store, post.Store):
                    store = post.Store(runtime)
                row['notice'] = store.prepare('report', post.SHIP, row['requester']['name'], _body(row)).to_json()
                _message(row)
            _save(runtime, row)
        return row['notice'] is not None and not row['posted']
    except ERRORS:
        raise Conflict('selection outcome unavailable or inconsistent, retained without replay') from None


def publish(path, proof):
    try:
        record(path, request_queue.load(path), request_queue.metadata(path), proof, publish=True)
    except ERRORS:
        raise Conflict('selection answer could not be confirmed, retained without replay') from None


def lookup(runtime, target, name):
    """Exact lookup. Never consult the current pool, read a launch, create a folder or dispatch."""
    if not REQUEST.fullmatch(name):
        raise ShipError('give the complete selection request id printed by qd set')
    try:
        row = _read(runtime, name)
        _require(row['target'] == target)
        path = runtime / 'requests' / f'{name}.json'
        prior = _prior(path)
        if prior is not None:
            _require(row['answer'] == _digest(prior))
        if path.exists():
            meta = request_queue.metadata(path)
            _require(_bound(path, request_queue.load(path), meta) == row)
            if 'terminal' in meta and row['answer']:
                _require(_digest(meta['terminal'].strip()) == row['answer'])
            if row['result'] is None:
                return f'{target}: selection request {name} is pending, outcome unknown.'
        if row['result'] is None:
            return f'{target}: selection request {name} has no recorded outcome, effect unknown.'
        return _line(row)
    except ERRORS:
        raise ShipError(f'{target}: selection outcome unknown for {name}, no matching verified result') from None


def _deliver(runtime, row):
    store = post.Store(runtime)
    message = _message(row)
    with post.admission(runtime, message.to, wait=0):
        try:
            existing = post_dir.read_text(store.dir / f'{message.id}.json', limit=16384)
        except FileNotFoundError:
            with post.fixed_report(store, message):
                store.new(message.kind, message.sender, message.to, message.body)
        else:
            _require(existing == row['notice'])
    _save(runtime, dict(row, posted=True))


def notices(service):
    """Recover once per service. Later passes only revisit outstanding notices."""
    runtime = service.runtime
    declared = getattr(getattr(service, 'ship', None), 'seats', None)
    if not declared:
        return
    pending = getattr(service, 'selection_notices', None)
    if pending is None:
        try:
            pending = {p.stem for p in post_dir.json_paths(_folder(runtime)) if REQUEST.fullmatch(p.stem)}
        except ERRORS as error:
            service.log('error', step='selection-notices', error=type(error).__name__)
            return
        service.selection_notices = pending
    for name in sorted(pending):
        try:
            if _path(runtime, name).lstat().st_size == 0:
                pending.discard(name)  # exclusive reservation before publication, never a report
                continue
            row = _read(runtime, name)
            if row['notice'] is not None and not row['posted']:
                # A cut after unlinking the request may still leave a bare claim.
                path = runtime / 'requests' / f'{name}.json'
                try:
                    path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    continue
                prior = _prior(path)
                _require((prior is None or _digest(prior) == row['answer']) and row['requester']['name'] in declared)
                _deliver(runtime, row)
            pending.discard(name)
        except ERRORS as error:
            service.log('error', step='selection-notice', request=name, error=type(error).__name__)

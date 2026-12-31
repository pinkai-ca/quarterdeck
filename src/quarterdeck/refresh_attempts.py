"""Counted fresh-start attempts: one bounded outcome per filed attempt, kept apart from the queue that carried it.

A counted fresh start is filed with the service alone (cli.relaunch, request_queue.file_counted). The durable queue
publication is the one filing point: before it nothing exists, and metadata without a published request is no
attempt. From that publication on the service owns the act. Until the service's first write, the published queue entry
(its metadata: the attempt's name and binding) is the attempt's pending identity; the service then writes this
attempt's record at its claim, marks it started when the act saves its use, and writes its terminal outcome before the
answer that ends the queue's evidence (request_queue.answer). The record is the attempt's alone, under its own name: a
later attempt never replaces it, and neither does the queue's retirement, the removal of an answer, nor the per-request
use file (handoff_refresh._save), whose checks stay authoritative.

Every field is fixed: names, ids, the launch binding, the joined record, booleans and one outcome word from OUTCOMES.
No proof line and no error text is kept. A missing or unreadable outcome reads 'unknown', which never
authorizes reuse. At most BOUND records per seat are kept; only settled ones are pruned.

A refused attempt also keeps its first refusing check as one label of REASON_WORDS (reason), and, where that check
carried one of the ship's own fixed reasons, that reason's label too (cause): read from the refusal's fixed forms
alone (refusal_reason), never its text, so nothing of a record, a screen or an error is kept. A refusal at the stop's
own last check, which the act carries in end_proof's words inside its own and the service records under its one
wrapper, names its fixed reason the same way (one form, _final_form); an approved act's refusal there carries its
approval reason in that same form (approval_words.at_stop). A form this version does not know reads OTHER. A record written before these fields stays valid
without them.

The seat is told the refusal of its own request by one report from the ship, in those fixed words and ids alone. The
report is prepared and saved with the outcome, in the same write (notice, notice_published false), then posted in its
exact saved bytes and marked. A preparation that fails, or a report that would not fit the bound, leaves it owed and
unprepared (notice None) with the outcome saved all the same. While it is owed the outcome line says so and the record
is never pruned; the service posts it (Service.refusal_notices), as does a later answer of the same request. A report
the store already holds under that id is only marked, so a replay never tells twice; a saved notice out of form is
never posted. The refusal itself is decided before any of this, unchanged."""
from __future__ import annotations

import functools
import json
import os
import re
import stat
from pathlib import Path

from . import durable, post
from .ship import ShipError

BOUND = 32  # records kept per seat; only settled ones are pruned
RECORD_BYTES = 4096  # one record's bound: a larger file is unreadable, never trusted
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,127}')
PHASES = ('claimed', 'started', 'done', 'failed', 'refused', 'unknown')
SETTLED = frozenset({'done', 'failed', 'refused', 'unknown'})  # ended: never filed again (a refused, unspent one excepted)
PRUNABLE = frozenset({'done', 'failed', 'refused'})  # resolved: unknown is unresolved, kept, and counts in the bound
OUTCOMES = ('done', 'refused-stale', 'refused-unsettled', 'refused-publication', 'refused-record-changed',
            'refused-launch-changed', 'refused-superseded', 'refused-cancelled', 'refused', 'failed-after-start',
            'unknown')
TARGET = ('seat', 'counted_request', 'handoff', 'origin')  # one act: its seat, request, handoff and launch
IDENTITY = (*TARGET, 'joined_record')  # an attempt's whole binding: the act and the record it was filed against
FIELDS = frozenset({'version', 'attempt', *IDENTITY, 'caller', 'own', 'release', 'filed_at', 'phase', 'outcome',
                    'unspent', 'updated_at'})
REASON_FIELDS = frozenset({'reason', 'cause'})  # a refused record's, optional: older records have neither
# The seat's one notice of its own refused request: the exact report saved with the outcome, before it is posted, and
# whether it has been posted. A record without them told nothing (another caller's, or written before notices).
NOTICE_FIELDS = frozenset({'notice', 'notice_published'})
NOTICE_BYTES = 2048

# The first refusing check of a refused attempt, and the fixed reason it carried, in fixed words. Each label names a
# form of the refusal the service and the act write; nothing of the refusal's own text is kept or told.
OTHER = 'other'
REASON_WORDS = {
    'queue-unreadable': "its queue could not be read",
    'not-at-rest': "it did not come to rest within the bound of its own request",
    'late': "it came to rest only after the bound of its own request",
    'release-unproved': "its self release request could not be proved",
    'filing-unproved': "its counted handoff filing could not be proved",
    'busy': "its counted fresh start was busy",
    'act-check': "the fresh start's own check refused it",
    'held': "a check before the fresh start refused it",
    'superseded': "a later request superseded it",
    'cancelled': "it was cancelled",
    'unsettled': "an earlier fresh start was unsettled",
    'publication': "its publication could not be proved",
    'stale': "its handoff was stale",
    'launch-changed': "its launch changed",
    'record-changed': "its joined record changed",
    OTHER: "a check this version does not name refused it",
}
CAUSE_WORDS = {
    'readiness-missing': "the release request had no readiness lines",
    'readiness-partial': "the release request had incomplete readiness lines",
    'readiness-mismatch': "the readiness lines did not match the release request and its handoff",
    'self-handoff-stale': "the self handoff was stale, or its posting turn could not be proved",
    'self-handoff-unfiled': "the exact self handoff had not been filed",
    'release-expired': "the time for the self release had passed",
    'turn-open': "its counted handoff turn had not ended",
    'turn-unproved': "its turn was open, or its last turn could not be proved complete",
    'handoff-stale': "its handoff was stale",
    'used': "its request or handoff was already used",
    'record-changed': "its joined record changed",
    'record-unjoined': "its record was not joined to the launch",
    'launch-changed': "the request was not addressed to the launch that runs now",
    'delivery-unconfirmed': "a delivery to it was not confirmed",
    'screen': "its screen could not be read, or showed a turn",
    'question': "its program was starting, or stopped at a question",
    'failure': "its last turn ended with a failure",
    'held': "a hold of the ship held it",
    'unsettled': "an earlier fresh start failed or was unsettled",
    'not-enabled': "its declaration does not set refresh = true",
    'provider-refused': "its provider refused the turn that took its handoff",
    'check-failed': "a check could not be made",
    'background-unproved': "its remaining tools were not proved to be its own background work",
    'foreground-open': "a foreground tool was open, or its end was not proved",
    'tools-unclassified': "its tool activity could not all be classified or read",
    'record-incomplete': "a row of its record was not proved complete and readable",
    'readings-disagree': "two readings of its record disagreed",
    'input-unaccounted': "its remaining input could not be accounted for",
    'error-unidentified': "the error in its handoff turn could not be identified",
    'posting-mismatch': "its counted handoff did not match the joined record and posting turn",
    'posting-turn-unproved': "its handoff was not proved posted in its last closed turn",
    'posting-changed': "its counted posting, record or permission changed since filing",
    'tail-unproved': "a later row of its record was not proved to be post-turn bookkeeping",
    'end-unproved': "its last turn's end was not proved by its record",
    'grouped-restart': "its grouped restart reading changed, or was unread",
    'report-predates': "its protected-work report predated the handoff",
    'attempt-record': "its fresh start record changed or could not be read",
}
# The counted approval's own fixed reasons (approval_words.REASONS), each under its key.
def _approval_causes():
    from .approval_words import REASONS
    return {f'approval-{key}': text for key, text in REASONS.items()}


CAUSE_WORDS.update(_approval_causes())

# Fixed reasons a program's reader composes inline, which the counted act carries as they are (their source module
# keeps them; tests compare each with it word for word).
_READER_CAUSES = {
    'the ship cannot classify all tool activity, so it cannot rule out unfinished foreground work':
        'tools-unclassified',
    'the ship cannot prove that every record row is complete and readable': 'record-incomplete',
    'the ship cannot prove that the last turn ended': 'turn-unproved',
    'a foreground tool is still open': 'foreground-open',
    'the second reading shows an unresolved failure': 'failure',
    'the second reading still cannot account for the input': 'input-unaccounted',
    'the two readings disagree about the time of the last input': 'readings-disagree',
    'the two readings disagree about which tools are active': 'readings-disagree',
    'the two readings disagree about what is waiting in the queue': 'readings-disagree',
    "the ship cannot prove that the remaining tools are this seat's own background work": 'background-unproved',
    'the ship cannot establish when the remaining input arrived': 'input-unaccounted',
    'the ship cannot identify the error in the handoff turn': 'error-unidentified',
}
# The outcome word already names some causes; a held form that carries no known cause keeps that one.
_OUTCOME_CAUSE = {'refused-stale': 'handoff-stale', 'refused-record-changed': 'record-changed',
                  'refused-launch-changed': 'launch-changed', 'refused-unsettled': 'unsettled',
                  'refused-publication': 'approval-publication'}


def folder(runtime: Path, seat: str) -> Path:
    if not NAME.fullmatch(seat):
        raise ShipError('an attempt needs a plain seat name')
    return Path(runtime) / 'post' / 'refresh-attempts' / seat


def path(runtime: Path, seat: str, attempt: str) -> Path:
    if not NAME.fullmatch(attempt):
        raise ShipError('an attempt needs a plain name')
    return folder(runtime, seat) / f'{attempt}.json'


def counted(meta) -> bool:
    """Whether a relaunch request's metadata carries a counted attempt's binding."""
    return (isinstance(meta, dict) and isinstance(meta.get('attempt'), str) and NAME.fullmatch(meta['attempt'])
            is not None and isinstance(meta.get('expected_handoff'), str) and bool(meta['expected_handoff']))


def binding(meta, seat, data) -> dict:
    """The attempt's binding as its filer published it: the metadata's binding and the request body's own option."""
    return dict(attempt=meta['attempt'], seat=seat, counted_request=meta.get('counted_request'),
                handoff=meta.get('expected_handoff'), origin=meta.get('origin'),
                joined_record=meta.get('counted_record'), caller=meta.get('caller'),
                own='own' in meta,
                release=(data.get('release') is True) if isinstance(data, dict) and data else meta.get('attempt_release')
                is True,
                filed_at=meta.get('created_at'))


def _valid(record) -> bool:
    if not isinstance(record, dict):
        return False
    extra = record.keys() - FIELDS
    if not FIELDS <= record.keys() or extra - REASON_FIELDS - NOTICE_FIELDS:
        return False
    # A notice only on the seat's own refused record with its reason, its two fields together and in form.
    # A notice of None is owed and not yet prepared; a posted notice is always a saved one.
    if extra & NOTICE_FIELDS and (extra & NOTICE_FIELDS != NOTICE_FIELDS or record.get('own') is not True
                                  or 'reason' not in record or type(record['notice_published']) is not bool
                                  or record['notice'] is None and record['notice_published'] is True
                                  or record['notice'] is not None and (not isinstance(record['notice'], str)
                                                                       or len(record['notice'].encode())
                                                                       > NOTICE_BYTES)):
        return False
    # A reason only on a refused record, with a known label; a cause only beside a reason, with a known label.
    if extra and (record.get('phase') != 'refused' or record.get('reason') not in REASON_WORDS
                  or 'cause' in record and record['cause'] not in CAUSE_WORDS):
        return False
    return (record['version'] == 1
            and isinstance(record['attempt'], str) and NAME.fullmatch(record['attempt']) is not None
            and isinstance(record['seat'], str) and record['phase'] in PHASES and record['outcome'] in (None, *OUTCOMES)
            and isinstance(record['own'], bool) and isinstance(record['release'], bool)
            and isinstance(record['unspent'], bool)
            and (record['phase'] in SETTLED) == (record['outcome'] is not None))


def read(file: Path) -> dict:
    """One record, bounded and validated; anything else raises, and its caller holds."""
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_BYTES:
            raise ValueError('attempt record out of form')
        raw = os.read(fd, RECORD_BYTES + 1)
    finally:
        os.close(fd)
    record = json.loads(raw)
    if not _valid(record) or record['attempt'] != file.stem:
        raise ValueError('attempt record out of form')
    return record


def records(runtime: Path, seat: str) -> list[dict]:
    """This seat's records alone. An unreadable one raises: nothing is decided past it."""
    where = folder(runtime, seat)
    try:
        names = sorted(entry for entry in os.listdir(where) if entry.endswith('.json'))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            record = read(where / name)
        except FileNotFoundError:
            continue  # pruned meanwhile
        except (OSError, ValueError, TypeError) as error:
            raise ShipError(f'{seat}: a counted fresh-start attempt record cannot be read ({name}); held') from error
        if record['seat'] != seat:
            raise ShipError(f'{seat}: a counted fresh-start attempt record names another seat ({name}); held')
        found.append(record)
    return found


def _write(runtime: Path, record: dict) -> None:
    text = json.dumps(record, sort_keys=True) + '\n'
    if not _valid(record) or len(text.encode()) > RECORD_BYTES:
        raise ShipError('attempt record out of form; not written')
    target = path(runtime, record['seat'], record['attempt'])
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def _existing(runtime, seat, attempt):
    try:
        return read(path(runtime, seat, attempt))
    except FileNotFoundError:
        return None


def claimed(runtime: Path, request: Path, meta: dict, data: dict) -> None:
    """The service's first write for this attempt, at its claim: the binding from the queue metadata, phase claimed.
    A record already written (a claim taken again after a service restart) keeps its phase."""
    seat = data.get('seat')
    if data.get('kind') != 'relaunch' or not isinstance(seat, str) or not counted(meta):
        return
    if _existing(runtime, seat, meta['attempt']) is not None:
        return
    now = post.now().isoformat()
    _write(runtime, dict(binding(meta, seat, data), version=1, phase='claimed', outcome=None, unspent=False,
                         updated_at=now))


def started(runtime: Path, request: Path | None) -> None:
    """The act saved its use: the attempt is started. Only a claimed record moves; nothing is created here."""
    if request is None:
        return
    from . import request_queue
    try:
        meta = request_queue.metadata(request)
        data = request_queue.load(request.with_suffix('.claimed')) if not request.exists() else request_queue.load(request)
    except (OSError, ValueError, ShipError):
        return
    seat = data.get('seat') if isinstance(data, dict) else None
    if not isinstance(seat, str) or not counted(meta):
        return
    record = _existing(runtime, seat, meta['attempt'])
    if record is not None and record['phase'] == 'claimed':
        _write(runtime, dict(record, phase='started', updated_at=post.now().isoformat()))


def classify(proof: str, *, seat: str, counted_request, was_started: bool) -> tuple[str, str]:
    """(phase, outcome) for a request's answer, by its fixed forms alone. Only the act's own start line is done."""
    from .handoff_refresh import COUNTED_UNSETTLED, started_line
    from .harness.resume_target import NEW_CONVERSATION
    first = proof.splitlines()[0] if proof.strip() else ''
    if isinstance(counted_request, str):
        # The start line for this seat and request, first; or immediately after this seat's own explicit-fresh line
        # (Seat.fresh puts it first for a person's seat). Exact lines at literal LF boundaries, nothing later.
        start = started_line(seat, counted_request)
        lines = proof.split('\n')
        if lines[0] == start or (lines[0] == f'{seat} {NEW_CONVERSATION} on the explicit fresh request.'
                                 and len(lines) > 1 and lines[1] == start):
            return 'done', 'done'
    lowered = proof.lower()
    if first.startswith('failed:'):
        # After its use was saved it failed after it began; a failure the record never saw start proves nothing.
        return ('failed', 'failed-after-start') if was_started else ('unknown', 'unknown')
    from .request_queue import STALE_CLAIM_ENDED
    if first.startswith('unknown:') or 'outcome unknown' in lowered or STALE_CLAIM_ENDED in proof:
        return 'unknown', 'unknown'  # a dead claim, cancelled or settled after its owner ended: its use is unknown
    # The stop's own last-check refusal (_final_form) is the act's: no other request superseded or cancelled it, and
    # the fixed reason inside it may carry those words (an approved act's 'options' names a cancellation).
    stop = _final_form().fullmatch(first) is not None
    if 'superseded' in lowered and not stop:
        return 'refused', 'refused-superseded'
    if 'cancel' in lowered and not stop:
        return 'refused', 'refused-cancelled'
    if first.startswith('refused:') or not was_started:
        if COUNTED_UNSETTLED in proof or 'unsettled' in lowered:
            return 'refused', 'refused-unsettled'
        if 'launch changed' in lowered:
            return 'refused', 'refused-launch-changed'
        if 'record' in lowered and ('changed' in lowered or 'not joined' in lowered):
            return 'refused', 'refused-record-changed'
        if 'publication' in lowered or 'posting proof' in lowered:
            return 'refused', 'refused-publication'
        if 'stale' in lowered:
            return 'refused', 'refused-stale'
        return 'refused', 'refused'
    return 'unknown', 'unknown'


_WAITED = re.compile(r'refused: \S+ did not come to rest within [0-9.]+ s of its own fresh start request: (.*); '
                     r'nothing was applied')
_LATE = re.compile(r'refused: \S+ came to rest only after [0-9.]+ s of its own fresh start request; '
                   r'nothing was applied')
_ACT = re.compile(r'refused: \S+: not started fresh on request \S+: (.*?); nothing was ended')
_HELD = re.compile(r'refused: \S+: (.*); no deferred fresh start')
_DECIDED = {'refused-superseded': 'superseded', 'refused-cancelled': 'cancelled'}  # by another request, first
_BY_OUTCOME = {'refused-unsettled': 'unsettled', 'refused-publication': 'publication', 'refused-stale': 'stale',
               'refused-launch-changed': 'launch-changed', 'refused-record-changed': 'record-changed'}


@functools.cache
def _exact() -> dict:
    """The ship's own fixed reasons matched whole, each with its label."""
    from . import counted_reply
    from .handoff_refresh import STALE_HANDOFF, TAIL_UNPROVED
    return {counted_reply.BACKGROUND_UNPROVED: 'background-unproved',
            'its turn or a foreground tool has not proved its end': 'foreground-open',
            'its counted handoff does not match the joined record and posting turn': 'posting-mismatch',
            'its handoff may be stale because the ship cannot prove it was posted in the last closed turn':
                'posting-turn-unproved',
            'its counted posting, record or permission changed since filing': 'posting-changed',
            TAIL_UNPROVED: 'tail-unproved',
            'its grouped restart reading changed': 'grouped-restart',
            'its grouped restart reading changed at the stop': 'grouped-restart',
            'grouped restart unread and its explicit recovery is unproved': 'grouped-restart',
            'its protected-work report predates the handoff': 'report-predates',
            'its counted fresh start record changed': 'attempt-record',
            'a fresh start record cannot be read': 'attempt-record',
            'a delivery to it is in progress or not confirmed': 'delivery-unconfirmed',
            counted_reply.MISSING: 'readiness-missing', counted_reply.PARTIAL: 'readiness-partial',
            counted_reply.MISMATCH: 'readiness-mismatch', counted_reply.STALE: 'self-handoff-stale',
            counted_reply.UNFILED: 'self-handoff-unfiled',
            'the time for this self release has passed': 'release-expired',
            'its counted handoff turn has not ended': 'turn-open',
            'its turn is open or its record cannot be read': 'turn-unproved',
            'its counted handoff is stale or its latest turn is unproved': 'turn-unproved',
            STALE_HANDOFF: 'handoff-stale',
            'order already used': 'used',
            'its joined record changed': 'record-changed', 'its record changed while it was read': 'record-changed',
            'its record is not joined to this launch': 'record-unjoined',
            'the request is not addressed to the launch that runs now': 'launch-changed',
            'its delivery attempts cannot all be read': 'delivery-unconfirmed',
            'its screen cannot be read, or shows a turn': 'screen',
            'its program is starting or stopped at a question': 'question',
            'its declaration does not set refresh = true': 'not-enabled'}


def _cause(text: str) -> str | None:
    """The label of one of the ship's own fixed reasons that a refusal carried, or None where it carried another."""
    from .handoff_refresh import UNPROVED_END
    exact = _exact()
    if text in exact:
        return exact[text]
    if text in _READER_CAUSES:
        return _READER_CAUSES[text]
    from .approval_words import REASONS, words
    approval = {variant: f'approval-{key}' for key, reason in REASONS.items()
                for variant in (reason, words(key), words(key).rstrip('.'))}
    if text in approval:  # the reason alone, as the approved act words it (approval_words.words), or at the stop (at_stop)
        return approval[text]
    for prefix, carried in (('its last turn is not proved complete: ', UNPROVED_END),
                            ('its tools are open or cannot all be read', None)):
        if text.startswith(prefix):
            if carried is None:
                return 'tools-unclassified'  # its queue's own reason may follow: never kept
            inner = text[len(prefix):]
            return 'end-unproved' if inner == carried else _cause(inner) or 'turn-unproved'
    for prefix, label in (('its handoff is stale', 'handoff-stale'), ('its handoff may be stale', 'handoff-stale'),
                          ('a delivery to it ', 'delivery-unconfirmed'), ('its last turn ended with', 'failure'),
                          ('it is held', 'held'), ('its provider refused the turn', 'provider-refused'),
                          ('a check could not be made', 'check-failed'),
                          ('an earlier fresh start of ', 'unsettled')):
        if text.startswith(prefix):
            return label
    if text.endswith(' was already used'):
        return 'used'
    return None


# Service.requests answers a ShipError as f'refused: {error}'. The counted act's refusal at the stop reaches it as
# one: Seat._fresh_with_counted_handoff raises end_proof.Held with the act's own 'refused: ...' line, unchanged, so the
# outcome the service settles carries exactly this one wrapper before the act's line.
SERVICE_REFUSED = 'refused: '


@functools.cache
def _final_form() -> re.Pattern:
    """The service's answer to a counted start refused at the stop's own last check (Seat._require_counted_handoff),
    the launch intact: its one wrapper (SERVICE_REFUSED) around the act's refusal, which carries that check's fixed
    reason in end_proof's words, 'refused: refused: <seat>: not started fresh on request <id>: its start was refused
    before the stop (<seat>: not started fresh; ... <reason>.); nothing was ended...'. Composed from those sources, so
    it follows their words; exactly one wrapper, never a search or a repeated strip. The seat's name is bound once,
    outer and inner alike; the reason is read only for its fixed label."""
    from types import SimpleNamespace
    from . import end_proof
    from .compaction import PREFLIGHT_REFUSED
    head, tail = end_proof.words(SimpleNamespace(name='\0'), 'fresh', '\1', look=False).split('\1')
    before, after = head.split('\0')
    return re.compile(re.escape(SERVICE_REFUSED) + r'refused: (?P<seat>.+?): not started fresh on request \S+: '
                      + re.escape(PREFLIGHT_REFUSED) + r' \(' + re.escape(before) + r'(?P=seat)' + re.escape(after)
                      + r'(?P<why>.*?)' + re.escape(tail) + r'\); nothing was ended(?:; .*)?')


def refusal_reason(proof: str, outcome: str) -> tuple[str, str | None]:
    """(reason, cause) of a refused attempt: its first refusing check, by the fixed form of the service's or the act's
    refusal, and the fixed reason that check carried where it is one of the ship's own. Labels of REASON_WORDS and
    CAUSE_WORDS alone; a form not known here is OTHER. Pure: no text of the refusal is returned."""
    from .service import QUEUE_REFUSAL
    first = proof.splitlines()[0] if proof.strip() else ''
    if first == QUEUE_REFUSAL:
        return 'queue-unreadable', None
    if (found := _WAITED.fullmatch(first)) is not None:
        return 'not-at-rest', _cause(found.group(1))
    if _LATE.fullmatch(first) is not None:
        return 'late', None
    if first == 'refused: the self release request cannot be proved':
        return 'release-unproved', None
    if first == 'refused: the counted handoff filing cannot be proved':
        return 'filing-unproved', None
    if first.startswith('refused: ') and first.endswith(': its counted fresh start is busy; nothing was ended'):
        return 'busy', None
    if outcome in _DECIDED:
        return _DECIDED[outcome], None
    if (found := _final_form().fullmatch(first)) is not None:  # the stop's last check, its reason in its own words
        return 'act-check', _cause(found.group('why')) or _OUTCOME_CAUSE.get(outcome)
    if (found := _ACT.match(first)) is not None:
        return 'act-check', _cause(found.group(1)) or _OUTCOME_CAUSE.get(outcome)
    if (found := _HELD.fullmatch(first)) is not None:
        return 'held', _cause(found.group(1)) or _OUTCOME_CAUSE.get(outcome)
    return _BY_OUTCOME.get(outcome, OTHER), None


def reason_words(entry) -> str | None:
    """A refused record's first refusing check, and the reason it carried, in fixed words; None for any other record
    and for one written before reasons were kept."""
    reason = entry.get('reason')
    if entry.get('phase') != 'refused' or reason not in REASON_WORDS:
        return None
    cause = entry.get('cause')
    return REASON_WORDS[reason] + (f': {CAUSE_WORDS[cause]}' if cause in CAUSE_WORDS else '')


def notice(entry) -> str:
    """The one report that tells a seat its own request was refused: ids and fixed words alone."""
    unspent = ' It is unspent.' if entry.get('unspent') else ''
    return (f"{entry['seat']}: your own fresh start request was refused before anything was ended (attempt "
            f"{entry['attempt']}, request {entry.get('counted_request')}, handoff {entry.get('handoff')}): "
            f"{reason_words(entry)}.{unspent} qd fresh {entry['seat']} --outcome {entry['attempt']} reads it.")


def _attempt_unspent(runtime, seat, counted_request) -> bool:
    """Whether a refused attempt left its request unspent, by the existing per-request use rule (handoff_refresh.check):
    every use for this request, read by its request first and whatever its time, must be this seat's refusal saved as
    unspent. No use at all means the act never began. An unreadable, inconsistent or spent use, older than this filing
    or not, means spent; so does a use record that cannot be read at all."""
    from . import handoff_refresh
    try:
        uses = [use for use in handoff_refresh.records(runtime) if use.get('order') == counted_request]
    except Exception:
        return False
    return all(use.get('seat') == seat and use.get('phase') == 'refused' and use.get('unspent') is True
               for use in uses)


def settle(runtime: Path, request: Path, proof: str) -> tuple[str, str] | None:
    """The attempt's terminal outcome, written by the service alone before its answer (Service: its answers and
    finish_request_terminal). Where its claim record was never written, it is made here from the queue's metadata and
    body. A failure to save raises to the service, which answers anyway, never replays, and keeps the queue's metadata
    as the last evidence: lookup then reads the attempt as unknown. Returns (seat, attempt) where the seat is owed a
    notice still unposted when it returns, for the service to post on a later pass (Service.refusal_notices); else
    None."""
    from . import request_queue
    meta = request_queue.metadata(request)
    if not counted(meta):
        return
    raw = request if request.exists() else request.with_suffix('.claimed')
    data = request_queue.load(raw)
    seat = data.get('seat') if isinstance(data, dict) else None
    if data.get('kind') != 'relaunch' or not isinstance(seat, str):
        return
    record = _existing(runtime, seat, meta['attempt'])
    if record is not None and record['phase'] in SETTLED:
        # Settled once; a later answer of the same request never rewrites its outcome. A notice owed with it and not
        # yet posted is posted now, the same report under its saved id, never a second one.
        return _try_deliver(runtime, record)
    base = record or dict(binding(meta, seat, data), version=1, phase='claimed', outcome=None, unspent=False,
                          updated_at=None)
    phase, outcome = classify(proof, seat=seat, counted_request=base['counted_request'],
                              was_started=base['phase'] == 'started')
    unspent = phase == 'refused' and _attempt_unspent(runtime, seat, base['counted_request'])
    entry = dict(base, phase=phase, outcome=outcome, unspent=unspent, updated_at=post.now().isoformat())
    if phase == 'refused':
        reason, cause = refusal_reason(proof, outcome)
        entry['reason'] = reason
        if cause is not None:
            entry['cause'] = cause
        if entry['own'] is True:
            # The notice is owed from this write on, with the outcome: the exact report is prepared and saved with it
            # where it can be, so that a cut or a failed post leaves it saved, to be posted under the same id, never
            # lost or posted twice. A preparation that fails, or a report that would not fit the record, leaves it
            # owed and unprepared (notice None); the outcome is saved all the same, and deliver prepares it later.
            entry.update(notice=None, notice_published=False)
            with_intent = _prepared(runtime, entry)
            if with_intent is not None:
                entry = with_intent
    _write(runtime, entry)
    prune(runtime, seat)
    return _try_deliver(runtime, entry)


# Failures a notice's look can meet: a post that cannot be written, a saved notice out of form, any malformed shape.
NOTICE_FAILURES = (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError)


def _prepared(runtime: Path, record: dict) -> dict | None:
    """The record with its notice prepared (Store.prepare: a fresh id, nothing written to the post), where it can be
    prepared and the record still fits its bound; else None."""
    try:
        message = post.Store(runtime).prepare('report', post.SHIP, record['seat'], notice(record))
        candidate = dict(record, notice=message.to_json())
        _notice_message(candidate)
    except NOTICE_FAILURES:
        return None
    text = json.dumps(candidate, sort_keys=True) + '\n'
    return candidate if _valid(candidate) and len(text.encode()) <= RECORD_BYTES else None


def _try_deliver(runtime: Path, record: dict) -> tuple[str, str] | None:
    """Post the owed notice where it can be posted now; (seat, attempt) where it is still owed after this look, else
    None. The outcome is saved already, so a failure here never reaches the service as an unsaved outcome: the record
    stays unposted, its line says so, and the service posts it on a later pass."""
    if record.get('notice_published') is not False:
        return None
    try:
        deliver(runtime, record)
        return None
    except NOTICE_FAILURES:
        return record['seat'], record['attempt']


def _notice_message(record: dict):
    """The saved notice, exactly as the record's own words compose it: the ship's standalone report to the record's
    seat, with no other field, under an id of the ship's own form, whose body is this attempt's notice word for word,
    in the exact bytes a post of it writes. Anything else, any malformed shape included, raises ShipError."""
    saved = record['notice']
    refused = ShipError(f"{record['seat']}: attempt {record['attempt']}: its saved notice is out of form; not posted")
    try:
        data = json.loads(saved)
        if not isinstance(data, dict) or set(data) != _MESSAGE_KEYS:
            raise refused
        message = post.Message.from_json(saved)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise refused from None
    if (message.to_json() != saved or _NOTICE_ID.fullmatch(message.id) is None or message.at.tzinfo is None
            or (message.kind, message.sender, message.to, message.re, message.subject, message.due, message.speed)
            != ('report', post.SHIP, record['seat'], None, None, None, None)
            or message.body != notice(record)):
        raise refused
    return message


_MESSAGE_KEYS = frozenset({'id', 'kind', 'from', 'to', 'at', 'body', 're', 'subject', 'due', 'speed'})
_NOTICE_ID = re.compile(r'rep-[0-9]{8}-[0-9]{4}-' + re.escape(post.SHIP) + r'-[0-9a-f]{4,12}')


def deliver(runtime: Path, record: dict) -> None:
    """Post a record's owed notice once and mark it posted. An unprepared one is prepared and saved first. A notice the
    store already holds under its id is that same post when its bytes are the saved ones, and is only marked; other
    bytes there raise and post nothing. A failure raises (NOTICE_FAILURES) and leaves the record unposted, which its
    outcome line shows, for the next look."""
    if record['notice'] is None:
        prepared = _prepared(runtime, record)
        if prepared is None:
            raise ShipError(f"{record['seat']}: attempt {record['attempt']}: its notice cannot be prepared yet")
        _write(runtime, prepared)
        record = prepared
    message = _notice_message(record)
    store = post.Store(runtime)
    target = store.dir / f'{message.id}.json'
    with post.admission(runtime, message.to):
        try:
            existing = target.read_text()
        except FileNotFoundError:
            existing = None
        if existing is None:
            with post.fixed_report(store, message):  # its exact saved bytes: _notice_message proved them canonical
                store.new(message.kind, message.sender, message.to, message.body)
        elif existing != record['notice']:
            raise ShipError(f"{record['seat']}: attempt {record['attempt']}: another post holds its notice's id")
    current = _existing(runtime, record['seat'], record['attempt'])
    if current is not None and current.get('notice') == record['notice'] and current['notice_published'] is False:
        _write(runtime, dict(current, notice_published=True))


def unposted(runtime: Path, seat: str) -> tuple[list[str], bool]:
    """The service's recovery look at one seat: the attempts that still owe their notice, each record read on its own,
    and whether every record was read. An unreadable one, or one naming another seat, is passed over, so the others
    still count, and the look is incomplete, for the service to look at this seat again. A folder that cannot be
    listed raises."""
    where = folder(runtime, seat)
    try:
        names = sorted(entry for entry in os.listdir(where) if entry.endswith('.json'))
    except FileNotFoundError:
        return [], True
    owed, complete = [], True
    for name in names:
        try:
            record = read(where / name)
        except FileNotFoundError:
            continue  # pruned meanwhile
        except (OSError, ValueError, TypeError):
            complete = False
            continue
        if record['seat'] != seat:
            complete = False
        elif record.get('notice_published') is False:
            owed.append(record['attempt'])
    return owed, complete


def deliver_owed(runtime: Path, seat: str, attempt: str) -> bool:
    """Post one attempt's owed notice, reading that record alone, which must still name this seat. True where nothing
    is owed any more (posted now, posted already, or the record gone); a failure raises (NOTICE_FAILURES)."""
    record = _existing(runtime, seat, attempt)
    if record is None:
        return True
    if record['seat'] != seat:
        raise ShipError(f'{seat}: attempt {attempt}: its record names another seat; its notice is not posted')
    if record.get('notice_published') is not False:
        return True
    deliver(runtime, record)
    return True


def prune(runtime: Path, seat: str) -> None:
    """Keep at most BOUND records: the oldest settled ones go; a pending or unresolved one never does, and neither does
    one whose notice to its seat is still owed."""
    try:
        kept = records(runtime, seat)
    except ShipError:
        return  # an unreadable record holds every decision; nothing is pruned past it
    # A record still owing its notice is kept until the notice is posted, whatever the bound.
    settled = sorted((r for r in kept if r['phase'] in PRUNABLE and r.get('notice_published') is not False),
                     key=lambda r: (r['updated_at'] or '', r['attempt']))
    for record in settled[:max(0, len(kept) - BOUND)]:
        path(runtime, seat, record['attempt']).unlink(missing_ok=True)


def _queue_entries(runtime: Path, seat: str) -> dict:
    """Published, unsettled queue entries of this seat that carry a counted attempt: pending identity until the
    service's first write."""
    from . import request_queue
    found = {}
    where = Path(runtime) / 'requests'
    try:
        names = sorted(os.listdir(where))
    except FileNotFoundError:
        return found
    for name in names:
        if not name.endswith(('.json', '.claimed')):
            continue
        entry = where / name
        request = entry.with_suffix('.json')
        try:
            data = request_queue.load(entry)
            meta = request_queue.metadata(request)
        except FileNotFoundError:
            continue  # moved meanwhile: the caller's second scan sees where it went
        except (OSError, ValueError, TypeError, ShipError):
            continue  # an unrelated unreadable request keeps its own named outcome
        if not isinstance(data, dict) or data.get('kind') != 'relaunch' or data.get('seat') != seat or not counted(meta):
            continue  # a cancelled or superseded attempt stays pending here until the service settles its intent
        found[meta['attempt']] = dict(binding(meta, seat, data),
                                      phase='filed' if name.endswith('.json') else 'claimed',
                                      outcome=None, unspent=False, source='queue')
    return found


def _state_entries(runtime: Path, seat: str) -> dict:
    """Bindings the queue kept past its request: metadata the service touched (a claim or a terminal intent) whose
    request file and claim are gone, with no record written. Its outcome could not be saved: it is unknown, and never
    filed again. Metadata no service touched is the orphan of a cut filing, and no attempt."""
    from . import request_queue
    found = {}
    state = Path(runtime) / 'request-state'
    try:
        names = sorted(os.listdir(state))
    except FileNotFoundError:
        return found
    for name in names:
        if not name.endswith('.state'):
            continue
        request = Path(runtime) / 'requests' / f'{name[:-len(".state")]}.json'
        if os.path.lexists(request) or os.path.lexists(request.with_suffix('.claimed')):
            continue  # still published: _queue_entries reads it
        try:
            meta = request_queue.metadata(request)
        except (OSError, ValueError, TypeError, ShipError):
            continue
        if (not counted(meta) or meta.get('attempt_seat') != seat
                or not ('claim_owner' in meta or 'terminal' in meta)):
            continue
        found[meta['attempt']] = dict(binding(meta, seat, {}), phase='unknown', outcome='unknown', unspent=False,
                                      source='state')
    return found


def _published(runtime: Path, attempt: str) -> bool:
    request = Path(runtime) / 'requests' / f'{attempt}.json'
    return os.path.lexists(request) or os.path.lexists(request.with_suffix('.claimed'))


def _scan(runtime: Path, seat: str) -> list[dict]:
    entries = {}
    for record in records(runtime, seat):
        entry = dict(record, source='record')
        if record['phase'] not in SETTLED and not _published(runtime, record['attempt']):
            # Claimed or started, and its queue evidence is gone without a saved outcome: unknown, never pending.
            entry.update(phase='unknown', outcome='unknown', unspent=False)
        entries[record['attempt']] = entry
    for attempt, entry in {**_state_entries(runtime, seat), **_queue_entries(runtime, seat)}.items():
        entries.setdefault(attempt, entry)
    return sorted(entries.values(), key=lambda e: (e.get('filed_at') or '', e['attempt']))


def lookup(runtime: Path, seat: str) -> list[dict]:
    """Every attempt of this seat: its records, then its published entries not yet recorded. Read twice to agree; a
    request that keeps moving while read holds. Read only."""
    for _ in range(3):
        first, second = _scan(runtime, seat), _scan(runtime, seat)
        if first == second:
            return second
    raise ShipError(f'{seat}: its counted fresh-start attempts kept moving while read; held')


def target(entry) -> tuple:
    return tuple(entry.get(key) for key in TARGET)


def identity(entry) -> tuple:
    return tuple(entry.get(key) for key in IDENTITY)


def line(entry) -> str:
    """One attempt in fixed words and ids only."""
    phase = entry['phase']
    state = entry['outcome'] if phase in SETTLED else ('pending' if phase == 'filed' else phase)
    unspent = ', unspent' if entry.get('unspent') else ''
    words = reason_words(entry)
    reason = f'; reason: {words}' if words else ''
    told = '; its notice to the seat is not yet posted' if entry.get('notice_published') is False else ''
    return (f"attempt {entry['attempt']}: request {entry.get('counted_request')}, handoff {entry.get('handoff')}, "
            f"filed {entry.get('filed_at')}: {state}{unspent}{reason}{told}")


def render(runtime: Path, seat: str, attempt: str | None = None) -> str:
    """qd fresh SEAT --outcome [ATTEMPT]: read only, with or without the service. It never files, selects or starts."""
    entries = lookup(runtime, seat)
    if attempt:
        if not NAME.fullmatch(attempt):
            raise ShipError(f'{seat}: {attempt!r} is not an attempt name')
        chosen = [entry for entry in entries if entry['attempt'] == attempt]
        if len(chosen) != 1:
            return (f'{seat}: attempt {attempt}: unknown; no record or published request of it can be read. '
                    'That never means nothing started.')
        return f'{seat}: {line(chosen[0])}'
    if not entries:
        return f'{seat}: no counted fresh-start attempt is recorded or pending'
    return '\n'.join([f'{seat}: counted fresh-start attempts, newest first:',
                      *(f'  {line(entry)}' for entry in reversed(entries))])

"""The reviewed entry's own proof, for the common publication of a reviewed Claude Code release check (law: identity).

The common publication (claude_publication) consumes a reviewed attempt's terminal result once, to make its release
the next launches' default. Before its durable claim, under its own locks, it calls ``verify_locked`` here. No fresh
review is asked: this proves the captain's original approval against the exact attempt it authorized.

- The review is the captain's own message, by its full id, whose whole body is exactly one approval of this digest,
  this attempt and the files it was approved on (the first attempt's for attempt 2, the reviewed retry's for attempt
  3), as the retry itself read it (claude_qualification._review and _approval).
- The attempt was taken on that review: exactly one invocation in ``runtime/program-releases/claude/retry-callers.jsonl``
  (retry_caller's record) asked for this digest, attempt and review, and its own outcome, by the same process, says the
  command succeeded.
- The approval was fresh at that attempt's claim, which falls between the invocation's durable 'asked' and 'outcome'
  times: the review is no later than 'asked', and 'outcome' is within REVIEW_HOURS of it. Never a file's time. Age that
  these cannot prove holds.

It returns the SHA-256 of the exact named attempt's started.json and result.json bytes, for the core to bind and check
again. It reads the post store, the attempt's files and the record, and writes nothing. ``Held`` leaves the result
usable later; ``Refused`` is a mismatch.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
import re

from ..ship import ShipError
from . import claude_admission as forms
from . import claude_qualification as qualification

RECORD_LIMIT = 4 * 1024 * 1024  # the retry caller record, read whole and bounded


class Unverified(ShipError):
    """The reviewed entry's proof does not hold."""


class Held(Unverified):
    """Not provable now: the result stays unconsumed and usable later."""


class Refused(Unverified):
    """A mismatch: this review, attempt or invocation does not authorize this publication."""


def _record(ship) -> list[dict]:
    """retry_caller's record of reviewed retries, every line whole; Held when it cannot be read so."""
    from .. import release_discovery as discovery
    from ..retry_caller import JOURNAL
    try:
        with (discovery.directory(ship.runtime / 'program-releases', 0o700) as parent,
              discovery.directory(parent.path / forms.PROGRAM, 0o700) as folder):
            fd = os.open(JOURNAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder.fd)
            with os.fdopen(fd, 'rb') as stream:
                raw = stream.read(RECORD_LIMIT + 1)
    except FileNotFoundError:
        return []
    except OSError:
        raise Held('the retry caller record cannot be read') from None
    if len(raw) > RECORD_LIMIT or (raw and not raw.endswith(b'\n')):
        raise Held('the retry caller record is not whole')
    try:
        entries = [json.loads(line) for line in raw.decode().splitlines()]
    except (UnicodeError, ValueError):
        raise Held('the retry caller record is not whole') from None
    if not all(isinstance(entry, dict) for entry in entries):
        raise Held('the retry caller record is not whole')
    return entries


def _moment(text):
    moment = datetime.fromisoformat(text) if isinstance(text, str) else None
    if moment is None or moment.tzinfo is None:
        raise ValueError('not an aware time')
    return moment


def _invocation(ship, digest, attempt, review) -> tuple[datetime, datetime]:
    """The one invocation that took this attempt on this review and succeeded: its 'asked' and 'outcome' times."""
    entries = _record(ship)
    key = dict(digest=digest, attempt=attempt, review=review)
    matched, unsettled = [], 0
    for at, entry in enumerate(entries):
        if entry.get('act') != 'asked' or any(entry.get(name) != value for name, value in key.items()):
            continue
        outcome = next((later for later in entries[at + 1:]
                        if later.get('act') in ('asked', 'outcome') and later.get('pid') == entry.get('pid')), None)
        if (outcome is None or outcome.get('act') != 'outcome'
                or any(outcome.get(name) != value for name, value in key.items())):
            unsettled += 1  # the process recorded no outcome of its own: what it did is not known
            continue
        if outcome.get('exit') == 0 and 'raised' not in outcome:
            matched.append((entry, outcome))
    if len(matched) > 1:
        raise Refused('more than one invocation records this reviewed attempt as taken')
    if not matched:
        if unsettled:
            raise Held('the invocation of this reviewed attempt recorded no outcome')
        raise Refused('no recorded invocation took this reviewed attempt on this review')
    asked, outcome = matched[0]
    try:
        return _moment(asked['at']), _moment(outcome['at'])
    except (KeyError, ValueError, TypeError):
        raise Held('the invocation of this reviewed attempt has no time that can be read') from None


def _approved_on(ship, digest, attempt):
    """The approval line the review of ATTEMPT must be, as a function of its mend, and whether that mend must be the
    claim's own: read as the retry read it, the first attempt's files for attempt 2, for attempt 3 the reviewed
    retry's, for the restart shape's third both attempts' files and the retry's inventory, with its mend, and for the
    evidence-restart shape's third both attempts' files and both inventories, the first's read with the third
    attempt's own folder beside it, and the stage, with its mend; for the one fourth attempt all three attempts' files
    and inventories, read exactly as that attempt read them (fourth_history), with its mend. A retry of a first attempt
    held at a spent subscription names the subscription its own claim recorded (retry_approval)."""
    if attempt == 2:
        first, _, shape = qualification._retriable_first(ship.runtime, digest)
        return qualification.retry_approval(ship, digest, first, shape), False
    if attempt == 4:
        first, _, links, files, _ = qualification.fourth_history(ship.runtime, digest)
        return qualification.fourth_approval(digest, first, links, files), True
    first, _, second, shape, files = qualification.third_chain(ship.runtime, digest)
    return (qualification.third_approval(digest, first, second, shape, files),
            shape in ('restart', 'evidence-restart'))


def verify_locked(ship, digest, admission_digest, *, attempt, review) -> tuple[str, str]:
    """Under the common publication's locks, before its claim. Raises Held or Refused; never writes."""
    if attempt not in qualification.RETRY_ATTEMPTS or type(attempt) is not int:
        raise Refused('a reviewed publication is of attempt 2, attempt 3 or the one measured fourth attempt')
    if not forms.valid_digest(digest) or not forms.valid_digest(admission_digest):
        raise Refused('invalid candidate or admission digest')
    try:
        message = qualification._review(ship, review)
        approval, own_mend = _approved_on(ship, digest, attempt)
    except qualification.RetryRefused as refused:
        raise Refused(str(refused)) from None
    body = message.body[:-1] if message.body.endswith('\n') else message.body
    form = re.escape(approval('MEND')).replace('MEND', '([0-9a-f]{40})')
    approved = re.fullmatch(form, body)
    if approved is None:
        raise Refused('the review is not exactly one approval of exactly this attempt')
    if own_mend:  # either measured third, or the fourth: the same approval, its mend the one its claim recorded
        try:
            claimed = qualification._saved_metadata(forms.location(ship.runtime, digest, attempt) / 'started.json')
            same = claimed['retry']['mend'] == approved[1]
        except (OSError, ValueError, TypeError, KeyError, qualification.releases.Held):
            same = False
        if not same:
            raise Refused('the review names another mend than the attempt claimed')
    asked, outcome = _invocation(ship, digest, attempt, review)
    reviewed = message.at if message.at.tzinfo is not None else None
    if reviewed is None:
        raise Held('the review has no time that can be read')
    if reviewed > asked:
        raise Refused('the review is dated after the invocation that took the attempt')
    if outcome < asked or outcome > reviewed + timedelta(hours=qualification.REVIEW_HOURS):
        raise Held(f'the review cannot be proved fresh at the attempt\'s claim: its invocation ended more than '
                   f'{qualification.REVIEW_HOURS} hours after it')
    try:
        raws, _ = qualification._attempt_files(forms.location(ship.runtime, digest, attempt))
    except (OSError, ValueError, TypeError, KeyError, qualification.RetryRefused, qualification.releases.Held):
        raise Refused('the reviewed attempt cannot be read whole') from None
    return (hashlib.sha256(raws['started.json']).hexdigest(), hashlib.sha256(raws['result.json']).hexdigest())

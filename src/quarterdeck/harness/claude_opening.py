"""A Claude restart's own opening, kept in the seat's launch journal so that a later reading can still prove it after
the launch file has been replaced (a move, another restart): the opening's digest and the launch's literal version,
never its text.

Only a resumed Claude launch of the record's own session, on a release whose restart-opening forms are measured
(VERSIONS), with its words as the adapter writes them (ClaudeHarness.launch: '--resume', the session, then the
opening), carries the field. Every other launch's journal line is unchanged. A line without the field proves no
opening.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

from .base import RESTART_OPENING as FIELD

__all__ = ['FIELD', 'VERSIONS', 'argv_opening', 'digest', 'journal_opening', 'journaled']

VERSIONS = frozenset({'2.1.331'})  # a later release is added only once its restart opening is measured
_DIGEST = re.compile(r'[0-9a-f]{64}')


def digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def argv_opening(argv, session, version, versions=VERSIONS) -> str | None:
    """The opening of a launch's words, where they are a resume of SESSION on a measured release ending in it."""
    if (version not in versions or not isinstance(session, str) or not session
            or not isinstance(argv, (list, tuple)) or len(argv) < 4
            or not all(isinstance(item, str) for item in argv)
            or list(argv[-3:-1]) != ['--resume', session] or not argv[-1].strip()):
        return None
    return argv[-1]


def journal_opening(launched, record, versions=VERSIONS) -> dict | None:
    """The journal field of one Claude launch joined to RECORD (ClaudeHarness.restart_opening), or None for any
    launch that has none: only a resume of RECORD's own session, since no later reading can check that again."""
    version, resume = getattr(launched, 'version', None), getattr(launched, 'resume', None)
    if record is None or resume != Path(record).stem:
        return None
    opening = argv_opening(getattr(launched, 'argv', None), resume, version, versions)
    return None if opening is None else {'sha256': digest(opening), 'version': version}


def journaled(entry, versions=VERSIONS) -> dict | None:
    """The field of one journal line, only in its exact written form."""
    value = entry.get(FIELD) if isinstance(entry, dict) else None
    if (not isinstance(value, dict) or value.keys() != {'sha256', 'version'}
            or not isinstance(value['sha256'], str) or _DIGEST.fullmatch(value['sha256']) is None
            or not isinstance(value['version'], str) or value['version'] not in versions):
        return None
    return value

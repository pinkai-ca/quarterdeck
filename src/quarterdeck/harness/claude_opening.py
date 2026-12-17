"""A Claude restart's own opening, kept in the seat's launch journal so that a later reading can still prove it after
the launch file has been replaced (a move, another restart): the opening's digest and the launch's literal version,
never its text.

Only a resumed Claude launch on a release whose restart-opening forms are measured (VERSIONS), with its words as the
adapter writes them (ClaudeHarness.launch: '--resume', the session, then the opening), carries the field. Every other
launch's journal line is unchanged. A line without the field proves no opening.
"""

from __future__ import annotations

import hashlib
import re

FIELD = 'restart_opening'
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


def journal_opening(launched, versions=VERSIONS) -> dict | None:
    """The journal field of one launch (provenance.launch_event), or None for any launch that has none."""
    from ..record_owner import launch_reader

    version = getattr(launched, 'version', None)
    opening = argv_opening(getattr(launched, 'argv', None), getattr(launched, 'resume', None), version, versions)
    if launch_reader(launched) != 'claude' or opening is None:
        return None
    return {'sha256': digest(opening), 'version': version}


def journaled(entry, versions=VERSIONS) -> dict | None:
    """The field of one journal line, only in its exact written form."""
    value = entry.get(FIELD) if isinstance(entry, dict) else None
    if (not isinstance(value, dict) or value.keys() != {'sha256', 'version'}
            or not isinstance(value['sha256'], str) or _DIGEST.fullmatch(value['sha256']) is None
            or not isinstance(value['version'], str) or value['version'] not in versions):
        return None
    return value


def same_launch(event: dict, line: dict) -> bool:
    """A fresh launch event against its journal line: exact, or exact without this field where the line, joined
    before the field existed, has none. Nothing else is relaxed."""
    if event == line:
        return True
    return FIELD in event and FIELD not in line and {k: v for k, v in event.items() if k != FIELD} == line


def expected(event: dict, line: dict) -> dict:
    """The event as LINE should hold it: without this field where LINE has none (a line joined before it existed)."""
    if FIELD in event and isinstance(line, dict) and FIELD not in line:
        return {k: v for k, v in event.items() if k != FIELD}
    return event

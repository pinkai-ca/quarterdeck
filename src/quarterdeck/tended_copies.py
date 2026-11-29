"""The copy each tended ship runs against its tender's running copy, and how long it has been behind.

Observation only: which ships a tender tends stays in the declarations (fleet.tended_ships), and nothing here is
configuration. The tender's service keeps, for each proved tended ship seen on another commit, the time it was first
seen so, and how the two commits stand by git ancestry (older, newer, divergent or unproved), asked once for each
pair of commits and kept beside it, never in a status refresh. A ship proved older is behind: its time is kept while
it stays older, across the tender's own syncs, so a tender that moves again never restarts the ship's hour. It is
cleared when the ship runs the tender's commit or is proved not older; an unreadable or unproved reading neither
starts nor clears it. The tender's private status names a ship behind once it has been older for one continuous
hour (BEHIND); a ship ahead, divergent or of unproved ancestry has its own reading.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess

from . import copy_state, durable, servicectl

STATE = Path('fleet') / 'tended-copies.json'
FORMAT = 1
BEHIND = timedelta(hours=1)
PERIOD = 30.0  # seconds between the service's observations
MAX_BYTES = 64 * 1024

OLDER, NEWER, DIVERGENT, UNPROVED = 'older', 'newer', 'divergent', 'unproved'
RELATION_TEXT = {NEWER: 'ahead of the tender', DIVERGENT: 'diverged from the tender',
                 UNPROVED: 'ancestry with the tender unproved'}


RUNNING_UNREADABLE = 'running copy unreadable'  # a live service whose own acknowledged identity cannot be read
INSTALLED_UNREADABLE = 'installed copy unreadable'  # no service, and no readable record of the copy installed


def observe(runtime: Path) -> dict:
    """The commit a ship runs, by its live service's acknowledged identity; by its copy record while no service runs.

    Returns ``commit``, ``source`` ('service' or 'copy') and ``reason``, which names what could not be read. A reading
    that could not see the commit says so and never reports a default (law: record-first).
    """
    try:
        alive = servicectl.alive(runtime)
    except (OSError, ValueError):
        return dict(commit=None, source='service', reason=RUNNING_UNREADABLE)
    if alive:
        identity = servicectl.service_identity(runtime)
        copy = identity.get('copy') if isinstance(identity, dict) else None
        commit = copy.get('commit') if isinstance(copy, dict) else None
        if isinstance(commit, str) and copy_state.COMMIT.fullmatch(commit):
            return dict(commit=commit, source='service', reason=None)
        return dict(commit=None, source='service', reason=RUNNING_UNREADABLE)
    try:
        data = copy_state.read(runtime)
        if data is None:
            return dict(commit=None, source='copy', reason=None)  # no copy yet: nothing to compare, nothing unread
        fact = copy_state.current(data)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        fact = None
    commit = fact.get('commit') if isinstance(fact, dict) else None
    if isinstance(commit, str) and copy_state.COMMIT.fullmatch(commit):
        return dict(commit=commit, source='copy', reason=None)
    return dict(commit=None, source='copy', reason=INSTALLED_UNREADABLE)


def _document(runtime: Path) -> dict:
    empty = dict(ships={}, relations={})
    from .status_snapshot import _bounded_bytes
    try:  # bounded before it is read: an oversized file is unreadable, never loaded whole
        raw = _bounded_bytes(runtime / STATE, MAX_BYTES, flags=os.O_NOFOLLOW)
        if raw is None:
            return empty
        data = json.loads(raw)
        if (not isinstance(data, dict) or type(data.get('format')) is not int or data['format'] != FORMAT
                or not isinstance(data.get('ships'), dict)
                or not isinstance(data.get('relations', {}), dict)):
            return empty
        ships = {name: entry for name, entry in data['ships'].items()
                 if isinstance(name, str) and isinstance(entry, dict) and isinstance(entry.get('commit'), str)
                 and ('since' not in entry or _time(entry['since']) is not None)}
        relations = {key: value for key, value in data.get('relations', {}).items()
                     if isinstance(key, str) and value in (OLDER, NEWER, DIVERGENT, UNPROVED)}
        return dict(ships=ships, relations=relations)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return empty


def read(runtime: Path) -> dict[str, dict]:
    """The service's kept entries, by fleet name; an absent or malformed file keeps nothing."""
    return _document(runtime)['ships']


def _time(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def relation(repo: Path | None, peer: str, tender: str) -> str:
    """How the tended ship's commit stands to the tender's, by git ancestry in the local checkout."""
    if repo is None:
        return UNPROVED

    def ancestor(older, newer):
        try:
            done = subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', older, newer],
                                  capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return {0: True, 1: False}.get(done.returncode)

    forward = ancestor(peer, tender)
    if forward:
        return OLDER
    backward = ancestor(tender, peer)
    if backward:
        return NEWER
    return DIVERGENT if forward is False and backward is False else UNPROVED


def pair(peer: str, tender: str) -> str:
    return f'{peer}..{tender}'


def update(tender, peers: dict, *, now: datetime | None = None, repo: Path | None = None,
           relate=relation) -> dict:
    """One observation by the tender's service. For each proved tended ship seen on another commit, the relation of
    the two commits (cached per pair, so git is asked once a pair), and for a proved older one the time it was first
    seen behind. The time is kept across the tender's own moves while the ship stays older, and cleared once it is
    seen on the tender's commit or proved not older. An unreadable or unproved reading neither starts nor clears it.
    A ship no longer among ``peers`` is dropped. Written only when it changed; returns the ships' entries.
    """
    now = now or datetime.now(timezone.utc)
    own = observe(tender.runtime)
    data = _document(tender.runtime)
    before, relations = data['ships'], data['relations']
    if own['source'] != 'service' or own['commit'] is None:
        return before  # without the tender's own running commit, nothing can be measured or cleared
    ships, kept_relations = {}, {}
    for name, peer in peers.items():
        if getattr(peer, 'code', None) == 'checkout':
            continue  # it runs the checkout itself: no copy of its own to be behind
        seen = observe(peer.runtime)
        entry = before.get(name)
        if seen['commit'] is None:
            if entry is not None:
                ships[name] = entry  # unreadable neither starts nor clears the hour
            continue
        if seen['commit'] == own['commit']:
            continue
        key = pair(seen['commit'], own['commit'])
        found = relations.get(key)
        if found not in (OLDER, NEWER, DIVERGENT):
            found = relate(repo, seen['commit'], own['commit'])
        kept_relations[key] = found
        since = entry.get('since') if entry is not None else None
        if found == OLDER:
            since = since or now.isoformat(timespec='seconds')
        elif found != UNPROVED:
            since = None  # ahead or divergent: not behind, so its hour ends
        ships[name] = dict(commit=seen['commit'], tender=own['commit'], relation=found,
                           **({'since': since} if since else {}))
    if ships != before or kept_relations != relations:
        path = tender.runtime / STATE
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        durable.replace_file(path, json.dumps(dict(format=FORMAT, ships=ships, relations=kept_relations),
                                              sort_keys=True) + '\n')
    return ships


def alert(tender_commit: str | None, peer_runtime: Path, entry: dict | None, *, now: datetime | None = None,
          service_ok: bool = True) -> str | None:
    """The tender's private reading of one tended ship's copy, or None.

    An unreadable copy is named at once, its two kinds apart (a running copy only while the ship's service reads
    ok, so a service starting up is not taken for one that cannot be read). The service's kept relation is used
    only for the very pair of commits seen now. A proved older ship is named once it has been behind for one
    continuous hour; a ship ahead, divergent or of unproved ancestry has its own reading at once.
    """
    now = now or datetime.now(timezone.utc)
    seen = observe(peer_runtime)
    if seen['reason'] == RUNNING_UNREADABLE:
        return seen['reason'] if service_ok else None
    if seen['reason'] is not None:
        return seen['reason']
    if (tender_commit is None or seen['commit'] == tender_commit or entry is None
            or entry.get('commit') != seen['commit'] or entry.get('tender') != tender_commit):
        return None  # matched, or a pair the service has not yet read
    if entry.get('relation') in RELATION_TEXT:
        return f'{RELATION_TEXT[entry["relation"]]}: runs {seen["commit"][:7]}, the tender {tender_commit[:7]}'
    since = _time(entry.get('since'))
    if entry.get('relation') != OLDER or since is None or now - since < BEHIND:
        return None
    hours = int((now - since) / timedelta(hours=1))
    return f'behind the tender {hours}h: runs {seen["commit"][:7]}, the tender {tender_commit[:7]}'

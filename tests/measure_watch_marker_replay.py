"""Replay every Claude seat's historical watch readings before and after a marker sweep, on a copy.

Run from a checkout of the change, with its source on the path, never against a live runtime:

    PYTHONPATH=src python3 -B -m tests.measure_watch_marker_replay --source <ship>/runtime --copy <new empty folder> \
        --evidence <file.json> [--base <checkout of the base>]

The source is only read. The copy holds what the sweep and the record reader read: every marker, in the attempts
folder and in the sweep's archive, the watch evidence and offer folders, every seat's watch-generation and retirement
warning, every seat's trusted folder
(its saved launch, record pin, launch history and watch bindings), and every Claude record the trusted folders name:
the pinned record of each seat whose launch is Claude's, and each record a binding folder is named after. The copy's
record pins and launch history are rewritten from the source's path to the copy's, so the reader joins exactly as it
does at the source; nothing else in the copy changes before the sweep.

The counsel's work is never copied. Every seat that the ship file, or its retired-seats file, declares in the counsel
role, whatever its name, is left out whole: its seat folder (home, watch generation, retirement warning), its trusted
folder (saved launch, record pin, launch history, watch bindings) and its watch markers, both those in the attempts
folder and those the sweep has archived. The watch evidence and offer folders are the ship's shared post, not a
seat's: they are copied whole, including what is named for the counsel's messages. No record of another seat
is copied either when its path, or the real path behind it, lies under a counsel seat's folder, so a pin, a binding
or a link that leads there copies nothing; another seat's record pin or launch history that names a path there is not
copied either, so no copied file names one. A ship file that cannot be read stops the replay before anything is copied.
Sign-ins and key files are never copied: the copy holds only the files named above.

Readings, for each copied Claude record, through the reader's own code, each read afresh: claude.state's stopped-watch
outcome (queue error, pending tools, consumed tools) and, for every binding of the record, claude_watch._no_offer, the
absence ruling that reads the unoffered marker and asks for the offered name. They are taken twice before the sweep
(any drift between those two, such as a watcher ending, is reported and fails the replay), then the sweep runs on the
copy to completion, then they are taken again. The evidence file holds counts, decisions, per-record digests of the
readings and whether each pair is equal; it holds no record content. With --base, the reader and attribution stamps
of the base and of this checkout are compared as well. Remove the copy when done: it holds seats' records.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import tomllib
from types import SimpleNamespace


def _copy_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination, follow_symlinks=False)


def _copy_tree(source, destination):
    if source.is_symlink() or not source.is_dir():
        raise SystemExit(f'replay refuses a non-directory at {source.name}')
    shutil.copytree(source, destination, symlinks=True)


COUNSEL = 'counsel'
DECLARATIONS = ('ship.toml', 'retired-seats.toml')


def counsel_seats(ship_folder: Path) -> frozenset[str]:
    """Every seat declared in the counsel role, by its role and never its name. A seat with no role is its own
    name's role, as the ship file reads it. The ship file must be readable; a retired-seats file is read if present."""
    found = set()
    for name in DECLARATIONS:
        path = ship_folder / name
        if name != DECLARATIONS[0] and not path.exists():
            continue
        try:
            seats = tomllib.loads(path.read_text()).get('seats', {})
        except (OSError, ValueError) as error:
            raise SystemExit(f'replay refuses: {name} cannot be read ({type(error).__name__}), so the counsel '
                             'cannot be left out; nothing was copied')
        if not isinstance(seats, dict):
            raise SystemExit(f'replay refuses: {name} has no seats table; nothing was copied')
        for seat, table in seats.items():
            role = table.get('role', seat) if isinstance(table, dict) else None
            if role is None or not isinstance(role, str):
                raise SystemExit(f'replay refuses: a seat of {name} has no readable role; nothing was copied')
            if role == COUNSEL:
                found.add(seat)
    return frozenset(found)


def _counsel_folders(source: Path, counsel) -> tuple[Path, ...]:
    folders = []
    for seat in counsel:
        for folder in (source / 'seats' / seat, source / 'trusted' / seat):
            folders.append(folder)
            if folder.exists():
                folders.append(folder.resolve())
    return tuple(folders)


def _under(path: Path, folders) -> bool:
    """Whether a path, as written or by the real path behind it, lies in one of the folders."""
    candidates = [path]
    try:
        candidates.append(path.resolve())
    except OSError:
        return True
    return any(folder == p or folder in p.parents for p in candidates for folder in folders)


def _names(path: Path, folders) -> bool:
    """Whether a trusted file names a path in one of the folders. One that cannot be read counts as naming one."""
    try:
        text = path.read_text()
    except (OSError, ValueError):
        return True
    return any(str(folder) + '/' in text for folder in folders)


def _marker_seat(path: Path):
    """The seat a marker's bytes name, or None when they cannot be read as a marker."""
    try:
        with open(path, 'rb') as handle:
            value = json.loads(handle.read(4097))
    except (OSError, ValueError):
        return None
    return value.get('seat') if isinstance(value, dict) else None


def _copy_markers(folder: Path, destination: Path, counsel):
    """Every watch marker of a folder whose bytes do not name a seat in ``counsel``; nothing else of the folder."""
    for entry in os.scandir(folder):
        if entry.name.startswith('.watch-') and _marker_seat(Path(entry.path)) not in counsel:
            _copy_file(Path(entry.path), destination / entry.name)
    destination.mkdir(parents=True, exist_ok=True)


def copy(source: Path, target: Path, *, counsel: frozenset[str]):
    """The copy, and the Claude records in it.

    Copied: the ship's shared post that the sweep and the reader read, namely the watch evidence
    (``post/watch-evidence``) and the watch offers (``post/watch-offers``), whole, including the evidence and offers
    named for a counsel seat's messages, since they are the ship's post and not the seat's; every watch marker
    (``.watch-*``) in ``post/attempts`` and in the sweep's archive ``post/retired/watch-markers`` whose bytes do not
    name a seat in ``counsel``; and, for every other seat, its watch generation, retirement warning, trusted files,
    watch bindings and the Claude records those name, as the module docstring says.

    Not copied, for every seat in ``counsel``: its seat folder (home, records, watch generation, retirement warning),
    its trusted folder (saved launch, record pin, launch history, watch bindings), and its markers in the attempts
    folder and in the archive. Nor is any other seat's record, pin or launch history that names or leads into a
    counsel seat's folder. Nothing else of either marker folder is copied.

    ``counsel`` has no default: every caller names the set itself, the ship's own from counsel_seats() or a test's
    own fixture set, so no caller copies the counsel's records by leaving it out. A value that is not a set of seat
    names is refused before anything is copied."""
    from quarterdeck import trusted_files
    if not isinstance(counsel, (set, frozenset)) or not all(isinstance(seat, str) and seat for seat in counsel):
        raise SystemExit('replay refuses: the counsel seats must be given as a set of seat names; nothing was copied')
    if target.exists() and any(target.iterdir()):
        raise SystemExit('the copy folder must be new or empty')
    private = _counsel_folders(source, counsel)
    _copy_markers(source / 'post' / 'attempts', target / 'post' / 'attempts', counsel)
    archive = source / 'post' / 'retired' / 'watch-markers'
    if archive.exists():
        if archive.is_symlink() or not archive.is_dir():
            raise SystemExit(f'replay refuses a non-directory at {archive.name}')
        _copy_markers(archive, target / 'post' / 'retired' / 'watch-markers', counsel)
    for name in ('watch-evidence', 'watch-offers'):
        if (source / 'post' / name).exists():
            _copy_tree(source / 'post' / name, target / 'post' / name)
    for seat in sorted(os.listdir(source / 'seats')):
        if seat in counsel:
            continue
        for name in ('watch-generation', 'watch-retirement.json'):
            path = source / 'seats' / seat / name
            if path.is_file() and not path.is_symlink():
                _copy_file(path, target / 'seats' / seat / name)
    records = set()
    for seat in sorted(os.listdir(source / 'trusted')):
        folder = source / 'trusted' / seat
        if seat in counsel or folder.is_symlink() or not folder.is_dir():
            continue
        claude = False
        for name in (trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.LAUNCHES):
            if (folder / name).is_file() and not _names(folder / name, private):
                _copy_file(folder / name, target / 'trusted' / seat / name)
        try:
            claude = json.loads((folder / trusted_files.LAUNCH).read_text()).get('harness') == 'claude'
        except (OSError, ValueError):
            pass
        if (folder / 'watch-bindings').exists():
            _copy_tree(folder / 'watch-bindings', target / 'trusted' / seat / 'watch-bindings')
        home = source / 'seats' / seat / 'home'
        wanted = set()
        if claude and (target / 'trusted' / seat / trusted_files.RECORD).is_file():
            wanted.add(Path((folder / trusted_files.RECORD).read_text().strip()))
        if (folder / 'watch-bindings').is_dir() and home.is_dir():
            stems = set(os.listdir(folder / 'watch-bindings'))
            for path in home.glob('projects/*/*.jsonl'):
                if path.stem in stems:
                    wanted.add(path)
        for path in wanted:
            if source not in path.parents or _under(path, private) or not path.is_file():
                continue
            relative = path.relative_to(source)
            if target / relative in records:
                continue  # already copied for another seat that pins or binds the same record
            _copy_file(path, target / relative)
            sibling = path.with_suffix('')
            if sibling.is_dir() and not sibling.is_symlink() and not _under(sibling, private):
                _copy_tree(sibling, target / relative.with_suffix(''))
            records.add(target / relative)
        for name in (trusted_files.RECORD, trusted_files.LAUNCHES):
            pinned = target / 'trusted' / seat / name
            if pinned.is_file():
                pinned.write_text(pinned.read_text().replace(str(source) + '/', str(target) + '/'))
    return sorted(records)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=repr).encode()).hexdigest()


def readings(record):
    from quarterdeck.harness import claude, claude_watch, json_record
    json_record.release(record)
    try:
        state = claude.state(record)
        stopped = [state.queue_error, state.pending_tools, state.consumed]
    except Exception as error:
        stopped = ['raised', type(error).__name__]
    absence = {}
    folder = claude_watch.bindings_path(record)
    if folder is not None and folder.is_dir():
        for binding in sorted(folder.glob('*.json')):
            try:
                absence[binding.name] = claude_watch._no_offer(folder, json.loads(binding.read_text()))
            except Exception as error:
                absence[binding.name] = ['raised', type(error).__name__]
    return dict(stopped=stopped, absence=absence)


def stamps(root):
    from quarterdeck.harness import reader_stamp
    return dict(readers=reader_stamp.readers(root), attributions=reader_stamp.attributions(root))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--copy', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('--base', type=Path)
    options = parser.parse_args()
    source, target = options.source.resolve(), options.copy.resolve()
    if target == source or source in target.parents or target in source.parents:
        raise SystemExit('the copy must lie outside the source')

    from quarterdeck import post, watch_marker_retirement as sweep
    started = time.monotonic()
    target.mkdir(parents=True, exist_ok=True)
    counsel = counsel_seats(source.parent)
    records = copy(source, target, counsel=counsel)
    copied = time.monotonic()
    first = {str(r.relative_to(target)): readings(r) for r in records}
    second = {str(r.relative_to(target)): readings(r) for r in records}
    plan = sweep.plan(target)
    service = SimpleNamespace(runtime=target, attempts=post.Attempts(target), log=lambda *a, **k: None)
    passes, moved, held = [], 0, {}
    while True:
        began = time.monotonic()
        result = sweep.run(service)
        result['seconds'] = round(time.monotonic() - began, 4)
        passes.append(result)
        moved += result['moved']
        if not result['paused'] or len(passes) > 1000:
            held = result['held']
            break
    after = {str(r.relative_to(target)): readings(r) for r in records}
    archive = sweep.archive(target)
    archived = sorted(os.listdir(archive)) if archive.is_dir() else []
    planned = sorted(g for g, decision in plan.items() if decision == 'move')
    bytes_equal = all((archive / name).read_bytes() == (source / 'post' / 'attempts' / name).read_bytes()
                      for name in archived if (source / 'post' / 'attempts' / name).is_file())
    left = sorted(name for name in os.listdir(target / 'post' / 'attempts'))
    per_record = {name: dict(before=_digest(first[name]), again=_digest(second[name]), after=_digest(after[name]),
                             bindings=len(first[name]['absence']),
                             absent_proved=sum(v is True for v in first[name]['absence'].values()),
                             equal=first[name] == after[name], stable=first[name] == second[name])
                  for name in sorted(first)}
    decisions = {}
    for decision in plan.values():
        decisions[decision] = decisions.get(decision, 0) + 1
    evidence = dict(
        format=1, counsel_seats_left_out=len(counsel), records=len(records), markers=len(plan), planned_decisions=decisions,
        moved=moved, passes=len(passes), final_held=held,
        pass_figures=[dict(moved=r['moved'], examined=r['examined'], paused=r['paused'], seconds=r['seconds'])
                      for r in passes],
        archived=len(archived), archived_bytes_equal_source=bytes_equal, markers_left=len(left),
        archived_generations_equal_plan=sorted(n.split('-')[1] for n in archived) == planned,
        readings_stable_before=all(v['stable'] for v in per_record.values()),
        readings_equal_after=all(v['equal'] for v in per_record.values()),
        per_record=per_record, seconds=dict(copy=round(copied - started, 3), total=round(time.monotonic() - started, 3)))
    if options.base is not None:
        here = Path(__file__).resolve().parents[1] / 'src' / 'quarterdeck'
        there = options.base.resolve() / 'src' / 'quarterdeck'
        evidence['stamps_equal'] = stamps(here) == stamps(there)
        evidence['stamps'] = dict(tip=stamps(here), base=stamps(there))
    options.evidence.write_text(json.dumps(evidence, indent=2, sort_keys=True, default=repr) + '\n')
    ok = (evidence['readings_stable_before'] and evidence['readings_equal_after'] and evidence['archived'] == moved
          and bytes_equal and evidence['archived_generations_equal_plan'])
    print(json.dumps({key: evidence[key] for key in ('counsel_seats_left_out', 'records', 'markers', 'planned_decisions', 'moved', 'passes',
                                                     'archived', 'archived_bytes_equal_source', 'markers_left',
                                                     'archived_generations_equal_plan',
                                                     'readings_stable_before', 'readings_equal_after',
                                                     'stamps_equal', 'seconds') if key in evidence}, sort_keys=True))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())

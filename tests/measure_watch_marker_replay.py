"""Replay every Claude seat's historical watch readings before and after a marker sweep, on a copy.

Run from a checkout of the change, with its source on the path, never against a live runtime:

    PYTHONPATH=src python3 -B -m tests.measure_watch_marker_replay --source <ship>/runtime --copy <new empty folder> \
        --evidence <file.json> [--base <checkout of the base>]

The source is only read. The copy holds what the sweep and the record reader read: every marker, the watch
evidence and offer folders, every seat's watch-generation and retirement warning, every seat's trusted folder
(its saved launch, record pin, launch history and watch bindings), and every Claude record the trusted folders name:
the pinned record of each seat whose launch is Claude's, and each record a binding folder is named after. The copy's
record pins and launch history are rewritten from the source's path to the copy's, so the reader joins exactly as it
does at the source; nothing else in the copy changes before the sweep.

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
from types import SimpleNamespace


def _copy_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination, follow_symlinks=False)


def _copy_tree(source, destination):
    if source.is_symlink() or not source.is_dir():
        raise SystemExit(f'replay refuses a non-directory at {source.name}')
    shutil.copytree(source, destination, symlinks=True)


def copy(source: Path, target: Path):
    """The copy, and the Claude records in it."""
    from quarterdeck import trusted_files
    if target.exists() and any(target.iterdir()):
        raise SystemExit('the copy folder must be new or empty')
    attempts = source / 'post' / 'attempts'
    for entry in os.scandir(attempts):
        if entry.name.startswith('.watch-'):
            _copy_file(Path(entry.path), target / 'post' / 'attempts' / entry.name)
    (target / 'post' / 'attempts').mkdir(parents=True, exist_ok=True)
    for name in ('watch-evidence', 'watch-offers', 'retired/watch-markers'):
        if (source / 'post' / name).exists():
            _copy_tree(source / 'post' / name, target / 'post' / name)
    for seat in sorted(os.listdir(source / 'seats')):
        for name in ('watch-generation', 'watch-retirement.json'):
            path = source / 'seats' / seat / name
            if path.is_file() and not path.is_symlink():
                _copy_file(path, target / 'seats' / seat / name)
    records = set()
    for seat in sorted(os.listdir(source / 'trusted')):
        folder = source / 'trusted' / seat
        if folder.is_symlink() or not folder.is_dir():
            continue
        claude = False
        for name in (trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.LAUNCHES):
            if (folder / name).is_file():
                _copy_file(folder / name, target / 'trusted' / seat / name)
        try:
            claude = json.loads((folder / trusted_files.LAUNCH).read_text()).get('harness') == 'claude'
        except (OSError, ValueError):
            pass
        if (folder / 'watch-bindings').exists():
            _copy_tree(folder / 'watch-bindings', target / 'trusted' / seat / 'watch-bindings')
        home = source / 'seats' / seat / 'home'
        wanted = set()
        if claude and (folder / trusted_files.RECORD).is_file():
            wanted.add(Path((folder / trusted_files.RECORD).read_text().strip()))
        if (folder / 'watch-bindings').is_dir() and home.is_dir():
            stems = set(os.listdir(folder / 'watch-bindings'))
            for path in home.glob('projects/*/*.jsonl'):
                if path.stem in stems:
                    wanted.add(path)
        for path in wanted:
            if not path.is_file() or source not in path.parents:
                continue
            relative = path.relative_to(source)
            _copy_file(path, target / relative)
            sibling = path.with_suffix('')
            if sibling.is_dir() and not sibling.is_symlink():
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
    records = copy(source, target)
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
        format=1, records=len(records), markers=len(plan), planned_decisions=decisions,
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
    print(json.dumps({key: evidence[key] for key in ('records', 'markers', 'planned_decisions', 'moved', 'passes',
                                                     'archived', 'archived_bytes_equal_source', 'markers_left',
                                                     'archived_generations_equal_plan',
                                                     'readings_stable_before', 'readings_equal_after',
                                                     'stamps_equal', 'seconds') if key in evidence}, sort_keys=True))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())

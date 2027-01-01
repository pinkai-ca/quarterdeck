"""The three things a run leaves: ``result.json`` (what ran, on what, and what it proved), ``report.md`` (the
same, readable and self-contained, with the complete console) and ``failures/NNN.txt`` (each failure's
complete text). Each is written atomically into the run's verified results folder."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat

from .layout import Refused, open_child, write_atomic, write_json


def failure_text(number: int, failure: dict) -> str:
    lines = [f'failure {number:03d}', f'test: {failure["nodeid"]}', f'phase: {failure["phase"]}',
             f'worker: {failure.get("node") or "-"}', '', '== traceback ==', failure.get('longrepr') or '(none recorded)']
    for title, body in failure.get('sections') or []:
        lines += ['', f'== {title} ==', body]
    return '\n'.join(lines) + '\n'


def write_failures(results_fd: int, failures: list[dict]) -> list[dict]:
    index = []
    if not failures:
        return index
    try:
        os.mkdir('failures', 0o700, dir_fd=results_fd)
    except FileExistsError:
        pass
    folder = os.open('failures', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=results_fd)
    try:
        for number, failure in enumerate(failures, 1):
            name = f'{number:03d}.txt'
            data = failure_text(number, failure).encode('utf-8', errors='replace')
            write_atomic(folder, name, data)
            index.append({'file': f'failures/{name}', 'nodeid': failure['nodeid'], 'phase': failure['phase'],
                          'bytes': len(data)})
    finally:
        os.close(folder)
    return index


def write_drill_evidence(results_fd: int, scratch_fd: int) -> dict | None:
    """Keep failed drydocks' staged diagnostics before the runner removes its scratch."""
    limit = 64 * 1024 * 1024
    files = size = 0
    try:
        with ExitStack() as stack:
            def child(parent, name, *, create=False, owner=stack):
                fd = open_child(parent, name, name, create=create, device=os.fstat(parent).st_dev)
                owner.callback(os.close, fd)
                return fd

            evidence = child(scratch_fd, 'evidence')
            staged = child(evidence, 'failed-drills')
            failures = child(results_fd, 'failures')
            kept = child(failures, 'drill', create=True)
            device = os.fstat(staged).st_dev
            for directory, children, names, source in os.fwalk('.', dir_fd=staged):
                parts = Path(directory).parts
                children.sort()
                if len(parts) >= 12:
                    children.clear()
                with ExitStack() as parents:
                    target = kept
                    for part in parts:
                        target = child(target, part, create=True, owner=parents)
                    for name in sorted(names):
                        if files >= 1024 or size >= limit:
                            return dict(folder='failures/drill', files=files, bytes=size, limited=True)
                        bound = min(limit - size, 4 * 1024 * 1024)
                        try:
                            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source)
                            with os.fdopen(fd, 'rb') as handle:
                                info = os.fstat(handle.fileno())
                                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                                        or info.st_dev != device or info.st_nlink != 1 or info.st_size > bound):
                                    continue
                                data = handle.read(bound + 1)
                            if len(data) <= bound:
                                write_atomic(target, name, data)
                                files += 1
                                size += len(data)
                        except OSError:
                            continue  # an unavailable diagnostic never changes the test result
    except FileNotFoundError:
        return None
    except (OSError, Refused) as error:
        return dict(folder='failures/drill', files=files, bytes=size, error=type(error).__name__)
    return dict(folder='failures/drill', files=files, bytes=size)


def fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r'`+', text)), default=0)
    return '`' * max(3, longest + 1)


def block(text: str) -> str:
    marks = fence(text)
    return f'{marks}\n{text.rstrip()}\n{marks}'


SUMMARY_LINES = 40
NEVER_COLLECTED_SETUP = ('Collection never finished: the run stopped before pytest\'s evidence recorder started, in the '
                         'tool\'s setup or as pytest began (a target conftest that fails to import ends it there). '
                         'What it would have run is unknown.')
NEVER_COLLECTED_DURING = ('Collection never finished: pytest started and the run stopped during its collection. What it '
                          'would have run is unknown.')
COLLECTION_INTERRUPTED = ('Collection was interrupted: pytest recorded only part of it, so what it would have run is '
                          'unknown.')
COLLECTION_UNVERIFIED = ('A collection was recorded, but the evidence plugin versions of its processes differ or are '
                         'missing, so whether it completed is unknown.')
PARTIAL_MISSING = 'Never reached a terminal report (partial, at least these: collection is not known to have finished)'
PLUGIN_1 = ('Read under evidence plugin version 1, which does not mark a completed collection: a recorded collection '
            'is taken as complete.')


def jail_line(jail: dict | None) -> str:
    if not jail or jail.get('jailed') is not True:
        return '- jailed: no'
    if 'bubblewrap' not in jail:
        reason = jail.get('reason') or 'failed before the checkout existed'
        return f'- jailed: yes, failed early: {reason}'
    tool = jail.get('tool') or {}
    return (f'- jailed: yes, by the tool at `{tool.get("checkout")}` HEAD `{tool.get("head")}` (files match HEAD: '
            f'{tool.get("matches_head")}) · {jail.get("bubblewrap")} · {jail.get("namespaces")} · time limit '
            f'{jail.get("timeout_seconds")} s · memory {jail.get("memory_mib")} MiB ({jail.get("memory_resource")})')


def git_guard_line(guard: dict | None) -> str | None:
    changed = (guard or {}).get('changed')
    if not changed:
        return None
    return '- git guard held: ' + ', '.join(f'`{path}`' for path in changed)



def selection_label(selected: dict | None) -> str:
    """Old results carry no lane evidence; do not infer a signing selection for them."""
    if not selected:
        return 'unrecorded selection'
    if selected['name'] == 'fast':
        return 'fast: ' + ', '.join(path.removeprefix('tests/') for path in selected['targets'])
    if selected['name'] in ('map-baseline', 'map-measure'):
        return selected['name'] + ' (tests, non-signing)'
    if selected['name'] == 'whole':
        if trial := selected.get('quiet_machine'):
            detail = f", fallback: {trial['reason']}" if trial['reason'] else ''
            return (f"whole (non-signing, requested {trial['requested']}, actual {selected['workers']} workers, "
                    f"{selected['slots']} slot(s){detail})")
        return 'whole' + (f' ({selected["reason"]})' if selected.get('reason') else '')
    return 'targets: ' + ', '.join(selected['targets'])


def _claude_standing(record) -> list[str]:
    """The Claude-only standing files as the run's own selectors took them, paths only; nothing for older receipts."""
    from .standing import claude_line
    line = claude_line(record)
    return [f'- {line}'] if line else []


def render(result: dict, console: str, failures: list[dict]) -> str:
    target, runner, outcome = result['target'], result['runner'], result['outcome']
    counts = result.get('evidence', {}).get('counts') or {}
    observed = result.get('evidence', {}).get('observed_at_least') or {}
    out = [f'# Test run {result["run"]}', '',
           f'- selection: **{selection_label(result.get("selection"))}**',
           *_claude_standing(result.get('standing_claude_only')),
           f'- status: **{outcome["status"]}**',
           f'- exits: wrapper {outcome["wrapper_exit"]}, pytest {outcome.get("pytest_exit")}, '
           f'signal {outcome.get("signal")}, cleanup {result.get("cleanup", {}).get("outcome")}',
           f'- target: `{target["top"]}` branch `{target.get("branch")}` commit `{target["head"]}` tree `{target["tree"]}`',
           f'- change: `{result.get("change")}`',
           f'- mode: `{result.get("mode", "isolated")}`; full CI-layout invocation: '
           f'{result.get("ci_full_invocation", False)} (local tools; no hosted-runner or drill proof)',
           f'- run checkout: tree `{result.get("checkout", {}).get("tree")}` (equals target: '
           f'{result.get("checkout", {}).get("tree") == target["tree"]})',
           f'- runner: `{runner.get("checkout")}` HEAD `{runner.get("head")}` files match HEAD: {runner.get("matches_head")}',
           jail_line(result.get('jail')),
           f'- command: `{" ".join(result.get("argv", []))}`',
           f'- started {result.get("started")}, ended {result.get("ended")}, {result.get("seconds")} s', '']
    if 'source_map' in result:
        out.append(f"- source map candidate: `{json.dumps(result['source_map'], sort_keys=True)}`")
    kept = ((result.get('evidence') or {}).get('timing') or {}).get('cases')
    if isinstance(kept, dict):  # run --case-timing only; no node id is written here
        tally = kept.get('counts') or {}
        out.append(f"- case timing: {tally.get('collected')} collected, {tally.get('complete')} complete, "
                   f"{tally.get('incomplete')} incomplete; bounded, by hash and ordinal, in result.json evidence.timing.cases")
        if 'over' in kept:
            over = kept['over']
            out.append(f"- Complete cases strictly over {over['seconds']} seconds ({len(over['cases'])}) "
                       "have unrounded phase times and totals in evidence.timing.cases.over.cases")
    guard = git_guard_line(result.get('git_guard'))
    if guard:
        out.insert(out.index(jail_line(result.get('jail'))) + 1, guard)
    evidence = result.get('evidence') or {}
    out += ['## Counts', '']
    if evidence.get('complete'):
        out.append(', '.join(f'{key} {counts.get(key)}' for key in counts) +
                   f'; expected {evidence.get("expected")}, deselected {evidence.get("deselected")}')
    else:
        out.append('Evidence INCOMPLETE; counts unknown. Causes: ' + '; '.join(evidence.get('causes') or ['no evidence']))
        expected = evidence.get('expected')
        out.append('Observed at least: ' + ', '.join(f'{key} {value}' for key, value in observed.items()) +
                   f'; collection errors {evidence.get("collection_errors")}; '
                   f'expected {"unknown" if expected is None else expected}, reached terminal {evidence.get("terminal")}')
        partial = evidence.get('collection') in ('partial', 'unverified')
        if evidence.get('collection') == 'partial':
            out.append(COLLECTION_INTERRUPTED)
        elif evidence.get('collection') == 'unverified':
            out.append(COLLECTION_UNVERIFIED)
        elif expected is None:
            out.append(NEVER_COLLECTED_DURING if evidence.get('plugin') else NEVER_COLLECTED_SETUP)
        if evidence.get('missing'):
            out.append(f'{PARTIAL_MISSING if partial else "Never reached a terminal report"} '
                       f'({len(evidence["missing"])}):')
            out.append(block('\n'.join(evidence['missing'])))
    if evidence.get('plugin') == [1] and evidence.get('collection') != 'unverified':
        out.append(PLUGIN_1)
    out += ['', '## Failures', '']
    if drill := result.get('drill_evidence'):
        out.append(f'Synthetic drill diagnostics retained in `{drill["folder"]}` '
                   f'({drill["files"]} files, {drill["bytes"]} bytes).')
        if drill.get('limited'):
            out.append('The retention limit was reached.')
        if drill.get('error'):
            out.append(f'Retention ended with {drill["error"]}.')
        out.append('')
    if not failures:
        out.append('None recorded.')
    for entry, failure in zip(result.get('failures', []), failures):
        text = failure_text(int(entry['file'][9:12]), failure)
        lines = text.splitlines()
        shown = '\n'.join(lines[:SUMMARY_LINES])
        out += [f'### {entry["file"]}: `{entry["nodeid"]}` ({entry["phase"]})', '', block(shown)]
        if len(lines) > SUMMARY_LINES:
            out.append(f'Summary truncated at {SUMMARY_LINES} of {len(lines)} lines; the complete text is '
                       f'{entry["file"]} ({entry["bytes"]} bytes), retained with this report.')
        out.append('')
    for text in evidence.get('texts') or []:
        out += [f'### {text["kind"]} ({text["role"]})', '', block(text['text']), '']
    out += ['## Source before and after', '']
    for name in ('target', 'checkout'):
        manifests = result.get('manifests', {}).get(name, {})
        for key, value in manifests.items():
            out.append(f'- {name} {key}: `{json.dumps(value, sort_keys=True)}`')
    out += ['', '## Environment and tools', '']
    for key in ('checkout', 'ci_layout'):
        if key in result:
            out.append(f'- {key}: `{json.dumps(result[key], sort_keys=True)}`')
    out.append(f'- pytest session layouts: `{json.dumps(evidence.get("session_layouts", []), sort_keys=True)}`')
    for key, value in result.get('environment', {}).items():
        out.append(f'- {key}: `{json.dumps(value, sort_keys=True)}`')
    for key, value in result.get('tools', {}).items():
        out.append(f'- {key}: `{json.dumps(value, sort_keys=True)}`')
    if 'capacity_trial' in result:
        out += ['', '## Capacity trial', '', block(json.dumps(result['capacity_trial'], indent=2, sort_keys=True))]
    out += ['', '## Working storage', '',
            'Disk fallback: ' + result['working_storage']['reason']
            if result.get('working_storage', {}).get('reason') else 'Working files use ' + result.get('working_storage', {}).get('kind', 'unrecorded storage'),
            '', block(json.dumps(result.get('working_storage', {}), indent=2, sort_keys=True)),
            '', '## Drive writes', '', block(json.dumps(result.get('drive_writes', {}), indent=2, sort_keys=True))]
    out += ['', '## Cleanup', '', block(json.dumps(result.get('cleanup', {}), indent=2, sort_keys=True)), '',
            '## Complete console output', '', block(console or '(no console output)'), '']
    return '\n'.join(out)


def write(results_fd: int, result: dict, console: str, failures: list[dict]) -> None:
    """The report first, the result last: a result that names its outcome always has its report beside it."""
    write_atomic(results_fd, 'report.md', render(result, console, failures).encode('utf-8', errors='replace'))
    write_json(results_fd, 'result.json', result)

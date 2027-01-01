"""What a run's recorded events prove: the expected set, what reached a terminal report, the counts, and each
failure's complete text. A count is stated only when the events prove the run complete; otherwise it is
``None`` (unknown) and the observed figure is given as a lower bound. Known collection errors stay known. With
no collection recorded, or only part of one, the expected count is ``None`` too: what pytest would have run is
unknown, not empty. Evidence plugin 2 marks a collection that completed, and every recorded process must have
marked its own; plugin 1 evidence, which cannot tell, is read as before when every process reports version 1: a
recorded collection is taken as complete. Versions that differ or are missing leave the collection unverified."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import stat

from .layout import DIRECTORY, Refused

CATEGORIES = ('passed', 'failed', 'error', 'skipped', 'xfailed', 'xpassed')


def load(folder: Path, *, parent_fd=None) -> tuple[dict[str, list[dict]], list[str]]:
    """Events by role; a torn last line (a process killed mid-write) is noted, never guessed at."""
    events, problems = {}, []
    if parent_fd is None:
        if not folder.is_dir():
            return events, ['no evidence folder: the evidence plugin never started']
        sources = [(path, None) for path in sorted(folder.glob('*.jsonl'))]
        return _load_sources(sources, events, problems)
    try:
        fd = os.open(folder.name, DIRECTORY, dir_fd=parent_fd)
    except FileNotFoundError:
        return events, ['no evidence folder: the evidence plugin never started']
    try:
        if os.fstat(fd).st_uid != os.getuid() or os.fstat(fd).st_dev != os.fstat(parent_fd).st_dev:
            raise Refused(f'{folder}: evidence ownership/filesystem differs; retained')
        sources = [(folder / name, fd) for name in sorted(os.listdir(fd)) if name.endswith('.jsonl')]
        return _load_sources(sources, events, problems)
    finally:
        os.close(fd)


def read_owned(parent_fd, name, where):
    """Read one regular evidence file through its verified directory, without following a link."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_dev != os.fstat(parent_fd).st_dev:
            raise Refused(f'{where}: not this run\'s regular evidence file; retained')
        with os.fdopen(os.dup(fd), 'r', encoding='utf-8', errors='replace') as handle:
            return handle.read()
    finally:
        os.close(fd)


def _load_sources(sources, events, problems):
    for path, fd in sources:
        text = path.read_text(encoding='utf-8', errors='replace') if fd is None else read_owned(fd, path.name, path)
        lines = text.split('\n')
        role = path.stem
        events[role] = []
        for number, line in enumerate(lines, 1):
            if not line:
                continue
            try:
                events[role].append(json.loads(line))
            except ValueError:
                problems.append(f'{path.name} line {number}: unreadable event (torn write)')
    return events, problems


def category(report: dict) -> str | None:
    """The terminal category a phase report adds, as pytest's own summary counts it."""
    when, outcome, xfail = report['when'], report['outcome'], report.get('wasxfail')
    if outcome == 'failed':
        return 'failed' if when in ('call', '???') else 'error'
    if outcome == 'skipped':
        return 'xfailed' if xfail else 'skipped'
    if outcome == 'passed' and when == 'call':
        return 'xpassed' if xfail else 'passed'
    return None


def marked_complete(events: list[dict]) -> bool:
    """Whether these events hold a collection its recorder marked complete (evidence plugin 2)."""
    return any(event['kind'] == 'collected' and event.get('complete') is True for event in events)


def start_summaries(starts: list[dict]) -> tuple[list, list, list[str]]:
    """Validate optional start metadata before hashing or comparing any of its values."""
    tools, plugins, problems = set(), set(), []
    for event in starts:
        versions = tuple(event.get(name) for name in ('pytest', 'xdist', 'python'))
        if all(value is None or isinstance(value, str) for value in versions):
            tools.add(versions)
        else:
            problems.append('malformed tools in start event: versions must be strings or null')
        names = event.get('plugins', [])
        if isinstance(names, list) and all(isinstance(name, str) for name in names):
            plugins.update(names)
        else:
            problems.append('malformed plugins in start event: expected a list of strings')
    # Missing optional tools remain null; a null and a measured version can both occur across processes.
    ordered_tools = sorted(tools, key=lambda row: tuple((value is not None, value or '') for value in row))
    return ordered_tools, sorted(plugins), list(dict.fromkeys(problems))


def timing(main: list[dict], events: dict | None = None) -> dict:
    """Each worker's busy seconds (its reports' durations), tests and last report, and seconds per test file.

    Times are the reports the controller received, in seconds from the controller's own start. Evidence that lacks
    a field still analyses: a missing duration counts nothing, a missing time leaves the last report unknown.

    Those same controller reports also sum setup, call and teardown, for the suite and for each file. The phase
    is used only when it is one of those strings. A list, a dict, or any other phase stays out of the totals.
    A duration that is missing, negative or not finite is left out of that sum. The sum is then not complete,
    and when every duration was left out the seconds are absent rather than zero. Worker logs are not added:
    a report is counted once, from the controller. Busy time, the test count and the per-file total are unchanged.

    Collection intervals use events the run already records. A serial run, one with no worker log, no
    node_collected event and no named node_down, is the controller's start to its own collected event. With
    workers, each worker's session start to its collected event is kept apart from the controller's start to
    each node_collected event. A worker named only by node_down is included, with both intervals absent: that
    event is never an endpoint. The span is recorded only when both times are finite and the end is not before
    the start, and only when the start and the end each occur once. A missing endpoint, a repeated start, a
    repeated end, or a negative or nonfinite span is not stored as zero and is not a complete interval. A
    collected event that does not mark itself complete stays a partial interval: the span may be present, and
    complete stays false. No node id, section or output is kept."""
    def number(value):
        return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None

    def phase(durations):
        if not durations:
            return {'seconds': None, 'complete': False}
        total, kept, complete = 0.0, False, True
        for value in durations:
            seconds = number(value)
            if seconds is None:
                complete = False
                continue
            total += seconds
            kept = True
        if not kept:
            return {'seconds': None, 'complete': False}
        return {'seconds': round(total, 3), 'complete': complete}

    def stamp(event):
        return number(event.get('at')) if isinstance(event, dict) else None

    def span(start_event, end_event, ended_completely):
        if not isinstance(start_event, dict) or not isinstance(end_event, dict):
            return {'seconds': None, 'complete': False}
        began, ended = stamp(start_event), stamp(end_event)
        if began is None or ended is None or ended < began:
            return {'seconds': None, 'complete': False}
        return {'seconds': round(ended - began, 3), 'complete': ended_completely is True}

    def only(items, kind):
        found = [event for event in items if isinstance(event, dict) and event.get('kind') == kind]
        return found[0] if len(found) == 1 else None

    start = next((number(event.get('at')) for event in main if event.get('kind') == 'start'), None)
    workers, groups = {}, {}
    phase_names = ('setup', 'call', 'teardown')
    suite_raw = {name: [] for name in phase_names}
    file_raw = {}
    for event in main:
        if event.get('kind') != 'report':
            continue
        seconds = number(event.get('duration')) or 0.0
        node = event.get('node') if isinstance(event.get('node'), str) else 'main'
        row = workers.setdefault(node, {'busy': 0.0, 'tests': 0, 'last': None})
        row['busy'] += seconds
        if event.get('when') == 'teardown':
            row['tests'] += 1
        if start is not None and (at := number(event.get('at'))) is not None:
            row['last'] = round(at - start, 3)
        if isinstance(event.get('nodeid'), str):
            name = event['nodeid'].split('::', 1)[0]
            groups[name] = groups.get(name, 0.0) + seconds
        when = event.get('when')
        if isinstance(when, str) and when in suite_raw:
            suite_raw[when].append(event.get('duration'))
            if isinstance(event.get('nodeid'), str):
                name = event['nodeid'].split('::', 1)[0]
                bucket = file_raw.setdefault(name, {phase_name: [] for phase_name in phase_names})
                bucket[when].append(event.get('duration'))
    for row in workers.values():
        row['busy'] = round(row['busy'], 3)
    roles = {}
    if events is not None:
        for role, items in events.items():
            if role == 'main' or not isinstance(items, list):
                continue
            roles[role] = items
    by_node = {}
    down_nodes = set()
    saw_node_event = False
    for event in main:
        if not isinstance(event, dict):
            continue
        kind = event.get('kind')
        node = event.get('node')
        named = node if isinstance(node, str) and node else None
        if kind == 'node_collected':
            saw_node_event = True
            if named is not None:
                by_node.setdefault(named, []).append(event)
        elif kind == 'node_down' and named is not None:
            down_nodes.add(named)  # a name only: node_down is never an endpoint
    if roles or saw_node_event or down_nodes:
        controller_start = only(main, 'start')
        worker_intervals, controller_intervals = {}, {}
        for node in sorted(set(roles) | set(by_node) | down_nodes):
            items = roles.get(node)
            if items is None:
                worker_intervals[node] = {'seconds': None, 'complete': False}
            else:
                collected = only(items, 'collected')
                marked = isinstance(collected, dict) and collected.get('complete') is True
                worker_intervals[node] = span(only(items, 'start'), collected, marked)
            ends = by_node.get(node, [])
            end = ends[0] if len(ends) == 1 else None
            controller_intervals[node] = span(controller_start, end, end is not None)
        collection = {'mode': 'workers', 'serial': None, 'workers': worker_intervals,
                      'controller': controller_intervals}
    else:
        collected = only(main, 'collected')
        marked = isinstance(collected, dict) and collected.get('complete') is True
        collection = {'mode': 'serial', 'serial': span(only(main, 'start'), collected, marked),
                      'workers': {}, 'controller': {}}
    return {'workers': dict(sorted(workers.items())),
            'groups': {name: round(seconds, 3) for name, seconds in sorted(groups.items())},
            'phases': {'suite': {name: phase(suite_raw[name]) for name in phase_names},
                       'files': {name: {phase_name: phase(buckets[phase_name]) for phase_name in phase_names}
                                 for name, buckets in sorted(file_raw.items())}},
            'collection': collection}


CASE_LONGEST = 50  # the longest complete cases of the run kept, by their total
CASE_PER_FILE = 1  # each file's longest complete case, without its path (the key): a whole run stays bounded
CASE_INCOMPLETE = 50  # incomplete cases kept by identity and flags; every one is counted
CASE_PHASES = ('setup', 'call', 'teardown')


def case_identity(nodeid: str, ordinal: int | None) -> dict:
    """A case kept privately: its file, a stable hash of its node id and its collection ordinal, never the node id
    itself (its parameters can carry a test's own words)."""
    return {'path': nodeid.split('::', 1)[0], 'case': hashlib.sha256(nodeid.encode()).hexdigest()[:16],
            'ordinal': ordinal}


def _fingerprint(rows, *, ordered=False):
    data = json.dumps(rows if ordered else sorted(rows), sort_keys=True, separators=(',', ':')).encode()
    return [len(rows), hashlib.sha256(data).hexdigest()]


def identity_check(events, workers, node_sets, complete):
    """Only an agreed, unique collection with one legal phase sequence per ID proves coverage.

    Keep the terminal categories by phase inside the digest. A teardown error may follow
    a passing call. Neither receipt order nor the worker to which an item went matters.
    """
    main = events.get('main', [])
    proof = dict(complete=False, workers=len(workers))
    if (workers != node_sets.keys()
            or sum(e['kind'] == 'node_collected' for e in main) != len(workers)):
        return dict(proof, reason='worker inventory')
    expected = None
    for worker in workers or {'main'}:
        rows = [e for e in events.get(worker, ()) if e['kind'] == 'collected']
        if len(rows) != 1 or rows[0].get('complete') is not True:
            return dict(proof, reason='missing or repeated collection')
        ids = rows[0]['nodeids']
        if (not isinstance(ids, list) or not ids or not all(isinstance(item, str) and item for item in ids)
                or len(ids) != len(set(ids))):
            return dict(proof, reason='empty or duplicate collection')
        if (expected is not None and ids != expected) or (workers and ids != node_sets[worker]):
            return dict(proof, reason='collection disagreement')
        expected = ids
    proof['collected'] = _fingerprint(expected)
    reports = {key: {} for key in expected}
    problems = set()
    for event in main:
        if event['kind'] != 'report':
            continue
        node = event.get('nodeid')
        phases = reports.get(node) if isinstance(node, str) else None
        phase, outcome = event['when'], event['outcome']
        if phases is None:
            problems.add('uncollected')
        elif outcome == 'rerun':
            problems.add('rerun')
        elif phase not in ('setup', 'call', 'teardown') or outcome not in ('passed', 'skipped', 'failed'):
            problems.add('invalid phase or outcome')
        elif phase in phases:
            problems.add('duplicate phase')
        else:
            phases[phase] = category(event) or outcome
    for phases in reports.values():
        if 'setup' not in phases or 'teardown' not in phases:
            problems.add('missing phase')
        elif ('call' in phases) != (phases['setup'] == 'passed'):
            problems.add('unexpected call' if 'call' in phases else 'missing call')
    if not complete:
        problems.add('incomplete or filtered evidence')
    if problems:
        return dict(proof, problems=sorted(problems))
    return dict(proof, complete=True, outcomes=_fingerprint(reports.items()))


def cases(main: list[dict], collections: list[list[str]], *, over: float | None = None) -> dict:
    """Per-case setup, call and teardown seconds from the controller's own reports, the same ones timing() sums; opt
    in only (run --case-timing). ``collections`` is each recorded collection in its order: every worker's, or the one
    of a serial run.

    Nothing is inferred. A case has an ordinal only where every collection lists it once, at the same place; one that
    some collection lacks, lists elsewhere or lists twice is 'collection disagrees' or 'repeated in collection', with
    no ordinal and no rank. A case is complete only with exactly one report of each phase, each phase a known string
    and each duration valid, none skipped; only complete, unambiguous cases are ranked, by their total. Every other
    case keeps its flags: 'unreported' (collected, never reported), 'missing phase', 'duplicate' (a phase reported
    more than once), 'invalid' (a duration missing, negative or not finite, or a phase that is not setup, call or
    teardown, such as a crash's) and 'skipped'. A report for a case no collection lists is 'uncollected'. The lists
    are bounded (CASE_LONGEST, CASE_PER_FILE, CASE_INCOMPLETE); the counts are whole. The optional over list
    retains every qualifying case with its original phase durations and total, before display rounding."""
    def valid(value):
        return type(value) in (int, float) and math.isfinite(value) and value >= 0

    lists = [list(ids) for ids in collections if isinstance(ids, (list, tuple))]
    universe, ordinals, ambiguous = {}, {}, {}
    where = []  # per collection, each case's places in it
    for ids in lists:
        places = {}
        for index, nodeid in enumerate(ids):
            if isinstance(nodeid, str):
                universe.setdefault(nodeid, None)
                places.setdefault(nodeid, []).append(index)
        where.append(places)
    for nodeid in universe:
        places = [found.get(nodeid, []) for found in where]
        if any(len(found) > 1 for found in places):
            ambiguous[nodeid] = 'repeated in collection'
        elif any(not found for found in places) or len({found[0] for found in places}) != 1:
            ambiguous[nodeid] = 'collection disagrees'
        else:
            ordinals[nodeid] = places[0][0]
    reported: dict[str, dict[str, list]] = {}
    for event in main:
        if event.get('kind') != 'report' or not isinstance(event.get('nodeid'), str):
            continue
        when = event.get('when')
        phase = when if isinstance(when, str) and when in CASE_PHASES else None  # None: a phase of no known kind
        reported.setdefault(event['nodeid'], {}).setdefault(phase, []).append(event)
    counts = dict(collections=len(lists), collection_agreed=all(ids == lists[0] for ids in lists),
                  collected=len(universe), reported=len(reported), complete=0, incomplete=0, skipped=0, invalid=0,
                  duplicate=0, missing_phase=0, unreported=0, collection_disagrees=0, repeated_in_collection=0,
                  uncollected=len([nodeid for nodeid in reported if nodeid not in universe]))
    complete, incomplete, files = [], [], {}
    selected = []
    for nodeid in [*universe, *sorted(n for n in reported if n not in universe)]:
        identity = case_identity(nodeid, ordinals.get(nodeid))
        row = files.setdefault(identity['path'], {'cases': 0, 'complete': 0, 'incomplete': 0, 'longest': []})
        row['cases'] += 1
        phases = reported.get(nodeid, {})
        flags = []
        if nodeid in ambiguous:
            flags.append(ambiguous[nodeid])
        if not phases:
            flags.append('unreported')
        else:
            known = {name: phases.get(name, []) for name in CASE_PHASES}
            skipped = any(event.get('outcome') == 'skipped' for events in phases.values() for event in events)
            if any(len(events) > 1 for events in known.values()):
                flags.append('duplicate')
            if not skipped and any(not events for events in known.values()):
                flags.append('missing phase')  # a skip has no call by its nature: it is 'skipped', not missing
            if None in phases or any(not valid(event.get('duration')) for events in known.values() for event in events):
                flags.append('invalid')
            if skipped:
                flags.append('skipped')
        if nodeid not in universe:
            flags.append('uncollected')
        for flag in flags:
            key = flag.replace(' ', '_')
            if key in counts and key != 'uncollected':
                counts[key] += 1
        if flags:
            counts['incomplete'] += 1
            row['incomplete'] += 1
            if len(incomplete) < CASE_INCOMPLETE:
                incomplete.append({**identity, 'flags': flags})
            continue
        raw = {name: phases[name][0]['duration'] for name in CASE_PHASES}
        raw['total'] = sum(raw.values())
        if over is not None and raw['total'] > over:
            selected.append({**identity, **raw})
        seconds = {name: round(value, 3) for name, value in raw.items()}
        entry = {**identity, **seconds}
        counts['complete'] += 1
        row['complete'] += 1
        complete.append(entry)
        within = {key: value for key, value in entry.items() if key != 'path'}
        row['longest'] = sorted([*row['longest'], within], key=_longest)[:CASE_PER_FILE]
    result = {'identity': 'path, sha256(node id)[:16], collection ordinal',
              'bounds': {'longest': CASE_LONGEST, 'per_file': CASE_PER_FILE, 'incomplete': CASE_INCOMPLETE},
              'counts': counts,
              'longest': sorted(complete, key=_longest)[:CASE_LONGEST],
              'files': dict(sorted(files.items())),
              'incomplete': incomplete}
    if over is not None:
        result['over'] = {'seconds': over, 'cases': sorted(selected, key=_longest)}
    return result


def _longest(entry: dict):
    ordinal = entry['ordinal']
    return (-entry['total'], ordinal is None, ordinal if ordinal is not None else 0, entry['case'])


def analyse(folder: Path, pytest_exit: int | None, *, parent_fd=None, case_timing: bool = False,
            case_timing_over: float | None = None) -> dict:
    events, problems = load(folder, parent_fd=parent_fd)
    main = events.get('main', [])
    starts = [event for role in events.values() for event in role if event['kind'] == 'start']
    tools, plugins, metadata_problems = start_summaries(starts)
    layouts = []
    for event in starts:
        if 'layout' not in event:
            continue
        if not isinstance(event['layout'], dict):
            metadata_problems.append('malformed layout in start event: expected an object')
        else:
            layouts.append({**event['layout'], 'role': event['role']})
    finish = next((event for event in main if event['kind'] == 'finish'), None)
    node_sets = {}
    for event in main:
        if event['kind'] == 'node_collected':
            node_sets[event['node']] = event['nodeids']
    xdist = bool(node_sets) or any(role != 'main' for role in events)
    expected, collection_agreed = [], True
    collected = [event for event in main if event['kind'] == 'collected']
    versions = [event.get('plugin') for event in starts]
    integers = bool(versions) and all(type(version) is int for version in versions)  # before any set is made
    legacy = integers and set(versions) == {1}
    marked = integers and len(set(versions)) == 1 and versions[0] >= 2  # one modern version, agreed by all
    # Every recorded worker counts: those the controller knows (a collection or a node going down) and every
    # worker whose own recorder started. Each must have marked its own collection complete; none is inferred.
    workers = (set(node_sets) | {event['node'] for event in main if event['kind'] == 'node_down'}
               | {role for role, items in events.items() if role != 'main' and any(e['kind'] == 'start' for e in items)})
    if node_sets:
        sets = [tuple(ids) for ids in node_sets.values()]
        collection_agreed = all(set(ids) == set(sets[0]) for ids in sets)
        expected = sorted(set().union(*map(set, sets)))
    elif collected:
        expected = collected[-1]['nodeids']
    completed = (all(marked_complete(events.get(worker, [])) for worker in workers)
                 and (bool(node_sets) or marked_complete(collected[-1:])))
    if not (node_sets or collected):
        collection = 'none'
    elif legacy:
        collection = 'complete'  # plugin 1 cannot tell a completed collection: read as before
    elif not marked:
        collection = 'unverified'  # versions differ or are missing: whether it completed is unknown
    else:
        collection = 'complete' if completed else 'partial'
    collection_known = collection == 'complete'
    deselected = sorted({nodeid for role in events.values() for event in role if event['kind'] == 'deselected'
                         for nodeid in event['nodeids']})
    collect_errors = {}
    for role in events.values():
        for event in role:
            if event['kind'] == 'collect' and event['outcome'] == 'failed':
                collect_errors.setdefault(event['nodeid'], event)
    reports = [event for event in main if event['kind'] == 'report']
    terminal, observed, failures = set(), dict.fromkeys(CATEGORIES, 0), []
    for report in reports:
        kind = category(report)
        if kind:
            observed[kind] += 1
        if report['when'] in ('teardown', '???'):
            terminal.add(report['nodeid'])
        if report['outcome'] == 'failed':
            failures.append({'nodeid': report['nodeid'], 'phase': report['when'], 'node': report.get('node'),
                             'longrepr': report.get('longrepr', ''), 'sections': report.get('sections', [])})
    for nodeid, event in collect_errors.items():
        failures.append({'nodeid': nodeid or '(collection)', 'phase': 'collection', 'node': event['role'],
                         'longrepr': event.get('longrepr', ''), 'sections': event.get('sections', [])})
    lost = [event for event in main if event['kind'] == 'node_down' and event.get('error')]
    crashes = [event for event in main if event['kind'] == 'crash']
    texts = [{'kind': event['kind'], 'role': event['role'], 'text': event.get('text', '')}
             for role in events.values() for event in role if event['kind'] in ('internalerror', 'interrupt')]
    missing = sorted(set(expected) - terminal)
    causes = list(metadata_problems)
    if not starts:
        causes.append('the evidence plugin never started')
    if finish is None:
        causes.append('the session did not finish (no sessionfinish event)')
    if collection == 'none':
        causes.append('collection never finished (no collection was recorded)')
    elif collection == 'partial':
        causes.append('collection interrupted: the recorded collection is partial')
    elif collection == 'unverified':
        causes.append('evidence plugin versions differ or are missing across processes: whether the recorded '
                      'collection completed is unknown')
    if problems:
        causes.append('torn evidence lines')
    if not collection_agreed:
        causes.append('xdist workers collected different sets')
    if collect_errors:
        causes.append(f'{len(collect_errors)} collection error(s)')
    if lost or crashes:
        causes.append(f'{len(lost)} worker(s) lost, {len(crashes)} crashed item(s)')
    if missing:
        causes.append(f'{len(missing)} expected item(s) never reached a terminal report')
    if texts:
        causes.append('internal error or interruption recorded')
    if finish is not None:
        status = finish['exitstatus']
        bad = observed['failed'] + observed['error']
        agrees = ((status == 0 and bad == 0 and expected) or (status == 1 and bad > 0)
                  or (status == 5 and not expected))
        if pytest_exit is not None and pytest_exit != status:
            causes.append(f'pytest exited {pytest_exit} but its session finished with {status}')
        elif not agrees:
            causes.append(f'session exit status {status} disagrees with the recorded reports')
    complete = not causes
    found_timing = timing(main, events)
    if case_timing:  # opt in only: the default receipt is unchanged
        recorded = list(node_sets.values()) if node_sets else [collected[-1]['nodeids']] if collected else []
        found_timing['cases'] = cases(main, recorded, over=case_timing_over)
        proof = identity_check(events, workers, node_sets, complete and not deselected and collection_known)
        if case_timing_over is not None and proof['complete']:
            # Only an agreed, unique collection can bind the same ordinals across runs.
            proof['collection_order'] = _fingerprint(recorded[0], ordered=True)
        found_timing['cases']['identity_check'] = proof
    return {
        'timing': found_timing,
        'complete': complete,
        'causes': causes,
        'xdist': xdist,
        'plugin': sorted({version for version in versions if type(version) is int}),
        'tools': tools,
        'plugins': plugins,
        'collection': collection,
        'expected': len(expected) if collection_known else None,
        'session_layouts': layouts,
        'deselected': len(deselected),
        'terminal': len(terminal & set(expected)),
        'missing': missing,
        'collection_errors': len(collect_errors),
        'counts': dict(observed) if complete else dict.fromkeys(CATEGORIES),
        'observed_at_least': dict(observed),
        'workers_lost': [{'node': event['node'], 'error': event['error']} for event in lost],
        'crashed_items': [event['nodeid'] for event in crashes],
        'session_exit': finish['exitstatus'] if finish else None,
        'failures': failures,
        'texts': texts,
        'problems': problems,
    }

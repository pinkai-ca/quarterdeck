"""Read two local Git snapshots and compare likely affected tests with supplied file lists."""
from __future__ import annotations

from collections import defaultdict
import hashlib
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import subprocess
from tempfile import NamedTemporaryFile

from . import gitops, standing
from .layout import Refused, git_environment
from .selection_imports import Graph, is_test, parse
from .selection_inspect import STAMP_TEST, inspected, stamp_line, stamp_touched


def git(*args: str, data: bytes | None = None, top: Path | None = None) -> bytes:
    env = git_environment() | {'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''}
    result = subprocess.run(['git', *gitops.PINNED_CONFIG, '--no-replace-objects', *args],
                            env=env, input=data, capture_output=True, cwd=top)
    if result.returncode:
        raise Refused(f'cannot read local Git history ({args[0]}): {result.stderr.decode(errors="replace").strip()}')
    return result.stdout


def revision(side: str, value: str) -> str:
    try:
        return git('rev-parse', '--verify', '--end-of-options', value + '^{commit}').decode().strip()
    except Refused as error:
        raise Refused(f'unavailable {side} revision {value!r}: {error}') from None


def snapshot(commit: str, *, top: Path | None = None) -> dict[str, tuple[str, str]]:
    entries = {}
    for record in git('ls-tree', '--full-tree', '-rz', commit, top=top).split(b'\0'):
        if record:
            header, name = record.decode().split('\t', 1)
            if '\n' in name or '\r' in name:
                raise Refused(f'cannot represent a line break in a file list: {name!r}')
            mode, _, blob = header.split()
            entries[name] = mode, blob
    return entries


def sources(entries, cache, warnings, candidates, *, focused=False, top=None):
    wanted = {}
    for name, (mode, blob) in entries.items():
        if name.endswith('.py') and (not focused or is_test(name)):
            if mode.startswith('100'):
                wanted[name] = blob
            else:
                warnings.add(f'non-regular Python path not parsed: {name}')
    missing = sorted(set(wanted.values()) - cache.keys())
    if missing:
        stream = BytesIO(git('cat-file', '--batch', top=top, data=''.join(blob + '\n' for blob in missing).encode()))
        for blob in missing:
            header = stream.readline().split()
            if len(header) != 3 or header[:2] != [blob.encode(), b'blob'] or not header[2].isdigit():
                raise Refused(f'cannot read Python blob {blob}')
            data = stream.read(int(header[2]))
            if stream.read(1) != b'\n':
                raise Refused(f'incomplete Python blob {blob}')
            if b'getsource' in data:
                candidates[blob] = data
            cache[blob] = None if focused else parse(data)
    return {name: cache[blob] for name, blob in wanted.items()}


def differences(before, after):
    # Comparing both path maps retains both sides of renames, independent
    # of Git rename detection, and includes deletions and mode changes.
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def focused_readers(top: Path, head: str):
    """Match the target's own committed tests. Only parse blobs that can name getsource."""
    try:
        bases = git('merge-base', '--all', gitops.MAIN, head, top=top).decode().splitlines()
        base = bases[0] if len(bases) == 1 else None
    except Refused:
        base = None
    reason = None
    if not base or base == head:
        reason = 'target at or behind main' if base else 'no reliable merge base with main'
        base = None
    before, after = snapshot(base, top=top) if base else {}, snapshot(head, top=top)
    warnings, cache, candidates = set(), {}, {}
    for entries in (before, after):
        sources(entries, cache, warnings, candidates, focused=True, top=top)
    changed = differences(before, after)
    found, issues = inspected(before, after, changed, candidates, all_readers=base is None)
    stamped, unread = stamp_touched(before, after, changed, lambda blob: git('cat-file', 'blob', blob, top=top))
    result = dict(files=sorted(found | {STAMP_TEST} if stamped else found), base=base, reason=reason,
                  warnings=sorted(warnings | issues | unread))
    if stamped:
        result['stamped'] = stamped
    return result


def analyse(base: str, tip: str):
    before, after = snapshot(base), snapshot(tip)
    changed = differences(before, after)
    graph = Graph({path for path in changed if path.endswith('.py')})
    cache, candidates = {}, {}
    graph.add('base', sources(before, cache, graph.warnings, candidates))
    files = sources(after, cache, graph.warnings, candidates)
    graph.add('tip', files)
    tests = {path for path in files if is_test(path)}
    imported = graph.selection(tests)
    production = {path for path in graph.changed if path.startswith('src/')}
    helpers = graph.changed - production - tests
    for path in changed - graph.changed:
        graph.warnings.add(f'changed non-Python path outside the import graph: {path}')
    for path in helpers:
        graph.warnings.add(f'changed Python helper reached only through dependencies: {path}')
    readers, issues = inspected(before, after, changed, candidates)
    stamped, unread = stamp_touched(before, after, changed, lambda blob: git('cat-file', 'blob', blob))
    if stamped:
        readers.add(STAMP_TEST)
    return tests, imported, changed & tests, production, graph.warnings | issues | unread, readers & tests, stamped


def read_lists(lists: list[Path]):
    files, nodes = set(), defaultdict(set)
    for path in lists:
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            name, sep, node = line.partition('::')
            file = PurePosixPath(name.strip())
            if not file.parts or file.is_absolute() or '..' in file.parts or (sep and not node.strip()):
                raise Refused(f'{path}:{number}: expected a repository-relative test path or node')
            if sep:
                nodes[str(file)].add(node.strip())
            else:
                files.add(str(file))
    return files, nodes


def compare(args):
    base, tip = revision('base', args.base), revision('tip', args.tip)
    files, nodes = read_lists(args.lists)
    tests, imported, changed, production, warnings, readers, stamped = analyse(base, tip)
    checks = tests.intersection(standing.FILES)
    required = imported | changed | checks | readers
    named = files | set(nodes)
    missing = named - tests
    additions = named - required - missing
    omitted = required - files
    node_only = omitted & nodes.keys()
    for path in set(standing.FILES) - tests:
        warnings.add(f'standing file absent at tip: {path}')
    if node_only:
        warnings.add(f'{len(node_only)} required files named only by node')
    if missing:
        warnings.add(f'{len(missing)} listed paths are not test files at the tip')

    outputs = {'required': required, 'omitted': omitted, 'node-only': node_only,
               'inspected': readers, 'inspected-omitted': readers - files,
               'additions': additions, 'missing': missing}
    counts = dict(imported=len(imported), changed_tests=len(changed), standing=len(checks),
                  laws=len(tests.intersection(standing.FILES[:3])), required=len(required),
                  builder_files=len(files), builder_node_files=len(nodes), builder_nodes=sum(map(len, nodes.values())),
                  omitted=len(omitted), node_only=len(node_only), additions=len(additions), missing=len(missing),
                  covered=len(required & files), inspected=len(readers), inspected_omitted=len(readers - files))
    summary = dict(name=args.name, base=base, tip=tip, lists=list(map(str, args.lists)),
                   measure='testrunner.selection_imports', tip_test_files=len(tests), counts=counts,
                   changed_prod=sorted(production), changed_tests=sorted(changed), standing=sorted(checks),
                   stamped=stamped,
                   selection_sha256=hashlib.sha256('\n'.join(sorted(imported)).encode()).hexdigest(),
                   unresolved_coverage=sorted(warnings))
    return outputs, summary


def write(path: Path, text: str) -> None:
    # Replace each previous output without following an existing file link.
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(text.encode())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def preview(args) -> int:
    try:
        outputs, summary = compare(args)
        args.out.mkdir(parents=True, exist_ok=True)
        for name, paths in outputs.items():
            write(args.out / (name + '.txt'), ''.join(path + '\n' for path in sorted(paths)))
        write(args.out / 'summary.json', json.dumps(summary, indent=2) + '\n')
    except (OSError, UnicodeError) as error:
        raise Refused(f'cannot prepare selection preview: {error}') from None
    counts = summary['counts']
    print(f"Advisory selection {summary['base']}..{summary['tip']}")
    print(f"{counts['inspected']} required source readers, {counts['inspected_omitted']} omitted "
          f"({args.out / 'inspected-omitted.txt'})")
    if summary['stamped']:
        print(stamp_line(summary['stamped']))
    print(f"{counts['required']} required, {counts['covered']} covered, {counts['omitted']} omitted, "
          f"{counts['node_only']} node-only, {counts['additions']} additions, {counts['missing']} missing")
    print(f"{len(summary['unresolved_coverage'])} coverage warnings in {args.out / 'summary.json'}")
    print(f"Complete omissions in {args.out / 'omitted.txt'}")
    return 0

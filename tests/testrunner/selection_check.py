"""Compare reviewer-supplied paths with one saved run's explicit selectors."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re

from . import gitops
from .layout import RESULTS, Refused, Root, git_environment, read_json, run_name


def read_receipt(project: Path, run: str) -> dict:
    root = Root(project, create=False)
    where = root.path / RESULTS / run / 'result.json'
    try:
        fd = root.child(RESULTS, run, create=False)
        try:
            result = read_json(fd, 'result.json', where)
        finally:
            os.close(fd)
    except FileNotFoundError:
        result = None
    finally:
        root.close()
    if result is None:
        raise Refused(f'run {run}: no saved result at {where}')
    if result.get('run') != run:
        raise Refused(f'run {run}: saved result has a different run id')
    return result


def relative_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or value.startswith('-') or '\0' in value or path.is_absolute() or '..' in path.parts:
        raise Refused(f'{value!r} must be a path relative to the repository root')
    return path


def recorded_selectors(result: dict) -> tuple[set[PurePosixPath], set[PurePosixPath]]:
    outcome = result.get('outcome')
    if not isinstance(outcome, dict) or type(outcome.get('wrapper_exit')) is not int:
        raise Refused('the receipt has no finished run outcome')
    selection = result.get('selection')
    if not isinstance(selection, dict) or selection.get('name') not in ('whole', 'fast', 'targets'):
        raise Refused('the receipt has no recognized selection')
    lane, targets = selection['name'], selection.get('targets')
    if targets == [] and lane == 'whole' and selection.get('reason') == 'no tests/unit or tests/contract':
        raise Refused('the receipt records default pytest discovery with no explicit file or directory selectors')
    if (not isinstance(targets, list) or not targets or not all(isinstance(item, str) for item in targets)
            or (lane == 'whole' and targets != ['tests'])
            or (lane == 'fast' and targets not in (['tests/unit'], ['tests/contract'], ['tests/unit', 'tests/contract']))):
        raise Refused('the receipt has malformed selectors for its recorded lane')
    argv = result.get('argv')
    if (not isinstance(argv, list) or len(argv) < 3 + len(targets) or argv[1:3] != ['-m', 'pytest']
            or not all(isinstance(arg, str) for arg in argv) or argv[-len(targets):] != targets):
        raise Refused('the receipt has no pytest command matching the recorded selectors')

    full, nodes = set(), set()
    for target in targets:
        path, separator, node = target.partition('::')
        selector = relative_path(path)
        if separator:
            if not selector.parts or not node or '\0' in node:
                raise Refused(f'the receipt has an invalid node selector {target!r}')
            nodes.add(selector)
        else:
            full.add(selector)
    return full, nodes


def tested_files(project: Path, head: str, paths: list[PurePosixPath]) -> set[PurePosixPath]:
    env = git_environment() | {'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''}
    config = ('--no-replace-objects',)
    commit = gitops.git(project, 'rev-parse', '--verify', '-q', f'{head}^{{commit}}',
                        check=False, env=env, config=config).strip()
    if commit != head:
        raise Refused('the exact tested commit is unavailable in this repository')

    tree = gitops.git(project, 'cat-file', '-t', f'{head}^{{tree}}',
                      check=False, env=env, config=config).strip()
    if tree != 'tree':
        raise Refused('the tested commit\'s tree is unavailable in this repository')

    files = set()
    for path in dict.fromkeys(paths):
        kind = gitops.git(project, 'cat-file', '-t', f'{head}:{path}',
                          check=False, env=env, config=config).strip()
        if kind == 'blob':
            files.add(path)
    return files


def check(run: str, files: list[str]) -> int:
    run = run_name(run)
    paths = []
    for name in files:
        path = relative_path(name)
        if not path.parts or '::' in name or name.endswith('/'):
            raise Refused(f'{name!r} must name a repository-relative test file')
        paths.append(path)

    try:
        project = gitops.resolve(Path.cwd()).project
        result = read_receipt(project, run)
    except OSError as error:
        raise Refused(f'run {run}: cannot read the saved result ({error.strerror})') from None
    target = result.get('target')
    head = target.get('head') if isinstance(target, dict) else None
    if not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', head):
        raise Refused(f'run {run}: the receipt has no exact target commit')
    try:
        full, nodes = recorded_selectors(result)
        existing = tested_files(project, head, paths)
    except Refused as error:
        raise Refused(f'run {run}, target {head}: {error}') from None

    absent, missing, partial = [], [], []
    for name, path in zip(files, paths):
        if path not in existing:
            absent.append(name)
        elif path not in full and not any(parent in full for parent in path.parents):
            (partial if path in nodes else missing).append(name)
    print(f'Run {run}\nTarget commit {head}\nSelector coverage only. See the run report for execution and outcome.')
    for heading, names in (('Missing files', missing), ('Node-only files', partial),
                           ('Not in the tested commit', absent)):
        print(f'{heading} ({len(names)})')
        for name in names:
            print(f'  {name!r}')
    return 1 if missing or partial or absent else 0

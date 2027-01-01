"""The test tool's verbs. A refusal prints its reason and exits 2."""
from __future__ import annotations

import argparse
import math
import json
from pathlib import Path
import sys

from . import builder_checks, clean, gitops, resources, run, schedule, selection_check, socket_roots
from .layout import Refused, Root


RETIRED_CI_ORDERED = ('--ci-ordered is retired: --ci-layout now hands out its tests from the shared queue by itself, '
                      'as ci.yml does; run --ci-layout without it')


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog='tests/testrun.py', description=__doc__)
    verbs = top.add_subparsers(dest='verb', required=True)
    p = verbs.add_parser('run', help='unit, contract and standing tests by default; --whole for a signing run',
                        description='Default: existing tests/unit and tests/contract at 16 workers; with neither, '
                                    'whole project discovery at 8 workers, with the reason printed. Signing runs explicitly '
                                    'choose --whole (every test, 8 workers). Four eight-worker slots: fast takes two '
                                    'together, whole/named takes one. Fast and named runs include the standing '
                                    'test files present in the target and tests inspecting changed source. '
                                    'Naming a node in either group selects that file.')
    p.add_argument('targets', nargs='*', help='named paths or node ids (8 workers by default); omit for fast where available')
    lanes = p.add_mutually_exclusive_group()
    lanes.add_argument('--fast', dest='lane', action='store_const', const='fast',
                       help='existing unit/contract directories plus standing tests, 16 workers by default; neither: whole project at 8')
    lanes.add_argument('--whole', dest='lane', action='store_const', const='whole',
                       help='every test, 8 workers by default; required for a signing run')
    p.add_argument('--quiet-machine', action='store_true',
                   help='non-signing ordinary --whole only, without -n, in a confirmed quiet reservation through '
                        'cleanup. Request 24 workers in four slots together, falling back to eight in one slot')
    p.add_argument('--declared-packages', action='store_true',
                   help='ordinary runs only, offline dev venv from reviewed .testruns/wheels with import checks')
    p.add_argument('--case-timing', action='store_true',
                   help='also keep a bounded summary of case timing (setup, call, teardown: the longest cases and '
                        'every count) in result.json evidence.timing.cases (opt in; never for signing)')
    p.add_argument('--case-timing-over', type=float, metavar='SECONDS',
                   help='with --case-timing, also keep every complete case whose unrounded total exceeds '
                        'this finite, nonnegative number of seconds')
    p.add_argument('--claude-standing', action='store_true',
                   help='fast and named runs on Claude (the signing run): also take the Claude-only standing files; '
                        'every run records them as selected, covered, partial, omitted or absent')
    p.add_argument('--target', help='the worktree to test (default: the one the current directory is in)')
    p.add_argument('--ci-layout', action='store_true',
                   help='use an independent owned repository and CI pytest/disk layout inside required memory storage (local tools only)')
    p.add_argument('--ci-ordered', action='store_true', help=argparse.SUPPRESS)  # retired: refused with its reason
    p.add_argument('-n', dest='workers', type=int, default=None,
                   help='xdist workers: fast defaults to 16, at most 16; whole/named default to 8, at most 8 (0: none)')
    p.add_argument('--timeout', type=float, default=3600.0,
                   help='seconds pytest may run, counted from its start (default 3600); setup has its own bound of '
                        '600 s from admission to a slot, and the wait for a slot is bounded by --wait alone')
    p.add_argument('--memory-mib', type=resources.memory_mib, default=resources.DEFAULT_MEMORY_MIB,
                   help=f'per-process address-space cap, at most {resources.DEFAULT_MEMORY_MIB} MiB (default)')
    p.add_argument('--wait', type=float, default=0.0,
                   help='seconds to wait for the required slots together (fast: two, whole/named: one of four), outside both time bounds (default: refuse at once)')
    p.add_argument('--jail', action='store_true',
                   help='run the target\'s code inside bubblewrap, built by this copy of the tool: for a change '
                        'from outside the crew')
    p.add_argument('--builder-checks', dest='builder_checks', metavar='SITE',
                   help='a builder\'s run: refused at admission, naming each failing check, unless no sync, catch-up, '
                        'landing window, comparison or signing run is in progress, at most two builder runs hold slots, '
                        '30 GiB memory and 65 GiB disk are free and no render or rising memory pressure is seen. SITE '
                        'is a JSON object of the site\'s facts, each required: ship_runtime, landing_window, '
                        'comparison_lock, signing_seats, render_marker, render_processes. During the run, under 57 GiB free it says '
                        'so, and under 53 GiB the newest builder run stops itself')
    mapping = verbs.add_parser('map', help='compare separate non-signing runs and preview source usage')
    actions = mapping.add_subparsers(dest='action', required=True)
    for action in ('baseline', 'measure'):
        p = actions.add_parser(action, help='explicit whole comparison run ' +
                              ('without a probe' if action == 'baseline' else 'with a disposable source probe'))
        p.add_argument('--whole', required=True, action='store_true', help='include the complete tests directory')
        p.add_argument('-n', dest='workers', type=int, required=True, help='same worker count for both runs (0 to 8)')
        p.set_defaults(lane='whole', targets=(), target=None, wait=0.0, timeout=3600.0,
                       memory_mib=resources.DEFAULT_MEMORY_MIB, jail=False, ci_layout=False)
    for action in ('compare', 'preview'):
        p = actions.add_parser(action, help='verify a retained pair' if action == 'compare' else 'preview a change')
        p.add_argument('baseline', help='uninstrumented map baseline run id')
        p.add_argument('measured', help='instrumented map measure run id')
        if action == 'preview':
            p.add_argument('--base', required=True)
            p.add_argument('--tip', required=True)
            p.add_argument('--list', dest='lists', type=Path, action='append', default=[], metavar='FILE')
            p.add_argument('--out', type=Path, required=True)
        else:
            p.add_argument('--signing', action='append', nargs=2, default=[], metavar=('RUN', 'WALL'),
                           help='ordinary signing run and independently timed full seconds or unknown, repeatable')
    p = verbs.add_parser('select', help='preview affected tests missing from supplied file lists',
                         description='Advisory only. Parse imports and source readers at two local revisions and include changed tests '
                                     'and standing files. This does not collect tests or change a run.')
    p.add_argument('--base', required=True, help='local revision before the change')
    p.add_argument('--tip', required=True, help='local revision under review')
    p.add_argument('--list', dest='lists', type=Path, action='append', default=[], metavar='FILE',
                   help='one repository-relative file or node per line, repeat for additional lists')
    p.add_argument('--out', type=Path, required=True, metavar='DIR', help='directory for the lists and summary.json')
    p.add_argument('--name', default='preview', help='label in summary.json')
    p = verbs.add_parser('check-selection', help='compare test files with one saved run\'s selectors',
                        description='Check selector coverage for files in the tested commit. See the run report for '
                                    'execution and outcome. Exit 0 for full selection, 1 for absent, missing or partial files, '
                                    'and 2 for unusable input.',
                        epilog='Example: python3 -I tests/testrun.py check-selection 20261101-120000-abcd '
                               'tests/unit/test_repository.py')
    p.add_argument('run', help='the exact saved run id')
    p.add_argument('files', nargs='+', metavar='FILE', help='repository-relative test files to check')
    p = verbs.add_parser('catalogue', help='write the duration catalogue that orders a run\'s tests, from one saved run',
                        description='Seconds per test file, from a whole run of the ordinary lane that passed with '
                                    'complete evidence. Runs start the longest known files first; files it does not '
                                    'know start before them, in collection order.')
    p.add_argument('run', help='the exact saved run id')
    p.add_argument('--output', required=True, help='where to write it (the tool\'s own: tests/testrunner/durations.json)')
    verbs.add_parser('install-order', help='put the order plugin and this tool\'s checked catalogue into this '
                                           'checkout\'s own .venv, as ci.yml does before its tests',
                     description='Run by the python of the .venv in the checkout this tool lies in, and refused by any '
                                 'other: checks tests/testrunner/durations.json beside this tool and refuses, writing '
                                 'nothing, if it cannot be read; then writes it and order_plugin.py into that venv\'s '
                                 'site-packages for pytest\'s -p qd_testrun_order, and reads both back. Nothing is '
                                 'fetched.')
    verbs.add_parser('reservations', help='list outstanding memory reservations and why each is held or releasable')
    p = verbs.add_parser('clean', help='retire a registered change or a verified unregistered worktree')
    p.add_argument('--change', required=True, help='branch name or direct work/ child name')
    p.add_argument('--unregistered', metavar='HEAD', help='remove only the unregistered worktree at this full commit')
    p.add_argument('--landed', nargs=2, metavar=('BASE', 'TIP'), help='exact landed range for a static branch')
    p.add_argument('--drop', action='store_true', help='discard the unmerged branch; needs --reason')
    p.add_argument('--reason', help='why the change is dropped')
    p.add_argument('--wait', type=float, default=0.0, help='seconds to wait for a busy slot')
    p.add_argument('--signing', action='store_true',
                   help='clean during an open landing window when QD_SEAT is named by the landing site')
    p = verbs.add_parser('keep', help='keep one run\'s scratch past its end and its change\'s clean')
    p.add_argument('run', help='the run id')
    p.add_argument('--reason', required=True, help='why it is kept')
    p = verbs.add_parser('release', help='release exactly one kept run, retaining its result and report')
    p.add_argument('run', help='the exact kept run id')
    p.add_argument('--wait', type=float, default=0.0, help='seconds to wait for a busy slot')
    p = verbs.add_parser('retire', help='retire exactly one recorded crashed run, preserving its first result')
    p.add_argument('run', help='the exact recorded run id; never a path, branch, or age filter')
    p.add_argument('--wait', type=float, default=0.0, help='seconds to wait for a busy slot')
    p = verbs.add_parser('clean-sockets', help='remove empty derived socket roots whose recorded projects are gone')
    p.add_argument('--root', action='append', type=Path, dest='roots',
                   help='an exact socket root (repeat for an explicit list); omit to inspect derived names only')
    p.add_argument('--expect-project', action='append', type=Path, dest='projects',
                   help='expected recorded project for each explicit --root, in the same order')
    return top


def main(argv: list[str] | None, runner_files: list[Path]) -> int:
    args = parser().parse_args(argv)
    try:
        if args.verb == 'clean-sockets':
            result = socket_roots.sweep(args.roots, expected_projects=args.projects)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 2 if any(entry['reason'] != 'project-present' for entry in result['kept']) else 0
        if args.verb == 'run':
            if args.quiet_machine and not {'--whole', '--quiet-machine'}.issubset(sys.argv[1:] if argv is None else argv):
                raise Refused('spell out --whole --quiet-machine for a reserved trial')
            if args.ci_ordered:
                raise Refused(RETIRED_CI_ORDERED)
            if args.jail and args.ci_layout:
                raise Refused('choose either --jail or --ci-layout. Jailed runs lack the markers needed to verify the CI layout')
            if not math.isfinite(args.timeout) or args.timeout <= 0:
                raise Refused('--timeout must be finite and greater than zero')
            if args.case_timing_over is not None:
                if not args.case_timing:
                    raise Refused('--case-timing-over requires --case-timing')
                if not math.isfinite(args.case_timing_over) or args.case_timing_over < 0:
                    raise Refused('--case-timing-over must be finite and nonnegative')
            args.builder_site = None if args.builder_checks is None else builder_checks.site(args.builder_checks)
            return run.Runner(args, runner_files).main()
        if args.verb == 'catalogue':
            return schedule.write(args.run, args.output)
        if args.verb == 'install-order':
            return schedule.install_here()
        if args.verb == 'map':
            from . import source_map_review

            return source_map_review.command(args, runner_files)
        if args.verb == 'select':
            from . import selection_preview

            return selection_preview.preview(args)
        if args.verb == 'check-selection':
            return selection_check.check(args.run, args.files)
        if args.verb == 'reservations':
            root = Root(gitops.resolve(Path.cwd()).project, create=False)
            try:
                clean.reservations(root)
            finally:
                root.close()
            return 0
        if args.verb == 'clean':
            return clean.clean(args)
        if args.verb in ('retire', 'release'):
            if not math.isfinite(args.wait) or args.wait < 0:
                raise Refused('--wait must be finite and nonnegative')
            return clean.release(args) if args.verb == 'release' else clean.retire(args)
        return clean.keep(args)
    except Refused as refused:
        print(f'testrun: refused: {refused}', file=sys.stderr)
        return 2

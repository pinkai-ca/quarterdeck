"""Replay screened hand work on disposable local seats and export blind results."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit
import venv

SOURCE = Path(__file__).resolve().parents[1] / 'src'
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(SOURCE))

from quarterdeck import disposable_lease, pool_fence, post, scratch_teardown, seat, service, ship  # noqa: E402
from quarterdeck.check import interruptible  # noqa: E402
from quarterdeck.drill import wait_for  # noqa: E402
from quarterdeck.tmux import Tmux, TmuxError  # noqa: E402

PROGRAMS = {'pi', 'opencode'}
KINDS = {'test', 'search', 'inventory', 'log-triage', 'fixture', 'exact-edit', 'second-look', 'command-output'}
FILE_LIMIT = 8 * 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SHA256 = re.compile(r'[0-9a-f]{64}')
CASES = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')


def read_file(root: Path, name: str) -> bytes:
    """Read a bounded ordinary file beneath root, including ordinary parent directories."""
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError('evaluation paths must be relative to the case')
    with ExitStack() as stack:
        directory = os.open(root, DIRECTORY)
        stack.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, DIRECTORY, dir_fd=directory)
            stack.callback(os.close, directory)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=directory), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > FILE_LIMIT:
                raise ValueError('evaluation file is not a bounded, ordinary file')
            data = stream.read(FILE_LIMIT + 1)
            if len(data) > FILE_LIMIT:
                raise ValueError('evaluation file exceeds its byte limit')
            return data


def read_json(path: Path):
    return json.loads(read_file(path.parent, path.name))


def write_json(path: Path, data) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


@dataclass(frozen=True)
class WorkspaceRewrite:
    source: str | None
    target: Path

    def bytes(self, value: bytes) -> bytes:
        if self.source is None:
            return value
        path = re.escape(self.source.encode('utf-8'))
        # Match the root as a whole path or followed by a slash, never a sibling whose name starts the same way.
        pattern = rb'(?<![A-Za-z0-9_./-])' + path + rb'(?![A-Za-z0-9_.-])'
        return re.sub(pattern, lambda _: os.fsencode(self.target), value)

    def text(self, value: str) -> str:
        return self.bytes(value.encode('utf-8')).decode('utf-8')


@dataclass(frozen=True)
class Checker:
    report: str | None
    files: dict[str, bytes]

    def check(self, report: str | None, workspace: Path, rewrite: WorkspaceRewrite | None = None) -> dict:
        rewrite = rewrite or WorkspaceRewrite(None, workspace)
        checks = {'closing report': report is not None}
        if self.report is not None:
            checks['exact report'] = report == rewrite.text(self.report)
        for name, expected in self.files.items():
            try:
                actual = read_file(workspace, name)
            except (OSError, ValueError):
                actual = None
            checks[f'file {name}'] = actual == rewrite.bytes(expected)
        return dict(passed=all(checks.values()), checks=checks)


def checked_files(directory: Path, name: str, folder: str, files: dict[str, str]) -> dict[str, bytes]:
    result = {}
    for path, digest in files.items():
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError('file expectations must be lowercase SHA-256 digests')
        data = read_file(directory, f'{name}/{folder}/{path}')
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'{folder} digest mismatch for {name}')
        result[path] = data
    return result


@dataclass(frozen=True)
class Case:
    name: str
    program: str
    kind: str
    order: str
    subject: str | None
    inputs: dict[str, bytes]
    checker: Checker
    source_workspace: str | None
    launch: dict[str, str | bool]

    @classmethod
    def load(cls, directory: Path, name: str) -> Case:
        if not CASES.fullmatch(name):
            raise ValueError('invalid evaluation case name')
        manifest = json.loads(read_file(directory, f'{name}/case.json'))
        program, kind = manifest['program'], manifest['kind']
        if program not in PROGRAMS or kind not in KINDS:
            raise ValueError('unsupported evaluation program or case kind')
        launch = manifest.get('launch', {})
        if not isinstance(launch, dict) or (launch and not (
            (program == 'pi' and launch == {'effort': 'medium'})
            or (program == 'opencode' and launch.keys() == {'enable_thinking'}
                and launch['enable_thinking'] is True)
        )):
            raise ValueError('case launch must be empty, pi effort medium, or OpenCode thinking enabled')
        order = read_file(directory, f'{name}/order.txt').decode('utf-8')
        if not order.strip():
            raise ValueError('case order is empty')
        fixtures = checked_files(directory, name, 'inputs', manifest.get('inputs', {}))
        checker = manifest['checker']
        subject = manifest.get('subject')
        if subject is not None and not isinstance(subject, str):
            raise ValueError('case subject must be text')
        source = manifest.get('source_workspace')
        if source is not None and (not isinstance(source, str) or not Path(source).is_absolute()
                                   or source != os.path.normpath(source) or len(Path(source).parts) < 3):
            raise ValueError('source workspace must be one canonical absolute folder')
        report = checker.get('report')
        expected = checked_files(directory, name, 'expected', checker.get('files', {}))
        if report is not None and not isinstance(report, str) or report is None and not expected:
            raise ValueError('case requires an exact report or expected file')
        return cls(name, program, kind, order, subject, fixtures,
                   Checker(report, expected), source, launch)

    def stage(self, workspace: Path) -> WorkspaceRewrite:
        rewrite = WorkspaceRewrite(self.source_workspace, workspace)
        workspace.mkdir(mode=0o700, parents=True)
        for name, data in self.inputs.items():
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(rewrite.bytes(data))
        return rewrite


@dataclass(frozen=True)
class LocalEndpoint:
    name: str
    url: str
    model: str

    def __post_init__(self):
        url = urlsplit(self.url)
        if (not ship.valid_name(self.name) or url.scheme != 'http'
                or url.hostname not in ('127.0.0.1', '::1') or not url.port
                or url.username is not None or url.password is not None or url.query or url.fragment):
            raise ValueError('endpoint must name an unkeyed loopback HTTP server with a port')
        if not self.model or any(character.isspace() or not character.isprintable() for character in self.model):
            raise ValueError('select one nonempty model identifier')


def declaration(name: str, case: Case, endpoint: LocalEndpoint) -> str:
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    text = f"""[ship]
name = {quote(name)}
code = "checkout"
operator = "operator"
workspace = "work/hand"

[pools.{quote(endpoint.name)}]
provider = "local"
endpoint = {quote(endpoint.url)}

[sessions.crew]
title = "Hand evaluation"

[seats.hand]
session = "crew"
role = "hand"
harness = {quote(case.program)}
pool = {quote(endpoint.name)}
model = {quote(endpoint.model)}
cwd = "work/hand"
sandbox = true
"""
    if 'effort' in case.launch:
        text += f"effort = {quote(case.launch['effort'])}\n"
    if 'enable_thinking' in case.launch:
        text += (f"settings.provider.{quote(endpoint.name)}.models.{quote(endpoint.model)}."
                 "options.chat_template_kwargs.enable_thinking = true\n")
    # Each case has its own fresh seat. There is no next order on this ship.
    return text


@dataclass
class Outcome:
    status: str = 'incomplete'
    report: str | None = None
    delivered: bool = False
    turns: int | None = None
    program_version: str | None = None
    elapsed_seconds: float = 0.0
    verdict: dict | None = None
    cleanup: str = 'pending'
    retained: str | None = None
    error: str | None = None
    workspace_rewrite: dict[str, str] | None = None


def observe(hand: seat.Seat, store: post.Store, order: post.Message,
            timeout: float, max_turns: int, result: Outcome) -> None:
    attempts = post.Attempts(hand.ship.runtime)

    def read() -> bool:
        if not result.delivered:
            result.delivered = any(attempt.accepted and attempt.seat == hand.name
                                   for attempt in attempts.for_message(order.id))
        report = store.closing_report(order)
        if report is not None:
            result.report = report.body
        record = hand.record()
        state = hand.harness.state(record) if record is not None else None
        if state is not None:
            result.turns = state.turns
        idle = state is not None and state.turn_open is False and state.queue_error is None and not state.queued
        if report is not None and result.delivered and idle and result.turns:
            result.status = 'reported'
        elif report is None and result.turns is not None and result.turns >= max_turns:
            result.status = 'turn-limit'
        elif report is None and any(reply.kind == 'question' and reply.sender == hand.name
                                    for reply in store.replies(order)):
            result.status = 'question'
        elif not hand.is_up:
            result.status = 'seat-ended'
        elif not service.alive(hand.ship.runtime):
            result.status = 'service-ended'
        return result.status != 'incomplete'

    if not wait_for(read, timeout):
        result.status = 'timed-out' if result.turns else 'stalled'


class CheckoutEnvironment(venv.EnvBuilder):
    """Make the checkout importable to both qd and its isolated Python children."""

    def post_setup(self, context):
        self.python = Path(context.env_exec_cmd)
        (Path(context.lib_path) / 'quarterdeck-checkout.pth').write_text(f'{SOURCE}\n', encoding='utf-8')


@contextmanager
def client(folder: Path, socket: str):
    """Use a disposable qd launcher for the same checkout as the runner."""
    environment_builder = CheckoutEnvironment(symlinks=True, with_pip=False)
    environment_builder.create(folder / 'commands')
    python = environment_builder.python
    launcher = python.with_name('qd')
    launcher.write_text(f'#!{python} -I\nimport sys\n'
                        'sys.dont_write_bytecode = True\n'
                        'from quarterdeck import console_main\nsys.exit(console_main())\n', encoding='utf-8')
    launcher.chmod(0o700)
    environment = {'QD_SHIP': str(folder), 'QD_TMUX_SOCKET': socket, 'QD_SEAT': None}
    earlier = {name: os.environ.get(name) for name in environment}
    executable = sys.executable
    try:
        for name, value in environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        # qd_bin takes the command beside the interpreter. This also binds child launchers to this copy.
        sys.executable = str(python)
        yield launcher
    finally:
        sys.executable = executable
        for name, value in earlier.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def run_case(case: Case, endpoint: LocalEndpoint, timeout: float, max_turns: int,
             result: Outcome) -> None:
    root = Path(tempfile.mkdtemp(prefix='qd-hand-eval-', dir='/tmp'))
    vm = None
    server = None
    started = time.monotonic()
    try:
        folder = root / 'evaluation'
        workspace = folder / 'work' / 'hand'
        rewrite = case.stage(workspace)
        if rewrite.source is not None:
            result.workspace_rewrite = {'source': rewrite.source, 'target': str(workspace)}
        (folder / 'ship.toml').write_text(declaration(root.name, case, endpoint), encoding='utf-8')
        server = Tmux.private(root, use_environment=False)
        pool_fence.mark(root, life=max(1800, int(timeout) + 300))
        pool_fence.stage_copy(root, folder, folder, socket=server.socket)
        vm = ship.load(folder)
        store = post.Store(vm.runtime)
        subject = rewrite.text(case.subject) if case.subject is not None else None
        with client(folder, server.socket) as launcher:
            seat.bring_up(vm, server)
            disposable_lease.require_armed(vm, 'hand evaluation')
            service.start(vm, qd=launcher)
            hand, = seat.seats(vm, server)
            launched = hand.launched()
            if launched is None or not hand.is_up:
                raise ship.ShipError('the disposable hand did not start')
            result.program_version = launched.version
            # Match an order delivered by post to a running hand. An order already in the store
            # would become the hand's first input on its native launch command.
            order = store.new('order', vm.operator, hand.name, rewrite.text(case.order), subject=subject)
            observe(hand, store, order, timeout, max_turns, result)
            result.verdict = case.checker.check(result.report if result.status == 'reported' else None,
                                                workspace, rewrite)
    except (OSError, ValueError, ship.ShipError, TmuxError) as error:
        result.status = 'error'
        result.error = str(error)
    finally:
        result.elapsed_seconds = round(time.monotonic() - started, 3)
        finish(root, vm, server, result)


def finish(root: Path, vm: ship.Ship | None, server: Tmux | None, result: Outcome) -> None:
    """Retain the disposable root if any owned teardown step cannot be proved."""
    errors = []
    if vm is not None and server is not None:
        for action, args in ((service.stop, (vm.runtime,)), (seat.bring_down, (vm, server))):
            try:
                action(*args)
            except (OSError, ValueError, ship.ShipError, TmuxError) as error:
                errors.append(str(error))
    if server is not None and not server.close():
        errors.append(server.held or 'the private server exit could not be proved')
    if not errors:
        _, retained = scratch_teardown.remove(root)
        if retained:
            errors.append(retained)
    if errors:
        result.cleanup = 'held'
        result.retained = str(root)
        result.error = '\n'.join(filter(None, (result.error, *errors)))
    else:
        result.cleanup = 'removed'


def run(directory: Path, names: list[str], endpoint: LocalEndpoint, output: Path,
        timeout: float, max_turns: int) -> int:
    cases = [Case.load(directory, name) for name in names]
    if len(names) != len(set(names)):
        raise ValueError('select each case at most once per run')
    output.mkdir(mode=0o700)
    write_json(output / 'run.json', dict(endpoint=endpoint.name, url=endpoint.url, model=endpoint.model,
                                         cases=names, timeout_seconds=timeout, max_turns=max_turns,
                                         case_launch={case.name: case.launch for case in cases}))
    passed = True
    for case in cases:
        result = Outcome()
        try:
            with interruptible():
                run_case(case, endpoint, timeout, max_turns, result)
        except KeyboardInterrupt:
            result.status = 'interrupted'
            raise
        finally:
            write_json(output / f'{case.name}.json', asdict(result))
        print(f'{case.name}: {result.status}, cleanup {result.cleanup}', flush=True)
        if result.cleanup != 'removed':
            return 1
        passed &= result.verdict is not None and result.verdict['passed']
    return 0 if passed else 1


def redact_identifiers(value, pattern):
    if isinstance(value, str):
        return pattern.sub('[redacted]', value)
    if isinstance(value, dict):
        return {redact_identifiers(key, pattern): redact_identifiers(item, pattern) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_identifiers(item, pattern) for item in value]
    return value


def export(directory: Path, runs: list[Path], destination: Path, private_key: Path) -> None:
    dest, key = destination.resolve(), private_key.resolve()
    if key.is_relative_to(dest) or dest.is_relative_to(key):
        raise ValueError('keep the private label key outside the judge directory')
    if destination.exists() or private_key.exists() or private_key.is_symlink():
        raise ValueError('choose new judge and key destinations')
    metadata = [read_json(path / 'run.json') for path in runs]
    obscured = {value for info in metadata for field in ('model', 'endpoint', 'url') if (value := info[field])}
    redact = re.compile('|'.join(re.escape(value) for value in sorted(obscured, key=len, reverse=True)), re.I)
    randomly = secrets.SystemRandom()
    indices = list(range(len(runs)))
    randomly.shuffle(indices)
    rows, labels = [], {}
    for number, index in enumerate(indices, 1):
        path, info = runs[index], metadata[index]
        label = f'Run {number}'
        labels[label] = {**info, 'run': str(path.resolve())}
        for name in info['cases']:
            case = Case.load(directory, name)
            outcome = read_json(path / f'{case.name}.json')
            row = dict(label=label, case=case.name, program=case.program, kind=case.kind, order=case.order,
                       status=outcome['status'], report=outcome['report'], verdict=outcome['verdict'],
                       turns=outcome['turns'], elapsed_seconds=outcome['elapsed_seconds'],
                       delivered=outcome['delivered'], cleanup=outcome['cleanup'])
            rows.append(row)
    randomly.shuffle(rows)
    # Scrub configured identifiers even when a response repeats them in its own text.
    blinded = redact_identifiers(rows, redact) if obscured else rows
    destination.mkdir(mode=0o700)
    try:
        write_json(destination / 'results.json', blinded)
        write_json(private_key, labels)
    except BaseException:
        shutil.rmtree(destination)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    replay = commands.add_parser('run', help='run screened cases sequentially on a local model')
    replay.add_argument('--cases', type=Path, required=True)
    replay.add_argument('--case', action='append', required=True)
    replay.add_argument('--endpoints', type=Path, required=True, help='JSON mapping endpoint names to loopback URLs')
    replay.add_argument('--endpoint', required=True)
    replay.add_argument('--model', required=True)
    replay.add_argument('--output', type=Path, required=True)
    replay.add_argument('--timeout', type=float, default=300)
    replay.add_argument('--max-turns', type=int, default=8)
    judge = commands.add_parser('export', help='produce shuffled judge results and a separate private label key')
    judge.add_argument('--cases', type=Path, required=True)
    judge.add_argument('--run', type=Path, action='append', required=True)
    judge.add_argument('--judge', type=Path, required=True)
    judge.add_argument('--key', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'export':
            export(args.cases, args.run, args.judge, args.key)
            return 0
        if not isfinite(args.timeout) or not 0 < args.timeout <= 3600 or args.max_turns < 1:
            raise ValueError('require a timeout between 0 and 3600 seconds and a positive turn bound')
        endpoint = LocalEndpoint(args.endpoint, read_json(args.endpoints)[args.endpoint], args.model)
        return run(args.cases, args.case, endpoint, args.output, args.timeout, args.max_turns)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f'hand evaluation: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

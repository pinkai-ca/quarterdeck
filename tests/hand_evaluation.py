"""Replay screened hand work on disposable local seats and export blind results."""

from __future__ import annotations

import argparse
from collections import Counter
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
import subprocess
import sys
import tempfile
import time
import tomllib
from urllib.parse import urlsplit
import venv

SOURCE = Path(__file__).resolve().parents[1] / 'src'
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(SOURCE))
    sys.path.insert(0, str(SOURCE.parent))

from quarterdeck import disposable_lease, pool_fence, post, sandbox, scratch_teardown, seat, service, ship  # noqa: E402
from quarterdeck.check import interruptible  # noqa: E402
from quarterdeck.drill import wait_for  # noqa: E402
from quarterdeck.harness.pi import THINKING_LEVELS  # noqa: E402
from quarterdeck.tmux import Tmux, TmuxError  # noqa: E402
from tests.hand_evaluation_scores import report_work  # noqa: E402

PROGRAMS = {'pi', 'opencode'}
KINDS = {'test', 'search', 'inventory', 'log-triage', 'fixture', 'exact-edit', 'second-look', 'command-output'}
FILE_LIMIT = 8 * 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SHA256 = re.compile(r'[0-9a-f]{64}')
COMMIT = re.compile(r'[0-9a-f]{40}')
CASES = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
# The crew's normal width with the same paste headroom as the daily private checks.
EVALUATION_PANE_SIZE = f"{seat.CREW_DEFAULT_SIZE.split('x', 1)[0]}x50"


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
        # A period before a text boundary can end a sentence. A period inside a sibling name still belongs to it.
        boundary = rb"""(?:(?![A-Za-z0-9_.-])|(?=\.(?:[\s,;:)\]}"']|\Z)))"""
        pattern = rb'(?<![A-Za-z0-9_./-])' + path + boundary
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
class HandSource:
    commit: str
    hand: str
    pool: str

    def __post_init__(self):
        if not isinstance(self.commit, str) or not COMMIT.fullmatch(self.commit):
            raise ValueError('hand declaration needs a full Git commit ID')
        if any(not isinstance(name, str) or not CASES.fullmatch(name) for name in (self.hand, self.pool)):
            raise ValueError('hand declaration needs a named hand and local pool')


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
    historical_source: HandSource | None
    historical_model: str | None

    @classmethod
    def load(cls, directory: Path, name: str) -> Case:
        if not CASES.fullmatch(name):
            raise ValueError('invalid evaluation case name')
        manifest = json.loads(read_file(directory, f'{name}/case.json'))
        program, kind = manifest['program'], manifest['kind']
        if program not in PROGRAMS or kind not in KINDS:
            raise ValueError('unsupported evaluation program or case kind')
        provenance = manifest.get('provenance', {})
        historical = None
        model = None
        if 'launch_declaration' in provenance:
            reference = provenance['launch_declaration']
            model = provenance['model']
            if reference['path'] != 'ship.toml' or not isinstance(model, str) or not model:
                raise ValueError('historical case needs a pinned ship.toml and a model')
            historical = HandSource(reference['commit'], provenance['hand'], reference['declared_pool'])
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
        # Older manifests carry a hand-entered launch table. The declaration is the source of settings.
        return cls(name, program, kind, order, subject, fixtures,
                   Checker(report, expected), source, historical, model)

    def stage(self, workspace: Path) -> WorkspaceRewrite:
        rewrite = WorkspaceRewrite(self.source_workspace, workspace)
        workspace.mkdir(mode=0o700, parents=True)
        for name, data in self.inputs.items():
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(rewrite.bytes(data))
        return rewrite


def score(case: Case, outcome: dict) -> dict[str, dict]:
    """Score the evidence identically before or after the workspace is removed."""
    report = outcome['report'] if outcome['status'] == 'reported' else None
    expected = case.checker.report
    basis = 'exact-report' if expected is not None else 'closing-report'
    if report is not None and expected is not None and case.source_workspace:
        rewrite_data = outcome.get('workspace_rewrite') or {}
        target = rewrite_data.get('target')
        if (rewrite_data.get('source') == case.source_workspace
                and isinstance(target, str) and Path(target).is_absolute()):
            expected = WorkspaceRewrite(case.source_workspace, Path(target)).text(expected)
        elif WorkspaceRewrite(case.source_workspace, Path('/')).text(expected) != expected:
            expected = None
    if expected is None and basis == 'exact-report' and report is not None:
        form = dict(status='unresolved', basis=basis, reason='workspace rewrite was not recorded')
    else:
        matched = report is not None and (expected is None or report == expected)
        form = dict(status='pass' if matched else 'fail', basis=basis)

    if case.checker.files:
        checks = (outcome.get('verdict') or {}).get('checks') or {}
        files = [checks.get(f'file {name}') for name in case.checker.files]
        work = dict(basis='file-bytes')
        if any(check is False for check in files):
            work.update(status='fail', reason='one or more expected files did not match')
        elif all(check is True for check in files):
            work.update(status='pass')
        else:
            work.update(status='unresolved', reason='one or more expected file checks were not recorded')
    elif report is None:
        work = dict(status='fail', basis='closing-report', reason='no completed closing report')
    elif form['status'] == 'unresolved':
        work = dict(status='unresolved', basis='closing-report', reason=form['reason'])
    elif form['status'] == 'pass':
        work = dict(status='pass', basis='closing-report')
    else:
        work = report_work(case.kind, expected, report)
    return dict(work=work, form=form)


@dataclass(frozen=True)
class LocalEndpoint:
    name: str
    url: str
    model: str

    def __post_init__(self):
        try:
            url = urlsplit(self.url)
            port = url.port
        except ValueError:
            raise ValueError('endpoint must name an unkeyed loopback HTTP server with a port') from None
        if (not ship.valid_name(self.name) or url.scheme != 'http'
                or url.hostname not in ('127.0.0.1', '::1') or not port
                or url.username is not None or url.password is not None or url.query or url.fragment):
            raise ValueError('endpoint must name an unkeyed loopback HTTP server with a port')
        if not self.model or any(character.isspace() or not character.isprintable() for character in self.model):
            raise ValueError('select one nonempty model identifier')


@dataclass(frozen=True)
class HandProfile:
    source: HandSource
    declared: dict

    def receipt(self, endpoint: LocalEndpoint) -> dict:
        return dict(source={'path': 'ship.toml', **asdict(self.source)}, declared=self.declared, applied=None,
                    adaptations=dict(seat='hand', sender='operator', session='crew', role='hand',
                                     endpoint=endpoint.url, pool=endpoint.name, workspace='work/hand',
                                     sandbox=True, remote_control=False, fresh='one new seat per case',
                                     delivery='ordinary post after empty launch'))


def read_hand_profile(repo: Path, source: HandSource, program: str, model: str) -> HandProfile:
    """Project only the selected hand and route from the committed declaration."""
    git = ['git', '--no-replace-objects', '-C', str(repo)]
    try:
        commit = subprocess.check_output([*git, 'rev-parse', '--verify', f'{source.commit}^{{commit}}'],
                                         stderr=subprocess.DEVNULL, timeout=10).decode().strip()
        if commit != source.commit:
            raise ValueError
        raw = subprocess.check_output([*git, 'cat-file', 'blob', f'{commit}:ship.toml'],
                                      stderr=subprocess.DEVNULL, timeout=10)
        declaration = tomllib.loads(raw.decode('utf-8'))
        hand = declaration['seats'][source.hand]
        pool = declaration['pools'][source.pool]
        session = declaration['sessions'][hand['session']]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError('cannot read the named hand and pool at the pinned ship declaration') from None

    routes = hand.get('pool', [])
    routes = routes if isinstance(routes, list) else [routes]
    selected = [route for route in routes if (route.get('pool') if isinstance(route, dict) else route) == source.pool]
    if len(selected) != 1 or hand.get('role', source.hand) != 'hand' or session.get('human', False):
        raise ValueError('source must name a declared non-human hand with one selected pool')
    choice = selected[0] if isinstance(selected[0], dict) else hand
    if choice.get('harness') != program or choice.get('model') != model:
        raise ValueError('declared hand harness and model must match the requested case and model')
    if pool.get('provider') != 'local' or 'api_key' in pool:
        raise ValueError('declared hand must use an unkeyed local pool')
    url = pool.get('endpoint')
    if not isinstance(url, str):
        raise ValueError('declared local pool needs a loopback endpoint')
    LocalEndpoint(source.pool, url, model)
    if urlsplit(url).path not in ('', '/', '/v1', '/v1/'):
        raise ValueError('declared local pool needs a plain OpenAI-compatible endpoint URL')
    limits = {key: pool.get(key) for key in ('context', 'output')}
    if any(value is not None and (type(value) is not int or value <= 0) for value in limits.values()):
        raise ValueError('declared context and output limits must be positive integers')
    if all(limits.values()) and limits['output'] >= limits['context']:
        raise ValueError('declared output limit must be smaller than context')

    effort = choice.get('effort')
    model_mode, effort_mode = choice.get('model_mode'), choice.get('effort_mode')
    if (model_mode not in (None, 'named') or effort_mode not in (None, 'named', 'program-default')
            or (effort is not None and (program != 'pi' or effort not in THINKING_LEVELS))
            or (effort_mode == 'named' and effort is None)
            or (effort_mode == 'program-default' and effort is not None)):
        raise ValueError('unsupported declared model or effort selection for evaluation')
    thinking = declared_thinking(choice.get('settings', {}), program, source.pool, model)
    fresh = hand.get('fresh')
    if fresh not in (None, 'after-order'):
        raise ValueError('unsupported declared hand freshness policy')
    launch = {key: hand.get(key, default) for key, default in
              (('sandbox', None), ('up', True), ('remote_control', False))}
    if any(value is not None and type(value) is not bool for value in launch.values()):
        raise ValueError('invalid declared hand launch flags')
    return HandProfile(source, dict(harness=program, model=model, model_mode=model_mode, effort=effort,
                                    effort_mode=effort_mode, enable_thinking=thinking, endpoint=url,
                                    provider='local', fresh=fresh, **limits, **launch))


def declared_thinking(settings: dict, program: str, pool: str, model: str) -> bool | None:
    if isinstance(settings, dict) and not settings:
        return None
    try:
        if program != 'opencode' or settings.keys() != {'provider'}:
            raise ValueError
        provider = settings['provider'].get(pool, {})
        models = provider.get('models', {})
        selected = models.get(model, {})
        if provider.keys() - {'models'} or selected.keys() - {'options'}:
            raise ValueError
        options = selected.get('options', {})
        template = options.get('chat_template_kwargs', {})
        if options.keys() - {'chat_template_kwargs'} or template.keys() - {'enable_thinking'}:
            raise ValueError
        thinking = template.get('enable_thinking')
        if thinking is not None and type(thinking) is not bool:
            raise ValueError
        return thinking
    except (AttributeError, TypeError, ValueError):
        raise ValueError('selected hand has unsupported model options for evaluation') from None


def case_profile(case: Case, endpoint: LocalEndpoint, repo: Path, commit: str | None,
                 hands: dict[str, str]) -> HandProfile:
    if case.historical_source is not None and case.historical_model == endpoint.model:
        source = case.historical_source
    else:
        hand = hands.get(case.program)
        if not commit or not hand:
            raise ValueError('select a pinned declaration and a named hand for this program and model')
        source = HandSource(commit, hand, endpoint.name)
    return read_hand_profile(repo, source, case.program, endpoint.model)


def declaration(name: str, profile: HandProfile, endpoint: LocalEndpoint) -> str:
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    settings = profile.declared
    limits = ''.join(f'{key} = {settings[key]}\n' for key in ('context', 'output') if settings[key] is not None)
    text = f"""[ship]
name = {quote(name)}
code = "checkout"
operator = "operator"
workspace = "work/hand"

[pools.{quote(endpoint.name)}]
provider = "local"
endpoint = {quote(endpoint.url)}
{limits}
[sessions.crew]
title = "Hand evaluation"

[seats.hand]
session = "crew"
role = "hand"
harness = {quote(settings['harness'])}
pool = {quote(endpoint.name)}
model = {quote(endpoint.model)}
cwd = "work/hand"
sandbox = true
"""
    for key in ('model_mode', 'effort', 'effort_mode'):
        if settings[key] is not None:
            text += f'{key} = {quote(settings[key])}\n'
    if settings['enable_thinking'] is not None:
        text += (f"settings.provider.{quote(endpoint.name)}.models.{quote(endpoint.model)}."
                 f"options.chat_template_kwargs.enable_thinking = {quote(settings['enable_thinking'])}\n")
    # Each case has its own fresh seat. There is no next order on this ship.
    return text


def applied_profile(hand: seat.Seat, launched: seat.Launched, profile: HandProfile,
                    endpoint: LocalEndpoint) -> dict:
    """Verify the selected native launch and report only the options it actually got."""
    settings = profile.declared
    program = settings['harness']
    argv = sandbox.program_argv(launched.argv)
    spec = hand.ship.seat(hand.name)
    applied = dict(harness=program, model=endpoint.model, pool=endpoint.name,
                   endpoint=endpoint.url.rstrip('/'), model_mode=spec.model_mode, effort_mode=spec.effort_mode,
                   effort=None, enable_thinking=None)
    try:
        native_model = endpoint.model if program == 'pi' else f'{endpoint.name}/{endpoint.model}'
        if (launched.pool != endpoint.name or launched.resume is not None or launched.harness != program
                or argv.count('--model') != 1 or argv[argv.index('--model') + 1] != native_model
                or spec.model_mode != settings['model_mode'] or spec.effort_mode != settings['effort_mode']):
            raise ValueError
        if program == 'pi':
            config = read_json(hand.home / 'agent/models.json')
            provider = config['providers'][endpoint.name]
            model, = (item for item in provider['models'] if item['id'] == endpoint.model)
            effort = argv[argv.index('--thinking') + 1] if '--thinking' in argv else None
            if (argv.count('--thinking') > 1 or effort != settings['effort']
                    or argv[argv.index('--provider') + 1] != endpoint.name
                    or provider['baseUrl'] != applied['endpoint']):
                raise ValueError
            reasoning = model.get('reasoning')
            thinking_format = model.get('compat', {}).get('thinkingFormat')
            if (reasoning is not None and type(reasoning) is not bool
                    or thinking_format not in (None, 'qwen-chat-template')):
                raise ValueError
            applied.update(effort=effort, reasoning=reasoning, thinking_format=thinking_format,
                           context=model['contextWindow'], output=model['maxTokens'])
        else:
            config = read_json(hand.home / 'config/opencode/opencode.json')
            provider = config['provider'][endpoint.name]
            model = provider['models'][endpoint.model]
            thinking = model.get('options', {}).get('chat_template_kwargs', {}).get('enable_thinking')
            if (thinking is not settings['enable_thinking'] or '--prompt' in argv
                    or provider['options']['baseURL'] != applied['endpoint']):
                raise ValueError
            applied.update(enable_thinking=thinking, **{key: model['limit'][key] for key in ('context', 'output')})
        if any(type(applied[key]) is not int or applied[key] <= 0 or
               (settings[key] is not None and applied[key] != settings[key]) for key in ('context', 'output')):
            raise ValueError
    except (OSError, KeyError, IndexError, AttributeError, TypeError, ValueError):
        raise ValueError('disposable adapter launch does not prove the declared hand profile') from None
    return applied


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
    profile: dict | None = None
    pane_geometry: dict | None = None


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


class EvaluationTmux(Tmux):
    """Set the session's size through Seat's normal window creation path."""

    def new_session(self, name, env=None, *, default_size=EVALUATION_PANE_SIZE):
        return super().new_session(name, env=env, default_size=default_size)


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


def run_case(case: Case, profile: HandProfile, endpoint: LocalEndpoint, timeout: float, max_turns: int,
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
        (folder / 'ship.toml').write_text(declaration(root.name, profile, endpoint), encoding='utf-8')
        server = EvaluationTmux.private(root, use_environment=False)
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
            pane = hand.pane()
            result.pane_geometry = dict(requested=EVALUATION_PANE_SIZE,
                                        width=None if pane is None else pane.width,
                                        height=None if pane is None else pane.height)
            result.profile['applied'] = applied_profile(hand, launched, profile, endpoint)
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


def run(directory: Path, names: list[str], endpoint: LocalEndpoint, output: Path, timeout: float,
        max_turns: int, repo: Path, commit: str | None, hands: dict[str, str]) -> int:
    cases = [Case.load(directory, name) for name in names]
    if len(names) != len(set(names)):
        raise ValueError('select each case at most once per run')
    profiles = [case_profile(case, endpoint, repo, commit, hands) for case in cases]
    output.mkdir(mode=0o700)
    case_launch = {case.name: {key: profile.declared[key] for key in ('effort', 'enable_thinking')
                               if profile.declared[key] is not None}
                   for case, profile in zip(cases, profiles)}
    write_json(output / 'run.json', dict(endpoint=endpoint.name, url=endpoint.url, model=endpoint.model,
                                         cases=names, timeout_seconds=timeout, max_turns=max_turns,
                                         case_launch=case_launch))
    passed = True
    for case, profile in zip(cases, profiles):
        result = Outcome(profile=profile.receipt(endpoint))
        try:
            with interruptible():
                run_case(case, profile, endpoint, timeout, max_turns, result)
        except KeyboardInterrupt:
            result.status = 'interrupted'
            raise
        finally:
            outcome = asdict(result)
            write_json(output / f'{case.name}.json', dict(outcome, scores=score(case, outcome)))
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
                       scores=score(case, outcome),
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


def score_counts(rows: list[dict], field: str) -> dict:
    counts = {}
    for name in sorted({row[field] for row in rows}):
        group = [row for row in rows if row[field] == name]
        counts[name] = dict(total=len(group))
        for dimension in ('work', 'form'):
            states = Counter(row['scores'][dimension]['status'] for row in group)
            counts[name][dimension] = {state: states[state] for state in ('pass', 'fail', 'unresolved')}
    return counts


def rescore(directory: Path, runs: list[Path], cohort: str, output: Path) -> None:
    """Read saved evidence and write a new private score sheet for one cohort."""
    if len({path.resolve() for path in runs}) != len(runs):
        raise ValueError('select each receipt directory at most once per cohort')
    rows = []
    for path in runs:
        metadata = read_json(path / 'run.json')
        names = metadata['cases']
        if len(names) != len(set(names)):
            raise ValueError(f'receipt lists a case more than once: {path}')
        for name in names:
            case = Case.load(directory, name)
            receipt = path / f'{case.name}.json'
            raw = read_file(receipt.parent, receipt.name)
            outcome = json.loads(raw)
            rows.append(dict(
                case=case.name, program=case.program, kind=case.kind, status=outcome['status'],
                program_version=outcome.get('program_version'), cleanup=outcome['cleanup'],
                receipt=str(receipt.resolve()), receipt_sha256=hashlib.sha256(raw).hexdigest(),
                profile=outcome.get('profile'), case_launch=metadata.get('case_launch', {}).get(case.name),
                model=metadata['model'], endpoint=metadata['endpoint'],
                historical_source=asdict(case.historical_source) if case.historical_source else None,
                scores=score(case, outcome),
            ))
    write_json(output, dict(
        cohort=cohort, total=len(rows), by_case=score_counts(rows, 'case'),
        by_program=score_counts(rows, 'program'), receipts=rows,
        evidence=dict(work='Exact file checks or a parsed closing report. The report does not independently '
                           'verify command execution.',
                      form='Exact closing report body with the recorded workspace rewrite.'),
    ))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    replay = commands.add_parser('run', help='run screened cases sequentially on a local model')
    replay.add_argument('--cases', type=Path, required=True)
    replay.add_argument('--case', action='append', required=True)
    replay.add_argument('--endpoints', type=Path, required=True, help='JSON mapping endpoint names to loopback URLs')
    replay.add_argument('--endpoint', required=True)
    replay.add_argument('--model', required=True)
    replay.add_argument('--declaration-repo', type=Path, required=True,
                        help='local Git repository containing the committed ship.toml')
    replay.add_argument('--declaration-commit', help='full ship declaration commit for cases by named hand')
    replay.add_argument('--hand', action='append', default=[], metavar='PROGRAM=NAME',
                        help='named hand on the selected pool and model for cases without a matching historical pin')
    replay.add_argument('--output', type=Path, required=True)
    replay.add_argument('--timeout', type=float, default=300)
    replay.add_argument('--max-turns', type=int, default=8)
    judge = commands.add_parser('export', help='produce shuffled judge results and a separate private label key')
    judge.add_argument('--cases', type=Path, required=True)
    judge.add_argument('--run', type=Path, action='append', required=True)
    judge.add_argument('--judge', type=Path, required=True)
    judge.add_argument('--key', type=Path, required=True)
    offline = commands.add_parser('rescore', help='score one cohort of saved receipts offline')
    offline.add_argument('--cases', type=Path, required=True)
    offline.add_argument('--run', type=Path, action='append', required=True)
    offline.add_argument('--cohort', required=True)
    offline.add_argument('--output', type=Path, required=True, help='new private JSON score sheet')
    args = parser.parse_args(argv)
    try:
        if args.command == 'export':
            export(args.cases, args.run, args.judge, args.key)
            return 0
        if args.command == 'rescore':
            rescore(args.cases, args.run, args.cohort, args.output)
            return 0
        if not isfinite(args.timeout) or not 0 < args.timeout <= 3600 or args.max_turns < 1:
            raise ValueError('require a timeout between 0 and 3600 seconds and a positive turn bound')
        endpoint = LocalEndpoint(args.endpoint, read_json(args.endpoints)[args.endpoint], args.model)
        hands = {}
        for pair in args.hand:
            program, _, hand = pair.partition('=')
            if program not in PROGRAMS or program in hands or not CASES.fullmatch(hand):
                raise ValueError('select one named hand per program using PROGRAM=NAME')
            hands[program] = hand
        if bool(hands) != bool(args.declaration_commit):
            raise ValueError('supply the declaration commit and named hands together')
        return run(args.cases, args.case, endpoint, args.output, args.timeout, args.max_turns,
                   args.declaration_repo, args.declaration_commit, hands)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f'hand evaluation: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

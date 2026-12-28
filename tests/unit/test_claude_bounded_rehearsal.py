"""Synthetic releases, launches and clocks. Use the real chain, file verification, saved reports and post store."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
import shutil
from types import SimpleNamespace as NS

import pytest

from quarterdeck import copy_state, daily_live, post, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck import release_rehearsal as rr, ship
from quarterdeck.harness import claude_bounded_rehearsal as bounded, claude_rehearsal_launch as live
from quarterdeck.harness import claude_rehearsal_identity as identity
from quarterdeck.harness import claude_rehearsal as offline, claude_release as releases, release_sources
from tests.integration.test_claude_qualification_retry_installed import declare
from tests.unit.test_claude_qualification import READY, declared_form, staged_world

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
KEY = 'd' * 64  # the installed code's attempt key in the lab (rr.installed_key; its own tests prove it)


class Cut(BaseException):
    pass


class Seat:
    def __init__(self, lab, copied, tmux, spec):
        self.lab, self.ship, self.tmux, self.spec = lab, copied, tmux, spec
        self.name, self.pool = spec.name, copied.pool(spec.pools[0])
        self.home = copied.runtime / 'private'
        self.home.mkdir()
        self.harness = ship.program_adapter(copied, live.ClaudeHarness())
        self.saved = None

    def adapter_spec(self):
        return self.spec

    def first_message(self):
        return ('unexpected' if self.lab.problem == 'opening' else None, [])

    def up(self, *, resume):
        assert not resume and self._startup_input_bytes == 0
        self.opening_guard('late' if self.lab.problem == 'late-opening' else None)
        self.planned_launch = (None, None)
        pin = self.ship.program_pins['claude']
        argv = self.harness.launch(self.spec, self.pool, self.home, self.ship.runtime / 'brief' / f'{self.name}.md',
                                   None, None).argv
        self.saved = NS(pane='%2', pid=52, start='12', answered=None, records_before=[], resume=None,
                        version=releases._active_version(pin), harness='claude', pool=self.pool.name, argv=list(argv))
        self.lab.starts.append(pin)
        self.lab.event('launched')
        if self.lab.problem == 'resume':
            self.saved.resume = 'other'
        if self.lab.problem == 'version':
            self.saved.version = '1.1.1'
        if self.lab.problem == 'arguments':
            self.saved.argv.append('other')
        if self.lab.problem == 'timeout':
            raise bounded.Expired()

    def down(self):
        self.saved = None
        if self.lab.problem in ('response', 'child', 'partial'):
            folder = self.home / 'projects' / 'project'
            if self.lab.problem == 'child':
                folder = folder / 'session' / 'subagents'
            folder.mkdir(parents=True)
            (folder / 'agent-a.jsonl').write_bytes(b'{' if self.lab.problem == 'partial' else b'{"type":"assistant"}\n')

    def launched(self):
        return self.saved

    def pane(self):
        return NS(id='%2', dead=False, pid=52, width=80 if self.lab.problem == 'geometry' else 120, height=50)


class Door:
    def __init__(self, seat):
        self.seat = seat

    def screen(self):
        self.captured_text = self.seat.lab.frame
        self.captured_pane = self.seat.pane()
        if self.seat.lab.problem == 'other-pane':
            self.captured_pane.pid += 1
        return live.ClaudeHarness().screen(self.captured_text)

    def reading(self, screen):
        if self.seat.lab.problem == 'closed':
            raise bounded.Expired()
        return NS(open=True)


class Lab:
    problem = None
    frame = READY

    def __init__(self, tmp, patch, *, saved_discovery=False):
        self.world = staged_world(tmp / 'origin')
        conf = tmp / 'conf'
        conf.mkdir()
        origin = declare(self.world, conf, {})
        text = origin.file.read_text()
        for key, value in dict(harness='claude', session='crew', pool=['subscription'], role='engineer').items():
            text = ship.edit(text, 'seats.engineer', key, value)
        origin.file.write_text(text)
        self.origin = ship.load(origin.folder)
        self.candidate = self.world.candidate
        self.look = chain.Look(bounded.now())
        with releases._directory(origin.runtime) as root, releases._state_folder(root) as folder:
            state = releases._read_state(folder.path)
            releases._write_state(folder, replace(state, used_date=self.look.at.date().isoformat()))
        self.root = tmp / 'disposables'
        self.root.mkdir(mode=0o700)
        self.starts, self.grids, self.copies, self.closed, self.events = [], [], [], [], []
        self.instances = {}
        module = self.package(self.origin.folder, 'c' * 32)
        patch.setattr(identity.install, '__file__', str(module))
        self.fact = dict(commit='a' * 40, package_digest=copy_state.package_digest(module.parent), instance='c' * 32)
        patch.setattr(identity.install, 'LOADED_COPY', self.fact.copy())
        self.prepared = False
        if not saved_discovery:
            patch.setattr(releases, 'daily_look', lambda runtime, pin: self.discovery)
        self.tree = 'c' * 40
        self.readings = []
        self.server = False
        patch.setattr(copy_state, 'select', self.select)
        patch.setattr(identity.install, 'running_from', lambda path: True)
        patch.setattr(identity.install, 'source_repo', lambda origin: tmp)
        patch.setattr(rr, '_git', self.git)
        patch.setattr(rr, 'installed_key', lambda origin, program: KEY)
        patch.setattr(rr, 'disposable_root', lambda base=None: self.root)
        patch.setattr(rr, 'sweep_hold', lambda *args: None)
        patch.setattr(releases, '_platform', lambda: 'linux-x64')
        patch.setattr(offline, '_panes', lambda *args: [(75, 30), (100, 50)])
        patch.setattr(offline, 'startup', self.start)
        patch.setattr(live, 'signed_in', self.pool)
        patch.setattr(live, 'temporary_seat', self.temporary)
        patch.setattr(live.disposable_lease, 'refusal', lambda _: None)
        patch.setattr(live, 'Door', Door)

        def timeout(_):
            raise bounded.Expired()

        patch.setattr(live, 'time', NS(monotonic=bounded.time.monotonic, sleep=timeout))
        patch.setattr(live.launches, 'launched_argv', lambda seat, saved, expected: (list(expected.argv), 'new'))
        patch.setattr(live.rehearsal_jail, 'ran_executables', self.ran)
        patch.setattr(rr, '_start_time', lambda pid: {51: '11', 52: '12'}.get(pid) if self.server else None)
        patch.setattr(rr, 'process_state', lambda pid, start: 'alive' if self.server else 'gone')
        patch.setattr(rr, 'descendants', lambda pid: {51: '11', 52: '12'})
        patch.setattr(daily_live, 'invoke', self.invoke)
        patch.setattr(bounded.signal, 'setitimer', lambda *args: None)
        patch.setattr(bounded.signal, 'getitimer', lambda *_: (0, 0))

    def package(self, folder, instance):
        root = folder / 'runtime/venv'
        module = root / 'lib/quarterdeck/install.py'
        module.parent.mkdir(parents=True)
        module.write_text('# synthetic installed package\n')
        (root / copy_state.MARKER).write_text(json.dumps(dict(commit='a' * 40, instance=instance)))
        self.instances[folder] = instance
        return module

    def ran(self, pids, path, digest, inode):
        if self.problem == 'process' or pids != [52] or inode != live.rehearsal_jail.file_id(path):
            return ['other']
        return [sha256(path.read_bytes()).hexdigest()]

    def select(self, folder):
        fact = dict(self.fact, ref='main', proof='good', at=self.look.at.isoformat(), have_laws=True)
        if folder != self.origin.folder:
            fact['instance'] = self.instances[folder]
            if self.problem == 'copy':
                fact['commit'] = 'd' * 40
        return copy_state.Selection(folder / 'runtime/venv/bin/qd', fact)

    def git(self, repo, *args):
        if args[-1] == self.fact['commit'] + '^{commit}':
            return self.fact['commit']
        assert args[-1] == self.fact['commit'] + '^{tree}'
        return self.tree

    def pool(self, origin, name):
        assert name == 'subscription'
        self.readings.append(origin.folder)
        return 'expired' if self.problem == len(self.readings) else 'renewable'

    def event(self, point):
        self.events.append(point)
        if self.problem == 'cut-' + point:
            raise Cut()

    def start(self, bundle, sample, place, **kw):
        assert kw['setting'].name == 'default'
        self.grids.append((bundle.version, sample.width))
        self.event('offline')
        return dict(verdict='passed', first_screen='composer', closed=True, screen=dict(box='empty'),
                    ran=[] if self.problem == 'offline' else [bundle.digest])

    @contextmanager
    def temporary(self, copied, tmux, spec, orders, purpose):
        assert spec.role == 'worker' and not spec.remote_control and orders == [] and not spec.settings
        try:
            self.event('seat')
            yield Seat(self, copied, tmux, spec)
        finally:
            self.events.append('retired')

    def invoke(self, origin, program, root, *, exercise, pool_name):
        assert root == self.root and origin == self.origin and program == 'claude' and pool_name == 'subscription'
        parent = root / (rr.LIVE_PREFIX + str(len(self.copies)))
        folder = parent / origin.name
        folder.mkdir(parents=True)
        self.copies.append(folder)
        self.server = True
        try:
            (folder / 'ship.toml').write_bytes(origin.file.read_bytes())
            copied = ship.load(folder)
            ship.stage_program_pin(origin, copied, program)
            self.package(folder, f'{len(self.copies):032x}')
            tmux = NS(socket=str(parent / 'socket'), server_pid=lambda: 51, run=lambda *args: None)
            exercise(copied, tmux, str(self.select(folder).qd), dict(QD_TMUX_SOCKET=tmux.socket))
            self.event('ready')
        finally:
            self.server = False
            self.closed.append(folder)
            shutil.rmtree(parent)
            self.event('teardown')
        return daily_live.CheckRun(program, 0, '', retained='unknown' if self.problem == 'retained' else None)

    def prepare(self):
        self.discovery = NS(candidate=self.candidate, at=self.look.at, current_at=self.look.at,
                            day=self.look.at.date().isoformat(), batch='1' * 32, current_batch='1' * 32,
                            route='claude-daily')
        identity.prepare(self.origin, self.candidate, self.look, bounded.chain_route())
        self.prepared = True

    def enter(self, **changes):
        if not self.prepared and not changes.get('attempting'):
            self.prepare()
        args = dict(candidate=self.candidate, look=self.look, engineering='engineer', attempting=False)
        return bounded.enter(self.origin, **{**args, **changes})

    def run_folder(self):
        return next((self.origin.runtime / rr.EVIDENCE / 'claude').glob('*/result.json')).parent

    def result(self):
        return json.loads((self.run_folder() / 'result.json').read_bytes())

    def messages(self):
        return [(msg.to, msg.body) for msg in post.Store(self.origin.runtime).all()]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


@pytest.mark.parametrize('form', ['file', 'bundle', 'admission'])
def test_real_chain_requires_both_launches_and_stops_after_delivery(lab, form):
    pins, _ = declared_form(lab.world, form)
    pin = pins['claude']
    path = lab.origin.file
    text = ship.edit(path.read_text(), 'programs.claude', 'path', str(pin.path.relative_to(lab.origin.folder)))
    text = ship.edit(text, 'programs.claude', 'sha256', pin.sha256)
    if pin.admission_sha256:
        text = ship.edit(text, 'programs.claude', 'admission_sha256', pin.admission_sha256)
    path.write_text(text)
    lab.origin = ship.load(lab.origin.folder)
    step = lab.enter()
    result = lab.result()
    assert step.action == chain.REHEARSED, (step, result['held'], result['versions'])
    assert step.record.identity['contract'] == 'claude-ready-v1-q4'
    assert step.record.identity['cases'] == step.record.identity['required'] == list(live.CASES)
    assert step.record.rehearsal['eligible'] and list(step.record.spend) == ['rehearsal']
    assert lab.grids == [(version, width) for version in (lab.candidate.version, '2.1.317') for width in (75, 100, 80)]
    assert [start.sha256 for start in lab.starts] == [lab.candidate.sha256, pin.sha256]
    assert all(not start.admission_sha256 for start in lab.starts)
    assert len(lab.closed) == 2 and lab.copies == lab.closed and lab.events.count('retired') == 2
    assert len(lab.readings) == 9 and not list(lab.root.glob(rr.LIVE_PREFIX + '*'))
    assert result['paid_turns'] == result['input_limit'] == 0 and result['held'] is None
    for version in result['versions'].values():
        assert version['live']['record'] == 'absent-unmeasured'
        assert version['live']['executable_sha256'] == version['identity']['executable_sha256']
    if form == 'bundle':
        baseline = result['versions']['baseline']
        assert baseline['live']['ran'] == [pin.sha256] == [baseline['identity']['manifest_digest']]
        assert baseline['live']['executable_sha256'] == sha256(pin.path.read_bytes()).hexdigest() != pin.sha256
    assert path.read_text() == text and releases.staged_candidate(lab.origin.runtime) == lab.candidate
    messages = lab.messages()
    assert sorted(to for to, _ in messages) == ['engineer', 'pike']
    assert all('Provider spend unmeasured' in body and READY not in body for _, body in messages)
    assert lab.enter().record == step.record and len(lab.starts) == 2 and lab.messages() == messages
    assert release_sources.rehearsal('claude') is offline


@pytest.mark.parametrize('problem', ['opening', 'late-opening', 'process', 'copy', 'arguments', 'version', 'geometry',
                                     'other-pane', 'closed', 'resume', 'response', 'child', 'partial', 'retained',
                                     'timeout', 'offline', *range(1, 10)])
def test_unproved_work_never_passes_or_retries(lab, problem):
    lab.problem = problem
    step = lab.enter()
    assert step.action == 'reported' and step.record.stage == chain.HELD
    assert step.record.report['state'] == 'delivered'
    assert len(lab.starts) <= (2 if isinstance(problem, int) and problem >= 6 else 1)
    assert lab.closed == lab.copies
    before = list(lab.events)
    assert lab.enter().action == chain.HELD and lab.events == before
    assert not (lab.origin.runtime / 'program-releases' / 'claude' / 'qualifications').exists()


@pytest.mark.parametrize('point', ['offline', 'seat', 'launched', 'ready', 'teardown'])
def test_cut_runs_teardown_then_only_recovers(lab, point):
    lab.problem = 'cut-' + point
    with pytest.raises(Cut):
        lab.enter()
    assert lab.copies == lab.closed
    assert lab.events.count('retired') == len(lab.copies)
    before = list(lab.events)
    abandoned = lab.root / (rr.STARTUP_PREFIX + 'abandoned')
    abandoned.mkdir()
    recovered = lab.enter()
    assert recovered.action == 'reported' and recovered.record.stage == chain.HELD
    assert not abandoned.exists() and lab.events == before
    messages = lab.messages()
    assert lab.enter().action == chain.HELD and lab.events == before and lab.messages() == messages


@pytest.mark.parametrize('side', bounded.SIDES)
@pytest.mark.parametrize('problem', ['missing', 'extra', 'failed', 'ran', 'exit', 'skip', 'left', 'pool',
                                     'server', 'held', 'geometry', 'record'])
def test_neither_side_can_pass_on_short_evidence_even_before_saving(lab, monkeypatch, side, problem):
    original = rr._live

    def change(origin, adapter, bundle, root, result, invoke, gate):
        reading = original(origin, adapter, bundle, root, result, invoke, gate)
        if gate.side == side:
            if problem == 'missing':
                del reading['cases']['fresh-pin']
            elif problem == 'extra':
                reading['cases']['other'] = dict(verdict='passed')
            elif problem == 'failed':
                reading['cases']['idle-composer']['verdict'] = 'failed'
            elif problem == 'ran':
                reading['ran_matches'] = False
            elif problem == 'exit':
                reading['teardown']['exit'] = 1
            elif problem == 'skip':
                reading['teardown']['not_tested'] = 'skipped'
            elif problem == 'left':
                reading['left']['listeners'] = 1
            elif problem == 'pool':
                del result.pool['at_use'][side]
            elif problem == 'server':
                reading['server_unproved'] = 'unknown'
            elif problem == 'held':
                reading['held'] = 'pending'
            elif problem == 'geometry':
                reading['width'] = 80
            else:
                del reading['record']
        return reading

    monkeypatch.setattr(rr, '_live', change)
    assert lab.enter().record.stage == chain.HELD
    assert lab.result()['held'] and 'held' in (lab.run_folder() / 'report.txt').read_text()
    if side == 'candidate':
        assert len(lab.starts) == 1


@pytest.mark.parametrize('problem', ['old-day', 'deferred', 'late', 'changed', 'prior', 'sweep', 'mismatch'])
def test_no_use_of_an_unproved_candidate(lab, monkeypatch, problem):
    if problem in ('old-day', 'deferred'):
        with releases._directory(lab.origin.runtime) as root, releases._state_folder(root) as folder:
            state = releases._read_state(folder.path)
            changes = {'result': 'deferred'} if problem == 'deferred' else {'used_date': '2001-01-01'}
            releases._write_state(folder, replace(state, **changes))
    elif problem == 'late':
        lab.look = chain.Look(lab.look.at - timedelta(minutes=29))
    elif problem == 'changed':
        lab.world.staged.chmod(0o700)
        lab.world.staged.write_bytes(b'x' * len(lab.world.body))
        lab.world.staged.chmod(0o500)
    elif problem == 'prior':
        rr._claim(lab.origin, rr.Result('manual', 'claude', True), NS(digest=lab.candidate.sha256), manual=True)
    elif problem == 'sweep':
        monkeypatch.setattr(rr, 'sweep_hold', lambda *args: 'due')
    else:
        lab.candidate = replace(lab.candidate, manifest_sha256='1' * 64)
    assert lab.enter().record.stage == chain.HELD
    assert not lab.starts and not lab.copies


@pytest.mark.parametrize('problem', ['code', 'origin', 'result', 'report', 'expiry', 'delivery-cut'])
def test_settlement_requires_unchanged_evidence_and_delivery(lab, monkeypatch, problem):
    deliver = daily.deliver
    clock = bounded.now

    def change(*args, **kwargs):
        done = deliver(*args, **kwargs)
        if args[3] == daily.REPORT:
            if problem == 'code':
                lab.tree = 'f' * 40
            elif problem == 'origin':
                lab.origin.file.write_bytes(lab.origin.file.read_bytes() + b'\n')
            elif problem in ('result', 'report'):
                (lab.run_folder() / ('result.json' if problem == 'result' else 'report.txt')).write_bytes(b'changed')
            elif problem == 'expiry':
                monkeypatch.setattr(bounded, 'now', lambda: clock() + timedelta(minutes=10))
            else:
                raise Cut()
        return done

    with monkeypatch.context() as patch:
        patch.setattr(daily, 'deliver', change)
        if problem == 'delivery-cut':
            with pytest.raises(Cut):
                lab.enter()
        else:
            assert lab.enter().record.stage == chain.HELD
    assert lab.enter().record.stage == chain.HELD and len(lab.starts) == 2
    assert sorted(to for to, body in lab.messages() if body.startswith('Daily release rehearsal')) == ['engineer', 'pike']


def test_no_launch_when_dispatch_is_busy_or_deferred(lab, monkeypatch):
    assert lab.enter(attempting=True).action == 'deferred'
    assert chain.read(lab.origin.runtime, 'claude', lab.candidate.sha256) is None
    original = lab.event

    def overlap(point):
        if point == 'launched':
            assert lab.enter().action == 'busy'
        original(point)

    monkeypatch.setattr(lab, 'event', overlap)
    assert lab.enter().action == chain.REHEARSED and len(lab.starts) == 2


def test_an_unresolved_sweep_keeps_the_disposable_and_stops_the_grid(lab, monkeypatch):
    kept = lab.root / (rr.STARTUP_PREFIX + 'uncertain')
    kept.mkdir()
    monkeypatch.setattr(rr, 'close_servers', lambda *args: 'uncertain')
    assert lab.enter().record.stage == chain.HELD and not lab.grids and kept.exists()
    with pytest.raises(rr.Refused, match='cleanup'):
        bounded.recover()
    assert kept.exists()


def test_zero_input_limit_and_exact_time_bounds(lab, monkeypatch):
    gate = rr.LiveGate(lab.origin, None, rr.Result('run', 'claude', True, input_limit=0), None, None)
    gate.admitted = gate.claimed = True
    with pytest.raises(rr.Refused, match='no inputs'):
        gate.take('plain')
    assert gate.spent == 0
    at = lab.look.at
    monkeypatch.setattr(bounded, 'now', lambda: at)
    ticks = NS(value=500)
    monkeypatch.setattr(bounded, 'time', NS(monotonic=lambda: ticks.value))
    assert bounded.Budget(at, at).remaining() == 540
    budget = bounded.Budget(at, at - timedelta(minutes=25))
    assert budget.remaining() == 240
    timers = []
    monkeypatch.setattr(bounded.signal, 'setitimer', lambda _, seconds: timers.append(seconds))
    with budget.working():
        with budget.readiness(ticks.value + 60):
            assert timers[-1] == 60
    assert timers == [240, 60, 240, 0]
    ticks.value += 240
    with pytest.raises(rr.Refused):
        budget.remaining()
    assert budget.remaining(cleanup=True) == 60
    ticks.value += 60
    with pytest.raises(rr.Refused):
        budget.remaining(cleanup=True)


@pytest.mark.parametrize('frame', ['Not logged in\n' + READY, READY.replace('❯ ', '❯ unfinished'),
                                   ' Do you trust the files in this folder?\n ❯ 1. Yes, proceed\n'])
def test_a_live_question_or_nonempty_box_stops_the_candidate(lab, frame):
    lab.frame = frame
    assert lab.enter().record.stage == chain.HELD and len(lab.starts) == 1
    assert lab.events.count('retired') == len(lab.closed) == 1
    assert frame not in (lab.run_folder() / 'result.json').read_text()


def test_wrong_loaded_code_does_not_claim(lab):
    lab.fact['instance'] = 'e' * 32
    with pytest.raises(rr.Refused, match='running copy'):
        lab.enter()
    assert not lab.events and chain.read(lab.origin.runtime, 'claude', lab.candidate.sha256) is None


def test_matching_completion_after_a_cut_settles_without_relaunch(lab, monkeypatch):
    write = chain._durable

    def cut(place, name, *args, **kwargs):
        write(place, name, *args, **kwargs)
        if '.done' in name:
            raise Cut()

    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', cut)
        with pytest.raises(Cut):
            lab.enter()
    before = list(lab.events), lab.messages()
    assert lab.enter().action == chain.REHEARSED
    assert (lab.events, lab.messages()) == before

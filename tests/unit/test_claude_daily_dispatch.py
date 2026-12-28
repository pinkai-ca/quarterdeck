"""Generated releases, clocks and leases with the real journal, discovery reader, Adapter and post intents."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest

from quarterdeck import post, release_chain as chain, release_daily_rehearsal as daily, release_rehearsal as rr, ship
from quarterdeck.harness import claude_bounded_rehearsal as rehearsal, claude_daily_dispatch as dispatch
from quarterdeck.harness import claude_rehearsal_identity as identity, claude_release as releases
from tests.unit.test_claude_bounded_rehearsal import Cut, Lab
from tests.unit.test_claude_rehearsal_deadlines import Clock

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
START = datetime(2030, 1, 1, 17, tzinfo=UTC)
PAIRS = dict(engineering='engineer', captain='pike')


class Day(Lab):
    def __init__(self, tmp, patch):
        self.clock = Clock()
        self.clock.wall = START
        patch.setattr(rehearsal, 'time', self.clock)
        patch.setattr(rehearsal, 'now', self.clock.now)
        patch.setattr(rehearsal, 'signal', NS(setitimer=None, getitimer=None))
        super().__init__(tmp, patch, saved_discovery=True)
        patch.setattr(rehearsal, 'signal', self.clock)
        self.runtime = self.origin.runtime
        self.source = self.runtime / 'program-releases/claude'
        old = self.origin.program_pins['claude'].path
        baseline = old.rename(old.with_name('claude-2.1.331'))
        self.origin.file.write_text(ship.edit(self.origin.file.read_text(), 'programs.claude', 'path',
                                              str(baseline.relative_to(self.origin.folder))))
        self.origin = ship.load(self.origin.folder)
        self.candidate = replace(self.candidate, version='2.1.346')
        self.world.staged.parent.rename((self.origin.folder / self.candidate.path).parent)
        self.digest = self.candidate.sha256
        self.offer()

    def offer(self, *, batch='a', first=None):
        at = self.clock.wall
        look = dict(program='claude', route=releases.DAILY_ROUTE, at=at.isoformat(),
                    day=at.date().isoformat(), batch=batch * 32)
        pin = self.origin.program_pins['claude']
        binding = releases._binding(look, 'staged', self.candidate, pin, first or look)
        self.update(version=self.candidate.version, pending=self.candidate.receipt(), used_date=look['day'],
                    result='staged', look=look, binding=binding)

    def update(self, **fields):
        with releases._directory(self.runtime) as root, releases._state_folder(root) as folder:
            releases._write_state(folder, replace(releases._read_state(folder.path), **fields))

    def move(self, seconds):
        self.clock.wall += timedelta(seconds=seconds)
        self.clock.tick += seconds

    def read(self):
        return chain.read(self.runtime, 'claude', self.digest)

    def store(self, record):
        with chain._locked(self.runtime, 'claude') as place:
            chain._write(place, record)

    def dispatch(self, engineering='engineer'):
        return dispatch.dispatch(self.origin, engineering=engineering)

    def step(self):
        step, = self.dispatch()
        return step


@pytest.fixture
def day(tmp_path, monkeypatch):
    day = Day(tmp_path, monkeypatch)
    yield day
    assert not day.server and day.copies == day.closed
    assert day.clock.armed == 0 and day.clock.handler is None


def cut_write(monkeypatch, day, ends, *, after=True):
    write = chain._durable

    def cut(place, name, *args, **kwargs):
        if name.endswith(ends):
            if after:
                write(place, name, *args, **kwargs)
            raise Cut()
        write(place, name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', cut)
        with pytest.raises(Cut):
            day.dispatch()


def rehearsal_files(day):
    roots = (chain.folder(day.runtime, 'claude'), day.runtime / rr.EVIDENCE)
    return {path: (path.stat().st_ino, path.read_bytes()) for root in roots
            for path in root.rglob('*') if path.is_file()}


@pytest.mark.parametrize('problem', [None, 'version'])
def test_historical_pair_is_bounded_from_found_through_delivery(day, monkeypatch, problem):
    day.problem = problem
    day.move(24)
    write, deliver = chain._write, daily.deliver
    stages, found, sends = [], [], []

    def journal(place, record):
        write(place, record)
        if record.stage == chain.FOUND:
            found.append((day.read(), list(day.events)))
        stages.append(record.stage)

    def send(*args, **kwargs):
        row = day.read()
        sends.append((args[3], row.stage, row.timing['delivery_at'], day.clock.armed,
                      chain.rehearsal_deadline(row), kwargs['timely']()))
        return deliver(*args, **kwargs)

    monkeypatch.setattr(chain, '_write', journal)
    monkeypatch.setattr(daily, 'deliver', send)
    step = day.step()
    assert stages[:2] == [chain.FOUND, chain.REHEARSING]
    (initial, events), = found
    assert not initial.spend and not events
    assert initial.timing == dict(recipients=PAIRS, delivery_at=None, completed_at=None, alarms={})
    assert initial.look_at == START.isoformat()
    row = day.read()
    assert step.record == row
    # The version failure leaves the baseline unverified. Recheck the saved report, then send the keyed hold.
    expected = [(daily.REPORT, chain.REHEARSING)]
    if problem:
        key = chain.delivery_key(row)
        assert row.report == dict(key=key, state='delivered', attempts=1)
        assert step.action == 'reported'
        expected.extend([(daily.REPORT, chain.HELD), (f'hold-{key}', chain.HELD)])
    assert sorted(to for to, _ in day.messages()) == sorted(list(PAIRS.values()) * (2 if problem else 1))
    assert [(name, stage) for name, stage, *_ in sends] == expected
    deadline = day.clock.wall + timedelta(seconds=60)
    assert all(observation[2:] == (day.clock.wall.isoformat(), 60, deadline, True) for observation in sends)
    assert row.identity['candidate']['version'] == '2.1.346'
    assert row.identity['baseline']['version'] == '2.1.331'
    assert row.spend == dict(rehearsal=dict(at=day.clock.wall.isoformat()))
    assert row.timing['recipients'] == PAIRS
    assert row.stage == (chain.HELD if problem else chain.REHEARSED)
    assert row.timing['completed_at'] == (None if problem else day.clock.wall.isoformat())
    assert len(day.starts) == (1 if problem else 2)
    before = rehearsal_files(day), list(day.events), day.messages(), list(sends)
    assert day.step().record == row
    assert (rehearsal_files(day), day.events, day.messages(), sends) == before


@pytest.mark.parametrize('age,delivery,remaining', [(0, 0, 60), (1500, 270, 30), (0, 555, 45)])
@pytest.mark.parametrize('late', [False, True])
def test_original_deadline_includes_retirement_and_both_sends(day, monkeypatch, age, delivery, remaining, late):
    day.move(age)
    sweep, deliver = rr.sweep, daily.deliver
    observed = []

    def elapsed(root):
        if len(day.closed) == 2:
            day.move(delivery)
        return sweep(root)

    def posting(*args, **kwargs):
        if args[3] == daily.REPORT:
            observed.append(day.clock.armed)
            day.move(remaining if late else remaining - 1)
        return deliver(*args, **kwargs)

    monkeypatch.setattr(rr, 'sweep', elapsed)
    monkeypatch.setattr(daily, 'deliver', posting)
    row = day.step().record
    assert observed == [remaining]
    assert row.stage == (chain.HELD if late else chain.REHEARSED)
    assert len(day.messages()) == (0 if late else 2)
    assert len(day.starts) == 2 and day.step().record == row


@pytest.mark.parametrize('where', ['identity.json', 'found', 'claim.json', 'done.json'])
def test_every_projection_cut_reuses_the_first_clock_and_never_relaunches(day, monkeypatch, where):
    cut_write(monkeypatch, day, day.digest + '.json' if where == 'found' else where)
    if where == 'identity.json':
        assert day.read() is None
    if where in ('identity.json', 'found', 'claim.json'):
        assert day.starts == []
    path = identity._path(day.origin, day.candidate)
    before = path.stat().st_ino, path.read_bytes()
    day.move(29)
    row = day.step().record
    assert row.look_at == START.isoformat()
    assert (path.stat().st_ino, path.read_bytes()) == before
    if where == 'claim.json':
        assert row.stage == chain.HELD and not day.starts
    else:
        assert row.stage == chain.REHEARSED and len(day.starts) == 2
    messages = day.messages()
    assert day.step().record == row and day.messages() == messages


@pytest.mark.parametrize('stage', ['identity', 'found', 'rehearsed'])
@pytest.mark.parametrize('change', ['batch', 'later', 'tree', 'receipt'])
def test_replay_cannot_mask_changed_evidence(day, monkeypatch, stage, change):
    if stage == 'rehearsed':
        assert day.step().action == chain.REHEARSED
    else:
        cut_write(monkeypatch, day, 'identity.json' if stage == 'identity' else day.digest + '.json')
    before = day.read(), rehearsal_files(day), list(day.events), day.messages()
    if change == 'tree':
        day.tree = 'b' * 40
    elif change == 'receipt':
        day.candidate = replace(day.candidate, manifest_sha256='4' * 64)
        day.offer()
    elif change == 'later':
        with releases._directory(day.runtime) as root, releases._state_folder(root) as folder:
            state = releases._read_state(folder.path)
            releases._preserve_first(folder, state)
        day.move(86400)
        day.offer(batch='b', first=state.look)
    else:
        day.offer(batch='b')
    monkeypatch.setattr(chain, 'advance', unexpected)
    step = day.step()
    if (change, stage) == ('tree', 'found'):
        assert step.action == 'changed' and step.record == before[0]
    else:
        assert step.action == 'mismatch'
    assert (day.read(), rehearsal_files(day), day.events, day.messages()) == before


def test_busy_manual_legacy_and_journal_locks_are_outside_both_legs(day, monkeypatch):
    folder = day.source / 'qualifications'
    folder.mkdir(mode=0o700)
    attempt = folder / 'attempt.lock'
    attempt.touch(mode=0o600)
    with dispatch._gate(attempt):
        assert day.step().action == 'busy'
    with dispatch._gate(day.source / 'poll.lock'):
        assert day.step().action == 'busy'
    with chain._locked(day.runtime, 'claude'):
        assert day.step().action == 'lock-busy'
    with rr.owned_root(day.root):
        assert day.step().action == 'busy'
    assert day.read() is None and not day.events

    event = day.event
    checked = []

    def observe(point):
        if point == 'launched':
            with dispatch._gate(attempt), dispatch._source(day.runtime), chain._locked(day.runtime, 'claude') as place:
                assert place is not None
                checked.append(point)
        event(point)

    monkeypatch.setattr(day, 'event', observe)
    assert day.step().action == chain.REHEARSED
    assert checked == ['launched', 'launched']


@pytest.mark.parametrize('kind', ['manual', 'qualification'])
def test_prior_work_stops_before_claim(day, kind):
    if kind == 'manual':
        rr._claim(day.origin, rr.Result('manual', 'claude', True), NS(digest=day.digest), manual=True)
    else:
        folder = day.source / 'qualifications'
        folder.mkdir(mode=0o700)
        (folder / 'attempt.lock').touch(mode=0o600)
        (folder / day.digest).mkdir(mode=0o700)
    assert day.step().record.stage == chain.HELD
    assert not day.read().spend and not day.events and len(day.messages()) == 2
    assert day.step().record.stage == chain.HELD and len(day.messages()) == 2


@pytest.mark.parametrize('change', ['lost-binding', 'later-batch', 'at-claim', 'pair', 'code'])
def test_found_to_claim_revalidates_exact_evidence(day, monkeypatch, change):
    target = daily if change == 'at-claim' else rehearsal
    enter = target.enter

    def cut(*args, **kwargs):
        assert kwargs['bounded'] is True and day.read().stage == chain.FOUND
        if change == 'lost-binding':
            identity._path(day.origin, day.candidate).unlink()
        elif change in ('later-batch', 'at-claim'):
            day.offer(batch='b')
        elif change == 'pair':
            record = day.read()
            record.timing['recipients']['captain'] = 'other'
            day.store(record)
        else:
            day.tree = 'b' * 40
        return enter(*args, **kwargs)

    monkeypatch.setattr(target, 'enter', cut)
    assert day.step().action in ('changed', 'mismatch')
    assert day.read().stage == chain.FOUND and not day.read().spend and not day.events


def interrupted(day):
    day.problem = 'cut-launched'
    with pytest.raises(Cut):
        day.dispatch()
    day.problem = None
    record = day.read()
    assert record.stage == chain.REHEARSING and len(day.starts) == 1
    return record


def test_disappeared_worker_only_cleans_and_reports(day, monkeypatch):
    record = interrupted(day)
    abandoned = day.root / (rr.STARTUP_PREFIX + 'old')
    abandoned.mkdir()
    monkeypatch.setattr(chain, 'advance', unexpected)
    monkeypatch.setattr(identity, '_binding', unexpected)
    step = day.step()
    assert not abandoned.exists() and step.action == 'reported'
    assert step.record.stage == chain.HELD and day.read().spend == record.spend
    assert len(day.messages()) == 2 and day.step().action == chain.HELD
    assert len(day.starts) == 1


def unexpected(*args, **kwargs):
    pytest.fail('a recovery entry must not reach new work')


def held(day, digest=None):
    at = day.clock.wall.isoformat()
    record = chain.Record('claude', day.candidate.version, digest or day.digest, at, stage=chain.HELD,
                          hold=dict(stage=chain.FOUND, reason='generated hold before claim'),
                          timing=dict(recipients=PAIRS.copy(), delivery_at=None, completed_at=None, alarms={}))
    day.store(record)
    return record


@pytest.mark.parametrize('disappears', [False, True])
def test_hold_without_identity_uses_only_its_own_snapshot(day, monkeypatch, disappears):
    record = held(day)
    report = daily.report_held

    def deliver(runtime, saved, **kwargs):
        assert saved == record and saved.identity is None and not saved.spend
        if disappears:
            (chain.folder(runtime, 'claude') / (record.digest + '.json')).unlink()
        return report(runtime, saved, **kwargs)

    monkeypatch.setattr(daily, 'report_held', deliver)
    monkeypatch.setattr(chain, 'advance', unexpected)
    monkeypatch.setattr(identity, 'installed', unexpected)
    monkeypatch.setattr(dispatch, '_source', unexpected)
    monkeypatch.setattr(rehearsal, 'Adapter', unexpected)
    assert day.step().action == ('changed' if disappears else 'reported')
    assert not day.events and len(day.messages()) == (0 if disappears else 2)
    assert (day.read() is None) is disappears
    assert not identity._path(day.origin, day.candidate).exists()


def cut_first_hold_post(day, monkeypatch):
    held(day)
    write = post.Store.write

    def cut(store, message):
        write(store, message)
        raise Cut()

    with monkeypatch.context() as patch:
        patch.setattr(post.Store, 'write', cut)
        with pytest.raises(Cut):
            day.dispatch()
    assert len(day.messages()) == 1


@pytest.mark.parametrize('age', [59, 60])
def test_cut_after_first_hold_post_keeps_its_deadline_and_identity(day, monkeypatch, age):
    cut_first_hold_post(day, monkeypatch)
    day.move(age)
    assert day.step().record.stage == chain.HELD
    assert day.read().timing['delivery_at'] == START.isoformat()
    assert day.read().report['state'] == ('delivered' if age < 60 else 'dispatching')
    assert len(day.messages()) == (2 if age < 60 else 1)
    assert not day.events and not day.read().spend


def test_owner_visibility_precedes_busy_timer_and_other_holds_still_report(day, monkeypatch):
    record = interrupted(day)
    record.owner.update(pid=909, start='100')
    day.store(record)
    start = chain.process_start
    monkeypatch.setattr(chain, 'process_start', lambda pid: '100' if pid == 909 else start(pid))
    day.move(602)
    day.clock.armed = 3
    try:
        assert [s.action for s in day.dispatch()] == ['busy', 'timer-busy']
        assert not day.messages()
        day.move(0.001)
        assert [s.action for s in day.dispatch()] == ['overdue', 'timer-busy']
        assert len(day.messages()) == 2 and day.clock.armed == 3
    finally:
        day.clock.armed = 0
    held(day, 'e' * 64)
    assert [s.action for s in day.dispatch()] == ['overdue', 'reported']
    assert len(day.messages()) == 4 and day.step().action == 'overdue'
    assert len(day.messages()) == 4 and len(day.starts) == 1


@pytest.mark.parametrize('early', ['attempting', 'legacy', 'not-main', 'engineering', 'uninstalled', 'unknown-owner'])
def test_owners_checked_even_on_early_returns(day, monkeypatch, early):
    check = daily.check_owners
    checked = []

    def observe(*args, **kwargs):
        checked.append(True)
        return check(*args, **kwargs)

    if early == 'unknown-owner':
        record = interrupted(day)
        record.owner.update(pid=909, start='100')
        day.store(record)
        start = chain.process_start

        def uncertain(pid):
            if pid == 909:
                raise PermissionError()
            return start(pid)

        monkeypatch.setattr(chain, 'process_start', uncertain)
    elif early == 'attempting':
        day.update(result='attempting')
    elif early == 'legacy':
        day.update(look=None, binding=None)
    elif early == 'not-main':
        monkeypatch.setattr(dispatch, 'threading', NS(current_thread=object, main_thread=object))
    elif early == 'uninstalled':
        monkeypatch.setattr(identity.install, 'LOADED_COPY', None)
    before = list(day.events)
    monkeypatch.setattr(daily, 'check_owners', observe)
    result, = day.dispatch('wrong' if early == 'engineering' else 'engineer')
    assert checked == [True] and day.events == before
    assert result.action == {'attempting': 'deferred', 'legacy': 'no-daily-look', 'not-main': 'timer-busy',
                             'engineering': 'mismatch', 'uninstalled': 'mismatch', 'unknown-owner': 'unknown'}[early]


@pytest.mark.parametrize('change', ['claim', 'captain', 'batch'])
def test_drift_after_claim_cannot_open_the_adapter(day, monkeypatch, change):
    write = chain._write
    day.move(10)

    def changed(place, record):
        write(place, record)
        if record.stage == chain.REHEARSING and not record.timing['delivery_at']:
            if change == 'batch':
                day.offer(batch='b')
                return
            other = chain._read(place, 'claude', record.digest)
            if change == 'claim':
                other.spend['rehearsal']['at'] = START.isoformat()
            else:
                other.timing['recipients']['captain'] = 'other'
            write(place, other)

    monkeypatch.setattr(chain, '_write', changed)
    day.dispatch()
    assert not day.events and not day.copies and day.read().stage != chain.REHEARSED
    assert all(to in PAIRS.values() for to, _ in day.messages())


def offer_other(day, *, version='2.1.347', batch='b'):
    """Keep day.digest pointing at the original record while discovery offers a different release."""
    data = b'a different generated release ' + batch.encode()
    day.candidate = replace(day.candidate, version=version, size=len(data), sha256=sha256(data).hexdigest())
    staged = day.origin.folder / day.candidate.path
    staged.parent.mkdir(mode=0o700)
    staged.write_bytes(data)
    staged.chmod(0o500)
    staged.parent.chmod(0o500)
    day.offer(batch=batch)
    look = releases.daily_look(day.runtime, day.origin.program_pins['claude'])
    assert look is not None and look.candidate == day.candidate and look.candidate.sha256 != day.digest
    assert look.at == look.current_at == day.clock.wall and look.batch == look.current_batch == batch * 32


@pytest.mark.parametrize('stage', ['found', 'binding'])
def test_other_batch_cannot_skip_unfinished_projection(day, monkeypatch, stage):
    cut_write(monkeypatch, day, day.digest + '.json' if stage == 'found' else 'identity.json')
    old = day.read()
    offer_other(day)
    assert day.step().action == ('mismatch' if stage == 'found' else 'unprojected')
    assert day.read() == old and chain.read(day.runtime, 'claude', day.candidate.sha256) is None
    assert not identity._path(day.origin, day.candidate).exists() and not day.events


def next_day(day, **changes):
    with releases._directory(day.runtime) as root, releases._state_folder(root) as folder:
        releases._preserve_first(folder, releases._read_state(folder.path))
    day.move(86400)
    offer_other(day, **changes)


@pytest.mark.parametrize('stage', ['partial-hold', 'found', 'binding'])
def test_expired_work_still_blocks_a_verified_next_day_digest_at_the_same_version(day, monkeypatch, stage):
    if stage == 'partial-hold':
        cut_first_hold_post(day, monkeypatch)
    else:
        cut_write(monkeypatch, day, day.digest + '.json' if stage == 'found' else 'identity.json')
        assert identity._path(day.origin, day.candidate).is_file()
    old = day.read()
    next_day(day, version=day.candidate.version)
    if stage == 'binding':
        assert old is None and day.clock.wall > START + timedelta(minutes=chain.DEADLINES['rehearsed'])
    else:
        assert not old.spend and day.clock.wall > chain.rehearsal_deadline(old)

    def evidence():
        roots = (day.source, chain.folder(day.runtime, 'claude'), day.runtime / rr.EVIDENCE)
        return {path: (path.stat().st_ino, path.read_bytes()) for root in roots
                for path in root.rglob('*') if path.is_file()}

    before, messages = evidence(), day.messages()
    monkeypatch.setattr(daily, 'deliver', unexpected)
    monkeypatch.setattr(chain, 'advance', unexpected)
    for _ in range(2):
        result = day.step()
        assert result.action == 'mismatch'
        status = chain.status(day.runtime, 'claude', now=day.clock.now)
        if stage == 'partial-hold':
            assert old.report['state'] == 'dispatching'
            assert len(status) == 1 and f"delivery {old.report['key']} outstanding" in status[0]
        elif stage == 'found':
            assert old.stage == chain.FOUND and len(status) == 1
            assert f'{old.version} stalled at {chain.FOUND}' in status[0]
        else:
            assert not status and result.record is None
        assert day.read() == old and evidence() == before and day.messages() == messages
        assert not identity._path(day.origin, day.candidate).exists()
        assert chain.read(day.runtime, 'claude', day.candidate.sha256) is None
        assert not daily.attempted(day.runtime, 'claude', day.candidate.sha256)
        assert not day.events and not day.grids and not day.starts and not day.copies


def test_timely_delivery_marker_reconciles_after_expiry_without_resending(day, monkeypatch):
    held(day)
    cut_write(monkeypatch, day, 'done.json')
    old = day.read()
    messages = day.messages()
    assert old.report['state'] == 'dispatching' and len(messages) == 2
    next_day(day)
    assert day.clock.wall > chain.rehearsal_deadline(old)
    step = day.step()
    assert step.action == chain.REHEARSED and step.record.digest == day.candidate.sha256
    saved = day.read()
    assert saved.stage == chain.HELD and saved.timing == old.timing and not saved.spend
    assert saved.report == dict(state='delivered', key=old.report['key'], attempts=1)
    after = day.messages()
    assert len(day.starts) == 2 and len(after) == 4
    assert all(after.count(message) == 1 for message in messages)


def test_observed_deadline_cannot_gain_time_across_clock_rollback(day, monkeypatch):
    day.move(1580)
    enter = rehearsal.enter

    def rollback(*args, **kwargs):
        day.clock.wall -= timedelta(seconds=90)
        day.clock.tick += 50
        return enter(*args, **kwargs)

    monkeypatch.setattr(rehearsal, 'enter', rollback)
    assert day.step().record.stage == chain.HELD
    assert not day.starts and not day.grids


def test_busy_reentry_cannot_steal_the_current_claim(day, monkeypatch):
    event = day.event
    seen = []

    def reenter(point):
        if point == 'launched':
            before = day.read()
            seen.append([step.action for step in day.dispatch()])
            assert day.read() == before
        event(point)

    monkeypatch.setattr(day, 'event', reenter)
    assert day.step().action == chain.REHEARSED
    assert seen == [['busy', 'timer-busy']] * 2
    assert len(day.starts) == 2 and len(day.messages()) == 2

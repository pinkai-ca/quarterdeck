"""The dormant Claude rehearsal and its one delivery, with generated releases and injected timers."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from quarterdeck import release_chain as chain, release_daily_rehearsal as daily, release_rehearsal as rr
from quarterdeck.harness import claude_bounded_rehearsal as bounded
from tests.unit.test_claude_bounded_rehearsal import Lab

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class Clock:
    ITIMER_REAL = 0
    SIGALRM = 1
    wall = datetime(2026, 12, 14, 12, tzinfo=UTC)
    tick = 0
    armed = 0
    handler = None

    def now(self):
        return self.wall

    def monotonic(self):
        return self.tick

    def signal(self, which, handler):
        assert which == self.SIGALRM
        prior, self.handler = self.handler, handler
        return prior

    def getitimer(self, which):
        assert which == self.ITIMER_REAL
        return self.armed, 0

    def setitimer(self, which, seconds):
        assert which == self.ITIMER_REAL
        self.armed = seconds


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(bounded, 'now', clock.now)
    monkeypatch.setattr(bounded, 'time', clock)
    monkeypatch.setattr(bounded, 'signal', clock)
    yield clock
    assert clock.armed == 0 and clock.handler is None


@pytest.fixture
def lab(tmp_path, monkeypatch, clock):
    # Lab substitutes the leased launches and normally disables the timer.
    enter = daily.enter
    with monkeypatch.context() as patch:
        patch.setattr(bounded, 'signal', NS(setitimer=None, getitimer=None))
        lab = Lab(tmp_path, patch)
        patch.setattr(bounded, 'signal', clock)
        patch.setattr(daily, 'enter', lambda *a, **kw: enter(*a, now=clock.now, **kw))
        yield lab
    assert daily.enter is enter


def test_parent_timers_keep_the_shorter_clock_across_rollback(clock):
    budget = bounded.Budget(clock.wall, clock.wall - timedelta(minutes=25))
    with budget.working(cleanup=True):
        assert clock.armed == 300
        with budget.working():
            assert clock.armed == 240
            with budget.readiness(60):
                assert clock.armed == 60
                clock.tick = 5
                clock.wall += timedelta(seconds=20)
            assert clock.armed == 220
            clock.tick = 15
            clock.wall -= timedelta(seconds=20)
        assert clock.armed == 270


def test_existing_timer_is_untouched(clock):
    clock.armed = 3
    with pytest.raises(rr.Refused, match='available deadline timer'):
        with bounded.Budget(clock.wall, clock.wall).working(cleanup=True):
            pytest.fail('borrowed a foreign timer')
    assert clock.armed == 3 and clock.handler is None
    clock.armed = 0


def held_once(lab, step):
    assert step.record.stage == chain.HELD and not (step.record.rehearsal or {}).get('eligible')
    assert list(step.record.spend) == ['rehearsal']
    assert lab.closed == lab.copies and not lab.server
    before = list(lab.events), lab.messages()
    assert lab.enter().record.spend == step.record.spend
    assert (lab.events, lab.messages()) == before


def test_work_expiry_keeps_teardown_and_no_second_launch(lab, clock, monkeypatch):
    event = lab.event
    timers = []

    def observe(point):
        event(point)
        if point == 'ready':
            clock.tick = 540
            clock.handler()
        if point == 'teardown':
            timers.append(clock.armed)

    monkeypatch.setattr(lab, 'event', observe)
    step = lab.enter()
    assert timers == [60] and len(lab.starts) == 1 and len(lab.grids) == 6
    assert 'deadline' in lab.result()['held'] and lab.result()['paid_turns'] == 0
    held_once(lab, step)


@pytest.mark.parametrize('age,limit', [(0, 600), (1500, 300)])
@pytest.mark.parametrize('interrupt', [False, True])
def test_last_sweep_is_timed_and_late_cleanup_cannot_pass(lab, clock, monkeypatch, age, limit, interrupt):
    lab.look = chain.Look(clock.wall - timedelta(seconds=age))
    sweep = rr.sweep
    timers = []

    def observed(root):
        timers.append(clock.armed)
        if len(timers) == 2:
            clock.tick = limit
            if interrupt:
                clock.handler()
        return sweep(root)

    monkeypatch.setattr(rr, 'sweep', observed)
    step = lab.enter()
    assert timers == [limit, limit] and len(lab.starts) == 2
    assert 'deadline' in step.record.hold['reason'] and 'cleanup' in step.record.hold['reason']
    assert not any(body.startswith('Daily release rehearsal') for _, body in lab.messages())
    held_once(lab, step)


@pytest.mark.parametrize('problem', [None, 'offline'])
@pytest.mark.parametrize('elapsed', [59.99, 60, 61])
def test_one_minute_including_both_intents_and_readback(lab, clock, monkeypatch, problem, elapsed):
    lab.problem = problem
    deliver = daily.deliver
    timers = []

    def observed(*args, **kwargs):
        if args[3] == daily.REPORT and not timers:
            timers.append(clock.armed)
            clock.tick += elapsed
        return deliver(*args, **kwargs)

    monkeypatch.setattr(daily, 'deliver', observed)
    step = lab.enter()
    assert timers == [60]
    reports = [to for to, body in lab.messages() if body.startswith('Daily release rehearsal')]
    assert sorted(reports) == ['engineer', 'pike']
    if elapsed >= 60:
        assert 'deadline' in step.record.hold['reason']
    if problem or elapsed >= 60:
        held_once(lab, step)
    else:
        assert step.action == chain.REHEARSED and len(lab.grids) == 6 and len(lab.starts) == 2


def test_recovery_has_only_the_original_remaining_time_and_no_adapter(clock):
    end = clock.wall + timedelta(seconds=4)
    with bounded._settlement(None, None, deadline=end):
        assert clock.armed == 4
    clock.wall = end
    for invalid in (end, None, end.replace(tzinfo=None)):
        with pytest.raises(chain.Declined):
            with bounded._settlement(None, None, deadline=invalid):
                pytest.fail('an expired or unbound report must not post')


def test_recovered_delivery_alarm_declines_without_starting_a_run(lab, clock, monkeypatch):
    def recover(*args, settlement, **kwargs):
        held = NS(stage=chain.HELD, timing=dict(recipients=dict(kwargs['recipients'])))
        patch.setattr(chain, 'read', lambda *args: held)
        with settlement(None, deadline=clock.wall + timedelta(seconds=12)):
            assert clock.armed == 12
            clock.tick += 12
            clock.handler()

    lab_enter = daily.enter
    with monkeypatch.context() as patch:
        patch.setattr(daily, 'enter', recover)
        with pytest.raises(chain.Declined, match='deadline'):
            lab.enter()
    assert daily.enter is lab_enter
    assert not lab.events and not lab.messages()


def test_terminal_recheck_cannot_earn_late_credit(clock):
    budget = bounded.Budget(clock.wall, clock.wall)

    def recheck(result):
        clock.wall += timedelta(seconds=1)

    adapter = NS(claim=object(), budget=budget, validate=recheck)
    with pytest.raises(chain.Declined, match='deadline'):
        with bounded._settlement(adapter, NS(held=None)):
            clock.wall += timedelta(seconds=59)


@pytest.mark.parametrize('match', [False, True])
def test_only_exact_delivery_transition_is_adopted(clock, monkeypatch, match):
    claim, changed = object(), object()
    budget = bounded.Budget(clock.wall, clock.wall)
    adapter = NS(claim=claim, budget=budget, origin=NS(runtime='generated'), candidate=NS(sha256='a' * 64))
    end = clock.wall + timedelta(seconds=40)
    checked = []
    monkeypatch.setattr(chain, 'read', lambda *args: changed)

    def matches(original, current, deadline):
        checked.append((original, current, deadline))
        return match

    monkeypatch.setattr(chain, 'delivery_claim', matches, raising=False)
    clock.tick = 580
    if match:
        with bounded._settlement(adapter, NS(held='held'), deadline=end):
            assert clock.armed == 20 and adapter.claim is changed
    else:
        with pytest.raises(chain.Declined, match='claim differs'):
            with bounded._settlement(adapter, NS(held='held'), deadline=end):
                pytest.fail('a changed claim must not post')
        assert adapter.claim is claim
    assert checked == [(claim, changed, end)]

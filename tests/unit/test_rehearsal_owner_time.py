"""Generated daily Claude runs and injected clocks only. Real journal, saved results and local post intents."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import post, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck.release_rehearsal import Evidence, Result, _report

from .test_release_chain import A, BASELINE, CANDIDATE, CODE, LOOK, ME, alive
from .test_release_daily_rehearsal import CASES, FlakyStore, OTHER, RECIPIENTS, reports, result

ROUTE = chain.Route('claude', 'claude-daily', CASES, frozenset(CASES), 'contract-1', True)


def at(seconds):
    return LOOK.at + timedelta(seconds=seconds)


class Day:
    def __init__(self, runtime):
        self.runtime = runtime
        self.time = self.delivery = self.finish = 0
        self.windows = []
        self.claim = None
        self.store = post.Store(runtime)

    def read(self):
        return chain.read(self.runtime, 'claude', A)

    def run(self, candidate, baseline):
        assert self.claim is None, 'a second spend'
        self.claim = self.read()
        self.time = self.delivery
        evidence = Evidence(self.runtime, 'claude', 'synthetic')
        found = Result(**result('synthetic', (candidate, baseline), str(evidence.folder), program='claude',
                                paid_turns=0, input_limit=0))
        _report(evidence, found, None)
        return found

    @contextmanager
    def settle(self, found, *, deadline):
        self.windows.append((found is None, deadline))
        if found is not None:
            assert chain.delivery_claim(self.claim, self.read(), deadline)
        yield
        if found is not None:
            self.time = self.finish

    def enter(self, *, attempting=False, owner=ME, starts=None, look=LOOK):
        return daily.enter(self.runtime, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=look,
                           run=self.run, contract=lambda: ROUTE.contract, recipients=RECIPIENTS, attempting=attempting,
                           now=lambda: at(self.time), owner=owner, starts=starts or alive(owner), store=self.store,
                           bounded=True, settlement=self.settle)

    def report(self, record, recipients=RECIPIENTS):
        return daily.report_held(self.runtime, record, recipients=recipients, settlement=self.settle,
                                 now=lambda: at(self.time), owner=OTHER, starts=alive(OTHER), store=self.store)

    def check(self, seconds, *, starts=alive(ME, OTHER)):
        return daily.check_owners(self.runtime, 'claude', recipients=RECIPIENTS, now=lambda: at(seconds),
                                  owner=OTHER, starts=starts, store=self.store)


@pytest.fixture
def day(tmp_path):
    return Day(tmp_path)


@pytest.mark.parametrize('claim, delivery, limit', [(0, 10, 70), (20, 595, 620), (1600, 1790, 1800)])
@pytest.mark.parametrize('offset', [-0.001, 0, 0.001])
def test_final_credit_after_settlement_obeys_all_three_bounds(day, claim, delivery, limit, offset):
    day.time, day.delivery, day.finish = claim, delivery, limit + offset
    step = day.enter()
    assert day.windows == [(False, at(limit))]
    assert step.record.timing['delivery_at'] == at(delivery).isoformat()
    if offset < 0:
        assert step.action == chain.REHEARSED
        assert step.record.timing['completed_at'] == at(day.finish).isoformat()
    else:
        assert step.record.stage == chain.HELD
        assert step.record.timing['completed_at'] is None
        assert chain.delivery_key(step.record) in chain.status(day.runtime, 'claude', now=lambda: at(day.time))[0]
    assert day.enter().record.stage == step.record.stage
    assert len(day.store.all()) == 2 and len(day.windows) == 1


def test_expired_before_claim_or_after_cleanup_sends_nothing(day):
    day.time = 1800
    assert day.enter().record.stage == chain.HELD
    assert day.claim is None and day.windows == [] and day.store.all() == []


def test_cleanup_uses_the_claim_clock(day):
    day.delivery = 600
    assert day.enter().record.stage == chain.HELD
    assert day.claim is not None and not day.windows and not day.store.all()


class Cut(post.Store):
    def write(self, message):
        super().write(message)
        raise SystemExit('lost acknowledgement')


@pytest.mark.parametrize('resume', [55, 65, 600])
def test_cut_after_one_send_never_resets_delivery_or_repeats_a_post(day, resume):
    day.delivery = 5
    day.store = Cut(day.runtime)
    with pytest.raises(SystemExit):
        day.enter()
    assert reports(day.runtime) == ['eng-seat']
    day.time = resume
    day.store = post.Store(day.runtime)
    assert day.enter().record.stage == chain.HELD
    assert day.enter().record.stage == chain.HELD
    assert day.read().timing['delivery_at'] == at(5).isoformat()
    if resume < 65:
        assert day.windows == [(False, at(65)), (True, at(65))]
        assert reports(day.runtime) == ['cap-seat', 'eng-seat']
        assert day.read().report['state'] == 'delivered'
    else:
        assert day.windows == [(False, at(65))]
        assert len(day.store.all()) == 1
        assert chain.delivery_key(day.read()) in chain.status(day.runtime, 'claude', now=lambda: at(resume))[0]


@pytest.mark.parametrize('dispatch', [False, True])
def test_saved_completion_wins_before_overdue_even_after_a_cut(day, monkeypatch, dispatch):
    if dispatch:
        day.run = lambda *_: None
    original = chain._durable

    def cut(place, name, value, **kwargs):
        original(place, name, value, **kwargs)
        if name.endswith('.done.json') and ('.report.' in name) == dispatch:
            raise SystemExit('cut after durable completion')

    monkeypatch.setattr(chain, '_durable', cut)
    with pytest.raises(SystemExit):
        day.enter()
    before = day.store.all()
    assert day.check(999)[0].action == (chain.HELD if dispatch else chain.REHEARSED)
    if dispatch:
        assert day.read().report['state'] == 'delivered'
    else:
        assert day.read().timing['completed_at'] == at(0).isoformat()
    assert day.store.all() == before and len(before) == 2


@pytest.mark.parametrize('stage, claim, delivery, end', [
    (chain.REHEARSING, 0, None, 600),
    (chain.REHEARSING, 1700, None, 1800),
    (chain.REHEARSING, 0, 5, 65),
    ('dispatching', 0, 0, 60),
    ('dispatching', 1795, 1795, 1800),
])
def test_busy_alarm_is_strict_durable_and_does_not_take_over(day, stage, claim, delivery, end):
    day.time = claim

    def inspect():
        record = day.read()
        token = (record.owner or record.report['owner'])['token']
        boundary = end + chain.FINISH_SECONDS
        for seconds in [boundary - .001, boundary]:
            assert day.check(seconds)[0].action == 'busy'
        assert not day.store.all()
        day.time = boundary + .001
        day.store = FlakyStore(day.runtime, fail_to='cap-seat')
        assert day.enter(attempting=True, owner=OTHER, starts=alive(ME, OTHER)).action == 'overdue'
        assert len(day.store.all()) == 1
        assert day.check(day.time)[0].action == 'overdue'
        assert day.check(day.time + 1)[0].action == 'overdue'
        assert sorted(m.to for m in day.store.all()) == ['cap-seat', 'eng-seat']
        assert all(token in m.body and stage in m.body and A in m.body for m in day.store.all())
        assert day.read().owner == record.owner and day.read().report == record.report
        raise SystemExit('owner ended')

    @contextmanager
    def during_delivery(*args, **kwargs):
        inspect()
        yield

    if delivery is None:
        day.run = lambda *_: inspect()
    else:
        day.delivery = delivery
        day.settle = during_delivery
        if stage == 'dispatching':
            day.run = lambda *_: None
    with pytest.raises(SystemExit, match='owner ended'):
        day.enter()
    assert day.enter().record.stage == chain.HELD
    assert len(day.store.all()) == 2


def test_claim_and_clock_uncertainty_and_lock_contention_are_distinct(day):
    def unreadable(pid):
        raise OSError('cannot read start')

    def running(*_):
        before = day.read()
        assert day.check(-1)[0].action == 'clock-unknown'
        assert day.check(1000, starts=unreadable)[0].action == 'unknown'
        with chain._locked(day.runtime, 'claude'):
            assert day.check(1000)[0].action == 'lock-busy'
        assert day.read() == before and not day.store.all()
        return None

    day.run = running
    assert day.enter().record.stage == chain.HELD


def test_delivery_transition_is_exact(day):
    day.delivery = day.finish = 5
    day.enter()
    current = replace(day.claim, timing=dict(day.claim.timing, delivery_at=at(5).isoformat()))
    assert chain.delivery_claim(day.claim, current, at(65))
    assert not chain.delivery_claim(day.claim, current, at(66))
    assert not chain.delivery_claim(current, current, at(65))
    for altered in [replace(current, owner=dict(current.owner, pid=300)),
                    replace(current, timing=dict(current.timing, delivery_at=at(-1).isoformat())),
                    replace(current, timing=dict(current.timing, alarms={'rehearsing': 'c' * 32})),
                    replace(current, timing=dict(current.timing, other=True))]:
        assert not chain.delivery_claim(day.claim, altered, at(65))
    assert day.enter(look=chain.Look(at(1))).action == 'mismatch'
    assert day.read().look_at == LOOK.at.isoformat()


def test_a_bounded_claim_cannot_adopt_an_older_entry(day):
    legacy = daily.enter(day.runtime, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                         run=day.run, contract=lambda: ROUTE.contract, recipients=RECIPIENTS, attempting=False,
                         now=lambda: LOOK.at, owner=ME)
    assert legacy.action == chain.REHEARSED and 'timing' not in chain._fields(legacy.record)
    assert day.enter().action == 'mismatch'
    assert day.check(2000) == []


@pytest.mark.parametrize('route', [replace(ROUTE, program='codex', ordinary=True), replace(ROUTE, counted=False)])
def test_ordinary_and_evidence_only_routes_cannot_opt_in_even_before_a_deferred_return(day, route):
    with pytest.raises(daily.Refused, match='does not support bounded rehearsal'):
        daily.enter(day.runtime, route, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                    run=day.run, contract=lambda: route.contract, recipients=RECIPIENTS, attempting=True,
                    owner=ME, bounded=True, settlement=day.settle)
    assert day.claim is None and not (day.runtime / chain.FOLDER).exists()


@pytest.mark.parametrize('resume', [59, 60])
def test_hold_dispatch_preserves_its_first_minute_after_a_cut(day, resume):
    day.run = lambda *_: None
    day.store = Cut(day.runtime)
    with pytest.raises(SystemExit):
        day.enter()
    assert day.read().report['state'] == 'dispatching'
    day.store = post.Store(day.runtime)
    day.time = resume
    day.enter()
    day.enter()
    assert day.read().timing['delivery_at'] == at(0).isoformat()
    assert len(day.store.all()) == (2 if resume < 60 else 1)
    assert day.windows == [(True, at(60))] * (2 if resume < 60 else 1)


def test_a_late_hold_callback_cannot_mark_delivery_complete(day):
    day.run = lambda *_: None

    @contextmanager
    def late(found, *, deadline):
        yield
        day.time = 60

    day.settle = late
    day.enter()
    assert day.read().report['state'] == 'failed'
    assert day.enter().record.report['attempts'] == 1
    assert chain.delivery_key(day.read()) in chain.status(day.runtime, 'claude', now=lambda: at(60))[0]


def test_a_delivery_cannot_continue_into_the_next_recipient_after_expiry(day):
    class Slow(post.Store):
        def write(self, message):
            super().write(message)
            day.time = 60

    day.store = Slow(day.runtime)
    day.finish = 60
    assert day.enter().record.stage == chain.HELD
    assert reports(day.runtime) == ['eng-seat']
    assert day.enter().record.stage == chain.HELD
    assert len(day.store.all()) == 1


@pytest.fixture
def early_hold(day, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('report recovery must not advance, claim or check owners')

    monkeypatch.setattr(chain, 'advance', unexpected)
    monkeypatch.setattr(chain, '_claim', unexpected)
    monkeypatch.setattr(daily, 'check_owners', unexpected)
    timing = dict(recipients=dict(RECIPIENTS), delivery_at=None, completed_at=None, alarms={})
    record = chain.Record(ROUTE.program, CANDIDATE.version, A, LOOK.at.isoformat(), timing=timing)
    with chain._locked(day.runtime, record.program) as place:
        chain._hold(place, record, chain.FOUND, 'the rehearsal was interrupted before its claim')
    return day.read()


def test_report_only_before_identity_needs_no_adapter_or_spend(day, early_hold):
    day.time = 1790
    assert day.report(early_hold, reversed(RECIPIENTS)).action == 'reported'
    saved = day.read()
    assert saved.identity is None and saved.spend == {} and saved.stage == chain.HELD
    assert saved.report == dict(state='delivered', attempts=1, key=chain.delivery_key(early_hold))
    assert saved.timing['delivery_at'] == at(1790).isoformat()
    assert day.report(early_hold).action == 'changed'
    assert day.report(saved).record == saved
    assert day.windows == [(True, at(1800))]
    assert sorted(m.to for m in day.store.all()) == ['cap-seat', 'eng-seat']
    assert all(early_hold.hold['reason'] in m.body for m in day.store.all())


@pytest.mark.parametrize('resume', [59, 60])
def test_report_only_lost_hold_acknowledgement_before_identity(day, early_hold, resume):
    day.store = Cut(day.runtime)
    with pytest.raises(SystemExit):
        day.report(early_hold)
    first, = day.store.all()
    pending = day.read()
    assert pending.report['state'] == 'dispatching'
    day.store = post.Store(day.runtime)
    day.time = resume
    day.report(pending)
    saved = day.read()
    assert day.report(saved).record == saved
    assert saved.spend == {} and saved.timing['delivery_at'] == LOOK.at.isoformat()
    assert first in day.store.all()
    if resume < 60:
        assert saved.report['state'] == 'delivered' and len(day.store.all()) == 2
        assert day.windows == [(True, at(60))] * 2
    else:
        assert saved == pending and day.store.all() == [first]
        assert day.windows == [(True, at(60))]


@pytest.mark.parametrize('partial', [False, True])
@pytest.mark.parametrize('resume', [64, 65])
def test_report_only_after_cut_uses_only_saved_body_and_original_minute(day, monkeypatch, partial, resume):
    def before_intent(*args, **kwargs):
        raise SystemExit('before first intent')

    day.delivery = 5
    with monkeypatch.context() as cut:
        if partial:
            day.store = Cut(day.runtime)
        else:
            cut.setattr(daily, 'deliver', before_intent)
        with pytest.raises(SystemExit):
            day.enter()
        cut.setattr(chain, '_report', lambda *args, **kwargs: None)
        day.store = post.Store(day.runtime)
        assert day.enter().action == chain.HELD
    held = day.read()
    assert held.report is None and held.timing['delivery_at'] == at(5).isoformat()
    original = day.store.all()
    assert len(original) == int(partial)
    day.time = resume
    step = day.report(held)
    saved = day.read()
    assert saved.stage == chain.HELD and saved.spend == held.spend and saved.identity == held.identity
    assert day.report(saved).record == saved
    if resume == 65:
        assert step.action == chain.HELD and saved == held and day.store.all() == original
        assert day.windows == [(False, at(65))]
    else:
        assert step.action == 'reported' and saved.report['state'] == 'delivered'
        assert day.windows == [(False, at(65)), (True, at(65))]
        assert reports(day.runtime) == (['cap-seat', 'eng-seat'] if partial else [])
        messages = day.store.all()
        assert len(messages) == (4 if partial else 2)
        assert sorted(m.to for m in messages if held.hold['reason'] in m.body) == ['cap-seat', 'eng-seat']
        if partial:
            assert original[0] in messages and sum(m.body == original[0].body for m in messages) == 2


def test_report_only_rejects_other_mappings_and_invalid_snapshots(day, early_hold):
    swapped = (('engineering', 'cap-seat'), ('captain', 'eng-seat'))
    assert day.report(early_hold, swapped).action == 'mismatch'
    with pytest.raises(daily.Refused):
        day.report(early_hold, RECIPIENTS[:1])
    for other in (replace(early_hold, program='bad name'), replace(early_hold, digest='short'),
                  replace(early_hold, timing={}), replace(early_hold, hold=None)):
        assert day.report(other).action == 'unreadable'
    for other in (replace(early_hold, timing=None), replace(early_hold, stage=chain.FOUND, hold=None),
                  replace(early_hold, hold=dict(early_hold.hold, stage=chain.COUNTING))):
        assert day.report(other).action == 'mismatch'
    assert day.read() == early_hold and not day.store.all() and not day.windows


@pytest.mark.parametrize('change', ['gone', 'folder', 'stage', 'reason', 'recipients'])
def test_report_only_requires_the_same_locked_record(day, early_hold, change):
    folder = chain.folder(day.runtime, early_hold.program)
    with chain._locked(day.runtime, early_hold.program) as place:
        assert day.report(early_hold).action == 'busy'
        if change == 'gone':
            (place / f'{A}.json').unlink()
        elif change == 'stage':
            chain._write(place, replace(early_hold, stage=chain.FOUND, hold=None))
        elif change == 'reason':
            chain._write(place, replace(early_hold, hold=dict(early_hold.hold, reason='other hold')))
        elif change == 'recipients':
            pairs = dict(RECIPIENTS, captain='other-seat')
            chain._write(place, replace(early_hold, timing=dict(early_hold.timing, recipients=pairs)))
    if change == 'folder':
        folder.rename(folder.with_name('moved'))
    before = day.read()
    assert day.report(early_hold).action == 'changed'
    assert day.read() == before and folder.exists() == (change != 'folder')
    assert not day.windows and not day.store.all()

"""A person's seat's own fresh start, asked with no counted handoff, is decided within its bound (Service.own_fresh_*).

It waits for its quiet moment as ever, but never past OWN_FRESH_SECONDS after its created_at. Its first handling at or
past that moment refuses it at once, before any pane or record is read, in the one fixed answer; a pass that began
before it and reaches it before its act is refused unapplied too, on every route of the request (after its handoff,
by the asking turn's rule, a dead pane, no record). Nothing is applied after the deadline, the request is answered once
and never claimed again, and the other refusals, a restart request and a counted start keep their own rules. Stand-in
seats only (test_restart_input_proof's), no live program; the quiet reading is stood in where a test names the wait,
and Service.handoff_quiet's own split is tested from states."""

from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import idle, post, recovery, relaunch_intent, request_queue
from quarterdeck.service import OWN_FRESH_LATE, OWN_FRESH_SECONDS, OWN_FRESH_WAITED, QUEUE_REFUSAL, Service

from .test_restart_input_proof import queue_own_fresh, stand_in

BOUND = timedelta(seconds=OWN_FRESH_SECONDS)
PIKE = "refused: the seat's queue cannot be read; nothing was applied"
LATE = OWN_FRESH_LATE.format(seat='worker', bound=OWN_FRESH_SECONDS)


def waited(reason):
    return OWN_FRESH_WAITED.format(seat='worker', bound=OWN_FRESH_SECONDS, reason=reason)


@pytest.fixture(autouse=True)
def no_caller(monkeypatch):
    monkeypatch.delenv('QD_SEAT', raising=False)


class World:
    """A person's seat with its own handoff posted, its own fresh start request filed at T0, a service whose clock,
    person reading, quiet reading and act the test sets (the act left real with ``real``)."""

    WORDS = {'queue-unknown': "the seat's queue cannot be read", 'queued': 'an input is queued in the seat',
             'turn-open': 'own fresh start after its handoff waits for the turn in progress',
             'delivery': 'a delivery to the seat is not confirmed', 'box': 'the box is not proved empty and idle'}

    def __init__(self, tmp_path, monkeypatch, *, resume=False, real=False):
        self.monkeypatch, self.real = monkeypatch, real
        self.r = stand_in(tmp_path, monkeypatch, human=True)
        self.store = post.Store(self.r.ship.runtime)
        self.t0 = post.now()
        self.clock = self.t0 - timedelta(minutes=1)
        monkeypatch.setattr(post, 'now', lambda: self.clock)
        self.handoff = self.store.new('order', 'worker', 'worker', 'Synthetic handoff of the seat to itself')
        self.clock = self.t0
        if resume:
            monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
                pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
            self.path = request_queue.enqueue(self.r.ship.runtime, 'relaunch', dict(
                seat='worker', resume=True, release=True, caller='worker',
                origin=request_queue.launch_binding(self.r.seat)), name='worker-restart')
        else:
            self.path = queue_own_fresh(self.r, monkeypatch, release=True)
        self.created = request_queue.metadata(self.path)['created_at']
        self.waits = ['queue-unknown']
        self.acts = []
        self.person = (self.t0 - timedelta(minutes=5)).isoformat()
        self.svc = self.service()

    def service(self):
        svc = Service(self.r.ship, self.r.seat.tmux)
        self.monkeypatch.setattr(svc, 'seat', lambda _: self.r.seat)
        self.monkeypatch.setattr(svc, 'relaunch_person_input', lambda seat: {'at': self.person})
        self.monkeypatch.setattr(svc, 'handoff_quiet', self.quiet)
        if not self.real:
            self.monkeypatch.setattr(svc, 'relaunch', self.relaunch)
        return svc

    def quiet(self, seat, state, hold, **kwargs):
        wait = self.waits.pop(0) if len(self.waits) > 1 else self.waits[0]
        if callable(wait):
            wait = wait()
        return None if wait is None else (wait, self.WORDS[wait])

    def relaunch(self, seat, resume, **kwargs):
        self.acts.append(kwargs.get('deadline'))
        return 'worker started fresh (synthetic act)'

    def at(self, seconds):
        self.clock = self.t0 + timedelta(seconds=seconds)

    def pass_(self, seconds=None):
        if seconds is not None:
            self.at(seconds)
        self.svc.requests()

    def done(self):
        answer = self.path.with_suffix('.done')
        return answer.read_text() if answer.exists() else None

    def waiting(self):
        return request_queue.metadata(self.path).get('waiting', {}).get('dimension') if self.path.exists() else None

    def close(self):
        self.svc.ledger.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.close()


def test_the_deadline_is_the_requests_own_created_at_plus_the_bound(world):
    w = world
    data = {**request_queue.load(w.path), **request_queue.metadata(w.path)}
    assert Service.own_fresh_deadline(data, True) == w.t0 + BOUND
    assert Service.own_fresh_deadline(data, False) is None, 'another caller has its own rule'
    assert Service.own_fresh_deadline({**data, 'resume': True}, True) is None, 'a restart is not bounded here'
    for created in (None, 'not a time', w.t0.replace(tzinfo=None).isoformat()):
        assert Service.own_fresh_deadline({**data, 'created_at': created}, True) is None


def test_repeated_passes_inside_the_bound_wait_and_never_move_it(world):
    w = world
    for seconds in (1, 20, 45, 89.999):
        w.pass_(seconds)
        assert w.done() is None and w.waiting() == 'queue-unknown' and w.acts == []
        assert not w.path.with_suffix('.claimed').exists(), 'the claim is cleared between passes'
        assert request_queue.metadata(w.path)['created_at'] == w.created, 'no claim or pass moves it'


@pytest.mark.parametrize('wait', ['queue-unknown', 'queued', None])
def test_the_first_dispatch_at_the_deadline_refuses_in_pikes_words_whatever_the_queue_reads(world, wait):
    w = world
    w.pass_(30)
    w.waits = [wait]  # None: the queue would read clear now
    w.pass_(OWN_FRESH_SECONDS)  # the boundary itself decides
    assert QUEUE_REFUSAL == PIKE and w.done() == PIKE + '\n'
    assert w.acts == [] and not w.path.exists() and not w.path.with_suffix('.claimed').exists()
    assert not w.r.live['killed'], 'nothing was applied'


def test_an_expired_dispatch_reads_no_pane_and_no_record(world, monkeypatch):
    w = world
    w.pass_(30)
    monkeypatch.setattr(idle, 'reading', lambda *a, **k: pytest.fail('an expensive reading past the deadline'))
    monkeypatch.setattr(w.r.seat, 'pane', lambda: pytest.fail('a pane read past the deadline'))
    w.waits = [lambda: pytest.fail('a quiet reading past the deadline')]
    w.pass_(OWN_FRESH_SECONDS + 1)
    assert w.done() == PIKE + '\n' and w.acts == []


def test_expiry_is_answered_once_and_never_claimed_again(world):
    w = world
    w.pass_(OWN_FRESH_SECONDS + 1)
    first = w.done()
    w.waits = [None]
    for seconds in (OWN_FRESH_SECONDS + 2, OWN_FRESH_SECONDS + 600):
        w.pass_(seconds)
    assert w.done() == first == PIKE + '\n' and w.acts == []
    assert not list((w.r.ship.runtime / 'requests').glob('worker-fresh.json'))
    assert not list((w.r.ship.runtime / 'requests').glob('worker-fresh.claimed'))


def test_a_queue_that_clears_before_the_deadline_lets_the_start_go_on_with_its_deadline(world):
    w = world
    w.waits = ['queue-unknown', None]
    w.pass_(10)
    w.pass_(60)
    assert w.acts == [w.t0 + BOUND] and w.done().startswith('worker started fresh')


@pytest.mark.parametrize('found, words', [
    (None, LATE), ('queue-unknown', PIKE), ('queued', PIKE),
    ('box', waited('the box is not proved empty and idle')), ('delivery', waited('a delivery to the seat is not confirmed')),
])
def test_a_reading_that_crosses_the_deadline_is_refused_unapplied_and_names_its_wait(world, found, words):
    w = world

    def slow():  # the reading began before the deadline and ends after it
        w.at(OWN_FRESH_SECONDS + 5)
        return found
    w.waits = [slow]
    w.pass_(OWN_FRESH_SECONDS - 10)
    assert w.acts == [] and w.done() == words + '\n'


def test_a_restarted_service_reads_the_same_deadline(world):
    w = world
    w.pass_(30)
    w.close()
    w.svc = w.service()
    w.pass_(OWN_FRESH_SECONDS - 1)
    assert w.done() is None
    w.pass_(OWN_FRESH_SECONDS)
    assert w.done() == PIKE + '\n'


def test_later_person_input_keeps_its_own_refusal_before_the_deadline(world):
    w = world
    w.pass_(30)
    w.person = (w.t0 + timedelta(seconds=40)).isoformat()
    w.pass_(60)
    assert "superseded by the person's later input" in w.done() and PIKE not in w.done()


def test_a_closed_handoff_keeps_its_own_refusal_before_the_deadline(world):
    w = world
    w.pass_(30)
    w.store.new('report', 'worker', 'worker', 'Synthetic close of the handoff', re=w.handoff.id)
    w.pass_(60)
    assert 'closed before its fresh start applied' in w.done()


def test_a_cancelled_request_is_never_decided_later(world):
    w = world
    w.pass_(30)
    request_queue.cancel(w.r.ship.runtime, 'worker', w.path.stem)
    before = w.done()
    w.pass_(OWN_FRESH_SECONDS + 1)
    assert w.done() == before and PIKE not in (before or '') and w.acts == []


def test_the_refusal_tells_no_held_turn(world, monkeypatch):
    w = world
    told, original = [], post.Store.new

    def recorded(self, *a, **k):
        told.append(a)
        return original(self, *a, **k)
    monkeypatch.setattr(post.Store, 'new', recorded)
    w.pass_(30)
    w.pass_(OWN_FRESH_SECONDS + 1)
    assert w.done() == PIKE + '\n' and not [a for a in told if 'was not applied' in str(a)]


def test_an_own_restart_request_is_not_bounded(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, resume=True)
    try:
        w.waits = ['queue-unknown']
        w.pass_(30)
        w.pass_(OWN_FRESH_SECONDS + 600)
        assert w.done() is None and w.path.exists(), 'a restart keeps waiting as before'
    finally:
        w.close()


# -- the asking turn's own rule, where the person's input is not classified ------------------------------------

def fallback(w, monkeypatch, shape):
    """The person's input unclassified, so the asking turn's own rule decides; its reading SHAPE'd from the
    stand-in's own."""
    w.person = None
    state, _ = idle.reading(w.r.seat, explicit=True, relaunch=True)
    monkeypatch.setattr(idle, 'reading', lambda *a, **k: shape(state))


def test_the_asking_turn_rules_wait_is_bounded(world, monkeypatch):
    w = world
    fallback(w, monkeypatch, lambda state: (replace(state, turn_open=True, completed_turns=()), None))
    w.pass_(30)
    assert w.waiting() == 'turn-open' and w.done() is None
    w.pass_(OWN_FRESH_SECONDS + 1)
    assert w.done() == PIKE + '\n' and w.acts == []


def test_the_asking_turn_rules_late_apply_is_refused_unapplied(world, monkeypatch):
    w = world

    def closed(state):
        last = state.completed_turns[-1]
        ending = replace(last, timed=True, started=w.t0 - timedelta(seconds=1), ended=w.t0 + timedelta(seconds=1))
        w.at(OWN_FRESH_SECONDS + 3)  # the reading itself crosses the deadline
        return replace(state, turn_open=False, last_input_at=w.t0 - timedelta(seconds=1),
                       completed_turns=(*state.completed_turns[:-1], ending)), None
    fallback(w, monkeypatch, closed)
    w.pass_(OWN_FRESH_SECONDS - 20)
    assert w.acts == [] and w.done() == LATE + '\n'


# -- the dead pane, and the last point before the act ---------------------------------------------------------

def test_a_dead_panes_recovery_hold_across_the_deadline_never_starts_it(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, real=True)
    try:
        w.r.live['pane'] = None
        monkeypatch.setattr(recovery, 'held', lambda seat: 'synthetic recovery hold')
        monkeypatch.setattr(relaunch_intent, 'section', lambda *a, **k: pytest.fail('the act began'))
        w.pass_(30)
        assert w.waiting() == 'recovery' and w.done() is None
        w.pass_(OWN_FRESH_SECONDS + 1)
        assert w.done() == PIKE + '\n'
    finally:
        w.close()


def test_the_act_reads_the_deadline_once_more_before_anything_begins(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, human=True)
    r.live['pane'] = None  # nothing to read: the next step would be the act
    monkeypatch.setattr(relaunch_intent, 'section', lambda *a, **k: pytest.fail('the act began past its deadline'))
    svc = Service(r.ship, r.seat.tmux)
    try:
        svc.request_wait = ('box', 'synthetic')
        answer = Service._relaunch(svc, r.seat, False, deadline=post.now() - timedelta(seconds=1))
        assert answer == LATE and svc.request_wait is None
    finally:
        svc.ledger.close()


def test_an_unread_queue_is_its_own_wait_and_queued_input_keeps_its_own(tmp_path, monkeypatch):
    from .test_queue_hold_passes import unrecorded_waits
    r = stand_in(tmp_path, monkeypatch)
    state = unrecorded_waits(r)
    svc = Service(r.ship, r.seat.tmux)
    try:
        monkeypatch.setattr(svc, 'runtime', r.ship.runtime)
        quiet = lambda reading, **kw: svc.handoff_quiet(r.seat, reading, None, **kw)  # noqa: E731
        unknown = replace(state, queue_error='task notification queue unresolved')
        assert quiet(unknown, unrecorded=True) == ('queue-unknown', "the seat's queue cannot be read")
        assert quiet(replace(unknown, queued=(*state.queued, 'Synthetic typed'))) == (
            'queue-unknown', "the seat's queue cannot be read"), 'what an unread queue lists is unproved'
        assert quiet(replace(state, queued=(*state.queued, 'Synthetic typed')), unrecorded=True) == (
            'queued', 'an input is queued in the seat'), 'queued typing keeps its own hold'
    finally:
        svc.ledger.close()

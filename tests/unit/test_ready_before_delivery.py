"""A ready fresh start runs at the first pass on which its seat is proved at rest, before the next held delivery.

An explicit fresh-ready that reaches its arm inside the seat's own open turn can find a screen it cannot read: before
this change the attestation was refused on that alone, stayed unarmed, nothing armed it again, a manual qd fresh was
told 'ready', and once the hold ended the next delivery spent the handoff. Here an arm refused only on a screen that
could not be read, within the seat's own delivery hold, waits: the compaction duty decides it again on every pass,
arms it on the first reading at rest after its turn, and the gate starts it on that same pass, carrying every held
post. The hold's own deadline bounds the wait. A closed turn that the record itself proves at rest (no call open,
nothing queued) is rest beside a working sign the screen does not measure; the sign stays unknown, and a screen that
shows work or cannot be read keeps its hold. An armed start that its gate holds is named with that hold, never
'ready'. Every other refusal, stale turn and gate stays as it was. Everything runs through the real service pass,
compaction tick and delivery hold, on synthetic records (tests.compaction_shapes), synthetic names and a synthetic
clock, with times relative to the case's own start.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, idle, post, recovery
from quarterdeck.harness.base import Screen
from quarterdeck.ship import ShipError

from .test_crew_ready_at_break import clearance, crew, desk_lines, posted, threshold, to_ship  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

UNREAD = 'working state unknown'
SCREEN_UNREAD = 'screen unknown'
UNREADABLE = 'synthetic unread form'  # a screen whose form is not read at all (Screen.unknown)


def screen(w, monkeypatch, *, working='record', box='', unknown=None):
    """The seat's screen from now on: its working sign unread (None), legible busy (True), or as its record says;
    UNKNOWN marks the whole screen unread, which no record lifts."""
    def read(_):
        sign = w.seat.harness.state(w.source[0].path).turn_open if working == 'record' else working
        return Screen('synthetic', box, working=sign, unknown=unknown)
    monkeypatch.setattr(w.seat.harness, 'screen', read)


def unreadable(w, monkeypatch):
    """A screen that cannot be read at all: its working sign unread and its form unknown."""
    screen(w, monkeypatch, working=None, unknown=UNREADABLE)


def journal(w):
    return compaction.load(w.runtime, w.seat.name)


def hold(w):
    return delivery_hold.load(w.runtime, w.seat.name)


def deadline(w):
    return datetime.fromisoformat(hold(w)['until'])


def manual_words(w):
    """What a manual qd fresh on the same handoff is told of the compaction journal (handoff_refresh.compaction_hold)."""
    return handoff_refresh.compaction_hold(w.runtime, w.seat.name)


UNFINISHED = 'its compaction record holds unfinished work'
OPEN_TURN = 'its turn is open or its record cannot be read'
SCREEN_HOLDS = 'its screen cannot be read, or shows a turn'


def act_refusal(request, reason):
    """The counted act's whole refusal for this crew seat, as its first check words it (handoff_refresh.first_check),
    built here from the fixture's seat name and the request, never read back from the code under test."""
    return f'refused: worker: not started fresh on request {request.id}: {reason}; nothing was ended'


def lifecycle_component(w, request, hand):
    """The lifecycle hold alone, as the counted threshold route consults it near its end (handoff_refresh._check):
    with that route's own published set, the threshold request and its handoff. It proves this component only: _check
    decides an open turn and the screen before it, and passes it the acting and a takeover besides."""
    return handoff_refresh.lifecycle_hold(w.seat, published=(request.to_json(), hand.to_json()))


def counted_decision(w):
    """The counted manual fresh start's own read-only decision, as qd fresh's verdict reaches it (Seat._fresh_verdict):
    the selection (explicit_handoff), then the act's first check (handoff_refresh.first_check) with an acting that
    names the selected handoff, a direct caller. ((request, handoff, owner) or None, the act's whole first refusal,
    as first_check returns it, or None).
    Nothing is claimed, saved or spent."""
    from types import SimpleNamespace as Acting
    store = post.Store(w.runtime)
    candidate, why = handoff_refresh.explicit_handoff(w.seat, store)
    if candidate is None:
        return None, why
    order, handoff, evidence = candidate
    acting = Acting(request=None, handoff=handoff.id, counted_record=None, direct=True)
    _, refused = handoff_refresh.first_check(Acting(runtime=w.runtime), w.seat, w.seat.name, order.id, store,
                                             acting=acting)
    return (order.id, handoff.id, evidence['owner']), refused


def housekeeping(w, request, hand):
    """Right after the arm the readiness report is in the store, but its intent is still in the journal. The counted
    route's first decision is the open turn, before any lifecycle hold; its lifecycle component alone says unfinished
    publication. The next pass, still inside the open turn, clears the intents (recover): the first decision is still
    the open turn, and the lifecycle component now gives the readiness's own state, which it returns."""
    data = journal(w)
    report = post.Message.from_json(data['attestation']['report'])
    assert data['attestation']['report'] in data['intents'] and w.store.get(report.id) == report
    assert counted_decision(w) == ((request.id, hand.id, 'compaction'), act_refusal(request, OPEN_TURN)), \
        'the first decision: its turn'
    assert lifecycle_component(w, request, hand) == UNFINISHED, 'the component alone, before housekeeping'
    w.svc.compactions()
    assert journal(w)['intents'] == [] and w.store.get(report.id) == report and not w.calls
    assert counted_decision(w) == ((request.id, hand.id, 'compaction'), act_refusal(request, OPEN_TURN)), \
        'still its turn after it'
    assert handoff_refresh.records(w.runtime) == [], 'the checks spend no use'
    return lifecycle_component(w, request, hand)


def explicit_waiting(w, monkeypatch, *, read=unreadable):
    """The sequence up to the wait: the threshold request, the handoff, the clean report and the ready report in the
    seat's own open turn, then the explicit arm through the service's own answer while the working sign cannot be read
    (READ sets the screen). Returns (request, handoff, clean report, the service's answer)."""
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    clean = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    act = compaction.prepare_ready(w.seat, request.id, hand.id)  # fresh-ready --at-break: the ready report
    read(w, monkeypatch)
    said = w.svc.answer(dict(kind='fresh-ready', seat=w.seat.name, **act))
    return request, hand, clean, said


def unmeasured(w, monkeypatch):
    """A legible screen whose working sign is not measured: box empty, nothing queued, its form read."""
    screen(w, monkeypatch, working=None)


def end_turn(w):
    w.source[0].result()
    w.source[0].finish()


def delivery_paths(w, monkeypatch):
    """The ordinary delivery walk and the between-duty drain, in a pass's order, each recording what it would deliver
    to the seat (Attempts.undelivered, the one read both make); nothing is typed (Service._due answers no)."""
    seen = {'walk': [], 'drain': []}
    real, route = w.svc.attempts.undelivered, ['walk']

    def spy(store, seat, **kwargs):
        found = real(store, seat, **kwargs)
        if seat == w.seat.name and not kwargs.get('for_launch'):
            seen[route[0]].append([message.id for message in found])
        return found
    monkeypatch.setattr(w.svc.attempts, 'undelivered', spy)
    monkeypatch.setattr(w.svc, '_due', lambda message, seat: False)

    def run():
        route[0] = 'walk'
        w.svc.deliveries()
        route[0] = 'drain'
        w.svc.delivery_ready = True
        w.svc.filed_recipients = {w.seat.name: None}
        w.svc.drain_deliveries()
        return seen
    return run


# --- 1: the first proved rest before the held delivery -----------------------------------------------------------

@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_the_first_proved_rest_starts_before_the_next_delivery_on_its_own_handoff(crew, monkeypatch):
    """The request, the handoff, the clean and ready reports, then the arm inside the open turn, refused only on a
    screen it cannot read; an ordinary post from another crew seat filed while it waits; the turn's end, the screen
    still unread at the next pass; at rest a minute later. The start runs on the first pass at rest, after that pass's
    delivery walk and drain have held the post, on its own handoff, once, carrying the post open."""
    w = crew
    request, hand, clean, said = explicit_waiting(w, monkeypatch)
    assert not said.startswith('refused:') and said.startswith(f'readiness waits for its screen to read at rest ({UNREAD})')
    data = journal(w)
    intent = data['attestation']
    assert data['ready'] is None and intent['waiting']['word'] == UNREAD and 'refused' not in intent
    assert intent['waiting']['until'] == hold(w)['until'] == intent['wait_until'], 'the hold\'s own deadline'
    assert 'break' not in data or data['break'] is None, 'nothing is refused, so nobody is told it was'

    words = housekeeping(w, request, hand)  # a pass still inside the turn: the clearance route skips the attestation
    assert hand.id in words and f'waits for its screen to read at rest ({UNREAD})' in words
    assert 'the ship starts it on the first pass that reads it so' in words and 'is ready' not in words
    assert journal(w)['attestation']['waiting']['word'] == UNREAD and journal(w).get('clearance') is None

    w.clock.offset += timedelta(seconds=3)
    answer = w.store.new('order', 'systems', w.seat.name, 'Synthetic later work')  # an ordinary crew post
    assert delivery_hold.holds(w.runtime, w.store, w.seat.name, answer, now=post.now()), 'held for the successor'
    assert journal(w)['attestation'] is not None, 'a held arrival releases nothing'

    end_turn(w)
    w.clock.offset += timedelta(seconds=12)
    w.svc.compactions()  # the turn has ended, its screen still unread: no record lifts an unread screen
    data = journal(w)
    assert data['ready'] is None and data['attestation']['waiting']['word'] == SCREEN_UNREAD and not w.calls
    assert to_ship(w) == [] and handoff_refresh.records(w.runtime) == [], 'no wake, no use, nothing spent'
    assert data['reserved'] == hand.id and hand.id not in data['used']
    # The timed closure, the screen still holding: the counted route's first decision is its screen, before any hold.
    assert counted_decision(w) == ((request.id, hand.id, 'compaction'), act_refusal(request, SCREEN_HOLDS))
    assert handoff_refresh.records(w.runtime) == [] and not w.calls
    assert compaction.valid_binding(w.seat, journal(w), compaction.current(w.seat)[1],
                                    journal(w)['attestation']['binding']), 'the held post never staled it'

    paths = delivery_paths(w, monkeypatch)
    w.clock.offset += timedelta(seconds=60)  # the screen reads at rest
    screen(w, monkeypatch)
    seen = paths()
    assert seen['walk'] and seen['drain'], 'both delivery paths read the seat on this pass'
    assert all(answer.id not in found for found in seen['walk'] + seen['drain']), 'neither path offers the post'
    assert post.now() < deadline(w)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'started on the first pass at rest'
    assert hand in w.carried[-1] and answer in w.carried[-1], 'on its own handoff, carrying the held post open'
    assert answer.id not in w.svc.attempts.latest(), 'never attempted on the ended conversation'
    [use] = handoff_refresh.records(w.runtime)
    assert (use['order'], use['handoff'], use['phase']) == (request.id, hand.id, 'done')
    assert request.at < hand.at < clean.at and to_ship(w) == []
    for _ in range(3):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'one start on one handoff'


def test_a_legible_busy_screen_and_a_second_unread_reading_at_the_gate_keep_a_clearance_waiting(crew, monkeypatch):
    """The separate clearance-only route: refused at its turn's end only on an unread screen, it waits instead of
    being withdrawn. A legible busy screen later does not arm it, whatever the record proves: work on the screen is
    measured contrary evidence. A screen at rest for the arm and unread again at the gate's own reading sends it back
    to waiting before any use or notice. The first pass whose readings are both at rest starts it once."""
    w = crew
    request = threshold(w)
    hand, report = clearance(w, request)
    unreadable(w, monkeypatch)
    w.source[0].finish()
    w.svc.compactions()
    data = journal(w)
    assert data['attestation']['form'] == 'clearance' and data['attestation']['waiting']['word'] == SCREEN_UNREAD
    assert data['ready'] is None and data['clearance']['handoff'] == hand.id and to_ship(w) == []

    screen(w, monkeypatch, working=True)  # legible, but a turn is drawn: never armed on it
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] is None and data['attestation']['waiting']['word'] == compaction.BUSY and not w.calls

    real, mode = compaction.rearm_waiting, {'working': False, 'unknown': None}
    monkeypatch.setattr(w.seat.harness, 'screen',
                        lambda _: Screen('synthetic', '', working=mode['working'], unknown=mode['unknown']))

    def rest_then_unread(*args, **kwargs):
        mode.update(working=False, unknown=None)
        real(*args, **kwargs)
        mode.update(working=None, unknown=UNREADABLE)  # the gate's own reading, after the arm on this same pass
    monkeypatch.setattr(compaction, 'rearm_waiting', rest_then_unread)
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] is None and data['attestation']['form'] == 'clearance', 'waits again, never withdrawn'
    assert data['attestation']['waiting']['word'] == SCREEN_UNREAD and data['reserved'] == hand.id
    assert not w.calls and handoff_refresh.records(w.runtime) == [] and not desk_lines(w) and to_ship(w) == []

    monkeypatch.setattr(compaction, 'rearm_waiting', real)
    mode.update(working=False, unknown=None)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    for _ in range(2):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh']


def test_an_explicit_arm_whose_gate_reads_unread_stays_armed_and_starts_on_the_next_pass(crew, monkeypatch):
    w = crew
    _, hand, _, _ = explicit_waiting(w, monkeypatch)
    end_turn(w)
    real, mode = compaction.rearm_waiting, {'working': False, 'unknown': None}
    monkeypatch.setattr(w.seat.harness, 'screen',
                        lambda _: Screen('synthetic', '', working=mode['working'], unknown=mode['unknown']))

    def rest_then_unread(*args, **kwargs):
        mode.update(working=False, unknown=None)
        real(*args, **kwargs)
        mode.update(working=None, unknown=UNREADABLE)
    monkeypatch.setattr(compaction, 'rearm_waiting', rest_then_unread)
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] == data['attestation']['binding'] and 'refused' not in data['attestation']
    assert data['reason'] == compaction.UNSETTLED.format(word=SCREEN_UNREAD)
    assert not w.calls and handoff_refresh.records(w.runtime) == [] and to_ship(w) == []
    words = manual_words(w)
    assert 'is armed and held at its gate' in words and SCREEN_UNREAD in words and hand.id in words
    assert 'is ready' not in words
    mode.update(working=False, unknown=None)
    monkeypatch.setattr(compaction, 'rearm_waiting', real)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh']


# --- 3: a refused arm, the manual decision and the untaken deadline, read from the one journal ---------------------

def test_the_wait_ends_unarmed_at_its_deadline_told_once_and_explained(crew, monkeypatch):
    w = crew
    request, hand, _, _ = explicit_waiting(w, monkeypatch)
    end_turn(w)
    w.svc.compactions()
    until = deadline(w)
    w.clock.pin(until + timedelta(seconds=1))
    screen(w, monkeypatch)  # at rest, but after the deadline
    words = manual_words(w)
    assert f'until {until.isoformat()} and was not armed' in words and 'nothing starts it by itself' in words
    w.svc.compactions()
    data = journal(w)
    assert data['attestation']['refused'] == f'readiness refused: {SCREEN_UNREAD}'
    assert 'waiting' not in data['attestation']
    assert data['ready'] is None and not w.calls and handoff_refresh.records(w.runtime) == []
    [told] = to_ship(w)
    assert SCREEN_UNREAD in told.body and request.id in told.body and hand.id in told.body
    assert f'was refused ({SCREEN_UNREAD})' in manual_words(w)
    for _ in range(2):
        w.svc.compactions()
    assert to_ship(w) == [told] and not w.calls, 'told once, never tried again'


def test_a_changed_hold_never_moves_the_deadline(crew, monkeypatch):
    w = crew
    explicit_waiting(w, monkeypatch)
    end_turn(w)
    data = hold(w)
    original = data['until']
    data['until'] = (datetime.fromisoformat(original) + timedelta(minutes=30)).isoformat()
    delivery_hold.save(w.runtime, w.seat.name, data)
    w.clock.pin(datetime.fromisoformat(original) + timedelta(seconds=1))
    assert delivery_hold.in_force(w.runtime, w.store, w.seat.name) is not None, 'the changed hold still stands'
    screen(w, monkeypatch)
    w.svc.compactions()
    intent = journal(w)['attestation']
    assert intent['wait_until'] == original and intent['refused'] == f'readiness refused: {UNREAD}'
    assert not w.calls and len(to_ship(w)) == 1


def test_another_arm_word_while_waiting_is_refused_once_as_before(crew, monkeypatch):
    w = crew
    explicit_waiting(w, monkeypatch)
    end_turn(w)
    screen(w, monkeypatch)
    held = recovery.held
    monkeypatch.setattr(recovery, 'held', lambda seat: True)
    w.svc.compactions()
    monkeypatch.setattr(recovery, 'held', held)
    data = journal(w)
    assert data['attestation']['refused'] == 'readiness refused: recovery held' and data['ready'] is None
    [told] = to_ship(w)
    assert 'recovery held' in told.body
    assert 'was refused (recovery held)' in manual_words(w)
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and to_ship(w) == [told], 'a refusal never becomes a start'


def test_a_later_turn_while_waiting_is_stale_as_before(crew, monkeypatch):
    w = crew
    explicit_waiting(w, monkeypatch)
    end_turn(w)
    w.svc.compactions()
    w.source[0].begin('Synthetic next task')  # a new input: the attested turn is no longer the last
    screen(w, monkeypatch, working=True)
    w.svc.compactions()
    data = journal(w)
    assert data['attestation'] is None and data['ready'] is None and data['reserved'] is None
    assert data['reason'] == 'readiness stale; prepare a new handoff and renew readiness'
    assert not w.calls and not data.get('break'), 'stale, never refused or told by the wait'


def test_a_start_that_fails_after_the_wait_is_spent_and_never_retried(crew, monkeypatch):
    w = crew
    explicit_waiting(w, monkeypatch)
    end_turn(w)
    w.svc.compactions()
    assert handoff_refresh.records(w.runtime) == [], 'the wait spends nothing'

    def fails(resume=True, *, observation=None, target=None):
        w.calls.append('failed start')
        raise ShipError('synthetic start failure')
    monkeypatch.setattr(w.seat, '_up', fails)
    screen(w, monkeypatch)
    for _ in range(4):
        w.svc.compactions()
    assert w.calls == ['down', 'failed start'], 'never a second start'
    [use] = handoff_refresh.records(w.runtime)
    assert use['phase'] == 'failed'


@pytest.mark.parametrize('route', ['explicit', 'clearance'])
def test_without_its_hold_an_unread_screen_refuses_as_before(crew, monkeypatch, route):
    """No hold in force for its request and handoff: no wait. The explicit arm is refused on its unread screen and told
    once. Cancelling the hold also removes the clearance's proof of posting, so the clearance is refused on that, before
    any screen check, withdrawn and told once. Neither starts later."""
    w = crew
    request = threshold(w)
    if route == 'explicit':
        w.source[0].call()
        hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
        act = compaction.prepare_ready(w.seat, request.id, hand.id)
        delivery_hold.cancel(w.runtime, w.seat.name)
        screen(w, monkeypatch, working=None)
        with pytest.raises(ShipError, match=f'readiness cannot arm with queue/composer/recovery uncertainty: {UNREAD}'):
            w.svc.answer(dict(kind='fresh-ready', seat=w.seat.name, **act))  # answered 'refused:' as before
        assert journal(w)['attestation']['refused'] == f'readiness refused: {UNREAD}'
        end_turn(w)
    else:
        hand, _ = clearance(w, request)
        delivery_hold.cancel(w.runtime, w.seat.name)
        unreadable(w, monkeypatch)
        w.source[0].finish()
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] is None and 'waiting' not in (data['attestation'] or {})
    if route == 'clearance':
        assert data['attestation'] is None and data['reserved'] == hand.id
    [told] = to_ship(w)
    if route == 'explicit':
        assert UNREAD in told.body
    else:
        assert 'its handoff and clearance are not proved posted from this turn' in told.body
        assert SCREEN_UNREAD not in told.body, 'the posting refusal comes before the screen check'
    screen(w, monkeypatch)
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and to_ship(w) == [told]


def test_a_cancelled_wait_releases_its_readiness_and_never_starts(crew, monkeypatch):
    """fresh-ready --cancel while the readiness waits: released like any readiness, never armed later, nobody told
    it was refused, and nothing holds a manual fresh start on its account."""
    w = crew
    _, hand, _, _ = explicit_waiting(w, monkeypatch)
    compaction.disarm(w.seat, 'readiness cancelled; handoffs remain open')
    data = journal(w)
    assert data['attestation'] is None and data['ready'] is None
    end_turn(w)
    screen(w, monkeypatch)
    for _ in range(3):
        w.svc.compactions()
    assert not w.calls and handoff_refresh.records(w.runtime) == [] and not journal(w).get('break')
    [alert] = to_ship(w)  # the ordinary manual alert of a threshold seat with nothing armed, once; no refusal wake
    assert 'choose the idle break' in alert.body and 'refused' not in alert.body
    assert not isinstance((journal(w).get('attestation') or {}).get('waiting'), dict)
    assert manual_words(w) is None or hand.id not in manual_words(w)


# --- 2: a closed turn beside a working sign the screen does not measure ------------------------------------------

@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_closed_turn_the_record_proves_at_rest_starts_beside_an_unmeasured_working_sign(crew, monkeypatch):
    """Inside its open turn the record cannot prove rest, so an unmeasured working sign leaves the arm waiting. Once
    the record shows the turn closed by its timed completion, no call open and nothing queued, that proof is rest:
    the first pass arms it and the gate starts it, carrying the post held meanwhile. The sign itself stays unknown."""
    w = crew
    request, hand, _, said = explicit_waiting(w, monkeypatch, read=unmeasured)
    assert said.startswith(f'readiness waits for its screen to read at rest ({UNREAD})')
    assert not compaction.record_rest(compaction.current(w.seat)[1]), 'an open turn proves no rest'
    w.clock.offset += timedelta(seconds=3)
    answer = w.store.new('order', 'systems', w.seat.name, 'Synthetic later work')
    end_turn(w)
    reading = compaction.current(w.seat)[1]
    assert compaction.record_rest(reading) and reading.state.pending_tools == () and reading.state.queued == ()
    assert w.seat.harness.screen(None).working is None, 'the screen still does not measure its working sign'
    w.clock.offset += timedelta(seconds=12)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'started on the first pass the record proves at rest'
    assert hand in w.carried[-1] and answer in w.carried[-1]
    [use] = handoff_refresh.records(w.runtime)
    assert (use['order'], use['handoff'], use['phase']) == (request.id, hand.id, 'done')
    for _ in range(2):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_an_earlier_unresolved_call_leaves_rest_unproved_and_the_unknown_stays_unknown(crew, monkeypatch):
    """The turn closes while the call the record opened in it has no result: the record cannot prove rest, the screen
    does not measure its working sign, and neither reading proves it. The readiness keeps waiting in its first word
    and is refused once at its deadline; nothing is started on the unknown."""
    w = crew
    request, hand, _, _ = explicit_waiting(w, monkeypatch, read=unmeasured)
    w.source[0].finish()  # its end, without its call's result
    assert not compaction.record_rest(compaction.current(w.seat)[1])
    for _ in range(3):
        w.clock.offset += timedelta(seconds=20)
        w.svc.compactions()
        data = journal(w)
        assert data['ready'] is None and data['attestation']['waiting']['word'] == UNREAD and not w.calls
    assert to_ship(w) == []
    w.clock.pin(deadline(w) + timedelta(seconds=1))
    w.svc.compactions()
    data = journal(w)
    assert data['attestation']['refused'] == f'readiness refused: {UNREAD}' and data['ready'] is None
    [told] = to_ship(w)
    assert UNREAD in told.body and hand.id in told.body and request.id in told.body
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and to_ship(w) == [told] and handoff_refresh.records(w.runtime) == []


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_screen_that_shows_work_holds_a_turn_the_record_proves_closed(crew, monkeypatch):
    """Measured contrary evidence: the record proves the turn closed, but the screen shows work. It waits on that
    word and is never armed on it; once the screen stops showing work, with its sign unmeasured, it starts once."""
    w = crew
    explicit_waiting(w, monkeypatch, read=unmeasured)
    end_turn(w)
    screen(w, monkeypatch, working=True)
    assert compaction.record_rest(compaction.current(w.seat)[1])
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] is None and data['attestation']['waiting']['word'] == compaction.BUSY and not w.calls
    unmeasured(w, monkeypatch)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_composer_beside_an_unmeasured_sign_is_lifted_by_the_proved_counted_reply_and_starts_once(crew, monkeypatch):
    """The record proves rest and the screen leaves its working sign unmeasured, with text in the composer. The
    carriage proves the seat's own counted reply in this turn (the existing lift for waiting input): it arms, the gate
    passes, and exactly one start carries its handoff."""
    w = crew
    _, hand, _, _ = explicit_waiting(w, monkeypatch, read=unmeasured)
    end_turn(w)
    screen(w, monkeypatch, working=None, box='synthetic typed')
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    assert not journal(w).get('break') and to_ship(w) == []
    for _ in range(2):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_composer_beside_an_unmeasured_sign_without_its_lift_is_refused_once_and_never_starts(crew, monkeypatch):
    """The same reading, but the counted reply's proof fails on its own account: the publication evidence of its
    reply is not found (delivery_hold.publication). The record's proof of rest lifts the unmeasured sign alone, never
    the composer: the waiting readiness is refused once in its word, told once, and nothing starts."""
    w = crew
    request, hand, _, _ = explicit_waiting(w, monkeypatch, read=unmeasured)
    end_turn(w)
    screen(w, monkeypatch, working=None, box='synthetic typed')
    monkeypatch.setattr(delivery_hold, 'publication', lambda *args, **kwargs: None)
    w.svc.compactions()
    data = journal(w)
    assert data['attestation']['refused'] == 'readiness refused: composer not empty' and data['ready'] is None
    [told] = to_ship(w)
    assert 'composer not empty' in told.body and request.id in told.body and hand.id in told.body
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and to_ship(w) == [told] and handoff_refresh.records(w.runtime) == []


def crossing(w, monkeypatch, moment):
    """The screen at rest, and the clock moved to MOMENT during the waiting readiness's own reading of it, once: the
    reading the arm decides on (compaction._arm_reading, called by rearm_waiting with the screen it has just read, and
    by the first arm's _arm_locked) returns only after MOMENT, so the pass began inside the wait and proves rest at
    MOMENT. The hold and the deadline are read again after it, at the decision, as before."""
    screen(w, monkeypatch, working=False)
    real, done = compaction._arm_reading, []

    def read(*args, **kwargs):
        found = real(*args, **kwargs)
        if not done:
            done.append(moment)
            w.clock.pin(moment)
        return found
    monkeypatch.setattr(compaction, '_arm_reading', read)
    return done


@pytest.mark.parametrize('route', ['explicit', 'clearance'])
@pytest.mark.parametrize('crossed', [True, False], ids=['crossed', 'last-valid'])
def test_a_deadline_crossed_during_the_screen_reading_arms_nothing(crew, monkeypatch, route, crossed):
    """Both waiting routes. The pass begins before the deadline and its screen reads at rest, but the clock passes
    the deadline during that reading: the hold and the deadline are checked again at the decision, so it is refused
    once in its last word, with no use and no start. The same pass whose reading ends a second before the deadline is
    the last valid one: it arms, and the gate starts it once."""
    w = crew
    if route == 'explicit':
        request, hand, _, _ = explicit_waiting(w, monkeypatch)
        end_turn(w)
    else:
        request = threshold(w)
        hand, _ = clearance(w, request)
        unreadable(w, monkeypatch)
        w.source[0].finish()
    w.svc.compactions()
    data = journal(w)
    assert data['ready'] is None and data['attestation']['waiting']['word'] == SCREEN_UNREAD
    until = deadline(w)
    w.clock.pin(until - timedelta(seconds=2))
    assert post.now() < until
    read = crossing(w, monkeypatch, until + timedelta(seconds=1) if crossed else until - timedelta(seconds=1))
    w.svc.compactions()
    assert read, 'the waiting readiness read its screen on this pass'
    if not crossed:
        assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
        [use] = handoff_refresh.records(w.runtime)
        assert (use['order'], use['handoff'], use['phase']) == (request.id, hand.id, 'done')
        return
    data = journal(w)
    assert data['ready'] is None and not w.calls and handoff_refresh.records(w.runtime) == []
    if route == 'explicit':
        assert data['attestation']['refused'] == f'readiness refused: {SCREEN_UNREAD}'
    else:
        assert data['attestation'] is None and data['reserved'] == hand.id
    [told] = to_ship(w)
    assert SCREEN_UNREAD in told.body and hand.id in told.body
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and to_ship(w) == [told] and handoff_refresh.records(w.runtime) == []


def test_the_record_proof_lifts_the_unmeasured_working_sign_alone():
    """The arm's words and the wait's words with and without the record's own proof of rest: only the unmeasured
    working sign gives way; an unread screen, a box, a whole screen unknown, recovery and work shown keep theirs."""
    state = SimpleNamespace(queue_error=None, queued=())

    def shown(working=False, box='', unknown=None):
        return SimpleNamespace(working=working, box=box, queued=0, unknown=unknown, interruption=None, starting=False)
    arm = compaction.arm_uncertainty
    assert arm(state, False, shown(working=None)) == UNREAD
    assert arm(state, False, shown(working=None), rested=True) is None
    assert arm(state, False, None, rested=True) == 'composer unreadable'
    assert arm(state, False, shown(working=None, box='synthetic'), rested=True) == 'composer not empty'
    assert arm(state, False, shown(working=None, unknown='synthetic'), rested=True) == SCREEN_UNREAD
    assert arm(state, True, shown(working=None), rested=True) == 'recovery held'
    assert compaction.settling(shown(working=None)) == UNREAD
    assert compaction.settling(shown(working=None), rested=True) is None
    assert compaction.settling(shown(working=True), rested=True) == compaction.BUSY
    assert compaction.settling(None, rested=True) == 'composer unreadable'
    assert compaction.settling(shown(working=None, unknown='synthetic'), rested=True) == SCREEN_UNREAD
    assert compaction.record_rest(SimpleNamespace(complete=False, state=None)) is False


# --- 4: the threshold request in the one form, and one posted before it -------------------------------------------

@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_the_ordinary_refresh_keeps_its_identity_check_on_a_threshold_request_and_takes_a_canonical_one(crew):
    """The ship's own threshold request is posted in the one form, with the fixed subject: the ordinary refresh
    decision takes it as its exact request, and with no report on it yet refuses for that report alone. A threshold
    request in a form posted before it, with no subject, still gets the canonical identity refusal, unchanged; a
    canonical Systems request with the fixed subject passes that same identity check (control). None is described as
    ready, and no check starts or spends anything."""
    w = crew
    request = threshold(w)
    assert (request.kind, request.sender, request.to, request.subject) == ('order', post.SHIP, w.seat.name,
                                                                           handoff_refresh.SUBJECT)
    assert handoff_refresh.ship_request(request) == 'threshold'
    found, why = handoff_refresh.check(w.svc, w.seat, request.id, w.store)
    assert found is None
    assert why == f'{request.id} has 0 reports; exactly one, from {w.seat.name} to ship, counts'
    earlier = w.store.new('order', post.SHIP, w.seat.name, compaction.THRESHOLD_BODY)
    assert compaction.threshold_form(earlier) and earlier.subject is None
    found, why = handoff_refresh.check(w.svc, w.seat, earlier.id, w.store)
    assert found is None
    assert why == f'{earlier.id} is not a request to {w.seat.name} with the subject "{handoff_refresh.SUBJECT}"'
    canonical = w.store.new('order', 'systems', w.seat.name, 'Synthetic request', subject=handoff_refresh.SUBJECT)
    _, control = handoff_refresh.check(w.svc, w.seat, canonical.id, w.store)
    assert control is not None and 'with the subject' not in control and 'is ready' not in control
    assert not w.calls and handoff_refresh.records(w.runtime) == []


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_subjectless_threshold_request_starts_by_its_own_route_once_without_a_canonical_retry(crew, monkeypatch):
    """The threshold request in its real shape, its handoff, the clean report and the ready report, the arm inside the
    open turn beside an unmeasured working sign, a manual look while it waits, then the turn's end. The threshold
    route itself makes progress: one use of its own request and handoff, one successor, no other request. What the
    operator sees never calls the waiting readiness ready, and no refusal is counted as a start."""
    w = crew
    request, hand, clean, said = explicit_waiting(w, monkeypatch, read=unmeasured)
    assert request.subject == handoff_refresh.SUBJECT and request.sender == post.SHIP
    assert handoff_refresh.ship_request(request) == 'threshold'
    reports = [reply for reply in w.store.replies(request) if reply.kind == 'report']
    assert clean in reports and len(reports) == 2, 'the clean report beside the ready report'
    assert not said.startswith('refused:') and 'waits for its screen' in said
    words = housekeeping(w, request, hand)
    assert f'waits for its screen to read at rest ({UNREAD})' in words and hand.id in words
    assert 'the ship starts it on the first pass that reads it so' in words and 'is ready' not in words
    _, why = handoff_refresh.check(w.svc, w.seat, request.id, w.store)
    # The ordinary refresh takes the one form as its exact request, and its one-report check stands: the clean report
    # and the ready report are two, so it starts nothing; the threshold's own route is the one that progresses.
    assert why == f'{request.id} has 2 reports; exactly one, from {w.seat.name} to ship, counts', why
    assert handoff_refresh.records(w.runtime) == [] and not w.calls, 'a refusal is no start'
    end_turn(w)
    unmeasured(w, monkeypatch)
    # The timed closure beside the unmeasured sign, before the pass: the counted route reads its own screen, which
    # does not show rest, and refuses on that before any hold; the automatic route's record proof is its own.
    assert counted_decision(w) == ((request.id, hand.id, 'compaction'), act_refusal(request, SCREEN_HOLDS))
    assert handoff_refresh.records(w.runtime) == [] and not w.calls
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    [use] = handoff_refresh.records(w.runtime)
    assert (use['order'], use['handoff'], use['phase']) == (request.id, hand.id, 'done')
    assert to_ship(w) == [], 'nothing refused, nobody told it was'
    for _ in range(2):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'one successor'


# --- 5: an armed start that its gate holds ------------------------------------------------------------------------

def tools_unknown(w, monkeypatch):
    """The shared idle proof as it reads a record that still lists earlier calls it cannot settle: tools unknown, with
    no second witness (idle.reading's own hold, kept while UNKNOWN['on']). Everything else is read as it is."""
    real, unknown = idle.reading, {'on': True}

    def proof(seat, **kwargs):
        found = real(seat, **kwargs)
        if not unknown['on'] or seat.name != w.seat.name:
            return found
        held = idle.Hold('tools-unknown', idle.REASONS['tools-unknown'])
        if kwargs.get('observe') is not None:
            kwargs['observe']('record', state=found.state, hold=held)
        return idle.Reading(found.state, held, idle.RECORD)
    monkeypatch.setattr(idle, 'reading', proof)
    return unknown


@pytest.mark.parametrize('crew', ['claude'], indirect=True)
@pytest.mark.parametrize('ending', ['arm-before-end', 'arm-after-end', 'never-settles'])
def test_an_armed_start_its_gate_holds_is_named_and_starts_once_at_first_proved_rest(crew, monkeypatch, ending):
    """The threshold request in the one form, the handoff, the clean report and the ready report, the arm on
    either side of the turn's timed end: armed. Its gate then finds the tools unknown on every pass (the record
    lists calls it cannot settle and no second witness reads them): held, with that hold named, never 'ready', the
    post filed meanwhile held by the delivery walk and the drain, and nothing inferred from the record's silence.
    On the last pass before the deadline the record settles and it starts once, carrying the post; where it never
    settles, the deadline passes untaken and nothing starts on the unknown."""
    w = crew
    request = threshold(w)
    assert request.subject == handoff_refresh.SUBJECT and handoff_refresh.ship_request(request) == 'threshold'
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    clean = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    act = compaction.prepare_ready(w.seat, request.id, hand.id)
    reports = [reply for reply in w.store.replies(request) if reply.kind == 'report']
    assert clean in reports and len(reports) == 2, 'the ready report beside the clean one'
    screen(w, monkeypatch)  # busy while the turn is open, at rest once it ends
    if ending == 'arm-after-end':
        end_turn(w)
    said = w.svc.answer(dict(kind='fresh-ready', seat=w.seat.name, **act))
    if ending != 'arm-after-end':
        end_turn(w)
    data = journal(w)
    assert not said.startswith('refused:') and data['ready'] == data['attestation']['binding'], 'armed'

    unknown = tools_unknown(w, monkeypatch)
    w.clock.offset += timedelta(seconds=5)
    answer = w.store.new('order', 'systems', w.seat.name, 'Synthetic later work')
    assert delivery_hold.holds(w.runtime, w.store, w.seat.name, answer, now=post.now())
    paths = delivery_paths(w, monkeypatch)
    rows = len(w.source[0].rows)
    for _ in range(3):
        w.clock.offset += timedelta(seconds=30)
        seen = paths()
        w.svc.compactions()
        data = journal(w)
        assert data['ready'] is not None and data['manual'].startswith(compaction.GATE_UNKNOWN) and not w.calls
        assert data['reason'] == data['manual'], 'the precise standing hold: tools unknown at the gate'
    assert len(w.source[0].rows) == rows, 'no new row in its record, and nothing inferred from that'
    assert all(answer.id not in found for found in seen['walk'] + seen['drain'])
    words = manual_words(w)
    assert 'is armed and held at its gate' in words and 'execution unknown' in words and hand.id in words
    assert 'is ready' not in words, 'a manual fresh start is told the hold, never a bare ready'
    assert handoff_refresh.records(w.runtime) == [] and not journal(w).get('break'), 'held, never refused or spent'

    if ending == 'never-settles':
        w.clock.pin(deadline(w) + timedelta(seconds=1))
        paths()
        for _ in range(2):
            w.svc.compactions()
        assert not w.calls and handoff_refresh.records(w.runtime) == []
        assert delivery_hold.in_force(w.runtime, w.store, w.seat.name) is None, 'its deadline passed untaken'
        assert 'is ready' not in (manual_words(w) or '')
        return
    w.clock.pin(deadline(w) - timedelta(seconds=5))  # the last pass before the deadline: the record settles
    unknown['on'] = False
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1] and answer in w.carried[-1]
    assert answer.id not in w.svc.attempts.latest(), 'never delivered to the ended conversation'
    [use] = handoff_refresh.records(w.runtime)
    assert (use['order'], use['handoff'], use['phase']) == (request.id, hand.id, 'done')
    for _ in range(2):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'no second start on the same handoff'

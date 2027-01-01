"""The explicit counted fresh start of a person's seat (qd refresh on the request, or qd fresh, on the seat's counted
posting of its handoff) sets aside the earlier launches' own unfinished background work exactly as the automatic
counted decision does, under exactly the same positive conditions, and nothing looser (generated Claude rows and
stand-in readings only; no live process or record is read).

The full route runs the desk-shaped history of test_counted_earlier_launches on the explicit counted route: the same
request, record, launch history, census and re-armed registered watch, with the seat's counted posting stood in (its
filing and same-turn proofs are test_counted_reply's). The parts are read on stand-ins: the route's one predicate, the
adapter's counted execution reading with its set-aside, the set-aside's registered watch binding, and the service's
execution recheck.
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import counted_reply, door, handoff_refresh, post
from quarterdeck.harness import claude
from quarterdeck.harness.types import Screen
from tests.contract import test_claude_own_watch as forms
from tests.unit.test_counted_earlier_launches import (SHIP, at, census, counted_state, desk_shape, history, prepared,
                                                      task, tool)
from tests.unit.test_refresh_own_watch import refresh  # noqa: F401 - the fixture, by its name

BACKGROUND = "the ship cannot prove that the remaining tools are this seat's own background work"


# -- the full route ---------------------------------------------------------------------------------------------------

def posted(refresh, monkeypatch, *, approval=None, posted_reply=True):  # noqa: F811 - the fixture is passed in
    """The seat's counted posting of its handoff, stood in: explicit_handoff selects the request and its handoff, and
    the posting's own proofs (counted_reply.current, same_turn) pass. The screen is a real idle reading (an empty box
    read, not working, not starting, at no question), as the explicit route reads it. Returns the explicit act."""
    handoff = refresh.seat.newest_handoff()
    selected = (refresh.order, handoff, dict(owner='desk', at=handoff.at.isoformat()))
    monkeypatch.setattr(handoff_refresh, 'explicit_handoff', lambda *args, **kwargs: (selected, None))
    monkeypatch.setattr(counted_reply, 'current', lambda *args, **kwargs: True)
    monkeypatch.setattr(counted_reply, 'same_turn', lambda *args, **kwargs: True)
    screen = Screen('', box='', working=False)  # the real idle reading: read empty box, not starting, no question
    monkeypatch.setattr(door.Door, 'screen', lambda _: screen)
    return SimpleNamespace(request=None, handoff=handoff.id, counted_record=None, metadata={},
                           posted_reply=posted_reply, approval=approval)


@SHIP
def test_the_desk_shaped_history_passes_the_explicit_counted_check(refresh, monkeypatch):  # noqa: F811
    """qd fresh or qd refresh on the seat's counted posting. There is no approval variant of this positive path: the
    approval route starts the ship's sole systems seat, a crew seat, on its bound compaction request and reserved
    reply (counted_approval), while this route takes a person's seat on the ship's counted request and no threshold
    (handoff_refresh._counted_route). An approval act on a person's seat is refused by the approval checks later in
    the check, whatever its filing."""
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch)
    actual, handoff = refresh('armed', watched_request=True, edit=desk_shape(), acting=acting)
    assert actual == (handoff, None)
    registered = at(8)
    assert acting.counted_aside and all(item.inbox_watch_started != registered for item in acting.counted_aside)
    assert all(item in acting.proved_tools for item in acting.counted_aside)


@SHIP
def test_the_same_history_holds_on_the_explicit_route_without_its_counted_posting(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch, posted_reply=False)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=desk_shape(), acting=acting)
    assert actual is None and reason


def test_a_persons_own_request_is_never_the_explicit_earlier_route(refresh, monkeypatch):  # noqa: F811
    history(refresh)
    census(monkeypatch, refresh)
    acting = posted(refresh, monkeypatch)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=desk_shape(), acting=acting)
    assert actual is None and reason


@SHIP
@pytest.mark.parametrize('case', ['second-watch', 'teardown-format-1', 'later-turn', 'watch-beside-the-registered-one'])
def test_every_unproved_part_holds_on_the_explicit_route(refresh, monkeypatch, case):  # noqa: F811
    label = (refresh.seat.ship.runtime.parent, 'quill')
    extra = {'second-watch': ((610, '611', 300, label, (None, None)),)}.get(case, ())
    prepared(refresh, monkeypatch, extra=extra, **({'teardown': 1} if case == 'teardown-format-1' else {}))
    edit = desk_shape(later=case == 'later-turn',
                      now=('qd inbox --wait' if case == 'watch-beside-the-registered-one'
                           else 'sh /synthetic/wrapper.sh'))
    acting = posted(refresh, monkeypatch)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=edit, acting=acting)
    assert actual is None and reason


@SHIP
def test_a_changed_registration_after_the_set_aside_holds(refresh, monkeypatch):  # noqa: F811
    from quarterdeck import inbox_watch
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch)
    real = inbox_watch.unoffered_registration
    reads = []

    def registration(seat, launch):
        found = real(seat, launch)
        reads.append(found)
        return dict(found, generation='c' * 32) if found is not None and len(reads) > 2 else found

    monkeypatch.setattr(inbox_watch, 'unoffered_registration', registration)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=desk_shape(), acting=acting)
    assert actual is None and reason


# -- the route's one predicate ----------------------------------------------------------------------------------------

def route(**changes):
    seat = SimpleNamespace(session=SimpleNamespace(human=changes.pop('human', True)))
    order = SimpleNamespace(re=changes.pop('re', None), sender=changes.pop('sender', post.SHIP),
                            body=changes.pop('body', handoff_refresh.request_text(True)))
    report = changes.pop('report', SimpleNamespace(to=post.SHIP))
    options = dict(automatic=False, acting=SimpleNamespace(handoff='ord-synthetic-handoff', posted_reply=True),
                   requested=None, explicit='ord-synthetic-handoff', posted=True, standalone=False, threshold=False,
                   measured_human=True)
    options.update(changes)
    return handoff_refresh._earlier_route(seat, order, report, **options)


def test_the_explicit_counted_route_and_the_automatic_one_alone_take_the_proof():
    assert route()
    # A shape check of the predicate alone: no approval act reaches it on a person's seat (see the desk-shaped test).
    assert route(acting=SimpleNamespace(handoff='ord-synthetic-handoff', posted_reply=True, approval='synthetic'))
    assert route(automatic=True, acting=None, explicit=None, posted=False)


@pytest.mark.parametrize('changes', [
    dict(posted=False), dict(explicit='ord-synthetic-other'), dict(acting=None, explicit=None, posted=False),
    dict(automatic=True), dict(requested={'issuer': 'synthetic-issuer'}), dict(human=False), dict(sender='operator'),
    dict(body='another request'), dict(re='ord-synthetic-parent'), dict(report=SimpleNamespace(to='desk')),
    dict(report=None), dict(threshold=True), dict(standalone=True), dict(measured_human=False),
], ids=['unposted', 'another-handoff', 'plain', 'automatic-with-an-act', 'systems-request', 'crew-seat',
        'persons-request', 'other-text', 're-something', 'report-elsewhere', 'no-report', 'threshold', 'self-release',
        'unmeasured'])
def test_every_other_route_or_condition_takes_nothing(changes):
    assert not route(**changes)


# -- the adapter's counted execution reading --------------------------------------------------------------------------

LAUNCH = SimpleNamespace(at=at(-5).isoformat())
COMPLETE = SimpleNamespace(ends_newline=True, skipped=())


def tools():
    old, registered = tool(task('toolu_Old', -20)), tool(task('toolu_Rearm', 8, watch=True))
    return old, registered


def marked(state):
    object.__setattr__(state, '_refresh_background', state.active_tools)
    return state


def full():
    old, registered = tools()
    return marked(claude._ClaudeState(turn_open=False, active_tools=(old, registered), pending_tools=('Bash', 'Bash')))


def view_of(state):
    return SimpleNamespace(tools_known=True, state=lambda **kwargs: state)


def keep_registered(observed):
    rest = observed.active_tools[1:]
    return replace(observed, active_tools=rest, pending_tools=tuple(item.name for item in rest)), None


def test_without_the_set_aside_an_earlier_launchs_shell_holds_as_today():
    state = full()
    assert claude._counted_execution_refusal(view_of(state), COMPLETE, state, LAUNCH) == BACKGROUND


def test_the_set_aside_leaves_only_this_launchs_registered_watch_to_judge():
    state = full()
    assert claude._counted_execution_refusal(view_of(state), COMPLETE, state, LAUNCH, keep_registered) is None


@pytest.mark.parametrize('fault', ['refused', 'unmarked', 'kept-old', 'changed'])
def test_the_set_aside_holds_on_doubt_in_the_execution_reading(fault):
    state = full()
    observed = state
    set_aside = keep_registered
    if fault == 'refused':
        def set_aside(observed):
            return observed, 'synthetic refusal'
    elif fault == 'unmarked':
        observed = claude._ClaudeState(turn_open=False, active_tools=state.active_tools, pending_tools=('Bash', 'Bash'))
    elif fault == 'kept-old':
        def set_aside(observed):
            return replace(observed, active_tools=observed.active_tools[:1], pending_tools=('Bash',)), None
    elif fault == 'changed':
        old, registered = tools()
        observed = marked(claude._ClaudeState(turn_open=False, active_tools=(registered,), pending_tools=('Bash',)))
    why = claude._counted_execution_refusal(view_of(observed), COMPLETE, state, LAUNCH, set_aside)
    assert why is not None
    if fault == 'refused':
        assert why == 'synthetic refusal'


# -- the set-aside's registered watch binding -------------------------------------------------------------------------

REGISTRATION = dict(generation='a' * 32, watch=f'197 {forms.stamp(8.5)}', previous=at(-5).isoformat())


def aside_seat():
    return SimpleNamespace(harness=claude.ClaudeHarness())


def binding(monkeypatch, found=REGISTRATION, why=None):
    bound = dict(call='toolu_Rearm', task='task-toolu_Rearm', called_at=at(8).isoformat(),
                 acknowledged_at=at(8.1).isoformat())
    monkeypatch.setattr(handoff_refresh, '_registered_binding',
                        lambda *args, **kwargs: (found, None if why else bound, frozenset(), why))


def test_the_set_aside_sets_aside_the_proved_own_tools_and_never_the_registered_watch(monkeypatch):
    binding(monkeypatch)
    old, registered = tools()
    state = counted_state([old, registered])
    kept = []
    aside = handoff_refresh._counted_aside(aside_seat(), LAUNCH, None, object(), kept, REGISTRATION)
    rest, why = aside(None, state, (state.active_tools, (old,)))
    assert why is None and rest.active_tools == (registered,) and kept == [(old,)]
    rest, why = aside(None, state, (state.active_tools, (old, registered)))
    assert why is not None and rest is state and kept == [(old,)]


@pytest.mark.parametrize('fault', ['binding', 'registration', 'projection'])
def test_the_set_aside_holds_without_the_same_exact_registered_watch_binding(monkeypatch, fault):
    binding(monkeypatch, **{'binding': dict(why='synthetic: no exact acknowledgement'),
                            'registration': dict(found=dict(REGISTRATION, generation='c' * 32))}.get(fault, {}))
    old, registered = tools()
    state = counted_state([old, registered])
    kept = []
    aside = handoff_refresh._counted_aside(aside_seat(), LAUNCH, None, object(), kept, REGISTRATION)
    counted = None if fault == 'projection' else (state.active_tools, (old,))
    rest, why = aside(None, state, counted)
    assert why is not None and rest is state and kept == []


# -- the service's execution recheck ----------------------------------------------------------------------------------

def recheck_seat():
    launch = SimpleNamespace(at=at(-5).isoformat())
    return SimpleNamespace(harness=claude.ClaudeHarness(), launched=lambda: launch)


def test_the_execution_recheck_sets_aside_exactly_the_proved_tools():
    old, registered = tools()
    state = claude._ClaudeState(turn_open=False, active_tools=(old, registered), pending_tools=('Bash', 'Bash'))
    seat = recheck_seat()
    assert (counted_reply.independent_hold(seat, state, proved_tools=state.active_tools)
            == counted_reply.BACKGROUND_UNPROVED)
    assert counted_reply.independent_hold(seat, state, proved_tools=state.active_tools, aside=(old,)) is None
    projected = replace(state, active_tools=(old,), pending_tools=('Bash',))  # the idle projection, watch removed
    assert counted_reply.independent_hold(seat, projected, proved_tools=state.active_tools, aside=(old,)) is None


@pytest.mark.parametrize('fault', ['missing-now', 'missing-proved', 'another-tool', 'pending-unmatched'])
def test_the_execution_recheck_holds_when_the_tools_changed(fault):
    old, registered = tools()
    other = tool(task('toolu_Other', -12))
    active, proved = (old, registered), (old, registered)
    pending = ('Bash', 'Bash')
    if fault == 'missing-now':
        active = (registered,)
        pending = ('Bash',)
    elif fault == 'missing-proved':
        proved = (registered,)
    elif fault == 'another-tool':
        active = (old, other, registered)
        pending = ('Bash', 'Bash', 'Bash')
    elif fault == 'pending-unmatched':
        pending = ('Bash',)
    state = claude._ClaudeState(turn_open=False, active_tools=active, pending_tools=pending)
    assert counted_reply.independent_hold(recheck_seat(), state, proved_tools=proved,
                                          aside=(old,)) == counted_reply.BACKGROUND_UNPROVED


def test_the_recheck_without_a_set_aside_is_unchanged():
    registered = tools()[1]
    state = claude._ClaudeState(turn_open=False, active_tools=(registered,), pending_tools=('Bash',))
    assert counted_reply.independent_hold(recheck_seat(), state, proved_tools=state.active_tools) is None


# == a machine restart's settled notice on the explicit counted route (parity with the automatic decision) ===========
#
# The explicit counted act on the seat's counted posting decides again on the settled notice exactly where the
# automatic decision does (handoff_refresh._settle_pass, _counted_route): the ordinary pass first, the settled pass only
# after a refusal on exactly the notice, on the same launch and record; what the admitting pass proved is published on
# the act by that pass alone; the adapter's counted execution reading and the service's execution recheck read the same
# settled reading again, or hold.

from quarterdeck.harness import claude_restart  # noqa: E402
from quarterdeck.harness.claude_background import STOPPED_RESUME  # noqa: E402

from tests.unit.test_restart_settlement import (RESTART_CALL, decisions, restart_shape,  # noqa: E402
                                                stand_in_proof)


def settle_route(**changes):
    seat = SimpleNamespace(session=SimpleNamespace(human=changes.pop('human', True)))
    order = SimpleNamespace(re=changes.pop('re', None), sender=changes.pop('sender', post.SHIP),
                            body=changes.pop('body', handoff_refresh.request_text(True)))
    report = changes.pop('report', SimpleNamespace(to=post.SHIP))
    options = dict(automatic=False, acting=SimpleNamespace(handoff='ord-synthetic-handoff', posted_reply=True),
                   requested=None, explicit='ord-synthetic-handoff', posted=True, standalone=False, threshold=False)
    options.update(changes)
    return handoff_refresh._counted_route(seat, order, report, **options)


def test_the_settlement_takes_both_counted_routes_of_a_persons_seat_and_no_measurement_of_it():
    assert settle_route()
    assert settle_route(automatic=True, acting=None, explicit=None, posted=False)
    # A shape check of the predicate alone: no approval act reaches it on a person's seat (see the desk-shaped test).
    assert settle_route(acting=SimpleNamespace(handoff='ord-synthetic-handoff', posted_reply=True, approval='words'))


@pytest.mark.parametrize('changes', [
    dict(posted=False), dict(explicit='ord-synthetic-other'), dict(acting=None, explicit=None, posted=False),
    dict(automatic=True), dict(requested={'issuer': 'synthetic-issuer'}), dict(human=False), dict(sender='operator'),
    dict(body='another request'), dict(re='ord-synthetic-parent'), dict(report=SimpleNamespace(to='desk')),
    dict(report=None), dict(threshold=True), dict(standalone=True),
], ids=['unposted', 'another-handoff', 'plain', 'automatic-with-an-act', 'systems-request', 'crew-seat',
        'persons-request', 'other-text', 're-something', 'report-elsewhere', 'no-report', 'threshold', 'self-release'])
def test_no_other_route_or_condition_settles(changes):
    assert not settle_route(**changes)


def test_the_earlier_launches_proof_is_the_same_route_on_a_measured_seat_alone():
    import inspect
    assert settle_route() and route() and not route(measured_human=False)
    assert '_counted_route(' in inspect.getsource(handoff_refresh._earlier_route)


@pytest.mark.parametrize(('automatic', 'acting', 'requested', 'explicit', 'expected'), [
    (True, None, None, None, True),
    (False, SimpleNamespace(handoff='ord-h', posted_reply=True), None, 'ord-h', True),
    (False, SimpleNamespace(handoff='ord-h', posted_reply=False), None, 'ord-h', False),
    (False, SimpleNamespace(handoff='ord-h'), None, 'ord-h', False),
    (False, SimpleNamespace(handoff='ord-h', posted_reply=True), 'synthetic-request', 'ord-h', False),
    (False, SimpleNamespace(handoff='ord-h', posted_reply=True), None, 'ord-other', False),
    (True, SimpleNamespace(handoff='ord-h', posted_reply=True), None, 'ord-h', False),
    (False, None, None, None, False),
], ids=['automatic', 'explicit-counted', 'unposted', 'no-posting', 'requested', 'another-handoff',
        'automatic-with-an-act', 'plain'])
def test_check_decides_again_on_a_counted_routes_own_shape_alone(automatic, acting, requested, explicit, expected):
    assert handoff_refresh._settle_pass(automatic, acting, requested, explicit) is expected


# -- check's two passes on the explicit counted act, stood in --------------------------------------------------------

NOTICE_READING = dict(launch=('%1', 1, 'synthetic-at'), record='synthetic-record', identity=(1, 2, 3, 4),
                      queue_error=STOPPED_RESUME)
SETTLEMENT = 'synthetic settlement'


def two_passes(monkeypatch, *, ordinary, settled, acting, reading=NOTICE_READING):
    """handoff_refresh.check on the explicit counted ACT, each pass of _check stood in: the ordinary pass refuses with
    ORDINARY (None admits) and publishes its own proved tools; the settled pass admits where SETTLED is 'admits' and
    publishes its own proved tools, set-aside and settlement. Returns (found, why, passes)."""
    passes = []

    def decide(service, seat, order_id, store, *, evidence, pass_out, settle_notice=None, settled=None,
               observed=None, **options):
        assert options['acting'] is acting and options['explicit'] == acting.handoff
        assert acting.counted_aside == () and acting.restart_settlement is None, 'each pass starts with none'
        if settle_notice is None:
            passes.append('ordinary pass')
            observed.update(reading)
            pass_out.update(proved_tools=('ordinary tools',), counted_aside=('ordinary aside',))
            return ('synthetic handoff', None) if ordinary is None else (None, ordinary)
        passes.append('settled pass')
        assert settle_notice == reading
        pass_out.update(proved_tools=('settled tools',), counted_aside=('settled aside',),
                         restart_settlement=SETTLEMENT)
        if verdict == 'admits':
            return 'synthetic handoff', None
        return None, handoff_refresh.NO_SETTLEMENT

    verdict = settled
    selected = (SimpleNamespace(id='synthetic-order'), None, dict(owner='desk'))
    from quarterdeck import relaunch_intent
    monkeypatch.setattr(relaunch_intent, 'own_intent_state', lambda seat: None)
    monkeypatch.setattr(handoff_refresh, '_check', decide)
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [])
    monkeypatch.setattr(handoff_refresh, 'explicit_handoff', lambda *args, **kwargs: (selected, None))
    monkeypatch.setattr(counted_reply, 'current', lambda *args, **kwargs: True)
    seat = SimpleNamespace(name='quill', harness=SimpleNamespace(name='claude'))
    found, why = handoff_refresh.check(SimpleNamespace(runtime='synthetic-runtime'), seat, 'synthetic-order', None,
                                       acting=acting)
    return found, why, passes


def explicit_act(**fields):
    return SimpleNamespace(**{**dict(request=None, handoff='ord-synthetic-handoff', counted_record=None, metadata={},
                                     posted_reply=True), **fields})


FALLBACK = f'{counted_reply.BACKGROUND_UNPROVED}. The native fallback refused because {claude_restart.REFUSAL}'


@pytest.mark.parametrize('ordinary', [claude_restart.REFUSAL, FALLBACK], ids=['alone', 'as-the-fallback-reason'])
def test_the_explicit_act_decides_again_after_a_refusal_on_exactly_the_notice(monkeypatch, ordinary):
    acting = explicit_act()
    found, why, passes = two_passes(monkeypatch, ordinary=ordinary, settled='admits', acting=acting)
    assert (found, why) == ('synthetic handoff', None) and passes == ['ordinary pass', 'settled pass']
    assert (acting.proved_tools, acting.counted_aside, acting.restart_settlement) == (
        ('settled tools',), ('settled aside',), SETTLEMENT), 'the admitting pass alone publishes'


def test_an_explicit_act_the_ordinary_pass_admits_publishes_no_settlement(monkeypatch):
    acting = explicit_act(counted_aside=('stale aside',), restart_settlement='stale settlement')
    found, why, passes = two_passes(monkeypatch, ordinary=None, settled='admits', acting=acting)
    assert (found, why) == ('synthetic handoff', None) and passes == ['ordinary pass']
    assert (acting.proved_tools, acting.counted_aside, acting.restart_settlement) == (
        ('ordinary tools',), ('ordinary aside',), None)


@pytest.mark.parametrize(('ordinary', 'settled', 'reading', 'expected'), [
    (claude_restart.REFUSAL, None, NOTICE_READING, ['ordinary pass', 'settled pass']),
    ('a delivery to it is in progress', 'admits', NOTICE_READING, ['ordinary pass']),
    (f'its last turn is not proved complete: {STOPPED_RESUME}', 'admits', NOTICE_READING, ['ordinary pass']),
    (claude_restart.REFUSAL, 'admits', {**NOTICE_READING, 'queue_error': 'unknown queue operation'},
     ['ordinary pass']),
], ids=['settlement-unproved', 'another-refusal', 'not-the-fixed-form', 'another-queue-error'])
def test_every_other_explicit_refusal_stands_with_nothing_stale_on_the_act(monkeypatch, ordinary, settled, reading,
                                                                          expected):
    acting = explicit_act(counted_aside=('stale aside',), restart_settlement='stale settlement',
                          proved_tools=('stale tools',))
    found, why, passes = two_passes(monkeypatch, ordinary=ordinary, settled=settled, acting=acting, reading=reading)
    assert found is None and why == ordinary and passes == expected, 'the ordinary refusal stands'
    assert acting.counted_aside == () and acting.restart_settlement is None, 'no stale set-aside or settlement'
    assert acting.proved_tools is None, 'cleared on entry; no refused pass publishes its proved tools'


def test_an_unposted_explicit_act_never_decides_again(monkeypatch):
    acting = explicit_act(posted_reply=False)
    found, why, passes = two_passes(monkeypatch, ordinary=claude_restart.REFUSAL, settled='admits', acting=acting)
    assert why == claude_restart.REFUSAL and passes == ['ordinary pass']


# -- the adapter's counted execution reading: the exact notice refusal, and the same settled reading ----------------

def notice_state(**changes):
    return claude._ClaudeState(**{**dict(turn_open=False, queue_error=STOPPED_RESUME), **changes})


@pytest.mark.parametrize('why', sorted(claude._COUNTED_TOOL_REFUSALS))
def test_the_ordinary_readings_tool_refusal_on_the_notice_is_its_fixed_refusal(why):
    assert claude._counted_notice_refusal(notice_state(), why, None) == claude_restart.REFUSAL
    assert claude_restart.notice_refusal(f'{counted_reply.BACKGROUND_UNPROVED}. The native fallback refused because '
                                         f'{claude._counted_notice_refusal(notice_state(), why, None)}')


@pytest.mark.parametrize(('state', 'why', 'restart'), [
    (notice_state(), BACKGROUND, frozenset({(0, RESTART_CALL)})),
    (notice_state(queue_error='unknown queue operation'), BACKGROUND, None),
    (notice_state(queue_error=None), BACKGROUND, None),
    (notice_state(), 'the second reading shows an unresolved failure', None),
    (notice_state(), "its remaining tools cannot be told apart from this seat's own background work", None),
    (notice_state(), 'its tools changed between the two readings', None),
], ids=['settled-reading', 'another-queue-error', 'no-queue-error', 'a-failure', 'ambiguous', 'changed'])
def test_every_other_counted_refusal_keeps_its_words(state, why, restart):
    assert claude._counted_notice_refusal(state, why, restart) == why


def test_the_execution_reading_reads_the_settled_notices_the_check_read():
    seen = []
    state = full()

    def reading(**kwargs):
        seen.append(kwargs)
        return state
    view = SimpleNamespace(tools_known=True, state=reading)
    pairs = frozenset({(0, RESTART_CALL)})
    assert claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH, keep_registered, pairs) is None
    assert seen == [dict(read_history_note=True, restart=pairs, lift_remote=False)]
    claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH)
    assert seen[-1] == dict(read_history_note=True, restart=None, lift_remote=False), 'the ordinary reading'


# -- the service's execution recheck on the settled reading ----------------------------------------------------------

def settled_seat(monkeypatch, settled_state, *, unchanged=(True, True), read=True, record='synthetic-record'):
    """A recheck seat whose restart proof re-reads SETTLED_STATE from the settlement, with UNCHANGED the proof's answers
    before and after that read, in order."""
    answers, calls = list(unchanged), []

    def same(record_, launched, settlement):
        calls.append('unchanged')
        return answers.pop(0) if answers else False

    def settled_read(harness, record_, settlement):
        calls.append('read')
        return (settled_state, []) if read else None
    monkeypatch.setattr(claude_restart, 'unchanged', same)
    monkeypatch.setattr(claude_restart, 'settled_read', settled_read)
    seat = recheck_seat()
    seat.record = lambda: record
    return seat, calls


def ordinary_and_settled():
    """The ordinary reading, holding the notice's old task beside this launch's registered watch, and the settled
    reading, where the settlement removed it."""
    old, registered = tools()
    stopped = tool(task('toolu_Stopped', -30))
    ordinary = claude._ClaudeState(turn_open=False, active_tools=(stopped, old, registered), pending_tools=None,
                                   queue_error=STOPPED_RESUME)
    settled = claude._ClaudeState(turn_open=False, active_tools=(old, registered), pending_tools=('Bash', 'Bash'))
    return ordinary, settled, old


def test_the_recheck_judges_the_tools_on_the_settled_reading_read_again(monkeypatch):
    ordinary, settled, old = ordinary_and_settled()
    seat, calls = settled_seat(monkeypatch, settled)
    assert counted_reply.independent_hold(seat, ordinary, proved_tools=settled.active_tools, aside=(old,),
                                          settled=SETTLEMENT) is None
    assert calls == ['unchanged', 'read', 'unchanged'], 'the same launch and record before and after the read'
    assert (counted_reply.independent_hold(recheck_seat(), ordinary, proved_tools=settled.active_tools, aside=(old,))
            == counted_reply.BACKGROUND_UNPROVED), 'never the set-aside on the ordinary reading'


@pytest.mark.parametrize(('unchanged', 'read'), [((False,), True), ((True, False), True), ((True, True), False)],
                         ids=['changed-before', 'changed-after', 'unreadable'])
def test_a_settlement_missing_or_changed_at_execution_holds(monkeypatch, unchanged, read):
    ordinary, settled, old = ordinary_and_settled()
    seat, _ = settled_seat(monkeypatch, settled, unchanged=unchanged, read=read)
    assert counted_reply.independent_hold(seat, ordinary, proved_tools=settled.active_tools, aside=(old,),
                                          settled=SETTLEMENT) == counted_reply.BACKGROUND_UNPROVED


def test_a_seat_with_no_record_holds_at_execution(monkeypatch):
    ordinary, settled, old = ordinary_and_settled()
    seat, calls = settled_seat(monkeypatch, settled, record=None)
    assert counted_reply.independent_hold(seat, ordinary, proved_tools=settled.active_tools, aside=(old,),
                                          settled=SETTLEMENT) == counted_reply.BACKGROUND_UNPROVED
    assert calls == []


@pytest.mark.parametrize('which', ['ordinary', 'settled'])
@pytest.mark.parametrize(('hold', 'words'), [
    (dict(error_hold='synthetic error'), 'its last turn ended with an unresolved failure'),
    (dict(turn_open=True), 'its turn or a foreground tool has not proved its end'),
    (dict(open_tool='Bash'), 'its turn or a foreground tool has not proved its end'),
], ids=['failure', 'turn-open', 'open-tool'])
def test_a_hold_of_either_reading_stands(monkeypatch, which, hold, words):
    ordinary, settled, old = ordinary_and_settled()
    if which == 'ordinary':
        ordinary = replace(ordinary, **hold)
    else:
        settled = replace(settled, **hold)
    seat, _ = settled_seat(monkeypatch, settled)
    assert counted_reply.independent_hold(seat, ordinary, proved_tools=settled.active_tools, aside=(old,),
                                          settled=SETTLEMENT) == words


def test_the_set_aside_must_stand_in_the_settled_reading(monkeypatch):
    ordinary, settled, old = ordinary_and_settled()
    settled = replace(settled, active_tools=settled.active_tools[1:], pending_tools=('Bash',))
    seat, _ = settled_seat(monkeypatch, settled)
    assert counted_reply.independent_hold(seat, ordinary, proved_tools=ordinary.active_tools[1:], aside=(old,),
                                          settled=SETTLEMENT) == counted_reply.BACKGROUND_UNPROVED


def test_the_service_recheck_passes_the_acts_settlement():
    import inspect
    from quarterdeck import service
    source = inspect.getsource(service.Service._relaunch)
    assert "settled=getattr(acting, 'restart_settlement', None)" in source


# -- the real refresh fixture: the explicit counted act on the restart's record ------------------------------------

@SHIP
@pytest.mark.parametrize('entry', ['qd-refresh', 'qd-fresh'])
def test_the_explicit_act_admits_on_the_settled_notice_as_the_automatic_one_does(refresh, monkeypatch,  # noqa: F811
                                                                                  entry):
    """Both explicit entry points give check the same act (counted_reply.refresh_act for qd refresh on the request;
    Service._relaunch's own for qd fresh); on the restart's record, where the ordinary pass refuses on exactly the
    notice, the settled pass admits, and the act carries that settlement and no other."""
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch)
    if entry == 'qd-refresh':
        acting = counted_reply.refresh_act(
            SimpleNamespace(request_path=None, request_metadata={'posted_reply': dict(
                caller='desk', target=dict(seat=refresh.seat.name, order=refresh.order.id, handoff=acting.handoff,
                                           record=None))}),
            dict(bound_reply=True, caller='desk'), refresh.seat, refresh.order.id)
    else:
        acting.explicit_fresh = True
    calls, passes = stand_in_proof(monkeypatch, [True]), decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    actual, handoff = refresh('armed', watched_request=True, edit=restart_shape(), acting=acting)
    assert actual == (handoff, None), actual
    assert passes == [False, True] and calls, 'the ordinary pass first, then the settled pass on the settlement'
    assert isinstance(acting.restart_settlement, claude_restart.Settlement)
    assert acting.restart_settlement.pairs == frozenset({(0, RESTART_CALL)})


@SHIP
def test_without_the_settlement_the_explicit_acts_ordinary_refusal_stands(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch)
    stand_in_proof(monkeypatch, [False])
    passes = decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    (actual, why), _ = refresh('armed', watched_request=True, edit=restart_shape(), acting=acting)
    assert actual is None and why == claude_restart.REFUSAL and passes == [False, True]
    assert acting.restart_settlement is None and acting.counted_aside == ()


def test_a_persons_own_request_never_settles_on_the_explicit_route(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch)
    calls = stand_in_proof(monkeypatch, [True])
    decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    (actual, why), _ = refresh('armed', watched_request=True, edit=restart_shape(), acting=acting)
    assert actual is None and calls == [] and acting.restart_settlement is None


# == the machine's own end of an earlier launch's Agent ===============================================================
#
# Only where the decision read a restart settlement (BOOT, its boot start and prefix rows): an Agent the machine ended
# is set aside from the counted decision (claude_children.Children._boot_ended): its exact root call, seen and returned
# once, a launch result whose child one claim names; its call row and every root row naming it or claiming its child
# inside the prefix; its times before the boot in one earlier launch's window. Its child record's unreadable rows and
# a compaction after it are no doubt then; its child's own live calls before the boot go with it. The rows are the
# measured Agent turn, taken by the real reader, so the children hold the record lines of their rows.

from quarterdeck import earlier_launches  # noqa: E402
from quarterdeck.harness.types import ActiveTool  # noqa: E402

from tests.unit.test_counted_earlier_launches import agent_turn  # noqa: E402
from tests.unit.test_counted_earlier_launches import at as when  # noqa: E402

AGENT_CALL = 'toolu_AgentOne'
AGENT_CHILD = 'synthetic-agent'
BOOT_WINDOWS = ((when(-60), when(-30)), (when(-30), when(-5)))
BOOT_PROOF = earlier_launches.Proof(BOOT_WINDOWS, (when(-30), when(-10)))
BTIME = when(-10)


def agent_children(tmp_path, seconds=-50, *, extra_rows=()):
    """The real reader's children after taking the measured Agent turn at SECONDS (its call at line 2, its launch
    result at line 3, parsed lines counting from 1 as the prefix does), then EXTRA_ROWS."""
    record = forms.record(tmp_path, [*agent_turn(seconds), *extra_rows])
    return claude._Reader(record).children


def agent_tool(seconds=-50):
    return ActiveTool('Agent', when(seconds + .1))


def with_sources(children, *, causes=None, ownership=False, leaf_known=False, extras=None, tool=None):
    """The projection's sources as the measured records gave them: the Agent an extra, its child record not known and
    the Agent compacted (both causes of doubt), unless changed."""
    tool = tool or agent_tool()
    causes = frozenset({('leaf', AGENT_CHILD), ('agent', AGENT_CALL)}) if causes is None else causes
    leaves = {AGENT_CHILD: SimpleNamespace(known=leaf_known, open=True, live={}, queued=[])}
    extras = ((tool, ('agent', AGENT_CALL)),) if extras is None else extras
    children.extra_sources = (bool(causes) or ownership, extras, leaves, causes, ownership)
    return children


def test_the_reader_keeps_each_agent_rows_lines(tmp_path):
    children = agent_children(tmp_path)
    assert children.agents[AGENT_CALL].call_line == 2
    assert sorted(children.named_lines[AGENT_CALL]) == [2, 3] and children.claim_lines[AGENT_CHILD] == [3]


def test_an_agent_the_machine_ended_is_set_aside_with_its_unreadable_child_and_compaction(tmp_path):
    children = with_sources(agent_children(tmp_path))
    assert children.owned_agents(BOOT_PROOF, forms.SESSION, (BTIME, 5)) == (agent_tool(),)
    assert children.boot_attributed


def test_without_a_settlement_the_same_agent_holds(tmp_path):
    children = with_sources(agent_children(tmp_path))
    assert children.owned_agents(BOOT_PROOF, forms.SESSION) is None and not children.boot_attributed


def test_its_childs_own_live_calls_before_the_boot_go_with_it(tmp_path):
    live = ActiveTool('Bash', when(-40))
    extras = ((agent_tool(), ('agent', AGENT_CALL)), (live, ('live', AGENT_CHILD)))
    children = with_sources(agent_children(tmp_path), extras=extras)
    assert children.owned_agents(BOOT_PROOF, forms.SESSION, (BTIME, 5)) == (agent_tool(), live)
    late = ActiveTool('Bash', when(-8))
    children = with_sources(agent_children(tmp_path), extras=((agent_tool(), ('agent', AGENT_CALL)),
                                                              (late, ('live', AGENT_CHILD))))
    assert children.owned_agents(BOOT_PROOF, forms.SESSION, (BTIME, 5)) is None


@pytest.mark.parametrize('fault', ['launch-result-after-the-cut', 'call-after-the-cut', 'started-after-the-boot',
                                   'current-launch', 'other-doubt', 'child-background', 'invalid', 'seen-twice',
                                   'claimed-twice', 'no-launch-result', 'another-tool'])
def test_any_other_agent_keeps_holding(tmp_path, fault):
    seconds, rows, options = -50, 5, {}
    if fault == 'launch-result-after-the-cut':
        rows = 2  # its launch result is line 3
    elif fault == 'call-after-the-cut':
        rows = 1  # its call is line 2
    elif fault == 'started-after-the-boot':
        seconds = -9
    elif fault == 'current-launch':
        seconds = -3
    elif fault == 'other-doubt':
        options = dict(causes=frozenset({('leaf', AGENT_CHILD), ('reader',)}))
    elif fault == 'child-background':
        options = dict(ownership=True)
    children = agent_children(tmp_path, seconds)
    agent = children.agents[AGENT_CALL]
    if fault == 'invalid':
        agent.invalid = True
    elif fault == 'seen-twice':
        children.calls[AGENT_CALL] += 1
    elif fault == 'claimed-twice':
        children.claims[AGENT_CHILD] += 1
    elif fault == 'no-launch-result':
        agent.child = agent.acknowledged = None
    elif fault == 'another-tool':
        options = dict(tool=ActiveTool('Agent', when(-45)))
    children = with_sources(children, tool=options.pop('tool', agent_tool(seconds)), **options)
    assert children.owned_agents(BOOT_PROOF, forms.SESSION, (BTIME, rows)) is None
    assert not children.boot_attributed


# -- the settled tasks' phase: the base pending tools -----------------------------------------------------------------

def pending_reader(tasks, *, doubt=False, attributed=False, root_pending=()):
    background = SimpleNamespace(unbound=False, early=False, unknown_calls=set(), task_states=lambda: iter(tasks))
    children = SimpleNamespace(extra_sources=(doubt, (), {}, frozenset(), False), boot_attributed=attributed)
    reader = SimpleNamespace(background=background, children=children)
    return lambda settled=frozenset(): claude._Reader._counted_pending_known(
        reader, SimpleNamespace(pending_tools=root_pending), set(), settled)


def unknown_task(call):
    return SimpleNamespace(call=call, phase='unknown')


def test_a_task_the_settlement_settled_counts_as_ended_for_the_pending_tools():
    known = pending_reader([unknown_task('toolu_Settled')])
    assert known(frozenset({'toolu_Settled'})) and not known()


def test_any_other_task_in_phase_unknown_keeps_pending_unknown():
    known = pending_reader([unknown_task('toolu_Settled'), unknown_task('toolu_Other')])
    assert not known(frozenset({'toolu_Settled'}))


def test_the_childrens_doubt_keeps_pending_unknown_unless_the_boot_settled_it():
    assert pending_reader([unknown_task('toolu_Settled')], doubt=True, attributed=True)(frozenset({'toolu_Settled'}))
    assert not pending_reader([unknown_task('toolu_Settled')], doubt=True)(frozenset({'toolu_Settled'}))
    assert not pending_reader([], doubt=True, attributed=True)(), 'no settlement read: the rule as before'
    assert not pending_reader([unknown_task('toolu_Settled')], root_pending=None)(frozenset({'toolu_Settled'}))


# -- the measured Remote Control rows ----------------------------------------------------------------------------------
#
# The one unknown element of these rows is a Remote Control input, the person's phone: an undated data-flow-records
# row of version 1 and of the record's own session, with exactly one such input and beside it one response (the plain
# mixed row, form A) or only the restated kinds of a compaction snapshot (form B). The reader keeps such a row apart:
# every reading still reads the tools unknown, save the counted decision's own under a settlement (lift_remote). The
# forms are the two measured shapes: the first record's plain row with a listed response and two snapshots; the
# second's plain row with a sent response and one snapshot with web searches.

REMOTE_EVENT = 'event_00000000-0000-4000-8000-{:012d}'


def remote_input(number=1):
    return dict(tool_name='RemoteControlInput', event_id=REMOTE_EVENT.format(number))


def data_flow(*items, snapshot=False, **fields):
    row = dict(type='data-flow-records', v=1, sessionId=forms.SESSION, records=list(items))
    if snapshot:
        row['snapshot'] = True
    row.update(fields)
    return row


LISTED_RESPONSE = dict(listed=[], response_id='msg_SyntheticListed')
SENT_RESPONSE = dict(listed=[], mark_sent_by=forms.SESSION, response_id='msg_SyntheticSent')


def restated(*, web=False, references=3):
    items = [dict(tool_name='RemoteControlLinked', event_id=REMOTE_EVENT.format(90)), remote_input(91),
             dict(tool_name='Read', event_id=REMOTE_EVENT.format(92)),
             dict(event_id=REMOTE_EVENT.format(93), touched=dict(action='write', kind='memory',
                                                                   id=('synthetic_memory_' * 3)[:42])),
             dict(response_id='msg_SyntheticRestated'),
             *(dict(tool_name='Bash', tool_use_id=f'toolu_Restated{n}') for n in range(references))]
    if web:
        items += [dict(tool_name='WebSearch', tool_use_id=f'toolu_Search{n}', web=[[n]]) for n in range(2)]
    return data_flow(*items, snapshot=True)


FIRST_SHAPE_ROWS = (data_flow(remote_input(1), LISTED_RESPONSE), restated(), restated(references=4))
SECOND_SHAPE_ROWS = (data_flow(remote_input(2), SENT_RESPONSE), restated(web=True))


@pytest.mark.parametrize('row', [*FIRST_SHAPE_ROWS, *SECOND_SHAPE_ROWS],
                         ids=['first-plain', 'first-snapshot', 'first-snapshot-2', 'second-plain',
                              'second-snapshot'])
def test_both_seats_measured_forms_are_the_counted_remote_rows(row):
    assert claude.counted_remote_row(row, forms.SESSION)


@pytest.mark.parametrize('row', [
    data_flow(remote_input(1), LISTED_RESPONSE, timestamp=forms.stamp(1)),
    data_flow(remote_input(1), LISTED_RESPONSE, sessionId='another-session'),
    data_flow(remote_input(1), LISTED_RESPONSE, v=2),
    data_flow(remote_input(1), remote_input(2), LISTED_RESPONSE),
    data_flow(LISTED_RESPONSE),
    data_flow(remote_input(1), LISTED_RESPONSE, dict(tool_name='Bash', tool_use_id='toolu_Extra')),
    data_flow(remote_input(1), dict(unmeasured=True)),
    data_flow(*restated()['records'], dict(unmeasured=True), snapshot=True),
    data_flow(*restated()['records'], remote_input(95), snapshot=True),
    data_flow(*restated()['records'], LISTED_RESPONSE, snapshot=True),
    data_flow(*restated()['records'], snapshot=True, extra=True),
], ids=['dated', 'another-session', 'version-2', 'two-inputs', 'no-input', 'plain-with-a-reference',
        'plain-unmeasured-item', 'snapshot-unmeasured-item', 'snapshot-two-inputs', 'snapshot-listed-response',
        'another-field'])
def test_any_other_row_is_no_counted_remote_row(row):
    assert not claude.counted_remote_row(row, forms.SESSION)


def closed_turn():
    given = forms.typed(0, 'prompt-remote', 'Synthetic.')
    given.update(uuid='prompt-remote', parentUuid=None)
    answer = forms.row('assistant', 1, forms.NEW, parentUuid='prompt-remote', uuid='remote-answer',
                       message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done')]))
    duration = forms.row('system', 2, forms.NEW, parentUuid='remote-answer', uuid='remote-duration',
                         subtype='turn_duration', durationMs=2000)
    return [given, answer, duration]


@pytest.mark.parametrize('rows', [FIRST_SHAPE_ROWS, SECOND_SHAPE_ROWS], ids=['first-shape', 'second-shape'])
def test_the_rows_keep_the_tools_unknown_save_in_a_lifted_reading(tmp_path, rows):
    baseline = claude._Reader(forms.record(tmp_path, closed_turn()))
    expected = baseline.state().pending_tools
    snapshot_rows = [row for row in rows if row.get('snapshot')]
    reader = claude._Reader(forms.record(tmp_path, [*closed_turn(), *snapshot_rows]))
    assert len(reader.counted_remote_rows) == len(snapshot_rows)
    assert not reader.tools_known and reader.known_apart_from_remote()
    assert reader.state().pending_tools is None, 'every other reading keeps the tools unknown'
    assert reader.state(lift_remote=True).pending_tools == expected
    assert not reader.tools_known and len(reader.counted_remote_rows) == len(snapshot_rows), 'the lift is one reading'


def test_the_plain_mixed_row_is_kept_apart_and_still_held_as_the_persons_input(tmp_path):
    reader = claude._Reader(forms.record(tmp_path, [*closed_turn(), FIRST_SHAPE_ROWS[0]]))
    assert len(reader.counted_remote_rows) == 1 and not reader.tools_known and reader.mixed_remote


def test_an_unmeasured_row_keeps_the_tools_unknown_even_when_lifted(tmp_path):
    rows = [*closed_turn(), data_flow(*restated()['records'], dict(unmeasured=True), snapshot=True)]
    reader = claude._Reader(forms.record(tmp_path, rows))
    assert reader.counted_remote_rows == [] and not reader.known_apart_from_remote()
    assert reader.state(lift_remote=True).pending_tools is None


# -- the whole path, both measured forms with an Agent the machine ended ----------------------------------------------
#
# The restart's record (the re-armed watch, the earlier launches' shells, one more shell left running and the resumed
# launch's stopped notice of it, the mixed Remote Control row at its top) with an earlier launch's Agent, whose child
# record ends in an unreadable line; a compaction snapshot restating one Remote Control input before the request; and
# the history note after the close. The settlement is stood in with its boot and prefix; the rest is the real
# ordinary pass, the real settled check, the adapter's counted execution reading and the service's recheck on the act.
#
# The live shape, as both measured records have it: the seat's launch a resumed launch (resumed), the stopped
# notice in its live form, which holds its task in phase unknown as the real settlement requires of every task it
# settles, and a compaction snapshot naming the remaining Agent and that settled task, calls of this record alone.
# The other shape (test_restart_settlement's restart_shape: the measured notice that never reaches its task, and a
# snapshot naming calls the record does not hold) is kept for the diagnostic of the settlement branch alone.

from tests.unit.test_counted_earlier_launches import child_record  # noqa: E402
from tests.unit.test_refresh_own_watch import after_the_close  # noqa: E402

import json  # noqa: E402
from pathlib import Path  # noqa: E402

PATH_BOOT = when(-10)
RESTART_TASK = 'taskrestartshell'


def live_notice(seconds):
    """The resumed launch's stopped notice of the restart's shell in its live form (test_restart_settlement.stopped,
    its times drawn close so that it falls between this launch's start and its next turn): the stopped enqueue that
    carries its text and the resume note, a file-history snapshot, its dequeue, the content-less queue pair, another
    snapshot, the transcript-only row, the answer and the turn's end. The carried text reaches the task, which the
    reader then holds in phase unknown."""
    from tests.unit.test_restart_settlement import notice_text, snapshot, transcript
    notice = transcript(seconds + .02, RESTART_CALL, RESTART_TASK)
    notice['uuid'] = 'restart-notice'
    answer = forms.row('assistant', seconds + .05, forms.NEW, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic answer.')]))
    return [forms.queue('enqueue', seconds, content=notice_text(RESTART_CALL, RESTART_TASK)), snapshot(seconds),
            forms.queue('dequeue', seconds + .003), forms.queue('enqueue', seconds + .005),
            forms.queue('dequeue', seconds + .01), snapshot(seconds + .01), notice, answer,
            forms.row('system', seconds + .1, forms.NEW, subtype='turn_duration')]


def live_restart_shape():
    """test_restart_settlement's restart_shape with the stopped notice in its live form (live_notice)."""
    from tests.unit.test_counted_earlier_launches import WATCH, WRAPPER, rearm, turn
    from tests.unit.test_refresh_own_watch import remote_event

    def edit(rows):
        rearm(rows)
        earlier = [*turn('OldWatchOne', -50, WATCH), *turn('WrapperOne', -45, WRAPPER),
                   *turn('RestartShell', -25, WRAPPER), *turn('WrapperTwo', -20, WRAPPER),
                   *turn('OldWatchTwo', -15, WATCH), *live_notice(-4.95), *turn('WrapperNow', -4.8, WRAPPER)]
        rows[:0] = [remote_event(mixed=True), *earlier]
    return edit


def live_restated():
    """A compaction snapshot in the live shape: the measured items beside tool references to the remaining Agent and
    the settled task, calls of this record alone."""
    return data_flow(*restated(references=0)['records'], dict(tool_name='Agent', tool_use_id='toolu_AgentOne'),
                     dict(tool_name='Bash', tool_use_id=RESTART_CALL), snapshot=True)


def whole_path_shape(found, *, fault=None, shape='live'):
    """The record's edit; FOUND receives the settlement's prefix rows, every row before the stopped notice's enqueue.
    SHAPE: 'live', or 'other' for the settlement branch's diagnostic alone."""
    base = live_restart_shape() if shape == 'live' else restart_shape()

    def edit(rows):
        base(rows)
        agent = agent_turn(-50)
        rows[1:1] = agent  # after the mixed row at the top: in the earliest launch's window, well before the boot
        snapshot = live_restated() if shape == 'live' else restated()
        if fault == 'second-input':
            snapshot = data_flow(*snapshot['records'], remote_input(96), snapshot=True)
        elif fault == 'unmeasured-item':
            snapshot = data_flow(*snapshot['records'], dict(unmeasured=True), snapshot=True)
        if shape == 'live':
            place = next(index for index, row in enumerate(rows) if row.get('uuid') == 'prompt-WrapperNow')
        else:
            place = next(index for index, row in enumerate(rows) if row.get('uuid') == 'restart-notice') + 1
        rows[place:place] = [snapshot]  # after the cut, before the request: the turn proof places it
        if fault == 'two-responses':
            rows[0] = data_flow(remote_input(97), LISTED_RESPONSE, dict(response_id='msg_SyntheticSecond'))
        enqueue = next(index for index, row in enumerate(rows) if row.get('type') == 'queue-operation')
        found['rows'] = enqueue
        if fault == 'agent-after-the-cut':
            found['rows'] = 2  # the Agent's launch result falls after the cut
        after_the_close(rows)
    return edit


def path_settlement(monkeypatch, found, *, proved=True):
    calls = []

    def settle(seat, launched, record, binding):
        calls.append(record)
        if not proved:
            return None
        return claude_restart.Settlement(frozenset({(0, RESTART_CALL)}), claude_restart._identity(record),
                                         claude_restart._launch(launched), PATH_BOOT, found['rows'])
    monkeypatch.setattr(claude_restart, 'settle', settle)
    return calls


def observe_passes(monkeypatch, marks=None):
    """Each real pass of the counted decision (handoff_refresh._check), observed and never replaced: (the pass,
    'ordinary' or 'settled', and its own refusal or None), in order. MARKS, where given, receives a mark as each pass
    begins, so that the steps a probe records there fall under their pass."""
    real, seen = handoff_refresh._check, []

    def observed(*args, settle_notice=None, **kwargs):
        if marks is not None:
            marks.append({'step': 'pass begins', 'pass': 'settled' if settle_notice is not None else 'ordinary'})
        found, why = real(*args, settle_notice=settle_notice, **kwargs)
        seen.append(('settled' if settle_notice is not None else 'ordinary', why))
        return found, why
    monkeypatch.setattr(handoff_refresh, '_check', observed)
    return seen


def projection_conditions(record, snapshot, reader, state, earlier, since, restart, boot):
    """Where the counted projection gave no proof: each of its agreement conditions and, without its mark, each
    condition of the mark, read again on a disposable reading of the same snapshot exactly as it reads (names and
    booleans only). The reader's own _state locals are observed through a trace of this one reading."""
    import sys
    view = claude._Reader(record, snapshot, reader.binding)
    target, captured = claude._Reader._state.__code__, {}

    def tracer(frame, event, arg):
        if event != 'call' or frame.f_code is not target:
            return None

        def local(frame, event, arg):
            if event == 'return':
                captured.update(frame.f_locals)
            return local
        return local
    counted = (earlier, since) if boot is None else (earlier, since, boot)
    sys.settrace(tracer)
    try:
        observed = view.state(read_history_note=True, counted=counted, restart=restart, lift_remote=boot is not None)
    finally:
        sys.settrace(None)
    mark = getattr(observed, '_counted_background', None)
    get = captured.get
    root, base = get('root'), get('base')
    out = {
        'mark set': mark is not None,
        'tools known': bool(view.known_apart_from_remote() if boot is not None else view.tools_known),
        'reading turn closed': observed.turn_open is False, 'reading has no open tool': observed.open_tool is None,
        'check turn closed': state.turn_open is False, 'check has no open tool': state.open_tool is None,
        'active tools agree': observed.active_tools == state.active_tools,
        'mark tools are the check tools': mark is not None and mark[0] == state.active_tools,
        'last input agrees': observed.last_input_at == state.last_input_at,
        'queued agrees': observed.queued == state.queued,
        'queue error agrees': observed.queue_error == state.queue_error,
        'no failure': not observed.failure, 'no error hold': not getattr(observed, 'error_hold', None),
        'no input hold': not getattr(observed, 'input_hold', None),
    }
    if mark is None:
        owned = view.children.owned_agents(earlier, view.record.stem, boot) if get('child_doubt') else ()
        settled = get('settled_tasks', frozenset())
        out.update({
            'children owned or no child doubt': owned is not None,
            'children doubt settled by the boot': bool(view.children.boot_attributed),
            'no bash unknown': not get('bash_unknown'),
            'no other tool reading holds': not get('tools_other'),
            'root has no active tool': root is not None and not root.active_tools,
            'root has no open tool': root is not None and root.open_tool is None,
            'no live tools': not view.live_tools, 'nothing pending': not view.pending,
            'ends with a newline': bool(view.ends_newline), 'no monitor hold': not get('monitor_held'),
            'no owner failure': not get('owner_failed'), 'no background calls': not view.background.calls,
            'no unbound': not view.background.unbound, 'no early calls': not view.background.early,
            'no unknown calls': not view.background.unknown_calls, 'no grouped restart': not get('grouped'),
            'no unread stop': not get('unread'), 'no task queue callback': view.task_queue.callback is None,
            'no unproved turns': not view.unproved_turns, 'no unterminated row': view.unterminated is None,
            'base pending known or known by the settled tasks and the boot': bool(
                (base is not None and base.pending_tools is not None)
                or view._counted_pending_known(root, get('mapped', ()), settled)),
        })
        # The parts of that pending condition (_counted_pending_known), reconstruction only: the base's and the root's
        # own pending, and each root task in phase unknown as settled, mapped or neither, with each other one's kind
        # and the place of its call row against the prefix (names, booleans and counts alone).
        mapped = set(get('mapped', ()) or ())
        unknown = [task for task in view.background.task_states() if task.phase == 'unknown']
        calls = {}
        for line, row in snapshot.rows:
            content = row.get('message', {}).get('content') if row.get('type') == 'assistant' else None
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get('type') == 'tool_use':
                    calls.setdefault(block.get('id'), line)
        rows = boot[1] if boot is not None else None
        others = [task for task in unknown if task.call not in settled and task.call not in mapped]
        out.update({
            'part: base pending known': base is not None and base.pending_tools is not None,
            'part: root pending known': root is not None and root.pending_tools is not None,
            'part: unknown-phase tasks': len(unknown),
            'part: of them settled': sum(task.call in settled for task in unknown),
            'part: of them mapped': sum(task.call in mapped for task in unknown),
            'part: of them neither': len(others),
        })
        for number, task in enumerate(others, 1):
            line = calls.get(task.call)
            kind = 'watch shell' if task.inbox_watch_started is not None else (
                'shell' if task.kind == 'Bash' else 'other')
            out[f'part: other #{number} kind'] = kind
            out[f'part: other #{number} call row inside the prefix'] = (
                None if line is None or rows is None else line <= rows)
    return out


def probe_counted(monkeypatch):
    """Observes, never replaces, the adapter's counted steps in each pass (names and booleans only): the counted
    projection (and, where it gave no proof, which condition failed, reconstructed), the actual counted reading and
    pending fallback within it (counted_terms), the registered watch binding, the set-aside and the execution
    reading."""
    seen, actual = [], {'on': True}
    real_projection = claude._counted_projection

    def projection(record, snapshot, reader, state, earlier, since, restart=None, boot=None):
        mark = real_projection(record, snapshot, reader, state, earlier, since, restart, boot)
        entry = {'step': 'counted projection', 'settled': restart is not None, 'proof': mark is not None}
        if mark is None:
            actual['on'] = False  # the reconstruction's own readings are never recorded as actual
            try:
                entry['conditions'] = projection_conditions(record, snapshot, reader, state, earlier, since, restart,
                                                            boot)
            finally:
                actual['on'] = True
        seen.append(entry)
        return mark
    monkeypatch.setattr(claude, '_counted_projection', projection)
    counted_terms(monkeypatch, seen, actual)
    real_binding = handoff_refresh._registered_binding

    def binding(*args, **kwargs):
        found = real_binding(*args, **kwargs)
        seen.append({'step': 'registered binding', 'proved': found[3] is None})
        return found
    monkeypatch.setattr(handoff_refresh, '_registered_binding', binding)
    real_aside = claude.ClaudeHarness.counted_set_aside

    def set_aside(state, counted, at):
        rest, why = real_aside(state, counted, at)
        seen.append({'step': 'counted set-aside', 'proof given': counted is not None, 'refused': why is not None})
        return rest, why
    monkeypatch.setattr(claude.ClaudeHarness, 'counted_set_aside', staticmethod(set_aside))
    real_refusal = claude._counted_execution_refusal

    def refusal(*args, **kwargs):
        why = real_refusal(*args, **kwargs)
        seen.append({'step': 'execution reading', 'refused': why is not None})
        return why
    monkeypatch.setattr(claude, '_counted_execution_refusal', refusal)
    return seen


def counted_terms(monkeypatch, seen, actual):
    """Observes, never replaces, the actual counted reading and the actual pending fallback it calls
    (_Reader._counted_pending_known), in counts, booleans and fixed labels alone: the restart pairs as the counted
    reading received them, what its own projection made of them, and the fallback's own terms as it was called."""
    import sys
    real_state, real_pending, depth = claude._Reader.state, claude._Reader._counted_pending_known, [0]
    target = claude._Reader._state.__code__

    def state(self, *args, counted=None, restart=None, **kwargs):
        if counted is None or not actual['on'] or depth[0]:
            return real_state(self, *args, counted=counted, restart=restart, **kwargs)
        captured = {}

        def tracer(frame, event, arg):
            if event != 'call' or frame.f_code is not target:
                return None

            def local(frame, event, arg):
                if event == 'return':
                    captured.update(frame.f_locals)
                return local
            return local
        previous = sys.gettrace()
        depth[0] += 1
        sys.settrace(tracer)
        try:
            found = real_state(self, *args, counted=counted, restart=restart, **kwargs)
        finally:
            sys.settrace(previous)
            depth[0] -= 1
        get = captured.get
        notices, pairs, ordinary = list(self.task_queue.stopped), list(restart or ()), get('settled') or set()
        seen.append({
            'step': 'counted reading (actual)',
            'restart pairs received': len(pairs),
            'boot given': len(counted) > 2 and counted[2] is not None,
            'stopped notices': len(notices),
            'pairs in range and naming their notice': all(
                type(index) is int and 0 <= index < len(notices) and notices[index][1] == call
                for index, call in pairs),
            'pairs among the ordinary settled stops': sum(index in ordinary for index, _ in pairs),
            'launch boundary proved': get('boundary') is not None,
            'restart stops applied': len(get('restart_stops') or ()),
            'settled-task count': len(get('settled_tasks') or ()),
            'base pending known': get('base') is not None and get('base').pending_tools is not None,
            'child doubt': bool(get('child_doubt')),
            'ownership proved': get('owned') is not None,
            'mark set': getattr(found, '_counted_background', None) is not None,
        })
        return found
    monkeypatch.setattr(claude._Reader, 'state', state)

    def pending(self, root, mapped, settled=frozenset()):
        known = real_pending(self, root, mapped, settled)
        if actual['on']:
            found = self.children.extra_sources
            unknown = [task for task in self.background.task_states() if task.phase == 'unknown']
            seen.append({
                'step': 'pending fallback (actual)',
                'root pending known': root.pending_tools is not None,
                'no unbound, early or unknown calls': not (self.background.unbound or self.background.early
                                                           or self.background.unknown_calls),
                'child evidence present': found is not None,
                'child doubt flag': bool(found is not None and found[0]),
                'boot attribution': bool(self.children.boot_attributed),
                'settled-task count': len(settled),
                'unknown-phase tasks': len(unknown),
                'of them settled': sum(task.call in settled for task in unknown),
                'of them mapped': sum(task.call in mapped for task in unknown),
                'result': bool(known),
            })
        return known
    monkeypatch.setattr(claude._Reader, '_counted_pending_known', pending)


def probe_record(passes, probe):
    """The probe's whole record in one fixed form, names and booleans only, beside each pass's own fixed refusal words:
    first what the actual passes did, then what a separate reading reconstructed, then an end marker."""
    lines = ['OBSERVED: the actual passes of the counted decision']
    lines += [f'  pass {kind}: ' + ('admitted' if why is None else f'refused: {why}') for kind, why in passes]
    lines.append('OBSERVED: the adapter\'s counted steps in those passes, in order')
    for entry in probe:
        if entry['step'] == 'pass begins':
            lines.append(f"  -- {entry['pass']} pass --")
            continue
        facts = ', '.join(f'{name}={value}' for name, value in entry.items() if name not in ('step', 'conditions'))
        lines.append(f"  {entry['step']}: {facts}")
    for number, entry in enumerate(e for e in probe if 'conditions' in e):
        lines.append(f'RECONSTRUCTED (a separate disposable reading of the same snapshot, not the actual pass), '
                     f'projection without proof #{number + 1}: settled={entry["settled"]}')
        lines += [f'  {name}={value}' for name, value in entry['conditions'].items()]
    lines.append('END OF PROBE RECORD')
    return '\n'.join(lines)


def resumed(refresh):  # noqa: F811 - the fixture is passed in
    """The seat's launch as a resumed launch writes it, as the live records' seats were after the machine restart:
    the saved launch names the record as its resume, and the trusted record file names the record. The journal's
    joins stand as prepared. Without them the reader's launch scope is never proved, and no restart pair applies."""
    from quarterdeck import trusted_files
    from tests.unit.test_counted_earlier_launches import NAME
    folder = trusted_files.folder(refresh.seat.ship.runtime, NAME)
    saved = json.loads((folder / trusted_files.LAUNCH).read_text())
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(saved, resume=Path(refresh.record).stem)))
    (folder / trusted_files.RECORD).write_text(f'{refresh.record}\n')


def whole_path(refresh, monkeypatch, *, fault=None, probe=None, shape='live'):  # noqa: F811 - the fixture is passed in
    prepared(refresh, monkeypatch)
    resumed(refresh)
    acting = posted(refresh, monkeypatch)
    found = {}
    edit = whole_path_shape(found, fault=fault, shape=shape)
    calls = path_settlement(monkeypatch, found, proved=fault != 'no-settlement')
    passes = observe_passes(monkeypatch, probe)
    child_record(refresh.record, -50)
    child = next(Path(refresh.record).with_suffix('').glob('subagents/agent-*.jsonl'))
    with child.open('a') as stream:
        stream.write('{"unfinished": \n')  # the child record's last line cannot be read: the machine cut it
    (actual, why), handoff = refresh('armed', watched_request=True, edit=edit, acting=acting)
    return actual, why, handoff, acting, passes, calls


@SHIP
@pytest.mark.parametrize('shape', ['live', 'other'], ids=['live-shape', 'other-shape'])
def test_the_whole_path_admits_the_measured_forms_and_the_agent_the_machine_ended(refresh, monkeypatch,  # noqa: F811
                                                                                  request, shape):
    probe = probe_counted(monkeypatch)
    actual, why, handoff, acting, passes, calls = whole_path(refresh, monkeypatch, probe=probe, shape=shape)
    record = probe_record(passes, probe)
    request.node.add_report_section('call', 'counted probe', record)  # kept whole beside the failure, always
    # The launch scope the reader proves before any restart pair applies, read as it reads it: stable across two
    # readings, the resumed launch of this very record, and at least two joins. No stand-in for the boundary.
    from quarterdeck.harness import claude_watch
    reader = claude._Reader(refresh.record)

    def joined():
        return (claude_watch.joined_launches(reader.record, reader.binding, 'bash-restart') if reader.binding.key
                else claude_watch.joined_launches(reader.record))
    scope = joined()
    if scope is None or scope[0]['resume'] != reader.record.stem or len(scope[1]) < 2 or joined() != scope:
        pytest.fail('the launch scope is not the resumed launch of this record with two joins\n' + record,
                    pytrace=False)
    if shape == 'live':
        task = reader.background.tasks.get(RESTART_CALL)
        if (task is None or task.phase != 'unknown' or not task.invalid
                or tuple(task.evidence_errors) != claude_restart.NOTICE_INVALIDATION):
            pytest.fail('the live shape does not hold the settled task in phase unknown with the one invalidation the '
                        'real settlement requires\n' + record, pytrace=False)
    if [kind for kind, _ in passes] != ['ordinary', 'settled']:
        pytest.fail('not the ordinary pass then the settled pass\n' + record, pytrace=False)
    if passes[0][1] is None or not claude_restart.notice_refusal(passes[0][1]):
        pytest.fail('the ordinary pass did not refuse on exactly the notice\n' + record, pytrace=False)
    if passes[1][1] is not None:
        pytest.fail('the settled pass refused\n' + record, pytrace=False)
    assert (actual, why) == (handoff, None) and calls, record
    assert isinstance(acting.restart_settlement, claude_restart.Settlement)
    assert ActiveTool('Agent', when(-49.9)) in acting.counted_aside, 'the Agent the machine ended is set aside'
    assert all(item.inbox_watch_started is None for item in acting.counted_aside), 'never the registered watch'
    ordinary = refresh.seat.harness.state(refresh.record)
    assert counted_reply.independent_hold(refresh.seat, ordinary, proved_tools=acting.proved_tools,
                                          aside=acting.counted_aside, settled=acting.restart_settlement) is None
    refresh.record.write_text(refresh.record.read_text() + json.dumps(remote_input(98)) + '\n')
    assert counted_reply.independent_hold(refresh.seat, ordinary, proved_tools=acting.proved_tools,
                                          aside=acting.counted_aside, settled=acting.restart_settlement) is not None, \
        'a record changed since the settlement holds at execution'


@SHIP
@pytest.mark.parametrize(('fault', 'where', 'words'), [
    ('second-input', 'settled', 'Remote Control row'),
    ('two-responses', 'settled', 'Remote Control row'),
    ('unmeasured-item', 'ordinary', 'Remote Control row'),
    ('agent-after-the-cut', 'settled', 'background work'),
    ('no-settlement', 'settled', handoff_refresh.NO_SETTLEMENT),
])
def test_the_whole_path_keeps_every_other_hold(refresh, monkeypatch, fault, where, words):  # noqa: F811
    """Each fault holds at the condition it is made for: the settled pass's own refusal, after the ordinary pass
    refused on exactly the notice, or, for a row the turn proof never places, the ordinary pass's own."""
    actual, why, _, acting, passes, _ = whole_path(refresh, monkeypatch, fault=fault)
    assert actual is None and why, passes
    assert acting.restart_settlement is None and acting.counted_aside == ()
    if where == 'settled':
        assert [kind for kind, _ in passes] == ['ordinary', 'settled'], passes
        assert claude_restart.notice_refusal(passes[0][1]), passes
        assert passes[1][1] is not None and words in passes[1][1], passes
    else:
        assert [kind for kind, _ in passes] == ['ordinary'] and words in passes[0][1], passes


# -- the rows the native proof places, under a settlement ------------------------------------------------------------

def test_a_placed_row_after_the_handoff_is_refused_in_its_own_words():
    assert claude._COUNTED_ROW_REASONS['unclassified Remote Control row after the handoff'] != \
        claude._COUNTED_ROW_REASONS['unclassified Remote Control row before the request turn']


def test_the_execution_reading_takes_the_counted_proof_under_a_settlement():
    """Under a settlement the set-aside's own counted proof stands in for the ordinary background mark, which the
    boot's settled doubt refuses; without one the ordinary mark is still required."""
    state = full()
    object.__delattr__(state, '_refresh_background')
    view = SimpleNamespace(tools_known=True, known_apart_from_remote=lambda: True, state=lambda **kwargs: state)
    settled = (frozenset({(0, RESTART_CALL)}), (PATH_BOOT, 5))
    assert claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH, keep_registered) == BACKGROUND
    assert claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH, keep_registered, *settled) is None

    def unproved(observed):
        return observed, "its remaining tools are not proved to be this seat's own background work"
    assert claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH, unproved, *settled) is not None, \
        'no counted proof: it holds'


# -- regressions: the per-pass results, the recheck's set-aside, and the ordinary reading's marks --------------------

def test_the_check_keeps_its_per_pass_results_apart_from_the_lifecycle_posts():
    import inspect
    parameters = inspect.signature(handoff_refresh._check).parameters
    assert 'pass_out' in parameters and 'published' not in parameters


def test_an_early_refusal_leaves_nothing_of_an_earlier_check_on_the_act(monkeypatch):
    from quarterdeck import relaunch_intent
    monkeypatch.setattr(relaunch_intent, 'own_intent_state', lambda seat: 'gone')
    acting = explicit_act(proved_tools=('stale tools',), counted_aside=('stale aside',), restart_settlement='stale')
    found, why = handoff_refresh.check(SimpleNamespace(runtime='synthetic-runtime'), SimpleNamespace(name='quill'),
                                       'synthetic-order', None, acting=acting)
    assert found is None and why == 'its own relaunch intent is gone during this fresh start'
    assert (acting.proved_tools, acting.counted_aside, acting.restart_settlement) == (None, (), None)


def test_a_set_aside_on_an_empty_reading_holds():
    old = tools()[0]
    empty = claude._ClaudeState(turn_open=False, active_tools=(), pending_tools=())
    assert counted_reply.independent_hold(recheck_seat(), empty, proved_tools=(old,), aside=(old,)) == \
        counted_reply.BACKGROUND_UNPROVED
    assert counted_reply.independent_hold(recheck_seat(), empty, proved_tools=()) is None, 'without one, as before'


def test_a_kept_apart_row_marks_the_ordinary_reading_as_its_old_false_did(tmp_path):
    kept = claude._Reader(forms.record(tmp_path, [*closed_turn(), restated()]))
    other = claude._Reader(forms.record(tmp_path, [*closed_turn(),
                                                   data_flow(*restated()['records'], dict(unmeasured=True),
                                                             snapshot=True)]))
    assert kept.__dict__.get('unknown_marks', 0) == other.__dict__.get('unknown_marks', 0) > 0
    assert kept.__dict__['tools_known'] is True and other.__dict__['tools_known'] is False
    assert not kept.tools_known and not other.tools_known and kept.known_apart_from_remote()


def test_a_data_flow_row_without_a_session_is_taken_as_before(tmp_path, monkeypatch):
    could_not = []
    monkeypatch.setattr(claude._Reader, 'unknown_tools', lambda self, *args: could_not.append(args))
    sessionless = dict(type='data-flow-records', records=[dict(tool_use_id='toolu_Synthetic')])
    reader = claude._Reader(forms.record(tmp_path, [*closed_turn(), sessionless]))
    assert could_not == [] and reader.counted_remote_rows == [] and not reader.tools_known

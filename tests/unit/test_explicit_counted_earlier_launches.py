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
@pytest.mark.parametrize('approval', [None, 'synthetic approval'], ids=['qd-fresh-or-refresh', 'approval-route'])
def test_the_desk_shaped_history_passes_the_explicit_counted_check(refresh, monkeypatch, approval):  # noqa: F811
    prepared(refresh, monkeypatch)
    acting = posted(refresh, monkeypatch, approval=approval)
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

    def decide(service, seat, order_id, store, *, evidence, settle_notice=None, settled=None, observed=None,
               published=None, **options):
        assert options['acting'] is acting and options['explicit'] == acting.handoff
        assert acting.counted_aside == () and acting.restart_settlement is None, 'each pass starts with none'
        if settle_notice is None:
            passes.append('ordinary pass')
            observed.update(reading)
            published.update(proved_tools=('ordinary tools',), counted_aside=('ordinary aside',))
            return ('synthetic handoff', None) if ordinary is None else (None, ordinary)
        passes.append('settled pass')
        assert settle_notice == reading
        published.update(proved_tools=('settled tools',), counted_aside=('settled aside',),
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
    return SimpleNamespace(request=None, handoff='ord-synthetic-handoff', counted_record=None, metadata={},
                           posted_reply=True, **fields)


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
    assert acting.proved_tools == ('stale tools',), 'no refused pass publishes its proved tools'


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
    assert seen == [dict(read_history_note=True, restart=pairs)]
    claude._counted_execution_refusal(view, COMPLETE, state, LAUNCH)
    assert seen[-1] == dict(read_history_note=True, restart=None), 'the ordinary reading, without the settlement'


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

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

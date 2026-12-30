"""Two Claude inbox-watch calls that cannot be told apart leave a registration unbound, and never read as no watch.

The measured shapes (synthetic, structure only): two exact watch calls before one registration, in either order or at
one moment, select neither; a later call after the registration, or an earlier call proved ended before it, leaves the
one watch bound exactly as today. A saved binding stands but is relied on only where no rival stands. On a person's
seat the service keeps the conflict as a fact: the waking line holds at once and nothing reads the seat as unarmed.
"""

from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from quarterdeck import desk_hearing, human_wake, inbox_watch, overdue_mail, stalled_turn
from quarterdeck.harness import claude, claude_background, claude_watch
from quarterdeck.harness.claude_background import WatchCall, watch_rival, watch_rivalled
from tests.contract.test_claude_own_watch import AT, CALL, END, TASK, record, started_watch, stamp
from tests.unit.test_human_wake_claude_validation import desk  # noqa: F401 (the desk fixture)

LAUNCHED = AT - timedelta(seconds=1)
OTHER_CALL, OTHER_TASK = 'toolu_SecondQuill', 'synthsecond'


def watch_rows(call=CALL, task=TASK, second=0, prompt='prompt-first'):
    """The measured exact watch arm (started_watch), its identities and clock moved: typed prompt, call, exact
    acknowledgement, turn end."""
    text = json.dumps(started_watch())
    for old, new in ((CALL, call), (TASK, task), ('prompt-first', prompt), ('watch-call', f'{call}-row'),
                     (END, f'end-{call}')):
        text = text.replace(old, new)
    rows = json.loads(text)
    for number, entry in enumerate(rows):
        entry['timestamp'] = stamp(second + number)
    return rows


def select(tmp_path, rows, registered):
    background = claude._Reader(record(tmp_path, rows)).background
    return background.watch_acknowledgement(LAUNCHED, AT + timedelta(seconds=registered), LAUNCHED.isoformat())


def chosen(found):
    return None if found is None else found['call']


# -- the rule -------------------------------------------------------------------------------------------------------


def entry(call, called, gone=None, inclusive=False):
    return WatchCall(call, None if called is None else AT + timedelta(seconds=called),
                     None if gone is None else AT + timedelta(seconds=gone), inclusive)


@pytest.mark.parametrize('other, rival', [
    (entry('b', 6), False),                      # proved later than the registration
    (entry('b', 1, gone=4), False),              # proved gone strictly before it
    (entry('b', 1, gone=5), True),               # ended at the registration: it could still own it
    (entry('b', 1, gone=5, inclusive=True), False),  # gone at or before it, by a relaunch
    (entry('b', 1), True),                       # pending
    (entry('b', None), True),                    # undated
    (entry(None, 1, gone=2), True),              # repeated or unknown: stands for no call, never excluded by an end
    (entry(None, 6), False),                     # but a later one is still proved later
])
def test_only_a_later_call_or_one_gone_before_cannot_be_a_rival(other, rival):
    registered = AT + timedelta(seconds=5)
    assert watch_rival((entry('a', 2), other), 'a', registered) is rival


def test_a_time_only_consumer_needs_one_call_at_its_time_and_an_inventory():
    registered = AT + timedelta(seconds=5)
    assert watch_rivalled(None, AT + timedelta(seconds=2), registered)
    assert watch_rivalled((entry('a', 2), entry('b', 2)), AT + timedelta(seconds=2), registered)
    assert watch_rivalled((), AT + timedelta(seconds=2), registered)
    assert not watch_rivalled((entry('a', 2),), AT + timedelta(seconds=2), registered)
    assert claude.ClaudeHarness.inbox_watch_rivalled(None, (entry('a', 2),), AT + timedelta(seconds=2), registered) is False


# -- the selection, both orders and the tie -------------------------------------------------------------------------


def test_one_watch_alone_is_selected_exactly_as_before(tmp_path):
    assert chosen(select(tmp_path, watch_rows(), 3.5)) == CALL


@pytest.mark.parametrize('order', ['a-then-b', 'b-then-a'])
def test_two_watch_calls_before_the_registration_select_neither(tmp_path, order):
    first, second = ((CALL, TASK), (OTHER_CALL, OTHER_TASK)) if order == 'a-then-b' else ((OTHER_CALL, OTHER_TASK),
                                                                                           (CALL, TASK))
    rows = watch_rows(*first) + watch_rows(*second, second=4, prompt='prompt-second')
    assert select(tmp_path, rows, 7.5) is None  # never the latest by time, never the earlier in its place


def test_a_watch_called_after_the_registration_leaves_the_first_bound(tmp_path):
    rows = watch_rows() + watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second')
    assert chosen(select(tmp_path, rows, 3.5)) == CALL


def test_the_state_carries_its_watch_calls(tmp_path):
    rows = watch_rows() + watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second')
    state = claude.state(record(tmp_path, rows))
    calls = getattr(state, 'watch_calls', None)
    assert calls is not None and {call.call for call in calls} == {CALL, OTHER_CALL}
    assert all(call.gone_at is None for call in calls)  # both still running by the record


def test_a_saved_binding_with_a_rival_is_not_relied_on(tmp_path):
    rows = watch_rows() + watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second')
    background = claude._Reader(record(tmp_path, rows)).background
    marker = dict(watch=f'4242 {stamp(7.5)}\n')
    reading = (CALL, TASK, AT + timedelta(seconds=1), AT + timedelta(seconds=2))
    assert claude_watch.binding_rivalled(reading, marker, background.watch_inventory(LAUNCHED))
    assert claude_watch.binding_rivalled(reading, marker, None)  # no inventory: nothing is proved
    alone = claude._Reader(record(tmp_path / 'alone', watch_rows())).background
    assert not claude_watch.binding_rivalled(reading, dict(watch=f'4242 {stamp(3.5)}\n'),
                                             alone.watch_inventory(LAUNCHED))


# -- the kept fact, the wake and every reader of absence -------------------------------------------------------------


def keep(seat, words):
    raw = (seat.trusted / 'launch.json').read_bytes()
    data = dict(format=1, words=words, launch=hashlib.sha256(raw).hexdigest(), generation=None)
    (seat.trusted / inbox_watch.CONFLICT).write_text(json.dumps(data, sort_keys=True) + '\n')


@pytest.mark.parametrize('words', [inbox_watch.RIVALS, inbox_watch.UNCERTAIN])
def test_a_watch_that_cannot_be_told_apart_gets_no_line_and_never_reads_unarmed(desk, words):  # noqa: F811
    keep(desk.seat, words)
    assert inbox_watch.conflict(desk.seat) == words
    desk.order()
    for _ in range(3):
        human_wake.run(desk.seat)
    assert desk.pastes() == [] and desk.keys() == []
    assert human_wake.candidate_hold(desk.seat) == f'human wake held: {words}'
    assert human_wake.held(desk.seat, human_wake.candidate_hold(desk.seat))
    assert not human_wake.action_required(desk.seat, human_wake.candidate_hold(desk.seat))  # never needs_human
    assert overdue_mail.state(desk.seat) == overdue_mail.HELD
    assert stalled_turn.line(desk.seat) is None


def test_a_fact_of_another_launch_or_generation_lapses(desk):  # noqa: F811
    keep(desk.seat, inbox_watch.RIVALS)
    data = json.loads((desk.seat.trusted / inbox_watch.CONFLICT).read_text())
    (desk.seat.trusted / inbox_watch.CONFLICT).write_text(json.dumps(dict(data, generation='a' * 32)) + '\n')
    assert inbox_watch.conflict(desk.seat) is None
    (desk.seat.trusted / inbox_watch.CONFLICT).write_text('{not a fact}\n')
    assert inbox_watch.conflict(desk.seat) == inbox_watch.UNCERTAIN  # unreadable: it holds, claiming no count


@pytest.mark.parametrize('seat', [object(), SimpleNamespace(trusted=None), SimpleNamespace(ship=None, name='desk')],
                         ids=['bare', 'no-ship', 'no-runtime'])
def test_a_seat_that_cannot_be_read_holds_as_uncertain_and_never_raises(seat):
    assert inbox_watch.conflict(seat) == inbox_watch.UNCERTAIN


def test_one_watch_alone_wakes_as_before(desk):  # noqa: F811
    assert inbox_watch.conflict(desk.seat) is None
    desk.order()
    human_wake.run(desk.seat)
    assert len(desk.pastes()) == 1


def test_the_desk_hearing_starts_no_absence_on_a_conflict(desk, monkeypatch):  # noqa: F811
    keep(desk.seat, inbox_watch.RIVALS)
    monkeypatch.setattr(desk_hearing, 'is_desk', lambda seat: True)
    desk_hearing.observe(desk.seat)
    assert not desk_hearing.absence_path(desk.seat).exists()
    with pytest.raises(desk_hearing.Unproved):
        desk_hearing.absent_since(desk.seat)


def test_the_two_names_are_fixed():
    assert inbox_watch.RIVALS == 'more than one inbox watch'
    assert inbox_watch.UNCERTAIN == 'inbox watch uncertain'
    assert claude_background.WatchCall._fields == ('call', 'called_at', 'gone_at', 'inclusive')

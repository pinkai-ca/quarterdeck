"""A 2.1.351 restart's grouped stop (generated records only; nothing is launched).

Measured on 2.1.351 (m352): after the old turn's end and its checkpoint, the resumed process enqueues one killed notice
for each running root Bash task, dequeues each, then enqueues one grouped stopped notice that names its task labels
together, dequeues it, and writes its transcript-only carrier, parented to the old turn's end. An api-request-route
row was measured at two places in that sequence, and its key set by an ordinary turn's census: bookkeeping, its
credential opaque (presence alone; no fixture value is given it).

The joiner (claude_background.GroupedRestart) reads the sequence on its own literal release; the reading proves each
completed join again against the record's immediately previous launch, whose teardown qd recorded as format 2
(claude_watch.grouped_restarts). The grouped labels are never counted against the kills nor bound to tasks.

The full m352 positive has both route rows in place: two kills, three labels, on the joiner; one kill end to end.
"""

from __future__ import annotations

import json
from datetime import timedelta
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import launch_teardown, trusted_files
from quarterdeck.harness import claude, claude_background as background, claude_eligibility as eligibility
from quarterdeck.harness import claude_watch

from tests.contract import test_claude_own_watch as forms

NEW = '2.1.351'
BINDING = eligibility.Binding(NEW, '0' * 64, {'watch', 'background-stop'})
# The binding an admitted 2.1.351 reading holds: every gate but the phone's (advisory) and the two the controls hold
# (eligibility.HELD_GATES); bash-restart bound, its matcher keeping 2.1.351 its own (eligibility.PRESERVED).
UNBOUND_GATES = {'remote-resume', 'remote-wake', *eligibility.HELD_GATES}
PRODUCTION = eligibility.Binding(NEW, '0' * 64, set(eligibility.GATES) - UNBOUND_GATES)
LAUNCH_AT = forms.AT + timedelta(seconds=3.5)  # after the old turn's end, before the kills
PREVIOUS_AT = forms.AT - timedelta(seconds=30)
AGGREGATE = ('<task-notification>\n<task-id>label-one</task-id>\n<task-id>label-two</task-id>\n'
             '<task-id>label-three</task-id>\n<status>stopped</status>\n<summary>Synthetic grouped stop.</summary>\n'
             '<note>Synthetic note.</note>\n</task-notification>')
COST = dict(type='cost-state', sessionId=forms.SESSION, totalCostUSD=0.1, totalAPIDuration=10,
            totalAPIDurationWithoutRetries=10, totalToolDuration=10, totalLinesAdded=0, totalLinesRemoved=0,
            totalDuration=100, startTime=100, modelUsage={'synthetic': {}}, hasUnknownModelCost=False)


def route(credential=None):
    """The api-request-route row in its census key set. Its credential is opaque: the key is present, with no fixture
    value (None, or an object that refuses every use)."""
    return dict(type='api-request-route', sessionId=forms.SESSION, credential=credential, provider='synthetic')


def carrier(seconds, *, parent=forms.END, content=AGGREGATE, version=NEW, **changes):
    row = forms.row('user', seconds, version, uuid='grouped-carrier', parentUuid=parent, promptId='grouped-prompt',
                    origin=dict(kind='task-notification'), promptSource='system', rowSource='harness',
                    queueSkipAttachments=True, queueTranscriptOnly=True, message=dict(role='user', content=content))
    row.update(changes)
    return row


def exact_origin(version=NEW):
    """The old launch's inbox watch as the release writes it: forms.started_watch's exactly acknowledged arm (the
    measured guidance, the call's own row id and parent, the result's fields and its prompt), every row on VERSION.
    forms.NEW is 2.1.331, so each row's version is set here. forms.origin's acknowledgement ends 'Synthetic.': it is
    inexact, and an inexact watch is never a task the grouped stop proves (GroupedRestart._exact)."""
    rows = forms.started_watch()
    for row in rows:
        if 'version' in row:
            row['version'] = version
    return rows


def sequence(*, routes=(False, False), dequeues=1, parent=forms.END, version=NEW, between=(), watch=exact_origin):
    """The old launch's watch on NEW, its turn's end, then the grouped stop as measured (routes optional)."""
    rows = watch()
    rows += [dict(type='last-prompt', sessionId=forms.SESSION, lastPrompt='Arm the inbox watch.', leafUuid=forms.END)]
    rows += [route()] if routes[0] else []
    rows += [dict(COST), forms.queue('enqueue', 4, content=forms.notice(killed=True))]
    rows += [forms.queue('dequeue', 4.01 + 0.001 * index) for index in range(dequeues)]
    rows += [*between, forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8)]
    rows += [route()] if routes[1] else []
    rows += [carrier(4.81, parent=parent, version=version)]
    return rows


def trusted(tmp_path, *, teardown=2, launches=(PREVIOUS_AT, LAUNCH_AT), version=NEW, ended=PREVIOUS_AT):
    """The seat's trusted launch files: launch.json the newest launch, the journal every one, and qd's teardown
    record of ENDED in format TEARDOWN (None: no record)."""
    path = forms.record_path(tmp_path)
    folder = tmp_path / 'runtime' / 'trusted' / 'quill'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(
        pane='%7', pid=4243, at=launches[-1].isoformat(), pool='pool-elm', resume=forms.SESSION,
        argv=['/synthetic/claude', '--resume', forms.SESSION], version=version, harness='claude')))
    (folder / trusted_files.RECORD).write_text(f'{path}\n')
    (folder / trusted_files.LAUNCHES).write_text(''.join(json.dumps(dict(
        record=str(path), at=at.isoformat(), pool='pool-elm', harness='claude')) + '\n' for at in launches))
    if teardown is not None:
        (folder / trusted_files.ENDED_LAUNCH).write_text(json.dumps(dict(
            format=teardown, launch=ended.isoformat(), pid=4242, start='4242')) + '\n')
    return folder


def reading(tmp_path, rows):
    path = forms.record(tmp_path, rows)
    found = claude.inputs(path, PRODUCTION)
    state = claude.read_bound(path, PRODUCTION)[0]
    return SimpleNamespace(path=path, found=found, state=state, holds=' '.join(found.queue_holds))


def held(read, cause=background.GROUPED_UNPROVED):
    assert read.found.skip_counts['queue-operation', 'task notification queue unresolved'] == 1
    assert cause in read.holds
    assert read.state.pending_tools is None and read.state.queue_error is not None


# -- the record's half, on a stand-in background -------------------------------------------------------------------

def task(call, *, watch=False):
    """A root Bash task of the old launch, called and acknowledged before its turn's end at 3 s: an ordinary one by
    its own acknowledgement, or an inbox watch by its exactly acknowledged origin."""
    called, acked = forms.AT + timedelta(seconds=1), forms.AT + timedelta(seconds=2)
    source = SimpleNamespace(output=f'/synthetic/{call}', description=f'run {call}', named_by_command=False,
                             exact_acknowledgement=True)
    return background.Task(call, f'task-{call}', called, acked, version=NEW, called_at=called, acknowledged_at=acked,
                           bash_ack=None if watch else source, watch=source if watch else None)


def stand_in(*calls, watch=()):
    tasks = {call: task(call, watch=call in watch) for call in calls}
    return SimpleNamespace(session=forms.SESSION, tasks=tasks, unknown_calls=set(), seen=lambda task, at: None,
                           calls={}, early={}, unbound=False)


def killed(bg, call):
    found = bg.tasks[call]
    return (background.shell_notice_text(found, 'killed', found.bash_ack) if found.bash_ack is not None
            else background.shell_notice_text(found, 'killed'))


def feed(joiner, rows):
    taken = []
    for entry in rows:
        taken.append(joiner.take(entry, background.when(entry.get('timestamp')), queue_empty=True))
    return taken


def head():
    return [forms.row('system', 3, NEW, subtype='turn_duration', uuid=forms.END),
            dict(type='last-prompt', sessionId=forms.SESSION, lastPrompt='x', leafUuid=forms.END), dict(COST)]


def test_an_ordinary_bash_and_a_watch_their_two_dequeues_and_one_grouped_stop_complete_one_join():
    bg = stand_in('toolu_a', 'toolu_b', watch=('toolu_b',))
    joiner = background.GroupedRestart(bg)
    rows = [*head(), forms.queue('enqueue', 4, content=killed(bg, 'toolu_a')),
            forms.queue('enqueue', 4.001, content=killed(bg, 'toolu_b')), forms.queue('dequeue', 4.02),
            forms.queue('dequeue', 4.02), forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8),
            carrier(4.81)]
    assert feed(joiner, rows) == [False, False, False, True, True, True, True, True, True, True]
    [fact] = joiner.completed
    assert fact.calls == ('toolu_a', 'toolu_b') and fact.routes == 0 and not joiner.failures
    assert {task.phase for task in bg.tasks.values()} == {'ended-by-relaunch'}
    # Three labels against two kills: never counted against them, never bound to a task.
    assert AGGREGATE.count('<task-id>') == 3


@pytest.mark.parametrize('fault', ['extra-dequeue', 'missing-dequeue', 'second-stop', 'answer-between',
                                   'carrier-parent', 'carrier-version', 'carrier-content', 'stop-before-dequeue'])
def test_anything_else_inside_the_join_fails_it(fault):
    bg = stand_in('toolu_a')
    joiner = background.GroupedRestart(bg)
    rows = [*head(), forms.queue('enqueue', 4, content=killed(bg, 'toolu_a')), forms.queue('dequeue', 4.02),
            forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8), carrier(4.81)]
    if fault == 'extra-dequeue':
        rows.insert(5, forms.queue('dequeue', 4.03))
    elif fault == 'missing-dequeue':
        del rows[4]
    elif fault == 'second-stop':
        rows.insert(7, forms.queue('enqueue', 4.75, content=AGGREGATE))
    elif fault == 'answer-between':
        rows.insert(5, forms.row('assistant', 4.5, NEW, message=dict(role='assistant', content=[])))
    elif fault == 'carrier-parent':
        rows[-1] = carrier(4.81, parent='another-turn')
    elif fault == 'carrier-version':
        rows[-1] = carrier(4.81, version='2.1.331')
    elif fault == 'carrier-content':
        rows[-1] = carrier(4.81, content=AGGREGATE.replace('label-three', 'label-four'))
    else:
        rows[4], rows[5] = rows[5], rows[4]
    feed(joiner, rows)
    assert not joiner.completed and (joiner.failures or joiner.pending or joiner.phase != 'idle')


@pytest.mark.parametrize('fault', ['unknown-task', 'other-version', 'not-pending', 'called-after-turn', 'repeated',
                                   'queue-busy', 'unacknowledged', 'inexact-watch', 'undated-call', 'shared-task-id'])
def test_a_kill_of_no_proved_old_task_starts_nothing(fault):
    bg = stand_in('toolu_a')
    found = bg.tasks['toolu_a']
    text = killed(bg, 'toolu_a')
    if fault == 'unknown-task':
        bg.unknown_calls.add('toolu_a')
    elif fault == 'other-version':
        found.version = '2.1.331'
    elif fault == 'not-pending':
        found.phase = 'ended'
    elif fault == 'called-after-turn':
        found.latest = forms.AT + timedelta(seconds=3.5)
    elif fault == 'unacknowledged':
        found.bash_ack = None
    elif fault == 'inexact-watch':
        found.bash_ack, found.watch = None, SimpleNamespace(output='/o', description='d', exact_acknowledgement=False)
    elif fault == 'undated-call':
        found.called_at = None
    elif fault == 'shared-task-id':
        bg.tasks['toolu_twin'] = replace(task('toolu_twin'), task=found.task)
    joiner = background.GroupedRestart(bg)
    feed(joiner, head())
    first = joiner.take(forms.queue('enqueue', 4, content=text), forms.AT + timedelta(seconds=4),
                        queue_empty=fault != 'queue-busy')
    if fault == 'repeated':
        assert first is True
        assert joiner.take(forms.queue('enqueue', 4.001, content=text), forms.AT + timedelta(seconds=4.001),
                           queue_empty=True) is False
        assert joiner.failures
        return
    assert first is False and joiner.phase == 'idle' and not joiner.completed


def test_rows_of_another_release_are_never_taken():
    bg = stand_in('toolu_a')
    joiner = background.GroupedRestart(bg)
    rows = [forms.row('system', 3, '2.1.331', subtype='turn_duration', uuid=forms.END), *head()[1:],
            forms.queue('enqueue', 4, content=killed(bg, 'toolu_a'))]
    assert feed(joiner, rows) == [False] * 4 and joiner.phase == 'idle'


@pytest.mark.parametrize('place', [0, 1])
def test_a_route_row_at_either_measured_place_is_counted_as_bookkeeping(place):
    bg = stand_in('toolu_a')
    joiner = background.GroupedRestart(bg)
    rows = [*head(), forms.queue('enqueue', 4, content=killed(bg, 'toolu_a')), forms.queue('dequeue', 4.02),
            forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8), carrier(4.81)]
    rows.insert(2 if place == 0 else 7, route())
    feed(joiner, rows)
    [fact] = joiner.completed
    assert fact.routes == 1


@pytest.mark.parametrize('place', [0, 1])
@pytest.mark.parametrize('fault', ['added-key', 'missing-key', 'other-session', 'provider-type', 'repeated'])
def test_a_malformed_or_repeated_route_row_never_completes_the_join(place, fault):
    bg = stand_in('toolu_a')
    joiner = background.GroupedRestart(bg)
    rows = [*head(), forms.queue('enqueue', 4, content=killed(bg, 'toolu_a')), forms.queue('dequeue', 4.02),
            forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8), carrier(4.81)]
    bad = route()
    if fault == 'added-key':
        bad['extra'] = 'x'
    elif fault == 'missing-key':
        del bad['provider']
    elif fault == 'other-session':
        bad['sessionId'] = 'another-session'
    elif fault == 'provider-type':
        bad['provider'] = 7
    at = 2 if place == 0 else 7
    rows[at:at] = [route(), route()] if fault == 'repeated' else [bad]
    feed(joiner, rows)
    assert not joiner.completed
    if place == 1:  # inside the join: it fails, and holds
        assert joiner.failures


def test_a_route_row_anywhere_else_fails_the_join():
    bg = stand_in('toolu_a')
    joiner = background.GroupedRestart(bg)
    rows = [*head(), forms.queue('enqueue', 4, content=killed(bg, 'toolu_a')), route(), forms.queue('dequeue', 4.02),
            forms.queue('enqueue', 4.7, content=AGGREGATE), forms.queue('dequeue', 4.8), carrier(4.81)]
    feed(joiner, rows)
    assert not joiner.completed and joiner.failures


# -- the reading's half: proved again at every reading -------------------------------------------------------------

def facts(*, routes=0, turn_end=forms.AT + timedelta(seconds=3), carrier_at=forms.AT + timedelta(seconds=4.81),
          called=forms.AT + timedelta(seconds=1)):
    killed_task = background.GroupedTask('toolu_a', called, forms.AT + timedelta(seconds=2),
                                         forms.AT + timedelta(seconds=2))
    return (background.GroupedFacts((killed_task,), turn_end, (forms.AT + timedelta(seconds=4),),
                                    forms.AT + timedelta(seconds=4.7), carrier_at, NEW, routes),)


def proof(tmp_path, **options):
    trusted(tmp_path, **options)
    path = forms.record_path(tmp_path)
    scope = claude_watch.joined_launches(path, BINDING, 'background-stop')
    return scope, path


@pytest.mark.parametrize('routes', [0, 1, 2])
def test_the_immediately_previous_launch_with_its_format_two_teardown_proves_it(tmp_path, routes):
    """The lawful route rows (one at each measured place, counted by the join) are neutral here, as ruled for the
    ordinary reader: the join alone judges a route's form and place."""
    scope, path = proof(tmp_path)
    assert scope is not None and claude_watch.grouped_restarts(path, facts(routes=routes), *scope) == {0}


@pytest.mark.parametrize('case', ['format-one', 'no-teardown', 'teardown-of-another', 'third-launch',
                                  'turn-before-previous', 'carrier-before-launch', 'other-version',
                                  'called-two-launches-ago'])
def test_every_lost_or_stale_proof_holds(tmp_path, case):
    options, fact = {}, facts()
    if case == 'format-one':
        options['teardown'] = 1
    elif case == 'no-teardown':
        options['teardown'] = None
    elif case == 'teardown-of-another':
        options['ended'] = PREVIOUS_AT - timedelta(seconds=5)
        options['launches'] = (PREVIOUS_AT - timedelta(seconds=5), PREVIOUS_AT, LAUNCH_AT)
    elif case == 'third-launch':  # launched again since: the stop's launch is no longer the previous one
        options['launches'] = (PREVIOUS_AT, LAUNCH_AT, forms.AT + timedelta(seconds=20))
        options['ended'] = LAUNCH_AT
    elif case == 'turn-before-previous':
        fact = facts(turn_end=PREVIOUS_AT - timedelta(seconds=1))
    elif case == 'carrier-before-launch':
        fact = facts(carrier_at=LAUNCH_AT - timedelta(seconds=0.1))
    elif case == 'called-two-launches-ago':  # a task called before the previous launch began: never settled here
        fact = facts(called=PREVIOUS_AT - timedelta(seconds=1))
    else:
        options['version'] = '2.1.331'
    scope, path = proof(tmp_path, **options)
    assert scope is None or claude_watch.grouped_restarts(path, fact, *scope) == frozenset()


# -- the readers, end to end under a binding that admits the release ----------------------------------------------

def test_an_inexact_watch_origin_never_proves_the_grouped_stop(tmp_path):
    """The same sequence with forms.origin's inexact acknowledgement: no proved task, so the stop stays unresolved."""
    trusted(tmp_path)
    read = reading(tmp_path, sequence(watch=lambda: forms.origin(NEW)))
    assert read.found.skip_counts['queue-operation', 'task notification queue unresolved'] == 1
    assert read.state.pending_tools is None and read.state.queue_error is not None


def test_the_generated_sequence_settles_the_old_watch_in_every_reader(tmp_path):
    trusted(tmp_path)
    read = reading(tmp_path, sequence())
    assert read.found.skip_counts['queue-operation', 'task notification queue unresolved'] == 0
    assert 'grouped restart' not in read.holds
    assert read.state.pending_tools == () and read.state.queue_error is None


@pytest.mark.parametrize('routes', [(True, False), (False, True), (True, True)])
def test_the_measured_route_rows_in_place_settle_as_ever(tmp_path, routes):
    trusted(tmp_path)
    read = reading(tmp_path, sequence(routes=routes))
    assert read.found.skip_counts['queue-operation', 'task notification queue unresolved'] == 0
    assert not read.found.skip_counts['unknown', 'unknown row kind']
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert read.state.pending_tools == () and read.state.queue_error is None


@pytest.mark.parametrize('case', ['format-one', 'no-teardown', 'third-launch'])
def test_a_lost_proof_or_a_later_launch_holds_with_no_stale_success(tmp_path, case):
    if case == 'format-one':
        trusted(tmp_path, teardown=1)
    elif case == 'no-teardown':
        trusted(tmp_path, teardown=None)
    else:
        trusted(tmp_path)
        assert reading(tmp_path, sequence()).state.pending_tools == ()
        trusted(tmp_path, launches=(PREVIOUS_AT, LAUNCH_AT, forms.AT + timedelta(seconds=20)), ended=LAUNCH_AT)
    held(reading(tmp_path, sequence()))


@pytest.mark.parametrize('case', ['dequeues-missing', 'dequeue-extra', 'parent', 'version', 'new-turn'])
def test_a_broken_sequence_holds(tmp_path, case):
    trusted(tmp_path)
    if case == 'dequeues-missing':
        rows = sequence(dequeues=0)
    elif case == 'dequeue-extra':
        rows = sequence(dequeues=2)
    elif case == 'parent':
        rows = sequence(parent='another-turn')
    elif case == 'version':
        rows = sequence(version='2.1.331')
    else:
        rows = sequence(between=(forms.row('assistant', 4.5, NEW, message=dict(role='assistant', content=[])),))
    read = reading(tmp_path, rows)
    assert read.state.pending_tools is None or read.state.queue_error is not None


def test_each_append_reads_held_until_the_carrier_and_then_proved(tmp_path):
    trusted(tmp_path)
    rows = sequence()
    first = next(index for index, entry in enumerate(rows) if entry.get('operation') == 'enqueue')
    for end in range(first + 1, len(rows)):
        read = reading(tmp_path, rows[:end])
        assert read.state.pending_tools is None or read.state.queue_error is not None, end
    path = forms.record(tmp_path, rows[:-1])
    with path.open('a') as stream:
        stream.write(json.dumps(rows[-1]))  # the carrier unfinished: not taken
    assert claude.read_bound(path, PRODUCTION)[0].pending_tools is None
    with path.open('a') as stream:
        stream.write('\n')
    assert claude.read_bound(path, PRODUCTION)[0].pending_tools == ()



def test_the_teardown_record_is_asked_for_format_two_alone():
    assert launch_teardown.STRENGTHENED == (2,) and background.GROUPED_RESTART_VERSIONS == frozenset({NEW})


def ordinary_rows(bg, *calls):
    return [*head(), *(forms.queue('enqueue', 4 + 0.001 * index, content=killed(bg, call))
                       for index, call in enumerate(calls)),
            *(forms.queue('dequeue', 4.02) for _ in calls), forms.queue('enqueue', 4.7, content=AGGREGATE),
            forms.queue('dequeue', 4.8), carrier(4.81)]


@pytest.mark.parametrize('fault', ['last-prompt-session', 'dequeue-before-kill', 'carrier-before-dequeue',
                                   'two-late-routes', 'two-early-routes', 'task-left-pending', 'unknown-call',
                                   'open-call', 'interrupted'])
def test_each_further_fault_fails_or_never_starts_the_join(fault):
    bg = stand_in('toolu_a', 'toolu_b')
    rows = ordinary_rows(bg, 'toolu_a', 'toolu_b')
    joiner = background.GroupedRestart(bg)
    if fault == 'last-prompt-session':
        rows[1] = dict(rows[1], sessionId='foreign')
    elif fault == 'dequeue-before-kill':
        rows[5] = forms.queue('dequeue', 3.9)
    elif fault == 'carrier-before-dequeue':
        rows[-1] = carrier(4.75)
    elif fault == 'two-late-routes':
        rows[-1:-1] = [route(), route()]
    elif fault == 'two-early-routes':
        rows[2:2] = [route(), route()]
    elif fault == 'task-left-pending':  # a third task of the old launch runs on, never killed: not accounted for
        bg.tasks['toolu_c'] = task('toolu_c')
    elif fault == 'unknown-call':  # work the reading cannot place runs beside the killed tasks
        bg.unknown_calls.add('toolu_unknown')
    elif fault == 'open-call':
        bg.calls['toolu_open'] = ('Bash',)
    if fault == 'interrupted':
        feed(joiner, rows[:5])
        joiner.interrupt(forms.AT + timedelta(seconds=4.01))  # another reader took a row privately inside the join
        feed(joiner, rows[5:])
    else:
        feed(joiner, rows)
    assert not joiner.completed


def test_one_route_row_at_each_place_is_counted_once_each():
    bg = stand_in('toolu_a')
    rows = ordinary_rows(bg, 'toolu_a')
    rows.insert(-1, route())
    rows.insert(2, route())
    joiner = background.GroupedRestart(bg)
    feed(joiner, rows)
    [fact] = joiner.completed
    assert fact.routes == 2 and fact.calls == ('toolu_a',)


class Untouchable:
    """An opaque value that refuses every use: a reading that read, typed, compared, copied or showed it would fail."""
    def __getattribute__(self, name):
        raise AssertionError(f'the opaque credential was used ({name})')

    def __eq__(self, other):
        raise AssertionError('the opaque credential was compared')

    __hash__ = None


def test_the_full_measured_positive_two_kills_three_labels_and_both_route_rows():
    bg = stand_in('toolu_a', 'toolu_b', watch=('toolu_b',))
    joiner = background.GroupedRestart(bg)
    rows = ordinary_rows(bg, 'toolu_a', 'toolu_b')
    rows.insert(-1, route(Untouchable()))
    rows.insert(2, route(Untouchable()))
    feed(joiner, rows)
    [fact] = joiner.completed
    assert fact.calls == ('toolu_a', 'toolu_b') and fact.routes == 2 and not joiner.failures
    assert AGGREGATE.count('<task-id>') == 3

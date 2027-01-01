"""The automatic counted decision sets aside a person's seat's earlier launches' own unfinished background work only on
positive proof (generated Claude rows and stand-in readings only; no live process or record is read).

The full route runs the ship's own request to a person's seat, with the desk's shape: a mixed Remote Control row before
the request's root, watch calls and background shells of two earlier launches of the same record, a shell of this
launch, an earlier registration whose accepted batch delivered the request and whose notification was taken, and the
re-armed registered watch. The decision-level cases read the counted projection's own rules on stand-in readings: an
unresolved shell exit of an older launch than the one the teardown record names, an undated one, a qualifying pair (an
owned Agent and an exit mapped into that launch), and an Agent whose ownership is not proved.
"""
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import earlier_launches, seat as seat_module, trusted_files
from quarterdeck.harness import claude, claude_background, claude_children
from quarterdeck.harness.types import ActiveTool
from tests.contract import test_claude_2331_background as background_rows
from tests.contract import test_claude_331_bash_resume as bash_rows
from tests.contract import test_claude_own_watch as forms
from tests.unit.test_refresh_own_watch import refresh, remote_event  # noqa: F401 - the fixture, by its name

WRAPPER = 'sh /synthetic/wrapper.sh'
WATCH = 'qd inbox --wait'
NAME = 'quill'


def at(seconds):
    return forms.AT + timedelta(seconds=seconds)


def turn(name, seconds, command):
    """One whole turn that starts one acknowledged background shell, which the record never shows ended."""
    prompt, call, task = f'prompt-{name}', f'toolu_{name}', f'task{name.lower()}'
    given = forms.typed(seconds, prompt, f'Synthetic {name}.')
    given.update(uuid=prompt, parentUuid=None)
    started = forms.tool(seconds + .1, forms.NEW, call, 'Bash', command=command, description='Synthetic',
                         run_in_background=True)
    started.update(uuid=f'{name}-call', parentUuid=prompt)
    handle = (f'Command running in background with ID: {task}. Output is being written to: /synthetic/{task}.output. '
              + claude_background.BASH_ACK_GUIDANCE)
    ack = forms.row('user', seconds + .2, forms.NEW, uuid=f'{name}-ack', parentUuid=started['uuid'], promptId=prompt,
                    sourceToolAssistantUUID=started['uuid'], message=dict(role='user', content=[
                        dict(type='tool_result', tool_use_id=call, content=handle, is_error=False)]),
                    toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='', interrupted=False, isImage=False,
                                       noOutputExpected=False))
    answer = forms.row('assistant', seconds + .3, forms.NEW, uuid=f'{name}-answer', parentUuid=ack['uuid'],
                       message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done')]))
    duration = forms.row('system', seconds + .4, forms.NEW, uuid=f'{name}-duration', parentUuid=answer['uuid'],
                         subtype='turn_duration', durationMs=400)
    return [given, started, ack, answer, duration]


def rearm(rows):
    """The re-armed watch of the handoff's turn, apart from the earlier registration's watch it was copied from."""
    for row in rows:
        if row.get('uuid') == 'watch-call' and row['timestamp'] == forms.stamp(8):
            row['uuid'] = 'rearm-call'
            row['message']['content'][0]['id'] = 'toolu_RearmQuill'
        elif row.get('uuid') == 'watch-result':
            row.update(parentUuid='rearm-call', sourceToolAssistantUUID='rearm-call')
            block = row['message']['content'][0]
            block['tool_use_id'] = 'toolu_RearmQuill'
            block['content'] = block['content'].replace(forms.TASK, 'synthrearm').replace(forms.OUT,
                                                                                           '/synthetic/rearm.output')
            row['toolUseResult']['backgroundTaskId'] = 'synthrearm'
    for row in rows:
        if row.get('parentUuid') == 'watch-call' and row.get('uuid') != 'watch-result' and row['timestamp'] > forms.stamp(8):
            row['parentUuid'] = 'rearm-call'


def desk_shape(*, now=WRAPPER, later=False):
    def edit(rows):
        rearm(rows)
        earlier = [*turn('OldWatchOne', -50, WATCH), *turn('WrapperOne', -45, WRAPPER),
                   *turn('WrapperTwo', -20, WRAPPER), *turn('OldWatchTwo', -15, WATCH), *turn('WrapperNow', -4.8, now)]
        rows[:0] = [remote_event(mixed=True), *earlier]
        if later:
            rows.append(forms.typed(15, 'prompt-later', 'Synthetic later input'))
    return edit


def history(run, *, teardown=2, older_record=None):
    """The seat's trusted launch history (two earlier launches of the same record, then this one) and qd's own
    teardown record of the launch before this one."""
    trusted = trusted_files.folder(run.seat.ship.runtime, NAME)
    record = str(run.record)
    lines = [dict(at=forms.stamp(-60), record=older_record or record, harness='claude', pool='synthetic'),
             dict(at=forms.stamp(-30), record=record, harness='claude', pool='synthetic'),
             dict(at=run.launch.at, record=record, harness='claude', pool='synthetic')]
    (trusted / trusted_files.LAUNCHES).write_text(''.join(json.dumps(line) + '\n' for line in lines))
    (trusted / trusted_files.ENDED_LAUNCH).write_text(json.dumps(dict(format=teardown, launch=forms.stamp(-30),
                                                                      pid=4321, start='4322')) + '\n')


def census(monkeypatch, run, *, extra=()):
    """This user's processes as the census reads them: the program, its shell and the registered watch."""
    label = (run.seat.ship.runtime.parent, NAME)
    table = {3456: (3456, '733', 1, label, False), 300: (300, '301', 3456, label, False),
             197: (197, '732', 300, label, (None, None))}
    for item in extra:
        table[item[0]] = item
    monkeypatch.setattr(earlier_launches, '_table', lambda: dict(table))
    monkeypatch.setattr(seat_module, 'process_alive', lambda pid, start: (pid, str(start)) == (3456, '733'))


def prepared(refresh, monkeypatch, **options):  # noqa: F811 - the fixture is passed in
    history(refresh, **{key: options.pop(key) for key in ('teardown', 'older_record') if key in options})
    census(monkeypatch, refresh, extra=options.pop('extra', ()))
    return options


SHIP = pytest.mark.parametrize('refresh', ['ship'], indirect=True)


@SHIP
def test_the_desk_shaped_history_starts_fresh_once_on_the_ships_own_count(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    answer, use, staged, _, _, _ = refresh('armed', watched_request=True, edit=desk_shape(), act_as='desk',
                                           reason='compactions', count=2)
    assert answer.startswith(f'{NAME} started fresh'), answer
    assert use['phase'] != 'refused' and len(staged) == 1


@SHIP
def test_the_check_itself_passes_on_the_ships_own_count(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    actual, handoff = refresh('armed', watched_request=True, edit=desk_shape(), automatic=True)
    assert actual == (handoff, None)


@SHIP
def test_the_same_history_holds_without_the_ships_own_count(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=desk_shape())
    assert actual is None and reason


def test_a_persons_own_request_is_never_the_automatic_route(refresh, monkeypatch):  # noqa: F811
    history(refresh)
    census(monkeypatch, refresh)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=desk_shape(), automatic=True)
    assert actual is None and reason


@SHIP
@pytest.mark.parametrize('case', ['second-watch', 'unlabelled-watch', 'orphan-watch', 'teardown-format-1',
                                  'later-turn', 'watch-beside-the-registered-one'])
def test_every_unproved_part_holds(refresh, monkeypatch, case):  # noqa: F811
    label = (refresh.seat.ship.runtime.parent, NAME)
    extra = {'second-watch': ((610, '611', 300, label, (None, None)),),
             'unlabelled-watch': ((620, '621', 300, earlier_launches.NONE, (None, None)),),
             'orphan-watch': ((630, '631', 1, label, (None, None)),)}.get(case, ())
    prepared(refresh, monkeypatch, extra=extra, **({'teardown': 1} if case == 'teardown-format-1' else {}))
    edit = desk_shape(later=case == 'later-turn', now=WATCH if case == 'watch-beside-the-registered-one' else WRAPPER)
    (actual, reason), _ = refresh('armed', watched_request=True, edit=edit, automatic=True)
    assert actual is None and reason


# The same route through the reader's own record forms: the move's marks (a measured stopped notice and a shell
# relaunch cut at its tools-used row, as test_refresh_task_notice.moved builds them), and a linked Agent's exact root call
# with its acknowledged asynchronous launch and its closed child record (test_claude_completed_agent's direct call,
# test_claude_2331_background's launch and child).

MOVED_CALL, MOVED_TASK, CHILD = 'toolu_MovedShell', 'synthmoved', background_rows.CHILD


def shifted(rows, offset):
    names = ((forms.TASK, MOVED_TASK), (forms.CALL, MOVED_CALL), (forms.OUT, '/synthetic/moved.output'),
             (forms.END, 'moved-duration'))
    for original in rows:
        text = json.dumps(original)
        for old, new in names:
            text = text.replace(old, new)
        row = json.loads(text)
        if 'timestamp' in row:
            row['timestamp'] = (datetime.fromisoformat(row['timestamp']) + timedelta(seconds=offset)).isoformat()
        yield row


def moved(offset, *, dated=True):
    """An acknowledged ordinary background shell, its kill recorded and dequeued with no tools-used row after it, then
    the resume's stopped notice: the failure is that notice's row, dated or not."""
    rows = list(shifted(bash_rows.before_restart() + bash_rows.resume_rows()[:2], offset))
    stopped = dict(background_rows.stopped_notice(20, task=MOVED_TASK, call=MOVED_CALL)[-1], sessionId=forms.SESSION,
                   uuid='synthetic-stopped', timestamp=forms.stamp(offset + 6))
    if not dated:
        del stopped['timestamp']
    return [*rows, stopped]


def agent_turn(seconds):
    prompt = 'prompt-agent'
    given = forms.typed(seconds, prompt, 'Synthetic agent.')
    given.update(uuid=prompt, parentUuid=None)
    block = dict(type='tool_use', id='toolu_AgentOne', name='Agent', caller=dict(type='direct'),
                 input=dict(description='Synthetic', prompt='Synthetic.', subagent_type='example'))
    call = forms.row('assistant', seconds + .1, forms.NEW, uuid='agent-call', parentUuid=prompt,
                     message=dict(role='assistant', stop_reason='tool_use', content=[block]))
    launched = forms.row('user', seconds + .2, forms.NEW, uuid='agent-launch', parentUuid='agent-call',
                         sourceToolAssistantUUID='agent-call', promptId=prompt, message=dict(role='user', content=[
                             dict(type='tool_result', tool_use_id='toolu_AgentOne',
                                  content=[dict(type='text', text='synthetic launch result')])]),
                         toolUseResult=dict(isAsync=True, status='async_launched', agentId=CHILD,
                                            description='Synthetic', resolvedModel='synthetic-model',
                                            prompt='Synthetic.', outputFile='/synthetic/agent.output',
                                            canReadOutputFile=True, canContinueAgent=True))
    answer = forms.row('assistant', seconds + .3, forms.NEW, uuid='agent-answer', parentUuid='agent-launch',
                       message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done')]))
    duration = forms.row('system', seconds + .4, forms.NEW, uuid='agent-duration', parentUuid='agent-answer',
                         subtype='turn_duration', durationMs=400)
    return [given, call, launched, answer, duration]


def child_record(record, seconds):
    """The asynchronous Agent's own child record, closed: its prompt, its data-flow row and its answer."""
    rows = background_rows.child_rows()
    for index, row in enumerate(rows):
        row['sessionId'] = forms.SESSION
        if 'timestamp' in row:
            row['timestamp'] = forms.stamp(seconds + .3 + index * .1)
    path = Path(record).with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def desk_history(*, moved_at=-28, dated=True):
    """The desk's shape with real forms: an Agent and the watch call and shell of the older launch, the move's marks
    at MOVED_AT (inside the launch the teardown names at -28, inside the older one at -58), then the later launch's
    shell and watch call and this launch's shell."""
    def edit(rows):
        rearm(rows)
        older = [*agent_turn(-50), *turn('OldWatchOne', -44, WATCH), *turn('WrapperOne', -40, WRAPPER)]
        later = [*turn('WrapperTwo', -20, WRAPPER), *turn('OldWatchTwo', -15, WATCH), *turn('WrapperNow', -4.8, WRAPPER)]
        marks = moved(moved_at, dated=dated)
        earlier = [*marks, *older, *later] if moved_at < -30 else [*older, *marks, *later]
        rows[:0] = [remote_event(mixed=True), *earlier]
    return edit


@SHIP
def test_the_qualifying_pair_starts_fresh_once_through_the_readers_own_forms(refresh, monkeypatch):  # noqa: F811
    prepared(refresh, monkeypatch)
    child_record(refresh.record, -50)
    answer, use, staged, _, _, _ = refresh('armed', watched_request=True, edit=desk_history(), act_as='desk',
                                           reason='compactions', count=2)
    assert answer.startswith(f'{NAME} started fresh'), answer
    assert use['phase'] != 'refused' and len(staged) == 1


@SHIP
@pytest.mark.parametrize('case', ['exit-of-the-older-launch', 'undated-failure', 'agent-without-its-child-record',
                                  'no-ships-count'])
def test_each_unproved_form_holds_through_the_readers_own_forms(refresh, monkeypatch, case):  # noqa: F811
    prepared(refresh, monkeypatch)
    if case != 'agent-without-its-child-record':
        child_record(refresh.record, -50)
    edit = desk_history(moved_at=-58 if case == 'exit-of-the-older-launch' else -28, dated=case != 'undated-failure')
    (actual, reason), _ = refresh('armed', watched_request=True, edit=edit, automatic=case != 'no-ships-count')
    assert actual is None and reason


# The counted projection's own rules, on stand-in readings.

WINDOWS = ((at(-60), at(-30)), (at(-30), at(-5)))
PROOF = earlier_launches.Proof(WINDOWS, WINDOWS[1])
LAUNCHED = at(-5)
SESSION = forms.SESSION


def task(call, seconds, *, watch=False, acknowledged=True, **fields):
    started = at(seconds)
    return claude_background.Task(call, f'task-{call}', started, started + timedelta(seconds=.2), version=forms.NEW,
                                  called_at=started, acknowledged_at=started + timedelta(seconds=.1) if acknowledged
                                  else None, inbox_watch_started=started if watch else None, **fields)


def tool(item):
    return ActiveTool('Bash', item.started, item.inbox_watch_started)


AGENT = ActiveTool('Agent', at(-50))


def reading(tasks, *, exits=(), agents=(AGENT,), grouped=False):
    background = SimpleNamespace(tasks={item.call: item for item in tasks}, unknown_calls=set(),
                                 task_states=lambda: iter(tasks))
    failures = [(exit, when) for exit, when in exits]
    relaunch = SimpleNamespace(failures=failures,
                               unresolved_exits=lambda *_: iter(failures))
    children = SimpleNamespace(owned_agents=lambda proof, session, boot=None: agents if session == SESSION else None)
    return SimpleNamespace(background=background, bash_relaunch=relaunch, children=children,
                           grouped=SimpleNamespace(unknown=grouped), record=Path(f'/synthetic/{SESSION}.jsonl'))


def counted(view, tasks, *, child_doubt=True, bash_unknown=True, proof=PROOF, extra=(AGENT,)):
    state = SimpleNamespace(active_tools=(*extra, *(tool(item) for item in tasks)))
    return claude._Reader._counted_owned(view, (proof, LAUNCHED), state, child_doubt, bash_unknown, None, set(), set())


def owned(view, tasks, **options):
    found = counted(view, tasks, **options)
    return None if found is None else found[0]


def pair(**exit_fields):
    old = task('toolu_Old', -20)
    wrapper = task('toolu_WrapperNow', -4)
    registered = task('toolu_Rearm', -3, watch=True)
    exit = SimpleNamespace(task=old, at=at(-12))
    when = exit_fields.pop('failure_at', at(-10))
    for key, value in exit_fields.items():
        setattr(exit, key, value)
    return [old, wrapper, registered], exit, when


def test_a_qualifying_pair_is_set_aside_and_the_registered_watch_never_is():
    tasks, exit, when = pair()
    found, mapped = counted(reading(tasks, exits=[(exit, when)]), tasks)
    assert Counter(found) == Counter([AGENT, tool(tasks[0]), tool(tasks[1])])
    assert mapped == {'toolu_Old'}


def test_a_shell_acknowledged_across_the_launch_boundary_is_not_set_aside():
    crossing = claude_background.Task('toolu_Crossing', 'task-crossing', at(-30.2), at(-29.8), version=forms.NEW,
                                      called_at=at(-30.2), acknowledged_at=at(-29.9))
    registered = task('toolu_Rearm', -3, watch=True)
    tasks = [crossing, registered]
    assert owned(reading(tasks), tasks, child_doubt=False, bash_unknown=False, extra=()) == ()


@pytest.mark.parametrize(('case', 'known'), [('mapped', True), ('not-mapped', False), ('child-doubt', False),
                                              ('no-sources', False), ('root-unknown', False), ('unbound', False),
                                              ('nothing-unknown', False)])
def test_unknown_pending_tools_are_known_only_where_the_mapped_exits_alone_make_them(case, known):
    phase = 'pending' if case == 'nothing-unknown' else 'unknown'
    old = claude_background.Task('toolu_Old', 'task-old', at(-20), at(-19), phase=phase, version=forms.NEW,
                                 called_at=at(-20), acknowledged_at=at(-19.9))
    view = SimpleNamespace(
        children=SimpleNamespace(extra_sources=None if case == 'no-sources' else (case == 'child-doubt', (), {})),
        background=SimpleNamespace(unbound={'x'} if case == 'unbound' else {}, early={}, unknown_calls=set(),
                                   task_states=lambda: iter([old])))
    root = SimpleNamespace(pending_tools=None if case == 'root-unknown' else ())
    mapped = frozenset() if case == 'not-mapped' else frozenset({'toolu_Old'})
    assert claude._Reader._counted_pending_known(view, root, mapped) is known


def test_an_exit_of_a_launch_older_than_the_one_the_teardown_names_holds():
    tasks, exit, when = pair()
    exit.task = tasks[0] = task('toolu_Old', -50)  # called in the older launch, as the 18 December exit was
    assert owned(reading(tasks, exits=[(exit, when)]), tasks) is None


@pytest.mark.parametrize('fault', ['undated-failure', 'undated-exit', 'later-evidence', 'undated-evidence',
                                   'unacknowledged', 'restart-watch', 'no-teardown-launch', 'grouped'])
def test_any_other_unresolved_exit_holds(fault):
    tasks, exit, when = pair()
    proof = PROOF
    if fault == 'undated-failure':
        when = None
    elif fault == 'undated-exit':
        exit.at = None
    elif fault == 'later-evidence':
        exit.task = tasks[0] = task('toolu_Old', -20, other_evidence_at=at(-2))
    elif fault == 'undated-evidence':
        exit.task = tasks[0] = task('toolu_Old', -20, undated_evidence=True)
    elif fault == 'unacknowledged':
        exit.task = tasks[0] = task('toolu_Old', -20, acknowledged=False)
    elif fault == 'no-teardown-launch':
        proof = earlier_launches.Proof(WINDOWS, None)
    view = reading(tasks, exits=[] if fault == 'restart-watch' else [(exit, when)], grouped=fault == 'grouped')
    if fault == 'restart-watch':
        view.bash_relaunch.unresolved_exits = lambda *_: iter([(exit, exit.at)])
    assert owned(view, tasks, proof=proof) is None


def test_an_agent_whose_ownership_is_not_proved_holds():
    tasks, exit, when = pair()
    assert owned(reading(tasks, exits=[(exit, when)], agents=None), tasks) is None


def test_without_doubt_only_positively_owned_shells_are_set_aside():
    earlier = task('toolu_Earlier', -40)
    unacknowledged = task('toolu_Unacknowledged', -35, acknowledged=False)
    other_watch = task('toolu_OtherWatch', -4.5, watch=True)  # a watch call of this launch: never set aside
    wrapper = task('toolu_WrapperNow', -4)
    registered = task('toolu_Rearm', -3, watch=True)
    tasks = [earlier, unacknowledged, other_watch, wrapper, registered]
    found = owned(reading(tasks), tasks, child_doubt=False, bash_unknown=False, extra=())
    assert Counter(found) == Counter([tool(earlier), tool(wrapper)])


def leaf(**fields):
    return SimpleNamespace(**dict(dict(known=True, open=False, live={}, queued=False), **fields))


def children(*, doubt=False, kind='agent', sessions=(SESSION,), agents=None, uuids=1, calls=1, returns=1, claims=1,
             leaves=None):
    agent = claude_children.Agent('Agent', at(-50), forms.NEW, child='child-one', acknowledged=at(-49.5),
                                  output='/synthetic/child.output', call_uuid='agent-call')
    agents = {'toolu_Agent': agent} if agents is None else agents
    leaves = {'child-one': leaf()} if leaves is None else leaves
    causes = frozenset({('reader',)}) if doubt else frozenset()
    return SimpleNamespace(extra_sources=(doubt, ((AGENT, (kind, 'toolu_Agent')),), leaves, causes, False),
                           sessions=set(sessions),
                           agents=agents, uuids=Counter({'agent-call': uuids}), calls=Counter({'toolu_Agent': calls}),
                           returns=Counter({'toolu_Agent': returns}), claims=Counter({'child-one': claims}))


def test_an_agent_with_its_exact_root_call_and_one_acknowledged_launch_is_owned():
    assert claude_children.Children.owned_agents(children(), PROOF, SESSION) == (AGENT,)


@pytest.mark.parametrize('fault', ['doubt', 'live-child-call', 'unassociated-child', 'other-session', 'no-root-call',
                                   'seen-twice', 'returned-twice', 'claimed-twice', 'shared-child', 'no-child-record',
                                   'open-child', 'live-child', 'queued-child', 'unknown-child',
                                   'acknowledged-in-another-launch', 'outside-every-launch', 'no-output'])
def test_every_other_agent_holds(fault):
    options = {'doubt': dict(doubt=True), 'live-child-call': dict(kind='live'),
               'unassociated-child': dict(kind='unassociated'), 'other-session': dict(sessions=(SESSION, 'other')),
               'seen-twice': dict(uuids=2), 'returned-twice': dict(returns=2), 'claimed-twice': dict(claims=2),
               'no-child-record': dict(leaves={}), 'open-child': dict(leaves={'child-one': leaf(open=True)}),
               'live-child': dict(leaves={'child-one': leaf(live={'x': AGENT})}),
               'queued-child': dict(leaves={'child-one': leaf(queued=True)}),
               'unknown-child': dict(leaves={'child-one': leaf(known=False)})}.get(fault, {})
    view = children(**options)
    agent = view.agents.get('toolu_Agent')
    if fault == 'no-root-call':
        agent.call_uuid = None
    elif fault == 'shared-child':
        view.agents['toolu_Other'] = claude_children.Agent('Agent', at(-48), forms.NEW, child='child-one')
    elif fault == 'acknowledged-in-another-launch':
        agent.acknowledged = at(-20)
    elif fault == 'outside-every-launch':
        agent.started = agent.acknowledged = at(-70)
    elif fault == 'no-output':
        agent.output = None
    assert claude_children.Children.owned_agents(view, PROOF, SESSION) is None


def test_a_projection_that_read_nothing_owns_nothing():
    view = children()
    view.extra_sources = None
    assert claude_children.Children.owned_agents(view, PROOF, SESSION) is None


def counted_state(tools):
    return claude._ClaudeState(active_tools=tuple(tools), pending_tools=None)


def test_the_set_aside_keeps_the_registered_watch_alone():
    old, wrapper, registered = (tool(task('toolu_Old', -20)), tool(task('toolu_WrapperNow', -4)),
                                tool(task('toolu_Rearm', -3, watch=True)))
    state = counted_state([old, wrapper, registered])
    kept, why = claude.ClaudeHarness.counted_set_aside(state, (state.active_tools, (old, wrapper)), at(-3))
    assert why is None and kept.active_tools == (registered,) and kept.pending_tools == ('Bash',)


@pytest.mark.parametrize('fault', ['unproved', 'changed', 'ambiguous', 'registered', 'open-tool'])
def test_the_set_aside_holds_on_doubt(fault):
    old, registered = tool(task('toolu_Old', -20)), tool(task('toolu_Rearm', -3, watch=True))
    tools = [old, old, registered] if fault == 'ambiguous' else [old, registered]
    state = counted_state(tools)
    if fault == 'open-tool':
        state = claude._ClaudeState(active_tools=tuple(tools), pending_tools=None, open_tool='Bash')
    counted = {'unproved': None, 'changed': ((registered,), (old,)), 'registered': (tuple(tools), (old, registered))
               }.get(fault, (tuple(tools), (old,)))
    kept, why = claude.ClaudeHarness.counted_set_aside(state, counted, at(-3))
    assert why is not None and kept is state


@pytest.mark.parametrize('proved', [True, False])
def test_a_sole_registered_watch_reads_its_rivals_without_the_proved_old_calls(monkeypatch, proved):
    from quarterdeck import handoff_refresh, inbox_watch
    old = claude_background.WatchCall('toolu_Old', at(-50), None, False)
    rearm = claude_background.WatchCall('toolu_Rearm', at(8), None, False)
    registration = dict(watch=f'197 {forms.stamp(8.5)}', previous=forms.stamp(-5), generation='a' * 32)
    monkeypatch.setattr(inbox_watch, 'unoffered_registration', lambda *_: registration)
    judged, rivals = [], []
    monkeypatch.setattr(inbox_watch, 'current', lambda seat, started, calls: judged.append(calls) or True)

    def acknowledgement(launched, registered, previous, ended):
        rivals.append(ended)
        return dict(call='toolu_Rearm')

    background = SimpleNamespace(watch_inventory=lambda: (old, rearm), watch_acknowledgement=acknowledgement)
    seat = SimpleNamespace(name=NAME, ship=SimpleNamespace(runtime=Path('/synthetic/runtime')),
                           harness=SimpleNamespace())
    watch = ActiveTool('Bash', at(8), at(8))
    state = claude._ClaudeState(active_tools=(watch,), pending_tools=('Bash',), watch_calls=(old, rearm))
    why = handoff_refresh._refresh_watch_rest(seat, SimpleNamespace(at=forms.stamp(-5)), state, None, background,
                                              SimpleNamespace(call='toolu_Rearm', called_at=at(8)),
                                              handoff_closed_at=None, earlier=PROOF if proved else None)
    assert why is None
    assert ('toolu_Old' in rivals[0]) is proved
    assert [entry.call for entry in judged[0]] == (['toolu_Rearm'] if proved else ['toolu_Old', 'toolu_Rearm'])


# A launch proved ended by a machine restart (earlier_launches.ended_by_boot): its window ends at the boot.

BOOT_PROOF = earlier_launches.Proof(WINDOWS, (at(-30), at(-15)))


def test_a_restart_proved_window_maps_an_exit_dated_before_the_boot():
    tasks, exit, when = pair(failure_at=at(-18))
    exit.task = tasks[0] = task('toolu_Old', -25)
    exit.at = at(-20)
    found, mapped = counted(reading(tasks, exits=[(exit, when)]), tasks, proof=BOOT_PROOF)
    assert mapped == {'toolu_Old'} and tool(tasks[0]) in found


@pytest.mark.parametrize('after', ['failure', 'exit', 'task'])
def test_a_restart_proved_window_never_maps_evidence_dated_after_the_boot(after):
    """Rows written after the boot are the resumed launch's, inside or outside the old launch's journal window."""
    tasks, exit, when = pair(failure_at=at(-18))
    exit.task = tasks[0] = task('toolu_Old', -25)
    exit.at = at(-20)
    if after == 'failure':
        when = at(-12)
    elif after == 'exit':
        exit.at = at(-12)
    else:
        exit.task = tasks[0] = task('toolu_Old', -14)
    assert owned(reading(tasks, exits=[(exit, when)]), tasks, proof=BOOT_PROOF) is None

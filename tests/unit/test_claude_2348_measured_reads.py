"""Three reads Claude Code 2.1.348 needs, measured 16 Dec 2026 on two disposable 2.1.348 sessions (names, order and
equality only), each bound to that release alone; every other release reads exactly as before.

1. Request copies: api-request-blob rows repeat whole tool blocks of the transcript. A copy identical to its one
   earlier original, once, in a well-formed blob of the same session and role, is that block again.
2. The TaskStop search: TaskStop is offered only deferred, and the task step searches for it once, with exactly the
   arguments {query: select:TaskStop}. The hook admits that search on a measured release only; the reader takes it only
   in the measured transcript order (job call, its acknowledgement, the search in a row of its own, its one successful
   result, the stop) and still requires the bound stop. A stop with no search reads as before. On 2.1.352, 2.1.353 and
   2.1.355 the search carries a count beside the query, {query: select:TaskStop, max_results: an int}; there the
   search is required and its one result block has no is_error key at all, and the one-key form is not read.
3. The finished agent notice names the Agent call: its header carries tool-use-id, equal to the Agent call's id. Every
   other requirement of the finished form stays.

Rows are generated here; nothing is read from a seat or a provider.
"""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background as background
from quarterdeck.harness import claude_qualification_evidence as native
from quarterdeck.harness import claude_qualification_hook as hook
from quarterdeck.harness import claude_qualification_seat as seats
from quarterdeck.harness import claude_qualification_shapes as shapes
from tests.contract.test_claude_2331_background import agent_notice

from . import test_claude_absorbed_chain as watch
from . import test_claude_qualification_pair as pair
from .test_claude_qualification import (CANDIDATE_VERSION, SESSION, end, fields, jsonl, moment, old_rows, response,
                                        root, row, world)

FIVE = ('root-turn', 'bash-timed', 'busy-watch', 'queue-settlement', 'own-watch')


def test_each_read_is_bound_to_its_measured_releases_alone():
    """The request copies and the finished header were measured on 2.1.348 and again, the same, on 2.1.351, on 2.1.352,
    on 2.1.353, on 2.1.355 and on 2.1.358; the one-key TaskStop search on 2.1.348 alone (2.1.351 stops without it), and
    the counted search on 2.1.352, 2.1.353 and 2.1.355 alone, each measured on its own run. 2.1.354, 2.1.356 and
    2.1.357 were never measured for these reads."""
    assert native.REQUEST_COPY_VERSIONS == frozenset({'2.1.348', '2.1.351', '2.1.352', '2.1.353', '2.1.355', '2.1.358'})
    assert native.TASK_SEARCH_VERSIONS == frozenset({'2.1.348'})
    assert native.TASK_SEARCH_COUNTED_VERSIONS == frozenset({'2.1.352', '2.1.353', '2.1.355'})
    assert hook.TASK_SEARCH_COUNT_BOUND == 100
    assert background.FINISHED_CALL_VERSIONS == frozenset({'2.1.348', '2.1.351', '2.1.352', '2.1.353', '2.1.355',
                                                           '2.1.358'})
    # unmeasured unless named
    assert CANDIDATE_VERSION not in ('2.1.348', '2.1.351', '2.1.352', '2.1.353', '2.1.355', '2.1.358')


# -- 1. request copies -------------------------------------------------------------------------------------------

@pytest.fixture
def copies(monkeypatch):
    monkeypatch.setattr(native, 'REQUEST_COPY_VERSIONS', frozenset({CANDIDATE_VERSION}))


def explained(world, name, rows):
    data = watch.data_for(world, rows, prefix_rows=old_rows())
    if name in ('queue-settlement', 'own-watch'):
        del data['submission']
    return watch.explained(world, name, data)


def blob(items, *, role='user', **changes):
    return dict(type='api-request-blob', sessionId=SESSION, hash='a' * 64, message=dict(role=role, content=items),
                **changes)


def by_uuid(rows, uid):
    return next(i for i, item in enumerate(rows) if item.get('uuid') == uid)


def block(rows, uid, kind):
    found = [deepcopy(item) for item in rows[by_uuid(rows, uid)]['message']['content']
             if isinstance(item, dict) and item.get('type') == kind]
    assert len(found) == 1
    return found[0]


def with_copy(form, *, at=None, **changes):
    """The paired wrapped turn with its callback (the 2.1.348 shape), and one blob after the typed attachment: the
    foreground result's copy ('result', as on 2.1.348) or the watch and foreground calls' copies ('calls')."""
    rows = pair.callback()
    if form == 'result':
        copy = blob([block(rows, 'foreground-result', 'tool_result'), dict(type='text', text='synthetic')], **changes)
    else:
        copy = blob([block(rows, 'watch-call', 'tool_use'), block(rows, 'foreground', 'tool_use')],
                    role='assistant', **changes)
    rows.insert(by_uuid(rows, 'absorbed-queue') + 1 if at is None else at, copy)
    return rows


UNMEASURED = {
    'result': dict.fromkeys(('root-turn', 'bash-timed', 'busy-watch'), 'wrapped chain')
    | {'queue-settlement': 'absorbed into the running turn', 'own-watch': 'paired watch completion'},
    'calls': dict.fromkeys(('root-turn', 'bash-timed', 'busy-watch'), 'wrapped chain')
    | {'queue-settlement': 'absorbed into the running turn', 'own-watch': 'three distinct watches'},
}


@pytest.mark.parametrize('name', FIVE)
def test_the_paired_turn_without_copies_reads_as_before(world, name):
    assert explained(world, name, pair.callback()) == (True, None)


@pytest.mark.parametrize('form', sorted(UNMEASURED))
@pytest.mark.parametrize('name', FIVE)
def test_an_unmeasured_release_still_counts_a_copy_as_a_second_block(world, form, name):
    assert explained(world, name, with_copy(form)) == (False, UNMEASURED[form][name])


@pytest.mark.parametrize('form', sorted(UNMEASURED))
@pytest.mark.parametrize('name', FIVE)
def test_the_measured_copy_is_the_same_block(world, copies, form, name):
    assert explained(world, name, with_copy(form)) == (True, None)


def faulted(fault):
    rows = with_copy('result')
    copied = rows[by_uuid(rows, 'absorbed-queue') + 1]
    if fault == 'second copy':
        rows.insert(by_uuid(rows, 'absorbed-queue') + 2, dict(deepcopy(copied), hash='b' * 64))
    elif fault == 'twice in one blob':
        copied['message']['content'].insert(0, deepcopy(copied['message']['content'][0]))
    elif fault == 'before its original':
        rows.remove(copied)
        rows.insert(by_uuid(rows, 'foreground-result'), copied)
    elif fault == 'changed copy':
        copied['message']['content'][0]['is_error'] = True
    elif fault == 'other role':
        copied['message']['role'] = 'assistant'
    elif fault == 'other session':
        copied['sessionId'] = 'other'
    elif fault == 'extra key':
        copied['uuid'] = 'blob'
    elif fault == 'invalid hash':
        copied['hash'] = 'not-a-hash'
    elif fault == 'unmeasured item':
        copied['message']['content'].append(dict(type='image'))
    elif fault == 'transcript repeat':
        rows[rows.index(copied)] = dict(deepcopy(rows[by_uuid(rows, 'foreground-result')]), uuid='again')
    return rows


@pytest.mark.parametrize('fault', ['second copy', 'twice in one blob', 'before its original', 'changed copy',
                                   'other role', 'other session', 'extra key', 'invalid hash', 'unmeasured item',
                                   'transcript repeat'])
@pytest.mark.parametrize('name', FIVE)
def test_any_other_repetition_still_counts(world, copies, fault, name):
    assert explained(world, name, faulted(fault))[0] is False


def test_an_identical_copy_beside_a_changed_one_in_the_same_blob_still_counts(world, copies):
    rows = with_copy('result')
    copied = rows[by_uuid(rows, 'absorbed-queue') + 1]
    changed = dict(deepcopy(copied['message']['content'][0]), content='changed')
    copied['message']['content'].append(changed)
    assert explained(world, 'root-turn', rows)[0] is False
    rows = with_copy('calls')
    copied = rows[by_uuid(rows, 'absorbed-queue') + 1]
    changed = deepcopy(copied['message']['content'][0])
    changed['input']['description'] = 'changed'
    copied['message']['content'].insert(0, changed)
    assert explained(world, 'own-watch', rows)[0] is False


@pytest.mark.parametrize('value, reads', [(False, True), (0, False)])
def test_a_result_copy_must_match_its_original_by_type(world, copies, value, reads):
    rows = with_copy('result')
    rows[by_uuid(rows, 'foreground-result')]['message']['content'][0]['is_error'] = False
    rows[by_uuid(rows, 'absorbed-queue') + 1]['message']['content'][0]['is_error'] = value
    assert explained(world, 'root-turn', rows)[0] is reads


@pytest.mark.parametrize('value, reads', [(True, True), (1, False), ('true', False)])
def test_a_call_copy_must_match_its_original_by_type(world, copies, value, reads):
    rows = with_copy('calls')
    rows[by_uuid(rows, 'absorbed-queue') + 1]['message']['content'][0]['input']['run_in_background'] = value
    assert explained(world, 'own-watch', rows)[0] is reads


def test_the_type_sensitive_equality():
    assert native._same({'a': [True, 1]}, {'a': [True, 1]})
    assert not native._same(True, 1) and not native._same(1, 1.0) and not native._same(False, 0)
    assert not native._same({'a': 1}, {'a': 1, 'b': 2}) and not native._same([1], [1, 1])


@pytest.mark.parametrize('form', sorted(UNMEASURED))
@pytest.mark.parametrize('version, reads', [('2.1.348', True), ('2.1.351', True), ('2.1.352', True),
                                            ('2.1.353', True), ('2.1.355', True), ('2.1.350', False),
                                            ('2.1.354', False), ('2.1.356', False),
                                            ('2.1.352-1', False), ('2.1.352.0', False), ('2.1.3520', False),
                                            ('2.1.353-1', False), ('2.1.353.0', False), ('2.1.3530', False),
                                            ('2.1.355-1', False), ('2.1.355.0', False), ('2.1.3550', False),
                                            ('2.1.358', True), ('2.1.357', False), ('2.1.359', False),
                                            ('2.1.358-1', False), ('2.1.358.0', False), ('2.1.3580', False),
                                            ('2.1.331', False)])
def test_the_measured_releases_read_a_copy_and_their_neighbours_do_not(form, version, reads):
    """_unique_result on the real version sets: a measured release reads its one copy as the same block; an
    unmeasured neighbour still counts it as a second one."""
    rows = with_copy(form)
    kind = 'tool_result' if form == 'result' else 'tool_use'
    ident = 'foreground-result' if form == 'result' else 'foreground'
    target = block(rows, ident, kind)
    call = target['tool_use_id'] if kind == 'tool_result' else target['id']
    start = next(i for i, item in enumerate(rows) if item.get('type') == 'assistant' and any(
        part.get('id') == call for part in item['message']['content'] if isinstance(part, dict)))
    ack = next(i for i, item in enumerate(rows) if item.get('type') == 'user' and any(
        part.get('tool_use_id') == call for part in item['message']['content'] if isinstance(part, dict)))
    assert native._unique_result(rows, start, ack, version) is reads
    assert native._unique_result(rows, start, ack) is False  # no version named: every repetition counts


def test_a_changed_call_copy_still_counts(world, copies):
    rows = with_copy('calls')
    rows[by_uuid(rows, 'absorbed-queue') + 1]['message']['content'][0]['input']['description'] = 'other'
    assert explained(world, 'own-watch', rows) == (False, 'three distinct watches')


# -- 2. the TaskStop search: the hook -----------------------------------------------------------------------------

def search_event(**arguments):
    return dict(hook_event_name='PreToolUse', tool_name='ToolSearch', tool_input=arguments)


MEASURED_SEARCH = dict(query=hook.TASK_SEARCH)


def marked(folder, *, task=True, release=True):
    if task:
        (folder / '.qualification-task').touch()
    if release:
        (folder / hook.TASK_SEARCH_MARK).touch()
    return folder


def test_the_measured_search_is_admitted_once_in_the_task_step(tmp_path):
    marked(tmp_path)
    assert [hook.decide(tmp_path, search_event(**MEASURED_SEARCH)) for _ in range(2)] == [
        (True, 'task-search'), (False, 'task-search-claimed')]


@pytest.mark.parametrize('arguments', [
    dict(query=hook.TASK_SEARCH, max_results=1), dict(query=hook.TASK_SEARCH, max_results='1'),
    dict(query=hook.TASK_SEARCH, max_results=True), dict(query=hook.TASK_SEARCH, max_results=1.0),
    dict(query='TaskStop', max_results=1), dict(query='select:TaskStop,Bash', max_results=1),
    dict(query=hook.TASK_SEARCH, max_results=1, other=2), dict(max_results=1),
])
def test_any_other_search_is_refused(tmp_path, arguments):
    assert hook.decide(marked(tmp_path), search_event(**arguments)) == (False, 'task-search-mode')
    assert not (tmp_path / '.qualification-task-searched').exists()


def test_the_search_is_closed_outside_the_task_step(tmp_path):
    assert hook.decide(marked(tmp_path, task=False), search_event(**MEASURED_SEARCH)) == (False, 'task-search-closed')


def test_without_the_release_mark_a_search_is_refused_as_before(tmp_path):
    assert hook.decide(marked(tmp_path, release=False), search_event(**MEASURED_SEARCH)) == (False, 'tool-not-admitted')


def test_the_search_codes_are_fixed_and_the_shapes_keep_them():
    assert 'task-search' in hook.ALLOWED_CODES
    assert {'task-search-closed', 'task-search-mode', 'task-search-claimed'} <= set(hook.REFUSED_CODES)
    assert not set(hook.ALLOWED_CODES) & set(hook.REFUSED_CODES)
    assert 'ToolSearch' not in hook.KNOWN_TOOLS  # its decisions keep the tool as '<other>', named by their code
    lines = [{'tool': '<other>', 'decision': 'allowed', 'code': 'task-search'},
             {'tool': '<other>', 'decision': 'refused', 'code': 'task-search-mode'}]
    kept = shapes.tool_decisions(''.join(json.dumps(line) + '\n' for line in lines).encode())
    assert kept['count'] == 2 and kept['unrecognized'] == 0


@pytest.mark.parametrize('version, mark', [('2.1.348', True), (CANDIDATE_VERSION, False)])
def test_the_collector_marks_the_search_for_a_measured_release_alone(tmp_path, version, mark):
    seen = []
    waits = iter([True, None, None])
    fake = SimpleNamespace(seat=SimpleNamespace(ship=SimpleNamespace(workspace=tmp_path)),
                           candidate=forms.Artifact(version, '1' * 64), ready=None, child_capture=None,
                           wait=lambda ticket, observe: next(waits), record_capture=lambda name: None)
    fake.press_input = lambda ticket: seen.append(((tmp_path / hook.TASK_SEARCH_MARK).exists(),
                                                   (tmp_path / '.qualification-task').exists()))
    assert list(seats.Collector.task_input(fake, SimpleNamespace(children=1))) == []
    assert seen == [(mark, True)]
    assert not (tmp_path / hook.TASK_SEARCH_MARK).exists() and not (tmp_path / '.qualification-task').exists()


# -- 2. the TaskStop search: the reader ---------------------------------------------------------------------------

@pytest.fixture
def searched(monkeypatch):
    monkeypatch.setattr(native, 'TASK_SEARCH_VERSIONS', frozenset({CANDIDATE_VERSION}))


TASK, SHELL = 'synthshell', 'toolu_SynthShell'


def call(second, uid, parent, name, tool_id, **arguments):
    return response(second, uid, parent, content=[dict(type='tool_use', name=name, id=tool_id, input=arguments)])


def answer(second, uid, parent, tool_id, **changes):
    item = dict(type='tool_result', tool_use_id=tool_id, content='synthetic')
    item.update(changes.pop('block', {}))
    return row('user', second, uid, parent, message=dict(role='user', content=[item]), **changes)


def task_rows(*, search=MEASURED_SEARCH, searches=1, place='between', error=False, stop=True):
    """The task turn: the background job and its acknowledgement, the search (none, one or two), the stop and its
    mirror, the reply and the close, one linked chain."""
    rows = [root(21, 'task', native.TASK),
            call(22, 'job', 'task', 'Bash', SHELL, command=native.BACKGROUND, run_in_background=True),
            answer(23, 'job-ack', 'job', SHELL, toolUseResult=dict(backgroundTaskId=TASK))]
    mirror = dict(message=f'Successfully stopped task: {TASK} ({native.BACKGROUND})', task_id=TASK,
                  task_type='local_bash', command=native.BACKGROUND)
    steps = []
    for n in range(searches if search is not None else 0):
        steps.append(('search', n))
    if stop:
        steps.insert(len(steps) if place == 'between' else 0, ('stop', 0))  # 'after stop': the stop comes first
    second, parent = 24.0, 'job-ack'
    built = []
    for kind, n in steps:
        uid, tool_id = (f'search-{n}', f'toolu_SynthSearch{n}') if kind == 'search' else ('stop', 'toolu_SynthStop')
        if kind == 'search':
            built += [call(second, uid, parent, 'ToolSearch', tool_id, **search),
                      answer(second + .5, f'{uid}-result', uid, tool_id, block=dict(is_error=True) if error else {})]
        else:
            built += [call(second, uid, parent, 'TaskStop', tool_id, task_id=TASK),
                      answer(second + .5, 'stop-result', uid, tool_id, toolUseResult=mirror)]
        second, parent = second + 1, built[-1]['uuid']
    rows += built + [response(second, 'reply', parent), end(second + 1, 'close', 'reply')]
    return rows


def task_reason(world, rows, name='background-stop'):
    case = forms.BY_NAME[name]
    data = fields(world, case)
    data['record'] = jsonl(rows)
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    raw = forms.canonical(data)
    return native.matches(case, artifact, raw), native.explain(case, artifact, raw)[0]


def test_a_stop_without_a_search_reads_as_before_on_any_release(world, searched):
    assert task_reason(world, task_rows(search=None)) == (True, None)


def test_the_measured_search_then_the_bound_stop_is_read_on_its_release(world, searched):
    assert task_reason(world, task_rows()) == (True, None)


def test_an_unmeasured_release_reads_its_chain_as_before(world):
    assert task_reason(world, task_rows()) == (True, None)  # no rule there, exactly as before this change
    assert task_reason(world, task_rows(search=dict(query='other', max_results=1))) == (True, None)


@pytest.mark.parametrize('rows, reason', [
    (lambda: task_rows(search=dict(query='TaskStop', max_results=1)), 'task search'),
    (lambda: task_rows(search=dict(query=hook.TASK_SEARCH, max_results=1)), 'task search'),
    (lambda: task_rows(search=dict(query=hook.TASK_SEARCH, max_results=1, other=2)), 'task search'),
    (lambda: task_rows(searches=2), 'task search'),
    (lambda: task_rows(error=True), 'task search'),
    (lambda: task_rows(place='after stop'), 'task search'),
    (lambda: task_rows(stop=False), 'one background bash and stop'),
])
def test_any_other_search_or_a_missing_stop_holds(world, searched, rows, reason):
    assert task_reason(world, rows()) == (False, reason)


def batched_rows():
    """The job and the search called together in one assistant row, then both results, then the stop: a batching the
    request copies showed but the transcripts never did, so it is not read."""
    mirror = dict(message=f'Successfully stopped task: {TASK} ({native.BACKGROUND})', task_id=TASK,
                  task_type='local_bash', command=native.BACKGROUND)
    both = response(22, 'calls', 'task', content=[
        dict(type='tool_use', name='Bash', id=SHELL, input=dict(command=native.BACKGROUND, run_in_background=True)),
        dict(type='tool_use', name='ToolSearch', id='toolu_SynthSearch0', input=MEASURED_SEARCH)])
    return [root(21, 'task', native.TASK), both,
            answer(23, 'job-ack', 'calls', SHELL, toolUseResult=dict(backgroundTaskId=TASK)),
            answer(23.5, 'search-result', 'job-ack', 'toolu_SynthSearch0'),
            call(24, 'stop', 'search-result', 'TaskStop', 'toolu_SynthStop', task_id=TASK),
            answer(24.5, 'stop-result', 'stop', 'toolu_SynthStop', toolUseResult=mirror),
            response(25, 'reply', 'stop-result'), end(26, 'close', 'reply')]


def test_an_unmeasured_batching_of_the_job_and_the_search_holds(world, searched):
    assert task_reason(world, batched_rows()) == (False, 'task search')


def test_a_search_before_the_jobs_acknowledgement_holds(world, searched):
    rows = task_rows()
    job, ack, search, result = rows[1:5]
    search['parentUuid'], ack['parentUuid'], result['parentUuid'] = 'job', 'search-0-result', 'search-0'
    rows[1:5] = [job, search, result, ack]
    stop = next(item for item in rows if item.get('uuid') == 'stop')
    stop['parentUuid'] = 'job-ack'
    for second, item in zip((22, 22.5, 22.7, 23), rows[1:5]):
        item['timestamp'] = moment(second)
    assert task_reason(world, rows) == (False, 'task search')


def test_a_competing_result_or_a_repeated_search_block_holds(world, searched):
    rows = task_rows()
    extra = answer(24.7, 'error-result', 'search-0-result', 'toolu_SynthSearch0', block=dict(is_error=True))
    stop = next(item for item in rows if item.get('uuid') == 'stop')
    stop['parentUuid'] = 'error-result'
    rows.insert(rows.index(stop), extra)
    assert task_reason(world, rows) == (False, 'task search')
    rows = task_rows()
    search = next(item for item in rows if item.get('uuid') == 'search-0')
    search['message']['content'].append(deepcopy(search['message']['content'][0]))
    assert task_reason(world, rows)[0] is False


# -- 2b. the counted TaskStop search of 2.1.352: the hook ----------------------------------------------------------

COUNTED_SEARCH = dict(query=hook.TASK_SEARCH, max_results=5)


def counted_marked(folder, *, task=True, started=True, release=True):
    if task:
        (folder / '.qualification-task').touch()
    if started:
        (folder / '.qualification-background-started').touch()
    if release:
        (folder / hook.TASK_SEARCH_COUNTED_MARK).touch()
    return folder


@pytest.mark.parametrize('count', [1, 5, hook.TASK_SEARCH_COUNT_BOUND])
def test_the_counted_search_is_admitted_once_after_the_job(tmp_path, count):
    counted_marked(tmp_path)
    event = search_event(query=hook.TASK_SEARCH, max_results=count)
    assert [hook.decide(tmp_path, event) for _ in range(2)] == [(True, 'task-search'), (False, 'task-search-claimed')]


@pytest.mark.parametrize('arguments', [
    MEASURED_SEARCH,  # the one-key form of 2.1.348 is not admitted under the counted mark
    dict(query=hook.TASK_SEARCH, max_results=True), dict(query=hook.TASK_SEARCH, max_results=False),
    dict(query=hook.TASK_SEARCH, max_results=0), dict(query=hook.TASK_SEARCH, max_results=-1),
    dict(query=hook.TASK_SEARCH, max_results=hook.TASK_SEARCH_COUNT_BOUND + 1),
    dict(query=hook.TASK_SEARCH, max_results='5'), dict(query=hook.TASK_SEARCH, max_results=5.0),
    dict(query=hook.TASK_SEARCH, max_results=None), dict(query='TaskStop', max_results=5),
    dict(query='select:TaskStop,Bash', max_results=5), dict(query=hook.TASK_SEARCH, max_results=5, other=2),
    dict(max_results=5), dict(query=None, max_results=5),
])
def test_any_other_counted_search_is_refused(tmp_path, arguments):
    assert hook.decide(counted_marked(tmp_path), search_event(**arguments)) == (False, 'task-search-mode')
    assert not (tmp_path / '.qualification-task-searched').exists()


@pytest.mark.parametrize('task, started', [(False, True), (True, False), (False, False)])
def test_the_counted_search_is_closed_outside_the_task_step_or_before_the_job(tmp_path, task, started):
    counted_marked(tmp_path, task=task, started=started)
    assert hook.decide(tmp_path, search_event(**COUNTED_SEARCH)) == (False, 'task-search-closed')
    assert not (tmp_path / '.qualification-task-searched').exists()


def test_without_the_counted_mark_the_counted_search_is_refused_as_before(tmp_path):
    assert hook.decide(counted_marked(tmp_path, release=False), search_event(**COUNTED_SEARCH)) == (
        False, 'tool-not-admitted')
    assert hook.decide(marked(tmp_path), search_event(**COUNTED_SEARCH)) == (False, 'task-search-mode')


@pytest.mark.parametrize('version', ['2.1.352-1', '2.1.352.0', '2.1.353-1', '2.1.353.0', '2.1.355-1', '2.1.355.0'])
def test_a_malformed_neighbour_of_the_measured_release_is_refused_as_an_identity(version):
    """Refused where the candidate is made (open_collector builds the collector's forms.Artifact), so no collector
    ever holds one; the readers' own cases in this module keep these strings unread."""
    with pytest.raises(ValueError, match='^invalid executable identity$'):
        forms.Artifact(version, '1' * 64)


@pytest.mark.parametrize('version, mark, counted', [
    ('2.1.348', True, False), ('2.1.352', False, True), ('2.1.353', False, True), ('2.1.355', False, True),
    ('2.1.351', False, False), ('2.1.354', False, False), ('2.1.356', False, False), ('2.1.3520', False, False),
    ('2.1.3530', False, False), ('2.1.3550', False, False),
    (CANDIDATE_VERSION, False, False),
])
def test_the_collector_marks_each_search_for_its_measured_release_alone(tmp_path, version, mark, counted):
    seen = []
    waits = iter([True, None, None])
    fake = SimpleNamespace(seat=SimpleNamespace(ship=SimpleNamespace(workspace=tmp_path)),
                           candidate=forms.Artifact(version, '1' * 64), ready=None, child_capture=None,
                           wait=lambda ticket, observe: next(waits), record_capture=lambda name: None)
    fake.press_input = lambda ticket: seen.append(((tmp_path / hook.TASK_SEARCH_MARK).exists(),
                                                   (tmp_path / hook.TASK_SEARCH_COUNTED_MARK).exists()))
    assert list(seats.Collector.task_input(fake, SimpleNamespace(children=1))) == []
    assert seen == [(mark, counted)]
    assert not (tmp_path / hook.TASK_SEARCH_MARK).exists() and not (tmp_path / hook.TASK_SEARCH_COUNTED_MARK).exists()


# -- 2b. the counted TaskStop search of 2.1.352: the reader --------------------------------------------------------

@pytest.fixture
def counted(monkeypatch):
    monkeypatch.setattr(native, 'TASK_SEARCH_COUNTED_VERSIONS', frozenset({CANDIDATE_VERSION}))


MEASURED_RESULT = [dict(type='tool_reference', tool_name='TaskStop')]  # generated; only its being a list is read


def counted_rows(*, search=COUNTED_SEARCH, result=None, drop=(), **options):
    """task_rows with the counted search, its one result block in the measured 2.1.352 shape (exactly type,
    tool_use_id and a list for content, no is_error), changed by RESULT and DROP."""
    rows = task_rows(search=search, **options)
    for item in rows:
        if str(item.get('uuid', '')).startswith('search-') and item['uuid'].endswith('-result'):
            block = item['message']['content'][0]
            block.pop('is_error', None)
            block['content'] = deepcopy(MEASURED_RESULT)
            block.update(result or {})
            for key in drop:
                del block[key]
    return rows


def searched_stop(rows, version):
    by = {item.get('uuid'): item for item in rows}
    return native._searched_stop(rows, by['job'], by['job-ack'], by['stop'], version)


def test_the_counted_search_then_the_bound_stop_is_read_on_its_release(world, counted):
    assert task_reason(world, counted_rows()) == (True, None)
    for count in (1, hook.TASK_SEARCH_COUNT_BOUND):
        assert task_reason(world, counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=count))) == (True, None)


@pytest.mark.parametrize('rows', [
    lambda: counted_rows(search=None),  # the search is required here: a direct stop holds
    lambda: counted_rows(search=MEASURED_SEARCH),  # the one-key form of 2.1.348
    lambda: counted_rows(result=dict(is_error=False)),  # absent alone: an explicit false holds
    lambda: counted_rows(result=dict(is_error=True)),
    lambda: counted_rows(result=dict(is_error=None)),
    lambda: counted_rows(result=dict(is_error='false')),
    lambda: counted_rows(result=dict(is_error=0)),
    lambda: counted_rows(result=dict(content='synthetic')),
    lambda: counted_rows(result=dict(content=None)),
    lambda: counted_rows(drop=('content',)),
    lambda: counted_rows(result=dict(other=1)),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=True)),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=0)),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=hook.TASK_SEARCH_COUNT_BOUND + 1)),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results='5')),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=5.0)),
    lambda: counted_rows(search=dict(query='TaskStop', max_results=5)),
    lambda: counted_rows(search=dict(query=hook.TASK_SEARCH, max_results=5, other=2)),
    lambda: counted_rows(searches=2),
    lambda: counted_rows(place='after stop'),
])
def test_any_other_counted_search_result_or_order_holds(world, counted, rows):
    assert task_reason(world, rows()) == (False, 'task search')


def test_a_counted_search_before_the_jobs_acknowledgement_holds(world, counted):
    rows = counted_rows()
    job, ack, search, result = rows[1:5]
    search['parentUuid'], ack['parentUuid'], result['parentUuid'] = 'job', 'search-0-result', 'search-0'
    rows[1:5] = [job, search, result, ack]
    stop = next(item for item in rows if item.get('uuid') == 'stop')
    stop['parentUuid'] = 'job-ack'
    for second, item in zip((22, 22.5, 22.7, 23), rows[1:5]):
        item['timestamp'] = moment(second)
    assert task_reason(world, rows) == (False, 'task search')


def with_extra(rows, *extra):
    """EXTRA rows linked into the chain just before the reply, which then follows the last of them."""
    rows = list(rows)
    reply = next(item for item in rows if item.get('uuid') == 'reply')
    parent = reply['parentUuid']
    for item in extra:
        item['parentUuid'] = parent
        parent = item['uuid']
    reply['parentUuid'] = parent
    at = rows.index(reply)
    rows[at:at] = list(extra)
    return rows


def extra_stop(error):
    second = call(25.6, 'stop-2', None, 'TaskStop', 'toolu_SynthStop2', task_id=TASK)
    return [second] + ([answer(25.7, 'stop-2-result', 'stop-2', 'toolu_SynthStop2', block=dict(is_error=True))]
                       if error else [])


def doubled_mirror_block():
    rows = counted_rows()
    mirror = next(item for item in rows if item.get('uuid') == 'stop-result')
    mirror['message']['content'].append(deepcopy(mirror['message']['content'][0]))
    return rows


@pytest.mark.parametrize('rows', [
    lambda: with_extra(counted_rows(), *extra_stop(error=False)),  # a second stop, unanswered
    lambda: with_extra(counted_rows(), *extra_stop(error=True)),  # a second stop, answered by an error
    lambda: with_extra(counted_rows(), call(25.6, 'job-2', None, 'Bash', 'toolu_SynthShell2',
                                            command=native.BACKGROUND, run_in_background=True)),  # a second job
    lambda: with_extra(counted_rows(), call(25.6, 'job-2', None, 'Bash', 'toolu_SynthShell2',
                                            command=native.BACKGROUND)),  # the command again, not in the background
    lambda: with_extra(counted_rows(), answer(25.6, 'stop-error', None, 'toolu_SynthStop',
                                              block=dict(is_error=True))),  # an error result beside the stop's
    lambda: with_extra(counted_rows(), answer(25.6, 'job-error', None, SHELL,
                                              block=dict(is_error=True))),  # an error result beside the job's
    doubled_mirror_block,  # two result blocks of the stop in its one mirror row
])
def test_an_extra_job_stop_or_result_block_holds_on_the_counted_release(world, counted, rows):
    """_tool_pairs passes over a call with no qualifying result and counts result rows, not blocks: on the counted
    release the chain's actual blocks are counted instead (_sole_job_and_stop)."""
    assert task_reason(world, rows()) == (False, 'sole job and stop')


def mirror_before_stop():
    rows = counted_rows()
    stop = next(item for item in rows if item.get('uuid') == 'stop')
    mirror = next(item for item in rows if item.get('uuid') == 'stop-result')
    mirror['timestamp'] = stop['timestamp']
    a, b = rows.index(stop), rows.index(mirror)
    rows[a], rows[b] = rows[b], rows[a]
    return rows, stop, mirror


def test_the_mirror_follows_its_stop_in_the_chain_even_at_an_equal_time(world, counted):
    rows = counted_rows()
    by = {item.get('uuid'): item for item in rows}
    assert native._sole_job_and_stop(rows, by['job'], by['job-ack'], by['stop'], by['stop-result']) is True
    swapped, stop, mirror = mirror_before_stop()
    by = {item.get('uuid'): item for item in swapped}
    assert native._sole_job_and_stop(swapped, by['job'], by['job-ack'], stop, mirror) is False
    assert task_reason(world, swapped)[0] is False


def test_the_sole_job_and_stop_rule_is_the_counted_releases_alone(world, searched):
    """2.1.348 and every other release keep _tool_pairs' reading unchanged: this records that the rule above was not
    widened, not that the extra stop is sound there."""
    assert task_reason(world, with_extra(task_rows(), *extra_stop(error=False))) == (True, None)


def test_the_counted_rule_is_bound_to_its_literal_release():
    """2.1.352, 2.1.353 and 2.1.355 each take the counted form and require it; 2.1.348 keeps its one-key rule and
    refuses the counted form; an unlisted neighbour has no search rule at all, exactly as before this change."""
    for measured in ('2.1.352', '2.1.353', '2.1.355'):
        assert searched_stop(counted_rows(), measured) is True
        assert searched_stop(counted_rows(search=None), measured) is False
        assert searched_stop(counted_rows(result=dict(is_error=False)), measured) is False
        assert searched_stop(counted_rows(search=MEASURED_SEARCH), measured) is False
    assert searched_stop(counted_rows(), '2.1.348') is False
    assert searched_stop(task_rows(), '2.1.348') is True
    assert searched_stop(task_rows(search=None), '2.1.348') is True
    for neighbour in ('2.1.351', '2.1.354', '2.1.356', '2.1.352-1', '2.1.352.0', '2.1.3520', '2.1.353-1', '2.1.353.0',
                      '2.1.3530', '2.1.355-1', '2.1.355.0', '2.1.3550', '2.1.331'):
        assert searched_stop(counted_rows(search=None), neighbour) is True  # no rule there: not required
        assert searched_stop(counted_rows(result=dict(is_error=True)), neighbour) is True


def test_an_unlisted_release_reads_the_counted_chain_as_before(world):
    """Without its gate, the counted chain is read on the world's unlisted release with no search rule, as before."""
    assert native.TASK_SEARCH_COUNTED_VERSIONS == frozenset({'2.1.352', '2.1.353', '2.1.355'})
    assert CANDIDATE_VERSION not in native.TASK_SEARCH_COUNTED_VERSIONS
    assert task_reason(world, counted_rows()) == (True, None)


# -- 3. the finished agent notice that names its Agent call ------------------------------------------------------

@pytest.fixture
def finished_call(monkeypatch):
    monkeypatch.setattr(background, 'FINISHED_CALL_VERSIONS', frozenset({CANDIDATE_VERSION}))


CHILD, OUTPUT, AGENT = 'child-id', '/synthetic/child', 'agent-call'


def child_rows(world, *, named=AGENT, note=None):
    notice = dict(agent_notice(0, task=CHILD, output=OUTPUT)[-1], timestamp=moment(26), sessionId=SESSION,
                  version=world.candidate.version)
    text = notice['message']['content']
    if named is not None:  # the 2.1.348 header: tool-use-id after task-id, as measured
        task_id = f'<task-id>{CHILD}</task-id>\n'
        text = text.replace(task_id, f'{task_id}<tool-use-id>{named}</tool-use-id>\n')
    if note is not None:
        text = text.replace(background.FINISHED, note)
    notice['message'] = dict(notice['message'], content=text)
    return [root(21, 'task', native.TASK), response(22, 'call', 'task', content=[
        dict(type='tool_use', name='Agent', id=AGENT, input={'prompt': 'Reply QD-CHILD without tools.'}),
    ]), row('user', 23, 'mirror', 'call', message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=AGENT, content='started'),
    ]), toolUseResult=dict(agentId=CHILD, outputFile=OUTPUT, isAsync=True, status='async_launched')), notice]


def child_reason(world, rows):
    case = forms.BY_NAME['child']
    data = fields(world, case)
    ending = dict(response(24, 'child-end', None, stop_reason='end_turn'), isSidechain=True, agentId=CHILD)
    data['child'] = dict(name=f'agent-{CHILD}.jsonl', record=jsonl([ending]))
    data['record'] = jsonl(rows)
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    raw = forms.canonical(data)
    return native.matches(case, artifact, raw), native.explain(case, artifact, raw)[0]


def test_the_2331_finished_form_reads_as_before_on_any_release(world, finished_call):
    assert child_reason(world, child_rows(world, named=None)) == (True, None)


def test_the_measured_header_names_exactly_this_agent_call(world, finished_call):
    assert child_reason(world, child_rows(world)) == (True, None)
    assert child_reason(world, child_rows(world, named='other-call')) == (False, 'finished notice')


def test_an_unmeasured_release_still_holds_a_named_finished_notice(world):
    assert child_reason(world, child_rows(world)) == (False, 'finished notice')


def test_every_other_finished_requirement_stays(world, finished_call):
    assert child_reason(world, child_rows(world, note=background.INTERIM))[0] is False
    assert child_reason(world, child_rows(world, named='not a native id'))[0] is False


def test_the_production_reader_reads_the_named_form_only_where_its_caller_names_the_release():
    text = (f'<task-notification>\n<task-id>{CHILD}</task-id>\n<tool-use-id>{AGENT}</tool-use-id>\n'
            f'<output-file>{OUTPUT}</output-file>\n<status>completed</status>\n<summary>Agent "Synthetic" finished'
            f'</summary>\n<note>{background.FINISHED}</note>\n<result>CHILD</result>\n<usage><subagent_tokens>8'
            '</subagent_tokens><tool_uses>2</tool_uses><duration_ms>1000</duration_ms></usage>\n</task-notification>')
    assert background.linked_notice(text) is None
    assert background.linked_notice(text, '2.1.331') is None
    assert background.linked_notice(text, '2.1.348') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    assert background.linked_notice(text, '2.1.351') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    assert background.linked_notice(text, '2.1.352') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    assert background.linked_notice(text, '2.1.353') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    assert background.linked_notice(text, '2.1.355') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    assert background.linked_notice(text, '2.1.358') == background.TaskNotice('finished', CHILD, AGENT, OUTPUT)
    for unmeasured in ('2.1.347', '2.1.349', '2.1.350', '2.1.354', '2.1.356', '2.1.352-1', '2.1.352.0', '2.1.3520',
                       '2.1.353-1', '2.1.353.0', '2.1.3530', '2.1.355-1', '2.1.355.0', '2.1.3550', '2.1.357',
                       '2.1.359', '2.1.358-1', '2.1.358.0', '2.1.3580'):
        assert background.linked_notice(text, unmeasured) is None
    assert background.queued_task_notice(text) is None  # the production queue walk is unchanged


def test_the_production_row_reader_reads_the_named_form_only_for_an_admitted_2348_row(world):
    """claude_children binds the notice's call to its own Agent call (notice.call in (None, call)) and reads a child
    only where the binding admits its gate; until a binding admits 2.1.348, no 2.1.348 row reaches this reader."""
    rows = child_rows(world)
    notice = dict(rows[-1], version='2.1.348')
    assert background.linked_user_notice(notice) is None  # 2.1.331's versions, as every production caller passes now
    assert background.linked_user_notice(notice, versions=('2.1.348',)) == background.TaskNotice(
        'finished', CHILD, AGENT, OUTPUT)
    assert background.linked_user_notice(dict(notice, version='2.1.347'), versions=('2.1.347',)) is None
    original = dict(child_rows(world, named=None)[-1], version='2.1.331')
    assert background.linked_user_notice(original) == background.TaskNotice('finished', CHILD, None, OUTPUT)

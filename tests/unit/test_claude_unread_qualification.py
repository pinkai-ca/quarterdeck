"""The retained Bash restart observation, from synthetic records and frames only."""
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background, claude_default_eligibility as defaults
from quarterdeck.harness import claude_eligibility as eligibility
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness import claude_qualification_seat as private
from tests.unit import test_claude_grouped_restart as grouped
from tests.unit import test_claude_qualification as synthetic
from tests.unit import test_claude_release_binding as binding
from tests.unit import test_claude_unread_restart as restart

NAME = 'bash-restart'
CASE = forms.BY_NAME[NAME]
CANDIDATE = forms.Artifact('2.1.358', binding.CANDIDATE_DIGEST)
RESERVATION = sha256(qualification.reservation_bytes(
    CASE.step, qualification.COSTS[CASE.step], CANDIDATE, binding.BASELINE)).hexdigest()


def measured_carrier(**changes):
    """The grouped carrier with 2.1.358's measured key set; every value is synthetic."""
    row = grouped.carrier(1, **changes) | dict(cwd='/synthetic', dataFlowOn=False, entrypoint='cli', gitBranch='',
                                               permissionMode='default', sentAtMs=0, userType='external')
    assert row.keys() == evidence.CARRIER_KEYS_358
    return row


def frame(launch):
    return dict(pane=launch['pane'], pid=launch['pid'], width=120, height=50, text=synthetic.READY)


def fields(*, independent=False):
    session = synthetic.SESSION
    before = synthetic.launch(SimpleNamespace(candidate=CANDIDATE), False)
    # The new launch starts after the old one's exit pair (34, 35) and before the resumed pair (36, 37), as the
    # guard observes it. The boundary itself is proved by the observed mark, never by these times.
    after = before | dict(at=synthetic.moment(35.5), pid=102, start='3000', pane='%3')
    root = synthetic.root(29, 'summary', evidence.RESTART_INPUT, 'old-end') | dict(
        origin={'kind': 'human'}, promptSource='typed', turnOrigin='human',
        promptId='restart-prompt', turnPromptId='restart-prompt')
    call, ack, answer, end, cost = synthetic.restart_rows()
    turn = [root, call, ack, answer, end]
    for row in turn:
        row['version'] = CANDIDATE.version
    job = evidence._restart_acknowledged(turn, before, session)
    assert job
    _, _, block, _, acknowledgement, task = job
    killed = claude_background.shell_notice_text(SimpleNamespace(task=task, call=block['id']), 'killed', acknowledgement)
    prompt = dict(type='last-prompt', sessionId=session, lastPrompt=evidence.RESTART_INPUT, leafUuid=end['uuid'])
    old = synthetic.old_rows()
    if independent:
        old += restart.finished_job(session, lambda n: synthetic.moment(12 + n))
        root['parentUuid'] = old[-1]['uuid']
    # 2.1.358 as measured: the exit block the old launch leaves (last prompt, one route, cost, then the probe's kill
    # enqueued and dequeued) is the observed prefix; the resumed launch adds the aggregate pair, one route, the carrier.
    route = grouped.route() | dict(sessionId=session)
    checkpoint = [*old, *turn, prompt, route, cost, synthetic.queue_row(34, 'enqueue', content=killed),
                  synthetic.queue_row(35, 'dequeue')]
    rows = [*checkpoint, synthetic.queue_row(36, 'enqueue', content=grouped.AGGREGATE),
            synthetic.queue_row(37, 'dequeue'), dict(route),
            measured_carrier(parent=end['uuid'], sessionId=session, version=CANDIDATE.version,
                             timestamp=synthetic.moment(38))]
    return dict(launch=after, before=before, session=session, record=synthetic.jsonl(rows),
                ended=json.dumps(dict(format=2, launch=before['at'], pid=before['pid'], start=before['start'])),
                frames=dict(initial=frame(before), closed=frame(before), resumed=frame(after)),
                submission=dict(reservation=RESERVATION, at=synthetic.moment(28),
                                prefix=evidence.record_boundary(synthetic.jsonl(old).encode())),
                restart_prefix=evidence.exit_boundary(synthetic.jsonl(checkpoint).encode()),
                reading=dict(cause='grouped restart unread', idle='queue-unknown', tools='unknown',
                             delivery='none', input='submitted', queue=[len(checkpoint) - 1, len(checkpoint) + 1]))


def observed(data):
    """The rows of the observed exit prefix, by its mark."""
    return data['record'].encode()[:data['restart_prefix']['length']].count(b'\n')


def observation(raw):
    return forms.Observation(NAME, CANDIDATE.version, CANDIDATE.sha256, forms.EXCLUDED,
                             forms.GROUPED_HOLD, sha256(raw).hexdigest())


def attempt():
    return qualification.Attempt(None, CANDIDATE, binding.BASELINE, None, None)


def test_observed_exclusion_never_fills_an_absence():
    state = attempt()
    state.exclude()
    assert NAME not in state.observed and any(NAME in reason for reason in state.missing())
    assert NAME not in forms.EXCLUSIONS
    with pytest.raises(ValueError):
        forms.excluded(NAME, CANDIDATE)
    assert qualification.read_witness(None, CASE, CANDIDATE, 'e' * 64) is None


@pytest.mark.parametrize('change', ['none', 'ticket', 'before', 'unsubmitted', 'stage', 'join', 'witness'])
def test_exact_capture_bound_to_reached_submission(change):
    data = fields()
    raw = forms.canonical(data)
    assert evidence.matches(CASE, CANDIDATE, raw)
    state = attempt()
    state.candidate_launch = data['launch' if change == 'before' else 'before']
    ticket = SimpleNamespace(step=forms.Step.CLOSE if change == 'stage' else CASE.step,
                             reservation='a' * 64 if change == 'ticket' else RESERVATION,
                             outcome=lambda: 'uncertain' if change == 'unsubmitted' else 'submitted')
    item = observation(raw)
    if change in ('join', 'witness'):
        item = replace(item, source=forms.NATIVE if change == 'join' else forms.WITNESS, form=CASE.form)
    state.observe(qualification.Capture(item, raw), ticket)
    if change == 'none':
        assert state.candidate_launch == data['launch'] and state.restart_pending[0] == item
        assert NAME not in state.observed and any(NAME in reason for reason in state.missing())
    else:
        assert NAME in state.errors and NAME not in state.observed


EXIT_DAMAGE = ('exit operation', 'exit order', 'exit session', 'exit time', 'exit extra route', 'exit no route',
               'exit cost', 'exit prompt link', 'exit input')
RESUMED_DAMAGE = ('resumed operation', 'resumed content', 'resumed session', 'resumed no route', 'resumed two routes',
                  'carrier keys', 'carrier extra key')
# The carrier's values, each changed under the same key set: the stop join's own carrier predicate refuses them.
CARRIER_VALUES = dict(rowSource='model', promptSource='typed', origin={'kind': 'human'}, queueSkipAttachments=False,
                      queueTranscriptOnly=False)


@pytest.mark.parametrize('damage', ['idle', 'generic', 'tools', 'delivery', 'input', 'queue', 'launch', 'teardown',
                                    'missing', 'box', 'prefix', 'unmarked', 'kill', 'carrier', 'extra', 'prompt',
                                    'lost', 'time', 'exit pair after the mark', 'resumed pair before the mark',
                                    *EXIT_DAMAGE, *RESUMED_DAMAGE, *(f'carrier {key}' for key in CARRIER_VALUES)])
def test_other_outcomes_cannot_supply_the_observation(damage):
    data = fields()
    rows = evidence.decode_record(data['record'])
    mark = observed(data)   # the observed exit: the rows the old launch left, the exit pair its last two
    if damage in ('idle', 'tools', 'delivery', 'input', 'queue'):
        data['reading'][damage] = 'other'
    elif damage == 'generic':
        data['reading']['cause'] = 'task notification queue unresolved'
    elif damage == 'launch':
        data['launch']['resume'] = 'different'
    elif damage == 'teardown':
        data['ended'] = '{}'
    elif damage == 'missing':
        del data['reading']
    elif damage == 'box':
        data['frames']['closed']['text'] = synthetic.READY.replace('❯ ', '❯ draft')
    elif damage == 'prefix':
        data['restart_prefix'] = data['submission']['prefix']
    elif damage == 'unmarked':
        data['restart_prefix'] = {k: v for k, v in data['restart_prefix'].items() if k != 'at'}
    elif damage == 'kill':
        rows[mark - 2]['content'] = rows[mark - 2]['content'].replace('restart-tool', 'another')
        data['restart_prefix'] = evidence.exit_boundary(synthetic.jsonl(rows[:mark]).encode())
    elif damage == 'exit pair after the mark':     # the same bytes, the mark moved before the exit pair
        data['restart_prefix'] = evidence.exit_boundary(synthetic.jsonl(rows[:mark - 2]).encode())
    elif damage == 'resumed pair before the mark':  # the same bytes, the mark moved past the resumed pair
        data['restart_prefix'] = evidence.exit_boundary(synthetic.jsonl(rows[:mark + 2]).encode())
    elif damage in EXIT_DAMAGE:
        put, take = rows[mark - 2], rows[mark - 1]
        if damage == 'exit operation':
            take['operation'] = 'enqueue'
        elif damage == 'exit order':
            rows[mark - 2], rows[mark - 1] = take, put
        elif damage == 'exit session':
            take['sessionId'] = 'other-session'
        elif damage == 'exit time':
            take['timestamp'] = synthetic.moment(33.5)
        elif damage == 'exit extra route':
            rows.insert(mark - 3, dict(rows[mark - 4]))
            mark += 1
        elif damage == 'exit no route':
            del rows[mark - 4]
            mark -= 1
        elif damage == 'exit cost':
            rows[mark - 3]['totalCostUSD'] = 'unknown'
        elif damage == 'exit prompt link':
            rows[mark - 5]['leafUuid'] = 'other-end'
        elif damage == 'exit input':
            rows[mark - 5]['lastPrompt'] = 'another input'
        data['restart_prefix'] = evidence.exit_boundary(synthetic.jsonl(rows[:mark]).encode())
    elif damage.removeprefix('carrier ') in CARRIER_VALUES:
        key = damage.removeprefix('carrier ')
        rows[-1][key] = CARRIER_VALUES[key]
        assert rows[-1].keys() == evidence.CARRIER_KEYS_358     # the same key set, one value wrong
    elif damage in RESUMED_DAMAGE:
        if damage == 'resumed operation':
            rows[mark + 1]['operation'] = 'enqueue'
        elif damage == 'resumed content':
            rows[mark]['content'] = rows[mark]['content'].replace('label-one', 'label-other')
        elif damage == 'resumed session':
            rows[mark + 1]['sessionId'] = 'other-session'
        elif damage == 'resumed no route':
            del rows[mark + 2]
        elif damage == 'resumed two routes':
            rows.insert(mark + 2, dict(rows[mark + 2]))
        elif damage == 'carrier keys':
            del rows[-1]['sentAtMs']
        elif damage == 'carrier extra key':
            rows[-1]['extra'] = True
    elif damage == 'carrier':
        rows[-1]['parentUuid'] = 'other'
    elif damage == 'extra':
        rows.append(synthetic.queue_row(39, 'enqueue', content='another prompt'))
    elif damage == 'time':
        data['submission']['at'] = synthetic.moment(31)
    elif damage in ('prompt', 'lost'):
        if damage == 'prompt':
            rows[3]['message']['content'] = 'other'
        else:
            rows.insert(4, synthetic.queue_row(29.9, 'enqueue', content='another prompt'))
        data['restart_prefix'] = evidence.exit_boundary(synthetic.jsonl(rows[:-4]).encode())
    data['record'] = synthetic.jsonl(rows)
    assert not evidence.matches(CASE, CANDIDATE, forms.canonical(data))


def test_the_measured_sides_of_the_observed_exit():
    """The record as 2.1.358 writes it: the exit pair inside the observed mark, the resumed pair after it."""
    data = fields()
    rows = evidence.decode_record(data['record'])
    mark = observed(data)
    assert [row['type'] for row in rows[mark - 5:mark]] == ['last-prompt', 'api-request-route', 'cost-state',
                                                            'queue-operation', 'queue-operation']
    assert [row.get('operation') for row in rows[mark - 2:mark]] == ['enqueue', 'dequeue']
    assert [row['type'] for row in rows[mark:]] == ['queue-operation', 'queue-operation', 'api-request-route', 'user']
    assert [row.get('operation') for row in rows[mark:mark + 2]] == ['enqueue', 'dequeue']
    assert evidence.matches(CASE, CANDIDATE, forms.canonical(data))


def test_receipt_names_the_hold_without_a_restart_gate(monkeypatch):
    old = binding.admission()
    assert json.loads(old.encoded())['contract'] == forms.CONTRACT == 4
    assert NAME in eligibility.admitted_gates(old)
    monkeypatch.setattr(binding, 'CANDIDATE', CANDIDATE.version)
    legacy = binding.admission()
    assert json.loads(legacy.encoded())['contract'] == 4
    assert eligibility.admitted_gates(legacy) is None
    observed = observation(forms.canonical(fields()))
    current = replace(legacy, observations=tuple(
        observed if item.name == NAME else item for item in legacy.observations))
    assert json.loads(current.encoded())['contract'] == 5
    assert current.form(NAME, version=CANDIDATE.version, launch_digest=CANDIDATE.sha256) is None
    assert eligibility.admitted_gates(current) == eligibility.admitted_gates(old) - {NAME}
    decision = defaults.decide(current)
    assert decision.blocking == defaults.decide(old).blocking
    assert 'bash-restart: grouped restart unread' in defaults.named_holds(decision)
    with pytest.raises(ValueError):
        replace(old, observations=tuple(replace(observed, version=old.candidate.version)
                                        if item.name == NAME else item for item in old.observations))


@pytest.mark.parametrize('independent', [False, True])
def test_collector_uses_both_readers_on_the_preserved_record(tmp_path, independent):
    from quarterdeck import idle
    from quarterdeck.harness import claude
    from quarterdeck.harness.claude_qualification_seat import Collector

    data = fields(independent=independent)
    path = tmp_path / (data['session'] + '.jsonl')
    raw = data['record'].encode()
    path.write_bytes(raw)
    snapshot = path, (1, 2), data['session'], raw
    before = (*snapshot[:3], raw[:data['restart_prefix']['length']])
    collector = Collector(None, None, binding.BASELINE, CANDIDATE)
    collector.seat = SimpleNamespace(planned_launch=(data['session'], None))
    collector.input_outcome = qualification.INPUT_SUBMITTED
    collector.door = SimpleNamespace(submit_key=None)
    collector.record = lambda: (snapshot, {key: data[key] for key in ('session', 'record', 'launch')})
    collector.unread_clear = lambda: None
    frames = data['frames']
    collector.ready = lambda context: frames['resumed']
    extra = {key: data[key] for key in ('before', 'submission', 'restart_prefix', 'ended')}
    if independent:
        # No waiting input before the private probe. The separate job's tool
        # state is already unknown and the probe cannot grant it any credit.
        prefix = raw[:data['submission']['prefix']['length']]
        path.write_bytes(prefix)
        initial = ((*snapshot[:3], prefix), dict(launch=data['before'], record=prefix.decode(), session=data['session']))
        current = collector.record
        collector.record = lambda: initial
        assert collector.unread_empty(initial)
        prior, _ = claude.read_bound(path, collector.probe_binding())
        assert prior.pending_tools is None and len(prior.active_tools) == 1
        assert idle.check(prior).dimension == 'tools-unknown'
        collector.record = current
        path.write_bytes(raw)
    capture = collector.unread_capture(before, frames['initial'], frames['closed'], extra)
    assert capture == qualification.Capture(observation(forms.canonical(data)), forms.canonical(data))
    assert collector.unread_final == snapshot
    if independent:
        state, _ = claude.read_bound(path, collector.probe_binding())
        assert state.queue_error == forms.GROUPED_HOLD and idle.check(state).dimension == 'queue-unknown'
        assert state.pending_tools is None and len(state.active_tools) == 2
        assert not hasattr(state, '_unread_restart') and not collector.restart_end


@pytest.mark.parametrize('change', ['exact', 'older', 'later', 'missing base', 'extra', 'early copy', 'copy'])
def test_private_request_metadata_has_no_ordinary_reader_effect(change):
    data = fields()
    rows = evidence.decode_record(data['record'])
    request = dict(type='api-request', sessionId=data['session'], version=CANDIDATE.version, id='synthetic',
                   timestamp=synthetic.moment(29.5), querySource='repl_main_thread', shapeHash='a' * 64,
                   params={}, keep=0, tail=[], cacheControl=[], requestDigest='b' * 64,
                   account='', echoWireToolInputs=False, thread={})
    assert not claude_background.request_shape_355(request, data['session'])
    if change == 'older':
        request['version'] = '2.1.355'
        assert claude_background.request_shape_355(request, data['session'])
    elif change == 'later':
        request['version'] = '2.1.359'
    elif change == 'missing base':
        request['keep'] = 1
    elif change == 'extra':
        request['other'] = True
    elif change in ('early copy', 'copy'):
        request = dict(type='api-request-blob', sessionId=data['session'], hash='c' * 64, message=rows[4]['message'])
    rows.insert(5 if change == 'copy' else 4, request)
    data.update(record=synthetic.jsonl(rows), restart_prefix=evidence.exit_boundary(synthetic.jsonl(rows[:-4]).encode()))
    data['reading']['queue'] = [i + 1 for i in data['reading']['queue']]
    # A later copy depends on the separately measured list. An earlier one
    # can never be this call's copy, even when that release is on the list.
    accepted = change == 'exact' or change == 'copy' and CANDIDATE.version in evidence.REQUEST_COPY_VERSIONS
    assert evidence.matches(CASE, CANDIDATE, forms.canonical(data)) is accepted


@pytest.mark.parametrize('change', ['measured', 'no request', 'not next to the request', 'after the second request',
                                    'two', 'key added', 'names not strings', 'not a list', 'other session'])
def test_the_one_measured_tools_used_row_in_the_restart_window(change):
    """2.1.358's restart window carries one tools-used row, directly after its first request, by its key set and a
    list of tool names; anywhere else, or in another form, the input is unproved."""
    data = fields()
    rows = evidence.decode_record(data['record'])
    request = dict(type='api-request', sessionId=data['session'], version=CANDIDATE.version, id='synthetic',
                   timestamp=synthetic.moment(29.5), querySource='repl_main_thread', shapeHash='a' * 64,
                   params={}, keep=0, tail=[], cacheControl=[], requestDigest='b' * 64,
                   account='', echoWireToolInputs=False, thread={})
    tools = dict(type='tools-used', sessionId=data['session'], tools=[])
    if change == 'key added':
        tools['extra'] = True
    elif change == 'names not strings':
        tools['tools'] = [1]
    elif change == 'not a list':
        tools['tools'] = 'Bash'
    elif change == 'other session':
        tools['sessionId'] = 'other-session'
    added = [request, tools]
    if change == 'no request':
        rows.insert(4, tools)
        added = [tools]
    elif change == 'not next to the request':
        rows[4:4] = [request]
        rows.insert(6, tools)                       # after the call, not the request
    elif change == 'after the second request':
        rows[4:4] = [request, dict(request, id='second', timestamp=synthetic.moment(29.6)), tools]
        added = [request, request, tools]
    elif change == 'two':
        rows[4:4] = [request, tools, dict(tools)]
        added = [request, tools, tools]
    else:
        rows[4:4] = [request, tools]
    data.update(record=synthetic.jsonl(rows),
                restart_prefix=evidence.exit_boundary(synthetic.jsonl(rows[:-4]).encode()))
    data['reading']['queue'] = [i + len(added) for i in data['reading']['queue']]
    assert evidence.matches(CASE, CANDIDATE, forms.canonical(data)) is (change == 'measured')


def measured_window(data):
    """The record with the probe's turn as 2.1.358 wrote it (capture rows 45 to 55, synthetic values): the file
    history snapshot of the prompt, the prompt, a request, the one tools-used row, data-flow records, the call, its
    result, a second request, data-flow records, the reply and the close. Returns the rows and how many were added."""
    rows = evidence.decode_record(data['record'])
    session = data['session']
    root = next(n for n, row in enumerate(rows) if row.get('promptId') == 'restart-prompt' and row['type'] == 'user')
    ack = next(n for n, row in enumerate(rows) if row.get('uuid') == 'restart-ack')

    def request(ident, seconds):
        return dict(type='api-request', sessionId=session, version=CANDIDATE.version, id=ident,
                    timestamp=synthetic.moment(seconds), querySource='repl_main_thread', shapeHash='a' * 64,
                    params={}, keep=1, base='req-base', tail=[], cacheControl=[], requestDigest='b' * 64,
                    account='', echoWireToolInputs=False, thread={})

    def records(response):
        return dict(type='data-flow-records', sessionId=session, v=1, records=[dict(response_id=response, listed=[])])
    snapshot = dict(type='file-history-snapshot', messageId=rows[root]['uuid'], isSnapshotUpdate=False,
                    snapshot=dict(messageId=rows[root]['uuid'], trackedFileBackups={},
                                  timestamp=synthetic.moment(28.9)))
    rows[ack + 1:ack + 1] = [request('req-two', 30.7), records('msg_two')]
    rows[root + 1:root + 1] = [request('req-one', 29.5), dict(type='tools-used', sessionId=session, tools=['Bash']),
                               records('msg_one')]
    rows.insert(root, snapshot)
    return rows, 6


@pytest.mark.parametrize('change', ['measured', 'second request without base', 'records of another form',
                                    'snapshot ids that disagree', 'tools-used after the second request',
                                    'tools-used before the first request'])
def test_the_measured_pre_stop_window_through_the_input_predicate(change):
    """Capture rows 45 to 55 in their measured order, synthetic values, through the real verdict's input predicate."""
    data = fields()
    rows, added = measured_window(data)
    kinds = [row['type'] for row in rows]
    first = kinds.index('file-history-snapshot')
    assert kinds[first:first + 11] == ['file-history-snapshot', 'user', 'api-request', 'tools-used',
                                       'data-flow-records', 'assistant', 'user', 'api-request', 'data-flow-records',
                                       'assistant', 'system']
    if change == 'second request without base':
        rows[first + 7].pop('base')
    elif change == 'records of another form':
        rows[first + 4]['records'] = [dict(response_id='not-a-response')]
    elif change == 'snapshot ids that disagree':
        rows[first]['messageId'] = 'another'
    elif change == 'tools-used after the second request':
        rows.insert(first + 8, rows.pop(first + 3))
    elif change == 'tools-used before the first request':
        rows.insert(first + 2, rows.pop(first + 3))
    data.update(record=synthetic.jsonl(rows),
                restart_prefix=evidence.exit_boundary(synthetic.jsonl(rows[:-4]).encode()))
    data['reading']['queue'] = [i + added for i in data['reading']['queue']]
    assert evidence.matches(CASE, CANDIDATE, forms.canonical(data)) is (change == 'measured')


@pytest.mark.parametrize('release', ['2.1.351', '2.1.355', '2.1.357', '2.1.358', '2.1.359'])
def test_only_the_observed_release_can_store_a_grouped_exclusion(tmp_path, monkeypatch, release):
    monkeypatch.setattr(binding, 'CANDIDATE', release)
    receipt = binding.admission()
    assert json.loads(receipt.encoded())['contract'] == 4
    observed = replace(observation(forms.canonical(fields())), version=release)
    observations = tuple(observed if item.name == NAME else item for item in receipt.observations)
    if release == CANDIDATE.version:
        assert eligibility.admitted_gates(receipt) is None
        receipt = replace(receipt, observations=observations)
        assert NAME not in eligibility.admitted_gates(receipt)
    else:
        with pytest.raises(ValueError):
            replace(receipt, observations=observations)
        assert NAME in eligibility.admitted_gates(receipt)
    bound = eligibility.Binding(release, receipt.candidate.sha256, eligibility.admitted_gates(receipt))
    assert bound.key[0] == (3 if release == '2.1.358' else 2)
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    digest, identity = binding.published(runtime, receipt)
    assert forms.resolve(runtime, digest, identity) == receipt
    folder = forms.location(runtime, digest)
    for name in ('started', 'result'):
        assert json.loads((folder / (name + '.json')).read_bytes())['contract'] == 4


@pytest.mark.parametrize('change', [
    'none', 'early', 'duplicate', 'before', 'prefix', 'operator', 'ticket', 'receipt', 'uncertain', 'close',
    'retirement', 'server', 'delivery', 'submit', 'append', 'missing', 'exit', 'launch', 'payload', 'capture',
    'replacement', 'gone', 'wrong_session', 'still_live', 'no_exit', 'wrong_exit', 'unread_exit', 'no_hook',
    'after_exit', 'settled_late', 'transport', 'retained_launch', 'old_format',
])
def test_restart_remains_provisional_through_cleanup(tmp_path, monkeypatch, change):
    data = fields()
    raw = forms.canonical(data)
    item = observation(raw)
    state = attempt()
    state.folder = SimpleNamespace(path=tmp_path)
    state.candidate_launch = data['before']
    state.reserve = lambda step, cost: nullcontext(SimpleNamespace(
        step=step, reservation=RESERVATION, outcome=lambda: qualification.INPUT_SUBMITTED))
    close = forms.Step.CLOSE
    index = list(forms.Step).index(CASE.step)
    receipt = dict(contract=forms.CONTRACT, stage=CASE.step, reservation=RESERVATION,
                   input='uncertain' if change == 'uncertain' else qualification.INPUT_SUBMITTED)
    for kind, name, body in (
        ('ticket', f'{index:02d}.json', qualification.reservation_bytes(
            CASE.step, qualification.COSTS[CASE.step], CANDIDATE, binding.BASELINE)),
        ('receipt', qualification.input_receipt_name(index), forms.canonical(receipt)),
        ('close', f'{list(forms.Step).index(close):02d}.json',
         qualification.reservation_bytes(close, qualification.ZERO, CANDIDATE, binding.BASELINE)),
    ):
        if change != kind:
            (tmp_path / name).write_bytes(body)
            (tmp_path / name).chmod(0o400)

    # Only generated observations and a disposable file. Exercise the collector's
    # real final read, post-retirement checks, operator capture and closing receipt.
    home = tmp_path / 'home'
    home.mkdir()
    path = home / 'synthetic.jsonl'
    path.write_bytes(data['record'].encode())
    info = path.stat()
    probe = private._RestartProbe(data['before']['pane'], RESERVATION, capture=item.evidence)
    server = private._ProbeTmux(socket=str(tmp_path / 'synthetic.sock'))
    server.probe = probe
    monkeypatch.setattr(private.Tmux, 'kill_session_id', lambda self, identity: None)
    monkeypatch.setattr(private.Tmux, '_run', lambda *args, **kwargs: '')
    probe.authorized = True
    server._run('load-buffer', '-b', 'synthetic', '-', stdin=evidence.RESTART_INPUT)
    server._run('paste-buffer', '-d', '-b', 'synthetic', '-t', probe.pane, '-p')
    probe.enter = True
    server._run('send-keys', '-t', probe.pane, 'Enter')
    probe.authorized = False
    host = SimpleNamespace(baseline=SimpleNamespace(tmux=server))
    operator = ['/synthetic/link', '/synthetic/program', CANDIDATE.version]
    collector = private.Collector(host, None, binding.BASELINE, CANDIDATE, operator=lambda: operator)
    collector.launch = data['launch']
    collector.operator_before = operator
    harness = SimpleNamespace(session_id=lambda path: 'other' if change == 'wrong_session' else data['session'])
    collector.seat = SimpleNamespace(planned_launch=(data['session'], None), tmux=server, home=home,
                                     harness=harness, trusted=tmp_path,
                                     launched=lambda: data['launch'] if change == 'retained_launch' else None)
    collector.door = SimpleNamespace(submit_key=None, tmux=server)
    collector.probe = probe
    collector.unread_final = path, (info.st_dev, info.st_ino), data['session'], path.read_bytes()
    collector.record = lambda: (collector.unread_final, data)
    collector.ready = lambda context: data['frames']['resumed']
    collector.require_launch = lambda: None
    collector.unread_inventory = ()
    collector.delivery_inventory = lambda: ()
    monkeypatch.setattr(private, 'process_alive', lambda pid, start: change == 'still_live')

    def retire():
        if change == 'delivery':
            collector.delivery_inventory = lambda: ('abandoned',)
        if change == 'submit':
            probe.events.append('submitted')
        if change == 'append':
            with path.open('ab') as stream:
                stream.write(b'{}\n')
        if change == 'replacement':
            # Same name, session and bytes. The held descriptor is still readable.
            other = tmp_path / 'other.jsonl'
            other.write_bytes(path.read_bytes())
            other.replace(path)
        if change == 'gone':
            path.unlink()
        if change == 'transport':
            host.baseline.tmux = object()
        launch = data['before' if change == 'wrong_exit' else 'launch']
        exit_record = dict(format=1 if change == 'old_format' else 2, launch=launch['at'],
                           pid=launch['pid'], start=launch['start'])
        if change != 'no_exit':
            (tmp_path / trusted_files.ENDED_LAUNCH).write_bytes(
                b'{' if change == 'unread_exit' else forms.canonical(exit_record))
        if change != 'no_hook':
            server.kill_session_id('synthetic')
        if change == 'after_exit':
            with path.open('ab') as stream:
                stream.write(b'{}\n')
        if change == 'settled_late':
            collector.delivery_inventory = lambda: ('settled',)
        path.unlink(missing_ok=True)
        home.rmdir()
        if change != 'retirement':
            collector.unread_retired()
        server._closed = change != 'server'

    def restart(ticket):
        collector.restart_binding = (data['launch' if change == 'before' else 'before'], data['launch'],
                                     data['submission']['prefix'] if change == 'prefix' else data['restart_prefix'])
        yield qualification.Capture(item, raw)
        if change == 'duplicate':
            yield qualification.Capture(item, raw)

    collector.close = retire
    collector.restart = restart

    def complete():
        state.collect(collector, CASE.step)
        assert NAME not in state.observed and state.restart_pending[0] == item
        if change == 'early':
            collector.restart_end = b'early'
        if change == 'payload':
            probe.payload = 'a' * 64
        if change == 'capture':
            probe.capture = 'b' * 64
        state.collect(collector, close)
        assert NAME not in state.observed
        if change == 'operator':
            del state.observed['operator-program']
        if change == 'missing':
            collector.restart_end = state.restart_end = None
        if change == 'exit':
            collector.restart_end = b'changed'
        if change == 'launch':
            collector.restart_binding = None
        state.finish_restart(collector)

    if change == 'none':
        complete()
        assert state.observed[NAME] == replace(item, evidence=sha256(collector.restart_end).hexdigest())
        assert state.candidate_launch == data['launch'] and state.restart_pending is None
    else:
        with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
            complete()
        assert NAME not in state.observed

"""Disposable Claude transcript counts and immutable retry receipts, using synthetic records only."""
from contextlib import contextmanager
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as q
from quarterdeck.harness import claude_qualification_evidence as native
from quarterdeck.harness import claude_qualification_seat as seat
from quarterdeck.harness import claude_qualification_usage as meter

from .test_claude_qualification import SESSION, Transport, jsonl, own_record, own_watch, response, root, run, staged_world
from .test_claude_qualification_restart_retry import SubmittingRetry, reviewed_again, rewrite, world
from .test_claude_qualification_retry import first_unchanged, retry, review

TOKENS = dict(input_tokens=10, output_tokens=2, cache_read_input_tokens=7, cache_creation_input_tokens=3)


def write(home, rows, child=None, session=SESSION):
    project = home / 'projects' / 'private-project'
    path = project / f'{session}.jsonl'
    if child:
        path = project / session / 'subagents' / f'agent-{child}.jsonl'
        rows = [dict(row, agentId=child, isSidechain=True) for row in rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(jsonl(rows))
    return path


def reply(uid='answer', parent='input', identity='private-id', tokens=TOKENS):
    return response(3, uid, parent, id=identity, usage=tokens)


def test_extra_input_after_restart_and_multiple_blocks_of_one_response(tmp_path):
    write(tmp_path, [root(2, 'input', native.WRAPPED_NATIVE), reply(), reply('block'),
                     root(5, 'extra', 'private prompt'), reply('second', 'extra', 'another'),
                     root(7, 'again', native.WRAPPED_NATIVE), reply('third', 'again', 'third'),
                     reply('orphan', 'absent', 'fourth')])
    usage = meter.measure(tmp_path, set(q.COSTS))
    group = usage['root']
    assert meter.valid(usage) and usage['spend_unmeasured'] == 0
    assert (group['prompts'], group['unreserved_prompts'], group['duplicate_rows']) == (3, 2, 1)
    assert (group['turns'], group['unreserved_turns'], group['unlinked_turns']) == (4, 2, 1)
    assert group['answered_prompts'] == 3 and group['unreserved_answered_prompts'] == 2
    assert all(group[name] == 4 * n for name, n in TOKENS.items())
    assert 'private' not in json.dumps(usage)


@pytest.mark.parametrize('version', [own_watch.NEW, '9.9.999'])
def test_own_watch_carrier_never_charges_an_extra_prompt_even_before_version_binding(tmp_path, version):
    rows = own_record()
    for row in rows:
        if 'version' in row:
            row['version'] = version
    rows[0]['message']['content'] = native.WRAPPED_NATIVE
    carrier = next(row for row in rows if row.get('uuid') == 'callback-carrier')
    answer = next(row for row in rows if row.get('uuid') == 'callback-answer')
    answer['message'].update(id='callback-response', model='synthetic-model', usage=TOKENS)
    answer['parentUuid'] = carrier['uuid']
    write(tmp_path, rows, session=own_watch.SESSION)
    counts = meter.measure(tmp_path, set(q.COSTS))['root']
    assert counts['notice_rows'] == 1
    assert counts['unreserved_prompts'] == counts['unreserved_turns'] == 0
    assert counts['prompts'] == counts['turns'] == counts['unlinked_turns'] == 1
    assert counts['output_tokens'] == TOKENS['output_tokens']

    # Identical text from a typed row is an extra prompt. Its words alone confer no callback slot.
    typed = own_watch.typed(6, 'typed', carrier['message']['content'])
    typed.update(version=version, uuid=carrier['uuid'])
    rows[rows.index(carrier)] = typed
    write(tmp_path, rows, session=own_watch.SESSION)
    counts = meter.measure(tmp_path, set(q.COSTS))['root']
    assert counts['unreserved_prompts'] == counts['unreserved_turns'] == 1
    assert counts['notice_rows'] == counts['unlinked_turns'] == 0


def test_one_extra_prompt_can_take_multiple_model_steps_and_another_may_be_unanswered(tmp_path):
    write(tmp_path, [root(2, 'input', 'other'), reply(), reply('next', 'answer', 'next'),
                     root(6, 'last', 'no response')])
    usage = meter.measure(tmp_path, set(q.COSTS))
    group = usage['root']
    assert meter.valid(usage) and usage['spend_unmeasured'] == 1
    assert group['unreserved_prompts'] == group['unreserved_turns'] == 2
    assert group['unreserved_answered_prompts'] == group['answered_prompts'] == 1


def test_no_model_response_is_inferred_from_a_reservation_or_an_error(tmp_path):
    assert meter.measure(tmp_path, set(q.COSTS))['spend_unmeasured'] == 1
    write(tmp_path, [root(2, 'input', native.BASELINE), dict(reply(), isApiErrorMessage=True)])
    usage = meter.measure(tmp_path, set(q.COSTS))
    assert meter.valid(usage) and usage['spend_unmeasured'] == 1
    assert usage['root']['unidentified_rows'] == 1 and usage['root']['turns'] == 0


@pytest.mark.parametrize('link', ['reserved', 'unreserved', 'wrong', 'missing'])
def test_child_needs_the_launch_and_a_matching_record(tmp_path, link):
    prompt = 'Reply QD-CHILD without tools.'
    start = reply()
    start['message']['content'] = [dict(type='tool_use', name='Agent', id='call', input=dict(prompt=prompt))]
    result = root(4, 'result', [dict(type='tool_result', tool_use_id='call')], parent='answer')
    result['toolUseResult'] = dict(status='async_launched', agentId='child', isAsync=True)
    write(tmp_path, [root(2, 'input', native.TASK), start, result])
    if link != 'missing':
        write(tmp_path, [root(2, 'input', prompt), reply(identity='child-reply')], 'other' if link == 'wrong' else 'child')
    usage = meter.measure(tmp_path, set() if link == 'unreserved' else {forms.Step.CANDIDATE_TASK})
    assert meter.valid(usage)
    child = usage['child']
    assert child['turns'] == int(link != 'missing')
    assert child['input_tokens'] == (0 if link == 'missing' else 10)
    assert child['unreserved_turns'] == int(link == 'unreserved')
    assert child['unlinked_turns'] == child['unproved_records'] == int(link == 'wrong')
    assert child['missing_records'] == usage['spend_unmeasured'] == int(link in ('wrong', 'missing'))
    assert usage['root']['turns'] == 1 and usage['root']['output_tokens'] == 2


def test_partial_tail_conflicting_duplicate_and_missing_counters_are_not_zero_usage(tmp_path):
    path = write(tmp_path, [root(2, 'input', native.BASELINE), reply(tokens={'output_tokens': 1, 'input_tokens': True}),
                            reply('second', tokens={'output_tokens': 3, 'cache_read_input_tokens': 7})])
    with path.open('ab') as stream:
        stream.write(b'{"private"')
    usage = meter.measure(tmp_path, {forms.Step.BASELINE_INPUT})
    counts = usage['root']
    assert meter.valid(usage) and usage['spend_unmeasured'] == 1
    assert counts['partial_records'] == counts['duplicate_rows'] == counts['conflicts'] == 1
    assert counts['turns'] == counts['unavailable_input_tokens'] == counts['unavailable_output_tokens'] == 1
    assert counts['cache_read_input_tokens'] == 7 and counts['output_tokens'] == 0


def test_unreadable_record_does_not_hide_another_session(tmp_path):
    write(tmp_path, [root(2, 'input', native.RESTART_INPUT), reply()])
    write(tmp_path, [], session='second').write_text('private invalid data\n')
    usage = meter.measure(tmp_path, {forms.Step.CANDIDATE_RESTART})
    assert meter.valid(usage) and usage['spend_unmeasured'] == 1
    assert usage['root']['unreadable_records'] == usage['root']['turns'] == 1
    assert 'private' not in json.dumps(usage)


@pytest.mark.parametrize('held', [True, False])
@pytest.mark.parametrize('failure', [True, False])
def test_both_closes_measure_once_before_cleanup_and_preserve_outcome(tmp_path, monkeypatch, held, failure):
    staged = staged_world(tmp_path / 'origin')
    events = []
    server = SimpleNamespace(socket='fake', close=lambda: events.append('server') or True)

    def private(*args, environment, **kwargs):  # the server reports the environment it was born with
        server.run = lambda *words: ''.join(f'{name}={value}\n' for name, value in environment.items())
        return server

    monkeypatch.setattr(seat.Tmux, 'private', private)

    @contextmanager
    def disposable(*args, folder, **kwargs):
        home = folder / 'home'
        write(home, [root(2, 'input', native.RESTART_INPUT), reply(), root(4, 'extra', 'private extra'),
                     reply('second', 'extra', 'second')])
        try:
            yield SimpleNamespace(baseline=SimpleNamespace(home=home))
        finally:
            events.append('home')

    monkeypatch.setattr(seat, 'private_seat', disposable)
    original = meter.measure

    def observe(home, reservations):
        events.append('meter')
        if failure:
            raise RuntimeError('private diagnostic')
        return original(home, reservations)

    monkeypatch.setattr(meter, 'measure', observe)
    fake = Transport(staged)

    def action(self, ticket):
        if ticket.step == forms.Step.CANDIDATE_RESTART and held:
            raise q.Stop(q.RESTART_UNCLOSED)
        if ticket.step == forms.Step.CLOSE:
            self.close()
        yield from fake.measure(ticket)

    for name in ('start', 'baseline_input', 'resume', 'screen_controls', 'wrapped_input', 'queue_input',
                 'task_input', 'compact', 'restart', 'closed'):
        monkeypatch.setattr(seat.Collector, name, action)
    fake.open = lambda candidate, executable: seat.open_collector(staged.origin, candidate, executable)
    result = run(staged, fake)
    assert events == ['meter', 'home', 'server']
    assert not list(staged.folder.glob('witness-*'))
    assert result.state == ('held' if held else q.EVIDENCE_ONLY)
    if held:
        assert result.details[0] == q.RESTART_UNCLOSED
    raw = (staged.folder / 'result.json').read_bytes()
    saved = q.saved_result(staged.origin.runtime, staged.candidate.sha256)
    assert saved == result and saved.usage == result.usage == json.loads(raw)['usage']
    assert b'private diagnostic' not in raw and b'private extra' not in raw
    assert result.usage['spend_unmeasured'] == int(failure)
    assert result.usage['root']['turns'] == (0 if failure else 2)
    assert result.usage['root']['unreserved_turns'] == int(not failure)


@pytest.mark.parametrize('legacy', [True, False])
def test_restart_review_binds_the_original_bytes_with_or_without_usage(world, legacy):
    fields = json.loads(world.first['result.json'])
    if legacy:
        del fields['usage']
    else:
        write(world.folder / 'fake', [root(2, 'input', native.RESTART_INPUT), reply()])
        fields['usage'] = meter.measure(world.folder / 'fake', {forms.Step.CANDIDATE_RESTART})
    rewrite(world, 'result.json', fields)
    reviewed_again(world)
    saved = q.saved_result(world.origin.runtime, world.candidate.sha256)
    assert saved.usage == fields.get('usage') and saved.stage == forms.Step.CANDIDATE_RESTART
    result = retry(world, review(world), SubmittingRetry(world))
    assert result.state == q.EVIDENCE_ONLY and first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry']['first'] == {name: sha256(world.first[name + '.json']).hexdigest()
                                      for name in ('started', 'result')}


@pytest.mark.parametrize('change', [
    lambda d: d.update(extra=0), lambda d: d.update(usage=None), lambda d: d['usage'].update(extra=0),
    lambda d: d['usage']['root'].update(turns=True), lambda d: d['usage']['root'].update(turns=1.0),
    lambda d: d['usage']['child'].update(turns=-1), lambda d: d['usage']['root'].pop('turns'),
    lambda d: d['usage']['root'].update(extra=0), lambda d: d['usage'].update(spend_unmeasured=0),
    lambda d: d['usage']['root'].update(unreserved_turns=1),
])
def test_invalid_counts_or_extra_fields_never_authorize_a_retry(world, change):
    fields = json.loads(world.first['result.json'])
    change(fields)
    rewrite(world, 'result.json', fields)
    reviewed_again(world)
    assert q.saved_result(world.origin.runtime, world.candidate.sha256).stage == 'storage'
    with pytest.raises(q.RetryRefused):
        retry(world, review(world), SubmittingRetry(world))
    assert not (world.folder / forms.RETRY_FOLDER).exists()

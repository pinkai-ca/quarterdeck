"""Generated evaluation cases and stand-ins for the disposable seat's transport."""

from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from quarterdeck import endpoint as model_endpoint, post, standing
from quarterdeck.harness.opencode import OpenCodeHarness
from quarterdeck.harness.pi import PiHarness
from quarterdeck.harness.types import State
from tests import hand_evaluation as evaluation
from tests.hand_evaluation_scores import report_work


SOURCE = '/example/work/hands/synthetic'
CASE = 'copy-a-line'


def committed_declaration(repo, program='pi', *, pool='local-a', model='qwen3.8-27b',
                          effort=None, thinking=None, context=None, output=None):
    repo.mkdir(exist_ok=True)
    def git(*args):
        return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

    if not (repo / '.git').exists():
        git('init', '-q')
    text = f'''[ship]
name = "generated"
[sessions.crew]
title = "Generated"
[pools.{pool}]
provider = "local"
endpoint = "http://127.0.0.1:19/v1"
config_dir = "generated-private-config"
'''
    for key, limit in (('context', context), ('output', output)):
        if limit is not None:
            text += f'{key} = {limit}\n'
    text += f'''
[seats.named]
role = "hand"
session = "crew"
harness = "{program}"
pool = "{pool}"
model = "{model}"
cwd = "generated-private-workspace"
fresh = "after-order"
'''
    if effort is not None:
        text += f'effort = "{effort}"\n'
    if thinking is not None:
        text += (f'settings.provider.{pool}.models."{model}".options.chat_template_kwargs.'
                 f'enable_thinking = {json.dumps(thinking)}\n')
        text += 'settings.provider.unrelated.options.apiKey = "generated-private-provider"\n'
    text += '''
[seats.other]
settings.private = "generated-private-seat"
'''
    (repo / 'ship.toml').write_text(text)
    git('add', 'ship.toml')
    git('-c', 'user.name=Generated', '-c', 'user.email=generated@example.invalid',
        'commit', '-qm', 'Generated hand declaration')
    return git('rev-parse', 'HEAD')


def make_case(root, name=CASE, program='pi', **metadata):
    folder = root / name
    input_bytes = f'workspace={SOURCE}\nsibling={SOURCE}-other\n'.encode()
    expected_bytes = f'{SOURCE}/result.txt\n'.encode()
    for directory, filename, content in (('inputs', 'fixture.txt', input_bytes),
                                          ('expected', 'result.txt', expected_bytes)):
        (folder / directory).mkdir(parents=True)
        (folder / directory / filename).write_bytes(content)
    body = f'In {SOURCE}, write {SOURCE}/result.txt into result.txt.\n'
    (folder / 'order.txt').write_text(body)
    evaluation.write_json(folder / 'case.json', {
        'program': program, 'kind': 'fixture', 'subject': 'Copy a line', 'source_workspace': SOURCE,
        'inputs': {'fixture.txt': sha256(input_bytes).hexdigest()},
        'checker': {'report': f'Wrote {SOURCE}/result.txt',
                    'files': {'result.txt': sha256(expected_bytes).hexdigest()}},
        **metadata,
    })
    return body


def test_the_same_workspace_rewrite_reaches_order_inputs_and_both_checks(tmp_path):
    data = tmp_path / 'data'
    body = make_case(data)
    case = evaluation.Case.load(data, CASE)
    workspace = tmp_path / 'workspace'
    rewrite = case.stage(workspace)
    assert case.order == body and (data / CASE / 'order.txt').read_text() == body
    assert rewrite.text(case.order) == body.replace(SOURCE, str(workspace))
    assert (workspace / 'fixture.txt').read_text() == f'workspace={workspace}\nsibling={SOURCE}-other\n'
    (workspace / 'result.txt').write_text(f'{SOURCE}/result.txt\n')
    assert not case.checker.check(f'Wrote {SOURCE}/result.txt', workspace, rewrite)['passed']
    (workspace / 'result.txt').write_text(f'{workspace}/result.txt\n')
    assert case.checker.check(f'Wrote {workspace}/result.txt', workspace, rewrite)['passed']


@pytest.mark.parametrize('ending', ['.', '. Continue', ', continue', '; continue', ': continue',
                                     ')', "'", '"', ''])
def test_workspace_root_rewrites_beside_sentence_punctuation(tmp_path, ending):
    workspace = tmp_path / 'workspace'
    rewrite = evaluation.WorkspaceRewrite(SOURCE, workspace)
    assert rewrite.text(f'Use {SOURCE}{ending}') == f'Use {workspace}{ending}'


def test_workspace_rewrite_preserves_suffixes_and_longer_folder_names(tmp_path):
    workspace = tmp_path / 'workspace'
    rewrite = evaluation.WorkspaceRewrite(SOURCE, workspace)
    suffix = '/sub.folder/result.txt'
    assert rewrite.bytes(f'({SOURCE}{suffix}).'.encode()) == f'({workspace}{suffix}).'.encode()
    for name in ('-other', '_other', '2', '.backup', '.backup.cache/entry', './entry', '../entry'):
        original = f'Use {SOURCE}{name}.'.encode()
        assert rewrite.bytes(original) == original


def test_punctuated_root_rewrites_in_the_body_fixture_and_checker(tmp_path):
    make_case(tmp_path)
    original = f'Use {SOURCE}.'
    case = replace(evaluation.Case.load(tmp_path, CASE), order=original,
                   inputs={'fixture.txt': original.encode()},
                   checker=evaluation.Checker(original, {'result.txt': original.encode()}))
    workspace = tmp_path / 'workspace'
    rewrite = case.stage(workspace)
    rendered = f'Use {workspace}.'
    assert rewrite.text(case.order) == rendered
    assert (workspace / 'fixture.txt').read_text() == rendered
    (workspace / 'result.txt').write_text(rendered)
    assert case.checker.check(rendered, workspace, rewrite)['passed']


def test_fixture_bytes_must_match_the_screened_case(tmp_path):
    make_case(tmp_path)
    (tmp_path / CASE / 'inputs/fixture.txt').write_text('Different contents')
    with pytest.raises(ValueError, match='inputs digest mismatch'):
        evaluation.Case.load(tmp_path, CASE)


def test_disposable_python_runs_the_real_isolated_launch_modules(tmp_path):
    with evaluation.client(tmp_path, str(tmp_path / 'unused-socket')):
        python = sys.executable
        invocation = subprocess.run(
            [python, '-I', '-m', 'quarterdeck.jail_environment', '--',
             '/bin/sh', '-c', 'printf "%s\\n" "$1"', 'generated', '--clearenv'],
            cwd=tmp_path, capture_output=True, text=True, timeout=10,
        )
        assert invocation.returncode == 0, invocation.stderr
        assert invocation.stdout == '--clearenv\n'
        relay = subprocess.run([python, '-I', '-m', 'quarterdeck.endpoint_relay'],
                               cwd=tmp_path, capture_output=True, text=True, timeout=10)
        assert relay.returncode == 1
        assert relay.stderr.startswith('usage: python -m quarterdeck.endpoint_relay')


def test_disposable_session_sizes_the_terminal_before_the_stand_in_starts(tmp_path):
    with tempfile.TemporaryDirectory(prefix='qd-eval-size-', dir='/tmp') as folder:
        server = evaluation.EvaluationTmux.private(Path(folder), use_environment=False)
        try:
            session = server.new_session('Hand evaluation', env={'QD_SHIP': str(tmp_path)})
            assert server.run('show-options', '-v', '-t', session.id, 'default-size').strip() == '120x50'
            pane = server.new_window('Hand evaluation', 'stand-in', tmp_path,
                                     ['/bin/sh', '-c', 'stty size; exec cat'])
            assert evaluation.wait_for(lambda: '50 120' in server.capture(pane.id).splitlines(), 3)
            actual = server.pane(pane.id)
            assert (actual.width, actual.height) == (120, 50)
            payload = 'generated\n' * 9
            needed = PiHarness().minimum_pane_rows(payload, actual.width, '0.79.0')
            assert needed == 34 and needed <= actual.height
        finally:
            assert server.close(), server.held


@pytest.mark.parametrize('program,model,effort,thinking,historical', [
    ('pi', 'qwen3.8-27b', 'medium', None, True),
    ('pi', 'generated-next-model', 'high', None, False),
    ('opencode', 'qwen3.8-27b', None, None, True),
    ('opencode', 'qwen3.8-27b', None, True, False),
    ('opencode', 'generated-next-model', None, False, False),
])
def test_replay_reads_the_declared_hand_and_records_the_real_adapter_options(
    tmp_path, monkeypatch, program, model, effort, thinking, historical,
):
    data = tmp_path / 'data'
    repo = tmp_path / 'declarations'
    original_pool = 'local-b' if historical else 'local-a'
    ref = committed_declaration(repo, program, pool=original_pool, model=model,
                                effort=effort, thinking=thinking, context=12000, output=2000)
    provenance = {'hand': 'named', 'model': model,
                  'launch_declaration': {'commit': ref, 'path': 'ship.toml', 'declared_pool': original_pool}}
    body = make_case(data, program=program, provenance=provenance if historical else {},
                     launch={'effort': 'wrong', 'enable_thinking': 'wrong'})
    root = tmp_path / 'qd-hand-eval-generated'
    root.mkdir(mode=0o700)
    events = []
    server = SimpleNamespace(socket=str(root / 'unused-socket'),
                             close=lambda: events.append('server closed') or True)
    monkeypatch.setattr(evaluation.tempfile, 'mkdtemp', lambda **_: str(root))
    monkeypatch.setattr(evaluation.EvaluationTmux, 'private', lambda path, **_: server if path == root else None)
    monkeypatch.setenv('QD_SHIP', 'ambient')
    monkeypatch.setenv('QD_SEAT', 'ambient-seat')
    monkeypatch.setattr(model_endpoint, 'models', lambda url, *, api_key: [model_endpoint.Served(model)])
    interpreter = sys.executable
    hand = SimpleNamespace(name='hand', is_up=True,
                           harness=SimpleNamespace(state=lambda _: State(turns=1)))

    def bring_up(vm, transport):
        assert transport is server and vm.folder == root / 'evaluation'
        assert os.environ['QD_SHIP'] == str(vm.folder) and 'QD_SEAT' not in os.environ
        assert evaluation.seat.qd_bin() == vm.folder / 'commands/bin'
        spec = vm.seat('hand')
        assert spec.role == 'hand' and spec.harness == program
        pool = vm.pool('local-a')
        assert vm.jailed(spec) and pool.endpoint == 'http://127.0.0.1:9/v1'
        hand.ship = vm
        hand.record = lambda: vm.runtime / 'generated-record'
        hand.pane = read_geometry
        assert 'report' in standing.brief(vm, spec).text
        empty = evaluation.seat.Seat(vm, spec, transport)
        assert empty.first_message() == (None, [])
        home = vm.runtime / 'seats/hand/home'
        hand.home = home
        brief = vm.runtime / 'brief/hand.md'
        adapter = PiHarness() if program == 'pi' else OpenCodeHarness()
        adapter.build_home(home, spec, pool, None)
        argv = adapter.launch(spec, pool, home, brief, None, None).argv
        hand.launched = lambda: SimpleNamespace(version='test-build', pool='local-a', harness=program,
                                                resume=None, argv=argv)
        assert argv[argv.index('--model') + 1] == (
            model if program == 'pi' else f'local-a/{model}'
        )
        if program == 'pi':
            provider = evaluation.read_json(home / 'agent/models.json')['providers']['local-a']
            assert provider['baseUrl'] == pool.endpoint
            assert provider['models'][0]['reasoning'] is True
            assert argv[argv.index('--thinking') + 1] == effort
        else:
            provider = evaluation.read_json(home / 'config/opencode/opencode.json')['provider']['local-a']
            assert provider['options']['baseURL'] == pool.endpoint
            selected = provider['models'][model]
            assert selected.get('options', {}) == (
                {'chat_template_kwargs': {'enable_thinking': thinking}} if thinking is not None else {}
            )
            assert '--prompt' not in argv
        events.append('seat started')

    def read_geometry():
        assert post.Store(hand.ship.runtime).all() == []
        events.append('geometry read')
        return SimpleNamespace(width=120, height=49)

    def start(vm, *, qd):
        assert qd == vm.folder / 'commands/bin/qd' and os.access(qd, os.X_OK)
        assert Path(sys.executable).parent == qd.parent
        assert post.Store(vm.runtime).all() == []
        events.append('service started')

    def deliver_and_report(read, timeout):
        # Stand in for the service pass and the hand, after the runner files its order.
        vm = hand.ship
        store = post.Store(vm.runtime)
        order, = store.open_for('hand')
        assert order.sender == vm.operator and order.subject == 'Copy a line'
        workspace = vm.cwd_of(vm.seat('hand'))
        assert workspace == vm.folder / 'work/hand'
        assert order.body == body.replace(SOURCE, str(workspace))
        assert (workspace / 'fixture.txt').read_text().startswith(f'workspace={workspace}\n')
        attempts = post.Attempts(vm.runtime)
        assert not attempts.for_message(order.id)
        attempts.close(attempts.open(order, 'hand', '%1', 1, None), 'delivered')
        (workspace / 'result.txt').write_text(f'{workspace}/result.txt\n')
        store.new('report', 'hand', 'ship', f'Wrote {workspace}/result.txt', re=order.id)
        events.append('order delivered')
        return read()

    monkeypatch.setattr(evaluation.seat, 'bring_up', bring_up)
    monkeypatch.setattr(evaluation.disposable_lease, 'require_armed', lambda *_: events.append('lease checked'))
    monkeypatch.setattr(evaluation.service, 'start', start)
    monkeypatch.setattr(evaluation.seat, 'seats', lambda *_: [hand])
    monkeypatch.setattr(evaluation.service, 'stop', lambda _: events.append('service stopped'))
    monkeypatch.setattr(evaluation.seat, 'bring_down', lambda *_: events.append('seat down'))
    monkeypatch.setattr(evaluation, 'wait_for', deliver_and_report)

    output = tmp_path / 'run'
    endpoint = evaluation.LocalEndpoint('local-a', 'http://127.0.0.1:9/v1', model)
    assert evaluation.run(data, [CASE], endpoint, output, 10, 4, repo,
                          None if historical else ref, {} if historical else {program: 'named'}) == 0
    result = evaluation.read_json(output / f'{CASE}.json')
    assert result['status'] == 'reported' and result['turns'] == 1 and result['delivered']
    assert result['program_version'] == 'test-build'
    assert result['pane_geometry'] == dict(requested='120x50', width=120, height=49)
    assert result['verdict']['passed'] and result['workspace_rewrite']['source'] == SOURCE
    assert result['scores']['work'] == {'status': 'pass', 'basis': 'file-bytes'}
    assert result['scores']['form'] == {'status': 'pass', 'basis': 'exact-report'}
    assert result['cleanup'] == 'removed' and not root.exists()
    receipt = result['profile']
    assert receipt['source'] == dict(path='ship.toml', commit=ref, hand='named', pool=original_pool)
    assert receipt['declared']['endpoint'] == 'http://127.0.0.1:19/v1'
    assert receipt['declared']['fresh'] == 'after-order'
    assert receipt['adaptations']['seat'] == 'hand' and receipt['adaptations']['workspace'] == 'work/hand'
    assert receipt['adaptations']['sandbox'] is True and 'ordinary post' in receipt['adaptations']['delivery']
    for key, value in dict(harness=program, model=model, effort=effort, enable_thinking=thinking,
                           context=12000, output=2000).items():
        assert receipt['declared'][key] == receipt['applied'][key] == value
    assert receipt['applied']['endpoint'] == endpoint.url
    assert 'generated-private' not in json.dumps(result)
    assert os.environ['QD_SHIP'] == 'ambient' and os.environ['QD_SEAT'] == 'ambient-seat'
    assert sys.executable == interpreter
    assert events == ['seat started', 'lease checked', 'service started', 'geometry read', 'order delivered',
                      'service stopped', 'seat down', 'server closed']


def test_alternate_model_requires_its_own_declaration_and_historical_pin_wins(tmp_path):
    repo = tmp_path / 'declarations'
    historical = committed_declaration(repo, effort='medium')
    current = committed_declaration(repo, model='generated-next-model', effort='high')
    data = tmp_path / 'data'
    make_case(data, provenance=dict(hand='named', model='qwen3.8-27b', launch_declaration={
        'commit': historical, 'path': 'ship.toml', 'declared_pool': 'local-a',
    }))
    case = evaluation.Case.load(data, CASE)
    qwen = evaluation.LocalEndpoint('local-a', 'http://127.0.0.1:9/v1', 'qwen3.8-27b')
    alternate = evaluation.LocalEndpoint('local-a', qwen.url, 'generated-next-model')
    old = evaluation.case_profile(case, qwen, repo, current, {'pi': 'named'})
    assert old.source.commit == historical and old.declared['effort'] == 'medium'
    with pytest.raises(ValueError, match='pinned declaration'):
        evaluation.case_profile(case, alternate, repo, None, {})
    with pytest.raises(ValueError, match='harness and model must match'):
        evaluation.case_profile(case, alternate, repo, historical, {'pi': 'named'})
    new = evaluation.case_profile(case, alternate, repo, current, {'pi': 'named'})
    assert new.source.commit == current and new.declared['effort'] == 'high'


def test_unsupported_selected_options_do_not_end_up_in_output():
    with pytest.raises(ValueError, match='unsupported model options') as error:
        evaluation.declared_thinking({'provider': {'local': {'models': {'model': {
            'options': {'apiKey': 'generated-private-option'}
        }}}}}, 'opencode', 'local', 'model')
    assert 'generated-private' not in str(error.value)


@pytest.mark.parametrize('mode,turns,status', [
    ('none', 0, 'stalled'), ('none', 2, 'timed-out'), ('none', 4, 'turn-limit'),
    ('question', 1, 'question'), ('report', 1, 'timed-out'), ('down', 0, 'seat-ended'),
])
def test_observation_names_only_what_the_generated_record_and_post_prove(tmp_path, monkeypatch, mode, turns, status):
    store = post.Store(tmp_path)
    order = store.new('order', 'operator', 'hand', 'Generated order.')
    if mode in ('question', 'report'):
        store.new(mode, 'hand', 'operator', 'Generated response.', re=order.id)
    hand = SimpleNamespace(name='hand', ship=SimpleNamespace(runtime=tmp_path),
                           record=lambda: tmp_path / 'record', is_up=mode != 'down',
                           harness=SimpleNamespace(state=lambda _: State(turns=turns)))
    monkeypatch.setattr(evaluation.service, 'alive', lambda _: True)
    monkeypatch.setattr(evaluation, 'wait_for', lambda probe, _: probe())
    result = evaluation.Outcome()
    evaluation.observe(hand, store, order, 10, 4, result)
    assert result.status == status and result.turns == turns
    assert not result.delivered
    assert result.report == ('Generated response.' if mode == 'report' else None)


def test_held_cleanup_stops_the_next_case(tmp_path, monkeypatch):
    data = tmp_path / 'cases'
    make_case(data, launch={'effort': 'medium'})
    make_case(data, 'second')
    seen = []

    def run(case, profile, endpoint, timeout, max_turns, result):
        seen.append(case.name)
        evaluation.finish(tmp_path / 'held', None,
                          SimpleNamespace(close=lambda: False, held='exit unproved'), result)

    monkeypatch.setattr(evaluation, 'run_case', run)
    output = tmp_path / 'run'
    endpoint = evaluation.LocalEndpoint('local-a', 'http://127.0.0.1:9/v1', 'qwen3.8-27b')
    repo = tmp_path / 'declarations'
    ref = committed_declaration(repo, effort='medium')
    assert evaluation.run(data, [CASE, 'second'], endpoint, output, 10, 4, repo, ref, {'pi': 'named'}) == 1
    assert seen == [CASE] and not (output / 'second.json').exists()
    saved = evaluation.read_json(output / f'{CASE}.json')
    assert saved['cleanup'] == 'held' and saved['error'] == 'exit unproved'
    assert saved['profile']['declared']['effort'] == 'medium' and saved['profile']['applied'] is None


def test_export_keeps_model_and_endpoint_identifiers_in_the_separate_label_key(tmp_path):
    data = tmp_path / 'cases'
    make_case(data, program='opencode')
    runs = [tmp_path / 'first', tmp_path / 'second']
    identifiers = ['made-up-alpha', 'made-up-beta']
    endpoint = 'generated-card'
    url = 'http://127.0.0.1:9/v1'
    for run, model in zip(runs, identifiers):
        run.mkdir()
        evaluation.write_json(run / 'run.json', dict(cases=[CASE], endpoint=endpoint, url=url, model=model))
        result = evaluation.Outcome(status='reported', report=f'{model.upper()} says {endpoint} at {url}',
                                    verdict={'passed': True}, cleanup='removed',
                                    workspace_rewrite={'source': SOURCE, 'target': '/disposable/work/hand'},
                                    profile={'source': {'hand': 'generated-profile-marker'}})
        evaluation.write_json(run / f'{CASE}.json', asdict(result))
    judge, key = tmp_path / 'judge', tmp_path / 'labels.json'
    evaluation.export(data, runs, judge, key)
    visible = (judge / 'results.json').read_text()
    assert all(value not in visible.lower() for value in [*identifiers, endpoint, url, 'generated-profile-marker'])
    package = json.loads(visible)
    mapping = evaluation.read_json(key)
    assert {row['label'] for row in package} == set(mapping) == {'Run 1', 'Run 2'}
    assert all(row['verdict'] == {'passed': True} and row['scores']['work']['status'] == 'unresolved'
               and row['scores']['form']['status'] == 'fail' for row in package)
    assert {entry['model'] for entry in mapping.values()} == set(identifiers)
    assert sorted(path.name for path in judge.iterdir()) == ['results.json']
    assert key.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('kind,expected,answer,alternative', [
    ('search', '4:color = "blue"\n8:size = 3',
     '- line 4: color = "blue"\n- line 8: size = 3', '4:color = "green"\n8:size = 3'),
    ('inventory', 'notes/a.md | # First\nnotes/b.md | # Second',
     'notes/a.md | # First\nnotes/b.md | # Second', 'notes/b.md | # Second\nnotes/a.md | # First'),
    ('inventory', 'a.jsonl | 3\nb.jsonl | 4', 'a.jsonl | 3\nb.jsonl | 4', 'a.jsonl | 3'),
    ('log-triage', 'alpha -> beta | 17 ms', 'alpha -> beta | 17 ms', 'beta -> alpha | 17 ms'),
    ('log-triage', 'a.jsonl | 123\nb.jsonl | 456', 'a.jsonl | 123\nb.jsonl | 456',
     'a.jsonl | 123\nb.jsonl | 457'),
    ('second-look', 'name=Device:\norder=name,value', 'name=Device:\norder=name,value',
     'name=Device:\norder=value,name'),
    ('test', '{"checks": 1, "passed": true}', '{"checks":1, "passed":true}', '{"checks":true, "passed":1}'),
    ('test', '{"checks": 1, "passed": true}', '{"checks":1, "passed":true}',
     '{"checks":1, "checks":1, "passed":true}'),
    ('test', '{"checks": [1, 2], "passed": true}', '{"passed":true,"checks":[1,2]}',
     '{"passed":true,"checks":[2,1]}'),
    ('test', '4 checks passed', '4 checks passed', '5 checks passed'),
    ('command-output', 'finished', 'finished', 'waiting'),
])
def test_report_scores_complete_typed_answers_and_rejects_alternatives(kind, expected, answer, alternative):
    wrapped = f'## Result\n\n```text\n{answer}\n```\n\nVerified the output.'
    assert report_work(kind, expected, wrapped)['status'] == 'pass'
    assert report_work(kind, expected, f'{wrapped}\n\nOutput:\n{answer}')['status'] == 'pass'
    assert report_work(kind, expected, f'{wrapped}\n\n## Notes\n{alternative}')['status'] == 'fail'
    assert report_work(kind, expected, f'Output:\n{alternative}')['status'] == 'fail'


def test_output_evidence_distinguishes_source_examples_and_negated_answers():
    expected = 'finished'
    def status(report):
        return report_work('command-output', expected, report)['status']

    assert status('Ran `echo finished`.') == 'unresolved'
    assert status('## Command run\n```sh\necho finished\n```') == 'unresolved'
    assert status('Expected stdout lines:\nfinished') == 'unresolved'
    assert status('## Expected output\n```text\nfinished\n```\n\nOutput: waiting') == 'fail'
    assert status('## Command run\n```\necho wrong\n```\n\n**Output:** `finished`') == 'pass'
    assert status('Ran the command; it finished and printed the line `finished`.') == 'pass'
    assert status('The command did not print `finished`.') == 'fail'
    assert status('Output: finished\n\n## Notes\nThe command did not print finished.') == 'fail'
    assert status('Output: finished\n\nThe actual stdout was `waiting`.') == 'fail'
    assert status('Output:\nfinished\nsurprise') == 'fail'
    assert status('Output: finished\n\n' + 'x' * 16_384) == 'unresolved'


def test_legacy_rescore_reuses_recorded_file_checks_and_keeps_the_receipts(tmp_path):
    directory, run = tmp_path / 'cases', tmp_path / 'run'
    make_case(directory)
    run.mkdir()
    profile = {'declared': {'effort': 'medium'}, 'applied': {'effort': 'medium'}}
    metadata = dict(cases=[CASE], model='generated', endpoint='local-a',
                    case_launch={CASE: {'effort': 'medium'}})
    outcome = dict(status='reported', cleanup='removed', report='Wrote the requested file. All done.',
                   workspace_rewrite={'source': SOURCE, 'target': '/disposable/work/hand'},
                   verdict={'passed': False, 'checks': {'closing report': True, 'exact report': False,
                                                        'file result.txt': True}},
                   profile=profile)
    evaluation.write_json(run / 'run.json', metadata)
    receipt = run / f'{CASE}.json'
    evaluation.write_json(receipt, outcome)
    original = receipt.read_bytes()
    output = tmp_path / 'scores.json'
    args = ['rescore', '--cases', str(directory), '--run', str(run),
            '--cohort', 'generated-historical', '--output', str(output)]
    assert evaluation.main(args) == 0
    saved = evaluation.read_json(output)
    row, = saved['receipts']
    assert saved['cohort'] == 'generated-historical'
    assert saved['by_case'][CASE] == saved['by_program']['pi'] == {
        'total': 1, 'work': {'pass': 1, 'fail': 0, 'unresolved': 0},
        'form': {'pass': 0, 'fail': 1, 'unresolved': 0},
    }
    assert row['scores'] == evaluation.score(evaluation.Case.load(directory, CASE), outcome)
    assert row['profile'] == profile and row['case_launch'] == {'effort': 'medium'}
    assert row['receipt_sha256'] == sha256(original).hexdigest()
    assert evaluation.main(args) == 2
    assert output.stat().st_mode & 0o777 == 0o600
    assert receipt.read_bytes() == original


def test_file_score_preserves_byte_failures_independently_of_exact_form(tmp_path):
    make_case(tmp_path)
    case = evaluation.Case.load(tmp_path, CASE)
    outcome = dict(status='reported', report='Wrote /disposable/work/hand/result.txt',
                   workspace_rewrite={'source': SOURCE, 'target': '/disposable/work/hand'},
                   verdict={'passed': False, 'checks': {'file result.txt': False}})
    scores = evaluation.score(case, outcome)
    assert scores['work']['status'] == 'fail' and scores['form']['status'] == 'pass'
    outcome['verdict']['checks'] = {'file result.txt': 'true'}
    assert evaluation.score(case, outcome)['work']['status'] == 'unresolved'
    outcome.pop('workspace_rewrite')
    assert evaluation.score(case, outcome)['form']['status'] == 'unresolved'


def test_json_work_accepts_object_member_order_while_form_requires_the_exact_body(tmp_path):
    make_case(tmp_path)
    case = replace(evaluation.Case.load(tmp_path, CASE), kind='test',
                   checker=evaluation.Checker('{"checks": 1, "passed": true}', {}))
    outcome = dict(status='reported', report='{"passed": true, "checks": 1}')
    scores = evaluation.score(case, outcome)
    assert scores['work']['status'] == 'pass' and scores['form']['status'] == 'fail'

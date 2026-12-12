"""The Codex rehearsal adapter on generated records and screens in the two measured shapes (0.166.0's and
0.177.1's): structure without text, the input boundary, the six observations, each fixed case on its own, the fleet's
geometry and the screens that stop a run. No program runs and no account is used.
"""

from datetime import UTC, datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import post_message as pm, release_rehearsal as rr
from quarterdeck.harness import codex_cases, codex_rehearsal as cr
from quarterdeck.harness.codex import CodexHarness, FramedScreen

MARKER = 'qd-generated-text-marker-51c0de'  # every text value of the generated records carries it
AT = datetime(2030, 1, 1, tzinfo=UTC)
NATIVE = CodexHarness()


def order(body, short='0a1b2c'):
    return pm.Message(id=f'ord-20300101-0000-ship-{short}', kind='order', sender='ship', to='qd-check-codex-0000',
                      at=AT, body=body, subject='generated')


def line(kind, payload, second=0):
    return json.dumps(dict(timestamp=f'2030-01-01T00:00:{second:02d}Z', type=kind, payload=payload))


def user(text, second):
    return line('response_item', dict(type='message', role='user', content=[dict(type='input_text', text=text)]), second)


def completed(item, second, **extra):
    return line('event_msg', dict(type='item_completed', thread_id='t', turn_id='u', item=item, started_at_ms=1,
                                  completed_at_ms=2, **extra), second)


def record_177(path: Path, inputs) -> Path:
    """0.177.1's measured shape: counted agent messages, summary-only reasoning, code-mode exec whose process
    completions link to no call."""
    rows = [line('session_meta', dict(id='generated', cwd=MARKER, cli_version='0.177.1'))]
    for n, text in enumerate(inputs):
        rows += [line('event_msg', dict(type='task_started', turn_id=f'u{n}'), n), user(text, n),
                 completed(dict(type='Reasoning', id='r', raw_content=[], summary_text=[MARKER]), n),
                 line('response_item', dict(type='custom_tool_call', name='exec', call_id=f'c{n}', input=MARKER,
                                            status='completed'), n),
                 completed(dict(type='CommandExecution', id=f'p{n}', command=[MARKER], cwd=MARKER,
                                duration=dict(secs=0, nanos=0), exit_code=0, parsed_cmd=[], process_id='9',
                                source='unified_exec_startup', status='completed', aggregated_output=MARKER), n),
                 line('response_item', dict(type='custom_tool_call_output', call_id=f'c{n}', output=[MARKER, MARKER]), n),
                 completed(dict(type='AgentMessage', id='a', phase='final_answer', content=[dict(type='Text', text=MARKER)]),
                           n, content_token_count=3),
                 line('event_msg', dict(type='task_complete', turn_id=f'u{n}', last_agent_message=MARKER), n)]
    path.write_text('\n'.join(rows) + '\n')
    return path


def record_166(path: Path, inputs) -> Path:
    """0.166.0's shape: a native exec_command call joined to its output, no completed items."""
    rows = [line('session_meta', dict(id='generated', cwd=MARKER, cli_version='0.166.0'))]
    for n, text in enumerate(inputs):
        rows += [line('event_msg', dict(type='task_started', turn_id=f'u{n}'), n), user(text, n),
                 line('response_item', dict(type='reasoning', summary=[], encrypted_content=MARKER), n),
                 line('response_item', dict(type='function_call', name='exec_command', call_id=f'c{n}',
                                            arguments=json.dumps(dict(cmd=MARKER))), n),
                 line('response_item', dict(type='function_call_output', call_id=f'c{n}', output=MARKER), n),
                 line('event_msg', dict(type='task_complete', turn_id=f'u{n}', last_agent_message=MARKER), n)]
    path.write_text('\n'.join(rows) + '\n')
    return path


ORDERS = {'plain': order(cr.PLAIN + f' {MARKER}'), 'tool': order(f'Write the file {MARKER}.\nThen report.', '0d0e0f')}


def dropped(message):
    return pm.typed([message])[:-1]  # both releases record the input without its final newline (measured)


# -- structure, never text -----------------------------------------------------------------------------------------

@pytest.mark.parametrize('writer', [record_177, record_166])
def test_the_record_becomes_structure_with_no_text_of_it(tmp_path, writer):
    path = writer(tmp_path / 'rollout.jsonl', [dropped(ORDERS['plain']), dropped(ORDERS['tool'])])
    structure = cr.record_structure(path)
    assert MARKER not in json.dumps(structure)
    assert structure['lines'] == len(path.read_text().splitlines()) and not structure['truncated']


def test_the_record_read_is_bounded(tmp_path):
    path = record_166(tmp_path / 'rollout.jsonl', [dropped(ORDERS['tool'])] * 30)
    structure = cr.record_structure(path, limit=10)
    assert structure['lines'] == 10 and structure['truncated']


def test_tool_joins_are_worked_out_from_values_and_kept_as_counts(tmp_path):
    new = cr.record_structure(record_177(tmp_path / 'a.jsonl', [dropped(ORDERS['tool'])]))['tools']
    old = cr.record_structure(record_166(tmp_path / 'b.jsonl', [dropped(ORDERS['tool'])]))['tools']
    assert new == dict(calls=1, outputs=1, outputs_joined=True, completions=1, completions_linked=0)
    assert old == dict(calls=1, outputs=1, outputs_joined=True, completions=0, completions_linked=0)


@pytest.mark.parametrize(('recorded', 'label'), [
    (lambda m: pm.typed([m]), 'exact'),
    (dropped, 'final-newline-dropped'),
    (lambda m: '\n' + pm.typed([m]), 'other-boundary'),
    (lambda m: 'another text', 'absent'),
])
def test_the_input_boundary_is_a_class_of_how_the_record_holds_what_was_typed(tmp_path, recorded, label):
    path = record_166(tmp_path / 'rollout.jsonl', [recorded(ORDERS['tool'])])
    found = cr.input_boundary(NATIVE, path, {'tool': ORDERS['tool'], 'plain': None})
    assert found == {'tool': label, 'plain': 'not-sent'}


# -- the observations ------------------------------------------------------------------------------------------------

def version(writer, tmp_path, *, framed, rows):
    path = writer(tmp_path / f'{writer.__name__}.jsonl', [dropped(ORDERS['plain']), dropped(ORDERS['tool'])])
    footer = dict(width=80 if framed else None, status=70, count=rows,
                  rows=[dict(cls='indented-2', cells=60)] * rows)
    start = dict(verdict='passed', sample=dict(width=80, path_cells=106, label='fixed-80'),
                 screen=dict(kind='framed' if framed else 'plain', footer=footer))
    return dict(startup=[start], live=dict(record=cr.record_structure(path),
                                          input_boundary=cr.input_boundary(NATIVE, path, ORDERS)))


def test_the_historical_pair_shows_five_differences_and_a_shared_input_boundary(tmp_path):
    """0.177.1 against 0.166.0, in their measured shapes: last night's differences, and the input boundary the two
    releases share (both drop the final newline), labelled by evidence with nothing expected of it."""
    observed = {'candidate': cr.observations(version(record_177, tmp_path, framed=True, rows=1)),
                'baseline': cr.observations(version(record_166, tmp_path, framed=False, rows=0))}
    compared = rr.compare(observed, cr.OBSERVATIONS)
    assert {name: value['label'] for name, value in compared.items()} == {
        'framing': 'differs', 'input-boundary': 'shared', 'counted-finished-messages': 'differs',
        'reasoning-summary-shape': 'differs', 'long-path-status-wrap': 'differs', 'opaque-tool-finish': 'differs'}
    assert compared['input-boundary']['candidate'] == {'plain': 'final-newline-dropped', 'tool': 'final-newline-dropped'}
    assert compared['opaque-tool-finish']['candidate'] == dict(calls=['custom_tool_call:exec'], outputs_joined=True,
                                                               completions=True, completions_linked=False)
    assert compared['counted-finished-messages'] == dict(label='differs', candidate=['counted'], baseline='none')
    assert compared['reasoning-summary-shape']['candidate'] == ['strings']
    assert MARKER not in json.dumps(compared)


def test_a_version_with_no_reading_leaves_its_observations_unknown(tmp_path):
    observed = {'candidate': cr.observations({}), 'baseline': cr.observations(version(record_166, tmp_path,
                                                                                         framed=False, rows=0))}
    assert {value['label'] for value in rr.compare(observed, cr.OBSERVATIONS).values()} == {'unknown'}


# -- every case on its own -------------------------------------------------------------------------------------------

def test_every_fixed_case_has_its_prerequisites_named():
    assert set(cr.NEEDS) == set(codex_cases.CASES)


def test_a_failing_case_never_hides_the_next():
    def predicate(name):
        if name == 'screen':
            raise codex_cases.qualification.Held('Codex qualification case unproved (screen)')
        if name == 'quiet':
            raise ValueError('generated')
    found = cr.run_cases(dict(order=True, record=True, state=True, turn=True), predicate)
    assert found['screen'] == dict(verdict='failed', reason='unproved (screen)')
    assert found['quiet'] == dict(verdict='failed', reason='raised ValueError')
    assert all(found[name]['verdict'] == 'passed' for name in codex_cases.CASES if name not in ('screen', 'quiet'))


def test_a_case_whose_prerequisite_is_missing_is_not_reached_and_says_which():
    ran = []
    found = cr.run_cases(dict(order=True, record=True, state=True, turn=False), ran.append)
    assert found['tool'] == dict(verdict='not-reached', reason='missing: turn')
    assert found['record-read'] == dict(verdict='not-reached', reason='missing: turn')
    assert found['limit'] == dict(verdict='passed') and 'tool' not in ran
    nothing = cr.run_cases(dict(order=False), ran.append)
    assert nothing['launch'] == dict(verdict='not-reached', reason='missing: tool-turn')


# -- geometry and screens --------------------------------------------------------------------------------------------

def generated_ship(tmp_path, cwds):
    seats = {f's{n}': SimpleNamespace(harness='codex', cwd=cwd) for n, cwd in enumerate(cwds)}
    seats['other'] = SimpleNamespace(harness='claude', cwd=tmp_path / ('x' * 300))
    return SimpleNamespace(seats=seats, workspace=tmp_path, runtime=tmp_path / 'runtime', pools={})


def test_the_samples_take_the_narrowest_and_widest_panes_and_the_fixed_80_at_the_longest_path(tmp_path):
    ship = generated_ship(tmp_path, [tmp_path / 'short', tmp_path / ('long' * 40)])
    samples = cr.geometry(ship, widths=[319, 120, 200])
    assert [(s.width, s.label) for s in samples] == [(120, 'narrowest'), (319, 'widest'), (80, 'fixed-80')]
    assert {s.path_cells for s in samples} == {len(cr.shown_path(tmp_path / ('long' * 40)))}
    only = cr.geometry(generated_ship(tmp_path, [tmp_path]), widths=[])
    expected = len(cr.shown_path(tmp_path / 'runtime' / 'release-qualifications' / ('qd-daily-live-' + '0' * 16)
                                 / 'workspace'))
    assert [(s.width, s.path_cells, s.label) for s in only] == [(80, expected, 'fixed-80')]


@pytest.mark.parametrize('extra', [0, 2, 3, 60, 201, 202, 203, 450])
def test_the_synthetic_workspace_has_the_sampled_path_length(tmp_path, extra):
    cells = len(cr.shown_path(tmp_path / 'place' / 'w')) + extra
    folder = cr.synthetic_workspace(tmp_path / 'place', cells)
    assert folder.is_dir() and len(cr.shown_path(folder)) == cells


def test_a_path_shorter_than_the_place_itself_takes_the_shortest(tmp_path):
    folder = cr.synthetic_workspace(tmp_path / 'place', 4)
    assert folder == tmp_path / 'place' / 'w' and folder.is_dir()


def screen_177(width, path_rows):
    rule = '─' * width
    return '\n'.join(['', rule, '› Ask Codex to do anything', rule, '  rehearsal-local high · /tmp/w/', *path_rows,
                      '  ← for agents · ? for shortcuts'])


def test_a_framed_composer_reads_as_framed_structure_with_its_wrapped_footer():
    screen = NATIVE.screen_at_width(screen_177(80, ['  ' + 'p' * 60]), 80)
    structure = cr.screen_structure(NATIVE, screen, 80)
    assert isinstance(screen, FramedScreen)
    assert structure['kind'] == 'framed' and structure['frame_matches_width'] and structure['box'] == 'empty'
    assert structure['footer']['count'] == 1 and structure['footer']['rows'][0]['cls'] == 'indented-2'


@pytest.mark.parametrize(('text', 'label'), [
    ('Welcome to Codex\nSign in with ChatGPT', 'sign-in-screen'),
    ('Allow command?\n  1. Yes, proceed', 'account-question'),
])
def test_a_sign_in_or_an_account_question_stops_the_run_by_label(text, label):
    assert cr.stop_label(NATIVE, NATIVE.screen(text), text) == label


def test_a_resting_composer_stops_nothing():
    text = screen_177(80, [])
    assert cr.stop_label(NATIVE, NATIVE.screen_at_width(text, 80), text) is None


def test_the_private_home_asks_for_no_account_and_checks_for_no_update():
    text = cr.home_config(Path('/generated/workspace'), cr.NO_ENDPOINT)
    assert 'check_for_update_on_startup = false' in text and 'model_reasoning_effort = "high"' in text
    assert 'auth' not in text and 'key' not in text and 'openai.com' not in text


# -- the settings a person can switch on in the pane -----------------------------------------------------------------

@pytest.mark.parametrize('setting', cr.SETTINGS, ids=[setting.name for setting in cr.SETTINGS])
def test_each_setting_is_written_into_the_private_config_and_nothing_else_changes(setting):
    import tomllib
    config = tomllib.loads(cr.home_config(Path('/generated/workspace'), cr.NO_ENDPOINT, setting))
    assert config['check_for_update_on_startup'] is False and 'auth' not in str(config)
    for key, value in setting.top:
        assert config[key] == tomllib.loads(f'x = {value}')['x']
    for key, value in setting.tui:
        assert config['tui'][key] == tomllib.loads(f'x = {value}')['x']
    if not setting.top or all(key != 'model_reasoning_effort' for key, _ in setting.top):
        assert config['model_reasoning_effort'] == 'high'


def test_the_samples_carry_the_fleet_s_height():
    ship = generated_ship(Path('/generated'), [Path('/generated/w')])
    samples = cr.geometry(ship, widths=[(319, 78)])
    assert [(s.width, s.height, s.label) for s in samples] == [(319, 78, 'narrowest'), (80, 78, 'fixed-80')]
    assert cr.geometry(ship, widths=[])[0].height == 78


def test_settings_that_need_what_a_start_cannot_give_name_it():
    needs = {setting.name: setting.prerequisite for setting in cr.SETTINGS if setting.prerequisite}
    assert set(needs) == {'theme', 'title'} and 'fast' in cr.SETTING_NOTES
    assert set(cr.SETTING_OBSERVATIONS) == {f'setting:{s.name}' for s in cr.SETTINGS if s.name != 'default'}


def test_a_setting_s_value_is_its_screen_per_sample_and_is_compared_by_evidence():
    def read(kind, rows):
        return dict(verdict='passed', setting='statusline-long', sample=dict(label='fixed-80'),
                    screen=dict(kind=kind, box='empty', footer=dict(status=70, count=rows, rows=[dict(cls='indented-2')] * rows)))
    def default(kind):
        return dict(read(kind, 1), setting='default')
    new = cr.observations(dict(startup=[default('framed'), read('framed', 2)]))['setting:statusline-long']
    old = cr.observations(dict(startup=[default('plain'), read('plain', 1)]))['setting:statusline-long']
    assert new == {'fixed-80': dict(kind='framed', box='empty', status_read=True, rows=2, classes=['indented-2'] * 2),
                   'effective': True}
    assert old['effective'] is False, 'the same screen as the default: the setting is not seen to take effect'
    assert rr.compare({'candidate': {'s': new}, 'baseline': {'s': old}}, ['s'])['s']['label'] == 'differs'
    assert cr.observations(dict(startup=[]))['setting:pet'] is None


def test_a_start_without_an_account_types_nothing(tmp_path, monkeypatch):
    """No turn is ever sent in a start without an account: nothing is pasted and no key is pressed."""
    from types import SimpleNamespace as NS
    calls = []
    pane = NS(id='%1', dead=False)
    frame = '\n'.join(['', '─' * 80, '› Ask Codex to do anything', '─' * 80, '  rehearsal-local high · /tmp/w',
                       '  ← for agents · ? for shortcuts'])

    class Fake:
        socket = str(tmp_path / 'socket')
        def new_session(self, *a, **k): calls.append('session')
        def new_window(self, *a, **k): calls.append('window'); return pane
        def read_pane(self, *a, **k): return pane, frame
        def server_pid(self): return __import__("os").getpid()
        def close(self): return True
        def paste(self, *a, **k): calls.append('paste')
        def keys(self, *a, **k): calls.append('keys')
        def run(self, *a, **k): calls.append(('run',) + a); return ''
    (tmp_path / 'bundle' / 'bin').mkdir(parents=True)
    (tmp_path / 'bundle' / 'bin' / 'codex').write_text('generated')
    bundle = NS(pin=NS(path=tmp_path / 'bundle' / 'bin' / 'codex'), digest='d' * 64)
    place = tmp_path / 'place'
    place.mkdir()
    reading = cr.startup(bundle, cr.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[],
                         servers=SimpleNamespace(started=lambda socket, pid: None),
                         tmux_factory=lambda *a, **k: Fake(), which=lambda name: '/usr/bin/bwrap', patience=1)
    assert reading['verdict'] == 'passed' and 'paste' not in calls and 'keys' not in calls
    assert cr.NO_ENDPOINT in (place / 'home' / 'config.toml').read_text() and not hasattr(cr, 'local_endpoint')

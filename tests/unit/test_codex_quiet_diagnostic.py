"""The fixed quiet and tool cases keep every sub-condition of the ship's own idle verdict, on generated input."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.harness import codex, codex_cases
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import Screen, ToolCall

from . import test_codex_background_177 as frames
from . import test_codex_completed_items_ordinary as shape

NATIVE = CodexHarness()


def lines(text):
    return [line.rstrip() for line in text.rstrip().split('\n')]


@pytest.mark.parametrize(('text', 'label'), [
    (frames.framed(''), 'passed'),  # the measured rest form (attempt 4's measurement read this)
    (frames.framed(frames.ONE), 'passed'),
    (frames.framed('', footer='  ? for shortcuts'), 'footer'),
    (frames.framed('', box='synthetic draft'), 'placeholder'),
    (frames.framed('', gap='• generated'), 'rest-gap'),
    (frames.framed('', status=('  GPT-6.2-Sol high · /w', '  a', '  b', '  c')), 'continuation'),
    (frames.framed('', transcript='• Generated (3s • esc to interrupt)'), 'activity'),
    (frames.ONE + '\n' + frames.framed(frames.ONE), 'count-location'),
    (frames.framed('  1 background terminal running · /ps for details'), 'count-form'),
    (frames.framed('• generated text'), 'rest-row'),
])
def test_the_background_reading_and_its_first_failed_step_are_one_source(text, label):
    screen = NATIVE.screen(text)
    reading, step = codex._background_177_steps(screen, lines(text))
    assert step == label and NATIVE.background(screen, '0.177.1') == reading
    assert (reading is None) == (label != 'passed')
    gate = 'box' if screen.box != '' else 'activity' if screen.working is not False else None
    assert NATIVE.background_failure(screen, '0.177.1') == (gate or label)  # background()'s own gates come first


def test_the_failure_label_names_each_gate():
    rest = NATIVE.screen(frames.framed(''))
    assert NATIVE.background_failure(rest, '0.177.3') == 'version'
    assert NATIVE.background_failure(None, '0.177.1') == 'no-screen'
    assert NATIVE.background_failure(Screen('x', box='', working=True), '0.177.1') == 'activity'
    assert NATIVE.background_failure(Screen('x', box='', working=False), '0.177.1') == 'type'
    unframed = frames.framed('').replace(frames.RULE + '\n', '', 2)
    assert NATIVE.background_failure(NATIVE.screen(unframed), '0.177.1') in ('type', 'box', 'activity')


EXEC = [shape.row('response_item', {'type': 'custom_tool_call', 'call_id': 'generated', 'status': 'completed',
                                    'name': 'exec', 'input': 'void 0'}),
        shape.row('response_item', {'type': 'custom_tool_call_output', 'call_id': 'generated',
                                    'output': [{'type': 'text', 'text': 'generated'}]})]
PENDING = [shape.row('response_item', {'type': 'function_call', 'call_id': 'generated', 'name': 'shell',
                                       'arguments': '{}'})]


def seat_for(tmp_path, rows, version='0.177.1'):
    path = shape.write(tmp_path, shape.history(*rows) if rows is not PENDING else shape.history(*rows)[:-1])
    launch = SimpleNamespace(version=version, pane='%1', pid=5, at='2030-01-01T00:00:00+00:00', harness='codex')
    trusted = tmp_path / 'trusted'
    trusted.mkdir(mode=0o700, exist_ok=True)
    return SimpleNamespace(harness=NATIVE, record=lambda: path, launched=lambda: launch, trusted=trusted,
                           session=SimpleNamespace(human=False), name='generated',
                           ship=SimpleNamespace(runtime=tmp_path))


def screens(monkeypatch, *texts):
    """The Door's captures, in order: idle.second's own, then the case's own (if the verdict lets it read)."""
    shown = [NATIVE.screen(text) if isinstance(text, str) else text for text in texts]
    taken = []

    def door(seat):
        def screen():
            taken.append(1)
            return shown[min(len(taken), len(shown)) - 1]
        return SimpleNamespace(screen=screen)

    monkeypatch.setattr('quarterdeck.door.Door', door)
    monkeypatch.setattr(codex_cases, 'Door', door)
    return taken


def run(tmp_path, monkeypatch, name, rows, *texts, version='0.177.1', tools=(ToolCall('exec', 1.0, False),),
        observed=True):
    seat = seat_for(tmp_path, rows, version)
    taken = screens(monkeypatch, *texts)
    kept = {}
    turn = SimpleNamespace(tools=list(tools))
    try:
        codex_cases._case(name, seat, None, None, None, turn, None, None,
                          observe=(lambda case, d: kept.update({case: d})) if observed else None)
        passed = True
    except codex_cases.qualification.Held:
        passed = False
    return passed, kept.get(name), len(taken)


def test_the_measured_rest_passes_quiet_with_every_condition_kept(tmp_path, monkeypatch):
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', EXEC, frames.framed(''))
    assert passed and d['first_failed'] is None and reads == 2  # second's capture and quiet's own, as before
    assert d['verdict'] == dict(state=True, hold=None, reason=None, witness='record-and-screen')
    assert d['version'] == dict(launched='0.177.1', gate='reached', measured=True, rest=True)
    assert d['record'] == dict(turn_open=False, queued=0, queue_error=False, pending='unknown')
    assert (d['record_hold'], d['left'], d['screen_path']) == ('tools-unknown', None, 'read')
    assert d['judged_screen']['result'] is True and d['own_at_rest']['result'] is True
    assert d['background'] == dict(result='rest', first_failed='passed')


@pytest.mark.parametrize(('rows', 'text', 'version', 'first', 'path', 'result', 'step'), [
    (EXEC, frames.framed(frames.ONE), '0.177.1', 'hold:tools-pending', 'read', 'terminals:1', 'passed'),
    (EXEC, frames.framed('• generated text'), '0.177.1', 'hold:tools-unknown', 'skipped:unmeasured-form', 'none',
     'rest-row'),
    # The activity row sits right above the composer: it reads working (codex._activity_above), so the screen is not at
    # rest; it held as an unmeasured form before. The hold itself is unchanged.
    (EXEC, frames.framed('', transcript='• Generated (3s • esc to interrupt)'), '0.177.1', 'hold:tools-unknown',
     'skipped:not-at-rest', 'not-read', 'activity'),
    (EXEC, frames.framed('', box='synthetic draft'), '0.177.1', 'hold:tools-unknown', 'skipped:not-at-rest',
     'not-read', 'box'),
    (EXEC, frames.framed(''), '0.177.3', 'hold:tools-unknown', 'skipped:version', 'not-read', 'not-read'),
    (PENDING, frames.framed(''), '0.177.1', 'hold:turn-open', 'not-called', 'not-read', 'not-read'),
], ids=['terminal running', 'unmeasured rest row', 'activity marker', 'composer not at rest', 'unmeasured version',
        'open turn'])
def test_each_quiet_hold_names_its_first_failure(tmp_path, monkeypatch, rows, text, version, first, path, result, step):
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', rows, text, version=version)
    assert not passed and d['first_failed'] == first and d['screen_path'] == path
    assert d['background'] == dict(result=result, first_failed=step)
    assert d['own_at_rest'] == 'not-run'  # quiet's own read is short-circuited after a held verdict, as before
    assert reads == (1 if path.startswith(('read', 'skipped:not-at-rest', 'skipped:unmeasured')) else 0)


def test_the_evidence_stays_with_the_screen_that_held(tmp_path, monkeypatch):
    """The first screen, the one idle.second judged, holds; the next would pass. The detail is the first's."""
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', EXEC,
                           frames.framed('', transcript='• Generated (3s • esc to interrupt)'), frames.framed(''))
    assert not passed and reads == 1
    # Its activity row sits right above the composer, so it reads working: not at rest (it held as an unmeasured form
    # before). The same screen holds, and the same first failure is named.
    assert d['background'] == dict(result='not-read', first_failed='activity')
    assert d['screen_path'] == 'skipped:not-at-rest' and d['first_failed'] == 'hold:tools-unknown'


def test_a_composer_not_at_rest_on_quiet_s_own_read_is_named(tmp_path, monkeypatch):
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', [], frames.framed('', box='synthetic draft'))
    assert not passed and reads == 1 and d['verdict']['hold'] is None and d['first_failed'] == 'composer-not-at-rest'
    assert d['own_at_rest']['box'] == 'text' and d['screen_path'] == 'not-called'


@pytest.mark.parametrize(('tools', 'first'), [
    ((), 'no-tools'), ((ToolCall('exec', None, False),), 'tool-untimed'), ((ToolCall('exec', 1.0, True),), 'tool-failed'),
    ((ToolCall('exec', 1.0, None),), 'tool-unmeasured'), ((ToolCall('exec', 1.0, False),), None)])
def test_the_tool_case_names_its_evidence(tmp_path, monkeypatch, tools, first):
    passed, d, _ = run(tmp_path, monkeypatch, 'tool', EXEC, frames.framed(''), tools=tools)
    assert passed is (first is None) and d['first_failed'] == first


def test_a_diagnostic_that_cannot_read_never_decides_the_case(tmp_path, monkeypatch):
    monkeypatch.setattr(NATIVE, 'background_failure', lambda *a: (_ for _ in ()).throw(OSError('generated')))
    passed, d, _ = run(tmp_path, monkeypatch, 'quiet', EXEC, frames.framed(''))
    assert passed and d['unreadable'] == 'OSError'


def test_details_hold_no_text(tmp_path, monkeypatch):
    _, d, _ = run(tmp_path, monkeypatch, 'quiet', EXEC, frames.framed('• private generated words'))
    import json
    assert 'private' not in json.dumps(d) and 'generated' not in json.dumps(d)


SCENARIOS = [
    ('quiet', EXEC, (frames.framed(''),), '0.177.1'),
    ('quiet', EXEC, (frames.framed(frames.ONE),), '0.177.1'),
    ('quiet', EXEC, (frames.framed('• generated text'),), '0.177.1'),
    ('quiet', EXEC, (frames.framed('', transcript='• Generated (3s • esc to interrupt)'), frames.framed('')), '0.177.1'),
    ('quiet', EXEC, (frames.framed(''),), '0.177.3'),
    ('quiet', PENDING, (frames.framed(''),), '0.177.1'),
    ('quiet', [], (frames.framed('', box='synthetic draft'),), '0.177.1'),
    ('tool', EXEC, (frames.framed(''),), '0.177.1'),
    ('tool', EXEC, (frames.framed(frames.ONE),), '0.177.1'),
]


@pytest.mark.parametrize(('name', 'rows', 'texts', 'version'), SCENARIOS)
def test_the_diagnostic_never_changes_the_verdict_or_the_reads(tmp_path, monkeypatch, name, rows, texts, version):
    with_observer = run(tmp_path, monkeypatch, name, rows, *texts, version=version)
    plain = run(tmp_path / 'plain', monkeypatch, name, rows, *texts, version=version, observed=False) \
        if (tmp_path / 'plain').mkdir() is None else None
    assert with_observer[0] is plain[0] and with_observer[2] == plain[2]


def test_the_production_reading_without_an_observer_is_unchanged(tmp_path, monkeypatch):
    seat = seat_for(tmp_path, EXEC)
    screens(monkeypatch, frames.framed(''))
    assert idle.reading(seat).hold is None and idle.reading(seat, observe=lambda *a, **k: None).hold is None


def test_the_launch_version_is_kept_even_where_the_gate_was_never_reached(tmp_path, monkeypatch):
    passed, d, _ = run(tmp_path, monkeypatch, 'quiet', PENDING, frames.framed(''))
    assert not passed and d['version'] == dict(launched='0.177.1', gate='skipped', measured=True, rest=True)


def test_quiet_s_own_read_distinguishes_skipped_from_no_screen(tmp_path, monkeypatch):
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', [], None)
    assert not passed and reads == 1 and d['own_at_rest'] == 'no-screen' and d['first_failed'] == 'composer-not-at-rest'
    _, held, _ = run(tmp_path / 'held', monkeypatch, 'quiet', PENDING, frames.framed('')) \
        if (tmp_path / 'held').mkdir() is None else None
    assert held['own_at_rest'] == 'not-run'


def test_an_unknown_queue_is_not_zero(tmp_path, monkeypatch):
    from dataclasses import replace as swap
    real = NATIVE.state
    monkeypatch.setattr(NATIVE, 'state', lambda record: swap(real(record), queued=None))
    _, d, _ = run(tmp_path, monkeypatch, 'quiet', EXEC, frames.framed(''))
    assert d['record']['queued'] == 'unknown'



def test_the_footer_shape_comes_from_the_screen_that_was_judged(tmp_path, monkeypatch):
    """The first capture, the one idle.second judged, has three continuation rows and holds; the next would pass."""
    held = frames.framed('', status=(frames_status := '  GPT-6.2-Sol high · /w', '  a', '  b', '  c'))
    passed, d, reads = run(tmp_path, monkeypatch, 'quiet', EXEC, held, frames.framed(''))
    assert not passed and reads == 1 and d['background']['first_failed'] == 'continuation'
    assert d['footer'] == dict(width=frames.WIDTH, status=len(frames_status), count=3,
                               rows=[dict(cls='indented-2', cells=3)] * 3)


def test_the_measured_two_rows_pass_quiet_with_their_shape_kept(tmp_path, monkeypatch):
    from . import test_codex_background_177 as measured
    text = frames.framed('', status=(measured.STATUS, measured.WRAPPED, measured.TAIL))
    passed, d, _ = run(tmp_path, monkeypatch, 'quiet', EXEC, text)
    assert passed and d['footer']['count'] == 2 and d['background'] == dict(result='rest', first_failed='passed')

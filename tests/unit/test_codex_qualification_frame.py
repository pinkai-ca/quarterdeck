"""A fixed qualification's private final frame, with synthetic display cells only."""

import json
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from quarterdeck import release_qualification as qualification
from quarterdeck.harness import codex_qualification_diagnostics as diagnostics
from quarterdeck.harness.types import Screen


def observe(monkeypatch, screen, *, width=80, height=1, phase='composer-wait', reason=None):
    reads = []

    def read():
        reads.append(True)
        if isinstance(screen, Exception):
            raise screen
        return screen

    pane = SimpleNamespace(width=width, height=height, dead=False, in_mode=False)
    door = SimpleNamespace(screen=read, captured_pane=pane, captured_text=getattr(screen, 'text', None))
    monkeypatch.setattr(diagnostics, 'Door', lambda seat: door)
    observer = diagnostics.Observation(lambda: object())
    observer.observe(phase, ())
    if reason:
        observer.reason = reason
    return observer, reads


def save(folder, observer, *, codex=True):
    qualification._save_failure(folder, 'first-failure.json', observer, 'launch', ValueError(), private_screen=codex)


def test_final_frame_is_private_and_distinct_from_structure(tmp_path, monkeypatch):
    rows = ['  Welcome to Codex  ', '', '╭─────╮', '│ 文  │', '  Example User  ',
            'person@example.invalid', '123456', 'sample-identifier', 'https://example.invalid/']
    observer, reads = observe(monkeypatch, Screen('\n'.join(rows) + '\n', None), height=len(rows))
    save(tmp_path, observer)
    save(tmp_path, observer)
    assert reads == [True]
    structural = json.loads((tmp_path / 'first-failure.json').read_bytes())
    assert structural['screen']['prompt_class'] == 'unclassified'
    assert 'text' not in structural['screen'] and 'private_screen' not in structural
    path = tmp_path / qualification._SCREEN
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    frame = json.loads(path.read_bytes())
    masked = rows[:3] + ['│ **  │', '  ******* ****  '] + ['*' * len(row) for row in rows[5:]]
    assert frame == dict(format=1, source='final-door-read', phase='composer-wait', text='\n'.join(masked) + '\n')


@pytest.mark.parametrize('screen', [None, OSError(), Screen('', ''), Screen('Wait', None, starting=True),
                                    Screen('Unknown', None, unknown='unmatched'),
                                    Screen('Choose', None, interruption=SimpleNamespace(click=None))])
def test_no_capture_for_missing_or_classified_screen(tmp_path, monkeypatch, screen):
    observer, reads = observe(monkeypatch, screen)
    save(tmp_path, observer)
    assert reads == [True] and not (tmp_path / qualification._SCREEN).exists()


@pytest.mark.parametrize('phase,reason,codex', [('delivery', None, True),
                                               ('composer-wait', 'account-answer-unproved', True),
                                               ('composer-wait', None, False)])
def test_no_other_failure_or_program_keeps_a_frame(tmp_path, monkeypatch, phase, reason, codex):
    observer, reads = observe(monkeypatch, Screen('Continue', None), phase=phase, reason=reason)
    save(tmp_path, observer, codex=codex)
    assert reads == [True] and not (tmp_path / qualification._SCREEN).exists()


@pytest.mark.parametrize('text,height', [('one row', 2), ('', 1), ('e\u0301', 1), ('x' * 81, 1),
                                         (('─' * 86 + '\n') * 128, 128)])
def test_uncertain_or_oversized_render_is_withheld_whole(tmp_path, monkeypatch, text, height):
    observer, reads = observe(monkeypatch, Screen(text, None), height=height, width=512 if height == 128 else 80)
    save(tmp_path, observer)
    assert reads == [True]
    assert json.loads((tmp_path / qualification._SCREEN).read_bytes()) == dict(
        format=1, source='final-door-read', phase='composer-wait', withheld=True)


def test_exact_input_limit(tmp_path, monkeypatch):
    text = ('x' * 511 + '\n') * 64
    assert len(text) == diagnostics._MAX_BYTES
    observer, _ = observe(monkeypatch, Screen(text, None), width=512, height=64)
    save(tmp_path, observer)
    path = tmp_path / qualification._SCREEN
    assert len(json.loads(path.read_bytes())['text']) == len(text)
    assert path.stat().st_size <= qualification._SCREEN_LIMIT


def test_escaped_output_limit_and_independent_structural_write(tmp_path, monkeypatch):
    text = ('─' * 85 + '\n') * 128
    assert len(text.encode()) == diagnostics._MAX_BYTES
    observer, reads = observe(monkeypatch, Screen(text, None), width=85, height=128)
    save(tmp_path, observer)
    assert reads == [True]
    assert json.loads((tmp_path / qualification._SCREEN).read_bytes())['withheld']
    assert json.loads((tmp_path / 'first-failure.json').read_bytes())['phase'] == 'composer-wait'


def test_interrupted_publication_finishes_once_without_another_read(tmp_path, monkeypatch):
    observer, reads = observe(monkeypatch, Screen('Continue', None))
    with monkeypatch.context() as patch:
        def stop(*args):
            raise OSError()
        patch.setattr(Path, 'rename', stop)
        save(tmp_path, observer)
    assert (tmp_path / 'first-failure.json').exists()
    path = tmp_path / qualification._SCREEN
    assert not path.exists()
    qualification._publish_screen(tmp_path)
    identity = path.stat().st_ino
    qualification._publish_screen(tmp_path)
    save(tmp_path, observer)
    assert reads == [True] and path.stat().st_ino == identity
    assert json.loads(path.read_bytes())['text'] == 'Continue'
    assert len(list(tmp_path.iterdir())) == 2

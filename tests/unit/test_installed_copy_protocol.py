"""A caller recognizes only the selected copy's literal handoff declarations."""

import ast
from pathlib import Path

import pytest

from quarterdeck import cli, copy_state


PROTOCOLS = (
    ('DEFAULT_HANDOFF', 'default-label-v1', copy_state.supports_default_annotation),
    ('DESK_REQUEST_HANDOFF', 'desk-request-v1', copy_state.supports_desk_request),
    ('TERMINAL_REPLIES_HANDOFF', 'terminal-replies-v2', copy_state.supports_terminal_replies),
    ('TENDED_ACTOR_HANDOFF', 'tended-actor-v1', copy_state.supports_tended_actor),
)


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / 'venv'
    source = root / 'lib/python3/site-packages/quarterdeck/cli.py'
    source.parent.mkdir(parents=True)
    (root / 'bin').mkdir()
    return root / 'bin/qd', source


def test_current_cli_still_declares_literals_for_older_callers():
    # The previous reader only understood direct assignments in cli.py.
    body = ast.parse(Path(cli.__file__).read_bytes()).body
    for name, value, _ in PROTOCOLS:
        literal, = [node.value for node in body if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)]
        assert isinstance(literal, ast.Constant) and literal.value == getattr(cli, name) == value


@pytest.mark.parametrize('name,value,supports', PROTOCOLS)
def test_legacy_subset_and_large_cli(installed, name, value, supports):
    qd, source = installed
    declaration = f'{name} = {value!r}\n'.encode()
    source.write_bytes(declaration)
    for other, _, check in PROTOCOLS:
        assert check(qd) is (other == name)

    # Put the declaration beyond the old read limit. Nothing here should run.
    prefix = b'raise AssertionError("imported selected CLI")\n#'
    source.write_bytes(prefix.ljust(200 * 1024 - len(declaration) - 1) + b'\n' + declaration)
    assert supports(qd)
    source.write_bytes(source.read_bytes() + declaration)
    assert not supports(qd)


def test_whole_source_budget(installed):
    qd, source = installed
    data = b'DEFAULT_HANDOFF = "default-label-v1"\n#'.ljust(1280 * 1024)
    source.write_bytes(data)
    assert copy_state.supports_default_annotation(qd)
    source.write_bytes(data + b' ')
    assert not copy_state.supports_default_annotation(qd)


DEFAULT = 'DEFAULT_HANDOFF = "default-label-v1"\n'


@pytest.mark.parametrize('text', [
    '', '# ' + DEFAULT, 'if True:\n    ' + DEFAULT, 'DEFAULT_HANDOFF = "default-label-v2"',
    'DEFAULT_HANDOFF = "default-" + "label-v1"', 'other = ' + DEFAULT,
    DEFAULT + DEFAULT, DEFAULT + 'DEFAULT_HANDOFF: str = "other"',
    DEFAULT + 'DEFAULT_HANDOFF += "-other"', DEFAULT + 'if True:\n    ' + DEFAULT,
    DEFAULT + 'from other import DEFAULT_HANDOFF', DEFAULT + 'def DEFAULT_HANDOFF(): pass',
    DEFAULT + 'match data:\n    case {**DEFAULT_HANDOFF}: pass',
    DEFAULT + 'del DEFAULT_HANDOFF', DEFAULT + 'bad syntax!',
])
def test_absent_malformed_or_ambiguous_declaration(installed, text):
    qd, source = installed
    source.write_text(text)
    assert not copy_state.supports_default_annotation(qd)


def test_missing_unreadable_or_ambiguous_source(installed, monkeypatch):
    qd, source = installed
    assert not copy_state.supports_default_annotation(qd)
    source.write_text(DEFAULT)
    with monkeypatch.context() as patch:
        def unreadable(*args, **kwargs):
            raise PermissionError

        patch.setattr(Path, 'open', unreadable)
        assert not copy_state.supports_default_annotation(qd)
    second = qd.parent.parent / 'lib64/python3/site-packages/quarterdeck/cli.py'
    second.parent.mkdir(parents=True)
    second.write_text(DEFAULT)
    assert not copy_state.supports_default_annotation(qd)

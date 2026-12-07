"""'Not found' is only for a program that is not there; one that is there but gives no version is named found.

Stand-in programs only: no provider's program, sign-in or home is reached.
"""

import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import check, harness as harnesses
from quarterdeck import ship as shipmod
from quarterdeck.harness import base
from quarterdeck.harness.base import _version_in_runtime, program_where
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.seat import Seat
from quarterdeck.tmux import Pane
from .test_check_lifetime import synthetic_ship

RAW = 'RAW-OUTPUT-NEVER-SHOWN'  # what a failing stand-in prints; the row never carries it


def stand_in(folder: Path, name: str, body: str) -> Path:
    """An executable Python stand-in at ``folder/name``."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(f'#!{sys.executable}\nimport sys\n{body}\n')
    path.chmod(0o700)
    return path


def installed_row(tmp_path, monkeypatch, version, *, program=None, pin=None) -> str:
    """The check's first row for the fake adapter, whose version reading is ``version``; nothing is launched."""
    ship = synthetic_ship(tmp_path)
    sessions = set()
    tmux = SimpleNamespace(has_session=lambda name: name in sessions, kill_session=lambda name: sessions.discard(name),
                           new_session=lambda name, **kwargs: (sessions.add(name) or name), status_line=lambda *a: None,
                           kill_session_id=lambda name: sessions.discard(name),
                           pane=lambda ident: Pane(ident, 'Synthetic', 'worker', 222, 80, 24, False, False, None))
    monkeypatch.setattr(FakeHarness, 'version', lambda self, home=None: version())
    if program is not None:
        monkeypatch.setattr(FakeHarness, 'program', program)
    if pin is not None:
        monkeypatch.setattr(shipmod, 'program_adapter', lambda ship, adapter: (
            setattr(adapter, 'program_pin', pin) or adapter))
    monkeypatch.setattr(check, 'temporary_seat', lambda *a, **k: pytest.fail('a check with no version launches nothing'))
    monkeypatch.setattr(Seat, 'down', lambda seat: 'synthetic stop')
    results = check.check(ship, 'fake', tmux)
    assert results[0].passed is False
    return results[0].detail


def test_a_found_program_with_no_version_is_named_found(tmp_path, monkeypatch):
    failing = stand_in(tmp_path / 'bin', 'failing', f"print('{RAW}'); sys.exit(3)")
    detail = installed_row(tmp_path, monkeypatch, lambda: base.program_version((str(failing), '--version')))
    assert detail.startswith('fake found, but its version could not be read: its version command exited with status 3 · provider ')
    assert 'not found' not in detail and RAW not in detail
    detail = installed_row(tmp_path / 'unrun', monkeypatch, lambda: None)
    assert detail.startswith('fake found, but its version could not be read: its version command was not run · provider ')


def test_not_found_is_only_for_a_program_that_is_not_there(tmp_path, monkeypatch):
    missing = 'qd-synthetic-program-that-is-not-installed'
    detail = installed_row(tmp_path, monkeypatch, lambda: base.program_version((missing, '--version')), program=missing)
    assert detail.startswith('fake not found on the PATH · provider ')


def test_a_pin_keeps_its_words(tmp_path, monkeypatch):
    program = stand_in(tmp_path / 'programs', 'synthetic-1.0', 'sys.exit(2)')
    detail = installed_row(tmp_path, monkeypatch, lambda: base.program_version((str(program), '--version')),
                           pin=SimpleNamespace(path=program, bundle=None))
    assert detail.startswith('fake version could not be read from the pin: its version command exited with status 2 · provider ')
    assert detail.endswith(f' · runs {program}')


# -- every program, in a fenced runtime as the nightly copy now has ------------------------------------------------


def stand_in_install(folder: Path, adapter, body: str) -> None:
    """The adapter's program as a stand-in; Muse's through its install marker, as Muse installs itself."""
    if adapter.name == 'muse':
        stand_in(folder, 'muse-bin-1.4.25-R1', body)
        (folder / '.muse-version').write_text('1.4.25-R1\n')
        (folder / 'muse').symlink_to('muse-bin-1.4.25-R1')
    else:
        stand_in(folder, adapter.program, body)


def fenced_runtime(tmp_path) -> Path:
    ship = shipmod.Ship(tmp_path / 'ship', 'synthetic', 'operator', tmp_path / 'ship', {}, {}, {})
    ship.folder.mkdir()
    shipmod.fence(ship)
    assert (ship.runtime / '.git').is_dir()
    return ship.runtime


PROGRAMS = [n for n in harnesses.NAMES if not harnesses.get(n).synthetic]


@pytest.mark.parametrize('name', PROGRAMS)
@pytest.mark.parametrize('answers', [True, False])
def test_every_program_is_found_whether_or_not_it_gives_a_version(tmp_path, monkeypatch, name, answers):
    adapter = harnesses.get(name)
    folder = tmp_path / 'stand-in-bin'
    stand_in_install(folder, adapter, "print('synthetic 1.4.25-R1')" if answers else f"print('{RAW}'); sys.exit(3)")
    monkeypatch.setenv('PATH', f'{folder}{os.pathsep}/usr/bin{os.pathsep}/bin')
    runtime = fenced_runtime(tmp_path)
    version = _version_in_runtime(adapter, runtime)
    assert version == ('1.4.25-R1' if answers else None)
    assert check.program_found(adapter, program_where(adapter))
    assert not [p for p in runtime.iterdir() if p.name.startswith('version-')], 'the private home is removed'


@pytest.mark.parametrize('name', PROGRAMS)
def test_every_program_that_is_not_there_is_not_found(tmp_path, monkeypatch, name):
    adapter = harnesses.get(name)
    empty = tmp_path / 'empty-bin'
    empty.mkdir()
    runtime = fenced_runtime(tmp_path)
    monkeypatch.setenv('PATH', str(empty))
    assert _version_in_runtime(adapter, runtime) is None
    assert not check.program_found(adapter, program_where(adapter))

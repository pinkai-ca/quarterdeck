"""The pinned Antigravity adapter on generated bundles: no real program, provider, network or sign-in.

Every generated program records its arguments and the updater variable it saw. The fake `agy` on the PATH stands for
the operator's own copy: no pinned use may ever run it, whatever the pin's state.
"""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from quarterdeck import program_bundle, ship as shipmod
from quarterdeck.harness import antigravity, antigravity_program, antigravity_release
from quarterdeck.harness.antigravity import AntigravityHarness
from quarterdeck.harness.antigravity_program import ENTRY, PinnedAntigravity
from quarterdeck.harness.capabilities import supports_program_pin, usage_runs_program, with_program_pin
from quarterdeck.ship import Pool, ProgramPin, ProgramPinError, SeatSpec

BUNDLE = 'antigravity-1.5.18-' + 'a' * 64  # the route's form: antigravity-<version>-<archive sha256>
DOC = {"status": "SUCCESS", "conversation_id": "", "num_turns": 0,
       "usage": {key: 0 for key in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens",
                                    "total_tokens")},
       "command": {"name": "usage", "data": {"groups": [{"name": "Gemini 4 Argon", "buckets": [
           {"window": "weekly", "remaining_fraction": 0.25, "reset_time": "2026-12-20T00:00:00+00:00"}]}]}}}
DECLARATION = '''[ship]
name = "generated"
code = "checkout"

[pools.google]
provider = "google"

[sessions.crew]

[seats.agy]
session = "crew"
harness = "antigravity"
pool = "google"
'''


def script(log: Path, mode: Path) -> str:
    return f'''#!{sys.executable}
import json
import os
import sys

args = sys.argv[1:]
with open({str(log)!r}, 'a') as out:
    print(json.dumps([args, os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE')]), file=out)
mode = open({str(mode)!r}).read().strip() if os.path.exists({str(mode)!r}) else 'ok'
if args == ['--version']:
    print('Antigravity 1.5.18', file=sys.stderr)
elif args[:1] == ['-p']:
    if mode == 'ok':
        print(json.dumps({DOC!r}))
    elif mode == 'text':
        print('not json')
    elif mode == 'fail':
        sys.exit(3)
    elif mode == 'error':
        print(json.dumps({{'status': 'ERROR'}}))
'''


def calls(log: Path) -> list:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


class Lab:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.tmp = tmp_path
        self.mode = tmp_path / 'mode'
        self.path_log = tmp_path / 'path-agy.jsonl'
        self.pin_log = tmp_path / 'pinned.jsonl'
        bin_dir = tmp_path / 'bin'
        bin_dir.mkdir()
        write(bin_dir / 'agy', script(self.path_log, self.mode), 0o755)
        monkeypatch.setenv('PATH', str(bin_dir), prepend=os.pathsep)
        monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE', 'false')  # every run must set it itself
        self.state = tmp_path / 'state'
        monkeypatch.setattr(antigravity, 'STATE_DIR', self.state)
        self.folder = tmp_path / 'ship'
        self.folder.mkdir()
        self.folder = self.folder.resolve()  # as ship.load names it
        self.programs = self.folder / 'runtime' / 'programs'

    def bundle(self, *, entry=ENTRY, extras=(), name=BUNDLE) -> tuple[Path, str]:
        """A generated bundle, published read-only as the route publishes it, and its program_bundle digest."""
        root = self.programs / name
        root.mkdir(mode=0o700, parents=True)
        self.programs.chmod(0o700)
        target = root / entry
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(target, script(self.pin_log, self.mode), 0o500)
        for extra in extras:
            if extra.endswith('/'):
                (root / extra).mkdir(mode=0o700)
            else:
                write(root / extra, 'generated\n', 0o400)
        digest = program_bundle.bundle_digest(root, Path(entry))
        root.chmod(0o500)
        return root, digest

    def declare(self, entry=ENTRY, digest=None, *, bundle=BUNDLE) -> shipmod.Ship:
        suffix = '' if digest is None else (f'\n[programs.antigravity]\npath = "runtime/programs/{bundle}/{entry}"\n'
                                            f'sha256 = "{digest}"\n')
        (self.folder / 'ship.toml').write_text(DECLARATION + suffix)
        return shipmod.load(self.folder)

    def pinned(self, **bundle) -> tuple[shipmod.Ship, PinnedAntigravity]:
        _, digest = self.bundle(**bundle)
        ship = self.declare(digest=digest)
        return ship, shipmod.program_adapter(ship, AntigravityHarness())

    def seat(self) -> tuple[SeatSpec, Pool, Path, Path]:
        home = self.tmp / 'home'
        home.mkdir(exist_ok=True)
        brief = self.tmp / 'brief.md'
        brief.write_text('generated brief\n')
        spec = SeatSpec('agy', 'crew', 'worker', 'antigravity', ('google',), cwd=self.tmp)
        return spec, Pool('google', 'google'), home, brief


def write(path: Path, text: str, mode: int) -> None:
    path.write_text(text)
    path.chmod(mode)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


def test_the_entry_is_the_routes_measured_single_member():
    assert ENTRY == antigravity_release.LAYOUT.entry and antigravity_release.LAYOUT.alone


def test_a_declared_bundle_pin_parses_and_every_consumer_gets_the_pinned_adapter(lab):
    ship, adapter = lab.pinned()
    pin = ship.program_pins['antigravity']
    assert pin.bundle == lab.programs / BUNDLE and pin.path == pin.bundle / ENTRY
    assert supports_program_pin(AntigravityHarness()) and usage_runs_program(AntigravityHarness())
    assert type(adapter) is PinnedAntigravity and adapter.program_pin == pin
    assert type(with_program_pin(adapter, pin)) is PinnedAntigravity
    assert adapter.selected_program() == pin.path
    assert calls(lab.path_log) == [] and calls(lab.pin_log) == []  # selecting runs nothing


def test_an_undeclared_ship_keeps_the_unpinned_adapter(lab):
    adapter = shipmod.program_adapter(lab.declare(), AntigravityHarness())
    assert type(adapter) is antigravity_program.AntigravityProgram and getattr(adapter, 'program_pin', None) is None
    assert adapter.program == 'agy' and not hasattr(adapter, 'selected_program')


@pytest.mark.parametrize('shape', ['loose file', 'deeper entry', 'other name', 'other program'])
def test_only_the_single_member_at_a_bundle_root_is_an_antigravity_pin(lab, shape):
    root = lab.programs / BUNDLE
    pin = {'loose file': ProgramPin('antigravity', lab.programs / ENTRY, 'b' * 64),
           'deeper entry': ProgramPin('antigravity', root / 'bin' / ENTRY, 'b' * 64, root),
           'other name': ProgramPin('antigravity', root / 'agy', 'b' * 64, root),
           'other program': ProgramPin('grok', root / ENTRY, 'b' * 64, root)}[shape]
    with pytest.raises(ProgramPinError, match='names antigravity at the root of its bundle'):
        PinnedAntigravity(pin)


@pytest.mark.parametrize('entry', ['bin/antigravity', 'agy'])
def test_a_declaration_of_another_entry_is_refused_when_the_adapter_is_given_it(lab, entry):
    _, digest = lab.bundle(entry=entry)
    ship = lab.declare(entry, digest)
    with pytest.raises(ProgramPinError):
        shipmod.program_adapter(ship, AntigravityHarness())


def assert_refused_everywhere(lab, adapter, reason):
    spec, pool, home, brief = lab.seat()
    with pytest.raises(ProgramPinError, match=reason):
        adapter.selected_program()
    with pytest.raises(ProgramPinError, match=reason):
        adapter.version()
    with pytest.raises(ProgramPinError, match=reason):
        adapter.launch(spec, pool, home, brief, None, None)
    assert not (home / antigravity.BEFORE).exists()  # refused before the launch noted anything
    usage = adapter.usage(pool)
    assert usage.called is False and usage.windows == () and reason_in(reason, usage.error)
    assert calls(lab.path_log) == [] and calls(lab.pin_log) == []  # neither the PATH's copy nor the pinned one ran


def reason_in(reason, error):
    import re
    return error is not None and re.search(reason, error) is not None


@pytest.mark.parametrize('extras', [('notes',), ('share/',), ('notes', 'share/')])
def test_a_bundle_made_with_extras_is_refused_though_its_digest_matches(lab, extras):
    ship, adapter = lab.pinned(extras=extras)
    assert adapter.program_pin.verified() == adapter.program_pin.path  # the digest alone would pass it
    assert_refused_everywhere(lab, adapter, 'must hold antigravity and nothing else')


def tamper(lab, kind):
    root = lab.programs / BUNDLE
    entry = root / ENTRY
    root.chmod(0o700)
    if kind == 'bytes':
        entry.chmod(0o700)
        entry.write_text(entry.read_text() + '# changed\n')
        entry.chmod(0o500)
    elif kind == 'mode':
        entry.chmod(0o400)
    elif kind == 'extra file':
        write(root / 'notes', 'added\n', 0o400)
    elif kind == 'missing':
        entry.chmod(0o700)
        entry.unlink()
    elif kind == 'link to the operator copy':
        entry.unlink()
        entry.symlink_to(lab.tmp / 'bin' / 'agy')
    if kind != 'extra file':
        root.chmod(0o500)


@pytest.mark.parametrize('kind', ['bytes', 'mode', 'extra file', 'missing', 'link to the operator copy'])
def test_a_changed_bundle_is_refused_and_never_falls_back_to_the_path(lab, kind):
    _, adapter = lab.pinned()
    tamper(lab, kind)
    assert_refused_everywhere(lab, adapter, 'Restore the declared runtime copy')


def test_the_version_probe_runs_the_verified_entry_with_the_updater_off(lab):
    _, adapter = lab.pinned()
    assert adapter.version() == '1.5.18'
    assert calls(lab.pin_log) == [[['--version'], 'true']] and calls(lab.path_log) == []


def test_the_launch_is_the_unpinned_launch_by_the_verified_path(lab):
    _, adapter = lab.pinned()
    spec, pool, home, brief = lab.seat()
    unpinned = AntigravityHarness().launch(spec, pool, home, brief, None, 'first words')
    pinned = adapter.launch(spec, pool, home, brief, None, 'first words')
    assert unpinned.argv[0] == 'agy' and pinned.argv[0] == str(adapter.program_pin.path)
    assert pinned.argv[1:] == unpinned.argv[1:]
    assert pinned.env == unpinned.env == {'AGY_CLI_DISABLE_AUTO_UPDATE': 'true'}
    resumed = adapter.launch(spec, pool, home, brief, 'generated-conversation', None)
    assert resumed.argv == (str(adapter.program_pin.path),
                            *AntigravityHarness().launch(spec, pool, home, brief, 'generated-conversation', None).argv[1:])
    assert calls(lab.path_log) == [] and calls(lab.pin_log) == []  # building a launch runs nothing


def test_a_launch_without_the_updater_off_is_refused(lab, monkeypatch):
    _, adapter = lab.pinned()
    original = AntigravityHarness.launch

    def updater_on(self, *args):
        launch = original(self, *args)
        return replace(launch, env={})

    monkeypatch.setattr(AntigravityHarness, 'launch', updater_on)
    spec, pool, home, brief = lab.seat()
    with pytest.raises(ProgramPinError, match='request updater suppression'):
        adapter.launch(spec, pool, home, brief, None, None)


def same(first, second):
    return replace(first, read_at=second.read_at) == second


@pytest.mark.parametrize('mode', ['ok', 'text', 'fail', 'error'])
def test_usage_by_the_pinned_path_reads_exactly_as_the_unpinned_command(lab, mode):
    from quarterdeck.harness import antigravity_quota
    lab.mode.write_text(mode)
    _, adapter = lab.pinned()
    pool = Pool('google', 'google')
    unpinned = antigravity_quota.fetch_usage()  # the real unpinned command, by the fake on the PATH
    pinned = adapter.usage(pool)
    assert same(pinned, unpinned)
    assert (pinned.error is None) == (mode == 'ok')
    command = [['-p', '/usage', '--output-format', 'json'], 'true']
    assert calls(lab.path_log) == [command] and calls(lab.pin_log) == [command]


@pytest.mark.parametrize('failure', [subprocess.TimeoutExpired(['generated'], 20), PermissionError()])
def test_usage_call_failures_read_exactly_as_the_unpinned_command(lab, monkeypatch, failure):
    from quarterdeck.harness import antigravity_quota
    _, adapter = lab.pinned()
    seen = []

    def refuse(argv, **kwargs):
        seen.append((argv, kwargs['env']['AGY_CLI_DISABLE_AUTO_UPDATE'], kwargs['timeout']))
        raise failure

    monkeypatch.setattr(subprocess, 'run', refuse)
    unpinned = antigravity_quota.fetch_usage()
    pinned = adapter.usage(Pool('google', 'google'))
    assert same(pinned, unpinned) and pinned.error is not None and pinned.called
    path_argv, pinned_argv = seen
    assert Path(path_argv[0][0]).name == 'agy' and pinned_argv[0][0] == str(adapter.program_pin.path)
    assert path_argv[0][1:] == pinned_argv[0][1:] and path_argv[1:] == pinned_argv[1:] == ('true', 20)


def test_a_declared_account_folder_keeps_the_unpinned_refusal_and_runs_nothing(lab):
    _, adapter = lab.pinned()
    pool = Pool('google', 'google', config_dir=lab.tmp / 'account')
    pinned, unpinned = adapter.usage(pool), AntigravityHarness().usage(pool)
    assert same(pinned, unpinned) and pinned.called is False
    assert calls(lab.path_log) == [] and calls(lab.pin_log) == []


def test_the_launch_only_module_is_outside_the_antigravity_reader_stamp():
    from quarterdeck.harness import reader_stamp
    assert 'harness/antigravity_program.py' not in reader_stamp.MODULES['antigravity']
    assert antigravity_program.__name__ not in {getattr(value, '__module__', None) for value in vars(antigravity).values()}

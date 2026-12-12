"""Exercise ship selection with declarations and stand-ins for running ships."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from quarterdeck import cli, install, presentation, raise_ship, setup, ship_inventory, ship_selection, standing
from tests.unit.test_default_ship import synthetic_copy


def declare(folder, *, name=None, kind='crew', extra=''):
    folder.mkdir(parents=True, exist_ok=True)
    lines = ['[ship]', f'kind = "{kind}"', 'code = "checkout"']
    if name is not None:
        lines.append(f'name = {json.dumps(name)}')
    (folder / 'ship.toml').write_text('\n'.join(lines) + '\n' + extra)
    return folder


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with 'quotes'"
    (root / 'ships').mkdir(parents=True)
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setattr(standing, 'checkout_dir', lambda: root)
    monkeypatch.setattr(standing, 'PROJECT_DIR', root)
    monkeypatch.delenv('QD_SHIP', raising=False)
    monkeypatch.delenv('QD_SEAT', raising=False)
    return root


def test_exact_name_wins_over_a_local_folder_and_other_environment_selectors(project, monkeypatch, capsys):
    crew = declare(project / 'ships/hull', name='enterprise')
    alternate = declare(project / 'ships/alternate')
    local = declare(Path.cwd() / 'enterprise', name='local')
    selected = []
    monkeypatch.setattr(cli, 'cmd_status', lambda args: selected.append(cli.ship_folder(args)) or 'selected')
    monkeypatch.setattr(install, 'handoff', lambda *_: None)
    monkeypatch.setenv('QD_SHIP', 'alternate')

    assert cli.main(['--ship', 'enterprise', 'status']) == 0
    assert cli.main(['status']) == 0
    monkeypatch.setenv('QD_SHIP', 'not-known')
    assert cli.main(['--ship=enterprise', 'status', '--line']) == 0
    # Names must reach the main parser even when a folder of the same spelling exists at cwd.
    assert presentation.command_folder(['--ship=enterprise', 'status', '--line']) is None
    assert presentation.command_folder(['--ship=./enterprise', 'status', '--line']) == './enterprise'

    monkeypatch.setenv('HOME', str(local.parent))
    (local.parent / 'alias').symlink_to(crew)
    for path, folder in [(str(crew), crew), ('./enterprise', local), ('~/enterprise', local),
                         ('./alias', crew), (os.path.relpath(crew), crew)]:
        assert cli.main(['--ship', path, 'status']) == 0
        assert selected[-1] == folder
    monkeypatch.chdir(local)
    assert cli.main(['--ship', '.', 'status']) == 0
    inside = local / 'child'
    inside.mkdir()
    monkeypatch.chdir(inside)
    assert cli.main(['--ship', '..', 'status']) == 0
    assert selected[:3] == [crew, alternate, crew]
    assert selected[-2:] == [local, local]
    assert not capsys.readouterr().err


def test_discovery_uses_one_project_and_only_direct_declarations(project, tmp_path, monkeypatch):
    own = declare(project / 'ships/hull', name='enterprise')
    peer = declare(project / 'ships/peer', extra='tended_by = "hull"\n')
    office = declare(project / 'office', kind='office')
    declare(project / 'ships/default', name='enterprise')
    declare(project / 'ships/peer/ships/nested', name='enterprise')
    declare(tmp_path / 'foreign/ships/other', name='enterprise')
    (project / 'ships/alias').symlink_to(own)
    empty = project / 'ships/empty'
    empty.mkdir()
    (empty / 'ship.toml').symlink_to(own / 'ship.toml')
    monkeypatch.setattr(sys, 'prefix', str(own / 'runtime/venv'))
    monkeypatch.chdir(tmp_path / 'foreign')

    assert ship_selection.by_name('enterprise') == own
    assert ship_selection.by_name('peer') == peer
    assert ship_selection.by_name('office') == office
    monkeypatch.setattr(sys, 'prefix', str(office / 'runtime/venv'))
    assert ship_selection.by_name('enterprise') == own
    monkeypatch.setattr(sys, 'prefix', str(own / 'runtime/venv'))
    declare(office, kind='crew', name='enterprise')
    assert ship_selection.by_name('enterprise') == own
    (office / 'ship.toml').unlink()
    assert ship_selection.by_name('enterprise') == own


def checkout(project):
    (project / '.git').touch()
    (project / 'pyproject.toml').touch()
    (project / 'src/quarterdeck').mkdir(parents=True)
    (project / 'src/quarterdeck/install.py').touch()


def bounded_path(root):
    """Let enclosing_checkout inspect real files, including root, but never a parent of root."""
    class ScratchPath(type(root)):
        @property
        def parents(self):
            depth = len(Path(self).relative_to(root).parts)
            return super().parents[:depth]

    return ScratchPath


def test_an_unanchored_executable_uses_the_nearest_checkout(project, monkeypatch, capsys):
    outer = project
    checkout(outer)
    scratch = outer / 'scratch'
    inner = scratch / 'project'
    crew = declare(inner / 'ships/hull', name='enterprise')
    checkout(inner)
    monkeypatch.setattr(standing, 'checkout_dir', lambda: None)
    monkeypatch.setattr(sys, 'prefix', str(scratch))
    monkeypatch.chdir(scratch)
    # Reproduce the old lookup under a fake enclosing checkout. Even this climb is bounded.
    monkeypatch.setattr(ship_inventory, 'Path', bounded_path(outer))
    assert ship_inventory.enclosing_checkout() == outer
    monkeypatch.chdir(inner / 'src')
    assert ship_inventory.enclosing_checkout() == inner  # nearer of two visible checkouts

    monkeypatch.setattr(ship_inventory, 'Path', bounded_path(scratch))
    assert ship_inventory.project_anchor() == inner
    assert ship_selection.by_name('enterprise') == crew
    monkeypatch.chdir(scratch)
    assert ship_selection.installed_ship() is None
    assert ship_inventory.project_anchor() is None
    assert cli.main(['--ship', 'enterprise', 'status']) == 2
    assert '/path/to/ship status' in capsys.readouterr().err
    standalone = declare(scratch / 'standalone', name='enterprise')
    monkeypatch.setattr(sys, 'prefix', str(standalone / 'runtime/venv'))
    assert ship_selection.by_name('enterprise') == standalone


def test_miss_uses_the_closest_known_name_and_keeps_private_arguments_out(project, capsys):
    crew = declare(project / 'ships/hull', name='enterprise')
    office = declare(project / 'office', kind='office')
    assert cli.main(['--ship', 'Enterprise', 'fresh', 'desk']) == 2
    capsys.readouterr()
    assert cli.main(['--ship', 'enterprize', 'fresh', 'desk']) == 2
    assert capsys.readouterr().err.splitlines() == [
        "qd: no ship named 'enterprize'. Known ships:",
        f"  enterprise ({crew})",
        f"  office ({office})",
        "Name one of them, for example: qd --ship enterprise fresh desk",
    ]
    assert cli.main(['--ship', 'enterprize', 'post', 'order', '--to', 'desk', 'Private draft text']) == 2
    error = capsys.readouterr().err
    assert 'qd --ship enterprise status' in error
    assert 'Private draft text' not in error


def test_ambiguity_names_the_folders_even_with_a_broken_ship_elsewhere_in_the_table(project, capsys):
    first = declare(project / 'ships/alpha', name='enterprise', extra='seats = "invalid"\n')
    second = declare(project / 'ships/omega', name='enterprise', extra='\n[pools]\nbroken = false\n')
    assert cli.main(['--ship', 'enterprise', 'status']) == 2
    assert capsys.readouterr().err.splitlines() == [
        "qd: two ships are named 'enterprise'. Name the one you mean by its folder:",
        '  ' + shlex.join(['--ship', str(first)]), '  ' + shlex.join(['--ship', str(second)]),
    ]


@pytest.mark.parametrize('bad_identity', ['invalid TOML', 'invalid name', 'oversize', 'denied ships'])
def test_partial_discovery_refuses_even_a_known_match(project, monkeypatch, capsys, bad_identity):
    crew = declare(project / 'office', kind='office')
    bad = declare(project / 'ships/unreadable') / 'ship.toml'
    if bad_identity == 'denied ships':
        bad = bad.parent.parent
        iterdir = Path.iterdir

        def list_folders(path):
            if path == bad:
                raise PermissionError(13, 'Permission denied', path)
            return iterdir(path)

        monkeypatch.setattr(Path, 'iterdir', list_folders)
        reason = 'Permission denied'
    elif bad_identity == 'oversize':
        bad.write_text('#' * (ship_inventory.TABLE_LIMIT + 1))
        reason = 'declaration unavailable'
    elif bad_identity == 'invalid name':
        bad.write_text('[ship]\nname = true\n')
        reason = 'invalid ship identity'
    else:
        bad.write_text('[ship\n')
        reason = 'invalid TOML or UTF-8'

    assert cli.main(['--ship', 'office', 'status']) == 2
    assert capsys.readouterr().err.splitlines() == [
        f"qd: cannot tell whether 'office' names one ship only: {bad} could not be read ({reason}). "
        'Name the ship by its folder:',
        '  ' + shlex.join(['--ship', str(crew)]),
    ]
    monkeypatch.setattr(cli, 'cmd_status', lambda args: str(cli.ship_folder(args)))
    assert cli.main(['--ship', str(crew), 'status']) == 0
    assert capsys.readouterr().out == str(crew) + '\n'


def test_name_is_pinned_once_in_argv_before_exec_to_an_older_copy(project, tmp_path):
    crew = declare(project / 'ships/hull', name='enterprise')
    qd = synthetic_copy(crew, capable=False)
    qd.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                  "print(json.dumps([sys.argv[1:], os.environ.get('QD_SHIP')]))\n")
    caller = f'''
import sys
from pathlib import Path
sys.path.insert(0, {str(Path(cli.__file__).parents[1])!r})
from quarterdeck import cli, ship_selection, standing
standing.checkout_dir = lambda: Path({str(project)!r})
discover = ship_selection._discover
def discover_once():
    ship_selection._discover = lambda: sys.exit('selection ran twice before handoff')
    return discover()
ship_selection._discover = discover_once
raise SystemExit(cli.main())
'''
    cases = [
        (['--ship=enterprise', '--json', 'ledger'], '/original/path', ['--json', 'ledger']),
        (['--ship', 'old', '--ship', 'enterprise', 'ledger'], '/original/path', ['ledger']),
        (['ledger'], 'enterprise', ['ledger']),
    ]
    for flags, override, tail in cases:
        result = subprocess.run([sys.executable, '-c', caller, *flags], cwd=tmp_path, capture_output=True, text=True,
                                env={**os.environ, 'QD_SHIP': override}, check=True)
        assert json.loads(result.stdout) == [['--ship', str(crew), *tail], override]
        assert result.stderr == ''


def test_the_fresh_command_selects_the_desk_through_all_installed_entry_forms(project, tmp_path):
    crew = declare(project / 'ships/hull', name='enterprise')
    (crew / 'ship.toml').write_text((crew / 'ship.toml').read_text() + '''
[pools.fake]
provider = "synthetic"
[sessions.office]
human = true
[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
model = "fake-1"
''')
    declare(project / 'ships/other')
    (project / 'ships/.default').write_text('other\n')
    installed = synthetic_copy(crew, capable=True)
    body = installed.read_text().replace('Path(sys.argv[0]).with_name', 'Path(sys.argv[0]).resolve().with_name')
    body = body.replace('raise SystemExit(main())', '''import json, os
from quarterdeck import cli

def synthetic_fresh(current, seat, *, resume, **kwargs):
    assert not resume
    return json.dumps(dict(ship=current.name, folder=str(current.folder), seat=current.seat(seat).name,
                           environment=os.environ.get("QD_SHIP")))

cli.relaunch = synthetic_fresh
raise SystemExit(main())''')
    installed.write_text(body)
    long_entry = crew / 'runtime/bin/qd'
    long_entry.parent.mkdir()
    long_entry.symlink_to(installed)
    short_entry = tmp_path / '.local/bin/qd'
    short_entry.parent.mkdir(parents=True)
    short_entry.write_text(f'#!/bin/sh\n'
                           'if [ "${QD_SHIP+x}" != x ]; then\n'
                           f'    export QD_SHIP={shlex.quote(str(crew))}\n'
                           'fi\n'
                           f'exec {shlex.quote(str(installed))} "$@"\n')
    short_entry.chmod(0o755)

    foreign = tmp_path / 'foreign'
    declare(foreign / 'ships/collision', name='enterprise')
    (foreign / '.git').touch()
    (foreign / 'pyproject.toml').touch()
    (foreign / 'src/quarterdeck').mkdir(parents=True)
    (foreign / 'src/quarterdeck/install.py').touch()
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env['PATH'] = str(short_entry.parent) + os.pathsep + env['PATH']
    invocations = [
        (['qd', 'fresh', 'desk'], str(crew)),
        ([str(long_entry), '--ship', 'enterprise', 'fresh', 'desk'], None),
        ([str(long_entry), 'fresh', 'desk'], None),
    ]
    expected = dict(ship='enterprise', folder=str(crew), seat='desk')
    for command, selected in invocations:
        result = subprocess.run(command, cwd=foreign, env=env, capture_output=True, text=True, check=True)
        assert not result.stderr and json.loads(result.stdout) == {**expected, 'environment': selected}
    result = subprocess.run([str(long_entry), 'fresh', 'desk'], cwd=foreign, env={**env, 'QD_SHIP': 'enterprise'},
                            capture_output=True, text=True, check=True)
    assert not result.stderr and json.loads(result.stdout) == {**expected, 'environment': 'enterprise'}


def test_inventory_path_errors_and_project_office_example(project, monkeypatch, capsys):
    office = declare(project / 'office', kind='office')
    broken = project / 'ships/broken'
    calls = []
    monkeypatch.setattr(ship_inventory, 'collect',
                        lambda project, selected: calls.append((project, selected)) or {'selected': str(selected)})
    monkeypatch.chdir(project)
    assert cli.main(['--ship', 'office', '--json', 'ls']) == 0
    monkeypatch.setenv('QD_SHIP', 'office')
    assert cli.main(['--json', 'ls']) == 0
    assert cli.main(['--ship', str(broken), '--json', 'ls']) == 0
    assert calls == [(project, office), (project, office), (project, broken)]

    def down(args):
        return str(cli.ship_folder(args))

    monkeypatch.setattr(cli, 'cmd_down', down)
    assert cli.main(['--ship', 'office', 'down']) == 0
    assert capsys.readouterr().out.splitlines()[-1] == str(office)


def test_creation_commands_pass_on_the_existing_selection_and_keep_new_folder_paths(project, monkeypatch, capsys):
    crew = declare(project / 'ships/hull', name='enterprise')
    office = declare(project / 'office', kind='office')
    monkeypatch.setattr(setup.Operations, 'project_folder', lambda _: project)
    monkeypatch.setattr(setup, 'first_step', lambda args: f'setup received {args.ship}')
    monkeypatch.setattr(raise_ship, 'run', lambda args: f'raise received {args.ship}')
    assert cli.main(['--ship', 'enterprise', 'setup']) == 0
    assert cli.main(['--ship', './new', 'setup']) == 0
    assert cli.main(['--ship', 'office', 'raise', 'default', 'another']) == 0
    assert capsys.readouterr().out.splitlines() == [f'setup received {crew}', 'setup received ./new',
                                                 f'raise received {office}']


def test_help_distinguishes_local_folders_and_selector_precedence(capsys):
    with pytest.raises(SystemExit) as status:
        cli.main(['--help'])
    assert status.value.code == 0
    assert ('the ship, by its exact name or by its folder; a bare word is a name, '
            'so write ./NAME for a folder where you stand; overrides QD_SHIP') in ' '.join(
                capsys.readouterr().out.split())

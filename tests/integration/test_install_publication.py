"""A separate reader watches real installed paths through forward sync and back."""

import importlib.util
import json
import marshal
import os
from pathlib import Path
import py_compile
import select
import subprocess
import sys

from quarterdeck import copy_state, install, seat
from quarterdeck.ship import load
from tests.integration.test_upgrade_resources import RESOURCE_ROOTS, archive, commit, git
from tests.shared_install import child_environment, command


PATH_READER = """
import json, os, select, sys
paths = sys.argv[1:]
samples, missing = 0, set()
while True:
    missing.update(path for path in paths if not os.path.isfile(path) or not os.access(path, os.X_OK))
    samples += 1
    if select.select([sys.stdin], [], [], 0)[0]:
        if not sys.stdin.readline():
            break
        print(json.dumps([samples, sorted(missing)]), flush=True)
"""


def test_installed_paths_survive_forward_and_back(tmp_path, monkeypatch):
    repo = tmp_path / 'source'
    archive('HEAD', repo, RESOURCE_ROOTS)
    git(repo, 'init', '--quiet')
    init = repo / 'src/quarterdeck/__init__.py'
    source = init.read_text()
    init.write_text(source + '\n__version__ = "0.1.101"\n')
    first = commit(repo, 'First test generation')
    init.write_text(source + '\n__version__ = "0.1.102"\n')
    second = commit(repo, 'Second test generation')

    # Spaces force pip to use its shell header instead of the short shebang.
    folder = tmp_path / 'ship with spaces' / 'atomic-install-w8'
    folder.mkdir(parents=True)
    declaration = (repo / 'ships/drydock/ship.toml').read_text()
    (folder / 'ship.toml').write_text(declaration.replace('code = "checkout"\n', '')
                                     .replace('name = "drydock"', 'name = "atomic-install-w8"'))
    ship = load(folder)
    monkeypatch.setattr(install, 'source_repo', lambda selected: repo)
    runtime = ship.runtime
    live_bin = runtime / 'venv/bin'
    environment = child_environment(tmp_path / 'child')
    assert any('installed ' + first[:7] in line for line in install.upgrade(ship, first))
    seat.prepare_program_path(ship, bin_dir=live_bin, synthetic=True)
    live_root = copy_state.root_id(live_bin.parent)
    fixed = runtime / 'bin'
    paths = sorted(path for path in (*live_bin.iterdir(), *fixed.iterdir())
                   if path.is_file() and os.access(path, os.X_OK))
    assert {live_bin / name for name in ('qd', 'qd-fakeharness', 'python', 'python3')} <= set(paths)
    assert {fixed / name for name in ('qd', 'qd-fakeharness')} <= set(paths)
    live = live_bin.parent
    relative_package = next(live.glob('lib/python*/site-packages/quarterdeck')).relative_to(live)
    samples = (relative_package / '__init__.py', relative_package / 'cli.py',
               relative_package.parent / 'pip/__init__.py')

    def stored_filename(source, optimization):
        cache = Path(importlib.util.cache_from_source(source, optimization=optimization))
        return marshal.loads(cache.read_bytes()[16:]).co_filename

    def bytecode_boundary(root):
        for relative in samples:
            for optimization in ('', 1, 2):
                assert stored_filename(root / relative, optimization) == str(live / relative)

    def boundary(commit_id, version):
        fact = copy_state.current(copy_state.read(runtime))
        assert fact['commit'] == commit_id
        assert fact['proof'] == 'good' and fact['proof_command'] == 'laws'
        assert copy_state.usable(live_bin.parent, fact) is None
        assert copy_state.root_id(live_bin.parent) == live_root
        bytecode_boundary(live)
        package, digest = install.package_origin(live_bin.parent, True)
        assert package.is_relative_to(live_bin.parent) and digest == fact['package_digest']
        for qd in (live_bin / 'qd', fixed / 'qd'):
            assert command(qd, '--version', cwd=folder, env=environment).stdout.strip() == 'qd ' + version
        for fake in (live_bin / 'qd-fakeharness', fixed / 'qd-fakeharness'):
            assert 'usage: qd-fakeharness' in command(fake, '--help', cwd=folder, env=environment).stdout
        for python in (path for path in paths if path.name.startswith('python')):
            assert command(python, '-I', '-c', 'import sys; print(sys.prefix)', cwd=folder,
                           env=environment).stdout.strip() == str(live_bin.parent)
        if (live_bin / 'pip').exists():
            assert str(live_bin.parent) in command(live_bin / 'pip', '--version', cwd=folder,
                                                   env=environment).stdout
        return fact

    incumbent = boundary(first, '0.1.101')
    with subprocess.Popen([sys.executable, '-I', '-c', PATH_READER, *map(str, paths)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment, text=True) as reader:
        events = []

        def witness(event):
            reader.stdin.write('\n')
            reader.stdin.flush()
            assert select.select([reader.stdout], [], [], 60)[0], f'path reader stalled at {event}'
            samples, missing = json.loads(reader.stdout.readline())
            assert not missing, (event, missing)
            events.append((event, samples))

        run, rename, exchange = install._run, Path.rename, install._exchange

        def watched_run(argv, doing, **kwargs):
            staged = runtime / 'venv.backup'
            if doing == 'installing archived commit':
                # Pip won't reinstall itself. Give the copied dependency a valid cache
                # with a stale filename so the compile step must overwrite it.
                copied = staged / samples[-1]
                py_compile.compile(str(copied), optimize=1, doraise=True)
                assert stored_filename(copied, 1) == str(copied)
                witness('before pip')
                result = run(argv, doing, **kwargs)
                witness('after pip')
                return result
            if doing == 'compiling archived bytecode':
                witness('before bytecode')
                result = run(argv, doing, **kwargs)
                bytecode_boundary(staged)
                bytecode_boundary(live)
                witness('after bytecode')
                return result
            return run(argv, doing, **kwargs)

        def watched_rename(source, destination):
            result = rename(source, destination)
            if source.is_relative_to(runtime) or Path(destination).is_relative_to(runtime):
                witness('rename ' + source.name)
            return result

        def watched_exchange(source, destination):
            witness('before exchange ' + destination.name)
            exchange(source, destination)
            witness('after exchange ' + destination.name)

        witness('reader ready')
        with monkeypatch.context() as patch:
            patch.setattr(install, '_run', watched_run)
            patch.setattr(Path, 'rename', watched_rename)
            patch.setattr(install, '_exchange', watched_exchange)
            assert any('installed ' + second[:7] in line for line in install.upgrade(ship, second))
            forward = boundary(second, '0.1.102')
            witness('forward complete')
            assert any('returned ' + first[:7] in line for line in install.upgrade(ship, back=True))
            restored = boundary(first, '0.1.101')
            witness('back complete')
        assert reader.poll() is None
        reader.stdin.close()
        assert reader.wait(timeout=10) == 0

    assert incumbent['instance'] == restored['instance'] != forward['instance']
    assert incumbent['package_digest'] == restored['package_digest'] != forward['package_digest']
    assert copy_state.previous(copy_state.read(runtime))['instance'] == forward['instance']
    assert [event for event, _ in events].count('after exchange bin') == 2
    rounds = dict(events)
    assert rounds['after pip'] > rounds['before pip']
    assert rounds['after bytecode'] > rounds['before bytecode']
    assert rounds['back complete'] > rounds['forward complete']
    print(f'{ship.name}: {len(paths)} executable paths, {len(events)} synchronized observations, '
          f'{rounds["forward complete"]} forward and {rounds["back complete"] - rounds["forward complete"]} '
          f'rollback sweeps, zero unavailable paths, {len(samples) * 3} bytecode paths per copy. '
          + ', '.join(str(path.relative_to(runtime)) for path in paths))

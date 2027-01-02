"""A ship's installed copy of the code that moved the heartbeat syncs to this code, and back.

The heartbeat moved into runtime/heartbeat/ at 11ca0ea6, which beat at runtime/service.heartbeat too, because every
installer before it waits for a new service's beat there. This code beats in the folder alone, so it is installed
only over 11ca0ea6 or later, whose installer reads the folder; an installer from before the move (8639dedc, before
the lock's move, or 35cbf5af, just before the heartbeat's) would time out at target_ready, and no ship runs one.

Real install path in a throwaway, set up in the legacy state by pre-guard code alone: enroll from a checkout of
92fde3b9, the copy before the journal generation guard, and return to 11ca0ea6 with that copy's own installer while
the ship is stopped. Then use 11ca0ea6's own `qd sync` to this tree with the service running. This code writes journal
generation 1, which 11ca0ea6 cannot read, so this code's `qd sync --back` to it is refused and changes nothing. The
return through target_ready runs on a compatible pair: the proved generation-1 predecessor 92fde3b9, in a clone that
holds its real history, synced to this tree and back. Fake programs only; no seat is raised.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quarterdeck import route_cutover, servicectl, service as servicemod
from quarterdeck.tmux import Tmux

from tests.integration.test_upgrade_resources import (RESOURCE_ROOTS, ROOT, archive, commit, declared_roots,
                                                       environment, git, install)

pytest_plugins = ("tests.shared_install",)

# The copy that moved the heartbeat into its folder, the first that beats there and reads it, and the last that also
# beats at runtime/service.heartbeat.
EARLIER = '11ca0ea6'
# The copy before the journal generation guard: it enrolls the provider route like this code, writes no floor, and
# reads journal generation 1, since it descends from f41bc4a89, the first reader of settled refusal events.
PROVED_READER = '92fde3b9aa040301fab424b88cb8b3c1c0669898'


FLOOR = 'journal-generation.json'


def replace_code(repo, ref, roots):
    """The revision's code, resources and its own ignore rules: a commit made from them tracks what that revision
    tracks, as its real commit does, and not what the revision checked out before it ignores."""
    for name in ('src', *RESOURCE_ROOTS):
        if (repo / name).exists():
            shutil.rmtree(repo / name)
    archive(ref, repo, (*roots, '.gitignore'))


def run(*argv, env, cwd, timeout=600):
    return subprocess.run([str(arg) for arg in argv], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=timeout)


@pytest.fixture(scope='session')
def earlier_install(tmp_path_factory):
    """Build only the external bootstrap command once per worker, before any ship exists."""
    from tests.shared_install import child_environment, command, fingerprint, permissions

    folder = tmp_path_factory.mktemp('earlier-install')
    source, prefix = folder / 'source', folder / 'prefix'
    archive(EARLIER, source, declared_roots(EARLIER))
    env = child_environment(folder / 'child')
    python = environment(prefix, env=env, bootstrap_pip=False)
    command(python, '-m', 'pip', 'install', '--quiet', '--no-deps', '--no-build-isolation',
            source, cwd=folder, env=env)
    assert (prefix / 'bin/qd').is_file()
    saved = fingerprint(prefix)
    permissions(prefix, False)
    try:
        yield prefix
        assert fingerprint(prefix) == saved
    finally:
        permissions(prefix, True)


@pytest.fixture
def earlier_ship(tmp_path: Path, tmux: Tmux, earlier_install):
    """A repository whose history is the earlier commit then this tree, and a ship in it whose installed copy is the
    earlier code, its service running."""
    earlier_commit = EARLIER
    repo = tmp_path / 'repo'
    archive(earlier_commit, repo, declared_roots(earlier_commit))
    git(repo, 'init', '--quiet')
    (repo / '.git/info/exclude').write_text('ships/lock-migration/\n*.egg-info/\nbuild/\ndist/\n__pycache__/\n')
    earlier = commit(repo, 'The earlier code, which beats at both places')
    replace_code(repo, PROVED_READER, declared_roots(PROVED_READER))
    enroller = commit(repo, 'The copy before the journal generation guard')
    ship = repo / 'ships/lock-migration'
    shutil.copytree(repo / 'ships/drydock', ship)
    declaration = ship / 'ship.toml'
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', ''))
    (ship / 'runtime').mkdir()

    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_TMUX_SOCKET=tmux.socket, PIP_NO_INDEX='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
               DBUS_SESSION_BUS_ADDRESS=f'unix:path={tmp_path / "absent-bus"}')
    # The earlier code, installed outside the ship, makes the ship's first copy at the earlier commit.
    from tests.shared_install import copy_environment
    seed = copy_environment(earlier_install, tmp_path / 'earlier-seed')
    first = run(seed.parent / 'qd', '--ship', ship, 'sync', earlier, env=env, cwd=repo)
    assert first.returncode == 0, (first.stdout, first.stderr)
    runtime = ship / 'runtime'
    state = runtime / 'installed.json'
    assert json.loads(state.read_text())['commit'] == earlier

    # The provider route is enrolled, and the ship returned to the earlier copy, by pre-guard code alone: no journal
    # generation floor is written on the way, as on a ship that never ran a guarded copy.
    checkout_env = {**env, 'PYTHONPATH': str(repo / 'src')}
    enrolled = run(sys.executable, '-c', 'from quarterdeck.cli import main; raise SystemExit(main())',
                   '--ship', ship, 'sync', enroller, route_cutover.ENROLL, env=checkout_env, cwd=repo)
    assert enrolled.returncode == 0, (enrolled.stdout, enrolled.stderr)
    receipt = json.loads((runtime / route_cutover.FILE).read_text())
    assert receipt['commit'] == enroller and receipt['mode'] == 'enroll'
    back = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', '--back', env=env, cwd=repo)
    assert back.returncode == 0, (back.stdout, back.stderr)
    record = json.loads(state.read_text())
    assert record['commit'] == earlier and record[route_cutover.REFERENCE] == receipt
    assert not (runtime / FLOOR).exists()
    replace_code(repo, 'HEAD', RESOURCE_ROOTS)
    target = commit(repo, 'This code, which beats in the folder alone')

    started = run(ship / 'runtime/venv/bin/python', '-c',
                  'import sys; from pathlib import Path; from quarterdeck import servicectl, ship; '
                  'print(servicectl.start(ship.load(Path(sys.argv[1])), qd=Path(sys.argv[2])))',
                  ship, ship / 'runtime/venv/bin/qd', env=env, cwd=repo, timeout=120)
    assert started.returncode == 0, (started.stdout, started.stderr)
    assert servicectl.alive(ship / 'runtime'), 'the earlier code\'s service runs: the sync must restart it'
    from tests.integration.waiting import wait_for
    assert wait_for(lambda: (ship / 'runtime/service.heartbeat').exists(), seconds=30), 'the earlier code beats there too'
    try:
        yield ship, repo, env, earlier, target
    finally:
        servicemod.stop(ship / 'runtime')


def test_the_earlier_installed_copy_syncs_to_this_code_with_its_service_running(earlier_ship):
    ship, repo, env, earlier, target = earlier_ship
    runtime = ship / 'runtime'
    done = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', target, env=env, cwd=repo)
    record = json.loads((runtime / 'installed.json').read_text())
    log = (runtime / 'log/service.out').read_text() if (runtime / 'log/service.out').exists() else ''
    logs = {str(path.relative_to(runtime)): path.read_text(errors='replace')[-1500:]
            for path in sorted(runtime.glob('log/**/*')) if path.is_file()}
    if done.returncode:
        pytest.fail('\n'.join([done.stdout, done.stderr, json.dumps(record.get('last_failure')),
                               *(f'--- {name}\n{text}' for name, text in logs.items())]), pytrace=False)
    assert record['commit'] == target and not record.get('pending'), record
    identity = servicectl.service_identity(runtime)
    assert identity is not None and identity['copy']['commit'] == target, identity
    assert 'earlier code' not in log, log[-2000:]
    # The new service beats in its folder alone: the earlier place, which the earlier service beat too, stays empty.
    import time
    pid = identity['pid']
    assert servicectl.heartbeat_path(runtime).read_text().split()[0] == str(pid)
    assert (servicectl.read_heartbeat(runtime) or (0,))[0] == pid
    first = servicectl.heartbeat_path(runtime).read_text()
    time.sleep(5)  # past two beats
    assert servicectl.heartbeat_path(runtime).read_text() != first, 'it keeps beating'
    assert not (runtime / servicectl.EARLIER_HEARTBEAT).exists(), 'no beat at runtime/service.heartbeat'
    assert servicectl.alive(runtime)
    # The earlier installer publishes no floor; this code's service published its own before it wrote.
    floor = json.loads((runtime / FLOOR).read_text())
    assert floor['floor'] == 1 and [entry['by'] for entry in floor['entries']] == ['writer'], floor


OLD_JAIL_PROBE = r"""
import json, sys
from pathlib import Path
from quarterdeck import servicectl
runtime = Path(sys.argv[1])
beat = servicectl.read_heartbeat(runtime)
print(json.dumps(dict(path=str(servicectl.heartbeat_path(runtime).relative_to(runtime)), pid=beat and beat[0],
                      locked=servicectl.locked(runtime))))
"""


def test_this_codes_sync_back_to_a_copy_that_cannot_read_its_journals_is_refused(earlier_ship):
    """The real installed binary of this code refuses the return to 11ca0ea6, which is not proved to read journal
    generation 1 (it predates f41bc4a89, and this history holds neither): the generation and the reason are named, and
    the selection, the floor and the running service stay as they were."""
    ship, repo, env, earlier, target = earlier_ship
    runtime = ship / 'runtime'
    forward = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', target, env=env, cwd=repo)
    assert forward.returncode == 0, (forward.stdout, forward.stderr)
    record, floor = (runtime / 'installed.json').read_bytes(), json.loads((runtime / FLOOR).read_text())
    pid = servicectl.service_identity(runtime)['pid']
    back = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', '--back', env=env, cwd=repo)
    assert back.returncode == 2, (back.stdout, back.stderr)
    assert ('refused before any copy change: this runtime needs a copy that reads journal generation 1 '
            f'(settled refusal events) and enforces it; target {earlier[:12]} support unproved: ') in back.stderr
    assert (runtime / 'installed.json').read_bytes() == record
    after = json.loads((runtime / FLOOR).read_text())
    assert (after['floor'], after['entries']) == (floor['floor'], floor['entries']) == (1, floor['entries'])
    identity = servicectl.service_identity(runtime)
    assert identity['pid'] == pid and identity['copy']['commit'] == target and servicectl.alive(runtime)


@pytest.fixture
def proved_reader_ship(tmp_path: Path, tmux: Tmux):
    """A clone holding the real history to the proved generation-1 predecessor, then this tree, and a ship in it whose
    installed copy is that predecessor, its service running."""
    repo = tmp_path / 'repo'
    git(tmp_path, 'clone', '--quiet', '--shared', '--no-checkout', ROOT, repo)
    git(repo, '-c', 'advice.detachedHead=false', 'checkout', '--quiet', '--detach', PROVED_READER)
    (repo / '.git/info/exclude').write_text('ships/rollback/\n*.egg-info/\nbuild/\ndist/\n__pycache__/\n')
    ship = repo / 'ships/rollback'
    shutil.copytree(repo / 'ships/drydock', ship)
    declaration = ship / 'ship.toml'
    # The jail probe plans worker-1's jail beside the running service, which keeps a post view only for a jailed seat.
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', '').replace(
        'fresh = "after-order"', 'fresh = "after-order"\nsandbox = true'))
    (ship / 'runtime').mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_TMUX_SOCKET=tmux.socket, PIP_NO_INDEX='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
               DBUS_SESSION_BUS_ADDRESS=f'unix:path={tmp_path / "absent-bus"}')
    source = tmp_path / 'reader-source'
    archive(PROVED_READER, source, declared_roots(PROVED_READER))
    seed = environment(tmp_path / 'reader-seed', env=env, bootstrap_pip=False)
    install(seed, source)
    first = run(seed.parent / 'qd', '--ship', ship, 'sync', PROVED_READER, env=env, cwd=repo)
    assert first.returncode == 0, (first.stdout, first.stderr)
    replace_code(repo, 'HEAD', RESOURCE_ROOTS)
    target = commit(repo, 'This code, which writes journal generation 1')
    started = run(ship / 'runtime/venv/bin/python', '-c',
                  'import sys; from pathlib import Path; from quarterdeck import servicectl, ship; '
                  'print(servicectl.start(ship.load(Path(sys.argv[1])), qd=Path(sys.argv[2])))',
                  ship, ship / 'runtime/venv/bin/qd', env=env, cwd=repo, timeout=120)
    assert started.returncode == 0, (started.stdout, started.stderr)
    try:
        yield ship, repo, env, PROVED_READER, target
    finally:
        servicemod.stop(ship / 'runtime')


def test_this_codes_sync_back_to_the_proved_reader_reaches_its_service_and_its_jail_sees_it(proved_reader_ship):
    """This code's installer syncs back at floor 1 to the proved generation-1 predecessor through target_ready,
    confirming its service by the folder's beat; that service beats in the folder, this code reads it, and a jail of
    that code sees it."""
    from tests.integration.test_sandbox import namespaces_allowed
    from tests.integration.waiting import wait_for

    ship, repo, env, earlier, target = proved_reader_ship
    runtime = ship / 'runtime'
    forward = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', target, env=env, cwd=repo)
    assert forward.returncode == 0, (forward.stdout, forward.stderr)
    assert json.loads((runtime / FLOOR).read_text())['floor'] == 1
    back = run(runtime / 'venv/bin/qd', '--ship', ship, 'sync', '--back', env=env, cwd=repo)
    assert back.returncode == 0, (back.stdout, back.stderr)
    assert json.loads((runtime / 'installed.json').read_text())['commit'] == earlier
    assert json.loads((runtime / FLOOR).read_text())['floor'] == 1
    identity = servicectl.service_identity(runtime)
    assert identity is not None and identity['copy']['commit'] == earlier, identity
    pid = identity['pid']
    folder = servicectl.heartbeat_path(runtime)
    assert wait_for(lambda: (servicectl.read_heartbeat(runtime) or (0,))[0] == pid
                    and servicectl.read_heartbeat(runtime)[1] < 5, seconds=30), \
        (servicectl.read_heartbeat(runtime), folder.read_text() if folder.exists() else None)
    assert servicectl.locked(runtime) and not servicectl.stale(runtime)
    if not namespaces_allowed():
        pytest.skip('bubblewrap cannot make a namespace here')  # the reading above stands; the jail needs bwrap
    # A jail of the restored code, launched by that code, reads the service's beat in the folder.
    jailed = run(runtime / 'venv/bin/python', '-c', '''
import subprocess, sys
from pathlib import Path
from quarterdeck import sandbox, ship as shipmod
ship = shipmod.load(Path(sys.argv[1]))
shipmod.fence(ship)
own = ship.runtime / 'seats' / 'worker-1'
(own / 'home').mkdir(parents=True, exist_ok=True)
work = Path(sys.argv[2])
work.mkdir(exist_ok=True)
python = sys.executable
jail = sandbox.plan(ship, 'worker-1', own, own / 'home', work, python, '/usr/bin:/bin', home=Path.home())
done = subprocess.run(sandbox.command(jail, [python, '-I', '-c', sys.argv[3], str(ship.runtime)]),
                      capture_output=True, text=True, timeout=60)
print(done.stdout.strip().splitlines()[-1] if done.returncode == 0 else 'failed ' + done.stderr[-1500:])
''', ship, ship.parent.parent.parent / 'jail-work', OLD_JAIL_PROBE, env=env, cwd=repo, timeout=120)
    assert jailed.returncode == 0, (jailed.stdout, jailed.stderr)
    seen = json.loads(jailed.stdout.strip().splitlines()[-1])
    assert seen == dict(path='heartbeat/service.heartbeat', pid=pid, locked=True), seen

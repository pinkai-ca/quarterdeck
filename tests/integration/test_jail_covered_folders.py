"""The smallest mend of the jail: /var, /media and /srv empty inside, an IPC space of its own, only a checkout's code and
standing orders shown, the socket covers agreeing with what is hidden, and a jailed qd post still filed.

Real bubblewrap, stand-ins only: a Python probe is the jailed program, on made-up folders and files. Each test starts
only its own bwrap, and removes only what it made: a folder in /var/tmp, a System V segment, a socket.
"""

from __future__ import annotations

import ctypes
import json
import os
import pwd
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from quarterdeck import sandbox, seat as seatmod, ship as shipmod, standing

from .test_sandbox import namespaces_allowed

pytestmark = pytest.mark.skipif(not namespaces_allowed(), reason="bubblewrap is not installed, or cannot make a namespace here (inside a jail)")

HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
VAR_TMP = Path('/var/tmp')


def own_seat(ship):
    own = ship.runtime / 'seats' / 'worker-1'
    (own / 'home').mkdir(parents=True, exist_ok=True)
    return own


def jail_for(drydock: Path, tmp_path: Path, *extra_path: str, workspace: Path | None = None):
    ship = shipmod.load(drydock)
    shipmod.fence(ship)
    own = own_seat(ship)
    workspace = tmp_path / 'work' if workspace is None else workspace
    workspace.mkdir(parents=True, exist_ok=True)
    path = os.pathsep.join([*extra_path, str(Path(sys.executable).parent), '/usr/bin', '/bin'])
    return ship, sandbox.plan(ship, 'worker-1', own, own / 'home', workspace, sys.executable, path, home=HOME), path


def run(jail, argv, path):
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env['PATH'] = path
    return subprocess.run(sandbox.command(jail, argv), env=env, capture_output=True, text=True, timeout=60)


def probe(jail, code, *args, path):
    done = run(jail, [sys.executable, '-I', '-c', code, *args], path)
    assert done.returncode == 0, 'PROBE-FAILED'
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture
def made_in_var_tmp():
    """Made-up folders in /var/tmp, this test's own, removed by exact name."""
    if not os.access(VAR_TMP, os.W_OK | os.X_OK):
        pytest.skip('no writable /var/tmp here')
    made = []

    def make(prefix='qd-jail-'):
        folder = Path(tempfile.mkdtemp(prefix=prefix, dir=VAR_TMP))
        made.append(folder)
        return folder
    yield make
    for folder in made:
        shutil.rmtree(folder, ignore_errors=True)


SEEN = r"""
import json, os, sys
def listing(folder):
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else None
print(json.dumps(dict(var=listing('/var'), media=listing('/media'), srv=listing('/srv'),
                      var_run=os.path.realpath('/var/run'), resolver=os.path.exists('/etc/resolv.conf'),
                      marked=os.path.exists(sys.argv[1]), log=os.path.exists('/var/log'),
                      crash=os.path.exists('/var/crash'), var_tmp=os.path.exists('/var/tmp'))))
"""


def test_var_media_and_srv_are_empty_inside_and_var_run_still_leads_to_run(drydock, tmp_path, made_in_var_tmp):
    marked = made_in_var_tmp() / f'synthetic-{secrets.token_hex(8)}'
    marked.write_text('made-up')
    _, jail, path = jail_for(drydock, tmp_path)
    seen = probe(jail, SEEN, str(marked), path=path)
    links = sorted(name for name in sandbox.COVERED_LINKS if (Path('/var') / name).is_symlink())
    assert seen['var'] == links, 'VAR-SHOWN'
    assert not seen['marked'] and not seen['log'] and not seen['crash'] and not seen['var_tmp'], 'VAR-SHOWN'
    for name in ('media', 'srv'):
        if Path('/' + name).is_dir() and not Path('/' + name).is_symlink():
            assert seen[name] == [], 'COVERED-SHOWN'
    assert seen['var_run'] == os.path.realpath('/var/run'), 'VAR-RUN-LOST'
    assert seen['resolver'] == os.path.exists('/etc/resolv.conf'), 'RESOLVER-LOST'


def test_a_folder_a_seat_needs_under_var_is_bound_back_exactly(drydock, tmp_path, made_in_var_tmp):
    needed, sibling = made_in_var_tmp(), made_in_var_tmp()
    (needed / 'bin').mkdir()
    tool = needed / 'bin' / 'synthetic-tool'
    tool.write_text('#!/bin/sh\necho reached\n')
    tool.chmod(0o755)
    (sibling / 'marked').write_text('made-up')
    _, jail, path = jail_for(drydock, tmp_path, str(needed / 'bin'))
    code = r"""
import json, os, subprocess, sys
print(json.dumps(dict(var_tmp=sorted(os.listdir('/var/tmp')), sibling=os.path.exists(sys.argv[2]),
                      tool=subprocess.run([sys.argv[1]], capture_output=True, text=True).stdout.strip())))
"""
    seen = probe(jail, code, str(tool), str(sibling / 'marked'), path=path)
    assert seen['var_tmp'] == [needed.name], 'WIDER-THAN-NEEDED'
    assert not seen['sibling'], 'WIDER-THAN-NEEDED'
    assert seen['tool'] == 'reached', 'NEEDED-FOLDER-LOST'


SHM = r"""
import ctypes, json, sys
libc = ctypes.CDLL(None, use_errno=True)
print(json.dumps(dict(found=libc.shmget(int(sys.argv[1]), 0, 0) >= 0)))
"""


def test_the_jail_has_an_ipc_space_of_its_own(drydock, tmp_path):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.shmctl.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
    key = secrets.randbelow(2 ** 30) + 1
    made = libc.shmget(key, 4096, 0o1000 | 0o2000 | 0o600)  # IPC_CREAT | IPC_EXCL, this user's alone
    if made < 0:
        pytest.skip('no System V shared memory segment could be made here')
    try:
        outside = subprocess.run([sys.executable, '-I', '-c', SHM, str(key)], capture_output=True, text=True,
                                 timeout=60)
        assert json.loads(outside.stdout)['found'], 'PROBE-BLIND'  # the probe does see a segment where one is
        _, jail, path = jail_for(drydock, tmp_path)
        seen = probe(jail, SHM, str(key), path=path)
        assert not seen['found'], 'IPC-SHARED'
    finally:
        libc.shmctl(made, 0, None)  # IPC_RMID: only the segment this test made


LISTING = r"""
import json, os, sys
print(json.dumps(dict(listed=sorted(os.listdir(sys.argv[1])) if os.path.isdir(sys.argv[1]) else None,
                      hidden=[os.path.exists(path) for path in sys.argv[2:]])))
"""


def test_a_made_up_checkout_shows_only_its_standing_orders_and_never_its_work(drydock, tmp_path, monkeypatch):
    root = tmp_path / 'checkout'
    for folder in ('standing-orders', 'src', 'work', '.git', 'tools'):
        (root / folder).mkdir(parents=True)
    (root / 'work' / 'marked').write_text('made-up')
    (root / '.git' / 'marked').write_text('made-up')
    monkeypatch.setattr(standing, 'checkout_dir', lambda: root)
    found = sandbox._resolved(('qd',), str(root / 'tools'), HOME)
    resolved = {Path(os.path.realpath(folder)) for folder in found}
    assert root.resolve() / 'standing-orders' in resolved, 'STANDING-ORDERS-LOST'
    assert not resolved & {root.resolve(), root.resolve() / 'work', root.resolve() / 'tools'}, 'CHECKOUT-SHOWN'
    _, jail, path = jail_for(drydock, tmp_path, str(root / 'tools'))
    seen = probe(jail, LISTING, str(root), str(root / 'work' / 'marked'), str(root / '.git' / 'marked'), path=path)
    assert seen['listed'] == ['standing-orders'], 'CHECKOUT-SHOWN'
    assert seen['hidden'] == [False, False], 'CHECKOUT-SHOWN'


def test_the_running_checkout_shows_only_its_code_and_standing_orders(drydock, tmp_path):
    shown = sandbox.checkout_shown()
    if shown is None:
        pytest.skip('this code runs from an installed copy, which is shown as before')
    root, kept = shown
    _, jail, path = jail_for(drydock, tmp_path)
    seen = probe(jail, LISTING, str(root), str(root / 'tests'), str(root / '.git'), path=path)
    assert set(seen['listed']) <= {folder.name for folder in kept if folder.parent == root}, 'CHECKOUT-SHOWN'
    assert 'standing-orders' in seen['listed'], 'STANDING-ORDERS-LOST'
    assert seen['hidden'] == [False, False], 'CHECKOUT-SHOWN'


def test_a_socket_under_a_covered_folder_counts_as_hidden(drydock, tmp_path, monkeypatch, made_in_var_tmp):
    covered = made_in_var_tmp('qdc-')
    monkeypatch.setattr(sandbox, 'COVERED', (covered,))
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(covered / 's'))
    server.listen(1)
    try:
        _, jail, path = jail_for(drydock, tmp_path)
        masked = sandbox.sockets_masked(jail)
        assert str(covered / 's') not in masked, 'COVER-DISAGREES'
        assert not any(Path(shown).is_relative_to(covered) for shown in sandbox.shown(jail)), 'COVER-DISAGREES'
        seen = probe(jail, LISTING, str(covered), str(covered / 's'), path=path)
        assert seen['listed'] == [] and seen['hidden'] == [False], 'COVER-DISAGREES'
    finally:
        server.close()


@pytest.mark.parametrize('copy', ['checkout', 'installed'])
def test_a_jailed_qd_post_is_still_filed(drydock, tmp_path, monkeypatch, copy):
    if copy == 'installed':
        monkeypatch.setattr(sandbox, 'checkout_shown', lambda: None)  # the installed copy's own branch, as before
    ship, jail, _ = jail_for(drydock, tmp_path)
    path = seatmod.prepare_program_path(ship)
    done = run(jail, [str(ship.runtime / 'bin' / 'qd'), 'post', 'order', '--to', 'captain', 'Synthetic jailed post'],
               path)
    assert done.returncode == 0, 'POST-REFUSED'
    drops = list((ship.runtime / 'post' / 'drop' / 'worker-1').glob('*.json'))
    assert len(drops) == 1, 'POST-NOT-SAVED'


def made_up_checkout(root: Path) -> Path:
    for folder in ('standing-orders', 'src', 'work/hands/x', 'work/hands/y', 'work/queue', '.git'):
        (root / folder).mkdir(parents=True)
    for marked in ('.git/marked', 'work/queue/marked', 'work/hands/y/marked'):
        (root / marked).write_text('made-up')
    return root


WORKS = r"""
import json, os, sys
root, workspace = sys.argv[1], sys.argv[2]
def readable(path):
    try:
        return open(path).read() == 'made-up'
    except OSError:
        return False
written = True
try:
    open(os.path.join(workspace, 'written'), 'w').write('ok')
except OSError:
    written = False
print(json.dumps(dict(read=readable(os.path.join(root, '.git', 'marked')), written=written,
                      siblings=[readable(os.path.join(root, part)) for part in sys.argv[3:]])))
"""


@pytest.mark.parametrize('where', ['the checkout', 'a folder holding it'])
def test_a_workspace_that_is_the_checkout_or_holds_it_is_shown_as_it_is(drydock, tmp_path, monkeypatch, where):
    root = made_up_checkout(tmp_path / 'holder' / 'checkout')
    monkeypatch.setattr(standing, 'checkout_dir', lambda: root)
    workspace = root if where == 'the checkout' else root.parent
    _, jail, path = jail_for(drydock, tmp_path, workspace=workspace)
    seen = probe(jail, WORKS, str(root), str(workspace), path=path)
    assert seen['read'] and seen['written'], 'WORKSPACE-LOST'
    assert (workspace / 'written').read_text() == 'ok', 'WORKSPACE-LOST'


def test_a_hands_own_folder_inside_the_checkout_is_writable_and_the_rest_hidden(drydock, tmp_path, monkeypatch):
    root = made_up_checkout(tmp_path / 'checkout')
    monkeypatch.setattr(standing, 'checkout_dir', lambda: root)
    workspace = root / 'work' / 'hands' / 'x'
    _, jail, path = jail_for(drydock, tmp_path, workspace=workspace)
    seen = probe(jail, WORKS, str(root), str(workspace), 'work/hands/y/marked', 'work/queue/marked', path=path)
    assert seen['written'] and (workspace / 'written').read_text() == 'ok', 'HAND-FOLDER-LOST'
    assert not seen['read'] and seen['siblings'] == [False, False], 'CHECKOUT-SHOWN'

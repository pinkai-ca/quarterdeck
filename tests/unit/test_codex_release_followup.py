"""How the ship keeps and verifies Codex releases. Published release folders are read-only (0500), and the check
before each launch takes 0500 or 0700 folders and nothing else. A read-only tree is removed only by making each
folder writable first. cosign verifies with no network at all, and without its frame it does not start. The spent
one-use authorization is gone, and its tag stays refused. An OS error's words reach the hold sanitized.
Generated files and a generated cosign only: no real release, key or network is used.
"""

import os
from pathlib import Path
import shutil
import socket
import tempfile
import stat
import subprocess
from datetime import datetime
from types import SimpleNamespace

import pytest

from quarterdeck import program_bundle
from quarterdeck.harness import codex_release as codex, codex_signature as signing
from quarterdeck.ship import ProgramPin, ProgramPinError
from .test_codex_release import (FRAMES, OFFLINE_FRAME, programs, stand_in_verifier, verify,  # noqa: F401
                                 with_system)

ENTRY = Path('bin/codex')


def bundle_tree(tmp_path, folders=0o700, top=None):
    """A generated bundle below an owned runtime/programs: bin/codex 0500 and a data file 0400."""
    programs_folder = tmp_path / 'runtime' / 'programs'
    programs_folder.mkdir(parents=True, mode=0o700)
    root = programs_folder / 'codex-generated'
    (root / 'bin').mkdir(parents=True, mode=0o700)
    (root / 'bin' / 'codex').write_text('#!/bin/sh\nexit 0\n')
    (root / 'bin' / 'codex').chmod(0o500)
    (root / 'data.txt').write_text('generated')
    (root / 'data.txt').chmod(0o400)
    (root / 'bin').chmod(folders)
    root.chmod(top if top is not None else folders)
    return root


def writable(tree):
    """Every folder made writable before it is listed, so one with no read bit is opened up too."""
    os.chmod(tree, 0o700, follow_symlinks=False)
    for entry in os.scandir(tree):
        if entry.is_dir(follow_symlinks=False):
            writable(entry.path)


@pytest.fixture(autouse=True)
def cleanup(tmp_path):
    yield
    writable(tmp_path)  # a read-only tree is made writable for the test's own cleanup


# ---- item 1: read-only release folders --------------------------------------------------------------------------

@pytest.mark.parametrize('mode', [0o500, 0o700], ids=['read-only', 'writable'])
def test_a_bundle_with_0500_or_0700_folders_passes_the_check_before_launch_with_the_same_digest(tmp_path, mode):
    root = bundle_tree(tmp_path, folders=0o700)
    digest = program_bundle.bundle_digest(root, ENTRY)
    (root / 'bin').chmod(mode)
    root.chmod(mode)
    pin = ProgramPin('codex', root / ENTRY, digest, root)
    pin.check_entry()
    assert pin.verified() == root / ENTRY and program_bundle.bundle_digest(root, ENTRY) == digest


@pytest.mark.parametrize('mode', [0o750, 0o550, 0o300, 0o705], ids=['group read', 'group read-only', 'no read',
                                                                     'other bits'])
def test_any_other_folder_mode_is_refused_as_before(tmp_path, mode):
    root = bundle_tree(tmp_path, folders=0o700)
    digest = program_bundle.bundle_digest(root, ENTRY)
    (root / 'bin').chmod(mode)
    pin = ProgramPin('codex', root / ENTRY, digest, root)
    with pytest.raises(ProgramPinError, match='mode 0500 or 0700' if mode & 0o400 else 'cannot read'):
        pin.verified()  # a folder with no read bit cannot even be listed: refused all the same
    (root / 'bin').chmod(0o700)
    root.chmod(mode)
    with pytest.raises(ProgramPinError, match='mode 0500 or 0700'):
        pin.check_entry()


def test_runtime_programs_itself_stays_exactly_0700(tmp_path):
    root = bundle_tree(tmp_path, folders=0o500)
    digest = program_bundle.bundle_digest(root, ENTRY)
    root.parent.chmod(0o500)
    pin = ProgramPin('codex', root / ENTRY, digest, root)
    with pytest.raises(ProgramPinError, match='mode 0700'):
        pin.check_entry()
    with pytest.raises(ProgramPinError):
        pin.verified()


def test_a_published_installed_release_is_read_only_and_verifies(tmp_path):
    source = tmp_path / 'source' / '0.166.0-x86_64-unknown-linux-musl'
    (source / 'bin').mkdir(parents=True)
    for name in codex.COMPANIONS:
        (source / 'bin' / name).write_text(f'#!/bin/sh\necho {name}\n')
        (source / 'bin' / name).chmod(0o755)
    runtime = tmp_path / 'runtime'
    runtime.mkdir(mode=0o700)
    found = codex.stage_installed(runtime, source)
    entry = runtime.parent / found['path']
    root = entry.parent.parent
    folders = [root, *(path for path in root.rglob('*') if path.is_dir())]
    assert {oct(stat.S_IMODE(path.stat().st_mode)) for path in folders} == {'0o500'}
    assert ProgramPin('codex', entry, found['sha256'], root).verified() == entry
    assert not (runtime / 'programs' / codex.STAGE).exists()


def test_a_read_only_tree_is_removed_one_folder_at_a_time_and_a_link_is_never_followed(tmp_path):
    root = bundle_tree(tmp_path, folders=0o700)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'kept').write_text('generated')
    (root / 'bin' / 'deep').mkdir()
    (root / 'bin' / 'deep' / 'file').write_text('generated')
    (root / 'link').symlink_to(outside)
    for folder in (root / 'bin' / 'deep', root / 'bin', root):  # published read-only, innermost first
        folder.chmod(0o500)
    with pytest.raises(PermissionError):
        os.rmdir(root / 'bin' / 'deep')  # as it stands, nothing in it can be removed
    folder = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        codex.remove_tree(folder, root.name)
    finally:
        os.close(folder)
    assert not os.path.lexists(root)
    assert (outside / 'kept').read_text() == 'generated', 'the link was removed, not followed'


# ---- item 2: cosign reaches nothing beyond its inputs -------------------------------------------------------------

REACH = {
    'an IP port': 'socket.create_connection(("127.0.0.1", int(TARGET)), timeout=5).close()',
    'a socket file': 's = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect(TARGET); s.close()',
    'an abstract socket': 's = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect("\\0" + TARGET); s.close()',
}


def reaching_verifier(programs_folder, kind, target):
    """A generated cosign that passes only if it reaches TARGET outside itself, as a fooled verifier would try."""
    import hashlib
    template = stand_in_verifier(programs_folder, programs_folder / 'unused.log')
    script = programs_folder / 'cosign-v3.1.4'
    script.unlink()
    script.write_text(f'''#!/bin/sh
if [ "$1" = version ]; then printf '{{"gitVersion":"v3.1.4"}}\\n'; exit 0; fi
exec /usr/bin/python3 -I -c 'import socket, sys
TARGET = "{target}"
try:
    {REACH[kind]}
except OSError as error:
    sys.exit(f"Error: unreachable: {{error}}")'
''')
    script.chmod(0o500)
    return signing.Verifier(script, hashlib.sha256(script.read_bytes()).hexdigest(), template.trusted_root,
                            template.trusted_root_sha256)


@pytest.fixture(params=sorted(REACH))
def served(request, tmp_path):
    """A listener outside the frame: a loopback port, a socket file (as the session bus or a tmux server is), or an
    abstract socket."""
    kind = request.param
    if kind == 'an IP port':
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        target = str(listener.getsockname()[1])
    elif kind == 'a socket file':  # a short private folder: a socket's path is bounded at 108 bytes
        folder = tempfile.mkdtemp(prefix='qd-sock-', dir='/tmp')
        request.addfinalizer(lambda: shutil.rmtree(folder, ignore_errors=True))
        listener = socket.socket(socket.AF_UNIX)
        target = os.path.join(folder, 'outside.sock')
        listener.bind(target)
    else:
        listener = socket.socket(socket.AF_UNIX)
        target = f'qd-generated-{os.getpid()}-{id(listener)}'
        listener.bind('\0' + target)
    listener.listen(4)
    with listener:
        yield kind, target


def unframed(argv, home, **options):
    return list(argv)


def framed(argv, home, **options):
    """The real frame, with only the system folders the generated shell stand-in needs added."""
    return with_system(OFFLINE_FRAME(argv, home, **options))


def test_without_the_frame_the_generated_verifier_reaches_outside(tmp_path, programs, served):
    kind, target = served
    verify(tmp_path, reaching_verifier(programs, kind, target), frame=unframed)  # the control: it can


@pytest.mark.skipif(not FRAMES, reason='cannot make a namespace here (inside a jail)')
def test_in_its_frame_a_verification_that_reaches_outside_fails(tmp_path, programs, served):
    kind, target = served
    with pytest.raises(signing.Refused, match='did not verify') as refused:
        verify(tmp_path, reaching_verifier(programs, kind, target), frame=framed)
    assert refused.value.detail.startswith('Error: unreachable')


@pytest.mark.skipif(not FRAMES, reason='cannot make a namespace here (inside a jail)')
def test_in_its_frame_the_verifier_sees_no_other_process_and_only_its_own_variables(tmp_path, programs):
    import hashlib
    template = stand_in_verifier(programs, programs / 'unused.log')
    script = programs / 'cosign-v3.1.4'
    script.unlink()
    script.write_text('''#!/bin/sh
if [ "$1" = version ]; then printf '{"gitVersion":"v3.1.4"}\\n'; exit 0; fi
exec /usr/bin/python3 -I -c 'import os, sys
seen = [name for name in os.listdir("/proc") if name.isdigit()]
names = sorted(os.environ)
sys.exit(f"Error: saw {len(seen)} processes and {names}")'
''')
    script.chmod(0o500)
    verifier = signing.Verifier(script, hashlib.sha256(script.read_bytes()).hexdigest(), template.trusted_root,
                                template.trusted_root_sha256)
    os.environ['QD_GENERATED_OUTSIDE'] = 'generated'
    try:
        with pytest.raises(signing.Refused) as refused:
            verify(tmp_path, verifier, frame=framed)
    finally:
        del os.environ['QD_GENERATED_OUTSIDE']
    detail = refused.value.detail
    processes = int(detail.split('saw ')[1].split(' ')[0])
    assert processes <= 3, 'bwrap, the shell it started and the reader: no process of the machine'
    assert 'QD_GENERATED_OUTSIDE' not in detail and 'SIGSTORE_ROOT_FILE' in detail


def test_the_frame_shows_only_its_inputs(tmp_path):
    home = tmp_path / 'scratch' / 'verifier'
    command = OFFLINE_FRAME(['/generated/cosign', 'verify-blob'], home,
                            readable=(Path('/generated/cosign'), tmp_path / 'scratch'),
                            environment={'HOME': str(home), 'LC_ALL': 'C'},
                            which=lambda name, path: '/usr/bin/bwrap')
    assert command[:2] == ['/usr/bin/bwrap', '--clearenv'] and command[-3:] == ['--', '/generated/cosign', 'verify-blob']
    for flag in ('--unshare-net', '--unshare-pid', '--unshare-ipc', '--die-with-parent', '--new-session'):
        assert flag in command
    pairs = [(command[i], command[i + 1]) for i, word in enumerate(command) if word in ('--ro-bind', '--bind')]
    assert pairs == [('--ro-bind', '/generated/cosign'), ('--ro-bind', str(tmp_path / 'scratch')),
                     ('--bind', str(home))], 'no system folder, no /run, /tmp or /home: only its inputs'
    assert command[command.index('--setenv') + 1:command.index('--setenv') + 3] == ['HOME', str(home)]


def test_no_bwrap_means_no_start(tmp_path, programs):
    log = tmp_path / 'verifier.log'
    frame = lambda argv, home, **options: OFFLINE_FRAME(argv, home, **options, which=lambda name, path: None)
    with pytest.raises(signing.Refused, match='no network-less frame'):
        verify(tmp_path, stand_in_verifier(programs, log), frame=frame)
    assert not Path(f'{log}.starts').exists(), 'the verifier never started'


# ---- item 4: the spent authorization ---------------------------------------------------------------------------

@pytest.mark.parametrize('tag', ['rust-v0.177.1', 'rust-v0.178.0', 'rust-v0.166.0', 'rust-v1.0.0'])
def test_no_spent_or_unrelated_initial_or_operator_retry_authorization_remains(tag):
    initial, = (row for row in codex.AUTHORIZED if not isinstance(row, codex.DailySecond))
    assert initial[0] == 'rust-v0.180.0' and initial[0] != tag
    ship = SimpleNamespace(tended_by=None)
    archive = '1c578cd9b729667d2efea4078ac64786063ed921bb892d462adb8a99ab157587'
    with pytest.raises(codex.Refused, match='no reviewed authorization'):
        codex.qualify_authorized(ship, tag, archive)
    before_cutoff = lambda: codex.RETRY_CUTOFF.replace(year=codex.RETRY_CUTOFF.year - 1)
    with pytest.raises(codex.Refused, match='no reviewed retry'):
        codex.qualify_reviewed_retry(ship, tag, archive, 'generated-review', clock=before_cutoff)


# ---- item 5: an OS error's words -------------------------------------------------------------------------------

def test_a_verifier_that_cannot_start_keeps_the_os_words_sanitized(tmp_path, programs):
    words = 'Aucun fichier ou dossier de ce nom éè — 文件'

    def run(argv, **options):
        raise FileNotFoundError(2, words)

    with pytest.raises(signing.Refused, match='could not run') as refused:
        verify(tmp_path, stand_in_verifier(programs, tmp_path / 'verifier.log'), run=run, frame=unframed)
    detail = refused.value.detail
    assert detail.isascii() and detail.isprintable() and '\n' not in detail
    assert detail.startswith('Aucun fichier ou dossier de ce nom') and len(detail) <= signing.DETAIL_CHARACTERS

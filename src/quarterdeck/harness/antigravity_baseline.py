"""Placing a local Antigravity baseline: dormant tools run by hand, one step at a time, on a separate order for each.

The route (antigravity_release) recognizes a local baseline, the installed bytes already in use retained as the sole
member of `runtime/programs/local-antigravity-<version>-<member SHA-256>/antigravity` and bound to an immutable
receipt; it never makes one. These tools make one, and nothing else: no qd verb, no schedule, no subprocess, no
network, and nothing of the installed file's folder but its own stat.

- place: the installed file's folder is checked to be a directory, not a link, by its own lstat and the fstat of a
  descriptor opened without following one, and never listed. The installed file, an owned regular file, is opened
  through that descriptor without following a link and without touching its access time, and its device and inode
  must be the lstat's. One stream is hashed and written by plain reads and writes alone (no link, clone, sendfile or
  copy_file_range) into a new file made O_CREAT|O_EXCL|O_NOFOLLOW, 0600, in a fresh private folder under the 0700
  runtime/programs. The new file is synced; the installed file must keep its identity (device, inode, size, mode,
  links, mtime and ctime) by path and by descriptor, and is hashed again from a second descriptor; the new file is
  read back from a new descriptor, the same inode. The three hashes must be the expected digest, which must also be
  the value the supplied evidence holds at the supplied JSON pointer, in a file whose git blob id is the one supplied:
  the person who runs it obtains both independently from the named commit (`git show <commit>:<path>` for the file and
  `git rev-parse <commit>:<path>` for its blob id), since the tool runs no git. The new file must be a new inode with
  one link and state the version exactly once, delimited. It is made 0500 and synced, the folder synced, made 0500 and
  synced, the bundle digest computed, and the folder renamed without replacing anything, then runtime/programs is
  synced. After the rename the installed file, its folder and the member are read once more, and only then is the
  placement record written, once. Any change of the installed file or of its folder refuses the placement: nothing
  is explained in advance. Before the rename that leaves nothing; after it the folder is inert without a receipt.
  A name that stands is never repaired or replaced.
- compare: one bound reading of the installed file and its folder (folder, identity and digest from the same
  descriptors, read again after), and one of the retained member, and every line recorded whether it passes or not:
  the installed folder's stat and the file's identity against the placement record, its digest, the retained
  member's digest, size, version, shape, identities and bundle digest, the evidence and the placement record itself.
  Before the declaration (stage 2, and stage 3 on the day of the declaration) also the receipt against the records it
  actually cites, the route's own describe() of the pin to be declared, and the store comparison's behaviour evidence
  (E3), counted only on the expected bytes and never on the operator's own copy. A change of identity with an equal
  hash holds. It passes only on an explanation that names the held comparison it answers and each changed field with
  its new value, and only while the fresh reading shows exactly that change; any other change needs its own decision.
  A change while a reading is made holds and is never explained. A failed comparison stands and stops this copy for
  good. No first comparison is made once the receipt stands.
- record: the proof records of the separate proof frame and of the store comparison, validated and kept as written.
  E1 and E2 count only if they ran the expected bytes at the retained member's own path, name this placement and the
  latest first comparison, which passed, ran after it and before they were recorded, and come before the receipt; a
  proof on another path or of other bytes earns nothing. E3 is behaviour evidence for the declaration, never on the
  operator's copy: not at any spelling of its path, not in its folder and not at its inode (where the path still
  exists to be read). It is a proof of these bytes only where it ran the member at its own path, bound as E1 is to
  the placement and the bytes.
- seal: the receipt, last, once: only after a passing placement, a passing latest first comparison, E1 and E2 bound
  to both, and a fresh check of the member. Its proofs are the sorted digests of those records, and of E3 where it
  ran the member at its own path. Later checks read the receipt against the very records it cites.

Records are written once each, numbered without gaps, beside the route's state in runtime/release-chain/
antigravity-local, under that folder's lock: measurements, verdicts and reasons only, never file contents. A folder
left by an interrupted placement, or one placed without its record, is removed only by a reviewed exact list, and a
placement refuses to start while either stands.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from .. import program_bundle, release_chain as chain, release_discovery as discovery
from ..post_dir import _rename_noreplace
from ..ship import ProgramPin
from . import antigravity_release as release
from .antigravity_release import Hold, require

RECORDS = 'antigravity-local'  # the release chain folder these records stand in, locked while one is written
ENTRY = release.LAYOUT.entry
PREFIX = '.antigravity-local-'  # a placement's own fresh folder under runtime/programs, until it is renamed
BLOCK = 1024 ** 2
SMALL_BYTES = 16 * 1024 ** 2  # an evidence file, an explanation or a proof record read from a file
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
SOURCE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC | os.O_NONBLOCK
MEMBER = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
KINDS = {'installed': 'installed-identity', 'source-folder': 'installed-folder'}  # what an explanation can answer
REASON = re.compile(r'[ -~]{1,200}')
BLOB = re.compile(r'[a-f0-9]{40}')
STAGES = {1: 'compare-1', 2: 'compare-2', 3: 'compare-3'}
PROOFS = ('e1', 'e2', 'e3')
NAMES = ('agy', 'antigravity')  # the names a proof may run the member under
VERDICTS = ('passed', 'failed', 'inconclusive')
PROOF_FIELDS = {'kind', 'bundle', 'placement', 'after', 'executed_path', 'executed_sha256', 'hashed_at_run', 'names',
                'operator_copy_run', 'isolation', 'verdict', 'at', 'measures'}
MOST = 64  # records of one kind for one copy
RECORD_OF = re.compile(r'^local-antigravity-[0-9.]+-[a-f0-9]{64}\.')  # a record's name, less its copy's
DRIFT = 'changed while it was read'


def _now(now=None):
    return release.stamp(now or datetime.now(UTC))


def _identity(info):
    return dict(dev=info.st_dev, ino=info.st_ino, kind=stat.S_IFMT(info.st_mode), mode=stat.S_IMODE(info.st_mode),
                uid=info.st_uid, nlink=info.st_nlink, size=info.st_size, mtime_ns=info.st_mtime_ns,
                ctime_ns=info.st_ctime_ns)


def _same(first, second):
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


FILE_KEYS = ('dev', 'ino', 'kind', 'mode', 'uid', 'nlink', 'size', 'mtime_ns', 'ctime_ns')
FOLDER_KEYS = ('dev', 'ino', 'kind', 'mode', 'uid', 'mtime_ns', 'ctime_ns')
HELD_KEYS = ('dev', 'ino', 'ctime_ns')  # a retained folder or member: anything that touches it changes one of these


def _changed(before, after, keys):
    """The named fields of AFTER (a stat or a saved dict) that differ from BEFORE, with AFTER's values."""
    one = before if isinstance(before, dict) else _identity(before)
    two = after if isinstance(after, dict) else _identity(after)
    return {key: two[key] for key in keys if one[key] != two[key]}


def explanation(data):
    """An answer to one held comparison: the digest of that comparison's record, every changed field it explains with
    its new value, by kind, and a reason. Nothing else lets a held line pass."""
    if data is None:
        return None
    require(isinstance(data, dict) and set(data) == {'answers', 'changes', 'reason'},
            'an explanation names the held comparison it answers, the changes and a reason')
    require(isinstance(data['answers'], str) and chain.DIGEST.fullmatch(data['answers']),
            'an explanation names the held comparison by its digest')
    require(isinstance(data['reason'], str) and REASON.fullmatch(data['reason']),
            'an explanation gives its reason in one line of printable ASCII')
    changes = data['changes']
    require(isinstance(changes, dict) and changes and set(changes) <= set(KINDS)
            and all(isinstance(fields_, dict) and fields_ and set(fields_) <= set(FILE_KEYS)
                    and all(type(value) is int for value in fields_.values()) for fields_ in changes.values()),
            'an explanation names each changed field with its new value')
    return dict(answers=data['answers'], reason=data['reason'],
                changes={kind: dict(sorted(fields_.items())) for kind, fields_ in sorted(changes.items())})


def _small(path, what):
    """A small regular file, read without following a link."""
    try:
        fd = os.open(path, MEMBER)
    except OSError:
        raise Hold(f'{what} unreadable') from None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size <= SMALL_BYTES, f'{what} is not a small file')
        data = stream.read(SMALL_BYTES + 1)
    require(len(data) <= SMALL_BYTES, f'{what} is not a small file')
    return data


def _json(path, what):
    data = _small(path, what)
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise Hold(f'{what} is not JSON') from None


@dataclass(frozen=True)
class Evidence:
    """The record the expected digest comes from: a file whose git blob id is BLOB, holding the digest at POINTER.
    Both are obtained independently from the named commit by whoever runs the step."""

    path: Path
    blob: str
    pointer: str

    def check(self, expected):
        require(BLOB.fullmatch(self.blob or ''), 'evidence blob id must be 40 lowercase hex')
        require(isinstance(self.pointer, str) and (self.pointer == '' or self.pointer.startswith('/')),
                'evidence pointer must be a JSON pointer')
        data = _small(self.path, 'evidence')
        blob = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
        require(blob == self.blob, 'evidence is not the supplied blob')
        try:
            value = pointer(json.loads(data), self.pointer)
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            raise Hold('evidence does not hold a value at that pointer') from None
        require(value == expected, 'the expected digest is not the evidence at that pointer')
        return dict(blob=blob, pointer=self.pointer, sha256=hashlib.sha256(data).hexdigest())


def pointer(document, text):
    """RFC 6901: the value at TEXT in DOCUMENT."""
    if text == '':
        return document
    for part in text[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(document, list):
            require(re.fullmatch(r'0|[1-9][0-9]*', part), 'evidence pointer index invalid')
            document = document[int(part)]
        elif isinstance(document, dict):
            document = document[part]
        else:
            raise KeyError(part)
    return document


class Scan:
    """The SHA-256 of a stream and the offsets of every delimited occurrence of the version in it, across blocks.
    Delimited: a byte before it and a byte after it, neither a digit nor a dot. An occurrence at either end of the
    stream is not delimited."""

    def __init__(self, version):
        self.text = version.encode()
        self.digest = hashlib.sha256()
        self.size = 0
        self.tail = b''
        self.judged = -1
        self.found = []

    def update(self, block):
        self.digest.update(block)
        window = self.tail + block
        base = self.size - len(self.tail)
        self.size += len(block)
        length = len(self.text)
        index = window.find(self.text)
        while index != -1 and index + length < len(window):
            at = base + index
            if at > self.judged:
                self.judged = at
                if (index > 0 and window[index - 1] not in release.VERSION_BYTES
                        and window[index + length] not in release.VERSION_BYTES) and len(self.found) < 16:
                    self.found.append(at)
            index = window.find(self.text, index + 1)
        self.tail = window[-(length + 1):]

    @property
    def hexdigest(self):
        return self.digest.hexdigest()

    def offset(self):
        require(self.found, 'the copy does not state its version, delimited')
        require(len(self.found) == 1, 'the copy states its version more than once')
        return self.found[0]


def _read_all(fd, scan):
    while block := os.read(fd, BLOCK):
        scan.update(block)
        require(scan.size <= discovery.PROGRAM_BYTES, 'file oversized')
    return scan


@contextmanager
def _source(installed):
    """The installed file's own folder, a directory by its lstat and opened without following a link, never listed;
    and the installed file's name in it."""
    installed = Path(installed)
    require(installed.is_absolute() and installed.name not in ('', '.', '..'), 'installed path must be absolute')
    try:
        before = os.lstat(installed.parent)
    except OSError:
        raise Hold('installed folder unreadable') from None
    require(stat.S_ISDIR(before.st_mode), 'installed folder is not a directory, or is a link')
    try:
        fd = os.open(installed.parent, FOLDER)
    except OSError:
        raise Hold('installed folder unreadable') from None
    try:
        require(_same(os.fstat(fd), before), 'installed folder changed while it was opened')
        yield fd, installed.name, before
    finally:
        os.close(fd)


def _folder_now(fd, path):
    """The installed folder's stat again, by its path and its descriptor: still a directory, still the same one."""
    try:
        info = os.lstat(path)
    except OSError:
        raise Hold('installed folder unreadable') from None
    require(stat.S_ISDIR(info.st_mode) and _same(info, os.fstat(fd)), 'installed folder changed')
    return info


def _installed(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except OSError:
        raise Hold('installed file unreadable') from None
    require(stat.S_ISREG(info.st_mode), 'installed file is not a regular file, or is a link')
    require(info.st_uid == os.getuid(), 'installed file is not owned by this user')
    require(info.st_size <= discovery.PROGRAM_BYTES, 'installed file oversized')
    return info


def _open_installed(fd, name, before):
    try:
        descriptor = os.open(name, SOURCE, dir_fd=fd)
    except OSError:
        raise Hold('installed file unreadable') from None
    if _changed(before, os.fstat(descriptor), ('dev', 'ino')):
        os.close(descriptor)
        raise Hold('installed file changed while it was opened')
    return descriptor


def _hash(descriptor):
    digest, size = hashlib.sha256(), 0
    while block := os.read(descriptor, BLOCK):
        digest.update(block)
        size += len(block)
        require(size <= discovery.PROGRAM_BYTES, 'installed file oversized')
    return digest.hexdigest()


def _reading(installed, checkpoint):
    """One bound reading of the installed file and its folder: the folder's stat, the file's identity and its digest,
    all through the same descriptors, and all read again afterwards. DRIFT is whether anything moved meanwhile."""
    with _source(installed) as (fd, name, folder):
        info = _installed(fd, name)
        descriptor = _open_installed(fd, name, info)
        try:
            digest = _hash(descriptor)
            checkpoint('installed-read')
            opened = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        try:
            again = os.stat(name, dir_fd=fd, follow_symlinks=False)
            folder_again = os.lstat(Path(installed).parent)
        except OSError:
            again = folder_again = None
        drift = (again is None or bool(_changed(info, opened, FILE_KEYS)) or bool(_changed(info, again, FILE_KEYS))
                 or not _same(folder_again, os.fstat(fd)) or bool(_changed(folder, folder_again, FOLDER_KEYS)))
    return dict(folder=folder, info=info, digest=digest, drift=drift)


@contextmanager
def _records(runtime):
    with chain._locked(runtime, RECORDS) as place:
        require(place is not None, 'local baseline records busy')
        yield place


def _folder(runtime):
    return Path(runtime) / chain.FOLDER / RECORDS


def _read(runtime, name):
    """One record, its digest checked: (state, digest), or None where it does not stand."""
    try:
        state = release.read_state(_folder(runtime), name)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise Hold(f'record {RECORD_OF.sub("", name)} unreadable') from None
    return state, release.key_of(state)


def _series(runtime, name, kind):
    """Every record of KIND for the copy NAME, in the order written. A gap in the numbering is a missing record, and
    holds: no later record, a failure above all, is ever read past."""
    prefix = f'{name}.{kind}.'
    try:
        entries = os.listdir(_folder(runtime))  # the records' own private folder
    except FileNotFoundError:
        return []
    numbers = sorted(int(entry[len(prefix):]) for entry in entries
                     if entry.startswith(prefix) and entry[len(prefix):].isdigit())
    require(numbers == list(range(1, len(numbers) + 1)), f'a {kind} record is missing from its series')
    found = []
    for n in numbers:
        record = _read(runtime, f'{prefix}{n}')
        require(record is not None, f'a {kind} record is missing from its series')
        require(_in_place(record[0], name, kind, n), f'a {kind} record stands at another number, stage or copy')
        found.append(record)
    return found


def _place_of(name, kind, sequence):
    """Where a record stands, inside what its digest covers: two identical readings, even at the same instant, are
    two records with two digests, and a record copied to another number, stage or copy no longer reads as its own."""
    return dict(copy=name, stage=kind, sequence=sequence)


def _in_place(state, name, kind, sequence):
    found = state.get('series') if isinstance(state, dict) else None
    return (isinstance(found, dict) and found == _place_of(name, kind, sequence)
            and type(found['sequence']) is int and state.get('stage') == kind)


def _append(place, name, kind, state, series):
    """Write the next record of KIND after SERIES, once; never over another. Returns the state exactly as it was
    digested and written, its place bound in, and its digest."""
    require(len(series) < MOST, f'too many {kind} records')
    state = dict(state, series=_place_of(name, kind, len(series) + 1))
    digest = release.key_of(state)
    try:
        chain._durable(place, f'{name}.{kind}.{len(series) + 1}', dict(state=state, digest=digest), exclusive=True)
    except FileExistsError:
        raise Hold(f'another {kind} record was written meanwhile') from None
    return state, digest


def _placement(runtime, name):
    record = _read(runtime, f'{name}.placement')
    require(record is not None, 'placement record missing')
    state, digest = record
    require(state.get('stage') == 'placement' and state.get('verdict') == 'passed' and state.get('name') == name,
            'placement record names another copy')
    return state, digest


def _latest_passed(runtime, name, kind):
    """The last record of KIND, required to have passed, where none of its series failed."""
    series = _series(runtime, name, kind)
    require(series, f'{kind} missing')
    require(not any(state['verdict'] == 'failed' for state, _ in series), f'a failed {kind} stands for this copy')
    state, digest = series[-1]
    require(state['verdict'] == 'passed', f'{kind} has not passed')
    return state, digest


def bundle_name(version, expected):
    release.version_of(version)
    require(isinstance(expected, str) and chain.DIGEST.fullmatch(expected), 'expected digest must be 64 lowercase hex')
    name = f'local-antigravity-{version}-{expected}'
    require(release.LOCAL_FOLDER.fullmatch(name), 'invalid local baseline name')
    return name


def place(runtime, installed, expected, version, evidence, *, checkpoint=None, now=None):
    """C0: retain the installed bytes as a new local baseline folder, and write its placement record. No receipt, and
    no explanation: any change of the installed file or of its folder refuses."""
    runtime, installed = Path(runtime), Path(installed)
    programs = runtime / 'programs'
    checkpoint = checkpoint or (lambda stage: None)
    name = bundle_name(version, expected)
    cited = evidence.check(expected)
    with _records(runtime) as place_, discovery.directory(programs, 0o700) as parent:
        require(_read(runtime, f'{name}.placement') is None, 'a placement record already stands for this copy')
        require(not [entry for entry in os.listdir(parent.fd) if entry.startswith(PREFIX)],
                'an interrupted placement folder stands; it is removed only by a reviewed list')
        try:
            os.stat(name, dir_fd=parent.fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise Hold('a local baseline folder already stands under that name; never replaced')
        with _source(installed) as (source_fd, source_name, folder_before):
            first = _installed(source_fd, source_name)

            def unchanged(when):
                require(not _changed(first, _installed(source_fd, source_name), FILE_KEYS),
                        f'installed file changed {when}')
                changed = _changed(folder_before, _folder_now(source_fd, installed.parent), FOLDER_KEYS)
                require(not changed, f'installed folder changed {when}: ' + ', '.join(sorted(changed)))

            with tempfile.TemporaryDirectory(prefix=PREFIX, dir=programs) as temporary:
                folder = Path(temporary)
                made_fd = os.open(folder, FOLDER)
                try:
                    made_folder = os.fstat(made_fd)
                    require(_same(made_folder, folder.lstat()) and made_folder.st_uid == os.getuid()
                            and stat.S_IMODE(made_folder.st_mode) == 0o700, 'the fresh folder is not private')
                    out = os.open(ENTRY, CREATE, 0o600, dir_fd=made_fd)
                    try:
                        made = os.fstat(out)
                        require(stat.S_ISREG(made.st_mode) and made.st_nlink == 1 and made.st_uid == os.getuid()
                                and stat.S_IMODE(made.st_mode) == 0o600, 'the new file is not a fresh private file')
                        copied = hashlib.sha256()
                        size = 0
                        source = _open_installed(source_fd, source_name, first)
                        try:
                            while block := os.read(source, BLOCK):
                                copied.update(block)
                                size += len(block)
                                require(size <= discovery.PROGRAM_BYTES, 'installed file oversized')
                                view = memoryview(block)
                                while view:
                                    view = view[os.write(out, view):]
                                checkpoint('block')
                            os.fsync(out)
                            checkpoint('copied')
                            require(not _changed(first, os.fstat(source), FILE_KEYS),
                                    'installed file changed during the copy')
                        finally:
                            os.close(source)
                        unchanged('during the copy')
                        require(size == first.st_size, 'installed file changed during the copy')
                        again = _open_installed(source_fd, source_name, first)
                        try:
                            installed_digest = _hash(again)
                            require(not _changed(first, os.fstat(again), FILE_KEYS),
                                    'installed file changed while it was read')
                        finally:
                            os.close(again)
                        unchanged('while it was read')
                        back = os.open(ENTRY, MEMBER, dir_fd=made_fd)
                        try:
                            require(_same(os.fstat(back), made), 'the new file was replaced')
                            scan = _read_all(back, Scan(version))
                            require(_same(os.fstat(back), made), 'the new file was replaced')
                        finally:
                            os.close(back)
                        hashes = dict(copy=copied.hexdigest(), installed=installed_digest, retained=scan.hexdigest)
                        require(set(hashes.values()) == {expected},
                                'the copy, the installed file and the read-back are not all the expected digest')
                        require(scan.size == size, 'the read-back differs in size')
                        version_at = scan.offset()
                        require(not _same(made, first), 'the copy is the installed file')
                        os.fchmod(out, 0o500)
                        os.fsync(out)
                        sealed = os.fstat(out)
                        require(_same(sealed, made) and sealed.st_nlink == 1 and sealed.st_size == size
                                and stat.S_IMODE(sealed.st_mode) == 0o500, 'the new file changed')
                    finally:
                        os.close(out)
                    os.fsync(made_fd)
                    checkpoint('member')
                    require(os.listdir(made_fd) == [ENTRY], 'the fresh folder holds something else')
                    os.fchmod(made_fd, 0o500)
                    os.fsync(made_fd)
                    bundle = program_bundle.bundle_digest(folder, ENTRY)
                    require(not _changed(sealed, os.stat(ENTRY, dir_fd=made_fd, follow_symlinks=False), FILE_KEYS),
                            'the new file changed')
                    unchanged('during the placement')
                    checkpoint('rename')
                    require(_same(folder.lstat(), os.fstat(made_fd)) and _same(programs.lstat(), os.fstat(parent.fd)),
                            'placement folders changed')
                    try:
                        _rename_noreplace(folder.name, name, parent.fd, parent.fd)
                    except FileExistsError:
                        raise Hold('a local baseline folder already stands under that name; never replaced') from None
                    os.fsync(parent.fd)
                    checkpoint('renamed')
                    # Across the publication: the placed folder is the one made, the member the one written and read
                    # back, unchanged since it was sealed, and the installed file and its folder as they were.
                    placed = os.stat(name, dir_fd=parent.fd, follow_symlinks=False)
                    require(_same(placed, os.fstat(made_fd)) and stat.S_IMODE(placed.st_mode) == 0o500
                            and os.listdir(made_fd) == [ENTRY], 'the placed folder is not the one made')
                    member = os.stat(ENTRY, dir_fd=made_fd, follow_symlinks=False)
                    require(not _changed(sealed, member, FILE_KEYS), 'the placed member is not the one written')
                    unchanged('across the rename')
                    retained = dict(folder=_identity(placed), member=_identity(member))
                finally:
                    os.close(made_fd)
            folder_after = _folder_now(source_fd, installed.parent)
        state = dict(stage='placement', verdict='passed', at=_now(now), name=name, version=version,
                     version_at=version_at, expected=expected, size=size, hashes=hashes, bundle=bundle,
                     installed=dict(path=str(installed), **_identity(first)),
                     source_folder=dict(path=str(installed.parent), before=_identity(folder_before),
                                        after=_identity(folder_after)),
                     retained=retained, evidence=cited)
        chain._durable(place_, f'{name}.placement', dict(state=state, digest=release.key_of(state)), exclusive=True)
    return state, release.key_of(state)


class _Lines:
    """A comparison's lines, each passed, held or failed with its reason, and the changed fields where it has them."""

    def __init__(self):
        self.lines = {}

    def run(self, line, check):
        try:
            outcome = check()
        except Hold as hold:
            outcome = ('failed', str(hold))
        except OSError as error:
            outcome = ('failed', f'unreadable ({error.strerror or type(error).__name__})')
        except ValueError as error:
            outcome = ('failed', str(error))
        outcome = outcome if isinstance(outcome, tuple) else ('passed', '')
        self.lines[line] = dict(outcome=outcome[0], detail=outcome[1])
        if len(outcome) > 2:
            self.lines[line]['changed'] = outcome[2]

    @property
    def verdict(self):
        outcomes = {line['outcome'] for line in self.lines.values()}
        return 'failed' if 'failed' in outcomes else 'held' if 'held' in outcomes else 'passed'


def _explained_line(before, after, keys, kind, explained):
    """Unchanged passes. A change passes only where the explanation names exactly this change, field for field, value
    for value; any other holds for its own decision."""
    changed = _changed(before, after, keys)
    if not changed:
        return ('passed', '')
    fields_ = ', '.join(changed)
    if explained is not None and explained['changes'].get(kind) == changed:
        return ('passed', f'{fields_} changed, as explained', changed)
    if explained is not None and kind in explained['changes']:
        return ('held', f'{fields_} changed otherwise than explained; it needs its own decision', changed)
    return ('held', f'{fields_} changed, unexplained', changed)


def _answered(series, explained):
    """The explanation must answer the latest record of the stage, a held one, and name exactly what it held."""
    require(series and series[-1][1] == explained['answers'] and series[-1][0]['verdict'] == 'held',
            'an explanation answers the latest held comparison of this stage')
    lines = series[-1][0]['lines']
    held = {kind: lines[line]['changed'] for kind, line in KINDS.items()
            if line in lines and lines[line]['outcome'] == 'held' and 'changed' in lines[line]}
    require(explained['changes'] == held, 'the explanation does not name exactly the changes that comparison held')


def _member_path(runtime, name):
    return Path(runtime) / 'programs' / name / ENTRY


def _check_retained(runtime, record, checkpoint=None):
    """The member and its folder in one bound reading: shape, identities, digest, size and version, read again after."""
    checkpoint = checkpoint or (lambda stage: None)
    name = record['name']
    folder = Path(runtime) / 'programs' / name
    with discovery.directory(Path(runtime) / 'programs', 0o700):
        info = folder.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o500,
                'retained folder is not owned and 0500')
        require(not _changed(record['retained']['folder'], info, HELD_KEYS), 'retained folder changed')
        fd = os.open(folder, FOLDER)
        try:
            require(_same(os.fstat(fd), info) and os.listdir(fd) == [ENTRY], 'retained folder holds something else')
            member = os.stat(ENTRY, dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISREG(member.st_mode) and member.st_uid == os.getuid() and member.st_nlink == 1
                    and stat.S_IMODE(member.st_mode) == 0o500, 'retained member is not one owned 0500 file')
            require(not _changed(record['retained']['member'], member, HELD_KEYS), 'retained member changed')
            descriptor = os.open(ENTRY, MEMBER, dir_fd=fd)
            try:
                require(_same(os.fstat(descriptor), member), 'retained member changed while it was opened')
                scan = _read_all(descriptor, Scan(record['version']))
                checkpoint('retained-read')
                require(not _changed(member, os.fstat(descriptor), FILE_KEYS), 'retained member ' + DRIFT)
            finally:
                os.close(descriptor)
            require(not _changed(member, os.stat(ENTRY, dir_fd=fd, follow_symlinks=False), FILE_KEYS),
                    'retained member ' + DRIFT)
            require(os.listdir(fd) == [ENTRY], 'retained folder ' + DRIFT)
        finally:
            os.close(fd)
        require(not _changed(info, folder.lstat(), FOLDER_KEYS), 'retained folder ' + DRIFT)
    return scan


def compare(runtime, expected, version, evidence, stage, *, explained=None, checkpoint=None, now=None):
    """C1 (stage 1), C2 (stage 2) or C3 (stage 3): every line read afresh and recorded, whatever its outcome."""
    require(stage in STAGES, 'stage must be 1, 2 or 3')
    runtime = Path(runtime)
    checkpoint = checkpoint or (lambda at: None)
    explained = explanation(explained)
    name = bundle_name(version, expected)
    with _records(runtime) as place_:
        record, cited = _placement(runtime, name)
        require(record['expected'] == expected and record['version'] == version,
                'the expected digest or version differs from the placement record')
        for earlier in STAGES.values():
            require(not any(state['verdict'] == 'failed' for state, _ in _series(runtime, name, earlier)),
                    f'a failed {earlier} stands for this copy')
        sealed = _receipt_stands(runtime, name)
        if stage == 1:
            require(not sealed, 'the first comparison is over once the receipt stands')
        else:
            require(sealed, 'the receipt is not written yet')
            _latest_passed(runtime, name, STAGES[stage - 1])
        series = _series(runtime, name, STAGES[stage])
        if explained is not None:
            _answered(series, explained)
        lines = _Lines()
        try:
            seen, failure = _reading(Path(record['installed']['path']), checkpoint), None
        except (OSError, ValueError) as error:  # Hold included: every line of the reading shows it
            seen, failure = None, error

        def bound(check):
            def line():
                if failure is not None:
                    raise failure
                if seen['drift']:
                    return ('held', 'the installed file or its folder ' + DRIFT)
                return check()
            return line

        def digest_line():
            require(seen['digest'] == expected, 'installed file is not the expected digest')

        scan = {}

        def retained_line():
            scan['value'] = _check_retained(runtime, record, checkpoint)
            require(scan['value'].hexdigest == expected, 'retained member is not the expected digest')
            require(scan['value'].size == record['size'] == record['installed']['size'],
                    'retained member differs in size')

        def version_line():
            require('value' in scan, 'retained member unread')
            require(scan['value'].found == [record['version_at']], 'retained member does not state its version, '
                    'delimited, once at its recorded offset')

        def bundle_line():
            require(program_bundle.bundle_digest(runtime / 'programs' / name, ENTRY) == record['bundle'],
                    'bundle digest differs from the placement record')

        def evidence_line():
            found = evidence.check(expected)
            require(found['blob'] == record['evidence']['blob'] and found['pointer'] == record['evidence']['pointer'],
                    'evidence is not the evidence of the placement')

        def placement_line():
            require(_placement(runtime, name) == (record, cited), 'placement record changed')

        lines.run('installed-folder', bound(lambda: _explained_line(
            record['source_folder']['after'], seen['folder'], FOLDER_KEYS, 'source-folder', explained)))
        lines.run('installed-identity', bound(lambda: _explained_line(
            record['installed'], seen['info'], FILE_KEYS, 'installed', explained)))
        lines.run('installed-digest', bound(digest_line))
        lines.run('retained', retained_line)
        lines.run('retained-version', version_line)
        lines.run('bundle', bundle_line)
        lines.run('evidence', evidence_line)
        lines.run('placement-record', placement_line)
        declared = None
        if stage > 1:
            declared = declaration(runtime, record)
            lines.run('receipt', lambda: _receipt_line(runtime, record, cited))
            lines.run('describe', lambda: _describe_line(runtime, record))
            lines.run('e3', lambda: _e3_line(runtime, record, cited))
        state = dict(stage=STAGES[stage], verdict=lines.verdict, at=_now(now), name=name, placement=cited,
                     lines=lines.lines, explained=explained, declaration=declared)
        state, digest = _append(place_, name, STAGES[stage], state, series)
    return state, digest


def declaration(runtime, record):
    """The ship file's lines for this copy, as a declaration would carry them."""
    path = f'runtime/programs/{record["name"]}/{ENTRY}'
    return f'[programs.{release.PROGRAM}]\npath = "{path}"\nsha256 = "{record["bundle"]}"\n'


def pin_of(runtime, record):
    folder = Path(runtime) / 'programs' / record['name']
    return ProgramPin(release.PROGRAM, folder / ENTRY, record['bundle'], folder)


def _bound(state, record, cited, first=None):
    """A proof of the retained member: passed, at its own path, of the expected bytes, after this placement and, for
    E1 and E2, after the first comparison FIRST."""
    kind = state['kind']
    require(state['verdict'] == 'passed', f'{kind} has not passed')
    require(state['member_path'], f'{kind} did not run the retained member at its own path')
    require(state['executed_sha256'] == record['expected'], f'{kind} ran other bytes than the placement')
    require(state['placement'] == cited, f'{kind} names another placement')
    if first is not None:
        require(state['after'] == first, f'{kind} does not follow the cited first comparison')


def _receipt_line(runtime, record, cited):
    """The receipt against the records it actually cites, each still standing, as it was cited."""
    receipt = release.LocalReceipt.read(runtime, record['name'])
    require((receipt.origin, receipt.version, receipt.installed, receipt.retained, receipt.bundle, receipt.entry,
             receipt.version_at) == (release.LOCAL, record['version'], record['expected'], record['expected'],
                                     record['bundle'], ENTRY, record['version_at']),
            'receipt differs from the placement record')
    index = {cited: ('placement', record)}
    for kind in ('compare-1', 'e1', 'e2', 'e3'):
        index.update((digest, (kind, state)) for state, digest in _series(runtime, record['name'], kind))
    require(all(reference in index for reference in receipt.proofs), 'the receipt cites a record that does not stand')
    cites = {}
    for reference in receipt.proofs:
        kind, state = index[reference]
        require(kind not in cites, 'the receipt cites two records of one kind')
        cites[kind] = (state, reference)
    require(set(cites) in ({'placement', 'compare-1', 'e1', 'e2'}, {'placement', 'compare-1', 'e1', 'e2', 'e3'}),
            'the receipt cites other proofs')
    first, first_digest = cites['compare-1']
    require(first['verdict'] == 'passed', 'the receipt cites a first comparison that did not pass')
    for kind in ('e1', 'e2'):
        _bound(cites[kind][0], record, cited, first_digest)
    if 'e3' in cites:
        _bound(cites['e3'][0], record, cited)


def _describe_line(runtime, record):
    receipt = release.LocalReceipt.read(runtime, record['name'])
    found = release.describe(pin_of(runtime, record), Path(runtime) / 'programs')
    require(found == release.LocalBaseline(release.LOCAL, record['version'], record['expected'], record['bundle'],
                                           ENTRY, release.key_of(asdict(receipt))), 'describe returns another copy')


def _not_operator_copy(placement, executed):
    """The path a proof ran is not the operator's installed file: not any spelling of its path, not in its folder,
    and, where the path still exists, not its inode, by stat alone. Whether the path still exists, which a removed
    throwaway's does not."""
    installed = Path(placement['installed']['path'])
    executed = Path(executed)
    spellings = {Path(os.path.normpath(executed)), Path(os.path.realpath(executed))}
    homes = {installed, Path(os.path.realpath(installed))}
    folders = {installed.parent, Path(os.path.realpath(installed.parent))}
    require(spellings.isdisjoint(homes) and {path.parent for path in spellings}.isdisjoint(folders),
            "a proof never runs the operator's own copy, nor anything in its folder")
    inodes = {(placement['installed']['dev'], placement['installed']['ino'])}
    try:
        now = os.lstat(installed)
        inodes.add((now.st_dev, now.st_ino))
    except OSError:
        pass
    try:
        seen = [os.lstat(executed), os.stat(executed)]
    except FileNotFoundError:
        return False
    except OSError:
        raise Hold('the path the proof ran cannot be read') from None
    require(not any((info.st_dev, info.st_ino) in inodes for info in seen),
            "a proof never runs the operator's own copy, by any name")
    return True


def _e3_line(runtime, record, cited):
    """E3 counts for the declaration only on the expected bytes, hashed where it ran, never on the operator's copy;
    run as agy it is carried to antigravity by E2. A failed one stands."""
    series = _series(runtime, record['name'], 'e3')
    if not series:
        return ('held', 'the store comparison is not recorded')
    if any(state['verdict'] == 'failed' for state, _ in series):
        return ('failed', 'a failed store comparison stands')
    state, _ = series[-1]
    if state['verdict'] != 'passed':
        return ('held', f'the store comparison {state["verdict"]}')
    require(state['executed_sha256'] == record['expected'] and state['hashed_at_run'],
            'the store comparison ran other bytes')
    require(not state['operator_copy_run'], "the store comparison ran the operator's own copy")
    _not_operator_copy(record, state['executed_path'])
    if state['member_path']:
        _bound(state, record, cited)
    if 'agy' in state['names']:
        _latest_passed(runtime, record['name'], 'e2')
    return ('passed', 'counted on the retained member' if state['member_path'] else 'counted as behaviour evidence')


def proof(data):
    """A proof record as the proof frame or the store comparison writes it, validated; never trusted further."""
    require(isinstance(data, dict) and set(data) == PROOF_FIELDS, 'a proof record has exactly the proof fields')
    require(data['kind'] in PROOFS and data['verdict'] in VERDICTS, 'invalid proof kind or verdict')
    require(isinstance(data['executed_path'], str) and data['executed_path'].startswith('/'),
            'a proof names the absolute path it ran')
    require(isinstance(data['executed_sha256'], str) and chain.DIGEST.fullmatch(data['executed_sha256']),
            'a proof names the SHA-256 of what it ran')
    require(all(data[key] is None or isinstance(data[key], str) and chain.DIGEST.fullmatch(data[key])
                for key in ('placement', 'after')), 'a proof names the records it followed by their digests')
    require(data['kind'] == 'e3' or data['placement'] is not None and data['after'] is not None,
            'E1 and E2 name the placement and the first comparison they followed')
    require(data['hashed_at_run'] is True, 'a proof hashes what it ran, where and when it ran it')
    require(data['operator_copy_run'] is False, "a proof never runs the operator's own copy")
    names = data['names']
    require(isinstance(names, list) and names and names == sorted(set(names)) and set(names) <= set(NAMES),
            'a proof names the names it ran under')
    require(data['kind'] != 'e2' or names == list(NAMES), 'E2 runs the member under both names')
    require(isinstance(data['isolation'], dict) and data['isolation'].get('updater_disabled') is True,
            'a proof records its isolation, with the updater disabled')
    require(isinstance(data['measures'], dict), 'a proof keeps its measures')
    try:
        release.instant(data['at'])
    except (TypeError, ValueError):
        raise Hold('a proof names when it ran') from None
    require(isinstance(data['bundle'], str) and release.LOCAL_FOLDER.fullmatch(data['bundle']),
            'a proof names the copy it ran')
    return data


def record(runtime, data, *, now=None):
    """Keep one proof record for its copy. E1 and E2 only of the expected bytes at the retained member's own path,
    bound to this placement and to the latest first comparison, which passed, run between it and their recording,
    and before the receipt. E3 at any path but the operator's, as behaviour evidence, and bound as E1 is where it ran
    the member at its own path."""
    runtime = Path(runtime)
    data = proof(data)
    name, kind = data['bundle'], data['kind']
    recorded = now or datetime.now(UTC)
    ran = release.instant(data['at'])
    require(ran <= recorded, 'a proof cannot have run after it is recorded')
    with _records(runtime) as place_:
        placement, cited = _placement(runtime, name)
        at_member = data['executed_path'] == str(_member_path(runtime, name))
        exists = _not_operator_copy(placement, data['executed_path'])
        if kind != 'e3':
            require(at_member, f'{kind} earns nothing on another path than the retained member')
            require(not _receipt_stands(runtime, name), 'the receipt is already written')
        if kind != 'e3' or at_member:
            require(data['executed_sha256'] == placement['expected'], f'{kind} ran other bytes than the placement')
            require(data['placement'] == cited, f'{kind} names another placement')
            require(ran >= release.instant(placement['at']), f'{kind} ran before the placement')
        elif data['placement'] is not None:
            require(data['placement'] == cited, f'{kind} names another placement')
        if kind != 'e3':
            first, first_digest = _latest_passed(runtime, name, 'compare-1')
            require(data['after'] == first_digest, f'{kind} does not follow the latest first comparison')
            require(ran >= release.instant(first['at']), f'{kind} ran before the first comparison')
        elif data['after'] is not None:
            require(any(digest == data['after'] and state['verdict'] == 'passed'
                        for state, digest in _series(runtime, name, 'compare-1')),
                    f'{kind} names no passing first comparison of this copy')
        series = _series(runtime, name, kind)
        state = dict(data, stage=kind, member_path=at_member, executed_exists=exists, recorded=_now(recorded))
        state, digest = _append(place_, name, kind, state, series)
    return state, digest


def _receipt_stands(runtime, name):
    try:
        release.LocalReceipt.read(runtime, name)
    except Hold as hold:
        if str(hold) == 'local baseline receipt missing':
            return False
        raise
    return True


def seal(runtime, expected, version):
    """The receipt, last and once: after a passing placement, a passing latest first comparison, E1 and E2 bound to
    both, and a fresh check of the member against the placement record."""
    runtime = Path(runtime)
    name = bundle_name(version, expected)
    with _records(runtime):
        record_, cited = _placement(runtime, name)
        require(record_['expected'] == expected, 'the expected digest differs from the placement record')
        _, first = _latest_passed(runtime, name, 'compare-1')
        proofs = {cited, first}
        for kind in ('e1', 'e2'):
            state, digest = _latest_passed(runtime, name, kind)
            _bound(state, record_, cited, first)
            proofs.add(digest)
        store = _series(runtime, name, 'e3')
        if store and not any(state['verdict'] == 'failed' for state, _ in store):
            state, digest = store[-1]
            if state['verdict'] == 'passed' and state['member_path']:
                _bound(state, record_, cited)
                proofs.add(digest)
        scan = _check_retained(runtime, record_)
        require(scan.hexdigest == expected and scan.found == [record_['version_at']],
                'retained member differs from the placement record')
        require(program_bundle.bundle_digest(runtime / 'programs' / name, ENTRY) == record_['bundle'],
                'bundle digest differs from the placement record')
        receipt = release.LocalReceipt(release.LOCAL, version, expected, expected, record_['bundle'], ENTRY,
                                       record_['version_at'], sorted(proofs))
        receipt.save(runtime)
        require(release.LocalReceipt.read(runtime, name) == receipt, 'the receipt does not read back')
    return receipt


def _print(value):
    sys.stdout.write(json.dumps(value, sort_keys=True, indent=1) + '\n')


def _summary(state, digest):
    keep = ('stage', 'verdict', 'name', 'at', 'lines', 'declaration', 'bundle', 'version_at', 'member_path')
    return dict({key: state[key] for key in keep if key in state}, digest=digest)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='antigravity_baseline', description=__doc__.split('\n\n')[0])
    verbs = parser.add_subparsers(dest='verb', required=True)

    def common(verb, *, evidence=True):
        verb.add_argument('--runtime', required=True, type=Path)
        verb.add_argument('--expected', required=True)
        verb.add_argument('--version', required=True)
        if evidence:
            verb.add_argument('--evidence', required=True, type=Path)
            verb.add_argument('--evidence-blob', required=True)
            verb.add_argument('--evidence-pointer', required=True)
        return verb

    common(verbs.add_parser('place', help='C0: retain the installed bytes; no receipt')).add_argument(
        '--installed', required=True, type=Path)
    comparing = common(verbs.add_parser('compare', help='C1, C2 or C3, recorded'))
    comparing.add_argument('--stage', required=True, type=int, choices=sorted(STAGES))
    comparing.add_argument('--explanation', type=Path, help='a JSON file answering the latest held comparison')
    proof_verb = verbs.add_parser('record', help='keep one E1, E2 or E3 proof record')
    proof_verb.add_argument('--runtime', required=True, type=Path)
    proof_verb.add_argument('--file', required=True, type=Path)
    common(verbs.add_parser('seal', help='write the receipt, last'), evidence=False)
    args = parser.parse_args(argv)
    try:
        if args.verb == 'place':
            evidence = Evidence(args.evidence, args.evidence_blob, args.evidence_pointer)
            _print(_summary(*place(args.runtime, args.installed, args.expected, args.version, evidence)))
        elif args.verb == 'compare':
            evidence = Evidence(args.evidence, args.evidence_blob, args.evidence_pointer)
            explained = _json(args.explanation, 'explanation') if args.explanation else None
            state, digest = compare(args.runtime, args.expected, args.version, evidence, args.stage,
                                    explained=explained)
            _print(_summary(state, digest))
            return 0 if state['verdict'] == 'passed' else 2
        elif args.verb == 'record':
            _print(_summary(*record(args.runtime, _json(args.file, 'proof record'))))
        else:
            receipt = seal(args.runtime, args.expected, args.version)
            _print(dict(verdict='sealed', name=receipt.name, receipt=release.key_of(asdict(receipt)),
                        proofs=receipt.proofs))
    except ValueError as error:  # Hold included
        _print(dict(verdict='refused', reason=str(error)))
        return 2
    except OSError as error:  # its reason alone, never a path
        _print(dict(verdict='refused', reason=error.strerror or type(error).__name__))
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

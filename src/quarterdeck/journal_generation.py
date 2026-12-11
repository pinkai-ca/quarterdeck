"""One compatibility generation across the runtime journals, and the floor that keeps older readers off them.

A runtime journal outlives the copy of the framework that wrote it: ``qd sync --back``, an explicit older target or
the recovery of a failed activation can put an older copy in charge of what a newer one wrote. Every journal form
that an older reader cannot read belongs to one numbered generation, and each copy declares in this module, as
literals read without importing it, the newest generation it reads (``READS``) and the generation it writes
(``WRITES``). A change that only learns to read a new form raises ``READS`` and leaves ``WRITES`` alone, so its copy
stays a usable rollback for the later change that starts writing the form.

``runtime/journal-generation.json`` keeps the floor: the oldest generation a copy must read to be put in charge of
this runtime. It only rises. The installer raises it under the install lock before it hands the live path to a
copy that writes a newer generation, a service raises it before it starts writing, and both first seed it from the
forms already on disk, so a form written by a copy that predates this module still counts. The installer refuses,
before it changes anything, every target that cannot read the floor or does not carry this guard. A copy older than
this module does not read the floor, so it could not refuse the next older copy in turn.

A copy older than this module still reads generation 1 when it descends from the first commit that read it. That
is proved from the checkout: the commit's own archive must hash to the package digest the copy recorded, and the
installed package must hash to it as well.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import tarfile

from . import copy_state, durable, trusted_files

READS = 1   # the newest generation this copy reads
WRITES = 1  # the generation this copy writes; never above READS
BASE = 0    # the forms every copy reads
# Each generation's journal form, and the first commit whose code read it. Settled refusal events came first.
FORMS = {1: 'settled refusal events'}
FIRST_READERS = {1: 'f41bc4a89850396a463970c2a984e4bef0626ef3'}

FILE = 'journal-generation.json'
FORMAT = 1
MODULE = 'quarterdeck/journal_generation.py'
SOURCE = f'src/{MODULE}'
LIMIT = 65536
REFUSAL_JOURNAL = 'refusal.json'
# Up to this floor a proved reader older than the guard is admitted: generation 1 was written before the guard
# existed, so its readers are the predecessors of the first guarded copy. Above it a copy must also carry the guard:
# a copy older than it reads no floor, so from it the next sync to an older target would go unchecked.
LEGACY_FLOOR = 1


class FloorError(ValueError):
    """The floor file exists but cannot be read as a floor: never taken as the base."""


@dataclass(frozen=True)
class Support:
    """What one copy proves about the journal generations. ``reads`` is None when it could not be proved."""
    reads: int | None
    writes: int | None
    guarded: bool
    proof: str  # how it was proved, or why it was not, in fixed words

    def enforces(self, floor: int) -> bool:
        """Every copy reads the base. Above it a copy must read the floor, and above LEGACY_FLOOR it must also
        refuse the next older copy in turn."""
        if floor <= BASE:
            return True
        return self.reads is not None and self.reads >= floor and (self.guarded or floor <= LEGACY_FLOOR)

    def describe(self) -> str:
        if self.reads is None:
            return f'support unproved: {self.proof}'
        guard = 'enforces the floor' if self.guarded else 'predates the guard, so it enforces no floor'
        return f'reads generation {self.reads}, writes {self.writes}, {guard} ({self.proof})'

    def as_record(self) -> dict:
        return dict(reads=self.reads, writes=self.writes, guarded=self.guarded)


def declared(text: bytes | str) -> tuple[int, int]:
    """The literal READS and WRITES of one copy's module, never imported."""
    if len(text) > LIMIT:
        raise ValueError('journal generation declaration is too large')
    found = {}
    for node in ast.parse(text).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ('READS', 'WRITES')):
            if node.targets[0].id in found or not isinstance(node.value, ast.Constant):
                raise ValueError('journal generation declaration is not one literal')
            found[node.targets[0].id] = node.value.value
    reads, writes = found.get('READS'), found.get('WRITES')
    if type(reads) is not int or type(writes) is not int or not BASE <= writes <= reads:
        raise ValueError('journal generation declaration is malformed')
    return reads, writes


# -- what a copy supports -------------------------------------------------------------------------------------
#
# ``repo`` is the checkout that holds the copies' commits, a callable that finds it only when it is needed, or None.
# A checkout is needed only for a copy older than this module; a missing one leaves such a copy unproved.

MALFORMED = 'its journal generation declaration is malformed'


def _checkout(repo) -> Path | None:
    found = repo() if callable(repo) else repo
    return found if found is not None and (found / '.git').exists() else None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, timeout=60)


def _ancestry(repo, commit: str) -> Support:
    """A copy older than this module reads, and writes, each generation whose first reader it descends from."""
    checkout = _checkout(repo)
    if checkout is None:
        return Support(None, None, False, 'predates the guard; no checkout to read its ancestry')
    reads = BASE
    for generation, first in sorted(FIRST_READERS.items()):
        try:
            done = _git(checkout, 'merge-base', '--is-ancestor', first, commit)
        except (OSError, subprocess.TimeoutExpired):
            return Support(None, None, False, 'predates the guard; its ancestry could not be read')
        if done.returncode == 1:
            break
        if done.returncode:
            return Support(None, None, False, 'predates the guard; its ancestry could not be read')
        reads = generation
    # The settled event's first reader was also its writer, and so is every copy after it until the guard.
    return Support(reads, reads, False, 'ancestry of a copy older than the guard')


def _declaration(archive: tarfile.TarFile) -> bytes | None:
    """The module's bytes, None when the archive has none: a missing module is a copy older than the guard, a
    module that is not one small plain file is malformed."""
    try:
        member = archive.getmember(SOURCE)
    except KeyError:
        return None
    if not member.isfile() or member.size > LIMIT:
        raise ValueError(MALFORMED)
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(MALFORMED)
    return stream.read(LIMIT + 1)


def _from_declaration(text: bytes, proof: str) -> Support:
    try:
        reads, writes = declared(text)
    except (ValueError, SyntaxError, RecursionError, UnicodeError):
        return Support(None, None, False, MALFORMED)
    return Support(reads, writes, True, proof)


def of_archive(repo, commit: str, content: bytes) -> Support:
    """The target of a sync, read from the very archive the installer unpacks."""
    try:
        with tarfile.open(fileobj=io.BytesIO(content)) as archive:
            text = _declaration(archive)
    except ValueError:
        return Support(None, None, False, MALFORMED)
    except (tarfile.TarError, OSError, RecursionError):
        return Support(None, None, False, 'the target archive is unreadable')
    if text is not None:
        return _from_declaration(text, 'declared in the target archive')
    return _ancestry(repo, commit)


def _package(root: Path) -> Path:
    found = [path for lib in ('lib', 'lib64') for path in (root / lib).glob('python*/site-packages/quarterdeck')]
    resolved = {path.resolve() for path in found}
    if len(resolved) != 1:
        raise ValueError('installed package is not one directory')
    package = resolved.pop()
    if not package.is_relative_to(root.resolve()) or not stat.S_ISDIR(package.lstat().st_mode):
        raise ValueError('installed package lies outside its copy')
    return package


def _commit_package(checkout: Path, commit: str) -> tuple[str, bytes | None]:
    """The digest the installer records for this commit's package, and the commit's own declaration."""
    done = _git(checkout, 'archive', '--format=tar', commit, 'src/quarterdeck')
    if done.returncode:
        raise OSError('the copy commit has no archive in the checkout')
    digest = hashlib.sha256()
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        members = {}
        for member in archive.getmembers():
            name = member.name
            if member.isfile() and name.startswith('src/quarterdeck/') and name.endswith('.py'):
                members[name[len('src/quarterdeck/'):]] = member
        for name in sorted(members):
            digest.update(name.encode() + b'\0')
            digest.update(archive.extractfile(members[name]).read() + b'\0')
        declaration = _declaration(archive)
    return digest.hexdigest(), declaration


def of_fact(fact: dict | None, repo) -> Support:
    """A recorded copy, wherever its directory now lies, proved from the checkout: the commit's own package must
    hash to the digest the copy recorded, and then the commit's declaration, or its ancestry, is the copy's."""
    if not copy_state.valid_fact(fact) or 'package_digest' not in fact:
        return Support(None, None, False, 'the copy has no recorded package digest')
    checkout = _checkout(repo)
    if checkout is None:
        return Support(None, None, False, 'no checkout to bind its recorded commit to its package')
    try:
        digest, text = _commit_package(checkout, fact['commit'])
    except ValueError:
        return Support(None, None, False, MALFORMED)
    except (OSError, tarfile.TarError, subprocess.TimeoutExpired, RecursionError):
        return Support(None, None, False, 'its recorded commit could not be bound to its package')
    if digest != fact['package_digest']:
        return Support(None, None, False, 'its recorded commit does not match its package')
    if text is not None:
        return _from_declaration(text, 'declared at its recorded commit')
    return _ancestry(checkout, fact['commit'])


def of_copy(root: Path, fact: dict | None, repo) -> Support:
    """An installed copy, read from the package whose digest its recorded fact names, never from a stored claim."""
    if copy_state.usable(root, fact) is not None:
        return Support(None, None, False, 'the copy is not usable as recorded')
    if 'package_digest' not in fact:
        return Support(None, None, False, 'the copy has no recorded package digest')
    try:
        package = _package(root)
        if copy_state.package_digest(package) != fact['package_digest']:
            return Support(None, None, False, 'the installed package differs from its recorded digest')
        module = package / Path(MODULE).name
        try:
            info = module.lstat()
        except FileNotFoundError:
            info = None
        if info is not None:
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                return Support(None, None, False, MALFORMED)
            return _from_declaration(module.read_bytes(), 'declared in the installed package')
    except (OSError, ValueError, RecursionError, UnicodeError):
        return Support(None, None, False, 'the installed package could not be read')
    checkout = _checkout(repo)
    if checkout is None:
        return Support(None, None, False, 'predates the guard; no checkout to bind its commit')
    try:
        digest, text = _commit_package(checkout, fact['commit'])
    except (OSError, ValueError, tarfile.TarError, subprocess.TimeoutExpired, RecursionError):
        return Support(None, None, False, 'predates the guard; its commit could not be bound to its package')
    if digest != fact['package_digest'] or text is not None:
        return Support(None, None, False, 'predates the guard; its commit does not match its package')
    return _ancestry(checkout, fact['commit'])


def own() -> Support:
    return Support(READS, WRITES, True, 'this copy')


# -- the floor --------------------------------------------------------------------------------------------


def path(runtime: Path) -> Path:
    return runtime / FILE


def _valid_copy(entry) -> bool:
    return (isinstance(entry, dict) and entry.keys() == {'commit', 'reads', 'writes', 'guarded', 'at'}
            and isinstance(entry['commit'], str) and copy_state.COMMIT.fullmatch(entry['commit']) is not None
            and type(entry['reads']) is int and type(entry['writes']) is int
            and BASE <= entry['writes'] <= entry['reads'] and type(entry['guarded']) is bool
            and isinstance(entry['at'], str))


def _valid_entry(entry) -> bool:
    return (isinstance(entry, dict) and entry.keys() == {'generation', 'form', 'by', 'commit', 'at'}
            and type(entry['generation']) is int and entry['generation'] > BASE
            and isinstance(entry['form'], str) and entry['by'] in ('seed', 'writer')
            and (entry['commit'] is None or isinstance(entry['commit'], str)
                 and copy_state.COMMIT.fullmatch(entry['commit']) is not None)
            and isinstance(entry['at'], str))


def read(runtime: Path) -> dict:
    """The floor and how it rose. No file is the base; a file that cannot be read is never taken as one."""
    target = path(runtime)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return dict(format=FORMAT, floor=BASE, entries=[], copies=[])
    except OSError as error:
        raise FloorError('journal generation floor is unreadable') from error
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_size > 262144:
            raise ValueError('not a small plain file')
        data = json.loads(target.read_text())
        if (not isinstance(data, dict) or data.keys() != {'format', 'floor', 'entries', 'copies'}
                or type(data['format']) is not int or data['format'] != FORMAT
                or type(data['floor']) is not int or data['floor'] < BASE
                or not isinstance(data['entries'], list) or not all(map(_valid_entry, data['entries']))
                or not isinstance(data['copies'], list) or not all(map(_valid_copy, data['copies']))
                or data['floor'] != max([BASE, *(entry['generation'] for entry in data['entries'])])):
            raise ValueError('unknown floor form')
        return data
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError) as error:
        raise FloorError('journal generation floor is unreadable') from error


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _write(runtime: Path, data: dict) -> None:
    # As durable as the refusal journal whose settled events it guards: a floor that a power cut could lose while
    # a settled event survives would admit an older reader. Published before any writer of the form may start.
    durable._replace_law_record(path(runtime), json.dumps(data, indent=2, sort_keys=True) + '\n')


def _settled_on_disk(runtime: Path) -> bool:
    """Whether any seat's refusal journal holds a settled event. A journal that cannot be parsed counts when its
    bytes name the stage, so damage never hides the form."""
    try:
        root = trusted_files.root(runtime)
        seats = list(root.iterdir()) if root.is_dir() else []
    except OSError as error:
        raise FloorError('seat journals could not be listed') from error
    for seat in seats:
        journal = seat / REFUSAL_JOURNAL
        try:
            raw = journal.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            raise FloorError('a refusal journal could not be read') from error
        try:
            events = json.loads(raw).get('events')
            if isinstance(events, list):
                if any(isinstance(event, dict) and event.get('stage') == 'settled' for event in events):
                    return True
                continue
        except (ValueError, AttributeError, RecursionError, UnicodeError):
            pass
        if re.search(rb'"stage"\s*:\s*"settled"', raw):
            return True
    return False


DETECTORS = {1: _settled_on_disk}


def seed(runtime: Path) -> dict:
    """Raise the floor to every generation whose form is already on disk. Caller holds the install lock."""
    data = read(runtime)
    raised = False
    for generation, present in sorted(DETECTORS.items()):
        if generation > data['floor'] and present(runtime):
            data['entries'].append(dict(generation=generation, form=FORMS[generation], by='seed', commit=None,
                                        at=_now()))
            data['floor'] = generation
            raised = True
    if raised:
        _write(runtime, data)
    return data


def raise_for_writer(runtime: Path, generation: int, commit: str | None) -> dict:
    """Persist a writer's generation before it may write. Caller holds the install lock (or its installer does)."""
    data = read(runtime)
    if generation > data['floor']:
        data['entries'].append(dict(generation=generation, form=FORMS.get(generation, f'generation {generation}'),
                                    by='writer', commit=commit, at=_now()))
        data['floor'] = generation
        _write(runtime, data)
    return data


def record_copy(runtime: Path, commit: str, support: Support) -> None:
    """Keep the proved support of a copy put in charge, for a later refusal's way out."""
    if support.reads is None:
        return
    data = read(runtime)
    if any(item['commit'] == commit and {key: item[key] for key in ('reads', 'writes', 'guarded')}
           == support.as_record() for item in data['copies']):
        return  # already recorded as proved: nothing to write
    entry = dict(commit=commit, at=_now(), **support.as_record())
    data['copies'] = [*(item for item in data['copies'] if item['commit'] != commit), entry][-64:]
    _write(runtime, data)


# -- the boundary ----------------------------------------------------------------------------------------


def _is_ancestor(repo: Path | None, older: str, newer: str) -> bool | None:
    """Ancestry read from the checkout (already found), or None when it cannot be read."""
    if repo is None:
        return None
    try:
        done = _git(repo, 'merge-base', '--is-ancestor', older, newer)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(done.returncode)


def _compatible(entry: dict, floor: int) -> bool:
    return Support(entry['reads'], entry['writes'], entry['guarded'], 'recorded').enforces(floor)


def _newest(repo: Path | None, entries: list[dict]) -> list[dict]:
    return [entry for entry in entries
            if not any(other is not entry and _is_ancestor(repo, entry['commit'], other['commit'])
                       for other in entries)]


def way_out(data: dict, floor: int, target: str, repo) -> str:
    """The newest recorded compatible ancestor older than the requested target; failing that, a proved compatible
    copy to sync forward to. Ancestry is read from the checkout and never guessed."""
    repo = _checkout(repo)
    compatible = [entry for entry in data['copies'] if _compatible(entry, floor) and entry['commit'] != target]
    older, unknown = [], False
    for entry in compatible:
        answer = _is_ancestor(repo, entry['commit'], target)
        if answer is None:
            unknown = True
        elif answer:
            older.append(entry)
    newest = _newest(repo, older)
    if len(newest) == 1:
        return f'the newest recorded compatible copy older than the target is {newest[0]["commit"][:12]}'
    words = ('no recorded compatible copy older than the target could be proved without the checkout' if unknown
             and not older else 'no recorded compatible copy is older than the target' if not older else
             'the recorded compatible copies older than the target do not form one line, so none is named')
    forward = [entry for entry in compatible if entry not in older]
    ahead = _newest(repo, forward) if repo is not None else forward[-1:]
    if len(ahead) == 1:
        return f'{words}; sync forward to the proved compatible copy {ahead[0]["commit"][:12]}'
    if ahead:
        return f'{words}; sync forward to one of the proved compatible copies ' + ', '.join(
            entry['commit'][:12] for entry in ahead)
    return f'{words}; no proved compatible copy is recorded, so stay on the running copy or sync a guarded one'


def required(runtime: Path, proposed: Support) -> dict:
    """Seed from disk, and fold in the floor the target would raise as a writer. Caller holds the install lock."""
    data = seed(runtime)
    writes = proposed.writes if proposed.writes is not None else BASE
    return dict(data, floor=max(data['floor'], writes))


def refusal(floor: int, commit: str, support: Support, data: dict, repo) -> str | None:
    """Words for a target that may not be put in charge, or None."""
    if support.enforces(floor):
        return None
    form = FORMS.get(floor, f'generation {floor}')
    return (f'refused before any copy change: this runtime needs a copy that reads journal generation {floor} '
            f'({form}) and enforces it; target {commit[:12]} {support.describe()}; '
            f'{way_out(data, floor, commit, repo)}')


def admit_service(runtime: Path, commit: str | None) -> None:
    """Before this copy's service starts, or restarts: seed from disk, publish what this copy writes, then prove
    that it reads the floor as it now stands. Caller holds the install lock (or the installer starting it does)."""
    seed(runtime)
    floor = raise_for_writer(runtime, WRITES, commit)['floor']
    if not own().enforces(floor):
        raise FloorError(f'this copy reads journal generation {READS}, below the floor {floor} of this runtime')


def doctor(runtime: Path) -> str | None:
    try:
        read(runtime)
    except FloorError:
        return 'journal generation floor is unreadable; no older copy can be proved safe; inspect it before any sync'
    return None


__all__ = ['admit_service', 'BASE', 'FORMS', 'FloorError', 'READS', 'Support', 'WRITES', 'declared', 'doctor', 'of_archive',
           'of_copy', 'of_fact', 'own', 'raise_for_writer', 'read', 'record_copy', 'refusal', 'required', 'seed', 'way_out']

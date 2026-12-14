"""Identity checks for the dormant, two-sided Claude rehearsal."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import subprocess

from .. import check, copy_state, install, release_chain as chain, release_daily_rehearsal as daily
from .. import release_rehearsal as rr, ship
from . import claude_rehearsal as offline, claude_release as releases
from .claude import ClaudeHarness

PROGRAM = offline.PROGRAM


def require(condition, reason):
    if not condition:
        raise rr.Refused(reason)


def subscription(origin):
    pool, _ = check.check_pool(origin, ClaudeHarness())
    require(pool is not None and pool.kind == 'subscription' and pool.config_dir is not None,
            'a declared subscription is required')
    return pool


def recipients(origin, engineering):
    names = [seat.name for seat in origin.seats.values() if seat.role in ('engineer', 'engineering')]
    captain = getattr(getattr(origin, 'release_qualification', None), 'captain', None)
    require(names == [engineering] and engineering in origin.seats and captain in origin.seats and captain != engineering,
            'the two declared rehearsal recipients are not unambiguous')
    return (('engineering', engineering), ('captain', captain))


@dataclass(frozen=True)
class Installation:
    code: rr.Code
    instance: str
    package: str


def _selected(ship):
    selected = copy_state.select(ship.folder)
    require(selected.qd == ship.runtime / 'venv/bin/qd' and not selected.warning and not selected.checkout
            and not selected.first_copy
            and copy_state.valid_fact(selected.fact) and selected.fact.get('proof') == 'good'
            and 'instance' in selected.fact, 'a proved selected installation is required')
    return selected.qd, {key: selected.fact[key] for key in ('commit', 'instance', 'package_digest')}


def installed(origin) -> Installation:
    """LOADED_COPY was captured when install was imported. Reading the current files cannot replace it."""
    qd, fact = _selected(origin)
    root = qd.parent.parent
    require(install.running_from(qd.parent) and install.LOADED_COPY == fact
            and copy_state.loaded_identity(install.__file__, str(root)) == fact,
            'the running copy differs from the installed proof')
    commit = fact['commit']
    try:
        repo = install.source_repo(origin)
        require(rr._git(repo, 'rev-parse', '--verify', commit + '^{commit}').strip() == commit,
                'the installed commit differs')
        tree = rr._git(repo, 'rev-parse', '--verify', commit + '^{tree}').strip()
    except (OSError, subprocess.SubprocessError):
        raise rr.Refused('the installed revision could not be read') from None
    require(chain.OBJECT.fullmatch(tree) and len(tree) == len(commit), 'the installed tree is unknown')
    return Installation(rr.Code('installed', commit, tree, str(root)), fact['instance'], fact['package_digest'])


def disposable(copied, qd, origin: Installation) -> str:
    """The installer proved an import in this copy. Recheck its own marker and package in the same layout."""
    selected, fact = _selected(copied)
    root = selected.parent.parent
    module = Path(install.__file__).resolve().relative_to(Path(origin.code.where).resolve())
    require(str(selected) == qd and fact['commit'] == origin.code.commit
            and fact['instance'] != origin.instance and fact['package_digest'] == origin.package
            and copy_state.loaded_identity(str(root / module), str(root)) == fact,
            'the disposable code differs')
    return fact['instance']


def _digest(value):
    return hashlib.sha256(chain.canonical(value)).hexdigest()


def copy_proof(origin: Installation, instance: str) -> dict:
    return dict(commit=origin.code.commit, tree=origin.code.tree, package=origin.package,
                origin=_digest(origin.instance), disposable=_digest(instance))


@dataclass(frozen=True)
class Entry:
    file_id: tuple[int, int]
    sha256: str


def entry(pin) -> Entry:
    """A bundle pin verifies its whole tree. Additionally hash the executable in that very tree."""
    pin.check_entry()
    before = pin.path.lstat()
    pin.verified()
    digest = pin.sha256
    if pin.bundle is not None:
        with pin.path.open('rb') as stream:
            require(os.path.samestat(before, os.fstat(stream.fileno())), 'the bundle entry changed')
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    after = pin.path.lstat()
    require(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns,
            'the verified executable changed')
    return Entry((before.st_dev, before.st_ino), digest)


@dataclass(frozen=True)
class _Bundle(offline.Artifact):
    entry_sha256: str

    def identity(self):
        return dict(super().identity(), digest_kind='bundle-sha256', manifest_digest=self.digest,
                    executable_sha256=self.entry_sha256)


def bind(origin, digest):
    """The chain and ran use the pin digest. Only the leased process check uses the entry digest."""
    artifact = offline.bind(origin, digest)
    pin = origin.program_pins[offline.PROGRAM]
    if artifact.source == 'retained-pin' and pin.bundle is not None:
        verified = entry(pin)
        require(verified.file_id == artifact.pin.file_id, 'the retained executable changed')
        return _Bundle(**vars(artifact), entry_sha256=verified.sha256)
    return artifact


@dataclass(frozen=True)
class Binding:
    installation: Installation
    pool: ship.Pool
    fence: dict
    fields: dict


def _binding(origin, candidate, look, route) -> Binding:
    """Reconstruct what discovery and the installed process prove now. Never substitute a later batch."""
    current = ship.load(origin.folder)
    pin = current.program_pins[PROGRAM]
    pool = subscription(current)
    require(current.name == origin.name and pin == origin.program_pins[PROGRAM]
            and PROGRAM not in current.program_candidates and pool == subscription(origin),
            'the origin, baseline or subscription changed')
    reader = getattr(releases, 'daily_look', None)
    observed = reader(current.runtime, pin) if reader else None
    require(observed is not None and observed.candidate == candidate and route.program == PROGRAM
            and observed.route == route.name == 'claude-daily'
            and observed.at == observed.current_at == look.at and observed.batch == observed.current_batch
            and observed.day == observed.at.date().isoformat(), 'the original verified discovery is missing')
    proof = installed(current)
    pair = chain.identity_of(route, candidate=chain.Artifact(candidate.version, candidate.sha256),
                             baseline=chain.Artifact(releases._active_version(pin), pin.sha256),
                             code=dict(commit=proof.code.commit, tree=proof.code.tree))
    fence = rr.fence(current)
    fields = dict(program=PROGRAM, batch=observed.batch, look_at=observed.at.isoformat(), identity=pair,
                  receipt=_digest(candidate.receipt()), baseline=_digest([pin.program_path, pin.admission_sha256]),
                  instance=_digest(proof.instance), package=proof.package, fence=fence,
                  subscription=_digest([pool.name, pool.kind, pool.provider, str(pool.config_dir)]))
    return Binding(proof, pool, fence, fields)


def _path(origin, candidate):
    return origin.runtime / rr.EVIDENCE / PROGRAM / daily.FOLDER / candidate.sha256 / 'identity.json'


def _compare(path, binding):
    try:
        saved = chain._read_json(path)
    except (OSError, chain.Unreadable):
        raise rr.Refused('the original rehearsal binding is unavailable') from None
    require(chain._same(saved, binding.fields), 'the original rehearsal binding differs')


def prepare(origin, candidate, look, route):
    """Dispatcher only, inside the original time limit and before FOUND. No claim, timer or recovery write."""
    binding = _binding(origin, candidate, look, route)
    path = _path(origin, candidate)
    try:
        with chain._locked(origin.runtime, PROGRAM) as place:
            require(place is not None, 'the release journal is busy')
            record = chain._read(place, PROGRAM, candidate.sha256)
            if record is None:
                require(not chain._completions_left(place, candidate.sha256), 'the release journal is incomplete')
                folder = daily._private(origin.runtime, rr.EVIDENCE, PROGRAM, daily.FOLDER, candidate.sha256)
                try:
                    chain._durable(folder, path.name, binding.fields, exclusive=True)
                except FileExistsError:
                    pass
            else:
                require(record.stage == chain.FOUND and record.look_at == binding.fields['look_at']
                        and record.version == candidate.version and record.identity in (None, binding.fields['identity']),
                        'the existing rehearsal differs')
            _compare(path, binding)
    except (OSError, chain.Unreadable, chain.Oversized):
        raise rr.Refused('the release journal or rehearsal binding is unavailable') from None
    return binding


def verify(origin, candidate, look, route, claim) -> Binding:
    """Inside the original claim budget, before use and settlement. Read only, including on missing evidence."""
    binding = _binding(origin, candidate, look, route)
    require(claim.stage == chain.REHEARSING and claim.program == PROGRAM
            and claim.digest == candidate.sha256 and claim.version == candidate.version
            and claim.look_at == binding.fields['look_at'] and claim.identity == binding.fields['identity'],
            'the rehearsal claim differs from discovery')
    _compare(_path(origin, candidate), binding)
    return binding


def check_delivery(origin, digest, pairs, *, timed=True):
    """A hold may predate the run. The chain fixes both addressees even before either intent exists."""
    by_label = dict(pairs)
    require(len(pairs) == 2 and dict(recipients(ship.load(origin.folder), by_label.get('engineering'))) == by_label,
            'the rehearsal recipients changed')
    try:
        record = chain.read(origin.runtime, PROGRAM, digest)
    except (OSError, chain.Unreadable):
        raise rr.Refused('the delivery record is unreadable') from None
    require(record is not None, 'the delivery record is missing')
    timing = getattr(record, 'timing', None)
    if timed or timing is not None:
        require(isinstance(timing, dict) and timing.get('recipients') == by_label,
                'the bound delivery recipients or deadline are unavailable')

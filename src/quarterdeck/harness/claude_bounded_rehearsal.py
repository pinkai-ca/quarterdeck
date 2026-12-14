"""Dormant two-sided Claude rehearsal. No registered adapter, daily look, counted run or qualification credit."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import signal
import threading
import time

from .. import daily_live, post, release_chain as chain, release_daily_rehearsal as daily
from .. import release_rehearsal as rr, ship
from . import claude_admission, claude_rehearsal as offline, claude_release as releases
from . import claude_rehearsal_identity as identity, claude_rehearsal_launch as live
from .claude_rehearsal_launch import CASES, PROGRAM, require

CONTRACT = 'claude-ready-v1-q4'
SIDES = ('candidate', 'baseline')
EMPTY = dict.fromkeys(chain.TEARDOWN, 0)
CLEANUP_SECONDS = 60
REPORT_SECONDS = 60


def case_contract():
    require(claude_admission.CONTRACT == 4, 'the qualification contract changed')
    return CONTRACT


def chain_route():
    return chain.Route(PROGRAM, 'claude-daily', CASES, frozenset(CASES), case_contract(), counted=True)


def installed(origin):
    proof = identity.installed(origin)
    return proof.code, proof.package


def now():
    return datetime.now(UTC)


class Expired(BaseException):
    """Cross adapters that catch ordinary failures, while unwinding their normal teardown contexts."""


class Budget:
    """Use the stored first look and actual claim, even after midnight. Never gain time from a clock step."""

    def __init__(self, claim=None, look=None, *, delivery_end=None):
        tick = time.monotonic()
        at = now()
        if delivery_end is None:
            require(look is not None and claim is not None and look <= claim <= at,
                    'the rehearsal clock is inconsistent')
            self.end = min(claim + timedelta(minutes=10), look + timedelta(minutes=30))
        else:
            # A recovered delivery has only its original absolute deadline, never a new claim.
            require(claim is None and look is None and isinstance(delivery_end, datetime)
                    and delivery_end.utcoffset() == timedelta(0), 'the report needs a UTC deadline')
            self.end = min(delivery_end, at + timedelta(seconds=REPORT_SECONDS))
        self.limit = tick + (self.end - at).total_seconds()
        self._cleanup = None

    def _seconds(self, cleanup):
        tick = time.monotonic()
        # Keep any shortening observed on the wall clock, even across a later rollback.
        self.limit = min(self.limit, tick + (self.end - now()).total_seconds())
        return self.limit - tick - (0 if cleanup else CLEANUP_SECONDS)

    def remaining(self, *, cleanup=False):
        seconds = self._seconds(cleanup)
        require(seconds > 0, 'the rehearsal deadline passed')
        return seconds

    def _restore(self, *, cleanup):
        # Do not mask a cut or interrupt mandatory unwinding with a failed time check.
        left = self._seconds(cleanup)
        if not cleanup and left <= 0:
            left += CLEANUP_SECONDS  # the working timer fired, leave the teardown timer running
        signal.setitimer(signal.ITIMER_REAL, max(0, left))

    @contextmanager
    def working(self, *, cleanup=False):
        def expired(*_):
            if self._cleanup is False:
                self._restore(cleanup=True)  # bound unwinding inside a launch or startup
            raise Expired()

        parent = self._cleanup
        require(threading.current_thread() is threading.main_thread(), 'the rehearsal needs the main thread')
        if parent is None:
            require(not any(signal.getitimer(signal.ITIMER_REAL)), 'the rehearsal needs an available deadline timer')
            previous = signal.signal(signal.SIGALRM, expired)
        else:
            require(parent and not cleanup, 'only the work phase may borrow the rehearsal timer')
        try:
            self._cleanup = cleanup
            signal.setitimer(signal.ITIMER_REAL, self.remaining(cleanup=cleanup))
            yield
            self.remaining(cleanup=cleanup)
        except Expired:
            raise rr.Refused('the rehearsal deadline passed') from None
        finally:
            self._cleanup = parent
            if parent is None:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous)
            else:
                self._restore(cleanup=parent)

    @contextmanager
    def readiness(self, deadline):
        require(self._cleanup is False, 'readiness needs the active work timer')
        seconds = min(self.remaining(), deadline - time.monotonic())
        require(seconds > 0, 'the readiness deadline passed')
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
            require(time.monotonic() < deadline, 'the readiness deadline passed')
            self.remaining()
        finally:
            self._restore(cleanup=False)


def recover():
    """No launch or account prerequisite. Leave uncertain scratch for the same owned sweep to settle later."""
    with rr.owned_root(rr.disposable_root()) as root:
        swept = rr.sweep(root)
        require(all(item.get('removed') is True for item in swept), 'prior rehearsal cleanup is unresolved')
        return swept


def _empty(left, expected=EMPTY):
    return left == expected and all(type(value) is int for value in left.values())


def _live_ok(version, copy):
    data = version['live']
    artifact = version['identity']
    return (data.get('held') is None and data.get('server_unproved') is None and data.get('ran_matches') is True
            and data.get('ran') == [artifact.get('manifest_digest', artifact['executable_sha256'])]
            and data.get('executable_sha256') == artifact['executable_sha256'] and data.get('copy') == copy
            and data.get('cases') == {name: dict(verdict='passed') for name in CASES}
            and data.get('teardown') == dict(exit=0, retained=False, not_tested=None)
            and type(data['teardown']['exit']) is int and data['teardown']['retained'] is False
            and _empty(data.get('left')) and type(data.get('inputs')) is int and data['inputs'] == 0
            and data.get('record') == 'absent-unmeasured'
            and (data.get('width'), data.get('height')) == live.SIZE
            and type(data.get('ready_ms')) is int and 0 <= data['ready_ms'] < live.READY_SECONDS * 1000)


class Adapter:
    """One instance per claimed rehearsal. The manual adapter continues to refuse live use."""

    INPUT_LIMIT = 0
    SETTINGS = offline.SETTINGS
    OBSERVATIONS = offline.OBSERVATIONS
    SETTING_OBSERVATIONS = offline.SETTING_OBSERVATIONS
    PREREQUISITES = dict.fromkeys(offline.PREREQUISITES, 'outside the zero-input rehearsal')
    observations = staticmethod(offline.observations)
    incomplete = staticmethod(offline.incomplete)

    def __init__(self, origin, candidate, code, package, claim, budget, *, look, recipients):
        self.origin, self.candidate, self.code, self.claim = origin, candidate, code, claim
        self.budget = budget
        self.look, self.recipients = look, recipients
        self.binding = identity.verify(origin, candidate, look, chain_route(), claim)
        self.installation = self.binding.installation
        require((self.installation.code, self.installation.package) == (code, package),
                'the installation changed at claim')
        self.pool, self.fence = self.binding.pool, self.binding.fence
        self.copies = {}
        self.identities = {}
        self.started = []

    def current(self):
        current = ship.load(self.origin.folder)
        pin = current.program_pins[PROGRAM]
        require(current.name == self.origin.name and pin == self.origin.program_pins[PROGRAM]
                and PROGRAM not in current.program_candidates and live.subscription(current) == self.pool
                and releases.staged_candidate(current.runtime) == self.candidate
                and releases._version_parts(self.candidate.version) > releases._version_parts(releases._active_version(pin))
                and self.candidate.platform == releases._platform(), 'the release pair or subscription differs')
        with releases._directory(current.runtime) as root, releases._state_folder(root) as folder:
            state = releases._read_state(folder.path)
            require(state.result in releases.VERIFIED_RESULTS and state.pending == self.candidate.receipt()
                    and state.error is None and state.used_date == self.claim.look_at[:10],
                    'the current look did not verify this candidate')
        require(identity.verify(current, self.candidate, self.look, chain_route(), self.claim) == self.binding,
                'the discovery, installation or contract changed')
        record = identity.check_delivery(current, self.candidate.sha256, self.recipients,
                                         timed=self.claim.timing is not None)
        require(record == self.claim, 'the rehearsal claim changed')
        return current

    @contextmanager
    def work(self, result):
        with self.budget.working():
            require(all(item.get('removed') is True for item in result.swept), 'prior rehearsal cleanup is unresolved')
            require(not daily.attempted(self.origin.runtime, PROGRAM, self.candidate.sha256), 'prior live attempt')
            self.current()
            require(self.budget.remaining() >= 2 * live.READY_SECONDS, 'insufficient time for both launches')
            yield

    def bind(self, origin, digest):
        bound = identity.bind(origin, digest)
        self.identities[digest] = bound.identity()
        return bound

    def geometry(self, origin):
        self.samples = offline.geometry(origin)
        require(1 <= len(self.samples) <= 3 and len({s.width for s in self.samples}) == len(self.samples)
                and any(s.width == 80 for s in self.samples), 'the offline geometry is incomplete')
        return self.samples

    def startup(self, bundle, sample, place, **kwargs):
        require(self.budget.remaining() >= offline.STARTUP_PATIENCE, 'insufficient time for another offline start')
        return offline.startup(bundle, sample, place, **kwargs)

    def grids(self, result):
        require(tuple(result.versions) == SIDES, 'the two releases are required')
        for side, version in result.versions.items():
            digest = self.claim.identity[side]['digest']
            require(version['identity'] == self.identities[digest], 'the release identity differs')
            require([(r['setting'], r['sample']) for r in version['startup']] ==
                    [(setting.name, asdict(sample)) for setting in self.SETTINGS for sample in self.samples]
                    and all('left' not in row and row.get('verdict') == 'not-reached'
                            for row in version['startup'] if row['setting'] != 'default'),
                    'the offline settings or geometry changed')
            starts = [row for row in version['startup'] if row['setting'] == 'default']
            require(all(row.get('closed') is True and row.get('verdict') == 'passed'
                        and row.get('first_screen') in (*offline.FIRST.values(), 'composer')
                        and row.get('ran') == [digest] and row.get('ran_matches') is True
                        and row.get('removed', {}).get('removed') is True and _empty(row.get('left'))
                        for row in starts), f'{side} offline grid incomplete')

    def pool_sign_in(self, origin):
        return live.signed_in(origin, self.pool.name)

    def alarm_signed_out(self, origin, reading):
        store = post.Store(origin.runtime)
        for spec in origin.seats.values():
            if spec.role in ('systems', 'desk') or spec.name == origin.release_qualification.desk:
                store.new('report', post.SHIP, spec.name, 'Claude rehearsal could not verify the subscription afterwards.')

    def before_launch(self, gate):
        current = self.current()
        require(not rr.sweep_hold() and self.pool_sign_in(current) in daily.VALID_POOL,
                'sweep or subscription preflight failed')
        require(gate.side not in self.started and gate.side == SIDES[len(self.started)], 'unexpected launch')
        rr.recheck(gate.bundle)
        require(self.budget.remaining() >= live.READY_SECONDS, 'insufficient time for another start')
        if not gate.claimed:
            rr._claim(self.origin, gate.result, gate.candidate)
            gate.claimed = True
        self.started.append(gate.side)
        gate.started = True

    def proved(self, side, version):
        return side in self.copies and _live_ok(version, identity.copy_proof(self.installation, self.copies[side]))

    def exercise(self, origin, bundle, reading, *, gate, **kwargs):
        result = gate.result
        self.grids(result)
        if gate.side == 'baseline':
            require(result.held is None and self.proved('candidate', result.versions['candidate'])
                    and result.pool.get('at_use', {}).get('candidate') in daily.VALID_POOL,
                    'the candidate did not pass')
        require(self.budget.remaining() >= live.READY_SECONDS, 'insufficient time for another start')
        require(not rr.sweep_hold(), 'the old sweep is not quiet')
        state = self.pool_sign_in(self.current())
        result.pool.setdefault('before', state)
        require(state in daily.VALID_POOL, 'the selected subscription is unavailable')
        reading.update(contract=CONTRACT, pool=sha256(self.pool.name.encode()).hexdigest(),
                       claim_at=self.claim.spend['rehearsal']['at'], look_at=self.claim.look_at)
        return live.exercise(self, bundle, reading, gate=gate, **kwargs)

    def invoke(self, origin, program, root, *, exercise, artifact, discovered=False):
        # The lease stages the stable pin and the selected subscription. The exercise alone stages a flat candidate.
        require(callable(exercise) and program == PROGRAM and origin is self.origin, 'a fixed exercise is required')
        run = daily_live.invoke(origin, program, root, exercise=exercise, pool_name=self.pool.name)
        require(not run.not_tested_tonight, 'the leased launch was skipped')
        return run

    def validate(self, result):
        """Both sides must pass before serialization. The chain's comparison labels alone cannot show this."""
        self.grids(result)
        require(result.live is True and result.input_limit == result.paid_turns == 0
                and self.started == list(SIDES) and result.code == asdict(self.code)
                and daily._pool_proved(result.pool), 'the zero-input launch or subscription evidence is incomplete')
        require(rr.fence(self.origin) == self.fence and result.fence.get('unchanged') is True
                and result.cleanup.get('after') == []
                and _empty(result.cleanup.get('left'), dict(EMPTY, swept_after=0)), 'cleanup or origin unproved')
        current = self.current()
        for side, version in result.versions.items():
            reading = version['live']
            require(reading.get('contract') == CONTRACT
                    and reading.get('pool') == sha256(self.pool.name.encode()).hexdigest()
                    and reading.get('claim_at') == self.claim.spend['rehearsal']['at']
                    and reading.get('look_at') == self.claim.look_at and self.proved(side, version),
                    f'{side} launch or idle composer unproved')
            require(identity.bind(current, self.claim.identity[side]['digest']).identity() == version['identity'],
                    'the verified release changed')
        self.budget.remaining(cleanup=True)


@contextmanager
def _settlement(adapter, result, *, deadline=None):
    """One timer for both recipients, readback and final validation, even for a held run."""
    try:
        if result is None:
            require(deadline is not None, 'report recovery needs the original deadline')
        elif deadline is None:
            require(getattr(adapter.claim, 'timing', None) is None, 'the delivery deadline is missing')
        timer = Budget(delivery_end=adapter.budget.end if deadline is None else deadline)
        if result is not None:
            timer.end = min(timer.end, adapter.budget.end)
            timer.limit = min(timer.limit, adapter.budget.limit)
        with timer.working(cleanup=True):
            if result is not None and deadline is not None:
                current = chain.read(adapter.origin.runtime, PROGRAM, adapter.candidate.sha256)
                check = getattr(chain, 'delivery_claim', None)
                require(check and check(adapter.claim, current, deadline) is True, 'the delivery claim differs')
                adapter.claim = current
                timer.remaining(cleanup=True)
            yield
            if result is not None and result.held is None:
                timer.remaining(cleanup=True)
                adapter.validate(result)
    except rr.Refused as error:
        raise chain.Declined(f'rehearsal report settlement held: {error}') from None


@contextmanager
def _checked_settlement(origin, digest, recipients, adapter, result, *, deadline=None):
    """Check both labels inside the original timer. Recovery needs only the digest and the addressees."""
    with _settlement(adapter, result, deadline=deadline):
        identity.check_delivery(origin, digest, recipients, timed=deadline is not None)
        if result is not None and result.held is None:
            adapter.validate(result)
        yield
        identity.check_delivery(origin, digest, recipients, timed=deadline is not None)


def enter(origin, *, candidate, look, engineering, attempting, bounded=False, found=None, limit=None, source=None):
    """The bounded dispatcher supplies its exact FOUND snapshot and original monotonic ceiling."""
    if attempting:
        return chain.Step('deferred')
    require(isinstance(candidate, releases.Candidate) and isinstance(look, chain.Look),
            'a verified candidate and original look are required')
    record = chain.read(origin.runtime, PROGRAM, candidate.sha256)
    if bounded:
        if (record is None or record != found or record.stage != chain.FOUND or record.timing is None
                or source is None or limit is None or time.monotonic() >= limit):
            return chain.Step('changed', record)
    elif record and record.stage == chain.REHEARSING:
        if chain._owner_state(record.owner, chain.current_owner(), chain.process_start) == 'alive':
            return chain.Step('busy', record)
        recover()
    elif record and record.stage == chain.HELD and record.hold['stage'] in chain.REHEARSAL_HOLDS:
        recover()
    pin = origin.program_pins[PROGRAM]
    route = chain_route()
    cand = chain.Artifact(candidate.version, candidate.sha256)
    base = chain.Artifact(releases._active_version(pin), pin.sha256)
    recipients = identity.recipients(origin, engineering)
    require(identity.recipients(ship.load(origin.folder), engineering) == recipients,
            'the rehearsal recipients changed before claim')
    if bounded:
        # Stop the preflight timer before the chain starts its claim and delivery timers.
        with Budget(delivery_end=chain.rehearsal_deadline(found)).working(cleanup=True):
            proof = identity.verify(origin, candidate, look, route, found, stage=chain.FOUND)
            if (identity.check_delivery(origin, candidate.sha256, recipients) != found
                    or time.monotonic() >= limit):
                return chain.Step('changed', found)
            code, package = proof.installation.code, proof.installation.package
    else:
        code, package = installed(origin)
    adapter = None
    claimed = None

    def journal_time():
        # advance samples this clock under the claim lock, with FOUND still on disk.
        # Keep that instant, so a changed spend timestamp cannot grant another budget.
        nonlocal claimed
        if adapter is None and chain.read(origin.runtime, PROGRAM, candidate.sha256) == found:
            # Only compare the small discovery row here. Verify the bytes outside the lock on both sides.
            with releases._directory(origin.runtime) as root, releases._state_folder(root) as folder:
                require(releases._read_state(folder.path) == source, 'the discovery changed before claim')
            tick = time.monotonic()
            require(tick < limit, 'the original rehearsal window ended before claim')
            at = now()
            claimed = at, tick
            return at
        return now()

    def run(bound, baseline):
        nonlocal adapter
        claim = chain.read(origin.runtime, PROGRAM, bound.digest)
        original = datetime.fromisoformat(claim.look_at)
        require(claim.stage == chain.REHEARSING and original == look.at,
                'the original daily look or claim differs')
        try:
            at = datetime.fromisoformat(claim.spend['rehearsal']['at'])
            budget = Budget(at, original)
            if bounded:
                require(claimed is not None and claimed[0] == at and claim.timing == found.timing
                        and claim.identity == found.identity and claim.look_at == found.look_at,
                        'the bounded rehearsal claim changed')
                budget.limit = min(budget.limit, limit, claimed[1] + chain.REHEARSAL_SECONDS)
            # Include both sweeps, teardown and the evidence writes outside Adapter.work.
            with budget.working(cleanup=True):
                adapter = Adapter(origin, candidate, code, package, claim, budget, look=look, recipients=recipients)
                return rr.rehearse(origin, PROGRAM, bound.digest, baseline.digest, live=True, rehearsal=adapter,
                                   invoke=adapter.invoke, code=code)
        except rr.Refused as error:
            raise chain.Declined(f'{error} (rehearsal completion or cleanup unproved)') from None

    def settlement(result, *, deadline=None):
        return _checked_settlement(origin, candidate.sha256, recipients, adapter, result, deadline=deadline)

    options = dict(bounded=True, now=journal_time) if bounded else {}
    return daily.enter(origin.runtime, route, candidate=cand, baseline=base, code=dict(commit=code.commit, tree=code.tree),
                       look=look, run=run, contract=case_contract, recipients=recipients, attempting=False,
                       settlement=settlement, **options)

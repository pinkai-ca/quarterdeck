"""One campaign record and an exact eligibility receipt for program qualification."""

from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
import hashlib
import json
import os
import re
import stat

from . import daily_live, record_owner, release_discovery as discovery
from .ship import ShipError

STARTUP_READ_BYTES = 4 * 1024 * 1024
SAVED_EVIDENCE_BYTES = 256 * 1024
LABEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}')
SHA256 = re.compile(r'[a-f0-9]{64}')
FIXED_PREFIX = 'fixed-qualification-'
REVIEWED_STATE = re.compile(r'reviewed-attempt-([1-9][0-9]*)\.json')
# A held state's reason, from this closed set alone; null stays valid, as every state before them has it. The first
# specific failure of an attempt stands; a new attempt starts with none. Only fixed words: no output, message or repr.
CASE_UNKNOWN, OVERSIZED, PROVISIONAL = 'case outcome unknown', 'baseline record oversized', 'outcome not recorded'
STAGE_REASONS = {  # daily_live.STAGES, each in the words the state keeps
    'no-pool': 'no compatible pool', 'root': 'stopped at root', 'copy': 'stopped at copy',
    'pool-changed': 'check pool changed', 'setup': 'stopped at setup', 'pool-staging': 'stopped at pool staging',
    'fence': 'stopped at fence', 'stable-bundle': 'stopped at stable bundle',
    'candidate': 'stopped at candidate installation', 'framework': 'stopped at framework installation',
    'private-roots': 'stopped at private roots', 'server': 'stopped at private server',
    'home': 'private home not in place', 'exercise': 'exercise did not finish', 'check': 'check did not finish',
}
DRIVER_EARLY, PREPARATION, DRIVER_LATE = ('driver failed before first case', 'case preparation failed',
                                          'driver failed after cases')
REFUSED, RETAINED, INCOMPLETE, UNCONFIRMED = ('refused before throwaway', 'throwaway retained', 'cases incomplete',
                                              'teardown unconfirmed')
REASONS = frozenset({CASE_UNKNOWN, OVERSIZED, PROVISIONAL, *STAGE_REASONS.values(), DRIVER_EARLY, PREPARATION,
                     DRIVER_LATE, REFUSED, RETAINED, INCOMPLETE, UNCONFIRMED})


class Held(ShipError):
    """Qualification cannot establish the required evidence."""


class StartupOversized(Held):
    def __init__(self):
        super().__init__('baseline record oversized')


@dataclass(frozen=True)
class Release:
    program: str
    publisher: str
    version: str
    platform: str
    manifest_digest: str
    bundle_digest: str
    contract: str
    route: str

    def __post_init__(self):
        for name in ('program', 'publisher', 'version', 'platform', 'route'):
            if not LABEL.fullmatch(getattr(self, name)):
                raise ValueError(f'invalid release {name}')
        for name in ('manifest_digest', 'bundle_digest', 'contract'):
            if not SHA256.fullmatch(getattr(self, name)):
                raise ValueError(f'invalid release {name}')


@dataclass(frozen=True)
class State:
    release: dict
    required: list
    used_date: str | None = None
    failures: int = 0
    result: str = ''
    reserved: str | None = None
    teardown_pending: bool = False
    reason: str | None = None
    measurement_contract: str | None = None
    cases: dict = field(default_factory=dict)
    pool_route: dict | None = None


@contextmanager
def _campaign(runtime, release, campaign, *, create=False, fixed=False):
    if not LABEL.fullmatch(campaign):
        raise ValueError('invalid release campaign')
    with discovery.directory(runtime) as runtime_folder:
        with discovery.directory(runtime_folder.path / 'program-releases', 0o700,
                                 create=create) as parent:
            with discovery.directory(parent.path / release.program, 0o700,
                                     create=create) as program:
                name = f'{FIXED_PREFIX if fixed else "qualification-"}{campaign}'
                with discovery.directory(program.path / name, 0o700, create=create) as folder:
                    yield folder


def reviewed_state_name(ordinal):
    return f'reviewed-attempt-{ordinal}.json'


def _load_state(folder, name, reviewed_sha256=None):
    try:
        fd = discovery.owned_file(folder.path / name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    if len(raw) > discovery.METADATA_BYTES:
        raise Held('qualification state oversized')
    if reviewed_sha256 is not None and hashlib.sha256(raw).hexdigest() != reviewed_sha256:
        raise Held('the fixed state differs from the reviewed bytes')
    return State(**json.loads(raw))


def _read(folder, release, cases, measurement_contract=None, *, optional=False, legacy=False, pool_route=None,
          reviewed_sha256=None, name='state.json'):
    state = _load_state(folder, name, reviewed_sha256)
    if state is None:
        if optional:
            return None
        return State(asdict(release), list(cases), measurement_contract=measurement_contract, pool_route=pool_route)
    if legacy:
        if state.measurement_contract != measurement_contract:
            return None
        if isinstance(state.release, dict) and state.release.get('bundle_digest') != release.bundle_digest:
            return None
    return _checked_state(state, release, cases, measurement_contract, pool_route)


def _checked_state(state, release, cases, measurement_contract, pool_route):
    if (state.release != asdict(release) or state.required != list(cases)
            or state.measurement_contract != measurement_contract or state.pool_route != pool_route
            or not isinstance(state.cases, dict) or not state.cases.keys() <= set(cases)
            or state.reserved is not None and state.reserved not in cases
            or state.used_date is not None and discovery.used_day(state.used_date) is None
            or state.reason is not None and (type(state.reason) is not str or state.reason not in REASONS)
            or type(state.teardown_pending) is not bool
            or type(state.failures) is not int or not 0 <= state.failures <= 6
            or state.result not in ('', 'deferred', 'attempting', 'held', 'passed')):
        raise Held('qualification state belongs to different evidence')
    return state


def _fixed_key(release, pool_route=None):
    # A single component with room for the directory prefix, under both the label and filesystem bounds.
    key = f'{release.bundle_digest}:{release.contract}'
    if pool_route is not None:
        key += ':' + json.dumps(pool_route, sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest()


def route_scope(pool):
    from .provenance import provider_route

    return dict(name=pool.name, route=provider_route(pool), kind=pool.kind, paid_by_key=pool.paid_by_key)


def _legacy_state(runtime, release, campaign, cases, contract):
    for key in dict.fromkeys((f'artifact-{release.bundle_digest}', campaign)):
        try:
            with _campaign(runtime, release, key, fixed=True) as folder:
                if state := _read(folder, release, cases, contract, optional=True, legacy=True):
                    return state
        except FileNotFoundError:
            continue
    return None


def joined_startup(seat):
    """Read within the normal owned launch join, then check the join stayed put."""
    launch, pane = seat.launched(), seat.pane()
    if launch is None or pane is None:
        raise Held('baseline launch unavailable')
    record = seat.record()
    if record is None:
        raise Held('baseline record pending')
    if (not record.is_relative_to(seat.home) or record.resolve() != record.absolute()
            or record_owner.pinned_reader(seat, record) != seat.harness.name):
        raise Held('baseline record ownership unproved')
    raw = startup_record(record)
    current = seat.pane()
    if (launch != seat.launched() or current is None or (pane.id, pane.pid) != (current.id, current.pid)
            or record != seat.record()):
        raise Held('baseline launch or record changed')
    return raw


def startup_record(path):
    """Read a stable startup record within its own bound, without retaining it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
            raise Held('baseline record unavailable')
        if before.st_size > STARTUP_READ_BYTES:
            raise StartupOversized()
        raw = stream.read(STARTUP_READ_BYTES + 1)
        if len(raw) > STARTUP_READ_BYTES:
            raise StartupOversized()
        after = path.lstat()
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            raise Held('baseline record changed during reading')
    return raw


def _evidence(value):
    if not isinstance(value, bytes) or len(value) > SAVED_EVIDENCE_BYTES:
        raise Held('case evidence exceeded its saved bound')
    return {'sha256': hashlib.sha256(value).hexdigest(), 'bytes': len(value)}


def _check_pin(ship, release):
    pin = ship.artifact(release.program, release.bundle_digest)
    if pin is None:
        raise Held('qualification requires the exact declared artifact')
    pin.verified()
    return pin


def _cases(cases):
    names = tuple(cases)
    if (not names or len(names) > 128 or not all(LABEL.fullmatch(name) for name in names)
            or len(set(names)) != len(names)):
        raise ValueError('invalid qualification cases')
    return names


def qualify(origin, scratch, release, campaign, cases, measure, *, prepare=None, now=None, qd=None):
    """Exercise generated cases in a campaign that grants no launch eligibility."""
    def driver(*args):
        return nullcontext((prepare, measure))

    return _run(origin, scratch, release, campaign, cases, driver, now=now, qd=qd)


def qualify_fixed(origin, scratch, release, campaign, *, now=None, qd=None, pool=None, claimed_day=None,
                  discovered=None, consume=None, initial_only=False, reviewed_attempt=None, publish=None):
    """Use only the registered adapter's fixed driver and case contract.

    A publisher batch that has already claimed its day passes that day (``claimed_day``) and the verified bundle
    it staged (``discovered``): the attempt then belongs to that claim, at most one a day, and never defers again.
    ``consume`` is called once the attempt is due and before its claim is written: a one-use authorization that
    must be spent, durably, before the native attempt. Nothing calls it when no attempt begins.
    """
    from .harness.release_sources import qualification_suite

    suite = qualification_suite(release.program)
    if suite is None or (contract := suite.contract()) != release.contract:
        raise Held('fixed qualification contract is unavailable or changed')
    if (claimed_day is None) != (discovered is None) or discovered is not None and pool is not None:
        raise Held('a discovered candidate is qualified only inside its own claimed batch')
    if consume is not None and claimed_day is None:
        raise Held('a one-use authorization is spent only inside a claimed batch')
    if initial_only and consume is None:
        raise Held('a reviewed initial claim needs a one-use authorization')
    if reviewed_attempt is not None and (type(reviewed_attempt) is not int or reviewed_attempt < 3
                                         or not initial_only or publish is None):
        raise Held('a reviewed successor needs its own initial claim and publication')
    if discovered is not None:
        suite.require_discovered(origin, release, discovered)
    elif pool is None:
        suite.require_origin(origin, release)
    else:
        suite.require_origin(replace(origin, pools={pool: origin.pool(pool)}), release)
    if not LABEL.fullmatch(campaign):
        raise ValueError('invalid release campaign')
    return _run(origin, scratch, release, campaign, suite.CASES, suite.driver,
                measurement_contract=contract, now=now, qd=qd, pool=pool, claimed_day=claimed_day,
                discovered=discovered, consume=consume, initial_only=initial_only, reviewed_attempt=reviewed_attempt,
                publish=publish, private_screen=getattr(suite, 'PRIVATE_SCREEN', False))


def _batch_claim(day, consume=None):
    """The claim a publisher batch already made for ``day``: one attempt that day, recorded before it starts."""
    def claim(state, now, write):
        used = discovery.used_day(state.used_date)
        if discovery.used_day(day) is None or used is not None and used >= discovery.used_day(day):
            return None
        if consume is not None:
            consume()  # spent before the claim: a stop between the two loses the authorization, never repeats it
        claimed = replace(state, used_date=day, result='attempting', failures=min(state.failures + 1, 6))
        write(claimed)
        return claimed
    return claim


_SCREEN = 'first-composer-screen.json'
_SCREEN_LIMIT = 64 * 1024


def _publish_screen(folder, projection=None):
    """Under the campaign lock. A complete staged observation survives interrupted publication."""
    final = folder / _SCREEN
    ready = folder / ('.' + _SCREEN + '.ready')
    try:
        if os.path.lexists(final):
            return
        if not os.path.lexists(ready):
            if projection is None:
                return
            fields = dict(format=1, source='final-door-read', phase='composer-wait', **projection)
            if len(json.dumps(fields)) + 1 > _SCREEN_LIMIT:
                fields = dict(format=1, source='final-door-read', phase='composer-wait', withheld=True)
            discovery.write_record(folder, ready.name, fields)
        with os.fdopen(discovery.owned_file(ready, os.O_RDONLY), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not 0 < info.st_size <= _SCREEN_LIMIT or info.st_nlink != 1:
                return
        ready.rename(final)
    except Exception:
        pass  # no retry of the probe or change to the verdict on a storage fault


def _save_failure(folder, diagnostic, observer, name, error, *, private_screen):
    if os.path.lexists(folder / diagnostic):
        return
    try:
        fields = observer(name, error)
        if private_screen:
            _publish_screen(folder, getattr(observer, 'private_screen', None))
        discovery.write_record(folder, diagnostic, fields)
    except (OSError, ValueError, TypeError):
        pass  # diagnostic storage cannot replace the case failure or change its hold


def _run(origin, scratch, release, campaign, cases, driver, *, measurement_contract=None, now=None, qd=None, pool=None,
         claimed_day=None, discovered=None, consume=None, initial_only=False, reviewed_attempt=None, publish=None,
         private_screen=False):
    if getattr(origin, 'local_engines', ()):
        from . import check, harness
        scope = origin if pool is None else replace(origin, pools={pool: origin.pool(pool)})
        if check.lent(scope, harness.get(release.program)):
            raise Held(check.LENT)  # before the campaign, day claim or one-use authorization
    names = _cases(cases)
    now = (now or datetime.now(UTC)).astimezone(UTC)
    fixed = measurement_contract is not None
    route = route_scope(origin.pool(pool)) if pool is not None else None
    key = _fixed_key(release, route) if fixed else campaign
    state_name = 'state.json' if reviewed_attempt is None else reviewed_state_name(reviewed_attempt)
    diagnostic = ('first-failure.json' if reviewed_attempt is None
                  else f'{state_name.removesuffix(".json")}-first-failure.json')
    with _campaign(origin.runtime, release, key, create=True, fixed=fixed) as folder:
        with discovery.poll_lock(folder.path / 'poll.lock') as owned:
            if not owned:
                return 'busy'
            if fixed and private_screen:
                _publish_screen(folder.path)  # finish an interrupted rename without another seat read
            state = _read(folder, release, names, measurement_contract, pool_route=route, optional=initial_only,
                          name=state_name)
            if initial_only and (state is not None or reviewed_attempt is None and
                                 _legacy_state(origin.runtime, release, campaign, names, measurement_contract) is not None):
                raise Held('the current fixed campaign already has a claim')
            if state is None:
                state = State(asdict(release), list(names), measurement_contract=measurement_contract, pool_route=route)
            if not initial_only and fixed and pool is None and state.used_date is None and state.result == '':
                legacy = _legacy_state(origin.runtime, release, campaign, names, measurement_contract)
                if legacy is not None:
                    discovery.write_state(folder.path, legacy)
                    state = legacy

            def save(next_state):
                nonlocal state
                if reviewed_attempt is None:
                    discovery.write_state(folder.path, next_state)
                else:
                    discovery.write_record(folder.path, state_name, asdict(next_state))
                state = next_state

            if route is not None:
                # Named routes are requested explicitly for a promoted artifact. The date records the attempt.
                if state.reserved is not None or state.teardown_pending or state.result == 'attempting':
                    return 'unresolved'
                if state.result in ('held', 'passed'):
                    return state.result
                if state.failures or state.cases:
                    return 'unresolved'
                save(replace(state, used_date=now.date().isoformat(), result='attempting', failures=1, reason=None))
            elif state.reserved is not None or state.teardown_pending:
                # An attempt cut short: it holds, naming what it left open unless it already named its failure.
                save(replace(state, result='held', reason=state.reason
                             or (CASE_UNKNOWN if state.reserved is not None else UNCONFIRMED)))
                return 'held'
            elif state.result == 'passed':
                return 'passed'
            elif (discovery.claim_day if claimed_day is None else _batch_claim(claimed_day, consume))(
                    state, now, lambda claim: save(replace(claim, reason=None) if claim.result == 'attempting'
                                                   else claim)) is None:
                return 'deferred'  # a new attempt never carries the last one's reason

            stop = {}  # daily_live.invoke's first failure, as (stage, class), told before its teardown

            def stopped_at(stage, kind):
                stop.update(stage=stage, kind=kind)

            def note(reason):
                """The attempt's first specific failure, kept once; storage that fails never masks the failure."""
                if state.reason is None:
                    try:
                        save(replace(state, reason=reason))
                    except (OSError, ValueError, TypeError):
                        pass

            def exercise(copied, tmux, executable, env):
                entered = False
                try:
                    with driver(copied, tmux, release, executable, env) as (prepare, measure, *diagnostics):
                        entered = True
                        for name in names:
                            if name in state.cases:
                                continue
                            try:
                                if prepare is not None:
                                    prepare(name, copied, tmux, executable, env)
                                save(replace(state, reserved=name))
                                observed = _evidence(measure(name, copied, tmux, executable, env))
                            except BaseException as error:
                                if state.reserved == name:
                                    reason = OVERSIZED if isinstance(error, StartupOversized) else CASE_UNKNOWN
                                    save(replace(state, result='held', reason=state.reason or reason))
                                else:
                                    note(PREPARATION)
                                if fixed and diagnostics:
                                    _save_failure(folder.path, diagnostic, diagnostics[0], name, error,
                                                  private_screen=private_screen)
                                raise
                            save(replace(state, reserved=None, cases={**state.cases, name: observed}))
                except BaseException:
                    note(DRIVER_LATE if entered else DRIVER_EARLY)
                    raise

            def teardown(removed):
                outcome = 'attempting' if route is not None and removed else 'held'
                # The reason is written with the held result, so a cut after this write still names it.
                reason = state.reason
                if reason is None and outcome == 'held':
                    reason = (STAGE_REASONS.get(stop.get('stage')) or (None if removed else RETAINED)
                              or (INCOMPLETE if set(state.cases) != set(names) else PROVISIONAL))
                save(replace(state, result=outcome, teardown_pending=not removed, reason=reason))

            try:
                if discovered is None:
                    pin = _check_pin(origin, release)
                else:
                    pin = discovered
                    if pin.sha256 != release.bundle_digest:
                        raise Held('the discovered bundle is not the release under qualification')
                    pin.verified()
                save(replace(state, teardown_pending=True))
                run = daily_live.invoke(origin, release.program, scratch, qd, exercise=exercise,
                                        after_teardown=teardown, artifact=pin, stopped_at=stopped_at,
                                        **({'pool_name': pool} if pool else {}),
                                        **({'discovered': True} if discovered is not None else {}))
            except (OSError, ShipError):
                outcome = replace(state, result='held',
                                  reason=_kept(state.reason) or STAGE_REASONS.get(stop.get('stage')) or REFUSED)
                if reviewed_attempt is not None:
                    publish(folder, state_name, asdict(outcome))
                else:
                    save(outcome)
                return 'held'
            _log_home(origin, release.program, run)
            passed = run.exit_code == 0 and run.retained is None and set(state.cases) == set(names)
            outcome = replace(state, result='passed' if passed else 'held', teardown_pending=run.retained is not None,
                              failures=0 if passed else state.failures,
                              reason=None if passed else _kept(state.reason) or _run_reason(run, state, names))
            if reviewed_attempt is not None:
                publish(folder, state_name, asdict(outcome))
                return outcome.result
            save(outcome)
            return state.result


def _kept(reason):
    """An attempt's own specific reason, if it has one: the provisional word written at teardown is not one."""
    return None if reason == PROVISIONAL else reason


def _run_reason(run, state, names) -> str:
    """Why a finished invocation did not pass, in fixed words, when its attempt named nothing more specific."""
    stage = getattr(run, 'stopped', None)
    if stage in STAGE_REASONS:
        return STAGE_REASONS[stage]
    home = getattr(run, 'home', None)
    if isinstance(home, dict) and 'not private' in home.values():
        return STAGE_REASONS['home']
    if getattr(run, 'retained', None) is not None:
        return RETAINED
    if set(state.cases) != set(names):
        return INCOMPLETE if getattr(run, 'exit_code', None) == 0 else STAGE_REASONS['exercise']
    return STAGE_REASONS['exercise']


def _log_home(origin, program, run) -> None:
    """The qualification's private-home verdicts, by stage, in fixed words, into the service's log, with where its
    first failure stopped it and that failure's class (daily_live.STAGES, daily_live.FAILURE_CLASSES), never more: its
    saved state keeps its own format, and a 'not private' stage has already made the run fail (daily_live.invoke)."""
    from .servicectl import append_log
    stage, kind = getattr(run, 'stopped', None), getattr(run, 'stopped_class', None)
    try:
        append_log(origin.runtime, 'qualification-home', program=program, home=getattr(run, 'home', None),
                   operator_home=bool(getattr(run, 'operator_home', False)),
                   stage=stage if stage in daily_live.STAGES else None,
                   failure=kind if kind in daily_live.FAILURE_CLASSES else None)
    except OSError:
        pass


def _passing(state, names):
    if (state is None or state.result != 'passed' or state.reserved is not None or state.teardown_pending
            or set(state.cases) != set(names)):
        return None
    for evidence in state.cases.values():
        if (not isinstance(evidence, dict) or set(evidence) != {'sha256', 'bytes'}
                or not isinstance(evidence['sha256'], str) or not SHA256.fullmatch(evidence['sha256'])
                or type(evidence['bytes']) is not int or not 0 <= evidence['bytes'] <= SAVED_EVIDENCE_BYTES):
            return None
    return {'release': state.release, 'cases': state.cases}


def _reviewed_states(folder):
    return sorted(name for name in os.listdir(folder.path) if REVIEWED_STATE.fullmatch(name))


def reviewed_history(runtime, release, campaign):
    """Find spent campaign evidence and complete passes for this exact artifact across contracts."""
    found = set()
    passed = False
    with (discovery.directory(runtime) as base,
          discovery.directory(base.path / 'program-releases', 0o700) as parent,
          discovery.directory(parent.path / release.program, 0o700) as program):
        for directory in os.listdir(program.path):
            key = directory.removeprefix(FIXED_PREFIX)
            if directory == key or not LABEL.fullmatch(key):
                continue
            with discovery.directory(program.path / directory, 0o700) as folder:
                for name in ['state.json', *_reviewed_states(folder)]:
                    state = _load_state(folder, name)
                    if (state is None or state.pool_route is not None
                            or not isinstance(state.release, dict)
                            or state.release.get('bundle_digest') != release.bundle_digest):
                        continue
                    historical = Release(**state.release)
                    if historical != replace(release, contract=historical.contract):
                        continue
                    if key != _fixed_key(historical) and (name != 'state.json'
                            or key not in (f'artifact-{historical.bundle_digest}', campaign)):
                        continue
                    names = _cases(state.required)
                    _checked_state(state, historical, names, historical.contract, None)
                    if match := REVIEWED_STATE.fullmatch(name):
                        ordinal = int(match[1])
                        if ordinal < 3 or ordinal in found:
                            raise Held('the reviewed fixed history has a forked ordinal')
                        found.add(ordinal)
                    passed = passed or _passing(state, names) is not None
    return found, passed


def retained_receipt(ship, release, campaign, *, pool=None):
    """Read the exact saved qualification against the current fixed case driver."""
    from .harness.release_sources import qualification_suite

    suite = qualification_suite(release.program)
    if suite is None:
        return None
    try:
        contract = suite.contract()
        if contract != release.contract:
            return None
        names = _cases(suite.CASES)
        if not LABEL.fullmatch(campaign):
            return None
        route = route_scope(pool) if pool is not None else None
        try:
            with _campaign(ship.runtime, release, _fixed_key(release, route), fixed=True) as folder:
                state = _read(folder, release, names, contract, optional=True, pool_route=route)
                if receipt := _passing(state, names):
                    return receipt
                if route is None:
                    for name in _reviewed_states(folder):
                        reviewed = _read(folder, release, names, contract, optional=True, name=name)
                        if receipt := _passing(reviewed, names):
                            return receipt
        except FileNotFoundError:
            state = None
        if state is None and pool is None:
            state = _legacy_state(ship.runtime, release, campaign, names, contract)
        return _passing(state, names)
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return None


def admitted(ship, release, campaign):
    """Require a currently verified artifact as well as its qualification receipt."""
    receipt = retained_receipt(ship, release, campaign)
    if receipt is None:
        return None
    try:
        _check_pin(ship, release)
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return None
    return receipt

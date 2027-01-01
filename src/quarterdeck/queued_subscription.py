"""One subscription selection carried by a counted fresh start, never a second move."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import pool_plan, post, quota, request_queue, subscription_choice, tended_access
from .ship import ShipError


_DISPATCH = ContextVar('queued_subscription', default=None)
CHANGED = 'the queued subscription or its counted start changed before retirement'


def _require(condition):
    if not condition:
        raise ShipError(CHANGED)


def _counted(data, meta):
    # The service itself proves the full counted binding at dispatch, including
    # older filings that carry the expected handoff without an attempt id.
    return (data['kind'] == 'refresh' or data['kind'] == 'relaunch' and data.get('resume') is False
            and data.get('program_pin') is None and isinstance(meta.get('expected_handoff'), str)
            and bool(meta['expected_handoff']))


def _waiting(runtime, name):
    """Read in dispatch order. Unreadable evidence grants no exception."""
    for path in request_queue.arrival_paths(runtime):
        if path is None:
            continue
        data = request_queue.load(path)
        if data.get('seat') != name:
            continue
        meta = request_queue.metadata(path)
        if 'terminal' not in meta:
            request_queue.created(path, meta)
            yield path, data, meta


def pair(service, path, data, meta, *, automatic=None):
    """One earlier live selection and the next counted request, or that selection alone at a crew gate."""
    if automatic is None and data['kind'] != 'select' and not _counted(data, meta):
        return None
    name = automatic.name if automatic else data.get('seat')
    if not isinstance(name, str):
        return None
    try:
        waiting = _waiting(service.runtime, name)
        first = next(waiting, None)
        if not first or first[1]['kind'] != 'select':
            return None
        selection, move, recorded = first
        origin = move.get('origin', recorded.get('select_origin'))
        if (not origin or not isinstance(move.get('pool'), str) or 'counted_move' in recorded
                or request_queue.earlier_waiting(service.runtime, selection, move) is not None):
            return None
        fresh = filing = None
        if automatic is None:
            second = next(waiting, None)
            if not second or (path, data, meta) not in (first, second):
                return None
            fresh, start, state = second
            if (not _counted(start, state) or request_queue.claimed(fresh) is not False
                    or fresh.with_suffix('.done').exists()
                    or request_queue.earlier_waiting(service.runtime, fresh, start) != 'earlier'):
                return None
            filing = fresh.read_text()
        if any(automatic is not None or item['kind'] == 'select' for _, item, _ in waiting):
            return None  # ordinary supersession and earlier work keep their turn
        service.refresh_ship()
        seat = automatic or service.seat(name)
        candidate = Selection(service, selection, selection.read_text(), recorded, fresh, filing, origin)
        candidate.check(seat)
        return candidate
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return None


@contextmanager
def automatic(service, seat, request):
    """Only a counted crew gate owned by the service may take a waiting move."""
    selection = None
    if service is not None and request is not None:
        selection = pair(service, None, None, None, automatic=seat)
    with dispatch(selection), counted(seat, None, request.id if request else None):
        yield selection


@contextmanager
def dispatch(selection):
    token = _DISPATCH.set(selection)
    try:
        yield
    finally:
        _DISPATCH.reset(token)
        if selection:
            selection.finish()


@contextmanager
def counted(seat, path, order):
    """Only the counted act itself may exclude the paired selection, including on its final check."""
    selection = _DISPATCH.get()
    if selection is None or selection.fresh != path:
        yield
        return
    _require(selection.order in (None, order))
    selection.order = order
    if path is not None:
        state = request_queue.metadata(path)
        _require(selection.fresh_meta in (None, state))
        selection.fresh_meta = state
    seat._queued_subscription = selection
    try:
        yield
    finally:
        del seat._queued_subscription


@dataclass
class Selection:
    service: object
    path: Path
    raw: str
    meta: dict
    fresh: Path | None
    filing: str | None
    origin: dict
    order: str | None = None
    binding: dict | None = None
    evidence: tuple | None = None
    fresh_meta: dict | None = None
    use_at: str | None = None

    def check(self, seat):
        data = request_queue.load(self.path)
        name, pool = data['seat'], data['pool']
        _require(data['kind'] == 'select' and name == seat.name and pool in seat.declaration.pools
                 and pool != seat.pool.name and quota.between_subscriptions(seat, pool)
                 and seat.withdrawn_pool is None and not pool_plan.read(seat).once
                 and self.origin == data.get('origin', self.meta.get('select_origin'))
                 and self.meta.get('select_origin', self.origin) == self.origin
                 and request_queue.launch_binding(seat) == self.origin and seat.is_up
                 and not tended_access.service_refusal(self.service, data, self.meta)
                 and request_queue.claimed(self.path) is False and self.path.read_text() == self.raw
                 and request_queue.metadata(self.path) == self.meta and not self.path.with_suffix('.done').exists()
                 and (self.fresh is None or self.fresh.read_text() == self.filing)
                 and seat.launched().pool == seat.pool.name and self.origin['harness'] == seat.spec.harness
                 and self.origin.get('start') and seat.ship is self.service.ship)
        subscription_choice.manual_reason(seat, pool, data.get('departure'))
        return data

    def _handoff(self, seat):
        from . import compaction, handoff_refresh
        from .harness.base import record_fingerprint
        record = seat.record()
        _require(record is not None and seat.bound_handoff)
        newest = seat.newest_handoff()
        _require(newest and newest.id == seat.bound_handoff and (newest.re or newest.id) == self.order)
        uses = [u for u in handoff_refresh.records(seat.ship.runtime) if u['order'] == self.order]
        _require(len(uses) == 1 and uses[0]['phase'] == 'starting' and uses[0]['seat'] == seat.name
                 and uses[0]['launch'] == compaction.launch_key(seat) and uses[0]['handoff'] == newest.id)
        evidence = record, record_fingerprint(record), newest, uses[0], pool_plan.read(seat)
        _require(self.evidence is None or self.evidence == evidence)
        self.evidence = evidence
        self.use_at = uses[0]['at']

    def choice(self, seat):
        """Use the same evidence as status, read anew even at the last check."""
        from . import idle, subscription_break
        from .door import Door
        from .ledger import Ledger
        self.service.refresh_ship()
        data = self.check(seat)
        self._handoff(seat)
        requested = data['pool']
        book = Ledger.reading(seat.ship.runtime / 'ledger.sqlite')
        if book is None:
            raise ShipError('subscription usage unavailable')
        with book:
            safeguard = data.get('departure') == 'safeguard'
            within = subscription_choice.program(seat, requested) if safeguard else None
            preferred = subscription_choice.preferred(book, seat, within=within, automatic=True)
            target = preferred.pool
            if not target:
                raise ShipError(preferred.reason)
            spent = quota.proved_spent(book, requested, seat)
            departure = None
            selected = seat.declaration.for_pool(target)
            if selected.harness != seat.spec.harness:
                handoff = subscription_break.current(seat, expected=seat.bound_handoff)
                if handoff is subscription_break.MISSING:
                    raise ShipError(handoff.reason)
                if not handoff or handoff != seat.bound_handoff:
                    raise ShipError('a program change needs the same current handoff')
                screen = Door(seat).screen()
                if not idle.at_rest(screen) or screen.quota:
                    raise ShipError('a program change needs a quiet break')
                if safeguard:
                    departure = 'safeguard'
                elif selected.harness != seat.declaration.for_pool(seat.spec.pools[0]).harness:
                    if not quota.proved_spent(book, seat.pool.name, seat, running=True):
                        raise ShipError('the running subscription is not proved spent')
                    departure = 'limit'
        seat._accept_pool(selected, seat.ship.pool(target))
        return dict(requested=requested, pool=target, harness=selected.harness, departure=departure,
                    reason='chosen subscription is spent' if spent else preferred.reason)

    @contextmanager
    def choosing(self, seat):
        """The old program is still up. Claim the move only at the last check before its retirement."""
        from . import relaunch_intent
        from .seat import FreshPreflight
        runtime = seat.ship.runtime
        previous = getattr(seat, '_pool_recheck', None)
        try:
            decision = self.choice(seat)
        except ShipError as error:
            raise FreshPreflight(str(error)) from error
        target = decision['pool']

        def commit():
            if previous and not previous():
                return False
            try:
                _require(post.admission_owner(runtime, seat.name) and decision == self.choice(seat))
                self._claim(seat, decision)
            except ShipError as error:
                raise FreshPreflight(str(error)) from error
            return True

        manual = target == decision['requested']
        seat._pool_recheck = commit
        try:
            with relaunch_intent.selecting_pool(seat, target if manual else None,
                                                departure=decision['departure'], target=target):
                yield target
        finally:
            seat._pool_recheck = previous

    def _claim(self, seat, decision):
        from . import compaction
        from .seat import FreshPreflight
        runtime = seat.ship.runtime
        with request_queue.coordination(runtime, wait=False) as owned:
            if not owned:
                raise FreshPreflight('the subscription request is busy')
            self.check(seat)
            if compaction.lifecycle_reading(runtime, seat.name, excluding=self.fresh, selection=self):
                raise FreshPreflight(CHANGED)
            waiting = _waiting(runtime, seat.name)
            _require(next(waiting, (None,))[0] == self.path)
            if self.fresh is not None:
                _require(next(waiting, (None,))[0] == self.fresh
                         and self.fresh.with_suffix('.claimed').read_text() == self.filing
                         and request_queue.metadata(self.fresh) == self.fresh_meta
                         and request_queue.owns_control_claim(self.fresh, self.fresh_meta))
            else:
                _require(next(waiting, None) is None)
            self.binding = dict(request=self.path.stem, fresh=self.fresh.stem if self.fresh else self.order,
                                seat=seat.name, source=self.origin, order=self.order, handoff=seat.bound_handoff,
                                decision=decision, use_at=self.use_at)
            request_queue.claim(self.path, self.raw, self.meta)
            self.meta['counted_move'] = self.binding
            request_queue.save_metadata(self.path, self.meta)

    def finish(self):
        if self.binding is None:
            return
        try:
            with request_queue.coordination(self.service.runtime, wait=False) as owned:
                if owned:
                    finish(self.service, self.path, request_queue.load(self.path), request_queue.metadata(self.path))
        except (OSError, TypeError, ValueError, ShipError):
            pass  # the claim stays for the service's next pass

    def before_go(self, seat, attempt, launch, digest):
        """The exact gate and launch, written before its decision, survive a cut after go."""
        _require(self.binding and 'gate' not in self.binding
                 and self.meta == request_queue.metadata(self.path) and self.raw == self.path.read_text()
                 and self.path.with_suffix('.claimed').read_text() == self.raw
                 and request_queue.owns_control_claim(self.path, self.meta)
                 and launch.resume is None and launch.pool == self.binding['decision']['pool']
                 and launch.harness == self.binding['decision']['harness']
                 and seat.bound_handoff == self.binding['handoff'])
        self.binding['gate'] = dict(attempt=attempt.id, launch=digest, pane=launch.pane,
                                    pid=launch.pid, start=launch.start, at=launch.at)
        request_queue.save_metadata(self.path, self.meta)


def finish(service, path, data, meta):
    """Only this service's still-claimed move. A later service uses stale-claim recovery."""
    if (request_queue.owns_control_claim(path, meta) and path.read_bytes() == path.with_suffix('.claimed').read_bytes()
            and 'counted_move' in meta and 'terminal' not in meta):
        meta['terminal'] = outcome(service, path, data, meta)
        request_queue.save_metadata(path, meta)
        service.finish_request_terminal(path, data, meta)


def outcome(service, path, data, meta):
    """Never infer application from a pool name or a newer launch alone."""
    from . import handoff_refresh, start_attempt
    try:
        binding = meta['counted_move']
        name = data['seat']
        decision = binding['decision']
        gate = binding['gate']
        seat = service.seat(name)
        latest = start_attempt.latest(seat.trusted)
        made = latest.decision() if latest else None
        launch = seat.launched()
        _require(binding['request'] == path.stem and binding['seat'] == name and data['kind'] == 'select'
                 and binding['source'] == data.get('origin', meta.get('select_origin'))
                 and decision['requested'] == data['pool']
                 and made and made['word'] == start_attempt.GO and latest.retired() is None
                 and all(made[k] == gate[k] for k in ('attempt', 'launch', *start_attempt.IDENTITY))
                 and launch and launch.resume is None and launch.pool == decision['pool']
                 and launch.harness == decision['harness']
                 and request_queue.launch_binding(seat) == dict(pane=gate['pane'], pid=gate['pid'],
                     at=gate['at'], start=gate['start'], harness=decision['harness']))
        uses = [u for u in handoff_refresh.records(service.runtime) if u['order'] == binding['order']]
        _require(len(uses) == 1 and uses[0]['seat'] == name and uses[0]['handoff'] == binding['handoff']
                 and uses[0]['phase'] in ('starting', 'done') and uses[0]['at'] == binding['use_at']
                 and all(uses[0]['launch'][k] == binding['source'][k] for k in ('pane', 'pid', 'at', 'harness')))
        if decision['pool'] == data['pool']:
            return f"{name}: selection of {data['pool']} applied by counted fresh start {binding['fresh']}"
        return (f"{name}: selection of {data['pool']} retired as stale, {decision['reason']}. "
                f"Counted fresh start {binding['fresh']} chose {decision['pool']}")
    except (KeyError, ValueError, TypeError, OSError, ShipError, start_attempt.Damaged):
        return 'outcome unknown: counted subscription start unproved. This selection will not run again.'

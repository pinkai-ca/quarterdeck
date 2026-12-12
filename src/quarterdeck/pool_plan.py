"""A person's saved pool is independent of the pool that owns the latest record.

Only a successful start changes the plan at launch. Stage the new value alongside
the old one before the gate's decision. A reader after an interruption uses the
same decided launch as Seat.launched(), and retirement makes the result durable
before removing that evidence. Old pool and launch files imply no preference.
"""

from dataclasses import asdict, dataclass, replace
import json

from . import durable
from .ship import ShipError


FILE = 'pool-plan.json'


@dataclass(frozen=True)
class Plan:
    saved: str | None = None
    # The previous ordinary selection, even if it was only a legacy routing hint.
    once: str | None = None

    def write(self, seat):
        path = seat.trusted / FILE
        if self == Plan():
            path.unlink(missing_ok=True)
        else:
            durable.replace_file(path, json.dumps(asdict(self)) + '\n')


def for_start(seat, pool):
    """Build both sides before opening a gate, while the old launch is retired."""
    from . import program_holds, relaunch_intent
    prior = read(seat, settle=True)
    explicit = relaunch_intent.explicit_pool(seat, pool.name) is not None
    if relaunch_intent.one_launch(seat, pool.name) or (explicit and pool.paid_by_key):
        return prior, replace(prior, once=prior.saved or prior.once or seat.spec.pools[0])
    if explicit:
        return prior, Plan(pool.name)
    if prior.saved not in seat.spec.pools:
        return prior, Plan()
    # A key or temporary program hold can set a subscription aside without replacing it.
    if pool.paid_by_key or (prior.saved != pool.name and not program_holds.policy(seat).permits(seat, prior.saved)):
        return prior, Plan(prior.saved)
    return prior, Plan(pool.name)


def _identity(launch):
    return [launch.pane, launch.pid, launch.start, launch.at, launch.pool] if launch else None


def read(seat, *, settle=False):
    try:
        raw = (seat.trusted / FILE).read_bytes()
    except FileNotFoundError:
        return Plan()
    try:
        data = json.loads(raw)
        staged = 'launch' in data
        if staged:
            data = data['after' if data['launch'] == _identity(seat.launched()) else 'before']
        plan = Plan(**data)
        if any(name is not None and (not isinstance(name, str) or not name) for name in (plan.saved, plan.once)):
            raise ValueError
    except (TypeError, ValueError, KeyError) as error:
        raise ShipError(f'{seat.name}: saved pool plan unreadable') from error
    # A declaration can withdraw a saved pool even while an override runs.
    # Keep the override marker until the next start consumes it, but never
    # display or carry a withdrawn preference into the new declaration.
    withdrawn = plan.saved is not None and plan.saved not in seat.spec.pools
    if withdrawn:
        plan = replace(plan, saved=None)
    if settle and (staged or withdrawn):
        plan.write(seat)
    return plan


def stage(seat, launch, before, after):
    if before != after:
        data = dict(launch=_identity(launch), before=asdict(before), after=asdict(after))
        durable.replace_file(seat.trusted / FILE, json.dumps(data) + '\n')

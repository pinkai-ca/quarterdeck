"""Disabled Codex release adapter. Only the chain claims phases and replays evidence."""

from copy import deepcopy

from ..release_chain import Proved
from .codex_admission import verify_counted_json, verify_ordinary_json
from .codex_collection import collect_counted, collect_ordinary


def _proof(result):
    if result['outcome'] == 'passed':
        return result['proof']
    if result['outcome'] == 'incomplete':
        # The chain records an unfinished producer as incomplete. Returning
        # a partial proof would instead fail the JSON verifier as uncertain.
        raise RuntimeError('incomplete observations')
    # The outcome alone has no proof fields. Both verifiers reject it as uncertain.
    return result


def proved(counted_observations, ordinary_observations) -> Proved:
    """Bind two synthetic sources, called only under their respective claims.

    Each returns its observations in acquisition order. Give the source its
    own copies so it cannot change the collector's expected reservation.
    """
    if not callable(counted_observations) or not callable(ordinary_observations):
        raise TypeError('both observation sources must be callable')

    def count(claim):
        events = counted_observations(deepcopy(claim))
        return _proof(collect_counted(claim, events))

    def check(claim, counted):
        events = ordinary_observations(deepcopy(claim), deepcopy(counted))
        return _proof(collect_ordinary(claim, events, counted))

    return Proved(count, check, verify_counted_json, verify_ordinary_json)

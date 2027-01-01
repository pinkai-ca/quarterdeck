"""Move from a live subscription refusal that covers the composer, without answering it."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sqlite3

from . import (compaction, delivery_hold, handoff_refresh, idle, move_hold, pending, post, program_holds,
               quota, relaunch_intent, request_queue)
from .harness.base import record_fingerprint
from .ship import ShipError
from .tmux import TmuxError


# Only known dispositions. A blind paste, a queue receipt and an unknown
# result all need settlement by their owner, even after a reply in the store.
_SETTLED = {'delivered', 'launch', 'watch', 'withheld', 'cancelled', 'abandoned',
            'not-in-closed-record', 'replied', 'carried'}


def delivery_hold_reason(service, seat, launch, *, handoff=None, require_publication=False):
    runtime = seat.ship.runtime
    # An acknowledgement does not settle an in-flight paste. Only the ordinary
    # reconciliation owners retire a journal or change an attempt result.
    with post.reading_pass(store=service.store, attempts=service.attempts, fresh=True):
        held = delivery_hold.active(runtime, service.store, seat.name, now=post.now())
        if require_publication and not held:
            return 'handoff changed during the move'
        if held and (not handoff or delivery_hold.published_reply(held) != handoff):
            return 'handoff delivery held'
        if pending.active(seat):
            return 'delivery journal unsettled'
        attempts = service.attempts.all()
        latest = service.attempts.latest(seat.name, attempts=attempts)
        if (not service.attempts.inventory_complete()
                or any(result not in _SETTLED for result in latest.values())
                or any(a.result not in _SETTLED for a in attempts
                       if a.seat == seat.name and a.launched_at == launch.at)):
            return 'delivery attempt unsettled'


@dataclass
class Move:
    service: object
    seat: object
    launch: object
    screen: object
    request: Path | None
    requested: str | None
    target: str | None = None
    evidence: tuple | None = None
    hold: str | None = None
    handoff: str | None = None
    crossing_proof: object = None

    @classmethod
    def observe(cls, service, seat, requested=None):
        if getattr(getattr(seat, 'harness', None), 'limit_dialog', None) is None:
            return None
        launch = seat.launched()
        screen = quota.live_limit(seat)
        if screen is None:
            return None
        request = getattr(service, 'request_path', None) if requested is not None else None
        return cls(service, seat, launch, screen, request, requested)

    def ready(self):
        """Repeat under lifecycle and finally under post admission, including the exact record generation."""
        try:
            self.hold = self._check()
        except (OSError, ShipError, TmuxError, ValueError, TypeError, sqlite3.Error):
            self.hold = 'limit move evidence unreadable'
        if self.hold:
            try:
                binding = move_hold.generation(self.seat)
                if self.launch is not None and self.seat.launched() == self.launch:
                    move_hold.publish_wall(self.seat, binding, self.launch.pool, 'limit-dialog', detail=self.hold)
            except (ShipError, OSError):
                pass  # An unreadable generation cannot carry a status hint.
            return False
        return True

    def _check(self):
        seat, service = self.seat, self.service
        runtime = seat.ship.runtime
        if (seat.session.human or self.launch is None or seat.launched() != self.launch
                or seat.pool.name != self.launch.pool or not seat.is_up or self.screen.queued):
            return 'launch or waiting input unproved'
        if reason := relaunch_intent.held(seat) or handoff_refresh.lifecycle_hold(seat, acting=self):
            return reason
        if compaction.lifecycle_pending(runtime, seat.name, request_queue.SEAT_KINDS, excluding=self.request):
            return 'a seat request is pending'
        record = seat.record()
        if record is None:
            return 'no joined record'
        evidence = record, record_fingerprint(record), move_hold.generation(seat)
        if self.evidence is not None and evidence != self.evidence:
            return 'record or watch changed during the move'
        state, turns = seat.harness.limit_reader(record)
        if hold := idle.check(state):
            return idle.REASONS.get(hold.dimension, 'work unproved')
        if (not turns or state.active_tools or state.open_tool or state.queued != ()
                or state.last_input_at != turns[-1].started or state.last_input != turns[-1].input
                or state.last_input_at < datetime.fromisoformat(self.launch.at)
                or turns[-1].ended > post.now()):
            return 'latest input or work unproved'
        # A queued choice still needs the destination the automatic route would
        # take. Even inside an explicit selection, retain the program hold.
        program = program_holds.Policy(program_holds.read(runtime, seat.name), program_holds.proved_source(seat))

        def available(name):
            if self.target is None:
                return service.known_open(seat, name)
            return quota.cached_open(seat.ship, service.ledger, name, seat)

        chosen, reason = quota.destination(service.ledger, seat, available, program=program)
        if chosen is None:
            return reason or 'no eligible destination'
        if self.requested is not None and self.requested != chosen:
            return 'requested pool is not the next eligible destination'
        if self.target is not None and self.target != chosen:
            return 'eligible destination changed'
        handoff = self.handoff
        if quota.between_subscriptions(seat, chosen):
            from . import subscription_break, subscription_choice
            automatic = self.requested is None
            program_name = subscription_choice.program(seat, chosen)
            if program_name != seat.spec.harness:
                if automatic and subscription_choice.program(seat, seat.spec.pools[0]) == program_name:
                    return 'return waits for a fresh start or worker break'
                expected = self.handoff
                if not automatic:
                    # A queued choice can carry the same current reply as the move it displaced.
                    # Bind it before apply, never picking up a new publication at final admission.
                    held = delivery_hold.active(runtime, service.store, seat.name, now=post.now())
                    expected = delivery_hold.published_reply(held)
                    if held and not expected:
                        return 'handoff delivery held'
                    if self.target is not None and expected != self.handoff:
                        return 'handoff changed during the move'
                if automatic:
                    proof = subscription_break.departure(seat, self.launch, previous=self.crossing_proof,
                                                         service=service, limit_reading=(state, turns))
                    if proof is subscription_break.MISSING:
                        return proof.reason
                    if not proof:
                        return 'a current handoff or a proved spent crew break is required'
                    self.crossing_proof, handoff = proof, proof.handoff
                elif expected:
                    handoff = subscription_break.current(seat, expected=expected, limit_reading=(state, turns))
                    if handoff is subscription_break.MISSING:
                        return handoff.reason
                    if not handoff:
                        return 'a current handoff is required to change programs'
            elif automatic and not service.resumes_on(seat, chosen):
                return 'the subscription switch cannot keep this conversation'
        pinned = self.requested is not None and handoff is not None
        if reason := delivery_hold_reason(service, seat, self.launch, handoff=handoff, require_publication=pinned):
            return reason
        if (quota.live_limit(seat) != self.screen or seat.launched() != self.launch
                or seat.record() != record or record_fingerprint(record) != evidence[1]
                or move_hold.generation(seat) != evidence[2]):
            return 'launch, record or dialog changed'
        if self.target is None:
            self.evidence, self.target, self.handoff = evidence, chosen, handoff
        return None

    def apply(self, *, departure=None):
        """Use the ordinary intent, lifecycle, admission and carriage. Never retry as an unproved fresh start."""
        service, seat, pool = self.service, self.seat, self.target
        automatic = self.requested is None
        from contextlib import nullcontext
        from . import subscription_break
        with (relaunch_intent.section(service, seat, 'failover' if automatic else 'select',
                                      resume=lambda: service.resumes_on(seat, pool),
                                      selected_pool=self.requested, automatic=automatic,
                                      departure='limit' if automatic and self.crossing_proof else departure,
                                      departure_pool=pool),
              subscription_break.carrying(seat, self.handoff, historical=self.handoff is None,
                                          departure=self.crossing_proof)
              if self.handoff or self.crossing_proof else nullcontext()):
            return seat.failover_to(pool, ready=self.ready, recheck=True, key_rule=True)

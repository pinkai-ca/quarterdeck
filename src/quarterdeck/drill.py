"""The Drill: proof that the ship works.

The all-hands exercise: every seat sends an order to every other seat and each is closed
by its addressee's report; the service is killed in the middle of a delivery and recovers
with no message lost or doubled; every seat is relaunched fresh and receives what is open;
and the matrix runs again. On the drydock's simulator by default, on a private
tmux server; on a real ship when one is named, with real programs and real tokens.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from contextlib import nullcontext, suppress
from pathlib import Path

from . import harness as harnesses, human_wake, inbox_watch, input_receipt, lifecycle, pool_fence, post, seat as seatmod, seat_files, scratch_teardown, service, ship as shipmod, standing, watch
from . import disposable_lease, drill_settlement, end_proof, post_dir, service_wait, shutdown
from .follow_geometry import mark_disposable
from .post import Attempts, Store
from .pending import DRILL_CAPTURE_MARKER, WAIT_SECONDS, current_identity, journals
from .harness.synthetic_control import Rendezvous, events, is_evidence_file
from .harness.types import Input
from .seat import Seat
from .ship import ShipError
from .tmux import Tmux, TmuxError

DRYDOCK = standing.PROJECT_DIR / "ships" / "drydock"
DRILL_TICK = 0.1  # seconds: the generated drydock's service passes quickly; ships/drydock keeps the default
SETTLEMENT_GUARD = 180.0  # seconds per seat, independent of the matrix patience
SETTLEMENT_FALLBACK = 1.0  # a flock release need not generate a directory notification
EVIDENCE_VARIABLE = "QD_DRILL_EVIDENCE"  # a test's folder for a copy of the drill's scratch before it is removed
FAILURE_EVIDENCE_VARIABLE = "QD_DRILL_FAILURE_EVIDENCE"  # the synthetic subset for the local test tool
# A test parent's inherited descriptor (one end of its Unix socket pair), for the temporary drydock alone: each private
# server's verified birth is reported on it, still under the namespace locks, and confirmed before the drill goes on
# (BirthReport). The parent publishes it to its run's record of the container, so an interrupted run's leftover is
# retired on proof. No registry, checkout or test code is reached from here.
BIRTH_CHANNEL_VARIABLE = "QD_DRILL_BIRTH_CHANNEL"
BIRTH_PACKET_VERSION = 2  # 2: the namespace, lock and socket by birth identity where it is proved (file_birth)
BIRTH_SETTLE_SECONDS = 2.0  # the bound on waiting for the filesystem's clock to pass the births it reports
BIRTH_CONFIRM_SECONDS = 30.0  # the parent's bound to check and publish one birth
BIRTH_REPLY_BYTES = 512
DRAWING_BOX = frozenset({
    "obstructed: starting, the input box is not drawn yet, time",
    "obstructed: blank screen, the program is starting or drawing, time",
    "obstructed: starting, waiting for the input box, time",
})
EVIDENCE_FILE_LIMIT = 4 * 1024 * 1024  # bytes: a larger file is named in the skipped list, not copied
EVIDENCE_TOTAL_LIMIT = 64 * 1024 * 1024



@dataclass(frozen=True)
class Check:
    name: str
    passed: bool | None
    detail: str = ""

    def __post_init__(self) -> None:
        if self.passed is None and not self.detail.startswith('not applicable: '):
            raise ValueError('an inapplicable check needs an explicit named reason')

    def __str__(self) -> str:
        return f"{'N/A' if self.passed is None else 'PASS' if self.passed else 'FAIL'}  {self.name}" + (f" · {self.detail}" if self.detail else "")


def wait_for(predicate, seconds: float, step: float = 0.1):
    clock = getattr(predicate, '__dict__', {}).get('_drill_clock', time.monotonic)
    deadline = clock() + seconds
    # Only a predicate with an explicit event wait changes the ordinary cadence.
    pause = getattr(predicate, '__dict__', {}).get('_drill_wait')
    woke = False
    while woke or clock() < deadline:
        value = predicate()
        if value:
            return value
        if pause is None:
            time.sleep(step)
        else:
            remaining = deadline - clock()
            if remaining <= 0:
                break
            # Read a wake from the last bounded wait even if the clock has
            # since reached the guard. No further waits begin past the guard.
            woke = pause(remaining)
    return None


def acceptances(inputs: list[Input], text: str, since: datetime) -> int:
    """Count fresh acceptance evidence; dequeue and echo can share one enqueue time.

    This cannot distinguish separate enqueues with identical timestamps. The crash
    check also requires one attempt and, on the simulator, one actual submission.
    """
    accepted, consumed = 0, set()
    for item in inputs:
        if item.at is None or item.at < since or item.text.strip() != text.strip():
            continue
        if item.kind == 'accepted':
            accepted += 1
        elif item.kind == 'consumed' and item.consumed_at is not None and item.consumed_at >= item.at:
            consumed.add(item.at)  # original acceptance time, never the later consumption time
    return accepted + len(consumed)


class Drill:
    def __init__(self, ship: shipmod.Ship, tmux: Tmux, patience: float = 30.0, *,
                 settlement_guard: float = SETTLEMENT_GUARD, settlement_clock=None):
        self.ship, self.tmux, self.patience = ship, tmux, patience
        self.settlement_guard, self.settlement_clock = settlement_guard, settlement_clock
        self.store, self.attempts = Store(ship.runtime), Attempts(ship.runtime)
        self.checks: list[Check] = []

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append(Check(name, bool(passed), detail))

    def seats(self) -> list[Seat]:
        return seatmod.seats(self.ship, self.tmux)

    def run(self) -> list[Check]:
        try:
            self.up()
            self.matrix("round 1")
            self.crash()
            self.fresh_all()
            self.matrix("round 2")
        finally:
            service.stop(self.ship.runtime)
        return self.checks

    # -- the exercises -------------------------------------------------------------------

    def up(self) -> None:
        proofs = seatmod.bring_up(self.ship, self.tmux) + [service.start(self.ship)]
        up = [s for s in self.seats() if s.is_up]
        self.check("every seat up", len(up) == len(self.ship.seats), f"{len(up)} of {len(self.ship.seats)}; " + proofs[-1])
        ready = wait_for(lambda: all(watch.reading(s).door.open or s.session.human for s in self.seats()), self.patience)
        self.check("every door open", bool(ready), ", ".join(f"{s.name} {watch.reading(s).door}" for s in self.seats()))

    def matrix(self, label: str) -> None:
        """Every seat orders every other seat to report back; each order must close."""
        names = list(self.ship.seats)
        orders = {}
        for sender in names:
            for to in names:
                if sender != to:
                    body = f"drill {label}: {sender} to {to}\n$ qd post report --re {{this}} drill-done"
                    orders[(sender, to)] = self.store.new("order", sender, to, body, subject=f"drill {label}")
        for name, spec in self.ship.seats.items():
            if self.ship.session_of(spec).human:
                self.play_human_seat(name, [o for (_, to), o in orders.items() if to == name])
        # A program can post its report before the service finishes writing its
        # receipt. Wait for both observable facts, keeping the exact-once check.
        wait_for(lambda: all(not self.store.is_open(o) and any(a.accepted for a in self.attempts.for_message(o.id))
                             for o in orders.values()), self.patience * 2)
        grace_deadline = time.monotonic() + self.patience
        observations, waiting = {}, set()
        for pair, order in orders.items():
            report = self.store.closing_report(order)
            dropped = False
            if report is None:
                dropped = self._report_in_drop(order)
                # Filing publishes before removing the drop. A report that moved
                # during the scan is already canonical.
                report = self.store.closing_report(order)
            attempts = self.attempts.for_message(order.id)
            observations[pair] = report, attempts, dropped
            if (dropped or report is not None) and (report is None or not any(a.accepted for a in attempts)):
                waiting.add(pair)
        # Every eligible order shares one extra window from the end of the
        # global wait. A drop can earn time, but only the store can close.
        while waiting and (remaining := grace_deadline - time.monotonic()) > 0:
            time.sleep(min(0.1, remaining))
            for pair, order in orders.items():
                if time.monotonic() > grace_deadline:
                    break
                report, _, dropped = observations[pair]
                if pair in waiting:
                    report = self.store.closing_report(order)
                elif report is None:
                    continue  # a missing report never gets another order's grace
                # Even a closed order can gain a duplicate receipt while
                # another order is still using the shared window.
                attempts = self.attempts.for_message(order.id)
                if time.monotonic() > grace_deadline:
                    break
                observations[pair] = report, attempts, dropped
                if report is not None and any(a.accepted for a in attempts):
                    waiting.discard(pair)
        closed = 0
        for (sender, to), (report, attempts, dropped) in observations.items():
            closed += report is not None
            results = [a.result for a in attempts if a.accepted]
            ok = report is not None and len(results) == 1
            how = f"{results[0]}" if results else "never delivered"
            states = [a.result or 'unfinished' for a in attempts]
            closure = report.short if report else 'nobody'
            queued = '; matching report seen in drop' if dropped else ''
            self.check(f"{label}: {sender} → {to}", ok,
                       f"delivered once by {how}; attempts {states}; closed by {closure}{queued}")
        self.check(f"{label}: every order closed", closed == len(orders), f"{closed} of {len(orders)}")
        for seat in self.seats():
            if seat.session.human:
                screen = seat.harness.screen(self.tmux.capture(seat.pane().id)) if seat.pane() else None
                self.check(f"{label}: {seat.name} box has only permitted input",
                           screen is not None and screen.box in ('', human_wake.LINE),
                           f"box {screen.box!r}" if screen else "no screen")

    def _report_in_drop(self, order: post.Message) -> bool:
        """Read only the addressee's bounded filing window for this order."""
        folder = post.drop_dir(self.ship.runtime, order.to)
        try:
            names = post_dir.list_children(folder, limit=post.DROP_MAX_FILES)
        except (OSError, ShipError):
            return False
        for name, kind in names:
            if not stat.S_ISREG(kind) or not name.startswith('rep-') or not name.endswith('.json'):
                continue
            path = folder / name
            if post.id_sender(path.stem) != order.to:
                continue
            try:
                report = post.Message.from_json(post_dir.read_text(path, limit=post.DROP_MAX_BYTES))
            except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                continue
            if (report.id == path.stem and report.kind == 'report' and report.sender == order.to
                    and report.re == order.id and isinstance(report.body, str) and isinstance(report.to, str)):
                return True
        return False

    def play_human_seat(self, name: str, orders: list[post.Message]) -> None:
        """Stand in for the agent at a human-session seat: its watch prints the orders, it reports on each.

        The watch stays armed until this seat's round orders are closed and it has nothing waiting.
        The service can file a report after qd post returns. Retiring the watch in that gap could
        let the service type a waking line into the seat (law: one-door).
        """
        runtime = self.ship.runtime
        store, attempts = self.store, self.attempts
        printed, reported, registration = "", set(), None

        def retain(value):
            nonlocal registration
            registration = value

        try:
            registration = inbox_watch.register(runtime, name, on_registered=retain)
            deadline = time.monotonic() + self.patience * 2
            while time.monotonic() < deadline:
                with post.admission(runtime, name):
                    waiting = attempts.undelivered(store, name)
                    opened = [attempts.open(message, name, None, None, None) for message in waiting]
                if opened:
                    printed += post.typed(waiting)
                    post.printed(runtime, opened)
                    for order in orders:
                        if order.id not in reported and order.short in printed:
                            store.new("report", name, order.sender, "drill-done", re=order.id)
                            reported.add(order.id)
                    continue
                if (len(reported) == len(orders) and all(not store.is_open(order) for order in orders)
                        and not attempts.undelivered(store, name)):
                    break
                time.sleep(0.1)
        finally:
            if registration is not None:
                try:
                    inbox_watch.retire(runtime, name, registration)
                except Exception:
                    post.watch_retirement_warning(post.watch_file(runtime, name), registration["generation"])
        for order in orders:
            received = order.short in printed
            self.check(f"{name} reached by its watch", received,
                       f"{order.short} " + ("printed by qd inbox --wait" if received else "not printed"))

    def crash_attempt(self, captain: Seat, order: post.Message, gate) -> bool:
        """This order is submitted durably, still open, and not yet in its record."""
        attempts = self.attempts.for_message(order.id)
        if len(attempts) != 1 or attempts[0].result is not None:
            return False
        proofs, errors = journals(captain)
        proof = next((p for p in proofs if attempts[0].path.name in p.data["attempts"]), None)
        forms = post.delivered_forms(order)
        if (errors or proof is None or proof.data["phase"] != "submitted" or not proof.same_launch(captain)
                or proof.data["payload"] not in forms or proof.confirmed(captain)):
            return False
        reached = gate.reached() if gate else None
        return gate is None or bool(reached and reached["text"] in {form.strip() for form in forms} and
                                    reached["pid"] == captain.pane().pid)

    def _crash_candidates(self, captain: Seat, order: post.Message, attempts: list[post.Attempt]) -> list[post.Attempt]:
        """Keep every transport except leading startup holds proved cancelled before paste."""
        if not attempts or attempts[0].result != "withheld" or attempts[0].detail not in DRAWING_BOX:
            return attempts
        proofs, errors = journals(captain)
        if errors:
            return attempts
        forms = post.delivered_forms(order)
        for index, attempt in enumerate(attempts):
            if attempt.result != "withheld" or attempt.detail not in DRAWING_BOX:
                return attempts[index:]
            matched = [p for p in proofs if attempt.path.name in p.data["attempts"]]
            if len(matched) != 1:
                return attempts[index:]
            proof, = matched
            if (proof.data["phase"] != "cancelled" or proof.data.get("paste_boundary") != shutdown.BEFORE_PASTE
                    or not proof.same_launch(captain) or proof.data["payload"] not in forms):
                return attempts[index:]
        return []

    def catch_submitted(self, captain: Seat, order: post.Message, gate: Rendezvous) -> tuple[post.Attempt | None, str]:
        """The synthetic catch: wait, on events, for this order's one attempt in the seat's current launch, the
        synthetic program at its accept rendezvous, and that launch's submitted, unconfirmed journal.

        No window runs from the order's creation. Before the rendezvous the wait ends only on an event: the drill's
        own service or the seat's pane ending, a transport finishing any way but unconfirmed, or the throwaway's
        lifetime. A startup hold proved to precede paste is only a readiness observation. From the arrival the
        program holds its acceptance, and so the attempt unconfirmed (open, or
        ``pending`` once the door's own confirmation wait ends; neither reconcile nor the look settles a held
        journal of the live launch before it is WAIT_SECONDS old, which the catch proves the whole hold stays
        within), until the rendezvous release limit, which bounds the rest."""
        runtime = self.ship.runtime
        notifications = service_wait.Arrivals(runtime)
        clock = self.settlement_clock or time.monotonic
        forms = post.delivered_forms(order)  # any form it is typed in, a second delivery's too
        texts = {form.strip() for form in forms}
        arrived = arrived_at = None
        reason = "no attempt opened"

        def stage():
            nonlocal reason, arrived, arrived_at
            # Subscribe before reading, so a write between the reading and the wait leaves a wake queued.
            # The rendezvous folder too: the program's arrival can follow the submitted journal.
            notifications.refresh((captain.name,), extra=(runtime / 'post/attempts', runtime / 'post/pending',
                                                          runtime / 'post/pending' / captain.name, gate.folder))
            history = self.attempts.for_message(order.id)
            attempts = self._crash_candidates(captain, order, history)
            if not history:
                reason = "no attempt opened"
                return None
            if not attempts:
                reason = "input box was still drawing; waiting for a transport"
                return None
            if len(attempts) != 1:
                return None, f"{len(attempts)} attempts opened"
            attempt, = attempts
            if attempt.result not in (None, "pending"):
                return None, f"its attempt closed {attempt.result}: {attempt.detail}"
            bound = current_identity(captain)
            if bound is None:
                reason = "seat identity unproved"
                return None
            if (attempt.pane, attempt.pid, attempt.launched_at) != (bound['pane'], bound['pid'], bound['launch']):
                return None, "its attempt belongs to another pane, process or launch"
            reached = gate.reached()
            if reached is None:
                reason = "attempt open; accept rendezvous not reached"
                return None
            if arrived is None:
                arrived, arrived_at = clock(), post.now()
            pane = captain.pane()
            if pane is None:
                reason = "rendezvous reached; seat pane unread"
                return None
            if reached["text"] not in texts or reached["pid"] != pane.pid:
                return None, "the accept rendezvous was reached by another input or process"
            proofs, errors = journals(captain)
            proof = next((p for p in proofs if attempt.path.name in p.data["attempts"]), None)
            if errors or proof is None:
                reason = "its journal is unreadable" if errors else "no journal names its attempt"
                return None
            if proof.data["phase"] != "submitted" or not proof.same_launch(captain):
                reason = f"journal {proof.data['phase']}" + ("" if proof.same_launch(captain) else " of another launch")
                return None
            if proof.data["payload"] not in forms:
                return None, "its journal holds another payload"
            if proof.confirmed(captain):
                return None, "the record confirmed it before the catch"
            # The look leaves a submitted journal of the live launch alone until it is WAIT_SECONDS old. The hold
            # ends by its release limit from the arrival, seen here no earlier than it happened: a paste or an
            # arrival so late that the hold could outlast that rule is no catch.
            try:
                held = (arrived_at - datetime.fromisoformat(proof.data["at"])).total_seconds() + gate.seconds
            except (KeyError, TypeError, ValueError):
                return None, "its journal names no readable start"
            if held >= WAIT_SECONDS:
                return None, (f"the hold could end {held:.0f}s after its journal began, past the look's "
                              f"{WAIT_SECONDS}s rule")
            return attempt, f"attempt {attempt.result or 'open'}"

        def ended():
            """The events that end a catch which has not happened; none of them is a clock from the order."""
            if not service.alive(runtime):
                return "the drill's service ended"
            pane = captain.pane()
            if pane is None or pane.dead:
                return "the seat's pane ended"
            if lease := disposable_lease.refusal(self.ship):
                return f"the throwaway's lifetime ended: {lease}"
            if arrived is not None and clock() >= arrived + gate.seconds:
                return f"the accept rendezvous release limit of {gate.seconds:g}s passed"
            return None

        try:
            while True:
                outcome = stage()
                if outcome is not None:
                    return outcome
                if why := ended():
                    return None, f"{why}: {reason}"
                wait = SETTLEMENT_FALLBACK if arrived is None else arrived + gate.seconds - clock()
                notifications.wait(min(SETTLEMENT_FALLBACK, wait))
        finally:
            notifications.close()

    def crash(self) -> None:
        """Catch a submitted, unconfirmed transport; kill its owner and recover it exactly once."""
        captain = next(s for s in self.seats() if not s.session.human)
        marker = "drill: the service dies mid-delivery"
        gate = Rendezvous(captain.home, "accept", marker, self.patience * 2) if captain.harness.synthetic else None
        with gate or nullcontext():
            def idle():
                pane = captain.pane()
                if pane is None:
                    return False
                frame = captain.harness.screen(self.tmux.capture(pane.id))
                return frame.working is False and (gate is None or frame.box == "")

            ready = wait_for(idle, self.patience)
            if not ready:
                self.check("service killed mid-delivery, recovered", False, "seat never became idle; no crash claimed")
                return
            order = self.store.new("order", "ship", captain.name, marker + "\n$ qd post report --re {this} survived")
            if gate:
                attempt, caught = self.catch_submitted(captain, order, gate)
            else:  # a named ship's real program: its native path, unchanged
                attempt = None
                if wait_for(lambda: self.crash_attempt(captain, order, gate), self.patience, step=0.02):
                    attempt, = self.attempts.for_message(order.id)
                caught = "within the drill's patience"
            if attempt is None:
                self.check("service killed mid-delivery, recovered", False,
                           "no submitted open attempt caught before confirmation; no crash claimed" +
                           (f": {caught}" if gate else ""))
                return
            beat = service.read_heartbeat(self.ship.runtime)
            os.kill(beat[0], signal.SIGKILL)
            if not wait_for(lambda: not service.alive(self.ship.runtime), self.patience):
                self.check("service killed mid-delivery, recovered", False, "killed service still owns its lock")
                return
            service.remove_heartbeat(self.ship.runtime)
            restarted = service.start(self.ship)
            if gate:
                gate.release()
            def recovered():
                if not self.store.closing_report(order):
                    return False
                attempts = self.attempts.for_message(order.id)
                if gate is not None:
                    attempts = self._crash_candidates(captain, order, attempts)
                return [(a.path, a.result) for a in attempts] == [(attempt.path, "delivered")]

            settled = wait_for(recovered, self.patience)
            results = [a.result for a in self.attempts.for_message(order.id)]
            record = captain.record()
            forms = post.delivered_forms(order)  # any form it was typed in, a second delivery's too
            typed = sum(acceptances(captain.harness.inputs(record), form, attempt.receipt_since)
                        for form in forms) if record else 0
            delivered = record is not None and input_receipt.confirmed(
                captain.harness, record, forms, attempt.receipt_since) == 'delivered'
            texts = {form.strip() for form in forms}
            submits = sum(set(e) == {"event", "text"} and e["event"] == "submitted" and e["text"] in texts
                          for e in events(captain.home)) if gate else None
            once = delivered and typed == 1 and (submits == 1 if gate else True)
            self.check("service killed mid-delivery, recovered", bool(settled) and once,
                       "caught submitted open attempt before record acceptance" + (f" ({caught})" if gate else "") +
                       f"; attempts {results}; "
                       f"in the record {typed} time(s); submissions {submits}; {restarted}")

    def fresh_after_delivery(self, seat: Seat, order: post.Message) -> tuple[str | None, str]:
        """Wait for active delivery to settle; an unread open order can be carried by fresh."""
        reason = "pending order has no settled delivery attempt"
        notifications = service_wait.Arrivals(self.ship.runtime)
        suspect = journal = None

        def ready():
            nonlocal reason, suspect, journal
            suspect = journal = None
            # Subscribe before reading, so a settlement between read and wait
            # leaves a wake queued. Notifications grant no delivery evidence.
            notifications.refresh((seat.name,), extra=(self.ship.runtime / 'post/attempts',
                                  self.ship.runtime / 'post/pending',
                                  self.ship.runtime / 'post/pending' / seat.name))
            try:
                attempts = self.attempts.all()
                current = [a for a in attempts if a.message == order.id and a.seat == seat.name]
                if seat.session.human and not (current and current[-1].accepted):
                    # The same stand-in watch as the matrix, without closing the open order.
                    arrived = post.wait(self.ship.runtime, seat.name, interval=0.1, stop_after=0)
                    if arrived:
                        post.printed(self.ship.runtime, arrived[1])
                    attempts = self.attempts.all()
                    current = [a for a in attempts if a.message == order.id and a.seat == seat.name]
                suspect = current[-1] if current else None
                if seat.session.human and (not current or not current[-1].accepted):
                    reason = "pending order has no settled delivery attempt"
                    return None
                # Blind closes the transport, not receipt acceptance. Journals
                # and fresh's lifecycle claim still exclude in-flight work.
                if current and not current[-1].accepted and current[-1].result not in {'withheld', 'cancelled', 'blind'}:
                    reason = f"pending order delivery is {current[-1].result or 'unfinished'}"
                    return None
                if unfinished := next((a for a in attempts if a.seat == seat.name and a.result is None), None):
                    suspect = unfinished
                    reason = f"a delivery attempt is still unfinished ({unfinished.path.name})"
                    return None
                proofs, errors = journals(seat)
                if errors:
                    reason = "pending delivery evidence is unreadable"
                    return None
                active_phases = {"prepared", "pasting", "submitting", "submitted"}
                results = {a.path.name: a.result for a in attempts if a.seat == seat.name}

                def awaits_launch(data):
                    # A blind paste whose one look is spent: this fresh can carry its held order.
                    # Reconciliation can still accept a later positive receipt.
                    look = data.get("look")
                    return (data["phase"] == "pasting" and isinstance(look, dict)
                            and look.get("outcome") in ("held", "second delivery") and bool(data["attempts"])
                            and all(results.get(name) == "blind" for name in data["attempts"]))

                if active := next((p for p in proofs if p.data["phase"] in active_phases
                                   and not awaits_launch(p.data)), None):
                    journal = active
                    receipts = ', '.join(f'{name}={results.get(name, "missing")}' for name in active.data['attempts'])
                    reason = f"a delivery is still being typed or confirmed ({active.data['phase']}: {receipts})"
                    return None
                was_blind = bool(current and current[-1].result == 'blind')
            except (OSError, ValueError, TypeError, seat_files.LinkRefused):  # the stand-in watch's file, refused
                reason = "delivery evidence is unreadable"
                return None
            try:
                # Seat.fresh's Busy is its entry claim refusing before the transition body.
                # Recheck every condition on the next pass; no started fresh is retried.
                with end_proof.automatic():  # the drill's own automatic fresh, under its own delivery checks
                    proof = seat.fresh()
            except lifecycle.Busy:
                reason = "the delivery/lifecycle claim is still held"
                return None
            # A delivery can settle between the reading above and fresh's claim.
            # Count prior acceptance after fresh, excluding this new launch's carriage.
            try:
                launched = seat.launched()
                prior = [a for a in self.attempts.for_message(order.id) if a.seat == seat.name
                         and (launched is None or a.launched_at != launched.at)]
                mode = ("delivered first" if any(a.accepted for a in prior) else
                        "carried after finished blind attempt" if was_blind else
                        f"carried after settled {prior[-1].result}" if prior else "carried unattempted")
            except (OSError, ValueError, TypeError):
                mode = "carried; prior delivery evidence unreadable"
            return proof, mode

        ready._drill_wait = lambda remaining: notifications.wait(min(SETTLEMENT_FALLBACK, remaining))
        clock = self.settlement_clock or time.monotonic
        ready._drill_clock = clock  # tests advance only this guard, not real service/lifecycle clocks
        guard = self.settlement_guard
        began = clock()
        try:
            result = wait_for(ready, guard)
        finally:
            notifications.close()
        if result is not None:
            return result
        elapsed = clock() - began
        detail = f'outer settlement guard expired after {elapsed:.1f}s (bound {guard:.1f}s): {reason}'
        if drill_settlement.armed(self.ship.runtime):
            with suppress(Exception):  # evidence never changes the drill's verdict or teardown
                drill_settlement.capture(self.ship.runtime, seat, order, suspect, journal, elapsed, guard)
        return None, detail

    def fresh_all(self) -> None:
        """Every seat relaunched fresh receives its brief and an index of its open threads."""
        pending = {name: self.store.new("order", "ship", name, f"drill: still open for {name} across a fresh start")
                   for name in self.ship.seats}
        freshened = set()
        for seat in self.seats():
            proof, reason = self.fresh_after_delivery(seat, pending[seat.name])
            if proof is None:
                self.check(f"{seat.name} fresh", False,
                           f"wait for {pending[seat.name].short} delivery/lifecycle settlement timed out: {reason}")
                continue
            freshened.add(seat.name)
            proof = proof.splitlines()[-1]
            self.check(f"{seat.name} fresh", "· fresh ·" in proof and proof.endswith("indexed"), f"{proof}; {reason}")
        for seat in self.seats():
            first = None
            if seat.name in freshened:
                record = wait_for(seat.record, self.patience)
                first = wait_for(lambda: (seat.harness.turns(record) or [None])[0] if record else None, self.patience)
            carried = first is not None and pending[seat.name].id in first.input and "qd > briefed as" in first.input
            self.check(f"{seat.name} briefed with its open order", carried,
                       first.input.splitlines()[0] if first else
                       "no first turn" if seat.name in freshened else "fresh not performed after delivery wait")  # law: context-is-cache
            self.store.new("report", seat.name, "ship", "closing the carried order", re=pending[seat.name].id)
        for seat in self.seats():
            wait_for(lambda: watch.reading(seat).door.open or seat.session.human, self.patience)


_STATX_INO, _STATX_BTIME, _AT_EMPTY_PATH = 0x100, 0x800, 0x1000
_statx = None


def file_birth(descriptor: int) -> list | None:
    """The birth identity of the open file ``descriptor``: device, inode and uid, and the birth time's seconds and
    nanoseconds by the kernel's statx, or None where the kernel, the C library or the filesystem gives no birth time.
    A filesystem may give a freed inode number to the next file, so device, inode and uid alone cannot tell a file from
    its replacement; the birth time is set once, when the inode is made, and no change of mode, owner, times or
    entries moves it. The test tool reads it the same way (tests/testrunner/layout.born)."""
    global _statx
    import ctypes
    import struct
    if _statx is None:
        try:
            call = ctypes.CDLL(None, use_errno=True).statx
        except (OSError, AttributeError):
            return None
        call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
        call.restype = ctypes.c_int
        _statx = call
    info = os.fstat(descriptor)
    buffer = ctypes.create_string_buffer(256)  # struct statx: mask at 0, ino at 32, btime (s64, u32) at 80
    if _statx(descriptor, b'', _AT_EMPTY_PATH, _STATX_INO | _STATX_BTIME, buffer) != 0:
        return None
    mask, = struct.unpack_from('=I', buffer, 0)
    found, = struct.unpack_from('=Q', buffer, 32)
    seconds, nanoseconds = struct.unpack_from('=qI', buffer, 80)
    if mask & (_STATX_INO | _STATX_BTIME) != _STATX_INO | _STATX_BTIME or found != info.st_ino:
        return None
    return [info.st_dev, info.st_ino, info.st_uid, seconds, nanoseconds]


def probe_birth(directory: int) -> list | None:
    """The filesystem's own clock now, as the birth time [seconds, nanoseconds] of an unnamed file made in
    ``directory`` (O_TMPFILE) and dropped at once: no entry appears and nothing is left. None where it cannot be made
    or read."""
    try:
        probe = os.open('.', os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=directory)
    except (OSError, AttributeError):
        return None
    try:
        born = file_birth(probe)
    finally:
        os.close(probe)
    return None if born is None else born[3:]


class BirthReport:
    """One temporary drydock's channel to the test parent that started it: Tmux.birth_report. Each report is one line
    of JSON, bounded, with the creator's and the server's process identities, the boot, the server's owner nonce, the
    endpoint's place relative to its session container (the namespace folder and the socket's name) and the identities
    of the namespace folder, its lock and the socket, read from the held descriptors (birth identities where proved:
    identities), and the network namespace. The
    drill waits for the parent's one-line confirmation, which it gives only after publishing the birth; anything else,
    a timeout included, fails the server's start (OwnershipError)."""

    def __init__(self, channel):
        self.channel = channel

    @staticmethod
    def _identity(info) -> list:
        return [info.st_dev, info.st_ino, info.st_uid]

    @staticmethod
    def _births(owned, held) -> dict:
        from .tmux_socket import LOCK
        lock = os.open(LOCK, os.O_PATH | os.O_NOFOLLOW, dir_fd=held.directory)
        try:
            return dict(directories=[file_birth(held.directory)], lock=file_birth(lock),
                        socket=file_birth(owned.socket_fd))
        finally:
            os.close(lock)

    def identities(self, owned, held) -> dict:
        """The namespace folder's, its lock's and its socket's identities, read from the held descriptors. Each is a
        birth identity (file_birth) only once it is proved that no later file can share it, whatever the filesystem's
        timestamp precision: read once; wait, within BIRTH_SETTLE_SECONDS, until the filesystem's own clock
        (probe_birth) is past every birth read; read again, the same. A file made after that has a later birth time,
        so a replacement, even one that reuses an inode, never matches. Anything short of that (no birth time, no
        probe, the bound passed, a change between the reads) reports all three by device, inode and uid alone: an
        unproved birth, which the test tool publishes and never retires."""
        from .tmux_socket import LOCK
        first = self._births(owned, held)
        found = [*first['directories'], first['lock'], first['socket']]
        if all(item is not None for item in found):
            latest = max(item[3:] for item in found)
            deadline = time.monotonic() + BIRTH_SETTLE_SECONDS
            while (now := probe_birth(held.directory)) is not None and now <= latest and time.monotonic() < deadline:
                time.sleep(.002)
            if now is not None and now > latest and self._births(owned, held) == first:
                return first
        return dict(directories=[self._identity(os.fstat(held.directory))],
                    lock=self._identity(os.stat(LOCK, dir_fd=held.directory, follow_symlinks=False)),
                    socket=self._identity(os.fstat(owned.socket_fd)))

    def packet(self, owned, held) -> bytes:
        from .tmux_socket import process_state
        creator = process_state(os.getpid())
        packet = dict(version=BIRTH_PACKET_VERSION,
                      creator=dict(pid=os.getpid(), start=creator[19] if creator else None),
                      server=dict(pid=owned.pid, start=owned.start),
                      boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(), owner=owned.nonce,
                      parts=[owned.namespace.folder.name, owned.name], **self.identities(owned, held),
                      netns=self._identity(os.stat('/proc/self/ns/net')))
        return (json.dumps(packet, sort_keys=True) + "\n").encode()

    def __call__(self, owned, held) -> None:
        """Send the packet and read the one-line answer within one total deadline (BIRTH_CONFIRM_SECONDS, monotonic):
        every partial send and every partial read takes only what is left of it, so a slow or stalled parent fails
        the start at the deadline, never later."""
        from .tmux_socket import OwnershipError
        data = memoryview(self.packet(owned, held))
        deadline = time.monotonic() + BIRTH_CONFIRM_SECONDS
        reply = b''

        def remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('birth confirmation deadline passed')
            return left

        try:
            while data:
                self.channel.settimeout(remaining())
                sent = self.channel.send(data)
                data = data[sent:]
            while not reply.endswith(b"\n") and len(reply) <= BIRTH_REPLY_BYTES:
                self.channel.settimeout(remaining())
                chunk = self.channel.recv(BIRTH_REPLY_BYTES + 1 - len(reply))
                if not chunk:
                    break
                reply += chunk
        except OSError as error:
            raise OwnershipError(f'private server birth not confirmed by its test parent ({type(error).__name__}); '
                                 'retained') from None
        if reply != b"confirmed\n":
            words = reply.decode('utf-8', 'replace').strip()[:200] or 'no answer'
            raise OwnershipError(f'private server birth not confirmed by its test parent ({words}); retained')

    def close(self) -> None:
        self.channel.close()


def birth_channel() -> BirthReport | None:
    """The inherited birth channel named by BIRTH_CHANNEL_VARIABLE, popped from the environment so that no child
    inherits its name, or None. It must be an open, connected Unix stream socket; it is made non-inheritable at once."""
    import socket
    text = os.environ.pop(BIRTH_CHANNEL_VARIABLE, None)
    if text is None:
        return None
    if not text.isdigit() or int(text) < 3:
        raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} names no inherited descriptor')
    descriptor = int(text)
    try:
        if not stat.S_ISSOCK(os.fstat(descriptor).st_mode):
            raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} is not a socket')
        channel = socket.socket(fileno=descriptor)
    except OSError:
        raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} names no open descriptor') from None
    try:
        if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
            raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} is not a Unix stream socket')
        channel.getpeername()  # connected, or OSError
        os.set_inheritable(descriptor, False)
    except (OSError, ShipError) as error:
        channel.detach()
        if isinstance(error, ShipError):
            raise
        raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} is not connected') from None
    return BirthReport(channel)


def temporary_drydock(birth_report: BirthReport | None = None) -> tuple[shipmod.Ship, Tmux, Path]:
    """A copy of the drydock with quick simulators, on a private tmux server. ``birth_report``: its test parent's
    channel, set on the server's creator before anything can start it (BirthReport)."""
    folder = Path(tempfile.mkdtemp(prefix="qd-drill-")) / "drydock"
    shutil.copytree(DRYDOCK, folder)
    declaration = folder / 'ship.toml'
    declaration.write_text(shipmod.edit(declaration.read_text(), 'ship', 'code', 'checkout'))
    ship = shipmod.load(folder)
    slow = next(name for name, spec in ship.seats.items() if not ship.session_of(spec).human)
    text = shipmod.edit(ship.file.read_text(), "ship", "tick", DRILL_TICK)  # this generated copy only
    # This exercise owns fresh/crash transitions. An automatic after-order
    # fresh can instead carry new matrix orders as an index, which the simulator
    # program does not interpret as executable report commands.
    text = re.sub(r'(?m)^[ \t]*fresh[ \t]*=[ \t]*"after-order"[^\n]*(?:\n|$)', '', text)
    for name, spec in ship.seats.items():
        for key, value in harnesses.get(spec.harness).drill_settings(name == slow).items():
            text = shipmod.edit(text, f"seats.{name}.settings", key, value)
    ship.file.write_text(text)
    tmux = Tmux.private(standing.PROJECT_DIR / 'work')
    tmux.birth_report = birth_report  # before anything of it starts
    pool_fence.mark(folder.parent, created=pool_fence.creation('drill-drydock', None))  # its own mkdtemp
    pool_fence.stage_copy(folder.parent, folder, DRYDOCK, socket=tmux.socket)  # before anything of it starts
    ship = shipmod.load(folder)
    mark_disposable(ship, tmux)
    local_evidence = os.environ.get(FAILURE_EVIDENCE_VARIABLE)
    if os.environ.get(EVIDENCE_VARIABLE) or local_evidence:
        ship.runtime.mkdir(exist_ok=True)
        marker = ship.runtime / DRILL_CAPTURE_MARKER
        if local_evidence:
            marker.write_bytes(drill_settlement.REGISTRATION_MODE)
        else:
            marker.touch()
    return ship, tmux, folder.parent


def temporary_copy(ship: shipmod.Ship) -> tuple[shipmod.Ship, Path]:
    """A named ship's declaration copied for the live drill: its real accounts and programs, in throwaway
    ``qd-drill`` sessions, with a runtime of its own; the live ship's seats and service are never touched.

    Each subscription pool is staged in the copy's own scratch (pool_fence): one approved link to the live
    credential. The copy carries a renewal proved strictly newer into that one shared file and never relinks, reseeds
    or otherwise writes the live sign-in (credential._carry_pool)."""
    parent = Path(tempfile.mkdtemp(prefix="qd-drill-"))
    folder = parent / ship.folder.name
    try:
        shutil.copytree(ship.folder, folder, ignore=shutil.ignore_patterns("runtime", ".git"))
        text = (folder / "ship.toml").read_text()
        text = shipmod.edit(text, 'ship', 'code', 'checkout')
        for name, session in ship.sessions.items():
            text = shipmod.edit(text, f"sessions.{name}", "title", f"qd-drill {session.title}")
        (folder / "ship.toml").write_text(text)
        from .tmux import ship_socket
        socket = str(ship_socket(shipmod.load(folder)))
        pool_fence.mark(parent, created=pool_fence.creation('drill', ship.runtime))  # its own mkdtemp
        pool_fence.stage_copy(parent, folder, ship.folder, socket=socket)  # before anything of it starts
        copied = shipmod.load(folder)
        programs = {spec.for_pool(pool).harness for spec in copied.seats.values() for pool in spec.pools}
        for program in sorted(programs & (ship.program_pins.keys() | copied.program_pins.keys())):
            shipmod.stage_program_pin(ship, copied, program)
        mark_disposable(copied, Tmux(socket, ship=True, name=copied.name))
        return copied, parent
    except BaseException:
        shutil.rmtree(parent)
        raise


def synthetic_evidence(relative: Path) -> bool:
    """The generated drydock's delivery evidence and settlement snapshots."""
    parts = relative.parts
    if relative.suffix == ".json":
        return ((len(parts) == 3 and parts[:2] == ("post", "attempts"))
                or (len(parts) == 4 and parts[:2] == ("post", "pending"))
                or drill_settlement.selected(relative))
    return len(parts) >= 4 and parts[0] == "seats" and parts[2] == "home" and is_evidence_file(Path(*parts[3:]))


def keep_evidence(folder: Path, destination: Path, *, selected=None, folder_name: str | None = None) -> Path | None:
    """Copy the scratch's regular files, bounded, into a new folder of its name under ``destination``: what a test
    keeps when it fails, timer.out among them. Links are never followed and other file types never read. Each file is
    judged by its opened descriptor: a regular file of this user's own, the same one the walk saw, with one link; and
    the bounds hold on the bytes actually read, so a file that grows meanwhile is refused, not copied past them. A file
    refused is named in ``evidence-skipped.txt`` and nothing of its content is kept. Never raises: the drill's own
    result stands."""
    import stat

    try:
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept = destination / (folder_name or folder.name)
        kept.mkdir(mode=0o700)
    except OSError:
        return None
    skipped, total = [], 0
    for top, folders, names in os.walk(folder, followlinks=False):
        folders.sort()  # one order, so the total bound always keeps the same files
        here = Path(top)
        for name in sorted(names):
            path = here / name
            relative = path.relative_to(folder)
            if selected is not None and not selected(relative):
                continue
            try:
                seen = path.lstat()
                if not stat.S_ISREG(seen.st_mode):
                    skipped.append(f"{relative}: not a regular file")
                    continue
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                try:
                    info = os.fstat(descriptor)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                        skipped.append(f"{relative}: not a regular file of this user's own")
                        continue
                    if (info.st_dev, info.st_ino) != (seen.st_dev, seen.st_ino):
                        skipped.append(f"{relative}: replaced while it was read")
                        continue
                    if info.st_nlink != 1:
                        skipped.append(f"{relative}: {info.st_nlink} links")
                        continue
                    bound = min(EVIDENCE_FILE_LIMIT, EVIDENCE_TOTAL_LIMIT - total)
                    data = bytearray()
                    while len(data) <= bound:
                        chunk = os.read(descriptor, min(1 << 16, bound + 1 - len(data)))
                        if not chunk:
                            break
                        data += chunk
                finally:
                    os.close(descriptor)
                if len(data) > bound:
                    skipped.append(f"{relative}: more than {bound} bytes, past the bound")
                    continue
                target = kept / relative
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with open(target, "xb") as copy:
                    copy.write(data)
                total += len(data)
            except OSError as error:
                skipped.append(f"{relative}: {type(error).__name__}")
    if skipped:
        try:
            (kept / "evidence-skipped.txt").write_text("\n".join(skipped) + "\n")
        except OSError:
            pass
    return kept


def run(ship: shipmod.Ship | None, keep: bool = False, life: int | None = None) -> tuple[bool, list[str]]:
    """``qd drill``: the exercise and its pass table; the temporary ship is removed unless kept.

    Its scratch lives ``life`` seconds from its first start, 30 minutes unless chosen (disposable_lease)."""
    private = ship is None
    previous_socket = os.environ.get('QD_TMUX_SOCKET')
    report = birth_channel()
    if report is not None and not private:
        report.close()
        raise ShipError(f'{BIRTH_CHANNEL_VARIABLE} is for the temporary drydock alone; nothing was started')
    if private:
        try:
            # Without a channel the drydock is made exactly as it always was; the channel alone is passed when given.
            ship, tmux, folder = temporary_drydock() if report is None else temporary_drydock(report)
        except BaseException:
            if report is not None:
                report.close()
            raise
        os.environ["QD_TMUX_SOCKET"] = tmux.socket
    else:
        ship, folder = temporary_copy(ship)
        tmux = Tmux.for_ship(ship)
    try:  # the root just made, by identity and creation token: only that folder is removed below
        made = scratch_teardown.made_binding(folder)
    except ShipError:
        made = None
    if made is None:
        made = {}  # both factories mark their root: one that does not prove it is kept, never removed unbound
    retained, failure = None, None
    try:
        if life is not None:
            from . import disposable_lease
            disposable_lease.set_life(folder, life)  # before anything of it starts
        exercise = Drill(ship, tmux)
        checks = exercise.run()
        passed = all(c.passed for c in checks)
        # A truncated installed-command log should name its failures before its passes.
        lines = [str(c) for c in sorted(checks, key=lambda c: c.passed is not False)]
        lines.append(f"{'all' if passed else sum(not c.passed for c in checks)} {'passed' if passed else 'failed'} of {len(checks)} checks")
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            if not keep:
                try:
                    seatmod.bring_down(ship, tmux)
                finally:
                    if evidence := os.environ.get(EVIDENCE_VARIABLE):
                        # A test's copy of the whole scratch, timer.out included, kept only if that test fails. It is
                        # taken before the private server's close, which may raise.
                        with suppress(Exception):  # diagnostics never replace the drill's own failure
                            keep_evidence(pool_fence.root_of(folder) or folder, Path(evidence))
                    if private and (evidence := os.environ.get(FAILURE_EVIDENCE_VARIABLE)):
                        with suppress(Exception):
                            if (runtime := getattr(ship, 'runtime', None)) is not None:
                                keep_evidence(runtime, Path(evidence), selected=synthetic_evidence,
                                              folder_name=folder.name)
                    if private and not tmux.close():
                        raise TmuxError(f'private drill cleanup held: {tmux.held}; retained ship {ship.folder}')
                    # Its programs are ended: every renewal is carried before anything of the scratch goes.
                    _, retained = scratch_teardown.remove(folder, made=made)
                    if retained and failure is not None:
                        failure.add_note(retained)
        finally:
            if private:
                if previous_socket is None:
                    os.environ.pop('QD_TMUX_SOCKET', None)
                else:
                    os.environ['QD_TMUX_SOCKET'] = previous_socket
            if report is not None:
                report.close()  # after the private server's close: no birth can follow it
    if retained:
        lines.insert(0, f"FAIL  cleanup: {retained}")
        passed = False
    if keep:
        session = next(iter(ship.sessions.values())).title
        lines.append(f'kept: ship {ship.folder} · {tmux.attach_command(session)}')
    return passed, lines

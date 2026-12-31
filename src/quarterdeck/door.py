"""The Door: the one path anything is typed through (law: one-door).

Everything typed into a seat goes through one path, in one process. It clears what it knows how to clear. Where it
can read the input box, it types once into an empty box (the message, with at most the one head the service adds at
delivery to tell the seat a change to its standing orders) and checks the box as the program shows it. It leaves
alone a box holding text it did not type. Where it cannot read the screen, it does not stop: it types the message
once, unless the screen shows a sign of a kind the ship names, which it does not type into: it holds that one
delivery and wakes a systems seat at once. Where an unread screen shows a list of choices and no input box, it first
refuses the choice with the program's own measured safe 'no', which grants and trusts nothing, and then delivers as
usual. Either way it submits, and confirms by the record. A delivery made without reading the screen is noted on the
seat's watch. For a setting the program can change while it runs, this same path may instead type the program's own
measured command once into a seat no human owns, only when the seat is idle and its box reads empty. It records the
act before it types, checks the box, and records the outcome once it has found the requested setting in the record
or on the screen. If it cannot confirm the change, it holds and does not type again. Where it cannot confirm, it
looks once more, record first: text still in the box it submits; a message the record shows it counts as delivered;
and a message that neither shows it types once more into an idle seat. What it still cannot settle it holds, and
never types again by itself. Any other choice on a screen it does not know is pressed through qd only by a systems
seat, through this same path, in a seat no human owns, recorded before it is pressed; it never chooses what spends
money, adds paid credit, moves a seat onto a key paid by use, shares the human's data or types a password. Into a
session the human owns, it types only when a message waits there, no watch is armed and the box is empty. Only the
service calls ``deliver``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import time
from uuid import uuid4
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from . import durable, ledger as ledgermod, pending, input_receipt, quota, pane_obstruction, trusted_files
from .harness.base import Harness, Screen, record_fingerprint
from .harness.capabilities import (ProviderWaitScreen, complete_box_wrap_rules, complete_box_wrap_slack,
                                   activity_unseen_reader, crew_census_reader, crew_composer_reader,
                                   crew_turn_hold, crew_working_hold,
                                   first_composer_reader, held_box_wrap_rule, known_holds,
                                   persistent_screen_queue, plain_capture_reader, provider_wait_reader,
                                   resumed_turn_reader, screen_forms, startup_animation_reader)
from .harness.types import _cells, held_box_matches
from .quota import reset_text, stamp
from .seat import Launched, Seat, process_alive
from .ship import ShipError
from .tmux import Pane, TmuxError

CONFIRM_SECONDS = 5.0
BOX_SECONDS = 2.0  # the short checks' bound; a paste's box wait past it is logged
# The safety stop on a paste's box: the door waits for the box to show the message, its event, and stops here only
# for a box that never does; below the service loop's 30 s busy line (one seat's wait holds the loop).
PASTE_SHOWN_SECONDS = 20.0
UNREAD = "screen not read; typed and confirmed by the record"  # law: one-door
# In the seat's trusted folder: the latest delivery typed without reading the screen, shown by qd watch. Named here,
# not in trusted_files, which every record reader's stamp hashes.
UNREAD_NOTE = "unread-delivery.json"
# Also there: each list of choices the door refused with its safe 'no' and that did not clear, by a digest of the
# list's rows (unread_screen.list_mark, never its text) and launch, with the message whose delivery pressed it: the key
# goes once for that list in that launch, across retries, messages and restarts.
REFUSED_NOTE = "refused-choices.json"
REFUSED_KEEP = 32  # the newest refusals kept; a launch's own are the only ones read
HEAD = "qd > "  # every message the service types begins with it: the standing-orders head and the message's own
# The reading of a crew seat's screen whose box the door cannot read: it types into it all the same (law: one-door).
# A box it can read keeps every rule it has: empty, and its activity known.
REFUSABLE = "screen not read: a list of choices, refused with its safe no"
UNREAD_REASONS = ("box not found on the screen",)
ACTIVITY_UNKNOWN = "current activity unknown"
# The reading of a crew seat whose box reads empty and whose record shows its last turn closed, but whose program's
# activity the screen did not show either way: it types once and confirms by the record (law: one-door). Only where
# the program's own reader positively says the activity was not seen (capabilities.activity_unseen_reader); a live
# sign it sees still holds, and an unknown alone never opens.
UNSEEN = "activity not seen; turn closed, typed once and confirmed by the record"
# An unseen admission needs its whole evidence again after the paste and again before the Enter, whatever the activity
# now reads: a live sign, a known working or rest, a newly open turn, or a pane fact gone holds it without the Enter.
UNSEEN_CHANGED = "evidence for a delivery admitted with its activity unseen changed {when}"
SETTLE_SECONDS = 0.1
ESCAPE_MARGIN = 0.3  # beyond tmux's escape-time, for a program's own escape timeout, before anything more is sent
ANSWER_SECONDS = 5.0
TRANSCRIPT_LINES = 2000  # scrollback read for an echo: a long message's echo climbs above the screen
UNCAPTURED = object()
PROVIDER_WAIT = 'working, waiting on the provider'
PROVIDER_WAIT_ALARM = f'{PROVIDER_WAIT} beyond the ordinary stall bound'
_clock, _sleep = time.monotonic, time.sleep  # the box wait's clock, injected by its tests


def fold_head(pattern: str | None) -> str:
    """The literal start of a fold placeholder's pattern: its characters up to the first regular-expression operator,
    escapes undone. All of it for a fold with no variable part ('[Pasted ~4 lines]'), else its words before the
    count ('[Pasted text #')."""
    head, at = [], 0
    while pattern and at < len(pattern):
        char = pattern[at]
        if char == "\\" and at + 1 < len(pattern) and not pattern[at + 1].isalnum():
            head.append(pattern[at + 1])
            at += 2
        elif char == "\\" or char in ".^$*+?{}[]|()":
            break
        else:
            head.append(char)
            at += 1
    return "".join(head)


def cannot_become(box, drawn: str | None) -> bool:
    """A box that cannot become the message as drawing goes on: not empty, and its visible characters are the start
    neither of the message's text nor of its fold placeholder's (``box.folded``). Whitespace is set aside, since a
    program wraps and pads a box. The adapters' matchers compare whole drawings and cannot say "a prefix of it", so
    this is the door's own test. A fold is read by its literal head (fold_head): a box that begins with it, or is
    its start, may still become the fold. That errs only towards waiting, never towards giving a real fold up early;
    an unread or empty box may still fill."""
    if drawn is None or not drawn.strip():
        return False
    shown = "".join(drawn.split())
    if "".join(box.text.split()).startswith(shown):
        return False
    head = "".join(fold_head(getattr(box, "folded", None)).split())
    return not (head and (shown.startswith(head) or head.startswith(shown)))


def mouse_reporting_hold(modes: dict[str, bool] | None) -> str | None:
    """A mouse press needs both SGR encoding and a mode that reports button presses."""
    if not modes:
        return "SGR mouse reporting could not be read"
    if not modes["sgr"]:
        return "SGR encoding is off"
    if not (modes["button"] or modes["all"] or modes["standard"]):
        return "press reporting is off"
    return None


CAPTURE_BUSY = 'screen busy for one capture; read again next pass'  # PrivateNamespaceBusy at the capture alone


@dataclass(frozen=True)
class Reading:
    """Can the typing path deliver: open, or obstructed with the reason and what clears it."""

    open: bool
    reason: str = ""
    clears: str = ""
    working: bool | None = None
    waiting: bool = False
    diagnostic: str = ""  # reason metadata only; never changes whether the door is open
    display_reason: str = ""  # presentation only; admission and repeated-frame confirmation keep reason
    named_hold: bool = False  # retain the reason in the ship status line
    provider_wait: tuple[str, int, str, str] | None = None
    unread: bool = False  # open on a crew seat's screen the door cannot read: typed, then confirmed by the record
    unseen: bool = False  # open on an empty box after a closed turn, activity not seen: typed, confirmed by the record
    unseen_label: str = ""  # and the fixed words of its class, as the seat's watch shows them

    def __str__(self) -> str:
        if self.open:
            text = (UNREAD if self.unread else f"{UNSEEN}: {self.unseen_label}" if self.unseen
                    else "activity unknown" if self.working is None
                    else ("open, queues" if self.working else "open"))
        elif self.waiting or self.reason == PROVIDER_WAIT or self.reason.startswith('held: '):
            text = self.reason
        else:
            text = f"obstructed: {self.display_reason or self.reason}, {self.clears}"
        return f"{text}; {self.diagnostic}" if self.diagnostic else text


def echoed(echo: str, wanted: str) -> bool:
    """Whether a transcript echo is the wanted text; a program may cut a long echo short with an ellipsis."""
    flat = " ".join(echo.split())
    if flat.endswith("…"):
        return len(flat) > 1 and wanted.startswith(flat[:-1].rstrip())
    return flat == wanted


# The diagnostic of a 'working, program does not queue' hold that the record decided, not the screen
# (Door.record_turn_holds).
RECORD_TURN = "its record shows the turn open"

# A withholding's named hold that can clear with no change on the screen: a recorded turn failure
# (turn_failure.obstruction).
TURN_FAILURE_HOLD = 'turn-failure'


@dataclass(frozen=True)
class FirstWitness:
    """Evidence specific to the first composer. Never counts as a closed turn."""
    pane: Pane
    launch: Launched
    stamp: tuple
    home: tuple
    records: tuple


@dataclass(frozen=True)
class Delivery:
    result: str
    detail: str = ""
    # The named hold a withholding was decided on (TURN_FAILURE_HOLD), carried out of the decision as it is made, so the
    # service can read that hold again before another attempt (Service._due): never read back from the detail's words.
    hold: str | None = None

    def __str__(self) -> str:
        return f"{self.result}: {self.detail}" if self.detail else self.result


class Door:
    # Only an interactive type sets this on its own door. Ordinary deliveries never yield inside admission.
    act_checkpoint = None
    unread = False  # a delivery's own state, set at its start; the default holds for a door built without one
    unseen = False  # likewise: this delivery was admitted on an empty box after a closed turn, activity not seen
    unseen_witness = None  # and the witness of the capture that admitted it so, pinned at the last check before paste
    unseen_lost = False  # and its paste's wait saw a frame without that evidence: held, never evaluated again
    read_first_composer = True  # standalone readings, including a probe before reservation
    first_capture = first_blocked = None
    first_reservation = None
    first_paste = first_payload = None
    refused = False  # this delivery refused a list of choices: never twice, never typed unread after
    refusal_failed: str | None = None

    def __init__(self, seat: Seat):
        self.seat = seat
        self.harness = seat.harness
        self.tmux = seat.tmux
        self.proof = None
        self.before_submit = None
        self.after_paste = None
        self.submit_frame = None
        self.paste_started = False
        # The last delivery's submit key, a reading for its caller and never a decision here: None while no key was
        # sent, 'sending' from just before the one key send until it returns (a raise leaves it so: the outcome is
        # unknown), and 'sent' once it returned.
        self.submit_key = None
        self.captured_pane = None
        self._comparison_pane = None
        self.captured_text: str | None = None
        self.capture_failed = False
        self.capture_busy = False  # read before any capture (reading(None), initial_obstruction(None)): not busy
        self.crew_rest = False
        self.census_reason = None
        self.capture_witness = None  # the launch and retained record unchanged across the last capture, or None
        self.first_capture = self.first_blocked = None
        self.first_paste = self.first_payload = None
        self._box_wait_timed_out = False
        self.unread = False
        self.unseen = False
        self.unseen_witness = None  # the witness of the capture that admitted this delivery unseen, pinned before paste
        self.unseen_label = ''  # and the fixed words of the class it was admitted under, kept through the Enter
        self.unseen_lost = False  # its paste's wait saw a frame that lost that evidence: this paste is held
        self.composer_check = None  # the last capture's failed crew composer condition and launch (_crew_composer)
        self.refused = False  # this delivery has refused a list of choices: never twice, never typed unread after
        self.refusal_failed = None  # this delivery was admitted on a screen the door cannot read (law: one-door)
        self.human_wake = False
        self.opening_owner = None
        self.observation_seconds: float | None = None
        self.since = datetime.now(timezone.utc)

    def screen(self, *, census=None) -> Screen | None:
        """Only idle.second can request a census, bound to its own launch and record state."""
        self.crew_rest = False
        self.census_reason = None
        found = self._screen()
        if census is not None:
            if found is None:
                self.census_reason = 'frame'
            elif not self.capture_witness:
                self.census_reason = 'witness'
            else:
                reader = crew_census_reader(self.harness.name, self.capture_witness[0][3])
                result = reader(self, found, self.capture_witness) if reader else 'launch'
                if type(result) is tuple and result == census:
                    self.crew_rest = True
                    self.composer_check = None
                    found = replace(found, box='', working=False)
                else:
                    # A valid proof for another launch or record state is unusable here.
                    self.census_reason = result if type(result) is str else 'witness'
        self.last_frame = (True, found)  # the frame every reading of this door was last made on (refused_frame)
        return found

    def refused_frame(self) -> tuple[bool, Screen | None]:
        """The last frame this delivery read before it returned: the one a withholding was decided on, never a later
        capture. (False, None) when it returned before reading any frame (a hold, a stopping service)."""
        return getattr(self, 'last_frame', (False, None))

    def _screen(self) -> Screen | None:
        self.captured_pane = None
        self.captured_text = None
        self.capture_failed = False  # the pane is there but its frame could not be read: not an absent program
        self.capture_busy = False  # that capture itself refused for one try by a private namespace's exclusive holder
        self.capture_witness = None
        # Where an unseen activity could be admitted (a crew seat whose program has its reader), the launch and the
        # retained record are witnessed just before the capture and again just after it; only an unchanged witness
        # binds the frame to them. Every other seat's capture is as before.
        self.first_capture = self.first_blocked = None
        crew = self.witnessing()
        before = self.closed_witness() if crew else None
        candidate = self.read_first_composer and crew and hasattr(self.seat, 'launch_stamp')
        initial = self._first_witness() if candidate and before is None else None
        screen = self._capture_screen()
        if before is not None and screen is not None and self.captured_pane is not None:
            self.capture_witness = before if self.closed_witness() == before else None
            if self.capture_witness and screen.box is None:
                screen = self._crew_composer(screen, before)
        if initial is not None and screen is not None and screen.box is None and self.captured_pane is not None:
            return self._first_composer(screen, initial)
        return screen

    def _first_witness(self) -> FirstWitness | None:
        """A new home with positively absent records. Never ask a retained launch to walk
        its history. An absent pin, a failed lookup or an empty join alone proves nothing."""
        try:
            launch = self.seat.launched()
            reader = first_composer_reader(self.harness.name, launch.version)
            if (not reader or launch.records_before != [] or launch.resume is not None or not launch.start
                    or not launch.pool or launch.when.tzinfo is None or not self.past_start_bound()):
                return None
            stamp = self.seat.launch_stamp()
            if not stamp or not stamp[0] or not process_alive(launch.pid, launch.start):
                return None
            home, trusted = self.seat.home, self.seat.trusted
            home_info = home.lstat()
            if not stat.S_ISDIR(home_info.st_mode):
                return None
            for path in (trusted / trusted_files.RECORD, trusted / trusted_files.READERS,
                         trusted / trusted_files.LAUNCHES, home / 'conversations.owned'):
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                return None
            from . import sandbox
            pane = self._fresh_pane()
            evidence = reader[0](launch, sandbox.program_argv(launch.argv), home, pane)
            if evidence is None:
                return None
            # No discovery join here. Even publish=False can start a record scan if a
            # candidate appears. The adapter has proved the entire native tree empty.
            if self.seat.launched() != launch or self.seat.launch_stamp() != stamp:
                return None
            return FirstWitness(pane, launch, stamp, (home_info.st_dev, home_info.st_ino), evidence)
        except (OSError, ValueError, TypeError, AttributeError, ShipError):
            return None

    def _first_composer(self, screen, initial):
        """Only loss of positive evidence across this capture blocks unread admission.
        Without the pre-capture witness the usual reading stands, whatever the shape."""
        from . import unread_screen
        reader = first_composer_reader(self.harness.name, initial.launch.version)
        found = reader[1](screen, initial.pane, self.first_payload) if reader else None
        if not found or unread_screen.sign(self.harness.name, screen.text) or self.pane_obstruction():
            return screen
        if self.captured_pane != initial.pane or self._first_witness() != initial:
            self.first_blocked = screen
            return screen
        box, layout = found
        self.first_capture = initial, layout
        return replace(screen, box=box, working=False)

    def _first_reservation(self, proof, text, phase, shown=None):
        """Read the independent journal and the one order it names. Only phase and
        the checked draft may change between admission, paste and submit."""
        from . import post, post_dir, post_timer
        if proof is None or not text.endswith('\n') or not text.startswith(HEAD + 'order from '):
            return None
        try:
            journals = pending.active(self.seat)
            data = proof.data
            if (len(journals) != 1 or journals[0].path != proof.path or journals[0].data != data
                    or data['phase'] != phase or data['shown'] != shown or data['record'] is not None
                    or data['payload'] != text or not post.id_sender(data['message'])
                    or data['attempts'] != [proof.path.name] or not proof.path.name.startswith(data['message'] + '-')
                    or not proof.same_launch(self.seat)):
                return None
            # Read just the named order. No store inventory on the delivery path.
            path = post.Store(self.seat.ship.runtime).dir / (data['message'] + '.json')
            message = post.Message.from_json(post_dir.read_text(path, limit=post.DROP_MAX_BYTES))
            if message.id != data['message'] or message.to != self.seat.name or message.kind != 'order':
                return None
            # The timer label is outside the immutable JSON. Rebuild the exact
            # local envelope on every check, including after the final callback.
            if text == post.typed([post_timer.view(self.seat.ship.runtime, message)]):
                return proof.path, dict(journals[0].data, phase='prepared', shown=None)
        except (OSError, ValueError, AttributeError, KeyError, TypeError, ShipError):
            return None
        return None

    def _crew_composer(self, screen, witness):
        """Read only the measured crew forms that need a retained record across the capture."""
        from . import unread_screen
        key = witness[0]
        reader = crew_composer_reader(self.harness.name, key[3])
        if not reader:
            return screen
        found, failed = reader(screen, self.captured_pane, key, self._fresh_pane, self.seat.launched, steps=True)
        if not found:
            # the reader's own failed condition of the measured form, bound to this capture's launch; None where what
            # declined it is no condition of the form
            self.composer_check = (failed, key) if failed else None
            return screen
        if (not self.past_start_bound() or self.pane_obstruction()
                or unread_screen.sign(self.harness.name, screen.text)):
            return screen  # another hold, not the form: nothing is named for it
        box, active = found
        # Only positive activity stands on its own. Rest also needs the latest timed turn on this
        # same record, even after the paste. A visible draft stays occupied if the turn is still open.
        if not active and self.closed_quiet(latest=True):
            return replace(screen, box=box, working=False)
        if (active or box) and self.closed_witness() == witness:
            return replace(screen, box=box, working=True if active else None)
        if not active:
            self.composer_check = ('record-rest', key)  # the resting layout matched; its record did not prove rest
        return screen

    def witnessing(self) -> bool:
        """A crew seat whose program has an unseen reader (capabilities.activity_unseen_reader)."""
        return (getattr(getattr(self.seat, "session", None), "human", None) is False and not self.human_wake
                and activity_unseen_reader(self.harness.name) is not None)

    def closed_witness(self) -> tuple | None:
        """The current launch (pane, pid, start, version), its retained record's path and that record's fingerprint,
        read without joining or writing anything; None where any of them is absent, unretained or unreadable."""
        try:
            launched = self.seat.launched()
            if launched is None:
                return None
            record = self.seat.lookup_record()
            if record is None or not self.seat._join_retained(record, launched):
                return None
            key = (launched.pane, launched.pid, launched.at, launched.version)
            if any(part is None for part in key):
                return None
            return key, str(record), record_fingerprint(record)
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _capture_screen(self) -> Screen | None:
        self.composer_check = None  # per capture: the crew composer's failed condition, for a wait's diagnostic alone
        try:
            if hasattr(self.seat, 'read_pane'):
                found = self._capture(self.seat.read_pane)
                if found is None:
                    return None
                pane, text = found
            else:
                pane = self.seat.pane()
                if pane is None or pane.dead:
                    return None
                text = self._capture(lambda: self.tmux.capture(pane.id))
            self.captured_pane = pane
            screen = self.known(self.padded(self.read_frame(pane, text)))
            self.captured_text = text
            return screen
        except (OSError, TmuxError):
            self.captured_pane = None
            self.capture_failed = True
            return None

    def _capture(self, read):
        """The capture itself. Only its own typed refusal by a private namespace's one-try shared lease is busy."""
        from .tmux import PrivateNamespaceBusy
        try:
            return read()
        except PrivateNamespaceBusy:
            self.capture_busy = True
            raise

    def _fresh_pane(self):
        """This seat's live pane read afresh, uncached, after a capture, for a screen-form witness that must see the
        pane unchanged across it; None where it cannot be read. Its failure is never the capture's: a TmuxError, an
        OSError or a ValueError (Seat.pane reads the launch first, and an unreadable launch is one) leaves the captured
        screen as it is and only withholds that witness (capture_failed untouched)."""
        read = getattr(self.seat, 'pane', None)
        if read is None:
            return None
        try:
            return read()
        except (TmuxError, OSError, ValueError):
            return None

    def read_frame(self, pane, text: str) -> Screen:
        """Interpret the captured frame with evidence specific to its launch."""
        read_launch = getattr(self.seat, 'launched', None)
        if read_launch is not None and (wait_reader := provider_wait_reader(self.harness.name)):
            if wait := wait_reader(text, pane, read_launch):
                return wait
        at_width = getattr(self.harness, 'screen_at_width', None)  # optional: a reader that needs the pane's width
        width = getattr(pane, 'width', None)
        screen = (at_width(text, width) if at_width is not None and type(width) is int and width > 0
                  else self.harness.screen(text))
        dialog = getattr(self.harness, 'limit_dialog', None)
        if read_launch is not None and dialog is not None:
            if (match := dialog(screen, pane, read_launch)) is not None:
                limit, launch = match
                pool = self.seat.pool_for_launch(launch)
                if (launch.pool == pool.name and pool.kind == 'subscription'
                        and pool.provider == self.harness.native_provider):
                    return limit
        if read_launch is not None and (witness := plain_capture_reader(self.harness.name)):
            # This pane's own geometry and launch, bound to the plain composer read from it (no width is inferred). A
            # witness that must see the pane unchanged across the capture may read it once more (_fresh_pane).
            screen = witness(screen, pane, read_launch, fresh_pane=self._fresh_pane) or screen
        forms = screen_forms(self.harness.name)
        if forms is not None and read_launch is not None:
            if question := forms.interruption(screen, pane, read_launch):
                return replace(screen, interruption=question)
            read_control = getattr(self.seat, 'read_control_frame', None)
            if read_control is not None and forms.empty_box(screen, pane, read_launch, read_control):
                return replace(screen, box="")
        animation = startup_animation_reader(self.harness.name)
        if animation is not None and animation(screen) and self.starting_up():
            # A new launch's empty composer under its start-up animation: starting, never a writable box, until a
            # clean frame. Past the start-up bound the frame reads as before, so a lasting one still raises its alarm.
            return replace(screen, box=None, starting=True)
        return screen

    def padded(self, screen: Screen | None) -> Screen | None:
        """A composer whose one row is only padding, in a program that draws typed spaces like its padding,
        reads empty only where the visible terminal cursor sits on the empty composer's first cell, as the adapter
        names it. The cursor is read with a second frame in one bracket of identical readings; that frame must
        read the same box with the cursor on that same cell. A person's typed spaces move the cursor, so they stay
        text in the box and the human waking line is never typed after them. A cursor that cannot be read, hidden,
        moving or elsewhere leaves the box as the reader read it."""
        if screen is None or screen.fresh is not None:
            return screen  # the fresh form is settled by known(), by its launch's evidence and, for a person, this cursor
        return replace(screen, box="") if self.cursor_at_first_cell(screen) else screen

    def cursor_at_first_cell(self, screen: Screen) -> bool:
        """Whether the visible terminal cursor, read with a second frame in one bracket of identical readings by the
        same process, sits on the cell the adapter names as this composer's first, and that frame reads the same."""
        cell = self.harness.empty_cell(screen)
        read = getattr(self.seat, 'read_control_frame', None)
        if cell is None or read is None:
            return False
        frame = read()
        if (frame is None or frame.cursor_visible is not True or frame.cursor != cell
                or (self.captured_pane is not None and frame.pane.pid != self.captured_pane.pid)):
            return False
        again = self.harness.screen(frame.text)
        return (again.box == screen.box and again.working == screen.working and again.fresh == screen.fresh
                and self.harness.empty_cell(again) == cell)

    def known(self, screen: Screen | None) -> Screen | None:
        """A composer the adapter knows only as fresh reads as the measured empty idle composer where this
        launch's own evidence settles its question: the framework's recorded press that cleared it, or the
        adapter's own seed named in the launch record and marked in the home. Without that evidence it stays
        unknown, so every reader of the door's capture, the human waking line's included, sees one reading.
        The measured form draws nothing under its footer, no working sign: it reads not working.

        In a person's own session the fresh form reads idle only where the cursor sits on its first cell, as for the
        ordinary composer (padded): the program draws typed spaces like its padding, so a person's spaces before any
        turn stay unknown and the waking line is never typed after them. A crew seat's fresh form is as before."""
        if screen is not None and screen.fresh is not None and (
                self.answered_and_cleared(screen.fresh) or self.seeded(screen.fresh)):
            if self.seat.session.human and not self.cursor_at_first_cell(screen):
                return screen
            return replace(screen, box="", unknown=None, fresh=None, working=False)  # the measured form, in its own launch
        return screen

    def echoes(self) -> tuple[str, ...]:
        """The inputs the transcript shows, read with scrollback, since a long message's echo reaches above the screen."""
        if hasattr(self.seat, 'read_pane'):
            found = self.seat.read_pane(history=TRANSCRIPT_LINES)
            return self.harness.screen(found[1]).echoes if found else ()
        pane = self.seat.pane()
        if pane is None or pane.dead:
            return ()
        return self.harness.screen(self.tmux.capture(pane.id, history=TRANSCRIPT_LINES)).echoes

    def adapter_hook(self, name):
        """No additional I/O for adapters retaining the default no-op hook."""
        hook = getattr(self.harness, name, None)
        return None if hook is None or getattr(hook, "__func__", None) is getattr(Harness, name) else hook

    def adapter_state(self):
        """Current fresh-join facts only; resumed field recency is unproved."""
        if self.seat.session.human and not self.human_wake:
            return None
        from . import record_owner
        from .turn_failure import metadata
        try:
            launched = self.seat.launched()
            if (record_owner.launch_reader(launched) != self.harness.name
                    or launched.resume is not None):
                return None
            pane = self.seat.pane()
            if pane is None or pane.dead or pane.id != launched.pane or pane.pid != launched.pid:
                return None
            pointer = self.seat.trusted / trusted_files.RECORD
            registry = self.seat.trusted / trusted_files.READERS
            journal = self.seat.trusted / trusted_files.LAUNCHES
            pin, ownership, launches = metadata(pointer), metadata(registry), metadata(journal)
            if not pin.strip():
                return None
            path = Path(pin.strip())
            if (not path.is_absolute() or not isinstance(launched.records_before, list)
                    or not all(isinstance(item, str) and item for item in launched.records_before)
                    or path in {Path(item) for item in launched.records_before}):
                return None
            names = set()
            for line in ownership.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    return None
                if row.get("record") == str(path):
                    names.add(row.get("harness"))
            if names != {self.harness.name}:
                return None
            joined = set()
            for line in launches.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    return None
                if row.get("at") == launched.at:
                    joined.add((row.get("record"), row.get("pool"), row.get("harness")))
            if joined != {(str(path), launched.pool, self.harness.name)}:
                return None  # a historical reader binding supplies no current join
            before = record_fingerprint(path)
            first, conversation = self.harness.first_timestamp(path), self.harness.session_id(path)
            if (not isinstance(first, datetime) or first.utcoffset() is None or launched.when.utcoffset() is None
                    or first < launched.when or not isinstance(conversation, str) or not conversation):
                return None
            state = self.harness.state(path)
            if state.conversation != conversation:
                return None  # native state must positively identify this fresh conversation
            pane = self.seat.pane()
            if (self.seat.launched() != launched or metadata(pointer) != pin
                    or metadata(registry) != ownership or metadata(journal) != launches
                    or pane is None or pane.dead or pane.id != launched.pane or pane.pid != launched.pid
                    or record_fingerprint(path) != before):
                return None
            return state
        except (OSError, ValueError, TypeError, UnicodeError):
            return None  # absence/unreadable/changing evidence is unknown

    def turn_hold(self) -> str | None:
        from .turn_failure import error_hold

        if reason := error_hold(self.seat):
            return f'held: {reason}'
        return None

    def adapter_obstruction(self, screen=UNCAPTURED) -> str | None:
        if reason := self.turn_hold():
            return reason
        hook = self.adapter_hook("delivery_obstruction")
        if hook is None:
            return None
        if self.seat.session.human and not self.human_wake:
            return "a human owns this session; its watch delivers"
        if screen is UNCAPTURED:
            screen = self.screen()
        return hook(self.adapter_state(), screen)

    def wall(self, screen: Screen | None) -> str | None:
        """A quota wall on this seat's pool: the one the Ledger knows, or the banner on the screen.

        A reading, so nothing is written: the service persists what the record and the screen show
        on its own tick, and a banner the book already knows, even an expired one, is not news.
        """
        launched = self.seat.launched()
        from .seat import declared_launch_pool
        from .provenance import UNKNOWN
        default = UNKNOWN if getattr(self.seat, 'withdrawn_pool', None) is not None else self.seat.pool.name
        pool = declared_launch_pool(self.seat, launched, default)
        shown = self.harness.quota_wall(screen.quota, datetime.now(timezone.utc)) if screen and screen.quota else None
        if shown is not None and getattr(self.harness, 'limit_dialog', None) is not None:
            return f'{pool} {shown.reason} · reset unknown'
        # The service visits every door before it can file more post. Never spend
        # a busy timeout per seat before falling back to the visible banner.
        book = ledgermod.Ledger.reading(self.seat.ship.runtime / "ledger.sqlite", timeout=0)
        if book is not None:
            with book:
                try:
                    scope = quota.model_scope(self.seat, pool, running=True, screen=screen)
                    known = book.quota.blocked(self.seat.name, pool, scope=scope) or next(
                        iter(book.walls(self.seat.ship, scope=scope, pool=pool)), None)
                    if known:
                        return known
                    if shown is not None and book.quota.recognized(self.seat.name, shown):
                        return None  # an old banner the record has already placed in time
                except sqlite3.OperationalError:
                    pass  # a book written by an older service: the screen still speaks
        if shown is not None:
            # This is the provider's actual refusal on this screen, not another model's cached cap.
            model = quota.model_scope(self.seat, pool, running=True, screen=screen) if self.harness.model_scoped_quota else None
            label = f" (model {model.model})" if model is not None and model.model else ""
            if self.harness.model_scoped_quota and not label:
                label = " (own refusal; model unknown)"
            return f"{pool} {shown.reason}{label} · {reset_text(stamp(shown.resets_at), from_screen=True)}"
        return None

    def reading(self, screen=UNCAPTURED) -> Reading:
        """Omitted capture reads once; an explicitly unavailable frame never becomes idle."""
        from .turn_failure import obstruction
        if reason := self.turn_hold():
            return Reading(False, reason, 'needs a human')
        if reason := obstruction(self.seat):
            return Reading(False, reason, "needs a human")  # law: nothing-waits-silently
        if self.seat.session.human:
            from .recovery import held
            if reason := held(self.seat):
                return Reading(False, f"a human owns this session; {reason}", "needs a human")
            if not self.human_wake:
                return Reading(False, "a human's session", "its watch delivers")  # law: one-door
            from .human_wake import candidate_hold, eligible, screen_hold
            if reason := candidate_hold(self.seat, self.proof):
                return Reading(False, reason, "needs a human")
            if screen is UNCAPTURED:
                if reason := eligible(self.seat, proof=self.proof):
                    return Reading(False, reason, "needs a human")
                screen = self.screen()
            if reason := screen_hold(screen):
                return Reading(False, reason, "needs a human")
        if screen is UNCAPTURED:
            screen = self.screen()
        return self._reading(screen)

    def _reading(self, screen: Screen | None) -> Reading:
        """Read this captured frame, including absence, without taking another capture."""
        wait = screen.launch_key if isinstance(screen, ProviderWaitScreen) else None
        base = self._base_reading(screen)
        if (admitted := self.unread_admission(screen, base)) is not None:
            return self._record_first(admitted, screen)
        if (admitted := self.unseen_admission(screen, base)) is not None:
            return self._record_first(admitted, screen)
        reading = replace(base, diagnostic=self.pane_obstruction() or "", provider_wait=wait)
        display, reason = self.pane_diagnostic(screen)
        if display or reason:
            diagnostic = '; '.join(item for item in (reading.diagnostic, reason) if item)
            if screen.unknown is None or reading.reason != f'unknown dialog: {screen.unknown}':
                display = ''
            elif reading.diagnostic and getattr(self.harness, 'minimum_pane_heights', {}):
                display = 'input box needs a taller pane'
            reading = replace(reading, diagnostic=diagnostic, display_reason=display)
        return self._record_first(reading, screen)

    def _record_first(self, reading: Reading, screen: Screen | None) -> Reading:
        """READING, unless it would admit and the record shows this launch's turn open (record_turn_holds): then the
        door's 'working, program does not queue' hold, for time, named by its diagnostic. Every hold before it
        stands."""
        if reading.open and self.record_turn_holds(screen):
            return Reading(False, "working, program does not queue", "time", working=True, diagnostic=RECORD_TURN)
        return reading

    def record_turn_holds(self, screen: Screen | None) -> bool:
        """The record read first (law: record-first): a crew seat (never a person's session, a waking line or a hand)
        on a release whose screen defers to its record (capabilities.crew_turn_hold), whose retained record is joined
        to this very launch (closed_witness) and shows a turn open by the program's own reader (task_started with no
        task_complete or turn_aborted after it), the turn this launch's:
        - on a launch that resumed nothing, the record began at or after the launch, so every turn in it is this
          launch's;
        - on a resumed launch, the program's own reader, through capabilities.resumed_turn_reader, names the instant
          of the task_started that opened the open turn, as that row gave it and never a substituted time, and it is
          at or after this launch's start. A turn left open from before the relaunch keeps the screen route.
        The launch and the record are read again after the record and must be those read before it, unchanged.
        Anything unproved (no joined record, a record that cannot be read or that began before a fresh launch, a
        resumed launch's open turn with no start or one before the launch, a program with no such reader, a changing
        record) is no hold here, and the screen route decides as before; nothing here ever reads as idle."""
        if (screen is None or not self.witnessing()
                or getattr(getattr(self.seat, 'spec', None), 'role', None) == 'hand'):
            return False
        try:
            launched = self.seat.launched()
            version = getattr(launched, 'version', None) if launched is not None else None
            if not (isinstance(version, str) and crew_turn_hold(self.harness.name, version, screen)):
                return False
            witness = self.closed_witness()
            if witness is None or witness[0] != (launched.pane, launched.pid, launched.at, launched.version):
                return False
            pane = self.captured_pane
            if pane is not None and (getattr(pane, 'id', None), getattr(pane, 'pid', None)) != (launched.pane,
                                                                                                launched.pid):
                return False
            path, when = Path(witness[1]), launched.when
            if when.utcoffset() is None:
                return False
            if launched.resume is None:
                first = self.harness.first_timestamp(path)
                if not isinstance(first, datetime) or first.utcoffset() is None or first < when:
                    return False
                state = self.harness.state(path)
            else:
                reader = resumed_turn_reader(self.harness.name)
                if reader is None:
                    return False
                state, started = reader(path)  # one reading: its state and its open turn's own start
                if not isinstance(started, datetime) or started.utcoffset() is None or started < when:
                    return False  # no start, or a turn left open from before this launch: the screen route decides
            if state is None or state.turn_open is not True:
                return False
            return self.closed_witness() == witness and self.seat.launched() == launched
        except (OSError, ValueError, TypeError, AttributeError):
            return False

    def unread_admission(self, screen: Screen | None, base: Reading) -> Reading | None:
        """A crew seat's screen the door cannot read does not stop it: it is typed into and confirmed by the record
        (law: one-door). Only where the reading failed for want of a reading: a box not found, or an unknown dialog that
        no known question names, on a captured frame of a live pane, past the program's start-up bound. A box it can
        read keeps its rules: it must be empty, and its activity known.
        Every known startup and question screen keeps its own reading first: the base reading's known questions and
        their measured answers, a frame inside the start-up bound, and a screen its program's reader names as one it
        holds on purpose (capabilities.known_holds). A failed capture, an absent program and every hold that is not
        about reading the screen stay as they are. A person's own session is never admitted.
        A screen showing a sign of a kind the ship names (unread_screen) is not typed into: that one delivery is held
        and the door's alarm wakes a systems seat at once; a list of choices with no box is first refused with the
        program's measured safe 'no' where one is measured, and otherwise held the same way. So is a program that
        refuses input while it works, as before."""
        crew = getattr(getattr(self.seat, "session", None), "human", None) is False  # unknown: a person's, never admitted
        if (base.open or not crew or self.human_wake or self.refused or screen is None
                or isinstance(screen, ProviderWaitScreen) or screen.interruption is not None or screen.box is not None
                or not (base.reason in UNREAD_REASONS or base.reason.startswith("unknown dialog: "))):
            return None
        if screen.unknown is not None and screen.unknown in known_holds(self.harness.name):
            return None  # a screen its program's reader knows and holds on purpose keeps that reading
        if not self.past_start_bound():
            return None  # inside the start-up bound, or unproved, a frame keeps its startup reading: those come first
        pane = self.captured_pane
        if pane is None or getattr(pane, "dead", None) is not False or getattr(pane, "in_mode", None) is not False:
            return None  # in copy mode the capture is tmux's view, and a key goes to tmux, not the program
        if self.pane_diagnostic(screen)[0] == "input box needs a taller pane" or self.pane_obstruction():
            return None  # a box the program measurably does not draw in this pane: known, and still held
        from . import unread_screen
        if kind := unread_screen.sign(self.harness.name, screen.text):
            if kind == "choices" and self.refusable(screen) is not None:
                return Reading(False, REFUSABLE, "dismissable")
            # Held for a systems seat, which the door's alarm wakes at once (Service.needs_human); nothing typed.
            return Reading(False, unread_screen.held(kind), "needs a human", named_hold=True)
        if self.first_blocked is screen:
            return Reading(False, "first composer lacks stable launch and record evidence", "needs a human")
        if screen.working is not False and not self.harness.queues_while_working(self.seat.spec):
            return Reading(False, "screen not read, and the program takes no input while it works", "needs a human")
        if screen.working is True and not self.queues_while_working(screen):  # the crew release's policy, for time
            return Reading(False, "working, program does not queue", "time", working=True)
        return Reading(True, UNREAD, working=screen.working, unread=True)

    def unseen_admission(self, screen: Screen | None, base: Reading) -> Reading | None:
        """A crew seat's empty box after a closed turn, whose activity the screen did not show, is typed into once and
        confirmed by the record (law: one-door). Only where the base reading held for that alone ('current activity
        unknown', box '' and working None), on a captured frame of a live pane out of copy mode, past the program's
        start-up bound, with no pane obstruction and no sign of a kind the ship names; where the program queues input
        while it works; where the launch and the retained record were witnessed unchanged across this frame's capture
        and that record shows the last turn closed and quiet (closed_quiet); and where the program's own reader
        positively says the activity was not seen (capabilities.activity_unseen_reader), never on unknown alone. Every
        hold the base reading reached first keeps its place, and a person's session is never admitted."""
        crew = getattr(getattr(self.seat, "session", None), "human", None) is False  # unknown: a person's, never admitted
        if (base.open or not crew or self.human_wake or self.refused or screen is None
                or isinstance(screen, ProviderWaitScreen) or base.reason != ACTIVITY_UNKNOWN or screen.box != ''
                or screen.working is not None or screen.unknown is not None or screen.interruption is not None
                or screen.starting or screen.fresh is not None or screen.queued):
            return None
        unseen = activity_unseen_reader(self.harness.name)
        if unseen is None or not self.harness.queues_while_working(self.seat.spec):
            return None
        if not self.past_start_bound():
            return None
        if not self.launch_pane():
            return None
        if self.pane_obstruction():
            return None
        from . import unread_screen
        if unread_screen.sign(self.harness.name, screen.text):
            return None  # a sign the ship names keeps the base hold
        label = unseen(screen)
        if not label or not self.closed_quiet():
            return None
        return Reading(True, UNSEEN, working=None, unseen=True, unseen_label=label)

    def launch_pane(self) -> bool:
        """The last capture's pane is live, out of copy mode, and the current launch's own pane and process; any fact
        absent or unreadable is no witness."""
        pane = self.captured_pane
        if pane is None or getattr(pane, "dead", None) is not False or getattr(pane, "in_mode", None) is not False:
            return False
        try:
            launched = self.seat.launched()
        except (OSError, ValueError, TypeError):
            return False
        pane_id, pid = getattr(pane, "id", None), getattr(pane, "pid", None)
        return (launched is not None and isinstance(pane_id, str) and type(pid) is int
                and getattr(launched, "pane", None) == pane_id and getattr(launched, "pid", None) == pid)

    def closed_quiet(self, *, latest=False) -> bool:
        """The last capture's witnessed record proves its last turn ended, and the launch and record are still those
        witnessed across that capture, unchanged by this read too. Proved ended is the record's own idle proof
        (idle.check): no turn open or unknown, nothing queued and no queue error, no input it holds, no pending tool
        it knows, and the last input inside a timed completion the record states; a record with no turn, or no proved
        last completion, is not closed. A tool state it leaves unknown (pending None) is taken as none for this alone,
        and no open or active tool may stand. No witness, a replaced launch or record, a record written since (a turn
        starting or ending), or a record the program cannot read is not closed."""
        from .idle import check
        witness = self.capture_witness
        if witness is None:
            return False
        try:
            state = self.harness.state(Path(witness[1]))
        except (OSError, ValueError):
            return False
        if self.closed_witness() != witness or state is None or state.open_tool is not None or state.active_tools:
            return False
        rest = replace(state, pending_tools=()) if state.pending_tools is None else state
        if latest:  # a plain composer at a break needs the last completion itself, as at the readiness gate
            rest = replace(rest, completed_turns=rest.completed_turns[-1:])
        return check(rest) is None

    def pane_diagnostic(self, screen: Screen | None) -> tuple[str, str]:
        """Measured empty-box geometry for this captured pane and its own launch, never admission."""
        heights = getattr(self.harness, 'minimum_pane_heights', {})
        pane = self.captured_pane
        rows = getattr(pane, 'height', None)
        if (not heights or screen is None or screen.box is not None or screen.interruption is not None
                or not self.harness.missing_box_known(screen)
                or pane is None or getattr(pane, 'dead', None) is not False or type(rows) is not int or rows <= 0):
            return '', ''
        try:
            launched = getattr(self.seat, 'launched', lambda: None)()
        except (OSError, ValueError, TypeError):
            return '', ''
        version = getattr(launched, 'version', None)
        pane_id, pid = getattr(pane, 'id', None), getattr(pane, 'pid', None)
        if (launched is None or not isinstance(pane_id, str) or type(pid) is not int
                or getattr(launched, 'pane', None) != pane_id or getattr(launched, 'pid', None) != pid):
            return '', ''
        label = f'{self.harness.display_name} {version or "(version unknown)"}'
        display = f'unknown dialog: {label}: {screen.unknown.removeprefix(self.harness.display_name + " ")}' if screen.unknown else ''
        if (height := heights.get(version)) is None or rows >= height:
            return display, ''
        return 'input box needs a taller pane', f'pane {rows} rows; {label} draws its box from {height} rows'

    def _base_reading(self, screen: Screen | None) -> Reading:
        """The existing admission reading; geometry diagnostics confer no authority."""
        if getattr(self.harness, 'requires_deferred_opening', False):
            from .launch_opening import hold
            if reason := hold(self.seat, self.opening_owner):
                return Reading(False, reason, "needs a human")
        if reason := self.adapter_obstruction(screen):
            clears = "time" if reason == "starting, waiting for the input box" else "needs a human"
            return Reading(False, reason, clears)  # law: nothing-waits-silently
        from .turn_failure import obstruction
        if reason := obstruction(self.seat):
            return Reading(False, reason, "needs a human")  # law: record-first
        wall = self.wall(screen)
        if hold := pending.held(self.seat, screen, self.proof, wall):
            return Reading(False, hold[0], hold[1], waiting=hold[2])
        if screen is None:
            if self.capture_busy:  # held, never typed into blind, and no person called: the next pass reads it again
                return Reading(False, CAPTURE_BUSY, "time")
            if self.capture_failed:
                return Reading(False, "screen could not be captured", "needs a human")  # never typed into blind
            return Reading(False, "no program in the pane", "qd up")
        if wall:
            return Reading(False, wall, "quota reset or another pool")
        if isinstance(screen, ProviderWaitScreen):
            return Reading(False, PROVIDER_WAIT, working=True)
        if screen.interruption is not None:
            if screen.interruption.click is not None:
                return self._question(screen)
            return Reading(False, screen.interruption.name,
                           "dismissable" if screen.interruption.dismissable else "needs a human")
        screen = self.known(screen)
        if screen.unknown is not None:
            return Reading(False, f"unknown dialog: {screen.unknown}", "needs a human")
        if screen.starting:
            return Reading(False, "starting, waiting for the input box", "time")
        if screen.box is None and not screen.text.strip():
            return Reading(False, "blank screen, the program is starting or drawing", "time")
        if screen.box is None:
            if self.starting_up():
                return Reading(False, "starting, the input box is not drawn yet", "time")
            return Reading(False, "box not found on the screen", "needs a human")
        if screen.box.strip():
            return Reading(False, "text in the box", "needs a human")
        if screen.working is None:
            return Reading(False, ACTIVITY_UNKNOWN, "time")
        if screen.working is True and not self.queues_while_working(screen):
            return Reading(False, "working, program does not queue", "time", working=True)
        if not self.harness.startup_ready(getattr(self.seat, 'home', None)):
            return Reading(False, "starting, waiting for the program's startup choice", "time")
        return Reading(True, working=screen.working)

    def queues_while_working(self, screen) -> bool:
        """Whether a message typed into SCREEN during a turn is taken as the door types it: the adapter's answer for the
        seat, and, for a crew seat (never a person's session, a waking line or a hand), its program's policy for the
        launch's release on this very screen (capabilities.crew_working_hold), read only where its working sign is
        positively seen. A launch that cannot be read keeps the adapter's answer."""
        if not self.harness.queues_while_working(self.seat.spec):
            return False
        if (screen is None or screen.working is not True or not self.witnessing()
                or getattr(getattr(self.seat, 'spec', None), 'role', None) == 'hand'):
            return True
        try:
            launched = self.seat.launched()
        except Exception:
            return True
        version = getattr(launched, 'version', None) if launched is not None else None
        return not (isinstance(version, str) and crew_working_hold(self.harness.name, version, screen))

    def past_start_bound(self) -> bool:
        """The launch is proved past its start-up bound; a launch that cannot be read is not."""
        try:
            launched = self.seat.launched()
            at = datetime.fromisoformat(launched.at) if launched is not None else None
        except (AttributeError, TypeError, ValueError, OSError):
            return False
        if at is None or at.tzinfo is None:
            return False
        return (datetime.now(timezone.utc) - at).total_seconds() >= self.harness.start_seconds

    def starting_up(self) -> bool:
        """Within the launch's start-up bound: a boxless frame then is the program drawing, not a fault."""
        launched = self.seat.launched()
        try:
            at = datetime.fromisoformat(launched.at) if launched else None
        except (TypeError, ValueError):
            return False
        if at is None or at.tzinfo is None:
            return False
        return 0 <= (datetime.now(timezone.utc) - at).total_seconds() < self.harness.start_seconds

    def short_pane_reason(self, text, pane) -> str:
        return self._short_pane_geometry(text, pane.width, pane.height) if pane is not None else ""

    def _short_pane_geometry(self, text, width, height) -> str:
        if self.seat.session.human:
            return ""
        measure = getattr(self.harness, "minimum_box_rows", None)
        if (measure is None or type(width) is not int or type(height) is not int
                or width < 1 or height < 1):
            return ""
        pane_measure = getattr(self.harness, 'minimum_pane_rows', None)
        if pane_measure is not None and getattr(self.harness, 'minimum_pane_heights', {}):
            try:
                launched = getattr(self.seat, 'launched', lambda: None)()
            except (OSError, ValueError, TypeError):
                launched = None
            version = getattr(launched, 'version', None)
            if type(rows := pane_measure(text, width, version)) is int:
                return (f'pane {height} rows; {self.harness.display_name} {version} draws this box from {rows} rows'
                        if rows > height else '')
        rows = measure(text, width)
        if type(rows) is not int or rows <= height:
            return ""
        return (f"pane too short: at least {rows} rows needed for the unfolded message "
                f"({height} available); enlarge the pane")

    def _diagnostic_identity(self):
        launched = self.seat.launched()
        return (dict(pane=launched.pane, pid=launched.pid, launch=launched.at,
                     harness=self.harness.name) if launched is not None else None)

    def pane_obstruction(self) -> str | None:
        """Read reason metadata without another pane query, capture, or evidence transition."""
        if self.seat.session.human:
            return None
        try:
            saved = pane_obstruction.reading(self.seat)
            if saved is None:
                return None
            value, journal = saved
            identity = self._diagnostic_identity()
            if identity is None or value['identity'] != identity:
                return None
            pane = self.captured_pane
            geometry = value['geometry']
            if pane is not None and (pane.dead or pane.id != identity['pane'] or pane.pid != identity['pid']
                                     or geometry != [pane.width, pane.height]):
                return None
            if reason := self._short_pane_geometry(journal['payload'], *geometry):
                return reason if pane is not None else f"last failed paste: {reason}"
        except (OSError, ValueError, KeyError, TypeError, AttributeError, TmuxError):
            pass  # optional diagnostic unknown; the ordinary admission reading is unchanged
        except ShipError as error:
            if not pane_obstruction.link_held(error):
                raise
            # a link at the marker: unknown, as above; the status line names it (pane_obstruction.held_links)
        return None

    def human_obstruction(self) -> tuple[Reading, str | None]:
        """Alarm evidence only: confirm an unknown frame twice, never grant Door authority."""
        if self.seat.session.human:
            reading = self.reading()
            # A reading whose own capture was busy is not looked at again: a second capture could reset the flag
            # its alarm rests on. Where the reading took none, this look is the capture, and its flag stands.
            if (not self.capture_busy and provider_wait_reader(self.harness.name)
                    and isinstance(screen := self.screen(), ProviderWaitScreen)):
                reading = replace(reading, provider_wait=screen.launch_key)
            return reading, reading.reason if reading.clears == 'needs a human' else None
        launched = self.seat.launched()
        screen = self.screen()
        reading = self._reading(screen)
        reason = reading.reason if not reading.open and reading.clears == 'needs a human' else None
        if reason and screen is not None and screen.interruption is None:
            unknown = (f'unknown dialog: {screen.unknown}' if screen.unknown is not None
                       else 'box not found on the screen' if screen.box is None and screen.text.strip() else None)
            if reason == unknown:
                busy = self.capture_busy  # the reading returned is the first capture's: so is its flag
                confirmed = self.screen()
                self.capture_busy = busy
                if (launched is None or self.seat.launched() != launched or confirmed is None
                        or confirmed.text != screen.text):
                    reason = None
        return reading, reason

    def initial_obstruction(self, screen: Screen | None) -> Reading | None:
        """Absence or an unknown initial frame holds without a replacement capture."""
        if reason := self.adapter_obstruction(screen):
            clears = "time" if reason == "starting, waiting for the input box" else "needs a human"
            return Reading(False, reason, clears)
        if (screen is None or (screen.working is None and screen.interruption is None) or screen.unknown is not None
                or (screen.box is None and screen.interruption is None)):
            reading = self._reading(screen)
            return None if reading.open else reading  # an unread crew screen is admitted (law: one-door)
        return None

    def answered_and_cleared(self, question: str) -> bool:
        """This launch's record shows ``question`` answered and cleared, on a version whose composer after it is measured."""
        launched = self.seat.launched()
        return (launched is not None and launched.version in self.harness.fresh_versions
                and any(item.get("question") == question and item.get("outcome") == "cleared"
                        for item in launched.answered or ()))

    def seeded(self, question: str) -> bool:
        """This launch's record and its home carry the adapter's own evidence that ``question`` was settled before launch."""
        launched = self.seat.launched()
        return launched is not None and self.harness.seeded_acknowledgement(question, launched, getattr(self.seat, 'home', None))

    def _question(self, screen: Screen) -> Reading:
        """Read whether the framework can answer the account holder's question."""
        question = screen.interruption
        launched = self.seat.launched()
        done = self.last_answer(launched, question)
        if done is not None and not (question.recurs and done.get("outcome") == "cleared"):
            return Reading(False,
                           f"{question.name}: {done.get('choice')} was pressed at {done.get('at')} and the question did not clear; "
                           "nothing more is pressed", "needs a human")
        if screen.unknown is not None:
            return Reading(False, f"{question.name}; {screen.unknown}; nothing is pressed", "needs a human")
        if screen.working:
            return Reading(False, f"{question.name}; answered {question.click} once the turn under it ends", "time")
        if not question.by_label:
            pane = self.captured_pane
            try:
                modes = self.tmux.mouse_modes(pane.id, pane.pid) if pane is not None else None
            except TmuxError:
                modes = None
            if reason := mouse_reporting_hold(modes):
                return Reading(False, f"{question.name}; {reason}", "needs a human", named_hold=True)
        return Reading(False, f"{question.name}; the framework answers it {question.click}", "dismissable")

    @staticmethod
    def last_answer(launched, question) -> dict | None:
        """This launch's latest recorded answer to ``question``, if any."""
        found = [item for item in ((launched.answered or []) if launched else []) if item.get("question") == question.name]
        return found[-1] if found else None

    def answer(self, screen: Screen) -> Screen | None:
        """Press the one choice the orders fix for this question, by its text, once in this launch (law: one-door).

        Only on an empty box, only where the program has asked for SGR mouse reports, and only on the frame
        read just before the press. The press is recorded in the launch before it is sent, then its outcome.
        A ``by_label`` question stands where the box was: it is pressed by the key its choice's own text names,
        found once on the screen. A ``recurs`` question is answered again only after a press that cleared it.
        """
        question = screen.interruption
        launched = self.seat.launched()
        done = self.last_answer(launched, question)
        if launched is None or (done is not None and not (question.recurs and done.get("outcome") == "cleared")):
            return screen  # once per launch, or once per showing: never pressed again over a press that did not clear
        found = self.seat.read_pane()
        if found is None:
            return screen
        pane, raw = found
        current = self.harness.screen(raw)
        box_read = current.box is None if question.by_label else current.box is not None and not current.box.strip()
        if current.interruption is not question or current.text != screen.text or current.working or not box_read:
            return current  # changed under us, or a turn still running (unmeasured there): nothing is pressed
        cell = choice_cell(current.text, question.click)
        if question.by_label:
            if cell is None or question.label_key is None:
                return current  # the choice not found once by its own text: nothing is pressed
        else:
            modes = self.tmux.mouse_modes(pane.id, pane.pid)
            if cell is None or mouse_reporting_hold(modes):
                return current
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = dict(question=question.name, choice=question.click, at=at, outcome="pressed")
        recorded = self.seat.record_answer(launched, entry)
        if recorded is None:
            return current
        if question.by_label:
            self.tmux.keys(pane.id, question.label_key)
        else:
            self.tmux.click(pane.id, *cell)
        after, cleared = current, False
        answer_seconds = getattr(self.harness, "answer_seconds", None)
        deadline = time.monotonic() + (ANSWER_SECONDS if answer_seconds is None else answer_seconds)
        while time.monotonic() < deadline and not cleared:
            time.sleep(SETTLE_SECONDS)
            found = self.seat.read_pane()
            if found is None:
                break
            after, cleared = self.harness.screen(found[1]), self.harness.question_cleared(found[1], question)
        self.seat.record_answer(recorded, dict(entry, outcome="cleared" if cleared else "did not clear"))
        return after

    def _dismissal_ready(self, screen: Screen | None) -> bool:
        if screen is None:
            return False
        if not getattr(self.harness, "dismissal_requires_activity", False):
            return True
        key = screen.interruption.key if screen.interruption is not None else None
        if key == "Escape":
            return screen.working is True
        if screen.working is not None:
            return True
        hook = self.adapter_hook('dismissal_key_without_activity')
        # Even an erroneous adapter declaration cannot authorize Escape on an
        # unknown turn. Only a measured startup choice's exact key may proceed.
        return key in ('Down', 'Enter') and hook is not None and hook(screen) == key

    def clear_known(self, screen=UNCAPTURED) -> Screen | None:
        """Dismiss a notice the adapter knows, once, and read again (law: one-door).

        Never while text sits in the box: a key pressed then could submit a person's draft.
        """
        if screen is UNCAPTURED:
            screen = self.screen()
        if self.seat.session.human:
            return screen  # no key of ours is ever pressed in a human's session; the person answers there
        if self.adapter_obstruction(screen):
            return screen
        if (not pending.held(self.seat, screen, self.proof) and screen and screen.interruption
                and screen.interruption.click is not None
                and (screen.box is None if screen.interruption.by_label else screen.box is not None and not screen.box.strip())):
            return self.answer(screen)
        if not self._dismissal_ready(screen):
            return screen
        if not pending.held(self.seat, screen, self.proof) and screen and screen.interruption and screen.interruption.dismissable and not (screen.box or "").strip():
            current = self.screen()
            if (not self._dismissal_ready(current) or current.interruption != screen.interruption
                    or (current.box or "").strip() or self.adapter_obstruction(current)):
                return current
            if self.proof and not self.proof.same_launch(self.seat):
                return current
            self.tmux.keys(self.seat.pane().id, screen.interruption.key)
            time.sleep(SETTLE_SECONDS)
            screen = self.screen()
        return screen

    def deliver(self, text: str, speed: str | None = None, confirm: bool = True, proof=None, verify=None, *,
                human_wake: bool = False, before_enter=None) -> Delivery:
        from . import post_view, pr_screen, shutdown
        self.submit_key = None
        self.last_frame = (False, None)  # this delivery's own frames only (refused_frame)
        runtime = getattr(getattr(self.seat, 'ship', None), 'runtime', None)
        if runtime is not None:
            # Every path that types meets this: while a hand's screen hold stands, its conversation holds an outsider's
            # text, and only the screen's own instruction, named in the hold, is typed there; never a control or text
            # with no message.
            data = getattr(proof, 'data', None)
            message = data.get('message') if isinstance(data, dict) else None
            if not pr_screen.admits(runtime, self.seat.name, message):
                return Delivery('withheld', pr_screen.SCREENING)
        # A jailed seat reads the post only through its view: bring it up to date before anything is typed, so the
        # message is there when the seat opens it. The message itself is typed whole either way.
        if runtime is not None and post_view.folder(runtime, self.seat.name).is_dir():
            try:
                post_view.refresh(runtime, self.seat.name)
            except (OSError, ValueError, ShipError):
                pass  # the service's next pass refreshes it again
        with shutdown.delivery(proof, runtime):  # the seat's own runtime: the stop takes part only in its own
            if proof and shutdown.requested():
                return Delivery('withheld', 'service stopping before paste')
            # Choose by the outer envelope alone, before any capture. A missing or
            # inconsistent reservation for an order must never select unread delivery.
            previous = self.read_first_composer
            if text.startswith(HEAD):
                self.read_first_composer = text.startswith(HEAD + 'order from ')
            try:
                delivery = self._deliver(text, speed, confirm, proof, verify, human_wake=human_wake,
                                         before_enter=before_enter)
            finally:
                self.read_first_composer = previous
                self.first_capture = self.first_blocked = self.first_reservation = None
                self.first_paste = self.first_payload = None
            if (proof is not None and self.after_paste is not None and runtime is not None
                    and getattr(self.harness, 'synthetic', False) is True):
                with suppress(Exception):  # diagnostics from the generated drill never decide delivery
                    if (runtime / pending.DRILL_CAPTURE_MARKER).is_file():
                        self._save_drill_frames(proof)
            return delivery

    def _save_drill_frames(self, proof) -> None:
        captures = {}
        for name, frame in (('after_paste', self.after_paste), ('before_submit', self.submit_frame)):
            capture = pending.screen_evidence(frame)
            if frame is not None and frame.box is not None:
                capture.update(reading='box visible', working=frame.working, queued=frame.queued)
            captures[name] = capture
        proof.save(drill_box_captures=captures)

    def _deliver(self, text: str, speed: str | None = None, confirm: bool = True, proof=None, verify=None, *,
                human_wake: bool = False, before_enter=None) -> Delivery:
        """Type ``text`` once and confirm it, or withhold it and say why.

        With ``confirm=False`` the caller supplies confirmation. A bound submit also checks
        its final draft through ``before_enter`` and leaves any newly shown dialog alone.
        """
        self.proof = proof
        self.human_wake = human_wake
        if self.seat.session.human:
            from .human_wake import authorized
            if not human_wake or not authorized(self.seat, proof, text):
                return Delivery("withheld", "a human's session; only the reserved fixed waking line may be typed")
            if speed is not None or not confirm or verify is not None or before_enter is not None:
                return Delivery("withheld", "human wake cannot send a control or alter receipt semantics")
        elif human_wake:
            return Delivery("withheld", "human wake requires a human-owned session")
        self.before_submit = None
        self.after_paste = None
        self.submit_frame = None
        self.paste_started = False
        self.unread = False
        self.unseen = False
        self.unseen_witness = None
        self.unseen_label = ''
        self.unseen_lost = False
        self.refused = False
        self.refusal_failed = None
        self.since = datetime.now(timezone.utc)
        from .turn_failure import obstruction
        if reason := self.turn_hold():
            return Delivery('withheld', reason)
        if reason := obstruction(self.seat):
            # Before any dismissal, interrupt or paste (law: one-door). Named, since it can clear with the screen
            # unchanged: the service rechecks it before another attempt rather than wait for a redraw.
            return Delivery("withheld", reason, hold=TURN_FAILURE_HOLD)
        if any(ord(c) < 32 and c not in "\n\t" or ord(c) == 127 for c in text):
            return Delivery("withheld", "message contains unsupported terminal control characters; revise it")
        from . import paste_refusal
        if self.human_wake:
            from .human_wake import eligible
            if reason := eligible(self.seat, proof=proof):
                return Delivery('withheld', reason)
        screen = self.screen()
        first = self.first_capture
        reading = self.initial_obstruction(screen)
        if not self.human_wake and reading is not None and reading.reason == REFUSABLE and reading.clears == "dismissable":
            # Only where the ordinary reading itself reached the refusal, past every hold before it (law: one-door).
            screen = self.refuse_choices(screen)
            if self.refusal_failed:
                from . import unread_screen
                if self.refusal_of(screen, self.seat.launched()) is not None:
                    # The list ignored its safe 'no': held for Systems, which this pass's alarm wakes, never pressed again.
                    return Delivery("withheld", str(Reading(False, unread_screen.held("choices"), "needs a human",
                                                            named_hold=True)))
                return Delivery("withheld", f"refused a list of choices; {self.refusal_failed}; nothing typed")
            reading = self.initial_obstruction(screen)
        if reading:
            return Delivery('withheld', str(reading))
        if first is not None:
            self.first_reservation = self._first_reservation(proof, text, 'prepared')
            if self.first_reservation is None:
                return Delivery("withheld", "first draft reservation unproved; nothing typed")
        payload_hook = self.adapter_hook('input_obstruction')
        if payload_hook is not None and (reason := payload_hook(text, screen)):
            return Delivery('withheld', reason)
        if not self.human_wake and (reason:=paste_refusal.refused(self.seat,text,screen)):
            return Delivery('withheld',reason)
        if before_enter is None:
            screen = self.clear_known(screen)  # law: one-door
        if wall := self.wall(screen):
            return Delivery("withheld", wall)
        if hold := pending.held(self.seat, screen, proof):
            return Delivery("withheld", hold[0])
        if (speed == "interrupt" and not self.seat.session.human
                and ((screen is not None and screen.working is True)
                     or self.adapter_hook("interrupt_obstruction") is not None)):
            interrupted, detail = self._interrupt(for_delivery=True)
            if not interrupted:
                return Delivery("withheld", detail)
            screen = self.settled()
        reading = self._reading(screen) if screen is None else self.reading(screen)
        if not reading.open:
            return Delivery("withheld", str(reading))
        pane = self.seat.pane()
        if proof and not proof.same_launch(self.seat):
            return Delivery("blind", "launch changed before paste; no keys sent")
        if verify is not None and not verify():
            return Delivery('withheld', 'bound source changed before paste; no keys sent')
        if self.human_wake:
            from .human_wake import eligible, final_screen_hold, width_hold
            # Exclude metadata holds and prove the record before the last capture.
            if reason := eligible(self.seat, proof=proof):
                return Delivery('withheld', reason)
            screen = self.screen()
            if reason := final_screen_hold(self.seat, screen, proof):
                return Delivery('withheld', reason)
            if reason := width_hold(self.harness, self.captured_pane):
                return Delivery('withheld', reason)
            if not proof.same_launch(self.seat):
                return Delivery('blind', 'human wake launch changed before paste; no keys sent')
        from . import shutdown
        if proof and shutdown.requested():
            if shutdown.never_pasted(proof.data):
                proof.save(phase="cancelled", resolution="service stopped before paste; never typed")
            return Delivery("withheld", "service stopping before paste")
        if not self.human_wake:
            screen = self.screen()
            current = self._reading(screen)
            if not current.open:
                return Delivery("withheld", str(current))
            if proof and not proof.same_launch(self.seat):
                return Delivery("blind", "launch changed at the final paste check; no keys sent")
            if first != self.first_capture:
                return Delivery("withheld", "first composer changed before paste; nothing typed")
            if first is not None:
                if current.unread or current.unseen or pane != first[0].pane:
                    return Delivery("withheld", "first draft reservation unproved; nothing typed")
                self.first_paste, self.first_payload = first, text
            self.unread = current.unread  # the last reading before the paste decides (law: one-door)
            self.unseen = current.unseen
            # The admitting witness, pinned: the read after the paste and the read before the Enter must stand on this
            # same launch, retained record and closed turn, unchanged, or hold.
            self.unseen_witness = self.capture_witness if current.unseen else None
            self.unseen_label = current.unseen_label if current.unseen else ''  # its class, kept through the Enter
            if self.unread and not text.startswith(HEAD):
                # Typed into a screen it cannot read, a message's first characters may act as keys or commands ('/',
                # '!'); every message the service types begins with its head, and nothing else goes to such a screen.
                return Delivery("withheld", "screen not read, and the text does not begin with its head; nothing typed")
        if reason := self.adapter_obstruction(screen):
            return Delivery("withheld", reason)
        if payload_hook is not None and (reason := payload_hook(text, screen)):
            return Delivery('withheld', reason)
        owned = None if first else paste_refusal.owner(self, text, screen)
        if first and self._first_reservation(proof, text, 'prepared') != self.first_reservation:
            return Delivery("withheld", "first draft reservation changed before paste; nothing typed")
        if first and self._first_witness() != first[0]:
            return Delivery("withheld", "first launch changed before paste; nothing typed")
        if proof:
            proof.save(phase="pasting")
        self.paste_started = True
        self.unseen_lost = False
        self.tmux.paste(pane.id, text)
        self._box_wait_timed_out = False
        box = self.harness.box(text)
        shown = self.box_shows(box)  # its event, not a guess at draw speed
        self.after_paste = shown
        unread = shown is None or shown.box is None
        if (unread or self._box_wait_timed_out) and proof and not self.seat.session.human:
            try:  # optional screen evidence never grants an input action
                timed_out = self._box_wait_timed_out
                evidence = pending.screen_evidence(shown, composer_only=timed_out)
                if timed_out:
                    captured = self.captured_pane
                    evidence.update(timed_out=True, geometry=[captured.width, captured.height]
                                    if shown is not None and captured is not None else None)
                proof.save(paste_screen=evidence)
            except (OSError, ValueError, TypeError):
                pass
        # A frame that lost the evidence in the paste's wait holds this paste: that frame is never evaluated again, so a
        # second reading of it that happens to pass cannot reach the Enter.
        if self.unseen and (self.unseen_lost or not self.still_unseen(shown)):
            return Delivery("blind", UNSEEN_CHANGED.format(when="after the paste") + "; not submitted or cleared")
        if self.first_paste is not None and self.first_capture != self.first_paste:
            return Delivery("blind", "first draft unconfirmed after paste; not submitted or cleared")
        activity_unknown = shown is None or (shown.working is None and not self.unseen)
        self._comparison_pane = None
        # An unread admission whose box still cannot be read is submitted once and confirmed by the record. A frame
        # that cannot be captured, or a box that can be read and does not show the message, is held as before.
        still_unread = (self.unread and shown is not None and shown.box is None and shown.interruption is None
                        and not self.adapter_obstruction(shown))
        if still_unread:
            # Look again before the Enter: a paste can itself open a picker or a question. A sign of harm now, in the
            # frame without the message's own rows, or a frame that cannot be captured, is never submitted.
            from . import unread_screen
            again = self.screen()
            kind = (unread_screen.harm(self.harness.name, unread_screen.without(again.text, text))
                    if again is not None else "a frame that could not be captured")
            if kind is not None:
                return Delivery("blind", unread_screen.HELD_AFTER_PASTE.format(kind=kind))
            if proof:
                proof.save(unread=True)
        elif self.unseen and proof:
            proof.save(unseen=True, unseen_label=self.unseen_label)  # the journal keeps how it was admitted
        if not still_unread and (activity_unknown or not self.shown_matches(box, shown)):  # law: one-door
            if self.first_paste is not None:
                return Delivery("blind", "first draft does not match; not submitted or cleared")
            current = self.captured_pane
            diagnostic = self.short_pane_reason(text, current)
            if (diagnostic and proof and current and current.id == pane.id and current.pid == pane.pid
                    and (current.width, current.height) == (pane.width, pane.height)
                    and proof.data.get('identity') == self._diagnostic_identity()):
                try:
                    proof.save(paste_geometry=[current.width, current.height])
                    pane_obstruction.publish(proof)
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # optional reason metadata; never alter paste/clear/submit decisions
            if reason := self.adapter_obstruction():
                return Delivery("blind", f"{reason}; draft not submitted or cleared; needs a human")
            if activity_unknown:
                reason = "screen activity unknown after paste; draft not submitted or cleared; needs a human"
                if unread and proof and 'paste_screen' in proof.data:
                    reason = (f"screen activity unknown ({proof.data['paste_screen']['reading']}); draft not submitted "
                              "or cleared; the screen read is kept in its journal; needs a human")
                return Delivery('blind', f'{diagnostic}; {reason}' if diagnostic else reason)
            if verify is None or verify():
                if reason:=paste_refusal.clear(self,text,owned,shown,BOX_SECONDS):
                    return Delivery('withheld', f'{diagnostic}; {reason}' if diagnostic else reason)
            seen = shown.box if shown else None
            if proof and proof.data.get('paste_clear'):
                reason = 'paste check failed; owned clear/empty outcome unconfirmed; inspect retained journal; never resent'
                return Delivery('blind', f'{diagnostic}; {reason}' if diagnostic else reason)
            reason = f"box showed {seen!r}, not the message; not submitted or cleared; needs a human"
            if unread and proof and 'paste_screen' in proof.data:
                reason = (f"box showed None ({proof.data['paste_screen']['reading']}), not the message; not "
                          "submitted or cleared; the screen read is kept in its journal; needs a human")
            if proof is not None and not unread and current is not None:
                with suppress(Exception):  # comparison diagnostics never affect a delivery
                    self._keep_paste_comparison(proof, box, shown, current)
            return Delivery("blind", f'{diagnostic}; {reason}' if diagnostic else reason)
        if proof and not proof.same_launch(self.seat):
            return Delivery("blind", "launch changed after paste; not submitted or cleared")
        if verify is not None and not verify():
            return Delivery('blind', 'bound source changed after paste; not submitted or cleared')
        if first and self._first_reservation(proof, text, 'pasting') != self.first_reservation:
            return Delivery("blind", "first draft reservation changed after paste; not submitted or cleared")
        if proof:
            proof.save(phase="submitting", shown=shown.box)
        self.before_submit = shown
        if self.human_wake:
            from . import post
            watch = post.watch_reading(self.seat.ship.runtime, self.seat.name)
            if watch.armed is not False or watch.generation != proof.data['generation']:
                return Delivery('blind', 'watch changed after waking paste; not submitted or cleared')
            if not post.Attempts(self.seat.ship.runtime).undelivered(post.Store(self.seat.ship.runtime), self.seat.name):
                return Delivery('blind', 'waiting message changed after waking paste; not submitted or cleared')
            current = self.seat.pane()
            if current is None or current.in_mode or not proof.same_launch(self.seat):
                return Delivery('blind', 'human wake pane changed after paste; not submitted or cleared')
        try:
            reason = (self.submit(pane.id) if before_enter is None
                      else self.submit(pane.id, before_enter=before_enter))
        except BaseException as error:
            if proof is None:
                raise
            ordinary = pending.record_submit_raise(proof, error)
            if not isinstance(error, Exception):
                raise
            detail = ('submit outcome uncertain; the delivery needs a record-first look'
                      if ordinary else pending.SUBMIT_CLAIM_HELD)
            return Delivery('blind', detail)
        if reason:
            return Delivery("blind", f"{reason}; draft not submitted or cleared; needs a human")
        if proof:
            proof.save(phase="submitted")
        if self.unread:
            self.note_unread(proof)
        elif self.unseen:
            self.note_unread(proof, kind='unseen', label=self.unseen_label)
        if proof and shutdown.requested():
            return Delivery("pending", "submitted once before service stop; record confirmation remains pending")
        if speed == "now" and shown.working is True and self.harness.keys.send_now:
            current = self.activity_screen()
            if reason := self.adapter_obstruction(current):
                return Delivery("blind", f"{reason}; input already submitted; no further key sent")
            if current is None or current.working is None or (proof and not proof.same_launch(self.seat)):
                return Delivery("blind", "current activity or launch unknown; input already submitted; no further key sent")
            self.tmux.keys(pane.id, *self.harness.keys.send_now)
        if not confirm:
            return Delivery("typed", f"submitted in {pane.id}")
        return self.confirm(text)  # law: one-door

    def control_keys(self, keys: tuple[str, ...], proof, verify) -> Delivery:
        """One adapter-proved mode-control queue, under the same human/draft/identity Door."""
        if self.seat.session.human:
            return Delivery('withheld', 'a human owns this session; no mode-control keys sent')
        self.proof = proof
        screen = self.screen()
        reading = self.reading(screen)
        if self.first_capture is not None:
            return Delivery('withheld', 'first composer requires an ordinary delivery')
        if not reading.open or reading.working is not False or screen is None or screen.queued:
            return Delivery('withheld', self.adapter_obstruction(screen) or str(reading))
        if not proof.same_launch(self.seat) or not verify():
            return Delivery('withheld', 'bound mode/source changed; no control key sent')
        pane = self.seat.pane()
        current = self.screen()
        current_reading = self._reading(current)
        if self.first_capture is not None:
            return Delivery('withheld', 'first composer requires an ordinary delivery')
        if not current_reading.open or current_reading.working is not False or current.queued:
            return Delivery("withheld", self.adapter_obstruction(current) or str(current_reading))
        if not proof.same_launch(self.seat) or not verify():
            return Delivery('withheld', 'bound mode/source changed at the control check; no key sent')
        if reason := self.adapter_obstruction(current):
            return Delivery("withheld", reason)
        self.tmux.keys(pane.id, *keys)
        return Delivery('typed', 'one native mode-control queue sent')

    def answer_control(self, control, value, answer, verify, *, question=None) -> Delivery:
        """Answer only this request's adapter-proved option in a fresh, owned control question."""
        from .harness.types import ControlInterruption

        self.proof = None
        if answer is None or self.seat.session.human or verify() is not True:
            return Delivery('withheld', 'control confirmation ownership is not current')
        launched, pane = self.seat.launched(), self.seat.pane()
        if launched is None or pane is None or pane.dead:
            return Delivery('withheld', 'control confirmation launch is not current')
        screen = self.screen()
        if (screen is None or not isinstance(screen.interruption, ControlInterruption)
                or screen.interruption.control != control.name):
            return Delivery('withheld', 'the owned control question is not shown')
        if question is None or hashlib.sha256(screen.text.encode()).hexdigest() != question:
            return Delivery('withheld', 'control question provenance unknown or changed; no answer sent')
        context = self.harness.control_context(self.seat, control, value, screen, version=launched.version,
                                               question=question)
        expected = self.harness.control_answer(control, value, screen, version=launched.version, context=context)
        if expected != answer or not answer.keys or answer.control != control.name or answer.value != value:
            return Delivery('withheld', 'control confirmation option/value is not proved')
        reading = self.reading(screen)
        if (reading.reason != screen.interruption.name or reading.open or screen.working or screen.queued
                or (screen.box or '').strip()):
            return Delivery('withheld', str(reading))
        final = self.screen()
        if (final is None or not isinstance(final.interruption, ControlInterruption)
                or final.interruption.control != control.name):
            return Delivery('withheld', 'control question changed; no answer sent')
        if hashlib.sha256(final.text.encode()).hexdigest() != question:
            return Delivery('withheld', 'control question changed; no answer sent')
        final_context = self.harness.control_context(self.seat, control, value, final, version=launched.version,
                                                     question=question)
        if (final_context != context or self.harness.control_answer(
                control, value, final, version=launched.version, context=final_context) != answer):
            return Delivery('withheld', 'control option/context changed; no answer sent')
        final_reading = self.reading(final)
        if (final_reading.reason != final.interruption.name or final_reading.open
                or final.working or final.queued or (final.box or '').strip()):
            return Delivery('withheld', str(final_reading))
        current = self.seat.pane()
        if (self.seat.launched() != launched or current is None or current.dead
                or (current.id, current.pid) != (pane.id, pane.pid) or verify() is not True):
            return Delivery('withheld', 'control confirmation source changed; no answer sent')
        self.tmux.keys(pane.id, *answer.keys)
        return Delivery('typed', 'program asked; ship answered yes')

    def settled(self, seconds: float | None = None) -> Screen | None:
        """The screen once the program has stopped working, or the last screen seen."""
        if seconds is None:
            seconds = BOX_SECONDS if self.observation_seconds is None else self.observation_seconds
        deadline = time.monotonic() + seconds
        while True:
            screen = self.screen()
            if screen is None or screen.working is False or time.monotonic() >= deadline:
                return screen
            time.sleep(SETTLE_SECONDS)

    def matches(self, box, screen: Screen) -> bool:
        pane = self.seat.pane()
        self._comparison_pane = pane
        return self._match_at(box, screen, pane, getattr(self.seat, 'launched', lambda: None),
                              same_capture=pane == self.captured_pane)

    def shown_matches(self, box, screen: Screen) -> bool:
        """The delivery's own comparison of the box after its paste: the ordinary one (matches), except for a delivery
        admitted with its activity unseen on a frame whose activity is still unknown. There the activity is checked
        separately, on this very frame, by still_unseen (its class, pane, record and pinned witness), and only the
        content is compared here, by the ordinary rules; a wrong or changed box still does not match. Every other
        caller (held_matches, acts, the paste comparison) keeps rejecting unknown activity."""
        if not self.unseen or screen.working is not None:
            return self.matches(box, screen)
        pane = self.seat.pane()
        self._comparison_pane = pane
        return self._match_at(box, screen, pane, getattr(self.seat, 'launched', lambda: None),
                              same_capture=pane == self.captured_pane, activity_checked=True)

    def _match_at(self, box, screen, pane, read_launch, *, same_capture, activity_checked=False):
        columns = self.harness.box_columns_for_screen(pane.width, screen) if pane else None
        if screen.working is None and not activity_checked:
            return False
        if (evidence := getattr(screen, "draft_evidence", None)) is not None:
            return evidence.matches(box, columns, self.harness.wrap_slack, getattr(pane, 'height', None))
        shown = self.harness.box_comparison(screen, pane.width) if pane else screen.box
        slack = complete_box_wrap_slack(self.harness.name, self.harness.wrap_slack)
        if box.matches(shown, columns, slack):
            return True
        unmatched = False
        checkable = pane is not None and same_capture and columns is not None
        for version, compare in complete_box_wrap_rules(self.harness.name) if checkable else ():
            if not compare(box.text, shown, columns):
                continue
            if read_launch is None:
                unmatched = None  # the extra rule needs a launch observation this frame does not carry
                continue
            try:
                launch = read_launch()
            except (OSError, ValueError, ShipError):
                launch = None
            if launch is not None and (launch.version, launch.pane, launch.pid) == (version, pane.id, pane.pid):
                return True
        scroll = getattr(self.harness, 'box_scroll', None)
        height = getattr(pane, 'height', None)
        return bool(scroll and self.harness.box_geometry_known and type(height) is int
                    and screen.box is not None and 0 < len(screen.box.splitlines()) <= height
                    and scroll.matches(box, screen.box, columns, self.harness.wrap_slack)) or unmatched

    def held_matches(self, box, screen: Screen) -> bool:
        """qd submit and the second look compare the whole composer, allowing supported soft wraps.

        Draft evidence that does not prove a draft's contents (a chip that names only the paste's size) matches a
        paste the door has just made into the empty box it read, never a draft held from an earlier paste."""
        return self._held_match(box, screen, lambda: self.matches(box, screen), self.seat.pane)

    def _held_match(self, box, screen, match, read_pane):
        evidence = getattr(screen, "draft_evidence", None)
        if evidence is not None and not getattr(evidence, "proves_contents", True):
            return False
        ordinary = match()
        if ordinary or evidence is not None or getattr(self.harness, 'exact_input_text', False):
            return ordinary
        return self._held_wrap_matches(box, screen, read_pane()) or ordinary

    def _held_wrap_matches(self, box, screen, pane) -> bool:
        if pane is None or screen.box is None:
            return False
        columns = self.harness.box_columns_for_screen(pane.width, screen)
        shown = self.harness.box_comparison(screen, pane.width)
        if held_box_matches(box.text, shown, columns, pane.width):
            return True
        rule = held_box_wrap_rule(self.harness.name)
        return rule is not None and rule(box.text, shown, columns, pane.width)

    def _keep_paste_comparison(self, proof, box, screen, pane) -> None:
        """Use the mismatched frame's geometry without capturing or consulting the pane again."""
        ordinary = False if pane == self._comparison_pane else self._match_at(box, screen, pane, None, same_capture=True)
        held = self._held_match(box, screen, lambda: ordinary, lambda: pane)
        from .post import now
        results = {True: 'matched', False: 'mismatched', None: 'unknown'}
        proof.save(paste_comparison=dict(at=now().isoformat(), geometry=[pane.width, pane.height],
                                         ordinary=results[ordinary], held=results[held],
                                         expected_chars=len(box.text), expected_lines=len(box.text.splitlines()),
                                         shown_chars=len(screen.box), shown_lines=len(screen.box.splitlines())))

    def activity_screen(self, seconds: float | None = None) -> Screen | None:
        """Wait through a redraw, without acting on an unreadable intermediate frame."""
        if seconds is None:
            seconds = BOX_SECONDS if self.observation_seconds is None else self.observation_seconds
        deadline = _clock() + seconds
        while True:
            screen = self.screen()
            if (screen is not None and (screen.working is not None or self.adapter_obstruction(screen))
                    or _clock() >= deadline):
                return screen
            _sleep(SETTLE_SECONDS)
            if checkpoint := getattr(self, 'act_checkpoint', None):
                checkpoint()

    def box_shows(self, box, seconds: float | None = None) -> Screen | None:
        """The screen once the box shows the paste as the program folds it, or the last screen seen.

        It waits for that event, reading only (nothing is typed, resent or cleared while it waits), and stops early
        on a box that cannot become the message, read so twice in a row, or at ``seconds`` for safety. A wait past
        BOX_SECONDS is logged with its length and the seat's program, so a program's slow draws are seen."""
        began = _clock()
        exact = getattr(self.harness, 'exact_input_text', False)
        if seconds is None:
            seconds = self.observation_seconds
        if seconds is None:
            seconds = BOX_SECONDS if exact else PASTE_SHOWN_SECONDS
        deadline = began + seconds
        foreign = None
        while True:
            screen = self.screen()
            if self.first_paste is not None and self.first_capture != self.first_paste:
                outcome = "first composer evidence changed"
                break
            if screen is not None and self.adapter_obstruction(screen):
                outcome = "adapter obstruction"
                break
            if self.unseen and not self.still_unseen(screen):
                # A delivery admitted unseen never waits through a frame that loses its evidence (its class, pane,
                # record or pinned witness): the loss is latched for the caller, which holds this paste on it. A box
                # still drawing waits.
                self.unseen_lost = True
                outcome = "unseen evidence changed"
                break
            if screen is not None and self.shown_matches(box, screen):
                outcome = "shown"
                break
            if self.first_paste is not None and (screen is None or screen.box != ''):
                outcome = "first draft differs"
                break
            if (self.unread and screen is not None and screen.box is None and screen.interruption is None
                    and _clock() - began >= BOX_SECONDS):
                outcome = "not read"  # an unread screen shows no box to wait for (law: one-door)
                break
            drawn = screen.box if not exact and screen is not None and cannot_become(box, screen.box) else None
            if drawn is not None and drawn == foreign:
                outcome = "cannot become the message"
                break
            foreign = drawn
            if _clock() >= deadline:
                self._box_wait_timed_out = True
                outcome = "safety stop"
                break
            _sleep(SETTLE_SECONDS)
            if checkpoint := getattr(self, 'act_checkpoint', None):
                checkpoint()
        waited = _clock() - began
        if waited > BOX_SECONDS:
            self._log_box_wait(waited, outcome)
        return screen

    def _log_box_wait(self, waited: float, outcome: str) -> None:
        runtime = getattr(getattr(self.seat, "ship", None), "runtime", None)
        if runtime is None:
            return
        from .servicectl import append_log
        try:
            append_log(runtime, "box-wait", seat=self.seat.name, program=self.harness.name,
                       seconds=round(waited, 2), outcome=outcome)
        except OSError:
            pass  # a log line never decides a delivery

    def submit(self, pane_id: str, *, before_enter=None) -> str | None:
        """Enter, or a raw carriage return when the pane is in copy mode, which swallows keys."""
        # A delivery admitted unseen takes the frame just before the Enter once, never waiting for a known activity its
        # class never shows: a change on that frame holds, and no later frame stands in for it.
        current = self.activity_screen(seconds=0) if self.unseen or self.first_paste else self.activity_screen()
        self.submit_frame = current
        if self.first_paste is not None and self.first_capture != self.first_paste:
            return "first composer changed before submit; no key sent"
        if reason := self.adapter_obstruction(current):
            return reason
        if self.unseen and not self.still_unseen(current):
            return UNSEEN_CHANGED.format(when="before the Enter") + "; no key sent"
        unread = self.unread and current is not None and current.box is None and current.interruption is None
        if current is None or (current.working is None and not unread and not self.unseen):
            return "current activity unknown before submit; no key sent"
        if current.working is True and not self.queues_while_working(current):
            return "working, program does not queue; no submit key sent"
        before = self.before_submit
        if before is not None and (current.box != before.box
                or getattr(current, "draft_evidence", None) != getattr(before, "draft_evidence", None)
                or getattr(current.box, 'columns', None) != getattr(before.box, 'columns', None)
                or getattr(current.box, 'folded', False) != getattr(before.box, 'folded', False)):
            return "composer changed before submit; draft not submitted or cleared"
        if self.proof and not self.proof.same_launch(self.seat):
            return "launch changed before submit; no key sent"
        pane = self.tmux.pane(pane_id)
        if before_enter is not None and not before_enter(current, pane):
            return "bound input unconfirmed before submit; no key sent"
        if (self.first_paste is not None
                and self._first_reservation(self.proof, self.first_payload, 'submitting', current.box)
                != self.first_reservation):
            return "first draft reservation changed before submit; no key sent"
        if self.first_paste is not None and (pane != self.captured_pane or self._first_witness() != self.first_paste[0]):
            return "first launch changed before submit; no key sent"
        self.submit_key = 'sending'
        if pane and pane.in_mode:
            self.tmux.paste(pane_id, "\r", bracketed=False)
        else:
            self.tmux.keys(pane_id, self.harness.keys.submit)
        self.submit_key = 'sent'

    def interrupt(self) -> str:
        return self._interrupt()[1]

    def _interrupt(self, *, for_delivery: bool = False) -> tuple[bool, str]:
        """Re-read activity immediately; a delivery's earlier frame is not permission."""
        if self.seat.session.human:
            return False, f"{self.seat.name}: a human owns this session; no interrupt key sent"
        if for_delivery and (reason := self.turn_hold()):
            return False, reason
        if provider_wait_reader(self.harness.name) and isinstance(self.screen(), ProviderWaitScreen):
            return False, f"{PROVIDER_WAIT}; no interrupt key sent"
        interrupt_hook = self.adapter_hook("interrupt_obstruction")
        delivery_hook = self.adapter_hook("delivery_obstruction")
        guarded = interrupt_hook is not None or delivery_hook is not None
        launched = None
        if guarded:
            launched = self.seat.launched()
            screen, state = self.screen(), self.adapter_state()
            if delivery_hook is not None and (reason := delivery_hook(state, screen)):
                return False, reason
            activity = state.turn_open if state is not None else None
            if (activity is None and screen is not None and screen.unknown is None
                    and not screen.starting and screen.interruption is None and screen.box is not None):
                activity = screen.working
            if activity is False:
                if self.seat.launched() != launched:
                    return False, "launch changed before idle delivery; no key sent"
                return for_delivery, f"{self.seat.name} is idle; no interrupt key sent"
            if activity is not True:
                return False, "current activity unknown; no interrupt key sent"
            if interrupt_hook is not None and (reason := interrupt_hook(state, screen)):
                return False, reason
        pane = self.seat.pane()
        key = self.harness.keys.interrupt
        if pane is None:
            return False, f"{self.seat.name} is not up"
        if key is None:
            return False, f"{self.harness.name} has no interrupt key"
        if guarded and self.seat.launched() != launched:
            return False, "launch changed before interrupt; no key sent"
        self.tmux.keys(pane.id, *key.split())  # a program that wants the key twice names the sequence
        return True, f"{self.seat.name} interrupted with {key} in {pane.id}"

    def refusable(self, screen: Screen | None) -> str | None:
        """The safe 'no' that would refuse this frame's list of choices (refuse_choices), or None where none may."""
        from . import unread_screen
        crew = getattr(getattr(self.seat, "session", None), "human", None) is False
        if (not unread_screen.REFUSE_CHOICE_LISTS or not crew or self.human_wake or self.refused or screen is None
                or screen.box is not None or screen.interruption is not None or screen.starting
                or screen.working is True or isinstance(screen, ProviderWaitScreen)
                or unread_screen.harm(self.harness.name, screen.text) != unread_screen.KINDS["choices"]):
            return None
        key, pane, launched = unread_screen.refusal_key(self.harness.name, screen.text), self.captured_pane, self.seat.launched()
        if (key is None or pane is None or getattr(pane, "dead", None) is not False
                or getattr(pane, "in_mode", None) is not False or launched is None):
            return None
        if self.refusal_of(screen, launched) is not None:
            return None  # pressed once already on this list in this launch, and it stayed: held for Systems
        if not self.turn_closed():
            # The same key would interrupt a running turn. A frame with no box never reads idle by itself (types.Screen),
            # so its activity is the record's, read first: no turn open, and no working sign on the screen.
            return None
        return key

    def delivery_message(self) -> str | None:
        """The id of the message this delivery carries, or None for a reading outside one."""
        data = getattr(self.proof, 'data', None)
        message = data.get('message') if isinstance(data, dict) else None
        return message if isinstance(message, str) else None

    @staticmethod
    def launch_of(launched) -> dict | None:
        return None if launched is None else dict(pane=launched.pane, pid=launched.pid, at=launched.at)

    def refusals(self) -> list[dict]:
        """The refusals remembered in the seat's trusted folder (REFUSED_NOTE); unreadable reads as none."""
        try:
            items = json.loads((self.seat.trusted / REFUSED_NOTE).read_text())
        except (OSError, ValueError, TypeError, AttributeError):
            return []
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def refusal_of(self, screen: Screen | None, launched) -> dict | None:
        """The remembered refusal of this frame's list in this launch, or None where it was not refused there. Read
        alike by a delivery, the service's look before it and the alarm's reading, none of which knows another's
        message: a list that ignored its safe 'no' for one message is held for every message, and pressed no more."""
        from . import unread_screen
        mark = unread_screen.list_mark(self.harness.name, getattr(screen, 'text', None))
        launch = self.launch_of(launched)
        if mark is None or launch is None:
            return None
        return next((item for item in self.refusals() if item.get('list') == mark and item.get('launch') == launch),
                    None)

    def remember_refusal(self, screen: Screen, launched, act: str) -> None:
        """Remember, before the key, that this list was refused in this launch, and by which message's delivery;
        raises where it cannot."""
        from . import unread_screen
        launch = self.launch_of(launched)
        item = dict(message=self.delivery_message(), list=unread_screen.list_mark(self.harness.name, screen.text),
                    launch=launch, act=act)
        kept = [old for old in self.refusals() if old.get('launch') == launch and old.get('act') != act]
        durable.replace_file(self.seat.trusted / REFUSED_NOTE, json.dumps([*kept, item][-REFUSED_KEEP:], sort_keys=True))

    def forget_refusal(self, act: str) -> None:
        """A refusal that cleared its list is forgotten: the same list later is refused afresh."""
        kept = [old for old in self.refusals() if old.get('act') != act]
        with suppress(OSError, ValueError, TypeError, AttributeError):
            durable.replace_file(self.seat.trusted / REFUSED_NOTE, json.dumps(kept, sort_keys=True))

    def turn_closed(self) -> bool:
        """The seat's record shows no turn open; unreadable or open is not closed."""
        try:
            record = self.seat.record()
            state = self.harness.state(record) if record is not None else None
        except (OSError, ValueError):
            state = None
        return state is not None and state.turn_open is False

    def refuse_choices(self, screen: Screen | None) -> Screen | None:
        """A crew seat's unread screen that shows only a list of choices, and no sign of harm, is refused with the
        program's own safe 'no' (capabilities.safe_no), once for that list in a launch, recorded in the seat's acts
        and remembered (REFUSED_NOTE) before it is pressed, and shown on its watch; then the screen is read again and
        delivery goes on as usual (law: one-door). A list that stays is held for Systems and never pressed again; one
        that clears is forgotten. Never on a
        known screen, a person's session or a starting frame, never while the record shows a turn open, and never
        where the program has no safe key: the screen is returned as it was, and holds."""
        from . import acts
        key = self.refusable(screen)
        if key is None:
            return screen
        self.refused = True  # never twice in one delivery
        pane, launched = self.captured_pane, self.seat.launched()
        act = dict(act=uuid4().hex[:12], verb="refuse-choices", at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   caller="door", seat=self.seat.name, key=key, launch=dict(pane=launched.pane, pid=launched.pid,
                                                                            at=launched.at), outcome="pressing")
        if self.proof is not None and not self.proof.same_launch(self.seat):
            self.refusal_failed = "the launch changed before the refusal"
            return screen
        try:
            acts.write(self.seat, act)
        except Exception:
            self.refusal_failed = "the refusal could not be recorded"
            return screen  # not recorded, so not pressed
        if not self.turn_closed():  # read last, as near the key as it can be
            with suppress(Exception):
                acts.write(self.seat, dict(act=act["act"], verb=act["verb"], at=act["at"], outcome="not pressed"))
            self.refusal_failed = "a turn opened before the refusal"
            return screen
        try:
            self.remember_refusal(screen, launched, act["act"])  # before the key: a crash after it never presses twice
        except Exception:
            with suppress(Exception):
                acts.write(self.seat, dict(act=act["act"], verb=act["verb"], at=act["at"], outcome="not pressed"))
            self.refusal_failed = "the refusal could not be recorded"
            return screen
        self.tmux.keys(pane.id, key)
        with suppress(Exception):
            acts.write(self.seat, dict(act=act["act"], verb=act["verb"], at=act["at"], outcome="pressed"))
        # Past tmux's escape-time and the program's own escape timeout, so the next character is never read with it.
        time.sleep(self.escape_wait())
        again = self.screen()
        current = self.captured_pane
        if (current is None or (current.id, current.pid) != (pane.id, pane.pid)
                or self.seat.launched() != launched):
            self.refusal_failed = "the pane or its program changed after the refusal"
        elif again is None or again.box != "" or (again.text == screen.text):
            self.refusal_failed = "the screen is still not read after the refusal"
        else:
            self.forget_refusal(act["act"])
        return again

    def escape_wait(self) -> float:
        """Seconds to wait after an Escape: tmux's own escape-time on the seat's server, and a fixed margin for the
        program's escape timeout."""
        try:
            value = self.tmux.run("show-options", "-gv", "escape-time").strip()
            milliseconds = int(value) if value.isdigit() else 500
        except Exception:
            milliseconds = 500
        return min(milliseconds, 5000) / 1000 + ESCAPE_MARGIN

    def note_unread(self, proof, kind: str = 'unread', label: str | None = None) -> None:
        """A delivery made without reading the screen, or without seeing the program's activity after a closed turn
        (kind 'unseen', with the fixed words of its class), is noted on the seat's watch (law: one-door): its kind,
        message, when, and the launch it was typed into. A note that cannot be written never undoes the delivery."""
        launched = self.seat.launched()
        data = getattr(proof, 'data', None)
        note = dict(at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    message=data.get('message') if isinstance(data, dict) else None,
                    launch=getattr(launched, 'at', None), kind=kind)
        if label:
            note['label'] = label
        with suppress(OSError, ValueError, TypeError, AttributeError):
            durable.replace_file(self.seat.trusted / UNREAD_NOTE, json.dumps(note, sort_keys=True))

    def still_unseen(self, screen: Screen | None) -> bool:
        """For a delivery admitted unseen, after the paste and again before the Enter: the whole evidence again, on this
        frame, whatever its activity now reads. Its activity still unknown (a known working or rest, read since, is a
        change and holds); the program's reader still naming the very class it was admitted under (unseen_label); the
        frame of the launch's own live pane out of copy mode, with no sign the ship names; no turn hold or failure; and
        this frame's own capture witnessing the very launch, retained record and closed turn the admitting capture
        witnessed (unseen_witness), unchanged, which still proves the turn ended (closed_quiet). The box itself is
        checked against the message by the caller, as for every delivery; its own rows are never read for activity."""
        from .turn_failure import obstruction
        if not self.unseen or screen is None or screen.working is not None or screen.box is None:
            return False
        if self.unseen_witness is None or self.capture_witness != self.unseen_witness:
            return False  # another launch, record or turn than the one that admitted it, or a record written between
        unseen = activity_unseen_reader(self.harness.name)
        if unseen is None or not self.launch_pane() or self.turn_hold() or obstruction(self.seat):
            return False
        from . import unread_screen
        if unread_screen.sign(self.harness.name, unread_screen.without(screen.text, screen.box)):
            return False
        return bool(self.unseen_label) and unseen(screen) == self.unseen_label and self.closed_quiet()

    def confirm(self, text: str, seconds: float = CONFIRM_SECONDS) -> Delivery:
        """Only a fresh exact input in the owned record confirms acceptance."""
        deadline = time.monotonic() + seconds
        while True:
            from . import shutdown
            if self.proof and shutdown.requested() and self.proof.data["phase"] in ("submitted", "queued"):
                return Delivery("pending", "submitted once before service stop; record confirmation remains pending")
            result = None
            if self.proof:
                result = self.proof.confirmed(self.seat)
            elif (record := self.seat.record()) is not None:
                try:
                    from .harness.admission_keys import receipt_reader

                    result = input_receipt.confirmed(receipt_reader(self.seat, self.harness, record),
                                                     record, text, self.since)
                except OSError:
                    pass
            if result:
                return Delivery(result, "exact payload in the record after paste")
            if self.proof and self.before_submit is not None and self.proof.same_launch(self.seat):
                screen = self.screen()
                if policy := persistent_screen_queue(self.harness.name):
                    if (self.proof.data["phase"] == "submitted" and self.proof.data["payload"] == text
                            and self.proof.native_queue_visible(self.seat, screen, policy, before=self.before_submit)):
                        self.proof.save(phase="queued", screen_queue=True)
                        return Delivery("queued", policy.QUEUE_DETAIL)
                else:
                    notice = self.harness.queued_input(text, self.before_submit, screen) if screen else None
                    if notice and self.proof.same_launch(self.seat):
                        self.proof.save(screen_queue=True)
                        return Delivery("queued", notice)
            if time.monotonic() >= deadline:
                return Delivery("pending" if self.proof else "blind", "submitted once; waiting for record confirmation")
            time.sleep(0.2)
            if checkpoint := getattr(self, 'act_checkpoint', None):
                checkpoint()


def choice_cell(text: str, choice: str) -> tuple[int, int] | None:
    """The 1-based cell at the middle of ``choice``, found by its text exactly once on the screen."""
    rows = text.split("\n")
    found = [(y, row.index(choice)) for y, row in enumerate(rows) if choice in row]
    if len(found) != 1 or rows[found[0][0]].count(choice) != 1:
        return None
    y, at = found[0]
    left = _cells(rows[y][:at])
    if left is None:
        return None  # an unmeasured width before the choice: no place is guessed
    return left + len(choice) // 2 + 1, y + 1

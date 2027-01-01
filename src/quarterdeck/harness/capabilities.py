"""Declared controls and defaults, without a program, account or model lookup.

Historical CLI vocabularies are not installed-version or model/account evidence.
The simulator's unrestricted text is an explicit capability, not a finite enum.
"""

from dataclasses import dataclass, replace

from ..ship import ShipError
from .types import Screen


@dataclass(frozen=True, kw_only=True)
class ProviderWaitScreen(Screen):
    """A measured working frame with neither a composer nor a framework answer."""

    launch_key: tuple[str, int, str, str]


def resident_helper(harness: str, command: bytes) -> bool:
    """Exact companion basename observed under an idle program. Its children still need their own proof."""
    return harness == 'codex' and command == b'codex-code-mode-host'


def provider_wait_reader(harness: str):
    if harness == "codex":
        from .codex_screen_forms import provider_wait
        return provider_wait
    return None


def question_screen_measured(harness: str) -> bool:
    """Whether the program's screen reader names its question form ('native question tool'), measured: only there
    does an input box drawn while the record shows the question tell against the question (stalled_turn)."""
    return harness == "opencode"


def check_deadline_reader(harness: str):
    """Optional check-only reading at a minimal check's first failed wait: the last stage the joined record proves for
    the turn of the check's exact confirmed input, one of check_timeout.STAGES (antigravity_deadline)."""
    if harness == "antigravity":
        from .antigravity_deadline import record_stage
        return record_stage
    return None


def startup_animation_reader(harness: str):
    """Optional control-side reading of a new launch's start-up animation over its empty composer."""
    if harness == "codex":
        from .codex_screen_forms import startup_animation
        return startup_animation
    return None


def plain_capture_reader(harness: str):
    """Optional Door-side witness of a measured composer's geometry, plain or framed, bound to its launch
    (codex_screen_forms)."""
    if harness == "codex":
        from .codex_screen_forms import plain_capture
        return plain_capture
    return None


def crew_census_reader(harness: str, version: str):
    """A plain crew composer whose rest also requires a stable tree around a fresh capture."""
    if harness == "codex" and version == "0.180.0":
        from .codex_census import read
        return read
    return None


def crew_composer_reader(harness: str, version: str):
    """An otherwise unread crew composer that needs the Door's retained record and launch witness."""
    if harness == "codex" and version == "0.180.0":
        from .codex_screen_forms import crew_composer
        return crew_composer
    return None


def crew_working_hold(harness: str, version: str, screen) -> bool:
    """Whether a crew seat's SCREEN, read working on this release, waits for its turn's end before anything is typed
    (codex_screen_forms.crew_working_holds): the Door's one policy for its readable, unread and pre-submit readings.
    False for every other program."""
    if harness == "codex":
        from .codex_screen_forms import crew_working_holds
        return crew_working_holds(screen, version)
    return False


def crew_turn_hold(harness: str, version: str, screen) -> bool:
    """Whether a crew seat's SCREEN on this release defers to an open turn in its record before anything is typed
    (codex_screen_forms.crew_turn_holds): the Door reads the record first there (Door.record_turn_holds). False for
    every other program."""
    if harness == "codex":
        from .codex_screen_forms import crew_turn_holds
        return crew_turn_holds(screen, version)
    return False


def resumed_turn_reader(harness: str):
    """A crew seat's open-turn reader for a resumed launch (Door.record_turn_holds): the program's own reader, read once,
    giving its state and the instant its open turn began (codex.open_turn). None for every other program."""
    if harness == "codex":
        from .codex import open_turn
        return open_turn
    return None


def counted_turn_end_reader(harness: str):
    """The proof that a counted handoff's own turn ended with only its own bookkeeping after it, read from the record
    alone (handoff_refresh._check, where the program's ordinary close proof cannot say): claude_turn_end. None for every
    other program, whose start keeps its ordinary proof."""
    if harness == "claude":
        from .claude_turn_end import counted_turn_end
        return counted_turn_end
    return None


def receiving_turn_reader(harness: str):
    """The identity of the row that received a counted handoff's request, bound at its publication and compared at
    each check (delivery_hold.turn_identity): claude_turn_end.receiving_turn, which takes the watch callback the
    request's accepted batch ties to it where the compaction history names an earlier typed prompt. None for every
    other program, whose publication keeps the compaction reading's own turn."""
    if harness == "claude":
        from .claude_turn_end import receiving_turn
        return receiving_turn
    return None


def first_composer_reader(harness: str, version: str):
    """An optional first-input form and the native evidence needed on both sides of its capture."""
    if harness == "codex" and version == "0.180.0":
        from .codex_screen_forms import first_composer, first_launch
        return first_launch, first_composer
    return None


def background_reader(harness: str, version: str | None):
    """Optional reading of a release's measured background row that lives with the adapter's launch-bound screen forms
    (codex_screen_forms), for the adapter's own background() and background_failure()."""
    if harness == "codex" and version == "0.180.0":
        from .codex_screen_forms import background_180_steps
        return background_180_steps
    return None


def plain_rest_reader(harness: str):
    """Optional reading of a measured empty rest, plain or framed, that settles a record's unknown tool state
    (idle.second)."""
    if harness == "codex":
        from .codex_screen_forms import plain_rest
        return plain_rest
    return None


def activity_unseen_reader(harness: str):
    """Optional reading, for a readable empty box whose activity the screen reader left unknown, of whether that
    activity was simply not seen (door.unseen_admission): a callable taking the screen and returning the fixed watch
    label of the program's own positive classification, or None where it holds. None where the program has none, which
    holds as before."""
    if harness == "codex":
        from .codex_screen_forms import activity_unseen
        return activity_unseen
    return None


def history_rest_reader(harness: str, version: str | None):
    """Optional reading, for the refresh and readiness screen checks (idle.history_rest), of a screen whose activity the
    screen reader left unknown only through old activity markers above its last completion clock: a callable taking the
    screen and returning True on that proof alone. None where the program has none, which holds as before."""
    if harness == "codex" and version == "0.180.0":
        from .codex_census import history_rest
        return history_rest
    return None


def supports_program_pin(adapter) -> bool:
    return adapter.name in ('opencode', 'codex', 'antigravity') or hasattr(adapter, 'with_program_pin')


# The programs whose usage reading runs the program itself: a declared pin is given to every such reading, background,
# destination or live, as to a launch (quota.read_usage), so no reading runs another copy than the seats launch.
USAGE_RUNS_PROGRAM = frozenset({'antigravity'})


def usage_runs_program(adapter) -> bool:
    # An ordinary reader need carry nothing but usage(): one without a name is no program's.
    return getattr(adapter, 'name', None) in USAGE_RUNS_PROGRAM


def path_program(adapter):
    """Apply launch-only behaviour to the native PATH adapter, preserving injected readers."""
    if adapter.name == 'antigravity':
        from .antigravity import AntigravityHarness
        if type(adapter) is AntigravityHarness:
            from .antigravity_program import AntigravityProgram
            return AntigravityProgram()
    return adapter


def with_program_pin(adapter, pin):
    if adapter.name == 'opencode':
        from .opencode_program import PinnedOpenCode
        return PinnedOpenCode(pin)
    if adapter.name == 'antigravity':
        # Launch-only: the pinned entry point leaves the Antigravity record reader (harness/antigravity.py) unchanged.
        from .antigravity_program import PinnedAntigravity
        return PinnedAntigravity(pin)
    if adapter.name == 'codex':
        # Launch-only: the pinned entry point leaves the Codex record reader (harness/codex.py) unchanged.
        from .codex_program import PinnedCodex
        return PinnedCodex(pin)
    return adapter.with_program_pin(pin)


def keeps_box_text_frames(harness: str | None) -> bool:
    """Whether a crew seat's door alarm keeps the frame behind its 'text in the box' reading (box_text_frames): Codex's,
    whose reading has cleared for a moment just after a fresh start before anyone could read the screen."""
    return harness == "codex"


def append_only_record(adapter) -> str | None:
    """An adapter's own explicit argument that its record is never truncated and grown again in place, in fixed words,
    or None. The door's one look retypes a delivery only on a proved absence, and only an adapter that makes this
    argument for its own reader lets that absence cover the delivery's window (pending._record_look). None by default:
    no adapter is taken to append only."""
    value = getattr(adapter, "append_only_record", None)
    return value if isinstance(value, str) and value.strip() else None


def persistent_screen_queue(harness: str):
    """Optional control-side policy for a queue evidenced by the native screen."""
    if harness == "grok":
        from . import grok_screen
        return grok_screen
    return None


def screen_queue_turn(harness: str):
    """Optional bound on a visible native queue: the turn that was open at submission.

    None where the program has no such bound. The function reads the owned record and does not write it."""
    if harness == "grok":
        from .grok_screen import queue_turn_hold
        return queue_turn_hold
    return None


def complete_box_wrap_slack(harness: str, default: int) -> int:
    """The adapter's word-break margin when checking a complete draft."""
    if harness == "claude":
        from .claude_held_box import COMPLETE_BOX_WRAP_SLACK
        return COMPLETE_BOX_WRAP_SLACK
    return default


def complete_box_wrap_rules(harness: str) -> tuple:
    """Optional whole-composer rules, each with the exact release that establishes it; none for most programs."""
    if harness == 'codex':
        from .codex_editor import matches, table_matches
        return ('0.166.0', matches), ('0.177.1', table_matches)
    if harness == 'pi':
        from .pi_editor import matches
        return (('0.79.0', matches),)
    return ()


def held_box_wrap_rule(harness: str):
    """Optional rule for a program's measured held composer wraps."""
    if harness == "claude":
        from .claude_held_box import held_edge_wraps
        return held_edge_wraps
    return None


def settled_frames(harness: str):
    """Optional rule: two reads of one screen that are one frame although a measured live element of it changed
    between them. Without one, only identical text is one frame."""
    if harness == "claude":
        from .claude_prompt import countdown_tick
        return countdown_tick
    return None


def desk_screens(harness: str) -> tuple:
    """The measured screen forms the guard assigns to the desk that the desk itself may press on a crew seat: Claude's
    permission prompt alone. Another program's form joins only once it is measured, never by a guessed match."""
    if harness == "claude":
        from .claude import PERMISSION_QUESTION
        return (PERMISSION_QUESTION,)
    return ()


def screen_forms(harness: str):
    """Optional control-side reader for launch-bound screen forms."""
    if harness == "claude":
        from . import claude_screen_forms
        return claude_screen_forms
    return None


def harm_signs(harness: str | None) -> tuple[tuple[str, str], ...]:
    """A program's own signs of a screen the door holds even unread (unread_screen): (kind, pattern) pairs, each
    from the program's own text, beside the signs shared by every program."""
    if harness == "claude":
        # Claude Code 2.1.331 (binary text): the rewind picker, whose Enter restores code or conversation, and the
        # usage menus whose choices can spend or change the plan.
        # Its consumer-terms dialog asks to use the account holder's chats for training: held, wherever it stands.
        return (("data", r"Updates to Consumer Terms and Policies"),
                ("data", r"\btrain and improve\b"),
                ("data", r"\bHelp improve our AI models\b"),
                ("undo", r"Restore the (?:code and/or )?conversation to the point before"),
                ("undo", r"\bRestore (?:code and conversation|conversation|code)\b"),
                ("undo", r"\bSummarize from here\b"),
                ("plan", r"\bStop and wait for limit to reset\b"),
                ("plan", r"\bUpgrade to Max\b"))
    if harness == "codex":
        # Codex 0.177.1 (tui source, footer.rs and app_backtrack.rs): the backtrack, whose Enter edits the thread
        # from an earlier message.
        return (("undo", r"\besc (?:again|esc) to edit previous message\b"),)
    return ()


def safe_no(harness: str | None) -> str | None:
    """The one key that refuses an unknown list of choices on this program: it approves nothing, ends nothing and
    throws nothing away, from that version's own source or measurement. None: the program keeps the hold. It is
    pressed only where the screen reads not working and the record shows no turn open, since on both programs
    named here the same key stops a running turn."""
    # Codex 0.177.1 and 0.166.0 (tui/src/bottom_pane): with a view open, Escape goes to its on_ctrl_c, which cancels a
    # list with no selection (list_selection_view.rs) and an approval with Cancel or Deny (approval_overlay.rs); the turn
    # is interrupted only when no modal or popup is active (mod.rs).
    # Claude Code 2.1.331 (its default key map): Select binds escape to select:cancel and Confirmation escape to
    # confirm:no, never the accept or yes that Enter gives. Its folder-trust dialog is known, never refused.
    return "Escape" if harness in ("codex", "claude") else None


def safe_no_hint(harness: str | None) -> str | None:
    """Where a program's safe 'no' holds only on a dialog that promises it: the hint, normalised, that its frame must
    show on the bottom rows (unread_screen.refusal_key). None: no hint is asked."""
    # Claude Code 2.1.331: not every dialog is shown to bind Escape to cancel; the one that says so does.
    return r"\besc to (?:cancel|close)\b" if harness == "claude" else None


def known_holds(harness: str | None) -> frozenset[str]:
    """The names a program's reader gives a screen it knows and holds on purpose (Screen.unknown): the door keeps
    their reading, and never types into them as a screen it cannot read (door.unread_admission). Each is a composer the
    reader has found and whose state, its draft, its hint or its idleness, it holds until measured."""
    if harness == "grok":
        from . import grok_screen as g
        return frozenset((g.FRESH, g.UNKNOWN_HINT, g.SIZED_WORKING, g.SCROLLED,
                          "Grok composer boundary incomplete", "unmeasured Grok composer width",
                          "Grok composer row incomplete or overlaid", "Grok composer row width is unmeasured",
                          "unmeasured folded Grok API-key draft", "unmeasured Grok composer text styling",
                          "unmeasured Grok API-key composer", "unmeasured Grok composer hint under the training question"))
    if harness == "opencode":
        return frozenset(("the compact layout: widen the pane",))  # its box is drawn only in a wider pane
    if harness == "muse":
        # Muse is used for checks alone, with contributor mode off: every screen its reader names is held as read.
        return frozenset(("unmeasured Muse contributor disclosure", "Muse composer is not uniquely bound to its rule",
                          "Muse 1.4.20 composer width not measured", "unmeasured Muse composer boundaries",
                          "unmeasured Muse continuation row", "Muse composer prefix has an unmeasured background",
                          "Muse composer has an unmeasured background", "unmeasured Muse footer",
                          "unmeasured Muse composer text or contextual tip", "Muse turn transition still in progress",
                          "unmeasured Muse header", "unmeasured Muse terminal style or control"))
    return frozenset()


def harm_rows(harness: str | None) -> int:
    """How many bottom rows the shared signs of harm read (unread_screen): at least twelve; a program whose tallest
    measured dialog is taller raises it. A program's own phrases (harm_signs) read the whole capture."""
    return 12


def own_rows(harness: str | None, lines: list[str]) -> set[int]:
    """The rows a program draws as its own status and footer fields, which carry free text (a thread's title) and are
    never read for a sign of harm."""
    if harness != "codex":
        return set()
    import re
    found = set()
    status = re.compile(r"^  \S+ (?:low|medium|high|xhigh|max|ultra|default)\b[^·]{0,24} · ")
    footers = ("  ← for agents · ? for shortcuts", "  ? for shortcuts")
    for index, line in enumerate(lines):
        if status.match(line):
            found.add(index)
            # The status line's own wrap, at most two more rows (0.177.1's footer cap), counted only where the footer
            # closes the block: a row under the status that the footer does not follow is read like any other.
            for rows in (1, 2):
                after = index + rows + 1
                if (after < len(lines) and lines[after].rstrip() in footers
                        and all(lines[index + n].startswith("  ") for n in range(1, rows + 1))):
                    found.update(range(index + 1, after))
                    break
        if line.rstrip() in footers:
            found.add(index)
    return found


def follow_minimum_size(harness: str | None) -> tuple[int, int] | None:
    """Optional minimum native pane dimensions for follow's temporary resize."""
    if harness == "claude":
        return 80, 34
    return None


@dataclass(frozen=True)
class SuggestedValue:
    value: str | None
    mode: str


@dataclass(frozen=True)
class DefaultMetadata:
    model_default: bool = False
    model: SuggestedValue | None = None
    effort: SuggestedValue | None = None


def new_effort(program: str, model: str | None, default: SuggestedValue | None) -> SuggestedValue | None:
    """Offer high only for the programs and named models setup knows can take it."""
    from .pi_thinking import MODEL as PI_REASONING_MODEL

    if (program in ("claude", "codex")
            or (program, model) in (("pi", PI_REASONING_MODEL), ("grok", "grok-4.7"))):
        return SuggestedValue("high", "named")
    return default


def setup_effort_waits_for_model(program: str) -> bool:
    """Whether new setup asks about effort after resolving a missing served model."""
    return program == "pi"


@dataclass(frozen=True)
class EffortCapability:
    kind: str = "unknown"
    levels: tuple[str, ...] = ()
    measured_versions: tuple[str, ...] = ()
    complete: bool = False
    version: str | None = None
    measured: bool = False
    # The measured program also takes any string outside its named levels as a custom effort of its own (Codex
    # 0.166.0). On a measured, incomplete vocabulary such a string passes with an unchecked note, never a refusal.
    custom: bool = False


_CLAUDE_CLI_EFFORTS = EffortCapability(
    "levels", ("low", "medium", "high", "xhigh", "max"), ("2.1.331",)
)


# Codex 0.166.0's own effort names (its ReasoningEffort values), each launched on the pinned binary without input:
# none (drawn as default), and minimal to persistent, each drawn by name. The program also takes any other string as
# a custom effort and draws it by name, so a custom string launches with an unchecked note. These are the program's
# vocabulary, not what a model offers: its bundled catalog offers low to ultra. They are facts of that exact release
# alone; the adapter's own capability, which the shipless controls reading shows, stays unknown.
_CODEX_CLI_EFFORTS = EffortCapability(
    "levels", ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"), ("0.166.0",),
    complete=False, custom=True,
)


def effort_facts(harness, version: str | None = None) -> EffortCapability:
    """Use a measured CLI vocabulary (Claude's, Codex's) only for the release it describes."""
    if harness.name == "claude" and version in _CLAUDE_CLI_EFFORTS.measured_versions:
        return replace(_CLAUDE_CLI_EFFORTS, version=version, measured=True)
    if harness.name == "codex" and version in _CODEX_CLI_EFFORTS.measured_versions:
        return replace(_CODEX_CLI_EFFORTS, version=version, measured=True)
    return harness.effort_capability(version)


def default_label(*, unchecked: bool = True) -> str:
    return "program's default" + (" (not checked)" if unchecked else "")


def selection_label(value: str | None, mode: str | None, *, unchecked: bool = True) -> str | None:
    return default_label(unchecked=unchecked) if mode == "program-default" else value


def validate_mode(value, mode, key: str, context: str) -> None:
    if mode is None:  # every legacy string, including 'default', keeps its meaning
        return
    if mode not in ("named", "program-default"):
        raise ShipError(f"{context}: {key}_mode must be named or program-default")
    if mode == "named" and (not isinstance(value, str) or not value.strip()):
        raise ShipError(f"{context}: {key}_mode=named requires a nonempty {key} string")
    if mode == "program-default" and value is not None:
        raise ShipError(f"{context}: {key}_mode=program-default requires {key} absent; "
                        f"edit the declaration to remove {key} explicitly")


def validate_effort(harness, effort, mode=None, *, version=None, installed=False, context=None) -> str | None:
    """Refuse proved incompatibility; return, never hide, installed uncertainty."""
    context = context or harness.name
    validate_mode(effort, mode, "effort", context)
    if mode == "program-default" or effort is None or effort == "":
        return None
    if not isinstance(effort, str):
        raise ShipError(f"{context}: effort must be text")
    facts = effort_facts(harness, version)
    if facts.kind == "none":
        raise ShipError(f"{context}: {harness.name} takes no effort; effort {effort!r} is not supported")
    if facts.kind == "unrestricted":
        return None
    if facts.kind == "levels" and (facts.complete or installed and facts.measured):
        if effort not in facts.levels and facts.custom and not facts.complete:
            return (f"{effort!r} is not one of {harness.program} {version}'s named efforts "
                    f"({', '.join(facts.levels)}); the program takes it as a custom effort; unchecked")
        if effort not in facts.levels:
            raise ShipError(f"{context}: effort {effort!r} is not supported by {harness.name}; "
                            f"the levels are {', '.join(facts.levels)}")
    if installed and not facts.measured:
        return f"levels of {harness.program} {version or 'version unknown'} not measured; {effort!r} unchecked"
    return None


def validate_selection(spec, harness, *, version=None, installed=False) -> str | None:
    context = f"seat {spec.name}"
    validate_mode(spec.model, spec.model_mode, "model", context)
    if spec.model_mode == "program-default" and not harness.default_metadata().model_default:
        raise ShipError(f"{context}: {harness.name} requires an explicit endpoint model; "
                        "model_mode=program-default is not supported")
    reject_default_overrides(spec, spec.settings, scope="seat settings",
                             model_keys=harness.model_selectors, effort_keys=harness.effort_selectors)
    if harness.unclassified_default_overrides:
        reject_unclassified_overrides(spec, spec.settings, scope="seat settings")
    return validate_effort(harness, spec.effort, spec.effort_mode, version=version,
                           installed=installed, context=context)


def reject_default_overrides(spec, config, *, scope, model_keys=("model",), effort_keys=()) -> None:
    """Report selector fields and their scopes, never their possibly private values.

    Adapters supply selector names; generic code does not infer native aliases or
    remove template/settings values. Lists and profiles retain their exact scopes.
    """
    forbidden = set(model_keys) if spec.model_mode == "program-default" else set()
    if spec.effort_mode == "program-default":
        forbidden.update(effort_keys)
    if not forbidden:
        return

    def visit(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                field = f"{path}.{key}"
                if key in forbidden:
                    raise ShipError(f"seat {spec.name}: program-default conflicts with {field}; "
                                    "remove the named selector explicitly")
                visit(item, field)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")

    visit(config, scope)


def reject_unclassified_overrides(spec, config, *, scope) -> None:
    """A user's unclassified override cannot promise a native default.

    Only declaration-provided scopes enter here, never the operator environment
    or native account data. Adapter-generated baselines do not enter here.
    """
    if spec.model_mode != "program-default" and spec.effort_mode != "program-default":
        return
    if config:
        field = f"{scope}.{next(iter(config))}" if isinstance(config, dict) else scope
        raise ShipError(f"seat {spec.name}: {field} is unclassified for program-default; "
                        "remove that override or choose an explicit named value")


def named_record_holds(harness: str | None) -> tuple[str, ...]:
    """The exact record-hold reasons a program's adapter establishes from measured rows, which a status summary may
    say by name. Presentation only: no gate reads this, and every other unknown stays unnamed."""
    if harness == 'claude':
        from .claude import MIXED_REMOTE_INPUT
        from .claude_background import STOPPED_RESUME
        return (MIXED_REMOTE_INPUT, STOPPED_RESUME)
    return ()


def progress_reader(harness: str | None):
    """The program's own measured progress of an open turn, read from its reading alone: a callable taking that
    reading and returning the turn's last measured step (its time and its identity) or None, where the program keeps
    one (Claude's claude.progress); None where it keeps none."""
    if harness == 'claude':
        from .claude import progress
        return progress
    return None


def restart_settlement(harness: str | None):
    """The program's own proof that a machine restart settles a resumed launch's stopped notice (claude_restart: its
    HOLD, WORDS, settle and settled_read), for the subscription move and the automatic counted decision alone; None
    where the program keeps none. No gate reads it for anything else."""
    if harness == 'claude':
        from . import claude_restart
        return claude_restart
    return None


def unrelated_record_holds(harness: str | None) -> tuple[str, ...]:
    """The exact queue reasons an adapter establishes for notices of the program's own background work, which no
    person typed: where the record proves the turn completed, these alone do not hold a person's waking line, and
    the composer read on its own decides. Every other unknown, an uncertain queue slot above all, still holds."""
    if harness in ('claude', 'fake'):  # the synthetic adapter reads the same record shapes with the same reader
        from .claude_background import STOPPED_RESUME
        return ('task notification queue unresolved', STOPPED_RESUME)
    return ()


def unlifted_queue_errors(harness: str | None) -> tuple[str, ...]:
    """The queue-error markers a program's adapter establishes that are not waiting input, so that no counted lift of
    a queue clears them (idle.unlifted_queue_error). Delivery holds only: no record reader reads this, so it stands
    outside every reader set, and the marker itself is the reader's own constant, never a copy."""
    if harness == 'claude':
        from .claude_admission import GROUPED_HOLD  # 2.1.358's grouped restart: only the explicit counted recovery
        return (GROUPED_HOLD,)
    return ()


def unrelated_input_skips(harness: str | None) -> frozenset[tuple[str, str]]:
    """The input reader's skips that name only those same notices: the rows they cover are the program's own
    notices, never a person's typing, so a fixed line is never among them."""
    if harness in ('claude', 'fake'):
        return frozenset({('queue-operation', 'task notification queue unresolved')})
    return frozenset()


# The programs a daily live check or another throwaway runs in the operator's own home, by name, and no other: each
# has no home switch and keeps its sign-in and state in that home. Every other program runs in private roots of its
# throwaway, whatever its metadata says (daily_live.invoke).
OPERATOR_HOME_PROGRAMS = frozenset({'antigravity'})


def runs_in_operator_home(program: str) -> bool:
    return program in OPERATOR_HOME_PROGRAMS

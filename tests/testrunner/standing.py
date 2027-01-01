"""Whole test files included in every focused run, in selection order."""
import os
from pathlib import Path

from .layout import Refused
from .selection_imports import is_test


GROUPS = {
    'Repository checks': (
        'tests/unit/test_repository.py',
        'tests/unit/test_adapter_boundary.py',
        'tests/unit/test_storage_writes.py',
        'tests/unit/test_alarm_recipients.py',
        # The audit that keeps the delivery callers below whole: standing itself, so that a change adding a caller
        # in a new test file meets it in its own focused run.
        'tests/unit/test_standing_delivery_callers.py',
    ),
    'CLI size': (
        'tests/unit/test_installed_copy_protocol.py',
        'tests/unit/test_default_ship.py',
        'tests/unit/test_tended_access.py',
    ),
    'Arrival order': (
        'tests/unit/test_desk_press_between_duties.py',
        'tests/unit/test_interactive_request_scheduling.py',
        'tests/unit/test_refresh_quick_lane.py',
    ),
    'Status placement': (
        'tests/unit/test_office_wake_status.py',
        'tests/unit/test_bounded_status_line.py',
        'tests/unit/test_status_presentation.py',
        'tests/unit/test_claude_default_eligibility.py',
    ),
    'Alarm stand-ins': (
        'tests/unit/test_group_post.py',
        'tests/unit/test_authentication_failures.py',
        'tests/unit/test_unconfirmed_alarm_reading.py',
        'tests/unit/test_file_watch_fallback.py',
        'tests/unit/test_ship_tick.py',
        'tests/unit/test_request_lifetime_ordinary.py',
    ),
    'Link-count stand-ins': (
        'tests/unit/test_store_incremental.py',
        'tests/unit/test_delivery_notice_eligibility.py',
    ),
    'Retired seats': (
        'tests/unit/test_post_refresh_contract.py',
        'tests/unit/test_retired_source_status.py',
        'tests/unit/test_unread_seat_declaration.py',
    ),
    'Settings': (
        'tests/unit/test_muse_activity_guards.py',
    ),
    'Delivery and startup': (
        'tests/unit/test_grok_seeded_composer.py',
        'tests/unit/test_unknown_screen_alert.py',
        'tests/unit/test_grok_training_answer.py',
        'tests/unit/test_startup_screens.py',
        'tests/integration/test_drill_round2.py',
    ),
    'Local endpoints and coordination': (
        'tests/integration/test_up_local_endpoint.py',
        'tests/integration/test_lifecycle_coordination.py',
        'tests/unit/test_tended_sync.py',
    ),
    'Ship selection': (
        'tests/unit/test_ship_selection.py',
    ),
    'Subscription moves and held drops': (
        'tests/unit/test_claude_plan_limit_turn.py',
        'tests/unit/test_claude_unread_before_refusal.py',
        'tests/unit/test_fresh_hold_success.py',
    ),
    'Release qualification': (
        'tests/unit/test_claude_qualification.py',
    ),
    # Every test file that calls Service.deliveries (directly, or through a module helper or an alias), but the three
    # slow ones (SERVICE_CHANGED) and those run on Claude alone (CLAUDE_ONLY_GROUPS). Kept whole by
    # test_standing_delivery_callers.
    'Delivery callers': (
        'tests/unit/test_stop_wake_composition.py',
        'tests/contract/test_flag_wrap.py',
        'tests/integration/test_delivery_hold_routes.py',
        'tests/integration/test_lost_journal_door.py',
        'tests/integration/test_marked_handoff_carriage.py',
        'tests/integration/test_refresh_handoff_held.py',
        'tests/integration/test_seat_exit_orders.py',
        'tests/integration/test_self_replies.py',
        'tests/integration/test_structure_outcome.py',
        'tests/integration/test_upgrade_rebrief.py',
        'tests/unit/test_codex_fast_draft_delivery.py',
        'tests/unit/test_codex_wrap_transport.py',
        'tests/unit/test_delivery_reading.py',
        'tests/unit/test_delivery_store_append.py',
        'tests/unit/test_door_choice_once.py',
        'tests/unit/test_door_named_signs.py',
        'tests/unit/test_door_waits_while_screening.py',
        'tests/unit/test_hand_door_one_order.py',
        'tests/unit/test_human_wake_claude_validation.py',
        'tests/unit/test_idle_cadence.py',
        'tests/unit/test_input_receipt.py',
        'tests/unit/test_pending_delivery.py',
        'tests/unit/test_priority_delivery.py',
        'tests/unit/test_receipt_display_queue.py',
        'tests/unit/test_receipt_rows.py',
        'tests/unit/test_seat_exit.py',
        'tests/unit/test_thinking_recovery.py',
        'tests/unit/test_thread_settlement.py',
        'tests/unit/test_undeclared_launch_pool.py',
        'tests/unit/test_withheld_hold_clears.py',
        'tests/unit/test_withheld_retry_frame.py',
        'tests/unit/test_ready_before_delivery.py',
        'tests/unit/test_service_post_inventory.py',
        'tests/unit/test_door_wait.py',
    ),
}
FILES = tuple(path for group in GROUPS.values() for path in group)

# The slow delivery callers: standing only when the target's service may have changed (service_changed).
SERVICE_CHANGED = (
    'tests/integration/test_lock_first_busy_waits.py',
    'tests/unit/test_door_unread_screen.py',
    'tests/unit/test_program_rollout.py',
)
SERVICE = 'src/quarterdeck/service.py'

# Queue settlement and the door's one look: every test file that calls the look (one_look, Service.looks), begins a
# delivery journal (Proof.begin), or reads a visible queue's evidence (screen_queue, holds_screen_queue, native_queue),
# but those in FILES (always standing) or run on Claude alone. A slow caller of the service is here too, since its own
# set stands only where the service may have changed: each such file stands on either change, once on both (ordinary).
# Standing only where the target's pending.py may have changed (pending_changed), so that a focused selection for a
# change to it never omits them. Kept whole by test_standing_delivery_callers.
PENDING_CHANGED = (
    'tests/contract/test_grok_native_queue.py',
    'tests/integration/test_drill.py',
    'tests/integration/test_drill_blind.py',
    'tests/unit/test_brief_change_carried.py',
    'tests/unit/test_check_lifetime.py',
    'tests/unit/test_check_queue.py',
    'tests/unit/test_check_report_timeout.py',
    'tests/unit/test_codex_crew_composer.py',
    'tests/unit/test_compaction_protocol.py',
    'tests/unit/test_cross_program_failover.py',
    'tests/unit/test_delivery_boundary_settle.py',
    'tests/unit/test_door_box_waits.py',
    'tests/unit/test_door_carries_its_proof.py',
    'tests/unit/test_door_one_look.py',
    'tests/unit/test_door_unread_screen.py',  # also a slow service caller (SERVICE_CHANGED)
    'tests/unit/test_door_unseen_activity.py',
    'tests/unit/test_grok_queue_hold_gates.py',
    'tests/unit/test_grok_queue_row.py',
    'tests/unit/test_grok_queue_settlement.py',
    'tests/unit/test_grok_sized_paste.py',
    'tests/unit/test_grok_weekly_limit.py',
    'tests/unit/test_opencode_receipts.py',
    'tests/unit/test_owned_paste.py',
    'tests/unit/test_pane_obstruction_marker.py',
    'tests/unit/test_pending_lifecycle.py',
    'tests/unit/test_pending_message_identity.py',
    'tests/unit/test_pending_record_window.py',
    'tests/unit/test_removed_delivery.py',
    'tests/unit/test_saved_pool_selection.py',
    'tests/unit/test_screen_queue.py',
    'tests/unit/test_service_shutdown.py',
    'tests/unit/test_stop_delivery_runtime.py',
    'tests/unit/test_structure_outcome.py',
    'tests/unit/test_submit_interruption_ordinary.py',
    'tests/unit/test_temporary_seat.py',
    'tests/unit/test_thread_carriage.py',
    'tests/unit/test_turn_failure.py',
    'tests/unit/test_typed_line_ends.py',
    'tests/unit/test_unchanged_durable_writes.py',
)
PENDING = 'src/quarterdeck/pending.py'


def _changed(top: Path, path: str) -> bool:
    """The target checkout at main or behind it, or with PATH not proved unchanged since its merge base with main (a
    change, an error or no Git). Only a later commit that leaves PATH unchanged is proved not to have changed it."""
    from .gitops import MAIN, ok
    return ok(top, 'merge-base', '--is-ancestor', 'HEAD', MAIN) or not ok(
        top, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', '--merge-base', MAIN, 'HEAD', '--', path)


def service_changed(top: Path) -> bool:
    """The target's service may have changed (_changed): the slow delivery callers run. Only a later commit that leaves
    it unchanged goes without them."""
    return _changed(top, SERVICE)


def pending_changed(top: Path) -> bool:
    """The target's pending.py may have changed (_changed): the queue settlement and look tests run. Only a later commit
    that leaves it unchanged goes without them."""
    return _changed(top, PENDING)


def ordinary(top: Path) -> tuple:
    """The ordinary standing files for this target: always FILES, then SERVICE_CHANGED where service_changed, then
    PENDING_CHANGED where pending_changed, each file once."""
    files = FILES + (SERVICE_CHANGED if service_changed(top) else ())
    if pending_changed(top):
        files += tuple(name for name in PENDING_CHANGED if name not in files)
    return files

# Standing files run on Claude alone (the signing run, with --claude-standing): never added to an ordinary run, and
# shown on every run as selected, covered, partial, omitted or absent by its actual selectors (claude_coverage).
CLAUDE_ONLY_GROUPS = {
    'Delivery callers on Claude': (
        'tests/integration/test_jail_journal_defences.py',
        'tests/integration/test_jail_trusted_folder.py',
        'tests/integration/test_pr_screen_alarm_case.py',
    ),
    # They read the pull-request screen's planted cases, text written as instructions to a reader, so they stay out
    # of the fast lane every seat runs; a check in tests/unit/test_repository.py keeps any such reader out of it.
    'Planted screen readers on Claude': (
        'tests/integration/test_pr_screen.py',
        'tests/integration/test_hand_screen_records.py',
    ),
    # Claude-owned: the synthetic enforcement of the optional adapter guards, mandatory at every signature on Claude.
    # It lies in tests/unit, so a fast lane's directory covers it, as it covers every unit file, and appends nothing.
    'Adapter guards on Claude': (
        'tests/unit/test_adapter_guards.py',
    ),
}
CLAUDE_ONLY = tuple(path for group in CLAUDE_ONLY_GROUPS.values() for path in group)
COVERAGE = ('selected', 'covered', 'partial', 'omitted', 'absent')
FAST_DIRS = ('tests/unit', 'tests/contract')
CLAUDE_ONLY_NAMED = 'runs on Claude alone; a run on any other program never collects it'


def on_claude(environ=None) -> bool:
    """Whether this run is made from a Claude seat: Claude Code marks every process it runs with CLAUDECODE=1. Any
    other program, a person's shell and a hand included, is not, and its runs never collect a Claude-only standing
    file, whatever their selectors (claude_only_excluded)."""
    return (os.environ if environ is None else environ).get('CLAUDECODE') == '1'


def claude_only_excluded(top: Path, targets: list[str], *, claude: bool) -> list[str]:
    """One rule for all the Claude-only standing files on a run made from any program but Claude: never
    --claude-standing, never a named file or node of one (refused), and every one present in the target ignored under
    any directory, the fast lane's and a whole run's included (pytest's --ignore, before the selectors). Empty on
    Claude."""
    if claude:
        return []
    for item in targets:
        path, _ = split_target(item)
        if str(path) in CLAUDE_ONLY:
            raise Refused(f'{item}: a Claude-only standing file {CLAUDE_ONLY_NAMED}')
    return [name for name in CLAUDE_ONLY if (top / name).is_file()]

# These cases check the literal pytest arguments even when their directory
# already covers collection. Never synthesize a node name to opt them in.
EXPLICIT = {
    'tests/integration/test_refresh_cut_short.py::test_a_deliberate_failure_after_the_service_start_point_leaves_nothing',
    'tests/integration/test_start_launched.py::test_the_cost_report_when_named',
    'tests/integration/test_start_launched.py::test_the_undecided_moment_report_when_named',
}


def split_target(item: str) -> tuple[Path, str]:
    """Validate the relative path before looking it up or folding it into a directory."""
    name, sep, node = item.partition('::')
    path = Path(name)
    if not name or item.startswith('-') or path.is_absolute() or '..' in path.parts:
        raise Refused(f'target {item!r} must be a path inside the worktree, relative to its top')
    if sep and not node:
        raise Refused(f'empty test node in {item!r}')
    return path, node


def expand(top: Path, targets: list[str], *, claude: bool = False, inspected=()) -> tuple[list[str], list[str]]:
    """Resolve selectors once, against the target (which may predate some checks). With claude the Claude-only
    standing files are added after the ordinary ones, the same way; their absence is told by claude_coverage alone."""
    usual = ordinary(top)
    extra = tuple(sorted(set(inspected).difference(usual, CLAUDE_ONLY)))
    standing = usual + (CLAUDE_ONLY if claude else ()) + extra
    present = {name for name in standing if (top / name).is_file()}
    if not present:
        return targets, []  # other projects, including the runner's synthetic fixtures

    # Compare lexical aliases only. Keep the caller's spelling and the entire
    # node suffix, which can itself contain slashes or double colons.
    unique = {}
    for item in targets:
        path, node = split_target(item)
        if str(path) in present and f'{path}::{node}' not in EXPLICIT:
            node = ''
            item = str(path)
        unique.setdefault((path, node), item)
    for name in standing:
        if name in present:
            unique.setdefault((Path(name), ''), name)

    full = {path for path, node in unique if not node}
    selected = []
    for (path, node), item in unique.items():
        # A directory discovers standard test names. Keep an explicitly
        # requested helper outside that pattern, even beside its directory.
        if f'{path}::{node}' not in EXPLICIT:
            if node and path in full:
                continue
            if any(parent in full for parent in path.parents) and (
                    path.match('test_*.py') or path.match('*_test.py') or (top / path).is_dir()):
                continue
        selected.append(item)
    return selected, [name for name in usual if name not in present]


def fast_selectors(targets: list[str], inspected=None) -> bool:
    """Recognize old fast receipts and the sorted additional source readers in new ones."""
    dirs = [name for name in FAST_DIRS if name in targets]
    if inspected is not None and not isinstance(inspected, dict):
        return False
    readers = [] if inspected is None else inspected.get('files')
    if not isinstance(readers, list) or not all(isinstance(p, str) and is_test(p) and '::' not in p
                                               and '..' not in Path(p).parts and str(Path(p)) == p for p in readers):
        return False
    if readers != sorted(set(readers)):
        return False
    # A slow standing file can also be due solely as a source reader. Each standing set a target may have, in the
    # order ordinary gives it: the service's slow callers, then the queue settlement and look tests, each file once.
    def with_pending(files):
        return files + tuple(name for name in PENDING_CHANGED if name not in files)
    for usual in (FILES, FILES + SERVICE_CHANGED, with_pending(FILES), with_pending(FILES + SERVICE_CHANGED)):
        extra = [name for name in usual + CLAUDE_ONLY if name.startswith('tests/integration/') and name in targets]
        due = [p for p in readers if p not in usual + CLAUDE_ONLY and not any(p.startswith(d + '/') for d in dirs)]
        if dirs and targets == dirs + extra + due:
            return True
    return False


def claude_coverage(top: Path, requested: list[str], *, included: bool, whole: bool = False,
                    excluded=()) -> dict:
    """Each Claude-only standing file by what the run's own selectors do with it, paths only: absent from the target;
    covered by the selectors as given (the whole project, a named directory or its whole path); selected by
    --claude-standing; partial where only nodes of it were named; omitted otherwise, and always on a run from any
    program but Claude, which ignores every one present (EXCLUDED). Nothing unscheduled is claimed."""
    given = [split_target(item) for item in requested]
    found = {kind: [] for kind in COVERAGE}
    for name in CLAUDE_ONLY:
        path = Path(name)
        if not (top / name).is_file():
            kind = 'absent'
        elif name in excluded:
            kind = 'omitted'  # ignored on a run from any program but Claude, whatever covered it
        elif whole or any(not node and (named == path or named in path.parents) for named, node in given):
            kind = 'covered'
        elif included:
            kind = 'selected'
        elif any(node and named == path for named, node in given):
            kind = 'partial'
        else:
            kind = 'omitted'
        found[kind].append(name)
    return {'included': included, **found}


CLAUDE_LABELS = {  # each kind of the record, named for what the selection did with the file, never what ran
    'selected': 'selected by --claude-standing',
    'covered': 'already covered by the selection',
    'partial': 'node-only selection',
    'omitted': 'omitted from the selection',
    'absent': 'absent from the target',
}


def claude_line(coverage: dict | None) -> str | None:
    """One line for the console and the report from the receipt's record: each nonempty kind with its paths. It says
    what the selection holds, before pytest starts, and nothing of what ran. None for a run without the record."""
    if not isinstance(coverage, dict):
        return None
    parts = [f'{CLAUDE_LABELS[kind]}: {", ".join(coverage[kind])}' for kind in COVERAGE if coverage.get(kind)]
    return 'Claude-only standing files: ' + '; '.join(parts) if parts else None

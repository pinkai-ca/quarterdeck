"""Whole test files included in every focused run, in selection order."""
from pathlib import Path

from .layout import Refused


GROUPS = {
    'Repository checks': (
        'tests/unit/test_repository.py',
        'tests/unit/test_adapter_boundary.py',
        'tests/unit/test_storage_writes.py',
        'tests/unit/test_alarm_recipients.py',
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
    'Release qualification': (
        'tests/unit/test_claude_qualification.py',
    ),
}
FILES = tuple(path for group in GROUPS.values() for path in group)
FAST_DIRS = ('tests/unit', 'tests/contract')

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


def expand(top: Path, targets: list[str]) -> tuple[list[str], list[str]]:
    """Resolve selectors once, against the target (which may predate some checks)."""
    present = {name for name in FILES if (top / name).is_file()}
    if not present:
        return targets, []  # other projects, including the runner's synthetic fixtures

    # Compare lexical aliases only. Keep the caller's spelling and the entire
    # node suffix, which can itself contain slashes or double colons.
    unique = {}
    for item in targets:
        path, node = split_target(item)
        if str(path) in present:
            node = ''
            item = str(path)
        unique.setdefault((path, node), item)
    for name in FILES:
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
    return selected, [name for name in FILES if name not in present]


def fast_selectors(targets: list[str]) -> bool:
    """Recognize old directory-only receipts and ordered standing additions."""
    dirs = [name for name in FAST_DIRS if name in targets]
    extra = [name for name in FILES if name.startswith('tests/integration/') and name in targets]
    return bool(dirs) and targets == dirs + extra

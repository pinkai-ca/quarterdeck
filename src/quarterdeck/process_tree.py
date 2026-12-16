"""The final-boundary proof that no background work of a person's launch still runs, for its wall move alone.

A registered background Bash task of the current launch whose end the record cannot read is set aside only where the
process table shows that nothing of it can still run: the launched program, the pane's own process with its kernel
start, has no live descendant but the seat's one registered inbox watch and the shell it runs in. Every process is
read from its own ``/proc/<pid>/stat`` alone (its state, parent and kernel start): never a command line, an
environment or a name. An entry that has gone is gone; one that cannot be read, or reads in no measured form, fails
the whole observation, which is never taken for an absence. Two whole observations must agree, process by process,
with the launch, its pane and the watch's registration unchanged around them. Anything else holds the move.
"""
from __future__ import annotations

import os
from pathlib import Path

from .procstat import EXITED  # a zombie or a dead task: ended, waiting only to be reaped


def observe(root: Path = Path('/proc')) -> dict[int, tuple[int, str]] | None:
    """Every live process, by pid: (its parent, its kernel start), or None where any entry cannot be read."""
    table = {}
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for name in names:
        if not name.isdigit():
            continue
        try:
            text = (root / name / 'stat').read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue  # it ended between the listing and the read
        except (OSError, UnicodeError):
            return None
        try:
            fields = text.rsplit(')', 1)[1].split()
            state, parent, start = fields[0], int(fields[1]), fields[19]
        except (IndexError, ValueError):
            return None
        if state in EXITED:
            continue
        if not start.isdigit() or parent < 0:
            return None
        table[int(name)] = (parent, start)
    return table


def descendants(table: dict[int, tuple[int, str]], root: int) -> dict[int, tuple[int, str]]:
    """Every live process under ROOT, by pid."""
    found, frontier = {}, {root}
    while frontier:
        frontier = {pid for pid, (parent, _) in table.items()
                    if parent in frontier and pid not in found and pid != root}
        found.update((pid, table[pid]) for pid in frontier)
    return found


def children(table: dict[int, tuple[int, str]], pid: int) -> set[int]:
    return {child for child, (parent, _) in table.items() if parent == pid}


def allowed(table: dict[int, tuple[int, str]], root: int, watch: tuple[int, str] | None) -> bool:
    """ROOT's live descendants are none, or exactly the registered watch WATCH (pid, kernel start) and its own shell:
    the shell a direct child of ROOT whose one child is the watch, and the watch with no child of its own. Any other
    descendant, a sibling of that shell at ROOT included, fails."""
    under = descendants(table, root)
    if not under:
        return True
    if watch is None:
        return False
    pid, start = watch
    if under.get(pid, (None, None))[1] != start:
        return False
    shell = under[pid][0]
    return (shell != root and shell in under and under[shell][0] == root and children(table, shell) == {pid}
            and not children(table, pid) and set(under) == {pid, shell})


def sole_watch(seat, launched, *, observe=observe, registered=None) -> bool:
    """Nothing of the launch's background work can still run: the launch is live in its pane with its own kernel
    start, and two whole observations of the process table agree that its program has no live descendant but the
    seat's one registered inbox watch and its shell (allowed), with the registration and the launch unchanged around
    them. Any unreadable entry, change or doubt is False."""
    from . import inbox_watch

    registered = registered or inbox_watch.registered_watch
    try:
        if (launched is None or type(launched.pid) is not int or launched.pid <= 0 or not launched.start
                or not seat._launch_is_live(launched)):
            return False
        watch = registered(seat, launched)
        first = observe()
        if first is None or first.get(launched.pid, (None, None))[1] != launched.start:
            return False
        if not allowed(first, launched.pid, watch):
            return False
        second = observe()
        if (second is None or second.get(launched.pid) != first[launched.pid]
                or descendants(second, launched.pid) != descendants(first, launched.pid)):
            return False
        return registered(seat, launched) == watch and seat._launch_is_live(launched) and seat.launched() == launched
    except Exception:
        return False

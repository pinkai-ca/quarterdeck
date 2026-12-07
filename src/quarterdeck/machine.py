"""What a seat costs the machine: its process tree, sampled on the service's tick.

Tokens say what a seat cost the provider; this says what it cost the shared box: CPU
seconds, peak memory, the most processes at once, and the bytes written to disk, read from
the processes' own counters under /proc. The service accumulates a turn's figures while it
runs and hands them to the Ledger when the turn is ingested.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from .ledger import Machine

CLOCK_TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
PROGRAM_BASENAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,254}")


@dataclass
class Process:
    pid: int
    parent: int
    cpu_seconds: float
    rss: int
    write_bytes: int
    started: str
    observed: int
    started_at: float | None = None
    program: str | None = None


def process_details_allowed(seat) -> bool:
    role = getattr(getattr(seat, "spec", None), "role", None)
    session = getattr(seat.session, "name", None)
    return (seat.session.human is False and bool(role and session)
            and role.casefold() not in {"desk", "office", "counsel"} and session.casefold() != "office"
            and seat.name.casefold() not in {"desk", "counsel"})


def executable_basename(process: Process, *, proc: Path = Path("/proc")) -> str | None:
    """Read executable metadata for a crew process, using its sampled identity."""
    entry = proc / str(process.pid)
    try:
        name = os.path.basename(os.readlink(entry / "exe"))
        started = (entry / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError, ValueError):
        return None
    return name if started == process.started and PROGRAM_BASENAME.fullmatch(name) else None


def processes() -> dict[int, Process]:
    """Every process the user can read, with its parent, CPU seconds, resident set and bytes written."""
    found = {}
    observed = time.monotonic_ns()
    boot_at = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = Path(entry.path, "stat").read_text()
            fields = stat.rsplit(")", 1)[1].split()
            parent, utime, stime, rss_pages = int(fields[1]), int(fields[11]), int(fields[12]), int(fields[21])
            started_at = boot_at + int(fields[19]) / CLOCK_TICKS
            write_bytes = 0
            for line in Path(entry.path, "io").read_text().splitlines():
                if line.startswith("write_bytes:"):
                    write_bytes = int(line.split()[1])
        except (OSError, IndexError, ValueError):
            continue
        found[pid] = Process(pid, parent, (utime + stime) / CLOCK_TICKS, rss_pages * PAGE, write_bytes,
                             fields[19], observed, started_at)
    return found


def tree(root: int, table: dict[int, Process] | None = None) -> list[Process]:
    """The root process and every descendant."""
    table = table if table is not None else processes()
    children: dict[int, list[Process]] = {}
    for process in table.values():
        children.setdefault(process.parent, []).append(process)
    found, stack = [], [root]
    while stack:
        pid = stack.pop()
        if pid in table:
            found.append(table[pid])
        stack.extend(child.pid for child in children.get(pid, []))
    return found


@dataclass
class Meter:
    """Accumulates one process tree's machine use over a turn, from repeated samples; a new process gets a new meter."""

    root: int
    first: dict[int, Process] = field(default_factory=dict)
    last: dict[int, Process] = field(default_factory=dict)
    peak_rss: int = 0
    max_processes: int = 0
    launch_start: str | None = None
    process_details: bool = False
    earlier_children: frozenset[tuple[int, str]] = frozenset()

    def sample(self, table: dict[int, Process] | None = None, *, program_reader=None) -> None:
        seen = tree(self.root, table)
        self.peak_rss = max(self.peak_rss, sum(p.rss for p in seen))
        self.max_processes = max(self.max_processes, len(seen))
        root = next((process for process in seen if process.pid == self.root), None)
        details = self.process_details and root is not None and (
            self.launch_start is None or root.started == self.launch_start)
        for process in seen:
            program = None
            if details:
                previous = self.last.get(process.pid)
                same_process = previous is not None and previous.started == process.started
                if same_process:
                    program = previous.program
                if not same_process or previous.observed != process.observed:
                    name = program_reader(process) if program_reader is not None else process.program
                    if name and PROGRAM_BASENAME.fullmatch(name):
                        program = name
            if process.program != program:
                process = replace(process, program=program)
            self.first.setdefault(process.pid, process)
            self.last[process.pid] = process

    def next_turn(self, started, ended) -> Meter:
        """Carry only child identities with evidence of a birth in an accounted turn."""
        next_meter = Meter(self.root, launch_start=self.launch_start, process_details=self.process_details)
        root = self.last.get(self.root)
        if not self.process_details or root is None or (self.launch_start is not None and root.started != self.launch_start):
            return next_meter
        if started is None or ended is None:
            return next_meter
        start, end = started.timestamp(), ended.timestamp()
        next_meter.earlier_children = frozenset(
            (pid, child.started) for pid, child in self.last.items() if pid != self.root and (
                (pid, child.started) in self.earlier_children
                or child.started_at is not None and start <= child.started_at and child.started_at + 1 / CLOCK_TICKS <= end))
        return next_meter

    def result(self, *, turn_started=None) -> Machine:
        def delta(first, last):
            if (first.started == last.started and last.observed > first.observed
                    and last.cpu_seconds >= first.cpu_seconds):
                return last.cpu_seconds - first.cpu_seconds
            return None

        root = self.last.get(self.root)
        cpu = None
        program_cpu = {}
        earlier_child = False
        if (root is not None and (self.launch_start is None or root.started == self.launch_start)
                and (root_delta := delta(self.first[self.root], root)) is not None):
            deltas = {pid: delta(self.first[pid], item) or 0.0
                      for pid, item in self.last.items() if pid != self.root}
            cpu = round(root_delta + sum(deltas.values()), 2)
            if self.process_details:
                deltas[self.root] = root_delta
                for pid, seconds in deltas.items():
                    if seconds <= 0:
                        continue
                    item = self.last[pid]
                    if item.program and item.program == self.first[pid].program:
                        program_cpu[item.program] = program_cpu.get(item.program, 0.0) + seconds
                    if ((pid, item.started) in self.earlier_children and turn_started is not None
                            and item.started_at is not None and item.started_at + 1 / CLOCK_TICKS <= turn_started.timestamp()):
                        earlier_child = True
        written = sum(self.last[pid].write_bytes - self.first[pid].write_bytes for pid in self.last)
        return Machine(cpu, self.peak_rss, self.max_processes, written, cpu_measured=cpu is not None,
                       program_cpu=program_cpu, earlier_child=earlier_child)

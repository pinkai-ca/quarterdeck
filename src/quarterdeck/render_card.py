"""One observation of a declared card and its systemd user unit. No process is killed by PID."""

from dataclasses import dataclass, field
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

from . import local_engines as engines
from .ship import ShipError


class Changing(ShipError):
    """A unit transition made this observation inconclusive."""


@dataclass(frozen=True)
class Observation:
    active: str
    pid: str
    invocation: str
    occupied: bool
    job: bool = False
    ambient: dict[str, str] = field(default_factory=dict)

    @property
    def running(self):
        return (not self.job and self.active == 'active' and self.pid != '0'
                and bool(self.invocation) and self.occupied)

    @property
    def empty(self):
        return (not self.job and self.active in ('inactive', 'failed')
                and self.pid == '0' and not self.occupied)


def holders(xml, uuid):
    """Read *all* process types. A compute-only query would miss a graphics client."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise ShipError('unreadable GPU inventory') from None
    cards = root.findall('gpu')
    if (len(cards) != 1 or cards[0].findtext('uuid') != uuid
            or len(cards[0].findall('processes')) != 1):
        raise ShipError('card index, UUID or process inventory unproved')
    processes = cards[0].find('processes')
    pids = {}
    if (processes.text or '').strip():
        raise ShipError('GPU process list unavailable')
    for row in processes:
        pid = row.findtext('pid', '')
        kind = row.findtext('type')
        if (row.tag != 'process_info' or len(row.findall('pid')) != 1
                or not re.fullmatch('[1-9][0-9]*', pid) or pid in pids
                or len(row.findall('type')) != 1 or kind not in ('C', 'G', 'C+G')):
            raise ShipError('unidentified GPU holder')
        pids[pid] = kind
    return pids


def group_of(pid):
    rows = (Path('/proc') / pid / 'cgroup').read_text().splitlines()
    groups = [line[3:] for line in rows if line.startswith('0::/')]
    if len(groups) != 1:
        raise ShipError('process cgroup unproved')
    return groups[0]


def process_stamp(pid):
    """Start ticks are unique to a boot. A persistent hold can outlive that boot."""
    from .servicectl import process_start
    from .start_attempt import boot_id

    boot, ticks = boot_id(), process_start(int(pid))
    return f'{boot}:{ticks}' if boot and ticks else None


def valid_stamp(stamp):
    shape = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[0-9]+'
    return isinstance(stamp, str) and re.fullmatch(shape, stamp) is not None


def owned(group, pid, clients, read_group, read_start, ambient):
    """Only the opening observation may admit an outside graphics client.

    Return engine occupancy and the original display identities. A display
    client may close. Never replace a departed client with a new identity.
    """
    opening = ambient is None
    baseline = {} if opening else ambient
    active = pid != '0'
    if active and (not group.startswith('/') or group == '/' or read_group(pid) != group):
        raise ShipError('engine ownership is unproved')
    compute = False
    for client, kind in clients.items():
        stamp = read_start(client) if kind == 'G' else None
        owner = read_group(client)
        if active and owner == group and client not in baseline:
            compute |= kind in ('C', 'C+G')
            continue
        if (kind != 'G' or not owner.startswith('/') or owner == group
                or not valid_stamp(stamp) or read_start(client) != stamp):
            raise ShipError('another process holds the card or ownership is unproved')
        if opening and active:
            baseline[client] = stamp
        elif baseline.get(client) != stamp:
            raise ShipError('new graphics client or reused PID holds the card')
    return compute, baseline


class Hardware:
    """Bound every command by both its normal timeout and the remaining caller budget."""

    def __init__(self, remaining, *, run=None, fetch=None, read_group=None, read_start=None):
        self.remaining = remaining
        self._run = run or subprocess.run
        self._fetch = fetch or engines.fetch
        self._group = read_group or group_of
        self._start = read_start or process_stamp

    def run(self, command, *, timeout, **options):
        return self._run(command, timeout=min(timeout, self.remaining()), **options)

    def output(self, *args):
        result = self.run(list(args), timeout=5, capture_output=True, check=False)
        if result.returncode or result.stderr.strip():
            raise ShipError(f'{args[0]} could not confirm the operation')
        return result.stdout

    def unit(self, unit):
        fields = (*engines._PROPERTIES, 'Id', 'ControlGroup')
        lines = self.output('systemctl', '--user', 'show', '--all',
                            '--property=' + ','.join(fields), '--', unit).decode().splitlines()
        values = dict(line.split('=', 1) for line in lines)
        if len(lines) != len(fields) or values.pop('Id') != unit:
            raise ShipError('unit identity unproved')
        group = values.pop('ControlGroup')
        shown = engines.parse_show('\n'.join(f'{k}={v}' for k, v in values.items()), 0)
        if not shown or not shown['enabled']:
            raise ShipError('declared engine is not enabled')
        return shown, group

    def jobs(self, unit):
        return self.output('systemctl', '--user', 'list-jobs', '--no-legend', '--no-pager', '--plain', '--', unit)

    def observe(self, binding, ambient):
        unit = binding.unit
        jobs = self.jobs(unit)
        before, group = self.unit(unit)
        xml = self.output('nvidia-smi', '-i', str(binding.index), '-q', '-x')
        pids = holders(xml, binding.uuid)
        if self.unit(unit) != (before, group) or self.jobs(unit) != jobs:
            raise Changing('engine changed during ownership check')
        if jobs.strip() and before['pid'] == '0' and pids:
            raise Changing('waiting for the engine workers to exit')
        try:
            compute, baseline = owned(group, before['pid'], pids, self._group, self._start, ambient)
        except FileNotFoundError:
            raise Changing('a GPU process ended during the read') from None
        return Observation(before['active'], before['pid'], before['invocation'], compute, bool(jobs.strip()), baseline)

    def media(self, source, binding):
        return engines.read_media(source, binding.card, self.run)

    def change(self, binding, action):
        self.output('systemctl', '--user', action, '--no-block', '--', binding.unit)

    def healthy(self, binding):
        return engines._up(self._fetch(binding.endpoint + '/health', min(engines.HTTP_TIMEOUT, self.remaining())))

    def quiet(self, binding):
        reply = self._fetch(binding.endpoint + '/metrics', min(engines.HTTP_TIMEOUT, self.remaining()))
        counts = engines.parse_metrics(reply[1]) if engines._up(reply) and len(reply[1]) <= engines.MAX_BODY else None
        if counts is None:
            raise ShipError('engine workload unknown')
        return not counts['running'] and not counts['waiting']

"""The temporary drill owns its lifecycle while its matrix sends new orders."""
import json
from pathlib import Path
import sys

import pytest

from tests.integration.test_plain_install import DRILL_TIMEOUT, child_environment, command, scratch

pytest_plugins = ('tests.shared_install',)

DELAYED_DRAIN = '''
from functools import wraps
from pathlib import Path
import sys

from quarterdeck import console_main
from quarterdeck.service import Service

assert len(sys.argv) == 4 and sys.argv[1] == '--ship' and sys.argv[3] == 'service', sys.argv
ship = Path(sys.argv[2])
assert ship.name == 'drydock' and ship.parent.name.startswith('qd-drill-'), ship
release = Path(__file__).with_name('file-reports')
file_drops = Service.file_drops

@wraps(file_drops)
def file_after_release(self):
    if release.exists():
        file_drops(self)

Service.file_drops = file_after_release
sys.exit(console_main())
'''

ROUND2_RACE = '''
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from quarterdeck import drill, input_receipt, post
from quarterdeck.harness.synthetic_control import events

matrix = drill.Drill.matrix
wait_for = drill.wait_for
gate = Path(sys.argv[1]) if len(sys.argv) > 1 else None
release = gate.with_name('file-reports') if gate else None
observation = {}

def expire_wait_at_filing_boundary(exercise, predicate, seconds):
    orders = [m for m in exercise.store.all() if m.kind == 'order' and m.subject == 'drill round 2']
    crew_orders = [order for order in orders if order.to != 'desk']
    assert len(orders) == 6 and len(crew_orders) == 4

    def delivered_and_queued():
        for order in crew_orders:
            drops = post._own_drops(exercise.ship.runtime, order.to)
            if not any(m.kind == 'report' and m.re == order.id and m.sender == order.to for m in drops):
                return False
        return all(sum(a.accepted for a in exercise.attempts.for_message(order.id)) == 1 for order in orders)

    assert wait_for(delivered_and_queued, 60), 'service never reached the report filing boundary'
    assert all(exercise.store.closing_report(order) is None for order in crew_orders)
    observation['reports_queued_at_deadline'] = len(crew_orders)
    elapsed = 0.0

    def expire(remaining):
        nonlocal elapsed
        elapsed += remaining
        return False

    def drain(seconds):
        release.touch()
        drill.time = time
        try:
            assert wait_for(lambda: all(exercise.store.closing_report(o) for o in crew_orders), 60)
        finally:
            drill.time = clock
        expire(seconds)

    clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=drain)
    predicate._drill_clock = clock.monotonic
    predicate._drill_wait = expire
    result = wait_for(predicate, seconds)
    drill.time = clock
    return result

def racing_matrix(self, label):
    if label != 'round 2':
        return matrix(self, label)
    drill.service.stop(self.ship.runtime)
    original_new = self.store.new
    worker = next(seat for seat in self.seats() if seat.name == 'worker-1')
    arrived = []
    started = False
    def new(*args, **kwargs):
        nonlocal started
        message = original_new(*args, **kwargs)
        if message.kind == 'order' and message.to == worker.name and message.subject == 'drill round 2':
            arrived.append(message)
            if len(arrived) == 2:
                self.store.new = original_new
                # Force the legal scheduling window: after the service's no-open-
                # order snapshot, the matrix arrivals precede its automatic fresh.
                automatic = worker.spec.fresh == 'after-order'
                observation['configured_after_order'] = automatic
                if automatic:
                    worker.fresh()
                    observation['launch_receipts'] = [self.attempts.latest(worker.name).get(o.id) for o in arrived]
                drill.service.start(self.ship, qd=gate)
                started = True
        return message
    self.store.new = new
    patience = self.patience
    self.patience = 5
    if gate:
        drill.wait_for = lambda predicate, seconds: expire_wait_at_filing_boundary(self, predicate, seconds)
    try:
        matrix(self, label)
        keyboard = events(worker.home)
        observation['worker_orders'] = {}
        for order in arrived:
            forms = post.delivered_forms(order)
            kinds = [event['event'] for event in keyboard
                     if any(input_receipt.same_text(event['text'], form) for form in forms)]
            observation['worker_orders'][order.sender] = {
                'submitted': kinds.count('submitted'),
                'accepted': kinds.count('accepted') + kinds.count('consumed'),
                'closed': self.store.closing_report(order) is not None,
            }
    finally:
        drill.wait_for = wait_for
        drill.time = time
        if release:
            release.touch()
        self.patience = patience
        self.store.new = original_new
        if not started:
            drill.service.start(self.ship)
drill.Drill.matrix = racing_matrix
passed, lines = drill.run(None)
print(json.dumps(dict(passed=passed, lines=lines, race=observation)))
'''


@pytest.mark.parametrize('late_filing', [False, True], ids=['ordinary', 'late-filing'])
def test_installed_matrix_keeps_its_explicit_lifecycle_after_new_round_orders(
        scratch, private_socket_root, shared_wheel, late_filing):
    outside = scratch / 'outside'
    outside.mkdir()
    env = child_environment(scratch / 'child', private_socket_root)
    prefix = scratch / 'installed'
    command(sys.executable, '-I', '-m', 'venv', prefix, cwd=outside, env=env)
    python = prefix / 'bin/python'
    command(python, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps', shared_wheel.path,
            cwd=outside, env=env)
    assert not shared_wheel.source.exists()
    assert not shared_wheel.build_environment.exists()
    env['PATH'] = str(prefix / 'bin') + ':/usr/bin:/bin'
    args = []
    if late_filing:
        gate = outside / 'qd'
        gate.write_text(f'#!{python}\n{DELAYED_DRAIN}')
        gate.chmod(0o700)
        args.append(gate)
    result = json.loads(command(python, '-I', '-c', ROUND2_RACE, *args, cwd=outside, env=env,
                                timeout=DRILL_TIMEOUT))
    assert result['passed'], json.dumps(result, indent=2)
    if late_filing:
        assert result['race'].pop('reports_queued_at_deadline') == 4
        assert sum('round 2:' in line and 'matching report seen in drop' in line
                   for line in result['lines']) == 4
    assert result['race'] == dict(configured_after_order=False, worker_orders={
        sender: dict(submitted=1, accepted=1, closed=True) for sender in ('captain', 'desk')})
    assert not list(Path(env['TMPDIR']).glob('qd-drill-*'))
    assert not list(private_socket_root.glob('qd-pt-*'))

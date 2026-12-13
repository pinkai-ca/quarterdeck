"""Which complete Claude admission may become the default, and what status names for the launch that proved it.

Synthetic records, readings and ships only. No provider is called, no admission is staged into a ship runtime,
and no seat is launched.
"""

from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import credential, headlines, post, provenance, quota, service as service_module, watch
from quarterdeck.harness import claude, claude_admission as forms, scratch
from quarterdeck.harness import claude_default_eligibility as policy
from quarterdeck.harness import claude_eligibility as eligibility
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness.synthetic_record import ClaudeShape
from quarterdeck.harness.types import Screen
from quarterdeck.ledger import Ledger
from quarterdeck.record_owner import Owned
from quarterdeck.seat import Launched, Seat
from quarterdeck.service import Service
from quarterdeck.ship import load
from quarterdeck.tmux import Pane
from tests.compaction_shapes import Native
from tests.unit.test_claude_2333_measured_forms import held, own_place, watch_arm
from tests.unit.test_claude_release_binding import (
    CANDIDATE, CANDIDATE_DIGEST, ORDINARY, admission, bound, published, reading, relabel, unchecked)
from tests.unit.test_claude_unmeasured_error_hold import refusal, state_of
from tests.unit.test_cross_program_failover import usage
from quarterdeck import seat as seatmod

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

MEASURED_TOKENS = (0, 19, 13, 23, 17, 0)  # turn, read_cached, read_uncached, cache_written, written, unmeasured
OTHER_TOKENS = (0, 5, 2, 7, 3, 0)
MEASURED_USAGE = dict(input_tokens=13, output_tokens=17, cache_read_input_tokens=19, cache_creation_input_tokens=23)
OTHER_USAGE = dict(input_tokens=2, output_tokens=3, cache_read_input_tokens=5, cache_creation_input_tokens=7)
NONBLOCKING = ('remote-wake', 'model', 'effort', 'terminal-overload', 'usage-refusal')


def _damaged():
    complete = admission()
    return unchecked(complete, [item for item in complete.observations if item.name != 'child'])


def _names(decision):
    return tuple(line.split(': ', 1)[0] for line in policy.named_holds(decision))


# -- the decision -----------------------------------------------------------------------------------------------------


def test_a_four_exclusion_admission_is_a_first_wave_and_not_eligible():
    decision = policy.decide(admission())
    assert decision.blocking == ('reactive-compact',)
    assert decision.first_wave is True and decision.eligible is False
    assert decision.accounting.state == policy.BOUND and decision.accounting.hold == ''
    assert _names(decision) == NONBLOCKING
    assert 'reactive-compact' not in _names(decision)


def test_witnessing_reactive_compaction_is_eligible_while_usage_refusal_stays_excluded():
    decision = policy.decide(admission(witnessed=('reactive-compact',)))
    assert decision.blocking == ()
    assert decision.eligible is True and decision.first_wave is False
    assert 'usage-refusal' in _names(decision) and 'reactive-compact' not in _names(decision)


def test_witnessing_usage_refusal_alone_leaves_only_reactive_compaction_blocking():
    decision = policy.decide(admission(witnessed=('usage-refusal',)))
    assert decision.blocking == ('reactive-compact',)
    assert decision.first_wave is True and decision.eligible is False
    assert 'usage-refusal' not in _names(decision)


def test_witnessing_reactive_compaction_and_usage_refusal_is_eligible():
    decision = policy.decide(admission(witnessed=('reactive-compact', 'usage-refusal')))
    assert decision.blocking == () and decision.eligible is True and decision.first_wave is False
    assert 'usage-refusal' not in _names(decision)


def test_a_witnessed_terminal_overload_stays_a_first_wave():
    decision = policy.decide(admission(witnessed=('terminal-overload',)))
    assert decision.blocking == ('reactive-compact',)
    assert decision.first_wave is True and decision.eligible is False
    assert 'terminal-overload' not in _names(decision) and 'usage-refusal' in _names(decision)


def test_a_missing_gate_keeps_the_decision_held():
    decision = policy.decide(_damaged())
    assert decision.eligible is False and decision.first_wave is False
    assert decision.accounting == policy.Gate(policy.ACCOUNTING, policy.HELD, policy.ACCOUNTING_HOLD)
    assert 'child' in decision.blocking and policy.ACCOUNTING in decision.blocking
    assert 'reactive-compact' in decision.blocking
    assert policy.named_holds(decision)  # intact exclusions stay named; the missing gate blocks instead


def test_no_admission_and_the_measured_release_bind_nothing():
    none = policy.decide(None)
    assert none.eligible is False and none.accounting.state == policy.HELD
    assert policy.NO_ADMISSION_HOLD in none.gates[0].hold
    measured = unchecked(admission(), admission().observations)
    object.__setattr__(measured, 'candidate', forms.Artifact(eligibility.MEASURED, 'd' * 64))
    decision = policy.decide(measured)
    assert decision.eligible is False and decision.first_wave is False
    assert all(gate.hold == policy.MEASURED_HOLD for gate in decision.gates)
    assert policy.ACCOUNTING in decision.blocking


def test_the_policy_module_stays_outside_the_harness_package_init():
    source = Path(policy.__file__).resolve().parent.joinpath('__init__.py').read_text()
    assert 'claude_default_eligibility' not in source


# -- accounting -------------------------------------------------------------------------------------------------------


def _with_usage(rows, usage_fields):
    rows = relabel(rows)
    for row in rows:
        message = row.get('message')
        if isinstance(message, dict) and message.get('role') == 'assistant':
            message['usage'] = dict(usage_fields)
    return rows


def _account(path, reading):
    adapter = ClaudeHarness().with_reading_binding(lambda record: reading)
    trusted = path.parent / 'trusted'
    trusted.mkdir(exist_ok=True)
    # A second reading of the same record must not reuse the first reading's ledger row.
    ledger_path = path.parent / f'ledger-{reading.key!r}.sqlite'
    with Ledger(ledger_path) as book:
        actor = Service.__new__(Service)
        actor.runtime, actor.store, actor.ledger = path.parent, SimpleNamespace(all=lambda: [], claimed=lambda *_: None), book
        actor.read_marks, actor.account_errors, actor.meters = {}, {}, {}
        seat = SimpleNamespace(name='worker', trusted=trusted, home=path.parent, harness=adapter,
                               session=SimpleNamespace(human=False), pane=lambda: None,
                               record=lambda: path, launched=lambda: None)
        actor.resolved_seats = lambda: [seat]
        actor.account_records(source_records={'worker': [Owned(path, 'claude', adapter)]}, process_table={},
                              source_screens={}, source_reader_keys={}, replay=False)
        return [tuple(row) for row in book.db.execute(
            'SELECT turn, read_cached, read_uncached, cache_written, written, unmeasured FROM turns ORDER BY turn')]


def test_a_measured_form_that_needs_the_binding_accounts_to_literal_totals(tmp_path):
    built = watch_arm(tmp_path)
    old = own_place(tmp_path / 'old', built)
    path = own_place(tmp_path / 'candidate', _with_usage(built, MEASURED_USAGE))
    assert not held(reading(old, eligibility.UNBOUND))
    assert held(reading(path, eligibility.UNBOUND)) and reading(path, bound()) == reading(old, eligibility.UNBOUND)
    assert _account(path, eligibility.UNBOUND) == [MEASURED_TOKENS]
    assert _account(path, bound(ORDINARY)) == [MEASURED_TOKENS]
    other = own_place(tmp_path / 'other', _with_usage(built, OTHER_USAGE))
    assert _account(other, bound(ORDINARY)) == [OTHER_TOKENS]
    held_decision = policy.decide(_damaged())
    assert held_decision.eligible is False and held_decision.accounting.state == policy.HELD
    assert held_decision.accounting.hold == policy.ACCOUNTING_HOLD


# -- status -----------------------------------------------------------------------------------------------------------


def _pin(runtime, found):
    binary, evidence = published(runtime, found)
    ship = SimpleNamespace(runtime=runtime, program_pins={forms.PROGRAM: SimpleNamespace(
        sha256=binary, admission_sha256=evidence)})
    return ship, binary


def _launch(version, digest):
    return SimpleNamespace(version=version, program_evidence={'sha256': digest, 'prefix': None},
                           pane='%1', pid=1, at='a', harness='claude')


def _seat(name, ship, launch):
    return SimpleNamespace(name=name, ship=ship, launched=lambda: launch, session=SimpleNamespace(human=False))


def _admission_lines(seat, resolved=None):
    context = {}
    watch._run_step('launch', seat, context, None, None, None)
    step = watch._run_step('admission', seat, context, None, None, None, admission_resolved=resolved)
    assert not any(target in ('needs_human', 'seat_holds') for target, _value, _how in step.ops)
    return [value for target, value, how in step.ops if target == 'release_limitations' and how == 'append']


def _limitation_lines(*names):
    holds = policy.named_holds(policy.decide(admission()))
    return [f'{name}: {hold}' for name in names for hold in holds]


def _facts_for(*names, **fields):
    return watch.Facts('ok', 0, 0, 0, release_limitations=_limitation_lines(*names), **fields)


def test_status_names_every_nonblocking_hold_for_the_launch_admission(tmp_path, monkeypatch):
    found = admission()
    ship, binary = _pin(tmp_path, found)
    reads = []
    real = policy.forms.resolve

    def once(runtime, binary_digest, evidence_digest):
        reads.append((binary_digest, evidence_digest))
        return real(runtime, binary_digest, evidence_digest)

    monkeypatch.setattr(policy.forms, 'resolve', once)
    monkeypatch.setattr(policy.forms, 'read', lambda *args, **kwargs: pytest.fail('status walked an attempt itself'))
    launch = _launch(CANDIDATE, binary)
    lines = []
    for name in ('worker', 'worker-2'):
        lines.extend(_admission_lines(_seat(name, ship, launch)))
    # Separate readings do not share a map, so each one reads the admission.
    assert reads == [(binary, ship.program_pins[forms.PROGRAM].admission_sha256)] * 2
    expected = [f'{name}: {hold}' for name in ('worker', 'worker-2') for hold in policy.named_holds(policy.decide(found))]
    assert lines == expected
    assert [line.split(': ', 2)[1] for line in lines if line.startswith('worker:')] == list(NONBLOCKING)
    assert all('reactive-compact' not in line and policy.ACCOUNTING_HOLD not in line for line in lines)
    reads.clear()
    shared = {}
    shared_lines = []
    for name in ('worker', 'worker-2'):
        shared_lines.extend(_admission_lines(_seat(name, ship, launch), resolved=shared))
    assert shared_lines == expected
    assert reads == [(binary, ship.program_pins[forms.PROGRAM].admission_sha256)]


def test_one_seat_shows_its_gates_as_one_release_limitation():
    facts = _facts_for('worker')
    line = facts.line()
    assert 'worker release limitation: remote-wake, model, effort, terminal-overload, usage-refusal' in line
    assert 'seat held' not in line and 'seats held' not in line and 'needs a human' not in line
    assert 'no driver can produce' not in line
    detailed = headlines.details(facts)
    for item in _limitation_lines('worker'):
        assert item in detailed
    assert 'no driver can produce' in ' '.join(detailed)
    group = _limitation_group(facts)
    assert (group.summary, group.count) == ('1 release limitation', 1)


def test_two_seats_count_as_two_release_limitations(monkeypatch):
    facts = _facts_for('worker', 'worker-2')
    line = facts.line()
    assert '2 release limitations' in line
    assert '10 ' not in line and 'seat held' not in line and 'seats held' not in line
    assert 'needs a human' not in line
    detailed = headlines.details(facts)
    for item in _limitation_lines('worker', 'worker-2'):
        assert item in detailed
    assert _limitation_group(facts).count == 2
    monkeypatch.setattr(headlines, 'WIDTH', 240)
    wide = facts.line()
    assert 'worker release limitation: remote-wake, model, effort, terminal-overload, usage-refusal' in wide
    assert 'worker-2 release limitation: remote-wake, model, effort, terminal-overload, usage-refusal' in wide
    assert 'no driver can produce' not in wide


def test_release_limitations_stay_apart_from_a_real_hold_and_an_unknown_refusal():
    refusal = 'worker: api error form unmeasured'
    real = 'helper: held for this seat alone: OSError: x'
    facts = _facts_for('worker', 'worker-2', needs_human=['worker'], seat_holds=[refusal, real])
    line = facts.line()
    assert refusal in line and real in line
    assert '2 release limitations' in line
    assert 'seats held' not in line and '5 seat' not in line and '10 seat' not in line
    assert 'worker-2 needs a human' not in line and 'worker-2' not in ' '.join(facts.seat_holds)
    human = next(item for item in headlines.details(facts) if item.startswith('worker:'))
    assert human == refusal
    assert 'no driver can produce' not in human
    for item in _limitation_lines('worker', 'worker-2'):
        assert item in headlines.details(facts)


def test_a_narrow_line_counts_the_seat_and_keeps_the_gates_when_they_fit(monkeypatch):
    facts = _facts_for('worker')
    assert 'remote-wake, model, effort, terminal-overload, usage-refusal' in facts.line()
    monkeypatch.setattr(headlines, 'WIDTH', 70)
    assert facts.line() == 'service ok · 0 waiting · 1 release limitation · qd status'


def test_no_admission_and_an_ordinary_hold_are_unchanged():
    quiet = watch.Facts('ok', 0, 0, 0)
    assert quiet.line() == 'service ok · 0 waiting · qd status'
    assert 'release limitation' not in quiet.line()
    ordinary = watch.Facts('ok', 0, 0, 0, seat_holds=['worker: held for this seat alone: OSError: x'])
    assert ordinary.line() == ('service ok · worker: held for this seat alone: OSError: x · 0 waiting · qd status')
    assert 'release limitation' not in ordinary.line()


def test_a_full_collection_and_a_post_refresh_name_the_same_release_limitations(drydock, monkeypatch):
    from quarterdeck import program_rollout
    from quarterdeck.ship import load

    ship = load(drydock)
    ship.runtime.mkdir(parents=True, exist_ok=True)
    found = admission()
    binary, evidence = published(ship.runtime, found)
    # A path keeps the release-waiting reader on its ordinary held outcome. The namespace is not a program pin.
    ship.program_pins[forms.PROGRAM] = SimpleNamespace(
        sha256=binary, admission_sha256=evidence, path=Path('unpinned'))
    launch = _launch(CANDIDATE, binary)
    launch.pool = 'fake'
    real_launched = Seat.launched

    def launched(self):
        if self.name in {'worker-1', 'captain'}:
            return launch
        return real_launched(self)

    reads = []
    real = forms.resolve

    def once(runtime, binary_digest, evidence_digest):
        reads.append((binary_digest, evidence_digest))
        return real(runtime, binary_digest, evidence_digest)

    monkeypatch.setattr(Seat, 'launched', launched)
    # No live pane: the seat stays unread, and the collection never asks a missing tmux for one.
    monkeypatch.setattr(Seat, 'pane', lambda self: None)
    monkeypatch.setattr(forms, 'resolve', once)
    monkeypatch.setattr(program_rollout, 'status', lambda *args, **kwargs: [])
    store = post.Store(ship.runtime)
    facts, kept = watch.collect(ship, None, store=store, login=[], walls=[])
    assert reads == [(binary, evidence)]
    refreshed = watch.refresh_post(kept, store=store)
    assert reads == [(binary, evidence)]
    again = watch.facts(ship, None, store=store, login=[], walls=[])
    assert reads == [(binary, evidence), (binary, evidence)]
    assert facts.release_limitations
    assert {line.split(': ', 2)[0] for line in facts.release_limitations} == {'worker-1', 'captain'}
    assert facts.release_limitations == refreshed.release_limitations == again.release_limitations
    assert facts.line() == refreshed.line() == again.line()
    assert refreshed == again


def _limitation_group(facts):
    found = [group for group in headlines.sections(facts).lower if 'release limitation' in group.summary]
    assert len(found) == 1
    return found[0]


def test_a_version_match_alone_names_nothing(tmp_path):
    ship, binary = _pin(tmp_path, admission())
    same_version = _admission_lines(_seat('worker', ship, _launch(CANDIDATE, 'd' * 64)))
    other_version = _admission_lines(_seat('worker', ship, _launch('2.1.339', binary)))
    assert same_version == [] and other_version == []


def test_status_names_the_one_complete_later_attempt(tmp_path):
    found = admission()
    binary, evidence = published(tmp_path, found, 2)
    ship = SimpleNamespace(runtime=tmp_path, program_pins={forms.PROGRAM: SimpleNamespace(
        sha256=binary, admission_sha256=evidence)})
    lines = _admission_lines(_seat('worker', ship, _launch(CANDIDATE, binary)))
    assert [line.split(': ', 2)[1] for line in lines] == list(NONBLOCKING)


def test_two_complete_attempts_name_nothing(tmp_path):
    found = admission()
    binary, evidence = published(tmp_path, found, 1)
    published(tmp_path, found, 2)
    ship = SimpleNamespace(runtime=tmp_path, program_pins={forms.PROGRAM: SimpleNamespace(
        sha256=binary, admission_sha256=evidence)})
    assert _admission_lines(_seat('worker', ship, _launch(CANDIDATE, binary))) == []


def test_status_uses_the_pinned_admission_and_not_another_of_the_same_version(tmp_path):
    ship, binary = _pin(tmp_path, admission())
    witnessed = admission(witnessed=('terminal-overload',))
    assert witnessed.candidate.version == CANDIDATE
    lines = _admission_lines(_seat('worker', ship, _launch(CANDIDATE, binary)))
    assert any(line.startswith('worker: terminal-overload:') for line in lines)
    assert 'terminal-overload' not in _names(policy.decide(witnessed))


# -- the allowance move -----------------------------------------------------------------------------------------------


@pytest.fixture
def candidate_worker(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('''[ship]
name="synthetic"
[pools.primary]
provider="anthropic"
[pools.secondary]
provider="anthropic"
[sessions.crew]
[seats.worker]
session="crew"
harness="claude"
model="synthetic-candidate"
pool=["primary", "secondary"]
''')
    ship = load(tmp_path)
    live = {'pane': Pane('%1', 'crew', 'worker', 101, 80, 24, False, False, None)}
    tmux = SimpleNamespace(pane=lambda ident: live['pane'] if live['pane'] and live['pane'].id == ident else None,
                           kill_window=lambda ident, *, expected_pid=None: live.update(pane=None),
                           capture=lambda *a, **k: '')
    seat = Seat(ship, ship.seat('worker'), tmux)
    seat.home.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    record = Native(seat.home / 'projects' / 'synthetic' / 'synthetic.jsonl', 'claude')
    record.finish()
    rows = [json.loads(line) for line in record.path.read_text().splitlines()]
    for row in rows:
        row['version'] = CANDIDATE
    record.path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    text = record.path.read_text()
    assert 'isApiErrorMessage' not in text and 'usage_limit_reached' not in text
    Launched('%1', 101, (post.now() - timedelta(minutes=1)).isoformat(), 'primary', None, ['claude'], CANDIDATE,
             'claude', start='1', program_evidence={'sha256': CANDIDATE_DIGEST, 'prefix': None},
             provider_route=provenance.provider_route(seat.pool)).write(seat.trusted / 'launch.json')
    (seat.trusted / 'record').write_text(str(record.path))
    seat.record()
    launches = []

    def open_window(argv, env, path, attempt=None):
        launches.append(argv)
        shape = ClaudeShape(seat.home, tmp_path, f'synthetic-target-{len(launches)}', seat.spec.model)
        shape.begin('new synthetic input', seat.spec.model, 'none')
        shape.end('new synthetic reply')
        live['pane'] = Pane(f'%{len(launches) + 1}', 'crew', 'worker', 101 + len(launches), 80, 24, False, False, None)
        return live['pane']

    monkeypatch.setattr(seat, '_open_window', open_window)
    monkeypatch.setattr(seat, '_survives', lambda *a: None)
    monkeypatch.setattr(seatmod.shutil, 'which', lambda *a, **k: '/usr/bin/sh')
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: str(pid))
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: False)
    monkeypatch.setattr(ClaudeHarness, 'version', lambda self: CANDIDATE)
    monkeypatch.setattr(ClaudeHarness, 'screen', lambda *a: Screen('', '', working=False))
    monkeypatch.setattr(ClaudeHarness, 'usage', lambda *a: pytest.fail('test queried a real provider'))
    monkeypatch.setattr(credential, 'reseed', lambda *a, **k: None)
    monkeypatch.setattr(service_module, 'seats', lambda *a: [seat])
    monkeypatch.setattr(service_module.machine, 'processes', lambda: {})
    monkeypatch.setattr(quota, 'refresh', lambda *a: None)
    monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
    monkeypatch.setattr(scratch, 'VARIABLE', 'QD_SYNTHETIC_SCRATCH')
    svc = Service(ship, tmux)
    usage(svc, 'primary', 1.0)
    usage(svc, 'secondary', 0.2)
    yield SimpleNamespace(seat=seat, svc=svc, launches=launches, record=record.path)
    svc.ledger.close()


def test_a_candidate_worker_at_a_usage_wall_moves_to_its_next_subscription(candidate_worker, monkeypatch):
    seat, svc = candidate_worker.seat, candidate_worker.svc
    assert quota.proved_spent(svc.ledger, 'primary', seat, running=True)
    assert not quota.proved_spent(svc.ledger, 'secondary', seat, running=False)
    calls = []
    real = quota.destination

    def destination(*args, **kwargs):
        calls.append(args[1].name if len(args) > 1 else kwargs['seat'].name)
        return real(*args, **kwargs)

    def taken(action):
        start = len(calls)
        result = action()
        assert len(calls) > start
        return result

    monkeypatch.setattr(quota, 'destination', destination)
    chosen, why = taken(lambda: quota.destination(
        svc.ledger, seat, lambda name: quota.cached_open(seat.ship, svc.ledger, name, seat)))
    assert (chosen, why) == ('secondary', None)
    choice, reason = taken(lambda: seat.launch_choice(current_walled=True))
    assert choice == 'secondary' and 'walled primary' in reason
    # The walled launch is the candidate. The synthetic window the move opens does not observe a program version.
    assert seat.launched().version == CANDIDATE
    taken(svc.failover)
    assert seat.pool.name == 'secondary' and seat.harness.name == 'claude'
    assert seat.launched().pool == 'secondary'
    assert 'usage_limit_reached' not in candidate_worker.record.read_text()


# -- attention --------------------------------------------------------------------------------------------------------


def test_an_unrecognized_candidate_refusal_needs_a_person(tmp_path):
    record, state = state_of(tmp_path, refusal(CANDIDATE))
    assert state.error_hold == claude.API_ERROR_UNMEASURED
    launch = _launch(CANDIDATE, CANDIDATE_DIGEST)
    launch.pane, launch.pid, launch.at = '%1', 7, 'a'
    seat = SimpleNamespace(name='worker', harness=ClaudeHarness(), record=lambda: record, launched=lambda: launch)
    step = watch._run_step('queue', seat, {}, None, None, None)
    named = 'worker: api error form unmeasured'
    assert ('needs_human', 'worker', 'once') in step.ops
    assert ('seat_holds', named, 'append') in step.ops
    facts = watch.Facts('ok', 0, None, 0, needs_human=['worker'], seat_holds=[named])
    assert named in headlines.details(facts)
    assert 'worker' in facts.line()

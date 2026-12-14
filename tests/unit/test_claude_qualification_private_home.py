"""The Claude release check's own seat in private roots: its server, its probes and its launch, judged by the daily live
check's own helpers, with a generated stand-in server and seat. Nothing here starts a program."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, version_reading
from quarterdeck.harness.base import program_version
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as q
from quarterdeck.harness import claude_qualification_seat as seat
from quarterdeck.jail_environment import service_environment

from .test_claude_qualification import Transport, run, staged_world

ACTIONS = ('start', 'baseline_input', 'resume', 'screen_controls', 'wrapped_input', 'queue_input', 'task_input',
           'compact', 'restart', 'closed')


def stand_in(tmp_path, monkeypatch, *, server_home=None, during=None, steps=None):
    """A staged world whose private server reports the environment it was born with (or, with ``server_home``, a
    HOME outside its roots), whose seat is a stand-in, and whose every action may first run ``during(scratch)``.
    ``steps`` maps a step to its own action, ``(collector, seen)``, run before the stand-in's measure."""
    staged = staged_world(tmp_path / 'origin')
    seen = SimpleNamespace(events=[], environment=None, scratch=None, roots=None)
    server = SimpleNamespace(socket='fake', close=lambda: seen.events.append('server') or True)

    def private(*args, environment, **kwargs):
        seen.environment = environment
        reported = dict(environment, HOME=server_home) if server_home is not None else environment
        server.run = lambda *words: ''.join(f'{name}={value}\n' for name, value in reported.items())
        return server

    monkeypatch.setattr(seat.Tmux, 'private', private)

    @contextmanager
    def disposable(*args, folder, **kwargs):
        seen.scratch = folder.parent
        folder.mkdir(mode=0o700)  # as private_seat makes the private ship, which the close removes
        seen.roots = version_reading._private_roots()  # what every probe of the attempt is given
        try:
            yield SimpleNamespace(baseline=SimpleNamespace(home=folder / 'home'))
        finally:
            seen.events.append('home')

    monkeypatch.setattr(seat, 'private_seat', disposable)
    fake = Transport(staged)

    def action(self, ticket):
        seen.events.append(ticket.step.value)
        if during is not None and ticket.step == forms.Step.BASELINE_START:
            during(seen.scratch)
        if steps is not None and ticket.step in steps:
            steps[ticket.step](self, seen)
        elif ticket.step == forms.Step.CLOSE:
            self.close()
        yield from fake.measure(ticket)

    for name in ACTIONS:
        monkeypatch.setattr(seat.Collector, name, action)
    fake.open = lambda candidate, executable: seat.open_collector(staged.origin, candidate, executable)
    return staged, fake, seen


def kept(staged):
    return json.loads((staged.folder / seat.PRIVATE_HOME).read_bytes())


def test_the_server_and_every_probe_take_the_attempts_private_roots(tmp_path, monkeypatch):
    personal = tmp_path / 'personal'
    for name in ('HOME', 'XDG_CONFIG_HOME', 'CLAUDE_CONFIG_DIR'):
        monkeypatch.setenv(name, str(personal / name.lower()))
    staged, fake, seen = stand_in(tmp_path, monkeypatch)
    result = run(staged, fake)
    assert result.state == q.EVIDENCE_ONLY
    roots = {name: str(seen.scratch / 'private-home' / name.lower()) for name in daily_live.home_names()}
    assert seen.roots == (roots, str(seen.scratch))  # in this process: every version probe runs with them
    expected = {**service_environment(os.environ), **roots, version_reading.PRIVATE_ROOT: str(seen.scratch),
                version_reading.PRIVATE_NAMES: ':'.join(roots)}
    assert seen.environment == expected  # the service's own list, its homes replaced by the roots, and nothing else
    assert all(not value.startswith(str(personal)) for value in seen.environment.values())
    assert kept(staged) == {'contract': forms.CONTRACT, 'home': {'server': 'private', 'probes': 'not observed',
                                                                   'launch': 'not observed'}}
    assert not personal.exists() and not seen.scratch.exists()  # nothing made in the personal home; roots removed
    assert version_reading._private_roots() is None  # the roots ended with the attempt


def test_a_server_outside_its_roots_holds_before_any_program_starts(tmp_path, monkeypatch):
    staged, fake, seen = stand_in(tmp_path, monkeypatch, server_home=str(tmp_path / 'personal'))
    result = run(staged, fake)
    assert result.state == 'held' and result.details[0] == q.PRIVATE_HOME_UNPROVED
    assert result.stage == 'private preparation'
    assert seen.events == ['home', 'server']  # no action, and so no start, before the teardown
    assert kept(staged)['home'] == {'server': 'not private', 'probes': 'not observed', 'launch': 'not observed'}
    assert not seen.scratch.exists()
    assert q.PRIVATE_HOME_UNPROVED in q.SAFE_STOPS


@pytest.mark.parametrize('stage', ['probe', 'launch'])
def test_a_probe_or_launch_judged_outside_its_roots_holds_the_attempt(tmp_path, monkeypatch, stage):
    judged = lambda scratch: version_reading.record_verdict(str(scratch), stage, 'not private')
    staged, fake, seen = stand_in(tmp_path, monkeypatch, during=judged)
    result = run(staged, fake)
    assert result.state == 'held' and result.details[0] == q.PRIVATE_HOME_UNPROVED
    assert kept(staged)['home'][f'{stage}s' if stage == 'probe' else stage] == 'not private'
    assert not seen.scratch.exists()


def test_an_attempt_whose_server_does_not_start_keeps_no_private_roots(tmp_path, monkeypatch):
    staged = staged_world(tmp_path / 'origin')

    def refused(*args, **kwargs):
        raise seat.TmuxError('stand-in server refused')

    monkeypatch.setattr(seat.Tmux, 'private', refused)
    fake = Transport(staged)
    fake.open = lambda candidate, executable: seat.open_collector(staged.origin, candidate, executable)
    result = run(staged, fake)
    assert result.state == 'held'
    assert not list(staged.folder.glob('witness-*'))
    assert kept(staged)['home'] == dict.fromkeys(seat.HOME_STAGES, 'not observed')  # never 'private' unseen


def operator_probe(tmp_path, monkeypatch, seen):
    """The operator check's probe, as a generated program: it prints a version and marks the HOME it was given, if
    that folder still exists (it never makes one). Each call notes whether the attempt's roots were still in place."""
    script = tmp_path / 'operator-stand-in'
    script.write_text('#!/bin/sh\n[ -d "$HOME" ] && : > "$HOME/probe-ran"\necho "9.9.9 (stand-in)"\n')
    script.chmod(0o700)
    seen.probes = []

    def operator():
        held = version_reading._private_roots()
        home = Path(held[0]['HOME']) if held is not None else None
        version = program_version((str(script), '--version'))
        seen.probes.append(dict(roots=home is not None and home.is_dir(), marked=home is not None
                                and (home / 'probe-ran').exists(), ship=(seen.scratch / 'ship').exists()))
        return ['link', 'target', version]

    monkeypatch.setattr(seat, 'operator_program', operator)


def test_the_close_steps_operator_check_runs_in_its_roots_after_the_server_and_seat_end(tmp_path, monkeypatch):
    """The close step ends the server and the seat first (the remote cleanup's proof reads both gone), then checks the
    operator's program: its probe still has the private roots, its verdict is kept, and the scratch goes once after."""
    order = []

    def start(collector, seen):
        collector.operator_before = collector.operator()

    def close(collector, seen):
        collector.close()
        order.append(('closed', seen.events[-2:], (seen.scratch / 'private-home').is_dir()))
        collector.check_operator()

    steps = {forms.Step.BASELINE_START: start, forms.Step.CLOSE: close}
    staged, fake, seen = stand_in(tmp_path, monkeypatch, steps=steps)
    operator_probe(tmp_path, monkeypatch, seen)
    result = run(staged, fake)
    assert result.state == q.EVIDENCE_ONLY
    assert order == [('closed', ['home', 'server'], True)]  # the seat and the server ended; the roots stayed
    assert seen.probes == [dict(roots=True, marked=True, ship=True), dict(roots=True, marked=True, ship=False)]
    assert kept(staged)['home'] == {'server': 'private', 'probes': 'private', 'launch': 'not observed'}
    assert not seen.scratch.exists() and not list(staged.folder.glob('witness-*'))


def test_an_early_stop_keeps_the_roots_through_the_fallback_operator_check(tmp_path, monkeypatch):
    """A stop after the baseline start: the exit ends the server and the seat, then the fallback operator check runs
    in the roots, and the verdicts are kept before the scratch goes. The stop keeps its own word."""
    def start(collector, seen):
        collector.operator_before = collector.operator()

    def stop(collector, seen):
        raise q.Stop(q.RESTART_UNCLOSED)

    steps = {forms.Step.BASELINE_START: start, forms.Step.BASELINE_INPUT: stop}
    staged, fake, seen = stand_in(tmp_path, monkeypatch, steps=steps)
    operator_probe(tmp_path, monkeypatch, seen)
    result = run(staged, fake)
    assert result.state == 'held' and result.details[0] == q.RESTART_UNCLOSED
    assert seen.events[-2:] == ['home', 'server']
    assert seen.probes == [dict(roots=True, marked=True, ship=True), dict(roots=True, marked=True, ship=False)]
    assert kept(staged)['home'] == {'server': 'private', 'probes': 'private', 'launch': 'not observed'}
    assert not seen.scratch.exists()


def test_a_held_renewal_keeps_the_scratch_with_its_roots_and_still_saves_the_verdicts(tmp_path, monkeypatch):
    """A renewal the fence has not carried: the private ship stays, so the scratch and its roots stay with it."""
    def close(collector, seen):
        (seen.scratch / 'ship').mkdir(exist_ok=True)
        collector.close()

    monkeypatch.setattr(seat, 'private_retained', lambda folder: True)
    staged, fake, seen = stand_in(tmp_path, monkeypatch, steps={forms.Step.CLOSE: close})
    result = run(staged, fake)
    assert result.state == 'held' and q.PRIVATE_RENEWAL_HELD in result.details
    assert (seen.scratch / 'ship').is_dir() and (seen.scratch / 'private-home').is_dir()
    assert kept(staged)['home']['server'] == 'private'

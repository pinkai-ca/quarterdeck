"""The Claude release check's own seat in private roots: its server, its probes and its launch, judged by the daily live
check's own helpers, with a generated stand-in server and seat. Nothing here starts a program."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, version_reading
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as q
from quarterdeck.harness import claude_qualification_seat as seat
from quarterdeck.jail_environment import service_environment

from .test_claude_qualification import Transport, run, staged_world

ACTIONS = ('start', 'baseline_input', 'resume', 'screen_controls', 'wrapped_input', 'queue_input', 'task_input',
           'compact', 'restart', 'closed')


def stand_in(tmp_path, monkeypatch, *, server_home=None, during=None):
    """A staged world whose private server reports the environment it was born with (or, with ``server_home``, a
    HOME outside its roots), whose seat is a stand-in, and whose every action may first run ``during(scratch)``."""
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
        if ticket.step == forms.Step.CLOSE:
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

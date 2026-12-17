"""Each check that can end a release check's start fails by a fixed word of its own, never by an exception's text.

Stand-in seats only: no program, server, credential or network.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as collector_module
from quarterdeck.harness import scratch
from quarterdeck.harness.types import Launch
from quarterdeck.ship import ShipError

MARKER = 'private-exception-marker /home/someone/.claude/.credentials.json'
PIN_DIGEST = 'a' * 64
ADAPTER = ('--setting-sources', 'user', '--append-system-prompt-file', 'brief.md', '--name', 'release-check-x')
# The release check starts no phone link: its throwaway's spec asks for none, and the launch check
# requires that.


def stand_in(tmp_path, *, argv=None, resume=None, version='2.1.331', harness='claude', remote=False, bound=True,
             launched=True, opening=None):
    pin = tmp_path / 'runtime' / 'programs' / 'claude-2.1.331'
    session = uuid4()
    trusted = tmp_path / 'trusted'
    (trusted / scratch.BINDINGS).mkdir(parents=True, mode=0o700)
    if bound:
        (trusted / scratch.BINDINGS / session.hex).touch(mode=0o600)  # the seat's own registered binding
    if argv is None:
        argv = ([str(pin), *ADAPTER] if resume is not None
                else [str(pin), '--session-id', str(session), *ADAPTER])
    saved = SimpleNamespace(argv=argv, version=version, harness=harness, resume=resume, pane='%1', pid=1, start='1',
                            at='2031-01-01T00:00:00+00:00')
    spec = SimpleNamespace(remote_control=remote, role='worker', display='release-check-x')

    def launch(spec, pool, home, brief, resume_id, first):
        return Launch((str(pin), *ADAPTER, *(() if first is None else (first,))), {})  # as claude.py appends it

    seat = SimpleNamespace(
        name='release-check-x', spec=spec, pool=None, home=tmp_path / 'home', folder=tmp_path / 'seat',
        trusted=trusted, ship=SimpleNamespace(program_pins={forms.PROGRAM: SimpleNamespace(sha256=PIN_DIGEST, path=pin)},
                                              runtime=tmp_path / 'runtime', folder=tmp_path),
        harness=SimpleNamespace(name='claude', launch=launch), adapter_spec=lambda: spec,
        launched=lambda: saved if launched else None, planned_launch=(resume, opening))
    return seat, session


@pytest.fixture
def collector(monkeypatch):
    monkeypatch.setattr(collector_module, 'Door', lambda seat: None)
    monkeypatch.setattr(collector_module.Collector, 'require_launch', lambda self: None)
    return collector_module.Collector(None, None, forms.Artifact('2.1.331', PIN_DIGEST),
                                      forms.Artifact('2.1.333', 'b' * 64))


def cause_of(collector, seat, *, resumed=False, artifact=None):
    with pytest.raises(qualification.LaunchFailed) as failed:
        collector.started(seat, artifact or collector.baseline, resumed=resumed)
    assert str(failed.value) == qualification.LAUNCH_FAILED  # the reason every hold and report already reads
    return failed.value.cause


def test_a_fresh_start_passes_with_exactly_its_own_conversation_argument(tmp_path, collector):
    seat, session = stand_in(tmp_path)
    collector.started(seat, collector.baseline, resumed=False)
    assert collector.bound_session == str(session)
    assert collector.launch['watch'] == f'{tmp_path}/runtime/bin/qd inbox --wait'  # its brief's own, from setup


def test_a_resume_keeps_the_adapters_exact_arguments(tmp_path, collector):
    seat, _ = stand_in(tmp_path, resume='resumed-session')
    collector.started(seat, collector.baseline, resumed=True)
    assert collector.bound_session is None
    pin = str(seat.ship.program_pins[forms.PROGRAM].path)
    for argv in ([pin, '--session-id', str(uuid4()), *ADAPTER], [pin, *ADAPTER, '--extra'], [pin, *ADAPTER[:-1]]):
        changed, _ = stand_in(tmp_path / str(len(argv)) / 'x', argv=argv, resume='resumed-session')
        changed.ship.program_pins[forms.PROGRAM].path = Path(pin)
        assert cause_of(collector, changed, resumed=True) == qualification.CAUSE_ARGUMENTS


@pytest.mark.parametrize('change, cause', [
    (dict(launched=False), qualification.CAUSE_NO_RECORD),
    (dict(version='2.1.332'), qualification.CAUSE_VERSION),
    (dict(harness='codex'), qualification.CAUSE_HARNESS),
    (dict(remote=True), qualification.CAUSE_REMOTE_CONTROL),  # a phone link asked for: never the check's own
    (dict(remote=None), qualification.CAUSE_REMOTE_CONTROL),  # not proved off
    (dict(resume='unexpected-resume'), qualification.CAUSE_RESUME),
    (dict(argv=['/usr/bin/claude', *ADAPTER]), qualification.CAUSE_PROGRAM),
    (dict(bound=False), qualification.CAUSE_SCRATCH),
])
def test_each_failing_check_has_its_own_word(tmp_path, collector, change, cause):
    seat, _ = stand_in(tmp_path, **change)
    assert cause_of(collector, seat) == cause


def test_a_pin_other_than_the_baseline_names_the_pin(tmp_path, collector):
    seat, _ = stand_in(tmp_path)
    assert cause_of(collector, seat, artifact=forms.Artifact('2.1.331', 'f' * 64)) == qualification.CAUSE_PIN


@pytest.mark.parametrize('argv, cause', [
    (lambda pin, session: [pin, '--session-id', str(session), *ADAPTER, '--extra'], qualification.CAUSE_ARGUMENTS),
    (lambda pin, session: [pin, '--session-id', str(session), *ADAPTER[2:]], qualification.CAUSE_ARGUMENTS),
    (lambda pin, session: [pin, *ADAPTER[:2], '--session-id', str(session), *ADAPTER[2:]],
     qualification.CAUSE_SCRATCH),
])
def test_any_other_difference_beside_the_conversation_argument_still_fails(tmp_path, collector, argv, cause):
    seat, session = stand_in(tmp_path)
    seat.launched().argv[:] = argv(str(seat.ship.program_pins[forms.PROGRAM].path), session)
    assert cause_of(collector, seat) == cause


def test_a_fresh_launch_without_its_conversation_pair_fails_even_with_the_exact_adapter_argv(tmp_path, collector):
    """A fresh Claude launch always binds its new conversation: the bare adapter argv is not the seat's launch, and it
    would skip the joined-session check."""
    seat, _ = stand_in(tmp_path)
    seat.launched().argv[:] = [str(seat.ship.program_pins[forms.PROGRAM].path), *ADAPTER]
    assert cause_of(collector, seat) == qualification.CAUSE_SCRATCH
    assert collector.bound_session is None


def test_a_session_argument_in_another_spelling_is_not_the_bound_one(tmp_path, collector):
    seat, session = stand_in(tmp_path)
    seat.launched().argv[2] = session.hex  # the same UUID, not as the launch writes it
    assert cause_of(collector, seat) == qualification.CAUSE_SCRATCH


INDEX = 'qd > index of open messages (stand-in)'


def test_a_resume_that_carried_an_opening_passes_with_exactly_that_opening(tmp_path, collector):
    """2.1.346 attempt 1: the restart carried its open-message index, and a bare resume was expected."""
    pin = str(tmp_path / 'runtime' / 'programs' / 'claude-2.1.331')
    seat, _ = stand_in(tmp_path, argv=[pin, *ADAPTER, INDEX], resume='resumed-session', opening=INDEX)
    collector.started(seat, collector.baseline, resumed=True)
    assert collector.bound_session is None


@pytest.mark.parametrize('saved, planned', [
    (lambda pin: [pin, *ADAPTER], INDEX),                         # the planned opening is missing
    (lambda pin: [pin, *ADAPTER, INDEX + ' '], INDEX),            # an altered opening
    (lambda pin: [pin, *ADAPTER, 'another opening'], INDEX),      # another opening
    (lambda pin: [pin, *ADAPTER, INDEX], None),                   # an opening nothing planned
    (lambda pin: [pin, *ADAPTER, INDEX, '--extra'], INDEX),       # an extra flag after it
    (lambda pin: [pin, *ADAPTER, '--extra', INDEX], INDEX),       # an extra flag before it
    (lambda pin: [pin, *ADAPTER[:-1], 'other-name', INDEX], INDEX),  # another argument changed
    (lambda pin: [pin, INDEX, *ADAPTER], INDEX),                  # the opening out of place
])
def test_a_resume_with_any_other_opening_or_argument_fails(tmp_path, collector, saved, planned):
    pin = str(tmp_path / 'runtime' / 'programs' / 'claude-2.1.331')
    seat, _ = stand_in(tmp_path, argv=saved(pin), resume='resumed-session', opening=planned)
    assert cause_of(collector, seat, resumed=True) == qualification.CAUSE_ARGUMENTS


@pytest.mark.parametrize('planned', [None, ('another-session', None), ('resumed-session',), [None, None],
                                     ('resumed-session', 7)])
def test_a_launch_whose_own_plan_is_not_on_hand_fails(tmp_path, collector, planned):
    """The expected opening is the one the launch's plan handed the adapter, never inferred from the argv: no plan, a
    plan of another launch, or a malformed one fails, even with a bare argv."""
    seat, _ = stand_in(tmp_path, resume='resumed-session')
    seat.planned_launch = planned
    assert cause_of(collector, seat, resumed=True) == qualification.CAUSE_ARGUMENTS


def test_a_fresh_start_with_a_planned_opening_expects_it_after_its_conversation_pair(tmp_path, collector):
    seat, session = stand_in(tmp_path, opening=INDEX)
    pin = str(seat.ship.program_pins[forms.PROGRAM].path)
    seat.launched().argv[:] = [pin, '--session-id', str(session), *ADAPTER, INDEX]
    collector.started(seat, collector.baseline, resumed=False)
    assert collector.bound_session == str(session)
    bare, session = stand_in(tmp_path / 'bare', opening=INDEX)  # planned, but not in its argv
    own = str(bare.ship.program_pins[forms.PROGRAM].path)
    bare.launched().argv[:] = [own, '--session-id', str(session), *ADAPTER]
    assert cause_of(collector, bare) == qualification.CAUSE_ARGUMENTS


class Odd(OSError):
    pass


@pytest.mark.parametrize('error, name', [(ShipError(MARKER), 'ShipError'), (OSError(MARKER), 'OSError'),
                                         (Odd(MARKER), 'other')])
def test_a_start_that_raises_keeps_only_its_cause_and_a_listed_class(error, name):
    def up(*, resume):
        raise error

    baseline = SimpleNamespace(first_message=lambda: (None, []), up=up)
    with pytest.raises(qualification.LaunchFailed) as failed:
        qualification.PrivateSeat(baseline, None).start()
    stop = failed.value
    assert (str(stop), stop.cause, stop.error_class) == ('launch failed', 'start', name)
    assert stop.__cause__ is None and stop.__suppress_context__  # the exception itself is never carried on
    assert stop.detail() == f'launch check: start ({name})' and stop.detail() in qualification.LAUNCH_LABELS
    assert MARKER not in repr(stop.fields()) + stop.detail()


def test_only_the_closed_set_of_labels_is_rendered():
    assert 'launch check: arguments' in qualification.LAUNCH_LABELS
    assert 'launch check: start (TmuxError)' in qualification.LAUNCH_LABELS
    for line in ('launch check: arguments ', 'launch check: arguments (Secret)', 'launch check: start (ShipError',
                 'launch check: anything', f'launch check: start ({MARKER})', 'launch check: Arguments'):
        assert line not in qualification.LAUNCH_LABELS
    assert qualification.LaunchFailed('not a cause').cause == 'other'


def test_a_failed_start_keeps_the_pool_sign_in_as_a_word(monkeypatch):
    from quarterdeck import credential
    host = SimpleNamespace(baseline=SimpleNamespace(pool=SimpleNamespace(name='subscription')))
    monkeypatch.setattr(credential, 'pool_file', lambda pool: Path('/nonexistent/credentials'))
    for said, word in (('valid', 'valid'), ('renewable', 'renewable'), ('expired', 'expired'),
                       ('something new', 'unknown')):
        monkeypatch.setattr(credential, 'sign_in_status', lambda pool, source, now, said=said: said)
        assert collector_module.pool_sign_in(host) == word
    monkeypatch.setattr(credential, 'sign_in_status', lambda *a: (_ for _ in ()).throw(OSError(MARKER)))
    assert collector_module.pool_sign_in(host) == 'unreadable'
    collector = collector_module.Collector(host, None, None, None)
    collector.note_launch(qualification.LaunchFailed(qualification.CAUSE_START, ShipError(MARKER)))
    assert collector.launch_failure == dict(cause='start', error_class='ShipError', pool_sign_in='unreadable')
    collector.note_launch(qualification.Stop('baseline composer unproved'))  # only a failed start is noted
    assert collector.launch_failure['cause'] == 'start'

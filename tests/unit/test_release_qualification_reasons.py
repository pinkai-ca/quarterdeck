"""A held qualification names why, in fixed words, from the first specific failure; generated program and stand-ins.

Each stage of daily_live.invoke is made to fail where it runs, by the step itself, so the saved reason and the one
log line say where it stopped: never the failure's own text. The 19 December 09:00 shape, a stop after the root was
made and before the private home (home null, no case), is the copy stage here.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json
import shutil

import pytest

from quarterdeck import check, daily_live, pool_fence, release_qualification as qualification, servicectl
from quarterdeck import ship as shipmod
from quarterdeck.harness import opencode_cases, opencode_release as opencode
from quarterdeck.ship import ShipError
from quarterdeck.tmux import TmuxError
from tests.unit.test_release_qualification import (TODAY, TOMORROW, candidate, ordinary_storage, publisher,  # noqa: F401
                                                    qualify)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'ordinary_storage')
SENTINEL = 'generated-sentinel-text-never-kept'


def cases(name, *args):
    return name.encode()


@pytest.fixture
def logged(monkeypatch):
    rows = []
    monkeypatch.setattr(servicectl, 'append_log', lambda runtime, event, **fields: rows.append((event, fields)))
    return rows


def saved(candidate):
    return json.loads(candidate.state.read_text())


def held_at(candidate, logged, reason, stage, kind, *, home=None):
    """The state and the one log line of a run that stopped before any case."""
    state = saved(candidate)
    assert state['result'] == 'held' and state['reason'] == reason
    assert state['reserved'] is None and state['cases'] == {} and state['failures'] == 1
    assert state['teardown_pending'] is False
    assert len(logged) == 1 and logged[0][0] == 'qualification-home'
    line = dict(logged[0][1])
    shown = line.pop('home')
    assert line == dict(program='opencode', operator_home=False, stage=stage, failure=kind)
    if home is None:
        assert shown is None  # the 12-19 shape: no private home was made
    else:
        assert isinstance(shown, dict) and 'not private' not in shown.values()
    text = candidate.state.read_text() + json.dumps(logged)
    assert SENTINEL not in text
    assert not (candidate.state.parent / 'first-failure.json').exists()  # a setup stop never takes the case's record


def raising(error):
    def fail(*args, **kwargs):
        raise error
    return fail


# -- each setup stage, by the step that fails -------------------------------------------------------------------------

@pytest.mark.parametrize(('stage', 'reason', 'kind', 'patch'), [
    ('copy', 'stopped at copy', 'OSError', lambda m: m.setattr(shutil, 'copytree', raising(OSError(SENTINEL)))),
    ('setup', 'stopped at setup', 'ShipError',
     lambda m: m.setattr(pool_fence, 'creation', raising(ShipError(SENTINEL)))),
    ('pool-staging', 'stopped at pool staging', 'OSError',
     lambda m: m.setattr(pool_fence, 'stage_copy', raising(OSError(SENTINEL)))),
    ('fence', 'stopped at fence', 'ShipError', lambda m: m.setattr(shipmod, 'fence', raising(ShipError(SENTINEL)))),
    ('stable-bundle', 'stopped at stable bundle', 'ShipError',
     lambda m: m.setattr(shipmod, 'stage_program_pin', raising(ShipError(SENTINEL)))),
    ('private-roots', 'stopped at private roots', 'OSError',
     lambda m: m.setattr(daily_live, 'private_roots', raising(OSError(SENTINEL)))),
    ('server', 'stopped at private server', 'TmuxError',
     lambda m: m.setattr(daily_live, 'open_private', raising(TmuxError(SENTINEL)))),
])
def test_a_stop_before_any_case_names_its_stage(candidate, logged, monkeypatch, stage, reason, kind, patch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    patch(monkeypatch)
    assert qualify(candidate, TOMORROW, cases) == 'held'
    held_at(candidate, logged, reason, stage, kind, home=None if stage != 'server' else 'made')


def test_the_root_that_cannot_be_made_is_its_own_stage(candidate, logged):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    candidate.scratch.write_text('a file where the throwaway root must go')
    assert qualify(candidate, TOMORROW, cases) == 'held'
    held_at(candidate, logged, 'stopped at root', 'root', 'OSError')


def during_invoke(monkeypatch, lookup):
    """daily_live.invoke as it is, with check.check_pool answered by LOOKUP only while that real invoke runs: the
    adapter's own route check, before it, asks the genuine function."""
    real_invoke = daily_live.invoke

    def wrapped(*args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(check, 'check_pool', lookup)
            return real_invoke(*args, **kwargs)
    monkeypatch.setattr(daily_live, 'invoke', wrapped)


def test_no_compatible_pool_and_a_changed_pool_stay_distinct(candidate, logged, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    real = check.check_pool
    with monkeypatch.context() as scope:
        during_invoke(scope, lambda ship, adapter: (None, SENTINEL))
        assert qualify(candidate, TOMORROW, cases) == 'held'
    state = saved(candidate)
    assert state['reason'] == 'no compatible pool' and state['teardown_pending'] is False
    assert logged[-1][1]['stage'] == 'no-pool' and logged[-1][1]['failure'] is None
    calls = []

    def changed(ship, adapter):
        """The first lookup in invoke finds the genuine pool; the recheck of the copied declaration finds none."""
        found = real(ship, adapter)
        calls.append(adapter)
        return found if len(calls) == 1 else (None, found[1])
    during_invoke(monkeypatch, changed)
    assert qualify(candidate, TOMORROW + timedelta(days=1), cases) == 'held'
    assert saved(candidate)['reason'] == 'check pool changed'
    assert logged[-1][1]['stage'] == 'pool-changed' and logged[-1][1]['failure'] == 'ShipError'


def test_framework_installation_and_the_candidate_are_their_own_stages(candidate, logged, monkeypatch, tmp_path):
    monkeypatch.setattr(daily_live, 'installed_qd', raising(ShipError(SENTINEL)))
    run = daily_live.invoke(candidate.origin, 'opencode', tmp_path / 'a', None, exercise=lambda *a: None,
                            artifact=candidate.pin)
    assert (run.stopped, run.stopped_class, run.home, run.exit_code) == ('framework', 'ShipError', None, None)
    assert run.output.startswith('check did not finish: ')  # CheckRun's output is as it was
    told = []
    run = daily_live.invoke(candidate.origin, 'opencode', tmp_path / 'b', '/synthetic/qd', exercise=lambda *a: None,
                            artifact=replace(candidate.pin, sha256='e' * 64), stopped_at=lambda *pair: told.append(pair))
    assert (run.stopped, run.stopped_class) == ('candidate', 'ShipError') and told == [('candidate', 'ShipError')]


def test_a_home_that_is_not_private_is_named(candidate, logged, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    monkeypatch.setattr(daily_live, 'server_verdict', lambda *args: 'not private')
    assert qualify(candidate, TOMORROW, cases) == 'held'
    state = saved(candidate)
    assert state['reason'] == 'private home not in place' and state['cases'] == {}
    assert logged[-1][1]['stage'] == 'home' and logged[-1][1]['home']['server'] == 'not private'


# -- the exercise: its driver, its preparation, its cases -------------------------------------------------------------

def fixed(candidate, day):
    release = opencode.declared_release(candidate.origin, candidate.pin.sha256)
    return qualification.qualify_fixed(candidate.origin, candidate.scratch, release, 'fixed', now=day,
                                       qd='/synthetic/qd')


def fixed_state(candidate):
    release = opencode.declared_release(candidate.origin, candidate.pin.sha256)
    with qualification._campaign(candidate.origin.runtime, release, qualification._fixed_key(release),
                                 fixed=True) as folder:
        return json.loads((folder.path / 'state.json').read_text()), folder.path


@pytest.mark.parametrize(('where', 'reason'), [('entry', 'driver failed before first case'),
                                               ('exit', 'driver failed after cases')])
def test_a_driver_that_fails_outside_any_case_is_named(candidate, logged, monkeypatch, where, reason):
    @contextmanager
    def driver(*args):
        if where == 'entry':
            raise ValueError(SENTINEL)
        yield None, cases
        raise ValueError(SENTINEL)
    monkeypatch.setattr(opencode_cases, 'driver', driver)
    assert fixed(candidate, TODAY) == 'deferred'
    assert fixed(candidate, TOMORROW) == 'held'
    state, folder = fixed_state(candidate)
    assert state['reason'] == reason and state['reserved'] is None
    assert logged[-1][1]['stage'] == 'exercise' and logged[-1][1]['failure'] == 'other'
    assert SENTINEL not in json.dumps(state) + json.dumps(logged)
    assert not (folder / 'first-failure.json').exists()


def test_a_preparation_failure_and_a_case_failure_keep_their_own_words(candidate, logged):
    def prepare(name, *args):
        if name == 'startup-record':
            raise qualification.Held(SENTINEL)

    assert qualify(candidate, TODAY, cases, prepare=prepare) == 'deferred'
    assert qualify(candidate, TOMORROW, cases, prepare=prepare) == 'held'
    assert saved(candidate)['reason'] == 'case preparation failed'

    def measure(name, *args):
        if name == 'quiet':
            raise qualification.StartupOversized()
        return name.encode()
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'held'
    state = saved(candidate)
    assert state['reason'] == 'baseline record oversized' and state['reserved'] == 'quiet'  # not the last one's
    assert logged[-1][1]['stage'] == 'exercise'


# -- teardown, mixed failures and the cut -----------------------------------------------------------------------------

def test_an_early_stop_keeps_its_reason_through_a_retained_teardown(candidate, logged, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    monkeypatch.setattr(shutil, 'copytree', raising(OSError(SENTINEL)))
    monkeypatch.setattr(daily_live, '_release', lambda *args, **kwargs: 'generated retained throwaway')
    assert qualify(candidate, TOMORROW, cases) == 'held'
    state = saved(candidate)
    assert state['reason'] == 'stopped at copy' and state['teardown_pending'] is True


def test_a_case_failure_keeps_its_reason_through_a_retained_teardown(candidate, logged, monkeypatch):
    def measure(name, *args):
        if name == 'launch':
            raise RuntimeError(SENTINEL)
        return name.encode()
    assert qualify(candidate, TODAY, measure) == 'deferred'
    monkeypatch.setattr(daily_live, '_release', lambda *args, **kwargs: 'generated retained throwaway')
    assert qualify(candidate, TOMORROW, measure) == 'held'
    state = saved(candidate)
    assert state['reason'] == 'case outcome unknown' and state['teardown_pending'] is True
    assert state['reserved'] == 'launch'


def test_a_retained_throwaway_alone_is_named(candidate, logged, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    monkeypatch.setattr(daily_live, '_release', lambda *args, **kwargs: 'generated retained throwaway')
    assert qualify(candidate, TOMORROW, cases) == 'held'  # every case passed, but its throwaway stayed
    state = saved(candidate)
    assert state['reason'] == 'throwaway retained' and state['teardown_pending'] is True


def test_a_cut_after_the_teardown_still_names_the_stop(candidate, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    monkeypatch.setattr(shutil, 'copytree', raising(OSError(SENTINEL)))
    monkeypatch.setattr(qualification, '_log_home', raising(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        qualify(candidate, TOMORROW, cases)
    state = saved(candidate)
    assert state['result'] == 'held' and state['reason'] == 'stopped at copy' and state['teardown_pending'] is False


def test_a_new_attempt_starts_without_the_last_ones_reason_and_can_pass(candidate, logged, monkeypatch):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    with monkeypatch.context() as patch:
        patch.setattr(shutil, 'copytree', raising(OSError(SENTINEL)))
        assert qualify(candidate, TOMORROW, cases) == 'held'
    assert saved(candidate)['reason'] == 'stopped at copy'
    seen = []

    def measure(name, *args):
        seen.append(saved(candidate)['reason'])
        return name.encode()
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'passed'
    state = saved(candidate)
    assert state['result'] == 'passed' and state['reason'] is None and state['failures'] == 0
    assert set(seen) == {None}  # the claim cleared it before the first case


def test_an_attempt_cut_short_holds_with_what_it_left_open(candidate):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    state = saved(candidate)
    candidate.state.write_text(json.dumps(dict(state, result='attempting', teardown_pending=True, reason=None)))
    assert qualify(candidate, TOMORROW, cases) == 'held'
    assert saved(candidate)['reason'] == 'teardown unconfirmed'


# -- the whitelist ----------------------------------------------------------------------------------------------------

def test_every_stage_has_a_whitelisted_reason():
    assert set(qualification.STAGE_REASONS) == set(daily_live.STAGES)
    assert set(qualification.STAGE_REASONS.values()) <= qualification.REASONS
    assert {'case outcome unknown', 'baseline record oversized'} <= qualification.REASONS
    assert daily_live.failure_class(TmuxError()) == 'TmuxError'
    assert daily_live.failure_class(qualification.Held('x')) == 'ShipError'
    assert daily_live.failure_class(FileNotFoundError()) == 'OSError'
    assert daily_live.failure_class(KeyboardInterrupt()) == 'other'


def test_older_states_read_as_before_and_a_reason_outside_the_set_is_refused(candidate):
    assert qualify(candidate, TODAY, cases) == 'deferred'
    state = qualification.State(**saved(candidate))
    names = list(opencode.CASES)
    for reason in (None, 'case outcome unknown', 'baseline record oversized', *sorted(qualification.REASONS)):
        assert qualification._checked_state(replace(state, reason=reason), candidate.release, names, None, None)
    for reason in ('', SENTINEL, 'check did not finish: generated', 'Stopped at copy', 7, [], {}, ['stopped at copy'],
                   {'reason': 'stopped at copy'}):
        with pytest.raises(qualification.Held, match='different evidence'):
            qualification._checked_state(replace(state, reason=reason), candidate.release, names, None, None)

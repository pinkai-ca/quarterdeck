"""Generated: a Claude Code release check's one reviewed retry of a first attempt held at its private preparation, on
fakes: no program, pool, server, network or live run.

The first attempt claims, and then its private transport fails to start before any ticket, as 2.1.347's did when the
service could not give its private server a scope: 'private transport failed' at stage 'private preparation', no
numbered file, unmeasured usage, the socket, the empty shapes reading and the private home's unobserved verdicts. Only
that exact shape is retried, once, by the first officer, on the captain's one-line review; it has no third attempt.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_qualification_usage as meter
from quarterdeck.harness.claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

from .test_claude_qualification import DIRECT, Transport, run, staged_world, witnesses
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import (MEND, RUNNING, RetryTransport, first_unchanged, retry, review)

SOCKET = '/synthetic/runtime/qd-pt-synthetic/s'
REQUIRED = ('started.json', 'result.json', 'socket.json', qualification.RECORD_SHAPES, PRIVATE_HOME)


class PreparationFails(Transport):
    """The first attempt as 2.1.347's went: the collector names its socket, then its private server is refused a
    scope; the shapes reading and the home verdicts are saved as the collector saves them, and nothing is measured."""

    @contextmanager
    def open(self, candidate, executable):
        self.opened += 1
        write(self.world, 'socket.json', {'contract': forms.CONTRACT, 'socket': SOCKET})
        write(self.world, qualification.RECORD_SHAPES, shapes.diagnostics())
        write(self.world, PRIVATE_HOME, {'contract': forms.CONTRACT,
                                         'home': dict.fromkeys(HOME_STAGES, 'not observed')})
        raise RuntimeError('synthetic: tmux server needs a separate scope')
        yield self  # never reached


def write(world, name, data):
    path = world.folder / name
    if path.exists():
        path.chmod(0o600)
    path.write_bytes(data if isinstance(data, bytes) else forms.canonical(data))
    path.chmod(0o400)


def evidence(world):
    return {name: (world.folder / name).read_bytes() for name in sorted(os.listdir(world.folder))
            if (world.folder / name).is_file()}


def reviewed_again(world):
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}


@pytest.fixture
def world(tmp_path, officer):  # noqa: F811
    world = staged_world(tmp_path / 'origin')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'una': SimpleNamespace(role=retry_caller.ROLE)}
    first = run(world, PreparationFails(world), prior={})
    assert (first.state, first.stage, first.admission) == ('held', 'private preparation', None)
    assert first.details == qualification._preparation_details()
    qualification.report_hold(world.origin, world.candidate.sha256, first)  # the notices, as the service posts them
    assert set(REQUIRED) <= set(os.listdir(world.folder))
    assert not any(name[:2].isdigit() for name in os.listdir(world.folder)), 'no ticket'
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
    world.officer = officer
    return world


def test_the_saved_shape_is_read_exactly_and_nothing_is_written(world):
    before = {name: (raw, os.lstat(world.folder / name).st_mtime_ns) for name, raw in evidence(world).items()}
    first, claim, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert shape == 'preparation' and claim['candidate']['sha256'] == world.candidate.sha256
    assert first == dict(started=sha256(world.first['started.json']).hexdigest(),
                         result=sha256(world.first['result.json']).hexdigest())
    assert json.loads(world.first['result.json'])['usage'] == meter.unmeasured()
    after = {name: (raw, os.lstat(world.folder / name).st_mtime_ns) for name, raw in evidence(world).items()}
    assert after == before


def test_the_exact_shape_is_retried_once_by_the_first_officer_in_its_own_folder(world):
    transport = RetryTransport(world)
    result = retry(world, review(world), transport)
    assert result.state != 'claimed'
    assert (transport.opened, transport.closed) == (1, 1)
    assert world.officer == [world.origin.name], 'the first officer was asked, once'
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry'] == dict(attempt=2, review=claim['retry']['review'], mend=MEND, running=RUNNING, first=dict(
        started=sha256(world.first['started.json']).hexdigest(), result=sha256(world.first['result.json']).hexdigest()))
    # Once claimed, its own folder stands beside the first attempt's files, and the first still reads exactly.
    assert qualification._retriable_first(world.origin.runtime, world.candidate.sha256)[2] == 'preparation'
    with pytest.raises(qualification.RetryRefused, match='spent') as refused:
        retry(world, review(world), RetryTransport(world))
    assert refused.value.spent


def test_it_has_no_third_attempt(world):
    retry(world, review(world), RetryTransport(world))
    with pytest.raises(qualification.RetryRefused) as refused:
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)
    assert str(refused.value) == qualification.PREPARATION_NO_THIRD
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), RetryTransport(world), attempt=3)
    assert str(refused.value) == qualification.PREPARATION_NO_THIRD and not refused.value.spent
    assert not forms.location(world.origin.runtime, world.candidate.sha256, 3).exists()


@pytest.mark.parametrize('caller', [retry_caller.Caller(None, 'an operator shell'),
                                    retry_caller.Caller('worker', 'another seat')], ids=['shell', 'other-seat'])
def test_only_the_first_officer_takes_it(world, monkeypatch, caller):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: caller if caller.seat is None else (_ for _ in ()).throw(
        qualification.ShipError('worker is a worker seat')))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), transport)
    assert str(refused.value).startswith(qualification.PREPARATION_CALLER) and not refused.value.spent
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER).exists()


def _result(world, **change):
    data = {**json.loads(world.first['result.json']), **change}
    write(world, 'result.json', data)


def _details(world, details):
    _result(world, details=list(details))


NEAR = {
    **{f'missing-{name}': (lambda world, name=name: (world.folder / name).unlink(), qualification.FIRST_NOT_RETRIABLE)
       for name in REQUIRED[2:]},
    'extra-file': (lambda world: write(world, 'notes.json', {}), qualification.FIRST_NOT_RETRIABLE),
    'leftover-scratch': (lambda world: (world.folder / 'witness-synthetic').mkdir(), qualification.FIRST_NOT_RETRIABLE),
    'a-ticket': (lambda world: write(world, '00.json', {}), qualification.FIRST_NOT_RETRIABLE),
    'socket-a-symlink': (lambda world: ((world.folder / 'socket.json').unlink(),
                                        (world.folder / 'socket.json').symlink_to(world.folder / 'result.json')),
                         qualification.FIRST_NOT_RETRIABLE),
    'retry-folder-a-file': (lambda world: write(world, forms.RETRY_FOLDER, b''), qualification.FIRST_NOT_RETRIABLE),
    'other-detail': (lambda world: _details(world, ('witness held', *qualification._preparation_details()[1:])),
                     qualification.FIRST_NOT_RETRIABLE),
    'prior-evidence': (lambda world: _details(world, qualification._preparation_details()[:-1]),
                       qualification.FIRST_NOT_RETRIABLE),
    'extra-detail': (lambda world: _details(world, (*qualification._preparation_details(), 'more')),
                     qualification.FIRST_NOT_RETRIABLE),
    'other-stage': (lambda world: _result(world, stage='preflight'), qualification.FIRST_NOT_RETRIABLE),
    'admitted': (lambda world: _result(world, admission='a' * 64), qualification.FIRST_NOT_RETRIABLE),
    'not-held': (lambda world: _result(world, state='claimed'), qualification.FIRST_NOT_RETRIABLE),
    'measured-usage': (lambda world: _result(world, usage={**meter.unmeasured(), 'spend_unmeasured': 0}),
                       None),
    'no-usage': (lambda world: write(world, 'result.json', {
        key: value for key, value in json.loads(world.first['result.json']).items() if key != 'usage'}),
        qualification.FIRST_NOT_RETRIABLE),
    'non-canonical-result': (lambda world: write(world, 'result.json', world.first['result.json'] + b' '),
                             qualification.FIRST_NOT_RETRIABLE),
    'float-contract': (lambda world: _result(world, contract=float(forms.CONTRACT)), qualification.FIRST_NOT_RETRIABLE),
    'digest-substitution': (lambda world: write(world, 'started.json', {
        **json.loads(world.first['started.json']),
        'candidate': {**json.loads(world.first['started.json'])['candidate'], 'sha256': 'e' * 64}}),
        qualification.FIRST_NOT_RETRIABLE),
    'non-canonical-started': (lambda world: write(world, 'started.json', world.first['started.json'] + b' '),
                              qualification.FIRST_NOT_RETRIABLE),
    'started-extra-key': (lambda world: write(world, 'started.json', {**json.loads(world.first['started.json']),
                                                                       'retry': {}}),
                          qualification.FIRST_NOT_RETRIABLE),
    'socket-extra-key': (lambda world: write(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': SOCKET,
                                                                    'other': 1}), qualification.FIRST_NOT_RETRIABLE),
    'socket-empty': (lambda world: write(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': ''}),
                     qualification.FIRST_NOT_RETRIABLE),
    'shapes-read-something': (lambda world: write(world, qualification.RECORD_SHAPES, {
        **shapes.diagnostics(), 'baseline_ready_proved': True}), qualification.FIRST_NOT_RETRIABLE),
    'home-private': (lambda world: write(world, PRIVATE_HOME, {
        'contract': forms.CONTRACT, 'home': {**dict.fromkeys(HOME_STAGES, 'not observed'), 'server': 'private'}}),
        qualification.FIRST_NOT_RETRIABLE),
    'unreadable-shapes': (lambda world: write(world, qualification.RECORD_SHAPES, b'{'), None),
    'unreadable-socket': (lambda world: write(world, 'socket.json', b'not json'),
                          'the first attempt cannot be read whole'),
}


@pytest.mark.parametrize('change', sorted(NEAR))
def test_anything_short_of_the_exact_shape_is_refused_before_any_claim(world, change):
    act, words = NEAR[change]
    act(world)
    reviewed_again(world)  # a review of the changed files, so only the shape refuses
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), transport)
    if words is not None:
        assert str(refused.value) == words
    else:  # refused by its exact bytes or by its read, before any claim either way
        assert str(refused.value) in (qualification.FIRST_NOT_RETRIABLE, 'the first attempt cannot be read whole')
    assert not refused.value.spent and transport.opened == 0
    assert not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()
    assert world.officer == [], 'no shape, no caller asked'


def test_a_review_of_other_files_takes_nothing(world):
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        retry(world, review(world, result='f' * 64))
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def test_a_change_under_the_lock_claims_nothing(world, monkeypatch):
    real = qualification.private_declaration

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        write(world, 'notes.json', {})  # after every check outside the lock, before the lock is taken
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), transport)
    assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE and not refused.value.spent
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()


def test_the_two_earlier_shapes_never_read_as_this_one(tmp_path):
    from .test_claude_qualification_retry import FailingStart

    world = staged_world(tmp_path / 'origin')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    run(world, FailingStart(world), prior=prior)
    with pytest.raises(qualification.RetryRefused) as refused:
        qualification._preparation_attempt(world.origin.runtime, world.candidate.sha256)
    assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE
    assert qualification._retriable_first(world.origin.runtime, world.candidate.sha256)[2] == 'baseline'


def test_the_claim_is_this_ships_exact_entry(world):
    first, claim, _ = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert world.first['started.json'] == forms.canonical(claim)
    entry = qualification._entry(world.origin, world.candidate, forms.Artifact(
        qualification.releases._active_version(world.origin.program_pins[forms.PROGRAM]),
        world.origin.program_pins[forms.PROGRAM].sha256))
    assert sha256(forms.canonical(entry)).hexdigest() == first['started']


def _rename(world):
    world.origin.name = 'another-ship'


@pytest.mark.parametrize('when', ['before', 'under-lock', 'at-claim'])
def test_a_claim_that_is_not_this_ships_entry_claims_nothing(world, monkeypatch, when):
    if when == 'before':
        _rename(world)  # the same files, the same review: only the entry this ship would write differs
    elif when == 'under-lock':
        real = qualification.private_declaration

        def declared(*args, **kwargs):
            found = real(*args, **kwargs)
            _rename(world)  # after every check outside the lock
            return found
        monkeypatch.setattr(qualification, 'private_declaration', declared)
    else:
        real = qualification._blocked

        def blocked(sweep, clock):
            _rename(world)  # after the artifacts are verified again and the sweep is read
            return real(sweep, clock)
        monkeypatch.setattr(qualification, '_blocked', blocked)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), transport)
    assert str(refused.value) == qualification.ENTRY_DIFFERS and not refused.value.spent
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()
    assert first_unchanged(world)

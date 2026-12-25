"""Generated: the one reviewed retry of Claude Code 2.1.358's release check, whose first attempt ran its whole plan
and held at evidence with exactly seven cases as missing observation and no other line, on fakes: no program, pool,
server, network or live run; every file, digest and reading is synthetic, and a synthetic digest stands in for the
release's own (EVIDENCE_358_DIGEST).

Its entry is its own: it reads 2.1.358's seven lines alone, with no background-stop or search line, never the 2.1.351
shape's or 2.1.353's eight, and neither of those entries reads them; its review line names its own digest, the
baseline and the seven cases, so 2.1.352's or 2.1.353's line in the same words never approves it; the same first
officer, no-remains check, lock and claim checks hold; a spent retry is refused; no third attempt.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_reviewed_publication as publication

from .test_claude_qualification import DIRECT, EVIDENCE_STATE, room_ledger, staged_world, witnesses
from .test_claude_qualification_evidence_retry import (BOOT, SOCKET, TICKS, _in, claimed, details, executable,
                                                       files, first_unchanged, owner_standin, process, rewrite,
                                                       write_first)
from .test_claude_qualification_pool_choice import declare
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import MEND, RetryTransport, retry, review

SEVEN = ('root-turn', 'queue-settlement', 'busy-watch', 'bash-timed', 'child', 'own-watch', 'bash-restart')
EIGHT_353 = ('root-turn', 'queue-settlement', 'busy-watch', 'bash-timed', 'background-stop', 'child', 'own-watch',
             'bash-restart')  # 2.1.353's lines: the seven and background-stop
OTHER_351 = 'd' * 64  # the 2.1.351 entry's digest in these worlds: never this candidate's


def missing(names=SEVEN):
    return [qualification.case_line(name, 'missing observation') for name in names]


@pytest.fixture
def world(tmp_path, officer, monkeypatch):  # noqa: F811
    world = staged_world(tmp_path / 'origin')
    declare(world, 'secondary', 'primary')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'una': SimpleNamespace(role=retry_caller.ROLE)}
    monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', world.candidate.sha256)
    monkeypatch.setattr(qualification, 'EVIDENCE_DIGEST', OTHER_351)
    monkeypatch.setattr(qualification, '_unix_sockets', lambda: set())
    (tmp_path / 'proc').mkdir()
    (tmp_path / 'proc' / 'stat').write_text(f'cpu  1 2 3\nbtime {BOOT}\nprocesses 9\n')
    monkeypatch.setattr(qualification, 'PROC', str(tmp_path / 'proc'))
    monkeypatch.setattr(qualification, '_clock_ticks', lambda: TICKS)
    monkeypatch.setattr(qualification, '_owner', owner_standin)
    room_ledger(world.origin.runtime, {'secondary': 0.2, 'primary': 0.2})
    write_first(world, missing())
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
    world.officer = officer
    return world


def baseline(world):
    return world.origin.program_pins[forms.PROGRAM].sha256


def line(world, *, inventory=None, started=None, result=None, mend=MEND, digest=None, base=None, cases=None):
    return qualification.EVIDENCE_358_REVIEW.format(
        cases=cases or ' '.join(SEVEN), digest=digest or world.candidate.sha256, baseline=base or baseline(world),
        started=started or sha256(world.first['started.json']).hexdigest(),
        result=result or sha256(world.first['result.json']).hexdigest(), files=inventory or files(world),
        mend=mend, contract=forms.CONTRACT)


def approve(world, **change):
    return review(world, body=line(world, **change) + '\n')


def take(world, message=None, transport=None, **options):
    return retry(world, message or approve(world), transport or RetryTransport(world), **options)


def _result(world, **change):
    rewrite(world, 'result.json', {**json.loads(world.first['result.json']), **change})


# ---- the exact shape, and its one retry ---------------------------------------------------------------------------

def test_the_real_digest_and_cases_are_the_held_release_s():
    assert qualification.EVIDENCE_358_DIGEST == 'b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5'
    assert qualification.EVIDENCE_358_CASES == SEVEN
    order = [case.name for case in forms.CASES]
    assert sorted(SEVEN, key=order.index) == list(SEVEN), 'contract order'
    assert 'background-stop' not in SEVEN
    assert len({qualification.EVIDENCE_DIGEST, qualification.EVIDENCE_352_DIGEST, qualification.EVIDENCE_353_DIGEST,
                qualification.EVIDENCE_358_DIGEST}) == 4, 'four entries, each its own release'
    assert qualification.EVIDENCE_353_CASES == EIGHT_353, '2.1.353 unchanged'


def test_the_saved_shape_is_read_exactly_and_nothing_is_written(world):
    before = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    first, claim, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert shape == 'evidence' and claim['candidate']['sha256'] == world.candidate.sha256
    assert first == dict(started=sha256(world.first['started.json']).hexdigest(),
                         result=sha256(world.first['result.json']).hexdigest())
    after = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    assert after == before


def test_the_exact_shape_is_retried_once_by_the_first_officer(world):
    message = approve(world)
    transport = RetryTransport(world)
    result = take(world, message, transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    assert world.officer == [world.origin.name]
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry']['attempt'] == 2 and claim['retry']['review'] == message
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        take(world, approve(world), RetryTransport(world))
    assert again.value.spent


def test_a_reviewed_publication_reads_the_same_line(world):
    take(world)
    approval, own = publication._approved_on(world.origin, world.candidate.sha256, 2)
    assert approval(MEND) == line(world) and own is False
    assert f' baseline {baseline(world)} ' in line(world) and ' '.join(SEVEN) in line(world)
    assert 'background-stop' not in line(world)


def test_it_has_no_third_attempt(world):
    with pytest.raises(qualification.RetryRefused, match=qualification.EVIDENCE_NO_THIRD):
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)
    take(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, approve(world), RetryTransport(world), attempt=3)
    assert str(refused.value) == qualification.EVIDENCE_NO_THIRD and not refused.value.spent
    assert not forms.location(world.origin.runtime, world.candidate.sha256, 3).exists()


def test_the_service_never_takes_it(world):
    qualification.run_pending(world.origin, clock=lambda: world.now)
    assert not claimed(world) and first_unchanged(world)


@pytest.mark.parametrize('caller', [retry_caller.Caller(None, 'an operator shell'),
                                    retry_caller.Caller('worker', 'another seat')], ids=['shell', 'other-seat'])
def test_only_the_first_officer_takes_it(world, monkeypatch, caller):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: caller if caller.seat is None else (_ for _ in ()).throw(
        qualification.ShipError('worker is a worker seat')))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value).startswith(qualification.EVIDENCE_CALLER) and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_the_preflight_names_the_baseline_and_holds_on_remains(world, tmp_path):
    said = qualification.evidence_preflight(world.origin.runtime, world.candidate.sha256)
    assert said == (f'no remains of the first attempt found; digest {world.candidate.sha256} '
                    f'baseline {baseline(world)} '
                    f"started {sha256(world.first['started.json']).hexdigest()} "
                    f"result {sha256(world.first['result.json']).hexdigest()} files {files(world)}")
    assert not claimed(world)
    process(tmp_path / 'proc', 7, start=_in(world), exe=executable(world, 'candidate'))
    assert qualification.evidence_preflight(world.origin.runtime, world.candidate.sha256) == (
        f'held: {qualification.EVIDENCE_REMAINS}')


@pytest.mark.parametrize('act', ['witness-folder', 'socket-bound'])
def test_any_remains_of_the_first_attempt_hold_it(world, monkeypatch, act):
    message = approve(world)
    if act == 'witness-folder':
        (world.folder / 'witness-synthetic').mkdir()
    else:
        monkeypatch.setattr(qualification, '_unix_sockets', lambda: {SOCKET})
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, message, transport)
    assert str(refused.value) == qualification.EVIDENCE_REMAINS and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


# ---- each release reads its own lines alone -----------------------------------------------------------------------

def _swapped():
    lines = missing()
    lines[0], lines[1] = lines[1], lines[0]
    return lines


LINES = {
    'six-lines': lambda: missing(SEVEN[:-1]),
    'one-short-at-the-head': lambda: missing(SEVEN[1:]),
    'one-different-line': lambda: missing(('root-turn', 'working-queue', *SEVEN[2:])),
    'an-eighth-line': lambda: missing(('root-turn', 'working-queue', *SEVEN[1:])),
    'the-2.1.353-eight-lines': lambda: missing(EIGHT_353),
    'out-of-order': _swapped,
    'repeated-line': lambda: [*missing(), missing()[-1]],
    'one-other-reason': lambda: [*missing(SEVEN[:-1]), qualification.case_line(
        'bash-restart', 'native evidence differs from the contract')],
    'a-remote-hold-beside': lambda: [*missing(), qualification.case_line(
        'remote-cleanup', qualification.REMOTE_CONTRADICTORY, (('cleanup', 'prefix changed'),))],
    'an-advisory-line-beside': lambda: [*missing(), 'remote-cleanup: advisory: failed (expected: '
                                        f"{forms.BY_NAME['remote-cleanup'].form})"],
    'a-stop-word-first': lambda: ['witness held', *missing()],
    'the-2.1.351-lines': lambda: details(),
    'empty': lambda: [],
}


@pytest.mark.parametrize('change', sorted(LINES))
def test_anything_but_the_seven_lines_is_refused(world, change):
    message = approve(world)
    _result(world, details=LINES[change]())
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, message, transport)
    assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE
    assert not refused.value.spent and transport.opened == 0 and not claimed(world) and world.officer == []


def test_the_2_1_351_entry_never_reads_these_lines(world, monkeypatch):
    """The same folder under the 2.1.351 digest, or under any other release's: not this shape."""
    for digest in (world.candidate.sha256, 'e' * 64):
        monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', 'f' * 64)
        monkeypatch.setattr(qualification, 'EVIDENCE_DIGEST', digest)
        with pytest.raises(qualification.RetryRefused) as refused:
            qualification._evidence_attempt(world.origin.runtime, world.candidate.sha256)
        assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE
    assert not claimed(world)


def test_the_2_1_351_entry_is_unchanged_beside_it(world, monkeypatch):
    """2.1.351's own lines under its own digest still read as its shape, and its review line is the 2.1.351 one."""
    _result(world, details=details())
    world.first['result.json'] = (world.folder / 'result.json').read_bytes()
    monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', 'f' * 64)
    monkeypatch.setattr(qualification, 'EVIDENCE_DIGEST', world.candidate.sha256)
    first, claim, inventory, _ = qualification._evidence_attempt(world.origin.runtime, world.candidate.sha256)
    approval = qualification.evidence_approval(world.candidate.sha256, first, inventory, claim)
    assert approval(MEND) == qualification.EVIDENCE_REVIEW.format(
        digest=world.candidate.sha256, started=first['started'], result=first['result'], files=inventory,
        mend=MEND, contract=forms.CONTRACT)


# ---- the review binds this candidate, baseline, first attempt, cases and inventory --------------------------------

REVIEWS = {
    'other-inventory': dict(inventory='f' * 64),
    'other-started': dict(started='f' * 64),
    'other-result': dict(result='f' * 64),
    'other-digest': dict(digest='e' * 64),
    'other-baseline': dict(base='e' * 64),
    'six-cases': dict(cases=' '.join(SEVEN[:-1])),
    'the-2.1.353-eight-cases': dict(cases=' '.join(EIGHT_353)),
}


@pytest.mark.parametrize('change', sorted(REVIEWS))
def test_a_review_of_anything_else_takes_nothing(world, change):
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, approve(world, **REVIEWS[change]), transport)
    assert transport.opened == 0 and not claimed(world)


def test_the_2_1_351_line_never_approves_this_shape(world):
    other = qualification.EVIDENCE_REVIEW.format(
        digest=world.candidate.sha256, started=sha256(world.first['started.json']).hexdigest(),
        result=sha256(world.first['result.json']).hexdigest(), files=files(world), mend=MEND, contract=forms.CONTRACT)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, review(world, body=other + '\n'))
    assert not claimed(world)


def test_an_approval_without_the_no_remains_finding_takes_nothing(world):
    silent = line(world).replace(', no remains of the first attempt found', '')
    assert silent != line(world)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, review(world, body=silent + '\n'))
    assert not claimed(world)


def test_a_changed_entry_takes_nothing(world, monkeypatch):
    monkeypatch.setattr(world.origin, 'name', world.origin.name + '-other')
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.ENTRY_DIFFERS and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_a_change_under_the_lock_claims_nothing(world, monkeypatch):
    real = qualification.private_declaration

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        rewrite(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': SOCKET + 'x'})
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.EVIDENCE_CHANGED and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


# ---- 2.1.352's and 2.1.353's lines, in the same words, are other releases' ----------------------------------------

@pytest.mark.parametrize('release', ['EVIDENCE_352_DIGEST', 'EVIDENCE_353_DIGEST'])
def test_another_release_s_line_never_approves_this_shape(world, release):
    """The same words under 2.1.352's or 2.1.353's digest name another release: not this retry's line."""
    other = line(world, digest=getattr(qualification, release))
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, review(world, body=other + '\n'))
    assert not claimed(world)


def test_the_2_1_353_entry_never_reads_these_lines(world, monkeypatch):
    """The same seven lines under 2.1.353's digest: not its eight-line shape, so not retriable there."""
    monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', 'f' * 64)
    monkeypatch.setattr(qualification, 'EVIDENCE_353_DIGEST', world.candidate.sha256)
    with pytest.raises(qualification.RetryRefused) as refused:
        qualification._evidence_attempt(world.origin.runtime, world.candidate.sha256)
    assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE
    assert not claimed(world)


def test_a_spent_retry_is_refused_and_writes_nothing_more(world):
    take(world)
    retry_folder = world.folder / forms.RETRY_FOLDER
    before = {path.name: path.read_bytes() for path in retry_folder.iterdir()}
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        take(world, approve(world), transport)
    assert again.value.spent and transport.opened == 0
    assert {path.name: path.read_bytes() for path in retry_folder.iterdir()} == before

"""Generated: the one reviewed retry of a Claude Code release check whose baseline held at a spent subscription, on
fakes: no program, pool, server, network or live run; every file, digest and reading is synthetic.

The first attempt ran on the first declared subscription while its weekly window was spent, as the origin's ledger
read it before and after: its baseline started, its one input was submitted and answered nothing, and it held at
'baseline input' before any candidate stage. That shape, for the one release WALLED_DIGEST names (a synthetic digest
stands in for it here), has one reviewed retry by the first officer, on the captain's line naming both files, the
folder's whole inventory and the subscription. The wall is proved from the ledger, recorded in the retry's claim and
read there by a reviewed publication after the readings expire. No third attempt and no other release.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from quarterdeck import retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_release as release
from quarterdeck.harness import claude_reviewed_publication as publication
from quarterdeck.harness.claude_admission import FIELDS
from quarterdeck.harness.claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

from .test_claude_qualification import DIRECT, EVIDENCE_STATE, room_ledger, staged_world, witnesses
from .test_claude_qualification_pool_choice import declare, record
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import MEND, RUNNING, RetryTransport, retry, review

SOCKET = '/synthetic/runtime/qd-pt-synthetic/s'


def stamp(moment):
    return moment.astimezone(timezone.utc).isoformat()


def nanoseconds(moment):
    return int(moment.timestamp() * 1e9)


def write_first(world):
    """The first attempt's folder as the held 2.1.348 attempt's has it, by shape: every file synthetic."""
    runtime, digest = world.origin.runtime, world.candidate.sha256
    pin = world.origin.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(release._active_version(pin), pin.sha256)
    tickets, receipts, _ = qualification._planned(qualification.WALLED_STEPS, digest, baseline.sha256)
    root = dict.fromkeys(FIELDS, 0)
    root.update(prompts=1, records=1)  # the one baseline input, its record, and no answer
    usage = dict(spend_unmeasured=1, root=root, child=dict.fromkeys(FIELDS, 0))
    assert forms.valid_usage(usage)
    details = [qualification.WALLED_DETAIL,
               *(qualification.case_line(case.name, 'missing observation') for case in forms.CASES)]
    files = {
        'started.json': forms.canonical(qualification._entry(world.origin, world.candidate, baseline)),
        **tickets, **receipts,
        'socket.json': forms.canonical({'contract': forms.CONTRACT, 'socket': SOCKET}),
        qualification.RECORD_SHAPES: forms.canonical(shapes.diagnostics()),
        PRIVATE_HOME: forms.canonical({'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'private')}),
        'result.json': forms.canonical(dict(contract=forms.CONTRACT, state='held', stage=forms.Step.BASELINE_INPUT.value,
                                            details=details, admission=None, usage=usage)),
    }
    with release._directory(runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent) as folder:
                for name, raw in files.items():
                    qualification._publish(folder, name, raw)
    for name in files:
        moment = world.began if name != 'result.json' else world.ended
        os.utime(world.folder / name, ns=(nanoseconds(moment),) * 2)
    held = qualification.saved_result(runtime, digest)
    assert (held.state, held.stage, held.admission) == ('held', forms.Step.BASELINE_INPUT, None)
    qualification.report_hold(world.origin, digest, held)  # the notices, as the service posts them


@pytest.fixture
def world(tmp_path, officer, monkeypatch):  # noqa: F811
    world = staged_world(tmp_path / 'origin')
    declare(world, 'secondary', 'primary')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'una': SimpleNamespace(role=retry_caller.ROLE)}
    monkeypatch.setattr(qualification, 'WALLED_DIGEST', world.candidate.sha256)
    now = datetime.now(timezone.utc)
    world.resets = now + timedelta(hours=6)
    world.began = now - timedelta(hours=3)  # far enough that the current reading can never stand for the later one
    world.ended = world.began + timedelta(seconds=31)
    world.before = world.began - timedelta(minutes=4)
    world.after = world.ended + timedelta(minutes=1)
    for at in (world.before, world.after, None):  # the secondary spent before, after and now; the primary has room
        room_ledger(world.origin.runtime, {'secondary': 1.0, 'primary': 0.23}, at=at, resets=world.resets)
    write_first(world)
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
    world.officer = officer
    return world


def files(world):
    return qualification.inventory(world.folder, skip=forms.RETRY_FOLDER)


def line(world, *, pool='secondary', inventory=None, started=None, result=None, mend=MEND):
    return qualification.WALLED_REVIEW.format(
        digest=world.candidate.sha256, started=started or sha256(world.first['started.json']).hexdigest(),
        result=result or sha256(world.first['result.json']).hexdigest(), files=inventory or files(world), pool=pool,
        mend=mend, contract=forms.CONTRACT)


def approve(world, **change):
    return review(world, body=line(world, **change) + '\n')


def take(world, message=None, transport=None):
    return retry(world, message or approve(world), transport or RetryTransport(world))


def claimed(world):
    return (world.folder / forms.RETRY_FOLDER / 'started.json').exists()


def wall(world):
    return dict(files=files(world), pool='secondary', window='7d', before=stamp(world.before),
                after=stamp(world.after))


def samples(world, sql, *params):
    with sqlite3.connect(world.origin.runtime / 'ledger.sqlite') as db:
        db.execute(sql, params)


def first_unchanged(world):
    return all((world.folder / name).read_bytes() == raw for name, raw in world.first.items())


# ---- the exact shape ----------------------------------------------------------------------------------------------

def test_the_saved_shape_is_read_exactly_and_nothing_is_written(world):
    before = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    first, claim, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert shape == 'walled' and claim['candidate']['sha256'] == world.candidate.sha256
    assert first == dict(started=sha256(world.first['started.json']).hexdigest(),
                         result=sha256(world.first['result.json']).hexdigest())
    after = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    assert after == before


def test_the_exact_shape_is_retried_once_by_the_first_officer_on_a_subscription_with_room(world):
    message = approve(world)
    transport = RetryTransport(world)
    result = retry(world, message, transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    assert world.officer == [world.origin.name], 'the first officer was asked, once'
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry'] == dict(attempt=2, review=message, mend=MEND, running=RUNNING, wall=wall(world), first=dict(
        started=sha256(world.first['started.json']).hexdigest(), result=sha256(world.first['result.json']).hexdigest()))
    assert record(world.folder / forms.RETRY_FOLDER) == {
        'contract': forms.CONTRACT, 'pool': 'primary', 'considered': [['secondary', 'spent'], ['primary', 'room']]}
    # The strict claim schema reads it: the admission resolves through it.
    assert forms.resolve(world.origin.runtime, world.candidate.sha256, result.admission) is not None
    with pytest.raises(qualification.RetryRefused, match='spent') as refused:
        take(world, message)
    assert refused.value.spent


def test_a_reviewed_publication_reads_the_recorded_wall_after_the_readings_expire(world):
    message = approve(world)
    take(world, message)
    samples(world, 'DELETE FROM usage_samples')  # the ledger's day has passed: the readings are gone
    (world.origin.runtime / 'ledger.sqlite').unlink()
    approval, own = publication._approved_on(world.origin, world.candidate.sha256, 2)
    assert approval(MEND) == line(world) and own is False
    first, _, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert qualification.retry_approval(world.origin, world.candidate.sha256, first, shape)(MEND) == line(world)


def test_the_recorded_wall_is_strict_and_only_a_retry_carries_one():
    links = dict(attempt=2, review='ord-20300101-0000-captain-abcd', mend='1' * 40, running='2' * 40,
                 first=dict(started='a' * 64, result='b' * 64))
    good = dict(files='c' * 64, pool='secondary', window='7d', before='2031-03-02T10:00:00+00:00',
                after='2031-03-02T10:06:00+00:00')
    assert forms._retry(links, 2) and forms._retry({**links, 'wall': good}, 2)
    for bad in ({**good, 'files': 'x'}, {**good, 'extra': 'y'}, {k: v for k, v in good.items() if k != 'pool'},
                {**good, 'pool': ''}, {**good, 'window': 7}, {**good, 'before': 'x' * 65}, 'wall'):
        assert not forms._retry({**links, 'wall': bad}, 2)
    third = {**links, 'attempt': 3, 'second': dict(started='d' * 64, result='e' * 64)}
    assert forms._retry(third, 3) and not forms._retry({**third, 'wall': good}, 3)


def test_another_shapes_retry_that_records_a_wall_is_refused_for_publication(world):
    first = dict(started='a' * 64, result='b' * 64)
    take(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        qualification.retry_approval(world.origin, world.candidate.sha256, first, 'baseline')
    assert str(refused.value) == qualification.WALL_UNRECORDED


def test_it_has_no_third_attempt(world):
    with pytest.raises(qualification.RetryRefused, match=qualification.WALLED_NO_THIRD):
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)
    take(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, approve(world), RetryTransport(world), attempt=3)
    assert str(refused.value) == qualification.WALLED_NO_THIRD and not refused.value.spent
    assert not forms.location(world.origin.runtime, world.candidate.sha256, 3).exists()


def test_the_service_never_takes_it(world):
    qualification.run_pending(world.origin, clock=lambda: world.now)
    assert not claimed(world) and first_unchanged(world)


def test_another_release_in_the_same_shape_is_refused(world, monkeypatch):
    monkeypatch.setattr(qualification, 'WALLED_DIGEST', 'e' * 64)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.WALLED_OTHER_DIGEST and not refused.value.spent
    assert transport.opened == 0 and not claimed(world) and world.officer == []
    with pytest.raises(qualification.RetryRefused, match=qualification.WALLED_NO_THIRD):
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)


@pytest.mark.parametrize('caller', [retry_caller.Caller(None, 'an operator shell'),
                                    retry_caller.Caller('worker', 'another seat')], ids=['shell', 'other-seat'])
def test_only_the_first_officer_takes_it(world, monkeypatch, caller):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: caller if caller.seat is None else (_ for _ in ()).throw(
        qualification.ShipError('worker is a worker seat')))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value).startswith(qualification.WALLED_CALLER) and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


# ---- near misses: each refused before any claim -------------------------------------------------------------------

def rewrite(world, name, data):
    path = world.folder / name
    if path.exists():
        path.chmod(0o600)
    path.write_bytes(data if isinstance(data, bytes) else forms.canonical(data))
    path.chmod(0o400)
    os.utime(path, ns=(nanoseconds(world.began),) * 2)


def _result(world, **change):
    rewrite(world, 'result.json', {**json.loads(world.first['result.json']), **change})


def _usage(world, part, **counts):
    usage = json.loads(world.first['result.json'])['usage']
    usage[part] = {**usage[part], **counts}
    _result(world, usage=usage)


SHAPES = {
    'started-not-canonical': lambda w: rewrite(w, 'started.json', w.first['started.json'] + b' '),
    'started-other-digest': lambda w: rewrite(w, 'started.json', {
        **json.loads(w.first['started.json']),
        'candidate': {**json.loads(w.first['started.json'])['candidate'], 'sha256': 'e' * 64}}),
    'result-not-canonical': lambda w: rewrite(w, 'result.json', w.first['result.json'] + b' '),
    'other-stage': lambda w: _result(w, stage=forms.Step.BASELINE_START.value),
    'other-detail': lambda w: _result(w, details=['witness held']),
    'admitted': lambda w: _result(w, admission='a' * 64),
    'answered': lambda w: _usage(w, 'root', turns=1, answered_prompts=1),
    'child-answered': lambda w: _usage(w, 'child', prompts=1, records=1, turns=1, answered_prompts=1),
    'no-usage': lambda w: rewrite(w, 'result.json', {key: value for key, value in json.loads(
        w.first['result.json']).items() if key != 'usage'}),
    'ticket-changed': lambda w: rewrite(w, '01.json', {**json.loads((w.folder / '01.json').read_bytes()),
                                                       'baseline_inputs': 2}),
    'receipt-uncertain': lambda w: rewrite(w, qualification.input_receipt_name(1), {
        **json.loads((w.folder / qualification.input_receipt_name(1)).read_bytes()),
        'input': qualification.INPUT_UNCERTAIN}),
    'receipt-missing': lambda w: (w.folder / qualification.input_receipt_name(1)).unlink(),
    'candidate-ticket': lambda w: rewrite(w, '02.json', {}),
    'socket-missing': lambda w: (w.folder / 'socket.json').unlink(),
    'extra-file': lambda w: rewrite(w, 'notes.json', {}),
    'retry-folder-a-file': lambda w: rewrite(w, forms.RETRY_FOLDER, b''),
    'socket-a-symlink': lambda w: ((w.folder / 'socket.json').unlink(),
                                   (w.folder / 'socket.json').symlink_to(w.folder / 'result.json')),
}


@pytest.mark.parametrize('change', sorted(SHAPES))
def test_anything_short_of_the_exact_files_and_receipts_is_refused(world, change):
    message = approve(world)  # a review of the folder as it was; the shape refuses before any review is read
    SHAPES[change](world)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, message, transport)
    assert str(refused.value) in (qualification.FIRST_NOT_RETRIABLE, 'the first attempt cannot be read whole')
    assert not refused.value.spent and transport.opened == 0 and not claimed(world)
    assert world.officer == [], 'no shape, no caller asked'


REVIEWS = {
    'other-pool': dict(pool='primary'),
    'other-inventory': dict(inventory='f' * 64),
    'other-started': dict(started='f' * 64),
    'other-result': dict(result='f' * 64),
}


@pytest.mark.parametrize('change', sorted(REVIEWS))
def test_a_review_of_anything_else_takes_nothing(world, change):
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, approve(world, **REVIEWS[change]), transport)
    assert transport.opened == 0 and not claimed(world)


def test_any_other_file_of_the_folder_is_bound_by_the_reviewed_inventory(world):
    """Beside the two hashed files, every other file (tickets, receipts, notices) is bound by the inventory the review
    names: a review of the folder as it was approves nothing once one of them changes."""
    message = approve(world)
    notice = world.folder / 'hold-desk.json'
    assert notice.exists()
    rewrite(world, 'hold-desk.json', notice.read_bytes() + b' ')
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, message)
    assert not claimed(world)


def _between(world, used=1.0, resets=None):
    samples(world, 'INSERT INTO usage_samples VALUES (?,?,?,?,?,?,?)', 'secondary', '7d',
            stamp(world.began + timedelta(seconds=10)), used, stamp(resets or world.resets), None, None)


WALLS = {
    'no-reading-before': lambda w: samples(w, 'DELETE FROM usage_samples WHERE read_at=?', stamp(w.before)),
    'no-reading-after': lambda w: samples(w, 'DELETE FROM usage_samples WHERE read_at=?', stamp(w.after)),
    'not-spent-before': lambda w: samples(w, 'UPDATE usage_samples SET used=0.99 WHERE read_at=? AND pool=?',
                                          stamp(w.before), 'secondary'),
    'no-measure-after': lambda w: samples(w, 'UPDATE usage_samples SET used=NULL WHERE read_at=? AND pool=?',
                                          stamp(w.after), 'secondary'),
    'grouped-only': lambda w: samples(w, "UPDATE usage_samples SET group_name='fable' WHERE pool=?", 'secondary'),
    'resets-differ': lambda w: samples(w, 'UPDATE usage_samples SET resets_at=? WHERE read_at=? AND pool=?',
                                       stamp(w.resets + timedelta(hours=2)), stamp(w.after), 'secondary'),
    'reset-before-the-later-reading': lambda w: samples(w, 'UPDATE usage_samples SET resets_at=? WHERE pool=?',
                                                        stamp(w.ended), 'secondary'),
    'readings-too-far-apart': lambda w: samples(w, 'UPDATE usage_samples SET read_at=? WHERE read_at=? AND pool=?',
                                                stamp(w.began - timedelta(hours=2)), stamp(w.before), 'secondary'),
    'room-between': lambda w: _between(w, used=0.5),
    'reset-between': lambda w: _between(w, resets=w.resets - timedelta(days=7)),
    'claim-before-the-reading': lambda w: os.utime(w.folder / 'started.json',
                                                   ns=(nanoseconds(w.before - timedelta(minutes=1)),) * 2),
    'result-after-the-reading': lambda w: os.utime(w.folder / 'result.json',
                                                   ns=(nanoseconds(w.after + timedelta(minutes=1)),) * 2),
    'no-ledger': lambda w: (w.origin.runtime / 'ledger.sqlite').unlink(),
    'declaration-reordered': lambda w: declare(w, 'primary', 'secondary'),
}


@pytest.mark.parametrize('change', sorted(WALLS))
def test_a_wall_the_ledger_does_not_prove_takes_nothing(world, change):
    WALLS[change](world)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.WALL_UNPROVED and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_with_no_subscription_there_is_no_wall_to_prove(world):
    world.origin.pools = {}
    with pytest.raises(qualification.RetryRefused) as refused:
        qualification._wall(world.origin, None, {})
    assert str(refused.value) == qualification.WALL_POOL


@pytest.mark.parametrize('form', ['spent', 'unknown'])
def test_no_room_now_claims_nothing(world, form):
    if form == 'spent':
        room_ledger(world.origin.runtime, {'secondary': 1.0, 'primary': 1.0}, resets=world.resets)
    else:
        room_ledger(world.origin.runtime, {'secondary': 1.0}, resets=world.resets)
        room_ledger(world.origin.runtime, {'primary': 0.2}, at=datetime.now(timezone.utc) - timedelta(hours=2))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == (qualification.ALL_SPENT if form == 'spent' else qualification.ALLOWANCE_UNKNOWN)
    assert not refused.value.spent and transport.opened == 0 and not claimed(world)


# ---- decided again under the lock ---------------------------------------------------------------------------------

def _under_lock(monkeypatch, change):
    real = qualification.private_declaration

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        change()  # after every check outside the lock, before the lock is taken
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)


@pytest.mark.parametrize(('change', 'words'), [
    ('file-identity', qualification.WALLED_CHANGED),
    ('file-bytes', 'the first attempt changed since its review'),
    ('wall-reading', qualification.WALL_CHANGED),
    ('room', qualification.ALL_SPENT),
])
def test_a_change_under_the_lock_claims_nothing(world, monkeypatch, change, words):
    acts = {
        'file-identity': lambda: os.utime(world.folder / 'socket.json',
                                          ns=(nanoseconds(world.began + timedelta(seconds=5)),) * 2),
        'file-bytes': lambda: rewrite(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': SOCKET + 'x'}),
        'wall-reading': lambda: samples(world, 'DELETE FROM usage_samples WHERE read_at=?', stamp(world.before)),
        'room': lambda: room_ledger(world.origin.runtime, {'secondary': 1.0, 'primary': 1.0}, resets=world.resets),
    }
    _under_lock(monkeypatch, acts[change])
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == words and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)

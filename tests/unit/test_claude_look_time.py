"""The discovery clock belongs to the durable daily reservation, across process cuts and rediscoveries."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from quarterdeck.harness import claude_release as releases
from quarterdeck.ship import ProgramPin


START = datetime(2030, 1, 2, 23, 59, 58, 123456, tzinfo=UTC)
DAY = timedelta(days=1)


class Source:
    def __init__(self, runtime):
        self.runtime = runtime
        self.folder = runtime / 'program-releases' / 'claude'
        self.state = self.folder / 'state.json'
        self.now = START - DAY
        self.calls = []
        self.outcome = 'staged'
        programs = runtime / 'programs'
        programs.mkdir(mode=0o700)
        active = programs / 'claude-1.0.0'
        active.write_bytes(b'baseline')
        active.chmod(0o500)
        self.pin = ProgramPin('claude', active, sha256(b'baseline').hexdigest())
        self.a = self.offer('2.0.0', b'one')
        self.b = self.offer('3.0.0', b'two')
        self.next = self.a

    def offer(self, version, data):
        candidate = releases.Candidate(version, 'linux-x64', sha256(data).hexdigest(), len(data), 'a' * 64)
        path = self.runtime / 'programs' / candidate.directory / 'claude'
        path.parent.mkdir()
        path.write_bytes(data)
        path.chmod(0o500)
        path.parent.chmod(0o500)
        return candidate

    def discover(self, folder, programs, pin, previous):
        claim = releases._read_state(folder)
        assert claim.result == 'attempting' and claim.binding is None
        assert claim.look['day'] == claim.used_date
        assert self.read() is None
        self.calls.append(claim.look)
        if self.outcome == 'held':
            raise releases.Held(releases.Reason.HTTP)
        candidate = self.next
        return replace(previous, failures=0, result=self.outcome, error=None,
                       version=candidate.version, pending=candidate.receipt())

    def poll(self, *, clock=None):
        with releases._directory(self.runtime) as root, releases._state_folder(root, create=True) as folder:
            with releases.release_discovery.poll_lock(folder.path / 'poll.lock', releases._owned_file) as held:
                assert held
                return releases._poll(root, folder, self.pin, clock or (lambda: self.now), route=releases.DAILY_ROUTE)

    def read(self):
        return releases.daily_look(self.runtime, self.pin)

    def saved(self):
        return json.loads(self.state.read_bytes())

    def advance(self, candidate, result):
        self.now += DAY
        self.next, self.outcome = candidate, result
        self.poll()


@pytest.fixture
def source(tmp_path, monkeypatch):
    source = Source(tmp_path)
    monkeypatch.setattr(releases, '_platform', lambda: 'linux-x64')
    monkeypatch.setattr(releases, '_discover', source.discover)
    source.poll()
    assert source.saved()['result'] == 'deferred' and source.saved()['look'] is None
    assert not source.calls and source.read() is None
    source.now = START
    return source


def test_exact_utc_reservation_before_fetch_even_if_completion_crosses_midnight(source):
    local = START.astimezone(timezone(timedelta(hours=5)))
    times = iter([local, local, START + timedelta(seconds=5)])
    source.poll(clock=lambda: next(times))
    look = source.read()
    assert look.at == look.current_at == START
    assert look.day == '2030-01-02' and look.candidate == source.a
    assert look.batch == look.current_batch and look.route == 'claude-daily'
    assert source.calls == [dict(program='claude', day=look.day, route=look.route,
                                 batch=look.batch, at=START.isoformat())]
    assert source.saved()['look'] == source.calls[0]
    saved = source.state.read_bytes()
    source.poll()
    source.now += timedelta(seconds=5)
    source.poll()
    assert source.state.read_bytes() == saved and source.read() == look
    assert len(source.calls) == 1


def test_rollover_before_fetch_holds_without_a_second_reservation(source):
    times = iter([START, START + timedelta(seconds=5)])
    source.poll(clock=lambda: next(times))
    assert source.saved()['error'] == releases.Reason.INTERRUPTED
    source.poll()
    assert not source.calls and source.read() is None


def test_repeated_entry_and_readback_neither_claim_again_nor_create_downstream_work(source, monkeypatch):
    states = []
    write = releases._write_state

    def record(folder, row):
        if isinstance(row, releases.State):
            states.append(row.result)
        write(folder, row)

    monkeypatch.setattr(releases, '_write_state', record)
    source.poll()
    first = source.read()
    source.poll()
    releases.poll(source.runtime, source.pin, clock=lambda: source.now)
    assert source.read() == first and len(source.calls) == 1
    assert states == ['attempting', 'staged']
    assert {path.name for path in source.runtime.iterdir()} == {'programs', 'program-releases'}
    assert {path.name for path in source.folder.iterdir()} == {'poll.lock', 'state.json', 'waiting.json'}


def test_unchanged_requires_the_reserved_receipt(source):
    source.poll()
    source.advance(source.b, 'unchanged')
    assert source.read() is None and source.saved()['error'] == releases.Reason.MANIFEST
    assert source.saved()['pending'] == source.a.receipt()
    source.poll()
    assert len(source.calls) == 2


def test_first_sight_survives_repeat_hold_and_an_intervening_release(source):
    source.poll()
    first = source.read()
    source.advance(source.a, 'unchanged')
    second = source.read()
    assert second.at == first.at and second.batch == first.batch
    assert second.current_at == START + DAY and second.current_batch != first.batch
    source.advance(source.a, 'held')
    assert source.read() is None and source.saved()['pending'] == source.a.receipt()
    source.advance(source.b, 'staged')
    assert source.read().candidate == source.b and source.read().at == START + 3 * DAY
    source.advance(source.a, 'duplicate')
    assert source.read().at == START and source.read().batch == first.batch
    assert source.read().current_at == START + 4 * DAY
    assert len({claim['batch'] for claim in source.calls}) == len(source.calls) == 5


@pytest.mark.parametrize('legacy', ['undated', 'deferred', 'current'])
def test_never_promote_an_earlier_legacy_sight_to_daily(source, legacy):
    if legacy == 'current':
        releases.poll(source.runtime, source.pin, clock=lambda: source.now)
        assert source.calls[0]['route'] == 'legacy'
    else:
        old = dict(result='staged', version=source.a.version, pending=source.a.receipt())
        if legacy == 'undated':
            old['used_date'] = START.date().isoformat()
        source.state.write_text(json.dumps(old))
        source.poll()
        assert not source.calls
    assert releases.staged_candidate(source.runtime) == source.a
    assert source.read() is None
    source.advance(source.b, 'staged')
    assert source.read().candidate == source.b
    source.advance(source.a, 'duplicate')
    assert source.read() is None
    assert releases.staged_candidate(source.runtime) == source.a


@pytest.mark.parametrize('cut', ['claim', 'success', 'archive'])
@pytest.mark.parametrize('after', [False, True])
def test_cut_on_each_side_of_replace(source, monkeypatch, cut, after):
    if cut == 'archive':
        source.poll()
        source.now += DAY
        source.outcome = 'duplicate'
    write = releases._write_state

    def interrupt(folder, record):
        if cut == 'archive':
            target = isinstance(record, releases._First)
        else:
            result = 'attempting' if cut == 'claim' else 'staged'
            target = isinstance(record, releases.State) and record.result == result
        if not target or after:
            write(folder, record)
        if target:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(releases, '_write_state', interrupt)
        with pytest.raises(KeyboardInterrupt):
            source.poll()
    if cut == 'archive':
        assert source.read().at == START and len(source.calls) == 1
    source.poll()
    if (cut == 'claim' and after) or (cut == 'success' and not after):
        assert source.read() is None and source.saved()['error'] == releases.Reason.INTERRUPTED
        assert len(source.calls) == (0 if cut == 'claim' else 1)
    else:
        assert source.read().at == START and source.read().batch == source.calls[0]['batch']
        assert len(source.calls) == (2 if cut == 'archive' else 1)
    before = list(source.calls)
    source.poll()
    assert source.calls == before


@pytest.mark.parametrize('change', [
    {'used_date': '2030-01-01'}, {'result': 'duplicate'}, {'result': 'deferred'},
    {'error': releases.Reason.STORAGE}, {'version': '3.0.0'}, {'binding': None}, {'look': None},
    {'look': {'route': 'legacy'}}, {'look': {'at': '2030-01-02T18:00:00+00:00'}},
    {'look': {'at': '2030-01-02T23:59:58.123456'}}, {'look': {'batch': 'a' * 32}},
    {'pending': {'manifest_sha256': 'b' * 64}}, {'pending': {'size': 5}}, {'pending': {'path': 'elsewhere'}},
])
def test_incomplete_or_mismatched_current_receipt_cannot_supply_a_look(source, change):
    source.poll()
    state = source.saved()
    for key, value in change.items():
        state[key] = state[key] | value if isinstance(value, dict) else value
    source.state.write_text(json.dumps(state))
    assert source.read() is None


def test_same_digest_cannot_swap_manifest_version_or_baseline(source):
    source.poll()
    source.advance(replace(source.a, manifest_sha256='c' * 64), 'duplicate')
    assert source.read() is None
    source.advance(source.offer('2.1.0', b'one'), 'staged')
    assert source.read() is None
    original = source.pin
    source.pin = replace(original, admission_sha256='e' * 64)
    source.advance(source.a, 'duplicate')
    assert source.read() is None
    source.pin = original
    assert source.read() is None
    source.advance(source.a, 'duplicate')
    assert source.read().at == START


@pytest.mark.parametrize('damage', ['missing', 'timestamp', 'receipt'])
def test_damaged_first_sight_cannot_restart_the_clock(source, damage):
    source.poll()
    source.advance(source.a, 'duplicate')
    path = source.folder / f'first-{source.a.sha256}.json'
    saved = json.loads(path.read_bytes())
    if damage == 'missing':
        path.unlink()
    else:
        if damage == 'timestamp':
            saved['look']['at'] = '2030-01-02T19:00:00+00:00'
        else:
            saved['binding'] = 'b' * 64
        path.write_text(json.dumps(saved))
    assert source.read() is None


@pytest.mark.parametrize('side', ['candidate', 'baseline'])
def test_readback_requires_both_executables(source, side):
    source.poll()
    assert source.read() is not None
    path = source.runtime / 'programs' / source.a.directory / 'claude' if side == 'candidate' else source.pin.path
    path.chmod(0o700)
    path.write_bytes(b'x' * path.stat().st_size)
    path.chmod(0o500)
    assert source.read() is None
    assert len(source.calls) == 1

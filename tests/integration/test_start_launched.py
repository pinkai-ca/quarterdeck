"""launched() reads a launch only as its start decided it (Seat._start_decided): a real start of the fake program on
the drydock and a private tmux server, then made-up attempt files. Nothing of another seat is read."""
from __future__ import annotations

import json
import shutil
import time

import pytest

from quarterdeck import seat as seatmod, ship as shipmod, start_attempt as sa, trusted_files
from quarterdeck.seat import LaunchUnreadable

from .waiting import wait_for


@pytest.fixture
def seat(drydock, tmux):
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    return seat


def again(seat):
    return seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), seat.tmux)


def test_a_launch_its_go_names_is_read_as_ever(seat):
    launched = again(seat).launched()
    assert launched is not None and launched.pid == sa.latest(seat.trusted).decision()['pid']


def test_an_undecided_start_holds_the_seat(seat):
    sa.begin(seat.trusted, 'worker-1', server=None, copy=None, command=b'[]')  # a newer start, not yet decided
    with pytest.raises(LaunchUnreadable, match='worker-1: its start is recorded but not yet given its go; nothing is typed into it'):
        again(seat).launched()
    with pytest.raises(LaunchUnreadable):
        again(seat).pane()


def test_an_update_in_place_by_qd_reads_as_the_same_launch(seat):
    path = seat.trusted / trusted_files.LAUNCH
    data = json.loads(path.read_text())
    data['notice'] = 'synthetic: an opening notice, written by qd in place'
    path.write_text(json.dumps(data))
    assert again(seat).launched() is not None


@pytest.mark.parametrize('how', ['replaced', 'missing'])
def test_a_go_whose_launch_is_not_on_file_holds_the_seat(seat, how):
    path = seat.trusted / trusted_files.LAUNCH
    if how == 'replaced':
        data = json.loads(path.read_text())
        data['at'] = '2001-01-01T00:00:00+00:00'  # another start's launch: another identity
        path.write_text(json.dumps(data))
        words = 'not the one on file'
    else:
        path.unlink()
        words = 'missing without its retirement'
    with pytest.raises(LaunchUnreadable, match=words):
        again(seat).launched()


def test_a_launch_retired_by_proof_is_not_a_mismatch(seat):
    seat.down()  # marks its attempt retired, then removes the record
    assert sa.latest(seat.trusted).retired() is not None
    assert again(seat).launched() is None


def test_a_cut_between_the_retired_mark_and_the_removal_reads_the_record_as_it_stands(seat):
    newest = sa.latest(seat.trusted)
    newest.mark_retired(sa.launch_digest(seat.trusted), sa.launch_identity(seat.trusted))  # the removal never came
    assert again(seat).launched() is not None


def test_a_cancelled_gates_record_is_held_and_another_record_is_not(seat):
    launched = again(seat).launched()
    cut = sa.begin(seat.trusted, 'worker-1', server=None, copy=None, command=b'[]')
    cut.mark_opened(launched.pane, launched.pid, launched.start)  # as if this record were the cut start's gate
    cut.decide(sa.CANCEL)
    with pytest.raises(LaunchUnreadable, match='worker-1: its undecided start was cancelled; it never started'):
        again(seat).launched()
    other = sa.begin(seat.trusted, 'worker-1', server=None, copy=None, command=b'[]')
    other.mark_opened('%999', 1, '1')
    other.decide(sa.CANCEL)
    assert again(seat).launched() is not None, 'a cancelled start whose gate is not this record: read as ever'


def test_a_damaged_decision_holds_the_seat(seat):
    newest = sa.latest(seat.trusted)
    (newest.path / sa.DECISION).unlink()
    (newest.path / sa.DECISION).write_text('{broken')
    with pytest.raises(LaunchUnreadable, match='worker-1 held: the record of an earlier start of it cannot be read; nothing more is started'):
        again(seat).launched()


def test_a_launch_with_no_attempt_is_an_old_one_read_as_today(seat):
    shutil.rmtree(sa.folder(seat.trusted))
    assert again(seat).launched() is not None


def test_the_launch_record_keeps_its_present_form(seat):
    data = json.loads((seat.trusted / trusted_files.LAUNCH).read_text())
    assert set(data) <= set(seatmod._LAUNCH_FIELDS), 'no new field: old code reads it as today'


def test_the_cost_of_the_check(seat, monkeypatch, capsys, record_property):
    """Ruling 4: its cost per call and per status pass, measured and printed; not a bound."""
    from quarterdeck import watch
    reader = again(seat)
    reader.launched()
    rounds = 2000
    started = time.perf_counter()
    for _ in range(rounds):
        reader._read_launched()
    plain = (time.perf_counter() - started) / rounds
    started = time.perf_counter()
    for _ in range(rounds):
        reader.launched()
    gated = (time.perf_counter() - started) / rounds
    calls = []
    real = seatmod.Seat._start_decided
    monkeypatch.setattr(seatmod.Seat, '_start_decided', lambda self, result: (calls.append(1), real(self, result))[1])
    started = time.perf_counter()
    watch.status_reading(seat.ship, seat.tmux)
    elapsed = time.perf_counter() - started
    with capsys.disabled():
        print(f'\n[cost] launched(): {plain * 1e6:.0f} us read, {gated * 1e6:.0f} us with the check '
              f'({(gated - plain) * 1e6:.0f} us more); one status pass: {len(calls)} checks, '
              f'{len(calls) * (gated - plain) * 1e3:.2f} ms of {elapsed * 1e3:.0f} ms')
    record_property('launched_cost_us', dict(read=round(plain * 1e6), gated=round(gated * 1e6),
                                             checks_per_status_pass=len(calls), status_pass_ms=round(elapsed * 1e3)))
    assert gated - plain < 0.002, 'a few small reads, no scan'


def test_the_cost_report_when_named(seat, monkeypatch, request):
    """Runs only when named exactly, and then fails on purpose with ruling 4's measurements in its message, since a
    test run keeps only a failing test's output. Skipped in every other run."""
    from quarterdeck import watch
    if not any(request.node.name in str(arg) for arg in request.config.args):
        pytest.skip('a cost report: runs only when named exactly')
    reader = again(seat)
    reader.launched()
    rounds = 5000
    started = time.perf_counter()
    for _ in range(rounds):
        reader._read_launched()
    plain = (time.perf_counter() - started) / rounds
    started = time.perf_counter()
    for _ in range(rounds):
        reader.launched()
    gated = (time.perf_counter() - started) / rounds
    calls = []
    real = seatmod.Seat._start_decided
    monkeypatch.setattr(seatmod.Seat, '_start_decided', lambda self, result: (calls.append(1), real(self, result))[1])
    passes = 5
    started = time.perf_counter()
    for _ in range(passes):
        watch.status_reading(seat.ship, seat.tmux)
    elapsed = (time.perf_counter() - started) / passes
    pytest.fail(f'COST REPORT (on purpose): launched() {plain * 1e6:.1f} us read alone, {gated * 1e6:.1f} us with the '
                f'check, {(gated - plain) * 1e6:.1f} us more per call; one status pass on this ship '
                f'({len(seat.ship.seats)} seats): {len(calls) // passes} checks, '
                f'{len(calls) // passes * (gated - plain) * 1e3:.3f} ms of {elapsed * 1e3:.1f} ms')


def test_the_undecided_moment_report_when_named(drydock, tmux, monkeypatch, request):
    """Runs only when named exactly, and then fails on purpose with its measurements: how long an ordinary start is
    undecided (from 'latest' naming its attempt to its 'go'), when another process's launched() reads it as G1."""
    if not any(request.node.name in str(arg) for arg in request.config.args):
        pytest.skip('a measurement report: runs only when named exactly')
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    marks = []
    real_begin, real_decide = sa.begin, sa.Attempt.decide

    def begin(*args, **kwargs):
        made = real_begin(*args, **kwargs)
        marks.append(['begin', time.perf_counter()])
        return made

    def decide(self, word, facts=None):
        made = real_decide(self, word, facts)
        marks.append([word, time.perf_counter()])
        return made
    monkeypatch.setattr(sa, 'begin', begin)
    monkeypatch.setattr(sa.Attempt, 'decide', decide)
    spans = []
    for _ in range(8):
        marks.clear()
        seat.up(resume=False)
        start = next(at for word, at in marks if word == 'begin')
        went = next(at for word, at in marks if word == sa.GO)
        spans.append((went - start) * 1e3)
        wait_for(lambda: seat.is_working() is False)
        seat.down()
    spans.sort()
    pytest.fail(f'UNDECIDED MOMENT (on purpose): {len(spans)} starts, ms from latest to go: min {spans[0]:.0f}, '
                f'median {spans[len(spans) // 2]:.0f}, max {spans[-1]:.0f}')



def gap_reads(seat, monkeypatch, gaps):
    """launched()'s reads of the launch, the first ``gaps`` of them landing in a start's gap: the record is not on file
    at that moment and is back (a new stamp: renamed back) before the check reads the attempt."""
    path = seat.trusted / trusted_files.LAUNCH
    aside = path.with_name('synthetic-gap')
    original, reads = seatmod.Seat._read_launched, []

    def read(reader):
        if len(reads) < gaps and path.exists():
            path.rename(aside)
            try:
                reads.append(original(reader))
            finally:
                aside.rename(path)
        else:
            reads.append(original(reader))
        return reads[-1]
    monkeypatch.setattr(seatmod.Seat, '_read_launched', read)
    return reads


def test_a_start_between_the_launch_read_and_its_check_is_read_again(seat, monkeypatch):
    """The record and the attempt are two reads: a launch read empty in the gap of a start (the old record gone, the
    successor's record and 'go' not yet written), then checked against that successor's 'go', is a reading of two
    moments. Its launch moved while it was read, so launched() reads it again and finds it; nothing was wrong."""
    reader = again(seat)
    reads = gap_reads(seat, monkeypatch, gaps=1)
    launched = reader.launched()
    assert reads[0] is None and launched is not None and len(reads) == 2, 'the gap was read, then the launch on file'
    assert launched.pid == sa.latest(seat.trusted).decision()['pid']


def test_a_mismatch_on_a_steady_reading_holds_as_ever_without_reading_again(seat, monkeypatch):
    (seat.trusted / trusted_files.LAUNCH).unlink()
    reader = again(seat)
    reads = gap_reads(seat, monkeypatch, gaps=0)
    with pytest.raises(LaunchUnreadable, match='missing without its retirement') as refused:
        reader.launched()
    assert str(refused.value) == 'worker-1' + sa.MISMATCHED + ' (its launch record is missing without its retirement)'
    assert reads == [None], 'nothing moved: one reading, its refusal as before'


def test_a_launch_still_moving_at_the_third_reading_says_so(seat, monkeypatch):
    reader = again(seat)
    reads = gap_reads(seat, monkeypatch, gaps=10)
    with pytest.raises(LaunchUnreadable) as refused:
        reader.launched()
    assert str(refused.value) == 'worker-1: its start was changing while read' == 'worker-1' + sa.CHANGING
    assert reads == [None, None, None], 'three readings in all, every one in a gap'


@pytest.mark.parametrize('unavailable', ['before', 'after'])
def test_a_sample_that_cannot_be_read_shows_no_movement(seat, monkeypatch, unavailable):
    """Movement is two readable samples that differ: a sample that cannot be read, before the read or after its
    check, keeps the refusal as read, though the launch did move in its gap."""
    reader = again(seat)
    reads = gap_reads(seat, monkeypatch, gaps=1)
    original, samples = seatmod.Seat._launch_moment, []

    def moment(holder):
        samples.append(None if (unavailable == 'before') == (not samples) else original(holder))
        return samples[-1]
    monkeypatch.setattr(seatmod.Seat, '_launch_moment', moment)
    with pytest.raises(LaunchUnreadable) as refused:
        reader.launched()
    assert str(refused.value) == 'worker-1' + sa.MISMATCHED + ' (its launch record is missing without its retirement)'
    assert reads == [None], 'one reading, its refusal as before'
    assert (samples[0] is None, samples[-1] is None) == ((True, True) if unavailable == 'before' else (False, True))

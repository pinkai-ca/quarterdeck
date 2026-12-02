"""A Codex snapshot's explicit null is the provider's own report that it has no such window.

Fabricated snapshots and ledgers only: no real usage value, account, live record or model input. A complete snapshot
(both slot keys, every non-null slot a recognized valid window, at least one window) carries exactly its windows and
names the rest absent; anything else stays unknown as before. The usage cache acts on an absence only beside the
acceptance of every window the same reading reports, each still ahead of its reset at the attempt, and leaves a
receipt that watch reads; the ledger, routing and the Claude footer see only the windows that stand.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck import ledger_reading, output, post, quota, watch
from quarterdeck.harness import claude_statusline as line
from quarterdeck.harness import codex_usage
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.ledger import Ledger
from quarterdeck.ship import Pool, Session, Ship
from quarterdeck.usage_cache import ABSENT_SPENT, MISSING

AT = datetime(2032, 1, 1, tzinfo=timezone.utc)
WEEK = AT + timedelta(days=7)
PLACEHOLDER = 'window absent or duration unrecognized in latest snapshot'  # what the older reader wrote


def slot(minutes=10080, used=42, reset=WEEK):
    return {'window_minutes': minutes, 'used_percent': used, 'resets_at': int(reset.timestamp())}


def snap(at=AT, **slots):
    return codex_usage.snapshot({'limit_id': 'codex', **slots}, at)


def names(usage):
    return {w.name: w.used for w in usage.windows}


def older_reader(at=AT):
    """The same snapshot as the reader before this change read it: 7d, and an unknown 5h placeholder."""
    return Usage((Window('7d', .42, WEEK, bucket='codex'), Window('5h', None, None, error=PLACEHOLDER)), at)


def ship(tmp_path):
    made = Ship(tmp_path, 'synthetic', 'operator', tmp_path, {'one': Pool('one', 'openai')},
                {'crew': Session('crew', 'crew')}, {}, code='checkout')
    made.runtime.mkdir(parents=True, exist_ok=True)
    return made


def book_at(tmp_path):
    """The ship's own book, which watch reads."""
    (tmp_path / 'runtime').mkdir(parents=True, exist_ok=True)
    return Ledger(tmp_path / 'runtime' / 'ledger.sqlite')


def row(book, window):
    return next((r for r in book.usage.rows('one') if r.window == window), None)


# -- the snapshot ----------------------------------------------------------------------------------------------------


def test_primary_seven_days_with_an_explicit_null_carries_exactly_its_window():
    usage = snap(primary=slot(), secondary=None)
    assert names(usage) == {'7d': .42} and usage.absent == ('5h',) and usage.error is None


@pytest.mark.parametrize('slots,expected', [
    ({'primary': slot(60), 'secondary': None}, {'5h': None, '7d': None}),             # an unknown duration
    ({'primary': slot()}, {'5h': None, '7d': .42}),                                   # a missing key
    ({'primary': None, 'secondary': None}, {'5h': None, '7d': None}),                 # no window at all
    ({'primary': slot(used='bad'), 'secondary': None}, {'5h': None, '7d': None}),     # a malformed percentage
    ({'primary': slot(reset=AT), 'secondary': None}, {'5h': None, '7d': None}),       # a reset not after it
    ({'primary': 'text', 'secondary': None}, {'5h': None, '7d': None}),               # a malformed slot
    ({'primary': slot(), 'secondary': slot()}, {'5h': None, '7d': .42}),              # one duration twice
])
def test_anything_short_of_a_complete_snapshot_stays_unknown(slots, expected):
    usage = snap(**slots)
    found = {}
    for window in usage.windows:
        found.setdefault(window.name, window.used)
    assert found == expected and usage.absent == ()
    assert all(w.error for w in usage.windows if w.used is None)


def test_both_windows_reported_are_unchanged():
    usage = snap(primary=slot(300, 10, AT + timedelta(hours=5)), secondary=slot())
    assert names(usage) == {'5h': .1, '7d': .42} and usage.absent == ()


def test_conflicting_or_unplaceable_snapshots_prove_no_absence(tmp_path):
    record = tmp_path / 'record'
    lines = [{'timestamp': AT.isoformat(), 'type': 'event_msg', 'payload': {'type': 'token_count', 'rate_limits': limits}}
             for limits in ({'limit_id': 'codex', 'primary': slot(), 'secondary': None},
                            {'limit_id': 'codex', 'primary': slot(used=50), 'secondary': None})]
    record.write_text(''.join(json.dumps(item) + '\n' for item in lines))
    for usage in (codex_usage.read([(record, AT)], AT), codex_usage.read([(None, AT)], AT),
                  codex_usage.read([(tmp_path / 'gone', AT)], AT)):
        assert usage.absent == () and all(w.used is None for w in usage.windows) and usage.error


# -- a fresh ledger, and every consumer ------------------------------------------------------------------------------


def footer(tmp_path, monkeypatch, book, the_ship):
    """The Claude footer's own refresh and allowances, fed the ledger reading `qd --json ledger` prints."""
    data = json.loads(json.dumps(output.value({**ledger_reading.collect(book, the_ship), 'available': True})))
    monkeypatch.setattr(line, 'qd_reading', lambda ship_dir, verb, timeout=45: data if verb == 'ledger' else None)
    monkeypatch.setattr(line, 'launched_pools', lambda ship_dir: ['one'])
    monkeypatch.setattr(line, 'usage_marker', lambda ship_dir: 'synthetic')
    path = tmp_path / 'readings.json'
    line.refresh(tmp_path, path)
    return line.allowances(line.read_json(path), {'pools': {'one': {'provider': 'openai'}}}, 'one')


def test_a_fresh_ledger_keeps_the_reported_window_alone_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT)
    the_ship = ship(tmp_path)
    with book_at(tmp_path) as book:
        book.record_usage('one', snap(primary=slot(), secondary=None), attempted_at=AT)
        assert [r.window for r in book.usage.rows('one')] == ['7d']
        assert book.usage.absent(AT) == {('one', '5h')}
        assert book.usage_known('one') and not book.walls(now=AT)
        assert quota.cached_open(the_ship, book, 'one')
        assert book.db.execute('SELECT error FROM usage_reads WHERE pool=?', ('one',)).fetchone() == (None,)
        cells = footer(tmp_path, monkeypatch, book, the_ship)
        assert len(cells) == 1 and cells[0]['used'] == 42 and cells[0]['unknown'] is False
    readings = watch.headline_readings(the_ship)
    assert [(r['reading'].window, r['complete']) for r in readings] == [('7d', True)]
    assert 'one 5h' not in '\n'.join(watch.render_headlines(readings))


# -- the upgrade: an older reader's placeholder ----------------------------------------------------------------------


def test_the_same_snapshot_read_again_retires_the_older_readers_placeholder(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(minutes=2))
    the_ship = ship(tmp_path)
    with book_at(tmp_path) as book:
        book.record_usage('one', older_reader(), attempted_at=AT + timedelta(minutes=1))
        assert row(book, '5h').error == PLACEHOLDER and not row(book, '5h').complete
        assert not book.usage_known('one') and not quota.cached_open(the_ship, book, 'one')
        cells = footer(tmp_path, monkeypatch, book, the_ship)
        assert cells[0]['unknown'] is True, 'the running ship shows + unknown before the new read'
        # The very same snapshot, read by this reader at the next attempt.
        book.record_usage('one', snap(primary=slot(), secondary=None), attempted_at=AT + timedelta(minutes=2))
        assert row(book, '5h') is None and row(book, '7d').current(AT + timedelta(minutes=2))
        assert book.usage_known('one') and quota.cached_open(the_ship, book, 'one')
        assert footer(tmp_path, monkeypatch, book, the_ship)[0]['unknown'] is False
    assert [r['reading'].window for r in watch.headline_readings(the_ship)] == ['7d']


def test_an_older_rejected_reading_retires_nothing_and_proves_no_absence(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(minutes=2))
    the_ship = ship(tmp_path)
    with book_at(tmp_path) as book:
        book.record_usage('one', older_reader(AT + timedelta(seconds=10)), attempted_at=AT + timedelta(minutes=1))
        retained = row(book, '7d')
        # An observation older than the retained 7d one, reporting 5h absent.
        book.record_usage('one', snap(primary=slot(used=50), secondary=None), attempted_at=AT + timedelta(minutes=2))
        assert row(book, '7d').used == retained.used and row(book, '7d').error, 'the older 7d is rejected'
        assert row(book, '5h') is not None and row(book, '5h').error == MISSING, 'the placeholder stands'
        assert book.usage.absent(AT + timedelta(minutes=2)) == set()
        assert book.db.execute('SELECT COUNT(*) FROM usage_absent').fetchone() == (0,)
    texts = '\n'.join(watch.render_headlines(watch.headline_readings(the_ship)))
    assert 'one 5h usage unknown' in texts


def test_a_report_whose_reset_has_passed_by_the_attempt_proves_no_absence(tmp_path):
    with book_at(tmp_path) as book:
        book.record_usage('one', older_reader(), attempted_at=AT + timedelta(minutes=1))
        soon = AT + timedelta(minutes=30)
        book.record_usage('one', snap(AT + timedelta(minutes=5), primary=slot(reset=soon), secondary=None),
                          attempted_at=AT + timedelta(minutes=40))
        assert row(book, '5h').error == MISSING and book.usage.absent(AT + timedelta(minutes=40)) == set()


# -- a prior real 5h reading: valid, spent, and under older or malformed data ----------------------------------------


def five(used, reset=AT + timedelta(hours=3), at=AT):
    return Usage((Window('5h', used, reset, bucket='codex'), Window('7d', .42, WEEK, bucket='codex')), at)


def test_a_valid_five_hour_reading_is_retired_only_by_a_newer_complete_absence(tmp_path):
    with book_at(tmp_path) as book:
        book.record_usage('one', five(.3), attempted_at=AT)
        # A missing key is no report of absence: the reading stands, last known.
        book.record_usage('one', snap(AT + timedelta(seconds=5), primary=slot()), attempted_at=AT + timedelta(seconds=5))
        assert row(book, '5h').used == .3 and row(book, '5h').error
        # An observation no newer than the retained ones proves nothing: its 7d is rejected, so its absence is too.
        book.record_usage('one', snap(AT, primary=slot(), secondary=None), attempted_at=AT + timedelta(seconds=6))
        assert row(book, '5h').used == .3 and row(book, '5h').error
        # A newer complete snapshot reporting no 5h window retires it.
        book.record_usage('one', snap(AT + timedelta(seconds=10), primary=slot(), secondary=None),
                          attempted_at=AT + timedelta(seconds=10))
        assert row(book, '5h') is None and book.usage.absent(AT + timedelta(seconds=10)) == {('one', '5h')}


def test_a_spent_five_hour_reading_keeps_its_wall_until_its_own_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(minutes=1))
    the_ship = ship(tmp_path)
    reset = AT + timedelta(hours=3)
    with book_at(tmp_path) as book:
        book.record_usage('one', five(1.0, reset), attempted_at=AT)
        book.record_usage('one', snap(AT + timedelta(minutes=1), primary=slot(), secondary=None),
                          attempted_at=AT + timedelta(minutes=1))
        spent = row(book, '5h')
        assert (spent.used, spent.resets_at, spent.error) == (1.0, reset.isoformat(), ABSENT_SPENT)
        assert any(w.startswith('one 5h') for w in book.walls(now=AT + timedelta(minutes=1)))
        assert not book.usage_known('one') and not quota.cached_open(the_ship, book, 'one')
        assert book.usage.absent(AT + timedelta(minutes=1)) == set(), 'no receipt beside the standing row'
        windows = [r['reading'].window for r in watch.headline_readings(the_ship)]
        assert windows == ['5h', '7d'], 'watch shows the spent reading, not an absence'
        # The same snapshot read again before the reset changes nothing.
        book.record_usage('one', snap(AT + timedelta(minutes=1), primary=slot(), secondary=None),
                          attempted_at=AT + timedelta(minutes=2))
        assert row(book, '5h').error == ABSENT_SPENT
        # After its reset, a reading reporting it absent retires it.
        later = reset + timedelta(minutes=1)
        book.record_usage('one', snap(later, primary=slot(), secondary=None), attempted_at=later)
        assert row(book, '5h') is None and not book.walls(now=later)


# -- a failed read, and an old receipt -------------------------------------------------------------------------------


def test_a_failed_read_after_an_absence_makes_the_window_unknown_again(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(minutes=1))
    the_ship = ship(tmp_path)
    with book_at(tmp_path) as book:
        book.record_usage('one', snap(primary=slot(), secondary=None), attempted_at=AT)
        book.record_usage('one', codex_usage.read([(None, AT)], AT + timedelta(minutes=1)),
                          attempted_at=AT + timedelta(minutes=1))
        assert book.usage.absent(AT + timedelta(minutes=1)) == set()
        assert row(book, '7d').used == .42 and row(book, '7d').error, 'the 7d reading stays, last known'
    text = '\n'.join(watch.render_headlines(watch.headline_readings(the_ship)))
    assert 'one 5h usage unknown' in text


@pytest.mark.parametrize('reread', [False, True])
def test_a_receipt_older_than_an_hour_proves_nothing_now(tmp_path, monkeypatch, reread):
    the_ship = ship(tmp_path)
    now = AT + timedelta(hours=2)
    with book_at(tmp_path) as book:
        usage = snap(primary=slot(), secondary=None)
        book.record_usage('one', usage, attempted_at=AT)
        assert book.usage.absent(AT + timedelta(minutes=59)) == {('one', '5h')}
        assert book.usage.absent(AT + timedelta(minutes=60)) == set()
        if reread:
            book.record_usage('one', usage, attempted_at=now)
            assert book.usage.absent(now) == set()
        weekly = row(book, '7d').describe(now)
    monkeypatch.setattr(post, 'now', lambda: now)
    assert watch.ledger_usage(the_ship) == [
        'one 5h latest usage reading is older than one hour; current use unknown (7d 42% used · LAST KNOWN)',
        weekly,
    ]


def test_stale_observation_without_a_retained_figure_still_names_its_age(tmp_path, monkeypatch):
    the_ship = ship(tmp_path)
    now = AT + timedelta(hours=2)
    with book_at(tmp_path) as book:
        book.record_usage('one', snap(primary=slot(), secondary=None), attempted_at=AT)
        book.db.execute("UPDATE pools SET used=NULL WHERE pool='one' AND window='7d'")
        book.db.commit()
        weekly = row(book, '7d').describe(now)
    monkeypatch.setattr(post, 'now', lambda: now)
    assert watch.ledger_usage(the_ship) == [
        'one 5h latest usage reading is older than one hour; current use unknown',
        weekly,
    ]


def test_a_current_successful_read_really_missing_a_window_keeps_the_existing_reason(tmp_path, monkeypatch):
    the_ship = ship(tmp_path)
    now = AT + timedelta(minutes=5)
    with book_at(tmp_path) as book:
        # A complete 7d measurement with no proof that 5h is explicitly absent.
        book.record_usage('one', Usage((Window('7d', .42, WEEK, bucket='codex'),), AT), attempted_at=AT)
        weekly = row(book, '7d').describe(now)
    monkeypatch.setattr(post, 'now', lambda: now)
    assert watch.ledger_usage(the_ship) == ['one 5h headline window missing from usage read', weekly]


def test_a_book_an_older_writer_kept_reads_without_the_receipt_table(tmp_path, monkeypatch):
    monkeypatch.setattr(post, 'now', lambda: AT)
    the_ship = ship(tmp_path)
    with book_at(tmp_path) as book:
        book.record_usage('one', older_reader(), attempted_at=AT)
        book.db.execute('DROP TABLE usage_absent')
        book.db.commit()
    readings = watch.headline_readings(the_ship)
    assert [r['window'] if r['reading'] is None else r['reading'].window for r in readings] == ['5h', '7d']

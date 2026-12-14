"""Generated observations of when the oldest waiting message reached a seat no one can wake.

No wake, delivery or watch is driven: only the posted times of synthetic messages are read."""

from datetime import datetime, timedelta, timezone
import json
import os
import time

import pytest

from quarterdeck import headlines, output, post, presentation, watch
from .test_office_wake_status import HELD, office  # noqa: F401
from .test_status_presentation import live  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
LOCAL = timezone(timedelta(hours=-7))


@pytest.fixture(autouse=True)
def mountain():
    """A fixed local zone, without daylight saving, so a local clock is predictable."""
    before = os.environ.get('TZ')
    os.environ['TZ'] = 'MST7'
    time.tzset()
    yield
    if before is None:
        os.environ.pop('TZ', None)
    else:
        os.environ['TZ'] = before
    time.tzset()


def at(day, hour, minute, zone=LOCAL):
    return datetime(2026, 12, day, hour, minute, 17, tzinfo=zone)


def clock(monkeypatch, when):
    monkeypatch.setattr(post, 'now', lambda: when)


def post_at(office, monkeypatch, name, when):
    clock(monkeypatch, when)
    return office.send(name)


@pytest.mark.parametrize('times, now, expected', [
    ([at(14, 1, 52)], at(14, 11, 5), '01:52'),
    ([at(14, 9, 0), at(14, 1, 52), at(14, 4, 30)], at(14, 11, 5), '01:52'),  # oldest, not first
    ([at(13, 23, 59), at(14, 0, 1)], at(14, 0, 2), 'Dec 13 23:59'),  # across midnight
    ([at(1, 8, 0)], at(14, 8, 0), 'Dec 1 08:00'),
    ([datetime(2026, 12, 14, 8, 52, tzinfo=timezone.utc)], at(14, 11, 5), '01:52'),  # shown in local time
    ([datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc), at(14, 1, 55)], at(14, 11, 5), '01:55'),  # mixed zones
    ([datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)], at(14, 11, 5), 'Dec 13 20:00'),  # a UTC day ahead
    ([at(15, 0, 5)], at(14, 23, 59), 'Dec 15 00:05'),  # a clock ahead keeps its own date
])
def test_waiting_since_is_the_oldest_posted_local_time(times, now, expected):
    assert headlines.waiting_since(times, now) == expected
    assert headlines.SINCE.fullmatch(expected)


@pytest.mark.parametrize('times', [
    [],
    [datetime(2026, 12, 14, 1, 52)],  # no zone: its moment is not established
    [at(14, 9, 0), datetime(2026, 12, 14, 1, 52)],
    [at(14, 9, 0), None],
    ['2026-12-14T01:52:00-07:00'],
    [datetime.min.replace(tzinfo=timezone(timedelta(hours=1)))],  # cannot be converted to local time
])
def test_no_time_when_any_one_cannot_be_established(times):
    assert headlines.waiting_since(times, at(14, 11, 5)) is None


def test_the_alert_shows_the_oldest_time_and_the_true_count(office, monkeypatch):  # law: nothing-waits-silently
    office.reasons['desk'] = HELD
    post_at(office, monkeypatch, 'desk', at(14, 9, 10))
    post_at(office, monkeypatch, 'desk', at(14, 1, 52))  # posted later in the store, yet older
    post_at(office, monkeypatch, 'captain', at(14, 0, 30))  # the crew's waiting is not this seat's
    clock(monkeypatch, at(14, 11, 5))
    facts, _ = office.collect()
    assert facts.wake_holds == {'desk': 2} and facts.wake_since == {'desk': '01:52'}
    line = facts.line()
    assert line.startswith('desk cannot hear you since 01:52 · Type into it · 2 waiting')
    assert 'Synthetic waiting message' not in line
    assert headlines.details(facts)[0] == 'desk cannot hear you since 01:52. Type into it. 2 waiting'
    data = output.value(watch.status_reading(office.ship, office.tmux, store=office.store, collected=facts))
    assert data['facts']['wake_since'] == {'desk': '01:52'} and data['facts']['wake_holds'] == {'desk': 2}


def test_cross_day_names_the_date(office, monkeypatch):
    office.reasons['desk'] = HELD
    post_at(office, monkeypatch, 'desk', at(13, 23, 40))
    clock(monkeypatch, at(14, 0, 10))
    facts, _ = office.collect()
    assert facts.line().startswith('desk cannot hear you since Dec 13 23:40 · Type into it · 1 waiting')


def test_several_seats_each_keep_their_own_time(office, monkeypatch):
    for name in ('desk', 'writer'):
        office.reasons[name] = HELD
    post_at(office, monkeypatch, 'writer', at(14, 7, 15))
    post_at(office, monkeypatch, 'desk', at(14, 3, 4))
    post_at(office, monkeypatch, 'writer', at(14, 6, 1))
    clock(monkeypatch, at(14, 11, 5))
    facts, _ = office.collect()
    assert facts.wake_since == {'desk': '03:04', 'writer': '06:01'}
    items = facts.line().split(headlines.SEPARATOR)
    assert items[0] in ('desk, writer cannot hear you. Type into each', 'writer, desk cannot hear you. Type into each')
    assert set(items[1:3]) == {'desk 1 waiting since 03:04', 'writer 2 waiting since 06:01'}


def test_unknown_time_keeps_the_alert_and_count_unchanged(office, monkeypatch):
    office.reasons['desk'] = HELD
    post_at(office, monkeypatch, 'desk', at(14, 1, 52))
    post_at(office, monkeypatch, 'desk', at(14, 2, 0))
    seen = []

    def unknown(times, now):  # the reading cannot establish the oldest time
        seen.append(sorted(times))
        return None

    monkeypatch.setattr(headlines, 'waiting_since', unknown)
    clock(monkeypatch, at(14, 11, 5))
    facts, _ = office.collect()
    assert facts.wake_holds == {'desk': 2} and facts.wake_since == {}
    assert facts.line().startswith('desk cannot hear you. Type into it · 2 waiting')
    assert ' since ' not in facts.line()
    assert seen and all(times == [at(14, 1, 52), at(14, 2, 0)] for times in seen)  # the messages counted, not a file's time


def test_without_times_the_line_is_as_before():
    facts = watch.Facts('ok', 94, 5, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 94})
    assert facts.line().startswith('desk cannot hear you. Type into it · 94 waiting')
    assert headlines.details(facts)[0] == 'desk cannot hear you. Type into it. 94 waiting'
    assert headlines.cache_document(facts).wake_since == ()


def test_a_time_for_a_seat_no_longer_held_is_not_shown():
    facts = watch.Facts('ok', 3, 5, 0, wake_holds={'desk': 3}, wake_since={'desk': '01:52', 'writer': '02:00'})
    assert headlines.sections(facts).wake_since == (('desk', '01:52'),)


@pytest.mark.parametrize('width, expected', [
    (160, ('desk cannot hear you since Dec 13 01:52', 'Type into it', '94 waiting')),
    (50, ('Type into desk', '94 waiting since Dec 13 01:52')),
    (20, ('Type into desk', '94 waiting')),
    (8, ('Type into desk', '94 waiting')),  # never cut: names and counts stay whole
])
def test_short_widths_give_the_time_way_first(monkeypatch, width, expected):
    facts = watch.Facts('ok', 94, 5, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 94},
                        wake_since={'desk': 'Dec 13 01:52'}, disks=[('disk', 99)] * 9, queued=12)
    monkeypatch.setattr(headlines, 'WIDTH', width)
    items = facts.line().split(headlines.SEPARATOR)
    assert items[:len(expected)] == list(expected)


@pytest.mark.parametrize('width', [160, 100, 40, 12])
def test_short_widths_keep_every_name_for_several_seats(monkeypatch, width):
    holds = {'desk': 2, 'writer': 5}
    facts = watch.Facts('ok', 7, 5, 0, needs_human=list(holds), unarmed=list(holds), wake_holds=holds,
                        wake_since={'desk': '03:04', 'writer': 'Dec 13 22:10'}, pending=['more'] * 30)
    monkeypatch.setattr(headlines, 'WIDTH', width)
    items = facts.line().split(headlines.SEPARATOR)
    assert 'desk' in items[0] and 'writer' in items[0] and 'Type into' in items[0]
    assert items[1].startswith('desk 2 waiting') and items[2].startswith('writer 5 waiting')
    if width >= 100:
        assert items[1:3] == ['desk 2 waiting since 03:04', 'writer 5 waiting since Dec 13 22:10']
    if width <= 40:
        assert ' since ' not in ' '.join(items[1:3])


def test_published_document_round_trips_the_time():
    facts = watch.Facts('ok', 2, 5, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 2},
                        wake_since={'desk': '01:52'})
    raw = json.loads(json.dumps(headlines.cache_document(facts)))
    assert len(raw) == 6
    document = headlines.recover_document(raw)
    assert document.wake_since == (('desk', '01:52'),)
    assert headlines.render(document) == facts.line()
    assert headlines.wake_details(document) == ['desk cannot hear you since 01:52. Type into it. 2 waiting']
    old = headlines.recover_document(raw[:5])  # an earlier publication: no time, the same alert
    assert old.wake_since == () and headlines.render(old).startswith('desk cannot hear you. Type into it · 2 waiting')


@pytest.mark.parametrize('since', [
    [['writer', '01:52']],  # a seat that is not held
    [['desk', '01:52'], ['desk', '01:53']],
    [['desk', '1:52']],
    [['desk', '25:00 now']],
    [['desk', '29:00']],
    [['desk', '24:00']],
    [['desk', '01:60']],
    [['desk', 'Dec 0 01:52']],
    [['desk', 'yesterday']],
    [['desk', 152]],
    [['desk', 'Dec 13 01:52 · Type into captain']],
])
def test_published_time_is_validated(since):
    facts = watch.Facts('ok', 2, 5, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 2})
    raw = json.loads(json.dumps(headlines.cache_document(facts)))
    raw[5] = since
    with pytest.raises(ValueError):
        headlines.recover_document(raw)


def test_post_only_refresh_moves_the_time_with_the_oldest(office, monkeypatch):
    office.reasons['desk'] = HELD
    first = post_at(office, monkeypatch, 'desk', at(14, 1, 52))
    post_at(office, monkeypatch, 'desk', at(14, 4, 20))
    clock(monkeypatch, at(14, 11, 5))
    facts, kept = office.collect()
    assert facts.wake_since == {'desk': '01:52'}
    office.attempts.close(office.attempts.open(first, 'desk', None, None, None), 'watch')
    refreshed = watch.refresh_post(kept, store=office.store, attempts=office.attempts)
    assert refreshed.wake_holds == {'desk': 1} and refreshed.wake_since == {'desk': '04:20'}
    assert refreshed.line().startswith('desk cannot hear you since 04:20 · Type into it · 1 waiting')


def test_tmux_command_reads_the_published_time(live, monkeypatch):
    ship, _, _ = live
    facts = watch.Facts('ok', 94, 1725, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 94},
                        wake_since={'desk': '01:52'})
    path = ship.runtime / presentation.NAME
    data = json.loads(path.read_text())
    data.update(line=facts.line(), headline=headlines.cache_document(facts))
    path.write_text(json.dumps(data))
    monkeypatch.setattr(watch, 'facts', lambda *args, **kwargs: pytest.fail('a published line should be usable'))
    command = ['--ship', str(ship.folder), 'status', '--line']
    assert presentation.command_line(command) == facts.line()
    assert facts.line().startswith('desk cannot hear you since 01:52 · Type into it · 94 waiting')

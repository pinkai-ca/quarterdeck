"""Every notice of a refresh start gives the date and time of that start in the operator's local time (the ship's
MM-DD HH:MM), from its use record's own time, never the time the notice is sent or confirmed; a notice sent more than
ten minutes after its start says it is late; where the start cannot be read, no time and no lateness are claimed.
Controlled clock and zone; names are synthetic."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import auto_refresh, handoff_refresh, post

NAME = 'office-larch'
# 06:58 UTC on 4 December is 23:58 on 3 December in the zone set below (UTC-7).
START = datetime(2026, 12, 4, 6, 58, 30, tzinfo=timezone.utc)
TEN = timedelta(minutes=10)


@pytest.fixture(autouse=True)
def zone():
    old = os.environ.get('TZ')
    os.environ['TZ'] = 'MST7'  # a fixed POSIX zone, UTC-7, read without any zone database
    time.tzset()
    yield
    if old is None:
        os.environ.pop('TZ', None)
    else:
        os.environ['TZ'] = old
    time.tzset()


def test_the_start_is_shown_in_local_time_with_its_local_date():
    assert handoff_refresh.shown(START) == '12-03 23:58'
    assert handoff_refresh.shown(START.astimezone(timezone(timedelta(hours=5)))) == '12-03 23:58', 'one instant'


def test_each_line_names_its_start():
    assert handoff_refresh.before_line(NAME, 'ord-h', at=START, count=2).startswith(
        f'{NAME} starts fresh now, at 12-03 23:58, after 2 compactions, on its handoff ord-h. ')
    assert handoff_refresh.before_line(NAME, 'ord-h', at=START, order_id='ord-r').startswith(
        f'{NAME} starts fresh now, at 12-03 23:58, on request ord-r, on its handoff ord-h. ')
    assert handoff_refresh.started_unconfirmed(NAME, START, START + timedelta(seconds=40)) == (
        f'{NAME} started fresh (its fresh start began at 12-03 23:58); its handoff is not yet confirmed in its new conversation.')
    assert handoff_refresh.started_received(NAME, START, START + timedelta(minutes=2)) == (
        f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff.')
    assert handoff_refresh.failed_line(NAME, 'synthetic.', START, START + timedelta(minutes=1)) == (
        f"{NAME}'s fresh start, begun at 12-03 23:58, failed: synthetic. It is not tried again by itself.")
    assert handoff_refresh.unknown_line(NAME, START, START + timedelta(minutes=1)) == (
        f"The outcome of {NAME}'s fresh start, begun at 12-03 23:58, is unknown; check its state before it is started "
        'again.')


def test_a_notice_sent_after_midnight_keeps_the_start_and_its_date():
    sent = START + timedelta(minutes=5)  # 00:03 on 4 December
    assert handoff_refresh.shown(sent) == '12-04 00:03'
    line = handoff_refresh.started_received(NAME, START, sent)
    assert line == f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff.'
    assert '12-04' not in line, 'the start, never the send'


@pytest.mark.parametrize('after, late', [(timedelta(0), False), (TEN, False), (TEN + timedelta(seconds=1), True),
                                         (timedelta(hours=18), True), (-timedelta(minutes=1), False)])
def test_exactly_ten_minutes_is_timely_and_any_later_is_labelled_late(after, late):
    sent = START + after
    for line in (handoff_refresh.started_received(NAME, START, sent),
                 handoff_refresh.started_unconfirmed(NAME, START, sent),
                 handoff_refresh.failed_line(NAME, 'synthetic.', START, sent),
                 handoff_refresh.unknown_line(NAME, START, sent)):
        assert '12-03 23:58' in line
        label = f' This notice is late: sent at {handoff_refresh.shown(sent)}.'
        assert line.endswith(label) is late, line


def test_ten_minutes_and_one_second_after_midnight_says_the_send_date():
    line = handoff_refresh.started_received(NAME, START, START + TEN + timedelta(seconds=1))
    assert line == (f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff. '
                    'This notice is late: sent at 12-04 00:08.')


@pytest.mark.parametrize('use', [{}, dict(at=None), dict(at='not a time'), dict(at='2026-12-03T23:58:30'),
                                 dict(at=12)])
def test_a_start_that_cannot_be_read_claims_no_time_and_no_lateness(use):
    assert handoff_refresh.start_of(use) is None
    sent = START + timedelta(days=2)
    line = handoff_refresh.started_received(NAME, handoff_refresh.start_of(use), sent)
    assert line == f'{NAME} started fresh (its fresh start began at a time that cannot be read) and received its handoff.'
    assert handoff_refresh.started_unconfirmed(NAME, None) == (
        f'{NAME} started fresh (its fresh start began at a time that cannot be read); its handoff is not yet confirmed in its new '
        'conversation.')


def test_a_readable_start_is_its_use_records_own_time():
    assert handoff_refresh.start_of(dict(at=START.isoformat())) == START


def confirm_world(tmp_path, monkeypatch, use, now, launched_at=START + timedelta(seconds=20)):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    record = tmp_path / 'successor.jsonl'
    record.write_text(f'{{"synthetic": "the opening carries {use["handoff"]}"}}\n')
    saved, told = [], []
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [use])
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, data: saved.append(dict(data)))
    monkeypatch.setattr(handoff_refresh, '_tell', lambda store, desk, text: told.append((desk, text)))
    monkeypatch.setattr(post, 'now', lambda: now)
    launched = SimpleNamespace(at=launched_at.isoformat())
    seat = SimpleNamespace(name=NAME, ship=SimpleNamespace(runtime=runtime, seats=dict(
        desk=SimpleNamespace(role='desk'), office_larch=SimpleNamespace(role='media'))),
        launched=lambda: launched, record=lambda: record)
    return seat, saved, told


def use_at(at):
    return dict(version=1, seat=NAME, order='ord-synthetic', handoff='ord-synthetic-handoff', phase='done', at=at,
                launch=None, why='compactions', notices=['before', 'after'])


def test_a_confirmation_long_after_its_start_is_told_once_dated_and_labelled_late(tmp_path, monkeypatch):
    """A start confirmed hours later (as after an install, across midnight) is still told, truthfully: its start and
    the label, once."""
    use = use_at(START.isoformat())
    later = START + timedelta(hours=18, minutes=27)
    seat, saved, told = confirm_world(tmp_path, monkeypatch, use, later)
    auto_refresh.confirm(seat)
    line = (f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff. This notice is late: sent at '
            f'{handoff_refresh.shown(later)}.')
    assert told == [('desk', f'{line} (request ord-synthetic)')]
    assert saved[-1]['confirmed'] is True and saved[-1]['notices'][-1] == line
    use.update(saved[-1])
    auto_refresh.confirm(seat)
    assert len(told) == 1, 'one-time delivery'


def test_a_timely_confirmation_carries_no_label(tmp_path, monkeypatch):
    use = use_at(START.isoformat())
    seat, saved, told = confirm_world(tmp_path, monkeypatch, use, START + timedelta(minutes=3))
    auto_refresh.confirm(seat)
    assert told == [('desk', f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff. (request ord-synthetic)')]


@pytest.mark.parametrize('sent, label', [(START + timedelta(minutes=4), ''),
                                         (START + timedelta(hours=20), ' This notice is late: sent at 12-04 19:58.')])
def test_replay_dates_the_act_from_the_stored_use_not_the_successors_launch(tmp_path, monkeypatch, sent, label):
    """The act began at 23:58 on 12-03; its successor's launch opened at 00:01 on 12-04, in another minute and on
    another date. A confirmation, timely or replayed long after, dates the act's beginning from the use record alone,
    says that it is when the fresh start began, and gives the send separately."""
    successor = START + timedelta(minutes=2, seconds=40)
    assert (handoff_refresh.shown(START), handoff_refresh.shown(successor)) == ('12-03 23:58', '12-04 00:01')
    use = use_at(START.isoformat())
    seat, saved, told = confirm_world(tmp_path, monkeypatch, use, sent, launched_at=successor)
    auto_refresh.confirm(seat)
    line = f'{NAME} started fresh (its fresh start began at 12-03 23:58) and received its handoff.{label}'
    assert told == [('desk', f'{line} (request ord-synthetic)')] and saved[-1]['notices'][-1] == line
    assert '00:01' not in line, "never the successor's launch"

"""Generated: a desk recovery step left as it is is queued durably before any post is asked for, then told once to each
systems and captain seat through the one alarm journal, retried on later passes until every report is filed."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import inspect
import json
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, desk_hearing as dh, post, service as servicemod, ship as shipmod, ship_locks


@pytest.fixture
def world(drydock, monkeypatch):
    ship = shipmod.load(drydock)
    ship.seats['spock'] = replace(ship.seat('captain'), name='spock', role='systems', persona=None)
    trusted = ship.runtime / 'trusted' / 'desk'
    trusted.mkdir(parents=True, exist_ok=True)
    w = SimpleNamespace(ship=ship, busy=set(), logs=[])
    w.desk = SimpleNamespace(name='desk', trusted=trusted, ship=ship, spec=ship.seat('desk'),
                             session=SimpleNamespace(human=True))
    real = post.admission

    @contextmanager
    def admission(runtime, seat, *args, **kwargs):
        if seat in w.busy:
            raise ship_locks.Busy(f'synthetic: {seat} post admission busy')
        with real(runtime, seat, *args, **kwargs):
            yield
    monkeypatch.setattr(post, 'admission', admission)

    def fresh_service():  # a service started again: nothing of the last one but the files
        return SimpleNamespace(ship=ship, store=post.Store(ship.runtime), log=lambda *a, **k: w.logs.append((a, k)))
    w.fresh_service = fresh_service
    w.service = fresh_service()
    return w


def reports(w):
    return sorted((m.to, m.body) for m in post.Store(w.ship.runtime).all() if m.sender == post.SHIP and m.kind == 'report')


def words(step, kind):
    return (f"desk: desk cannot hear: recovery {step} uncertain{f' ({kind})' if kind else ''}; its episode changed or "
            'cannot be read and was left as it is; not repeated.')


def queue(w):
    path = dh.left_queue_path(w.desk)
    return json.loads(path.read_text())['pending'] if path.exists() else None


def test_a_busy_first_post_is_queued_first_and_the_next_pass_tells_each_recipient_once(world):
    world.busy = {'captain'}
    dh._left_as_is(world.service, world.desk, 'e1', dh.RESTART, 'RuntimeError')
    assert queue(world) == [dict(episode='e1', step=dh.RESTART, **{'class': 'RuntimeError'})]  # saved before any post
    assert reports(world) == [] and alarms.load(world.ship.runtime, 'desk', dh.LEFT)['reports'] == []
    world.busy = set()
    dh.left_alarm(world.service, world.desk)
    assert reports(world) == [('captain', words('restart', 'RuntimeError')), ('spock', words('restart', 'RuntimeError'))]
    assert queue(world) == []
    dh.left_alarm(world.service, world.desk)
    assert len(reports(world)) == 2  # never told twice


def test_it_is_told_just_once_through_a_service_restart(world):
    world.busy = {'spock'}
    dh._left_as_is(world.service, world.desk, 'e1', dh.FRESH, None)
    world.busy = set()
    restarted = world.fresh_service()
    dh.left_alarm(restarted, world.desk)
    dh.left_alarm(world.fresh_service(), world.desk)
    assert reports(world) == [('captain', words('fresh', None)), ('spock', words('fresh', None))]


def test_a_partial_publication_files_only_the_rest_on_the_next_pass(world, monkeypatch):
    real, calls = alarms.publish, []

    def publish(service, runtime, name, channel, data, intent):
        calls.append(intent)
        if len(calls) == 2:
            raise OSError('synthetic interruption after the first report')
        return real(service, runtime, name, channel, data, intent)
    monkeypatch.setattr(alarms, 'publish', publish)
    dh._left_save(world.desk, [dict(episode='e1', step=dh.RESTART, **{'class': 'ShipError'})])
    with pytest.raises(OSError):
        dh.left_alarm(world.service, world.desk)
    assert len(reports(world)) == 1 and queue(world) != []
    dh.left_alarm(world.fresh_service(), world.desk)
    assert reports(world) == [('captain', words('restart', 'ShipError')), ('spock', words('restart', 'ShipError'))]
    assert queue(world) == []


def test_overlapping_episodes_are_told_in_order_and_neither_is_overwritten(world):
    world.busy = {'captain'}
    dh._left_as_is(world.service, world.desk, 'e1', dh.RESTART, 'RuntimeError')
    dh._left_as_is(world.service, world.desk, 'e2', dh.FRESH, 'ShipError')
    dh._left_as_is(world.service, world.desk, 'e2', dh.FRESH, 'ShipError')  # the same step again is queued once
    assert [entry['episode'] for entry in queue(world)] == ['e1', 'e2']
    world.busy = set()
    dh.left_alarm(world.service, world.desk)
    assert reports(world) == sorted([('captain', words('restart', 'RuntimeError')), ('spock', words('restart', 'RuntimeError')),
                                     ('captain', words('fresh', 'ShipError')), ('spock', words('fresh', 'ShipError'))])
    assert queue(world) == []


def test_a_step_waiting_on_one_recipient_holds_the_later_one_back(world):
    dh._left_save(world.desk, [dict(episode='e1', step=dh.RESTART, **{'class': None}),
                               dict(episode='e2', step=dh.FRESH, **{'class': None})])
    world.busy = {'spock'}
    with pytest.raises(ship_locks.Busy):
        dh.left_alarm(world.service, world.desk)
    assert reports(world) == [] and [e['episode'] for e in queue(world)] == ['e1', 'e2']


def test_only_fixed_words_are_told_and_a_malformed_entry_is_kept_untold(world):
    malformed = [dict(episode='e1', step='other', **{'class': None}),
                 dict(episode='e2', step=dh.RESTART, **{'class': 'Not safe!'}),
                 dict(episode='e3', step=dh.RESTART, **{'class': None}, extra='x')]
    dh._left_save(world.desk, [*malformed, dict(episode='e4', step=dh.FRESH, **{'class': 'RuntimeError'})])
    dh.left_alarm(world.service, world.desk)
    assert reports(world) == [('captain', words('fresh', 'RuntimeError')), ('spock', words('fresh', 'RuntimeError'))]
    assert queue(world) == malformed  # persisted evidence is never discarded, and never holds a valid step back
    assert [log[1]['reason'] for log in world.logs if log[0][0] == 'held'] == ['3 queued step(s) not in their form; kept']


@pytest.mark.parametrize('identifier', ['0123456789abcdef', 'a' * 300, 'episode with spaces', 'x', ''])
def test_every_episode_the_act_accepts_is_queued_and_told(world, identifier):
    dh._left_as_is(world.service, world.desk, identifier, dh.RESTART, None)
    assert reports(world) == [('captain', words('restart', None)), ('spock', words('restart', None))]
    assert queue(world) == []


def test_a_step_that_cannot_be_queued_is_never_skipped_in_silence(world):
    dh._left_as_is(world.service, world.desk, 'e1', dh.RESTART, 'Not safe!')  # a class outside its bound
    assert any(log[0][0] == 'held' and 'could not be queued' in log[1]['reason'] for log in world.logs)


def test_an_unreadable_queue_is_never_taken_as_empty_or_overwritten(world):
    dh.left_queue_path(world.desk).write_text('{')
    dh._left_as_is(world.service, world.desk, 'e1', dh.RESTART, None)
    assert dh.left_queue_path(world.desk).read_text() == '{' and reports(world) == []
    with pytest.raises(dh.Unproved):
        dh.left_alarm(world.service, world.desk)


def test_the_service_pass_tells_each_alarm_on_its_own(world, monkeypatch):
    dh._left_save(world.desk, [dict(episode='e1', step=dh.RESTART, **{'class': None})])

    def broken(service, seat):
        raise RuntimeError('synthetic')
    monkeypatch.setattr(dh, 'alarm', broken)
    stand_in = SimpleNamespace(ship=world.ship, store=post.Store(world.ship.runtime),
                               log=lambda *a, **k: world.logs.append((a, k)))
    servicemod.Service.desk_recovery_alarm(stand_in, world.desk)
    assert len(reports(world)) == 2 and queue(world) == []  # the left-as-is step went on though the other failed
    source = inspect.getsource(servicemod.Service.deliveries)
    held = source.index('if launch_held:')
    assert held < source.index('Service.desk_recovery_alarm(self, seat)', held) < source.index('continue  # an unproved', held)
    # On the ordinary pass it comes beside the overdue alarm, before needs_human (whose journal error can end the pass)
    # and before the watch's absence.
    order = [source.index(text) for text in ('Service.overdue_mail(self, seat)  # before needs_human',
                                             'Service.desk_recovery_alarm(self, seat)  # first',
                                             'self.needs_human(seat)  # genuine alarms',
                                             'Service.desk_watch_absence(self, seat)')]
    assert order == sorted(order)


def test_the_class_is_bounded_by_one_definition():
    assert inspect.getsource(dh).count('\ndef exception_class(') == 1

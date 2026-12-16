"""Generated: the subscription a Claude Code release check runs on, chosen from the origin's ledger, on fakes: no
program, pool, server, network or live run; every reading is synthetic.

Every compatible subscription is read, in declaration order, in one read of the book, by the predicate a running
seat's move at a limit reads. Any unknown allowance refuses, even beside room; all spent refuses; neither claims. The
first with room is taken, never a key, recorded after the claim with a fixed word for each, and kept through launch.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import cli, ship
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification

from .test_claude_qualification import (DIRECT, EVIDENCE_STATE, Transport, room_ledger, run, staged_world,
                                        witnesses)
from .test_claude_qualification_retry import FailingStart, RetryTransport, retry, review

ROOM, SPENT = qualification.ROOM, qualification.SPENT


def declare(world, *names, key=False):
    """The origin's subscriptions, in this declaration order, each with its own empty sign-in folder."""
    pools = {}
    if key:
        pools['paid-key'] = ship.Pool('paid-key', 'anthropic', api_key='synthetic-key-reference')
    for name in names:
        config = world.origin.folder / f'{name}-config'
        config.mkdir(exist_ok=True)
        pools[name] = ship.Pool(name, 'anthropic', config_dir=config)
    world.origin.pools = pools


class Watching(Transport):
    """A transport that reads what the private seat would: the attempt's one choice, through chosen_pool."""

    def __init__(self, world, *, during=None, **options):
        super().__init__(world, **options)
        self.during = during
        self.seen = []

    @contextmanager
    def open(self, candidate, executable):
        if self.during is not None:
            self.during()
        self.seen.append(qualification.chosen_pool(self.world.origin).name)
        with super().open(candidate, executable) as opened:
            yield opened


@pytest.fixture
def world(tmp_path):
    world = staged_world(tmp_path / 'origin')
    declare(world, 'first', 'second')
    return world


def record(folder):
    return json.loads((folder / qualification.SUBSCRIPTION).read_bytes())


def nothing_claimed(world, transport):
    return transport.opened == 0 and not (world.folder / 'started.json').exists() and not (
        world.folder / qualification.SUBSCRIPTION).exists()


def test_a_spent_first_subscription_is_skipped_and_the_choice_is_recorded(world):
    room_ledger(world.origin.runtime, {'first': 1.0, 'second': 0.25})
    transport = Watching(world)
    assert run(world, transport).state == EVIDENCE_STATE
    assert transport.seen == ['second'], 'the private seat runs on the recorded choice'
    assert (world.folder / qualification.SUBSCRIPTION).read_bytes() == qualification.Choice(
        'second', (('first', SPENT), ('second', ROOM))).encoded()
    assert record(world.folder) == {'contract': forms.CONTRACT, 'pool': 'second',
                                    'considered': [['first', 'spent'], ['second', 'room']]}
    assert oct(os.stat(world.folder / qualification.SUBSCRIPTION).st_mode & 0o777) == '0o400'


def test_the_first_with_room_is_taken_in_declaration_order(world):
    room_ledger(world.origin.runtime, {'first': 0.5, 'second': 0.1})
    transport = Watching(world)
    assert run(world, transport).state == EVIDENCE_STATE and transport.seen == ['first']
    assert record(world.folder)['considered'] == [['first', 'room'], ['second', 'room']]


def test_every_subscription_spent_holds_and_spends_no_attempt(world):
    room_ledger(world.origin.runtime, {'first': 1.0, 'second': 1.0})
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALL_SPENT,))
    assert nothing_claimed(world, transport)
    room_ledger(world.origin.runtime, {'second': 0.2})  # a later reading with room: the attempt was never spent
    assert run(world, transport).state == EVIDENCE_STATE and transport.seen == ['second']


def _unknown(world, name, kind):
    if kind == 'stale':  # a complete reading, but older than the service's availability bound
        room_ledger(world.origin.runtime, {name: 0.1}, at=datetime.now(timezone.utc) - timedelta(hours=2))
    # 'unread': no reading of that pool at all


@pytest.mark.parametrize('kind', ['unread', 'stale'])
@pytest.mark.parametrize('order', [('first', 'second'), ('second', 'first')], ids=['unknown-first', 'unknown-last'])
def test_any_unknown_allowance_refuses_even_beside_room(world, order, kind):
    unknown, roomy = order
    _unknown(world, unknown, kind)
    room_ledger(world.origin.runtime, {roomy: 0.1})
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALLOWANCE_UNKNOWN,))
    assert nothing_claimed(world, transport)


def test_unknown_beside_spent_refuses_as_unknown(world):
    room_ledger(world.origin.runtime, {'second': 1.0})
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALLOWANCE_UNKNOWN,))
    assert nothing_claimed(world, transport)


def test_a_key_is_never_chosen_nor_considered(world):
    declare(world, 'first', key=True)
    room_ledger(world.origin.runtime, {'first': 1.0, 'paid-key': 0.0})
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALL_SPENT,))
    assert nothing_claimed(world, transport)
    assert list(qualification._subscriptions(world.origin)) == ['first']


@pytest.mark.parametrize('form', ['absent', 'malformed'])
def test_an_unreadable_ledger_claims_nothing(world, form):
    book = world.origin.runtime / 'ledger.sqlite'
    book.unlink()
    if form == 'malformed':
        book.write_bytes(b'not a database')
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.LEDGER_UNREADABLE,))
    assert nothing_claimed(world, transport)


def test_the_blocked_reading_names_a_seat_and_the_pool(world, monkeypatch):
    """The refusals a seat's move reads: quota.blocked(seat, pool, scope), the seat this check's own."""
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    asked = []
    from quarterdeck import quota

    original = quota.Quotas.blocked

    def blocked(self, seat, pool, *, scope=None):
        asked.append((seat, pool, scope is not None and scope.pool == pool and scope.model is None))
        return original(self, seat, pool, scope=scope)

    monkeypatch.setattr(quota.Quotas, 'blocked', blocked)
    choice = qualification.choose_subscription(world.origin)
    assert choice.pool == 'first' and asked == [(qualification.CHOICE_SEAT, 'first', True),
                                                (qualification.CHOICE_SEAT, 'second', True)]


def _grouped(world, used):
    """Beside an ungrouped weekly window with room, one model group's weekly window, as Claude reports one."""
    room_ledger(world.origin.runtime, {'first': (('7d', 0.1, None), ('fable / 7d', used, 'fable')), 'second': 0.1})


def test_a_grouped_window_with_room_walls_no_model_and_leaves_nothing_unknown(world):
    _grouped(world, 0.7)
    assert qualification.choose_subscription(world.origin) == qualification.Choice(
        'first', (('first', ROOM), ('second', ROOM)))


@pytest.mark.parametrize('kind', ['spent', 'unread'])
def test_a_grouped_window_the_seat_cannot_place_refuses_when_it_could_wall_it(world, kind):
    if kind == 'spent':
        _grouped(world, 1.0)
    else:  # read with room two hours ago, then missing from the current reading
        room_ledger(world.origin.runtime, {'first': (('7d', 0.1, None), ('fable / 7d', 0.2, 'fable'))},
                    at=datetime.now(timezone.utc) - timedelta(hours=2))
        room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALLOWANCE_UNKNOWN,))
    assert nothing_claimed(world, transport)


def test_a_fresh_group_without_a_general_allowance_is_unknown(world):
    room_ledger(world.origin.runtime, {'first': (('fable / 7d', 0.1, 'fable'),), 'second': 0.1})
    with pytest.raises(qualification.NoRoom, match=qualification.ALLOWANCE_UNKNOWN):
        qualification.choose_subscription(world.origin)


def test_room_known_is_read_as_a_seat_reads_it(world, monkeypatch):
    from quarterdeck import quota

    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    monkeypatch.setattr(quota.Quotas, 'room_known', lambda self, pool, *, scope=None: pool != 'first')
    with pytest.raises(qualification.NoRoom, match=qualification.ALLOWANCE_UNKNOWN):
        qualification.choose_subscription(world.origin)


def test_the_choice_is_read_again_under_the_lock_before_the_claim(world, monkeypatch):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    real, calls = qualification._blocked, []

    def blocked(sweep, clock):
        calls.append(1)
        if len(calls) == 2:  # the second read of the sweep: under the lock, after the executable is verified
            room_ledger(world.origin.runtime, {'first': 1.0, 'second': 1.0})
        return real(sweep, clock)

    monkeypatch.setattr(qualification, '_blocked', blocked)
    transport = Watching(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.ALL_SPENT,))
    assert len(calls) == 2 and nothing_claimed(world, transport)


def test_a_change_under_the_lock_to_another_room_is_the_one_recorded(world, monkeypatch):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    real, calls = qualification._blocked, []

    def blocked(sweep, clock):
        calls.append(1)
        if len(calls) == 2:
            room_ledger(world.origin.runtime, {'first': 1.0})
        return real(sweep, clock)

    monkeypatch.setattr(qualification, '_blocked', blocked)
    transport = Watching(world)
    assert run(world, transport).state == EVIDENCE_STATE and transport.seen == ['second']
    assert record(world.folder)['pool'] == 'second'


def test_one_immutable_choice_through_launch_whatever_the_ledger_says_later(world):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    flipped = lambda: room_ledger(world.origin.runtime, {'first': 1.0, 'second': 0.1})  # noqa: E731
    transport = Watching(world, during=flipped)
    assert run(world, transport).state == EVIDENCE_STATE
    assert transport.seen == ['first'] and record(world.folder)['pool'] == 'first'


def _replace_record(world, raw):
    path = world.folder / qualification.SUBSCRIPTION
    path.chmod(0o600)
    if raw is None:
        path.unlink()
    else:
        path.write_bytes(raw)
        path.chmod(0o400)


@pytest.mark.parametrize('change', ['other-pool', 'other-word', 'missing', 'undeclared'])
def test_a_changed_side_file_stops_the_seat_and_never_switches_its_subscription(world, change):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    seen = []

    def during():
        if change == 'other-pool':
            _replace_record(world, qualification.Choice('second', (('first', ROOM), ('second', ROOM))).encoded())
        elif change == 'other-word':
            _replace_record(world, qualification.Choice('first', (('first', SPENT), ('second', ROOM))).encoded())
        elif change == 'missing':
            _replace_record(world, None)
        else:
            world.origin.pools.pop('first')
        try:
            qualification.chosen_pool(world.origin)
        except qualification.Stop as stop:
            seen.append(str(stop))
        else:
            seen.append('chosen')

    transport = Transport(world)
    real = transport.open

    @contextmanager
    def opened(candidate, executable):
        during()
        with real(candidate, executable) as inside:
            yield inside

    run(world, SimpleNamespace(open=opened, world=world))
    assert seen == [qualification.CHOICE_CHANGED]


def test_a_seat_with_no_choice_never_starts():
    with pytest.raises(qualification.Stop, match=qualification.NO_CHOICE):
        qualification.chosen_pool(SimpleNamespace(pools={}))


def test_an_interruption_between_the_two_publications_leaves_no_side_file_before_a_claim(world, monkeypatch):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    real = qualification._publish

    def publish(folder, name, raw):
        if name == 'started.json':
            raise OSError('synthetic: interrupted before the claim')
        return real(folder, name, raw)

    monkeypatch.setattr(qualification, '_publish', publish)
    transport = Watching(world)
    assert run(world, transport).state == 'held'
    assert nothing_claimed(world, transport), 'the choice is published only after a claim'
    monkeypatch.setattr(qualification, '_publish', real)
    assert run(world, transport).state == EVIDENCE_STATE and record(world.folder)['pool'] == 'first'


def test_a_claim_whose_choice_was_never_published_launches_nothing_and_settles(world, monkeypatch):
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})

    def interrupted(folder, choice):
        raise OSError('synthetic: interrupted between the two publications')

    monkeypatch.setattr(qualification, '_record_choice', interrupted)
    transport = Watching(world)
    run(world, transport)
    assert transport.opened == 0 and (world.folder / 'started.json').exists()
    assert not (world.folder / qualification.SUBSCRIPTION).exists()
    settled = qualification._settle_interrupted(world.origin.runtime, world.candidate.sha256)
    assert (settled.state, settled.details) == ('held', ('qualification interrupted',))


# ---- the service and the reviewed paths -----------------------------------------------------------------------------

def test_the_service_spends_no_attempt_while_every_subscription_is_spent(world, monkeypatch):
    from quarterdeck.harness import claude_qualification_seat as seat

    room_ledger(world.origin.runtime, {'first': 1.0, 'second': 1.0})
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses={})
    monkeypatch.setattr(qualification, 'observe_sweep', lambda *_: world.sweep)
    monkeypatch.setattr(seat, 'open_collector', lambda *args, **kwargs: pytest.fail('nothing opens'))
    result = qualification.run_pending(world.origin, clock=lambda: world.now)
    assert result == qualification.Result('held', 'preflight', (qualification.ALL_SPENT,))
    assert qualification.saved_result(world.origin.runtime, world.candidate.sha256) is None
    assert not (world.folder / 'started.json').exists()


@pytest.fixture
def retried(tmp_path):
    """A first attempt held at its zero-input baseline launch, on the origin's two subscriptions."""
    world = staged_world(tmp_path / 'origin')
    declare(world, 'first', 'second')
    room_ledger(world.origin.runtime, {'first': 0.1, 'second': 0.1})
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'worker': SimpleNamespace(role='worker')}
    run(world, FailingStart(world), prior=prior)
    assert record(world.folder)['pool'] == 'first'
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json', '00.json')}
    return world


def test_the_reviewed_retry_chooses_afresh_and_records_its_own_choice(retried):
    room_ledger(retried.origin.runtime, {'first': 1.0})
    transport = RetryTransport(retried)
    assert retry(retried, review(retried), transport).state == EVIDENCE_STATE
    assert record(retried.folder / forms.RETRY_FOLDER) == {
        'contract': forms.CONTRACT, 'pool': 'second', 'considered': [['first', 'spent'], ['second', 'room']]}
    assert record(retried.folder)['pool'] == 'first', "the first attempt's record is its own"


@pytest.mark.parametrize('when', ['entry', 'under-lock'])
def test_the_reviewed_retry_with_every_subscription_spent_claims_nothing(retried, monkeypatch, when):
    if when == 'entry':
        room_ledger(retried.origin.runtime, {'first': 1.0, 'second': 1.0})
    else:
        real, calls = qualification._blocked, []

        def blocked(sweep, clock):
            calls.append(1)
            room_ledger(retried.origin.runtime, {'first': 1.0, 'second': 1.0})
            return real(sweep, clock)
        monkeypatch.setattr(qualification, '_blocked', blocked)
    transport = RetryTransport(retried)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(retried, review(retried), transport)
    assert str(refused.value) == qualification.ALL_SPENT and not refused.value.spent
    assert transport.opened == 0 and not (retried.folder / forms.RETRY_FOLDER / 'started.json').exists()
    assert not (retried.folder / forms.RETRY_FOLDER / qualification.SUBSCRIPTION).exists()


def test_the_command_says_nothing_was_claimed_when_every_subscription_is_spent(retried):
    room_ledger(retried.origin.runtime, {'first': 1.0, 'second': 1.0})
    message = review(retried)
    source = SimpleNamespace(retry=lambda ship, digest, review_id, attempt=2: retry(retried, review_id),
                             RetryRefused=qualification.RetryRefused, EVIDENCE_ONLY=qualification.EVIDENCE_ONLY)
    args = SimpleNamespace(digest=retried.candidate.sha256, review=message)
    said = cli._release_qualify_retry(args, retried.origin, source, 2)
    assert said == f'refused: {qualification.ALL_SPENT}; nothing was claimed or launched' and args.exit_code == 2
    assert not (retried.folder / forms.RETRY_FOLDER / 'started.json').exists()

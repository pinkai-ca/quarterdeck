"""A synthetic engine, clock, release and check worker. No real program, service or card."""

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import (check, check_capacity, cli, daily_live, daily_render, disposable_lease, harness,
                         local_engines, pool_fence, post, release_qualification, render_lend)
from quarterdeck.ship import Pool, SeatSpec, ShipError
from .test_daily_live import NOW, reading
from .test_render_lend import World


def forbidden(*args, **kwargs):
    pytest.fail('unexpected program, paid fallback, or check worker')


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path)
    desk = SeatSpec('desk', 'office', 'desk', 'fake', ())
    paid = replace(world.ship.pool('model'), name='paid', api_key='keys:synthetic', endpoint='https://paid.invalid',
                   start_gate=None, start_gate_card=None)
    world.ship = replace(world.ship, seats={**world.ship.seats, 'desk': desk},
                         pools={'paid': paid, **world.ship.pools, 'sub': Pool('sub', 'openai')})
    world.calls = []
    world.workers = []

    def run(origin, program, root, qd):
        world.calls.append(program)
        return daily_live.CheckRun(program, 0, '')

    monkeypatch.setattr(check_capacity, 'reserve', lambda origin: nullcontext(None))
    world.invoke = daily_live.invoke
    monkeypatch.setattr(daily_live, 'invoke', run)
    monkeypatch.setattr(daily_render, 'subprocess', SimpleNamespace(Popen=forbidden, DEVNULL=daily_render.subprocess.DEVNULL))
    monkeypatch.setattr(check, '_declared_check_pool', forbidden)
    return world


def test_daily_only_defers_an_unused_program_on_its_sole_engine(world, monkeypatch):
    world.start()
    origin = world.ship
    message, failed = daily_live.run(origin, now=NOW, readings=[
        reading('opencode'), reading('pi', working=True), reading('codex')])
    assert not failed and world.calls == ['codex']
    assert 'opencode: not checked: its local model is lent to a render' in message.body.splitlines()
    assert 'pi: used that day; not checked' in message.body
    assert 'codex: not used that day; check passed' in message.body
    assert daily_live.run(origin, now=NOW, readings=[]) == (None, False)
    run = daily_live.one(origin, 'opencode', NOW.date())
    assert run.exit_code == 0 and run.not_tested == check.LENT and run.stopped is run.stopped_class is None
    assert len(daily_render._load(origin.runtime)) == 1

    # End may be a different command after a restart. Neither an unsuccessful restore nor a
    # service restart with a still-held card can spend a pending check.
    world.health = False
    with pytest.raises(ShipError, match='health'):
        world.end(wait=1)
    daily_render.wake(origin)
    assert world.calls == ['codex']
    world.health = True
    monkeypatch.setattr(daily_render.subprocess, 'Popen', lambda args, **kw: world.workers.append(args))
    assert world.end().startswith('restored:')
    assert world.state() is None and len(world.workers) == 1
    assert world.workers[0][-2] == str(origin.folder)
    # The first worker died before claiming. The engine watch resumes once, at startup.
    watch = local_engines.Watch(SimpleNamespace(ship=origin, log=forbidden))
    monkeypatch.setattr(local_engines, 'look', lambda *args, **kw: watch.stopping.set())
    watch.run()
    assert len(world.workers) == 2
    for args in world.workers:
        daily_render.resume(origin, args[-1])
    assert world.calls == ['codex', 'opencode']
    with pytest.raises(ShipError, match='no matching'):
        world.end()
    daily_render.wake(origin)
    assert len(world.workers) == 2
    reports = post.Store(origin.runtime).all()
    assert len(reports) == 2
    followup, = [r for r in reports if r.id != message.id]
    assert followup.subject == 'Daily live test after render' and followup.to == 'desk'
    assert 'opencode: deferred until the render ended; check passed' in followup.body
    assert daily_live.last_reported(origin) == (NOW.date(), message.id)


@pytest.mark.parametrize('state', ['absent', 'unreadable', 'second', 'different'])
def test_no_inferred_or_substituted_pool(world, state):
    if state != 'absent':
        world.start()
    origin = world.ship
    if state == 'unreadable':
        (origin.runtime / render_lend.FILE).write_text('not a lend')
    if state == 'second':
        other = Pool('second', 'local', endpoint='http://127.0.0.1:9000/v1')
        origin = replace(origin, pools={**origin.pools, 'second': other})
    if state == 'different':
        origin = replace(origin, pools={'elsewhere': Pool('elsewhere', 'local', endpoint='http://127.0.0.1:9000')})
    pool, reason = check.check_pool(origin, harness.get('opencode'))
    assert reason is None and pool.name == ('elsewhere' if state == 'different' else 'model')
    assert daily_live.one(origin, 'opencode', NOW.date()).exit_code == 0
    assert world.calls == ['opencode'] and not daily_render._load(origin.runtime)


def test_explicit_check_never_pays_or_proves_a_version(world, monkeypatch):
    world.start()
    origin = world.ship
    monkeypatch.setattr(pool_fence, 'require', lambda *args: None)
    monkeypatch.setattr(disposable_lease, 'admit', lambda *args: None)
    monkeypatch.setattr(cli, 'load_ship', lambda args: origin)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: None)
    monkeypatch.setattr(check.check_outcome, 'publish', forbidden)
    monkeypatch.setattr(check, 'temporary_seat', forbidden)
    monkeypatch.setattr(check, '_version_in_runtime', forbidden)
    args = cli.build_parser().parse_args(['check', 'opencode'])
    assert cli.cmd_check(args) == ['NOTE  opencode · ' + check.LENT]
    assert args.exit_code == 0 and not daily_render._load(origin.runtime)
    run = world.invoke(origin, 'opencode', None, stopped_at=forbidden)
    assert run.exit_code == 0 and run.not_tested == check.LENT and run.stopped is run.stopped_class is None
    assert check._check(origin, 'opencode', None, harness.get('opencode')) == (
        [check.Notice('opencode', True, check.LENT)], None)


@pytest.mark.parametrize('pool', [None, 'model'])
def test_qualification_held_before_any_claim(world, monkeypatch, pool):
    world.start()
    monkeypatch.setattr(release_qualification, '_campaign', forbidden)
    with pytest.raises(release_qualification.Held, match=check.LENT):
        release_qualification._run(world.ship, None, SimpleNamespace(program='opencode'), 'synthetic',
                                   ('case',), forbidden, pool=pool, consume=forbidden)
    assert not daily_render._load(world.ship.runtime)


def test_two_programs_claimed_separately_and_a_changed_route_does_not_spend(world, monkeypatch):
    world.start()
    origin = world.ship
    for program in ('opencode', 'pi'):
        assert daily_live.one(origin, program, NOW.date()).not_tested == check.LENT
    monkeypatch.setattr(daily_render, 'wake', lambda ship: None)
    world.end()

    def check_once(ship, program, root, qd):
        world.calls.append(program)
        assert [row.program for row in daily_render._load(origin.runtime)] == ['pi']
        raise SystemExit  # cut after claim

    monkeypatch.setattr(daily_live, 'invoke', check_once)
    with pytest.raises(SystemExit):
        daily_render.resume(origin, 'synthetic')
    changed = replace(origin, pools={'other': Pool('other', 'local', endpoint='http://127.0.0.1:9100')})
    daily_render.resume(changed, 'synthetic')
    daily_render.resume(origin, 'synthetic')
    assert world.calls == ['opencode']
    report, = post.Store(origin.runtime).all()
    assert 'pi: not tested: the declared check pool changed' in report.body


def test_lend_during_capacity_check_and_a_busy_slot_on_return(world, monkeypatch):
    def reserve(origin):
        world.start()
        return nullcontext(None)

    monkeypatch.setattr(check_capacity, 'reserve', reserve)
    run = daily_live.one(world.ship, 'pi', NOW.date())
    assert run.not_tested == check.LENT and run.exit_code == 0
    monkeypatch.setattr(check_capacity, 'reserve', lambda origin: nullcontext(check_capacity.BUSY))

    def lost(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(daily_render.subprocess, 'Popen', lost)
    assert 'deferred daily check could not start' in world.end()
    assert world.state() is None and daily_render._load(world.ship.runtime)[0].ready
    daily_render.resume(world.ship, 'synthetic')
    report, = post.Store(world.ship.runtime).all()
    assert check_capacity.BUSY in report.body and not world.calls


def test_abandoned_drain_does_not_authorize_a_check(world):
    def not_idle(origin, binding):
        assert daily_live.one(origin, 'pi', NOW.date()).not_tested == check.LENT
        return False

    world.idle = not_idle
    with pytest.raises(ShipError, match='orders'):
        world.start(wait=1)
    assert world.state() is None and not daily_render._load(world.ship.runtime)
    assert not world.calls


def test_unreadable_pending_queue_never_holds_delivery_or_authorizes_a_launch(world):
    world.start()
    assert daily_live.one(world.ship, 'pi', NOW.date()).not_tested == check.LENT
    queue = world.ship.runtime / daily_render.FILE
    queue.write_text('incomplete')
    result = world.end()
    assert result.startswith('restored:') and 'deferred daily checks unreadable or not saved' in result
    assert world.state() is None and queue.read_text() == 'incomplete' and not world.calls

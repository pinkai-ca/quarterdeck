"""Ordinary recovery of a generated crew seat, through selection and the admitted end check."""

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, post, request_queue, start_attempt
from quarterdeck.service import Service
from .test_restart_input_proof import direct_fresh, lifecycle_request, saved_fresh_files, stand_in

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def crew(tmp_path, monkeypatch):
    return stand_in(tmp_path, monkeypatch, threshold=True)


def fresh(r, monkeypatch, route):
    if route == 'direct':
        return direct_fresh(r)()
    path = request_queue.enqueue(r.ship.runtime, 'relaunch', dict(seat='worker', resume=False,
                                 origin=request_queue.launch_binding(r.seat)))
    service = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(service, 'seat', lambda _: r.seat)
    try:
        service.requests()
        return path.with_suffix('.done').read_text()
    finally:
        service.ledger.close()


@pytest.mark.parametrize('route', ['direct', 'queued'])
@pytest.mark.parametrize('bad', ['{', '{}'])
def test_unreadable_or_invalid_journal_is_retained_and_named(crew, monkeypatch, route, bad):
    path = compaction.path(crew.ship.runtime, 'worker')
    path.write_text(bad)
    assert 'compaction journal cannot be read' in fresh(crew, monkeypatch, route)
    assert path.read_text() == bad
    assert crew.live['killed'] == ['%1'] and len(crew.launches) == 1


def change_before_check(crew, monkeypatch, late, change):
    if not late:
        change()
        return
    admit = crew.seat._admit_transition

    def before_admission():
        monkeypatch.setattr(crew.seat, '_admit_transition', admit)
        change()
        admit()

    monkeypatch.setattr(crew.seat, '_admit_transition', before_admission)


def missing_reply_hold(crew, store, request):
    reply = store.new('order', 'worker', 'worker', 'Synthetic handoff', re=request.id)
    hold = delivery_hold.arm(crew.ship.runtime, store, reply, request, owner='compaction',
                             operator='operator', now=post.now())
    assert hold is not None
    (store.dir / f'{reply.id}.json').unlink()
    return reply, hold


@pytest.mark.parametrize('late', [False, True])
@pytest.mark.parametrize('evidence', ['open', 'legacy', 'missing'])
def test_unreadable_journal_stops_before_retirement(crew, monkeypatch, evidence, late):
    runtime = crew.ship.runtime
    store = post.Store(runtime)
    body = compaction.LEGACY_THRESHOLD_BODY if evidence == 'legacy' else compaction.THRESHOLD_BODY
    request = store.new('order', post.SHIP, 'worker', body)
    compaction.path(runtime, 'worker').write_text('{')
    launch = crew.seat.launched()
    observed = []

    def publish():
        if evidence == 'missing':
            reply, _ = missing_reply_hold(crew, store, request)
        else:
            reply = store.new('order', 'worker', 'worker', 'Synthetic reply', re=request.id)
            assert delivery_hold.load(runtime, 'worker') is None
        observed.append((reply.short, saved_fresh_files(crew)))

    change_before_check(crew, monkeypatch, late, publish)
    with pytest.raises(end_proof.Held, match='compaction journal cannot be read') as held:
        direct_fresh(crew)()
    [(reply, before)] = observed
    assert reply in str(held.value) and saved_fresh_files(crew) == before
    assert crew.seat.launched() == launch and not crew.live['killed'] and not crew.launches


def test_unreadable_journal_with_only_an_earlier_launch_hold(crew):
    runtime = crew.ship.runtime
    store = post.Store(runtime)
    request = store.new('order', post.SHIP, 'worker', compaction.THRESHOLD_BODY)
    compaction.path(runtime, 'worker').write_text('{')
    _, hold = missing_reply_hold(crew, store, request)
    hold['launch']['pid'] += 1
    delivery_hold.save(runtime, 'worker', hold)
    assert 'compaction journal cannot be read' in direct_fresh(crew)()
    assert crew.live['killed'] == ['%1'] and len(crew.launches) == 1


def prepare(r, *, attested=False):
    store = post.Store(r.ship.runtime)
    request = lifecycle_request(r, store)
    data = compaction.load(r.ship.runtime, 'worker')
    missing = 'ord-never-published'
    data.update(source_launch=compaction.launch_key(r.seat), reserved=missing)
    if attested:
        report = store.prepare('report', 'worker', post.SHIP,
                               compaction.ATTESTATION_BODY.format(request=request.id, handoff=missing),
                               re=request.id)
        data['attestation'] = dict(revision='one', binding={}, report=report.to_json())
    else:
        data['ready'] = dict(handoff=missing)
    compaction.save(r.ship.runtime, 'worker', data)
    return request


@pytest.mark.parametrize('route', ['direct', 'queued'])
@pytest.mark.parametrize('attested', [False, True])
def test_only_a_reservation_or_a_reply_to_an_older_request(crew, monkeypatch, route, attested):
    # The stand-in has only a launch file. Give retirement its matching start decision so carriage can
    # identify the ending launch after that file goes and distinguish the earlier request.
    trusted, launch = crew.seat.trusted, crew.seat.launched()
    attempt = start_attempt.begin(trusted, 'worker', server=None, copy=None)
    attempt.decide(start_attempt.GO, dict(launch=start_attempt.launch_digest(trusted), pane=launch.pane,
                                          pid=launch.pid, start=launch.start, at=launch.at,
                                          boot=start_attempt.boot_id()))
    store = post.Store(crew.ship.runtime)
    older = store.new('order', post.SHIP, 'worker', compaction.THRESHOLD_BODY)
    store.new('order', 'worker', 'worker', 'Earlier handoff', re=older.id)
    request = prepare(crew, attested=attested)
    # The successor prunes settled attempts once it has its own go. Check the identity when carriage uses it.
    carriage = crew.seat._launch_carriage
    retired = []

    def at_carriage(resume_id):
        retired.append(attempt.retired())
        return carriage(resume_id)

    monkeypatch.setattr(crew.seat, '_launch_carriage', at_carriage)
    proof = fresh(crew, monkeypatch, route)
    assert f'no reply posted to its compaction request {request.short}' in proof
    [mark] = retired
    assert mark is not None and mark['identity'] == [launch.pane, launch.pid, launch.start, launch.at]
    data = compaction.load(crew.ship.runtime, 'worker')
    assert data['reserved'] is data['ready'] is data['attestation'] is None
    assert crew.live['killed'] == ['%1'] and len(crew.launches) == 1


def test_notice_comes_from_the_admitted_check(crew, monkeypatch):
    prepare(crew)
    observe = crew.seat._observe_selection
    path = compaction.path(crew.ship.runtime, 'worker')

    def damage(*args, **kwargs):
        assert post.admission_owner(crew.ship.runtime, 'worker') is not None
        path.write_text('{')
        return observe(*args, **kwargs)

    monkeypatch.setattr(crew.seat, '_observe_selection', damage)
    proof = direct_fresh(crew)()
    assert 'compaction journal cannot be read' in proof and 'Readiness cleared' not in proof
    assert path.read_text() == '{' and len(crew.launches) == 1


def test_no_reply_does_not_lift_the_ordinary_input_check(crew):
    prepare(crew)
    before = saved_fresh_files(crew)
    crew.source.queued('Generated waiting input')
    with pytest.raises(end_proof.Held, match='Input is waiting'):
        crew.seat.fresh()
    assert saved_fresh_files(crew) == before and not crew.live['killed']


@pytest.mark.parametrize('late', [False, True])
@pytest.mark.parametrize('change', ['reply', 'claim'])
def test_unproved_post_or_claim_holds_even_after_selection(crew, monkeypatch, change, late):
    runtime = crew.ship.runtime
    request = prepare(crew)
    observed = []

    def change_state():
        data = compaction.load(runtime, 'worker')
        if change == 'reply':
            store = post.Store(runtime)
            reply = store.new('order', 'worker', 'worker', 'Unproved handoff', re=request.id)
            assert reply.id != data['reserved']
            # Preserve the stale reservation so only the actual post can identify this reply.
            reason = f'its reply {reply.short} to its compaction request {request.short}'
        else:
            data['transition'] = dict(handoff=data['reserved'], generation=data['generation'])
            reason = 'claimed or unresolved'
        compaction.save(runtime, 'worker', data)
        observed.append((reason, saved_fresh_files(crew)))

    change_before_check(crew, monkeypatch, late, change_state)
    with pytest.raises(end_proof.Held) as held:
        direct_fresh(crew)()
    [(reason, before)] = observed
    assert reason in str(held.value) and saved_fresh_files(crew) == before
    assert not crew.live['killed'] and not crew.launches

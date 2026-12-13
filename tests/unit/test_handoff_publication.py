"""The posting command waits for admission of its own threshold reply, in its own open turn."""

import pytest

from quarterdeck import cli, compaction, delivery_hold, post
from quarterdeck.ship import ShipError

from .test_compaction_reply_carriage import opening, relaunched, split_down, ticking  # noqa: F401
from .test_delivery_hold import handoff, held, state, world  # noqa: F401
from .test_restart_input_proof import ship_with

pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'ticking')
UNCONFIRMED = 'publication unconfirmed: post the handoff again or report'


@pytest.fixture
def posting(held, monkeypatch):
    w = held
    ship = w.svc.ship
    ship_with(ship.folder, w.program, 'anthropic' if w.program == 'claude' else 'openai', threshold=True)
    monkeypatch.setenv('QD_SEAT', w.seat.name)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    clock = [0.0]
    monkeypatch.setattr(delivery_hold, 'monotonic', lambda: clock[0])

    def publish(seconds):
        clock[0] += seconds
        if w.before:
            w.before()
        with post.reading_pass(fresh=True):
            post.file_drops(post.Store(ship.runtime), ship)
        if w.after:
            w.after()

    monkeypatch.setattr(delivery_hold, 'sleep', publish)
    w.before = w.after = None

    def send(body, marked=False, request=w.request):
        args = ['post', 'order', '--to', w.seat.name, '--re', request.short]
        if marked:
            args.append('--handoff')
        return cli.cmd_post(cli.build_parser().parse_args([*args, body]))

    w.send = send
    return w


@pytest.mark.parametrize('marked', (False, True))
@pytest.mark.parametrize('repeat', (False, True))
def test_confirmation_and_split_carriage(posting, marked, repeat):
    w = posting
    body = 'Synthetic final notes'
    if repeat:
        assert 'published' in w.send(body, marked=not marked)
        previous = state(w)
    with post.reading_pass(store=w.svc.store):
        w.svc.store.all()  # a caller's old view cannot answer the confirmation
        result = w.send(body, marked)
    current = state(w)
    evidence = current.get('publication', current)
    message = w.svc.store.get(evidence['handoff'])
    if repeat:
        assert message.id != previous['handoff'] and current['until'] == previous['until']
    assert message.body == body and post.marked_handoff(w.svc.runtime, message) == marked
    assert w.request.id in result and 'same turn' in result and 'only if no protected work is open' in result
    assert result.splitlines()[-2:] == [f'Handoff: {message.id}', 'Protected work: none open']
    assert not any(m.kind == 'report' for m in w.svc.store.replies(w.request))
    assert 'clear_report' not in evidence
    w.source[0].result()
    w.source[0].finish()
    split_down(w)
    text, carried = opening(w)
    assert body in text and message.id in carried


def test_timeout_and_late_admission_cannot_borrow_the_prior_confirmation(posting, monkeypatch):
    w = posting
    old = handoff(w)
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    assert w.send('Later synthetic notes') == UNCONFIRMED
    assert state(w)['handoff'] == old.id
    w.source[0].result()
    w.source[0].finish()
    post.file_drops(w.svc.store, w.svc.ship)
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] != old.id
    assert 'publication' not in state(w)
    split_down(w)
    with pytest.raises(ShipError, match='not proved'):
        opening(w)


@pytest.mark.parametrize('case', ['no proof', 'closed before', 'new turn', 'new launch', 'superseded', 'released'])
def test_no_clearance_on_missing_or_stale_evidence(posting, monkeypatch, case):
    w = posting

    def finish():
        w.source[0].result()
        w.source[0].finish()

    def next_turn():
        finish()
        w.source[0].begin('Synthetic next input')
        w.source[0].call()

    if case == 'no proof':
        monkeypatch.setattr(delivery_hold, 'prove', lambda *args: None)
    elif case == 'closed before':
        def close():
            w.before = None
            finish()
        w.before = close
    elif case == 'new turn':
        w.after = next_turn
    elif case == 'new launch':
        w.after = lambda: relaunched(w)
    elif case == 'superseded':
        def replace():
            w.after = None
            handoff(w)
        w.after = replace
    else:
        w.after = lambda: compaction.disarm(w.seat, 'Synthetic cancellation')
    assert w.send('Synthetic handoff', marked=True) == UNCONFIRMED


def test_other_self_reply_keeps_the_ordinary_post_result(posting, monkeypatch):
    w = posting
    other = w.svc.store.new('order', 'someone', w.seat.name, 'Synthetic ordinary order')
    monkeypatch.setattr(delivery_hold, 'sleep', lambda seconds: pytest.fail('waited for an unrelated post'))
    assert 'Nothing more to do' in w.send('Ordinary synthetic answer', request=other)


def test_reservation_replaced_while_rejoining_cannot_confirm(posting, monkeypatch):
    w = posting
    original = delivery_hold.open_turn

    def replace_during_read(seat):
        turn = original(seat)
        handoff(w, proof=False)
        return turn

    w.after = lambda: monkeypatch.setattr(delivery_hold, 'open_turn', replace_during_read)
    assert w.send('Synthetic handoff') == UNCONFIRMED
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] != state(w)['handoff']

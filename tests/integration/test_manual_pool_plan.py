"""Manual choice, temporary override and real after-order restart on a private drydock."""

from datetime import timedelta

import pytest

from quarterdeck import ledger, post, quota, ship as shipmod
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.seat import Seat
from quarterdeck.start_gate import LIMIT_SECONDS
from .test_service import qd, ship  # noqa: F401
from .waiting import decided, posted_short, wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
WORKER = 'worker-1'
# Safety only: the start gate's own limit. Each wait returns when its event arrives.
_LAUNCH_SAFETY = LIMIT_SECONDS


def _wait_phase(phase, predicate):
    """wait_for, named by the missing event. The predicate's own value is the result."""
    try:
        return wait_for(predicate, _LAUNCH_SAFETY)
    except AssertionError as missed:
        raise AssertionError(f'{phase}: {missed}') from missed


@pytest.mark.parametrize('how', ['set', 'up'])
def test_saved_choice_through_boot_order_and_override(ship, tmux, capsys, how):
    second = 'spare' if how == 'set' else dict(pool='spare', harness='fake', model='fake-1')
    text = ship.file.read_text() + '\n[pools.spare]\nprovider="synthetic"\n'
    ship.file.write_text(shipmod.edit(text, f'seats.{WORKER}', 'pool', ['fake', second]))
    ship = shipmod.load(ship.folder)

    def current():
        return Seat(ship, ship.seat(WORKER), tmux)

    now = post.now()
    with ledger.Ledger(ship.runtime / 'ledger.sqlite') as book:
        for name in ('fake', 'spare'):
            book.record_usage(name, Usage((Window('5h', 0.2, now + timedelta(hours=1)),), now))
            assert book.usage_known(name) and quota.cached_open(ship, book, name, current())
    before = ship.file.read_bytes()
    if how == 'set':
        assert 'saved for later starts' in qd(capsys, 'set', WORKER, 'pool=spare')
        assert 'saved pool spare' in qd(capsys, 'status')
        qd(capsys, 'up', WORKER)
    else:
        assert 'saved pool spare' in qd(capsys, 'up', WORKER, '--pool', 'spare')
    assert current().launched().pool == 'spare'
    qd(capsys, 'down', WORKER)
    assert ship.file.read_bytes() == before
    qd(capsys, 'set', WORKER, 'persona=Navigator')
    assert 'its saved manual choice' in qd(capsys, 'up')
    first = current().launched()
    assert first.pool == 'spare'
    with ledger.Ledger.reading(ship.runtime / 'ledger.sqlite') as book:
        assert book.usage_known('fake') and quota.cached_open(ship, book, 'fake', current())
    posted = qd(capsys, 'post', 'order', '--to', WORKER, 'Report this order.\n$ qd post report --re {this} done')
    store = post.Store(ship.runtime)
    order = store.get(posted_short(posted))
    # closing_report returns the addressee's report, or None. The posted word is "done".
    report = _wait_phase('closing report', lambda: store.closing_report(order))
    assert report.body == 'done'
    fresh = _wait_phase('fresh launch', lambda: (launch := decided(current)) and launch.at != first.at and launch)
    assert (fresh.pane, fresh.pid, fresh.start) != (first.pane, first.pid, first.start)
    assert fresh.pool == 'spare' and fresh.resume is None
    assert 'saved pool spare' in qd(capsys, 'watch', WORKER)
    qd(capsys, 'down', WORKER)
    assert 'this launch only' in qd(capsys, 'up', WORKER, '--pool-once', 'fake')
    assert current().launched().pool == current().pool.name == 'fake'
    assert 'pool fake for this launch only, saved pool spare' in qd(capsys, 'status')
    qd(capsys, 'down', WORKER)
    qd(capsys, 'up', WORKER)
    assert current().launched().pool == 'spare'
    qd(capsys, 'down', WORKER)
    qd(capsys, 'up', WORKER, '--pool', 'fake')
    assert current().launched().pool == 'fake'
    assert 'saved pool fake' in qd(capsys, 'watch', WORKER)

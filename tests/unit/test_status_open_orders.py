"""Status shows only named fields of an open order, never its body: in the reading and its JSON, the service's saved
and served readings, the plain table and the site's seat cards; and a saved reading that holds more is refused.

Made-up messages only, each body carrying a random mark. A check is reduced to a yes or no before it is asserted, and
a failure says only a fixed word, never the output it looked at."""

import dataclasses
import importlib.util
import json
from pathlib import Path
import secrets
from types import SimpleNamespace
import time

import pytest

from quarterdeck import cli, output, post, presentation, servicectl, ship as shipmod, status_snapshot, watch


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FIELDS = {'id', 'short', 'sender', 'to', 'at', 'subject'}
ROOT = Path(__file__).resolve().parents[2]


def shows(mark: str, value) -> bool:
    text = value if isinstance(value, str) else json.dumps(output.value(value), default=str)
    return mark in text


def exact(orders) -> bool:
    return bool(orders) and all(isinstance(order, dict) and set(order) == FIELDS for order in orders)


@pytest.fixture
def ship_with_order(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    ship = shipmod.load(tmp_path)
    ship.runtime.mkdir()
    mark = 'synthetic-mark-' + secrets.token_hex(16)
    order = post.Store(ship.runtime).new('order', 'issuer', 'recipient', f'Made-up body {mark}',
                                         subject='A made-up subject')
    lock = servicectl.acquire_lock(ship.runtime)
    servicectl.write_heartbeat(ship.runtime)
    servicectl.write_pass(ship.runtime, 'pass')
    clock = [time.time_ns(), time.monotonic_ns()]
    monkeypatch.setattr(status_snapshot, 'time', SimpleNamespace(time_ns=lambda: clock[0], monotonic_ns=lambda: clock[1]))
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: SimpleNamespace())

    def publish(reading):
        status_snapshot.publish(ship, reading, wall=clock[0], monotonic=clock[1],
                                framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
    try:
        yield SimpleNamespace(ship=ship, mark=mark, order=order, publish=publish)
    finally:
        lock.close()


def test_the_named_fields_are_the_reading_s_own_list():
    named = {field.name for field in dataclasses.fields(watch.OpenOrder)}
    same = named == FIELDS == set(watch.OPEN_ORDER_FIELDS)
    assert same, 'FIELDS-DIFFER'


def test_the_reading_its_json_and_the_table_hold_no_body(ship_with_order):
    w = ship_with_order
    reading = watch.status_reading(w.ship, SimpleNamespace())
    orders = output.value(reading)['open_orders']
    named, leaked = exact(orders), shows(w.mark, reading)
    assert named, 'FIELDS-DIFFER'
    assert not leaked, 'BODY-SHOWN'
    labelled = status_snapshot.labelled(reading, 'cold', time.time_ns())
    leaked = shows(w.mark, labelled)
    assert not leaked, 'BODY-SHOWN'
    table = '\n'.join(watch.render_table(reading))
    kept, leaked = 'A made-up subject' in table and w.order.short in table, shows(w.mark, table)
    assert kept, 'TABLE-CHANGED'
    assert not leaked, 'BODY-SHOWN'


def test_the_saved_and_served_readings_hold_no_body(ship_with_order, capsys):
    w = ship_with_order
    w.publish(watch.status_reading(w.ship, SimpleNamespace()))
    saved = status_snapshot.path(w.ship.runtime).read_text()
    leaked = shows(w.mark, saved)
    assert not leaked, 'BODY-SHOWN'
    served = status_snapshot.served(w.ship)
    present = served is not None
    assert present, 'NOT-SERVED'
    named, leaked = exact(served['open_orders']), shows(w.mark, served)
    assert named, 'FIELDS-DIFFER'
    assert not leaked, 'BODY-SHOWN'
    assert cli.main(['--json', 'status']) == 0
    printed = capsys.readouterr()
    leaked = shows(w.mark, printed.out) or shows(w.mark, printed.err)
    assert not leaked, 'BODY-SHOWN'
    public = status_snapshot.path(w.ship.runtime, status_snapshot.PUBLIC)
    leaked = public.exists() and shows(w.mark, public.read_text())
    assert not leaked, 'BODY-SHOWN'


@pytest.mark.parametrize('form', ['whole message', 'one more field'])
def test_a_saved_reading_with_more_than_the_named_fields_is_not_served(ship_with_order, form):
    """An older service saved whole messages: a new reader refuses that reading instead of passing its body on."""
    w = ship_with_order
    w.publish(watch.status_reading(w.ship, SimpleNamespace()))
    document = json.loads(status_snapshot.path(w.ship.runtime).read_text())
    if form == 'whole message':
        document['reading']['open_orders'] = [output.value(w.order)]
    else:
        document['reading']['open_orders'][0]['body'] = f'Made-up body {w.mark}'
    status_snapshot._write(w.ship.runtime, status_snapshot.NAME, document)
    refused = status_snapshot.served(w.ship) is None
    assert refused, 'OLD-FORM-SERVED'


def test_a_reading_with_whole_messages_is_never_published(ship_with_order):
    w = ship_with_order
    reading = watch.status_reading(w.ship, SimpleNamespace())
    w.publish({**reading, 'open_orders': [w.order]})
    saved = status_snapshot.path(w.ship.runtime)
    leaked = saved.exists() and shows(w.mark, saved.read_text())
    assert not leaked, 'BODY-SHOWN'


def test_the_site_s_seat_cards_show_no_body(ship_with_order):
    w = ship_with_order
    spec = importlib.util.spec_from_file_location('seat_cards', ROOT / 'dashboard' / 'seat_cards.py')
    cards = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cards)
    reading = output.value(watch.status_reading(w.ship, SimpleNamespace()))
    page = cards.page(w.ship, reading)
    leaked = shows(w.mark, page)
    assert not leaked, 'BODY-SHOWN'

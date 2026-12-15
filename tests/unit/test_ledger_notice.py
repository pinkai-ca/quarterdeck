"""A local notice says what is missing without changing any ledger figures."""

import json

import pytest

from quarterdeck import cli, doctor, ledger_notice, retry_caller
from quarterdeck.drill import Check
from quarterdeck.ledger import Ledger
from quarterdeck.ship import load

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
SUMMARY = '9 turns through 4 May known missing from the ledger; held for a later correction'
LABELS = 'record 1 (worker-1) · 6, record 2 · 3'
FILE = ('ledger-notice', '--through', '2024-05-04', '--turns', '9', '--record', '6:worker-1', '--record', '3')


@pytest.fixture
def command(drydock, capsys, monkeypatch):
    for key in ('QD_SHIP', 'QD_SEAT', 'QD_TMUX_SOCKET'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: retry_caller.Caller('sample', 'fixture'))

    def run(*args, expected=0):
        code = cli.main(['--ship', str(drydock), *args])
        result = capsys.readouterr()
        if expected is not None:
            assert code == expected, result
        return result.err if code == 2 else result.out
    return run


def test_filing_is_local_immutable_and_separate_from_the_book(command, drydock):
    runtime = drydock / 'runtime'
    book = runtime / 'ledger.sqlite'
    assert 'ledger_notice' not in json.loads(command('ledger', '--json'))
    assert 'ledger notice' not in command('doctor', expected=None)
    assert SUMMARY in command(*FILE)
    saved = runtime / ledger_notice.NAME
    assert saved.read_bytes() == b'2024-05-04\n9\n6:worker-1\n3\n'
    original = saved.stat()
    assert SUMMARY in command(*FILE)
    for changed in ('4', '6:worker-1', '3:worker-1'):
        command(*FILE[:-1], changed, expected=2)
    command(*FILE, '--turns', '9', expected=2)
    command(*FILE, '--through', '2024-05-04', expected=2)
    assert 'different ledger notice' in command(*FILE[:2], '2024-05-03', *FILE[3:], expected=2)
    assert (saved.stat().st_ino, saved.stat().st_mtime_ns) == (original.st_ino, original.st_mtime_ns)
    assert command('ledger').splitlines()[-2:] == [SUMMARY, LABELS]
    assert not book.exists()


def test_anonymous_counts_stay_visible_if_the_named_seat_leaves(command, drydock):
    command(*FILE)
    ship = load(drydock)
    del ship.seats['worker-1']
    assert ledger_notice.lines(ledger_notice.read(ship)) == [SUMMARY, 'record 1 · 6, record 2 · 3']


def test_readings_leave_recorded_turns_alone(command, drydock):
    path = drydock / 'runtime' / 'ledger.sqlite'
    with Ledger(path) as book:
        book.db.execute("INSERT INTO turns (record, turn, seat, pool, order_id, tool_calls) "
                        "VALUES ('sample', 1, 'worker-1', 'fake', '', 0)")
        book.db.commit()
    before = path.read_bytes(), path.stat().st_mtime_ns
    command(*FILE)
    for options in [(), ('--tools',), ('--by', 'order'), ('--by', 'pool'), ('--by', 'seat')]:
        assert command('ledger', *options).splitlines()[-2:] == [SUMMARY, LABELS]
    data = json.loads(command('ledger', '--json', '--by', 'seat'))
    assert [row['turns'] for row in data['rows']] == [1]
    assert data['ledger_notice'] == dict(through='2024-05-04', turns=9, records=[
        dict(label='record 1', turns=6, seat='worker-1'), dict(label='record 2', turns=3)])
    assert 'PASS  ledger notice · ' + SUMMARY + ' · ' + LABELS in command('doctor', expected=None).splitlines()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.mark.parametrize('day,total,item', [
    ('2023-02-29', '2', '2'), ('20240504', '2', '2'), ('9999-01-01', '2', '2'),
    ('2024-05-04', '0', '0'), ('2024-05-04', '2', '1'), ('2024-05-04', '02', '2'),
    ('2024-05-04', '2', '1\n1'), ('2024-05-04', '2', '2:'),
    ('2024-05-04', '2', '2:desk'), ('2024-05-04', '2', '2:sample/folder'),
    ('2024-05-04', '2', '2:undeclared'),
])
def test_invalid_input_files_nothing(command, drydock, day, total, item):
    refusal = command('ledger-notice', '--through', day, '--turns', total, '--record', item, expected=2)
    assert 'sample/folder' not in refusal and 'undeclared' not in refusal
    assert not (drydock / 'runtime' / ledger_notice.NAME).exists()


@pytest.mark.parametrize('payload', [None, b'2024-05-04\n9\n6\n', b'sample/folder\n', b'\xff'])
def test_unreadable_is_visible_and_never_replaced(command, drydock, payload):
    path = drydock / 'runtime' / ledger_notice.NAME
    path.parent.mkdir(exist_ok=True)
    if payload is None:
        path.mkdir()
    else:
        path.write_bytes(payload)
    assert command('ledger').splitlines()[-1] == 'ledger notice unreadable'
    assert json.loads(command('ledger', '--json'))['ledger_notice'] == {'error': 'ledger notice unreadable'}
    assert 'FAIL  ledger notice · ledger notice unreadable' in command('doctor', expected=None).splitlines()
    assert 'sample/folder' not in command(*FILE, expected=2)
    assert path.is_dir() if payload is None else path.read_bytes() == payload


def test_an_unreadable_notice_cannot_be_handed_to_a_repair_seat(command, monkeypatch):
    failed = Check(doctor.NOTICE, False, ledger_notice.UNREADABLE)
    monkeypatch.setattr(doctor, 'checks', lambda ship: [failed])
    monkeypatch.setattr(doctor, 'fix', lambda *args: pytest.fail('notice sent for repair'))
    assert command('doctor', '--fix', expected=1).splitlines() == [str(failed)]

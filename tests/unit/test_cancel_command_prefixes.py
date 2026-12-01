"""What every beginning of a printed cancel command does if it is copied short: stand-ins that record the act.

The real parser, cmd_restart and relaunch run; a relaunch is recorded and stopped before it could start, and a
cancellation runs on stand-in request files. No real ship, seat, request or service is used.
"""
import re
from types import SimpleNamespace

import pytest

from quarterdeck import cli, request_queue, tended_access
from quarterdeck.ship import ShipError

SEATS = {'worker': False, 'desk': True, 'other': False}  # name: in a person's session


class Relaunched(Exception):
    pass


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    acts = []
    state = SimpleNamespace(default=tmp_path, acts=acts, runtime=tmp_path)

    def seat(name):
        if name not in SEATS:
            raise ShipError(f'no seat {name!r}')
        return SimpleNamespace(name=name, human=SEATS[name])
    ship = SimpleNamespace(runtime=tmp_path, folder=tmp_path, operator='operator', seat=seat)

    def find(named):
        if named is None and state.default is None:
            raise ShipError('no ship named, QD_SHIP is not set and there is no default ship')
        return tmp_path
    monkeypatch.setattr(cli.shipmod, 'find', find)
    monkeypatch.setattr(cli.shipmod, 'load', lambda folder: ship)

    def relaunch_point(ship, name, **kwargs):
        acts.append(f'RELAUNCH {name}')
        raise Relaunched(name)
    monkeypatch.setattr(cli, 'seat_of', relaunch_point)
    real_cancel = request_queue.cancel

    def cancel(runtime, name, identifier=None):
        acts.append(f'CANCEL {name} {identifier or "every pending relaunch"}')
        return real_cancel(runtime, name, identifier)
    monkeypatch.setattr(request_queue, 'cancel', cancel)
    monkeypatch.setattr(tended_access, 'actor', lambda: None)
    for name in ('QD_SEAT', 'QD_SHIP'):
        monkeypatch.delenv(name, raising=False)
    return state


def queued(runtime, seat, kind='relaunch', claimed=False):
    name = f'101010-{kind}-{seat}-{len(list((runtime / "requests").glob("*.json"))) if (runtime / "requests").exists() else 0}'
    path = request_queue.enqueue(runtime, kind, {'seat': seat, 'resume': True, 'origin': 'launch'}, name=name)
    if claimed:
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    return path.stem


def run(stand_in, line):
    """The parser's and the act's outcome for one copied line, never touching a seat."""
    try:
        args = cli.build_parser().parse_args(line.split()[1:])
    except SystemExit as error:
        return f'parser refused (exit {error.code})'
    try:
        said = args.run(args)
    except Relaunched as relaunched:
        return f'would relaunch {relaunched}'
    except ShipError as error:
        return f'refused: {error}'
    return f'returned: {said}'


CALLERS = {'operator shell': None, 'crew seat worker': 'worker', 'person seat desk': 'desk',
           'unknown seat in QD_SEAT': 'ghost'}


def prefixes(full):
    words = full.split()
    return [' '.join(words[:count]) for count in range(2, len(words) + 1)]


def fresh_queue(runtime):
    import shutil
    for folder in ('requests', 'request-state'):
        shutil.rmtree(runtime / folder, ignore_errors=True)
    return queued(runtime, 'other'), queued(runtime, 'worker'), queued(runtime, 'desk')


def left(runtime):
    return {path.stem for path in (runtime / 'requests').glob('*.json')}


@pytest.mark.parametrize('caller', sorted(CALLERS))
@pytest.mark.parametrize('order', ['old', 'new'])
def test_every_beginning_of_both_cancel_orders(stand_in, monkeypatch, caller, order, capsys):
    if CALLERS[caller]:
        monkeypatch.setenv('QD_SEAT', CALLERS[caller])
    rid, worker, desk = fresh_queue(stand_in.runtime)
    full = f'qd restart other --cancel {rid}' if order == 'old' else f'qd restart --cancel {rid} other'
    outcomes = {}
    for line in prefixes(full):
        everything = set(fresh_queue(stand_in.runtime))
        stand_in.acts.clear()
        said = run(stand_in, line)
        outcomes[line] = (said, list(stand_in.acts), sorted(everything - left(stand_in.runtime)))
    short = {rid: 'R', worker: 'worker\'s', desk: 'desk\'s'}
    with capsys.disabled():
        print(f'\n[{order} order · {caller}]')
        for line, (said, acts, cancelled) in outcomes.items():
            text = re.sub('|'.join(short), lambda m: short[m.group(0)], f'{said[:100]} · acts {acts} · cancelled {cancelled}')
            print(f'  {line.replace(rid, "R")!r:32} -> {text}')
    said, acts, cancelled = outcomes[full]
    assert acts == [f'CANCEL other {rid}'] and cancelled == [rid] and said.startswith(f'returned: other: cancelled')
    seat = CALLERS[caller]
    if seat in ('worker', 'desk'):
        assert outcomes['qd restart'][1] == [f'RELAUNCH {seat}'], 'a short copy relaunches the caller itself'
    if order == 'old':
        assert outcomes['qd restart other'][1] == ['RELAUNCH other'], 'the old order relaunches the named seat'
        assert outcomes['qd restart other --cancel'][2] == [rid], 'and cancels every pending relaunch of it'
    if order == 'new' and seat in ('worker', 'desk'):
        assert outcomes['qd restart --cancel'][2] == [{'worker': worker, 'desk': desk}[seat]], \
            'a short copy cancels the caller\'s own pending relaunches'


@pytest.mark.parametrize('case', ['missing', 'another seat', 'claimed', 'unknown', 'invalid', 'seat as id'])
def test_the_full_new_order_cancels_exactly_the_named_request_or_nothing(stand_in, monkeypatch, case):
    monkeypatch.setenv('QD_SEAT', 'worker')
    mine = queued(stand_in.runtime, 'other')
    theirs = queued(stand_in.runtime, 'desk')
    claimed = queued(stand_in.runtime, 'other', kind='stop', claimed=True)
    rid = {'missing': '', 'another seat': theirs, 'claimed': claimed, 'unknown': '999999-relaunch-1',
           'invalid': '../x', 'seat as id': 'other'}[case]
    line = f'qd restart --cancel {rid} other'.replace('  ', ' ')
    said = run(stand_in, line)
    if case == 'missing':
        # "qd restart --cancel other": the parser takes the seat's name as the request id, for this seat.
        assert stand_in.acts == ['CANCEL worker other'] and said.startswith('refused: no pending request other')
    elif case == 'seat as id':
        assert said.startswith('refused: no pending request other for other')
    else:
        assert said.startswith('refused: ') and 'cancelled request' not in said, said
    assert {path.stem for path in (stand_in.runtime / 'requests').glob('*.json')} == {mine, theirs, claimed}


@pytest.mark.parametrize('line', ['qd restart', 'qd restart --cancel', 'qd restart --cancel R other'])
def test_with_no_ship_named_and_no_default_every_line_fails_before_acting(stand_in, line):
    stand_in.default = None
    rid, _, _ = fresh_queue(stand_in.runtime)
    said = run(stand_in, line.replace('R', rid))
    assert said == 'refused: no ship named, QD_SHIP is not set and there is no default ship'
    assert stand_in.acts == []

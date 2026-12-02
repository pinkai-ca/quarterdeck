"""A seat's record join passes its launch's earlier records to the adapter join as a hash set of the same Paths. The
adapter joins only ask whether a candidate is among them, so every decision and every write is the one the tuple gave:
for short and long histories, renamed and retired records, equal timestamps, duplicate and differently spelled
exclusions, and starts with no pinned record, published or not."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness.base import Harness
from quarterdeck.seat import Launched, Seat
from quarterdeck.ship import Pool, SeatSpec, Session, Ship

LAUNCH = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
NAME = 'builder-synthetic'
LONG = 1200  # earlier records in a long history: each candidate was a scan of all of them


def build(root: Path):
    root.mkdir(parents=True)
    spec = SeatSpec(NAME, 'bridge', 'worker', 'codex', ('synthetic',), cwd=root)
    ship = Ship(root, 'synthetic', 'operator', root, {'synthetic': Pool('synthetic', 'codex')},
                {'bridge': Session('bridge', 'Synthetic')}, {NAME: spec})
    seat = Seat(ship, ship.seat(NAME), None)
    seat.folder.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    return seat


def write(home: Path, name: str, second: float, *, retained=False) -> Path:
    """A Codex record first written SECOND seconds after the launch; RETAINED puts it in the seat's retired home."""
    relative = Path('sessions/2032/04/05') / f'rollout-{name}.jsonl'
    target = (home.parents[2] / 'retired' / 'hand-transcripts' / home.parent.name / 'home' if retained else home)
    path = target / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (LAUNCH + timedelta(seconds=second)).isoformat().replace('+00:00', 'Z')
    row = {'timestamp': stamp, 'type': 'session_meta', 'payload': {'id': f'session-{name}'}}
    path.write_text(json.dumps(row) + '\n')
    return home / relative


def respell(path: Path) -> str:
    """The same Path, spelled with a doubled separator and a '.' segment: equal, and equal in hash."""
    text = str(path)
    head, _, tail = text.rpartition('/sessions/')
    return f'{head}//sessions/./{tail}'


def scenario(seat: Seat, kind: str) -> list[str]:
    """The records of the case and the launch's records_before, as saved strings."""
    home = seat.home
    before = []
    if kind == 'long history':
        before = [str(write(home, f'old-{n:04d}', 1 + n % 7)) for n in range(LONG)]
    else:
        before = [str(write(home, f'old-{n}', 1 + n)) for n in range(3)]  # written after the launch, yet earlier
    if kind == 'renamed':
        moved = Path(before[0])
        moved.rename(moved.with_name('rollout-old-renamed.jsonl'))  # a new name: no longer among the exclusions
    if kind == 'retired':
        write(home, 'retired-after', 2, retained=True)  # listed under its logical name, and retired: never joined
    if kind == 'equal timestamps':
        write(home, 'tie-a', 20)
        write(home, 'tie-b', 20)
    elif kind == 'equal timestamps, one excluded':
        before.append(str(write(home, 'tie-a', 20)))
        write(home, 'tie-b', 20)
    elif kind != 'no record yet':
        write(home, 'new', 30)
    if kind == 'duplicate and respelled exclusions':
        before = before + before[:2] + [respell(Path(item)) for item in before]
    return before


def join(seat: Seat, before: list[str], monkeypatch, *, publish: bool, as_tuple: bool):
    launched = Launched(pane='%1', pid=4242, at=LAUNCH.isoformat(), pool='synthetic', resume=None, argv=['codex'],
                        version=None, harness='codex', records_before=before)
    monkeypatch.setattr(Seat, 'launched', lambda self: launched)
    seen = []
    original = type(seat.harness).join

    def spy(harness, home, launched_at, excluded=()):
        seen.append(excluded)
        if as_tuple:  # exactly the argument the seat passed before: its saved strings, in order, as Paths
            excluded = tuple(Path(p) for p in before)
        return original(harness, home, launched_at, excluded)

    monkeypatch.setattr(type(seat.harness), 'join', spy)
    found = seat.join(publish=publish)
    monkeypatch.setattr(type(seat.harness), 'join', original)
    return found, seen


def writes(seat: Seat, root: Path) -> dict:
    """Every file the join left in the seat's folders, its text with the world's root taken out."""
    out = {}
    for folder in (seat.trusted, seat.home):
        for path in sorted(folder.rglob('*')):
            if path.is_file() and not path.name.startswith('rollout-'):
                out[str(path.relative_to(root))] = path.read_text().replace(str(root), '<root>')
    return out


KINDS = ['short history', 'long history', 'renamed', 'retired', 'equal timestamps', 'equal timestamps, one excluded',
         'duplicate and respelled exclusions', 'no record yet']
EXPECTED = {'equal timestamps': 'ambiguous: ', 'no record yet': 'no record yet'}


@pytest.mark.parametrize('publish', [True, False], ids=['published', 'unpublished'])
@pytest.mark.parametrize('kind', KINDS)
def test_each_join_decides_and_writes_as_its_case_requires(tmp_path, monkeypatch, kind, publish):
    seat = build(tmp_path / 'world')
    found, _ = join(seat, scenario(seat, kind), monkeypatch, publish=publish, as_tuple=False)
    if kind in EXPECTED:
        assert found.record is None and found.reason.startswith(EXPECTED[kind])
        assert not (seat.trusted / trusted_files.RECORD).exists()
        return
    # A renamed earlier record is no longer among the exclusions, and was first written after the launch: the first.
    winner = {'equal timestamps, one excluded': 'tie-b', 'renamed': 'old-renamed'}.get(kind, 'new')
    assert found.record == seat.home / 'sessions/2032/04/05' / f'rollout-{winner}.jsonl'
    pinned = seat.trusted / trusted_files.RECORD
    assert pinned.exists() is publish
    if publish:
        assert pinned.read_text() == f'{found.record}\n'
        assert (seat.home / 'conversations.owned').read_text() == f'{found.record}\n'


@pytest.mark.parametrize('publish', [True, False], ids=['published', 'unpublished'])
@pytest.mark.parametrize('kind', KINDS)
def test_the_hash_set_decides_and_writes_exactly_as_the_tuple_did(tmp_path, monkeypatch, kind, publish):
    results = {}
    for form in ('tuple', 'set'):
        root = tmp_path / form
        seat = build(root)
        found, seen = join(seat, scenario(seat, kind), monkeypatch, publish=publish, as_tuple=form == 'tuple')
        record = None if found.record is None else str(found.record).replace(str(root), '<root>')
        results[form] = (record, found.reason, writes(seat, root))
        (excluded,) = seen
        assert {Path(p) for p in seat.launched().records_before} == set(excluded)
    assert results['set'] == results['tuple']


def test_the_seat_passes_its_exclusions_as_a_hash_set_of_the_same_paths(tmp_path, monkeypatch):
    seat = build(tmp_path / 'world')
    before = scenario(seat, 'duplicate and respelled exclusions')
    _, (excluded,) = join(seat, before, monkeypatch, publish=False, as_tuple=False)
    assert isinstance(excluded, frozenset)
    assert excluded == {Path(p) for p in before} and len(excluded) == 3


def test_the_adapter_joins_read_their_exclusions_only_for_membership():
    """Both adapter joins take the collection as given; neither orders, indexes or counts it."""
    import inspect
    from quarterdeck.harness import antigravity
    for join in (Harness.join, antigravity.AntigravityHarness.join):
        uses = [line.strip() for line in inspect.getsource(join).splitlines()[1:] if 'excluded' in line]
        assert uses and all(' in excluded' in use for use in uses), uses

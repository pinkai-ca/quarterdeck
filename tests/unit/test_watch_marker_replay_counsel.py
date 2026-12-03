"""The marker replay's copy never holds a seat in the counsel role, whatever its name, nor reaches it by reference."""

import json
import os
from pathlib import Path

import pytest

from tests import measure_watch_marker_replay as replay


RECORD = '0b0e8e0c-8a8c-4c5e-9a4d-{:012d}'


def generation(index):
    return f'{index:032x}'


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def seat(runtime: Path, name: str, index: int, *, pin: Path | None = None):
    """A Claude seat with a pinned record, a sibling folder, a watch binding and a marker of its own."""
    stem = RECORD.format(index)
    record = write(runtime / 'seats' / name / 'home' / 'projects' / 'p' / f'{stem}.jsonl', f'{{"seat": "{name}"}}\n')
    write(record.with_suffix('') / 'subagents' / 'a.jsonl', '{}\n')
    write(runtime / 'seats' / name / 'watch-generation', generation(index) + '\n')
    trusted = runtime / 'trusted' / name
    write(trusted / 'launch.json', json.dumps({'harness': 'claude', 'seat': name}))
    write(trusted / 'record', f'{pin or record}\n')
    write(trusted / 'record-launches.jsonl', json.dumps({'record': str(pin or record)}) + '\n')
    write(trusted / 'watch-bindings' / stem / f'{generation(index)}.json', json.dumps({'generation': generation(index)}))
    write(runtime / 'post' / 'attempts' / f'.watch-{generation(index)}-unoffered',
          json.dumps({'seat': name, 'generation': generation(index)}))
    return record


@pytest.fixture
def ship(tmp_path):
    """A ship whose counsel is named 'privy', beside 'plain' (an ordinary seat, the control) and a seat named
    'counsel' whose role is ordinary. 'pointer' pins privy's record; 'linked' reaches privy's home by a link."""
    folder = tmp_path / 'ship'
    write(folder / 'ship.toml', '\n'.join([
        '[seats.privy]', 'role = "counsel"', 'harness = "claude"',
        '[seats.plain]', 'role = "worker"', 'harness = "claude"',
        '[seats.counsel]', 'role = "worker"', 'harness = "claude"',
        '[seats.pointer]', 'role = "worker"', 'harness = "claude"',
        '[seats.linked]', 'harness = "claude"', '']))
    runtime = folder / 'runtime'
    (runtime / 'post' / 'attempts').mkdir(parents=True)
    records = {name: seat(runtime, name, index) for index, name in enumerate(('privy', 'plain', 'counsel'), 1)}
    seat(runtime, 'pointer', 4, pin=records['privy'])
    linked = runtime / 'seats' / 'linked' / 'home' / 'projects'
    linked.mkdir(parents=True)
    os.symlink(records['privy'].parent, linked / 'q')
    trusted = runtime / 'trusted' / 'linked'
    write(trusted / 'launch.json', json.dumps({'harness': 'claude'}))
    write(trusted / 'watch-bindings' / records['privy'].stem / f'{generation(1)}.json', '{}')
    return folder, records


def everything(root: Path):
    return sorted(str(p.relative_to(root)) for p in root.rglob('*'))


def test_the_counsel_is_found_by_its_role_not_its_name(ship):
    folder, _ = ship
    assert replay.counsel_seats(folder) == {'privy'}


def test_a_retired_counsel_is_left_out_too(ship):
    folder, _ = ship
    write(folder / 'retired-seats.toml', '[seats.elder]\nrole = "counsel"\n')
    assert replay.counsel_seats(folder) == {'privy', 'elder'}


def test_the_copy_holds_nothing_of_the_counsel_and_all_of_the_control(ship, tmp_path):
    folder, records = ship
    source, target = folder / 'runtime', tmp_path / 'copy' / 'runtime'
    copied = replay.copy(source, target, counsel=replay.counsel_seats(folder))
    names = everything(target)

    assert not any(n.startswith(('seats/privy', 'trusted/privy')) for n in names)
    assert not any('privy' in p.read_text() for p in target.rglob('*') if p.is_file())
    assert f'.watch-{generation(1)}-unoffered' not in os.listdir(target / 'post' / 'attempts')
    assert not (target / records['privy'].relative_to(source)).exists()

    for control in ('plain', 'counsel'):
        record = target / records[control].relative_to(source)
        assert record in copied and record.read_text() == records[control].read_text()
        assert (record.with_suffix('') / 'subagents' / 'a.jsonl').is_file()
        assert (target / 'trusted' / control / 'record').read_text().strip() == str(record)
        assert (target / 'trusted' / control / 'watch-bindings').is_dir()
        assert (target / 'seats' / control / 'watch-generation').is_file()
    assert sorted(os.listdir(target / 'post' / 'attempts')) == sorted(
        f'.watch-{generation(i)}-unoffered' for i in (2, 3, 4))


def test_a_shared_reference_copies_no_counsel_record(ship, tmp_path):
    """A pin of another seat that names the counsel's record, and a link from another seat's home into it."""
    folder, records = ship
    source, target = folder / 'runtime', tmp_path / 'copy' / 'runtime'
    copied = replay.copy(source, target, counsel=replay.counsel_seats(folder))
    assert all('privy' not in str(r) for r in copied)
    assert not (target / 'seats' / 'linked' / 'home').exists()
    assert not any(records['privy'].stem in n and n.endswith('.jsonl') for n in everything(target))
    assert not (target / 'trusted' / 'pointer' / 'record').exists()
    assert not (target / 'trusted' / 'pointer' / 'record-launches.jsonl').exists()
    assert (target / 'trusted' / 'pointer' / 'launch.json').is_file()


def test_without_the_exclusion_the_counsel_would_be_copied(ship, tmp_path):
    """The control for the test itself: with no counsel named, the same copy does take its record."""
    folder, records = ship
    source, target = folder / 'runtime', tmp_path / 'copy' / 'runtime'
    replay.copy(source, target, counsel=frozenset())
    assert (target / records['privy'].relative_to(source)).is_file()


@pytest.mark.parametrize('text', ['[seats.privy\nrole = ', '[seats.privy]\nrole = 7\n', 'seats = 3\n'])
def test_a_ship_file_that_cannot_be_read_stops_before_any_copy(tmp_path, text):
    write(tmp_path / 'ship.toml', text)
    with pytest.raises(SystemExit, match='nothing was copied'):
        replay.counsel_seats(tmp_path)


def test_a_missing_ship_file_stops(tmp_path):
    with pytest.raises(SystemExit, match='nothing was copied'):
        replay.counsel_seats(tmp_path)


def test_a_copy_that_does_not_name_the_counsel_is_refused_before_anything_is_copied(ship, tmp_path):
    """Leaving the argument out, or passing it by position, copies nothing: the counsel set has no default."""
    folder, _ = ship
    source, target = folder / 'runtime', tmp_path / 'copy' / 'runtime'
    with pytest.raises(TypeError, match='counsel'):
        replay.copy(source, target)
    with pytest.raises(TypeError):
        replay.copy(source, target, replay.counsel_seats(folder))
    assert not target.exists()


@pytest.mark.parametrize('counsel', [None, 'privy', ['privy'], {'privy': 1}, frozenset({''}), frozenset({7})])
def test_a_counsel_that_is_not_a_set_of_names_is_refused_before_anything_is_copied(ship, tmp_path, counsel):
    folder, _ = ship
    source, target = folder / 'runtime', tmp_path / 'copy' / 'runtime'
    with pytest.raises(SystemExit, match='nothing was copied'):
        replay.copy(source, target, counsel=counsel)
    assert not target.exists()

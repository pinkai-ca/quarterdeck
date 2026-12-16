"""Launch history size is an active status warning, independent of any live program."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, trusted_files, watch
from tests.unit.test_retired_source_status import SEAT, declaration


@pytest.mark.usefixtures('synthetic_disk_room')
def test_launch_journal_crossing_updates_one_alert_and_rearms(tmp_path, monkeypatch):
    ship = declaration(tmp_path, declared=True)
    monkeypatch.setattr(watch, 'seats', lambda *args: [])  # no resolved seat or record needed
    monkeypatch.setattr(watch, 'service_state', lambda *args, **kwargs: 'ok')
    path = trusted_files.path(ship.runtime, SEAT, trusted_files.LAUNCHES)
    path.parent.mkdir(parents=True, exist_ok=True)

    # 60% is 629145.6 bytes. Test both adjacent integers, sustained growth and a second crossing.
    for size, warned in ((None, False), (629144, False), (629145, False), (629146, True),
                         (629146, True), (700000, True), (629145, False), (629146, True)):
        if size is not None:
            with path.open('wb') as stream:
                stream.truncate(size)
        facts, kept = watch.collect(ship, SimpleNamespace(), alerts_only=True)
        expected = [f'{SEAT} launch journal {size} B (over 60% of 1 MiB)'] if warned else []
        for reading in (facts, watch.refresh_post(kept)):
            assert [item for item in headlines.details(reading) if 'launch journal' in item] == expected
            assert reading.line().count('launch journal') == int(warned)
            if warned:
                assert expected[0] in reading.line()


def test_launch_journals_warn_independently_for_declared_seats(tmp_path, monkeypatch):
    ship = SimpleNamespace(runtime=tmp_path, seats={'first': None, 'second': None, 'missing': None})
    for name, size in [('first', 640000), ('second', 750000), ('former', 800000)]:
        path = trusted_files.path(ship.runtime, name, trusted_files.LAUNCHES)
        path.parent.mkdir(parents=True)
        with path.open('wb') as stream:
            stream.truncate(size)

    def unexpected_open(*args, **kwargs):
        pytest.fail('journal size needs only metadata')

    monkeypatch.setattr(Path, 'open', unexpected_open)
    assert watch._launch_journal_bounds(ship) == [
        'first launch journal 640000 B (over 60% of 1 MiB)',
        'second launch journal 750000 B (over 60% of 1 MiB)',
    ]

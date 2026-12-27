"""The status reader's two bounds: a reading older than a publication may be is dropped, a hung child is closed."""

import io
import os
from types import SimpleNamespace

from quarterdeck import presentation, status_snapshot, status_worker, watch
from quarterdeck.tmux import Tmux


def test_publication_age_is_unchanged_and_the_hang_bound_is_wider():
    assert status_worker.LIMIT * 1_000_000_000 == status_snapshot.MAX_AGE_NS == 60_000_000_000
    assert status_worker.HANG == 300 > status_worker.LIMIT


def test_the_childs_own_alarm_is_the_hang_bound_and_is_cleared_after_each_answer(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    commands = iter(dict(folder=str(tmp_path), socket='test', mode='full', reuse=None, generation=index,
                         doors=[], profile=None, line_only=False) for index in (1, 2))
    alarms, packets = [], []
    monkeypatch.setattr(Tmux, 'for_ship', lambda current: SimpleNamespace(socket='test'))
    monkeypatch.setattr(presentation, 'prepare', lambda *args: (dict(data={}), None))
    monkeypatch.setattr(status_worker, 'sys', SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(b'..'))))
    monkeypatch.setattr(status_worker, 'os', SimpleNamespace(write=lambda *args: None))
    monkeypatch.setattr(status_worker, 'signal', SimpleNamespace(alarm=alarms.append))
    monkeypatch.setattr(status_worker, '_read', lambda channel: next(commands))
    monkeypatch.setattr(status_worker, '_write', lambda channel, packet: packets.append(packet))
    status_worker._jobs(None, os.getpid(), watch.HeldReadings())
    assert alarms == [status_worker.HANG, 0, status_worker.HANG, 0]
    assert [packet['generation'] for packet in packets] == [1, 2]

"""Ordinary status and capacity evidence for generated scratch contents."""

import errno
from types import SimpleNamespace

import pytest

from quarterdeck.harness import scratch as claude_scratch
from quarterdeck.ship import ShipError


@pytest.fixture
def seat(tmp_path):
    folder = tmp_path / 'seat'
    trusted = tmp_path / 'trusted'
    folder.mkdir()
    trusted.mkdir()
    return SimpleNamespace(folder=folder, trusted=trusted, name='synthetic',
                           harness=SimpleNamespace(name='claude'), spec=SimpleNamespace(role='worker'))


def test_launch_names_exhausted_scratch_storage(seat, monkeypatch):
    binding = claude_scratch.choose(seat, None)

    def exhausted(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'synthetic scratch failure')

    monkeypatch.setattr(claude_scratch.seat_home, 'owner_only', exhausted)
    with pytest.raises(ShipError, match=r'^synthetic: Claude scratch storage exhausted; nothing was started$'):
        binding.prepare(seat.name)
    assert not binding.marker.exists()


def test_reading_shows_exhaustion_after_a_native_spill_already_exists(seat, monkeypatch):
    binding = claude_scratch.choose(seat, None)
    binding.prepare(seat.name)
    spill = binding.folder / 'synthetic-spill'
    spill.write_bytes(b'x' * 4096)

    monkeypatch.setattr(claude_scratch.os, 'fstatvfs',
                        lambda fd: SimpleNamespace(f_bavail=0, f_files=100, f_favail=20))
    observed = claude_scratch.reading(seat.folder)
    assert observed.bytes >= spill.stat().st_blocks * 512
    assert observed.issue == 'scratch filesystem exhausted'


def test_size_over_the_entry_budget_is_unknown(seat, monkeypatch):
    binding = claude_scratch.choose(seat, None)
    binding.prepare(seat.name)
    (binding.folder / 'synthetic-spill').write_bytes(b'generated spill')
    monkeypatch.setattr(claude_scratch, 'MAX_ENTRIES', 1)
    observed = claude_scratch.reading(seat.folder)
    assert observed.bytes is None
    assert observed.issue == 'scratch size unavailable'


def test_unreadable_root_is_unknown(seat):
    assert claude_scratch.reading(seat.folder) is None
    (seat.folder / claude_scratch.ROOT).write_bytes(b'synthetic non-directory')
    observed = claude_scratch.reading(seat.folder)
    assert observed.bytes is None
    assert observed.issue == 'scratch unreadable'

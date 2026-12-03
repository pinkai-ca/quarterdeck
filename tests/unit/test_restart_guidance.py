"""User-facing wording for an unidentified crew seat."""

from contextlib import nullcontext
from types import SimpleNamespace

from quarterdeck import fresh_handoff


def test_unidentified_crew_restart_prints_guidance_with_the_seat_name(tmp_path, monkeypatch):
    seat = SimpleNamespace(
        name='engineering-west',
        ship=SimpleNamespace(runtime=tmp_path),
        session=SimpleNamespace(human=False),
        spec=SimpleNamespace(up=True),
        _lifecycle=lambda **_: nullcontext(),
        launched=lambda: None,
        _lifecycle_pane=lambda _: None,
    )
    monkeypatch.setattr(fresh_handoff.resting_failover, 'require_clear', lambda _: None)
    monkeypatch.setattr(fresh_handoff.recovery, 'held', lambda _: None)
    monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *_: False)

    result = fresh_handoff.request(seat, reason='synthetic resume result', restart=True, explicit=True)

    assert result.proof == (
        'engineering-west: its program or pane could not be identified. The restart waits.\n'
        'Check the seat with `qd watch engineering-west`. Run `qd restart engineering-west` again once '
        "the ship sees the seat's original pane, or once the old program has exited and the ship can confirm it. "
        "`qd stop` does not settle this, and no command can force it. If neither happens, "
        "the operator has to look at the seat's pane and program."
    )

"""The qd command: proof lines, refusals, JSON."""

from __future__ import annotations

import signal
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from quarterdeck import cli
from quarterdeck.cli import parse_value
from quarterdeck.ship import load
from tests.sender import as_seat, at_terminal


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.mark.parametrize('interrupted_at', ['law_reading', 'render_laws'])
def test_reading_interrupt_during_execution_or_output(monkeypatch, capsys, interrupted_at):
    monkeypatch.setattr(cli.standing, 'law_reading', Mock())
    interrupted = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(cli.standing, interrupted_at, interrupted)
    assert run(capsys, 'laws') == (130, '', 'qd: interrupted\n')
    interrupted.assert_called_once()


def test_acting_verb_interrupt(drydock, monkeypatch, capsys):
    interrupted = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(cli, 'set_seat', interrupted)
    assert run(capsys, '--ship', str(drydock), 'set', 'captain', 'model=fake-2') == (130, '', 'qd: interrupted\n')
    interrupted.assert_called_once()


@pytest.mark.parametrize('interrupted_by', [signal.SIGINT, signal.SIGTERM])
def test_foreground_service_cleans_up_on_interrupt(drydock, monkeypatch, capsys, interrupted_by):
    from quarterdeck import service_wait, write_bound

    monkeypatch.setattr(cli.install, 'bootstrap_service', Mock())
    server = Mock(ship=False)
    monkeypatch.setattr(cli.Tmux, 'for_ship', Mock(return_value=server))
    service = cli.service.Service(load(drydock), server)
    monkeypatch.setattr(cli.service, 'Service', Mock(return_value=service))
    monkeypatch.setattr(service, 'move_seat_files', Mock())
    monkeypatch.setattr(service, 'watch_credentials', Mock())
    arrivals = Mock()
    alarm = Mock()
    monkeypatch.setattr(service_wait, 'Arrivals', Mock(return_value=arrivals))
    monkeypatch.setattr(write_bound, 'Alarm', Mock(return_value=alarm))

    def tick():
        if interrupted_by == signal.SIGINT:
            raise KeyboardInterrupt
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    monkeypatch.setattr(service, 'tick', tick)
    try:
        if interrupted_by == signal.SIGINT:
            assert run(capsys, '--ship', str(drydock), 'service') == (130, '', 'qd: interrupted\n')
        else:
            with pytest.raises(SystemExit) as stopped:
                cli.main(['--ship', str(drydock), 'service'])
            assert stopped.value.code == 0
            assert capsys.readouterr() == ('', '')
        arrivals.close.assert_called_once_with()
        alarm.start.return_value.close.assert_called_once_with()
    finally:
        if hasattr(service, 'lock'):
            service.lock.close()
        service.ledger.close()


@pytest.mark.parametrize('interrupted_by', [signal.SIGTERM, signal.SIGHUP])
def test_check_keeps_existing_signal_exception(drydock, monkeypatch, capsys, interrupted_by):
    def interrupt(*args, **kwargs):
        with cli.check.interruptible():
            signal.getsignal(interrupted_by)(interrupted_by, None)

    monkeypatch.setattr(cli.Tmux, 'for_ship', Mock())
    monkeypatch.setattr(cli.check, 'check', interrupt)
    with pytest.raises(cli.check.CheckInterrupted, match=interrupted_by.name):
        cli.main(['--ship', str(drydock), 'check', 'codex'])
    assert capsys.readouterr() == ('', '')


def test_reading_keeps_its_nonzero_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(cli.shipmod, 'default_ship', Mock(side_effect=cli.ShipError('no ships declared')))
    code, out, err = run(capsys, 'default')
    assert code == 1 and out.startswith('no default ship') and not err


def test_version_install_proof_compares_resolved_directories(tmp_path, capsys, monkeypatch):
    runtime = tmp_path / 'actual-runtime'
    (runtime / 'venv').mkdir(parents=True)
    linked_runtime = tmp_path / 'runtime'
    linked_runtime.symlink_to(runtime, target_is_directory=True)
    monkeypatch.setattr(sys, 'prefix', str(linked_runtime / 'venv'))
    read_state = Mock(return_value={})
    verify = Mock()
    monkeypatch.setattr(cli.install, '_state', read_state)
    monkeypatch.setattr(cli.install.route_cutover, 'require_virgin', verify)

    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as outside:
        cli.main(['--version'])
    assert outside.value.code == 0
    assert capsys.readouterr().out.startswith('qd ')
    read_state.assert_not_called()

    monkeypatch.chdir(runtime)
    with pytest.raises(SystemExit) as inside:
        cli.main(['--version'])
    assert inside.value.code == 0
    read_state.assert_called_once_with(linked_runtime)
    verify.assert_called_once()

    linked_runtime.unlink()
    code, _, err = run(capsys, '--version')
    assert code == 2 and 'provider route installation proof directory is unknown' in err
    read_state.assert_called_once()


def test_set_writes_the_ship_file_and_says_what_applies_it(drydock: Path, capsys, monkeypatch):
    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)  # no server: the test ship's own, never started
    code, out, err = run(capsys, "--ship", str(drydock), "set", "captain", "model=fake-2", "pool=fake", "remote_control=true")
    assert code == 0 and err == ""
    lines = out.splitlines()
    assert lines[0].startswith('ship.toml: seats.captain.model = "fake-2" · written')
    assert lines[1] == "  model written; captain is down, so qd up captain applies it"
    assert lines[3] == "  pool order written; captain is down: qd up captain launches it on fake (its saved choice)"
    assert lines[4].startswith("ship.toml: seats.captain.remote_control = true")
    assert lines[5] == "  remote_control written; qd restart captain applies it"
    captain = load(drydock).seat("captain")
    assert captain.model == "fake-2" and captain.remote_control


@pytest.mark.parametrize(("key", "value", "expected", "guidance"), [
    ("refresh", "true", True, "refresh written; qd refresh reads it each time, so it holds at once"),
    ("refresh", "false", False, "refresh written; qd refresh reads it each time, so it holds at once"),
    ("fresh", "after-order", "after-order",
     "fresh written; the service reads it on its next tick, and qd up uses it when bringing the seat up"),
    ("fresh_after_compactions", "0", 0,
     "compaction threshold applies on the service tick; 0 disables it and leaves all posts open"),
    ("up", "false", False,
     "up written; it starts and stops nothing by itself: the service reads it on its next tick, "
     "and qd up uses it when bringing up the ship"),
    ("role", "worker", "worker",
     "role written; the service reads it on its next tick, and the next launch uses the new role"),
    ("session", "crew", "crew",
     "session written; the service reads it on its next tick, and the next launch uses the new session"),
])
def test_set_reports_when_the_declaration_is_used(drydock, capsys, monkeypatch, key, value, expected, guidance):
    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)
    code, out, err = run(capsys, "--ship", str(drydock), "set", "captain", f"{key}={value}")

    assert code == 0 and err == ""
    assert getattr(load(drydock).seat("captain"), key) == expected
    assert out.splitlines()[-1] == f"  {guidance}"


def test_set_takes_the_ship_from_the_environment_and_refuses_with_a_reason(drydock: Path, capsys, monkeypatch):
    monkeypatch.setenv("QD_SHIP", str(drydock))
    code, out, err = run(capsys, "set", "nobody", "model=x")
    assert code == 2 and "no seat 'nobody'" in err and "declared: captain, desk, worker-1" in err
    code, out, err = run(capsys, "set", "captain")
    assert code == 2 and "KEY=VALUE" in err
    monkeypatch.delenv("QD_SHIP")
    code, out, err = run(capsys, "set", "captain", "model=x")
    assert code == 2 and "--ship" in err


def test_brief_and_json_output(drydock: Path, capsys):
    code, out, _ = run(capsys, "--ship", str(drydock), "--json", "brief", "desk", "--sources")
    assert code == 0 and '"sources"' in out and "laws" in out
    code, out, _ = run(capsys, "--ship", str(drydock), "brief", "desk")
    assert out.startswith("# Standing orders for Maeve")


def test_inside_a_seat_the_seat_is_known_and_outside_the_operator_has_an_inbox(drydock: Path, capsys, monkeypatch):
    monkeypatch.setenv("QD_SHIP", str(drydock))
    monkeypatch.setenv("QD_SEAT", "worker-1")
    code, out, _ = run(capsys, "brief")
    assert code == 0 and out.startswith("# Standing orders for worker-1: worker-1, worker")
    monkeypatch.delenv("QD_SEAT")
    code, out, err = run(capsys, "brief")
    assert code == 2 and "QD_SEAT is not set" in err
    code, out, _ = run(capsys, "inbox")
    assert code == 0 and out.startswith("# Inbox: operator"), "outside a seat, the operator's inbox"
    code, out, _ = run(capsys, "inbox", "Operator")
    assert code == 0 and out.startswith("# Inbox: operator"), "case does not matter for the operator"


def test_set_routes_a_programs_own_key_to_the_settings_table(enterprise_ship: Path, capsys, monkeypatch):
    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)  # no server: the test ship's own, never started
    code, out, err = run(capsys, "--ship", str(enterprise_ship), "set", "worker-1", "model_auto_compact_token_limit=100000",
                         "settings.model_reasoning_summary=concise", "effort=low")
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0].startswith("ship.toml: seats.worker-1.settings.model_auto_compact_token_limit = 100000")
    assert lines[1] == "  model_auto_compact_token_limit written under [seats.worker-1.settings]; qd restart worker-1 passes it to the program"
    assert lines[2].startswith('ship.toml: seats.worker-1.settings.model_reasoning_summary = "concise"')
    assert lines[4].startswith('ship.toml: seats.worker-1.effort = "low"')
    seat = load(enterprise_ship).seat("worker-1")
    assert seat.settings == {"model_auto_compact_token_limit": 100000, "model_reasoning_summary": "concise"} and seat.effort == "low"


def test_an_ack_needs_no_body_and_wakes_nobody(drydock: Path, capsys, monkeypatch):
    from quarterdeck import post

    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)  # no server: the test ship's own, never started
    monkeypatch.setenv("QD_SHIP", str(drydock))
    monkeypatch.delenv("QD_SEAT", raising=False)  # run from inside a seat, this shell would post as that seat and refuse --from
    at_terminal(monkeypatch)  # the person's own terminal
    code, out, _ = run(capsys, "post", "order", "--to", "worker-1", "build it")
    assert out.startswith("Posted ord-") and " to worker-1. Nothing more to do: the ship delivers it. " in out
    short = out.split()[1]
    store, attempts = post.Store(drydock / "runtime"), post.Attempts(drydock / "runtime")
    post.file_drops(store)  # the ack names an order the service has already filed
    with as_seat("worker-1"):
        code, out, err = run(capsys, "post", "ack", "--re", short)
    assert code == 0, err
    assert out.startswith("Posted ack-") and "Nothing more to do: the ship files it." in out and out.strip().endswith(f"claims {short} for the ledger; an ack wakes nobody")
    post.file_drops(store)
    ack = store.all()[-1]
    assert ack.kind == "ack" and ack.body == "claimed" and ack.to == "operator"
    assert attempts.undelivered(store, "operator") == [], "an ack is never delivered"  # law: open-until-closed
    assert (drydock / "runtime" / ".git").is_dir(), "qd post made the fence before writing"  # law: nothing-leaks


def test_parse_value():
    assert parse_value("true") is True and parse_value("false") is False
    assert parse_value("42") == 42 and parse_value("-1") == -1
    assert parse_value("a, b") == ["a", "b"] and parse_value("claude-opus-5-5") == "claude-opus-5-5"


def test_a_seat_posts_as_itself_and_only_a_shell_that_is_no_seat_may_name_a_sender(drydock: Path, capsys, monkeypatch):
    from quarterdeck import post

    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)  # no server: the test ship's own, never started
    monkeypatch.setenv("QD_SHIP", str(drydock))
    monkeypatch.delenv("QD_SEAT", raising=False)
    at_terminal(monkeypatch)  # the person's own terminal
    store = post.Store(drydock / "runtime")
    code, out, _ = run(capsys, "post", "order", "--to", "worker-1", "from the operator's own shell")
    post.file_drops(store)
    assert code == 0 and store.all()[-1].sender == "operator"
    code, out, err = run(capsys, "post", "order", "--from", "desk", "--to", "worker-1", "the desk, from a shell that is no seat")
    assert code == 2 and "--from desk names a seat of ship drydock" in err
    assert store.all()[-1].sender == "operator", "nothing was stored"
    code, out, _ = run(capsys, "post", "order", "--from", "samplebot", "--to", "worker-1", "a service that names itself")
    post.file_drops(store)
    assert code == 0 and store.all()[-1].sender == "samplebot"
    monkeypatch.setenv("QD_SEAT", "worker-1")
    code, out, _ = run(capsys, "post", "report", "--to", "captain", "signed by the seat itself")
    post.file_drops(store)
    assert code == 0 and store.all()[-1].sender == "worker-1"
    code, out, err = run(capsys, "post", "report", "--from", "captain", "--to", "desk", "a seat speaking for another")
    assert code == 2 and "this shell is seat worker-1, which posts as itself" in err
    assert store.all()[-1].sender == "worker-1", "nothing was stored"
    code, out, _ = run(capsys, "post", "report", "--from", "worker-1", "--to", "captain", "naming itself is allowed")
    assert code == 0


@pytest.mark.parametrize(('current', 'said'), [
    ('first', 'worker already runs on first, its first choice; nothing moves'),
    ('second', 'worker stays on second until it is spent, a restart included; '
               'qd set worker pool=first moves it to first at its next idle moment'),
])
def test_a_written_pool_order_says_what_the_running_choice_does(current, said):
    from types import SimpleNamespace
    seat = SimpleNamespace(name='worker', is_up=True, pool=SimpleNamespace(name=current))
    assert cli.pool_order_guidance(SimpleNamespace(), seat, 'first,second') == f'  pool order written; {said}'

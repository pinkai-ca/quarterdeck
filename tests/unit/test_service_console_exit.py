"""The console service's exit path, with a generated declaration and no seat processes."""

import json
import os
import subprocess
import sys
import textwrap

import pytest


PROGRAM = textwrap.dedent("""
    import atexit
    import ctypes
    import os
    from pathlib import Path
    import signal
    import sys
    from threading import Event
    from types import SimpleNamespace

    import quarterdeck
    from quarterdeck import install, service, shutdown
    from quarterdeck.ship import ShipError
    from quarterdeck.tmux import Tmux

    folder, mode = Path(sys.argv[1]), sys.argv[2]
    runtime = folder / 'runtime'
    sys.argv = ['qd', '--ship', str(folder), 'service']

    def callback(label):
        with (folder / 'callbacks').open('a') as stream:
            stream.write(label + '\\n')
        print('callback ' + label)
        if label == 'second':
            print('callback stderr', file=sys.stderr)
            ctypes.CDLL(None).puts(b'callback native stdout')
            if mode == 'callback-error':
                raise ValueError('generated callback failure')

    atexit.register(callback, 'first')
    atexit.register(callback, 'second')

    real_exit = os._exit
    def observed_exit(status):
        assert (folder / 'callbacks').read_text().splitlines() == ['second', 'first']
        (folder / 'fast-exit').write_text(str(status))
        real_exit(status)
    os._exit = observed_exit

    Tmux.for_ship = classmethod(lambda cls, ship: SimpleNamespace(ship=False))
    original_signal = shutdown.Stop.signal
    if mode == 'nonzero':
        def nonzero(self, *args):
            try:
                original_signal(self, *args)
            except SystemExit:
                raise SystemExit(7)
        shutdown.Stop.signal = nonzero

    def fail(*args):
        raise OSError('generated writer failure')

    if mode == 'writer-timeout':
        shutdown._wait = lambda event, seconds: False
    elif mode == 'writer-error':
        shutdown._append = fail
    elif mode == 'ledger-error':
        service.Ledger.close = fail
        # Put the synchronous ledger error ahead of the queued stop observations.
        ledger_error_written = Event()
        append = shutdown._append
        log = service.Service.log

        def append_after_ledger_error(path, data):
            ledger_error_written.wait()
            append(path, data)

        def log_and_release_writer(self, event, **data):
            log(self, event, **data)
            if event == 'error' and data.get('step') == 'ledger_close':
                ledger_error_written.set()

        shutdown._append = append_after_ledger_error
        service.Service.log = log_and_release_writer
        # Wait for the generated schedule to drain, bounded by the subprocess timeout.
        shutdown._wait = lambda event, seconds: event.wait()
    elif mode == 'startup-error':
        def refuse(*args):
            raise ShipError('generated startup refusal')
        install.bootstrap_service = refuse
    elif mode == 'flush-error':
        flush = sys.stdout.flush
        def fail_once():
            sys.stdout.flush = flush
            fail()
        sys.stdout.flush = fail_once
    elif mode == 'maintenance':
        from quarterdeck import barrier_settle
        barrier_settle.settle = lambda *args: 'generated maintenance result'
        sys.argv.append('--settle-barrier')
    elif mode == 'other-command':
        sys.argv = ['qd', '--version']

    def tick(self):
        print('service stdout', end='')
        print('service stderr', end='', file=sys.stderr)
        self.log('generated-before-stop')
        if mode == 'delivery-pointer':
            shutdown.pointer_path(runtime).write_text('retained')
        elif mode == 'request-claim':
            (runtime / 'requests').mkdir(exist_ok=True)
            (runtime / 'requests' / 'generated.claimed').write_text('retained')
        elif mode == 'accounting-incomplete':
            self.account_driver = SimpleNamespace(close=lambda: False)
        self.loop_stamp('status')
        if mode == 'deferred':
            shutdown._controller.relaunching = True
            os.kill(os.getpid(), signal.SIGTERM)
            shutdown._controller.relaunching = False
            raise SystemExit(0)
        else:
            os.kill(os.getpid(), signal.SIGTERM)

    service.Service.tick = tick
    if mode == 'embedded':
        try:
            quarterdeck.main()
        except SystemExit as error:
            assert type(error) is SystemExit
            assert not (folder / 'callbacks').exists()
            (folder / 'returned-to-caller').write_text(str(error.code))
            raise
    raise SystemExit(quarterdeck.console_main())
""")


@pytest.mark.parametrize("mode, status, fast", [
    ("ordinary", 0, True),
    ("nonzero", 7, True),
    ("writer-timeout", 0, False),
    ("writer-error", 0, False),
    ("ledger-error", 0, False),
    ("accounting-incomplete", 0, False),
    ("delivery-pointer", 0, False),
    ("request-claim", 0, False),
    ("deferred", 0, False),
    ("callback-error", 0, False),
    ("flush-error", 0, False),
    ("embedded", 0, False),
    ("startup-error", 2, False),
    ("maintenance", 0, False),
    ("other-command", 0, False),
])
def test_only_a_clean_standalone_service_uses_process_exit(tmp_path, mode, status, fast):
    (tmp_path / "ship.toml").write_text('[ship]\nname = "synthetic"\noperator = "operator"\ncode = "checkout"\n')
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    result = subprocess.run([sys.executable, "-c", PROGRAM, str(tmp_path), mode],
                            env=environment, capture_output=True, text=True, timeout=15)
    assert result.returncode == status, result.stderr
    assert (tmp_path / "callbacks").read_text().splitlines() == ["second", "first"]
    marker = tmp_path / "fast-exit"
    assert marker.is_file() == (fast and sys.implementation.name == "cpython" and sys.platform == "linux")
    if marker.exists():
        assert marker.read_text() == str(status)
    assert result.stdout.count("callback second") == result.stdout.count("callback first") == 1
    assert result.stdout.count("callback native stdout") == 1
    assert result.stderr.count("callback stderr") == 1
    if mode == "startup-error":
        assert "generated startup refusal" in result.stderr
    elif mode == "maintenance":
        assert "generated maintenance result" in result.stdout
    elif mode == "other-command":
        assert result.stdout.startswith("qd ")
    else:
        assert "service stdout" in result.stdout and "service stderr" in result.stderr
        runtime = tmp_path / "runtime"
        if mode not in ("writer-error", "writer-timeout"):
            rows = [json.loads(line) for line in (runtime / "log" / "service.jsonl").read_text().splitlines()]
            events = ["stop-signal", "stop-unwound"]
            if mode == "deferred":
                events.insert(1, "stop-released")
            assert [row["event"] for row in rows if row["event"].startswith("stop-")] == events
            assert rows[-1]["event"] == "stop-unwound" and type(rows[-1]["ledger_close_ms"]) is int
            if mode == "ledger-error":
                assert any(row["event"] == "error" and row.get("step") == "ledger_close"
                           and row.get("error") == "OSError" for row in rows)
        if mode == "delivery-pointer":
            assert (runtime / "service.delivery").read_text() == "retained"
        if mode == "request-claim":
            assert (runtime / "requests" / "generated.claimed").read_text() == "retained"
    if mode == "embedded":
        assert (tmp_path / "returned-to-caller").read_text() == "0"

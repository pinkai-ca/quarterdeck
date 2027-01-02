"""The console service's exit path, with a generated declaration and no seat processes.

A real child process runs the service and is stopped by its own SIGTERM. On a direct exit it proves, at the moment of
os._exit, that its callbacks ran once, its service lock is already free, its stop rows are written and its stop trace
is armed. On every declined exit the parent finds exactly one stop-exit-refused row naming the gate by its fixed word.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest


PROGRAM = textwrap.dedent("""
    import atexit
    import ctypes
    import json
    import os
    from pathlib import Path
    import signal
    import sys
    from threading import Event
    from types import SimpleNamespace

    import fcntl
    import logging
    import threading

    import quarterdeck
    from quarterdeck import install, service, servicectl, shutdown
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
            if mode in ('callback-error', 'deferred-callback'):
                raise ValueError('generated callback failure')

    atexit.register(callback, 'first')
    atexit.register(callback, 'second')

    def lock_free():
        # A fresh open of the service lock takes it at once: the service has closed its own descriptor.
        descriptor = os.open(servicectl.lock_path(runtime), os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            return True
        except OSError:
            return False
        finally:
            os.close(descriptor)

    planner = None  # the accounting planner child, in the accounting-reaped mode
    planner_state = {'killed': False, 'deferred': 0, 'waits': []}

    real_exit = os._exit
    def observed_exit(status):
        if mode == 'accounting-reaped':
            # Reaped before the direct exit, by the stop's bounded wait after both readings after the kill had missed
            # it: its status is known here, and no zombie is left behind.
            assert planner is not None and planner.returncode == -signal.SIGKILL
            assert planner_state['deferred'] == 2 and planner_state['waits'], 'the bounded wait after the kill'
            assert all(0 < timeout <= 0.5 for timeout in planner_state['waits'])
            try:
                os.waitpid(planner.pid, os.WNOHANG)
            except ChildProcessError:
                (folder / 'planner-reaped').write_text(json.dumps(planner_state['waits']))
        assert (folder / 'callbacks').read_text().splitlines() == ['second', 'first']
        assert lock_free(), 'the service lock is still held at os._exit'
        rows = (runtime / 'log' / 'service.jsonl').read_text()
        assert '"stop-unwound"' in rows
        assert rows.count('"stop-exit-refused"') == int(mode in (
            'delivery-pointer', 'request-claim', 'deferred', 'deferred-delivery', 'deferred-both'))
        assert list((runtime / 'evidence' / 'service-stops').glob('*.traceback')), 'the stop trace was not armed'
        (folder / 'fast-exit').write_text(str(status))
        real_exit(status)
    os._exit = observed_exit

    Tmux.for_ship = classmethod(lambda cls, ship: SimpleNamespace(ship=False))
    # The refusal row is best effort within 0.1 s; here its writer drains to its own event, so the row the parent
    # reads never depends on how busy the machine is.
    best_effort_refusal = shutdown.log_refused
    def drained_refusal(*args):
        bounded, shutdown._wait = shutdown._wait, lambda event, seconds: event.wait()
        try:
            if mode.startswith('deferred') or mode in ('request-claim', 'delivery-pointer'):
                assert not lock_free()
            written = best_effort_refusal(*args)
            return False if mode == 'deferred-refusal' else written
        finally:
            shutdown._wait = bounded
    shutdown.log_refused = drained_refusal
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
    elif mode in ('ledger-error', 'deferred-ledger'):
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
    elif mode == 'log-flush':
        class FailingFlush(logging.Handler):
            def emit(self, record):
                pass

            def flush(self):
                raise OSError('generated handler flush failure')

        logging.getLogger('generated').addHandler(FailingFlush())
    elif mode == 'lock-close':
        def refuse_release(self):
            raise OSError('generated lock close failure')
        service.Service.release_locks = refuse_release
    elif mode in ('usage-poll-incomplete', 'deferred-usage'):
        from quarterdeck import usage_poll
        usage_poll.close = lambda running: False

    def tick(self):
        print('service stdout', end='')
        print('service stderr', end='', file=sys.stderr)
        self.log('generated-before-stop')
        if mode in ('delivery-pointer', 'deferred-both', 'deferred-unreadable'):
            shutdown.pointer_path(runtime).write_text('retained')
        if mode == 'deferred-unreadable':
            (runtime / 'requests').mkdir(exist_ok=True)
            shutdown.os = SimpleNamespace(**vars(os))
            shutdown.os.scandir = fail
        elif mode in ('request-claim', 'deferred-both', 'unknown-claim'):
            (runtime / 'requests').mkdir(exist_ok=True)
            claim = 'generated' if mode == 'unknown-claim' else '123456-select-123'
            (runtime / 'requests' / (claim + '.claimed')).write_text('retained')
        elif mode in ('accounting-incomplete', 'deferred-accounting'):
            self.account_driver = SimpleNamespace(close=lambda *, stopping: False)  # the stop's close, by keyword
        elif mode == 'accounting-reaped':
            # A real planner child tied to this service: SIGKILL is its parent-death signal, armed and checked
            # against this pid before it stops itself, so it cannot outlive the service. Stopped, it cannot exit on
            # terminate. Both exit readings after the kill miss it, the close's own and the stop's first, so only the
            # stop's bounded wait (the real 0.5 s) can reap it.
            global planner
            import subprocess, tempfile
            from quarterdeck import accounting_slices
            tied = ('import ctypes, os, signal, sys; '
                    'armed = ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == int(sys.argv[1]); '
                    'signal.raise_signal(signal.SIGSTOP) if armed else sys.exit(3)')
            plan = tempfile.TemporaryFile(dir=runtime)
            planner = subprocess.Popen([sys.executable, '-c', tied, str(os.getpid())],
                                       stdin=subprocess.PIPE, stdout=plan, stderr=subprocess.DEVNULL)
            assert os.WIFSTOPPED(os.waitpid(planner.pid, os.WUNTRACED)[1]), 'not armed: it exited before stopping'
            poll, kill, wait = planner.poll, planner.kill, planner.wait
            def delayed_poll():
                if planner_state['killed'] and planner_state['deferred'] < 2:
                    planner_state['deferred'] += 1
                    return None
                return poll()
            def killed_now():
                kill()
                planner_state['killed'] = True
            def recorded_wait(timeout=None):
                if planner_state['killed']:
                    planner_state['waits'].append(timeout)
                return wait(timeout=timeout)
            planner.poll, planner.kill, planner.wait = delayed_poll, killed_now, recorded_wait
            driver = accounting_slices.Driver()
            driver.process, driver.plan = planner, plan
            self.account_driver = driver
        elif mode == 'accounting-timeout':
            # A planner whose exit is never seen: every wait times out at once, so the stop's bound runs out.
            import subprocess, tempfile
            from quarterdeck import accounting_slices
            class Unseen:
                returncode = None
                def __init__(self):
                    self.stdin = tempfile.TemporaryFile(dir=runtime)
                def poll(self):
                    return None
                def terminate(self):
                    pass
                def kill(self):
                    pass
                def wait(self, timeout=None):
                    raise subprocess.TimeoutExpired('planner', timeout)
            driver = accounting_slices.Driver()
            driver.process = Unseen()
            self.account_driver = driver
        elif mode == 'deferred-sample':
            self.service_sample = SimpleNamespace(close=lambda: False)
        elif mode == 'deferred-status':
            self.status_reader = SimpleNamespace(close=lambda: False)
        elif mode in ('store-error', 'deferred-store'):
            self.store = SimpleNamespace(close=fail)
        elif mode in ('thread', 'deferred-thread'):
            threading.Thread(target=Event().wait, name='generated-linger', daemon=True).start()
        self.loop_stamp('status')
        if mode.startswith('deferred'):
            stop = shutdown._controller
            if mode == 'deferred-observations':
                stop.observations.lost = True
            stop.relaunching = mode != 'deferred-delivery'
            stop.delivering = mode in ('deferred-both', 'deferred-delivery')
            os.kill(os.getpid(), signal.SIGTERM)
            stop.delivering = False
            if mode != 'deferred-active':
                stop.relaunching = False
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


@pytest.mark.parametrize("mode, status, fast, gate", [
    ("ordinary", 0, True, None),
    ("nonzero", 7, True, None),
    ("writer-timeout", 0, False, None),
    ("writer-error", 0, False, None),
    ("ledger-error", 0, False, "ledger"),
    ("accounting-incomplete", 0, False, "accounting"),
    ("accounting-reaped", 0, True, None),
    ("accounting-timeout", 0, False, "accounting"),
    ("delivery-pointer", 0, True, "journals"),
    ("request-claim", 0, True, "journals"),
    ("unknown-claim", 0, False, "journals"),
    ("deferred", 0, True, "deferred"),
    ("deferred-both", 0, True, "deferred"),
    ("deferred-delivery", 0, True, "deferred"),
    ("deferred-ledger", 0, False, "deferred"),
    ("deferred-status", 0, False, "deferred"),
    ("deferred-sample", 0, False, "deferred"),
    ("deferred-store", 0, False, "deferred"),
    ("deferred-active", 0, False, "deferred"),
    ("deferred-observations", 0, False, "deferred"),
    ("deferred-accounting", 0, False, "deferred"),
    ("deferred-usage", 0, False, "deferred"),
    ("deferred-unreadable", 0, False, "deferred"),
    ("deferred-refusal", 0, False, "deferred"),
    ("deferred-thread", 0, False, "deferred"),
    ("deferred-callback", 0, False, "deferred"),
    ("store-error", 0, False, "store"),
    ("usage-poll-incomplete", 0, False, "usage-poll"),
    ("thread", 0, False, "threads"),
    ("log-flush", 0, False, "log-flush"),
    ("callback-error", 0, False, "callback"),
    ("flush-error", 0, False, "flush"),
    ("lock-close", 0, False, "lock-close"),
    ("embedded", 0, False, None),
    ("startup-error", 2, False, None),
    ("maintenance", 0, False, None),
    ("other-command", 0, False, None),
])
def test_only_a_clean_standalone_service_uses_process_exit(tmp_path, mode, status, fast, gate):
    (tmp_path / "ship.toml").write_text('[ship]\nname = "synthetic"\noperator = "operator"\ncode = "checkout"\n')
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    result = subprocess.run([sys.executable, "-c", PROGRAM, str(tmp_path), mode],
                            env=environment, capture_output=True, text=True, timeout=15)
    if mode == "accounting-reaped":
        waits = json.loads((tmp_path / "planner-reaped").read_text())
        assert waits and all(0 < timeout <= 0.5 for timeout in waits)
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
            if mode.startswith("deferred") and mode != "deferred-active":
                events.insert(1, "stop-released")
            if gate is not None:
                events.append("stop-exit-refused")  # only the first refusal
            assert [row["event"] for row in rows if row["event"].startswith("stop-")] == events
            unwound, = (row for row in rows if row["event"] == "stop-unwound")
            assert type(unwound["ledger_close_ms"]) is int
            if gate is not None:
                signalled, = (row for row in rows if row["event"] == "stop-signal")
                refused = rows[-1]
                assert refused["event"] == "stop-exit-refused" and refused["gate"] == gate
                assert set(refused) == {"at", "event", "pid", "start", "stop_ns", "gate", "dropped_before",
                                        "leader", "journals", "deferrals"}
                assert set(refused["leader"]) == {"user", "system", "threads", "state", "rss_pages"}
                assert refused["leader"]["rss_pages"] > 0 and refused["leader"]["threads"] >= 1
                if mode == "deferred-delivery":
                    assert refused["deferrals"] == ["delivery"]
                if mode == "deferred-both":
                    assert refused["deferrals"] == ["delivery+relaunch"]
                    assert refused["journals"] == dict(delivery="present", claim="present", request="123456-select-123")
                if mode == "deferred-unreadable":
                    assert refused["journals"] == dict(delivery="present", claim="unreadable", request=None)
                if mode == "unknown-claim":
                    assert refused["journals"] == dict(delivery="clear", claim="unknown", request=None)
                assert (refused["pid"], refused["start"], refused["stop_ns"]) == (
                    signalled["pid"], signalled["start"], signalled["stop_ns"])
            if mode in ("ledger-error", "deferred-ledger"):
                assert any(row["event"] == "error" and row.get("step") == "ledger_close"
                           and row.get("error") == "OSError" for row in rows)
        if mode in ("delivery-pointer", "deferred-both", "deferred-unreadable"):
            assert (runtime / "service.delivery").read_text() == "retained"
        if mode in ("request-claim", "deferred-both", "unknown-claim"):
            claim = "generated" if mode == "unknown-claim" else "123456-select-123"
            assert (runtime / "requests" / (claim + ".claimed")).read_text() == "retained"
    if mode == "embedded":
        assert (tmp_path / "returned-to-caller").read_text() == "0"

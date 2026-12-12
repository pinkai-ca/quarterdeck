"""Whole-ship and named up with a private tmux and a loopback model listing."""

import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from quarterdeck import seat, service, ship, watch


class Models(BaseHTTPRequestHandler):
    def do_GET(self):
        code = self.server.models_status if self.path == '/v1/models' else 404
        self.send_response(code)
        self.end_headers()
        if code == 200:
            self.wfile.write(b'{"data":[{"id":"stand-in"}]}')

    def log_message(self, *args):
        pass


@pytest.fixture
def local_ship(drydock, tmux, tmp_path):
    # A bound socket reserves the port without accepting connections until serve() is called.
    server = HTTPServer(('127.0.0.1', 0), Models, bind_and_activate=False)
    server.server_bind()
    thread = None

    def serve(status):
        nonlocal thread
        server.models_status = status
        if thread is None:
            server.server_activate()
            thread = Thread(target=server.serve_forever)
            thread.start()

    file = drydock / 'ship.toml'
    text = file.read_text()
    text = ship.edit(text, 'seats.worker-1', 'up', False)
    file.write_text(text + f'''
[pools.loading]
provider = "local"
endpoint = "http://127.0.0.1:{server.server_port}/v1"

[seats.local-worker]
session = "crew"
role = "worker"
harness = "pi"
pool = "loading"
sandbox = false

[seats.local-helper]
session = "crew"
role = "worker"
harness = "pi"
pool = "loading"
sandbox = false

[seats.local-checker]
session = "crew"
role = "worker"
harness = "pi"
pool = "loading"
sandbox = false

[seats.later-worker]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
''')
    declared = ship.load(drydock)
    tools = tmp_path / 'programs'
    tools.mkdir()
    pi = tools / 'pi'
    pi.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo 0.79.0; exit 0; fi\nexec sleep 300\n')
    pi.chmod(0o700)
    home = tmp_path / 'home'
    home.mkdir()
    qd = Path(sys.executable).parent / 'qd'
    # No transport or home from the operator and no program on PATH except the stand-ins and system tools.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('QD_', 'TMUX', 'XDG_')) and not key.lower().endswith('_proxy')}
    env.update(HOME=str(home), QD_TMUX_SOCKET=tmux.socket,
               PATH=os.pathsep.join((str(tools), str(qd.parent), '/usr/bin', '/bin')))
    tmux.new_session('Synthetic bootstrap')
    tmux.kill_session('Synthetic bootstrap')

    def command(*args, code=0):
        result = subprocess.run([str(qd), '--ship', str(drydock), *args], cwd=drydock, env=env,
                                capture_output=True, text=True, timeout=45)
        assert result.returncode == code, (result.args, result.stdout, result.stderr)
        return result.stderr if code else result.stdout

    try:
        yield declared, command, serve
    finally:
        try:
            service.stop(declared.runtime)
        finally:
            if thread is not None:
                server.shutdown()
                thread.join()
            server.server_close()


def test_whole_up_continues_past_a_refused_local_endpoint_and_named_up_recovers(local_ship, tmux):
    declared, qd, serve = local_ship
    local = seat.Seat(declared, declared.seat('local-worker'), tmux)
    helper = seat.Seat(declared, declared.seat('local-helper'), tmux)
    checker = seat.Seat(declared, declared.seat('local-checker'), tmux)
    later = seat.Seat(declared, declared.seat('later-worker'), tmux)
    sleeping = seat.Seat(declared, declared.seat('worker-1'), tmux)

    startup = qd('up')
    for held in (local, helper, checker):
        line = next(line for line in startup.splitlines() if line.startswith(f'{held.name} left down: pool loading:'))
        assert 'Connection refused' in line and startup.index(line) < startup.index('later-worker up in')
    assert local.pane() is None and later.is_up and sleeping.pane() is None
    assert 'service started · pid' in startup and service.alive(declared.runtime)
    alert = 'pool loading unavailable: local-worker, local-helper, local-checker'
    assert alert in qd('status', '--line')

    named = qd('up', 'local-worker', code=2)
    assert 'local-worker: pool loading:' in named and 'Connection refused' in named
    assert local.pane() is None and later.is_up
    serve(503)
    assert 'answered 503 to /models' in qd('up')
    assert alert in qd('status', '--line')
    for held in (local, helper, checker):
        assert held.local_endpoint_hold()
    # The CLI can reuse an earlier publication. Collect the line from the
    # current holds on both sides of recovery, independent of the service tick.
    assert alert in watch.line(declared, tmux)
    serve(200)
    recovered = qd('up', 'local-worker')
    assert 'local-worker up in' in recovered and 'pool loading' in recovered
    assert local.is_up and later.is_up and sleeping.pane() is None
    assert not helper.is_up and not checker.is_up
    assert local.local_endpoint_hold() is None
    assert helper.local_endpoint_hold() and checker.local_endpoint_hold()
    assert 'local-helper up in' in qd('up') and helper.is_up and checker.is_up
    assert service.alive(declared.runtime)
    for recovered_seat in (local, helper, checker):
        assert recovered_seat.local_endpoint_hold() is None
    assert 'pool loading unavailable' not in watch.line(declared, tmux)


def test_whole_up_still_refuses_a_working_server_with_a_bad_models_route(local_ship, tmux):
    declared, qd, serve = local_ship
    serve(404)
    assert 'pool loading:' in (failure := qd('up', code=2)) and 'answered 404 to /models' in failure
    assert not service.alive(declared.runtime)
    assert not seat.Seat(declared, declared.seat('later-worker'), tmux).is_up
    assert 'pool loading unavailable' not in qd('status', '--line')

"""Synthetic readings for the local-engine watch. No socket, no systemd, no media command."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from quarterdeck import local_engines, ship as shipmod
from quarterdeck.ship import LocalEngine, LocalMedia, ShipError
from quarterdeck.watch import Facts

INVOCATION = 'ab' * 16
OTHER = 'cd' * 16
SECRET = 'REQUEST-BODY-MUST-NOT-BE-KEPT'
ORIGIN = 'http://127.0.0.1:8123'
READER = '/opt/synthetic/media-reader.py'
OTHER_READER = '/opt/synthetic/other-reader.py'


def _gpu(number: int) -> str:
    """A synthetic card id. Built at runtime so the source holds no session-shaped id."""
    return 'GPU-' + str(uuid.UUID(int=number))


CARD = _gpu(1)
OTHER_CARD = _gpu(2)


def metrics(running, waiting, prompt, generation, *, extra=b'', omit=()):
    lines = []
    if 'running' not in omit:
        lines.append(f'vllm:num_requests_running{{model="m"}} {running}')
        lines.append(f'vllm:num_requests_running{{model="n"}} 0')
    if 'waiting' not in omit:
        lines.append(f'vllm:num_requests_waiting{{model="m"}} {waiting}')
    if 'prompt' not in omit:
        lines.append(f'vllm:prompt_tokens_total{{model="m"}} {prompt}')
    if 'generation' not in omit:
        lines.append(f'vllm:generation_tokens_total{{model="m"}} {generation}')
    return extra + ('\n'.join(lines) + '\n').encode()


def sample(prompt='0', generation='0', running='0', waiting='0'):
    return (
        f'vllm:num_requests_running {running}\n'
        f'vllm:num_requests_waiting {waiting}\n'
        f'vllm:prompt_tokens_total {prompt}\n'
        f'vllm:generation_tokens_total {generation}\n'
    ).encode()


class World:
    def __init__(self, runtime: Path, *, media='free', listen=None, engines=None):
        runtime.mkdir(parents=True, exist_ok=True)
        self.runtime = runtime
        self.now = 0
        self.stamps = None
        self.pid = '10'
        self.invocation = INVOCATION
        self.active = 'active'
        self.enabled = True
        self.found = True
        self.running = 0
        self.waiting = 0
        self.prompt = 0
        self.generation = 0
        self.health = True
        self.metrics_up = True
        self.extra = b''
        self.omit = ()
        self.media = media
        self.recheck_pid = None
        self.recheck_from = 3
        self.fail_units = set()
        self.shows = 0
        self.fetches = 0
        self.restarts = []
        self.look_shows = 0
        self.media_calls = 0
        self.ship = SimpleNamespace(
            runtime=runtime,
            local_engines=engines if engines is not None else (LocalEngine(
                'model', 'model.service', ORIGIN, 'alpha', listen),),
            local_media=LocalMedia(READER, (('alpha', CARD), ('beta', OTHER_CARD))))

    def clock_now(self):
        if self.stamps is not None:
            self.now = next(self.stamps)
        return self.now

    def show(self, unit):
        self.shows += 1
        self.look_shows += 1
        if unit in self.fail_units:
            raise ValueError('unit state')
        if not self.found:
            return None
        pid = self.recheck_pid if self.recheck_pid and self.look_shows >= self.recheck_from else self.pid
        return {'enabled': self.enabled, 'active': self.active, 'pid': pid, 'invocation': self.invocation}

    def fetch(self, url, timeout):
        self.fetches += 1
        assert timeout == local_engines.HTTP_TIMEOUT
        assert url.startswith(ORIGIN + '/')
        if url.endswith('/health'):
            return (200, b'') if self.health else None
        if not self.metrics_up:
            return None
        return (200, metrics(self.running, self.waiting, self.prompt, self.generation,
                             extra=self.extra, omit=self.omit))

    def media_of(self, card):
        self.media_calls += 1
        return self.media

    def restart(self, unit):
        saved = json.loads((self.runtime / 'local-engines' / 'readings' / 'model.json').read_text())
        assert saved['unresolved'] is True and saved['issued'] is False and saved['attempt'] == self.now
        assert SECRET not in json.dumps(saved)
        self.restarts.append(unit)

    def look(self, permit=None):
        self.look_shows = 0
        return local_engines.look(self.ship, show=self.show, fetch=self.fetch, media=self.media_of,
                                  restart=self.restart, now=self.clock_now, permit=permit)

    def advance(self, seconds, step=30):
        lines = []
        left = seconds
        while left:
            jump = min(step, left)
            self.now += jump
            left -= jump
            lines = self.look()
        return lines

    def saved(self, name='model'):
        return json.loads((self.runtime / 'local-engines' / 'readings' / f'{name}.json').read_text())


def test_parse_metrics_accepts_integral_forms_and_rejects_the_rest():
    parsed = local_engines.parse_metrics(metrics(1, 2, 3, 4))
    assert parsed == {'running': 1, 'waiting': 2, 'prompt': 3, 'generation': 4}
    body = (
        'vllm:num_requests_running 1.0\n'
        'vllm:num_requests_running 0.0\n'
        'vllm:num_requests_waiting 2.0\n'
        'vllm:prompt_tokens_total{model="a"} 1.0\n'
        'vllm:prompt_tokens_total{model="b"} 2.0\n'
        'vllm:generation_tokens_total 1.234567e+06\n'
        'vllm:generation_tokens_total 0.0\n'
    ).encode()
    assert local_engines.parse_metrics(body) == {
        'running': 1, 'waiting': 2, 'prompt': 3, 'generation': 1234567}
    assert local_engines.parse_metrics(sample('9007199254740995'))['prompt'] == 9007199254740995
    assert local_engines.parse_metrics(sample('1.0'))['prompt'] == 1
    assert local_engines.parse_metrics(sample('0.0'))['prompt'] == 0
    assert local_engines.parse_metrics(sample('1.234567e+06'))['prompt'] == 1234567
    assert local_engines.parse_metrics(sample('1.5e+1'))['prompt'] == 15
    assert local_engines.parse_metrics(sample('1.000'))['prompt'] == 1
    longer = '1.' + ('0' * 30) + '1'
    for bad in ('1.5', '1.9', '1e+19', '-1', '+Inf', 'NaN', '1.0.0', '1.10', longer, '1.0 e+0'):
        assert local_engines.parse_metrics(sample(bad)) is None
    assert local_engines.parse_metrics(b'   \n' + sample('4'))['prompt'] == 4
    indented = sample('4').replace(b'vllm:prompt_tokens_total', b' vllm:prompt_tokens_total', 1)
    assert local_engines.parse_metrics(indented) is None
    assert local_engines.parse_metrics(metrics(1, 2, 3, 4, omit=('generation',))) is None
    assert local_engines.parse_metrics(b'# note\nvllm:prompt_tokens 9\n') is None
    assert local_engines.parse_metrics(sample(running='1.5')) is None


def test_parse_show_reads_identity_and_a_missing_unit():
    text = '\n'.join([
        'LoadState=loaded', 'ActiveState=active', 'SubState=running', 'UnitFileState=enabled',
        'MainPID=10', f'InvocationID={INVOCATION.upper()}'])
    assert local_engines.parse_show(text, 0) == {
        'enabled': True, 'active': 'active', 'pid': '10', 'invocation': INVOCATION}
    assert local_engines.parse_show('LoadState=not-found\nActiveState=inactive\n', 1) is None
    disabled = text.replace('UnitFileState=enabled', 'UnitFileState=disabled')
    assert local_engines.parse_show(disabled, 0)['enabled'] is False
    with pytest.raises(ValueError):
        local_engines.parse_show(text + '\n' + text, 0)


def test_idle_is_quiet_and_queued_work_does_not_restart(tmp_path):
    world = World(tmp_path)
    assert world.look() == []
    world.waiting = 3
    assert world.look() == ['model queued']
    assert world.restarts == []
    assert local_engines.status(world.ship) == ['model queued']


def test_a_moving_prompt_total_is_not_a_stall(tmp_path):
    world = World(tmp_path, media='free')
    world.running = 1
    world.prompt = 4
    world.generation = 9
    world.look()
    for _ in range(local_engines.STALL_S // 30):
        world.prompt += 1
        world.now += 30
        assert world.look() == []
    assert world.restarts == []


def test_a_freeze_under_the_window_does_not_restart(tmp_path):
    world = World(tmp_path)
    world.running = 1
    world.prompt = 5
    world.generation = 7
    world.extra = f'# {SECRET}\n'.encode()
    world.look()
    assert world.advance(local_engines.STALL_S - 30) == []
    assert world.restarts == []
    saved = world.saved()
    assert saved['stall_rule'] == 'unvalidated'
    assert SECRET not in json.dumps(saved)
    assert 'vllm:' not in json.dumps(saved)


def test_a_confirmed_stall_restarts_once_when_media_is_free(tmp_path):
    world = World(tmp_path, media='free')
    world.running = 1
    world.prompt = 5
    world.generation = 7
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']
    assert world.saved()['issued'] is True
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']
    assert 'model stalled' in Facts('ok', 0, 0, 0, local_engines=['model stalled']).line()


def test_playing_or_unknown_media_holds_without_consuming_the_attempt(tmp_path):
    for media in ('unknown', 'playing', 'later'):
        world = World(tmp_path / media, media=media)
        world.running = 1
        world.prompt = 1
        world.generation = 1
        world.look()
        assert world.advance(local_engines.STALL_S) == ['model media hold']
        assert local_engines.status(world.ship) == ['model media hold']
        assert world.restarts == []
        assert world.saved()['media_holds'] >= 1
        assert world.saved()['unresolved'] is False
        assert world.saved()['alarm'] is True
        assert 'model media hold' in Facts('ok', 0, 0, 0, local_engines=['model media hold']).line()


def test_an_undeclared_reader_holds_and_is_not_run(tmp_path):
    world = World(tmp_path)
    world.ship.local_media = None

    def media(card):
        return local_engines.read_media(world.ship, card, lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError('reader ran')))

    world.media_of = media
    world.running = 1
    world.prompt = 1
    world.generation = 1
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == []


def test_media_answers_and_a_changed_declaration(tmp_path):
    assert local_engines.MEDIA_TIMEOUT > 12
    seen = []

    def run(command, **kwargs):
        seen.append((command, kwargs['timeout']))
        return SimpleNamespace(stdout=b'free\n', returncode=0)

    ship = SimpleNamespace(local_media=LocalMedia(READER, (('alpha', CARD),)))
    assert local_engines.read_media(ship, 'alpha', run) == 'free'
    assert seen == [(['/usr/bin/python3', '-I', READER, '--once', '--uuid', CARD], local_engines.MEDIA_TIMEOUT)]
    for stdout, code, word in (
            (b'playing\n', 1, 'playing'), (b'unknown\n', 2, 'unknown'),
            (b'free\n', 1, 'unknown'), (b'free \n', 0, 'unknown'), (b'free\n\n', 0, 'unknown'),
            (b'Free\n', 0, 'unknown'), (b'', 0, 'unknown')):
        def once(command, stdout=stdout, code=code, **kwargs):
            return SimpleNamespace(stdout=stdout, returncode=code)
        assert local_engines.read_media(ship, 'alpha', once) == word

    def changed(command, **kwargs):
        ship.local_media = LocalMedia(OTHER_READER, ship.local_media.cards)
        return SimpleNamespace(stdout=b'free\n', returncode=0)

    ship.local_media = LocalMedia(READER, (('alpha', CARD),))
    assert local_engines.read_media(ship, 'alpha', changed) == 'unknown'
    assert local_engines.read_media(SimpleNamespace(local_media=None), 'alpha', run) == 'unknown'

    def timed_out(command, **kwargs):
        raise TimeoutError('reader')

    ship.local_media = LocalMedia(READER, (('alpha', CARD),))
    assert local_engines.read_media(ship, 'alpha', timed_out) == 'unknown'


def test_a_changed_process_on_recheck_consumes_the_attempt(tmp_path):
    world = World(tmp_path)
    world.recheck_pid = '11'
    world.running = 1
    world.prompt = 2
    world.generation = 2
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == []
    assert world.saved()['unresolved'] is True
    assert world.saved()['recheck_holds'] == 1
    world.recheck_pid = None
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == []


def test_a_stopped_service_or_a_removed_declaration_does_not_restart(tmp_path):
    stopped = World(tmp_path / 'stopped')
    stopped.running = 1
    stopped.prompt = 2
    stopped.generation = 2
    stopped.look()
    stopped.advance(local_engines.STALL_S - 30)
    stopped.now += 30
    assert stopped.look(permit=lambda _engine: False) == ['model stalled']
    assert stopped.restarts == []
    assert stopped.saved()['unresolved'] is False
    assert stopped.saved()['attempt'] is None

    removed = World(tmp_path / 'removed')
    removed.running = 1
    removed.prompt = 2
    removed.generation = 2
    removed.look()
    removed.advance(local_engines.STALL_S - 30)

    def media(card):
        removed.media_calls += 1
        if removed.media_calls >= 2:
            removed.ship.local_engines = ()
        return 'free'

    removed.media_of = media
    removed.now += 30
    assert removed.look(permit=lambda engine: engine in removed.ship.local_engines) == ['model stalled']
    assert removed.restarts == []
    assert removed.saved()['unresolved'] is True


def test_a_service_restart_keeps_the_unresolved_stall(tmp_path):
    world = World(tmp_path)
    world.running = 1
    world.prompt = 3
    world.generation = 3
    world.look()
    world.advance(local_engines.STALL_S)
    assert world.restarts == ['model.service']
    again = World(tmp_path)
    again.running = 1
    again.prompt = 3
    again.generation = 3
    again.now = world.now + 30
    assert again.look() == ['model stalled']
    assert again.restarts == []


def test_queued_work_keeps_the_alarm_until_healthy(tmp_path):
    world = World(tmp_path)
    world.running = 1
    world.prompt = 4
    world.generation = 4
    world.look()
    world.advance(local_engines.STALL_S)
    assert world.restarts == ['model.service']
    world.running = 0
    world.waiting = 2
    world.now += 30
    assert world.look() == ['model stalled']
    assert world.saved()['unresolved'] is True
    assert world.restarts == ['model.service']
    world.waiting = 0
    world.now += 30
    assert world.look() == []
    assert world.saved()['unresolved'] is False
    assert world.saved()['alarm'] is False


def test_a_gap_keeps_a_visible_stall_and_does_not_restart(tmp_path):
    world = World(tmp_path, media='playing')
    world.running = 1
    world.prompt = 4
    world.generation = 4
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model media hold']
    assert world.restarts == []
    world.now += local_engines.GAP_S + 1
    assert world.look() == ['model stalled']
    assert world.restarts == []
    assert world.saved()['gaps'] >= 1
    assert world.saved()['alarm'] is True


def test_cooldown_blocks_a_cleared_stall_until_it_elapses(tmp_path):
    world = World(tmp_path)
    world.running = 1
    world.prompt = 8
    world.generation = 8
    world.look()
    world.advance(local_engines.STALL_S)
    attempt = world.now
    state = world.saved()
    state['unresolved'] = False
    path = tmp_path / 'local-engines' / 'readings' / 'model.json'
    path.write_text(json.dumps(state))
    for _ in range(10):
        world.now += 30
        assert world.look() == ['model stalled']
    assert world.restarts == ['model.service']
    assert world.now - attempt < local_engines.COOLDOWN_S
    resumed = World(tmp_path)
    resumed.running = 1
    resumed.prompt = 8
    resumed.generation = 8
    resumed.now = world.now
    while resumed.now - attempt < local_engines.COOLDOWN_S:
        resumed.now += 30
        assert resumed.look() == ['model stalled']
        if resumed.now - attempt < local_engines.COOLDOWN_S:
            assert resumed.restarts == []
    assert resumed.restarts == ['model.service']
    assert resumed.saved()['issued'] is True


def test_a_gap_or_a_counter_reset_or_a_new_process_starts_the_window_over(tmp_path):
    def almost(name, change):
        world = World(tmp_path / name)
        world.running = 1
        world.prompt = 4
        world.generation = 4
        world.look()
        world.advance(2000)
        change(world)
        world.now += 30
        world.look()
        assert world.advance(local_engines.STALL_S - 30) == []
        assert world.restarts == []

    almost('gap', lambda world: setattr(world, 'now', world.now + local_engines.GAP_S))
    almost('reset', lambda world: setattr(world, 'prompt', world.prompt - 1))
    almost('identity', lambda world: (setattr(world, 'pid', '12'), setattr(world, 'invocation', OTHER)))


def test_a_late_reading_gaps_only_that_engine(tmp_path):
    engines = (
        LocalEngine('model', 'model.service', ORIGIN, 'alpha', None),
        LocalEngine('other', 'other.service', ORIGIN, 'beta', None),
    )
    world = World(tmp_path, engines=engines)
    world.running = 1
    world.prompt = 4
    world.generation = 4
    world.stamps = iter([0, 10, 80, 25])
    world.look()
    assert world.saved('model')['observed'] == 0
    assert world.saved('other')['observed'] == 10
    world.look()
    assert world.saved('model')['gaps'] == 1
    assert world.saved('model')['frozen_since'] == 80
    assert world.saved('other')['gaps'] == 0
    assert world.saved('other')['frozen_since'] == 10
    assert world.restarts == []


def test_down_and_long_start_alarm_without_a_restart(tmp_path):
    down = World(tmp_path / 'down')
    down.health = False
    down.metrics_up = False
    down.active = 'inactive'
    assert down.look() == []
    assert down.advance(120) == []
    assert down.advance(30) == ['model down']
    assert down.restarts == []
    failed = World(tmp_path / 'failed')
    failed.health = False
    failed.metrics_up = False
    failed.active = 'failed'
    failed.look()
    assert failed.advance(local_engines.DOWN_S) == ['model down']
    assert failed.restarts == []
    started = World(tmp_path / 'start')
    started.health = False
    started.metrics_up = False
    started.active = 'active'
    assert started.look() == []
    assert started.advance(120) == []
    assert started.advance(30) == ['model long start']
    assert started.restarts == []
    later = World(tmp_path / 'later', listen=600)
    later.health = False
    later.metrics_up = False
    later.active = 'activating'
    later.look()
    assert later.advance(150) == []
    assert later.advance(450) == ['model long start']
    assert later.restarts == []


def test_partial_endpoints_and_missing_metrics_are_unknown(tmp_path):
    world = World(tmp_path)
    world.health = True
    world.metrics_up = False
    world.active = 'inactive'
    assert world.look() == ['model unknown']
    world.health = False
    world.metrics_up = True
    world.omit = ('prompt',)
    assert world.look() == ['model unknown']
    assert world.restarts == []


def test_a_disabled_or_absent_unit_is_not_probed(tmp_path):
    world = World(tmp_path)
    world.enabled = False
    assert world.look() == []
    assert world.fetches == 0
    world.enabled = True
    world.found = False
    assert world.look() == []
    assert world.fetches == 0


def test_no_engines_clear_a_stale_status_without_creating_a_folder(tmp_path):
    bare = tmp_path / 'bare'
    bare.mkdir()
    empty = SimpleNamespace(runtime=bare, local_engines=())
    assert local_engines.look(empty, show=None, fetch=None, media=None, restart=None, now=lambda: 0) == []
    assert not (bare / 'local-engines').exists()
    stale_root = tmp_path / 'stale'
    folder = stale_root / 'local-engines'
    folder.mkdir(parents=True)
    (folder / 'status.json').write_text(json.dumps({'format': 1, 'lines': ['model stalled']}))
    stale = SimpleNamespace(runtime=stale_root, local_engines=())
    assert local_engines.look(stale, show=None, fetch=None, media=None, restart=None, now=lambda: 0) == []
    assert local_engines.status(stale) == []


def test_status_is_read_from_the_file_and_a_removed_engine_drops_out(tmp_path):
    world = World(tmp_path)
    world.waiting = 1
    assert world.look() == ['model queued']
    assert local_engines.status(world.ship) == ['model queued']
    path = world.runtime / 'local-engines' / 'status.json'
    path.write_text(json.dumps({'format': 1, 'lines': ['model down']}))
    assert local_engines.status(world.ship) == ['model down']
    world.ship.local_engines = ()
    assert world.look() == []
    assert local_engines.status(world.ship) == []


def test_an_engine_named_status_does_not_replace_the_phrase_file(tmp_path):
    world = World(tmp_path, engines=(LocalEngine('status', 'model.service', ORIGIN, 'alpha', None),))
    world.waiting = 1
    assert world.look() == ['status queued']
    reading = json.loads((tmp_path / 'local-engines' / 'readings' / 'status.json').read_text())
    phrases = json.loads((tmp_path / 'local-engines' / 'status.json').read_text())
    assert reading['waiting'] == 1
    assert phrases['lines'] == ['status queued']
    assert local_engines.status(world.ship) == ['status queued']


def test_one_engine_failing_does_not_skip_the_other(tmp_path):
    engines = (
        LocalEngine('model', 'model.service', ORIGIN, 'alpha', None),
        LocalEngine('other', 'other.service', ORIGIN, 'beta', None),
    )
    world = World(tmp_path, engines=engines)
    world.fail_units.add('model.service')
    world.waiting = 1
    lines = world.look()
    assert lines == ['model unknown', 'other queued']


def test_a_refused_restart_is_not_tried_again(tmp_path):
    world = World(tmp_path)

    def refuse(unit):
        saved = json.loads((tmp_path / 'local-engines' / 'readings' / 'model.json').read_text())
        assert saved['unresolved'] is True and saved['issued'] is False and saved['attempt'] == world.now
        world.restarts.append(unit)
        raise OSError('restart refused')

    world.restart = refuse
    world.running = 1
    world.prompt = 6
    world.generation = 6
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']
    assert world.saved()['issued'] is False
    assert world.saved()['unresolved'] is True
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']


def test_an_unreadable_reading_is_not_replaced_or_restarted(tmp_path):
    world = World(tmp_path)
    folder = tmp_path / 'local-engines' / 'readings'
    folder.mkdir(parents=True)
    path = folder / 'model.json'
    path.write_text('{')
    world.running = 1
    world.prompt = 1
    world.generation = 1
    assert world.look() == ['model unknown']
    assert path.read_text() == '{'
    assert world.restarts == []


def test_only_the_restart_attempt_is_synced(tmp_path, monkeypatch):
    syncs = []
    monkeypatch.setattr(os, 'fsync', lambda _fd: syncs.append(1))
    world = World(tmp_path)
    world.waiting = 1
    world.look()
    assert syncs == []
    world.waiting = 0
    world.running = 1
    world.look()
    assert syncs == []
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']
    assert len(syncs) == 2


def test_the_watch_thread_stops_without_a_probe(tmp_path, monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError('probed')

    monkeypatch.setattr(local_engines, 'show_unit', explode)
    monkeypatch.setattr(local_engines, 'fetch', explode)
    monkeypatch.setattr(local_engines, 'restart_unit', explode)
    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path, local_engines=(), local_media=None),
                              log=lambda *_args, **_kwargs: None)
    watch = local_engines.Watch(service, period=30)
    watch.start()
    watch.close(timeout=1)
    assert not watch.thread.is_alive()


def test_the_period_is_the_start_of_each_pass(tmp_path, monkeypatch):
    clock = {'t': 0.0}
    waits = []

    def slow_look(*_args, **_kwargs):
        clock['t'] += 20
        return []

    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path, local_engines=(), local_media=None),
                              log=lambda *_args, **_kwargs: None)
    watch = local_engines.Watch(service, period=30, clock=lambda: clock['t'])

    def wait(seconds):
        waits.append(seconds)
        clock['t'] += seconds
        if len(waits) >= 2:
            watch.stopping.set()
            return True
        return False

    watch.stopping.wait = wait
    monkeypatch.setattr(local_engines, 'look', slow_look)
    watch.run()
    assert waits == [10.0, 10.0]


def test_a_pass_longer_than_the_period_does_not_add_a_wait(tmp_path, monkeypatch):
    clock = {'t': 0.0}
    seen = {'n': 0}
    holder = {}

    def slow_look(*_args, **_kwargs):
        seen['n'] += 1
        clock['t'] += 40
        if seen['n'] >= 2:
            holder['watch'].stopping.set()
        return []

    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path, local_engines=(), local_media=None),
                              log=lambda *_args, **_kwargs: None)
    watch = local_engines.Watch(service, period=30, clock=lambda: clock['t'])
    holder['watch'] = watch

    def wait(_seconds):
        raise AssertionError('waited after a long pass')

    watch.stopping.wait = wait
    monkeypatch.setattr(local_engines, 'look', slow_look)
    watch.run()
    assert seen['n'] == 2


def _declare(tmp_path, body):
    (tmp_path / 'ship.toml').write_text(body)
    return shipmod.load(tmp_path)


def test_a_ship_declares_local_engines_and_the_media_reader(tmp_path):
    ship = _declare(tmp_path, f"""
[local_media]
reader = "{READER}"

[local_media.cards]
alpha = "{CARD}"

[local_engines.model]
unit = "model.service"
endpoint = "{ORIGIN}/"
card = "alpha"
listen_seconds = 600
""")
    assert ship.local_engines == (LocalEngine('model', 'model.service', ORIGIN, 'alpha', 600),)
    assert ship.local_media == LocalMedia(READER, (('alpha', CARD),))
    assert _declare(tmp_path, '[ship]\nname = "synthetic"\n').local_engines == ()
    assert _declare(tmp_path, '[ship]\nname = "synthetic"\n').local_media is None


@pytest.mark.parametrize('body,reason', [
    ('endpoint = "https://127.0.0.1:8123"\ncard = "alpha"\n', 'endpoint'),
    ('endpoint = "http://192.0.2.1:8123"\ncard = "alpha"\n', 'endpoint'),
    ('endpoint = "http://127.0.0.1:8123/v1"\ncard = "alpha"\n', 'endpoint'),
    ('endpoint = "http://127.0.0.1:8123"\ncard = "alpha"\nlisten_seconds = 149\n', 'listen_seconds'),
    ('endpoint = "http://127.0.0.1:8123"\ncard = "../card"\n', 'card'),
    ('endpoint = "http://127.0.0.1:8123"\ncard = "alpha"\nunit = "not a unit"\n', 'unit'),
])
def test_a_local_engine_declaration_is_refused(tmp_path, body, reason):
    prefix = '[local_engines.model]\n'
    if 'unit =' not in body:
        prefix += 'unit = "model.service"\n'
    with pytest.raises(ShipError, match=reason):
        _declare(tmp_path, prefix + body)


def test_a_media_declaration_is_refused(tmp_path):
    with pytest.raises(ShipError, match='reader'):
        _declare(tmp_path, '[local_media]\nreader = "media-reader.py"\n')
    with pytest.raises(ShipError, match='uuid'):
        _declare(tmp_path, f'[local_media]\nreader = "{READER}"\n\n[local_media.cards]\nalpha = "NOT-A-UUID"\n')
    lettered = uuid.UUID(int=0xAB)
    bare = str(lettered)
    lowered = 'gpu-' + str(lettered)
    upper = 'GPU-' + str(lettered).upper()
    for token in (bare, lowered, upper):
        with pytest.raises(ShipError, match='uuid'):
            _declare(tmp_path, f'[local_media]\nreader = "{READER}"\n\n[local_media.cards]\nalpha = "{token}"\n')


def test_read_media_rereads_the_current_ship_before_and_after_the_command():
    engine = LocalEngine('model', 'model.service', ORIGIN, 'alpha', None)
    good = SimpleNamespace(
        local_engines=(engine,), local_media=LocalMedia(READER, (('alpha', CARD), ('beta', OTHER_CARD))))
    other = SimpleNamespace(
        local_engines=(engine,), local_media=LocalMedia(OTHER_READER, (('alpha', CARD), ('beta', OTHER_CARD))))
    mapped = SimpleNamespace(
        local_engines=(engine,), local_media=LocalMedia(READER, (('alpha', OTHER_CARD), ('beta', CARD))))
    ran = []

    def run(command, **_kwargs):
        ran.append(tuple(command))
        return SimpleNamespace(stdout=b'free\n', returncode=0)

    def scripted(*ships):
        plan = list(ships)

        def source():
            return plan.pop(0) if plan else ships[-1]
        return source

    command = ('/usr/bin/python3', '-I', READER, '--once', '--uuid', CARD)
    assert local_engines.read_media(scripted(good, other), 'alpha', run) == 'unknown'
    assert local_engines.read_media(scripted(good, mapped), 'alpha', run) == 'unknown'
    assert ran == []
    assert local_engines.read_media(scripted(good, good, other), 'alpha', run) == 'unknown'
    assert local_engines.read_media(scripted(good, good, mapped), 'alpha', run) == 'unknown'
    assert ran == [command, command]

    def boom():
        raise OSError('ship')

    assert local_engines.read_media(boom, 'alpha', run) == 'unknown'
    assert ran == [command, command]


def test_a_new_ship_with_the_same_declaration_still_restarts(tmp_path):
    world = World(tmp_path)
    world.running = 1
    world.prompt = 5
    world.generation = 7
    good = world.ship

    def source():
        return SimpleNamespace(
            runtime=good.runtime,
            local_engines=good.local_engines,
            local_media=LocalMedia(READER, tuple(good.local_media.cards)),
        )

    world.ship = source
    world.look()
    assert world.advance(local_engines.STALL_S) == ['model stalled']
    assert world.restarts == ['model.service']


def test_each_declaration_gate_refuses_a_replaced_ship(tmp_path):
    def confirm(root, change_at, reader, card):
        world = World(root)
        world.running = 1
        world.prompt = 5
        world.generation = 7
        world.look()
        world.advance(local_engines.STALL_S - 30)
        good = world.ship
        bad = SimpleNamespace(
            runtime=good.runtime,
            local_engines=good.local_engines,
            local_media=LocalMedia(reader, (('alpha', card), ('beta', OTHER_CARD))),
        )
        calls = {'n': 0}

        def source():
            calls['n'] += 1
            if change_at is not None and calls['n'] == change_at:
                return bad
            return good

        world.ship = source
        world.now += 30
        world.look()
        return calls['n'], list(world.restarts)

    counted, restarted = confirm(tmp_path / 'same', None, READER, CARD)
    assert restarted == ['model.service']
    assert counted > 1
    changes = ((OTHER_READER, CARD), (READER, OTHER_CARD))
    for change_at in range(1, counted + 1):
        for reader, card in changes:
            _reads, restarts = confirm(tmp_path / f'{change_at}-{reader[-3:]}-{card[-4:]}', change_at, reader, card)
            assert restarts == []


def test_invalid_metrics_hold_and_do_not_clear_a_stall(tmp_path):
    held = World(tmp_path / 'held', media='playing')
    held.running = 1
    held.prompt = 1
    held.generation = 1
    held.look()
    assert held.advance(local_engines.STALL_S) == ['model media hold']
    held.prompt = '1.' + ('0' * 30) + '1'
    held.now += 30
    assert held.look() == ['model stalled']
    assert held.restarts == []
    assert held.saved()['alarm'] is True
    assert held.saved()['unresolved'] is False
    fresh = World(tmp_path / 'fresh')
    fresh.running = 1
    fresh.prompt = '1.' + ('0' * 30) + '1'
    fresh.generation = 1
    assert fresh.look() == ['model unknown']
    assert fresh.restarts == []


def test_permit_requires_the_current_reader_and_mapping(tmp_path):
    engine = LocalEngine('model', 'model.service', ORIGIN, 'alpha', None)
    good = SimpleNamespace(
        runtime=tmp_path, local_engines=(engine,), local_media=LocalMedia(READER, (('alpha', CARD),)))
    service = SimpleNamespace(ship=good, log=lambda *_args, **_kwargs: None)
    watch = local_engines.Watch(service, period=30)
    assert watch._permit(engine) is True
    service.ship = SimpleNamespace(runtime=tmp_path, local_engines=(engine,), local_media=None)
    assert watch._permit(engine) is False
    service.ship = SimpleNamespace(runtime=tmp_path, local_engines=(), local_media=good.local_media)
    assert watch._permit(engine) is False
    service.ship = SimpleNamespace(
        runtime=tmp_path, local_engines=(engine,),
        local_media=LocalMedia(READER, (('beta', OTHER_CARD),)))
    assert watch._permit(engine) is False

    class Broken:
        @property
        def ship(self):
            raise OSError('ship')

    watch.service = Broken()
    assert watch._permit(engine) is False
    service.ship = good
    watch.service = service
    watch.stopping.set()
    assert watch._permit(engine) is False

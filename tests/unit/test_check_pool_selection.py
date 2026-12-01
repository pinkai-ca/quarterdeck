"""Pool routing with declarations and inert stand-ins. No credentials or processes."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import check, check_capacity, cli, daily_live, disposable_lease, harness, install, keyfile, pool_fence
from quarterdeck import seat, setup, ship
from quarterdeck.ledger import Ledger
from quarterdeck.ship import Pool


NOW = datetime(2026, 12, 1, 23, tzinfo=timezone.utc)
SUB = Pool('plain', 'openai')
KEY_PAID = Pool('first', 'openai', api_key='keys:synthetic')
LOCAL = Pool('local', 'local', endpoint='http://127.0.0.1:1234/v1')
REMOTE = Pool('remote', 'elsewhere', endpoint='https://outside.invalid/v1')
LOCAL_PAID = replace(LOCAL, name='local-paid', api_key='keys:synthetic')
NO_CODEX = 'no compatible subscription or local pool is declared for codex'


def forbidden(*args, **kwargs):
    pytest.fail('unexpected read, call or start')


def with_pools(*pools):
    return SimpleNamespace(pools={pool.name: pool for pool in pools})


@pytest.fixture(autouse=True)
def no_credential_reads(monkeypatch):
    for operation in ('usable', 'problem', 'value', 'read'):
        monkeypatch.setattr(keyfile, operation, forbidden)


@pytest.mark.parametrize('readable', [True, False])
@pytest.mark.parametrize('pools', [(KEY_PAID, SUB), (SUB, KEY_PAID)])
def test_automatic_check_skips_keys_regardless_of_readability_or_order(monkeypatch, pools, readable):
    usability_calls = []

    def usability(pool):
        usability_calls.append(pool)
        return readable if pool.paid_by_key else True

    monkeypatch.setattr(keyfile, 'usable', usability)
    seen = []
    accepts = keyfile.accepts

    def accept(adapter, pool):
        seen.append(pool)
        return accepts(adapter, pool)

    monkeypatch.setattr(keyfile, 'accepts', accept)
    assert check.check_pool(with_pools(*pools), harness.get('codex')) == (SUB, None)
    assert seen == [SUB]
    assert usability_calls == []


def test_automatic_check_takes_the_first_compatible_keyless_loopback():
    other_subscription = Pool('other', 'openai')
    assert check.check_pool(with_pools(LOCAL_PAID, REMOTE, SUB, LOCAL), harness.get('pi')) == (LOCAL, None)
    assert check.check_pool(with_pools(LOCAL, KEY_PAID, SUB, other_subscription), harness.get('codex')) == (SUB, None)


@pytest.mark.parametrize('pools', [
    (),
    (KEY_PAID,),
    (LOCAL_PAID, REMOTE),
    (SimpleNamespace(name='unknown-kind', provider='openai', kind='unknown', paid_by_key=False),),
    (SimpleNamespace(name='unknown-payment', provider='openai', kind='subscription'),),
])
def test_unknown_or_missing_allowed_pool_never_reaches_compatibility_or_launch(monkeypatch, pools):
    monkeypatch.setattr(keyfile, 'accepts', forbidden)
    monkeypatch.setattr(check, '_version_in_runtime', forbidden)
    monkeypatch.setattr(check, 'temporary_seat', forbidden)
    adapter = harness.get('codex')
    origin = with_pools(*pools)
    assert check.check_pool(origin, adapter) == (None, NO_CODEX)
    rows, version = check._check(origin, 'codex', None, adapter)
    assert version is None
    assert str(rows[0]) == f'FAIL  pool · {NO_CODEX}; no check was started'


@pytest.mark.parametrize('entry', ['cli-full', 'cli-minimal', 'setup'])
@pytest.mark.parametrize('passes', [True, False])
def test_check_callers_bind_every_check_seat_to_one_subscription(tmp_path, monkeypatch, entry, passes):
    origin = with_pools(KEY_PAID, SUB, Pool('other', 'openai'))
    origin.runtime = tmp_path
    origin.workspace = tmp_path
    origin.seats = {}
    monkeypatch.setattr(check.check_outcome, 'publish', lambda *args, **kwargs: None)
    monkeypatch.setattr(disposable_lease, 'admit', lambda *args: None)
    monkeypatch.setattr(pool_fence, 'require', lambda *args: None)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda unused: None)
    monkeypatch.setattr(cli, 'load_ship', lambda args: origin)
    monkeypatch.setattr(ship, 'program_adapter', lambda origin, adapter: adapter)
    monkeypatch.setattr(check, '_version_in_runtime', lambda *args: '9.0.0')
    monkeypatch.setattr(check, 'program_where', lambda adapter: None)
    monkeypatch.setattr(check, 'program_found', lambda *args: True)
    specs = []

    @contextmanager
    def temporary(origin, tmux, spec, orders, purpose, **options):
        specs.append(spec)
        yield SimpleNamespace(ship=origin, trusted=tmp_path)

    monkeypatch.setattr(check, 'temporary_seat', temporary)
    monkeypatch.setattr(check, 'probe', lambda *args, **kw: [check.ProbeCheck('stand-in turn', passes)])
    monkeypatch.setattr(check, 'probe_wake', lambda *args: [check.ProbeCheck('stand-in wake', True)])
    if entry == 'setup':
        lines = [str(row) for row in setup.Operations().check(origin, 'codex')]
    else:
        words = ['check', 'codex', '--minimal'] if entry == 'cli-minimal' else ['check', 'codex']
        args = cli.build_parser().parse_args(words)
        lines = cli.cmd_check(args)
        assert args.exit_code == (0 if passes else 1)
    expected = 2 if passes and entry != 'cli-minimal' else 1
    assert [spec.pools for spec in specs] == [('plain',)] * expected
    assert any('pool plain' in line for line in lines)
    assert any(('PASS' if passes else 'FAIL') in line and 'stand-in turn' in line for line in lines)


def test_existing_check_parser_has_model_control_but_no_pool_choice(capsys):
    parser = cli.build_parser()
    assert parser.parse_args(['check', 'codex', '--model', 'synthetic-model']).model == 'synthetic-model'
    with pytest.raises(SystemExit) as refused:
        parser.parse_args(['check', 'codex', '--pool', 'first'])
    assert refused.value.code == 2
    assert 'unrecognized arguments: --pool first' in capsys.readouterr().err


@pytest.fixture
def nightly(tmp_path, monkeypatch):
    checks, walls = [], []
    blocked = set()
    origin = with_pools(KEY_PAID, SUB)
    origin.runtime = tmp_path
    origin.seats = {'desk': SimpleNamespace(role='desk')}
    monkeypatch.setattr(ship, 'fence', lambda origin: None)
    monkeypatch.setattr(check_capacity, 'reserve', lambda origin: nullcontext(None))
    monkeypatch.setattr(daily_live, 'ship_root', lambda scratch: tmp_path)
    monkeypatch.setattr(daily_live.Tmux, 'for_ship', lambda origin: None)
    monkeypatch.setattr(seat, 'seats', lambda *args: [])

    class Book:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def walls(self, origin, now, *, pool):
            walls.append(pool)
            return ['synthetic limit'] if pool in blocked else []

        usage = SimpleNamespace(rows=lambda pool: ())

    monkeypatch.setattr(Ledger, 'reading', lambda path: Book())

    def failed(origin, program, root, qd):
        chosen, _ = check.check_pool(origin, harness.get(program))
        checks.append((program, chosen.name))
        return daily_live.CheckRun(program, 1, 'synthetic failure')

    return origin, checks, walls, blocked, failed


def test_nightly_reads_only_the_subscription_wall_and_a_failed_check_is_final(nightly):
    origin, checks, walls, blocked, runner = nightly
    blocked.add('first')  # a key-pool wall must be irrelevant
    reading = dict(harness='codex', working_now=False, last_turn_ended=None)
    message, failed = daily_live.run(origin, now=NOW, readings=[reading], runner=runner)
    assert walls == ['plain', 'plain']
    assert checks == [('codex', 'plain')]
    assert failed and 'codex: not used that day; check failed (exit 1)\nsynthetic failure' in message.body
    assert 'first' not in message.body


def test_nightly_reports_the_subscription_wall_and_does_not_try_another_pool(nightly):
    origin, checks, walls, blocked, _ = nightly
    origin.pools.update(later=Pool('later', 'openai'))
    blocked.add('plain')
    assert daily_live.wall_reason(origin, 'codex', NOW) == 'pool plain is at its limit: synthetic limit; try again the next night'
    reading = dict(harness='codex', working_now=False, last_turn_ended=None)
    message, failed = daily_live.run(origin, now=NOW, readings=[reading], runner=forbidden)
    assert walls == ['plain', 'plain']
    assert not failed and not checks
    assert 'codex: not tested: pool plain is at its limit: synthetic limit; try again the next night' in message.body


def test_nightly_reports_only_key_pools_without_reading_walls_or_starting(nightly, monkeypatch):
    origin, checks, walls, _, _ = nightly
    del origin.pools['plain']
    for name in ('ship_root', 'open_private', 'invoke'):
        monkeypatch.setattr(daily_live, name, forbidden)
    monkeypatch.setattr(check_capacity, 'reserve', forbidden)
    monkeypatch.setattr(Ledger, 'reading', forbidden)
    reading = dict(harness='codex', working_now=False, last_turn_ended=None)
    message, failed = daily_live.run(origin, now=NOW, readings=[reading])
    assert not failed and not checks and not walls
    assert f'codex: not tested: {NO_CODEX}; try again the next night' in message.body
    assert 'first' not in message.body


def test_pool_only_program_is_reported_with_an_unusable_declaration(nightly, monkeypatch):
    origin, _, walls, _, _ = nightly
    assert daily_live.pooled(origin, []) == []
    origin.pools['explicit'] = Pool('explicit', 'meta', api_key='keys:synthetic')
    expected = dict(harness='muse', working_now=None, last_turn_ended=None)
    assert daily_live.pooled(origin, []) == [expected]
    prior = dict(harness='muse', working_now=True)
    assert daily_live.pooled(origin, [prior]) == [prior]
    monkeypatch.setattr(daily_live.program_use, 'collect', lambda *args: ([], None))
    monkeypatch.setattr(check_capacity, 'reserve', forbidden)
    message, failed = daily_live.run(origin, now=NOW, runner=forbidden)
    assert not failed and not walls
    assert ('muse: not tested: no compatible subscription or local pool is declared for muse; '
            'try again the next night') in message.body


DECLARATION = '''\
[ship]
name = "synthetic"
operator = "operator"
{code}

[pools.first]
provider = "openai"
api_key = "keys:synthetic"

[pools.plain]
provider = "openai"
'''


def declaration(tmp_path, code='code = "checkout"'):
    folder = tmp_path / 'origin'
    folder.mkdir()
    path = folder / 'ship.toml'
    path.write_text(DECLARATION.format(code=code))
    return ship.load(folder)


def test_invoke_rechecks_the_copied_pool_before_preparing_a_throwaway(tmp_path, monkeypatch):
    origin = declaration(tmp_path)
    origin.file.write_text(origin.file.read_text().split('[pools.plain]')[0])
    monkeypatch.setattr(daily_live, '_release', lambda tmux, folder: None)
    monkeypatch.setattr(daily_live, 'open_private', forbidden)
    monkeypatch.setattr(pool_fence, 'mark', forbidden)
    run = daily_live.invoke(origin, 'codex', tmp_path / 'scratch')
    assert run.not_tested == 'the declared check pool changed; try again the next night'
    assert run.exit_code is None and run.socket is None
    monkeypatch.setattr(daily_live.shutil, 'copytree', forbidden)
    run = daily_live.invoke(ship.load(origin.folder), 'codex', tmp_path / 'no-copy')
    assert run.not_tested == f'{NO_CODEX}; try again the next night'
    assert not (tmp_path / 'no-copy').exists()


@pytest.mark.parametrize('matching', [True, False])
def test_nightly_does_not_delegate_to_a_different_installed_selector(tmp_path, monkeypatch, matching):
    origin = declaration(tmp_path, '')
    monkeypatch.setattr(pool_fence, 'mark', lambda *args: None)
    monkeypatch.setattr(pool_fence, 'stage_copy', lambda *args, **kw: None)
    monkeypatch.setattr(pool_fence, 'bind_socket', lambda *args: None)
    monkeypatch.setattr(ship, 'fence', lambda *args: None)
    monkeypatch.setattr(ship, 'stage_program_pin', lambda *args: None)
    monkeypatch.setattr(daily_live, '_release', lambda tmux, folder: None)
    monkeypatch.setattr(daily_live, '_child_env', lambda folder, socket: {})
    loaded = {'commit': 'a' * 40, 'package_digest': 'b' * 64}
    monkeypatch.setattr(install, 'LOADED_COPY', loaded)
    monkeypatch.setattr(install, 'stage_disposable_copy', lambda *args: tmp_path / 'unused-qd')
    monkeypatch.setattr(install, 'installed', lambda *args: loaded if matching else {**loaded, 'commit': 'c' * 40})
    calls = []
    if matching:
        monkeypatch.setattr(daily_live, 'open_private', lambda *args: SimpleNamespace(socket='synthetic'))
        monkeypatch.setattr(daily_live, 'start_private', lambda tmux: None)
        monkeypatch.setattr(disposable_lease, 'admit', lambda *args: None)
        monkeypatch.setattr(disposable_lease, 'pin_server', lambda *args: None)

        def child(argv, **kwargs):
            calls.append(argv)
            copied = ship.load(argv[2])
            assert check.check_pool(copied, harness.get('codex')) == (SUB, None)
            return SimpleNamespace(returncode=1, stdout='synthetic failure', stderr='')

        monkeypatch.setattr(daily_live.subprocess, 'run', child)
    else:
        monkeypatch.setattr(daily_live, 'open_private', forbidden)
        monkeypatch.setattr(daily_live.subprocess, 'run', forbidden)
    run = daily_live.invoke(origin, 'codex', tmp_path / 'scratch')
    if matching:
        assert run.exit_code == 1 and run.output == 'synthetic failure'
        assert len(calls) == 1 and calls[0][3:] == ['check', 'codex', '--minimal']
    else:
        assert run.not_tested == 'the installed framework could not be matched to this nightly run; try again the next night'
        assert run.exit_code is None and run.socket is None and not calls

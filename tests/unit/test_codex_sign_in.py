"""The Codex pool's sign-in, read from a generated auth file in the program's own format (codex-rs login:
AuthDotJson, parse_jwt_expiration), by a fixed clock. Every token field carries one marker; it must reach no
output, log or exception. No real credential is read and nothing is written.
"""

import base64
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import credential
from quarterdeck.harness import claude_sign_in, codex_sign_in
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.ship import Pool

MARKER = 'qd-generated-codex-token-marker-5b81e0'
NOW = datetime(2032, 5, 1, 12, 0, tzinfo=timezone.utc)
POOL = Pool('generated', 'codex')


def part(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')


def jwt(**claims) -> str:
    return '.'.join((part({'alg': 'none', 'kid': MARKER}),
                     part({**claims, 'sub': MARKER, 'email': MARKER, 'https://api.openai.com/auth': {'chatgpt_account_id': MARKER}}),
                     part(MARKER)))


def auth(tmp_path, *, exp=None, refresh=True, data=None, mode=0o600, name='auth.json') -> Path:
    path = tmp_path / name
    if data is None:
        access = jwt(exp=exp) if exp is not None else jwt()
        tokens = dict(id_token=jwt(exp=exp or 1, email=MARKER), access_token=access, account_id=MARKER)
        if refresh:
            tokens['refresh_token'] = MARKER
        data = dict(OPENAI_API_KEY=None, tokens=tokens, last_refresh='2032-05-01T11:00:00Z')
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    path.chmod(mode)
    return path


def word(path) -> str:
    return credential.sign_in_status(POOL, path, NOW)


@pytest.mark.parametrize(('offset', 'refresh', 'expected'), [
    (3600, True, 'valid'),
    (601, True, 'valid'),
    (600, True, 'renewable'),  # within the ten-minute margin: renewable, never valid
    (-60, True, 'renewable'),
    (-60, False, 'expired'),
    (600, False, 'expired'),
    (3600, False, 'unknown'),  # access still good but nothing to renew it with: not proved valid
], ids=['an hour left', 'just past the margin', 'at the margin', 'ended, renewable', 'ended, nothing to renew',
        'at the margin, nothing to renew', 'good, nothing to renew'])
def test_the_word_follows_the_access_token_s_own_end(tmp_path, offset, refresh, expected):
    assert word(auth(tmp_path, exp=int(NOW.timestamp()) + offset, refresh=refresh)) == expected


@pytest.mark.parametrize('data', [
    {'OPENAI_API_KEY': MARKER},  # a key: never a subscription sign-in, never 'valid'
    {'OPENAI_API_KEY': None, 'agent_identity': {'id': MARKER}},
    {'OPENAI_API_KEY': None, 'personal_access_token': MARKER},
    {'OPENAI_API_KEY': None, 'tokens': {'access_token': 'not-a-jwt-' + MARKER, 'refresh_token': MARKER}},
    {'OPENAI_API_KEY': None, 'tokens': {'access_token': f'a.{MARKER}.c', 'refresh_token': MARKER}},
    {'OPENAI_API_KEY': None, 'tokens': {'access_token': jwt(), 'refresh_token': MARKER}},  # no exp
    {'OPENAI_API_KEY': None, 'tokens': {'access_token': jwt(exp='soon'), 'refresh_token': MARKER}},
    {'OPENAI_API_KEY': None, 'tokens': {'refresh_token': MARKER}},
    [MARKER],
], ids=['key', 'agent identity', 'personal access token', 'malformed token', 'undecodable payload', 'missing exp',
        'exp not a number', 'no access token', 'not an object'])
def test_what_proves_no_subscription_sign_in_reads_unknown(tmp_path, data):
    assert word(auth(tmp_path, data=data)) == 'unknown'


def test_a_link_is_never_followed(tmp_path):
    target = auth(tmp_path, exp=int(NOW.timestamp()) + 3600, name='real.json')
    (tmp_path / 'auth.json').symlink_to(target)
    assert word(tmp_path / 'auth.json') == 'unreadable'


@pytest.mark.parametrize('mode', [0o644, 0o640, 0o400, 0o700], ids=oct)
def test_any_mode_but_0600_is_unreadable(tmp_path, mode):
    assert word(auth(tmp_path, exp=int(NOW.timestamp()) + 3600, mode=mode)) == 'unreadable'


def test_another_owner_is_unreadable(tmp_path, monkeypatch):
    path = auth(tmp_path, exp=int(NOW.timestamp()) + 3600)
    real = os.fstat
    monkeypatch.setattr(codex_sign_in.os, 'fstat', lambda fd: SimpleNamespace(
        **{name: getattr(real(fd), name) for name in ('st_mode', 'st_size')}, st_uid=os.getuid() + 1))
    assert word(path) == 'unreadable'


def test_an_oversized_file_is_unreadable(tmp_path):
    data = {'OPENAI_API_KEY': None, 'pad': 'x' * (codex_sign_in.MAX_BYTES + 1),
            'tokens': {'access_token': jwt(exp=int(NOW.timestamp()) + 3600), 'refresh_token': MARKER}}
    assert word(auth(tmp_path, data=data)) == 'unreadable'


@pytest.mark.parametrize('text', ['{' + MARKER, '', '\x00' + MARKER], ids=['broken JSON', 'empty', 'binary'])
def test_a_file_that_is_not_json_is_unreadable(tmp_path, text):
    assert word(auth(tmp_path, data=text)) == 'unreadable'


def test_a_folder_is_unreadable_and_a_missing_file_is_no_credential(tmp_path):
    folder = tmp_path / 'auth.json'
    folder.mkdir(mode=0o700)
    assert word(folder) == 'unreadable'
    assert word(tmp_path / 'absent.json') == 'no-credential'


def test_the_marker_reaches_no_output_log_or_exception(tmp_path, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    seen = []
    cases = [auth(tmp_path, exp=int(NOW.timestamp()) + 3600, name='a.json'),
             auth(tmp_path, data='{' + MARKER, name='b.json'),
             auth(tmp_path, data={'tokens': {'access_token': f'a.{MARKER}.c'}}, name='c.json'),
             auth(tmp_path, exp=1, mode=0o644, name='d.json')]
    for path in cases:
        seen.append(word(path))
        try:
            seen.append(repr(codex_sign_in.reading(path, NOW)))
        except claude_sign_in.Unreadable as error:
            seen.append(str(error))
            seen.append(repr(error.__cause__))
            seen.append(repr(error.__context__))
    out = capsys.readouterr()
    text = '\n'.join(seen) + caplog.text + out.out + out.err
    assert MARKER not in text
    assert sorted(path.name for path in tmp_path.iterdir()) == ['a.json', 'b.json', 'c.json', 'd.json'], 'nothing written'


def test_the_reading_returns_no_token_value():
    fields = {field for field in claude_sign_in.SignIn.__dataclass_fields__}
    assert fields == {'access_expiry', 'refresh_usable', 'grant_end', 'has_access'}, 'an end and booleans only'


def test_ordering_and_settlement_keep_reading_freshness_unchanged(tmp_path):
    path = auth(tmp_path, exp=int(NOW.timestamp()) + 3600)
    assert CodexHarness().freshness(path) == (0.0, path.stat().st_mtime)


def test_claude_s_words_are_unchanged(tmp_path):
    from quarterdeck.harness.claude import ClaudeHarness
    path = tmp_path / '.credentials.json'
    later = int(NOW.timestamp() * 1000) + 3600_000
    path.write_text(json.dumps({'claudeAiOauth': {'accessToken': 'a', 'refreshToken': 'r', 'expiresAt': later}}))
    assert credential.sign_in_status(Pool('generated', 'anthropic'), path, NOW) == 'valid'
    assert getattr(ClaudeHarness, 'sign_in_reading', None) is None, 'Claude keeps its own route'


# -- the mode, the end's range, the size caps and the folder ---------------------------------------------------------

GOOD = int(NOW.timestamp()) + 3600


def good(**top):
    return {'OPENAI_API_KEY': None, 'tokens': {'access_token': jwt(exp=GOOD), 'refresh_token': MARKER}, **top}


@pytest.mark.parametrize(('top', 'expected'), [
    ({}, 'valid'), ({'auth_mode': 'chatgpt'}, 'valid'),
    ({'auth_mode': 'apikey'}, 'unknown'), ({'auth_mode': 'chatgptAuthTokens'}, 'unknown'),
    ({'auth_mode': 'headers'}, 'unknown'), ({'OPENAI_API_KEY': MARKER}, 'unknown'),
    ({'agent_identity': {'id': MARKER}}, 'unknown'), ({'personal_access_token': MARKER}, 'unknown'),
    ({'bedrock_api_key': {'key': MARKER}}, 'unknown'), ({'bedrock_access_keys': {'id': MARKER}}, 'unknown'),
], ids=['no mode', 'chatgpt', 'apikey', 'host tokens', 'headers', 'a key beside tokens', 'an agent beside',
        'a personal token beside', 'a Bedrock key beside', 'Bedrock keys beside'])
def test_only_a_subscription_sign_in_gets_a_word(tmp_path, top, expected):
    assert word(auth(tmp_path, data=good(**top))) == expected


@pytest.mark.parametrize('exp', [True, float(GOOD), str(GOOD), 1577836800, 1000,
                                 int(NOW.timestamp()) + 30 * 24 * 3600 + 1, -GOOD],
                         ids=['a bool', 'a float', 'a string', '2020 itself', 'the 1970s', 'past thirty days', 'negative'])
def test_only_a_plain_integer_end_in_range_counts(tmp_path, exp):
    data = good()
    data['tokens']['access_token'] = jwt(exp=exp)
    assert word(auth(tmp_path, data=data)) == 'unknown'


def test_thirty_days_from_now_is_still_in_range(tmp_path):
    data = good()
    data['tokens']['access_token'] = jwt(exp=int(NOW.timestamp()) + 30 * 24 * 3600)
    assert word(auth(tmp_path, data=data)) == 'valid'


def test_an_oversized_access_token_is_not_decoded(tmp_path):
    data = good()
    data['tokens']['access_token'] = jwt(exp=GOOD, pad='x' * codex_sign_in.MAX_TOKEN)
    assert word(auth(tmp_path, data=data)) == 'unknown'


@pytest.mark.parametrize('mode', [0o770, 0o755 | 0o002, 0o720], ids=['group writable', 'others writable', 'group w'])
def test_a_folder_others_can_write_is_unreadable(tmp_path, mode):
    folder = tmp_path / 'home'
    folder.mkdir()
    path = auth(folder, data=good())
    folder.chmod(mode)
    try:
        assert word(path) == 'unreadable'
    finally:
        folder.chmod(0o700)


def test_a_folder_of_another_owner_is_unreadable(tmp_path, monkeypatch):
    folder = tmp_path / 'home'
    folder.mkdir(mode=0o700)
    path = auth(folder, data=good())
    real = os.fstat

    def fstat(fd):
        info = real(fd)
        import stat as stat_module
        if stat_module.S_ISDIR(info.st_mode):
            return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, st_uid=os.getuid() + 1)
        return info
    monkeypatch.setattr(codex_sign_in.os, 'fstat', fstat)
    assert word(path) == 'unreadable'


# -- the words inform; no caller acts on them ------------------------------------------------------------------------

@pytest.fixture
def recovering(tmp_path, monkeypatch):
    """A seat whose launch on a pool met an authentication failure, its pool file a generated one."""
    from quarterdeck import auth_failure
    path = auth(tmp_path, data=good())
    holder = {}

    def seat_on(pool):
        launched = SimpleNamespace(pool=pool.name, at='2032-05-01T11:00:00+00:00')
        return SimpleNamespace(launched=lambda: launched, ship=SimpleNamespace(pools={pool.name: pool}),
                               is_up=True, session=SimpleNamespace(human=False), name='generated')
    monkeypatch.setattr(credential, 'pool_file', lambda pool: holder.get('path', path))
    return auth_failure, seat_on, holder, path


def test_codex_words_inform_and_never_start_a_recovery(recovering):
    auth_failure, seat_on, holder, path = recovering
    seat = seat_on(POOL)
    observation = auth_failure.pool_observation(seat, NOW)
    assert observation == ('reported valid', None, False)
    assert observation[0] not in auth_failure.USABLE, 'nothing that acts on a usable word acts on it'
    assert auth_failure._decision(seat, None, None, observation, NOW) == 'attention'


def test_an_unreadable_or_unknown_codex_file_reads_unknown_to_recovery(recovering, tmp_path):
    auth_failure, seat_on, holder, path = recovering
    path.chmod(0o644)
    assert auth_failure.pool_observation(seat_on(POOL), NOW)[0] == 'unknown', 'never valid by default'


def test_the_status_names_a_codex_word_as_informing_only(recovering, monkeypatch):
    auth_failure, seat_on, holder, path = recovering
    import time
    data = good()
    data['tokens']['access_token'] = jwt(exp=int(time.time()) + 3600)  # detail reads the real clock
    holder['path'] = auth(path.parent, data=data, name='now.json')
    monkeypatch.setattr(auth_failure, '_attempt', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'first_failure', lambda *a, **k: False)
    text = auth_failure.detail(seat_on(POOL))
    assert 'informing only; needs attention' in text and 'valid' in text


def test_login_needed_is_unchanged_for_a_codex_pool(tmp_path, monkeypatch):
    path = auth(tmp_path, exp=int(NOW.timestamp()) - 60, refresh=False)
    ship = SimpleNamespace(pools={'generated': POOL})
    monkeypatch.setattr(credential, 'pool_file', lambda pool: path)
    assert credential.login_needed(ship, NOW) == [], 'the grant kind decides it, as before: never from this word'


def test_a_folder_whose_metadata_cannot_be_read_is_unreadable_and_leaks_nothing(tmp_path, monkeypatch):
    folder = tmp_path / 'home'
    folder.mkdir(mode=0o700)
    path = auth(folder, data=good())
    real = os.fstat

    def fstat(fd):
        import stat as stat_module
        if stat_module.S_ISDIR(real(fd).st_mode):
            raise OSError(5, MARKER)  # the folder's own metadata fails; its message must reach nothing
        return real(fd)
    monkeypatch.setattr(codex_sign_in.os, 'fstat', fstat)
    before = len(os.listdir('/proc/self/fd'))
    assert word(path) == 'unreadable'
    with pytest.raises(claude_sign_in.Unreadable) as raised:
        codex_sign_in.reading(path, NOW)
    assert MARKER not in str(raised.value) and raised.value.__cause__ is None
    assert len(os.listdir('/proc/self/fd')) == before, 'the folder is closed on this path too'

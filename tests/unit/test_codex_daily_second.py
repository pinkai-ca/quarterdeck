"""One reviewed successor to a scheduled Codex hold. All evidence is generated."""
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from quarterdeck import cli, copy_state, install, post, program_bundle, release_qualification as fixed, retry_caller
from quarterdeck.harness import codex_cases, codex_release as source, codex_signature as signature
from quarterdeck.ship import ProgramPin, ShipError


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
REVIEW = 'ord-20300101-0000-captain-abcd'
COMMIT = '8' * 40
ORIGINAL_DAY = '2026-01-05'
NOW = datetime(2026, 1, 6, 9, tzinfo=UTC)
PRIOR = 'a' * 64
CURRENT = 'b' * 64


def save(path, row):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + '\n')
    path.chmod(0o600)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def held(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True)
    root = runtime / 'program-releases' / 'codex'
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    target = source.TARGETS['x86_64']
    monkeypatch.setattr(source, '_target', lambda: target)
    monkeypatch.setattr(codex_cases, 'contract', lambda: CURRENT)

    version = '0.100.2'
    tag = signature.tag(version)
    old = programs / source.bundle_name('0.100.1', target, '0' * 64)
    baseline = ProgramPin('codex', old / source.ENTRY, '0' * 64, old)
    ship = SimpleNamespace(folder=tmp_path, runtime=runtime, program_pins={'codex': baseline}, release_sources=('codex',),
                           seats={'captain': SimpleNamespace(role='captain'), 'deputy': SimpleNamespace(role='first-officer')})
    installed = SimpleNamespace(checkout=False, qd=runtime / 'bin' / 'qd', warning=None, fact={'commit': COMMIT})
    monkeypatch.setattr(copy_state, 'select', lambda folder: installed if folder == tmp_path else pytest.fail('folder'))
    monkeypatch.setattr(install, 'running_from', lambda folder: folder == installed.qd.parent)
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: retry_caller.Caller('deputy', 'generated'))
    tree = programs / 'staged'
    tree.mkdir(mode=0o700)
    (tree / 'bin').mkdir(mode=0o700)
    entry = tree / source.ENTRY
    entry.write_bytes(b'generated')
    entry.chmod(0o500)
    digest = program_bundle.bundle_digest(tree, source.ENTRY)
    tree = tree.rename(programs / source.bundle_name(version, target, digest))
    pin = ProgramPin('codex', tree / source.ENTRY, digest, tree)

    archive = f'codex-package-{target}.tar.zst'
    url = f'{source.REPOSITORY}/releases/download/{tag}/{archive}'
    candidate = source.Candidate(version, target, archive, url, '1' * 64, 10, url + '.sigstore', 20)
    signed = signature.Signed(signature.identity(version), signature.ISSUER, 1, 2, '2' * 64, '3' * 64)
    verifier = SimpleNamespace(cosign_sha256='4' * 64, trusted_root_sha256='5' * 64)
    row = source.receipt(candidate, signed, pin, verifier)
    day = ORIGINAL_DAY
    daily = root / 'state.json'
    daily_hash = save(daily, asdict(source.State(used_date=day, result='staged', version=version, candidate=row,
                                                qualification='held')))

    def campaign(contract):
        return root / (fixed.FIXED_PREFIX + fixed._fixed_key(source.release(row, contract)))

    first = campaign(PRIOR) / 'state.json'
    second = campaign(CURRENT) / 'state.json'
    state_hash = save(first, asdict(fixed.State(asdict(source.release(row, PRIOR)), list(codex_cases.CASES),
                                                used_date=day, failures=1, result='held', reserved='launch',
                                                reason='case outcome unknown', measurement_contract=PRIOR)))
    failure = first.with_name('first-failure.json')
    failure_hash = save(failure, dict(format=1, case='launch', phase='delivery', reason='delivery-unconfirmed'))
    approval = source.DailySecond(tag, target, candidate.archive_sha256, digest, 'delivery-unconfirmed')
    monkeypatch.setattr(source, 'AUTHORIZED', (approval,))
    (runtime / 'post').mkdir(mode=0o700)
    review = post.Store(runtime).dir / f'{REVIEW}.json'
    review.parent.mkdir(mode=0o700, parents=True)
    line = (f'Approve Codex attempt 2 {tag} {target} archive={candidate.archive_sha256} bundle={digest} '
            f'daily={daily_hash} prior={PRIOR} fixed={state_hash} failure={failure_hash} '
            f'reason=delivery-unconfirmed installed={COMMIT} contract={CURRENT}')
    message = post.Message(REVIEW, 'order', 'captain', 'deputy', NOW, line)
    review.write_text(message.to_json())
    review.chmod(0o600)
    name = source._authorization_name(tag, target)
    spend = root / source.RETRY_AUTHORIZATIONS / name
    calls = []

    @contextmanager
    def driver(*args):
        yield None, lambda case, *rest: case.encode()

    def invoke(origin, program, scratch, qd, *, exercise, after_teardown, artifact, discovered, stopped_at=None):
        assert origin is ship and program == 'codex' and artifact == pin and discovered is True
        assert load(spend)['state'] == 'consumed' and load(spend)['qualification'] is None
        assert load(second)['result'] == 'attempting' and load(second)['teardown_pending'] is True
        calls.append(artifact)
        exercise(None, None, None, None)
        after_teardown(True)
        return SimpleNamespace(exit_code=0, retained=None)

    monkeypatch.setattr(codex_cases, 'driver', driver)
    monkeypatch.setattr(fixed.daily_live, 'invoke', invoke)
    monkeypatch.setattr(fixed, '_log_home', lambda *args: None)

    def retry(clock=lambda: NOW, review_id=REVIEW):
        return source.qualify_reviewed_retry(ship, tag, candidate.archive_sha256, review_id, clock=clock)

    return SimpleNamespace(ship=ship, root=root, daily=daily, first=first, second=second, failure=failure,
                           message=message, installed=installed,
                           pin=pin, approval=approval, review=review, spend=spend, calls=calls, retry=retry)


def test_only_a_second_check_preserving_the_daily_and_first_records(held):
    before = {p: p.read_bytes() for p in (held.daily, held.first, held.failure, held.review)}
    a = held.approval
    with pytest.raises(source.Refused):
        source.qualify_authorized(held.ship, a.tag, a.archive_sha256, fetcher=lambda *_: pytest.fail('fetch'))
    assert not (held.root / source.AUTHORIZATIONS).exists()
    result = held.retry()
    assert result['outcome'] == load(held.spend)['qualification'] == 'passed'
    assert result['attempt'] == 2 and result['review_sha256'] == hashlib.sha256(before[held.review]).hexdigest()
    assert load(held.daily)['used_date'] == load(held.first)['used_date'] == ORIGINAL_DAY
    assert load(held.second)['used_date'] == NOW.date().isoformat()
    release = source.release(result['candidate'], CURRENT)
    receipt = fixed.retained_receipt(held.ship, release, 'codex-release')
    assert set(receipt['cases']) == set(codex_cases.CASES)
    assert all(p.read_bytes() == raw for p, raw in before.items())
    with pytest.raises(source.Refused):
        held.retry()
    assert result['review'] == REVIEW and result['installed'] == COMMIT and result['caller']['seat'] == 'deputy'
    assert result['failure_sha256'] == hashlib.sha256(before[held.failure]).hexdigest()
    held.review.write_text(replace(held.message, body=held.message.body.replace('attempt 2', 'attempt 3')).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert held.calls == [held.pin]


@pytest.mark.parametrize(('item', 'field', 'value'), [
    ('daily', 'used_date', '2026-01-04'), ('daily', 'qualification', 'passed'), ('daily', 'result', 'attempting'),
    ('first', 'cases', {'launch': {}}), ('first', 'reserved', None), ('first', 'result', 'passed'),
    ('first', 'teardown_pending', True), ('first', 'reason', None), ('first', 'failures', 2),
    ('failure', 'case', 'screen'), ('failure', 'reason', 'task-unconfirmed'),
])
def test_conflicting_evidence_even_if_the_review_names_the_new_bytes(held, item, field, value):
    path = getattr(held, item)
    old = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = save(path, {**load(path), field: value})
    held.review.write_text(replace(held.message, body=held.message.body.replace(old, digest)).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.second.exists() and not held.calls


@pytest.mark.parametrize('item', ['daily', 'first', 'failure', 'review'])
def test_absent_evidence_cannot_start_a_fresh_attempt(held, item):
    getattr(held, item).unlink()
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


@pytest.mark.parametrize('field', ['archive_sha256', 'bundle_digest', 'release_identity', 'signing_identity',
                                   'signing_issuer', 'path', 'tag', 'target', 'version'])
def test_review_cannot_replace_the_staged_candidate(held, field):
    old = hashlib.sha256(held.daily.read_bytes()).hexdigest()
    daily = load(held.daily)
    daily['candidate'][field] = 'f' * 64
    digest = save(held.daily, daily)
    held.review.write_text(replace(held.message, body=held.message.body.replace(old, digest)).to_json())
    with pytest.raises((source.Refused, source.Held)):
        held.retry()
    assert not held.spend.exists() and not held.calls


def test_original_operator_authorization_conflicts_with_scheduled_hold(held):
    save(held.root / source.AUTHORIZATIONS / held.spend.name, {'state': 'consumed'})
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


def test_next_daily_scan_cannot_supply_a_replacement_predecessor(held, monkeypatch):
    first = held.first.read_bytes()
    failure = held.failure.read_bytes()
    original = hashlib.sha256(held.daily.read_bytes()).hexdigest()

    def unchanged(ship, folder, programs, claimed, **options):
        return replace(claimed, result='unchanged', failures=0), held.pin

    monkeypatch.setattr(source, '_discover', unchanged)
    source.poll(held.ship, clock=lambda: NOW.replace(hour=17),
                qualify=lambda *args: pytest.fail('automatic second attempt'))
    assert load(held.daily)['used_date'] == NOW.date().isoformat()
    assert held.first.read_bytes() == first and held.failure.read_bytes() == failure
    # Even approving the replacement bytes cannot move the original campaign to the later day.
    later = hashlib.sha256(held.daily.read_bytes()).hexdigest()
    held.review.write_text(replace(held.message, body=held.message.body.replace(original, later)).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


def test_busy_release_and_fixed_locks_leave_authority_intact(held):
    held.second.parent.mkdir(mode=0o700)
    with fixed.discovery.poll_lock(held.root / 'poll.lock') as owns:
        assert owns
        with pytest.raises(source.Refused):
            held.retry()
    with fixed.discovery.poll_lock(held.second.parent / 'poll.lock') as owns:
        assert owns and held.retry()['outcome'] == 'busy'
    assert not held.spend.exists() and not held.calls
    assert held.retry()['outcome'] == 'passed'


@pytest.mark.parametrize('item', ['daily', 'first', 'failure', 'review', 'bundle', 'officer', 'installed', 'expiry'])
def test_recheck_before_spend(held, monkeypatch, item):
    qualify = source._qualify_once
    now = NOW

    def changed(*args, **kwargs):
        nonlocal now
        if item == 'officer':
            monkeypatch.setattr(retry_caller, 'admit', lambda ship: retry_caller.Caller(None, 'operator'))
        elif item == 'installed':
            held.installed.fact['commit'] = 'f' * 40
        elif item == 'expiry':
            now += timedelta(hours=25)
        elif item == 'review':
            held.review.write_text(replace(held.message, body=held.message.body + ' extra').to_json())
        elif item == 'bundle':
            held.pin.path.chmod(0o400)
        else:
            path = getattr(held, item)
            path.write_bytes(path.read_bytes() + b'\n')
        return qualify(*args, **kwargs)

    monkeypatch.setattr(source, '_qualify_once', changed)
    with pytest.raises((source.Refused, source.Held, fixed.Held)):
        held.retry(clock=lambda: now)
    assert not held.spend.exists() and not held.second.exists() and not held.calls


def test_cut_after_spend_does_not_restore_authority(held, monkeypatch):
    def cut(*args):
        assert load(held.spend)['state'] == 'consumed'
        raise OSError('generated interruption')

    with monkeypatch.context() as patch:
        patch.setattr(fixed.discovery, 'write_record', cut)
        with pytest.raises(OSError):
            held.retry()
    assert not held.second.exists() and load(held.spend)['qualification'] is None
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.calls


def test_held_second_is_final_even_if_its_spend_is_lost(held, monkeypatch):
    def failed(*args, **kwargs):
        held.calls.append(kwargs['artifact'])
        kwargs['after_teardown'](True)
        return SimpleNamespace(exit_code=1, retained=None)

    monkeypatch.setattr(fixed.daily_live, 'invoke', failed)
    assert held.retry()['outcome'] == 'held'
    assert load(held.spend)['qualification'] == load(held.second)['result'] == 'held'
    with pytest.raises(source.Refused):
        held.retry()
    held.spend.unlink()
    monkeypatch.setattr(codex_cases, 'contract', lambda: 'c' * 64)
    held.review.write_text(replace(held.message, body=held.message.body.replace(CURRENT, codex_cases.contract())).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert held.calls == [held.pin]


@pytest.mark.parametrize('change', [
    {'at': NOW + timedelta(seconds=1)}, {'at': NOW - timedelta(hours=24, seconds=1)},
    {'at': NOW.replace(tzinfo=None)}, {'sender': 'other'}, {'to': 'other'}, {'kind': 'report'},
])
def test_only_a_recent_local_captain_message_to_this_officer(held, change):
    held.review.write_text(replace(held.message, **change).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


@pytest.mark.parametrize('field', ['attempt 2', 'archive=', 'bundle=', 'daily=', 'prior=', 'fixed=', 'failure=',
                                   'reason=', 'installed=', 'contract=', 'extra'])
def test_approval_is_one_exact_line(held, field):
    body = held.message.body
    body = body + '\nextra' if field == 'extra' else body.replace(field, field + '0')
    held.review.write_text(replace(held.message, body=body).to_json())
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


def test_same_failure_reason_different_bytes_are_not_approved(held):
    held.failure.write_bytes(held.failure.read_bytes() + b'\n')
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


@pytest.mark.parametrize('field', ['checkout', 'warning', 'running', 'captain'])
def test_only_installed_code_and_a_declared_captain(held, monkeypatch, field):
    if field == 'running':
        monkeypatch.setattr(install, 'running_from', lambda folder: False)
    elif field == 'captain':
        held.ship.seats['captain'].role = 'worker'
    else:
        setattr(held.installed, field, True)
    with pytest.raises(source.Refused):
        held.retry()
    assert not held.spend.exists() and not held.calls


def test_answer_at_the_age_limit_and_one_final_newline(held):
    identifier = REVIEW.replace('ord-', 'ans-')
    answer = replace(held.message, id=identifier, kind='answer', body=held.message.body + '\n')
    path = held.review.with_name(identifier + '.json')
    path.write_text(answer.to_json())
    path.chmod(0o600)
    assert held.retry(clock=lambda: NOW + timedelta(hours=24), review_id=identifier)['outcome'] == 'passed'
    assert len(held.calls) == 1


@pytest.mark.parametrize('seat', ['deputy', 'other', None])
def test_only_the_officer_can_take_the_exact_command(held, monkeypatch, seat):
    monkeypatch.setattr(cli, 'load_ship', lambda args: held.ship)
    monkeypatch.setattr(retry_caller, 'operator_only', lambda *a: pytest.fail('operator route'))
    invoked = []

    def admit(ship):
        invoked.append(ship)
        if seat == 'other':
            raise ShipError('another seat')
        return retry_caller.Caller(seat, 'generated')

    monkeypatch.setattr(retry_caller, 'admit', admit)
    qualify = source.qualify_reviewed_retry
    monkeypatch.setattr(source, 'qualify_reviewed_retry', lambda *a: qualify(*a, clock=lambda: NOW))
    args = cli.build_parser().parse_args(['release-qualify-authorized', 'codex', held.approval.tag,
                                          held.approval.archive_sha256, '--retry-proof', REVIEW])
    result = cli.cmd_release_qualify_authorized(args)
    if seat == 'deputy':
        assert result.startswith('qualification passed') and held.calls == [held.pin]
        assert invoked == [held.ship, held.ship]
    else:
        assert args.exit_code == 2 and result.startswith('refused:') and invoked == [held.ship]
        assert not held.spend.exists() and not held.calls


@pytest.mark.parametrize('change', ['host', 'tag', 'archive_sha256', 'missing', 'short'])
def test_every_other_command_keeps_the_operator_check(held, monkeypatch, change):
    monkeypatch.setattr(cli, 'load_ship', lambda args: held.ship)

    def operator(ship, reason):
        raise ShipError('operator only')

    monkeypatch.setattr(retry_caller, 'operator_only', operator)
    args = SimpleNamespace(program='codex', tag=held.approval.tag, archive_sha256=held.approval.archive_sha256,
                           retry_proof=REVIEW)
    if change == 'host':
        monkeypatch.setattr(source, '_target', lambda: 'different')
    elif change in ('tag', 'archive_sha256'):
        setattr(args, change, 'different')
    else:
        args.retry_proof = None if change == 'missing' else held.message.short
    with pytest.raises(ShipError, match='operator only'):
        cli.cmd_release_qualify_authorized(args)
    assert not held.spend.exists() and not held.calls

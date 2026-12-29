"""A generated held qualification, one reviewed retry, and safe failure observations."""

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from quarterdeck import check, cli, release_qualification as qualification
from quarterdeck.harness import codex_cases, codex_release as codex
from quarterdeck.harness.types import Screen
from quarterdeck.ship import ShipError
from .test_codex_release import (TARGET, TAG, TOMORROW, authorized, disposable, origin,  # noqa: F401 (fixtures)
                                 stand_in_log_frame)


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
REVIEW = 'reviewed-generated'
RETRY_AT = datetime(2026, 12, 12, 12, tzinfo=UTC)


def root(origin):
    return origin.ship.runtime / 'program-releases' / 'codex'


def fixed_state(origin, release):
    return root(origin) / f'fixed-qualification-{qualification._fixed_key(release)}' / 'state.json'


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True) + '\n')
    path.chmod(0o600)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def first_attempt(origin, authorized, disposable, monkeypatch):
    old_contract = hashlib.sha256(b'generated earlier contract').hexdigest()

    def fail_at_launch(name, *_):
        assert name == 'launch'
        raise qualification.Held('generated unproved launch')

    with monkeypatch.context() as prior:
        prior.setattr(codex_cases, 'contract', lambda: old_contract)
        prior.setattr(codex_cases, 'driver', lambda *a: nullcontext((None, fail_at_launch)))
        failed = codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher,
                                          clock=lambda: RETRY_AT)
    assert failed['qualification'] == 'held' and failed['state'] == 'consumed'
    candidate = failed['candidate']
    prior_auth = root(origin) / codex.AUTHORIZATIONS / codex._authorization_name(TAG, TARGET)
    prior_state = fixed_state(origin, codex.release(candidate, old_contract))
    daily_state = root(origin) / 'state.json'
    assert daily_state.read_bytes() == authorized.daily
    prior = {path: path.read_bytes() for path in (prior_auth, prior_state, daily_state)}
    assert json.loads(prior[prior_state])['reserved'] == 'launch'
    new_release = codex.release(candidate, codex_cases.contract())
    review_folder = root(origin) / codex.RETRY_REVIEWS
    review_folder.mkdir(mode=0o700)
    review_path = review_folder / f'{REVIEW}.json'
    review = dict(format=1, attempt=2, tag=TAG, target=TARGET, archive_sha256=authorized.digest,
                  bundle_digest=candidate['bundle_digest'], prior_authorization_sha256=digest(prior_auth),
                  prior_state_sha256=digest(prior_state), prior_contract=old_contract, contract=new_release.contract)
    write_json(review_path, review)
    spend = root(origin) / codex.RETRY_AUTHORIZATIONS / codex._authorization_name(TAG, TARGET)
    authorized.publisher.seen.clear()
    return SimpleNamespace(auth=prior_auth, state=prior_state, prior=prior, review=review_path, spend=spend,
                           release=new_release, candidate=candidate)


def retry(origin, authorized):
    return codex.qualify_reviewed_retry(origin.ship, TAG, authorized.digest, REVIEW,
                                        clock=lambda: RETRY_AT + timedelta(minutes=1))


def unchanged(first):
    assert all(path.read_bytes() == text for path, text in first.prior.items())


def test_reviewed_retry_runs_once_on_the_same_day_and_keeps_the_canonical_receipt(
        origin, authorized, first_attempt, disposable, monkeypatch):
    first = first_attempt
    measured = []

    def measure(case, copied, *_):
        grant = json.loads(first.spend.read_bytes())
        assert grant['state'] == 'consumed' and grant['attempt'] == 2
        assert grant['review_sha256'] == digest(first.review)
        assert copied.program_pins['codex'].sha256 == first.release.bundle_digest
        assert not authorized.publisher.seen
        unchanged(first)
        measured.append(case)
        return case.encode()

    monkeypatch.setattr(codex_cases, 'driver', lambda *a: nullcontext((None, measure)))
    # The original command still observes its spent record, even with a newer contract.
    with pytest.raises(codex.Refused, match='spent'):
        codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher)
    monkeypatch.setattr(cli, 'load_ship', lambda args: origin.ship)
    monkeypatch.setattr('quarterdeck.tended_access.caller', lambda: None)
    real_retry = codex.qualify_reviewed_retry
    monkeypatch.setattr(codex, 'qualify_reviewed_retry',
                        lambda *args: real_retry(*args, clock=lambda: RETRY_AT + timedelta(minutes=1)))
    args = cli.build_parser().parse_args(['release-qualify-authorized', 'codex', TAG, authorized.digest,
                                         '--retry-proof', REVIEW])
    assert cli.cmd_release_qualify_authorized(args).startswith('qualification passed:')
    assert measured == list(codex_cases.CASES)
    assert len(disposable) == 2 and not authorized.publisher.seen
    readback = qualification.retained_receipt(origin.ship, first.release, 'codex-release')
    assert readback is not None and set(readback['cases']) == set(codex_cases.CASES)
    assert json.loads(fixed_state(origin, first.release).read_bytes())['used_date'] == RETRY_AT.date().isoformat()
    unchanged(first)
    assert 'already spent' in cli.cmd_release_qualify_authorized(args) and args.exit_code == 2
    assert len(disposable) == 2


@pytest.mark.parametrize('changed', ['authorization-bytes', 'fixed-state-bytes', 'missing-review',
                                     'wrong-contract', 'different-reservation', 'missing-state', 'current-campaign'])
def test_retry_requires_the_reviewed_evidence_and_an_initial_current_campaign(
        origin, authorized, first_attempt, disposable, changed):
    first = first_attempt
    review = json.loads(first.review.read_bytes())
    if changed == 'authorization-bytes':
        first.auth.write_bytes(first.auth.read_bytes() + b' ')
    elif changed == 'fixed-state-bytes':
        first.state.write_bytes(first.state.read_bytes() + b' ')
    elif changed == 'missing-review':
        first.review.unlink()
    elif changed == 'wrong-contract':
        write_json(first.review, {**review, 'contract': review['prior_contract']})
    elif changed == 'different-reservation':
        write_json(first.state, {**json.loads(first.state.read_bytes()), 'reserved': 'screen'})
        write_json(first.review, {**review, 'prior_state_sha256': digest(first.state)})
    elif changed == 'missing-state':
        first.state.unlink()
    elif changed == 'current-campaign':
        current = fixed_state(origin, first.release)
        current.parent.mkdir(mode=0o700)
        data = json.loads(first.state.read_bytes())
        data['release']['contract'] = data['measurement_contract'] = first.release.contract
        write_json(current, data)
    with pytest.raises(codex.Refused):
        retry(origin, authorized)
    assert not first.spend.exists()
    assert len(disposable) == 1 and not authorized.publisher.seen
    assert (root(origin) / 'state.json').read_bytes() == authorized.daily


def test_a_stop_after_the_spend_and_before_the_fixed_claim_cannot_repeat(
        origin, authorized, first_attempt, disposable, monkeypatch):
    first = first_attempt
    write = codex._record

    def stop_after_write(folder, name, value):
        write(folder, name, value)
        if value.get('attempt') == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(codex, '_record', stop_after_write)
    with pytest.raises(KeyboardInterrupt):
        retry(origin, authorized)
    grant = json.loads(first.spend.read_bytes())
    assert grant['state'] == 'consumed' and grant['qualification'] is None and grant['attempt'] == 2
    assert not fixed_state(origin, first.release).exists()
    with pytest.raises(codex.Refused, match='already spent'):
        retry(origin, authorized)
    assert len(disposable) == 1 and not authorized.publisher.seen
    unchanged(first)


@pytest.mark.parametrize('phase,failed,reason,exception', [
    ('seat-startup', None, 'seat-startup-unproved', 'ShipError'),
    ('composer-wait', 'door', 'composer-not-ready', 'Held'),
    ('delivery', 'paste', 'delivery-unconfirmed', 'Held'),
    ('first-joined-record', None, 'record-repeat-join-absent', 'Held'),  # the stand-in seat has no record
    ('turn-end-wait', 'record', 'turn-end-unconfirmed', 'Held'),
    ('turn-end-wait', None, 'turn-end-unconfirmed', 'ShipError'),
])
def test_first_case_diagnostic_survives_teardown_and_keeps_only_structural_fields(
        origin, authorized, disposable, monkeypatch, phase, failed, reason, exception):
    private = 'private synthetic screen, input, output and account material'
    saved_during_cleanup = []

    @contextmanager
    def temporary(ship, tmux, spec, *_args, **_kwargs):
        try:
            yield SimpleNamespace(ship=ship, name=spec.name, record=lambda: None, is_up=True,
                                  harness=SimpleNamespace(opening_prompt_turn=False), launched=lambda: None)
        finally:
            found, = root(origin).glob('fixed-qualification-*/first-failure.json')
            saved_during_cleanup.append(found.read_bytes())

    def probe(ship, seat, orders, *, minimal, input_bytes, patience, observe):
        rows = [] if phase == 'seat-startup' else [check.ProbeCheck(private, True, private, 'launch')]
        observe(phase, rows)
        if phase == 'seat-startup':
            raise ShipError(private)
        if failed:
            rows.append(check.ProbeCheck(private, False, private, failed))
        if phase == 'first-joined-record':
            orders.append(SimpleNamespace(body=private))
        return rows

    monkeypatch.setattr(codex_cases, 'temporary_seat', temporary)
    if phase == 'turn-end-wait':
        # Run the actual probe so both the late stage and the failed record verdict come from production.
        waits = iter((True, SimpleNamespace(short='generated', body=private)))

        def wait_for(predicate, patience):
            if predicate.__name__ != '_turn_ended':
                return next(waits)
            if failed is None:
                raise ShipError(private)
            return False

        monkeypatch.setattr(check, 'wait_for', wait_for)
        monkeypatch.setattr(check, '_probe_launch', lambda *_: private)
        monkeypatch.setattr(check, 'Door', lambda seat: SimpleNamespace(
            reading=lambda: private, deliver=lambda *a, **k: check.Delivery('delivered', private)))
        monkeypatch.setattr(check.pending, 'current_identity', lambda seat: {
            'pane': '%1', 'pid': 5, 'launch': TOMORROW.isoformat()})
        monkeypatch.setattr(check.pending.Proof, 'begin', lambda *a: SimpleNamespace(finish=lambda result: None))
        monkeypatch.setattr(check, 'proof_check', lambda *a: check.ProbeCheck(private, True, private, 'file'))
    else:
        monkeypatch.setattr(codex_cases.check, 'probe', probe)
    # The observer reads only the projected screen. The stand-in has no native door.
    monkeypatch.setattr('quarterdeck.harness.codex_qualification_diagnostics.Door',
                        lambda seat: SimpleNamespace(screen=lambda: Screen(
                            private, box=private, working=False, shows=dict(model=private, effort=private))))
    failed_run = codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher,
                                          clock=lambda: TOMORROW)
    assert failed_run['qualification'] == 'held'
    path = fixed_state(origin, codex.release(failed_run['candidate'], codex_cases.contract()))
    result = json.loads(path.read_bytes())
    assert result['reserved'] == 'launch' and not result['teardown_pending'] and result['cases'] == {}
    data = path.with_name('first-failure.json').read_bytes()
    assert saved_during_cleanup == [data] and private.encode() not in data and len(data) < 1024
    names = [] if phase == 'seat-startup' else [dict(name='launch', passed=True)]
    if phase == 'turn-end-wait':
        names.extend(dict(name=name, passed=True) for name in ('door', 'paste', 'report', 'file'))
    if failed:
        names.append(dict(name=failed, passed=False))
    assert json.loads(data) == dict(format=1, case='launch', phase=phase, reason=reason, exception=exception,
                                    probes=names, screen=dict(footer_match=True, box_present=True,
                                        box_length=len(private), box_length_capped=False, activity='idle',
                                        prompt_class='composer'))
    assert all(not path.exists() for path in disposable)


@pytest.mark.parametrize('fault', [False, True])
def test_final_frame_storage_has_no_vote_in_campaign(origin, authorized, disposable, monkeypatch, fault):
    from quarterdeck.harness import codex_qualification_diagnostics as diagnostics

    @contextmanager
    def temporary(ship, tmux, spec, *args, **kwargs):
        yield SimpleNamespace(ship=ship, name=spec.name)

    def probe(ship, seat, orders, *, observe, **kwargs):
        checks = [check.ProbeCheck('fixture', False, 'fixture', 'door')]
        observe('composer-wait', checks)
        return checks

    text = 'Continue'
    reads = []

    def read():
        reads.append(True)
        return Screen(text, box=None)

    pane = SimpleNamespace(width=80, height=1, dead=False, in_mode=False)
    monkeypatch.setattr(codex_cases, 'temporary_seat', temporary)
    monkeypatch.setattr(codex_cases.check, 'probe', probe)
    monkeypatch.setattr(diagnostics, 'Door', lambda seat: SimpleNamespace(
        screen=read, captured_text=text, captured_pane=pane))
    write = qualification.discovery.write_record
    captures = []

    def store(folder, name, fields):
        if name.endswith('.ready'):
            captures.append(True)
            if fault:
                raise OSError()
        write(folder, name, fields)

    monkeypatch.setattr(qualification.discovery, 'write_record', store)
    run = codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher,
                                    clock=lambda: TOMORROW)
    assert run['qualification'] == 'held'
    path = fixed_state(origin, codex.release(run['candidate'], codex_cases.contract()))
    state = json.loads(path.read_bytes())
    assert state['reserved'] == 'launch' and not state['teardown_pending'] and state['cases'] == {}
    assert reads == captures == [True]
    assert path.with_name(qualification._SCREEN).exists() == (not fault)
    assert json.loads(path.with_name('first-failure.json').read_bytes()) == dict(
        format=1, case='launch', phase='composer-wait', reason='composer-not-ready', exception='Held',
        probes=[dict(name='door', passed=False)], screen=dict(
            footer_match=False, box_present=False, box_length=None, box_length_capped=False,
            activity='unknown', prompt_class='unclassified'))

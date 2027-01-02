"""A ship raised on the captain's order: the order's form, its filing proof, its one claim, and a test ship's root.

Every ship here is synthetic, under a temporary project's ships/ folder; no program, server or seat starts. Launch
bindings, own proofs and live launch proofs are stood in for where a real process would be read; the order's filing,
its historical check, the claim and the reserved root run as written.
"""
import argparse
import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import post, raise_captain, raise_desk, raise_order, raise_ship, raise_test
from quarterdeck import ship as ships
from quarterdeck.ship import ShipError

SHIP = '''[ship]
name = "harbor"
operator = "person"

[pools.harbor-claude]
provider = "anthropic"
config_dir = "~/.claude"
[pools.harbor-local]
provider = "local"
endpoint = "http://127.0.0.1:18080/v1"
[pools.paid]
provider = "anthropic"
api_key = "keys:anthropic"
[pools.harbor-codex]
provider = "openai"
home = "~/.codex"
[pools.fake]
provider = "fake"

[sessions.office]
title = "Synthetic office"
human = true
[sessions.crew]
title = "Synthetic crew"

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
[seats.keel]
session = "crew"
role = "captain"
harness = "fake"
pool = "fake"
[seats.rivet]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
[seats.pebble]
session = "crew"
role = "hand"
harness = "fake"
pool = "fake"
'''
LAUNCH = dict(pane='%1', pid=4242, at='2027-01-02T10:00:00+00:00', harness='fake', start='123456')


@pytest.fixture
def harbor(tmp_path, monkeypatch):
    # A synthetic author and committer, no global or system git configuration and no inherited repository, scoped to
    # this test by monkeypatch, as the sibling raise suites set them: real git init and commit run in every ship folder.
    for key in ('GIT_DIR', 'GIT_WORK_TREE'):
        monkeypatch.delenv(key, raising=False)
    for key, value in {
        'GIT_AUTHOR_NAME': 'Raise Example', 'GIT_AUTHOR_EMAIL': 'raise@example.invalid',
        'GIT_COMMITTER_NAME': 'Raise Example', 'GIT_COMMITTER_EMAIL': 'raise@example.invalid',
        'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
    }.items():
        monkeypatch.setenv(key, value)
    folder = tmp_path / 'project' / 'ships' / 'harbor'
    folder.mkdir(parents=True)
    (folder / 'ship.toml').write_text(SHIP)
    loaded = ships.load(folder)
    ships.fence(loaded)
    from quarterdeck import request_queue
    monkeypatch.setattr(request_queue, 'launch_binding', lambda seat: dict(LAUNCH))
    monkeypatch.setattr(request_queue, 'own_proof',
                        lambda name, origin: dict(pane=origin['pid'], pane_start=origin['start'], filer=1, filer_start='1'))
    return loaded


def order(ship, body, *, sender='keel', to='rivet', file=True):
    """Post an order as qd post does: the sidecar before the drop, the filing record at admission."""
    store = post.Store(ship.runtime)
    message = store.prepare('order', sender, to, body, subject='a synthetic raise')
    raise_order.prove(ship, message)
    post.write_drop(ship.runtime, message)
    post.file_drops(store, ship, service_absent=True)
    if not file:
        return message
    return store.get(message.id)


# -- the form -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('body, expected', [
    ('raise kind=test name=probe seat=rivet life=90', ('test', 'probe', 'rivet', 90)),
    ('  raise kind=shuttle name=errand seat=rivet\n', ('shuttle', 'errand', 'rivet', None)),
    ('raise kind=design-forum name=atelier seat=rivet', ('design-forum', 'atelier', 'rivet', None)),
])
def test_the_whole_typed_form_is_read(body, expected):
    form = raise_order.parse(body)
    assert (form.kind, form.name, form.seat, form.life) == expected


@pytest.mark.parametrize('body', [
    'raise kind=test name=probe seat=rivet',            # a test needs a life
    'raise kind=test name=probe seat=rivet life=481',   # beyond the lease
    'raise kind=test name=probe seat=rivet life=0',
    'raise kind=shuttle name=errand seat=rivet life=30',  # a shuttle takes none
    'raise kind=default name=crew seat=rivet',            # not a kind of this route
    'Please raise kind=test name=probe seat=rivet life=90',  # prose around it
    'raise kind=test name=Probe seat=rivet life=90',
    None,
])
def test_anything_but_the_whole_form_is_no_order(body):
    assert raise_order.parse(body) is None


def test_only_a_crew_seat_may_be_named(harbor):
    raise_order.eligible(harbor, 'rivet')
    for seat in ('desk', 'pebble', 'nobody'):
        with pytest.raises(ShipError):
            raise_order.eligible(harbor, seat)


# Seats of every role that run in a sandbox, each by its own setting: asked for, a local endpoint's default, or a later
# pool of its list; and one on a local endpoint that the ship runs open.
JAILED = {
    'gull': ('role = "worker"\nharness = "fake"\npool = "fake"\nsandbox = true', 'fake'),
    'tern': ('role = "engineer"\nharness = "fake"\npool = "fake"\nsandbox = true', 'fake'),
    'skua': ('role = "worker"\nharness = "pi"\npool = "harbor-local"', 'harbor-local'),
    'heron': ('role = "worker"\nharness = "fake"\n'
              'pool = ["fake", {pool = "harbor-local", harness = "pi", model = "qwen-local"}]', 'harbor-local'),
}
OPEN = 'role = "worker"\nharness = "pi"\npool = "harbor-local"\nsandbox = false'
CAPTAIN = '[seats.keel]\nsession = "crew"\nrole = "captain"\nharness = "fake"\npool = "fake"\n'


def jailed_harbor(tmp_path, *, captain_jailed=False):
    """The synthetic ship with the seats above, in a project of its own; loaded only, since eligible() reads the
    declaration alone."""
    text = SHIP + ''.join(f'\n[seats.{name}]\nsession = "crew"\n{body}\n'
                          for name, body in {**{n: b for n, (b, _) in JAILED.items()}, 'ibis': OPEN}.items())
    if captain_jailed:
        assert text.count(CAPTAIN) == 1
        text = text.replace(CAPTAIN, CAPTAIN + 'sandbox = true\n')
    folder = tmp_path / 'jailed-project' / 'ships' / 'harbor'
    folder.mkdir(parents=True)
    (folder / 'ship.toml').write_text(text)
    return ships.load(folder)


@pytest.mark.parametrize('seat', sorted(JAILED))
def test_a_sandboxed_seat_is_never_named_whatever_its_role(tmp_path, seat):
    ship = jailed_harbor(tmp_path)
    with pytest.raises(ShipError, match=f'{seat} may not raise .* runs in a sandbox on pool {JAILED[seat][1]}') as refused:
        raise_order.eligible(ship, seat)
    assert 'whatever its role' in str(refused.value)


def test_the_captain_itself_is_refused_in_a_sandbox_and_the_other_rules_stand(tmp_path):
    ship = jailed_harbor(tmp_path, captain_jailed=True)
    with pytest.raises(ShipError, match='keel may not raise .* runs in a sandbox on pool fake'):
        raise_order.eligible(ship, 'keel')
    raise_order.eligible(ship, 'rivet')
    raise_order.eligible(ship, 'ibis')  # a local endpoint the ship runs open is no sandbox
    for seat in ('desk', 'pebble'):
        with pytest.raises(ShipError, match='a hand, the desk and the office do not'):
            raise_order.eligible(ship, seat)


# -- filing and its historical check ----------------------------------------------------------------------------------

def test_the_captains_order_is_filed_with_its_proof_and_checked_on_use(harbor):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    found, form, record = raise_order.filed(harbor, message.id)
    assert found.id == message.id and form.name == 'errand' and record['seat'] == 'keel'
    assert record['launch'] == LAUNCH
    assert not any((harbor.runtime / raise_order.FOLDER / 'pending').glob('*.json')), 'the sidecar is consumed'


def test_an_order_stays_authority_after_the_captain_moves_on(harbor, monkeypatch):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    from quarterdeck import request_queue
    monkeypatch.setattr(request_queue, 'launch_binding', lambda seat: dict(LAUNCH, pid=5151, start='999'))
    raise_order.filed(harbor, message.id)  # the historical fact, not the captain's current launch


def test_an_order_filed_when_the_launch_had_changed_has_no_authority(harbor, monkeypatch):
    from quarterdeck import request_queue
    calls = iter([dict(LAUNCH), dict(LAUNCH, pid=5151, start='999')])  # posted on one launch, filed on another
    monkeypatch.setattr(request_queue, 'launch_binding', lambda seat: next(calls))
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    with pytest.raises(ShipError, match='no filing record'):
        raise_order.filed(harbor, message.id)


@pytest.mark.parametrize('sender, to, body', [
    ('rivet', 'rivet', 'raise kind=shuttle name=errand seat=rivet'),   # not the captain
    ('keel', 'desk', 'raise kind=shuttle name=errand seat=rivet'),     # not addressed to the named seat
    ('keel', 'rivet', 'raise kind=shuttle name=errand seat=rivet, please'),
])
def test_no_other_post_is_filed_as_a_raise_order(harbor, sender, to, body):
    message = order(harbor, body, sender=sender, to=to)
    with pytest.raises(ShipError):
        raise_order.filed(harbor, message.id)


def test_a_hand_written_filing_record_for_another_digest_is_refused(harbor):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    path = harbor.runtime / raise_order.FOLDER / 'filed' / f'{message.id}.json'
    data = json.loads(path.read_text())
    os.chmod(path, 0o600)
    path.write_text(json.dumps(dict(data, digest='0' * 64)))
    with pytest.raises(ShipError, match='no filing record'):
        raise_order.filed(harbor, message.id)


# -- the one claim ----------------------------------------------------------------------------------------------------

PROOF = SimpleNamespace(desk='rivet@harbor', pane='%2', pid=777, start='42')


def test_one_order_raises_one_ship_and_resumes_only_that_proposal(harbor):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    found, form, record = raise_order.filed(harbor, message.id)
    path, resumed = raise_order.claim(harbor, found, form, record, 'a' * 64, PROOF)
    assert not resumed
    assert raise_order.claim(harbor, found, form, record, 'a' * 64, PROOF) == (path, True)
    with pytest.raises(ShipError, match='already claimed'):
        raise_order.claim(harbor, found, form, record, 'b' * 64, PROOF)  # a changed mapping is another proposal
    assert raise_order.claimed_for(harbor, 'a' * 64, 'rivet', 'errand')
    assert not raise_order.claimed_for(harbor, 'a' * 64, 'keel', 'errand')


def test_an_order_older_than_a_day_or_closed_is_never_first_claimed(harbor, monkeypatch):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    found, form, record = raise_order.filed(harbor, message.id)
    from dataclasses import replace
    late = replace(found, at=found.at - timedelta(days=2))
    with pytest.raises(ShipError, match='within the last day'):
        raise_order.claim(harbor, late, form, record, 'a' * 64, PROOF)
    monkeypatch.setattr(post.Store, 'is_open', lambda self, m: False)
    with pytest.raises(ShipError, match='closed'):
        raise_order.claim(harbor, found, form, record, 'a' * 64, PROOF)


# -- the route --------------------------------------------------------------------------------------------------------

def args(**values):
    base = dict(kind='shuttle', name='errand', pool=[], model=[], effort=[], workspace=None, commissioner=None,
                tended_by='harbor', untended=False, approve=None, accept=None, on_operator_word=False, ship=None,
                on_captain_order=None, life=None)
    base.update(values)
    return argparse.Namespace(**base)


def test_the_route_takes_no_answer_no_word_and_no_other_ship(harbor, monkeypatch):
    monkeypatch.setenv('QD_SEAT', 'rivet')
    monkeypatch.setenv('QD_SHIP', str(harbor.folder))
    for wrong in (dict(approve='a' * 64), dict(accept='yes'), dict(on_operator_word=True),
                  dict(ship=str(harbor.folder.parent / 'other'))):
        with pytest.raises(ShipError, match="captain's order was refused"):
            raise_captain.issuing(args(on_captain_order='ord-x', **wrong))
    monkeypatch.delenv('QD_SEAT')
    with pytest.raises(ShipError, match='QD_SEAT'):
        raise_captain.issuing(args(on_captain_order='ord-x'))


def test_the_command_must_be_the_order_exactly(harbor, monkeypatch):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    monkeypatch.setenv('QD_SHIP', str(harbor.folder))
    monkeypatch.setattr(raise_desk, 'prove', lambda *a: pytest.fail('proved before the order matched'))
    for seat, values in (('keel', {}), ('rivet', dict(name='other')), ('rivet', dict(kind='design-forum'))):
        monkeypatch.setenv('QD_SEAT', seat)
        with pytest.raises(ShipError):
            raise_captain.run(args(on_captain_order=message.id, **values), operations=None)


# -- a test ship's root -----------------------------------------------------------------------------------------------

def test_a_test_needs_one_pool_mapping_of_a_subscription_or_local_endpoint(harbor):
    form = raise_order.parse('raise kind=test name=probe seat=rivet life=30')
    for pools in ([], ['seat=harbor-claude', 'other=harbor-local'], ['seat=paid'], ['seat=missing']):
        with pytest.raises(ShipError):
            raise_test.proposal(args(kind='test', name='probe', tended_by=None, pool=pools, life=30), harbor, form)
    claude = raise_test.proposal(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30),
                                 harbor, form)
    local = raise_test.proposal(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-local'], life=30,
                                     model=['tester=qwen-local'], effort=['tester=medium']), harbor, form)
    assert claude.digest != local.digest, 'the mapping is bound into the proposal'
    assert 'remote_control' not in claude.files['ship.toml']
    assert 'harness = "pi"' in local.files['ship.toml']


@pytest.fixture
def reserved(harbor, tmp_path, monkeypatch):
    from quarterdeck import daily_live
    monkeypatch.setattr(daily_live, 'ship_root', lambda scratch: tmp_path / 'shm')
    (tmp_path / 'shm').mkdir()
    message = order(harbor, 'raise kind=test name=probe seat=rivet life=30')
    found, form, record = raise_order.filed(harbor, message.id)
    draft = raise_test.proposal(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30),
                                harbor, form)
    claim, _ = raise_order.claim(harbor, found, form, record, draft.digest, PROOF)
    return SimpleNamespace(claim=claim, draft=draft, shm=tmp_path / 'shm')


def test_the_root_is_reserved_once_and_a_rerun_never_chooses_another(harbor, reserved):
    first = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    again = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    assert first == again and Path(first['root']).parent == reserved.shm
    assert list(reserved.shm.iterdir()) == [], 'a reservation makes nothing'


def test_an_interrupted_creation_resumes_at_the_reserved_path(harbor, reserved):
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    parent = Path(reservation['root'])
    parent.mkdir(mode=0o700)  # the crash came after mkdir, before the mark
    assert raise_test.allocate(reserved.claim, reservation) == parent
    assert raise_test.allocate(reserved.claim, reservation) == parent, 'a duplicate start proves the same root'
    assert [p.name for p in reserved.shm.iterdir()] == [parent.name]


def test_a_root_holding_what_the_raise_did_not_write_is_refused(harbor, reserved):
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    parent = Path(reservation['root'])
    parent.mkdir(mode=0o700)
    (parent / 'stranger').write_text('x')
    with pytest.raises(ShipError, match='did not write'):
        raise_test.allocate(reserved.claim, reservation)


def test_a_root_marked_by_another_token_is_refused(harbor, reserved):
    from quarterdeck import pool_fence
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    parent = Path(reservation['root'])
    parent.mkdir(mode=0o700)
    pool_fence.mark(parent, life=reservation['life'], created=pool_fence.creation('captain-raise', harbor.runtime))
    with pytest.raises(ShipError, match='not made by this claim'):
        raise_test.allocate(reserved.claim, reservation)


def test_an_expired_lease_is_never_renewed(harbor, reserved, monkeypatch):
    from quarterdeck import disposable_lease
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    raise_test.allocate(reserved.claim, reservation)
    monkeypatch.setattr(disposable_lease, 'root_refusal', lambda root: 'its lease has ended')
    monkeypatch.setattr(disposable_lease, 'set_life', lambda *a: pytest.fail('a lease was renewed'))
    with pytest.raises(ShipError, match='never renewed'):
        raise_test.allocate(reserved.claim, reservation)


def test_a_reservation_for_another_proposal_is_refused(harbor, reserved):
    from dataclasses import replace
    raise_test.reserve(reserved.claim, harbor, reserved.draft)
    with pytest.raises(ShipError, match='does not bind this proposal'):
        raise_test.reserve(reserved.claim, harbor, replace(reserved.draft, digest='c' * 64))


# -- the start grant --------------------------------------------------------------------------------------------------

def test_a_start_grant_for_a_crew_seat_needs_its_claim(harbor, tmp_path, monkeypatch):
    target = harbor.folder.parent / 'errand'
    records = harbor.runtime / 'raise' / 'errand'
    records.mkdir(parents=True)
    digest = 'd' * 64
    (records / f'{digest}.start.json').write_text(json.dumps(dict(format=1, digest=digest, folder=str(target),
                                                                  desk='rivet@harbor')))
    with pytest.raises(ShipError, match='holds no claim'):
        raise_desk.admit_start(target, harbor.folder, 'rivet', digest)


def test_an_empty_scratch_folder_left_by_an_interrupted_mark_is_marked_over(harbor, reserved):
    from quarterdeck import pool_fence
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    parent = Path(reservation['root'])
    parent.mkdir(mode=0o700)
    (parent / pool_fence.SCRATCH).mkdir(mode=0o700)  # the crash came inside mark, before its record
    assert raise_test.allocate(reserved.claim, reservation) == parent
    assert pool_fence.created(pool_fence._read(parent))['token'] == reservation['created']['token']


def test_a_root_removed_after_its_mark_is_never_made_again(harbor, reserved):
    import shutil
    reservation = raise_test.reserve(reserved.claim, harbor, reserved.draft)
    parent = raise_test.allocate(reserved.claim, reservation)
    shutil.rmtree(parent)  # the lease's end removed it
    with pytest.raises(ShipError, match='never made again'):
        raise_test.allocate(reserved.claim, reservation)
    assert not parent.exists()


def test_another_program_needs_its_model_and_effort_named(harbor):
    form = raise_order.parse('raise kind=test name=probe seat=rivet life=30')
    base = dict(kind='test', name='probe', tended_by=None, life=30)
    for pool in ('seat=harbor-local', 'seat=harbor-codex'):
        with pytest.raises(ShipError, match='name its model and effort'):
            raise_test.proposal(args(**base, pool=[pool]), harbor, form)
    local = raise_test.proposal(args(**base, pool=['seat=harbor-local'], model=['tester=qwen-local'],
                                     effort=['tester=medium']), harbor, form)
    codex = raise_test.proposal(args(**base, pool=['seat=harbor-codex'], model=['tester=gpt-6.3-astra'],
                                     effort=['tester=high']), harbor, form)
    assert 'harness = "pi"' in local.files['ship.toml'] and 'qwen-local' in local.files['ship.toml']
    assert 'harness = "codex"' in codex.files['ship.toml'] and 'gpt-6.3-astra' in codex.files['ship.toml']
    assert local.files['.gitignore'] == 'runtime/\n' == codex.files['.gitignore']


@pytest.fixture
def stubbed(harbor, tmp_path, monkeypatch):
    """Every outward act of a test's start stood in for and counted: no server, install, pool or program is touched."""
    from quarterdeck import daily_live, disposable_lease, pool_fence, raise_design
    calls = dict(open=0, start=0, admit=0, pin=0, install=0, up=[])
    monkeypatch.setattr(daily_live, 'ship_root', lambda scratch: tmp_path / 'shm')
    (tmp_path / 'shm').mkdir()
    monkeypatch.setattr(raise_desk, 'prove', lambda ship, seat, project: PROOF)
    monkeypatch.setattr(raise_desk, 'recheck', lambda *a: PROOF)
    monkeypatch.setattr(pool_fence, 'stage_copy',
                        lambda root, folder, anchor, socket=None: pool_fence.bind(root, folder, [], socket=socket))
    monkeypatch.setattr(raise_design, 'stage', lambda ship, current, pins: [])

    calls['close'] = 0
    calls['order'] = []

    def opened(parent, environment=None):
        calls['open'] += 1
        calls['order'].append('open')

        def close():
            calls['close'] += 1
            return True
        return SimpleNamespace(socket=str(tmp_path / f"private-{calls['open']}.sock"), close=close, held=None)
    monkeypatch.setattr(daily_live, 'open_private', opened)
    monkeypatch.setattr(daily_live, 'start_private', lambda tmux: calls.__setitem__('start', calls['start'] + 1))
    def admit(ship, action):
        calls['admit'] += 1
        calls['order'].append('admit')
    monkeypatch.setattr(disposable_lease, 'admit', admit)
    monkeypatch.setattr(disposable_lease, 'require_armed', lambda ship, action: calls['order'].append('armed'))
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda ship, tmux: calls.__setitem__('pin', calls['pin'] + 1))
    monkeypatch.setattr(raise_test, 'installed_copy', lambda ship, current: '/synthetic/qd')

    def child(argv, **kwargs):
        calls['up'].append((argv, kwargs['env'].get('QD_SEAT'), kwargs['env'].get('QD_TMUX_SOCKET')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    # Only raise_test's own reference is stood in for: git and every other caller keep the real subprocess.
    monkeypatch.setattr(raise_test, 'subprocess', SimpleNamespace(run=child, TimeoutExpired=TimeoutError))
    monkeypatch.setenv('QD_SEAT', 'rivet')
    monkeypatch.setenv('QD_SHIP', str(harbor.folder))
    return calls


def test_a_test_ship_starts_once_and_a_repeat_resumes_the_same_root_and_server(harbor, stubbed, monkeypatch):
    message = order(harbor, 'raise kind=test name=probe seat=rivet life=30')
    command = args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30,
                   on_captain_order=message.id)
    first = raise_captain.run(command, operations=None)
    assert (stubbed['open'], stubbed['start'], stubbed['admit'], stubbed['pin']) == (1, 1, 1, 1)
    argv, seat, socket = stubbed['up'][0]
    assert argv[-1] == 'up' and seat is None and socket.endswith('private-1.sock')
    assert calls_before_open(stubbed) == ['admit'], 'the lease is armed before anything is bound'
    roots = list((harbor.folder.parent.parent.parent / 'shm').iterdir())
    assert len(roots) == 1
    monkeypatch.setattr(raise_test, '_pinned_server', lambda entry: True)
    again = raise_captain.run(command, operations=None)
    assert (stubbed['open'], stubbed['start'], stubbed['admit'], stubbed['pin']) == (1, 1, 1, 1), 'one server only'
    assert len(stubbed['up']) == 2 and list((harbor.folder.parent.parent.parent / 'shm').iterdir()) == roots
    assert any('resuming' in line for line in again) and any('recorded' in line for line in first)
    assert all(argv[-1] == 'up' and seat is None for argv, seat, _ in stubbed['up']), 'each start is the child qd up'


def calls_before_open(calls):
    return calls['order'][:calls['order'].index('open')]


def test_a_start_error_after_the_bind_closes_the_owned_server_and_a_rerun_holds(harbor, stubbed, monkeypatch):
    message = order(harbor, 'raise kind=test name=probe seat=rivet life=30')
    command = args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30,
                   on_captain_order=message.id)
    from quarterdeck import daily_live
    monkeypatch.setattr(daily_live, 'start_private', lambda tmux: (_ for _ in ()).throw(OSError('interrupted')))
    with pytest.raises(ShipError, match='closed by this raise'):
        raise_captain.run(command, operations=None)  # bound, then the start failed before the pin
    assert stubbed['close'] == 1 and stubbed['admit'] == 1
    with pytest.raises(ShipError, match='reported for its creator to inspect'):
        raise_captain.run(command, operations=None)
    assert stubbed['order'][-1] == 'armed', 'the rerun proves the lease armed before it holds'
    assert stubbed['open'] == 1 and stubbed['up'] == []


def test_an_interruption_after_the_arm_before_the_bind_starts_cleanly_on_rerun(harbor, stubbed, monkeypatch):
    message = order(harbor, 'raise kind=test name=probe seat=rivet life=30')
    command = args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30,
                   on_captain_order=message.id)
    from quarterdeck import daily_live
    real_open = daily_live.open_private

    def interrupted(parent, environment=None):
        raise OSError('interrupted before the bind')
    monkeypatch.setattr(daily_live, 'open_private', interrupted)
    with pytest.raises(OSError):
        raise_captain.run(command, operations=None)
    assert stubbed['admit'] == 1 and stubbed['open'] == 0
    monkeypatch.setattr(daily_live, 'open_private', real_open)
    raise_captain.run(command, operations=None)
    assert stubbed['open'] == 1 and len(stubbed['up']) == 1 and stubbed['admit'] == 2


def test_a_changed_mapping_under_the_same_order_is_refused(harbor, stubbed):
    message = order(harbor, 'raise kind=test name=probe seat=rivet life=30')
    raise_captain.run(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30,
                           on_captain_order=message.id), operations=None)
    assert len(stubbed['up']) == 1, 'the first raise reached its child start'
    with pytest.raises(ShipError, match='already claimed'):
        raise_captain.run(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-local'], life=30,
                               model=['tester=qwen-local'], effort=['tester=medium'], on_captain_order=message.id),
                          operations=None)


def test_an_installed_copy_is_installed_once_and_then_only_verified(harbor, tmp_path, monkeypatch):
    from quarterdeck import copy_state, install
    current = SimpleNamespace(runtime=tmp_path / 'copy' / 'runtime', folder=tmp_path / 'copy')
    current.runtime.mkdir(parents=True)
    fact = dict(commit='c' * 40, package_digest='p' * 64, instance='i' * 32)
    installs = []

    def stage(origin, disposable):
        installs.append(1)
        (disposable.runtime / 'venv' / 'bin').mkdir(parents=True)
        return disposable.runtime / 'venv' / 'bin' / 'qd'
    monkeypatch.setattr(install, 'stage_disposable_copy', stage)
    monkeypatch.setattr(install, 'installed', lambda runtime: dict(fact))
    def select(folder, **kwargs):
        if folder == current.folder:
            return SimpleNamespace(qd=str(current.runtime / 'venv' / 'bin' / 'qd'), fact=dict(fact))
        return SimpleNamespace(qd='/origin/qd', fact=dict(fact))
    monkeypatch.setattr(copy_state, 'select', select)
    monkeypatch.setattr(copy_state, 'usable', lambda live, found: None)
    origin = SimpleNamespace(code='installed', folder=harbor.folder)
    first = raise_test.installed_copy(origin, current)
    assert raise_test.installed_copy(origin, current) == first and installs == [1], 'never installed over'
    monkeypatch.setattr(install, 'installed', lambda runtime: dict(fact, package_digest='q' * 64))
    with pytest.raises(ShipError, match='never installed over'):
        raise_test.installed_copy(origin, current)
    monkeypatch.setattr(install, 'installed', lambda runtime: dict(fact, pending=dict(commit='d' * 40)))
    with pytest.raises(ShipError, match='never installed over'):
        raise_test.installed_copy(origin, current)  # a pending installation on the disposable holds
    assert installs == [1]


def test_a_tended_shuttle_is_raised_and_started_under_the_raisers_claim(harbor, stubbed):
    message = order(harbor, 'raise kind=shuttle name=errand seat=rivet')
    started = []

    def up(current, environment=None):
        started.append((current.folder.name, environment))
        return 'crew up'
    lines = raise_captain.run(args(on_captain_order=message.id, pool=['anthropic=harbor-claude', 'openai=harbor-codex']),
                              operations=SimpleNamespace(up=up))
    assert started and started[0][0] == 'errand' and raise_desk.START_ENV in started[0][1]
    assert 'Fleet address: errand' in lines
    assert raise_order.claimed_for(harbor, started[0][1][raise_desk.START_ENV], 'rivet', 'errand')
    told = [m for m in post.Store(harbor.runtime).all() if m.to == 'desk' and m.sender == post.SHIP]
    assert len(told) == 1 and message.id in told[0].body


@pytest.mark.parametrize('kind, name, pools, extra', [
    ('shuttle', 'errand', ['anthropic=paid', 'openai=harbor-codex'], {}),
    ('design-forum', 'atelier', ['claude=paid', 'codex=harbor-codex', 'grok=harbor-claude'],
     dict(commissioner='keel@harbor')),
])
def test_a_forum_or_a_shuttle_on_a_pool_paid_by_key_is_refused(harbor, stubbed, kind, name, pools, extra):
    message = order(harbor, f'raise kind={kind} name={name} seat=rivet')
    with pytest.raises(ShipError, match='pool paid .* paid by key'):
        raise_captain.run(args(kind=kind, name=name, pool=pools, on_captain_order=message.id, **extra),
                          operations=SimpleNamespace(up=lambda *a, **k: pytest.fail('a seat was started')))
    assert not list((harbor.runtime / raise_order.FOLDER / 'claims').glob('*')), 'the order is not claimed'
    assert not [m for m in post.Store(harbor.runtime).all() if m.to == 'desk' and m.sender == post.SHIP]
    assert not (harbor.folder.parent / name).exists() and not (harbor.runtime / 'raise' / name).exists()


@pytest.mark.parametrize('model, effort, refused', [
    ([], [], True), (['tester=qwen-local'], [], True), ([], ['tester=medium'], True),
    (['tester=qwen-local'], ['tester=medium'], False),
])
def test_a_local_endpoint_needs_both_model_and_effort(harbor, model, effort, refused):
    form = raise_order.parse('raise kind=test name=probe seat=rivet life=30')
    command = args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-local'], life=30, model=model,
                   effort=effort)
    if refused:
        with pytest.raises(ShipError, match='name its model and effort'):
            raise_test.proposal(command, harbor, form)
    else:
        draft = raise_test.proposal(command, harbor, form)
        assert 'qwen-local' in draft.files['ship.toml'] and 'effort = "medium"' in draft.files['ship.toml']


def test_the_templates_own_program_needs_neither(harbor):
    form = raise_order.parse('raise kind=test name=probe seat=rivet life=30')
    draft = raise_test.proposal(args(kind='test', name='probe', tended_by=None, pool=['seat=harbor-claude'], life=30),
                                harbor, form)
    assert raise_test.template_program(draft.files['ship.toml']) == raise_test.harness_for(harbor, 'harbor-claude')


@pytest.mark.parametrize('declaration', [
    'not = [valid toml',
    '[ship]\nname = "test"\n',
    '[seats.tester]\nsession = "crew"\n',
    '[seats.tester]\nharness = 7\n',
    '[seats.tester]\nharness = "no-such-program"\n',
])
def test_a_template_without_a_known_program_is_refused(declaration):
    with pytest.raises(ShipError, match='test template'):
        raise_test.template_program(declaration)


def test_a_local_endpoint_takes_the_harness_layers_choice(harbor):
    from quarterdeck.harness import local_test
    assert raise_test.harness_for(harbor, 'harbor-local') == local_test.endpoint_program()

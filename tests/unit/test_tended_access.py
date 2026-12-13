"""A crew seat's commands on a ship its own ship tends: routing, the actor's proof and its refusals."""

import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import acts, cli, copy_state, fleet, servicectl, ship, tended_access
from quarterdeck.ship import ShipError

CREW = '''[ship]
name = "{name}"
code = "checkout"
{tended}
[pools.synthetic]
provider = "synthetic"

[sessions.crew]
title = "Crew {name}"

[sessions.office]
title = "Office {name}"
human = true

[seats.spock]
session = "crew"
role = "systems"
harness = "fake"
pool = "synthetic"

[seats.worker1]
session = "crew"
role = "worker"
harness = "fake"
pool = "synthetic"

[seats.bert]
session = "crew"
role = "hand"
harness = "fake"
pool = "synthetic"

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "synthetic"
'''

SEAT_ENVIRONMENT = ('QD_SEAT', 'QD_SHIP', 'TMUX', 'TMUX_PANE', 'QD_TMUX_SOCKET', 'QD_DEFAULT_SHIP',
                    tended_access.ACTOR_ENV)


@pytest.fixture(autouse=True)
def actor_left_behind(monkeypatch):
    """A routed command sets the actor in this process's environment, as a seat's qd does before its handoff; an
    in-process test that never reaches the target's admission would leave it for the next test in this process.
    Recorded here, it is gone when each test ends."""
    monkeypatch.setenv(tended_access.ACTOR_ENV, '')
    monkeypatch.delenv(tended_access.ACTOR_ENV)


def declare(project: Path, name: str, tended_by: str | None = None) -> Path:
    folder = project / 'ships' / name
    folder.mkdir(parents=True)
    tended = f'tended_by = "{tended_by}"' if tended_by else ''
    (folder / 'ship.toml').write_text(CREW.format(name=name, tended=tended))
    return folder.resolve()


@pytest.fixture
def fleet_pair(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    tender, mission = declare(project, 'tender'), declare(project, 'mission', 'tender')
    other = declare(project, 'other')
    for name in SEAT_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    tended_access.forget()
    monkeypatch.setattr(tended_access, 'inside_jail', lambda: False)
    yield SimpleNamespace(project=project, tender=tender, mission=mission, other=other)
    tended_access.forget()


def seat_of(monkeypatch, folder: Path, seat: str):
    """A seat's own environment, as its launch sets it."""
    monkeypatch.delenv(tended_access.ACTOR_ENV, raising=False)
    monkeypatch.setenv('QD_SEAT', seat)
    monkeypatch.setenv('QD_SHIP', str(folder))
    monkeypatch.setenv('QD_TMUX_SOCKET', '/nonexistent/own-server')
    monkeypatch.setenv('TMUX', '/nonexistent/own-server,1,0')
    monkeypatch.setenv('TMUX_PANE', '%1')


def parsed(*words):
    return cli.build_parser().parse_args(list(words))


def capable_service(monkeypatch, protocols=(tended_access.PROTOCOL,)):
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'service_identity', lambda runtime: dict(pid=1, protocols=list(protocols)))


def synthetic_copy(folder: Path, capable: bool) -> Path:
    """A recorded copy: the current package, or an older one whose CLI declares no actor protocol."""
    declaration = folder / 'ship.toml'
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', ''))
    venv = folder / 'runtime/venv'
    package = venv / 'lib/python3/site-packages/quarterdeck'
    if capable:
        shutil.copytree(Path(cli.__file__).parent, package, ignore=shutil.ignore_patterns('__pycache__'))
    else:
        package.mkdir(parents=True)
        (package / 'cli.py').write_text('# an older CLI\nTERMINAL_REPLIES_HANDOFF = "terminal-replies-v2"\n')
    (venv / 'bin').mkdir()
    (venv / 'bin/python').symlink_to(sys.executable)
    qd = venv / 'bin/qd'
    qd.write_text(f'#!{sys.executable}\n')
    qd.chmod(0o755)
    laws = venv / 'share/quarterdeck/standing-orders/laws.md'
    laws.parent.mkdir(parents=True)
    laws.write_text('- `example` synthetic law\n')
    (folder / 'runtime/installed.json').write_text(json.dumps(
        dict(commit='a' * 40, ref='copy', at='2026-11-28T00:00:00+00:00')))
    return qd


# -- the relationship ----------------------------------------------------------------------------------------------


def test_relation_is_proved_only_for_the_ship_the_declaration_names(fleet_pair):
    proved = tended_access.relation(fleet_pair.mission, fleet_pair.tender)
    assert proved.folder == fleet_pair.tender and proved.seats['spock'].role == 'systems'
    assert tended_access.relation(fleet_pair.mission, fleet_pair.other) is None
    assert tended_access.relation(fleet_pair.other, fleet_pair.tender) is None


def test_a_relation_named_but_unproved_names_the_missing_proof(fleet_pair):
    (fleet_pair.tender / 'ship.toml').write_text('[ship')  # the tender's declaration is unusable
    with pytest.raises(ShipError, match='no usable canonical declaration'):
        tended_access.relation(fleet_pair.mission, fleet_pair.tender)


# -- the invoking copy: routing ------------------------------------------------------------------------------------


def test_a_seats_permitted_read_is_routed_with_its_own_selection_cleared(fleet_pair, monkeypatch):
    seat_of(monkeypatch, fleet_pair.tender, 'worker1')
    monkeypatch.setenv('QD_DEFAULT_SHIP', str(fleet_pair.tender))
    args = parsed('--ship', str(fleet_pair.mission), 'status', '--line')
    assert cli.tended_route(args) is None
    for name in ('QD_SEAT', 'TMUX', 'TMUX_PANE', 'QD_TMUX_SOCKET', 'QD_DEFAULT_SHIP'):
        assert name not in os.environ, name
    assert os.environ['QD_SHIP'] == str(fleet_pair.mission)
    assert os.environ[tended_access.ACTOR_ENV] == 'worker1@tender'


@pytest.mark.parametrize('words', [('status',), ('watch',), ('ledger',), ('controls', 'worker1'),
                                   ('brief', 'worker1')])
@pytest.mark.parametrize('seat', ['spock', 'worker1'])
def test_every_read_verb_routes_for_a_read_role(fleet_pair, monkeypatch, words, seat):
    seat_of(monkeypatch, fleet_pair.tender, seat)
    assert cli.tended_route(parsed('--ship', str(fleet_pair.mission), *words)) is None
    assert os.environ[tended_access.ACTOR_ENV] == f'{seat}@tender'


def test_same_ship_and_untended_ships_are_left_as_they_were(fleet_pair, monkeypatch):
    for folder in (fleet_pair.tender, fleet_pair.other):
        seat_of(monkeypatch, fleet_pair.tender, 'spock')
        before = dict(os.environ)
        assert cli.tended_route(parsed('--ship', str(folder), 'fresh', 'worker1')) is None
        assert dict(os.environ) == before, 'no routing: the target ship\'s own selection refuses another ship\'s seat'


def test_a_person_shell_is_never_routed(fleet_pair, monkeypatch):
    before = dict(os.environ)
    assert cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'status')) is None
    assert dict(os.environ) == before


@pytest.mark.parametrize('seat, words, refusal', [
    ('worker1', ('fresh', 'worker1'), 'a worker seat; qd fresh on a tended ship is for systems'),
    ('bert', ('status',), 'a hand seat; qd status on a tended ship is for'),
    ('desk', ('status',), 'a desk seat'),
    ('nobody', ('status',), 'no declared seat'),
    ('spock', ('post', 'order', 'x', '--to', 'worker1'), 'may call only these on a tended ship'),
    ('spock', ('up',), 'may call only these on a tended ship'),
    ('desk', ('up',), 'may call only these on a tended ship'),
    ('worker1', ('set', 'worker1', 'model=x'), 'a worker seat; qd set on a tended ship is for desk, systems'),
    ('spock', ('set', 'worker1', 'pool=x'), 'sets only effort, model, service_tier'),
    ('spock', ('set', 'worker1', 'model=x', 'harness=codex'), 'sets only effort, model, service_tier'),
    ('spock', ('set', 'model=x'), 'names its seat'),
    ('spock', ('set', 'worker1', '--adopt'), 'takes no an adoption'),
    ('spock', ('set', 'worker1', 'model=x', '--declare'), 'takes no a declaration edit'),
    ('spock', ('set', 'worker1', 'model=x', '--on-operator-word'), "--on-operator-word is the desk's alone"),
    ('desk', ('set', 'worker1', 'model=x'), "only on the operator's own word"),
    ('spock', ('status', '--public', '/policy.json'), 'takes no its public projection'),
    ('spock', ('watch', 'worker1', '--save-screen'), 'takes no a saved screen'),
    ('spock', ('ledger', '--recover'), 'takes no ledger recovery'),
    ('spock', ('fresh', 'worker1', '--release'), "takes no a seat's own word"),
    ('spock', ('restart', 'worker1', '--cancel'), 'takes no request cancellation'),
])
def test_what_a_role_may_not_call_is_refused_before_anything_runs(fleet_pair, monkeypatch, seat, words, refusal):
    seat_of(monkeypatch, fleet_pair.tender, seat)
    before = dict(os.environ)
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), *words))
    assert refused is not None and refusal in refused, refused
    assert dict(os.environ) == before


def test_a_seats_sync_of_a_tended_ship_names_the_plain_environment_route(fleet_pair, monkeypatch):
    seat_of(monkeypatch, fleet_pair.tender, 'spock')
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'sync'))
    assert refused == ('qd sync of a tended ship is not routed from a seat; the First Officer syncs a tended ship '
                       'from a plain environment, with no QD_SEAT, QD_SHIP, TMUX, TMUX_PANE or QD_TMUX_SOCKET: '
                       f'qd --ship {fleet_pair.mission} sync')


def test_an_unproved_relation_is_refused_by_name_and_leaves_local_commands(fleet_pair, monkeypatch):
    (fleet_pair.tender / 'ship.toml').write_text('[ship')
    seat_of(monkeypatch, fleet_pair.tender, 'spock')
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'status'))
    assert refused.startswith('mission names tender as its tender, but the relationship is unproved (')
    assert refused.endswith("nothing ran on mission, and tender's own commands are unchanged")
    assert os.environ['QD_SEAT'] == 'spock'


def test_an_act_routes_only_where_copy_and_service_carry_the_protocol(fleet_pair, monkeypatch):
    seat_of(monkeypatch, fleet_pair.tender, 'spock')
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: False)
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'fresh', 'worker1'))
    assert refused == "mission's service is down; qd fresh is filed only through it, and qd up on mission is its operator's"

    capable_service(monkeypatch, protocols=())
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'stop', 'worker1'))
    assert refused.startswith(f"mission's running service predates {tended_access.PROTOCOL}: qd stop needs it restarted")
    assert f'qd --ship {fleet_pair.mission} sync' in refused

    monkeypatch.setattr(servicectl, 'service_identity', lambda runtime: None)
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'stop', 'worker1'))
    assert refused.startswith("mission's service identity is unconfirmed")

    capable_service(monkeypatch)
    for words in (('restart', 'worker1'), ('fresh', 'worker1'), ('stop', 'worker1'), ('submit', 'worker1'),
                  ('press', 'worker1', '[0] Skip'), ('type', 'worker1', 'go on'), ('set-aside', 'worker1', 'j.json')):
        seat_of(monkeypatch, fleet_pair.tender, 'spock')
        assert cli.tended_route(parsed('--ship', str(fleet_pair.mission), *words)) is None, words
        assert os.environ[tended_access.ACTOR_ENV] == 'spock@tender'


def test_an_older_copy_still_reads_but_takes_no_act(fleet_pair, monkeypatch):
    synthetic_copy(fleet_pair.mission, capable=False)
    capable_service(monkeypatch)
    seat_of(monkeypatch, fleet_pair.tender, 'spock')
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'fresh', 'worker1'))
    assert refused == (f"mission's copy predates {tended_access.PROTOCOL}: reads still work, but qd fresh needs mission "
                       f"synced to a copy with it; the First Officer syncs a tended ship from a plain environment, with "
                       f"no QD_SEAT, QD_SHIP, TMUX, TMUX_PANE or QD_TMUX_SOCKET: qd --ship {fleet_pair.mission} sync")
    assert cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'status')) is None
    assert os.environ[tended_access.ACTOR_ENV] == 'spock@tender'


def test_a_newer_copy_declares_the_protocol(fleet_pair):
    assert copy_state.supports_tended_actor(synthetic_copy(fleet_pair.mission, capable=True))
    assert cli.TENDED_ACTOR_HANDOFF == tended_access.PROTOCOL


# -- the copy that runs: the actor's own proof ---------------------------------------------------------------------


def test_the_running_copy_proves_the_actor_and_takes_it_out_of_the_environment(fleet_pair, monkeypatch):
    monkeypatch.setenv(tended_access.ACTOR_ENV, 'spock@tender')
    capable_service(monkeypatch)
    assert cli.tended_admit(parsed('--ship', str(fleet_pair.mission), 'fresh', 'worker1')) is None
    assert tended_access.actor() == 'spock@tender' and tended_access.caller() == 'spock@tender'
    assert tended_access.ACTOR_ENV not in os.environ, 'nothing this command starts inherits the actor'
    assert cli.caller_of(ship.load(fleet_pair.mission)) == 'spock@tender'
    assert cli.actor_field() == {'caller': 'spock@tender'}
    assert cli.tended_admit(parsed('--ship', str(fleet_pair.mission), 'status')) is None
    assert tended_access.actor() is None, 'the next command starts with no actor'


@pytest.mark.parametrize('named, words, refusal', [
    ('spock@other', ('status',), 'mission is not tended by other; nothing ran'),
    ('worker1@tender', ('fresh', 'worker1'), 'a worker seat; qd fresh on a tended ship is for systems'),
    ('spock', ('status',), 'QD_ACTOR must name seat@ship; nothing ran'),
    ('spock@tender', ('up',), 'may call only these on a tended ship'),
    ('desk@tender', ('up',), 'may call only these on a tended ship'),
])
def test_the_running_copy_refuses_an_actor_it_cannot_prove(fleet_pair, monkeypatch, named, words, refusal):
    monkeypatch.setenv(tended_access.ACTOR_ENV, named)
    refused = cli.tended_admit(parsed('--ship', str(fleet_pair.mission), *words))
    assert refused is not None and refusal in refused, refused
    assert tended_access.actor() is None


def test_the_running_copy_refuses_an_act_its_own_service_cannot_record(fleet_pair, monkeypatch):
    monkeypatch.setenv(tended_access.ACTOR_ENV, 'spock@tender')
    capable_service(monkeypatch, protocols=())
    refused = cli.tended_admit(parsed('--ship', str(fleet_pair.mission), 'stop', 'worker1'))
    assert refused.startswith(f"mission's running service predates {tended_access.PROTOCOL}")


def test_a_seat_of_the_ship_itself_ignores_a_stray_actor(fleet_pair, monkeypatch):
    seat_of(monkeypatch, fleet_pair.mission, 'worker1')
    monkeypatch.setenv(tended_access.ACTOR_ENV, 'spock@tender')
    assert cli.tended_admit(parsed('status')) is None
    assert tended_access.actor() is None and tended_access.caller() == 'worker1'


# -- the target's service ------------------------------------------------------------------------------------------


def service_of(folder):
    declared = ship.load(folder)
    human = {spec.name: declared.session_of(spec).human for spec in declared.seats.values()}
    return SimpleNamespace(ship=declared, seat=lambda name: SimpleNamespace(
        name=name, session=SimpleNamespace(human=human[name])))


@pytest.mark.parametrize('data, meta, answer', [
    (dict(kind='relaunch', seat='worker1', resume=False), dict(caller='spock@tender'), None),
    (dict(kind='stop', seat='worker1', caller='spock@tender'), {}, None),
    (dict(kind='press', seat='worker1', choice='[0] Skip', caller='spock@tender'), {}, None),
    (dict(kind='stop', seat='desk', caller='spock@tender'), {},
     "refused: desk sits in a human's session; spock@tender acts on no seat there"),
    (dict(kind='stop', seat='worker1', caller='worker1@tender'), {},
     'refused: worker1@tender is a worker seat; stop on a tended ship is for systems'),
    (dict(kind='relaunch', seat='worker1', resume=True), dict(caller='spock@other'), None),
    (dict(kind='control', seat='worker1', caller='spock@tender'), {},
     "refused: a tended ship's actor sets only effort, model, service_tier"),
    (dict(kind='control', seat='worker1', name='pool', value='x', caller='spock@tender'), {},
     "refused: a tended ship's actor sets only effort, model, service_tier"),
    (dict(kind='control', seat='worker1', name='model', value='x', caller='spock@tender'), {}, None),
    (dict(kind='control', seat='desk', name='model', value='x', caller='spock@tender'), {},
     "refused: desk sits in a human's session; spock@tender acts on no seat there"),
    (dict(kind='control', seat='worker1', name='model', value='x', caller='desk@tender'), {},
     "refused: desk@tender sets a tended ship's seat only on the operator's own word"),
    (dict(kind='control', seat='worker1', name='model', value='x', caller='desk@tender', on_operator_word=True), {},
     None),
    (dict(kind='control', seat='worker1', name='model', value='x', caller='worker1@tender', on_operator_word=True),
     {}, 'refused: worker1@tender is a worker seat; set on a tended ship is for desk, systems'),
    (dict(kind='stop', seat='worker1'), {}, None),
    (dict(kind='stop', seat='worker1', caller='spock'), {}, None),
])
def test_the_service_proves_each_actor_request_again(fleet_pair, data, meta, answer):
    service = service_of(fleet_pair.mission)
    found = tended_access.service_refusal(service, data, meta)
    if data.get('resume') is True:
        assert found == 'refused: mission is not tended by other; spock@other may not act here'
    else:
        assert found == answer


def test_the_service_log_names_a_relaunchs_actor_from_its_metadata():
    assert tended_access.logged(dict(kind='relaunch', seat='w'), dict(caller='spock@tender')) == {'actor': 'spock@tender'}
    assert tended_access.logged(dict(kind='relaunch', seat='w'), dict(caller='w')) == {}
    assert tended_access.logged(dict(kind='press', seat='w', caller='spock@tender'), {}) == {}, 'already in the body'


def test_screen_acts_take_a_qualified_systems_actor_and_refuse_others(fleet_pair):
    service = service_of(fleet_pair.mission)
    worker, desk = service.seat('worker1'), service.seat('desk')
    assert acts.authority(service.ship, 'spock@tender', worker) is None
    assert acts.authority(service.ship, 'worker1@tender', worker).startswith('refused: worker1@tender is a worker seat')
    assert acts.authority(service.ship, 'spock@tender', desk).startswith("refused: desk sits in a human's session")
    assert acts.authority(service.ship, 'spock', worker) is None, "the ship's own systems seat is unchanged"


def test_the_service_names_the_protocol_in_its_identity(tmp_path):
    servicectl.acknowledge(tmp_path, None, None)
    assert json.loads((tmp_path / 'service.identity.json').read_text())['protocols'] == [tended_access.PROTOCOL]


# -- restart and fresh by an admitted actor -------------------------------------------------------------------------


def admitted(fleet_pair, monkeypatch, *words):
    """The target's copy has admitted spock@tender for ``words``, as its own qd does before running the verb."""
    monkeypatch.setenv(tended_access.ACTOR_ENV, 'spock@tender')
    capable_service(monkeypatch)
    args = parsed('--ship', str(fleet_pair.mission), *words)
    assert cli.tended_admit(args) is None and tended_access.actor() == 'spock@tender'
    return args


def lifecycle_calls(monkeypatch):
    """Every call relaunch makes that changes a seat's state, recorded; the hold and intent ones still run."""
    from quarterdeck import request_queue, resting_failover, seat as seatmod, write_bound, relaunch_intent
    calls = []

    def spy(owner, name, result=None, through=False):
        original = getattr(owner, name)

        def recorded(*args, **kwargs):
            calls.append((name, args, kwargs))
            return original(*args, **kwargs) if through else result
        monkeypatch.setattr(owner, name, recorded)

    spy(write_bound, 'lift', through=True)
    spy(relaunch_intent, 'clear', through=True)
    spy(resting_failover, 'require_clear')
    spy(cli.service, 'request', result='filed')
    spy(request_queue, 'direct')
    spy(request_queue, 'cancel')
    spy(seatmod.Seat, 'restart')
    spy(seatmod.Seat, 'fresh')
    monkeypatch.setattr(request_queue, 'launch_binding', lambda seat: None)
    return calls


def held_fixtures(runtime: Path, seat: str) -> dict:
    """A synthetic write-bound hold and relaunch intent for ``seat``, as bytes."""
    from quarterdeck import relaunch_intent, write_bound
    written = {write_bound.path(runtime, seat): json.dumps(dict(seat=seat, outcome='held')).encode() + b'\n',
               relaunch_intent.path(runtime, seat): json.dumps(dict(seat=seat, kind='relaunch')).encode() + b'\n'}
    for path, data in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return written


@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_an_actors_relaunch_of_a_human_session_seat_is_refused_before_any_change(fleet_pair, monkeypatch, verb):
    args = admitted(fleet_pair, monkeypatch, verb, 'desk')
    runtime = ship.load(fleet_pair.mission).runtime
    written = held_fixtures(runtime, 'desk')
    calls = lifecycle_calls(monkeypatch)
    with pytest.raises(ShipError) as refused:
        args.run(args)
    assert str(refused.value) == "refused: desk sits in a human's session; spock@tender acts on no seat there"
    assert calls == [], 'no hold lifted, no intent cleared, nothing asked of the service or the seat'
    assert {path: path.read_bytes() for path in written} == written, 'hold and intent byte for byte as they were'
    assert not (runtime / 'log' / 'service.jsonl').exists()


def test_an_actors_restart_of_a_crew_seat_keeps_the_lifecycle_path(fleet_pair, monkeypatch):
    args = admitted(fleet_pair, monkeypatch, 'restart', 'worker1')
    runtime = ship.load(fleet_pair.mission).runtime
    calls = lifecycle_calls(monkeypatch)
    assert args.run(args) == 'filed'
    names = [name for name, _, _ in calls]
    assert names == ['require_clear', 'lift', 'request'], names
    assert calls[1][1] == (runtime, 'worker1', 'qd restart by spock@tender')
    _, positional, keywords = calls[2]
    assert positional == (runtime, 'relaunch')
    assert keywords == dict(seat='worker1', resume=True, caller='spock@tender', origin=None)


def test_a_local_relaunch_takes_no_actor_check(fleet_pair, monkeypatch):
    """With no admitted actor, a seat of the ship itself asks the service with no actor check. A person's seat
    asked about from a seat's process goes to the service's person rules, and nothing is lifted first."""
    monkeypatch.setenv('QD_SEAT', 'spock')
    monkeypatch.setenv('QD_SHIP', str(fleet_pair.mission))
    monkeypatch.setattr(tended_access, 'authority', lambda *a, **k: pytest.fail('no actor to judge'))
    calls = lifecycle_calls(monkeypatch)
    monkeypatch.setattr(cli.seatmod.Seat, 'is_working', lambda self: True)
    monkeypatch.setattr(cli.service, 'alive', lambda runtime: True)
    assert cli.relaunch(ship.load(fleet_pair.mission), 'desk', resume=True) == 'filed'
    assert [name for name, _, _ in calls] == ['require_clear', 'request']
    assert calls[1][2]['caller'] == 'spock'


# -- the tender's status -------------------------------------------------------------------------------------------


def test_the_tender_names_each_relation_it_cannot_prove(fleet_pair):
    tender = ship.load(fleet_pair.tender)
    assert tended_access.relation_alerts(tender) == [] and list(fleet.tended_ships(tender)) == ['mission']
    from quarterdeck import pool_fence
    fleet_pair.project.chmod(0o700)
    pool_fence.mark(fleet_pair.project)  # a throwaway project whose ships no scratch binds: the relation is unproved
    assert list(fleet.tended_ships(tender)) == []
    assert tended_access.relation_alerts(tender) == [
        'tended ship mission unproved: ship.tended_by requires both disposable ships to be bound to their owned scratch']
    assert tended_access.relation_alerts(ship.load(fleet_pair.other)) == []


def test_the_summary_says_exactly_which_verbs_each_role_calls():
    assert tended_access.summary() == [
        'reads (status, watch, ledger, controls, brief): captain, engineering, first-officer, operations, security, '
        'systems, worker',
        'acts (restart, fresh, stop, submit, press, type, set-aside): systems, never on a seat in a human session',
        'set (effort, model, service_tier of a named seat): systems, or the desk with --on-operator-word, never on a '
        'seat in a human session']


def test_a_jailed_seat_is_refused_by_name_before_anything_runs(fleet_pair, monkeypatch):
    monkeypatch.setattr(tended_access, 'inside_jail', lambda: True)
    seat_of(monkeypatch, fleet_pair.tender, 'spock')
    before = dict(os.environ)
    refused = cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'status'))
    assert refused == tended_access.JAILED.format(seat='spock', target='mission')
    assert dict(os.environ) == before


def test_a_seats_status_line_of_another_ship_goes_through_the_cli(fleet_pair, monkeypatch):
    """The text status line's short path skips the CLI; for a seat naming another ship it steps aside, so the route
    (or the other-ship refusal) decides."""
    from quarterdeck import presentation
    seat_of(monkeypatch, fleet_pair.tender, 'worker1')
    loaded = []
    monkeypatch.setattr(ship, 'load', lambda *args, **kwargs: loaded.append(args) or pytest.fail('short path taken'))
    assert presentation.command_line(['--ship', str(fleet_pair.mission), 'status', '--line']) is None
    assert presentation.command_line(['--ship', str(fleet_pair.other), 'status', '--line']) is None
    assert loaded == []
    assert presentation.unavailable_line(['--ship', str(fleet_pair.mission), 'status', '--line']) is None


# -- qd check ------------------------------------------------------------------------------------------------------


def test_qd_check_asks_for_one_tended_read_when_its_ship_tends_one(fleet_pair):
    from quarterdeck import check
    tender = ship.load(fleet_pair.tender)
    assert check.tended_target(tender) == fleet_pair.mission
    assert check.tended_target(ship.load(fleet_pair.other)) is None
    read_file = check.tended_read_file(tender.runtime, 'check-claude-ab12')
    body = check._task_body(Path('/p.txt'), 'qd-check-1', minimal=True, tended=(fleet_pair.mission, read_file))
    assert (f'qd --ship {fleet_pair.mission} status --line; echo "tended-read $?" > {read_file}\n') in body
    assert 'tended' not in check._task_body(Path('/p.txt'), 'qd-check-1', minimal=True)


def test_qd_check_tended_read_quotes_a_project_path_with_a_space_and_an_apostrophe(tmp_path):
    """The seat runs the step through its shell exactly as written: each path stays one word."""
    import subprocess
    from quarterdeck import check
    project = tmp_path / "the crew's project"
    target = project / 'ships' / 'mission'
    read_file = project / 'ships' / 'tender' / 'runtime' / 'check' / 'read.txt'
    for folder in (target, read_file.parent):
        folder.mkdir(parents=True)
    body = check._task_body(Path('/p.txt'), 'qd-check-1', minimal=True, tended=(target, read_file))
    command = body.split('exactly as written, and nothing else for this step:\n', 1)[1].split('\n', 1)[0]
    stub = tmp_path / 'bin'
    stub.mkdir()
    words = tmp_path / 'words.json'
    (stub / 'qd').write_text(f'#!{sys.executable}\nimport json, sys\n'
                             f'json.dump(sys.argv[1:], open({str(words)!r}, "w"))\n')
    (stub / 'qd').chmod(0o755)
    environment = dict(os.environ, PATH=f'{stub}{os.pathsep}{os.environ["PATH"]}')
    subprocess.run(['/bin/sh', '-c', command], check=True, env=environment)
    assert json.loads(words.read_text()) == ['--ship', str(target), 'status', '--line']
    assert read_file.read_text() == 'tended-read 0\n'


@pytest.mark.parametrize('written, receipt, jailed, passed', [
    ('tended-read 0\n', True, False, True),
    ('tended-read 2\n', False, True, None),
    ('tended-read 2\n', False, False, False),
    ('tended-read 0\n', False, False, False),
    (None, False, False, False),
])
def test_qd_check_verifies_the_tended_read_by_the_routes_receipt(fleet_pair, monkeypatch, written, receipt, jailed,
                                                                  passed):
    from quarterdeck import check, sandbox
    tender = ship.load(fleet_pair.tender)
    name = 'check-claude-ab12'
    folder = sandbox.ensure_check_proof_folder(tender.runtime, name)
    read_file = check.tended_read_file(tender.runtime, name)
    if written is not None:
        read_file.write_text(written)
    if receipt:
        (folder / tended_access.RECEIPT).write_text(json.dumps(dict(seat=name, target='mission')))
    monkeypatch.setattr(sandbox, 'seats_hidden', lambda argv: jailed)
    seat = SimpleNamespace(name=name, ship=tender, launched=lambda: SimpleNamespace(argv=['program']))
    found = check.tended_read_check(seat, fleet_pair.mission, read_file)
    assert found.passed is passed, found
    if passed is None:
        assert found.detail.startswith('not applicable: in a jail the route refuses')


def test_the_route_leaves_a_receipt_for_a_check_seats_read(fleet_pair, monkeypatch):
    from quarterdeck import check, sandbox
    name = 'check-claude-ab12'
    folder = sandbox.ensure_check_proof_folder(fleet_pair.tender / 'runtime', name)
    (folder / 'task').mkdir()
    seat_of(monkeypatch, fleet_pair.tender, name)
    assert cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'status', '--line')) is None
    assert json.loads((folder / tended_access.RECEIPT).read_text()) == dict(seat=name, target='mission')
    seat_of(monkeypatch, fleet_pair.tender, name)
    assert 'is for systems' in cli.tended_route(parsed('--ship', str(fleet_pair.mission), 'stop', 'worker1'))


def test_a_tended_ships_own_status_never_opens_its_tenders_declaration(fleet_pair, monkeypatch):
    mission = ship.load(fleet_pair.mission)
    opened = []
    read = tended_access._declared_tender
    monkeypatch.setattr(tended_access, '_declared_tender', lambda folder: opened.append(folder) or read(folder))
    assert tended_access.relation_alerts(mission) == []
    assert fleet_pair.tender not in opened and fleet_pair.other in opened
    assert tended_access.relation_alerts(SimpleNamespace(name='stand-in')) == []

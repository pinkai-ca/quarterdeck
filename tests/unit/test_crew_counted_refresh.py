"""qd refresh on a crew seat's own reply to the ship's threshold request (counted_reply's crew form).

Generated native rows on the measured Claude writer (2.1.331) and proved posts, in the stand-in seat: two measured
compactions raise the compaction journal's own threshold request (compaction.threshold_body, through compaction.tick);
its delivery is a confirmed attempt on this launch, typed as the turn's prompt; inside that one turn the seat posts its
handoff and its one-form report, then the turn closes, and the real close proof (closed_for_refresh) covers the report
and matches the last completed turn. The incident's isolated condition is the receipt reading that returns None
(handoff_prefix.receipt_inputs), counted: the plain route reads it and refuses in the incident's words, and the crew
form starts once without consulting it. An armed or attested readiness, another caller, another request form or a
changed binding keeps today's route and words.
"""

from dataclasses import replace
from datetime import datetime, timedelta
import json

import pytest

from quarterdeck import compaction, counted_reply, delivery_hold, handoff_refresh, post, request_queue, trusted_files
from quarterdeck import seat as seatmod
from quarterdeck.harness import handoff_prefix
from quarterdeck.ship import load
from tests.contract import test_claude_own_watch as forms

from . import test_restart_input_proof as restart_proof
from .test_counted_reply import capture_handoff, decide
from .test_refresh_own_watch import receipt
from .test_restart_input_proof import SESSION, stand_in

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

UNREADABLE = 'its ship delivery evidence cannot be read'
UNFINISHED = 'its compaction record holds unfinished work'
USED = 'its counted handoff has already been used or released'


def _ship(tmp_path, harness, provider, human=False, refresh=False, threshold=False):
    """The stand-in's ship with a systems seat beside the worker and the desk."""
    (tmp_path / 'ship.toml').write_text(
        '[ship]\nname="synthetic"\n[pools.only]\n'
        f'provider="{provider}"\n[sessions.crew]\n'
        f"human={'true' if human else 'false'}\n"
        '[seats.worker]\nsession="crew"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
        + ('refresh = true\n' if refresh else '') + ('fresh_after_compactions = 2\n' if threshold else '')
        + '[seats.spock]\nsession="crew"\nrole="systems"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
        '[seats.desk]\nsession="crew"\nrole="desk"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n')
    return load(tmp_path)


def crew_rig(tmp_path, monkeypatch, *, refresh=True, again=False, form='threshold', publish=True, inside=None):
    """The incident's shape on the measured writer, unarmed unless INSIDE arms it: INSIDE(rig) runs in the posting turn,
    after the report and before the turn closes (a binding, a filing, an attestation or an arming)."""
    monkeypatch.setattr(restart_proof, 'ship_with', _ship)
    rig = stand_in(tmp_path, monkeypatch, refresh=refresh, threshold=True, version=forms.NEW)
    runtime, record = rig.ship.runtime, rig.source.path
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    launch = rig.seat.launched()
    start = post.now() - timedelta(seconds=20)

    def moment(seconds):
        return start + timedelta(seconds=seconds)

    def append(*rows):
        with record.open('a') as stream:
            for row in rows:
                item = dict(row, sessionId=SESSION)
                if 'timestamp' in item:
                    delta = datetime.fromisoformat(item['timestamp']) - forms.AT
                    item['timestamp'] = (start + delta).isoformat()
                stream.write(json.dumps(item) + '\n')

    def answer(at, name, parent):
        return forms.row('assistant', at, forms.NEW, uuid=name, parentUuid=parent,
                         message=dict(role='assistant', stop_reason='end_turn',
                                      content=[dict(type='text', text='Synthetic answer')]))

    def duration(at, name, parent):
        return forms.row('system', at, forms.NEW, uuid=name, parentUuid=parent,
                         subtype='turn_duration', durationMs=1000)

    monkeypatch.setattr(delivery_hold, '_seat', lambda *args: rig.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda *args: rig.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    record.write_text('')
    previous = forms.typed(-14, 'previous', 'Earlier synthetic request')
    previous.update(uuid='prior', parentUuid=None)
    append(previous, answer(-13, 'prior-answer', 'prior'), duration(-12, 'prior-end', 'prior-answer'))
    parent = 'prior-end'
    for number, at in ((1, -10), (2, -8)):  # two measured compactions, in the boundary form the reader counts
        boundary = forms.row('system', at, forms.NEW, subtype='compact_boundary', uuid=f'compact-{number}',
                             compactMetadata=dict(trigger='manual', preTokens=100, postTokens=10))
        boundary.update(parentUuid=None, logicalParentUuid=parent)
        append(boundary)
        parent = boundary['uuid']
    reply = report = None
    with monkeypatch.context() as timing:
        timing.setattr(post, 'now', lambda: moment(-6))
        try:  # the reading alone, apart from the journal's observation of it
            reading = compaction.current(rig.seat)[1]
            read = f'count {reading.count}'
        except Exception as error:
            read = f'{type(error).__name__}: {error}'
        compaction.tick(rig.seat)
        data = compaction.load(runtime, 'worker') or {}
        assert data.get('request'), (f'current: {read}; journal reason {data.get("reason")!r}, '
                                     f'reading_unknown {data.get("reading_unknown")}, count {data.get("count")}')
        request = compaction.decode(data['request'])
        assert request.body == compaction.threshold_body()
        if again or form != 'threshold':
            timing.setattr(post, 'now', lambda: moment(-4))
            body = {'threshold': compaction.threshold_body(again=True),
                    'reworded': compaction.threshold_body() + ' Extra words.',
                    'person': handoff_refresh.request_text(True)}[form]
            request = store.new('order', post.SHIP, 'worker', body, subject=handoff_refresh.SUBJECT)
            data = compaction.load(runtime, 'worker')
            data['request'] = request.to_json()
            compaction.save(runtime, 'worker', data)
        assert (handoff_refresh.ship_request(request) == 'threshold') == (form == 'threshold')
        timing.setattr(post, 'now', lambda: moment(-1))
        attempts.close(attempts.open(request, 'worker', launch.pane, launch.pid, launch.at), 'delivered')
        prompt = forms.typed(0, 'prompt-refresh', post.typed([request]).rstrip('\n'))
        prompt.update(uuid='prompt-refresh', parentUuid=parent)
        call, result = receipt('handoff', 3, 'prompt-refresh')
        append(prompt, call)
        if publish:
            timing.setattr(post, 'now', lambda: moment(3))
            reply = store.prepare('order', 'worker', 'worker', 'Synthetic carry text', re=request.id)
            assert delivery_hold.prove(rig.ship, reply) is not None
            store.write(reply)
            told, reported = receipt('report', 6, 'handoff-result', tool='Read')
            append(result, told)
            timing.setattr(post, 'now', lambda: moment(6))
            report = store.prepare('report', 'worker', post.SHIP,
                                   f'Handoff: {reply.short}\nProtected work: none open\nHanded on: none',
                                   re=request.id)
            assert delivery_hold.prove(rig.ship, report) is not None
            store.write(report)
            append(reported)
            parent = 'report-result'
        else:
            append(result)
            parent = 'handoff-result'
        spock = replace(launch, pane='%2', pid=202, start='9')
        spock.write(trusted_files.path(runtime, 'spock', trusted_files.LAUNCH))
        monkeypatch.setattr(seatmod, 'process_start', lambda pid: {101: '1', 202: '9'}.get(pid, str(pid)))
        rig.order, rig.reply, rig.report, rig.store = request, reply, report, store
        if inside is not None:
            timing.setattr(post, 'now', lambda: moment(8))
            inside(rig)
    append(answer(10, 'final-answer', parent), duration(11, 'end', 'final-answer'))
    state, turns = rig.seat.harness.read(record)
    assert state.turn_open is False and turns[-1].ended == moment(11)
    close = rig.seat.harness.closed_for_refresh(state, forms.NEW)  # the real close proof, on the measured writer
    assert close is not None and close.turn.index == turns[-1].index
    rig.reads = []

    def unreadable(*args, **kwargs):
        rig.reads.append(getattr(args[0], 'name', None) if args else None)
        return None  # the incident's isolated condition: the receipt reading cannot be read

    monkeypatch.setattr(handoff_prefix, 'receipt_inputs', unreadable)

    def later():
        extra = forms.typed(12, 'later-prompt', 'A later synthetic turn')
        extra.update(uuid='later', parentUuid='end')
        append(extra, answer(13, 'later-answer', 'later'), duration(14, 'later-end', 'later-answer'))

    rig.later, rig.moment = later, moment
    return rig


def file(rig, caller, binding=None):
    options = dict(posted_reply=binding) if binding is not None else {}
    return request_queue.enqueue(rig.ship.runtime, 'refresh', dict(seat='worker', caller=caller, why='compactions',
                                                                  order=rig.order.id, **options))


def untouched(rig):
    assert not rig.live['killed'] and not rig.launches


def readiness(rig, armed):
    """The seat's own attestation inside its posting turn (compaction.prepare_ready), armed where ARMED
    (compaction.arm): the real journal states, each asserted before it is used."""
    hand = compaction.prepare_ready(rig.seat, rig.order.id, rig.reply.id)
    if armed:
        compaction.arm(rig.seat, **hand)
    data = compaction.load(rig.ship.runtime, 'worker')
    assert data.get('attestation') is not None and (data.get('ready') is not None) == armed


def settle(rig):
    """The journal's own recovery, as admitting runs it: recover under the seat's post admission, then save, and the
    journal read back for the decision."""
    runtime = rig.ship.runtime
    with post.admission(runtime, 'worker'):
        data = compaction.load(runtime, 'worker')
        compaction.recover(runtime, data, 'worker')
        compaction.save(runtime, 'worker', data)
    return compaction.load(runtime, 'worker')


def held_words(rig, recovered):
    """Today's words for the journal as the check's lifecycle hold reads it: the unfinished-work hold before the
    journal's own recovery, the readiness hold after it."""
    data = settle(rig) if recovered else compaction.load(rig.ship.runtime, 'worker')
    words = handoff_refresh.compaction_hold(rig.ship.runtime, 'worker',
                                            published=(rig.order.to_json(), rig.reply.to_json()))
    assert words == (compaction.readiness_hold(data) if recovered else UNFINISHED), words
    return words


@pytest.mark.parametrize('caller', ['worker', 'spock'])
@pytest.mark.parametrize('again', [False, True])
def test_the_incident_shape_starts_once_on_the_crew_form(tmp_path, monkeypatch, caller, again):
    rig = crew_rig(tmp_path, monkeypatch, again=again)
    binding = counted_reply.prepare(rig.seat, caller, order_id=rig.order.id)
    assert binding is not None and binding['caller'] == caller
    target = binding['target']
    assert (target['form'], target['order'], target['handoff'], target['report']) == (
        'crew', rig.order.id, rig.reply.id, rig.report.id)
    carried = capture_handoff(rig, monkeypatch)
    answer = decide(rig, file(rig, caller, binding), monkeypatch)
    assert handoff_refresh.started_line('worker', rig.order.id) in answer, answer
    assert rig.reads == []  # the bound start lifts the waiting-input check before the receipt reading
    assert rig.live['killed'] == ['%1'] and len(rig.launches) == 1
    assert any(key == rig.reply.id for key, _ in carried)
    use, = handoff_refresh.records(rig.ship.runtime)
    assert (use['phase'], use['handoff']) == ('done', rig.reply.id)
    again_answer = decide(rig, file(rig, caller, binding), monkeypatch)  # the same filing, once more: single use
    # The service's answer as filed: request_queue.answer writes it with one newline after it.
    refused = handoff_refresh.kept_refusal('worker', again_answer.removesuffix('\n'))
    assert refused is not None and refused.endswith(USED), again_answer
    assert rig.live['killed'] == ['%1'] and len(rig.launches) == 1  # no second start


@pytest.mark.parametrize('caller', ['spock', 'desk', None])
def test_without_the_crew_form_the_plain_route_meets_the_incident_refusal(tmp_path, monkeypatch, caller):
    rig = crew_rig(tmp_path, monkeypatch)
    if caller != 'spock':
        assert counted_reply.prepare(rig.seat, caller, order_id=rig.order.id) is None  # never the desk's, nor unnamed
    answer = decide(rig, file(rig, caller), monkeypatch)  # the plain route, as the incident met it
    assert answer.startswith('refused:') and UNREADABLE in answer, answer
    assert rig.reads  # it reached the receipt reading
    untouched(rig)


@pytest.mark.parametrize('shape', ['no handoff', 'reworded', 'person form', 'no refresh', 'fresh entry',
                                   'no order id'])
def test_other_shapes_gain_no_crew_binding(tmp_path, monkeypatch, shape):
    rig = crew_rig(tmp_path, monkeypatch, publish=shape != 'no handoff', refresh=shape != 'no refresh',
                   form={'reworded': 'reworded', 'person form': 'person'}.get(shape, 'threshold'))
    if shape == 'fresh entry':
        candidate, _ = handoff_refresh._explicit_handoff(rig.seat, rig.store, expected=None, own=None, read_only=True)
        assert candidate is not None and candidate[2]['owner'] == 'compaction'
        assert counted_reply.prepare(rig.seat, 'worker', candidate=candidate) is None  # qd fresh's entry as before
    elif shape == 'no order id':
        assert counted_reply.prepare(rig.seat, 'worker') is None  # the own relaunch ask as before
    else:
        assert counted_reply.prepare(rig.seat, 'worker', order_id=rig.order.id) is None
    untouched(rig)


@pytest.mark.parametrize('change', ['later turn', 'second report', 'another launch', 'hold owner', 'caller role'])
def test_a_changed_binding_refuses_at_the_recheck(tmp_path, monkeypatch, change):
    rig = crew_rig(tmp_path, monkeypatch)
    caller = 'spock' if change == 'caller role' else 'worker'
    binding = counted_reply.prepare(rig.seat, caller, order_id=rig.order.id)
    assert binding is not None
    path = file(rig, caller, binding)
    runtime = rig.ship.runtime
    if change == 'later turn':
        rig.later()
    elif change == 'second report':
        rig.store.new('report', 'worker', post.SHIP, 'Synthetic second report', re=rig.order.id)
    elif change == 'another launch':
        other = replace(rig.seat.launched(), start='2')
        monkeypatch.setattr(rig.seat, 'launched', lambda: other)
    elif change == 'hold owner':
        hold = delivery_hold.path(runtime, 'worker')
        hold.write_text(json.dumps(dict(json.loads(hold.read_text()), owner='refresh')))
    else:
        text = (rig.ship.folder / 'ship.toml').read_text().replace('role="systems"', 'role="operations"')
        (rig.ship.folder / 'ship.toml').write_text(text)
    answer = decide(rig, path, monkeypatch)
    assert answer.startswith('refused:'), answer
    untouched(rig)


def test_the_shared_predicate_reads_the_journal_request_and_its_own_hold(tmp_path, monkeypatch):
    rig = crew_rig(tmp_path, monkeypatch)
    candidate, _ = handoff_refresh._explicit_handoff(rig.seat, rig.store, expected=None, own=None, read_only=True)
    assert counted_reply._crew_threshold(rig.seat, rig.store, candidate)
    order, reply, publication = candidate
    assert not counted_reply._crew_threshold(rig.seat, rig.store, (order, reply, dict(publication, owner='refresh')))
    assert not counted_reply._crew_threshold(rig.seat, rig.store, (order, reply, dict(publication, request='other')))
    assert counted_reply._crew_caller(rig.ship, rig.seat, 'worker')
    assert counted_reply._crew_caller(rig.ship, rig.seat, 'spock')
    assert not counted_reply._crew_caller(rig.ship, rig.seat, 'desk')
    assert not counted_reply._crew_caller(rig.ship, rig.seat, None)


@pytest.mark.parametrize('caller', ['worker', 'spock'])
@pytest.mark.parametrize('armed', [False, True])
@pytest.mark.parametrize('recovered', [False, True])
def test_an_attested_or_armed_readiness_keeps_todays_route_and_words(tmp_path, monkeypatch, caller, armed, recovered):
    """Attested or armed inside the posting turn, before any filing: no crew binding is made, so the real queue filing
    takes the plain route. The journal stands as asserted (the unfinished-work hold before its own recovery, the
    readiness hold after it), and the plain route refuses in today's words before it reaches that hold: the seat's own
    attestation report is a second report on the request, which only the explicit route sets aside. Nothing is ended."""
    rig = crew_rig(tmp_path, monkeypatch, inside=lambda rig: readiness(rig, armed))
    held_words(rig, recovered)
    assert counted_reply.prepare(rig.seat, caller, order_id=rig.order.id) is None  # no crew binding is filed
    answer = decide(rig, file(rig, caller), monkeypatch)
    assert answer.startswith('refused:'), answer
    assert f'{rig.order.id} has 2 reports; exactly one, from worker to ship, counts' in answer, answer
    untouched(rig)
    data = compaction.load(rig.ship.runtime, 'worker')
    assert data.get('attestation') is not None and (data.get('ready') is not None) == armed  # left as it stood


@pytest.mark.parametrize('caller', ['worker', 'spock'])
@pytest.mark.parametrize('armed', [False, True])
@pytest.mark.parametrize('recovered', [False, True])
def test_readiness_after_a_bound_filing_holds_in_todays_words(tmp_path, monkeypatch, caller, armed, recovered):
    """Bound unarmed and filed, then attested or armed in the same turn before the decision: the explicit threshold
    route consults its takeover, which qd refresh's filing cannot prove (its caller's proof rides only inside the posted
    reply), so the journal holds in today's words; nothing takes it over and nothing is ended."""
    def bind_then_ready(rig):
        rig.binding = counted_reply.prepare(rig.seat, caller, order_id=rig.order.id)
        assert rig.binding is not None and rig.binding['target']['form'] == 'crew'
        rig.path = file(rig, caller, rig.binding)
        assert 'origin' not in request_queue.metadata(rig.path)  # only the nested proof, as enqueue files a refresh
        readiness(rig, armed)

    rig = crew_rig(tmp_path, monkeypatch, inside=bind_then_ready)
    words = held_words(rig, recovered)
    answer = decide(rig, rig.path, monkeypatch)
    assert answer.startswith('refused:') and words in answer, answer
    untouched(rig)
    data = compaction.load(rig.ship.runtime, 'worker')
    assert data.get('attestation') is not None and (data.get('ready') is not None) == armed  # left as it stood

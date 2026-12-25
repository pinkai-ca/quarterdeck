"""The grouped restart's unread checks before the input and before the restart (2.1.358): a strict append to the same
record is observed again under the deadline of the wait before it, and every other doubt stops at once, each check
keeping its first failed condition and its final one in fixed words. Synthetic readings and a fake clock only."""
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as private
from quarterdeck.harness import claude_qualification_shapes as shapes

DEADLINE = 125.0
PATH, INODE, SESSION = 'synthetic.jsonl', (1, 2), 'synthetic-session'
LAUNCH = dict(pane='%1', pid=1, start='1', at='2034-01-02T00:00:00+00:00', resume=SESSION)


class Clock:
    def __init__(self, now=100.0):
        self.now = now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def reading(raw, *, inode=INODE, launch=LAUNCH):
    return (PATH, inode, SESSION, raw), dict(launch=launch, session=SESSION, record=raw.decode())


A, AB, ABC = reading(b'a\n'), reading(b'a\nb\n'), reading(b'a\nb\nc\n')


def clean(**changes):
    """A reader state for unread_state's own predicates: clean, but for CHANGES. Fixed words only, no row content."""
    return SimpleNamespace(**(dict(queued=(), queue_error=None, turn_open=False, failure=None, ended_at_limit=False)
                              | changes))


def in_turn(items):
    """Each item in turn, the last repeated; a callable item is called for its value."""
    queue = list(items)

    def take(*_args):
        found = queue.pop(0) if len(queue) > 1 else queue[0]
        return found() if callable(found) else found
    return take


def collector(monkeypatch, readings, *, clock=None, states=(clean(),), **stand_ins):
    """A collector whose every check passes but those STAND_INS replace, reading READINGS in turn. Its unread_state
    is the real one, over STATES in turn from a stand-in read_bound under a stand-in binding."""
    clock = clock or Clock()
    monkeypatch.setattr(private, 'time', clock)
    reader = in_turn(readings)
    state = in_turn(states)
    monkeypatch.setattr(claude, 'read_bound', lambda path, binding: (state(), []))
    calls = SimpleNamespace(record=0, ready=0, opening=0)
    item = object.__new__(private.Collector)
    item.waits = {}
    item.probe_binding = lambda: None

    def record():
        calls.record += 1
        return reader()

    def ready(context):
        calls.ready += 1
        return 'frame'

    def opening():
        calls.opening += 1

    item.record, item.ready, item.require_no_opening = record, ready, opening
    item.require_launch = lambda: None
    item.unread_cleared = lambda *, launch=True: None
    item.unread_turn = lambda found, before: True
    for name, value in stand_ins.items():
        setattr(item, name, value)
    return item, calls, clock


TICKET = SimpleNamespace(guard=lambda: None)
SITES = {'input': dict(), 'restart': dict(initial=A[0], before=LAUNCH)}


def check(item, site, name='check', **options):
    return item.unread_settled(TICKET, name, DEADLINE, **(SITES[site] | options))


def kept(item, name='check'):
    found = item.waits[name]
    return found['outcome'], found['polls'], found['first'], found['final']


@pytest.mark.parametrize('site', SITES)
def test_a_stable_record_settles_at_once_and_names_no_failed_condition(monkeypatch, site):
    item, calls, _ = collector(monkeypatch, [A, A])
    assert check(item, site) == A
    assert kept(item) == ('proved', 1, None, 'settled')
    assert calls.ready == 0 and calls.opening == (1 if site == 'restart' else 0)


@pytest.mark.parametrize('site', SITES)
def test_post_compaction_appends_that_settle_within_the_deadline_pass(monkeypatch, site):
    item, calls, _ = collector(monkeypatch, [A, AB, AB, ABC, ABC, ABC])
    assert check(item, site) == ABC
    assert kept(item) == ('proved', 3, 'growing', 'settled')
    # Each re-observation proves the readiness and the preview again; before the restart the first one checks the
    # preview too, before the input the stage did before its composer wait.
    assert calls.ready == 2 and calls.opening == (3 if site == 'restart' else 2)


@pytest.mark.parametrize('site', SITES)
@pytest.mark.parametrize('case', ['changed', 'swapped', 'relaunched', 'across'])
def test_appends_that_change_the_prefix_or_swap_the_file_stop_at_once(monkeypatch, site, case):
    other = {'changed': reading(b'x\nb\n'), 'swapped': reading(b'a\nb\n', inode=(1, 3)),
             'relaunched': reading(b'a\nb\n', launch=dict(LAUNCH, pid=2)), 'across': AB}[case]
    sequence = [A, AB, reading(b'a\nc\n'), reading(b'a\nc\n')] if case == 'across' else [A, other, other]
    item, _, _ = collector(monkeypatch, sequence)
    with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
        check(item, site)
    first = 'growing' if case == 'across' else 'drift'
    assert kept(item) == ('stopped', 2 if case == 'across' else 1, first, 'drift')


@pytest.mark.parametrize('site', SITES)
def test_a_record_still_growing_at_the_deadline_expires_naming_the_growth(monkeypatch, site):
    growing = iter(reading(b'a\n' * n) for n in range(1, 10_000))
    item, _, _ = collector(monkeypatch, [lambda: next(growing)] * 2)
    with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
        check(item, site)
    outcome, polls, first, final = kept(item)
    assert (outcome, first, final) == ('expired', 'growing', 'growing') and polls > 1


@pytest.mark.parametrize('site', SITES)
def test_a_re_observation_never_begins_at_the_exact_deadline(monkeypatch, site):
    # The shared wait sleeps to the deadline exactly and calls the observation once more: it reads nothing.
    clock = Clock(DEADLINE - 0.125)  # exact in binary: the shared wait's last sleep lands on the deadline itself
    item, calls, _ = collector(monkeypatch, [A, AB, AB, AB], clock=clock)
    with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
        check(item, site)
    assert clock.now == DEADLINE and calls.record == 2 and calls.ready == 0
    assert kept(item) == ('expired', 2, 'growing', 'growing')


@pytest.mark.parametrize('site', SITES)
def test_a_re_observation_never_settles_at_the_exact_deadline(monkeypatch, site):
    # Begun just before the deadline, its second read lands on it: a stable record then is not settled.
    clock = Clock(DEADLINE - 0.5)

    def at_deadline():
        clock.now = DEADLINE
        return AB
    item, calls, _ = collector(monkeypatch, [A, AB, AB, at_deadline], clock=clock)
    with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
        check(item, site)
    assert calls.record == 4 and kept(item) == ('expired', 2, 'growing', 'growing')


@pytest.mark.parametrize('site', SITES)
def test_the_first_observation_is_made_even_when_the_wait_before_used_the_whole_deadline(monkeypatch, site):
    item, _, _ = collector(monkeypatch, [A, A], clock=Clock(DEADLINE + 5))
    assert check(item, site) == A and kept(item) == ('proved', 1, None, 'settled')


def stopped(word):
    def raise_stop(*_args, **_kwargs):
        raise qualification.Stop(word)
    return raise_stop


# Each of unread_state's eight predicates, failed by a stand-in reader state: fixed words, no row content.
PREDICATES = {
    'queued': dict(queued=('synthetic queued item',)),
    'queue_error': dict(queue_error='synthetic queue error'),
    'turn_open': dict(turn_open=True),
    'failure': dict(failure='synthetic failure'),
    'limit': dict(ended_at_limit=True),
    'error_hold': dict(error_hold='synthetic error hold'),
    'input_hold': dict(input_hold='synthetic input hold'),
    'unrecorded_hold': dict(unrecorded_hold='synthetic unrecorded hold'),
}
IMMEDIATE = {
    'readiness': dict(closed=None),
    'launch': dict(require_launch=stopped('qualification launch changed')),
    'transport': dict(unread_cleared=lambda *, launch=True: 'transport'),
    'inventory': dict(unread_cleared=lambda *, launch=True: 'inventory'),
    'record': dict(record=lambda: None),
    **{word: dict(states=(clean(**change),)) for word, change in PREDICATES.items()},
}


@pytest.mark.parametrize('site', SITES)
@pytest.mark.parametrize('word', IMMEDIATE)
def test_each_hold_or_doubt_stops_at_once_even_while_the_record_grows(monkeypatch, site, word):
    options = IMMEDIATE[word]
    item, calls, _ = collector(monkeypatch, [A, AB, ABC], **{k: v for k, v in options.items() if k != 'closed'})
    detail = 'qualification launch changed' if word == 'launch' else qualification.GROUPED_UNPROVED
    with pytest.raises(qualification.Stop, match=detail):
        check(item, site, **{k: v for k, v in options.items() if k == 'closed'})
    assert kept(item) == ('stopped', 1, word, word) and calls.record <= 1


@pytest.mark.parametrize('word', ['prefix', 'turn', 'opening'])
def test_the_restart_site_stops_at_once_on_its_own_conditions(monkeypatch, word):
    stand_ins = dict(turn=dict(unread_turn=lambda found, before: False),
                     opening=dict(require_no_opening=stopped(qualification.UNRESERVED_OPENING))).get(word, {})
    item, _, _ = collector(monkeypatch, [A, AB], **stand_ins)
    initial = (PATH, INODE, SESSION, b'z\n') if word == 'prefix' else A[0]
    detail = qualification.UNRESERVED_OPENING if word == 'opening' else qualification.GROUPED_UNPROVED
    with pytest.raises(qualification.Stop, match=detail):
        item.unread_settled(TICKET, 'check', DEADLINE, initial=initial, before=LAUNCH)
    assert kept(item) == ('stopped', 1, word, word)


@pytest.mark.parametrize('site', SITES)
def test_a_lost_readiness_on_re_observation_stops_and_names_it(monkeypatch, site):
    item, _, _ = collector(monkeypatch, [A, AB, AB], ready=lambda context: None)
    with pytest.raises(qualification.Stop, match=qualification.GROUPED_UNPROVED):
        check(item, site)
    assert kept(item) == ('stopped', 2, 'growing', 'readiness')


def unreadable(*_args):
    raise ValueError('generated')


@pytest.mark.parametrize('site, where', [('input', 'state'), ('restart', 'state'), ('restart', 'turn')])
def test_an_unreadable_state_or_turn_after_growth_names_itself_not_the_growth(monkeypatch, site, where):
    # The turn is read before the restart alone. The state is the real unread_state over a read that fails.
    stand_ins = (dict(states=(clean(), unreadable)) if where == 'state'
                 else dict(unread_turn=in_turn([True, lambda: unreadable()])))
    item, _, _ = collector(monkeypatch, [A, AB, AB], **stand_ins)
    with pytest.raises(ValueError):
        check(item, site)
    assert kept(item) == ('stopped', 2, 'growing', 'unreadable')


@pytest.mark.parametrize('site', SITES)
def test_a_preview_lost_after_growth_stops_before_the_input_under_its_own_detail(monkeypatch, site):
    # The preview holds where the stage or this check's first observation checked it, then an opening appears.
    proved = dict(input=0, restart=1)[site]
    previews = []

    def preview():
        previews.append(None)
        if len(previews) > proved:
            raise qualification.Stop(qualification.UNRESERVED_OPENING)
    item, calls, _ = collector(monkeypatch, [A, AB, AB], require_no_opening=preview)
    with pytest.raises(qualification.Stop, match=qualification.UNRESERVED_OPENING):
        check(item, site)
    assert kept(item) == ('stopped', 2, 'growing', 'opening') and calls.record == 2


@pytest.mark.parametrize('word', PREDICATES)
def test_unread_state_maps_each_reader_predicate_to_its_word(monkeypatch, word):
    item, _, _ = collector(monkeypatch, [A], states=(clean(**PREDICATES[word]),))
    assert item.unread_state(A) == word
    assert item.unread_empty(A) is False


def test_unread_state_names_the_first_predicate_in_order_and_none_for_a_clean_state(monkeypatch):
    every = {key: value for change in PREDICATES.values() for key, value in change.items()}
    item, _, _ = collector(monkeypatch, [A], states=(clean(**every),))
    assert item.unread_state(A) == 'queued'
    unknown, _, _ = collector(monkeypatch, [A], states=(clean(turn_open=None),))
    assert unknown.unread_state(A) == 'turn_open'  # an unknown turn is not a closed one
    settled, _, _ = collector(monkeypatch, [A], states=(clean(),))
    assert settled.unread_state(A) is None and settled.unread_empty(A) is True


def test_both_sites_of_the_restart_stage_use_the_check_under_their_own_deadlines(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(private, 'time', clock)
    server = private._ProbeTmux(socket=str(tmp_path / 'synthetic.sock'))
    item = object.__new__(private.Collector)
    item.waits, item.remote_prefix, item.launch = {}, None, dict(LAUNCH)
    item.candidate = SimpleNamespace(version=forms.GROUPED_VERSION)
    item.seat = SimpleNamespace(tmux=server, ship=SimpleNamespace(workspace=tmp_path))
    item.host = SimpleNamespace(baseline=SimpleNamespace(tmux=server))
    item.door = SimpleNamespace(tmux=server)
    item.settle_probes = item.require_no_opening = lambda: None
    item.delivery_inventory = lambda: ()
    item.restart_reached = lambda step: True
    item.input_outcome = None

    def ready(context):
        clock.now += 3  # each readiness wait takes its time before the check that follows it
        return 'frame'

    def press_input(ticket):
        item.input_outcome = qualification.INPUT_SUBMITTED
    item.ready, item.press_input = ready, press_input
    calls = []

    class Reached(Exception):
        pass

    def settled(ticket, name, deadline, **options):
        calls.append((name, deadline, options))
        if name == private.UNREAD_BEFORE_RESTART:
            raise Reached
        return A
    item.unread_settled = settled
    ticket = SimpleNamespace(reservation='0' * 64, guard=lambda: None)
    with pytest.raises(Reached):
        next(item.restart(ticket))
    (first, at_input, none), (second, at_restart, options) = calls
    assert (first, none) == (private.UNREAD_BEFORE_INPUT, {}) and at_input == 100.0 + private.TAKE_SECONDS
    assert second == private.UNREAD_BEFORE_RESTART
    assert options == dict(closed='frame', initial=A[0], before=LAUNCH)
    assert at_restart == clock.now - 3 + private.TAKE_SECONDS  # the readiness wait's own start


def test_the_trace_keeps_both_words_and_every_other_fact_of_the_wait():
    base = dict(outcome='expired', polls=3, elapsed_ms=40, read=(), rows={})
    plain = shapes.wait(base, aliases={})
    rendered = shapes.wait(base | dict(first='growing', final='growing'), aliases={})
    assert rendered == plain | dict(first='growing', final='growing')
    assert 'first' not in plain and 'final' not in plain
    settled = shapes.wait(base | dict(outcome='proved', first=None, final='settled'), aliases={})
    assert (settled['first'], settled['final'], settled['outcome']) == (None, 'settled', 'proved')
    unlisted = shapes.wait(base | dict(first='synthetic text', final='/synthetic/path'), aliases={})
    assert (unlisted['first'], unlisted['final']) == ('other', 'other')
    assert private.UNREAD_BEFORE_INPUT != private.UNREAD_BEFORE_RESTART

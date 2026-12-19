"""A crew seat whose screen the door cannot read is typed into all the same, and confirmed by the record
(law: one-door). Generated screens on a synthetic pane: no program runs and nothing is typed anywhere but the stand-in.

What still holds: a person's own session, a box the door can read that is not empty or whose activity is unknown,
a frame that could not be captured, an absent program, a starting frame, a program that takes no input while it works,
a box the program measurably does not draw in a short pane, and the few screens where typing could do real harm,
found by plain signs on the bottom rows.
"""

import json
from datetime import timedelta

import pytest

from quarterdeck import idle, pending, post, unread_screen, watch
from quarterdeck.harness import capabilities
from quarterdeck.door import UNREAD, UNREAD_NOTE, Door
from quarterdeck.ship import Session
from quarterdeck.tmux import TmuxError
from .test_pending_delivery import input_row, setup  # noqa: F401 -- a synthetic Codex seat on a stand-in pane

READABLE = '› {box}\n\n  test low · /work\n'
UNREADABLE = '› {box}\n\n  test low unmeasured-word · /work\n'  # a status row the reader does not know


@pytest.fixture
def crew(setup, monkeypatch):
    svc, seat, live, record = setup
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = (post.now() - timedelta(minutes=10)).isoformat()  # past the program's start bound
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))
    live.update(form=UNREADABLE, below='', fail=False)

    def capture(*a, **k):
        if live['fail']:
            raise TmuxError('generated capture failure')
        return live['form'].format(box=live['box'].replace('\n', '\n  ')) + live['below']
    svc.tmux.capture = capture
    return svc, seat, live, record


def send(svc, seat, body='a generated order\nsecond line'):
    message = svc.store.new('order', 'desk', seat.name, body)
    svc.deliver(seat, [message])
    return message


def test_an_unreadable_crew_screen_is_typed_once_submitted_and_left_to_the_record(crew):  # law: one-door
    svc, seat, live, record = crew
    reading = Door(seat).reading()
    assert reading.open and reading.unread and str(reading) == UNREAD
    message = send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1
    assert svc.attempts.latest()[message.id] == 'pending'
    [proof] = pending.active(seat)
    assert proof.data.get('unread') is True and proof.data['phase'] == 'submitted'
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'never typed again by itself'


def test_a_readable_box_keeps_its_rules(crew):
    svc, seat, live, record = crew
    live.update(form=READABLE, box='a person\'s draft')
    assert Door(seat).reading().reason == 'text in the box'
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 0


def test_a_box_read_after_the_paste_that_shows_something_else_is_not_submitted(crew, monkeypatch):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live.update(form=READABLE, box='other text')  # the box becomes readable, and is not the message
    svc.tmux.paste = paste
    message = send(svc, seat)
    assert live['pasted'] == 1 and live['submitted'] == 0
    assert svc.attempts.latest()[message.id] == 'blind'


@pytest.mark.parametrize(('below', 'kind'), [
    ('  Help improve the model with your chats? (Y/n)', 'data'),
    ('  Upgrade your plan to continue', 'plan'),
    ('  Sign in to continue', 'sign-in'),
    ('  esc again to edit previous message', 'undo'),
    ('  Rewind to an earlier message', 'undo'),
], ids=['data', 'plan', 'sign-in', 'codex backtrack', 'rewind'])
def test_a_sign_of_harm_on_an_unreadable_screen_holds_and_types_nothing(crew, below, kind):
    svc, seat, live, record = crew
    live['below'] = below + '\n'
    reading = Door(seat).reading()
    assert not reading.open and reading.clears == 'needs a human' and reading.named_hold
    # superseded wording (the replacement design): the named kinds have new fixed words and are held for Systems
    assert reading.reason == unread_screen.held(kind) and unread_screen.sign_of(reading.reason) == kind
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 0


def test_an_undo_word_above_the_bottom_rows_is_the_transcript_and_does_not_hold(crew):
    svc, seat, live, record = crew
    live['form'] = 'We will revert that change later.\n' + '\n' * 14 + UNREADABLE
    assert Door(seat).reading().open


@pytest.mark.parametrize(('sign', 'kind'), [
    ('Help improve the model with your chats?', 'data'),
    ('Allow the use of your chats to train and improve the models', 'data'),
], ids=['data', 'train and improve'])
def test_a_whole_screen_sign_holds_wherever_it_stands_on_a_screen_with_no_box(crew, sign, kind):  # law: one-door
    svc, seat, live, record = crew
    live['form'] = sign + '\n' + '\n' * 20 + UNREADABLE
    reading = Door(seat).reading()
    # superseded wording (the replacement design): the named kinds have new fixed words and are held for Systems
    assert not reading.open and reading.reason == unread_screen.held(kind)
    send(svc, seat)
    assert live['pasted'] == 0


@pytest.mark.parametrize('sign', ['Sign\u200b in to continue', '\x1b[1mSign\x1b[0m in to continue', 'Sign\n  in to continue',
                                  'ＳＩＧＮ ＩＮ to continue'], ids=['zero-width', 'escapes', 'wrapped', 'full-width'])
def test_a_sign_is_found_however_it_is_drawn(crew, sign):
    svc, seat, live, record = crew
    live['below'] = sign + '\n'
    assert not Door(seat).reading().open


def test_a_digit_keyed_survey_is_never_typed_into(crew):
    svc, seat, live, record = crew
    live['below'] = '  How did that go?\n  1 Bad  2 Fine  3 Good  0 Dismiss\n'
    send(svc, seat, body='Rate 3 of 5 points\n1. first')
    assert live['pasted'] == live['submitted'] == 0


def test_a_menu_of_other_choices_with_no_box_is_held_with_the_switch_off(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setattr(unread_screen, 'REFUSE_CHOICE_LISTS', False)
    # No upgrade in it (the replacement design): an upgrade offer is a named sign of its own, not a plain list.
    live['form'] = '  Generated question\n\n› 1. Continue as before\n  2. Keep waiting\n  3. Learn more\n'
    reading = Door(seat).reading()
    assert not reading.open and 'a list of choices' in reading.reason
    send(svc, seat)
    assert live['pasted'] == 0


def test_a_paste_that_opens_a_picker_is_never_submitted(crew):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live['below'] = '  Restore the code and/or conversation to the point before…\n  › 1. first\n  2. second\n'
    svc.tmux.paste = paste
    message = send(svc, seat)
    assert live['pasted'] == 1 and live['submitted'] == 0
    assert svc.attempts.latest()[message.id] == 'blind'


def test_a_message_without_its_head_is_never_typed_into_an_unread_screen(crew):
    svc, seat, live, record = crew
    delivery = Door(seat).deliver('/delete this session')
    assert delivery.result == 'withheld' and 'does not begin with its head' in delivery.detail
    assert live['pasted'] == 0


def test_every_unread_delivery_is_a_bracketed_paste(crew):
    svc, seat, live, record = crew
    seen = []
    real_paste = svc.tmux.paste

    def paste(*args, **kwargs):
        seen.append(kwargs)
        real_paste(*args)
    svc.tmux.paste = paste
    send(svc, seat)
    assert seen == [{}], 'the default paste: bracketed (tmux paste -p), never keys'


def test_a_person_s_session_is_never_admitted(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setitem(svc.ship.sessions, 'bridge', Session('bridge', 'Test', human=True))
    reading = Door(svc.seat('worker')).reading()
    assert not reading.open and not reading.unread


def test_a_failed_capture_and_an_absent_program_are_named_apart_and_never_typed_into(crew):
    svc, seat, live, record = crew
    live['fail'] = True
    assert Door(seat).reading().reason == 'screen could not be captured'
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 0
    live.update(fail=False, pane=None)
    assert Door(seat).reading().reason == 'no program in the pane'


def test_a_starting_frame_still_waits(crew):
    svc, seat, live, record = crew
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = post.now().isoformat()
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))
    reading = Door(seat).reading()
    assert not reading.open and reading.clears == 'time'


def test_a_program_that_takes_no_input_while_it_works_holds(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setattr(type(seat.harness), 'queues_while_working', lambda self, spec: False)
    reading = Door(seat).reading()
    assert not reading.open and 'takes no input while it works' in reading.reason
    send(svc, seat)
    assert live['pasted'] == 0


def unconfirmed_unread(crew, monkeypatch):
    """An unread delivery, submitted and not confirmed, past the door's wait: what the one look settles."""
    svc, seat, live, record = crew
    message = send(svc, seat)
    [proof] = pending.active(seat)
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)
    monkeypatch.setattr(post, 'now', lambda: later)
    assert proof.reading(seat, None)[1] == 'needs a human'
    return message, proof


def test_recovery_counts_an_unread_delivery_the_record_shows_as_delivered(crew, monkeypatch):  # law: one-door
    svc, seat, live, record = crew
    message, proof = unconfirmed_unread(crew, monkeypatch)
    input_row(record, post.typed([message]), post.now())
    assert pending.one_look(svc, seat) == [f'{message.short} to worker: delivered (the record shows it)']
    assert svc.attempts.latest()[message.id] == 'delivered'
    assert live['pasted'] == live['submitted'] == 1, 'nothing typed or pressed again'


def test_recovery_never_retypes_into_a_screen_it_cannot_read(crew, monkeypatch):  # law: one-door
    """The law lets the look type once more into an idle seat; it does so only after it reads an empty box, so an
    unread screen with no record of the message is held and never typed again by itself."""
    svc, seat, live, record = crew
    message, proof = unconfirmed_unread(crew, monkeypatch)
    live['box'] = ''
    monkeypatch.setattr(idle, 'reading', lambda seat, **kwargs: (None, None))
    from .test_door_one_look import NO_APPEND_ONLY
    assert pending.one_look(svc, seat) == [f'{message.short} to {seat.name}: held · {NO_APPEND_ONLY}']
    look = json.loads(proof.path.read_text())['look']
    assert look['outcome'] == 'held' and look['saw'] == NO_APPEND_ONLY[:200]
    assert pending.one_look(svc, seat) == [], 'never again by itself'
    assert live['pasted'] == live['submitted'] == 1
    assert proof.reading(seat, None)[1] == 'needs a human'


def test_an_unread_delivery_is_noted_on_the_seat_s_watch(crew):  # law: one-door
    svc, seat, live, record = crew
    message = send(svc, seat)
    note = json.loads((seat.trusted / UNREAD_NOTE).read_text())
    assert note['message'] == message.id and note['launch'] == seat.launched().at
    data = watch.seat_reading(seat)
    assert data['unread_delivery'] == dict(at=note['at'], message=message.id)
    assert any('last delivery typed without reading the screen: ' + message.id in line
               for line in watch.render_full(data))


def test_a_note_from_another_launch_is_not_shown(crew):
    svc, seat, live, record = crew
    (seat.trusted / UNREAD_NOTE).write_text(json.dumps(dict(at='x', message='y', launch='other')))
    assert watch.unread_delivery(seat, seat.launched()) is None


def test_a_tall_picker_s_title_is_read_wherever_it_stands():
    picker = ('  Restore the code and/or conversation to the point before…\n'
              + '\n'.join(f'  › generated message {n}' for n in range(60)) + '\n')
    assert unread_screen.harm('claude', 'transcript\n' + picker) == unread_screen.KINDS['undo']
    assert capabilities.harm_rows('claude') >= unread_screen.ROWS


@pytest.mark.parametrize('title', ['Make a plan to restore the build', 'Sign in flow and billing page'])
def test_a_thread_title_in_the_status_rows_never_holds(title):
    one = f'› box\n\n  GPT-6.3-Astra max fast · ~/work/project · {title}\n  ← for agents · ? for shortcuts\n'
    wrapped = ('› box\n\n  GPT-6.3-Astra max · ~/dev/quarterdeck/ships/enterprise/runtime/release-\n'
               f'  qualifications/generated/workspace · {title}\n  ← for agents · ? for shortcuts\n')
    assert unread_screen.harm('codex', one) is None and unread_screen.harm('codex', wrapped) is None
    assert unread_screen.harm('codex', one.replace(title, 'generated', 1).replace(
        '› box\n', '› box\n  Upgrade your plan to continue\n', 1)) is not None, 'the same sign outside them holds'


def test_rows_under_the_status_that_no_footer_closes_are_read():
    screen = '› box\n\n  GPT-6.3-Astra max · ~/work/project\n  Upgrade your plan to continue\n'
    # superseded key (the replacement design): a plan is its own kind
    assert unread_screen.harm('codex', screen) == unread_screen.KINDS['plan']


def test_claude_s_consumer_terms_training_dialog_holds_above_the_bottom_rows():  # law: one-door
    """A made-up frame of the pinned Claude Code's terms dialog: title and text high, choices below, no box."""
    frame = '\n'.join(['  Updates to Consumer Terms and Policies', '', '  Generated paragraph one.',
                       '  Generated paragraph two.', *[''] * 14, '  › 1. Generated choice', '  2. Generated choice'])
    assert unread_screen.harm('claude', frame) == unread_screen.KINDS['data']
    assert unread_screen.harm('claude', frame.replace('  Updates to Consumer Terms and Policies',
                                                      '  Help improve our AI models')) == unread_screen.KINDS['data']


def test_the_choice_list_hold_is_one_switch(monkeypatch):
    frame = 'Generated question\n› 1. First\n  2. Second\n'
    assert unread_screen.harm('codex', frame) == unread_screen.KINDS['choices']
    monkeypatch.setattr(unread_screen, 'HOLD_CHOICE_LISTS', False)
    assert unread_screen.harm('codex', frame) is None


@pytest.mark.parametrize('start', ['/', '!', '#', '@', '?', '\\'])
def test_text_without_the_head_is_never_typed_into_an_unread_screen(crew, start):
    svc, seat, live, record = crew
    assert Door(seat).deliver(start + 'generated').result == 'withheld' and live['pasted'] == 0


def test_a_short_picker_row_is_never_hidden_by_the_message_s_own_words():
    payload = 'qd > order from desk · ord-x\nPlease choose:\n1. Yes, go ahead with the generated plan\n'
    capture = 'qd > order from desk · ord-x\n› 1. Yes\n  2. No\n'
    kept = unread_screen.without(capture, payload)
    assert '1. Yes' in kept and '2. No' in kept and 'qd > order from desk' not in kept


@pytest.mark.parametrize('words', ['We hit the rate limit twice today.', 'How is the build going?', 'Some feedback on it.'])
def test_a_survey_word_alone_in_a_transcript_does_not_hold(crew, words):
    svc, seat, live, record = crew
    live['form'] = words + '\n' + '\n' * 20 + UNREADABLE
    assert Door(seat).reading().open


def test_a_survey_word_with_a_digit_keyed_row_on_the_bottom_rows_holds(crew):
    svc, seat, live, record = crew
    live['below'] = '  How was this session?\n  1: Bad   2: Fine   3: Good\n'
    reading = Door(seat).reading()
    # superseded wording (the replacement design): the named kinds have new fixed words and are held for Systems
    assert not reading.open and reading.reason == unread_screen.held('data')


# A list of choices that names no kind the ship names. It offered an upgrade before the replacement design made an
# upgrade offer a named sign of its own; such a list is now held for Systems (test_door_named_signs).
MENU = '  Generated question\n\n› 1. Continue as before\n  2. Keep waiting\n'


@pytest.fixture
def refusing(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setattr(unread_screen, 'REFUSE_CHOICE_LISTS', True)
    monkeypatch.setattr(Door, 'escape_wait', lambda self: 0)
    live.update(form=MENU + UNREADABLE, pressed=[])

    def keys(pane, *pressed):
        live['pressed'].append(pressed)
        if pressed == ('Escape',):
            live['form'] = READABLE  # the list closes onto the ordinary composer, read and empty
        else:
            live['submitted'] += 1
    svc.tmux.keys = keys
    return svc, seat, live, record


def test_a_list_of_choices_is_refused_with_the_safe_no_recorded_first_then_delivered(refusing):  # law: one-door
    svc, seat, live, record = refusing
    message = send(svc, seat)
    assert live['pressed'][0] == ('Escape',) and live['pressed'].count(('Escape',)) == 1
    assert live['pasted'] == 1 and live['submitted'] == 1 and svc.attempts.latest()[message.id] == 'pending'
    from quarterdeck import acts
    last = acts.last(seat)
    assert last['verb'] == 'refuse-choices' and last['key'] == 'Escape' and last['outcome'] == 'pressed'
    assert 'screen' not in last, 'no screen text is recorded'
    assert acts.describe(last).startswith('last act: refused a list of choices with Escape')


@pytest.mark.parametrize('after', ['unchanged', 'still unread'])
def test_after_the_refusal_only_a_readable_empty_box_takes_the_message(refusing, after):
    svc, seat, live, record = refusing

    def keys(pane, *pressed):
        live['pressed'].append(pressed)
        if after == 'still unread':
            live['form'] = UNREADABLE  # closed, but onto a screen the door still cannot read
    svc.tmux.keys = keys
    send(svc, seat)
    assert live['pressed'] == [('Escape',)] and live['pasted'] == 0, 'one key, never two, and nothing typed'


def test_a_changed_pane_after_the_refusal_types_nothing(refusing):
    svc, seat, live, record = refusing

    def keys(pane, *pressed):
        live['pressed'].append(pressed)
        live['form'] = READABLE
        from dataclasses import replace
        live['pane'] = replace(live['pane'], pid=999)
    svc.tmux.keys = keys
    send(svc, seat)
    assert live['pasted'] == 0


def test_no_refusal_while_a_turn_is_open_or_the_screen_reads_working(refusing, monkeypatch):
    svc, seat, live, record = refusing
    from types import SimpleNamespace
    live['form'] = '• Working (3s • esc to interrupt)\n' + MENU + UNREADABLE
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0
    live['form'] = MENU + UNREADABLE
    monkeypatch.setattr(type(seat.harness), 'state', lambda self, path: SimpleNamespace(turn_open=True))
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0


def test_no_refusal_with_a_sign_of_harm_or_without_a_safe_key(refusing, monkeypatch):
    svc, seat, live, record = refusing
    live['form'] = '  Upgrade your plan to continue\n' + MENU + UNREADABLE
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0
    live['form'] = MENU + UNREADABLE
    from quarterdeck.harness import capabilities
    monkeypatch.setattr(capabilities, 'safe_no', lambda harness: None)
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0


def test_the_switch_off_holds_the_list(refusing, monkeypatch):
    svc, seat, live, record = refusing
    monkeypatch.setattr(unread_screen, 'REFUSE_CHOICE_LISTS', False)
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0


def test_the_wait_after_escape_takes_tmux_s_escape_time(crew):
    svc, seat, live, record = crew
    svc.tmux.run = lambda *args: '25\n'
    assert Door(seat).escape_wait() == pytest.approx(0.025 + 0.3)
    svc.tmux.run = lambda *args: (_ for _ in ()).throw(OSError('generated'))
    assert Door(seat).escape_wait() == pytest.approx(0.5 + 0.3)


def test_the_safe_no_table():
    from quarterdeck.harness import capabilities
    assert {name: capabilities.safe_no(name) for name in ('codex', 'claude', 'opencode', 'pi', 'grok', 'antigravity',
                                                          'muse')} == dict(codex='Escape', claude='Escape',
                                                                           opencode=None, pi=None, grok=None,
                                                                           antigravity=None, muse=None)


@pytest.mark.parametrize(('hint', 'key'), [('  Esc to cancel', 'Escape'), ('  esc to close · ↑↓ to move', 'Escape'),
                                           ('', None), ('  Enter to confirm', None)],
                         ids=['esc to cancel', 'esc to close', 'no hint', 'another hint'])
def test_claude_s_safe_no_needs_its_own_hint_on_the_frame(hint, key):
    frame = 'Generated dialog\n› 1. First\n  2. Second\n' + hint + '\n'
    assert unread_screen.refusal_key('claude', frame) == key
    assert unread_screen.refusal_key('codex', frame) == 'Escape', 'no hint is asked of Codex'
    assert unread_screen.refusal_key('opencode', frame) is None and unread_screen.refusal_key('pi', frame) is None


def test_the_wait_past_escape_time_comes_before_the_second_read_and_any_paste(refusing, monkeypatch):
    svc, seat, live, record = refusing
    events = []
    monkeypatch.setattr(Door, 'escape_wait', lambda self: 0.0125)
    from quarterdeck import door as doormod
    real_sleep, real_paste, real_keys = doormod.time.sleep, svc.tmux.paste, svc.tmux.keys

    def sleep(seconds):
        if seconds == 0.0125:
            events.append('waited')
        real_sleep(0)
    monkeypatch.setattr(doormod.time, 'sleep', sleep)

    def keys(pane, *pressed):
        events.append(('key',) + pressed)
        real_keys(pane, *pressed)

    def paste(*args):
        events.append('paste')
        real_paste(*args)
    svc.tmux.keys, svc.tmux.paste = keys, paste
    real_capture = svc.tmux.capture

    def capture(*a, **k):
        events.append('read')
        return real_capture(*a, **k)
    svc.tmux.capture = capture
    send(svc, seat)
    escape = events.index(('key', 'Escape'))
    assert events[escape + 1] == 'waited', 'nothing is read or typed before the wait'
    assert 'paste' in events[escape + 1:] and events.index('paste') > escape + 1


@pytest.mark.parametrize('hold', ['wall', 'pending hold', 'turn failure', 'adapter obstruction', 'copy mode',
                                  'saved pane obstruction', 'short pane', 'changed pane', 'changed launch',
                                  'known screen'])
def test_a_refusable_list_on_a_seat_the_door_otherwise_holds_gets_no_key_and_no_act(refusing, monkeypatch, hold):
    """The refusal is reached only through the ordinary reading, past every hold before it (law: one-door)."""
    svc, seat, live, record = refusing
    from dataclasses import replace
    from quarterdeck import acts, door as doormod, turn_failure
    live['form'] = MENU + '  Esc to cancel\n' + UNREADABLE
    assert Door(seat).reading().reason == doormod.REFUSABLE, 'the same frame, unheld, would be refused'
    if hold == 'wall':
        monkeypatch.setattr(Door, 'wall', lambda self, screen: 'generated limit')
    elif hold == 'pending hold':
        monkeypatch.setattr(pending, 'held', lambda *a, **k: ('generated pending hold', 'time', None))
    elif hold == 'turn failure':
        monkeypatch.setattr(turn_failure, 'obstruction', lambda seat: 'generated turn failure')
    elif hold == 'copy mode':
        live['pane'] = replace(live['pane'], in_mode=True)
    elif hold == 'adapter obstruction':
        monkeypatch.setattr(Door, 'adapter_obstruction', lambda self, screen: 'generated adapter hold')
    elif hold == 'short pane':
        monkeypatch.setattr(Door, 'pane_diagnostic', lambda self, screen: ('input box needs a taller pane', 'generated'))
    elif hold == 'saved pane obstruction':
        monkeypatch.setattr(Door, 'pane_obstruction', lambda self: 'generated pane obstruction')
    elif hold == 'changed pane':
        live['pane'] = replace(live['pane'], pid=456)
    elif hold == 'changed launch':
        door = Door(seat)
        door.proof = type('Proof', (), {'same_launch': lambda self, seat: False})()
        door.captured_pane = live['pane']
        door.refuse_choices(door.screen())
        assert door.refusal_failed and live['pressed'] == [] and acts.last(seat) is None
        return
    elif hold == 'known screen':
        monkeypatch.setattr(Door, 'known', lambda self, screen: replace(screen, box='', unknown=None, working=False))
    send(svc, seat)
    assert ('Escape',) not in live['pressed'] and acts.last(seat) is None


def test_the_record_is_read_again_after_the_act_and_just_before_the_key(refusing, monkeypatch):
    svc, seat, live, record = refusing
    from quarterdeck import acts
    # Closed while the refusal is chosen; open once its act is written, by the time the key would go.
    monkeypatch.setattr(Door, 'turn_closed', lambda self: acts.last(seat) is None)
    send(svc, seat)
    assert live['pressed'] == [] and live['pasted'] == 0
    assert acts.last(seat)['outcome'] == 'not pressed'

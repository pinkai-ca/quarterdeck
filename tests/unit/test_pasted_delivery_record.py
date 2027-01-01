"""A delivered message that the seat's record shows, plain or as Claude Code 2.1.331's measured pasted content,
counts as delivered: at the door's look, and in what a set-aside tells its sender. Only the exact message counts:
its id and its full payload. Generated data alone: a synthetic message, and generated record rows in the measured
forms. No program runs, and no real seat or record is read.
"""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import acts, harness, input_receipt, pending, post
from quarterdeck.harness import admission_keys
from .test_claude_331_paste_receipt import pasted, wrapped
from .test_claude_draft_return import AT, record, row
from .test_set_aside_journal import setup, stuck  # noqa: F401 -- the set-aside act's own throwaway runtime

# A generated body with the two forms the measured delivery held: a tab between words, and a literal opening tag
# inside a line, which 2.1.331 records as four spaces and as an escaped tag.
BODY = ('Generated order for the record check.\n'
        'notes.md\t2030-01-01 generated row\n'
        'second.md\t2030-01-02 generated row\n'
        'The pane showed it wrapped in <pasted_content>. Confirm it once.\n')
SINCE = AT - timedelta(seconds=1)
SENT, OTHER = (format(n, '06x') for n in (0xA1B2C3, 0xD4E5F6))  # generated, never a runtime id


def generated_id(short):
    return '-'.join(('ord', '20300101', '0000', 'builder', short))


def recorded(payload):
    """The payload as the measured 2.1.331 record shows a paste of it, written out by hand."""
    return payload.replace('\t', '    ').replace('<pasted_content>', '<\\pasted_content>')


def plain(payload, second=2):
    return row('user', second, message=dict(role='user', content=payload))


def as_pasted(payload, second=2):
    return pasted(recorded(payload), second=second)


FORMS = {'plain': plain, 'pasted': as_pasted}


def message(store=None, body=BODY, to='worker'):
    if store is not None:
        return store.new('order', 'builder', to, body)
    return post.Message(generated_id(SENT), 'order', 'builder', to, AT, body)


def reader_seat(path):
    return SimpleNamespace(record=lambda: path, harness=harness.get('claude'))


# -- the door: its receipt and its one look ------------------------------------------------------------------------

@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('second', [False, True], ids=['first delivery', 'second delivery'])
def test_the_record_shows_the_delivery_in_either_form(tmp_path, form, second):
    sent = message()
    payload = post.typed([sent], second=(sent.id,) if second else ())
    path = record(tmp_path, FORMS[form](payload))
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) == 'delivered'
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) == 'delivered'


def test_the_generated_rows_are_the_measured_forms(tmp_path):
    payload = post.typed([message()])
    assert '\t' in payload and '<pasted_content>' in payload
    entry = as_pasted(payload)
    content = entry['message']['content']
    assert content == wrapped(recorded(payload)) and '\t' not in content
    assert '<\\pasted_content>' in content and content.startswith('\n\n<pasted_content id="')


def mismatches():
    sent = message()
    payload = post.typed([sent])
    other = post.Message(generated_id(OTHER), 'order', 'builder', 'worker', AT, BODY)
    return {
        'another message id': post.typed([other]),
        'a payload short of its end': payload[:-12],
        'a changed word': payload.replace('Confirm it once', 'Confirm it twice'),
    }


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('case', list(mismatches()))
def test_only_the_exact_id_and_full_payload_count(tmp_path, form, case):
    sent = message()
    path = record(tmp_path, FORMS[form](mismatches()[case]))
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) is None
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) is None


@pytest.mark.parametrize('pasted_text', [
    lambda payload: payload.replace('<pasted_content>', '<\\pasted_content>'),  # the tabs as typed
    lambda payload: payload.replace('\t', '    '),  # the tag unescaped
    lambda payload: recorded(payload).replace('<\\pasted_content>', '<\\/pasted_content>'),  # another escape
], ids=['tabs kept', 'tag unescaped', 'other escape'])
def test_a_pasted_row_counts_only_in_its_measured_form(tmp_path, pasted_text):
    sent = message()
    path = record(tmp_path, pasted(pasted_text(post.typed([sent]))))
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) is None
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) is None


@pytest.mark.parametrize('second', [False, True], ids=['first delivery', 'second delivery'])
def test_the_doors_admitted_receipt_reads_the_same_pasted_form(tmp_path, second):
    """The door's receipt under a selected admission (admission_keys.ReceiptReader) projects the same forms, on
    the rows the admission proved alone."""
    sent = message()
    payload = post.typed([sent], second=(sent.id,) if second else ())
    path = record(tmp_path, as_pasted(payload))
    claude = harness.get('claude')
    [item] = [i for i in claude.inputs(path) if i.at is not None and i.at >= SINCE]
    stamp = admission_keys._record_stamp(path.lstat())
    admitted = admission_keys.ReceiptReader(claude, frozenset({(item.text, item.at)}), stamp)
    assert input_receipt.confirmed(admitted, path, post.delivered_forms(sent), SINCE) == 'delivered'
    unproved = admission_keys.ReceiptReader(claude, frozenset(), stamp)
    other = post.Message(generated_id(OTHER), 'order', 'builder', 'worker', AT, BODY)
    assert input_receipt.confirmed(admitted, path, post.delivered_forms(other), SINCE) is None
    assert input_receipt.confirmed(unproved, path, post.delivered_forms(sent), SINCE) is None


@pytest.mark.parametrize('second', [False, True], ids=['first delivery', 'second delivery'])
def test_an_unwrapped_row_is_never_normalized(tmp_path, second):
    """The measured changes are read only inside the measured wrapper: a plain row that holds the pasted form's
    spaces and escape, with no wrapper around it, is not the message."""
    sent = message()
    payload = post.typed([sent], second=(sent.id,) if second else ())
    path = record(tmp_path, plain(recorded(payload)))
    assert recorded(payload) != payload
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) is None
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) is None


def test_a_row_before_the_attempt_is_no_receipt(tmp_path):
    sent = message()
    path = record(tmp_path, as_pasted(post.typed([sent]), second=-5))
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) is None


# -- the set-aside: what its sender is told --------------------------------------------------------------------------

def shown_in(svc, seat, proof, monkeypatch, tmp_path, entries):
    """Give the act's seat a generated Claude record holding ENTRIES, and point the journal at it."""
    folder = tmp_path / 'claude-record'
    folder.mkdir()
    path = record(folder, *entries)
    data = json.loads(proof.path.read_text())
    data['record'] = str(path)
    data['at'] = SINCE.isoformat()
    proof.path.write_text(json.dumps(data))
    monkeypatch.setattr(seat, 'harness', harness.get('claude'))
    monkeypatch.setattr(seat, 'record', lambda: path)
    return path


def told(svc, sent):
    [notice] = [m for m in svc.store.all() if m.kind == 'report' and m.sender == post.SHIP and m.re == sent.id]
    [mark] = [a for a in svc.attempts.for_message(sent.id) if (a.detail or '').startswith(acts.MARK_DETAIL)]
    return notice, mark


@pytest.mark.parametrize('form', FORMS)
def test_a_set_aside_whose_message_the_record_shows_tells_its_sender_delivered(setup, monkeypatch, tmp_path, form):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    shown_in(svc, seat, proof, monkeypatch, tmp_path, [FORMS[form](post.typed([sent]))])
    line = acts.set_aside(svc, seat, proof.path.name, 'watcher')
    acts.settle_set_asides(svc)
    notice, mark = told(svc, sent)
    assert f'Your order {sent.short} to worker was delivered: worker\'s record shows it.' in notice.body
    assert 'may not have reached' not in notice.body and 'abandoned' not in notice.body
    assert 'will not type it to worker again' in notice.body
    assert mark.result == 'delivered' and acts.SHOWN_DETAIL in mark.detail
    assert svc.attempts.latest()[sent.id] == 'delivered' and 'delivered' in post.HELD
    assert sent.id not in [m.id for m in svc.attempts.undelivered(svc.store, seat.name)], 'never typed again'
    assert f'marked delivered, its sender told once ({notice.id})' in line
    first = json.loads(acts.path(seat).read_text().splitlines()[0])
    assert first['result'] == 'delivered', 'decided and recorded before the move'


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('case', ['another message id', 'a payload short of its end', 'a changed word'])
def test_a_set_aside_whose_message_the_record_does_not_show_stays_abandoned(setup, monkeypatch, tmp_path, form, case):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    payload = post.typed([sent])
    other = '-'.join(('ord', OTHER))
    text = {'another message id': payload.replace(sent.short, other).replace(sent.id, other),
            'a payload short of its end': payload[:-12],
            'a changed word': payload.replace('a synthetic order', 'another synthetic order')}[case]
    assert text != payload
    shown_in(svc, seat, proof, monkeypatch, tmp_path, [FORMS[form](text)])
    line = acts.set_aside(svc, seat, proof.path.name, 'watcher')
    notice, mark = told(svc, sent)
    assert 'could not be settled' in notice.body and 'It may not have reached worker.' in notice.body
    assert mark.result == acts.MARK_RESULT and f'marked {acts.MARK_RESULT}' in line


def test_another_record_than_the_journals_shows_nothing(setup, monkeypatch, tmp_path):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    shown_in(svc, seat, proof, monkeypatch, tmp_path, [as_pasted(post.typed([sent]))])
    data = json.loads(proof.path.read_text())
    proof.path.write_text(json.dumps(dict(data, record=str(tmp_path / 'another-record'))))
    acts.set_aside(svc, seat, proof.path.name, 'watcher')
    notice, mark = told(svc, sent)
    assert mark.result == acts.MARK_RESULT and 'It may not have reached worker.' in notice.body


def test_an_unreadable_record_shows_nothing(setup, monkeypatch, tmp_path):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    path = shown_in(svc, seat, proof, monkeypatch, tmp_path, [as_pasted(post.typed([sent]))])
    path.chmod(0)
    try:
        acts.set_aside(svc, seat, proof.path.name, 'watcher')
    finally:
        path.chmod(0o600)
    notice, mark = told(svc, sent)
    assert mark.result == acts.MARK_RESULT


def test_a_later_act_on_the_same_message_keeps_the_first_result_and_notice(setup, monkeypatch, tmp_path):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    shown_in(svc, seat, proof, monkeypatch, tmp_path, [plain(post.typed([sent]))])
    raw = proof.path.read_bytes()
    acts.set_aside(svc, seat, proof.path.name, 'watcher')
    again = proof.path.parent / 'again.json'
    again.write_bytes(raw)
    line = acts.set_aside(svc, seat, again.name, 'watcher')
    for _ in range(2):
        acts.settle_set_asides(svc)
    notice, mark = told(svc, sent)
    assert f'marked delivered, its sender told once ({notice.id})' in line
    assert mark.result == 'delivered'


def test_an_act_written_before_the_result_was_recorded_still_reads_abandoned(setup):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    act = dict(act='0123456789ab', message=sent.id, notice=None)
    assert 'result' not in act
    acts._settle_aside(svc, seat, act)
    [mark] = [a for a in svc.attempts.for_message(sent.id) if (a.detail or '').startswith(acts.MARK_DETAIL)]
    assert mark.result == acts.MARK_RESULT


# -- two rows of one journal chain: the first delivery, then its retype under the second-delivery head ---------------

def chain(svc, seat, proof, monkeypatch, tmp_path, rows, first_at=0, since=5):
    """The stuck journal is the chain's retype: its message first attempted at FIRST_AT, this journal opened at SINCE
    (seconds after AT), and the seat's generated record holding ROWS."""
    path = shown_in(svc, seat, proof, monkeypatch, tmp_path, rows)
    data = json.loads(proof.path.read_text())
    data['at'] = (AT + timedelta(seconds=first_at)).isoformat()
    data['since'] = (AT + timedelta(seconds=since)).isoformat()
    proof.path.write_text(json.dumps(data))
    return path


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('rows', ['both', 'first only', 'second only'])
def test_either_row_of_the_chain_counts_from_its_first_attempt(setup, monkeypatch, tmp_path, form, rows):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    first = FORMS[form](post.typed([sent]), second=2)
    again = FORMS[form](post.typed([sent], second=(sent.id,)), second=7)
    entries = {'both': [first, again], 'first only': [first], 'second only': [again]}[rows]
    chain(svc, seat, proof, monkeypatch, tmp_path, entries)
    line = acts.set_aside(svc, seat, proof.path.name, 'watcher')
    notice, mark = told(svc, sent)
    assert mark.result == 'delivered' and 'was delivered' in notice.body, 'the earlier attempt of the chain counts'
    assert 'marked delivered' in line


@pytest.mark.parametrize('form', FORMS)
def test_a_row_before_the_chains_first_attempt_does_not_count(setup, monkeypatch, tmp_path, form):
    svc, seat, live = setup
    sent, proof = stuck(svc, seat)
    chain(svc, seat, proof, monkeypatch, tmp_path, [FORMS[form](post.typed([sent]), second=2)], first_at=3, since=5)
    acts.set_aside(svc, seat, proof.path.name, 'watcher')
    notice, mark = told(svc, sent)
    assert mark.result == acts.MARK_RESULT and 'It may not have reached worker.' in notice.body


def test_the_measured_chain_reads_each_row_in_its_own_form(tmp_path):
    """The two-row shape measured on 2.1.331: the first delivery wrapped as pasted content, then the retype wrapped
    the same way under the second-delivery head. Each row is the receipt of its own form and of no other."""
    sent = message()
    first, again = post.typed([sent]), post.typed([sent], second=(sent.id,))
    path = record(tmp_path, as_pasted(first, second=2), as_pasted(again, second=7))
    claude = harness.get('claude')
    for start, expected in ((1, 'delivered'), (5, 'delivered'), (8, None)):
        since = AT + timedelta(seconds=start)
        assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), since) == expected
    (tmp_path / 'first').mkdir()
    (tmp_path / 'again').mkdir()
    early = record(tmp_path / 'first', as_pasted(first, second=2))
    late = record(tmp_path / 'again', as_pasted(again, second=7))
    assert input_receipt.confirmed(claude, early, (again,), SINCE) is None, 'a first delivery is not the retype'
    assert input_receipt.confirmed(claude, late, (first,), SINCE) is None, 'the retype is not a first delivery'
    assert input_receipt.confirmed(claude, early, (first,), SINCE) == 'delivered'
    assert input_receipt.confirmed(claude, late, (again,), SINCE) == 'delivered'


# -- the unquoted three-dot literal: the initial receipt and the door's one more look -----------------------------
# A generated body holding the third measured opening form: a literal opening tag with the unquoted three-dot id,
# its closing tag as typed. 2.1.331 records the opening one escaped with a backslash after '<', and nothing else.
DOTTED = ('Generated question for the record check.\n'
          "In the record the input appears wrapped as '<pasted_content id=...>' ... '</pasted_content id=...>'.\n"
          'Confirm it once.\n')


def recorded_dotted(payload):
    return payload.replace('<pasted_content id=...>', '<\\pasted_content id=...>')


def journal_data(path):
    """The delivery journal's fields the one more look reads, as the door wrote them before it typed."""
    info = path.stat()
    return dict(since=SINCE.isoformat(), record=str(path),
                record_window=dict(device=info.st_dev, inode=info.st_ino, size=info.st_size))


@pytest.mark.parametrize('second', [False, True], ids=['first delivery', 'second delivery'])
def test_the_dotted_literal_confirms_on_the_receipt_and_on_the_one_more_look(tmp_path, second):
    sent = message(body=DOTTED)
    payload = post.typed([sent], second=(sent.id,) if second else ())
    path = record(tmp_path, pasted(recorded_dotted(payload)))
    assert recorded_dotted(payload) != payload
    assert input_receipt.confirmed('claude', path, post.delivered_forms(sent), SINCE) == 'delivered'
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) == 'delivered'
    # The one more look reads the record first and confirms on that receipt: it types nothing, and no absence check
    # (the append-only argument no Claude reader makes) is reached.
    assert pending._record_look(reader_seat(path), sent, journal_data(path)) == ('delivered', None, False)


@pytest.mark.parametrize('change', [
    lambda text: text.replace('Confirm it once.', 'Confirm it twice.'),  # a payload byte
    lambda text: text.replace('</pasted_content id=...>', '<\\/pasted_content id=...>'),  # the closing tag escaped
], ids=['payload byte', 'closing escaped'])
def test_any_other_difference_beside_the_dotted_literal_refuses_both(tmp_path, change):
    sent = message(body=DOTTED)
    text = change(recorded_dotted(post.typed([sent])))
    path = record(tmp_path, pasted(text))
    assert pending._in_record(reader_seat(path), sent, SINCE.isoformat()) is None
    seen, reason, _ = pending._record_look(reader_seat(path), sent, journal_data(path))
    assert seen != 'delivered' and reason is not None


def test_the_admitted_receipt_reads_the_dotted_literal_alike(tmp_path):
    sent = message(body=DOTTED)
    path = record(tmp_path, pasted(recorded_dotted(post.typed([sent]))))
    claude = harness.get('claude')
    [item] = [i for i in claude.inputs(path) if i.at is not None and i.at >= SINCE]
    admitted = admission_keys.ReceiptReader(claude, frozenset({(item.text, item.at)}),
                                            admission_keys._record_stamp(path.lstat()))
    assert input_receipt.confirmed(admitted, path, post.delivered_forms(sent), SINCE) == 'delivered'

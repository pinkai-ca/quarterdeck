"""Read a press by request id after the client has gone, without reading the seat.

Only the service writes these small receipts, under its existing request claim.
An id names one decision. The per-seat index names the most recent dispatch
that left a receipt, including an unfinished attempt. Neither is a work queue.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re

from . import durable, request_answers
from .ship import ShipError, valid_name


REQUEST = re.compile(r'[0-9a-f]{32}(?:-[0-9]{1,20})?')
REFUSALS = {
    'cancelled': 'cancelled before dispatch',
    'authority': 'caller or target not authorized',
    'invalid': 'a single choice was required',
    'launch': 'intended launch changed or could not be verified',
    'down': 'seat or screen unavailable',
    'wait': 'provider wait',
    'missing': 'no visible matching choice',
    'multiple': 'choice visible more than once',
    'position': 'choice position unavailable',
    'box': 'input box occupied',
    'desk': 'outside the permitted desk prompt',
    'guard': 'screen or choice refused by the guard',
    'option': 'choice outside permitted Systems choices',
    'method': 'no usable key or mouse',
    'changed': 'screen changed during inspection',
    'record': 'unable to record the act',
}
REASONS = {**REFUSALS, 'sent': 'input sent, application effect unverified',
           'attempt': 'send unproved, no completion recorded', 'transport': 'send unproved, transport error',
           'unknown': 'no verified completion for this request', 'restart': 'service restarted without an answer'}


def binding(seat) -> dict | None:
    """Pin only evidence already available. Never discover or publish a join for a press."""
    from . import request_queue
    launch = request_queue.launch_binding(seat)
    if launch is None:
        return None
    try:
        record = seat.lookup_record()
    except (OSError, ShipError):
        record = None
    return dict(launch, seat=seat.name, reader=seat.harness.name,
                record=hashlib.sha256(bytes(record)).hexdigest() if record is not None else None)


def matches(target, seat, pane) -> bool:
    current = binding(seat)
    if not isinstance(target, dict) or not current or pane is None:
        return False
    if target.get('record') is None:
        # A first join after filing is allowed. Keep that evidence for the remaining checks.
        target['record'] = current['record']
    return (current == target and (pane.id, pane.pid) == (target['pane'], target['pid'])
            and not getattr(pane, 'dead', False))


def _latest(folder, seat):
    if not isinstance(seat, str) or not valid_name(seat):
        raise ShipError('a seat name is required for the latest press')
    return folder / f'latest-{seat}'


class Receipt:
    def __init__(self, path, seat):
        self.request = path.stem
        if not REQUEST.fullmatch(self.request):
            raise ShipError('invalid press request id')
        self.seat = seat
        self.path = path.parent.parent / 'press-outcomes' / self.request
        self.index = _latest(self.path.parent, seat)
        self.started = False
        self.sent = False

    def save(self, code):
        row = dict(request=self.request, seat=self.seat, code=code,
                   at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            durable.replace_file(self.path, json.dumps(row) + '\n')
            if not self.started:
                durable.replace_file(self.index, self.request + '\n')
        except OSError:
            return False
        return True

    def begin(self):
        self.started = self.save('attempt')
        return self.started

    def finish(self, code):
        self.sent = code == 'sent'
        return self.save(code)


def dispatch(service, data, refusal):
    """Keep selection holds before an attempt. No exception after intent can requeue a press."""
    from . import acts, request_queue
    from .seat import SelectionError, TransitionBusy

    receipt = Receipt(service.request_path, data['seat'])
    prior = request_answers.read(receipt.path)
    if prior is not None:
        if prior.problem:
            return 'press history unavailable. Nothing sent by this dispatch. Do not repeat'
        return f'press request {receipt.request} already recorded, no repeat. Check qd watch --press {receipt.request}'
    if refusal is not None:
        receipt.save('authority')
        return refusal
    try:
        seat = service.seat(data['seat'])
        target = data.get('target_launch')
        return acts.press(service, seat, str(data['choice']), data.get('caller'), receipt=receipt,
                          target=target.copy() if isinstance(target, dict) else None)
    except ShipError as error:
        if not receipt.started:
            if not isinstance(error, (SelectionError, TransitionBusy, request_queue.RequestHold)):
                receipt.save('down')
            raise
        return ('press sent, observation incomplete' if receipt.sent else
                'press outcome unknown, completion missing. Do not repeat')


def _result(request, seat, code, at=None):
    outcome = 'refused' if code in REFUSALS else 'acted' if code == 'sent' else 'unknown'
    return dict(request=request, seat=seat, at=at, outcome=outcome, reason=REASONS[code])


# The old answer can include a choice or a notice. Recognize complete press
# responses only. Never render any substring of the answer as the reason.
_QUOTED = r"""(?:'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")"""
_MISSING = re.compile(r"refused: no visible choice on ([\w-]+)'s screen is named " + _QUOTED + r"; nothing is pressed")
_OPTION = re.compile(r"refused: the choice " + _QUOTED + r" is not one a systems seat presses: a decline .*"
                     r"any other answer is the desk's; nothing is pressed; the captain (?:was told already|is told) \([\w, -]+\)")
_SENT = re.compile(r"([\w-]+): pressed " + _QUOTED + r" by (?:key \S+|click at \d+,\d+) · the choice (?:is gone "
                   r"from the screen|still shows).* · recorded in [^\n]+")


def _retained(runtime, request, seat):
    from . import request_queue
    answer = request_answers.read(runtime / 'requests' / f'{request}.done')
    if answer and answer.text:
        cancelled = re.fullmatch(rf"([\w-]+): press request {request} cancelled; never applied by this request", answer.text)
        if cancelled and (seat is None or seat == cancelled[1]):
            return _result(request, cancelled[1], 'cancelled')
        for pattern, code in ((_MISSING, 'missing'), (_SENT, 'sent')):
            match = pattern.fullmatch(answer.text)
            if match and (seat is None or seat == match[1]):
                return _result(request, match[1], code)
        if seat is None:  # these answers name no target
            if _OPTION.fullmatch(answer.text):
                return _result(request, None, 'option')
            if answer.text == request_queue.RESTART_SETTLEMENT:
                return _result(request, None, 'restart')
    return _result(request, None, 'unknown')


def lookup(runtime, seat, request='latest'):
    folder = runtime / 'press-outcomes'
    if request == 'latest':
        index = request_answers.read(_latest(folder, seat))
        if not index or not index.text or not REQUEST.fullmatch(index.text):
            return None
        request = index.text
    if not isinstance(request, str) or not REQUEST.fullmatch(request):
        raise ShipError('expected a press request id or latest')
    saved = request_answers.read(folder / request)
    if saved is None:
        return _retained(runtime, request, seat)
    try:
        row = json.loads(saved.text)
        if (isinstance(row, dict) and row.keys() == {'request', 'seat', 'at', 'code'}
                and row['request'] == request and isinstance(row['seat'], str) and valid_name(row['seat'])
                and (seat is None or seat == row['seat']) and row['code'] in (*REFUSALS, 'attempt', 'sent', 'transport')
                and isinstance(row['at'], str) and row['at'].endswith('+00:00')
                and datetime.fromisoformat(row['at']).isoformat(timespec='seconds') == row['at']):
            if row['code'] == 'attempt':
                # A failure replacing intent may still have left the normal complete answer.
                retained = _retained(runtime, request, row['seat'])
                if retained['outcome'] == 'acted':
                    return retained
            return _result(request, row['seat'], row['code'], row['at'])
    except (ValueError, TypeError, RecursionError):
        pass
    return _result(request, None, 'unknown')


def describe(result):
    if result is None:
        return 'no press receipt available'
    target = result['seat'] or 'target unverified'
    when = f" at {result['at']}" if result['at'] else ''
    warning = '. Do not repeat an uncertain press' if result['outcome'] == 'unknown' else ''
    return f"press {result['request']} for {target}{when} · {result['outcome']} · {result['reason']}{warning}"

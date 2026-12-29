"""Private final frame and structural observations from a fixed qualification's disposable process."""

import unicodedata

from ..door import Door
from ..release_qualification import StartupOversized

_PROBES = {
    'launch': ('seat-startup', 'launch-unproved'),
    'door': ('composer-wait', 'composer-not-ready'),
    'answer': ('composer-wait', 'account-answer-unproved'),
    'paste': ('delivery', 'delivery-unconfirmed'),
    'report': ('task-completion', 'report-unconfirmed'),
    'file': ('task-completion', 'proof-file-unconfirmed'),
    'record': ('first-joined-record', 'record-unjoined-or-unfinished'),
}
_BOX_BOUND = 64 * 1024
_PROBE_BOUND = 16


# Preserve complete UI labels and drawing only. Never infer where a private
# value ends, even if it wraps or looks like ordinary prose.
_LABELS = frozenset({
    'OpenAI Codex', 'Welcome to Codex', 'Sign in with ChatGPT', 'Sign in with a device code',
    'Use your own API key', 'Press Enter to continue', 'Enter to confirm', 'Esc to cancel',
    'Continue', 'Cancel', 'Try again', 'Please wait', 'Connecting…', '? for shortcuts',
    '← for agents · ? for shortcuts',
})
_DRAWING = frozenset(' ─│╭╮╰╯┌┐└┘├┤┬┴┼═║›»•')
_MAX_BYTES = 32 * 1024


def _redacted(door, screen):
    """Only the last successful, complete pane read. Unknown geometry withholds it whole."""
    text, pane = screen.text, door.captured_pane
    if (type(text) is not str or not text or len(text) > _MAX_BYTES or len(text.encode()) > _MAX_BYTES
            or text != door.captured_text or pane.dead is not False or pane.in_mode is not False
            or type(pane.width) is not int or type(pane.height) is not int
            or not 1 <= pane.width <= 512 or not 1 <= pane.height <= 128):
        return None
    rows = text.removesuffix('\n').split('\n')
    if len(rows) != pane.height:
        return None
    rendered = []
    for row in rows:
        cells = []
        for char in row:
            if char in _DRAWING:
                cells.append(char)
            elif '!' <= char <= '~' or char in '←·…':
                cells.append('*')
            elif ('\u4e00' <= char <= '\u9fff' and unicodedata.category(char) == 'Lo'
                  and unicodedata.east_asian_width(char) in ('W', 'F')):
                cells.append('**')
            else:
                # Combining, control, ambiguous and unknown glyphs have no proved width.
                return None
        masked = ''.join(cells)
        if len(masked) > pane.width:
            return None
        rendered.append(row if row.strip(' ') in _LABELS else masked)
    return '\n'.join(rendered) + ('\n' if text.endswith('\n') else '')


def _screen(seat, capture=None):
    if seat is None:
        return None
    try:
        door = Door(seat)
        screen = door.screen()
    except Exception:
        return None  # a failed read grants neither a ready composer nor a prompt classification
    if screen is None:
        return None
    size = len(screen.box) if screen.box is not None else None
    if screen.interruption is not None:
        prompt = 'account-question' if screen.interruption.click is not None else 'recognized-interruption'
    elif screen.starting:
        prompt = 'startup'
    elif screen.fresh:
        prompt = 'post-question'
    elif screen.unknown:
        prompt = 'unknown'
    elif screen.box is not None:
        prompt = 'composer'
    else:
        prompt = 'unclassified'
        if capture is not None:
            try:
                capture(_redacted(door, screen))
            except Exception:
                capture(None)
    return dict(footer_match={'model', 'effort'} <= screen.shows.keys(),
                box_present=size is not None, box_length=min(size, _BOX_BOUND) if size is not None else None,
                box_length_capped=size is not None and size > _BOX_BOUND,
                activity='working' if screen.working is True else 'idle' if screen.working is False else 'unknown',
                prompt_class=prompt)


class Observation:
    """Keep a private projection separate from the structural report."""

    def __init__(self, seat=None):
        self.seat = seat
        self.private_screen = None
        self.phase = 'seat-startup'
        self.reason = 'seat-startup-unproved'
        self.checks = ()
        self.details = {}

    def detail(self, case, fields):
        """A fixed case's own sub-conditions (codex_cases._detail): labels, booleans and bounded counts only."""
        self.details[case] = fields

    def observe(self, phase, checks):
        self.phase = phase
        self.reason = {
            'seat-startup': 'seat-startup-unproved',
            'composer-wait': 'composer-not-ready',
            'delivery': 'delivery-unconfirmed',
            'task-completion': 'task-unconfirmed',
            'first-joined-record': 'record-unjoined-or-unfinished',
            'turn-end-wait': 'turn-end-unconfirmed',
        }[phase]
        self.checks = checks

    def rejected_probe(self):
        for probe in self.checks:
            known = _PROBES.get(getattr(probe, 'reason', None))
            if known is not None and probe.passed is not True:
                if probe.reason == 'record' and self.phase == 'turn-end-wait':
                    return  # this record verdict summarizes the later wait
                self.phase, self.reason = known
                return

    def __call__(self, case, error):
        return self.failure(case, error, self.seat())

    def _capture(self, text):
        self.private_screen = dict(withheld=True) if text is None else dict(text=text)

    def failure(self, case, error, seat):
        self.private_screen = None
        capture = (self._capture if case == 'launch' and self.phase == 'composer-wait'
                   and self.reason == 'composer-not-ready' and not isinstance(error, StartupOversized) else None)
        kind = type(error).__name__
        return dict(format=1, case=case, phase=self.phase,
                    reason='baseline-record-oversized' if isinstance(error, StartupOversized) else self.reason,
                    exception=kind if len(kind) <= 64 and kind.isidentifier() else 'Unknown',
                    probes=[dict(name=probe.reason, passed=probe.passed is True) for probe in self.checks
                            if getattr(probe, 'reason', None) in _PROBES][:_PROBE_BOUND],
                    screen=_screen(seat, capture), **({'detail': self.details[case]} if case in self.details else {}))

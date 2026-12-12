"""Safe structural observations from a fixed qualification's disposable process."""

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


def _screen(seat):
    if seat is None:
        return None
    try:
        screen = Door(seat).screen()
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
    return dict(footer_match={'model', 'effort'} <= screen.shows.keys(),
                box_present=size is not None, box_length=min(size, _BOX_BOUND) if size is not None else None,
                box_length_capped=size is not None and size > _BOX_BOUND,
                activity='working' if screen.working is True else 'idle' if screen.working is False else 'unknown',
                prompt_class=prompt)


class Observation:
    """Project the probe before its seat is retired. Retain no details from the probe or screen."""

    def __init__(self):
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

    def failure(self, case, error, seat):
        kind = type(error).__name__
        return dict(format=1, case=case, phase=self.phase,
                    reason='baseline-record-oversized' if isinstance(error, StartupOversized) else self.reason,
                    exception=kind if len(kind) <= 64 and kind.isidentifier() else 'Unknown',
                    probes=[dict(name=probe.reason, passed=probe.passed is True) for probe in self.checks
                            if getattr(probe, 'reason', None) in _PROBES][:_PROBE_BOUND],
                    screen=_screen(seat), **({'detail': self.details[case]} if case in self.details else {}))

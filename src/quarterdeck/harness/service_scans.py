"""Background record readers for the lifetime of the service loop."""


def background_scans(defer):
    """Let readers defer a pass while a record is being verified."""
    from . import codex
    return codex.background_scans(defer)

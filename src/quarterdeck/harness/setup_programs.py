"""The ordered roster for guided setup and labels from the registered adapters."""

from . import get


STANDARD_PROGRAMS = ("claude", "codex", "grok", "antigravity", "opencode", "pi")


def label(name: str) -> str:
    adapter = get(name)
    return f"{adapter.display_name or name.capitalize()} ({name})"

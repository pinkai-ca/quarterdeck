"""Model names measured per program release, for operational comparisons only: status and model mismatch.

No record reader imports this module. A program-neutral caller asks ``identity`` and, on None, falls back to the
adapter's own ``model_identity``. A program, a release or a name that has no row here returns None. A newly measured
pair goes only into this module, never into a caller.

Provenance of the Antigravity 1.5.18 row: a seat launched with the declared `--model` ID `gemini-4-carbon-high`
had its turn recorded by the program under the display name `Gemini 4 Carbon (High)`; the service wrote that
canonical pair to its model-mismatch journal on 2026-11-28; and `agy models` on the same release corroborates the pair.
On 2026-12-05, Antigravity 1.5.24 reported the same recorded name for that launch ID, with just the family
`Gemini 4 Carbon` in its footer. The family alone is compatible with the declared model for mismatch checks.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .types import Screen


@dataclass(frozen=True)
class Model:
    cli_id: str
    label: str
    family: str
    tier: str
    tierless_footer: bool = False


CATALOGUES: dict[str, dict[str, tuple[Model, ...]]] = {
    'antigravity': {
        '1.5.18': (
            Model('gemini-4-carbon-high', 'Gemini 4 Carbon (High)', 'Gemini 4 Carbon', 'high'),
        ),
        '1.5.24': (
            Model('gemini-4-carbon-high', 'Gemini 4 Carbon (High)', 'Gemini 4 Carbon', 'high', tierless_footer=True),
        ),
    },
}

# Programs whose footer shows a family and its tier as two separate fields, both from the same footer.
SPLIT_FOOTER = frozenset({'antigravity'})

# Antigravity's last line below the composer rule, with optional empty rows between.
TIERLESS_FOOTERS = {'antigravity': re.compile(r'(?m)^─{20,}[ \t]*\n(?:[ \t]*\n)*(?P<footer>[^\n]+)\Z')}


def identity(program: str | None, value: str | None, *, version: str | None,
             screen_effort: str | None = None) -> str | None:
    """The measured label for an exact ID, an exact label, or an exact footer family and tier; else None."""
    for model in CATALOGUES.get(program, {}).get(version, ()):
        if value in (model.cli_id, model.label) or (value, screen_effort) == (model.family, model.tier):
            return model.label
    return None


def tierless_label(program: str | None, family: str | None, *, version: str | None) -> str | None:
    """The catalogue label compatible with this measured footer family, for operational comparisons only."""
    for model in CATALOGUES.get(program, {}).get(version, ()):
        if model.tierless_footer and family == model.family:
            return model.label
    return None


def screen_model(program: str | None, screen: Screen, *, version: str | None) -> str | None:
    """Use the adapter's reading, with a release-scoped footer fallback for operational comparison."""
    if shown := screen.shows.get('model'):
        return shown
    pattern = TIERLESS_FOOTERS.get(program)
    models = CATALOGUES.get(program, {}).get(version, ())
    if pattern is None or not models or screen.box is None:
        return None
    if match := pattern.search(screen.text.rstrip()):
        footer = match['footer']
        for model in models:
            if model.tierless_footer and (footer.strip() == model.family or footer.endswith(f'  {model.family}')):
                return model.family
    return None


def journal_key(key: list | None, version: str | None) -> list | None:
    """A saved mismatch key [program, declared, running], its names read through the same rows as a current reading.

    The stored spelling stays as it is for its immutable reports; only the comparison uses this form.
    """
    if not key or key[0] not in CATALOGUES:
        return key
    return [key[0], *(identity(key[0], value, version=version) or value for value in key[1:])]

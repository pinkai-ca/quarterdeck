"""Model names measured per program release, for operational comparisons only: status and model mismatch.

No record reader imports this module. A program-neutral caller asks ``identity`` and, on None, falls back to the
adapter's own ``model_identity``. A program, a release or a name that has no row here returns None. A newly measured
pair goes only into this module, never into a caller.

Provenance of the Antigravity 1.5.18 row: a seat launched with the declared `--model` ID `gemini-4-carbon-high`
had its turn recorded by the program under the display name `Gemini 4 Carbon (High)`; the service wrote that
canonical pair to its model-mismatch journal on 2026-11-28; and `agy models` on the same release corroborates the pair.
"""

from __future__ import annotations

# Each row has the exact CLI ID and label, followed by the family and tier as separate fields in the program's
# already-measured footer format, by program and exact release.
CATALOGUES: dict[str, dict[str, tuple[tuple[str, str, str, str], ...]]] = {
    'antigravity': {
        '1.5.18': (
            ('gemini-4-carbon-high', 'Gemini 4 Carbon (High)', 'Gemini 4 Carbon', 'high'),
        ),
    },
}

# Programs whose footer shows a family and its tier as two separate fields, both from the same footer.
SPLIT_FOOTER = frozenset({'antigravity'})


def identity(program: str | None, value: str | None, *, version: str | None,
             screen_effort: str | None = None) -> str | None:
    """The measured label for an exact ID, an exact label, or an exact footer family and tier; else None."""
    for model_id, label, family, tier in CATALOGUES.get(program, {}).get(version, ()):
        if value in (model_id, label) or (screen_effort is not None and (value, screen_effort) == (family, tier)):
            return label
    return None


def journal_key(key: list | None, version: str | None) -> list | None:
    """A saved mismatch key [program, declared, running], its names read through the same rows as a current reading.

    The stored spelling stays as it is for its immutable reports; only the comparison uses this form.
    """
    if not key or key[0] not in CATALOGUES:
        return key
    return [key[0], *(identity(key[0], value, version=version) or value for value in key[1:])]


def footer_effort(program: str | None, recorded_model: str | None, shows: dict) -> str | None:
    """The tier shown beside the model in the same footer, when the model itself was read from that footer."""
    if program not in SPLIT_FOOTER or recorded_model or not shows.get('model'):
        return None
    return shows.get('effort') or None

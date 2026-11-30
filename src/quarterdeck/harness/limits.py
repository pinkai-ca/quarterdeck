"""Measured usage windows and source-identified quota events, with explicit unknowns."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Window:
    name: str
    used: float | None
    resets_at: datetime | None
    blocks: bool = True
    group: str | None = None
    bucket: str | None = None
    bucket_name: str | None = None
    error: str | None = None
    warning: bool = False  # The provider marks this window near or at its limit: shown, never a wall.
    uncertainty: str | None = None  # A complete measurement with unresolved scope/period evidence.
    replaces: tuple[tuple[str, float], ...] = ()  # Prior name and proved maximum reset distance (seconds).


@dataclass(frozen=True)
class Usage:
    windows: tuple[Window, ...]
    read_at: datetime
    error: str | None = None
    retry_after: float | None = None  # seconds a refusal asked to wait; held in memory, never stored
    called: bool = True  # False when the reader made no provider call (a record reader, no credential or token)
    diagnostics: tuple[str, ...] = ()  # Safe schema observations with adapter-specific scalar allowlists.
    # Windows the provider itself reported absent (an explicit null) in a complete snapshot that carried every other
    # window it names: provider-reported absence, never an unknown. Empty wherever absence is not proved.
    absent: tuple[str, ...] = ()


@dataclass(frozen=True)
class Wall:
    key: str
    at: datetime | None
    resets_at: datetime | None
    reason: str = "individual quota reached"
    error_id: str | None = None
    signature: str = ""
    harness: str | None = None
    model: str | None = None
    group: str | None = None  # The model group the refused limit applies to; None applies to every model.
    all_models: bool = False  # Only an explicit provider statement can establish this.

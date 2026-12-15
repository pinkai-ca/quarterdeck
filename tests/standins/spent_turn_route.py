"""A wholly synthetic throwaway for proof (2) of the spent-turn move: one person's seat on two Claude pools, both
signed in with generated files and both running the stand-in program (claude_spent_turn.py), on a private tmux
server, inside private roots. Test-only: built from the very functions the daily live check's throwaway uses
(daily_live.invoke), in its order, with a generated origin in place of the live ship.

Nothing of the operator's home, sign-ins, ledger or ships is read, linked or written. The origin is generated in a
folder of its own beside the scratch; the scratch's fence stages each pool from it, so every approved link names a
generated file. Una's driver enters route() once and drives the copy's own Service.deliveries() and failover().
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import time

from quarterdeck import daily_live, durable, pool_fence, ship as shipmod, version_reading
from quarterdeck.tmux import Tmux

PROGRAM = Path(__file__).with_name("claude_spent_turn.py")
VERSION = "2.1.331"
POOLS = ("spent", "destination")
SEAT = "desk"
STATE = "claude-standin.json"  # claude_spent_turn.STATE
SYNTHETIC_TOKEN = "synthetic-not-a-credential"
LIFE = 30 * 60


def credential(expires: float) -> str:
    """A generated sign-in: no token, account or organisation of anyone's, and a far expiry, so nothing renews it."""
    return json.dumps({"claudeAiOauth": {"accessToken": SYNTHETIC_TOKEN + "-access",
                                         "refreshToken": SYNTHETIC_TOKEN + "-refresh",
                                         "expiresAt": int(expires * 1000), "scopes": ["user:inference"],
                                         "subscriptionType": "max"}})


def declaration(name: str, signins: Path, workspace: Path, digest: str, *, model: str, effort: str) -> str:
    text = ""
    for table, values in (
        ("ship", {"name": name, "code": "checkout", "workspace": str(workspace), "operator": "operator"}),
        ("sessions.office", {"title": "Office", "human": True}),
        *((f"pools.{pool}", {"provider": "anthropic", "config_dir": str(signins / pool)}) for pool in POOLS),
        (f"seats.{SEAT}", {"session": "office", "role": "desk", "persona": "Stand-in", "harness": "claude",
                           "pool": list(POOLS), "model": model, "effort": effort, "remote_control": False}),
        ("programs.claude", {"path": f"runtime/programs/claude-{VERSION}", "sha256": digest}),
    ):
        for key, value in values.items():
            text = shipmod.edit(text, table, key, value)
    return text


def generated_origin(base: Path, *, model: str, effort: str) -> Path:
    """The origin: a generated ship whose pools' sign-in folders hold only generated files."""
    signins = base / "signins"
    for pool in POOLS:
        folder = signins / pool
        folder.mkdir(mode=0o700, parents=True)
        durable.replace_file(folder / ".credentials.json", credential(time.time() + 365 * 86400))
    origin = base / "standin"
    programs = origin / "runtime" / "programs"
    programs.mkdir(mode=0o700, parents=True)
    pinned = programs / f"claude-{VERSION}"
    shutil.copyfile(PROGRAM, pinned)
    pinned.chmod(0o500)
    digest = hashlib.sha256(pinned.read_bytes()).hexdigest()
    workspace = base / "workspace"
    workspace.mkdir(mode=0o700)
    (origin / "ship.toml").write_text(declaration("standin", signins, workspace, digest, model=model, effort=effort))
    return origin


WINDOWS = ("five_hour", "seven_day")  # claude_spent_turn.WINDOWS


def write_state(root: Path, copied: shipmod.Ship, window: str) -> Path:
    """claude-standin.json: exactly root, spent, destination and window, root being QD_PRIVATE_ROOT."""
    state = {"root": str(root), "window": window,
             **{pool: str(copied.pool(pool).config_dir) for pool in POOLS}}
    path = root / STATE
    durable.replace_file(path, json.dumps(state, sort_keys=True) + "\n")
    path.chmod(0o600)
    return path


@dataclass
class Route:
    ship: shipmod.Ship
    tmux: Tmux
    env: dict[str, str]
    roots: dict[str, str]
    root: Path
    origin: Path
    home: dict[str, str] = field(default_factory=dict)
    retained: str | None = None

    def staged(self, pool: str) -> Path:
        """The scratch's staged folder for POOL, the one the seat home's sign-in link names."""
        return self.ship.pool(pool).config_dir

    def state_file(self) -> Path:
        return self.root / STATE


@contextmanager
def route(*, model: str = "claude-haiku-5-5", effort: str = "low", window: str = "five_hour", life: int = LIFE,
          where: Path | None = None):
    """Build the throwaway, yield it, and always tear it down; the teardown's retained words are on Route.retained,
    never raised. A private home judged 'not private' refuses before anything runs in it. The stand-in's state file
    is written here, once, as soon as the pools are staged: before any program pin, version probe or start."""
    if window not in WINDOWS:
        raise ValueError("a refused window is five_hour or seven_day")
    base = Path(tempfile.mkdtemp(prefix="qd-standin-origin-", dir=where))
    parent = Path(tempfile.mkdtemp(prefix="qd-standin-", dir=where))
    tmux = owned = folder = roots = None
    built = None
    try:
        origin_folder = generated_origin(base, model=model, effort=effort)
        origin = shipmod.load(origin_folder)
        owned = parent
        folder = parent / origin_folder.name
        shutil.copytree(origin_folder, folder, symlinks=True,
                        ignore=shutil.ignore_patterns("runtime", ".git", "__pycache__"))
        workspace = parent / "workspace"
        workspace.mkdir(mode=0o700)  # beside the copied ship, as daily_live.invoke places it
        text = shipmod.edit((folder / "ship.toml").read_text(), "ship", "workspace", str(workspace))
        durable.replace_file(folder / "ship.toml", shipmod.edit(text, f"seats.{SEAT}", "cwd", str(workspace)))
        pool_fence.mark(parent, life=life)
        pool_fence.stage_copy(parent, folder, origin_folder, socket=None)  # before anything of it starts
        copied = shipmod.load(folder)
        write_state(parent, copied, window)  # the stand-in's gate needs it from its very first --version
        shipmod.fence(copied)
        shipmod.stage_program_pin(origin, copied, "claude")
        copied = shipmod.load(folder)
        roots = daily_live.private_roots(parent)
        environment = daily_live.private_environment(parent, roots)
        tmux = daily_live.open_private(parent, environment)
        pool_fence.bind_socket(parent, folder, tmux.socket)
        from quarterdeck import disposable_lease
        disposable_lease.admit(copied, "spent-turn stand-in")  # its lifetime timer runs before its server does
        daily_live.start_private(tmux)
        disposable_lease.pin_server(copied, tmux)  # the timer ends this exact server and no other
        env = daily_live._child_env(folder, tmux.socket, environment)
        built = Route(copied, tmux, env, roots, parent, origin_folder)
        built.home["server"] = daily_live.server_verdict(tmux, roots, parent)
        if built.home["server"] == "not private":
            raise shipmod.ShipError("its private home was not in place; nothing was run")
        with version_reading.private_roots(roots, str(parent)):
            yield built
    finally:
        if built is not None:
            try:
                built.home.setdefault("server", daily_live.NOT_OBSERVED)
                built.home["probes"] = daily_live.recorded_verdicts(parent, "probe")
                built.home["launch"] = daily_live.recorded_verdicts(parent, "launch")
            except Exception:
                built.home = {stage: daily_live.NOT_OBSERVED for stage in ("server", "probes", "launch")}
        try:
            retained = daily_live._release(tmux, owned)
        except OSError as error:
            retained = f"throwaway retained at {parent}: {error}"
        if owned is None:
            shutil.rmtree(parent, ignore_errors=True)  # nothing of it was marked or started
        shutil.rmtree(base, ignore_errors=True)  # generated files only; nothing in it links anywhere
        if built is not None:
            built.retained = retained

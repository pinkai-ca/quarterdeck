"""Read-only setup discovery and the single renderer for a proposed ship."""
from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import harness, keyfile, providers, standing
from .harness import setup_programs
from .harness.capabilities import SuggestedValue, new_effort, setup_effort_waits_for_model
from .ship import Ship, ShipError, loopback_endpoint
from .setup_answers import MISSING, ROLES, put

ROLE_LABELS = {"desk": "Desk", "captain": "Captain", "engineering": "Engineer"}


@dataclass
class Proposal:
    ship: Ship
    text: str
    orders: str
    edits: list
    existing: Ship | None
    mode: str
    office: Ship | None = None
    office_text: str | None = None


def suggested(control) -> tuple[str, str | None]:
    return (control.mode, control.value) if control is not None else ("program-default", None)


def display_control(seat, field: str) -> str:
    from .harness.capabilities import default_label
    if getattr(seat, field + "_mode", None) == "program-default":
        return default_label(unchecked=False)
    return getattr(seat, field) or "unknown"


def compatible_legacy(conversation, role: str, program: str) -> None:
    """Old keys remain harness/program choices; conflicting additive answers refuse by name."""
    legacy_key = {"engineering": "engineer"}.get(role, role)
    legacy = conversation.supplied(legacy_key)
    key = f"seats.{role}.harness"
    if legacy is not MISSING and legacy != program:
        raise ShipError(f"answers {legacy_key} and {key} disagree; both name the program, not the seat's display name")
    legacy_model = conversation.supplied(f"model.{program}")
    if legacy_model is not MISSING:
        model_key = f"seats.{role}.model"
        current, mode = conversation.supplied(model_key), conversation.supplied(model_key + "_mode")
        if mode == "program-default" or current is not MISSING and current != legacy_model:
            raise ShipError(f"answers model.{program} and {model_key}/{model_key}_mode disagree; choose one model declaration")
        if current is MISSING:
            put(conversation.answers, model_key, legacy_model)


def keep_unchanged(c, ship: Ship) -> None:
    """A kept declaration never silently drops a supplied/edit answer."""
    raw = tomllib.loads(ship.file.read_text())
    def same(field, actual):
        answer = c.supplied(field)
        if answer is not MISSING and answer != actual:
            raise ShipError(f"answer {field} changes an existing ship; choose existing=update before editing it")
    for role in ROLES:
        if role not in ship.seats:
            continue
        seat = ship.seats[role]
        same({"engineering": "engineer"}.get(role, role), seat.harness)
        for field in ("name", "harness", "model", "effort", "model_mode", "effort_mode"):
            same(f"seats.{role}.{field}", seat.display if field == "name" else getattr(seat, field, None))
        pools = raw["seats"][role]["pool"]
        same(f"seats.{role}.pools", pools if isinstance(pools, list) else [pools])
    seen = set()
    for seat in ship.seats.values():
        for name in seat.pools:
            effective, pool = seat.for_pool(name), ship.pools[name]
            same(f"model.{effective.harness}", effective.model)
            if effective.harness in seen:
                continue
            seen.add(effective.harness)
            paid = c.supplied(f"payment.{effective.harness}")
            paid = "endpoint" if paid == "local" else paid
            if paid is not MISSING and paid != pool.kind and not (paid == "key" and harness.get(effective.harness).setup_metadata().key_endpoint is not None and pool.endpoint and pool.api_key):
                raise ShipError(f"answer payment.{effective.harness} changes a kept ship; choose existing=update")
            provider = c.supplied(f"provider.{effective.harness}")
            if provider is not MISSING and providers.canonical(provider) != pool.provider:
                raise ShipError(f"answer provider.{effective.harness} changes a kept ship; choose existing=update")
            same(f"endpoint.{effective.harness}", pool.endpoint)
            variable = keyfile.name_of(pool.api_key) if pool.api_key else "none"
            same(f"key_env.{effective.harness}", variable)
            home = c.supplied(f"subscription_home.{effective.harness}")
            if home is not MISSING and (pool.config_dir is None or Path(home).expanduser().resolve() != pool.config_dir.resolve()):
                raise ShipError(f"answer subscription_home.{effective.harness} changes a kept ship; choose existing=update")
    programs = c.supplied("programs")
    if programs is not MISSING and set(part.strip() for part in programs.split(",")) != seen:
        raise ShipError("answer programs changes a kept ship; choose existing=update")


def build(conversation, operations, text: str, orders: str, defaults: dict, available: dict, *, include_desk: bool = True,
          project_office: Ship | None = None, desk_only: Path | None = None) -> Proposal:
    """Build/validate in memory. No create, update, readiness or native-version operation is allowed here.

    ``desk_only``, the office's folder: the office alone, with no crew. Only the desk's questions are asked (the
    operator, the office's title, the desk's seat and its program's pool), each as a run with a crew asks it, and none
    of the crew's (name, workspace, folder, existing, programs, captain, engineer), so ``office_declaration`` gives the
    same office either way."""
    from . import setup, ship as ships
    c = conversation
    roles = ("desk",) if desk_only else ROLES if include_desk else tuple(role for role in ROLES if role != "desk")
    project = operations.project_folder().resolve()

    def ship_folder(value):
        folder = Path(value).expanduser().resolve()
        if not folder.is_relative_to(project):
            raise ShipError(f"answer folder must be inside the Quarterdeck project folder {project}; "
                            "the one-folder law keeps ship declarations and runtime there; "
                            f"choose {project / 'ships' / 'NAME'} or another folder inside it")
        return folder

    explicit_folder = MISSING if desk_only else c.supplied("folder")
    existing = None
    if explicit_folder is not MISSING:
        path = ship_folder(explicit_folder)
        if path.exists():
            existing = ships.load(path)
    operator = c.ask("operator", "What should the crew call you?", existing.operator if existing else "Admiral")
    if desk_only:
        name = None
    else:
        c.say("Ship name suggestions: aurora, discovery, endeavour.")
        name = c.ask("name", "Ship name", existing.name if existing else "aurora")
    if name is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.: -]*", name):
        raise ShipError("answer name must start with a letter or digit and contain a plain ship name")
    saved_office = (project_office.session_of(project_office.seat("desk")).title if project_office else
                    existing.session_of(existing.seat("desk")).title if existing and "desk" in existing.seats else "Office")
    office = c.ask("office", "Office name", saved_office)
    for char in (".", ":"):
        if char in office:
            raise ShipError(f"answer office contains {char!r}; choose a tmux session name without that character")
    workspace = None if desk_only else Path(c.ask("workspace", "Project folder", str(existing.workspace) if existing else operations.workspace_default(),
                           again=WORKSPACE_AGAIN)).expanduser().resolve()
    if desk_only:
        folder, mode, text = desk_only, "new", without_tables(text, tuple(f"seats.{role}" for role in ROLES if role != "desk"))
    else:
        if not workspace.is_dir():
            raise ShipError("answer workspace is not an existing project folder; choose an existing directory")
        folder = ship_folder(c.ask("folder", "Folder for this ship", str(project / "ships" / name)))
        if folder.exists():
            existing = ships.load(folder)
            if not existing.is_repository:
                raise ShipError(f"{folder} is not its own git repository; initialize and commit its declaration yourself before rerunning setup")
            try:
                ships._git(folder, "rev-parse", "--verify", "HEAD")
            except ShipError:
                raise ShipError(f"{folder} has no first commit; resolve git identity and commit ship.toml, orders.md and .gitignore yourself before rerunning setup") from None
            mode = c.choice("existing", "Keep this ship, or update it?", ("keep", "update"), "keep")
            if mode == "keep":
                if (name, operator, workspace) != (existing.name, existing.operator, existing.workspace):
                    raise ShipError("answer existing=keep conflicts with name/operator/workspace changes; choose update to apply them")
                keep_unchanged(c, existing)
                if office != saved_office:
                    raise ShipError("answer office changes a kept ship; choose existing=update")
                setup.validate_declaration(existing)
                return Proposal(existing, existing.file.read_text(), orders, [], existing, mode)
            if office != saved_office:
                raise ShipError("answer office changes an existing session title; edit the declaration and apply its session change explicitly before rerunning setup; nothing was written")
            for key in (("office", "bridge") if include_desk else ("bridge",)):
                if key not in existing.sessions:
                    raise ShipError(f"existing ship has no {key} session; use its own arrangement rather than setup's default crew")
        else:
            mode = "new"
            ships_folder = (project / "ships").resolve()
            if folder.parent != ships_folder:
                raise ShipError(f"a new ship lives directly under {project / 'ships'}; choose a folder name there")
            if not ships.valid_name(folder.name):
                raise ShipError(f"answer folder {folder.name!r} is not a ship folder name; choose a nonhidden folder name under {project / 'ships'}")
            if not folder.parent.is_dir():
                raise ShipError("answer folder needs an existing parent; setup creates only its own ship folder")
    programs = MISSING if desk_only else c.supplied("programs")
    restricted = programs is not MISSING
    candidates = (setup.program_list(c.ask("programs", "Programs"), available) if restricted
                  else sorted(name for name in setup_programs.STANDARD_PROGRAMS
                              if name in available and available[name][0].passed))
    if restricted and len(candidates) == 1:
        hints = harness.get(candidates[0]).setup_metadata()
        if hints.seat_limit is not None and hints.seat_limit < len(roles):
            count = "one" if hints.seat_limit == 1 else str(hints.seat_limit)
            raise ShipError(f"{hints.display_name} is limited to {count} declared seat in setup; choose other programs for the remaining roles")
    preferred = min(candidates, key=lambda program: ("credential present" not in available[program][1], program),
                    default=None)
    default_order = [preferred, *(name for name in candidates if name != preferred)] if preferred else []
    limits = {name: harness.get(name).setup_metadata().seat_limit for name in candidates}

    c.say("Model and effort suggestions have not been checked against your account.")
    seats = {}
    for role in roles:
        saved = existing.seats.get(role) if existing else None
        sample = defaults["seats"][role]
        fields = {"name": c.ask(f"seats.{role}.name", f"{ROLE_LABELS[role]} name", saved.display if saved else sample.get("persona", role))}
        field = f"seats.{role}.harness"
        legacy = c.supplied({"engineering": "engineer"}.get(role, role))
        if legacy is not MISSING and c.supplied(field) is MISSING:
            put(c.answers, field, legacy)
        role_default = next((name for name in default_order if limits[name] is None
                             or sum(seat["harness"] == name for seat in seats.values()) < limits[name]), None)
        if saved and (saved.harness in candidates or not restricted
                      and saved.harness in available and available[saved.harness][0].passed):
            role_default = saved.harness  # an existing explicit declaration is already the role's choice
        if role_default is None and c.supplied(field) is MISSING and not c.interactive:
            if not candidates:
                raise ShipError("No standard setup program was found on PATH. Install one or name an available program explicitly.")
            raise ShipError("selected programs' declared seat limits cannot supply the crew; choose another program")
        menu = f" ({', '.join(candidates)})" if candidates else ""
        program = c.ask(field, f"{ROLE_LABELS[role]} harness{menu}", role_default)
        setup.require_program(program, available)
        if restricted and program not in candidates:
            raise ShipError(f"answer {field}: choose {', '.join(candidates)}; rerun with that answer")
        fields["harness"] = program
        compatible_legacy(c, role, program)
        metadata = operations.default_metadata(program)
        for field in ("model", "effort"):
            default = getattr(metadata, field)
            if mode == "new" and field == "effort":
                if setup_effort_waits_for_model(program) and "model" not in fields and "model_mode" not in fields:
                    continue  # the served model is chosen after its endpoint
                default = new_effort(program, fields.get("model"), default)
            suggestion = suggested(default)
            if saved and saved.harness == program:
                old_mode, old_value = getattr(saved, field + "_mode", None), getattr(saved, field)
                if old_mode == "program-default":
                    suggestion = ("program-default", None)
                elif old_value:
                    suggestion = ("named", old_value)
                    if c.supplied(f"seats.{role}.{field}") is MISSING and c.supplied(f"seats.{role}.{field}_mode") is MISSING:
                        put(c.answers, f"seats.{role}.{field}", old_value)
                        if old_mode is not None:
                            put(c.answers, f"seats.{role}.{field}_mode", old_mode)
            if field == "model" and not metadata.model_default and c.supplied(f"seats.{role}.model") is MISSING and c.supplied(f"seats.{role}.model_mode") is MISSING:
                c.say("Model: choose after the local model's URL.")
                continue
            fields.update(c.control(role, field, suggestion))
        seats[role] = fields
    selected = list(dict.fromkeys([fields["harness"] for fields in seats.values()] + (candidates if restricted else [])))
    key_fallbacks: dict = {}
    pools, served = setup.pool_answers(c, selected, defaults, operations=operations, existing=existing,
                                       fallbacks=key_fallbacks)
    names, edits = {}, ([("ship", "operator", operator)] if desk_only else
                        [("ship", "name", name), ("ship", "operator", operator), ("ship", "workspace", str(workspace))])
    if include_desk and not existing and office != "Office":
        edits.append(("sessions.office", "title", office))
    pool_harnesses = {}
    if existing:
        for seat in existing.seats.values():
            for pool in seat.pools:
                pool_harnesses.setdefault(pool, set()).add(seat.for_pool(pool).harness)
    def declare_pool(program, values):
        pool_name, index = program, 1
        while existing and pool_name in existing.pools and existing.pools[pool_name] != ships._pool(pool_name, values):
            pool_name, index = f"{program}-setup-{index}", index + 1
        names[program] = pool_name
        pool_harnesses.setdefault(pool_name, set()).add(program)
        edits.extend((f"pools.{pool_name}", key, value) for key, value in values.items())
        return pool_name
    for program, values in pools.items():
        declare_pool(program, values)
    key_pools = {}
    for program, values in key_fallbacks.items():
        pool_name, index = f"{program}-key", 1
        while existing and pool_name in existing.pools and existing.pools[pool_name] != ships._pool(pool_name, values):
            pool_name, index = f"{program}-key-{index}", index + 1
        key_pools[program] = pool_name
        pool_harnesses.setdefault(pool_name, set()).add(program)
        edits.extend((f"pools.{pool_name}", key, value) for key, value in values.items())
    # Keep the historical explicit programs inclusion behavior for unused programs.
    for program in selected:
        if program not in {fields["harness"] for fields in seats.values()}:
            key = f"worker-{program}"
            if existing and key in existing.seats and existing.seats[key].role != "worker":
                raise ShipError(f"seat {key} already has another role; use that ship's own arrangement")
            metadata = operations.default_metadata(program)
            model = suggested(metadata.model)
            if metadata.model is None and not metadata.model_default:
                model = ("named", c.ask(f"model.{program}", f"Model for {program}", served.get(program)))
            default = new_effort(program, model[1], metadata.effort) if mode == "new" else metadata.effort
            effort = suggested(default)
            seats[key] = {"harness": program, "model_mode": model[0], "effort_mode": effort[0]}
            if model[1] is not None:
                seats[key]["model"] = model[1]
            if effort[1] is not None:
                seats[key]["effort"] = effort[1]
    pool_specs = dict(existing.pools) if existing else {}
    pool_specs.update({names[program]: ships._pool(names[program], values) for program, values in pools.items()})
    pool_specs.update({key_pools[program]: ships._pool(key_pools[program], values)
                       for program, values in key_fallbacks.items()})
    for role, fields in seats.items():
        program, primary = fields["harness"], names[fields["harness"]]
        if "model" not in fields and "model_mode" not in fields:
            key = f"seats.{role}.model"
            fields["model"] = c.ask(key, f"Model for {ROLE_LABELS.get(role, role)}", served.get(program))
            fields["model_mode"] = "named"
            if mode == "new" and setup_effort_waits_for_model(program):
                default = new_effort(program, fields["model"], operations.default_metadata(program).effort)
                fields.update(c.control(role, "effort", suggested(default)))
        elif not operations.default_metadata(program).model_default and fields.get("model_mode") == "program-default":
            raise ShipError(f"answer seats.{role}.model_mode: {program} needs an explicit served model")
        default_pools = [primary] + [name for name, pool in pool_specs.items() if name != primary
                                   and program in pool_harnesses.get(name, ())
                                   and pool.kind == pool_specs[primary].kind and keyfile.accepts(harness.get(program), pool) is None]
        if role in ROLES:
            saved = existing.seats.get(role) if existing else None
            if saved and saved.harness == program and primary in saved.pools:
                raw = tomllib.loads(existing.file.read_text())["seats"][role]["pool"]
                default_pools = raw if isinstance(raw, list) else [raw]
            if program in key_pools and key_pools[program] not in default_pools:
                default_pools = [*default_pools, key_pools[program]]  # last: a key pays when the subscriptions are spent
            choices = c.value(f"seats.{role}.pools", f"{ROLE_LABELS[role]} fallback order (comma-separated pools; /other adds another harness)", default_pools)
        else:
            choices = [*default_pools, *([key_pools[program]] if program in key_pools else [])]
        if not isinstance(choices, list) or not choices:
            raise ShipError(f"answer seats.{role}.pools must be a nonempty ordered list")
        for index, choice in enumerate(choices):
            if isinstance(choice, dict):
                path = f"seats.{role}.pools.{index}"
                chosen_harness = c.ask(path + ".harness", f"Harness for pool choice {index + 1}")
                setup.require_program(chosen_harness, available)
                if restricted and chosen_harness not in candidates:
                    raise ShipError(f"answer {path}.harness: choose a found program; cross-harness fallback must be explicit")
                requested_pool = c.supplied(path + ".pool")
                if requested_pool is not MISSING and not isinstance(requested_pool, str):
                    raise ShipError(f"answer {path}.pool must be a declared pool name")
                if requested_pool not in pool_specs and chosen_harness not in names:
                    added, _ = setup.pool_answers(c, [chosen_harness], defaults, operations=operations, existing=existing)
                    new_name = declare_pool(chosen_harness, added[chosen_harness])
                    pool_specs[new_name] = ships._pool(new_name, added[chosen_harness])
                requested_pool = c.ask(path + ".pool", f"Pool for choice {index + 1}", names.get(chosen_harness))
                if requested_pool not in pool_specs:
                    raise ShipError(f"answer {path}.pool: no declared pool {requested_pool}; choose {', '.join(pool_specs)}")
                metadata = operations.default_metadata(chosen_harness)
                for field in ("model", "effort"):
                    if field == "model" and not metadata.model_default and c.supplied(path + ".model_mode") == "program-default":
                        raise ShipError(f"answer {path}.model_mode: {chosen_harness} needs a named served model")
                    if field == "model" and not metadata.model_default and c.supplied(path + ".model") is MISSING:
                        choice[field] = c.ask(path + ".model", f"Model for pool choice {index + 1}")
                    else:
                        default = getattr(metadata, field)
                        if mode == "new" and field == "effort":
                            default = new_effort(chosen_harness, choice.get("model"), default)
                            if index == 0 and chosen_harness == program and choice.get("model") == fields.get("model"):
                                default = SuggestedValue(fields.get("effort"), fields.get("effort_mode", "named"))
                        choice.update(c.control(role, f"pools.{index}.{field}", suggested(default)))
        if isinstance(choices[0], dict):
            for field in ("harness", "model", "effort"):
                if choices[0].get(field) != fields.get(field) or field != "harness" and choices[0].get(field + "_mode", "named") != fields.get(field + "_mode", "named"):
                    raise ShipError(f"answer seats.{role}.pools.0.{field} disagrees with seats.{role}.{field}; edit the primary choice together")
        fields["pool"] = choices[0] if len(choices) == 1 and isinstance(choices[0], str) else choices
        saved = existing.seats.get(role) if existing else None
        fresh_default = harness.get(program).setup_metadata().fresh_after_compactions
        if fresh_default is not None and (saved is None or harness.get(saved.harness).setup_metadata().fresh_after_compactions is None):
            fields["fresh_after_compactions"] = fresh_default
        # The shared writer cannot remove a key. A move to another harness keeps
        # the saved threshold and the proposal explicitly names its lack of effect.
        table = f"seats.{role}"
        edits.extend((table, key if key != "name" else "persona", value) for key, value in fields.items())
        if not existing or role not in existing.seats:
            edits += [(table, "role", role if role in ROLES else "worker"),
                      (table, "session", "office" if role == "desk" else "bridge")]
    proposed_text = existing.file.read_text() if existing else text
    if not existing:
        if not include_desk:
            proposed_text = crew_template(proposed_text)
        proposed_text = setup.new_text(proposed_text, edits)
    else:
        setup.preview_update(existing, edits)
        for table, key, value in edits:
            proposed_text = ships.edit(proposed_text, table, key, value)
    proposed = ships._from_text(proposed_text, folder)
    setup.validate_declaration(proposed)
    for pool in proposed.pools.values():
        if pool.endpoint:
            setup.safe_endpoint(pool.endpoint)
    return Proposal(proposed, proposed_text, orders, edits, existing, mode)


def without_tables(text: str, tables) -> str:
    """Remove complete declaration tables, including any nested settings."""
    from . import ship as ships
    lines, omit = [], False
    for line in text.splitlines():
        if match := ships._HEADER.match(line):
            section = match.group(1).strip()
            omit = any(section == table or section.startswith(table + ".") for table in tables)
        if not omit:
            lines.append(line)
    return "\n".join(lines) + "\n"


def crew_template(text: str) -> str:
    text = without_tables(text, ("seats.desk", "sessions.office"))
    return ("# The crew takes orders from the project's office desk (desk@office).\n"
            + "[ship]" + text.split("[ship]", 1)[1])


def office_declaration(proposal: Proposal, office_folder: Path) -> tuple[Ship, str]:
    """The office a proposal's desk makes: its seat, its pools, its operator and its office title, the same whether a
    crew is proposed with it (``separate_office``) or not (``build(desk_only=...)``)."""
    from . import setup, ship as ships
    raw = tomllib.loads(proposal.text)
    office_text, _, _ = setup.template("office")
    office_text = without_tables(office_text, ("pools", "seats.desk"))
    office_text = ships.edit(office_text, "ship", "operator", proposal.ship.operator)
    office_text = ships.edit(office_text, "sessions.office", "title",
                             proposal.ship.session_of(proposal.ship.seat("desk")).title)
    desk = {**raw["seats"]["desk"], "session": "office"}
    for key, value in desk.items():
        if key == "settings":
            for setting, answer in value.items():
                office_text = ships.edit(office_text, "seats.desk.settings", setting, answer)
        else:
            office_text = ships.edit(office_text, "seats.desk", key, value)
    for name in proposal.ship.seat("desk").pools:
        for key, value in raw["pools"][name].items():
            office_text = ships.edit(office_text, f"pools.{name}", key, value)
    office = ships._from_text(office_text, office_folder)
    desk_spec = office.seat("desk")
    if desk_spec.cwd is None and office.jailed(desk_spec):
        # A jailed desk cannot work in the office's own folder, which its jail shows read-only. It works in a folder of
        # its own under the office's work/, the one place in its own ship a jailed seat may work (sandbox.OWN_WORK).
        office_text = ships.edit(office_text, "seats.desk", "cwd", setup.JAILED_DESK_WORK)
        office = ships._from_text(office_text, office_folder)
    setup.validate_declaration(office)
    return office, office_text


def separate_office(proposal: Proposal, office_folder: Path) -> Proposal:
    """Move the accepted desk declaration and its pools to the single office."""
    from . import setup, ship as ships
    office, office_text = office_declaration(proposal, office_folder)
    crew_text = crew_template(proposal.text)
    used = {pool for name, seat in proposal.ship.seats.items() if name != "desk" for pool in seat.pools}
    crew_text = without_tables(crew_text, tuple(f"pools.{name}" for name in proposal.ship.pools if name not in used))
    crew = ships._from_text(crew_text, proposal.ship.folder)
    setup.validate_declaration(crew)
    return Proposal(crew, crew_text, proposal.orders, proposal.edits, proposal.existing, proposal.mode, office, office_text)


def git_root(folder: Path, flag: str) -> Path | None:
    """Bounded Git metadata only; never initializes or changes a project."""
    try:
        done = subprocess.run(["git", "-C", str(folder), "rev-parse", flag],
                              capture_output=True, text=True, timeout=5)
        if done.returncode or not done.stdout.strip():
            return None
        path = Path(done.stdout.strip())
        return (path if path.is_absolute() else folder / path).resolve()
    except (OSError, subprocess.TimeoutExpired):
        return None


WORKSPACE_AGAIN = "the crew needs a folder to work in: type its path"


def workspace_default() -> str | None:
    """The folder qd setup was started from, unless it is the Quarterdeck checkout or inside it."""
    cwd = Path.cwd().resolve()
    framework = standing.project_dir().resolve()
    if cwd.is_relative_to(framework):
        return None
    root = git_root(cwd, "--show-toplevel")
    if root is None:
        return str(cwd)  # a plain folder, in no repository, is a workspace like any other
    own_common = git_root(framework, "--git-common-dir")
    if root == framework or own_common is not None and git_root(cwd, "--git-common-dir") == own_common:
        return None
    # Also recognize a separate framework clone when running from packaged resources.
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {})
        if project.get("name") == "quarterdeck" and (root / "src" / "quarterdeck").is_dir():
            return None
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return None  # an unreadable/ambiguous project gets no silent suggestion
    return str(cwd)


def local_endpoint(url: str) -> bool:
    """Only the person's loopback server is eligible for pre-accept informational discovery."""
    return loopback_endpoint(url)


def summary(ship: Ship, display_control, *, existing: Ship | None = None, office: Ship | None = None) -> dict:
    """Ordered summary fields for both plain text and JSON; control modes belong to the shared contract."""
    rows, runs, fallbacks = [], {}, {}
    unchecked = False
    for seat in ship.seats.values():
        selected = seat.for_pool(seat.pools[0])
        model, effort = (display_control(selected, name) for name in ("model", "effort"))
        unchecked |= "program's default" in (model, effort)
        label = ROLE_LABELS.get(seat.role, seat.name)
        row = {"seat": label, "name": seat.display,
               "harness": harness.get(selected.harness).setup_metadata().display_name, "model": model, "effort": effort}
        threshold = seat.fresh_after_compactions
        if threshold is not None:
            row["fresh_after_compactions"] = threshold
            if harness.get(seat.harness).setup_metadata().fresh_after_compactions is None:
                detail = f"no effect, {seat.harness} does not count them (retained value: {threshold})"
            else:
                detail = str(threshold) if threshold else "disabled"
                saved = existing.seats.get(seat.name) if existing else None
                if saved and harness.get(saved.harness).setup_metadata().fresh_after_compactions is None:
                    detail += f" (default added for {seat.harness})"
            if existing is not None:
                row["fresh_start_note"] = "fresh after compactions: " + detail
        rows.append(row)
        for pool_name in seat.pools:
            effective, pool = seat.for_pool(pool_name), ship.pools[pool_name]
            program = harness.get(effective.harness).setup_metadata().display_name
            if pool.kind == "subscription":
                detail = "a subscription you are signed in to"
                if pool.config_dir is not None:
                    detail += f" ({pool.config_dir})"
            elif pool.kind == "key":
                # The ship file accepts only keys:<name>; never render a direct key value.
                detail = f"an API key ({keyfile.name_of(pool.api_key) or 'name unknown'}, in {keyfile.SHOWN})"
            else:
                if local_endpoint(pool.endpoint):
                    detail = f"a local model at {pool.endpoint}"
                elif pool.api_key:
                    detail = f"an API key ({keyfile.name_of(pool.api_key) or 'name unknown'}, in {keyfile.SHOWN}) at {pool.endpoint}"
                else:
                    detail = f"a model at {pool.endpoint}"
            if detail not in runs.setdefault(program, []):
                runs[program].append(detail)
        if len(seat.pools) > 1:
            fallbacks[seat.name] = list(seat.pools)
    office_title = (office.session_of(office.seat("desk")).title if office else
                    ship.session_of(ship.seat("desk")).title if "desk" in ship.seats else "Office")
    result = {"operator_name": ship.operator, "office_name": office_title, "ship_name": ship.name, "project_path": str(ship.workspace),
              "seats": rows, "runs_on": {name: "; ".join(values) for name, values in runs.items()}}
    if unchecked:
        result["note"] = "The program's default is not checked against the account."
    if fallbacks:
        result["fallback_order"] = fallbacks
    if office is not None:
        office_data = summary(office, display_control)
        result["seats"] = ([{**row, "location": "Office"} for row in office_data["seats"]]
                           + [{**row, "location": "Ship"} for row in rows])
        for program, detail in office_data["runs_on"].items():
            if program not in result["runs_on"]:
                result["runs_on"][program] = detail
            elif detail != result["runs_on"][program]:
                result["runs_on"][program] += "; " + detail
        if "note" in office_data:
            result["note"] = office_data["note"]
        result.setdefault("fallback_order", {}).update(office_data.get("fallback_order", {}))
        result["office_path"] = str(office.folder)
    return result


def render_summary(data: dict) -> list[str]:
    """The whole presentation lives here: five columns, then one Runs on line per harness."""
    project_path = Path(data["project_path"])
    home = Path.home()
    shown_project = str(Path("~") / project_path.relative_to(home)) if project_path.is_relative_to(home) else str(project_path)
    lines = [f"Operator name:  {data['operator_name']}", f"Office name:    {data['office_name']}", "",
             f"Ship name:      {data['ship_name']}", f"Project path:   {shown_project}"]
    fields, headings = ("seat", "name", "harness", "model", "effort"), ("Seat", "Name", "Harness", "Model", "Effort")
    if "office_path" in data:
        lines += [f"Office folder: {data['office_path']}",
                  "The office holds your desk; the ship holds its crew. The captain takes orders from desk@office."]
        fields, headings = ("location", *fields), ("Where", *headings)
    table = [headings] + [tuple(row[field] for field in fields) for row in data["seats"]]
    widths = [max(len(row[index]) for row in table) for index in range(len(fields))]
    lines.append("")
    for row in table:
        line = "   ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
        lines.append(line)
    lines += ["", "Runs on"]
    width = max((len(name) for name in data["runs_on"]), default=0)
    for name, value in data["runs_on"].items():
        shown = value.replace(f"({home}/", "(~/").replace(f"({home})", "(~)")
        lines.append(f"  {name:<{width}}   {shown}")
    if "note" in data:
        lines += ["", data["note"]]
    for row in data["seats"]:
        if note := row.get("fresh_start_note"):
            lines.append(f"  {row['name']} {note}")
    for name, pools in data.get("fallback_order", {}).items():
        lines.append(f"  {name} fallback order: " + " -> ".join(pools))
    return lines

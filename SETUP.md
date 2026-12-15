# Setting up a ship

For an agent whose person said "set up a ship for me". A person at their own terminal runs `qd setup` after step 1 instead, and answers the same questions there. It takes a few minutes, and spends nothing until the desk is started, or the crew is checked or brought up.

A ship is one crew, with its orders and its record. You are commissioning one for your person: they name it, choose its crew, and say what each of the crew runs on. Keep it quick and make it enjoyable: this is where a person makes the ship theirs.

## 1. Install

Install with Python 3.12 or later, tmux 3.x and Git. On Ubuntu, the install below uses the `python3-venv`, `python3-setuptools`, `tmux` and `git` packages. Install `bubblewrap` for seats on endpoint pools that use the default jail. See the [Quick start](README.md#quick-start).

```sh
git clone https://github.com/pinkai-ca/quarterdeck.git
cd quarterdeck
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .  # ends: Successfully installed quarterdeck-0.1.0
mkdir -p ~/.local/bin  # your folder for commands, made if it is missing
ln -sf "$PWD/.venv/bin/qd" ~/.local/bin/qd  # qd is linked into it, replacing any qd already there, so that it runs from any folder
```

Run everything after this from inside the checkout, where `qd` is `.venv/bin/qd`. If `~/.local/bin` is already on your person's PATH, leave it alone. Otherwise, offer to add it. Find the exact startup file their shell reads in new terminals. Show them the file's path and the exact line for their shell. Edit that file only on a yes and only if it does not already add the directory. The terminal already open keeps its PATH. If the shell or file is unclear, leave files alone. Give your person a line for the current terminal only if you know its shell. Otherwise, use `.venv/bin/qd` from the checkout.

## 2. Look at the machine

`for p in claude codex grok agy opencode pi; do command -v "$p"; done` shows which harnesses are installed (`agy` is Antigravity; `qd doctor` later names the version each one runs). `command -v bwrap` shows whether bubblewrap is installed: an agent on a local model or other endpoint runs in a bubblewrap sandbox unless the ship's file says otherwise, and cannot start without it. `git config --global user.name` and `git config --global user.email` must each print a value, which is your person's to set: setup commits what it writes. Tell your person what you found. Agents run without approval prompts. Claude Code bypasses its permission prompts and Codex runs with full access unless Quarterdeck jails the seat. See [Security](SECURITY.md).

## 3. Ask your person

Ask in this order, a question or two at a time. Offer a suggestion with each, so that a person who only says "yes" still gets a good ship. Decide none of it silently.

1. **What the crew calls them.** Ask what name they want to use.
2. **The ship's name.** Suggest two or three.
3. **The office's name**: the tmux session they will work from. Suggest `Office`. Neither name may hold a `.` or a `:`, which tmux does not take.
4. **The project.** Ask for the existing folder the crew will work in. Setup requires that folder to exist.
5. **The desk and the crew.** The desk is the agent they talk to, and it sits in their office. The crew is a captain, who turns their word into orders and reviews the work, and an engineer, who builds it. For each of the three:
   - a display name, such as Desk, Captain or Engineer;
   - a harness, chosen from those of the six that are on your PATH;
   - a model and an effort. Suggest `high` when the program and model offer it. Otherwise, offer the program's default. `qd --json controls --harness <name>` shows the efforts Quarterdeck knows about. Tell your person that setup has not checked the choices against their account.
6. **What each harness runs on**: a subscription they are signed in to, an API key, or a local model. For a key, ask for the name of the variable that holds it, never its value. For a local model, ask for its address: the model must be running there. Where a seat may fall back on a second of these, in which order.

## 4. Show them the ship

For a new office and crew, write their answers into a file outside the checkout. If the example file already exists, use another path throughout unless your person approves replacing it. Leave out `accept`, `check`, `start` and `proposal_code` for the preview.

```sh
.venv/bin/qd setup --answers ~/ship-answers.json
```

For the ship below, this is the whole file:

```json
{
  "use_defaults": "yes",
  "name": "Endeavour",
  "operator": "Operator",
  "workspace": "~/code/my-app",
  "desk": "claude",
  "provider": {"pi": "local"},
  "endpoint": {"pi": "http://127.0.0.1:8000/v1"},
  "key_env": {"pi": "none"},
  "seats": {
    "desk": {"name": "Desk"},
    "captain": {"name": "Captain", "harness": "codex"},
    "engineering": {"name": "Engineer", "harness": "pi", "model": "qwen3.8-27b"}
  }
}
```

- `use_defaults` takes setup's own suggestion for every answer the file leaves out.
- Setup offers `claude`, `codex`, `grok`, `antigravity`, `opencode` and `pi`. You can also name any other program Quarterdeck knows, if it is installed.
- A key is given under `key_env` as the name of the variable that holds it, never as its value.
- The project folder must exist: setup never makes it.
- `qd setup --help` lists every answer. An answer's name in the file is its flag's name, with `_` for `-`.
- Run setup from your person's own shell, never from the shell of a ship's agent.

The preview lists the six programs the guides cover, each marked found or not found on PATH, then shows the proposed ship. Finding a program does not tell you whether it is ready.

```
Operator name:  Operator
Office name:    Office

Ship name:      Endeavour
Project path:   ~/code/my-app
Office folder: /home/you/quarterdeck/office
The office holds your desk; the ship holds its crew. The captain takes orders from desk@office.

Where    Seat       Name       Harness       Model             Effort
Office   Desk       Desk       Claude Code   claude-opus-5-5   high
Ship     Captain    Captain    Codex         gpt-6-astra       high
Ship     Engineer   Engineer   pi            qwen3.8-27b       high

Runs on
  Codex         a subscription you are signed in to (~/.codex)
  pi            a local model at http://127.0.0.1:8000/v1
  Claude Code   a subscription you are signed in to (~/.claude)
```

Below the proposal, look for `Proposal code:` followed by `v1:` and 64 lowercase hexadecimal digits. The preview ends with `qd: missing answer accept; pass --accept ANSWER or --answers FILE`. Nothing was saved. Fill in any choices that depended on discovery and preview again. If the proposal or its code is missing or incomplete, stop and report what setup said.

Copy the **whole proposal into your own reply**, including any notes, every row of the table, every `Runs on` line and the exact proposal code. Ask only “May I save this ship?” and wait. If an answer or the code changes, show the whole new preview and code and ask again.

## 5. Write it, check it, bring it up

**Save.** Only after a yes, use the same answers file and replace `<approved code>` with the complete code you showed, including its version. The code detects changes. It cannot tell you who approved the proposal.

```sh
.venv/bin/qd setup --answers ~/ship-answers.json --proposal-code '<approved code>' --accept yes --check no --start no
```

If setup says `setup proposal changed; nothing was saved`, tell your person nothing was saved. Show the whole new proposal and code in your reply. Wait for a new yes before using that code.

A successful save creates and commits the office in `office/` and the crew in `ships/`, each in its own Git repository, and marks the crew as the default ship. It skips readiness checks, live checks and startup. If setup prints a `To continue` command, do not run it. It can combine two decisions that need separate answers.

**Check.** After a successful save, ask whether to run live checks. Explain that they can spend a few turns. Only on a yes, run `.venv/bin/qd --ship ./office check <harness>` for the desk and `.venv/bin/qd --ship <crew folder> check <harness>` for each harness in the saved crew. Use the folder setup reported, such as `ships/Endeavour`, and the program name, such as `codex`. Report the results before asking about startup.

**Start.** After successful checks or an explicit no to checks, ask whether to start the office and crew. Opening briefs can spend each agent's first turn. Only on a yes, run `.venv/bin/qd init` from the checkout for the saved office, then `.venv/bin/qd --ship <crew folder> up` for the crew. One yes covers only the question you asked. Without an answer, wait.

If a write, readiness check, live check or start fails, stop. Report the refusal and its remedy as the program words them, including what was already saved or started. Even a failed write can leave files behind. Mend only what is yours to mend. If a sign-in is missing, show your person the harness's sign-in command. Never run it for them.

## 6. Hand over

When the office starts, `qd setup` or `qd init` names the command that opens their desk, `Desk access: qd --ship <office folder> attach office`, and ends the office output with `Office ready; tell the desk what you want to work on.` From the folder they cloned, `.venv/bin/qd --ship ./office attach` opens the same desk. `qd attach` alone opens the crew's ship, their default ship, and not the office.

A desk on Claude Code, Codex, Grok Build, OpenCode or pi is woken by the ship with the desk's first waiting message. A desk on another harness hears the crew only after the desk has taken a turn: your person starts by typing to it.

## Never decide for them

Signing in to a harness; installing one; answering a question a harness puts to the holder of its account, such as training on their work; anything paid; `qd check`, which spends their turns. Until it is run, `qd doctor` calls a harness unproven, and the crew runs all the same: say so, and let them choose.

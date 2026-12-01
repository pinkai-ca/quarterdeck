# What the agents may do

Read this before you run a crew on anything you care about.

## In short

- Outside a jail, the agents run **without approval prompts**, as you, on your machine. They can read and write what you can, run commands, and reach the network.
- Messages between agents are typed in **unchecked**. An agent can tell another to do anything it could do itself.
- qd signs a post from a seat's shell with that seat's name. An unjailed seat runs as your account, so that name is not proof against a seat that sets out to forge one.
- An agent that is not jailed can read your home folder, including your key file and the programs' sign-in files.

Start on a project you can afford to lose, run the crew as a separate user, or jail seats on local models or other endpoints with bubblewrap.

## How Quarterdeck starts each program

| Program | Launch permissions |
| --- | --- |
| Claude Code | Uses `bypassPermissions` in the seat’s settings. |
| Codex | Sets `approval_policy = "never"` and `sandbox_mode = "danger-full-access"`. |
| Grok Build | Uses `--always-approve --sandbox off`. |
| Antigravity | Uses `--dangerously-skip-permissions`. |
| OpenCode | Uses `--auto`. |
| pi | Uses `--no-approve`. |
| Muse | Launch flags disable its native approvals and sandbox. It also launches with contributor mode off. See [the Muse contract](docs/MUSE.md). |

Some vendors now ship a safer default, such as Codex's own sandbox. Quarterdeck turns those off, so that a crew can work without a person approving each step. Jail a seat instead, as below.

Quarterdeck sets up Claude Code's trust and bypass state. For crew seats, it opts out of Grok Build’s recognized training prompt and skips Antigravity’s recognized survey without giving a rating. See [Harnesses](docs/HARNESSES.md#special-cases).

## Jailing a seat

A seat on an endpoint pool, either a local model or a remote compatible endpoint, runs under bubblewrap. That is the default for such a seat, and `sandbox = true` asks for it. A seat on a subscription or an API key needs its provider's network and cannot be jailed: `sandbox = true` on such a seat is refused. A seat can turn its default jail off with `sandbox = false`.

Inside, your home, /tmp, /run, /mnt, /var, /media and /srv are empty. When qd runs from a checkout, the rest of that checkout is hidden too. From it, the seat sees only the program code, the standing orders, the Python environment that qd runs from, and, where they lie inside it, the ship's own files, the other ships' declaration files, the seat's own folders and its working directory. If the working directory is the checkout or a folder that holds it, the checkout is not hidden. The rest of the machine is read-only and as readable as it is to your account. The working directory, the seat's own folders, the folders on its PATH, its programs' install folders and the ship's own files are bound back in. It can read the messages made available to it and send messages through `qd post`. It has a private network with loopback alone and an IPC space of its own, and the path sockets listening when the seat starts are blocked. When a configured endpoint is forwarded in, the relay is limited to that endpoint’s host and port.

A jailed seat on a keyed endpoint has its key in its own environment: the jail does not keep the key from the model.

Supporting repository tests include [`test_sandbox.py`](tests/integration/test_sandbox.py), [`test_jailed_shared_workspace.py`](tests/integration/test_jailed_shared_workspace.py), [`test_post_sender_jail.py`](tests/integration/test_post_sender_jail.py) and [`test_jail_network.py`](tests/integration/test_jail_network.py).

## What Quarterdeck itself reads and sends

- It reads each program's own records on disk, to see what happened, and each seat's screen through tmux. For Claude usage it reads the sign-in token from that pool's credential file.
- Keys live in one file of yours, `~/.config/quarterdeck/keys.toml`. A ship's file names a key and never holds it. Quarterdeck hands a key to its program in the environment, or on stdin to the program's own sign-in, and never on a command line. A readiness check sends the key in a header to its address in the table below, and follows no redirect.

Quarterdeck never prints a key, and never puts one in the ship file or on a command line. It reads each key from your key file at launch and hands it to that seat's program alone. The program, or an agent that can read your key file, can still show it.

| Destination | What uses it |
| --- | --- |
| `api.anthropic.com/api/oauth/usage` | Claude subscription usage, authenticated with the subscription’s sign-in token. |
| `api.anthropic.com/v1/models`, `api.openai.com/v1/models`, `api.x.ai/v1/models`, `generativelanguage.googleapis.com/v1beta/models`, `openrouter.ai/api/v1/key` | API key readiness checks. |
| The pool’s configured endpoint and its `/models` route | Model discovery and the jail’s endpoint relay. The OpenRouter default base is `openrouter.ai/api/v1`. Loopback addresses are also supported. |
| `api.z.ai/api/paas/v4`, `api.z.ai/api/anthropic` | Z.ai model discovery on the Chat Completions route, and configured program routes for Chat Completions or Messages. |
| `api.openai.com/v1`, `generativelanguage.googleapis.com/v1beta` | Configured native routes that Quarterdeck supplies to OpenCode or pi. |
| `downloads.claude.ai` | Claude Code’s release metadata, signing material and binaries when release discovery is configured. |
| `api.github.com` | Unauthenticated reads for the optional public pull-request screen. |
| Grok Build's, Antigravity's and Muse's own usage commands | Quarterdeck runs them to read a subscription's usage, and each program then asks its own provider with its own sign-in. |

Quarterdeck also starts the usage commands in the table and real turns when you run `qd check`. The programs themselves make their own requests, including inference and any native account or usage calls. Agents with network access can also make requests as part of their work.

Quarterdeck itself sends nothing to its author and has no telemetry: the table above lists every address it contacts. The programs it runs keep their own telemetry settings, except that Quarterdeck turns Grok Build's telemetry off.

## Reporting a problem

Write to tyler@pinkai.ca. Please do not open a public issue for a security problem.

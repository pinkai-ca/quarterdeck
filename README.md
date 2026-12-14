# Quarterdeck

**The agents change. The crew keeps working.**

Quarterdeck runs Claude Code, Codex and other coding agents from different companies as one crew on your machine, under your command and on the plans you already pay for. You talk to one of them, your desk, in plain words. A captain turns what you ask into orders and reviews the work, an engineer builds and tests it, and the desk brings back the answer. When an agent's plan runs out, it moves to the next plan, key or local model you named for it, and carries on.

That works because what the crew was asked, what it answered and what is still open are kept as files on your disk, not in any agent's conversation. Stop, restart or replace any agent at any moment, and it comes back to the orders that are still open.

<img src="docs/assets/quarterdeck-demo.gif" width="785" alt="A shell runs qd &quot;Move engineering to claude, then have it check in with remaining quota&quot;. The captain's window, on Codex, opens with the desk's order and runs qd set engineer pool=claude: engineer moved to claude from codex. The engineer's bar changes from codex to claude, and its Claude Code window opens under the captain's, its status line showing both plans: Claude 18% used, Codex 54%. The engineer reports that 82% of the week's Claude allowance is left, the report reaches the captain, and the desk's reply appears under the command: the engineer is now on Claude, with 82% of its quota remaining.">

Here one sentence is typed in a shell. The desk passes it to the captain, on Codex, who moves the engineer from Codex to Claude Code and has it check in. The seat stays, and the agent in it is now another company's. The recording uses real harnesses and models and runs about 35 seconds, with idle pauses shortened and two moments held to be read. [How it was recorded](docs/DEMO.md#the-readme-recording).

<p align="center">
  <a href="https://pinkai.ca/media/quarterdeck/"><img src="docs/assets/quarterdeck-film-poster.jpg" alt="Poster frame with a play button for A ship for the age of agents, three minutes and thirty-one seconds. Opens the Quarterdeck film page on pinkai.ca." width="480"></a>
</p>

<p align="center"><sub>A ship for the age of agents · 3:31 · <a href="https://pinkai.ca/#run">Three more recordings</a> · <a href="https://pinkai.ca/dashboard/">Live dashboard</a></sub></p>

Every agent runs in its own agent harness, such as Claude Code or Codex, in the terminal interface made for people. Each runs in a pane of tmux, which holds many terminals in one window and keeps them running when you close it. Attach at any time to watch an agent work, scroll back through what it did, or type to it yourself.

- **Office and crews.** A ship is a group of agents, and there are two kinds:
  - Your office holds the agents you talk to directly: your desk, and any others you add. You may be typing to any of them, so `qd` doesn't type into their input boxes. Instead, each one watches its inbox in the background and reads its messages as they arrive. The one exception: if that watch stops while a message is waiting, `qd` types a one-line reminder, and only into an empty input box. On Antigravity it can't, so the message waits until you next type to that agent.
  - A crew does the work. `qd` types each message into a crew agent's input box, as you would, then checks the harness's own record to see that it arrived.
- **Your plans, your harnesses.** Quarterdeck doesn't stand between you and your subscriptions. Each subscription agent is the vendor's own harness, signed in as you. Quarterdeck types into the crew's agents and reads their records.
- **Automatic failover.** In the ship file (`ship.toml`), set where each seat fails over to when its provider hits a limit: another plan, an API key or a local model. The seat moves at its next pause, to the next one on its list that still has room.
- **Every turn counted.** `qd ledger --by order` shows what each order used, and `--by seat` shows what each seat used: turns, tokens, time, and cost where it is known.
- **A few laws, each with a test.** What must always hold is enforced in code, and each law has a test that tries to break it. An order stays open until its addressee reports on it. A restart loses nothing the crew sent. Anything waiting on you shows in the status line of every session. `qd laws` lists them all. A rule that nothing enforces is called an order, not a law.
- **Small on purpose.** Quarterdeck is one command and one service for each ship, built on Python's standard library, tmux and your agent harnesses. A ship is one folder: its ship file, its standing orders, and every message as a file of its own. Quarterdeck adds no plug-ins, tools, hooks or protocols to your harnesses, beyond a status line in each Claude Code agent and, on some endpoints, an adapter for pi.

**Harnesses:** Claude Code (Anthropic) · Codex (OpenAI) · Grok Build (xAI) · Antigravity (Google) · OpenCode and pi (OpenRouter, local models, other endpoints). [What each runs on, and what has been proven](docs/HARNESSES.md). The harnesses will change, and [the laws](docs/LAWS.md) are the part meant to stay.

Linux (tested on Ubuntu 26.04.1 LTS) · Python 3.12+ · tmux 3.x · Git · MIT · version 0.1.0

## Quick start

You need at least one agent harness you can run, on a subscription you are signed in to, an API key or a local model. Antigravity needs another harness beside it, since setup gives it one seat only. Setup commits what it writes, so Git needs your name and email (`git config --global user.name` and `user.email`).

The agents work without approval prompts, so they never stop to ask permission. Claude Code runs with its permission prompts bypassed and Codex runs with full access. Agents on local models and other endpoints run in a bubblewrap jail by default. [What each agent may do](SECURITY.md).

### Ask your agent

Give the harness you already use this prompt:

```text
Clone https://github.com/pinkai-ca/quarterdeck and follow its SETUP.md to set up my first ship.
```

It installs Quarterdeck, finds which of the six programs the guides cover are on your PATH, and asks you the rest: what the crew calls you, your project's folder, and the harness, model and effort of each agent. It shows you the whole ship before it writes anything:

```
Operator name:  Admiral
Office name:    Office

Ship name:      Endeavour
Project path:   ~/code/my-app
Office folder: /home/you/quarterdeck/office
The office holds your desk; the ship holds its crew. The captain takes orders from desk@office.

Where    Seat       Name     Harness       Model             Effort
Office   Desk       Maeve    Claude Code   claude-opus-5-5   high
Ship     Captain    Picard   Codex         gpt-6.2-sol       high
Ship     Engineer   Geordi   pi            qwen3.8-27b       high

Runs on
  Codex         a subscription you are signed in to (~/.codex)
  pi            a local model at http://127.0.0.1:8000/v1
  Claude Code   a subscription you are signed in to (~/.claude)
```

Then it brings the crew up and gives you the line that opens your office. Run that line, and talk to your desk.

### Or do it yourself

```sh
sudo apt install python3-venv python3-setuptools tmux git bubblewrap
git clone https://github.com/pinkai-ca/quarterdeck.git
cd quarterdeck
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
mkdir -p ~/.local/bin && ln -sf "$PWD/.venv/bin/qd" ~/.local/bin/qd
export PATH="$HOME/.local/bin:$PATH"  # if it is not on your PATH yet
qd setup
```

Setup asks the same questions in your terminal, with a suggestion for most. On a harness you are signed in to, name your project's folder and your harnesses, and press Enter at the rest. It ends with the line that opens your office, where your desk is.

## How to use it

### Ask your desk

You run Quarterdeck mainly through your desk, the agent in your office that relays what you ask to the rest of the fleet. Say what you want in plain words:

> "Add a dark theme to the settings page, and have it reviewed."

The desk asks what you meant where it is unclear, gives the crew its orders, and tells you when the work is done. It runs the ship for you as well, so ask it for the rest the same way:

- "What is everyone working on?"
- "What did the dark theme cost?" The desk answers from `qd ledger --crews`, which shows each crew's turns, tokens, time and cost for every order, with the subject beside each order the desk sent.
- "Put the engineer on a stronger model."
- "The captain looks stuck. Start it fresh."

This is the way Quarterdeck's creator works.

From your terminal, `qd` sends a sentence to the desk as you and waits for its reply, including when you pipe input or run a script. Automated jobs name themselves with `qd post order --to desk --from ship` or `--from <name>`:

```sh
qd "find out why the date tests fail"
cat error.log | qd "fix this"
qd -t captain "review the last commit"   # to the captain instead of the desk
qd -n "rebuild the docs"                 # send it and don't wait
```

### Or use the commands

Anything the desk does for you, you can do yourself.

Bring the crew up, and down:

```sh
qd up      # start the service and the agents, each resuming its conversation
qd attach  # open the crew in this terminal; Ctrl-b d leaves it running
qd down    # end every agent and the service; qd down captain ends one
```

Bring your office back, after the machine restarts for example, from the `quarterdeck` folder:

```sh
qd init                  # bring your office's desk up again
qd --ship office attach  # open your office
```

To act on one ship, name it: `qd --ship NAME status`, or `QD_SHIP=NAME qd status`. NAME is the ship's name exactly as `qd ls` shows it, upper and lower case included. To name a ship by its folder, write a path: `qd --ship ./folder status` for a folder where you stand.

From the same folder, run `qd --ship office down` to stop the office. This discards any unsent draft in the desk's input box. Running the block above again brings it back to the same conversation.

Give orders, and follow them:

```sh
qd post order --to captain "Build the thing. Report when its tests pass."
qd inbox --wait   # wait for the crew's next message to you, and print it
qd status         # every agent on one screen, then the open orders
qd watch captain  # one agent's activity, model, conversation record and input box
```

Change a seat, such as the engineer, which the ship file calls `engineering`. This is also where you change its model and effort:

```sh
qd set engineering effort=medium      # written to the ship file and committed
qd set engineering pool=claude        # move it to another plan it has declared
qd stop engineering                   # interrupt its turn, nothing more
qd restart engineering                # relaunch it in the same conversation
qd fresh engineering                  # a new conversation, with its brief and open messages
```

`qd restart <seat>` handles a missing or unconfirmed conversation differently depending on the seat.

- For a seat in a session you own, it refuses and prints the reason. If you choose to start a new conversation that carries the seat's handoff, use `qd fresh <seat>`.
- For a crew seat whose old program can still run, it prints the reason and the handoff order ID. The ship waits for the seat's report and an idle break before starting a new conversation. If the old program can no longer run, it tries to start a new conversation at once, without waiting for a handoff. It then prints one of three things: the reason it started one; that a changed launch, a previous handoff or another hold blocked the start; or that the start could not be confirmed.

See what it cost, and that all is well:

```sh
qd ledger --by order  # each order's turns, tokens and time, and its cost where known
qd doctor             # is this machine ready for the ship
qd check claude       # prove a harness live; spends a few turns
qd drill              # try to lose a message, on stand-in agents; spends nothing
```

The drill is the proof you can run yourself: it kills the service in the middle of a delivery and starts every agent fresh, and no message is lost.

Keep it up to date, from the `quarterdeck` folder:

```sh
git pull && qd sync    # bring your ship's copy of the code up to date
qd --ship office sync  # the same for your office
```

Every command that changes the ship says what it did, and every refusal says why and what would lift it. `qd --help` lists them all, and `--json` gives `status`, `watch` and `ledger` as JSON.

## Going further

A crew is plain text: a ship file that names the seats and their harnesses, and orders that say how the crew works. Change either, and the crew changes.

- [How it works](docs/DESIGN.md), and [why it is built this way](docs/DECISIONS.md)
- [The laws](docs/LAWS.md): each guarantee, and how to find the test that tries to break it
- [Harnesses](docs/HARNESSES.md): each one, what it runs on, and what has been proven
- [Accounts, keys and failover](docs/ACCOUNTS.md)
- [What it costs](docs/COST.md)
- [Ship templates](docs/SHIPS.md): a forum, a shuttle, and writing your own
- [The crew that builds Quarterdeck](docs/CREW.md): a captain, workers, a tester who signs off on the exact tested commit, and a public record of graded work
- [Questions people ask](docs/FAQ.md)

## Free and open source

Quarterdeck is MIT-licensed. It is designed and directed by one person, [Tyler Dwyer](https://tylerdwyer.ca), and written mostly by its own agents. Every change passes the full test suite before it lands. Write to him at tyler@pinkai.ca.

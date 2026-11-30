# The recordings

## The README recording

### What happens

The recording's script types one command into a shell, one key at a time, then presses Enter. The shell sits in a disposable copy of a small log viewer.

```sh
qd "Move engineering to claude, then have it check in with remaining quota"
```

1. The desk, on Claude Code, passes the request to the captain as one order.
2. The captain, on Codex, runs `qd set engineer pool=claude`. The engineer is declared with two subscription choices, Codex first and Claude second. The service ends its Codex program and starts it on Claude Code, in a new conversation with its brief and its open messages. The command's own lines say so: `engineer moved to claude from codex`, `engineer down`, `engineer up`.
3. The captain orders the engineer to check in with its remaining quota.
4. The engineer runs `qd --json watch engineer | /demo/quota-checkin` once and reports the one line it prints.
5. The captain reports to the desk, and the desk replies in the shell, 27.2 seconds after Enter.

### What is real

The take uses Quarterdeck at commit `c4c7441c`. The crew has the shape of the default ship: a desk on Claude Code 2.1.331 with Sonnet 5.5 at medium effort, and a captain and an engineer on Codex 0.166.0 with GPT-6.2 Sol at low effort. One thing is added to the default ship's file: the engineer's second choice, the Claude subscription with Sonnet 5.5. The move is the framework's own: `qd set` asks the service, which relaunches the seat on its declared Claude choice.

Every figure on screen was the real plan's at that moment. After the move, the engineer's status line marks Claude as its plan and shows the used share of its seven-day allowance, and beside it the Codex plan's. The check-in and the replies give the share left. The check-in helper, made for this recording, takes from `qd --json watch engineer` only a complete, current reading of the engineer's own Claude plan (its five-hour window, or the seven-day window where the provider reports no five-hour one, as it did here) and prints 100% minus the used share; for anything else it prints that there is no current reading.

Before filming, the captain and the engineer each answered one question, "Stand by for orders", with the word "ready". Codex reports its allowance only in a turn's own record, so until every seat on Codex had taken a turn the ship had no reading of the Codex plan. The script then waited until the desk's status line showed a current figure for both plans, and checked both again just before the command was typed.

The three role cards carry a few lines written for the recording, as any ship's owner may write them. The desk passes such a request to the captain. The captain moves a seat with `qd set`, posts no acknowledgment, orders the check-in and reports in one sentence. The engineer runs the check-in helper. Claude Code's tips and the captain's Codex tips are turned off. The disposable desk was held to one inbox watch by a guard on its `qd` command, made for this recording.

Asciinema recorded the shell and the live `qd attach --follow --fit` view together in a 100-by-24 terminal. The viewer was 100 columns by 18 rows. The recorder waits briefly for a complete viewer frame before drawing it. The viewer's separate recording verified the frame contents.

### What was edited

The GIF is drawn by agg from the take's terminal recording, in the Dracula theme and Latin Modern Mono Light Cond, at twice the usual size: 1571 by 1188 pixels, font size 44. The README shows it 785 pixels wide. A 2-pixel grey edge shows it on dark pages. Idle pauses longer than 1.5 seconds are shortened, and window movements play at their recorded speed. Two still moments are lengthened so that they can be read: the result of the captain's `qd set`, to 3.5 seconds, and the captain's report, to 4.5. The loop begins on the finished command, held for one second; the typing is not shown. The final reply holds for 7 seconds. The editor blanks the time of day the programs print after turns, and keeps every allowance figure as drawn. The grey band Codex draws behind a message is recoloured to the theme's selection grey. The no-break space at Claude Code's prompt is drawn as a plain space. A pixel that did not change from the frame before is written as transparent, which makes the file smaller. The file keeps the renderer's own colours: every frame after the first decodes to its picture exactly, and in the first, which holds more colours than one GIF frame can, some letter edges differ by at most 2 levels in 255. The 177-frame GIF loops every 35.18 seconds.

The sections below are about earlier recordings.

## The 10 November README recording

An earlier README showed one run of a three-seat ship, made on 10 November 2026 with asciinema and shown at real speed, with three idle pauses shortened.

### What happens

1. The operator types one order to the captain and waits for the answer with `qd inbox --wait`.
2. The ship's service types the order into the captain's pane. The captain, on Claude Code, decides the interface and posts two orders: the code and its tests to the engineer, the documentation to the hand.
3. The engineer, on Codex, and the hand, on pi with a local model, work at the same time. Each reports when it is done.
4. The captain reads both reports, runs the tests, commits, and reports to the operator.
5. `qd inbox --wait` prints that report in the operator's terminal. The last command shows the commit the crew made.

By the ship's own clock, 38 seconds pass between the order and the report.

### What is real

Everything on screen was produced by the programs themselves, in one run from start to end.

- **The framework** is Quarterdeck at commit `bbb149f`, installed on its own for the recording.
- **The crew** is three seats on three providers:
  - `captain`: Claude Code 2.1.317 with Sonnet 5.5 at medium effort, on a subscription.
  - `engineer`: Codex 0.166.0 with GPT-6.1-Sol at low effort, on a subscription.
  - `hand`: pi 0.74.2 with Qwen 3.8 27B served by vLLM on the same machine, jailed with bubblewrap as every seat on an endpoint pool is.
- **The flow** is the framework's own. `qd post` stores each message; the service types it into its addressee's pane and confirms it from that program's record; the service's log shows each message delivered once.
- **The work** is real. The crew's commit changes three files in a toy project, 47 lines added and 2 removed, and its seven tests pass.

### The ship

One file declares the crew. Each seat has a tmux session of its own, so the recording can show any of them side by side.

```toml
[pools.claude]
provider = "claude"
config_dir = "~/.claude"         # the Claude Code sign-in on this machine, shared by one link

[pools.codex]
provider = "codex"
home = "~/.codex"                # the Codex sign-in on this machine

[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:8000/v1"    # a model served on this machine: no credential, no quota

[seats.captain]
session = "captain"
role = "captain"
harness = "claude"
pool = "claude"
model = "claude-sonnet-5-5"
effort = "medium"

[seats.engineer]
session = "engineer"
role = "engineering"
harness = "codex"
pool = "codex"
model = "gpt-6.1-sol"
effort = "low"

[seats.hand]
session = "hand"
role = "hand"
harness = "pi"
pool = "local"
model = "qwen3.8-27b"
effort = "medium"
```

Its standing orders, which the framework carries to every seat and does not read:

> - The operator's word reaches the captain as an order. The captain turns it into orders, one addressee each, and gives them together so the crew works in parallel.
> - Code and its tests go to the engineer. Documentation goes to the hand as an exact, mechanical task: the file, the section and the text to write.
> - Orders given together never wait on each other: the captain decides the interface first and writes it into each.
> - An order is open until its addressee reports on it. Report when the work is done, or when it cannot be done, and say which.
> - Workers change files and do not commit. When every report is in, the captain runs the tests once, reads the changes, commits them as one commit, and reports to the operator: what changed, the test result and the commit hash.
> - Short orders, short reports, no ceremony.

### What was arranged for the camera

- **The typing.** A script types the operator's three commands with tmux `send-keys`, at about a person's speed. They are the commands a person would type.
- **The view.** The same script reads the ship's post and the service's log and decides which seat is on screen. Each seat's pane is a read-only tmux client of that seat's real session. The caption bar and the pane titles are the viewer's own; the clock in the caption bar is the real time since the order was given.
- **A ship made for the recording.** The project is a toy, a small command that prints tide tables. The hand has a shorter role card than the framework's own, and the tips under Claude Code's spinner are turned off.
- **Paths.** The ship and the project sit under `/tmp`, so no path a program prints carries a user name.
- **One cut hides a defect.** A jailed seat cannot see the other seats' folders, so at this commit the hand's own `qd post report` ends its proof line by saying the captain is down and the report will be carried at the next `qd up`. That is wrong: the service delivered the report about a second later. The view leaves the hand's pane as its report is stored, so the line is on screen for under a tenth of a second.

### What was edited

1. The recording is cut where the recorder detaches.
2. One redaction: Claude Code's banner names the subscription's plan after the model and effort. Those characters are replaced by the same number of spaces.
3. Every stretch plays at real speed. Three pauses with nothing happening are shortened, by 1.6 seconds in all.
4. Six chapter markers and the terminal's colours are added to the file.

Nothing is spliced, reordered or sped up.

### What it spent

From the demo ship's own `qd ledger --by seat`:

| seat | turns | cached input | fresh input | written |
| --- | --- | --- | --- | --- |
| captain | 3 | 308,232 | 22 | 1,418 |
| engineer | 1 | at least 56,576 | at least 29,022 | at least 964 |
| hand | 1 | 0 | 22,715 | 1,242 |

The engineer's figures are lower bounds, as the ledger marks them: part of its turn was not measured.

## The recordings on the product page

The product page shows three recordings, one for each kind of ship. In each, one sentence is typed at the desk of an office. The desk passes it to a ship, the ship's crew does the work in its own programs, and the desk says what came of it. Each is one whole run on real programs and real models, recorded in a terminal with asciinema on 14 November 2026, on Quarterdeck at commit `0895228`. Nothing was typed into any agent's pane but that sentence.

Each recording can be watched in three views, Web, Portrait and Desktop: 112 by 46 characters, 80 by 71, and 225 by 63 with the office beside the ship. A view is a recording of its own run, made at that size, so the three views of one ship differ in what the crew said and did. Every recording is cut to between one minute and a little over three, and the page shows, at every moment, how many times faster or slower than recorded it is playing.

| Recording | The sentence typed | The ship | Its three runs |
| --- | --- | --- | --- |
| Flagship | "Have our flagship perform a roll call: name, provider, model and effort please" | A captain and a worker on Claude Code (Opus 5.5), an engineer on Codex (GPT-6.1 Sol), a worker on Antigravity (Gemini 4 Argon), and two helpers on pi with Qwen 3.8 served on the same machine. | About 70 seconds of work each, shown in about 65: almost all of it is the ship's own acts, which play as recorded. |
| Forum | "Use the forum to review the qd readme, with individual and combined reports in reviews folder" | A lead on Claude Code (Opus 5.5) and four reviewers, each alone: on Claude Code (Opus 5.5), Codex (GPT-6.1 Sol), Antigravity (Gemini 4 Argon) and pi (Qwen 3.8). | Between five and eight minutes of work each, shown in under two. The reviewers' own work plays up to twenty times faster. |
| Shuttle | "Have the shuttle make the headline glimmer when its last pink period is clicked" | A captain and a first officer on Claude Code (Opus 5.5) and an engineer on Codex (GPT-6.1 Sol). The work is a change to the product page itself, in a copy of its repository. | Web: seven minutes, a straight run, shown in a minute and a half. Portrait: thirteen minutes, sent back twice, shown in three. Desktop: thirteen minutes, the captain's review finds a fault and it goes back, shown in two and a quarter. |

The desk in every recording is Claude Code with Fable 5.2. The programs are Claude Code 2.1.317, Codex 0.166.0, Antigravity 1.5.9 and pi 0.79.0.

### What was arranged for the camera

- **The view.** A script decides which agents are open on the screen. An agent opens when a message is stored for it, and closes a few seconds after its turn ends. Each open agent's pane is a read-only tmux client of that agent's own window; a closed agent is its label and nothing else. The label under each pane, with the agent's name, its ship, its program and its model, is the camera's, and so are the pink rules. A change of view plays over a third of a second at most.
- **The typing.** The script types the sentence at the desk with tmux `send-keys`, at about a person's speed.
- **The line under each Claude Code pane** is the camera's own, drawn with the framework's code. It lists only the subscriptions the recording uses, with the share of each one's week that was used.
- **The project.** The ships work in a copy of this repository under `/tmp`, so that no path carries a user name. The copy has no `AGENTS.md` and no `CLAUDE.md`: with either there, pi prints a notice in its pane that the project is not trusted. So when the forum's reviewers call the README's link to `AGENTS.md` broken, that is true of the copy, not of this repository.
- **The crews.** The flagship and the shuttle are the `default` and the `shuttle` ship, with each seat's program and model chosen for the recording; the flagship has two workers and two helpers added. The forum is the `forum` ship with Antigravity in one reviewer's seat. Claude Code's and Codex's tips and recap lines are turned off, and Claude Code's own announcements are marked as seen.
- **The ships' orders.** Each ship carries a few orders written for the recording, as any ship's owner may write them: how a roll call is answered (each agent for itself, in one line of a given form, posted once); that a review is one page, and the combined report as well; that a small change to a page is checked once, in one browser, at two widths and in both themes, and lands on `main`; that the desk passes a request on as it was asked, and words one for the forum for a reviewer, with a last sentence for its lead.
- **A clean start.** Before a take every agent is started fresh, the shuttle's project is put back to its first commit, and the forum's earlier reviews are removed.
- **More than one take.** Each recording is one whole run, chosen from several. Takes were set aside when a helper on a local model filed the same answer many times, when a message could not be delivered, and when the desk began by speaking of an earlier run. The first two were faults in the framework, found by these recordings and since mended; the third was the camera's own.

### What was changed in the recordings

1. Each is cut where the recorder detaches, and its last frame is held for three seconds.
2. Blanks, each character replaced by a space: the user's name and the machine's, a path under the home folder, a mail address, and the name of the plan that Claude Code and Antigravity print beside the model. Every frame is checked for these after the cut.
3. The framework's own acts play as recorded. While the sentence is typed, when a message is stored, while it is typed into an agent's box and sent, and while the view changes, the recording plays at the speed it was recorded, from a little before the act to a little after it.
4. A message is held in its box. The ship submits a message about a sixth of a second after typing it. So that it can be seen there, the recording plays slower than recorded from the moment a message appears in an agent's box until the box is empty again: one second for one message, and a third of a second more for each further one.
5. The agents' own work plays faster. Between two acts the speed rises to ten times at most, to twenty on a stretch of several minutes, and is back at the recorded speed before the next act begins. A pause of under three seconds plays as recorded.
6. The speed never jumps. It eases from one value to the next, and the page shows it at the terminal's corner at every moment, to two places: 1.00 while the framework acts, more while the agents work, less while a message is held.
7. Chapter marks and the terminal's colours are added.

Nothing is spliced or reordered.

### What to know of what they show

- Each message typed into a pane ends with a line that names the reader's own inbox. Later versions leave it out.
- The desk's pane opens with the index of one earlier notice. The ship carried it into every fresh start of that desk: a fault these recordings found, since mended.
- The forum reviews the README as it stood that afternoon. What its four reviewers found was checked against the code the same day: it led to one mend in setup and to about twenty-five corrections in the README and the pages beside it. The README has them now.

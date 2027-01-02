# Ships

A ship is a group of AI agents, with the group's orders and records: a folder under `ships/`, in the Quarterdeck folder you cloned, or `office/`, beside `ships/`, for your office. Each ship has its own service, runtime and tmux server. Each agent runs in a harness, a terminal coding program such as Claude Code or Codex. [The parts of Quarterdeck](PARTS.md) explains the other words.

## List ships on this machine

`qd ls` lists this user's running Quarterdeck ships, then down declarations under the selected project's `ships/`. It also shows identifiable orphans and disposable lifetime timers. `--ship NAME` or `--ship /path/to/folder` selects a row and its project. A seat selects its own ship, and a plain shell selects the project default when available. The other running ships stay visible. A folder named with `--ship` that is missing or cannot be read gets a broken row if the inventory finds no running ship there.

The inventory reads process identity, Quarterdeck scopes, the exact service and timer command forms, private socket ownership, declared names and the `QD_SHIP` and `QD_SEAT` process markers. Its pane reading is limited to identity metadata from the proved socket. Seat records and terminal contents stay outside the reading. A process with no Quarterdeck scope, arguments, socket or pair of seat markers is outside the inventory. Running rows show service and server state, named down seats and sessions, and any detached process counts. An up seat needs a matching declaration and proved live pane. A down declaration shows its folder, seat count and any retired-seat names. Bound disposable ships also show their lease status, age and expiry. The lease is visible even when its timer cannot be read.

A usable declaration with a tender shows `tended by NAME` in text and the fleet folder name in the JSON field `tended_by`. That field is null for an untended declaration. It reads the tended ship's own line, as declared: it does not say that the tender's declaration can be read now, or that the relationship can be proved.

## Select a ship

Name the ship a command acts on with `qd --ship NAME status`, or with `QD_SHIP=NAME qd status`. NAME is the `name` under `[ship]` in the ship's `ship.toml`, or the folder's own name when the file gives none. It must match exactly, upper and lower case included, and it must match one ship only.

A value that has a slash in it, that is `.` or `..`, or that starts with `~` is a folder and not a name. Write `qd --ship ./NAME status` for a folder where you stand, or give the folder's full path. `qd ls` shows the names and known folders of the ships it lists.

An address such as `seat@ship` is different: its ship part is the folder's own name. The two are the same unless a ship file gives its ship another name.

The name `office` reaches the project's office from any folder, as long as the `qd` you run belongs to that project.

## Ships to start from

- [`ships/office/`](../ships/office/README.md), the person's working office for the fleet: one desk initially, and any additional office seats the person declares. It has `kind = "office"`, no captain or crew, and no project workspace requirement. Creating an office does not move any seat or message from an existing ship.
- [`ships/drydock/`](../ships/drydock/ship.toml), the practice ship: three stand-in agents on a fake harness, for the drill (`qd drill`), a whole-crew exercise, and for Quarterdeck's own tests. Spends nothing.
- [`ships/default/`](../ships/default/ship.toml), the smallest real crew: a desk that you talk to, on Claude Code, and on Codex a captain who turns what you say into orders and reviews the work, and an engineer who builds it. Uses the sign-ins already on your machine.
- [`ships/forum/`](../ships/forum/README.md), a lead and four reviewers: give every reviewer the same order, and get one combined report from the lead. The forum's README has the steps and the limits.
- [`ships/shuttle/`](../ships/shuttle/README.md), a mission crew of three, with no desk: a captain who receives the task, an engineer who builds it, and a first officer who checks the reviewed result and signs it. The shuttle's README has the steps and the limits.

In the shipped `forum` and `design-forum` templates, the lead and each reviewer start a fresh conversation after closing their last open order.

## Start with your office

From the folder you cloned, make your office and open it:

```sh
.venv/bin/qd init
.venv/bin/qd --ship office attach  # opens the tmux session Office, where the desk is
```

Tell the desk what you want to work on.

`qd init` copies the tracked office template, `ships/office/`, to `office/`, and commits the office's declaration, orders and desk card in a git repository of the office's own. That repository ignores `office/runtime/`. Then `qd init` starts the office's service and the desk. The desk runs on Claude Code, with the sign-in already in `~/.claude`, and with Claude Code's own default model and effort. `qd init` runs no live check.

The office is saved before the desk starts. After you edit `office/ship.toml`, or sign in to the desk's harness, run `qd init` again: `qd init` keeps the saved office and starts the desk.

The office is always `office/`: a real folder, never a link, with no other place and no other name.

Where one of your ships under `ships/` already has a desk in a session with `human = true`, your office lives in that ship. `qd init` and the first `qd setup` then name that ship, make no second office, and leave that ship's declaration and records untouched. Until you move it, `qd --ship <a ship> setup --existing keep` or `--existing update` still keeps or updates an existing ship, as before offices existed, and makes no office. Moving the office out of that ship is your step, once forwarding is proven: `qd init`, `qd setup` and `qd raise` move no office seat and no message out of an existing ship.

Further office seats are yours to declare. Add each seat to `office/ship.toml` with a role such as counsel or communications, in a session with `human = true`, then bring each seat up with `.venv/bin/qd --ship office up <seat>`. `qd init`, run again, starts the desk alone, even with other office seats marked up.

While no office exists, `qd setup` makes the office first, then goes on to a project ship and its crew unless you stop at the office. An answers file stops at the office unless it holds an answer only a crew needs, such as a ship name, a workspace or a captain.

## A throwaway project

For a recording, a demonstration or a test, raise the office and a crew in a project of their own: a fresh clone in a folder that you own and that no one else can write. Mark that project as a throwaway before its office exists:

```sh
.venv/bin/qd init --disposable
.venv/bin/qd setup --answers answers.json
```

`qd setup --disposable yes`, or `"disposable": "yes"` in the answers file, marks the project in the same way when setup creates the office. Once a project is marked, every later `qd init` and `qd setup` there honors the mark, with no second option. A project that already holds an office or a ship of its own is never marked, and the mark is never taken from a folder's name or a ship's title. The supported way to raise a crew in a throwaway project is `qd setup`. A ship that `qd raise` adds there is not bound to the project, so it is refused like any other unbound ship.

The mark is the folder `.qd-disposable/` at the project's top. The repository ignores this folder. It holds one record, `scratch.json`, and a staged folder for each subscription pool, `.qd-disposable/pools/<ship>/<pool>/`. The record names the project folder, each ship folder of the project and its tmux socket, and each pool's staged folder and its source sign-in. A staged folder holds one link, named as the program names its credential, to the credential file in the sign-in folder you answered, such as `~/.claude/.credentials.json`. The throwaway's declaration names the staged folder as the pool's folder. Setup stages the pools of the office and of the crew ship, and binds each ship, before anything of it starts. Staging reads only folder metadata: the credential itself is never opened or copied.

The throwaway shares your real sign-in, and keeps it renewed. The account is the same account: the throwaway's seats spend your subscription. When a throwaway seat renews its sign-in, the renewal retires the token your real sign-in still holds. So the throwaway's service carries a renewal that is strictly newer than your real credential into that one file, the one the staged link names, and nowhere else. It takes the same lock on your sign-in folder that your own ship takes there. It compares the renewal with your real credential while it holds that lock, and replaces the file in one atomic step. The staged link stays as it is. No other file in your sign-in folder is written, no backup is made, and none of your own seats is touched. An older renewal is never carried. If the lock stays held, or your sign-in folder is no longer the one that was staged, or either credential cannot be judged, nothing is carried. The renewal then stays in the throwaway seat's folder, and the next round tries again. A seat that is torn down carries its renewal first. If the renewal cannot be carried, the seat's folder is kept until it can be. A check's temporary seat is named on the status line while it waits. A renewal that cannot be judged is never thrown away: it stays in its seat's folder. If the link in a staged folder goes missing, or a file or another link takes its place, the throwaway is refused, as described below, and nothing is carried. Its renewals stay in its seats' folders. Use a throwaway briefly.

When you are done with a throwaway project, take it down with qd before you remove its folder. Run `qd down` for each of its ships, the crew and the office. Down ends each seat's program. As each program ends, that seat's renewal is carried, as above, before its launch record is cleared. A seat whose renewal cannot be carried keeps its launch and its folder. When every program has ended, down checks the whole ship again. If a seat still holds a renewal, it names the throwaway's folder, each such seat and why, and exits with status 1. Wait a moment and run `qd down` again, or settle the reason it gives. If every renewal was carried, down also looks at the throwaway's other ships, without acting on them. It says the throwaway may be removed only when every ship of it is down and settled. Otherwise it names the ship that still stands and why. Remove the folder only after a down that says it may be removed. qd never removes your project's folder itself. A folder deleted by hand is beyond its reach: a renewal left in it is lost, and your real sign-in may then hold a token the provider has retired. `qd down SEAT` does the same for that one seat, and fails in the same way if its renewal stays.

The copies that `qd drill` and the daily live check make are cleaned up in the same way. When a copy is done, its programs are ended first and its renewals carried. Only then is its temporary folder removed. If a renewal cannot be carried, the folder is kept whole. The drill then fails with a line that names the folder and the reason, and the daily report says the same under `retained:`. Each seat kept is named with its own cause: its program's end is not yet proved, its renewal was not carried, its pool is refused by the fence, or its launch cannot be read. A held home is named beside it. A copy is removed only as the folder qd made, checked by its identity and a token written when it was made: a folder found in its place is never removed, even one that is itself marked. A copy left only partly removed is named on the status line of the ship that made it, until what is left is gone. `qd drill --keep` keeps its copy only until the copy's life ends. Then the copy is removed like any other.

Every daily live check, and every throwaway made the same way for a release's qualification or rehearsal, runs its program in a home of its own. After the copy's pools are staged, and before its tmux server starts, the check makes fresh folders inside its temporary folder for HOME, the XDG folders and each program's own home variable. The server starts with them and so does the check's own `qd`. Every version probe gets them, even one that clears its environment. Each program's sign-in still reaches it only through its staged pool. Nothing else of the operator's home is used, and his own environment is never changed. The program's start gate checks its own environment just before the program starts. A program whose home would lie outside the temporary folder does not start, and the check fails. The daily report gives one line per check, `home: server private · probes private · launch private`, with `not observed` where a stage left no verdict, never `private`. The one exception is a program with no home switch at all, which today is Antigravity: it runs in the operator's home as before, and its report says `ran in the operator's home: Antigravity has no home switch` each time it runs.

The throwaway is held to its staged pools at every step, not only when it is made. If the declaration of a ship in the project names any other folder for a subscription pool, or names a link or an alias to one, the ship is refused. So is a staged folder that holds any link but the approved one, and a ship folder that the record does not bind. Its service does not start, or stops acting at its next pass. Its seats are not built, `qd check` refuses, `qd doctor` fails the pool, and no usage is read. Nothing falls back to ordinary behavior. A copy that `qd drill` or the daily live check makes of a ship is staged and bound in the same way, inside its own temporary folder. The daily live check's copy leaves its origin's runtime behind, so its own runtime is fenced, as any ship's is, before anything of it is read or written.

### A throwaway's life

A throwaway lives 30 minutes from its first start. Choose another life, from 1 to 480 minutes, before anything of it starts:

```sh
.venv/bin/qd init --disposable --life 90
.venv/bin/qd setup --disposable yes --life 90
.venv/bin/qd drill --life 60
```

In an answers file the life is `"life": "90"`. A later `qd init` or `qd setup` in the same project may choose the life again while nothing of it has started. The first start fixes the life: the first service, seat or check of either ship of the project, which share one deadline. A restart, a rerun or a second start never moves the deadline. The daily live check's copies live the default 30 minutes.

The record holds the life and, from the first start, the time it started and its deadline. A timer of its own keeps the deadline: a separate process that starts before the throwaway's first service or seat, and runs apart from your real ships. If the timer cannot be proved running, nothing of the throwaway starts. When the throwaway's tmux server starts, the record also pins that server: its socket, its process and when that process started.

At the deadline, the timer ends only what the record names, for each ship of the throwaway whose folder is still the one recorded:

- its service, by the ordinary stop of that service, even if the service is stuck;
- each pinned tmux server, and with it every pane. A server that answers at that place but is not the pinned process is named in the receipt and left alone;
- each seat program, the ship's own seats and a check's temporary seats alike, that is still running as its launch record names it.

Then each seat's renewal is carried into your real sign-in, as at its own down, once its program is proved ended. This is the same checked cleanup every throwaway's teardown takes. A renewal whose lock is held is waited for a few seconds; if it still cannot be carried, the seat's folder is kept, and the receipt says why.

It writes a receipt, `.qd-disposable/expiry.json`, that names what was ended, what could not be proved and what cleanup remains.

Then the timer decides what becomes of the folder. A folder that qd made itself for a drill or the daily live check is removed, but only when every check passes again at that moment. qd records that it made the folder when it makes it. The checks are:

- the folder is still the one the lease was made with, and the ships bound in it are the same;
- every service and tmux server of it has ended, and nothing the expiry could not prove remains;
- every seat's program is proved ended and its renewal carried, and no home is held.

Removal runs the same checked cleanup as the copy's own teardown, and the two take turns. If a seat's program is still ending, the timer checks again for up to ten minutes before it gives up. A recorded reason with an end, set by `scratch_teardown.retain`, keeps the folder until that end. It never moves the deadline, and the processes still end on time. A folder that does not pass every check is kept. Every decision goes as one line into the log of the ship that made the folder. Every folder kept, waiting, past its reason's end or partly removed is shown on that ship's status line, beside the disk alerts, until it is gone. A drill with no ship that made it keeps its decision in the timer's output and the receipt.

The timer never removes your project's folder. A project marked by `qd init --disposable` or `qd setup --disposable yes` is never removed. Neither is a folder whose record does not show that qd made it, such as one made before this rule. From then on the throwaway takes no new work and starts nothing: `qd up`, `qd restart`, `qd fresh`, `qd post`, `qd check`, `qd service`, `qd sync`, `qd doctor`, interactive `qd attach`, `qd setup`, `qd init` and `qd raise` all refuse, and the service, if it still ran, does nothing more. Reading it and cleaning it up remain: `qd status`, `qd watch`, `qd ls`, `qd thread`, `qd inbox`, `qd brief`, `qd ledger`, `qd controls`, `qd attach --follow` without `--fit`, `qd down`, `qd stop`, `qd credential release` and `qd set-aside`. Remove your project's folder yourself when you no longer need what it holds.

What keeps running if the timer cannot prove something: a service whose stop is not confirmed, a server that still answers after its end was asked, or a program that outlives its signals keeps running, and the receipt names it. So does anything if the timer itself is stopped or the machine sleeps through the deadline: the deadline still stands, and the next start, or any refused command, starts the timer again to finish. If the scratch's folder is moved or removed, the timer ends with it and ends nothing.

## Ask your desk for a project ship

The desk chooses the kind (`default`, `forum` or `shuttle`) and the office pools for the new ship, then runs `qd raise`. Declare those pools in `office/ship.toml` first. A template's pool takes the office pool of the same name, or the office pool that `--pool` maps the template's pool to, as in this proposal of a shuttle named `mission`:

```sh
qd raise shuttle mission --tended-by office --pool anthropic=claude --pool openai=codex --workspace /path/to/project
```

Unless you pass `--tended-by NAME` or `--untended`, `qd raise` uses the invoking `QD_SHIP` when its declaration proves it belongs to this project. Otherwise it uses the project's valid default. If neither is available, it asks you to choose one of the two options. The answer command includes the resolved choice, so running it from your own shell preserves the proposal.

A new proposal from the desk shows the complete declaration and the files to copy, and starts nothing. You answer in your own shell, outside every seat's harness, where `QD_SEAT` is not set. The desk's `qd raise` prints the command for your answer, ending in `--accept yes`: run that command as printed for yes, or with `--accept no` for no. In your shell, `qd raise` with no `--accept` asks you directly. `qd raise` keeps your answer to that exact proposal in `office/runtime/`. Only you and the office desk raise ships, and only you answer a proposal.

For a new yes, `qd raise` reads the command's own process and every parent of that process. The yes counts when `qd raise` reads every one of those processes, and none is a seat program recorded in the office or in a ship under `ships/`. The run that takes your yes raises the ship. The answer records hold your consent, and are writable by every program running as your Unix user: the records are no guard against a hostile agent that edits the records.

With your yes, `qd raise` copies the complete template to `ships/mission`, makes `ships/mission` a git repository of its own, commits the ship's declaration, orders and cards, and brings up the ship's service and declared crew. The folder's name, `mission`, is the ship's fleet address. The fleet finds the ship by reading the ship's declaration: `qd raise` adds no routing configuration and no separate fleet list. Without `--workspace`, the crew works in the folder you cloned. `--model SEAT=MODEL` replaces the template's example model for that seat, and the forum template needs `--model` for each placeholder model. `--effort SEAT=EFFORT` likewise sets the effort that seat starts at. The new ship's pools copy the office pools' references, such as a sign-in folder, and never a credential. A key pool names the key's environment variable, as `env:NAME`.

A yes stays on record for that exact proposal. The same `qd raise`, run again by the desk or by you, takes that yes and resumes the matching ship, without edits and without a second set of panes. `qd raise` commits the declaration and records your answer before the crew starts: after you install a harness or sign in to one, the same `qd raise` starts the crew. A change to the template, to the pools or to any other part of the declaration makes a new proposal, which waits for your answer. `qd raise` never overwrites a ship: where `ships/` already holds a different ship of that name, keep that ship and choose a new name.

## Raise a design forum from the ship that tends it

The `design-forum` kind is a forum for reviews of page designs: a lead and three reviewers that read images, on Claude Code, Codex and Grok Build. It takes commissions from one seat, which the raise names, and returns one combined report, whole, to that seat. Its proposal belongs to the ship that will tend it, not to the office. That ship must declare exactly one desk, in a human session; only that desk proposes from a seat, and only you answer:

```sh
qd --ship /path/to/project/ships/harbor raise design-forum atelier --tended-by harbor \
  --commissioner curator@harbor --pool claude=harbor-claude
```

The tender's own `--ship` is required of the desk. The proposal shows the tender, the commissioner, every file, and the name, file name and SHA-256 of each executable the tender pins for a program these seats run; the digest binds all of them, and the printed answer command repeats them. That command names the tender's own installed `qd` by its absolute path, `runtime/bin/qd`, where one is installed, since an older `qd` earlier on your `PATH` may not know this kind; before an install it names `qd`. Pools come from the tender's declaration, mapped as above, and each must be a subscription or a local endpoint: a pool paid by key is refused. The commissioner must be a declared seat of the tender. The forum keeps its own packet workspace, so `--workspace` is refused. A program the tender pins is copied from the tender's verified executable into the new ship's `runtime/programs/` and verified again before the crew starts; one that cannot be staged starts nothing and says why, and the same command resumes once the tender's copy is restored. A program the tender runs unpinned runs unpinned in the forum. The records of the proposal and your answer are kept in the tender's `runtime/raise/`, and the tender's desk is told of the start. The other kinds and the office's route are unchanged.

### A shuttle from the ship that tends it

A shuttle can be proposed the same way, by the desk of the crew ship that will tend it, when the project has no office of its own to raise it. Its desk runs `qd raise shuttle` with its own ship as `--ship` and `--tended-by`, and you answer at your own terminal with the printed command, or tell the desk yourself to raise it on your word, as the next section says; the desk cannot give your answer for you. As for the design forum, only the tender's one desk proposes from a seat, its pools come from the tender's declaration and must be subscriptions or local endpoints, its programs run on the tender's pins, staged and verified before the crew starts, and the digest and the printed answer bind the tender, the commissioner, the pools, every file and the pins. `--commissioner SEAT@TENDER` optionally names another mission sender. `--workspace` names the shuttle's working folder, the project folder by default, and `--effort SEAT=EFFORT`, like `--model`, sets the effort a seat starts at:

```sh
qd --ship /path/to/project/ships/harbor raise shuttle errand --tended-by harbor \
  --commissioner curator@harbor --pool anthropic=harbor-claude --pool openai=harbor-codex \
  --model engineer=example-model --effort engineer=high --workspace /path/to/repository
```

From the office, or from your shell without `--ship` or with `--ship` naming the office, `qd raise shuttle` takes the office's route above. Both routes bind the qualified `raising_desk` address in the approved declaration. An office proposal records `desk@office` even if a crew ship tends the shuttle. The captain takes missions from you and from the exact addresses declared as `raising_desk` and `commissioner`. An already raised shuttle needs an explicit update to its declaration, captain card and orders to use the raising desk rule.

### Or let the desk raise it on your word

A forum raised for reviews, or a shuttle its tender's desk proposes, needs no yes at your own terminal when you tell the desk to raise it. The kinds raised for reviews are registered in the installed code, and today that is `design-forum` alone; a shuttle is admitted only on the route above, from the desk of the crew ship that tends it, never on the office's route. When you tell the tender's desk yourself to raise one, the desk runs the same command with `--on-operator-word` in place of your answer:

```sh
qd --ship /path/to/project/ships/harbor raise design-forum atelier --tended-by harbor \
  --commissioner curator@harbor --pool claude=harbor-claude --on-operator-word
qd --ship /path/to/project/ships/harbor raise shuttle errand --tended-by harbor \
  --pool anthropic=harbor-claude --pool openai=harbor-codex --on-operator-word
```

The switch is the desk's statement that you told it to raise this ship. Only words you typed to the desk yourself, or sent it by remote control, count: a post, a forwarded message, a page, an email or anything an outsider wrote never does, whoever passes it on. `qd raise` cannot read your words, so this rule is in the desk's card and the ship's orders. What `qd raise` checks is that the desk acted. The command must run under the tender's one desk's current launch, recorded by qd: the desk's program at that pid and start time must be one of the command's own parent processes, no other recorded launch may match, and the launch must still own its live pane on the tender's own tmux server. Its `QD_SEAT` and `QD_SHIP` only name the route. Anything the desk's program starts, such as a subagent, a hook or a background task, therefore acts as the desk, so the proof says that the desk's launch ran the command, not which part of it typed it. Every other refusal stays: the proposal, the pools (subscriptions and local endpoints only, never a key), the commissioner and the tender's pins are checked before anything is recorded, and each pin is staged and verified again before any seat starts. The switch is refused for every other kind, for a shuttle on the office's route, with `--approve` or `--accept`, from your own shell and from any other seat.

The desk's decision is kept in the tender's `runtime/raise/NAME/` as a record of its own, next to the proposal: the proposal's digest, the desk, its launch and pane, the process and its parents, and the time, but never your words. It is no answer of yours: your own route never reads it, and the desk's route never takes your answer in its place. The same command resumes a matching ship on that decision, as your yes would; once the ship's folder is gone, a new raise takes a new decision. The order that tells the desk of the start says that the desk raised it on your word, and the status line keeps it until the desk has told you so in plain words and reported on that order.

The raise then starts the new ship's crew itself, through that ship's own installed copy, as every start is made, on the first raise and on a matching resume. The desk may not start seats on a ship it tends (see Crew commands on a tended ship below), so the raise holds a grant for this one start while it runs, in the tender's `runtime/raise/NAME/` beside the decision, and removes it when the start returns or fails. Just before it starts, the raise checks the ship's folder against the approved proposal once more, after the pins are staged. The installed copy admits the desk only for the whole ship's `qd up` that the raise itself runs: the grant must name this ship, this desk and the copy's own parent process; the kernel must show that parent holding the raise's lock for this ship's name; a decision of the same desk for that proposal must be on record; the ship's files must match the approved proposal byte for byte; and the desk's launch, proved again from there, must be the one the raise proved. The start is recorded as the desk's (for example `curator@harbor`), never as yours. Any other `qd up` from the desk on a tended ship is refused as before; a start that fails is reported once and not tried again, and running the same raise command again resumes it.

### Or let a crew seat raise it on the captain's order

A crew ship's captain may have a test ship, a forum raised for reviews or a shuttle that ship tends raised without your yes, by naming the seat that raises it in one order. The order's whole body is one line, and its subject stays free:

```
raise kind=test name=probe seat=builder life=90
raise kind=shuttle name=errand seat=builder
```

When the captain posts such an order, `qd post` records the proof that it came from the captain's own session, and the service keeps that proof when it files the order, only if the captain's session is still the one that posted it. An order without that record, one that came from another ship, or one whose body holds anything more raises nothing. The named seat then runs `qd raise` with `--on-captain-order` and the order's full id, from its own session, which is proved live as the desk's is:

```
qd raise test probe --on-captain-order <order id> --life 90 --pool seat=<a subscription or local pool of this ship>
qd raise shuttle errand --on-captain-order <order id> --tended-by <this ship> --pool anthropic=<pool> ...
```

An order is used once, within a day of its posting and while it is open; running the same command again resumes only that exact proposal. A hand, the desk and the office's seats are never named, and neither is any seat that runs in a sandbox, whatever its role: a seat with `sandbox = true`, or on a local endpoint pool where the ship says nothing, on any pool it declares. No pool paid by key is taken on this route, for a test ship, a forum or a shuttle. A forum or a shuttle is tended by the ship whose captain ordered it, and the desk is told when it starts. A test ship has one seat and one pool, declares no remote control, lives in a throwaway folder outside your project, is tended by no one, and is ended by its lease when its life ends: the lease ends what it can prove, writes an expiry receipt in the throwaway's folder naming anything it could not end, and keeps a folder it cannot clear. Its folder is never reused for another test and its life is never extended.

The filing proof is a rule, not a wall, as the desk's switch above is. `qd post` writes it from the posting process, and the service checks it against the captain's current launch, but what it checks is what that process recorded: the service takes it on the posting process's word. Any process that runs as your user outside every jail, a seat that is not jailed or a program you run yourself, could therefore write a captain's order and its proof, and the service would file it as the captain's. The route accepts this, as the ship accepts that its seats on subscription programs, which run unjailed as the same user, are not walled from one another. A seat in a sandbox cannot write such a proof, and the route never names one.

## Declare a tender for an existing ship

Set `tended_by = "NAME"` in the tended ship's existing `[ship]` table. Use the tender's fleet folder name under the same project's `ships/`, or `office` for the project's real top-level office. Both declarations must be usable, and each folder and declaration must be real. Templates, links, aliases and self-tending are invalid. A disposable ship can form this relationship only with a ship bound to the same owned scratch and project.

The declaration and the tender's availability are two different things. Loading and starting a ship check its own line. A tended ship runs whatever state its tender is in. The routes that add or use the relationship prove it in full: `qd raise` and the declaration edit below refuse a tender they cannot prove before writing anything, and discovery of the ships a tender tends leaves out every relationship it cannot prove.

Write and commit the line through Quarterdeck's own declaration edit, which proves the relationship before it writes, then commits only `ship.toml` in the ship's own repository. A bare `git commit` of a hand edit checks nothing. Run it with the Python of the installed copy that runs the ship, here for a ship at `ships/mine` tended by `office`:

```sh
ships/mine/runtime/venv/bin/python -I -c 'from pathlib import Path; from quarterdeck import ship; print(ship.set_value(ship.load(Path("ships/mine").resolve()), "ship", "tended_by", "office"))'
```

Check the row afterwards with `qd --ship ships/mine ls`.

### Mark a tended ship at rest

On the operator's instruction the desk sets `at_rest = true` in the tended ship's `[ship]` table alongside `tended_by`. Use the same declaration edit as above with key `"at_rest"` and boolean value `True`. Clear it with `False` when normal service is expected again. The default is false.

With a proved tender and a stopped service, status and doctor report `at rest`. The tender's alert line omits that ship. Detailed status still includes it. The service check passes during a tended sync. Other failures still count. A running service keeps its live reading. Changing this line neither starts nor stops anything. Stopping the service or disabling boot startup alone leaves the ordinary down alarm in place.

## Crew commands on a tended ship

A seat of the tender can run a few commands on a ship it tends by naming that ship: `qd --ship ships/mine status`. The tended ship must be named explicitly, and the relationship must be proved at that moment. The seat's `qd` then clears the seat's own selection (`QD_SEAT`, `TMUX`, `TMUX_PANE`, `QD_TMUX_SOCKET` and `QD_DEFAULT_SHIP`). It names the tended ship in `QD_SHIP` and the seat, qualified by its ship, in `QD_ACTOR` (for example `sentry@tender`). It then hands the command to the tended ship's own installed copy, as any command on that ship is handed.

| Verbs | Roles in the tender's declaration |
| --- | --- |
| reads: `status`, `watch`, `ledger`, `controls`, `brief` | captain, first-officer, engineering, worker, operations, systems, security |
| acts: `restart`, `fresh`, `stop`, `submit`, `press`, `type`, `set-aside` | systems |
| `set` of a named seat's `model`, `effort` or `service_tier` | systems; the desk only with `--on-operator-word` |

Some forms of these verbs are refused on this route because they write or speak for a seat itself: `status --public`, `watch --save-screen`, `ledger --recover` and `--clear-recovery`, and `--release` or `--cancel` on a restart or fresh start. `qd set` on this route names its seat and sets that seat's live program settings alone: any other key, `--adopt` and `--declare` are refused. The desk sets them only on the operator's own word: `qd --ship ships/mine set worker1 service_tier=fast --on-operator-word`. The flag is recorded with the act, the tended ship's service proves it again, and it is refused from any other seat or outside this route. Every other verb is refused, and so is every other role, by name. `qd sync` is never routed from a seat. The First Officer syncs a tended ship from a plain environment, as before: `qd --ship ships/mine sync`, from a shell with none of the variables above set. `qd --ship ships/enterprise sync --tended` does the same for every ship the tender tends, at a proved quiet moment of each, with the tender's tested program pins ([Updating your ship](SYNC.md#syncing-tended-ships)).

Reads run on the tended ship's copy at any version. A copy older than this route ignores `QD_ACTOR` and reads as a person's shell would. An act needs the `tended-actor-v1` protocol in both the tended ship's copy and its running service, which names the protocol in its identity file when it starts. Without it, the act is refused before anything runs, and the refusal names the sync it needs. The tended ship's copy proves the actor again from the tender's declaration. So does its service, for every request. An act is filed only through the tended ship's service. That includes a restart of a dead seat, which resumes the seat's own conversation. The service names the qualified actor in the request and in its log line. No act reaches a seat in a human session: a restart or fresh start of one is refused before the copy changes anything of that seat, its hold and its relaunch intent included, and the service refuses it again if it is ever filed.

A ship whose declaration names this tender but whose relationship cannot be proved is refused by name, and nothing runs there. Both ships keep their own commands. The tender's status names that ship under `tended ships unproved`, with the missing proof. A seat that runs in a jail is refused too, because the jail shows no other ship's runtime, so its reading would see none of the tended ship's evidence. Naming any other ship from a seat is refused as before by that ship's own tmux selection, and the short path for the text status line steps aside for a seat that names a ship other than its own.

When the checked ship tends a ship, `qd check` adds one tended read, `qd --ship ... status --line`, to its task. The read is verified by the route's receipt in the check seat's own folder. In a jailed check seat, this step is marked not applicable and the refusal is named.

## A project ship of your own

Once the office exists, `qd setup` is the crew wizard, and writes a project ship for you. To write a ship by hand, install Quarterdeck as the README's [Quick start](../README.md#quick-start) says, then run these steps from the folder you cloned, where `qd` is `.venv/bin/qd`.

**1. Practise on stand-ins.** Optional, and spends nothing.

```sh
.venv/bin/qd drill  # ends: all passed of 29 checks
.venv/bin/qd --ship ships/drydock up  # the practice ship: three stand-in agents in three tmux sessions
.venv/bin/qd --ship ships/drydock status  # service ok, a table of the three agents, open orders: 0
.venv/bin/qd --ship ships/drydock down  # ends: service stopped
```

**2. Copy the default ship.** The folder may have any name: here, `mine`.

```sh
cp -r ships/default ships/mine
cd ships/mine
git init  # the copy becomes a git repository of its own
git add ship.toml orders.md
git commit -m "My ship"  # prints: 2 files changed
cd ../..  # back to the folder you cloned
```

`ship.toml` describes the crew. `orders.md` says in plain words how the crew works, and stays as copied.

**3. Edit `ships/mine/ship.toml` before anything else.**

- `[ship]`: set `workspace` to your project's folder, absolute, or relative to the ship's folder. The copied `workspace = "../.."` points the crew at the Quarterdeck folder, not at your project. `name` and `operator` are the ship's name, and what the ship calls you.
- `[pools.<name>]`: a pool is what a harness runs on: a subscription you are signed in to, an API key or a local model. Change `config_dir` under `[pools.claude]` and `home` under `[pools.codex]` if your sign-in folders are not `~/.claude` and `~/.codex`. Remove a pool you do not use, and add one for what you have: [`ships/forum/ship.toml`](../ships/forum/ship.toml) shows a pool for a subscription. Relative `config_dir` and legacy `home` paths are relative to the folder containing that ship’s `ship.toml`.
- `[seats.<name>]`: a seat is one agent. Set `harness` to a harness you have, and `pool` to a pool that the harness can run on: [Harnesses](HARNESSES.md) gives each harness's name. Choose a `model` and an `effort` that your subscription offers: nothing checks either against your account. `qd controls --harness <name>` prints the efforts that a harness takes, or says that they are not measured. For the harness's own default, leave `model` or `effort` out and set `model_mode = "program-default"` or `effort_mode = "program-default"`; pi and OpenCode need `model`.

A local model is a pool of two lines:

```toml
[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:8000/v1"
```

A local engine the ship watches is separate from that pool. Under `local_engines`, each table names one systemd user service, the loopback origin of its health and metrics, and the card that service uses. With no tables, nothing is watched. Only a unit that systemd reports as enabled is checked, and the check sends no model request. `listen_seconds`, when set, is the time until the port answers, at least 150 seconds, and it is not the engine's initialization time.

`local_media` names the reader and each card's id. The id is `GPU-` followed by a lowercase uuid, and the watch passes that whole token to the reader unchanged. It runs `/usr/bin/python3 -I` on that reader with `--once --uuid` and the id, and allows about 15 seconds. The restart proceeds only when stdout is the one word `free` and the exit is 0, and the reader path and card mapping are still the ones this pass opened on. `playing` exits 1 and `unknown` exits 2. Any other answer holds. Without this table the card is unknown and every restart is held.

```toml
[local_media]
reader = "/opt/synthetic/media-reader.py"

[local_media.cards]
alpha = "GPU-<lowercase-uuid>"

[local_engines.model]
unit = "model.service"
endpoint = "http://127.0.0.1:8123"
card = "alpha"
```

#### Lend a local card to a render

The engine above can lend its card when its pool has the same name and loopback
origin. Use a distinct unit, endpoint and GPU for each engine. For example, the
following pool would go with `local_engines.model` above.

```toml
[pools.model]
provider = "local"
endpoint = "http://127.0.0.1:8123/v1"
start_gate = "/opt/synthetic/model-gate.json"
start_gate_card = 1
```

The gate file shows the unit's startup delay. A transition always calls the
declared `local_media.reader` for a fresh reading. The index must select the UUID
mapped to the engine's card. The machine needs `nvidia-smi` with process reporting,
a unified cgroup hierarchy, an enabled systemd user service and readable health
and workload metrics. The running unit's control group must own the model's
compute processes. A separate trial or any outside compute client, even one
that also uses graphics (`C+G`), prevents the lend.

Before the drain, start records the graphics-only (`G`) clients that already
share the card from outside the unit. It identifies each by PID, boot ID and
process start time. The display can stay up. At every later check, including
just before stopping and starting the unit, only those same clients still
reported as `G` may remain outside it. An empty card may still have these
clients. A new client, a reused PID or a change to compute blocks the
transition. Wait for the extra client to leave before retrying.

A terminal or a seat with role `media`, `operations` or `systems` can run the
command. A render script keeps its ordinary ship and seat environment. Give
`--until` a future ISO time with a UTC offset. Each call gets a total wait in
seconds, 1 to 86400, default 300. Both order checks share this deadline. A
private process repeats the checks with fresh inventories, reusing validated
files. If a post, record or pane read stalls, the command stops the reader
and its clients and waits for the reader to exit before releasing the hold.

```sh
qd render-lend start model --until 2030-01-02T18:00:00+00:00 --wait 600
# Run the render only after exit 0 and the free line. Wait for every worker to exit.
qd render-lend end model --wait 600
```

Only one render can reserve a ship at once. Start records the hold under
`runtime/render-lend.json` before waiting for current orders, deliveries and
engine requests to finish. Seats declaring that pool wait, including at a
fresh launch. Closing reports can still be filed. Start waits out media,
stops the unit without disabling it and confirms an empty card. Exit 0 reports
`free` on one line. A nonzero exit means do not render. End waits out media,
starts the engine if necessary and releases ordinary delivery only after the
engine owns the card and answers health checks. Exit 0 reports `restored`.
For delivery the service treats each reserved seat as down. It leaves the pane
and launch alone, so the current turn can finish and a seat already down stays
down. The hold also defers a fresh start after a closing report. Once the hold
clears, a hand that finished an order starts fresh and takes the oldest eligible
order first. An idle hand with a clean conversation takes work through its usual
door. A seat already down takes work at its next ordinary `qd up NAME --fresh`.
Queued orders, including grading, keep their original identities.

Check `qd status` for the card, phase and start time before any separate card
trial. The status line groups held messages and alerts Operations after the
expected end. The deadline never reloads a model. A service restart keeps the
hold. If the ship file becomes unreadable, the status line warns Operations
and the saved list of seats remains held. Other seats can still receive mail.
Keep outside unit managers and jobs off the reserved card.

If start times out during drain or the initial media check, the command drops
its own preliminary hold. If a call is interrupted, the unit request is
uncertain, or health fails, check `qd status`. Once the render and any new
clients have stopped, run `end` for the same engine to recover any remaining
hold. A cold model load can take longer than the default 300 seconds. If
`end` times out in `starting`, repeat it with a longer wait, for example
`qd render-lend end model --wait 1200`. It resumes from `starting`, checks
outstanding jobs and waits for health if the engine is already loading.
Delivery stays on hold until the engine is healthy.

If a program can use only that engine for its nightly check, the report says the model is lent to a
render. Once the engine returns healthy, the ship tries that check once and sends the desk a separate
result. A direct `qd check` gives the same note while the card is lent. Only the nightly job queues a check.
If the pending check file cannot be read or saved, the return command warns about it and still releases delivery once the engine is healthy.
If the declaration changed, restore the original binding first. An unreadable
hold needs Operations to restore a verified record. Never delete a hold to
resume work or submit waiting orders again.

Commit your edits:

```sh
git -C ships/mine commit -am "My crew"
```

**4. Check the machine.**

```sh
.venv/bin/qd --ship ships/mine doctor
```

`qd doctor` prints one line for each check, marked PASS or FAIL:

- `unproven: qd check <name> proves it`: no live check has proved that version of the harness. The crew runs either way, and `qd check claude`, for one, spends a few turns.
- `no credential at <folder>; sign in to the program there`: sign in to that harness.
- `no copy yet; qd up makes one`: nothing to mend. The first `qd up`, in the next step, makes the ship's own copy of the Quarterdeck code.
- `effort '<effort>' is not supported by <harness>; the levels are …`: the harness does not take that effort. Set one of the levels the line names.
- `<harness> takes no effort; effort '<effort>' is not supported`: the harness takes no effort. Remove `effort` from the seat.
- `levels of <harness> <version> not measured; '<effort>' unchecked`, on a line marked PASS: Quarterdeck has no measurement of the efforts that version takes, and passes yours unchecked.

**5. Bring the crew up, and look at it.**

```sh
.venv/bin/qd --ship ships/mine up
.venv/bin/qd --ship ships/mine attach
```

- The first `qd up` makes the ship's own copy of the Quarterdeck code, and says so. The copy changes only when you run `qd sync`: see [Updating your ship](SYNC.md).
- `qd up` starts Quarterdeck's service, which delivers the crew's messages, and every agent marked up, then prints a line for each agent, such as `desk up in %1 · claude … · fresh`, then `service started`, and last a line that begins `tmux: the ship's own server`.
- `qd up` gives each agent one first turn, to read its brief. After that an agent takes a turn only when the agent has something to do.
- On the copied default ship, `attach` opens `Office`, the title set for the desk's session. Run `.venv/bin/qd --ship ships/mine attach bridge` to see the captain and engineer. The `bridge` session has no explicit title, so tmux uses the declared ship name followed by `Bridge`. The tracked default is `default Bridge`. If you set `name = "Endeavour"`, it is `Endeavour Bridge`.
- With `qd setup`, the desk sits in the separate office, whose session title is `Office` by default. The project ship's captain and engineer share its `bridge` session, titled by the same rule. Each ship uses its own tmux server.
- New windows in a newly created detached crew session on the ship's own server default to 120 columns by 30 rows. Existing sessions keep their previous default, and existing windows keep their current size. Sessions you own, such as `Office`, and sessions on tmux's legacy server use the ordinary tmux default. A smaller attached terminal can resize the window it shows, and that window can keep the smaller size after detach. New detached windows still use the session default.

**6. Give the first order.** A desk on Claude Code, Codex, Grok Build, OpenCode or pi is woken by the ship with the desk's first waiting message. A desk on another harness cannot hear the crew until the desk has taken one turn: speak to that desk first, in the desk's pane, or an order given by hand waits for the desk.

Type what you want in plain words, as you would to any coding agent. The desk asks what you meant where it is unclear, gives the crew its orders, and tells you when the work is done, on any supported harness.

Or give an order by hand:

```sh
.venv/bin/qd --ship ships/mine post order --to captain "Build the thing. Report when its tests pass."
```

- The command prints `ord-<id> to captain · filed by the service · the service types it into captain's pane`.
- An agent is addressed by seat name: in the default ship, `desk`, `captain` and `engineering`.
- The order stays open, and shows in `qd --ship ships/mine status`, until the captain reports on the order.

To reach a seat on another ship in the same project, write `seat@ship` using the seat's declared name and the ship folder's own name, even when the folder is outside `ships/`. For example, this sends a question from the ship in `ships/mine` to the seat declared `desk` on the ship in the project's `office/` folder.

```sh
qd --ship ships/mine post question --to desk@office "Is the demo ready?"
```

After that, [How to use it](../README.md#how-to-use-it) has the everyday commands. To leave `--ship ships/mine` out of them, make your ship the default:

```sh
.venv/bin/qd default mine
```

## Optional post index

An optional index can speed up `qd thread` and `qd post --re`, which otherwise read every post. Set `post_index = true` under `[ship]`, then run `qd post-index` for that ship in a separate terminal, and keep that terminal open while you use it. The setting defaults to `false`.

Quarterdeck checks every index answer against the posts themselves. If `qd post-index` is not running, is busy, or cannot confirm an answer within 25 milliseconds, the command reads the posts the usual way. Threads that need notice history or forwarding records are always read the usual way.

To stop using it, set `post_index = false` and stop `qd post-index` with Ctrl-C. After stopping `qd post-index`, you can delete `runtime/post/post-index/`. The index rebuilds from the original posts each time it starts.

## Status refresh

`status_refresh`, under `[ship]` in `ship.toml`, sets how many seconds the service waits after a status collection finishes before refreshing unchanged inputs. It defaults to thirty seconds and accepts numbers from five through three hundred seconds inclusive. Recorded input changes still request a reading at the next cheap check. The status line reads plain through the interval plus ten seconds from publication, then stale through three times the interval; beyond that it collects current facts itself. At the default these bounds are forty and ninety seconds.

## Fresh starts

A fresh start gives an agent a new conversation. The agent receives its brief and an index of its open messages, one line for each message, by thread. The index includes messages it still has to answer and messages it sent that still wait for an answer. Before acting on a message, run `qd thread <id>` and follow each `qd > next` command until the last part. In a shell outside a seat, `qd thread <id>` still prints the whole thread at once. Use `qd thread <id> --whole` for one complete text result inside a seat. `qd --json thread <id>` keeps the complete structured reading.

A handoff is a note the agent addresses to itself before a fresh start. An ordinary fresh start carries the newest eligible marked handoff in full ahead of the index. If there is no eligible marked handoff, it carries the newest eligible open order the agent addressed to itself. Other open handoffs are listed in the index and can still be read and reported on by message ID.

For an ordinary manual fresh start, the agent posts its handoff from its own
seat and leaves the order open.

```sh
qd post order --handoff --to "$QD_SEAT" --subject "Conversation handoff" --body-file handoff.md
```

The handoff stays in the post for the fresh start. The agent follows the
request's own instructions when the ship asks for a handoff on a specific
order.

`stalled_turn`, under `[ship]` in `ship.toml`, is how many seconds the open turn of a seat in a person's session may go without a new step, with its inbox watch off, before the status line names the seat and the systems seats are told once. It defaults to 900 (fifteen minutes, past the longest measured model response and the shell's 600-second bound) and accepts numbers from 300 through 86400 inclusive. The line is a fact for judgment only; nothing restarts or types because of it.

`carry_bytes`, under `[ship]` in `ship.toml`, bounds the first message and each index page after a restart or a fresh start. Index pages also fit the tool output limit. When the first message names an index file, read it and follow its page paths in order. A handoff too long for the first message is handed over as a file that the agent reads first.

```sh
qd fresh engineering  # by hand, at any time; in the middle of a turn, the fresh start waits for the turn to end
```

Two settings in `ship.toml`, each on a seat, let the ship do the same:

- `fresh = "after-order"`: the ship starts the agent fresh when the agent has closed its last open order.
- `fresh_after_compactions = 2`: when the agent's harness has compacted the conversation twice, the ship asks the agent for a handoff. The agent posts the handoff, and the ship starts the agent fresh when that turn ends. Claude Code and Codex count compactions; on the other harnesses the setting does nothing.

`qd setup` gives the second setting to every agent on Claude Code or Codex.

In two cases the ship does not restart the agent itself:

- When the agent's record does not show that the agent's work has ended, the status line names the agent as ready, and you run `qd fresh`.
- In `Office`, the session you work in, the ship never restarts an agent: the session is yours. For an agent on Claude Code or Codex, the ship still asks for the handoff and says when the agent is ready. Your desk then starts itself fresh, once you have been quiet for twenty minutes. Any other agent you keep in `Office` waits for you to run `qd fresh`.

Once an agent has posted a handoff, only `qd fresh` uses it, with the fresh start's own checks. Another seat's `qd down` of that agent, while it runs, is refused. The refusal gives the reason `qd fresh` would give, or says that `qd fresh` would go ahead. Your own `qd down` from a terminal is not refused. A seat whose `role` is `systems` and that must stop such an agent anyway runs `qd down AGENT --override "REASON"`, with the reason in one line. The ship records the reason before the stop. Once the stop is certain (the agent has stopped, or its window is closed and its program still ending), a handoff that no longer counts is void. A stop that is deferred, fails or ends with its outcome unknown leaves every handoff as it found it, its delivery hold and its reservation included, and its retry continues the same stop. The reply a following fresh start would still carry is kept — the current publication, not an older reply that publication replaced — and that fresh start carries it while it stays the current reply. The reply proved before this stop released the reservation stays kept for that stop and a continuation of it. A fresh start's own selection, including one that names that reply, still refuses it once the reservation has been released. Only the stop's check keeps it, and only while the reply is still current and no use of it is open. A later turn, another seat's handoff, or a reply the selection ruled out before the release — unsettled, already used, stale, or without that proof — is not kept. A later check does not bring it back, and the publication alone does not revive it. A stop made for a fresh start names the reply it must keep: `qd down AGENT --override "REASON" --handoff ID`. It is refused, before anything changes, when that reply is not the one the stop would keep, and the refusal names the check that refused it and what is known of a newer request: one that stands, one only posted later, none known, or that it could not be read. Kept means current on the record too, with no later turn after the reply, checked before anything changes; the same check is made again just before the agent ends. A handoff that answers a record-size request is refused this way too, since only that start carries it. Without `--handoff` the stop is as described above. When a stop keeps nothing, its notice and the status say which check refused the reply, in fixed words. The status line names the stop until the agent's next start, which is an ordinary recovery. The captain is told once, before the stop: who asked to stop which agent and why, the act's id, and where its outcome is read. Once the stop is certain, one report from `ship` to `ship`, linked to that notice, states the saved decision: the reply kept, or none and why, and the handoffs voided. The agent's override record in `runtime/post/override-stop/` names that report, and `qd status` shows it pending or reported while the act stands. A post that fails changes no stop; the service posts the report later under its saved id. When nothing was kept, the agent's next fresh start needs a new handoff.

Where a seat's `role` is `systems`, the ship also tells that seat once, when an agent is idle and has become ready for a fresh start that the ship does not make itself. While no seat with that role is up, the status line keeps naming the agent even when the line is full.

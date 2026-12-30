# Updating your ship

Your ship, your crew of AI coding agents, runs its own copy of the Quarterdeck code, made at `qd setup`. That copy changes only when you run `qd sync`.

```sh
git pull  # get the latest Quarterdeck code into the folder you cloned
qd sync   # move your ship onto that code
```

- `qd sync --all` does the same for each of your ships under `ships/`, one after another, and stops at the first ship whose new copy fails its check. It leaves your office out: from the folder you cloned, `qd --ship office sync` does the same for the office.
- Typed in any folder, a `qd` command for a ship runs that ship's copy, so pulling or editing the cloned folder does not affect the running crew until you sync.
- Only committed code goes into the ship's copy: sync says when the cloned folder holds uncommitted changes, and leaves them out.

- `qd sync --tended` is the First Officer's sync of the ships this ship tends. It is run from a plain shell, with none of `QD_SEAT`, `QD_SHIP`, `TMUX`, `TMUX_PANE`, `QD_TMUX_SOCKET` or `QD_ACTOR` set, as `qd --ship ships/enterprise sync --tended`. See [Syncing tended ships](#syncing-tended-ships).

## What a sync does

1. Builds a new copy from the cloned folder's current commit, and downloads nothing. If the ship already runs that commit, sync says so and leaves the installed copy in place.
2. Checks the new copy before the ship moves: the copy has to start and list Quarterdeck's [laws](LAWS.md), which shows that the copy runs with all of its files.
3. Restarts the ship's service, the small program that delivers messages, on the new copy, in a second or two. Your agents are not touched: a [turn](PARTS.md) in progress goes on, and a message sent meanwhile is delivered afterwards.
4. Tells only an agent whose brief, the agent's standing instructions, has changed. The other agents spend no turn.

## Going back

```sh
qd doctor       # the commit your ship runs and since when, and the commit the ship ran before
qd sync --back  # return to the commit the ship ran before
```

`qd sync <commit>` takes the ship to any other commit.

A newer copy can leave records that an older one cannot read. Sync then refuses to go back to that older copy: the ship keeps the copy it runs, and its service is not stopped. It may note what it found in the ship's record of readable journals. It says which records the ship holds and what the older copy can read, and it names a recorded copy you can go back or forward to instead.

## If the new copy fails its check

Nothing changes. Your ship keeps running the old copy, and sync says why the new copy failed. You do not need to type anything to have a running ship again.

A ship's first copy is the exception. `qd setup` makes it, or the first `qd up` of a ship written by hand. If that first copy fails its check, the ship is left with no copy and nothing half-made: the command stops and says why. Fix what the message names, and run the command again.

## Syncing tended ships

`qd sync --tended` reads the commit this ship's own service runs, once: the service's acknowledged identity and the ship's copy record must agree. Then it takes each ship that names this one as its tender, and whose relationship is proved, on its own, one after another. It prints one line for this ship and one for each tended ship.

1. It proves a quiet moment from that ship's own evidence: no copy operation pending, and no request held by its service. Its own pin restarts are the exception, while proved unclaimed; one that is claimed, or whose claim is unknown, is work in flight. No group round may be open: a journal with no terminal notice is busy, and one whose notice is malformed or does not match its round is uncertain. Every seat with a live pane must have a closed turn, with a timed end after its latest input. Nothing may be queued in its program and no tool pending, every delivery to it must be confirmed, and its box must read empty and at rest. A seat is down, and so quiet, only by its launch record: no launch at all, or a launch whose checked pane is gone or dead and whose program has ended. A launch that cannot be read, that does not prove its pane, or that is an older launch with no saved process start while a process still runs under its pid, is uncertain. A review carried across turns is not something the framework can see. `--wait SECONDS`, at most 1200, waits that long for the moment. A ship that is busy, or whose quiet cannot be proved, is left as it is, and its line says why.

   When only the background tool state is unknown, this wait can also recognize the plain Codex 0.177.1 composer on a crew pane of 283 columns by 61 rows. The latest successful timed turn in this launch must cover the last input. Its reply must appear verbatim in the measured position above the empty composer, with the measured gap, standard status and footer. A count, terminal mention, activity or queue sign anywhere keeps the hold. The pane and process must still match after capture, outside any pane mode, with the same launch and unchanged retained record. This reading applies only to tended updates. It grants no delivery, restart or queue permission.

2. It installs the commit through the ordinary single-ship sync, with that sync's own compatibility check, lock and recovery. The installer asks for the quiet moment once more under its lock, before it starts the copy operation or stops anything. By then it may already have noted, in the ship's record of readable journals, what it found and the copies it proved.
3. It carries this ship's tested program pins for the programs the tended ship runs. A pin is carried only when this ship has a full `qd check` mark for that exact executable (its SHA-256) and one version. The executable is copied under the same name into the tended ship's `runtime/programs` and verified by its digest. A record of this ship's check goes beside it, and only then, at a quiet moment, is the tended ship's declaration changed and committed. The tended ship's doctor names the check as its tender's, never as its own. A pin with no such mark is named untested, and nothing changes. A file already in the tended ship under that name must verify, and is never replaced. Every step can be retried: running the command again goes on from what was done. A pin of the tended ship's own, for a program this ship has no tested pin of, is named and kept: nothing is selected or removed on uncertain evidence.

   Every run then compares each seat's saved launch with the tested pin of the program that launch actually runs. A seat already on the pin, or down, needs nothing: a down seat starts the pin at its next launch. A seat on another program, such as a fallback, is not disturbed. Any other seat gets one strict restart, filed with the tended ship's own service and bound to that seat's launch, the program and the pin's digest. A restart already waiting for the same is not filed twice, so a run that stopped partway is finished by the next one. The service applies it at that seat's own quiet moment, once no group round is open. The restart resumes the seat's conversation on that program, or does nothing: it never starts a new conversation. A pin the declaration has since replaced, a seat now on another program, and a seat already on the pin are answered and the request retired. Until a restart applies, the tended ship's status names why it waits, and this ship's status carries that reason with the ship's other alerts:
   - a seat in a human session waits for its person, who restarts it with `qd restart SEAT`;
   - a seat whose conversation would not continue waits: a hand, a screened pull request still in its home, a walled pool whose next choice runs another program, or a conversation not proved resumable;
   - a seat whose launch or quiet cannot be read waits, with the reason named.

   While a restart is still unclaimed, its status may offer `qd cancel ID`. Use its complete request ID.
4. It runs the tended ship's own doctor, on its own installed copy, and names its verdict. Each line also counts the tended ship's open orders and names the oldest. They are shown for information, and nothing waits for them.

A failure on one ship never stops the next, and a ship whose own evidence cannot be read is named in its own line. Each line ends `done` or `still to do`. The exit status is 0 only when every ship is on the commit, its pins are carried, current or kept, every seat is on its pin or down, and its doctor passed. It is 2 when a ship failed, and 1 otherwise.

This ship's private status, and its status line, name a tended ship running another commit. A ship proved older by git ancestry is named behind once it has been older for one continuous hour. This ship's own later syncs do not restart that hour while the ship stays older. A ship ahead, divergent, or of unproved ancestry has its own reading. An unreadable running copy and an unreadable installed copy are named apart.

## For maintainers

- A ship whose `ship.toml` says `code = "checkout"` under `[ship]` runs the cloned folder's code, as the practice ship, `ships/drydock`, does. On such a ship `qd sync` refuses, and says how to give the ship a copy of its own.
- What is installed beside the code, and packaging: [Packaging](PACKAGING.md).

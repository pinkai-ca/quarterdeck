# Design forum

A ship that reviews the design of web pages: one lead and three independent reviewers, on Claude Code, Codex and Grok
Build, each a model that reads images natively, since every review looks at stills. It takes commissions from one seat
of its tender, named at its raise, and returns one combined report, whole, to that seat.

It is raised, not copied, by the desk of the ship that will tend it, and approved by the person in their own shell:

```sh
qd --ship /path/to/project/ships/TENDER raise design-forum NAME --tended-by TENDER \
  --commissioner SEAT@TENDER --pool claude=TENDER_CLAUDE_POOL --pool codex=TENDER_CODEX_POOL --pool grok=TENDER_GROK_POOL
```

The tender must declare exactly one desk, in a human session; only that desk proposes from a seat, and only the
person answers, or the desk raises it with `--on-operator-word` in place of the answer when the person has told it
to themselves: that switch, its live proof of the desk's launch and its own record are in `docs/SHIPS.md`. The proposal names the commissioner, the tender, every file, each pool and each program pin it takes
from the tender. A pool must be a subscription or a local endpoint: a pool paid by key is refused. Where the tender
pins a program, the raise copies that exact executable into the new ship and verifies it before the crew starts; a
program the tender runs unpinned runs unpinned here too. `--model SEAT=MODEL` replaces a seat's model, for another
model that reads images.

The packet's form and what may never be in it are in `orders.md` and `work/README.md`. The commission is an order to
`lead@NAME` that names the packet folder and its commit. The lead checks its sender against the declaration's
`commissioner` before forwarding it, once, to the reviewers group; that check is the lead's card, not a fence on the post.

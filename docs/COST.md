# What it costs

Quarterdeck costs nothing itself. The agents spend your plans, keys or local compute, and Quarterdeck records every turn they take.

You choose model and effort for each seat during setup. You can change them later with the [seat commands](../README.md#or-use-the-commands).

## The ledger

Every turn is read from the program's own record and kept: which seat, which pool (a plan, a key or a local model), which order, the tokens (read from the cache, fresh, written to the cache, and written), how long it took, and its tool calls, where the record supplies them.

```sh
qd ledger              # each pool: reported allowance and measured key spend
qd ledger --by order   # each order: its turns, tokens and time
qd ledger --by seat    # each seat: its turns, tokens and time
qd ledger --crews      # from the office: each crew's orders (or --by seat), and their gaps
```

A cost in dollars is shown only where it is known, as on an API key with a price. A turn on a subscription has no dollar cost of its own, and the ledger never shows an unknown cost as zero. Where part of a turn could not be measured, the ledger marks the figure with a `+`: at least this much.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/ledger-dark.svg">
  <img src="assets/ledger-light.svg" alt="Ledger for the 38-second order of the 10 November README recording. The table below gives the same turn and token figures by seat." width="880">
</picture>

## One order, as an example

The order of the [10 November README recording](DEMO.md#what-it-spent), an earlier recording than the one the README shows now, as its own ledger showed it: 38 seconds and five turns across three seats.

| Seat | Turns | Cached input | Fresh input | Written |
| --- | ---: | ---: | ---: | ---: |
| Captain | 3 | 308,232 | 22 | 1,418 |
| Engineer | 1 | 56,576+ | 29,022+ | 964+ |
| Hand | 1 | 0 | 22,715 | 1,242 |

## The brakes

- A seat that reaches a plan's limit moves to the next eligible plan, key or local model on its list. It does not buy more.
- A key pool can carry a budget in the ship's file, such as `"200 USD/month"`. It is a local tally from the ledger; usage the ledger cannot price can still be charged by the provider.
- A long conversation can be started fresh at a natural break, so that it does not grow without end.
- Agents wake when a message arrives. None of them polls.
- Quarterdeck has no general cap on turns.

## A working crew's figures

The crew that builds Quarterdeck publishes what it uses on its [live dashboard](https://pinkai.ca/dashboard/).

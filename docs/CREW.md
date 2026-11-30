# The crew that builds Quarterdeck

Tyler Dwyer directs a crew of agents running on Quarterdeck. The desk hears his requests and sends the captain the orders that guide the work. The captain assigns each change. The engineer leads the workers and brings their finished branches to the captain.

## How a change lands

1. A worker builds the change, including its tests, on its own branch in a worktree under `work/`.
2. The captain reviews the change.
3. The First Officer runs the whole suite and signs the exact commit it passed on. A signature is a written report naming that commit. The First Officer can test a stack of reviewed changes together and sign them from that run.
4. On the captain’s order, the First Officer lands the signed change on `main`. GitHub runs the tests again on the tip pushed to it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/course-dark.svg">
  <img src="assets/course-light.svg" alt="The desk takes the request, the captain assigns it, a worker builds, the captain reviews, and the First Officer tests, signs and lands." width="880">
</picture>

Outside contributors send pull requests through GitHub. See [Contributing](../CONTRIBUTING.md) for the test tool and repository layout.

## The public record

A separate judge grades the crew’s changes. The [dashboard](https://pinkai.ca/dashboard/) shows the grades the crew publishes and its usage. Review, testing and signing govern when a change lands.

The [framework’s guarantees](LAWS.md) apply to every ship. The crew’s workflow comes from its own orders. See [Ship templates](SHIPS.md) for ways to organize yours.

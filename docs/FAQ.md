# Questions people ask

**How is this different from running agents in tmux myself?**
If you only want panes side by side, plain tmux is enough. Quarterdeck adds what a pane does not: it types each message into the right program and checks the program's own record that it arrived, it knows which agent is working and which is waiting, it records every turn, and it moves an agent to the next eligible pool you listed when one runs out.

**Why not Claude Code's own agent teams, or Codex's subagents?**
If you use one vendor, they may be all you need. Each runs that vendor's agents only. Quarterdeck puts different vendors' programs in one crew, each under your own sign-in, and you talk to all of them through one desk.

**Why type into the terminal programs, instead of using their headless modes or an API?**
Your subscription works in the vendor's own program, you can attach to any agent and watch or take over, and the conversation stays. The price is that Quarterdeck follows each program's versions, and holds rather than guesses when a program shows a screen it does not know. [Why it is built this way](DECISIONS.md).

**What happens if two agents edit the same file?**
Quarterdeck carries the messages; it does not manage branches. The default crew has one builder. How a bigger crew splits its work is up to its orders: the crew that builds Quarterdeck gives each change its own git worktree. [The crew that builds Quarterdeck](CREW.md).

**Who reads the code?**
Mainly the crew's agents read the code. The captain reviews every change, and the First Officer runs the whole suite and signs off on the exact commit before it lands. I rarely read it myself. When I have a question or a concern about the code, I ask my desk, and it reports the answer back to me. [The crew that builds Quarterdeck](CREW.md).

**Is moving between plans allowed by the vendors?**
Quarterdeck moves a seat only along a list you wrote. On a subscription it runs the vendor's own program under your sign-in. Each vendor's own words are on [Accounts, keys and failover](ACCOUNTS.md). Read them, and decide.

**Does it run on macOS or Windows?**
Not today. It reads Linux's `/proc` and uses bubblewrap, and it has not been tried elsewhere.

**Which programs does it drive?**
Claude Code, Codex, OpenCode and pi every day; Grok Build and Antigravity are proven but not in daily use. Gemini CLI, Cursor, Copilot, Amp and Aider are not supported. [Harnesses](HARNESSES.md).

**Does it send anything to you?**
No. [What the agents may do](../SECURITY.md) lists every address Quarterdeck itself contacts.

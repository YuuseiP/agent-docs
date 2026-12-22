# agent-docs

**Give your AI agent a memory that outlives the session.**

Switch sessions, models or tools and keep going. Where things stand, why they were decided and which traps were already hit: your agent knows before it says a word.

One command to set up · one file, zero dependencies · 98 tests · automatic in Claude Code, Codex and Antigravity, and usable by any tool that reads `AGENTS.md`

[中文](README.md) · [Reference (Chinese)](docs/REFERENCE.md) · [Install guide (Chinese)](INSTALL.md)

> CLI messages and generated templates are currently in Chinese.

## Measured on real projects

| | |
|---|---|
| **5.5%** | of all docs is read at session start, covering goals, progress, decisions and live git facts |
| **1.6%** | on the largest project: 515k characters of docs, 8k read at start |
| **537** | automatic doc snapshots across 17 real projects, each one restorable |
| **0** | dependencies: one Python file, copied into your project |

<sub>Measured on 2026-12-22 on the author's own 17 projects and 343 docs, in characters: context injected at session start ÷ total docs. 5.5% is the combined figure. Savings grow with the size of your docs; the median project is at 20%.</sub>

## Sound familiar?

| Without it | With it |
|---|---|
| You explain the project again in every new session | Current state, recent decisions and git facts are there from the start |
| Last week's decision gets reversed today | Decisions are append-only, and the latest 5 are in view at session start |
| Hundreds of lines are read to find one sentence | Table of contents first, then one section; whole-file reads are stopped once |
| Code moves on, docs stay three versions behind | Changed code but no docs? The agent is reminded before it finishes |
| An agent wrecks a doc that was never committed | Every passing check takes a snapshot; one command restores it |
| Moving from Claude Code to Codex means starting over | One set of docs, read by all of them |

## Why the work gets better

When an agent botches a task, the cause is often missing context rather than missing ability. agent-docs works on that:

1. **See the whole before touching a part.** Goals, milestones and constraints are in context every session.
2. **Spend context on the work.** Read only the section you need, with its place in the document attached.
3. **Verify, then say done.** "Test before delivery" is a project rule, with the verification commands next to it.
4. **Every session ends with a handoff.** The next step names the file to start from and what counts as finished.
5. **Hooks, not good intentions.** Injection, checks and commit guards run on their own.

## Set up in 30 seconds

Send this to your agent:

```
Follow https://raw.githubusercontent.com/YuuseiP/agent-docs/main/INSTALL.md and install the agent-docs-init skill into your own user-level skills directory.
```

Then, in any project:

```
Initialize the agent docs system
```

That's it. Requires Git and Python 3.9+.

## How it works

```mermaid
flowchart LR
  A[Start] -->|inject state, decisions, git facts| B[Work]
  B -->|toc / find / show one section| B
  B --> C[Finish]
  C -->|check docs| D{OK?}
  D -->|no| B
  D -->|yes| E[Snapshot]
  E -->|next session or another tool| A
```

Everything is plain Markdown, so nothing locks you in:

```
AGENTS.md                 entry point: rules and routing
docs/state/STATE.md       where things stand and what is next (60 lines at most)
docs/state/decisions.md   decisions, append-only
docs/meta/maintenance.md  what to record where
.agentdocs.git            snapshot history of the docs, local only
```

**Your repository stays clean by default.** Docs are kept out of the main git repo, and a pre-commit hook catches accidents. For a private repo that should carry its docs, run `track-docs on` once.

## Supported tools

| Tool | Reads rules | Injected at start | Stops whole-file reads | Check + snapshot at the end |
|---|:-:|:-:|:-:|:-:|
| Claude Code | ✓ | ✓ | ✓ | ✓ |
| Codex | ✓ | ✓ | ✓ | ✓ |
| Antigravity | ✓ | ✓ | ✓ | ✓ |
| Cursor, Copilot, Gemini CLI | ✓ | run `context` | | on commit |

In Codex, trust the project first, then trust the hooks in `/hooks`.

## FAQ

**Will it touch my existing config?** It adds its own entries only. Your hooks and your pre-commit are never overwritten.

**How do I turn it off?** `uninstall-hooks`. Later upgrades will not bring the hooks back, and the docs remain ordinary Markdown.

**Can I use it without hooks?** Yes. Run `context` when you start and `snapshot` when you finish.

---

If it helps, a star helps other people find it.

License: [MIT](LICENSE)

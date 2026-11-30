# TallyBadger agent guide

Before planning or implementing substantive work, read:

- [ARCH.md](ARCH.md): system shape, trust boundaries, main data flows.
- [STYLE.md](STYLE.md): coding standards, testing bar, definition of done, PR hygiene. `/code-review` reviews diffs against it.

Keep policy in those two files; this file is wiring only.

## Workflow

Work follows Matt Pocock's skills, vendored in [.agents/skills/](.agents/skills/) (see [UPSTREAM.md](.agents/skills/UPSTREAM.md)). Run `/ask-matt` to pick the right flow. The main flow is `/grill-with-docs` → `/to-spec` → `/to-tickets` → `/implement-spec` (or `/implement` per ticket), then human UAT and merge.

The skills were written for Claude Code. On Devin:

- "Call the Skill tool with X" means invoke skill `X`.
- A subagent with a fresh context window is a child Devin session; `/clear` means start a new session.
- A worktree per implementer means a child session on its own branch.

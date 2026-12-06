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

## Agent skills

### Issue tracker

GitHub Issues on `brettski74/TallyBadger`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Matt's five default labels, unchanged (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). Area labels such as `JOURNAL` and `CSV IMPORT` sit alongside them. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root, created lazily by `/domain-modeling`. See `docs/agents/domain.md`.

## Acceptance Testing

Acceptance testing requires a PR. Do not submit work to the human for acceptance testing without a PR for your work.
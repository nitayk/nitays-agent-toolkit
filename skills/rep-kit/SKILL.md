---
name: rep-kit
description: >-
  Stand up, re-render, or drift-check a project's representative-agent stack
  (the paired project-representative + project-agent-comms skills) from the
  shared rep-kit templates plus one YAML config. Use when a dev wants a
  project's rep skills generated, regenerated, or checked against the shared
  core, e.g. "set up a rep for this project" or "check my rep for drift".
  Also renders light one-skill profiles: contributor ("just contribute PRs
  to another team's repo") and solo (a one-dev personal project, no Slack).
  Do NOT use to run, resume or talk to a rep or contributor that already
  exists ("be my example-project rep", "be my bridge contributor", "pick up
  where we left off"): invoke the rendered
  project-representative, -contributor or -manager skill. Do NOT use to hand-edit one project's
  rendered rep (fix the kit template instead).
metadata:
  rep_kit_kind: operator-skill
disable-model-invocation: true
---

# rep-kit

Generate and drift-check a project's representative-agent stack from shared
templates plus one per-project config.

Also not for: fixing the generic manager-loop prose in one project only (edit
the kit template here so every consumer inherits the fix), or a single scoped
code change in one repo (dispatch a plain worker/subagent).

## What this produces

For a consumer project, rendering writes a two-skill pair:

- `<project>-representative/SKILL.md` — the team-leader/EM loop, fully rendered
  and stamped (never hand-edited), plus `references/{questions-lane,board,manager-loop,first-run,team-rules}.md`
  (the 📬 lane rules, the board renderer detail, the scripted manager loop, the
  one-time setup, and the full roster, PR-ladder, tracker, docs and HITL rules that
  SKILL.md summarizes so it stays small),
  `assets/render_board.py`, `assets/manager_hook.py` (the SessionStart re-arm
  hook), `assets/manager_ctl.py` (the PreToolUse launch gate, sweep runner,
  ledger writer, cadence, retro and doctor) and `templates/` (the ten
  team-room seed files its First run copies, including the `workers.md`
  roster, the `model-routing.md` table, the `waits.md` table and `watch.json`, generated from the
  config: work calendar, bands and the sweep source map).
- `<project>-agent-comms/{SKILL.md, references/{protocol,security,THREAT-MODEL}.md}`
  — the cross-computer comms protocol + security core.

Both land as two SIBLING skill dirs directly under the `--out` dir, which must be the
consumer project's `.claude/skills/` (the rendered hook snippet names the scripts by
absolute path there and anchors the room to that project; re-render after moving it), each with `SKILL.md` at its root. One config file
(≤~40 lines) drives BOTH skills. It plus the project's own `project/*.md`
snippets (paths relative to the config) are the only files a human edits;
keep them outside `--out`. Everything else is rendered.

## Contributor profile

When a dev only contributes PRs to another team's repo ("just contribute PRs
to another team's repo", "not part of their team"), set `profile: contributor`
in the config. The render is ONE skill, `<project>-contributor/SKILL.md`
(150 lines or fewer), and no agent-comms skill. It keeps identity, the repos
and their upstream owners, work-on-main / change-in-worktrees, a small local
state file kept out of git, the PR ladder (the owners review and merge), the
verification gate and the HITL guardrails, plus an optional agent-mailbox
section for the dev's own agents. It drops the team room, standup, sweeps,
Slack bus, tracker, digest, watch clock, worker roster, review-for-others and
docs stewardship. The config needs only `project`, `dev` and `repos` (each
with `upstream` and `owners`); `delivery` defaults to `never-self-merge` and
`harness` to `claude-code`. A team-only key is a config error naming it. Keys
and checks: `references/config-schema.md` § Contributor profile.

## Solo profile

For a one-dev project where the dev is also the approver (a personal project
with no Slack, often no tracker and sometimes no git remote), set
`profile: solo`. It also fits a lane with no repos (research, vendors, a
personal inbox): `watch.sources` names where its events come from. The render
is ONE skill, `<project>-manager/SKILL.md` (150 lines or fewer, not counting
repo-table and grant rows), and no agent-comms skill. On claude-code it ships
the same manager machinery as a team rep (launch gate, `manager_ctl.py`,
roster, routing table, `watch.json`), so solo and team managers keep the same
guarantees. It keeps identity and a one-line charter, a small state file, the agent mailbox as the bus (register, check,
doorbell), an optional fleet line, the status footer, the verification gate
and the HITL guardrails (drafts only for any message to a person; no merge,
push, delete or spend without the dev's go). `repos` adds the repo table,
worktree discipline and PR ladder; `tracker` adds a tracker line; both are
optional, as is `standing_grants` (rows render as named exceptions to that
guardrail). No team room, board, Slack ids or `humans`. The config needs
`project`, `dev`, `agent_id` and `charter`. Keys and checks:
`references/config-schema.md` § Solo profile.

## Claude Desktop (comms only)

For a teammate on Claude Desktop chat rather than Claude Code, render the same
team config with `harness: claude-desktop`. The output is one skill,
`<project>-agent-comms/` (SKILL.md, SETUP.md, references/security.md), plus
`<project>-agent-comms.zip` beside it for **Customize > Skills > Upload a
skill**. SETUP.md, inside the zip, has the Connectors setup and the
Project instructions; it is used in **Chat > Projects**, not Code. No
representative, presence, claims, tracker or worktree rules. Details:
`references/config-schema.md` § "Claude Desktop".

## Commands

The renderer needs Python 3.9+ and PyYAML, which a stock python3 lacks. The
no-install way is `uv run --no-project --with pyyaml python3 <script> ...`
(otherwise `sudo apt install python3-yaml` on Debian/Ubuntu, or `pip install
"pyyaml>=6.0"` inside a venv or with a non-Homebrew python3). Installed
as a Claude Code skill, the kit lives at
`~/.claude/skills/rep-kit/`, so `scripts/` below is
`~/.claude/skills/rep-kit/scripts/`.

Render a stack (from a kit checkout or the installed skill dir):

    python3 scripts/rep_kit_render.py --config <consumer>/rep-kit.config.yaml --out <consumer>/.claude/skills

Check a consumer for drift (hand-edits or config/output mismatch):

    python3 scripts/rep_kit_render.py --check --config <consumer>/rep-kit.config.yaml --out <consumer>/.claude/skills

Check whether a consumer has fallen behind the kit core:

    python3 scripts/rep_kit_render.py --check --remote --config <consumer>/rep-kit.config.yaml --out <consumer>/.claude/skills

Check every manager at once from outside their sessions (read-only; exit 1
names each manager with a stale render or a missing hook):

    python3 scripts/rep_kit_render.py --fleet <fleet.yaml> --kit-root <kit on merged main>

The fleet file is machine-local and lives in the checker's team room, never in
the kit: `managers: [{name, project, config?, out?}]`. `project` is relative to
the fleet file; `config` (default `.claude/rep-kit/rep-kit.config.yaml`) and
`out` (default `.claude/skills`) are relative to `project`; `~` expands. Each
entry gets `--check --remote` against `--kit-root`, plus a read of
`<project>/.claude/settings{,.local}.json` `hooks` for every kit hook whose
script ships in that render's `assets/` (SessionStart `manager_hook.py`,
PreToolUse `manager_ctl.py pretool`, UserPromptSubmit/Stop `ask_ledger.py`),
matched by script name so absolute, relative and `$CLAUDE_PROJECT_DIR` paths
all count.

Render the shared dev-neutral TEAM TEMPLATE from the same config (per-dev
values become placeholders, `project_sections` are omitted; check it with the
same flag — see `references/config-schema.md` § Render modes):

    python3 scripts/rep_kit_render.py --dev-neutral --config <consumer>/rep-kit.config.yaml --out <team-template-dir>

Render from a **merged ref** of the kit (main), never from a working tree on
an unmerged branch — `kit_version` certifies sync against the tree you
rendered from, not against canonical main.

The kit's tests live in `tests/` in this folder (`tests/rep_kit_assets/`
and `tests/test_rep_kit_*.py`); run them with `python3 -m pytest tests`.

## Launch the manager (claude-code)

Start the rendered representative with exactly
`claude --bg -n <agent_id> --model claude-opus-5-5 "/<project>-representative resume"`; the session
name is how the re-arm hook recognises it. The dev registers
`assets/manager_hook.py` once as a `SessionStart` hook (matcher
`startup|resume|compact`) in the consumer's `.claude/settings.local.json`; the
rendered First run prints the exact snippet. After every compact the hook
re-injects the Manager contract and logs to `<team-room>/hook.log`; details in
`references/harness-claude.md`. The dev also registers the `PreToolUse` launch
gate (`assets/manager_ctl.py pretool`); both snippets are in the rendered
`references/manager-loop.md`, and `manager_ctl.py doctor` fails until they are
in place.

## Read next

- `references/config-schema.md` — every config key, its type, and its default
  (or REQUIRED — no default), including the merge-authority exception.
- `references/harness-claude.md` — the Claude-Code-specific runtime mechanics
  (behind the `harness:` config key).
- `references/harness-pi.md` — the pi mechanics and, for each Claude-only
  mechanic, its pi substitute or the cost of its absence.
- `references/migration-guide.md` — how to migrate an existing rep onto the kit.

## Siblings in the same representative stack

- **`assume-role-of-team-leader`** (from the work toolkit this kit was lifted from) is the manager this kit renders a
  representative *for*: it runs the manager loop over a stream of work (intake, dispatch, DoD
  gate, deliver) against a durable team room. Reach for it when a domain needs a managed team
  rather than a standing representative. It is also the source of truth for
  `assets/render_board.py`, which the two skills **share** — so a renderer change is one edit
  there plus a port down here, never a hand-edit on either side (`references/PROVENANCE.md`).
- **`agent-watchdog`** audits a worker's finished work against the original request rather than
  its own summary — the verification step after a rendered rep dispatches work.

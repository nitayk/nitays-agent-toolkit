# harness-pi — what the representative loop runs on under `harness: pi`

`harness: pi` targets the pi coding agent (`@earendil-works/pi-coding-agent`),
including any harness wrapper around it. Both read the same skill
directories, so one config value covers both (D1/D3).

pi discovers skills in `~/.pi/agent/skills/`, `<cwd>/.pi/skills/`,
`~/.agents/skills/` and `.agents/skills/` in `cwd` and its ancestors. It does
**not** read user-scope `~/.claude/skills/`. A representative rendered into
`~/.claude/skills/` is invisible to every pi session — which is why
`rep_setup.py --harness pi` will write to `~/.pi/agent/skills/` once
enterprise-ai-workspace adds `--harness pi` (it is not on that repo's main
yet).

## Status vocabulary

Every row below carries one status, and the word means exactly this:

- **VERIFIED** — the substitute exists today and was checked at the pi version
  the harness pinned at the time of writing (0.87.1).
- **PARTIAL** — a mechanism exists but does not drop in: using it costs work
  this epic does not ship.
- **NONE** — there is no pi counterpart. The row says what you give up and
  what you would have to build.
- **UNVERIFIED** — a claim we have read but not confirmed three ways. Treat it
  as unproven.
- **PLANNED (Epic N)** — reserved for a substitute with an approved plan. No
  row uses it today: Epics 3 and 4 are named below as forward links, not as
  promises.

## Mechanic substitution table

| Mechanic (Claude Code) | What it does for the rep | pi substitute | Status |
|---|---|---|---|
| `/skill` self-invocation | The rep re-invokes its own skill by name mid-session | Native `/skill:name` protocol command, argument-passing, exposed over RPC | **VERIFIED** |
| `Stop` hook | Reprints the unread 📬 answers line after every turn | `agent_settled` / `session_shutdown` extension lifecycle events — reachable only from an extension, not from a config key | **PARTIAL** |
| `ScheduleWakeup` | Drives the adaptive watch clock between digests | None in-process. An external scheduler (cron / launchd / systemd) driving `pi --mode rpc` | **NONE** |
| `CronCreate` / `CronList` | Creates and inspects recurring jobs from inside the session | None. pi exposes no queryable scheduling object | **NONE** |
| `Agent` tool / agent-team | Spawns workers the rep dispatches to | None built in. The package ships a subagent *extension example* (`examples/extensions/subagent/`) that spawns child `pi` processes. The kit renders a delegation procedure instead: `run_workflow` / `run_adaptive_agent` runs when the session has them, otherwise inline work, one task at a time | **NONE** |

## `/skill` self-invocation — VERIFIED

pi exposes `/skill:<name>` as a protocol command that takes arguments, so the
rendered representative's "re-invoke yourself" instructions carry over
unchanged. Do not fall back to "open and re-read SKILL.md" language on pi.

## `Stop` hook — PARTIAL

`harness-claude.md` documents an optional `Stop` hook that runs
`render_board.py --unread` after every turn so the dev sees unread answers
without the rep remembering. pi's equivalents, `agent_settled` and
`session_shutdown`, are **extension lifecycle events**: reaching them means
writing and installing a pi extension, not setting a config key. Until that
extension exists, a pi representative leads each message with the
`--unread` line itself, exactly as the lane is specified to work without any
hook. The bridge is tracked as Epic 4 (stop hook bridge) in
the harness wrapper; this row updates when that epic ships.

## `ScheduleWakeup` — NONE

**What you give up.** The watch clock. The rendered skill's tight / normal /
quiet / dead bands describe a cadence that nothing on pi fires for you: pi's
invocation-mode architecture has no internal timers, so a session cannot
schedule its own next wake.

**What you would build.** An OS-level scheduler — `cron`, `launchd` or a
systemd timer — invoking `pi --mode rpc` on the band interval and sending the
same lean prompt `ScheduleWakeup` would have carried. That is a per-dev
machine-level setup, not something the kit renders. A harness-level
substitute is Epic 3 (scheduling); this row updates when that epic ships.

## `CronCreate` / `CronList` — NONE

**What you give up.** Self-service recurring jobs and the ability to ask "what
am I scheduled to do?" from inside the session.

**What you would build.** The same external scheduler as above. Note the
second loss: an OS crontab is not queryable from the session, so a pi rep
cannot list its own schedule and must not claim to.

## `Agent` tool / agent-team — NONE

**What you give up.** Worker dispatch. At 0.87.1 pi has no built-in sub-agent
or agent-team tool: the built-in set enumerated in the package's own
`docs/cli.md` is `read`, `bash`, `powershell`, `edit`, `write`, `grep`, `find`
and `ls` — nothing there dispatches a child agent, and nothing in core
exposes one under another name.

**What you would build.** Not from scratch. The package ships a working
subagent **extension example** at `examples/extensions/subagent/`:
`index.ts`, `agents.ts`, four agent definitions (scout, planner, reviewer,
worker) and workflow prompt templates. It runs each subagent as a separate
`pi` process, and its `agents.ts` imports `getAgentDir` and `CONFIG_DIR_NAME`
from the core package — so the agent-directory scaffolding is in core; what is
missing is the in-session dispatch primitive. Adopting it means writing,
installing and maintaining a pi extension on every dev's machine: the same
cost class as the `Stop`-hook row above, and out of scope for this epic. Read
the absence of built-in sub-agents as pi's shape — an extension point rather
than a core tool — not as a gap awaiting a release. The project's monorepo root
README (`github.com/earendil-works/pi`; not shipped in the npm package) says so
directly: "Pi ships with powerful defaults but skips features like sub-agents
and plan mode. Ask Pi to build what you want, or install a package that does it
your way."

**Consequence, enforced in code.** `rep_kit_render.py` raises `ConfigError`
for `harness: pi` combined with `worker_execution_model: agent-team` (K5):
pi has no built-in sub-agent tool. A pi representative renders in
`plain-subagent` mode, which the loader turns into the derived
`worker_mode: pi-delegation`, so no rendered sentence tells it to spawn an
`Agent`-tool subagent.

**What the rendered pi rep does instead.** The representative's "pi
delegation mode" section, its operating loop and the agent-comms "Delegates
the real work locally" bullet all render one procedure, chosen by what the
session's own tool list shows:

1. **Workflow tools.** A pi session launched through
   a harness wrapper with a workflow extension registers
   `run_workflow` (run any installed WTF workflow by name) and, when an
   adaptive-agent tier of `@wtf-workflows/agent` is installed,
   `run_adaptive_agent` (hand a task to an agent workflow). Both live in
   the harness extension, not in pi. The rep hands each worker charter to one of them and reads the
   run's result as the worker's report. A workflow run is not an in-session
   subagent: there is no `SendMessage` and no shared task tracking, so
   every dispatch is a row on the team room's `STATE.md` board.
2. **Inline, one task at a time.** With neither tool present, plain `pi`
   has no way to dispatch at all. The rep does the worker task itself:
   writes the charter into `standup.md`, does only that task, lands its
   artifact, then returns to the manager loop. This is the one rendered
   exception to "manager, never the executor", and the rep must say the
   work ran inline rather than claim a dispatch.

## Mailbox session id — VERIFIED (package source, 0.87.1)

The agent-comms mailbox setup has a pi rep launched as
`AGENT_MAILBOX_SESSION=pi-<agent_id> pi`, on the claim that every `bash`
call inherits pi's environment while an `export` inside one call is gone by
the next. Checked by reading the 0.87.1 npm package
(`npm pack @earendil-works/pi-coding-agent@0.87.1`), not in a live session:

- `dist/core/tools/bash.js:122-143` (`resolveSpawnContext`) builds each
  call's environment as `{ ...getShellEnv() }`, and
  `dist/utils/shell.js:115-126` (`getShellEnv`) returns
  `{ ...process.env, PATH }`: a variable set when pi launched reaches every
  call.
- `dist/core/tools/bash.js:50-53` spawns a fresh shell for every call with
  that environment, so nothing one call exports survives into the next.
- The `pi` bin (`dist/bundle/cli.js`) runs the bundled copy of the same
  code, `dist/bundle/chunks/chunk-OJP47DM6.js:1107`.

Limits. A pi extension that hands the bash tool its own `spawnHook` or
`operations` can change that environment; the workflow extension that a
harness wrapper loads was not checked. pi does export `PI_SESSION_ID` (and
`PI_SESSION_FILE`, `PI_PROVIDER`, `PI_MODEL`, `PI_REASONING_LEVEL`) into each
call by default (`dist/core/tools/bash.js:129-141`,
`docs/environment-variables.md`), but `mailbox.py` reads only
`AGENT_MAILBOX_SESSION` and `CLAUDE_CODE_SESSION_ID`, so `PI_SESSION_ID`
binds no mailbox identity.

## See also

- `references/harness-claude.md` — the same mechanics on Claude Code.
- `references/config-schema.md` — the `harness:` key and its enum.

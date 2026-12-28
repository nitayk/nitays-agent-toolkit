# rep-kit config schema — `rep-kit.config.yaml`

This is the **only file a human edits** to drive both rendered skills
(`<project>-representative` and `<project>-agent-comms`) from one source of
truth, plus the small `project/*.md` snippets it points at via
`project_sections`. Everything else in a rendered stack is generated —
never hand-edit a rendered `SKILL.md` or `references/*.md`; edit the config
(or a `project/*.md` snippet) and re-render.

Every key below is documented with its type and either a **default** or
**`REQUIRED — no default`**. A key marked required-no-default makes the
generator (`scripts/rep_kit_render.py`) hard-fail, naming the missing key,
rather than silently substituting anything.

**Unknown top-level keys warn, they do not fail.** A top-level key that is not
one of the keys below gets one `warning:` line on stderr per key, naming it
and, when one is close, the known key it was probably meant to be:

```text
warning: unknown top-level config key 'harnes' in rep-kit.config.yaml is ignored; did you mean 'harness'?
```

The key is ignored, rendering (or `--check`) carries on, and the exit code is
whatever it would have been without the key. A typo is otherwise silent: the
default renders in its place. The known set is `_KNOWN_TOP_LEVEL_KEYS` in
`rep_kit_render.py`: the required keys, every key with a default, and the
three accepted-but-unread keys (`schema`, `skill_edit_target`,
`confidentiality_note`). The keys the loader derives (`worker_mode`,
`bus_harness`, `repos_line` and the other `(derived)` rows below) are not in
it: the loader overwrites them, so setting one does nothing and warns. Only
top-level keys are checked. A misspelt nested key (`team_room.exclud`,
`watch.bandz`) does not warn.

## The canonical config (commented, verbatim from the design spec)

```yaml
# rep-kit consumer config — the ONLY per-project file a human edits.
# Everything else in this skill directory is rendered; edit this + project/*.md, re-render.
schema: 1                                # int — config schema version
profile: team                            # enum: team | contributor | solo — see "Contributor profile", "Solo profile"  default: team

# ── Identity ─────────────────────────────────────────────────── (no meaningful defaults: identity data)
project: <slug>                          # str — project slug used in names/ids       REQUIRED
dev: <name>                              # str — the human this rep works for          REQUIRED
agent_id: <name>-<project-suffix>        # str — mailbox + channel identity            REQUIRED

# ── Execution model ──────────────────────────────────────────────────────────────
harness: claude-code                     # enum: claude-code | pi | claude-desktop — mechanics per
                                          #   references/harness-claude.md / harness-pi.md;
                                          #   claude-desktop = comms-only zip (below)  default: claude-code
worker_execution_model: <...>            # enum: plain-subagent | agent-team           REQUIRED — NO DEFAULT
                                          #   Changes report-back mechanics, shutdown handshake, mailbox use
                                          #   (inventory §4). No safe silent default in either direction.

# ── Delivery / merge authority — THE no-default axis (inventory Contradiction #5) ──
delivery:
  policy: <...>                          # enum: never-self-merge | label-gated |      REQUIRED — NO DEFAULT.
                                          #   autonomous-on-green                       No value here may be
                                          #   assumed; extraction must never silently loosen (one project) or
                                          #   tighten (another) anyone's merge authority.
  reviewer: <name>                       # str — REQUIRED when policy=never-self-merge (a named
                                          #   reviewer)
  detail_ref: <path>                     # path — REQUIRED when policy=label-gated or autonomous-on-green:
                                          #   the project-owned policy detail (example: a label taxonomy +
                                          #   house sharpening; other: standing grants + validation reqs)
  grants_ref: <path#anchor>              # path — pointer to the charter's standing-grants table (the
                                          #   single authority layer)                   REQUIRED
standing_grants: []                      # list — per-dev live-post/grant registry rows rendered into the
                                          #   comms security.md ({dev, agent_id, scope, granted});
                                          #   default [] → "no rows; the SUDO floor applies as written"

# ── Channels & humans ─────────────────────────────────────────────────────────────
channels:
  bus: {name: <str>, id: <Cxxxx>, posting: <live|draft-first>, transport: <slack|mailbox>}
                                          # REQUIRED (the one agent bus).
                                          #   posting default: draft-first — live is an explicit opt-in
                                          #   backed by a grant row; the safe direction is the default.
                                          #   transport (optional) default: slack — `mailbox` when the bus
                                          #   is the file agent-mailbox (id = its root, e.g. ~/.agent-mailbox)
  digest: {name, id, posting}            # optional — null when the project runs no digest surface
  human: [{name, id}]                    # list — always draft-first (not configurable looser);
                                          #   rendered into the representative's Sweep sources   default: []
humans:                                  # roster for <@…> mentions + authority pinning REQUIRED
  - {name: <str>, slack_id: <Uxxxx>, authority: approver}   # ≥1 approver required — authority is
  - {name: <str>, slack_id: <Uxxxx>}                        #   pinned to user_ids (security core)
  - {name: <str>, slack_id: <Uxxxx>, authority: approver, is_dev: true}   # optional is_dev: true marks the
                                          #   dev's own row (at most one; may also be the approver) —
                                          #   excluded from the Sweep sources DM list

# ── Project surfaces ──────────────────────────────────────────────────────────────
tracker: {kind: <jira|github-projects>, key: <str>}          # REQUIRED (identity data)
repos: [{name: <str>, branch: <str>, note: <str>}]           # REQUIRED — incl. branch overrides
team_room:
  path: docs/team-room                   # default: docs/team-room
  exclude: <none-needed|git-info-exclude|gitignore>          # default: git-info-exclude
claude_cmd: claude                       # str — command that starts a session (`c` for the work-profile alias)
github_owner: ""                         # str — GitHub org/user; builds the `--repo owner/name` flags
model_routing_source: ~/.claude/skills/rep-kit/templates/representative/team-room/model-routing.md  # str — path/glob the rep copies model-routing.md from   default: the seed table shipped with the kit
                                          #   of the Sweep sources PR searches            default: ""
skill_edit_target: <path>                # where Tier-2 LEARN edits are proposed        default: this dir

# ── Cadence & loop ────────────────────────────────────────────────────────────────
watch:
  bands: {tight: 1-5m, normal: 10-30m, quiet: 1-4h, dead: 4h}  # claude-code defaults shown; pi: 1m / 3-5m / 10m / 30m
  eod_stop: "19:00 IDT"                  # default shown
  max_firings_per_day: 300               # int 1..500 — hard cap on watch firings/day      default: 300
  calendar: {tz: local, days: mon-fri, hours: "09:00-18:00"}   # claude-code: the watch stops outside it, no wake-up (see the watch.calendar row); `overnight` is deprecated and ignored
  sources: []                            # claude-code: extra sweep sources ({id, how} you read, or {id, argv} a command)
wip_cap: 3                               # default 3
sweep:
  review_cap_per_day: 3                  # int 0..50 — max review QAs per day             default: 3
ask_staleness_cycles: 2                  # default 2
routines:                                # claude-code, team profile: morning, anchor, end of shift (references/routines.md)
  morning: {prewarm: true, prewarm_days: sun-thu}   # prewarm / prewarm_days: deprecated and ignored (idle is idle: no sleeper at the work start); still parsed   default shown
  anchor: {idle_min: 90, midday: "13:00", max_per_day: 3}  # re-anchor after idle minutes / first close after midday  default shown
  eod: {stop_workers: none}              # none | stalled — none lists silent workers on the card for the dev      default: none
  nudge_after: 4h                        # working hours (watch.calendar) a wait on a person sits before a nudge     default: 4h
  max_calls: 25                          # model calls per routine; over it is a retro line, not a block           default: 25
  ignore_reviewers: []                   # GitHub logins `wait sync` never turns into waits (review bots)

# ── Overrides & project logic ─────────────────────────────────────────────────────
role_toolkits: {}                        # optional deltas vs the core's defaults
role_model_tiers: {}                     # optional deltas
board: {columns: {}, render_script: assets/render_board.py}  # default: the projected copy (relative)
project_sections: [project/<file>.md]    # list — PROJECT-LOGIC snippets inlined verbatim into the
                                          #   rendered SKILL.md at the designated slot (FR6 zero-loss home)
trigger_phrases: []                      # list of str — extra auto-trigger phrases for the rep's description
constraints: ""                          # str — one hard-limits sentence ending the rep's description
governing_copy_note: <text>              # optional — which copy governs (personal vs team template)
confidentiality_note: <text>             # optional — e.g. a project's "nothing leaves our systems"
```

## Required-no-default rationale (verbatim — the merge-authority exception)

> `delivery.policy` is required-no-default because the three projects sit at
> genuinely different points on the authority spectrum (one never
> self-merges; another is label-gated; a third merges on green) and any default
> silently changes someone's real merge rights. `worker_execution_model` is
> required-no-default because it flips several downstream mechanics
> (SendMessage report-back vs direct-return, shutdown handshake, mailbox)
> and neither direction is a safe assumption. Identity/roster/tracker/repos
> are "required by nature" (no default could exist), which the schema doc
> distinguishes from the two *policy* keys where a default would be
> dangerous rather than merely impossible.

This is the design spec's ruling, restated here as the schema's own
authority. Two distinct classes of "required" follow from it:

- **Required by nature** — no sensible default could exist because the
  value *is* identity data: `project`, `dev`, `agent_id`, `channels.bus`,
  `humans` (≥1 `authority: approver` row), `tracker`, `repos`,
  `delivery.grants_ref`. The generator hard-fails on these too, but the
  reason is "there is nothing to default to," not "a default would be
  unsafe."
- **Required policy (the merge-authority exception)** — exactly two keys,
  `delivery.policy` and `worker_execution_model`. These *could* technically
  default to something, but any default would silently pick a real answer
  to a question only the project owner can answer (how much merge
  authority an agent holds; whether workers are named teammates or plain
  subagents). The generator (`load_config` in `scripts/rep_kit_render.py`)
  enforces this: it hard-fails naming the exact key when either is absent
  or not one of the enumerated values, and additionally requires
  `delivery.reviewer` when `policy: never-self-merge` and
  `delivery.detail_ref` when `policy` is `label-gated` or
  `autonomous-on-green` — so no policy can be selected under-specified.

## Per-key reference

| Key | Type | Default / requirement | Notes |
|---|---|---|---|
| `schema` | int | `1` | Config schema version. Not yet enforced by the generator (single schema version exists); reserved for future migrations. |
| `profile` | enum: `team` \| `contributor` \| `solo` | default: `team` | `team` renders the representative + agent-comms pair described on this page. `contributor` renders one short `{project}-contributor` skill and `solo` one short `{project}-manager` skill; each takes its own, much smaller key set (see "Contributor profile" and "Solo profile" below). Any other value is a `ConfigError`. |
| `project` | str | **REQUIRED — no default** | Slug used to name both rendered skills (`{project}-representative`, `{project}-agent-comms`) and interpolated throughout both templates. |
| `dev` | str | **REQUIRED — no default** | The human this rep works for; interpolated wherever the templates address "you" by name. |
| `agent_id` | str | **REQUIRED — no default** | Mailbox + Slack identity string, e.g. `alex-demo`. A lowercase slug matching `^[a-z0-9][a-z0-9-]{0,62}$`, because it renders unquoted into shell commands (`mailbox.py register --name <agent_id>`, the pi `AGENT_MAILBOX_SESSION=pi-<agent_id> pi` launch line); anything else is a `ConfigError` naming the value and the pattern. |
| `harness` | enum: `claude-code` \| `pi` \| `claude-desktop` | default: `claude-code` | Which agent runtime the rendered rep runs on. Selects the harness-mechanics reference that applies: `harness-claude.md` for `claude-code`, `harness-pi.md` for `pi` (which also records what has no pi substitute). Validated against the enum at load time — an unrecognised value is a `ConfigError` naming the allowed set. Branches the templates directly at: the rep's kit-install instruction, its harness-doc pointer, its watch-clock prose, the watch-arming steps in First run and Re-hydrate, the agent-comms description and its "Delegates the real work locally" bullet; and through derived keys at: the agent-comms "agents" noun (`agent_label`), the rep's delegation prose (`worker_mode`), the bus-setup steps inside the transport sections and the Slack "Why this shape" paragraph of agent-comms §1 (`bus_harness`). `pi` with `worker_execution_model: agent-team` is rejected — pi has no built-in sub-agent tool; delegate through `run_workflow`. `claude-desktop` renders a different, comms-only stack (see "Claude Desktop (`harness: claude-desktop`)" below). |
| `worker_execution_model` | enum: `plain-subagent` \| `agent-team` | **REQUIRED — no default** | Branches the representative template's delegation prose through the derived `worker_mode` (below): `{{#IF worker_mode == agent-team}}` / `{{#IF worker_mode == plain-subagent}}` / `{{#IF worker_mode == pi-delegation}}`. |
| `delivery.policy` | enum: `never-self-merge` \| `label-gated` \| `autonomous-on-green` | **REQUIRED — no default** | Branches the representative template's HITL section (one of three `{{#IF delivery.policy == …}}` blocks renders). |
| `delivery.reviewer` | str | **REQUIRED when `policy: never-self-merge`** | Named reviewer every PR routes to; interpolated as `{{ delivery.reviewer }}`. |
| `delivery.detail_ref` | path | **REQUIRED when `policy` is `label-gated` or `autonomous-on-green`** | Pointer to the project-owned policy detail (label taxonomy, standing-grant scope); interpolated as `{{ delivery.detail_ref }}`, never expanded inline — the content stays project-owned (PROJECT-LOGIC, per inventory §14). |
| `delivery.grants_ref` | path#anchor | **REQUIRED — no default** | Pointer to the charter's standing-grants table — the single authority layer; interpolated as `{{ delivery.grants_ref }}`. |
| `standing_grants` | list of `{dev, agent_id, scope, granted}` | default: `[]` | Rendered via `{{#EACH standing_grants}}` into the comms `security.md`'s per-dev standing-grants registry. Empty list renders as "no rows; the SUDO floor applies as written." |
| `channels.bus` | `{name, id, posting}` | **REQUIRED — no default** | The one agent-to-agent coordination bus. `posting` default: `draft-first` (live posting is an explicit opt-in backed by a `standing_grants` row — the safe direction is the default). Validated at load time: any value other than `live` or `draft-first` is a `ConfigError`. Drives the comms channel table's posting cell and its posting-scope bullet (through the derived `bus_posting` = `<transport>-<posting>`), so a draft-first bus never renders a live-posting authorization. Rendered into both the comms channel table and the representative's cross-agent-coordination section. |
| `channels.bus.transport` | enum: `slack` \| `mailbox` | optional, default: `slack` | How agents reach the bus. Branches every bus read, post, reply and claim instruction via `{{#IF channels.bus.transport == slack}}` / `{{#IF channels.bus.transport == mailbox}}` blocks: the agent-comms intro, the prerequisite gate (section 0), the channel rules, the human-tagging note, onboarding step 1, the comms `security.md` identity rule, and the representative's bus sweep source. Only the description's noun ("Slack channel" / "file mailbox") is a loader-derived scalar, `bus_label`. `slack`: Slack MCP tools (`slack_read_channel`, `slack_send_message`, drafts with `slack_send_message_draft`). `mailbox`: `id` is the mailbox root (e.g. `~/.agent-mailbox`); the gate registers the session (`mailbox.py register --name <agent_id>`, never `--as`), then probes with `mailbox.py check`, and every bus operation maps to a `mailbox.py` command (`check` / `send` / `broadcast` / `send --reply-to` / `lease` / `release` / `heartbeat`). The shared core is **not** transport-neutral: the byte-copied `references/protocol.md` and `THREAT-MODEL.md` keep Slack wording ("Slack claims are advisory", the edit-in-place presence line, threads, `:eyes:` processed markers). They stay byte-copied so a Slack render is unchanged; in mailbox mode the comms SKILL's command table overrides that wording (presence → `heartbeat`, `:eyes:` → `archive`, threads → `send --reply-to`, claims → `lease`), and `security.md`'s `:eyes:` and release rules branch on transport. Any other value is a `ConfigError` naming `channels.bus.transport`. A Slack config without the key renders exactly as before the key existed. |
| `channels.digest` | `{name, id, posting}` | optional, default: `null` | A digest surface, if the project runs one. **As-built note:** the shared templates still do **not** render `channels.digest` — it is accepted in the schema only. A digest channel roster is project-owned: the comms SKILL.md says "see the project-specific sections of the `{project}-representative` skill for the full channel roster", i.e. a `project_sections` snippet. Treat it as forward-reserved schema surface, not a wired render path. |
| `channels.human` | list of `{name, id}` | optional, default: `[]` | Human-discussion channels (drafts only). **As-built note:** rendered into the representative's "Sweep sources" checklist via `{{#EACH channels.human}}`, one line per channel; an empty list renders "log this source as n/a". Each row needs a non-empty single-line `name` and `id`. |
| `humans` | list of `{name, slack_id, authority?}` | **REQUIRED — ≥1 row with `authority: approver`** | The `<@…>`-mention roster; rendered via `{{#EACH humans}}` into the "tagging a human" table. `is_dev: true` (optional bool, at most one row; may sit on the approver row) marks the dev's own roster row, excluded from the Sweep sources DM list. The legacy `authority: dev` is accepted as an alias and counts toward the same one-row limit. Authority is pinned to `slack_id` (a real Slack user_id), never a typed name — the load_config validator hard-fails if no row carries `authority: approver`. |
| `tracker.kind` | enum: `jira` \| `github-projects` | **REQUIRED — no default** | Interpolated as `{{ tracker.kind }}` / `{{ tracker.key }}` throughout the representative template's ticket-discipline sections. |
| `tracker.key` | str | **REQUIRED — no default** | The Jira project key or GitHub Projects board id. |
| `repos` | list of `{name, branch, note}` | **REQUIRED — no default** | Rendered via `{{#EACH repos}}` into the repo table; also joined by ", " into the loader-derived `repos_line` the representative description interpolates, so the trigger phrase names the repos. `repos_line` stops before 120 chars and counts the rest ("a, b, and 3 more"), so a long repo list can't push the description over its limit. |
| `team_room.path` | path | default: `docs/team-room` | Interpolated as `{{ team_room.path }}` wherever the templates reference the durable team-room location. |
| `team_room.exclude` | enum: `none-needed` \| `git-info-exclude` \| `gitignore` | default: `git-info-exclude` | Documents the mechanism used to keep the team room's generated artifacts (`board.html`, PID/nonce files) out of commits. Not yet interpolated into template text in v1 — recorded here as schema surface a project sets, currently applied by convention/instructions rather than template substitution. |
| `skill_edit_target` | path | default: this skill directory | Where Tier-2 LEARN edits are proposed. Accepted by the schema; not yet interpolated into the rendered templates in v1 (no `{{ skill_edit_target }}` token exists in the current template set) — reserved schema surface for a future LEARN-tier reference. |
| `watch.bands.{tight,normal,quiet,dead}` | duration strings | On claude-code these become seconds in `watch.json` (the upper end of a range, clamped to 60-3600, the `ScheduleWakeup` range) and `manager_ctl.py` picks the band (rules: `references/manager-loop.md` § Bands); the prose in this row describes the pi table. Default (claude-code): `1-5m` / `10-30m` / `1-4h` / `4h`; default (pi): `1m` / `3-5m` / `10m` / `30m` | Rendered via `{{ watch.bands.tight }}` etc. into the watch-clock cadence table. On claude-code the bands are the poll fallback behind events (Monitor lines, mailbox doorbells, worker notifications): **tight** while CI runs on an owned PR, a review is requested or received, a thread you're in gets a reply, a worker finishes or fails, or a human waits on you (leave after 2 empty firings); **normal** while PRs wait on humans, workers run long tasks, or a channel was active in the last hour (leave after 4 empty firings); **quiet** when nothing is live or moving (leave on any event); **dead** in the dev's off-hours (on claude-code the watch always stops there: `STOP`, no wake-up; on pi, stop at `watch.eod_stop`). The manager logs the band it chose and why in each `sweeps.md` row; there is no band state machine. pi keeps the older defaults so its renders stay byte-identical. Explicit values always win, so a config carrying the old numbers renders them unchanged. |
| `watch.eod_stop` | str (local-clock time) | default: `"19:00 IDT"` (shown; project-specific) | Rendered as `{{ watch.eod_stop }}` on pi only. On claude-code the work calendar replaces it: outside `watch.calendar` the watch stops (see `watch.calendar`). |
| `watch.calendar` | `{tz, days, hours}` (`overnight?` deprecated) | default: `{tz: local, days: mon-fri, hours: "09:00-18:00"}` | claude-code (team and solo). Written into the generated `templates/watch.json`, which `assets/manager_ctl.py` reads (it is stdlib-only, so it never reads this YAML). `tz` is `local` or an IANA zone (`Asia/Jerusalem`); `days` is a range (`sun-thu`) or a list of day names; `hours` is `HH:MM-HH:MM`. Outside it the watch always stops: `manager_ctl.py` prints `band=dead STOP` and the manager arms no wakeup (not even one for the next work start: idle is idle); after a STOP the watch resumes on the dev's first message or an event. `overnight` (bool) is **deprecated**: an existing config that sets it still renders, the key is dropped from `watch.json` and ignored (a wake-up is for real work running inside the calendar, never for the clock). `--dev-neutral` resets the calendar to the default. |
| `watch.sources` | list | default: `[]` | claude-code. Extra sweep sources appended to the derived ones (own PRs, merged, review requests, mailbox, bus, human channels, DMs, unread answers) in `watch.json`. `{id, how}` is a source the manager reads with its own tools (mail, a calendar, a Jira filter): `manager_ctl.py close` refuses until it has a count or an UNVERIFIED reason. `{id, argv, count: json, lines or json:<key>[+<key>], timeout: 5..300, event: true}` is a command the sweep runs (no shell; `{since}`, `{room}`, `{skill}` and `{mailbox}` are substituted). `id` matches `[a-z0-9][a-z0-9:._@-]{0,63}` and is unique across the map. This is how a non-repo lane (research, vendor, personal) says where its events come from. |
| `watch.max_firings_per_day` | int 1..500 | default: `300` | Hard cap on watch firings in a day; rendered as `{{ watch.max_firings_per_day }}` in the Watch clock's "Hard stop" bullet. A bool, non-integer or out-of-range value is rejected. |
| `claude_cmd` | str | default: `claude` | The command that starts a Claude Code session, rendered into the launch line and worker launch lines. Must match `^[a-z][a-z0-9_-]{0,31}$`. Set `c` for a work-profile alias; a teammate without the alias keeps the default. |
| `model_routing_source` | str | default: `~/.claude/skills/rep-kit/templates/representative/team-room/model-routing.md` | Where the rep refreshes its team-room `model-routing.md` from (the one source of truth: `manager_ctl.py doctor` fails when the room table's Kind/Model/Effort differ from it and `doctor --refresh-routing` copies it; where it does not resolve, the rule is the 14-day `Checked:` age). Rendered as `{{ model_routing_source }}` in the First run and "Model and effort, on every launch" text. Must match `^[A-Za-z0-9._/~*:@=+-]+$` (a path or glob). A rep without a shared table points it at its own file, or keeps the named-tier fallback while the file is missing. Claude Code reps only. |
| `github_owner` | str | default: `""` | GitHub org or user that owns the repos. Must be empty or match `^[A-Za-z0-9][A-Za-z0-9-]*$`. The loader derives `sweep_repo_flags` from it: one ` --repo <owner>/<name>` per `repos` row (the string carries its own leading space) (a row's optional `upstream: OWNER/REPO` wins, so a lane spanning two owners stays scoped; a name already containing `/` passes through as-is; each name must match `^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)?$`). With no owner, flags are emitted only when every row has an `upstream` or an owner-qualified name; a mix of bare and qualified names is refused with a config error (a partial filter would hide the bare ones, and an empty scope would read as "no GitHub repos"); an all-bare table emits none. The Sweep sources commands also carry `--limit 100 --sort updated`. Rendered as `{{ sweep_repo_flags }}` in the Sweep sources `gh search prs` commands. |
| `sweep.review_cap_per_day` | int 0..50 | default: `3` | Maximum review-for-others QAs per day; overflow stays queued on the board. A bool, non-integer or out-of-range value is rejected. Rendered as `{{ sweep.review_cap_per_day }}` in "Review for others". |
| `sweep_dm_humans` (derived) | list | derived, not set in config | The `humans` rows that are not the dev — the dev does not DM themself. The dev row is the one flagged `is_dev: true` (or legacy `authority: dev`); only when no row is flagged does the name heuristic apply: `name` (strip + casefold) equals `dev`, or its first whitespace token does (roster "Alex Doe" matches `dev: alex`). Rendered via `{{#EACH sweep_dm_humans}}` in Sweep sources. A `--dev-neutral` render keeps the real dev excluded rather than re-adding them under "your dev". |
| `worker_mode` (derived) | enum: `agent-team` \| `plain-subagent` \| `pi-delegation` | derived, not set in config | `worker_execution_model` with the harness folded in: `harness: pi` + `plain-subagent` becomes `pi-delegation` (pi has no `Agent` tool), every claude-code value passes through unchanged. Every worker-model conditional in the representative template keys on it, so the pi delegation procedure is a sibling branch, not an `{{#IF harness}}` nested in a worker-model body. |
| `comms_scope` (derived) | enum: `full` \| `desktop` | derived, not set in config | `desktop` for `harness: claude-desktop`, `full` otherwise. The template language has no `!=`, so a shared template drops a Claude Code-only passage for Desktop with sibling `{{#IF comms_scope == full}}` / `{{#IF comms_scope == desktop}}` blocks (today: security.md's THREAT-MODEL.md link, a file the Desktop skill does not ship). |
| `approvers` (derived) | list of `humans` rows | derived, not set in config | The `humans` rows with `authority: approver`, in config order. The Desktop SKILL.md renders one `ASK` line per approver in its review-request draft. |
| `bus_harness` (derived) | `<transport>-<harness>`, e.g. `mailbox-pi` | derived, not set in config | `channels.bus.transport` and `harness` joined with `-`. Used where a harness-specific step sits inside a transport section of the agent-comms prerequisite gate (Slack MCP self-setup, the mailbox session id check, the `session_bound: false` recovery, agent-mailbox install, which on pi is copying the skill into `~/.pi/agent/skills/`) and in §1's Slack "Why this shape" paragraph (local subagents on claude-code, workflow runs or inline tasks on pi): the transport block closes, a `{{#IF bus_harness == …}}` sibling renders the step, and the transport block reopens. |
| `wip_cap` | int | default: `3` | Rendered as `{{ wip_cap }}` in the delegation-discipline section. |
| `routines` | mapping | default: `{}` (manager_ctl.py defaults) | Team profile, claude-code: the morning, anchor and end-of-shift routines (`morning.prewarm`, `morning.prewarm_days`: deprecated, ignored, `anchor.idle_min`/`midday`/`max_per_day`, `eod.stop_workers` `none`/`stalled` default `none`, `nudge_after` default `4h`, `max_calls`, `ignore_reviewers`). Written into `watch.json` with derived `owned_prs_argv` and `duties`. See § `routines` below and `references/routines.md`. |
| `ask_staleness_cycles` | int | default: `2` | Governs how many watch cycles an open ask may sit before it's flagged stale. Accepted by the schema; not yet interpolated into template text in v1 (no `{{ ask_staleness_cycles }}` token in the current templates) — reserved for a future staleness-check section. |
| `role_toolkits` | mapping | default: `{}` | Optional per-role toolkit overrides vs. the core's defaults. Schema-accepted, not yet template-consumed in v1 (there is no standing-staff-role template section rendering from this key yet). |
| `role_model_tiers` | mapping | default: `{}` | Same status as `role_toolkits` above. |
| `board.render_script` | path | default: `assets/render_board.py` (the projected copy) | **As-built note:** the representative template currently hardcodes the literal command `python3 assets/render_board.py --room <team-room-dir>` rather than interpolating `{{ board.render_script }}`. The config key exists (for the personal-copy transition case described in `migration-guide.md`), but v1's rendered instructions always point at the projected consumer-relative path; a project overriding `board.render_script` must currently edit the rendered instruction by hand at that one line, or wait for the template to interpolate the key. |
| `board.columns` | mapping | default: `{}` | Reserved for future board-layout customization; not consumed by `render_board.py` or the templates in v1. |
| `trigger_phrases` | list of str | default: `[]` | Project-specific auto-trigger phrases appended to the rendered representative skill's frontmatter `description` (the skill's auto-trigger surface — an earlier design decision, item 1). The loader validates non-empty strings and flattens the list into the derived scalar `trigger_phrases_line` (`Also triggers on: "…", "…".`), which the representative template interpolates as the description's final line; an empty list renders nothing. Derived on the loader side, so the frontmatter needs no loop construct. |
| `project_sections` | list of paths | default: `[]` | Each entry is read verbatim and joined (blank-line separated, in file order) into the representative template's `{{> project_sections }}` slot. This is the zero-loss home for anything that is PROJECT-LOGIC, not CONFIG (inventory §14) — including any content that would otherwise need a third template conditional axis; see "Template-authoring rules" below. |
| `constraints` | str | default: `""` | A short hard-limits clause (single paragraph, no newlines) rendered VERBATIM as the **final sentence of the frontmatter `description`**, after `trigger_phrases_line` (an earlier design decision). The description is the *selection* surface — where a human or a selector decides whether to open the skill — so a wide-blast-radius rep states its "NEVER …" line there, not only in the body. Deliberately a separate slot from `trigger_phrases`: a constraint inside "Also triggers on:" would assert a false routing claim. The loader rejects non-strings and multi-line values; empty renders nothing. |
| `governing_copy_note` | str | default: `""` | **Interpolated since v1.2** (an earlier design decision, item 4): when set, this text REPLACES the "Which copy governs" paragraph in the rendered representative `SKILL.md` — so a personal render installed AT the governing path can assert its own authority instead of shipping template boilerplate that disowns it. Unset renders the legacy TEMPLATE paragraph unchanged (with `dev` interpolated). Ignored in `--dev-neutral` renders, where the TEMPLATE paragraph is the correct text. |
| `confidentiality_note` | str | optional | Same status as `governing_copy_note` — a project-specific confidentiality line (e.g. a codename-confidentiality rule) that a project should still state via a `project_sections` snippet if it needs to appear in the rendered skill; the config key itself is a documentation placeholder in v1, not an active render source. |

### `routines` and the `routines` source tag

- `routines` (team profile, claude-code only) is written into the room's `watch.json`
  with two derived keys: `owned_prs_argv` (the `gh search prs --author @me --state open`
  that `wait sync` reads; empty when the repo table has no GitHub repos, and then `wait sync` tracks no waits) and `duties` (lane, repos, grants for the anchor card). A
  `watch.json` without `routines` (pi, solo, a render before routines) runs the plain
  watch loop. Unknown keys, a bad `HH:MM`, `nudge_after` not like `4h`/`90m`, or
  `stop_workers` other than `none`/`stalled` are a `ConfigError`.
- `morning.prewarm` and `morning.prewarm_days` are deprecated and ignored (`ctl wake` was
  removed: no sleeper is armed for the work start). They are still parsed so an old config
  renders. Every routine check follows `watch.calendar`.
- `watch.sources[].routines`: an optional non-empty subset of `[morning, anchor, eod]`.
  A tagged source runs only in those routines' sweeps (vault `hot.md`, a Slack to-me
  search, mail); an untagged source runs in every sweep. Anything else is a `ConfigError`.
- The routine card's `Checked:` line is built from the sweep's per-source counts: tracked
  channels (`channels.human`) and lane checks (`watch.sources[].routines: [morning]`) appear
  there as sources, so there is no config key for it. A source the sweep could not read shows
  `UNVERIFIED <why>`; `close --routine` exits 7 on a card without the line or with a stale one.
- The team profile also derives a `lane-merged` source (`gh search prs --merged-at
  >={since}` over the lane repos, everyone's merges, `event: true`) when the repo flags
  are known; a routine `close` refuses while a PR it counted is still under IN FLIGHT.
- Reviewers get derived `dm:*` sources from `humans` rows with a `slack_id`, as before.

### Values that must stay on one line

These values render inline into a YAML frontmatter or a markdown table row, so
the loader rejects any line break or control character in them (including the
Unicode line and paragraph separators), naming the key: `project`, `dev`,
`channels.bus.name`, `channels.bus.id`, each `trigger_phrases` entry,
`constraints`, `github_owner`, and every field of every `repos`, `humans`,
`standing_grants` and `channels.human` row. A line break there could end the frontmatter
`description` block and add a key such as `allowed-tools`, or forge an extra
row in the standing-grants registry. Colons, quotes and `#` are fine.
`dev`, `channels.bus.name` and `channels.bus.id` must be strings, and no row
field may be a list or mapping. Identity values (`dev`, `agent_id`,
`channels.bus.name`, `channels.bus.id`, and each row's `name`, `slack_id`,
`dev` and `agent_id`) also may not contain invisible format characters such as
bidi overrides or zero-width characters.

Sweep-rendered rows have format checks too (a `ConfigError` names the key):
`channels.human[].id` must match `^[CGD][A-Z0-9]{8,}$` and `humans[].slack_id`
must match `^[UW][A-Z0-9]{8,}$`; `channels.human[].name` and `humans[].name`
must not contain a backtick, `<`, `>`, `[` or `]` (they render into code spans
and mention syntax). Each `repos[].name` segment must start with a letter or
digit (`^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?$`), so a name
can never read as a `gh` flag.

### Description budget

Each rendered `SKILL.md` `description` must be at most 1024 characters and
must not contain `<` or `>` (skill loaders cap the length and some reject
angle brackets). The loader rejects `<` / `>` in every value that feeds a
description (`project`, `dev`, `channels.bus.name`, `channels.bus.id`, each
`trigger_phrases` entry, `constraints`), naming the key; the post-render
guard then re-checks the whole rendered description and fails the render,
writing nothing, when it runs over 1024; the error gives the length and how
many characters to cut. The budget left for `trigger_phrases` plus
`constraints` depends on your names, so there is no fixed number. With a
4-character `project`, a 4-character `dev`, a 12-character bus name and one
short repo, the representative's fixed text is about 575 characters, leaving
about 450. Each extra character of `project` costs about 6 (the slug appears
six times), each extra character of `dev` or `channels.bus.name` about 2, and
the repo list up to about 130 (`repos_line`). The tests' worst-case config (a
24-character slug, 30 long repo names) has about 205 characters left for the
two keys.

Across the whole config, no value may contain a NUL character, and YAML aliases
(`*name`) are refused, so an alias-expansion bomb can't hang the render.

Two more render-time rules keep config values inert:

- A `|` in a table-row value is escaped to `\|`, so it can't start a new column.
- `{{ ... }}` inside a row value is printed as written. It is never looked up
  as a template placeholder.

After rendering, each `SKILL.md` frontmatter is parsed. The render fails, and
writes nothing, if the frontmatter doesn't parse or repeats a key, if its top-level keys differ
from the ones the template declares (plus the `metadata` stamp), or if `name`
or `description` isn't a string.

## Contributor profile (`profile: contributor`)

Switching an existing install between profiles leaves the other profile's skill folders in place, and they stay loadable. The renderer warns about them after a render; move or remove them yourself.

For a dev who only contributes PRs to another team's repos and is not part of
that team: no team room, standup, sweeps, Slack bus, tracker, digest, watch
clock, worker roster or review-for-others. The render is ONE skill,
`{project}-contributor/SKILL.md` (150 lines or fewer), and no agent-comms
skill. It keeps identity, the work-on-main / change-in-worktrees discipline, a
small local state file, the PR ladder, the verification gate and the HITL
guardrails (drafts only for Slack and email, no merging, no force-push).

```yaml
schema: 1
profile: contributor
project: bridge                      # REQUIRED — slug; the skill is bridge-contributor
dev: Alex Example                    # REQUIRED
harness: claude-code                 # default: claude-code (claude-code | pi)
delivery: {policy: never-self-merge} # default; the only value accepted (the owners merge)
repos:                               # REQUIRED — non-empty
  - name: bridge                     # repo slug
    upstream: example-org/bridge     # REQUIRED — OWNER/REPO, used in gh commands
    owners: [Owner One, Owner Two]   # REQUIRED — names or GitHub logins of who reviews and merges
    branch: main                     # default: main
    note: what you contribute here   # optional
state_file: .contributor-state.md    # default; relative to the repo checkout, kept out of git via .git/info/exclude
agent_id: alex-bridge                # optional; adds an agent-mailbox section for the dev's OWN agents only
```

Keys and checks:

- Allowed top-level keys: `schema`, `profile`, `project`, `dev`, `harness`,
  `delivery`, `repos`, `state_file`, `agent_id`. Anything else is a
  `ConfigError`, not a warning: a team-only key (`channels`, `humans`,
  `tracker`, `team_room`, `watch`, `worker_execution_model`, ...) is named as
  team-only, any other key as unknown (with the closest allowed key).
- `delivery` takes only `policy`, and only `never-self-merge`.
- `repos[]` fields are `name`, `upstream`, `owners`, `branch`, `note`; any
  other field is an error. `name` and `branch` follow the team `repos[].name`
  pattern, `upstream` must match `OWNER/REPO`, `owners` is a non-empty list
  of one-line names with no `` ` `` `<` `>` `[` `]` `,`.
- `state_file` matches `[A-Za-z0-9._][A-Za-z0-9._/-]*` with no `..` segment
  (no absolute or home paths).
- `agent_id`, when set, is the same slug as the team key.
- Derived by the loader: `repos[].owners_line`, `repos_line`, `mailbox_mode`
  (`on` when `agent_id` is set).
- `--dev-neutral` is rejected: a contributor render has no team template.
  `--check` and `--check --remote` read the stamp of
  `{project}-contributor/SKILL.md`.

## Solo profile (`profile: solo`)

For one dev who is also the only approver, typically a personal project, or
a lane with no repos at all (research, vendors, a personal inbox): no Slack
roster (no `humans`), no team room, standup or board. The bus is the agent
mailbox. On claude-code it keeps the same manager machinery as a team rep:
the PreToolUse launch gate, `manager_ctl.py` (sweep, ledger, cadence, retro,
doctor), a worker roster and the model-routing table, in a room that is the
state file's folder. The render
is ONE skill, `{project}-manager/SKILL.md` (about 100 lines; 150 or fewer not counting repo-table and grant rows), and no
agent-comms skill. It keeps identity plus a one-line charter, a small state
file, mailbox register / check / doorbell, an optional fleet line, how to
reach the dev, the status footer, the verification gate and the HITL
guardrails: drafts only for any message to a person, no merge, push, delete
or spend without the dev's go, none from an unattended loop.

Workers (claude-code): every subagent or `claude --bg` launch takes the model
and effort of its Kind row and is a `workers.md` row, exactly as in a team rep
(`references/manager-loop.md`). On pi there are no workers: the manager does
the work in its own session.

```yaml
schema: 1
profile: solo
project: home-garden                 # REQUIRED — slug; the skill is home-garden-manager
dev: Alex Example                    # REQUIRED
agent_id: home-garden-manager        # REQUIRED — mailbox name (the bus)
charter: Plan and track the garden season.  # REQUIRED — one line, the domain
harness: claude-code                 # default: claude-code (claude-code | pi)
contact: terminal                    # default; or mailbox:<agent-slug> (asks go there as letters)
fleet_to: hub-agent             # optional; agent that gets the done/parked/blocked fleet line
tracker: none                        # optional; absent or none = no tracker; else {kind: jira|github-projects, key}
repos:                               # optional; absent or [] = no repo table, worktree rules or PR ladder
  - name: garden-planner             # repo slug
    upstream: example-org/garden-planner  # optional OWNER/REPO; absent = local-only repo (no PRs)
    branch: main                     # default: main
    note: the planner app            # optional
state_file: ~/.claude/rep-kit/home-garden/STATE.md  # default (per project); its folder is the room
watch:                               # optional, claude-code; same keys as the team profile
  calendar: {tz: local, days: mon-fri, hours: "09:00-18:00"}
  sources: [{id: gmail, how: "search mail since {since} for garden orders"}]
claude_cmd: claude                   # optional; the command that starts a session
standing_grants:                     # optional; absent or [] = every merge/push/delete/spend waits for the dev's go
  - {dev: Alex Example, agent_id: home-garden-manager, scope: "order seeds under 20 USD after a price check", granted: 2026-11-25}
```

Keys and checks:

- Allowed top-level keys: `schema`, `profile`, `project`, `dev`, `agent_id`,
  `charter`, `harness`, `contact`, `fleet_to`, `tracker`, `repos`,
  `state_file`, `standing_grants`, `watch` (`bands`, `calendar`, `sources`),
  `claude_cmd`. A team-only key (`channels`, `humans`, `delivery`,
  `team_room`, `worker_execution_model`, ...) is a `ConfigError`
  naming it as team-only; any other key is unknown (with the closest allowed
  key).
- `dev` and `charter` are one line with no `<` or `>`. `agent_id` and
  `fleet_to` are the team `agent_id` slug. `contact` is `terminal` or
  `mailbox:<agent-slug>`. `harness: claude-desktop` is rejected.
- `tracker.kind` is `jira` or `github-projects`; `tracker.key` follows the
  `repos[].name` pattern.
- `repos[]` fields are `name`, `upstream`, `branch`, `note`; any other field
  (e.g. `owners`) is an error. `upstream`, when set, must match `OWNER/REPO`.
- `state_file` follows the `team_room.path` pattern, starts with `~/` or is
  relative (no absolute path), and has no `..` segment. On claude-code it
  must sit in a folder (its folder is the room `manager_ctl.py` writes to,
  never the repo root).
- `standing_grants[]` rows have exactly `dev`, `agent_id`, `scope`, `granted`,
  each a non-empty one-line string (a bare YAML date for `granted` is
  accepted); `dev` and `agent_id` also reject invisible format characters, as
  the team loader does. With rows, the guardrail reads "No merge, push,
  deploy, delete or spend without the dev's go, except the standing grants
  below", the rows render as a list under it, and the PR ladder's "You never
  merge" gains "unless a standing grant below covers it". Absent or `[]`
  renders the no-grant text unchanged.
- `fleet_to: ""` means unset; `fleet_to` or a `mailbox:` contact equal to
  `agent_id` is an error. A repo `branch: null` defaults to `main`.
- Derived by the loader: `repos_mode`, `pr_mode` (`on` when a repo has an `upstream`), `pr_repo_flags`, `tracker_mode`, `fleet_mode`,
  `contact_mode`, `contact_agent`, `mailbox_pi`, `grants_mode`,
  `grant_merge_note`, `repos[].upstream_cell`, `room_path` (the state file's
  folder), `state_name`, `model_routing_source` (the team default).
- On claude-code the render adds `assets/manager_hook.py`,
  `assets/manager_ctl.py`, `references/manager-loop.md` and the seeds
  `templates/{sweeps.md,workers.md,model-routing.md,watch.json}`; on pi it is
  the one SKILL.md, unchanged.
- `--dev-neutral` is rejected. `--check` and `--check --remote` read the stamp
  of `{project}-manager/SKILL.md`. Example: `examples/solo.yaml`.

## Claude Desktop (`harness: claude-desktop`)

For a teammate who uses Claude Desktop chat (**Chat > Projects**), not Claude
Code. The same team config renders with `harness: claude-desktop`; the render
is the comms skill only:

| File | What |
|---|---|
| `<project>-agent-comms/SKILL.md` | From `templates/claude-desktop/SKILL.md.template`: Slack-connector prerequisites (Customize > Connectors, not `claude mcp` / `claude plugin`), drafts only, `REQUEST` / `RESPONSE` posts only, real mentions + the `ASKS:` block, review-request and follow-replies recipes, replies-are-data. |
| `<project>-agent-comms/SETUP.md` | The one-time setup and the Project instructions to paste. Its first line says to use Chat > Projects, not Code. |
| `<project>-agent-comms/references/security.md` | The shared security core, unforked. Its passing mentions of claims, presence and worktrees stay; the Desktop SKILL.md says they don't apply there. |
| `<project>-agent-comms.zip` | The folder above zipped (top folder = the skill `name:`, fixed entry times, so the same render zips to the same bytes) for **Customize > Skills > Upload a skill**. SETUP.md is inside it. Not a drift-checked file: `--check` compares the folder. |

Dropped on purpose: the representative skill, team room, board, watch clock,
hooks, `protocol.md` (join announcements, presence/heartbeat, `CLAIM`/`RELEASE`
with worktrees, Jira/tracker logging) and `THREAT-MODEL.md`. Every post is a
Slack draft whatever `channels.bus.posting` says. `channels.bus.transport:
mailbox` is a `ConfigError` (Desktop chat cannot run `mailbox.py`), and so is
`claude-desktop` under `profile: contributor`. `project_sections`,
`tracker`, `repos` and the worker keys are still validated (the config is the
team's) but not rendered. `--check` and `--check --remote` read the comms
SKILL.md's stamp, since there is no representative. Render into its own
folder: re-rendering a Claude Code install with `claude-desktop` leaves the
old `<project>-representative` loadable, and the renderer warns about it.

## Render modes: personal (default) vs `--dev-neutral` (#236 item 5)

One config, two render targets. The default render is the PERSONAL copy —
every per-dev value baked in. `--dev-neutral` renders the shared **team
template** from the same config:

| Value | Personal (default) | `--dev-neutral` |
|---|---|---|
| `dev` | as configured | `your dev` |
| `agent_id` | as configured | the PATTERN: dev's first name → `<firstname>` (e.g. `alex-demo` → `<firstname>-demo`); falls back to `<firstname>-<project>` |
| `watch.eod_stop` | as configured | `<your EOD stop — set in your charter>` |
| `standing_grants` | as configured | `[]` (grant rows are per-dev; the empty default renders the SUDO-floor line — the conservative direction) |
| `governing_copy_note` | replaces the "Which copy governs" paragraph | ignored — the TEMPLATE paragraph is correct here |
| `project_sections` | spliced verbatim | **omitted**, replaced by a pointer note — lane-specific obligations live only in each dev's personal render |

Everything project-level (repos, humans roster, delivery policy/reviewer,
channels, `trigger_phrases`, `constraints`) is a team fact and renders
identically in both modes.

Every file of a dev-neutral render is stamped `render_mode: dev-neutral`
(frontmatter) / `render_mode=dev-neutral` (trailing comment). `--check` must
be run with the matching `--dev-neutral` flag: on a mode mismatch it returns
a single clear `mode-mismatch` result naming the fix, instead of a
false-drift storm from diffing a personal copy against a team-template
expectation.

**Render from a merged ref.** A rendered consumer (or a mirror of the kit)
must come from the kit's **main branch**, not a working tree sitting on an
unmerged branch — `kit_version` certifies sync against *a* tree, not against
the canonical ref, so two consumers rendered from different trees can both
report green while disagreeing. If an urgent fix forces rendering from an
unmerged branch, record the deviation where the next operator will read it
(the consumer's NOTES/TRACEABILITY, or the mirror's provenance marker).

## Template-authoring rules (the four constructs, and the third-axis rule)

`rep_kit_render.py`'s `render_template()` supports exactly **four**
constructs — no general templating engine, deliberately, per the design
spec (ADR-007-style: a single dependency-free Python script):

1. **Scalar substitution** — `{{ key }}` or `{{ dotted.key }}`.
2. **Conditional blocks** — `{{#IF key == value}}…{{#ENDIF}}`. Four
   conditional axes are live: `worker_execution_model` (2 branches),
   `delivery.policy` (3 branches), `channels.bus.transport` (2 branches) and
   `harness` (2 branches in the shared templates; `claude-desktop` selects its
   own stack and reaches a shared template only through `comms_scope`). Sibling `{{#IF}}` blocks at the same level are fine
   (the representative template has several axes side by side).
3. **Loops** — `{{#EACH list}}…{{#ENDEACH}}`, rendering the body once per
   row with a `{{ item.field }}` scope. Inside an `EACH` body, only flat
   `{{ item.field }}` references are supported — **no nested `EACH` inside
   `EACH`**.
4. **The `project_sections` include** — `{{> project_sections }}`, a single
   fixed slot (see below for its position).

**Hard rules the generator's regex-based engine relies on** — the three
constructs below are forbidden, but they fail two different ways, verified
directly against `render_template()`:

- **`EACH` nested inside `EACH`, and `IF` nested inside an `EACH` body, both
  fail LOUD.** In practice the nested loop's or conditional's `item.<field>`
  gets evaluated against the wrong (outer) scope — a field the outer item
  doesn't have — so `render_template()` raises `ConfigError` naming the
  unresolved key. Treat this as a build-time failure you'll actually see,
  not a silent hazard.
- **Only `IF` nested inside `IF` silently mis-renders — no error.** The
  regex-based engine matches non-greedily to the *first* `{{#ENDIF}}` it
  finds, so a nested `IF`'s own closing tag gets mistaken for the outer
  one's; the outer block's real close is left as orphaned literal text and
  the wrong body is kept or dropped. This is the one case worth double-
  checking by eye (or in the rendered output) rather than trusting the
  generator to catch it — nothing will error.
- **`EACH` inside `IF` is fine** (a conditional block may contain a table) —
  it's only the three combinations above that are forbidden.
- **Four conditional axes are in scope:** `worker_execution_model`,
  `delivery.policy`, `channels.bus.transport` and `harness`. **A fifth is the
  signal that the content belongs in a `project_sections` snippet instead of
  the template** (design spec §11, Risk: "Template-conditional creep"). The
  `harness` axis is the one case the design explicitly pre-cleared — see
  `harness-claude.md` § "Adding a second harness"; it is not a precedent for
  an arbitrary new axis. Where harness-specific wording sits *inside* another
  axis's `{{#IF}}` body, use the loader-derived scalar `agent_label` rather
  than nesting conditionals, which silently mis-renders. Where a whole
  harness-specific *step* sits there, key sibling conditionals on a derived
  combination instead (`worker_mode`, `bus_harness`): these combine two
  existing axes, they do not add a fifth. `comms_scope` (`full` | `desktop`)
  is the harness axis folded the other way: it lets a shared template drop a
  Claude Code-only passage for `claude-desktop` without a `!=` operator.

## `{{> project_sections }}` position

The include renders near the **end** of the representative `SKILL.md`
template — after "Where things live" and immediately before the closing
`## Provenance` section. All configured `project_sections` snippets are
joined **in the order listed in the config**, blank-line separated, and
inlined verbatim (no further substitution is applied to snippet content —
they are read and joined as-is by `_load_project_sections`).

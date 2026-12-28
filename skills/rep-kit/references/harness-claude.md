# harness-claude — Claude-Code-specific mechanics behind `harness: claude-code`

The `harness:` config key takes `claude-code` or `pi`. This doc covers
`claude-code`; `references/harness-pi.md` covers `pi`, including the mechanics
below that have no pi counterpart.

Every load-bearing runtime mechanic the rendered representative skill
relies on — scheduling, subagents, cross-agent messaging, digest arming,
skill invocation — is specific to the Claude Code harness, with no stated
equivalent in any other tool (design spec decision 6). This doc is where
those mechanics live, kept **out** of the templates themselves so the
harness-neutral prose (manager loop, board contract, delegation
bright-line, LEARN tiers, comms protocol/security semantics) stays free of
tool names.

## Why this is a separate reference, not inline template prose

The rendered `SKILL.md` files reference this doc rather than restating its
content, for the same reason `config-schema.md` is separate: editing the
generic mechanic once, here, means every consumer inherits the fix on
re-render. It also keeps the extension point explicit — see "Adding a
second harness" below.

## `ScheduleWakeup` — the watch clock

The representative's watch-clock cadence (tight / normal / quiet / dead
bands, `watch.bands.*` in the config) is driven by `ScheduleWakeup`, not by
a `/loop`-prefixed skill invocation:

- **One small prompt per firing.** Re-injecting a full loop-skill prompt on
  every firing bloats context and shortens how long a session can run
  before needing a fresh one. `ScheduleWakeup` fires a lean prompt; the
  session reads state, acts if needed, and re-arms.
- **A pending `ScheduleWakeup` does NOT survive `/compact`.** This is the
  single most important operational fact in this doc: after any context
  compaction, the watch silently stops firing, and any question addressed
  to the representative in the interim goes unanswered with no visible
  failure. **Inside the work calendar, re-arm the watch as part of every re-hydrate,
  and again on the first turn after any compact** — never assume a scheduled
  wakeup survived a compaction just because the session kept running. Outside
  the work calendar there is nothing to re-arm: the manager finishes the turn
  and goes idle (idle is idle).
- **The delay is computed, inside `ScheduleWakeup`'s range.** The tool
  clamps every delay to 60-3600 s, so an "every 4 h" dead band silently became
  hourly. `assets/manager_ctl.py` prints the band and a delay already inside
  that range, plus the lean prompt to arm. On pi, `watch.eod_stop` still
  stops the watch; on claude-code the calendar does: outside it `manager_ctl.py`
  always prints `band=dead STOP` and no wakeup, not even one for the next work
  start; after a STOP the watch resumes on the dev's first message or an event.
  Inside the calendar, arm the delay `close` prints for every non-STOP band (the
  quiet band is the polling fallback). Outside it, a wake-up is armed only while real
  work runs (CI on an owned PR, a live worker). `watch.calendar.overnight` is deprecated and
  ignored; `manager_ctl.py wake` (the work-start sleeper) is removed.
- **A quiet firing is one line of output**, not a re-scan narrative — the
  watch is a heartbeat, not a report.

## The Agent tool, agent-teams, and `worker_execution_model`

The `worker_execution_model` config key (required-no-default — see
`config-schema.md`) selects which Claude-Code subagent mechanic the
rendered skill's delegation section documents:

- **`plain-subagent`** — workers are dispatched via the plain **Agent
  tool**. Each spawn is a fresh, isolated subagent with no cross-agent
  messaging and no shared task list; the representative reads the tool
  result directly. There is no report-back handshake to wait on — the
  subagent's return value *is* the report.
- **`agent-team`** — workers are **named teammates** in an agent-team,
  addressable via **`SendMessage`** (`to: <name>`), with dispatch tracked in
  shared task tracking. On Claude Code that is the
  **`TaskList`/`TaskGet`/`TaskUpdate`** set — but newer Claude Code versions
  (2.1.233+, 2026-08) ship the todo/task tools **disabled by default**:
  enabling them is `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` in the environment, and
  that env var does **not** travel with a rendered skill. So treat the tools
  as optional: use them when present; when absent or disabled, track every
  dispatch as a row on the team room's `STATE.md` board instead — the board
  is the durable record either way, so a missing tool never silently means
  untracked dispatch. Dispatch means: assign a name,
  give a crisp charter, and expect the teammate to report back via
  `SendMessage` rather than returning through a plain tool result — a
  worker's plain stdout/printed output is invisible to the dispatcher in
  this mode, so "report via message, never just print" is the load-bearing
  rule every spawn carries verbatim.

Both branches render from the same template via the
`{{#IF worker_mode == …}}` blocks (the loader-derived `worker_mode`, equal to
`worker_execution_model` on this harness) in
`templates/representative/SKILL.md.template` — see `config-schema.md`'s
"Template-authoring rules" for the mechanics of that branch.

## `CronCreate` / `CronList` — digest arming

Where a project runs a digest surface (`channels.digest` in the config —
see `config-schema.md`'s as-built note that this key is schema-accepted but
not yet template-rendered by the core in v1), the Claude-Code-specific
arming mechanism is `CronCreate` to stand up the recurring digest job and
`CronList` to verify it is actually armed rather than assuming a past
`CronCreate` call is still live. Treat `CronList` as the same class of
check as re-arming `ScheduleWakeup` after a compact (inside the work calendar): a scheduled job's
existence should be verified, not assumed, at each re-hydrate that depends
on it.

## `/skill` invocation discipline

Where the rendered skill or its `project_sections` reference a specific
skill by name (a delegate skill, a companion skill), invoke it via the
harness's `/skill` mechanism (or the equivalent `Skill` tool call) rather
than re-deriving that skill's content inline. This keeps the "edit once, in
the kit or in the referenced skill" property intact — a rendered
representative skill that inlines another skill's logic instead of
invoking it creates a second copy that can drift independently.

## Lane scripts (`manager_ctl.py`)

- `close` stamps the `STATE.md` first-line `updated <date> <time>Z` and renders `board.html` itself (after its guards, before the ledger row; `--no-render` skips the render), so a firing is: `sweep`, read, `close`.
- `close --stamp "<summary>"`: when close would refuse (exit 4) only because the board was not written this sweep and its header is all that needs to change, it rewrites line 1 to `updated <UTC>Z · <summary>` and goes on (the board body is untouched). Without `--stamp` the exit-4 refusal stands, and its message names the flag.
- `closeout --repo-dir <main checkout> --branch B [--apply]`: after a merge. Refuses, before removing anything, unless B's head is on `origin/main` (as last fetched; it never fetches or pushes), B's worktree is clean, and the main checkout is on `main`, clean and able to fast-forward to `origin/main`. Without `--apply` it prints the plan (worktree path, branch and head SHA, the main fast-forward) and changes nothing. With `--apply` it re-validates the plan, then removes the worktree, deletes the local branch and fast-forwards main, one line per step.
- `sweep` prints one `WARN: watch.json differs ...` line when the room's `watch.json` and this skill's `templates/watch.json` differ in source ids (missing from the room, only in the room) or in a source's `argv`. A room's `watch.json` is a first-run copy the render never refreshes; the warning never edits it. Calendar, bands and routines are not compared.
- `brief push --pr N --repo OWNER/REPO --worktree PATH --branch B --sha SHA [--parent SHA] --approval '<go id>'` writes `briefs/<repo>-<N>-push<k>.md` (mechanical, haiku, low, with the HEAD, remote-head and ls-remote checks) and a launching roster row; it reads SHAs from git, refuses on a mismatch and refuses without `--approval` (the charter's grants are free text it cannot verify); the branch is shell-quoted in every generated command.
- `reply --pr N --repo R --head SHA8 "<comment_id>|<body>" ...` posts each reply and resolves its thread, refusing when the PR head is not `SHA8`; a dry run unless `--yes`; never posts `/review`.

## `board_server.py` — NOT projected in v1

The kit's canonical `assets/render_board.py` renders `STATE.md` +
`charter.md` into a static `board.html` — a one-shot, self-contained HTML
projection with no server process. A companion **`board_server.py`**
(serve mode: an opt-in reply/interaction server layered on top of the
board) exists as a **personal-skill extra** on top of `render_board.py`'s
lineage, but it is **not carried into rep-kit and not projected into any
consumer** in v1. The design spec classifies serve mode as an opt-in
parent-skill feature not adopted by all three source stacks (only the
static-HTML path is common ground), so it stays outside the kit's
projected surface. A project that wants serve-mode behavior today runs it
from its own personal-skill copy, outside anything `rep_kit_render.py`
manages or drift-checks; if serve mode is later adopted broadly enough to
become common ground, adding it to the kit's projected assets is follow-up
work, not a v1 gap.

## Optional `Stop` hook — reprint unread 📬 answers

The 📬 YOUR QUESTIONS lane works without any hook: the rep leads each message
with the `render_board.py --unread` line. In a long session that relies on the
rep remembering, which is the failure the lane exists to fix. A Claude Code
`Stop` hook makes the reminder deterministic: it runs after every turn and
shows the line to the dev directly. Offer it; never install it unasked.

Save as an executable script (e.g. `~/.claude/hooks/unread-answers.sh`). It
reads `TEAM_ROOM` (the rep's team room path) and `REP_RENDER` (the rendered
skill's `assets/render_board.py`) from the environment and exits 0 silently
when either is unset:

```bash
#!/usr/bin/env bash
# Stop hook: show "📬 N unread answers: …" to the dev; silent when none. Never blocks.
# TEAM_ROOM = the team room path; REP_RENDER = the skill's assets/render_board.py.
[ -n "$TEAM_ROOM" ] && [ -n "$REP_RENDER" ] || exit 0
ROOM="$TEAM_ROOM"; RENDER="$REP_RENDER"
line=$(python3 "$RENDER" --room "$ROOM" --unread 2>/dev/null) || exit 0
[ -n "$line" ] && python3 -c 'import json,sys; print(json.dumps({"systemMessage": sys.argv[1]}))' "$line"
exit 0
```

Register it per user (never committed), e.g. in the rep's working repo
`.claude/settings.local.json`:
`{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "TEAM_ROOM=<room> REP_RENDER=<render_board.py> ~/.claude/hooks/unread-answers.sh"}]}]}}`.
It prints nothing when no answer is unread and always exits 0, so a missing
room never blocks a turn. Another harness gets the same behavior by running the
`--unread` command at its own end-of-turn point.

## `SessionStart` hook — re-arm the manager after every compact

Nothing loads the representative skill by itself, and compaction drops what
did load (a re-attached skill body is capped and starts at the top of the
file). The rendered stack therefore ships `assets/manager_hook.py` (stdlib
only), and the rendered SKILL.md opens with the Manager contract between
`<!-- manager-contract:start -->` and `<!-- manager-contract:end -->`.

- **Launch** the manager as `claude --bg -n <agent_id> --model claude-opus-5-5 "/<project>-representative resume"`.
  `-n` / `--name` sets the session title the hook matches on.
- **Register** once, per dev, in the consumer repo's `.claude/settings.local.json`
  (never committed; the rendered First run prints this with real values):

  ```json
  {"hooks": {"SessionStart": [{"matcher": "startup|resume|compact", "hooks": [{"type": "command", "command": "python3 \"<skill-dir>/assets/manager_hook.py\" --agent-id <agent_id> --room <team-room-path>"}]}]}}
  ```

  The dev adds it. The manager never edits its own settings or hooks; when
  the hook is missing it raises a 🔴 ASK with the snippet.
- **Input.** The hook reads the `SessionStart` JSON on stdin: `source`
  (`startup` / `resume` / `compact`), `session_id`, `session_title` (the
  `-n` name), and `agent_id`, present only when the caller is a subagent.
  It fires only when `session_title` equals `--agent-id`, or, as a fallback,
  when `session_id` equals the id in `<team-room>/manager.session`.
  The hook itself writes that file (owner-only, mode 0600) on a title match
  when the source is `startup` or no valid file exists yet. An existing
  different id is replaced only on `startup` (the rename-hijack guard): it
  logs `fired:title replaced:<old-id>` and tells the session to check
  `claude agents --json` for a second live `<agent_id>` and, if one is live,
  stop and raise a 🔴 ASK. A recorded id counts only if the file is at most
  256 bytes and the id matches `^[A-Za-z0-9-]{1,128}$`; anything else is
  treated as absent and logged `error:bad-session-file`, and its content is
  never echoed into context or the log. Subagent calls and every other
  session in the repo get no output.
- **Room anchoring.** A relative `--room` resolves against the project the
  script is rendered into (`<project>/.claude/skills/<skill>/assets/`, never
  `~/.claude`), else `$CLAUDE_PROJECT_DIR`, else the hook input's `cwd`, else
  the process cwd, and its real path must sit inside that project dir's real
  path. The script's own project comes first because a parent dir's settings
  file also loads in sessions of a sub-repo: they must read this manager's
  room (whose recorded id is not theirs), never a same-path room of their own.
  Otherwise
  (for example a symlinked `docs` parent) the hook injects nothing and writes
  `error:room-outside-project` to stderr. An absolute `--room` (including a
  shell-expanded `~/…`) is the dev's own config and is used as given.
- **No symlinks.** The room is opened once with
  `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`, and every read or write of
  `manager.session`, `hook.log` and `sweeps.md` goes through that directory
  fd (`dir_fd`) with `O_NOFOLLOW` and a regular-file check (path-based
  fallback where `dir_fd` is unsupported). If the room or any of those files
  is a symlink, the hook injects nothing and logs `error:symlink` (to stderr
  when the log path itself is the problem). Reads are bounded: the first
  256 KiB of `sweeps.md` (newest row on top), the first 256 KiB of
  SKILL.md, and at most 8,000 characters of injected contract. A ledger row
  whose time does not parse is skipped.
- **Output.** `hookSpecificOutput.additionalContext`: the Manager contract
  read from the rendered SKILL.md, the instruction to invoke the skill, run
  Re-hydrate and arm the watch, this session's id (`This session's id: <id>`),
  and the age of the newest `sweeps.md` row (ledger times are UTC; a live
  process is not a live manager).
- **Never silent, never fatal.** It always exits 0, and every run appends one
  tab-separated line to `<team-room>/hook.log` (UTC time, source, session id,
  result: `fired:title`, `fired:title replaced:<old-id>`, `fired:session-file`,
  `no-match` or `error:<type>`, with ` error:bad-session-file` appended when
  the recorded id was rejected), when the team room exists. Re-hydrate step 0
  looks in that log for a `fired:` line with this session's id (named in the
  injected context); workers append their own `no-match` lines, so the last
  line alone proves nothing.

## `PreToolUse` hook — the launch gate (`manager_ctl.py pretool`)

Registered with matcher `Agent|Task|Bash|ScheduleWakeup` (snippet:
`references/manager-loop.md` in the rendered skill). In the manager session
only (the payload's `session_id` equals `<room>/manager.session`; a payload
with `agent_id` is a subagent and is never gated; PreToolUse payloads carry no
session title, so the recorded id is the only match) it answers
`hookSpecificOutput.permissionDecision: "deny"` with a reason when:

- an `Agent`/`Task` launch lacks the `model` or `effort` parameter (a brief's
  `Model:`/`Effort:` lines do not set what the worker runs on) or a `Kind:` line, or its Kind is not a `model-routing.md`
  row, or its model family or effort differs from the row, without an
  `off-table: <reason>` line (a brief file named as `briefs/<slug>.md` in the
  prompt counts as part of it; a `fork` is checked for Kind only);
- a Bash `claude --bg` or `--background` (or `claude_cmd --bg`) launch lacks
  `--model` or `--effort`, gives one of them twice with different values, or
  the same Kind checks fail. The command is parsed with quotes first; heredoc bodies
  written to files and comments are skipped; a redirect anywhere in the command
  (`claude >log 2>&1 --bg`) is dropped; `\<newline>` joins lines outside quotes
  and comments. Seen through: `nohup`, `env`, `command`, `exec`, `time`, `nice`,
  `timeout`, `caffeinate`, `setsid`, `stdbuf`, `sudo`, `coproc`, `eval`, shell
  keywords, `bash -c` (and `sh`/`zsh`/`dash`/`ksh`), quoted `"$(...)"` and
  backticks, and text a shell reads on stdin (`bash <<EOF`, `cat <<EOF | sh`,
  `echo … | sh`, `bash <<< "…"`);
- **not parsed, alerted instead:** when the code (outside quotes, comments,
  `echo`/`printf` arguments and heredoc bodies no shell reads; all text counts
  when a pipe stage is a shell with any options, `… | tee f | sh`,
  `… | bash -o pipefail`) holds the claude word and `--bg`/`--background` in
  one simple command, or a shell or `eval` argument does, or the text names
  both and a command hides the launch (its command word is an expansion such
  as `$C`, `"$C"`, `${C}` or `$(…)`; `eval "$CMD"`; `claude $FLAGS`; a script
  the same command wrote and then runs, `cat > l.sh <<EOF … bash l.sh` or
  `> run.sh && ./run.sh`), but no
  launch was parsed, the call is allowed and the gate raises the crash alarm
  below (`a claude --bg launch the gate could not parse`); the same happens
  when shlex cannot read the command and no other launch in it is denied.
  Shapes that land here: `C=claude; $C --bg`, `C="claude"; "$C" --bg`, zsh
  `=claude`, a pipe stage
  between a heredoc and its shell (`| tee f | bash`), `printf '%s' '…' | sh`,
  `bash -o opt <<EOF` or `bash >log <<EOF`, `xargs claude --bg`, `sudo
  --chdir DIR claude`. Each such command writes a `crash` line, so `doctor`
  fails and `sweep` shows `🔴 GATE` for 24 h; the board row and the letter go
  out once per 6 hours;
- **text only, a note:** text that only names a launch (a commit or PR body
  built with `"$(cat <<'EOF' …)"`, a brief written by heredoc, `close --items`,
  `note --text`, `grep 'claude --bg' launch.log`, `pgrep -fl 'claude --bg'`,
  the two words in two commands, `claude --help | grep -- --bg`;
  also a quoted launch handed to a non-shell runner, `tmux send-keys '…'`,
  `ssh host '…'` or `python3 -c '…'`,
  so those go unchecked with only the note) runs with a short `additionalContext` note and an `unparsed` line in
  `launch.log`. `doctor` and `sweep` do not count it and it takes no dedupe
  key, so a real unparsed launch after it still gets its board row and letter.
  Not caught at all: a name with no `claude` word (`claud?`, a variable built
  from parts), a script written by an earlier call and run in a later one, a launch from another language with no `--bg` in the text, and
  an unparsed shape in the same command as a launch the gate did parse and
  allow (the backstop fires only when nothing parsed);
- a `ScheduleWakeup` prompt starts with `/` (a skill re-inject) or is over
  500 characters.

Every decision is a line in `<room>/launch.log`, which the daily retro counts.
A session that is not the manager is never gated. **The gate fails open, loudly.**
A rule violation (above) denies. Anything else that goes wrong (bad hook input, a
`tool_input` that is not an object, a missing, empty or symlinked routing table, a
missing `manager_hook.py` beside it, an unknown flag, any exception) makes no
permission decision, so the call runs through the normal permission flow, and
raises the alarm on every channel it can, each on its own: a stderr line, a
`systemMessage` plus `additionalContext` note, `error:gate-crash` in `hook.log`,
a `crash` line in `launch.log`, a `| GATE |` row in the board's 🔴 table (the
file's mtime is kept, so the alert never counts as the manager writing the
board) and one letter to the manager by mailbox (sent detached). The board row
and the letter go out once per distinct error per 6 hours (`gate-crash.json`).
`sweep` prints a `🔴 GATE` line and `doctor` fails while a crash is under 24 h
old. Rule checks that need no table (model, effort, `Kind:`, the wakeup prompt)
still deny when the table is missing. A `ScheduleWakeup` is never denied by an
internal error: a gate bug can no longer stall the watch for days. The deny is
printed before the log line, so a broken `launch.log` never loses it. Probed live on 2026-12-01 with a headless session
(`claude -p --session-id <id>` in a scratch project): the Agent call was
blocked with the hook's reason, and the payload keys were `cwd`, `effort`,
`hook_event_name`, `permission_mode`, `prompt_id`, `session_id`, `tool_input`,
`tool_name`, `tool_use_id`, `transcript_path`.

This is the manager-only, blocking counterpart of the toolkit's
`agent-dispatch-check.sh`, which reports on every session and never blocks.

## Adding a second harness (the documented extension point)

Every mechanic above is Claude-Code-specific because `harness-pi.md`
documents `pi`'s substitutes in its own file rather than here: the target
repo's own conventions favour a per-harness reference doc over one shared
abstraction, and designing a scheduling/subagent/messaging abstraction across
harnesses would be a redesign, not an extraction.

**A future second harness is a new reference file plus a template branch —
never a core rewrite.** Concretely, that means:

1. Add `references/harness-<other>.md` documenting that harness's
   equivalents for the mechanics above (its own scheduling primitive, its
   own subagent/messaging model, its own recurring-job mechanism).
2. Add `harness: <other>` as a new enum value alongside `claude-code` in
   `config-schema.md` and `rep_kit_render.py`'s validation.
3. Where the rendered SKILL.md needs to say something harness-specific
   (four sites do: the rep's install instruction, its pointer to
   this doc, its `ScheduleWakeup` watch-clock prose, and the agent-comms "agents"
   noun — see `harness-pi.md`. The manager loop, board contract, delegation
   bright-line, LEARN tiers and comms protocol stay harness-neutral), add a
   `{{#IF harness == <other>}}` branch, reusing the `harness` axis `pi` already
   established — now the fourth of the four conditional axes listed in
   `config-schema.md`'s "Template-authoring rules", not a new one.
4. The harness-neutral core content (manager loop, board contract,
   delegation bright-line, LEARN tiers, comms protocol/security) requires
   no change — that is the entire point of isolating harness mechanics
   here rather than weaving them through the shared prose.

`pi` is the second harness; `harness-pi.md` is the page this section
describes. The shape above is what adding a third would take.

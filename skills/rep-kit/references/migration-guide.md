# Migration guide — moving an existing representative onto rep-kit

**Status: seeded, not exhaustive.** This doc states the rules that must
hold for any migration (AC8) and points at the one worked example the kit
ships with; it is grown by that worked example rather than written
speculatively ahead of it. If you are migrating a consumer and hit a case
this guide doesn't cover, add it here once you've resolved it — that is
exactly how this file is supposed to grow.

**v1 scope reminder:** rep-kit itself never touches a consumer repo. It
renders into a scratch/example location and proves the rendered output is
faithful to the live stack. Actually cutting a consumer's live files over
to the rendered output is migration work, done in that consumer's own repo,
by that consumer's own dev — not something rep-kit's PR or CI does for
them.

## Rule 1 — a monolithic comms skill gets its R4 split AT migration, not before

rep-kit's templates only ever **produce** the four-file `references/` shape
(`protocol.md`, `security.md`, `THREAT-MODEL.md` plus the comms `SKILL.md`
itself pointing at them — the "R4 references pattern"). The kit never needs
to handle a non-split consumer as an *input*, because it only ever
*generates* split consumers as *output*.

This means: if a consumer's current comms skill is one monolithic
`SKILL.md` (one case — a single ~26KB file with no `references/` split),
**splitting it into the R4 shape is part of that consumer's migration**,
not a prerequisite the kit performs for you and not something the kit's
core needs to special-case. Concretely, migrating such a consumer means:

1. Extract the monolith's protocol mechanics, security rules, and
   threat-model content into the shape rep-kit's templates expect (or, more
   precisely, author the consumer's `rep-kit.config.yaml` +
   `project_sections` such that rendering *produces* that shape — the
   split happens by rendering, not by manually pre-splitting the old file).
2. Anything in the monolith that is genuinely project-specific
   (PROJECT-LOGIC, not CONFIG) becomes a `project_sections` snippet.
   Anything that is generic content already covered by the kit's core
   (protocol mechanics, security rules) is simply dropped from the
   consumer's copy — the kit's core supplies it, and it would otherwise be
   a second, driftable copy of the same rule.
3. Verify nothing was lost: a zero-loss traceability check (map every
   surviving line of the old monolith to either a rendered core section or
   a named `project_sections` snippet) is the same discipline the kit's own
   worked example applies against its pilot consumer's live stack — reuse it
   for any consumer migration.

   **Traceability rows must be verified against the RENDERED OUTPUT, never
   asserted from the template or from memory** (an earlier design decision, item 2 —
   both pilot migrations found TRACEABILITY rows marked CORE-INHERITED
   "word-for-word" for rules that were absent from the render). Concretely:
   a row may claim CORE-INHERITED only if a grep of the rendered files finds
   the rule —

   ```bash
   grep -rn "<distinctive phrase from the rule>" <out-dir>/  # must hit, or the row is wrong
   ```

   A traceability document that overclaims is worse than none: it is the one
   artifact downstream reviewers are told to trust. If a rule has no grep hit,
   it is a LOSS — home it in a `project_sections` snippet or fix the template;
   never paper it with a CORE-INHERITED row.

   **And know what the drift gate does NOT prove:** a green `--check` /
   `--check --remote` certifies render-to-render consistency (your rendered
   files match what the kit would render from your config today). It says
   nothing about render-to-LIVE fidelity — whether the render carries what
   your live stack actually contains. Zero-loss is established only by this
   step's claim-by-claim verification; "the drift gate is green" is necessary,
   never sufficient.

### The zero-loss sweep — the concrete procedure (from the first real cutover)

The claim-by-claim verification above, operationalized. Build a table of your
live skill's load-bearing rules — the first consumer's sweep had **14 rows**
(every-DM-is-a-draft, live-post allowlist, digest channel, real mention form,
tag discipline, never-merge-review-less, manager-never-executor, classifier-
denial-is-final, standing-grants pointer, loopcraft-before-unattended-loops,
confidentiality boundary, CLAIM-before-editing, peer-status-is-not-a-fact,
team-room location) — and grep each rule's **distinctive phrase** against the
rendered output tree. A miss is a LOSS to be homed, never a CORE-INHERITED
row. This sweep is what caught the kit's own v1.2 defect (two core role rules
silently absent) after the drift gate had certified the render green.

**Assert a COUNT-RANGE, not mere presence — the sweep runs in both
directions.** For a rule the stack states once, the assertion is
`count >= 1 AND count <= 1`. Presence-only sweeps are blind to
DOUBLE-STATING, which is how the second consumer's re-render shipped
three rules stated twice: the core had absorbed the rules while the
project snippets still carried their pre-kit copies, and a
one-directional sweep certified it green. At every re-render onto a
core that absorbed a rule, the matching snippet must trim to its
project-specific delta or go entirely.

Two mechanics that keep a tooled (CI) sweep honest, both from the first
real CI implementation of it:

- **The rule inventory must live in a TRACKED file.** Deriving the
  inventory at test time from a doc CI never checks out (a local-only
  team room, a gitignored notes tree) makes the gate cover zero rules
  and pass silently. Mirror the inventory into tracked JSON (or
  equivalent) next to the check — and cross-check coverage by SET, not
  by count: give every rule a stable identifier and fail when the
  mirror's id set is not a superset of the source doc's (equal counts
  can still omit a source rule while retaining a stale entry, and the
  omission is invisible in exactly the CI runs that can't see the
  source). Where the source doc is available at authoring time,
  generating the mirror from it beats hand-syncing the two.
- **Some rules legitimately count 2 — pin the exception, don't delete
  the rule.** A rule stated core-vs-core (peer-status-is-not-a-fact
  appears in both the threat model and the merge gate) can never be
  held at 1 from a consuming repo. Record it as `expected: 2` WITH a
  mandatory reason string. That shape is a ratchet, not a waiver: when
  an upstream change collapses the duplication, the build turns red and
  forces the stale exception out, instead of it hiding forever.

Three field notes that make the sweep reliable:

- **Two different absences — don't conflate them.** Core ROLE rules must be
  present in BOTH render modes; the personal-only obligation set (each dev's
  lane obligations carried via `project_sections`) must be present in the
  personal render and ABSENT from the dev-neutral one. Run the role-rule
  sweep for presence in both, and the personal-subset check separately —
  conflating them produces false losses.
- **Grep the RULE, not your label for it.** A rule you remember but that
  never lived in the skill file (it lived in a workspace CLAUDE.md, say)
  will "fail" the sweep as a phantom loss and waste the kit owner's time.
  Verify the rule existed in the LIVE file before reporting its absence.
- **Chase false positives before reporting.** Expect correct-by-design hits,
  and run each one down to its source before writing it up. Known classes:
  the approver roster is a team fact that must survive both modes (now a kit
  test); dated repo facts are not grant rows; a cluster of dated one-time
  facts in project snippets reads like staleness but is historical record;
  and the agent-bus rule rendering CONCRETE (a named channel) while the
  digest rule renders ABSTRACT (grant-scoped) is an intended asymmetry —
  the bus is core protocol, the digest is a per-dev grant — not a loss.
  Reporting any of these as a defect invites a bad scrub.

## Rule 2 — cutover is between sessions, never hot-swapped under a running rep

**Never replace a live representative's files while that representative's
session is active.** The representative's own state (in-flight watch
timers, open `ScheduleWakeup` arming, mid-cycle team-room writes) does not
survive a mid-session file swap cleanly, and a rep reading a half-updated
version of its own skill file mid-cycle is exactly the failure mode the
kit's stamping/drift-checking exists to prevent, not enable.

The rule, restated as an operational sequence: render the new stack (to a
scratch location, verified against the live stack via the zero-loss +
drift-gate proofs), then **swap the consumer's live files for the rendered
output only between sessions** — i.e. after the current representative
session has ended (or been paused) and before the next one starts. This
applies to every consumer migration and to every re-render of an already-
migrated consumer's rep-kit.config.yaml (a config edit that changes
rendered content is itself a cutover, subject to the same between-sessions
rule).

**Before telling the consumer the swap is revertible, verify the target is
actually TRACKED**: `git ls-files --error-unmatch <live-skill-path>`. The
first consumer's apply doc promised the swap "reverts with `git checkout
--`" — but the live skill path sat under a gitignored parent, so the revert
was a silent no-op and the pre-cutover file was gone the moment the swap
ran (the zero-loss sweep, not the advertised safety net, is what proved no
content was lost). A consumer skill dir under a gitignored parent is not
exotic. If the path is untracked, either track it first (scoped so session
logs and local settings stay out of the repo) or advertise a copy-based
backup next to the swap command instead of a git revert.

## Rule 3 — the third-conditional-axis rule of thumb

If migrating a consumer's project-specific content seems to require adding
a **third** conditional axis to the shared templates (beyond the two v1
supports — `worker_execution_model` and `delivery.policy`; see
`config-schema.md`), **that is the signal the content belongs in a
`project_sections` snippet instead**, not a reason to extend the template
engine. The design spec names this explicitly as a risk to watch
(Template-conditional creep, design spec §11): the two in-scope axes cover
the divergences that recur across all three source stacks; anything more
project-specific than that is PROJECT-LOGIC by definition (inventory §14),
and PROJECT-LOGIC has a zero-loss home already — `project_sections` — that
doesn't require touching the shared core at all. Use this as the litmus
test during any migration: "does this need a new template branch, or does
it just need a snippet file?" — if in doubt, it's a snippet.

## Rule 4 — the consumer-CI recipe (pointer; wiring is migration scope, not v1)

v1 ships the drift-check script (`rep_kit_render.py --check` /
`--check --remote`) with tests proving both drift directions fire, and a
local demonstration in the worked example. **Actually wiring a scheduled
CI job into each consumer repo is migration scope, per consumer, not
v1** — v1 doesn't touch consumer repos at all.

The recommended recipe is modeled 1:1 on this repo's own proven pattern:
**`.github/workflows/auto-sync-from-mcr.yml`** — a weekly scheduled
workflow (`cron: '0 9 * * 2'`, plus `workflow_dispatch` for manual runs)
that runs a sync/check step, and on drift opens (or updates) a labeled pull
request rather than failing silently or auto-committing unreviewed. For a
rep-kit consumer, the equivalent shape is:

1. A weekly (or more frequent, if the consumer wants tighter staleness
   bounds) scheduled workflow, `workflow_dispatch`-triggerable for manual
   runs.
2. The job step runs `rep_kit_render.py --check --remote --config
   <consumer>/rep-kit.config.yaml` against a checkout of both the consumer
   repo and the kit (this toolkit) source.
3. On drift (exit 1) — whether hand-edit drift or kit-ahead drift — the
   workflow opens a labeled PR with the re-rendered output (mirroring
   `auto-sync-from-mcr.yml`'s `create-pull-request` step), never
   auto-merges it. A human reviews and merges, same as any other rendered
   change (Rule 2's between-sessions cutover rule still applies to when
   that PR actually lands).
4. Exit codes to key the workflow's branching on: `0` = in sync / rendered
   cleanly, `1` = drift (either direction under `--check --remote`), `2` =
   a config error (missing required key) or a CLI usage error (e.g.
   `--remote` passed without `--check`) — treat `2` as a hard workflow
   failure distinct from drift, since it means the config itself is broken
   rather than merely stale.

This is a documented recipe, not a shipped workflow file — writing the
actual `.github/workflows/*.yml` into a specific consumer repo happens at
that consumer's migration.

## AC6 — the live demonstration (both drift directions actually fired)

Rule 4 above promises "a local demonstration in the worked example." This
section is that demonstration: both drift directions run for real against
a **scratch copy** of the worked-example render (never the pristine
`rendered/` the worked example ships — a copy under a throwaway scratch
dir, so the demo mutations never touch the real worked example on disk),
plus a temporary, reverted kit-template bump. Paths below are shown as
`<scratch>` in place of the actual local scratch directory used when this
was captured.

### Local drift — hand-edit one rendered line, `--check` catches it

A neutral heading line (`# example-representative`, carrying no
project-specific content) was appended with `— HAND EDIT` in the scratch
copy's rendered `SKILL.md`, then `--check` was run:

```
$ python3 scripts/rep_kit_render.py --check --config <scratch>/rep-kit.config.yaml --out <scratch>/rendered
  DRIFT  <scratch>/rendered/example-representative/SKILL.md (out-of-sync)
--- expected/SKILL.md
+++ ondisk/SKILL.md
@@ -22,3 +22,3 @@
 
-# example-representative
+# example-representative — HAND EDIT
 

     ok  <scratch>/rendered/example-agent-comms/SKILL.md (in sync)
     ok  <scratch>/rendered/example-agent-comms/references/security.md (in sync)
     ok  <scratch>/rendered/example-agent-comms/references/protocol.md (in sync)
     ok  <scratch>/rendered/example-agent-comms/references/THREAT-MODEL.md (in sync)
     ok  <scratch>/rendered/example-representative/assets/render_board.py (in sync)

1 of 6 file(s) drifted. Re-render with rep_kit_render.py and commit.
$ echo "exit=$?"
exit=1
```

Confirms AC6's first half: `--check` names the drifted file, prints the
first hunk (one line of diff context on each side, matching `_first_hunk`'s
`n=1`), and exits `1`.

### Kit-ahead — bump a kit template, `--check --remote` catches it

The mutated `SKILL.md` was restored to pristine first (so this run isolates
the kit-ahead signal from local drift), then one line was appended to a
kit template (`templates/agent-comms/references/protocol.md`), and
`--check --remote` was run against the still-untouched consumer copy:

```
$ echo "<!-- kit moved ahead -->" >> templates/agent-comms/references/protocol.md
$ python3 scripts/rep_kit_render.py --check --remote --config <scratch>/rep-kit.config.yaml --out <scratch>/rendered
  DRIFT  <scratch>/rendered/example-representative/SKILL.md (kit-ahead)
consumer kit_version f2cba4a2d87f != live a842d3e337f9; re-render

6 of 7 file(s) drifted. Re-render with rep_kit_render.py and commit.
$ echo "exit=$?"
exit=1
```

Confirms AC6's second half: a kit-side template change makes
`--check --remote` report the consumer stale, naming it `kit-ahead` with
both `kit_version`s in the message, and exits `1`.

**A real, non-obvious detail surfaced by running this rather than just
reading the code:** `kit_version` is one hash computed over the whole kit
tree (not per-template), so bumping any single kit template also flips
every OTHER stamped file's `kit_version` field — which `--check`'s
byte-comparison sees as ordinary out-of-sync drift on all of them, on top
of the one file `--remote` specifically flags `kit-ahead`. The transcript
above is trimmed to the `kit-ahead` line for readability; the untrimmed
run reported "6 of 7 file(s) drifted" (5 stamp-only out-of-sync hits, one
`assets/render_board.py` staying `ok` because it's a byte-copy with no
stamp to shift, plus the one `kit-ahead` line) — all real, all exit `1`,
none contradicting AC6.

### Restoration proof

The template bump was reverted immediately after capturing the transcript
above:

```
$ git checkout -- templates/agent-comms/references/protocol.md
$ git status --short templates/
(empty — clean)
```

The scratch copy used for both runs is disposable and was never the
worked example's own `rendered/` tree — Rule 4/AC8's "no live rep files
modified" guarantee holds throughout this demonstration.

## Rule 5 — the personal-copy case (gitignored consumer skill)

Some consumers run a **personal, gitignored copy** of their representative
skill (a private notes dir or a local-only skill location) rather than —
or in addition to — a committed team-template copy. A scheduled CI job
(Rule 4) can never see this copy, because it is, by design, never
committed anywhere a CI runner checks out.

The rendered representative template's own **re-hydrate step** is the
mechanism that reaches this case, because it runs inside the rep's own
session rather than depending on any external trigger:

- **Run `rep_kit_render.py --check` on your own skill files every
  session** — this is a core re-hydrate step baked into the rendered
  template itself, not an optional habit.
- **On drift, surface it to your dev as an open ask** in the team room —
  never self-update the skill files without approval. This is the standing
  Tier-2 LEARN rule (skill/self-modification changes are proposed, not
  auto-applied) applied to the rep's own freshness, not an exception to it.
- For a project that runs both a personal copy and a team-template copy
  (the `governing_copy_note` config key exists for exactly this),
  state clearly which copy governs day-to-day operation, and treat the
  other as the one that gets updated on the normal committed-consumer
  cadence (Rule 4's CI recipe, once wired).

This is the only mechanism in the kit's design that reaches an uncommitted,
gitignored copy — everything else (drift-gate CI, `--check --remote`) only
works against something checked into a repo a workflow can read.

## Rule 6 — the two-copy project: personal render + dev-neutral team template

Since v1.2 (#236 items 4–5) a project that ships BOTH a shared team template
and per-dev personal copies renders both **from the same config**:

- **Team template** (committed, shared): `--dev-neutral`. Per-dev values
  render as placeholders (`your dev`, `<firstname>-…`), the per-dev clock is
  a fill-me, `standing_grants` renders as the empty SUDO-floor default, and
  `project_sections` are OMITTED with a pointer note — the lane-specific
  obligations (house sharpening, stewardship ledger, standing staff/asks)
  must appear only in the personal render. Check it with
  `--check --dev-neutral`; the stamp carries `render_mode: dev-neutral` and
  the checker refuses a cross-mode comparison with a single `mode-mismatch`
  result.
- **Personal copy** (local, usually gitignored — Rule 5): the default render,
  with `governing_copy_note` SET so the installed copy asserts its own
  authority ("this copy governs") instead of the template paragraph that
  defers to a copy that may no longer exist. Rule 5's freshness discipline
  applies unchanged.

Migration order for a project that previously hand-maintained the team
template: cut the personal copies over first (they carry the obligations),
then replace the hand-written team template with the `--dev-neutral` render —
diff it against the old file the same way step 3 diffs personal renders.

**Render from a merged ref.** Both renders must come from the kit's merged
main — never from a working tree sitting on an unmerged branch. `kit_version`
certifies sync against the tree you rendered from, not against canonical
main, so two consumers rendered from different trees can both report green
while disagreeing with each other. If an urgent fix forces an unmerged-branch
render, record the deviation in the consumer's NOTES/TRACEABILITY (or the
mirror's provenance marker) so the next `--check --remote` surprise has a
paper trail.

## Rule 7 — moving a running manager onto `manager_ctl.py`

A rep rendered before `manager_ctl.py` keeps working after a re-render, but
its room lacks the new files. On the first session after the re-render
(between sessions, per Rule 2):

1. Copy `templates/watch.json` into the room. Copy `templates/model-routing.md`
   over the room's copy only if the room's has no table yet (keep its
   `Source:` line; set `Checked:`).
2. Hand the dev the PreToolUse snippet from `references/manager-loop.md`
   § Hooks to merge into `.claude/settings.local.json`; the manager never
   edits its own settings.
3. Run `manager_ctl.py doctor` until it exits 0. Its FAIL lines are the
   checklist: a seed board (`updated <date/time>` still in `STATE.md`), a
   stale routing table, a missing hook.
4. Old ledger rows stay. The script reads the first `| when` table only, so
   rows written by hand under "Watched threads" are ignored. Move them into
   the ledger table (hand times such as `2026-12-01 ~05:40Z` or `04:50 UTC`
   parse); otherwise the first scripted sweep looks back 7 days. Its cutoff is
   the newest non-manual row in the ledger table.
5. Set `watch.calendar` (and `watch.bands.dead`, often `1h`) in the config
   and re-render, rather than editing `watch.json` by hand: a re-render
   rewrites the skill's `templates/watch.json`, not the room's copy, so copy
   it into the room again after a config change.

## Follow-up, not v1: the `--remote` no-checkout fallback

`rep_kit_render.py --check --remote` compares the consumer's stamped
`kit_version` against the **live kit source at the local checkout the
script itself lives in** (`--kit-root`, defaulting to the script's own
parent tree). This is sufficient for the primary case: an operator running
the check from a local this toolkit checkout, or a CI job that
checks out both repos.

**Not built in v1, and explicitly a documented follow-up:** a fallback path
for a consumer that has *no* local kit checkout at all — e.g. `git
ls-remote` against this toolkit's remote to fetch just the current
`main` tree-hash-equivalent, without requiring a full checkout on disk.
This would let a bare `--check --remote` work for a consumer with only the
rendered output and no kit source nearby. It is out of scope for v1
because every consumer scenario this kit currently targets (the worked
example, and the three named migration candidates) does have a reachable
kit checkout — either the operator's own, or a CI job's checked-out copy.
Treat this as a named gap, not an oversight: if a future consumer genuinely
has no checkout access, that's when this fallback becomes worth building.

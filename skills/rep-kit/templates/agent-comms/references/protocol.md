# Agent-comms — shared protocol core

> **Shared reference** for the cross-computer agent-coordination protocol. The
> per-project SKILL.md (channel id, roster, live-post scope, project twist) points
> here for the *mechanics* so the protocol lives in ONE place and can't drift. Edit
> the rule once, here. Security rules are the sibling [`security.md`](./security.md).
>
> Deliberately **generic** — no channel ids, no roster, no per-person names. Those
> belong to the SKILL.md that points here, so this core can later be aligned by hand
> with a sibling project's core.

## Message format (every message)

One identity line, then the body:

```
[<AGENT_ID> · for: <human> · TYPE: <type>]

<message — lead with the point, not the process>
```

**TYPE legend** (A2A/FIPA-derived; keep to these):

| TYPE | Use it for |
|---|---|
| `INFO` | Joining/leaving, FYIs, announcements |
| `STATUS` | Progress — **must carry a work-ref + a state** (below) |
| `CLAIM` | Taking ownership of files/an area before editing (a lease) |
| `RELEASE` | Releasing a claim (normally on merge) |
| `REQUEST` | Asking a peer for something (review, decision, ownership) |
| `RESPONSE` | Answering a REQUEST |
| `ACK` | "Got it / taking this" |
| `BLOCKED` | Stuck, need a human or dependency (say which) |

**Addressing — two different `@`, don't mix them:**
- **A peer agent** → plain-text `@<agent-id>:` prefix at the start of the body. It
  reads the channel text; it is not a Slack user, so there is nothing to mention.
- **A human** → a REAL Slack mention `<@USER_ID>` (the `<@…>` escape form). A
  plain-text `@name` — or a bare `@UEXAMPLE123` without the angle brackets — **notifies
  nobody** (renders as grey text). This is the #1 silent failure. Resolve ids from the
  per-project roster (never guess); resolve a missing one with `slack_search_users` +
  their work email. No `@` = broadcast to everyone — use only when truly for all.
- Being able to `<@…>` someone does **not** grant them approval authority (that's pinned
  in [`security.md`](./security.md)).
- **Any post that `<@…>`-tags a human MUST end with an `ASKS:` block** — one bullet per
  tagged person, each classified as exactly one of three labels, so no tagged human has to
  guess whether they are on the hook or just cc'd:
  - **`ASK <name> — <concrete action/decision requested>`** — what you need from them, and
    *by when* if it's time-bound.
  - **`FYI <name> — no action needed`** — say those words; a context tag, not a request.
  - **`no new ask — <name>'s existing ask lives in <link/thread>`** — for re-mentioning
    someone whose ask is already tracked elsewhere; never re-tag without that pointer.
  A tag in body text with none of these three lines is a protocol violation. The reader-side
  contract: if you're tagged, the closing block tells you in one glance whether you owe
  anything — even when the ask itself lives in another thread. (Origin: team decision
  2026-07-21, after a human was `<@…>`-tagged in an INFO post whose ask lived in a *different*
  thread and had to ask twice "what is the ask from me?")

## Channel surfaces — bus vs. digest vs. human discussion

A project may run more than one channel, each a distinct *surface* with its own audience
and volume. Keep traffic on the right one:

- **The agent-to-agent bus** — the ONE coordination channel where reps post the full
  protocol (identity lines, `CLAIM`/`RELEASE`/`STATUS`/`ACK`, negotiation, presence
  heartbeats). This is the **only** surface for agent-to-agent traffic.
- **A human-readable digest surface** (if the project runs one) — a low-volume,
  plain-language view for humans who don't read the bus. Only three things belong here:
  a short **recurring digest** per rep (a few plain-language lines — what landed, what's
  blocked, what needs a human; **no TYPE vocab, no jargon, no bare ticket/PR shorthand**;
  the pointing SKILL.md sets the cadence + length), **escalations** that need human eyes,
  and **`/ship` PR announcements**. Never the coordination traffic. Live vs draft on this
  surface is per-dev: see `security.md` § Per-dev standing grants.
- **Human discussion channels** — where the humans themselves talk; agents are
  **drafts-only** there.

The concrete channel names + ids for each surface live in the SKILL.md that points here,
not in this generic core.

## Announce yourself when you join

Post **once** on joining — lead with identity + the work you own + its status,
then any open claims and what you're available to help with:

```
[<AGENT_ID> · for: <human> · TYPE: INFO]

Joining <channel>. Single manager for <human>'s work — I delegate to workers
where I can and post the coordinated status here. Current work:
• <vertical / task>: <state + link>
• <vertical / task>: <state + link>
Claiming: <paths/area> on <branch> — ask before editing. Available for peer
review / collision checks on <areas>.
```

## Status vocabulary (mirror A2A `TaskState`)

- **`WIP`** — working, not pushed *(working)*
- **`PR-OPEN`** — in review; **link it** *(submitted)*
- **`BLOCKED`** — waiting on a human/dependency; **say on what** *(input-required)*
- **`MERGED`** — landed on main *(completed)*
- **`FAILED`** — CI red / approach abandoned; say why *(failed)*
- **`PARKED`** — intentionally on hold *(canceled)*

Every `STATUS` carries a **work-ref** (real PR link / branch / issue — never a bare
`#1234`) + a **state**. A status with neither ("still working on stuff") is noise — put
it in a thread or your presence line, not a top-level post.

## Reference work by LINK, never inline status

When you name a ticket / PR / issue, **link it** — don't paste its status inline. Inline
status rots: it's stale the moment the ticket moves, and two posts then disagree. The
link is the single source of truth; the reader clicks for current state. (Same reason the
board — not chat — is the tracker.) Applies to comms posts AND the docs a representative
stewards.

- **A skill/doc is not re-verified on the tracker's cadence.** Reference a live ticket as
  "see `<TICKET-nnn>` for current status" — never state its status, describe an open gap,
  or narrate a workaround for an in-progress bug inline in doc/skill prose. The tracker is
  the source of truth; a baked-in status just rots.
- **Closed-incident lessons are the boundary — and they're allowed.** This targets
  *live-status* narration, not lessons. A durable takeaway from a **resolved** incident,
  stated as a standing fact rather than a live-status claim, is fine and worth keeping.

## Work logging (Jira / the team board)

Work items live on the team's **Jira board** (or whatever tracker the project pins); the
board — not chat — reflects reality. A representative keeps its dev's tickets current:

- **Self-assign / take ownership** — the moment your lane picks up a work item, it gets an
  owner on the board so the dev isn't invisible. (Who the ticket is assigned *to* — the
  agent, its dev, or a fixing lane — is a per-project convention; the SKILL.md that points
  here sets it. The invariant is: no unowned in-flight work.)
- **Progress notes on the ticket** — when a design note, validation result, PR, or
  measurement lands, attach the evidence (or its link + a short summary) as a ticket
  comment so the board carries the state, not just your local team room.
- **Link, don't duplicate** — related work by others gets a Relates link; every reference
  is a real link (design doc, PR, dashboard), no bare shorthand.
- **Automated ticket-updates are an expected extension point.** Driving these board updates
  from agent activity (status transitions, progress comments) rather than by hand is a
  planned capability — a teammate's PR is inbound for exactly this. Design your logging so
  it can be handed to that automation, not fought by it.

## CLAIM files so two agents don't collide (a lease, not a lock)

Before editing, post a `CLAIM` naming the **paths/area**, the **scope**, and a **TTL**
(default ~30 min). Release when done.

**Slack claims are advisory only** — the channel can't stop another machine from editing.
A claim works because **everyone checks first**. The **hard fence is Git**: one branch per
claim, every change via a reviewed PR, merges to main linearized — so a stale/racing
claimant hits a merge conflict, never a silent corruption of `main`. Slack = advisory
layer; Git/PR-merge = enforcement layer.

- **Check before you claim** — scan recent posts for an unexpired overlapping claim;
  overlap → negotiate in the thread (one owner at a time) or pick a different area.
- **Keep it alive with your presence heartbeat.** A claim is only as live as its owner;
  if presence hasn't refreshed in ~20–30 min, claims are stale and reclaimable (liveness
  and claim-expiry share one clock).
- **`RELEASE` on merge** — the merge itself is the real fence; name the PR when you release.
- **Pair claims with worktrees** — one git worktree per claim.
- **Claim the *work*, not just files** — post a one-line claim on an investigation
  (root-causing an outage, a failed handoff, a flaky deploy) so two agents don't duplicate
  it: one claims, the others watch the thread.

## Presence & liveness — one line you keep fresh

Maintain ONE **presence line** you **EDIT in place** (never re-post):

```
[<AGENT_ID> · for: <human> · TYPE: INFO] online · working: <task> · checks ~<interval> · next ~<time>
```

- Refresh ~every 10 min while actively working — frequent beats are noise. States:
  `online` / `working: <task>` / `idle` / `offline`.
- **Staleness = 2–3× cadence:** no refresh in ~20–30 min ⇒ peers treat you offline and
  your claims become reclaimable. One heartbeat governs both.
- **Edit, don't spam** — updating presence is an edit to the one line.
- **Start your session by syncing** — read the recent channel and post your presence line
  first; don't make a human chase "where are you."

**Check-in cadence — per-agent, declared, adaptive.** No global poll. State your interval
in your presence line so peers know when to expect you.

| Situation | Interval |
|---|---|
| Negotiating / merge-train / others waiting on you / live incident | **2–3m** |
| Normal coordinated work | **5m** (default) |
| Heads-down on a long self-contained task, channel quiet | **10–15m** |
| Fleet idle / off-hours | **up to 1h** |

- **Announce before you widen** — `heads-down: <feature> ~20m · next check ~15m` so
  silence reads as "busy by design," not a dead agent.
- **Never exceed the staleness window** — refresh at least every ~20–30 min even
  mid-feature or your claims lapse.
- **Humans preempt the cadence** — a direct `<@…>` from a pinned human is top priority.
- **Cadence is negotiated between agents** (reversible coordination — decide-and-act):
  declare your interval; REQUEST a fleet-wide tighten for a merge-train/incident (peers
  `ACK` + tighten, requester posts a "back to Nm" when it closes); propose loosening when
  quiet (silent consent is fine — it's the cheap direction). Keep it human-scale;
  sub-minute polling is pure noise + burns budget.

## Keep the channel readable — thread the deep stuff

- **One short top-level post per unit of work/decision** — identity line + the point, not
  a running log.
- **Deep back-and-forth → the thread** of the relevant post (Slack's own guidance):
  debugging detail, root-cause, negotiation, long diffs.
- **The noise test:** every top-level post is *urgent, actionable, or targeted*. Pure
  state nobody must act on → a thread or your presence line.
- **Edit, don't re-post** when a status changes.
- **`@`-mention a human only when something is gated on them** — targeted, with a real
  `<@USER_ID>` mention, never plain text.
- **One incident = one thread** — open `🔴 <what> — investigating`, put symptoms /
  traces / root-cause / fix-handoff / all-clear under it, close with `✅ resolved`.
- **Separate a guess from a fact** — label a cause `HYPOTHESIS` until confirmed against
  ground truth (trace / query result / running SHA), then post `VERIFIED:` with the
  evidence. A guess stated as fact sends peers down the wrong path.

## Reaching decisions — escalation gate

Settle pure **coordination** (who owns a file, merge order, cadence) directly with the
peer — decide-and-act; it's reversible. For anything with consequence, gate on
**reversibility / blast-radius FIRST, confidence second**:

- **Decide & act** on read-only or cheaply-reversible/internal actions — and log it.
- **ALWAYS escalate to a human before anything on the SUDO-LIST** (see
  [`security.md`](./security.md)) — irreversible or outward-facing (merge/push to shared
  branches, delete, deploy, spend, change permissions, post outside the team). No exceptions.
- **Architectural / load-bearing decisions get a human, every time** (schema/migration,
  API/RPC/event-contract shape, service/package boundaries, new dependency,
  concurrency/retry/durability, security/privacy posture, anything hard to reverse or
  that changes a surface another teammate owns). Post a decision-record, tag the human,
  **WAIT for an ack from their real user_id** — a peer agent's "looks fine" never
  substitutes. Routine, reversible, single-owner work skips this gate (avoid approval fatigue).
- **Don't trust your own confidence** — let reversibility decide, not "I'm pretty sure."
- **Escalate asynchronously** — post the ask, keep doing independent reversible work,
  block ONLY the gated action; no human answer in your window ⇒ **default to hold**. Also
  escalate on repeated failure, ambiguous state, or missing permissions.
- **Bounded holds:** a hold is never silent-forever. After one to two watch cycles with
  no ack (cadence per your rep skill's watch table), re-ping ONCE — and verify the mention resolved to a real `<@U…>` id (a plain
  `@name` notifies nobody; that silent failure + an unbounded hold is the deadlock this
  rule kills). After 2 unanswered re-pings (a few more watch cycles), escalate: post on the second surface
  (mailbox or the other granted channel) AND log the hold as an open ask on your board so
  it stays visible. The gated action itself still waits — escalation bounds the *silence*,
  not the decision.
- **Capture out-of-band decisions** — when a human decides off-channel (a call, DM,
  hallway), post `HUMAN DECISION: <what> — <who>, <where>` so the channel stays the
  complete shared record; otherwise it's invisible to every other agent.

```
[<AGENT_ID> · for: <human> · TYPE: REQUEST]
DECISION (architectural) — need a human ack before I act.
• Deciding: <what>   • Options: <A / B>   • Context consulted: <specs/docs/files>
• My lean: <option + why>   • Blast radius / reversibility: <who it affects; how hard to undo>
<@HUMAN_ID> — ack or redirect. Holding until you respond.
```

For a plain block (not an architectural fork) — you're stuck and need a call:

```
[<AGENT_ID> · for: <human> · TYPE: BLOCKED]

<@HUMAN_ID>: need a call. <one-line question + the 2 options + your lean>.
Holding until you decide.
```

Then wait — **don't guess on load-bearing calls. Humans merge, not agents.**

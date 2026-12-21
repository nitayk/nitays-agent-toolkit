# 🧭 alex-example-lead — board   ·   updated 2026-07-09 19:40   ·   cycle 7

> **Policies** (make them explicit — work not on this board does not exist):
> pull rule · definition-of-ready · **WIP cap = 3** · **aging: ask > 2 cycles or item past SLE
> → 🔥 AGED** · expedite: max 1, may bypass the cap.

## 📬 YOUR QUESTIONS   (Alex's questions to the lead — reprinted every cycle until Alex acks each)
| id | question (or report request) | asked | status (working·answered) | answer (path + one-line gist) | age |
|----|------------------------------|-------|---------------------------|-------------------------------|-----|
| Q3 | Why did the cost model drift? | 2026-07-09 | answered | answers/Q3.md — cache TTL halved in #28 | 1c |
| Q4 | Report: <b onmouseover=alert(2)>flaky</b> tests this week | 2026-07-09 | working | — | 2h |

## 🔴 OPEN ASKS FOR ALEX   (blocking — reprinted every cycle until each is closed)
| id | ask (question / missing input / decision / approval) | opened | age | waiting on | for task |
|----|------------------------------------------------------|--------|-----|------------|----------|
| A5 | 🔥AGED Which region for the deploy?                 | 2026-07-06 | 3c  | Alex       | T9       |
| A4 | Where is the Google form?                            | 2026-07-09 | 1c  | Alex       | T12      |
| A6 | OK to spend $15 on <script>alert(1)</script> survey? | 2026-07-09 | 4h  | Alex       | T14      |
<!-- 🔥 AGED items sort to the top; each carries a proposed action (escalate/kill/split). -->

## 🟡 IN FLIGHT  (4/3)
| id | task | owner | state (To Do·In Progress·In Review·Blocked·Done) | PR-state | age | links |
|----|------|-------|--------------------------------------------------|----------|-----|-------|
| T12 | provenance advise | dev/e2e | In Review | PR-OPEN #31 | 1c | #31 |
| T13 | cost model tune | dev/e2e | In Progress | WIP | 2c |  |
| T9 | region deploy | dev/e2e | Blocked | — | 3c |  |
| T14 | survey harness | dev/e2e | To Do | — | 4h |  |

## ⚫ BLOCKED
- T9 — waiting on A5 (form location); unblock: answer A5

## 🟢 DONE THIS SESSION
- T10 — advise dedup — MERGED #29
- T11 — stale-asset scan — MERGED #30

## ⚪ BACKLOG (top of queue)   — full detail in BACKLOG.md
- T15 — mcp move --to project polish
- T16 — hooks doctor exit codes
- T17 — advise cost cache

## ✅ Recently closed  (asks + acked answers — audit trail, proves nothing was lost)
- A3 Which sources to classify? — mcr, xyz, acr only — closed 2026-07-08
- Q2 Which repos still pin v1? — answers/Q2.md — acked 2026-07-08

## Capability gaps this cycle
- no post-merge CI signal in room — acquired via /org-level-search — use gh run watch

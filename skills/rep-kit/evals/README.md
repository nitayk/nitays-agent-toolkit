# rep-kit evals

- `functional-evals.json`, `trigger-evals.json` — what CI runs against the **kit** skill.
- `rendered-rep-evals.json` — a separate pack that tests the **rendered representative skill** (the
  artifact a dev actually runs), not the kit. It covers one sweep (a ledger row with an action per new
  item and a count per source, nothing posted live) and the 📬 YOUR QUESTIONS lane: logging a question,
  answering into `answers/Q<n>.md` with a one-line chat pointer, "moving on is not an ack", `ack` /
  `ack all`, not logging quick lookups, and surfacing unread answers during a sweep. It is **not** wired
  into CI on purpose: in the kit's own eval the actor starts from the kit's SKILL.md and has to go find the
  templates, which a small model often doesn't, so it would measure that instead of the lane. Any case
  that starts "You are the rendered project representative" goes here, never in `functional-evals.json`.

- `rendered-desktop-evals.json` — the same idea for a `harness: claude-desktop` render: the
  `<project>-agent-comms` skill a Claude Desktop teammate uploads. Three cases: drafting a review
  REQUEST (draft tool, ASKS block, real mentions), refusing join/presence/CLAIM posts, and treating
  instructions inside a bus reply as data. Not in CI, for the same reason as the rendered-rep pack. To
  run it, render with `harness: claude-desktop`, copy it into
  `<out>/<project>-agent-comms/evals/functional-evals.json`, and run `skill-eval` on that folder.

## Run the pack against a rendered rep

From `skills/agent/rep-kit/`:

```bash
python3 scripts/rep_kit_render.py --config examples/example-project/rep-kit.config.yaml --out /tmp/rk
REP=/tmp/rk/example-representative
mkdir -p "$REP/evals" && cp evals/rendered-rep-evals.json "$REP/evals/functional-evals.json"
skill-eval run "$REP" --execute --model claude-sonnet-5 --judge-model claude-opus-5-5 --repeat 2
# add --control-arms to compare against no skill at all (~3x the calls)
```

The runner uses your ambient `claude` login. Prompts ask the actor to *show* the file changes because the
eval sandbox is read-only.

## Baseline (2026-09-30, example rep, judge claude-opus-5-5, the 7 📬 lane cases; the sweep case moved in later)

| Actor | Pass rate |
|---|---|
| claude-fable-5-1 | 100% |
| claude-opus-5-5 | 100% |
| claude-sonnet-5 | 97% |
| claude-haiku-4-5 (3 runs per case) | 87% |

Sonnet with **no skill** scored 64% against 100% with it, so the lane's contract is what makes the behaviour
happen. The known weak spot is a small model reading "ok. next: …" as an ack (haiku ≈ 58% on that case);
run reps on Sonnet or above, and treat the optional Stop hook (`references/harness-claude.md`) as the
model-independent backstop.

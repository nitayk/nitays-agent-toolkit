# Model routing — <agent_id>
<!-- Every worker launch takes Model and Effort from its Kind row; manager_ctl.py's PreToolUse hook refuses a launch without model, effort and `Kind:`, or off this table without an `off-table: <reason>` line. One source of truth: the table at Source (the shared model-routing.md); this seed is only a bootstrap copy of its Kind, Model and Effort. `manager_ctl.py doctor` fails when this table differs from Source, and `doctor --refresh-routing` copies Source's table in (keeping this header) and sets Checked; where Source does not resolve, doctor fails once Checked is older than 14 days. Pick the cheapest row that can do the task. `mechanical` is lookups, polling and status checks; merging main, regenerating goldens, test runs and sweeps that edit files are `impl-thin`. -->

Source: <model_routing_source>
Checked: <date>

| Kind | Model | Effort | Vehicle | Escalate-to |
|---|---|---|---|---|
| `design` | opus | high | background subagent | xhigh, long-horizon design or build loops only |
| `premise-challenge` | opus | high | background subagent | xhigh only with an eval |
| `impl-spec` | haiku | low | background subagent | sonnet high after 2 failures |
| `impl-thin` | sonnet | medium | background subagent | sonnet high after 1 failure, then opus high |
| `review` | opus | medium | background subagent | fable on high-blast-radius or review round 3 |
| `review-security` | opus | high | background subagent | opus with xhigh on auth, crypto, payment, allowlist diffs |
| `qa` | sonnet | medium | background subagent | opus high |
| `research-web` | sonnet | medium | inline | opus medium |
| `mechanical` | haiku | low | inline or background subagent | sonnet low |
| `memory-write` | haiku | low | inline | sonnet low |
| `docs-edit` | sonnet | medium | background subagent | opus medium |
| `manager` | opus | medium | the session itself; for a hard, high-stakes call, use one separate Opus review agent (Agent tool, model: opus, effort: medium, prompt starting Kind: review) | opus high |

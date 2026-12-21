# rep-kit core provenance

The generic comms cores (`templates/agent-comms/references/{protocol,security,THREAT-MODEL}`)
and the SKILL.md templates were extracted from several converged project
representative stacks and generalised: channel ids, rosters, per-person names and
project codenames were removed, and the per-project parts became config slots.

- `assets/render_board.py` is shared with a manager skill in the toolkit this kit was
  lifted from; edit it at the source and port down (see the header in the file).
- Added on top of the extracted baseline: a "never touch another agentic session's
  work" hard rule (security core); a standing-grants registry table rendered from
  `config.standing_grants`; tracker wording kept tracker-agnostic (board ids come from config).
- Example ids in this kit are obviously fake placeholders (for example `UEXAMPLE123`).

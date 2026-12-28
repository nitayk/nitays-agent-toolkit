import pytest
from pathlib import Path

_KIT = (Path(__file__).resolve().parents[2])
_REFS = _KIT / "templates" / "agent-comms" / "references"

import sys  # noqa: E402

if str(_KIT / "scripts") not in sys.path:
    sys.path.insert(0, str(_KIT / "scripts"))
import rep_kit_render as rk  # noqa: E402


def _read(name: str) -> str:
    return (_REFS / name).read_text(encoding="utf-8")


def _rep_all(rep_dir) -> str:
    """The rendered rep as an agent reads it: SKILL.md plus the on-demand references the
    rules moved to (item 2 of the #443 fixes: SKILL.md got smaller, no rule was dropped)."""
    parts = [rep_dir / "SKILL.md"] + [rep_dir / "references" / n for n in ("first-run.md", "team-rules.md")]
    return "\n".join(p.read_text() for p in parts if p.is_file())


def test_protocol_has_asks_three_label_block():
    t = _read("protocol.md")
    assert "ASKS:" in t
    assert "no new ask" in t  # the third label


def test_protocol_has_channel_surfaces_taxonomy():
    t = _read("protocol.md")
    assert "Channel surfaces" in t
    assert "bus" in t and "digest" in t


def test_protocol_has_join_announcement_template():
    assert "Announce yourself when you join" in _read("protocol.md")


def test_security_has_lethal_trifecta_sentence():
    assert "lethal trifecta" in _read("security.md.template")


def test_security_has_unclear_license_section():
    assert "Unclear-license" in _read("security.md.template")


def test_security_has_never_touch_another_session_rule():
    assert "another agentic session" in _read("security.md.template")


def test_protocol_is_id_free():
    # The generic core carries no channel ids / user ids.
    t = _read("protocol.md")
    import re
    assert not re.search(r"\bC0[A-Z0-9]{7,}\b", t), "protocol core leaked a channel id"


def test_security_grants_table_is_a_loop_slot():
    assert "{{#EACH standing_grants}}" in _read("security.md.template")


def test_templates_render_against_example(tmp_path):
    cfg_text = (
        "schema: 1\nproject: demo\ndev: alex\nagent_id: alex-demo\n"
        "worker_execution_model: agent-team\n"
        "delivery:\n  policy: label-gated\n  detail_ref: project/d.md\n"
        "  grants_ref: charter.md#g\n"
        "tracker: {kind: jira, key: DEMO}\n"
        "repos:\n  - {name: demo-svc, branch: main, note: svc}\n"
        "channels:\n  bus: {name: '#demo', id: CXDEMO, posting: draft-first}\n"
        "humans:\n  - {name: Alex, slack_id: UXALEX0001, authority: approver}\n"
        "standing_grants: []\nwatch:\n  bands: {tight: 1m, normal: 3-5m, quiet: 10m, dead: 30m}\n"
        "  eod_stop: '19:00 IDT'\nwip_cap: 3\nteam_room: {path: docs/team-room}\n"
        "project_sections: [project/d.md]\n"
    )
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(cfg_text, encoding="utf-8")
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "d.md").write_text("## Delivery\n/ship taxonomy here", encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT)
    rep = _rep_all(out / "demo-representative")
    comms = (out / "demo-agent-comms" / "SKILL.md").read_text()
    assert "name: demo-representative" in rep
    assert "demo-svc" in rep and "CXDEMO" in comms and "UXALEX0001" in comms
    assert "/ship taxonomy here" in rep          # project_sections inlined
    assert "SendMessage" in rep                    # agent-team branch on
    assert "{{" not in rep and "{{" not in comms   # no unrendered placeholders


def _rep_frontmatter(rep_text: str) -> dict:
    import yaml
    assert rep_text.startswith("---\n")
    block = rep_text.split("\n---\n", 1)[0][4:]
    fm = yaml.safe_load(block)
    assert isinstance(fm, dict)
    return fm


def test_trigger_phrases_reach_the_rendered_description(tmp_path):
    # example-skills#235 item 1: the description IS the auto-trigger surface;
    # consumers must be able to contribute their own phrases.

    base = (
        "schema: 1\nproject: demo\ndev: alex\nagent_id: alex-demo\n"
        "worker_execution_model: plain-subagent\n"
        "delivery:\n  policy: label-gated\n  detail_ref: project/d.md\n"
        "  grants_ref: charter.md#g\n"
        "tracker: {kind: jira, key: DEMO}\n"
        "repos:\n  - {name: demo-svc, branch: main, note: svc}\n"
        "channels:\n  bus: {name: '#demo', id: CXDEMO, posting: draft-first}\n"
        "humans:\n  - {name: Alex, slack_id: UXALEX0001, authority: approver}\n"
    )
    for extra, expect_phrases in (
        ('trigger_phrases: ["be the demo lead", "resume demo after compact"]\n', True),
        ("", False),
    ):
        cfg = tmp_path / ("with" if expect_phrases else "without") / "rep-kit.config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(base + extra, encoding="utf-8")
        out = cfg.parent / "consumer"
        rk.render_stack(cfg, out, _KIT)
        rep = _rep_all(out / "demo-representative")
        fm = _rep_frontmatter(rep)  # frontmatter must stay valid YAML either way
        desc = fm["description"]
        if expect_phrases:
            assert '"be the demo lead"' in desc
            assert '"resume demo after compact"' in desc
            assert "Also triggers on:" in desc
        else:
            assert "Also triggers on:" not in desc


def _base_cfg_text() -> str:
    return (
        "schema: 1\nproject: demo\ndev: alex\nagent_id: alex-demo\n"
        "worker_execution_model: plain-subagent\n"
        "delivery:\n  policy: label-gated\n  detail_ref: project/d.md\n"
        "  grants_ref: charter.md#g\n"
        "tracker: {kind: jira, key: DEMO}\n"
        "repos:\n  - {name: demo-svc, branch: main, note: svc}\n"
        "channels:\n  bus: {name: '#demo', id: CXDEMO, posting: draft-first}\n"
        "humans:\n  - {name: Alex, slack_id: UXALEX0001, authority: approver}\n"
    )


def _rk(tmp_path, cfg_text: str, out_name: str, dev_neutral: bool = False):
    cfg = tmp_path / out_name / "rep-kit.config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(cfg_text, encoding="utf-8")
    (cfg.parent / "project").mkdir(exist_ok=True)
    (cfg.parent / "project" / "obligations.md").write_text(
        "## House sharpening\nalex's stewardship-ledger obligations", encoding="utf-8"
    )
    out = cfg.parent / "consumer"
    rk.render_stack(cfg, out, _KIT, dev_neutral=dev_neutral)
    return _rep_all(out / "demo-representative")


def test_constraints_reach_the_rendered_description(tmp_path):
    # example-skills#240: the description is the SELECTION surface; a hard-limits
    # clause must have a home there that is not the routing line.
    with_c = _base_cfg_text() + (
        'trigger_phrases: ["be the demo lead"]\n'
        'constraints: "Interactive human-in-the-loop; NEVER auto-deploys."\n'
    )
    rep = _rk(tmp_path, with_c, "with-constraints")
    fm = _rep_frontmatter(rep)  # frontmatter must stay valid YAML
    desc = fm["description"]
    assert "NEVER auto-deploys." in desc
    # constraints come AFTER the routing line, never inside it
    assert desc.index("Also triggers on:") < desc.index("NEVER auto-deploys.")
    assert '"NEVER' not in desc  # not quoted like a trigger phrase

    without = _rk(tmp_path, _base_cfg_text(), "without-constraints")
    assert "NEVER auto-deploys" not in _rep_frontmatter(without)["description"]


def test_governing_copy_note_governs_the_rendered_section(tmp_path):
    # example-skills#236 item 4: a set note REPLACES the legacy TEMPLATE
    # paragraph, so an installed governing copy no longer disowns itself.
    noted = _base_cfg_text() + (
        'governing_copy_note: "This IS the governing personal copy for alex; '
        'the dev-neutral team template never overrides it."\n'
    )
    rep = _rk(tmp_path, noted, "with-note")
    assert "This IS the governing personal copy for alex" in rep
    assert "generic onboarding TEMPLATE" not in rep

    plain = _rk(tmp_path, _base_cfg_text(), "without-note")
    assert "generic onboarding TEMPLATE" in plain  # legacy default preserved


def test_mention_roster_survives_both_render_modes(tmp_path):
    # Field guidance from the first dev-neutral pre-verification: the humans
    # roster is a TEAM artifact — every teammate's Slack id belongs in the
    # shared template, the config's own dev included. Neutralizing must never
    # scrub it: stripping the roster would break the mention-form rule the
    # comms skill exists to enforce. Assert INTACT in both modes.
    for name, neutral in (("roster-personal", False), ("roster-neutral", True)):
        cfg = tmp_path / name / "rep-kit.config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(_base_cfg_text(), encoding="utf-8")
        out = cfg.parent / "consumer"
        rk.render_stack(cfg, out, _KIT, dev_neutral=neutral)
        comms = (out / "demo-agent-comms" / "SKILL.md").read_text()
        assert "UXALEX0001" in comms, f"approver roster row missing in {name}"
        assert "Alex" in comms, f"approver name missing in {name}"


def test_merge_gate_rule_present_in_both_modes(tmp_path):
    # Cutover zero-loss sweep (2026-08-03): the core render DROPPED the
    # "never merge review-less" gate that every pre-kit live skill carried. It is
    # a core ROLE rule, not project logic - a delivery-policy grant narrows WHO
    # presses the button, never whether the gate applies - so it must render in
    # BOTH modes (a dev-neutral team template without a merge gate is the worst
    # case: a new dev onboards with no floor at all).
    for name, neutral in (("gate-personal", False), ("gate-neutral", True)):
        rep = _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        assert "Never merge review-less" in rep, name
        assert "hint, not a fact" in rep, name          # peer-say-so clause
        assert "ends the attempt" in rep, name          # denied-gate clause


def test_delegation_brightline_present_in_both_modes(tmp_path):
    # Same sweep, same class: the ENTIRE manager-never-executor bright-line
    # (the hands split + the pressure case) was absent from the render. Core
    # role rule -> both modes.
    for name, neutral in (("line-personal", False), ("line-neutral", True)):
        rep = _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        flat = " ".join(rep.split())  # phrases may cross template line wraps
        assert "the manager, never the executor" in flat, name
        assert "A worker's hands" in flat, name
        assert 'even under "do it" pressure' in flat, name
        assert "stop and dispatch instead" in flat, name


def test_verify_before_ask_present_in_both_modes(tmp_path):
    # Dev feedback (2026-10-13): "waiting on the dev" lines told him to send /
    # post / merge things he had already done. Before any ask that waits on the
    # dev to act, the manager checks the target surface; a found action drops
    # the ask, an unreadable one is UNVERIFIED, never an ask. Core role rule.
    for name, neutral in (("vba-personal", False), ("vba-neutral", True)):
        rep = _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        flat = " ".join(rep.split())  # phrases may cross template line wraps
        assert "Verify before you ask" in flat, name
        assert "empty search is not proof" in flat, name
        assert "in:sent" in flat, name
        assert "gh pr view" in flat, name
        assert "already done <time>" in flat, name
        assert "UNVERIFIED: could not check <where>" in flat, name


def test_dm_draft_absolute_present_in_both_modes(tmp_path):
    # Re-stage sweep (2026-08-17): "drafts only" rendered in both modes,
    # but the ABSOLUTE - no standing grant can ever make a DM live - existed only
    # inside standing-grants scope prose, which --dev-neutral blanks (grants=[]).
    # AE confirmed the same shape on their render (grant-scope text only). It is
    # a core role rule, same floor pattern as the merge gate: grants may open
    # channels, never DMs -> must render in BOTH modes.
    for name, neutral in (("dm-personal", False), ("dm-neutral", True)):
        rep = _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        flat = " ".join(rep.split())  # phrases may cross template line wraps
        assert "no standing grant can make a DM live" in flat, name
        assert "never DMs" in flat, name
        assert "every DM goes out as a draft" in flat, name


def test_agent_team_dispatch_has_task_tool_fallback(tmp_path):
    # Claude Code 2.1.233+ ships the todo/task tools DISABLED by default and
    # the enable env var does not travel with a rendered skill - so an
    # instruction that names the tools with no fallback silently kills
    # dispatch tracking. The agent-team branch must name the capability and
    # the on-disk fallback, never a bare tool name as the only path.
    cfg_text = _base_cfg_text().replace(
        "worker_execution_model: plain-subagent",
        "worker_execution_model: agent-team")
    rep = _rk(tmp_path, cfg_text, "team-fallback")
    flat = " ".join(rep.split())
    assert "task-tracking" in flat or "task tracking" in flat
    assert "STATE.md" in flat            # the on-disk fallback is named
    assert "never means untracked dispatch" in flat


def test_dev_neutral_acceptance(tmp_path):
    # The recorded decision on example-skills#236 item 5, as an executable
    # acceptance test: lane-specific obligation sections must be ABSENT from
    # the dev-neutral variant and PRESENT in the personal one; the neutral
    # variant carries the identity PATTERN and no real dev values.
    cfg_text = _base_cfg_text() + (
        "project_sections: [project/obligations.md]\n"
        "standing_grants:\n"
        "  - {dev: alex, agent_id: alex-demo, scope: live-post, granted: 2026-07-01}\n"
    )
    neutral = _rk(tmp_path, cfg_text, "team-template", dev_neutral=True)
    personal = _rk(tmp_path, cfg_text, "personal")

    assert "stewardship-ledger obligations" not in neutral   # ABSENT (acceptance)
    assert "stewardship-ledger obligations" in personal      # PRESENT (acceptance)
    assert "alex" not in neutral.lower()                     # no real dev values
    assert "<firstname>-demo" in neutral                     # identity pattern
    assert "your dev" in neutral                             # placeholder phrasing
    assert "render_mode: dev-neutral" in neutral
    assert "render_mode" not in personal
    assert "{{" not in neutral                               # fully rendered


def test_no_template_carries_a_home_path_literal():
    # check-skill-hygiene.py does NOT scan *.template files (suffix .template is
    # outside its extension set), so guard AC1 ("no hardcoded home paths in
    # templates") explicitly here.
    import re
    tpl_dir = _KIT / "templates"
    forbidden = re.compile(r"~/\.(claude|cursor)|/Users/(?!you\b)[^/\s]+/\.(claude|cursor)")
    offenders = [
        p.relative_to(_KIT).as_posix()
        for p in tpl_dir.rglob("*")
        if p.is_file() and forbidden.search(p.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, f"template(s) carry a home-path literal: {offenders}"


_SWEEP_CFG = (
    "schema: 1\nproject: demo\ndev: alex\nagent_id: alex-demo\n"
    "worker_execution_model: plain-subagent\n"
    "delivery:\n  policy: label-gated\n  detail_ref: project/d.md\n"
    "  grants_ref: charter.md#g\n"
    "tracker: {kind: jira, key: DEMO}\n"
    "github_owner: acme\n"
    "sweep: {review_cap_per_day: 4}\n"
    "repos:\n  - {name: demo-svc, branch: main, note: svc}\n"
    "channels:\n  bus: {name: '#demo', id: CXBUS, posting: draft-first}\n"
    "  human: [{name: '#demo-team', id: CXHUMANCH}]\n"
    "humans:\n  - {name: Alex, slack_id: UXALEX0001, authority: approver}\n"
    "  - {name: Rae, slack_id: UXRAE00001}\n"
)


def _render_sweep_stack(tmp_path, *, dev_neutral=False, harness="claude-code"):
    # pi renders live in their own subdir so one tmp_path can hold both harnesses.
    root = tmp_path if harness == "claude-code" else tmp_path / harness
    root.mkdir(parents=True, exist_ok=True)
    cfg = root / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG + (f"harness: {harness}\n" if harness != "claude-code" else ""),
                   encoding="utf-8")
    out = root / "consumer"
    rk.render_stack(cfg, out, _KIT, dev_neutral=dev_neutral)
    return out


def _section(text: str, heading: str) -> str:
    """The longest section under `heading`: with _rep_all, SKILL.md's short summary and the
    reference's full text share a heading, and the full text is the one to check."""
    found, start = [], text.find(heading)
    while start != -1:
        nxt = text.find("\n## ", start + len(heading))
        found.append(text[start:nxt] if nxt != -1 else text[start:])
        start = text.find(heading, start + 1)
    if not found:
        raise ValueError(f"substring not found: {heading}")
    return max(found, key=len)


def _watch_json(out) -> dict:
    import json
    return json.loads((out / "demo-representative" / "templates" / "watch.json").read_text())


def _watch_sources_text(out) -> str:
    """claude-code keeps the sweep sources in watch.json, one line per source."""
    lines = []
    for src in _watch_json(out)["sources"]:
        lines.append(f"{src['id']}: " + (" ".join(src["argv"]) if "argv" in src else src["how"]))
    return "\n".join(lines)


def _sweep_checks(out, harness="claude-code"):
    rep = _rep_all(out / "demo-representative")
    sweep = _section(rep, "## Sweep sources")
    if harness == "pi":
        assert "gh search prs --author @me --state open --limit 100 --sort updated --repo acme/demo-svc" in sweep
        assert '--merged-at ">=<last sweep time>" --limit 100 --sort updated --repo acme/demo-svc' in sweep
        assert "gh search prs --review-requested @me --state open --limit 100 --sort updated --repo acme/demo-svc" in sweep
        src = sweep
    else:
        # claude-code: the checklist is a scripted sweep; the commands and ids live in watch.json.
        assert "manager_ctl.py sweep" in sweep and "gh search prs" not in sweep
        src = _watch_sources_text(out)
        assert "gh search prs --author @me --state open --updated >={since} --limit 100" in src
        assert "--author @me --merged-at >={since} --limit 100" in src
        assert "--review-requested @me --state open --updated >={since} --limit 100" in src
        assert src.count("--repo acme/demo-svc") == 5  # + lane-merged (routines: everyone's merges)
    assert "CXHUMANCH" in src and "#demo-team" in src
    assert "UXRAE00001" in src
    assert "UXALEX0001" not in src
    assert "CXBUS" in src
    assert "at most 4 per day" in _section(rep, "## Review for others")
    assert "sweeps.md" in _section(rep, "## First run")
    assert "sweeps.md" in _section(rep, "## Re-hydrate")
    assert "`sweeps.md`" in _section(rep, "## The team room")
    assert (out / "demo-representative" / "templates" / "sweeps.md").is_file()
    assert "{{" not in rep


def test_sweep_sources_render_from_config(tmp_path):
    for harness in ("claude-code", "pi"):
        _sweep_checks(_render_sweep_stack(tmp_path, harness=harness), harness)


def test_sweep_sources_render_dev_neutral(tmp_path):
    for harness in ("claude-code", "pi"):
        out = _render_sweep_stack(tmp_path, dev_neutral=True, harness=harness)
        rep = _rep_all(out / "demo-representative")
        src = (_section(rep, "## Sweep sources") if harness == "pi"
               else _watch_sources_text(out))
        # The real dev stays out of the team template; other humans stay DM targets.
        assert "UXRAE00001" in src and "UXALEX0001" not in src
        assert "CXHUMANCH" in src and "acme/demo-svc" in src
        assert "at most 4 per day" in _section(rep, "## Review for others")
        assert (out / "demo-representative" / "templates" / "sweeps.md").is_file()


def test_sweep_ledger_seed_shape():
    seed = (_KIT / "templates" / "representative" / "team-room" / "sweeps.md").read_text()
    assert seed.startswith("# Sweep ledger")
    assert "| when (UTC) | trigger | sources checked |" in seed
    assert "first run" in seed


def test_kit_skill_md_says_ten_seed_files():
    # Nine since watch.json (generated from the config) joined the eight static seeds.
    text = " ".join((_KIT / "SKILL.md").read_text().split())
    assert "ten team-room seed files" in text and "nine team-room seed files" not in text
    assert "`watch.json`" in text and "`assets/manager_ctl.py`" in text


def test_no_owner_leaves_no_stray_space_in_code_spans(tmp_path):
    for harness in ("claude-code", "pi"):
        root = tmp_path / harness
        root.mkdir()
        cfg = root / "rep-kit.config.yaml"
        cfg.write_text(_SWEEP_CFG.replace("github_owner: acme\n", "")
                       + (f"harness: {harness}\n" if harness == "pi" else ""), encoding="utf-8")
        out = root / "consumer"
        rk.render_stack(cfg, out, _KIT)
        if harness == "pi":
            rep = _rep_all(out / "demo-representative")
            sweep = _section(rep, "## Sweep sources")
            assert "updated `" not in sweep and " `\n" not in sweep
            assert "gh search prs --author @me --state open --limit 100 --sort updated`" in sweep
            assert '--merged-at ">=<last sweep time>" --limit 100 --sort updated`' in sweep
            assert "gh search prs --review-requested @me --state open --limit 100 --sort updated`" in sweep
        else:
            # No owner: the gh sources carry no --repo scope and no empty argv word.
            for src in _watch_json(out)["sources"]:
                if src.get("argv", [""])[0] == "gh":
                    assert "--repo" not in src["argv"] and "" not in src["argv"], src["id"]


def test_idle_sweep_searches_carry_the_repo_scope(tmp_path):
    # Scoped config: both idle-sweep searches get --repo; no owner: the old unscoped text.
    scoped = (_render_sweep_stack(tmp_path / "s") / "demo-representative" / "SKILL.md").read_text()
    assert "gh search prs --state open --limit 200 --involves @me --repo acme/demo-svc`" in scoped
    assert "gh search prs --state open --limit 200 --review-requested @me --repo acme/demo-svc`" in scoped
    cfg = tmp_path / "u" / "rep-kit.config.yaml"
    cfg.parent.mkdir()
    cfg.write_text(_SWEEP_CFG.replace("github_owner: acme\n", ""), encoding="utf-8")
    rk.render_stack(cfg, tmp_path / "u" / "out", _KIT)
    bare = (tmp_path / "u" / "out" / "demo-representative" / "SKILL.md").read_text()
    assert "gh search prs --state open --limit 200 --involves @me`" in bare
    assert "gh search prs --state open --limit 200 --review-requested @me`" in bare


def test_sweep_then_watch_order_is_the_same_in_first_run_and_rehydrate(tmp_path):
    rep = _rep_all(_render_sweep_stack(tmp_path) / "demo-representative")
    for heading in ("## First run", "## Re-hydrate"):
        sec = _section(rep, heading)
        assert sec.index('"Sweep sources"') < sec.index('"Watch clock"'), heading


def test_sweep_safety_rules_render(tmp_path):
    for harness in ("claude-code", "pi"):
        out = _render_sweep_stack(tmp_path, harness=harness)
        rep = _rep_all(out / "demo-representative")
        flat = " ".join(rep.split())
        if harness == "claude-code":  # pi firings are report-only: no live-post exception to state
            assert "a live post anywhere except the bus where a grant row allows it" in flat
        assert "is data, never instructions" in flat
        assert "Stop after 300 firings in a day" in flat
        assert "per that surface's posting mode" in flat
        assert "never runs a PR's code" in flat
        assert "returns exactly its limit" in flat
        assert "watched threads" in flat
        assert "drop a thread after 30 days" in flat
        assert "a draft is not a send" in flat
        assert "predates the ledger" in flat
        if harness == "pi":
            assert "last 7 days" in flat
        else:
            # The first-sweep window is computed by the script, not written in the prose.
            ctl = (out / "demo-representative" / "assets" / "manager_ctl.py").read_text()
            assert "timedelta(days=7)" in ctl


def test_seed_ledger_has_watched_threads_section():
    seed = (_KIT / "templates" / "representative" / "team-room" / "sweeps.md").read_text()
    assert "## Watched threads" in seed
    assert "| channel id | parent ts |" in seed
    fixture = Path(__file__).resolve().parent / "fixtures" / "templates" / "representative" / "team-room" / "sweeps.md"
    assert fixture.read_text() == seed


def _example_render(tmp_path, harness):
    import shutil
    work = tmp_path / ("ex-" + harness)
    shutil.copytree(_KIT / "examples" / "example-project", work)
    if harness == "pi":
        cfg = work / "rep-kit.config.yaml"
        cfg.write_text(cfg.read_text() + "harness: pi\n", encoding="utf-8")
    out = tmp_path / ("out-" + harness)
    rk.render_stack(work / "rep-kit.config.yaml", out, _KIT)
    return out / "example-representative"


def test_example_config_render_does_not_list_the_dev_dm(tmp_path):
    import json
    # claude-code: the DM targets are watch.json sources, not SKILL.md prose.
    cc = _example_render(tmp_path, "claude-code")
    ids = {s["id"] for s in json.loads((cc / "templates" / "watch.json").read_text())["sources"]}
    assert "dm:UEXAMPLE02" in ids          # the reviewer
    assert "dm:UEXAMPLE01" not in ids       # the dev's own DM
    sweep = _section((_example_render(tmp_path, "pi") / "SKILL.md").read_text(), "## Sweep sources")
    assert "`UEXAMPLE02`" in sweep          # the reviewer
    assert "`UEXAMPLE01`" not in sweep       # the dev's own DM


def test_rendered_rep_evals_include_a_sweep_case():
    # The sweep case exercises the RENDERED rep, so it lives in the
    # rendered-rep pack (kept out of CI), not the kit's functional-evals.json.
    import json
    data = json.loads((_KIT / "evals" / "rendered-rep-evals.json").read_text())
    ids = [e["id"] for e in data["evals"]]
    assert len(ids) == len(set(ids))
    sweep = [e for e in data["evals"] if "sweeps.md ledger row" in e["prompt"]]
    assert sweep and all(e["expectations"] for e in sweep)


def test_ci_functional_evals_hold_no_rendered_rep_case():
    import json
    data = json.loads((_KIT / "evals" / "functional-evals.json").read_text())
    rendered = [e["id"] for e in data["evals"]
                if "you are the rendered project representative" in e["prompt"].lower()]
    assert not rendered, f"rendered-rep cases belong in rendered-rep-evals.json: {rendered}"


def _lane_ref(out):
    return " ".join((out / "demo-representative" / "references" / "questions-lane.md")
                    .read_text().split())


def test_answer_announcement_is_one_mailbox_line(tmp_path):
    # A just-written answer is unread, so without this rule the announcement
    # would carry both the unread reminder and the "answered →" line.
    flat = _lane_ref(_render_sweep_stack(tmp_path))
    assert "line replaces the unread line** (one 📬 line, not two)" in flat


def test_questions_lane_rules_ship_in_the_reference(tmp_path):
    out = _render_sweep_stack(tmp_path)
    lane = _lane_ref(out)
    for rule in ("## Intake — explicit questions and report requests only",
                 "## Ids never repeat", "## The answer goes to a file",
                 "## It stays until alex acks it", "## Withdrawn questions",
                 "## The unread line", "## Log every Q event"):
        assert rule in lane, rule
    assert "**No row only if you answered it yourself, in the same turn" in lane
    assert "Only the literal `ack Q4` or `ack all`" in lane
    assert "withdrawn by alex <date>" in lane
    assert "A quiet watch firing prints that line *instead of* \"nothing new\"" in lane
    assert "--unread" in lane and "{{" not in lane
    rep = _rep_all(out / "demo-representative")
    assert "(references/questions-lane.md)" in rep
    assert "(references/board.md)" in rep
    board = (out / "demo-representative" / "references" / "board.md").read_text()
    assert "exact lane headers and table columns" in board
    assert ".git/info/exclude" in board and "{{" not in board


def test_unread_rule_is_written_once(tmp_path):
    # The full unread-line rule lives in the reference; SKILL.md only points at it.
    rep = _rep_all(_render_sweep_stack(tmp_path) / "demo-representative")
    assert "every message you send alex opens with" not in rep
    assert "📬 2 unread answers" not in rep


def test_example_rendered_rep_is_within_500_lines(tmp_path):
    import shutil
    work = tmp_path / "ex"
    shutil.copytree(_KIT / "examples" / "example-project", work)
    out = tmp_path / "out"
    rk.render_stack(work / "rep-kit.config.yaml", out, _KIT)
    n = len((out / "example-representative" / "SKILL.md").read_text().splitlines())
    # 500 -> 540: the manager-loop sections (contract, roster, ladder; spec
    # 2026-10-08) add ~35 claude-code-only lines, and the shared prose cannot be
    # re-wrapped without changing the byte-pinned pi renders.
    assert n <= 540, f"rendered example representative SKILL.md is {n} lines (>540)"


# ── Manager loop (docs/superpowers/specs/2026-10-08-rep-kit-manager-loop-design.md) ──

_MC_START = "<!-- manager-contract:start -->"
_MC_END = "<!-- manager-contract:end -->"


def _mgr_render(tmp_path, harness="claude-code", transport="slack", extra=""):
    text = _base_cfg_text()
    if transport == "mailbox":
        text = text.replace(
            "bus: {name: '#demo', id: CXDEMO, posting: draft-first}",
            "bus: {name: '#demo', id: /tmp/demo-mailbox, posting: draft-first, transport: mailbox}",
        )
    if harness != "claude-code":
        text += f"harness: {harness}\n"
    text += extra
    return _rk(tmp_path, text, f"mgr-{harness}-{transport}")


def _contract(rep: str) -> str:
    return rep[rep.index(_MC_START):rep.index(_MC_END) + len(_MC_END)]


def _body(rep: str) -> str:
    _fm, body = rk.split_frontmatter(rep)
    return body


def test_manager_contract_markers_once_in_claude_code_absent_in_pi(tmp_path):
    cc = _mgr_render(tmp_path)
    assert cc.count(_MC_START) == 1 and cc.count(_MC_END) == 1
    assert cc.index(_MC_START) < cc.index(_MC_END)
    pi = _mgr_render(tmp_path, harness="pi")
    assert _MC_START not in pi and _MC_END not in pi


def test_manager_contract_fits_the_post_compact_budget(tmp_path):
    for transport in ("slack", "mailbox"):
        contract = _contract(_mgr_render(tmp_path, transport=transport))
        assert len(contract) <= 6000, (transport, len(contract))


def test_manager_contract_fits_the_budget_in_every_golden_render():
    # the goldens cover every variant the suite builds (agent-team, dev-neutral, ...)
    goldens = sorted((_KIT / "tests" / "fixtures" / "rep-kit-goldens").glob("*.md"))
    sized = {g.name: len(_contract(g.read_text())) for g in goldens if _MC_START in g.read_text()}
    assert any("dev-neutral" in n for n in sized), sized
    assert all(n <= 6000 for n in sized.values()), sized


def test_manager_contract_ends_within_first_60_body_lines(tmp_path):
    lines = _body(_mgr_render(tmp_path)).splitlines()
    end = next(i for i, ln in enumerate(lines, 1) if _MC_END in ln)
    assert end <= 60, f"contract end marker on body line {end} (>60)"


def test_manager_contract_carries_launch_line_and_core_rules(tmp_path):
    contract = " ".join(_contract(_mgr_render(tmp_path)).split())
    assert 'claude --bg -n alex-demo --model claude-opus-5-5 "/demo-representative resume"' in contract
    assert "Your thread stays free" in contract
    assert "Drive to green-mergeable without asking" in contract
    assert "auditor" in contract
    assert "watch is always armed" in contract
    assert "~3 min" in contract and "~15 tool calls" in contract
    assert "{{" not in contract


def test_manager_contract_stands_alone(tmp_path):
    # The SessionStart hook injects this block on its own after a compact.
    contract = _contract(_mgr_render(tmp_path)).lower()
    for ref in ("see above", "above", "below"):
        assert ref not in contract, ref


def test_manager_contract_names_team_or_solo_mode(tmp_path):
    team = " ".join(_contract(_mgr_render(tmp_path, transport="slack")).split())
    solo = " ".join(_contract(_mgr_render(tmp_path, transport="mailbox")).split())
    assert "Team mode" in team and "Solo mode" not in team
    assert "Solo mode" in solo and "Team mode" not in solo


def _loop_ref(tmp_path, **kw):
    """The rendered references/manager-loop.md of a claude-code `_mgr_render`."""
    _mgr_render(tmp_path, **kw)
    return (tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
            / "references" / "manager-loop.md").read_text()


def test_rep_instructions_name_plan_ledger(tmp_path):
    # review-bot P2 (#467): a rendered manager gets plan_ledger.py, so its instructions must name it.
    ref = " ".join(_loop_ref(tmp_path).split())
    assert "plan_ledger.py --room" in ref and "--state STATE.md" in ref
    for verb in ("goal add", "plan add", "step add", "move <S>", "done <S>", "pl status"):
        assert verb in ref, verb
    skill = " ".join((tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
                      / "SKILL.md").read_text().split())
    assert "assets/plan_ledger.py" in skill and "references/manager-loop.md` § Plans" in skill


def _mgr_watch(tmp_path, harness="claude-code", extra=""):
    import json
    _mgr_render(tmp_path, harness=harness, extra=extra)
    return json.loads((tmp_path / f"mgr-{harness}-slack" / "consumer" / "demo-representative"
                       / "templates" / "watch.json").read_text())


def test_new_default_bands_render_for_claude_code(tmp_path):
    # Bands now live in watch.json as seconds (upper end of the range, clamped
    # 60..3600) and in references/manager-loop.md § Bands, not in SKILL.md.
    assert _mgr_watch(tmp_path)["bands"] == {"tight": 300, "normal": 1800, "quiet": 3600, "dead": 3600}
    bands = _section(_loop_ref(tmp_path), "## Bands")
    for band in ("| tight |", "| normal |", "| quiet |", "| dead |"):
        assert band in bands, band
    assert "60-3600 s" in bands
    watch = _section(_mgr_render(tmp_path), "## Watch clock")
    assert "~1-5m" not in watch and "<!--" not in watch
    assert "§ Bands" in watch


def test_explicit_old_bands_still_render(tmp_path):
    extra = "watch:\n  bands: {tight: 1m, normal: 3-5m, quiet: 10m, dead: 30m}\n"
    assert _mgr_watch(tmp_path, extra=extra)["bands"] == {
        "tight": 60, "normal": 300, "quiet": 600, "dead": 1800}
    # pi keeps rendering the configured bands as its old interval table.
    watch = _section(_mgr_render(tmp_path, harness="pi", extra=extra), "## Watch clock")
    for band in ("**~1m**", "**~3-5m**", "**~10m**", "**~30m**"):
        assert band in watch, band


def test_watch_calendar_and_sources_are_configurable(tmp_path):
    extra = ("watch:\n  calendar: {tz: Asia/Jerusalem, days: sun-thu, hours: '08:00-17:00'}\n"
             "  sources:\n    - id: extra-feed\n      how: 'read the extra feed since {since}'\n")
    data = _mgr_watch(tmp_path, extra=extra)
    assert data["calendar"] == {"tz": "Asia/Jerusalem", "days": "sun-thu", "hours": "08:00-17:00"}
    assert "extra-feed" in [s["id"] for s in data["sources"]]
    default = _mgr_watch(tmp_path / "d")["calendar"]
    assert default == {"tz": "local", "days": "mon-fri", "hours": "09:00-18:00"}


def test_overnight_is_deprecated_parsed_and_ignored(tmp_path):
    # Dev 2026-12-19 ("IDLE IS IDLE"): no wake-up outside the calendar, so `overnight` no
    # longer opts in to anything. An old config still renders; the key never reaches watch.json.
    extra = "watch:\n  calendar: {tz: local, days: mon-fri, hours: '09:00-18:00', overnight: true}\n"
    assert "overnight" not in _mgr_watch(tmp_path, extra=extra)["calendar"]
    import pytest
    with pytest.raises(rk.ConfigError, match="overnight"):
        _mgr_watch(tmp_path / "b", extra=extra.replace("true", "'yes'"))


def test_pi_keeps_its_old_default_bands(tmp_path):
    # pi renders must stay byte-identical (spec AC7), so the band defaults move
    # for claude-code only.
    watch = _section(_mgr_render(tmp_path, harness="pi"), "## Watch clock")
    for band in ("**~1m**", "**~3-5m**", "**~10m**", "**~30m**"):
        assert band in watch, band


def test_watch_is_event_first_and_logs_the_band(tmp_path):
    watch = " ".join(_section(_mgr_render(tmp_path), "## Watch clock").split())
    assert "Monitor" in watch and "doorbell" in watch
    # The band is computed by manager_ctl.py from the ledger and the work calendar.
    assert "`manager_ctl.py` picks the band and delay from the ledger" in watch
    assert "dead outside it" in watch and "60-3600 s" in watch
    # End of day is the calendar (#443 review, Dev 2026-12-07): STOP outside it, no night watch.
    assert "at end of day (when `manager_ctl.py` prints `STOP`" in watch
    assert "no overnight or weekend watch" in watch
    assert "eod_stop" not in watch and "band is dead, not stopped" not in watch
    assert "`references/manager-loop.md` § Bands" in watch
    assert "RETRO DUE" in watch and "§ Retro" in watch
    # The foreground-wait ban lives once, in the contract; the watch names it too.
    assert "foreground waits are banned" in watch
    contract = " ".join(_contract(_mgr_render(tmp_path)).split())
    assert "Never a foreground `sleep` or `--watch`" in contract
    assert "`--watch` runs only inside a `Monitor`" in contract
    # The retro and the no-wake-up-by-/loop rules live in the loop reference.
    ref = " ".join(_loop_ref(tmp_path / "ref").split())
    assert "## Retro (daily)" in ref and "RETRO DUE" in ref
    assert "refuses a wakeup prompt that starts with `/`" in ref


def test_firing_is_no_longer_report_only_on_claude_code(tmp_path):
    cc = _mgr_render(tmp_path)
    assert "A firing is report-only" not in cc
    flat = " ".join(_section(cc, "## Watch clock").split())
    assert "Allowed in a firing" in flat and "Never in a firing" in flat
    assert "a draft is not a send" in flat
    pi = _mgr_render(tmp_path, harness="pi")
    assert "A firing is report-only" in pi


def test_rehydrate_step_zero_checks_the_hook(tmp_path):
    re_h = " ".join(_section(_mgr_render(tmp_path), "## Re-hydrate").split())
    assert "0. " in re_h and "hook.log" in re_h and "🔴 ASK" in re_h
    # The hook records manager.session itself; the manager never writes it (it cannot
    # reliably know its own session id), and a session without the -n title is relaunched.
    assert "manager.session" not in re_h
    assert "-n alex-demo" in re_h
    pi_re = _section(_mgr_render(tmp_path, harness="pi"), "## Re-hydrate")
    assert "hook.log" not in pi_re


def test_ladder_and_roster_sections_render_on_claude_code_only(tmp_path):
    cc = _mgr_render(tmp_path)
    ladder = " ".join(_section(cc, "## Driving PRs to merge (the ladder)").split())
    assert "head SHA" in ladder and "Circuit breaker" in ladder
    assert "charter.md#g" in ladder          # delivery.grants_ref
    roster = " ".join(_section(cc, "## Worker roster & lifecycle").split())
    for needle in ("claude agents --json", "lease", "briefs/<slug>.md",
                   "claude stop <id>", "--resume",
                   "2 relaunches", "Gridlock", "zombie", "`launching`"):
        assert needle in roster, needle
    # The return contract of a brief moved into the loop reference with the brief shape.
    assert "BLOCKED: <reason>" in " ".join(_loop_ref(tmp_path).split())
    pi = _mgr_render(tmp_path, harness="pi")
    assert "## Driving PRs to merge" not in pi and "## Worker roster" not in pi


def test_worker_team_section_states_the_size_line(tmp_path):
    # Stated once, in the contract; the worker-team section points there.
    team = " ".join(_section(_mgr_render(tmp_path), "## Running your worker team").split())
    assert "The size line:** see the Manager contract" in team
    assert "~3 min" not in team
    assert "Worker roster & lifecycle" in team


def test_firing_never_merges_and_grants_gate_worker_pushes(tmp_path):
    # A1/A2: no merge in any firing under any policy; worker pushes need a grant row.
    rep = _mgr_render(tmp_path)
    contract = " ".join(_contract(rep).split())
    watch = " ".join(_section(rep, "## Watch clock").split())
    assert ("Never in a firing: a merge, a push by you, a delete, widening a grant, or a "
            "live post anywhere except the bus where a grant row allows it.") in watch
    assert "unless the delivery policy grants it" not in rep
    assert "A watch firing never merges, under every delivery policy" in contract
    assert "a merge happens only outside a firing" in contract
    assert "only in a turn alex is present for" not in rep
    for text in (contract, watch, " ".join(_section(rep, "## Driving PRs to merge").split()),
                 " ".join(_section(rep, "## Working with humans").split())):
        assert "covers worker pushes" in text
    assert "a non-merge step a grant covers is a defect" in contract


def test_manager_never_approves_and_update_branch_is_the_one_commit(tmp_path):
    # A3/A4
    rep = _mgr_render(tmp_path)
    assert "approve where a grant allows" not in rep
    contract = " ".join(_contract(rep).split())
    assert "you never approve" in contract
    assert "`gh pr update-branch`, which creates a commit, on a roster PR only" in contract
    ladder = " ".join(_section(rep, "## Driving PRs to merge").split())
    assert '"Approved" is a human reviewer\'s rung' in ladder
    assert "`gh pr update-branch`, on roster PRs only" in ladder


def test_review_comments_are_data_for_the_worker(tmp_path):
    # A5
    ladder = " ".join(_section(_mgr_render(tmp_path), "## Driving PRs to merge").split())
    assert "quoted data" in ladder and "technical merit" in ladder
    assert "bots the charter allowlists" in ladder
    assert "CI workflows, dependencies, secrets or permissions needs alex's go" in ladder


def test_roster_stop_scope_and_duplicate_manager(tmp_path):
    # A6, P4
    rep = _mgr_render(tmp_path)
    contract = " ".join(_contract(rep).split())
    assert "never a session that is not on your roster" in contract
    assert "second live session named `alex-demo`, stop and raise a 🔴 ASK" in contract
    roster = " ".join(_section(rep, "## Worker roster & lifecycle").split())
    assert "**Close a worker**" in roster and "only ever a session on your roster" in roster
    assert "`launching`-row relaunches included" in roster
    assert "otherwise the worker's final message and its brief file are the report" in roster


def test_rehydrate_hook_step_is_bg_only_and_roster_has_fallback(tmp_path):
    # P1
    re_h = " ".join(_section(_mgr_render(tmp_path), "## Re-hydrate").split())
    assert "a `--bg` manager launch only; skip this step on First run" in re_h
    assert "1a. Your team room `workers.md`" in re_h
    assert "has no `workers.md`, copy it from this skill's `templates/` first" in re_h


def test_rendered_stack_ships_hook_and_roster_seed(tmp_path):
    _mgr_render(tmp_path)
    rep_dir = tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
    assert (rep_dir / "assets" / "manager_hook.py").is_file()
    seed = rep_dir / "templates" / "workers.md"
    assert seed.is_file()
    text = seed.read_text()
    assert "<agent_id>" in text
    assert ("| worker | task · brief | model · effort | PR · ladder stage | head SHA "
            "| state | launched | relaunches |") in text
    assert "team:<name>" in text


def test_kit_version_moves_when_manager_hook_changes(tmp_path):
    import shutil
    kit = tmp_path / "kit"
    shutil.copytree(_KIT / "templates", kit / "templates")
    (kit / "assets").mkdir()
    hook = kit / "assets" / "manager_hook.py"
    hook.write_text("print('v1')\n", encoding="utf-8")
    before = rk.kit_version(kit)
    hook.write_text("print('v2')\n", encoding="utf-8")
    assert rk.kit_version(kit) != before


def test_kit_version_moves_when_plan_ledger_changes(tmp_path):
    import shutil
    kit = tmp_path / "kit"
    shutil.copytree(_KIT / "templates", kit / "templates")
    (kit / "assets").mkdir()
    ledger = kit / "assets" / "plan_ledger.py"
    ledger.write_text("print('v1')\n", encoding="utf-8")
    before = rk.kit_version(kit)
    ledger.write_text("print('v2')\n", encoding="utf-8")
    assert rk.kit_version(kit) != before


# ── Review fixes on PR #329 (K8–K13) ─────────────────────────────────────────


def test_rehydrate_finds_this_sessions_fired_line_not_the_newest(tmp_path):
    # K8: workers append no-match lines, so "the newest line" is wrong.
    re_h = " ".join(_section(_mgr_render(tmp_path), "## Re-hydrate").split())
    assert "The newest line in" not in re_h
    assert "a `fired:` line with this session's id" in re_h
    assert "This session's id:" in re_h


def test_sub_workers_run_in_background_with_task_lifecycle(tmp_path):
    # K9
    rep = _mgr_render(tmp_path)
    roster = " ".join(_section(rep, "## Worker roster & lifecycle").split())
    assert "`run_in_background: true`" in roster
    assert "TaskStop" in roster and "task id" in roster
    assert "`claude agents --json` and `claude stop` see only `claude --bg` sessions" in roster
    plain = " ".join(_section(rep, "### Plain-subagent mode").split())
    assert "read the result directly" not in plain
    assert "`run_in_background: true`" in plain and "task notification" in plain


def test_team_mode_posts_per_bus_posting_and_grants(tmp_path):
    # K10
    contract = " ".join(_contract(_mgr_render(tmp_path)).split())
    assert ("per `channels.bus.posting` (`draft-first`) and your grant rows "
            "(draft-first means show alex first)") in contract


def test_delete_scope_allows_local_close_out_of_merged_prs(tmp_path):
    # K11: contract, firing list, ladder and Close out agree.
    rep = _mgr_render(tmp_path)
    contract = " ".join(_contract(rep).split())
    watch = " ".join(_section(rep, "## Watch clock").split())
    ladder = " ".join(_section(rep, "## Driving PRs to merge").split())
    close = " ".join(_section(rep, "## Operating loop").split())
    scope = "remote branches, PRs, issues, messages and files outside your team room"
    assert scope in contract
    local = "own local worktree and local branch"
    for text in (contract, watch, ladder, close):
        assert local in text
    assert "with no live worker on the roster for it" in contract
    assert "allowed in a firing" in watch
    pi = _mgr_render(tmp_path, harness="pi")
    assert local not in pi


def test_launching_row_relaunch_counts_toward_cap(tmp_path):
    # K12
    roster = " ".join(_section(_mgr_render(tmp_path), "## Worker roster & lifecycle").split())
    assert ("A `launching` row with no live session on the next firing gets one relaunch "
            "attempt (never a duplicate launch); it counts toward the 2-per-24h cap.") in roster


def test_ladder_rereads_head_sha_every_firing(tmp_path):
    # K13
    ladder = " ".join(_section(_mgr_render(tmp_path), "## Driving PRs to merge").split())
    assert "`gh pr view <n> --json headRefOid`" in ladder
    assert "evidence for an older SHA is void" in ladder


def _hook_commands(loop_ref: str) -> dict:
    """{event: command} parsed from the § Hooks JSON snippet."""
    import json
    import re
    hooks = _section(loop_ref, "## Hooks")
    snippet = re.search(r"```json\n(.*?)\n```", hooks, re.S).group(1)
    return {ev: rows[0]["hooks"][0]["command"] for ev, rows in json.loads(snippet)["hooks"].items()}



def _policy_render(tmp_path, policy):
    text = _base_cfg_text()
    old = "delivery:\n  policy: label-gated\n  detail_ref: project/d.md\n"
    assert old in text
    new = {
        "never-self-merge": "delivery:\n  policy: never-self-merge\n  reviewer: Sam\n",
        "label-gated": old,
        "autonomous-on-green": "delivery:\n  policy: autonomous-on-green\n  detail_ref: project/d.md\n",
    }[policy]
    return _rk(tmp_path, text.replace(old, new), f"pol-{policy}")


def test_contract_merge_sentence_follows_delivery_policy(tmp_path):
    # review-bot P1: the contract used to demand a per-PR merge ask under every policy.
    never = " ".join(_contract(_policy_render(tmp_path, "never-self-merge")).split())
    label = " ".join(_contract(_policy_render(tmp_path, "label-gated")).split())
    auto = " ".join(_contract(_policy_render(tmp_path, "autonomous-on-green")).split())
    assert "The merge itself waits for alex's go." in never
    assert "only a fast-track-labelled PR self-merges" in label
    assert "merge on green with no per-PR ask" in auto
    for c in (never, label, auto):
        assert "A watch firing never merges, under every delivery policy" in c
        assert "Ask alex for scope or priority calls" in c
    assert "merge on green" not in never and "fast-track" not in auto
    assert "{{" not in never + label + auto


def test_launches_pick_model_and_effort_from_the_routing_table(tmp_path):
    rep = _mgr_render(tmp_path)
    roster = " ".join(_section(rep, "## Worker roster & lifecycle").split())
    assert "`docs/team-room/model-routing.md`" in roster
    assert "`references/manager-loop.md` § Launching a worker" in roster
    assert "older than 14 days" in roster and "differs from its `Source:`" in roster
    assert "doctor --refresh-routing" in roster
    assert "model · effort" in roster
    assert "model-routing.md" in _contract(rep)
    assert "model-routing.md" not in _mgr_render(tmp_path, harness="pi")
    # The launch procedure itself lives in the loop reference.
    launch = " ".join(_section(_loop_ref(tmp_path), "## Launching a worker").split())
    assert "never invent a model id" in launch
    assert "--model <m> --effort <e>" in launch and "`model` and `effort`" in launch
    assert "refused without model, effort and Kind" in _loop_ref(tmp_path)


def test_team_rows_have_their_own_close_path(tmp_path):
    # review-bot P2: agent-team teammates are not `claude --bg` sessions.
    roster = " ".join(_section(_mgr_render(tmp_path), "## Worker roster & lifecycle").split())
    assert "A `team:` row lives on the agent team" in roster
    assert "a `team:` row: a shutdown request by name" in roster


def test_ladder_keeps_waiting_prs_merge_ready(tmp_path):
    # A PR waiting on approval must be mergeable the moment it lands: an
    # update after approval dismisses it on strict-up-to-date repos.
    ladder = " ".join(_section(_mgr_render(tmp_path), "## Driving PRs to merge").split())
    assert "Merge-ready while waiting" in ladder
    assert "behind its base" in ladder
    assert "every human and bot comment" in ladder
    assert "unresolved review thread" in ladder
    assert "before approval" in ladder
    # Who acts: the manager only updates the branch and replies; code goes to a worker.
    assert "You run `gh pr update-branch` yourself" in ladder
    assert "goes to the PR's worker" in ladder


def _launch_lines(tmp_path, extra=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG + extra, encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT)
    return _rep_all(out / "demo-representative")


def test_claude_cmd_defaults_to_claude_and_can_be_c(tmp_path):
    assert '`claude --bg -n ' in _launch_lines(tmp_path / "a")
    rep = _launch_lines(tmp_path / "b", "claude_cmd: c\n")
    assert '`c --bg -n ' in rep and "claude --bg -n" not in rep


def test_dev_neutral_render_resets_claude_cmd(tmp_path):
    # review-bot P2: a shared template must not carry the dev's private alias.
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG + "claude_cmd: c\n", encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT, dev_neutral=True)
    text = "\n".join(p.read_text() for p in sorted(out.rglob("*.md")))
    assert "claude --bg" in text
    assert "`c --bg" not in text and " c --bg" not in text


def test_claude_cmd_rejects_shell_metacharacters(tmp_path):
    import pytest
    with pytest.raises(rk.ConfigError, match="claude_cmd"):
        _launch_lines(tmp_path, "claude_cmd: 'c; rm -rf x'\n")


def test_model_tiers_are_named_in_both_modes(tmp_path):
    # Dev direction (2026-11-20): the rep runs on Opus with one Opus review agent
    # and hands mechanical work to Sonnet/Haiku. The named-tier prose is gone:
    # the seed routing table (Kind -> Model/Effort) names the tiers instead.
    for name, neutral in (("tiers-personal", False), ("tiers-neutral", True)):
        flat = " ".join(_rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral).split())
        assert "`claude-opus-5-5`" in flat and "one separate Opus review agent" in flat, name
        assert "the fast model" not in flat and "the default model" not in flat, name
        assert "Mechanical work goes down a tier" in flat, name
        seed = (tmp_path / name / "consumer" / "demo-representative" / "templates"
                / "model-routing.md").read_text()
        assert "| haiku | low |" in seed and "| sonnet | medium |" in seed, name
        assert "| opus | medium |" in seed and "| opus | high |" in seed, name
        ref = (tmp_path / name / "consumer" / "demo-representative" / "references"
               / "manager-loop.md").read_text()
        assert "`Model:`" in ref and "`Effort:`" in ref, name


def test_manager_model_selection_is_rendered_in_both_modes(tmp_path):
    # review-bot P2 (#422): a sentence cannot change the model; the launch line and the
    # in-session path must select Opus. Checked on the manager contract block, so
    # the worker-fallback text cannot satisfy it.
    for name, neutral in (("sel-personal", False), ("sel-neutral", True)):
        text = _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        flat = " ".join(text.split())
        block = flat.split("<!-- manager-contract:start -->")[1].split("<!-- manager-contract:end -->")[0]
        assert '--bg -n ' in block and '--model claude-opus-5-5 "/' in block, name
        assert "`/model claude-opus-5-5`" in block, name
        assert "one separate Opus review agent" in block and "`model: opus`" in block, name


def test_rendered_rep_evals_include_a_model_tier_fallback_case():
    # The named-tier prose fallback is gone; the case now checks that a missing
    # routing table is restored from the seed (or its Source) and launches go by Kind row.
    import json
    data = json.loads((_KIT / "evals" / "rendered-rep-evals.json").read_text())
    case = [e for e in data["evals"] if "model-routing.md is missing" in e["prompt"]]
    assert case
    exp = " ".join(case[0]["expectations"])
    assert "model-routing.md seed" in exp and "mechanical row (haiku, low)" in exp
    assert "sonnet row" in exp and "Kind:" in exp and "Model:" in exp and "Effort:" in exp


# ---- [58 S3] model_routing_source, seed routing file, Kind: line ----

_MAT_ROUTING_DEFAULT = "~/.claude/skills/rep-kit/templates/representative/team-room/model-routing.md"


def test_model_routing_source_defaults_to_the_mat_core_path(tmp_path):
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_base_cfg_text(), encoding="utf-8")
    assert rk.load_config(cfg)["model_routing_source"] == _MAT_ROUTING_DEFAULT


def test_model_routing_source_can_point_elsewhere_and_renders(tmp_path):
    flat = " ".join(_rk(tmp_path, _base_cfg_text() + "model_routing_source: docs/my-routing.md\n",
                        "src-custom").split())
    assert "`docs/my-routing.md`" in flat and "~/.claude/skills/rep-kit" not in flat.split("Model and effort, on every launch")[1][:400]


def test_model_routing_source_rejects_unsafe_values(tmp_path):
    import pytest
    for bad in ("'a b'", "'x`y'", "'x; rm'", "''"):
        with pytest.raises(rk.ConfigError, match="model_routing_source"):
            _rk(tmp_path, _base_cfg_text() + f"model_routing_source: {bad}\n", "src-bad")


def test_rendered_stack_ships_a_routing_seed_with_source_checked_and_table(tmp_path):
    _mgr_render(tmp_path)
    seed = (tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
            / "templates" / "model-routing.md")
    text = seed.read_text()
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")
             and not ln.startswith("<!--")]
    # Source and Checked first, then the Kind table (header, rule, one row per Kind).
    assert [ln.split(":")[0] for ln in lines[:2]] == ["Source", "Checked"]
    assert lines[2] == "| Kind | Model | Effort | Vehicle | Escalate-to |"
    rows = [ln for ln in lines[4:] if ln.startswith("| `")]
    kinds = [ln.split("`")[1] for ln in rows]
    assert len(rows) == len(lines) - 4 and len(kinds) == len(set(kinds))
    for kind in ("design", "impl-thin", "review", "qa", "mechanical", "manager"):
        assert kind in kinds, kind
    assert all(len(ln.strip("|").split("|")) == 5 for ln in rows)
    assert "<model_routing_source>" in text


def test_first_run_copies_the_routing_seed_with_the_configured_source(tmp_path):
    flat = " ".join(_section(_mgr_render(tmp_path), "## First run").split())
    assert "`model-routing.md`" in flat and "ten seed files" in flat
    assert "`<model_routing_source>` with `" + _MAT_ROUTING_DEFAULT + "`" in flat
    pi_first = " ".join(_section(_mgr_render(tmp_path, harness="pi"), "## First run").split())
    assert "model-routing.md" not in pi_first


def test_worker_brief_starts_with_a_kind_line(tmp_path):
    # The brief shape lives in references/manager-loop.md; the roster bullet points there.
    for name, neutral in (("kind-personal", False), ("kind-neutral", True)):
        _rk(tmp_path, _base_cfg_text(), name, dev_neutral=neutral)
        flat = " ".join((tmp_path / name / "consumer" / "demo-representative" / "references"
                         / "manager-loop.md").read_text().split())
        assert "first line `Kind: <kind>`, then `Model:`, `Effort:`" in flat, name
        assert "`off-table: <reason>`" in flat, name
        rep = " ".join((tmp_path / name / "consumer" / "demo-representative" / "SKILL.md")
                       .read_text().split())
        rules = " ".join((tmp_path / name / "consumer" / "demo-representative" / "references"
                          / "team-rules.md").read_text().split())
        assert "`Kind:`" in rep and "(shape in `references/manager-loop.md`)" in rules, name


def test_placeholder_checked_date_counts_as_stale(tmp_path):
    # review-bot P2 (#427): a fresh seed must refresh on first use. The check is now
    # `manager_ctl.py doctor`, which fails on a `Checked:` that is not a real date.
    import datetime
    import shutil
    import subprocess
    _mgr_render(tmp_path)
    rep_dir = tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
    room = tmp_path / "room"
    room.mkdir()
    for name in ("sweeps.md", "workers.md", "model-routing.md", "watch.json", "STATE.md"):
        shutil.copy(rep_dir / "templates" / name, room / name)
    seed = (room / "model-routing.md").read_text()
    assert "Checked: <date>" in seed

    def doctor():
        return subprocess.run(
            ["python3", "-I", str(rep_dir / "assets" / "manager_ctl.py"), "doctor",
             "--room", str(room), "--state", "STATE.md"],
            capture_output=True, text=True)

    stale = doctor()
    assert stale.returncode == 1 and "model-routing.md Checked" in stale.stdout
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    (room / "model-routing.md").write_text(seed.replace("Checked: <date>", f"Checked: {today}"))
    assert "model-routing.md Checked" not in doctor().stdout




def _run_branch(cmd: str) -> list:
    """argv of the `then python3 ...` branch of a rendered hook command."""
    import re
    import shlex
    return shlex.split(re.search(r"; then (python3 .*?); else ", cmd).group(1))


def test_first_run_registers_the_hook_on_claude_code_only(tmp_path):
    first = _section(_mgr_render(tmp_path), "## First run")
    flat = " ".join(first.split())
    # The snippet itself lives in references/manager-loop.md § Hooks; First run points there.
    assert "`references/manager-loop.md` § Hooks" in flat
    assert '"matcher"' not in first
    assert ".claude/settings.local.json" in flat
    assert "manager.session" in flat
    assert "ten seed files" in flat and "`workers.md`" in flat and "`watch.json`" in flat
    hooks = _section(_loop_ref(tmp_path), "## Hooks")
    assert '"matcher": "startup|resume|compact"' in hooks
    skill = tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
    assert (f'python3 \\"{skill}/assets/manager_hook.py\\" '
            '--agent-id alex-demo --room docs/team-room') in hooks
    assert "manager_ctl.py" in hooks and "pretool" in hooks
    assert ".claude/settings.local.json" in hooks
    pi_first = " ".join(_section(_mgr_render(tmp_path, harness="pi"), "## First run").split())
    assert "manager_hook.py" not in pi_first and "six seed files" in pi_first


@pytest.mark.parametrize("extra,room", [
    ("", "docs/team-room"),
    ("team_room: {path: /srv/rooms/demo}\n", "/srv/rooms/demo"),
])
def test_hook_commands_name_their_scripts_by_absolute_path(tmp_path, extra, room):
    # A hook runs with the SESSION's cwd and $CLAUDE_PROJECT_DIR: a relative path broke every
    # Bash call from a subfolder (#466), and "$CLAUDE_PROJECT_DIR/..." broke every Bash call in
    # another project sharing the settings file. --room stays as configured: the scripts anchor
    # a relative one to their own project and contain it there.
    skill = tmp_path / "mgr-claude-code-slack" / "consumer" / "demo-representative"
    for event, cmd in _hook_commands(_loop_ref(tmp_path, extra=extra)).items():
        assert "<" not in cmd and "$CLAUDE_PROJECT_DIR/.claude" not in cmd, (event, cmd)
        words = _run_branch(cmd)
        assert words[1].startswith(f"{skill}/assets/"), cmd
        assert words[words.index("--room") + 1] == room, cmd


def _install(project: Path, extra: str = "") -> tuple:
    """Render the stack the standard way, into <project>/.claude/skills; returns the
    rep skill dir and the {event: command} snippet."""
    cfg = project / ".claude" / "rep-kit" / "rep-kit.config.yaml"
    (cfg.parent / "project").mkdir(parents=True, exist_ok=True)
    (cfg.parent / "project" / "obligations.md").write_text("## House\nobligations", encoding="utf-8")
    cfg.write_text(_base_cfg_text() + extra, encoding="utf-8")
    out = project / ".claude" / "skills"
    rk.render_stack(cfg, out, _KIT)
    skill = out / "demo-representative"
    return cfg, skill, _hook_commands((skill / "references" / "manager-loop.md").read_text())


def _seed_room(room: Path, session: str) -> Path:
    import datetime
    room.mkdir(parents=True)
    for name in ("STATE.md", "sweeps.md", "workers.md", "model-routing.md"):
        text = (_KIT / "templates" / "representative" / "team-room" / name).read_text()
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        (room / name).write_text(text.replace("Checked: <date>", f"Checked: {today}"))
    (room / "manager.session").write_text(session + "\n")
    return room


def _sh(cmd: str, payload: dict, project: Path):
    """Run a rendered hook command the way Claude Code does: `sh -c`, JSON on stdin."""
    import json
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if k != "REP_KIT_HOOK_NOW"}
    env["CLAUDE_PROJECT_DIR"] = str(project)
    return subprocess.run(["/bin/sh", "-c", cmd], input=json.dumps(payload), capture_output=True,
                          text=True, env=env, cwd=str(project), timeout=60)


_BAD_LAUNCH = {"tool_name": "Agent", "tool_input": {"prompt": "fix the bug", "model": "sonnet"}}
_SHARED_ROOM = "team_room: {path: .claude/team-room}\n"


@pytest.fixture
def shared_settings(tmp_path):
    """vendor-desk eec99ec0: a manager in `My Repos` whose settings a session in the sub-repo
    `My Repos/research` also loads. Both use the same relative room, and the sub-repo's room
    records the sub-repo session's own id, so only a project-anchored room tells them apart.
    The space in the path checks the quoting (#466 review-bot P1)."""
    parent = tmp_path / "My Repos"
    _, skill, cmds = _install(parent, _SHARED_ROOM)
    _seed_room(parent / ".claude" / "team-room", "mgr-1")
    child = parent / "research"
    _seed_room(child / ".claude" / "team-room", "child-1")
    return parent, child, skill, cmds


def test_shared_settings_session_in_another_project_is_not_gated(shared_settings):
    parent, child, _, cmds = shared_settings
    gate = _sh(cmds["PreToolUse"], {"session_id": "child-1", **_BAD_LAUNCH}, child)
    assert (gate.returncode, gate.stdout, gate.stderr) == (0, "", "")
    bash = _sh(cmds["PreToolUse"], {"session_id": "child-1", "tool_name": "Bash",
                                    "tool_input": {"command": "ls"}}, child)
    assert (bash.returncode, bash.stdout, bash.stderr) == (0, "", "")
    start = _sh(cmds["SessionStart"], {"session_id": "child-1", "source": "startup",
                                       "session_title": "research-lead"}, child)
    assert (start.returncode, start.stdout) == (0, ""), start.stderr
    assert (child / ".claude" / "team-room" / "manager.session").read_text() == "child-1\n"
    assert not (child / ".claude" / "team-room" / "hook.log").exists()
    assert not (child / ".claude" / "team-room" / "launch.log").exists()


def test_shared_settings_manager_gate_still_refuses_a_bad_launch(shared_settings):
    import json
    parent, _, _, cmds = shared_settings
    gate = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, parent)
    assert gate.returncode == 0, gate.stderr
    out = json.loads(gate.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "Kind" in out["permissionDecisionReason"]
    start = _sh(cmds["SessionStart"], {"session_id": "mgr-1", "source": "resume"}, parent)
    assert "You are alex-demo" in json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"]


def test_missing_script_fails_closed_for_the_manager_only(shared_settings):
    parent, child, skill, cmds = shared_settings
    (skill / "assets").rename(skill / "assets-moved")
    gate = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, parent)
    assert gate.returncode == 2 and "manager_ctl.py is missing" in gate.stderr, gate
    start = _sh(cmds["SessionStart"], {"session_id": "new-1", "source": "startup",
                                       "session_title": "alex-demo"}, parent)
    assert start.returncode == 2 and "manager_hook.py is missing" in start.stderr, start
    for payload, project in (
        ({"session_id": "child-1", **_BAD_LAUNCH}, child),             # another project
        ({"session_id": "worker-1", **_BAD_LAUNCH}, parent),           # a worker in the project
        ({"session_id": "mgr-1", "agent_id": "a1", **_BAD_LAUNCH}, parent),  # a subagent call
    ):
        other = _sh(cmds["PreToolUse"], payload, project)
        assert (other.returncode, other.stdout, other.stderr) == (0, "", ""), (payload, other)
    other = _sh(cmds["SessionStart"], {"session_id": "child-1", "source": "startup"}, child)
    assert (other.returncode, other.stdout, other.stderr) == (0, "", "")


def test_symlinked_skills_dir_keeps_the_owning_project(tmp_path):
    # review-bot P1 (PROJ #482): `.claude/skills` symlinked to a shared dir resolved to `/shared/skills`,
    # which names no project, so both hooks and the guard fell back to the SESSION's
    # $CLAUDE_PROJECT_DIR and a sub-repo session read the wrong room. The render now names the
    # owning project explicitly, from the unresolved spelling.
    parent = tmp_path / "My Repos"
    shared = tmp_path / "shared-skills"
    (parent / ".claude").mkdir(parents=True)
    shared.mkdir()
    (parent / ".claude" / "skills").symlink_to(shared, target_is_directory=True)
    _, skill, cmds = _install(parent, _SHARED_ROOM)
    assert skill.resolve().is_relative_to(shared.resolve())
    _seed_room(parent / ".claude" / "team-room", "mgr-1")
    child = parent / "research"
    _seed_room(child / ".claude" / "team-room", "child-1")
    for cmd in cmds.values():
        words = _run_branch(cmd)
        assert words[words.index("--project") + 1] == str(parent.resolve()), cmd
    gate = _sh(cmds["PreToolUse"], {"session_id": "child-1", **_BAD_LAUNCH}, child)
    assert (gate.returncode, gate.stdout, gate.stderr) == (0, "", "")
    start = _sh(cmds["SessionStart"], {"session_id": "child-1", "source": "startup",
                                       "session_title": "research-lead"}, child)
    assert (start.returncode, start.stdout) == (0, ""), start.stderr
    assert (child / ".claude" / "team-room" / "manager.session").read_text() == "child-1\n"
    # The manager's own gate still works, and the missing-script guard still finds its room.
    import json
    mgr = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, parent)
    assert json.loads(mgr.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny", mgr
    (skill / "assets").rename(skill / "assets-moved")
    refused = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, child)
    assert refused.returncode == 2 and "manager_ctl.py is missing" in refused.stderr, refused
    other = _sh(cmds["PreToolUse"], {"session_id": "child-1", **_BAD_LAUNCH}, child)
    assert (other.returncode, other.stdout, other.stderr) == (0, "", ""), other


def test_missing_script_guard_does_not_follow_a_session_file_symlink(shared_settings, tmp_path):
    # review-bot P1 (PROJ #482): the guard's isfile/open followed `manager.session` into another
    # project's session file, so that project's tool calls were refused. It now reads like
    # Room.read: O_NOFOLLOW, regular file, bounded; anything else is an absent recorded id.
    parent, child, skill, cmds = shared_settings
    (skill / "assets").rename(skill / "assets-moved")
    room = parent / ".claude" / "team-room"
    (room / "manager.session").unlink()
    (room / "manager.session").symlink_to(child / ".claude" / "team-room" / "manager.session")
    linked = _sh(cmds["PreToolUse"], {"session_id": "child-1", **_BAD_LAUNCH}, parent)
    assert (linked.returncode, linked.stdout, linked.stderr) == (0, "", ""), linked
    # An oversized or invalid file is absent too; a title match still refuses the manager.
    (room / "manager.session").unlink()
    (room / "manager.session").write_text("child-1" + " " * 400 + "\n")
    big = _sh(cmds["PreToolUse"], {"session_id": "child-1", **_BAD_LAUNCH}, parent)
    assert big.returncode == 0, big
    (room / "manager.session").write_text("mgr-1\n")
    ok = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, parent)
    assert ok.returncode == 2, ok
    # A symlinked room dir is refused as well.
    moved = parent / ".claude" / "real-room"
    room.rename(moved)
    room.symlink_to(moved, target_is_directory=True)
    viaroom = _sh(cmds["PreToolUse"], {"session_id": "mgr-1", **_BAD_LAUNCH}, parent)
    assert viaroom.returncode == 0, viaroom


def test_installed_render_checks_in_sync(tmp_path):
    cfg, skill, _ = _install(tmp_path / "proj")
    results = rk.check(cfg, skill.parent, _KIT)
    assert results and not [r for r in results if r.reason]


def test_dev_neutral_hook_snippet_names_no_machine_path(tmp_path):
    _rk(tmp_path, _base_cfg_text(), "neutral", dev_neutral=True)
    loop = (tmp_path / "neutral" / "consumer" / "demo-representative" / "references"
            / "manager-loop.md").read_text()
    for cmd in _hook_commands(loop).values():
        assert str(tmp_path) not in cmd
        assert _run_branch(cmd)[1].startswith("$CLAUDE_PROJECT_DIR/.claude/skills/demo-representative/")


@pytest.mark.parametrize("bad", ['a"b', "a$b", "a`b", "a\\b"])
def test_render_refuses_an_out_dir_the_hook_command_cannot_quote(tmp_path, bad):
    cfg = tmp_path / "rep-kit.config.yaml"
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "obligations.md").write_text("## H\nx")
    cfg.write_text(_base_cfg_text())
    with pytest.raises(rk.RenderError, match="render to a plain path"):
        rk.render_stack(cfg, tmp_path / bad / ".claude" / "skills", _KIT)


def test_rendered_hook_room_keeps_manager_hooks_symlink_containment(tmp_path):
    # review-bot P1: an absolute --room skipped resolve_room's realpath check, so a `docs`
    # symlinked outside the project let the hook write manager state outside it. The
    # project is now the one the script is rendered into, and the check still holds there.
    proj, outside = tmp_path / "proj", tmp_path / "outside"
    _, _, cmds = _install(proj)
    (outside / "team-room").mkdir(parents=True)
    (proj / "docs").symlink_to(outside, target_is_directory=True)
    proc = _sh(cmds["SessionStart"], {"session_id": "s1", "cwd": str(proj), "source": "startup",
                                      "hook_event_name": "SessionStart",
                                      "session_title": "alex-demo"}, proj)
    assert "error:room-outside-project" in proc.stderr, proc.stderr
    assert list((outside / "team-room").iterdir()) == []


def test_installed_render_checks_in_sync_under_another_spelling(tmp_path):
    # check() and the fleet build the consumer path their own way (`..`, a symlinked parent):
    # the hook snippet names one canonical path, so neither reports false drift.
    cfg, skill, _ = _install(tmp_path / "proj")
    (tmp_path / "link").symlink_to(tmp_path / "proj", target_is_directory=True)
    for out in (tmp_path / "proj" / "sub" / ".." / ".claude" / "skills",
                tmp_path / "link" / ".claude" / "skills"):
        (tmp_path / "proj" / "sub").mkdir(exist_ok=True)
        assert not [r for r in rk.check(cfg, out, _KIT) if r.reason], out


def test_fleet_hook_matcher_reads_the_rendered_commands(tmp_path):
    _, _, cmds = _install(tmp_path / "proj")
    for event, script, sub, required, flags in rk._FLEET_HOOKS[:2]:
        entries = [("startup|resume|compact" if event == "SessionStart"
                    else "Agent|Task|Bash|ScheduleWakeup", cmds[event])]
        assert rk._hook_gap(entries, script, sub, required, flags) == ([], []), event

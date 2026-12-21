from pathlib import Path

_REFS = (Path(__file__).resolve().parents[2]) / "references"

_REQUIRED_KEYS = [
    "project", "dev", "agent_id", "harness", "worker_execution_model",
    "delivery", "policy", "reviewer", "detail_ref", "grants_ref",
    "standing_grants", "channels", "bus", "humans", "tracker", "repos",
    "team_room", "watch", "wip_cap", "ask_staleness_cycles",
    "project_sections", "github_owner", "sweep", "review_cap_per_day",
    "sweep_repo_flags", "sweep_dm_humans", "transport", "repos_line",
]


def test_config_schema_documents_every_key():
    t = (_REFS / "config-schema.md").read_text(encoding="utf-8")
    missing = [k for k in _REQUIRED_KEYS if k not in t]
    assert not missing, f"config-schema.md missing keys: {missing}"


def test_config_schema_states_required_no_default_exception():
    t = (_REFS / "config-schema.md").read_text(encoding="utf-8")
    assert "REQUIRED — no default" in t or "REQUIRED - no default" in t
    assert "delivery.policy" in t and "worker_execution_model" in t
    assert "merge" in t.lower()


def test_migration_guide_states_ae_split_and_cutover_rules():
    t = (_REFS / "migration-guide.md").read_text(encoding="utf-8")
    assert "between sessions" in t          # no hot-swap
    assert "references" in t.lower()          # R4 split
    assert "--check" in t                      # personal-copy freshness rule


def test_harness_doc_documents_extension_point():
    t = (_REFS / "harness-claude.md").read_text(encoding="utf-8")
    assert "ScheduleWakeup" in t and "SendMessage" in t
    assert "harness:" in t


def test_example_config_renders_clean(tmp_path):
    import sys
    kit = (Path(__file__).resolve().parents[2])
    scripts = kit / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import rep_kit_render as rk
    import shutil
    ex = kit / "examples" / "example-project"
    work = tmp_path / "ex"
    shutil.copytree(ex, work)
    out = tmp_path / "out"
    written = rk.render_stack(work / "rep-kit.config.yaml", out, kit)
    assert written
    rep = (out / "example-representative" / "SKILL.md").read_text()
    assert "{{" not in rep
    assert "CEXAMPLE01" in (out / "example-agent-comms" / "SKILL.md").read_text()


def test_example_config_is_within_budget():
    kit = (Path(__file__).resolve().parents[2])
    cfg = (kit / "examples" / "example-project" / "rep-kit.config.yaml")
    non_comment = [ln for ln in cfg.read_text().splitlines()
                   if ln.strip() and not ln.strip().startswith("#")]
    assert len(non_comment) <= 40, f"example config is {len(non_comment)} lines (>40)"


def test_examples_dir_has_no_orphan_skill_md():
    kit = (Path(__file__).resolve().parents[2])
    assert not list((kit / "examples").rglob("SKILL.md")), \
        "examples/ must not contain a literal SKILL.md (marketplace orphan trap)"


def _stop_hook_snippet() -> str:
    t = (_REFS / "harness-claude.md").read_text(encoding="utf-8")
    import re
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", t, re.S) if "Stop hook" in b]
    assert len(blocks) == 1, "expected exactly one Stop-hook bash block in harness-claude.md"
    return blocks[0]


def test_stop_hook_snippet_parses(tmp_path):
    # A parse error exits 2, which a Claude Code Stop hook reads as "keep going":
    # an endless continuation loop. The snippet must parse under the oldest bash
    # we ship to (macOS /bin/bash 3.2).
    import shutil
    import subprocess
    import pytest
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available")
    script = tmp_path / "unread-answers.sh"
    script.write_text(_stop_hook_snippet(), encoding="utf-8")
    r = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_stop_hook_snippet_exits_zero_with_env_unset(tmp_path):
    import os
    import shutil
    import subprocess
    import pytest
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available")
    script = tmp_path / "unread-answers.sh"
    script.write_text(_stop_hook_snippet(), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("TEAM_ROOM", "REP_RENDER")}
    r = subprocess.run([bash, str(script)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


import re

_HARNESS_PI = _REFS / "harness-pi.md"
_STATUS_CELL_RE = re.compile(r"\|\s*\*\*(VERIFIED|UNVERIFIED|PARTIAL|NONE)\*\*\s*\|")


def test_harness_pi_doc_has_five_mechanic_rows():
    t = _HARNESS_PI.read_text(encoding="utf-8")
    statuses = _STATUS_CELL_RE.findall(t)
    assert len(statuses) == 5, f"expected 5 status rows, got {statuses}"
    # Check the status-table rows themselves, not just the intro paragraph:
    # a PLANNED row would not match _STATUS_CELL_RE above and slip through.
    table_rows = [ln for ln in t.splitlines() if ln.strip().startswith("|")]
    assert table_rows, "no mechanic-table rows found in harness-pi.md"
    assert not any("PLANNED" in row for row in table_rows), \
        "a status-table row uses PLANNED"


def test_harness_pi_doc_names_every_mechanic():
    t = _HARNESS_PI.read_text(encoding="utf-8")
    for mechanic in ("/skill", "Stop", "ScheduleWakeup", "CronCreate",
                     "CronList", "agent-team"):
        assert mechanic in t, mechanic
    assert "agent_settled" in t and "session_shutdown" in t
    assert "extension" in t                      # Stop hook costs an extension
    assert "pi --mode rpc" in t                  # external-scheduler path
    assert "sub-agents" in t                     # maintainer statement
    assert "run_workflow" in t                   # the K5 alternative
    assert "Epic 3 (scheduling)" in t and "Epic 4 (stop hook bridge)" in t
    assert "~/.pi/agent/skills" in t


def test_config_schema_enumerates_every_harness_value():
    t = (_REFS / "config-schema.md").read_text(encoding="utf-8")
    # Two occurrences: the inline sample (raw pipe) and the key table (the
    # file's house form, where a GFM cell requires the pipe escaped).
    occurrences = re.findall(
        r"enum: `?claude-code`? \\?\| `?pi`? \\?\| `?claude-desktop`?", t)
    assert len(occurrences) == 2, f"expected 2 harness enum sites, got {occurrences}"


def test_config_schema_links_harness_pi():
    assert "harness-pi.md" in (_REFS / "config-schema.md").read_text(encoding="utf-8")


def test_kit_skill_and_claude_doc_point_at_harness_pi():
    kit_skill = (_REFS.parent / "SKILL.md").read_text(encoding="utf-8")
    claude_doc = (_REFS / "harness-claude.md").read_text(encoding="utf-8")
    assert "harness-pi.md" in kit_skill          # the "Read next" index (P-3)
    assert "harness-pi.md" in claude_doc         # the corrected sibling (P-1)

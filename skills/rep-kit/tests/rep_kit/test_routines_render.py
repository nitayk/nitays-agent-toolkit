"""Routines in the render: config validation, watch.json routines block, lane-merged, source tags."""
from __future__ import annotations

import json

import pytest

from .test_core_content import _KIT, _SWEEP_CFG, rk


def render(tmp_path, extra: str = "", harness: str = "claude-code"):
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG + extra + (f"harness: {harness}\n" if harness != "claude-code" else ""),
                   encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT)
    return out


def watch(out) -> dict:
    return json.loads((out / "demo-representative" / "templates" / "watch.json").read_text())


def test_team_watch_json_carries_routines_lane_merged_and_owned_prs(tmp_path) -> None:
    out = render(tmp_path)
    w = watch(out)
    r = w["routines"]
    assert r["owned_prs_argv"][:6] == ["gh", "search", "prs", "--author", "@me", "--state"]
    assert "--repo" in r["owned_prs_argv"] and r["duties"][0].startswith("lane: demo")
    merged = next(s for s in w["sources"] if s["id"] == "lane-merged")
    assert "--author" not in merged["argv"] and merged["event"] is True
    assert (out / "demo-representative" / "references" / "routines.md").is_file()
    assert (out / "demo-representative" / "templates" / "waits.md").read_text().startswith("# Waits on people")
    assert "references/routines.md" in (out / "demo-representative" / "references" / "manager-loop.md").read_text()


def test_empty_repo_flags_render_no_owned_prs_search(tmp_path) -> None:
    """A repo table with no GitHub repos (bare names, no github_owner) must not render an unscoped search."""
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG.replace("github_owner: acme\n", ""), encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT)
    assert watch(out)["routines"]["owned_prs_argv"] == []


def test_empty_repo_flags_render_no_gh_at_me_sources_and_say_so(tmp_path) -> None:
    """Bare names and no github_owner: no `@me` search is rendered (it would be unscoped)."""
    cfg = tmp_path / "rep-kit.config.yaml"
    cfg.write_text(_SWEEP_CFG.replace("github_owner: acme\n", ""), encoding="utf-8")
    out = tmp_path / "consumer"
    rk.render_stack(cfg, out, _KIT)
    w = watch(out)
    assert not [s for s in w["sources"] if s["id"] in ("prs-updated", "prs-merged", "reviews-new", "reviews-open")]
    assert not any("@me" in s.get("argv", []) and "--repo" not in s["argv"] for s in w["sources"])
    assert len(w["notes"]) == 1 and "no GitHub repos" in w["notes"][0]


def test_repo_flags_derived_from_the_repo_table_scope_every_gh_source(tmp_path) -> None:
    """With github_owner, the flags come from the repos table: every gh source carries --repo owner/name."""
    w = watch(render(tmp_path))
    gh = [s for s in w["sources"] if s.get("argv", [None])[0] == "gh"]
    assert {s["id"] for s in gh} >= {"prs-updated", "prs-merged", "reviews-new", "reviews-open"}
    for s in gh:
        assert s["argv"][s["argv"].index("--repo") + 1] == "acme/demo-svc"
    assert "notes" not in w


def test_routine_config_and_source_tags_render(tmp_path) -> None:
    extra = ("routines:\n  morning: {prewarm: false}\n  eod: {stop_workers: stalled}\n  nudge_after: 3h\n"
             "  ignore_reviewers: [review-bot]\n"
             "watch:\n  sources:\n    - {id: vault-hot, how: \"read hot.md since {since}\", routines: [morning]}\n")
    w = watch(render(tmp_path, extra))
    assert w["routines"]["morning"] == {"prewarm": False} and w["routines"]["nudge_after"] == "3h"
    assert w["routines"]["eod"] == {"stop_workers": "stalled"} and w["routines"]["ignore_reviewers"] == ["review-bot"]
    assert next(s for s in w["sources"] if s["id"] == "vault-hot")["routines"] == ["morning"]


@pytest.mark.parametrize("extra,msg", [
    ("routines:\n  bogus: 1\n", "'routines' must be a mapping"),
    ("routines:\n  anchor: {midday: '25:00'}\n", "routines.anchor.midday"),
    ("routines:\n  eod: {stop_workers: all}\n", "routines.eod"),
    ("routines:\n  nudge_after: soon\n", "routines.nudge_after"),
    ("routines:\n  morning: {prewarm_days: weekdays}\n", "prewarm_days"),
    ("watch:\n  sources:\n    - {id: x, how: y, routines: [lunch]}\n", "routines' must be a non-empty subset"),
])
def test_bad_routine_config_is_refused(tmp_path, extra: str, msg: str) -> None:
    with pytest.raises(rk.ConfigError, match=msg):
        render(tmp_path, extra)


def test_pi_has_no_watch_json_and_no_routines_reference(tmp_path) -> None:
    out = render(tmp_path, harness="pi")
    assert not (out / "demo-representative" / "references" / "routines.md").exists()
    assert not (out / "demo-representative" / "templates" / "watch.json").exists()


def test_solo_watch_json_has_no_routines(tmp_path) -> None:
    out = tmp_path / "out"
    rk.render_stack(_KIT / "examples" / "solo.yaml", out, _KIT)
    w = json.loads((out / "home-garden-manager" / "templates" / "watch.json").read_text())
    assert "routines" not in w


def test_rendered_team_watch_json_drives_a_routine(tmp_path) -> None:
    """Round trip: the rendered watch.json's routines block is what manager_ctl.py reads."""
    import os
    import shutil
    import subprocess
    import sys
    out = render(tmp_path)
    room = tmp_path / "room"
    room.mkdir()
    for f in (out / "demo-representative" / "templates").iterdir():
        shutil.copy(f, room / f.name)
    w = json.loads((room / "watch.json").read_text())
    w["sources"] = []  # no network in tests
    w["calendar"] = {"tz": "UTC", "days": "sun-thu", "hours": "09:00-19:00"}
    (room / "watch.json").write_text(json.dumps(w))
    env = {**os.environ, "REP_KIT_HOOK_NOW": "2026-12-06T09:30:00Z"}
    proc = subprocess.run([sys.executable, str(out / "demo-representative" / "assets" / "manager_ctl.py"),
                           "sweep", "--room", str(room)], capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0 and "ROUTINE morning" in proc.stdout, proc.stderr


def test_routines_reference_makes_no_unattended_slack_draft(tmp_path) -> None:
    text = (render(tmp_path) / "demo-representative" / "references" / "routines.md").read_text()
    assert "writes no Slack draft" in text and "a Slack draft via" not in text

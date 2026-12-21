"""`harness: claude-desktop`: a comms-only rep for Claude Desktop Chat > Projects,
packaged as a zip for Customize > Skills upload. Rendered through the REAL kit."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from .test_rep_kit_render import (MINIMAL_VALID, PINNED_NOW, _REAL_KIT_ROOT,
                                  _write, rk)

DESKTOP = MINIMAL_VALID + "harness: claude-desktop\n"
FILES = {"demo-agent-comms/SKILL.md", "demo-agent-comms/SETUP.md",
         "demo-agent-comms/references/security.md"}


def _render(tmp_path: Path, text: str = DESKTOP, **kw) -> tuple[Path, list[Path]]:
    cfg = _write(tmp_path / "rep-kit.config.yaml", text)
    out = tmp_path / "consumer"
    return out, rk.render_stack(cfg, out, _REAL_KIT_ROOT, now=PINNED_NOW, **kw)


def test_config_accepts_claude_desktop(tmp_path: Path) -> None:
    cfg = rk.load_config(_write(tmp_path / "c.yaml", DESKTOP))
    assert cfg["harness"] == "claude-desktop"
    assert cfg["comms_scope"] == "desktop"
    assert cfg["approvers"] == []          # the dev is the only approver: no self-ask
    assert cfg["approvers_any"] == "no"


def test_claude_code_and_pi_keep_full_scope(tmp_path: Path) -> None:
    for harness in ("claude-code", "pi"):
        cfg = rk.load_config(_write(tmp_path / f"{harness}.yaml",
                                    MINIMAL_VALID + f"harness: {harness}\n"))
        assert cfg["comms_scope"] == "full"


def test_renders_only_the_comms_skill(tmp_path: Path) -> None:
    out, written = _render(tmp_path)
    assert {p.relative_to(out).as_posix() for p in written} == FILES
    assert not (out / "demo-representative").exists()


def test_zip_holds_the_skill_folder_with_setup_inside(tmp_path: Path) -> None:
    out, written = _render(tmp_path)
    zpath = out / "demo-agent-comms.zip"
    assert zpath not in written          # check() reads every returned path as text
    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
        dirs = ["demo-agent-comms/", "demo-agent-comms/references/"]
        assert names == sorted(FILES | set(dirs))   # top folder == the skill's `name:`
        for name in sorted(FILES):
            assert zf.read(name) == (out / name).read_bytes()
        setup_first = zf.read("demo-agent-comms/SETUP.md").decode().splitlines()[0]
    assert "Chat > Projects" in setup_first and "not Code" in setup_first


def test_zip_is_byte_stable(tmp_path: Path) -> None:
    a, _ = _render(tmp_path / "a")
    b, _ = _render(tmp_path / "b")
    assert (a / "demo-agent-comms.zip").read_bytes() == (b / "demo-agent-comms.zip").read_bytes()


def test_desktop_setup_not_claude_code_setup(tmp_path: Path) -> None:
    out, _ = _render(tmp_path)
    skill = (out / "demo-agent-comms" / "SKILL.md").read_text()
    setup = (out / "demo-agent-comms" / "SETUP.md").read_text()
    for text in (skill, setup):
        assert "Customize > Connectors" in text
        assert "claude mcp list" not in text
        assert "Never post live" in text
    assert "slack_send_message_draft" in skill
    assert "<@UXALEX0001>" in skill      # roster + approver ASK line


@pytest.mark.parametrize("dropped", [
    "references/protocol.md", "](./THREAT-MODEL.md)", "mailbox.py", "heartbeat --focus",
    "## Announce yourself", "## Presence", "Pair claims with worktrees", "Jira",
    "-representative` skill",
])
def test_desktop_drops_claude_code_only_rules(tmp_path: Path, dropped: str) -> None:
    out, written = _render(tmp_path)
    for p in written:
        assert dropped not in p.read_text(), f"{dropped!r} in {p.relative_to(out)}"


def test_claude_code_security_md_still_links_threat_model(tmp_path: Path) -> None:
    out, _ = _render(tmp_path, MINIMAL_VALID)
    sec = (out / "demo-agent-comms" / "references" / "security.md").read_text()
    assert "[`THREAT-MODEL.md`](./THREAT-MODEL.md)" in sec


def test_mailbox_transport_rejected(tmp_path: Path) -> None:
    text = DESKTOP.replace("posting: draft-first}",
                           "posting: draft-first, transport: mailbox}")
    with pytest.raises(rk.ConfigError, match="claude-desktop.*slack"):
        rk.load_config(_write(tmp_path / "c.yaml", text))


def test_contributor_profile_rejects_claude_desktop(tmp_path: Path) -> None:
    text = ("profile: contributor\nproject: demo\ndev: alex\nharness: claude-desktop\n"
            "repos:\n  - {name: svc, upstream: Org/svc, owners: [Bo]}\n")
    with pytest.raises(rk.ConfigError, match="profile: contributor takes claude-code or pi"):
        rk.load_config(_write(tmp_path / "c.yaml", text))


def test_check_is_in_sync_and_drift_gate_sees_the_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, _ = _render(tmp_path)
    cfg = tmp_path / "rep-kit.config.yaml"
    assert all(not r.reason for r in rk.check(cfg, out, _REAL_KIT_ROOT))
    monkeypatch.setattr(rk, "kit_version", lambda _root: "bumpedkitver")
    reasons = {r.reason for r in rk.check_remote(cfg, out, _REAL_KIT_ROOT)}
    assert "kit-ahead" in reasons


def test_dev_neutral_render_has_no_dev_name(tmp_path: Path) -> None:
    out, written = _render(tmp_path, dev_neutral=True)
    for p in written:
        assert "alex-demo" not in p.read_text()


def test_switching_a_claude_code_dir_to_desktop_warns_about_the_representative(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """A leftover representative would still load beside Desktop comms rules
    that forbid what it does (review-bot review on #409)."""
    cfg = _write(tmp_path / "rep-kit.config.yaml", MINIMAL_VALID)
    out = tmp_path / "consumer"
    assert rk.main(["--config", str(cfg), "--out", str(out),
                    "--kit-root", str(_REAL_KIT_ROOT)]) == 0
    capsys.readouterr()
    _write(cfg, DESKTOP)
    assert rk.main(["--config", str(cfg), "--out", str(out),
                    "--kit-root", str(_REAL_KIT_ROOT)]) == 0
    err = capsys.readouterr().err
    assert f"warning: {out / 'demo-representative'} is left from" in err


def test_desktop_eval_pack_covers_the_three_behaviours() -> None:
    import json
    data = json.loads((_REAL_KIT_ROOT / "evals" / "rendered-desktop-evals.json").read_text())
    cases = data["evals"]
    assert len(cases) >= 3 and len({c["id"] for c in cases}) == len(cases)
    assert all(c["expectations"] and "claude-desktop" in c["prompt"] for c in cases)
    joined = " ".join(c["prompt"] for c in cases)
    for marker in ("review", "claim the auth/ folder", "any replies?"):
        assert marker in joined


TWO_APPROVERS = DESKTOP.replace(
    "  - {name: Alex, slack_id: UXALEX0001, authority: approver}\n",
    "  - {name: Alex, slack_id: UXALEX0001, authority: approver, is_dev: true}\n"
    "  - {name: Bo, slack_id: UXBO000001, authority: approver}\n")


def test_review_ask_never_tags_the_dev(tmp_path: Path) -> None:
    out, _ = _render(tmp_path, TWO_APPROVERS)
    skill = (out / "demo-agent-comms/SKILL.md").read_text()
    assert "- ASK Bo (<@UXBO000001>)" in skill
    assert "ASK Alex" not in skill
    assert "- ASK <name> (<@ID>)" not in skill


def test_review_ask_with_no_other_approver_has_a_fallback(tmp_path: Path) -> None:
    out, _ = _render(tmp_path)
    skill = (out / "demo-agent-comms/SKILL.md").read_text()
    assert "ASK Alex" not in skill
    assert "- ASK <name> (<@ID>)" in skill
    assert "who to tag" in skill


def test_worst_case_desktop_description_fits(tmp_path: Path) -> None:
    from .test_description_budget import _WORST_CASE
    import yaml
    cfg = _write(tmp_path / "rep-kit.config.yaml", _WORST_CASE + "harness: claude-desktop\n")
    out = tmp_path / "out"
    rk.render_stack(cfg, out, _REAL_KIT_ROOT, now=PINNED_NOW)
    fm, _ = rk.split_frontmatter((out / "a-long-project-slug-name-agent-comms/SKILL.md").read_text())
    desc = yaml.safe_load(fm)["description"]
    assert len(desc) <= rk._MAX_DESCRIPTION_CHARS, len(desc)

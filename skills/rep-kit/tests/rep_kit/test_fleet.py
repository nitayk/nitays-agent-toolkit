"""rep_kit_render.py --fleet: render drift + hook registration across managers."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

_KIT = Path(__file__).resolve().parents[2]
if str(_KIT / "scripts") not in sys.path:
    sys.path.insert(0, str(_KIT / "scripts"))

import rep_kit_render as rk  # noqa: E402
from .test_rep_kit_render import MINIMAL_VALID  # noqa: E402

_ABS = 'python3 "{d}/.claude/skills/{p}-representative/assets/{s}"'
_ENV = 'python3 "$CLAUDE_PROJECT_DIR/.claude/skills/{p}-representative/assets/{s}"'


def _hooks(project: Path, name: str, *, form: str = _ABS, pretool: bool = True,
           start_matcher: str = "startup|resume|compact",
           pre_matcher: str = "Agent|Task|Bash|ScheduleWakeup",
           start_args: str = " --agent-id x --room r", pre_args: str = " --room r") -> None:
    cmd = lambda s: form.format(d=project, p=name, s=s)  # noqa: E731
    hooks = {"SessionStart": [{"matcher": start_matcher, "hooks": [
        {"type": "command", "command": cmd("manager_hook.py") + start_args}]}]}
    if pretool:
        hooks["PreToolUse"] = [{"matcher": pre_matcher, "hooks": [
            {"type": "command", "command": cmd("manager_ctl.py") + " pretool" + pre_args}]}]
    # An allow-list entry naming the script must not count as a registration.
    data = {"permissions": {"allow": [f"Bash({cmd('manager_ctl.py')} pretool:*)"]}, "hooks": hooks}
    (project / ".claude").mkdir(parents=True, exist_ok=True)
    (project / ".claude" / "settings.local.json").write_text(json.dumps(data), encoding="utf-8")


def _manager(root: Path, name: str, kit: Path, **hook_kw) -> Path:
    project = root / name
    cfg = project / ".claude" / "rep-kit" / "rep-kit.config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(MINIMAL_VALID.replace("project: demo", f"project: {name}")
                   + "standing_grants: []\n", encoding="utf-8")
    rk.render_stack(cfg, project / ".claude" / "skills", kit, warn_unknown=False)
    _hooks(project, name, **hook_kw)
    return project


@pytest.fixture()
def kit(tmp_path: Path) -> Path:
    k = tmp_path / "kit"
    shutil.copytree(_KIT, k, ignore=shutil.ignore_patterns("__pycache__"))
    return k


def _fleet(tmp_path: Path, names: list[str]) -> Path:
    f = tmp_path / "fleet.yaml"
    f.write_text("managers:\n" + "".join(f"  - {{name: {n}-manager, project: {n}}}\n"
                                         for n in names), encoding="utf-8")
    return f


def test_all_good_exits_zero(tmp_path: Path, kit: Path, capsys) -> None:
    _manager(tmp_path, "alpha", kit)
    _manager(tmp_path, "beta", kit, form=_ENV)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["alpha", "beta"])),
                    "--kit-root", str(kit)]) == 0
    assert "All 2 manager(s) current" in capsys.readouterr().out


def test_stale_render_and_missing_hook_exit_one_naming_both(tmp_path: Path, kit: Path,
                                                            capsys) -> None:
    _manager(tmp_path, "stale", kit)
    _manager(tmp_path, "nohook", kit, pretool=False)
    _manager(tmp_path, "good", kit, form='python3 .claude/skills/{p}-representative/assets/{s}')
    tpl = kit / "templates" / "agent-comms" / "SKILL.md.template"
    # Kit moves ahead after the render, then nohook/good re-render to catch up.
    tpl.write_text(tpl.read_text(encoding="utf-8") + "\nNEW CORE LINE\n", encoding="utf-8")
    for n in ("nohook", "good"):
        rk.render_stack(tmp_path / n / ".claude/rep-kit/rep-kit.config.yaml",
                        tmp_path / n / ".claude/skills", kit, warn_unknown=False)
    rc = rk.main(["--fleet", str(_fleet(tmp_path, ["stale", "nohook", "good"])),
                  "--kit-root", str(kit)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL  stale-manager" in out and "stale render" in out
    assert "FAIL  nohook-manager" in out and "hook missing: PreToolUse (manager_ctl.py pretool)" in out
    assert "  ok  good-manager" in out
    assert "2 of 3 manager(s)" in out


def test_ask_ledger_hooks_required_only_when_shipped(tmp_path: Path, kit: Path, capsys) -> None:
    project = _manager(tmp_path, "ledger", kit)
    (project / ".claude/skills/ledger-representative/assets/ask_ledger.py").write_text("")
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["ledger"])), "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "UserPromptSubmit (ask_ledger.py hook-prompt)" in out
    assert "Stop (ask_ledger.py hook-stop)" in out


def test_missing_config_and_project_reported_not_raised(tmp_path: Path, kit: Path,
                                                        capsys) -> None:
    project = _manager(tmp_path, "noconf", kit)
    (project / ".claude/rep-kit/rep-kit.config.yaml").unlink()
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["noconf", "ghost"])),
                    "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "config not found" in out and "project dir not found" in out


def test_bad_fleet_file_exits_two(tmp_path: Path, capsys) -> None:
    f = tmp_path / "fleet.yaml"
    f.write_text("managers: []\n", encoding="utf-8")
    assert rk.main(["--fleet", str(f)]) == 2


def test_config_still_required_without_fleet(capsys) -> None:
    assert rk.main(["--check"]) == 2


def test_kit_root_without_templates_exits_two(tmp_path: Path, capsys) -> None:
    # The repo root (no templates/) used to hash to e3b0c44298fc and fail everyone.
    f = _fleet(tmp_path, ["alpha"])
    assert rk.main(["--fleet", str(f), "--kit-root", str(_KIT.parent)]) == 2
    assert "has no templates/" in capsys.readouterr().err


@pytest.mark.parametrize("kw, gap", [
    ({"pre_matcher": "Bash"}, "PreToolUse (manager_ctl.py pretool) matcher misses Agent, Task, ScheduleWakeup"),
    ({"start_matcher": "startup"}, "SessionStart (manager_hook.py) matcher misses resume, compact"),
    ({"pre_matcher": "Agent|Tas"}, "matcher misses Task"),  # a regex fullmatch, not a substring
])
def test_narrow_matcher_is_not_healthy(tmp_path: Path, kit: Path, capsys, kw, gap) -> None:
    _manager(tmp_path, "narrow", kit, **kw)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["narrow"])), "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "hook matcher too narrow" in out and gap in out


@pytest.mark.parametrize("pre, start", [
    ("*", "*"), ("", ""), (".*", ".*"),
    ("Agent|Task|Bash|ScheduleWakeup", "startup|resume|compact|clear"),
    ("(Agent|Task)|Bash|ScheduleWakeup", "(startup|resume)|compact"),
])
def test_covering_matchers_are_healthy(tmp_path: Path, kit: Path, pre: str, start: str) -> None:
    _manager(tmp_path, "wide", kit, pre_matcher=pre, start_matcher=start)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["wide"])), "--kit-root", str(kit)]) == 0


def test_matchers_split_across_groups_still_cover(tmp_path: Path, kit: Path) -> None:
    project = _manager(tmp_path, "split", kit)
    f = project / ".claude" / "settings.local.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    grp = data["hooks"]["PreToolUse"][0]
    data["hooks"]["PreToolUse"] = [dict(grp, matcher="Agent|Task"), dict(grp, matcher="Bash|ScheduleWakeup")]
    f.write_text(json.dumps(data), encoding="utf-8")
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["split"])), "--kit-root", str(kit)]) == 0


@pytest.mark.parametrize("kw, gap", [
    ({"pre_args": ""}, "PreToolUse (manager_ctl.py pretool) lacks --room"),
    ({"pre_args": " --room"}, "PreToolUse (manager_ctl.py pretool) lacks --room"),
    ({"pre_args": " --claude-cmd claude"}, "PreToolUse (manager_ctl.py pretool) lacks --room"),
    ({"start_args": ""}, "SessionStart (manager_hook.py) lacks --agent-id, --room"),
    ({"start_args": " --agent-id x"}, "SessionStart (manager_hook.py) lacks --room"),
    ({"start_args": " --room r"}, "SessionStart (manager_hook.py) lacks --agent-id"),
])
def test_hook_without_required_args_is_not_healthy(tmp_path: Path, kit: Path, capsys, kw, gap) -> None:
    # argparse rejects these, pretool_main then fails open ("call allowed unchecked").
    _manager(tmp_path, "noargs", kit, **kw)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["noargs"])), "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "hook missing required arguments" in out and gap in out


def test_hook_args_equals_form_and_extra_args_are_healthy(tmp_path: Path, kit: Path) -> None:
    _manager(tmp_path, "eq", kit, start_args=" --agent-id=x --room=/r", pre_args=" --claude-cmd c --room /r")
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["eq"])), "--kit-root", str(kit)]) == 0


def test_malformed_solo_watch_fails_that_manager_only(tmp_path: Path, kit: Path, capsys) -> None:
    bad = _manager(tmp_path, "bad", kit)
    cfg = bad / ".claude/rep-kit/rep-kit.config.yaml"
    cfg.write_text("schema: 1\nprofile: solo\nproject: bad\ndev: Alex\nagent_id: bad-manager\n"
                   "charter: Plan things.\nwatch: 3\n", encoding="utf-8")
    _manager(tmp_path, "good", kit)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["bad", "good"])), "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "FAIL  bad-manager" in out and "'watch' must be a mapping" in out
    assert "  ok  good-manager" in out


def test_healthy_solo_manager_exits_zero(tmp_path: Path, kit: Path, capsys) -> None:
    # review-bot P1 (#471): solo configs have no team_room; that must not fail the fleet check.
    solo = _manager(tmp_path, "solo", kit)
    cfg = solo / ".claude/rep-kit/rep-kit.config.yaml"
    cfg.write_text("schema: 1\nprofile: solo\nproject: solo\ndev: Alex\nagent_id: solo-manager\n"
                   "charter: Plan things.\n", encoding="utf-8")
    shutil.rmtree(solo / ".claude" / "skills")
    rk.render_stack(cfg, solo / ".claude" / "skills", kit, warn_unknown=False)
    _hooks(solo, "solo")
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["solo"])), "--kit-root", str(kit)]) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "render check failed" not in out


def test_unexpected_exception_is_contained_per_manager(tmp_path: Path, kit: Path, capsys,
                                                       monkeypatch) -> None:
    _manager(tmp_path, "boom", kit)
    _manager(tmp_path, "good", kit)
    real = rk.load_config

    def flaky(path, **kw):
        if "boom" in str(path):
            raise AttributeError("surprise")
        return real(path, **kw)
    monkeypatch.setattr(rk, "load_config", flaky)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["boom", "good"])), "--kit-root", str(kit)]) == 1
    out = capsys.readouterr().out
    assert "FAIL  boom-manager" in out and "surprise" in out and "  ok  good-manager" in out


def test_board_older_than_state_is_reported_stale(tmp_path: Path, kit: Path, capsys) -> None:
    project = _manager(tmp_path, "boardy", kit)
    room = project / "docs" / "team-room"
    room.mkdir(parents=True)
    (room / "STATE.md").write_text("# board\n", encoding="utf-8")
    fleet = _fleet(tmp_path, ["boardy"])
    assert rk.main(["--fleet", str(fleet), "--kit-root", str(kit)]) == 1
    assert "board missing" in capsys.readouterr().out
    (room / "board.html").write_text("<html></html>", encoding="utf-8")
    import os
    os.utime(room / "STATE.md", (1_000_000_000, 1_000_000_000))
    assert rk.main(["--fleet", str(fleet), "--kit-root", str(kit)]) == 0
    os.utime(room / "board.html", (999_999_000, 999_999_000))
    assert rk.main(["--fleet", str(fleet), "--kit-root", str(kit)]) == 1
    assert "stale board" in capsys.readouterr().out


def test_home_relative_team_room_is_expanded(tmp_path: Path, kit: Path, capsys, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / "rooms/demo").mkdir(parents=True)
    (home / "rooms/demo/STATE.md").write_text("# s\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    project = _manager(tmp_path, "tilde", kit)
    cfg = project / ".claude/rep-kit/rep-kit.config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "team_room: {path: ~/rooms/demo}\n", encoding="utf-8")
    rk.render_stack(cfg, project / ".claude/skills", kit, warn_unknown=False)
    assert rk.main(["--fleet", str(_fleet(tmp_path, ["tilde"])), "--kit-root", str(kit)]) == 1
    assert "board missing" in capsys.readouterr().out

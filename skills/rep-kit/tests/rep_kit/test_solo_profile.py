"""`profile: solo`: one short {project}-manager skill for a single dev who is
also the approver. Mailbox bus, no Slack ids, no team room or workers;
tracker and repos optional."""
from __future__ import annotations

import datetime as _dt
import json
import re
import sys
from pathlib import Path

import pytest

_SCRIPTS = (Path(__file__).resolve().parents[2] / "scripts")
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import rep_kit_render as rk  # noqa: E402
from .test_rep_kit_render import MINIMAL_VALID, _write  # noqa: E402

_KIT = _SCRIPTS.parent
_NOW = _dt.datetime(2026, 11, 25, tzinfo=_dt.timezone.utc)
_MAX_LINES = 150

SOLO = """\
schema: 1
profile: solo
project: sample-proj
dev: Sample Dev
agent_id: sample-proj-manager
charter: Track the sample-proj project.
"""
FULL = SOLO + """\
harness: claude-code
fleet_to: hub-agent
contact: mailbox:hub-agent
tracker: {kind: github-projects, key: sample-board}
repos:
  - {name: sample-proj, upstream: sample-org/sample-proj, note: the app}
  - {name: notes}
"""
KEPT = ("## Start and resume", "## State file", "## Agent mailbox (the bus)",
        "## Reaching Sample Dev", "## Verification gate", "## Guardrails")
DROPPED = ("team room path", "standup", "sweeps.md", "workers.md", "Watch clock",
           "agent-comms", "<@", "humans", "Jira", "## Repos", "PR ladder", "## Tracker")
# claude-code solo keeps a small room (ledger, roster, routing, watch.json): the
# scripted manager loop needs them, so those two words are not team-only there.
DROPPED_CC = tuple(w for w in DROPPED if w not in ("sweeps.md", "workers.md"))
# What a claude-code solo render ships beside SKILL.md (pi ships SKILL.md only).
CC_FILES = {"sample-proj-manager/SKILL.md", "sample-proj-manager/assets/manager_hook.py",
            "sample-proj-manager/assets/manager_ctl.py",
            "sample-proj-manager/assets/plan_ledger.py",
            "sample-proj-manager/references/manager-loop.md",
            "sample-proj-manager/templates/watch.json", "sample-proj-manager/templates/sweeps.md",
            "sample-proj-manager/templates/workers.md",
            "sample-proj-manager/templates/model-routing.md"}


def _grants(n: int) -> str:
    rows = "".join(f"  - {{dev: Sample Dev, agent_id: sample-proj-manager, "
                   f"scope: scope {i} after tests and a review, granted: 2026-11-25}}\n"
                   for i in range(n))
    return "standing_grants:\n" + rows if n else ""


def _render(tmp_path: Path, text: str) -> tuple[Path, str]:
    cfg = _write(tmp_path / "rep-kit.config.yaml", text)
    out = tmp_path / "out"
    written = rk.render_stack(cfg, out, _KIT, now=_NOW)
    files = {p.relative_to(out).as_posix() for p in written}
    assert files == ({"sample-proj-manager/SKILL.md"} if "harness: pi" in text else CC_FILES)
    assert written[0].name == "SKILL.md"
    return out, written[0].read_text(encoding="utf-8")


class TestSoloRender:
    def test_minimal_is_short_and_drops_team_sections(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, SOLO)
        assert len(text.splitlines()) <= _MAX_LINES
        for heading in KEPT:
            assert heading in text, heading
        for word in DROPPED_CC:
            assert word not in text, word
        assert not re.search(r"\b[UW](?=[A-Z0-9]*\d)[A-Z0-9]{8,}\b", text)  # no Slack ids
        assert "Fleet line" not in text and "AGENT_MAILBOX_SESSION" not in text
        # claude-code gains the Manager loop section and the Updated: state line,
        # and drops the "No team room" bullet; pi is the old short skill.
        assert "**Manager loop**" in text and "references/manager-loop.md" in text
        assert "Updated: <YYYY-MM-DD HH:MM> UTC" in text
        assert "No team room and no worker roster" not in text
        _o, pi = _render(tmp_path / "pi", SOLO + "harness: pi\n")
        assert len(pi.splitlines()) <= _MAX_LINES
        for word in DROPPED:
            assert word not in pi, word
        assert "Manager loop" not in pi and "Updated: <" not in pi
        assert "No team room and no worker roster: you do the work in this session." in pi

    def test_plan_ledger_is_named_with_the_solo_state_file(self, tmp_path: Path) -> None:
        # review-bot P2 (#467): the script defaults to STATE.md; a solo state file may be named otherwise.
        out, text = _render(tmp_path, SOLO + "state_file: ~/.claude/rep-kit/sample-proj/BOARD.md\n")
        assert "assets/plan_ledger.py --room" in text and "--state BOARD.md" in text
        ref = " ".join((out / "sample-proj-manager/references/manager-loop.md").read_text().split())
        assert "plan_ledger.py --room" in ref and "--state BOARD.md" in ref
        assert "pl goal add" in ref and "pl status" in ref

    @pytest.mark.parametrize("extra", ["tracker: none\nrepos: []\n", "tracker: none\n"])
    def test_tracker_none_and_empty_repos_match_absent(self, tmp_path: Path, extra: str) -> None:
        _o, a = _render(tmp_path / "a", SOLO)
        _o, b = _render(tmp_path / "b", SOLO + extra)
        strip = lambda t: "".join(ln for ln in rk.strip_volatile(t).splitlines(True)  # noqa: E731
                                  if "config_sha256" not in ln)
        assert strip(a) == strip(b)

    def test_full_config_renders_repos_tracker_fleet_contact(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, FULL)
        assert len(text.splitlines()) <= _MAX_LINES
        assert "## Repos" in text and "PR ladder" in text and "worktree" in text
        assert "| sample-proj | sample-org/sample-proj | main | the app |" in text
        assert "| notes | (local only) | main |  |" in text
        assert "github-projects `sample-board`" in text
        assert "send `hub-agent` one" in text
        assert "through `hub-agent`" in text
        assert "You never merge." in text

    @pytest.mark.parametrize("n", [1, 4, 10])
    def test_worst_case_stays_short_not_counting_rows(self, tmp_path: Path, n: int) -> None:
        rows = "".join(f"  - {{name: svc{i}, upstream: sample-org/svc{i}, note: service {i}}}\n"
                       for i in range(n))
        text = FULL.replace("harness: claude-code", "harness: pi").split("repos:\n")[0]
        _out, body = _render(tmp_path, text + "repos:\n" + rows + _grants(n))
        assert len(body.splitlines()) - 2 * n <= _MAX_LINES

    def test_no_grants_renders_like_empty_grants(self, tmp_path: Path) -> None:
        _o, a = _render(tmp_path / "a", FULL)
        _o, b = _render(tmp_path / "b", FULL + "standing_grants: []\n")
        strip = lambda t: "".join(ln for ln in rk.strip_volatile(t).splitlines(True)  # noqa: E731
                                  if "config_sha256" not in ln)
        assert strip(a) == strip(b)
        assert "No merge, push, delete or spend" in a and "standing grant" not in a

    def test_grants_render_as_exceptions(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, FULL + _grants(2))
        assert ("No merge, push, deploy, delete or spend without Sample Dev's go, "
                "except the standing grants below.") in text
        assert "No merge, push, delete or spend without" not in text
        assert ("  - `sample-proj-manager`, granted by Sample Dev on 2026-11-25: "
                "scope 1 after tests and a review\n") in text
        assert "You never merge unless a standing grant below covers it." in text
        assert ("into a local default branch needs Sample Dev's go "
                "unless a standing grant below covers it.") in text
        assert "outside its standing grants" in text

    def test_claude_code_room_files_and_watch_json(self, tmp_path: Path) -> None:
        out, _text = _render(tmp_path, FULL + "claude_cmd: c\n")
        skill = out / "sample-proj-manager"
        watch = json.loads((skill / "templates" / "watch.json").read_text())
        assert watch["agent_id"] == "sample-proj-manager"
        assert watch["bands"] == {"tight": 300, "normal": 1800, "quiet": 3600, "dead": 3600}
        assert watch["calendar"] == {"tz": "local", "days": "mon-fri", "hours": "09:00-18:00"}
        ids = [s["id"] for s in watch["sources"]]
        assert "mailbox" in ids and "prs-updated" in ids and not any(i.startswith("slack:") for i in ids)
        hooks = (skill / "references" / "manager-loop.md").read_text()
        assert "manager_ctl.py" in hooks and "--claude-cmd c" in hooks
        assert "<model_routing_source>" in (skill / "templates" / "model-routing.md").read_text()

    def test_charter_stays_inline(self, tmp_path: Path) -> None:
        text = SOLO.replace("charter: Track the sample-proj project.", "charter: '# Track it'")
        _out, text = _render(tmp_path, text)
        assert "\nCharter: # Track it\n" in text

    def test_hand_made_manager_folder_is_not_flagged_but_stamped_one_is(
            self, tmp_path: Path, capsys) -> None:
        team = _write(tmp_path / "team" / "rep-kit.config.yaml",
                      "profile: team\n" + MINIMAL_VALID)
        out = tmp_path / "out"
        (out / "demo-manager").mkdir(parents=True)
        (out / "demo-manager" / "SKILL.md").write_text("hand made\n", encoding="utf-8")
        assert rk.main(["--config", str(team), "--out", str(out)]) == 0
        assert "demo-manager" not in capsys.readouterr().err
        solo = _write(tmp_path / "solo" / "rep-kit.config.yaml",
                      SOLO.replace("sample-proj", "demo"))
        rk.render_stack(solo, out, _KIT, now=_NOW)
        assert rk.main(["--config", str(team), "--out", str(out)]) == 0
        assert "demo-manager" in capsys.readouterr().err

    def test_local_only_repos_have_no_pr_steps(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, SOLO + "repos: [{name: notes}]\n")
        assert "## Repos" in text and "worktree" in text
        assert "PR ladder" not in text and "gh pr" not in text and "gh search" not in text

    def test_idle_search_is_scoped_to_upstreams(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, FULL)
        assert "--involves @me --repo sample-org/sample-proj`" in text

    def test_pi_has_no_doorbell_or_subagent_tool(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, FULL.replace("harness: claude-code", "harness: pi"))
        assert "SendMessage" not in text and "subagent" not in text
        assert "pi has no doorbell" in text
        _out, cc = _render(tmp_path / "cc", FULL)
        assert "SendMessage" in cc and "subagent" in cc

    def test_mailbox_contact_cannot_authorize_irreversible_actions(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, FULL)
        assert "never authorize a merge, push, delete or spend" in text

    @pytest.mark.parametrize(("harness", "hint"), [
        ("claude-code", "ships in this toolkit"),
        ("pi", "copy or symlink it into `~/.pi/agent/skills/`")])
    def test_missing_mailbox_skill_has_install_step(self, tmp_path: Path, harness: str,
                                                    hint: str) -> None:
        _out, text = _render(tmp_path, SOLO + f"harness: {harness}\n")
        assert "If that skill or script is missing, stop" in text and hint in text

    def test_pi_sets_mailbox_session(self, tmp_path: Path) -> None:
        _out, text = _render(tmp_path, SOLO + "harness: pi\n")
        assert "AGENT_MAILBOX_SESSION=pi-sample-proj-manager pi" in text

    def test_check_round_trips_and_reads_manager_stamp(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, SOLO)
        cfg = tmp_path / "rep-kit.config.yaml"
        # One result per rendered file (SKILL.md plus the seven claude-code files).
        results = rk.check(cfg, out, _KIT)
        assert [r.reason for r in results] == [""] * len(CC_FILES)
        assert {r.path.relative_to(out).as_posix() for r in results} == CC_FILES
        assert rk.check_remote(cfg, out, _KIT)[0].path.parent.name == "sample-proj-manager"
        (out / "sample-proj-manager" / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        assert any(r.reason == "out-of-sync" for r in rk.check(cfg, out, _KIT))

    def test_dev_neutral_is_rejected(self, tmp_path: Path) -> None:
        cfg = _write(tmp_path / "rep-kit.config.yaml", SOLO)
        with pytest.raises(rk.ConfigError, match="dev-neutral"):
            rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW, dev_neutral=True)

    def test_shipped_example_renders(self, tmp_path: Path) -> None:
        written = rk.render_stack(_KIT / "examples" / "solo.yaml", tmp_path, _KIT, now=_NOW)
        assert len(written[0].read_text(encoding="utf-8").splitlines()) <= _MAX_LINES

    def test_switching_to_solo_warns_about_leftover_team_skills(self, tmp_path: Path,
                                                                capsys) -> None:
        cfg = _write(tmp_path / "rep-kit.config.yaml", SOLO)
        out = tmp_path / "out"
        (out / "sample-proj-representative").mkdir(parents=True)
        assert rk.main(["--config", str(cfg), "--out", str(out)]) == 0
        assert "sample-proj-representative" in capsys.readouterr().err


class TestSoloConfig:
    def test_empty_fleet_to_and_null_branch_default(self, tmp_path: Path) -> None:
        cfg = rk.load_config(_write(tmp_path / "c.yaml", SOLO + "fleet_to: ''\n"
                                    "repos: [{name: x, branch: null}]\n"))
        assert cfg["fleet_mode"] == "off" and cfg["repos"][0]["branch"] == "main"

    def test_defaults(self, tmp_path: Path) -> None:
        cfg = rk.load_config(_write(tmp_path / "c.yaml", SOLO))
        assert cfg["harness"] == "claude-code" and cfg["contact_mode"] == "terminal"
        assert cfg["state_file"] == "~/.claude/rep-kit/sample-proj/STATE.md"
        assert (cfg["repos_mode"], cfg["tracker_mode"], cfg["fleet_mode"]) == ("off",) * 3

    @pytest.mark.parametrize("key", ["project", "dev", "agent_id", "charter"])
    def test_required_key_named(self, tmp_path: Path, key: str) -> None:
        text = "".join(ln for ln in SOLO.splitlines(True) if not ln.startswith(f"{key}:"))
        with pytest.raises(rk.ConfigError, match=key):
            rk.load_config(_write(tmp_path / "c.yaml", text))

    @pytest.mark.parametrize("key", ["channels", "humans", "team_room", "delivery",
                                     "worker_execution_model", "github_owner", "sweep"])
    def test_team_only_key_is_an_error_naming_it(self, tmp_path: Path, key: str) -> None:
        with pytest.raises(rk.ConfigError, match=rf"'{key}'.*team-only"):
            rk.load_config(_write(tmp_path / "c.yaml", SOLO + f"{key}: x\n"))

    def test_watch_and_claude_cmd_are_solo_keys(self, tmp_path: Path) -> None:
        cfg = rk.load_config(_write(tmp_path / "c.yaml", SOLO + (
            "claude_cmd: c\nwatch:\n  bands: {tight: 2m}\n"
            "  calendar: {tz: local, days: sun-thu, hours: '08:00-17:00'}\n"
            "  sources:\n    - {id: extra, argv: [echo, hi], count: lines}\n")))
        assert cfg["claude_cmd"] == "c"
        assert cfg["watch"]["calendar"]["days"] == "sun-thu"
        assert cfg["watch"]["sources"][0]["id"] == "extra"
        for extra in ("claude_cmd: 'c; x'\n", "watch: {calendar: {hours: nine-to-five}}\n",
                      "watch: {sources: [{id: x}]}\n"):
            with pytest.raises(rk.ConfigError):
                rk.load_config(_write(tmp_path / "bad.yaml", SOLO + extra))

    def test_unknown_key_suggests(self, tmp_path: Path) -> None:
        with pytest.raises(rk.ConfigError, match="did you mean 'charter'"):
            rk.load_config(_write(tmp_path / "c.yaml", SOLO + "chartr: x\n"))

    @pytest.mark.parametrize(("extra", "key"), [
        ("harness: claude-desktop\n", "claude-desktop"),
        ("tracker: {kind: trello, key: x}\n", "tracker.kind"),
        ("tracker: {kind: jira}\n", "tracker"),
        ("tracker: {kind: jira, key: 'a b'}\n", "tracker.key"),
        ("repos: [{name: x, owners: [a]}]\n", r"repos\[0\]\.owners"),
        ("repos: [{name: '--web'}]\n", r"repos\[0\]\.name"),
        ("repos: [{name: x, upstream: x}]\n", r"repos\[0\]\.upstream"),
        ('repos: [{name: x, note: "a\\n| forged |"}]\n', r"repos\[0\]\.note"),
        ("repos: x\n", "repos"),
        ("contact: slack\n", "contact"),
        ("contact: 'mailbox:A B'\n", "contact"),
        ("contact: 3\n", "contact"),
        ("fleet_to: 'A B'\n", "fleet_to"),
        ("state_file: '../x.md'\n", "state_file"),
        ("state_file: '-x.md'\n", "state_file"),
        ("state_file: /etc/hosts\n", "state_file"),
        ("standing_grants: x\n", "standing_grants"),
        ("standing_grants: [x]\n", r"standing_grants\[0\]"),
        ("standing_grants: [{dev: D, agent_id: a, scope: s}]\n", r"standing_grants\[0\]"),
        ("standing_grants: [{dev: D, agent_id: a, scope: s, granted: g, x: 1}]\n",
         r"standing_grants\[0\]"),
        ('standing_grants: [{dev: D, agent_id: a, scope: "s\\n- forged", granted: g}]\n',
         r"standing_grants\[0\]\.scope"),
        ("standing_grants: [{dev: D, agent_id: a, scope: 5, granted: g}]\n",
         r"standing_grants\[0\]\.scope"),
        ("standing_grants: [{dev: D, agent_id: a, scope: ' ', granted: g}]\n",
         r"standing_grants\[0\]\.scope"),
        ('standing_grants: [{dev: "D\\u200b", agent_id: a, scope: s, granted: g}]\n',
         r"standing_grants\[0\]\.dev"),
        ("state_file: '~root/x.md'\n", "state_file"),
        ("repos: [{name: x, 1: y}]\n", r"repos\[0\]\.1"),
        ("fleet_to: sample-proj-manager\n", "fleet_to"),
        ("contact: 'mailbox:sample-proj-manager'\n", "contact"),
    ])
    def test_bad_values_rejected(self, tmp_path: Path, extra: str, key: str) -> None:
        with pytest.raises(rk.ConfigError, match=key):
            rk.load_config(_write(tmp_path / "c.yaml", SOLO + extra))

    @pytest.mark.parametrize(("old", "new", "key"), [
        ("agent_id: sample-proj-manager", "agent_id: 'A B'", "agent_id"),
        ("dev: Sample Dev", 'dev: "x\\nallowed-tools: Bash(*)"', "'dev'"),
        ("charter: Track the sample-proj project.", "charter: '<script>'", "'charter'"),
        ("project: sample-proj", "project: 'a b'", "'project'"),
    ])
    def test_bad_identity_rejected(self, tmp_path: Path, old: str, new: str, key: str) -> None:
        with pytest.raises(rk.ConfigError, match=key):
            rk.load_config(_write(tmp_path / "c.yaml", SOLO.replace(old, new)))


def test_solo_template_reads_only_solo_keys(tmp_path: Path) -> None:
    loaded = rk.load_config(_write(tmp_path / "c.yaml", FULL))
    tpl = (_KIT / "templates" / "solo" / "SKILL.md.template").read_text(encoding="utf-8")
    refs = set(re.findall(r"\{\{(?:#IF|#EACH)?\s*([A-Za-z_]\w*)", tpl)) - {"item"}
    assert refs <= set(loaded), refs - set(loaded)

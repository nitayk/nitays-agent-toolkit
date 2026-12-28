"""`profile: contributor`: one short {project}-contributor skill for a dev who
only contributes PRs to another team's repo. The team profile (the default)
must render exactly as before."""
from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path

import pytest

_SCRIPTS = (Path(__file__).resolve().parents[2] / "scripts")
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import rep_kit_render as rk  # noqa: E402
from .test_rep_kit_render import MINIMAL_VALID, _write  # noqa: E402

_KIT = _SCRIPTS.parent
_NOW = _dt.datetime(2026, 11, 9, tzinfo=_dt.timezone.utc)
_MAX_LINES = 150

CONTRIBUTOR = """\
schema: 1
profile: contributor
project: bridge
dev: Sample Dev
harness: claude-code
delivery: {policy: never-self-merge}
repos:
  - {name: bridge, branch: main, upstream: example-org/bridge, owners: [Owner One, Owner Two], note: the bridge service}
"""

KEPT = ("## Repos and owners", "## Start and resume", "## State file",
        "## Work on main, change in worktrees", "## The PR ladder",
        "## Verification gate", "## Guardrails")
DROPPED = ("team room", "standup", "sweep", "Jira", "digest", "Watch clock",
           "ScheduleWakeup", "workers.md", "github-projects", "Review for others",
           "Docs stewardship", "agent-comms")


def _render(tmp_path: Path, text: str) -> tuple[Path, list[Path]]:
    cfg = _write(tmp_path / "rep-kit.config.yaml", text)
    out = tmp_path / "out"
    return out, rk.render_stack(cfg, out, _KIT, now=_NOW)


def _stripped(paths: list[Path], root: Path) -> dict[str, str]:
    """Rendered files minus the stamp lines that legitimately differ, and with the out dir
    (the hook snippet names its scripts by absolute path) written as `<out>`."""
    def clean(text: str) -> str:
        return "".join(line for line in rk.strip_volatile(text).splitlines(keepends=True)
                       if "config_sha256" not in line).replace(str(root.absolute()), "<out>")
    return {p.relative_to(root).as_posix(): clean(p.read_text(encoding="utf-8"))
            for p in paths if p.suffix == ".md"}


class TestTeamUnchanged:
    def test_explicit_team_profile_loads_without_warning(self, tmp_path: Path, capsys) -> None:
        cfg = rk.load_config(_write(tmp_path / "c.yaml", "profile: team\n" + MINIMAL_VALID))
        assert cfg["profile"] == "team"
        assert "warning" not in capsys.readouterr().err.lower()

    def test_explicit_team_renders_like_no_profile(self, tmp_path: Path) -> None:
        a_out, a = _render(tmp_path / "a", MINIMAL_VALID)
        b_out, b = _render(tmp_path / "b", "profile: team\n" + MINIMAL_VALID)
        assert _stripped(a, a_out) == _stripped(b, b_out)
        assert not (b_out / "demo-contributor").exists()

    def test_unknown_profile_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(rk.ConfigError, match="profile"):
            rk.load_config(_write(tmp_path / "c.yaml", "profile: duo\n" + MINIMAL_VALID))


class TestContributorRender:
    def test_renders_one_short_skill_and_no_comms(self, tmp_path: Path) -> None:
        out, written = _render(tmp_path, CONTRIBUTOR)
        assert [p.relative_to(out).as_posix() for p in written] == ["bridge-contributor/SKILL.md"]
        text = written[0].read_text(encoding="utf-8")
        assert len(text.splitlines()) <= _MAX_LINES
        assert "name: bridge-contributor" in text

    def test_stays_short_with_several_repos_and_mailbox(self, tmp_path: Path) -> None:
        rows = "".join(
            f"  - {{name: svc{i}, branch: main, upstream: example-org/svc{i}, "
            f"owners: [Owner {i}], note: service {i}}}\n" for i in range(4))
        text = CONTRIBUTOR.split("repos:\n")[0] + "agent_id: dev-bridge\nrepos:\n" + rows
        _out, written = _render(tmp_path, text)
        body = written[0].read_text(encoding="utf-8")
        assert len(body.splitlines()) <= _MAX_LINES
        assert "## Agent mailbox" in body and "dev-bridge" in body

    def test_keeps_only_the_contributor_sections(self, tmp_path: Path) -> None:
        _out, written = _render(tmp_path, CONTRIBUTOR)
        text = written[0].read_text(encoding="utf-8")
        for heading in KEPT:
            assert heading in text, heading
        for word in DROPPED:
            assert word.lower() not in text.lower(), word
        assert "## Agent mailbox" not in text  # no agent_id -> no mailbox section
        assert "example-org/bridge" in text and "Owner One, Owner Two" in text
        assert "Never merge" in text and "force-push" in text
        assert "rep-kit.config.yaml" in text

    def test_description_names_the_trigger(self, tmp_path: Path) -> None:
        _out, written = _render(tmp_path, CONTRIBUTOR)
        fm, _ = rk.split_frontmatter(written[0].read_text(encoding="utf-8"))
        assert "contribute PRs to another team's repo" in " ".join(fm.split())

    def test_check_round_trips(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, CONTRIBUTOR)
        cfg = tmp_path / "rep-kit.config.yaml"
        assert all(not r.reason for r in rk.check(cfg, out, _KIT))
        (out / "bridge-contributor" / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        assert any(r.reason == "out-of-sync" for r in rk.check(cfg, out, _KIT))

    def test_dev_neutral_is_rejected(self, tmp_path: Path) -> None:
        cfg = _write(tmp_path / "rep-kit.config.yaml", CONTRIBUTOR)
        with pytest.raises(rk.ConfigError, match="dev-neutral"):
            rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW, dev_neutral=True)


class TestContributorConfig:
    def test_defaults_delivery_harness_and_state_file(self, tmp_path: Path) -> None:
        text = CONTRIBUTOR.replace("harness: claude-code\n", "").replace(
            "delivery: {policy: never-self-merge}\n", "")
        cfg = rk.load_config(_write(tmp_path / "c.yaml", text))
        assert cfg["delivery"]["policy"] == "never-self-merge"
        assert cfg["harness"] == "claude-code"
        assert cfg["state_file"] == ".contributor-state.md"

    @pytest.mark.parametrize("key", ["project", "dev", "repos"])
    def test_required_key_named(self, tmp_path: Path, key: str) -> None:
        lines = [ln for ln in CONTRIBUTOR.splitlines(keepends=True)
                 if not ln.startswith(f"{key}:") and not (key == "repos" and ln.startswith("  - "))]
        with pytest.raises(rk.ConfigError, match=key):
            rk.load_config(_write(tmp_path / "c.yaml", "".join(lines)))

    @pytest.mark.parametrize("key", ["channels", "humans", "tracker", "team_room", "watch",
                                     "worker_execution_model", "standing_grants",
                                     "github_owner", "sweep", "project_sections"])
    def test_team_only_key_is_an_error_naming_it(self, tmp_path: Path, key: str) -> None:
        with pytest.raises(rk.ConfigError, match=rf"'{key}'.*team"):
            rk.load_config(_write(tmp_path / "c.yaml", CONTRIBUTOR + f"{key}: x\n"))

    def test_unknown_key_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(rk.ConfigError, match="'stat_file'"):
            rk.load_config(_write(tmp_path / "c.yaml", CONTRIBUTOR + "stat_file: x\n"))

    @pytest.mark.parametrize("policy", ["label-gated", "autonomous-on-green"])
    def test_only_never_self_merge(self, tmp_path: Path, policy: str) -> None:
        text = CONTRIBUTOR.replace("never-self-merge", policy)
        with pytest.raises(rk.ConfigError, match="delivery.policy"):
            rk.load_config(_write(tmp_path / "c.yaml", text))

    @pytest.mark.parametrize(("old", "new", "key"), [
        ("upstream: example-org/bridge", "upstream: bridge", r"repos\[0\]\.upstream"),
        ("upstream: example-org/bridge", "upstream: 'a/b; rm -rf x'", r"repos\[0\]\.upstream"),
        ("owners: [Owner One, Owner Two]", "owners: []", r"repos\[0\]\.owners"),
        ("owners: [Owner One, Owner Two]", 'owners: ["a\\nb"]', r"repos\[0\]\.owners"),
        ("owners: [Owner One, Owner Two], ", "", r"repos\[0\]\.owners"),
        ("name: bridge,", "name: '--web',", r"repos\[0\]\.name"),
        ("note: the bridge service", 'note: "x\\n| forged |"', r"repos\[0\]\.note"),
        ("dev: Sample Dev", 'dev: "x\\nallowed-tools: Bash(*)"', "'dev'"),
        ("project: bridge", "project: 'a b'", "'project'"),
        ("note: the bridge service", "note: x, 1: y", r"repos\[0\]\.1"),
    ])
    def test_bad_values_rejected(self, tmp_path: Path, old: str, new: str, key: str) -> None:
        text = CONTRIBUTOR.replace(old, new)
        assert text != CONTRIBUTOR
        with pytest.raises(rk.ConfigError, match=key):
            rk.load_config(_write(tmp_path / "c.yaml", text))

    @pytest.mark.parametrize("path", ["../x.md", "/abs/x.md", "-x.md", "a b.md"])
    def test_bad_state_file_rejected(self, tmp_path: Path, path: str) -> None:
        text = CONTRIBUTOR + f"state_file: '{path}'\n"
        with pytest.raises(rk.ConfigError, match="state_file"):
            rk.load_config(_write(tmp_path / "c.yaml", text))

    def test_bad_agent_id_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(rk.ConfigError, match="agent_id"):
            rk.load_config(_write(tmp_path / "c.yaml", CONTRIBUTOR + "agent_id: 'A B'\n"))


def test_contributor_template_reads_only_contributor_keys(tmp_path: Path) -> None:
    import re
    loaded = rk.load_config(_write(tmp_path / "c.yaml", CONTRIBUTOR + "agent_id: a-b\n"))
    tpl = (_KIT / "templates" / "contributor" / "SKILL.md.template").read_text(encoding="utf-8")
    refs = set(re.findall(r"\{\{(?:#IF|#EACH)?\s*([A-Za-z_]\w*)", tpl)) - {"item"}
    assert refs <= set(loaded), refs - set(loaded)


def test_pi_mailbox_section_sets_session_before_launch(tmp_path: Path) -> None:
    text = CONTRIBUTOR.replace("harness: claude-code", "harness: pi") + "agent_id: bridge-contrib\n"
    out, paths = _render(tmp_path, text)
    body = paths[0].read_text(encoding="utf-8")
    assert "AGENT_MAILBOX_SESSION=pi-bridge-contrib pi" in body
    assert "session_bound" in body


def test_claude_code_mailbox_section_has_no_pi_step(tmp_path: Path) -> None:
    out, paths = _render(tmp_path, CONTRIBUTOR + "agent_id: bridge-contrib\n")
    assert "AGENT_MAILBOX_SESSION" not in paths[0].read_text(encoding="utf-8")


def test_switching_to_contributor_warns_about_leftover_team_skills(tmp_path: Path, capsys) -> None:
    cfg = _write(tmp_path / "rep-kit.config.yaml", CONTRIBUTOR)
    out = tmp_path / "out"
    (out / "bridge-representative").mkdir(parents=True)
    (out / "bridge-representative" / "SKILL.md").write_text("old\n", encoding="utf-8")
    assert rk.main(["--config", str(cfg), "--out", str(out)]) == 0
    err = capsys.readouterr().err
    assert "bridge-representative" in err and "profile" in err

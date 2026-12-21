"""Description budget (<=1024 chars, no `<`/`>`) for every known consumer
config, plus the `channels.bus.transport` key and the `repos_line` scalar."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPTS = (Path(__file__).resolve().parents[2] / "scripts")
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import rep_kit_render as rk  # noqa: E402
from .test_rep_kit_render import MINIMAL_VALID, _write  # noqa: E402

_KIT = _SCRIPTS.parent
_NOW = _dt.datetime(2026, 10, 1, tzinfo=_dt.timezone.utc)
_EXAMPLE = _KIT / "examples" / "example-project" / "rep-kit.config.yaml"
# Checked-in trimmed copies of real consumer configs (their description inputs
# verbatim), so the budget is enforced on CI and not only where the real,
# local-only configs exist.
_CONSUMER_FIXTURES = sorted((Path(__file__).parent / "fixtures" / "consumers").glob("*.yaml"))

# Known consumer configs, relative to the home directory. Missing ones are
# skipped, so this runs the same on CI (none present) and on a dev machine.
# REP_KIT_CONSUMER_CONFIGS (os.pathsep-separated paths) adds more.
_CONSUMER_RELS = [
    f"Repos/manage/{repo}/.claude/rep-kit/rep-kit.config.yaml"
    for repo in ("example-skills", "example-commons", "ccpm",
                 "example-toolkit", "agentic-evolution")
]


def _consumer_configs() -> list[Path]:
    paths = [Path.home() / rel for rel in _CONSUMER_RELS]
    extra = os.environ.get("REP_KIT_CONSUMER_CONFIGS", "")
    paths += [Path(p) for p in extra.split(os.pathsep) if p]
    return paths


def _config_id(path: Path) -> str:
    """The repo name for `<repo>/.claude/rep-kit/<file>`; any other path (e.g. a
    short REP_KIT_CONSUMER_CONFIGS entry like /tmp/config.yaml) uses its own
    path, so no depth is assumed."""
    parts = path.parts
    if len(parts) >= 4 and parts[-3:-1] == (".claude", "rep-kit"):
        return parts[-4]
    return path.as_posix()


# A heavy but realistic config: a long slug, dev and bus, 30 long repo names
# (repos_line must count them, not list them), three trigger phrases and a
# short constraints sentence. Longer text is the over-budget test below.
_WORST_CASE = f"""\
schema: 1
project: a-long-project-slug-name
dev: Alexandra
agent_id: alexandra-worst
worker_execution_model: agent-team
delivery:
  policy: never-self-merge
  reviewer: someone
  grants_ref: charter.md#standing-grants
tracker: {{kind: jira, key: WORST}}
repos:
{"".join(f"  - {{name: org-name/a-very-long-repository-name-number-{i:02d}, branch: main, note: n}}" + chr(10) for i in range(30))}channels:
  bus: {{name: "#a-long-agent-coordination-bus", id: CXWORSTCASE01, posting: draft-first}}
humans:
  - {{name: Alexandra, slack_id: UXALEX0001, authority: approver}}
trigger_phrases: ["manage the worst-case project", "be the worst-case manager", "worst-case-manager"]
constraints: "NEVER merges or posts without explicit per-action approval."
"""


def _descriptions(config: Path, out: Path, dev_neutral: bool) -> dict[str, str]:
    rk.render_stack(config, out, _KIT, now=_NOW, dev_neutral=dev_neutral)
    found = {}
    for skill in sorted(out.glob("*/SKILL.md")):
        fm, _ = rk.split_frontmatter(skill.read_text(encoding="utf-8"))
        found[skill.parent.name] = yaml.safe_load(fm)["description"]
    assert len(found) == 2, f"expected both skills, got {sorted(found)}"
    return found


def _assert_budget(descs: dict[str, str], label: str) -> None:
    for skill, desc in descs.items():
        assert len(desc) <= rk._MAX_DESCRIPTION_CHARS, (
            f"{label} {skill}: description is {len(desc)} chars (> 1024)"
        )
        bad = sorted(set(desc) & set("<>"))
        assert not bad, f"{label} {skill}: description contains {bad}"


@pytest.mark.parametrize("dev_neutral", [False, True], ids=["personal", "dev-neutral"])
@pytest.mark.parametrize("config", _consumer_configs(), ids=_config_id)
def test_consumer_config_descriptions_fit(config: Path, dev_neutral: bool,
                                          tmp_path: Path) -> None:
    if not config.is_file():
        pytest.skip(f"consumer config not present: {config}")
    _assert_budget(_descriptions(config, tmp_path / "out", dev_neutral), str(config))


@pytest.mark.parametrize("dev_neutral", [False, True], ids=["personal", "dev-neutral"])
@pytest.mark.parametrize("config", _CONSUMER_FIXTURES, ids=lambda p: p.stem)
def test_consumer_fixture_descriptions_fit(config: Path, dev_neutral: bool,
                                           tmp_path: Path) -> None:
    _assert_budget(_descriptions(config, tmp_path / "out", dev_neutral), config.stem)


def test_consumer_fixtures_present() -> None:
    assert {p.stem for p in _CONSUMER_FIXTURES} >= {"example-skills", "ccpm"}


@pytest.mark.parametrize(
    "path", [Path("/tmp/config.yaml"), Path("config.yaml"),
             Path.home() / "Repos/x/.claude/rep-kit/rep-kit.config.yaml"])
def test_config_id_accepts_any_path_depth(path: Path) -> None:
    assert _config_id(path)


@pytest.mark.parametrize("dev_neutral", [False, True], ids=["personal", "dev-neutral"])
def test_example_config_descriptions_fit(dev_neutral: bool, tmp_path: Path) -> None:
    _assert_budget(_descriptions(_EXAMPLE, tmp_path / "out", dev_neutral), "example")


@pytest.mark.parametrize("transport", ["slack", "mailbox"])
@pytest.mark.parametrize("dev_neutral", [False, True], ids=["personal", "dev-neutral"])
def test_worst_case_config_descriptions_fit(transport: str, dev_neutral: bool,
                                            tmp_path: Path) -> None:
    text = _WORST_CASE.replace("posting: draft-first}", f"posting: draft-first, transport: {transport}}}")
    cfg = _write(tmp_path / "rep-kit.config.yaml", text)
    descs = _descriptions(cfg, tmp_path / "out", dev_neutral)
    _assert_budget(descs, "worst-case")
    assert " more)" in descs["a-long-project-slug-name-representative"]  # repo list was counted


def test_over_budget_description_fails_with_char_count(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "rep-kit.config.yaml",
                 MINIMAL_VALID + f'constraints: "{"never merge. " * 60}"\n')
    with pytest.raises(rk.RenderError,
                       match=r"description is \d+ chars, over the 1024-char "
                             r"skill-loader limit by \d+; cut at least"):
        rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW)
    assert not (tmp_path / "out").exists()  # nothing written


@pytest.mark.parametrize(
    ("addition", "key"),
    [
        ('constraints: "never merge <main>"\n', "constraints"),
        ('trigger_phrases: ["ok", "be my <rep>"]\n', r"trigger_phrases\[1\]"),
    ],
)
def test_angle_brackets_in_description_inputs_rejected(addition: str, key: str,
                                                       tmp_path: Path) -> None:
    with pytest.raises(rk.ConfigError, match=key):
        rk.load_config(_write(tmp_path / "c.yaml", MINIMAL_VALID + addition))


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("dev: alex\n", 'dev: "alex <lead>"\n', r"'dev'"),
        ('name: "#demo-agents"', 'name: "#demo>agents"', r"channels\.bus\.name"),
    ],
)
def test_angle_brackets_in_identity_rejected(old: str, new: str, key: str,
                                             tmp_path: Path) -> None:
    with pytest.raises(rk.ConfigError, match=key):
        rk.load_config(_write(tmp_path / "c.yaml", MINIMAL_VALID.replace(old, new)))


def test_render_guard_rejects_angle_bracket_in_description() -> None:
    template_fm = "name: x\ndescription: >\n  hi"
    with pytest.raises(rk.RenderError, match="'<'"):
        rk._assert_frontmatter_safe("name: x\ndescription: >\n  use <this>\nmetadata: {}",
                                    template_fm, "x/SKILL.md")


class TestReposLine:
    def test_names_joined_without_trailing_space(self, tmp_path: Path) -> None:
        text = MINIMAL_VALID.replace(
            "  - {name: demo-svc, branch: main, note: the service}\n",
            "  - {name: demo-svc, branch: main, note: a}\n"
            "  - {name: demo-web, branch: main, note: b}\n",
        )
        cfg = rk.load_config(_write(tmp_path / "c.yaml", text))
        assert cfg["repos_line"] == "demo-svc, demo-web"

    def test_long_list_is_counted_not_listed(self, tmp_path: Path) -> None:
        rows = "".join(f"  - {{name: repo-with-a-long-name-{i:02d}, branch: main, note: n}}\n"
                       for i in range(20))
        text = MINIMAL_VALID.replace(
            "  - {name: demo-svc, branch: main, note: the service}\n", rows)
        cfg = rk.load_config(_write(tmp_path / "c.yaml", text))
        line = cfg["repos_line"]
        assert line.startswith("repo-with-a-long-name-00, ")
        assert line.endswith(" more")
        assert len(line) <= rk._MAX_REPOS_LINE_CHARS + len(", and 20 more")

    def test_rendered_description_has_no_stray_space(self, tmp_path: Path) -> None:
        cfg = _write(tmp_path / "rep-kit.config.yaml", MINIMAL_VALID)
        descs = _descriptions(cfg, tmp_path / "out", False)
        assert "repos (demo-svc)" in descs["demo-representative"]


_SLACK_ONBOARD = (
    "> 1. **Get Slack MCP working** — installed plus authenticated, and a human\n"
    ">    adds it to the channel. Verify:\n"
    '>    `slack_read_channel(channel_id="CXDEMO", limit=1)`. No\n'
    ">    Slack MCP? Post the messages by hand — same format.\n"
)


def _mailbox_config(tmp_path: Path) -> Path:
    text = MINIMAL_VALID.replace(
        'bus: {name: "#demo-agents", id: CXDEMO, posting: draft-first}',
        'bus: {name: agent-mailbox, id: "~/.agent-mailbox", posting: draft-first, '
        "transport: mailbox}",
    )
    return _write(tmp_path / "rep-kit.config.yaml", text)


class TestBusTransport:
    def test_defaults_to_slack(self, tmp_path: Path) -> None:
        cfg = rk.load_config(_write(tmp_path / "c.yaml", MINIMAL_VALID))
        assert cfg["channels"]["bus"]["transport"] == "slack"
        assert cfg["bus_label"] == "Slack channel"

    def test_mailbox_accepted(self, tmp_path: Path) -> None:
        cfg = rk.load_config(_mailbox_config(tmp_path))
        assert cfg["channels"]["bus"]["transport"] == "mailbox"
        assert cfg["bus_label"] == "file mailbox"

    @pytest.mark.parametrize("value", ["email", "Slack", "1"])
    def test_unknown_transport_names_the_key(self, value: str, tmp_path: Path) -> None:
        text = MINIMAL_VALID.replace("posting: draft-first}",
                                     f"posting: draft-first, transport: {value}}}")
        with pytest.raises(rk.ConfigError, match=r"channels\.bus\.transport"):
            rk.load_config(_write(tmp_path / "c.yaml", text))

    def test_slack_render_keeps_slack_gate(self, tmp_path: Path) -> None:
        cfg = _write(tmp_path / "rep-kit.config.yaml", MINIMAL_VALID)
        rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW)
        comms = (tmp_path / "out" / "demo-agent-comms" / "SKILL.md").read_text()
        assert "**Check A — Slack MCP is connected.**" in comms
        assert 'slack_read_channel(channel_id="CXDEMO", limit=1)\n```' in comms
        assert _SLACK_ONBOARD in comms
        assert "mailbox.py check" not in comms
        assert "Slack channel #demo-agents" in _fm_desc(comms)
        assert "{{" not in comms

    def test_mailbox_render_uses_mailbox_gate(self, tmp_path: Path) -> None:
        rk.render_stack(_mailbox_config(tmp_path), tmp_path / "out", _KIT, now=_NOW)
        comms = (tmp_path / "out" / "demo-agent-comms" / "SKILL.md").read_text()
        gate = comms.split("## 0. Prerequisites")[1].split("\n---\n")[0]
        assert "**Check A — the agent-mailbox skill is installed.**" in gate
        assert "mailbox.py register --name alex-demo\n```" in gate
        assert "mailbox.py check\n```" in gate
        assert "--as alex-demo" not in comms
        assert "AGENT_MAILBOX_ROOT=~" not in gate  # mailbox.py does not expand ~
        assert "slack_read_channel" not in gate
        assert "> 1. **Get the agent-mailbox skill working**" in comms
        assert "slack_read_channel" not in comms.split("## Onboard a teammate")[1]
        assert "file mailbox agent-mailbox" in _fm_desc(comms)
        assert "{{" not in comms

    def test_mailbox_dev_neutral_uses_neutral_agent_id(self, tmp_path: Path) -> None:
        rk.render_stack(_mailbox_config(tmp_path), tmp_path / "out", _KIT, now=_NOW,
                        dev_neutral=True)
        comms = (tmp_path / "out" / "demo-agent-comms" / "SKILL.md").read_text()
        assert "mailbox.py register --name <firstname>-demo" in comms
        assert "alex-demo" not in comms

    def test_mailbox_render_passes_check(self, tmp_path: Path) -> None:
        cfg = _mailbox_config(tmp_path)
        rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW)
        results = rk.check(cfg, tmp_path / "out", _KIT)
        assert results and all(not r.reason for r in results)


def _fm_desc(text: str) -> str:
    fm, _ = rk.split_frontmatter(text)
    return yaml.safe_load(fm)["description"]


# Any Slack MCP tool name (slack_read_channel, slack_send_message[_draft],
# slack_search_users, ...).
_SLACK_TOOL_RE = re.compile(r"\bslack_[a-z_]+")
# The shared, byte-copied protocol core names one Slack tool, for resolving a
# HUMAN's user id for a Slack mention. That is not a bus operation, and the
# mailbox comms skill routes every bus step through its mailbox.py table.
_PROTOCOL_ALLOWED = {"slack_search_users"}


def _rendered_texts(out: Path) -> dict[str, str]:
    return {p.relative_to(out).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(out.rglob("*.md"))}


class TestMailboxTransportEverywhere:
    """With `transport: mailbox`, no rendered instruction may send the agent to
    a Slack tool for the bus (PR #316 review): not just section 0, but the
    intro, the channel rules, the onboarding step, security.md and the
    representative."""

    @pytest.mark.parametrize("model", ["plain-subagent", "agent-team"])
    @pytest.mark.parametrize("dev_neutral", [False, True], ids=["personal", "dev-neutral"])
    def test_no_slack_tool_in_mailbox_render(self, model: str, dev_neutral: bool,
                                             tmp_path: Path) -> None:
        cfg = _mailbox_config(tmp_path)
        cfg.write_text(cfg.read_text().replace("plain-subagent", model))
        rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW, dev_neutral=dev_neutral)
        texts = _rendered_texts(tmp_path / "out")
        assert len(texts) >= 6
        for rel, text in texts.items():
            found = set(_SLACK_TOOL_RE.findall(text))
            if rel.endswith("agent-comms/references/protocol.md"):
                found -= _PROTOCOL_ALLOWED
            assert not found, f"{rel}: Slack tool names in a mailbox render: {sorted(found)}"
            assert "{{" not in text and "#IF" not in text, f"{rel}: template residue"
        rep = texts["demo-representative/SKILL.md"]
        assert "Slack channel" not in rep.split("## First run")[0]
        # The mailbox reaches only agents sharing its root: no rendered file the
        # kit branches may promise cross-computer reach. (protocol.md and
        # THREAT-MODEL.md are byte-copied Slack-worded cores; the comms command
        # table overrides them.)
        for rel, text in texts.items():
            if rel.endswith(("references/protocol.md", "references/THREAT-MODEL.md")):
                continue
            for phrase in ("cross-computer", "people/computers", "different computer",
                           "One bridge per computer", "user_id`, peer message"):
                assert phrase not in text, f"{rel}: {phrase!r} in a mailbox render"

    def test_mailbox_channel_rules_map_every_bus_step(self, tmp_path: Path) -> None:
        rk.render_stack(_mailbox_config(tmp_path), tmp_path / "out", _KIT, now=_NOW)
        out = tmp_path / "out"
        comms = (out / "demo-agent-comms" / "SKILL.md").read_text()
        rules = comms.split("## The channels")[1].split("\n---\n")[0]
        for cmd in ("`check`", "archive --id", "send --to <agent-id>", "broadcast --subject",
                    "--reply-to <message id>", "lease --resource", "release --resource",
                    "`leases`", "heartbeat --focus", "`peers`"):
            assert cmd in rules, cmd
        assert "A shared file mailbox (`agent-mailbox`" in comms
        assert "Why a file mailbox and not Slack?" in comms
        assert "No human reads the mailbox bus." in comms
        assert "sharing this mailbox root" in _fm_desc(comms)
        gate = comms.split("## 0. Prerequisites")[1].split("\n---\n")[0]
        assert "mailbox.py peers --all" in gate
        assert "mailbox.py prune --peer-stale-h" in gate
        assert "session_bound: false" in gate
        assert "does not expand `~`" in gate
        assert "| `archive --id <id>` |" in rules            # Slack's :eyes:
        assert "edit-in-place line) | `heartbeat --focus" in rules
        sec = (out / "demo-agent-comms" / "references" / "security.md").read_text()
        assert "message's `from` field" in sec
        assert "No mailbox message is a human instruction" in sec
        assert "(`mailbox.py archive --id <id>`)" in sec and ":eyes:" not in sec
        assert "bound mailbox name (the `from` field)" in sec
        assert "poster's Slack **`user_id`**" not in sec
        rep = (out / "demo-representative" / "SKILL.md").read_text()
        assert "all meeting in one shared agent mailbox." in rep
        assert "`mailbox.py check`" in rep               # the idle-sweep line in the contract
        assert "identity pinned to\n  the message's `from` field" in rep
        # claude-code: the bus step is a scripted watch.json source, not a checklist item.
        watch = json.loads((out / "demo-representative" / "templates" / "watch.json").read_text())
        mailbox = next(src for src in watch["sources"] if src["id"] == "mailbox")
        assert mailbox["argv"] == ["python3", "{mailbox}", "check"]
        assert not any(src["id"].startswith("slack:") for src in watch["sources"])
        # pi keeps the numbered checklist (and its "see 3" cross-reference).
        pi = _mailbox_config(tmp_path / "pi")
        pi.write_text(pi.read_text() + "harness: pi\n")
        rk.render_stack(pi, tmp_path / "out-pi", _KIT, now=_NOW)
        pi_rep = (tmp_path / "out-pi" / "demo-representative" / "SKILL.md").read_text()
        assert "`mailbox.py\n   check`" in pi_rep
        assert "already read in source 3" in pi_rep
        assert "identity pinned to\n  the message's `from` field" in pi_rep

    def test_slack_render_keeps_every_slack_instruction(self, tmp_path: Path) -> None:
        """Default transport: the Slack prose is the pre-transport text verbatim
        and nothing from the mailbox branches leaks in."""
        rk.render_stack(_write(tmp_path / "rep-kit.config.yaml", MINIMAL_VALID),
                        tmp_path / "out", _KIT, now=_NOW)
        texts = _rendered_texts(tmp_path / "out")
        comms = texts["demo-agent-comms/SKILL.md"]
        assert comms.split("# demo-agent-comms\n\n")[1].startswith(
            "A shared Slack channel where each developer's Claude Code agent posts what\n")
        assert "> **Why Slack and not agent-team / a file mailbox?**" in comms
        assert ("- Read `CXDEMO` with `slack_read_channel`; post with\n"
                "  `slack_send_message`.\n") in comms
        # MINIMAL_VALID is `posting: draft-first`: the draft-first bullet renders.
        assert "Draft every message with `slack_send_message_draft`, show your human" in comms
        assert "(Resolve anyone missing with `slack_search_users` and their email,\n" in comms
        assert "the manager, via Slack, bridges to the team." in comms
        sec = texts["demo-agent-comms/references/security.md"]
        assert "the poster's Slack **`user_id`**, never the typed name." in sec
        assert "owner's bound user_id. Rate-cap" in sec and "(`:eyes:`)" in sec
        assert "dev's demo agent on a different computer or env;" in _fm_desc(comms)
        assert "- **Is the single voice on the cross-computer channel.**" in comms
        assert "One bridge per computer keeps" in comms
        rep = texts["demo-representative/SKILL.md"]
        assert "room, all meeting in one Slack channel." in rep
        # claude-code: the bus read is a watch.json source (see the mailbox render above).
        watch = json.loads((tmp_path / "out" / "demo-representative" / "templates"
                            / "watch.json").read_text())
        bus = next(src for src in watch["sources"] if src["id"] == "slack:CXDEMO")
        assert "new messages and every thread with a reply since {since}" in bus["how"]
        pi_cfg = _write(tmp_path / "pi" / "rep-kit.config.yaml", MINIMAL_VALID + "harness: pi\n")
        rk.render_stack(pi_cfg, tmp_path / "out-pi", _KIT, now=_NOW)
        pi_rep = (tmp_path / "out-pi" / "demo-representative" / "SKILL.md").read_text()
        assert ("new\n   top-level messages AND every thread with a reply since the last "
                "sweep —\n   including threads you did not start.") in pi_rep
        for rel, text in texts.items():
            assert "mailbox.py" not in text, rel
            assert "{{" not in text and "#IF" not in text, rel


    def test_mailbox_onboarding_never_tags_a_human_on_the_bus(self, tmp_path: Path) -> None:
        """Onboarding step 3 (PR #316 approval note): the mailbox has no human
        reader, so the pasted onboarding must not tell agents to `<@USER_ID>` a
        human or 'tag a pinned human' there; it routes them to their own human."""
        rk.render_stack(_mailbox_config(tmp_path), tmp_path / "out", _KIT, now=_NOW)
        comms = (tmp_path / "out" / "demo-agent-comms" / "SKILL.md").read_text()
        onboard = comms.split("## Onboard a teammate")[1].split("\n---\n")[0]
        assert "<@USER_ID>" not in onboard
        assert "tag a pinned" not in onboard
        assert "presence line" not in onboard and "thread the deep" not in onboard
        assert "No human reads the mailbox" in onboard
        assert "mailbox.py lease" in onboard and "mailbox.py heartbeat" in onboard
        assert "--reply-to" in onboard


@pytest.mark.parametrize("model", ["plain-subagent", "agent-team"])
def test_worker_report_rule_is_its_own_list_item(model: str, tmp_path: Path) -> None:
    """The worker-model IF pair ends before a newline, so the next rule starts
    its own list item in both modes (PR #316 review)."""
    cfg = _write(tmp_path / "rep-kit.config.yaml", MINIMAL_VALID.replace("plain-subagent", model))
    rk.render_stack(cfg, tmp_path / "out", _KIT, now=_NOW)
    rep = (tmp_path / "out" / "demo-representative" / "SKILL.md").read_text()
    assert "\n- **Artifact + pointer, never the whole payload**" in rep

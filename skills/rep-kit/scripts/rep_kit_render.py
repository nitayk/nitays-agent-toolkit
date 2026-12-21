#!/usr/bin/env python3
"""Render and drift-check a project's representative-agent stack.

Renders the <project>-representative + <project>-agent-comms skill pair from the
kit's templates plus one per-project YAML config, stamping every file with
content hashes so drift is machine-detectable in both directions. Modeled on the
in-repo ADR-007 precedent (agentic-evolution code-graph
generate_code_graph_architect_skill.py): render at generation time, stamp, and
--check by re-render-and-compare. Stdlib-only except PyYAML (already a repo
dev-dependency; see requirements-dev.txt).
"""
from __future__ import annotations

import copy
import datetime as _dt
import difflib
import hashlib
import json
import os
import posixpath
import re
import secrets
import sys
import unicodedata
import zipfile
from pathlib import Path
from typing import Final

try:
    import yaml
except ModuleNotFoundError as exc:  # pragma: no cover - environment guard
    raise SystemExit(
        "rep_kit_render.py needs PyYAML (a stock python3 does not ship it). Either run it\n"
        "through uv, which needs no install:\n"
        "    uv run --no-project --with pyyaml python3 rep_kit_render.py ...\n"
        "or install PyYAML for this python3 (Debian/Ubuntu: sudo apt install python3-yaml;\n"
        '    inside a venv or with a non-Homebrew python3: python3 -m pip install "pyyaml>=6.0").'
    ) from exc


class ConfigError(Exception):
    """Invalid or incomplete rep-kit config. Message names the offending key."""


class RenderError(Exception):
    """A rendered file failed a post-render safety check. Nothing was written."""


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses YAML aliases (`*name`). A rep-kit config never
    needs them, and refusing them rules out alias-expansion bombs
    ("billion laughs") that would otherwise hang the render."""

    def compose_node(self, parent, index):  # type: ignore[override]
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise ConfigError(
                f"YAML aliases (*{event.anchor}) are not allowed in a rep-kit config "
                f"(line {event.start_mark.line + 1})"
            )
        return super().compose_node(parent, index)


class _DuplicateKeyError(yaml.YAMLError):
    pass


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects a mapping with the same key twice. Plain
    PyYAML keeps the last one, which would let a duplicate `description`
    slip past the frontmatter key-set check."""

    def construct_mapping(self, node, deep=False):  # type: ignore[override]
        seen: set = set()
        for key_node, _value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise _DuplicateKeyError(
                    f"duplicate key {key!r} (line {key_node.start_mark.line + 1})"
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_POLICY_VALUES: Final = ("never-self-merge", "label-gated", "autonomous-on-green")
_WORKER_MODELS: Final = ("plain-subagent", "agent-team")
_HARNESS_VALUES: Final = ("claude-code", "pi", "claude-desktop")
# The noun the rendered prose uses for "an agent on this harness". Lives here
# rather than in a template {{#IF}} because several of its sites are inside an
# existing conditional body, where nesting an IF silently mis-renders.
_HARNESS_AGENT_LABELS: Final = {
    "claude-code": "Claude Code agent",
    "pi": "pi agent",
    "claude-desktop": "Claude Desktop agent",
}
# `worker_mode` folds harness into the worker model so the representative's
# delegation prose can branch on ONE key with sibling conditionals. pi has no
# built-in Agent tool, so its only legal mode (plain-subagent) renders as
# `pi-delegation`; claude-code keeps the configured value unchanged.
_PI_WORKER_MODE: Final = "pi-delegation"
_PROJECT_SLUG_RE: Final = re.compile(r"^[A-Za-z0-9_-]+$")
# `agent_id` renders UNQUOTED into shell lines the comms skill tells an agent
# to run (`AGENT_MAILBOX_SESSION=pi-{{ agent_id }} pi`, `mailbox.py register
# --name {{ agent_id }}`), so it is a lowercase slug: no whitespace, quotes or
# shell metacharacters. Every shipped example and consumer fixture fits.
_AGENT_ID_RE: Final = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# `team_room.path` renders UNQUOTED into the hook's settings command
# (`--room {{ team_room.path }}`) and the board command, so it is a plain path:
# no whitespace, quotes or shell metacharacters, no leading `-` (it would read
# as an option), and no `..` segment.
_TEAM_ROOM_PATH_RE: Final = re.compile(r"^[A-Za-z0-9._/~][A-Za-z0-9._/~-]*$")

# The design spec's (§4) documented defaults — single source of truth for
# every key that has one. Deliberately excludes the two required-no-default
# policy keys (delivery.policy, worker_execution_model) and every
# required-by-nature key (project, dev, agent_id, tracker, repos,
# channels.bus, humans, delivery.grants_ref) — those have no safe default and
# must keep hard-failing via _require below.
_DEFAULTS: Final = {
    "harness": "claude-code",
    "standing_grants": [],
    "team_room": {"path": "docs/team-room", "exclude": "git-info-exclude"},
    "watch": {
        "bands": {"tight": "1-5m", "normal": "10-30m", "quiet": "1-4h", "dead": "4h"},
        "eod_stop": "19:00 IDT",
        "max_firings_per_day": 300,
        # The work calendar manager_ctl.py reads (claude-code): outside it the watch stops (no wake-up).
        "calendar": {"tz": "local", "days": "mon-fri", "hours": "09:00-18:00"},
        # Extra sweep sources, e.g. mail or a calendar for a non-repo lane.
        "sources": [],
    },
    "wip_cap": 3,
    "ask_staleness_cycles": 2,
    "board": {"render_script": "assets/render_board.py"},
    "role_toolkits": {},
    "role_model_tiers": {},
    "project_sections": [],
    "trigger_phrases": [],
    "constraints": "",
    "governing_copy_note": "",
    "github_owner": "",
    # Where a rep refreshes team-room/model-routing.md from (a path or glob).
    "model_routing_source": ("~/.claude/skills/rep-kit/templates/representative/team-room/model-routing.md"),
    "claude_cmd": "claude",   # the command that starts a session
    "sweep": {"review_cap_per_day": 3},
    # Manager routines (claude-code, team profile): morning, anchor, end of shift. Missing keys
    # take manager_ctl.py's ROUTINE_DEFAULTS; see references/config-schema.md § routines.
    "routines": {},
}

# pi keeps the pre-manager-loop watch bands: its renders stay byte-identical
# (the event-first adaptive bands are a claude-code mechanic; pi has no clock
# to arm). Filled in before _DEFAULTS, so an explicit config value still wins.
_PI_WATCH_BANDS: Final = {"tight": "1m", "normal": "3-5m", "quiet": "10m", "dead": "30m"}

# Top-level keys with no default that load_config requires (`_require`, or
# the `humans` approver check): the parents of every dotted required key.
_REQUIRED_TOP_LEVEL_KEYS: Final = (
    "project", "dev", "agent_id", "tracker", "repos", "channels",
    "worker_execution_model", "delivery", "humans",
)
# Keys references/config-schema.md documents as accepted schema surface that
# no render path reads yet. They are valid config, so they must not warn.
_ACCEPTED_UNREAD_TOP_LEVEL_KEYS: Final = (
    "schema", "skill_edit_target", "confidentiality_note",
)
# Every top-level key a config may set. Anything else draws one stderr
# warning per key (`_unknown_key_warnings`); rendering continues. The
# loader-derived scalars (`worker_mode`, `bus_harness`, `repos_line`, ...)
# are NOT in this set: load_config overwrites them, so setting one in a
# config has no effect and is worth a warning.
_KNOWN_TOP_LEVEL_KEYS: Final = frozenset(
    _REQUIRED_TOP_LEVEL_KEYS + tuple(_DEFAULTS) + _ACCEPTED_UNREAD_TOP_LEVEL_KEYS
    + ("profile",)
)

# `profile: contributor` renders ONE short {project}-contributor skill for a
# dev who only contributes PRs to another team's repos: no team room, bus,
# tracker or sweeps. Its config takes only these keys; any other key is an
# error (a team-only key is named as such), unlike the team profile, which
# only warns on unknown keys.
_PROFILES: Final = ("team", "contributor", "solo")
_CONTRIBUTOR_KEYS: Final = frozenset({
    "schema", "profile", "project", "dev", "harness", "delivery", "repos",
    "state_file", "agent_id",
})
_CONTRIBUTOR_ROW_FIELDS: Final = frozenset({"name", "branch", "upstream", "owners", "note"})
_CONTRIBUTOR_DEFAULTS: Final = {
    "harness": "claude-code",
    "delivery": {"policy": "never-self-merge"},
    "state_file": ".contributor-state.md",
}
# `profile: solo` renders ONE short {project}-manager skill for a single dev
# who is also the approver (personal projects): the bus is the agent mailbox,
# no Slack ids, no team room or worker roster; tracker and repos are optional.
# Strict like contributor: a key outside _SOLO_KEYS is an error.
_SOLO_KEYS: Final = frozenset({
    "schema", "profile", "project", "dev", "agent_id", "charter", "harness",
    "repos", "tracker", "state_file", "contact", "fleet_to", "standing_grants",
    "watch", "claude_cmd",
})
_GRANT_FIELDS: Final = frozenset({"dev", "agent_id", "scope", "granted"})
_SOLO_ROW_FIELDS: Final = frozenset({"name", "branch", "upstream", "note"})
_SOLO_TRACKER_KINDS: Final = ("jira", "github-projects")
_SOLO_DEFAULTS: Final = {"harness": "claude-code", "contact": "terminal", "claude_cmd": "claude",
                         "watch": {"bands": {"tight": "5m", "normal": "30m", "quiet": "1h",
                                             "dead": "1h"},
                                   "calendar": {"tz": "local", "days": "mon-fri",
                                                "hours": "09:00-18:00"},
                                   "sources": []}}
_UPSTREAM_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
# Relative to the repo's main checkout: no leading `/`, `~` or `-`, no `..`.
_STATE_FILE_RE: Final = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._/-]*")

_GITHUB_OWNER_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
# Each segment starts alphanumeric: rejects `--web`, `.`, `..` as repo names.
_REPO_NAME_RE: Final = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?"
)
_CHANNEL_ID_RE: Final = re.compile(r"[CGD][A-Z0-9]{8,}")
_USER_ID_RE: Final = re.compile(r"[UW][A-Z0-9]{8,}")
_NAME_BANNED_CHARS: Final = "`<>[]"
_MAX_REVIEW_CAP: Final = 50
_MAX_FIRINGS: Final = 500

# The legacy "Which copy governs" paragraph, verbatim (including line breaks)
# from the pre-v1.2 template so a config WITHOUT `governing_copy_note` renders
# byte-identically to what v1.1 produced. `{dev}` is filled by the loader.
_GOVERNING_COPY_DEFAULT: Final = (
    "This is the generic onboarding TEMPLATE, rendered by rep-kit from\n"
    "`rep-kit.config.yaml` plus any `project_sections` snippets. If {dev}\n"
    "already runs a live, personalized copy, THAT copy plus their charter's grants\n"
    "table govern their agent — re-rendering never overrides local project-specific\n"
    "edits outside the generated surface."
)

# What replaces the project_sections splice in a dev-neutral render (#236
# item 5): the lane-specific obligations must be ABSENT from the team
# template and live only in each dev's personal render.
_DEV_NEUTRAL_SECTIONS_NOTE: Final = (
    "*(Project- and dev-specific obligation sections are omitted from this\n"
    "dev-neutral team template. Each dev's PERSONAL render — generated from\n"
    "their own `rep-kit.config.yaml` with `project_sections` — carries them,\n"
    "and that personal copy governs their agent.)*"
)

# Skill loaders cap a frontmatter `description` at 1024 characters and some
# choke on angle brackets in it, so the render guard enforces both.
_MAX_DESCRIPTION_CHARS: Final = 1024
_DESCRIPTION_BANNED_CHARS: Final = "<>"
# Repo names joined into the representative description stop at this many
# characters; the rest are counted ("and N more"), so a long repo list can't
# push the description past the cap.
_MAX_REPOS_LINE_CHARS: Final = 120

# How the agent bus is reached (`channels.bus.transport`). The templates branch
# on it with `{{#IF channels.bus.transport == slack|mailbox}}` everywhere the
# bus is read, posted or claimed; only the description's noun is a derived
# scalar (`bus_label`). The Slack branches are the pre-transport prose
# verbatim, so a Slack consumer renders unchanged.
_BUS_TRANSPORTS: Final = ("slack", "mailbox")
_BUS_LABEL: Final = {"slack": "Slack channel", "mailbox": "file mailbox"}
# `channels.bus.posting`; the comms template branches on the derived
# `bus_posting` (`<transport>-<posting>`) because its posting-scope bullets sit
# inside a transport's IF body, where a nested IF is not allowed.
_BUS_POSTING_MODES: Final = ("live", "draft-first")


def _deep_merge_defaults(cfg: dict, defaults: dict) -> None:
    """Fill `defaults` into `cfg` wherever a key is absent. Mutates `cfg` in
    place; never overrides a value the config already set. Recurses into
    nested mappings so a config that sets `watch.bands.tight` still gets
    `watch.bands.normal` etc. filled in from the default."""
    for key, default_value in defaults.items():
        if key not in cfg or cfg[key] is None:
            cfg[key] = copy.deepcopy(default_value)
        elif isinstance(default_value, dict) and isinstance(cfg[key], dict):
            _deep_merge_defaults(cfg[key], default_value)


def _apply_defaults(cfg: dict) -> None:
    """Apply _DEFAULTS, plus the one default that's conditional on a
    required-by-nature key already being present: channels.bus.posting only
    fills in when channels.bus itself exists — channels.bus stays REQUIRED,
    this never creates it. The watch-band defaults depend on `harness`
    (`_PI_WATCH_BANDS` for pi)."""
    if cfg.get("harness") == "pi":
        _deep_merge_defaults(cfg, {"watch": {"bands": _PI_WATCH_BANDS}})
    _deep_merge_defaults(cfg, _DEFAULTS)
    channels = cfg.get("channels")
    if isinstance(channels, dict):
        bus = channels.get("bus")
        if isinstance(bus, dict) and ("posting" not in bus or bus["posting"] is None):
            bus["posting"] = "draft-first"
        if channels.get("human") is None:
            channels["human"] = []


def _require(cfg: dict, dotted: str) -> object:
    node: object = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node or node[part] in (None, ""):
            raise ConfigError(f"required key '{dotted}' is missing or empty")
        node = node[part]
    return node


# Config values that land INLINE in a rendered YAML frontmatter or a markdown
# table row, where a line break changes structure: in a frontmatter it can end
# the `description: >` block and start a new top-level key (e.g.
# `allowed-tools`), in a table row it can forge another row. Each must be one
# line with no control characters (AGENT-7). Derived from the placeholders the
# two SKILL.md templates' frontmatters actually use; the test suite fails if a
# frontmatter placeholder is added without extending this.
_INLINE_SCALAR_KEYS: Final = ("project", "dev", "channels.bus.name", "channels.bus.id")
# Loader-derived frontmatter scalars -> the config key they are built from.
_DERIVED_SCALAR_SOURCES: Final = {
    "trigger_phrases_line": "trigger_phrases",
    "constraints_line": "constraints",
    "repos_line": "repos",
    "bus_label": "channels.bus.transport",
}
# Lists the templates iterate with {{#EACH}}; their row fields render into
# the representative's frontmatter (repos[].name) and into table rows.
_ROW_LISTS: Final = ("repos", "humans", "standing_grants", "channels.human")
# Identity values (who someone is, which channel): these also may not carry
# invisible format characters (Unicode Cf: bidi overrides, zero-width chars),
# which could make one name display as another.
_IDENTITY_KEYS: Final = ("dev", "agent_id", "channels.bus.name", "channels.bus.id")
_IDENTITY_ROW_FIELDS: Final = ("name", "slack_id", "dev", "agent_id")


def _frontmatter_source_key(placeholder: str) -> str | None:
    """The config key whose load-time check covers a frontmatter placeholder,
    or None if no check covers it."""
    if placeholder in _INLINE_SCALAR_KEYS:
        return placeholder
    if placeholder in _DERIVED_SCALAR_SOURCES:
        return _DERIVED_SCALAR_SOURCES[placeholder]
    if placeholder.startswith("item."):
        return "|".join(_ROW_LISTS)
    return None


def _check_single_line(key: str, value: object, *, strict_str: bool = False,
                       identity: bool = False) -> None:
    """Reject line breaks and control characters in a value that renders
    inline. Covers Unicode line/paragraph separators too, which YAML treats
    as line breaks. A list or mapping is always rejected (it would render as
    a Python repr); with strict_str any non-string is. With identity, also
    reject invisible format characters (Unicode Cf)."""
    if isinstance(value, (list, dict)) or (strict_str and not isinstance(value, str)):
        raise ConfigError(f"'{key}' must be a string, got {type(value).__name__}")
    if not isinstance(value, str):
        return
    banned = ("Cc", "Zl", "Zp", "Cf") if identity else ("Cc", "Zl", "Zp")
    for ch in value:
        if unicodedata.category(ch) in banned:
            what = "control or invisible format" if identity else "control"
            raise ConfigError(
                f"'{key}' must be a single line with no {what} characters "
                f"(found {ch!r} in {value!r})"
            )


def _dotted_get(cfg: dict, dotted: str) -> object:
    node: object = cfg
    for part in dotted.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def _reject_nul(node: object, key: str) -> None:
    """No config value, anywhere, may contain NUL: the renderer uses it to
    delimit its internal loop-slot tokens."""
    if isinstance(node, str):
        if "\x00" in node:
            raise ConfigError(f"'{key}' must not contain a NUL character")
    elif isinstance(node, dict):
        for k, v in node.items():
            _reject_nul(v, f"{key}.{k}" if key else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _reject_nul(v, f"{key}[{i}]")


def _validate_inline_scalars(cfg: dict) -> None:
    for dotted in dict.fromkeys(_INLINE_SCALAR_KEYS + _IDENTITY_KEYS):
        _check_single_line(dotted, _dotted_get(cfg, dotted), strict_str=True,
                           identity=dotted in _IDENTITY_KEYS)
    for list_key in _ROW_LISTS:
        rows = _dotted_get(cfg, list_key)
        if not isinstance(rows, list):
            continue
        for i, row in enumerate(rows):
            if isinstance(row, dict):
                for field, value in row.items():
                    _check_single_line(f"{list_key}[{i}].{field}", value,
                                       identity=field in _IDENTITY_ROW_FIELDS)


def _first_name(text: object) -> str:
    """First whitespace-separated token of `text` ('' when blank)."""
    tokens = str(text).split()
    return tokens[0] if tokens else ""


def _is_dev(human: dict, dev: str) -> bool:
    """Name heuristic for the dev's roster row: the row's name equals the
    dev's name or starts with it as its first token (casefolded)."""
    name = str(human.get("name", "")).strip().casefold()
    dev = dev.strip().casefold()
    return name == dev or _first_name(name) == dev


def _flagged_dev(human: dict) -> bool:
    """Explicit dev marker: `is_dev: true`, or the legacy `authority: dev`."""
    return human.get("is_dev") is True or human.get("authority") == "dev"


def _derive_dm_humans(cfg: dict) -> list:
    """The roster minus the dev — nobody DMs themself. An explicitly flagged
    row (`is_dev: true`, or legacy `authority: dev`) wins; only when no row is
    flagged does the name heuristic apply."""
    rows = [h for h in cfg.get("humans") or [] if isinstance(h, dict)]
    if any(_flagged_dev(h) for h in rows):
        return [h for h in rows if not _flagged_dev(h)]
    return [h for h in rows if not _is_dev(h, str(cfg["dev"]))]


def _check_id_and_name(key: str, row: dict, id_field: str, id_re: re.Pattern) -> None:
    ident = row.get(id_field)
    if not isinstance(ident, str) or not id_re.fullmatch(ident):
        raise ConfigError(
            f"'{key}.{id_field}' must match {id_re.pattern!r}, got {ident!r}"
        )
    name = row.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"'{key}.name' is required and must be a non-empty string")
    if any(ch in name for ch in _NAME_BANNED_CHARS):
        raise ConfigError(
            f"'{key}.name' must not contain any of {_NAME_BANNED_CHARS!r}, got {name!r}"
        )


def _bounded_int(key: str, value: object, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"'{key}' must be an integer {low}..{high}, got {value!r}")


def _validate_sweep_config(cfg: dict) -> None:
    """Validate the optional sweep-source keys (github_owner, sweep,
    watch.max_firings_per_day, channels.human) plus the id/name formats of the
    rows the sweep renders. All have defaults, so an older config still loads."""
    owner = cfg["github_owner"]
    if not isinstance(owner, str) or (owner and not _GITHUB_OWNER_RE.fullmatch(owner)):
        raise ConfigError(
            f"'github_owner' must be empty or match {_GITHUB_OWNER_RE.pattern!r}, "
            f"got {owner!r}"
        )
    if not isinstance(cfg["sweep"], dict):
        raise ConfigError("'sweep' must be a mapping")
    _bounded_int("sweep.review_cap_per_day", cfg["sweep"].get("review_cap_per_day"),
                 0, _MAX_REVIEW_CAP)
    if not isinstance(cfg["watch"], dict):
        raise ConfigError("'watch' must be a mapping")
    _bounded_int("watch.max_firings_per_day", cfg["watch"].get("max_firings_per_day"),
                 1, _MAX_FIRINGS)
    for i, row in enumerate(cfg["repos"]):
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not _REPO_NAME_RE.fullmatch(name):
            raise ConfigError(
                f"'repos[{i}].name' must match {_REPO_NAME_RE.pattern!r}, got {name!r}"
            )
        upstream = row.get("upstream")
        if upstream is not None and not (isinstance(upstream, str)
                                         and _UPSTREAM_RE.fullmatch(upstream)):
            raise ConfigError(f"'repos[{i}].upstream' must be OWNER/REPO matching "
                              f"{_UPSTREAM_RE.pattern!r}, got {upstream!r}")
    human = cfg["channels"].get("human") if isinstance(cfg["channels"], dict) else None
    if human is not None:
        if not isinstance(human, list):
            raise ConfigError("'channels.human' must be a list of {name, id} mappings")
        for i, row in enumerate(human):
            if not isinstance(row, dict):
                raise ConfigError(
                    f"'channels.human[{i}]' must be a mapping with name and id"
                )
            _check_id_and_name(f"channels.human[{i}]", row, "id", _CHANNEL_ID_RE)
    flagged = 0
    for i, row in enumerate(cfg.get("humans") or []):
        if isinstance(row, dict):
            _check_id_and_name(f"humans[{i}]", row, "slack_id", _USER_ID_RE)
            if "is_dev" in row and not isinstance(row["is_dev"], bool):
                raise ConfigError(f"'humans[{i}].is_dev' must be true or false")
            flagged += _flagged_dev(row)
    if flagged > 1:
        raise ConfigError(
            "at most one humans row may be the dev (is_dev: true or authority: dev)"
        )


# Characters a path may not hold to sit inside a double-quoted shell word that itself sits in
# a JSON string: no quote, backslash, `$`, backtick or control character.
_HOOK_PATH_BAD_RE: Final = re.compile(r'["\\$`\x00-\x1f\x7f]')
# Runs when the hook's script is missing: refuse (exit 2) only the manager's own session
# (title == agent id, or its id is in <room>/manager.session); every other session sharing
# the settings file, and every subagent call, exits 0 with no output.
_HOOK_GUARD: Final = (
    'import json,os,re,stat,sys\n'
    'p,a,r,s=sys.argv[1:5]\n'
    'd=json.load(sys.stdin)\n'
    'k=""\n'
    'try:\n'
    ' q=os.path.join(p,os.path.expanduser(r))\n'
    ' o=os.path.realpath(p).rstrip(os.sep)\n'
    ' c=os.path.realpath(q)\n'
    ' if os.path.isabs(os.path.expanduser(r)) or c==o or c.startswith(o+os.sep):\n'
    '  g=getattr(os,"O_NOFOLLOW",0)\n'
    '  w=os.open(q,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|g)\n'
    '  f=os.open("manager.session",os.O_RDONLY|g|getattr(os,"O_NONBLOCK",0),dir_fd=w)\n'
    '  k=os.read(f,257)if stat.S_ISREG(os.fstat(f).st_mode)else b""\n'
    '  k=""if len(k)>256 else k.decode("ascii","replace").strip()\n'
    '  k=k if re.match(r"^[A-Za-z0-9-]{1,128}$",k)else""\n'
    'except Exception:\n'
    ' k=""\n'
    'm="agent_id" not in d and (d.get("session_title")==a or k!="" and k==d.get("session_id"))\n'
    'm and (sys.stderr.write("rep-kit: "+s+" is missing, so this manager session is refused: '
    're-render the rep stack or fix the hook path in .claude/settings.local.json\\n"),sys.exit(2))'
)


def _derive_hook_paths(cfg: dict, skill: str) -> None:
    """Loader-side defaults for the hook snippet; render_stack binds them to the install dir
    (_bind_hook_commands). --room renders as configured: manager_hook.py and manager_ctl.py
    anchor a relative room to their own project dir, and manager_hook.py refuses one that
    resolves outside it, which an absolute path would bypass."""
    cfg["hook_skill_name"] = f"{cfg['project']}-{skill}"
    cfg["hook_skill_dir"] = f"$CLAUDE_PROJECT_DIR/.claude/skills/{cfg['hook_skill_name']}"
    cfg["hook_project_dir"] = "$CLAUDE_PROJECT_DIR"
    cfg["hook_project_flag"] = ""
    cfg["hook_room"] = cfg["room_path"]  # unquoted, so the shell expands `~`
    _bind_hook_commands(cfg)


def _install_project(install_dir: Path) -> Path | None:
    """`<project>` for an install dir `<project>/.claude/skills` (never `~/.claude/skills`).

    Takes the UNRESOLVED spelling: a `.claude/skills` symlinked to a shared dir resolves to
    `/shared/skills`, which names no project, yet the project is still the one the settings
    file lives in. Only the project dir itself is resolved (one spelling for render, check, fleet)."""
    install_dir = Path(os.path.abspath(install_dir))
    if install_dir.name != "skills" or install_dir.parent.name != ".claude":
        return None
    if install_dir.parent.resolve() == (Path.home() / ".claude").resolve():
        return None
    return install_dir.parent.parent.resolve()


def _bind_hook_commands(cfg: dict, install_dir: Path | None = None) -> None:
    """The SessionStart and PreToolUse hook commands, JSON-encoded for the settings snippet.

    With an install dir (a personal render), the script path is ABSOLUTE: a hook runs with the
    session's own $CLAUDE_PROJECT_DIR, and a settings file shared with another project (a parent
    dir's `.claude/settings.local.json`) made `$CLAUDE_PROJECT_DIR/.claude/skills/...` a missing
    file there, so python3 exited 2 and every Bash call in that session was blocked. The
    dev-neutral team template keeps the portable `$CLAUDE_PROJECT_DIR` form (no machine path).

    Each command runs its script when the file exists; when it does not, _HOOK_GUARD refuses
    the manager's own session (fail closed: the launch gate must not silently vanish) and stays
    silent for every other session."""
    if install_dir is not None:
        install_dir = Path(install_dir).expanduser()
        project = _install_project(install_dir)  # before resolve: a symlinked .claude/skills
        install_dir = install_dir.resolve()  # one spelling for render, check, fleet
        for shown in (install_dir, project):
            if shown and _HOOK_PATH_BAD_RE.search(str(shown)):
                raise RenderError(f"--out {str(shown)!r} holds a quote, backslash, '$', backtick or "
                                  "control character; the hook commands embed it: render to a plain path")
        cfg["hook_skill_dir"] = str(install_dir / cfg["hook_skill_name"])
        cfg["hook_project_dir"] = str(project) if project else "$CLAUDE_PROJECT_DIR"
        cfg["hook_project_flag"] = f' --project "{project}"' if project else ""

    def command(script: str, args: str) -> str:
        path = f'{cfg["hook_skill_dir"]}/assets/{script}'
        guard = (f"python3 -c '{_HOOK_GUARD}' \"{cfg['hook_project_dir']}\" {cfg['agent_id']} "
                 f"{cfg['hook_room']} {script}")
        return f'if [ -f "{path}" ]; then python3 "{path}" {args}; else {guard}; fi'

    room = cfg["hook_room"]
    cfg["hook_session_cmd"] = json.dumps(command(
        "manager_hook.py", f"--agent-id {cfg['agent_id']} --room {room}{cfg['hook_project_flag']}"), ensure_ascii=False)
    cfg["hook_pretool_cmd"] = json.dumps(command(
        "manager_ctl.py", f"pretool --room {room} --claude-cmd {cfg.get('claude_cmd', 'claude')}"
        f"{cfg['hook_project_flag']}"),
        ensure_ascii=False)


def _derive_sweep_values(cfg: dict) -> None:
    """Loader-derived values the representative's Sweep sources section
    interpolates: `sweep_repo_flags` and `sweep_dm_humans`. Repo names are
    already validated. The flag string carries its own leading space (empty
    when there are none) so the template writes `...{{ sweep_repo_flags }}`."""
    owner = cfg["github_owner"]
    # A row's `upstream` (OWNER/REPO) wins, so a lane spanning two owners is
    # still scoped; else an owner-qualified name, else github_owner/name.
    names = [row.get("upstream") or row["name"] for row in cfg["repos"]]
    # A partial filter would hide the bare-named repos, and an empty flag string
    # means "no GitHub repos" downstream (wait_sync prunes gh: rows on it), so a
    # table that mixes qualified and bare names with no owner is refused. All-bare
    # with no owner stays empty: that table has no resolvable GitHub repos.
    qualified = ["/" in n for n in names]
    if not owner and any(qualified) and not all(qualified):
        bare = [n for n in names if "/" not in n]
        raise ConfigError(
            "repos mixes owner-qualified names/upstreams with bare names "
            f"({', '.join(bare)}) and github_owner is unset: set github_owner or "
            "give every repo an `upstream: OWNER/REPO` so the GitHub scope is resolved"
        )
    if owner or all(qualified):
        cfg["sweep_repo_flags"] = "".join(
            f" --repo {n if '/' in n else f'{owner}/{n}'}" for n in names
        )
    else:
        cfg["sweep_repo_flags"] = ""
    cfg["sweep_dm_humans"] = _derive_dm_humans(cfg)


def _derive_repos_line(cfg: dict) -> None:
    """`repos_line`: the repo names joined by ", " for the representative's
    description, stopping before _MAX_REPOS_LINE_CHARS and counting the rest
    ("and N more"). The first name is always included."""
    names = [row["name"] for row in cfg["repos"]]
    shown: list[str] = []
    for name in names:
        if shown and len(", ".join(shown + [name])) > _MAX_REPOS_LINE_CHARS:
            break
        shown.append(name)
    line = ", ".join(shown)
    rest = len(names) - len(shown)
    cfg["repos_line"] = f"{line}, and {rest} more" if rest else line


def _validate_harness(cfg: dict) -> None:
    """The harness is an enumerated contract, not free text: an unrecognised
    value would otherwise render a complete, plausible, Claude-shaped kit and
    say nothing. Also rejects the one combination with no runtime behind it —
    pi has no built-in sub-agent tool, so agent-team dispatch cannot work
    there."""
    harness = cfg["harness"]
    if harness not in _HARNESS_VALUES:
        raise ConfigError(
            f"harness must be one of {_HARNESS_VALUES}, got {harness!r}"
        )
    if harness == "pi" and cfg.get("worker_execution_model") == "agent-team":
        raise ConfigError(
            "harness: 'pi' does not support worker_execution_model: "
            "'agent-team' — pi has no built-in sub-agent tool (see "
            "references/harness-pi.md). Use worker_execution_model: "
            "'plain-subagent' and delegate through run_workflow instead."
        )


def _validate_agent_id(cfg: dict) -> None:
    """`agent_id` must be a slug (see `_AGENT_ID_RE`). Runs after
    `_validate_inline_scalars`, so the value is already a single-line str."""
    agent_id = cfg["agent_id"]
    if not _AGENT_ID_RE.fullmatch(agent_id):
        raise ConfigError(
            f"'agent_id' must be a slug matching {_AGENT_ID_RE.pattern!r} "
            "(lowercase letters, digits and '-'; it renders unquoted into "
            f"shell commands), got {agent_id!r}"
        )


def _validate_team_room_path(cfg: dict) -> None:
    """`team_room` is a mapping; its `path` must match `_TEAM_ROOM_PATH_RE` with no `..` segment."""
    room = cfg.get("team_room")
    if room is None:
        room = {}
    if not isinstance(room, dict):
        raise ConfigError(f"'team_room' must be a mapping with a 'path' key, got {room!r}")
    path = room.get("path")
    if (not isinstance(path, str) or not _TEAM_ROOM_PATH_RE.fullmatch(path)
            or ".." in path.split("/")):
        raise ConfigError(
            f"'team_room.path' must match {_TEAM_ROOM_PATH_RE.pattern!r} with no "
            "'..' segment (it renders unquoted into shell commands), "
            f"got {path!r}"
        )


def _derive_harness_values(cfg: dict) -> None:
    """`agent_label` — the noun the rendered prose uses for an agent on this
    harness. Derived on the loader side so template sites that sit inside
    another axis's {{#IF}} body need no (forbidden) nested conditional.

    `worker_mode` — `agent-team` | `plain-subagent` | `pi-delegation`: the
    worker model with the harness folded in (pi + plain-subagent ->
    `pi-delegation`, since pi has no `Agent` tool to spawn subagents with).

    `policy_harness` — `<delivery.policy>-<harness>`: the same trick for the
    Manager contract's merge sentence (claude-code only, policy-specific).

    `bus_harness` — `<transport>-<harness>` (e.g. `mailbox-pi`): lets a
    harness-specific step inside a transport's section be a sibling
    conditional instead of an IF nested in the transport's IF body. Runs
    after `_validate_bus_transport`, which fills the transport default."""
    harness = cfg["harness"]
    cfg["agent_label"] = _HARNESS_AGENT_LABELS[harness]
    model = cfg["worker_execution_model"]
    cfg["worker_mode"] = (
        _PI_WORKER_MODE if harness == "pi" and model == "plain-subagent" else model
    )
    cfg["bus_harness"] = f"{cfg['channels']['bus']['transport']}-{harness}"
    cfg["policy_harness"] = f"{cfg['delivery']['policy']}-{harness}"
    # `comms_scope` — `desktop` drops the Claude Code-only parts of a shared
    # template (there is no `!=` in the template language).
    cfg["comms_scope"] = "desktop" if harness == "claude-desktop" else "full"
    # Approvers to ASK for a review: never the dev (no self-review asks).
    cfg["approvers"] = [h for h in _derive_dm_humans(cfg) if h.get("authority") == "approver"]
    cfg["approvers_any"] = "yes" if cfg["approvers"] else "no"


def _validate_bus_transport(cfg: dict) -> None:
    """`channels.bus.transport`: optional, `slack` (default) or `mailbox`."""
    bus = cfg["channels"]["bus"]
    if not isinstance(bus, dict):
        raise ConfigError("'channels.bus' must be a mapping with name and id")
    transport = bus.get("transport")
    if transport is None:
        transport = bus["transport"] = "slack"
    if transport not in _BUS_TRANSPORTS:
        raise ConfigError(
            f"'channels.bus.transport' must be one of {_BUS_TRANSPORTS}, got {transport!r}"
        )
    if cfg["harness"] == "claude-desktop" and transport != "slack":
        raise ConfigError(
            "harness: 'claude-desktop' needs channels.bus.transport: slack — Claude "
            "Desktop chat reaches the bus through its Slack connector and cannot run "
            f"mailbox.py, got {transport!r}"
        )
    if bus.get("posting") not in _BUS_POSTING_MODES:
        raise ConfigError(
            f"'channels.bus.posting' must be one of {_BUS_POSTING_MODES}, got {bus.get('posting')!r}"
        )


_CLAUDE_CMD_RE: Final = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _validate_claude_cmd(cfg: dict) -> None:
    """`claude_cmd` renders unquoted into launch lines the dev pastes into a shell."""
    cmd = cfg["claude_cmd"]
    if not isinstance(cmd, str) or not _CLAUDE_CMD_RE.fullmatch(cmd):
        raise ConfigError(f"'claude_cmd' must match {_CLAUDE_CMD_RE.pattern!r}, got {cmd!r}")


_ROUTING_SOURCE_RE: Final = re.compile(r"[A-Za-z0-9._/~*:@=+-]+")


def _validate_model_routing_source(cfg: dict) -> None:
    """`model_routing_source` renders inside backticks and into a path the rep copies from."""
    src = cfg["model_routing_source"]
    if not isinstance(src, str) or not _ROUTING_SOURCE_RE.fullmatch(src):
        raise ConfigError(
            f"'model_routing_source' must match {_ROUTING_SOURCE_RE.pattern!r} "
            f"(a path or glob, no spaces or quotes), got {src!r}")


_TZ_RE: Final = re.compile(r"local|[A-Za-z][A-Za-z0-9_+/-]{1,40}")
_DAY_RE: Final = r"(mon|tue|wed|thu|fri|sat|sun)"
_DAYS_RE: Final = re.compile(rf"{_DAY_RE}(-{_DAY_RE})?")
_HOURS_RE: Final = re.compile(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-4]):[0-5]\d")
_SOURCE_ID_RE: Final = re.compile(r"[a-z0-9][a-z0-9:._@-]{0,63}")
_COUNT_RE: Final = re.compile(r"json|lines|json:[a-z_]+(\+[a-z_]+)*")
_SOURCE_FIELDS: Final = frozenset({"id", "how", "argv", "count", "timeout", "event", "routines"})
_ROUTINE_NAMES: Final = ("morning", "anchor", "eod")
_ROUTINE_KEYS: Final = frozenset({"morning", "anchor", "eod", "nudge_after", "max_calls", "ignore_reviewers"})
_HHMM_RE: Final = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_BAND_RE: Final = re.compile(r"(?:\d+\s*-\s*)?(\d+)\s*([smh])")
# What manager_ctl.py falls back to when a band string does not parse.
_BAND_SECONDS: Final = {"tight": 300, "normal": 1800, "quiet": 3600, "dead": 3600}
_MAILBOX_GLOB: Final = "~/.claude/skills/agent-mailbox/scripts/mailbox.py"


def _validate_watch_plan(cfg: dict) -> None:
    """`watch.calendar` and `watch.sources`: what manager_ctl.py schedules and sweeps."""
    watch = cfg["watch"]
    if not isinstance(watch, dict):
        raise ConfigError("'watch' must be a mapping")
    cal = watch.get("calendar")
    if not isinstance(cal, dict) or set(cal) - {"tz", "days", "hours", "overnight"}:
        raise ConfigError("'watch.calendar' must be a mapping of tz, days, hours (overnight is deprecated and ignored)")
    # Deprecated (idle is idle: no wake-up outside the work calendar): still parsed so an old
    # config renders, then dropped from watch.json and ignored by manager_ctl.py.
    if not isinstance(cal.get("overnight", False), bool):
        raise ConfigError(f"'watch.calendar.overnight' must be true or false, got {cal['overnight']!r}")
    if not isinstance(cal.get("tz"), str) or not _TZ_RE.fullmatch(cal["tz"]):
        raise ConfigError(f"'watch.calendar.tz' must be 'local' or an IANA zone, got {cal.get('tz')!r}")
    if cal["tz"] != "local":
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(cal["tz"])
        except Exception:  # ZoneInfoNotFoundError, or a malformed key
            raise ConfigError(f"'watch.calendar.tz' {cal['tz']!r} is not a known IANA zone "
                              "(e.g. Asia/Jerusalem, Europe/London)") from None
    days = cal.get("days")
    ok_days = (isinstance(days, str) and _DAYS_RE.fullmatch(days.lower())) or (
        isinstance(days, list) and days and all(isinstance(d, str) and re.fullmatch(_DAY_RE, d.lower())
                                                 for d in days))
    if not ok_days:
        raise ConfigError(f"'watch.calendar.days' must be like 'mon-fri' or a list of days, got {days!r}")
    if not isinstance(cal.get("hours"), str) or not _HOURS_RE.fullmatch(cal["hours"]):
        raise ConfigError(f"'watch.calendar.hours' must be 'HH:MM-HH:MM', got {cal.get('hours')!r}")
    sources = watch.get("sources")
    if not isinstance(sources, list):
        raise ConfigError("'watch.sources' must be a list of {id, how} or {id, argv} mappings")
    for i, src in enumerate(sources):
        key = f"watch.sources[{i}]"
        if not isinstance(src, dict) or set(src) - _SOURCE_FIELDS or "id" not in src:
            raise ConfigError(f"'{key}' must be a mapping with id plus how or argv "
                              f"(fields: {sorted(_SOURCE_FIELDS)})")
        if not isinstance(src["id"], str) or not _SOURCE_ID_RE.fullmatch(src["id"]):
            raise ConfigError(f"'{key}.id' must match {_SOURCE_ID_RE.pattern!r}, got {src['id']!r}")
        if ("how" in src) == ("argv" in src):
            raise ConfigError(f"'{key}' needs exactly one of how (you read it) or argv (a command)")
        if "how" in src:
            _check_single_line(f"{key}.how", src["how"], strict_str=True)
        elif not (isinstance(src["argv"], list) and src["argv"]
                  and all(isinstance(a, str) and "\n" not in a for a in src["argv"])):
            raise ConfigError(f"'{key}.argv' must be a non-empty list of one-line strings")
        if not _COUNT_RE.fullmatch(str(src.get("count", "json"))):
            raise ConfigError(f"'{key}.count' must be json, json:<key>[+<key>] or lines")
        if not isinstance(src.get("event", True), bool):
            raise ConfigError(f"'{key}.event' must be true or false")
        if "timeout" in src:
            _bounded_int(f"{key}.timeout", src["timeout"], 5, 300)
        tags = src.get("routines", [])
        if not (isinstance(tags, list) and tags and all(t in _ROUTINE_NAMES for t in tags)) and "routines" in src:
            raise ConfigError(f"'{key}.routines' must be a non-empty subset of {list(_ROUTINE_NAMES)}, got {tags!r}")


def _validate_routines(cfg: dict) -> None:
    """`routines`: what manager_ctl.py's morning, anchor and end-of-shift routines read."""
    r = cfg.get("routines")
    if not isinstance(r, dict) or set(r) - _ROUTINE_KEYS:
        raise ConfigError(f"'routines' must be a mapping of {sorted(_ROUTINE_KEYS)}")
    m, a, e = r.get("morning", {}), r.get("anchor", {}), r.get("eod", {})
    if not isinstance(m, dict) or set(m) - {"prewarm", "prewarm_days"}:
        raise ConfigError("'routines.morning' must be a mapping of prewarm, prewarm_days")
    if not isinstance(m.get("prewarm", True), bool):
        raise ConfigError(f"'routines.morning.prewarm' must be true or false, got {m['prewarm']!r}")
    if "prewarm_days" in m and not (isinstance(m["prewarm_days"], str) and _DAYS_RE.fullmatch(m["prewarm_days"].lower())):
        raise ConfigError(f"'routines.morning.prewarm_days' must be like 'sun-thu', got {m['prewarm_days']!r}")
    if not isinstance(a, dict) or set(a) - {"idle_min", "midday", "max_per_day"}:
        raise ConfigError("'routines.anchor' must be a mapping of idle_min, midday, max_per_day")
    if "idle_min" in a:
        _bounded_int("routines.anchor.idle_min", a["idle_min"], 15, 600)
    if "max_per_day" in a:
        _bounded_int("routines.anchor.max_per_day", a["max_per_day"], 0, 10)
    if "midday" in a and not (isinstance(a["midday"], str) and _HHMM_RE.fullmatch(a["midday"])):
        raise ConfigError(f"'routines.anchor.midday' must be 'HH:MM', got {a['midday']!r}")
    if not isinstance(e, dict) or set(e) - {"stop_workers"} or e.get("stop_workers", "none") not in ("none", "stalled"):
        raise ConfigError("'routines.eod' must be {stop_workers: none | stalled}")
    if "nudge_after" in r and not re.fullmatch(r"\d+[hm]", str(r["nudge_after"])):
        raise ConfigError(f"'routines.nudge_after' must be like 4h or 90m, got {r['nudge_after']!r}")
    if "max_calls" in r:
        _bounded_int("routines.max_calls", r["max_calls"], 1, 200)
    ign = r.get("ignore_reviewers", [])
    if not (isinstance(ign, list) and all(isinstance(x, str) and re.fullmatch(r"[\w.\[\]-]+", x) for x in ign)):
        raise ConfigError("'routines.ignore_reviewers' must be a list of GitHub logins")


def _band_seconds(name: str, text: object) -> int:
    m = _BAND_RE.search(str(text))
    if not m:
        return _BAND_SECONDS[name]
    secs = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]
    return max(60, min(3600, secs))  # ScheduleWakeup clamps every delay to [60, 3600]


def _gh_source(sid: str, args: list, flags: str, event: bool = True) -> dict:
    return {"id": sid, "kind": "cmd", "event": event, "timeout": 60, "count": "json",
            "argv": ["gh", "search", "prs", *args, "--limit", "100",
                     "--json", "number,title,url,repository,updatedAt", *flags.split()]}


def _watch_json(cfg: dict) -> str:
    """The room's watch.json (seed): work calendar, bands in seconds and the source map,
    derived from the config. manager_ctl.py is stdlib-only, so it reads this, not the YAML."""
    team = cfg["profile"] == "team"
    flags = cfg["sweep_repo_flags"] if team else cfg["pr_repo_flags"]
    sources = []
    if team and flags:  # everyone's merges in the lane (12-08: Cody's #447-#450 never reached the board)
        sources.append(_gh_source("lane-merged", ["--merged-at", ">={since}"], flags))
    notes = []
    if (team or cfg["pr_mode"] == "on") and not flags.strip():
        # No repo scope (bare repo names and no github_owner): an `@me` search would count every
        # PR the dev touches anywhere (170 foreign events pinned a band at 60 s), so emit none.
        notes.append("no GitHub repos in the repo table: the gh @me PR sources are not rendered "
                     "(an unscoped search would count foreign PRs)")
    elif team or cfg["pr_mode"] == "on":
        sources += [
            _gh_source("prs-updated", ["--author", "@me", "--state", "open", "--updated", ">={since}"], flags),
            _gh_source("prs-merged", ["--author", "@me", "--merged-at", ">={since}"], flags),
            _gh_source("reviews-new", ["--review-requested", "@me", "--state", "open",
                                       "--updated", ">={since}"], flags),
            _gh_source("reviews-open", ["--review-requested", "@me", "--state", "open"], flags, event=False),
        ]
    # New letters plus state changes on letters we sent; never the whole inbox. Workers report
    # by mailbox when one is installed, so a Slack-bus manager reads it too (skipped, not
    # UNVERIFIED, where no mailbox is installed).
    mailbox_bus = not team or cfg["channels"]["bus"]["transport"] == "mailbox"
    sources.append({"id": "mailbox", "kind": "cmd", "event": True, "timeout": 30,
                    "count": "json:new_messages+sent_updates",
                    "argv": ["python3", "{mailbox}", "check"], **({} if mailbox_bus else {"optional": True})})
    if team:
        bus = cfg["channels"]["bus"]
        if bus["transport"] == "slack":
            sources.append({"id": f"slack:{bus['id']}", "kind": "agent", "event": True,
                            "how": f"read {bus['name']} ({bus['id']}): new messages and every thread "
                                   "with a reply since {since}"})
        for ch in cfg["channels"]["human"]:
            if any(s["id"] == f"slack:{ch['id']}" for s in sources):
                continue  # the bus channel or a repeat: read once (the base kit renders this config too)
            sources.append({"id": f"slack:{ch['id']}", "kind": "agent", "event": True,
                            "how": f"read {ch['name']} ({ch['id']}) and its threads since {{since}}; "
                                   "replies are drafts"})
        for h in cfg["sweep_dm_humans"]:
            sources.append({"id": f"dm:{h['slack_id']}", "kind": "agent", "event": True,
                            "how": f"read the DM with {h['name']} ({h['slack_id']}) since {{since}}; "
                                   "replies are drafts"})
        sources.append({"id": "answers-unread", "kind": "cmd", "event": False, "timeout": 30,
                        "count": "lines",
                        "argv": ["python3", "{skill}/assets/render_board.py", "--room", "{room}", "--unread"]})
    for src in cfg["watch"]["sources"]:
        row = {"id": src["id"], "kind": "agent" if "how" in src else "cmd",
               "event": src.get("event", True)}
        row.update({k: v for k, v in src.items() if k in ("how", "argv", "count", "timeout")
                    or (k == "routines" and team)})
        sources.append(row)
    seen = set()
    for src in sources:
        if src["id"] in seen:
            raise ConfigError(f"watch source id '{src['id']}' appears twice")
        seen.add(src["id"])
    data = {"agent_id": cfg["agent_id"], "calendar": {k: v for k, v in cfg["watch"]["calendar"].items() if k != "overnight"},
            "bands": {k: _band_seconds(k, cfg["watch"]["bands"].get(k)) for k in _BAND_SECONDS},
            "mailbox_glob": _MAILBOX_GLOB, "sources": sources}
    if notes:
        data["notes"] = notes
    if team:  # routines: team profile only (solo and pi keep the #443 loop)
        data["routines"] = {
            **copy.deepcopy(cfg["routines"]),
            # No repo flags (a repo table with no GitHub repos): an unscoped search would return
            # every open PR the dev has anywhere, so emit none and `wait sync` tracks nothing.
            "owned_prs_argv": (["gh", "search", "prs", "--author", "@me", "--state", "open", "--limit", "100",
                                "--json", "number,repository,url,title", *flags.split()] if flags.strip() else []),
            "duties": [f"lane: {cfg['project']} · repos: {cfg['repos_line']}",
                       f"standing grants: {len(cfg.get('standing_grants') or [])} (charter); "
                       f"delivery: {cfg['delivery']['policy']}"],
        }
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


_ROUTING_SEED: Final = "templates/representative/team-room/model-routing.md"


def _routing_summary(kit_root: Path) -> str:
    """`kind` model/effort for every row of the shipped routing seed, generated so the
    one-line copy SKILL.md carries can never drift from the table (the room's
    model-routing.md, refreshed from the seed table, is what the launch gate enforces)."""
    seed = kit_root / _ROUTING_SEED
    if not seed.is_file():
        return "see `model-routing.md`"
    rows = []
    for line in seed.read_text(encoding="utf-8").splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and len(cells) >= 3 and re.fullmatch(r"[a-z][a-z0-9-]*", cells[0]):
            rows.append(f"`{cells[0]}` {cells[1]}/{cells[2]}")
    return " · ".join(rows) or "see `model-routing.md`"


def _derive_bus_values(cfg: dict) -> None:
    """`bus_label`: the comms description's noun for the bus transport."""
    bus = cfg["channels"]["bus"]
    cfg["bus_label"] = _BUS_LABEL[bus["transport"]]
    cfg["bus_posting"] = f"{bus['transport']}-{bus['posting']}"


def _reject_description_chars(cfg: dict) -> None:
    """Values that render into a frontmatter description may not carry `<` or
    `>` (skill loaders choke on them). Names the offending key."""
    values = [(k, _dotted_get(cfg, k)) for k in _INLINE_SCALAR_KEYS]
    values += [(f"trigger_phrases[{i}]", p) for i, p in enumerate(cfg["trigger_phrases"])]
    values.append(("constraints", cfg["constraints"]))
    for key, value in values:
        if isinstance(value, str) and any(ch in value for ch in _DESCRIPTION_BANNED_CHARS):
            raise ConfigError(
                f"'{key}' renders into a skill description and must not contain "
                f"'<' or '>', got {value!r}"
            )


def _unknown_key_warnings(cfg: dict, path: Path) -> list[str]:
    """One warning line per top-level key outside _KNOWN_TOP_LEVEL_KEYS, in
    config order, each with the closest known key when one is near (a typo
    such as `harnes` would otherwise be silently ignored and the default
    rendered). Top level only: nested keys are not checked."""
    known = sorted(_KNOWN_TOP_LEVEL_KEYS)
    warnings: list[str] = []
    for key in cfg:
        if key in _KNOWN_TOP_LEVEL_KEYS:
            continue
        close = difflib.get_close_matches(str(key), known, n=1)
        hint = f"; did you mean '{close[0]}'?" if close else ""
        warnings.append(
            f"warning: unknown top-level config key '{key}' in {path} "
            f"is ignored{hint}"
        )
    return warnings


def _load_contributor(cfg: dict) -> dict:
    """Validate a `profile: contributor` config and derive what its one
    template reads. Strict: a key outside _CONTRIBUTOR_KEYS is an error."""
    for key in cfg:
        if key in _CONTRIBUTOR_KEYS:
            continue
        if key in _KNOWN_TOP_LEVEL_KEYS:
            raise ConfigError(
                f"'{key}' is a team-only key; remove it under profile: contributor "
                "(or use profile: team)"
            )
        close = difflib.get_close_matches(str(key), sorted(_CONTRIBUTOR_KEYS), n=1)
        hint = f"; did you mean '{close[0]}'?" if close else ""
        raise ConfigError(f"unknown config key '{key}' under profile: contributor{hint}")
    _deep_merge_defaults(cfg, _CONTRIBUTOR_DEFAULTS)
    for key in ("project", "dev", "repos"):
        _require(cfg, key)
    _check_single_line("project", cfg["project"], strict_str=True)
    if not _PROJECT_SLUG_RE.match(cfg["project"]):
        raise ConfigError(f"'project' must be a slug matching {_PROJECT_SLUG_RE.pattern!r}, "
                          f"got {cfg['project']!r}")
    _check_single_line("dev", cfg["dev"], strict_str=True, identity=True)
    if any(ch in cfg["dev"] for ch in _DESCRIPTION_BANNED_CHARS):
        raise ConfigError(f"'dev' renders into a skill description and must not contain "
                          f"'<' or '>', got {cfg['dev']!r}")
    _validate_harness(cfg)
    if cfg["harness"] == "claude-desktop":
        raise ConfigError("harness: 'claude-desktop' renders a team bus skill; "
                          "profile: contributor takes claude-code or pi")
    delivery = cfg["delivery"]
    if not isinstance(delivery, dict) or set(delivery) != {"policy"}:
        raise ConfigError("'delivery' takes only 'policy' under profile: contributor")
    if delivery["policy"] != "never-self-merge":
        raise ConfigError("delivery.policy must be 'never-self-merge' under profile: "
                          f"contributor (the repo owners merge), got {delivery['policy']!r}")
    if not isinstance(cfg["repos"], list) or not cfg["repos"]:
        raise ConfigError("'repos' must be a non-empty list of {name, upstream, owners} mappings")
    for i, row in enumerate(cfg["repos"]):
        key = f"repos[{i}]"
        if not isinstance(row, dict):
            raise ConfigError(f"'{key}' must be a mapping with name, upstream and owners")
        extra = sorted(set(row) - _CONTRIBUTOR_ROW_FIELDS, key=str)
        if extra:
            raise ConfigError(f"'{key}.{extra[0]}' is not a contributor repo field "
                              f"(allowed: {sorted(_CONTRIBUTOR_ROW_FIELDS)})")
        row.setdefault("branch", "main")
        if row.get("note") is None:
            row["note"] = ""
        for field in ("name", "branch", "upstream", "note"):
            _check_single_line(f"{key}.{field}", row.get(field), strict_str=True,
                               identity=field == "name")
        if not _REPO_NAME_RE.fullmatch(row["name"]):
            raise ConfigError(f"'{key}.name' must match {_REPO_NAME_RE.pattern!r}, "
                              f"got {row['name']!r}")
        if not _REPO_NAME_RE.fullmatch(row["branch"]):
            raise ConfigError(f"'{key}.branch' must match {_REPO_NAME_RE.pattern!r}, "
                              f"got {row['branch']!r}")
        if not _UPSTREAM_RE.fullmatch(row["upstream"]):
            raise ConfigError(f"'{key}.upstream' must be OWNER/REPO matching "
                              f"{_UPSTREAM_RE.pattern!r}, got {row['upstream']!r}")
        owners = row.get("owners")
        if not isinstance(owners, list) or not owners:
            raise ConfigError(f"'{key}.owners' must be a non-empty list of names or "
                              "GitHub logins (the people who review and merge)")
        for j, owner in enumerate(owners):
            _check_single_line(f"{key}.owners[{j}]", owner, strict_str=True, identity=True)
            if not owner.strip() or any(ch in owner for ch in _NAME_BANNED_CHARS + ","):
                raise ConfigError(f"'{key}.owners[{j}]' must be a non-empty name without "
                                  f"any of {_NAME_BANNED_CHARS + ','!r}, got {owner!r}")
        row["owners_line"] = ", ".join(o.strip() for o in owners)
    state = cfg["state_file"]
    if (not isinstance(state, str) or not _STATE_FILE_RE.fullmatch(state)
            or ".." in state.split("/")):
        raise ConfigError(f"'state_file' must be a path relative to the repo checkout "
                          f"matching {_STATE_FILE_RE.pattern!r} with no '..' segment, "
                          f"got {state!r}")
    agent_id = cfg.get("agent_id")
    if agent_id is not None:
        if not isinstance(agent_id, str) or not _AGENT_ID_RE.fullmatch(agent_id):
            raise ConfigError(f"'agent_id' must be a slug matching {_AGENT_ID_RE.pattern!r}, "
                              f"got {agent_id!r}")
    cfg["mailbox_mode"] = "on" if agent_id else "off"
    # pi sets no session id, so its mailbox needs one set before launch (the template's pi step).
    cfg["mailbox_pi"] = "on" if agent_id and cfg["harness"] == "pi" else "off"
    _derive_repos_line(cfg)
    return cfg


def _load_solo(cfg: dict) -> dict:
    """Validate a `profile: solo` config and derive what its one template
    reads. Strict: a key outside _SOLO_KEYS is an error."""
    for key in cfg:
        if key in _SOLO_KEYS:
            continue
        if key in _KNOWN_TOP_LEVEL_KEYS:
            raise ConfigError(f"'{key}' is a team-only key; remove it under profile: solo "
                              "(the dev is the only human and the approver; the bus is "
                              "the agent mailbox)")
        close = difflib.get_close_matches(str(key), sorted(_SOLO_KEYS), n=1)
        hint = f"; did you mean '{close[0]}'?" if close else ""
        raise ConfigError(f"unknown config key '{key}' under profile: solo{hint}")
    _deep_merge_defaults(cfg, _SOLO_DEFAULTS)
    for key in ("project", "dev", "agent_id", "charter"):
        _require(cfg, key)
    _check_single_line("project", cfg["project"], strict_str=True)
    if not _PROJECT_SLUG_RE.match(cfg["project"]):
        raise ConfigError(f"'project' must be a slug matching {_PROJECT_SLUG_RE.pattern!r}, "
                          f"got {cfg['project']!r}")
    for key in ("dev", "charter"):
        _check_single_line(key, cfg[key], strict_str=True, identity=key == "dev")
        if any(ch in cfg[key] for ch in _DESCRIPTION_BANNED_CHARS):
            raise ConfigError(f"'{key}' must not contain '<' or '>', got {cfg[key]!r}")
    _validate_harness(cfg)
    if cfg["harness"] == "claude-desktop":
        raise ConfigError("harness: 'claude-desktop' renders a team bus skill; "
                          "profile: solo takes claude-code or pi")
    if cfg.get("fleet_to") == "":
        cfg["fleet_to"] = None  # an empty fleet_to means unset
    for key in ("agent_id", "fleet_to"):
        value = cfg.get(key)
        if value is not None and (not isinstance(value, str)
                                  or not _AGENT_ID_RE.fullmatch(value)):
            raise ConfigError(f"'{key}' must be an agent slug matching "
                              f"{_AGENT_ID_RE.pattern!r}, got {value!r}")
    contact = cfg["contact"]
    target = contact[len("mailbox:"):] if isinstance(contact, str) else ""
    if contact != "terminal" and not (isinstance(contact, str) and contact.startswith(
            "mailbox:") and _AGENT_ID_RE.fullmatch(target)):
        raise ConfigError("'contact' must be 'terminal' or 'mailbox:<agent-slug>', "
                          f"got {contact!r}")
    cfg["contact_mode"] = "terminal" if contact == "terminal" else "mailbox"
    cfg["contact_agent"] = target
    for key, value in (("fleet_to", cfg.get("fleet_to")), ("contact", target)):
        if value == cfg["agent_id"]:
            raise ConfigError(f"'{key}' names this manager's own agent_id "
                              f"{value!r}; letters to itself go nowhere")
    cfg["fleet_mode"] = "on" if cfg.get("fleet_to") else "off"
    if not cfg.get("fleet_to"):
        cfg["fleet_to"] = ""

    tracker = cfg.get("tracker")
    if tracker is None or tracker == "none":
        cfg["tracker"], cfg["tracker_mode"] = {"kind": "", "key": ""}, "off"
    else:
        if not isinstance(tracker, dict) or set(tracker) != {"kind", "key"}:
            raise ConfigError("'tracker' must be 'none', absent, or {kind, key}")
        if tracker["kind"] not in _SOLO_TRACKER_KINDS:
            raise ConfigError(f"tracker.kind must be one of {_SOLO_TRACKER_KINDS}, "
                              f"got {tracker['kind']!r}")
        _check_single_line("tracker.key", tracker["key"], strict_str=True, identity=True)
        if not _REPO_NAME_RE.fullmatch(tracker["key"]):
            raise ConfigError(f"tracker.key must match {_REPO_NAME_RE.pattern!r}, "
                              f"got {tracker['key']!r}")
        cfg["tracker_mode"] = "on"

    repos = cfg.get("repos")
    if repos is None:
        repos = cfg["repos"] = []
    if not isinstance(repos, list):
        raise ConfigError("'repos' must be a list of {name, upstream, branch, note} mappings")
    for i, row in enumerate(repos):
        key = f"repos[{i}]"
        if not isinstance(row, dict):
            raise ConfigError(f"'{key}' must be a mapping with at least a name")
        extra = sorted(set(row) - _SOLO_ROW_FIELDS, key=str)
        if extra:
            raise ConfigError(f"'{key}.{extra[0]}' is not a solo repo field "
                              f"(allowed: {sorted(_SOLO_ROW_FIELDS)})")
        if row.get("branch") is None:
            row["branch"] = "main"
        for field in ("upstream", "note"):
            if row.get(field) is None:
                row[field] = ""
        for field in ("name", "branch", "upstream", "note"):
            _check_single_line(f"{key}.{field}", row.get(field), strict_str=True,
                               identity=field == "name")
        for field in ("name", "branch"):
            if not _REPO_NAME_RE.fullmatch(row[field]):
                raise ConfigError(f"'{key}.{field}' must match {_REPO_NAME_RE.pattern!r}, "
                                  f"got {row[field]!r}")
        if row["upstream"] and not _UPSTREAM_RE.fullmatch(row["upstream"]):
            raise ConfigError(f"'{key}.upstream' must be OWNER/REPO matching "
                              f"{_UPSTREAM_RE.pattern!r}, got {row['upstream']!r}")
        # A repo with no remote is local-only: no PRs, so the table says so.
        row["upstream_cell"] = row["upstream"] or "(local only)"
    cfg["repos_mode"] = "on" if repos else "off"
    # PR steps (gh refresh, ladder, idle search) only for repos with a remote.
    upstreams = [row["upstream"] for row in repos if row["upstream"]]
    cfg["pr_mode"] = "on" if upstreams else "off"
    cfg["pr_repo_flags"] = "".join(f" --repo {u}" for u in upstreams)

    state = cfg.setdefault("state_file", f"~/.claude/rep-kit/{cfg['project']}/STATE.md")
    if (not isinstance(state, str) or not _TEAM_ROOM_PATH_RE.fullmatch(state)
            or ".." in state.split("/") or state.startswith("/")
            or (state.startswith("~") and not state.startswith("~/"))):
        raise ConfigError(f"'state_file' must be a '~/' or relative path matching "
                          f"{_TEAM_ROOM_PATH_RE.pattern!r} with no '..' segment, got {state!r}")
    if "/" not in state and cfg["harness"] == "claude-code":  # the room is its folder: never the repo root
        raise ConfigError(f"'state_file' must sit in its own folder (e.g. '.claude/rep-kit/STATE.md'), "
                          f"got {state!r}")
    grants = cfg.get("standing_grants")
    if grants is None:
        grants = cfg["standing_grants"] = []
    if not isinstance(grants, list):
        raise ConfigError("'standing_grants' must be a list of "
                          "{dev, agent_id, scope, granted} mappings")
    for i, row in enumerate(grants):
        key = f"standing_grants[{i}]"
        if not isinstance(row, dict) or set(row) != _GRANT_FIELDS:
            got = sorted(row, key=str) if isinstance(row, dict) else type(row).__name__
            raise ConfigError(f"'{key}' must have exactly the fields "
                              f"{sorted(_GRANT_FIELDS)}, got {got}")
        if isinstance(row["granted"], (_dt.date, _dt.datetime)):
            row["granted"] = row["granted"].isoformat()  # YAML reads a bare date as a date
        for field in sorted(_GRANT_FIELDS):
            _check_single_line(f"{key}.{field}", row[field], strict_str=True,
                               identity=field in _IDENTITY_ROW_FIELDS)
            if not row[field].strip():
                raise ConfigError(f"'{key}.{field}' must not be empty")
    cfg["grants_mode"] = "on" if grants else "off"
    # A scalar, not an {{#IF}}: it sits inside the pr_mode block (no nesting).
    cfg["grant_merge_note"] = " unless a standing grant below covers it" if grants else ""
    # pi sets no session id, so its mailbox needs one set before launch.
    cfg["mailbox_pi"] = "on" if cfg["harness"] == "pi" else "off"
    _validate_claude_cmd(cfg)
    _validate_watch_plan(cfg)
    # The room manager_ctl.py works in: the state file's folder, which also holds the seeds.
    cfg["room_path"] = posixpath.dirname(cfg["state_file"]) or "."
    cfg["state_name"] = posixpath.basename(cfg["state_file"])
    cfg["model_routing_source"] = _DEFAULTS["model_routing_source"]
    _derive_hook_paths(cfg, "manager")
    return cfg


def load_config(path: Path, *, warn_unknown: bool = True) -> dict:
    """Parse + validate a rep-kit config. Raises ConfigError naming any gap.

    With warn_unknown (the default), prints one stderr warning per unknown
    top-level key; that never fails the load. Callers that load the same
    config again in one run pass False, so each key warns once."""
    raw = Path(path).read_text(encoding="utf-8")
    try:
        cfg = yaml.load(raw, Loader=_NoAliasLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigError(f"config in {path} is not a YAML mapping")

    profile = cfg["profile"] = cfg.get("profile") or "team"
    if profile not in _PROFILES:
        raise ConfigError(f"'profile' must be one of {_PROFILES}, got {profile!r}")
    if profile == "contributor":
        _reject_nul(cfg, "")
        return _load_contributor(cfg)
    if profile == "solo":
        _reject_nul(cfg, "")
        return _load_solo(cfg)

    if warn_unknown:
        for line in _unknown_key_warnings(cfg, path):
            print(line, file=sys.stderr)

    _reject_nul(cfg, "")

    # Fill documented defaults BEFORE validation, so a hard-fail below always
    # means a genuinely required key is missing — never a defaultable one.
    _apply_defaults(cfg)

    # Required-by-nature (identity/surfaces).
    for key in ("project", "dev", "agent_id", "tracker", "repos", "channels.bus"):
        _require(cfg, key)

    project = cfg["project"]
    if not isinstance(project, str) or not _PROJECT_SLUG_RE.match(project):
        raise ConfigError(
            f"'project' must be a slug matching {_PROJECT_SLUG_RE.pattern!r}, "
            f"got {project!r}"
        )

    # Consumer trigger phrases (#235 item 1): validated here, then flattened
    # into the derived scalar `trigger_phrases_line` the representative
    # template interpolates into its frontmatter description. Derived on the
    # loader side so the template needs no loop inside frontmatter.
    phrases = cfg.get("trigger_phrases") or []
    if not isinstance(phrases, list) or any(
        not isinstance(p, str) or not p.strip() for p in phrases
    ):
        raise ConfigError("trigger_phrases must be a list of non-empty strings")
    cfg["trigger_phrases"] = [p.strip() for p in phrases]
    for i, phrase in enumerate(cfg["trigger_phrases"]):
        _check_single_line(f"trigger_phrases[{i}]", phrase)
    cfg["trigger_phrases_line"] = (
        "Also triggers on: " + ", ".join(f'"{p}"' for p in cfg["trigger_phrases"]) + "."
        if cfg["trigger_phrases"] else ""
    )

    # Constraint clause (#240): a short hard-limits sentence rendered at the
    # END of the frontmatter description — the selection surface — after
    # trigger_phrases_line. Routing (`trigger_phrases`) and constraints are
    # deliberately separate slots: a constraint inside "Also triggers on:"
    # would assert a false routing claim.
    constraints = cfg.get("constraints") or ""
    if not isinstance(constraints, str):
        raise ConfigError("constraints must be a string (a short hard-limits clause)")
    if "\n" in constraints.strip():
        raise ConfigError("constraints must be a single-paragraph string (no newlines)")
    cfg["constraints"] = constraints.strip()
    _check_single_line("constraints", cfg["constraints"])
    cfg["constraints_line"] = cfg["constraints"]

    # Governing-copy block (#236 item 4): `governing_copy_note`, when set,
    # REPLACES the template's legacy "Which copy governs" paragraph — so an
    # installed governing copy can assert its own authority instead of
    # disowning it. Unset renders the legacy paragraph byte-identically.
    note = cfg.get("governing_copy_note") or ""
    if not isinstance(note, str):
        raise ConfigError("governing_copy_note must be a string")
    cfg["governing_copy_note"] = note.strip()
    cfg["governing_copy_block"] = (
        cfg["governing_copy_note"]
        or _GOVERNING_COPY_DEFAULT.format(dev=cfg["dev"])
    )

    # Required-no-default policy axes (the two the generator must never assume).
    model = _require(cfg, "worker_execution_model")
    if model not in _WORKER_MODELS:
        raise ConfigError(
            f"worker_execution_model must be one of {_WORKER_MODELS}, got {model!r}"
        )
    policy = _require(cfg, "delivery.policy")
    if policy not in _POLICY_VALUES:
        raise ConfigError(
            f"delivery.policy must be one of {_POLICY_VALUES}, got {policy!r}"
        )
    _require(cfg, "delivery.grants_ref")
    if policy == "never-self-merge":
        _require(cfg, "delivery.reviewer")
    if policy in ("label-gated", "autonomous-on-green"):
        _require(cfg, "delivery.detail_ref")

    humans = cfg.get("humans") or []
    if not any(isinstance(h, dict) and h.get("authority") == "approver" for h in humans):
        raise ConfigError("humans must include at least one row with authority: approver")

    _validate_harness(cfg)
    _validate_bus_transport(cfg)
    _validate_claude_cmd(cfg)
    _validate_model_routing_source(cfg)
    _validate_sweep_config(cfg)
    _validate_watch_plan(cfg)
    _validate_routines(cfg)
    _validate_inline_scalars(cfg)
    _validate_agent_id(cfg)
    _validate_team_room_path(cfg)
    _reject_description_chars(cfg)
    _derive_harness_values(cfg)
    _derive_sweep_values(cfg)
    _derive_repos_line(cfg)
    _derive_bus_values(cfg)
    cfg["routing_summary"] = _routing_summary(Path(__file__).resolve().parents[1])
    cfg["room_path"], cfg["state_name"] = cfg["team_room"]["path"], "STATE.md"
    _derive_hook_paths(cfg, "representative")
    return cfg


def neutralize_config(cfg: dict) -> dict:
    """Dev-neutral transform (#236 item 5): return a copy of a loaded config
    with every per-dev value replaced by a placeholder, so the SAME config
    renders the shared team template instead of a personalized copy.

    What changes, per the recorded decision on an earlier design decision:
    - `dev` -> "your dev" (reads naturally in every template position);
    - `agent_id` -> the identity PATTERN: the dev's first name is replaced
      with `<firstname>` (e.g. `alex-demo` -> `<firstname>-demo`); if the
      first name doesn't appear in agent_id, falls back to
      `<firstname>-<project>`;
    - `watch.eod_stop` (the per-dev clock) -> a fill-me placeholder;
    - `standing_grants` -> [] (grant rows are per-dev; the empty default
      renders the SUDO-floor line — the conservative direction);
    - `claude_cmd` -> "claude" (a dev's shell alias is per-dev);
    - `governing_copy_note` is IGNORED (the note is a personal-copy artifact;
      the team template keeps the legacy TEMPLATE paragraph, which is
      correct there);
    - project_sections are dropped by the caller (render_stack) — the
      lane-specific obligations must be ABSENT from the team template.

    Project-level values (trigger phrases, constraints, repos, humans roster,
    delivery policy/reviewer, channels) are team facts and stay as-is.
    """
    out = copy.deepcopy(cfg)
    first = _first_name(out["dev"])
    agent_id = str(out["agent_id"])
    if first and first.lower() in agent_id.lower():
        idx = agent_id.lower().index(first.lower())
        out["agent_id"] = agent_id[:idx] + "<firstname>" + agent_id[idx + len(first):]
    else:
        out["agent_id"] = f"<firstname>-{out['project']}"
    out["dev"] = "your dev"
    # `sweep_dm_humans` stays as derived from the real dev (dev excluded);
    # recomputing against "your dev" would re-add the real dev's name.
    out["watch"]["eod_stop"] = "<your EOD stop — set in your charter>"
    out["watch"]["calendar"] = copy.deepcopy(_DEFAULTS["watch"]["calendar"])  # per-dev clock
    out["standing_grants"] = []
    out["claude_cmd"] = "claude"  # a dev's alias (e.g. `c`) is personal
    out["governing_copy_note"] = ""
    out["governing_copy_block"] = _GOVERNING_COPY_DEFAULT.format(dev="your dev")
    return out


_IF_RE = re.compile(
    r"\{\{#IF\s+(?P<key>[\w.]+)\s*==\s*(?P<val>[^\}]+?)\s*\}\}"
    r"(?P<body>.*?)\{\{#ENDIF\}\}",
    re.DOTALL,
)
_EACH_RE = re.compile(
    r"\{\{#EACH\s+(?P<key>[\w.]+)\s*\}\}(?P<body>.*?)\{\{#ENDEACH\}\}",
    re.DOTALL,
)
_INCLUDE_RE = re.compile(r"\{\{>\s*project_sections\s*\}\}")
_SCALAR_RE = re.compile(r"\{\{\s*(?P<key>[\w.]+)\s*\}\}")


def _lookup(cfg: dict, dotted: str) -> object:
    node: object = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise ConfigError(f"template references unknown config key '{dotted}'")
        node = node[part]
    return node


_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")
def _restore_each_slots(text: str, nonce: str, each_out: list[str]) -> str:
    """Swap the loop-slot tokens of THIS render (keyed by its random nonce)
    back to the loop output. Text that merely looks like a token (e.g. in a
    verbatim project_sections file) never matches another render's nonce."""
    def repl(m: re.Match) -> str:
        idx = int(m.group(1))
        if idx >= len(each_out):
            raise ConfigError(f"internal: loop slot {idx} has no rendered output")
        return each_out[idx]
    return re.sub(rf"\x00REPKIT_EACH_{re.escape(nonce)}_(\d+)\x00", repl, text)


def _scalars(text: str, scope: dict, *, table_cell: bool = False) -> str:
    def repl(m: re.Match) -> str:
        value = str(_lookup(scope, m.group("key")))
        # In a markdown table row a bare '|' would start a new column.
        return _UNESCAPED_PIPE_RE.sub(r"\\|", value) if table_cell else value
    return _SCALAR_RE.sub(repl, text)


def render_template(text: str, config: dict) -> str:
    """Render the four rep-kit template constructs against config."""
    # 1. Conditionals (evaluated before loops/scalars so dropped branches
    #    never trigger missing-key errors for keys only used inside them).
    def if_repl(m: re.Match) -> str:
        actual = _lookup(config, m.group("key"))
        return m.group("body") if str(actual) == m.group("val") else ""
    text = _IF_RE.sub(if_repl, text)

    # 2. Loops — render the body once per row with an `item` scope. The
    #    output is parked behind a slot token and restored last, so a row
    #    value containing `{{ ... }}` is never re-read as template syntax by
    #    passes 3-4 (AGENT-8). A body that is a markdown table row gets its
    #    values' '|' escaped.
    each_out: list[str] = []
    nonce = secrets.token_hex(8)

    def each_repl(m: re.Match) -> str:
        rows = _lookup(config, m.group("key"))
        if not isinstance(rows, list):
            raise ConfigError(f"{m.group('key')} is not a list")
        body = m.group("body")
        table_row = body.lstrip().startswith("|")
        each_out.append("".join(
            _scalars(body, {**config, "item": row}, table_cell=table_row)
            for row in rows
        ))
        return f"\x00REPKIT_EACH_{nonce}_{len(each_out) - 1}\x00"
    text = _EACH_RE.sub(each_repl, text)

    # 3. Remaining scalars.
    text = _scalars(text, config)

    # 4. project_sections include — spliced in AFTER the scalars pass so its
    # content is genuinely verbatim (blank-line joined, in order): a snippet
    # containing literal `{{ ... }}` text is never re-substituted.
    joined = "\n\n".join(config.get("_project_section_texts") or [])
    text = _INCLUDE_RE.sub(lambda _m: joined, text)

    # 5. Restore the loop output parked in pass 2.
    return _restore_each_slots(text, nonce, each_out)


_VOLATILE_FM_PREFIX = "    generated_at:"


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("template missing YAML frontmatter ('---\\n...\\n---\\n')")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("template frontmatter is unterminated (missing '---')")
    return text[4:end], text[end + 5 :]


def _strip_existing_metadata(frontmatter: str) -> str:
    """Drop any prior top-level metadata: block so re-stamping is idempotent."""
    cleaned: list[str] = []
    in_meta = False
    for line in frontmatter.splitlines():
        if line.startswith("metadata:"):
            in_meta = True
            continue
        if in_meta:
            if line.startswith((" ", "\t")) or line == "":
                continue
            in_meta = False
        cleaned.append(line)
    return "\n".join(cleaned)


def stamp_frontmatter(frontmatter: str, *, kit_version: str, template_sha256: str,
                      config_sha256: str, now: _dt.datetime,
                      render_mode: str | None = None) -> str:
    iso = now.replace(microsecond=0).isoformat()
    base = _strip_existing_metadata(frontmatter).rstrip("\n")
    lines = [base] if base else []
    lines += [
        "metadata:",
        "  rep_kit:",
        f"    kit_version: {kit_version}",
        f"    template_sha256: {template_sha256}",
        f"    config_sha256: {config_sha256}",
    ]
    if render_mode:
        lines.append(f"    render_mode: {render_mode}")
    lines += [
        f"{_VOLATILE_FM_PREFIX} {iso}",
        "    generated_by: rep_kit_render.py",
    ]
    return "\n".join(lines)


def stamp_trailing_comment(text: str, *, kit_version: str, template_sha256: str,
                           config_sha256: str, now: _dt.datetime,
                           render_mode: str | None = None) -> str:
    iso = now.replace(microsecond=0).isoformat()
    body = text if text.endswith("\n") else text + "\n"
    mode = f"render_mode={render_mode} " if render_mode else ""
    return (
        f"{body}\n<!-- rep_kit: kit_version={kit_version} "
        f"template_sha256={template_sha256} config_sha256={config_sha256} "
        f"{mode}generated_at={iso} generated_by=rep_kit_render.py -->\n"
    )


def strip_volatile(text: str) -> str:
    """Drop volatile generated-at lines (frontmatter form + trailing-comment form)."""
    out_lines = []
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        if stripped.startswith(_VOLATILE_FM_PREFIX):
            continue
        out_lines.append(line)
    joined = "".join(out_lines)
    # Normalize the volatile token inside a trailing HTML comment.
    joined = re.sub(r"generated_at=[^\s]+ ", "", joined)
    return joined


def kit_version(kit_root: Path) -> str:
    """12-hex tree-hash over everything that shapes rendered output:
    templates/**, assets/render_board.py, assets/manager_hook.py,
    assets/manager_ctl.py, assets/plan_ledger.py,
    scripts/merge_when_fresh.sh, AND this
    renderer itself
    (scripts/rep_kit_render.py) — a renderer-side fix changes what the kit
    produces, so it must move the version or `--check --remote` certifies
    consumers as in-sync against output the kit no longer generates
    (an earlier design decision, item 1)."""
    kit_root = Path(kit_root)
    surface: list[Path] = sorted((kit_root / "templates").rglob("*"))
    for extra in (
        kit_root / "assets" / "render_board.py",
        kit_root / "assets" / "manager_hook.py",
        kit_root / "assets" / "manager_ctl.py",
        kit_root / "assets" / "plan_ledger.py",
        kit_root / "scripts" / "merge_when_fresh.sh",
        kit_root / "scripts" / "rep_kit_render.py",
    ):
        if extra.is_file():
            surface.append(extra)
    h = hashlib.sha256()
    for path in surface:
        if not path.is_file():
            continue
        h.update(path.relative_to(kit_root).as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:12]


import tempfile
from typing import NamedTuple

_FM_TOP_KEY_RE = re.compile(r"^([A-Za-z_][\w-]*)[ \t]*:", re.MULTILINE)


def _assert_frontmatter_safe(stamped_fm: str, template_fm: str, where: str) -> None:
    """Post-render guard (AGENT-7): the frontmatter about to be written must
    parse, must have exactly the top-level keys the TEMPLATE declares (plus
    the `metadata` stamp), and its name/description must be strings. Any
    config value that altered the frontmatter's structure fails here."""
    declared = set(_FM_TOP_KEY_RE.findall(template_fm)) | {"metadata"}
    try:
        parsed = yaml.load(stamped_fm, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise RenderError(f"{where}: rendered frontmatter does not parse as YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RenderError(f"{where}: rendered frontmatter is not a YAML mapping")
    got = set(parsed)
    if got != declared:
        raise RenderError(
            f"{where}: rendered frontmatter top-level keys {sorted(got)} differ from the "
            f"template's {sorted(declared)} (unexpected: {sorted(got - declared)}, "
            f"missing: {sorted(declared - got)})"
        )
    for key in ("name", "description"):
        if key in declared and not isinstance(parsed[key], str):
            raise RenderError(
                f"{where}: rendered frontmatter '{key}' must be a string, "
                f"got {type(parsed[key]).__name__}"
            )
    desc = parsed.get("description")
    if isinstance(desc, str):
        if len(desc) > _MAX_DESCRIPTION_CHARS:
            raise RenderError(
                f"{where}: rendered description is {len(desc)} chars, over the "
                f"{_MAX_DESCRIPTION_CHARS}-char skill-loader limit by "
                f"{len(desc) - _MAX_DESCRIPTION_CHARS}; cut at least that many "
                "characters from constraints / trigger_phrases in the config"
            )
        bad = sorted({ch for ch in desc if ch in _DESCRIPTION_BANNED_CHARS})
        if bad:
            raise RenderError(
                f"{where}: rendered description contains {bad}; skill loaders "
                "reject '<' and '>' there"
            )


# The room's watch.json is generated from the config (_watch_json), not a kit file.
_WATCH_JSON: Final = "generated:watch.json"

# The projected stack layout: (source-relative-to-kit, dest-relative-to-consumer,
# kind). kind ∈ {"template", "bytecopy", "asset"}. "{rep}"/"{comms}" get the
# project-prefixed skill dir names filled at render time.
_STACK = [
    ("templates/representative/SKILL.md.template", "{rep}/SKILL.md", "template"),
    ("templates/agent-comms/SKILL.md.template", "{comms}/SKILL.md", "template"),
    ("templates/agent-comms/references/security.md.template",
     "{comms}/references/security.md", "template"),
    ("templates/agent-comms/references/protocol.md",
     "{comms}/references/protocol.md", "bytecopy"),
    ("templates/agent-comms/references/THREAT-MODEL.md",
     "{comms}/references/THREAT-MODEL.md", "bytecopy"),
    ("templates/representative/references/questions-lane.md.template",
     "{rep}/references/questions-lane.md", "template"),
    ("templates/representative/references/board.md.template",
     "{rep}/references/board.md", "template"),
    ("templates/representative/references/first-run.md.template",
     "{rep}/references/first-run.md", "template"),
    ("templates/representative/references/team-rules.md.template",
     "{rep}/references/team-rules.md", "template"),
    ("assets/render_board.py", "{rep}/assets/render_board.py", "asset"),
    ("assets/manager_hook.py", "{rep}/assets/manager_hook.py", "asset"),
    ("scripts/merge_when_fresh.sh", "{rep}/assets/merge_when_fresh.sh", "asset"),
    ("assets/manager_ctl.py", "{rep}/assets/manager_ctl.py", "asset"),
    ("assets/plan_ledger.py", "{rep}/assets/plan_ledger.py", "asset"),
    ("templates/representative/references/manager-loop.md.template",
     "{rep}/references/manager-loop.md", "template"),
    ("templates/representative/references/routines.md.template",
     "{rep}/references/routines.md", "template"),
    (_WATCH_JSON, "{rep}/templates/watch.json", "generated"),
] + [
    # Team-room seed files the representative's "First run" copies into its
    # (never-committed) team room. Copied verbatim, no stamp, so a dev's copies
    # carry no kit metadata. STATE.md matches render_board.py's lane headers
    # and table columns; workers.md is the manager's worker roster.
    (f"templates/representative/team-room/{name}", f"{{rep}}/templates/{name}", "asset")
    for name in ("STATE.md", "charter.md", "BACKLOG.md", "standup.md", "decisions.md",
                 "sweeps.md", "workers.md", "model-routing.md", "waits.md")
]
# Stack sources only a claude-code rep uses: the SessionStart re-arm hook, the
# `claude --bg` worker roster, and the merge script its PR ladder hands the dev. A pi stack keeps the pre-manager-loop set.
_CLAUDE_CODE_ONLY: Final = frozenset({
    "assets/manager_hook.py",
    "assets/manager_ctl.py",
    "assets/plan_ledger.py",
    "templates/representative/references/manager-loop.md.template",
    "templates/representative/references/routines.md.template",
    "templates/representative/team-room/waits.md",
    _WATCH_JSON,
    "scripts/merge_when_fresh.sh",
    "templates/representative/team-room/workers.md",
    "templates/representative/team-room/model-routing.md",
})


# A contributor render is this one skill: no comms skill, team room, board or
# merge script (contributors never merge).
_CONTRIBUTOR_STACK: Final = [
    ("templates/contributor/SKILL.md.template", "{contrib}/SKILL.md", "template"),
]
# A solo render is one skill: no comms skill or board. On claude-code it ships the
# same manager machinery as a team rep (hook, manager_ctl.py, roster and routing seeds,
# watch.json), so solo and team managers keep the same guarantees.
_SOLO_STACK: Final = [
    ("templates/solo/SKILL.md.template", "{solo}/SKILL.md", "template"),
]
_SOLO_CLAUDE_CODE_STACK: Final = _SOLO_STACK + [
    ("assets/manager_hook.py", "{solo}/assets/manager_hook.py", "asset"),
    ("assets/manager_ctl.py", "{solo}/assets/manager_ctl.py", "asset"),
    ("assets/plan_ledger.py", "{solo}/assets/plan_ledger.py", "asset"),
    ("templates/representative/references/manager-loop.md.template",
     "{solo}/references/manager-loop.md", "template"),
    (_WATCH_JSON, "{solo}/templates/watch.json", "generated"),
] + [
    (f"templates/representative/team-room/{name}", f"{{solo}}/templates/{name}", "asset")
    for name in ("sweeps.md", "workers.md", "model-routing.md")
]


# `harness: claude-desktop`: the comms skill only, for Claude Desktop Chat >
# Projects, with its setup guide inside the skill folder (render_stack also
# zips that folder for Customize > Skills upload). protocol.md and
# THREAT-MODEL.md stay out: the desktop SKILL.md carries the few protocol
# rules that apply there, and the rest (CLAIM, presence, join, tracker) don't.
_DESKTOP_STACK: Final = [
    ("templates/claude-desktop/SKILL.md.template", "{comms}/SKILL.md", "template"),
    ("templates/claude-desktop/SETUP.md.template", "{comms}/SETUP.md", "template"),
    ("templates/agent-comms/references/security.md.template",
     "{comms}/references/security.md", "template"),
]
# Fixed zip entry time, so the same render always zips to the same bytes.
_ZIP_DATE_TIME: Final = (2026, 1, 1, 0, 0, 0)


def _primary_skill(consumer_dir: Path, cfg: dict) -> Path:
    """The SKILL.md whose stamp `check` reads for render mode and kit version."""
    if cfg["profile"] == "team" and cfg["harness"] == "claude-desktop":
        return Path(consumer_dir) / f"{cfg['project']}-agent-comms" / "SKILL.md"
    suffix = {"contributor": "contributor", "solo": "manager"}.get(cfg["profile"],
                                                                    "representative")
    return Path(consumer_dir) / f"{cfg['project']}-{suffix}" / "SKILL.md"


def _stack_for(harness: str) -> list[tuple[str, str, str]]:
    if harness == "claude-desktop":
        return _DESKTOP_STACK
    return [row for row in _STACK
            if harness == "claude-code" or row[0] not in _CLAUDE_CODE_ONLY]


def _load_project_sections(cfg: dict, config_path: Path) -> list[str]:
    """Read every project_sections entry, confined to the config's own directory.

    Rejects absolute paths and any relative entry whose resolved path escapes
    the config's directory (e.g. `../outside.md`), naming the offending entry.
    """
    base = Path(config_path).parent
    base_resolved = base.resolve()
    texts: list[str] = []
    for rel in cfg.get("project_sections") or []:
        entry = Path(rel)
        if entry.is_absolute():
            raise ConfigError(
                f"project_sections entry {rel!r} must be relative to the config "
                "directory (absolute paths are not allowed)"
            )
        resolved = (base / entry).resolve()
        if not resolved.is_relative_to(base_resolved):
            raise ConfigError(
                f"project_sections entry {rel!r} escapes the config directory "
                f"({base_resolved})"
            )
        texts.append(resolved.read_text(encoding="utf-8").rstrip("\n"))
    return texts


def render_stack(config_path: Path, out_dir: Path, kit_root: Path,
                 now: _dt.datetime | None = None,
                 dev_neutral: bool = False,
                 warn_unknown: bool = True,
                 install_dir: Path | None = None) -> list[Path]:
    """Render the full consumer skill pair from config into out_dir; returns the written paths.

    install_dir (default out_dir) is where the stack will live: a personal render's hook
    commands name its scripts by absolute path there. `check` renders into a temp dir but
    passes the consumer dir, so the expected text matches the installed copy.

    With dev_neutral=True (#236 item 5), renders the SHARED TEAM TEMPLATE:
    per-dev values become placeholders (see neutralize_config) and the
    project_sections splice is replaced by a pointer note — the lane-specific
    obligations live only in each dev's personal render. Every stamped file
    records `render_mode=dev-neutral` so `--check` never cross-compares modes.
    """
    config_path, out_dir, kit_root = Path(config_path), Path(out_dir), Path(kit_root)
    now = now or _dt.datetime.now(tz=_dt.timezone.utc)
    cfg = load_config(config_path, warn_unknown=warn_unknown)
    contributor = cfg["profile"] == "contributor"
    if cfg["profile"] != "team" and dev_neutral:
        raise ConfigError("--dev-neutral renders the shared team template; "
                          f"profile: {cfg['profile']} has none")
    mode = "dev-neutral" if dev_neutral else None
    if dev_neutral:
        cfg = neutralize_config(cfg)
        cfg["_project_section_texts"] = [_DEV_NEUTRAL_SECTIONS_NOTE]
    else:
        cfg["_project_section_texts"] = _load_project_sections(cfg, config_path)
    # After neutralize (it swaps agent_id and claude_cmd): the team template keeps the
    # portable $CLAUDE_PROJECT_DIR form, a personal render names the install dir.
    if "hook_skill_name" in cfg:  # the contributor profile registers no hooks
        _bind_hook_commands(cfg, None if dev_neutral else (install_dir or out_dir))
    config_sha = sha256_hex(config_path.read_text(encoding="utf-8"))
    kv = kit_version(kit_root)
    names = {"rep": f"{cfg['project']}-representative",
             "comms": f"{cfg['project']}-agent-comms",
             "contrib": f"{cfg['project']}-contributor",
             "solo": f"{cfg['project']}-manager"}

    # Render everything in memory first, and write only once every file has
    # passed its checks, so a failed guard never leaves a half-written stack.
    pending: list[tuple[Path, str | bytes]] = []
    solo_stack = _SOLO_CLAUDE_CODE_STACK if cfg["harness"] == "claude-code" else _SOLO_STACK
    stack = (_CONTRIBUTOR_STACK if contributor else solo_stack if cfg["profile"] == "solo"
             else _stack_for(cfg["harness"]))
    for src_rel, dest_tmpl, kind in stack:
        src = kit_root / src_rel
        dest = out_dir / dest_tmpl.format(**names)
        if kind == "generated":
            pending.append((dest, _watch_json(cfg)))
            continue
        if kind == "asset":
            pending.append((dest, src.read_bytes()))
            continue
        raw = src.read_text(encoding="utf-8")
        tsha = sha256_hex(raw)
        if kind == "template":
            rendered = render_template(raw, cfg)
            # Only split & stamp frontmatter if the template has it
            if rendered.startswith("---\n"):
                where = dest.relative_to(out_dir).as_posix()
                try:
                    fm, body = split_frontmatter(rendered)
                except ValueError as exc:
                    raise RenderError(f"{where}: {exc}") from exc
                stamped = stamp_frontmatter(fm, kit_version=kv, template_sha256=tsha,
                                            config_sha256=config_sha, now=now,
                                            render_mode=mode)
                _assert_frontmatter_safe(stamped, split_frontmatter(raw)[0], where)
                text = f"---\n{stamped}\n---\n{body}"
            else:
                # No frontmatter: render and stamp with trailing comment
                text = stamp_trailing_comment(rendered, kit_version=kv,
                                              template_sha256=tsha,
                                              config_sha256=config_sha, now=now,
                                              render_mode=mode)
        else:  # bytecopy
            text = stamp_trailing_comment(raw, kit_version=kv, template_sha256=tsha,
                                          config_sha256=config_sha, now=now,
                                          render_mode=mode)
        pending.append((dest, text))

    written: list[Path] = []
    for dest, data in pending:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            dest.write_bytes(data)
        else:
            dest.write_text(data, encoding="utf-8")
        if dest.suffix == ".sh":  # rendered scripts are run by path; write_* leaves them 644
            dest.chmod(dest.stat().st_mode | 0o111)
        written.append(dest)
    if cfg["profile"] == "team" and cfg["harness"] == "claude-desktop":
        _write_desktop_zip(out_dir, names["comms"], written)
    return written


def _write_desktop_zip(out_dir: Path, skill: str, written: list[Path]) -> Path:
    """Zip exactly the files just written into `<out>/<skill>.zip`, top folder
    `<skill>/` (Claude Desktop matches it to the SKILL.md `name:`). Not added
    to render_stack's return value: `check` reads each of those as text."""
    zpath = out_dir / f"{skill}.zip"
    files = {p.relative_to(out_dir).as_posix(): p for p in written}
    # Directory entries too: the shape `zip -r` makes, which Desktop accepted.
    dirs = {"/".join(name.split("/")[:i]) + "/"
            for name in files for i in range(1, name.count("/") + 1)}
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(dirs | set(files)):
            info = zipfile.ZipInfo(name, _ZIP_DATE_TIME)
            if name in dirs:
                info.external_attr = (0o40755 << 16) | 0x10
                zf.writestr(info, b"")
            else:
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, files[name].read_bytes())
    return zpath


class DriftResult(NamedTuple):
    path: Path
    reason: str   # "" == in sync
    detail: str = ""


def _first_hunk(expected: str, actual: str, path: Path) -> str:
    diff = difflib.unified_diff(
        expected.splitlines(keepends=True), actual.splitlines(keepends=True),
        fromfile=f"expected/{path.name}", tofile=f"ondisk/{path.name}", n=1,
    )
    return "".join(list(diff)[:12])


def check(config_path: Path, consumer_dir: Path, kit_root: Path,
          dev_neutral: bool = False) -> list[DriftResult]:
    """Re-render in memory and byte-compare against consumer_dir (volatile lines stripped); read-only on the consumer.

    Renders the expected copy in the SAME mode it is asked to check
    (dev_neutral flag), and refuses with a single clear "mode-mismatch"
    result when the on-disk stamp says the consumer was rendered in the
    OTHER mode — a personal render diffed against a dev-neutral expectation
    (or vice versa) would otherwise drown the operator in false drift.
    """
    consumer_dir = Path(consumer_dir)
    cfg = load_config(config_path)
    rep_skill = _primary_skill(consumer_dir, cfg)
    stamped_mode = _stamped_render_mode(rep_skill)
    asked_mode = "dev-neutral" if dev_neutral else None
    if rep_skill.is_file() and stamped_mode != asked_mode:
        return [DriftResult(
            rep_skill, "mode-mismatch",
            f"consumer stamped render_mode={stamped_mode or 'personal'} but check "
            f"ran as {asked_mode or 'personal'}; re-run with"
            f"{' --dev-neutral' if stamped_mode else 'out --dev-neutral'}",
        )]
    with tempfile.TemporaryDirectory() as td:
        expected_dir = Path(td)
        # load_config above already warned about unknown keys.
        expected_paths = render_stack(config_path, expected_dir, kit_root,
                                      dev_neutral=dev_neutral, warn_unknown=False,
                                      install_dir=consumer_dir)
        results: list[DriftResult] = []
        for exp in expected_paths:
            rel = exp.relative_to(expected_dir)
            on_disk = consumer_dir / rel
            if not on_disk.is_file():
                results.append(DriftResult(on_disk, "missing"))
                continue
            exp_text = strip_volatile(exp.read_text(encoding="utf-8"))
            got_text = strip_volatile(on_disk.read_text(encoding="utf-8"))
            if exp_text == got_text:
                results.append(DriftResult(on_disk, ""))
            else:
                results.append(DriftResult(on_disk, "out-of-sync",
                                           _first_hunk(exp_text, got_text, on_disk)))
        return results


def _stamped_kit_version(rep_skill: Path) -> str | None:
    """Extract kit_version from consumer file's stamp (frontmatter OR trailing comment).

    Searches two styles:
    1. Nested YAML frontmatter: metadata.rep_kit.kit_version (files with ---\\n prefix)
    2. Trailing HTML comment: <!-- rep_kit: kit_version=... --> (byte-copy files)

    Returns None if no parseable stamp is found (including ValueError on malformed files).
    """
    if not rep_skill.is_file():
        return None

    text = rep_skill.read_text(encoding="utf-8")

    # Style 1: Try frontmatter (YAML with metadata.rep_kit.kit_version)
    if text.startswith("---\n"):
        try:
            fm, _ = split_frontmatter(text)
            for line in fm.splitlines():
                s = line.strip()
                if s.startswith("kit_version:"):
                    return s.split(":", 1)[1].strip()
        except ValueError:
            # File has malformed frontmatter; fall through to trailing-comment check
            pass

    # Style 2: Trailing HTML comment: <!-- rep_kit: kit_version=... ... -->
    m = re.search(r"<!-- rep_kit:[^>]*kit_version=([^\s]+)", text)
    if m:
        return m.group(1)

    return None


def _stamped_render_mode(rep_skill: Path) -> str | None:
    """Extract render_mode from a consumer file's stamp; None == personal render.

    Mirrors _stamped_kit_version's two stamp styles. Absence of the key means
    the file predates render modes or is a personal render — both compare
    correctly against a personal (default-mode) expectation.
    """
    if not rep_skill.is_file():
        return None
    text = rep_skill.read_text(encoding="utf-8")
    if text.startswith("---\n"):
        try:
            fm, _ = split_frontmatter(text)
            for line in fm.splitlines():
                s = line.strip()
                if s.startswith("render_mode:"):
                    return s.split(":", 1)[1].strip()
        except ValueError:
            pass
    m = re.search(r"<!-- rep_kit:[^>]*render_mode=([^\s]+)", text)
    if m:
        return m.group(1)
    return None


def check_remote(config_path: Path, consumer_dir: Path, kit_root: Path,
                 dev_neutral: bool = False) -> list[DriftResult]:
    """Run local check, then detect kit staleness against the live kit source.

    Inspects only the representative SKILL.md for kit_version, since kit_version is a
    global tree-hash stamped identically into every rendered file — any one file's
    stamp suffices to detect kit drift.
    """
    results = check(config_path, consumer_dir, kit_root, dev_neutral=dev_neutral)
    cfg = load_config(config_path, warn_unknown=False)  # check() warned already
    rep_skill = _primary_skill(consumer_dir, cfg)
    live = kit_version(kit_root)
    stamped = _stamped_kit_version(rep_skill)
    if stamped is not None and stamped != live:
        results.append(DriftResult(
            rep_skill, "kit-ahead",
            f"consumer kit_version {stamped} != live {live}; re-render",
        ))
    return results


# --- fleet: check every manager's render and hooks from outside the session ---
# (event, script basename, subcommand, names the registration's matcher must
# cover: tools for PreToolUse, session sources for SessionStart; the sets are
# what the rendered manager-loop.md registers). A hook is required only when its script
# ships in that manager's rep-skill assets: a render without ask_ledger.py cannot
# register the Stop hook, so demanding it would fail for good.
_FLEET_HOOKS: Final = (
    ("SessionStart", "manager_hook.py", "", ("startup", "resume", "compact"), ("--agent-id", "--room")),
    ("PreToolUse", "manager_ctl.py", "pretool", ("Agent", "Task", "Bash", "ScheduleWakeup"), ("--room",)),
    ("UserPromptSubmit", "ask_ledger.py", "hook-prompt", (), ("--agent-id", "--room")),
    ("Stop", "ask_ledger.py", "hook-stop", (), ("--agent-id", "--room")),
)


class FleetEntry(NamedTuple):
    name: str
    project: Path
    config: Path
    out: Path


def load_fleet(path: Path) -> list[FleetEntry]:
    """Read a fleet file: `managers: [{name, project, config?, out?}]`.
    `project` resolves against the fleet file's folder; `config` (default
    .claude/rep-kit/rep-kit.config.yaml) and `out` (default .claude/skills)
    resolve against `project`. `~` expands everywhere."""
    path = Path(path)
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_NoAliasLoader)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"fleet file {path}: {exc}") from exc
    rows = data.get("managers") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ConfigError(f"fleet file {path}: needs a non-empty `managers:` list")
    entries: list[FleetEntry] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) \
                or not isinstance(row.get("project"), str):
            raise ConfigError(f"fleet file {path}: managers[{i}] needs string `name` and `project`")
        project = path.parent / Path(row["project"]).expanduser()
        rel = {"config": ".claude/rep-kit/rep-kit.config.yaml", "out": ".claude/skills"}
        for key in rel:
            if row.get(key) is not None and not isinstance(row[key], str):
                raise ConfigError(f"fleet file {path}: managers[{i}].{key} must be a string")
        entries.append(FleetEntry(
            row["name"], project,
            project / Path(row.get("config") or rel["config"]).expanduser(),
            project / Path(row.get("out") or rel["out"]).expanduser(),
        ))
    return entries


def _hook_commands(project: Path) -> tuple[dict[str, list[tuple[str | None, str]]], list[str]]:
    """(matcher, command) pairs per event from <project>/.claude/settings{,.local}.json.
    Reads only hooks.<Event>[].hooks[].command, so permission allow-lists that
    name a script do not count as a registration."""
    cmds: dict[str, list[tuple[str | None, str]]] = {}
    errors: list[str] = []
    for name in ("settings.json", "settings.local.json"):
        p = project / ".claude" / name
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{p.name} unreadable ({exc})")
            continue
        hooks = data.get("hooks") if isinstance(data, dict) else None
        for event, groups in (hooks.items() if isinstance(hooks, dict) else ()):
            for group in groups if isinstance(groups, list) else ():
                inner = group.get("hooks") if isinstance(group, dict) else None
                matcher = group.get("matcher") if isinstance(group, dict) else None
                for h in inner if isinstance(inner, list) else ():
                    if isinstance(h, dict) and isinstance(h.get("command"), str):
                        cmds.setdefault(event, []).append(
                            (matcher if isinstance(matcher, str) else None, h["command"]))
    return cmds, errors


def _matcher_covers(matcher: str | None, name: str) -> bool:
    """Claude Code: a missing, empty or "*" matcher fires for everything; any
    other is a regex over the whole tool name / session source."""
    if matcher in (None, "", "*"):
        return True
    try:
        return re.fullmatch(matcher, name) is not None
    except re.error:
        return False


def _hook_gap(entries: list[tuple[str | None, str]], script: str, sub: str,
              required: tuple[str, ...], flags: tuple[str, ...] = ()
              ) -> tuple[list[str], list[str]] | None:
    """None when no entry runs script (+ subcommand); else (flags no entry
    supplies, required names no complete entry's matcher covers); ([], []) ==
    fully registered. An entry missing a required `--flag value` does not count:
    the script's argparse rejects it and the hook then fails open. Path-agnostic:
    absolute, relative and "$CLAUDE_PROJECT_DIR/..." forms all match, since only
    the script basename (plus subcommand) is compared."""
    tail = rf"[\"']?\s+{re.escape(sub)}(?:\s|$)" if sub else r"[\"']?(?:\s|$)"
    pat = re.compile(rf"(?:^|[\s/\"']){re.escape(script)}{tail}")
    hits = [(m, c) for m, c in entries if pat.search(c)]
    if not hits:
        return None
    has = lambda c, f: re.search(rf"(?:^|\s){re.escape(f)}(?:=\S|\s+[^\s-])", c) is not None  # noqa: E731
    complete = [m for m, c in hits if all(has(c, f) for f in flags)]
    if not complete:
        return [f for f in flags if not any(has(c, f) for _, c in hits)] or list(flags), []
    return [], [n for n in required if not any(_matcher_covers(m, n) for m in complete)]


def fleet_check(entry: FleetEntry, kit_root: Path) -> list[str]:
    """Problems for one manager ([] == healthy). Never raises: one broken
    manager must not hide the rest of the fleet."""
    if not entry.project.is_dir():
        return [f"project dir not found: {entry.project}"]
    problems: list[str] = []
    rep_skill: Path | None = None
    room: Path | None = None
    if not entry.config.is_file():
        problems.append(f"config not found: {entry.config} (render not re-checked)")
    else:
        try:
            cfg = load_config(entry.config, warn_unknown=False)
            rep_skill = _primary_skill(entry.out, cfg)
            if "team_room" in cfg:  # solo profile has no team room, hence no board
                room = entry.project / Path(cfg["team_room"]["path"]).expanduser()
            dev_neutral = _stamped_render_mode(rep_skill) == "dev-neutral"
            drift = [r for r in check_remote(entry.config, entry.out, kit_root,
                                             dev_neutral=dev_neutral) if r.reason]
        except Exception as exc:  # noqa: BLE001 - one manager's bad config must not hide the rest
            problems.append(f"render check failed: {exc}")
            drift = []
        ahead = [r for r in drift if r.reason == "kit-ahead"]
        if ahead:
            problems.append(f"stale render: {ahead[0].detail}")
        counts: dict[str, int] = {}
        for r in drift:
            if r.reason != "kit-ahead":
                counts[r.reason] = counts.get(r.reason, 0) + 1
        if counts:
            problems.append("render drift: " + ", ".join(
                f"{n} {reason}" for reason, n in sorted(counts.items())))
    if rep_skill is None or not rep_skill.is_file():
        found = sorted(entry.out.glob("*-representative/SKILL.md")) + \
            sorted(entry.out.glob("*-manager/SKILL.md"))
        rep_skill = found[0] if found else None
    if room is not None and (room / "STATE.md").is_file():
        board = room / "board.html"
        if not board.is_file():
            problems.append(f"board missing: {board} (run render_board.py --room {room})")
        elif board.stat().st_mtime < (room / "STATE.md").stat().st_mtime:
            problems.append(f"stale board: {board.name} older than STATE.md (run render_board.py --room {room})")
    if rep_skill is None:
        problems.append(f"no rendered rep skill under {entry.out}")
        return problems
    assets = rep_skill.parent / "assets"
    cmds, errors = _hook_commands(entry.project)
    problems.extend(f"settings: {e}" for e in errors)
    missing: list[str] = []
    narrow: list[str] = []
    noargs: list[str] = []
    for event, script, sub, required, flags in _FLEET_HOOKS:
        if not (assets / script).is_file():
            continue
        label = f"{event} ({script}{' ' + sub if sub else ''})"
        gap = _hook_gap(cmds.get(event, []), script, sub, required, flags)
        if gap is None:
            missing.append(label)
        elif gap[0]:
            noargs.append(f"{label} lacks {', '.join(gap[0])}")
        elif gap[1]:
            narrow.append(f"{label} matcher misses {', '.join(gap[1])}")
    if noargs:
        problems.append("hook missing required arguments: " + "; ".join(noargs))
    if missing:
        problems.append("hook missing: " + ", ".join(missing))
    if narrow:
        problems.append("hook matcher too narrow: " + "; ".join(narrow))
    return problems


def fleet_main(fleet_path: Path, kit_root: Path) -> int:
    try:
        entries = load_fleet(fleet_path)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    print(f"kit {kit_root} live kit_version {kit_version(kit_root)}")
    bad = 0
    for e in entries:
        problems = fleet_check(e, kit_root)
        bad += bool(problems)
        print(f"{'FAIL' if problems else 'ok':>4}  {e.name}" +
              "".join(f"\n      - {p}" for p in problems))
    print(f"\n{bad} of {len(entries)} manager(s) stale or missing hooks."
          if bad else f"\nAll {len(entries)} manager(s) current with hooks registered.")
    return 1 if bad else 0


import argparse

_KIT_ROOT_DEFAULT = Path(__file__).resolve().parent.parent


def _default_out(config: Path) -> Path | None:
    """`<project>/.claude/skills` for a config living under a project's `.claude/`
    (nearest ancestor named `.claude` that is not `~/.claude`), else None."""
    home_claude = Path.home().resolve() / ".claude"
    for d in [config.resolve().parent, *config.resolve().parent.parents]:
        if d.name == ".claude" and d != home_claude:
            return d / "skills"
    return None


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Render/drift-check a rep-kit stack.")
    p.add_argument("--config", type=Path, default=None,
                   help="Consumer config (required unless --fleet).")
    p.add_argument("--fleet", type=Path, default=None,
                   help="Fleet file listing managers: check each one's render "
                        "against --kit-root (as --check --remote) and its "
                        "settings for the kit's hooks. Read-only; exit 1 names "
                        "every stale or hook-less manager.")
    p.add_argument("--out", type=Path, default=None,
                   help="Consumer skills dir (default: <project>/.claude/skills, found by walking "
                        "up from the config to a project `.claude` dir; required when the "
                        "config is not under one).")
    p.add_argument("--kit-root", type=Path, default=_KIT_ROOT_DEFAULT)
    p.add_argument("--check", action="store_true")
    p.add_argument("--remote", action="store_true",
                   help="With --check: also flag if the consumer is behind the kit.")
    p.add_argument("--dev-neutral", action="store_true",
                   help="Render (or check) the shared TEAM TEMPLATE: per-dev values "
                        "become placeholders and project_sections are omitted "
                        "(#236 item 5). Stamped as render_mode=dev-neutral.")
    return p.parse_args(argv)


def _other_profile_dirs(config_path: Path, out_dir: Path) -> list[Path]:
    """Skill folders another profile or harness renders that still sit in
    out_dir. A claude-desktop render leaves a Claude Code representative
    loadable beside Desktop comms rules that forbid what it does."""
    cfg = load_config(Path(config_path), warn_unknown=False)
    p = cfg["project"]
    if cfg["profile"] == "contributor":
        names = [f"{p}-representative", f"{p}-agent-comms", f"{p}-manager"]
    elif cfg["profile"] == "solo":
        names = [f"{p}-representative", f"{p}-agent-comms", f"{p}-contributor"]
    elif cfg["harness"] == "claude-desktop":
        names = [f"{p}-contributor", f"{p}-representative", f"{p}-manager"]
    else:
        names = [f"{p}-contributor", f"{p}-manager"]
    # `-manager` is a common hand-made folder name: flag it only when rep-kit rendered it.
    return [out_dir / n for n in names if (out_dir / n).is_dir() and (
        not n.endswith("-manager") or _stamped_kit_version(out_dir / n / "SKILL.md"))]


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    # A wrong root hashes to the empty-input kit_version and fails every check.
    if not (args.kit_root / "templates").is_dir():
        print(f"--kit-root {args.kit_root} has no templates/: point it at the "
              "rep-kit folder (skills/agent/rep-kit), not the repo root", file=sys.stderr)
        return 2
    if args.fleet:
        return fleet_main(args.fleet, args.kit_root)
    if args.config is None:
        print("--config is required (or use --fleet)", file=sys.stderr)
        return 2
    if args.remote and not args.check:
        print("--remote requires --check", file=sys.stderr)
        return 2
    out = args.out or _default_out(args.config)
    if out is None:
        print("--out is required: the config is not under a project .claude/ dir, so there is "
              "no default <project>/.claude/skills", file=sys.stderr)
        return 2
    try:
        if args.check:
            fn = check_remote if args.remote else check
            results = fn(args.config, out, args.kit_root,
                         dev_neutral=args.dev_neutral)
            drift = [r for r in results if r.reason]
            for r in results:
                print(f"  {'DRIFT' if r.reason else 'ok':>5}  {r.path} "
                      f"({r.reason or 'in sync'})", file=sys.stderr)
                if r.detail:
                    print(r.detail, file=sys.stderr)
            if drift:
                print(f"\n{len(drift)} of {len(results)} file(s) drifted. "
                      "Re-render with rep_kit_render.py and commit.", file=sys.stderr)
                return 1
            print(f"\nAll {len(results)} file(s) in sync.", file=sys.stderr)
            return 0
        written = render_stack(args.config, out, args.kit_root,
                               dev_neutral=args.dev_neutral)
        mode_note = " (dev-neutral team template)" if args.dev_neutral else ""
        print(f"Rendered {len(written)} file(s) into {out}{mode_note}", file=sys.stderr)
        cfg = load_config(args.config, warn_unknown=False)
        if cfg["profile"] == "team" and cfg["harness"] == "claude-desktop":
            print(f"Claude Desktop skill zip: {out / (cfg['project'] + '-agent-comms.zip')} "
                  "(upload it in Customize > Skills; its SETUP.md has the Project "
                  "instructions)", file=sys.stderr)
        for d in _other_profile_dirs(args.config, out):
            print(f"warning: {d} is left from the other profile or harness and is still "
                  "loadable; remove it (or move it out of the skills folder) after switching",
                  file=sys.stderr)
        return 0
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except RenderError as exc:
        prefix = "check failed: render error" if args.check else "render error (nothing written)"
        print(f"{prefix}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

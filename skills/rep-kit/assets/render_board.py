#!/usr/bin/env python3
"""Render a team-room STATE.md/charter.md into a live board.html projection.

This module holds the STATE.md/charter parser + data model (Task 1) and the
self-contained HTML renderer + CLI (Task 2). The opt-in reply server lives in
board_server.py. STATE.md is the single source of truth; the CLI only ever
writes board.html.
"""
# Provenance: this file is SHARED with the assume-role-of-team-leader skill in
# the original work toolkit, which is the source of truth for both. It was originally
# lifted from a local copy of that skill, which no longer exists. So: edit it THERE
# and port down here, then re-render; rep-kit's own consumers get a projected copy
# via rep_kit_render.py and must never hand-edit it. board_server.py (serve mode's
# localhost reply server) is intentionally NOT carried here — the serve-mode
# rendering below still works, it just has nothing to POST to. Test fixtures use an
# example persona (alex-example-lead / Alex / example paths), not real identifiers.

from __future__ import annotations

import argparse
import contextlib
import datetime
import html
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no flock, renders run unserialized
    fcntl = None


@dataclass
class Ask:
    id: str
    text: str
    opened: str
    age: str
    waiting_on: str
    for_task: str
    aged: bool
    why: str = ""


@dataclass
class Question:
    """A question / report request the owner asked the lead. It stays on the
    board until the owner explicitly acks it, so an answer can't scroll away."""
    id: str
    text: str
    asked: str
    status: str   # canonical: "working" or "answered" (answered = unread until acked)
    answer: str   # where the answer lives (path/link) + a one-line gist
    age: str
    answered: bool
    why: str = ""


@dataclass
class TaskRow:
    id: str
    task: str
    owner: str
    state: str
    pr_state: str
    age: str
    links: str
    why: str = ""


@dataclass
class BoardModel:
    title: str = ""
    updated: str = ""
    cycle: str = ""
    wip: str = ""
    repo: str = ""  # inferred owner/repo for #NNN → GitHub links (else "")
    asks: list[Ask] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    inflight: list[TaskRow] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    backlog: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    plans: list[str] = field(default_factory=list)
    tldr: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# Each group excludes the separator that ends it, so no two quantifiers can split the
# same run of characters: a lazy `(.+?)` beside `[ \t]*` backtracked quadratically on a
# long run of spaces or `·updated` repeats, and the --unread Stop hook parses this file
# on every turn. Groups are stripped by the caller.
_HEADER_RE = re.compile(
    r"^#([^·•]+)[·•][ \t]*updated([^·•]+)[·•][ \t]*cycle[ \t]*(\S+)"
)
_WIP_RE = re.compile(r"WIP cap\s*=\s*(\d+)")
_SEP_RE = re.compile(r"^\|?[\s:|-]+\|?$")
# First-defense allowlist: ids become DOM ids / data-* refs downstream, so an id
# with anything outside this set is quarantined to warnings rather than rendered.
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]+$")

# Canonical in-flight states. Parsing normalizes case/spacing to these literals;
# a row whose state matches none is kept (never dropped) and flagged in warnings,
# then rendered in a fallback bucket at render time.
_CANON_STATES = {
    "to do": "To Do",
    "in progress": "In Progress",
    "in review": "In Review",
    "blocked": "Blocked",
    "done": "Done",
}


def _canonical_state(state: str):
    """Map a free-text state to its canonical literal, or None if unrecognized."""
    return _CANON_STATES.get(state.strip().casefold())


# lane header substring -> BoardModel attribute name. "TL;DR" is checked first so
# it wins over any later substring collision.
_LANE_MAP = [
    ("TL;DR", "tldr"),
    ("OPEN ASKS", "asks"),
    ("YOUR QUESTIONS", "questions"),
    ("IN FLIGHT", "inflight"),
    ("BLOCKED", "blocked"),
    ("DONE THIS SESSION", "done"),
    ("BACKLOG", "backlog"),
    ("Recently closed", "closed"),
    ("Capability gaps", "gaps"),
    ("GOALS & PLANS", "plans"),
]

# A bare github.com/<owner>/<repo> reference; the char class stops at the first
# '/', so deep links (…/pull/12) still capture just "owner/repo".
_GH_RE = re.compile(r"github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)")
# Optional STATE.md policy-line override: `> repo: owner/name` (or without the
# blockquote marker). Highest-priority repo source.
_REPO_POLICY_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)?repo:[ \t]*([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)[ \t\r]*$", re.MULTILINE)
# github.com remote (https or scp/ssh form), with an optional .git suffix.
_REMOTE_RE = re.compile(r"github\.com[:/]+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")


def _infer_github_repo(text: str):
    """Return the single owner/repo referenced by GitHub links in `text`, or None
    when there are zero or more-than-one distinct repos (ambiguous → don't guess)."""
    repos = set()
    for m in _GH_RE.finditer(text):
        repos.add(re.sub(r"\.git$", "", m.group(1)))
    return next(iter(repos)) if len(repos) == 1 else None


def _repo_from_policy(text: str):
    """Return owner/repo from a `> repo: owner/name` policy line, else None."""
    m = _REPO_POLICY_RE.search(text or "")
    return m.group(1) if m else None


def _normalize_remote(url: str):
    """Normalize a github.com git remote (https or scp form) to owner/repo, or
    None for a non-github / unparseable remote (→ refs stay plain, never wrong)."""
    m = _REMOTE_RE.search((url or "").strip())
    return m.group(1) if m else None


def _repo_from_git(room):
    """Infer owner/repo from `git -C <room> remote get-url origin`, else None."""
    try:
        r = subprocess.run(
            ["git", "-C", str(room), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return _normalize_remote(r.stdout.strip())


def _split_why(text: str):
    """Split a trailing ``… · why: <reason>`` fragment off a detail cell.

    Returns (main, why). The marker must sit at (or near) the end of the cell,
    preceded by whitespace or a separator, so a mid-sentence "why:" is left alone.
    Backward compatible: a cell with no trailing marker returns (text, "")."""
    if not text:
        return text, ""
    idx = text.lower().rfind("why:")
    if idx <= 0 or text[idx - 1] not in " \t·•|-—":
        return text, ""
    why = text[idx + 4:].strip()
    main = text[:idx].rstrip(" \t·•|-—")
    if not main:
        return text, ""
    return main, why


def _split_cells(line: str) -> list:
    """Split a Markdown table row on unescaped `|`, stripping the outer pipes and
    cells; an escaped `\\|` stays inside its cell as a literal `|`."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _is_separator(line: str) -> bool:
    return bool(_SEP_RE.match(line.strip())) and set(line.strip()) <= set("|:- ")


def _lane_body_lines(body: str):
    """Yield meaningful lines of a lane body (drop blanks + HTML comments)."""
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith("<!--"):
            continue
        yield s


def _parse_table_rows(body: str, lane: str, ncols: int, warnings: list):
    """Yield cell-lists from a lane's Markdown table body, skipping the header
    row and separator row. Non-table lines and wrong-arity rows are recorded
    in `warnings` (as "<lane>: <raw line>") instead of raising."""
    seen_header = False
    for s in _lane_body_lines(body):
        if not s.startswith("|"):
            warnings.append(f"{lane}: {s}")
            continue
        if _is_separator(s):
            continue
        if not seen_header:
            seen_header = True
            continue
        cells = _split_cells(s)
        if len(cells) != ncols:
            warnings.append(f"{lane}: {s}")
            continue
        yield cells


def _parse_asks(body: str, lane: str, warnings: list) -> list:
    rows = []
    for _id, text, opened, age, waiting_on, for_task in _parse_table_rows(body, lane, 6, warnings):
        if not _VALID_ID.match(_id):
            warnings.append(f"{lane}: bad id {_id!r}")
            continue
        aged = "🔥" in text
        clean = re.sub(r"^\s*🔥\s*AGED\s*", "", text).strip()
        clean, why = _split_why(clean)
        rows.append(Ask(_id, clean, opened, age, waiting_on, for_task, aged, why))
    return rows


# Question status: "answered" (an answer exists that the owner hasn't acked) or
# "working". Anything else is kept, flagged, and treated as working so it stays
# visible rather than looking resolved.
_Q_STATUSES = ("working", "answered")


def _question_status(raw: str) -> str | None:
    """`answered`, `Answered ✅` and `answered (unread)` all mean answered: a decorated
    answer must not read as working, or --unread stays silent about it."""
    s = raw.strip().casefold()
    return next((q for q in _Q_STATUSES if s.startswith(q)), None)


def _parse_questions(body: str, lane: str, warnings: list) -> list:
    rows, at = [], {}
    for _id, text, asked, status, answer, age in _parse_table_rows(body, lane, 6, warnings):
        if not _VALID_ID.match(_id):
            warnings.append(f"{lane}: bad id {_id!r}")
            continue
        canon = _question_status(status)
        if canon is None:
            warnings.append(f"{lane}: {_id} unrecognized status {status.strip()!r}")
            canon = "working"
        clean, why = _split_why(text.strip())
        q = Question(_id, clean, asked, canon, answer, age, canon == "answered", why)
        if _id in at:  # one card per id, or two would collide in the DOM
            warnings.append(f"{lane}: duplicate id {_id!r}")
            # An answer appended under an older working row must win, or it is never
            # surfaced; otherwise the later row is the newer one.
            if rows[at[_id]].answered and not q.answered:
                continue
            rows[at[_id]] = q
            continue
        at[_id] = len(rows)
        rows.append(q)
    return rows


def _parse_inflight(body: str, lane: str, warnings: list) -> list:
    rows = []
    for cells in _parse_table_rows(body, lane, 7, warnings):
        if not _VALID_ID.match(cells[0]):
            warnings.append(f"{lane}: bad id {cells[0]!r}")
            continue
        row = TaskRow(*cells)
        row.task, row.why = _split_why(row.task)
        canon = _canonical_state(row.state)
        if canon is None:
            warnings.append(f"{lane}: {row.id} unrecognized state {row.state.strip()!r}")
        else:
            row.state = canon
        rows.append(row)
    return rows


# A list item marker: "- "/"* " (unordered) or "1." / "1)" / "1b." (ordered,
# optional letter suffix for sub-items). The backlog lane is often numbered.
_BULLET_RE = re.compile(r"^(?:[-*]\s+|\d+[a-z]?[.)]\s+)(.*)$")


def _parse_bullets(body: str) -> list:
    out = []
    for s in _lane_body_lines(body):
        m = _BULLET_RE.match(s)
        if not m:
            continue
        item = m.group(1).strip()
        if not item or item.lower() == "none":
            continue
        out.append(item)
    return out


def _parse_plans(body: str, lane: str, warnings: list) -> list:
    """The plan_ledger lane: one 7-column row per goal; the empty-lane row ("—") is dropped."""
    return [" · ".join(c for c in cells if c and c != "—")
            for cells in _parse_table_rows(body, lane, 7, warnings) if cells[0] != "—"]


def _parse_tldr(body: str) -> list:
    """Parse the optional TL;DR section — lenient: accepts "- bullet" lines or
    plain non-empty lines, dropping blanks/comments and a literal "none"."""
    out = []
    for s in _lane_body_lines(body):
        if s.startswith("- "):
            s = s[2:].strip()
        elif s.startswith("-"):
            s = s[1:].strip()
        if not s or s.lower() == "none":
            continue
        out.append(s)
    return out


def parse_state(text: str) -> BoardModel:
    """Parse STATE.md into a BoardModel. Never raises: a lane that fails lands
    its raw text in `warnings` as "<lane-name>: <raw>"."""
    model = BoardModel()

    # Header + WIP (best-effort, never fatal).
    try:
        for line in text.splitlines():
            if line.startswith("# "):
                m = _HEADER_RE.match(line)
                if m:
                    model.title = m.group(1).strip()
                    model.updated = m.group(2).strip()
                    model.cycle = m.group(3).strip()
                break
        wip = _WIP_RE.search(text)
        if wip:
            model.wip = wip.group(1)
        # Repo for #NNN → GitHub links. Priority: explicit `> repo:` policy line,
        # else a single github URL already in the file. The CLI additionally fills
        # this from the room's git remote (see main) when neither is present.
        model.repo = _repo_from_policy(text) or _infer_github_repo(text) or ""
    except Exception as exc:  # pragma: no cover - defensive
        model.warnings.append(f"header: {exc}")

    # Split into lanes on `## ` headings.
    lanes = []  # (heading_text, body)
    current_head, current_body = None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if current_head is not None:
                lanes.append((current_head, "\n".join(current_body)))
            current_head = line[3:].strip()
            current_body = []
        elif current_head is not None:
            current_body.append(line)
    if current_head is not None:
        lanes.append((current_head, "\n".join(current_body)))

    for head, body in lanes:
        try:
            attr = None
            for needle, name in _LANE_MAP:
                if needle in head:
                    attr = name
                    break
            if attr is None:
                continue
            if attr == "asks":
                model.asks = _parse_asks(body, head, model.warnings)
            elif attr == "questions":
                model.questions = _parse_questions(body, head, model.warnings)
            elif attr == "inflight":
                model.inflight = _parse_inflight(body, head, model.warnings)
            elif attr == "plans":
                model.plans = _parse_plans(body, head, model.warnings)
            elif attr == "tldr":
                model.tldr = _parse_tldr(body)
            else:
                setattr(model, attr, _parse_bullets(body))
        except Exception as exc:
            model.warnings.append(f"{head}: {exc}")

    return model


def parse_charter(text: str) -> str:
    """Return the `**Goal(s):**` line value, else first `# ` heading remainder,
    else ""."""
    for line in text.splitlines():
        m = re.search(r"\*\*Goal\(s\):\*\*\s*(.+)", line)
        if m:
            return m.group(1).strip()
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


# ---------------------------------------------------------------------------
# Render half (Task 2): BoardModel -> one self-contained board.html
# ---------------------------------------------------------------------------

def esc(value) -> str:
    """HTML-escape any model string (untrusted input) for text or attributes."""
    return html.escape("" if value is None else str(value), quote=True)




# Auto-linking. URLs win over issue refs; both are escaped by segment so no
# unescaped model text ever reaches the output.
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_ISSUE_RE = re.compile(r"(?<![\w/#])#(\d+)\b")
_ANCHOR = '<a href="{href}" target="_blank" rel="noopener noreferrer">{text}</a>'

# canonical in-flight state -> badge CSS modifier
_STATE_BADGE = {
    "To Do": "todo", "In Progress": "progress", "In Review": "review",
    "Blocked": "blocked", "Done": "done",
}


def _linkify_issues(text: str, repo: str) -> str:
    """Escape `text`; when `repo` is known, turn bare #NNN into GitHub links.
    (/issues/NNN resolves for PRs too via GitHub's redirect.)"""
    if not text:
        return ""
    if not repo:
        return esc(text)
    out, i = [], 0
    for m in _ISSUE_RE.finditer(text):
        out.append(esc(text[i:m.start()]))
        n = m.group(1)
        out.append(_ANCHOR.format(
            href=esc("https://github.com/{0}/issues/{1}".format(repo, n)),
            text="#" + esc(n)))
        i = m.end()
    out.append(esc(text[i:]))
    return "".join(out)


def _linkify(text: str, repo: str = "") -> str:
    """Escape `text` and convert bare URLs (and, if `repo` is set, #NNN refs) into
    anchors. Trailing sentence punctuation is kept outside the link."""
    if not text:
        return ""
    out, i = [], 0
    for m in _URL_RE.finditer(text):
        out.append(_linkify_issues(text[i:m.start()], repo))
        url, trail = m.group(0), ""
        while url and url[-1] in ".,;:!?":
            trail = url[-1] + trail
            url = url[:-1]
        out.append(_ANCHOR.format(href=esc(url), text=esc(url)))
        if trail:
            out.append(esc(trail))
        i = m.end()
    out.append(_linkify_issues(text[i:], repo))
    return "".join(out)


def _badge(text: str, cls: str) -> str:
    return '<span class="badge {0}">{1}</span>'.format(cls, esc(text))


def _fields(pairs: list) -> str:
    """Render labeled detail fields. Keys are literal labels (escaped); values are
    already HTML (escaped or linkified upstream)."""
    if not pairs:
        return ""
    rows = "".join(
        '<div class="field"><span class="fk">{0}</span><span class="fv">{1}</span></div>'
        .format(esc(k), v) for k, v in pairs)
    return '<div class="fields">{0}</div>'.format(rows)


def _whatwhy(why: str, repo: str = "") -> str:
    """Prominent 'What & why' lead paragraph for an expanded card (from `why:`).
    Empty → "" so a card without a why: just shows its fields."""
    if not why:
        return ""
    return ('<div class="whatwhy"><div class="ww-label">What &amp; why</div>'
            '<div class="ww-body">{0}</div></div>').format(_linkify(why, repo))


_STYLE = """
  :root{--bg:#0d1017;--well:#171d29;--card:#212838;--ink:#e6e9ef;--dim:#9aa7b8;--line:#2c3648;
        --red:#ff6b6b;--redbg:#241318;--amber:#f5a623;--amberbg:#2a2110;
        --green:#56d38a;--greenbg:#12281c;--blue:#6ca8ff;--bluebg:#142338;
        --greybg:#262f40;--countbg:#48566e;--fire:#ff9166;
        --agedbg:#2e1a17;--ownerbg:#241a3a;--blockborder:#4a5b7a;--stale:#ffd479;
        --violet:#b799ff;
        color-scheme:dark}
  *{box-sizing:border-box;margin:0}
  body{font:14px/1.45 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--ink);padding:14px 20px 18px;min-height:100vh;display:flex;flex-direction:column}
  @media (max-width:640px){body{padding:12px;min-height:0}}
  .head{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
  .head h1{font-size:19px;font-weight:700}
  .pill{font-size:12px;padding:2px 9px;border-radius:10px;background:var(--greybg);color:var(--dim);font-weight:600}
  .pill.ok{background:var(--greenbg);color:var(--green)}
  .goal{color:var(--dim);font-size:13px;margin:2px 0 14px}
  .stale-banner{display:none;background:var(--amberbg);color:var(--stale);font-weight:600;
        border:1px solid var(--amber);border-radius:8px;padding:8px 12px;margin-bottom:16px}
  body.stale .stale-banner{display:block}
  body.stale .head{filter:grayscale(1)}
  body.stale .pill.ok{background:var(--greybg);color:var(--dim)}
  .board{display:grid;grid-template-columns:repeat(5,1fr);grid-auto-rows:1fr;gap:12px;flex:1 1 auto}
  @media (max-width:1180px){.board{grid-template-columns:repeat(3,1fr)}}
  @media (max-width:780px){.board{grid-template-columns:repeat(2,1fr)}}
  @media (max-width:520px){.board{grid-template-columns:1fr;grid-auto-rows:auto}}
  .col{background:var(--well);border-radius:8px;padding:8px;min-height:120px}
  .col h2{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--dim);
        padding:4px 6px 8px;display:flex;align-items:center;gap:6px}
  .col h2 .count{background:var(--countbg);color:#fff;border-radius:9px;padding:0 7px;font-size:11px;font-weight:600;font-variant-numeric:tabular-nums}
  .col.asks{background:var(--redbg);outline:2px solid var(--red)}
  .col.asks h2{color:var(--red)} .col.asks h2 .count{background:var(--red);color:#2a0e0e}
  .col .empty{color:var(--dim);font-size:12px;padding:14px 6px;text-align:center;opacity:.8}
  .card{background:var(--card);border:1px solid var(--line);border-radius:6px;box-shadow:0 1px 2px rgba(0,0,0,.35);
        padding:9px 10px;margin:6px 2px;border-left:3px solid transparent}
  .card .id{font-size:11px;color:var(--dim);font-weight:600}
  .card .t{font-weight:500;margin:2px 0 6px}
  .card .t.q,.ask .q{cursor:pointer}
  .card.aged{border-left-color:var(--fire);background:var(--agedbg)}
  .card.blockedc{border-left-color:var(--blockborder)}
  .blockreason{font-size:12px;color:var(--red);margin-top:5px}
  .ask{background:var(--card);border:1px solid var(--line);border-radius:6px;box-shadow:0 1px 2px rgba(0,0,0,.35);
        padding:9px 10px;margin:6px 2px;border-left:3px solid transparent}
  .ask.aged{border-left-color:var(--fire);background:var(--agedbg)}
  .ask .top{display:flex;justify-content:space-between;font-size:11px;color:var(--dim);margin-bottom:4px;font-weight:600}
  .ask .age{color:var(--red)}
  .ask.aged .age{color:var(--fire)}
  .ask .q{font-weight:500;margin:2px 0 6px}
  .ask .hint{font-size:11.5px;color:var(--dim)}
  .copy{font-size:11px;color:var(--dim);cursor:pointer;user-select:none;opacity:.35;transition:opacity .12s}
  .card:hover .copy,.ask:hover .copy,.card:focus-within .copy,.ask:focus-within .copy{opacity:1}
  .chips{display:flex;gap:5px;flex-wrap:wrap}
  .chip{font-size:10.5px;font-weight:600;padding:1px 7px;border-radius:9px;background:var(--greybg);color:var(--dim);font-variant-numeric:tabular-nums}
  .chip.pr{background:var(--bluebg);color:var(--blue)}
  .chip.merged{background:var(--greenbg);color:var(--green)}
  .chip.age{background:var(--amberbg);color:var(--amber)}
  .chip.owner{background:var(--ownerbg);color:var(--violet)}
  .chip.links{background:var(--greybg);color:var(--dim)}
  .fallback-label{font-size:11px;font-weight:600;color:var(--red);padding:6px 2px 2px}
  .strip{margin-top:14px;flex:none;display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
  @media (max-width:780px){.strip{grid-template-columns:1fr}}
  .panel{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
  .panel h3{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--dim);margin-bottom:6px}
  .mini{list-style:none}
  .mini li{padding:4px 0;border-top:1px solid var(--line);font-size:13px}
  .mini li:first-child{border-top:none}
  .mini li.sub{color:var(--dim)}
  .tag{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:9px;background:var(--greenbg);color:var(--green)}
  .warnings{background:var(--redbg);border:1px solid var(--red);border-radius:8px;padding:12px 16px;margin-top:16px}
  .warnings h3{font-size:13px;color:var(--red);margin-bottom:8px}
  .warnings pre{white-space:pre-wrap;font-size:12px;color:var(--ink);margin:0}
  .reply{display:none;margin-top:8px}
  body.serve .reply.on{display:block}
  .reply textarea{width:100%;min-height:48px;font:13px/1.4 inherit;border:1px solid var(--line);border-radius:6px;padding:6px;background:var(--bg);color:var(--ink)}
  .reply button{margin-top:6px;font-size:12px;padding:3px 12px;border-radius:6px;border:1px solid var(--blue);background:var(--bluebg);color:var(--blue);cursor:pointer}
  .chip.owner{color:var(--violet)}
  /* --- board-level TL;DR strip --- */
  .tldr{background:var(--bluebg);border:1px solid var(--blue);border-left:4px solid var(--blue);
        border-radius:8px;padding:10px 14px;margin:2px 0 14px}
  .tldr h2{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--blue);margin-bottom:6px}
  .tldr ul{margin:0;padding-left:18px}
  .tldr li{font-size:13px;line-height:1.5;padding:1px 0}
  .tldr a{color:var(--blue)}
  /* --- 📬 your-questions inbox (owner's questions; stay until acked) --- */
  .inbox{background:var(--amberbg);border:1px solid var(--amber);border-left:4px solid var(--amber);
        border-radius:8px;padding:10px 14px;margin:2px 0 14px}
  .inbox h2{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--amber);
        margin-bottom:8px;display:flex;align-items:center;gap:6px}
  .inbox h2 .count{background:var(--amber);color:#2a2110;border-radius:9px;padding:0 7px;font-size:11px;font-weight:600;font-variant-numeric:tabular-nums}
  .inbox h2 .sub{color:var(--dim);font-weight:600}
  .inbox .qgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px}
  .inbox .card.unread{border-left:3px solid var(--amber)}
  .inbox .ackhint{font-size:11.5px;color:var(--dim);margin-top:6px}
  .answer{margin-top:8px;padding:10px 12px;background:var(--bg);border-radius:6px;
        font-size:13.5px;line-height:1.6;max-height:60vh;overflow:auto}
  .answer h4{font-size:13px;margin:10px 0 4px;color:var(--amber)}
  .answer h4:first-child{margin-top:0}
  .answer p{margin:0 0 8px} .answer ul,.answer ol{margin:0 0 8px;padding-left:20px}
  .answer code{background:var(--greybg);padding:0 4px;border-radius:4px;font-size:12.5px}
  .answer pre{background:var(--greybg);padding:8px;border-radius:6px;overflow:auto;
        font-size:12px;margin:0 0 8px;white-space:pre}
  .answer a{color:var(--blue)}
  .badge.unread{background:var(--amber);color:#2a2110}
  .badge.working{background:var(--greybg);color:var(--dim)}
  /* --- expandable cards --- */
  .card-head{cursor:pointer;outline:none;border-radius:4px}
  .card-head:focus-visible{box-shadow:0 0 0 2px var(--blue)}
  .card-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
  .grow{flex:1 1 auto}
  .chev{color:var(--dim);font-size:11px;transition:transform .15s ease;flex:none}
  .card.open .chev,.ask.open .chev{transform:rotate(90deg)}
  .card .title,.ask .title{font-weight:500;margin:4px 0 0;overflow:hidden;word-break:break-word;
        display:-webkit-box;-webkit-line-clamp:2;line-clamp:2;-webkit-box-orient:vertical}
  .card.open .title,.ask.open .title{-webkit-line-clamp:unset;line-clamp:unset;overflow:visible}
  .card .title a,.ask .title a,.card-body a,.why a,.blockreason a{color:var(--blue);text-decoration:none}
  .card .title a:hover,.ask .title a:hover,.card-body a:hover{text-decoration:underline}
  .card-body{margin-top:8px;padding-top:8px;border-top:1px solid var(--line)}
  .card-body[hidden]{display:none}
  .badge{font-size:10px;font-weight:700;padding:1px 8px;border-radius:9px;flex:none;
        text-transform:uppercase;letter-spacing:.03em}
  .badge.todo{background:var(--greybg);color:var(--dim)}
  .badge.progress{background:var(--bluebg);color:var(--blue)}
  .badge.review{background:var(--amberbg);color:var(--amber)}
  .badge.blocked{background:var(--redbg);color:var(--red)}
  .badge.done{background:var(--greenbg);color:var(--green)}
  .badge.open{background:var(--red);color:#2a0e0e}
  .badge.aged{background:var(--fire);color:#2a0e0e}
  .fields{display:flex;flex-direction:column;gap:3px}
  .fields .field{display:flex;gap:8px;font-size:12px;line-height:1.4}
  .fields .fk{color:var(--dim);font-weight:600;min-width:70px;flex:none}
  .fields .fv{color:var(--ink);overflow-wrap:anywhere;word-break:break-word}
  .why{margin-top:8px;font-size:12.5px;font-style:italic;color:var(--stale);
        border-left:3px solid var(--amber);padding-left:8px}
  .why-inline{color:var(--stale);font-style:italic}
  /* prominent "What & why" lead paragraph at the top of an expanded card */
  .whatwhy{margin:0 0 10px;background:var(--bluebg);border-left:3px solid var(--blue);
        border-radius:6px;padding:8px 10px}
  .whatwhy .ww-label{font-size:10px;font-weight:700;text-transform:uppercase;
        letter-spacing:.04em;color:var(--blue);margin-bottom:3px}
  .whatwhy .ww-body{font-size:13px;line-height:1.5;color:var(--ink)}
  .whatwhy a{color:var(--blue)}
"""

_COPY_JS = """
function copyRef(id, t){
  var s = 're ' + id + ' ("' + t + '"): ';
  var flashed = false;
  function flash(){
    if(flashed) return; flashed = true;
    var el = document.getElementById('copy-' + id);
    if(!el) return;
    var old = el.textContent; el.textContent = 'copied ✓';
    setTimeout(function(){ el.textContent = old; }, 1200);
  }
  function fallback(){
    var ta = document.createElement('textarea');
    ta.value = s; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.focus(); ta.select();
    try{ document.execCommand('copy'); }catch(e){}
    document.body.removeChild(ta); flash();
  }
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(s).then(flash, fallback);
  } else { fallback(); }
}
"""

_BIND_JS = """
(function(){
  var els = document.querySelectorAll('.copy[data-ref]');
  for(var i=0;i<els.length;i++){
    (function(el){
      function fire(ev){
        ev.stopPropagation();
        copyRef(el.getAttribute('data-ref'), el.getAttribute('data-title'));
      }
      el.addEventListener('click', fire);
      el.addEventListener('keydown', function(ev){
        if(ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar'){ ev.preventDefault(); fire(ev); }
      });
    })(els[i]);
  }
})();
"""

# Click / keyboard toggle for expandable cards. Open-state is persisted in
# sessionStorage (per tab) and restored on load, so an expanded card SURVIVES the
# 5s auto-refresh in both static and serve modes. Clicks on a link or the copy
# control never toggle.
_TOGGLE_JS = """
(function(){
  var KEY = 'tlb-open-cards';
  function load(){ try{ return JSON.parse(sessionStorage.getItem(KEY)) || []; }catch(e){ return []; } }
  function save(a){ try{ sessionStorage.setItem(KEY, JSON.stringify(a)); }catch(e){} }
  var cards = document.querySelectorAll('.card[data-card-key], .ask[data-card-key]');
  var present = {};
  for(var i=0;i<cards.length;i++){ present[cards[i].getAttribute('data-card-key')] = 1; }
  var open = load().filter(function(k){ return present[k]; });
  function setOpen(card, isOpen){
    var key = card.getAttribute('data-card-key');
    var head = card.querySelector('[data-toggle]');
    var body = card.querySelector('.card-body');
    card.classList.toggle('open', isOpen);
    if(head){ head.setAttribute('aria-expanded', isOpen ? 'true' : 'false'); }
    if(body){ if(isOpen){ body.removeAttribute('hidden'); } else { body.setAttribute('hidden', ''); } }
    var j = open.indexOf(key);
    if(isOpen && j < 0){ open.push(key); }
    if(!isOpen && j >= 0){ open.splice(j, 1); }
    save(open);
  }
  for(var i=0;i<cards.length;i++){
    (function(card){
      var head = card.querySelector('[data-toggle]');
      if(!head){ return; }
      function toggle(){ setOpen(card, !card.classList.contains('open')); }
      head.addEventListener('click', function(ev){
        if(ev.target.closest && (ev.target.closest('a') || ev.target.closest('.copy'))){ return; }
        toggle();
      });
      head.addEventListener('keydown', function(ev){
        if(ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar'){ ev.preventDefault(); toggle(); }
      });
      if(open.indexOf(card.getAttribute('data-card-key')) >= 0){ setOpen(card, true); }
    })(cards[i]);
  }
  save(open);
})();
"""

_STALE_JS = """
(function(){
  var el = document.getElementById('freshness');
  if(!el) return;
  var t0 = new Date(el.getAttribute('data-rendered-at')).getTime();
  function tick(){
    var s = Math.round((Date.now() - t0) / 1000);
    var txt = s < 60 ? ('updated ' + s + 's ago')
                     : ('updated ' + Math.floor(s / 60) + 'm ago');
    el.textContent = '● ' + txt;
    if(s > 600){ document.body.classList.add('stale'); }
  }
  tick(); setInterval(tick, 1000);
})();
"""


# Serve-mode JS. Deliberately static: SERVE_URL/NONCE come from HTML-escaped
# data-* attributes on <body> (see render_html), never from string interpolation
# into this source.
_SERVE_JS = """
var SERVE_URL = document.body.getAttribute('data-serve-url');
var NONCE = document.body.getAttribute('data-nonce') || '';
fetch(SERVE_URL + '/ping').then(function(r){
  if(r.ok){ document.querySelectorAll('.reply').forEach(function(f){ f.classList.add('on'); }); }
}).catch(function(){});
function sendReply(ev){
  ev.preventDefault();
  var form = ev.currentTarget;
  var id = form.getAttribute('data-ref');
  var ta = form.querySelector('textarea');
  var title = form.getAttribute('data-title') || '';
  fetch(SERVE_URL + '/reply', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id:id, title:title, body:ta.value, nonce:NONCE})})
    .then(function(r){ form.querySelector('button').textContent = r.ok ? 'sent ✓' : 'failed'; })
    .catch(function(){ form.querySelector('button').textContent = 'failed'; });
  return false;
}
document.querySelectorAll('form.reply[data-ref]').forEach(function(f){
  f.addEventListener('submit', sendReply); });
function busy(){
  var tas = document.querySelectorAll('.reply textarea');
  for(var i=0;i<tas.length;i++){ if(tas[i] === document.activeElement || tas[i].value) return true; }
  return false;
}
setInterval(function(){ if(!busy()) location.reload(); }, 5000);
"""


def _chip(text: str, cls: str = "") -> str:
    kind = ("chip " + cls) if cls else "chip"
    return '<span class="{0}">{1}</span>'.format(kind, esc(text))


def _copy_ctl(ref: str, title_txt: str) -> str:
    """The always-on click-to-copy control (copies `re <id> ("<title>"): `).
    Its own click/keydown stops propagation so it never toggles the card."""
    return ('<span class="copy" id="copy-{ref}" data-ref="{ref}" data-title="{t}" '
            'role="button" tabindex="0" title="copy reply ref" '
            'aria-label="copy reply reference">\U0001f4cb</span>').format(ref=ref, t=title_txt)


def _card_head(key: str, ref: str, badge_html: str, chips: list,
               title_html: str, copy_html: str) -> str:
    """Shared collapsed header: id + state/aged badge + chips + copy + chevron,
    with the (CSS-clamped) title below. The whole header is the toggle target."""
    return (
        '<div class="card-head" data-toggle role="button" tabindex="0" '
        'aria-expanded="false" aria-controls="b-{key}">'
        '<div class="card-top"><span class="id">{ref}</span>{badge}'
        '<span class="grow"></span>{chips}{copy}'
        '<span class="chev" aria-hidden="true">▸</span></div>'
        '<div class="title">{title}</div></div>'
    ).format(key=key, ref=ref, badge=badge_html, chips="".join(chips),
             copy=copy_html, title=title_html)


def _ask_card(a: Ask, repo: str = "") -> str:
    key = esc("ask-" + a.id)
    cls = "ask aged" if a.aged else "ask"
    ref = esc(a.id)
    title_txt = esc(a.text)
    badge = _badge("\U0001f525 AGED", "aged") if a.aged else _badge("OPEN", "open")
    chips = []
    if a.for_task.strip():
        chips.append(_chip("for " + a.for_task.strip()))
    if a.age.strip():
        chips.append(_chip("age " + a.age.strip(), "age"))
    head = _card_head(key, ref, badge, chips, _linkify(a.text, repo),
                      _copy_ctl(ref, title_txt))
    fields = []
    if a.opened.strip():
        fields.append(("Opened", esc(a.opened.strip())))
    if a.age.strip():
        fields.append(("Age", esc(a.age.strip())))
    if a.waiting_on.strip():
        fields.append(("Waiting on", esc(a.waiting_on.strip())))
    if a.for_task.strip():
        fields.append(("For task", _linkify(a.for_task.strip(), repo)))
    body = '<div class="card-body" id="b-{key}" hidden>{ww}{fields}</div>'.format(
        key=key, ww=_whatwhy(a.why, repo), fields=_fields(fields))
    reply = (
        '<form class="reply" id="reply-{id}" data-ref="{id}" data-title="{title}">'
        '<textarea placeholder="reply to {id}…"></textarea>'
        '<button type="submit">send →</button></form>'
    ).format(id=ref, title=title_txt)
    return '<div class="{cls}" data-card-key="{key}">{head}{body}{reply}</div>'.format(
        cls=cls, key=key, head=head, body=body, reply=reply)


# An answer reference the board may inline: `answers/<name>.md`, nothing else
# (no subdirs, no `..`), resolved under <room>/answers/. Capped so a runaway
# report can't bloat the board.
_ANSWER_REF_RE = re.compile(r"(?<![\w/.-])answers/([A-Za-z0-9._-]+\.md)\b")
_ANSWER_MAX_BYTES = 64 * 1024


def _open_regular(name, *, dir_fd=None, nofollow=False):
    """Open `name` read-only and return (fd, fstat) only for a REGULAR file, else None.
    O_NONBLOCK means a FIFO planted in its place can't hang the renderer (or the Stop
    hook); checking the type on the open descriptor leaves no check-then-open gap."""
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    if nofollow:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except (OSError, NotImplementedError):
        return None
    try:
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        return None
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return None
    return fd, st


def _read_fd(fd, limit=None) -> bytes:
    with os.fdopen(fd, "rb") as f:  # closes fd
        return f.read() if limit is None else f.read(limit)


def load_answers(room: Path, questions: list) -> dict:
    """Map question id -> answer-file text for answered questions whose answer
    column names `answers/<file>.md` inside the room. Missing/unsafe → skipped.

    The files are opened relative to a handle on <room>/answers (opened without
    following a symlink), and each must be a regular, non-symlink, single-link file:
    a symlinked answers/ folder, a symlinked file, or a hard link to something outside
    the room is never inlined into board.html."""
    out = {}
    wanted = []
    for q in questions:
        m = _ANSWER_REF_RE.search(q.answer) if q.answered else None
        if m:
            wanted.append((q, m.group(1)))
    if not wanted:
        return out
    dir_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0))
    try:
        dfd = os.open(room / "answers", dir_flags)
    except (OSError, NotImplementedError):
        return out  # no answers/ folder (or it is a symlink): nothing to inline
    try:
        for q, name in wanted:
            opened = _open_regular(name, dir_fd=dfd, nofollow=True)
            if not opened:
                continue
            fd, st = opened
            if st.st_nlink != 1:  # a hard link can alias a file outside the room
                os.close(fd)
                continue
            try:
                data = _read_fd(fd, _ANSWER_MAX_BYTES)  # never load more than the cap
            except OSError:
                continue  # unreadable: skip it, still write the board
            text = data.decode("utf-8", errors="replace")
            if st.st_size > _ANSWER_MAX_BYTES:
                text += "\n\n… (truncated — open the file for the rest)"
            out[q.id] = text
    finally:
        os.close(dfd)
    return out


_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _bold_and_link(text: str, repo: str) -> str:
    """**bold** spans are split out BEFORE linkifying, so the closing `**` can't
    be swallowed into a URL, and each side is escaped by _linkify."""
    out, i = [], 0
    for m in _BOLD_RE.finditer(text):
        out.append(_linkify(text[i:m.start()], repo))
        out.append("<strong>{0}</strong>".format(_linkify(m.group(1), repo)))
        i = m.end()
    out.append(_linkify(text[i:], repo))
    return "".join(out)


def _md_inline(text: str, repo: str) -> str:
    """Escape-first inline Markdown: `code`, **bold**, bare URLs and #NNN."""
    out, i = [], 0
    for m in _CODE_SPAN_RE.finditer(text):
        out.append(_bold_and_link(text[i:m.start()], repo))
        out.append("<code>{0}</code>".format(esc(m.group(1))))
        i = m.end()
    out.append(_bold_and_link(text[i:], repo))
    return "".join(out)


def md_to_html(text: str, repo: str = "") -> str:
    """A deliberately small Markdown subset for answer files: headings, bullet
    and numbered lists, fenced code, paragraphs. Every character of input is
    escaped before any tag is emitted, so the output is safe to inline."""
    html_out, para, items, list_tag, code = [], [], [], "", None

    def flush():
        nonlocal para, items, list_tag
        if para:
            html_out.append("<p>{0}</p>".format(_md_inline(" ".join(para), repo)))
            para = []
        if items:
            html_out.append("<{0}>{1}</{0}>".format(
                list_tag, "".join("<li>{0}</li>".format(_md_inline(x, repo)) for x in items)))
            items, list_tag = [], ""

    for raw in text.splitlines():
        line = raw.rstrip()
        if code is not None:
            if line.strip().startswith("```"):
                html_out.append("<pre>{0}</pre>".format(esc("\n".join(code))))
                code = None
            else:
                code.append(raw)
            continue
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            code = []
            continue
        if not stripped:
            flush()
            continue
        h = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if h:
            flush()
            html_out.append("<h4>{0}</h4>".format(_md_inline(h.group(2), repo)))
            continue
        b = re.match(r"^(?:[-*]\s+|(\d+)[.)]\s+)(.*)$", stripped)
        if b:
            tag = "ol" if b.group(1) else "ul"
            if para or (items and tag != list_tag):
                flush()
            list_tag = tag
            items.append(b.group(2))
            continue
        if items:
            flush()
        para.append(stripped)
    if code is not None:
        html_out.append("<pre>{0}</pre>".format(esc("\n".join(code))))
    flush()
    return "".join(html_out)


def _question_card(q: Question, repo: str = "", answer_md: str = "") -> str:
    key = esc("q-" + q.id)
    ref = esc(q.id)
    title_txt = esc(q.text)
    badge = (_badge("\U0001f4ec ANSWERED · unread", "unread") if q.answered
             else _badge("working", "working"))
    chips = []
    if q.age.strip():
        chips.append(_chip("age " + q.age.strip(), "age"))
    head = _card_head(key, ref, badge, chips, _linkify(q.text, repo),
                      _copy_ctl(ref, title_txt))
    fields = []
    if q.asked.strip():
        fields.append(("Asked", esc(q.asked.strip())))
    if q.answer.strip() and q.answer.strip() not in ("—", "-"):
        fields.append(("Answer", _linkify(q.answer.strip(), repo)))
    if q.age.strip():
        fields.append(("Age", esc(q.age.strip())))
    hint = ('<div class="ackhint">read it, then tell the lead: <code>ack {0}</code></div>'
            .format(ref) if q.answered else "")
    answer_html = ('<div class="answer">{0}</div>'.format(md_to_html(answer_md, repo))
                   if answer_md.strip() else "")
    body = '<div class="card-body" id="b-{key}" hidden>{ww}{fields}{answer}{hint}</div>'.format(
        key=key, ww=_whatwhy(q.why, repo), fields=_fields(fields), answer=answer_html, hint=hint)
    cls = "card unread" if q.answered else "card"
    return '<div class="{cls}" data-card-key="{key}">{head}{body}</div>'.format(
        cls=cls, key=key, head=head, body=body)


def _inbox_strip(questions: list, repo: str = "", answers: dict | None = None) -> str:
    """📬 Your questions: answered-but-unacked first (loudest), then in-progress.
    Empty list → "" so boards without the lane render exactly as before."""
    if not questions:
        return ""
    ordered = sorted(questions, key=lambda q: 0 if q.answered else 1)
    unread = sum(1 for q in questions if q.answered)
    working = len(questions) - unread
    return ('<div class="inbox"><h2>\U0001f4ec Your questions — unread answers '
            '<span class="count">{u}</span><span class="sub">· {w} in progress</span></h2>'
            '<div class="qgrid">{cards}</div></div>\n').format(
        u=unread, w=working,
        cards="".join(_question_card(q, repo, (answers or {}).get(q.id, "")) for q in ordered))


def unread_line(model: BoardModel) -> str:
    """One-line reminder of answered-but-unacked questions, or "" when none.
    The deterministic hook surface: `render_board.py --unread`."""
    ids = [q.id for q in model.questions if q.answered]
    if not ids:
        return ""
    return "\U0001f4ec {0} unread answer{1}: {2} — read, then `ack <id>`".format(
        len(ids), "" if len(ids) == 1 else "s", ", ".join(ids))


def _blocked_reason_for(task_id: str, blocked: list) -> str:
    """Return the model.blocked entry that references `task_id` (with the leading
    "<id> — " stripped), else "". Matches on a word boundary so T9 != T90."""
    for line in blocked:
        if re.match(re.escape(task_id) + r"\b", line):
            return re.sub(r"^" + re.escape(task_id) + r"\s*[—-]\s*", "", line).strip()
    return ""


def _task_card(r: TaskRow, repo: str = "", blocked_reason: str = "") -> str:
    key = esc("task-" + r.id)
    ref = esc(r.id)
    task_txt = esc(r.task)
    state = r.state.strip()
    badge = _badge(state or "—", _STATE_BADGE.get(state, "todo"))
    pr = r.pr_state.strip()
    chips = []
    if r.owner.strip():
        chips.append(_chip(r.owner.strip(), "owner"))
    if r.age.strip():
        chips.append(_chip("age " + r.age.strip(), "age"))
    if pr and pr not in ("—", "-"):
        short = pr.split("·")[0].strip()
        if len(short) > 40:
            short = short[:39].rstrip() + "…"
        chips.append(_chip(short, "merged" if "MERGED" in pr else "pr"))
    head = _card_head(key, ref, badge, chips, _linkify(r.task, repo),
                      _copy_ctl(ref, task_txt))
    fields = []
    if r.owner.strip():
        fields.append(("Owner", esc(r.owner.strip())))
    if state:
        fields.append(("State", esc(state)))
    if pr and pr not in ("—", "-"):
        fields.append(("PR", _linkify(pr, repo)))
    if r.age.strip():
        fields.append(("Age", esc(r.age.strip())))
    if r.links.strip():
        fields.append(("Links", _linkify(r.links.strip(), repo)))
    block = ('<div class="blockreason">⚫ {0}</div>'.format(_linkify(blocked_reason, repo))
             if blocked_reason else "")
    cls = "card blockedc" if blocked_reason else "card"
    body = '<div class="card-body" id="b-{key}" hidden>{ww}{fields}{block}</div>'.format(
        key=key, ww=_whatwhy(r.why, repo), fields=_fields(fields), block=block)
    return '<div class="{cls}" data-card-key="{key}">{head}{body}</div>'.format(
        cls=cls, key=key, head=head, body=body)


def _done_card(item: str, repo: str = "") -> str:
    main, why = _split_why(item)
    why_html = ('<div class="why">\U0001f4a1 {0}</div>'.format(_linkify(why, repo))
                if why else "")
    m = re.search(r"(MERGED[^—]*)$", main)
    if m:
        head = main[: m.start()].rstrip(" —")
        return (
            '<div class="card"><div class="t">{head}</div>'
            '<div class="chips"><span class="chip merged">{tag}</span></div>{why}</div>'
        ).format(head=_linkify(head, repo), tag=esc(m.group(1).strip()), why=why_html)
    return '<div class="card"><div class="t">{0}</div>{1}</div>'.format(
        _linkify(main, repo), why_html)


def _column(title: str, count, cards_html: str, extra_cls: str = "") -> str:
    cls = ("col " + extra_cls) if extra_cls else "col"
    badge = '<span class="count">{0}</span>'.format(count) if count is not None else ""
    body = cards_html or '<div class="empty">Nothing here</div>'
    return '<div class="{cls}"><h2>{title} {badge}</h2>{body}</div>'.format(
        cls=cls, title=title, badge=badge, body=body)


def _mini_list(items: list, repo: str = "") -> str:
    if not items:
        return '<ul class="mini"><li class="sub">none</li></ul>'
    out = []
    for x in items:
        main, why = _split_why(x)
        li = _linkify(main, repo)
        if why:
            li += ' <em class="why-inline">why: {0}</em>'.format(_linkify(why, repo))
        out.append("<li>{0}</li>".format(li))
    return '<ul class="mini">{0}</ul>'.format("".join(out))


def _tldr_strip(items: list, repo: str = "") -> str:
    """Optional board-level TL;DR strip. Empty list → "" (backward compatible)."""
    if not items:
        return ""
    lis = "".join("<li>{0}</li>".format(_linkify(x, repo)) for x in items)
    return ('<div class="tldr"><h2>✨ TL;DR — what we did &amp; why</h2>'
            '<ul>{0}</ul></div>').format(lis)


def render_html(model: BoardModel, goal: str, serve_url: str | None = None,
                nonce: str | None = None,
                now: datetime.datetime | None = None,
                answers: dict | None = None) -> str:
    now = now or datetime.datetime.now()
    serve = serve_url is not None
    rendered_at = now.isoformat()

    refresh_meta = "" if serve else '<meta http-equiv="refresh" content="5">'
    body_cls = "serve" if serve else ""

    title = esc(model.title) or "team-leader board"
    wip = esc(model.wip) or "?"
    freshness = "auto-refresh 5s" if not serve else "reactive"

    # 🔴 Needs You: the asks column. Aged asks stable-sort to the top (STATE.md
    # order preserved within the aged and non-aged groups); each carries the fire
    # modifier already.
    repo = model.repo
    asks_sorted = sorted(model.asks, key=lambda a: 0 if a.aged else 1)
    asks_html = "".join(_ask_card(a, repo) for a in asks_sorted)

    # Fan the in-flight rows into the kanban columns by (canonical) state.
    known_states = ("To Do", "In Progress", "In Review", "Blocked", "Done")

    def _in_state(*states):
        return [r for r in model.inflight if r.state.strip() in states]

    todo = _in_state("To Do")
    progress = _in_state("In Progress")
    review_blocked = _in_state("In Review", "Blocked")
    done_rows = _in_state("Done")
    # Never drop a task: any row whose state is not one of the canonical literals
    # still renders, in the In Review / Blocked column under a fallback grouping.
    unknown = [r for r in model.inflight if r.state.strip() not in known_states]

    todo_html = "".join(_task_card(r, repo) for r in todo)
    progress_html = "".join(_task_card(r, repo) for r in progress)
    review_html = "".join(
        _task_card(r, repo, _blocked_reason_for(r.id, model.blocked)
                   if r.state.strip() == "Blocked" else "")
        for r in review_blocked
    )
    if unknown:
        review_html += '<div class="fallback-label">⚠ unrecognized state</div>'
        review_html += "".join(_task_card(r, repo) for r in unknown)
    review_count = len(review_blocked) + len(unknown)

    # A done bullet naming a task id wins over an in-flight Done row for the same
    # id: render the bullet only, and count from the deduped set.
    def _done_referenced(row: TaskRow) -> bool:
        return any(re.search(r"\b" + re.escape(row.id) + r"\b", b) for b in model.done)

    done_cards = [r for r in done_rows if not _done_referenced(r)]
    done_html = ("".join(_task_card(r, repo) for r in done_cards)
                 + "".join(_done_card(x, repo) for x in model.done))
    done_n = len(done_cards) + len(model.done)

    board_html = (
        _column("\U0001f534 Needs You", len(model.asks), asks_html, "asks")
        + _column("To Do", len(todo), todo_html)
        + _column("In Progress", len(progress), progress_html)
        + _column("In Review / Blocked", review_count, review_html)
        + _column("\U0001f7e2 Done", done_n, done_html)
    )

    warnings_html = ""
    if model.warnings:
        joined = "\n".join(model.warnings)
        warnings_html = (
            '<div class="warnings"><h3>⚠ parse warnings '
            "(STATE.md lanes that did not parse)</h3><pre>{0}</pre></div>"
        ).format(esc(joined))

    # Serve mode: SERVE_URL/NONCE ride as HTML-escaped data-* attributes on
    # <body>; the script block itself is fully static and reads them via
    # getAttribute (the parser entity-decodes attribute values, so URLs with &
    # round-trip intact). No dynamic value is ever interpolated into JS source.
    serve_js = _SERVE_JS if serve else ""
    serve_attrs = (
        ' data-serve-url="{0}" data-nonce="{1}"'.format(esc(serve_url), esc(nonce or ""))
        if serve else ""
    )

    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        '<meta charset="utf-8">\n{refresh}\n'
        "<title>{title} · cycle {cycle}</title>\n"
        "<style>{style}</style>\n</head>\n"
        '<body class="{body_cls}"{serve_attrs}>\n'
        '<div class="stale-banner">⚠ board may be stale — lead not updating</div>\n'
        '<div class="head">\n'
        "<h1>\U0001f9ed {title}</h1>\n"
        '<span class="pill">cycle {cycle}</span>'
        '<span class="pill">WIP {wip}</span>\n'
        '<span class="pill ok" id="freshness" data-rendered-at="{rendered_at}">'
        "● updated 0s ago · {freshness}</span>\n"
        "</div>\n"
        '<div class="goal">{goal}</div>\n'
        '{tldr}\n'
        '{inbox}'
        '<div class="board">{board}</div>\n'
        '<div class="strip">\n'
        '<div class="panel"><h3>⚪ Backlog — next up</h3>{backlog}</div>\n'
        '<div class="panel"><h3>✅ Recently closed</h3>{closed}</div>\n'
        '<div class="panel"><h3>◌ Capability gaps this cycle</h3>{gaps}</div>\n'
        '<div class="panel"><h3>🎯 Goals &amp; plans</h3>{plans}</div>\n'
        "</div>\n"
        "{warnings}\n"
        '<script class="stale-guard">{stale_js}</script>\n'
        "<script>{copy_js}{bind_js}{toggle_js}{serve_js}</script>\n"
        "</body>\n</html>\n"
    ).format(
        refresh=refresh_meta, title=title, cycle=esc(model.cycle), style=_STYLE,
        body_cls=body_cls, serve_attrs=serve_attrs, wip=wip,
        rendered_at=esc(rendered_at), freshness=freshness,
        goal=esc(goal), tldr=_tldr_strip(model.tldr, repo),
        inbox=_inbox_strip(model.questions, repo, answers), board=board_html,
        backlog=_mini_list(model.backlog, repo), closed=_mini_list(model.closed, repo),
        gaps=_mini_list(model.gaps, repo), plans=_mini_list(model.plans, repo), warnings=warnings_html,
        stale_js=_STALE_JS, copy_js=_COPY_JS, bind_js=_BIND_JS,
        toggle_js=_TOGGLE_JS, serve_js=serve_js,
    )


# ---------------------------------------------------------------------------
# CLI (Task 2)
# ---------------------------------------------------------------------------

def find_room(start: Path, explicit: str | None) -> Path:
    """Locate the team-room directory. `explicit` wins; else try docs/team-room
    then .claude/team-lead under `start`. Raises SystemExit(2) if none found."""
    if explicit:
        p = Path(explicit)
        if p.is_dir():
            return p
        print("no team-room at --room path: {0}".format(p), file=sys.stderr)
        raise SystemExit(2)
    candidates = [start / "docs" / "team-room", start / ".claude" / "team-lead"]
    for cand in candidates:
        if cand.is_dir():
            return cand
    print(
        "no team-room found (looked for {0} and {1})".format(
            candidates[0], candidates[1]
        ),
        file=sys.stderr,
    )
    raise SystemExit(2)


def _read_if_exists(path: Path) -> str:
    """Text of a regular file, or "". Follows symlinks (a room may symlink STATE.md),
    never blocks on a FIFO, and decodes leniently: one stray non-UTF-8 byte written by
    an agent must not stop the board (or the --unread hook) from working."""
    opened = _open_regular(path)
    if not opened:
        return ""
    try:
        data = _read_fd(opened[0])
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(
        description="Render a team-room STATE.md/charter.md into board.html."
    )
    parser.add_argument("--room", default=None, help="team-room directory")
    parser.add_argument("--serve-url", default=None,
                        help="reactive mode: base URL of the board reply server")
    parser.add_argument("--nonce-file", default=None,
                        help="serve mode: path to the per-run nonce "
                             "(default: <room>/board-nonce)")
    parser.add_argument("--out", default=None, help="output path (default: <room>/board.html)")
    parser.add_argument("--state", default="STATE.md", help="board file in the room (default: STATE.md)")
    parser.add_argument("--unread", action="store_true",
                        help="print the one-line unread-answers reminder (nothing if "
                             "none) and exit without rendering — for a Stop hook")
    args = parser.parse_args(argv)

    room = find_room(Path.cwd(), args.room)
    if args.unread:
        line = unread_line(parse_state(_read_if_exists(room / args.state)))
        if line:
            print(line)
        return 0
    # One render at a time: an older render must not os.replace over a newer one. The lock
    # covers the STATE.md read through the replace; nothing else is locked while it is held.
    try:
        with _render_lock(room, float(os.environ.get("REP_KIT_RENDER_LOCK_WAIT", "10"))):
            return _render(args, room)
    except _Busy:
        print("refused: another render holds <room>/render.lock; retry in a moment", file=sys.stderr)
        return 1


class _Busy(Exception):
    pass


@contextlib.contextmanager
def _render_lock(room: Path, wait: float):
    """flock on <room>/render.lock (own copy: the pi harness ships no manager_ctl.py)."""
    if fcntl is None:
        yield
        return
    fd = os.open(str(room / "render.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise _Busy()
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _render(args, room: Path) -> int:
    state_text = _read_if_exists(room / args.state)
    model = parse_state(state_text)
    goal = parse_charter(_read_if_exists(room / "charter.md"))

    # Repo priority for #NNN links: `> repo:` policy line wins (already set by
    # parse_state); otherwise fill from the room's git remote before falling back
    # to any single github URL in the file (the parse_state default).
    if not _repo_from_policy(state_text):
        git_repo = _repo_from_git(room)
        if git_repo:
            model.repo = git_repo

    nonce = None
    if args.serve_url:
        nonce_path = Path(args.nonce_file) if args.nonce_file else room / "board-nonce"
        if nonce_path.exists():
            nonce = _read_if_exists(nonce_path).strip()

    out = Path(args.out) if args.out else room / "board.html"
    if out.is_symlink() or room.is_symlink():  # never write through a link (same rule as manager_ctl.room_file)
        print(f"refused: {out} is a symlink", file=sys.stderr)
        return 1
    answers = load_answers(room, model.questions)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    tmp.write_text(render_html(model, goal, serve_url=args.serve_url, nonce=nonce,
                               answers=answers),
                   encoding="utf-8")
    os.replace(tmp, out)
    print(str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

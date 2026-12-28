#!/usr/bin/env python3
"""rep-kit plan ledger: goals -> plans -> steps, append-only, replayed (design Q381 slice 2).

`<room>/plans.jsonl` is an append-only event log; this script is its only writer and state is
replayed from it, never edited in place. One JSON object per line (at most 4 KiB):

  {t, kind, id, by, note, fields...}    t = UTC stamped by the script, never typed by the model

Ids: goals `G<n>`, plans `G<n>.P<m>`, steps `G<n>.P<m>.S<k>`, allocated under flock on
`<room>/plans.lock`. Malformed lines are skipped and counted.

Checks on a step or a goal's done_when are typed, and run without a shell, with a 60 s timeout:
  file:<room-relative path>      the file exists inside the room
  pr:<owner/repo>#<n> merged     `gh pr view` says MERGED
  wait:<waits.md id> done        the id is gone from waits.md (it had to exist when added)
  gh:<argv>                      a read-only gh query (view/list/checks/status/diff, GET api,
                                 search) whose exit code is the answer
  attest                         closed by hand; the evidence must carry a link
Anything that is not a pass (fail, timeout, gh missing) is UNVERIFIED, never "not done".

After every event the script rewrites the generated lane of the board (<room>/<--state>, between
`<!-- plans:start -->` and `<!-- plans:end -->`, under 🔴 OPEN ASKS, keeping the file's mtime)
and writes the read-only export `<export dir>/<agent_id>.json` atomically (default dir
`$HOME/.agent-status/plans`, override with --export-dir or REP_KIT_PLANS_DIR). `key` in the export
is the footer mod's store key (the session name; defaults to agent_id).

CLI (python3 plan_ledger.py --room <room> [--state STATE.md] [--agent-id ID] [--key K] <verb>):
  goal add --title T --horizon short|long --owner O --due D [--done-when CHECK] [--source S]
  goal activate|drop <G> [--by "<dev's words, date>"]    (--by required on a long goal)
  goal done <G> [--evidence E]
  plan add <G> [--max-touches 15] [--budget 4] [--pace firing|routine|daily] [--no-report-only]
  plan activate <P> [--by ...]   (closes the goal's other active plan: a re-plan)
  plan drop <P>
  step add <P> --title T --owner me|worker:<id>|person:<name>|lane:<agent> --next N --due D --check C
  move <S> --did "<what changed>"            a touch: satisfies pace, is not progress
  done <S> [--evidence E]                    typed check must pass; attest needs a link
  block <S> --wait <waits.md id> | --ask <🔴 id>
  hold <S> --until <UTC> --why W             capped at 5 working days
  flag <S> --ask <🔴 id>
  check [--step S]       run current steps' checks; a pass writes `done` with the observed evidence
  status [--goal G] [--json]
  sync                   rewrite the lane and the export without an event
Every event verb takes --note. Exit 0 ok, 1 sync could not refresh the lane or export, 2 refused,
3 check not passed (UNVERIFIED).

Stdlib only; reuses manager_hook.Room (O_NOFOLLOW reads) and, lazily, manager_ctl's ledger and
calendar readers. Set REP_KIT_HOOK_NOW (ISO 8601) to pin "now" in tests.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _load_sibling(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mh = _load_sibling("rep_kit_manager_hook", "manager_hook.py")
Room, SymlinkRefused, BadFile = mh.Room, mh.SymlinkRefused, mh.BadFile
_CTL = None


def _ctl():
    """manager_ctl, loaded on first use (a module-level load would recurse once ctl loads us)."""
    global _CTL
    if _CTL is None:
        _CTL = _load_sibling("rep_kit_manager_ctl_pl", "manager_ctl.py")
    return _CTL


LEDGER, LOCK = "plans.jsonl", "plans.lock"
BOARD_LOCK = "board.lock"  # shared with manager_ctl._board_row: both rewrite STATE.md, whole read-modify-replace under it
FENCE_START, FENCE_END = "<!-- plans:start -->", "<!-- plans:end -->"
LANE_HEAD = "## 🎯 GOALS & PLANS"
EVENT_CAP, NOTE_CAP, EVIDENCE_CAP = 4096, 300, 1500
CHECK_TIMEOUT, LOCK_WAIT, HOLD_DAYS, STALL_DAYS, STALL_SWEEPS = 60, 3.0, 5, 2, 12
CONTRACT_DEFAULTS = {"type": "goal", "max_touches": 15, "budget": 4, "pace": "routine", "report_only": True}
PACES = ("firing", "routine", "daily")
_READ_CAP = 64 * 1024 * 1024
_ID = re.compile(r"G\d+(?:\.P\d+(?:\.S\d+)?)?")
_OWNER = re.compile(r"me|(?:worker|person|lane):[\w .@-]{1,60}")
_LINK = re.compile(r"https?://\S+|[\w.-]+/[\w.-]+#\d+|\b[\w./-]+\.md\b")
_GH_READ = {"view", "list", "checks", "status", "diff"}
_GH_GROUPS = {"pr", "issue", "run", "release", "repo", "workflow"}
_GH_WRITE_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")


class LedgerError(Exception):
    """A verb was refused."""


# ---- time ------------------------------------------------------------------

def utc_now() -> dt.datetime:
    return mh._utc_now()


def _ts(now: dt.datetime) -> str:
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def parse_due(text: str) -> str:
    """`YYYY-MM-DD` (end of that UTC day) or `YYYY-MM-DD HH:MM` UTC -> ISO stamp."""
    text = (text or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return _ts(dt.datetime.strptime(text, "%Y-%m-%d").replace(
                hour=23, minute=59, tzinfo=dt.timezone.utc))
        return _ts(mh._parse_time(text))
    except ValueError:
        raise LedgerError(f"time {text!r} is not YYYY-MM-DD or 'YYYY-MM-DD HH:MM' (UTC)") from None


def _workdays(room) -> set:
    try:
        cal = json.loads(room.read("watch.json", 1 << 20)).get("calendar", {})
        return _ctl().workdays(cal.get("days", "mon-fri"))
    except Exception:  # no or broken watch.json: the default calendar
        return {"mon", "tue", "wed", "thu", "fri"}


def working_days(days: set, a: dt.datetime, b: dt.datetime) -> int:
    """Work dates d with a.date() < d <= b.date() (0 when b <= a)."""
    names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    d, n = a.date(), 0
    while d < b.date():
        d += dt.timedelta(days=1)
        n += names[d.weekday()] in days
    return n


def add_working_days(days: set, t: dt.datetime, n: int) -> dt.datetime:
    names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    d = t
    while n > 0 and days:
        d += dt.timedelta(days=1)
        n -= names[d.weekday()] in days
    return d.replace(hour=23, minute=59, second=0, microsecond=0)


# ---- room files: events, board, waits --------------------------------------

def open_room(path) -> "Room":
    return Room(Path(path))


class _Locked:
    def __init__(self, room, name: str = LOCK):
        self.room, self.name, self.fd = room, name, None

    def __enter__(self):
        if self.room.fd is None:
            raise LedgerError(f"room {self.room.path} does not exist")
        self.room.refuse_links(LEDGER, self.name)
        self.fd = self.room.open(self.name, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    raise LedgerError(f"{self.name} busy for {LOCK_WAIT:g} s") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def _clip(text: str, cap: int) -> str:
    return text[:cap - 1] + "…" if len(text) > cap else text


def _encode(ev: dict) -> bytes:
    for key, cap in (("note", NOTE_CAP), ("evidence", EVIDENCE_CAP)):
        if isinstance(ev.get(key), str):
            ev[key] = _clip(ev[key], cap)
    out = json.dumps(ev, ensure_ascii=False)
    if len(out.encode("utf-8")) + 1 > EVENT_CAP:
        raise LedgerError("event too large (shorten the text fields)")
    return (out + "\n").encode("utf-8")


def _append(room, ev: dict) -> None:
    data = _encode(ev)
    fd = room.open(LEDGER, os.O_RDWR | os.O_CREAT | os.O_APPEND)
    try:
        if os.fstat(fd).st_nlink > 1:
            raise LedgerError(f"{LEDGER} has hard links; refused")
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data  # a torn last line must not swallow this event
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)


def _read_text(room, name: str) -> str | None:
    """A room file's text, or None when it is missing."""
    try:
        return room.read(name, _READ_CAP).decode("utf-8", errors="replace")
    except FileNotFoundError:
        return None


def owner_asks(room, state: str) -> set:
    """Ids of the board's 🔴 OPEN ASKS rows (bracket-free, e.g. `624`, `GATE`)."""
    out, inside = set(), False
    for ln in (_read_text(room, state) or "").splitlines():
        if ln.startswith("## "):
            inside = ln.startswith("## 🔴")
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if inside and ln.lstrip().startswith("|") and c[0] and c[0] != "id" and not c[0].startswith((":", "-")):
            out.add(c[0].strip("[]"))
    return out


def wait_ids(room):
    """Ids in waits.md's table, or None when waits.md or its table is missing (UNVERIFIED)."""
    text = _read_text(room, "waits.md")
    if text is None:
        return None
    lines = text.splitlines()
    head = next((i for i, ln in enumerate(lines) if re.match(r"^\|\s*id\s*\|", ln)), None)
    if head is None:
        return None
    out = set()
    for ln in lines[head + 2:]:
        if not ln.lstrip().startswith("|"):
            break
        cid = ln.strip().strip("|").split("|")[0].strip()
        if cid:
            out.add(cid)
    return out


# ---- replay ----------------------------------------------------------------

class Ledger:
    def __init__(self):
        self.goals: dict = {}
        self.plans: dict = {}
        self.steps: dict = {}
        self.bad = 0

    def current_plan(self, gid: str):
        g = self.goals[gid]
        live = [self.plans[p] for p in g["plans"] if self.plans[p]["state"] in ("active", "proposed")]
        active = [p for p in live if p["state"] == "active"]
        return (active or live or [None])[-1]

    def current_step(self, plan):
        return next((self.steps[s] for s in plan["steps"] if self.steps[s]["state"] == "open"), None)


_KIND_ID = {"goal_add": r"G\d+", "goal_activate": r"G\d+", "goal_done": r"G\d+", "goal_drop": r"G\d+",
            "plan_add": r"G\d+\.P\d+", "plan_activate": r"G\d+\.P\d+", "plan_drop": r"G\d+\.P\d+"}
_KIND_ID.update({k: r"G\d+\.P\d+\.S\d+" for k in ("step_add", "move", "done", "block", "hold", "flag")})
_TEXT = ("title", "horizon", "owner", "due", "done_when", "source", "next", "check", "evidence", "wait", "ask",
         "until", "why")


def _valid(led: Ledger, ev: dict) -> bool:
    """Kind-specific shape check, before _apply touches any state: a forged line is skipped, never fatal."""
    kind, rid = ev["kind"], ev["id"]
    if kind not in _KIND_ID or not re.fullmatch(_KIND_ID[kind], rid):
        return False
    if kind.endswith("_add") and rid in (led.goals.keys() | led.plans.keys() | led.steps.keys()):
        return False
    if any(k in ev and not isinstance(ev[k], str) for k in _TEXT):
        return False
    try:
        for k in ("due", "until"):
            if ev.get(k):
                _parse(ev[k])
    except ValueError:
        return False
    c = ev.get("contract")
    if c is None:
        return True
    return (isinstance(c, dict) and all(type(c.get(k, 1)) is int for k in ("max_touches", "budget"))
            and c.get("pace", "routine") in PACES and isinstance(c.get("report_only", True), bool))


def _apply(led: Ledger, ev: dict) -> None:
    kind, rid, t = ev["kind"], ev["id"], ev["t"]
    if kind == "goal_add":
        led.goals[rid] = {"id": rid, "state": "proposed", "plans": [], "t": t, **{
            k: ev.get(k, "") for k in ("title", "horizon", "owner", "due", "done_when", "source")}}
    elif kind in ("goal_activate", "goal_done", "goal_drop") and rid in led.goals:
        led.goals[rid]["state"] = {"goal_activate": "active", "goal_done": "done", "goal_drop": "dropped"}[kind]
        if kind == "goal_done":
            led.goals[rid]["evidence"] = ev.get("evidence", "")
    elif kind == "plan_add" and rid.rsplit(".", 1)[0] in led.goals:
        led.plans[rid] = {"id": rid, "goal": rid.rsplit(".", 1)[0], "state": "proposed", "steps": [],
                          "contract": {**CONTRACT_DEFAULTS, **(ev.get("contract") or {})}, "t": t}
        led.goals[rid.rsplit(".", 1)[0]]["plans"].append(rid)
    elif kind == "plan_activate" and rid in led.plans and led.plans[rid]["state"] != "active":  # re-activate keeps active_t
        for pid in led.goals[led.plans[rid]["goal"]]["plans"]:
            if pid != rid and led.plans[pid]["state"] == "active":
                led.plans[pid]["state"] = "dropped"  # a re-plan closes the old plan
        led.plans[rid].update(state="active", active_t=t)
    elif kind == "plan_drop" and rid in led.plans:
        led.plans[rid]["state"] = "dropped"
    elif kind == "step_add" and rid.rsplit(".", 1)[0] in led.plans:
        led.steps[rid] = {"id": rid, "plan": rid.rsplit(".", 1)[0], "state": "open", "t": t,
                          "last_moved": t, "last_progress": t, "touches": 0, "evidence": "",
                          "block": None, "hold": None, "flag": None,
                          **{k: ev.get(k, "") for k in ("title", "owner", "next", "due", "check")}}
        led.plans[rid.rsplit(".", 1)[0]]["steps"].append(rid)
    elif rid in led.steps and led.steps[rid]["state"] == "open":
        s = led.steps[rid]
        s["last_moved"] = t
        if kind == "move":
            s["touches"] += 1
        elif kind == "done":
            s.update(state="done", evidence=ev.get("evidence", ""), last_progress=t, touches=0)
        elif kind == "block":
            s.update(block={k: ev[k] for k in ("wait", "ask") if ev.get(k)} | {"t": t},
                     last_progress=t, touches=0)
        elif kind == "hold":
            s["hold"] = {"until": ev.get("until", ""), "why": ev.get("why", ""), "t": t}
        elif kind == "flag":
            s.update(flag={"ask": ev.get("ask", ""), "t": t}, last_progress=t, touches=0)
        else:
            led.bad += 1
    else:
        led.bad += 1


def _ledger_lines(room):
    """Every ledger line, streamed: a size cap would silently drop the newest events."""
    try:
        fh = os.fdopen(room.open(LEDGER, os.O_RDONLY), encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    with fh:
        yield from fh


def replay(room) -> Ledger:
    led = Ledger()
    if room.fd is None:
        return led
    room.refuse_links(LEDGER)
    for text in _ledger_lines(room):
        if not text.strip():
            continue
        try:
            ev = json.loads(text)
        except ValueError:
            led.bad += 1
            continue
        if not (isinstance(ev, dict) and isinstance(ev.get("kind"), str) and isinstance(ev.get("id"), str)
                and _ID.fullmatch(ev["id"]) and isinstance(ev.get("t"), str)):
            led.bad += 1
            continue
        try:
            _parse(ev["t"])
        except ValueError:
            led.bad += 1
            continue
        if not _valid(led, ev):
            led.bad += 1
            continue
        _apply(led, ev)
    return led


# ---- typed checks ----------------------------------------------------------

def gh_readonly(argv: list) -> bool:
    """Read-only gh argv (without the leading `gh`): an allowlist, never a denylist."""
    if not argv or any(a in ("--web", "-w") for a in argv):
        return False
    words = [a for a in argv if not a.startswith("-")]
    if words[:1] == ["search"]:
        return True
    if words[:1] == ["api"]:
        methods = {v.upper() for i, a in enumerate(argv) for v in (
            [argv[i + 1]] if a in ("-X", "--method") and i + 1 < len(argv) else
            [a.split("=", 1)[1]] if a.startswith("--method=") else
            [a[2:]] if a.startswith("-X") and len(a) > 2 else [])}
        fields = any(a.split("=", 1)[0] in _GH_WRITE_FLAGS or (a[:2] in ("-f", "-F") and not a.startswith("--"))
                     for a in argv)
        return methods <= {"GET"} and not fields
    return len(words) >= 2 and words[0] in _GH_GROUPS and words[1] in _GH_READ


def parse_check(room, check: str, adding: bool = True) -> str:
    """Validate a check (the wait id must exist only when adding); returns it. Raises LedgerError."""
    check = (check or "").strip()
    if check == "attest":
        return check
    kind, _, arg = check.partition(":")
    if kind == "file" and arg:
        _room_path(room, arg)
        return check
    if kind == "pr" and re.fullmatch(r"[\w.-]+/[\w.-]+#\d+ merged", arg):
        return check
    if kind == "wait" and re.fullmatch(r"\S+ done", arg):
        ids = wait_ids(room)
        wid = arg[:-len(" done")]
        if adding and (ids is None or wid not in ids):
            raise LedgerError(f"wait {wid!r} is not in waits.md (it must exist when the check is added)")
        return check
    if kind == "gh":
        try:
            argv = shlex.split(arg)
        except ValueError as exc:
            raise LedgerError(f"gh check does not parse: {exc}") from None
        if argv[:1] == ["gh"]:
            argv = argv[1:]
        if not gh_readonly(argv):
            raise LedgerError("gh check must be read-only (pr/issue/run/... view|list|checks|status|diff, "
                              "GET api, search)")
        return check
    raise LedgerError("check must be file:<path> · pr:<owner/repo>#<n> merged · wait:<id> done · "
                      "gh:<read-only argv> · attest")


def _room_path(room, rel: str) -> Path:
    if os.path.isabs(rel) or ".." in Path(rel).parts:
        raise LedgerError(f"file check {rel!r} must be room-relative without '..'")
    p = Path(os.path.realpath(room.path / rel))
    base = os.path.realpath(room.path)
    if not str(p).startswith(base.rstrip(os.sep) + os.sep):
        raise LedgerError(f"file check {rel!r} escapes the room")
    return p


def _gh(argv: list) -> tuple[bool, str]:
    exe = shutil.which("gh")
    if not exe:
        return False, "gh not found"
    try:
        out = subprocess.run([exe, *argv], capture_output=True, text=True, timeout=CHECK_TIMEOUT,
                             stdin=subprocess.DEVNULL, shell=False)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {CHECK_TIMEOUT} s"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    text = " ".join((out.stdout or out.stderr or "").split())[:300]
    return out.returncode == 0, f"exit {out.returncode}: {text}" if out.returncode else text


def run_check(room, check: str) -> tuple[bool, str]:
    """(passed, observed text). Not passed is UNVERIFIED, not 'not done'."""
    try:
        check = parse_check(room, check, adding=False)
    except LedgerError as exc:
        return False, str(exc)
    kind, _, arg = check.partition(":")
    if check == "attest":
        return False, "attest: close it with done --evidence <link>"
    if kind == "file":
        p = _room_path(room, arg)
        return (True, f"{arg} exists ({p.stat().st_size} bytes)") if p.is_file() else (False, f"{arg} missing")
    if kind == "wait":
        wid, ids = arg[:-len(" done")], wait_ids(room)
        if ids is None:
            return False, "waits.md or its table is missing"
        return (False, f"wait {wid} still open") if wid in ids else (True, f"wait {wid} closed in waits.md")
    if kind == "pr":
        repo, num = arg.split()[0].split("#")
        ok, out = _gh(["pr", "view", num, "--repo", repo, "--json", "state", "--jq", ".state"])
        if ok and out.strip() == "MERGED":
            return True, f"{repo}#{num} MERGED"
        return False, f"{repo}#{num}: {out or 'no state'}"
    argv = shlex.split(arg)
    ok, out = _gh(argv[1:] if argv[:1] == ["gh"] else argv)
    return ok, f"gh {arg}: {out}"


# ---- status ----------------------------------------------------------------

class View:
    """Replayed ledger plus the live facts status needs (board asks, waits, sweeps, calendar)."""

    def __init__(self, room, state: str, now: dt.datetime):
        self.room, self.state, self.now = room, state, now
        self.led = replay(room)
        self.asks = owner_asks(room, state)
        self.waits = wait_ids(room)
        self.days = _workdays(room)
        try:
            rows = _ctl().ledger_rows(room.path)
        except BaseException:  # noqa: BLE001 — no sweeps.md: no sweep counts
            rows = []
        self.sweeps = [r[0] for r in rows if not r[1].lower().startswith("manual")]

    def sweeps_since(self, t: str) -> int:
        when = _parse(t)
        return sum(1 for s in self.sweeps if s > when)

    def flagged(self, s) -> bool:
        return bool(s["flag"]) and s["flag"]["ask"] in self.asks

    def held(self, s) -> bool:
        return bool(s["hold"]) and _parse(s["hold"]["until"]) > self.now

    def blocked_on(self, s) -> str:
        """The live block's referent, or '' (a block on a wait or ask that has gone is not live)."""
        b = s["block"]
        if not b:
            return ""
        if b.get("wait") and (self.waits is None or b["wait"] in self.waits):
            return f"wait {b['wait']}"
        if b.get("ask") and b["ask"] in self.asks:
            return f"🔴 [{b['ask']}]"
        return ""

    def overdue(self, s) -> bool:
        if not s["due"] or _parse(s["due"]) > self.now:
            return False
        due = s["due"]  # excused only by a flag, hold or block made after the due time and still live
        return not ((s["flag"] and s["flag"]["t"] > due and self.flagged(s))
                    or (s["hold"] and s["hold"]["t"] > due and self.held(s))
                    or (s["block"] and s["block"]["t"] > due and self.blocked_on(s)))

    def clock_start(self, s, plan) -> str:
        """When the stall clock for this step began: its last progress, but never before its plan went
        active or the step before it was done (time spent waiting in the plan is not inactivity)."""
        steps = plan["steps"]
        i = steps.index(s["id"]) if s["id"] in steps else 0
        starts = [s["last_progress"], plan.get("active_t", "")]
        if i:
            starts.append(self.led.steps[steps[i - 1]]["last_progress"])
        return max(starts)  # ISO stamps sort as text

    def stalled(self, s, plan) -> bool:
        if s["touches"] >= plan["contract"]["max_touches"]:
            return True
        if self.flagged(s) or self.blocked_on(s) or self.held(s):
            return False
        start = self.clock_start(s, plan)
        return (working_days(self.days, _parse(start), self.now) >= STALL_DAYS
                or self.sweeps_since(start) >= STALL_SWEEPS)

    def goal_status(self, g, plan, step) -> str:
        if g["state"] == "proposed" or (plan and plan["state"] == "proposed"):
            return "PROPOSED"
        expired = bool(g["due"]) and _parse(g["due"]) <= self.now  # an unfinished goal past its deadline
        if step is None:
            return "OVERDUE" if expired else "ON TRACK"
        if self.blocked_on(step):
            return "BLOCKED"
        if self.overdue(step):
            return "OVERDUE"
        if self.stalled(step, plan):
            return "STALLED"
        if g["due"]:
            if expired:
                return "OVERDUE"
            last = plan["steps"][-1] == step["id"]
            if working_days(self.days, self.now, _parse(g["due"])) <= 1 and not last:
                return "AT RISK"
        return "ON TRACK"

    def report(self, goal: str = "") -> dict:
        goals, items = [], []
        for gid, g in self.led.goals.items():
            if g["state"] in ("done", "dropped") or (goal and gid != goal):
                continue
            plan = self.led.current_plan(gid)
            step = self.led.current_step(plan) if plan else None
            word = self.goal_status(g, plan, step)
            entry = {"id": gid, "title": g["title"], "horizon": g["horizon"], "owner": g["owner"],
                     "due": g["due"], "state": g["state"], "status": word, "check": g["done_when"],
                     "plan": None}
            if plan:
                done = sum(self.led.steps[s]["state"] == "done" for s in plan["steps"])
                entry["plan"] = {"id": plan["id"], "state": plan["state"], "done": done,
                                 "total": len(plan["steps"]), "contract": plan["contract"],
                                 "attest_only": bool(plan["steps"]) and all(
                                     self.led.steps[s]["check"] == "attest" for s in plan["steps"])}
            goals.append(entry)
            if step:
                blocked = self.blocked_on(step)
                state = ("proposed" if word == "PROPOSED" else "blocked" if blocked
                         else "held" if self.held(step) else "active")
                items.append({"id": step["id"], "goal": gid, "status": word,
                              "line": f"{step['id']} {step['title']} · next: {step['next']}",
                              "owner": step["owner"], "due": step["due"], "state": state,
                              "overdue": self.overdue(step), "stalled": self.stalled(step, plan),
                              "flagged": self.flagged(step), "last_moved": step["last_moved"],
                              "sweeps_since_moved": self.sweeps_since(step["last_moved"]),
                              "blocked_on": blocked, "check": step["check"]})
        return {"generated": _ts(self.now), "goals": goals, "items": items, "bad_lines": self.led.bad}


def _md(t: str) -> str:
    return _parse(t).strftime("%m-%d") if t else "—"


def status_text(rep: dict) -> str:
    items = {i["goal"]: i for i in rep["items"]}
    out = []
    for g in rep["goals"]:
        out.append(f"{g['id']} {g['title']} · {g['horizon']} · due {_md(g['due'])} · {g['owner']} · {g['status']}")
        p, i = g["plan"], items.get(g["id"])
        if not p:
            out.append("   no plan yet")
            continue
        warn = " · ⚠ attest-only" if p["attest_only"] else ""
        nxt = (f"next {i['id'].rsplit('.', 1)[1]} \"{i['line'].split(' ', 1)[1].split(' · next:')[0]}\" · "
               f"{i['owner']} · due {_md(i['due'])} · moved {_parse(i['last_moved']):%m-%d %H:%M} "
               f"({i['sweeps_since_moved']})" if i else "all steps done")
        out.append(f"   {p['id'].rsplit('.', 1)[1]} {p['done']}/{p['total']} done · {nxt}{warn}")
        if i:
            out.append(f"   blocked: {i['blocked_on'] or 'none'} · check: {i['check']}")
    if rep["bad_lines"]:
        out.append(f"⚠ {rep['bad_lines']} malformed or orphan line(s) in {LEDGER} skipped")
    return "\n".join(out) if out else "no active goals"


def _cell(text) -> str:
    return " ".join(str(text).split()).replace("|", "/")


def lane_table(rep: dict) -> list:
    items = {i["goal"]: i for i in rep["items"]}
    rows = ["| id | goal / plan | steps done/total | next (owner · due) | blocked on | last moved (sweeps) | flag |",
            "|---|---|---|---|---|---|---|"]
    for g in rep["goals"]:
        p, i = g["plan"], items.get(g["id"])
        rows.append("| " + " | ".join(_cell(x) for x in (
            i["id"] if i else g["id"],
            f"{g['title']} · {g['status']}" + (f" / {p['id'].rsplit('.', 1)[1]}" if p else ""),
            f"{p['done']}/{p['total']}" if p else "—",
            f"{i['line'].split(' · next: ', 1)[1]} ({i['owner']} · {_md(i['due'])})" if i else "—",
            i["blocked_on"] if i and i["blocked_on"] else "—",
            f"{_parse(i['last_moved']):%m-%d %H:%M} ({i['sweeps_since_moved']})" if i else "—",
            ("flagged" if i["flagged"] else "") + (" overdue" if i["overdue"] else "")
            + (" stalled" if i["stalled"] else "") if i else "")) + " |")
    if len(rows) == 2:
        rows.append("| — | no active goals | | | | | |")
    return rows


def write_lane(room, state: str, rep: dict) -> str:
    """Rewrite only the text between the fences (insert them under 🔴 OPEN ASKS when missing).
    Keeps the board's mtime: close reads it as proof the manager wrote the board.
    The read and the replace sit under one board lock, so a concurrent gate alert is not lost."""
    room.refuse_links(state)
    with _Locked(room, BOARD_LOCK):
        return _write_lane_locked(room, state, rep)


def _write_lane_locked(room, state: str, rep: dict) -> str:
    text = _read_text(room, state)
    if text is None:
        return f"no {state} in the room; lane not written"
    lines = text.split("\n")
    body = [FENCE_START, *lane_table(rep), FENCE_END]
    starts = [i for i, ln in enumerate(lines) if ln.strip() == FENCE_START]
    ends = [i for i, ln in enumerate(lines) if ln.strip() == FENCE_END]
    note = ""
    if len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]:
        lines[starts[0]:ends[0] + 1] = body
    else:
        find_head = lambda: next((i for i, ln in enumerate(lines) if ln.strip() == LANE_HEAD), None)
        fence = (FENCE_START, FENCE_END)
        head = find_head()
        if starts or ends:
            note = "stray plans fence removed; lane re-inserted"
        if (starts or ends) and head is not None:  # drop the old lane body up to the next board section
            end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
            post = [ln for ln in lines[end:] if ln.strip() not in fence]
            lines = [*(ln for ln in lines[:head + 1] if ln.strip() not in fence), *body,
                     *([""] if post else []), *post]
        else:
            # shortcut: with no lane heading the old rows have no known extent, so only the fences go
            lines = [ln for ln in lines if ln.strip() not in fence]
            head = find_head()
            if head is not None:
                lines[head + 1:head + 1] = body
            else:  # a new lane right after the 🔴 OPEN ASKS section, else at the end
                red = next((i for i, ln in enumerate(lines) if ln.startswith("## 🔴")), None)
                at = len(lines) if red is None else next(
                    (i for i in range(red + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
                if at == len(lines):
                    while lines and lines[-1].strip() == "":
                        lines.pop()
                    lines += ["", LANE_HEAD, *body]
                else:
                    lines[at:at] = [LANE_HEAD, *body, ""]
    new = "\n".join(lines)
    if not new.endswith("\n"):
        new += "\n"
    if new == text:
        return note
    st = os.stat(state, dir_fd=room.fd, follow_symlinks=False)
    tmp = f"{state}.{os.getpid()}.plans.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=room.fd)
    os.fchmod(fd, st.st_mode & 0o7777)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new)
    os.replace(tmp, state, src_dir_fd=room.fd, dst_dir_fd=room.fd)
    os.utime(state, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=room.fd)
    return note


def export_dir(arg: str = "") -> Path:
    return Path(arg or os.environ.get("REP_KIT_PLANS_DIR") or Path.home() / ".agent-status" / "plans")


def write_export(rep: dict, agent_id: str, key: str, directory: Path) -> str:
    """Atomic `<dir>/<agent_id>.json`; returns a warning ('' when written)."""
    if not agent_id or not mh._SESSION_ID.fullmatch(agent_id):
        return "no valid agent id (watch.json agent_id or --agent-id); export not written"
    directory.mkdir(parents=True, exist_ok=True)
    doc = {"agent_id": agent_id, "key": key or agent_id, **rep}
    target = directory / f"{agent_id}.json"
    if target.is_symlink():
        return f"{target} is a symlink; export not written"
    tmp = directory / f".{agent_id}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return ""


# ---- verbs -----------------------------------------------------------------

def _next_id(existing, prefix: str) -> str:
    nums = [int(i[len(prefix):]) for i in existing if re.fullmatch(re.escape(prefix) + r"\d+", i)]
    return f"{prefix}{max(nums, default=0) + 1}"


def _event(room, now: dt.datetime, kind: str, rid: str, by: str = "", note: str = "", **fields) -> dict:
    ev = {"t": _ts(now), "kind": kind, "id": rid, "by": by or "manager", "note": note,
          **{k: v for k, v in fields.items() if v not in (None, "")}}
    _append(room, ev)
    return ev


def _step(led: Ledger, sid: str) -> dict:
    s = led.steps.get(sid)
    if s is None:
        raise LedgerError(f"no step {sid}")
    if s["state"] != "open":
        raise LedgerError(f"step {sid} is already {s['state']}")
    if led.plans[s["plan"]]["state"] == "dropped":
        raise LedgerError(f"step {sid} belongs to dropped plan {s['plan']}")
    return s


def _need_link(evidence: str) -> None:
    kept = _clip(evidence or "", EVIDENCE_CAP)  # validate what will be persisted, not the raw argument
    m = _LINK.search(kept[:-1] if kept != evidence else kept)
    if not m or (kept != evidence and m.end() == len(kept) - 1):
        raise LedgerError("attest needs --evidence with a link (URL, owner/repo#N, or a .md path)")


def apply_verb(room, args, now: dt.datetime) -> str:
    """Validate and append one event under the lock; returns the printed result."""
    led = replay(room)
    v, note, by = args.verb, getattr(args, "note", "") or "", getattr(args, "by", "") or ""
    if v == "goal":
        if args.action == "add":
            if args.horizon not in ("short", "long"):
                raise LedgerError("--horizon is short or long")
            rid = _next_id(led.goals, "G")
            _event(room, now, "goal_add", rid, by, note, title=args.title, horizon=args.horizon,
                   owner=args.owner, due=parse_due(args.due), done_when=parse_check(room, args.done_when),
                   source=args.source)
            return f"{rid} added (proposed)"
        g = led.goals.get(args.id)
        if g is None:
            raise LedgerError(f"no goal {args.id}")
        if g["state"] in ("done", "dropped"):
            raise LedgerError(f"goal {args.id} is already {g['state']}")
        if args.action in ("activate", "drop") and g["horizon"] == "long" and not by:
            raise LedgerError(f"{args.action} on a long goal needs --by \"<dev's words, date>\"")
        evidence = ""
        if args.action == "done":
            evidence = args.evidence or ""
            if g["done_when"] == "attest":
                _need_link(evidence)
            else:
                ok, seen = run_check(room, g["done_when"])
                if not ok:
                    raise CheckFailed(f"UNVERIFIED: {args.id} done_when {g['done_when']}: {seen}")
                evidence = (evidence + " · " if evidence else "") + seen
        _event(room, now, f"goal_{args.action}", args.id, by, note, evidence=evidence)
        return f"{args.id} {args.action}"
    if v == "plan":
        if args.action == "add":
            g = led.goals.get(args.id)
            if g is None or g["state"] in ("done", "dropped"):
                raise LedgerError(f"no open goal {args.id}")
            if args.pace not in PACES:
                raise LedgerError(f"--pace is one of {', '.join(PACES)}")
            if args.max_touches < 1 or args.budget < 0:
                raise LedgerError("--max-touches must be >= 1 and --budget >= 0")
            rid = _next_id(g["plans"], f"{args.id}.P")
            contract = {**CONTRACT_DEFAULTS, "max_touches": args.max_touches, "budget": args.budget,
                        "pace": args.pace, "report_only": not args.no_report_only}
            _event(room, now, "plan_add", rid, by, note, contract=contract)
            return f"{rid} added (proposed)"
        p = led.plans.get(args.id)
        if p is None or p["state"] == "dropped":
            raise LedgerError(f"no open plan {args.id}")
        g = led.goals[p["goal"]]
        if args.action == "activate":
            if g["state"] != "active":
                raise LedgerError(f"goal {g['id']} is {g['state']}; activate the goal first")
            if g["horizon"] == "long" and not by:
                raise LedgerError("activating a plan under a long goal needs --by \"<dev's words, date>\"")
        if args.action == "activate" and p["state"] == "active":
            return f"{args.id} already active (no change; the stall clock keeps its original start)"
        _event(room, now, f"plan_{args.action}", args.id, by, note)
        return f"{args.id} {args.action}"
    if v == "step":
        p = led.plans.get(args.id)
        if p is None or p["state"] == "dropped":
            raise LedgerError(f"no open plan {args.id}")
        if not _OWNER.fullmatch(args.owner or ""):
            raise LedgerError("--owner is me, worker:<id>, person:<name> or lane:<agent>")
        rid = _next_id(p["steps"], f"{args.id}.S")
        _event(room, now, "step_add", rid, by, note, title=args.title, owner=args.owner, next=args.next,
               due=parse_due(args.due), check=parse_check(room, args.check))
        return f"{rid} added"
    s = _step(led, args.id)
    if v == "move":
        if not (args.did or "").strip():
            raise LedgerError("move needs --did \"<what changed>\"")
        _event(room, now, "move", args.id, by, note or args.did, did=args.did)
        return f"{args.id} moved (a touch, not progress)"
    if v == "done":
        evidence = args.evidence or ""
        if s["check"] == "attest":
            _need_link(evidence)
        else:
            ok, seen = run_check(room, s["check"])
            if not ok:
                raise CheckFailed(f"UNVERIFIED: {args.id} check {s['check']}: {seen}")
            evidence = (evidence + " · " if evidence else "") + seen
        _event(room, now, "done", args.id, by, note, evidence=evidence)
        return f"{args.id} done"
    if v == "block":
        if bool(args.wait) == bool(args.ask):
            raise LedgerError("block needs exactly one of --wait <waits.md id> or --ask <🔴 id>")
        if args.wait and args.wait not in (wait_ids(room) or set()):
            raise LedgerError(f"wait {args.wait!r} is not in waits.md")
        if args.ask and args.ask.strip("[]") not in owner_asks(room, args.state):
            raise LedgerError(f"ask {args.ask!r} is not in the board's 🔴 OPEN ASKS")
        _event(room, now, "block", args.id, by, note, wait=args.wait, ask=(args.ask or "").strip("[]"))
        return f"{args.id} blocked"
    if v == "hold":
        until = parse_due(args.until)
        cap = add_working_days(_workdays(room), now, HOLD_DAYS)
        if _parse(until) <= now or _parse(until) > cap:
            raise LedgerError(f"--until must be in the future and at most {HOLD_DAYS} working days out "
                              f"(by {_ts(cap)})")
        if not (args.why or "").strip():
            raise LedgerError("hold needs --why")
        _event(room, now, "hold", args.id, by, note, until=until, why=args.why)
        return f"{args.id} held until {until}"
    if v == "flag":
        ask = (args.ask or "").strip("[]")
        if ask not in owner_asks(room, args.state):
            raise LedgerError(f"ask {args.ask!r} is not in the board's 🔴 OPEN ASKS")
        _event(room, now, "flag", args.id, by, note, ask=ask)
        return f"{args.id} flagged on 🔴 [{ask}]"
    raise LedgerError(f"unknown verb {v}")


class CheckFailed(LedgerError):
    """A check did not pass: UNVERIFIED (exit 3)."""


def run_current_checks(room, now: dt.datetime, only: str = "") -> list:
    """Run the typed check of each active plan's current step (the sweep entry point for slice 4).
    A pass appends `done` with the observed evidence. Returns [(step id, passed, observed)]."""
    out = []
    led = replay(room)
    for plan in led.plans.values():
        if plan["state"] != "active" or led.goals[plan["goal"]]["state"] != "active":
            continue
        step = led.current_step(plan)
        if step is None or (only and step["id"] != only) or step["check"] == "attest":
            continue
        ok, seen = run_check(room, step["check"])
        if ok:
            _event(room, now, "done", step["id"], "check", "auto: check passed", evidence=seen)
        out.append((step["id"], ok, seen))
    return out


def refresh(room, args, now: dt.datetime) -> list:
    """Rewrite the lane and the export; returns warnings (never raises: the event is already in)."""
    warns = []
    try:
        rep = View(room, args.state, now).report()
    except Exception as exc:  # noqa: BLE001
        return [f"status failed: {type(exc).__name__}: {exc}"]
    try:
        w = write_lane(room, args.state, rep)
        if w:
            warns.append(w)
    except Exception as exc:  # noqa: BLE001
        warns.append(f"lane not written: {type(exc).__name__}: {exc}")
    agent = args.agent_id
    if not agent:
        try:
            agent = json.loads(room.read("watch.json", 1 << 20)).get("agent_id", "")
        except Exception:  # noqa: BLE001
            agent = ""
    try:
        w = write_export(rep, agent, args.key or agent, export_dir(args.export_dir))
        if w:
            warns.append(w)
    except Exception as exc:  # noqa: BLE001
        warns.append(f"export not written: {type(exc).__name__}: {exc}")
    return warns


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    for flag, default in (("--room", None), ("--state", "STATE.md"), ("--agent-id", ""), ("--key", ""),
                          ("--export-dir", "")):
        common.add_argument(flag, default=argparse.SUPPRESS)
    ev = argparse.ArgumentParser(add_help=False, parents=[common])
    ev.add_argument("--note", default="")
    ev.add_argument("--by", default="")
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0], parents=[common])
    sub = ap.add_subparsers(dest="verb", required=True)
    g = sub.add_parser("goal", parents=[common]).add_subparsers(dest="action", required=True)
    ga = g.add_parser("add", parents=[ev])
    for f in ("--title", "--horizon", "--owner", "--due"):
        ga.add_argument(f, required=True)
    ga.add_argument("--done-when", default="attest")
    ga.add_argument("--source", default="")
    for a in ("activate", "drop", "done"):
        x = g.add_parser(a, parents=[ev])
        x.add_argument("id")
        if a == "done":
            x.add_argument("--evidence", default="")
    p = sub.add_parser("plan", parents=[common]).add_subparsers(dest="action", required=True)
    pa = p.add_parser("add", parents=[ev])
    pa.add_argument("id")
    pa.add_argument("--max-touches", type=int, default=CONTRACT_DEFAULTS["max_touches"])
    pa.add_argument("--budget", type=int, default=CONTRACT_DEFAULTS["budget"])
    pa.add_argument("--pace", default=CONTRACT_DEFAULTS["pace"])
    pa.add_argument("--no-report-only", action="store_true")
    for a in ("activate", "drop"):
        p.add_parser(a, parents=[ev]).add_argument("id")
    s = sub.add_parser("step", parents=[common]).add_subparsers(dest="action", required=True)
    sa = s.add_parser("add", parents=[ev])
    sa.add_argument("id")
    for f in ("--title", "--owner", "--next", "--due", "--check"):
        sa.add_argument(f, required=True)
    m = sub.add_parser("move", parents=[ev])
    m.add_argument("id")
    m.add_argument("--did", required=True)
    d = sub.add_parser("done", parents=[ev])
    d.add_argument("id")
    d.add_argument("--evidence", default="")
    b = sub.add_parser("block", parents=[ev])
    b.add_argument("id")
    b.add_argument("--wait", default="")
    b.add_argument("--ask", default="")
    h = sub.add_parser("hold", parents=[ev])
    h.add_argument("id")
    h.add_argument("--until", required=True)
    h.add_argument("--why", required=True)
    f = sub.add_parser("flag", parents=[ev])
    f.add_argument("id")
    f.add_argument("--ask", required=True)
    c = sub.add_parser("check", parents=[common])
    c.add_argument("--step", default="")
    st = sub.add_parser("status", parents=[common])
    st.add_argument("--goal", default="")
    st.add_argument("--json", action="store_true")
    sub.add_parser("sync", parents=[common])
    return ap


def main(argv=None) -> int:
    ap = _parser()
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    for name, default in (("room", None), ("state", "STATE.md"), ("agent_id", ""), ("key", ""),
                          ("export_dir", "")):
        if not hasattr(args, name):
            setattr(args, name, default)
    if not args.room:
        ap.error("--room is required")
    if Path(args.state).name != args.state or args.state in ("", ".", ".."):  # no parent dir to symlink
        ap.error("--state is a file name inside the room (no directories)")
    room, now, rc = None, utc_now(), 0
    try:
        room = open_room(mh.resolve_room(args.room, {}))
        if room.fd is None:
            raise LedgerError(f"room {args.room} does not exist")
        if args.verb == "status":
            rep = View(room, args.state, now).report(args.goal)
            print(json.dumps(rep, ensure_ascii=False, indent=1) if args.json else status_text(rep))
            return 0
        if args.verb == "check":
            with _Locked(room):
                results = run_current_checks(room, now, args.step)
                warns = refresh(room, args, now)
            for sid, ok, seen in results:
                print(f"{sid} {'pass -> done' if ok else 'UNVERIFIED'}: {seen}")
            if not results:
                print("no typed checks to run on current steps")
            if any(not ok for _, ok, _ in results):
                rc = 3  # documented: 3 = a check did not pass (UNVERIFIED)
        else:
            with _Locked(room):
                msg = "lane and export refreshed" if args.verb == "sync" else apply_verb(room, args, now)
                warns = refresh(room, args, now)
            if args.verb == "sync" and warns:  # refreshing is all sync does: a warning is a failure
                msg, rc = "sync incomplete: lane or export not refreshed", 1
            print(msg)
        for w in warns:
            print(f"plan_ledger: warning: {w}", file=sys.stderr)
    except CheckFailed as exc:
        print(f"plan_ledger: {exc}", file=sys.stderr)
        return 3
    except (LedgerError, SymlinkRefused, BadFile, mh.RoomOutsideProject) as exc:
        print(f"plan_ledger: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if room is not None:
            room.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())

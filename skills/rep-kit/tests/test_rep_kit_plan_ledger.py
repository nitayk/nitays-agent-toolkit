"""Tests for skills/agent/rep-kit/assets/plan_ledger.py (Q381 design, slice 2).

Repo-level, not in the skill folder: the AppSec scanner stops scanning a skill folder above 60
files. No test writes to the real home: HOME and REP_KIT_PLANS_DIR point into tmp_path, and `gh`
is a stub on PATH.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_PY = Path(__file__).resolve().parents[1] / "assets" / "plan_ledger.py"
NOW = "2026-12-10T12:00:00Z"  # a Thursday

STATE = """# Board
Updated: 2026-12-10 11:00

## 🔴 OPEN ASKS FOR THE OWNER
| id | ask | opened | age | waiting on | for task |
|---|---|---|---|---|---|
| 624 | merge #2250 | 12-10 | 0 | Dev | G5 |

## 🟡 IN FLIGHT
| task | links |
|---|---|
| x | y |
"""

WAITS = """# Waits on people
Synced: never

| id | who | what (link) | since UTC | last nudge | hold until |
|---|---|---|---|---|---|
| w1 | Bipen | review #12 | 2026-12-09 10:00 | | |
| gh:org/repo#5:rev | rev | review | 2026-12-09 10:00 | | |
"""


def _load():
    spec = importlib.util.spec_from_file_location("rep_kit_plan_ledger_t", _PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pl = _load()


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    home, exports, bin_dir = tmp_path / "home", tmp_path / "exports", tmp_path / "bin"
    for d in (home, bin_dir):
        d.mkdir()
    gh = bin_dir / "gh"
    # Stub gh: `pr view 7` is MERGED, `pr view 8` OPEN, `pr list --fail` exits 1, `pr list --hang` sleeps.
    gh.write_text("#!/bin/sh\n"
                  "case \"$*\" in\n"
                  "  *'pr view 7'*) echo MERGED;;\n"
                  "  *'pr view 8'*) echo OPEN;;\n"
                  "  *--fail*) echo nope >&2; exit 1;;\n"
                  "  *--hang*) sleep 5;;\n"
                  "  *) echo ok;;\n"
                  "esac\n")
    gh.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("REP_KIT_PLANS_DIR", str(exports))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REP_KIT_HOOK_NOW", NOW)
    return {"home": home, "exports": exports}


@pytest.fixture
def room(tmp_path):
    r = tmp_path / "room"
    r.mkdir()
    (r / "STATE.md").write_text(STATE)
    (r / "waits.md").write_text(WAITS)
    (r / "watch.json").write_text(json.dumps({"agent_id": "skills-manager", "sources": []}))
    return r


def cli(room: Path, *argv: str, now: str = NOW, **extra) -> subprocess.CompletedProcess:
    env = dict(os.environ, REP_KIT_HOOK_NOW=now, **extra)
    return subprocess.run([sys.executable, "-I", str(_PY), "--room", str(room), *argv],
                          capture_output=True, text=True, env=env)


def ok(room, *argv, **kw) -> str:
    r = cli(room, *argv, **kw)
    assert r.returncode == 0, r.stderr
    return r.stdout


def events(room) -> list:
    return [json.loads(x) for x in (room / "plans.jsonl").read_text().splitlines()]


def seed(room, check="attest", horizon="short", due="2026-12-20"):
    ok(room, "goal", "add", "--title", "Ship X", "--horizon", horizon, "--owner", "me", "--due", due)
    by = ["--by", "Dev 12-10: go"] if horizon == "long" else []
    ok(room, "goal", "activate", "G1", *by)
    ok(room, "plan", "add", "G1")
    ok(room, "plan", "activate", "G1.P1", *by)
    ok(room, "step", "add", "G1.P1", "--title", "design", "--owner", "me", "--next", "write it",
       "--due", "2026-12-15", "--check", check)
    ok(room, "step", "add", "G1.P1", "--title", "build", "--owner", "worker:w2", "--next", "code",
       "--due", "2026-12-18", "--check", "attest")


def report(room, **kw) -> dict:
    return json.loads(ok(room, "status", "--json", **kw))


# --- events and replay -----------------------------------------------------

def test_ids_and_replay(room):
    seed(room)
    evs = events(room)
    assert [e["id"] for e in evs] == ["G1", "G1", "G1.P1", "G1.P1", "G1.P1.S1", "G1.P1.S2"]
    assert all(e["t"] == NOW and "by" in e and "note" in e for e in evs)
    rep = report(room)
    assert rep["goals"][0]["plan"]["contract"]["max_touches"] == 15
    assert [i["id"] for i in rep["items"]] == ["G1.P1.S1"]  # only the current step, never later ones


def test_replay_skips_malformed_and_orphan_lines(room):
    seed(room)
    with open(room / "plans.jsonl", "a") as fh:
        fh.write("not json\n" + json.dumps({"t": NOW, "kind": "move", "id": "G9.P1.S1"}) + "\n{\"torn")
    ok(room, "move", "G1.P1.S1", "--did", "outline")  # appended after a torn line, not swallowed
    led = pl.replay(pl.open_room(room))
    assert led.bad == 2 + 1  # bad json, orphan, torn line
    assert led.steps["G1.P1.S1"]["touches"] == 1


def test_replan_closes_old_plan(room):
    seed(room)
    ok(room, "plan", "add", "G1")
    ok(room, "plan", "activate", "G1.P2")
    led = pl.replay(pl.open_room(room))
    assert led.plans["G1.P1"]["state"] == "dropped" and led.plans["G1.P2"]["state"] == "active"
    assert cli(room, "done", "G1.P1.S1", "--evidence", "https://x").returncode == 2


def test_long_goal_needs_dev_words(room):
    ok(room, "goal", "add", "--title", "L", "--horizon", "long", "--owner", "me", "--due", "2027-01-15")
    r = cli(room, "goal", "activate", "G1")
    assert r.returncode == 2 and "--by" in r.stderr
    ok(room, "goal", "activate", "G1", "--by", "Dev 12-10 [383]")
    assert events(room)[-1]["by"] == "Dev 12-10 [383]"


# --- done needs evidence; typed checks ---------------------------------------

def test_attest_done_needs_a_link(room):
    seed(room)
    r = cli(room, "done", "G1.P1.S1", "--evidence", "looked fine")
    assert r.returncode == 2 and "link" in r.stderr
    ok(room, "done", "G1.P1.S1", "--evidence", "https://github.com/o/r/pull/1")
    assert report(room)["items"][0]["id"] == "G1.P1.S2"


def test_file_check_done_and_auto_done(room):
    seed(room, check="file:answers/d.md")
    r = cli(room, "done", "G1.P1.S1")
    assert r.returncode == 3 and "UNVERIFIED" in r.stderr
    (room / "answers").mkdir()
    (room / "answers" / "d.md").write_text("x")
    out = ok(room, "check")
    assert "G1.P1.S1 pass -> done" in out
    last = events(room)[-1]
    assert last["kind"] == "done" and last["by"] == "check" and "exists" in last["evidence"]


def test_file_check_refuses_escape(room):
    seed(room)
    for bad in ("/etc/passwd", "../x.md"):
        r = cli(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
                "--due", "2026-12-15", "--check", f"file:{bad}")
        assert r.returncode == 2


def test_pr_check(room):
    seed(room, check="pr:org/repo#8 merged")
    r = cli(room, "check")  # OPEN: an unpassed check exits 3 (review-bot P1, #467)
    assert r.returncode == 3 and "UNVERIFIED" in r.stdout
    ok(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
       "--due", "2026-12-15", "--check", "pr:org/repo#7 merged")
    ok(room, "done", "G1.P1.S3")
    assert "MERGED" in events(room)[-1]["evidence"]


def test_wait_check_needs_existing_id_and_passes_when_gone(room):
    seed(room)
    r = cli(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
            "--due", "2026-12-15", "--check", "wait:w9 done")
    assert r.returncode == 2
    ok(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
       "--due", "2026-12-15", "--check", "wait:gh:org/repo#5:rev done")
    assert cli(room, "done", "G1.P1.S3").returncode == 3
    (room / "waits.md").write_text(WAITS.replace("| gh:org/repo#5:rev | rev | review | 2026-12-09 10:00 | | |\n", ""))
    ok(room, "done", "G1.P1.S3")
    (room / "waits.md").unlink()
    ok_, seen = pl.run_check(pl.open_room(room), "wait:w1 done")
    assert not ok_ and "missing" in seen  # no waits.md is UNVERIFIED, not done


def test_gh_check_readonly_allowlist(room):
    assert pl.gh_readonly(["pr", "view", "1"]) and pl.gh_readonly(["api", "repos/o/r"])
    assert pl.gh_readonly(["search", "prs", "--state", "open"])
    for bad in (["pr", "merge", "1"], ["pr", "comment", "1"], ["api", "-X", "POST", "x"],
                ["api", "x", "-f", "a=b"], ["api", "--method=DELETE", "x"], ["pr", "view", "1", "--web"],
                ["auth", "token"], []):
        assert not pl.gh_readonly(bad), bad
    seed(room)
    r = cli(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
            "--due", "2026-12-15", "--check", "gh:pr merge 3")
    assert r.returncode == 2
    ok(room, "step", "add", "G1.P1", "--title", "t", "--owner", "me", "--next", "n",
       "--due", "2026-12-15", "--check", "gh:pr list --fail")
    assert cli(room, "done", "G1.P1.S3").returncode == 3


def test_gh_check_timeout_is_unverified(room, monkeypatch):
    monkeypatch.setattr(pl, "CHECK_TIMEOUT", 1)
    passed, seen = pl.run_check(pl.open_room(room), "gh:pr list --hang")
    assert not passed and "timed out" in seen


def test_goal_done_runs_done_when(room):
    ok(room, "goal", "add", "--title", "G", "--horizon", "short", "--owner", "me", "--due", "2026-12-20",
       "--done-when", "file:out.md")
    assert cli(room, "goal", "done", "G1").returncode == 3
    (room / "out.md").write_text("x")
    ok(room, "goal", "done", "G1")
    assert report(room)["goals"] == []


# --- block, hold, flag, status words ----------------------------------------

def test_block_and_flag_need_live_referents(room):
    seed(room)
    assert cli(room, "block", "G1.P1.S1", "--wait", "w9").returncode == 2
    assert cli(room, "flag", "G1.P1.S1", "--ask", "999").returncode == 2
    ok(room, "block", "G1.P1.S1", "--wait", "w1")
    assert report(room)["goals"][0]["status"] == "BLOCKED"
    ok(room, "flag", "G1.P1.S1", "--ask", "[624]")
    assert report(room)["items"][0]["flagged"]
    (room / "STATE.md").write_text(STATE.replace("| 624 | merge #2250 | 12-10 | 0 | Dev | G5 |\n", ""))
    assert not report(room)["items"][0]["flagged"]  # the ask row went: the flag stops counting


def test_hold_cap(room):
    seed(room)
    assert cli(room, "hold", "G1.P1.S1", "--until", "2026-12-24", "--why", "x").returncode == 2  # > 5 wd
    assert cli(room, "hold", "G1.P1.S1", "--until", "2026-12-09", "--why", "x").returncode == 2  # past
    ok(room, "hold", "G1.P1.S1", "--until", "2026-12-16", "--why", "vendor")
    assert report(room)["items"][0]["state"] == "held"


def test_overdue_and_excused(room):
    seed(room)
    late = "2026-12-16T12:00:00Z"
    assert report(room, now=late)["items"][0]["overdue"]
    assert report(room, now=late)["goals"][0]["status"] == "OVERDUE"
    ok(room, "flag", "G1.P1.S1", "--ask", "624", now=late)
    assert not report(room, now=late)["items"][0]["overdue"]


def test_stalled_by_touches_and_by_working_days(room):
    seed(room)
    ok(room, "plan", "add", "G1", "--max-touches", "2")
    ok(room, "plan", "activate", "G1.P2")
    ok(room, "step", "add", "G1.P2", "--title", "s", "--owner", "me", "--next", "n", "--due", "2026-12-30",
       "--check", "attest")
    for _ in range(2):
        ok(room, "move", "G1.P2.S1", "--did", "looked")
    assert report(room)["items"][0]["stalled"]
    ok(room, "done", "G1.P2.S1", "--evidence", "https://x/1")
    assert report(room)["goals"][0]["plan"]["done"] == 1
    # a fresh step with no progress for 2 working days (Thu -> Mon) is stalled
    ok(room, "step", "add", "G1.P2", "--title", "s2", "--owner", "me", "--next", "n", "--due", "2026-12-30",
       "--check", "attest")
    assert not report(room, now="2026-12-11T20:00:00Z")["items"][0]["stalled"]
    assert report(room, now="2026-12-14T09:00:00Z")["items"][0]["stalled"]


def test_at_risk(room):
    seed(room, due="2026-12-11")
    assert report(room)["goals"][0]["status"] == "AT RISK"


def test_status_text_shape(room):
    seed(room)
    out = ok(room, "status")
    lines = out.strip().splitlines()
    assert lines[0].startswith("G1 Ship X · short · due 12-20 · me · ")
    assert 'next S1 "design" · me · due 12-15' in lines[1] and "⚠ attest-only" in lines[1]
    assert lines[2].startswith("   blocked: none · check: attest")


# --- STATE lane between fences ------------------------------------------------

def test_lane_inserted_under_red_and_rest_untouched(room):
    mtime = (room / "STATE.md").stat().st_mtime_ns
    seed(room)
    text = (room / "STATE.md").read_text()
    head, rest = text.split(pl.LANE_HEAD)
    assert head.startswith(STATE.split("## 🟡")[0].rstrip("\n"))
    assert "G1.P1.S1" in rest and rest.index(pl.FENCE_END) < rest.index("## 🟡 IN FLIGHT")
    assert text.replace(text[text.index(pl.LANE_HEAD):text.index("## 🟡")], "") == STATE
    assert (room / "STATE.md").stat().st_mtime_ns == mtime  # the lane never fakes a fresh board


def test_lane_rewrite_only_between_fences(room):
    seed(room)
    text = (room / "STATE.md").read_text()
    text = text.replace("## 🟡 IN FLIGHT", "## 🟡 IN FLIGHT (model rewrote this)")
    (room / "STATE.md").write_text(text)
    ok(room, "move", "G1.P1.S1", "--did", "x")
    new = (room / "STATE.md").read_text()
    assert new.count(pl.FENCE_START) == 1 and "(model rewrote this)" in new
    outside = lambda t: t.split(pl.FENCE_START)[0] + t.split(pl.FENCE_END)[1]
    assert outside(new) == outside(text)


def test_lane_stray_fence_repaired(room):
    (room / "STATE.md").write_text(STATE + "\n" + pl.FENCE_END + "\n")
    seed(room)
    text = (room / "STATE.md").read_text()
    assert text.count(pl.FENCE_START) == 1 and text.count(pl.FENCE_END) == 1
    assert text.index(pl.FENCE_START) < text.index(pl.FENCE_END)


def test_lane_missing_closing_fence_replaces_old_body(room):
    seed(room)
    text = (room / "STATE.md").read_text()
    # the model dropped the closing fence and the old row is stale
    (room / "STATE.md").write_text(text.replace(pl.FENCE_END + "\n", "").replace("write it", "STALE ROW"))
    cli(room, "sync")  # exits 1: a repaired fence is a warning, and a warning fails sync
    new = (room / "STATE.md").read_text()
    assert "STALE ROW" not in new and "write it" in new
    assert new.count(pl.FENCE_START) == 1 and new.count(pl.FENCE_END) == 1
    assert new.index(pl.FENCE_END) < new.index("## 🟡 IN FLIGHT") and "| x | y |" in new  # next section survives


def test_lane_write_waits_for_the_board_lock_so_a_gate_row_is_not_lost(room):
    seed(room)
    fd = os.open(room / pl.BOARD_LOCK, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)  # another writer (manager_ctl._board_row) holds the board
    proc = subprocess.Popen([sys.executable, "-I", str(_PY), "--room", str(room), "sync"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env=dict(os.environ, REP_KIT_HOOK_NOW=NOW))
    try:
        time.sleep(0.5)
        assert proc.poll() is None  # sync is blocked on the board lock, it has not read the board yet
        state = room / "STATE.md"
        state.write_text(state.read_text().replace("| 624 |", "| GATE | alert | now | 0 | manager | rep-kit gate |\n| 624 |"))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    assert "| GATE | alert |" in state.read_text() and "G1.P1.S1" in state.read_text()


def test_no_state_file_warns_never_creates(room):
    (room / "STATE.md").unlink()
    r = cli(room, "goal", "add", "--title", "t", "--horizon", "short", "--owner", "me", "--due", "2026-12-20")
    assert r.returncode == 0 and "lane not written" in r.stderr
    assert not (room / "STATE.md").exists()


def test_solo_state_file(room):
    (room / "solo-state.md").write_text("# Solo\n")
    ok(room, "--state", "solo-state.md", "goal", "add", "--title", "t", "--horizon", "short",
       "--owner", "me", "--due", "2026-12-20")
    solo = (room / "solo-state.md").read_text()
    assert pl.LANE_HEAD in solo and "G1" in solo
    assert pl.FENCE_START not in (room / "STATE.md").read_text()
    assert cli(room, "--state", "../x.md", "status").returncode == 2


# --- export -------------------------------------------------------------------

def test_export_schema_and_override(room, env):
    seed(room)
    doc = json.loads((env["exports"] / "skills-manager.json").read_text())
    assert doc["agent_id"] == "skills-manager" and doc["key"] == "skills-manager"
    item = doc["items"][0]
    assert set(item) >= {"id", "line", "owner", "due", "state", "overdue", "stalled", "last_moved", "blocked_on"}
    assert item["due"] == "2026-12-15T23:59:00Z" and item["line"].startswith("G1.P1.S1 design")
    assert doc["items"] == report(room)["items"]  # the export is status --json
    assert not (env["home"] / ".agent-status").exists()  # the override is honoured; home untouched


def test_export_key_and_bad_agent_id(room, env):
    ok(room, "--agent-id", "ae", "--key", "agentic-evolution-manager", "goal", "add", "--title", "t",
       "--horizon", "short", "--owner", "me", "--due", "2026-12-20")
    assert json.loads((env["exports"] / "ae.json").read_text())["key"] == "agentic-evolution-manager"
    r = cli(room, "--agent-id", "../evil", "sync")
    assert r.returncode == 1 and "export not written" in r.stderr and "incomplete" in r.stdout
    assert not (env["exports"].parent / "evil.json").exists()


def test_event_survives_export_failure(room, tmp_path):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    r = cli(room, "goal", "add", "--title", "t", "--horizon", "short", "--owner", "me", "--due", "2026-12-20",
            REP_KIT_PLANS_DIR=str(blocker / "sub"))
    assert r.returncode == 0 and "export not written" in r.stderr
    assert events(room)[0]["kind"] == "goal_add"


def test_symlinked_ledger_refused(room, tmp_path):
    (tmp_path / "elsewhere.jsonl").write_text("")
    (room / "plans.jsonl").symlink_to(tmp_path / "elsewhere.jsonl")
    r = cli(room, "goal", "add", "--title", "t", "--horizon", "short", "--owner", "me", "--due", "2026-12-20")
    assert r.returncode == 2 and (tmp_path / "elsewhere.jsonl").read_text() == ""


# --- review fixes (review-bot, PROJ #467 at c43720af) ----------------------------------

def test_state_must_be_a_bare_file_name(room, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "STATE.md").write_text(STATE)
    (room / "boards").symlink_to(outside)  # a symlinked parent dir that the final-component guards miss
    before = (outside / "STATE.md").read_text()
    for bad in ("boards/STATE.md", "./STATE.md", "sub/x.md", ".", ""):
        r = cli(room, "--state", bad, "goal", "add", "--title", "t", "--horizon", "short", "--owner", "me",
                "--due", "2026-12-20")
        assert r.returncode == 2 and "file name" in r.stderr, bad
    assert (outside / "STATE.md").read_text() == before and not (room / "plans.jsonl").exists()


def test_stall_clock_starts_when_step_becomes_current(room):
    ok(room, "goal", "add", "--title", "g", "--horizon", "short", "--owner", "me", "--due", "2026-12-30")
    ok(room, "goal", "activate", "G1")
    ok(room, "plan", "add", "G1")
    ok(room, "plan", "activate", "G1.P1", now="2026-12-08T09:00:00Z")  # Tue
    for n in ("a", "b"):
        ok(room, "step", "add", "G1.P1", "--title", n, "--owner", "me", "--next", "n", "--due", "2026-12-30",
           "--check", "attest", now="2026-12-01T09:00:00Z")  # steps older than the activation
    # activation is the clock start for S1, not the step's creation: 1 working day by Wed, 2 by Thu
    assert not report(room, now="2026-12-09T09:00:00Z")["items"][0]["stalled"]
    assert report(room, now="2026-12-10T09:00:00Z")["items"][0]["stalled"]
    ok(room, "done", "G1.P1.S1", "--evidence", "https://x/1", now="2026-12-10T09:00:00Z")
    # S2 waited in the plan for days; it starts only now, so a day later it is not stalled
    assert not report(room, now="2026-12-11T09:00:00Z")["items"][0]["stalled"]
    assert report(room, now="2026-12-14T09:00:00Z")["items"][0]["stalled"]


def test_reactivating_an_active_plan_keeps_the_stall_clock(room):
    ok(room, "goal", "add", "--title", "g", "--horizon", "short", "--owner", "me", "--due", "2026-12-30")
    ok(room, "goal", "activate", "G1")
    ok(room, "plan", "add", "G1")
    ok(room, "plan", "activate", "G1.P1", now="2026-12-10T09:00:00Z")  # Thu
    ok(room, "step", "add", "G1.P1", "--title", "s", "--owner", "me", "--next", "n", "--due", "2026-12-30",
       "--check", "attest", now="2026-12-10T09:00:00Z")
    assert report(room, now="2026-12-14T09:00:00Z")["items"][0]["stalled"]  # untouched Thu -> Mon
    assert "already active" in ok(room, "plan", "activate", "G1.P1", now="2026-12-14T09:00:00Z")
    assert report(room, now="2026-12-14T09:00:00Z")["items"][0]["stalled"]


def test_goal_deadline_passes_on_last_step_and_with_no_step(room):
    # one-step plan, step due after the goal's deadline: the goal is already late
    ok(room, "goal", "add", "--title", "g", "--horizon", "short", "--owner", "me", "--due", "2026-12-09")
    ok(room, "goal", "activate", "G1")
    ok(room, "plan", "add", "G1")
    ok(room, "plan", "activate", "G1.P1")
    ok(room, "step", "add", "G1.P1", "--title", "s", "--owner", "me", "--next", "n", "--due", "2026-12-15",
       "--check", "attest")
    assert report(room)["goals"][0]["status"] == "OVERDUE"
    # all steps done but the goal itself is not: still late; before the deadline it is on track
    ok(room, "done", "G1.P1.S1", "--evidence", "https://x/1")
    assert report(room)["goals"][0]["status"] == "OVERDUE"
    assert report(room, now="2026-12-08T09:00:00Z")["goals"][0]["status"] == "ON TRACK"


def test_malformed_kind_fields_are_skipped_not_fatal(room):
    ok(room, "goal", "add", "--title", "g", "--horizon", "short", "--owner", "me", "--due", "2026-12-20")
    bad = [
        {"kind": "plan_add", "id": "G1.P2", "contract": [1]},
        {"kind": "plan_add", "id": "G1.P3", "contract": {"max_touches": "x"}},
        {"kind": "plan_add", "id": "G1.P4", "contract": {"pace": "never"}},
        {"kind": "goal_add", "id": "G1.P1"},          # id shape does not fit the kind
        {"kind": "goal_add", "id": "G1", "title": "dup"},  # would overwrite a live goal
        {"kind": "goal_add", "id": "G7", "due": "garbage"},
        {"kind": "goal_add", "id": "G8", "title": ["x"]},
        {"kind": "nonsense", "id": "G1"},
    ]
    with (room / "plans.jsonl").open("a") as fh:
        for ev in bad:
            fh.write(json.dumps({"t": NOW, **ev}) + "\n")
    rep = report(room)
    assert rep["bad_lines"] == len(bad) and [g["id"] for g in rep["goals"]] == ["G1"]
    assert rep["goals"][0]["title"] == "g"  # the duplicate G1 did not overwrite it
    ok(room, "plan", "add", "G1")  # later valid events still work
    assert report(room)["goals"][0]["plan"]["id"] == "G1.P1"


def test_sync_fails_when_export_cannot_refresh(room, tmp_path):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    ok(room, "goal", "add", "--title", "t", "--horizon", "short", "--owner", "me", "--due", "2026-12-20")
    r = cli(room, "sync", REP_KIT_PLANS_DIR=str(blocker / "sub"))
    assert r.returncode == 1 and "export not written" in r.stderr and "incomplete" in r.stdout
    assert ok(room, "sync").strip() == "lane and export refreshed"


def test_board_html_shows_the_plans_lane(room):
    # review-bot #467: render_board must read the lane write_lane produced, not skip its heading.
    seed(room)
    rb = importlib.util.spec_from_file_location("rb_t", _PY.with_name("render_board.py"))
    mod = importlib.util.module_from_spec(rb)
    sys.modules["rb_t"] = mod  # @dataclass looks its module up here
    rb.loader.exec_module(mod)
    model = mod.parse_state((room / "STATE.md").read_text())
    assert not [w for w in model.warnings if "GOALS" in w] and any("Ship X" in p and "write it" in p for p in model.plans)
    assert "Ship X" in mod.render_html(model, "g")


def test_replay_reads_past_the_read_cap(room, monkeypatch):
    seed(room)
    monkeypatch.setattr(pl, "_READ_CAP", 50)  # a capped read would drop every event past byte 50
    r = pl.open_room(room)
    assert r.fd is not None and "G1.P1.S2" in pl.replay(r).steps


def test_attest_link_must_survive_the_evidence_cap(room):
    seed(room)
    link = "https://github.com/o/r/pull/1"
    r = cli(room, "done", "G1.P1.S1", "--evidence", "x" * 1600 + " " + link)
    assert r.returncode == 2 and "link" in r.stderr
    ok(room, "done", "G1.P1.S1", "--evidence", link + " " + "x" * 1600)
    assert link in events(room)[-1]["evidence"]


def test_manager_loop_documents_goal_activate_with_by():
    tpl = (_PY.parents[1] / "templates/representative/references/manager-loop.md.template").read_text()
    assert "pl goal activate <G>" in tpl and "both activations need `--by" in tpl

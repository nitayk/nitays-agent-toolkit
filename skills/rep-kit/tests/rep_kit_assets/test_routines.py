"""Manager routines (references/routines.md): morning, anchor, end of shift, waits on people.

Each test pins a promise from the routines design (team room answers/repkit-routines-design.md,
plus the cross-model review rows marked KEEP). The calendar is UTC sun-thu 09:00-19:00;
2026-12-06 is a Sunday, 12-10 a Thursday, 12-12 a Saturday, 12-13 the next Sunday.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from .test_manager_ctl import CTL, KIT, SESSION, SEEDS, load_ctl, py_source

HOOK = KIT / "assets" / "manager_hook.py"
LEDGER_PY = KIT / "assets" / "ask_ledger.py"
CAL = {"tz": "UTC", "days": "sun-thu", "hours": "09:00-19:00"}
ctl = load_ctl()


def T(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def run(room: Path, *args: str, now: str, stdin: str = "", env_extra: dict | None = None):
    env = {**os.environ, "REP_KIT_HOOK_NOW": now.replace(" ", "T") + ":00Z", **(env_extra or {})}
    env.pop("CLAUDE_PROJECT_DIR", None)
    return subprocess.run([sys.executable, str(CTL), args[0], "--room", str(room), *args[1:]],
                          input=stdin, capture_output=True, text=True, env=env, timeout=60)


def make_room(tmp_path: Path, sources: list | None = None, routines: dict | None = None) -> Path:
    room = tmp_path / "room"
    room.mkdir(parents=True)
    for name in ("STATE.md", "sweeps.md", "workers.md", "model-routing.md"):
        text = (SEEDS / name).read_text(encoding="utf-8").replace("Checked: <date>", "Checked: 2026-12-05")
        (room / name).write_text(text, encoding="utf-8")
    (room / "manager.session").write_text(SESSION + "\n")
    watch = {"agent_id": "demo-manager", "calendar": CAL,
             "bands": {"tight": 300, "normal": 1800, "quiet": 3600, "dead": 3600}, "mailbox_glob": "",
             "sources": sources or [],
             "routines": routines if routines is not None else
             {"owned_prs_argv": ["gh", "search", "prs", "--author", "@me", "--state", "open", "--repo", "org/demo"],
              "ignore_reviewers": ["review-bot"], "duties": ["lane: demo · repos: org/demo"]}}
    (room / "watch.json").write_text(json.dumps(watch))
    return room


def ledger(room: Path, rows: list) -> None:
    p = room / "sweeps.md"
    p.write_text(p.read_text().replace("| <date> | first run |", "\n".join(rows) + "\n| <date> | first run |"))


def row(when: str, trigger: str = "wakeup · band=normal") -> str:
    return f"| {when} | {trigger} | 1 sources | events=0 | none |"


def prompts(room: Path, *times: str) -> None:
    with open(room / "asks.jsonl", "a") as fh:
        for i, t in enumerate(times):
            fh.write(json.dumps({"ev": "prompt", "id": f"A{i + 1}", "source": "dev", "text": "x",
                                 "ts": t.replace(" ", "T") + ":00Z"}) + "\n")


def watch(room: Path) -> dict:
    return json.loads((room / "watch.json").read_text())


def write_board(room: Path, at: str, extra: str = "") -> None:
    state = room / "STATE.md"
    text = state.read_text()
    text = text.replace("updated <date/time>", f"updated {at}") + extra
    state.write_text(text)
    t = T(at).timestamp()
    os.utime(state, (t, t))


def touch(path: Path, at: str) -> None:
    t = T(at).timestamp()
    os.utime(path, (t, t))


def due(room: Path, now: str, trigger: str = "close") -> str:
    return ctl.routine_due(room, watch(room), T(now), trigger)


# ---------------------------------------------------------------- routine_due truth table
class TestRoutineDue:
    def test_off_without_a_routines_block(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        w = watch(room)
        w.pop("routines")
        assert ctl.routine_due(room, w, T("2026-12-06 10:00")) == ""

    @pytest.mark.parametrize("now,expect", [("2026-12-06 08:59", ""),          # Sunday before the start
                                            ("2026-12-06 09:00", "morning"),
                                            ("2026-12-06 17:00", "morning"),   # never ran today
                                            ("2026-12-11 10:00", ""),          # Friday: not a workday
                                            ("2026-12-12 10:00", "")])         # Saturday
    def test_morning_on_workdays_after_the_start(self, tmp_path: Path, now: str, expect: str) -> None:
        assert due(make_room(tmp_path), now) == expect

    def test_morning_row_today_clears_it(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning · band=tight")])
        assert due(room, "2026-12-06 10:00") == ""
        assert due(room, "2026-12-07 09:30") == "morning"  # yesterday's row is not today's

    def test_overnight_shift_first_prompt_after_midnight_gets_the_morning(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        w = watch(room)
        w["calendar"] = {"tz": "UTC", "days": "sun-thu", "hours": "22:00-06:00"}
        assert ctl.routine_due(room, w, T("2026-12-08 00:30"), "prompt") == "morning"  # Mon 22:00 shift
        assert ctl.routine_due(room, w, T("2026-12-12 03:00"), "prompt") == ""         # Fri 22:00 is no workday
        ledger(room, [row("2026-12-07 22:05", "wakeup · routine:morning")])
        assert ctl.routine_due(room, w, T("2026-12-08 00:30"), "close") == ""

    def test_overnight_midday_anchor_waits_for_its_time_after_midnight(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        w = watch(room)
        w["calendar"] = {"tz": "UTC", "days": "sun-thu", "hours": "22:00-06:00"}
        w["routines"]["anchor"] = {"idle_min": 90, "midday": "01:00", "max_per_day": 3}
        ledger(room, [row("2026-12-07 22:05", "wakeup · routine:morning")])
        assert ctl.routine_due(room, w, T("2026-12-07 22:10"), "close") == ""
        assert ctl.routine_due(room, w, T("2026-12-08 00:59"), "close") == ""
        assert ctl.routine_due(room, w, T("2026-12-08 01:00"), "close") == "anchor"

    def test_idle_anchor_on_a_prompt_after_90_min(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        prompts(room, "2026-12-06 09:30")
        assert due(room, "2026-12-06 10:30", "prompt") == ""           # 60 min idle
        assert due(room, "2026-12-06 11:05", "prompt") == "anchor"     # 95 min idle
        assert due(room, "2026-12-06 11:05", "close") == ""            # idle is a prompt trigger only

    def test_midday_anchor_on_close_and_the_daily_cap(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        assert due(room, "2026-12-06 12:59") == ""
        assert due(room, "2026-12-06 13:01") == "anchor"
        ledger(room, [row(f"2026-12-06 1{i}:00", "wakeup · routine:anchor") for i in (3, 4, 5)])
        assert due(room, "2026-12-06 18:00", "prompt") == ""           # 3 anchors: cap reached

    def test_eod_after_hours_once_quiet(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 15:00"), row("2026-12-06 09:02", "wakeup · routine:morning")])
        assert due(room, "2026-12-06 18:30") == "anchor"               # inside the calendar: midday anchor, not eod
        assert due(room, "2026-12-06 19:10") == "eod"
        assert due(room, "2026-12-06 19:10", "prompt") == ""           # the dev is writing: never eod

    def test_eod_waits_30_min_after_a_prompt_and_the_close_stops(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 15:00"), row("2026-12-06 09:02", "wakeup · routine:morning")])
        prompts(room, "2026-12-06 21:00")
        assert due(room, "2026-12-06 21:10") == ""
        out = run(room, "cadence", now="2026-12-06 21:10").stdout
        assert "STOP" in out and "delay=" not in out                    # idle is idle: no wakeup for eod
        assert due(room, "2026-12-06 21:31") == "eod"

    def test_eod_done_then_stop_and_stale_after_a_later_prompt(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 19:40", "wakeup · routine:eod"), row("2026-12-06 15:00"),
                      row("2026-12-06 09:02", "wakeup · routine:morning")])
        assert due(room, "2026-12-06 20:30") == ""
        out = run(room, "cadence", now="2026-12-06 23:00").stdout
        assert "STOP" in out and "prewarm" not in out and "manager_ctl.py wake" not in out
        prompts(room, "2026-12-06 22:00")
        assert due(room, "2026-12-06 22:40") == "eod"                   # a later prompt made it stale
        ledger(room, [row("2026-12-06 22:45", "wakeup · routine:eod")])
        assert due(room, "2026-12-06 23:50") == ""                      # 2 eods: cap

    def test_eod_due_prints_instead_of_stop(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 15:00"), row("2026-12-06 09:02", "wakeup · routine:morning")])
        out = run(room, "cadence", now="2026-12-06 22:00").stdout
        assert "ROUTINE DUE: eod" in out and "STOP" not in out

    def test_shift_date_keys_an_after_midnight_eod_to_the_day_before(self, tmp_path: Path) -> None:
        """Review KEEP #1: a rerun eod at Mon 00:20 belongs to Sunday's shift, so Monday still has one."""
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-07 00:20", "wakeup · routine:eod"), row("2026-12-06 19:30", "wakeup · routine:eod"),
                      row("2026-12-06 15:00"), row("2026-12-06 09:02", "wakeup · routine:morning")])
        assert due(room, "2026-12-07 00:50") == ""                       # Sunday's shift: 2 eods
        assert due(room, "2026-12-07 08:59") == ""
        ledger(room, [row("2026-12-07 09:05", "wakeup · routine:morning"), row("2026-12-07 16:00")])
        assert due(room, "2026-12-07 23:50") == "eod"                    # Monday's own eod
        assert ctl.shift_date(CAL, T("2026-12-07 00:20")) == "2026-12-06"
        assert ctl.card_path(room, CAL, T("2026-12-07 00:20"), "eod") == "cards/2026-12-06-eod.md"

    def test_thursday_to_sunday(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-10 15:00"), row("2026-12-10 09:02", "wakeup · routine:morning")])
        assert due(room, "2026-12-12 10:00") == "eod"                    # the weekend catches the missed eod
        assert due(room, "2026-12-13 09:01") == "morning"
        assert ctl.missed_eod(room, CAL, T("2026-12-13 09:01"))


# ---------------------------------------------------------------- waits
class TestWaits:
    def test_working_hours_age_across_a_weekend(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert run(room, "wait", "add", "--who", "Reviewer-A", "--what", "re-review #443",
                   "--since", "2026-12-10 17:00", now="2026-12-10 17:00").returncode == 0
        # Thu 17:00-19:00 is 2 h; Sun 09:00 + 2 h = 11:00
        assert "no waits due" in run(room, "wait", "list", "--due", now="2026-12-13 10:59").stdout
        out = run(room, "wait", "list", "--due", now="2026-12-13 11:01").stdout
        assert "w1 · Reviewer-A" in out and "OVERDUE" in out
        assert "nudge due 2026-12-13 11:00" in run(room, "wait", "list", now="2026-12-10 18:00").stdout

    def test_a_long_nudge_after_counts_every_working_hour(self) -> None:
        """review-bot P1: 200h on sun-thu 09-19 is 20 workdays; the old 14-day cap returned a due time at 100h."""
        due = ctl.add_working(CAL, T("2026-12-06 09:00"), dt.timedelta(hours=200))
        assert due == T("2026-12-31 19:00")

    def test_a_calendar_that_cannot_supply_the_span_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(ctl, "in_hours", lambda cal, t: False)
        with pytest.raises(SystemExit, match="too few working hours"):
            ctl.add_working(CAL, T("2026-12-06 09:00"), dt.timedelta(hours=2))

    @pytest.mark.parametrize("since", ["2026-12-06 9:00", "yesterday", "2026-12-06"])
    def test_a_mistyped_since_is_refused_and_nothing_is_saved(self, tmp_path: Path, since: str) -> None:
        """review-bot P1: an unparseable --since made a wait that never came due."""
        room = make_room(tmp_path)
        proc = run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", since, now="2026-12-06 09:00")
        assert proc.returncode == 2 and "YYYY-MM-DD HH:MM" in proc.stderr
        assert "Reviewer-A" not in (room / "waits.md").read_text() if (room / "waits.md").exists() else True

    def test_nudged_needs_a_draft_and_restarts_the_clock(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", "2026-12-06 09:00", now="2026-12-06 09:00")
        assert run(room, "wait", "nudged", "w1", now="2026-12-06 14:00").returncode == 2
        assert run(room, "wait", "nudged", "w1", "--draft", "Dr0X", now="2026-12-06 14:00").returncode == 0
        assert "draft:Dr0X" in (room / "waits.md").read_text()
        assert "no waits due" in run(room, "wait", "list", "--due", now="2026-12-06 17:59").stdout
        assert "OVERDUE" in run(room, "wait", "list", "--due", now="2026-12-07 09:01").stdout

    def test_hold_and_done(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        run(room, "wait", "add", "--who", "Vendor", "--what", "quote", "--since", "2026-12-06 09:00", now="2026-12-06 09:00")
        assert run(room, "wait", "hold", "w1", "--until", "2026-12-09 09:00", now="2026-12-06 14:00").returncode == 2
        run(room, "wait", "hold", "w1", "--until", "2026-12-09 09:00", "--why", "on leave", now="2026-12-06 14:00")
        assert "no waits due" in run(room, "wait", "list", "--due", now="2026-12-08 10:00").stdout
        assert "OVERDUE" in run(room, "wait", "list", "--due", now="2026-12-09 10:00").stdout
        run(room, "wait", "done", "w1", now="2026-12-09 10:00")
        assert "no waits" in run(room, "wait", "list", now="2026-12-09 10:00").stdout


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
data = json.load(open(os.environ["FAKE_GH"]))
a = sys.argv[1:]
if a[:2] == ["search", "prs"]:
    print(json.dumps(data["owned"]))
elif a[:2] == ["pr", "view"]:
    print(json.dumps(data["view"][a[2]]))
elif a[:1] == ["api"]:
    num = a[1].split("/")[4]
    for ev in data["timeline"].get(num, []):
        print(json.dumps(ev))
else:
    sys.exit(3)
'''


def fake_gh(tmp_path: Path, data: dict) -> dict:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "gh.json").write_text(json.dumps(data))
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH": str(tmp_path / "gh.json")}


def gh_data(reviewers: list, timeline: list, owned=(443,)) -> dict:
    return {"owned": [{"number": n, "repository": {"nameWithOwner": "org/demo"}, "url": f"u/{n}"} for n in owned],
            "view": {str(n): {"url": f"https://github.com/org/demo/pull/{n}", "title": "t",
                              "reviewRequests": reviewers,
                              "commits": [{"committedDate": "2026-12-06T08:00:00Z"}]} for n in owned},
            "timeline": {str(n): timeline for n in owned}}


class TestWaitSync:
    def test_a_re_request_after_an_earlier_review_stays_open_from_the_latest_request(self, tmp_path: Path) -> None:
        """Review KEEP #3 (the re-request case): reviewed, then re-requested: the new request is the wait."""
        room = make_room(tmp_path)
        env = fake_gh(tmp_path, gh_data(
            [{"__typename": "User", "login": "reviewer-a"}, {"__typename": "User", "login": "review-bot"},
             {"__typename": "Bot", "login": "copilot"}],
            [{"l": "reviewer-a", "t": None, "at": "2026-12-01T08:00:00Z"},
             {"l": "reviewer-a", "t": None, "at": "2026-12-06T16:10:00Z"}]))
        out = run(room, "wait", "sync", now="2026-12-06 17:00", env_extra=env)
        assert out.returncode == 0, out.stderr
        text = (room / "waits.md").read_text()
        assert "gh:org/demo#443:reviewer-a" in text and "2026-12-06 16:10" in text
        assert "review-bot" not in text.split("|---|")[1] and "copilot" not in text  # ignored + bots
        assert "Synced: 2026-12-06 17:00" in text

    def test_a_reviewer_leaving_review_requests_or_a_merged_pr_closes_the_row(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        tl = [{"l": "Reviewer-B", "t": None, "at": "2026-12-06T10:00:00Z"}]
        env = fake_gh(tmp_path, gh_data([{"__typename": "User", "login": "Reviewer-B"}], tl, owned=(443, 461)))
        run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env)
        assert (room / "waits.md").read_text().count("| Reviewer-B | review") == 2
        run(room, "wait", "add", "--who", "Vendor", "--what", "quote", now="2026-12-06 11:00")
        data = gh_data([], tl, owned=(443,))                   # #461 merged; Reviewer-B reviewed #443
        env = fake_gh(tmp_path, data)
        out = run(room, "wait", "sync", now="2026-12-06 12:00", env_extra=env).stdout
        text = (room / "waits.md").read_text()
        assert "Reviewer-B" not in text.split("|---|")[1] and "-2" in out
        assert "w1 | Vendor" in text                           # hand-added rows stay

    def test_a_failing_gh_is_unverified_and_not_synced(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        env = fake_gh(tmp_path, {})
        proc = run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env)
        assert proc.returncode == 1 and "UNVERIFIED" in proc.stderr
        assert not (room / "waits.md").exists()

    @pytest.mark.parametrize("limit,owned", [(["--limit", "2"], (443, 461)), (["--limit=2"], (443, 461)),
                                             ([], tuple(range(1, 31)))])
    def test_a_result_that_fills_the_search_limit_is_refused_and_waits_stay(self, tmp_path: Path, limit, owned) -> None:
        """review-bot P1: a capped owned-PR list must not close the waits of PRs it left out (gh default limit: 30)."""
        argv = ["gh", "search", "prs", "--author", "@me", "--repo", "org/demo", *limit]
        room = make_room(tmp_path, routines={"owned_prs_argv": argv, "ignore_reviewers": []})
        tl = [{"l": "Reviewer-B", "t": None, "at": "2026-12-06T10:00:00Z"}]
        env = fake_gh(tmp_path, gh_data([{"__typename": "User", "login": "Reviewer-B"}], tl, owned=owned))
        proc = run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env)
        assert proc.returncode == 1 and "UNVERIFIED" in proc.stderr and "truncated" in proc.stderr
        assert not (room / "waits.md").exists()  # nothing written, so no wait closed

    def test_empty_repo_table_runs_no_search_tracks_nothing_and_eod_close_is_not_blocked(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, routines={"owned_prs_argv": [], "ignore_reviewers": []})
        env = fake_gh(tmp_path, {})  # any gh call would fail; none may be made
        proc = run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env)
        assert proc.returncode == 0, proc.stderr
        assert "no repo table: no review waits tracked" in proc.stdout and "+0 -0" in proc.stdout
        synced, rows = ctl.load_waits(room)
        assert synced is not None and rows == []

    def test_empty_repo_table_closes_stale_gh_waits_but_keeps_manual_ones(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, routines={"owned_prs_argv": [], "ignore_reviewers": []})
        ctl.save_waits(room, T("2026-12-06 10:00"), [
            {"id": "gh:other/lane#1:x", "who": "x", "what": "review", "since": "2026-12-06 09:00", "nudge": "", "hold": ""},
            {"id": "w1", "who": "Reviewer-A", "what": "manual", "since": "2026-12-06 09:00", "nudge": "", "hold": ""}])
        proc = run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=fake_gh(tmp_path, {}))
        assert proc.returncode == 0 and "-1" in proc.stdout, proc.stderr
        assert [x["id"] for x in ctl.load_waits(room)[1]] == ["w1"]

    def test_an_unscoped_owned_pr_argv_is_refused_and_no_search_runs(self, tmp_path: Path) -> None:
        argv = ["gh", "search", "prs", "--author", "@me", "--state", "open", "--limit", "100"]
        room = make_room(tmp_path, routines={"owned_prs_argv": argv, "ignore_reviewers": []})
        proc = run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=fake_gh(tmp_path, {}))
        assert proc.returncode != 0 and "no --repo/--owner" in proc.stderr
        assert not (room / "waits.md").exists()

    def test_an_owner_scoped_argv_is_accepted(self, tmp_path: Path) -> None:
        argv = ["gh", "search", "prs", "--author", "@me", "--owner", "org", "--limit", "5"]
        room = make_room(tmp_path, routines={"owned_prs_argv": argv, "ignore_reviewers": []})
        env = fake_gh(tmp_path, gh_data([], [], owned=(443,)))
        assert run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env).returncode == 0

    def test_a_result_under_the_search_limit_syncs(self, tmp_path: Path) -> None:
        argv = ["gh", "search", "prs", "--author", "@me", "--repo", "org/demo", "--limit", "3"]
        room = make_room(tmp_path, routines={"owned_prs_argv": argv, "ignore_reviewers": []})
        tl = [{"l": "Reviewer-B", "t": None, "at": "2026-12-06T10:00:00Z"}]
        env = fake_gh(tmp_path, gh_data([{"__typename": "User", "login": "Reviewer-B"}], tl, owned=(443, 461)))
        assert run(room, "wait", "sync", now="2026-12-06 11:00", env_extra=env).returncode == 0


# ---------------------------------------------------------------- sweep / close with a routine
def morning_room(tmp_path: Path, sources=None) -> tuple[Path, dict]:
    room = make_room(tmp_path, sources)
    env = fake_gh(tmp_path, gh_data([], []))
    return room, env


class TestMorningClose:
    NOW = "2026-12-06 09:05"

    def test_each_check_refuses_with_exit_7_then_the_row_carries_the_routine(self, tmp_path: Path) -> None:
        merged = py_source("prs-merged", "print('[{\"number\": 450}]')")
        room, env = morning_room(tmp_path, [merged, {"id": "vault", "kind": "agent", "how": "read hot.md",
                                                     "routines": ["morning"]}])
        out = run(room, "sweep", now=self.NOW).stdout
        assert "ROUTINE morning" in out and "vault: read hot.md" in out
        assert run(room, "close", "--set", "vault=0", now=self.NOW).returncode == 4  # #443's board check first
        write_board(room, self.NOW, "\n## 🟡 IN FLIGHT  (1/3)\n| id | task |\n|---|---|\n| T1 | PROJ #450 x |\n")
        proc = run(room, "close", "--set", "vault=0", now=self.NOW)
        assert proc.returncode == 7
        for need in ("no card", "waits not synced"):
            assert need in proc.stderr
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        assert run(room, "card", "--routine", "morning", now=self.NOW).returncode == 0
        proc = run(room, "close", "--set", "vault=0", now=self.NOW)
        assert proc.returncode == 7 and "#450" in proc.stderr and "IN FLIGHT" in proc.stderr  # KEEP #8
        write_board(room, self.NOW, "")
        state = room / "STATE.md"
        state.write_text(state.read_text().replace("| T1 | PROJ #450 x |", ""))
        touch(state, self.NOW)
        proc = run(room, "close", "--set", "vault=0", now=self.NOW)
        assert proc.returncode == 0, proc.stderr
        assert "routine:morning" in (room / "sweeps.md").read_text()
        assert due(room, "2026-12-06 10:00") == ""

    def test_card_checked_line_counts_every_source_and_close_refuses_without_it(self, tmp_path: Path) -> None:
        down = py_source("gmail", "import sys; sys.exit('no auth')")
        room, env = morning_room(tmp_path, [py_source("prs-open", "print('[{\"number\": 1}, {\"number\": 2}]')"), down,
                                            {"id": "vault", "kind": "agent", "how": "read hot.md",
                                             "routines": ["morning"]}])
        run(room, "sweep", now=self.NOW)
        write_board(room, self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        # no card yet: a routine close refuses, and says the card is missing
        assert run(room, "close", "--set", "vault=3", now=self.NOW).returncode == 7
        # a card built before the agent source was read says so, and a close refuses that stale line
        stale = run(room, "card", "--routine", "morning", now=self.NOW).stdout
        assert "vault 3" in stale  # the failed close above kept the hand count in the open sweep
        out = run(room, "card", "--routine", "morning", "--set", "vault=4", now=self.NOW).stdout
        line = next(ln for ln in out.splitlines() if ln.startswith("Checked:"))
        assert line.startswith("Checked: gmail UNVERIFIED ") and "no auth" in line
        assert " · prs-open 2 · vault 4" in line  # a source that failed is never "nothing new"
        assert run(room, "close", now=self.NOW).returncode == 0

    def test_close_refuses_a_card_with_no_or_a_stale_checked_line(self, tmp_path: Path) -> None:
        room, env = morning_room(tmp_path, [{"id": "vault", "kind": "agent", "how": "read hot.md",
                                             "routines": ["morning"]}])
        run(room, "sweep", now=self.NOW)
        write_board(room, self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        run(room, "card", "--routine", "morning", "--unverified", "vault=no access", now=self.NOW)
        card = room / "cards" / "2026-12-06-morning.md"
        assert "Checked: vault UNVERIFIED no access" in card.read_text()
        good = card.read_text()
        card.write_text("\n".join(ln for ln in good.splitlines() if not ln.startswith("Checked:")) + "\n")
        touch(card, self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "no `Checked:` line" in proc.stderr
        card.write_text(good.replace("vault UNVERIFIED no access", "vault 0"))
        touch(card, self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "stale" in proc.stderr
        card.write_text(good)
        touch(card, self.NOW)
        assert run(room, "close", now=self.NOW).returncode == 0

    def test_anchor_sequence_the_hook_names_closes_with_a_nonempty_sweep(self, tmp_path: Path) -> None:
        room, env = morning_room(tmp_path, [py_source("prs-open", "print('[{\"number\": 1}]')")])
        now = "2026-12-06 13:01"
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        write_board(room, now)
        line = ctl.routine_line(room, watch(room), T(now), "close")
        assert line.startswith("ROUTINE DUE: anchor"), line
        steps = [m for m in re.findall(r"`[^`]*manager_ctl\.py[^`]* (sweep|card)\b", line)]
        assert steps == ["sweep", "card"], line  # the card is built after the sweep it reports on
        for step in steps:
            assert run(room, step, "--routine", "anchor", now=now).returncode == 0
        proc = run(room, "close", now=now)
        assert proc.returncode == 0, proc.stderr

    def test_card_refuses_while_sweep_lock_is_held(self, tmp_path: Path) -> None:
        import fcntl
        room, _ = morning_room(tmp_path, [{"id": "vault", "kind": "agent", "how": "read hot.md",
                                           "routines": ["morning"]}])
        run(room, "sweep", now=self.NOW)
        fd = os.open(str(room / "sweep.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = run(room, "card", "--routine", "morning", "--set", "vault=1", now=self.NOW)
            assert proc.returncode == 6, (proc.returncode, proc.stderr)
        finally:
            os.close(fd)

    def test_routine_sources_stay_out_of_ordinary_sweeps(self, tmp_path: Path) -> None:
        room, _ = morning_room(tmp_path, [{"id": "vault", "kind": "agent", "how": "read hot.md",
                                           "routines": ["morning"]}])
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        out = run(room, "sweep", now="2026-12-06 10:00").stdout
        assert "vault" not in out and "ROUTINE" not in out
        assert run(room, "close", now="2026-12-06 10:00").returncode == 0

    def test_an_overdue_wait_blocks_the_morning(self, tmp_path: Path) -> None:
        room, env = morning_room(tmp_path)
        run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", "2026-12-02 09:00", now=self.NOW)
        run(room, "sweep", now=self.NOW)
        write_board(room, self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        run(room, "card", "--routine", "morning", now=self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "overdue" in proc.stderr
        run(room, "wait", "nudged", "w1", "--draft", "Dr0", now=self.NOW)
        assert run(room, "close", now=self.NOW).returncode == 0

    def test_unverified_sources_mark_the_routine_degraded(self, tmp_path: Path) -> None:
        """Review KEEP #6: the row and the card say DEGRADED; retro counts it."""
        room, env = morning_room(tmp_path, [py_source("gh-down", "import sys; sys.exit(1)")])
        run(room, "sweep", now=self.NOW)
        write_board(room, self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        assert "DEGRADED" in run(room, "card", "--routine", "morning", now=self.NOW).stdout
        assert run(room, "close", now=self.NOW).returncode == 0
        assert "routine:morning DEGRADED" in (room / "sweeps.md").read_text()
        assert "DEGRADED 1" in run(room, "retro", now=self.NOW).stdout

    def test_three_failed_closes_write_a_failed_row_and_force_keeps_the_routine(self, tmp_path: Path) -> None:
        """Review KEEP #9."""
        room, _ = morning_room(tmp_path)
        run(room, "sweep", now=self.NOW)
        assert run(room, "close", now=self.NOW).returncode == 7
        run(room, "sweep", "--force", now=self.NOW)  # --force carries the routine and its count
        pending = json.loads((room / "sweep.pending.json").read_text())
        assert pending["routine"] == "morning" and pending["routine_fails"] == 1
        assert run(room, "close", now=self.NOW).returncode == 7
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "failed 3 closes" in proc.stderr
        assert not (room / "sweep.pending.json").exists()
        assert "routine:morning FAILED(" in (room / "sweeps.md").read_text()
        assert due(room, "2026-12-06 10:00") == ""  # never loops

    def test_a_failed_routine_row_does_not_move_the_cutoff(self, tmp_path: Path) -> None:
        """review-bot P1: a source first seen in a FAILED sweep must still read from before it."""
        room, _ = morning_room(tmp_path, [py_source("gh-down", "import sys; sys.exit(1)")])
        ledger(room, [row("2026-12-05 08:00")])
        run(room, "sweep", now=self.NOW)
        for _ in range(3):
            run(room, "close", now=self.NOW)
        text = (room / "sweeps.md").read_text()
        assert "routine:morning FAILED(" in text and "gh-down=?" in text
        assert ctl.cutoff(room, T(self.NOW), "gh-down") == T("2026-12-05 08:00")
        assert ctl.cutoff(room, T(self.NOW)) == T("2026-12-05 08:00")


class TestMergedInFlight:
    def check(self, tmp_path: Path, merged: list, board_row: str, multi: bool = False) -> list:
        room = make_room(tmp_path / str(abs(hash((tuple(merged), board_row, multi)))))
        write_board(room, "2026-12-06 09:05", f"\n## 🟡 IN FLIGHT  (1/3)\n| id | task |\n|---|---|\n| T1 | {board_row} |\n")
        sample = json.dumps([{"number": n, "repository": {"nameWithOwner": r}} for r, n in merged])
        pending = {"results": {"lane-merged": {"status": "ok", "count": len(merged), "sample": sample}}}
        return ctl.merged_in_flight(room, pending, "STATE.md", multi_repo=multi)

    def test_same_number_in_another_repo_is_not_a_merge(self, tmp_path: Path) -> None:
        assert self.check(tmp_path, [("acme/a", 42)], "acme/b#42 x") == []
        assert self.check(tmp_path, [("acme/a", 42)], "b#42 x") == []

    def test_qualified_reference_to_the_merged_repo_counts(self, tmp_path: Path) -> None:
        assert self.check(tmp_path, [("acme/a", 42)], "acme/a#42 x") == ["acme/a#42"]
        assert self.check(tmp_path, [("acme/a", 42)], "a#42 x") == ["acme/a#42"]

    def test_bare_number_counts_only_in_a_single_repo_lane(self, tmp_path: Path) -> None:
        assert self.check(tmp_path, [("acme/a", 42)], "PROJ #42 x") == ["#42"]
        assert self.check(tmp_path, [("acme/a", 42)], "PROJ #42 x", multi=True) == []

    def test_single_repo_bare_number_must_be_a_merged_number(self, tmp_path: Path) -> None:
        assert self.check(tmp_path, [("acme/a", 450)], "PROJ #461 x") == []
        assert self.check(tmp_path, [("acme/a", 450)], "PROJ #450 x") == ["#450"]
        assert self.check(tmp_path, [("acme/a", 450)], "PROJ #461 x, acme/a#450") == ["acme/a#450"]

    def test_multi_repo_lane_bare_number_does_not_refuse_close(self, tmp_path: Path) -> None:
        def problems(sub: str, repos: list) -> list:
            src = [{**py_source("lane-merged", "print('[{\"number\": 42, \"repository\": "
                                "{\"nameWithOwner\": \"acme/a\"}}]')"),
                    "argv": [sys.executable, "-c", "print('[{\"number\": 42, \"repository\": "
                             "{\"nameWithOwner\": \"acme/a\"}}]')", *sum((["--repo", r] for r in repos), [])]}]
            room = make_room(tmp_path / sub, src)
            run(room, "sweep", now="2026-12-06 09:05")
            write_board(room, "2026-12-06 09:05", "\n## 🟡 IN FLIGHT  (1/3)\n| id | task |\n|---|---|\n| T1 | x #42 |\n")
            pend = json.loads((room / "sweep.pending.json").read_text())
            return ctl.routine_problems(room, watch(room), pend, T("2026-12-06 09:05"), "STATE.md")
        assert not any("IN FLIGHT" in p for p in problems("m", ["acme/a", "acme/b"]))
        assert any("IN FLIGHT" in p for p in problems("s", ["acme/a"]))


class TestEodClose:
    NOW = "2026-12-06 19:30"

    def eod_room(self, tmp_path: Path, routines=None) -> Path:
        room = make_room(tmp_path, routines=routines)
        ledger(room, [row("2026-12-06 15:00"), row("2026-12-06 09:02", "wakeup · routine:morning")])
        roster = room / "workers.md"
        roster.write_text(roster.read_text() + "| demo-qa | QA #457 | sonnet · medium | #457 · draft | abc | stalled | 2026-12-06 15:00 | 0 |\n")
        touch(roster, "2026-12-06 15:00")
        return room

    def test_eod_needs_retro_workers_waits_and_card_and_stops_no_worker_by_default(self, tmp_path: Path) -> None:
        room = self.eod_room(tmp_path)
        assert watch(room)["routines"].get("eod") is None and ctl.ROUTINE_DEFAULTS["eod"]["stop_workers"] == "none"
        env = fake_gh(tmp_path, gh_data([], []))
        run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", "2026-12-06 16:00", now=self.NOW)
        out = run(room, "sweep", now=self.NOW).stdout
        assert "ROUTINE eod" in out and "stalled ones go on the card" in out
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7
        for need in ("no retro today", "workers.md not written", "fall due before tomorrow", "no card"):
            assert need in proc.stderr
        assert "leave them running" in proc.stderr
        run(room, "retro", now=self.NOW)
        write_board(room, self.NOW)
        touch(room / "workers.md", self.NOW)
        run(room, "wait", "hold", "w1", "--until", "2026-12-08 09:00", "--why", "asked Sunday", now=self.NOW)
        card = run(room, "card", "--routine", "eod", now=self.NOW).stdout
        assert "Silent workers (stop them if you want; eod stops none): demo-qa" in card
        assert "morning at Mon 09:00" in card
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 0, proc.stderr
        assert "STOP" in proc.stdout and "manager_ctl.py wake" not in proc.stdout and "delay=" not in proc.stdout

    def test_eod_needs_a_fresh_wait_sync(self, tmp_path: Path) -> None:
        room = self.eod_room(tmp_path)
        env = fake_gh(tmp_path, gh_data([], []))
        run(room, "wait", "sync", now="2026-12-06 16:30", env_extra=env)  # before the review request that follows
        run(room, "sweep", now=self.NOW)
        run(room, "retro", now=self.NOW)
        write_board(room, self.NOW)
        touch(room / "workers.md", self.NOW)
        run(room, "card", "--routine", "eod", now=self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "waits not synced" in proc.stderr
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 0, proc.stderr

    def test_empty_repo_table_leaves_no_waits_to_block_eod_close(self, tmp_path: Path) -> None:
        room = self.eod_room(tmp_path, routines={"owned_prs_argv": [], "ignore_reviewers": []})
        env = fake_gh(tmp_path, {})  # no gh call may happen
        run(room, "sweep", now=self.NOW)
        proc = run(room, "wait", "sync", now=self.NOW, env_extra=env)
        assert proc.returncode == 0 and "no repo table" in proc.stdout
        run(room, "retro", now=self.NOW)
        write_board(room, self.NOW)
        touch(room / "workers.md", self.NOW)
        run(room, "card", "--routine", "eod", now=self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 0, proc.stderr

    def test_a_nudge_drafted_at_eod_clears_the_wait_check(self, tmp_path: Path) -> None:
        """A nudge tonight comes due at tomorrow's start + nudge_after: that is not *before* it."""
        room = self.eod_room(tmp_path)
        env = fake_gh(tmp_path, gh_data([], []))
        run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", "2026-12-06 16:00", now=self.NOW)
        run(room, "sweep", now=self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        run(room, "retro", now=self.NOW)
        write_board(room, self.NOW)
        touch(room / "workers.md", self.NOW)
        run(room, "card", "--routine", "eod", now=self.NOW)
        assert "fall due before tomorrow" in run(room, "close", now=self.NOW).stderr
        run(room, "wait", "nudged", "w1", "--draft", "Dr0", now=self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 0, proc.stderr

    def _eod_ready_with_wait(self, tmp_path: Path) -> Path:
        room = self.eod_room(tmp_path)
        env = fake_gh(tmp_path, gh_data([], []))
        run(room, "wait", "add", "--who", "Reviewer-A", "--what", "x", "--since", "2026-12-06 16:00", now=self.NOW)
        run(room, "sweep", now=self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=env)
        run(room, "retro", now=self.NOW)
        write_board(room, self.NOW)
        touch(room / "workers.md", self.NOW)
        run(room, "card", "--routine", "eod", now=self.NOW)
        return room

    def test_a_hold_ending_before_the_horizon_but_after_now_clears_eod(self, tmp_path: Path) -> None:
        """Due Mon 10:00, horizon Mon 13:00: a hold to Mon 11:00 is a decision taken, not a refusal."""
        room = self._eod_ready_with_wait(tmp_path)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "fall due before tomorrow" in proc.stderr
        assert "(2026-12-07 13:00 UTC)" in proc.stderr  # the refusal names the horizon
        run(room, "wait", "hold", "w1", "--until", "2026-12-07 11:00", "--why", "asked", now=self.NOW)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 0, proc.stderr

    def test_an_unheld_wait_due_before_the_horizon_still_refuses_eod(self, tmp_path: Path) -> None:
        room = self._eod_ready_with_wait(tmp_path)
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "1 wait(s) fall due before tomorrow" in proc.stderr and "w1" in proc.stderr

    def test_a_hold_already_in_the_past_does_not_exempt_at_eod(self, tmp_path: Path) -> None:
        room = self._eod_ready_with_wait(tmp_path)
        run(room, "wait", "hold", "w1", "--until", "2026-12-06 18:00", "--why", "stale", now="2026-12-06 17:00")
        proc = run(room, "close", now=self.NOW)
        assert proc.returncode == 7 and "fall due before tomorrow" in proc.stderr

    def test_stalled_is_an_opt_in(self, tmp_path: Path) -> None:
        room = self.eod_room(tmp_path, routines={"eod": {"stop_workers": "stalled"}})
        run(room, "sweep", now=self.NOW)
        run(room, "wait", "sync", now=self.NOW, env_extra=fake_gh(tmp_path, gh_data([], [])))
        assert "stop only stalled ones" in run(room, "close", now=self.NOW).stderr
        assert "Silent workers" not in run(room, "card", "--routine", "eod", now=self.NOW).stdout


# ---------------------------------------------------------------- report-only gate
class TestRoutineGate:
    def pretool(self, room: Path, command: str) -> str:
        data = {"session_id": SESSION, "tool_name": "Bash", "tool_input": {"command": command}}
        out = run(room, "pretool", now="2026-12-06 09:05", stdin=json.dumps(data)).stdout.strip()
        return json.loads(out)["hookSpecificOutput"].get("permissionDecisionReason", "") if out else ""

    @pytest.mark.parametrize("cmd", ["git push origin feat/x", "gh pr merge 443 --merge", "gh pr comment 1 -b hi",
                                     "cd x; gh api -X POST repos/o/r/issues/1/comments -f body=x",
                                     "timeout 60 gh pr review 4 --approve"])
    def test_writes_are_denied_while_a_routine_is_open(self, tmp_path: Path, cmd: str) -> None:
        """Review KEEP #7: routines are report-only, in code."""
        room = make_room(tmp_path)
        assert self.pretool(room, cmd) == ""                       # no routine open: not this gate's job
        run(room, "sweep", now="2026-12-06 09:05")
        assert "while routine `morning` is open" in self.pretool(room, cmd)

    @pytest.mark.parametrize("cmd", ["gh api repos/o/r/issues/1/comments -f body=hi",
                                     "gh api repos/o/r/issues/1/comments -F body=hi",
                                     "gh api repos/o/r/issues/1/comments --raw-field body=hi",
                                     "gh api repos/o/r/issues/1/comments --field=body=hi",
                                     "gh api repos/o/r/issues/1/comments --input body.json"])
    def test_gh_api_with_fields_is_an_implicit_post(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert "while routine `morning` is open" in self.pretool(room, cmd)

    def test_gh_api_explicit_get_with_fields_and_plain_reads_pass(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert self.pretool(room, "gh api -X GET search/issues -f q=x") == ""
        assert self.pretool(room, "gh api --method=GET search/issues -F q=x") == ""
        assert self.pretool(room, "gh api repos/o/r") == ""

    @pytest.mark.parametrize("cmd", ["git -c push.default=current -C /repo push origin",   # review-bot P1 on #462
                                     "git -C /repo push", "git --git-dir /r/.git --work-tree /r push",
                                     "git --git-dir=/r/.git push", "git -c=x push",
                                     "gh api -XPUT repos/o/r/pulls/443/merge",               # review-bot P1 on #462
                                     "gh api -Xpost repos/o/r/issues/1/comments", "gh api -X=PUT repos/o/r/x",
                                     "gh api --method=put repos/o/r/x", "gh pr -R o/r merge 443"])
    def test_global_options_and_attached_values_do_not_hide_a_write(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert "while routine `morning` is open" in self.pretool(room, cmd)

    @pytest.mark.parametrize("cmd", ["git -C /repo status", "git -c push.default=current -C /repo log -1",
                                     "gh api -XGET repos/o/r/pulls/443", "gh api -X=get search/issues -f q=x"])
    def test_global_options_and_attached_reads_pass(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert self.pretool(room, cmd) == ""

    @pytest.mark.parametrize("cmd", ["bash -c 'git push origin feat/x'", "sh -lc 'gh pr merge 4'",
                                     "eval 'git push origin x'", "bash <<< 'git push origin x'",
                                     "bash -c \"bash -c 'gh api -X POST repos/o/r/issues/1/comments'\"",
                                     "bash -c 'gh api repos/o/r/issues/1/comments -f body=hi'"])
    def test_a_nested_shell_does_not_hide_a_write(self, tmp_path: Path, cmd: str) -> None:
        """review-bot P1 on #462: `bash -c '<write>'` is still the write."""
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert "while routine `morning` is open" in self.pretool(room, cmd)

    def test_a_nested_shell_read_passes(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert self.pretool(room, "bash -c 'git log -1; gh api repos/o/r'") == ""

    def test_reads_pass_during_a_routine(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        run(room, "sweep", now="2026-12-06 09:05")
        assert self.pretool(room, "gh pr view 443 --json reviewRequests; git log -1; gh api repos/o/r") == ""


# ---------------------------------------------------------------- card, doctor, wake
class TestCardDoctorWake:
    def test_anchor_duties_card_is_short_and_written(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        out = run(room, "card", "--routine", "anchor", now="2026-12-06 13:05").stdout
        card = (room / "cards" / "2026-12-06-anchor.md").read_text().splitlines()
        assert len(card) <= 12 and "lane: demo" in card[1] and "Never:" in card[-1]
        assert "duties card" in out
        assert any(ln.startswith("Checked:") for ln in card)

    def test_doctor_fails_a_missed_morning_and_warns_a_missed_eod(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 15:00")])
        out = run(room, "doctor", now="2026-12-07 10:30").stdout
        assert "no morning routine" not in out and "WARN" in out and "no eod" in out
        assert "no morning routine" in run(room, "doctor", now="2026-12-07 11:05").stdout


# ---------------------------------------------------------------- hooks
class TestHooks:
    def prompt(self, room: Path, now: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["REP_KIT_HOOK_NOW"] = now.replace(" ", "T") + ":00Z"
        data = {"session_id": SESSION, "session_title": "demo-manager", "prompt": "status?",
                "hook_event_name": "UserPromptSubmit", "cwd": str(room.parent)}
        return subprocess.run([sys.executable, "-I", str(LEDGER_PY), "hook-prompt", "--agent-id", "demo-manager",
                               "--room", str(room)], input=json.dumps(data), capture_output=True, text=True, env=env)

    def test_the_first_prompt_of_a_workday_gets_the_morning_line(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        out = json.loads(self.prompt(room, "2026-12-06 09:30").stdout)
        ctx = out["hookSpecificOutput"]["additionalContext"]
        assert "📬 filed A1" in ctx and "ROUTINE DUE: morning" in ctx and "3 lines or fewer first" in ctx

    def test_idle_is_measured_from_the_previous_prompt(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        self.prompt(room, "2026-12-06 09:10")
        assert "ROUTINE" not in self.prompt(room, "2026-12-06 09:20").stdout
        ctx = json.loads(self.prompt(room, "2026-12-06 11:00").stdout)["hookSpecificOutput"]["additionalContext"]
        assert "ROUTINE DUE: anchor" in ctx and "card" in ctx

    def test_a_watch_firing_prompt_never_gets_the_anchor_line(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger(room, [row("2026-12-06 09:02", "wakeup · routine:morning")])
        self.prompt(room, "2026-12-06 09:10")
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["REP_KIT_HOOK_NOW"] = "2026-12-06T12:00:00Z"
        data = {"session_id": SESSION, "session_title": "demo-manager", "prompt": "⏰ demo-manager watch firing",
                "hook_event_name": "UserPromptSubmit", "cwd": str(room.parent)}
        out = subprocess.run([sys.executable, "-I", str(LEDGER_PY), "hook-prompt", "--agent-id", "demo-manager",
                              "--room", str(room)], input=json.dumps(data), capture_output=True, text=True, env=env)
        assert "recorded" in out.stdout and "ROUTINE" not in out.stdout

    def test_a_broken_routine_check_still_files_the_ask(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, routines={"anchor": "not a mapping"})
        out = json.loads(self.prompt(room, "2026-12-06 09:30").stdout)
        assert "📬 filed A1" in out["hookSpecificOutput"]["additionalContext"]
        assert "ROUTINE" not in out["hookSpecificOutput"]["additionalContext"]
        assert '"id": "A1"' in (room / "asks.jsonl").read_text()

    def test_session_start_carries_the_due_line(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        skill = tmp_path / "SKILL.md"
        skill.write_text("---\nname: demo-representative\n---\n<!-- manager-contract:start -->\nC\n"
                         "<!-- manager-contract:end -->\n")
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["REP_KIT_HOOK_NOW"] = "2026-12-06T09:30:00Z"
        data = {"session_id": SESSION, "session_title": "demo-manager", "source": "resume",
                "hook_event_name": "SessionStart", "cwd": "/tmp"}
        proc = subprocess.run([sys.executable, str(HOOK), "--agent-id", "demo-manager", "--room", str(room),
                               "--skill-md", str(skill)], input=json.dumps(data), capture_output=True,
                              text=True, env=env)
        assert "ROUTINE DUE: morning" in json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


# ---------------------------------------------------------------- band counts only in-lane PRs
class TestLaneScopedBand:
    ARGV = ["gh", "search", "prs", "--author", "@me", "--state", "open", "--repo", "org/demo"]

    @staticmethod
    def prs(*repos: str) -> str:
        return json.dumps([{"number": i + 1, "repository": {"nameWithOwner": r}} for i, r in enumerate(repos)])

    def fake_gh(self, tmp_path: Path, monkeypatch, out: str) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!/bin/sh\ncat <<'EOF'\n{out}\nEOF\n")
        (bin_dir / "gh").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def count(self, tmp_path: Path, monkeypatch, out: str) -> int:
        self.fake_gh(tmp_path, monkeypatch, out)
        room = make_room(tmp_path)
        src = {"id": "prs-updated", "kind": "cmd", "argv": self.ARGV, "count": "json"}
        res = ctl.run_source(src, "2026-12-06T00:00:00Z", watch(room), room)
        assert res["status"] == "ok", res
        return res["count"]

    def test_out_of_lane_prs_are_not_events(self, tmp_path: Path, monkeypatch) -> None:
        assert self.count(tmp_path, monkeypatch, self.prs("other/foreign", "Other/Thing")) == 0

    def test_only_the_in_lane_pr_counts(self, tmp_path: Path, monkeypatch) -> None:
        assert self.count(tmp_path, monkeypatch, self.prs("other/foreign", "Org/Demo")) == 1

    def test_band_ignores_out_of_lane_events_and_in_lane_events_never_wake_outside_hours(self, tmp_path: Path,
                                                                           monkeypatch) -> None:
        room = make_room(tmp_path)
        w = watch(room)
        w["calendar"]["overnight"] = True  # deprecated and ignored
        night = T("2026-12-06 20:30")  # Sunday, after 19:00
        foreign = ctl.lane_scoped(self.ARGV, self.prs("other/foreign", "other/x"))
        assert ctl.count_of(foreign, "json") == 0
        assert ctl.band(room, w, night, events_now=0)[0] != "tight"
        mine = ctl.lane_scoped(self.ARGV, self.prs("other/foreign", "org/demo"))
        assert ctl.band(room, w, night, events_now=ctl.count_of(mine, "json"))[:2] == ("dead", None)  # after hours: STOP

    @pytest.mark.parametrize("flags", [
        ["--repo", "org/a,org/b"],
        ["--repo", "org/a", "--repo", "org/b"],
        ["--repo=org/a,org/b"],
        ["--repo", "org/a,org/c", "--repo", "org/b"],
    ])
    def test_comma_separated_and_repeated_repo_flags_scope_alike(self, flags) -> None:
        argv = ["gh", "search", "prs", *flags, "--json", "repository"]
        kept = json.loads(ctl.lane_scoped(argv, self.prs("org/a", "org/b", "other/x")))
        assert [p["repository"]["nameWithOwner"] for p in kept] == ["org/a", "org/b"]

    def test_comma_separated_repo_counts_as_multi_repo(self) -> None:
        argv = ["gh", "search", "prs", "--repo", "org/a,org/b"]
        assert ctl.csv_flag_values(argv, "--repo") == ["org/a", "org/b"]

    def test_non_gh_and_unscoped_output_pass_through(self) -> None:
        out = self.prs("other/foreign")
        assert ctl.lane_scoped(["python3", "x.py"], out) == out
        assert ctl.lane_scoped(["gh", "search", "prs", "--author", "@me"], out) == out

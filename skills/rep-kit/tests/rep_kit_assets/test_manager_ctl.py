"""manager_ctl.py: each test pins a promise the manager loop used to keep only in prose.

The failures seen in a live manager (skills-manager, 2026-11-30) are the cases:
STATE.md left as the seed, a `/skill` wakeup prompt, launches without effort or
Kind, an overnight hourly watch, a skipped Slack read, a 600 s GitHub hang, a
stale hand-typed cutoff and ledger rows written under the wrong table.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[2]
CTL = KIT / "assets" / "manager_ctl.py"
SEEDS = KIT / "templates" / "representative" / "team-room"
SESSION = "sess-manager-1"
NOW = "2026-12-01 10:00"   # a Tuesday, inside a mon-fri 09:00-18:00 UTC calendar


def run(room: Path, *args: str, stdin: str = "", now: str = NOW) -> subprocess.CompletedProcess:
    env = {**os.environ, "REP_KIT_HOOK_NOW": now}
    env.pop("CLAUDE_PROJECT_DIR", None)
    return subprocess.run([sys.executable, str(CTL), args[0], "--room", str(room), *args[1:]],
                          input=stdin, capture_output=True, text=True, env=env, timeout=60)


def load_ctl():
    spec = importlib.util.spec_from_file_location("manager_ctl_under_test", CTL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_room(tmp_path: Path, sources: list | None = None) -> Path:
    room = tmp_path / "room"
    room.mkdir(parents=True)
    for name in ("STATE.md", "sweeps.md", "workers.md", "model-routing.md"):
        text = (SEEDS / name).read_text(encoding="utf-8")
        text = text.replace("Checked: <date>", "Checked: 2026-11-30")
        (room / name).write_text(text, encoding="utf-8")
    (room / "manager.session").write_text(SESSION + "\n")
    watch = {"agent_id": "demo-manager",
             "calendar": {"tz": "UTC", "days": "mon-fri", "hours": "09:00-18:00"},
             "bands": {"tight": 300, "normal": 1800, "quiet": 3600, "dead": 3600},
             "mailbox_glob": "", "sources": sources if sources is not None else []}
    (room / "watch.json").write_text(json.dumps(watch))
    return room


def write_board(room: Path, at: str = "2026-12-01 10:02") -> None:
    """Write the board as the manager would during a sweep: header line and file time."""
    state = room / "STATE.md"
    text = state.read_text()
    if "updated <date/time>" in text:
        text = text.replace("updated <date/time>", f"updated {at}")
    state.write_text(text)
    t = dt.datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc).timestamp()
    os.utime(state, (t, t))


def pretool(room: Path, tool: str, tool_input: dict, **extra) -> dict | None:
    data = {"session_id": SESSION, "tool_name": tool, "tool_input": tool_input, **extra}
    out = run(room, "pretool", "--claude-cmd", "c", stdin=json.dumps(data)).stdout.strip()
    return json.loads(out) if out else None


def denied(result: dict | None) -> str:
    if not result:
        return ""
    out = result["hookSpecificOutput"]
    return out["permissionDecisionReason"] if out.get("permissionDecision") == "deny" else ""


BRIEF = "Kind: review\nModel: opus\nEffort: medium\nReview PR #12. Return: verdict."


class TestLaunchGate:
    def test_agent_launch_without_effort_or_kind_is_denied(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        reason = denied(pretool(room, "Agent", {"prompt": "fix the bug", "model": "sonnet"}))
        assert "effort" in reason and "Kind" in reason
        assert "\tdeny\t" in (room / "launch.log").read_text()

    def test_complete_launch_on_the_table_is_allowed_and_logged(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        result = pretool(room, "Agent", {"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert result is None
        assert "\tallow\t" in (room / "launch.log").read_text()

    def test_model_off_the_kind_row_needs_an_off_table_line(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        prompt = "Kind: mechanical\nList the files."
        assert "not the table's" in denied(pretool(room, "Agent", {"prompt": prompt, "model": "opus",
                                                                   "effort": "low"}))
        prompt += "\noff-table: the repo is huge, haiku context is too small"
        assert pretool(room, "Agent", {"prompt": prompt, "model": "opus", "effort": "low"}) is None

    def test_unknown_kind_is_denied(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        reason = denied(pretool(room, "Agent", {"prompt": "Kind: vibes\n", "model": "opus", "effort": "medium"}))
        assert "not a model-routing.md row" in reason

    def test_unknown_kind_refusal_lists_every_valid_kind_with_model_and_effort(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        reason = denied(pretool(room, "Agent", {"prompt": "Kind: vibes\n", "model": "sonnet",
                                                "effort": "medium"}))
        assert "`impl-thin` sonnet/medium" in reason and "`review` opus/medium" in reason

    def test_mismatch_refusal_prints_the_exact_line_and_params_in_one_message(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        reason = denied(pretool(room, "Agent", {"prompt": "Kind: mechanical\nList.", "model": "opus",
                                                "effort": "high"}))
        assert "`Model: haiku \u00b7 Effort: low`" in reason
        assert 'model="haiku", effort="low"' in reason
        assert reason.count("not the table's") == 2 and reason.count("Use exactly") == 1

    def test_unknown_kind_refusal_names_the_closest_row(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        reason = denied(pretool(room, "Agent", {"prompt": "Kind: research-webx\n", "model": "sonnet",
                                                "effort": "medium"}))
        assert "Closest: `research-web`" in reason

    @pytest.mark.parametrize("alias,model,effort", [
        ("research", "sonnet", "medium"), ("lookup", "sonnet", "medium"),
        ("implementation", "sonnet", "medium"), ("build", "sonnet", "medium"),
        ("impl-mechanical", "haiku", "low")])
    def test_common_kind_alias_resolves_to_its_row(self, tmp_path: Path, alias: str, model: str,
                                                   effort: str) -> None:
        room = make_room(tmp_path)
        ti = {"prompt": f"Kind: {alias}\nDo it.", "model": model, "effort": effort}
        assert pretool(room, "Agent", ti) is None
        assert f"kind=" in (room / "launch.log").read_text().splitlines()[-1]
        wrong = denied(pretool(room, "Agent", {**ti, "effort": "xhigh"}))
        assert f"relaunch with model: {model}, effort: {effort}" in wrong

    def test_alias_whose_target_row_is_absent_is_still_refused(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        table = (room / "model-routing.md").read_text()
        (room / "model-routing.md").write_text("\n".join(l for l in table.splitlines()
                                                       if "`research-web`" not in l))
        ti = {"prompt": "Kind: research\n", "model": "sonnet", "effort": "medium"}
        assert "not a model-routing.md row" in denied(pretool(room, "Agent", ti))

    def test_refusals_name_the_exact_fix(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        missing = denied(pretool(room, "Agent", {"prompt": "Kind: review\n", "model": "opus"}))
        assert "relaunch with model: opus, effort: medium" in missing
        wrong = denied(pretool(room, "Agent", {"prompt": "Kind: review\n", "model": "opus", "effort": "high"}))
        assert "relaunch with model: opus, effort: medium" in wrong

    def test_missing_model_or_effort_still_denies(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert "effort" in denied(pretool(room, "Agent", {"prompt": "Kind: review\n", "model": "opus"}))

    def test_brief_file_named_in_the_prompt_counts(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "briefs").mkdir()
        (room / "briefs" / "pr12.md").write_text(BRIEF)
        result = pretool(room, "Agent", {"prompt": f"Read {room}/briefs/pr12.md and do it",
                                         "model": "claude-opus-5-5", "effort": "medium"})
        assert result is None

    def test_bg_launch_through_the_alias_needs_model_and_effort(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        cmd = 'c --bg -n demo-pr12 --model claude-opus-5-5 "Kind: review. Read briefs/pr12.md"'
        assert "effort" in denied(pretool(room, "Bash", {"command": cmd}))
        cmd = 'c --bg -n demo-pr12 --model claude-opus-5-5 --effort medium "Kind: review"'
        assert pretool(room, "Bash", {"command": cmd}) is None
        assert pretool(room, "Bash", {"command": "git status"}) is None

    def test_skill_reinjecting_wakeup_prompt_is_denied(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert "starts with `/`" in denied(pretool(room, "ScheduleWakeup",
                                                   {"prompt": "/skills-representative sweep"}))
        assert "chars" in denied(pretool(room, "ScheduleWakeup", {"prompt": "x" * 600}))
        assert pretool(room, "ScheduleWakeup", {"prompt": "demo watch: run manager_ctl.py sweep"}) is None

    @pytest.mark.parametrize("extra", [{"session_id": "someone-else"}, {"agent_id": "sub-1"}])
    def test_other_sessions_and_subagents_are_never_gated(self, tmp_path: Path, extra: dict) -> None:
        room = make_room(tmp_path)
        data = {"session_id": SESSION, "tool_name": "Agent", "tool_input": {"prompt": "x"}, **extra}
        assert run(room, "pretool", stdin=json.dumps(data)).stdout.strip() == ""

    def test_bad_input_fails_open(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        proc = run(room, "pretool", stdin="not json")
        assert proc.returncode == 0 and not denied(json.loads(proc.stdout))
        assert "ALLOWED UNCHECKED" in proc.stderr

    def test_launch_check_cli_exit_codes(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        good, bad = tmp_path / "good.md", tmp_path / "bad.md"
        good.write_text(BRIEF)
        bad.write_text("Do the thing.")
        assert run(room, "launch-check", "--brief", str(good)).returncode == 0
        proc = run(room, "launch-check", "--brief", str(bad))
        assert proc.returncode == 2 and "Kind" in proc.stderr

    @pytest.mark.parametrize("header", ["Model: haiku · Effort: low", "Model: haiku, Effort: low",
                                        "Model: haiku | Effort: low"])
    def test_launch_check_accepts_combined_model_effort_header(self, tmp_path: Path, header: str) -> None:
        room = make_room(tmp_path)
        brief = tmp_path / "c.md"
        brief.write_text(f"Kind: mechanical\n{header}\nList the files.")
        assert run(room, "launch-check", "--brief", str(brief)).returncode == 0

    def test_launch_check_round_trips_the_suggested_header(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        wrong = denied(pretool(room, "Agent", {"prompt": "Kind: mechanical\nList.", "model": "opus",
                                               "effort": "high"}))
        suggested = re.search(r"Use exactly: `([^`]+)`", wrong).group(1)
        brief = tmp_path / "r.md"
        brief.write_text(f"Kind: mechanical\n{suggested}\nList the files.")
        assert run(room, "launch-check", "--brief", str(brief)).returncode == 0

    def test_launch_check_model_only_still_denies_missing_effort(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        brief = tmp_path / "m.md"
        brief.write_text("Kind: mechanical\nModel: haiku\nList the files.")
        proc = run(room, "launch-check", "--brief", str(brief))
        assert proc.returncode == 2 and "effort" in proc.stderr


def py_source(sid: str, code: str, timeout: int = 10, event: bool = True) -> dict:
    return {"id": sid, "kind": "cmd", "argv": [sys.executable, "-c", code], "count": "json",
            "timeout": timeout, "event": event}


class TestSweep:
    def test_cutoff_comes_from_the_newest_non_manual_row(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("echo", "import sys; print('[]')")])
        ledger = room / "sweeps.md"
        text = ledger.read_text().replace(
            "| <date> | first run |",
            "| 2026-12-01 09:40 | manual: event | — | — | x |\n"
            "| 2026-12-01 09:30 | wakeup · band=tight | 1 sources | events=0 echo=0 | none |\n| <date> | first run |")
        ledger.write_text(text)
        out = run(room, "sweep").stdout
        assert "since 2026-12-01 09:30 UTC" in out

    def test_first_sweep_looks_back_seven_days(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("echo", "print('[]')")])
        assert "since 2026-11-24 10:00 UTC" in run(room, "sweep").stdout

    def test_since_is_substituted_into_the_command(self, tmp_path: Path) -> None:
        code = "import sys, json; print(json.dumps([sys.argv[1]]))"
        src = {"id": "arg", "kind": "cmd", "argv": [sys.executable, "-c", code, ">={since}"], "count": "json"}
        room = make_room(tmp_path, [src])
        run(room, "sweep")
        pending = json.loads((room / "sweep.pending.json").read_text())
        assert ">=2026-11-24T10:00:00Z" in pending["results"]["arg"]["sample"]

    def test_a_hung_source_times_out_alone_and_is_unverified(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("hang", "import time; time.sleep(30)", timeout=1),
                                    py_source("fine", "print('[1, 2]')")])
        out = run(room, "sweep").stdout
        assert "hang: UNVERIFIED (timeout" in out and "fine: 2" in out
        write_board(room)
        assert run(room, "close").returncode == 0
        row = (room / "sweeps.md").read_text()
        assert "hang=?" in row and "UNVERIFIED: hang (timeout)" in row and "events=2" in row

    def test_agent_source_without_a_count_blocks_close(self, tmp_path: Path) -> None:
        slack = {"id": "slack:CXTEST", "kind": "agent", "how": "read #team since {since}"}
        room = make_room(tmp_path, [slack])
        out = run(room, "sweep").stdout
        assert "READ NOW" in out and "slack:CXTEST: read #team since 2026-11-24 10:00 UTC" in out
        proc = run(room, "close")
        assert proc.returncode == 3 and "slack:CXTEST" in proc.stderr
        assert run(room, "close", "--unverified", "slack:CXTEST=auth expired").returncode == 0
        assert "slack:CXTEST=?" in (room / "sweeps.md").read_text()

    def test_items_with_a_seed_board_are_refused(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("echo", "print('[1]')")])
        run(room, "sweep")
        proc = run(room, "close", "--items", "PR #12 merged -> closed out")
        assert proc.returncode == 4 and "header still the seed" in proc.stderr
        write_board(room)
        assert run(room, "close", "--items", "PR #12 merged -> closed out").returncode == 0

    def test_a_board_older_than_the_sweep_is_refused(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        state = room / "STATE.md"
        state.write_text(state.read_text().replace("updated <date/time>", "updated 2026-12-01 08:00"))
        t = dt.datetime(2026, 12, 1, 8, 0, tzinfo=dt.timezone.utc).timestamp()
        os.utime(state, (t, t))  # pinned: the wall clock must not decide this test
        run(room, "sweep")
        assert run(room, "close", "--items", "new review request -> queued").returncode == 4
        assert run(room, "close", "--items", "none").returncode == 0

    def test_row_lands_in_the_ledger_table_not_watched_threads(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        run(room, "sweep")
        run(room, "close")
        run(room, "note", "--trigger", "Dev go", "--text", "merged #5")
        text = (room / "sweeps.md").read_text()
        ledger, threads = text.split("## Watched threads")
        assert "| 2026-12-01 10:00 | manual: Dev go |" in ledger
        assert "| 2026-12-01 10:00 | wakeup · band=" in ledger
        assert "2026-12-01" not in threads
        lines = [ln for ln in ledger.splitlines() if ln.startswith("| 2026")]
        assert lines[0].startswith("| 2026-12-01 10:00 | manual")  # newest on top

    def test_an_open_sweep_must_be_closed_first(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        run(room, "sweep")
        assert run(room, "sweep").returncode == 5
        assert run(room, "sweep", "--force").returncode == 0

    def test_close_prints_the_lean_wakeup_prompt(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        run(room, "sweep")
        out = run(room, "close").stdout
        prompt = out.split("wakeup prompt: ", 1)[1].splitlines()[0]
        assert not prompt.startswith("/") and len(prompt) < 500 and "manager_ctl.py" in prompt

    def test_close_and_note_refresh_board_html(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        assert not (room / "board.html").exists()
        run(room, "note", "--trigger", "manual check", "--text", "x")
        assert (room / "board.html").is_file()
        (room / "board.html").unlink()
        run(room, "sweep")
        assert run(room, "close").returncode == 0
        assert (room / "board.html").is_file()

    def test_note_and_close_keep_a_reactive_board_reactive(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        (room / "board-nonce").write_text("abc123\n")
        script = Path(__file__).resolve().parents[2] / "assets/render_board.py"
        subprocess.run([sys.executable, str(script), "--room", str(room),
                        "--serve-url", "http://127.0.0.1:8765"], check=True, capture_output=True)
        run(room, "note", "--trigger", "manual check", "--text", "x")
        html = (room / "board.html").read_text()
        assert 'data-serve-url="http://127.0.0.1:8765"' in html and 'data-nonce="abc123"' in html
        run(room, "sweep")
        assert run(room, "close").returncode == 0
        assert 'data-serve-url="http://127.0.0.1:8765"' in (room / "board.html").read_text()

    def test_board_html_symlink_is_refused_not_followed(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        before = (room / "STATE.md").read_text()
        (room / "board.html").symlink_to(room / "STATE.md")
        r = run(room, "note", "--trigger", "manual check", "--text", "x")
        assert r.returncode == 0 and "board.html was not refreshed" in r.stderr
        assert (room / "STATE.md").read_text() == before

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
    def test_unreadable_board_html_never_breaks_close_or_note(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        board = room / "board.html"
        board.write_text("<html></html>")
        board.chmod(0)
        try:
            run(room, "sweep")
            r = run(room, "close")
            assert r.returncode == 0 and "wakeup prompt: " in r.stdout
            assert "board.html was not refreshed" in r.stderr
            assert run(room, "note", "--trigger", "manual check", "--text", "x").returncode == 0
        finally:
            board.chmod(0o644)

    def test_close_state_flag_renders_that_state_file(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        (room / "STATE.md").rename(room / "OTHER.md")  # no STATE.md: only --state can find the source
        run(room, "sweep")
        assert run(room, "close", "--state", "OTHER.md").returncode == 0
        assert (room / "board.html").is_file()

    def test_held_render_lock_skips_auto_render_and_fails_the_cli(self, tmp_path: Path, monkeypatch) -> None:
        import fcntl
        monkeypatch.setenv("REP_KIT_RENDER_LOCK_WAIT", "0")  # fail at once instead of waiting 10 s
        room = make_room(tmp_path, [])
        script = KIT / "assets" / "render_board.py"
        fd = os.open(room / "render.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)  # another renderer is mid read-and-replace
            r = run(room, "note", "--trigger", "manual check", "--text", "x")
            assert r.returncode == 0 and "board.html was not refreshed" in r.stderr  # warns, never breaks note
            cli = subprocess.run([sys.executable, str(script), "--room", str(room)], capture_output=True, text=True)
            assert cli.returncode != 0 and "render.lock" in cli.stderr
            assert not (room / "board.html").exists()
        finally:
            os.close(fd)  # releases the flock
        assert run(room, "note", "--trigger", "manual check", "--text", "y").returncode == 0
        assert (room / "board.html").is_file()

    def test_render_board_runs_without_manager_ctl(self, tmp_path: Path) -> None:
        import shutil
        room = make_room(tmp_path, [])
        lone = tmp_path / "lone"  # a pi install: render_board.py ships, manager_ctl.py does not
        lone.mkdir()
        shutil.copy(KIT / "assets" / "render_board.py", lone)
        r = subprocess.run([sys.executable, str(lone / "render_board.py"), "--room", str(room)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert (room / "board.html").is_file()

    def test_render_failure_warns_with_retry_command(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        (room / "board.html").mkdir()  # os.replace onto a directory fails
        r = run(room, "note", "--trigger", "manual check", "--text", "x")
        assert r.returncode == 0
        assert "warning: board.html was not refreshed" in r.stderr and "retry: python3" in r.stderr


def ledger_with(room: Path, rows: list[str]) -> None:
    ledger = room / "sweeps.md"
    ledger.write_text(ledger.read_text().replace("| <date> | first run |", "\n".join(rows) + "\n| <date> | first run |"))


class TestCadence:
    def band(self, room: Path, now: str = NOW, *extra: str) -> str:
        return run(room, "cadence", *extra, now=now).stdout

    def test_off_hours_stops_the_watch_not_hourly(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        out = self.band(room, "2026-12-01 23:00")
        assert "band=dead STOP" in out and "delay=" not in out and "wakeup prompt" not in out
        assert "arm NO ScheduleWakeup" in out
        out = self.band(room, "2026-12-02 08:30")  # 30 min before the calendar starts: still STOP
        assert "band=dead STOP" in out and "delay=" not in out

    @pytest.mark.parametrize("now", ["2026-12-02 02:00",    # Wed 02:00
                                     "2026-12-05 11:00",    # Saturday
                                     "2026-12-01 18:00"])   # Tue, the minute the calendar ends
    def test_night_and_weekend_stop_by_default(self, tmp_path: Path, now: str) -> None:
        out = self.band(make_room(tmp_path), now)
        assert "band=dead STOP" in out and "no wakeup is armed after hours" in out

    def test_no_wakeup_for_the_next_work_start(self, tmp_path: Path) -> None:
        out = self.band(make_room(tmp_path), "2026-12-02 08:50")  # 10 min before the start
        assert "band=dead STOP" in out and "delay=" not in out and "wakeup prompt" not in out

    def test_close_in_the_dead_band_prints_stop_and_no_delay(self, tmp_path: Path) -> None:
        for i, now in enumerate(("2026-12-01 23:00", "2026-12-05 11:00", "2026-12-02 08:55")):
            room = make_room(tmp_path / str(i), [])
            run(room, "sweep", now=now)
            out = run(room, "close", now=now).stdout
            assert "band=dead STOP" in out, out
            assert "delay=" not in out and "wakeup prompt" not in out and "prewarm" not in out

    @pytest.mark.parametrize("flag", [[], ["--hot", "CI running on #12"]])
    def test_overnight_true_is_ignored(self, tmp_path: Path, flag: list) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["overnight"] = True  # deprecated: an old watch.json still loads, and is ignored
        (room / "watch.json").write_text(json.dumps(watch))
        for now in ("2026-12-02 02:00", "2026-12-05 11:00", "2026-12-01 23:00"):
            out = self.band(room, now, *flag)
            assert "band=dead STOP" in out and "delay=" not in out

    def test_wake_command_refuses_and_arms_nothing(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        r = run(room, "wake", now="2026-12-04 19:30")
        assert r.returncode == 0 and "wake: refused; idle is idle" in r.stdout
        assert not (room / "wake.pid").exists()

    def test_recent_events_tighten_and_empty_sweeps_widen(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger_with(room, ["| 2026-12-01 09:50 | wakeup | x | events=2 a=2 | y |"])
        assert "band=tight delay=300s" in self.band(room)
        room2 = make_room(tmp_path / "b")
        ledger_with(room2, [f"| 2026-12-01 09:{50 - i:02d} | wakeup | x | events=0 a=0 | none |" for i in range(8)])
        assert "band=quiet delay=3600s" in self.band(room2)

    def test_hot_forces_tight_inside_the_calendar_only(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert "band=tight" in self.band(room, NOW, "--hot", "CI running on #12")
        assert "band=dead STOP" in self.band(room, "2026-12-01 23:00", "--hot", "CI running on #12")

    def test_learned_busy_hour_outside_the_calendar_never_arms_a_wakeup(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ledger_with(room, [f"| 2026-11-{d} 20:10 | wakeup | x | events=1 a=1 | y |" for d in (25, 26, 27)]
                    + [f"| 2026-12-01 20:{m:02d} | wakeup | x | events=0 a=0 | none |" for m in range(0, 8)])
        assert "band=dead STOP" in self.band(room, "2026-12-01 20:30")
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["overnight"] = True  # deprecated, ignored
        (room / "watch.json").write_text(json.dumps(watch))
        assert "band=dead STOP" in self.band(room, "2026-12-01 20:30")

    def test_retro_due_then_done(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert "RETRO DUE" in self.band(room)
        (room / "launch.log").write_text("2026-12-01 09:00\tdeny\tAgent\ta `Kind: <kind>` line\n")
        ledger_with(room, ["| 2026-12-01 09:30 | wakeup | 2 sources | events=0 gh=? slack:C1=0 | none |"])
        out = run(room, "retro").stdout
        assert "UNVERIFIED sources: gh x1" in out and "refused 1" in out
        assert "## Retro 2026-12-01 10:00" in (room / "retro.md").read_text()
        assert "RETRO DUE" not in self.band(room)


class TestSourceMap:
    def test_cold_sources_are_skipped_only_in_the_dead_band(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("quiet-src", "print('[]')"), py_source("busy", "print('[1]')")])
        ledger_with(room, [f"| 2026-11-{20 + i // 4:02d} {10 + i % 4:02d}:00 | wakeup | x | "
                           f"events=1 quiet-src=0 busy=1 | y |" for i in range(24)])
        assert "quiet-src: 0/24 sweeps with events in 14d · cold" in run(room, "sources").stdout
        assert "quiet-src: skipped (cold source" in run(room, "sweep", now="2026-12-01 23:00").stdout
        run(room, "sweep", "--force", now="2026-12-01 23:00")
        assert "quiet-src: 0" in run(room, "sweep", "--force").stdout


class TestDoctor:
    def test_missing_hooks_and_seed_board_fail(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        settings = tmp_path / "settings.local.json"
        settings.write_text("{}")
        proc = run(room, "doctor", "--settings", str(settings))
        assert proc.returncode == 1
        assert "manager_hook.py" in proc.stdout and "manager_ctl.py pretool" in proc.stdout
        assert "never been written" in proc.stdout

    def test_ready_room_passes(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        state = room / "STATE.md"
        state.write_text(state.read_text().replace("updated <date/time>", "updated 2026-12-01 09:00"))
        settings = tmp_path / "settings.local.json"
        settings.write_text('{"hooks": "manager_hook.py manager_ctl.py pretool"}')
        proc = run(room, "doctor", "--settings", str(settings))
        assert proc.returncode == 0, proc.stdout

    def test_hook_naming_another_script_path_fails(self, tmp_path: Path) -> None:
        # A moved or renamed project leaves the snippet naming the old absolute path: the
        # missing-script guard then finds no manager.session there and stays silent, so
        # doctor (run on every Re-hydrate) is what tells the manager its gate is gone.
        room = make_room(tmp_path)
        state = room / "STATE.md"
        state.write_text(state.read_text().replace("updated <date/time>", "updated 2026-12-01 09:00"))
        settings = tmp_path / "settings.local.json"

        def snippet(assets: str) -> str:
            cmd = lambda s, a: f'if [ -f "{assets}/{s}" ]; then python3 "{assets}/{s}" {a}; else :; fi'  # noqa: E731
            return json.dumps({"hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": cmd("manager_hook.py", "--room r")}]}],
                "PreToolUse": [{"hooks": [{"type": "command", "command": cmd("manager_ctl.py", "pretool --room r")}]}]}})

        settings.write_text(snippet("/old/place/.claude/skills/demo-representative/assets"))
        proc = run(room, "doctor", "--settings", str(settings))
        assert proc.returncode == 1 and "/old/place/" in proc.stdout and "moved" in proc.stdout, proc.stdout
        settings.write_text(snippet(str(CTL.parent)))
        proc = run(room, "doctor", "--settings", str(settings))
        assert proc.returncode == 0, proc.stdout

    def test_stale_routing_table_fails(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        routing = room / "model-routing.md"
        routing.write_text(routing.read_text().replace("Checked: 2026-11-30", "Checked: <date>"))
        assert "model-routing.md Checked" in run(room, "doctor").stdout


def test_rendered_watch_json_drives_the_script(tmp_path: Path) -> None:
    """The renderer's watch.json is what manager_ctl.py reads: an end-to-end round trip."""
    sys.path.insert(0, str(KIT / "scripts"))
    import rep_kit_render as rk
    out = tmp_path / "out"
    rk.render_stack(KIT / "examples" / "solo.yaml", out, KIT)
    skill = out / "home-garden-manager"
    room = tmp_path / "room2"
    room.mkdir()
    for f in (skill / "templates").iterdir():
        shutil.copy(f, room / f.name)
    watch = json.loads((room / "watch.json").read_text())
    assert watch["calendar"]["days"] == "mon-fri" and {s["id"] for s in watch["sources"]} == {"mailbox"}
    proc = subprocess.run([sys.executable, str(skill / "assets" / "manager_ctl.py"), "cadence",
                           "--room", str(room)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "band=" in proc.stdout


# ---------------------------------------------------------------- independent review, 2026-12-01
class TestReviewFindings:
    def test_brief_lines_do_not_stand_in_for_the_launch_fields(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "briefs").mkdir()
        (room / "briefs" / "x.md").write_text(BRIEF)  # has Model: and Effort: lines
        reason = denied(pretool(room, "Agent", {"prompt": "Read briefs/x.md"}))
        assert "model (set on the launch itself" in reason and "effort" in reason
        assert "effort" in denied(pretool(room, "Bash", {"command": 'c --bg -n w "briefs/x.md"'}))

    def test_deny_survives_a_read_only_launch_log(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        log = room / "launch.log"
        log.write_text("")
        log.chmod(0o444)
        try:
            assert "Kind" in denied(pretool(room, "Agent", {"prompt": "x", "model": "opus", "effort": "low"}))
        finally:
            log.chmod(0o644)

    def test_events_need_the_board_even_with_items_none(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("prs", "print('[1, 2, 3]')")])
        run(room, "sweep")
        proc = run(room, "close")
        assert proc.returncode == 4 and "3 event(s)" in proc.stderr
        state = room / "STATE.md"  # a typed header alone, file not written since the sweep: refused
        state.write_text(state.read_text().replace("updated <date/time>", "updated 2026-12-01 10:05"))
        old = dt.datetime(2026, 11, 24, 10, 0, tzinfo=dt.timezone.utc).timestamp()  # before the pinned sweep, on any wall date
        os.utime(state, (old, old))
        assert run(room, "close").returncode == 4
        write_board(room)
        assert run(room, "close").returncode == 0

    def test_set_is_only_for_sources_the_manager_reads(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("gh", "import time; time.sleep(30)", timeout=1)])
        run(room, "sweep")
        proc = run(room, "close", "--set", "gh=0")
        assert proc.returncode == 2 and "only the sources you read yourself" in proc.stderr
        assert run(room, "close").returncode == 0
        assert "gh=?" in (room / "sweeps.md").read_text()

    def test_a_failed_source_rereads_the_window_it_missed(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("gh", "print('[]')"), py_source("mail", "print('[]')")])
        ledger_with(room, ["| 2026-12-01 09:30 | wakeup · band=tight | 2 sources | events=0 gh=? mail=0 | none |",
                           "| 2026-12-01 09:00 | wakeup · band=tight | 2 sources | events=0 gh=0 mail=0 | none |"])
        out = run(room, "sweep").stdout
        assert "since 2026-12-01 09:30 UTC (from the ledger)" in out
        assert "gh: 0 (since 2026-12-01 09:00 UTC" in out
        assert "- mail: 0\n" in out + "\n"

    @pytest.mark.parametrize("cell", ["2026-12-01 ~09:40Z", "2026-12-01 09:40Z", "2026-12-01 09:40 UTC",
                                      "2026-12-01T09:40:00Z"])
    def test_hand_written_ledger_times_set_the_cutoff(self, tmp_path: Path, cell: str) -> None:
        room = make_room(tmp_path, [py_source("echo", "print('[]')")])
        ledger_with(room, [f"| {cell} | wakeup | x | — | none |"])
        assert "since 2026-12-01 09:40 UTC" in run(room, "sweep").stdout

    def test_mailbox_counts_new_letters_and_sent_updates_not_the_inbox(self, tmp_path: Path) -> None:
        big = [{"id": f"m{i}", "subject": "s", "body": "x" * 3000} for i in range(4)]  # inbox > the cap
        out = {"agent": "m", "new_messages": 0, "in_inbox": 4, "messages": big,
               "sent_updates": [{"id": "abc123", "state": "done", "note": "merged"}]}
        src = py_source("mailbox", f"print({json.dumps(json.dumps(out))})")
        src["count"] = "json:new_messages+sent_updates"
        room = make_room(tmp_path, [src])
        text = run(room, "sweep").stdout
        assert "- mailbox: 1" in text and "abc123" in text and "merged" in text

    @pytest.mark.parametrize("now,dead", [("2026-12-01 23:00", False),   # Tue, in the night shift
                                          ("2026-12-05 02:00", False),   # Sat 02:00 = Friday's shift
                                          ("2026-12-06 02:00", True),    # Sun 02:00: Saturday is off
                                          ("2026-12-01 12:00", True)])   # midday is off
    def test_overnight_hours_cross_midnight(self, tmp_path: Path, now: str, dead: bool) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["hours"] = "22:00-06:00"
        (room / "watch.json").write_text(json.dumps(watch))
        assert ("band=dead" in run(room, "cadence", now=now).stdout) is dead

    @pytest.mark.parametrize("days,now,dead", [("sun-thu", "2026-12-04 10:00", True),   # Friday
                                               ("sun-thu", "2026-12-06 10:00", False),  # Sunday
                                               ("fri-mon", "2026-12-06 10:00", False),  # wraps the week
                                               ("fri-mon", "2026-12-02 10:00", True)])  # Wednesday
    def test_day_ranges_wrap_the_week(self, tmp_path: Path, days: str, now: str, dead: bool) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["days"] = days
        (room / "watch.json").write_text(json.dumps(watch))
        assert ("band=dead" in run(room, "cadence", now=now).stdout) is dead

    def test_a_misspelled_zone_is_refused_not_a_traceback(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["tz"] = "Asia/Jerusalm"
        (room / "watch.json").write_text(json.dumps(watch))
        proc = run(room, "cadence")
        assert proc.returncode != 0 and "not a known IANA zone" in proc.stderr
        assert "Traceback" not in proc.stderr
        sys.path.insert(0, str(KIT / "scripts"))
        import rep_kit_render as rk
        with pytest.raises(rk.ConfigError, match="not a known IANA zone"):
            rk._validate_watch_plan({"watch": {"calendar": {"tz": "Asia/Jerusalm", "days": "mon-fri",
                                                            "hours": "09:00-18:00"}, "sources": []}})

    @pytest.mark.parametrize("cmd", [
        'c --bg -n w --model opus --effort medium "Fix it.\nKind: review\nReturn: verdict"',
        'c --bg -n w --model opus --effort medium "Kind: review; then report"',
    ])
    def test_quoted_prompts_are_not_split(self, tmp_path: Path, cmd: str) -> None:
        assert pretool(make_room(tmp_path), "Bash", {"command": cmd}) is None

    def test_a_heredoc_that_writes_a_launch_line_is_not_denied(self, tmp_path: Path) -> None:
        cmd = "cat > run.sh <<'EOF'\nc --bg -n w \"do it\"\nEOF\nchmod +x run.sh"
        assert_text_only_note(make_room(tmp_path), cmd)  # a file body is data: a note, never a crash

    @pytest.mark.parametrize("cmd", [
        "cat > briefs/x.md <<'EOF'\nDon't skip; it's on PR #12\nEOF\nc --bg -n w \"briefs/x.md\"",
        "# start the worker\nc --bg -n w \"x\"",
        "echo a#b; c --bg -n w \"x\"",
        "c --bg -n w \"unbalanced",
    ])
    def test_apostrophes_hashes_and_bad_quotes_do_not_hide_a_launch(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    def test_ordinary_bash_is_never_denied(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        for cmd in ("git status", "python3 manager_ctl.py doctor --room x", "echo \"it's\" #x",
                    "cat <<EOF\nunbalanced ' quote\nEOF"):
            assert pretool(room, "Bash", {"command": cmd}) is None, cmd

    @pytest.mark.parametrize("cmd", [
        'nohup c --bg -n w "Kind: review" &',
        'env FOO=1 c --bg -n w "Kind: review"',
        'command c --bg -n w "Kind: review"',
        'bash -c "c --bg -n w \'Kind: review\'"',
        '(c --bg -n w "Kind: review")',
        'cd /tmp && timeout 5m c --bg -n w "Kind: review"',
    ])
    def test_wrapped_launches_are_still_gated(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    def test_the_ledger_row_and_the_armed_band_agree(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("prs", "print('[1]')")])
        ledger_with(room, [f"| 2026-12-01 09:{50 - i:02d} | wakeup | x | events=0 prs=0 | none |" for i in range(3)])
        run(room, "sweep")
        write_board(room)
        out = run(room, "close").stdout
        armed = out.split("next: band=", 1)[1].split()[0]
        assert f"band={armed} |" in (room / "sweeps.md").read_text()

    def test_corrupt_pending_and_bad_sources_are_refusals_not_tracebacks(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "sweep.pending.json").write_text("{not json")
        for cmd in ("sweep", "close", "doctor"):
            proc = run(room, cmd)
            assert proc.returncode != 0 and "Traceback" not in proc.stderr, cmd
        assert run(room, "sweep", "--force").returncode == 0
        room2 = make_room(tmp_path / "b", [{"argv": ["true"]}])
        proc = run(room2, "sweep")
        assert proc.returncode != 0 and "needs an id" in proc.stderr

    def test_a_source_that_keeps_failing_is_not_cold(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("flaky", "print('[]')")])
        ledger_with(room, [f"| 2026-11-{20 + i // 4:02d} {10 + i % 4:02d}:00 | wakeup | x | events=0 flaky=? | y |"
                           for i in range(24)])
        assert "cold" not in run(room, "sources").stdout

    def test_a_huge_prompt_is_checked_fast(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        start = time.monotonic()
        pretool(room, "Agent", {"prompt": "\n" * 40000 + "Kind: review", "model": "opus", "effort": "medium"})
        assert time.monotonic() - start < 3


class TestReReview:
    """Second review pass at cedbe0ba: continuations, quotes around heredocs, more wrappers."""

    @pytest.mark.parametrize("cmd", [
        'c --bg -n w \\\n  --model opus --effort medium \\\n  "Kind: review"',               # NEW-1
        "c --bg -n w --model opus --effort medium \"$(cat <<'EOF'\nKind: review\nEOF\n)\"",  # N1
        'c --bg -n w --model opus --effort medium "Kind: review\n# not a comment"',          # N4
        'c --bg -n w --model opus --effort medium "Kind: review. Run cat <<EOF yourself"',   # N13
    ])
    def test_compliant_launches_are_allowed(self, tmp_path: Path, cmd: str) -> None:
        assert pretool(make_room(tmp_path), "Bash", {"command": cmd}) is None

    @pytest.mark.parametrize("cmd", [
        "bash <<'EOF'\nc --bg -n w \"Kind: review\"\nEOF",          # N2: a heredoc fed to a shell
        'echo "use <<END"\nc --bg -n w "Kind: review"',             # N3: << inside quotes
        'echo `c --bg -n w "Kind: review"`',                        # N6
        'nice -n 5 c --bg -n w "Kind: review"',                     # N7
        'env -u FOO c --bg -n w "Kind: review"',                    # N8
    ])
    def test_more_wrapped_launches_are_gated(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    def test_a_board_written_earlier_in_the_sweep_minute_is_refused(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [py_source("prs", "print('[1]')")])
        run(room, "sweep")  # REP_KIT_HOOK_NOW has minute precision: move the start to 10:00:30
        pending_file = room / "sweep.pending.json"
        pending = json.loads(pending_file.read_text())
        pending["started_ts"] += 30
        pending_file.write_text(json.dumps(pending))
        write_board(room, "2026-12-01 10:00")
        t = dt.datetime(2026, 12, 1, 10, 0, 10, tzinfo=dt.timezone.utc).timestamp()
        os.utime(room / "STATE.md", (t, t))  # same minute, 20 s before the sweep started
        assert run(room, "close", now="2026-12-01 10:01").returncode == 4


class TestFailSafeGate:
    """A gate bug must never stall the manager: a rule violation denies, an internal error
    allows the call and is loud (stderr, model note, hook.log, launch.log, board, letter)."""

    @staticmethod
    def raw(room: Path, tool: str, tool_input, *flags: str, ctl: Path = CTL) -> subprocess.CompletedProcess:
        data = {"session_id": SESSION, "tool_name": tool, "tool_input": tool_input}
        env = {**os.environ, "REP_KIT_HOOK_NOW": NOW}
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, str(ctl), "pretool", "--room", str(room), *flags],
                              input=json.dumps(data), capture_output=True, text=True, env=env, timeout=60)

    @staticmethod
    def assert_allowed_and_loud(room: Path, proc: subprocess.CompletedProcess) -> None:
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert "permissionDecision" not in out.get("hookSpecificOutput", {})  # no allow either
        assert "ALLOWED UNCHECKED" in out["hookSpecificOutput"]["additionalContext"]
        assert "ALLOWED UNCHECKED" in proc.stderr
        assert "error:gate-crash" in (room / "hook.log").read_text()
        assert "\tcrash\t" in (room / "launch.log").read_text()
        assert "| GATE |" in (room / "STATE.md").read_text()

    def test_missing_routing_table_allows_and_alerts(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").unlink()
        self.assert_allowed_and_loud(room, self.raw(room, "Agent", {"prompt": BRIEF, "model": "opus",
                                                                    "effort": "medium"}))

    def test_symlinked_routing_table_allows_and_alerts(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        real = tmp_path / "routing-elsewhere.md"
        (room / "model-routing.md").rename(real)
        (room / "model-routing.md").symlink_to(real)
        self.assert_allowed_and_loud(room, self.raw(room, "Agent", {"prompt": BRIEF, "model": "opus",
                                                                    "effort": "medium"}))

    @pytest.mark.parametrize("tool", ["Agent", "Bash", "ScheduleWakeup"])
    def test_non_object_tool_input_allows_and_alerts(self, tmp_path: Path, tool: str) -> None:
        room = make_room(tmp_path)
        self.assert_allowed_and_loud(room, self.raw(room, tool, ["not", "an", "object"]))

    def test_unknown_flag_never_exits_2(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        self.assert_allowed_and_loud(room, self.raw(room, "ScheduleWakeup", {"prompt": "x"}, "--bogus"))

    def test_missing_sibling_hook_script_allows_and_alerts(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        lonely = tmp_path / "copy" / "manager_ctl.py"
        lonely.parent.mkdir()
        shutil.copy(CTL, lonely)
        self.assert_allowed_and_loud(room, self.raw(room, "ScheduleWakeup", {"prompt": "x"}, ctl=lonely))

    def test_wakeup_is_never_denied_by_an_internal_error(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").unlink()
        proc = self.raw(room, "ScheduleWakeup", {"prompt": "demo-manager watch firing: run sweep"})
        assert proc.returncode == 0 and "deny" not in proc.stdout

    def test_violations_still_deny_without_a_routing_table(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").unlink()
        assert "effort" in denied(pretool(room, "Agent", {"prompt": BRIEF, "model": "opus"}))
        assert "re-injects" in denied(pretool(room, "ScheduleWakeup", {"prompt": "/demo resume"}))

    def test_one_board_row_and_letter_per_error_window(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").unlink()
        sent = tmp_path / "sent.txt"
        fake_mb = tmp_path / "mailbox.py"
        fake_mb.write_text(f"import sys\nopen({str(sent)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
        watch = json.loads((room / "watch.json").read_text())
        watch["mailbox_glob"] = str(fake_mb)
        (room / "watch.json").write_text(json.dumps(watch))
        board = room / "STATE.md"
        before = board.stat().st_mtime
        for _ in range(3):
            self.raw(room, "Agent", {"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert board.read_text().count("| GATE |") == 1
        assert board.stat().st_mtime == before  # an alert is not proof the manager wrote the board
        assert (room / "launch.log").read_text().count("\tcrash\t") == 3
        for _ in range(50):  # the letter is sent detached
            if sent.exists():
                break
            time.sleep(0.1)
        lines = sent.read_text().splitlines()
        assert len(lines) == 1 and "--to demo-manager" in lines[0] and "gate crashed" in lines[0]

    def test_board_row_waits_for_the_board_lock(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        ctl = load_ctl()
        board = room / "STATE.md"
        before = board.read_text()
        with ctl.room_lock(room, "board.lock"):  # plan_ledger.write_lane holds it across its read-modify-replace
            proc = subprocess.Popen([sys.executable, "-c",
                                     "import sys; sys.path.insert(0, sys.argv[1]); import manager_ctl as c; "
                                     "from pathlib import Path; "
                                     "sys.exit(0 if c._board_row(Path(sys.argv[2]), 'x') else 1)",
                                     str(CTL.parent), str(room)])
            time.sleep(0.5)
            assert proc.poll() is None and board.read_text() == before  # blocked, not inserted
        assert proc.wait(timeout=20) == 0 and "| GATE |" in board.read_text()

    def test_doctor_and_sweep_report_a_recent_crash(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        write_board(room)
        assert run(room, "doctor").returncode == 0
        (room / "model-routing.md").rename(tmp_path / "away.md")
        self.raw(room, "Agent", {"prompt": BRIEF, "model": "opus", "effort": "medium"})
        (tmp_path / "away.md").rename(room / "model-routing.md")
        doc = run(room, "doctor")
        assert doc.returncode == 1 and "launch gate crashed 1 time(s)" in doc.stdout
        assert "🔴 GATE" in run(room, "sweep").stdout
        assert run(room, "doctor", now="2026-12-02 11:00").stdout.count("launch gate crashed") == 0

    def test_empty_routing_table_fails_doctor_and_refuses_launch_check(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").write_text("# Model routing\nChecked: 2026-11-30\n")
        brief = tmp_path / "b.md"
        brief.write_text(BRIEF)
        assert run(room, "launch-check", "--brief", str(brief)).returncode == 2
        assert "no Kind table" in run(room, "doctor").stdout


HOOK = KIT / "assets" / "manager_hook.py"

LIVE_SHAPED = """# Sweep ledger — demo-manager
<!-- newest row on top -->

| when (UTC) | trigger | sources checked | counts | new items → action |
|---|---|---|---|---|
| <date> | first run | — | — | team room created |

## Watched threads
<!-- threads with replies -->

| channel id | parent ts | first seen (UTC) | last reply (UTC) |
|---|---|---|---|
| CXA4UJB3H35 | 1764500000.1 | 2026-11-29 10:00 | 2026-11-30 09:00 |
| 2026-12-01 ~07:00Z | manual: Dev go | pushed | 0 | none |
| 2026-12-01 05:45Z | wakeup | mailbox 0 | prs=1 events=1 | none |
| 2026-11-30 19:28Z | wakeup | mailbox 0 | events=0 | none |
"""


class TestLedgerLayout:
    """Item 4: rows typed under `## Watched threads` (seen live in skills-manager) are flagged
    and moved; the scripts insert by the `| when` header, never by line number."""

    def test_misfiled_rows_fail_doctor_and_fix_ledger_moves_them(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        write_board(room)
        (room / "sweeps.md").write_text(LIVE_SHAPED)
        doc = run(room, "doctor")
        assert doc.returncode == 1 and "3 ledger row(s) sit outside the ledger table" in doc.stdout
        assert "since 2026-11-24" in run(room, "sweep", "--force").stdout  # invisible: a week back
        (room / "sweep.pending.json").unlink()
        fixed = run(room, "doctor", "--fix-ledger")
        assert "moved 3 ledger row(s)" in fixed.stdout and "outside the ledger" not in fixed.stdout
        ledger, threads = (room / "sweeps.md").read_text().split("## Watched threads")
        rows = [ln for ln in ledger.splitlines() if ln.startswith("| 2026") or ln.startswith("| <")]
        assert [r[:20] for r in rows] == ["| 2026-12-01 ~07:00Z", "| 2026-12-01 05:45Z ",
                                          "| 2026-11-30 19:28Z ", "| <date> | first run"]
        assert "CXA4UJB3H35" in threads and "2026-12-01" not in threads
        assert "since 2026-12-01 05:45" in run(room, "sweep").stdout  # newest non-manual row

    def test_rows_go_under_the_header_even_with_a_loose_header_and_threads_rows(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "sweeps.md").write_text(LIVE_SHAPED.replace("| when (UTC) |", "|When (UTC)|")
                                        .replace("|---|---|---|---|---|\n| <date>", "| --- | --- | --- | --- | --- |\n| <date>"))
        run(room, "note", "--trigger", "go", "--text", "x")
        ledger, threads = (room / "sweeps.md").read_text().split("## Watched threads")
        assert "| 2026-12-01 10:00 | manual: go |" in ledger
        assert "10:00 | manual: go" not in threads


class TestConcurrencyDstResume:
    """Item 5: the three UNVERIFIED items from the first run."""

    def test_a_second_sweep_exits_6_while_one_runs(self, tmp_path: Path) -> None:
        started = tmp_path / "source-started"
        code = f"import time; open({str(started)!r}, 'w').close(); time.sleep(3); print('[]')"
        room = make_room(tmp_path, [py_source("slow", code, timeout=10)])
        env = {**os.environ, "REP_KIT_HOOK_NOW": NOW}
        first = subprocess.Popen([sys.executable, str(CTL), "sweep", "--room", str(room)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        for _ in range(200):  # the source runs inside the sweep, so the sweep holds its lock by now
            if started.exists():
                break
            time.sleep(0.05)
        assert started.exists()
        second = run(room, "sweep", "--force")
        assert second.returncode == 6 and "another sweep" in second.stderr
        assert run(room, "close").returncode == 6
        assert first.wait(timeout=30) == 0
        assert run(room, "close").returncode == 0  # the first sweep's results survived

    @pytest.mark.parametrize("now, dead", [
        ("2026-07-06 13:30", False),   # Mon 09:30 EDT (UTC-4): inside 09:00-18:00
        ("2026-07-06 12:30", True),    # Mon 08:30 EDT
        ("2026-11-02 13:30", True),    # Mon 08:30 EST (UTC-5), after the 2026-11-01 change
        ("2026-11-02 14:30", False),   # Mon 09:30 EST
    ])
    def test_local_calendar_follows_dst(self, tmp_path: Path, now: str, dead: bool) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["tz"] = "local"
        (room / "watch.json").write_text(json.dumps(watch))
        env = {**os.environ, "REP_KIT_HOOK_NOW": now, "TZ": "America/New_York"}
        out = subprocess.run([sys.executable, str(CTL), "cadence", "--room", str(room)],
                             capture_output=True, text=True, env=env, timeout=60).stdout
        assert ("band=dead" in out) == dead, out

    @staticmethod
    def start(room: Path, source: str, session: str, title=None) -> str:
        data = {"source": source, "session_id": session, "cwd": str(room.parent)}
        if title:
            data["session_title"] = title
        return subprocess.run([sys.executable, str(HOOK), "--agent-id", "demo-manager", "--room", str(room)],
                              input=json.dumps(data), capture_output=True, text=True, timeout=60).stdout

    def test_resume_keeps_the_id_and_stays_gated(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # manager.session = SESSION
        out = self.start(room, "resume", SESSION, title="demo-manager")
        assert "matched by title" in out and "not this one" not in out
        assert "effort" in denied(pretool(room, "Agent", {"prompt": BRIEF, "model": "opus"}))

    def test_session_start_carries_the_launch_kinds_line(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        out = self.start(room, "startup", SESSION, title="demo-manager")
        line = next(l for l in out.replace("\\n", "\n").splitlines() if "Launch kinds (model/effort):" in l)
        assert "design opus/high; " in line and "review opus/medium" in line and len(line) < 420
        (room / "model-routing.md").unlink()
        assert "Launch kinds" not in self.start(room, "startup", SESSION, title="demo-manager")

    def test_resuming_another_session_warns_that_the_gate_is_elsewhere(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        out = self.start(room, "resume", "sess-older", title="demo-manager")
        assert f"bound to session {SESSION}, not this one" in out
        assert (room / "manager.session").read_text().strip() == SESSION


class TestPr443Review:
    """Item 8: review-bot's P1 threads and Cycode's finding on #443 @ 8628dbde."""

    @pytest.mark.parametrize("cmd", [
        'c --bg -n a --model opus --effort medium "Kind: review"; c --bg -n b "fix it"',
        "bash -c 'c --bg -n a --model opus --effort medium \"Kind: review\"; c --bg -n b \"x\"'",
    ])
    def test_every_launch_in_one_bash_call_is_checked(self, tmp_path: Path, cmd: str) -> None:
        reason = denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))
        assert "launch 2:" in reason and "effort" in reason and "launch 1:" not in reason

    def test_two_compliant_launches_pass(self, tmp_path: Path) -> None:
        cmd = ('c --bg -n a --model opus --effort medium "Kind: review" && '
               'c --bg -n b --model haiku --effort low "Kind: mechanical"')
        assert pretool(make_room(tmp_path), "Bash", {"command": cmd}) is None

    @pytest.mark.parametrize("out", ["null", "7", '"text"'])
    def test_a_scalar_json_source_is_unverified_not_a_crash(self, tmp_path: Path, out: str) -> None:
        room = make_room(tmp_path, [py_source("odd", f"print({out!r})"), py_source("ok", "print('[1]')")])
        proc = run(room, "sweep")
        assert proc.returncode == 0 and "- odd: UNVERIFIED" in proc.stdout and "- ok: 1" in proc.stdout

    def test_output_past_the_preview_is_kept_whole(self, tmp_path: Path) -> None:
        code = "import json; print(json.dumps([{'body': 'x' * 3000, 'n': i} for i in range(4)]))"
        room = make_room(tmp_path, [py_source("mailbox", code)])
        proc = run(room, "sweep")
        full = room / "sweep-out.mailbox.txt"
        assert f"read the whole output before you close: {full}" in proc.stdout
        assert len(json.loads(full.read_text())) == 4

    def test_printed_commands_survive_a_path_with_spaces(self, tmp_path: Path) -> None:
        skill = tmp_path / "My Project" / "assets"
        skill.mkdir(parents=True)
        for f in ("manager_ctl.py", "manager_hook.py"):
            shutil.copy(KIT / "assets" / f, skill / f)
        room = make_room(tmp_path / "My Room")
        env = {**os.environ, "REP_KIT_HOOK_NOW": NOW}
        out = subprocess.run([sys.executable, str(skill / "manager_ctl.py"), "cadence", "--room", str(room)],
                             capture_output=True, text=True, env=env, timeout=60).stdout
        line = next(ln for ln in out.splitlines() if ln.startswith("wakeup prompt:"))
        printed = line.split("`")[1]
        import shlex
        argv = shlex.split(printed)
        assert argv[1] == str(skill / "manager_ctl.py") and argv[-1] == str(room)
        assert subprocess.run(argv[:1] and [sys.executable, *argv[1:]], capture_output=True, text=True,
                              env=env, timeout=60).returncode == 0

    def test_doctor_fails_without_a_session_binding(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        write_board(room)
        assert run(room, "doctor").returncode == 0
        (room / "manager.session").unlink()
        out = run(room, "doctor").stdout
        assert "no valid manager.session" in out and "-n <agent_id>" in out

    def test_an_optional_source_without_a_mailbox_is_skipped(self, tmp_path: Path) -> None:
        src = {"id": "mailbox", "kind": "cmd", "argv": ["python3", "{mailbox}", "check"],
               "count": "json:new_messages", "optional": True}
        room = make_room(tmp_path, [src])
        assert "- mailbox: skipped (no mailbox installed)" in run(room, "sweep").stdout

    def test_slack_bus_managers_read_the_mailbox_too(self, tmp_path: Path) -> None:
        sys.path.insert(0, str(KIT / "scripts"))
        import rep_kit_render as rk
        out = tmp_path / "out"
        rk.render_stack(KIT / "examples" / "example-project" / "rep-kit.config.yaml", out, KIT)
        watch = json.loads(next(out.glob("*-representative/templates/watch.json")).read_text())
        box = [s for s in watch["sources"] if s["id"] == "mailbox"]
        assert any(s["id"].startswith("slack:") for s in watch["sources"])  # a Slack-bus example
        assert len(box) == 1 and box[0]["optional"] is True

    def test_no_dynamic_dispatch(self) -> None:
        assert "globals()" not in CTL.read_text()  # Cycode SAST: input-chosen callable


class TestRoutingSourceOfTruth:
    """Item 7: the shared model-routing.md is the one source; the room copy is checked against it."""

    @staticmethod
    def with_source(tmp_path: Path, room: Path, edit=None) -> Path:
        src = tmp_path / "mat" / "skills" / "e2e" / "references" / "model-routing.md"
        src.parent.mkdir(parents=True)
        text = (SEEDS / "model-routing.md").read_text()
        src.write_text(edit(text) if edit else text)
        routing = room / "model-routing.md"
        routing.write_text(routing.read_text().replace("Source: <model_routing_source>", f"Source: {src}")
                           .replace("Checked: 2026-11-30", "Checked: 2026-01-01"))
        return src

    def test_a_matching_source_needs_no_checked_date(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        write_board(room)
        self.with_source(tmp_path, room)
        out = run(room, "doctor").stdout
        assert "differs from its Source" not in out and "older than 14 days" not in out, out

    def test_drift_fails_doctor_and_refresh_copies_the_source(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        write_board(room)
        self.with_source(tmp_path, room, lambda t: t.replace("| `qa` | sonnet | medium |", "| `qa` | opus | medium |"))
        out = run(room, "doctor").stdout
        assert "differs from its Source" in out and "qa" in out
        fixed = run(room, "doctor", "--refresh-routing")
        assert "refreshed" in fixed.stdout and "differs" not in fixed.stdout
        text = (room / "model-routing.md").read_text()
        assert "| `qa` | opus | medium |" in text and "Checked: 2026-12-01" in text
        assert "<!-- Every worker launch" in text  # the room file's own notes stay

    def test_the_seed_matches_mats_table_when_installed(self) -> None:
        """ROUTING_PATH (a file) makes this a hard check; otherwise the installed table, if any."""
        mc = load_ctl()
        pinned = os.environ.get("ROUTING_PATH")
        if pinned:
            assert Path(pinned).is_file(), f"ROUTING_PATH={pinned} is not a file"
            mat = Path(pinned)
        else:
            import glob as _glob
            hits = sorted(_glob.glob(mc.config_path(
                "~/.claude/skills/rep-kit/templates/representative/team-room/model-routing.md")),
                key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p)])  # 1.10 > 1.9
            if not hits:
                pytest.skip("table not installed here (set ROUTING_PATH to check); doctor checks the room "
                            "copy at runtime")
            mat = Path(hits[-1])
        assert mc.parse_routing((SEEDS / "model-routing.md").read_text()) == mc.parse_routing(mat.read_text())

    def test_skill_md_routing_line_is_generated_from_the_seed(self, tmp_path: Path) -> None:
        sys.path.insert(0, str(KIT / "scripts"))
        import rep_kit_render as rk
        out = tmp_path / "out"
        rk.render_stack(KIT / "examples" / "example-project" / "rep-kit.config.yaml", out, KIT)
        skill = next(out.glob("*-representative/SKILL.md")).read_text()
        import importlib.util as iu
        spec = iu.spec_from_file_location("mc2", CTL)
        mc = iu.module_from_spec(spec)
        spec.loader.exec_module(mc)
        for kind, (model, effort) in mc.parse_routing((SEEDS / "model-routing.md").read_text()).items():
            assert f"`{kind}` {model}/{effort}" in skill, kind


class TestIndependentReview:
    """The independent review of the fixes: launches it found the gate missing, and noise."""

    @pytest.mark.parametrize("cmd", [
        'for s in a b; do c --bg "Kind: review"; done',
        'if true; then c --bg "Kind: review"; fi',
        '{ c --bg "Kind: review"; }',
        '! c --bg "Kind: review"',
        'bash -lc \'c --bg "Kind: review"\'',
        'zsh -ic \'c --bg "Kind: review"\'',
        'bash -c -- \'c --bg "Kind: review"\'',
        'eval \'c --bg "Kind: review"\'',
        'coproc c --bg "Kind: review"',
        'sudo -u w c --bg "Kind: review"',
        'exec -a w c --bg "Kind: review"',
        'time -p c --bg "Kind: review"',
        'ksh -c \'c --bg "Kind: review"\'',
    ])
    def test_launch_behind_a_keyword_or_joined_flag_is_checked(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    def test_one_broken_launch_never_hides_anothers_violation(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").write_text("# no table\n")
        cmd = 'c --bg "Kind: qa"; c --bg --model sonnet --effort medium "Kind: qa"'
        assert "launch 1:" in denied(pretool(room, "Bash", {"command": cmd}))

    def test_a_bad_flag_stays_quiet_for_other_sessions(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        data = {"session_id": "someone-else", "tool_name": "Read", "tool_input": {}}
        proc = TestFailSafeGate.raw(room, "Read", {}, "--bogus")
        assert "bad hook flags: unrecognized arguments: --bogus" in proc.stderr  # the manager is told why
        env = {**os.environ, "REP_KIT_HOOK_NOW": NOW}
        other = subprocess.run([sys.executable, str(CTL), "pretool", "--room", str(room), "--bogus"],
                               input=json.dumps(data), capture_output=True, text=True, env=env, timeout=60)
        assert other.returncode == 0 and other.stdout == "" and "gate ERROR" not in other.stderr  # argparse usage only

    def test_a_held_ledger_lock_is_not_called_a_running_sweep(self, tmp_path: Path) -> None:
        import fcntl
        room = make_room(tmp_path)
        run(room, "sweep")
        write_board(room)
        fd = os.open(str(room / "ledger.lock"), os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            proc = run(room, "close")
        finally:
            os.close(fd)
        assert proc.returncode == 6 and "ledger.lock" in proc.stderr and "sweep is still" not in proc.stderr

    def test_the_documented_launch_shape_passes_and_a_bare_brief_path_does_not(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        lean = 'c --bg -n demo-x --model sonnet --effort medium "{}Read briefs/x.md. Return: 3 lines."'
        assert pretool(room, "Bash", {"command": lean.format("Kind: impl-thin\n")}) is None
        assert "Kind" in denied(pretool(room, "Bash", {"command": lean.format("")}))

    @pytest.mark.parametrize("cmd", ["echo if c --bg p", "git commit -m do", "if c --version; then echo; fi"])
    def test_keywords_as_arguments_are_left_alone(self, tmp_path: Path, cmd: str) -> None:
        assert not denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))  # `echo if c --bg` gets a note

    def test_a_bad_flag_with_a_missing_room_still_alerts(self, tmp_path: Path) -> None:
        proc = TestFailSafeGate.raw(tmp_path / "no-room", "Read", {}, "--bogus")
        assert proc.returncode == 0 and "gate ERROR" in proc.stderr


class TestReviewerReview:
    """A reviewer's review of #443 @ 4ad1d93f: launch shapes the gate missed, fail-open paths
    that went quiet, and the test gaps he listed."""

    @pytest.mark.parametrize("cmd", [
        'SID="$(claude --bg -n x \'go\')"',                                 # L305: "$(...)"
        'echo "$(claude --bg -n x go)"',
        'echo "started: `claude --bg -n x go`"',
        'cd /repo  # don\'t touch main\nclaude --bg -n x "do it"\necho done  # that\'s it',  # L281
        'caffeinate -i claude --bg -n x go',                                # L251: wrapper options
        'setsid -f claude --bg -n x go',
        'nohup -- claude --bg -n x go',
        'timeout 30m -- claude --bg -n x go',
        'stdbuf -oL claude --bg -n x go',
        "cat <<'EOF' | bash\nclaude --bg -n x go\nEOF",                    # L264: shell-fed text
        "sudo bash <<'EOF'\nclaude --bg -n x go\nEOF",
        "nohup bash <<'EOF'\nclaude --bg -n x go\nEOF",
        "ksh <<'EOF'\nclaude --bg -n x go\nEOF",
        'echo claude --bg -n x go | sh',
        'echo "at `date`"; SID="$(claude --bg -n x go)"',                  # a closing backtick opens nothing
    ])
    def test_every_reported_launch_shape_is_checked_and_denied(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        assert "effort" in denied(pretool(room, "Bash", {"command": cmd}))

    @pytest.mark.parametrize("cmd", [
        'c --bg -n w --model opus --effort medium "Kind: review\nrun `date` and it\'s `pwd` here"',
        "c --bg -n w --model opus --effort medium \"$(cat <<'EOF'\nKind: review\n1) step one\n"
        "2) then `c --bg -n y go` is text here\nEOF\n)\"",
    ])
    def test_substitution_text_in_a_compliant_prompt_stays_text(self, tmp_path: Path, cmd: str) -> None:
        assert pretool(make_room(tmp_path), "Bash", {"command": cmd}) is None

    def test_a_launch_the_parser_cannot_read_is_allowed_loudly(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # L344 backstop: the claude word then --bg, no parsed launch
        TestFailSafeGate.assert_allowed_and_loud(
            room, TestFailSafeGate.raw(room, "Bash", {"command": "ls | xargs claude --bg -n x"}))
        assert UNPARSED in (room / "launch.log").read_text()

    @pytest.mark.parametrize("cmd", [
        'echo if c --bg p',
        'git commit -m "c --bg launches are gated now"',
        "cat > briefs/x.md <<'EOF'\nc --bg -n x go\nEOF",
        'python3 manager_ctl.py note --trigger x --text "c --bg was refused"',
        'grep -n -- --bg notes.md  # c --bg',
    ])
    def test_text_that_names_a_launch_gets_a_note_never_a_deny(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)  # round 3: a note, not the crash alarm

    @pytest.mark.parametrize("cmd", ['grep -n -- --bg notes.md', 'echo c is done', 'git status',
                                     'cd claude-code --background-x'])
    def test_text_without_both_words_stays_quiet(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        assert pretool(room, "Bash", {"command": cmd}) is None
        assert not (room / "launch.log").exists()

    def test_a_violation_still_denies_when_the_table_is_a_symlink(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # L231 / L531
        real = tmp_path / "elsewhere.md"
        (room / "model-routing.md").rename(real)
        (room / "model-routing.md").symlink_to(real)
        assert "effort" in denied(pretool(room, "Bash", {"command": 'c --bg -n x "Kind: review"'}))
        assert "model" in denied(pretool(room, "Agent", {"prompt": "Kind: review", "effort": "high"}))

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads mode 000")
    def test_a_violation_still_denies_when_the_table_is_unreadable(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").chmod(0)
        try:
            assert "effort" in denied(pretool(room, "Bash", {"command": 'c --bg -n x "Kind: review"'}))
        finally:
            (room / "model-routing.md").chmod(0o600)

    def test_a_bad_session_file_alerts_instead_of_turning_the_gate_off(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # L389
        (room / "manager.session").write_text("not a session id!\n")
        TestFailSafeGate.assert_allowed_and_loud(room, TestFailSafeGate.raw(room, "Agent", {"prompt": "x"}))

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads mode 000")
    def test_doctor_reports_an_unreadable_session_file(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "manager.session").chmod(0)
        try:
            proc = run(room, "doctor")
        finally:
            (room / "manager.session").chmod(0o600)
        assert proc.returncode == 1 and "Traceback" not in proc.stderr and "manager.session" in proc.stdout

    def test_retro_counts_gate_crashes(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # L1103
        (room / "launch.log").write_text("2026-12-01 09:00\tcrash\tAgent\tGateInternal: no table\n")
        out = run(room, "retro").stdout
        assert "hook errors 1" in out and "last crash: Agent GateInternal: no table" in out

    @pytest.mark.parametrize("output, status", [
        ('{"error": "auth failed"}', "UNVERIFIED"),
        ('{"new_messages": "3"}', "UNVERIFIED"),
        ('{"new_messages": 2}', "- mb: 2"),               # mailbox.py leaves out an empty sent_updates
        ('{"new_messages": 1, "sent_updates": [{}]}', "- mb: 2"),
    ])
    def test_a_missing_count_key_is_unverified_not_zero(self, tmp_path: Path, output: str, status: str) -> None:
        src = py_source("mb", f"print({output!r})")  # L820
        src["count"] = "json:new_messages+sent_updates"
        assert status in run(make_room(tmp_path, [src]), "sweep").stdout

    def test_an_object_without_a_known_list_is_unverified(self, tmp_path: Path) -> None:
        out = run(make_room(tmp_path, [py_source("api", "print('{\"error\": \"auth\"}')")]), "sweep").stdout
        assert "api: UNVERIFIED" in out

    @pytest.mark.parametrize("edit, why", [
        (lambda w: w["calendar"].update(hours="9:00-18:00"), "hours"),
        (lambda w: w["calendar"].update(days="weekdays"), "days"),
        (lambda w: w["bands"].update(tight="5m"), "bands.tight"),
        (lambda w: w.update(calendar=[]), "calendar"),
        (lambda w: w.update(sources=5), "sources list"),
    ])
    def test_a_bad_watch_json_is_refused_by_close_and_doctor(self, tmp_path: Path, edit, why: str) -> None:
        room = make_room(tmp_path)  # L167
        watch = json.loads((room / "watch.json").read_text())
        edit(watch)
        (room / "watch.json").write_text(json.dumps(watch))
        proc = run(room, "cadence")
        assert proc.returncode != 0 and why in proc.stderr and "Traceback" not in proc.stderr
        assert why in run(room, "doctor").stdout

    def test_a_watch_json_that_is_a_list_is_refused(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "watch.json").write_text("[]")
        proc = run(room, "cadence")
        assert "sources list" in proc.stderr and "Traceback" not in proc.stderr
        assert "sources list" in run(room, "doctor").stdout

    def test_doctor_fails_a_watch_json_that_is_not_json(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "watch.json").write_text("{not json")
        assert "is not JSON" in run(room, "doctor").stdout

    def test_list_days_and_defaults_still_load(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "watch.json").write_text(json.dumps({"calendar": {"tz": "UTC", "days": ["mon", "tue"]},
                                                     "sources": []}))
        assert run(room, "cadence").returncode == 0

    def test_an_undelivered_alert_is_not_marked_sent(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # L484: no board, no mailbox -> nothing delivered
        (room / "model-routing.md").unlink()
        board = (room / "STATE.md").read_text()
        (room / "STATE.md").unlink()
        TestFailSafeGate.raw(room, "Agent", {"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert not (room / "gate-crash.json").exists()
        (room / "STATE.md").write_text(board)
        TestFailSafeGate.raw(room, "Agent", {"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert "| GATE |" in (room / "STATE.md").read_text()

    def test_mailbox_glob_follows_claude_config_dir(self, tmp_path: Path, monkeypatch) -> None:
        mc = load_ctl()  # rep_kit_render.py L665
        mb = tmp_path / "cfg" / "plugins" / "cache" / "m" / "toolkit" / "1.0" / "mailbox.py"
        mb.parent.mkdir(parents=True)
        mb.write_text("")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
        assert mc.mailbox_py({"mailbox_glob": "~/.claude/plugins/cache/*/toolkit/*/mailbox.py"}) == str(mb)

    def test_a_mistyped_room_says_first_run(self, tmp_path: Path) -> None:
        for cmd in ("sweep", "close"):  # Minor: room_lock before any room check
            proc = run(tmp_path / "no-such-room", cmd)
            assert proc.returncode != 0 and "First run" in proc.stderr and "Traceback" not in proc.stderr

    def test_a_source_with_an_invalid_byte_still_counts(self, tmp_path: Path) -> None:
        code = "import sys; sys.stdout.buffer.write(b'[1, 2]\\n\\xff\\n')"
        src = py_source("raw", code)
        src["count"] = "lines"
        assert "- raw: 2" in run(make_room(tmp_path, [src]), "sweep").stdout

    def test_refresh_routing_without_a_source_says_so(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert "does not resolve" in run(room, "doctor", "--refresh-routing").stdout

    def test_the_band_reason_counts_this_sweep(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # 2 empty rows + this empty sweep = 3: normal's first step
        ledger_with(room, ["| 2026-12-01 09:50 | wakeup | x | events=0 a=0 | none |",
                           "| 2026-12-01 09:40 | wakeup | x | events=0 a=0 | none |"])
        assert "band=normal delay=1800s (3 empty sweeps)" in run(room, "cadence").stdout

    # ---- test gaps
    def test_the_crash_alert_repeats_after_6_h_and_per_error(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        (room / "model-routing.md").unlink()
        call = lambda ti: TestFailSafeGate.raw(room, "Agent", ti)  # noqa: E731
        call({"prompt": BRIEF, "model": "opus", "effort": "medium"})
        call({"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert (room / "STATE.md").read_text().count("| GATE |") == 1
        seen = json.loads((room / "gate-crash.json").read_text())
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=7)).isoformat()
        (room / "gate-crash.json").write_text(json.dumps({k: old for k in seen}))
        call({"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert (room / "STATE.md").read_text().count("| GATE |") == 2  # the window passed
        TestFailSafeGate.raw(room, "Bash", ["not", "an", "object"])
        assert (room / "STATE.md").read_text().count("| GATE |") == 3  # a different error
        (room / "gate-crash.json").write_text("{corrupt")
        call({"prompt": BRIEF, "model": "opus", "effort": "medium"})
        assert (room / "STATE.md").read_text().count("| GATE |") == 4  # a corrupt record alerts
        json.loads((room / "gate-crash.json").read_text())  # and is rewritten whole

    @pytest.mark.parametrize("bands, delay", [({"tight": 10}, "delay=60s"), ({"tight": 99999}, "delay=3600s")])
    def test_band_delays_are_clamped_to_the_wakeup_range(self, tmp_path: Path, bands: dict, delay: str) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["bands"].update(bands)
        (room / "watch.json").write_text(json.dumps(watch))
        assert f"band=tight {delay}" in run(room, "cadence", "--hot", "CI").stdout

    @pytest.mark.parametrize("tz, now, dead", [
        ("local", "2026-03-09 13:30", False),          # Mon 09:30 EDT, the day after spring-forward
        ("local", "2026-03-09 12:30", True),           # Mon 08:30 EDT
        ("Europe/London", "2026-03-30 08:30", False),  # Mon 09:30 BST (named zone, after its change)
        ("Europe/London", "2026-03-27 08:30", True),   # Fri 08:30 GMT
    ])
    def test_spring_forward_and_a_named_zone(self, tmp_path: Path, tz: str, now: str, dead: bool) -> None:
        room = make_room(tmp_path)
        watch = json.loads((room / "watch.json").read_text())
        watch["calendar"]["tz"] = tz
        (room / "watch.json").write_text(json.dumps(watch))
        env = {**os.environ, "REP_KIT_HOOK_NOW": now, "TZ": "America/New_York"}
        out = subprocess.run([sys.executable, str(CTL), "cadence", "--room", str(room)],
                             capture_output=True, text=True, env=env, timeout=60).stdout
        assert ("band=dead" in out) == dead, out

    @pytest.mark.parametrize("now, hours", [
        (dt.datetime(2026, 3, 8, 23, 0), 14),    # Sun 19:00 EDT -> Mon 09:00 EDT (13:00 UTC)
        (dt.datetime(2026, 3, 7, 23, 0), 38),    # Sat 18:00 EST -> across the change -> Mon 09:00 EDT
        (dt.datetime(2026, 11, 1, 23, 0), 15),   # Sun 18:00 EST -> Mon 09:00 EST (14:00 UTC)
    ])
    def test_until_hours_across_a_dst_change(self, now: dt.datetime, hours: int) -> None:
        cal = {"tz": "America/New_York", "days": "mon-fri", "hours": "09:00-18:00"}
        assert load_ctl().until_hours(cal, now.replace(tzinfo=dt.timezone.utc)) == hours * 3600


UNPARSED = "a claude --bg launch the gate could not parse"


def assert_text_only_note(room: Path, cmd: str) -> None:
    """Text that only names `c --bg`: allowed with a short note and an `unparsed` log line; no
    deny, no crash line (doctor and sweep stay green), no GATE row, no dedupe key taken."""
    proc = TestFailSafeGate.raw(room, "Bash", {"command": cmd}, "--claude-cmd", "c")
    assert proc.returncode == 0 and "gate ERROR" not in proc.stderr, proc.stderr
    out = json.loads(proc.stdout)
    assert "permissionDecision" not in out["hookSpecificOutput"] and "systemMessage" not in out
    assert "the gate could not read a launch here" in out["hookSpecificOutput"]["additionalContext"]
    log = (room / "launch.log").read_text()
    assert "\tunparsed\t" in log and "\tcrash\t" not in log
    assert "| GATE |" not in (room / "STATE.md").read_text() and not (room / "gate-crash.json").exists()


class TestGateGaps443:
    """The full review of #443 @ f2a1f9cf (2026-12-07): launch shapes still silent there."""

    def loud(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        TestFailSafeGate.assert_allowed_and_loud(room, TestFailSafeGate.raw(room, "Bash", {"command": cmd},
                                                                            "--claude-cmd", "c"))
        assert UNPARSED in (room / "launch.log").read_text()

    def test_background_is_the_bg_flag(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # `claude --help`: --bg, --background
        assert "effort" in denied(pretool(room, "Bash", {"command": "c --background --model fable 'Kind: mechanical'"}))
        assert "effort" in denied(pretool(room, "Bash", {"command": "ls | xargs echo; c --background 'Kind: review'"}))
        assert pretool(room, "Bash", {"command": "c --background --model haiku --effort low 'Kind: mechanical'"}) is None

    @pytest.mark.parametrize("cmd", [
        "cat <<\\EOF > b.md\nit's\nEOF\nSID=\"$(c --bg -n x go)\"",          # <<\EOF is a heredoc
        "c >/tmp/w.log 2>&1 --bg -n x go",                                   # a redirect mid-command
        "c 2>/dev/null --bg -n x go",
        ">/dev/null c --bg -n x go",
        "# note \\\nc --bg -n x go",                                          # `\` ends a comment's text
        "cat > /tmp/n <<'EOF'\npath C:\\\nEOF\nc --bg -n x go",               # ... and a quoted body's
        "c \\\n  --bg -n x go",                                                # a real continuation
        'bash <<< "c --bg -n x go"',                                         # here-strings
        "sh <<< 'c --bg -n x go'",
        "nohup bash <<< 'c --bg -n x go'",
        "echo $'don\\'t'; c --bg -n x go",                                  # shlex fails: top level still read
        "c --bg --model haiku --effort low --model fable 'Kind: mechanical'",  # which --model runs?
        "bash <<'EOF'\nc -n w \\\n  --bg go\nEOF",                         # a continuation a shell runs
        "cat <<'EOF' | \\\nbash\nc --bg -n x go\nEOF",                       # `| \` then the shell
        "bash <<'EOF'\nfoo \\\nEOF\nc --bg -n x go",                          # `\` before the terminator
        "echo $'don\\'t'; SID=\"$(c --bg -n x go)\"",                            # $'...' is read (round 3)
        "echo $'don\\'t'; bash -c 'c --bg -n x go'",
        "echo $'don\\'t'; c --bg --model haiku --effort low Kind:mechanical; bash -c 'c --bg -n x go'",
        "bash -c $'c --bg -n x go'",
        "echo $((1<<n))\nc --bg -n x go",                                      # a shift, not a heredoc
    ])
    def test_each_shape_is_parsed_and_denied(self, tmp_path: Path, cmd: str) -> None:
        assert denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    @pytest.mark.parametrize("cmd", [
        "bash <<'EOF'\nc --bg -n w \\\n  --model haiku --effort low 'Kind: mechanical'\nEOF",
        "c --bg --model haiku --model haiku --effort low 'Kind: mechanical'",
        "c >/tmp/w.log 2>&1 --bg --model haiku --effort low 'Kind: mechanical'",
    ])
    def test_compliant_forms_of_those_shapes_pass(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)
        assert pretool(room, "Bash", {"command": cmd}) is None
        assert "\tallow\t" in (room / "launch.log").read_text()

    @pytest.mark.parametrize("cmd", [
        "echo 'oops; bash -c \"c --bg -n x go\"",                                # shlex fails: nested missed
        "cat <<'EOF' | tee /dev/null | bash\nc --bg -n x go\nEOF",           # not parsed: the backstop
        "C=c; $C --bg -n x go",
        "bash -c 'C=c; $C --bg -n x go'",
        "eval \"C=c; $C --bg -n x go\"",
        "printf '%s' 'claude --bg -n x go' | sh",                             # quoted, but a shell reads it
        "echo 'c --bg -n x go' | tee f | sh",
    ])
    def test_each_unparsed_shape_alerts_loudly(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    def test_the_bg_word_alone_in_argv_still_names_a_launch(self) -> None:
        ctl = load_ctl()
        assert ctl.names_launch("x=claude; $x --background", "claude")
        assert not ctl.names_launch("claude-code --bg", "claude") and not ctl.names_launch("claude --bgx", "claude")


class TestReviewerRound3:
    """A reviewer's review of #443 @ ea559880 (2026-12-08): text that only names a launch must not
    raise the crash alarm, plus the test gaps he listed."""

    @pytest.mark.parametrize("cmd", [
        "python3 manager_ctl.py close --room R --items 'relaunched w1 with claude --bg (sonnet)'",
        "python3 manager_ctl.py note --trigger x --text 'w2: claude --bg was refused'",
        "pgrep -fl 'claude --bg'",
        "grep 'claude --bg' launch.log",
        "git commit -m \"$(cat <<'EOF'\nfix: gate every c --bg launch\n\nIt's checked now.\nEOF\n)\"",
        "gh pr create --title t --body \"$(cat <<'EOF'\n## Summary\nThe manager's `claude --bg` "
        "launches are gated; don't skip it.\nEOF\n)\"",
        "cat > briefs/x.md <<'EOF'\nLaunch: claude --bg -n w --model opus --effort medium \"Kind: review\"\nEOF",
        "bash <<'EOF'\ncat > run.sh <<'IN'\nc --bg -n y go\nIN\nEOF",           # a nested body is data
        "cat <<'EOF' | tee briefs/x.md\nclaude --bg -n x go\nEOF",           # piped, but to no shell
        "cat <<'EOF' | gh pr comment 1 -F -\nclaude --bg -n x go\nEOF",
    ])
    def test_a_harmless_mention_is_a_note_not_a_crash(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    def test_a_harmless_mention_leaves_doctor_green_and_a_real_miss_still_alerts(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)
        assert_text_only_note(room, "grep 'claude --bg' launch.log")
        assert "launch gate crashed" not in run(room, "doctor").stdout
        TestFailSafeGate.assert_allowed_and_loud(  # the shared dedupe key no longer swallows it
            room, TestFailSafeGate.raw(room, "Bash", {"command": "ls | xargs claude --bg -n x"}))

    @pytest.mark.parametrize("cmd", [
        "bash <<'EOF'\n# don't forget\nc --bg -n w --model opus --effort medium \"Kind: review\"\nEOF",
        "c --bg -n w --model opus --effort medium $'Kind: review\\nit\\'s fine'",
    ])
    def test_an_apostrophe_beside_a_compliant_launch_is_checked_quietly(self, tmp_path: Path, cmd: str) -> None:
        room = make_room(tmp_path)  # regression from f2a1f9cf: these raised the crash alarm
        assert pretool(room, "Bash", {"command": cmd}) is None
        log = (room / "launch.log").read_text()
        assert "\tallow\t" in log and "\tcrash\t" not in log

    @pytest.mark.parametrize("cmd", [
        "git commit -m 'c --bg'; c --bg --model fable 'Kind: mechanical'",
        "echo $'don\\'t'; c --bg --model fable 'Kind: mechanical'",
        "cl\\\naude --bg -n x go",                                            # a split command word
    ])
    def test_a_launch_beside_text_or_split_is_denied(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    @pytest.mark.parametrize("flags, ok", [
        ("--model haiku --effort low --effort low", True),
        ("--model haiku --effort low --effort high", False),
        ("--model=haiku --model=fable --effort low", False),
    ])
    def test_repeated_flags(self, tmp_path: Path, flags: str, ok: bool) -> None:
        out = pretool(make_room(tmp_path), "Bash", {"command": f"c --bg {flags} 'Kind: mechanical'"})
        assert (out is None) if ok else "given twice" in denied(out)

    def test_close_outside_the_calendar_stops(self, tmp_path: Path) -> None:
        room = make_room(tmp_path, [])
        run(room, "sweep", now="2026-12-01 23:00")
        out = run(room, "close", now="2026-12-01 23:00").stdout
        assert "band=dead STOP" in out and "arm NO ScheduleWakeup" in out and "delay=" not in out

    @pytest.mark.parametrize("now, want", [
        ("2026-12-01 07:59", "STOP"), ("2026-12-01 08:00", "STOP"), ("2026-12-01 08:55", "STOP"),
    ])
    def test_dead_band_edges(self, tmp_path: Path, now: str, want: str) -> None:
        assert want in run(make_room(tmp_path), "cadence", now=now).stdout

    def test_a_bad_session_file_does_not_alert_on_ungated_tools(self, tmp_path: Path) -> None:
        room = make_room(tmp_path)  # still open from round 2: is_manager ran before the tool filter
        (room / "manager.session").write_text("not a session id!\n")
        proc = TestFailSafeGate.raw(room, "Read", {"file_path": "x"})
        assert proc.returncode == 0 and not proc.stdout.strip() and "gate ERROR" not in proc.stderr


class TestReviewerFollowups443:
    """A reviewer's non-blocking follow-ups on #443 @ 564dbeb2 (2026-12-08 22:13Z)."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "echo 'c --bg -n x go' | bash -s -- arg",
    ])
    def test_a_pipe_into_a_shell_with_option_values_alerts(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    @pytest.mark.parametrize("cmd", [
        "claude --help | grep -- --bg",                                          # :555 two commands
        "ps aux | grep claude | grep -- --bg",
        "python3 \"$M\" send --to w --body 'claude --bg was refused'",           # an expansion as an argument
        "source .venv/bin/activate; grep 'claude --bg' launch.log",              # a file run nobody wrote here
        "./validate.sh && git commit -m 'gate every claude --bg launch'",
        "grep '$((' f; cat > notes <<EOF\nc --bg -n x go\nEOF",                  # :410 a quoted `$((`
        "command -v claude && claude --help | grep -- --bg",                     # `-v` left as a head
    ])
    def test_words_from_separate_commands_are_a_note(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    @pytest.mark.parametrize("cmd", [
        'CLAUDE="$HOME/.local/bin/claude"; "$CLAUDE" --bg -n w go',             # :577 a variable command
        'C="claude"; $C --bg -n w go',
        "C=claude; ${C} --bg -n w go",
        "CMD='claude --bg -n w go'; eval \"$CMD\"",
        'launch="claude --bg -n w go"; $launch',
        'FLAGS="--bg --model opus --effort high"; claude $FLAGS "Kind: review"',
        "cat > /tmp/l.sh <<'EOF'\nclaude --bg -n w go\nEOF\nbash /tmp/l.sh",    # a script written, then run
        "echo 'claude --bg -n w go' > run.sh && ./run.sh",
        "printf 'claude --bg -n w go' >> ./l.sh; source l.sh",
        "=claude 2>&1 --bg -n x go",                                             # still loud per command
        "$(which claude) --bg -n x go",
        "`which claude` --bg -n x go",
        "C=claude; ls | xargs $C --bg -n x go",                                  # a name set in one command,
        "D=--bg; xargs claude $D",                                               # run in another
        "alias cb=claude; cb --bg -n x go",
        "function l { claude \"$@\"; }; l --bg -n x go",
    ])
    def test_a_launch_through_a_variable_or_a_written_script_alerts(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    @pytest.mark.parametrize("cmd", [
        "(( y = 1<<n ))\nc --bg -n x go",                                        # :410 `((` is arithmetic
        "for ((i=0; i<<n; i++)); do :; done\nc --bg -n x go",
    ])
    def test_a_shift_in_arithmetic_is_not_a_heredoc(self, tmp_path: Path, cmd: str) -> None:
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))


class TestUprRound464:
    """review-bot's P1 findings on #464: a `-c` shell does not run stdin, an indirect head is a launch
    only when its assignment (or its arguments) names one, and shell option values are consumed."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "printf '%s\\n' 'claude --bg was refused' | bash -c 'cat'",           # 4861912369
        "echo 'c --bg -n x go' | sh -c 'wc -l'",
        "echo 'claude --bg' | zsh -ec 'cat >/dev/null'",
        "echo 'claude --bg' | env FOO=1 bash -o pipefail -c 'cat'",
        "bash -c 'cat' <<'EOF'\nclaude --bg -n x go\nEOF",
        "GREP=grep; \"$GREP\" 'claude --bg' launch.log",                         # 4861912383
        "GREP=grep; $GREP 'claude --bg' launch.log",
        "export GREP=rg; ${GREP} -n 'claude --bg' launch.log",
        "G='grep -F'; $G 'c --bg' launch.log",
        "echo 'claude --bg -n w go' >run.sh; bash -o pipefail -c 'wc -l run.sh'",
    ])
    def test_a_mention_is_a_note_not_a_crash(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg -n w go' >run.sh; bash -o pipefail run.sh",          # 4861912399
        "echo 'claude --bg -n w go' >run.sh; sh +o errexit run.sh",
        "echo 'claude --bg -n w go' >run.sh; bash -O extglob run.sh",
        "echo 'claude --bg -n w go' >run.sh; bash --rcfile /dev/null run.sh",
        "echo 'claude --bg -n w go' >run.sh; env X=1 bash -euo pipefail ./run.sh",
        "echo 'claude --bg -n w go' >run.sh; bash run.sh -c",
        "X=nohup; $X claude --bg -n x go",                                       # args name the launch
        "\"$CB\" --bg -n x 'Kind: run claude'",                               # set outside: unknown
        "C=$(which claude); \"$C\" --bg -n x go",
        "G=grep; G=claude; $G --bg -n x go",
    ])
    def test_a_launch_still_alerts(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)


class TestAssignmentScope464:
    """review-bot's P1 4890925939 on #464: `env C=grep true` and `C=grep true` set C for that command
    only, so a later `"$C"` is still the inherited (unknown) command and alerts."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "env C=grep true; \"$C\" --bg -n w 'Kind: run claude'",
        "C=grep true; \"$C\" --bg -n w 'Kind: run claude'",
    ])
    def test_a_child_only_assignment_does_not_name_the_command(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    @pytest.mark.parametrize("cmd", [
        "C=grep; \"$C\" 'claude --bg' launch.log",
        "export C=grep; \"$C\" 'claude --bg' launch.log",
        "A=1 C=grep; \"$C\" 'claude --bg' launch.log",
    ])
    def test_a_shell_assignment_still_counts(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)


class TestPrintedTextIsNotCode464:
    """review-bot's P1s 4867827759 and 4867903583 on #464: an assignment or a `> file` inside a quoted
    printed message is text, never the real assignment or write."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "printf '%s\\n' 'C=grep; claude --bg was refused'; \"$C\" --bg -n w go",   # 4867827759
        "echo 'x' # C=grep\n\"$C\" --bg -n w 'Kind: run claude'",
        "cat <<'EOF'\nC=grep\nEOF\n\"$C\" --bg -n w 'Kind: run claude'",
        "C=`which claude`; $C --bg -n w go",
    ])
    def test_a_fake_assignment_does_not_hide_a_launch(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    @pytest.mark.parametrize("cmd", [
        "printf '%s\\n' 'claude --bg was refused > /dev/null'; bash /dev/null",     # 4867903583
        "echo \"claude --bg was refused >> /dev/null\"; sh /dev/null",
        "echo 'claude --bg > run.sh'; ./run.sh",
    ])
    def test_a_quoted_write_is_not_a_write(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    def test_a_quoted_redirect_target_is_still_a_write(self, tmp_path: Path) -> None:
        self.loud(tmp_path, "echo 'claude --bg -n w go' > \"run.sh\" && ./run.sh")


class TestShellScriptOperand464:
    """review-bot's P1 4863922832 on #464: a shell given a script operand runs the script, not stdin,
    unless `-s` (then operands are positional arguments); piped or heredoc text is data."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "printf '%s\\n' 'claude --bg was refused' | bash /dev/null",            # 4863922832
        "bash /dev/null <<'EOF'\nclaude --bg -n x go\nEOF",
        "echo 'claude --bg -n x go' | sh run.sh",
        "echo 'claude --bg -n x go' | zsh ./run.zsh",
        "echo 'claude --bg -n x go' | dash run.sh arg",
        "echo 'claude --bg -n x go' | env FOO=1 bash run.sh",
        "echo 'claude --bg -n x go' | bash -- run.sh",
        "echo 'claude --bg -n x go' | bash -o pipefail run.sh",
        "echo 'claude --bg -n x go' | bash -euo pipefail --rcfile /dev/null run.sh",
        "echo 'claude --bg -n x go' | bash run.sh > out.log",
        "echo 'claude --bg -n x go' | bash -o pipefail run.sh 2>/dev/null",
        "echo 'claude --bg -n x go' | bash -o pipefail run.sh 2> /dev/null",
        "cat <<'EOF' | bash -e run.sh\nclaude --bg -n x go\nEOF",
    ])
    def test_a_script_operand_makes_stdin_data(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    @pytest.mark.parametrize("cmd", [
        "printf '%s\\n' 'claude --bg -n x go' | bash -s arg",
        "echo 'claude --bg -n x go' | bash -s -- x",
        "echo 'claude --bg -n x go' | zsh -es arg",
        "echo 'claude --bg -n x go' | env FOO=1 sh -o errexit -s arg",
        "bash -s arg <<'EOF'\nclaude --bg -n x go\nEOF",
    ])
    def test_a_stdin_shell_still_alerts(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)


class TestStdinShellOptionsAndRedirects464:
    """review-bot's P1 4867310588 on #464: `bash -o pipefail 2> /dev/null` still reads stdin, so the
    launch it runs is checked (denied without a Kind), not left as an unchecked note."""

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg -n w go' | bash -o pipefail 2> /dev/null",
        "echo 'claude --bg -n w go' | bash -o pipefail 2>/dev/null",
        "bash -o pipefail 2> /dev/null <<'EOF'\nclaude --bg -n w go\nEOF",
        "echo 'claude --bg -n w go' | bash 2>/dev/null",
        "echo 'claude --bg -n w go' | bash -o pipefail 2>>err.log 1>out.log",
        "echo 'claude --bg -n w go' | bash -o pipefail",
        "cat <<'EOF' | bash -euo pipefail\nclaude --bg -n w go\nEOF",
        "bash > out.log <<'EOF'\nclaude --bg -n w go\nEOF",
        "bash -o pipefail <<EOF\nclaude --bg -n w go\nEOF",
    ])
    def test_a_stdin_shell_launch_is_checked(self, tmp_path: Path, cmd: str) -> None:
        assert denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg -n w go' | bash -o pipefail run.sh 2>/dev/null",
        "echo 'claude --bg -n w go' | bash -o pipefail run.sh 2> /dev/null",
        "echo 'claude --bg -n w go' | bash -o pipefail -c 'cat' 2>/dev/null",
    ])
    def test_a_script_operand_with_a_redirect_stays_a_note(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)


class TestStdinOverride464:
    """review-bot's P1 4867465103 / 4867465112 on #464: an input redirect on the shell replaces the
    pipe as its stdin (piped text is not run); `-s` operands are arguments, not a script."""

    loud = TestGateGaps443.loud

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg was refused' | bash <<< 'cat'",                      # 4867465103
        "echo 'claude --bg -n w go' | bash < in.txt",
        "echo 'claude --bg -n w go' | bash -o pipefail <in.txt",
        "echo 'claude --bg -n w go' >run.sh; bash -s run.sh <<< 'cat run.sh'",  # 4867465112
    ])
    def test_a_mention_is_a_note(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)

    def test_a_here_string_is_still_judged(self, tmp_path: Path) -> None:
        assert denied(pretool(make_room(tmp_path), "Bash", {"command": "bash <<< 'c --bg -n x go'"}))

    def test_a_pipe_into_a_dash_s_shell_is_still_checked(self, tmp_path: Path) -> None:
        self.loud(tmp_path, "echo 'claude --bg -n w go' | bash -s arg")

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg -n w go' >run.sh; bash < /dev/null run.sh",          # review-bot P1 4867827765
        "echo 'claude --bg -n w go' >run.sh; bash run.sh < /dev/null",
    ])
    def test_a_script_run_with_a_stdin_redirect_is_still_checked(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    def test_a_script_operand_after_a_stdin_redirect_is_not_a_here_string_shell(self, tmp_path: Path) -> None:
        """review-bot P1 4867903571: `bash < /dev/null /dev/null` runs the empty script, not the here-string."""
        assert_text_only_note(make_room(tmp_path), "bash < /dev/null /dev/null <<< 'claude --bg -n w go'")


class TestUprRound2464:
    """review-bot's P1s on #464 round 2: a stdin redirect before `-c`, a quoted script name, a later
    reassignment, and an expanded redirect target."""

    loud = TestGateGaps443.loud

    def test_an_input_redirect_before_c_still_checks_the_launch(self, tmp_path: Path) -> None:  # 4916461224
        cmd = "bash -c < /dev/null 'claude --bg -n w go'"
        assert "effort" in denied(pretool(make_room(tmp_path), "Bash", {"command": cmd}))

    @pytest.mark.parametrize("cmd", [
        "echo 'claude --bg -n w go' > \"run worker.sh\"; bash \"run worker.sh\"",  # 4890387209
        "echo 'claude --bg -n w go' > 'run worker.sh'; ./'run worker.sh'",
        "\"$C\" --bg -n w go; C=grep; echo 'claude --bg'",                       # 4890387221
    ])
    def test_these_launches_alert(self, tmp_path: Path, cmd: str) -> None:
        self.loud(tmp_path, cmd)

    @pytest.mark.parametrize("cmd", [
        "claude --help | grep -- --bg > $LOG",                                   # 4890387197
        "claude --help 2>$ERR | grep -- --bg >> \"$LOG\"",
    ])
    def test_an_expanded_redirect_target_is_a_note(self, tmp_path: Path, cmd: str) -> None:
        assert_text_only_note(make_room(tmp_path), cmd)


class TestOwnProjectAnchor:
    """vendor-desk eec99ec0: a relative room anchors to the project the script is rendered
    into, so a session from another project sharing the settings never reads its own room."""

    def _ctl_at(self, tmp_path: Path, where: Path):
        assets = where / "assets"
        assets.mkdir(parents=True)
        for name in ("manager_ctl.py", "manager_hook.py"):
            (assets / name).write_text((KIT / "assets" / name).read_text())
        spec = importlib.util.spec_from_file_location("ctl_at", assets / "manager_ctl.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_project_install_anchors_before_claude_project_dir(self, tmp_path: Path, monkeypatch) -> None:
        proj = tmp_path / "proj"
        ctl = self._ctl_at(tmp_path, proj / ".claude" / "skills" / "demo-representative")
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "other"))
        assert ctl.anchor_room("docs/team-room") == proj / "docs" / "team-room"
        assert ctl.hook.resolve_room("docs/team-room", {}) == proj / "docs" / "team-room"
        assert ctl.anchor_room("/abs/room") == Path("/abs/room")

    def test_user_level_or_other_layout_falls_back_to_claude_project_dir(self, tmp_path: Path,
                                                                         monkeypatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "other"))
        for where in (tmp_path / "home" / ".claude" / "skills" / "demo-representative",
                      tmp_path / "consumer" / "demo-representative"):
            ctl = self._ctl_at(tmp_path, where)
            assert ctl.anchor_room("docs/team-room") == tmp_path / "other" / "docs" / "team-room"
            assert ctl.hook.resolve_room("docs/team-room", {}) == tmp_path / "other" / "docs" / "team-room"

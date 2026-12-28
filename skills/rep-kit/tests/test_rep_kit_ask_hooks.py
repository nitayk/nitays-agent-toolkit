"""Hook-level tests for ask_ledger.py hook-prompt / hook-stop (rep-kit ask ledger v1, T2).

Each test runs the hook as a subprocess with JSON on stdin, as Claude Code does
(modelled on TestManagerHook._run in scripts/tests/rep_kit/
test_rep_kit_render.py). Input shapes are the real UserPromptSubmit / Stop
inputs probed on 2026-10-09 (a `claude --bg` session); the Stop input has no
session_title. Repo-level location: see test_rep_kit_ask_ledger.py.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
_LEDGER_PY = _ASSETS / "ask_ledger.py"
_NOW = "2026-10-09T12:00:00Z"
_LOG_TS = "2026-10-09T12:00:00+00:00"
AGENT = "alex-demo"
SID = "4f1c2b9e-0d7a-4c55-9a51-6c2f3e8b1a00"


def _load():
    spec = importlib.util.spec_from_file_location("rep_kit_ask_ledger_h", _LEDGER_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


al = _load()


class Env:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.room = tmp_path / "room"
        self.room.mkdir()
        self.transcript = tmp_path / "transcript.jsonl"
        self.transcript.write_text("")

    # --- running the hooks -------------------------------------------------
    def run(self, verb: str, payload) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["REP_KIT_HOOK_NOW"] = _NOW
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, "-I", str(_LEDGER_PY), verb, "--agent-id", AGENT, "--room", str(self.room)],
            input=stdin, capture_output=True, text=True, env=env)

    def prompt_input(self, prompt: str, *, title=AGENT, session_id=SID, **extra) -> dict:
        d = {"cwd": str(self.tmp), "hook_event_name": "UserPromptSubmit", "permission_mode": "default",
             "prompt": prompt, "prompt_id": "p-1", "scratchpad_dir": str(self.tmp / "scratch"),
             "session_id": session_id, "transcript_path": str(self.transcript)}
        if title is not None:
            d["session_title"] = title
        d.update(extra)
        return d

    def stop_input(self, last: str, *, active=False, session_id=SID, **extra) -> dict:
        d = {"background_tasks": [], "cwd": str(self.tmp), "effort": "medium", "hook_event_name": "Stop",
             "last_assistant_message": last, "permission_mode": "default", "prompt_id": "p-1",
             "scratchpad_dir": str(self.tmp / "scratch"), "session_crons": [], "session_id": session_id,
             "stop_hook_active": active, "transcript_path": str(self.transcript)}
        d.update(extra)
        return d

    _pid = 0

    def next_pid(self) -> str:
        Env._pid += 1
        return f"pid-{Env._pid:04d}"

    def prompt(self, text: str, *, transcript_text=None, scheduled=False, **kw) -> subprocess.CompletedProcess:
        """Submit `text` the way Claude Code does: hook first, then the transcript line (same promptId)."""
        pid = kw.pop("prompt_id", None) or self.next_pid()
        proc = self.run("hook-prompt", self.prompt_input(text, prompt_id=pid, **kw))
        if scheduled:  # a ScheduleWakeup firing: the payload looks typed, the transcript does not
            self._append({"type": "user", "isMeta": True, "turnOrigin": "scheduled", "promptId": pid,
                          "message": {"role": "user", "content": transcript_text or text}})
        else:
            self.say(transcript_text or text, promptId=pid)
        return proc

    def context(self, proc) -> str:
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
        return out["hookSpecificOutput"]["additionalContext"]

    # --- transcript lines (shape of a real Claude Code JSONL transcript) ----
    _n = 0

    def _append(self, entry: dict) -> None:
        Env._n += 1
        entry.setdefault("uuid", f"u-{Env._n:04d}")
        entry.setdefault("timestamp", "2026-10-09T12:00:00.500Z")  # just after the hook's (pinned) time
        entry.setdefault("sessionId", SID)
        entry.setdefault("isSidechain", False)
        with open(self.transcript, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def say(self, text: str, **extra) -> None:
        extra.setdefault("promptId", self.next_pid())
        self._append({"type": "user", "message": {"role": "user", "content": text},
                      "origin": {"kind": "human"}, "promptSource": "typed", "turnOrigin": "human", **extra})

    def noise(self) -> None:
        self._append({"type": "user", "isMeta": True, "promptSource": "system",
                      "origin": {"kind": "peer", "from": "uds:/tmp/cc-x.sock"},
                      "message": {"role": "user", "content": "Another Claude session sent a message:\nhi"}})
        self._append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]}})
        self._append({"type": "user", "isMeta": True, "message": {"role": "user", "content": [
            {"type": "text", "text": "Base directory for this skill: /x"}]}})
        self._append({"type": "user", "origin": {"kind": "task-notification"}, "promptSource": "system",
                      "message": {"role": "user", "content": "<task-notification>done</task-notification>"}})
        self._append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "working"}]}})

    # --- ledger -------------------------------------------------------------
    def ledger(self):
        r = al.open_room(self.room)
        try:
            return al.replay(r)
        finally:
            r.close()

    def states(self) -> dict:
        return {i: r.state for i, r in self.ledger().rows.items()}

    def deliver(self, rid: str, note: str = "done") -> None:
        r = al.open_room(self.room)
        try:
            al.deliver(r, rid, note, now=al.utc_now())
        finally:
            r.close()

    def line(self) -> str:
        return al.line(self.ledger())

    def log(self) -> list:
        path = self.room / "hook.log"
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _manager(env: Env) -> None:
    (env.room / "manager.session").write_text(SID + "\n")


# --- identity gate (AC7) ------------------------------------------------------

def test_title_match_files_and_records_session(env) -> None:
    ctx = env.context(env.prompt("what is the CI state of #331?"))
    assert ctx == ("📬 filed A1 (open)\n"
                   '📬 1 open: A1 "what is the CI state of…" — ack <id> | ack all | ack last')
    assert (env.room / "manager.session").read_text().strip() == SID
    assert env.states() == {"A1": "open"}


def test_session_file_match_without_title(env) -> None:
    _manager(env)
    proc = env.prompt("next ask", title=None)
    assert env.context(proc).startswith("📬 filed A1 (open)")


@pytest.mark.parametrize("kw", [{"title": "someone-else"}, {"title": None}])
def test_other_session_silent(env, kw) -> None:
    proc = env.prompt("hello", **kw)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    assert not (env.room / "asks.jsonl").exists()
    assert not (env.room / "manager.session").exists()


def test_subagent_silent_even_with_title(env) -> None:
    _manager(env)
    proc = env.prompt("hello", agent_id="sub-1", agent_type="general-purpose")
    assert (proc.returncode, proc.stdout) == (0, "")
    assert not (env.room / "asks.jsonl").exists()
    stop = env.run("hook-stop", env.stop_input("", agent_id="sub-1"))
    assert (stop.returncode, stop.stdout) == (0, "")


# --- sources (R2) -------------------------------------------------------------

@pytest.mark.parametrize("text,source", [
    ("⏰ watch firing: sweep the PRs", "watch"),
    ("Another Claude session sent a message:\n<cross-session-message from=x>hi", "peer"),
    ("<cross-session-message from=\"x\">hi</cross-session-message>", "peer"),
    ("[SYSTEM NOTIFICATION] worker done", "system"),
    ("<task-notification><task-id>t1</task-id></task-notification>", "system"),
])
def test_non_dev_sources_are_noise(env, text, source) -> None:
    ctx = env.context(env.prompt(text))
    assert ctx == f"📬 recorded A1 (noise: {source})"
    assert env.states() == {"A1": "noise"}
    assert env.ledger().rows["A1"].source == source


@pytest.mark.parametrize("text", ["ok", "thanks 👍", "go", "/compact keep the ledger", "  ack, I see"])
def test_every_dev_prompt_opens_a_row(env, text) -> None:
    env.prompt(text)
    assert env.states() == {"A1": "open"}
    assert env.ledger().rows["A1"].source == "dev"


# --- closing grammar (R3, R4, AC4) --------------------------------------------

def _two_unread_one_open(env) -> None:
    env.prompt("first question")
    env.prompt("second question")
    env.prompt("third, still open")
    env.deliver("A1")
    env.deliver("A2")


def test_ack_by_id(env) -> None:
    _two_unread_one_open(env)
    ctx = env.context(env.prompt("ack A1"))
    assert ctx.splitlines()[0] == '📬 closed A1 "first question" (acked)'
    assert env.states() == {"A1": "acked", "A2": "unread", "A3": "open", "A4": "noise"}
    assert ctx.splitlines()[-1] == env.line()


def test_leading_ack_then_rest_files_new_row(env) -> None:
    _two_unread_one_open(env)
    ctx = env.context(env.prompt("ack A1, now rebase #331 onto main"))
    assert ctx.splitlines()[:2] == ['📬 closed A1 "first question" (acked)', "📬 filed A5 (open)"]
    led = env.ledger()
    assert led.rows["A5"].text == "now rebase #331 onto main" and led.rows["A5"].state == "open"
    assert led.rows["A1"].state == "acked"


def test_ack_all_closes_only_unread(env) -> None:
    _two_unread_one_open(env)
    ctx = env.context(env.prompt("ACK ALL"))
    assert ctx.splitlines()[:2] == ['📬 closed A1 "first question" (acked)',
                                    '📬 closed A2 "second question" (acked)']
    assert env.states()["A3"] == "open"


def test_ack_last_closes_latest_delivered(env) -> None:
    _two_unread_one_open(env)
    env.deliver("A1", "re-delivered")
    env.prompt("ack last")
    assert env.states()["A1"] == "acked" and env.states()["A2"] == "unread"


def test_ack_open_row_refused(env) -> None:
    _two_unread_one_open(env)
    ctx = env.context(env.prompt("ack A3"))
    assert ctx.splitlines()[0] == "📬 no change: A3 is open (not delivered); drop A3 to close it"
    assert env.states()["A3"] == "open"


@pytest.mark.parametrize("text,msg", [
    ("ack A9", "📬 no change: A9 (unknown id)"),
    ("drop all", "📬 no change: drop needs ids by name"),
    ("reopen last", "📬 no change: reopen needs ids by name"),
])
def test_unknown_or_unnamed_ids_change_nothing(env, text, msg) -> None:
    _two_unread_one_open(env)
    before = env.states()
    ctx = env.context(env.prompt(text))
    assert ctx.splitlines()[0] == msg
    after = env.states()
    assert {k: v for k, v in after.items() if k in before} == before
    assert all(v == "noise" for k, v in after.items() if k not in before)


def test_drop_and_reopen_by_name(env) -> None:
    _two_unread_one_open(env)
    env.prompt("drop A3 A2")
    assert (env.states()["A2"], env.states()["A3"]) == ("dropped", "dropped")
    ctx = env.context(env.prompt("reopen A3"))
    assert ctx.splitlines()[0] == '📬 reopened A3 "third, still open" (open)'
    assert env.states()["A3"] == "open"
    ctx = env.context(env.prompt("drop A1. ack A2"))  # only the leading clause closes
    assert env.states()["A1"] == "dropped" and env.states()["A2"] == "dropped"
    assert env.ledger().rows[ctx.splitlines()[1].split()[2]].text == "ack A2"


def test_closing_events_are_hook_authored(env) -> None:
    _two_unread_one_open(env)
    env.prompt("ack A1")
    lines = [json.loads(x) for x in (env.room / "asks.jsonl").read_text().splitlines()]
    ack = [e for e in lines if e["ev"] == "ack"]
    assert ack and all(e["by"] == "hook" for e in ack)


# --- intake failure (R7) ---------------------------------------------------------

def test_exception_still_records_minimal_row(env) -> None:
    (env.room / "asks-text").write_text("not a dir")
    proc = env.prompt("please do the thing")
    assert proc.returncode == 0
    led = env.ledger()
    (row,) = led.rows.values()
    assert row.state == "open" and row.intake_error and row.text == "please do the thing"
    assert env.line().endswith("⚠ ledger intake failed")
    assert "⚠ ledger intake failed" in env.context(proc)
    (entry,) = env.log()
    assert entry.startswith(f"{_LOG_TS}\task:prompt\t{SID}\terror:")
    assert entry.endswith("recorded:A1")


# --- the Stop gate (AC6) --------------------------------------------------------

def test_stop_blocks_once_when_line_missing(env) -> None:
    _manager(env)
    env.prompt("what broke?")
    proc = env.run("hook-stop", env.stop_input("Here is the answer."))
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {
        "decision": "block",
        "reason": 'Open your reply with this exact line: 📬 1 open: A1 "what broke?" — ack <id> | ack all | ack last'}


def test_stop_hook_active_never_blocks(env) -> None:
    _manager(env)
    env.prompt("what broke?")
    proc = env.run("hook-stop", env.stop_input("Still no line.", active=True))
    assert json.loads(proc.stdout) == {"systemMessage": '📬 1 open: A1 "what broke?" — ack <id> | ack all | ack last'}
    assert env.log()[-1] == f"{_LOG_TS}\task:stop\t{SID}\tmiss-after-block"


def test_stop_passes_when_line_present_whitespace_normalised(env) -> None:
    _manager(env)
    env.prompt("what broke?")
    reply = '📬 1 open:   A1 "what broke?" — ack <id> |\nack all | ack last\n\nThe answer is X.'
    proc = env.run("hook-stop", env.stop_input(reply))
    assert (proc.returncode, proc.stdout) == (0, "")
    assert env.log()[-1] == f"{_LOG_TS}\task:stop\t{SID}\tpass"


def test_stop_passes_when_ledger_empty(env) -> None:
    _manager(env)
    proc = env.run("hook-stop", env.stop_input("hi"))
    assert (proc.returncode, proc.stdout) == (0, "")
    assert env.log()[-1] == f"{_LOG_TS}\task:stop\t{SID}\tempty"


def test_stop_matches_on_session_file_only(env) -> None:
    env.prompt("what broke?", title=AGENT)  # records manager.session
    other = env.run("hook-stop", env.stop_input("x", session_id="other-session"))
    assert (other.returncode, other.stdout) == (0, "")
    (env.room / "manager.session").unlink()
    again = env.run("hook-stop", env.stop_input("x", session_title=AGENT))
    assert (again.returncode, again.stdout) == (0, "")


# --- reconcile (R11) -------------------------------------------------------------

def test_reconcile_files_transcript_only_message_once(env) -> None:
    _manager(env)
    env.prompt("first ask")
    env.noise()
    env.say("typed while you were mid-turn")  # never reached UserPromptSubmit
    proc = env.run("hook-stop", env.stop_input("reply"))
    rows = env.ledger().rows
    assert [(r.id, r.text, r.state) for r in rows.values()] == [
        ("A1", "first ask", "open"), ("A2", "typed while you were mid-turn", "open")]
    ev = [json.loads(x) for x in (env.room / "asks.jsonl").read_text().splitlines()][-1]
    assert ev["by"] == "hook-reconcile"
    assert json.loads(proc.stdout)["reason"].endswith(
        '📬 2 open: A1 "first ask" · A2 "typed while you were mid…" — ack <id> | ack all | ack last')
    assert env.log()[-1] == f"{_LOG_TS}\task:stop\t{SID}\tblock reconciled:A2"
    env.run("hook-stop", env.stop_input("reply"))
    env.prompt("second ask")
    env.run("hook-stop", env.stop_input("reply"))
    assert [r.text for r in env.ledger().rows.values()] == [
        "first ask", "typed while you were mid-turn", "second ask"]


def test_reconcile_counts_repeated_text(env) -> None:
    _manager(env)
    env.prompt("go")
    env.run("hook-stop", env.stop_input("reply"))
    env.prompt("go")
    env.say("go")  # the same word again, mid-turn
    env.run("hook-stop", env.stop_input("reply"))
    assert [r.text for r in env.ledger().rows.values()] == ["go", "go", "go"]


def test_reconcile_does_not_refile_closing_prompts(env) -> None:
    _manager(env)
    env.prompt("q")
    env.deliver("A1")
    env.prompt("ack A1")
    env.prompt("ack A9")
    env.run("hook-stop", env.stop_input("reply"))
    assert env.states() == {"A1": "acked", "A2": "noise", "A3": "noise"}


def test_reconcile_skips_history_before_the_ledger(env) -> None:
    _manager(env)
    env.say("old message from before the hooks", timestamp="2026-10-08T09:00:00.000Z")
    env.prompt("first ask")
    env.run("hook-stop", env.stop_input("reply"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask"]


# --- hook.log (AC14) --------------------------------------------------------------

def test_hook_log_lines(env) -> None:
    env.prompt("q1")
    env.deliver("A1")
    env.prompt("ack A1, and then q2")
    env.prompt("⏰ wake")
    env.run("hook-stop", env.stop_input("no line"))
    env.prompt("x", title="someone-else", session_id="other")
    assert env.log() == [
        f"{_LOG_TS}\task:prompt\t{SID}\tfiled:A1",
        f"{_LOG_TS}\task:prompt\t{SID}\tclosed:A1 filed:A3",
        f"{_LOG_TS}\task:prompt\t{SID}\tnoise:A4",
        f"{_LOG_TS}\task:stop\t{SID}\tblock",
        f"{_LOG_TS}\task:prompt\tother\tno-match",
    ]


def test_bad_stdin_exits_zero_silently(env) -> None:
    proc = env.run("hook-prompt", "{not json")
    assert (proc.returncode, proc.stdout) == (0, "")
    proc = env.run("hook-stop", "{not json")
    assert (proc.returncode, proc.stdout) == (0, "")


def test_prompt_text_sha_matches_transcript_text(env) -> None:
    env.prompt("exact text")
    ev = json.loads((env.room / "asks.jsonl").read_text().splitlines()[0])
    assert ev["sha"] == hashlib.sha256(b"exact text").hexdigest()


# --- review round 1: hook-prompt (F1, F2, F4, F6) ----------------------------------

_NOT_IN = "this message is NOT in the ledger"


def _out(proc) -> dict:
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_session_write_failure_still_files(env) -> None:
    ms = env.room / "manager.session"
    ms.write_text("not a valid id!\n")
    ms.chmod(0o444)
    try:
        ctx = env.context(env.prompt("please ship X"))
    finally:
        ms.chmod(0o644)
    assert ctx.startswith("📬 filed A1 (open)")
    assert "error:session-write" in env.log()[-1]


def test_symlinked_hook_log_still_files_and_logs_to_stderr(env, tmp_path) -> None:
    os.symlink(tmp_path / "elsewhere.log", env.room / "hook.log")
    proc = env.prompt("please ship X")
    assert env.context(proc).startswith("📬 filed A1 (open)")
    assert "ask:prompt" in proc.stderr and not (tmp_path / "elsewhere.log").exists()


def test_missing_room_is_visible_to_the_manager(env) -> None:
    env.room.rmdir()
    out = _out(env.run("hook-prompt", env.prompt_input("please ship X")))
    msg = f"📬 ⚠ ledger intake failed (no-room): {_NOT_IN}"
    assert out["systemMessage"] == msg
    assert out["hookSpecificOutput"]["additionalContext"] == msg


def test_missing_room_silent_for_other_sessions(env) -> None:
    env.room.rmdir()
    proc = env.run("hook-prompt", env.prompt_input("hi", title="someone-else"))
    assert (proc.returncode, proc.stdout) == (0, "")


def test_held_lock_fails_visibly_within_seconds(env) -> None:
    import fcntl
    fd = os.open(env.room / "asks.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        cmd = [sys.executable, "-I", str(_LEDGER_PY), "hook-prompt", "--agent-id", AGENT, "--room", str(env.room)]
        proc = subprocess.run(cmd, input=json.dumps(env.prompt_input("please ship X")),
                              capture_output=True, text=True, timeout=10)
    finally:
        os.close(fd)
    out = json.loads(proc.stdout)
    assert out["systemMessage"] == f"📬 ⚠ ledger intake failed (LedgerError): {_NOT_IN}"
    assert env.log()[-1].endswith("error:LedgerError record-failed")


def test_intake_failure_also_reaches_the_dev(env) -> None:
    (env.room / "asks-text").write_text("not a dir")
    out = _out(env.prompt("please do the thing"))
    assert out["systemMessage"].startswith("📬 ⚠ ledger intake failed (NotADirectoryError); recorded as A1")


def test_title_match_rerecords_a_different_session(env) -> None:
    (env.room / "manager.session").write_text("old-sess\n")
    env.prompt("after /clear")
    assert (env.room / "manager.session").read_text() == SID + "\n"
    assert env.log()[-1] == f"{_LOG_TS}\task:prompt\t{SID}\tfiled:A1 replaced:old-sess"


def test_agent_message_handback_is_peer_noise(env) -> None:
    ctx = env.context(env.prompt('<agent-message from="worker-1">T2 done, 3 commits</agent-message>'))
    assert ctx == "📬 recorded A1 (noise: peer)"


@pytest.mark.parametrize("text", [
    "ack all the review comments", "ack last-minute changes", "drop A2 and A3 from scope",
    "ack A1 - later", "ack A1 — later", "ack all-hands notes"])
def test_close_needs_end_newline_or_punctuation(env, text) -> None:
    _two_unread_one_open(env)
    before = env.states()
    ctx = env.context(env.prompt(text))
    assert ctx.startswith("📬 filed A4 (open)")
    assert {k: v for k, v in env.states().items() if k in before} == before


@pytest.mark.parametrize("text", ["ack A1-A3", "drop A1 – A2", "ack A1—A2"])
def test_ranges_refused(env, text) -> None:
    _two_unread_one_open(env)
    before = env.states()
    ctx = env.context(env.prompt(text))
    assert ctx.splitlines()[0] == "📬 no change: ranges not supported"
    assert {k: v for k, v in env.states().items() if k in before} == before


def test_zero_padded_id_normalised(env) -> None:
    _two_unread_one_open(env)
    env.prompt("ack A01")
    assert env.states()["A1"] == "acked"


def test_close_then_newline_rest_is_filed(env) -> None:
    _two_unread_one_open(env)
    ctx = env.context(env.prompt("ack A1\nthen rotate the key"))
    assert ctx.splitlines()[:2] == ['📬 closed A1 "first question" (acked)', "📬 filed A5 (open)"]
    assert env.ledger().rows["A5"].text == "then rotate the key"


def test_closings_also_go_to_the_dev_as_system_message(env) -> None:
    _two_unread_one_open(env)
    out = _out(env.prompt("ack A1"))
    assert out["systemMessage"] == '📬 closed A1 "first question" (acked)'
    assert "systemMessage" not in _out(env.prompt("plain new ask"))


def test_log_never_echoes_a_malformed_session_id(env) -> None:
    env.run("hook-prompt", env.prompt_input("x", title="someone-else", session_id="bad\tid\nforged"))
    assert env.log()[-1] == f"{_LOG_TS}\task:prompt\tinvalid\tno-match"


# --- review round 1: reconcile (F3, F4, F5) -----------------------------------------

def _events(env) -> list:
    return [json.loads(x) for x in (env.room / "asks.jsonl").read_text().splitlines()]


def test_prompt_events_carry_prompt_id(env) -> None:
    env.prompt("ask", prompt_id="pid-abc")
    assert _events(env)[0]["prompt_id"] == "pid-abc"


def test_reconcile_matches_prompt_id_before_sha(env) -> None:
    _manager(env)
    env.prompt("look at [Pasted text #1]", transcript_text="look at <pasted_content>a long log</pasted_content>")
    env.run("hook-stop", env.stop_input("reply"))
    assert [r.text for r in env.ledger().rows.values()] == ["look at [Pasted text #1]"]


def test_new_transcript_bypassed_repeat_is_filed(env, tmp_path) -> None:
    _manager(env)
    env.prompt("merge")
    env.run("hook-stop", env.stop_input("x"))
    env.transcript = tmp_path / "transcript2.jsonl"
    env.transcript.write_text("")
    env.say("merge", timestamp="2026-10-09T12:05:00.000Z")  # bypassed UserPromptSubmit
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["merge", "merge"]


def test_marks_are_kept_per_transcript(env, tmp_path) -> None:
    _manager(env)
    first = env.transcript
    env.prompt("one")
    env.run("hook-stop", env.stop_input("x"))
    env.transcript = tmp_path / "transcript2.jsonl"
    env.transcript.write_text("")
    env.prompt("two", )
    env.run("hook-stop", env.stop_input("x"))
    env.transcript = first
    env.run("hook-stop", env.stop_input("x"))
    marks = json.loads((env.room / "asks.reconcile").read_text())["marks"]
    assert set(marks) == {str(first), str(tmp_path / "transcript2.jsonl")}
    assert [r.text for r in env.ledger().rows.values()] == ["one", "two"]


def test_reconcile_skips_agent_message_handbacks(env) -> None:
    _manager(env)
    env.prompt("first ask")
    env.say('<agent-message from="worker-1">done</agent-message>')
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask"]


def test_scheduled_wakeup_close_is_undone(env) -> None:
    _manager(env)
    _two_unread_one_open(env)
    env.prompt("ack all", scheduled=True)
    assert env.states()["A1"] == "acked"
    proc = env.run("hook-stop", env.stop_input("x"))
    assert (env.states()["A1"], env.states()["A2"]) == ("unread", "unread")
    undo = [e for e in _events(env) if e["ev"] == "reopen"]
    assert [(e["id"], e["by"], e["via"]) for e in undo] == [("A1", "hook", "reconcile"), ("A2", "hook", "reconcile")]
    assert env.line().endswith("⚠ ledger: 2 closes undone (not typed by the dev)")
    assert env.log()[-1].endswith("undone:A1,A2")
    assert "closes undone" in json.loads(proc.stdout)["reason"]


def test_dev_typed_close_survives_the_cross_check(env) -> None:
    _manager(env)
    _two_unread_one_open(env)
    env.prompt("ack A1")
    env.prompt("drop A3")
    env.run("hook-stop", env.stop_input("x"))
    assert (env.states()["A1"], env.states()["A3"]) == ("acked", "dropped")
    assert not [e for e in _events(env) if e["ev"] == "reopen"]


def test_close_missing_from_transcript_is_kept_and_logged(env) -> None:
    # Round 2: undo only on positive evidence (scheduled / isMeta); no evidence keeps the close.
    _manager(env)
    _two_unread_one_open(env)
    env.run("hook-prompt", env.prompt_input("ack A2", prompt_id="pid-ghost"))  # no transcript entry
    env.run("hook-stop", env.stop_input("x"))
    assert env.states()["A2"] == "acked"
    assert env.log()[-1].endswith("close-unverified:A2")


def test_undone_warning_clears_when_the_dev_closes_again(env) -> None:
    _manager(env)
    _two_unread_one_open(env)
    env.prompt("ack A1", scheduled=True)
    env.run("hook-stop", env.stop_input("x"))
    env.prompt("ack A1")
    env.run("hook-stop", env.stop_input("x"))
    assert env.states()["A1"] == "acked" and "undone" not in env.line()


def test_transcript_parse_guards(env) -> None:
    _manager(env)
    env.prompt("first ask")
    env._append({"type": "user", "message": "a bare string message"})
    env.say("no timezone, still mid-turn", timestamp="2026-10-09T12:00:40")
    env.say("ancient, no timezone", timestamp="2026-10-01T09:00:00")
    env.run("hook-stop", env.stop_input("x"))
    texts = [r.text for r in env.ledger().rows.values()]
    assert texts == ["first ask", "no timezone, still mid-turn"]


# --- reviewer regressions (ported from the round-1 scratch tests) --------------------

def _session_start(env, source: str, sid: str):
    skill = env.tmp / "SKILL.md"
    skill.write_text("---\nname: x\n---\n<!-- manager-contract:start -->C<!-- manager-contract:end -->\n")
    e = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    e["REP_KIT_HOOK_NOW"] = _NOW
    payload = {"session_id": sid, "cwd": str(env.tmp), "hook_event_name": "SessionStart",
               "source": source, "session_title": AGENT}
    return subprocess.run([sys.executable, "-I", str(_ASSETS / "manager_hook.py"), "--agent-id", AGENT,
                           "--room", str(env.room), "--skill-md", str(skill)],
                          input=json.dumps(payload), capture_output=True, text=True, env=e)


def test_stop_gate_survives_clear(env) -> None:
    new = "9e9e9e9e-0000-4000-8000-000000000001"
    _session_start(env, "startup", SID)
    env.prompt("first ask")
    _session_start(env, "clear", new)
    env.prompt("ask after clear", session_id=new)
    proc = env.run("hook-stop", env.stop_input("reply without the line", session_id=new))
    assert json.loads(proc.stdout)["decision"] == "block"


def test_torn_tail_then_stop_keeps_the_next_ask(env) -> None:
    _manager(env)
    env.prompt("ask one")
    env.run("hook-stop", env.stop_input("x"))
    with open(env.room / "asks.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"ev": "prompt", "id": "A2", "ts": "2026-10-09T12:00:00Z", "by": "hook", "sour')
    env.prompt("ask two: rotate the key")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["ask one", "ask two: rotate the key"]


# --- review round 2 (R2-1 .. R2-4) ---------------------------------------------------

def _queued(env, text: str) -> None:
    """A message typed while the manager was mid-turn, as the real transcript stores it:
    an attachment, no promptId, no type:user entry."""
    env._append({"type": "attachment", "isMeta": False, "origin": {"kind": "human"},
                 "attachment": {"type": "queued_command", "prompt": text, "commandMode": "prompt",
                                "origin": {"kind": "human"}, "source_uuid": "7c51f72f"}})


# A message typed mid-turn: the hook gets the CURRENT TURN's prompt_id (Claude Code's
# requestJournal.promptId(); review round 3), and the transcript keeps the message only as a
# queued_command attachment inside that turn.

def _tool_result(env, pid: str) -> None:
    env._append({"type": "user", "promptId": pid, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]}})


def test_mid_turn_typed_ack_is_not_undone(env) -> None:
    _manager(env)
    env.prompt("summarise PR 329", prompt_id="pid-turn")
    env.deliver("A1")
    _tool_result(env, "pid-turn")
    assert "closed A1" in env.context(env.run("hook-prompt", env.prompt_input("ack A1", prompt_id="pid-turn")))
    _queued(env, "ack A1")
    env.run("hook-stop", env.stop_input("done"))
    assert env.states()["A1"] == "acked"
    assert "close-unverified" not in env.log()[-1]


def test_mid_turn_message_the_hook_missed_is_filed(env) -> None:
    _manager(env)
    env.prompt("first ask")
    _queued(env, "merge 312")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask", "merge 312"]


def test_queued_message_the_hook_saw_is_not_refiled(env) -> None:
    _manager(env)
    env.prompt("first ask", prompt_id="pid-turn")
    _tool_result(env, "pid-turn")
    env.run("hook-prompt", env.prompt_input("merge 312", prompt_id="pid-turn"))
    _queued(env, "merge 312")
    _tool_result(env, "pid-turn")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask", "merge 312"]


def test_queued_task_notification_is_not_an_ask(env) -> None:
    _manager(env)
    env.prompt("first ask")
    env._append({"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
                                                      "prompt": "<task-notification>x</task-notification>"}})
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask"]


def test_scheduled_close_found_by_sha_is_undone(env) -> None:
    _manager(env)
    _two_unread_one_open(env)
    env.run("hook-prompt", env.prompt_input("ack A1", prompt_id="pid-hook-only"))
    env._append({"type": "user", "isMeta": True, "turnOrigin": "scheduled",  # different promptId
                 "promptId": "pid-transcript", "message": {"role": "user", "content": "ack A1"}})
    env.run("hook-stop", env.stop_input("x"))
    assert env.states()["A1"] == "unread"


def test_old_v1_reconcile_mark_does_not_undo_history(env, tmp_path) -> None:
    env.prompt("summarise PR 329")
    env.deliver("A1")
    env.prompt("ack A1")                      # typed, in the OLD transcript
    env.transcript = tmp_path / "t2.jsonl"    # restarted: a new transcript
    env.transcript.write_text("")
    (env.room / "asks.reconcile").write_text(json.dumps({"uuid": "u-zzzz", "events": 4}))
    env.say("next ask", timestamp="2026-10-09T13:00:00.000Z", promptId="pid-new")
    env.run("hook-prompt", env.prompt_input("next ask", prompt_id="pid-new"))
    env.run("hook-stop", env.stop_input("done"))
    assert env.states()["A1"] == "acked"
    assert [r.text for r in env.ledger().rows.values() if r.source == "dev"] == ["summarise PR 329", "next ask"]


def test_no_marks_cross_checks_only_this_transcripts_time(env, tmp_path) -> None:
    env.prompt("q")
    env.deliver("A1")
    env.prompt("ack A1", scheduled=True)  # an old wakeup close, before this transcript began
    env.transcript = tmp_path / "t2.jsonl"
    env.transcript.write_text("")
    env._append({"type": "user", "isMeta": True, "turnOrigin": "scheduled", "promptId": "pid-old",
                 "message": {"role": "user", "content": "ack A1"}, "timestamp": "2026-10-09T13:00:00.000Z"})
    env.run("hook-stop", env.stop_input("x"))
    assert env.states()["A1"] == "acked"


def test_close_before_clear_is_not_undone_by_the_next_transcript(env, tmp_path) -> None:
    env.prompt("summarise PR 329")
    env.deliver("A1")
    env.prompt("ack A1")
    env.run("hook-stop", env.stop_input("x"))
    env.transcript = tmp_path / "t2.jsonl"
    env.transcript.write_text("")
    env._append({"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"},
                 "timestamp": "2026-10-09T12:00:03.000Z"})
    env._append({"type": "user", "isMeta": True, "turnOrigin": "scheduled", "promptId": "pid-x",
                 "message": {"role": "user", "content": "ack A1"}, "timestamp": "2026-10-09T12:00:04.000Z"})
    env.run("hook-stop", env.stop_input("y"))
    assert env.states()["A1"] == "acked"


def test_prompt_events_carry_session_and_transcript(env) -> None:
    env.prompt("ask")
    ev = _events(env)[0]
    assert (ev["session"], ev["transcript"]) == (SID, str(env.transcript))


def test_unwritable_hook_log_does_not_claim_loss(env) -> None:
    log = env.room / "hook.log"
    log.write_text("")
    log.chmod(0o444)
    try:
        proc = env.run("hook-prompt", env.prompt_input("please do X", prompt_id="pid-x"))
    finally:
        log.chmod(0o644)
    assert proc.returncode == 0 and "A1" in env.states()
    assert env.context(proc).startswith("📬 filed A1 (open)")
    assert "NOT in the ledger" not in proc.stdout


def test_mid_turn_ack_during_a_wakeup_turn_is_not_undone(env) -> None:
    _manager(env)
    env.prompt("summarise PR 329")
    env.deliver("A1")
    env.run("hook-stop", env.stop_input("x"))
    env.prompt("watch sweep (report-only)", prompt_id="pid-wake", scheduled=True)  # a wakeup turn
    _tool_result(env, "pid-wake")
    assert "closed A1" in env.context(env.run("hook-prompt", env.prompt_input("ack A1", prompt_id="pid-wake")))
    _queued(env, "ack A1")
    env.run("hook-stop", env.stop_input("done"))
    assert env.states()["A1"] == "acked"


def test_two_mid_turn_messages_in_one_turn_are_each_filed_once(env) -> None:
    _manager(env)
    env.prompt("first ask", prompt_id="pid-turn")
    for text in ("merge 312", "go"):
        env.run("hook-prompt", env.prompt_input(text, prompt_id="pid-turn"))
        _queued(env, text)
    _queued(env, "missed by the hook")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["first ask", "merge 312", "go", "missed by the hook"]


def test_wakeup_close_in_its_own_turn_is_still_undone(env) -> None:
    _manager(env)
    _two_unread_one_open(env)
    env.prompt("ack all", prompt_id="pid-wake", scheduled=True)
    env.run("hook-stop", env.stop_input("x"))
    assert (env.states()["A1"], env.states()["A2"]) == ("unread", "unread")


# --- review round 4: a turn prompt that files two events under one prompt_id ---------

@pytest.mark.parametrize("model", ["turn", "fresh"])
def test_close_with_rest_then_missed_identical_mid_turn(env, model) -> None:
    """'ack A1. go' files a close row and a rest row ('go') under one id; a 'go' typed mid-turn
    that the hook missed must still be filed (the rest event must not stand in for it)."""
    _manager(env)
    env.prompt("first ask")
    env.deliver("A1")
    env.run("hook-stop", env.stop_input("x"))
    env.prompt("ack A1. go", prompt_id="pid-T")
    _tool_result(env, "pid-T")
    _queued(env, "go")  # hook missed it (either id model: no hook event at all)
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values() if r.source == "dev"].count("go") == 2


def test_missed_turn_prompt_is_filed_when_only_its_mid_turn_message_was_seen(env) -> None:
    """The hook missed the turn prompt but saw a mid-turn message under the same (turn) id:
    that event belongs to the attachment, so the turn prompt must still be filed."""
    _manager(env)
    env.say("first ask", promptId="pid-T")              # never reached the hook
    env.run("hook-prompt", env.prompt_input("go", prompt_id="pid-T"))
    _queued(env, "go")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["go", "first ask"]


def test_long_close_with_rest_then_missed_identical(env) -> None:
    """The stored text is capped at 1000 chars, so the rest must be matched by the sha recorded
    at intake, not one re-derived from the capped text."""
    _manager(env)
    env.prompt("q1")
    env.deliver("A1")
    env.run("hook-stop", env.stop_input("x"))
    rest = "go " + "x" * 1100
    env.prompt("ack A1. " + rest, prompt_id="pid-T")
    _queued(env, rest)  # the hook missed this mid-turn copy
    env.run("hook-stop", env.stop_input("x"))
    full = [(env.room / "asks-text" / f"{r.id}.txt").read_text() for r in env.ledger().rows.values()
            if r.source == "dev"]
    assert full.count(rest) == 2
    close = next(e for e in _events(env) if e.get("source") == "close")
    assert close["rest_sha"] == hashlib.sha256(rest.encode()).hexdigest()


# --- Phase 8 gap 7f: the first-ever ask in an empty ledger --------------------------------

def test_first_ever_ask_lost_at_intake_is_filed_by_reconcile(env) -> None:
    import fcntl
    fd = os.open(env.room / "asks.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        proc = env.prompt("very first ask, lost at intake")  # title match records manager.session
    finally:
        os.close(fd)
    assert "NOT in the ledger" in proc.stdout and not (env.room / "asks.jsonl").exists()
    env.run("hook-stop", env.stop_input("x"))
    assert [(r.text, r.state) for r in env.ledger().rows.values()] == [("very first ask, lost at intake", "open")]


def test_empty_ledger_reconcile_skips_messages_older_than_manager_session(env) -> None:
    _manager(env)
    env.say("history from before this session was the manager", timestamp="2026-10-09T11:00:00.000Z")
    env.say("typed after, missed by the hook")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["typed after, missed by the hook"]


def test_empty_ledger_without_manager_session_files_nothing(env) -> None:
    r = al.open_room(env.room)
    try:
        env.say("anything")
        assert al.reconcile(r, str(env.transcript), al.utc_now()) == ([], [], [], [])
    finally:
        r.close()
    assert not (env.room / "asks.jsonl").exists()


def _old_manager_session(env, when: str = "2026-10-01T09:00:00Z") -> None:
    """A resumed session: manager.session was written at the original startup, days ago."""
    _manager(env)
    t = al._iso(when).timestamp()
    os.utime(env.room / "manager.session", (t, t))


@pytest.mark.parametrize("stop_pid", ["pid-now", "pid-not-in-transcript"])
def test_resumed_session_reset_ledger_does_not_refile_history(env, stop_pid) -> None:
    _old_manager_session(env)
    for i in range(3):
        env.say(f"old ask {i}", promptId=f"pid-old-{i}", timestamp=f"2026-10-0{i + 2}T10:00:00.000Z")
    env.say("reset the ledger please", promptId="pid-now")  # this turn; the hook missed it
    _queued(env, "and then rotate the key")                # typed mid-turn, also missed
    env.run("hook-stop", env.stop_input("x", prompt_id=stop_pid))
    assert [r.text for r in env.ledger().rows.values()] == ["reset the ledger please", "and then rotate the key"]


def test_stale_side_file_does_not_abort_reconcile(env) -> None:
    _manager(env)
    (env.room / "asks-text").mkdir()
    (env.room / "asks-text" / "A1.txt").write_text("left over from before a reset")
    env.say("lost first ask")
    _queued(env, "lost second ask")
    env.run("hook-stop", env.stop_input("x"))
    assert [r.text for r in env.ledger().rows.values()] == ["lost first ask", "lost second ask"]
    # moved aside (never deleted), so it cannot pass for A1's text; the line warns
    assert (env.room / "asks-text" / "A1.stale.txt").read_text() == "left over from before a reset"
    assert (env.room / "asks-text" / "A1.txt").read_text() == "lost first ask"  # the new row's text
    assert env.ledger().rows["A1"].intake_error == "side-file-skipped"
    assert "⚠ ledger intake failed" in env.line()
    assert "side-file-skipped:A1" in env.log()[-1]


def test_second_stale_side_file_gets_its_own_name(env) -> None:
    _manager(env)
    (env.room / "asks-text").mkdir()
    (env.room / "asks-text" / "A1.txt").write_text("newer stale")
    (env.room / "asks-text" / "A1.stale.txt").write_text("older stale")
    env.say("lost first ask")
    env.run("hook-stop", env.stop_input("x"))
    assert (env.room / "asks-text" / "A1.stale.txt").read_text() == "older stale"
    assert (env.room / "asks-text" / "A1.stale-2.txt").read_text() == "newer stale"



def _notification(env, pid: str, ts: str) -> None:
    env._append({"type": "user", "origin": {"kind": "task-notification"}, "promptSource": "system",
                 "promptId": pid, "timestamp": ts,
                 "message": {"role": "user", "content": "<task-notification>done</task-notification>"}})


def test_lost_mid_turn_ask_in_a_notification_turn_is_filed(env) -> None:
    """The turn was started by a task notification; the dev's ask is a queued attachment the hook
    lost; the Stop's prompt_id is not in the transcript. File the ask, not the history."""
    _old_manager_session(env)
    for i in range(2):
        env.say(f"old ask {i}", promptId=f"pid-old-{i}", timestamp=f"2026-10-0{i + 2}T10:00:00.000Z")
    _notification(env, "pid-N", "2026-10-09T12:00:00.500Z")
    _queued(env, "lost mid-turn ask")
    env.run("hook-stop", env.stop_input("x", prompt_id="pid-unknown"))
    assert [r.text for r in env.ledger().rows.values()] == ["lost mid-turn ask"]


def test_turn_bound_fallback_starts_at_the_turns_first_entry(env) -> None:
    """A skill body and a notification in the same turn come after the lost ask: the bound is the
    turn's first entry, not the last prompt entry."""
    _old_manager_session(env)
    env.say("old ask", promptId="pid-old", timestamp="2026-10-02T10:00:00.000Z")
    env.say("lost first ask", promptId="pid-T", timestamp="2026-10-09T12:00:00.500Z")
    env._append({"type": "user", "isMeta": True, "promptId": "pid-T", "timestamp": "2026-10-09T12:00:01.000Z",
                 "message": {"role": "user", "content": [{"type": "text", "text": "Base directory for this skill: /x"}]}})
    _notification(env, "pid-T", "2026-10-09T12:00:02.000Z")
    env.run("hook-stop", env.stop_input("x", prompt_id="pid-unknown"))
    assert [r.text for r in env.ledger().rows.values()] == ["lost first ask"]

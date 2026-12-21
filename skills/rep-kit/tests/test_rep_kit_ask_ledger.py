"""Unit tests for skills/agent/rep-kit/assets/ask_ledger.py (rep-kit ask ledger v1, T1).

They live at the repo level, not in the skill folder, because the AppSec skill
scanner stops scanning a skill folder above 60 files (same reason as the golden
fixtures and the rest of the rep-kit suite in scripts/tests/rep_kit*/).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
_LEDGER_PY = _ASSETS / "ask_ledger.py"
NOW = dt.datetime(2026, 10, 9, 12, 0, tzinfo=dt.timezone.utc)


def _load():
    spec = importlib.util.spec_from_file_location("rep_kit_ask_ledger_t", _LEDGER_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


al = _load()


@pytest.fixture
def room(tmp_path: Path):
    path = tmp_path / "room"
    path.mkdir()
    r = al.open_room(path)
    yield r
    r.close()


def _events(room) -> list[dict]:
    return [json.loads(x) for x in (room.path / "asks.jsonl").read_text().splitlines()]


def _raw(room, *events) -> None:
    with open(room.path / "asks.jsonl", "a", encoding="utf-8") as fh:
        for ev in events:
            fh.write((ev if isinstance(ev, str) else json.dumps(ev)) + "\n")


def _close(room, verb: str, rid: str) -> str:
    """A dev-typed close the way hook-prompt writes it: a `close` prompt row, then the event via it."""
    via = al.file_prompt(room, f"{verb} {rid}", source="close", now=NOW)
    al._record(room, {"ev": verb, "id": rid, "by": "hook", "via": via}, now=NOW)
    return via


def _cli(room_path: Path, *argv: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, REP_KIT_HOOK_NOW="2026-10-09T12:00:00Z")
    return subprocess.run([sys.executable, "-I", str(_LEDGER_PY), "--room", str(room_path), *argv],
                          capture_output=True, text=True, env=env)


# --- intake and ids ---------------------------------------------------------

def test_file_prompt_allocates_monotonic_ids(room) -> None:
    assert [al.file_prompt(room, f"ask {n}", source="dev", now=NOW) for n in range(3)] == ["A1", "A2", "A3"]


def test_ids_skip_past_highest_seen_and_ignore_q_ids(room) -> None:
    _raw(room, {"ev": "prompt", "id": "A7", "ts": "2026-10-09T11:00:00Z", "by": "hook",
                "source": "dev", "text": "x", "sha": "0" * 64},
         {"ev": "prompt", "id": "Q40", "ts": "2026-10-09T11:00:00Z", "by": "hook",
          "source": "dev", "text": "y", "sha": "1" * 64})
    assert al.file_prompt(room, "next", source="dev", now=NOW) == "A8"


def test_prompt_event_shape(room) -> None:
    al.file_prompt(room, "please ship #331", source="dev", now=NOW)
    (ev,) = _events(room)
    assert ev == {"ev": "prompt", "id": "A1", "ts": "2026-10-09T12:00:00Z", "by": "hook",
                  "source": "dev", "text": "please ship #331",
                  "sha": hashlib.sha256(b"please ship #331").hexdigest()}


def test_long_text_capped_in_jsonl_full_text_in_side_file(room) -> None:
    text = "é" * 999 + "🚀" * 1500
    al.file_prompt(room, text, source="dev", now=NOW)
    line = (room.path / "asks.jsonl").read_bytes().splitlines()[0]
    assert len(line) <= 4096
    ev = json.loads(line)
    assert len(ev["text"]) <= 1000 and text.startswith(ev["text"])
    assert ev["sha"] == hashlib.sha256(text.encode()).hexdigest()
    assert (room.path / "asks-text" / "A1.txt").read_text(encoding="utf-8") == text


def test_ids_unique_under_two_concurrent_writers(tmp_path: Path) -> None:
    path = tmp_path / "room"
    path.mkdir()
    code = (
        "import importlib.util, sys, datetime as dt\n"
        f"spec = importlib.util.spec_from_file_location('al', {str(_LEDGER_PY)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"r = m.open_room(__import__('pathlib').Path({str(path)!r}))\n"
        "now = dt.datetime.now(dt.timezone.utc)\n"
        "for n in range(40):\n"
        "    m.file_prompt(r, sys.argv[1] + str(n), source='dev', now=now)\n"
    )
    procs = [subprocess.Popen([sys.executable, "-I", "-c", code, tag]) for tag in ("a", "b")]
    assert [p.wait() for p in procs] == [0, 0]
    ids = [json.loads(x)["id"] for x in (path / "asks.jsonl").read_text().splitlines()]
    assert len(ids) == 80 and len(set(ids)) == 80
    assert sorted(int(i[1:]) for i in ids) == list(range(1, 81))


def test_symlinked_ledger_refused(room, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("")
    os.symlink(target, room.path / "asks.jsonl")
    with pytest.raises(al.SymlinkRefused):
        al.file_prompt(room, "x", source="dev", now=NOW)
    with pytest.raises(al.SymlinkRefused):
        al.replay(room)
    assert target.read_text() == ""


def test_symlinked_text_dir_refused(room, tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    os.symlink(tmp_path / "out", room.path / "asks-text")
    with pytest.raises(al.SymlinkRefused):
        al.file_prompt(room, "x", source="dev", now=NOW)
    assert list((tmp_path / "out").iterdir()) == []


# --- replay -----------------------------------------------------------------

def test_replay_states(room) -> None:
    for n in range(5):
        al.file_prompt(room, f"ask {n}", source="dev", now=NOW)
    al.file_prompt(room, "⏰ wake", source="watch", now=NOW)
    al.deliver(room, "A2", "answered", now=NOW)
    al.deliver(room, "A3", "merged #331", now=NOW)
    for verb, rid in (("ack", "A3"), ("drop", "A4"), ("drop", "A5"), ("reopen", "A5")):
        _close(room, verb, rid)
    led = al.replay(room)
    assert {i: r.state for i, r in led.rows.items() if r.source != "close"} == {
        "A1": "open", "A2": "unread", "A3": "acked", "A4": "dropped", "A5": "open", "A6": "noise"}
    assert {r.state for r in led.rows.values() if r.source == "close"} == {"noise"}
    assert led.rows["A3"].note == "merged #331"
    assert (led.bad, led.bad_close) == (0, 0)


def test_ack_on_open_row_does_not_close(room) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    _close(room, "ack", "A1")
    assert al.replay(room).rows["A1"].state == "open"


def test_bad_lines_skipped_and_counted(room) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    _raw(room, "{not json", "[1, 2]", {"ev": "teleport", "id": "A1", "by": "hook"}, {"id": "A1"})
    al.file_prompt(room, "ask 2", source="dev", now=NOW)
    led = al.replay(room)
    assert led.bad == 4
    assert list(led.rows) == ["A1", "A2"]


def test_model_authored_close_ignored_and_counted(room) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    al.deliver(room, "A1", "done", now=NOW)
    for by in ("model", "model-quoting-dev", "hook-reconcile"):
        _raw(room, {"ev": "ack", "id": "A1", "ts": "2026-10-09T12:00:00Z", "by": by})
    _raw(room, {"ev": "drop", "id": "A1", "ts": "2026-10-09T12:00:00Z"})
    led = al.replay(room)
    assert led.rows["A1"].state == "unread"
    assert led.bad_close == 4


def test_deliver_refuses_unknown_closed_and_noise(room) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    al.file_prompt(room, "⏰ wake", source="watch", now=NOW)
    _close(room, "drop", "A1")
    for rid in ("A1", "A2", "A9"):
        with pytest.raises(al.LedgerError):
            al.deliver(room, rid, "x", now=NOW)


# --- the line ---------------------------------------------------------------

def _seed(room, n_open: int, unread_texts: list[str]) -> None:
    for text in unread_texts:
        rid = al.file_prompt(room, text, source="dev", now=NOW)
        al.deliver(room, rid, "done", now=NOW)
    for n in range(n_open):
        al.file_prompt(room, f"open {n}", source="dev", now=NOW)


def test_line_empty_when_nothing_open(room) -> None:
    assert al.line(al.replay(room)) == ""
    al.file_prompt(room, "⏰ wake", source="watch", now=NOW)
    assert al.line(al.replay(room)) == ""


def test_line_exact_with_notes_and_gists(room) -> None:
    _seed(room, 3, ["what is the CI state of #331?", "ship it"])
    assert al.line(al.replay(room)) == (
        '📬 2 unread: A1 "done" · A2 "done" · '
        '3 open: A3 "open 0" · A4 "open 1" +1 — ack <id> | ack all | ack last')


def test_line_only_open(room) -> None:
    _seed(room, 1, [])
    assert al.line(al.replay(room)) == '📬 1 open: A1 "open 0" — ack <id> | ack all | ack last'


def test_line_open_gist_cut_to_twenty_five_and_flattened(room) -> None:
    al.file_prompt(room, 'a "quoted"\n  multi line ask that runs well past the cap', source="dev", now=NOW)
    gist = al.replay(room).rows["A1"].gist
    assert len(gist) == 40 and gist.endswith("…") and '"' not in gist and "\n" not in gist  # list/SessionStart keep 40
    assert al.line(al.replay(room)) == '📬 1 open: A1 "a \'quoted\' multi line as…" — ack <id> | ack all | ack last'


def test_line_unread_shows_the_note_not_the_dev_words(room) -> None:
    rid = al.file_prompt(room, "ok go with the recomendations", source="dev", now=NOW)
    al.deliver(room, rid, "applied all 4; PR #333 open, CI green", now=NOW)
    assert al.line(al.replay(room)) == (
        '📬 1 unread: A1 "applied all 4; PR #333 open, CI green" — ack <id> | ack all | ack last')


def test_line_unread_note_cut_to_forty_five_and_flattened(room) -> None:
    rid = al.file_prompt(room, "ask", source="dev", now=NOW)
    al.deliver(room, rid, 'merged "#331"\n after the\u200b review; next: the live day, then the T6 report', now=NOW)
    shown = re.findall(r'"([^"]*)"', al.line(al.replay(room)))
    assert shown == ["merged '#331' after the review; next: the li…"]
    assert len(shown[0]) <= 45


def test_line_unread_falls_back_to_gist_without_a_note(room) -> None:
    rid = al.file_prompt(room, "why i had to run it?", source="dev", now=NOW)
    al.deliver(room, rid, "", now=NOW)
    assert al.line(al.replay(room)) == '📬 1 unread: A1 "why i had to run it?" — ack <id> | ack all | ack last'


def test_line_reopened_row_shows_the_dev_words_not_its_old_note(room) -> None:
    rid = al.file_prompt(room, "ship the fix", source="dev", now=NOW)
    al.deliver(room, rid, "shipped in #400", now=NOW)
    _close(room, "ack", rid)
    _close(room, "reopen", rid)
    assert al.replay(room).rows[rid].state == "open"
    assert al.line(al.replay(room)).startswith('📬 1 open: A1 "ship the fix" — ack')


def test_line_caps_three_unread_and_two_oldest_open(room) -> None:
    _seed(room, 7, [f"u{n}" for n in range(6)])
    assert al.line(al.replay(room)) == (
        '📬 6 unread: A1 "done" · A2 "done" · A3 "done" +3 · '
        '7 open: A7 "open 0" · A8 "open 1" +5 '
        "— ack <id> | ack all | ack last")


def test_line_ceiling_shrinks_text_before_dropping_rows(room) -> None:
    for n in range(4):
        rid = al.file_prompt(room, f"unread ask number {n} with a long tail of words", source="dev", now=NOW)
        al.deliver(room, rid, f"bottom line {n}: a delivered note that is much longer than forty-five chars", now=NOW)
    for n in range(5):
        al.file_prompt(room, f"open ask number {n} with a long tail of words", source="dev", now=NOW)
    text = al.line(al.replay(room))
    assert len(text) <= al.LINE_CEIL
    assert text.startswith("📬 4 unread: A1 ") and " +1 · 5 open: A5 " in text and " +3 — ack" in text
    assert re.findall(r"\bA\d+\b", text) == ["A1", "A2", "A3", "A5", "A6"]  # every capped row kept
    assert all(len(g) < 45 for g in re.findall(r'"([^"]*)"', text))           # by shrinking the text


def test_line_ceiling_drops_rows_last_but_never_counts_or_warnings(room, monkeypatch) -> None:
    for n in range(3):
        rid = al.file_prompt(room, f"ask {n}", source="dev", now=NOW, intake_error="ValueError")
        al.deliver(room, rid, f"bottom line {n} that is long enough to matter here", now=NOW)
    for n in range(4):
        al.file_prompt(room, f"open ask number {n} with a long tail", source="dev", now=NOW)
    _raw(room, "garbage")
    monkeypatch.setattr(al, "LINE_CEIL", 90)
    text = al.line(al.replay(room))
    assert text.startswith("📬 3 unread")
    assert "4 open" in text and "— ack <id> | ack all | ack last" in text
    assert text.endswith(" ⚠ ledger: 1 bad lines ⚠ ledger intake failed")
    assert len(re.findall(r"\bA\d+\b", text)) < 5


def test_line_bad_lines_suffix(room) -> None:
    _seed(room, 1, [])
    _raw(room, "garbage", {"ev": "ack", "id": "A1", "by": "model"})
    assert al.line(al.replay(room)) == (
        '📬 1 open: A1 "open 0" — ack <id> | ack all | ack last ⚠ ledger: 2 bad lines')


def test_line_warning_shown_even_when_nothing_open(room) -> None:
    _raw(room, "garbage")
    assert al.line(al.replay(room)) == "📬 ⚠ ledger: 1 bad lines"


def test_line_intake_failed_suffix_until_closed(room) -> None:
    al.file_prompt(room, "x", source="dev", now=NOW, intake_error="ValueError")
    assert al.line(al.replay(room)).endswith(" ⚠ ledger intake failed")
    _close(room, "drop", "A1")
    assert al.line(al.replay(room)) == ""


# --- CLI ----------------------------------------------------------------------

def test_cli_deliver_list_line(room) -> None:
    al.file_prompt(room, "what broke?", source="dev", now=NOW)
    al.file_prompt(room, "second", source="dev", now=NOW)
    proc = _cli(room.path, "deliver", "A1", "--note", "flaky test, rerun green", "--file", "answers/A1.md")
    assert (proc.returncode, proc.stderr) == (0, "")
    ev = _events(room)[-1]
    assert ev == {"ev": "deliver", "id": "A1", "ts": "2026-10-09T12:00:00Z", "by": "model",
                  "note": "flaky test, rerun green", "file": "answers/A1.md"}
    assert _cli(room.path, "line").stdout == (
        '📬 1 unread: A1 "flaky test, rerun green" · 1 open: A2 "second" — ack <id> | ack all | ack last\n')
    assert _cli(room.path, "list", "--unread").stdout == "A1 · unread · what broke? · flaky test, rerun green\n"
    assert _cli(room.path, "list").stdout == (
        "A1 · unread · what broke? · flaky test, rerun green\nA2 · open · second\n")


def test_cli_list_all_includes_closed_and_noise(room) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    al.file_prompt(room, "⏰ wake", source="watch", now=NOW)
    _close(room, "drop", "A1")
    assert _cli(room.path, "list", "--all").stdout == (
        "A1 · dropped · ask\nA2 · noise · ⏰ wake\nA3 · noise · drop A1\n")


@pytest.mark.parametrize("argv", [
    ["deliver", "A9", "--note", "x"],
    ["deliver", "A1", "--note", "x" * 121],
    ["deliver", "A1", "--note", "x", "--file", "../etc/passwd"],
])
def test_cli_deliver_refusals(room, argv) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    proc = _cli(room.path, *argv)
    assert proc.returncode == 2 and proc.stderr
    assert len(_events(room)) == 1


@pytest.mark.parametrize("verb", ["ack", "drop", "reopen", "close", "label", "merge"])
def test_cli_has_no_closing_verb(room, verb) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    proc = _cli(room.path, verb, "A1")
    assert proc.returncode == 2
    assert len(_events(room)) == 1


# --- review round 1 (F5-F8 and hardening) -------------------------------------

def test_record_is_private(room) -> None:
    assert not hasattr(al, "record")


@pytest.mark.parametrize("via", [None, "A1", "A9", "close-for-other-id"])
def test_hook_close_needs_a_matching_close_prompt(room, via) -> None:
    al.file_prompt(room, "ask", source="dev", now=NOW)
    al.deliver(room, "A1", "done", now=NOW)
    al.file_prompt(room, "ack A7", source="close", now=NOW)  # A2: parses to A7, not A1
    ev = {"ev": "ack", "id": "A1", "ts": "2026-10-09T12:00:00Z", "by": "hook"}
    if via is not None:
        ev["via"] = "A2" if via == "close-for-other-id" else via
    _raw(room, ev)
    led = al.replay(room)
    assert led.rows["A1"].state == "unread" and led.bad_close == 1


def test_ack_all_close_prompt_covers_every_unread_id(room) -> None:
    for n in range(2):
        al.file_prompt(room, f"q{n}", source="dev", now=NOW)
        al.deliver(room, f"A{n + 1}", "done", now=NOW)
    via = al.file_prompt(room, "ack all", source="close", now=NOW)
    for rid in ("A1", "A2"):
        al._record(room, {"ev": "ack", "id": rid, "by": "hook", "via": via}, now=NOW)
    assert [al.replay(room).rows[i].state for i in ("A1", "A2")] == ["acked", "acked"]


def test_glued_tail_line_does_not_swallow_next_event(room) -> None:
    al.file_prompt(room, "ask one", source="dev", now=NOW)
    with open(room.path / "asks.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"ev": "prompt", "id": "A2", "sour')
    assert al.file_prompt(room, "ask two", source="dev", now=NOW) == "A2"
    led = al.replay(room)
    assert led.rows["A2"].text == "ask two" and led.bad == 1


def test_held_lock_times_out_with_ledger_error(room, monkeypatch) -> None:
    import fcntl
    import time
    monkeypatch.setattr(al, "LOCK_WAIT", 0.3)
    fd = os.open(room.path / "asks.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        t0 = time.monotonic()
        with pytest.raises(al.LedgerError, match="lock"):
            al.file_prompt(room, "x", source="dev", now=NOW)
        assert time.monotonic() - t0 < 2
    finally:
        os.close(fd)


def test_hardlinked_ledger_refused(room, tmp_path: Path) -> None:
    other = tmp_path / "other.jsonl"
    other.write_text("")
    os.link(other, room.path / "asks.jsonl")
    with pytest.raises(al.LedgerError, match="link"):
        al.file_prompt(room, "x", source="dev", now=NOW)
    assert other.read_text() == ""


def test_side_file_never_overwrites_an_existing_file(room, tmp_path: Path) -> None:
    outside = tmp_path / "precious.txt"
    outside.write_text("keep me")
    (room.path / "asks-text").mkdir()
    os.link(outside, room.path / "asks-text" / "A1.txt")
    with pytest.raises(OSError):
        al.file_prompt(room, "x", source="dev", now=NOW)
    assert outside.read_text() == "keep me"


def test_read_cap_raises_instead_of_truncating(room, monkeypatch) -> None:
    al.file_prompt(room, "x" * 200, source="dev", now=NOW)
    monkeypatch.setattr(al, "_READ_CAP", 64)
    with pytest.raises(al.LedgerError, match="cap"):
        al.replay(room)


def test_gist_strips_control_and_format_chars(room) -> None:
    al.file_prompt(room, "a\u200bb\x07c\u202ed", source="dev", now=NOW)
    assert al.replay(room).rows["A1"].gist == "abcd"


def test_ids_and_files_fully_matched(room) -> None:
    _raw(room, {"ev": "prompt", "id": "A1\n", "ts": "2026-10-09T12:00:00Z", "by": "hook",
                "source": "dev", "text": "x", "sha": "0" * 64})
    assert al.replay(room).bad == 1
    al.file_prompt(room, "ask", source="dev", now=NOW)
    with pytest.raises(al.LedgerError):
        al.deliver(room, "A1", "x", now=NOW, file="answers/a.md\n")


def test_realistic_session_line_stays_under_the_ceiling(room) -> None:
    asks = ["a1. ok do it\na2. done\na3. done a4. ok", "ok go with the recomendations",
            "why i had to run it? you could have run it no?",
            "lets advacne all that on me! /e2e standards! for reviews you dont need permission from me",
            "pat approved - what are all those A's ?! what you need me to do ?", "lets ask him in dm",
            "switch on the ledger - but make sure its not insanely verbose", "ok"]
    for text in asks:
        al.file_prompt(room, text, source="dev", now=NOW)
    al.deliver(room, "A2", "applied all 4 recommendations; PR #333 open, CI green, waiting on your merge", now=NOW)
    al.deliver(room, "A5", "the A's are ledger ids for your asks; you only need to approve #331's merge", now=NOW)
    text = al.line(al.replay(room))
    assert len(text) <= al.LINE_CEIL
    assert text.startswith('📬 2 unread: A2 "applied all 4') and ' A5 "the A\'s are ledger ids' in text
    assert "6 open: A1 " in text and " A3 " in text and " +4 — ack" in text
    assert "advacne" not in text and "pat approved" not in text  # his words are not replayed

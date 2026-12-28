#!/usr/bin/env python3
"""rep-kit ask ledger: every dev ask to the manager is a row until the dev acks it.

`<room>/asks.jsonl` is an append-only event log; state is replayed from it and
never edited in place. Events (one JSON object per line, at most 4 KiB):

  prompt   {id, text (capped at 1000 chars), sha (sha256 of the full text), source}
  deliver  {id, note (<= 120 chars), file?}   -- the model's answer / outcome
  ack | drop | reopen {id}                     -- dev text only (by: hook)

Every event carries `ts` (UTC) and `by`. Full prompt text is kept in
`<room>/asks-text/<id>.txt`. Ids are `A<n>`, allocated under flock on
`<room>/asks.lock`. States: open -> unread (deliver) -> acked (ack);
open|unread -> dropped (drop); acked|dropped -> open (reopen). Rows from a
non-dev source (`⏰` watch firings, peer doorbells, system notices) are `noise`.

Only the UserPromptSubmit hook, from the dev's own words, writes closing events:
`by: hook` with `via` naming the `source: close` prompt row whose text parses to
that verb and id. A closing event without that is ignored on replay and counted.
Malformed lines are skipped and counted. Both counts show on the line, which
is the bottom line for the dev: up to 3 unread rows with their delivered note,
the 2 oldest open rows with a short gist, then +N, within ~170 chars (spec §10).

These files hold the dev's raw prompts at rest: keep the team room git-excluded.
The guarantee is that the model cannot close rows by honest means (no verb, and
replay ignores closes it could forge without the dev's text); it is not
tamper-proof against a process that writes the room files directly.

Model-facing CLI (no closing verb exists):

  python3 ask_ledger.py --room <room> deliver <id> --note "<= 120 chars" [--file answers/<id>.md]
  python3 ask_ledger.py --room <room> list [--open|--unread|--all]
  python3 ask_ledger.py --room <room> line

Hooks (registered by hand in .claude/settings.local.json; see manager_hook.py):

  UserPromptSubmit: python3 ask_ledger.py hook-prompt --agent-id <agent_id> --room <room>
  Stop:             python3 ask_ledger.py hook-stop   --agent-id <agent_id> --room <room>

hook-prompt files every dev prompt as a row and applies a leading
`ack|drop|reopen <ids|all|last>` clause; hook-stop files any transcript message
that bypassed it, then blocks once if the reply lacks the line.

The guarantee is conditional: no ask is dropped while the hooks are
registered, firing, and the ledger is writable.

Stdlib only; reuses manager_hook.Room (O_NOFOLLOW, regular-file checks).
Set REP_KIT_HOOK_NOW (ISO 8601) to pin "now" in tests.
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path


def _load_sibling(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mh = _load_sibling("rep_kit_manager_hook", "manager_hook.py")
Room, SymlinkRefused, BadFile = mh.Room, mh.SymlinkRefused, mh.BadFile

LEDGER, LOCK, TEXT_DIR = "asks.jsonl", "asks.lock", "asks-text"
EVENT_CAP, TEXT_CAP, NOTE_CAP, GIST_CAP = 4096, 1000, 120, 40
CLOSING = ("ack", "drop", "reopen")
KINDS = ("prompt", "deliver") + CLOSING
TAIL = "— ack <id> | ack all | ack last"
# The 📬 line (v1.1 compact, spec §10): unread rows show the delivered note (else the gist),
# open rows only the oldest few. Over LINE_CEIL, text shrinks first, then rows go; counts,
# the tail and ⚠ warnings always stay.
UNREAD_SHOWN, OPEN_SHOWN, LINE_CEIL = 3, 2, 170
# (unread note width, open gist width): the dev's own words shrink first, then the notes, then ids only.
_WIDTHS = tuple((45, w) for w in (25, 18, 12, 10)) + tuple((w, 10) for w in range(44, 15, -1)) + ((16, 0), (10, 0))
_ROWS = ((3, 2), (3, 1), (3, 0), (2, 0), (1, 0), (0, 0))
LOCK_WAIT = 3.0                   # seconds to wait for asks.lock before failing visibly
_ID = re.compile(r"[AQ]\d+(?:\.\d+)?")          # always .fullmatch
_FILE = re.compile(r"answers/[A-Za-z0-9._-]+\.md")  # always .fullmatch
_READ_CAP = 64 * 1024 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
# The dev's closing grammar, on a LEADING clause only: the target must be followed by
# end of text, a newline, or one of , . ; : !  ("ack all the comments" is an ask).
_IDS = r"[AQ]\d+(?:\.\d+)?(?:(?:[ \t]*,[ \t]*|[ \t]+)[AQ]\d+(?:\.\d+)?)*"
_CLOSE = re.compile(rf"^\s*(ack|drop|reopen)[ \t]+(all|last|{_IDS})[ \t]*(?:\Z|\n|[,.;:!])\s*", re.I)
_RANGE = re.compile(r"^\s*(ack|drop|reopen)[ \t]+[AQ]\d+[ \t]*[-–—][ \t]*[AQ]?\d+", re.I)


def parse_close(text: str):
    """(verb, target, rest) when `text` leads with a closing clause, else None."""
    match = _CLOSE.match(text)
    if match is None:
        return None
    return match.group(1).lower(), match.group(2), text[match.end():].strip()


def target_ids(target: str) -> list:
    """Ids named in a closing target, normalised (a01 -> A1), in order, without repeats."""
    found = re.findall(r"([AQ])0*(\d+)((?:\.\d+)?)", target, re.I)
    return list(dict.fromkeys(f"{k.upper()}{n}{sub}" for k, n, sub in found))


class LedgerError(Exception):
    """A verb was refused (unknown or closed id, bad argument)."""


class Row:
    def __init__(self, id: str, state: str, source: str, text: str, ts: str, intake_error: str = ""):
        self.id, self.state, self.source, self.text, self.ts = id, state, source, text, ts
        self.note, self.file, self.intake_error = "", "", intake_error
        self.before, self.undone, self.prompt_id, self.sha = "", False, "", ""
        self.transcript = ""

    @property
    def gist(self) -> str:
        return self.gist_at(GIST_CAP)

    def gist_at(self, cap: int) -> str:
        flat = _flat(self.text)
        return flat if len(flat) <= cap else flat[:cap - 1] + "…"

    def bottom_line(self) -> str:
        """What the line shows for this row: the delivered note, else the dev's own words."""
        return _flat(self.note) or _flat(self.text)


def _flat(text: str) -> str:
    return "".join(ch for ch in " ".join(text.split())
                   if unicodedata.category(ch) not in ("Cc", "Cf")).replace('"', "'")


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


class Ledger:
    def __init__(self):
        self.rows: dict = {}
        self.bad = self.bad_close = 0
        self.delivered: list = []  # ids in deliver order (for `ack last`)
        self.events: list = []     # valid-shape events in file order

    def ids(self, *states: str) -> list:
        return [r.id for r in self.rows.values() if r.state in states]


def open_room(path: Path):
    return Room(Path(path))


def utc_now() -> dt.datetime:
    return mh._utc_now()


def _ts(now: dt.datetime) -> str:
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _encode(ev: dict) -> str:
    """One JSON line of at most EVENT_CAP bytes (newline included), trimming text/note if needed."""
    if len(ev.get("text", "")) > TEXT_CAP:
        ev["text"] = ev["text"][:TEXT_CAP]
    if len(ev.get("note", "")) > NOTE_CAP:
        ev["note"] = ev["note"][:NOTE_CAP]
    out = json.dumps(ev, ensure_ascii=False)
    while len(out.encode("utf-8")) + 1 > EVENT_CAP and ev.get("text"):
        ev["text"] = ev["text"][:max(0, len(ev["text"]) - 50)]
        out = json.dumps(ev, ensure_ascii=False)
    if len(out.encode("utf-8")) + 1 > EVENT_CAP:
        raise LedgerError("event too large")
    return out + "\n"


class _Locked:
    """flock(<room>/asks.lock) for the duration of a read-modify-append."""

    def __init__(self, room):
        self.room, self.fd = room, None

    def __enter__(self):
        if self.room.fd is None:
            raise LedgerError(f"room {self.room.path} does not exist")
        self.room.refuse_links(LEDGER, LOCK, TEXT_DIR)
        self.fd = self.room.open(LOCK, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    raise LedgerError(f"ledger lock busy for {LOCK_WAIT:g} s") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def _open_checked(room, name: str, flags: int) -> int:
    """Room.open (O_NOFOLLOW, regular file) that also refuses a hard-linked file."""
    fd = room.open(name, flags)
    links = os.fstat(fd).st_nlink
    if links > 1:
        os.close(fd)
        raise LedgerError(f"{name} has {links} hard links; refused")
    return fd


def _write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data):]


def _append(room, ev: dict) -> None:
    data = _encode(ev).encode("utf-8")
    fd = _open_checked(room, LEDGER, os.O_RDWR | os.O_CREAT | os.O_APPEND)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data  # a torn last line must not swallow this event
        _write_all(fd, data)
    finally:
        os.close(fd)


def _write_text(room, rid: str, text: str) -> None:
    """Full text to asks-text/<id>.txt: dir and file opened via dir_fd, O_NOFOLLOW, file O_EXCL."""
    try:
        os.mkdir(TEXT_DIR, 0o700, dir_fd=room.fd)
    except FileExistsError:
        pass
    try:
        dfd = os.open(TEXT_DIR, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=room.fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise SymlinkRefused(TEXT_DIR) from exc
        raise
    try:
        fd = os.open(f"{rid}.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
    finally:
        os.close(dfd)


def _move_stale_side_file(room, rid: str) -> None:
    """Rename asks-text/<id>.txt to <id>.stale[-N].txt (never delete), so it is not read as the
    new row's text."""
    dfd = os.open(TEXT_DIR, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=room.fd)
    try:
        for n in range(1, 100):
            name = f"{rid}.stale.txt" if n == 1 else f"{rid}.stale-{n}.txt"
            try:
                os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                os.rename(f"{rid}.txt", name, src_dir_fd=dfd, dst_dir_fd=dfd)
                return
    finally:
        os.close(dfd)


def _next_id(led: Ledger) -> str:
    nums = [int(i[1:]) for i in led.rows if re.fullmatch(r"A\d+", i)]
    return f"A{max(nums, default=0) + 1}"


def _file_unlocked(room, text: str, *, source: str, now: dt.datetime, by: str,
                   intake_error: str = "", side_file: bool = True, prompt_id: str = "",
                   session: str = "", transcript: str = "", rest_sha: str = "") -> str:
    rid = _next_id(replay(room))
    ev = {"ev": "prompt", "id": rid, "ts": _ts(now), "by": by, "source": source,
          "text": text, "sha": hashlib.sha256(text.encode("utf-8")).hexdigest()}
    if prompt_id and mh._SESSION_ID.fullmatch(prompt_id):
        ev["prompt_id"] = prompt_id
    if session and mh._SESSION_ID.fullmatch(session):
        ev["session"] = session
    if transcript and len(transcript) <= 1024:
        ev["transcript"] = transcript
    if rest_sha and re.fullmatch(r"[0-9a-f]{64}", rest_sha):
        ev["rest_sha"] = rest_sha  # a close prompt's rest, hashed in full (text is capped)
    if intake_error:
        ev["intake_error"] = intake_error
    if side_file:
        _write_text(room, rid, text)
    _append(room, ev)
    return rid


def file_prompt(room, text: str, *, source: str, now: dt.datetime, by: str = "hook",
                intake_error: str = "", side_file: bool = True, prompt_id: str = "",
                session: str = "", transcript: str = "", rest_sha: str = "") -> str:
    """Append a `prompt` event for `text` (full text to asks-text/<id>.txt); return its id.

    prompt_id / session / transcript are the hook input's, kept for reconcile."""
    with _Locked(room):
        return _file_unlocked(room, text, source=source, now=now, by=by, intake_error=intake_error,
                              side_file=side_file, prompt_id=prompt_id, session=session,
                              transcript=transcript, rest_sha=rest_sha)


def _record(room, ev: dict, *, now: dt.datetime) -> None:
    """Append one event as given, with `ts` added. The caller owns its authorship (`by`)."""
    with _Locked(room):
        _append(room, {"ev": ev["ev"], "id": ev["id"], "ts": _ts(now),
                       **{k: v for k, v in ev.items() if k not in ("ev", "id", "ts")}})


def deliver(room, rid: str, note: str, *, now: dt.datetime, file: str = "") -> None:
    if len(note) > NOTE_CAP:
        raise LedgerError(f"--note is {len(note)} chars; the cap is {NOTE_CAP}")
    if file and not _FILE.fullmatch(file):
        raise LedgerError("--file must look like answers/<name>.md")
    with _Locked(room):
        row = replay(room).rows.get(rid)
        if row is None or row.state not in ("open", "unread"):
            raise LedgerError(f"{rid}: {'unknown id' if row is None else row.state}; nothing delivered")
        ev = {"ev": "deliver", "id": rid, "ts": _ts(now), "by": "model", "note": note}
        if file:
            ev["file"] = file
        _append(room, ev)


def replay(room) -> Ledger:
    led = Ledger()
    if room.fd is None:
        return led
    room.refuse_links(LEDGER)
    try:
        raw = room.read(LEDGER, _READ_CAP + 1)
    except FileNotFoundError:
        return led
    if len(raw) > _READ_CAP:
        raise LedgerError(f"{LEDGER} exceeds the {_READ_CAP}-byte read cap; archive it")
    for text in raw.decode("utf-8", errors="replace").splitlines():
        if not text.strip():
            continue
        try:
            ev = json.loads(text)
        except ValueError:
            led.bad += 1
            continue
        if not (isinstance(ev, dict) and ev.get("ev") in KINDS and isinstance(ev.get("id"), str)
                and _ID.fullmatch(ev["id"])):
            led.bad += 1
            continue
        _apply(led, ev)
    return led


def _apply(led: Ledger, ev: dict) -> None:
    kind, rid = ev["ev"], ev["id"]
    row = led.rows.get(rid)
    if kind == "prompt":
        if row is not None or not isinstance(ev.get("text"), str):
            led.bad += 1
            return
        source = str(ev.get("source", "dev"))
        row = led.rows[rid] = Row(rid, "open" if source == "dev" else "noise", source, ev["text"],
                                  str(ev.get("ts", "")), intake_error=str(ev.get("intake_error", "")))
        row.prompt_id, row.sha = str(ev.get("prompt_id", "")), str(ev.get("sha", ""))
        row.transcript = str(ev.get("transcript", ""))
        led.events.append(ev)
        return
    if kind in CLOSING and not _close_authorised(led, ev):
        led.bad_close += 1
        return
    led.events.append(ev)
    if row is None:
        return
    if kind == "deliver" and row.state in ("open", "unread"):
        row.state, row.note, row.file = "unread", str(ev.get("note", "")), str(ev.get("file", ""))
        if rid in led.delivered:
            led.delivered.remove(rid)
        led.delivered.append(rid)
    elif kind == "ack" and row.state == "unread":
        row.before, row.state, row.undone = row.state, "acked", False
    elif kind == "drop" and row.state in ("open", "unread"):
        row.before, row.state, row.undone = row.state, "dropped", False
    elif kind == "reopen" and row.state in ("acked", "dropped"):
        if ev.get("via") == "reconcile":  # a close the dev never typed: back to where it was
            row.state, row.undone = row.before or "open", True
        else:
            row.state = "open"


def _close_authorised(led: Ledger, ev: dict) -> bool:
    """A closing event counts only when the hook wrote it from a dev `close` prompt naming that id."""
    if ev.get("by") != "hook":
        return False
    via = ev.get("via")
    if ev["ev"] == "reopen" and via == "reconcile":
        return True
    src = led.rows.get(via) if isinstance(via, str) else None
    parsed = parse_close(src.text) if src is not None and src.source == "close" else None
    if parsed is None or parsed[0] != ev["ev"]:
        return False
    if parsed[1].lower() in ("all", "last"):
        return ev["ev"] == "ack"
    return ev["id"] in target_ids(parsed[1])


def warnings(led: Ledger) -> list:
    out = []
    if led.bad + led.bad_close:
        out.append(f"⚠ ledger: {led.bad + led.bad_close} bad lines")
    if any(r.intake_error and r.state in ("open", "unread") for r in led.rows.values()):
        out.append("⚠ ledger intake failed")
    undone = sum(1 for r in led.rows.values() if r.undone and r.state in ("open", "unread"))
    if undone:
        out.append(f"⚠ ledger: {undone} closes undone (not typed by the dev)")
    return out


def _group(led: Ledger, state: str, ids: list, shown: int, width: int) -> str:
    def text(row: Row) -> str:  # a reopened row's old note is not its bottom line any more
        return row.bottom_line() if state == "unread" else _flat(row.text)
    items = [f'{i} "{_cut(text(led.rows[i]), width)}"' if width else i for i in ids[:shown]]
    rest = len(ids) - len(items)
    return f"{len(ids)} {state}" + (": " + " · ".join(items) if items else "") + (f" +{rest}" if rest and items else "")


def _line(led: Ledger, unread_n: int, open_n: int, unread_w: int, open_w: int) -> str:
    groups = []
    for state, shown, width in (("unread", unread_n, unread_w), ("open", open_n, open_w)):
        ids = led.ids(state)  # file order, so the open ones shown are the oldest
        if ids:
            groups.append(_group(led, state, ids, shown, width))
    warn = " ".join(warnings(led))
    if not groups:
        return f"📬 {warn}" if warn else ""
    return "📬 " + " · ".join(groups) + f" {TAIL}" + (f" {warn}" if warn else "")


def line(led: Ledger) -> str:
    """The deterministic 📬 line: what the dev must look at; empty when nothing is open or unread.

    Up to UNREAD_SHOWN unread rows with their delivered note and the OPEN_SHOWN oldest open
    rows with a short gist, then +N. Text shrinks before rows drop; counts and ⚠ always stay.
    """
    text = ""
    for unread_n, open_n in _ROWS:
        widths = _WIDTHS if (unread_n, open_n) == _ROWS[0] else _WIDTHS[-1:]
        for unread_w, open_w in widths:
            text = _line(led, min(unread_n, UNREAD_SHOWN), min(open_n, OPEN_SHOWN), unread_w, open_w)
            if len(text) <= LINE_CEIL:
                return text
    return text


def list_rows(led: Ledger, which: str = "open") -> list:
    states = {"open": ("open", "unread"), "unread": ("unread",), "all": None}[which]
    return [" · ".join([r.id, r.state, r.gist] + ([r.note] if r.note else []))
            for r in led.rows.values() if states is None or r.state in states]


# --- hooks (UserPromptSubmit: hook-prompt, Stop: hook-stop) ----------------------
#
#   python3 ask_ledger.py hook-prompt --agent-id <agent_id> --room <team-room-path>
#   python3 ask_ledger.py hook-stop   --agent-id <agent_id> --room <team-room-path>
#
# Both are silent (no output, exit 0) for any session but the manager and for
# subagent input (`agent_id` present). hook-prompt matches on session_title ==
# --agent-id (re-recording this id in <room>/manager.session when it differs, e.g.
# after /clear: logged `replaced:<old>`) or on manager.session; hook-stop matches on
# manager.session only (Stop input has no session_title). Every firing appends one
# <room>/hook.log line (`ask:prompt` / `ask:stop` + result; stderr if hook.log is
# unsafe). Neither ever fails the session; a title-matched prompt that cannot be
# filed (no room, lock busy, any error) says so to the model and the dev.

_SOURCES = (
    ("⏰", "watch"),
    ("Another Claude session sent a message", "peer"),
    ("<cross-session-message", "peer"),
    ("<agent-message", "peer"),  # subagent hand-backs reach UserPromptSubmit (live probe 10-10)
    ("[SYSTEM NOTIFICATION", "system"),
    ("<task-notification", "system"),
)
# Transcript-only wrappers (slash-command echoes, shell escapes, compaction
# summaries, interrupts, hook feedback): never dev asks the hook missed.
_TRANSCRIPT_SKIP = ("<command-", "<local-command", "<bash-", "<system-reminder",
                    "This session is being continued", "[Request interrupted", "Stop hook feedback")
RECONCILE = "asks.reconcile"
_DONE = {"ack": "acked", "drop": "dropped", "reopen": "open"}
_FROM = {"ack": ("unread",), "drop": ("open", "unread"), "reopen": ("acked", "dropped")}


def classify(text: str) -> str:
    head = text.lstrip()
    for prefix, source in _SOURCES:
        if head.startswith(prefix):
            return source
    return "dev"


def _identity(room, data: dict, agent_id: str, session_id: str, allow_title: bool) -> tuple:
    """(method or None, log note). A title match (re)records this session id in manager.session."""
    if "agent_id" in data:
        return None, ""
    try:
        recorded, _bad = mh.read_recorded(room)
    except Exception:  # e.g. a symlinked manager.session: never costs the ask its row
        recorded = ""
    if allow_title and data.get("session_title") == agent_id:
        note = ""
        if recorded != session_id and mh._SESSION_ID.fullmatch(session_id):
            try:
                room.write("manager.session", session_id + "\n", append=False)
            except Exception:
                note = " error:session-write"
            else:
                note = f" replaced:{recorded}" if recorded else ""
        return "title", note
    if recorded and recorded == session_id:
        return "session-file", ""
    return None, ""


def _close(room, verb: str, target: str, via: str, now: dt.datetime) -> tuple[list, list]:
    """Apply the dev's leading ack/drop/reopen clause; return (context lines, closed ids)."""
    msgs, done = [], []
    with _Locked(room):
        led = replay(room)
        if target.lower() in ("all", "last"):
            if verb != "ack":
                return [f"📬 no change: {verb} needs ids by name"], []
            unread = [i for i in reversed(led.delivered) if led.rows[i].state == "unread"]
            ids = led.ids("unread") if target.lower() == "all" else unread[:1]
            if not ids:
                return ["📬 no change: nothing unread"], []
        else:
            ids = target_ids(target)
        for rid in ids:
            row = led.rows.get(rid)
            if row is None or row.state == "noise":
                msgs.append(f"📬 no change: {rid} (unknown id)")
            elif row.state in _FROM[verb]:
                _append(room, {"ev": verb, "id": rid, "ts": _ts(now), "by": "hook", "via": via})
                word = "reopened" if verb == "reopen" else "closed"
                msgs.append(f'📬 {word} {rid} "{row.gist}" ({_DONE[verb]})')
                done.append(rid)
            elif verb == "ack" and row.state == "open":
                msgs.append(f"📬 no change: {rid} is open (not delivered); drop {rid} to close it")
            else:
                msgs.append(f"📬 no change: {rid} ({row.state})")
    return msgs, done


def _intake(room, text: str, now: dt.datetime, tags: dict | None = None) -> tuple[str, list]:
    tags = tags or {}
    source = classify(text)
    if source == "dev" and _RANGE.match(text):
        file_prompt(room, text, source="close", now=now, **tags)
        return "no-change:range", ["📬 no change: ranges not supported"]
    match = _CLOSE.match(text) if source == "dev" else None
    if match is None:
        rid = file_prompt(room, text, source=source, now=now, **tags)
        if source == "dev":
            return f"filed:{rid}", [f"📬 filed {rid} (open)"]
        return f"noise:{rid}", [f"📬 recorded {rid} (noise: {source})"]
    # The closing prompt itself is recorded (noise, source `close`) so the Stop
    # reconcile finds its text and never re-files it as an ask.
    rest = text[match.end():].strip()
    rest_sha = hashlib.sha256(rest.encode("utf-8")).hexdigest() if rest else ""
    via = file_prompt(room, text, source="close", now=now, rest_sha=rest_sha, **tags)
    msgs, done = _close(room, match.group(1).lower(), match.group(2), via, now)
    result = [f"closed:{','.join(done)}"] if done else ["no-change"]
    if rest:
        rid = file_prompt(room, rest, source="dev", now=now, **tags)
        msgs.append(f"📬 filed {rid} (open)")
        result.append(f"filed:{rid}")
    return " ".join(result), msgs


def _intake_failed(room, text: str, now: dt.datetime, exc: Exception,
                   tags: dict | None = None) -> tuple[str, list]:
    tags = tags or {}
    name = _error_name(exc)
    try:
        if str(exc).startswith("ledger lock busy"):
            raise exc  # a second wait would only double the delay
        rid = file_prompt(room, text, source="dev", now=now, intake_error=name, side_file=False,
                          **tags)
    except Exception:
        return f"error:{name} record-failed", [_lost(name)]
    return f"error:{name} recorded:{rid}", [f"📬 ⚠ ledger intake failed ({name}); recorded as {rid}"]


def _error_name(exc: Exception) -> str:
    if isinstance(exc, SymlinkRefused):
        return "symlink"
    if isinstance(exc, mh.RoomOutsideProject):
        return "room-outside-project"
    return type(exc).__name__


def _lost(name: str) -> str:
    return f"📬 ⚠ ledger intake failed ({name}): this message is NOT in the ledger"


def _log(room, tag: str, sid: str, result: str, now: dt.datetime) -> None:
    """mh.log that never raises (a read-only hook.log falls back to stderr)."""
    try:
        mh.log(room, tag, sid, result, now)
    except Exception:
        sys.stderr.write(f"{now.isoformat()}\t{tag}\t{sid}\t{result}\n")


def _routine_line(room) -> str:
    """The `ROUTINE DUE` line (manager_ctl.py routine_due, trigger prompt), or ''. Never raises:
    the ask is filed whatever happens here."""
    try:
        spec = importlib.util.spec_from_file_location(
            "rep_kit_manager_ctl", Path(__file__).resolve().with_name("manager_ctl.py"))
        ctl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ctl)
        return ctl.hook_line(room.path, "prompt")
    except Exception:
        return ""


def _emit_prompt(msgs: list, current: str) -> None:
    """additionalContext for the model; closings and ⚠ also go to the dev as a systemMessage."""
    out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                  "additionalContext": "\n".join(msgs + ([current] if current else []))}}
    loud = [m for m in msgs if m.startswith(("📬 closed", "📬 reopened", "📬 ⚠"))]
    if loud:
        out["systemMessage"] = "\n".join(loud)
    print(json.dumps(out, ensure_ascii=False))


def _iso(text) -> dt.datetime | None:
    """Parse an ISO time; one without a timezone counts as UTC."""
    try:
        when = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _transcript(path: str) -> list:
    entries = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def _is_dev(text) -> bool:
    return (isinstance(text, str) and bool(text.strip()) and classify(text) == "dev"
            and not text.lstrip().startswith(_TRANSCRIPT_SKIP))


def _raw_text(entry: dict) -> str | None:
    """The text of a user entry (string or text blocks), or of a queued_command attachment."""
    if entry.get("type") == "attachment":
        att = entry.get("attachment")
        if (isinstance(att, dict) and att.get("type") == "queued_command" and att.get("commandMode") == "prompt"
                and isinstance(att.get("prompt"), str)):
            return att["prompt"]
        return None
    if entry.get("type") != "user":
        return None
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None  # malformed: skip
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(b["text"] for b in content
                            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return content if isinstance(content, str) else None


def _dev_text(entry: dict) -> str | None:
    """The text of a dev-typed message in a transcript entry, else None.

    Two shapes: a `type: user` entry, and a message typed mid-turn, which the transcript
    keeps only as a `queued_command` attachment (no promptId, no user entry)."""
    if entry.get("isMeta") or entry.get("isSidechain"):
        return None
    origin = entry.get("origin")
    if entry.get("type") == "attachment" and isinstance(entry.get("attachment"), dict):
        origin = entry["attachment"].get("origin", origin)
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None
    text = _raw_text(entry)
    return text if _is_dev(text) else None


def _machine(entry: dict) -> bool:
    """Positive evidence that a user entry was not typed by the dev (a wakeup or harness text)."""
    return entry.get("type") == "user" and bool(entry.get("isMeta") or entry.get("turnOrigin") == "scheduled")


def _read_marks(room) -> dict:
    """{transcript_path: {"uuid", "events"}} from <room>/asks.reconcile ({} when absent or bad)."""
    try:
        raw = json.loads(room.read(RECONCILE, 64 * 1024))
    except (OSError, BadFile, ValueError):
        return {}
    if isinstance(raw, dict) and isinstance(raw.get("uuid"), str) and isinstance(raw.get("events"), int):
        return {_V1: raw}  # a round-1 file: some transcript was reconciled, path unknown
    marks = raw.get("marks") if isinstance(raw, dict) else None
    if not isinstance(marks, dict):
        return {}
    return {k: v for k, v in marks.items() if isinstance(v, dict) and isinstance(v.get("uuid"), str)
            and isinstance(v.get("events"), int)}


def _human(entry: dict) -> bool:
    """A user message the dev typed (not a wakeup, peer, tool result or harness text)."""
    return entry.get("turnOrigin") != "scheduled" and _dev_text(entry) is not None


def _is_prompt_entry(entry: dict) -> bool:
    if entry.get("type") != "user":
        return False
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else message
    return not (isinstance(content, list)
                and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content))


_MARKS_KEPT, _NEW_TRANSCRIPT_SLACK, _V1 = 20, dt.timedelta(seconds=5), "<v1>"


def _recognised_at(room, now: dt.datetime, entries: list, stop_pid: str) -> dt.datetime | None:
    """Lower bound for an empty ledger's first reconcile; None without manager.session.

    The later of: when this session became the manager (manager.session mtime, never later than
    the hook's clock, minus the slack), and the start of the current turn (the first entry with
    the Stop input's prompt_id; else the first entry sharing the promptId of the last prompt-type
    user entry of any origin, which can be a task notification). manager.session can be days
    old in a resumed session, so the turn bound keeps a reset ledger from re-filing history; a
    first-ever ask lost at intake is in the current turn, so it is still filed."""
    try:
        st = os.stat("manager.session", dir_fd=room.fd, follow_symlinks=False)
    except (OSError, TypeError):
        return None
    when = min(dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc), now.astimezone(dt.timezone.utc))
    bound = when - _NEW_TRANSCRIPT_SLACK
    turn = next((e for e in entries if stop_pid and str(e.get("promptId", "")) == stop_pid), None)
    if turn is None:
        last = next((e for e in reversed(entries) if _is_prompt_entry(e)), None)
        pid = str(last.get("promptId", "")) if last is not None else ""
        turn = next((e for e in entries if pid and str(e.get("promptId", "")) == pid), last)
    start = _iso(turn.get("timestamp")) if turn is not None else None
    return max(bound, start) if start else bound


def reconcile(room, transcript_path, now: dt.datetime, stop_pid: str = "") -> tuple:
    """Reconcile the ledger with the transcript; return (filed, undone, unverified, notes).

    1. File every dev message that never reached the ledger (by: hook-reconcile). A
       candidate is matched to a prompt event by promptId first, then by sha (counting
       repeats) among events since this transcript's mark in <room>/asks.reconcile; a
       transcript with no mark is bounded by its own first message time, never by all
       of the ledger's history.
    2. Cross-check every ack/drop since the mark that was filed under this transcript and
       is not older than it. Only positive evidence undoes a close: its `via` prompt shows
       in the transcript as a wakeup or harness text (isMeta / turnOrigin scheduled), by
       promptId, else by sha with no human-typed match (a mid-turn message is a
       queued_command attachment). Then reopen (by: hook, via: reconcile) restores the row.
       No evidence keeps the close and logs `close-unverified:<id>`.
    """
    if not transcript_path:
        return [], [], [], []
    path = str(transcript_path)
    room.refuse_links(RECONCILE)
    entries = _transcript(path)
    marks = _read_marks(room)
    mark = marks.get(path)
    filed, undone, unverified, notes = [], [], [], []
    with _Locked(room):
        led = replay(room)
        uuids = [str(e.get("uuid", "")) for e in entries]
        if mark and mark["uuid"] in uuids:
            candidates = entries[uuids.index(mark["uuid"]) + 1:]
            window = led.events[min(mark["events"], len(led.events)):]
        else:
            stamps = [t for t in (_iso(e.get("ts")) for e in led.events if e["ev"] == "prompt") if t]
            first = min(stamps) if stamps else _recognised_at(room, now, entries, stop_pid)
            candidates = [] if first is None else [
                e for e in entries if (_iso(e.get("timestamp")) or first) >= first]
            if marks:  # an earlier transcript was reconciled: this one starts fresh in time
                times = [t for t in (_iso(e.get("timestamp")) for e in candidates) if t]
                floor = (min(times) - _NEW_TRANSCRIPT_SLACK) if times else first
                window = [e for e in led.events if (_iso(e.get("ts")) or floor) >= floor]
            else:
                window = list(led.events)
        # A mid-turn message reaches the hook with the CURRENT TURN's prompt_id, so one id can
        # cover several prompt events. Count window events by sha; a type:user candidate whose
        # promptId the ledger knows consumes exactly one event with that id (same sha first),
        # leaving that id's other events for the turn's queued attachments to match by sha.
        known_pids = {r.prompt_id for r in led.rows.values() if r.prompt_id}
        available: dict = {}
        by_event_pid: dict = {}  # prompt_id -> [(sha, source, text)] in file order
        for ev in window:
            if ev["ev"] == "prompt" and isinstance(ev.get("sha"), str):
                available[ev["sha"]] = available.get(ev["sha"], 0) + 1
                if ev.get("prompt_id"):
                    by_event_pid.setdefault(ev["prompt_id"], []).append(
                        (ev["sha"], ev.get("source"), str(ev.get("text", "")), str(ev.get("rest_sha", ""))))
        cand_texts = [_dev_text(e) for e in candidates]
        cand_shas = [hashlib.sha256(t.encode("utf-8")).hexdigest() if t else "" for t in cand_texts]

        def take(pid: str, sha: str) -> bool:
            pending = by_event_pid.get(pid, [])
            hit = next((x for x in pending if x[0] == sha), None)
            if hit is None:
                return False
            pending.remove(hit)
            available[sha] = max(0, available.get(sha, 0) - 1)
            return True

        for i, entry in enumerate(candidates):
            text, sha = cand_texts[i], cand_shas[i]
            if text is None or entry.get("turnOrigin") == "scheduled":
                continue
            pid = str(entry.get("promptId") or "")
            if entry.get("type") == "user" and pid in known_pids:
                pending = by_event_pid.get(pid, [])
                pick = next((x for x in pending if x[0] == sha), None)
                if pick is None and pending:
                    # Text differs (e.g. a pasted block): take an event of this id that no later
                    # queued attachment in this run claims by sha; if all are claimed, this turn
                    # prompt never reached the hook, so treat it as unmatched.
                    later = {cand_shas[j] for j in range(i + 1, len(candidates))
                             if candidates[j].get("type") == "attachment" and cand_texts[j]}
                    pick = next((x for x in pending if x[0] not in later), None)
                    if pick is None:
                        pending = None
                if pending is not None:
                    if pick is not None:
                        take(pid, pick[0])
                        if pick[1] == "close":  # 'ack A1. go' also filed the rest under this id
                            if pick[3]:
                                take(pid, pick[3])
                            else:  # an older event without rest_sha: re-derive (text may be capped)
                                parsed = parse_close(pick[2])
                                if parsed and parsed[2]:
                                    take(pid, hashlib.sha256(parsed[2].encode("utf-8")).hexdigest())
                    continue
            if available.get(sha, 0) > 0:
                available[sha] -= 1
                continue
            try:
                filed.append(_file_unlocked(room, text, source="dev", now=now, by="hook-reconcile"))
            except FileExistsError:  # a stale asks-text/<id>.txt (e.g. after a reset)
                _move_stale_side_file(room, _next_id(replay(room)))
                try:  # the stale text is aside now, so the new row's full text can be written
                    rid = _file_unlocked(room, text, source="dev", now=now, by="hook-reconcile",
                                         intake_error="side-file-skipped")
                except FileExistsError:
                    rid = _file_unlocked(room, text, source="dev", now=now, by="hook-reconcile",
                                         side_file=False, intake_error="side-file-skipped")
                filed.append(rid)
                notes.append(f"side-file-skipped:{rid}")
        by_pid = {}
        for entry in entries:
            if entry.get("promptId") and _is_prompt_entry(entry):
                by_pid.setdefault(str(entry["promptId"]), entry)

        def shas(pick) -> set:
            return {hashlib.sha256(t.encode("utf-8")).hexdigest()
                    for t in (_raw_text(e) for e in candidates if pick(e)) if t}

        human_shas, machine_shas = shas(_human), shas(_machine)
        times = [t for t in (_iso(e.get("timestamp")) for e in entries) if t]
        floor = (min(times) - _NEW_TRANSCRIPT_SLACK) if times else None
        led = replay(room)
        for ev in window:
            if ev["ev"] not in ("ack", "drop") or ev.get("via") == "reconcile":
                continue
            src = led.rows.get(ev.get("via"))
            row = led.rows.get(ev["id"])
            if src is None or row is None or row.state not in ("acked", "dropped"):
                continue
            if src.transcript and src.transcript != path:
                continue  # filed under another transcript (e.g. before /clear): not ours to judge
            if floor is not None and (_iso(src.ts) or floor) < floor:
                continue  # older than this transcript
            entry = by_pid.get(src.prompt_id) if src.prompt_id else None
            if entry is not None and hashlib.sha256(
                    (_raw_text(entry) or "").encode("utf-8")).hexdigest() != src.sha:
                entry = None  # same turn, other text (a mid-turn message): judge by sha below
            if entry is not None:
                machine = _machine(entry)
            elif src.sha in human_shas:
                machine = False
            elif src.sha in machine_shas:
                machine = True
            else:  # no evidence either way: the dev's close stands, visibly
                unverified.append(ev["id"])
                continue
            if machine and ev["id"] not in undone:
                _append(room, {"ev": "reopen", "id": ev["id"], "ts": _ts(now), "by": "hook",
                               "via": "reconcile"})
                undone.append(ev["id"])
        last = next((u for u in reversed(uuids) if u), "")
        if last:
            marks.pop(path, None)
            marks.pop(_V1, None)
            marks[path] = {"uuid": last, "events": len(replay(room).events)}
            kept = dict(list(marks.items())[-_MARKS_KEPT:])
            fd = _open_checked(room, RECONCILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"v": 2, "marks": kept}))
    return filed, undone, unverified, notes


def _norm(text: str) -> str:
    return " ".join(text.split())


def _stop(room, data: dict, now: dt.datetime) -> tuple[str, dict | None]:
    suffix = ""
    try:
        stop_pid = data.get("prompt_id") if isinstance(data.get("prompt_id"), str) else ""
        filed, undone, unverified, notes = reconcile(room, data.get("transcript_path"), now, stop_pid)
        if filed:
            suffix += f" reconciled:{','.join(filed)}"
        if undone:
            suffix += f" undone:{','.join(undone)}"
        if unverified:
            suffix += f" close-unverified:{','.join(unverified)}"
        for note in notes:
            suffix += f" {note}"
    except Exception as exc:  # the gate still runs on what the ledger holds
        suffix = f" error:reconcile:{type(exc).__name__}"
    text = line(replay(room))
    if not text:
        return "empty" + suffix, None
    if _norm(text) in _norm(str(data.get("last_assistant_message") or "")):
        return "pass" + suffix, None
    if data.get("stop_hook_active"):
        return "miss-after-block" + suffix, {"systemMessage": text}
    return "block" + suffix, {"decision": "block", "reason": f"Open your reply with this exact line: {text}"}


def hook_main(verb: str, argv: list) -> int:
    ap = argparse.ArgumentParser(prog=f"ask_ledger.py {verb}")
    ap.add_argument("--agent-id", required=True)
    ap.add_argument("--room", required=True)
    args, _ = ap.parse_known_args(argv)
    tag = "ask:prompt" if verb == "hook-prompt" else "ask:stop"
    now, room, data, sid, emitted = dt.datetime.now(dt.timezone.utc), None, None, "", False

    def title_match() -> bool:  # a hook-prompt failure the manager must hear about
        return (verb == "hook-prompt" and isinstance(data, dict) and "agent_id" not in data
                and data.get("session_title") == args.agent_id)

    try:
        now = utc_now()
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict):
            raise ValueError("hook input is not a JSON object")
        session_id = str(data.get("session_id", ""))
        sid = session_id if mh._SESSION_ID.fullmatch(session_id) else "invalid"
        room = Room(mh.resolve_room(args.room, data))
        if room.fd is None:
            if title_match():
                _log(None, tag, sid, "error:no-room", now)
                _emit_prompt([_lost("no-room")], "")
            return 0
        method, note = _identity(room, data, args.agent_id, session_id, allow_title=verb == "hook-prompt")
        if method is None:
            if "agent_id" not in data:
                _log(room, tag, sid, "no-match", now)
            return 0
        if verb == "hook-prompt":
            text = data.get("prompt") if isinstance(data.get("prompt"), str) else ""
            # before intake: idle is measured from the PREVIOUS dev prompt; watch firings never count
            due = _routine_line(room) if classify(text) == "dev" else ""
            tags = {"prompt_id": data.get("prompt_id"), "session": session_id,
                    "transcript": data.get("transcript_path")}
            tags = {k: v for k, v in tags.items() if isinstance(v, str) and v}
            try:
                result, msgs = _intake(room, text, now, tags)
            except Exception as exc:
                result, msgs = _intake_failed(room, text, now, exc, tags)
            try:
                current = "" if result.endswith("record-failed") else line(replay(room))
            except Exception:
                current = ""
            _log(room, tag, sid, result + note, now)
            emitted = True
            _emit_prompt(msgs + ([due] if due else []), current)
        else:
            result, out = _stop(room, data, now)
            _log(room, tag, sid, result, now)
            if out:
                print(json.dumps(out, ensure_ascii=False))
    except Exception as exc:  # never fail the session; a title-matched prompt still hears of it
        name = _error_name(exc)
        try:
            target = room if isinstance(room, Room) and room.fd is not None else None
            if target is None and not isinstance(exc, (mh.RoomOutsideProject, SymlinkRefused)):
                target = mh._fallback_room(args.room)
            _log(target, tag, sid, f"error:{name}", now)
        except Exception:
            pass
        if title_match() and not emitted:
            _emit_prompt([_lost(name)], "")
    finally:
        if isinstance(room, Room):
            room.close()
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("hook-prompt", "hook-stop"):
        return hook_main(argv[0], argv[1:])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--room", default=argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0], parents=[common])
    sub = ap.add_subparsers(dest="verb", required=True)
    d = sub.add_parser("deliver", parents=[common])
    d.add_argument("id")
    d.add_argument("--note", required=True)
    d.add_argument("--file", default="")
    ls = sub.add_parser("list", parents=[common])
    grp = ls.add_mutually_exclusive_group()
    for flag in ("open", "unread", "all"):
        grp.add_argument(f"--{flag}", dest="which", action="store_const", const=flag)
    sub.add_parser("line", parents=[common])
    args = ap.parse_args(argv)
    if not getattr(args, "room", None):
        ap.error("--room is required")
    room = None
    try:
        room = open_room(mh.resolve_room(args.room, {}))
        if room.fd is None:
            raise LedgerError(f"room {args.room} does not exist")
        if args.verb == "deliver":
            deliver(room, args.id, args.note, now=utc_now(), file=args.file)
        elif args.verb == "list":
            for row in list_rows(replay(room), args.which or "open"):
                print(row)
        elif args.verb == "line":
            text = line(replay(room))
            if text:
                print(text)
    except (LedgerError, SymlinkRefused, BadFile, mh.RoomOutsideProject) as exc:
        print(f"ask_ledger: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if room is not None:
            room.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""SessionStart hook: re-activate a rep-kit manager session, invisible to all others.

After startup / resume / compaction the manager session has lost its role. This
hook injects a short "you are the manager, re-hydrate" prompt (naming this
session's id) plus the rendered manager contract. It fires only for the
manager: a session whose title (`claude -n <agent-id>`) equals --agent-id, or
whose session id is recorded in `<room>/manager.session`. On a title match the
hook records the id when the source is `startup` or `clear` or no valid file
exists yet, so a later start without the title still matches; an existing
different id is replaced only on `startup` (with a note to check for a duplicate
live manager) or `clear` (which always gives the session a new id), logged
`replaced:<old-id>`. `--resume` keeps the session id (seen live 2026-12-01: each
`resume` firing in hook.log carried the recorded id), so a normal resume matches
and stays gated; resuming a DIFFERENT session with the manager's title leaves the
binding alone and injects a warning that the launch gate does not cover it. A recorded id must match `[A-Za-z0-9-]{1,128}` (file
at most 256 bytes); anything else is treated as absent and logged
`error:bad-session-file`, never echoed. Subagent calls (hook input carries
`agent_id`) and every other session get no output.

Room anchoring: a relative --room resolves against the project this script is
rendered into (`<project>/.claude/skills/<skill>/assets/`, never `~/.claude`),
else $CLAUDE_PROJECT_DIR, else the hook input's `cwd`, else the process cwd, and
must really sit inside that project dir (a symlinked parent such as `docs` is
refused: `error:room-outside-project` on stderr, nothing injected). Anchoring to
the script's own project first means a session from another project that shares
the settings file (a parent dir's `.claude/settings.local.json`) reads THIS
manager's room, whose recorded id is not its own, so it gets no output; with
$CLAUDE_PROJECT_DIR first it read its own project's room, and a same-path room
there could match it. An absolute --room is the dev's own config and is used as
given.

It never follows a symlink: the room is opened with O_NOFOLLOW and every read or
write of manager.session, hook.log and sweeps.md goes through that directory fd
with O_NOFOLLOW and a regular-file check. A symlink injects nothing and logs
`error:symlink` (to stderr when the room or log itself is unsafe). It never
fails the session: exit code is always 0. One line per run is appended to
`<room>/hook.log` (only if the room dir exists):
`<UTC time>\\t<source>\\t<session_id>\\t<result>`. Ledger times are UTC.

Ask ledger: when `<room>/asks.jsonl` exists, the injection also carries, after
`Last sweep:`, the 📬 line and the open/unread rows (id · state · gist, at most
20, then `+N more`), read through the sibling ask_ledger.py. A ledger it cannot
read injects `⚠ ledger unreadable`, never costs the contract.

Register in the project's .claude/settings.local.json (the ask ledger's
UserPromptSubmit and Stop hooks sit beside this one):

  {"hooks": {"SessionStart": [{"matcher": "startup|resume|compact|clear",
    "hooks": [{"type": "command", "command":
      "python3 \"<rep-skill-dir>/assets/manager_hook.py\" --agent-id <agent_id> --room <team-room-path>"}]}],
   "UserPromptSubmit": [{"hooks": [{"type": "command", "command":
      "python3 \"<rep-skill-dir>/assets/ask_ledger.py\" hook-prompt --agent-id <agent_id> --room <team-room-path>"}]}],
   "Stop": [{"hooks": [{"type": "command", "command":
      "python3 \"<rep-skill-dir>/assets/ask_ledger.py\" hook-stop --agent-id <agent_id> --room <team-room-path>"}]}]}}

Stdlib only. Set REP_KIT_HOOK_NOW (ISO 8601) to pin "now" in tests.
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path

START, END = "<!-- manager-contract:start -->", "<!-- manager-contract:end -->"
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?\s*(?:Z|UTC)?$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9-]{1,128}$")
_READ_CAP = 256 * 1024
_SESSION_CAP = 256
_CONTRACT_CAP = 8000
_ASK_ROWS = 20
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_DIR_FD = os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd


class SymlinkRefused(Exception):
    """The room, or a file the hook reads or writes in it, is a symlink."""


class RoomOutsideProject(Exception):
    """A relative --room really resolves outside the project dir."""


class BadFile(Exception):
    """A room file exists but is not a regular file."""


class Room:
    """The team room, opened once without following a symlink; file ops go through its fd."""

    def __init__(self, path: Path):
        self.path, self.fd = path, None
        if path.is_symlink():
            raise SymlinkRefused(str(path))
        try:
            self.fd = os.open(str(path), os.O_RDONLY | _DIRECTORY | _NOFOLLOW)
        except FileNotFoundError:
            return  # no room yet: inject, but never create or log
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise SymlinkRefused(str(path)) from exc
            raise

    def open(self, name: str, flags: int, mode: int = 0o600) -> int:
        """O_NOFOLLOW open of <room>/<name>; the fd must be a regular file."""
        flags |= _NOFOLLOW | _NONBLOCK
        try:
            if _DIR_FD:
                fd = os.open(name, flags, mode, dir_fd=self.fd)
            else:
                if os.path.islink(str(self.path / name)):
                    raise SymlinkRefused(name)
                fd = os.open(str(self.path / name), flags, mode)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise SymlinkRefused(name) from exc
            if exc.errno in (errno.EISDIR, errno.ENXIO):
                raise BadFile(name) from exc
            raise
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise BadFile(name)
        return fd

    def refuse_links(self, *names: str) -> None:
        """Raise SymlinkRefused before any write if one of these room files is a symlink."""
        if self.fd is None:
            return
        for name in names:
            try:
                if _DIR_FD:
                    st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
                else:
                    st = os.lstat(str(self.path / name))
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode):
                raise SymlinkRefused(name)

    def read(self, name: str, cap: int) -> bytes:
        fd = self.open(name, os.O_RDONLY)
        with os.fdopen(fd, "rb") as fh:
            return fh.read(cap)

    def write(self, name: str, text: str, append: bool) -> None:
        flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
        with os.fdopen(self.open(name, flags), "a" if append else "w", encoding="utf-8") as fh:
            fh.write(text)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _utc_now() -> dt.datetime:
    raw = os.environ.get("REP_KIT_HOOK_NOW")
    if raw:
        return _parse_time(raw)
    return dt.datetime.now(dt.timezone.utc)


def _parse_time(text: str) -> dt.datetime:
    clean = re.sub(r"\s*(Z|UTC)$", "", text.strip()).replace("T", " ")
    parsed = dt.datetime.strptime(clean, "%Y-%m-%d %H:%M:%S" if clean.count(":") == 2 else "%Y-%m-%d %H:%M")
    return parsed.replace(tzinfo=dt.timezone.utc)


def sweep_age(room: Room, now: dt.datetime) -> str:
    """Age of the newest row in the head of <room>/sweeps.md (newest on top; UTC), or 'none recorded'."""
    if room.fd is None:
        return "none recorded"
    try:
        lines = room.read("sweeps.md", _READ_CAP).decode("utf-8", errors="replace").splitlines()
    except (OSError, BadFile):
        return "none recorded"
    best = None
    for line in lines:
        if not line.lstrip().startswith("|"):
            continue
        cell = line.strip().strip("|").split("|")[0].strip()
        if not _TIME.match(cell):
            continue
        try:
            when = _parse_time(cell)
        except ValueError:  # e.g. 2026-02-30: skip the row, never fail the hook
            continue
        if best is None or when > best:
            best = when
    if best is None:
        return "none recorded"
    minutes = max(0, int((now - best).total_seconds() // 60))
    ago = f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"
    return f"{ago} ({best:%Y-%m-%d %H:%M} UTC)"


def read_skill(path: Path, agent_id: str) -> tuple[str, str]:
    """Return (skill name, manager contract text), with fallbacks if unreadable."""
    name, contract = f"{agent_id}'s representative", None
    try:
        with open(path, "rb") as fh:
            text = fh.read(_READ_CAP).decode("utf-8", errors="replace")
    except OSError:
        text = ""
    front = re.match(r"\s*---\n(.*?)\n---", text, re.S)
    found = re.search(r"^name:\s*(\S.*?)\s*$", front.group(1), re.M) if front else None
    if found:
        name = found.group(1).strip("\"'")
    if START in text and END in text.split(START, 1)[-1]:
        contract = text.split(START, 1)[1].split(END, 1)[0].strip()
        if len(contract) > _CONTRACT_CAP:
            contract = contract[:_CONTRACT_CAP] + "\n(contract truncated)"
    if contract is None:
        contract = f"(manager contract not found in {path} — re-render the rep stack)"
    return name, contract


def own_project(script: str = __file__) -> Path | None:
    """The project a script in `<project>/.claude/skills/<skill>/assets/` was rendered into,
    or None (another layout, or the user-level `~/.claude/skills`). Not symlink-resolved:
    the path the settings name is the one that says which project the hook belongs to."""
    skills = Path(os.path.abspath(script)).parent.parent.parent
    dot_claude = skills.parent
    if skills.name != "skills" or dot_claude.name != ".claude":
        return None
    if os.path.realpath(str(dot_claude)) == os.path.realpath(str(Path.home() / ".claude")):
        return None
    return dot_claude.parent


def resolve_room(arg: str, data: dict, project_arg: str = "") -> Path:
    """Anchor a relative --room to the project dir and refuse one that escapes it. An explicit
    --project (the render names it; a symlinked `.claude/skills` hides it from the script path)
    wins over the script's own layout."""
    room = Path(arg)
    if room.is_absolute():
        return room
    project = (Path(project_arg) if project_arg else None) or (own_project() or
               Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()))
    room = project / room
    real_project, real_room = os.path.realpath(str(project)), os.path.realpath(str(room))
    if real_room != real_project and not real_room.startswith(real_project.rstrip(os.sep) + os.sep):
        raise RoomOutsideProject(str(room))
    return room


def read_recorded(room: Room) -> tuple[str, bool]:
    """(recorded session id or '', bad) — bad when the file exists but is not a valid id."""
    if room.fd is None:
        return "", False
    try:
        raw = room.read("manager.session", _SESSION_CAP + 1)
    except FileNotFoundError:
        return "", False
    except (BadFile, OSError):  # unreadable (e.g. mode 000): a title match still injects
        return "", True
    text = raw.decode("ascii", errors="replace").strip()
    if len(raw) > _SESSION_CAP or not _SESSION_ID.match(text):
        return "", True
    return text, False


def log(room: Room | None, source: str, session_id: str, result: str, now: dt.datetime) -> None:
    line = f"{now.isoformat()}\t{source}\t{session_id}\t{result}\n"
    if room is None:
        sys.stderr.write(line)
        return
    if room.fd is None:
        return
    try:
        room.write("hook.log", line, append=True)
    except (SymlinkRefused, BadFile):
        sys.stderr.write(line)  # never write through a link


def ask_block(room: Room) -> str:
    """'Ask ledger: <line>' plus open/unread rows from <room>/asks.jsonl, or '' when there is none."""
    ledger_py = Path(__file__).resolve().with_name("ask_ledger.py")
    if room.fd is None or not ledger_py.is_file():
        return ""
    try:
        try:
            if _DIR_FD:
                os.stat("asks.jsonl", dir_fd=room.fd, follow_symlinks=False)
            else:
                os.lstat(str(room.path / "asks.jsonl"))
        except FileNotFoundError:
            return ""
        spec = importlib.util.spec_from_file_location("rep_kit_ask_ledger", ledger_py)
        ask_ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ask_ledger)
        led = ask_ledger.replay(room)
        text = ask_ledger.line(led)
    except Exception:  # a broken ledger must never cost the manager its contract
        return "Ask ledger: ⚠ ledger unreadable (run ask_ledger.py list --open)\n"
    rows = [r for r in led.rows.values() if r.state in ("open", "unread")]
    if not text and not rows:
        return ""
    out = [f"Ask ledger: {text}"] + [f"{r.id} · {r.state} · {r.gist}" for r in rows[:_ASK_ROWS]]
    if len(rows) > _ASK_ROWS:
        out.append(f"+{len(rows) - _ASK_ROWS} more")
    return "\n".join(out) + "\n"


_ROUTING_MAX = 400


def routing_block(room: Room) -> str:
    """One line 'Launch kinds (model/effort): design opus/high; ...' from model-routing.md, or ''
    when the room has none. Fail-open: never costs the manager its contract."""
    ctl_py = Path(__file__).resolve().with_name("manager_ctl.py")
    if room.fd is None or not ctl_py.is_file():
        return ""
    try:
        text = room.read("model-routing.md", 65536).decode("utf-8", "replace")
        spec = importlib.util.spec_from_file_location("rep_kit_manager_ctl", ctl_py)
        ctl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ctl)
        table = ctl.parse_routing(text)
    except Exception:  # noqa: BLE001 — missing, linked or broken table: skip silently
        return ""
    if not table:
        return ""
    line = "Launch kinds (model/effort): " + "; ".join(f"{k} {m}/{e}" for k, (m, e) in table.items())
    return line[:_ROUTING_MAX] + "\n"


def after_hours(room: Room, now: dt.datetime) -> bool:
    """True when `now` is outside the work calendar in the room's watch.json (the same check
    manager_ctl.py uses). Fail-open: no watch.json or any error means False (the in-calendar text)."""
    ctl_py = Path(__file__).resolve().with_name("manager_ctl.py")
    if room.fd is None or not ctl_py.is_file():
        return False
    try:
        spec = importlib.util.spec_from_file_location("rep_kit_manager_ctl", ctl_py)
        ctl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ctl)
        cal = ctl.load_watch(room.path).get("calendar") or {}
        return not ctl.in_hours(cal, now)
    except (Exception, SystemExit):
        return False


def routine_block(room: Room) -> str:
    """'ROUTINE DUE: <name> ...' from manager_ctl.py (references/routines.md), or ''. Fail-open:
    a broken routine check never costs the manager its contract."""
    ctl_py = Path(__file__).resolve().with_name("manager_ctl.py")
    if room.fd is None or not ctl_py.is_file():
        return ""
    try:
        spec = importlib.util.spec_from_file_location("rep_kit_manager_ctl", ctl_py)
        ctl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ctl)
        line = ctl.hook_line(room.path, "start")
    except Exception:
        return ""
    return line + "\n" if line else ""


def _match_method(data: dict, agent_id: str, recorded: str, session_id: str) -> str | None:
    """'title', 'session-file', or None. Subagent calls (input has agent_id) never match."""
    if "agent_id" in data:
        return None
    if data.get("session_title") == agent_id:
        return "title"
    if recorded and recorded == session_id:
        return "session-file"
    return None


def run(args, now: dt.datetime, room: Room, data: dict, source: str, session_id: str) -> str:
    """Decide, record and inject; return the log result."""
    room.refuse_links("manager.session", "hook.log", "sweeps.md")
    recorded, bad = read_recorded(room)
    method = _match_method(data, args.agent_id, recorded, session_id)
    result = f"fired:{method}" if method else "no-match"
    replaced = ""
    if (method == "title" and room.fd is not None and _SESSION_ID.match(session_id)
            and (source in ("startup", "clear") or not recorded)):
        try:
            room.write("manager.session", session_id + "\n", append=False)
        except Exception:  # a failed record must never cost the manager its contract
            result += " error:session-write"
        else:
            if recorded and recorded != session_id:
                replaced = recorded if source == "startup" else ""  # /clear always changes the id
                result += f" replaced:{recorded}"
    if bad:
        result += " error:bad-session-file"
    if method:
        age = sweep_age(room, now)
        name, contract = read_skill(Path(args.skill_md), args.agent_id)
        warn = (
            f"A previous manager session {replaced} was recorded: check `claude agents --json` "
            f"for a second live {args.agent_id}; if one is live, stop and raise a 🔴 ASK.\n"
            if replaced else ""
        )
        if method == "title" and recorded and recorded != session_id and "replaced:" not in result:
            # A resumed OTHER session: the launch gate stays bound to the recorded id.
            warn += (f"The launch gate is bound to session {recorded}, not this one, so it does not "
                     f"check your launches here. If this session is now the manager, run /clear "
                     f"(re-records the id) or restart with -n {args.agent_id}; raise a 🔴 ASK if unsure.\n")
        own_id = session_id if _SESSION_ID.match(session_id) else "unknown"
        if after_hours(room, now):
            arm = (f"It is outside the work calendar: do NOT arm a ScheduleWakeup or a Monitor (idle is idle), unless real work "
                   f"you own is running now (CI on an owned PR, a live worker). Invoke the {name} skill, run its Re-hydrate section, "
                   f"then finish the turn idle.\n")
        else:
            arm = (f"Before anything else: arm the watch (ScheduleWakeup at the delay `manager_ctl.py cadence --room <room>` prints, "
                   f"then a Monitor per owned PR with CI running), then invoke the {name} skill and run its Re-hydrate section.\n")
        text = (
            f"You are {args.agent_id}, a rep-kit manager session (trigger: {source}, matched by {method}).\n"
            f"{arm}"
            f"This session's id: {own_id}.\n"
            f"Last sweep: {age}.\n{routing_block(room)}{routine_block(room)}{ask_block(room)}{warn}\n{contract}"
        )
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-id", required=True)
    ap.add_argument("--room", required=True)
    ap.add_argument("--project", default="")
    ap.add_argument("--skill-md", default=str(Path(__file__).resolve().parent.parent / "SKILL.md"))
    args, _ = ap.parse_known_args(argv)
    source, session_id, room = "", "", None
    # Set before the try so the except branches can always log a time, even
    # when REP_KIT_HOOK_NOW itself is malformed.
    now = dt.datetime.now(dt.timezone.utc)
    try:
        now = _utc_now()
        data = json.loads(sys.stdin.read())
        source, session_id = str(data.get("source", "")), str(data.get("session_id", ""))
        room = Room(resolve_room(args.room, data, args.project))
        result = run(args, now, room, data, source, session_id)
        log(room, source, session_id, result, now)
    except RoomOutsideProject:
        log(None, source, session_id, "error:room-outside-project", now)
    except SymlinkRefused:
        try:
            log(room, source, session_id, "error:symlink", now)
        except Exception:
            pass
    except Exception as exc:  # never fail the session
        try:
            log(room if isinstance(room, Room) else _fallback_room(args.room, args.project), source, session_id,
                f"error:{type(exc).__name__}", now)
        except Exception:
            pass
    finally:
        if isinstance(room, Room):
            room.close()
    return 0


def _fallback_room(arg: str, project: str = "") -> Room | None:
    """Room for logging an early error (bad stdin); None (stderr) if it cannot be opened safely."""
    try:
        path = Path(arg)
        if not path.is_absolute():
            path = resolve_room(arg, {}, project)
        return Room(path)
    except Exception:
        return None


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""rep-kit manager control: the manager loop's promises, as code with exit codes.

Subcommands (all take --room <team-room dir>; stdlib only, Python 3.9+):

  pretool      PreToolUse hook (matcher `Agent|Task|Bash|ScheduleWakeup`). In the
               manager session only (its id is in <room>/manager.session, written by
               manager_hook.py; subagent calls never match) it DENIES a worker launch
               without model + effort + `Kind:`, or whose Kind/model is off the
               <room>/model-routing.md table without an `off-table:` line, and a
               ScheduleWakeup prompt that starts with `/` (a skill re-inject) or is
               over 500 chars. Every decision is logged to <room>/launch.log.
               FAIL-SAFE: a rule violation denies; an internal error (exception, bad
               input, missing routing table or sibling script) ALLOWS the call and is
               loud: stderr, a model-visible note, hook.log + launch.log `crash`
               lines, a 🔴 row on the board and one letter to the manager (deduped).
  launch-check Check one brief file (exit 0 ok, 2 refused, reasons on stderr).
  sweep        Run every `cmd` source in <room>/watch.json in parallel, each with its
               own timeout; the cutoff is read from the ledger, never typed. A source
               that fails or times out is UNVERIFIED. Writes <room>/sweep.pending.json
               and lists the `agent` sources (Slack, mail: MCP-only) the manager reads. Prints one WARN
               line naming source ids that differ from the skill's templates/watch.json.
  close        Write the sweep's ledger row. Exit 3 when an agent source has no count
               (a skipped source is visible, never "nothing new"); exit 4 when the sweep
               found items and STATE.md was not updated since it started. Prints the
               next band, the wakeup delay and the lean wakeup prompt. It stamps the STATE.md
               first-line `updated <date> <time>Z` itself and renders the board before the
               ledger row (`--no-render` skips the render). A firing is sweep, read, close.
               `--stamp "<summary>"` turns the exit-4 refusal into a header-only rewrite
               (`updated <UTC>Z · <summary>`) when the board body needs no change.
  closeout     After a merge: `--repo-dir <main checkout> --branch <b>`. Refuses unless the branch head is
               on origin/main, its worktree is clean, the main checkout is clean, on main and can fast-forward;
               prints the plan (dry run). `--apply` re-validates, then removes the worktree, deletes
               the local branch and fast-forwards main. Local only.
  brief push   Write briefs/<repo>-<N>-push<k>.md (mechanical, haiku, low) from git's own SHAs
               (refuses when the worktree HEAD or branch differs) and add a roster row.
  reply        Post review-thread replies, resolve each thread, check the PR head is SHA8, print
               the open-thread count. A dry run unless --yes; never posts /review.
  note       Write a `manual` ledger row (never moves the cutoff).
  cadence      Print the band, the delay and why, from the work calendar in watch.json,
               the ledger's recent events and the hours it learned are busy.
  sources      Print the source map learned from the ledger (events per source, hot/cold).
  retro        Append the daily retro block (stats from the ledger and launch.log) to
               <room>/retro.md; the manager fills in what went wrong and the proposals.
  doctor       Exit 1 when the room or the hooks are not set up (run on every Re-hydrate).
  wait         Waits on people (<room>/waits.md): `sync` seeds and closes review waits from GitHub
               (pending review requests on owned open PRs); `add`, `nudged --draft`, `hold`, `done`,
               `list [--due]` (a nudge is due after routines.nudge_after working hours).
  card         Write and print the routine card (<room>/cards/<shift date>-<routine>.md). It carries a
               `Checked:` line (every source of the sweep: its count, or UNVERIFIED and why); read
               your own sources first and pass `--set ID=N` / `--unverified ID=WHY`. A routine close
               refuses (exit 7) a card without that line, or one that no longer matches the sweep.
  wake         Removed (idle is idle): refuses with one line; no sleeper for the next work start.
Routines (morning, anchor, eod; on when watch.json has `routines`): `sweep` picks the due one and
its tagged sources; `close` exits 7 until its checks pass (3 failures: a FAILED row).

Ledger times are UTC `YYYY-MM-DD HH:MM`. Set REP_KIT_HOOK_NOW (ISO 8601) to pin now.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import contextlib
import datetime as dt
import glob
import html
import importlib.util
import difflib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # shortcut: no flock off POSIX (Claude Code runs on macOS/Linux); no lock there
    fcntl = None

_HERE = Path(__file__).resolve().parent
try:  # a missing or broken sibling must not crash the gate before it can fail open
    _spec = importlib.util.spec_from_file_location("rep_kit_manager_hook", _HERE / "manager_hook.py")
    hook = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(hook)
    _HOOK_ERROR = None
except Exception as _exc:  # noqa: BLE001
    hook, _HOOK_ERROR = None, _exc

WAKE_MIN, WAKE_MAX = 60, 3600          # ScheduleWakeup clamps every delay to this range
WAKE_PROMPT_MAX = 500
PENDING_STALE_MIN = 30
SAMPLE_MAX = 6000
ROUTING_MAX_AGE_DAYS = 14
LEARN_DAYS = 14
COLD_MIN_ROWS = 20
FAMILIES = ("fable", "opus", "sonnet", "haiku")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_LINE = r"^(?:[ \t*_`>-])*{key}[*_`]*[ \t]*:[*_`]*[ \t]*"  # [ \t], not \s: a line never spans lines
_KIND = re.compile(_LINE.format(key="kind") + r"([a-z][a-z0-9-]*)", re.I | re.M)
_MODEL = re.compile(_LINE.format(key="model") + r"([A-Za-z][\w.-]*)", re.I | re.M)
_EFFORT = re.compile(_LINE.format(key="effort") + r"(low|medium|high|xhigh|max)\b", re.I | re.M)
# The combined header `Model: opus · Effort: medium` (also `,` `|` `;`), the form every manager brief uses.
_EFFORT_INLINE = re.compile(_LINE.format(key="model") + r"[^\n]*?[·,|;][ \t]*[*_`]*effort[*_`]*[ \t]*:[*_`]*[ \t]*"
                            r"(low|medium|high|xhigh|max)\b", re.I | re.M)
_OFF = re.compile(_LINE.format(key="off-table") + r"\S", re.I | re.M)
_BRIEF_REF = re.compile(r"briefs/([A-Za-z0-9._-]+\.md)")
# Also the hand-written forms older ledgers hold: `2026-12-01 ~05:40Z`, `... 04:50 UTC`, seconds.
_ROW_TIME = re.compile(r"^\|\s*~?(\d{4}-\d{2}-\d{2})[ T]~?(\d{2}:\d{2})(?::\d{2})?\s*(?:Z|UTC)?\s*\|")
_TOKEN = re.compile(r"([\w:.@#/-]+)=(\d+|\?|-)")
_UPDATED = re.compile(r"updated:?\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", re.I)
_LEDGER_HEAD = re.compile(r"^\s*\|\s*when\b", re.I)
_TABLE_SEP = re.compile(r"^\s*\|\s*:?-")
_RETRO = re.compile(r"^## Retro (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", re.M)


# ---------------------------------------------------------------- basics
def now_utc() -> dt.datetime:
    return hook._utc_now()


def stamp(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def room_file(room: Path, name: str) -> Path:
    """A room file path; refuses a symlinked room or file (never write through a link)."""
    if room.is_symlink() or (room / name).is_symlink():
        raise SystemExit(f"refused: {room / name} is a symlink")
    return room / name


def read(room: Path, name: str) -> str:
    p = room_file(room, name)
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def write_atomic(room: Path, name: str, text: str) -> None:
    p = room_file(room, name)
    tmp = room_file(room, f"{name}.{os.getpid()}.tmp")  # per-process: two writers never share it
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def append(room: Path, name: str, text: str) -> None:
    with open(room_file(room, name), "a", encoding="utf-8") as fh:
        fh.write(text)


class Busy(Exception):
    """Another process holds the room lock."""


@contextlib.contextmanager
def room_lock(room: Path, name: str, wait: float = 0.0):
    """flock on <room>/<name>: released by the kernel when the process dies, so a crashed
    sweep never strands the lock (an O_EXCL lock file would, for days). wait=0: try once."""
    if not room.is_dir():
        raise SystemExit(f"no team room at {room}: create it from this skill's templates/ (First run)")
    if fcntl is None:
        yield
        return
    fd = os.open(str(room_file(room, name)), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Busy(name)
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


EXIT_BUSY = 6


def load_watch(room: Path) -> dict:
    text = read(room, "watch.json")
    if not text:
        raise SystemExit(f"no {room}/watch.json: copy it from this skill's templates/ (First run)")
    try:
        watch = json.loads(text)
    except ValueError as exc:
        raise SystemExit(f"refused: {room}/watch.json is not JSON ({exc}); re-copy it from templates/")
    if not isinstance(watch, dict) or not isinstance(watch.get("sources", []), list):
        raise SystemExit("refused: watch.json must be an object with a sources list; re-render it")
    for i, src in enumerate(watch.get("sources", [])):
        if not isinstance(src, dict) or not isinstance(src.get("id"), str) or "=" in src["id"] \
                or not (src.get("kind") == "agent" or isinstance(src.get("argv"), list)):
            raise SystemExit(f"refused: watch.json sources[{i}] needs an id without '=' and argv "
                             "(or kind agent); re-render it")
    cal, bands = watch.get("calendar", {}), watch.get("bands", {})
    if not isinstance(cal, dict) or not isinstance(bands, dict):
        raise SystemExit("refused: watch.json calendar and bands must be objects; re-render it")
    # The renderer's shapes (rep_kit_render.py _HOURS_RE / _DAYS_RE); a missing key takes its default.
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-4]):[0-5]\d", str(cal.get("hours", "09:00-18:00"))):
        raise SystemExit(f"refused: watch.json calendar hours {cal.get('hours')!r} is not HH:MM-HH:MM")
    days = cal.get("days", "mon-fri")
    day = r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*"
    if not (re.fullmatch(rf"{day}(-{day})?", days.lower()) if isinstance(days, str) else
            isinstance(days, list) and days and all(isinstance(d, str) and re.fullmatch(day, d.lower())
                                                    for d in days)):
        raise SystemExit(f"refused: watch.json calendar days {days!r} is not like mon-fri or a list of days")
    for name, v in bands.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise SystemExit(f"refused: watch.json bands.{name} {v!r} is not a number of seconds; re-render it")
    if cal.get("tz", "local") != "local":
        try:
            tzinfo(cal["tz"])
        except Exception:
            raise SystemExit(f"refused: watch.json calendar tz {cal['tz']!r} is not a "
                             "known IANA zone")
    return watch


def load_pending(room: Path):
    raw = read(room, "sweep.pending.json")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise SystemExit(f"refused: {room}/sweep.pending.json is corrupt; run `sweep --force` "
                         "(the open sweep is lost: note it with `note`)")


# ---------------------------------------------------------------- routing + briefs
def routing_table(room: Path) -> dict:
    """{kind: (model, effort)} from the model-routing.md table ({} when it has no rows)."""
    return parse_routing(read(room, "model-routing.md"))


def parse_routing(text: str) -> dict:
    table = {}
    for line in text.splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|") or len(cells) < 3 or cells[0].lower() == "kind":
            continue
        if re.fullmatch(r"[a-z][a-z0-9-]*", cells[0]):
            table[cells[0]] = (cells[1].lower(), cells[2].lower())
    return table


# Kinds agents commonly guess, mapped to the table row they mean (used only when that row exists).
KIND_ALIASES = {"research": "research-web", "lookup": "research-web", "implementation": "impl-thin",
                "build": "impl-thin", "impl-mechanical": "mechanical"}


def resolve_kind(table: dict, name: str) -> tuple:
    """(kind, row) for a Kind line: the table row itself, else an alias whose target row exists,
    else (name, None)."""
    low = name.lower()
    if low in table:
        return low, table[low]
    target = KIND_ALIASES.get(low)
    if target in table:
        return target, table[target]
    return low, None


def family(model: str) -> str:
    low = (model or "").lower()
    return next((f for f in FAMILIES if f in low), low)


class GateInternal(Exception):
    """The gate cannot check (a room file is missing or broken): fail open, loudly."""


def launch_problems(room: Path, text: str, model: str, effort: str, fork: bool = False,
                    from_text: bool = False) -> list:
    """What a launch lacks. text = the prompt plus any brief file it names. A real launch
    (from_text False) takes model and effort only from the tool's fields or the command's
    flags: a `Model:` line in a brief does not set the model the worker runs on."""
    for name in _BRIEF_REF.findall(text):
        brief = room / "briefs" / name
        if brief.is_file() and not brief.is_symlink():
            text += "\n" + brief.read_text(encoding="utf-8", errors="replace")
    kind = _KIND.search(text)
    if from_text:
        model = model or (_MODEL.search(text).group(1) if _MODEL.search(text) else "")
        eff = _EFFORT.search(text) or _EFFORT_INLINE.search(text)
        effort = effort or (eff.group(1) if eff else "")
    where = "" if from_text else " (set on the launch itself: the tool's field or --model/--effort)"
    problems = [] if fork else [f + where for f, v in (("model", model), ("effort", effort)) if not v]
    if not kind:
        problems.append("a `Kind: <kind>` line")
        return problems
    off = bool(_OFF.search(text))
    try:
        table = routing_table(room)
    except (OSError, SystemExit) as exc:  # a symlinked or unreadable table: the rule checks above still deny
        if problems:
            return problems
        raise GateInternal(str(exc))
    if not table:
        if problems:  # the rule violations found so far still deny
            return problems
        raise GateInternal("model-routing.md is missing or has no Kind table (copy the seed from "
                           "this skill's templates/)")
    kname = kind.group(1)
    shown = kname
    kname, row = resolve_kind(table, kname)
    if row and not off and not fork:
        problems = [p + f"; relaunch with model: {row[0]}, effort: {row[1]}"
                    if p.startswith(("model", "effort")) else p for p in problems]
    if not row and not off:
        rows = "; ".join(f"`{k}` {m}/{e}" for k, (m, e) in table.items())
        near = [k for k in table if k.startswith(kname) or kname.startswith(k)]
        near = near or difflib.get_close_matches(kname, list(table), n=2, cutoff=0.5)
        hint = f" Closest: {', '.join(f'`{k}`' for k in near)}." if near else ""
        problems.append(f"Kind `{shown}` is not a model-routing.md row.{hint} Valid kinds (model/effort): {rows}. "
                        "Pick one and start the prompt with `Kind: <kind>`, or add `off-table: <reason>`")
    if row and not off and not fork:
        bad = []
        if model and family(model) != family(row[0]):
            bad.append(f"model `{model}` is not the table's `{row[0]}`")
        if effort and effort.lower() != row[1]:
            bad.append(f"effort `{effort}` is not the table's `{row[1]}`")
        if bad:
            problems.append(f"{' and '.join(bad)} for `{kname}`; relaunch with model: {row[0]}, effort: {row[1]}. "
                            f"Use exactly: `Model: {row[0]} · Effort: {row[1]}` "
                            f"in the brief and Agent params model=\"{row[0]}\", effort=\"{row[1]}\" "
                            f"(or `claude --bg --model {row[0]} --effort {row[1]}`); "
                            "or add `off-table: <reason>` to keep your values")
    return problems


# Shell keywords count as wrappers: `for ...; do claude --bg ...; done` has `do` as its first word.
_WRAPPERS = {"command", "builtin", "coproc",
             "do", "then", "else", "elif", "!", "{", "while", "until", "if"}
# Wrappers with options: {name: the options that take a separate value}. Flags from the man pages
# (caffeinate macOS; setsid util-linux; stdbuf GNU coreutils, also as gstdbuf on macOS).
_STDBUF = {"-i", "-o", "-e", "--input", "--output", "--error"}
_OPT_ARGS = {"env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
             "exec": {"-a"}, "time": set(), "nohup": set(), "setsid": set(),
             "caffeinate": {"-t", "-w"}, "stdbuf": _STDBUF, "gstdbuf": _STDBUF,
             "sudo": {"-u", "--user", "-g", "--group", "-C", "-D", "-h", "-p", "-r", "-t", "-U"},
             "nice": {"-n", "--adjustment"}, "timeout": {"-s", "--signal", "-k", "--kill-after"}}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_OPS = "();<>|&\n"
_BG = {"--bg", "--background"}  # `claude --help`: `--bg, --background`
_PRINTERS = {"echo", "printf"}  # print text: their words are data unless piped into a shell


_HEREDOC = re.compile(r"(?<!<)<<-?\s*\\?(['\"]?)([A-Za-z_][\w-]*)\1")  # <<EOF, <<'EOF', <<\EOF
_REDIRECT = re.compile(r"\d*[<>&]")
_ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'")  # bash's $'...' (backslash escapes, `\'` included)
_ANSI_ESC = {"n": "\n", "t": "\t"}
_STDIN_MARK = "<\0"  # shell_segments' marker for a dropped stdin redirect: carries no target, so nothing follows it to consume
_REDIR_OPS = {"<", ">", ">>", "<<", "<<-", "<<<", ">&", "<&", "&>", "&>>", ">|", "<>"}


def _drop_redirects(words: list) -> list:
    """Words without redirects and their targets: `2>/dev/null` (attached), `2> /dev/null`, `> out`
    (a bare operator, with or without an fd, takes the next word); `2>&1` has no separate target."""
    kept, skip = [], False
    for w in words:
        if not skip and not _REDIRECT.match(w):
            kept.append(w)
        skip = not skip and re.sub(r"^\d+", "", w) in _REDIR_OPS
    return kept


def _stdin_redirected(words: list) -> bool:
    """An input redirect on the command (`<<< s`, `<f`, `0< f`, `<<EOF`): it, not a pipe, is the
    command's stdin. (`<(cmd)` is an operand, not stdin.)"""
    return any(w == _STDIN_MARK or re.match(r"0?<(?!\()", w) for w in words)


def stdin_shell(words: list) -> bool:
    """`bash`, `sudo bash -s`, `nohup sh`, `bash -o pipefail`: a shell that runs the commands it reads on stdin."""
    argv = unwrap(_drop_redirects(words))
    if not argv or os.path.basename(argv[0]) not in _SHELLS:
        return False
    opts, operands = _shell_args(argv)
    return not operands and not _runs_c(opts)


def stdin_script_shell(argv: list) -> bool:
    """A shell with a script operand (`bash run.sh`, `bash < f run.sh`): it runs the script, not stdin."""
    argv = unwrap(_drop_redirects(argv))
    if not argv or os.path.basename(argv[0]) not in _SHELLS:
        return False
    opts, operands = _shell_args(argv)
    return bool(operands) and not _runs_c(opts) and not any(re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", a) for a in opts)


def _shell_fed(before: str, after: str) -> bool:
    """A heredoc whose body a shell runs: `bash <<EOF`, `sudo bash <<EOF`, `cat <<EOF | sh`."""
    pipe = re.match(r"[^|;&]*\|&?\s*([^;&|()]*)", after)
    return stdin_shell(re.split(r"[;&|(]", before)[-1].split()) or bool(pipe and stdin_shell(pipe.group(1).split()))


def _shell_args(argv: list) -> tuple:
    """(options, operands) of a shell's argv: option values (`-o pipefail`, `-euo pipefail`,
    `+O extglob`, `--rcfile f`) are consumed, so operands[0] is the script, if any."""
    argv = argv[:1] + [a for a in argv[1:] if a != _STDIN_MARK]  # shell_segments' stdin-redirect marker is not an operand
    opts, i = [], 1
    while i < len(argv) and len(argv[i]) > 1 and argv[i][0] in "-+":
        a = argv[i]
        opts.append(a)
        i += 1
        if a == "--":
            break
        if a in ("--rcfile", "--init-file") or (a[1] != "-" and a[-1] in "oO"):
            i += 1
    return opts, argv[i:]


def _runs_c(opts: list) -> bool:
    """`-c`, `-ec`: the shell runs its argument, not stdin or a script."""
    return any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) for a in opts)


def _shell_head(words: list) -> bool:
    """Looser than stdin_shell, for the alarm only: a shell with any options or option values
    (`bash -o pipefail`, `bash -euo pipefail`, `bash -s -- arg`) that runs stdin: not `-c` (it
    runs its argument: `printf x | bash -c 'cat'`), and no script operand unless `-s` (a shell
    runs its script, not stdin: `printf x | bash /dev/null`; with `-s` operands are $1...)."""
    argv = unwrap(_drop_redirects(words))
    if not argv or os.path.basename(argv[0]) not in _SHELLS or _stdin_redirected(words):
        return False  # a redirect replaces the pipe as stdin: the piped text is not run
    opts, operands = _shell_args(argv)
    return not _runs_c(opts) and (not operands or any(re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", a) for a in opts))


def pipes_to_shell(text: str) -> bool:
    """Some pipe stage in the text is a shell (`| tee f | sh`, `|& bash -s`, `| bash -o pipefail`)."""
    return any(_shell_head(m.group(1).split()) for m in re.finditer(r"(?<!\|)\|(?!\|)&?\s*([^;&|()\n]*)", text))


def _maybe_fed(before: str, after: str) -> bool:
    """Looser than _shell_fed, for the text-only check: a shell head with any options
    (`bash -o pipefail <<EOF`) or a later pipe stage that is a shell (`cat <<EOF | tee x | bash`)."""
    return _shell_head(re.split(r"[;&|(]", before)[-1].split()) or pipes_to_shell(after)


def strip_bodies(command: str, loose: bool = False) -> str:
    """Drop heredoc bodies and comments OUTSIDE quotes, before quote parsing: their text
    (apostrophes, `#`, a `c --bg` line written into a file) is data, not commands. A heredoc fed
    to a shell (`bash <<EOF`, `cat <<EOF | sh`) keeps its body: those lines are commands.
    Backticks become line breaks (their content is a command).
    A `$(...)` or backtick inside "..." stays in its word (a prompt built from `"$(cat <<EOF`
    keeps its text) and its body is also appended as command lines: `"$(c --bg x)"` launches.
    A backslash-newline in code (unquoted or in "...") joins the next line, as bash deletes it;
    in a comment, '...' or a heredoc body it is text. A shell-fed body is itself stripped (its
    comments, its own heredoc bodies). loose=True (the text-only check): keep bodies _maybe_fed
    also keeps, and drop the heredoc text inside a "$(...)" (it is a quoted word's data)."""
    # cap: [closer, paren depth, text, heredoc ends] of a "$(...)" or "`...`" body being captured
    out, ends, quote, subs, cap, fed = [], [], "", [], None, []
    lines, k = command.split("\n"), 0

    def flush():  # a shell runs the body: strip it as a command of its own
        if fed and (len(fed[-1]) - len(fed[-1].rstrip("\\"))) % 2:
            fed[-1] = fed[-1][:-1]  # a `\` before the terminator joins nothing
        if fed:
            out.append(strip_bodies("\n".join(fed), loose))
        fed.clear()
    while k < len(lines):
        line, k = lines[k], k + 1
        if ends and not quote:
            if line.strip() == ends[0][0]:
                flush()
                ends.pop(0)
            elif ends[0][1]:
                fed.append(line)
            continue
        if cap is not None and cap[3]:  # a heredoc body inside the substitution: text, never a closer
            if line.strip() == cap[3][0]:
                cap[3].pop(0)
            cap[2] += line + "\n"
            if not loose:
                out.append(line)
            continue
        end, i, here, arith = None, 0, [], 0  # arith: open `((`/`$((` outside quotes on this line
        while i < len(line):
            ch = line[i]
            if ch == "\\" and quote != "'" and i + 1 == len(line) and k < len(lines):
                line, k = line[:i] + lines[k], k + 1  # a line continuation: bash deletes `\<newline>`
                continue
            if cap is not None:
                if ch == cap[0] and cap[1] == 0:
                    subs.append(cap[2])
                    cap = None
                    i += 1  # the closer is consumed: it never opens the next capture
                    continue
                m = _HEREDOC.match(line, i) if line.startswith("<<", i) and not line.startswith("<<<", i) else None
                if m:
                    cap[3].append(m.group(2))
                    cap[2] += m.group(0)
                    i = m.end()
                    continue
                if cap[0] == ")" and ch in "()":
                    cap[1] += 1 if ch == "(" else -1
                cap[2] += ch
            if quote == "'":
                quote = "" if ch == "'" else quote
            elif quote == '"':
                if ch == "\\":
                    if cap is not None and i + 1 < len(line):
                        cap[2] += line[i + 1]
                    i += 1
                elif ch == '"':
                    quote = ""
                elif cap is None and (ch == "`" or line.startswith("$(", i)):
                    cap = ["`" if ch == "`" else ")", 0, "", []]
                    i += 1 if ch == "`" else 2
                    continue
            elif ch == "$" and cap is None and line.startswith("$'", i):
                m = _ANSI_C.match(line, i)  # shlex has no $'...': rewrite it as a plain '...' word
                if m:
                    word = shlex.quote(re.sub(r"\\(.)", lambda e: _ANSI_ESC.get(e.group(1), e.group(1)), m.group(1)))
                    line = line[:i] + word + line[m.end():]
                    i += len(word)
                    continue
            elif ch in "'\"":
                quote = ch
            elif ch == "\\":
                i += 1
            elif ch == "#" and cap is None and (i == 0 or line[i - 1] in " \t;&|()"):
                end = i  # a comment: the rest of the line is text (`# don't` opens no quote)
                break
            elif cap is None and (line.startswith("((", i) or (arith and line.startswith("))", i))):
                arith += 1 if line[i] == "(" else -1  # `$((1<<n))`, `(( 1<<n ))`: a shift, not a heredoc
                i += 2
                continue
            elif line.startswith("<<", i) and not line.startswith("<<<", i) and not arith:
                m = _HEREDOC.match(line, i)
                if m:  # shell-fed or not is decided once the joined line is complete
                    here.append((m.group(2), i, m.end()))
                    i = m.end()
                    continue
            i += 1
        ends += [(d, _shell_fed(line[:a], line[b:]) or (loose and _maybe_fed(line[:a], line[b:])))
                 for d, a, b in here]
        if cap is not None:
            cap[2] += "\n"
        out.append(line[:end])
    flush()  # an unterminated shell-fed body is still commands
    if cap is not None:  # unterminated: still a command to check
        subs.append(cap[2])
    return "\n".join(out + [strip_bodies(s, loose) for s in subs]).replace("`", "\n")


def shell_segments(command: str, ops: bool = False) -> list:
    """Simple commands (argv lists) in a shell line: quotes are parsed first, so a `;` or a
    newline inside a quoted prompt never splits it. A redirect (`>f`, `2>&1`, `<<EOF`) and its
    target are dropped and the command goes on (`c >log --bg x` is one launch); a here-string
    stays as `<<<`, its word; a shell's other stdin redirect leaves a bare `<`. ops=True: (argv, the operator that ends it, '' at the end)."""
    lex = shlex.shlex(strip_bodies(command), posix=True, punctuation_chars=_OPS)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    segs, cur, toks = [], [], list(lex)
    while toks:
        tok = toks.pop(0)
        if tok in _REDIR_OPS:
            fd = cur.pop() if cur and cur[-1].isdigit() else ""  # the fd of `2>`: shlex split it off
            target = toks.pop(0) if toks and not set(toks[0]) <= set(_OPS) else ""
            if tok == "<<<":
                cur += [tok, target]
            elif tok.startswith("<") and fd in ("", "0") and (unwrap(cur) or [""])[0].split("/")[-1] in _SHELLS:
                cur.append(_STDIN_MARK)  # keep that a shell's stdin is redirected (target dropped)
        elif set(tok) <= set(_OPS):
            if cur:
                segs.append((cur, tok))
            cur = []
        else:
            cur.append(tok)
    if cur:
        segs.append((cur, ""))
    return segs if ops else [s for s, _ in segs]


def unwrap(argv: list) -> list:
    """Drop `VAR=x`, `env [-flags] VAR=x`, `nohup`, `command`, `timeout 5m`, a `--` and the like."""
    while argv:
        head = os.path.basename(argv[0])
        if re.fullmatch(r"[A-Za-z_]\w*=.*", argv[0]) or head in _WRAPPERS or argv[0] == "--":
            argv = argv[1:]
        elif head in _OPT_ARGS:  # env/nice/timeout/caffeinate...: drop their options (and option values)
            argv = argv[1:]
            while argv and (argv[0].startswith("-") or (head == "env" and "=" in argv[0])):
                if argv[0] == "--":
                    argv = argv[1:]
                    break
                argv = argv[2:] if argv[0] in _OPT_ARGS[head] else argv[1:]
            if head == "timeout":
                argv = argv[1:]  # the duration (a `--` after it goes on the next turn)
        else:
            return argv
    return argv


def bash_launches(command: str, claude_cmd: str, depth: int = 0) -> list:
    """Every (argv, prompt) `<claude> ... --bg ...` launch in a Bash command, nested shells
    included: each one is checked, so a compliant first launch never carries a second.
    (None, text): the text names a launch but shlex could not parse it, so a nested one may
    be missed; the hook alerts unless another launch is denied."""
    found = []
    try:
        segs = shell_segments(command, ops=True)
    except Exception:  # unbalanced quotes or any parse failure: a plain split, never a crash
        segs = [(s.split(), "") for s in re.split(r"&&|\|\||[;|&\n]", strip_bodies(command))]
        if names_launch(command, claude_cmd):
            found.append((None, command))
    for n, (argv, op) in enumerate(segs):
        argv = [a for a in unwrap(argv) if a != _STDIN_MARK]  # a marker is no operand (`bash -c < f 'cmd'`)
        if not argv:
            continue
        head = os.path.basename(argv[0])
        if head == "eval" and depth < 3:  # eval joins its words and runs them as a command
            found += bash_launches(" ".join(argv[1:]), claude_cmd, depth + 1)
        if head in _PRINTERS and op in ("|", "|&") and n + 1 < len(segs) and stdin_shell(segs[n + 1][0]) \
                and not _stdin_redirected(segs[n + 1][0]) and depth < 3:  # `echo 'c --bg x' | sh`: the printed text is a command
            found += bash_launches(" ".join(a for a in argv[1:] if not re.fullmatch(r"-[neE]+", a)),
                                   claude_cmd, depth + 1)
        if "<<<" in argv[:-1] and depth < 3:  # `bash <<< "c --bg x"`: a shell runs the here-string
            h = argv.index("<<<")
            if stdin_shell(argv[:h] + argv[h + 2:]):
                found += bash_launches(argv[h + 1], claude_cmd, depth + 1)
        cflag = next((i for i, a in enumerate(argv[1:], 1) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
        if head in _SHELLS and cflag is not None and depth < 3:
            i = cflag + 1 + (cflag + 1 < len(argv) and argv[cflag + 1] == "--")
            if i < len(argv):
                found += bash_launches(argv[i], claude_cmd, depth + 1)
        if head in {"claude", claude_cmd} and _BG & set(argv):
            found.append((argv, "\n".join(argv)))  # one argv word per line: the prompt word starts a line
    return found


# constant: one alert per 6 h, not per command
UNPARSED_LAUNCH = "a claude --bg launch the gate could not parse"
TEXT_ONLY_NOTE = ("rep-kit gate: this Bash text names `claude` and `--bg`, but the gate could not read a launch "
                  "here (a quoted word, a comment, a file body, or a runner such as ssh, tmux or python3 -c), "
                  "so it was not checked. If it was meant as a launch, run it as a "
                  "plain `claude --bg --model M --effort E \"Kind: ...\"` command.")


def names_launch(command: str, claude_cmd: str) -> bool:
    """The text holds the claude word and `--bg`/`--background` anywhere: in a string, a heredoc
    body or a comment too. On raw text it only picks the note; code_names_launch picks the alarm."""
    return _names_claude(command, claude_cmd) and bool(re.search(r"(?<![\w-])--b(?:g|ackground)(?![\w-])", command))


def _names_claude(text: str, claude_cmd: str) -> bool:
    names = "|".join(re.escape(n) for n in {"claude", os.path.basename(claude_cmd)} if n)
    return bool(re.search(rf"(?<![\w.-])(?:{names})(?![\w.-])", text))


def _unquoted(text: str) -> str:
    """The text with every quoted string blanked ('...', "...", $'...')."""
    out, quote, i = [], "", 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote != "'":
                i += 1
            elif ch == quote[-1]:
                quote = ""
                out.append(" ")
        elif ch in "'\"":
            quote = "$'" if ch == "'" and i and text[i - 1] == "$" else ch
        elif ch == "\\":
            out.append(text[i:i + 2])
            i += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def code_names_launch(command: str, claude_cmd: str) -> bool:
    """names_launch on the code a shell would run: quoted words, comments, heredoc bodies no
    shell reads (_maybe_fed) and echo/printf arguments are text. `C=claude; $C --bg` is code."""
    code = _unquoted(strip_bodies(command, loose=True))
    # one simple command at a time (`claude --help | grep -- --bg` is two); `2>&1`, `&>` stay inside
    keep = [seg for seg in re.split(r"(?<![<>])&(?!>)|[;|\n()]", code)
            if not (unwrap(seg.split()) and os.path.basename(unwrap(seg.split())[0]) in _PRINTERS)]
    if any(names_launch(seg, claude_cmd) for seg in keep):
        return True
    # a name set in one command and run in another (`C=claude; xargs $C --bg`, an alias, a function)
    bare = re.sub(r"\d*(?:&?>>?|<(?!\())&?\s*[^\s;&|()]+", " ", code)  # `> $LOG` names no command
    return bool(re.search(r"\$|\balias\b|\bfunction\b|\(\s*\)", bare)) and names_launch(" ".join(keep), claude_cmd)


def unparsed_launch(command: str, claude_cmd: str) -> bool:
    """Backstop when bash_launches found nothing: the code (not a quoted word or a data body)
    names a launch (code_names_launch), a simple command holds the claude word and, after it,
    `--bg` as separate words (`xargs c'laude' --bg`, a wrapper the parser does not know), or a
    shell or eval gets both words (`bash -c '$C --bg'`). Fails open, loudly: never a deny.
    Text-only mentions are not this: cmd_pretool logs them `unparsed` with a short note."""
    if code_names_launch(command, claude_cmd) or (pipes_to_shell(command) and names_launch(command, claude_cmd)):
        return True  # piped into a shell, a quoted word or printed text may be the command
    try:
        segs = shell_segments(command)
    except Exception:  # noqa: BLE001
        segs = [s.split() for s in re.split(r"[;|&\n]", strip_bodies(command))]
    if names_launch(command, claude_cmd) and any(_indirect(unwrap(a), command, claude_cmd) for a in segs):
        return True
    for argv in segs:
        argv = unwrap(argv)
        if not argv or os.path.basename(argv[0]) in _PRINTERS:
            continue
        at = next((i for i, a in enumerate(argv) if os.path.basename(a) in {"claude", claude_cmd}), None)
        if at is not None and _BG & set(argv[at + 1:]):
            return True
        words = argv[1:]
        if "<<<" in argv[:-1] and stdin_script_shell(argv):  # a script operand: the here-string is its stdin data
            h = argv.index("<<<")
            words = argv[1:h] + argv[h + 2:]
        if os.path.basename(argv[0]) in _SHELLS | {"eval"} and names_launch(" ".join(words), claude_cmd):
            return True
    return False


def _indirect(argv: list, command: str, claude_cmd: str) -> bool:
    """A command whose launch the text hides: the command word is an expansion (`$C`, `"$C"`,
    `${C}`, `$(...)`; a backtick's output, split off by strip_bodies, leaves a `-` word first),
    `eval` or the claude word with an expanded argument (`eval "$CMD"`, `claude $FLAGS`), or a
    run of a file this same command wrote (`cat > f.sh <<EOF ... bash f.sh`, `> run.sh && ./run.sh`)."""
    if not argv:
        return False
    head = os.path.basename(argv[0])
    if re.match(r"['\"]?\$", argv[0]):
        return _var_launch(argv, command, claude_cmd)
    if argv[0].startswith("-") and _BG & set(argv):
        return True
    if head in {"eval", "claude", claude_cmd} and any("$" in a for a in argv[1:]):
        return True
    if head in _SHELLS | {"source", "."}:
        opts, operands = _shell_args(argv)
        if _runs_c(opts) or any(re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", a) for a in opts):
            return False  # -c: the string runs; -s: operands are $1..., not a script
        ran = operands[0] if operands else ""
    else:
        ran = argv[0] if "/" in argv[0] else ""
    # a quoted word is consumed whole (a printed `> /dev/null` is text); a redirect target is not
    written = [m.group(1) or m.group(2) or m.group(3) for m in re.finditer(
        r"""'[^']*'|"(?:\\.|[^"\\])*"|(?:>>?\|?|\btee(?:\s+-\w+)*)\s*(?:"([^"]+)"|'([^']+)'|([^\s'";&|<>()]+))""",
        strip_bodies(command)) if m.group(1) or m.group(2) or m.group(3)]  # a quoted target is one word
    return bool(ran) and os.path.normpath(ran) in {os.path.normpath(w) for w in written}


_DECLARERS = {"export", "declare", "local", "readonly", "typeset", "env"}


def _assigned(command: str, var: str, before: list = None) -> list:
    """Values `var` is assigned in the code of the command: a leading `VAR=x` word of a simple
    command (also after export/declare, not `env` or a `VAR=x cmd` prefix: those set it for that command only). A fake `VAR=x` inside a quoted argument, a comment or a
    heredoc body is text. An empty value (a backtick value) is unknown: the caller alerts."""
    try:
        segs = shell_segments(command)
    except Exception:  # noqa: BLE001  shortcut: unparsed text, the raw regex (loud on a fake), until a real parse
        return re.findall(rf"(?<![\w$]){var}=(\"[^\"]*\"|'[^']*'|[^\s;&|]*)", command)
    values = []
    for argv in segs:
        if before is not None and unwrap(argv) == before:
            break  # only assignments that precede the invocation bind it
        found, declared, ran = [], False, False
        for w in argv:
            m = re.fullmatch(rf"{var}=(.*)", w, re.S)
            if m:
                found.append(m.group(1))
            elif re.fullmatch(r"[A-Za-z_]\w*=.*", w) or w.startswith("-"):
                continue
            elif os.path.basename(w) in _DECLARERS - {"env"}:
                declared = True  # export/declare/local...: the assignment stays in the shell
            else:
                ran = True  # a command (`env C=x true`, `C=x true`): the assignment is its own, not ours
                break
        if declared or not ran:
            values += found
    return values


def _var_launch(argv: list, command: str, claude_cmd: str) -> bool:
    """`$X ...` as the command word: a launch when X's assignment here names claude or is itself
    an expansion, when X is not assigned here (set outside: unknown), or when the arguments hold
    the claude word then `--bg` (`X=nohup; $X claude --bg`). `GREP=grep; "$GREP" 'claude --bg' f`
    is not: its mention is a quoted argument, left to the text-only note."""
    var = re.match(r"['\"]?\$\{?([A-Za-z_]\w*)\}?['\"]?$", argv[0])
    if not var:  # `$(...)`, `${C:-x}`, `$1`: the word it runs is not in the text
        return True
    values = _assigned(command, var.group(1), argv)
    if not values or any(not v or _names_claude(v, claude_cmd) or re.search(r"[$`]", v) for v in values):
        return True
    at = next((i for i, a in enumerate(argv) if os.path.basename(a) in {"claude", claude_cmd}), None)
    return at is not None and bool(_BG & set(argv[at + 1:]))


def flag_values(argv: list, name: str) -> list:
    """Values of option `name`: `name V`, `name=V`, and for a short option also attached `-XV`."""
    short = len(name) == 2 and name[0] == "-" and name[1] != "-"
    return [argv[i + 1] if a == name else a.split("=", 1)[1] if a.startswith(name + "=") else a[2:]
            for i, a in enumerate(argv)
            if (a == name and i + 1 < len(argv)) or a.startswith(name + "=") or (short and a.startswith(name) and len(a) > 2)]


def csv_flag_values(argv: list, name: str) -> list:
    """Like flag_values for gh's string-slice options (--repo, --owner): each value may itself be
    comma-separated (`--repo org/a,org/b` is the same as repeating the flag)."""
    return [p.strip() for v in flag_values(argv, name) for p in v.split(",") if p.strip()]


def flag(argv: list, name: str) -> str:
    values = flag_values(argv, name)
    return values[0] if values else ""


def is_manager(room: Path, data: dict) -> bool:
    """The payload is the manager session's own call (never a subagent's). Raises when the
    room exists but its session file cannot be read: that is a gate error, not 'not the manager'."""
    if "agent_id" in data or not room.is_dir():
        return False
    if hook is None:  # sibling script missing: read the id plainly, still never through a link
        p = room / "manager.session"
        recorded = "" if p.is_symlink() or not p.is_file() else p.read_text(encoding="ascii").strip()
    else:
        r = hook.Room(room)
        try:
            recorded, bad = hook.read_recorded(r)
        finally:
            r.close()
        if bad:
            raise GateInternal("manager.session is unreadable or not a session id")
    return bool(recorded) and recorded == str(data.get("session_id", ""))


def deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}), flush=True)


def _utc_stamp() -> str:
    """Now as `YYYY-MM-DD HH:MM` UTC, without the sibling hook (the crash path must not need it)."""
    try:
        return stamp(now_utc())
    except Exception:  # noqa: BLE001
        return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def log_line(room: Path, *cells: str) -> None:
    try:  # after the decision is printed: a broken log never loses a deny
        append(room, "launch.log", "\t".join((_utc_stamp(),) + cells) + "\n")
    except BaseException:
        pass


CRASH_REALERT = dt.timedelta(hours=6)  # one board row + one letter per distinct error per window


def _quiet(fn, *a):
    try:
        return fn(*a)
    except BaseException:  # noqa: BLE001 — every alert channel is best effort, alone
        return None


def _board_row(room: Path, text: str) -> bool:
    """Insert a 🔴 row under the board's OPEN ASKS table, keeping the file's mtime (close reads
    the mtime as proof the manager wrote the board; an alert is not that proof)."""
    with room_lock(room, "board.lock", wait=3.0):  # same lock as plan_ledger.write_lane: one writer at a time
        return _board_row_locked(room, text)


def _board_row_locked(room: Path, text: str) -> bool:
    p = room / "STATE.md"
    if p.is_symlink() or not p.is_file():
        return False
    st = p.stat()
    lines = p.read_text(encoding="utf-8").splitlines()
    at = next((i for i, ln in enumerate(lines) if ln.startswith("## 🔴")), None)
    if at is None:
        lines += ["", "## 🔴 OPEN ASKS FOR THE OWNER", "| id | ask | opened | age | waiting on | for task |",
                  "|---|---|---|---|---|---|"]
        at = len(lines) - 3
    sep = next((i for i in range(at + 1, len(lines)) if lines[i].lstrip().startswith("|-")
                or lines[i].lstrip().startswith("| -")), None)
    if sep is None:
        return False
    lines.insert(sep + 1, f"| GATE | {cell(text)} | {_utc_stamp()} | 0 | manager | rep-kit gate |")
    tmp = room / f"STATE.md.{os.getpid()}.tmp"
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    os.utime(p, (st.st_atime, st.st_mtime))
    return True


def _letter(room: Path, text: str) -> bool:
    """One letter to the manager itself, detached (a slow mailbox never holds the tool call).
    True once the send started (its outcome is not awaited)."""
    watch = json.loads((room / "watch.json").read_text(encoding="utf-8"))
    mb, me = mailbox_py(watch), watch.get("agent_id", "")
    if not mb or not me:
        return False
    subprocess.Popen([sys.executable, mb, "send", "--as", me, "--to", me,
                      "--subject", "rep-kit launch gate crashed (call allowed unchecked)", "--body", text],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return True


def gate_crash(room: Path, data: dict, what: str, exc: BaseException) -> int:
    """Fail OPEN, loudly: no permission decision (the normal permission flow runs), plus every
    alert channel, each on its own so one broken channel never silences the others."""
    err = f"{type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
    msg = (f"rep-kit launch gate ERROR on {what}: {err}. The call was ALLOWED UNCHECKED. "
           f"Fix the room now: {ctl_cmd('doctor', '--room', room)}")
    sys.stderr.write(msg + "\n")
    _quiet(lambda: print(json.dumps({"systemMessage": msg, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "additionalContext": msg}}), flush=True))
    sid = str(data.get("session_id", "")) if isinstance(data, dict) else ""
    _quiet(append, room, "hook.log",
           f"{dt.datetime.now(dt.timezone.utc).isoformat()}\tpretool\t{sid}\terror:gate-crash {err}\n")
    log_line(room, "crash", what, err)
    key = f"{type(exc).__name__}:{str(exc)[:80]}"
    try:
        seen = json.loads(read(room, "gate-crash.json") or "{}")
        last = seen.get(key)
        fresh = not last or dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last) >= CRASH_REALERT
    except BaseException:  # noqa: BLE001
        seen, fresh = {}, True
    if fresh:
        row = _quiet(_board_row, room, f"🔴 launch gate crashed ({err}); calls run unchecked until fixed: run doctor")
        letter = _quiet(_letter, room, msg)
        if row or letter:  # nothing delivered: the next crash tries again
            seen[key] = dt.datetime.now(dt.timezone.utc).isoformat()
            _quiet(write_atomic, room, "gate-crash.json", json.dumps(seen))
    return 0


def recent_crashes(room: Path, now: dt.datetime, hours: int = 24) -> list:
    """launch.log `crash` lines in the last `hours` (newest last)."""
    since = stamp(now - dt.timedelta(hours=hours))
    return [ln for ln in read(room, "launch.log").splitlines()
            if "\tcrash\t" in ln and ln[:16] >= since]


_WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
# Options that take their value as the next word: git's global options, gh's -R/--repo.
_VALUE_OPTS = {"git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"},
               "gh": {"-R", "--repo"}}


def positionals(argv: list) -> list:
    """argv[1:] without options and without the values of the options in _VALUE_OPTS, so
    `git -c k=v -C /repo push` gives [push, ...]: the subcommand comes first."""
    takes, out, skip = _VALUE_OPTS.get(os.path.basename(argv[0]), set()), [], False
    for a in argv[1:]:
        if skip:
            skip = False
        elif a in takes:
            skip = True
        elif not a.startswith("-"):
            out.append(a)
    return out


def _routine_violations(command: str, depth: int = 0) -> list:
    try:
        segs = shell_segments(command)
    except Exception:  # noqa: BLE001 — unparsable: fall back to a plain split
        segs = [s.split() for s in re.split(r"[;|&\n]", command)]
    out = []
    for argv in segs:
        argv = unwrap(argv)
        if len(argv) < 2:
            continue
        head, rest = os.path.basename(argv[0]), positionals(argv)
        if depth < 3:  # nested shell text: `bash -c '...'`, `eval ...`, `bash <<< '...'` run as commands too
            cflag = next((i for i, a in enumerate(argv[1:], 1) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
            if head == "eval":
                out += _routine_violations(" ".join(argv[1:]), depth + 1)
            elif head in _SHELLS and cflag is not None:
                i = cflag + 1 + (cflag + 1 < len(argv) and argv[cflag + 1] == "--")
                if i < len(argv):
                    out += _routine_violations(argv[i], depth + 1)
            elif head in _SHELLS and "<<<" in argv[:-1]:
                out += _routine_violations(argv[argv.index("<<<") + 1], depth + 1)
        if head == "git" and rest[:1] == ["push"]:
            out.append("`git push`")
        elif head == "gh" and rest[:1] == ["pr"] and rest[1:2] and rest[1] in ("merge", "comment", "review"):
            out.append(f"`gh pr {rest[1]}`")
        elif head == "gh" and rest[:1] == ["api"]:
            methods = {m.upper() for m in flag_values(argv, "-X") + flag_values(argv, "--method")}
            # gh api turns into a POST when any field/body flag is given and no method is.
            fields = any(a.split("=", 1)[0] in ("-f", "-F", "--field", "--raw-field", "--input")
                         or (a.startswith(("-f", "-F")) and not a.startswith("--")) for a in argv[1:])
            if not methods and fields:
                methods = {"POST"}
            if methods & _WRITE_METHODS:
                out.append(f"`gh api -X {'/'.join(sorted(methods & _WRITE_METHODS))}`")
    return out


def routine_blocked(room: Path, command: str) -> list:
    """While a routine is open (sweep.pending.json has `routine`), the never-list is code: deny
    `gh pr merge|comment|review`, `git push` and a writing `gh api` (-X/--method POST|PATCH|PUT|DELETE,
    or field flags -f/-F/--field/--raw-field/--input with no explicit method: an implicit POST).
    Routines are report-only. MCP sends are not gated here (a new matcher: slice B)."""
    raw = read(room, "sweep.pending.json")
    if '"routine"' not in raw:
        return []
    try:
        routine = json.loads(raw).get("routine")
    except ValueError:
        return []
    if not routine:
        return []
    out = _routine_violations(command)
    return [f"{v} while routine `{routine}` is open (routines are report-only: merges, pushes and "
            "posts wait for an ordinary firing and the dev's go)" for v in out]


def cmd_pretool(args) -> int:
    """Gates the manager session only. A rule violation denies; anything else that goes wrong
    allows the call and alerts (gate_crash): a gate bug must never stall the manager."""
    room = Path(args.room)
    data, what = {}, "PreToolUse"
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            raise ValueError("hook input is not a JSON object")
        tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
        if tool not in ("Agent", "Task", "Bash", "ScheduleWakeup"):
            return 0  # before is_manager: a bad manager.session alerts on gated calls only
        if not is_manager(room, data):
            return 0
        what = tool
        if not isinstance(ti, dict):
            raise ValueError(f"tool_input is {type(ti).__name__}, not an object")
        if _HOOK_ERROR is not None:
            raise RuntimeError(f"manager_hook.py did not load ({_HOOK_ERROR})")
        problems = []
        if tool in ("Agent", "Task"):
            problems = launch_problems(room, str(ti.get("prompt", "")), str(ti.get("model") or ""),
                                       str(ti.get("effort") or ""),
                                       fork=ti.get("subagent_type") == "fork")
        elif tool == "Bash" and routine_blocked(room, str(ti.get("command", ""))):
            what = "Bash during a routine"
            problems = routine_blocked(room, str(ti.get("command", "")))
        elif tool == "Bash":
            found = bash_launches(str(ti.get("command", "")), args.claude_cmd)
            internal = GateInternal(UNPARSED_LAUNCH) if any(a is None for a, _ in found) else None
            found = [f for f in found if f[0] is not None]
            if not found:
                if internal or unparsed_launch(str(ti.get("command", "")), args.claude_cmd):
                    what = "claude --bg"
                    raise GateInternal(UNPARSED_LAUNCH)  # fail open, loudly: never a silent miss
                if names_launch(str(ti.get("command", "")), args.claude_cmd):  # prose, not a crash
                    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                             "additionalContext": TEXT_ONLY_NOTE}}), flush=True)
                    log_line(room, "unparsed", "claude --bg", "text names claude --bg; no launch read")
                return 0
            what = "claude --bg" if len(found) == 1 else f"{len(found)} claude --bg launches"
            for n, (argv, text) in enumerate(found, 1):
                tag = f"launch {n}: " if len(found) > 1 else ""
                problems += [f"{tag}`{n}` given twice with different values (the gate cannot tell which runs)"
                             for n in ("--model", "--effort") if len(set(flag_values(argv, n))) > 1]
                try:
                    problems += [tag + p for p in launch_problems(room, text, flag(argv, "--model"),
                                                                  flag(argv, "--effort"))]
                except (Exception, SystemExit) as exc:  # noqa: BLE001 — deny on any violation; crash only when none
                    internal = internal or exc
            if internal is not None and not problems:
                raise internal
        else:
            p = str(ti.get("prompt", "")).strip()
            if p.startswith("/"):
                problems.append("a wakeup prompt that starts with `/` re-injects a whole skill; use "
                                "the lean prompt `manager_ctl.py close` printed")
            if len(p) > WAKE_PROMPT_MAX:
                problems.append(f"the wakeup prompt is {len(p)} chars (max {WAKE_PROMPT_MAX})")
    except BaseException as exc:  # noqa: BLE001 — SystemExit from a refused room file included
        return gate_crash(room, data, what, exc)
    if problems:
        deny(f"rep-kit refused this {what}: missing or wrong: " + "; ".join(problems) +
             ". Rule: model-routing.md in the team room; see references/manager-loop.md.")
        log_line(room, "deny", what, "; ".join(problems))
    else:
        log_line(room, "allow", what, str(ti.get("model") or "") + resolved_note(room, ti))
    return 0


def resolved_note(room: Path, ti: dict) -> str:
    """` kind=<row>` for an Agent launch whose Kind line was an alias; '' otherwise or on any error."""
    try:
        m = _KIND.search(str(ti.get("prompt", "")))
        if not m:
            return ""
        key, row = resolve_kind(routing_table(room), m.group(1))
        return f" kind={key}" if row and key != m.group(1).lower() else ""
    except (Exception, SystemExit):  # noqa: BLE001 — a log detail never costs a launch
        return ""


def cmd_launch_check(args) -> int:
    text = Path(args.brief).read_text(encoding="utf-8")
    try:
        problems = launch_problems(Path(args.room), text, args.model or "", args.effort or "", from_text=True)
    except GateInternal as exc:  # a manual check refuses; only the live hook fails open
        problems = [str(exc)]
    for p in problems:
        print(f"refused: {p}", file=sys.stderr)
    return 2 if problems else 0


# ---------------------------------------------------------------- ledger
def ledger_rows(room: Path) -> list:
    """[(time, trigger, tokens{id: int|None}, items)] from the ledger table, newest first."""
    rows = []
    for line in ledger_table(read(room, "sweeps.md"))[1]:
        m = _ROW_TIME.match(line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        try:
            when = hook._parse_time(f"{m.group(1)} {m.group(2)}")
        except ValueError:
            continue
        tokens = {k: (int(v) if v.isdigit() else None) for k, v in _TOKEN.findall(cells[3] if len(cells) > 3 else "")}
        rows.append((when, cells[1] if len(cells) > 1 else "", tokens, cells[4] if len(cells) > 4 else ""))
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


def ledger_table(text: str):
    """(index of the ledger table's separator line, its row lines) — the FIRST table whose
    header starts with `| when`; never the watched-threads table below it."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _LEDGER_HEAD.match(line) and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            return i + 1, lines[i + 2:j]
    return None, []


def misfiled_rows(text: str) -> list:
    """Line indexes of ledger-shaped rows (a UTC time in the first cell) that sit OUTSIDE the
    ledger table, e.g. typed under `## Watched threads`. The scripts never see them, so the
    cutoff would fall back up to a week."""
    sep, rows = ledger_table(text)
    inside = set(range(sep + 1, sep + 1 + len(rows))) if sep is not None else set()
    return [i for i, ln in enumerate(text.splitlines()) if i not in inside and _ROW_TIME.match(ln)]


def insert_row(room: Path, row: str) -> None:
    """Insert under the ledger table's header, found by its `| when` header line, never by a
    line number; under the ledger lock so two writers never drop each other's row."""
    with room_lock(room, "ledger.lock", wait=10):
        text = read(room, "sweeps.md")
        sep, _ = ledger_table(text)
        if sep is None:
            raise SystemExit(f"refused: no ledger table (`| when ...`) in {room}/sweeps.md; copy the seed")
        lines = text.splitlines()
        lines.insert(sep + 1, row)
        write_atomic(room, "sweeps.md", "\n".join(lines) + "\n")


def fix_ledger(room: Path) -> int:
    """Move misfiled rows into the ledger table; the table's rows are re-sorted newest first
    (rows without a time, like the seed's `<date>` row, stay at the bottom)."""
    with room_lock(room, "ledger.lock", wait=10):
        text = read(room, "sweeps.md")
        bad = misfiled_rows(text)
        sep, rows = ledger_table(text)
        if not bad or sep is None:
            return 0
        lines = text.splitlines()
        moved = [lines[i] for i in bad]

        def key(ln):
            m = _ROW_TIME.match(ln)
            return f"{m.group(1)} {m.group(2)}" if m else ""
        table = sorted(rows + moved, key=key, reverse=True)
        keep = [ln for i, ln in enumerate(lines) if i not in set(bad)
                and not (sep < i <= sep + len(rows))]
        at = sep + 1 - sum(1 for i in bad if i <= sep)
        write_atomic(room, "sweeps.md", "\n".join(keep[:at] + table + keep[at:]) + "\n")
        return len(bad)


def cell(text: str) -> str:
    return " ".join(str(text).replace("|", "/").split())


def cutoff(room: Path, now: dt.datetime, sid: str = "") -> dt.datetime:
    """Where source `sid` reads from: the start of the newest sweep where it SUCCEEDED, so a
    window it missed (timeout, error, skipped) is read next time. A source no row names yet
    (new source, or an older ledger without tokens) starts at the newest sweep; with no
    sweep at all, or one that never succeeded, 7 days back."""
    # A FAILED routine row proves nothing was read: it never advances a cutoff.
    rows = [r for r in ledger_rows(room) if not r[1].lower().startswith("manual") and "FAILED(" not in r[1]]
    week = now - dt.timedelta(days=7)
    if sid and any(sid in r[2] for r in rows):
        return next((r[0] for r in rows if isinstance(r[2].get(sid), int)), week)
    return rows[0][0] if rows else week


# ---------------------------------------------------------------- calendar + cadence
def tzinfo(name: str):
    if not name or name == "local":
        return None  # astimezone(None): the system zone's rules AT that instant (DST-correct)
    from zoneinfo import ZoneInfo
    return ZoneInfo(name)


def to_local(cal: dict, t: dt.datetime) -> dt.datetime:
    return t.astimezone(tzinfo(cal.get("tz", "local")))


def workdays(spec) -> set:
    if isinstance(spec, list):
        return {d[:3].lower() for d in spec}
    a, _, b = spec.lower().partition("-")
    if not b:
        return {a[:3]}
    i, j = _DAYS.index(a[:3]), _DAYS.index(b[:3])
    return {_DAYS[(i + k) % 7] for k in range((j - i) % 7 + 1)}


def in_hours(cal: dict, t: dt.datetime) -> bool:
    """Inside the work calendar. Hours that end at or before they start (`22:00-06:00`) cross
    midnight: the early-morning part belongs to the day the shift started."""
    local = to_local(cal, t)
    start, _, end = cal.get("hours", "09:00-18:00").partition("-")
    hm, days = local.strftime("%H:%M"), workdays(cal.get("days", "mon-fri"))
    today, yesterday = _DAYS[local.weekday()], _DAYS[(local.weekday() - 1) % 7]
    if start < end:
        return today in days and start <= hm < end
    return (today in days and hm >= start) or (yesterday in days and hm < end)


def until_hours(cal: dict, t: dt.datetime) -> int:
    """Seconds until the calendar's next work period starts (0 when inside one)."""
    step = dt.timedelta(minutes=1)  # 08:50 wakes at 09:00, not 09:05
    for k in range(60 * 24 * 8):
        if in_hours(cal, t + k * step):
            return int((k * step).total_seconds())
    return WAKE_MAX


def events(tokens: dict) -> int:
    return tokens.get("events") or 0


def busy_hours(rows: list, cal: dict, now: dt.datetime) -> set:
    """Local hours where the ledger saw events on 2+ distinct days in the last LEARN_DAYS."""
    seen = {}
    for when, trigger, tokens, _ in rows:
        if now - when > dt.timedelta(days=LEARN_DAYS) or not events(tokens):
            continue
        local = to_local(cal, when)
        seen.setdefault(local.hour, set()).add(local.date())
    return {h for h, days in seen.items() if len(days) >= 2}


def band(room: Path, watch: dict, now: dt.datetime, events_now: int = 0, hot: str = ""):
    """(band, delay seconds, reason). Outside the work calendar the band is always the dead band
    and STOP (delay None: arm no wakeup, not even one for the next work start): idle is idle.
    The dev's next message or an event (Monitor line, doorbell, worker notification) starts the
    next firing. `calendar.overnight` is deprecated and ignored."""
    cal, bands = watch.get("calendar", {}), watch.get("bands", {})
    rows = [r for r in ledger_rows(room) if not r[1].lower().startswith("manual")]
    since_event = next((i for i, r in enumerate(rows) if events(r[2])), len(rows))
    if events_now:
        since_event = 0
    else:
        since_event += 1
    working = in_hours(cal, now)
    if not working:
        until = until_hours(cal, now)
        return "dead", None, (f"outside the work calendar; next work start in {until // 3600}h "
                              f"{until % 3600 // 60:02d}m; no wakeup is armed after hours")
    if hot or events_now:
        name, why = "tight", hot or f"{events_now} new event(s) this sweep"
    elif since_event <= 2:
        name, why = "tight", "events in the last 2 sweeps"
    elif since_event <= 6:
        name, why = "normal", f"{since_event} empty sweeps"
    else:
        name, why = "quiet", f"{since_event} empty sweeps"
    delay = int(bands.get(name, 1800))
    delay = max(WAKE_MIN, min(WAKE_MAX, delay))
    return name, delay, why


def retro_due(room: Path, now: dt.datetime) -> bool:
    found = _RETRO.findall(read(room, "retro.md"))
    last = max((hook._parse_time(t) for t in found), default=None)
    return last is None or now - last >= dt.timedelta(hours=24)


def ctl_cmd(*args) -> str:
    """A printed manager_ctl.py command line, shell-quoted (a path may hold spaces)."""
    return shlex.join(["python3", str(_HERE / "manager_ctl.py"), *map(str, args)])


def wake_prompt(room: Path, watch: dict) -> str:
    return (f"{watch.get('agent_id', 'manager')} watch firing: run `{ctl_cmd('sweep', '--room', room)}` "
            "and act on its output. Do not reload the skill.")


def print_next(room: Path, watch: dict, now: dt.datetime, events_now: int = 0, hot: str = "",
               nxt=None) -> None:
    name, delay, why = nxt or band(room, watch, now, events_now, hot)
    due = routine_due(room, watch, now) if routines_cfg(watch) else ""
    if delay is None and due == "eod":  # STOP only once the shift's eod row exists
        print(f"next: band={name} ROUTINE DUE: eod ({why}): run it now: "
              f"`{ctl_cmd('sweep', '--room', room, '--routine', 'eod')}` (references/routines.md)")
    elif delay is None:
        print(f"next: band={name} STOP ({why})")
        print("arm NO ScheduleWakeup: the watch stops here. An event (a Monitor line, a doorbell, "
              "a worker notification) or the dev's next message starts a firing")
    else:
        print(f"next: band={name} delay={delay}s ({why})")
        print(f"wakeup prompt: {wake_prompt(room, watch)}")
        if due in ("morning", "anchor", "eod"):
            print(routine_line(room, watch, now))
    if retro_due(room, now):
        print(f"RETRO DUE: {ctl_cmd('retro', '--room', room)}")


# ---------------------------------------------------------------- source map
def source_stats(room: Path, now: dt.datetime) -> dict:
    """{id: (rows seen, rows with events)} over the last LEARN_DAYS."""
    stats = {}
    for when, trigger, tokens, _ in ledger_rows(room):
        if now - when > dt.timedelta(days=LEARN_DAYS):
            continue
        for k, v in tokens.items():
            if k == "events" or v is None:  # a failed read says nothing about the source
                continue
            seen, hits = stats.get(k, (0, 0))
            stats[k] = (seen + 1, hits + (1 if v else 0))
    return stats


def cold(stats: dict, sid: str) -> bool:
    seen, hits = stats.get(sid, (0, 0))
    return seen >= COLD_MIN_ROWS and hits == 0


def cmd_sources(args) -> int:
    room, now = Path(args.room), now_utc()
    stats = source_stats(room, now)
    for src in load_watch(room).get("sources", []):
        seen, hits = stats.get(src["id"], (0, 0))
        label = "cold" if cold(stats, src["id"]) else ("hot" if hits else "new")
        print(f"{src['id']}: {hits}/{seen} sweeps with events in {LEARN_DAYS}d · {label}")
    hours = sorted(busy_hours(ledger_rows(room), load_watch(room).get("calendar", {}), now))
    print(f"learned busy hours (local): {hours or 'none yet'}")
    return 0


# ---------------------------------------------------------------- sweep / close / note
def config_path(pattern: str) -> str:
    """Expand `~`, reading a leading `~/.claude/` as $CLAUDE_CONFIG_DIR when that is set (Claude
    Code then keeps its plugins there)."""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg and pattern.startswith("~/.claude/"):
        pattern = os.path.join(cfg, pattern[len("~/.claude/"):])
    return os.path.expanduser(pattern)


def mailbox_py(watch: dict) -> str:
    hits = sorted(glob.glob(config_path(watch.get("mailbox_glob", ""))),
                  key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p)])
    return hits[-1] if hits else ""


def count_of(out: str, how: str) -> int:
    """`lines`; `json` (a list, or a dict's messages/inbox/items list); or `json:a+b`, the sum
    of those keys (a number as is, a list by its length) — e.g. the mailbox's
    `json:new_messages+sent_updates`, never the whole inbox."""
    if how == "lines":
        return sum(1 for ln in out.splitlines() if ln.strip())
    data = json.loads(out or "[]")
    if how.startswith("json:"):
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        # A key may be absent (mailbox.py leaves out an empty sent_updates), but not all of them:
        # `{"error": ...}` or a renamed key is UNVERIFIED, never a silent 0.
        keys = how[5:].split("+")
        if not any(k in data for k in keys):
            raise ValueError(f"none of {', '.join(keys)} in the output")
        total = 0
        for k in keys:
            v = data.get(k, 0)
            if isinstance(v, bool) or not isinstance(v, (int, list)):
                raise ValueError(f"{k} is {type(v).__name__}, not a number or a list")
            total += v if isinstance(v, int) else len(v)
        return total
    if isinstance(data, dict):
        lists = [v for k, v in data.items() if k in ("messages", "inbox", "items") and isinstance(v, list)]
        if not lists:
            raise ValueError("a JSON object without a messages, inbox or items list")
        data = lists[0]
    if not isinstance(data, list):  # null, a number, a string: not a count
        raise ValueError(f"expected a JSON list, got {type(data).__name__}")
    return len(data)


def run_source(src: dict, since: str, watch: dict, room: Path) -> dict:
    try:
        return _run_source(src, since, watch, room)
    except Exception as exc:  # noqa: BLE001 — one bad source is UNVERIFIED, the others complete
        return {"status": "error", "note": f"{type(exc).__name__}: {str(exc)[:160]}"}


def out_name(sid: str) -> str:
    return "sweep-out." + re.sub(r"[^A-Za-z0-9_.-]", "_", sid) + ".txt"


def lane_scoped(argv: list, out: str) -> str:
    """A `gh search prs --repo R ...` result keeps only PRs whose repository is one of the --repo
    values: an out-of-lane PR is never a band event (2 foreign PRs pinned the band tight at night).
    Any other command, or output that is not a PR list, passes through unchanged."""
    if argv[:3] != ["gh", "search", "prs"]:
        return out
    repos = {v.lower() for v in csv_flag_values(argv, "--repo")}
    if not repos:
        return out
    try:
        data = json.loads(out or "[]")
    except ValueError:
        return out
    if not isinstance(data, list):
        return out
    kept = [pr for pr in data
            if not (isinstance(pr, dict) and isinstance(pr.get("repository"), dict))
            or str(pr["repository"].get("nameWithOwner", "")).lower() in repos]
    return json.dumps(kept, indent=1) if len(kept) != len(data) else out


def _run_source(src: dict, since: str, watch: dict, room: Path) -> dict:
    argv = [a.replace("{since}", since).replace("{skill}", str(_HERE.parent)).replace("{room}", str(room))
            for a in src["argv"]]
    if "{mailbox}" in " ".join(argv):
        mb = mailbox_py(watch)
        if not mb:
            if src.get("optional"):  # e.g. a Slack-bus manager without a mailbox
                return {"status": "skipped", "note": "no mailbox installed"}
            return {"status": "error", "note": "mailbox.py not found (mailbox_glob)"}
        argv = [a.replace("{mailbox}", mb) for a in argv]
    timeout = int(src.get("timeout", 60))
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "note": f"no answer in {timeout}s"}
    except OSError as exc:
        return {"status": "error", "note": str(exc)[:200]}
    if proc.returncode != 0:
        return {"status": "error", "note": (proc.stderr or proc.stdout).strip()[:200]}
    stdout = lane_scoped(argv, proc.stdout)
    try:
        n = count_of(stdout, src.get("count", "json"))
    except ValueError as exc:
        return {"status": "error", "note": f"unparseable output ({str(exc)[:120]})"}
    out, how = stdout.strip(), src.get("count", "json")
    if how.startswith("json:"):  # the counted keys first: one-shot data (mailbox sent_updates) survives the cap
        data, keys = json.loads(out), how[5:].split("+")
        out = json.dumps({**{k: data[k] for k in keys if k in data},
                          **{k: v for k, v in data.items() if k not in keys}}, indent=1)
    res = {"status": "ok", "count": n, "sample": out[:SAMPLE_MAX]}
    if len(out) > SAMPLE_MAX:
        # A reader like `mailbox.py check` marks letters seen as it prints them: the part past
        # the preview must stay readable, never be dropped.
        write_atomic(room, out_name(src["id"]), out + "\n")
        res["full"] = str(room / out_name(src["id"]))
    return res


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_sweep(args) -> int:
    try:
        with room_lock(Path(args.room), "sweep.lock"):
            return _sweep(args)
    except Busy:
        print("refused: another sweep or close is running in this room (exit 6); act on its output "
              "instead of starting a second one", file=sys.stderr)
        return EXIT_BUSY


def _sweep(args) -> int:
    room, now = Path(args.room), now_utc()
    watch = load_watch(room)
    if not args.force:
        old = load_pending(room)
        if old is not None:
            print(f"refused: an open sweep from {old.get('started', '?')} has no ledger row; `close` it "
                  "first (or --force)", file=sys.stderr)
            return 5
    since_t = cutoff(room, now)
    since_of = {s["id"]: cutoff(room, now, s["id"]) for s in watch.get("sources", [])}
    routine = getattr(args, "routine", "auto") or "auto"
    carried = {}
    if args.force and routine == "auto":
        with contextlib.suppress(SystemExit):  # a corrupt pending file carries nothing
            carried = load_pending(room) or {}
        if carried.get("routine"):  # --force never drops an open routine (nor its exit-7 count)
            routine = carried["routine"]
    if routines_cfg(watch) is None:
        routine = ""
    elif routine == "auto":
        routine = routine_due(room, watch, now)
    elif routine == "none":
        routine = ""
    dead = band(room, watch, now)[0] == "dead" and not routine  # a routine never skips cold sources
    stats = source_stats(room, now)
    results, agent = {}, []
    cmds = []
    for src in watch.get("sources", []):
        tags = src.get("routines")
        if isinstance(tags, list) and routine not in tags:
            continue  # a routine-only source (vault, Slack to-me, mail) runs in its routines only
        if dead and cold(stats, src["id"]):
            results[src["id"]] = {"status": "skipped", "note": "cold source, dead band"}
        elif src.get("kind") == "agent":
            agent.append(src)
        else:
            cmds.append(src)
    with cf.ThreadPoolExecutor(max_workers=max(1, len(cmds))) as pool:
        futs = {pool.submit(run_source, s, iso(since_of[s["id"]]), watch, room): s for s in cmds}
        for fut in cf.as_completed(futs):
            results[futs[fut]["id"]] = fut.result()
    pending = {"started": stamp(now), "started_ts": now.timestamp(), "since": stamp(since_t),
               "results": results,
               "agent": [s["id"] for s in agent],
               "event_ids": [s["id"] for s in watch.get("sources", []) if s.get("event", True)]}
    if routine:
        pending["routine"] = routine
        if carried.get("routine") == routine and carried.get("routine_fails"):
            pending["routine_fails"] = carried["routine_fails"]
    write_atomic(room, "sweep.pending.json", json.dumps(pending, indent=1))
    print(f"sweep started {stamp(now)} UTC · since {stamp(since_t)} UTC (from the ledger)"
          + (f" · ROUTINE {routine} (steps and proof: references/routines.md)" if routine else ""))
    for note in watch.get("notes") or []:
        print(f"note: {note}")
    drift = watch_drift(room, watch)
    if drift:
        print(f"WARN: watch.json differs from this skill's templates/watch.json ({drift}); the render never "
              "refreshes a room's copy: re-render the room's watch.json from the config")
    crashes = recent_crashes(room, now)
    if crashes:
        print(f"🔴 GATE: the launch gate crashed {len(crashes)} time(s) in 24 h (calls ran unchecked); "
              f"run `doctor` and fix it before launching")

    def since_note(sid):
        t = since_of.get(sid, since_t)
        return f" (since {stamp(t)} UTC: it missed the sweeps after that)" if t != since_t else ""
    for sid, r in results.items():
        if r["status"] == "ok":
            print(f"- {sid}: {r['count']}{since_note(sid)}" + (f"\n  {r['sample']}" if r["count"] else ""))
            if r.get("full"):
                print(f"  TRUNCATED preview: read the whole output before you close: {r['full']}")
        else:
            print(f"- {sid}: UNVERIFIED ({r['status']}: {r.get('note', '')})" if r["status"] != "skipped"
                  else f"- {sid}: skipped ({r['note']})")
    if agent:
        print("READ NOW with your own tools (each needs a count or --unverified at close):")
        for s in agent:
            t = since_of.get(s["id"], since_t)
            print(f"- {s['id']}: {s.get('how', '').replace('{since}', stamp(t) + ' UTC')}")
    sets = " ".join(shlex.quote(f"--set={s['id']}=<n>") for s in agent)
    if routine:
        steps = {"morning": ["wait sync", "wait list --due (nudge or hold each)", "roster vs workers.md",
                             f"board header `updated <UTC> · morning`", "card --routine morning"],
                 "anchor": ["wait sync", "wait list --due", "board only if its header is over 4 h old"],
                 "eod": ["wait sync", "nudge or hold every wait due before tomorrow's start + nudge_after",
                         "workers: leave each running with a reason; stalled ones go on the card for the dev "
                         "(stopped only with eod.stop_workers: stalled)",
                         "retro (fill its two lines)", "board + `First tomorrow:`", "card --routine eod"]}[routine]
        print(f"ROUTINE {routine} steps before close: " + "; ".join(steps) + " (close exits 7 until done)")
    print(f"then: {ctl_cmd('close', '--room', room)} {sets} "
          "--items '<new items -> action, or none>' [--hot '<why>']")
    return 0


def watch_drift(room: Path, watch: dict) -> str:
    """Source ids that differ between the room's watch.json and the skill's templates/watch.json:
    ids only the template has, ids only the room has, ids whose argv changed. Calendar, bands and
    routines are the dev's own and are not compared. "" when they match or the template is absent."""
    tpl = _HERE.parent / "templates" / "watch.json"
    try:
        theirs = {s["id"]: s for s in json.loads(tpl.read_text(encoding="utf-8")).get("sources", [])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    ours = {s["id"]: s for s in watch.get("sources", [])}
    parts = []
    for label, ids in (("missing from the room", [i for i in theirs if i not in ours]),
                       ("only in the room", [i for i in ours if i not in theirs]),
                       ("argv changed", [i for i in ours if i in theirs and ours[i].get("argv") != theirs[i].get("argv")])):
        if ids:
            parts.append(f"{label}: {', '.join(ids)}")
    return "; ".join(parts)


def state_mtime(room: Path, state: str):
    p = room_file(room, state)
    if not p.is_file():
        return None
    return dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc)


def state_updated(room: Path, state: str):
    head = "\n".join(read(room, state).splitlines()[:5])
    m = _UPDATED.search(head)
    if not m:
        return None
    try:
        return hook._parse_time(m.group(1))
    except ValueError:
        return None


def render_board(room: Path, state: str = "STATE.md") -> None:
    """Refresh board.html from the state file; best effort, a render failure warns but never fails the command."""
    script = _HERE / "render_board.py"
    if script.is_file() and (room / state).is_file():
        cmd = [sys.executable, str(script), "--room", str(room), "--state", state]
        board = room / "board.html"
        if board.is_file() and not board.is_symlink():  # keep a reactive board reactive
            try:
                m = re.search(r'data-serve-url="([^"]+)"', board.read_text(encoding="utf-8", errors="replace"))
            except (OSError, UnicodeDecodeError) as exc:  # unreadable board: warn, never fail the command
                print(f"warning: board.html was not refreshed (cannot read it: {exc})", file=sys.stderr)
                return
            if m:
                if not (room / "board-nonce").is_file():  # shortcut: custom --nonce-file boards are not re-rendered
                    print("note: board.html is reactive but <room>/board-nonce is missing; not re-rendered "
                          "(re-run render_board.py with --serve-url)", file=sys.stderr)
                    return
                cmd += ["--serve-url", html.unescape(m.group(1))]
        retry = "python3 " + " ".join(cmd[1:])
        try:
            r = subprocess.run(cmd,
                               capture_output=True, text=True, timeout=30, check=False)
            err = (r.stderr.strip() or f"exit {r.returncode}") if r.returncode else ""
        except (OSError, subprocess.SubprocessError) as exc:
            err = str(exc) or type(exc).__name__
        if err:
            print(f"warning: board.html was not refreshed ({err}); retry: {retry}", file=sys.stderr)


_STAMP = re.compile(r"(updated:?\s*)(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}Z?|<date/time>)", re.I)


def stamp_state(room: Path, state: str, now: dt.datetime) -> None:
    """Rewrite the `updated ...` stamp on the state file's first line to now (UTC, `Z`)."""
    text = read(room, state)
    if not text:
        return
    first, sep, rest = text.partition("\n")
    new_first, n = _STAMP.subn(lambda m: f"{m.group(1)}{stamp(now)}Z", first, count=1)
    if n:
        write_atomic(room, state, new_first + sep + rest)
    else:
        print(f"note: {state} first line has no `updated <date> <time>` to stamp", file=sys.stderr)


def stamp_header(room: Path, state: str, now: dt.datetime, summary: str) -> bool:
    """Rewrite the state file's first line from its `updated ...` stamp on to `updated <UTC>Z · <summary>`
    (the text before the stamp, e.g. the title, stays). False when the line has no stamp to replace."""
    text = read(room, state)
    first, sep, rest = text.partition("\n")
    m = _STAMP.search(first)
    if not m:
        return False
    write_atomic(room, state, f"{first[:m.start()]}updated {stamp(now)}Z · {cell(summary)}{sep}{rest}")
    return True


def apply_hand_counts(pending: dict, sets: list, unverified: list) -> int:
    """Record the counts the manager read itself (--set id=n, --unverified id=why) into the open
    sweep. 0 when fine, else the exit code (message already printed)."""
    results = pending["results"]
    for flag_name, pairs in (("--set", sets), ("--unverified", unverified)):
        for pair in pairs:
            sid, _, val = pair.partition("=")
            if sid not in pending["agent"]:  # a command source's result comes from the script only
                print(f"refused: {flag_name} {sid}: only the sources you read yourself take a hand "
                      f"count ({', '.join(pending['agent']) or 'none this sweep'})", file=sys.stderr)
                return 2
            if flag_name == "--set" and not val.isdigit():
                print(f"refused: --set {pair}: the count must be a number", file=sys.stderr)
                return 2
            results[sid] = ({"status": "ok", "count": int(val)} if flag_name == "--set"
                            else {"status": "error", "note": val or "not read"})
    return 0


def cmd_close(args) -> int:
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(room_lock(Path(args.room), "sweep.lock"))
        except Busy:
            print("refused: a sweep is still running in this room (exit 6); close after it prints "
                  "`then: ... close`", file=sys.stderr)
            return EXIT_BUSY
        try:
            return _close(args)
        except Busy:
            print("refused: sweeps.md is locked by another writer (ledger.lock, exit 6); run close "
                  "again", file=sys.stderr)
            return EXIT_BUSY


def _close(args) -> int:
    room, now = Path(args.room), now_utc()
    watch = load_watch(room)
    pending = load_pending(room)
    if pending is None:
        print("refused: no open sweep; run `sweep` first", file=sys.stderr)
        return 5
    results = pending["results"]
    bad_hand = apply_hand_counts(pending, args.set, args.unverified)
    if bad_hand:
        return bad_hand
    missing = [s for s in pending["agent"] if s not in results]
    if missing:
        print(f"refused: no count for {', '.join(missing)}: read each, then --set <id>=<n>, or "
              "--unverified <id>=<why> (a skipped source is never 'nothing new')", file=sys.stderr)
        return 3
    started = hook._parse_time(pending["started"])
    items = cell(args.items or "none")
    ev = sum(r.get("count") or 0 for sid, r in results.items()
             if sid in pending["event_ids"] and r["status"] == "ok")
    if ev or items.lower() not in ("none", "no action", "nothing new"):
        # The file's own write time, not a header line the model types.
        written = state_mtime(room, args.state)
        exact = dt.datetime.fromtimestamp(pending.get("started_ts", started.timestamp()), dt.timezone.utc)
        if written is None or written < exact or state_updated(room, args.state) is None:
            if args.stamp and written is not None and stamp_header(room, args.state, now, args.stamp):
                # The dev asked for the header stamp alone: the board's body is left as it is.
                print(f"note: --stamp rewrote the {args.state} first line to `updated {stamp(now)}Z · "
                      f"{cell(args.stamp)}` (no other board change)")
            else:
                print(f"refused: this sweep counted {ev} event(s) / items {items!r} but {args.state} was "
                      f"{'last written ' + stamp(written) + ' UTC' if written else 'never written'}"
                      f"{' (header still the seed)' if written and state_updated(room, args.state) is None else ''}"
                      f"; update the board (and its `Updated:` line), then close again"
                      + ("" if args.stamp else "; if only the header needs the stamp, add "
                         "`--stamp \"<summary>\"`"), file=sys.stderr)
                return 4
    routine = pending.get("routine", "")
    if routine:
        probs = routine_problems(room, watch, pending, now, args.state)
        if probs:
            fails = int(pending.get("routine_fails", 0)) + 1
            if fails >= ROUTINE_MAX_FAILS:  # breaker: record the failure, never loop on exit 7
                first = cell(probs[0])[:80]
                tok = " ".join(f"{sid}=" + (str(r["count"]) if r["status"] == "ok" else "-" if r["status"] == "skipped"
                                            else "?") for sid, r in sorted(results.items()))
                insert_row(room, f"| {pending['started']} | {cell(args.trigger)} · routine:{routine} "
                                 f"FAILED({first}) | {len(results)} sources | events=0 {tok} | {cell(args.items or 'none')} |")
                os.remove(room_file(room, "sweep.pending.json"))
                print(f"refused: routine {routine} failed {fails} closes in a row; row written as FAILED, "
                      f"sweep cleared. Put it on the card and tell the dev:\n- " + "\n- ".join(probs),
                      file=sys.stderr)
                return EXIT_ROUTINE
            pending["routine_fails"] = fails
            write_atomic(room, "sweep.pending.json", json.dumps(pending, indent=1))
            print(f"refused: routine {routine} not done (exit 7, try {fails}/{ROUTINE_MAX_FAILS}):\n- "
                  + "\n- ".join(probs), file=sys.stderr)
            return EXIT_ROUTINE
        degraded = [sid for sid, r in sorted(results.items()) if r["status"] not in ("ok", "skipped")]
        args.trigger = f"{args.trigger} · routine:{routine}" + (" DEGRADED" if degraded else "")
    stamp_state(room, args.state, now)  # after every guard: the stamp must never satisfy one
    if not args.no_render:
        render_board(room, args.state)
    nxt = band(room, watch, now, ev, args.hot)  # once: the row and the armed wakeup agree
    b = nxt[0]
    tokens = [f"events={ev}"] + [
        f"{sid}=" + (str(r["count"]) if r["status"] == "ok" else "-" if r["status"] == "skipped" else "?")
        for sid, r in sorted(results.items())]
    bad = [f"{sid} ({r['status']})" for sid, r in sorted(results.items()) if r["status"] not in ("ok", "skipped")]
    checked = f"{len(results)} sources" + (f"; UNVERIFIED: {', '.join(bad)}" if bad else "")
    insert_row(room, f"| {pending['started']} | {cell(args.trigger)} · band={b} | {cell(checked)} | "
                     f"{' '.join(tokens)} | {items} |")
    os.remove(room_file(room, "sweep.pending.json"))
    print(f"ledger row written ({pending['started']} UTC, {ev} event(s)"
          + (f", UNVERIFIED: {', '.join(bad)}" if bad else "") + ")")
    print_next(room, watch, now, nxt=nxt)
    return 0


def _git_c(repo: str, *argv: str):
    r = subprocess.run(["git", "-C", repo, *argv], capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout.strip() or r.stderr.strip())


def _closeout_plan(repo: str, branch: str):
    """Check every precondition for closeout without touching anything. Returns (plan, error)."""
    if branch in ("main", "master"):
        return None, f"{branch} is the main branch, not a branch to close out"
    rc, top = _git_c(repo, "rev-parse", "--show-toplevel")
    if rc:
        return None, f"{repo} is not a git checkout ({top})"
    rc, head = _git_c(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
    if rc:
        return None, f"no local branch {branch} in {repo}"
    rc, _ = _git_c(repo, "merge-base", "--is-ancestor", head, "origin/main")
    if rc:
        return None, (f"{branch} ({head[:8]}) is not on origin/main (not merged, or origin/main is stale: "
                      f"git fetch origin first; closeout never fetches)")
    rc, cur = _git_c(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if cur != "main":
        return None, f"the main checkout {repo} is on {cur or '?'}, not main"
    rc, dirty = _git_c(repo, "status", "--porcelain")
    if dirty:
        return None, f"the main checkout {repo} has uncommitted changes"
    rc, main_head = _git_c(repo, "rev-parse", "--verify", "HEAD")
    rc2, _ = _git_c(repo, "merge-base", "--is-ancestor", "HEAD", "origin/main")
    if rc or rc2:
        return None, (f"local main ({main_head[:8]}) cannot fast-forward to origin/main (it has diverged or is "
                      f"ahead); fix main first, nothing was removed")
    rc, listing = _git_c(repo, "worktree", "list", "--porcelain")
    wt, cur_path = "", ""
    for line in listing.splitlines():
        if line.startswith("worktree "):
            cur_path = line[9:]
        elif line == f"branch refs/heads/{branch}":
            wt = cur_path
    if wt and os.path.realpath(wt) == os.path.realpath(top):
        return None, f"{branch} is checked out in the main checkout {repo}"
    if wt:
        rc, wdirty = _git_c(wt, "status", "--porcelain")
        if rc or wdirty:
            return None, f"the worktree {wt} is not clean; commit or discard its changes first"
    rc, target = _git_c(repo, "rev-parse", "origin/main")
    return {"repo": repo, "branch": branch, "head": head, "worktree": wt, "main_from": main_head,
            "main_to": target}, ""


def cmd_closeout(args) -> int:
    """After a merge: print the plan; with --apply re-validate it, then remove the worktree, delete the branch,
    fast-forward main. Local only. Nothing is removed unless every precondition holds."""
    repo, branch = args.repo_dir, args.branch
    plan, err = _closeout_plan(repo, branch)
    if err:
        print(f"refused: {err}", file=sys.stderr)
        return 2
    print("closeout plan:")
    print(f"  remove worktree: {plan['worktree'] or '(none)'}")
    print(f"  delete local branch: {branch} (head {plan['head'][:8]})")
    print(f"  fast-forward main: {plan['main_from'][:8]} -> {plan['main_to'][:8]} (origin/main as last fetched)")
    if not args.apply:
        print("dry run: nothing changed; re-run with --apply to execute")
        return 0
    plan2, err = _closeout_plan(repo, branch)  # re-validate: the repo may have moved since the plan was printed
    if err or plan2 != plan:
        print(f"refused: the plan is no longer valid ({err or 'repo state changed'}); nothing was removed",
              file=sys.stderr)
        return 2
    wt = plan["worktree"]
    if wt:
        rc, out = _git_c(repo, "worktree", "remove", wt)
        if rc:
            print(f"refused: could not remove the worktree {wt}: {out}", file=sys.stderr)
            return 2
        print(f"removed worktree {wt}")
    else:
        print(f"no worktree for {branch}: nothing to remove")
    rc, out = _git_c(repo, "branch", "-D", branch)  # safe: its head was verified to be on origin/main
    if rc:
        print(f"refused: could not delete branch {branch}: {out}", file=sys.stderr)
        return 2
    print(f"deleted local branch {branch} (was {plan['head'][:8]})")
    rc, out = _git_c(repo, "merge", "--ff-only", "origin/main")
    if rc:
        print(f"refused: main could not fast-forward to origin/main: {out}", file=sys.stderr)
        return 2
    print(f"fast-forwarded main to {_git_c(repo, 'rev-parse', '--short', 'HEAD')[1]} (origin/main as last fetched)")
    return 0


def cmd_note(args) -> int:
    room = Path(args.room)
    trigger = args.trigger if args.trigger.lower().startswith("manual") else f"manual: {args.trigger}"
    insert_row(room, f"| {stamp(now_utc())} | {cell(trigger)} | — | — | {cell(args.text)} |")
    render_board(room)
    print("manual row written (it does not move the sweep cutoff)")
    return 0


def cmd_cadence(args) -> int:
    room = Path(args.room)
    print_next(room, load_watch(room), now_utc(), hot=args.hot)
    return 0


# ---------------------------------------------------------------- routines (references/routines.md)
EXIT_ROUTINE = 7
ROUTINE_MAX_FAILS = 3                     # exit-7s in one routine before it is recorded FAILED
ROUTINES = ("morning", "anchor", "eod")
EOD_QUIET = dt.timedelta(minutes=30)      # eod waits this long after the dev's last prompt
EOD_MAX, MORNING_LATE = 2, dt.timedelta(hours=2)
BOARD_FRESH = dt.timedelta(hours=4)       # anchor rewrites the board only when older
STALL = dt.timedelta(minutes=30)          # footer-tracker STALE_MS: a worker silent this long is stalled
_ROUTINE_ROW = re.compile(r"routine:(morning|anchor|eod)\b")
_WAIT_HEAD = re.compile(r"^\s*\|\s*id\s*\|\s*who\b", re.I)
_SYNCED = re.compile(r"^Synced:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", re.M)
_LIVE_STATES = ("launching", "working", "blocked", "stalled")
ROUTINE_DEFAULTS = {"morning": {"prewarm": True, "prewarm_days": "sun-thu"},
                    "anchor": {"idle_min": 90, "midday": "13:00", "max_per_day": 3},
                    "eod": {"stop_workers": "none"}, "nudge_after": "4h", "max_calls": 25,
                    "ignore_reviewers": [], "owned_prs_argv": [], "duties": []}


def routines_cfg(watch: dict):
    """The routines block with defaults filled in, or None: a watch.json without one (pi, solo,
    a room rendered before routines) runs the #443 loop unchanged."""
    r = watch.get("routines")
    if not isinstance(r, dict):
        return None
    out = {k: (dict(v, **r.get(k, {})) if isinstance(v, dict) else r.get(k, v))
           for k, v in ROUTINE_DEFAULTS.items()}
    return out


def _duration(text: str) -> dt.timedelta:
    m = re.fullmatch(r"\s*(\d+)\s*([hm])\s*", str(text))
    if not m:
        raise SystemExit(f"refused: watch.json routines.nudge_after {text!r} is not like 4h or 90m")
    return dt.timedelta(**{"hours" if m.group(2) == "h" else "minutes": int(m.group(1))})


def start_on(cal: dict, day: dt.date):
    """The work start of local `day` in UTC, or None when it is not a workday."""
    if _DAYS[day.weekday()] not in workdays(cal.get("days", "mon-fri")):
        return None
    hh, mm = map(int, cal.get("hours", "09:00-18:00").split("-")[0].split(":"))
    tz = tzinfo(cal.get("tz", "local"))
    local = dt.datetime.combine(day, dt.time(hh, mm))
    local = local.replace(tzinfo=tz) if tz else local.astimezone()
    return local.astimezone(dt.timezone.utc)


def last_start(cal: dict, now: dt.datetime):
    """The newest work start at or before now (within 8 days), or None."""
    today = to_local(cal, now).date()
    for k in range(9):
        s = start_on(cal, today - dt.timedelta(days=k))
        if s and s <= now:
            return s
    return None


def next_start(cal: dict, now: dt.datetime, days=None):
    """The first work start after now (within 8 days) on a calendar day, and in `days` if given."""
    today = to_local(cal, now).date()
    for k in range(9):
        d = today + dt.timedelta(days=k)
        s = start_on(cal, d)
        if s and s > now and (days is None or _DAYS[d.weekday()] in workdays(days)):
            return s
    return None


def add_working(cal: dict, t: dt.datetime, span: dt.timedelta) -> dt.datetime:
    """The time `span` of working (in-calendar) minutes after t. Minute steps, like until_hours.
    The step budget grows with span (a 200h wait on a 5-day week takes 28 days); a calendar that
    cannot supply the span is refused, never answered with an early due time."""
    need, step, cur = int(span.total_seconds() // 60), dt.timedelta(minutes=1), t
    for _ in range(60 * 24 * (14 + need // 60)):
        if need <= 0:
            return cur
        if in_hours(cal, cur):
            need -= 1
        cur += step
    if need <= 0:
        return cur
    raise SystemExit(f"refused: the work calendar has too few working hours for nudge_after {span}")


def routine_rows(room: Path) -> list:
    """[(time, name)] of routine ledger rows, newest first."""
    out = []
    for when, trigger, _, _ in ledger_rows(room):
        m = _ROUTINE_ROW.search(trigger)
        if m:
            out.append((when, m.group(1)))
    return out


def dev_prompts(room: Path) -> list:
    """UTC times of the dev's prompts in asks.jsonl (ask_ledger.py hook-prompt), oldest first."""
    out = []
    for line in read(room, "asks.jsonl").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "prompt" and ev.get("source") in ("dev", "close"):
            try:
                out.append(dt.datetime.strptime(ev["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc))
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(out)


def missed_eod(room: Path, cal: dict, now: dt.datetime) -> bool:
    """The previous workday had sweeps and no eod row before today's start."""
    today = last_start(cal, now)
    prev = last_start(cal, today - dt.timedelta(minutes=1)) if today else None
    if not prev:
        return False
    sweeps = [r for r in ledger_rows(room) if prev <= r[0] < today and not r[1].lower().startswith("manual")]
    eods = [t for t, n in routine_rows(room) if n == "eod" and prev <= t < today]
    return bool(sweeps) and not eods


def routine_due(room: Path, watch: dict, now: dt.datetime, trigger: str = "close",
                ignore_quiet: bool = False) -> str:
    """The routine that is due, or ''. trigger: `prompt` (the dev just wrote: the idle anchor;
    never eod), `close` or `start` (calendar, midday and eod checks). Every count is keyed by
    shift: rows since the latest work start, so an eod at 00:20 belongs to the day before."""
    r = routines_cfg(watch)
    if r is None:
        return ""
    cal = watch.get("calendar", {})
    rows = routine_rows(room)
    start = last_start(cal, now)
    since = [n for t, n in rows if start and t >= start]
    today = to_local(cal, now).date()
    # the shift that contains now (an overnight shift started yesterday) owes the morning
    if start and (in_hours(cal, now) or to_local(cal, start).date() == today) and "morning" not in since:
        return "morning"
    prompts = [p for p in dev_prompts(room) if p <= now]
    if in_hours(cal, now):
        anchors = since.count("anchor")
        if anchors >= int(r["anchor"]["max_per_day"]) or "morning" not in since:
            return ""
        if trigger == "prompt":
            idle = dt.timedelta(minutes=int(r["anchor"]["idle_min"]))
            marks = prompts[-1:] + [t for t, n in rows if n in ("anchor", "morning")][:1]
            return "anchor" if not marks or now - max(marks) >= idle else ""
        # midday is a time inside this shift: after midnight for an overnight shift, so compare
        # timestamps, not clock strings ("22:10" >= "01:00" would fire at once)
        s0 = to_local(cal, start)
        hh, mm = r["anchor"]["midday"].split(":")
        mid = s0.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if mid < s0:
            mid += dt.timedelta(days=1)
        if now >= mid and "anchor" not in since:
            return "anchor"
        return ""
    if trigger == "prompt" or not start:
        return ""
    if prompts and now - prompts[-1] < EOD_QUIET and not ignore_quiet:
        return ""
    sweeps = [x for x in ledger_rows(room) if x[0] >= start and not x[1].lower().startswith("manual")]
    eods = [t for t, n in rows if n == "eod" and t >= start]
    if not sweeps or len(eods) >= EOD_MAX:
        return ""
    if not eods or (prompts and prompts[-1] > eods[0]):  # a prompt after the eod makes it stale
        return "eod"
    return ""


def routine_line(room: Path, watch: dict, now: dt.datetime, trigger: str = "close") -> str:
    """The one line the hooks inject (empty when nothing is due)."""
    name = routine_due(room, watch, now, trigger)
    if not name:
        return ""
    sweep = ctl_cmd("sweep", "--room", room, "--routine", name)
    if name == "anchor":
        return (f"ROUTINE DUE: anchor: run `{sweep}`, then re-read your job with "
                f"`{ctl_cmd('card', '--room', room, '--routine', 'anchor')}` (the card reports the sweep, so it comes "
                f"after it), then close (references/routines.md)")
    return (f"ROUTINE DUE: {name}: answer a direct question in 3 lines or fewer first, then run it in "
            f"this turn: `{sweep}` (references/routines.md)")


def hook_line(room, trigger: str) -> str:
    """For the hooks: the due line, or '' on any problem (fail-open: a routine never costs the
    hook its own job)."""
    try:
        room = Path(room)
        if not (room / "watch.json").is_file():
            return ""
        return routine_line(room, load_watch(room), now_utc(), trigger)
    except BaseException:  # noqa: BLE001
        return ""


# ---- waits on people (waits.md)
WAITS_SEED = ("# Waits on people\n"
              "<!-- written by `manager_ctl.py wait`. gh:<repo>#<n>:<who> rows come from `wait sync` "
              "(observed: pending review requests on owned PRs); w<n> rows are added by hand (attested). "
              "last nudge = UTC + draft id; hold until = UTC + why. -->\n"
              "Synced: never\n\n"
              "| id | who | what (link) | since UTC | last nudge | hold until |\n"
              "|---|---|---|---|---|---|\n")


def load_waits(room: Path):
    """(synced time or None, [row dicts]) from waits.md."""
    text = read(room, "waits.md")
    m = _SYNCED.search(text)
    synced = hook._parse_time(m.group(1)) if m else None
    rows, lines = [], text.splitlines()
    head = next((i for i, ln in enumerate(lines) if _WAIT_HEAD.match(ln)), None)
    for ln in lines[head + 2:] if head is not None else []:
        if not ln.lstrip().startswith("|"):
            break
        c = [x.strip() for x in ln.strip().strip("|").split("|")] + [""] * 6
        if c[0]:
            rows.append({"id": c[0], "who": c[1], "what": c[2], "since": c[3], "nudge": c[4], "hold": c[5]})
    return synced, rows


def save_waits(room: Path, synced, rows: list) -> None:
    body = WAITS_SEED.replace("Synced: never", f"Synced: {stamp(synced) if synced else 'never'}")
    body += "".join(f"| {cell(r['id'])} | {cell(r['who'])} | {cell(r['what'])} | {cell(r['since'])} | "
                    f"{cell(r['nudge'])} | {cell(r['hold'])} |\n" for r in rows)
    write_atomic(room, "waits.md", body)


def _cell_time(text: str):
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", text or "")
    if not m:
        return None
    try:
        return hook._parse_time(m.group(1).replace("T", " "))
    except ValueError:
        return None


def wait_due_at(row: dict, cal: dict, after: dt.timedelta):
    """When a nudge falls due: `after` working time from the request, or from the last nudge.
    None while held (hold until in the future is checked by the caller) or unparseable."""
    t = max([x for x in (_cell_time(row["since"]), _cell_time(row["nudge"])) if x], default=None)
    return add_working(cal, t, after) if t else None


def waits_due(room: Path, watch: dict, now: dt.datetime, by=None, strict: bool = False) -> list:
    """[(row, due time)] of waits due by `by` (default now; strict: before it) and not on hold past it."""
    r = routines_cfg(watch) or ROUTINE_DEFAULTS
    cal, after, by = watch.get("calendar", {}), _duration(r["nudge_after"]), by or now
    out = []
    for row in load_waits(room)[1]:
        hold = _cell_time(row["hold"])
        due = wait_due_at(row, cal, after)
        if due and (due < by if strict else due <= by) and not (hold and hold > by):
            out.append((row, due))
    return out


def _gh_json(argv: list, timeout: int = 60):
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:200])
    return proc.stdout


def _iso_time(text):
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def wait_sync(room: Path, watch: dict, now: dt.datetime) -> tuple:
    """Seed and close review waits from GitHub: for each owned open PR, one row per pending
    review request (who = the reviewer; since = the request's timeline time, else the last
    push). gh rows whose request is gone are closed. Manual rows are kept. (added, closed)."""
    r = routines_cfg(watch) or ROUTINE_DEFAULTS
    argv = r.get("owned_prs_argv") or []
    if not argv:  # the render emits none when the repo table has no GitHub repos: nothing to scope to
        synced, rows = load_waits(room)
        keep = [x for x in rows if not x["id"].startswith("gh:")]
        closed = [x["id"] for x in rows if x["id"].startswith("gh:")]
        save_waits(room, now, keep)
        print("no repo table: no review waits tracked")
        return [], closed
    if not any(a in ("--repo", "--owner") or a.startswith(("--repo=", "--owner=")) for a in argv):
        raise SystemExit("refused: watch.json routines.owned_prs_argv has no --repo/--owner flag, so it "
                         "would search every repo the dev has; re-render (team profile)")
    ignore = {x.lower() for x in r.get("ignore_reviewers", [])}
    prs = json.loads(_gh_json(argv) or "[]")
    # a result that fills the search limit may be cut off: closing unseen waits would drop live nudges
    m = re.search(r"--limit[= ](\d+)", " ".join(argv))  # gh search prs defaults to 30 without --limit
    if len(prs) >= (int(m.group(1)) if m else 30):
        raise RuntimeError(f"owned-PR search returned {len(prs)} results, the --limit; "
                           "it may be truncated. Raise --limit in routines.owned_prs_argv")
    synced, rows = load_waits(room)
    old = {x["id"]: x for x in rows}
    keep = [x for x in rows if not x["id"].startswith("gh:")]
    for pr in prs:
        repo, num = pr["repository"]["nameWithOwner"], pr["number"]
        view = json.loads(_gh_json(["gh", "pr", "view", str(num), "--repo", repo,
                                    "--json", "url,title,reviewRequests,commits"]))
        asked = {}
        for line in _gh_json(["gh", "api", f"repos/{repo}/issues/{num}/timeline", "--paginate", "--jq",
                              '.[] | select(.event=="review_requested") | {l: .requested_reviewer.login, '
                              't: .requested_team.slug, at: .created_at}']).splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            who = ev.get("l") or (f"team:{ev['t']}" if ev.get("t") else "")
            if who and ev.get("at"):
                asked[who.lower()] = max(asked.get(who.lower(), ""), ev["at"])
        commits = view.get("commits") or []
        pushed = commits[-1].get("committedDate", "") if commits else ""
        for req in view.get("reviewRequests") or []:
            if req.get("__typename") == "Bot":
                continue
            who = req.get("login") or (f"team:{req.get('slug') or req.get('name')}" if (req.get("slug") or req.get("name")) else "")
            if not who or who.lower() in ignore or who.lower().endswith("[bot]"):
                continue
            since = _iso_time(asked.get(who.lower(), "")) or _iso_time(pushed) or now
            wid = f"gh:{repo}#{num}:{who}"
            prev = old.get(wid)
            row = {"id": wid, "who": who, "what": f"review {repo}#{num} {view.get('url', '')}",
                   "since": stamp(since), "nudge": "", "hold": ""}
            if prev and prev["since"] == row["since"]:
                row.update(nudge=prev["nudge"], hold=prev["hold"])  # same request: its nudges stand
            keep.append(row)
    new_ids = {x["id"] for x in keep}
    added = [i for i in new_ids if i not in old]
    closed = [i for i in old if i not in new_ids]
    save_waits(room, now, keep)
    return added, closed


def cmd_wait(args) -> int:
    room, now = Path(args.room), now_utc()
    watch = load_watch(room)
    if args.action == "sync":
        try:
            added, closed = wait_sync(room, watch, now)
        except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"wait sync UNVERIFIED ({type(exc).__name__}: {str(exc)[:160]}); waits.md not synced",
                  file=sys.stderr)
            return 1
        print(f"waits synced {stamp(now)} UTC: +{len(added)} -{len(closed)}"
              + (f" (added {', '.join(sorted(added))})" if added else "")
              + (f" (closed {', '.join(sorted(closed))})" if closed else ""))
        args.due = True
        args.action = "list"
    synced, rows = load_waits(room)
    if args.action == "add":
        if not args.who or not args.what:
            print("refused: wait add needs --who and --what", file=sys.stderr)
            return 2
        if args.since and _cell_time(args.since) is None:
            print(f"refused: wait add --since {args.since!r} is not 'YYYY-MM-DD HH:MM' (UTC)", file=sys.stderr)
            return 2
        n = max([int(x["id"][1:]) for x in rows if re.fullmatch(r"w\d+", x["id"])], default=0) + 1
        rows.append({"id": f"w{n}", "who": args.who, "what": args.what,
                     "since": args.since or stamp(now), "nudge": "", "hold": ""})
        save_waits(room, synced, rows)
        print(f"wait w{n} added (attested)")
        return 0
    if args.action in ("nudged", "hold", "done"):
        row = next((x for x in rows if x["id"] == args.id), None)
        if row is None:
            print(f"refused: no wait {args.id!r} in waits.md", file=sys.stderr)
            return 2
        if args.action == "nudged":
            if not args.draft:
                print("refused: wait nudged needs --draft <draft id> (the nudge is a draft for the dev)",
                      file=sys.stderr)
                return 2
            row["nudge"] = f"{stamp(now)} draft:{args.draft}"
        elif args.action == "hold":
            if not args.until or not args.why or _cell_time(args.until) is None:
                print("refused: wait hold needs --until 'YYYY-MM-DD HH:MM' (UTC) and --why", file=sys.stderr)
                return 2
            row["hold"] = f"{args.until} · {args.why}"
        else:
            rows.remove(row)
        save_waits(room, synced, rows)
        print(f"wait {args.id} {args.action}")
        return 0
    due = {x["id"]: t for x, t in waits_due(room, watch, now)}
    r = routines_cfg(watch) or ROUTINE_DEFAULTS
    cal, after = watch.get("calendar", {}), _duration(r["nudge_after"])
    shown = 0
    for x in rows:
        if args.due and x["id"] not in due:
            continue
        at = wait_due_at(x, cal, after)
        tag = "OVERDUE" if x["id"] in due else f"nudge due {stamp(at)} UTC" if at else "no time"
        print(f"- {x['id']} · {x['who']} · {x['what']} · since {x['since']} · {tag}"
              + (f" · held {x['hold']}" if x["hold"] else ""))
        shown += 1
    if not shown:
        print("no waits due" if args.due else "no waits")
    elif args.due:
        print("each: draft a nudge (send-message), then `wait nudged <id> --draft <id>`, or "
              "`wait hold <id> --until <UTC> --why <...>`")
    return 0


# ---- roster + board helpers for routine checks and cards
def live_workers(room: Path) -> list:
    """Roster rows (cells) whose state is live."""
    out = []
    for ln in read(room, "workers.md").splitlines():
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if ln.lstrip().startswith("|") and len(c) >= 6 and c[5].lower() in _LIVE_STATES:
            out.append(c)
    return out


def owner_asks(room: Path, state: str = "STATE.md") -> list:
    """`id ask` of the board's 🔴 OPEN ASKS rows."""
    out, inside = [], False
    for ln in read(room, state).splitlines():
        if ln.startswith("## "):
            inside = ln.startswith("## 🔴")
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if inside and ln.lstrip().startswith("|") and len(c) > 1 and c[0] not in ("id",) \
                and not c[0].startswith("-") and c[0]:
            out.append(f"[{c[0]}] {c[1][:60]}")
    return out


def shift_date(cal: dict, now: dt.datetime) -> str:
    """The local date of the latest work start: 00:20 after a Sunday shift is still Sunday's."""
    return to_local(cal, last_start(cal, now) or now).strftime("%Y-%m-%d")


def card_path(room: Path, cal: dict, now: dt.datetime, name: str) -> str:
    return f"cards/{shift_date(cal, now)}-{name}.md"


def checked_line(pending: dict) -> str:
    """`Checked: <id> <n> · <id> UNVERIFIED <why> ...`: one token per source of this sweep. A source
    that was not read (error, timeout, skipped, or an agent source with no count yet) says
    UNVERIFIED and why, never a silent zero."""
    results = pending.get("results", {})
    parts = []
    for sid in sorted(set(results) | set(pending.get("agent", []))):
        r = results.get(sid)
        if r is None:
            parts.append(f"{sid} UNVERIFIED not read yet")
        elif r.get("status") == "ok" and isinstance(r.get("count"), int):
            parts.append(f"{sid} {r['count']}")
        else:
            why = cell(str(r.get("note") or r.get("status") or "not read"))[:80]
            parts.append(f"{sid} UNVERIFIED {why}" if r.get("status") != "skipped"
                         else f"{sid} UNVERIFIED skipped: {why}")
    return "Checked: " + (" · ".join(parts) if parts else "UNVERIFIED no sources in this sweep")


def build_card(room: Path, watch: dict, now: dt.datetime, name: str, state: str = "STATE.md") -> list:
    cal, r = watch.get("calendar", {}), routines_cfg(watch) or ROUTINE_DEFAULTS
    agent, loc = watch.get("agent_id", "manager"), to_local(cal, now).strftime("%m-%d %H:%M")
    waits = load_waits(room)[1]
    after = _duration(r["nudge_after"])
    due = {x["id"] for x, _ in waits_due(room, watch, now)}
    wl = [f"{x['who']} {x['what'][:50]} · " + ("OVERDUE" if x["id"] in due else
          f"nudge due {to_local(cal, wait_due_at(x, cal, after)).strftime('%m-%d %H:%M')}"
          if wait_due_at(x, cal, after) else "no time") for x in waits]
    asks, workers = owner_asks(room, state), live_workers(room)
    wk = ", ".join(f"{c[0]} ({c[5]})" for c in workers) or "none live"
    pend = load_pending(room) or {}
    counts = " · ".join(f"{k} {v['count']}" for k, v in sorted(pend.get("results", {}).items())
                        if v.get("status") == "ok" and v.get("count"))
    unver = [k for k, v in sorted(pend.get("results", {}).items()) if v.get("status") not in ("ok", "skipped")]
    if name == "anchor":
        last = next((t for t, tr, _, _ in ledger_rows(room) if not tr.lower().startswith("manual")), None)
        lines = [f"⚓ {agent} · duties card {loc}"] + [str(d) for d in r.get("duties", [])][:5] + [
            f"Sources: {', '.join(s['id'] for s in watch.get('sources', []))[:200]}",
            checked_line(pend),
            f"Last sweep: {stamp(last) + ' UTC' if last else 'never'} · waits due {len(due)} · "
            f"asks on the dev {len(asks)} · workers {wk}",
            "Never: merge, push, post, send or delete without the dev's go; replies are drafts."]
        return lines[:12]
    head = {"morning": "☀", "eod": "🌙"}[name]
    lines = [f"{head} {agent} · {name} {loc}" + (" · DEGRADED (sources UNVERIFIED)" if unver else "")
             + f" · window {pend.get('since', '?')} UTC → now"]
    start = last_start(cal, now)
    failed = [tr for t, tr, _, _ in ledger_rows(room) if "FAILED(" in tr and start and t >= start]
    if failed:
        lines.append(f"FAILED routine this shift: {cell(failed[0])[:120]}")
    lines.append(f"New: {counts or 'nothing counted'}" + (f" · UNVERIFIED: {', '.join(unver)}" if unver else ""))
    lines.append(checked_line(pend))
    lines.append("Waits: " + ("; ".join(wl[:3]) + (f" +{len(wl) - 3}" if len(wl) > 3 else "") if wl else "none"))
    lines.append("On you: " + (" · ".join(asks[:3]) if asks else "nothing"))
    lines.append(f"Workers: {wk}")
    if name == "morning" and missed_eod(room, cal, now):
        lines.append("No eod yesterday: this morning runs its checks too (retro today).")
    if name == "eod":
        stalled = [c[0] for c in workers if c[5].lower() == "stalled"]
        if stalled and r["eod"].get("stop_workers") != "stalled":
            lines.append(f"Silent workers (stop them if you want; eod stops none): {', '.join(stalled)}")
        nxt = next_start(cal, now)
        lines.append(f"Watch stops; morning at {to_local(cal, nxt).strftime('%a %H:%M') if nxt else '?'}")
    return lines[:9]


def cmd_card(args) -> int:
    try:
        # sweep.lock, as cmd_sweep and cmd_close: a card must not rewrite sweep.pending.json under a close
        with room_lock(Path(args.room), "sweep.lock"):
            return _card(args)
    except Busy:
        print("refused: a sweep or close is running in this room (exit 6); build the card after it "
              "finishes", file=sys.stderr)
        return EXIT_BUSY


def _card(args) -> int:
    room, now = Path(args.room), now_utc()
    watch = load_watch(room)
    if args.set or args.unverified:  # the counts you read yourself go in before the card is built
        pending = load_pending(room)
        if pending is None:
            print("refused: no open sweep; run `sweep` first", file=sys.stderr)
            return 5
        bad = apply_hand_counts(pending, args.set, args.unverified)
        if bad:
            return bad
        write_atomic(room, "sweep.pending.json", json.dumps(pending, indent=1))
    lines = build_card(room, watch, now, args.routine, args.state)
    rel = card_path(room, watch.get("calendar", {}), now, args.routine)
    (room / "cards").mkdir(exist_ok=True)
    if (room / "cards").is_symlink():
        raise SystemExit(f"refused: {room / 'cards'} is a symlink")
    write_atomic(room, rel, "\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"(card written to {room / rel}; paste it, add at most 2 lines of judgment)")
    return 0


def _written_since(room: Path, name: str, t: dt.datetime) -> bool:
    p = room / name
    return p.is_file() and not p.is_symlink() and \
        dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc) >= t


MERGED_SOURCES = ("prs-merged", "lane-merged")


def merged_in_flight(room: Path, pending: dict, state: str, multi_repo: bool = False) -> list:
    """PRs this sweep counted as merged that still sit in the board's IN FLIGHT table (a touched
    header is not a board update: 12-08 had the merges in the ledger, not on the board).
    Search results keep (repo, number): `owner/repo#N` and `repo#N` match their repo only; a
    bare `#N` counts only in a single-repo lane (in a multi-repo lane it may be the still-open PR of another repo)."""
    merged = set()  # (nameWithOwner lowercased or "", number)
    for sid in MERGED_SOURCES:
        res = pending.get("results", {}).get(sid) or {}
        if res.get("status") != "ok" or not res.get("count"):
            continue
        text = res.get("sample", "")
        if res.get("full"):
            with contextlib.suppress(OSError):
                text = Path(res["full"]).read_text(encoding="utf-8")
        try:
            for pr in json.loads(text):
                if isinstance(pr, dict) and "number" in pr:
                    repo = pr.get("repository")
                    repo = repo.get("nameWithOwner", "") if isinstance(repo, dict) else ""
                    merged.add((str(repo).lower(), str(pr["number"])))
        except (ValueError, TypeError):
            continue
    if not merged:
        return []
    hits, inside = set(), False
    for ln in read(room, state).splitlines():
        if ln.startswith("## "):
            inside = "IN FLIGHT" in ln
        elif inside and ln.lstrip().startswith("|"):
            for m in re.finditer(r"(?<![\w/.-])(?:([\w.-]+)/)?([\w.-]+)?#(\d+)\b", ln):
                owner, name, n = m.group(1), m.group(2), m.group(3)
                if name:
                    ref = f"{owner}/{name}".lower() if owner else name.lower()
                    for repo, num in merged:
                        if num == n and (not repo or repo == ref or repo.split("/")[-1] == ref):
                            hits.add((repo + "#" + n) if repo else "#" + n)
                elif not multi_repo and any(num == n for _, num in merged):
                    hits.add("#" + n)
    return sorted(hits)


def routine_problems(room: Path, watch: dict, pending: dict, now: dt.datetime, state: str) -> list:
    """What the routine in `pending` still lacks (close exits 7 while any is left)."""
    name, cal = pending.get("routine"), watch.get("calendar", {})
    started = dt.datetime.fromtimestamp(pending.get("started_ts", 0), dt.timezone.utc)
    minute = hook._parse_time(pending["started"])
    probs = []
    card = card_path(room, cal, now, name)
    if not _written_since(room, card, started):  # the card reports this sweep: built after it, for every routine
        probs.append(f"no card for this {name}: run `{ctl_cmd('card', '--room', room, '--routine', name)}`")
    else:
        want = checked_line(pending)
        have = next((ln for ln in read(room, card).splitlines() if ln.startswith("Checked:")), "")
        if have != want:
            probs.append(("the card has no `Checked:` line" if not have else
                          "the card's `Checked:` line is stale (it differs from this sweep's counts)")
                         + f": re-run `{ctl_cmd('card', '--room', room, '--routine', name)}` after reading "
                         "every source (agent sources: add `--set <id>=<n>` or `--unverified <id>=<why>`); "
                         f"expected `{want}`")
    board_ok = _written_since(room, state, started) and state_updated(room, state) is not None
    if name in ("morning", "eod") and not board_ok:
        probs.append(f"{state} not written since the routine started (header `updated <UTC>`)")
    if name == "anchor" and not board_ok:
        upd = state_updated(room, state)
        if upd is None or now - upd > BOARD_FRESH:
            probs.append(f"{state} header is older than 4 h: rewrite the board")
    synced, _ = load_waits(room)
    if name in ("morning", "eod") and (synced is None or synced < minute):
        probs.append(f"waits not synced in this routine: run `{ctl_cmd('wait', 'sync', '--room', room)}`")
    if name in ("morning", "anchor"):
        due = waits_due(room, watch, now)
        if due:
            probs.append(f"{len(due)} wait(s) overdue ({', '.join(x['id'] for x, _ in due)}): draft each nudge "
                         "and `wait nudged <id> --draft <id>`, or `wait hold`")
    if name == "eod":
        r = routines_cfg(watch) or ROUTINE_DEFAULTS
        nxt = next_start(cal, now)
        horizon = add_working(cal, nxt, _duration(r["nudge_after"])) if nxt else now
        due = waits_due(room, watch, now, by=horizon, strict=True)  # "before": a nudge tonight is due at the horizon
        # a hold still in the future is a decision already taken: morning/anchor catch it when the hold ends
        due = [(x, t) for x, t in due if not ((h := _cell_time(x["hold"])) and h > now)]
        if due:
            probs.append(f"{len(due)} wait(s) fall due before tomorrow's start + nudge_after "
                         f"({horizon:%Y-%m-%d %H:%M} UTC) "
                         f"({', '.join(x['id'] for x, _ in due)}): draft the nudge now, or "
                         "`wait hold <id> --until <a UTC time after now> --why ...`")
    repos = {v for src in watch.get("sources", []) if isinstance(src.get("argv"), list)
             for v in csv_flag_values(src["argv"], "--repo")}
    stale = merged_in_flight(room, pending, state, multi_repo=len(repos) > 1)
    if stale:
        probs.append(f"merged PR(s) still under IN FLIGHT on the board ({', '.join(stale)}): move them to done")
    retro_today = any(hook._parse_time(t) >= (last_start(cal, now) or started)
                      for t in _RETRO.findall(read(room, "retro.md")))
    if (name == "eod" or (name == "morning" and missed_eod(room, cal, now))) and not retro_today:
        probs.append(f"no retro today: run `{ctl_cmd('retro', '--room', room)}` and fill its two lines")
    if name in ("morning", "eod") and live_workers(room) and not _written_since(room, "workers.md", started):
        stop = (routines_cfg(watch) or ROUTINE_DEFAULTS)["eod"].get("stop_workers") == "stalled"
        probs.append("workers.md not written since the routine started (live workers: check each, "
                     + (("stop only stalled ones" if stop else "leave them running; stalled ones go on the card")
                        if name == "eod" else "handle stalled ones") + ")")
    return probs


def cmd_wake(args) -> int:
    """Removed: a sleeper that waits for the next work start is a wake-up outside the work
    calendar. Idle is idle; the dev (or an event) wakes the manager."""
    print("wake: refused; idle is idle, no sleeper or wake-up is armed for the next work start "
          "(the dev's next message or an event starts the firing)")
    return 0


# ---------------------------------------------------------------- routing source
def routing_source(room: Path):
    """The newest file the room's `Source:` line (a path or glob) names, or None."""
    m = re.search(r"^Source:\s*`?([^`\n]+?)`?\s*$", read(room, "model-routing.md"), re.M)
    if not m or "<" in m.group(1):
        return None
    hits = [h for h in glob.glob(config_path(m.group(1))) if os.path.isfile(h)]
    hits.sort(key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p)])
    return Path(hits[-1]) if hits else None


def _table_span(lines: list):
    """(start, end) of the first `| Kind |` table, or None."""
    start = next((i for i, ln in enumerate(lines) if re.match(r"^\s*\|\s*Kind\s*\|", ln, re.I)), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and lines[end].lstrip().startswith("|"):
        end += 1
    return start, end


def refresh_routing(room: Path, src: Path, now: dt.datetime) -> None:
    """Replace the room's Kind table with the Source's and set Checked to today; the room
    file's own Source line and notes stay."""
    ours = read(room, "model-routing.md").splitlines()
    theirs = src.read_text(encoding="utf-8").splitlines()
    a, b = _table_span(ours), _table_span(theirs)
    if not a or not b:
        raise SystemExit(f"refused: no `| Kind |` table in {'the room file' if not a else src}")
    ours[a[0]:a[1]] = theirs[b[0]:b[1]]
    today = now.strftime("%Y-%m-%d")
    ours = [f"Checked: {today}" if ln.startswith("Checked:") else ln for ln in ours]
    write_atomic(room, "model-routing.md", "\n".join(ours) + "\n")


# ---------------------------------------------------------------- retro + doctor
def routine_retro(room: Path, sweeps: list) -> str:
    """One retro line on routines run, DEGRADED and FAILED (only when routines are on)."""
    try:
        if not routines_cfg(load_watch(room)):
            return ""
    except (SystemExit, OSError):
        return ""
    ran = {n: 0 for n in ROUTINES}
    degraded = failed = 0
    for _, trigger, _, _ in sweeps:
        m = _ROUTINE_ROW.search(trigger)
        if m:
            ran[m.group(1)] += 1
            degraded += "DEGRADED" in trigger
            failed += "FAILED" in trigger
    return (f"- routines: {' · '.join(f'{n} {c}' for n, c in ran.items())} · DEGRADED {degraded} · "
            f"FAILED {failed} (a routine DEGRADED twice in a week is the trigger to build slice B)\n")


def cmd_retro(args) -> int:
    room, now = Path(args.room), now_utc()
    window = now - dt.timedelta(hours=args.hours)
    rows = [r for r in ledger_rows(room) if r[0] >= window]
    sweeps = [r for r in rows if not r[1].lower().startswith("manual")]
    unver = {}
    for _, _, tokens, _ in sweeps:
        for k, v in tokens.items():
            if v is None and k != "events":
                unver[k] = unver.get(k, 0) + 1
    gaps = [int((a[0] - b[0]).total_seconds() // 60) for a, b in zip(sweeps, sweeps[1:])]
    log = [ln.split("\t") for ln in read(room, "launch.log").splitlines()]
    log = [p for p in log if len(p) > 1 and p[0] >= stamp(window)]
    denies = [p[3] for p in log if p[1] == "deny" and len(p) > 3]
    crashes = [p for p in log if p[1] in ("crash", "error")]  # the gate writes `crash`; `error` from older logs
    errors = len(crashes)
    block = (
        f"\n## Retro {stamp(now)} (last {args.hours} h)\n"
        f"- sweeps {len(sweeps)} · manual rows {len(rows) - len(sweeps)} · events "
        f"{sum(events(r[2]) for r in sweeps)} · longest gap {max(gaps, default=0)} min\n"
        f"- UNVERIFIED sources: {', '.join(f'{k} x{v}' for k, v in sorted(unver.items())) or 'none'}\n"
        f"- launches allowed {sum(1 for p in log if p[1] == 'allow')} · refused {len(denies)} · hook errors {errors}"
        + (f" · refusals: {'; '.join(denies[:5])}" if denies else "")
        + (f" · last crash: {cell(' '.join(crashes[-1][2:]))[:160]}" if crashes else "") + "\n"
        + routine_retro(room, sweeps) +
        "- What went wrong: <fill: each miss, with the ledger row or log line>\n"
        "- Proposals: <fill: kit change -> letter to the rep-kit owner; charter change -> ask the dev; "
        "or 'none'>\n")
    append(room, "retro.md", block)
    print(block.strip())
    print("fill the two <fill> lines in retro.md now; a kit proposal goes to the rep-kit owner by mailbox")
    return 0


def hook_script_paths(settings_text: str, script: str) -> set:
    """The script paths the settings' hook commands run for `script` (`.../assets/<script>`),
    `$CLAUDE_PROJECT_DIR` and `~` expanded; a path still holding a `$` is unknown and skipped,
    as is a settings file that is not JSON (the basename check above still applies)."""
    try:
        data = json.loads(settings_text)
    except ValueError:
        return set()
    hooks = data.get("hooks") if isinstance(data, dict) else None
    cmds = [h.get("command", "") for groups in (hooks.values() if isinstance(hooks, dict) else ())
            for g in (groups if isinstance(groups, list) else ()) if isinstance(g, dict)
            for h in (g.get("hooks") or ()) if isinstance(h, dict)]
    pat = re.compile(r'"([^"]*/assets/' + re.escape(script) + r')"|(?:^|\s)([^\s"\';]*/assets/'
                     + re.escape(script) + r')(?=[\s;]|$)')
    found = set()
    for cmd in cmds:
        for m in pat.finditer(str(cmd)):
            path = m.group(1) or m.group(2)
            if os.environ.get("CLAUDE_PROJECT_DIR"):
                path = path.replace("$CLAUDE_PROJECT_DIR", os.environ["CLAUDE_PROJECT_DIR"])
            path = os.path.expanduser(path)
            if "$" not in path and os.path.isabs(path):
                found.add(path)
    return found


def cmd_doctor(args) -> int:
    room, now, fails = Path(args.room), now_utc(), []
    if not room.is_dir():
        print(f"FAIL room {room} does not exist (First run)")
        return 1
    for name in ("sweeps.md", "workers.md", "model-routing.md", "watch.json", args.state):
        if not (room / name).is_file():
            fails.append(f"missing {name}: copy it from this skill's templates/")
    if (room / "watch.json").is_file():
        try:
            load_watch(room)
        except (SystemExit, OSError) as exc:
            fails.append(str(exc))
    if (room / args.state).is_file() and state_updated(room, args.state) is None:
        fails.append(f"{args.state} has never been written (header still the seed; set `updated <UTC>`)")
    if (room / "model-routing.md").is_file() and not routing_table(room):
        fails.append("model-routing.md has no Kind table: the launch gate refuses every launch; "
                     "copy the seed from this skill's templates/")
    src = routing_source(room)
    if args.refresh_routing and (room / "model-routing.md").is_file():
        if src:
            refresh_routing(room, src, now)
            print(f"model-routing.md table refreshed from {src}")
        else:
            fails.append("--refresh-routing: model-routing.md's Source: line does not resolve to a file here; "
                         "fix the Source line or refresh the table by hand")
    if src:  # one source of truth: the room's table must equal its Source's (the seed's), row for row
        theirs, ours = parse_routing(src.read_text(encoding="utf-8")), routing_table(room)
        drift = sorted(k for k in set(theirs) | set(ours) if theirs.get(k) != ours.get(k))
        if drift:
            fails.append(f"model-routing.md differs from its Source {src} on: {', '.join(drift)}; "
                         "run `doctor --refresh-routing`")
    else:
        m = re.search(r"^Checked:\s*(\d{4}-\d{2}-\d{2})", read(room, "model-routing.md"), re.M)
        if not m or now - hook._parse_time(m.group(1) + " 00:00") > dt.timedelta(days=ROUTING_MAX_AGE_DAYS):
            fails.append("model-routing.md Checked is missing or older than 14 days and its Source does "
                         "not resolve here: refresh it from the Source by hand, or fix the Source line")
    try:
        sess = read(room, "manager.session").strip()
    except (SystemExit, OSError, UnicodeDecodeError) as exc:
        sess, _ = "", fails.append(str(exc))
    if not re.fullmatch(r"[A-Za-z0-9-]{1,128}", sess):
        fails.append("no valid manager.session: the launch gate checks nothing until the manager "
                     "session is bound; start it named (`-n <agent_id>`) with the SessionStart hook "
                     "registered, or run /clear inside it")
    if args.fix_ledger:
        n = fix_ledger(room)
        print(f"moved {n} ledger row(s) into the ledger table" if n else "ledger layout ok")
    bad = misfiled_rows(read(room, "sweeps.md"))
    if bad:
        fails.append(f"{len(bad)} ledger row(s) sit outside the ledger table in sweeps.md (lines "
                     f"{', '.join(str(i + 1) for i in bad[:8])}{'…' if len(bad) > 8 else ''}): the scripts "
                     "never read them, so the cutoff is wrong; run `doctor --fix-ledger`")
    try:
        pending = load_pending(room)
    except SystemExit as exc:
        pending, _ = None, fails.append(str(exc))
    if pending:
        started = hook._parse_time(pending.get("started", "1970-01-01 00:00"))
        if now - started > dt.timedelta(minutes=PENDING_STALE_MIN):
            fails.append(f"an open sweep from {stamp(started)} UTC was never closed")
    settings = Path(args.settings).expanduser() if args.settings else None
    if settings:
        text = settings.read_text(encoding="utf-8") if settings.is_file() else ""
        for needle, what in (("manager_hook.py", "SessionStart manager_hook.py"),
                             ("manager_ctl.py", "PreToolUse manager_ctl.py pretool")):
            if needle not in text:
                fails.append(f"hook not registered in {settings}: {what} (ask the dev; snippet in First run)")
                continue
            named = hook_script_paths(text, needle)
            if named and str(_HERE / needle) not in {os.path.realpath(p) for p in named}:
                fails.append(f"{what} in {settings} runs {', '.join(sorted(named))}, not this skill's "
                             f"{_HERE / needle} (project moved or renamed?): the gate does not cover this "
                             "manager; ask the dev to re-render and re-register the snippet")
    crashes = recent_crashes(room, now)
    if crashes:
        fails.append(f"the launch gate crashed {len(crashes)} time(s) in 24 h and allowed those calls "
                     f"unchecked (last: {crashes[-1].split(chr(9), 3)[-1][:160]}); fix it, then clear "
                     "the GATE row on the board")
    warns = []
    with contextlib.suppress(SystemExit, OSError, ValueError):
        watch = load_watch(room)
        if routines_cfg(watch):
            cal = watch.get("calendar", {})
            start = last_start(cal, now)
            if start and to_local(cal, start).date() == to_local(cal, now).date() and now - start > MORNING_LATE \
                    and not any(n == "morning" and t >= start for t, n in routine_rows(room)):
                fails.append(f"no morning routine this workday and the start was over 2 h ago: "
                             f"run `{ctl_cmd('sweep', '--room', room, '--routine', 'morning')}`")
            if missed_eod(room, cal, now):
                warns.append("the previous workday had sweeps and no eod: this morning runs its checks")
    for f in fails:
        print(f"FAIL {f}")
    for w in warns:
        print(f"WARN {w}")
    if retro_due(room, now):
        print(f"RETRO DUE: {ctl_cmd('retro', '--room', room)}")
    print("doctor: ok" if not fails else f"doctor: {len(fails)} problem(s)")
    return 1 if fails else 0


# ---------------------------------------------------------------- lane scripts
def _run(argv: list, cwd=None, timeout: int = 60):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout, cwd=cwd)


def _git(worktree: str, *a: str) -> str:
    r = _run(["git", "-C", worktree, *a])
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(a)}: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout.strip()


def next_brief(room: Path, short: str, pr: int) -> tuple:
    d = room / "briefs"
    k = 1
    while (d / f"{short}-{pr}-push{k}.md").exists():
        k += 1
    return d / f"{short}-{pr}-push{k}.md", k


def add_roster_row(room: Path, row: str) -> None:
    text = read(room, "workers.md")
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if re.match(r"^\|[\s:|-]+\|\s*$", ln) and i > 0 and lines[i - 1].lstrip().startswith("|"):
            lines.insert(i + 1, row)
            write_atomic(room, "workers.md", "\n".join(lines) + "\n")
            return
    append(room, "workers.md", ("" if text.endswith("\n") or not text else "\n") + row + "\n")


def cmd_brief(args) -> int:
    room, wt = Path(args.room), str(Path(args.worktree).expanduser())
    short = args.repo.split("/")[-1]
    hexre = r"[0-9a-fA-F]{7,40}"
    if not re.fullmatch(hexre, args.sha) or (args.parent and not re.fullmatch(hexre, args.parent)):
        print("refused: --sha/--parent must be 7-40 hex characters", file=sys.stderr)
        return 2
    try:
        top = os.path.realpath(_git(wt, "rev-parse", "--show-toplevel"))
        head = _git(wt, "rev-parse", "HEAD")
        branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
        full = _git(wt, "rev-parse", "--verify", args.sha + "^{commit}")
        parent = _git(wt, "rev-parse", "--verify", args.parent + "^{commit}") if args.parent else ""
        ancestor = True
        if parent:
            anc = _run(["git", "-C", wt, "merge-base", "--is-ancestor", parent, head])
            if anc.returncode not in (0, 1):
                raise RuntimeError((anc.stderr or "merge-base failed").strip()[:200])
            ancestor = anc.returncode == 0
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"refused: cannot read {wt}: {exc}", file=sys.stderr)
        return 2
    if os.path.realpath(wt) != top:
        print(f"refused: {wt} is not a worktree root (git says {top})", file=sys.stderr)
        return 2
    if head != full:
        print(f"refused: worktree HEAD is {head[:8]}, not --sha {args.sha[:8]}; fix the SHA or commit first",
              file=sys.stderr)
        return 2
    if branch != args.branch:
        print(f"refused: worktree is on branch {branch!r}, not --branch {args.branch!r}", file=sys.stderr)
        return 2
    if not ancestor:
        print(f"refused: --parent {parent[:8]} is not an ancestor of {head[:8]} (not a fast-forward "
              "from it); merge or fix --parent", file=sys.stderr)
        return 2
    if not args.approval.strip():
        print("refused: --approval '<go id>' is required (the push needs the developer's go; the charter's "
              "standing grants are free text this script cannot verify)", file=sys.stderr)
        return 2
    path, k = next_brief(room, short, args.pr)
    slug = f"{short}-{args.pr}-push{k}"
    qref = shlex.quote(f"refs/heads/{args.branch}")
    qpush = shlex.quote(f"HEAD:refs/heads/{args.branch}")
    remote_check = (f"`git ls-remote origin {qref}` shows `{parent}`" if parent else
                    f"`git ls-remote origin {qref}` shows the branch (record its sha)")
    body = f"""Kind: mechanical
Model: haiku · Effort: low
Approval: {args.approval.strip()}
Task: push the finished commit of {args.repo} PR #{args.pr}, branch `{args.branch}`, to origin. Nothing else.
Worktree: {wt}  (run every command below with this as the working directory; plain git, no `&&`).
Pre-checks (any failure: stop and return `BLOCKED: <which check, raw output>`; do not push):
1. `git rev-parse --show-toplevel` prints {top} and `git rev-parse HEAD` prints {head}.
2. `git status --porcelain` is empty.
3. {remote_check}.
Push: `git push origin {qpush}`. Never `--force`, never `--no-verify`.
Post-check: `git ls-remote origin {qref}` shows {head}.
Return fields: `PUSHED <sha>` with the raw ls-remote line, or `BLOCKED: <reason>`.
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    add_roster_row(room, f"| sub:{slug} | push · briefs/{path.name} | haiku · low | "
                         f"{args.repo}#{args.pr} · push pending | {head[:8]} | launching | {stamp(now_utc())} | 0 |")
    print(f"brief written: {path}\nroster row added (state: launching)")
    return 0


_THREADS_Q = ("query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){"
              "headRefOid reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor}"
              "nodes{id isResolved comments(first:100){pageInfo{hasNextPage} nodes{databaseId}}}}}}}")
_READ_ERRS = (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError)


def pr_threads(repo: str, pr: int) -> tuple:
    owner, _, name = repo.partition("/")
    threads, cursor, head = [], "", ""
    for _ in range(200):  # 20,000 threads: a bound, not a limit anyone reaches
        argv = ["gh", "api", "graphql", "-f", f"query={_THREADS_Q}", "-F", f"o={owner}", "-F", f"r={name}",
                "-F", f"n={pr}"]
        if cursor:
            argv += ["-F", f"c={cursor}"]
        node = json.loads(_gh_json(argv))["data"]["repository"]["pullRequest"]
        head = node["headRefOid"]
        page = node["reviewThreads"]
        for t in page["nodes"]:
            if t["comments"]["pageInfo"]["hasNextPage"]:
                raise RuntimeError(f"thread {t['id']} has over 100 comments; cannot map every comment id")
        threads += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return head, threads
        cursor = page["pageInfo"]["endCursor"]
    raise RuntimeError("too many review threads to page through")


def cmd_reply(args) -> int:
    pairs = []
    for raw in args.replies:
        cid, sep, body = raw.partition("|")
        if not sep or not cid.strip().isdigit() or not body.strip():
            print(f"refused: {raw[:40]!r} is not '<comment_id>|<body>'", file=sys.stderr)
            return 2
        pairs.append((int(cid), body.strip()))
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", args.head):
        print("refused: --head must be a commit SHA prefix", file=sys.stderr)
        return 2
    try:
        head, threads = pr_threads(args.repo, args.pr)
    except _READ_ERRS as exc:
        print(f"refused: cannot read PR #{args.pr}: {exc}", file=sys.stderr)
        return 2
    if not head.lower().startswith(args.head.lower()):
        print(f"refused: PR #{args.pr} head is {head[:8]}, not {args.head[:8]}; re-check before replying",
              file=sys.stderr)
        return 2
    by_comment = {c["databaseId"]: t for t in threads for c in t["comments"]["nodes"]}
    unknown = [c for c, _ in pairs if c not in by_comment]
    if unknown:
        print(f"refused: no review thread holds comment id(s) {', '.join(map(str, unknown))}", file=sys.stderr)
        return 2
    for cid, body in pairs:
        t = by_comment[cid]
        print(f"{'reply' if args.yes else 'would reply'} to {cid} ({'resolved' if t['isResolved'] else 'open'} "
              f"thread {t['id']}): {body[:70]}{'...' if len(body) > 70 else ''}")
    if not args.yes:
        print(f"dry run: nothing posted; {sum(not t['isResolved'] for t in threads)} thread(s) open. "
              "Re-run with --yes to post and resolve.")
        return 0
    for cid, body in pairs:
        try:
            _gh_json(["gh", "api", "graphql", "-f",
                      "query=mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:"
                      "{pullRequestReviewThreadId:$t,body:$b}){comment{id}}}",
                      "-F", f"t={by_comment[cid]['id']}", "-f", f"b={body}"])
            _gh_json(["gh", "api", "graphql", "-f",
                      "query=mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}",
                      "-F", f"t={by_comment[cid]['id']}"])
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"failed on comment {cid}: {exc}; earlier replies were posted", file=sys.stderr)
            return 1
        print(f"replied and resolved {cid}")
    try:
        _, after = pr_threads(args.repo, args.pr)
        print(f"open threads: {sum(not t['isResolved'] for t in after)}")
    except _READ_ERRS as exc:
        print(f"open threads: UNVERIFIED ({exc})")
    return 0


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["pretool"]:
        return pretool_main(argv)
    if hook is None:
        raise SystemExit(f"refused: manager_hook.py next to {_HERE / 'manager_ctl.py'} did not load "
                         f"({_HOOK_ERROR}); re-copy the skill")
    return _main(argv)


def _own_project():
    """manager_hook.own_project for this script, without the sibling (the crash path must not
    need it): the project of `<project>/.claude/skills/<skill>/assets/`, never `~/.claude`."""
    skills = Path(os.path.abspath(__file__)).parent.parent.parent
    if skills.name != "skills" or skills.parent.name != ".claude":
        return None
    if os.path.realpath(str(skills.parent)) == os.path.realpath(str(Path.home() / ".claude")):
        return None
    return skills.parent.parent


def anchor_room(arg: str, project_arg: str = "") -> Path:
    """Like manager_hook.py: a relative room is the project's (the hook's cwd may differ), and the
    project is the one this script is rendered into before $CLAUDE_PROJECT_DIR, so a session from
    another project sharing the settings file reads THIS manager's room and is never gated."""
    room = Path(os.path.expanduser(arg))
    if room.is_absolute():
        return room
    project = (Path(project_arg) if project_arg else None) or _own_project() or (Path(os.environ["CLAUDE_PROJECT_DIR"])
                                 if os.environ.get("CLAUDE_PROJECT_DIR") else None)
    return project / room if project else room


def pretool_main(argv: list) -> int:
    """The hook entry point. Never exits non-zero (exit 2 would block the call): a bad flag, a
    bad room or a crash anywhere allows the call and alerts."""
    try:
        return _main(argv)
    except BaseException as exc:  # noqa: BLE001 — argparse's SystemExit included
        room = project = ""
        for i, a in enumerate(argv):
            if a == "--room" and i + 1 < len(argv):
                room = argv[i + 1]
            elif a.startswith("--room="):
                room = a.split("=", 1)[1]
            elif a == "--project" and i + 1 < len(argv):
                project = argv[i + 1]
            elif a.startswith("--project="):
                project = a.split("=", 1)[1]
        if not room:
            sys.stderr.write(f"rep-kit launch gate ERROR (no --room; call allowed unchecked): {exc!r}\n")
            return 0
        room_p = anchor_room(room, project)
        if isinstance(exc, SystemExit) and _ARG_ERROR:
            exc = ValueError(f"bad hook flags: {_ARG_ERROR}")
        try:
            data = json.loads(sys.stdin.read() or "{}")
        except BaseException:  # noqa: BLE001
            data = {}
        try:
            if isinstance(data, dict) and data and room_p.is_dir() and not is_manager(room_p, data):
                return 0  # another session's call: never alert it about the manager's gate
        except BaseException:  # noqa: BLE001 — unsure who is calling: alert
            pass
        try:
            return gate_crash(room_p, data if isinstance(data, dict) else {}, "PreToolUse", exc)
        except BaseException:  # noqa: BLE001
            return 0


_ARG_ERROR = ""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # keep argparse's text for the gate's crash alert
        global _ARG_ERROR
        _ARG_ERROR = message
        super().error(message)


def _main(argv: list) -> int:
    ap = _Parser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pretool", "launch-check", "sweep", "close", "note", "cadence", "sources", "retro", "doctor",
                 "wait", "card", "wake", "brief", "reply", "closeout"):
        p = sub.add_parser(name)
        p.add_argument("--room", required=name not in ("reply", "closeout"), default="")
        p.add_argument("--project", default="", help="project dir the room is anchored to")
        if name == "brief":
            p.add_argument("action", choices=("push",))
            p.add_argument("--pr", type=int, required=True)
            p.add_argument("--repo", required=True, help="OWNER/REPO")
            p.add_argument("--worktree", required=True)
            p.add_argument("--branch", required=True)
            p.add_argument("--sha", required=True)
            p.add_argument("--parent", default="", help="the remote head the push must start from")
            p.add_argument("--approval", default="", help="the go id that authorises the push (required)")
        if name == "closeout":
            p.add_argument("--repo-dir", required=True, help="the repo's main checkout (on main, clean)")
            p.add_argument("--branch", required=True, help="the merged branch to close out")
            p.add_argument("--apply", action="store_true", help="execute the plan (default is a dry run)")
        if name == "reply":
            p.add_argument("--pr", type=int, required=True)
            p.add_argument("--repo", required=True, help="OWNER/REPO")
            p.add_argument("--head", required=True, help="the PR head SHA (8 chars) the replies were written for")
            p.add_argument("--yes", action="store_true", help="post and resolve (default is a dry run)")
            p.add_argument("replies", nargs="+", metavar="COMMENT_ID|BODY")
        if name == "wait":
            p.add_argument("action", choices=("sync", "add", "nudged", "hold", "done", "list"))
            p.add_argument("id", nargs="?", default="")
            p.add_argument("--who", default="")
            p.add_argument("--what", default="")
            p.add_argument("--since", default="", help="UTC 'YYYY-MM-DD HH:MM' (default now)")
            p.add_argument("--draft", default="", help="the nudge's draft id")
            p.add_argument("--until", default="", help="UTC 'YYYY-MM-DD HH:MM'")
            p.add_argument("--why", default="")
            p.add_argument("--due", action="store_true", help="only waits whose nudge is due")
        if name == "card":
            p.add_argument("--routine", required=True, choices=ROUTINES)
            p.add_argument("--state", default="STATE.md", help="board file in the room")
            p.add_argument("--set", action="append", default=[], metavar="ID=N",
                           help="the count you read yourself (also given to close)")
            p.add_argument("--unverified", action="append", default=[], metavar="ID=WHY")
        if name == "wake":
            p.add_argument("--poll", type=float, default=60.0, help="wall-clock poll seconds")
        if name == "pretool":
            p.add_argument("--agent-id", default="")
            p.add_argument("--claude-cmd", default="claude")
        if name == "launch-check":
            p.add_argument("--brief", required=True)
            p.add_argument("--model")
            p.add_argument("--effort")
        if name == "sweep":
            p.add_argument("--force", action="store_true", help="discard an open sweep")
            p.add_argument("--routine", default="auto", choices=("auto", "none") + ROUTINES,
                           help="auto: the routine due now (references/routines.md)")
        if name == "close":
            p.add_argument("--set", action="append", default=[], metavar="ID=N")
            p.add_argument("--unverified", action="append", default=[], metavar="ID=WHY")
            p.add_argument("--items", default="none")
            p.add_argument("--trigger", default="wakeup")
            p.add_argument("--hot", default="", help="why the next sweep must be soon (CI running, human waiting)")
            p.add_argument("--no-render", action="store_true", help="do not refresh board.html")
            p.add_argument("--stamp", default="", metavar="SUMMARY",
                           help="when close would refuse (exit 4) only because the board was not written this "
                                "sweep, rewrite its first line to `updated <UTC>Z · SUMMARY` and go on")
        if name in ("close", "doctor"):
            p.add_argument("--state", default="STATE.md", help="board file in the room")
        if name == "note":
            p.add_argument("--trigger", required=True)
            p.add_argument("--text", required=True)
        if name == "cadence":
            p.add_argument("--hot", default="")
        if name == "retro":
            p.add_argument("--hours", type=int, default=24)
        if name == "doctor":
            p.add_argument("--settings", default="", help="the .claude/settings.local.json with the hooks")
            p.add_argument("--refresh-routing", action="store_true",
                           help="copy the Kind table from model-routing.md's Source (the seed table)")
            p.add_argument("--fix-ledger", action="store_true",
                           help="move ledger rows found outside the ledger table back into it")
    args = ap.parse_args(argv)
    if args.room:
        args.room = str(anchor_room(args.room, args.project))
    return _COMMANDS[args.cmd](args)


_COMMANDS = {"pretool": cmd_pretool, "launch-check": cmd_launch_check, "sweep": cmd_sweep,
             "close": cmd_close, "note": cmd_note, "cadence": cmd_cadence, "sources": cmd_sources,
             "retro": cmd_retro, "doctor": cmd_doctor, "wait": cmd_wait, "card": cmd_card, "wake": cmd_wake,
             "brief": cmd_brief, "reply": cmd_reply, "closeout": cmd_closeout}


if __name__ == "__main__":
    sys.exit(main())

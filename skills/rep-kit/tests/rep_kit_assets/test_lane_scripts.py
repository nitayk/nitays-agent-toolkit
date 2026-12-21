"""manager_ctl.py lane scripts: close stamps + renders, `brief push`, `reply`. No network: gh is a fake on PATH."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from .test_manager_ctl import CTL, make_room, run  # shared harness

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
state = json.load(open(os.environ["FAKE_GH_STATE"]))
open(os.environ["FAKE_GH_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
if args[:2] == ["api", "graphql"] and any("resolveReviewThread" in a for a in args):
    for t in state["threads"]:
        if any(a == "t=" + t["id"] for a in args):
            t["isResolved"] = True
    json.dump(state, open(os.environ["FAKE_GH_STATE"], "w"))
    print("{}")
elif args[:2] == ["api", "graphql"] and any("addPullRequestReviewThreadReply" in a for a in args):
    print("{}")
elif args[:2] == ["api", "graphql"]:
    cur = next((a[2:] for a in args if a.startswith("c=")), "")
    size, start = state.get("page", 100), int(cur or 0)
    chunk = state["threads"][start:start + size]
    nxt = start + size
    print(json.dumps({"data": {"repository": {"pullRequest": {"headRefOid": state["head"],
          "reviewThreads": {"pageInfo": {"hasNextPage": nxt < len(state["threads"]), "endCursor": str(nxt)},
                            "nodes": chunk}}}}}))
else:
    print("{}")
'''


def gh_env(tmp_path: Path, head: str, threads: list, page: int = 100) -> dict:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "gh_state.json").write_text(json.dumps({"head": head, "threads": threads, "page": page}))
    return {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_GH_STATE": str(tmp_path / "gh_state.json"),
            "FAKE_GH_LOG": str(tmp_path / "gh.log")}


def thread(tid: str, cid: int, resolved: bool = False) -> dict:
    return {"id": tid, "isResolved": resolved,
            "comments": {"pageInfo": {"hasNextPage": False}, "nodes": [{"databaseId": cid}]}}


def reply(env: dict, *args: str):
    return subprocess.run([sys.executable, str(CTL), "reply", *args], capture_output=True, text=True, env=env, timeout=60)


HEAD = "abcdef0123456789abcdef0123456789abcdef01"


def test_reply_is_a_dry_run_without_yes(tmp_path: Path) -> None:
    env = gh_env(tmp_path, HEAD, [thread("T1", 11), thread("T2", 22)])
    r = reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "11|fixed in abc")
    assert r.returncode == 0 and "dry run" in r.stdout and "2 thread(s) open" in r.stdout
    assert "replies" not in (tmp_path / "gh.log").read_text()  # only the read query ran


def test_reply_posts_resolves_and_counts_open_threads(tmp_path: Path) -> None:
    env = gh_env(tmp_path, HEAD, [thread("T1", 11), thread("T2", 22)])
    r = reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "--yes", "11|fixed, thanks")
    assert r.returncode == 0 and "replied and resolved 11" in r.stdout and "open threads: 1" in r.stdout
    log = (tmp_path / "gh.log").read_text()
    assert "addPullRequestReviewThreadReply" in log and "t=T1" in log and "b=fixed, thanks" in log
    assert "/replies" not in log  # the REST reply endpoint rejects follow-up comment ids


def test_reply_to_a_follow_up_comment_posts_through_the_thread(tmp_path: Path) -> None:
    t = thread("T1", 11)
    t["comments"]["nodes"].append({"databaseId": 12})
    env = gh_env(tmp_path, HEAD, [t])
    r = reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "--yes", "12|ok")
    assert r.returncode == 0 and "replied and resolved 12" in r.stdout
    assert "/replies" not in (tmp_path / "gh.log").read_text()


def test_reply_pages_past_the_first_100_threads(tmp_path: Path) -> None:
    threads = [thread(f"T{i}", 100 + i, resolved=i < 3) for i in range(5)]
    env = gh_env(tmp_path, HEAD, threads, page=2)
    r = reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "104|late")
    assert r.returncode == 0, r.stderr
    assert "2 thread(s) open" in r.stdout


def test_reply_refuses_a_moved_head(tmp_path: Path) -> None:
    env = gh_env(tmp_path, HEAD, [thread("T1", 11)])
    r = reply(env, "--pr", "5", "--repo", "o/r", "--head", "deadbeef", "--yes", "11|x")
    assert r.returncode == 2 and "head is abcdef01" in r.stderr
    assert "replies" not in (tmp_path / "gh.log").read_text()


def test_reply_refuses_unknown_comment_and_bad_pair(tmp_path: Path) -> None:
    env = gh_env(tmp_path, HEAD, [thread("T1", 11)])
    assert reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "99|x").returncode == 2
    assert reply(env, "--pr", "5", "--repo", "o/r", "--head", HEAD[:8], "no-separator").returncode == 2


def git(wt: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(wt), *a], capture_output=True, text=True, check=True).stdout.strip()


def make_worktree(tmp_path: Path) -> tuple:
    wt = tmp_path / "wt"
    wt.mkdir()
    git(wt, "init", "-q", "-b", "feat/x")
    git(wt, "config", "user.email", "t@t")
    git(wt, "config", "user.name", "t")
    git(wt, "config", "commit.gpgsign", "false")
    (wt / "a").write_text("1")
    git(wt, "add", "a")
    git(wt, "commit", "-q", "-m", "one")
    first = git(wt, "rev-parse", "HEAD")
    (wt / "a").write_text("2")
    git(wt, "commit", "-q", "-am", "two")
    return wt, first, git(wt, "rev-parse", "HEAD")


def brief(room: Path, wt: Path, sha: str, *extra: str, branch: str = "feat/x"):
    return run(room, "brief", "push", "--pr", "7", "--repo", "Org/thing", "--worktree", str(wt), "--branch", branch,
               "--sha", sha, *extra)


def test_brief_push_writes_brief_and_roster_row(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    wt, first, head = make_worktree(tmp_path)
    r = brief(room, wt, head[:10], "--parent", first, "--approval", "go 12-15 [544]")
    assert r.returncode == 0, r.stderr
    text = (room / "briefs" / "thing-7-push1.md").read_text()
    assert text.startswith("Kind: mechanical\nModel: haiku · Effort: low\n")
    assert head in text and first in text and "go 12-15 [544]" in text and "--force" in text
    assert "launching" in (room / "workers.md").read_text() and "thing-7-push1" in (room / "workers.md").read_text()
    assert run(room, "launch-check", "--brief", str(room / "briefs" / "thing-7-push1.md")).returncode == 0
    assert brief(room, wt, head, "--parent", first, "--approval", "go 12-15 [545]").returncode == 0
    assert (room / "briefs" / "thing-7-push2.md").is_file()


def test_brief_push_requires_an_explicit_approval(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    wt, first, head = make_worktree(tmp_path)
    r = brief(room, wt, head, "--parent", first)
    assert r.returncode == 2 and "--approval" in r.stderr
    assert not (room / "briefs").exists() or not list((room / "briefs").iterdir())


def test_brief_push_quotes_a_branch_with_shell_metacharacters(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    wt, first, head = make_worktree(tmp_path)
    git(wt, "checkout", "-q", "-b", "fix/$USER")
    r = brief(room, wt, head, "--parent", first, "--approval", "go 1", branch="fix/$USER")
    assert r.returncode == 0, r.stderr
    text = (room / "briefs" / "thing-7-push1.md").read_text()
    assert "'refs/heads/fix/$USER'" in text and "'HEAD:refs/heads/fix/$USER'" in text
    assert "origin refs/heads/fix/$USER" not in text and "origin HEAD:refs/heads/fix/$USER" not in text


def test_brief_push_refuses_mismatches(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    wt, first, head = make_worktree(tmp_path)
    assert "not --sha" in brief(room, wt, first).stderr
    assert "branch" in brief(room, wt, head, branch="other").stderr
    git(wt, "checkout", "-q", "-b", "side", first)
    (wt / "b").write_text("x")
    git(wt, "add", "b")
    git(wt, "commit", "-q", "-m", "side")
    side = git(wt, "rev-parse", "HEAD")
    git(wt, "checkout", "-q", "feat/x")
    assert "not an ancestor" in brief(room, wt, head, "--parent", side).stderr
    assert not (room / "briefs").exists() or not list((room / "briefs").iterdir())


def test_close_stamps_state_and_renders_before_the_row(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    run(room, "sweep")
    assert run(room, "close").returncode == 0
    assert (room / "STATE.md").read_text().splitlines()[0].count("updated 2026-12-01 10:00Z") == 1
    assert (room / "board.html").is_file()


def test_close_no_render_skips_the_board(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    run(room, "sweep")
    assert run(room, "close", "--no-render").returncode == 0
    assert not (room / "board.html").exists()


def test_stamp_does_not_satisfy_the_unwritten_board_guard(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    run(room, "sweep")
    assert run(room, "close", "--items", "PR #1 merged -> x").returncode == 4
    assert "<date/time>" in (room / "STATE.md").read_text()


def test_close_stamp_rewrites_the_header_and_closes(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    run(room, "sweep")
    r = run(room, "close", "--items", "PR #1 merged -> x", "--stamp", "PR #1 merged, nothing else")
    assert r.returncode == 0, r.stderr
    first = (room / "STATE.md").read_text().splitlines()[0]
    assert "updated 2026-12-01 10:00Z · PR #1 merged, nothing else" in first and "<date/time>" not in first
    assert (room / "board.html").is_file()
    assert not (room / "sweep.pending.json").exists()


def test_close_without_stamp_still_refuses_and_names_the_flag(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    run(room, "sweep")
    r = run(room, "close", "--items", "PR #1 merged -> x")
    assert r.returncode == 4 and "--stamp" in r.stderr
    assert "<date/time>" in (room / "STATE.md").read_text()
    assert (room / "sweep.pending.json").exists()


def _closeout_repos(tmp_path: Path):
    origin, main, wt = tmp_path / "origin.git", tmp_path / "main", tmp_path / "wt"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(main))
    git(main, "config", "user.email", "t@t")
    git(main, "config", "user.name", "t")
    (main / "a").write_text("1")
    git(main, "add", "a")
    git(main, "commit", "-q", "-m", "init")
    git(main, "push", "-q", "origin", "main")
    git(main, "worktree", "add", "-q", "-b", "feat/x", str(wt))
    (wt / "b").write_text("2")
    git(wt, "add", "b")
    git(wt, "commit", "-q", "-m", "work")
    return origin, main, wt


def closeout(main: Path, branch: str = "feat/x", apply: bool = True):
    return subprocess.run([sys.executable, str(CTL), "closeout", "--repo-dir", str(main), "--branch", branch,
                           *(["--apply"] if apply else [])],
                          capture_output=True, text=True, timeout=60)


def test_closeout_refuses_an_unmerged_branch(tmp_path: Path) -> None:
    _, main, wt = _closeout_repos(tmp_path)
    r = closeout(main)
    assert r.returncode == 2 and "not on origin/main" in r.stderr
    assert wt.is_dir() and git(main, "branch", "--list", "feat/x")


def test_closeout_cleans_up_after_a_merge(tmp_path: Path) -> None:
    origin, main, wt = _closeout_repos(tmp_path)
    git(wt, "push", "-q", "origin", "feat/x")
    other = tmp_path / "other"  # merge on the remote side, as GitHub does
    git(tmp_path, "clone", "-q", str(origin), str(other))
    git(other, "config", "user.email", "t@t")
    git(other, "config", "user.name", "t")
    git(other, "merge", "-q", "--no-ff", "-m", "merge", "origin/feat/x")
    git(other, "push", "-q", "origin", "main")
    git(main, "fetch", "-q", "origin")
    r = closeout(main)
    assert r.returncode == 0, r.stderr
    assert "removed worktree" in r.stdout and "deleted local branch feat/x" in r.stdout and "fast-forwarded main" in r.stdout
    assert not wt.exists() and not git(main, "branch", "--list", "feat/x")
    assert (main / "b").is_file()


def _merged_on_origin(tmp_path: Path):
    origin, main, wt = _closeout_repos(tmp_path)
    git(wt, "push", "-q", "origin", "feat/x")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    git(other, "config", "user.email", "t@t")
    git(other, "config", "user.name", "t")
    git(other, "merge", "-q", "--no-ff", "-m", "merge", "origin/feat/x")
    git(other, "push", "-q", "origin", "main")
    git(main, "fetch", "-q", "origin")
    return origin, main, wt


def test_closeout_dry_run_deletes_nothing(tmp_path: Path) -> None:
    _, main, wt = _merged_on_origin(tmp_path)
    r = closeout(main, apply=False)
    assert r.returncode == 0, r.stderr
    assert "closeout plan" in r.stdout and str(wt) in r.stdout and "dry run" in r.stdout
    assert wt.is_dir() and git(main, "branch", "--list", "feat/x")


def test_closeout_refuses_diverged_main_before_deleting(tmp_path: Path) -> None:
    _, main, wt = _merged_on_origin(tmp_path)
    (main / "local").write_text("x")  # clean main, but with a local commit origin lacks
    git(main, "add", "local")
    git(main, "commit", "-q", "-m", "local only")
    r = closeout(main)
    assert r.returncode == 2 and "cannot fast-forward" in r.stderr
    assert wt.is_dir() and git(main, "branch", "--list", "feat/x")
    assert closeout(main).returncode == 2  # a retry fails the same way, not on a missing branch


def test_closeout_refuses_a_dirty_worktree_or_main_checkout(tmp_path: Path) -> None:
    origin, main, wt = _closeout_repos(tmp_path)
    git(wt, "push", "-q", "origin", "feat/x")
    git(main, "fetch", "-q", "origin")
    git(main, "push", "-q", "origin", "feat/x:main")
    git(main, "fetch", "-q", "origin")
    (wt / "dirty").write_text("x")
    r = closeout(main)
    assert r.returncode == 2 and "not clean" in r.stderr and wt.is_dir()
    (wt / "dirty").unlink()
    (main / "dirty").write_text("x")
    r = closeout(main)
    assert r.returncode == 2 and "uncommitted" in r.stderr and wt.is_dir()


def test_sweep_warns_on_watch_json_drift(tmp_path: Path) -> None:
    import shutil
    skill = tmp_path / "skill"  # a rendered skill: assets/ next to templates/watch.json
    shutil.copytree(CTL.parent, skill / "assets")
    (skill / "templates").mkdir()
    cmd = {"kind": "cmd", "event": True}
    (skill / "templates" / "watch.json").write_text(json.dumps({"sources": [
        {"id": "prs-merged", "argv": ["gh", "search", "prs", "--owner", "o"], **cmd},
        {"id": "mailbox", "argv": ["python3", "m"], **cmd}, {"id": "new-one", "argv": ["x"], **cmd}]}))
    room = make_room(tmp_path, sources=[{"id": "prs-merged", "argv": ["gh", "search", "prs"], **cmd},
                                        {"id": "mailbox", "argv": ["python3", "m"], **cmd},
                                        {"id": "mine-only", "argv": ["true"], **cmd}])
    before = (room / "watch.json").read_text()
    env = {**os.environ, "REP_KIT_HOOK_NOW": "2026-12-01 10:00"}
    env.pop("CLAUDE_PROJECT_DIR", None)
    r = subprocess.run([sys.executable, str(skill / "assets" / "manager_ctl.py"), "sweep", "--room", str(room)],
                       capture_output=True, text=True, env=env, timeout=60)
    warn = [ln for ln in r.stdout.splitlines() if ln.startswith("WARN: watch.json")]
    assert len(warn) == 1, r.stdout
    assert "missing from the room: new-one" in warn[0] and "only in the room: mine-only" in warn[0]
    assert "argv changed: prs-merged" in warn[0] and "mailbox" not in warn[0]
    assert (room / "watch.json").read_text() == before  # never edits the room file


def test_sweep_is_quiet_without_a_template(tmp_path: Path) -> None:
    room = make_room(tmp_path)
    assert "WARN: watch.json" not in run(room, "sweep").stdout

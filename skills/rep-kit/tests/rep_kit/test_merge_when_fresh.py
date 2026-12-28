"""merge_when_fresh.sh against a stub `gh` on PATH: it merges only a PR whose
head, checks and merge state are still what the rep checked."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[2] / "scripts" / "merge_when_fresh.sh")
HEAD = "0123456789abcdef0123456789abcdef01234567"
GREEN = [
    {"__typename": "CheckRun", "name": "validate", "status": "COMPLETED", "conclusion": "SUCCESS"},
    {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SKIPPED"},
    {"__typename": "StatusContext", "context": "review-bot", "state": "SUCCESS"},
]

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
if [ "$1 $2" = "pr view" ]; then cat "$GH_VIEW_JSON"; fi
if [ "$1" = "api" ]; then
  case "$*" in
    */protection/*) [ -n "${GH_PROT_FAIL:-}" ] && { echo "$GH_PROT_FAIL" >&2; exit 1; }; cat "$GH_REQUIRED" ;;
    */check-runs*) cat "$GH_RUNS" ;;
    */rules/*) [ -n "${GH_RULES_FAIL:-}" ] && { echo "$GH_RULES_FAIL" >&2; exit 1; }
      case "$*" in *--paginate*) cat "$GH_RULES" ;; *) head -n 1 "$GH_RULES" ;; esac ;;
  esac
fi
"""


def run(tmp_path: Path, *args: str, head: str = HEAD, state: str = "CLEAN",
        checks: list | None = None, required: str = "validate\nlint\nreview-bot\n",
        prot_fail: str = "", runs: str = "", rules: str = "", rules_fail: str = "",
        base: str = "main") -> tuple[subprocess.CompletedProcess, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(STUB, encoding="utf-8")
    gh.chmod(0o755)
    view = tmp_path / "view.json"
    view.write_text(json.dumps({"headRefOid": head, "mergeStateStatus": state,
                                "baseRefName": base,
                                "statusCheckRollup": GREEN if checks is None else checks}))
    (tmp_path / "req.txt").write_text(required)
    (tmp_path / "runs.txt").write_text(runs)
    (tmp_path / "rules.txt").write_text(rules)
    log = tmp_path / "gh.log"
    log.write_text("")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "GH_LOG": str(log), "GH_VIEW_JSON": str(view), "GH_REQUIRED": str(tmp_path / "req.txt"),
           "GH_RUNS": str(tmp_path / "runs.txt"), "GH_RULES": str(tmp_path / "rules.txt"),
           **({"GH_PROT_FAIL": prot_fail} if prot_fail else {}),
           **({"GH_RULES_FAIL": rules_fail} if rules_fail else {})}
    proc = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)
    return proc, log.read_text().splitlines()


def merges(log: list[str]) -> list[str]:
    return [line for line in log if line.startswith("pr merge")]


def assert_refused(proc: subprocess.CompletedProcess, log: list[str], why: str) -> None:
    assert proc.returncode == 1
    lines = proc.stdout.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("REFUSED:"), proc.stdout
    assert why in lines[0]
    assert merges(log) == []


def test_fresh_green_merges_with_match_head_commit(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD[:7])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert merges(log) == [f"pr merge 42 -R org/repo --match-head-commit {HEAD} --merge"]
    assert "--auto" not in log[-1] and "--force" not in log[-1]


def test_head_moved_refuses(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", "deadbeef")
    assert_refused(proc, log, "head moved")


@pytest.mark.parametrize("check, why", [
    ({"__typename": "CheckRun", "name": "validate", "status": "COMPLETED",
      "conclusion": "FAILURE"}, "validate=FAILURE"),
    ({"__typename": "CheckRun", "name": "validate", "status": "IN_PROGRESS",
      "conclusion": ""}, "validate=IN_PROGRESS"),
    ({"__typename": "StatusContext", "context": "ci/x", "state": "PENDING"}, "ci/x=PENDING"),
])
def test_failing_or_pending_check_refuses(tmp_path: Path, check: dict, why: str) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, checks=[*GREEN, check])
    assert_refused(proc, log, why)


@pytest.mark.parametrize("state", ["BEHIND", "DIRTY", "UNKNOWN", "UNSTABLE", "DRAFT"])
def test_unmergeable_state_refuses(tmp_path: Path, state: str) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, state=state)
    assert_refused(proc, log, f"merge state {state}")


def test_blocked_refuses_without_admin(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, state="BLOCKED")
    assert_refused(proc, log, "merge state BLOCKED")


def test_blocked_merges_with_admin(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert merges(log) == [f"pr merge 42 -R org/repo --match-head-commit {HEAD} --merge --admin"]


def test_squash_passes_through(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--squash")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert merges(log) == [f"pr merge 42 -R org/repo --match-head-commit {HEAD} --squash"]


@pytest.mark.parametrize("args, why", [
    (("x", "org/repo", HEAD), "PR number"),
    (("42", "repo", HEAD), "OWNER/REPO"),
    (("42", "org/repo", "abc"), "SHA"),
    (("42", "org/repo", HEAD, "--auto"), "unknown option"),
    (("42", "org/repo", HEAD, "--squash", "--merge"), "only one"),
])
def test_bad_arguments_refuse_before_calling_gh(tmp_path: Path, args: tuple, why: str) -> None:
    proc, log = run(tmp_path, *args)
    assert_refused(proc, log, why)
    assert log == []


def test_empty_rollup_with_admin_refuses(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED", checks=[])
    assert_refused(proc, log, "required checks missing")


def test_missing_one_required_check_refuses(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, required="validate\nlint\nreview-bot\nsecurity\n")
    assert_refused(proc, log, "security")


def test_all_required_present_merges(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1


def test_protection_read_failure_refuses(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED", prot_fail="gh: HTTP 403")
    assert_refused(proc, log, "could not read required checks")


def test_unprotected_branch_404_merges_when_green(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, prot_fail="gh: Branch not protected (HTTP 404)")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1


def test_wrong_app_check_does_not_satisfy_pinned_requirement(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required="validate\t15368\nlint\t\nreview-bot\t-1\n",
                    runs="validate\t99999\tcompleted\tsuccess\nlint\t1\tcompleted\tsuccess\n")
    assert_refused(proc, log, "validate (app 15368)")


def test_right_app_check_satisfies_pinned_requirement(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required="validate\t15368\nlint\t\nreview-bot\t-1\n",
                    runs="validate\t15368\tcompleted\tsuccess\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1


def test_ruleset_integration_id_is_enforced(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required="", rules="validate\t15368\nlint\t\nreview-bot\t\n", runs="validate\t7\tcompleted\tsuccess\n")
    assert_refused(proc, log, "validate (app 15368)")


def test_no_required_status_checks_404_is_zero_checks(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD,
                    prot_fail="gh: Required status checks not enabled (HTTP 404)")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1


def test_403_refusal_says_what_access_is_needed(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    prot_fail="gh: Resource not accessible (HTTP 403)")
    assert_refused(proc, log, "run as a repo admin")


def test_rulesets_403_refusal_says_what_access_is_needed(tmp_path: Path) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    rules_fail="gh: HTTP 403")
    assert_refused(proc, log, "run as a repo admin")


def test_required_check_on_second_rules_page_is_enforced(tmp_path: Path) -> None:
    # The stub serves only the first line unless gh is called with --paginate.
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required="", rules="validate\t\nmissing-on-page-2\t\n")
    assert_refused(proc, log, "missing-on-page-2")


@pytest.mark.parametrize("base,encoded", [("release/1.0+hotfix", "release%2F1.0%2Bhotfix"),
                                          ("feat+x", "feat%2Bx"), ("rel/1", "rel%2F1")])
def test_unusual_base_branch_is_checked_and_encoded(tmp_path: Path, base: str, encoded: str) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, base=base)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1
    api = [line for line in log if line.startswith("api ")]
    assert any(f"branches/{encoded}/protection" in line for line in api), api
    assert any(f"rules/branches/{encoded}" in line for line in api), api


PINNED = "validate\t15368\nlint\t\nreview-bot\t-1\n"


@pytest.mark.parametrize("run_line, why", [
    ("validate\t15368\tin_progress\t", "validate=IN_PROGRESS"),
    ("validate\t15368\tqueued\t", "validate=QUEUED"),
    ("validate\t15368\tcompleted\tfailure", "validate=FAILURE"),
])
def test_pinned_run_not_green_refuses(tmp_path: Path, run_line: str, why: str) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required=PINNED, runs=run_line + "\n")
    assert_refused(proc, log, "checks not green")
    assert why in proc.stdout


@pytest.mark.parametrize("conclusion", ["success", "skipped", "neutral"])
def test_pinned_run_green_passes(tmp_path: Path, conclusion: str) -> None:
    proc, log = run(tmp_path, "42", "org/repo", HEAD, "--admin", state="BLOCKED",
                    required=PINNED, runs=f"validate\t15368\tcompleted\t{conclusion}\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(merges(log)) == 1


def test_script_works_without_jq_on_path(tmp_path: Path) -> None:
    # PATH holds only the gh stub plus symlinks to the tools the script needs, never jq.
    safe = tmp_path / "safe"
    safe.mkdir()
    for tool in ("bash", "python3", "mktemp", "rm", "cat", "head", "grep", "awk", "printf", "env"):
        found = shutil.which(tool)
        if found:
            (safe / tool).symlink_to(found)
    assert shutil.which("jq", path=str(safe)) is None
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(STUB, encoding="utf-8")
    gh.chmod(0o755)
    view = tmp_path / "view.json"
    view.write_text(json.dumps({"headRefOid": HEAD, "mergeStateStatus": "CLEAN",
                                "baseRefName": "release/1+x", "statusCheckRollup": GREEN}))
    for name, text in (("req.txt", "validate\nlint\nreview-bot\n"), ("runs.txt", ""), ("rules.txt", "")):
        (tmp_path / name).write_text(text)
    log = tmp_path / "gh.log"
    log.write_text("")
    env = {"PATH": f"{bin_dir}{os.pathsep}{safe}", "GH_LOG": str(log), "GH_VIEW_JSON": str(view),
           "GH_REQUIRED": str(tmp_path / "req.txt"), "GH_RUNS": str(tmp_path / "runs.txt"),
           "GH_RULES": str(tmp_path / "rules.txt")}
    proc = subprocess.run([str(safe / "bash"), str(SCRIPT), "42", "org/repo", HEAD],
                          capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert any("branches/release%2F1%2Bx/protection" in line for line in log.read_text().splitlines())

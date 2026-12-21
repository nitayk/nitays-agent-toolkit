#!/usr/bin/env bash
# merge_when_fresh.sh N OWNER/REPO SHA [--admin] [--squash|--merge]
#
# Merge a PR only if it is still the PR the rep checked: the head is still SHA,
# every check passed (and every check the base branch requires is present), and GitHub says it can merge. Otherwise refuse with one
# line saying why (exit 1). A merge command handed over hours earlier goes stale
# (new push, branch behind, conflict); this re-checks at the moment of merge.
# Never uses --auto or --force.
set -euo pipefail

usage="usage: merge_when_fresh.sh N OWNER/REPO SHA [--admin] [--squash|--merge]"
die() { echo "REFUSED: $*"; exit 1; }

[ $# -ge 3 ] || die "$usage"
pr=$1 repo=$2 sha=$3
shift 3
admin="" method=""
for arg in "$@"; do
  case $arg in
    --admin) admin="--admin" ;;
    --squash|--merge)
      [ -z "$method" ] || [ "$method" = "$arg" ] || die "pass only one of --squash or --merge"
      method=$arg ;;
    *) die "unknown option '$arg'; $usage" ;;
  esac
done
method=${method:---merge}

[[ $pr =~ ^[0-9]+$ ]] || die "PR number must be digits, got '$pr'"
[[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "repo must be OWNER/REPO, got '$repo'"
[[ $sha =~ ^[0-9a-fA-F]{7,40}$ ]] || die "SHA must be 7 to 40 hex characters, got '$sha'"

err=$(mktemp)
trap 'rm -f "$err"' EXIT
json=$(gh pr view "$pr" -R "$repo" --json headRefOid,mergeStateStatus,statusCheckRollup,baseRefName 2>"$err") \
  || die "gh pr view $pr -R $repo failed: $(head -n 1 "$err")"

# Required checks of the base branch (protection + rulesets). Any failed read
# (403, 5xx, network) refuses: an empty or partial rollup must never pass with
# --admin. Only "Branch not protected" (404) counts as zero protection checks.
base=$(printf '%s' "$json" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("baseRefName") or "")') \
  || die "could not read the PR base branch"
[[ -n $base ]] || die "could not read the PR base branch"
# Any branch name GitHub returns is valid; percent-encode it as one path segment ("/" becomes %2F, "+" becomes %2B).
base_enc=$(python3 -I -c 'import sys, urllib.parse; sys.stdout.write(urllib.parse.quote(sys.argv[1], safe=""))' "$base") || die "could not encode base branch '$base'"
# Each requirement is a line "context<TAB>app_id"; an empty app_id or -1 means any app.
read_hint() {
  if grep -qE "HTTP 403|Resource not accessible|must have admin" "$err"; then
    echo " (needs repo admin, or a token that can read branch protection and rulesets: run as a repo admin or re-run gh auth with the repo scope)"
  fi
}
required=$(gh api "repos/$repo/branches/$base_enc/protection/required_status_checks" \
  --jq 'if ((.checks // []) | length) > 0 then (.checks[] | [.context, ((.app_id // "") | tostring)]) else (.contexts[]? | [., ""]) end | @tsv' 2>"$err") || {
  # 404 with no required status checks (review-only protection or no protection) = zero checks.
  grep -qE "Branch not protected|Required status checks not enabled" "$err" \
    || die "could not read required checks for $repo@$base: $(head -n 1 "$err")$(read_hint)"
  required=""
}
rules=$(gh api --paginate "repos/$repo/rules/branches/$base_enc" \
  --jq '.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[]? | [.context, ((.integration_id // "") | tostring)] | @tsv' 2>"$err") \
  || die "could not read rulesets for $repo@$base: $(head -n 1 "$err")$(read_hint)"
required=$(printf '%s\n%s' "$required" "$rules")

# Check runs with their app, status and conclusion, fetched only when a requirement pins an app (the PR rollup has no app id).
runs=""
if printf '%s\n' "$required" | awk -F'\t' 'NF>1 && $2!="" && $2!="-1" {f=1} END{exit !f}'; then
  full=$(printf '%s' "$json" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("headRefOid") or "")')
  runs=$(gh api --paginate "repos/$repo/commits/$full/check-runs" \
    --jq '.check_runs[] | [.name, (.app.id | tostring), .status, (.conclusion // "")] | @tsv' 2>"$err") \
    || die "could not read check runs for $repo@$full: $(head -n 1 "$err")$(read_hint)"
fi

# Prints the full head SHA on success; prints one REFUSED line and exits 1 otherwise.
head_oid=$(printf '%s' "$json" | python3 -I -c '
import json, sys
want, admin = sys.argv[1].lower(), sys.argv[2] == "--admin"
def pairs(text):
    out = []
    for line in text.split("\n"):
        if line:
            name, _, app = line.partition("\t")
            out.append((name, app.strip()))
    return out
required = pairs(sys.argv[3])
runs = {}  # (name, app) -> list of (status, conclusion), as the check-runs API reports them
for line in sys.argv[4].split("\n"):
    if line:
        f = (line.split("\t") + ["", "", ""])[:4]
        runs.setdefault((f[0], f[1].strip()), []).append((f[2], f[3].strip()))
def run_green(r):
    return r[0] == "completed" and r[1] in ("success", "skipped", "neutral")
def refuse(msg):
    print("REFUSED: " + msg)
    sys.exit(1)
try:
    pr = json.load(sys.stdin)
except ValueError as exc:
    refuse("could not parse gh pr view output: %s" % exc)
head = (pr.get("headRefOid") or "").lower()
if not head.startswith(want):
    refuse("head moved: PR head is %s, not %s; re-check the PR before merging" % (head[:12], want))
bad = []
for c in pr.get("statusCheckRollup") or []:
    if c.get("__typename") == "StatusContext":
        if c.get("state") != "SUCCESS":
            bad.append("%s=%s" % (c.get("context"), c.get("state")))
    elif c.get("status") != "COMPLETED":
        bad.append("%s=%s" % (c.get("name"), c.get("status") or "PENDING"))
    elif c.get("conclusion") not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
        bad.append("%s=%s" % (c.get("name"), c.get("conclusion")))
if bad:
    refuse("checks not green: " + ", ".join(bad))
pinned = {(n, app) for n, app in required if app not in ("", "-1")}
for key in sorted(pinned):
    rs = runs.get(key)
    if rs and not any(run_green(r) for r in rs):
        st, concl = rs[0]
        bad.append("%s=%s" % (key[0], (concl if st == "completed" else st).upper()))
if bad:
    refuse("checks not green: " + ", ".join(bad))
present = {c.get("name") or c.get("context") for c in pr.get("statusCheckRollup") or []}
missing = sorted({n if app in ("", "-1") else "%s (app %s)" % (n, app)
                  for n, app in required
                  if (n not in present if app in ("", "-1") else not any(run_green(r) for r in runs.get((n, app), [])))})
if missing:
    refuse("required checks missing on the head: " + ", ".join(missing))
state = pr.get("mergeStateStatus")
reasons = {
    "BEHIND": "branch is behind its base; run gh pr update-branch and wait for CI",
    "DIRTY": "merge conflict with the base branch",
    "UNKNOWN": "GitHub has not computed mergeability yet; retry in a minute",
    "UNSTABLE": "a non-required check is failing or pending",
    "DRAFT": "PR is still a draft",
    "BLOCKED": "blocked by branch protection (missing approval?); pass --admin only if you may bypass it",
}
if state in ("CLEAN", "HAS_HOOKS") or (state == "BLOCKED" and admin):
    print(head)
else:
    refuse("merge state %s: %s" % (state, reasons.get(state, "not mergeable")))
' "$sha" "$admin" "$required" "$runs") || { echo "$head_oid"; exit 1; }

rm -f "$err"
exec gh pr merge "$pr" -R "$repo" --match-head-commit "$head_oid" "$method" ${admin:+"$admin"}

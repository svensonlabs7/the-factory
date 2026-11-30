#!/usr/bin/env bash
# Usage: factory/qa/protect.sh owner/name
# Requires the gate's three lanes on that repo's default branch, up to date, for everyone including admins, so
# nothing merges except through a PR that passed them. Run it after attach.sh's PR is merged: the checks must
# exist before they can be required. Add the repo's own test check with `gh api` if it has one.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
repo=${1:?usage: protect.sh owner/name}
check_repo "$repo"
base=$(default_branch "$repo")
gh api -X PUT "repos/$repo/branches/$base/protection" --input - <<'JSON' >/dev/null
{
  "required_status_checks": {"strict": true, "contexts": ["gate / thermo-nuclear", "gate / ponytail-review", "gate / ux-laws"]},
  "enforce_admins": true,
  "required_pull_request_reviews": {"required_approving_review_count": 0},
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
echo "protect: $repo@$base now requires gate / thermo-nuclear, gate / ponytail-review and gate / ux-laws"

#!/usr/bin/env bash
# Usage: factory/qa/create.sh owner/name [private|public]
# Creates a new app's repo already gated: its first commit on main is only the QA gate's caller (caller.yml), pinned
# to this repo's current main, and protect.sh then requires the lanes. That commit is the one direct push to a base
# branch the factory makes, because an empty repo has no base to open a PR against; the app itself comes by PR.
# GitHub's free plan cannot protect a private repo, so there this stops at protect.sh with GitHub's reason.
# Set the repo's CLAUDE_CODE_OAUTH_TOKEN secret before its first review (gh secret set).
set -euo pipefail
source "$(dirname "$0")/lib.sh"
repo=${1:?usage: create.sh owner/name [private|public]}
visibility=${2:-private}
check_repo "$repo"
[[ $visibility == private || $visibility == public ]] || { echo "create: visibility is private or public, not $visibility" >&2; exit 2; }
sha=$(factory_main)
url=${FACTORY_REPO_URL:-}
[ -n "$url" ] || url='https://github.com/{repo}.git'  # FACTORY_REPO_URL as in the adapter; {repo} is replaced
gh repo create "$repo" "--$visibility" >/dev/null
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$work" init -q -b main
mkdir -p "$work/.github/workflows"
render_caller "$sha" main > "$work/.github/workflows/qa-gate.yml"
git -C "$work" add -A
git -C "$work" commit -q -m "Add the factory's QA gate"
git -C "$work" push -q "${url//\{repo\}/$repo}" main
"$lib/protect.sh" "$repo"

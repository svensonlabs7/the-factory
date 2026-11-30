#!/usr/bin/env bash
# Usage: factory/qa/create.sh owner/name [private|public]
# Creates a new app's repo already gated: its first commit on main is only the QA gate's caller (caller.yml), pinned
# to this repo's current main, and protect.sh then requires the lanes. That commit is the one direct push to a base
# branch the factory makes, because an empty repo has no base to open a PR against; the app itself comes by PR.
# Safe to run again: a repo whose creation stopped part-way (created but empty, or holding only that commit) is
# finished, not refused. A repo with any other history is refused, so nothing is overwritten.
# GitHub's free plan cannot protect a private repo, so there this stops at protect.sh with GitHub's reason.
# Set the repo's CLAUDE_CODE_OAUTH_TOKEN secret before its first review (gh secret set).
set -euo pipefail
source "$(dirname "$0")/lib.sh"
repo=${1:?usage: create.sh owner/name [private|public]}
visibility=${2:-private}
check_repo "$repo"
[[ $visibility == private || $visibility == public ]] || { echo "create: visibility is private or public, not $visibility" >&2; exit 2; }
url=${FACTORY_REPO_URL:-}
[ -n "$url" ] || url='https://github.com/{repo}.git'  # FACTORY_REPO_URL as in the adapter; {repo} is replaced
remote=${url//\{repo\}/$repo}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
if empty=$(gh repo view "$repo" --json isEmpty --jq .isEmpty 2>/dev/null); then
  if [ "$empty" = false ]; then  # created before: go on only if it holds nothing but the gate's commit
    git clone -q --depth 2 "$remote" "$work/existing"  # enough to tell one commit from more
    if [ "$(git -C "$work/existing" rev-list --count HEAD)" != 1 ] || [ "$(git -C "$work/existing" ls-tree -r --name-only HEAD)" != .github/workflows/qa-gate.yml ]; then
      echo "create: $repo already exists with its own history; leaving it alone" >&2
      exit 1
    fi
  fi
else
  gh repo create "$repo" "--$visibility" >/dev/null
  empty=true
fi
if [ "$empty" = true ]; then
  sha=$(factory_main)
  git -C "$work" init -q -b main
  mkdir -p "$work/.github/workflows"
  render_caller "$sha" main > "$work/.github/workflows/qa-gate.yml"
  git -C "$work" add .github/workflows/qa-gate.yml
  git -C "$work" commit -q -m "Add the factory's QA gate"
  git -C "$work" push -q "$remote" main
fi
"$FACTORY_QA_DIR/protect.sh" "$repo"

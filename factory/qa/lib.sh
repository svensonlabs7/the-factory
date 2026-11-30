# Shared by attach.sh, protect.sh and create.sh, sourced after `set -euo pipefail`. Sets FACTORY_QA_DIR, the folder
# these scripts live in, so a script can call its siblings.
FACTORY_QA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

check_repo() {  # owner/name, or exit 2
  [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] || { echo "$(basename "$0" .sh): not an owner/name: $1" >&2; exit 2; }
}

default_branch() { gh repo view "$1" --json defaultBranchRef --jq .defaultBranchRef.name; }

factory_main() { gh api repos/svensonlabs7/the-factory/commits/main --jq .sha; }

render_caller() {  # sha branch: the gate's caller workflow, pinned to that commit, for that branch
  sed -e "s/__SHA__/$1/g" -e "s/__BRANCH__/$2/g" "$FACTORY_QA_DIR/caller.yml"
}

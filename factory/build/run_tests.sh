#!/usr/bin/env bash
# Usage: run_tests.sh <workdir> <script>
# Runs a repo's own test script on <workdir> in a fresh container: the builder's image, network and proxy, but no agent
# and no token. Exits 0 when the script passed and 1 when it failed. Anything else means the container never ran it
# (Docker's own errors are 125 to 127), so nobody blames the code for that.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
image=$(sed -n 's/^SERVER_IMAGE = "\(.*\)"$/\1/p' "$here/run_agent.py")  # the builder's image, so what installs there installs here
proxy=$(sed -n 's/^PROXY = "\([^"]*\)".*/\1/p' "$here/run_agent.py")
"$here/egress.sh" || exit 2  # fail closed, as a build does
# CI makes test runners such as vitest run once instead of watching. The inner "|| exit 1" keeps a script's own 125 from
# reading as Docker's.
docker run --rm --platform linux/arm64 --network factory-sandbox \
  -e CI=true -e HTTPS_PROXY="$proxy" -e HTTP_PROXY="$proxy" -e NO_PROXY=localhost,127.0.0.1 \
  -v "$1:/workspace/project" -w /workspace/project --entrypoint bash "$image" -c 'bash "$0" || exit 1' "$2"

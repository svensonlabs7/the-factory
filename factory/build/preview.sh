#!/usr/bin/env bash
# Usage: preview.sh <workdir> <script> <port>
# Runs a repo's own start script on <workdir>, with the builder's image, network and proxy but no agent and no token, and
# carries 127.0.0.1:<port> to the app. Runs until the app exits, an hour passes (exit 124) or it is told to stop.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
image=$(sed -n 's/^SERVER_IMAGE = "\(.*\)"$/\1/p' "$here/run_agent.py")  # the builder's image, so what runs there runs here
proxy=$(sed -n 's/^PROXY = "\([^"]*\)".*/\1/p' "$here/run_agent.py")
name=factory-preview  # one fixed name, so factory/intake/previews.py can always find it and stop it
app="" tunnel=""
trap 'kill $app $tunnel 2>/dev/null || true; docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
trap 'exit 143' TERM
"$here/egress.sh" || { echo "preview: the sandbox network is not locked down, so nothing was started" >&2; exit 2; }
docker run --rm --name "$name" --platform linux/arm64 --network factory-sandbox \
  -e HOST=0.0.0.0 -e PORT=8080 -e HTTPS_PROXY="$proxy" -e HTTP_PROXY="$proxy" -e NO_PROXY=localhost,127.0.0.1 \
  -v "$1:/workspace/project" -w /workspace/project --entrypoint bash "$image" -c 'timeout 3600 bash "$0"' "$2" &
app=$!
until ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name" 2>/dev/null) && [[ $ip == 172.30.0.* ]]; do
  kill -0 "$app" 2>/dev/null || { wait "$app"; exit; }
  sleep 0.5
done
# Docker publishes no port on an internal network, so go through the Colima VM, as run_agent.py does. ControlPath=none: a
# forward made through Lima's shared connection would outlive this script and keep the port.
ssh -F "$HOME/.colima/_lima/colima/ssh.config" -o ControlPath=none -o ExitOnForwardFailure=yes -N \
  -L "127.0.0.1:$3:$ip:8080" lima-colima </dev/null &
tunnel=$!
while kill -0 "$app" 2>/dev/null; do
  kill -0 "$tunnel" 2>/dev/null || { echo "preview: the connection to the sandbox closed" >&2; exit 1; }
  sleep 1
done
wait "$app"

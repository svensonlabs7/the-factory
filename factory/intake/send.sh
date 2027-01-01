#!/usr/bin/env bash
# Send a task to the factory from this machine, after showing it and asking. In the adapter's locked environment, so
# .env is read by the same parser the adapter uses. Usage: factory/intake/send.sh "<task>" [--repo owner/name] | --issue <N>
set -euo pipefail
cd "$(dirname "$0")/../.."
exec uv run -q --frozen -- python -m factory.intake.send "$@"

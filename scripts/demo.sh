#!/usr/bin/env bash
# Create a demo API key inside the running api container (unless one is already
# exported) and run the HTTP demo client against the published API port.
set -euo pipefail

base_url="${DEMO_BASE_URL:-http://127.0.0.1:8000}"

if [[ -z "${DEMO_API_KEY:-}" ]]; then
  echo "Creating a demo API key in the api container..."
  DEMO_API_KEY="$(docker compose exec -T api python -m app.cli create-api-key --name demo | sed -n '2p')"
  if [[ -z "$DEMO_API_KEY" ]]; then
    echo "could not create an API key; is the stack running? (make up)" >&2
    exit 1
  fi
fi

exec uv run python -m app.demo --base-url "$base_url" --api-key "$DEMO_API_KEY" "$@"

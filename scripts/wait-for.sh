#!/usr/bin/env bash
# Poll a URL until it responds successfully or the attempt budget is exhausted.
set -euo pipefail

url="${1:-http://127.0.0.1:8000/health/ready}"
attempts="${2:-60}"

for ((attempt = 1; attempt <= attempts; attempt++)); do
  if curl --fail --silent --show-error "$url" >/dev/null 2>&1; then
    echo "ready: $url"
    exit 0
  fi
  sleep 1
done

echo "timed out after ${attempts}s waiting for $url" >&2
exit 1

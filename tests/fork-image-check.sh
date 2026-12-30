#!/bin/bash
# Starts a fork image without network and signs a guest up on it.
# Usage: tests/fork-image-check.sh IMAGE [EXPECTED_VERSION]
set -euo pipefail
name=wizarr-fork-check-$$
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT

docker run -d --name "$name" --network none \
  -v "$(cd "$(dirname "$0")" && pwd):/tests:ro" \
  -e WIZARR_PUBLIC_URL=https://invites.example \
  -e WIZARR_IMPORT_JELLYFIN_TO_SEERR=true \
  -e WIZARR_JELLYFIN_TEMPLATE_USER_ID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  "$1" >/dev/null

for _ in $(seq 1 60); do
  if docker exec "$name" curl -fsS -o /dev/null http://127.0.0.1:5690/health 2>/dev/null; then
    version=$(docker exec "$name" printenv APP_VERSION)
    if [[ -n ${2:-} && $version != "$2" ]]; then
      echo "The image says it is $version, not $2"; exit 1
    fi
    docker exec -u 1000:1000 -e FLASK_SKIP_SCHEDULER=true "$name" \
      /app/.venv/bin/python /tests/fork_image_check.py && exit 0
    break
  fi
  sleep 1
done
docker logs --tail 100 "$name"
exit 1

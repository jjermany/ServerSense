#!/usr/bin/env bash
# Prefer the public Docker Hub pull-through cache on GitHub-hosted runners.
set -euo pipefail

sudo mkdir -p /etc/docker
sudo python3 - <<'PY'
import json
from pathlib import Path

path = Path("/etc/docker/daemon.json")
data = json.loads(path.read_text() or "{}") if path.exists() else {}
mirrors = [mirror for mirror in data.get("registry-mirrors") or [] if mirror]
cache = "https://mirror.gcr.io"
data["registry-mirrors"] = [cache, *[mirror for mirror in mirrors if mirror != cache]]
path.write_text(json.dumps(data, indent=2) + "\n")
PY
sudo systemctl restart docker
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if docker info >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
docker info >/dev/null

pull_with_retry() {
  local image="$1"
  local attempt
  for attempt in 1 2 3 4 5; do
    if docker pull "$image"; then
      return 0
    fi
    echo "Pull of ${image} failed (attempt ${attempt}/5); retrying..."
    sleep $((attempt * 8))
  done
  echo "Could not pull ${image} after retries."
  return 1
}

case "${1:-}" in
  --buildkit)
    pull_with_retry "moby/buildkit:buildx-stable-1"
    ;;
  --base-images)
    mapfile -t images < <(awk '/^FROM / { print $2 }' Dockerfile | sort -u)
    if [[ "${#images[@]}" -eq 0 ]]; then
      echo "No Dockerfile base images were found."
      exit 1
    fi
    for image in "${images[@]}"; do
      pull_with_retry "$image"
    done
    ;;
  *)
    echo "Usage: $0 --buildkit|--base-images" >&2
    exit 2
    ;;
esac

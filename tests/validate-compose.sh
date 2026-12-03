#!/usr/bin/env bash
# Resolve every supported Compose file using example settings and local fixtures.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT

export HOMELAB_ROOT="$fixture/nas"
export MACMINI_HOMELAB_ROOT="$fixture/macmini"
mkdir -p "$HOMELAB_ROOT/collect-metadata/translation" "$MACMINI_HOMELAB_ROOT/collect-metadata"
cp collect-metadata/.env.example "$HOMELAB_ROOT/collect-metadata/.env"
cp collect-metadata/translation/bridge.env.example "$HOMELAB_ROOT/collect-metadata/translation/bridge.env"
cp macmini/templates/collect-metadata/db.env.example "$MACMINI_HOMELAB_ROOT/collect-metadata/db.env"

if docker compose version >/dev/null 2>&1; then
  compose=(docker compose)
else
  compose=(docker-compose)
fi

{
  bash scripts/current.sh files nas
  bash scripts/current.sh files macmini
  bash scripts/current.sh files macmini --legacy-adguard --legacy-npm
} > "$fixture/files"

LC_ALL=C sort -u "$fixture/files" | while IFS= read -r file; do
  printf 'Validating %s\n' "$file"
  "${compose[@]}" --env-file .env.example -f "$file" config --quiet
done

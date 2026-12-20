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

# Resolve the same example paths as disaster recovery without opening a Docker socket.
"${compose[@]}" --env-file .env.example -f media/media.yaml config --format json > "$fixture/media.json"
python3 - "$fixture/media.json" "$HOMELAB_ROOT" <<'PY'
import json
import sys
from pathlib import Path

app = json.loads(Path(sys.argv[1]).read_text())["services"]["mymedia"]
env = app["environment"]
mounts = {entry["target"]: entry for entry in app["volumes"]}
root = Path(sys.argv[2]) / "media/mymedia"
for subdir, target in {
    "data": env["MYMEDIA_DATA_DIR"], "cache": env["MYMEDIA_CACHE_DIR"],
    "tmp": env["TMPDIR"], "models": str(Path(env["MYMEDIA_WHISPER_MODEL"]).parent),
    "subtitle-inbox": env["MYMEDIA_SUBTITLE_INBOX"],
}.items():
    mount = mounts[target]
    assert mount["type"] == "bind" and Path(mount["source"]) == root / subdir, mount
    assert mount.get("read_only", False) == (subdir in {"models", "subtitle-inbox"})
assert app["read_only"] and app["user"] == "65532:65532"
assert set(app["networks"]) == {"homelab_application_default", "collect_metadata_translation"}
PY

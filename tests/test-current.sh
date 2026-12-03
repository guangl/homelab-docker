#!/usr/bin/env bash
# Offline regression tests. No connection to a Docker daemon or live host is made.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# The default SmartDNS service must be identical to the preserved legacy block.
# This prevents config drift in image pin, mounts, network, restart and healthcheck.
diff -u \
  <(sed -n '/^  smartdns:$/,$p' "$ROOT/macmini/network.yaml") \
  <(sed -n '/^  smartdns:$/,$p' "$ROOT/macmini/smartdns.yaml")
[[ $(grep -c '^  [a-zA-Z0-9_-]*:$' "$ROOT/macmini/smartdns.yaml") -eq 1 ]]
grep -q '^name: homelab_network$' "$ROOT/macmini/smartdns.yaml"

# Run the recovery script and validator against a fake Docker CLI.
mkdir -p "$TMP/repo/scripts" "$TMP/bin"
cp "$ROOT/scripts/current.sh" "$ROOT/scripts/validate-mounts.py" "$TMP/repo/scripts/"
printf 'test-only\n' > "$TMP/repo/.env"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == context ]]; then
  printf 'unix:///var/run/docker.sock\n'
  exit 0
fi
if [[ "$1" == compose && ( "$2" == config || "$2" == up ) && "$3" == --help ]]; then
  [[ "$2" == config ]] && echo '--format' || echo '--wait-timeout'
  exit 0
fi
if [[ "$1" == compose ]]; then
  [[ "${COMPOSE_REMOVE_ORPHANS:-}" == false ]] || { echo 'Unsafe orphan setting' >&2; exit 1; }
  shift
  file=''
  while (($#)); do
    if [[ "$1" == -f ]]; then file=$2; shift 2; break; fi
    shift
  done
  op=$1
  printf '%s %s\n' "${file#"$TEST_REPO"/}" "$op" >> "$TEST_LOG"
  if [[ "$op" == config ]]; then printf '{"services":{}}\n'; fi
  exit 0
fi
exit 1
MOCK
chmod +x "$TMP/bin/docker"
export TEST_REPO="$TMP/repo" TEST_LOG="$TMP/calls" PATH="$TMP/bin:$PATH"
unset DOCKER_HOST DOCKER_CONTEXT
script="$TMP/repo/scripts/current.sh"

assert_plan() {
  local expected=$1 actual display expected_display
  shift
  actual=$(bash "$script" files "$@")
  [[ "$actual" == "$expected" ]] || {
    printf 'Unexpected file list for %s\nEXPECTED:\n%s\nACTUAL:\n%s\n' "$*" "$expected" "$actual" >&2
    exit 1
  }
  expected_display=$(
    printf '目标主机：%s\nCompose 文件（按处理顺序）：\n' "${1:-nas}"
    sed 's/^/  /' <<< "$expected"
  )
  display=$(bash "$script" plan "$@")
  [[ "$display" == "$expected_display" ]] || {
    printf 'Unexpected plan display for %s:\n%s\n' "$*" "$display" >&2
    exit 1
  }
}
expect_invalid() {
  if bash "$script" "$@" >/dev/null 2>&1; then
    printf 'Unexpectedly accepted: %s\n' "$*" >&2
    exit 1
  fi
}
NAS='photos/photos.yaml
homeassistant/compose.yaml
media/media.yaml
collect-metadata/compose.yaml
notification/notification.yaml
monitoring/monitoring.yaml
automation/automation.yaml
dashboard/dashboard.yaml'
DEFAULT='macmini/smartdns.yaml
macmini/collect-metadata.yaml
macmini/immich-ml.yaml'
ADGUARD='macmini/network.yaml
macmini/collect-metadata.yaml
macmini/immich-ml.yaml'
NPM='macmini/smartdns.yaml
macmini/collect-metadata.yaml
macmini/npm.yaml
macmini/immich-ml.yaml'
BOTH='macmini/network.yaml
macmini/collect-metadata.yaml
macmini/npm.yaml
macmini/immich-ml.yaml'

assert_plan "$NAS"
assert_plan "$NAS" nas
assert_plan "$DEFAULT" macmini
assert_plan "$ADGUARD" macmini --legacy-adguard
assert_plan "$NPM" macmini --legacy-npm
assert_plan "$BOTH" macmini --legacy-adguard --legacy-npm
assert_plan "$BOTH" macmini --legacy-npm --legacy-adguard
expect_invalid plan nas --legacy-npm
expect_invalid plan nas --legacy-adguard
expect_invalid plan macmini --unknown
expect_invalid plan macmini --legacy-npm --legacy-npm
expect_invalid plan macmini --legacy-adguard --legacy-adguard
expect_invalid plan macmini --legacy-npm --legacy-adguard --legacy-npm
expect_invalid plan unknown

run_and_assert() {
  local action=$1 files=$2 phase file
  shift 2
  local phases=(config)
  if [[ "$action" == apply ]]; then
    phases+=(pull up ps)
  fi

  : > "$TEST_LOG"
  bash "$script" "$action" macmini "$@" >/dev/null
  for phase in "${phases[@]}"; do
    while IFS= read -r file; do
      printf '%s %s\n' "$file" "$phase"
    done <<< "$files"
  done > "$TMP/expected-calls"
  diff -u "$TMP/expected-calls" "$TEST_LOG"
}
run_and_assert check "$DEFAULT"
run_and_assert apply "$DEFAULT"
run_and_assert apply "$BOTH" --legacy-adguard --legacy-npm
printf 'PASS: SmartDNS parity; NAS and Mac mini plans; invalid inputs; mocked check/default/legacy apply\n'

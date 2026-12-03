#!/usr/bin/env bash
# Plan, validate, or restore the Compose services for one Docker host.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

usage() {
  cat <<'USAGE'
用法：bash scripts/current.sh plan|files|check|apply [nas|macmini] [--legacy-adguard] [--legacy-npm]

  plan   列出目标主机的 Compose 文件和处理顺序，无需 Docker 或 .env
  files  按相同顺序逐行输出相对仓库根目录的文件路径，供脚本读取
  check  校验编排、挂载、私有配置及外部网络
  apply  检查通过后拉取镜像，逐组启动并显示状态

主机默认是 nas。Mac mini 默认仅恢复当前 Compose 服务。
  --legacy-adguard  显式使用旧 network.yaml（AdGuard 容器与 SmartDNS）
  --legacy-npm      显式恢复已停用的 Nginx Proxy Manager
旧服务选项只允许用于 macmini；可同时指定。
check 和 apply 请在目标 Docker 主机执行，恢复步骤见 docs/restore.md。
USAGE
}

fail() {
  printf '错误：%s\n' "$*" >&2
  exit 1
}

ACTION=${1:-help}
HOST=${2:-nas}
[[ $# -le 4 ]] || fail '参数过多，请运行 --help。'

LEGACY_ADGUARD=false
LEGACY_NPM=false
for option in "${@:3}"; do
  case "$option" in
    --legacy-adguard)
      [[ "$LEGACY_ADGUARD" == false ]] || fail "重复参数：$option"
      LEGACY_ADGUARD=true ;;
    --legacy-npm)
      [[ "$LEGACY_NPM" == false ]] || fail "重复参数：$option"
      LEGACY_NPM=true ;;
    *) fail "未知选项：$option" ;;
  esac
done

case "$ACTION" in
  help|--help|-h) usage; exit 0 ;;
  plan|files|check|apply) ;;
  *) fail "未知动作 $ACTION，请运行 --help。" ;;
esac

case "$HOST" in
  nas)
    [[ "$LEGACY_ADGUARD" == false && "$LEGACY_NPM" == false ]] ||
      fail '旧服务选项仅适用于 macmini。'
    FILES=(
      photos/photos.yaml
      homeassistant/compose.yaml
      media/media.yaml
      collect-metadata/compose.yaml
      notification/notification.yaml
      monitoring/monitoring.yaml
      automation/automation.yaml
      dashboard/dashboard.yaml
    )
    ;;
  macmini)
    # Never start retired services as part of the default recovery.
    if [[ "$LEGACY_ADGUARD" == true ]]; then
      DNS_COMPOSE=macmini/network.yaml
    else
      DNS_COMPOSE=macmini/smartdns.yaml
    fi
    FILES=(
      "$DNS_COMPOSE"
      macmini/collect-metadata.yaml
    )
    [[ "$LEGACY_NPM" == false ]] || FILES+=(macmini/npm.yaml)
    FILES+=(macmini/immich-ml.yaml)
    ;;
  *) fail '主机必须是 nas 或 macmini。' ;;
esac

if [[ "$ACTION" == files ]]; then
  printf '%s\n' "${FILES[@]}"
  exit 0
fi

if [[ "$ACTION" == plan ]]; then
  printf '目标主机：%s\nCompose 文件（按处理顺序）：\n' "$HOST"
  printf '  %s\n' "${FILES[@]}"
  exit 0
fi

ENV_FILE="$ROOT/.env"
[[ -r "$ENV_FILE" ]] || fail '请复制根目录的 .env.example 为 .env 并填写本机参数。'
command -v python3 >/dev/null || fail '需要 Python 3 校验 Compose 配置。'
command -v docker >/dev/null || fail '需要 Docker CLI 检查外部网络。'

supports_compose() {
  local config_help up_help
  config_help=$("$@" config --help) || return 1
  up_help=$("$@" up --help) || return 1
  [[ "$config_help" == *--format* && "$up_help" == *--wait-timeout* ]]
}

if supports_compose docker compose 2>/dev/null; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null &&
     supports_compose docker-compose 2>/dev/null; then
  COMPOSE=(docker-compose)
else
  fail '需要支持 config --format 和 up --wait-timeout 的 Docker Compose。'
fi

# Bind sources are checked on this machine, so the Docker daemon must use a local socket.
if [[ -n "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]]; then
  docker_endpoint=$DOCKER_HOST
else
  docker_endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') ||
    fail '无法读取当前 Docker 连接。'
fi
[[ "$docker_endpoint" == unix:///* ]] ||
  fail '当前 Docker 连接未使用本地 Unix 套接字。请在目标主机执行。'

compose() {
  local file=$1
  shift
  # Keep the project names in Compose and preserve services managed by sibling files.
  COMPOSE_PROJECT_NAME='' COMPOSE_REMOVE_ORPHANS=false \
    "${COMPOSE[@]}" --env-file "$ENV_FILE" -f "$ROOT/$file" "$@"
}

check_config() {
  local file requirements all_requirements='' type name
  for file in "${FILES[@]}"; do
    printf '检查 %s\n' "$file"
    # Parse through Compose itself to resolve interpolation without sourcing .env.
    requirements=$(compose "$file" config --format json |
      python3 "$ROOT/scripts/validate-mounts.py" --print-requirements) ||
      fail "编排或挂载检查失败：$file"
    all_requirements+=$'\n'"$requirements"
  done

  while read -r type name; do
    [[ -n "$type" ]] || continue
    docker "$type" inspect "$name" >/dev/null ||
      fail "缺少 Compose 依赖 $type $name。请核对 docs/restore.md。"
  done < <(printf '%s\n' "$all_requirements" | LC_ALL=C sort -u)
}

check_config
printf '目标主机 %s 的编排、挂载、私有配置和外部网络检查通过。\n' "$HOST"
[[ "$ACTION" == apply ]] || exit 0

# Finish all pulls before starting any group. Keep existing project siblings and volumes.
for file in "${FILES[@]}"; do
  compose "$file" pull || fail "镜像拉取失败：$file"
done
for file in "${FILES[@]}"; do
  compose "$file" up -d --wait --wait-timeout 600 || fail "启动或健康检查失败：$file"
done
for file in "${FILES[@]}"; do
  compose "$file" ps
done

# 双主机检查与恢复

从仓库根目录运行 `current.sh`。`plan` 显示目标主机的恢复顺序，`files` 逐行输出同一组路径，两者都可离线运行。

```sh
bash scripts/current.sh plan nas
bash scripts/current.sh files macmini
```

在目标主机准备数据、网络和根 `.env` 后，先做预检，再按需恢复。下面以 NAS 为例，准备步骤见[恢复说明](../docs/restore.md)。

```sh
bash scripts/current.sh check nas
bash scripts/current.sh apply nas
```

Mac mini 使用参数 `macmini`。默认恢复 SmartDNS、Collect Metadata PostgreSQL 和 Immich 机器学习。旧容器选项 `--legacy-adguard` 和 `--legacy-npm` 的适用条件见恢复说明。

`check` 通过 Docker Compose 和 Python 3 检查编排、挂载、私有配置和外部资源。`apply` 先完成相同检查，再统一拉取镜像，逐组启动并等待运行或健康状态。

开发时可用 `bash tests/test-current.sh` 离线验证恢复顺序，用 `bash tests/validate-compose.sh` 配合本地 Docker Compose 校验默认和旧版编排的示例配置。

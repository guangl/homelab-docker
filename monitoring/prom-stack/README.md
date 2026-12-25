# MyMedia 监控

NAS 在 /volume1/docker/homelab/monitoring/prom-stack 运行独立的 Grafana 和 Prometheus。这里仅保存 MyMedia 增量配置，恢复时保留现场的主配置、凭据和其他任务。

1. 在这个目录执行 `docker compose -f mymedia-compose.yml up -d`。采集器仅加入已有的 homelab_metrics_default 网络，不发布端口。每次收到 Prometheus 抓取请求才读取一次管理摘要。
2. 将 mymedia-scrape.yml 的两个任务合并到 prometheus.yml 的 scrape_configs 数组，已存在时原位更新。用 promtool check config 校验候选配置。保留原单文件挂载的 inode，写入后执行 `docker kill --signal=HUP prometheus` 热加载。确认两个任务的 up 都是 1。
3. 将 grafana/dashboards/mymedia.json 放入同名的仪表盘挂载目录，使用现有 home-prom 数据源。打开 [MyMedia 看板](https://top.guangluo.top/d/home-mymedia) 验证。Glance 使用同一 UID。

服务原生指标每 15 秒采集。库统计每分钟采集，按库相加，不跨库去重。近 24 小时失败次数为 MyMedia 返回的滚动值。平均耗时仅在两分钟窗口内有操作时显示。上游不可用时汇总采集失败，不用零填充。仅采集汇总数据，不写入库名、文件名、路径或错误原文。

在仓库根目录执行 `python3 tests/test-mymedia-monitoring.py` 验证字段、隐私过滤和看板引用。

## Glance 交互图表

NAS 现场的 compose.yaml 与 compose.override.yaml 一起加载。先将 Grafana 端口限定为 `127.0.0.1:6004:3000`，并确保 DSM 的 top.guangluo.top 仅允许家庭主网 192.168.10.0/24，其他 IPv4 和 IPv6 拒绝访问，后端指向 http://127.0.0.1:6004。确认后再启用匿名 Viewer 和嵌入。不要把匿名 Viewer 入口或 Grafana 容器端口暴露到公网。Viewer 能查询组织内的数据源，不能编辑看板。

Glance 通过 homelab_metrics_default 读取 http://grafana:3000/api/health。浏览器通过 top.guangluo.top 访问原生 d-solo 面板，展示最近一小时，每 30 秒刷新。服务器、MyMedia 和传感器面板 ID 维护在 dashboard/glance/config/widget/grafana_panels.yml，家庭服务页的两个面板维护在 grafana_preview.yml。变更后检查新浏览器会话的画布、悬停提示和 /api/ds/query 后续请求。

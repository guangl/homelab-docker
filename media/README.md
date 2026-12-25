# Media

统一入口：`media.yaml`。容器数据分别位于 `emby/`、`ani-rss/`、`qbittorrent/`、`sublarr/`、`mymedia/`。

`workflow/` 是在用的媒体自动处理目录，包含下载、工作区、自动检查脚本与状态；不能当作临时文件夹删除。其他说明见根目录 `FUNCTIONAL-LAYOUT.md`。

## MyMedia

Mac 和 iPhone 的服务地址为 [https://mymedia.guangluo.top](https://mymedia.guangluo.top)。恢复时在 Mac mini 原生 AdGuard Home 添加 A 记录重写到 `192.168.10.5`。在 DSM 反向代理中用通配符证书接入 HTTPS 443，转发到 `http://192.168.10.5:8787`，读写超时各 3600 秒。为入口绑定单独的 `MyMedia LAN` 访问控制，先放行 `192.168.10.0/24`，再拒绝其他 IPv4 和全部 IPv6。服务无登录保护，不要向公网开放。用主网设备访问 `/healthz` 和 `/manage/release` 验证证书、服务健康和版本。

配置在 `media/media.yaml`，使用共享项目 homelab_application。根 `.env` 权限为 600。按 `.env.example` 配置 NAS 地址、独立数据库连接、翻译令牌及私有媒体子目录名。不要把实际凭据、镜像包、数据库和应用数据放进 Git。

当前 NAS 使用本地构建的 `homelab/mymedia:local-20261221-catalog`，基于 rc.3，数据库版本 18。恢复时用 `docker load` 导入同版本的本地镜像备份，并一并恢复 PostgreSQL 数据库及下表中的 data 目录。影片 JSON、图片、人物资料和轨道信息缓存在 `data/metadata/`，已开启 `MYMEDIA_AUTO_IMPORT=1`，私有电影按文件名自动建目录，简体外挂字幕存放在 `data/sub/`，新导入的字幕原件保存在 `data/sub-original/`。

在 `HOMELAB_ROOT/media/mymedia/` 预建下列目录，MyMedia 使用 NAS 用户 guangluo（1026:100）和附加组 497531 运行。迁移时先停止服务，将下表五个目录及其内容中原属 UID 65532 的文件和目录移交给 1026:100，保留原权限。原始视频仍从 `MEDIA_ROOT/Media/` 的各子目录挂载，保留现有媒体库的容器路径。

| 目录 | 容器路径 | 用途 |
| --- | --- | --- |
| data | /var/lib/mymedia | 应用状态、元数据、图片和搜索索引，随数据库备份 |
| cache | /cache | 可重建的播放缓存 |
| tmp | /work | 兼容副本和临时文件，运行时不要手动清空 |
| models | /models | 只读，恢复 whisper-tiny-v1.bin |
| subtitle-inbox | /subtitle-inbox | 只读，外挂字幕来源 |

升级前停止 MyMedia，使用 pg_dump 备份 mymedia 库并保留应用数据及旧镜像。单独升级时在 NAS 运行根目录执行 `docker compose --env-file .env -f media/media.yaml up -d --no-deps --pull never mymedia`，检查健康状态与媒体数量，不要清理其他服务。回退时先停新版，恢复配套配置、数据库和应用数据，启动原版本。

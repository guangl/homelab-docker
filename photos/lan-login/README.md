# Immich 家庭主网网页登录

家庭主网 192.168.10.0/24 的所有设备都能通过 OpenID Connect 自动登录同一个 Immich 管理员账号。该权限覆盖私人相片、删除和系统管理。只应在受信任的家庭网络里使用。网络判断发生在登录时，已签发的 Immich 会话仍遵循 Immich 的有效期。

## 链路

DSM 对 photo.guangluo.top:443 终止 TLS，覆盖 X-Real-IP 为真实客户端地址，转发至 127.0.0.1:16104。只能让本机 DSM 访问这个后端，不能信任用户提交的转发头。入口保留 Immich 的 WebSocket 和上传流，普通请求送至 192.168.10.5:6104。/home-login/ 转发到同网络命名空间内的回环端口。授权和交互请求校验主网地址。发现、密钥、令牌和用户信息端点供 Immich 服务端调用。

## 恢复

1. 从私有备份恢复 private/identity.json，包含原有 subject、email、secret、cookie、签名私钥 key。该文件由 UID 1000 持有，权限 0600。不要把文件纳入 Git。保留原 subject，Immich 已绑定它。private/oauth-before.json 为启用前的 OAuth 配置。
2. 在本目录执行 npm ci --omit=dev --ignore-scripts，然后 docker compose up -d。入口和登录服务共享网络命名空间，重建入口时一同重建登录服务。登录交互状态只保存在内存，重启时正在授权的浏览器需要刷新。
3. 确认 DSM 的回环代理和来源头。Issuer 为 https://photo.guangluo.top/home-login，客户端 immich-home，认证方式 client_secret_post，范围 openid email，启用自动跳转，禁用自动注册。保留密码登录。回调限定为该 HTTPS 站点的 /auth/login 和 /user-settings。本配置针对网页，不注册自定义移动端 URI。
4. 新浏览器进入图库后验证原账号身份。非主网访问授权端点应返回 403。验证发现地址、图片接口、相册和 WebSocket。不要用 admin 密码或交互会话替代服务端身份配置。

回退时先恢复原 OAuth 设置，必要时在 Immich 撤销已签发会话。将 DSM 的相册 HTTPS 后端切回 http://192.168.10.5:6104，再停止本目录的服务。

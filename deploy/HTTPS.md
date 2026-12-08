# 拾星：公网 IPv4 HTTPS

这套配置使用 Caddy 和 Let's Encrypt 的 [可公开信任的短期 IP 证书](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability)，不依赖购买域名。证书大约 6 天有效，靠 Caddy 自动续期；不要删除 `caddy_tls_data` 卷。本方案不替代所在地和云服务商的上线要求。

## 生产服务器预检（先不动旧服务）

- 需要已有部署权限、Docker Compose 2.24.4 或更新版本，以及直达服务器的固定公网 IPv4。外部 TCP 80（证书校验）和 443（HTTPS）必须可达。若现有站点或网关已使用 80/443，先停在此处，不能擅自替换。
- 确认当前 Compose 项目名、数据库和上传卷名称、运行中的 API 镜像/启动配置、模型权重位置。保留原配置和镜像，备份数据库和上传卷并验证可恢复，不打印或复制凭据到 Git。所有新命令沿用**原 Compose 项目名**，不要另建一套空数据库。
- 在保留原 `.env` 的基础上配置 `SHIXING_TLS_IP`；如果原来使用图像模型，继续用 `docker-compose.vision.yml`，并在 `SHIXING_VISION_MODEL_FILE` 指向服务器上现有的权重。确认 Docker 网段不冲突。
- 先运行 `docker compose -f docker-compose.yml -f docker-compose.https.yml config --quiet` 检查语法（启用图像需插入对应覆盖文件），不要输出完整配置或密钥。

## 两阶段切换

1. 用上述同一组 Compose 文件执行 `up -d --no-deps caddy`，不要启动或重建 `api`。此时旧 HTTP 端口仍由旧服务使用。先从服务器外验证 `https://公网IP/` 的证书链确实可信且包含此 IP；不使用 `curl -k`。还未接入 API 时 HTTPS 返回 502 并不代表证书失败。若证书校验不通过，停止切换，旧站不动。
2. 仅在证书验证通过并留好回滚副本后，沿用同一项目和文件执行 `up -d --no-deps --build api`。新版 API 不再发布宿主机端口，只在独立代理网络信任 Caddy 的固定地址。独立客户端检查 HTTPS 首页、`/api/health`、模型状态是否和切换前一致，再用合成数据测试注册、旧账号登录和权限。
3. 若需要保留旧二维码和网页链接，在确认旧 API 已释放 8765 后，另加 `-f docker-compose.https-legacy.yml` 并仅 `up -d --no-deps caddy`。旧端口只重定向 GET/HEAD 到 HTTPS，不转发注册或登录提交。旧客户端应改用 HTTPS，更新新增二维码。启用后检查旧网页链接跳转至无端口 HTTPS。
4. 保持 80/443 可达供后续证书续期，启用证书到期告警。不要将 API 的 8765 端口重新直接对公网开放。

## 回滚

先停止占用旧端口的 Caddy（若启用了兼容覆盖），用切换前确认过的镜像和 Compose 配置恢复 API，保留原数据库和上传卷。不要执行 `down -v`，不要在未验证副本时恢复或覆盖生产数据。回滚到 HTTP 后暂停采集任何真实注册资料；若新注册已开放，保持 HTTPS 或暂停登录入口，避免降级后传输账号信息。

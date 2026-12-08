# 拾星 LostLink

西北工业大学软件学院选题 C：校园失物招领（中文界面）。

本仓库为**源码与配置示例**。不含 `.env`、数据库、用户照片、联系方式、模型权重或密钥。

线上演示（若仍可用）：`http://39.105.178.208:8765`

## 目录说明

- `app/`、`backend/`：FastAPI 服务与匹配逻辑（含 Chinese-CLIP 视觉融合，模型缺失时自动降级）
- `web/`：大厅 / 发布 / 消息 / 团队页前端
- `docker-compose.yml`、`Dockerfile`：一键启动 API + Postgres 16
- `.env.example`：环境变量模板（复制为 `.env`，勿提交真实密码）
- `models/`、`data/`：不包含权重或真实用户数据；权重可选挂载，上传照片和数据库使用持久卷

## 学生注册与登录

- 新账号必须填写姓名、学号、手机号、QQ 号和密码，之后用学号登录。学号不能重复；填写信息不等于学校认证。
- 旧账号和团队账号继续用昵称登录，不补录实名资料。系统为新账号生成公开昵称；姓名、学号、手机号和 QQ 不进入大厅、启事、消息或团队统计。认领联系方式仍在发帖时另行填写。
- 服务器拒绝通过远程 HTTP 提交学生注册或学号登录，只有 HTTPS 和本机回环地址可用。不在当前 HTTP 演示地址采集真实资料。部署到 HTTPS 反向代理后，只允许 Uvicorn 信任实际代理的转发头，并限制后端端口仅供代理访问；不要信任任意来源的转发头。
- 数据库升级只新增可空字段和学号唯一索引。正式启用前应限制数据库及备份访问，使用合成资料完成迁移和实机测试。

## 线上 HTTPS

公网 IP 证书、平滑切换与回滚见 [线上 HTTPS 部署](deploy/HTTPS.md)。验证公网 HTTPS 前不要收集真实注册资料。

## 启动

### 本机 Docker（推荐）

需要 Docker Compose v2。干净检出即可构建，不需要权重或示例照片；初始大厅为空，匹配先使用文字和结构化信息。

```bash
cp .env.example .env
# 如需团队数据页，按需编辑 .env 中的 SHIXING_ADMIN_*
docker compose up -d --build
```

默认 API：`http://127.0.0.1:8765`  
健康检查：`curl -s http://127.0.0.1:8765/api/health`；无模型时返回 `ok: true`、`vision_ready: false`

团队数据页：浏览器打开 `/team`，使用服务器 `.env` 中的管理员账号（勿写进仓库）。

### 可选：启用图像匹配

把与当前部署兼容的 ONNX 权重放到 `models/cn_clip_vision.fp16.onnx`。若文件已在其他位置，在 `.env` 里设置宿主机文件路径 `SHIXING_VISION_MODEL_FILE`（建议绝对路径）。启用后检查 `/api/health` 的 `vision_ready` 为 `true`。不要把权重提交到 Git。

```bash
docker compose -f docker-compose.yml -f docker-compose.vision.yml up -d --build
```

不再需要图像匹配时，按默认 Compose 命令重建 API 容器即可，无需删除数据卷。

### 无 Docker（开发）

1. 准备 Postgres，在当前 shell 设置并导出 `DATABASE_URL`（直接运行 Uvicorn 时不会自动读取 `.env`）
2. `python -m venv .venv && source .venv/bin/activate`
3. `pip install -r requirements.txt`
4. `uvicorn backend.main:app --host 0.0.0.0 --port 8765`（入口以仓库内实际模块为准）

视觉模型：将 Chinese-CLIP ViT-B/16 ONNX fp16 放到 `SHIXING_VISION_MODEL` 指向的路径；缺失则仅用文字/结构化匹配。

## 回滚

### Docker Compose 部署回滚

1. 记下当前镜像/容器状态：`docker compose ps`、`docker images`
2. 停服务：`docker compose down`（**不要**加 `-v`，以免清空 Postgres 与上传卷）
3. 检出上一稳定提交：`git checkout <previous-good-sha>`
4. 用上一稳定版本对应的 Compose 配置和模型权重启动；启用图像匹配的版本需继续带上图像配置
5. 验证：打开大厅页，发一条测试招领/寻物；检查 `/team` 能否登录

若新版本已写入不兼容的数据库迁移，请停止写入，使用经验证的备份恢复到独立环境，然后确认恢复结果。不要用 `docker compose down -v` 代替回滚。

### 仅回退前端静态文件

静态资源在 `web/`。用上一版 `web/` 覆盖容器内挂载或重新构建镜像即可；一般无需动数据库。

### 紧急只读

临时把 Compose 中 API 端口映射去掉或在反向代理层下线，保留 `db` 与 `uploads` 卷，便于稍后回滚后再上线。

## 推送前自检（勿提交）

- `.env`、任何真实密码/密钥
- `*.onnx` / 大模型权重
- `data/uploads` 用户照片与数据库转储
- 含演示口令的旧手册正文（如需附件请单独私发）

## 协作约定

改动在 PR 内审查；不自动合并、不自动部署。

## 开源许可

[MIT License](LICENSE) © 2026 拾星 LostLink 团队

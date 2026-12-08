# 拾星 LostLink

西北工业大学软件学院选题 C：校园失物招领（中文界面）。

本仓库为**源码与配置示例**。不含 `.env`、数据库、用户照片、联系方式、模型权重或密钥。

线上演示（若仍可用）：`http://39.105.178.208:8765`

## 目录说明

- `app/`、`backend/`：FastAPI 服务与匹配逻辑（含 Chinese-CLIP 视觉融合，模型缺失时自动降级）
- `web/`：大厅 / 发布 / 消息 / 团队页前端
- `docker-compose.yml`、`Dockerfile`：一键启动 API + Postgres 16
- `.env.example`：环境变量模板（复制为 `.env`，勿提交真实密码）
- `models/`、`data/`：占位说明；运行时按需挂载权重与上传目录

## 启动

### 本机 Docker（推荐）

```bash
cp .env.example .env
# 按需编辑 .env：SHIXING_ADMIN_*、可选 SHIXING_VISION_MODEL
docker compose up -d --build
```

默认 API：`http://127.0.0.1:8765`  
健康检查：`curl -s http://127.0.0.1:8765/api/health`（路径以实际路由为准）

团队数据页：浏览器打开 `/team`，使用服务器 `.env` 中的管理员账号（勿写进仓库）。

### 无 Docker（开发）

1. 准备 Postgres，并把 `DATABASE_URL` 写入 `.env`
2. `python -m venv .venv && source .venv/bin/activate`
3. `pip install -r requirements.txt`
4. `uvicorn backend.main:app --host 0.0.0.0 --port 8765`（入口以仓库内实际模块为准）

视觉模型：将 Chinese-CLIP ViT-B/16 ONNX fp16 放到 `SHIXING_VISION_MODEL` 指向的路径；缺失则仅用文字/结构化匹配。

## 回滚

### Docker Compose 部署回滚

1. 记下当前镜像/容器状态：`docker compose ps`、`docker images`
2. 停服务：`docker compose down`（**不要**加 `-v`，以免清空 Postgres 与上传卷）
3. 检出上一稳定提交：`git checkout <previous-good-sha>`
4. 重新构建并启动：`docker compose up -d --build`
5. 验证：打开大厅页，发一条测试招领/寻物；检查 `/team` 能否登录

若新版本已写入不兼容的数据库迁移且无法前进：

- 优先用备份恢复 Postgres 卷；没有备份时再考虑 `docker compose down -v`（**会删除数据**）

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

新 PR 打开时，由仓库配置的审查流程留下**一条**审查意见；不自动合并、不自动部署。

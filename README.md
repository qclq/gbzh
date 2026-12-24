# 声影 · 播音中心线上影像纪念平台

Vue 3 和 Element Plus 提供成员影像馆及管理工作台。Nginx 分发静态资源并将 API、WebSocket 和 SSE 流量转发到两个 FastAPI 实例。PostgreSQL 存储业务数据、会话及上传任务，MinIO 存储私有媒体，Redis 提供热点内容缓存、限流和跨实例事件转发。

## 本地启动

安装 Docker Desktop 或 Docker Engine 与 Compose v2。首次构建 MinIO 镜像需要访问 Docker Hub、GitHub 和 Go 模块源。

1. 首次启动时，将 [.env.example](.env.example) 复制为 `.env`。升级已有环境时，在现有 `.env` 中增加 `REDIS_PASSWORD`，并保留原有 PostgreSQL 和 MinIO 配置。为两个管理员设置独立密码。
2. 执行 `docker compose up -d --build --wait`。
3. 打开 [声影](http://localhost:8080)。API 文档位于 [Swagger UI](http://localhost:8080/api/docs)，端口由 `APP_PORT` 控制。

管理员从登录页底部进入，账号为 `gbzh` 和 `焘焘`，后者的密码仍通过 `ADMIN_GBZS_PASSWORD` 配置。成员注册后由管理员审批。新成员会话从成功登录起默认保留 30 天，管理员会话保留 12 小时。在有效期内，保留网站 Cookie 和数据库卷即可在重开浏览器或重启应用后恢复登录。成员可勾选「记住该账号」来预填下次登录的姓名，或在登录后通过锁形按钮修改密码。成员可选择 1999 至 2026 级注册。登录后的影像纪念馆首页只展示至少有一名成员通过审核且可登录的年级。2026 级使用年级总览和五个新栏目。左上角显示已注册的成员账号数，包含待审核账号。管理员可管理推荐、留言墙、精选、弹幕和告别词。

视频上限为 3 GiB，图片和音频各 1 GiB。每批最多混合上传 30 个文件，浏览器并行处理两个。系统识别实际文件类型，分发至归档栏目下的照片、视频和音频分类。24 小时内使用相同文件、标题及归档位置可以续传。文件传输完毕后，独立 worker 处理文件，并在页面显示结果。

升级后，`worker` 会用 FFmpeg 逐个为历史视频和新上传的视频生成 720p、360p 播放版。手机和开启节流量模式的浏览器使用 hls.js 时从 360p 起播，再按带宽升降档。桌面默认从 720p 起播，两档都可手动选择。HLS 不可用时会切回 MP4。生成期间仍可使用已有播放版或原片。新版发布后，旧播放文件会保留到两小时签名有效期结束，再由 worker 清理。worker 的临时目录需要能容纳一份原片、两档 MP4 和两档 HLS 文件，后台进度可通过 `docker compose logs -f worker` 查看。

## 数据与部署

- 保留 `pg_data`、`minio_data` 和 `backend_uploads` 三个命名卷。生产升级前应对 PostgreSQL 和 MinIO 做同一时间点的备份。
- 默认仅发布 Nginx 端口。正式部署时启用 HTTPS，设置 `COOKIE_SECURE=true`，并让 `ALLOWED_ORIGINS` 匹配实际访问来源。服务器前置代理和 CDN 需要绕过整个 API 路径的 HTTP 缓存。见 [前置代理配置](docs/前置代理配置.md)。
- 雨云三桶部署沿用服务器 `.env` 的 `S3_ENDPOINT`、`S3_REGION`、`S3_ACCESS_KEY`、`S3_SECRET_KEY` 和 `S3_IMAGE_BUCKET`、`S3_VIDEO_BUCKET`、`S3_AUDIO_BUCKET`。播放版写入视频桶，缩略图和首页封面写入图片桶，历史 MinIO 对象按原路径读取。已登录用户下载雨云原片时会获得 15 分钟有效的 HTTPS 签名链接。公网端点默认使用 HTTPS 的 `S3_ENDPOINT`（宁波示例为 `https://cn-nb2.rains3.com`），内外网端点不同时可设置 `S3_PUBLIC_ENDPOINT`。留在 MinIO 的历史原片仍通过网站下载。仅使用单桶时，可用 `MINIO_PUBLIC_ENDPOINT` 启用该桶的签名下载。
- 聊天室通过 WebSocket 和 Redis 跨实例同步，进入时载入最近 50 条消息。每条消息保存为 `gbzh-chat` 私有桶内的独立 JSON 对象。云端部署需在现有 S3 端点创建该桶，并为应用凭据授予列举、读取和写入权限。使用管理员删消息功能时，还需授予 `gbzh-chat/messages/*` 的 `s3:DeleteObject` 权限。本地部署自动在 MinIO 创建该桶。外层代理需转发 `/api/chat/ws` 的 WebSocket 握手。
- 云端预览使用 2 小时有效的对象链接。HLS 播放列表由应用鉴权并为媒体分片签名。视频桶需允许站点来源（如 `https://www.gbzh.work`）发起 `GET`、`HEAD` 和 `Range` 请求，并向浏览器暴露 `Content-Length`、`Content-Range`、`Accept-Ranges`。确认拖动进度时分片响应为 `206`。图片缩略图可在同一浏览器会话缓存 5 分钟，新照片优先生成 WebP 缩略图。
- 接入 CDN 时保留私有桶和应用鉴权。只有在 CDN 能保留签名所需的请求信息并正确向 S3 回源时，才将 CDN 的 HTTPS 域名配置为 `S3_PUBLIC_ENDPOINT`。应用的 HLS 播放列表和签名跳转不得进入 CDN 共享缓存。先验证私有签名、CORS 和 Range，再启用任何 CDN 缓存策略。
- `/healthz` 检查入口，`/api/health` 检查 PostgreSQL 和 MinIO。Redis 状态单独显示在 `docker compose ps` 中。
- 站内反馈发送至 `1244859104@qq.com`。在 `.env` 中设置支持隐式 TLS 的发信服务器 `FEEDBACK_SMTP_HOST`、端口 `FEEDBACK_SMTP_PORT`（默认 `465`）、发信邮箱 `FEEDBACK_SMTP_USER` 和 SMTP 授权码 `FEEDBACK_SMTP_PASSWORD`，然后运行 `docker compose up -d backend backend_b worker` 使配置生效。发信服务不可用时，表单可把已填写的反馈带入邮件应用。
- 两个副本和 worker 运行在同一 Compose 主机时共享分片卷。跨主机部署需要在相同路径挂载支持原子重命名的共享文件系统。

[架构、数据库迁移、回滚和验收报告](docs/重构交付报告.md)

[登录会话配置、部署和回滚](docs/登录会话交付说明.md)

## 开发

```sh
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build --wait
npm ci
npm run dev
```

Vite 运行在 `127.0.0.1:4173`，通过本机 8000 端口转发 `/api`。后端单独运行时可留空 `REDIS_URL`。需要使用异步上传时设置 `QUEUED_UPLOADS=true`，并通过 `python -m app.worker` 启动 worker。

后端回归测试使用 SQLite 和内存对象存储。在 Windows PowerShell 中运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-test.txt
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe -m pytest backend/tests -q
npm run build
```

# 声影 · 播音中心线上影像纪念平台

依据 [产品策划书](docs/播音中心线上影像纪念平台｜软件产品策划书.md) 实现的四服务应用：Vue 3 + Element Plus、FastAPI、PostgreSQL 16、MinIO、Nginx。

## Docker Compose 启动

需要 Docker Engine 与 Docker Compose v2。首次构建需能访问 Docker Hub、GitHub 和 Go 模块源（MinIO 从固定的官方源码版本构建，首次构建可能较久）。

```sh
cp .env.example .env
# 编辑 .env，设置 POSTGRES_PASSWORD、MINIO_ROOT_PASSWORD
# 设置两个管理员密码 ADMIN_GBZH_PASSWORD 和 ADMIN_GBZS_PASSWORD
docker compose up -d --build
docker compose ps
```

Windows PowerShell 可用 `Copy-Item .env.example .env`。默认访问 http://localhost:8080 。接口文档位于 http://localhost:8080/api/docs ，健康检查位于 `/api/health`。默认仅暴露 Nginx 入口；PostgreSQL、MinIO 和 FastAPI 通过 `app_net` 内网通信。

管理员入口在登录页底部，两个账号是 `gbzh` 和 `gbzs`。密码分别由 `.env` 中的 `ADMIN_GBZH_PASSWORD` 和 `ADMIN_GBZS_PASSWORD` 配置。更改后重启后端会更新密码哈希并撤销旧会话。旧管理员账号在启动时会被停用。正式使用 HTTPS 时设 `COOKIE_SECURE=true`，并将实际访问来源写入 `ALLOWED_ORIGINS`。修改 `APP_PORT` 时也应同步修改该列表。当前版本未提供管理员自助修改密码或数据库迁移工具。

成员从注册页选择年级、栏目并填写姓名、密码。新成员为待审核状态；管理员通过后才能登录。登录后按年级、栏目浏览、上传、下载、评论和回复。媒体上传采用 5 MiB 分片，断线后在 24 小时内选择同一文件与归档信息可续传；单文件上限 100 MiB。后端按文件实际内容校验常见图片、音视频格式，并为图片/视频生成缩略图。

## 数据与权限

- PostgreSQL 存用户、密码哈希、会话、媒体元数据、评论和分片任务；MinIO 私有桶存文件及缩略图；`backend_uploads` 卷保存未完成的分片。三者使用命名卷，执行 `docker compose down` 不删除数据。不要使用 `down -v`，除非确定要清空所有数据。
- 浏览器会话使用 HttpOnly Cookie；管理员有独立登录入口和管理员会话，所有管理接口在服务端检查管理员身份。上传、删除评论及媒体读取均在服务端校验身份与归属。写请求使用同源来源检查与自定义请求头；Nginx 对登录注册接口限速。
- 原先浏览器 localStorage / IndexedDB 的演示数据不会自动迁移。重新部署后，请重新注册和上传需要保留的内容。
- 如果正式公开部署，请在前方配置 HTTPS 反向代理并备份 PostgreSQL 与 MinIO 数据卷。由于这两个存储相互关联，备份和恢复应保持同一时间点。

## 开发与测试

在 Docker 主机上可用 `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build` 向本机开放开发端口：FastAPI `8000`、PostgreSQL `5432`、MinIO `9000/9001`。前端 `npm install && npm run dev` 使用 Vite 的 `/api` 代理连接本机 8000 端口。

后端测试使用 SQLite 和内存对象存储替身，验证 API、权限、分片上传和文件流：

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements-test.txt  # Windows
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q       # Linux/macOS
npm install
npm run build
```

Windows PowerShell 运行测试：`$env:PYTHONPATH='backend'; .\.venv\Scripts\python.exe -m pytest backend/tests -q --basetemp .pytest-tmp`。

已在 Docker Desktop 上执行 `docker compose up -d --build`，四个服务均通过健康检查。还通过真实 HTTP 接口验证了注册、待审核拦截、管理员审核、成员权限隔离、图片分片上传、私有文件及缩略图读取、Range 分段读取和评论；重启四个容器后，成员、媒体文件和评论仍可读取。测试创建的临时媒体和成员记录已清理。
前端还通过 Chromium 冒烟检查了成员导航、移动端布局与管理员入口，没有浏览器运行时错误。

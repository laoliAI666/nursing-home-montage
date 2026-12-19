# Linux 云服务器公网部署指南

本指南用于在 **Ubuntu 22.04 / 24.04 或 Debian 12** 云服务器上将「养老混剪工作台」以多用户、带登录与权限控制的方式安全对外发布。

---

## 1. 推荐配置与一键初始化

- **生产推荐配置**：**8 核 CPU / 16 GB 内存 / 150 GB+ SSD 数据盘**。
- **最低试用配置**：4 核 CPU / 8 GB 内存（**必须配置至少 4 GB swap**，否则渲染 + Whisper 叠加易触发 Linux OOM Killer；工作台检测到 `< 12 GB` 内存时会自动将默认 `render.workers` 限流至 `2`）。

### 一键初始化脚本（推荐）

将源码放置到 `/srv/montage-project/.agents/skills/nursing-home-montage` 后，直接运行内置初始化脚本（会自动安装 Chromium 全部系统共享库、将 `uv` 软链到 `/usr/local/bin/uv`、预装 Python 3.11 + 共享 `runtime-venv`、通过 `HF_ENDPOINT` 预拉 `faster-whisper` 模型、预热 pinned HyperFrames 并运行 `doctor` 自检）：

- **方式 A：无域名纯 IP + 自签 HTTPS 一键部署（最快，免备案，自动建 Swap / Nginx / systemd / 部署密钥）**

  云防火墙放行 `22` 与 `8080`（或自定义高位端口）后执行：

  ```bash
  sudo SERVER_IP=你的公网IP \
    PUBLIC_PORT=8080 \
    PROJECT_DIR=/srv/montage-project \
    HF_ENDPOINT=https://hf-mirror.com \
    bash /srv/montage-project/.agents/skills/nursing-home-montage/scripts/deploy/setup-linux.sh
  ```

  执行完成后即可直接访问 `https://你的公网IP:8080`（首次浏览器点击「高级 → 继续前往」信任自签证书），并会打印 GitHub Actions 所需的 3 个部署 Secrets。若希望纯 HTTP 访问，可额外追加 `TLS_MODE=none`。

- **方式 B：绑定域名 + Let's Encrypt 正式 HTTPS**

  ```bash
  sudo PROJECT_DIR=/srv/montage-project \
    PUBLIC_ORIGIN=https://studio.example.com \
    HF_ENDPOINT=https://hf-mirror.com \
    bash /srv/montage-project/.agents/skills/nursing-home-montage/scripts/deploy/setup-linux.sh
  ```

### 手动安装依赖（如需分步执行）

```bash
sudo apt-get update
# 注意：Ubuntu 24.04 用 libasound2t64，Ubuntu 22.04 / Debian 12 用 libasound2
sudo apt-get install -y --no-install-recommends \
  ca-certificates curl git ffmpeg poppler-utils \
  python3 python3-venv nginx certbot python3-certbot-nginx \
  fonts-noto-cjk \
  libnss3 libgbm1 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
  libpango-1.0-0 libcairo2 libexpat1 libfontconfig1 libdbus-1-3 \
  libasound2t64 || sudo apt-get install -y libasound2

# 安装 Node.js 22 LTS（HyperFrames >= 0.9.44 要求 Node >= 22）
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y nodejs

# 安装 uv 并软链至 /usr/local/bin/uv（避免 systemd 找不到 ~/.local/bin/uv）
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh
sudo chmod 755 /usr/local/bin/uv
```

> **从 macOS / Windows 迁移 `.montage/project.json` 注意事项**：
> 工作台已在代码层自动忽略失效的跨平台路径并回退至内置开源字体（`LXGWWenKai-Regular.ttf` / `NotoSansSC-Black.otf`）与默认 HyperFrames，但仍建议迁移后清理旧配置里的 `render.cli_path`、macOS `Hannotate.ttc`、`reference_asset` 与 `access_keys.file`，并执行 `python3 scripts/project.py --project /srv/montage-project doctor --check-browser` 验证全部绿灯。

- **多平台分发 CLI（蚁小二 `yxer`）**：
  - 在 Linux 无桌面环境下，请在工作台「设置 → 多平台分发（蚁小二）」中选择 **云发布通道 (`cloud`)**，或在另一台保持在线的办公机登录蚁小二客户端并填写对应 `ClientID`。

---

## 2. 目录规划与权限

建议创建独立运行用户（如 `montage`），避免以 `root` 直接跑 Web 服务：

```bash
sudo useradd -m -s /bin/bash montage
sudo mkdir -p /srv/montage-project
sudo chown -R montage:montage /srv/montage-project
```

将项目目录与 `.agents/skills/nursing-home-montage` 放到 `/srv/montage-project`。工作台会自动对 `.montage/secrets.json` 与 `.montage/workbench/workbench.db`（含 `-wal` / `-shm`）强制设置 `0o600` 权限。

---

## 3. 使用 `systemd` + `boot_guard.py` 托管工作台服务

强烈建议使用内置轻量守护包装器 `boot_guard.py` 启动服务：一旦在线升级后的新版本连续 2 次未能完成健康启动，守护进程会自动从 `.montage/updates/backups/` 还原上一版本代码，避免触发 `systemd StartLimitBurst` 永久宕机。

创建 `/etc/systemd/system/montage-workbench.service`：

```ini
[Unit]
Description=Nursing Home Montage Workbench (Server Mode)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=montage
Group=montage
WorkingDirectory=/srv/montage-project
Environment=PATH=/usr/local/bin:/usr/bin:/bin
Environment=HF_ENDPOINT=https://hf-mirror.com
Environment=MONTAGE_WORKBENCH_MODE=server
Environment=MONTAGE_WORKBENCH_BIND=127.0.0.1
Environment=MONTAGE_WORKBENCH_PORT=8765
Environment=MONTAGE_TRUST_PROXY=1
Environment=MONTAGE_PUBLIC_ORIGIN=https://studio.example.com
Environment=MONTAGE_MEDIA_ACCEL_PREFIX=/_internal_media
ExecStart=/usr/bin/python3 /srv/montage-project/.agents/skills/nursing-home-montage/scripts/workbench/boot_guard.py \
  --project /srv/montage-project \
  --mode server \
  --bind 127.0.0.1 \
  --port 8765 \
  --trust-proxy \
  --public-origin https://studio.example.com \
  --media-accel-prefix /_internal_media
Restart=always
RestartSec=3
TimeoutStopSec=45
MemoryHigh=12G
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

> 若在 4 核 8 GB 试用主机上运行，请将 `MemoryHigh` 调整为 `6G` 并确保已启用 4 GB swap；若在加固容器/无沙箱内核环境下 Chromium 启动报错，可在项目设置中将 `render.browser_sandbox` 设为 `"disabled"`。

启用并启动服务：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now montage-workbench
sudo systemctl status montage-workbench
```

> **安全要点**：
> 1. Python 服务仅绑定在 `127.0.0.1:8765`，绝不直接暴露到公网；云安全组仅放行 `80/443`（和按需的 `22`）。
> 2. `--mode server` 强制校验 `--public-origin` 非空，拒绝未授权 `Host` 头。
> 3. 收到 `SIGTERM` 时服务会优雅排空 HTTP 请求并给在途付费子进程临界区落盘时间（配合 `TimeoutStopSec=45`）。

---

## 4. Nginx HTTPS 反向代理配置（含 `X-Accel-Redirect` 零拷贝媒体卸载）

创建 `/etc/nginx/sites-available/montage-workbench.conf`：

```nginx
server {
    listen 80;
    server_name studio.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name studio.example.com;

    # 使用 certbot --nginx 自动签发与续期证书
    ssl_certificate     /etc/letsencrypt/live/studio.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/studio.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    # 支持单条最大 2GB 的实拍素材上传
    client_max_body_size 2100m;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;

    # 开启文本/JSON/前端静态资源压缩，降低高频状态轮询与页面加载流量
    gzip on;
    gzip_vary on;
    gzip_proxied any;
    gzip_min_length 1024;
    gzip_comp_level 5;
    gzip_types text/plain text/css application/json application/javascript text/javascript application/xml image/svg+xml;

    # 仅限内部 X-Accel-Redirect 跳转，鉴权仍由 Python 工作台完成，视频 Range 流由 Nginx 零拷贝直出
    location /_internal_media/ {
        internal;
        alias /srv/montage-project/;
    }

    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

> **注意**：Nginx `www-data` 进程需对 `/srv/montage-project` 及成片目录有读取/遍历权限（或将 `www-data` 加入 `montage` 组并给媒体目录 `750` 权限）；若暂不启用零拷贝卸载，省略 `--media-accel-prefix` 即可。

启用配置并申请免费 SSL 证书：

```bash
sudo ln -sf /etc/nginx/sites-available/montage-workbench.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d studio.example.com
```

---

## 5. 首次初始化与日常运维

1. **安全初始化超级管理员（防公网抢注）**：
   - **方式 A（推荐，命令行直接创建）**：
     ```bash
     sudo -u montage /usr/bin/python3 \
       /srv/montage-project/.agents/skills/nursing-home-montage/scripts/workbench/server.py \
       --project /srv/montage-project --mode server --init-superadmin --username admin
     ```
   - **方式 B（Web 界面 + 一次性口令）**：
     `--mode server` 首次无账号启动时会在日志中打印 15 分钟有效的一次性 `BOOTSTRAP_TOKEN`，先执行：
     ```bash
     sudo journalctl -u montage-workbench -n 50 --no-pager | grep BOOTSTRAP_TOKEN
     ```
     打开 `https://studio.example.com/`，在「初始化超级管理员」页面填入该一次性口令、用户名与强密码后即可进入工作台。
2. **配置国内私有对象存储（数字人音频中转）**：
   - `--mode server` 严禁默认将克隆音色口播传到海外公开图床 `tmpfile.link`。请在「设置 → 数字人音频中转」中配置 **火山引擎 TOS** 或 **阿里云 OSS**（签名 URL 有效期自动封顶 30 分钟，任务完成后立即删除云端对象）。
3. **内置自动保洁与磁盘低水位保护**：
   - 工作台自动将依赖环境复用至 `.montage/workbench/runtime-venv/<deps-hash>/`，素材网页上传入库后立即清理暂存，后台定时清理超 24 小时孤立上传、0 引用旧冻结引擎与多余缓存；当可用磁盘空间低于 `10 GB`（可通过 `MONTAGE_DISK_MIN_FREE_GB` 调整）时会自动暂停接新单并告警。
4. **忘记超级管理员密码时的紧急重置**：

```bash
sudo -u montage /usr/bin/python3 \
  /srv/montage-project/.agents/skills/nursing-home-montage/scripts/workbench/server.py \
  --project /srv/montage-project \
  --reset-superadmin
```

5. **SQLite WAL 定时热备份**（建议每日 `cron` 备份 `workbench.db`、`project.json`、`secrets.json`）：

```bash
sqlite3 /srv/montage-project/.montage/workbench/workbench.db \
  ".backup '/var/backups/montage/workbench-$(date +%F).db'"
```

6. **在线自动升级、测试环境 GitHub Actions 持续部署与自动回滚**：
   - **测试环境 GitHub Actions 自动推送部署（仅限开发/测试服务器，禁止用于正式生产环境）**：仓库内置 `.github/workflows/deploy.yml` 与 `scripts/deploy/remote-deploy.py`，仅用于开发测试机快速验证。在 GitHub 仓库 `Settings → Secrets and variables → Actions` 配置 `DEPLOY_HOST`、`DEPLOY_USER`（默认 `montage`）、`DEPLOY_SSH_KEY` 后，推送 `main`、发布 Release 或手动点击 `Run workflow` 会先跑语法/导入预检，再通过 `scp` 推送纯运行包到测试机，经 `/api/internal/blockers` 拦截活跃任务后原子替换并接入 `boot_guard.py` 自动回滚。不需要时可设 `AUTO_DEPLOY_ON_PUSH=false` 暂停自动推，或直接删除 `DEPLOY_HOST`/`DEPLOY_SSH_KEY` 彻底停用（流水线将自动降级为仅做语法预检）。
   - **正式生产环境升级（唯一允许方式：Web 界面在线一键升级）**：正式上线后的生产服务器**严禁配置 CI 自动推送覆盖**，统一由管理员在工作台界面通过内置更新器从官方 GitHub 正式 Release 检查并触发升级，替换前自动校验 `SHA256SUMS`（支持可选 `SHA256SUMS.sig` Ed25519 公钥验签）、全量 `py_compile` 语法检查与核心模块只读导入预检；
   - 在 `boot_guard.py` + `systemd` 托管下，若升级后新版连续 2 次启动失败未能写入健康标记，守护进程自动从 `.montage/updates/backups/` 原子回滚并重新拉起旧版。
   - 如个别云服务器需要网络代理或镜像前缀，可在 `systemd` 服务 `[Service]` 中按需添加：
     - `Environment=HTTPS_PROXY=http://127.0.0.1:7890`
     - `Environment=MONTAGE_GITHUB_MIRROR=https://...`
     - `Environment=MONTAGE_GITHUB_TOKEN=ghp_...`
     - `Environment=MONTAGE_RELEASE_PUBLIC_KEY=...`（可选：自定义 Ed25519 公钥 PEM 路径以强制验签）

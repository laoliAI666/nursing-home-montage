#!/usr/bin/env bash
# Nursing Home Montage Workbench — Ubuntu 22.04/24.04 & Debian 12 one-shot bootstrap
# Supports both:
#   1) Zero-domain IP mode (default self-signed HTTPS on port 8080):
#      sudo SERVER_IP=1.2.3.4 PUBLIC_PORT=8080 bash .../setup-linux.sh
#   2) Domain + Let's Encrypt mode:
#      sudo PUBLIC_ORIGIN=https://studio.example.com AUTO_CONFIGURE=1 bash .../setup-linux.sh
#
# Installs system deps (including Chromium shared libs), symlinks uv to /usr/local/bin,
# pre-warms Python 3.11 + shared runtime-venv + HyperFrames + faster-whisper cache,
# optionally provisions 4GB swap, systemd (with boot_guard.py), Nginx (X-Accel-Redirect),
# self-signed IP TLS cert, least-privilege CI deploy sudoers, and SSH deploy keypair.
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/srv/montage-project}"
SERVICE_USER="${SERVICE_USER:-montage}"
SERVICE_NAME="${SERVICE_NAME:-montage-workbench}"
SERVER_IP="${SERVER_IP:-}"
PUBLIC_PORT="${PUBLIC_PORT:-}"
TLS_MODE="${TLS_MODE:-auto}" # auto | self-signed | certbot | none
PUBLIC_ORIGIN="${PUBLIC_ORIGIN:-}"
WORKBENCH_PORT="${WORKBENCH_PORT:-8765}"
HYPERFRAMES_VERSION="${HYPERFRAMES_VERSION:-0.9.44}"
HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
PREFETCH_WHISPER="${PREFETCH_WHISPER:-1}"
AUTO_CONFIGURE="${AUTO_CONFIGURE:-auto}"   # auto | 1 | 0
AUTO_SWAP="${AUTO_SWAP:-auto}"             # auto | 1 | 0
SETUP_DEPLOY_KEY="${SETUP_DEPLOY_KEY:-auto}" # auto | 1 | 0

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "[ERROR] 请以 root 或 sudo 权限运行本初始化脚本。" >&2
  exit 1
fi

is_ipv4() {
  [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]
}

# Resolve access mode, origin, port, and TLS mode
if [[ -n "$SERVER_IP" ]]; then
  PUBLIC_PORT="${PUBLIC_PORT:-8080}"
  if [[ "$TLS_MODE" == "auto" ]]; then
    TLS_MODE="self-signed"
  fi
  if [[ -z "$PUBLIC_ORIGIN" ]]; then
    if [[ "$TLS_MODE" == "none" ]]; then
      if [[ "$PUBLIC_PORT" == "80" ]]; then
        PUBLIC_ORIGIN="http://${SERVER_IP}"
      else
        PUBLIC_ORIGIN="http://${SERVER_IP}:${PUBLIC_PORT}"
      fi
    else
      if [[ "$PUBLIC_PORT" == "443" ]]; then
        PUBLIC_ORIGIN="https://${SERVER_IP}"
      else
        PUBLIC_ORIGIN="https://${SERVER_IP}:${PUBLIC_PORT}"
      fi
    fi
  fi
  if [[ "$AUTO_CONFIGURE" == "auto" ]]; then
    AUTO_CONFIGURE="1"
  fi
else
  PUBLIC_ORIGIN="${PUBLIC_ORIGIN:-https://studio.example.com}"
  if [[ "$AUTO_CONFIGURE" == "auto" ]]; then
    AUTO_CONFIGURE="0"
  fi
fi

# Parse host/scheme/port from PUBLIC_ORIGIN
ORIGIN_NO_SCHEME="${PUBLIC_ORIGIN#*://}"
ORIGIN_SCHEME="${PUBLIC_ORIGIN%%://*}"
ORIGIN_HOSTPORT="${ORIGIN_NO_SCHEME%%/*}"
ORIGIN_HOST="${ORIGIN_HOSTPORT%%:*}"
if [[ "$ORIGIN_HOSTPORT" == *:* ]]; then
  ORIGIN_PORT="${ORIGIN_HOSTPORT##*:}"
else
  if [[ "$ORIGIN_SCHEME" == "http" ]]; then
    ORIGIN_PORT="80"
  else
    ORIGIN_PORT="443"
  fi
fi
PUBLIC_PORT="${PUBLIC_PORT:-$ORIGIN_PORT}"

if [[ "$TLS_MODE" == "auto" ]]; then
  if [[ "$ORIGIN_SCHEME" == "http" ]]; then
    TLS_MODE="none"
  elif is_ipv4 "$ORIGIN_HOST"; then
    TLS_MODE="self-signed"
  else
    TLS_MODE="certbot"
  fi
fi

if [[ "$AUTO_SWAP" == "auto" ]]; then
  AUTO_SWAP="$AUTO_CONFIGURE"
fi
if [[ "$SETUP_DEPLOY_KEY" == "auto" ]]; then
  SETUP_DEPLOY_KEY="$AUTO_CONFIGURE"
fi

echo "==> 初始化参数摘要："
echo "    PROJECT_DIR    = ${PROJECT_DIR}"
echo "    PUBLIC_ORIGIN  = ${PUBLIC_ORIGIN}"
echo "    PUBLIC_PORT    = ${PUBLIC_PORT} (TLS_MODE=${TLS_MODE})"
echo "    AUTO_CONFIGURE = ${AUTO_CONFIGURE} (AUTO_SWAP=${AUTO_SWAP}, SETUP_DEPLOY_KEY=${SETUP_DEPLOY_KEY})"

echo "==> [1/8] 安装基础依赖与 Chromium 共享库..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
ASOUND_PKG="libasound2"
if apt-cache show libasound2t64 >/dev/null 2>&1; then
  ASOUND_PKG="libasound2t64"
fi
apt-get install -y --no-install-recommends \
  ca-certificates curl git ffmpeg poppler-utils openssl rsync \
  python3 python3-venv nginx certbot python3-certbot-nginx \
  fonts-noto-cjk \
  libnss3 libgbm1 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
  libpango-1.0-0 libcairo2 libexpat1 libfontconfig1 libdbus-1-3 \
  "$ASOUND_PKG"

echo "==> [2/8] 检查 Node.js 22 LTS..."
if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/^v//' | cut -d. -f1)" -lt 22 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi

echo "==> [3/8] 安装 uv 并软链至 /usr/local/bin/uv..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
if [[ ! -x /usr/local/bin/uv ]]; then
  UV_BIN="$(command -v uv || echo /root/.local/bin/uv)"
  ln -sf "$UV_BIN" /usr/local/bin/uv
fi
chmod 755 /usr/local/bin/uv

echo "==> [4/8] 准备运行账号、目录权限与 Swap..."
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$SERVICE_USER"
fi
mkdir -p "$PROJECT_DIR"
chown -R "$SERVICE_USER:$SERVICE_USER" "$PROJECT_DIR"
chmod 750 "$PROJECT_DIR"
if id -u www-data >/dev/null 2>&1; then
  usermod -aG "$SERVICE_USER" www-data || true
fi

MEM_KB="$(awk '/MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
MEM_GB=$(( MEM_KB / 1024 / 1024 ))
SWAP_KB="$(awk '/SwapTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
echo "    宿主机物理内存: ~${MEM_GB} GB (推荐生产配置: 8 核 16 GB)"
if [[ "$MEM_GB" -lt 12 && "$SWAP_KB" -lt 3500000 ]]; then
  if [[ "$AUTO_SWAP" == "1" ]]; then
    echo "    检测到内存 < 12 GB 且 swap < 4 GB，正在自动创建 4 GB /swapfile..."
    if [[ ! -f /swapfile ]]; then
      fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096 status=progress
      chmod 600 /swapfile
      mkswap /swapfile
    fi
    swapon /swapfile || true
    if ! grep -q '^/swapfile ' /etc/fstab 2>/dev/null; then
      echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
  else
    echo "    [WARN] 当前内存不足 12 GB 且 swap < 4 GB，强烈建议添加 4 GB swap 防止渲染/Whisper OOM:"
    echo "           sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile"
  fi
fi

echo "==> [5/8] 预装 Python 3.11、HyperFrames@${HYPERFRAMES_VERSION}、无头 Chromium 与共享虚拟环境..."
cd "$PROJECT_DIR"
SKILL_DIR="$PROJECT_DIR/.agents/skills/nursing-home-montage"
sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
  UV_CACHE_DIR="$PROJECT_DIR/.montage/workbench/uv-cache" \
  /usr/local/bin/uv python install 3.11

sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
  npx --yes "hyperframes@${HYPERFRAMES_VERSION}" --version >/dev/null
sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
  npx --yes "hyperframes@${HYPERFRAMES_VERSION}" browser ensure

if [[ -d "$SKILL_DIR" ]]; then
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    python3 -c "import sys; sys.path.insert(0, '$SKILL_DIR/scripts'); from pathlib import Path; import runtime_env; print('montage venv:', runtime_env.ensure_shared_venv(Path('$SKILL_DIR/scripts/montage.py'), project_root=Path('$PROJECT_DIR'))); print('avatar venv:', runtime_env.ensure_shared_venv(Path('$SKILL_DIR/modules/digital-human/scripts/generate.py'), project_root=Path('$PROJECT_DIR')))"
fi

if [[ "$PREFETCH_WHISPER" == "1" && -d "$SKILL_DIR" ]]; then
  echo "==> [6/8] 预下载 faster-whisper medium/base 与轻量 RVM MobileNetV3 抠像模型 (HF_ENDPOINT=${HF_ENDPOINT})..."
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    HF_ENDPOINT="$HF_ENDPOINT" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    python3 -c "import sys; sys.path.insert(0, '$SKILL_DIR/scripts'); from pathlib import Path; import runtime_env, subprocess; py = runtime_env.ensure_shared_venv(Path('$SKILL_DIR/scripts/montage.py'), project_root=Path('$PROJECT_DIR')); subprocess.run([str(py), '-c', 'from faster_whisper import WhisperModel; WhisperModel(\"base\", device=\"cpu\", compute_type=\"int8\"); WhisperModel(\"medium\", device=\"cpu\", compute_type=\"int8\")'], check=True)"
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    python3 -c "import sys; sys.path.insert(0, '$SKILL_DIR/scripts'); import outline_presenter as op; p = op.find_rvm_model(auto_download=True); print('RVM model:', p)" || true
else
  echo "==> [6/8] 跳过 Whisper 预下载 (PREFETCH_WHISPER=${PREFETCH_WHISPER})。"
fi

echo "==> [7/8] 运行启动前自检..."
if [[ -f "$SKILL_DIR/scripts/project.py" ]]; then
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    MONTAGE_WORKBENCH_MODE=server \
    python3 "$SKILL_DIR/scripts/project.py" --project "$PROJECT_DIR" init >/dev/null
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    MONTAGE_WORKBENCH_MODE=server \
    python3 "$SKILL_DIR/scripts/project.py" --project "$PROJECT_DIR" doctor --check-browser || true
fi

MEM_HIGH="12G"
if [[ "$MEM_GB" -lt 12 ]]; then
  MEM_HIGH="6G"
fi

SYSTEMD_UNIT_CONTENT="[Unit]
Description=Nursing Home Montage Workbench (Server Mode)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${PROJECT_DIR}
Environment=PATH=/usr/local/bin:/usr/bin:/bin
Environment=HF_ENDPOINT=${HF_ENDPOINT}
Environment=MONTAGE_WORKBENCH_MODE=server
Environment=MONTAGE_WORKBENCH_BIND=127.0.0.1
Environment=MONTAGE_WORKBENCH_PORT=${WORKBENCH_PORT}
Environment=MONTAGE_TRUST_PROXY=1
Environment=MONTAGE_PUBLIC_ORIGIN=${PUBLIC_ORIGIN}
Environment=MONTAGE_MEDIA_ACCEL_PREFIX=/_internal_media
ExecStart=/usr/bin/python3 ${SKILL_DIR}/scripts/workbench/boot_guard.py \\
  --project ${PROJECT_DIR} \\
  --mode server \\
  --bind 127.0.0.1 \\
  --port ${WORKBENCH_PORT} \\
  --trust-proxy \\
  --public-origin ${PUBLIC_ORIGIN} \\
  --media-accel-prefix /_internal_media
Restart=always
RestartSec=3
TimeoutStopSec=45
MemoryHigh=${MEM_HIGH}
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target"

render_nginx_conf() {
  local proto_hdr="https"
  local listen_block=""
  local ssl_block=""
  local server_name_val="${ORIGIN_HOST}"

  if [[ "$TLS_MODE" == "none" ]]; then
    proto_hdr="http"
    listen_block="    listen ${PUBLIC_PORT};"
  elif [[ "$TLS_MODE" == "self-signed" ]]; then
    listen_block="    listen ${PUBLIC_PORT} ssl http2;"
    ssl_block="    ssl_certificate     /etc/nginx/ssl/${SERVICE_NAME}.crt;
    ssl_certificate_key /etc/nginx/ssl/${SERVICE_NAME}.key;
    ssl_protocols TLSv1.2 TLSv1.3;"
  else
    listen_block="    listen ${PUBLIC_PORT} ssl http2;"
    ssl_block="    ssl_certificate     /etc/letsencrypt/live/${ORIGIN_HOST}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/${ORIGIN_HOST}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;"
  fi

  cat <<NGINX_EOF
server {
${listen_block}
    server_name ${server_name_val};

${ssl_block}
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
        alias ${PROJECT_DIR}/;
    }

    location / {
        proxy_pass http://127.0.0.1:${WORKBENCH_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto ${proto_hdr};
    }
}
NGINX_EOF
}

if [[ "$AUTO_CONFIGURE" == "1" ]]; then
  echo "==> [8/8] 自动写入 systemd、Nginx、自签证书与 CI 部署权限..."

  # 1. Self-signed TLS certificate for zero-domain IP HTTPS
  if [[ "$TLS_MODE" == "self-signed" ]]; then
    mkdir -p /etc/nginx/ssl
    CRT_PATH="/etc/nginx/ssl/${SERVICE_NAME}.crt"
    KEY_PATH="/etc/nginx/ssl/${SERVICE_NAME}.key"
    if [[ ! -f "$CRT_PATH" || ! -f "$KEY_PATH" || "${FORCE_REGEN_CERT:-0}" == "1" ]]; then
      if is_ipv4 "$ORIGIN_HOST"; then
        SAN_VALUE="IP:${ORIGIN_HOST}"
      else
        SAN_VALUE="DNS:${ORIGIN_HOST}"
      fi
      openssl req -x509 -nodes -newkey rsa:2048 -days 3650 \
        -keyout "$KEY_PATH" \
        -out "$CRT_PATH" \
        -subj "/CN=${ORIGIN_HOST}" \
        -addext "subjectAltName=${SAN_VALUE}"
      chmod 600 "$KEY_PATH"
      chmod 644 "$CRT_PATH"
    fi
  fi

  # 2. systemd unit
  printf '%s\n' "$SYSTEMD_UNIT_CONTENT" > "/etc/systemd/system/${SERVICE_NAME}.service"
  systemctl daemon-reload
  systemctl enable --now "${SERVICE_NAME}"

  # 3. Least-privilege sudoers for GitHub Actions remote-deploy.py
  SYSTEMCTL_BIN="$(command -v systemctl || echo /usr/bin/systemctl)"
  SUDOERS_FILE="/etc/sudoers.d/${SERVICE_NAME}-deploy"
  cat > "$SUDOERS_FILE" <<SUDO_EOF
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} restart ${SERVICE_NAME}, ${SYSTEMCTL_BIN} is-active ${SERVICE_NAME}, ${SYSTEMCTL_BIN} status ${SERVICE_NAME}
SUDO_EOF
  chmod 440 "$SUDOERS_FILE"
  visudo -cf "$SUDOERS_FILE" >/dev/null

  # 4. Nginx site configuration
  NGINX_CONF="/etc/nginx/sites-available/${SERVICE_NAME}.conf"
  if [[ "$TLS_MODE" != "certbot" ]]; then
    render_nginx_conf > "$NGINX_CONF"
    ln -sf "$NGINX_CONF" "/etc/nginx/sites-enabled/${SERVICE_NAME}.conf"
    if [[ "$PUBLIC_PORT" == "80" && -L /etc/nginx/sites-enabled/default ]]; then
      rm -f /etc/nginx/sites-enabled/default
    fi
    nginx -t
    systemctl enable --now nginx
    systemctl reload nginx
  else
    echo "    [INFO] TLS_MODE=certbot，请确保域名 ${ORIGIN_HOST} 已解析到本机并按指南执行 certbot --nginx -d ${ORIGIN_HOST}。"
  fi

  # 5. Optional dedicated ed25519 SSH keypair for GitHub Actions CI/CD
  DEPLOY_KEY_PATH=""
  if [[ "$SETUP_DEPLOY_KEY" == "1" ]]; then
    USER_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
    SSH_DIR="${USER_HOME}/.ssh"
    DEPLOY_KEY_PATH="${SSH_DIR}/github_actions_deploy"
    mkdir -p "$SSH_DIR"
    chmod 700 "$SSH_DIR"
    if [[ ! -f "$DEPLOY_KEY_PATH" ]]; then
      ssh-keygen -t ed25519 -N "" -C "github-actions-deploy@${ORIGIN_HOST}" -f "$DEPLOY_KEY_PATH" >/dev/null
    fi
    touch "${SSH_DIR}/authorized_keys"
    PUB_KEY="$(cat "${DEPLOY_KEY_PATH}.pub")"
    if ! grep -Fq "$PUB_KEY" "${SSH_DIR}/authorized_keys"; then
      printf '%s\n' "$PUB_KEY" >> "${SSH_DIR}/authorized_keys"
    fi
    chmod 600 "${SSH_DIR}/authorized_keys" "$DEPLOY_KEY_PATH"
    chmod 644 "${DEPLOY_KEY_PATH}.pub"
    chown -R "${SERVICE_USER}:${SERVICE_USER}" "$SSH_DIR"
  fi

  # 6. Wait for /healthz readiness
  echo "==> 等待工作台健康探针 http://127.0.0.1:${WORKBENCH_PORT}/healthz 就绪..."
  READY=0
  for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${WORKBENCH_PORT}/healthz" >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done

  echo ""
  echo "========================================================================"
  if [[ "$READY" == "1" ]]; then
    echo "部署完成！工作台已启动并通过 /healthz 探针。"
  else
    echo "[WARN] 服务尚未在 30 秒内返回 /healthz，请查看日志: sudo journalctl -u ${SERVICE_NAME} -n 50 --no-pager"
  fi
  echo ""
  echo "访问地址: ${PUBLIC_ORIGIN}"
  echo "查看首次 15 分钟有效超管初始化口令:"
  echo "  sudo journalctl -u ${SERVICE_NAME} -n 50 --no-pager | grep BOOTSTRAP_TOKEN"
  echo "或直接命令行创建超管:"
  echo "  sudo -u ${SERVICE_USER} /usr/bin/python3 ${SKILL_DIR}/scripts/workbench/server.py --project ${PROJECT_DIR} --mode server --init-superadmin --username admin"
  if [[ -n "$DEPLOY_KEY_PATH" ]]; then
    echo ""
    echo "GitHub Actions 自动部署 Secrets 配置（仓库 Settings -> Secrets -> Actions）："
    echo "  DEPLOY_HOST    = ${ORIGIN_HOST}"
    echo "  DEPLOY_USER    = ${SERVICE_USER}"
    echo "  DEPLOY_SSH_KEY = 执行以下命令查看私钥全文并复制："
    echo "                   sudo cat ${DEPLOY_KEY_PATH}"
  fi
  echo "========================================================================"
else
  cat <<EOF

========================================================================
初始化完成！请按以下步骤配置 systemd 与 Nginx（或加 AUTO_CONFIGURE=1 自动写入）：

1) 创建 /etc/systemd/system/${SERVICE_NAME}.service：
${SYSTEMD_UNIT_CONTENT}

2) 首次启动后查看 15 分钟有效的一次性超管初始化口令（或执行 --init-superadmin）：
   sudo journalctl -u ${SERVICE_NAME} -n 50 --no-pager

3) Nginx 需包含内部媒体零拷贝映射块（X-Accel-Redirect）：
   location /_internal_media/ {
       internal;
       alias ${PROJECT_DIR}/;
   }
========================================================================
EOF
fi

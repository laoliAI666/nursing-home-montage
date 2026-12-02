#!/usr/bin/env bash
# Nursing Home Montage Workbench — Ubuntu 22.04/24.04 & Debian 12 one-shot bootstrap
# Installs system deps (including Chromium shared libs), symlinks uv to /usr/local/bin,
# pre-warms Python 3.11 + shared runtime-venv + HyperFrames + faster-whisper cache,
# checks swap on <12GB hosts, and prints systemd + Nginx (X-Accel-Redirect) configs.
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/srv/montage-project}"
SERVICE_USER="${SERVICE_USER:-montage}"
PUBLIC_ORIGIN="${PUBLIC_ORIGIN:-https://studio.example.com}"
WORKBENCH_PORT="${WORKBENCH_PORT:-8765}"
HYPERFRAMES_VERSION="${HYPERFRAMES_VERSION:-0.9.44}"
HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
PREFETCH_WHISPER="${PREFETCH_WHISPER:-1}"

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "[ERROR] 请以 root 或 sudo 权限运行本初始化脚本。" >&2
  exit 1
fi

echo "==> [1/7] 安装基础依赖与 Chromium 共享库..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
ASOUND_PKG="libasound2"
if apt-cache show libasound2t64 >/dev/null 2>&1; then
  ASOUND_PKG="libasound2t64"
fi
apt-get install -y --no-install-recommends \
  ca-certificates curl git ffmpeg poppler-utils \
  python3 python3-venv nginx certbot python3-certbot-nginx \
  fonts-noto-cjk \
  libnss3 libgbm1 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
  libpango-1.0-0 libcairo2 libexpat1 libfontconfig1 libdbus-1-3 \
  "$ASOUND_PKG"

echo "==> [2/7] 检查 Node.js 20 LTS..."
if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/^v//' | cut -d. -f1)" -lt 20 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
  apt-get install -y nodejs
fi

echo "==> [3/7] 安装 uv 并软链至 /usr/local/bin/uv..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
if [[ ! -x /usr/local/bin/uv ]]; then
  UV_BIN="$(command -v uv || echo /root/.local/bin/uv)"
  ln -sf "$UV_BIN" /usr/local/bin/uv
fi
chmod 755 /usr/local/bin/uv

echo "==> [4/7] 准备运行账号与项目目录..."
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$SERVICE_USER"
fi
mkdir -p "$PROJECT_DIR"
chown -R "$SERVICE_USER:$SERVICE_USER" "$PROJECT_DIR"

MEM_KB="$(awk '/MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
MEM_GB=$(( MEM_KB / 1024 / 1024 ))
SWAP_KB="$(awk '/SwapTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
echo "    宿主机物理内存: ~${MEM_GB} GB (推荐生产配置: 8 核 16 GB)"
if [[ "$MEM_GB" -lt 12 && "$SWAP_KB" -lt 3500000 ]]; then
  echo "    [WARN] 当前内存不足 12 GB 且 swap < 4 GB，强烈建议添加 4 GB swap 防止渲染/Whisper OOM:"
  echo "           sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile"
fi

echo "==> [5/7] 预装 Python 3.11、HyperFrames@${HYPERFRAMES_VERSION} 与共享虚拟环境..."
SKILL_DIR="$PROJECT_DIR/.agents/skills/nursing-home-montage"
sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
  UV_CACHE_DIR="$PROJECT_DIR/.montage/workbench/uv-cache" \
  /usr/local/bin/uv python install 3.11

sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
  npx --yes "hyperframes@${HYPERFRAMES_VERSION}" --version >/dev/null

if [[ -d "$SKILL_DIR" ]]; then
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    python3 -c "import sys; sys.path.insert(0, '$SKILL_DIR/scripts'); from pathlib import Path; import runtime_env; print('montage venv:', runtime_env.ensure_shared_venv(Path('$SKILL_DIR/scripts/montage.py'), project_root=Path('$PROJECT_DIR'))); print('avatar venv:', runtime_env.ensure_shared_venv(Path('$SKILL_DIR/modules/digital-human/scripts/generate.py'), project_root=Path('$PROJECT_DIR')))"
fi

if [[ "$PREFETCH_WHISPER" == "1" && -d "$SKILL_DIR" ]]; then
  echo "==> [6/7] 预下载 faster-whisper medium/base 模型 (HF_ENDPOINT=${HF_ENDPOINT})..."
  sudo -u "$SERVICE_USER" -H env PATH="/usr/local/bin:/usr/bin:/bin" \
    HF_ENDPOINT="$HF_ENDPOINT" \
    MONTAGE_PROJECT_ROOT="$PROJECT_DIR" \
    python3 -c "import sys; sys.path.insert(0, '$SKILL_DIR/scripts'); from pathlib import Path; import runtime_env, subprocess; py = runtime_env.ensure_shared_venv(Path('$SKILL_DIR/scripts/montage.py'), project_root=Path('$PROJECT_DIR')); subprocess.run([str(py), '-c', 'from faster_whisper import WhisperModel; WhisperModel(\"base\", device=\"cpu\", compute_type=\"int8\"); WhisperModel(\"medium\", device=\"cpu\", compute_type=\"int8\")'], check=True)"
else
  echo "==> [6/7] 跳过 Whisper 预下载 (PREFETCH_WHISPER=${PREFETCH_WHISPER})。"
fi

echo "==> [7/7] 运行启动前自检..."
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

cat <<EOF

========================================================================
初始化完成！请按以下步骤配置 systemd 与 Nginx：

1) 创建 /etc/systemd/system/montage-workbench.service：
[Unit]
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
WantedBy=multi-user.target

2) 首次启动后查看 15 分钟有效的一次性超管初始化口令（或执行 --init-superadmin）：
   sudo journalctl -u montage-workbench -n 50 --no-pager

3) Nginx 需包含内部媒体零拷贝映射块：
   location /_internal_media/ {
       internal;
       alias ${PROJECT_DIR}/;
   }
========================================================================
EOF

#!/usr/bin/env bash
# WorkBuddy 一键部署：OpenSSH (仅 127.0.0.1:22) + wstunnel WebSocket 网关 (0.0.0.0:3000)
# 不需要 ttyd，不需要 Nginx。用法: bash deploy.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

PORT="${WB_PORT:-3000}"
PREFIX="${WB_PATH_PREFIX:-wbssh}"
WSTUNNEL_VERSION="${WSTUNNEL_VERSION:-11.1.0}"
SSHD="/usr/sbin/sshd"
BIN="$APP_DIR/.bin/wstunnel"
STATE_DIR="$APP_DIR/.state"
KEY_FILE="$STATE_DIR/id_ed25519"
PUB_FILE="$KEY_FILE.pub"
PID_FILE="$STATE_DIR/wstunnel.pid"
LOG_FILE="$STATE_DIR/wstunnel.log"
BUNDLE_FILE="$APP_DIR/workbuddy-ssh-client.tar.gz"
CLIENT_SRC="$APP_DIR/client/wbssh.py"

log()  { printf '[workbuddy-ssh] %s\n' "$*"; }
warn() { printf '[workbuddy-ssh] 警告: %s\n' "$*" >&2; }
die()  { printf '[workbuddy-ssh] 错误: %s\n' "$*" >&2; exit 1; }

stop_wstunnel() {
  if [[ ! -f "$PID_FILE" ]]; then return 0; fi
  local pid
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    for _ in {1..30}; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    kill -9 "$pid" 2>/dev/null || true
    log "已停止旧 wstunnel (PID $pid)"
  fi
  rm -f "$PID_FILE"
}

case "${1:-}" in
  "")
    ;;
  stop)
    stop_wstunnel
    exit 0
    ;;
  *)
    die "未知参数: $1（用法: bash deploy.sh [stop]）"
    ;;
esac

[[ "$(id -u)" -eq 0 ]] || die "需要 root 权限（WorkBuddy 云端默认 root）"
[[ -f "$CLIENT_SRC" ]] || die "缺少客户端脚本: $CLIENT_SRC"

# 1. OpenSSH server
if [[ ! -x "$SSHD" ]]; then
  command -v apt-get >/dev/null 2>&1 || die "系统没有 /usr/sbin/sshd，且没有 apt-get"
  log "首次安装 openssh-server（可能需要几分钟）..."
  export DEBIAN_FRONTEND=noninteractive
  if ! apt-get install -y --no-install-recommends openssh-server >/tmp/wbssh-apt.log 2>&1; then
    tail -20 /tmp/wbssh-apt.log >&2 || true
    die "openssh-server 安装失败"
  fi
  [[ -x "$SSHD" ]] || die "安装后仍未找到 /usr/sbin/sshd"
  log "openssh-server 安装完成"
fi

mkdir -p /run/sshd
chmod 0755 /run/sshd
ssh-keygen -A >/dev/null 2>&1 || true

cat >/etc/ssh/sshd_config.d/99-workbuddy-ssh.conf <<'EOF'
Port 22
ListenAddress 127.0.0.1
PermitRootLogin prohibit-password
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AllowUsers root
AllowTcpForwarding no
X11Forwarding no
AllowAgentForwarding no
EOF

"$SSHD" -t || die "sshd 配置校验失败"
if pgrep -x sshd >/dev/null 2>&1; then
  pkill -x sshd 2>/dev/null || true
  sleep 0.3
fi
"$SSHD"
log "sshd 已启动（仅 127.0.0.1:22，仅密钥登录）"

# 2. SSH key：用于客户端包；已有 authorized_keys 会被保留
mkdir -p "$STATE_DIR"
chmod 0700 "$STATE_DIR"
if [[ ! -f "$KEY_FILE" ]]; then
  ssh-keygen -t ed25519 -N '' -f "$KEY_FILE" -C 'workbuddy-ssh' >/dev/null
fi
chmod 0600 "$KEY_FILE"
chmod 0644 "$PUB_FILE"

mkdir -p /root/.ssh
chmod 0700 /root/.ssh
touch /root/.ssh/authorized_keys
chmod 0600 /root/.ssh/authorized_keys
if ! grep -qxF "$(cat "$PUB_FILE")" /root/.ssh/authorized_keys; then
  cat "$PUB_FILE" >> /root/.ssh/authorized_keys
fi
if [[ -n "${WB_SSH_PUBKEY:-}" ]]; then
  if ! grep -qxF "$WB_SSH_PUBKEY" /root/.ssh/authorized_keys; then
    printf '%s\n' "$WB_SSH_PUBKEY" >> /root/.ssh/authorized_keys
  fi
fi
log "SSH 公钥已加入 /root/.ssh/authorized_keys"

# 3. wstunnel binary
mkdir -p "$APP_DIR/.bin"
if [[ ! -x "$BIN" ]]; then
  command -v curl >/dev/null 2>&1 || die "需要 curl 下载 wstunnel"
  arch="$(uname -m)"
  case "$arch" in
    x86_64|amd64) warch="amd64" ;;
    aarch64|arm64) warch="arm64" ;;
    *) die "不支持的 CPU 架构: $arch" ;;
  esac
  url="https://github.com/erebe/wstunnel/releases/download/v${WSTUNNEL_VERSION}/wstunnel_${WSTUNNEL_VERSION}_linux_${warch}.tar.gz"
  log "下载 wstunnel v${WSTUNNEL_VERSION} (${warch})..."
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL --retry 2 --connect-timeout 20 "$url" -o "$tmp/wstunnel.tar.gz" || die "wstunnel 下载失败: $url"
  tar -xzf "$tmp/wstunnel.tar.gz" -C "$tmp" wstunnel || die "wstunnel 解压失败"
  install -m 0755 "$tmp/wstunnel" "$BIN"
  rm -rf "$tmp"
  trap - EXIT
fi
"$BIN" --version >/dev/null 2>&1 || die "wstunnel 二进制不可用: $BIN"
log "wstunnel 就绪: $("$BIN" --version 2>&1 | head -1)"

# 4. 释放端口：允许替换之前部署的 ttyd / nginx / wstunnel
stop_wstunnel
pids="$(ss -ltnp 2>/dev/null | awk -v port=":${PORT}" '$4 ~ port"$" {print}' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u || true)"
for pid in $pids; do
  comm="$(ps -p "$pid" -o comm= 2>/dev/null | tr -d '[:space:]' || true)"
  case "$comm" in
    ttyd|nginx|wstunnel) ;;
    *)
      die "端口 ${PORT} 被未知进程占用: ${comm:-?} (PID $pid)。请先停止它，或用 WB_PORT 换端口"
      ;;
  esac
done
for pid in $pids; do
  comm="$(ps -p "$pid" -o comm= 2>/dev/null | tr -d '[:space:]' || true)"
  warn "停止占用端口 ${PORT} 的旧 ${comm:-进程} (PID $pid)"
  kill "$pid" 2>/dev/null || true
done
for _ in {1..30}; do
  ss -ltn 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]" || break
  sleep 0.1
done
if ss -ltn 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]"; then
  for pid in $pids; do kill -9 "$pid" 2>/dev/null || true; done
  sleep 0.3
fi
ss -ltn 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]" && die "端口 ${PORT} 仍被占用"

# 5. 启动 wstunnel server：只允许转发到云端本机 22，路径前缀做额外约束
: >"$LOG_FILE"
setsid nohup "$BIN" server --restrict-to 127.0.0.1:22 -r "$PREFIX" "ws://0.0.0.0:${PORT}" >"$LOG_FILE" 2>&1 < /dev/null &
WPID=$!
echo "$WPID" > "$PID_FILE"
sleep 1
if ! kill -0 "$WPID" 2>/dev/null; then
  cat "$LOG_FILE" >&2 || true
  die "wstunnel 启动失败"
fi
if ! ss -ltn 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]"; then
  cat "$LOG_FILE" >&2 || true
  die "wstunnel 未监听端口 ${PORT}"
fi
cat >"$STATE_DIR/server.env" <<EOF
WB_PORT=${PORT}
WB_PATH_PREFIX=${PREFIX}
EOF
log "wstunnel 已启动: 0.0.0.0:${PORT}，路径前缀 ${PREFIX}，仅转发到 127.0.0.1:22"

# 6. 组装客户端包
stage="$(mktemp -d)"
mkdir -p "$stage/client"
cp "$CLIENT_SRC" "$stage/client/wbssh.py"
cp "$KEY_FILE" "$stage/client/id_ed25519"
chmod 0600 "$stage/client/id_ed25519"
chmod 0755 "$stage/client/wbssh.py"
cat > "$stage/README.txt" <<EOF
WorkBuddy SSH client bundle

1. 解压到本地任意目录
2. 运行（命令模式）:
   python client/wbssh.py --share-url "https://<你的WorkBuddy预览地址>/?sharecode=<sharecode>" -- "ls -la"
3. 运行交互终端（不带 -- 命令）:
   python client/wbssh.py --share-url "https://<你的WorkBuddy预览地址>/?sharecode=<sharecode>"

说明:
- 首次运行会自动下载对应系统的 wstunnel 到 ~/.wbssh 缓存目录（需要网络访问 GitHub）。
- 也可以手动指定已下载的 wstunnel 二进制: --wstunnel /path/to/wstunnel
- 默认使用本包内附带的 id_ed25519 私钥。请妥善保管，不要提交到公开仓库。
- 路径前缀默认: ${PREFIX}
EOF
tar -czf "$BUNDLE_FILE" -C "$stage" client README.txt
rm -rf "$stage"
chmod 0600 "$BUNDLE_FILE"
log "客户端包: $BUNDLE_FILE"
log "完成。把客户端包下载到本地，解压后运行: python client/wbssh.py --share-url '<WorkBuddy分享链接>' -- 'ls -la'"

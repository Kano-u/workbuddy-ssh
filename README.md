# workbuddy-ssh

WorkBuddy 云沙箱的**一键 SSH 远程访问**方案：OpenSSH（仅监听云内 `127.0.0.1:22`）+ [wstunnel](https://github.com/erebe/wstunnel)（云内监听平台唯一对外端口 `3000`）。

不需要 ttyd，也不需要 Nginx。本地一条命令即可取 Cookie、建立 wstunnel 隧道并执行 SSH 命令，适合本地 Agent 调用。

> 为什么需要 wstunnel：WorkBuddy 只暴露 3000 端口的 HTTP/WebSocket，不能直连 22；同时平台会剥离 `Authorization` 头，所以客户端先 GET 分享链接取 `__wb_rsc` Cookie，再作为 `Cookie` 头发给 WebSocket 网关。

## 云端一键部署

在 WorkBuddy 的终端里执行：

```bash
git clone https://github.com/Kano-u/workbuddy-ssh.git /workspace/workbuddy-ssh
cd /workspace/workbuddy-ssh
bash deploy.sh
```

脚本会：

1. 需要时安装 `openssh-server`（首次较慢）
2. 启动 `sshd`：仅 `127.0.0.1:22`，仅密钥登录，禁用密码
3. 生成 SSH 密钥并加入 `/root/.ssh/authorized_keys`（保留已有公钥）
4. 下载 `wstunnel v11.1.0` 到 `.bin/wstunnel`
5. 如 3000 端口被旧的 `ttyd` / `nginx` / `wstunnel` 占用，自动停止它们
6. 启动 wstunnel server：`0.0.0.0:3000`，只允许转发到 `127.0.0.1:22`，路径前缀 `wbssh`
7. 生成客户端包：`/workspace/workbuddy-ssh/workbuddy-ssh-client.tar.gz`

把 `workbuddy-ssh-client.tar.gz` 从 WorkBuddy 工作区下载到本地并解压。包内包含：

- `client/wbssh.py`：本地连接器
- `client/id_ed25519`：本次部署生成的私钥
- `README.txt`

可选环境变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `WB_PORT` | `3000` | wstunnel 监听端口（WorkBuddy 通常必须为 3000） |
| `WB_PATH_PREFIX` | `wbssh` | WebSocket 路径前缀 |
| `WSTUNNEL_VERSION` | `11.1.0` | wstunnel 版本 |
| `WB_SSH_PUBKEY` | 空 | 额外追加到 `authorized_keys` 的公钥 |

停止云端 wstunnel：

```bash
bash deploy.sh stop
```

## 本地连接

解压客户端包后：

```bash
# 命令模式：执行远程命令并返回输出/退出码
python client/wbssh.py \
  --share-url "https://<你的WorkBuddy预览地址>/?sharecode=<sharecode>" \
  -- "ls -la /workspace"

# 交互终端
python client/wbssh.py \
  --share-url "https://<你的WorkBuddy预览地址>/?sharecode=<sharecode>"
```

也可用环境变量：

```bash
export WB_SHARE_URL="https://<你的WorkBuddy预览地址>/?sharecode=<sharecode>"
python client/wbssh.py -- "hostname; id"
```

说明：

- 客户端自动从分享链接获取 `__wb_rsc` Cookie。
- 客户端默认自动使用包内 `client/id_ed25519`；在 Unix 上请先 `chmod 600 client/id_ed25519`。
- 直接运行 wstunnel 时，分享链接根路径可能返回 `400/404/502`；客户端仍会利用平台响应设置的 Cookie 继续连接。如未拿到 `__wb_rsc`，再核对分享链接/`sharecode`。
- 客户端自动选择本地空闲端口，启动 wstunnel 客户端并在结束后清理。
- 首次运行会自动下载对应系统的 wstunnel 到 `~/.wbssh` 缓存目录；如果网络无法访问 GitHub，可手动下载后用 `--wstunnel /path/to/wstunnel` 指定。
- 本地有代理时可用 `--proxy http://127.0.0.1:10808`。

### 本地 Agent 调用示例

```bash
python client/wbssh.py --share-url "$WB_SHARE_URL" -- "pwd && ls -la"
```

把该命令作为本地 Agent 的远程 shell 工具即可；命令的 stdout/stderr/退出码与本地命令一致。

## 安全说明

- sshd 绑定在 `127.0.0.1:22`，只能经 wstunnel 转发访问。
- SSH 禁用密码，只允许密钥登录。
- 平台侧仍需 WorkBuddy 分享链接的 `sharecode` Cookie；wstunnel 路径前缀 `wbssh` 是额外约束，不是唯一认证。
- `.state/`、客户端包、私钥都在 `.gitignore` 中，不会进入仓库；**不要把生成的私钥提交到公开仓库**。
- WorkBuddy 沙箱不是 24×7；沙箱重建/重启后，重新执行 `bash deploy.sh` 即可（`/workspace` 下的文件和 `.bin` 会保留，`/etc`、`/run` 下的配置会重建）。

## 手工排查

云端查看服务：

```bash
ss -ltnp | grep -E ':(3000|22) '
tail -n 20 /workspace/workbuddy-ssh/.state/wstunnel.log
```

客户端调试：

```bash
WBSSH_VERBOSE=1 python client/wbssh.py --debug --share-url "$WB_SHARE_URL" -- "echo ok"
```

## 相关项目

- [wstunnel](https://github.com/erebe/wstunnel)
- [workbuddy-ttyd](https://github.com/Kano-u/workbuddy-ttyd)（旧版 ttyd Web 终端方案，可被本仓库替换）

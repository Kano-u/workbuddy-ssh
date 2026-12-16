#!/usr/bin/env python3
"""WorkBuddy SSH client: fetch share cookie, start local wstunnel, run ssh.

Examples:
  python wbssh.py --share-url "https://xxx.app.workbuddy.host/?sharecode=CODE" -- "ls -la"
  python wbssh.py --share-url "https://xxx.app.workbuddy.host/?sharecode=CODE"
"""
from __future__ import annotations

import argparse
import http.cookiejar
import os
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.error
import urllib.request
from pathlib import Path

WSTUNNEL_VERSION = "11.1.0"


def eprint(*args) -> None:
    print(*args, file=sys.stderr)


def default_key_path() -> Path | None:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "id_ed25519",
        here.parent / ".state" / "id_ed25519",
        here.parent.parent / ".state" / "id_ed25519",
        Path.home() / ".ssh" / "wbssh_ed25519",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def fetch_cookie(share_url: str, proxy: str | None) -> tuple[str, str]:
    jar = http.cookiejar.CookieJar()
    handlers: list = [urllib.request.HTTPCookieProcessor(jar)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        share_url,
        headers={"User-Agent": "workbuddy-ssh-client/1.0"},
    )
    try:
        with opener.open(req, timeout=30) as resp:
            resp.read()
    except urllib.error.HTTPError:
        # 直接部署 wstunnel 时 3000 端口没有 HTTP 网站，根路径 GET 可能返回 4xx/5xx；
        # 平台响应仍会带上 __wb_rsc Cookie，只要拿到了就继续。
        pass
    cookies = [(c.name, c.value) for c in jar]
    if not any(n == "__wb_rsc" for n, _ in cookies):
        raise RuntimeError(
            "未从分享链接获取到 __wb_rsc Cookie，请核对 --share-url 是否为有效 WorkBuddy 分享链接"
        )
    cookie_header = "; ".join(f"{n}={v}" for n, v in cookies)
    split = urllib.parse.urlsplit(share_url)
    if not split.hostname:
        raise RuntimeError(f"无效的分享链接: {share_url}")
    scheme = "ws" if split.scheme == "http" else "wss"
    ws_url = f"{scheme}://{split.netloc}/"
    return cookie_header, ws_url


def ensure_wstunnel(explicit: str | None, proxy: str | None) -> str:
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise RuntimeError(f"wstunnel 不存在: {p}")
        return str(p)

    machine = platform.machine().lower()
    if sys.platform.startswith("win"):
        os_name = "windows"
        arch = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
        binary_name = "wstunnel.exe"
    elif sys.platform == "darwin":
        os_name = "darwin"
        arch = {"x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
        binary_name = "wstunnel"
    elif sys.platform.startswith("linux"):
        os_name = "linux"
        arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
        binary_name = "wstunnel"
    else:
        raise RuntimeError(f"不支持的系统: {sys.platform} {machine}")
    if not arch:
        raise RuntimeError(f"不支持的 CPU 架构: {machine}")

    cache = Path.home() / ".wbssh" / f"wstunnel-{WSTUNNEL_VERSION}" / binary_name
    if cache.is_file():
        return str(cache)

    asset = f"wstunnel_{WSTUNNEL_VERSION}_{os_name}_{arch}.tar.gz"
    url = f"https://github.com/erebe/wstunnel/releases/download/v{WSTUNNEL_VERSION}/{asset}"
    eprint(f"[wbssh] 下载 wstunnel: {url}")
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tgz = Path(td) / asset
        try:
            with opener.open(url, timeout=120) as resp, open(tgz, "wb") as f:
                shutil.copyfileobj(resp, f)
        except Exception as exc:
            raise RuntimeError(
                f"wstunnel 下载失败（可手动下载后用 --wstunnel 指定）: {exc}"
            ) from exc
        with tarfile.open(tgz, "r:gz") as tf:
            member = next(
                (m for m in tf.getmembers() if m.isfile() and Path(m.name).name in ("wstunnel", "wstunnel.exe")),
                None,
            )
            if member is None:
                raise RuntimeError("wstunnel 压缩包内未找到可执行文件")
            src = tf.extractfile(member)
            if src is None:
                raise RuntimeError("无法读取 wstunnel 二进制")
            tmp_out = cache.with_suffix(".tmp")
            with open(tmp_out, "wb") as f:
                shutil.copyfileobj(src, f)
            os.chmod(tmp_out, 0o755)
            os.replace(tmp_out, cache)
    return str(cache)


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_port(port: int, proc: subprocess.Popen, log_path: Path, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                "wstunnel 客户端提前退出: " + log_path.read_text(errors="replace")[-1500:]
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"等待本地端口 {port} 超时: " + log_path.read_text(errors="replace")[-1500:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="WorkBuddy SSH client: 通过 wstunnel + SSH 操作云端电脑"
    )
    parser.add_argument(
        "--share-url",
        default=os.environ.get("WB_SHARE_URL", ""),
        help="WorkBuddy 分享链接（默认读取环境变量 WB_SHARE_URL）",
    )
    parser.add_argument("--key", default="", help="SSH 私钥路径（默认查找脚本旁的 id_ed25519 或 .state/id_ed25519）")
    parser.add_argument("--prefix", default=os.environ.get("WB_PATH_PREFIX", "wbssh"), help="wstunnel 路径前缀（默认 wbssh）")
    parser.add_argument("--local-port", type=int, default=0, help="本地监听端口（默认自动选择空闲端口）")
    parser.add_argument("--wstunnel", default="", help="本地 wstunnel 可执行文件路径（默认自动下载/使用缓存）")
    parser.add_argument("--proxy", default="", help="可选的 HTTP 代理地址，例如 http://127.0.0.1:10808")
    parser.add_argument("--debug", action="store_true", help="输出 wstunnel debug 日志")
    parser.add_argument("--ssh-bin", default="", help="ssh 可执行文件路径（默认从 PATH 查找）")
    parser.add_argument("remote_cmd", nargs=argparse.REMAINDER, help="远程命令，写在 -- 之后；省略则打开交互终端")
    args = parser.parse_args(argv)

    cmd_args = list(args.remote_cmd)
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]

    share_url = args.share_url.strip()
    if not share_url:
        eprint("[wbssh] 缺少 --share-url（或设置 WB_SHARE_URL）")
        return 2

    key_arg = args.key
    if key_arg:
        key_path = Path(key_arg).expanduser()
        if not key_path.is_file():
            eprint(f"[wbssh] 私钥不存在: {key_path}")
            return 2
    else:
        found = default_key_path()
        if found is None:
            eprint("[wbssh] 找不到私钥，请用 --key 指定（或使用客户端包内附带的 id_ed25519）")
            return 2
        key_path = found

    ssh_bin = args.ssh_bin or shutil.which("ssh")
    if not ssh_bin:
        eprint("[wbssh] 找不到 ssh 客户端")
        return 2

    try:
        cookie, ws_url = fetch_cookie(share_url, args.proxy or None)
        wstunnel = ensure_wstunnel(args.wstunnel or None, args.proxy or None)
    except Exception as exc:
        eprint(f"[wbssh] 初始化失败: {exc}")
        return 1

    local_port = args.local_port or pick_free_port()
    log_file = tempfile.NamedTemporaryFile(prefix="wbssh-wstunnel-", suffix=".log", delete=False)
    log_path = Path(log_file.name)
    log_file.close()
    known_file = tempfile.NamedTemporaryFile(prefix="wbssh-known-", delete=False)
    known_path = Path(known_file.name)
    known_file.close()

    ws_cmd = [
        wstunnel,
        "client",
        "--log-lvl",
        "DEBUG" if args.debug else "INFO",
        "-L",
        f"tcp://127.0.0.1:{local_port}:127.0.0.1:22",
        "-P",
        args.prefix,
        "-H",
        f"Cookie: {cookie}",
    ]
    if args.proxy:
        p = args.proxy.removeprefix("http://").removeprefix("https://")
        ws_cmd += ["-p", p]
    ws_cmd.append(ws_url)

    proc: subprocess.Popen | None = None
    try:
        with open(log_path, "wb") as log_fh:
            proc = subprocess.Popen(ws_cmd, stdout=log_fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        wait_port(local_port, proc, log_path)

        ssh_cmd = [
            ssh_bin,
            "-i",
            str(key_path),
            "-p",
            str(local_port),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            f"UserKnownHostsFile={known_path}",
            "-o",
            "LogLevel=ERROR",
            "-o",
            "ConnectTimeout=15",
        ]
        if cmd_args:
            ssh_cmd += ["-o", "BatchMode=yes"]
            ssh_cmd += ["root@127.0.0.1", " ".join(cmd_args)]
        else:
            ssh_cmd += ["root@127.0.0.1"]

        result = subprocess.run(ssh_cmd)
        if result.returncode != 0 and os.environ.get("WBSSH_VERBOSE"):
            tail = log_path.read_text(errors="replace").splitlines()[-12:]
            eprint("[wbssh] wstunnel 日志:\n" + "\n".join(tail))
        return result.returncode
    except Exception as exc:
        eprint(f"[wbssh] 连接失败: {exc}")
        try:
            tail = log_path.read_text(errors="replace").splitlines()[-12:]
            if tail:
                eprint("[wbssh] wstunnel 日志:\n" + "\n".join(tail))
        except OSError:
            pass
        return 1
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        try:
            log_path.unlink()
            known_path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())

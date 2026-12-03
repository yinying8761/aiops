# -*- coding: utf-8 -*-
"""启动 / 停止前端 Vite 开发服务器。

以独立分离进程启动（DETACHED），避免随 Agent 的工具调用结束而被回收。
用法：
    python scripts/web.py start
    python scripts/web.py stop
    python scripts/web.py status
"""
import locale
import os
import shutil
import socket
import subprocess
import sys
import time

# 控制台输出编码要与 cmd 窗口的代码页一致（中文 Windows 默认 GBK/936），
# 否则 bat 双击运行时中文会显示成乱码。
try:
    _enc = locale.getpreferredencoding(False)
    sys.stdout.reconfigure(encoding=_enc, errors="replace")
    sys.stderr.reconfigure(encoding=_enc, errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, "aiops-web")
LOGS = os.path.join(ROOT, "logs")
PID_FILE = os.path.join(LOGS, "web.pid")

def _find_node():
    """定位 node 可执行文件。

    优先用 PATH 上的 node；找不到时再探测常见的 DSH 运行时目录。
    不写死绝对路径，避免把本机用户名带进仓库。
    """
    exe = shutil.which("node")
    if exe:
        return exe
    candidates = []
    home = os.path.expanduser("~")
    candidates.append(os.path.join(
        home, ".dsh", "dsh-runtimes", "dsh-primary-runtime",
        "dependencies", "node", "bin", "node.exe"))
    for c in candidates:
        if os.path.exists(c):
            return c
    return "node"


def _find_pnpm():
    """定位 pnpm 入口（.mjs）；找不到时回退到 PATH 上的 pnpm。"""
    home = os.path.expanduser("~")
    mjs = os.path.join(
        home, ".dsh", "dsh-runtimes", "dsh-primary-runtime",
        "dependencies", "pnpm", "bin", "pnpm.mjs")
    if os.path.exists(mjs):
        return mjs
    return shutil.which("pnpm") or "pnpm"


NODE = _find_node()
PNPM = _find_pnpm()

DEFAULT_PORT = 5173
# 备选端口：5173 落在 Windows 保留区间时依次尝试
PORT_CANDIDATES = [5173, 1573, 25173, 35173, 6173]

# 运行时实际使用的端口，由 pick_port() 填充
PORT = DEFAULT_PORT


def _excluded_ranges():
    """读取 Windows 保留的 TCP 端口区间。

    Hyper-V/WSL 每次开机都会重新保留一批端口段，落进去的端口无法绑定，
    Vite 会报 `listen EACCES: permission denied`。
    """
    try:
        out = subprocess.run(["netsh", "interface", "ipv4", "show",
                              "excludedportrange", "protocol=tcp"],
                             capture_output=True, text=True,
                             encoding="utf-8", errors="ignore", timeout=10).stdout
    except Exception:
        return []
    ranges = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            ranges.append((int(parts[0]), int(parts[1])))
    return ranges


def _bindable(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port():
    """选第一个既未被系统保留、也未被占用的端口。"""
    ranges = _excluded_ranges()
    skipped = []
    for p in PORT_CANDIDATES:
        if any(lo <= p <= hi for lo, hi in ranges):
            skipped.append(f"{p}(系统保留)")
            continue
        if not _bindable(p):
            skipped.append(f"{p}(已占用)")
            continue
        return p, skipped
    raise RuntimeError(f"前端无可用端口，候选均不可用：{', '.join(skipped)}")


def port_open(port=None):
    port = port or PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start():
    global PORT

    os.makedirs(LOGS, exist_ok=True)

    # 先看默认端口上是否已有我们的 Vite 在跑
    for p in PORT_CANDIDATES:
        if port_open(p):
            PORT = p
            print(f"[已运行] Vite 已在 :{PORT}")
            print(f"[地址] http://127.0.0.1:{PORT}")
            return 0

    try:
        PORT, skipped = pick_port()
    except RuntimeError as e:
        print(f"[错误] {e}")
        return 1
    if skipped:
        print(f"[提示] 前端端口跳过了 {', '.join(skipped)}")
    if PORT != DEFAULT_PORT:
        print(f"[注意] 本次前端使用 {PORT} 端口（默认 {DEFAULT_PORT} 被系统保留）")

    log_path = os.path.join(LOGS, "web.log")
    out = open(log_path, "w", encoding="utf-8")
    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：脱离父进程
    flags = 0x00000008 | 0x00000200
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(NODE) + os.pathsep + env.get("PATH", "")
    # 传给 vite.config.js，由其读取 VITE_PORT 决定监听端口
    env["VITE_PORT"] = str(PORT)

    proc = subprocess.Popen(
        [NODE, PNPM, "run", "dev"],
        cwd=WEB_DIR,
        stdout=out,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=flags,
        close_fds=True,
    )
    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    print(f"[启动] Vite PID={proc.pid}，等待就绪 ...")

    for _ in range(40):
        time.sleep(1)
        if port_open():
            print(f"[就绪] http://127.0.0.1:{PORT}")
            return 0
    print("[超时] Vite 未在 40 秒内就绪，请查看 logs/web.log")
    return 1


def stop():
    if os.path.exists(PID_FILE):
        with open(PID_FILE, encoding="utf-8") as f:
            pid = f.read().strip()
        if pid:
            subprocess.run(["taskkill", "/F", "/T", "/PID", pid],
                           capture_output=True, check=False)
            print(f"[停止] 已结束 Vite (PID {pid})")
        os.remove(PID_FILE)
    # 兜底：清理所有候选端口上的监听进程
    # （本次可能因端口保留而用了非默认端口，故逐个检查）
    out = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"],
        capture_output=True, text=True).stdout
    for port in PORT_CANDIDATES:
        if not port_open(port):
            continue
        for line in out.splitlines():
            if f":{port}" in line and "LISTENING" in line:
                pid = line.split()[-1]
                subprocess.run(["taskkill", "/F", "/PID", pid],
                               capture_output=True, check=False)
                print(f"[停止] 清理端口 {port} 占用进程 {pid}")
                break
    return 0


def status():
    # 报告哪个候选端口在服务，而不是只看默认端口
    port = next((p for p in PORT_CANDIDATES if port_open(p)), None)
    if port:
        print(f"Vite :{port} -> OK")
        print(f"[地址] http://127.0.0.1:{port}")
    else:
        print(f"Vite :{DEFAULT_PORT} -> DOWN")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    sys.exit({"start": start, "stop": stop, "status": status}.get(cmd, status)())

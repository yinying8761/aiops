# -*- coding: utf-8 -*-
"""中间件管理：用 Docker 启停 Nacos 与 RabbitMQ。

与 manage.py 分开的原因：中间件只在需要演示「服务注册发现 / MQ 削峰」
时才用到，普通启动不依赖 Docker，避免没装 Docker 的同学被卡住。

<h3>为什么主机端口要动态选</h3>
Windows 的 Hyper-V / WSL 每次开机都会重新保留一批 TCP 端口段
（`netsh interface ipv4 show excludedportrange protocol=tcp`）。
保留到 5672 时 RabbitMQ 起不来，报：

    ports are not available: bind: An attempt was made to access
    a socket in a way forbidden by its access permissions

保留区间每次开机都不同，把端口写死迟早会再撞上。因此本脚本：
1. 创建容器前探测候选端口，跳过被保留 / 被占用的；
2. 若已存在容器因端口失效，则删除并按新端口重建；
3. 把最终使用的 AMQP 端口写回 .env 的 RABBITMQ_PORT，
   使各 Java 服务自动连上正确端口。
"""
import os
import re
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT, ".env")

NACOS = "aiops-nacos"
RABBIT = "aiops-rabbitmq"

# 候选主机端口：按优先级尝试，取第一个「未被系统保留且可绑定」的
NACOS_PORT_CANDIDATES = [18848, 18849, 28848, 38848]
RABBIT_AMQP_CANDIDATES = [5672, 15673, 25672, 35672, 45672]
RABBIT_UI_CANDIDATES = [15672, 15674, 25673, 35673]

# 容器内端口固定，只有主机侧可变
NACOS_CONTAINER_PORTS = [(8848, "Nacos 控制台"), (9848, "gRPC"), (9849, "gRPC 辅助")]
RABBIT_CONTAINER_PORTS = [(5672, "AMQP"), (15672, "管理台")]

# 运行时实际选定的主机端口，create() 时填充
PORTS = {}


def _excluded_ranges():
    """读取 Windows 保留的 TCP 端口区间。"""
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


def _reserved(port, ranges=None):
    ranges = ranges if ranges is not None else _excluded_ranges()
    return any(lo <= port <= hi for lo, hi in ranges)


def _bindable(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(candidates, label):
    """返回第一个未被系统保留且可绑定的端口。"""
    ranges = _excluded_ranges()
    skipped = []
    for p in candidates:
        if _reserved(p, ranges):
            skipped.append(f"{p}(系统保留)")
            continue
        if not _bindable(p):
            skipped.append(f"{p}(已占用)")
            continue
        if skipped:
            print(f"[提示] {label} 跳过了 {', '.join(skipped)}")
        return p
    raise RuntimeError(f"{label} 无可用端口，候选全部不可用：{', '.join(skipped)}")


def build_create_args():
    """按当前可用端口生成 docker run 参数，并记录 PORTS。"""
    nacos_port = pick_port(NACOS_PORT_CANDIDATES, "Nacos 主机端口")
    amqp_port = pick_port(RABBIT_AMQP_CANDIDATES, "RabbitMQ AMQP 端口")
    ui_port = pick_port(RABBIT_UI_CANDIDATES, "RabbitMQ 管理台端口")

    PORTS[NACOS] = [(str(nacos_port + off), label) for off, (_, label) in
                    zip([0, 1000, 1001], NACOS_CONTAINER_PORTS)]
    PORTS[RABBIT] = [(str(amqp_port), "AMQP"), (str(ui_port), "管理台")]

    nacos_args = [
        "docker", "run", "-d", "--name", NACOS, "--restart", "unless-stopped",
        # Nacos 客户端 gRPC 端口固定为「主端口 + 1000」，必须一并映射，
        # 否则客户端报 Client not connected, current status:STARTING
        "-p", f"{nacos_port}:8848",
        "-p", f"{nacos_port + 1000}:9848",
        "-p", f"{nacos_port + 1001}:9849",
        "-e", "MODE=standalone",
        "nacos/nacos-server:v2.4.3",
    ]
    rabbit_args = [
        "docker", "run", "-d", "--name", RABBIT, "--restart", "unless-stopped",
        "-p", f"{amqp_port}:5672", "-p", f"{ui_port}:15672",
        "-e", "RABBITMQ_DEFAULT_USER=aiops",
        "-e", "RABBITMQ_DEFAULT_PASS=aiops123",
        "rabbitmq:3.13-management",
    ]
    return {NACOS: nacos_args, RABBIT: rabbit_args}, nacos_port, amqp_port


def sync_env(nacos_port, amqp_port):
    """把实际端口写回 .env，让 Java 服务连到正确地址。"""
    if not os.path.exists(ENV_FILE):
        return
    with open(ENV_FILE, encoding="utf-8") as f:
        text = f.read()
    orig = text
    text = re.sub(r"(?m)^NACOS_ADDR\s*=.*$",
                  f"NACOS_ADDR=127.0.0.1:{nacos_port}", text)
    text = re.sub(r"(?m)^RABBITMQ_PORT\s*=.*$",
                  f"RABBITMQ_PORT={amqp_port}", text)
    if text != orig:
        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[已同步] .env: NACOS_ADDR=127.0.0.1:{nacos_port}  "
              f"RABBITMQ_PORT={amqp_port}")


def run(args, check=False):
    return subprocess.run(args, capture_output=True, text=True,
                          encoding="utf-8", errors="ignore").stdout.strip()


def docker_ready():
    out = run(["docker", "version", "--format", "{{.Server.Version}}"])
    if not out or "error" in out.lower():
        print("[错误] Docker 未运行。请先启动 Docker Desktop。")
        return False
    print(f"[自检] Docker Engine {out}")
    return True


def container_state(name):
    out = run(["docker", "inspect", "-f", "{{.State.Running}}", name])
    if out == "true":
        return "running"
    if out == "false":
        return "stopped"
    return "missing"


def start():
    if not docker_ready():
        return 1

    for name in (NACOS, RABBIT):
        state = container_state(name)
        if state == "running":
            print(f"[已运行] {name}")
            continue
        if state == "stopped":
            # 已存在的容器可能因端口被系统保留而无法启动，先尝试 start，
            # 失败则删除并按当前可用端口重建。
            result = subprocess.run(["docker", "start", name],
                                    capture_output=True, text=True,
                                    encoding="utf-8", errors="ignore")
            if result.returncode == 0:
                print(f"[启动] {name}")
                continue
            print(f"[重建] {name}：原端口已失效（{result.stderr.strip()[:80]}）")
            run(["docker", "rm", "-f", name])

        # 只有需要新建容器时才选端口，避免与已存在容器的端口不一致
        create_args, _, _ = build_create_args()
        print(f"[创建] {name}（首次需拉取镜像，可能较慢）")
        result = subprocess.run(create_args[name], capture_output=True, text=True,
                                encoding="utf-8", errors="ignore")
        if result.returncode != 0:
            print(f"[失败] {name}: {result.stderr.strip()[:200]}")
            return 1

    # 端口以「容器实际映射」为准同步到 .env：
    # 复用已存在容器时，它用的不一定是本次新选的端口。
    nacos_port = next((int(p) for p, l in _container_ports(NACOS)
                       if l == "Nacos 控制台"), None)
    amqp_port = next((int(p) for p, l in _container_ports(RABBIT)
                      if l == "AMQP"), None)
    if nacos_port and amqp_port:
        sync_env(nacos_port, amqp_port)
    else:
        print("[警告] 未能读取容器端口映射，.env 未同步，请检查容器日志")

    sync_env(nacos_port, amqp_port)

    print()
    print("等待中间件就绪 ...")
    time.sleep(15)
    check()

    print()
    print("=" * 52)
    print(" 中间件已启动，请确认 .env 中：")
    print("   NACOS_ENABLED=true")
    print("   MQ_ENABLED=true")
    print(" 然后重新执行 启动.bat")
    print("=" * 52)
    return 0


def stop():
    for name in (NACOS, RABBIT):
        if container_state(name) == "running":
            run(["docker", "stop", name])
            print(f"[停止] {name}")
    print("中间件已停止（容器保留，可随时 start 恢复）")
    return 0


def _container_ports(name):
    """从运行中的容器读取实际主机端口映射，返回 [(host_port, label)]。

    PORTS 只在本次进程创建容器时填充；单独执行 status 时容器已存在，
    因此以 docker port 的实际结果为准，避免显示过期端口。
    """
    out = run(["docker", "port", name])
    if not out:
        return []
    mapping = {}
    for line in out.splitlines():
        # 形如 "5672/tcp -> 0.0.0.0:15673"
        m = re.match(r"(\d+)/tcp\s*->\s*[^:]+:(\d+)", line.strip())
        if m:
            mapping[int(m.group(1))] = int(m.group(2))
    labels = {}
    if name == NACOS:
        for cp, label in NACOS_CONTAINER_PORTS:
            labels[cp] = label
    else:
        for cp, label in RABBIT_CONTAINER_PORTS:
            labels[cp] = label
    return [(str(mapping[cp]), labels.get(cp, str(cp)))
            for cp in mapping if cp in labels]


def check():
    """检查端口与控制台可用性。"""
    print()
    print("=" * 52)
    print(" 中间件状态")
    print("=" * 52)
    all_ports = []
    for name in (NACOS, RABBIT):
        state = container_state(name)
        mark = "OK  " if state == "running" else "DOWN"
        print(f"  {mark} {name:<16} {state}")
        ports = _container_ports(name) or PORTS.get(name, [])
        for port, label in ports:
            with socket.socket() as s:
                s.settimeout(1.0)
                ok = s.connect_ex(("127.0.0.1", int(port))) == 0
            print(f"       :{port:<6} {label:<12} {'可访问' if ok else '不可访问'}")
            all_ports.append((port, label))

    # 端口落在系统保留区间时给出明确提示，而不是让用户对着启动失败猜
    ranges = _excluded_ranges()
    blocked = [(label, port) for port, label in all_ports
               if _reserved(int(port), ranges)]
    if blocked:
        print()
        for label, port in blocked:
            print(f"  [警告] 端口 {port}（{label}）落在 Windows 保留区间内，无法绑定")
        print("         重新执行 start 会自动改用其它端口：")
        print("           python scripts/middleware.py start")

    nacos_port = next((p for p, l in all_ports if l == "Nacos 控制台"), "18848")
    ui_port = next((p for p, l in all_ports if l == "管理台"), "15672")
    print()
    print(f"  Nacos      : http://127.0.0.1:{nacos_port}/nacos")
    print(f"  RabbitMQ   : http://127.0.0.1:{ui_port}  (aiops / aiops123)")
    return 0


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "start":
        return start()
    if action == "stop":
        return stop()
    if action == "status":
        if not docker_ready():
            return 1
        return check()
    print("用法: python scripts/middleware.py [start|stop|status]")
    return 1


if __name__ == "__main__":
    sys.exit(main())

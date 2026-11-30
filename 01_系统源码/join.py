#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinkTalk 加入助手
=================
在另一台电脑上双击“加入聊天室.bat”时：

1. 先向局域网广播 UDP 暗号（默认 47820 端口），服务端会回复自己的 IP 与端口；
2. 若 UDP 被防火墙拦截，则扫描本机所在 /24 网段的常见端口；
3. 找到后自动打开浏览器，直接进入聊天室，不需要手工输入 IP。

只使用 Python 标准库；支持 --print-only、--url、--timeout。
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(APP_DIR, "data")
DISCOVERY_PORT = 47820
DISCOVERY_MAGIC = b"LINKTALK_DISCOVER_V1"
COMMON_PORTS = [8080, 8000, 8888, 9000, 9090, 18080]


def local_ipv4() -> list[str]:
    ips = set()
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        ips.add(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


def broadcast_targets() -> list[str]:
    targets = {"255.255.255.255", "127.0.0.1"}
    for ip in local_ipv4():
        parts = ip.split(".")
        if len(parts) == 4:
            targets.add(".".join(parts[:3] + ["255"]))
    return sorted(targets)


def udp_discover(timeout: float = 1.8) -> list[dict]:
    """广播暗号，收集所有回应。"""
    found: dict[tuple[str, int], dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.35)
    try:
        for _ in range(2):
            for target in broadcast_targets():
                try:
                    sock.sendto(DISCOVERY_MAGIC, (target, DISCOVERY_PORT))
                except OSError:
                    pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if info.get("app") != "LinkTalk":
                continue
            ip = info.get("lan_ip") or addr[0]
            port = int(info.get("port") or 8080)
            info["lan_ip"] = ip
            info["port"] = port
            info["access_url"] = info.get("access_url") or f"http://{ip}:{port}/"
            info["discovered_by"] = "UDP 广播"
            found[(ip, port)] = info
    finally:
        sock.close()
    return list(found.values())


def http_health(ip: str, port: int, timeout: float) -> dict | None:
    """访问 /api/health，确认对方确实是 LinkTalk 而不是碰巧占端口的程序。"""
    conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request("GET", "/api/health", headers={"User-Agent": "LinkTalk-Join/2.1"})
        res = conn.getresponse()
        body = res.read(4096)
        if res.status != 200:
            return None
        info = json.loads(body.decode("utf-8"))
        if info.get("app") != "LinkTalk":
            return None
        info["lan_ip"] = ip
        info["port"] = port
        info["access_url"] = f"http://{ip}:{port}/"
        info["discovered_by"] = "端口扫描"
        return info
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def scan_subnet(timeout: float = 0.22) -> list[dict]:
    """UDP 被拦截时的兜底：扫描本机 /24 网段的常见端口。"""
    hosts = {"127.0.0.1"}
    for ip in local_ipv4():
        parts = ip.split(".")
        if len(parts) == 4:
            base = ".".join(parts[:3])
            hosts.update(f"{base}.{i}" for i in range(1, 255))
    tasks = [(ip, port) for ip in sorted(hosts) for port in COMMON_PORTS]
    found = []
    print(f"[扫描] UDP 未发现服务，正在扫描 {len(hosts)} 个地址 × {len(COMMON_PORTS)} 个端口…")
    with ThreadPoolExecutor(max_workers=96) as pool:
        futures = [pool.submit(http_health, ip, port, timeout) for ip, port in tasks]
        for future in as_completed(futures):
            info = future.result()
            if info:
                found.append(info)
    return found


def same_machine_hint() -> list[dict]:
    """同机兜底：读取服务端启动时写下的 server_info.json。"""
    path = os.path.join(DATA_DIR, "server_info.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return []
    ip = info.get("lan_ip") or "127.0.0.1"
    port = int(info.get("port") or 8080)
    health = http_health(ip, port, 0.8) or http_health("127.0.0.1", port, 0.8)
    if health:
        health["discovered_by"] = "本机记录"
        return [health]
    return []


def choose(found: list[dict]) -> dict:
    """优先别人的服务端，其次同网段、UDP 发现的服务；避免把本机当成服务端。"""
    local_ips = set(local_ipv4())
    local_prefixes = {".".join(ip.split(".")[:3]) for ip in local_ips}
    found = sorted(
        found,
        key=lambda x: (
            0 if str(x.get("lan_ip", "")) not in local_ips else 1,
            0 if ".".join(str(x.get("lan_ip", "")).split(".")[:3]) in local_prefixes else 1,
            0 if x.get("discovered_by") == "UDP 广播" else 1,
            str(x.get("lan_ip")),
        ),
    )
    return found[0]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="LinkTalk 局域网自动加入助手")
    parser.add_argument("--url", help="直接使用这个地址，跳过发现")
    parser.add_argument("--print-only", action="store_true", help="只打印地址，不打开浏览器")
    parser.add_argument("--timeout", type=float, default=1.8, help="UDP 等待秒数")
    args = parser.parse_args(argv)

    if args.url:
        target = args.url
        print(f"[加入] 使用指定地址：{target}")
        if not args.print_only:
            webbrowser.open(target)
        else:
            print(target)
        return 0

    print("=" * 62)
    print("  LinkTalk 局域网聊天室 · 自动加入")
    print("=" * 62)
    print(f"  本机地址：{', '.join(local_ipv4()) or '未检测到局域网 IP'}")
    print(f"  正在广播寻找服务端（UDP {DISCOVERY_PORT}）…")

    found = udp_discover(args.timeout)
    # 即使 UDP 找到了本机服务端，也把上次服务端留下的 server_info.json 一起纳入候选，
    # 这样从别人电脑复制过来的包仍能找到原来的主机。
    found.extend(same_machine_hint())
    if not found:
        found = scan_subnet()

    if not found:
        print()
        print("[未找到] 没有发现正在运行的 LinkTalk 服务端。请检查：")
        print("  1. 服务端窗口是否还开着（标题栏应有“服务端”）；")
        print("  2. 两台电脑是否连接同一个 Wi-Fi / 交换机；")
        print("  3. Windows 防火墙是否允许 Python 访问专用网络；")
        print("  4. 也可以直接运行：python join.py --url http://服务端IP:8080/")
        return 1

    # 去重
    uniq = {}
    for item in found:
        uniq[(item["lan_ip"], item["port"])] = item
    found = list(uniq.values())
    best = choose(found)

    print()
    print(f"[找到] {len(found)} 个服务端：")
    for item in found:
        mark = "→" if item is best else " "
        print(f"  {mark} {item['access_url']}   ({item.get('discovered_by', '')} · {item.get('hostname', '')})")
    print()
    print(f"[加入] {best['access_url']}")
    if best["lan_ip"] in set(local_ipv4()):
        print("[注意] 这是这台电脑自己启动的服务端，不是别人的聊天室。")
        print("       如果要加入别人的聊天室，请先关闭本机的服务端窗口，")
        print("       再手动输入对方的地址（服务端窗口里显示的局域网地址）。")

    if args.print_only:
        print(best["access_url"])
        return 0
    try:
        webbrowser.open(best["access_url"])
        print("[提示] 已调用浏览器；若没有自动打开，请手动复制上面的地址。")
    except Exception as exc:
        print(f"[提示] 自动打开浏览器失败：{exc}")
        print("       请手动复制上面的地址到浏览器。")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())

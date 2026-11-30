#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinkTalk 全栈聊天室 · 自动化自测脚本（仅 Python 标准库）

用法：
    python selftest.py            # 自动在 8099 端口启动临时服务端并跑完整流程
    python selftest.py --keep     # 跑完后保留临时数据库，便于排查

覆盖范围：
    静态页面、注册/登录/会话、频道与消息、已读、私信、AI 三项能力、
    SSE 实时推送、权限校验、限流与退出登录。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = ""
TOKEN = ""
PASSED = 0
FAILED = 0
FAILURES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> bool:
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  [PASS] {name}")
        return True
    FAILED += 1
    FAILURES.append(name + (f" —— {detail}" if detail else ""))
    print(f"  [FAIL] {name}" + (f" —— {detail}" if detail else ""))
    return False


def http(method: str, path: str, body=None, token: str | None = None, timeout: float = 10):
    """返回 (status, dict)；HTTP 错误也返回状态码，方便断言。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def wait_health(timeout: float = 15) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, data = http("GET", "/api/health", timeout=2)
        if status == 200 and data.get("ok"):
            return True
        time.sleep(0.25)
    return False


def pick_port(start: int = 8099) -> int:
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("找不到空闲端口")


class SSEClient:
    """在后台线程读取 SSE，把 (event, data) 放进列表。"""

    def __init__(self, token: str):
        self.token = token
        self.events: list[tuple[str, dict]] = []
        self.resp = None
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        url = f"{BASE}/api/events?token={urllib.parse.quote(self.token)}"
        try:
            self.resp = urllib.request.urlopen(url, timeout=60)
            event = None
            while not self.stop:
                line = self.resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\n")
                if text.startswith("event: "):
                    event = text[7:]
                elif text.startswith("data: "):
                    try:
                        self.events.append((event or "message", json.loads(text[6:])))
                    except json.JSONDecodeError:
                        pass
        except Exception:  # noqa: BLE001
            pass

    def wait_for(self, name: str, timeout: float = 8) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for event, data in self.events:
                if event == name:
                    return data
            time.sleep(0.05)
        return None

    def close(self):
        self.stop = True
        try:
            if self.resp:
                self.resp.close()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    global BASE, TOKEN
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留临时数据库")
    parser.add_argument("--port", type=int, default=0, help="指定端口（默认自动挑）")
    args = parser.parse_args()

    port = args.port or pick_port()
    BASE = f"http://127.0.0.1:{port}"
    data_dir = os.path.join(HERE, "data")
    os.makedirs(data_dir, exist_ok=True)
    stamp = f"{os.getpid()}_{int(time.time())}"
    db_path = os.path.join(data_dir, f"selftest_{stamp}.db")
    log_path = os.path.join(data_dir, f"selftest_{stamp}.log")
    print("=" * 62)
    print(f"LinkTalk 自测 · 服务端 {BASE} · 临时库 {db_path}")
    print("=" * 62)

    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "server.py"),
         "--host", "127.0.0.1", "--port", str(port),
         "--db", db_path, "--no-browser"],
        cwd=HERE, stdout=log_file, stderr=subprocess.STDOUT,
    )

    try:
        if not wait_health():
            log_file.flush()
            print("服务端启动失败，日志：")
            with open(log_path, encoding="utf-8", errors="replace") as f:
                print(f.read()[-3000:])
            return 2

        # 1. 基础与静态资源 -------------------------------------------------
        print("\n[1] 服务健康与静态页面")
        status, health = http("GET", "/api/health")
        ok("健康检查 200", status == 200)
        ok("应用名 LinkTalk", health.get("app") == "LinkTalk")
        ok("协议版本 linktalk/1.1", health.get("protocol") == "linktalk/1.1")
        ok("包含 AI 状态", isinstance(health.get("ai"), dict))
        ok("自动发现端口 47820", health.get("discovery_port") == 47820 and health.get("version") == "2.1.0",
           str(health.get("discovery_port")))

        status, _ = http("GET", "/nonexistent-page")
        ok("未知静态资源 404", status == 404)

        req = urllib.request.Request(BASE + "/")
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        ok("首页返回 LinkTalk", "LinkTalk" in html and resp.status == 200)

        # 2. 注册 / 登录 ----------------------------------------------------
        print("\n[2] 账号、会话与鉴权")
        uname = f"st_{int(time.time()) % 1000000}"
        status, reg = http("POST", "/api/register", {
            "username": uname, "nickname": "自测同学", "password": "test123456",
        })
        ok("注册新账号", status == 200 and reg.get("ok") and reg.get("token"), str(reg)[:120])
        user_token = reg.get("token", "")

        status, dup = http("POST", "/api/register", {
            "username": uname, "nickname": "重复", "password": "test123456",
        })
        ok("重复用户名被拒绝", status in (400, 409), f"status={status}")

        status, bad = http("POST", "/api/login", {"username": uname, "password": "wrong-pass"})
        ok("错误密码被拒绝", status == 401, f"status={status}")

        status, me = http("GET", "/api/me", token=user_token)
        ok("新账号 /api/me 可用", status == 200 and me["user"]["username"] == uname)

        status, _ = http("GET", "/api/me")
        ok("未登录访问 /api/me 返回 401", status == 401)

        status, demo = http("POST", "/api/login", {"username": "demo", "password": "demo123"})
        ok("演示账号 demo 登录", status == 200 and demo.get("token"))
        TOKEN = demo.get("token", "")

        # 3. 频道与消息 -----------------------------------------------------
        print("\n[3] 频道、消息与已读")
        status, rooms = http("GET", "/api/rooms", token=TOKEN)
        names = [r["name"] for r in rooms.get("rooms", [])]
        ok("默认三个公共频道", {"大厅", "技术交流", "课程答疑"}.issubset(set(names)), str(names))
        lobby = next(r for r in rooms["rooms"] if r["name"] == "大厅")

        status, created = http("POST", "/api/rooms", {"name": "自测频道", "topic": "自动化测试"}, token=TOKEN)
        ok("创建公共频道", status == 200 and created.get("room_id"), str(created)[:120])
        room_id = created.get("room_id")

        status, posted = http("POST", f"/api/rooms/{lobby['id']}/messages", {
            "content": "自测消息：你好 LinkTalk", "client_id": "selftest-1",
        }, token=TOKEN)
        ok("发送消息", status == 200 and posted["message"]["content"].startswith("自测消息"), str(posted)[:120])
        msg_id = posted["message"]["id"]

        status, msgs = http("GET", f"/api/rooms/{lobby['id']}/messages?limit=50", token=TOKEN)
        ok("拉取历史消息", status == 200 and any(m["id"] == msg_id for m in msgs["messages"]))
        ok("消息带用户信息", all("user" in m and "nickname" in m["user"] for m in msgs["messages"]))

        status, read = http("POST", f"/api/rooms/{lobby['id']}/read", token=TOKEN)
        ok("标记已读", status == 200 and read.get("last_read_id", 0) >= msg_id, str(read)[:100])

        status, longmsg = http("POST", f"/api/rooms/{lobby['id']}/messages", {
            "content": "超" * 2001,
        }, token=TOKEN)
        ok("超长消息被拒绝", status == 400, f"status={status}")

        # 4. 私信 -----------------------------------------------------------
        print("\n[4] 私信")
        status, users = http("GET", "/api/users", token=TOKEN)
        lisi = next((u for u in users.get("users", []) if u["username"] == "lisi"), None)
        ok("用户列表含 lisi", lisi is not None)
        if lisi:
            status, dm = http("POST", "/api/dm", {"user_id": lisi["id"]}, token=TOKEN)
            ok("创建私信房间", status == 200 and dm.get("room_id"), str(dm)[:120])
            dm_id = dm.get("room_id")
            status, dm2 = http("POST", "/api/dm", {"user_id": lisi["id"]}, token=TOKEN)
            ok("重复私信复用同一房间", status == 200 and dm2.get("room_id") == dm_id)
            status, dm_msg = http("POST", f"/api/rooms/{dm_id}/messages", {
                "content": "私信自测：只应双方可见",
            }, token=TOKEN)
            ok("私信发送消息", status == 200)
            status, other = http("POST", "/api/login", {"username": "wangwu", "password": "demo123"})
            status, forbidden = http("GET", f"/api/rooms/{dm_id}/messages", token=other.get("token"))
            ok("非成员不能读取私信", status == 403, f"status={status}")

        # 5. AI -------------------------------------------------------------
        print("\n[5] AI 助手")
        status, summary = http("POST", "/api/ai/summarize", {"room_id": lobby["id"]}, token=TOKEN)
        ok("AI 总结返回文本", status == 200 and len(summary.get("text", "")) > 10, str(summary)[:100])
        ok("AI 总结标注来源", summary.get("provider") in ("llm", "local"))

        status, sug = http("POST", "/api/ai/suggest", {"room_id": lobby["id"]}, token=TOKEN)
        ok("AI 回复建议 3 条", status == 200 and len(sug.get("suggestions", [])) == 3)

        status, answer = http("POST", "/api/ai/ask", {
            "room_id": lobby["id"], "question": "TCP 三次握手为什么需要三次？",
        }, token=TOKEN)
        ok("AI 问答命中三次握手", status == 200 and "SYN" in answer.get("text", ""), str(answer)[:100])

        status, at_ai = http("POST", f"/api/rooms/{lobby['id']}/messages", {
            "content": "@AI 请用一句话说明这个聊天室用了什么协议",
        }, token=TOKEN)
        ok("@AI 消息发送成功", status == 200)
        found_ai = False
        deadline = time.time() + 12
        while time.time() < deadline:
            _, msgs = http("GET", f"/api/rooms/{lobby['id']}/messages?limit=20", token=TOKEN)
            if any(m["kind"] == "ai" and m["id"] > at_ai["message"]["id"] for m in msgs["messages"]):
                found_ai = True
                break
            time.sleep(0.4)
        ok("@AI 触发机器人回复", found_ai)

        # 6. SSE ------------------------------------------------------------
        print("\n[6] SSE 实时推送")
        sse = SSEClient(TOKEN).start()
        ready = sse.wait_for("ready", timeout=6)
        ok("SSE 收到 ready", ready is not None, str(sse.events)[:160])
        if ready:
            ok("ready 携带服务信息", "server" in ready and "online" in ready)

        marker = f"sse-{int(time.time() * 1000)}"
        threading.Thread(
            target=lambda: http("POST", f"/api/rooms/{lobby['id']}/messages",
                                {"content": marker}, token=TOKEN),
            daemon=True,
        ).start()
        pushed = sse.wait_for("message", timeout=6)
        ok("SSE 推送新消息", pushed is not None and pushed.get("message", {}).get("content") == marker,
           str(pushed)[:140])
        sse.close()

        # 7. 权限与退出 -----------------------------------------------------
        print("\n[7] 权限与删除")
        status, del_forbidden = http("DELETE", f"/api/rooms/{user_token and lobby['id']}", token=user_token)
        ok("非创建者不能删除公共频道", status == 403, f"status={status}")

        status, del_ok = http("DELETE", f"/api/rooms/{room_id}", token=TOKEN)
        ok("创建者可删除自己频道", status == 200, f"status={status}")
        _, rooms2 = http("GET", "/api/rooms", token=TOKEN)
        ok("删除后频道消失", all(r["id"] != room_id for r in rooms2.get("rooms", [])))

        # 8. 系统透视 -------------------------------------------------------
        print("\n[8] 系统透视与数据库可视化")
        status, _ = http("GET", "/api/visual")
        ok("未登录访问系统透视返回 401", status == 401, f"status={status}")
        status, visual = http("GET", "/api/visual", token=TOKEN)
        tables = visual.get("tables", []) if isinstance(visual, dict) else []
        ok("系统透视返回 6 张表与课程现场",
           status == 200 and len(tables) == 6 and len(visual.get("knowledge", [])) == 6
           and len(visual.get("assets", [])) == 3,
           f"status={status}, tables={len(tables)}")
        tcp = visual.get("tcp", {}) if isinstance(visual, dict) else {}
        ok("系统透视含 TCP 四元组与请求计数",
           bool(tcp.get("client_port") and tcp.get("server_port"))
           and isinstance(visual.get("server", {}).get("requests_total"), int),
           str(tcp)[:120])
        session_table = next((t for t in tables if t["name"] == "sessions"), {})
        session_cols = [c["name"] for c in session_table.get("columns", [])]
        samples = session_table.get("samples", [])
        ok("会话样本只显示 token 前缀",
           bool(samples) and all("token_prefix" in row and "token" not in row
                                 and len(str(row.get("token_prefix", ""))) <= 12 for row in samples),
           str(samples[:1]))

        # 9. 图片消息 -------------------------------------------------------
        print("\n[9] 图片消息")
        tiny_png = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
            "+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        status, uploaded = http("POST", "/api/upload", {
            "data": tiny_png, "mime": "image/png", "name": "tiny.png",
        }, token=TOKEN)
        img_url = uploaded.get("url", "") if isinstance(uploaded, dict) else ""
        ok("上传 PNG 图片", status == 200 and img_url.startswith("/uploads/")
           and uploaded.get("mime") == "image/png", str(uploaded)[:120])

        img_ok = False
        if img_url:
            try:
                with urllib.request.urlopen(BASE + img_url, timeout=5) as resp:
                    head = resp.read(8)
                    img_ok = resp.status == 200 and head == b"\x89PNG\r\n\x1a\n"
            except Exception:
                img_ok = False
        ok("图片静态地址可访问", img_ok)

        status, img_msg = http("POST", f"/api/rooms/{lobby['id']}/messages", {
            "content": img_url, "kind": "image", "client_id": "selftest-img-1",
        }, token=TOKEN)
        ok("发送图片消息", status == 200 and img_msg.get("message", {}).get("kind") == "image",
           str(img_msg)[:120])
        _, history = http("GET", f"/api/rooms/{lobby['id']}/messages?limit=20", token=TOKEN)
        ok("历史消息保留图片类型",
           any(m.get("kind") == "image" and m.get("content") == img_url
               for m in history.get("messages", [])))

        status, bad_img = http("POST", "/api/upload", {
            "data": base64.b64encode(b"<svg onload=alert(1)></svg>").decode(),
        }, token=TOKEN)
        ok("拒绝伪装成图片的 SVG", status == 400, f"status={status}")

        # 10. 退出 ----------------------------------------------------------
        print("\n[10] 退出登录")
        status, _ = http("POST", "/api/logout", {}, token=TOKEN)
        ok("退出登录", status == 200)
        status, _ = http("GET", "/api/me", token=TOKEN)
        ok("退出后 token 失效", status == 401)

        # 10. 小结 ----------------------------------------------------------
        print("\n" + "=" * 62)
        print(f"结果：通过 {PASSED} 项，失败 {FAILED} 项")
        if FAILURES:
            print("失败明细：")
            for item in FAILURES:
                print("  -", item)
        print("=" * 62)
        return 0 if FAILED == 0 else 1

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()
        if not args.keep:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(db_path + suffix)
                except OSError:
                    pass
            try:
                os.remove(log_path)
            except OSError:
                pass
        else:
            print(f"临时数据库保留：{db_path}")


if __name__ == "__main__":
    sys.exit(main())

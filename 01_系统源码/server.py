#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinkTalk 局域网聊天室 · 全栈版 服务端
============================================================
设计目标
--------
1. 只用 Python 标准库（socket / http.server / sqlite3 / threading /
   urllib / hashlib），不安装任何第三方依赖，课堂上双击即可运行。
2. 同时具备：HTTP 静态资源服务、REST API、SSE 实时推送、SQLite 持久化、
   可插拔 AI 助手（在线大模型 / 离线规则引擎）。
3. 把《计算机网络》的知识点做成"看得见"的功能：
     - 应用层：自定义 JSON 报文 + 统一错误码 + SSE 事件流
     - 传输层：TCP 监听 0.0.0.0、端口占用自动顺延、连接保活
     - 网络层：启动时打印本机出口 IP 与局域网访问地址
     - 安全：PBKDF2 口令散列、随机会话令牌、参数化 SQL、XSS 转义

启动
----
    python server.py                  # 默认 8080，被占用自动顺延
    python server.py --port 9000      # 指定端口
    python server.py --no-browser     # 不自动打开浏览器
    python server.py --db data/test.db

作者：课程设计小组
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import platform
import queue
import random
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

# ----------------------------------------------------------------------------
# 基础路径与常量
# ----------------------------------------------------------------------------
APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(APP_DIR, "web")
DATA_DIR = os.path.join(APP_DIR, "data")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

APP_NAME = "LinkTalk"
APP_VERSION = "2.1.0"
PROTOCOL_VERSION = "linktalk/1.1"
STARTED_AT = time.time()
STARTED_ISO = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

# 局域网自动发现：UDP 广播端口。加入端广播一句暗号，服务端回自己的 HTTP 端口与 IP。
DISCOVERY_PORT = 47820
DISCOVERY_MAGIC = "LINKTALK_DISCOVER_V1"

# 最近请求流水，供“系统透视”面板展示 HTTP 方法、路径、状态码与耗时。
REQUEST_LOG: deque = deque(maxlen=300)
REQUEST_TOTAL = 0
REQUEST_LOCK = threading.Lock()

# 图片消息：只接受浏览器直接可显示的位图，按文件头判断真实类型，避免伪造 MIME。
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def sniff_image(blob: bytes) -> tuple[str, str] | None:
    """根据文件头返回 (mime, ext)；无法识别时返回 None。"""
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if blob.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


def is_upload_url(value: str) -> bool:
    return re.fullmatch(
        r"/uploads/[a-f0-9]{24}\.(?:png|jpg|jpeg|gif|webp)", value or ""
    ) is not None

DEFAULT_CONFIG = {
    "server": {
        "host": "0.0.0.0",
        "ports": [8080, 8000, 8888, 9000, 9090],
        "auto_open_browser": True,
    },
    "ai": {
        "enabled": True,
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "timeout": 30,
        "max_tokens": 700,
    },
    "demo_accounts": True,
}

AVATAR_COLORS = [
    "#4f6bff", "#7c5cff", "#12b8a6", "#f59e0b", "#ef5da8",
    "#0ea5e9", "#10b981", "#f97316", "#8b5cf6", "#e11d48",
]

# 演示账号（首次建库时写入，方便老师现场直接登录）
DEMO_USERS = [
    ("demo", "demo123", "张同学"),
    ("lisi", "demo123", "李同学"),
    ("wangwu", "demo123", "王同学"),
]

# 机器人账号
BOT_USERNAME = "ai_assistant"
BOT_NICKNAME = "AI 助手"
BOT_COLOR = "#8b5cf6"


def iso_now() -> str:
    """本地时间，形如 2026-11-29T20:30:00（前端 new Date() 可直接解析）。"""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def now_ts() -> int:
    return int(time.time())


def human_uptime(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} 小时 {m} 分"
    if m:
        return f"{m} 分 {s} 秒"
    return f"{s} 秒"


def get_lan_ip() -> str:
    """通过 UDP connect 让协议栈选择出口网卡（不真正发包）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        s.close()


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # 深拷贝
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            for section in ("server", "ai"):
                if isinstance(user_cfg.get(section), dict):
                    cfg[section].update(user_cfg[section])
            if "demo_accounts" in user_cfg:
                cfg["demo_accounts"] = bool(user_cfg["demo_accounts"])
        except (OSError, ValueError) as exc:
            print(f"[配置] 读取 config.json 失败，使用默认配置：{exc}")
    # 环境变量优先级最高，便于临时演示
    env_key = (
        os.environ.get("LINKTALK_AI_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )
    if env_key:
        cfg["ai"]["api_key"] = env_key
    if os.environ.get("LINKTALK_AI_MODEL"):
        cfg["ai"]["model"] = os.environ["LINKTALK_AI_MODEL"]
    if os.environ.get("LINKTALK_AI_BASE_URL"):
        cfg["ai"]["base_url"] = os.environ["LINKTALK_AI_BASE_URL"]
    return cfg


# ----------------------------------------------------------------------------
# 数据库
# ----------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT UNIQUE NOT NULL,
    nickname    TEXT NOT NULL,
    pwd_hash    TEXT NOT NULL,
    salt        TEXT NOT NULL,
    color       TEXT NOT NULL,
    is_bot      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    last_seen   TEXT
);

CREATE TABLE IF NOT EXISTS rooms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT,
    topic       TEXT DEFAULT '',
    kind        TEXT NOT NULL DEFAULT 'public',   -- public | dm
    dm_key      TEXT UNIQUE,
    owner_id    INTEGER,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS room_members (
    room_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    joined_at   TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (room_id, user_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'text',     -- text | system | ai
    content     TEXT NOT NULL,
    client_id   TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  INTEGER NOT NULL,
    ip          TEXT
);

CREATE TABLE IF NOT EXISTS ai_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER,
    room_id     INTEGER,
    action      TEXT NOT NULL,
    provider    TEXT,
    elapsed_ms  INTEGER,
    ok          INTEGER DEFAULT 1,
    created_at  TEXT NOT NULL
);
"""


class Database:
    """一个连接 + 一把可重入锁，足够支撑课堂演示规模；开启 WAL 提升并发读。"""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- 查询辅助 ---------------------------------------------------------
    def all(self, sql: str, args=()) -> list:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def execute(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    def executemany(self, sql: str, seq) -> None:
        with self.lock:
            self.conn.executemany(sql, seq)
            self.conn.commit()

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """PBKDF2-HMAC-SHA256，12 万次迭代，避免明文/一次性散列存储口令。"""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    )
    return digest.hex(), salt


def verify_password(password: str, pwd_hash: str, salt: str) -> bool:
    calc, _ = hash_password(password, salt)
    return secrets.compare_digest(calc, pwd_hash)


def pick_color(seed: int | str) -> str:
    if isinstance(seed, str):
        seed = sum(ord(c) for c in seed)
    return AVATAR_COLORS[int(seed) % len(AVATAR_COLORS)]


def user_public(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "color": row["color"],
        "is_bot": bool(row["is_bot"]),
    }


def seed_database(db: Database, cfg: dict) -> None:
    """首次运行时写入演示账号、默认频道与少量历史消息。"""
    with db.lock:
        count = db.conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if count == 0:
            for username, password, nickname in DEMO_USERS:
                pwd_hash, salt = hash_password(password)
                db.conn.execute(
                    "INSERT INTO users(username,nickname,pwd_hash,salt,color,is_bot,created_at,last_seen)"
                    " VALUES(?,?,?,?,?,0,?,?)",
                    (username, nickname, pwd_hash, salt, pick_color(username), iso_now(), iso_now()),
                )
            pwd_hash, salt = hash_password(secrets.token_hex(16))
            db.conn.execute(
                "INSERT INTO users(username,nickname,pwd_hash,salt,color,is_bot,created_at,last_seen)"
                " VALUES(?,?,?,?,?,1,?,?)",
                (BOT_USERNAME, BOT_NICKNAME, pwd_hash, salt, BOT_COLOR, iso_now(), iso_now()),
            )
            db.conn.commit()

        room_count = db.conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"]
        if room_count == 0:
            rooms = [
                ("大厅", "所有人的公共频道，欢迎交流课程设计与日常"),
                ("技术交流", "TCP/IP、前后端、数据库与 AI 实现细节"),
                ("课程答疑", "答辩安排、报告格式、演示脚本讨论"),
            ]
            for name, topic in rooms:
                db.conn.execute(
                    "INSERT INTO rooms(name,topic,kind,owner_id,created_at) VALUES(?,?,'public',NULL,?)",
                    (name, topic, iso_now()),
                )
            db.conn.commit()

        # 演示消息：仅当大厅为空时写入，营造真实的聊天氛围
        lobby = db.conn.execute("SELECT * FROM rooms WHERE name='大厅'").fetchone()
        msg_count = db.conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
        if lobby and msg_count == 0:
            demo = db.conn.execute("SELECT * FROM users WHERE username='demo'").fetchone()
            lisi = db.conn.execute("SELECT * FROM users WHERE username='lisi'").fetchone()
            bot = db.conn.execute("SELECT * FROM users WHERE is_bot=1").fetchone()
            now = datetime.now()

            def ts(minutes_ago: int) -> str:
                return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")

            rows = [
                (lobby["id"], bot["id"], "system",
                 "欢迎来到 LinkTalk 大厅。输入 @AI 可以召唤助手总结讨论、生成回复。", ts(26)),
                (lobby["id"], demo["id"], "text",
                 "大家好，课程设计答辩准备得怎么样了？", ts(18)),
                (lobby["id"], lisi["id"], "text",
                 "刚把自动发现和 Wireshark 抓包跑通，三次握手看得很清楚。", ts(15)),
                (lobby["id"], demo["id"], "text",
                 "我把原来的 Tkinter 版升级成了 Web 全栈版，前端 + 后端 + SQLite 都能演示。", ts(11)),
                (lobby["id"], bot["id"], "ai",
                 "需要我帮忙总结讨论、生成回复建议，或解释 TCP/HTTP 知识点，随时 @AI ～", ts(9)),
            ]
            db.conn.executemany(
                "INSERT INTO messages(room_id,user_id,kind,content,created_at) VALUES(?,?,?,?,?)",
                rows,
            )
            db.conn.commit()


# ----------------------------------------------------------------------------
# 实时推送中心（SSE）
# ----------------------------------------------------------------------------
class Hub:
    """每个在线浏览器标签页对应一个 Queue，服务端把事件写入队列，SSE 线程负责下发。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.queues: dict[int, set[queue.Queue]] = {}

    def add(self, user_id: int) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self.lock:
            self.queues.setdefault(user_id, set()).add(q)
        return q

    def remove(self, user_id: int, q: queue.Queue) -> None:
        with self.lock:
            bucket = self.queues.get(user_id)
            if bucket:
                bucket.discard(q)
                if not bucket:
                    self.queues.pop(user_id, None)

    def online_ids(self) -> list[int]:
        with self.lock:
            return list(self.queues.keys())

    def is_online(self, user_id: int) -> bool:
        with self.lock:
            return bool(self.queues.get(user_id))

    def send_user(self, user_id: int, event: str, data: dict) -> None:
        with self.lock:
            bucket = list(self.queues.get(user_id, ()))
        for q in bucket:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass

    def broadcast(self, event: str, data: dict, user_ids=None) -> None:
        if user_ids is None:
            with self.lock:
                targets = list(self.queues.keys())
        else:
            targets = list(user_ids)
        for uid in targets:
            self.send_user(uid, event, data)


# ----------------------------------------------------------------------------
# AI 服务：在线大模型（OpenAI 兼容）+ 离线规则引擎兜底
# ----------------------------------------------------------------------------
class AIService:
    def __init__(self, db: Database, cfg: dict):
        self.db = db
        self.cfg = cfg
        self.ai_cfg = cfg.get("ai", {})
        self.api_key = (self.ai_cfg.get("api_key") or "").strip()
        self.enabled = bool(self.ai_cfg.get("enabled", True))
        self.model = self.ai_cfg.get("model") or "deepseek-chat"
        self.timeout = int(self.ai_cfg.get("timeout") or 30)
        self.max_tokens = int(self.ai_cfg.get("max_tokens") or 700)
        self.base_url = (self.ai_cfg.get("base_url") or "").rstrip("/")
        self._last_error = ""
        try:
            self._config_mtime = os.path.getmtime(CONFIG_PATH)
        except OSError:
            self._config_mtime = 0.0

    def reload_if_changed(self) -> None:
        """config.json 被修改后无需重启服务端，下一次 AI 调用自动加载新 Key。"""
        try:
            mtime = os.path.getmtime(CONFIG_PATH)
        except OSError:
            return
        if mtime == self._config_mtime:
            return
        try:
            cfg = load_config()
        except Exception:
            return
        ai_cfg = cfg.get("ai", {})
        self.cfg = cfg
        self.ai_cfg = ai_cfg
        self.api_key = (ai_cfg.get("api_key") or "").strip()
        self.enabled = bool(ai_cfg.get("enabled", True))
        self.model = ai_cfg.get("model") or "deepseek-chat"
        self.timeout = int(ai_cfg.get("timeout") or 30)
        self.max_tokens = int(ai_cfg.get("max_tokens") or 700)
        self.base_url = (ai_cfg.get("base_url") or "").rstrip("/")
        self._config_mtime = mtime
        self._last_error = ""

    # -- 状态 -------------------------------------------------------------
    @property
    def online(self) -> bool:
        self.reload_if_changed()
        return self.enabled and bool(self.api_key)

    def mode_label(self) -> str:
        if self.online:
            return f"在线大模型 · {self.model}"
        return "离线智能引擎（未配置 API Key）"

    def status(self) -> dict:
        self.reload_if_changed()
        return {
            "enabled": self.enabled,
            "online": self.online,
            "model": self.model if self.online else "local-rule-engine",
            "provider": "OpenAI 兼容接口" if self.online else "本地规则引擎",
            "last_error": self._last_error,
        }

    # -- 在线调用 ---------------------------------------------------------
    def _chat_completion(self, messages: list, temperature: float = 0.6) -> str | None:
        """调用 OpenAI 兼容的 /chat/completions，失败返回 None 并记录原因。"""
        if not self.online:
            return None
        url = self.base_url
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            choices = body.get("choices") or []
            if not choices:
                self._last_error = "接口返回中没有 choices"
                return None
            return (choices[0].get("message") or {}).get("content", "").strip() or None
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:200]
            except Exception:
                pass
            self._last_error = f"HTTP {exc.code}: {detail}"
            return None
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return None

    def _log(self, user_id, room_id, action, provider, elapsed_ms, ok=1):
        try:
            self.db.execute(
                "INSERT INTO ai_logs(user_id,room_id,action,provider,elapsed_ms,ok,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (user_id, room_id, action, provider, elapsed_ms, ok, iso_now()),
            )
        except sqlite3.Error:
            pass

    # -- 上下文 -----------------------------------------------------------
    def _room_messages(self, room_id: int, limit: int = 40) -> list:
        rows = self.db.all(
            "SELECT m.*, u.nickname, u.color, u.is_bot FROM messages m"
            " JOIN users u ON u.id=m.user_id WHERE m.room_id=? AND m.kind!='system'"
            " ORDER BY m.id DESC LIMIT ?",
            (room_id, limit),
        )
        return list(reversed(rows))

    @staticmethod
    def _transcript(rows) -> str:
        lines = []
        for r in rows:
            who = "AI 助手" if r["is_bot"] else r["nickname"]
            text = r["content"].replace("\n", " ")
            if len(text) > 180:
                text = text[:180] + "…"
            lines.append(f"{who}：{text}")
        return "\n".join(lines)

    # -- 总结 -------------------------------------------------------------
    def summarize(self, user_id: int, room_id: int) -> dict:
        start = time.time()
        rows = self._room_messages(room_id, 60)
        if not rows:
            return {
                "text": "这个频道还没有聊天记录，先发一条消息试试吧。",
                "provider": "local",
                "elapsed_ms": 0,
            }
        text = None
        provider = "local"
        if self.online:
            transcript = self._transcript(rows)
            prompt = (
                "你是局域网聊天室的助理。请用中文总结下面的聊天记录，要求：\n"
                "1) 输出 3-5 条要点，每条以“- ”开头；\n"
                "2) 点明讨论主题、已达成的结论、待办事项；\n"
                "3) 不要编造记录中没有的信息，总字数不超过 220 字。\n\n"
                f"聊天记录：\n{transcript}"
            )
            text = self._chat_completion(
                [{"role": "user", "content": prompt}], temperature=0.3
            )
            if text:
                provider = "llm"
        if not text:
            text = self._local_summary(rows)
        elapsed = int((time.time() - start) * 1000)
        self._log(user_id, room_id, "summarize", provider, elapsed, 1 if text else 0)
        return {"text": text, "provider": provider, "elapsed_ms": elapsed}

    def _local_summary(self, rows) -> str:
        nicknames = {r["nickname"] for r in rows if not r["is_bot"]}
        times = [r["created_at"][11:16] for r in rows]
        text_all = " ".join(r["content"] for r in rows)
        keywords = extract_keywords(text_all, 6)
        speakers: dict[str, str] = {}
        for r in rows:
            if r["is_bot"] or r["kind"] == "system":
                continue
            speakers[r["nickname"]] = r["content"].replace("\n", " ")[:42]
        lines = [
            "**本房间小结（离线分析）**",
            f"- 共 {len(rows)} 条消息，{len(nicknames)} 位成员参与，时间 {times[0]}–{times[-1]}",
            f"- 高频关键词：{'、'.join(keywords) if keywords else '暂无'}",
        ]
        if speakers:
            lines.append("- 主要发言：")
            for name, snippet in list(speakers.items())[-4:]:
                lines.append(f"  - {name}：{snippet}…")
        if keywords:
            lines.append(f"- 建议：可以继续围绕「{keywords[0]}」展开，或让我生成回复建议。")
        return "\n".join(lines)

    # -- 回复建议 ---------------------------------------------------------
    def suggest(self, user_id: int, room_id: int) -> dict:
        start = time.time()
        rows = self._room_messages(room_id, 12)
        last = rows[-1] if rows else None
        suggestions = None
        provider = "local"
        if self.online and last:
            transcript = self._transcript(rows[-8:])
            prompt = (
                "下面是聊天室最近的对话。请为“我”生成 3 条可以直接发送的中文回复，"
                "风格自然、口语化、每条不超过 30 字。只输出 3 行，每行一条，不要编号，"
                "不要解释。\n\n" + transcript
            )
            raw = self._chat_completion(
                [{"role": "user", "content": prompt}], temperature=0.8
            )
            if raw:
                lines = [re.sub(r"^[\-\d\.、\s]+", "", x).strip() for x in raw.splitlines()]
                suggestions = [x for x in lines if x][:3]
                provider = "llm"
        if not suggestions:
            suggestions = self._local_suggestions(last["content"] if last else "")
        elapsed = int((time.time() - start) * 1000)
        self._log(user_id, room_id, "suggest", provider, elapsed, 1)
        return {"suggestions": suggestions, "provider": provider, "elapsed_ms": elapsed}

    @staticmethod
    def _local_suggestions(last_text: str) -> list[str]:
        t = last_text or ""
        if "?" in t or "？" in t or "吗" in t:
            return [
                "这个问题我刚好研究过，可以展开说说。",
                "先确认一下运行环境，再判断是哪一层的问题。",
                "我整理一份排查步骤发出来，大家对照着看。",
            ]
        if any(w in t for w in ("你好", "大家好", "在吗", "哈喽")):
            return [
                "在的，刚好可以一起讨论课程设计。",
                "大家好，我先把服务端跑起来。",
                "来啦，需要我帮忙测试哪个功能？",
            ]
        if any(w in t.lower() for w in ("tcp", "http", "协议", "端口", "抓包")):
            return [
                "这部分可以用 Wireshark 抓包验证，很直观。",
                "我补充一点：应用层还要自己处理消息边界。",
                "要不要我把这段整理成答辩用的图？",
            ]
        return [
            "同意，这部分确实是演示的重点。",
            "我补充一个角度：可以先看现象，再定位到具体协议层。",
            "需要的话我可以把刚才的讨论总结成要点。",
        ]

    # -- 问答 / 群聊回复 ---------------------------------------------------
    def answer(self, user_id: int, room_id: int, question: str) -> dict:
        start = time.time()
        question = (question or "").strip()
        if not question:
            return {"text": "请先输入你想问的问题。", "provider": "local", "elapsed_ms": 0}
        text = None
        provider = "local"
        if self.online:
            rows = self._room_messages(room_id, 10)
            system = (
                "你是 LinkTalk 局域网聊天室的 AI 助手，中文回答，简洁准确，"
                "擅长计算机网络、Python 与课程设计。回答控制在 200 字以内。"
            )
            context = self._transcript(rows)
            prompt = (
                f"最近聊天记录：\n{context}\n\n用户问题：{question}\n"
                "请结合上下文回答；如果问题与记录无关，直接回答即可。"
            )
            text = self._chat_completion(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.5,
            )
            if text:
                provider = "llm"
        if not text:
            text = self._local_answer(question)
        elapsed = int((time.time() - start) * 1000)
        self._log(user_id, room_id, "ask", provider, elapsed, 1)
        return {"text": text, "provider": provider, "elapsed_ms": elapsed}

    def _local_answer(self, q: str) -> str:
        ql = q.lower()
        faq = [
            (("tcp", "udp"), "TCP 面向连接、可靠有序，适合聊天/文件；UDP 无连接、开销小，适合音视频和游戏。聊天室选 TCP，是因为消息不能乱序或丢失。"),
            (("三次握手", "syn"), "三次握手：客户端发 SYN；服务端回 SYN+ACK；客户端再回 ACK。目的是同步双方初始序号并确认收发能力，防止历史连接请求造成误判。"),
            (("四次挥手", "fin"), "四次挥手：主动关闭方发 FIN，对端 ACK；对端数据处理完再发 FIN，最后 ACK。因为 TCP 是全双工，两个方向要分别关闭。"),
            (("粘包", "分帧", "边界"), "TCP 是字节流，没有消息边界，所以应用层要自己分帧。本项目用“一条 JSON + 换行符”作为帧边界，接收端在缓冲区里按 \\n 切分。"),
            (("http", "sse", "websocket"), "HTTP 是请求-响应模型；SSE 在一条 HTTP 长连接上由服务端持续推送事件；WebSocket 则是全双工。本项目用 SSE，既实时又不需要第三方库。"),
            (("数据库", "sqlite", "持久化"), "本项目用 SQLite：单文件、零配置、支持事务与索引，非常适合单机演示；用户、房间、消息、会话和 AI 调用日志都落库。"),
            (("端口", "占用"), "端口被占用时 bind 会失败。服务端维护候选端口列表逐个尝试，并把实际端口打印在控制台，客户端按“IP:端口”访问即可。"),
            (("自动发现", "扫描"), "自动发现先用本机回环与各网卡地址探测，再并发扫描 /24 网段候选端口，最后发 hello 并校验 welcome，只有协议匹配的才是本项目服务端。"),
            (("功能", "怎么用", "使用"), "登录后左侧切换频道，输入框发消息；@AI 可召唤助手；右侧面板能看成员、AI 总结和网络实时指标。演示账号 demo / demo123。"),
            (("架构", "项目", "技术栈"), "系统是浏览器 → Python 标准库 HTTP/SSE 服务 → SQLite 的三层结构；前端原生 HTML/CSS/JS，后端无第三方依赖，AI 可切换在线大模型或离线引擎。"),
        ]
        best = None
        best_len = 0
        for keys, ans in faq:
            for k in keys:
                if k in ql and len(k) > best_len:
                    best, best_len = ans, len(k)
        if best:
            return best + "\n\n> 当前为离线规则引擎回答；配置 API Key 后可获得更通用的回答。"
        return (
            f"我收到了你的问题：“{q}”。\n\n"
            "当前运行在离线模式，我可以：① 总结本房间讨论；② 生成 3 条回复建议；"
            "③ 解释 TCP/HTTP/数据库等课程知识点。\n"
            "如果需要更通用的问答，请在 config.json 中填入大模型 API Key 后重启服务。"
        )

    # -- 群聊中 @AI 的回复 -------------------------------------------------
    def group_reply(self, room_id: int, question: str) -> str:
        result = self.answer(0, room_id, question)
        return result["text"]


def extract_keywords(text: str, topn: int = 6) -> list[str]:
    """轻量关键词：领域词命中 + 中文 2-3 元组词频，够离线演示使用。"""
    domain = [
        "三次握手", "四次挥手", "自动发现", "粘包", "分帧", "端口", "协议",
        "抓包", "数据库", "前端", "后端", "答辩", "报告", "测试", "线程",
        "课程设计", "聊天室", "局域网", "服务器", "客户端", "实时", "性能",
        "SQLite", "HTTP", "SSE", "TCP", "UDP", "AI", "Python",
    ]
    hits = []
    lower = text.lower()
    for word in domain:
        if word.lower() in lower:
            hits.append(word)
            if len(hits) >= topn:
                return hits
    chinese = re.findall(r"[\u4e00-\u9fa5]{2,}", text)
    stop = {
        "我们", "你们", "他们", "这个", "那个", "可以", "就是", "什么", "怎么",
        "已经", "还是", "因为", "所以", "但是", "如果", "没有", "一个", "现在",
        "大家", "一下", "进行", "需要", "不是", "这样", "然后", "比较", "问题",
        "东西", "时候", "觉得", "知道", "看看", "一起", "直接", "应该",
    }
    freq: dict[str, int] = {}
    for chunk in chinese:
        for size in (2, 3):
            for i in range(0, len(chunk) - size + 1):
                gram = chunk[i:i + size]
                if gram in stop:
                    continue
                freq[gram] = freq.get(gram, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    for gram, count in ranked:
        if count < 2:
            break
        if gram not in hits:
            hits.append(gram)
        if len(hits) >= topn:
            break
    return hits


# ----------------------------------------------------------------------------
# 全局对象（在 main 中初始化；便于 selftest 复用）
# ----------------------------------------------------------------------------
CFG = load_config()
DB: Database
HUB = Hub()
AI: AIService
SERVER_INFO = {
    "hostname": socket.gethostname(),
    "lan_ip": get_lan_ip(),
    "port": None,
    "started_at": iso_now(),
    "protocol": PROTOCOL_VERSION,
}


# ----------------------------------------------------------------------------
# HTTP 处理
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"LinkTalk/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    # -- 基础响应 ---------------------------------------------------------
    def handle_one_request(self):
        # 记录本次请求开始时间，_send 时算出服务端处理耗时。
        self._req_t0 = time.perf_counter()
        self._req_logged = False
        super().handle_one_request()

    def _log_request(self, status: int, size: int) -> None:
        if getattr(self, "_req_logged", False):
            return
        self._req_logged = True
        try:
            path = urlparse(self.path).path or "/"
            entry = {
                "time": iso_now(),
                "method": getattr(self, "command", "-"),
                "path": path[:160],
                "status": int(status),
                "ms": round((time.perf_counter() - self._req_t0) * 1000, 1),
                "ip": self.client_address[0],
                "bytes": int(size),
            }
            global REQUEST_TOTAL
            with REQUEST_LOCK:
                REQUEST_LOG.append(entry)
                REQUEST_TOTAL += 1
        except Exception:
            pass

    def _tcp_endpoints(self) -> dict:
        """当前这条 HTTP 连接的四元组，直接对应传输层知识点。"""
        try:
            local = self.connection.getsockname()
            remote = self.connection.getpeername()
            return {
                "client_ip": remote[0],
                "client_port": remote[1],
                "server_ip": local[0],
                "server_port": local[1],
                "protocol": "TCP",
                "state": "ESTABLISHED",
            }
        except OSError:
            return {
                "client_ip": self.client_address[0],
                "client_port": self.client_address[1],
                "server_ip": SERVER_INFO.get("lan_ip") or "127.0.0.1",
                "server_port": SERVER_INFO.get("port") or 0,
                "protocol": "TCP",
                "state": "ESTABLISHED",
            }

    def log_message(self, fmt, *args):  # noqa: A003
        # 静态资源不刷屏，只记录 4xx / 5xx
        try:
            code = str(args[0]) if args else ""
            if code.startswith(("4", "5")):
                sys.stdout.write("[HTTP] %s %s\n" % (self.address_string(), fmt % args))
        except Exception:
            pass

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self._log_request(status, len(body))

    def _json(self, status: int, obj, extra: dict | None = None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _error(self, status: int, message: str, code: str = "error"):
        self._json(status, {"ok": False, "error": message, "code": code})

    def _read_json(self, limit: int = 1_000_000) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > limit:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"JSON 格式错误：{exc}")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # -- 鉴权 -------------------------------------------------------------
    def _token(self) -> str:
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        qs = parse_qs(urlparse(self.path).query)
        return (qs.get("token") or [""])[0]

    def _current_user(self):
        token = self._token()
        if not token:
            return None
        row = DB.one(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id"
            " WHERE s.token=? AND s.expires_at>?",
            (token, now_ts()),
        )
        if row:
            DB.execute("UPDATE users SET last_seen=? WHERE id=?", (iso_now(), row["id"]))
        return row

    def _require(self):
        user = self._current_user()
        if not user:
            self._error(401, "登录已过期，请重新登录", "unauthorized")
            return None
        return user

    # -- 路由 -------------------------------------------------------------
    def do_OPTIONS(self):  # noqa: N802
        self._send(204, b"", "text/plain", {"Access-Control-Allow-Origin": "*"})

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        try:
            path = unquote(urlparse(self.path).path)
            if path.startswith("/api/"):
                return self._api_get(path)
            return self._static(path)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "服务器内部错误")
            except Exception:
                pass

    def do_POST(self):  # noqa: N802
        try:
            path = unquote(urlparse(self.path).path)
            if not path.startswith("/api/"):
                return self._error(404, "接口不存在")
            # 图片上传是 base64 JSON，允许更大的请求体；其余接口保持 1 MB 上限。
            body = self._read_json(9_000_000 if path == "/api/upload" else 1_000_000)
            return self._api_post(path, body)
        except ValueError as exc:
            return self._error(400, str(exc), "bad_request")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "服务器内部错误")
            except Exception:
                pass

    def do_DELETE(self):  # noqa: N802
        try:
            path = unquote(urlparse(self.path).path)
            m = re.fullmatch(r"/api/rooms/(\d+)", path)
            if not m:
                return self._error(404, "接口不存在")
            user = self._require()
            if not user:
                return
            room = DB.one("SELECT * FROM rooms WHERE id=?", (int(m.group(1)),))
            if not room:
                return self._error(404, "房间不存在")
            if room["kind"] != "public" or room["owner_id"] != user["id"]:
                return self._error(403, "只有创建者可以删除公共频道")
            DB.execute("DELETE FROM messages WHERE room_id=?", (room["id"],))
            DB.execute("DELETE FROM room_members WHERE room_id=?", (room["id"],))
            DB.execute("DELETE FROM rooms WHERE id=?", (room["id"],))
            HUB.broadcast("room_deleted", {"room_id": room["id"]})
            return self._json(200, {"ok": True})
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "服务器内部错误")
            except Exception:
                pass

    # -- 静态资源 ---------------------------------------------------------
    def _static(self, path: str):
        if path in ("/", ""):
            path = "/index.html"

        # 图片消息：只暴露 data/uploads 下的随机文件名，禁止目录穿越。
        if path.startswith("/uploads/"):
            name = path[len("/uploads/"):]
            if not re.fullmatch(r"[a-f0-9]{24}\.(?:png|jpg|jpeg|gif|webp)", name):
                return self._error(404, "图片不存在")
            safe = os.path.realpath(os.path.join(UPLOADS_DIR, name))
            if not safe.startswith(os.path.realpath(UPLOADS_DIR)):
                return self._error(403, "禁止访问")
            if not os.path.isfile(safe):
                return self._error(404, "图片不存在")
            ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
            with open(safe, "rb") as f:
                body = f.read()
            return self._send(200, body, ctype, {
                "Cache-Control": "public, max-age=86400",
                "X-Content-Type-Options": "nosniff",
            })

        safe = os.path.realpath(os.path.join(WEB_DIR, path.lstrip("/")))
        if not safe.startswith(os.path.realpath(WEB_DIR)):
            return self._error(403, "禁止访问")
        if not os.path.isfile(safe):
            return self._error(404, "页面不存在")
        ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        if safe.endswith(".js"):
            ctype = "text/javascript"
        if safe.endswith(".css"):
            ctype = "text/css"
        with open(safe, "rb") as f:
            body = f.read()
        cache = "no-cache" if safe.endswith((".html", ".js", ".css")) else "public, max-age=3600"
        if ctype.startswith(("text/", "application/javascript", "application/json", "image/svg")):
            ctype = f"{ctype}; charset=utf-8"
        self._send(200, body, ctype, {"Cache-Control": cache})

    # -- GET API ----------------------------------------------------------
    def _api_get(self, path: str):
        if path == "/api/health":
            return self._json(200, {
                "ok": True,
                "app": APP_NAME,
                "version": APP_VERSION,
                "protocol": PROTOCOL_VERSION,
                "server_time": iso_now(),
                "started_at": STARTED_ISO,
                "hostname": socket.gethostname(),
                "lan_ip": SERVER_INFO.get("lan_ip") or get_lan_ip(),
                "port": SERVER_INFO.get("port"),
                "discovery_port": DISCOVERY_PORT,
                "access_url": f"http://{SERVER_INFO.get('lan_ip') or get_lan_ip()}:{SERVER_INFO.get('port')}/",
                "uptime": human_uptime(time.time() - STARTED_AT),
                "online": len(HUB.online_ids()),
                "tcp": self._tcp_endpoints(),
                "ai": AI.status(),
            })

        if path == "/api/events":
            user = self._current_user()
            if not user:
                return self._error(401, "登录已过期，请重新登录", "unauthorized")
            return self._sse(user)

        if path == "/api/me":
            user = self._require()
            if not user:
                return
            return self._json(200, {
                "ok": True,
                "user": user_public(user),
                "server": {
                    **SERVER_INFO,
                    "port": SERVER_INFO["port"],
                    "discovery_port": DISCOVERY_PORT,
                    "access_url": f"http://{SERVER_INFO.get('lan_ip')}:{SERVER_INFO.get('port')}/",
                    "uptime": human_uptime(time.time() - STARTED_AT),
                    "online": len(HUB.online_ids()),
                    "ai": AI.status(),
                },
                "tcp": self._tcp_endpoints(),
            })

        if path == "/api/ping":
            user = self._require()
            if not user:
                return
            return self._json(200, {
                "ok": True,
                "t": now_ts() * 1000,
                "server_time": iso_now(),
                "echo_addr": f"{self.client_address[0]}:{self.client_address[1]}",
            })

        if path == "/api/users":
            user = self._require()
            if not user:
                return
            rows = DB.all("SELECT * FROM users ORDER BY id")
            online = set(HUB.online_ids())
            return self._json(200, {
                "ok": True,
                "users": [{**user_public(r), "online": r["id"] in online,
                           "last_seen": r["last_seen"]} for r in rows if not r["is_bot"]],
                "online": [r["id"] for r in rows if r["id"] in online and not r["is_bot"]],
            })

        if path == "/api/rooms":
            user = self._require()
            if not user:
                return
            return self._json(200, {"ok": True, "rooms": self._room_list(user["id"])})

        m = re.fullmatch(r"/api/rooms/(\d+)/messages", path)
        if m:
            user = self._require()
            if not user:
                return
            return self._messages(user, int(m.group(1)))

        if path == "/api/visual":
            user = self._require()
            if not user:
                return
            return self._json(200, self._visual_state(user))

        if path == "/api/stats":
            user = self._require()
            if not user:
                return
            counts = {
                "users": DB.one("SELECT COUNT(*) c FROM users WHERE is_bot=0")["c"],
                "rooms": DB.one("SELECT COUNT(*) c FROM rooms")["c"],
                "messages": DB.one("SELECT COUNT(*) c FROM messages")["c"],
                "ai_calls": DB.one("SELECT COUNT(*) c FROM ai_logs")["c"],
            }
            db_size = os.path.getsize(DB.path) if os.path.exists(DB.path) else 0
            return self._json(200, {
                "ok": True,
                "counts": counts,
                "db_size": db_size,
                "db_path": DB.path,
                "uptime": human_uptime(time.time() - STARTED_AT),
                "online": len(HUB.online_ids()),
                "ai": AI.status(),
            })

        return self._error(404, "接口不存在")

    def _visual_state(self, user) -> dict:
        """系统透视：把 HTTP 请求、TCP 连接、SQLite 表与前端资源放在同一屏。"""
        def db_bytes(path: str) -> int:
            total = 0
            for suffix in ("", "-wal", "-shm"):
                try:
                    total += os.path.getsize(path + suffix)
                except OSError:
                    pass
            return total

        table_queries = {
            "users": "SELECT id,username,nickname,color,is_bot,created_at,last_seen FROM users ORDER BY id DESC LIMIT 4",
            "rooms": "SELECT id,name,topic,kind,owner_id,created_at FROM rooms ORDER BY id DESC LIMIT 4",
            "room_members": "SELECT room_id,user_id,last_read_id,joined_at FROM room_members ORDER BY joined_at DESC LIMIT 4",
            "messages": (
                "SELECT m.id,m.room_id,m.user_id,u.nickname,m.kind,"
                "substr(m.content,1,70) AS content,m.created_at FROM messages m "
                "LEFT JOIN users u ON u.id=m.user_id ORDER BY m.id DESC LIMIT 4"
            ),
            "sessions": (
                "SELECT substr(token,1,8)||'…' AS token_prefix,user_id,created_at,expires_at,ip "
                "FROM sessions ORDER BY created_at DESC LIMIT 4"
            ),
            "ai_logs": "SELECT id,user_id,room_id,action,provider,elapsed_ms,ok,created_at FROM ai_logs ORDER BY id DESC LIMIT 4",
        }
        tables = []
        for name, sql in table_queries.items():
            cols = [dict(c) for c in DB.all(f"PRAGMA table_info({name})")]
            row = DB.one(f"SELECT COUNT(*) AS c FROM {name}")
            samples = []
            for r in DB.all(sql):
                d = dict(r)
                for key in ("created_at", "joined_at"):
                    if key in d and d[key]:
                        d[key] = str(d[key])[:19].replace("T", " ")
                samples.append(d)
            tables.append({
                "name": name,
                "rows": row["c"] if row else 0,
                "columns": [{"name": c["name"], "type": c["type"], "pk": bool(c["pk"])} for c in cols],
                "samples": samples,
            })

        assets = []
        for fname in ("index.html", "style.css", "app.js"):
            fp = os.path.join(WEB_DIR, fname)
            try:
                raw = open(fp, "rb").read()
                assets.append({"name": fname, "bytes": len(raw), "lines": raw.count(b"\n") + 1})
            except OSError:
                assets.append({"name": fname, "bytes": 0, "lines": 0})

        db_size = db_bytes(DB.path)
        journal = DB.one("PRAGMA journal_mode")
        page_count = DB.one("PRAGMA page_count")
        page_size = DB.one("PRAGMA page_size")
        sse_clients = sum(len(v) for v in HUB.queues.values()) if hasattr(HUB, "queues") else 0
        tcp = self._tcp_endpoints()
        with REQUEST_LOCK:
            recent = list(REQUEST_LOG)[-30:][::-1]
            total = REQUEST_TOTAL
        knowledge = [
            {"layer": "应用层", "title": "HTTP/1.1 REST", "value": f"{total} 次请求",
             "detail": "浏览器用 GET/POST/DELETE 调接口，JSON 承载业务字段，状态码表达结果。"},
            {"layer": "应用层", "title": "SSE 事件流", "value": f"{sse_clients} 条长连接",
             "detail": "text/event-stream 复用一条 HTTP 连接，服务端主动推送 message/presence。"},
            {"layer": "传输层", "title": "TCP 四元组",
             "value": f"{tcp['client_ip']}:{tcp['client_port']} → {tcp['server_ip']}:{tcp['server_port']}",
             "detail": "源 IP/端口 + 目的 IP/端口唯一标识这条连接；握手完成后持续复用。"},
            {"layer": "网络层", "title": "局域网 IP", "value": SERVER_INFO.get("lan_ip") or "127.0.0.1",
             "detail": "同一网段内通过 ARP 找 MAC、通过 IP 路由到服务端，手机与电脑可直接互访。"},
            {"layer": "链路层", "title": "以太网 / Wi-Fi", "value": socket.gethostname(),
             "detail": "帧在交换机/AP 内转发；本机监听 0.0.0.0，所有网卡都能接入。"},
            {"layer": "持久化", "title": "SQLite WAL",
             "value": f"{db_size / 1024:.1f} KB · {journal['journal_mode'] if journal else 'WAL'}",
             "detail": f"{page_count['page_count'] if page_count else 0} 页 × {page_size['page_size'] if page_size else 0} B；写前日志让读写并行。"},
        ]
        return {
            "ok": True,
            "server": {
                "app": APP_NAME,
                "version": APP_VERSION,
                "protocol": PROTOCOL_VERSION,
                "pid": os.getpid(),
                "python": platform.python_version(),
                "machine": platform.machine(),
                "hostname": socket.gethostname(),
                "lan_ip": SERVER_INFO.get("lan_ip") or get_lan_ip(),
                "port": SERVER_INFO.get("port"),
                "discovery_port": DISCOVERY_PORT,
                "access_url": f"http://{SERVER_INFO.get('lan_ip') or get_lan_ip()}:{SERVER_INFO.get('port')}/",
                "started_at": STARTED_ISO,
                "uptime": human_uptime(time.time() - STARTED_AT),
                "threads": threading.active_count(),
                "requests_total": total,
                "sse_clients": sse_clients,
                "online": len(HUB.online_ids()),
                "db_path": DB.path,
                "db_size": db_size,
                "journal_mode": journal["journal_mode"] if journal else "WAL",
            },
            "tcp": tcp,
            "assets": assets,
            "tables": tables,
            "requests": recent,
            "knowledge": knowledge,
            "ai": AI.status(),
        }

    # -- POST API ---------------------------------------------------------
    def _api_post(self, path: str, body: dict):
        if path == "/api/register":
            return self._register(body)
        if path == "/api/login":
            return self._login(body)
        if path == "/api/logout":
            return self._logout()
        if path == "/api/rooms":
            return self._create_room(body)
        if path == "/api/dm":
            return self._create_dm(body)

        if path == "/api/upload":
            user = self._require()
            if not user:
                return
            return self._upload_image(user, body)

        m = re.fullmatch(r"/api/rooms/(\d+)/messages", path)
        if m:
            user = self._require()
            if not user:
                return
            return self._post_message(user, int(m.group(1)), body)

        m = re.fullmatch(r"/api/rooms/(\d+)/typing", path)
        if m:
            user = self._require()
            if not user:
                return
            return self._typing(user, int(m.group(1)))

        m = re.fullmatch(r"/api/rooms/(\d+)/read", path)
        if m:
            user = self._require()
            if not user:
                return
            room_id = int(m.group(1))
            latest = DB.one("SELECT MAX(id) AS m FROM messages WHERE room_id=?", (room_id,))["m"] or 0
            DB.execute(
                "INSERT INTO room_members(room_id,user_id,joined_at,last_read_id) VALUES(?,?,?,?)"
                " ON CONFLICT(room_id,user_id) DO UPDATE SET last_read_id=MAX(last_read_id,excluded.last_read_id)",
                (room_id, user["id"], iso_now(), latest),
            )
            return self._json(200, {"ok": True, "last_read_id": latest})

        if path == "/api/ai/summarize":
            user = self._require()
            if not user:
                return
            return self._ai_action(user, body, "summarize")
        if path == "/api/ai/suggest":
            user = self._require()
            if not user:
                return
            return self._ai_action(user, body, "suggest")
        if path == "/api/ai/ask":
            user = self._require()
            if not user:
                return
            return self._ai_action(user, body, "ask")

        return self._error(404, "接口不存在")

    # -- 账号 -------------------------------------------------------------
    def _register(self, body: dict):
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        nickname = str(body.get("nickname") or "").strip() or username
        if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fa5]{2,20}", username):
            return self._error(400, "用户名需为 2-20 位字母、数字、下划线或中文")
        if len(password) < 6:
            return self._error(400, "密码至少 6 位")
        if len(nickname) > 20:
            return self._error(400, "昵称最多 20 个字符")
        if DB.one("SELECT id FROM users WHERE username=?", (username,)):
            return self._error(409, "该用户名已被注册")
        pwd_hash, salt = hash_password(password)
        uid = DB.execute(
            "INSERT INTO users(username,nickname,pwd_hash,salt,color,is_bot,created_at,last_seen)"
            " VALUES(?,?,?,?,?,0,?,?)",
            (username, nickname, pwd_hash, salt, pick_color(username), iso_now(), iso_now()),
        )
        token = self._new_session(uid)
        user = DB.one("SELECT * FROM users WHERE id=?", (uid,))
        self._after_login(user)
        return self._json(200, {"ok": True, "token": token, "user": user_public(user)})

    def _login(self, body: dict):
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        row = DB.one("SELECT * FROM users WHERE username=?", (username,))
        if not row or not verify_password(password, row["pwd_hash"], row["salt"]):
            return self._error(401, "用户名或密码错误", "bad_credentials")
        token = self._new_session(row["id"])
        DB.execute("UPDATE users SET last_seen=? WHERE id=?", (iso_now(), row["id"]))
        HUB.broadcast("presence", self._presence_payload())
        return self._json(200, {"ok": True, "token": token, "user": user_public(row)})

    def _new_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        DB.execute("DELETE FROM sessions WHERE expires_at<?", (now_ts(),))
        DB.execute(
            "INSERT INTO sessions(token,user_id,created_at,expires_at,ip) VALUES(?,?,?,?,?)",
            (token, user_id, iso_now(), now_ts() + 7 * 86400, self.client_address[0]),
        )
        return token

    def _logout(self):
        token = self._token()
        if token:
            DB.execute("DELETE FROM sessions WHERE token=?", (token,))
        return self._json(200, {"ok": True})

    def _after_login(self, user) -> None:
        # 新用户自动加入所有公共频道，保证历史消息可见
        rooms = DB.all("SELECT id FROM rooms WHERE kind='public'")
        for r in rooms:
            DB.execute(
                "INSERT OR IGNORE INTO room_members(room_id,user_id,joined_at,last_read_id)"
                " VALUES(?,?,?,0)",
                (r["id"], user["id"], iso_now()),
            )

    # -- 房间 -------------------------------------------------------------
    def _room_list(self, user_id: int) -> list:
        rows = DB.all(
            "SELECT r.*, rm.last_read_id,"
            " (SELECT COUNT(*) FROM messages m2 WHERE m2.room_id=r.id) AS msg_count"
            " FROM rooms r LEFT JOIN room_members rm"
            "   ON rm.room_id=r.id AND rm.user_id=?"
            " WHERE r.kind='public' OR r.id IN"
            "   (SELECT room_id FROM room_members WHERE user_id=?)"
            " ORDER BY (r.kind='dm'), r.id",
            (user_id, user_id),
        )
        online = set(HUB.online_ids())
        result = []
        for r in rows:
            item = {
                "id": r["id"],
                "name": r["name"],
                "topic": r["topic"] or "",
                "kind": r["kind"],
                "owner_id": r["owner_id"],
                "msg_count": r["msg_count"],
                "unread": 0,
                "online_count": 0,
                "peer": None,
                "last_message": None,
            }
            if r["kind"] == "dm":
                peer = DB.one(
                    "SELECT u.* FROM room_members rm JOIN users u ON u.id=rm.user_id"
                    " WHERE rm.room_id=? AND rm.user_id!=?",
                    (r["id"], user_id),
                )
                if peer:
                    item["peer"] = {**user_public(peer), "online": peer["id"] in online}
                    item["name"] = peer["nickname"]
                item["online_count"] = 1 if peer and peer["id"] in online else 0
            else:
                members = DB.all(
                    "SELECT user_id FROM room_members WHERE room_id=?", (r["id"],)
                )
                item["online_count"] = sum(1 for m in members if m["user_id"] in online)
            if r["last_read_id"] is not None:
                unread = DB.one(
                    "SELECT COUNT(*) c FROM messages WHERE room_id=? AND id>? AND user_id!=?",
                    (r["id"], r["last_read_id"], user_id),
                )["c"]
                item["unread"] = unread
            last = DB.one(
                "SELECT m.content, m.kind, m.created_at, u.nickname FROM messages m"
                " JOIN users u ON u.id=m.user_id WHERE m.room_id=? ORDER BY m.id DESC LIMIT 1",
                (r["id"],),
            )
            if last:
                item["last_message"] = {
                    "content": "[图片]" if last["kind"] == "image" else last["content"][:60],
                    "kind": last["kind"],
                    "nickname": "AI 助手" if last["kind"] == "ai" else last["nickname"],
                    "created_at": last["created_at"],
                }
            result.append(item)
        return result

    def _create_room(self, body: dict):
        user = self._require()
        if not user:
            return
        name = str(body.get("name") or "").strip()
        topic = str(body.get("topic") or "").strip()[:80]
        if not (2 <= len(name) <= 20):
            return self._error(400, "频道名需为 2-20 个字符")
        if DB.one("SELECT id FROM rooms WHERE kind='public' AND name=?", (name,)):
            return self._error(409, "同名频道已存在")
        room_id = DB.execute(
            "INSERT INTO rooms(name,topic,kind,owner_id,created_at) VALUES(?,?,'public',?,?)",
            (name, topic, user["id"], iso_now()),
        )
        DB.execute(
            "INSERT INTO room_members(room_id,user_id,joined_at,last_read_id) VALUES(?,?,?,0)",
            (room_id, user["id"], iso_now()),
        )
        HUB.broadcast("room_created", {"room": {"id": room_id, "name": name, "topic": topic}})
        return self._json(200, {"ok": True, "room_id": room_id})

    def _create_dm(self, body: dict):
        user = self._require()
        if not user:
            return
        try:
            peer_id = int(body.get("user_id"))
        except (TypeError, ValueError):
            return self._error(400, "请选择私信对象")
        peer = DB.one("SELECT * FROM users WHERE id=? AND is_bot=0", (peer_id,))
        if not peer:
            return self._error(404, "用户不存在")
        if peer_id == user["id"]:
            return self._error(400, "不能和自己私信")
        a, b = sorted((user["id"], peer_id))
        key = f"{a}:{b}"
        room = DB.one("SELECT * FROM rooms WHERE dm_key=?", (key,))
        if not room:
            room_id = DB.execute(
                "INSERT INTO rooms(name,topic,kind,dm_key,owner_id,created_at)"
                " VALUES(NULL,'','dm',?,?,?)",
                (key, user["id"], iso_now()),
            )
            DB.executemany(
                "INSERT OR IGNORE INTO room_members(room_id,user_id,joined_at,last_read_id)"
                " VALUES(?,?,?,0)",
                [(room_id, a, iso_now()), (room_id, b, iso_now())],
            )
        else:
            room_id = room["id"]
        return self._json(200, {"ok": True, "room_id": room_id})

    def _room_audience(self, room_id: int):
        room = DB.one("SELECT * FROM rooms WHERE id=?", (room_id,))
        if not room:
            return []
        if room["kind"] == "public":
            return None  # 所有在线用户
        return [r["user_id"] for r in DB.all(
            "SELECT user_id FROM room_members WHERE room_id=?", (room_id,))]

    def _can_access(self, room, user_id: int) -> bool:
        if room["kind"] == "public":
            return True
        return DB.one(
            "SELECT 1 FROM room_members WHERE room_id=? AND user_id=?",
            (room["id"], user_id),
        ) is not None

    # -- 消息 -------------------------------------------------------------
    def _message_payload(self, row) -> dict:
        return {
            "id": row["id"],
            "room_id": row["room_id"],
            "kind": row["kind"],
            "content": row["content"],
            "created_at": row["created_at"],
            "client_id": row["client_id"],
            "user": {
                "id": row["user_id"],
                "nickname": row["nickname"],
                "color": row["color"],
                "is_bot": bool(row["is_bot"]),
            },
        }

    def _messages(self, user, room_id: int):
        room = DB.one("SELECT * FROM rooms WHERE id=?", (room_id,))
        if not room:
            return self._error(404, "房间不存在")
        if not self._can_access(room, user["id"]):
            return self._error(403, "你不在这个会话中")
        qs = parse_qs(urlparse(self.path).query)
        try:
            before = int((qs.get("before") or ["0"])[0])
            limit = min(max(int((qs.get("limit") or ["50"])[0]), 1), 100)
        except ValueError:
            before, limit = 0, 50
        if before > 0:
            rows = DB.all(
                "SELECT m.*, u.nickname, u.color, u.is_bot FROM messages m"
                " JOIN users u ON u.id=m.user_id"
                " WHERE m.room_id=? AND m.id<? ORDER BY m.id DESC LIMIT ?",
                (room_id, before, limit),
            )
        else:
            rows = DB.all(
                "SELECT m.*, u.nickname, u.color, u.is_bot FROM messages m"
                " JOIN users u ON u.id=m.user_id"
                " WHERE m.room_id=? ORDER BY m.id DESC LIMIT ?",
                (room_id, limit),
            )
        rows = list(reversed(rows))
        # 标记已读：把 last_read_id 推到本房间最新一条
        latest = DB.one(
            "SELECT MAX(id) AS m FROM messages WHERE room_id=?", (room_id,)
        )["m"] or 0
        DB.execute(
            "INSERT INTO room_members(room_id,user_id,joined_at,last_read_id) VALUES(?,?,?,?)"
            " ON CONFLICT(room_id,user_id) DO UPDATE SET last_read_id=MAX(last_read_id,excluded.last_read_id)",
            (room_id, user["id"], iso_now(), latest),
        )
        return self._json(200, {
            "ok": True,
            "room": {
                "id": room["id"], "name": room["name"], "topic": room["topic"],
                "kind": room["kind"],
            },
            "messages": [self._message_payload(r) for r in rows],
            "has_more": len(rows) == limit,
        })

    def _upload_image(self, user, body: dict):
        """接收 base64 图片，按文件头校验后写入 data/uploads，返回站内 URL。"""
        if not allow_rate(f"upload:{user['id']}", 10, 60):
            return self._error(429, "上传太频繁了，请稍后再试")
        raw = str(body.get("data") or "").strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        raw = re.sub(r"\s+", "", raw)
        if not raw:
            return self._error(400, "图片内容为空")
        try:
            blob = base64.b64decode(raw, validate=True)
        except (ValueError, TypeError):
            return self._error(400, "图片编码无效")
        if not blob:
            return self._error(400, "图片内容为空")
        if len(blob) > MAX_IMAGE_BYTES:
            return self._error(413, "图片不能超过 5 MB")
        kind = sniff_image(blob)
        if not kind:
            return self._error(400, "只支持 PNG / JPG / GIF / WebP 图片")
        mime, ext = kind
        name = secrets.token_hex(12) + ext
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        with open(os.path.join(UPLOADS_DIR, name), "wb") as f:
            f.write(blob)
        return self._json(200, {
            "ok": True,
            "url": "/uploads/" + name,
            "mime": mime,
            "size": len(blob),
        })

    def _post_message(self, user, room_id: int, body: dict):
        room = DB.one("SELECT * FROM rooms WHERE id=?", (room_id,))
        if not room:
            return self._error(404, "房间不存在")
        if not self._can_access(room, user["id"]):
            return self._error(403, "你不在这个会话中")
        content = str(body.get("content") or "").strip()
        kind = "image" if body.get("kind") == "image" else "text"
        if kind == "image":
            # 只允许引用本服务端 /api/upload 生成的文件，防止外链和路径穿越。
            if not is_upload_url(content):
                return self._error(400, "图片地址无效，请重新上传")
            name = content[len("/uploads/"):]
            if not os.path.isfile(os.path.join(UPLOADS_DIR, name)):
                return self._error(404, "图片不存在，请重新上传")
        else:
            if not content:
                return self._error(400, "消息不能为空")
            if len(content) > 2000:
                return self._error(400, "消息最多 2000 个字符")
        if not allow_rate(f"msg:{user['id']}", 20, 10):
            return self._error(429, "发送太快了，请稍后再试")
        client_id = str(body.get("client_id") or "")[:64]
        DB.execute(
            "INSERT INTO room_members(room_id,user_id,joined_at,last_read_id)"
            " VALUES(?,?,?,0) ON CONFLICT(room_id,user_id) DO NOTHING",
            (room_id, user["id"], iso_now()),
        )
        msg_id = DB.execute(
            "INSERT INTO messages(room_id,user_id,kind,content,client_id,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (room_id, user["id"], kind, content, client_id, iso_now()),
        )
        row = DB.one(
            "SELECT m.*, u.nickname, u.color, u.is_bot FROM messages m"
            " JOIN users u ON u.id=m.user_id WHERE m.id=?",
            (msg_id,),
        )
        payload = self._message_payload(row)
        HUB.broadcast("message", {"message": payload}, self._room_audience(room_id))
        # 输入框里 @AI / @助手 时触发机器人回复
        if re.search(r"@(AI|ai|助手|小助手)", content):
            question = re.sub(r"@(AI|ai|助手|小助手)", "", content).strip()
            threading.Thread(
                target=self._bot_reply, args=(room_id, question, user["nickname"]),
                daemon=True,
            ).start()
        return self._json(200, {"ok": True, "message": payload})

    def _bot_reply(self, room_id: int, question: str, from_nick: str):
        bot = DB.one("SELECT * FROM users WHERE is_bot=1")
        if not bot:
            return
        audience = self._room_audience(room_id)
        HUB.broadcast("ai_status", {
            "room_id": room_id, "state": "thinking", "nickname": from_nick,
        }, audience)
        answer = AI.group_reply(room_id, question or "请介绍一下你能做什么")
        msg_id = DB.execute(
            "INSERT INTO messages(room_id,user_id,kind,content,created_at)"
            " VALUES(?,?,'ai',?,?)",
            (room_id, bot["id"], answer, iso_now()),
        )
        row = DB.one(
            "SELECT m.*, u.nickname, u.color, u.is_bot FROM messages m"
            " JOIN users u ON u.id=m.user_id WHERE m.id=?",
            (msg_id,),
        )
        HUB.broadcast("message", {"message": self._message_payload(row)}, audience)
        HUB.broadcast("ai_status", {"room_id": room_id, "state": "done"}, audience)

    def _typing(self, user, room_id: int):
        room = DB.one("SELECT * FROM rooms WHERE id=?", (room_id,))
        if not room or not self._can_access(room, user["id"]):
            return self._json(200, {"ok": True})
        if not allow_rate(f"typing:{user['id']}", 6, 5):
            return self._json(200, {"ok": True, "throttled": True})
        audience = self._room_audience(room_id)
        HUB.broadcast("typing", {
            "room_id": room_id,
            "user": user_public(user),
        }, audience)
        return self._json(200, {"ok": True})

    # -- AI ---------------------------------------------------------------
    def _ai_action(self, user, body: dict, action: str):
        try:
            room_id = int(body.get("room_id"))
        except (TypeError, ValueError):
            return self._error(400, "缺少 room_id")
        room = DB.one("SELECT * FROM rooms WHERE id=?", (room_id,))
        if not room or not self._can_access(room, user["id"]):
            return self._error(403, "没有该房间的访问权限")
        if not allow_rate(f"ai:{user['id']}", 10, 30):
            return self._error(429, "AI 请求太频繁，请稍后再试")
        if not AI.enabled:
            return self._error(503, "AI 功能未启用")
        if action == "summarize":
            result = AI.summarize(user["id"], room_id)
        elif action == "suggest":
            result = AI.suggest(user["id"], room_id)
        else:
            question = str(body.get("question") or "")
            result = AI.answer(user["id"], room_id, question)
        result["ok"] = True
        result["mode"] = AI.status()
        return self._json(200, result)

    # -- SSE --------------------------------------------------------------
    def _sse_write(self, event: str, data: dict, event_id: str | None = None):
        lines = []
        if event_id:
            lines.append(f"id: {event_id}")
        lines.append(f"event: {event}")
        payload = json.dumps(data, ensure_ascii=False)
        lines.append(f"data: {payload}")
        lines.append("")
        lines.append("")
        self.wfile.write("\n".join(lines).encode("utf-8"))
        self.wfile.flush()

    def _sse(self, user):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self._log_request(200, 0)
        self.close_connection = True
        q = HUB.add(user["id"])
        try:
            self._sse_write("ready", {
                "user": user_public(user),
                "server": {
                    **SERVER_INFO,
                    "port": SERVER_INFO["port"],
                    "ai": AI.status(),
                },
                "online": HUB.online_ids(),
            })
            HUB.broadcast("presence", self._presence_payload())
            while True:
                try:
                    event, data = q.get(timeout=8)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                self._sse_write(event, data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            HUB.remove(user["id"], q)
            try:
                HUB.broadcast("presence", self._presence_payload())
            except Exception:
                pass

    def _presence_payload(self) -> dict:
        ids = HUB.online_ids()
        users = []
        if ids:
            marks = ",".join("?" for _ in ids)
            rows = DB.all(
                f"SELECT id,username,nickname,color,is_bot FROM users WHERE id IN ({marks})", ids
            )
            users = [user_public(r) for r in rows]
        return {"online": users, "count": len(users)}


# ----------------------------------------------------------------------------
# 简易限流（单进程内存计数，够课堂使用）
# ----------------------------------------------------------------------------
_rate_lock = threading.Lock()
_rate_state: dict[str, tuple[float, int]] = {}


def allow_rate(key: str, limit: int, window: int) -> bool:
    now = time.time()
    with _rate_lock:
        start, count = _rate_state.get(key, (now, 0))
        if now - start > window:
            _rate_state[key] = (now, 1)
            return True
        if count >= limit:
            return False
        _rate_state[key] = (start, count + 1)
        return True


# ----------------------------------------------------------------------------
# 服务器启动
# ----------------------------------------------------------------------------
class ChatHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 下 SO_REUSEADDR 会让第二个进程也绑定成功，造成“两个服务端抢 8080”；
    # 关闭复用后，重复启动会明确报端口占用，而不是悄悄起一个旧配置的进程。
    allow_reuse_address = False
    request_queue_size = 128


def start_discovery(port: int, lan_ip: str) -> None:
    """UDP 广播应答：其他电脑上的“加入聊天室”脚本据此自动找到本机 IP 与端口。"""

    def serve():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", DISCOVERY_PORT))
        except OSError as exc:
            print(f"[发现服务] UDP {DISCOVERY_PORT} 绑定失败（{exc}），可手动输入地址加入。")
            sock.close()
            return
        sock.settimeout(1.0)
        print(f"[发现服务] UDP {DISCOVERY_PORT} 已开启，局域网内可自动发现本机。")
        while True:
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.strip() != DISCOVERY_MAGIC.encode("ascii"):
                continue
            reply = {
                "app": APP_NAME,
                "version": APP_VERSION,
                "protocol": PROTOCOL_VERSION,
                "hostname": socket.gethostname(),
                "lan_ip": lan_ip,
                "port": port,
                "access_url": f"http://{lan_ip}:{port}/",
            }
            try:
                sock.sendto(json.dumps(reply, ensure_ascii=False).encode("utf-8"), addr)
            except OSError:
                pass

    threading.Thread(target=serve, name="linktalk-discovery", daemon=True).start()


def write_server_info(port: int, lan_ip: str, db_path: str) -> None:
    """写一份本机连接信息，便于排障与同机脚本兜底。"""
    info = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "hostname": socket.gethostname(),
        "lan_ip": lan_ip,
        "port": port,
        "discovery_port": DISCOVERY_PORT,
        "access_url": f"http://{lan_ip}:{port}/",
        "local_url": f"http://127.0.0.1:{port}/",
        "db_path": db_path,
        "started_at": STARTED_ISO,
    }
    try:
        with open(os.path.join(DATA_DIR, "server_info.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def banner(port: int, lan_ip: str, db_path: str) -> None:
    line = "═" * 64
    mode = AI.mode_label()
    print(line)
    print(f"  {APP_NAME} 局域网聊天室 · 全栈版  v{APP_VERSION}")
    print(line)
    print(f"  本机访问   http://127.0.0.1:{port}")
    print(f"  局域网访问 http://{lan_ip}:{port}")
    print(f"  监听地址   0.0.0.0:{port}   （HTTP/1.1 + SSE 实时推送）")
    print(f"  自动发现   UDP {DISCOVERY_PORT}   （其他电脑双击“加入聊天室.bat”即可）")
    print(f"  数据文件   {db_path}")
    print(f"  AI 模式    {mode}")
    print(f"  演示账号   demo / demo123    lisi / demo123    wangwu / demo123")
    print(line)
    print("  按 Ctrl+C 停止服务\n")


def main(argv=None) -> int:
    global DB, AI
    parser = argparse.ArgumentParser(description=f"{APP_NAME} 局域网聊天室服务端")
    parser.add_argument("--host", default=None, help="监听地址，默认 0.0.0.0")
    parser.add_argument("--port", type=int, default=None, help="指定端口，默认自动顺延")
    parser.add_argument("--db", default=None, help="SQLite 数据库路径")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--reset", action="store_true", help="清空数据库后重新初始化（谨慎）")
    args = parser.parse_args(argv)

    host = args.host or CFG["server"].get("host", "0.0.0.0")
    db_path = args.db or os.path.join(DATA_DIR, "linktalk.db")
    if args.reset and os.path.exists(db_path):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(db_path + suffix)
            except OSError:
                pass
        print("[初始化] 已清空旧数据库")

    DB = Database(db_path)
    seed_database(DB, CFG)
    AI = AIService(DB, CFG)
    SERVER_INFO["lan_ip"] = get_lan_ip()

    ports = [args.port] if args.port else list(CFG["server"].get("ports") or [8080])
    httpd = None
    last_err = None
    for port in ports:
        try:
            httpd = ChatHTTPServer((host, port), Handler)
            SERVER_INFO["port"] = port
            break
        except OSError as exc:
            last_err = exc
            print(f"[启动] 端口 {port} 不可用（{exc}），尝试下一个…")
    if httpd is None:
        print(f"[启动失败] 候选端口 {ports} 全部不可用：{last_err}")
        print("请关闭占用端口的程序，或用 --port 指定其他端口。")
        return 1

    SERVER_INFO["port"] = httpd.server_address[1]
    SERVER_INFO["lan_ip"] = get_lan_ip()
    write_server_info(SERVER_INFO["port"], SERVER_INFO["lan_ip"], db_path)
    start_discovery(SERVER_INFO["port"], SERVER_INFO["lan_ip"])
    banner(SERVER_INFO["port"], SERVER_INFO["lan_ip"], db_path)

    if CFG["server"].get("auto_open_browser", True) and not args.no_browser:
        def open_browser():
            time.sleep(0.8)
            try:
                webbrowser.open(f"http://127.0.0.1:{SERVER_INFO['port']}/")
            except Exception:
                pass
        threading.Thread(target=open_browser, daemon=True).start()

    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n[停止] 正在关闭服务…")
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
        DB.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinkTalk 数据库查看器
=====================
只读打开 data/linktalk.db，做两件事：

1. 在命令行打印 6 张表的表结构、行数和样本数据；
2. 生成 02_文档/数据库查看报告.html，双击即可用浏览器查看。

不修改数据库，不依赖第三方库。
"""

from __future__ import annotations

import html
import os
import sqlite3
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "data", "linktalk.db")
OUT_DIR = os.path.join(os.path.dirname(APP_DIR), "02_文档")
OUT_HTML = os.path.join(OUT_DIR, "数据库查看报告.html")

TABLES = ["users", "rooms", "room_members", "messages", "sessions", "ai_logs"]
SECRET_COLUMNS = {"pwd_hash", "salt", "token"}


def mask(column: str, value):
    if value is None:
        return ""
    text = str(value)
    if column in SECRET_COLUMNS:
        return text[:8] + "…" if len(text) > 8 else "******"
    return text


def connect_readonly() -> sqlite3.Connection:
    if not os.path.exists(DB_PATH):
        raise SystemExit(f"找不到数据库：{DB_PATH}\n请先启动一次服务端，让系统自动建库。")
    uri = "file:" + DB_PATH.replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    return conn


def table_info(conn: sqlite3.Connection, table: str, limit: int = 8):
    columns = []
    for row in conn.execute(f'PRAGMA table_info("{table}")'):
        columns.append({
            "name": row["name"],
            "type": row["type"] or "-",
            "pk": bool(row["pk"]),
            "notnull": bool(row["notnull"]),
        })
    count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    sample = conn.execute(f'SELECT * FROM "{table}" LIMIT {int(limit)}').fetchall()
    return columns, count, sample


def print_console(conn: sqlite3.Connection, limit: int = 8):
    print("=" * 70)
    print("  LinkTalk 本地 SQLite 数据库")
    print("=" * 70)
    print(f"  文件：{DB_PATH}")
    print(f"  大小：{os.path.getsize(DB_PATH) / 1024:.1f} KB")
    print()
    for table in TABLES:
        columns, count, sample = table_info(conn, table, limit)
        print(f"[{table}]  共 {count} 行")
        print("  字段：" + "、".join(f"{c['name']}({c['type']})" for c in columns))
        if sample:
            names = [c["name"] for c in columns]
            for row in sample[:3]:
                pairs = [f"{n}={mask(n, row[n])}" for n in names]
                print("  样本：" + " | ".join(pairs))
            if count > 3:
                print(f"  …… 终端只显示 3 行；完整数据请打开 HTML 报告，或用 --full 导出全部。")
        print()


def build_html(conn: sqlite3.Connection, limit: int = 8) -> str:
    generated = time.strftime("%Y-%m-%d %H:%M:%S")
    total_rows = 0
    sections = []

    for table in TABLES:
        columns, count, sample = table_info(conn, table, limit)
        total_rows += count
        col_rows = "".join(
            f"<tr><td>{html.escape(c['name'])}</td><td>{html.escape(c['type'])}</td>"
            f"<td>{'是' if c['pk'] else ''}</td><td>{'NOT NULL' if c['notnull'] else ''}</td></tr>"
            for c in columns
        )
        names = [c["name"] for c in columns]
        data_rows = []
        for row in sample:
            cells = "".join(
                f"<td>{html.escape(mask(n, row[n]))}</td>" for n in names
            )
            data_rows.append(f"<tr>{cells}</tr>")
        if not data_rows:
            data_rows.append(f'<tr><td colspan="{len(names)}" class="empty">暂无数据</td></tr>')

        sections.append(f"""
        <section class="card">
          <div class="card-head">
            <h2>{html.escape(table)}</h2>
            <span class="count">{count} 行</span>
          </div>
          <h3>表结构</h3>
          <table class="schema">
            <thead><tr><th>字段</th><th>类型</th><th>主键</th><th>约束</th></tr></thead>
            <tbody>{col_rows}</tbody>
          </table>
          <h3>{'全部数据' if len(sample) >= count else f'样本数据（共 {count} 行，展示前 {len(sample)} 行）'}</h3>
          <div class="scroll">
            <table class="data">
              <thead><tr>{''.join(f'<th>{html.escape(n)}</th>' for n in names)}</tr></thead>
              <tbody>{''.join(data_rows)}</tbody>
            </table>
          </div>
        </section>""")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LinkTalk 数据库查看报告</title>
<style>
  :root {{ --brand:#4f6bff; --ink:#182033; --muted:#6b7488; --line:#e3e8f2; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:#f4f6fb; color:var(--ink);
         font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  header {{ background:linear-gradient(120deg,#13204a,#2a3f86); color:#fff; padding:34px 42px; }}
  header h1 {{ margin:0 0 8px; font-size:28px; }}
  header p {{ margin:4px 0; color:#c9d4ff; font-size:14px; }}
  .stats {{ display:flex; gap:14px; margin-top:18px; flex-wrap:wrap; }}
  .stat {{ background:rgba(255,255,255,.12); border:1px solid rgba(255,255,255,.2);
           border-radius:12px; padding:10px 16px; min-width:120px; }}
  .stat b {{ display:block; font-size:22px; }}
  .stat span {{ font-size:12px; color:#c9d4ff; }}
  main {{ max-width:1180px; margin:26px auto 50px; padding:0 20px; }}
  .card {{ background:#fff; border:1px solid var(--line); border-radius:16px;
           padding:22px 24px; margin-bottom:20px; box-shadow:0 6px 22px rgba(20,35,80,.05); }}
  .card-head {{ display:flex; align-items:center; justify-content:space-between; }}
  .card-head h2 {{ margin:0; font-size:20px; color:#243b8f; }}
  .count {{ background:#eef2ff; color:#3b55c6; border-radius:999px; padding:4px 12px; font-size:13px; }}
  h3 {{ margin:20px 0 10px; font-size:14px; color:var(--muted); font-weight:600; }}
  table {{ border-collapse:collapse; width:100%; font-size:13px; }}
  th, td {{ border:1px solid var(--line); padding:8px 10px; text-align:left; vertical-align:top; }}
  th {{ background:#f0f4ff; color:#33406b; font-weight:600; white-space:nowrap; }}
  tr:nth-child(even) td {{ background:#fafbff; }}
  .scroll {{ overflow-x:auto; }}
  .data td {{ max-width:360px; word-break:break-word; }}
  .empty {{ text-align:center; color:var(--muted); }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding:10px 0 30px; }}
</style>
</head>
<body>
<header>
  <h1>LinkTalk 数据库查看报告</h1>
  <p>SQLite 单文件数据库 · 只读导出，不会修改任何数据</p>
  <p>文件：{html.escape(DB_PATH)}</p>
  <div class="stats">
    <div class="stat"><b>6</b><span>张表</span></div>
    <div class="stat"><b>{total_rows}</b><span>总行数</span></div>
    <div class="stat"><b>{os.path.getsize(DB_PATH) / 1024:.1f} KB</b><span>文件大小</span></div>
    <div class="stat"><b>{generated}</b><span>生成时间</span></div>
  </div>
</header>
<main>
{''.join(sections)}
</main>
<footer>由 01_系统源码/db_view.py 生成 · 密码哈希、盐和登录令牌已脱敏</footer>
</body>
</html>"""


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="LinkTalk 数据库查看器")
    parser.add_argument("--full", action="store_true", help="HTML 报告导出全部行（默认只展示前 8 行样本）")
    args = parser.parse_args()
    limit = 1_000_000 if args.full else 8

    conn = connect_readonly()
    try:
        print_console(conn, limit)
        html_text = build_html(conn, limit)
    finally:
        conn.close()

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html_text)
    print("=" * 70)
    print(f"  HTML 报告已生成：{OUT_HTML}")
    print("  双击该文件即可用浏览器查看；需要全部行请运行 python db_view.py --full。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())

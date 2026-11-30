# LinkTalk · 局域网聊天室（全栈版 v2.1 · 图片消息版）

> 计算机网络课程设计 · 班级 F240117
>
> 浏览器客户端 + Python 标准库服务端 + SQLite + SSE 实时推送 + 可降级的 AI 助手。

LinkTalk 是一个**零第三方依赖、离线可跑**的局域网聊天室。它把 TCP/UDP、HTTP、SSE、SQLite 与 AI 调用都做成屏幕上可观察的现象：打开「系统透视」，能同时看到 HTTP 请求流水、TCP 四元组、SSE 长连接和六张数据库表的真实数据。

![系统透视](05_演示截图/07_系统透视.png)

## 功能

- **浏览器即客户端**：同一 Wi-Fi 下手机、电脑打开网址即可加入，无需安装客户端。
- **多频道 + 私信**：公共频道、仅双方可见的私信、未读计数、历史消息与已读位置。
- **文字 + 图片消息**：图片按钮、拖拽、Ctrl+V 粘贴；服务端按文件头校验 PNG/JPEG/GIF/WebP，5 MB 上限，点击图片可放大；侧栏显示「[图片]」。
- **SSE 实时推送**：消息、在线状态、正在输入、AI 思考状态即时到达；断线自动重连。
- **AI 助手**：兼容 OpenAI 接口（默认 DeepSeek `deepseek-chat`），支持频道总结、回复建议、课程问答；没有 Key 或调用失败时自动回退本地规则引擎。修改 `config.json` 后下一次调用自动生效，无需重启。
- **UDP 自动发现**：另一台电脑双击「加入聊天室.bat」，自动广播寻找服务端，无需手工输入 IP。
- **系统透视**：实时展示请求流水、TCP 四元组、SSE 连接、静态资源、六张表结构与样本、六条课程知识点。
- **48 项自动化测试**：`selftest.py` 自动起服务、独立数据库、跑完自动清理。

## 快速开始

环境：Python 3.10+，无需安装任何第三方库。

1. 把 `01_系统源码/config.example.json` 复制为 `01_系统源码/config.json`（不复制也能离线运行，AI 会走本地规则引擎）。
2. 双击 `01_系统源码/启动服务端.bat`（会自动找 Python、校验版本并打开浏览器）。
3. 登录演示账号：`demo / demo123`，或点击「一键登录」。
4. 同一局域网的另一个电脑双击 `01_系统源码/加入聊天室.bat`，会通过 UDP 47820 自动发现服务端并打开浏览器。
5. 启动失败时双击 `01_系统源码/启动诊断.bat`，逐项检查 Python、配置、端口与防火墙。

| 演示账号 | 密码 | 昵称 |
| --- | --- | --- |
| demo | demo123 | 张同学 |
| lisi | demo123 | 李同学 |
| wangwu | demo123 | 王同学 |

首次启动会自动创建 `data/linktalk.db` 并写入演示账号与三个频道，不需要手动建库。

## 目录

```
LinkTalk/
├── 00_使用说明.txt
├── 01_系统源码/          server.py · selftest.py · join.py · db_view.py · web/ · 启动脚本
├── 02_文档/              README、部署、测试、接口、答辩讲稿、演示流程
├── 03_演讲PPT/           16 页答辩 PPT
├── 04_课程报告/          课程设计报告 v2.1（13 页）
└── 05_演示截图/          8 张 1440×900 实机截图
```

## AI 配置

复制配置模板后填写自己的 Key：

```bash
cp 01_系统源码/config.example.json 01_系统源码/config.json
```

```json
{
  "ai": {
    "enabled": true,
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "sk-你的Key",
    "model": "deepseek-chat"
  }
}
```

不填 `api_key` 也能完整演示，服务端会使用本地规则引擎，并在界面上标注「本地规则引擎」。

> 安全提示：`config.json` 已被 `.gitignore` 忽略，真实 Key 只保存在本机；仓库里只有 `config.example.json`，`api_key` 为空。不要把真实 Key 提交到 Git。

## 为什么仓库里没有 `config.json`

`config.json` 里保存的是本机私密配置，其中 `ai.api_key` 是真实调用密钥。公开仓库一旦跟踪这个文件，Key 就会随提交进入 Git 历史；即使后来删除文件，历史记录里仍然可以翻到，很难彻底清理。

因此仓库采用“模板 + 忽略”的方式：

- 仓库只提交 `01_系统源码/config.example.json`，其中 `api_key` 留空；
- `.gitignore` 忽略 `01_系统源码/config.json`，本机的真实 Key 不会被 `git status` 看到，也不会被误提交；
- 使用者第一次运行时复制模板并按需填写自己的 Key；
- 如果某个 Key 曾经被提交过，应当立即到模型平台控制台轮换，并重写 Git 历史，而不是只删文件。

这也是当前仓库历史里看不到真实 Key 的原因。

## 测试

```bash
cd 01_系统源码
python selftest.py
```

当前结果：**通过 48 项，失败 0 项**（10 组）。覆盖健康检查、注册登录、频道与消息、私信越权、AI 三种能力、SSE 推送、删除权限、系统透视与数据库可视化、图片消息、退出登录。

## 图片消息接口

```http
POST /api/upload
Authorization: Bearer <token>
Content-Type: application/json

{"data":"data:image/png;base64,...","mime":"image/png","name":"demo.png"}
```

返回 `{"ok":true,"url":"/uploads/<24位hex>.png","mime":"image/png","size":12345}`，再把 `url` 作为 `content`、`kind:"image"` 发送到 `/api/rooms/{id}/messages`。

## 技术栈

- 服务端：Python 3.12+ 标准库 `http.server.ThreadingHTTPServer`、`sqlite3`、`threading`、`urllib`、`socket`
- 前端：原生 HTML / CSS / JavaScript，无构建、无 CDN、无框架
- 实时：HTTP/1.1 + Server-Sent Events（SSE）
- 存储：SQLite 单文件（WAL 模式）
- AI：OpenAI 兼容接口（默认 DeepSeek），失败自动回退本地规则引擎

## 文档

- [使用说明](00_使用说明.txt)
- [部署与运行](02_文档/02_部署与运行.md)
- [测试说明](02_文档/03_测试说明.md)
- [接口与数据库设计](02_文档/04_接口与数据库设计.md)
- [答辩讲稿](02_文档/05_答辩讲稿.md)
- [演示流程](02_文档/06_演示流程.md)

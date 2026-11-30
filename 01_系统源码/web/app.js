/* ==========================================================================
   LinkTalk · 局域网聊天室  前端逻辑
   - 原生 JavaScript，无任何第三方依赖
   - 认证：Bearer Token（localStorage）
   - 实时：EventSource / SSE
   ========================================================================== */
(function () {
  "use strict";

  /* ------------------------------ 基础工具 ------------------------------ */
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const LS_TOKEN = "linktalk.token";
  const LS_ROOM = "linktalk.room";

  const state = {
    token: localStorage.getItem(LS_TOKEN) || "",
    user: null,
    server: null,
    rooms: [],
    roomId: Number(localStorage.getItem(LS_ROOM)) || null,
    messages: [],
    users: [],
    online: new Map(),          // id -> user
    typing: new Map(),          // id -> { name, timer }
    aiThinking: 0,              // 截止时间戳
    es: null,
    eventCount: 0,
    rtt: null,
    pingTimer: null,
    statsTimer: null,
    roomSeq: 0,
    authTab: "login",
    sendLock: false,
    pendingImage: null,          // { file, url }
    lastTypingSent: 0,
    emojiOpen: false,
    visualTimer: null,
    visualBusy: false,
    visualTable: null,
    visualData: null,
  };

  const EMOJIS = [
    "😀", "😄", "😁", "😊", "🙂", "😉", "😍", "🤔",
    "😂", "😅", "😭", "😴", "👍", "👏", "🙏", "💪",
    "🎉", "🔥", "✨", "💡", "❤️", "🚀", "📚", "☕",
    "✅", "❌", "👀", "🤝", "🌐", "💻", "🛠️", "📌",
  ];

  /* ------------------------------ 小函数 ------------------------------ */
  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /** 行内格式：`code`、**粗体**、链接 */
  function inlineFormat(raw) {
    let s = escapeHtml(raw);
    s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(https?:\/\/[^\s<]+)/g, function (url) {
      return '<a href="' + url + '" target="_blank" rel="noopener">' + url + "</a>";
    });
    return s;
  }

  /** 聊天消息：保留换行 */
  function formatMessage(raw) {
    return inlineFormat(raw).replace(/\n/g, "<br>");
  }

  /** AI 输出：段落 + 列表 */
  function formatBlock(raw) {
    const lines = String(raw == null ? "" : raw).split(/\r?\n/);
    let html = "";
    let inList = false;
    lines.forEach(function (line) {
      const t = line.trim();
      const isItem = /^([-*•]|\d+[.、])\s+/.test(t);
      if (isItem) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += "<li>" + inlineFormat(t.replace(/^([-*•]|\d+[.、])\s+/, "")) + "</li>";
        return;
      }
      if (inList) { html += "</ul>"; inList = false; }
      if (!t) return;
      const boldOnly = /^\*\*([^*]+)\*\*$/.exec(t);
      if (boldOnly) html += "<p><strong>" + escapeHtml(boldOnly[1]) + "</strong></p>";
      else html += "<p>" + inlineFormat(t) + "</p>";
    });
    if (inList) html += "</ul>";
    return html || '<p class="muted">（没有内容）</p>';
  }

  function pad(n) { return String(n).padStart(2, "0"); }

  function fmtTime(iso) {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function dayKey(iso) {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "?";
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function dayLabel(iso) {
    const d = new Date(iso);
    const today = new Date();
    const key = dayKey(iso);
    const tKey = today.getFullYear() + "-" + pad(today.getMonth() + 1) + "-" + pad(today.getDate());
    const y = new Date(today.getTime() - 86400000);
    const yKey = y.getFullYear() + "-" + pad(y.getMonth() + 1) + "-" + pad(y.getDate());
    if (key === tKey) return "今天";
    if (key === yKey) return "昨天";
    return d.getFullYear() + " 年 " + (d.getMonth() + 1) + " 月 " + d.getDate() + " 日";
  }

  function initials(name) {
    const s = String(name || "?").trim();
    if (!s) return "?";
    return s.slice(0, 1).toUpperCase();
  }

  function avatarHtml(user, cls) {
    const color = user && user.color ? user.color : "";
    const style = color ? ' style="background:' + escapeHtml(color) + '"' : "";
    return '<span class="avatar ' + (cls || "") + '"' + style + ">" +
      escapeHtml(initials(user && user.nickname)) + "</span>";
  }

  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "c-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  function debounce(fn, wait) {
    let t = null;
    return function () {
      const args = arguments, self = this;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(self, args); }, wait);
    };
  }

  function showError(sel, msg) {
    const el = $(sel);
    if (!el) return;
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function setBusy(btn, busy, text) {
    if (!btn) return;
    if (busy) {
      btn.dataset.label = btn.textContent;
      btn.disabled = true;
      btn.textContent = text || "请稍候…";
    } else {
      btn.disabled = false;
      btn.textContent = btn.dataset.label || btn.textContent;
    }
  }

  function toast(msg, type) {
    const wrap = $("#toast-wrap");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast" + (type ? " " + type : "");
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () { el.remove(); }, 220);
    }, 2600);
  }

  /* ------------------------------ API 封装 ------------------------------ */
  async function api(path, opts) {
    opts = opts || {};
    const headers = {};
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    const useAuth = opts.auth !== false;
    if (useAuth && state.token) headers["Authorization"] = "Bearer " + state.token;

    let res;
    try {
      res = await fetch(path, {
        method: opts.method || "GET",
        headers: headers,
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
        cache: "no-store",
      });
    } catch (err) {
      throw new Error("无法连接服务端，请确认服务仍在运行");
    }

    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch (e) { data = null; }
    }
    if (!res.ok || (data && data.ok === false)) {
      const message = (data && (data.error || data.message)) || ("请求失败（HTTP " + res.status + "）");
      const error = new Error(message);
      error.status = res.status;
      if (res.status === 401 && useAuth) {
        forceLogout("登录已过期，请重新登录");
      }
      throw error;
    }
    return data || {};
  }

  /* ------------------------------ 会话管理 ------------------------------ */
  function saveToken(token) {
    state.token = token || "";
    if (token) localStorage.setItem(LS_TOKEN, token);
    else localStorage.removeItem(LS_TOKEN);
  }

  function clearSession() {
    stopRealtime();
    closeVisual();
    closeImageView();
    clearPendingImage();
    saveToken("");
    state.user = null;
    state.server = null;
    state.rooms = [];
    state.messages = [];
    state.roomId = null;
    state.users = [];
    state.online.clear();
    localStorage.removeItem(LS_ROOM);
  }

  function forceLogout(message) {
    if (!state.token && !state.user) return;
    clearSession();
    showAuth();
    if (message) toast(message, "error");
  }

  function showAuth() {
    $("#app-view").hidden = true;
    $("#auth-view").hidden = false;
    document.title = "LinkTalk · 局域网聊天室";
    setTimeout(function () {
      const input = $("#login-username");
      if (input) input.focus();
    }, 60);
  }

  function showApp() {
    $("#auth-view").hidden = true;
    $("#app-view").hidden = false;
  }

  /* ------------------------------ 登录页 ------------------------------ */
  function switchAuthTab(tab) {
    state.authTab = tab;
    $$("[data-auth-tab]").forEach(function (b) {
      b.classList.toggle("active", b.dataset.authTab === tab);
    });
    const isLogin = tab === "login";
    $("#login-form").hidden = !isLogin;
    $("#register-form").hidden = isLogin;
    $("#auth-title").textContent = isLogin ? "欢迎回来" : "创建你的账号";
    $("#auth-subtitle").textContent = isLogin
      ? "登录后进入局域网聊天室，和同学实时讨论"
      : "注册后自动加入公共频道，消息会持久保存";
    showError("#login-error", "");
    showError("#register-error", "");
  }

  async function refreshHealth() {
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      if (!res.ok) throw new Error("bad status");
      const h = await res.json();
      $("#auth-online").textContent = h.online || 0;
      $("#auth-uptime").textContent = h.uptime || "--";
      $("#auth-ai").textContent = h.ai && h.ai.online ? "在线" : "离线";
      const access = $("#auth-access");
      if (access) access.textContent = h.access_url || (h.lan_ip ? "http://" + h.lan_ip + ":" + (h.port || 8080) + "/" : "本机 127.0.0.1");
      const line = $("#auth-server-line");
      line.querySelector(".dot").className = "dot ok";
      $("#auth-server-text").textContent =
        "服务运行中 · " + (h.app || "LinkTalk") + " v" + (h.version || "") +
        " · " + (h.protocol || "");
    } catch (err) {
      const line = $("#auth-server-line");
      if (line) {
        line.querySelector(".dot").className = "dot bad";
        $("#auth-server-text").textContent = "无法连接服务端，请先运行 server.py";
      }
    }
  }

  async function doLogin(username, password) {
    const btn = $("#login-submit");
    showError("#login-error", "");
    setBusy(btn, true, "正在登录…");
    try {
      const data = await api("/api/login", {
        method: "POST", auth: false,
        body: { username: username, password: password },
      });
      saveToken(data.token);
      await enterApp();
    } catch (err) {
      showError("#login-error", err.message);
    } finally {
      setBusy(btn, false);
    }
  }

  async function doRegister() {
    const username = $("#reg-username").value.trim();
    const nickname = $("#reg-nickname").value.trim();
    const pwd = $("#reg-password").value;
    const pwd2 = $("#reg-password2").value;
    showError("#register-error", "");

    if (!/^[A-Za-z0-9_]{3,16}$/.test(username)) {
      showError("#register-error", "用户名需为 3-16 位字母、数字或下划线");
      return;
    }
    if (!nickname || nickname.length > 16) {
      showError("#register-error", "昵称不能为空，且不超过 16 个字符");
      return;
    }
    if (pwd.length < 6) {
      showError("#register-error", "密码至少 6 位");
      return;
    }
    if (pwd !== pwd2) {
      showError("#register-error", "两次输入的密码不一致");
      return;
    }

    const btn = $("#register-submit");
    setBusy(btn, true, "正在创建…");
    try {
      const data = await api("/api/register", {
        method: "POST", auth: false,
        body: { username: username, nickname: nickname, password: pwd },
      });
      saveToken(data.token);
      await enterApp();
      toast("账号创建成功，欢迎加入 LinkTalk", "success");
    } catch (err) {
      showError("#register-error", err.message);
    } finally {
      setBusy(btn, false);
    }
  }

  /* ------------------------------ 进入应用 ------------------------------ */
  async function enterApp() {
    const me = await api("/api/me");
    state.user = me.user;
    state.server = me.server;

    showApp();
    renderMe();
    renderServerInfo();
    setConn("mid", "连接中");
    switchPanel("overview");

    await Promise.all([loadUsers(), loadRooms(true)]);
    connectEvents();
    startTimers();
  }

  function renderMe() {
    const u = state.user;
    if (!u) return;
    const av = $("#me-avatar");
    av.textContent = initials(u.nickname);
    if (u.color) av.style.background = u.color;
    $("#me-name").textContent = u.nickname;
    $("#me-meta").textContent = "@" + u.username + " · U" + String(u.id).padStart(3, "0");
  }

  function renderServerInfo() {
    const s = state.server || {};
    const ai = s.ai || {};
    $("#net-origin").textContent = location.origin;
    $("#net-server").textContent = (s.hostname || "server") + " · " + (s.lan_ip || "127.0.0.1") + ":" + (s.port || location.port);
    $("#net-uptime").textContent = s.uptime || "--";
    $("#ai-provider").textContent = ai.online ? (ai.model || "在线大模型") : "本地规则引擎";
    $("#ai-badge").textContent = ai.online ? "在线" : "离线";
    $("#ai-badge").classList.toggle("online", !!ai.online);
    $("#ai-mode-pill").textContent = ai.online ? "在线 AI" : "离线 AI";
    $("#net-online").textContent = s.online != null ? s.online : 0;
  }

  /* ------------------------------ 房间 ------------------------------ */
  async function loadRooms(selectFirst) {
    const data = await api("/api/rooms");
    state.rooms = data.rooms || [];
    renderRooms();

    if (!state.rooms.length) {
      $("#messages").innerHTML =
        '<div class="empty-chat"><div class="empty-ico">💬</div><h3>还没有频道</h3>' +
        "<p>点击左侧的 + 新建一个公共频道。</p></div>";
      return;
    }

    let target = state.rooms.find(function (r) { return r.id === state.roomId; });
    if (!target) target = state.rooms.find(function (r) { return r.kind === "public"; }) || state.rooms[0];
    if (selectFirst || !state.roomId || !state.rooms.some(function (r) { return r.id === state.roomId; })) {
      await selectRoom(target.id, true);
    }
  }

  function roomPreview(room) {
    if (!room.last_message) return room.kind === "dm" ? "开始私聊吧" : "还没有消息";
    const lm = room.last_message;
    const name = lm.kind === "ai" ? "AI 助手" : (lm.nickname || "");
    return name + "：" + lm.content;
  }

  function renderRooms() {
    const publicBox = $("#room-list");
    const dmBox = $("#dm-list");
    if (!publicBox || !dmBox) return;

    const pubs = state.rooms.filter(function (r) { return r.kind === "public"; });
    const dms = state.rooms.filter(function (r) { return r.kind === "dm"; });

    publicBox.innerHTML = pubs.map(function (r) {
      const active = r.id === state.roomId;
      return '<button class="room-item' + (active ? " active" : "") + '" data-room-id="' + r.id + '">' +
        '<span class="room-icon"><svg><use href="#i-hash"/></svg></span>' +
        '<span class="room-text"><b>' + escapeHtml(r.name) + "</b><small>" +
        escapeHtml(roomPreview(r)) + "</small></span>" +
        (r.unread > 0 ? '<span class="badge">' + (r.unread > 99 ? "99+" : r.unread) + "</span>" : "") +
        "</button>";
    }).join("") || '<div class="room-empty">暂无公共频道</div>';

    dmBox.innerHTML = dms.map(function (r) {
      const active = r.id === state.roomId;
      const peer = r.peer || { nickname: r.name || "私信" };
      const online = peer.online;
      return '<button class="room-item' + (active ? " active" : "") + '" data-room-id="' + r.id + '">' +
        avatarHtml(peer, "sm") +
        '<span class="room-text"><b>' + escapeHtml(peer.nickname || r.name) + "</b><small>" +
        escapeHtml(roomPreview(r)) + "</small></span>" +
        '<span class="room-dot' + (online ? " on" : "") + '"></span>' +
        (r.unread > 0 ? '<span class="badge">' + (r.unread > 99 ? "99+" : r.unread) + "</span>" : "") +
        "</button>";
    }).join("") || '<div class="room-empty">还没有私信，点 + 发起</div>';
  }

  async function selectRoom(id, force) {
    if (!id) return;
    if (state.roomId === id && !force && state.messages.length) {
      closeSidebar();
      return;
    }
    state.roomId = id;
    localStorage.setItem(LS_ROOM, String(id));
    const seq = ++state.roomSeq;
    const room = state.rooms.find(function (r) { return r.id === id; });

    if (room) {
      $("#room-title").textContent = room.kind === "dm" ? (room.peer ? room.peer.nickname : room.name) : room.name;
      $("#room-topic").textContent = room.kind === "dm" ? "私信 · 仅双方可见" : (room.topic || "局域网聊天室");
      $(".chat-title").classList.toggle("dm", room.kind === "dm");
      const delBtn = $("#delete-room-btn");
      if (delBtn) {
        delBtn.hidden = !(room.kind === "public" && state.user && room.owner_id === state.user.id);
      }
      room.unread = 0;
      renderRooms();
      renderMembers();
      $("#stat-messages").textContent = room.msg_count || 0;
    }

    $("#messages").innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
    closeSidebar();

    try {
      const data = await api("/api/rooms/" + id + "/messages?limit=80");
      if (seq !== state.roomSeq) return;
      state.messages = data.messages || [];
      renderMessages({ stick: true });
    } catch (err) {
      if (seq !== state.roomSeq) return;
      $("#messages").innerHTML =
        '<div class="empty-chat"><div class="empty-ico">⚠️</div><h3>消息加载失败</h3><p>' +
        escapeHtml(err.message) + "</p></div>";
    }
  }

  function currentRoom() {
    return state.rooms.find(function (r) { return r.id === state.roomId; }) || null;
  }

  const scheduleRead = debounce(function (roomId) {
    api("/api/rooms/" + roomId + "/read", { method: "POST" }).catch(function () {});
  }, 900);

  /* ------------------------------ 消息渲染 ------------------------------ */
  function messageNode(msg) {
    if (msg.kind === "system") {
      return '<div class="sys-line"><span>' + escapeHtml(msg.content) + "</span></div>";
    }
    const me = state.user || {};
    const own = msg.user && msg.user.id === me.id;
    const isAi = msg.kind === "ai" || (msg.user && msg.user.is_bot);
    const cls = "msg" + (own ? " own" : "") + (isAi ? " ai" : "") + (msg.pending ? " pending" : "");
    const time = fmtTime(msg.created_at);
    const head = '<div class="msg-head"><b>' + escapeHtml(own ? "我" : msg.user.nickname) + "</b>" +
      (isAi ? '<span class="tag">AI</span>' : "") +
      "<time>" + time + "</time></div>";

    let bubble;
    let bubbleCls = "bubble";
    if (msg.kind === "image") {
      const src = msg.previewUrl || msg.content || "";
      // 服务端只发 /uploads/...；本地乐观气泡用 blob: 预览。
      const safeSrc = /^(\/uploads\/|blob:)/.test(src) ? src : "";
      bubbleCls += " image-bubble";
      bubble = safeSrc
        ? '<button type="button" class="img-msg" data-img="' + escapeHtml(safeSrc) + '">' +
          '<img src="' + escapeHtml(safeSrc) + '" alt="图片消息" loading="lazy"></button>'
        : '<span class="muted">图片加载失败</span>';
    } else {
      bubble = formatMessage(msg.content);
      if (isAi && !msg.pending) {
        bubble += '<span class="ai-foot">LinkTalk AI · @AI 可继续追问</span>';
      }
      if (msg.failed) {
        bubble += '<span class="ai-foot" style="color:#ffd2d2">发送失败，请重试</span>';
      }
    }

    return '<div class="' + cls + '" data-msg-id="' + escapeHtml(String(msg.id)) + '">' +
      avatarHtml(msg.user, "") +
      '<div class="msg-main">' + head + '<div class="' + bubbleCls + '">' + bubble + "</div></div></div>";
  }

  function renderMessages(opts) {
    opts = opts || {};
    const scroller = $("#message-scroll");
    const prevH = scroller.scrollHeight;
    const prevT = scroller.scrollTop;
    const wasNear = prevH - prevT - scroller.clientHeight < 100;
    const box = $("#messages");

    if (!state.messages.length) {
      box.innerHTML =
        '<div class="empty-chat"><div class="empty-ico">👋</div><h3>这里还很安静</h3>' +
        "<p>发第一条消息，或者输入 <code>@AI</code> 让助手先开个场。</p></div>";
    } else {
      let html = "";
      let lastDay = "";
      state.messages.forEach(function (msg) {
        const key = dayKey(msg.created_at);
        if (key !== lastDay) {
          lastDay = key;
          html += '<div class="date-divider"><span>' + escapeHtml(dayLabel(msg.created_at)) + "</span></div>";
        }
        html += messageNode(msg);
      });
      box.innerHTML = html;
    }

    // 图片是异步解码的，初次渲染时高度按 0 计算；加载完成后如果原本贴底，就重新贴底。
    if (opts.stick || wasNear) {
      Array.prototype.forEach.call(box.querySelectorAll("img"), function (img) {
        if (img.complete) return;
        img.addEventListener("load", function () {
          scroller.scrollTop = scroller.scrollHeight;
        }, { once: true });
      });
    }

    const newH = scroller.scrollHeight;
    if (opts.stick || wasNear) {
      scroller.scrollTop = newH;
    } else {
      scroller.scrollTop = prevT + (newH - prevH);
    }
    updateJumpButton();
  }

  function updateJumpButton() {
    const scroller = $("#message-scroll");
    const far = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight > 280;
    $("#jump-bottom").hidden = !far;
  }

  function upsertMessage(msg) {
    const idx = state.messages.findIndex(function (m) {
      if (msg.id != null && m.id === msg.id) return true;
      return msg.client_id && m.client_id && m.client_id === msg.client_id;
    });
    if (idx >= 0) {
      state.messages[idx] = msg;
      return true;
    }
    state.messages.push(msg);
    return false;
  }

  function updateRoomPreview(msg) {
    const room = state.rooms.find(function (r) { return r.id === msg.room_id; });
    if (!room) return;
    room.last_message = {
      content: msg.kind === "image" ? "[图片]" : msg.content.slice(0, 60),
      kind: msg.kind,
      nickname: msg.kind === "ai" ? "AI 助手" : msg.user.nickname,
      created_at: msg.created_at,
    };
    if (msg.room_id === state.roomId) {
      room.unread = 0;
      room.msg_count = (room.msg_count || 0) + 1;
      if ($("#stat-messages")) $("#stat-messages").textContent = room.msg_count;
    } else if (!msg.pending) {
      room.unread = (room.unread || 0) + 1;
    }
    renderRooms();
  }

  /* ------------------------------ 图片选择 ------------------------------ */
  const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
  const MAX_IMAGE_BYTES = 5 * 1024 * 1024;

  function clearPendingImage() {
    if (state.pendingImage && state.pendingImage.url) {
      URL.revokeObjectURL(state.pendingImage.url);
    }
    state.pendingImage = null;
    const draft = $("#image-draft");
    if (draft) draft.hidden = true;
    const input = $("#image-input");
    if (input) input.value = "";
    updateSendState();
  }

  function setPendingImage(file) {
    if (!file) return;
    if (IMAGE_TYPES.indexOf(file.type) < 0) {
      toast("只支持 PNG / JPG / GIF / WebP 图片", "error");
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      toast("图片不能超过 5 MB", "error");
      return;
    }
    clearPendingImage();
    const url = URL.createObjectURL(file);
    state.pendingImage = { file: file, url: url };
    $("#image-draft-img").src = url;
    $("#image-draft-name").textContent = file.name || "剪贴板图片";
    $("#image-draft-size").textContent = Math.max(1, Math.round(file.size / 1024)) + " KB";
    $("#image-draft").hidden = false;
    updateSendState();
    $("#input").focus();
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.onload = function () {
        const result = String(reader.result || "");
        resolve(result.indexOf(",") >= 0 ? result.split(",", 2)[1] : result);
      };
      reader.onerror = function () { reject(new Error("读取图片失败")); };
      reader.readAsDataURL(file);
    });
  }

  /* ------------------------------ 发送消息 ------------------------------ */
  async function sendMessage() {
    const input = $("#input");
    const content = input.value.trim();
    const image = state.pendingImage;
    if ((!content && !image) || !state.roomId || state.sendLock) return;
    if (content.length > 2000) { toast("消息最多 2000 个字符", "error"); return; }

    const cid = uuid();
    const me = state.user;
    if (image && content) {
      toast("图片会单独发送，文字保留在输入框", "info");
    }
    const optimistic = {
      id: "tmp-" + cid,
      room_id: state.roomId,
      kind: image ? "image" : "text",
      content: image ? image.url : content,
      previewUrl: image ? image.url : null,
      created_at: new Date().toISOString().slice(0, 19),
      client_id: cid,
      pending: true,
      user: { id: me.id, nickname: me.nickname, color: me.color, is_bot: false },
    };
    state.messages.push(optimistic);
    renderMessages({ stick: true });

    if (!image) {
      input.value = "";
      autoGrow();
      updateSendState();
    }
    state.sendLock = true;

    try {
      let imageUrl = null;
      if (image) {
        const b64 = await fileToBase64(image.file);
        const up = await api("/api/upload", {
          method: "POST",
          body: { data: b64, mime: image.file.type, name: image.file.name || "image" },
        });
        imageUrl = up.url;
        optimistic.content = imageUrl;
        optimistic.previewUrl = null;
        renderMessages({ stick: true });
      }
      const data = await api("/api/rooms/" + state.roomId + "/messages", {
        method: "POST",
        body: image
          ? { content: imageUrl, kind: "image", client_id: cid }
          : { content: content, client_id: cid },
      });
      upsertMessage(data.message);
      renderMessages({ stick: true });
      updateRoomPreview(data.message);
      if (image) clearPendingImage();
    } catch (err) {
      const idx = state.messages.findIndex(function (m) { return m.client_id === cid; });
      if (idx >= 0) {
        state.messages[idx].pending = false;
        state.messages[idx].failed = true;
      }
      renderMessages({ stick: false });
      toast(err.message || (image ? "图片发送失败" : "消息发送失败"), "error");
      if (!image && !input.value.trim()) {
        input.value = content;
        autoGrow();
        updateSendState();
      }
    } finally {
      state.sendLock = false;
    }
  }

  /* ------------------------------ 实时事件 ------------------------------ */
  function setConn(kind, text) {
    const pill = $("#conn-pill");
    if (!pill) return;
    pill.classList.remove("bad", "mid");
    if (kind === "bad") pill.classList.add("bad");
    else if (kind === "mid") pill.classList.add("mid");
    $("#conn-text").textContent = text;
    const sse = $("#net-sse");
    if (sse) {
      sse.textContent = kind === "ok" ? "已连接" : (kind === "mid" ? "重连中" : "已断开");
      sse.className = kind === "ok" ? "ok" : (kind === "mid" ? "warn" : "");
    }
    $("#net-events").textContent = state.eventCount;
  }

  function logEvent(type, detail) {
    state.eventCount += 1;
    const log = $("#event-log");
    if (!log) return;
    const empty = log.querySelector(".empty");
    if (empty) empty.remove();
    const row = document.createElement("div");
    const t = new Date();
    row.innerHTML = "<time>" + pad(t.getHours()) + ":" + pad(t.getMinutes()) + ":" +
      pad(t.getSeconds()) + "</time><b>" + escapeHtml(type) + "</b><span>" +
      escapeHtml(detail || "") + "</span>";
    log.appendChild(row);
    while (log.children.length > 30) log.removeChild(log.firstElementChild);
    log.scrollTop = log.scrollHeight;
    $("#net-events").textContent = state.eventCount;
  }

  function connectEvents() {
    stopEvents();
    const url = "/api/events?token=" + encodeURIComponent(state.token);
    const es = new EventSource(url);
    state.es = es;

    es.onopen = function () {
      if (state.es !== es) return;
      setConn("ok", "已连接");
      logEvent("SSE", "长连接建立");
    };
    es.onerror = function () {
      if (state.es !== es) return;
      setConn("mid", "重连中");
      logEvent("SSE", "连接中断，浏览器自动重连");
    };

    function on(name, fn) {
      es.addEventListener(name, function (ev) {
        if (state.es !== es) return;
        let data = {};
        try { data = JSON.parse(ev.data); } catch (e) { return; }
        fn(data);
      });
    }

    on("ready", function (data) {
      if (data.server) { state.server = data.server; renderServerInfo(); }
      state.online.clear();
      (data.online || []).forEach(function (u) { state.online.set(u.id, u); });
      renderOnlineStack();
      renderMembers();
      setConn("ok", "已连接");
      logEvent("ready", "服务端 " + ((data.server && data.server.hostname) || "") + " 握手完成");
    });

    on("presence", function (data) {
      state.online.clear();
      (data.online || []).forEach(function (u) {
        state.online.set(u.id, u);
        const known = state.users.find(function (x) { return x.id === u.id; });
        if (known) known.online = true;
      });
      state.users.forEach(function (u) { u.online = state.online.has(u.id); });
      $("#online-count").textContent = data.count || 0;
      $("#stat-online").textContent = data.count || 0;
      $("#net-online").textContent = data.count || 0;
      renderOnlineStack();
      renderMembers();
      logEvent("presence", "在线 " + (data.count || 0) + " 人");
    });

    on("message", function (data) {
      const msg = data.message;
      if (!msg) return;
      logEvent("message", (msg.user && msg.user.nickname ? msg.user.nickname + "：" : "") + String(msg.content).slice(0, 26));
      const known = state.rooms.some(function (r) { return r.id === msg.room_id; });
      if (!known) {
        loadRooms(false).catch(function () {});
        return;
      }
      if (msg.room_id === state.roomId) {
        upsertMessage(msg);
        const stick = msg.user && msg.user.id === state.user.id;
        if (msg.kind === "ai" || (msg.user && msg.user.is_bot)) {
          state.aiThinking = 0;
          renderTyping();
        }
        renderMessages({ stick: stick });
        scheduleRead(state.roomId);
      }
      updateRoomPreview(msg);
    });

    on("typing", function (data) {
      if (!data.user || data.room_id !== state.roomId) return;
      if (data.user.id === state.user.id) return;
      const id = data.user.id;
      const old = state.typing.get(id);
      if (old && old.timer) clearTimeout(old.timer);
      const timer = setTimeout(function () {
        state.typing.delete(id);
        renderTyping();
      }, 3000);
      state.typing.set(id, { name: data.user.nickname, timer: timer });
      renderTyping();
    });

    on("ai_status", function (data) {
      if (data.room_id !== state.roomId) return;
      if (data.state === "thinking") {
        state.aiThinking = Date.now() + 30000;
        renderTyping();
        setTimeout(function () {
          if (Date.now() >= state.aiThinking) {
            state.aiThinking = 0;
            renderTyping();
          }
        }, 8000);
        logEvent("ai", "AI 正在生成回复");
      }
    });

    on("room_created", function (data) {
      logEvent("room", "新频道 " + ((data.room && data.room.name) || ""));
      loadRooms(false).catch(function () {});
    });

    on("room_deleted", function (data) {
      logEvent("room", "频道 #" + (data.room_id || "") + " 已删除");
      const wasCurrent = data.room_id === state.roomId;
      loadRooms(false).then(function () {
        if (wasCurrent && state.rooms.length) selectRoom(state.rooms[0].id, true);
      }).catch(function () {});
    });
  }

  function stopEvents() {
    if (state.es) {
      try { state.es.close(); } catch (e) { /* ignore */ }
      state.es = null;
    }
  }

  function stopRealtime() {
    stopEvents();
    if (state.pingTimer) { clearInterval(state.pingTimer); state.pingTimer = null; }
    if (state.statsTimer) { clearInterval(state.statsTimer); state.statsTimer = null; }
  }

  function renderTyping() {
    const bar = $("#typing-bar");
    if (!bar) return;
    const names = [];
    state.typing.forEach(function (v) { names.push(v.name); });
    if (state.aiThinking && Date.now() < state.aiThinking) {
      bar.innerHTML = '<span class="dots"><i></i><i></i><i></i></span> AI 助手正在思考…';
      return;
    }
    if (!names.length) { bar.innerHTML = ""; return; }
    const label = names.length > 2 ? names.slice(0, 2).join("、") + " 等 " + names.length + " 人" : names.join("、");
    bar.innerHTML = '<span class="dots"><i></i><i></i><i></i></span>' + escapeHtml(label) + " 正在输入…";
  }

  function renderOnlineStack() {
    const box = $("#online-stack");
    if (!box) return;
    const users = Array.from(state.online.values()).filter(function (u) { return !u.is_bot; });
    const show = users.slice(0, 4);
    let html = show.map(function (u) { return avatarHtml(u, ""); }).join("");
    if (users.length > 4) html += '<span class="more">+' + (users.length - 4) + "</span>";
    box.innerHTML = html;
  }

  function renderMembers() {
    const box = $("#member-list");
    if (!box) return;
    const room = currentRoom();
    let members = [];

    if (room && room.kind === "dm") {
      const peer = room.peer || {};
      members = [];
      if (state.user) members.push(Object.assign({}, state.user, { online: true, is_me: true }));
      members.push(Object.assign({}, peer, { online: state.online.has(peer.id) }));
      $("#stat-members").textContent = 2;
    } else {
      members = state.users.slice().sort(function (a, b) {
        if (!!b.online !== !!a.online) return b.online ? 1 : -1;
        return a.id - b.id;
      });
      $("#stat-members").textContent = members.length;
    }

    box.innerHTML = members.map(function (u) {
      const isMe = state.user && u.id === state.user.id;
      return '<div class="member">' + avatarHtml(u, "") +
        '<span class="member-info"><b>' + escapeHtml(u.nickname) +
        (u.is_bot ? ' <span class="me-tag">AI</span>' : "") +
        (isMe ? ' <span class="me-tag">我</span>' : "") +
        "</b><span>@" + escapeHtml(u.username) + "</span></span>" +
        '<span class="member-state' + (u.online ? " on" : "") + '"></span></div>';
    }).join("") || '<p class="muted">暂无成员</p>';
  }

  async function loadUsers() {
    try {
      const data = await api("/api/users");
      state.users = data.users || [];
      state.users.forEach(function (u) { u.online = state.online.has(u.id); });
      renderMembers();
    } catch (e) {
      state.users = [];
    }
  }

  /* ------------------------------ 定时任务 ------------------------------ */
  function startTimers() {
    if (state.pingTimer) clearInterval(state.pingTimer);
    if (state.statsTimer) clearInterval(state.statsTimer);
    state.pingTimer = setInterval(pingOnce, 5000);
    state.statsTimer = setInterval(refreshStats, 30000);
    pingOnce();
    refreshStats();
  }

  async function pingOnce() {
    if (!state.token) return;
    const t0 = performance.now();
    try {
      await api("/api/ping");
      state.rtt = Math.round(performance.now() - t0);
      const el = $("#net-rtt");
      if (el) el.textContent = state.rtt + " ms";
    } catch (e) { /* 网络诊断失败不打扰用户 */ }
  }

  async function refreshStats() {
    if (!state.token) return;
    try {
      const data = await api("/api/stats");
      $("#net-uptime").textContent = data.uptime || "--";
      $("#net-online").textContent = data.online != null ? data.online : 0;
      if (data.ai) {
        $("#ai-provider").textContent = data.ai.online ? (data.ai.model || "在线大模型") : "本地规则引擎";
        $("#ai-badge").textContent = data.ai.online ? "在线" : "离线";
        $("#ai-badge").classList.toggle("online", !!data.ai.online);
        $("#ai-mode-pill").textContent = data.ai.online ? "在线 AI" : "离线 AI";
      }
    } catch (e) { /* ignore */ }
  }

  /* ------------------------------ 右侧面板 ------------------------------ */
  function switchPanel(name) {
    $$("[data-panel-tab]").forEach(function (b) {
      b.classList.toggle("active", b.dataset.panelTab === name);
    });
    $$("[data-panel-view]").forEach(function (v) {
      v.hidden = v.dataset.panelView !== name;
    });
    if (name === "network") {
      $("#net-events").textContent = state.eventCount;
      if (state.rtt != null) $("#net-rtt").textContent = state.rtt + " ms";
      refreshStats();
    }
    if (name === "ai") refreshStats();
  }

  function togglePanel() {
    const app = $("#app-view");
    if (window.innerWidth <= 1100) app.classList.toggle("panel-open");
    else app.classList.toggle("panel-hidden");
  }

  /* ------------------------------ 系统透视 ------------------------------ */
  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(2) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  }

  function openVisual() {
    if (!state.token) return;
    $("#visual-view").hidden = false;
    document.body.style.overflow = "hidden";
    refreshVisual();
    if (state.visualTimer) clearInterval(state.visualTimer);
    state.visualTimer = setInterval(refreshVisual, 2500);
  }

  function closeVisual() {
    $("#visual-view").hidden = true;
    document.body.style.overflow = "";
    if (state.visualTimer) {
      clearInterval(state.visualTimer);
      state.visualTimer = null;
    }
  }

  async function refreshVisual() {
    if (state.visualBusy || !state.token) return;
    state.visualBusy = true;
    try {
      const data = await api("/api/visual");
      state.visualData = data;
      renderVisual(data);
      $("#visual-updated").textContent = "刚刚";
    } catch (err) {
      $("#visual-updated").textContent = "连接失败";
    } finally {
      state.visualBusy = false;
    }
  }

  function renderVisual(d) {
    const s = d.server || {};
    const tcp = d.tcp || {};
    const assets = d.assets || [];
    const tables = d.tables || [];
    const assetBytes = assets.reduce(function (n, a) { return n + (a.bytes || 0); }, 0);
    const totalRows = tables.reduce(function (n, t) { return n + (t.rows || 0); }, 0);

    $("#v-assets").textContent = assets.length + " 个文件 · " + fmtBytes(assetBytes);
    $("#v-http").textContent = (s.requests_total || 0) + " 次";
    $("#v-proc").textContent = "PID " + (s.pid || "--") + " · " + (s.python || "");
    $("#v-sql").textContent = tables.length + " 表 · " + totalRows + " 行";
    $("#v-db").textContent = fmtBytes(s.db_size);
    $("#v-tcp").textContent = (tcp.client_ip || "-") + ":" + (tcp.client_port || "-") +
      "  →  " + (tcp.server_ip || "-") + ":" + (tcp.server_port || "-");
    $("#v-sse").textContent = s.sse_clients || 0;
    $("#v-server-ver").textContent = "LinkTalk v" + (s.version || "") + " · " + (s.protocol || "");
    $("#v-client").textContent = (tcp.client_ip || "-") + ":" + (tcp.client_port || "-");
    $("#v-listen").textContent = (s.lan_ip || "-") + ":" + (s.port || "-");
    $("#v-uptime").textContent = s.uptime || "--";
    $("#v-threads").textContent = s.threads != null ? s.threads + " 个" : "--";
    $("#v-online").textContent = (s.online || 0) + " 人";
    $("#v-dbsize").textContent = fmtBytes(s.db_size) + " · " + (s.journal_mode || "WAL");
    $("#v-note-text").textContent = "监听 " + (s.lan_ip || "0.0.0.0") + ":" + (s.port || "-") +
      "；同一网段的其他电脑可用“加入聊天室.bat”自动发现，或直接访问 " + (s.access_url || location.origin) + "。";

    $("#v-knowledge").innerHTML = (d.knowledge || []).map(function (k) {
      return '<div class="v-know"><span class="v-know-layer">' + escapeHtml(k.layer) + "</span><b>" +
        escapeHtml(k.title) + "</b><code>" + escapeHtml(k.value) + "</code><small>" +
        escapeHtml(k.detail) + "</small></div>";
    }).join("");

    $("#v-tables").innerHTML = tables.map(function (t) {
      const active = state.visualTable === t.name;
      return '<button type="button" class="v-table-item' + (active ? " active" : "") +
        '" data-v-table="' + escapeHtml(t.name) + '"><code>' + escapeHtml(t.name) +
        "</code><span>" + t.rows + " 行</span></button>";
    }).join("");

    if (state.visualTable) {
      const table = tables.find(function (t) { return t.name === state.visualTable; });
      if (table) renderVisualTable(table);
    }

    const log = (d.requests || []).map(function (r) {
      const bad = r.status >= 400;
      return '<div class="v-log-row"><span class="tm">' + escapeHtml((r.time || "").slice(11)) +
        '</span><span>' + escapeHtml(r.method) + '</span><code title="' + escapeHtml(r.path) + '">' +
        escapeHtml(r.path) + '</code><span><i class="st' + (bad ? " bad" : "") + '">' +
        r.status + '</i></span><span>' + (r.ms != null ? r.ms + " ms" : "-") +
        '</span><span class="ip">' + escapeHtml(r.ip || "-") + "</span></div>";
    }).join("");
    $("#v-log").innerHTML = log || '<div class="v-log-row"><span class="muted">暂无请求</span></div>';
  }

  function renderVisualTable(table) {
    const cols = (table.columns || []).map(function (c) {
      return '<span class="v-col' + (c.pk ? " pk" : "") + '">' + escapeHtml(c.name) + " · " + escapeHtml(c.type || "") + "</span>";
    }).join("");
    const rows = table.samples || [];
    const keys = rows.length ? Object.keys(rows[0]) : [];
    const head = keys.map(function (k) { return "<th>" + escapeHtml(k) + "</th>"; }).join("");
    const body = rows.map(function (row) {
      return "<tr>" + keys.map(function (k) {
        let v = row[k];
        if (v == null) v = "";
        return "<td title=\"" + escapeHtml(v) + "\">" + escapeHtml(v) + "</td>";
      }).join("") + "</tr>";
    }).join("");
    $("#v-table-detail").innerHTML = "<h4>" + escapeHtml(table.name) + " · " + table.rows + " 行</h4>" +
      '<div class="v-cols">' + cols + "</div>" +
      (rows.length ? '<table class="v-sample"><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table>"
        : '<p class="muted">空表。</p>');
  }

  function openSidebar() {
    $("#app-view").classList.add("sidebar-open");
    $("#mobile-mask").hidden = false;
  }
  function closeSidebar() {
    $("#app-view").classList.remove("sidebar-open");
    if (!$("#app-view").classList.contains("panel-open")) $("#mobile-mask").hidden = true;
  }
  function closePanelMobile() {
    $("#app-view").classList.remove("panel-open");
    $("#mobile-mask").hidden = true;
  }

  /* ------------------------------ AI 助手 ------------------------------ */
  function renderAiMeta(data) {
    return '<div class="ai-meta"><span>来源：' + (data.provider === "llm" ? "在线大模型" : "本地规则引擎") +
      "</span><span>耗时 " + (data.elapsed_ms != null ? data.elapsed_ms : 0) + " ms</span></div>";
  }

  async function runAI(action, question) {
    if (!state.roomId) { toast("请先选择一个频道", "error"); return; }
    switchPanel("ai");
    if (window.innerWidth <= 1100) $("#app-view").classList.add("panel-open");

    const out = $("#ai-output");
    out.innerHTML = '<p class="muted">AI 正在阅读本频道的最近消息…</p>';
    try {
      const body = { room_id: state.roomId };
      if (question) body.question = question;
      const data = await api("/api/ai/" + action, { method: "POST", body: body });
      if (data.mode) updateAiMode(data.mode);

      if (action === "suggest") {
        const list = data.suggestions || [];
        out.innerHTML = "<p>给你 3 条可以直接发送的回复，点一下就能填入输入框：</p>" +
          '<div class="sug-list">' + list.map(function (s, i) {
            return '<button type="button" class="sug-chip" data-sug="' + i + '">' + escapeHtml(s) + "</button>";
          }).join("") + "</div>" + renderAiMeta(data);
        $$(".sug-chip", out).forEach(function (btn) {
          btn.addEventListener("click", function () {
            const input = $("#input");
            input.value = list[Number(btn.dataset.sug)] || "";
            autoGrow();
            updateSendState();
            input.focus();
            switchPanel("overview");
          });
        });
      } else if (action === "ask") {
        out.innerHTML = '<p class="ai-question">Q：' + escapeHtml(question) + "</p>" +
          formatBlock(data.text) + renderAiMeta(data);
        logEvent("ai", "问答：" + String(question).slice(0, 18));
      } else {
        out.innerHTML = formatBlock(data.text) + renderAiMeta(data);
        logEvent("ai", "总结本频道");
      }
    } catch (err) {
      out.innerHTML = '<p class="form-error">' + escapeHtml(err.message) + "</p>";
    }
  }

  function updateAiMode(mode) {
    if (!mode) return;
    $("#ai-provider").textContent = mode.online ? (mode.model || "在线大模型") : "本地规则引擎";
    $("#ai-badge").textContent = mode.online ? "在线" : "离线";
    $("#ai-badge").classList.toggle("online", !!mode.online);
    $("#ai-mode-pill").textContent = mode.online ? "在线 AI" : "离线 AI";
  }

  /* ------------------------------ 弹窗 ------------------------------ */
  function openModal(title, html) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    $("#modal-mask").hidden = false;
    const first = $("#modal-body input");
    if (first) setTimeout(function () { first.focus(); }, 80);
  }

  function closeModal() {
    $("#modal-mask").hidden = true;
    $("#modal-body").innerHTML = "";
  }

  function openCreateRoom() {    openModal("新建公共频道",
      '<p class="hint">公共频道对所有登录用户可见，适合按话题拆分讨论。</p>' +
      '<label class="field"><span>频道名称</span><input id="new-room-name" maxlength="20" placeholder="例如 协议讨论"></label>' +
      '<label class="field"><span>频道简介（可选）</span><input id="new-room-topic" maxlength="80" placeholder="一句话说明这个频道聊什么"></label>' +
      '<p class="form-error" id="room-error" hidden></p>' +
      '<button class="btn primary block" id="room-submit">创建频道</button>');

    async function submit() {
      const name = $("#new-room-name").value.trim();
      const topic = $("#new-room-topic").value.trim();
      if (name.length < 2) { showError("#room-error", "频道名至少 2 个字符"); return; }
      const btn = $("#room-submit");
      setBusy(btn, true, "创建中…");
      try {
        const data = await api("/api/rooms", { method: "POST", body: { name: name, topic: topic } });
        closeModal();
        await loadRooms(false);
        await selectRoom(data.room_id, true);
        toast("频道「" + name + "」已创建", "success");
      } catch (err) {
        showError("#room-error", err.message);
        setBusy(btn, false);
      }
    }
    $("#room-submit").addEventListener("click", submit);
    $("#new-room-name").addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); submit(); }
    });
  }

  function openDeleteRoom() {
    const room = currentRoom();
    if (!room) return;
    openModal("删除频道",
      '<p class="hint">确定删除「' + escapeHtml(room.name) + '」吗？该频道内的消息会一并删除，且不可恢复。</p>' +
      '<p class="form-error" id="del-error" hidden></p>' +
      '<div class="modal-actions"><button class="btn ghost" id="cancel-del">取消</button>' +
      '<button class="btn danger-solid" id="confirm-del">删除频道</button></div>');

    $("#cancel-del").addEventListener("click", closeModal);
    $("#confirm-del").addEventListener("click", async function () {
      const btn = $("#confirm-del");
      setBusy(btn, true, "删除中…");
      try {
        await api("/api/rooms/" + room.id, { method: "DELETE" });
        closeModal();
        toast("频道已删除");
        await loadRooms(false);
      } catch (err) {
        setBusy(btn, false);
        showError("#del-error", err.message);
        toast(err.message, "error");
      }
    });
  }

  async function openDmPicker() {
    openModal("发起私信", '<p class="hint">选择一位同学开始私聊，消息只有你们两人能看到。</p><div class="dm-list" id="dm-pick-list"><div class="skeleton"></div></div>');
    try {
      const data = await api("/api/users");
      const list = (data.users || []).filter(function (u) { return u.id !== state.user.id; });
      const box = $("#dm-pick-list");
      if (!box) return;
      box.innerHTML = list.map(function (u) {
        const online = state.online.has(u.id);
        return '<button class="dm-pick" data-user-id="' + u.id + '">' + avatarHtml(u, "sm") +
          "<span><b>" + escapeHtml(u.nickname) + "</b><small>@" + escapeHtml(u.username) + "</small></span>" +
          '<span class="member-state' + (online ? " on" : "") + '"></span></button>';
      }).join("") || '<p class="muted">暂无其他用户</p>';

      $$(".dm-pick", box).forEach(function (btn) {
        btn.addEventListener("click", async function () {
          try {
            const res = await api("/api/dm", { method: "POST", body: { user_id: Number(btn.dataset.userId) } });
            closeModal();
            await loadRooms(false);
            await selectRoom(res.room_id, true);
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    } catch (err) {
      toast(err.message, "error");
    }
  }

  /* ------------------------------ 输入框 ------------------------------ */
  function autoGrow() {
    const input = $("#input");
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 148) + "px";
  }

  function updateSendState() {
    const input = $("#input");
    const len = input.value.trim().length;
    $("#send-btn").disabled = !len && !state.pendingImage;
    const cc = $("#char-count");
    cc.textContent = len > 1500 ? len + " / 2000" : "";
  }

  function maybeTyping() {
    if (!state.roomId || !state.token) return;
    if (!$("#input").value.trim()) return;
    const now = Date.now();
    if (now - state.lastTypingSent < 2500) return;
    state.lastTypingSent = now;
    api("/api/rooms/" + state.roomId + "/typing", { method: "POST" }).catch(function () {});
  }

  function insertEmoji(emoji) {
    const input = $("#input");
    const start = input.selectionStart != null ? input.selectionStart : input.value.length;
    const end = input.selectionEnd != null ? input.selectionEnd : input.value.length;
    input.value = input.value.slice(0, start) + emoji + input.value.slice(end);
    input.selectionStart = input.selectionEnd = start + emoji.length;
    autoGrow();
    updateSendState();
    input.focus();
  }

  function buildEmojiPop() {
    const pop = $("#emoji-pop");
    pop.innerHTML = EMOJIS.map(function (e) {
      return '<button type="button" data-emoji="' + e + '">' + e + "</button>";
    }).join("");
    pop.addEventListener("click", function (e) {
      const btn = e.target.closest("[data-emoji]");
      if (!btn) return;
      insertEmoji(btn.dataset.emoji);
    });
  }

  function openImageView(src) {
    if (!src) return;
    $("#image-view-img").src = src;
    $("#image-view").hidden = false;
  }

  function closeImageView() {
    const view = $("#image-view");
    if (!view || view.hidden) return;
    view.hidden = true;
    $("#image-view-img").src = "";
  }

  /* ------------------------------ 事件绑定 ------------------------------ */
  function bindAuth() {
    $$("[data-auth-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () { switchAuthTab(btn.dataset.authTab); });
    });

    $("#login-form").addEventListener("submit", function (e) {
      e.preventDefault();
      doLogin($("#login-username").value.trim(), $("#login-password").value);
    });

    $("#register-form").addEventListener("submit", function (e) {
      e.preventDefault();
      doRegister();
    });

    $("#quick-login").addEventListener("click", function () {
      switchAuthTab("login");
      $("#login-username").value = "demo";
      $("#login-password").value = "demo123";
      doLogin("demo", "demo123");
    });

    $("#copy-access").addEventListener("click", async function () {
      const text = $("#auth-access").textContent.trim();
      if (!text || text === "检测中…") return;
      try {
        await navigator.clipboard.writeText(text);
        toast("局域网地址已复制", "success");
      } catch (e) {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); toast("局域网地址已复制", "success"); }
        catch (err) { toast("复制失败，请手动选择地址", "error"); }
        ta.remove();
      }
    });

    $("#auth-view").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.form) {
        // 表单自身会处理 submit，这里无需额外操作
      }
    });
  }

  function bindApp() {
    $("#logout-btn").addEventListener("click", async function () {
      try { await api("/api/logout", { method: "POST" }); } catch (e) { /* ignore */ }
      clearSession();
      showAuth();
      toast("已退出登录");
    });

    $("#room-list").addEventListener("click", function (e) {
      const item = e.target.closest("[data-room-id]");
      if (item) selectRoom(Number(item.dataset.roomId));
    });
    $("#dm-list").addEventListener("click", function (e) {
      const item = e.target.closest("[data-room-id]");
      if (item) selectRoom(Number(item.dataset.roomId));
    });

    $("#add-room-btn").addEventListener("click", openCreateRoom);
    $("#add-dm-btn").addEventListener("click", openDmPicker);
    $("#delete-room-btn").addEventListener("click", openDeleteRoom);

    $("#modal-close").addEventListener("click", closeModal);
    $("#modal-mask").addEventListener("click", function (e) {
      if (e.target === $("#modal-mask")) closeModal();
    });

    $("#composer").addEventListener("submit", function (e) {
      e.preventDefault();
      sendMessage();
    });

    const input = $("#input");
    input.addEventListener("input", function () {
      autoGrow();
      updateSendState();
      maybeTyping();
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage();
      }
    });

    $("#send-btn").addEventListener("click", function (e) {
      e.preventDefault();
      sendMessage();
    });

    $("#emoji-btn").addEventListener("click", function (e) {
      e.stopPropagation();
      const pop = $("#emoji-pop");
      pop.hidden = !pop.hidden;
      state.emojiOpen = !pop.hidden;
    });

    $("#image-btn").addEventListener("click", function () {
      $("#image-input").click();
    });
    $("#image-input").addEventListener("change", function () {
      const file = this.files && this.files[0];
      if (file) setPendingImage(file);
    });
    $("#image-draft-remove").addEventListener("click", clearPendingImage);
    $("#messages").addEventListener("click", function (e) {
      const btn = e.target.closest(".img-msg[data-img]");
      if (btn) openImageView(btn.dataset.img);
    });
    $("#image-view").addEventListener("click", function (e) {
      if (e.target === $("#image-view") || e.target.closest("#image-view-close")) {
        closeImageView();
      }
    });
    input.addEventListener("paste", function (e) {
      const items = (e.clipboardData && e.clipboardData.items) || [];
      for (let i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.indexOf("image/") === 0) {
          const file = items[i].getAsFile();
          if (file) {
            e.preventDefault();
            setPendingImage(file);
            return;
          }
        }
      }
    });
    $("#composer").addEventListener("dragover", function (e) {
      e.preventDefault();
    });
    $("#composer").addEventListener("drop", function (e) {
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length) {
        e.preventDefault();
        setPendingImage(files[0]);
      }
    });
    document.addEventListener("click", function (e) {
      const pop = $("#emoji-pop");
      if (!pop || pop.hidden) return;
      if (e.target.closest("#emoji-pop") || e.target.closest("#emoji-btn")) return;
      pop.hidden = true;
      state.emojiOpen = false;
    });

    $("#message-scroll").addEventListener("scroll", updateJumpButton);
    $("#jump-bottom").addEventListener("click", function () {
      const scroller = $("#message-scroll");
      scroller.scrollTop = scroller.scrollHeight;
    });

    $("#panel-toggle").addEventListener("click", togglePanel);
    $("#mobile-menu").addEventListener("click", openSidebar);
    $("#mobile-mask").addEventListener("click", function () {
      closeSidebar();
      closePanelMobile();
    });

    $$("[data-panel-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () { switchPanel(btn.dataset.panelTab); });
    });

    $("#summary-btn").addEventListener("click", function () { runAI("summarize"); });
    $$("[data-ai-action]").forEach(function (btn) {
      btn.addEventListener("click", function () { runAI(btn.dataset.aiAction); });
    });

    $("#ai-ask-form").addEventListener("submit", function (e) {
      e.preventDefault();
      const q = $("#ai-question").value.trim();
      if (!q) return;
      $("#ai-question").value = "";
      runAI("ask", q);
    });

    $$("#ai-presets button").forEach(function (btn) {
      btn.addEventListener("click", function () {
        $("#ai-question").value = btn.textContent.trim();
        $("#ai-question").focus();
      });
    });

    $("#net-refresh").addEventListener("click", function () {
      refreshStats();
      pingOnce();
      toast("已刷新网络诊断", "success");
    });

    $("#visual-btn").addEventListener("click", openVisual);
    $("#visual-close").addEventListener("click", closeVisual);
    $("#visual-view").addEventListener("click", function (e) {
      if (e.target === $("#visual-view")) closeVisual();
    });
    $("#v-tables").addEventListener("click", function (e) {
      const btn = e.target.closest("[data-v-table]");
      if (!btn) return;
      state.visualTable = btn.dataset.vTable;
      if (state.visualData) renderVisual(state.visualData);
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        if (!$("#image-view").hidden) { closeImageView(); return; }
        if (!$("#visual-view").hidden) { closeVisual(); return; }
        closeModal();
        closePanelMobile();
        closeSidebar();
        const pop = $("#emoji-pop");
        if (pop) pop.hidden = true;
      }
    });

    window.addEventListener("resize", function () {
      if (window.innerWidth > 1100) $("#app-view").classList.remove("panel-open");
      if (window.innerWidth > 780) {
        $("#app-view").classList.remove("sidebar-open");
        $("#mobile-mask").hidden = true;
      }
    });
  }

  /* ------------------------------ 启动 ------------------------------ */
  async function boot() {
    buildEmojiPop();
    bindAuth();
    bindApp();
    refreshHealth();
    setInterval(refreshHealth, 30000);

    if (state.token) {
      try {
        await enterApp();
        return;
      } catch (err) {
        saveToken("");
      }
    }
    showAuth();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();

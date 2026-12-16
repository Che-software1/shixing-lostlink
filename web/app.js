/* 拾星手机网页。大厅样式对齐校园失物招领；匹配结果仍推到消息。 */
const TOKEN_KEY = "shixing-token";
const HALL_KEY = "shixing-hall";
let meta = null;
let me = null;
let health = null;
const expandedStacks = new Set();
let lastUnreadCount = null;
let notificationPollTimer = null;
let notificationPollBusy = false;

function token() { return localStorage.getItem(TOKEN_KEY) || ""; }
function setToken(value) { if (value) localStorage.setItem(TOKEN_KEY, value); else localStorage.removeItem(TOKEN_KEY); }

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 2400);
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[ch]));
}

function starMark() {
  return `<svg class="star-mark" viewBox="0 0 32 32" aria-hidden="true" focusable="false"><circle cx="16" cy="16" r="10" fill="none" stroke="currentColor" stroke-width="2.2"/><circle cx="16" cy="16" r="3.2" fill="currentColor"/></svg>`;
}
function emptyState(title, text) {
  return `<div class="empty">${starMark()}<h2>${esc(title)}</h2><p>${esc(text)}</p></div>`;
}

function noteKind(n) {
  const t = String(n.title || "");
  if (t.includes("未通过")) return "reject";
  if (t.includes("已通过") || t.includes("确认通过") || t.includes("核验已通过")) return "approve";
  if (t.includes("回答了你的核验")) return "review";
  if (t.includes("匹配")) return "match";
  return "info";
}
function noteKindLabel(kind) {
  return ({ match: "匹配", review: "待确认", approve: "已通过", reject: "未通过", info: "消息" })[kind] || "消息";
}
function kindName(k) { return k === "lost" ? "丢失" : "拾到"; }
function kindLong(k) { return k === "lost" ? "我丢了东西" : "我捡到东西"; }
function placeText(it) {
  if (it.place === "其他") return it.spot || "其他";
  return [it.place, it.spot].filter(Boolean).join(" · ") || "地点未填";
}
function shortDate(it) {
  const raw = String(it.time || it.created_at || "");
  const match = raw.match(/(\d{4})-(\d{2})-(\d{2})/);
  if (match) return `${match[2]}-${match[3]}`;
  return raw.slice(0, 10);
}
function featureLine(it) {
  const desc = String(it.desc || "").replace(/\s+/g, " ").trim();
  if (desc) return desc;
  return [it.color, it.when_label].filter(Boolean).join(" · ");
}
function placeholder() {
  return `<div class="ph" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="4" y="5" width="16" height="14" rx="2"/><path d="M8 15l2.5-2.5a1 1 0 0 1 1.4 0L15 15"/><circle cx="9" cy="9" r="1"/></svg></div>`;
}
function pct(s) { return Math.round(Number(s) * 100) + "%"; }
function newPasswordOk(password) {
  return password.length >= 8 && password.length <= 128 && /[A-Za-z]/.test(password) && /[0-9]/.test(password);
}
function loadHall() {
  try { return JSON.parse(sessionStorage.getItem(HALL_KEY) || "{}"); }
  catch (e) { return {}; }
}
function saveHall(state) { sessionStorage.setItem(HALL_KEY, JSON.stringify(state)); }

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (token()) headers.Authorization = "Bearer " + token();
  let body = opts.body;
  if (body && !(body instanceof FormData) && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const res = await fetch(path, Object.assign({}, opts, { headers, body }));
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) {
    setToken("");
    me = null;
    throw new Error(data.detail || "请先登录");
  }
  if (!res.ok) {
    const detail = data.detail || data.message || "请求没有完成";
    throw new Error(typeof detail === "string" ? detail : "请求没有完成");
  }
  return data;
}

function go(route) { location.hash = "#/" + route; }
function parseRoute() {
  const parts = (location.hash || "#/hall").replace(/^#\/?/, "").split("/").filter(Boolean);
  return { name: parts[0] || "hall", id: parts[1] ? decodeURIComponent(parts[1]) : "" };
}
function syncAccountButtons() {
  const authBtn = document.getElementById("bar-auth");
  if (authBtn) authBtn.textContent = me ? "退出" : "登录";
}
function setChrome(title, sub, showBack) {
  document.getElementById("bar-name").textContent = "拾星";
  document.getElementById("bar-sub").textContent = sub || title || "校园失物招领";
  document.getElementById("back").hidden = !showBack;
  const name = parseRoute().name;
  const tab = { hall: "hall", publish: "publish", inbox: "inbox" }[name] || "";
  document.querySelectorAll(".tabs button").forEach(btn => btn.classList.toggle("active", btn.dataset.tab === tab));
  syncAccountButtons();
}
async function refreshBadge({ announce = false } = {}) {
  const badge = document.getElementById("badge");
  if (!token()) {
    badge.hidden = true;
    badge.textContent = "0";
    lastUnreadCount = null;
    return null;
  }
  try {
    const data = await api("/api/notifications");
    const unread = Number(data.unread) || 0;
    badge.hidden = unread === 0;
    badge.textContent = String(unread);
    if (announce && lastUnreadCount !== null && unread > lastUnreadCount) {
      const added = unread - lastUnreadCount;
      toast(added === 1 ? "收到新的匹配提醒" : `收到 ${added} 条新消息`);
    }
    lastUnreadCount = unread;
    return data;
  } catch (e) {
    badge.hidden = true;
    return null;
  }
}

function startNotificationPolling() {
  if (notificationPollTimer) return;
  const poll = async () => {
    if (notificationPollBusy || !token() || document.visibilityState !== "visible") return;
    notificationPollBusy = true;
    try {
      const data = await refreshBadge({ announce: true });
      if (data && parseRoute().name === "inbox") await viewInbox(data);
    } catch (e) {
      // A temporary polling failure should not interrupt the rest of the app.
    } finally {
      notificationPollBusy = false;
    }
  };
  notificationPollTimer = window.setInterval(poll, 20000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") poll();
  });
}
function needLogin() {
  document.getElementById("view").innerHTML = `
    <section class="hero"><h1>先登录再发布</h1><p>大厅谁都能看。登录后才能发布、收消息，并在详情里查看 QQ 号。</p></section>
    <div class="stack">
      <button class="btn gold" type="button" id="to-login">登录</button>
      <button class="btn ghost" type="button" id="to-reg">注册</button>
    </div>`;
  document.getElementById("to-login").onclick = () => go("login");
  document.getElementById("to-reg").onclick = () => go("register");
}

function authForm(mode) {
  const registering = mode === "register";
  const secure = location.protocol === "https:" || ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const title = registering ? "创建拾星账号" : "登录拾星";
  const description = registering
    ? "请填写姓名、学号、手机号、QQ 号和密码。注册后用手机号登录。"
    : "使用手机号和密码登录。QQ 只在详情里查看。";
  setChrome(registering ? "注册" : "登录", "校园失物招领", false);
  const identity = registering ? `
    <label for="auth-name">姓名</label>
    <input id="auth-name" name="real_name" autocomplete="name" required placeholder="请输入姓名">
    <label for="auth-student">学号</label>
    <input id="auth-student" name="student_id" autocomplete="username" autocapitalize="characters" spellcheck="false" required minlength="4" maxlength="24" placeholder="请输入学号">
    <label for="auth-phone">手机号</label>
    <input id="auth-phone" name="phone" type="tel" autocomplete="tel" required maxlength="24" placeholder="请输入手机号" aria-describedby="auth-phone-hint">
    <p id="auth-phone-hint" class="field-hint">非中国大陆手机号请加国际区号（如 +65）。手机号不会出现在大厅。</p>
    <label for="auth-qq">QQ 号</label>
    <input id="auth-qq" name="qq" inputmode="numeric" pattern="[1-9][0-9]{4,11}" required minlength="5" maxlength="12" placeholder="请输入 QQ 号">` : `
    <label for="auth-phone">手机号</label>
    <input id="auth-phone" name="phone" type="tel" autocomplete="tel" required maxlength="24" placeholder="请输入手机号">`;
  document.getElementById("view").innerHTML = `
    <section class="hero"><h1>${title}</h1><p>${description}</p></section>
    <form id="auth" class="sheet form-sheet account-form">
      <p class="hint account-transport" id="auth-transport" role="status" hidden>当前连接不是 HTTPS。请通过安全地址注册或登录。</p>
      <fieldset id="auth-fields" class="account-fields">
        ${identity}
        <label for="auth-password">密码</label>
        <input id="auth-password" name="password" required minlength="${registering ? 8 : 1}" ${registering ? 'maxlength="128" aria-describedby="auth-password-hint"' : ""} type="password" autocomplete="${registering ? "new-password" : "current-password"}" placeholder="${registering ? "设置密码" : "请输入密码"}">
        ${registering ? '<p id="auth-password-hint" class="field-hint">8 到 128 位，至少包含一个字母和一个数字。</p><p class="field-hint account-privacy">姓名仅用于账号资料，不会公开展示。学号和 QQ 不会出现在大厅卡片上。符合查看条件的用户可在详情里点「查看 QQ 号」。</p>' : ""}
        <p class="hint account-error" id="auth-error" role="alert" hidden></p>
        <button class="btn gold" id="auth-submit" type="submit">${registering ? "注册并登录" : "登录"}</button>
      </fieldset>
    </form>
    <div class="stack">
      <button class="btn ghost" type="button" id="switch">${registering ? "已有账号，去登录" : "没有账号，去注册"}</button>
      <p class="note" id="app-server"></p>
    </div>`;
  document.getElementById("switch").onclick = () => go(registering ? "login" : "register");
  if (navigator.userAgent.includes("ShixingApp")) {
    document.getElementById("app-server").innerHTML = '<a href="shixing://change-server">更换服务器地址</a>';
  }
  const form = document.getElementById("auth");
  const notice = document.getElementById("auth-transport");
  const submit = document.getElementById("auth-submit");
  const passwordInput = document.getElementById("auth-password");
  const error = document.getElementById("auth-error");
  let submitting = false;
  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }
  function updateAccess() {
    const blocked = !secure;
    notice.hidden = !blocked;
    submit.disabled = blocked || submitting;
    document.getElementById("auth-fields").disabled = blocked;
  }
  updateAccess();
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    if (submitting || submit.disabled) return;
    showError("");
    const fd = new FormData(form);
    const read = name => String(fd.get(name) ?? "");
    const password = read("password");
    let endpoint, body;
    if (registering) {
      const real_name = read("real_name").trim();
      if (!real_name || [...real_name].length > 50 || /[\x00-\x1f\x7f-\x9f\uD800-\uDFFF]/u.test(real_name)) {
        showError("请填写姓名（1 到 50 个字符，不含控制字符）"); return;
      }
      const student_id = read("student_id").trim();
      const phone = read("phone").trim();
      const qq = read("qq").trim();
      if (!/^[A-Za-z0-9][A-Za-z0-9-]{2,22}[A-Za-z0-9]$/.test(student_id)) {
        showError("学号须为 4 到 24 位字母、数字或中间带连字符"); return;
      }
      if (!/^[1-9][0-9]{4,11}$/.test(qq)) { showError("QQ 号须为 5 到 12 位数字，且不以 0 开头"); return; }
      if (!newPasswordOk(password)) {
        showError("密码须为 8 到 128 位，并且同时包含字母和数字"); return;
      }
      endpoint = "/api/auth/register";
      body = { real_name, student_id, phone, qq, password };
    } else {
      endpoint = "/api/auth/login";
      body = { phone: read("phone").trim(), password };
    }
    submitting = true;
    updateAccess();
    try {
      const data = await api(endpoint, { method: "POST", body });
      setToken(data.token);
      me = data.user;
      toast(registering ? "注册成功" : "已登录");
      go("hall");
    } catch (err) {
      showError(err.message);
    } finally {
      submitting = false;
      updateAccess();
    }
  };
}

function profileForm() {
  setChrome("补全资料", "发布前需要学号、手机号和 QQ", false);
  document.getElementById("view").innerHTML = `
    <section class="hero"><h1>补全资料后再发布</h1><p>旧账号发布前需要填写学号、手机号和 QQ 号。之后可用手机号登录。QQ 不会出现在大厅卡片上。</p></section>
    <form id="profile" class="sheet form-sheet">
      <label for="pf-student">学号</label>
      <input id="pf-student" name="student_id" required minlength="4" maxlength="24" autocapitalize="characters" spellcheck="false" placeholder="请输入学号">
      <label for="pf-phone">手机号</label>
      <input id="pf-phone" name="phone" type="tel" required maxlength="24" autocomplete="tel" placeholder="请输入手机号">
      <label for="pf-qq">QQ 号</label>
      <input id="pf-qq" name="qq" inputmode="numeric" required minlength="5" maxlength="12" placeholder="请输入 QQ 号">
      <p class="field-hint">丢失启事用这个 QQ 作为联系方式。对方要点「查看 QQ 号」才能看到，每小时最多 3 条。</p>
      <p class="hint account-error" id="pf-error" role="alert" hidden></p>
      <button class="btn gold" type="submit">保存并继续发布</button>
    </form>`;
  const form = document.getElementById("profile");
  const error = document.getElementById("pf-error");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    error.hidden = true;
    const fd = new FormData(form);
    const body = {
      student_id: String(fd.get("student_id") || "").trim(),
      phone: String(fd.get("phone") || "").trim(),
      qq: String(fd.get("qq") || "").trim(),
    };
    if (!/^[A-Za-z0-9][A-Za-z0-9-]{2,22}[A-Za-z0-9]$/.test(body.student_id)) {
      error.textContent = "学号须为 4 到 24 位字母、数字或中间带连字符"; error.hidden = false; return;
    }
    if (!/^[1-9][0-9]{4,11}$/.test(body.qq)) {
      error.textContent = "QQ 号须为 5 到 12 位数字，且不以 0 开头"; error.hidden = false; return;
    }
    try {
      const data = await api("/api/me/profile", { method: "POST", body });
      me = data.user;
      toast("资料已保存，之后可用手机号登录");
      viewPublish();
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    }
  };
}

function postCard(it) {
  const img = it.image ? `<img src="${esc(it.image)}" alt="">` : placeholder();
  const feature = featureLine(it);
  return `<a class="post" href="#/item/${encodeURIComponent(it.id)}">
    ${img}
    <div class="post-main">
      <div class="post-title"><span class="type-chip ${esc(it.kind)}">${kindName(it.kind)}</span><strong>${esc(it.title || it.category_cn || "物品")}</strong></div>
      <div class="post-line"><span class="pin" aria-hidden="true"></span><span>${esc(placeText(it))}</span><span class="clock" aria-hidden="true"></span><span>${esc(shortDate(it))}</span></div>
      ${feature ? `<p class="post-desc">${esc(feature)}</p>` : ""}
    </div>
    <span class="state-pill ${esc(it.status || "")}">${esc(it.status_label || "待认领")}</span>
  </a>`;
}

function renderStacks(items) {
  const groups = [];
  const pos = new Map();
  items.forEach(it => {
    const key = `${it.kind}|${it.category}`;
    if (!pos.has(key)) {
      pos.set(key, groups.length);
      groups.push({ key, items: [] });
    }
    groups[pos.get(key)].items.push(it);
  });
  return groups.map(group => {
    if (group.items.length < 2) return postCard(group.items[0]);
    const open = expandedStacks.has(group.key);
    return `<section class="stack-card ${open ? "open" : ""}">
      <div class="stack-bar">
        <button type="button" class="stack-toggle" data-stack-key="${esc(group.key)}">${open ? "收起" : "展开"}</button>
        <span class="stack-count">${group.items.length} 条</span>
      </div>
      ${open ? group.items.map(postCard).join("") : postCard(group.items[0])}
    </section>`;
  }).join("");
}

function categoryOptions(selected) {
  const groups = (meta && meta.groups) || [];
  const parts = [`<option value="">全部</option>`];
  groups.forEach(group => {
    parts.push(`<optgroup label="${esc(group.name)}">`);
    parts.push(`<option value="${esc(group.key)}"${selected === group.key ? " selected" : ""}>${esc(group.name)}全部</option>`);
    group.items.forEach(item => {
      parts.push(`<option value="${esc(item.key)}"${selected === item.key ? " selected" : ""}>${esc(item.name)}</option>`);
    });
    parts.push("</optgroup>");
  });
  return parts.join("");
}

async function viewHall() {
  setChrome("校园失物招领", "校园失物招领", false);
  const saved = loadHall();
  const state = {
    kind: saved.kind === "lost" ? "lost" : "found",
    category: saved.category || "",
    place: saved.place || "",
    when: saved.when || "",
    date_from: saved.date_from || "",
    date_to: saved.date_to || "",
    q: saved.q || "",
  };
  const places = (meta && meta.campus_places) || [];
  document.getElementById("view").innerHTML = `
    <form id="filters" class="filter-card">
      <div class="filter-grid">
        <label>类别<select name="category">${categoryOptions(state.category)}</select></label>
        <label>地点<select name="place"><option value="">全部</option>${places.map(name => `<option value="${esc(name)}"${state.place === name ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></label>
        <label>时间<select name="when">
          <option value="">全部</option>
          <option value="1"${state.when === "1" ? " selected" : ""}>近1天</option>
          <option value="3"${state.when === "3" ? " selected" : ""}>近3天</option>
          <option value="7"${state.when === "7" ? " selected" : ""}>近7天</option>
          <option value="30"${state.when === "30" ? " selected" : ""}>近30天</option>
          <option value="range"${state.when === "range" ? " selected" : ""}>指定日期段</option>
        </select></label>
      </div>
      <div id="date-range" class="date-range" ${state.when === "range" ? "" : "hidden"}>
        <input type="date" name="date_from" value="${esc(state.date_from)}" aria-label="开始日期">
        <span>至</span>
        <input type="date" name="date_to" value="${esc(state.date_to)}" aria-label="结束日期">
      </div>
      <div class="filter-actions">
        <input class="search" name="q" value="${esc(state.q)}" placeholder="搜类别、关键词，或描述物品特征" aria-label="搜索失物信息">
        <button class="btn gold" type="submit">搜索</button>
        <button class="btn ghost" type="button" id="reset-filters">重置</button>
      </div>
    </form>
    <div class="kind-switch" role="group" aria-label="启事类型">
      <button type="button" data-kind="found" aria-pressed="${state.kind === "found"}" class="${state.kind === "found" ? "on" : ""}">拾到</button>
      <button type="button" data-kind="lost" aria-pressed="${state.kind === "lost"}" class="${state.kind === "lost" ? "on" : ""}">丢失</button>
    </div>
    <p class="count-line"><span id="hall-kind-label">${state.kind === "found" ? "拾到信息" : "丢失信息"}</span><span>共 <strong id="hall-count">0</strong> 条</span></p>
    <p class="field-hint" id="search-note" hidden>已按本地语义相似度排序；结果均来自真实启事。</p>
    <div id="list"></div>`;
  const form = document.getElementById("filters");
  const whenSelect = form.querySelector("[name=when]");
  const dateRange = document.getElementById("date-range");
  whenSelect.onchange = () => { dateRange.hidden = whenSelect.value !== "range"; };
  let lastItems = [];
  let lastSearchMode = "exact";
  const paint = (items, total, searchMode = lastSearchMode) => {
    lastItems = items;
    lastSearchMode = searchMode;
    document.getElementById("hall-count").textContent = String(total);
    document.getElementById("search-note").hidden = searchMode !== "semantic";
    const filtered = state.category || state.place || state.when || state.q;
    document.getElementById("list").innerHTML = items.length
      ? renderStacks(items)
      : emptyState(
        filtered ? "没有符合的启事" : (state.kind === "lost" ? "还没有丢失启事" : "还没有拾到启事"),
        filtered ? "换个类别、地点或时间，或发布一条新的。" : "发布一条之后，就会出现在这里。"
      );
    document.querySelectorAll("[data-stack-key]").forEach(btn => {
      btn.onclick = (ev) => {
        ev.preventDefault();
        const key = btn.dataset.stackKey;
        if (expandedStacks.has(key)) expandedStacks.delete(key);
        else expandedStacks.add(key);
        paint(lastItems, total, lastSearchMode);
      };
    });
  };
  const readState = () => {
    const fd = new FormData(form);
    state.category = String(fd.get("category") || "");
    state.place = String(fd.get("place") || "");
    state.when = String(fd.get("when") || "");
    state.date_from = String(fd.get("date_from") || "");
    state.date_to = String(fd.get("date_to") || "");
    state.q = String(fd.get("q") || "").trim();
    saveHall(state);
  };
  const reload = async () => {
    readState();
    if (state.when === "range" && (!state.date_from || !state.date_to)) {
      toast("请选择开始和结束日期");
      return;
    }
    const params = new URLSearchParams();
    params.set("kind", state.kind);
    if (state.category) params.set("category", state.category);
    if (state.place) params.set("place", state.place);
    if (state.q) params.set("q", state.q);
    if (state.when === "range") {
      params.set("date_from", state.date_from);
      params.set("date_to", state.date_to);
    } else if (state.when) params.set("days", state.when);
    const data = await api("/api/items?" + params.toString());
    paint(data.items || [], data.total || 0, data.search_mode || "exact");
  };
  form.onsubmit = (ev) => { ev.preventDefault(); reload().catch(err => toast(err.message)); };
  document.getElementById("reset-filters").onclick = () => {
    state.kind = "found";
    state.category = "";
    state.place = "";
    state.when = "";
    state.date_from = "";
    state.date_to = "";
    state.q = "";
    saveHall(state);
    viewHall();
  };
  document.querySelectorAll(".kind-switch [data-kind]").forEach(btn => {
    btn.onclick = () => {
      state.kind = btn.dataset.kind;
        document.querySelectorAll(".kind-switch [data-kind]").forEach(el => {
          el.classList.toggle("on", el === btn);
          el.setAttribute("aria-pressed", String(el === btn));
        });
        document.getElementById("hall-kind-label").textContent = state.kind === "found" ? "拾到信息" : "丢失信息";
      saveHall(state);
      reload().catch(err => toast(err.message));
    };
  });
  reload().catch(err => {
    document.getElementById("list").innerHTML = emptyState("加载失败", err.message || "请稍后再试。");
  });
}

function viewPublish() {
  if (!token()) { setChrome("失物信息登记", "请先登录", false); needLogin(); return; }
  if (!me || !me.profile_complete) { profileForm(); return; }
  setChrome("失物信息登记", "登录后发布", false);
  const preset = sessionStorage.getItem("shixing-kind") === "found" ? "found" : "lost";
  const groups = (meta && meta.groups) || [];
  const places = (meta && meta.campus_places) || [];
  const whens = (meta && meta.when_labels) || ["近1天", "近3天", "近7天", "近30天"];
  document.getElementById("view").innerHTML = `
    <form id="form" class="sheet form-sheet">
      <p class="field-label">类型 *</p>
      <div class="kind">
        <button type="button" data-k="lost" class="${preset === "lost" ? "on lost" : ""}">我丢了东西</button>
        <button type="button" data-k="found" class="${preset === "found" ? "on found" : ""}">我捡到东西</button>
      </div>
      <p class="field-hint" id="kind-hint"></p>
      <p class="field-label">物品类别 *</p>
      <div class="tax" id="tax">${groups.map(group => `
        <section class="tax-group">
          <h3>${esc(group.name)}</h3>
          <div class="tax-chips">${group.items.map(item => `<button type="button" class="pick" data-cat="${esc(item.key)}">${esc(item.name)}</button>`).join("")}</div>
        </section>`).join("")}</div>
      <div id="custom-wrap" hidden>
        <label for="category-custom">具体物品</label>
        <input id="category-custom" maxlength="20" placeholder="例如：滑板">
      </div>
      <p class="field-label" id="place-label">地点</p>
      <div class="tax-chips" id="places">${places.map(name => `<button type="button" class="pick" data-place="${esc(name)}">${esc(name)}</button>`).join("")}</div>
      <div id="place-text-wrap" hidden>
        <label for="place-text">具体地点</label>
        <input id="place-text" maxlength="40" placeholder="例如：操场东门">
      </div>
      <label for="spot">具体位置（选填）</label>
      <input id="spot" maxlength="80" placeholder="如 教西 A301、教东 B1-301">
      <p class="field-label">大概时间（选填）</p>
      <div class="tax-chips" id="whens">${whens.map(name => `<button type="button" class="pick" data-when="${esc(name)}">${esc(name)}</button>`).join("")}</div>
      <label for="color">颜色（选填）</label>
      <select id="color"><option value="">不填写</option>${(meta.colors || []).map(c => `<option>${esc(c)}</option>`).join("")}</select>
      <label for="desc" id="desc-label">描述（选填）</label>
      <textarea id="desc" maxlength="500" placeholder="补充颜色、特征或经过。大厅只显示一行。"></textarea>
      <div id="found-question-block" class="verify-panel" hidden>
        <label for="verify_question">核验问题（选填）</label>
        <input id="verify_question" maxlength="120" placeholder="例如：伞柄上贴了什么？">
        <p class="field-hint">匹配成功后，对方可以回答。QQ 查看是另一条联系路径，不依赖这个问题。</p>
      </div>
      <label id="image-label">照片（选填）</label>
      <div class="file"><button class="btn ghost" type="button" id="pick">从相册选择</button><span class="meta" id="fname">还没选</span></div>
      <input id="image" type="file" accept="image/*">
      <img id="preview" class="preview" alt="" hidden>
      <div style="height:12px"></div>
      <button class="btn gold" type="submit" id="submit">发布并匹配</button>
    </form>`;
  let kind = preset;
  let category = "";
  let place = "";
  let whenLabel = "";
  const kindHint = document.getElementById("kind-hint");
  const placeLabel = document.getElementById("place-label");
  const qBlock = document.getElementById("found-question-block");
  const descLabel = document.getElementById("desc-label");
  const imageLabel = document.getElementById("image-label");
  const customWrap = document.getElementById("custom-wrap");
  const placeTextWrap = document.getElementById("place-text-wrap");
  const syncKind = () => {
    const found = kind === "found";
    qBlock.hidden = !found;
    descLabel.textContent = found ? "描述 *" : "描述（选填）";
    imageLabel.textContent = found ? "照片 *" : "照片（选填）";
    placeLabel.textContent = found ? "地点 *" : "地点（选填）";
    kindHint.textContent = found
      ? "捡到的东西要填写地点。对方可以在详情里查看你的 QQ，也可以回答核验问题。"
      : "丢失启事用你账号里的 QQ 作为联系方式，不必再填一套联系方式。地点可以不填。";
  };
  document.querySelectorAll("[data-k]").forEach(btn => btn.onclick = () => {
    kind = btn.dataset.k;
    sessionStorage.setItem("shixing-kind", kind);
    document.querySelectorAll("[data-k]").forEach(b => { b.className = b === btn ? "on " + b.dataset.k : ""; });
    syncKind();
  });
  document.querySelectorAll("[data-cat]").forEach(btn => btn.onclick = () => {
    category = btn.dataset.cat;
    document.querySelectorAll("[data-cat]").forEach(el => el.classList.toggle("on", el === btn));
    customWrap.hidden = category !== "other";
  });
  document.querySelectorAll("[data-place]").forEach(btn => btn.onclick = () => {
    place = place === btn.dataset.place ? "" : btn.dataset.place;
    document.querySelectorAll("[data-place]").forEach(el => el.classList.toggle("on", place && el.dataset.place === place));
    placeTextWrap.hidden = place !== "其他";
  });
  document.querySelectorAll("[data-when]").forEach(btn => btn.onclick = () => {
    whenLabel = whenLabel === btn.dataset.when ? "" : btn.dataset.when;
    document.querySelectorAll("[data-when]").forEach(el => el.classList.toggle("on", whenLabel && el.dataset.when === whenLabel));
  });
  syncKind();
  document.getElementById("pick").onclick = () => document.getElementById("image").click();
  document.getElementById("image").onchange = () => {
    const file = document.getElementById("image").files[0];
    document.getElementById("fname").textContent = file ? file.name : "还没选";
    const img = document.getElementById("preview");
    if (!file) { img.hidden = true; return; }
    img.src = URL.createObjectURL(file);
    img.hidden = false;
  };
  document.getElementById("form").onsubmit = async (ev) => {
    ev.preventDefault();
    if (!category) { toast("请选择物品类别"); return; }
    if (kind === "found" && !place) { toast("捡到的东西请填写地点"); return; }
    if (kind === "found" && !document.getElementById("desc").value.trim()) { toast("捡到的东西请填写基本描述"); return; }
    if (kind === "found" && !document.getElementById("image").files.length) { toast("捡到的东西请上传照片"); return; }
    if (place === "其他" && !document.getElementById("place-text").value.trim()) {
      toast("选择「其他」时请填写具体地点"); return;
    }
    const fd = new FormData();
    fd.set("kind", kind);
    fd.set("category", category);
    fd.set("category_custom", category === "other" ? document.getElementById("category-custom").value.trim() : "");
    fd.set("place", place);
    fd.set("place_text", place === "其他" ? document.getElementById("place-text").value.trim() : "");
    fd.set("spot", document.getElementById("spot").value.trim());
    fd.set("when_label", whenLabel);
    fd.set("color", document.getElementById("color").value);
    fd.set("desc", document.getElementById("desc").value.trim());
    fd.set("verify_question", kind === "found" ? document.getElementById("verify_question").value.trim() : "");
    const file = document.getElementById("image").files[0];
    if (file) fd.set("image", file);
    const btn = document.getElementById("submit");
    btn.disabled = true;
    btn.textContent = "正在和其他人的启事匹配…";
    try {
      const data = await api("/api/items", { method: "POST", body: fd });
      const top = (data.matches || [])[0];
      toast(top && top.score >= (health.threshold || 0.55) ? "已发布，匹配结果在消息里" : "已发布，暂时没有过线的结果");
      go("matches/" + encodeURIComponent(data.item.id));
    } catch (err) {
      if (String(err.message || "").includes("补全")) {
        if (me) me.profile_complete = false;
        profileForm();
        return;
      }
      toast(err.message);
      btn.disabled = false;
      btn.textContent = "发布并匹配";
    }
  };
}

function steps(n) {
  return `<div class="steps">${["发布", "匹配", "消息", "核验"].map((label, i) => `<div class="${i < n ? "on" : ""}"><b>0${i + 1}</b>${label}</div>`).join("")}</div>`;
}

async function viewMatches(itemId) {
  setChrome("匹配结果", "自动匹配，仅供参考", true);
  const data = await api("/api/items/" + encodeURIComponent(itemId) + "/matches");
  const rows = data.matches || [];
  document.getElementById("view").innerHTML = `
    ${data.item.mine ? steps(2) : ""}
    <div class="sheet"><h2>${esc(data.item.title)}</h2><p class="meta">这是辅助结果，已尽量推送到「消息」。${health.clip_ready ? "分数来自照片内容，以及品类、颜色、地点、时间和文字。" : "分数来自品类、颜色、地点、时间和文字。"} 联系对方请到详情查看 QQ。</p></div>
    ${rows.length ? rows.map((row, i) => matchCard(row, i === 0)).join("") : emptyState("还没有比较接近的启事", "对面发布之后，接近的结果会出现在这里，并推送到消息。")}
    <button class="btn ghost" type="button" id="to-inbox">打开消息</button>`;
  document.getElementById("to-inbox").onclick = () => go("inbox");
}
function matchCard(row, best) {
  const it = row.item;
  const hot = row.score >= (health.threshold || 0.55);
  const img = it.image ? `<img src="${esc(it.image)}" alt="">` : placeholder();
  return `<article class="card ${best ? "best" : ""}"><div class="match pad">${img}<div>
      <div class="score">${pct(row.score)}</div>
      <h2>${esc(it.title)}</h2>
      <div class="meta">${esc(placeText(it))} · ${esc(shortDate(it))}</div>
      <div class="tags"><span class="tag ${esc(it.kind)}">${kindName(it.kind)}</span>
        ${hot ? `<span class="tag hot">已通知双方</span>` : `<span class="tag">未达通知线</span>`}
        ${(row.reasons || []).map(r => `<span class="tag">${esc(r.label)}</span>`).join("")}
      </div></div></div>
    <div class="pad" style="padding-top:0"><a class="btn ${best ? "gold" : "ghost"}" href="#/item/${encodeURIComponent(it.id)}">${best ? "查看详情" : "查看这条"}</a></div>
  </article>`;
}

async function viewItem(itemId) {
  setChrome("信息详情", "请先核对特征，再联系", true);
  const data = await api("/api/items/" + encodeURIComponent(itemId));
  const it = data.item;
  const gate = data.claim_gate || {};
  const reviews = data.reviews || [];
  const path = data.contact_path || {};
  const img = it.image ? `<img class="detail-photo" src="${esc(it.image)}" alt="">` : "";
  const dateText = (it.time || it.created_at || "").slice(0, 10);
  let claimHtml = "";
  if (it.mine && it.kind === "found") {
    if (reviews.length) {
      claimHtml = reviews.map(r => `
        <section class="sheet review-card" data-claim="${esc(r.id)}">
          <span class="status-pill pending">待确认</span>
          <h2>核对对方的回答</h2>
          <div class="question-callout"><span class="q-label">你留下的问题</span><strong>${esc(r.question || gate.question || "（未留下具体问题）")}</strong></div>
          <p class="meta" style="margin-bottom:6px"><strong>${esc(r.claimer_name || "对方")}</strong> 的回答</p>
          <div class="answer-box">${esc(r.answer || "")}</div>
          <div class="review-actions">
            <button class="btn approve" type="button" data-act="approve">通过</button>
            <button class="btn reject" type="button" data-act="reject">不通过</button>
          </div>
          <div class="claim-msg"></div>
        </section>`).join("");
    } else if (gate.has_question) {
      claimHtml = `<section class="sheet"><span class="status-pill waiting">已设置问题</span><h2>你的核验问题</h2><div class="question-callout"><span class="q-label">对方匹配成功后会看到</span><strong>${esc(gate.question)}</strong></div><p class="field-hint">这是辅助核验。对方也可以直接查看你的 QQ。</p></section>`;
    }
  } else if (!it.mine && it.kind === "found" && it.status !== "claimed") {
    const mine = gate.my_claim;
    if (mine && mine.status === "pending") {
      claimHtml = `<section class="sheet"><span class="status-pill pending">等待确认</span><h2>回答已送出</h2><p class="field-hint">请等待捡到的人确认。你也可以先查看对方 QQ。</p><div class="answer-box">${esc(mine.answer || "")}</div></section>`;
    } else if (mine && mine.status === "rejected") {
      claimHtml = `<section class="sheet"><span class="status-pill rejected">未通过</span><h2>可以再试一次</h2><p class="warn">捡到的人没有通过你的上次回答。</p>
        ${gate.can_answer ? `<form id="claim" class="claim-form"><div class="question-callout"><span class="q-label">核验问题</span><strong>${esc(gate.question || "")}</strong></div><label>重新回答</label><textarea name="answer" required maxlength="200" placeholder="再核对后写下回答"></textarea><div class="sticky-actions"><button class="btn gold" type="submit">再次提交</button></div><div id="claim-msg"></div></form>` : ""}
      </section>`;
    } else if (gate.can_answer) {
      claimHtml = `<section class="sheet"><span class="status-pill waiting">匹配已成功</span><h2>回答核验问题</h2>
        <div class="question-callout"><span class="q-label">对方留下的问题</span><strong>${esc(gate.question || "请说明为什么这是你的")}</strong></div>
        <form id="claim" class="claim-form">
          <label>你的回答</label>
          <textarea name="answer" required maxlength="200" placeholder="写下只有失主知道的细节"></textarea>
          <div class="sticky-actions"><button class="btn gold" type="submit">提交给捡到的人</button></div>
          <div id="claim-msg"></div>
        </form>
      </section>`;
    } else if (gate.need_match) {
      claimHtml = `<section class="sheet"><h2>核验问题还不能看</h2><p class="field-hint">匹配成功后才能回答核验问题。你也可以直接查看对方 QQ。先发布寻物，或打开消息里的匹配提示。</p></section>`;
    }
  }
  const revealLabel = !token() ? "登录后查看 QQ 号" : (path.self ? "查看我的 QQ" : "查看 QQ 号");
  document.getElementById("view").innerHTML = `
    <article class="detail-card">
      <div class="detail-head">
        ${it.image ? `<img src="${esc(it.image)}" alt="">` : placeholder()}
        <div>
          <h2>${esc(it.title || it.category_cn || "物品")}</h2>
          <p class="meta"><span class="type-chip ${esc(it.kind)}">${kindName(it.kind)}</span> 编号 ${esc(it.id)}</p>
        </div>
      </div>
      ${img}
      <dl class="facts">
        <div><dt>类别</dt><dd>${esc(it.group_name || it.category_cn || "—")}</dd></div>
        <div><dt>状态</dt><dd>${esc(it.status_label || "待认领")}</dd></div>
        <div><dt>地点</dt><dd>${esc(it.place || "未填")}</dd></div>
        <div><dt>位置</dt><dd>${esc(it.spot || "未填")}</dd></div>
        <div><dt>日期</dt><dd>${esc(dateText || "—")}</dd></div>
        <div><dt>时间</dt><dd>${esc(it.when_label || "未填")}</dd></div>
      </dl>
      ${it.desc ? `<p class="detail-desc">${esc(it.desc)}</p>` : ""}
      <section class="qq-box" id="qq-box">
        <div class="qq-top"><span>联系方式</span><span id="qq-state">未查看</span></div>
        <p class="qq-result" id="qq-result" hidden></p>
        <button class="btn ghost" type="button" id="reveal-qq" ${path.available || !token() ? "" : "disabled"}>${esc(revealLabel)}</button>
        <p class="field-hint" id="qq-hint">${path.available ? "每小时最多查看 3 条。QQ 号不会出现在大厅卡片上。" : "对方还没有留下 QQ 号。"}</p>
      </section>
      ${it.contact && !it.contact_locked ? `<div class="open">核验通过后的另留联系方式：${esc(it.contact)}</div>` : ""}
    </article>
    ${claimHtml}
    <button class="btn ghost" type="button" id="see">查看自动匹配</button>
    ${it.mine ? '<button class="btn reject" type="button" id="delete-item">删除这条启事</button>' : ""}
    <button class="btn ghost" type="button" id="back-list">返回列表</button>
    <p class="foot-note">本站为西工大学生自建的拾星 LostLink，非学校官方平台。自动匹配只作辅助，不介入物品归属。请勿向任何人转账或提供验证码。</p>`;
  document.getElementById("see").onclick = () => go("matches/" + encodeURIComponent(it.id));
  document.getElementById("back-list").onclick = () => go("hall");
  const deleteButton = document.getElementById("delete-item");
  if (deleteButton) deleteButton.onclick = async () => {
    if (!window.confirm("确定删除这条启事吗？删除后无法恢复，相关匹配消息也会一并删除。")) return;
    deleteButton.disabled = true;
    try {
      await api("/api/items/" + encodeURIComponent(it.id), { method: "DELETE" });
      toast("启事已删除");
      go("hall");
    } catch (err) {
      toast(err.message || "删除失败，请稍后重试");
      deleteButton.disabled = false;
    }
  };
  const reveal = document.getElementById("reveal-qq");
  if (reveal) reveal.onclick = async () => {
    if (!token()) { go("login"); return; }
    reveal.disabled = true;
    try {
      const res = await api("/api/items/" + encodeURIComponent(it.id) + "/reveal-qq", { method: "POST" });
      const result = document.getElementById("qq-result");
      result.hidden = false;
      result.textContent = (res.self ? "你的 QQ 号：" : "QQ 号：") + res.qq;
      document.getElementById("qq-state").textContent = "已查看";
      result.scrollIntoView({ block: "center", behavior: "smooth" });
      const hint = document.getElementById("qq-hint");
      if (res.self) hint.textContent = "同学在详情里看到的是这个号码。大厅卡片不会出现 QQ。";
      else if (res.remaining === 0) hint.textContent = "本小时的 3 次查看已用完。";
      else hint.textContent = `已查看。本小时还可查看 ${res.remaining} 条。`;
    } catch (err) {
      toast(err.message);
      const hint = document.getElementById("qq-hint");
      if (hint) hint.textContent = err.message;
      reveal.disabled = false;
    }
  };
  document.querySelectorAll(".review-card").forEach(card => {
    card.querySelectorAll("[data-act]").forEach(btn => btn.onclick = async () => {
      const act = btn.dataset.act;
      btn.disabled = true;
      try {
        await api("/api/claims/" + encodeURIComponent(card.dataset.claim) + "/review", {
          method: "POST",
          body: { action: act },
        });
        toast(act === "approve" ? "已通过" : "已标记不通过");
        refreshBadge();
        viewItem(itemId);
      } catch (err) {
        toast(err.message);
        btn.disabled = false;
      }
    });
  });
  const form = document.getElementById("claim");
  if (!form) return;
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    if (!token()) { go("login"); return; }
    const answer = form.querySelector("[name=answer]");
    try {
      const res = await api("/api/items/" + encodeURIComponent(it.id) + "/claim", {
        method: "POST",
        body: { answer: answer.value },
      });
      const box = document.getElementById("claim-msg");
      if (box) box.innerHTML = `<div class="okline" style="margin-top:12px">${esc(res.message)}</div>`;
      toast(res.pending ? "已提交，等待确认" : (res.message || "已提交"));
      refreshBadge();
      viewItem(itemId);
    } catch (err) { toast(err.message); }
  };
}

async function viewInbox(data = null) {
  setChrome("消息", "自动匹配会推到这里", false);
  if (!token()) { needLogin(); return; }
  data = data || await api("/api/notifications");
  const notes = data.notifications || [];
  const head = `<div class="section-label"><strong>我的消息</strong><span>匹配辅助 · 核验</span></div>
    <p class="assist-note">接近的启事会推到这里，方便你接着核对。QQ 不写在消息里，请打开详情查看。</p>`;
  document.getElementById("view").innerHTML = notes.length ? head + notes.map(n => {
      const kind = noteKind(n);
      const scoreBit = Number(n.score) > 0 ? ` · ${pct(n.score)}` : "";
      return `
    <a class="note-card note-${kind} ${n.read ? "" : "unread"}" href="#/item/${encodeURIComponent(n.match_item_id || n.item_id)}" data-read="${esc(n.id)}">
      <div class="note-top"><span class="note-pill ${kind}">${noteKindLabel(kind)}</span><span class="meta">${esc(n.created_at || "")}${scoreBit}</span></div>
      <h2>${esc(n.title)}</h2><p>${esc(n.body)}</p>
    </a>`;
    }).join("") : head + emptyState("还没有消息", "发布之后，自动匹配过线的结果会出现在这里。");
  document.querySelectorAll("[data-read]").forEach(el => el.addEventListener("click", () => {
    api("/api/notifications/" + el.dataset.read + "/read", { method: "POST" }).then(refreshBadge).catch(() => {});
  }));
}

async function render() {
  const route = parseRoute();
  const view = document.getElementById("view");
  view.innerHTML = `<div class="empty muted">加载中…</div>`;
  try {
    if (route.name === "login") authForm("login");
    else if (route.name === "register") authForm("register");
    else if (route.name === "publish") viewPublish();
    else if (route.name === "inbox") await viewInbox();
    else if (route.name === "matches" && route.id) await viewMatches(route.id);
    else if (route.name === "item" && route.id) await viewItem(route.id);
    else await viewHall();
  } catch (err) {
    view.innerHTML = emptyState("加载失败", err.message || "请稍后再试。");
  }
  refreshBadge();
}

async function boot() {
  try {
    health = await api("/api/health");
    const mode = document.getElementById("mode");
    mode.hidden = true;
    meta = await api("/api/meta");
  } catch (err) {
    const mode = document.getElementById("mode");
    mode.hidden = false;
    mode.textContent = "连不上共享服务";
    document.getElementById("view").innerHTML = emptyState("连不上共享服务", (err.message || "请求没有完成") + "。请确认服务器已经启动。");
    return;
  }
  if (token()) {
    try { me = await api("/api/me"); } catch (e) { me = null; }
  }
  syncAccountButtons();
  startNotificationPolling();
  document.getElementById("bar-publish").onclick = () => go(token() ? "publish" : "login");
  document.getElementById("bar-auth").onclick = () => {
    if (!me) { go("login"); return; }
    setToken("");
    me = null;
    toast("已退出");
    syncAccountButtons();
    go("hall");
  };
  document.querySelectorAll(".tabs button").forEach(btn => btn.onclick = () => go(btn.dataset.tab === "hall" ? "hall" : btn.dataset.tab));
  document.getElementById("back").onclick = () => history.length > 1 ? history.back() : go("hall");
  window.addEventListener("hashchange", render);
  if (!location.hash) location.hash = "#/hall";
  else render();
}
boot();






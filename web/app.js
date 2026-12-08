/* 拾星手机网页。启事存在共享服务器上，换一台手机登录同一个账号也能看到。 */
const TOKEN_KEY = "shixing-token";
let meta = null;
let me = null;
let health = null;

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
function nowStr() {
  const d = new Date();
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function kindName(k) { return k === "lost" ? "寻物" : "招领"; }
function placeText(it) { return [it.place, it.spot].filter(Boolean).join(" · ") || "地点未填"; }
function pct(s) { return Math.round(Number(s) * 100) + "%"; }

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
function setChrome(title, sub, showBack) {
  document.getElementById("bar-name").textContent = "拾星";
  document.getElementById("bar-sub").textContent = title === "拾星" ? (sub || (me ? me.nickname : "请登录")) : title;
  document.getElementById("back").hidden = !showBack;
  const name = parseRoute().name;
  const tab = { hall: "hall", publish: "publish", inbox: "inbox" }[name] || "";
  document.querySelectorAll(".tabs button").forEach(btn => btn.classList.toggle("active", btn.dataset.tab === tab));
}
async function refreshBadge() {
  const badge = document.getElementById("badge");
  if (!token()) { badge.hidden = true; return; }
  try {
    const data = await api("/api/notifications");
    badge.hidden = !data.unread;
    badge.textContent = String(data.unread);
  } catch (e) { badge.hidden = true; }
}
function needLogin() {
  document.getElementById("view").innerHTML = `
    <section class="hero"><h1>先登录再发布</h1><p>大厅谁都能看。登录后才能发布、收消息和认领。</p></section>
    <div class="stack">
      <button class="btn gold" type="button" id="to-login">登录</button>
      <button class="btn ghost" type="button" id="to-reg">注册</button>
    </div>`;
  document.getElementById("to-login").onclick = () => go("login");
  document.getElementById("to-reg").onclick = () => go("register");
}

function newPasswordOk(password) {
  return password.length >= 8 && password.length <= 128 && /[A-Za-z]/.test(password) && /[0-9]/.test(password);
}

function authForm(mode) {
  const registering = mode === "register";
  const secure = location.protocol === "https:" || ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const title = registering ? "创建拾星账号" : "登录拾星";
  const description = registering ? "注册后用学号登录，不用另取昵称。" : "新账号用学号登录；旧账号可切换为昵称登录。";
  setChrome(registering ? "注册" : "登录", "", false);
  const identity = registering ? `
    <label for="auth-name">姓名</label>
    <input id="auth-name" name="real_name" autocomplete="name" required minlength="2" maxlength="50" placeholder="请输入姓名">
    <label for="auth-student">学号</label>
    <input id="auth-student" name="student_id" autocomplete="username" autocapitalize="characters" spellcheck="false" required minlength="4" maxlength="24" placeholder="请输入学号">
    <label for="auth-phone">手机号</label>
    <input id="auth-phone" name="phone" type="tel" autocomplete="tel" required maxlength="24" placeholder="请输入手机号" aria-describedby="auth-phone-hint">
    <p id="auth-phone-hint" class="field-hint">非中国大陆手机号请加国际区号（如 +65）。</p>
    <label for="auth-qq">QQ 号</label>
    <input id="auth-qq" name="qq" inputmode="numeric" pattern="[1-9][0-9]{4,11}" required minlength="5" maxlength="12" placeholder="请输入 QQ 号">` : `
    <label for="auth-method">登录方式</label>
    <select id="auth-method" name="method">
      <option value="student">学号登录</option>
      <option value="nickname">昵称登录（旧账号）</option>
    </select>
    <label id="auth-identifier-label" for="auth-identifier">学号</label>
    <input id="auth-identifier" name="identifier" required maxlength="24" autocomplete="username" spellcheck="false" placeholder="请输入学号">`;
  document.getElementById("view").innerHTML = `
    <section class="hero"><h1>${title}</h1><p>${description}</p></section>
    <form id="auth" class="sheet form-sheet account-form">
      <p class="hint account-transport" id="auth-transport" role="status" hidden>当前连接不是 HTTPS。请通过安全地址注册或使用学号登录。</p>
      <fieldset id="auth-fields" class="account-fields">
        ${identity}
        <label for="auth-password">密码</label>
        <input id="auth-password" name="password" required minlength="${registering ? 8 : 1}" ${registering ? 'maxlength="128" aria-describedby="auth-password-hint"' : ""} type="password" autocomplete="${registering ? "new-password" : "current-password"}" placeholder="${registering ? "设置密码" : "请输入密码"}">
        ${registering ? '<p id="auth-password-hint" class="field-hint">8 到 128 位，至少包含一个字母和一个数字。</p><p class="field-hint account-privacy">注册资料不会显示在大厅、启事或消息里。发布启事时，可另外填写愿意在认领通过后分享的联系方式。</p>' : ""}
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
  const method = document.getElementById("auth-method");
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
    const student = registering || method.value === "student";
    const blocked = student && !secure;
    notice.hidden = !blocked;
    submit.disabled = blocked || submitting;
    if (registering) {
      document.getElementById("auth-fields").disabled = blocked;
    } else {
      const identifier = document.getElementById("auth-identifier");
      const label = student ? "学号" : "昵称";
      document.getElementById("auth-identifier-label").textContent = label;
      identifier.placeholder = "请输入" + label;
      identifier.maxLength = student ? 24 : 40;
      identifier.autocapitalize = student ? "characters" : "none";
      identifier.disabled = blocked;
      passwordInput.disabled = blocked;
    }
  }
  if (method) {
    if (!secure) method.value = "nickname";
    method.onchange = () => { showError(""); updateAccess(); };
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
      const student_id = read("student_id").trim();
      const phone = read("phone").trim();
      const qq = read("qq").trim();
      if (Array.from(real_name).length < 2) { showError("请填写姓名"); return; }
      if (!/^[A-Za-z0-9][A-Za-z0-9-]{2,22}[A-Za-z0-9]$/.test(student_id)) {
        showError("学号须为 4 到 24 位字母、数字或中间带连字符"); return;
      }
      if (!newPasswordOk(password)) {
        showError("密码须为 8 到 128 位，并且同时包含字母和数字"); return;
      }
      endpoint = "/api/auth/register";
      body = { real_name, student_id, phone, qq, password };
    } else if (method.value === "student") {
      endpoint = "/api/auth/student-login";
      body = { student_id: read("identifier").trim(), password };
    } else {
      endpoint = "/api/auth/login";
      body = { nickname: read("identifier").trim(), password };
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

function card(it) {
  const img = it.image ? `<img src="${esc(it.image)}" alt="">` : `<div class="ph">${esc((it.category_cn || "物").slice(0, 1))}</div>`;
  return `<a class="card card-row" href="#/item/${encodeURIComponent(it.id)}">${img}
    <div class="body">
      <h2>${esc(it.title)}</h2>
      <div class="meta">${esc(placeText(it))} · ${esc(it.display_name || "")}</div>
      <div class="tags">
        <span class="tag ${esc(it.kind)}">${kindName(it.kind)}</span>
        <span class="tag">${esc((it.color || "") + (it.category_cn || ""))}</span>
      </div>
    </div></a>`;
}

async function viewHall() {
  setChrome("拾星", "大家的失物在一起", false);
  const list = await api("/api/items");
  document.getElementById("view").innerHTML = `
    <section class="hero">
      <h1>把落下的东西送回去</h1>
      <p>${me ? "你是 " + esc(me.nickname) + "。" : "还没登录。"} 大厅里的启事来自所有打开这个服务的人。</p>
      <div class="row">
        <button class="btn lost" type="button" id="go-lost">我丢了</button>
        <button class="btn found" type="button" id="go-found">我捡到了</button>
      </div>
    </section>
    <p class="note">${esc((health && health.note) || "")}</p>
    <div class="section-label"><strong>启事广场</strong><span>搜索 · 筛选</span></div>
    <input class="search" id="q" placeholder="搜雨伞、图书馆、耳机">
    <div class="filters">
      <button class="chip on" type="button" data-kind="">全部</button>
      <button class="chip" type="button" data-kind="lost">寻物</button>
      <button class="chip" type="button" data-kind="found">招领</button>
    </div>
    <div id="list" class="hall-list"></div>
    <div class="account-action">${me ? `<button class="btn ghost" type="button" id="logout">退出登录</button>` : `<button class="btn gold" type="button" id="login">登录 / 注册</button>`}</div>
  `;
  let kind = "";
  const paint = (items) => {
    if (items.length) {
      document.getElementById("list").innerHTML = items.map(card).join("");
    } else {
      const q = (document.getElementById("q") && document.getElementById("q").value.trim()) || "";
      document.getElementById("list").innerHTML = (q || kind)
        ? emptyState("没有符合的启事", "换个关键词，或看看全部分类。")
        : emptyState("大厅还是安静的", "发布一份寻找或拾到，启事就会出现在这里。");
    }
  };
  paint(list.items || []);
  const reload = async () => {
    const q = document.getElementById("q").value.trim();
    const params = new URLSearchParams();
    if (kind) params.set("kind", kind);
    if (q) params.set("q", q);
    const data = await api("/api/items?" + params.toString());
    paint(data.items || []);
  };
  document.getElementById("q").addEventListener("input", () => { clearTimeout(reload._t); reload._t = setTimeout(reload, 250); });
  document.querySelectorAll("[data-kind]").forEach(btn => btn.onclick = () => {
    kind = btn.dataset.kind;
    document.querySelectorAll(".chip").forEach(c => c.classList.toggle("on", c === btn));
    reload();
  });
  document.getElementById("go-lost").onclick = () => { sessionStorage.setItem("shixing-kind", "lost"); go(token() ? "publish" : "login"); };
  document.getElementById("go-found").onclick = () => { sessionStorage.setItem("shixing-kind", "found"); go(token() ? "publish" : "login"); };
  const logout = document.getElementById("logout");
  if (logout) logout.onclick = () => { setToken(""); me = null; toast("已退出"); render(); };
  const login = document.getElementById("login");
  if (login) login.onclick = () => go("login");
}

async function viewPublish() {
  if (!token()) { setChrome("发布", "", false); needLogin(); return; }
  setChrome("发布", "写完就和其他人匹配", false);
  const preset = sessionStorage.getItem("shixing-kind") === "found" ? "found" : "lost";
  document.getElementById("view").innerHTML = `
    <div class="section-label"><strong>写一份启事</strong><span>发布后自动匹配</span></div>
    <form id="form" class="sheet form-sheet">
      <div class="kind">
        <button type="button" data-k="lost" class="${preset === "lost" ? "on lost" : ""}">我丢了</button>
        <button type="button" data-k="found" class="${preset === "found" ? "on found" : ""}">我捡到了</button>
      </div>
      <label>品类</label>
      <select name="category" required><option value="">请选择</option>${meta.categories.map(c => `<option value="${esc(c.key)}">${esc(c.name)}</option>`).join("")}</select>
      <label>颜色</label>
      <select name="color"><option value="">请选择</option>${meta.colors.map(c => `<option>${esc(c)}</option>`).join("")}</select>
      <label for="place" id="place-label">地点</label>
      <input name="place" id="place" required maxlength="80" placeholder="例如：图书馆二楼" autocomplete="off">
      <p class="field-hint">直接填写具体位置，不用从列表里选。</p>
      <label>时间</label>
      <input name="time" value="${esc(nowStr())}">
      <label for="desc">物品基本信息（必填）</label>
      <textarea id="desc" name="desc" required maxlength="500" placeholder="物品名称、外观或明显特征"></textarea>
      <label id="photo-label" for="image">照片</label>
      <div class="file"><button class="btn ghost" type="button" id="pick">从相册选择</button><span class="meta" id="fname">还没选</span></div>
      <input id="image" type="file" accept="image/*">
      <img id="preview" class="preview" alt="" hidden>
      <div style="height:12px"></div>
      <button class="btn gold" type="submit" id="submit">发布并匹配</button>
    </form>`;
  let kind = preset;
  const syncKind = () => {
    const found = kind === "found";
    document.getElementById("place").required = found;
    document.getElementById("place-label").textContent = found ? "拾获地点（必填）" : "丢失地点（选填）";
    document.getElementById("photo-label").textContent = found ? "物品照片（必填）" : "物品照片（选填）";
    const photo = document.getElementById("image");
    if (found) photo.setAttribute("capture", "environment"); else photo.removeAttribute("capture");
    document.getElementById("pick").textContent = found ? "拍摄物品照片" : "选择照片";
  };
  document.querySelectorAll("[data-k]").forEach(btn => btn.onclick = () => {
    kind = btn.dataset.k;
    document.querySelectorAll("[data-k]").forEach(b => { b.className = b === btn ? "on " + b.dataset.k : ""; });
    syncKind();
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
    const fd = new FormData(ev.target);
    fd.set("kind", kind);
    fd.set("place", String(fd.get("place") || "").trim());
    const file = document.getElementById("image").files[0];
    if (kind === "found" && !file) { toast("请拍摄物品照片"); return; }
    if (file) fd.set("image", file);
    fd.set("title", String(fd.get("desc")).trim().slice(0, 40));
    const btn = document.getElementById("submit");
    btn.disabled = true;
    btn.textContent = "正在和其他人的启事匹配…";
    try {
      const data = await api("/api/items", { method: "POST", body: fd });
      const top = (data.matches || [])[0];
      toast(top && top.score >= (health.threshold || 0.55) ? "已匹配到别人的启事" : "已发布，暂时没有过线的结果");
      go("item/" + encodeURIComponent(data.item.id));
    } catch (err) {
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
  setChrome("匹配", "来自其他同学", true);
  const data = await api("/api/items/" + encodeURIComponent(itemId) + "/matches");
  const rows = data.matches || [];
  document.getElementById("view").innerHTML = `
    ${data.item.mine ? steps(2) : ""}
    <div class="sheet"><h2>${esc(data.item.title)}</h2><p class="meta">${esc(health.mode)}。${health.clip_ready ? "分数来自照片内容，以及品类、颜色、地点、时间和文字。" : "分数来自品类、颜色、地点、时间和文字。"}</p></div>
    ${rows.length ? rows.map((row, i) => matchCard(row, i === 0)).join("") : emptyState("还没有比较接近的启事", "对面发布之后，接近的结果会出现在这里。")}
    <button class="btn ghost" type="button" id="to-inbox">打开消息</button>`;
  document.getElementById("to-inbox").onclick = () => go("inbox");
}
function matchCard(row, best) {
  const it = row.item;
  const hot = row.score >= (health.threshold || 0.55);
  const img = it.image ? `<img src="${esc(it.image)}" alt="">` : `<div class="ph">${esc((it.category_cn || "物").slice(0, 1))}</div>`;
  return `<article class="card ${best ? "best" : ""}"><div class="match pad">${img}<div>
      <div class="score">${pct(row.score)}</div>
      <h2>${esc(it.title)}</h2>
      <div class="meta">${esc(placeText(it))} · ${esc(it.display_name || "")}</div>
      <div class="tags"><span class="tag ${esc(it.kind)}">${kindName(it.kind)}</span>
        ${hot ? `<span class="tag hot">疑似匹配</span>` : `<span class="tag">未达通知线</span>`}
        ${(row.reasons || []).map(r => `<span class="tag">${esc(r.label)}</span>`).join("")}
      </div></div></div>
    <div class="pad" style="padding-top:0"><a class="btn ${best ? "gold" : "ghost"}" href="#/item/${encodeURIComponent(it.id)}">${best ? "查看启事" : "查看这条"}</a></div>
  </article>`;
}

async function viewItem(itemId) {
  setChrome("详情", "", true);
  const data = await api("/api/items/" + encodeURIComponent(itemId));
  const it = data.item;
  const connection = data.connection;
  const controls = it.mine ? "" : connection?.status === "accepted"
    ? '<button class="btn gold" id="chat-action">打开聊天</button>'
    : connection?.status === "pending"
    ? (connection.incoming ? '<button class="btn gold" id="requests">处理对方的申请</button>' : '<p>已申请，等待对方通过</p>')
    : connection?.status === "rejected" ? '<p>添加申请未通过</p>' : '<button class="btn gold" id="add-peer">添加对方</button>';
  const view = document.getElementById("view");
  view.innerHTML = `<article class="card card-detail">
    ${it.image ? `<img src="${esc(it.image)}" alt="物品照片">` : ""}
    <div class="body"><span class="tag">${kindName(it.kind)}</span><h2>${esc(it.title)}</h2>
    <p>${esc(it.desc === it.title ? "" : it.desc)}</p><p class="meta">${esc(it.display_name)} · ${esc(placeText(it))} · ${esc(it.time)}</p>
    ${controls}</div></article>`;
  const add = view.querySelector("#add-peer");
  if (add) add.onclick = async () => {
    if (!token()) { go("login"); return; }
    add.disabled = true;
    try {
      await api("/api/items/" + encodeURIComponent(itemId) + "/connect", {method: "POST"});
      await viewItem(itemId);
    } catch (err) { add.disabled = false; toast(err.message); }
  };
  if (view.querySelector("#chat-action")) view.querySelector("#chat-action").onclick = () => go("chat/" + encodeURIComponent(connection.id));
  if (view.querySelector("#requests")) view.querySelector("#requests").onclick = () => go("inbox");
}

let chatTimer;
async function viewChat(key) {
  if (!token()) { needLogin(); return; }
  const path = "/api/connections/" + encodeURIComponent(key) + "/messages";
  const current = () => parseRoute().name === "chat" && parseRoute().id === key;
  const initial = await api(path);
  if (!current()) return;
  setChrome(initial.peer, "", true);
  const view = document.getElementById("view");
  view.innerHTML = `<section class="sheet"><h2>与 ${esc(initial.peer)} 聊天</h2>
    <div id="history" aria-live="polite"></div>
    <form id="compose"><label for="message">消息</label><textarea id="message" required maxlength="2000"></textarea>
    <button class="btn gold">发送</button></form></section>`;
  const history = view.querySelector("#history");
  const paint = data => {
    history.innerHTML = data.messages.map(m => `<p class="chat-line"><b>${m.mine ? "我" : esc(data.peer)}</b> <small>${esc(m.time)}</small><br>${esc(m.content)}</p>`).join("") || "<p>开始聊天吧。</p>";
  };
  paint(initial);
  const poll = async () => {
    if (!current() || !history.isConnected) return;
    try { const data = await api(path); if (current()) paint(data); } catch (err) { if (current()) toast(err.message); }
    if (current() && history.isConnected) chatTimer = setTimeout(poll, 3500);
  };
  chatTimer = setTimeout(poll, 3500);
  view.querySelector("#compose").onsubmit = async ev => {
    ev.preventDefault();
    const field = view.querySelector("#message");
    const button = ev.target.querySelector("button");
    button.disabled = true;
    try {
      await api(path, {method: "POST", body: {content: field.value}});
      field.value = "";
      const data = await api(path);
      if (current()) paint(data);
    } catch (err) { toast(err.message); } finally { button.disabled = false; }
  };
}

async function viewInbox() {
  setChrome("消息", "只推给你自己", false);
  if (!token()) { needLogin(); return; }
  const data = await api("/api/notifications");
  const notes = data.notifications || [];
  const head = `<div class="section-label"><strong>我的消息</strong><span>推荐 · 申请 · 聊天</span></div>`;
  document.getElementById("view").innerHTML = notes.length ? head + notes.map(n => {
      const kind = noteKind(n);
      const scoreBit = Number(n.score) > 0 ? ` · ${pct(n.score)}` : "";
      return `
    <a class="note-card note-${kind} ${n.read ? "" : "unread"}" href="#/item/${encodeURIComponent(n.match_item_id || n.item_id)}" data-read="${esc(n.id)}">
      <div class="note-top"><span class="note-pill ${kind}">${noteKindLabel(kind)}</span><span class="meta">${esc(n.created_at || "")}${scoreBit}</span></div>
      <h2>${esc(n.title)}</h2><p>${esc(n.body)}</p>
    </a>`;
    }).join("") : head + emptyState("还没有消息", "新的招领推荐会出现在这里。");
  const rows = await api("/api/connections");
  if (parseRoute().name !== "inbox") return;
  const contacts = rows.filter(c => c.status !== "rejected").map(c => {
    const action = c.status === "accepted" ? `<a class="btn gold" href="#/chat/${encodeURIComponent(c.id)}">打开聊天</a>`
      : c.incoming ? `<div class="row"><button class="btn gold" data-decision="accept">通过</button><button class="btn ghost" data-decision="reject">拒绝</button></div>`
      : "<p>等待对方通过</p>";
    return `<section class="sheet" data-peer="${esc(c.id)}"><h2>${esc(c.nickname)}</h2>
      <a href="#/item/${encodeURIComponent(c.item_id)}">查看相关启事</a>${action}</section>`;
  }).join("");
  document.getElementById("view").insertAdjacentHTML("afterbegin", contacts);
  document.querySelectorAll("[data-decision]").forEach(button => button.onclick = async () => {
    button.disabled = true;
    try {
      await api("/api/connections/" + encodeURIComponent(button.closest("[data-peer]").dataset.peer) + "/review",
        {method: "POST", body: {action: button.dataset.decision}});
      await viewInbox();
    } catch (err) { toast(err.message); button.disabled = false; }
  });
  document.querySelectorAll("[data-read]").forEach(el => el.addEventListener("click", () => {
    api("/api/notifications/" + el.dataset.read + "/read", { method: "POST" }).then(refreshBadge).catch(() => {});
  }));
}

async function render() {
  clearTimeout(chatTimer);
  const route = parseRoute();
  const view = document.getElementById("view");
  view.innerHTML = `<div class="empty muted">加载中…</div>`;
  try {
    if (route.name === "login") authForm("login");
    else if (route.name === "register") authForm("register");
    else if (route.name === "publish") await viewPublish();
    else if (route.name === "inbox") await viewInbox();
    else if (route.name === "chat" && route.id) await viewChat(route.id);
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
    document.getElementById("mode").textContent = health.mode;
    meta = await api("/api/meta");
  } catch (err) {
    document.getElementById("mode").textContent = "连不上共享服务";
    document.getElementById("view").innerHTML = emptyState("连不上共享服务", (err.message || "请求没有完成") + "。请确认服务器已经启动。");
    return;
  }
  if (token()) {
    try { me = await api("/api/me"); } catch (e) { me = null; }
  }
  document.querySelectorAll(".tabs button").forEach(btn => btn.onclick = () => go(btn.dataset.tab === "hall" ? "hall" : btn.dataset.tab));
  document.getElementById("back").onclick = () => history.length > 1 ? history.back() : go("hall");
  window.addEventListener("hashchange", render);
  setInterval(() => { if (!document.hidden && token()) refreshBadge(); }, 15000);
  if (!location.hash) location.hash = "#/hall";
  else render();
}
boot();

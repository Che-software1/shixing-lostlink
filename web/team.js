const TOKEN_KEY = "shixing-token";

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
  const err = new Error((typeof data.detail === "string" && data.detail) || data.message || "请求没有完成");
  err.status = res.status;
  if (!res.ok) throw err;
  return data;
}

function bars(rows, tone) {
  if (!rows || !rows.length) return emptyState("还没有这方面的数据", "有寻找或拾到的启事后，这里会按类别和地点统计。");
  const max = Math.max(...rows.map(r => Number(r.count) || 0), 1);
  return rows.map(row => {
    const count = Number(row.count) || 0;
    const width = Math.max(0, Math.round((count / max) * 100));
    return `<div class="bar-row">
      <div class="name" title="${esc(row.name)}">${esc(row.name)}</div>
      <div class="bar-track"><div class="bar-fill${tone === "found" ? " found" : ""}" style="width:${width}%"></div></div>
      <div class="num">${count}</div>
    </div>`;
  }).join("");
}

function loginView(message) {
  document.getElementById("view").innerHTML = `
    <section class="hero">
      <h1>团队数据</h1>
      <p>这里只给拾星团队查看，同学在大厅里看不到这个页面的入口。</p>
    </section>
    ${message ? `<p class="hint">${esc(message)}</p>` : ""}
    <form id="auth" class="sheet form-sheet">
      <label>团队昵称</label>
      <input name="nickname" required minlength="2" maxlength="20" autocomplete="username">
      <label>密码</label>
      <input name="password" required minlength="4" type="password" autocomplete="current-password">
      <div style="height:16px"></div>
      <button class="btn gold" type="submit">登录后查看</button>
    </form>`;
  document.getElementById("auth").onsubmit = async (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.target);
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        body: { nickname: fd.get("nickname"), password: fd.get("password") },
      });
      if (!data.user || !data.user.is_admin) {
        setToken("");
        toast("这个账号没有团队数据权限");
        loginView("请使用团队账号登录。普通同学账号看不到这里的统计。");
        return;
      }
      setToken(data.token);
      toast("已登录");
      await loadDashboard();
    } catch (err) {
      toast(err.message);
    }
  };
}

function dashboardView(me, stats) {
  const empty = !stats.total;
  document.getElementById("view").innerHTML = `
    <section class="hero">
      <h1>物品和地点情况</h1>
      <p>当前登录：${esc(me.nickname)}。数据来自拾星里已发布的启事。</p>
    </section>
    <div class="section-label"><strong>概览</strong><span>只给团队看</span></div>
    <div class="stat-row">
      <div class="stat-card"><b>${stats.total}</b><span>全部启事</span></div>
      <div class="stat-card"><b>${stats.lost}</b><span>寻找</span></div>
      <div class="stat-card"><b>${stats.found}</b><span>拾到</span></div>
    </div>
    ${empty ? emptyState("大厅里还没有启事", "同学发布寻找或拾到之后，这里会按物品类别和地点统计容易丢失的情况。") : `
      <section class="chart-card">
        <h2>容易丢失的物品</h2>
        <p class="sub">按「寻找」启事的物品类别计数</p>
        ${bars(stats.lost_categories)}
      </section>
      <section class="chart-card">
        <h2>容易丢失的地点</h2>
        <p class="sub">按「寻找」启事填写的地点计数</p>
        ${bars(stats.lost_places)}
      </section>
      <section class="chart-card">
        <h2>拾到地点</h2>
        <p class="sub">按「拾到」启事填写的地点计数，和丢失地点分开看</p>
        ${bars(stats.found_places, "found")}
      </section>
    `}
    <p class="team-note">${esc(stats.note || "以上统计来自拾星里已经发布的启事，只给团队查看，不是校园官方数据。")}</p>
    <button class="btn ghost" type="button" id="logout">退出登录</button>
  `;
  document.getElementById("logout").onclick = () => {
    setToken("");
    toast("已退出");
    loginView();
  };
}

async function loadDashboard() {
  const view = document.getElementById("view");
  view.innerHTML = `<div class="empty muted">加载中…</div>`;
  try {
    const me = await api("/api/me");
    if (!me.is_admin) {
      setToken("");
      loginView("当前登录的不是团队账号。请改用团队账号登录。");
      return;
    }
    const stats = await api("/api/team/stats");
    dashboardView(me, stats);
  } catch (err) {
    if (err.status === 401) {
      setToken("");
      loginView();
      return;
    }
    if (err.status === 403) {
      setToken("");
      loginView("当前登录的不是团队账号。请改用团队账号登录。");
      return;
    }
    view.innerHTML = emptyState("加载失败", err.message || "请稍后再试。");
  }
}

loadDashboard();

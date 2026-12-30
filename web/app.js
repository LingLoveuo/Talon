const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

let currentTab = "client";
let lockState = null;

/* ---------------- 基础 ---------------- */

async function api(path, method = "GET", body) {
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const text = await r.text();
  try { return JSON.parse(text); } catch { return { ok: false, error: text.slice(0, 200) }; }
}

let toastTimer = null;
function toast(msg, isErr) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 2600);
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function mmss(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

function ts(t) {
  if (!t) return "—";
  const d = new Date(t);
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ` +
         `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function tsDate(t) {
  if (!t) return "—";
  const d = new Date(t);
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function iconUrl(id) {
  return `/api/asset?p=/lol-game-data/assets/v1/champion-icons/${id}.png`;
}

function champIcon(id, name, cls = "ico") {
  const fb = (name || "?").slice(0, 1);
  if (!id) return `<div class="${cls}">${esc(fb)}</div>`;
  return `<div class="${cls}"><img src="${iconUrl(id)}" onerror="this.parentNode.textContent='${esc(fb)}'" alt=""></div>`;
}

const MODES = { CLASSIC: "经典", ARAM: "极地大乱斗", CHERRY: "斗魂竞技场", URF: "无限火力" };
const QUEUES = {
  RANKED_SOLO_5x5: "单双排", JADE_RANKED_SOLO_5x5: "单双排",
  RANKED_FLEX_SR: "灵活组排", RANKED_FLEX_TT: "三人组排",
  RANKED_TFT: "云顶之弈", RANKED_TFT_DOUBLE_UP: "云顶双人",
  RANKED_PREMADE_5x5: "五排",
};
const TIERS = {
  IRON: "黑铁", BRONZE: "青铜", SILVER: "白银", GOLD: "黄金",
  PLATINUM: "铂金", EMERALD: "翡翠", DIAMOND: "钻石",
  MASTER: "大师", GRANDMASTER: "宗师", CHALLENGER: "王者",
};
const DIVS = { I: "一", II: "二", III: "三", IV: "四" };
const POS = { top: "上单", jungle: "打野", middle: "中单", bottom: "下路", utility: "辅助" };

/* ---------------- 标签页 ---------------- */

function switchTab(name) {
  const btn = document.querySelector(`.tab[data-tab="${name}"]`);
  if (!btn) return;
  $$(".tab").forEach((x) => x.classList.remove("active"));
  $$(".pane").forEach((x) => x.classList.remove("active"));
  btn.classList.add("active");
  currentTab = name;
  $("#pane-" + name).classList.add("active");
  if (name === "client") switchSub(currentSub);
  if (name === "software") loadPrefs();
}

let currentSub = "live";
function switchSub(name) {
  currentSub = name;
  $$(".subtab").forEach((x) => x.classList.toggle("active", x.dataset.sub === name));
  $$(".subpane").forEach((x) => x.classList.remove("active"));
  const el = $("#sub-" + name);
  if (el) el.classList.add("active");
  if (name === "live") loadLive();
  if (name === "history") loadMe();
  if (name === "players") loadSocial();
}

$$(".tab").forEach((b) => { b.onclick = () => switchTab(b.dataset.tab); });
$$(".subtab").forEach((b) => { b.onclick = () => switchSub(b.dataset.sub); });

/* ---------------- 状态 / 锁定 ---------------- */

async function loadStatus() {
  const st = await api("/api/status");
  if (!st || st.ok === false) return;

  const dot = $("#dot-lcu");
  dot.className = "dot" + (st.lcu.ok ? " on" : " warn");
  dot.title = st.lcu.ok ? "客户端已连接" : reasonText(st.lcu.reason);
  const label = $("#lcu-label");
  if (label) label.textContent = st.lcu.ok ? "客户端已连接" : "客户端未连接";

  // 顶部角色ID + 状态，同步到窗口标题
  const id = st.identity || {};
  const who = (id.name || "") + (id.tag ? "#" + id.tag : "");
  $("#id-name").textContent = who || "未连接";
  $("#id-phase").textContent = id.label || "—";
  document.title = who ? `${who} · ${id.label || "Talon"}` : "Talon";

  lockState = st.lock;
  renderLock(st.lock);
}

function reasonText(r) {
  return ({
    client_not_running: "客户端未运行",
    no_token: "客户端在启动中，还没拿到端口令牌，稍等几秒",
    init: "初始化中",
  })[r] || ("未连接: " + r);
}

function renderLock(s) {
  if (!s) return;
  const toggle = $("#lock-toggle");
  if (toggle && document.activeElement !== toggle) toggle.checked = !!s.enabled;
  const files = s.files || [];
  const locked = files.filter((f) => f.locked).length;
  const hint = $("#lock-hint");
  if (hint) {
    hint.textContent = s.enabled
      ? `已锁定游戏 ${files.filter(f => f.kind === "game" && f.locked).length} 项 · 客户端 ${files.filter(f => f.kind === "client" && f.locked).length} 项`
      : `游戏 ${files.filter(f => f.kind === "game").length} 项 + 客户端 ${files.filter(f => f.kind === "client").length} 项可锁定`;
  }
  $("#k-install").textContent = s.install || "未找到";
  $("#k-cfg").textContent = s.config_dir || "未找到";
  $("#k-ingame").textContent = s.in_game ? "对局中" : "不在对局";
}

async function post(path, body, okMsg) {
  const r = await api(path, "POST", body);
  if (r && r.ok === false) { toast(r.error || "操作失败", true); return r; }
  if (okMsg) toast(okMsg);
  await loadStatus();
  return r;
}

/* 一个开关搞定锁定：开启=存基准并守护，关闭=停止守护 */
$("#lock-toggle").onchange = async (e) => {
  const on = e.target.checked;
  const path = on ? "/api/lock/enable" : "/api/lock/disable";
  const r = await post(path, {}, on ? "已锁定游戏设置" : "已解锁");
  if (r && r.ok === false) e.target.checked = !on;
};
$("#btn-restore").onclick = async () => {
  const r = await post("/api/lock/restore", {}, "");
  if (r && r.restored && r.restored.length) toast("已还原：" + r.restored.join(", "));
  else if (r && r.failed && r.failed.length) toast("还原失败（文件被占用）", true);
  else toast("已还原到锁定时设置");
};

/* ---------------- 软件页 ---------------- */
const PREF_KEYS = ["matchCount", "rankOnly", "keepGameInfo", "showDetailRank",
                   "logLevel", "apiConcurrency"];

async function loadPrefs() {
  const d = await api("/api/prefs");
  if (!d || !d.ok) return;
  PREF_KEYS.forEach((k) => {
    const el = $("#pr-" + k);
    if (!el) return;
    if (el.type === "checkbox") el.checked = !!d.prefs[k];
    else el.value = String(d.prefs[k]);
  });
}

async function savePref(k, v) {
  await api("/api/prefs", "POST", {[k]: v});
}

PREF_KEYS.forEach((k) => {
  const el = $("#pr-" + k);
  if (!el) return;
  el.addEventListener(el.type === "checkbox" ? "change" : "change", () => {
    const v = el.type === "checkbox" ? el.checked
      : (k === "matchCount" || k === "apiConcurrency" ? Number(el.value) : el.value);
    savePref(k, v);
    if (k === "rankOnly" || k === "matchCount") renderMatches();
    toast("已保存");
  });
});

async function loadProfile() {
  const d = await api("/api/profile");
  if (!d || !d.ok) return;
  $("#pf-status").value = d.statusMessage || "";
  $("#pf-avail").value = d.availability || "chat";
}
$("#btn-save-status").onclick = async () => {
  const r = await api("/api/profile", "POST", {statusMessage: $("#pf-status").value});
  toast(r && r.ok ? "已保存签名" : ((r && r.error) || "保存失败"), !(r && r.ok));
};
$("#pf-avail").onchange = async () => {
  const r = await api("/api/profile", "POST", {availability: $("#pf-avail").value});
  toast(r && r.ok ? "已修改在线状态" : ((r && r.error) || "修改失败"), !(r && r.ok));
};

$("#btn-fix-window").onclick = async () => {
  const r = await api("/api/lcu/fix-window", "POST", {});
  toast(r && r.ok ? `已重置为 ${r.size}` : ((r && r.error) || "修复失败"), !(r && r.ok));
};
$("#btn-restart-client").onclick = async () => {
  if (!confirm("重启客户端会中断当前排队或对局，确定吗？")) return;
  const r = await api("/api/lcu/restart", "POST", {});
  toast(r && r.ok ? "正在重启客户端" : ((r && r.error) || "重启失败"), !(r && r.ok));
};

$("#btn-clear-cache").onclick = async () => {
  const r = await api("/api/cache/clear", "POST", {});
  toast(r && r.ok ? `已清除 ${r.count || 0} 个缓存文件` : "清除失败", !(r && r.ok));
};
$("#btn-open-data").onclick = async () => {
  const r = await api("/api/data/open", "POST", {});
  if (!(r && r.ok)) toast("打开失败", true);
};
$("#btn-open-log").onclick = async () => {
  const r = await api("/api/data/open", "POST", {});
  if (!(r && r.ok)) toast("打开失败", true);
};

async function doElevate() {
  const r = await api("/api/elevate", "POST", {});
  if (r.ok && r.launched) toast("已弹出提权窗口，请在新窗口确认");
  else if (r.ok && r.already) toast("已经是管理员权限");
  else toast(r.error || "提权失败", true);
}
const elBtn = $("#btn-elevate");
if (elBtn) elBtn.onclick = doElevate;

$("#btn-quit").onclick = async () => {
  if (!confirm("确定退出程序？锁定会随之停止。")) return;
  await api("/api/quit", "POST", {});
  document.body.innerHTML =
    `<div style="padding:80px 20px;text-align:center;color:#8b98a5;font-size:14px">
       程序已退出，可以关闭此页面。
     </div>`;
};

/* ---------------- 对局：BP + 实时 ---------------- */

let bpBusy = false;
let bpSide = "my";
let bpData = null;
let bpGameId = null;

function rankLabel(p) {
  if (!p || !p.tier) return "";
  const t = TIERS[p.tier] || p.tier;
  return DIVS[p.division] ? `${t}${DIVS[p.division]} ${p.lp}LP` : `${t} ${p.lp}LP`;
}

function renderBp() {
  if (!bpData) return;
  const list = bpSide === "my" ? (bpData.myTeam || []) : (bpData.theirTeam || []);
  const card = $("#bp-card");
  if (!list.length) { card.classList.add("hidden"); $("#live-empty").classList.remove("hidden"); return; }
  card.classList.remove("hidden");
  $("#live-empty").classList.add("hidden");
  const label = { Lobby: "组队中", Matchmaking: "匹配中", ChampSelect: "英雄选择",
                  GameStart: "进入游戏", InProgress: "游戏中", ReadyCheck: "匹配确认" };
  $("#bp-title").textContent = (label[bpData.phase] || "战绩") + " · 近期战绩";

  $("#bp-players").innerHTML = list.map((p) => `
    <div class="mcard ${p.isMe ? "me" : ""}">
      <div class="ava">${p.championId ? `<img src="${iconUrl(p.championId)}" onerror="this.remove()">` : ""}</div>
      <div class="info">
        <div class="nm" title="${esc(p.name)}${p.tag ? "#" + esc(p.tag) : ""}">${esc(p.name || "…")}</div>
        <div class="sub">${esc(p.kda || "—")} · ${esc(p.ratio || "—")}</div>
        <div class="rk">${esc(rankLabel(p) || (POS[p.position] || p.position || ""))}</div>
      </div>
    </div>`).join("");

  $("#bp-head").innerHTML = list.map((p) =>
    `<div title="${esc(p.name)}">${esc(p.name || "…")}</div>`).join("");

  $("#bp-cols").innerHTML = list.map((p) => `
    <div class="gcol">${(p.games || []).map((g) => `
      <div class="gcard ${g.win ? "win" : ""}" title="${esc(g.champion)} ${g.kills}/${g.deaths}/${g.assists}">
        <div class="top">
          <img src="${iconUrl(g.championId)}" onerror="this.remove()" alt="">
          <span class="mode">${esc(MODES[g.mode] || g.mode || "")}</span>
        </div>
        <div class="bot"><span>${g.kills}/${g.deaths}/${g.assists}</span><span class="date">${tsDate(g.created)}</span></div>
      </div>`).join("") || `<div class="gcard"><div class="bot">暂无战绩</div></div>`}
    </div>`).join("");
}

$("#bp-side").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  bpSide = b.dataset.side;
  $$("#bp-side button").forEach((x) => x.classList.toggle("active", x === b));
  renderBp();
};

async function loadBp(force) {
  if (bpBusy) return;
  bpBusy = true;
  try {
    const d = await api("/api/lcu/pregame" + (force ? "?force=1" : ""));
    if (!d || !d.ok) {
      $("#bp-card").classList.add("hidden");
      $("#live-empty").classList.remove("hidden");
      bpData = null;
      return;
    }
    // 换了一局就重置到我方，避免停在上局的敌方视图
    if (bpGameId !== d.gameId) { bpSide = "my"; bpGameId = d.gameId;
      $$("#bp-side button").forEach((x) => x.classList.toggle("active", x.dataset.side === "my")); }
    bpData = d;
    renderBp();
  } finally {
    bpBusy = false;
  }
}

async function loadLive() {
  const d = await api("/api/live");
  // 加载阶段（GameStart）live 接口可能已有数据，但界面仍应显示战绩矩阵；
  // 只有真正 InProgress 才切到实时面板
  const st = await api("/api/status");
  const phase = (st && st.identity && st.identity.phase) || "";
  const inGame = !!(d && d.ok) && phase === "InProgress";
  if (!inGame) {
    $("#live-body").classList.add("hidden");
    // live-empty 由 loadBp 决定：有战绩矩阵就藏掉，没有才显示
  } else {
    $("#live-empty").classList.add("hidden");
    $("#live-body").classList.remove("hidden");

    $("#live-time").textContent = d.gameTime;
    $("#live-mode").textContent = (MODES[d.gameMode] || d.gameMode || "") + " · " + (d.mapName || "");
    $("#kills-blue").textContent = (d.teams.ORDER || {}).kills || 0;
    $("#kills-red").textContent = (d.teams.CHAOS || {}).kills || 0;

    $("#timers").innerHTML = (d.timers || []).map((t) => `
      <div class="timer ${t.state === "alive" ? "alive" : ""}">
        <div class="lb">${esc(t.label)}${t.killed ? ` · ${t.killed} 条` : ""}</div>
        <div class="vl">${esc(t.next)}</div>
      </div>`).join("");

    const row = (p) => `
      <tr class="${p.isDead ? "dead" : ""} ${p.name && d.me === p.name ? "me" : ""}">
        <td><div class="champ">${champIcon(p.championId, p.champion)}
          <div><div class="nm">${esc(p.champion)}</div>
          <div class="kda">${p.kills}/${p.deaths}/${p.assists} · ${p.cs}刀 · ${p.wards}眼</div></div></div></td>
        <td class="mono">Lv${p.level}${p.isDead ? ` · ${p.respawn}s` : ""}</td>
      </tr>`;

    $("#team-blue tbody").innerHTML = (d.order || []).map(row).join("");
    $("#team-red tbody").innerHTML = (d.chaos || []).map(row).join("");

    $("#live-events").innerHTML = (d.events || []).length
      ? d.events.map((e) => `<li><span class="t">${esc(e.at)}</span><div>${esc(e.text)}</div></li>`).join("")
      : `<li class="empty">暂无事件</li>`;
  }
  // 对局中显示实时面板，匹配/选人/加载阶段显示战绩矩阵，两者互斥
  if (inGame) {
    $("#bp-card").classList.add("hidden");
  } else {
    await loadBp(false);
  }
}

setInterval(() => { if (currentTab === "client" && currentSub === "live") loadLive(); }, 2500);

/* ---------------- 战绩 ---------------- */

const hist = { games: [], offset: 0, filter: "all", loading: false, me: null };

async function loadMe() {
  const me = await api("/api/lcu/me");
  const box = $("#me-body");
  if (!me || !me.ok) {
    box.innerHTML = `<p class="empty">${esc(reasonText(me && me.reason))}</p>`;
    $("#matches").innerHTML = `<li class="empty">未连接客户端</li>`;
    return;
  }
  hist.me = me;
  const ranks = (me.ranked || []).map((r) => {
    const tier = TIERS[r.tier] || r.tier;
    const div = DIVS[r.division] || "";
    const total = (r.wins || 0) + (r.losses || 0);
    const rate = total ? Math.round(((r.wins || 0) / total) * 100) : 0;
    return `<div class="rank">${esc(QUEUES[r.queue] || r.queue)}
      <b>${esc(tier)}${div && div !== "NA" ? " " + div : ""}</b>
      ${r.lp != null ? r.lp + " LP" : ""} · ${r.wins || 0}胜${r.losses || 0}负${total ? " · " + rate + "%" : ""}</div>`;
  }).join("");

  box.innerHTML = `
    <div class="avatar">${me.icon ? `<img src="/api/asset?p=/lol-game-data/assets/v1/profile-icons/${me.icon}.jpg" onerror="this.remove()">` : ""}</div>
    <div>
      <div class="name">${esc(me.name || "?")}${me.tag ? "#" + esc(me.tag) : ""}</div>
      <div class="meta">等级 ${me.level || "?"}</div>
    </div>
    <div class="ranks">${ranks || `<span class="meta">没有排位数据</span>`}</div>`;

  // 赛季最高段位（单独接口）
  api("/api/lcu/ranked").then((r) => {
    if (!r || !r.ok || !r.seasonHighest) return;
    const h = r.seasonHighest;
    if (!h.tier || h.tier === "NONE" || h.tier === "NA") return;
    const el = document.createElement("div");
    el.className = "rank high";
    el.innerHTML = `赛季最高 <b>${esc(TIERS[h.tier] || h.tier)}${DIVS[h.division] ? " " + esc(DIVS[h.division]) : ""}</b>`;
    box.querySelector(".ranks").appendChild(el);
  }).catch(() => {});

  await loadMatches(true);
}

async function loadMatches(reset) {
  if (hist.loading) return;
  hist.loading = true;
  const off = reset ? 0 : hist.offset;
  const count = Number(($("#pr-matchCount") && $("#pr-matchCount").value) || 20);
  const d = await api(`/api/lcu/matches?count=${count}&offset=${off}`);
  hist.loading = false;
  if (!d || !d.ok) {
    $("#matches").innerHTML = `<li class="empty">${esc(reasonText(d && d.reason))}</li>`;
    return;
  }
  hist.games = reset ? d.games : hist.games.concat(d.games);
  hist.offset = hist.games.length;
  $("#btn-more").style.display = d.games.length < count ? "none" : "";
  renderMatches();
}

/* 胜点变化角标：只有助手亲眼看着打完的局才有 lp，没变化（重开/挂机保护）也不显示 */
function rankText(lp) {
  if (!lp) return "";
  const t = TIERS[lp.tier] || "";
  if (!t) return "";
  const d = DIVS[lp.division] || "";
  return `${t}${d}` + (typeof lp.lp === "number" ? ` ${lp.lp}LP` : "");
}

function lpBadge(lp) {
  if (!lp) return "";
  if (lp.promo && typeof lp.delta !== "number")
    return `<span class="lp promo">${esc(lp.label || "段位变动")}</span>`;
  const d = lp.delta;
  if (typeof d !== "number" || d === 0) return "";
  return `<span class="lp ${d > 0 ? "up" : "down"}">${d > 0 ? "+" : ""}${d}</span>`;
}

function lpDetail(lp) {
  if (!lp) return "";
  const rank = rankText(lp);
  const tail = rank ? ` · ${esc(rank)}` : "";
  if (lp.promo && typeof lp.delta !== "number") {
    return `<span>胜点 <b style="color:#9b8ff5">${esc(lp.label || "段位变动")}</b>${tail}</span>`;
  }
  const d = lp.delta;
  if (typeof d !== "number" || d === 0) return "";
  const color = d > 0 ? "var(--win)" : "var(--lose)";
  const tag = lp.promo ? ` <span style="color:#9b8ff5">${esc(lp.label)}</span>` : "";
  return `<span>胜点 <b style="color:${color}">${d > 0 ? "+" : ""}${d}</b>${tag}${tail}</span>`;
}

function renderMatches() {
  let list = hist.filter === "all"
    ? hist.games
    : hist.games.filter((g) => String(g.queueId) === hist.filter);
  // 排位过滤偏好
  if ($("#pr-rankOnly") && $("#pr-rankOnly").checked) {
    list = list.filter((g) => [420, 440].includes(g.queueId));
  }
  // 高级筛选
  const role = $("#f-role") && $("#f-role").value;
  const result = $("#f-result") && $("#f-result").value;
  const champ = ($("#f-champ") && $("#f-champ").value.trim().toLowerCase()) || "";
  if (role || result || champ) {
    list = list.filter((g) => {
      if (role && g.position !== role) return false;
      if (result === "win" && !g.win) return false;
      if (result === "lose" && g.win) return false;
      if (champ && !String(g.champion || "").toLowerCase().includes(champ)) return false;
      return true;
    });
  }
  const ul = $("#matches");
  if (!list.length) { ul.innerHTML = `<li class="empty">没有符合条件的对局</li>`; return; }

  const wins = list.filter((g) => g.win).length;
  $("#hist-sum").textContent =
    `${list.length} 场 · ${wins} 胜 ${list.length - wins} 负 · 胜率 ${Math.round((wins / list.length) * 100)}%`;

  ul.innerHTML = list.map((g) => `
    <li data-id="${esc(g.gameId)}">
      <span class="res ${g.win ? "w" : "l"}"></span>
      <div class="champwrap">
        <div class="champ">${g.championId ? `<img src="${iconUrl(g.championId)}" onerror="this.remove()">` : ""}</div>
        ${lpBadge(g.lp)}
      </div>
      <span class="kda">${g.kills}/${g.deaths}/${g.assists}</span>
      <span class="mode">${esc(MODES[g.mode] || g.mode || "")} · ${esc(g.champion)} · ${g.cs}刀${rankText(g.lp) ? ` · ${esc(rankText(g.lp))}` : ""}</span>
      <span class="dur">${mmss(g.duration)}</span>
    </li>`).join("");

  ul.querySelectorAll("li[data-id]").forEach((li) => {
    li.onclick = () => openMatch(li.dataset.id);
  });
}

$("#filters").onclick = (e) => {
  const b = e.target.closest(".chip");
  if (!b) return;
  $$("#filters .chip").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  hist.filter = b.dataset.f;
  renderMatches();
};

$("#btn-more").onclick = () => loadMatches(false);
$("#btn-refresh-me").onclick = () => { hist.offset = 0; loadMe(); };
$("#btn-close-detail").onclick = () => $("#detail-card").classList.add("hidden");

async function openMatch(id) {
  const d = await api("/api/lcu/match?id=" + encodeURIComponent(id));
  const card = $("#detail-card");
  card.classList.remove("hidden");
  const box = $("#detail-body");
  if (!d || !d.ok) { box.innerHTML = `<p class="empty">${esc((d && d.reason) || "加载失败")}</p>`; return; }
  const g = d.game;
  const maxDmg = Math.max(1, ...(g.players || []).map((p) => p.damage || 0));

  const team = (tid, label) => {
    const rows = (g.players || []).filter((p) => p.team === tid).map((p) => `
      <tr>
        <td>${champIcon(p.championId, p.champion)}</td>
        <td><div class="nm">${esc(p.champion)}</div><div class="kda"><a href="#" class="plink" data-puuid="${esc(p.puuid || '')}" data-name="${esc(p.name || '')}">${esc(p.name || "—")}</a></div></td>
        <td class="mono">${p.kills}/${p.deaths}/${p.assists}</td>
        <td class="mono">${p.cs}</td>
        <td class="mono">${Math.round((p.gold || 0) / 1000)}k</td>
        <td><div class="dmg"><i style="width:${Math.round(((p.damage || 0) / maxDmg) * 100)}%"></i></div>
            <span class="mono">${p.damage || 0}</span></td>
        <td><div class="items">${(p.items || []).slice(0, 7).map((it) =>
          it.icon ? `<img src="/api/asset?p=${esc(it.icon)}" title="${esc(it.name || "")}" onerror="this.className='blank'">`
                  : `<span class="blank"></span>`).join("")}</div></td>
      </tr>`).join("");
    return `<div class="team-title">${label}</div>
      <table class="tbl"><thead><tr><th></th><th>英雄 / 玩家</th><th>KDA</th><th>补刀</th><th>金币</th><th>伤害</th><th>装备</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
  };

  box.innerHTML = `
    <div class="detail-head">
      <span>${esc(MODES[g.mode] || g.mode)}</span>
      <span>时长 <b>${mmss(g.duration)}</b></span>
      <span>结果 <b style="color:${g.win ? "var(--win)" : "var(--lose)"}">${g.win ? "胜利" : "失败"}</b></span>
      <span>补刀 <b>${g.cs}</b></span>
      <span>视野分 <b>${g.vision}</b></span>
      ${lpDetail(g.lp)}
    </div>
    ${team(100, "蓝色方")}
    ${team(200, "红色方")}`;
  card.scrollIntoView({ block: "nearest" });

  // 点玩家名 -> 选中供标记；同时把本局玩家记入"遇到过"（本地）
  box.querySelectorAll(".plink").forEach((a) => {
    a.onclick = (ev) => { ev.preventDefault(); pickPlayer(a.dataset.puuid, a.dataset.name); };
  });
  const mePuuid = (hist.me && hist.me.puuid) || "";
  (g.players || []).forEach((p) => {
    if (p.puuid && p.puuid !== mePuuid) {
      api("/api/social/encounter", "POST", {
        puuid: p.puuid, name: p.name, champion: p.champion, win: g.win,
      }).catch(() => {});
    }
  });
}

/* ---------------- 玩家标记 / 遇到过 ---------------- */

let markedPuuid = "";   // 最近点名字选中的 puuid

async function loadSocial() {
  const [m, e] = await Promise.all([
    api("/api/social/marks"), api("/api/social/encounters")]);
  const ml = (m && m.marks) || [];
  $("#mark-count").textContent = `${ml.length} 人`;
  $("#mark-list").innerHTML = ml.length ? ml.map((x) => `
    <div class="mark-row">
      <span class="nm">${esc(x.name || "—")}</span>
      <span class="rs">${esc(x.reason || "未分类")}</span>
      <span class="nt">${esc(x.note || "")}</span>
      <span class="n">${x.count || 0} 次</span>
      <button class="btn ghost sm" data-unmark="${esc(x.puuid)}">移除</button>
    </div>`).join("") : `<p class="empty">暂无标记</p>`;
  $("#mark-list").querySelectorAll("[data-unmark]").forEach((b) => {
    b.onclick = async () => {
      await post("/api/social/unmark", {puuid: b.dataset.unmark}, "已移除");
      loadSocial();
    };
  });

  const rows = (e && e.rows) || [];
  $("#enc-count").textContent = `${rows.length} 人`;
  $("#enc-list").innerHTML = rows.length ? rows.map((x) => `
    <div class="mark-row">
      <span class="nm">${esc(x.name || "—")}</span>
      <span class="nt">${esc(x.champion || "")}</span>
      <span class="n">${x.times || 1} 次 · ${ts(x.last * 1000)}</span>
      <button class="btn ghost sm" data-pick="${esc(x.puuid)}" data-name="${esc(x.name || '')}">标记</button>
    </div>`).join("") : `<p class="empty">暂无记录</p>`;
  $("#enc-list").querySelectorAll("[data-pick]").forEach((b) => {
    b.onclick = () => {
      $("#mark-name").value = b.dataset.name;
      markedPuuid = b.dataset.pick;
      $("#mark-name").focus();
    };
  });
}

$("#btn-mark").onclick = async () => {
  const name = $("#mark-name").value.trim();
  if (!markedPuuid) {
    toast("请先在对局或战绩里点他的名字选中，再从「遇到过」里点「标记」", true);
    return;
  }
  const body = {puuid: markedPuuid, name,
                reason: $("#mark-reason").value, note: $("#mark-note").value.trim()};
  const d = await post("/api/social/mark", body, "已标记");
  if (d && d.ok) { $("#mark-name").value = ""; $("#mark-note").value = ""; loadSocial(); }
};

/** 在任何显示玩家名的地方调用：选中此人，供标记使用 */
function pickPlayer(puuid, name) {
  markedPuuid = puuid;
  $("#mark-name").value = name || "";
  toast(`已选中 ${name || "玩家"}，可在「玩家」页标记`);
}

/* ---------------- 高级筛选 ---------------- */

["f-role", "f-result", "f-champ"].forEach((id) => {
  const el = $("#" + id);
  if (el) el.addEventListener(id === "f-champ" ? "input" : "change", renderMatches);
});

/* ---------------- 启动 ---------------- */

loadStatus();
switchSub("live");
loadPrefs();
loadProfile();
setInterval(() => { loadStatus(); }, 5000);

const _q = new URLSearchParams(location.search);
if (_q.get("tab") === "software") switchTab("software");
if (_q.get("sub")) switchSub(_q.get("sub"));
if (_q.get("open")) {
  setTimeout(() => { switchSub("history"); openMatch(_q.get("open")); }, 900);
}

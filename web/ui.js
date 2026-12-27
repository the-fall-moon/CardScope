"use strict";
const $ = s => document.querySelector(s);
const esc = x => String(x ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const icons = {
  pin: '<path d="M6 3h12M8 3v7l-4 4v1h16v-1l-4-4V3M12 15v7"/>',
  dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  server: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h1M7 17h1"/>',
  demo: '<path d="M9 7v10l8-5z"/><circle cx="12" cy="12" r="10"/>',
  refresh: '<path d="M3 12a9 9 0 0116-5l2 3m0-6v6h-6M21 14a9 9 0 01-16 3l-2-3m0 6v-6h6"/>',
  plus: '<path d="M5 12h14M12 5v14"/>', x: '<path d="M5 5l14 14M19 5 5 19"/>',
  down: '<path d="m6 9 6 6 6-6"/>', next: '<path d="m9 6 6 6-6 6"/>',
  search: '<circle cx="10" cy="10" r="7"/><path d="m16 16 5 5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
  copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
  chip: '<rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 5V2m6 3V2m-6 20v-3m6 3v-3M5 9H2m3 6H2m20-6h-3m3 6h-3M9 9h6v6H9z"/>',
  tasks: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m6 9 3 3-3 3m6 0h5"/>',
};
function icon(id) {
  return `<svg aria-hidden="true" class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icons[id]}</svg>`;
}
document.querySelectorAll("[data-icon]").forEach(el => el.outerHTML = icon(el.dataset.icon));
const offline = location.protocol === "file:";
const desktop = !offline && window.chrome?.webview;
if (desktop) {
  const pin = $("#pin");
  desktop.addEventListener("message", event => {
    if (!["pinned", "unpinned"].includes(event.data)) return;
    const pinned = event.data === "pinned";
    pin.setAttribute("aria-pressed", String(pinned));
    pin.querySelector("span").textContent = pinned ? "已置顶" : "窗口置顶";
    pin.title = pinned ? "取消窗口置顶" : "让窗口保持在其他应用上方";
    pin.hidden = false;
  });
  pin.onclick = () => desktop.postMessage("toggle-pin");
  desktop.postMessage("read-pin");
}
let token = "";
if (!offline) {
  token = location.hash.slice(1) || sessionStorage.getItem("session") || "";
  sessionStorage.setItem("session", token);
  history.replaceState(null, "", "/");
}
let nodes = [], demo = false, management = false, selected, filter, removing, timer, toastTimer;
const samples = examples();
const current = () => demo ? samples : nodes;
const time = t => new Date(t).toLocaleTimeString("zh-CN", {hour12:false});
const fmt = n => n.toLocaleString("en-US", {maximumFractionDigits:1});
const gib = m => fmt(m / 1024);
const mem = m => m == null ? "—" : m < 1024 ? fmt(m) + " MiB" : gib(m) + " GiB";
const pct = c => c.used == null || !c.total ? null : Math.round(c.used * 100 / c.total);
const models = n => [...new Set(n.data?.cards.map(c => c.model))].join(" / ");
const online = n => n.data && !n.error;
const addr = n => n.port === 22 ? n.host : (n.host.includes(":") ? "["+n.host+"]" : n.host) + ":" + n.port;

async function api(route, params={}) {
  const response = await fetch("/api/" + route, {method:"POST",
    headers:{"Content-Type":"application/json","X-CardScope":token},
    body:JSON.stringify(params), signal:AbortSignal.timeout(48000),
  }).catch(() => {throw new Error("本地服务未响应，请重新打开看板");});
  const result = await response.json();
  if (result.error) throw new Error(result.error);
  return result;
}
function notify(message) {
  clearTimeout(toastTimer);
  const el = $("dialog[open]") || document.body;
  el.append($("#toast"));
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  toastTimer = setTimeout(() => $("#toast").hidden = true, 2700);
}
function renderStats() {
  const all = current(), active = all.filter(online);
  const cards = active.flatMap(n => n.data.cards);
  const known = cards.filter(c => pct(c) != null);
  const used = known.reduce((a,c) => a+c.used,0), total = known.reduce((a,c) => a+c.total,0);
  const ratio = total ? Math.round(100 * used / total) : 0;
  const tasks = active.reduce((a,n) => a+new Set(n.data.jobs.map(j => j.pid)).size,0);
  const metric = (name, value, unit, visual, color) =>
    `<article class="${color}"><div><h3>${name}</h3><strong>${value}</strong> <small>${unit}</small></div>${visual}</article>`;
  const badge = id => '<span class="badge">'+icon(id)+'</span>';
  $("#stats").innerHTML =
    metric("在线服务器",active.length,"/ "+all.length+" 台",badge("server"),"blue") +
    metric("在线设备",cards.length,"张",badge("chip"),"teal") +
    metric("显存用量"+(known.length < cards.length ? " · 部分" : ""),total ? gib(used) : "—",
      total ? "/ "+gib(total)+" GiB" : "GiB",
      `<span class="ring" style="--ratio:${ratio}%"><b>${total ? ratio+"%" : "—"}</b></span>`,"purple") +
    metric("运行进程",active.length ? tasks : "—","个",badge("tasks"),"orange");
  const pending = all.filter(n => n.busy).length;
  const last = Math.max(0,...active.map(n => n.data.time));
  $("#updated").textContent = demo ? "" : pending ? `正在采集 · 剩余 ${pending} 台` : last ? "更新于 " + time(last) : "";
  $("#refresh").classList.toggle("spin",pending > 0);
}
function cardButton(c, i) {
  const p = pct(c), level = p == null ? "unknown" : p >= 80 ? "high" : p >= 50 ? "mid" : "low";
  const label = p == null ? "显存不可用" : gib(c.used) + " / " + gib(c.total) + " GiB";
  return `<button class="card ${level}" data-card="${i}" title="${esc(c.model)} · ${esc(c.id)} · ${esc(c.used)} / ${esc(c.total)} MiB">
    <span>${esc(c.id)}<b>${p == null ? "—" : p+"%"}</b></span>
    <i><u style="width:${Math.min(p || 0,100)}%"></u></i><small>${label}</small></button>`;
}
function serverRow(n) {
  const stale = n.error && n.data;
  const title = `<button class="machine" data-open>
    <strong><i class="dot ${n.error ? "off" : n.data ? "" : "waiting"}"></i>${esc(n.name)}</strong>
    <span>${esc(addr(n))}</span><small>${esc(models(n))}</small></button>`;
  const warning = n.error || n.data?.warnings.join(" · ");
  let body;
  if (management) {
    body = `<div class="settings"><span>SSH　${esc(n.user)} · ${n.port}</span><span>${n.remember ? "本机加密保存" : demo ? "演示数据" : "本次运行"}</span>
      <button data-open>查看详情</button><button data-remove class="plain" ${demo ? "disabled" : ""}>${icon("trash")}移除</button></div>`;
  } else if (n.data) {
    body = `<div class="grid ${stale ? "stale" : ""}">${n.data.cards.map(cardButton).join("")}</div>`;
  } else {
    body = n.error ? "" : '<div class="loading">正在连接服务器…</div>';
  }
  return `<div class="row" data-id="${n.id}">${title}<div class="readings">
    ${body}${warning ? `<div class="warning">${esc(warning)} ${stale ? " · 已过期 "+time(n.data.time) : ""} ${n.error ? '<button class="plain" data-retry>重试</button>' : ""}</div>` : ""}</div>
    ${management ? "" : '<button class="arrow plain" data-open aria-label="查看服务器详情">'+icon("next")+'</button>'}</div>`;
}
function render() {
  const offsets = new Map([...document.querySelectorAll(".row")].map(row =>
    [row.dataset.id, row.querySelector(".readings").scrollLeft]));
  $("h1").textContent = management ? "服务器管理" : "显存概览";
  $("#manage").classList.toggle("active",management);
  $("#monitor").classList.toggle("active",!management);
  $("#mode").hidden = !demo;
  $("#demo").innerHTML = icon(demo ? "x" : "demo") + (demo ? "退出演示" : "查看演示");
  $(".legend").hidden = management;
  $("footer").hidden = management;
  $(".group").hidden = demo;
  renderStats();
  const q = $("#query").value.trim().toLowerCase(), status = $("#status").value;
  const visible = current().filter(n =>
    [n.name,n.host,models(n)].join(" ").toLowerCase().includes(q)
    && (status === "all" || status === "online" && online(n) || status === "offline" && n.error
      || status === "high" && online(n) && n.data.cards.some(c => pct(c) >= 80)));
  $("#count").textContent = visible.length;
  $("#list").innerHTML = visible.map(serverRow).join("") || (current().length ?
    '<div class="empty">没有符合条件的服务器<button class="plain" data-reset>清除筛选</button></div>' :
    '<div class="empty">'+icon("server")+'<h2>连接第一台服务器</h2><p>添加宿主机 IP 和 SSH 账号，开始监控 GPU 或 NPU 显存。</p><button class="primary add">添加服务器</button></div>');
  document.querySelectorAll(".row").forEach(row => {
    row.querySelector(".readings").scrollLeft = offsets.get(row.dataset.id) || 0;
  });
}
function resetFilters() {
  $("#query").value = "";
  $("#status").value = "all";
}
function field(label, value, code=false) {
  if (!value) return "";
  return `<div class="field ${code ? "code" : ""}"><span>${label}</span><div><pre>${esc(value)}</pre><button class="plain" data-copy title="复制" aria-label="复制${label}">${icon("copy")}</button></div></div>`;
}
function taskRow(t, jobs) {
  const scope = [t.kind, t.name || t.container?.slice(0,12), t.inner && "容器 PID "+t.inner].filter(Boolean).join(" · ");
  return `<section class="task"><div class="tasktop"><strong>PID ${esc(t.pid)}</strong>
    <span>${esc(t.user)}</span><span class="tag" title="${esc(t.container)}">${esc(scope)}</span>
    <b>${jobs.map(j => esc(j.device)+" · "+mem(j.used)).join("　")}</b></div>
    ${t.warning ? '<div class="warning">'+esc(t.warning)+'</div>' : ""}
    ${field("启动目录（已标记）", t.launch)}
    ${field(t.cwd === t.pwd && t.pwd ? "工作目录 · PWD 一致" : "当前工作目录", t.cwd || "不可读")}
    ${t.pwd !== t.cwd ? field("启动环境 PWD",t.pwd) : ""}
    ${field("可执行文件",t.exe)}
    ${field("完整命令",t.command || "命令不可读或进程已退出",true)}
    ${t.parent?.command ? '<details><summary>父进程 · PID '+esc(t.parent.pid)+'</summary>'+field("父进程工作目录",t.parent.cwd)+field("父进程完整命令",t.parent.command,true)+'</details>' : ""}
    </section>`;
}
function renderDetail() {
  if (!selected) return;
  const n = selected, d = n.data;
  $("#identity").innerHTML = `<h2>${esc(n.name)}${demo ? " · 演示" : ""}</h2><span>${esc(addr(n))}　${esc(models(n))} ${d ? " · "+time(d.time) : ""}</span>`;
  const body = $("#detailbody");
  $("#resample").classList.toggle("spin",!!n.busy);
  $("#resample").hidden = demo;
  if (!d) {
    body.innerHTML = '<div class="empty">'+esc(n.error || "正在查询任务…")+'</div>';
    return;
  }
  const allocations = new Map();
  for (const job of d.jobs) {
    if (!allocations.has(job.pid)) allocations.set(job.pid, []);
    allocations.get(job.pid).push(job);
  }
  const tasks = d.tasks.filter(t => !filter || allocations.get(t.pid)?.some(j => j.device === filter));
  const owners = [...new Set(tasks.map(t => [t.user, t.name || t.container?.slice(0,12)]
    .filter(Boolean).join(" · ")).filter(Boolean))];
  const warn = [n.error && n.error+" · 显示上次采样（"+time(d.time)+"），数据可能已过期", ...d.warnings].filter(Boolean);
  const opened = [...body.querySelectorAll("details[open] summary")].map(s => s.textContent);
  const scroll = body.scrollTop;
  body.innerHTML = `<div class="chips">${[null,...d.cards.map(c => c.id)].map((id,i) =>
    `<button class="${filter === id ? "chosen" : ""}" data-index="${i}">${esc(id ?? "全部设备")}</button>`).join("")}</div>
    ${warn.length ? '<div class="warning">'+esc(warn.join(" · "))+'</div>' : ""}
    <h2>占卡进程 <small>${tasks.length}</small></h2>
    ${owners.length ? '<div class="owners">账号与容器　'+owners.map(esc).join('，')+'</div>' : ""}
    <p class="note">命令可能含敏感参数，请谨慎分享。PWD 可能继承自父进程。若任务会切换目录，启动时可在命令前加 <code>CARDSCOPE_DIR="$PWD"</code> 标记启动路径。</p>
    ${tasks.map(t => taskRow(t,allocations.get(t.pid) || [])).join("") ||
      '<div class="empty">'+(d.jobs.length && !d.tasks.length ? "未能读取任务详情" : "驱动未报告占卡进程")+'</div>'}`;
  body.querySelectorAll("details").forEach(e => e.open = opened.includes(e.querySelector("summary").textContent));
  body.scrollTop = scroll;
}
let renderPending = false, rowsChanged = false;
function scheduleRender(updateRows = false) {
  rowsChanged ||= updateRows;
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(() => {
    renderPending = false;
    if (rowsChanged) render();
    else renderStats();
    rowsChanged = false;
  });
}
async function sample(n) {
  if (demo || !nodes.includes(n) || n.busy) return;
  n.busy = true;
  scheduleRender();
  if (selected === n) $("#resample").classList.add("spin");
  try {
    // Atomically replace the entire snapshot, including an empty process list.
    n.data = await api("sample",{id:n.id});
    n.error = "";
  } catch(e) {
    n.error = e.message;
  } finally {
    n.busy = false;
    scheduleRender(true);
    if (selected === n) renderDetail();
  }
}
function refresh() {
  if (!demo) nodes.forEach(sample);
}
function schedule() {
  clearInterval(timer);
  const seconds = Number($("#interval").value);
  if (seconds) timer = setInterval(() => {
    if (!document.hidden && !(selected && window.getSelection().toString())) refresh();
  },seconds*1000);
}
document.addEventListener("visibilitychange", () => {
  const interval = Number($("#interval").value) * 1000;
  if (document.hidden || !interval || demo) return;
  // A minimized window may have skipped many polls. Refresh overdue hosts
  // immediately on return, while keeping their last snapshot available.
  for (const n of nodes) {
    if (!n.data || Date.now() - n.data.time >= interval) sample(n);
  }
  schedule();
});

$("#monitor").onclick = () => { management = false; render(); };
$("#manage").onclick = () => { management = true; render(); };
$("#demo").onclick = () => {
  demo = !demo;
  management = false;
  resetFilters();
  render();
  if (!demo) refresh();
};
$("#refresh").onclick = refresh;
$("#interval").onchange = schedule;
$("#query").oninput = render;
$("#status").onchange = render;
$("#resample").onclick = () => sample(selected);
$("#details").onclose = () => {
  selected = undefined;
  $("#detailbody").replaceChildren();
};
document.addEventListener("click",async event => {
  const button = event.target.closest("button");
  const row = event.target.closest(".row");
  if (button?.classList.contains("close")) button.closest("dialog").close();
  if (button?.classList.contains("add")) {
    if (offline) return notify("请双击 CardScope.exe 后添加服务器");
    $("#connect").reset();
    clearPin();
    $("#editor").showModal();
  }
  if (button?.hasAttribute("data-reset")) {resetFilters(); render();}
  if (button?.hasAttribute("data-copy")) {
    try {
      await navigator.clipboard.writeText(button.previousElementSibling.textContent);
      notify("已复制");
    } catch {notify("无法访问剪贴板，请手动选择文本");}
  }
  if (button?.hasAttribute("data-index")) {
    filter = selected.data.cards[Number(button.dataset.index)-1]?.id ?? null;
    renderDetail();
    $("#detailbody").scrollTop = 0;
  }
  if (!row) return;
  const n = current().find(item => item.id === row.dataset.id);
  if (button?.hasAttribute("data-retry")) return sample(n);
  if (button?.hasAttribute("data-remove")) {
    removing = n;
    $("#question").textContent = "从看板移除 "+n.name+" 和已保存的连接信息？远端任务将继续运行。";
    $("#confirm").showModal();
    return;
  }
  selected = n;
  filter = n.data?.cards[button?.dataset.card]?.id ?? null;
  $("#details").showModal();
  renderDetail();
});
$("#remove").onclick = async () => {
  try {
    await api("remove",{id:removing.id});
    nodes = nodes.filter(n => n !== removing);
    $("#confirm").close();
    removing = null;
    render();
  } catch(e) {notify(e.message);}
};
let fingerprint = "";
function clearPin() {
  fingerprint = "";
  $("#submit").textContent = "连接并添加";
  $("#fingerprint").hidden = true;
  $("#formerror").textContent = "";
}
$("#connect").oninput = clearPin;
$("#editor").onclose = () => $("#connect").reset();
$("#connect").onsubmit = async e => {
  e.preventDefault();
  const params = Object.fromEntries(new FormData(e.target));
  const controls = [...e.target.elements];
  controls.forEach(el => el.disabled = true);
  $("#editor").oncancel = ev => ev.preventDefault();
  $("#submit").textContent = "正在连接…";
  $("#formerror").textContent = "";
  try {
    const result = await api("add",{...params, fingerprint});
    if (result.fingerprint) {
      fingerprint = result.fingerprint;
      $("#fingerprint").hidden = false;
      $("#fingerprint").textContent = "首次连接，请与管理员核对 SSH 主机指纹，再确认登录。\n"+fingerprint;
      return;
    }
    nodes.push({...result.node,data:result.sample});
    demo = false;
    resetFilters();
    $("#editor").close();
    render();
    notify("已连接 "+result.node.name);
  } catch(e) {
    $("#formerror").textContent = e.message;
    fingerprint = "";
    $("#fingerprint").hidden = true;
  } finally {
    controls.forEach(el => el.disabled = false);
    $("#editor").oncancel = null;
    $("#submit").textContent = fingerprint ? "确认指纹并连接" : "连接并添加";
  }
};
async function init() {
  if (offline) {
    demo = true;
    $("#demo").hidden = true;
    render();
    return;
  }
  try {
    const result = await api("list");
    nodes = result.nodes;
    $("#save").hidden = !result.save;
    demo = !nodes.length;
    render();
    refresh();
    schedule();
  } catch(e) {
    $("#list").innerHTML = '<div class="empty">'+esc(e.message)+'</div>';
  }
}
init();

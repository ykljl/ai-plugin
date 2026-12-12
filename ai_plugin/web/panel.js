// 前端只负责窗口交互与显示。所有文件路径、归档写入与同步进程都由 Python 校验。
const byId = id => document.getElementById(id);
const view = {
  snapshot: null, signature: "", busy: false, editing: null, platform: null,
  project: null, catalog: [], sessions: [], session: null, offset: 0, request: 0, browseRequest: 0,
};
let toastTimer;
let setupRequested = false;
const unknownModel = "未识别模型";
const unknownMonth = "时间未知";

// 动态内容使用文本节点，归档消息、路径、账号和标题都不会被解释成 HTML。
function make(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}
function badge(text, tone = "") {
  const node = make("span", text, "pill");
  node.dataset.tone = tone;
  return node;
}
function notice(text) {
  const toast = byId("toast");
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 5000);
}
function errorMessage(error) {
  const details = typeof error?.message === "string" ? error.message.split("\n")[0] : "";
  notice(details || "操作暂未完成，请稍后重试。");
}

// 所有按钮经由同一个忙态，防止用户重复提交文件夹确认或启动同步。
function applyControls() {
  const data = view.snapshot;
  const blocked = !data || view.busy;
  const ready = Boolean(data?.output);
  const available = {
    choose: true, start: !data?.can_stop && !data?.starting, stop: data?.can_stop || data?.starting,
    connect: true, index: data?.can_index, archive: data?.has_archive,
    style: ready, mcp: ready, login: !data?.can_stop, local: data?.can_import, chatgpt: data?.can_import,
  };
  for (const [key, active] of Object.entries(available)) byId(key).disabled = blocked || !active;
}
async function transact(task) {
  if (view.busy) return;
  view.busy = true;
  applyControls();
  try {
    await task();
  } catch (error) {
    errorMessage(error);
  } finally {
    view.busy = false;
    await refreshOverview(true);
    applyControls();
    if (view.platform) await refreshBrowser();
  }
}
async function refreshOverview(force = false) {
  if (view.busy || view.editing) return;
  try {
    const data = await window.pywebview.api.snapshot();
    if (view.busy || view.editing) return;
    if (view.platform && view.snapshot && view.snapshot.output !== data.output) showOverview();
    if (!view.snapshot || view.snapshot.output !== data.output || view.snapshot.login !== data.login) {
      byId("login").checked = data.login;
    }
    view.snapshot = data;
    byId("shared-path").value = data.output;
    byId("app-status").textContent = data.starting ? "正在启动" : data.status;
    byId("app-status").dataset.tone = data.status === "实时同步中" ? "live" : "";
    const signature = JSON.stringify([Boolean(data.output), data.sources]);
    if (force || signature !== view.signature) {
      renderSources(data.sources, Boolean(data.output));
      view.signature = signature;
    }
    applyControls();
  } catch (error) {
    byId("app-status").textContent = "暂时无法读取状态";
    if (force) errorMessage(error);
  }
}
function renderSources(sources, configured) {
  const rows = document.createDocumentFragment();
  for (const source of sources) {
    const row = make("tr");
    const platform = make("button", source.name + " ›", "source-link");
    platform.disabled = !configured;
    platform.addEventListener("click", () => openPlatform(source));
    const platformCell = make("td");
    platformCell.append(platform);
    if (source.id === "chatgpt") {
      platformCell.append(make("div", "ChatGPT 读取导出文件 · Codex 读取本机日志", "muted"));
    }
    if (source.id === "gemini-cli" && !source.count) {
      platformCell.append(make("div", "尚未读取到本机记录", "muted"));
    }

    const accountCell = make("td");
    const field = make("button", "", "account-field");
    field.disabled = !configured;
    field.title = "点击编辑账号，点击外部或按 Enter 保存";
    field.setAttribute("aria-label", source.name + "账号，" + (source.account || "点击填写"));
    field.append(make("span", "✎"), make("span", source.account || "点击填写账号"));
    field.addEventListener("click", () => editAccount(source, accountCell));
    accountCell.append(field);

    const aggregate = make("td");
    aggregate.append(badge(source.count ? "已聚合" : "未聚合", source.count ? "archived" : ""));
    if (source.pending) {
      const warning = make("div", source.pending + " 个会话待核对", "muted");
      warning.title = "有源文件不完整或暂时无法读取，已归档的历史仍保留。";
      aggregate.append(warning);
    }
    const sync = make("td");
    sync.append(badge(source.sync, source.sync === "实时同步中" ? "live" : ""));
    row.append(platformCell, accountCell, make("td", source.count), aggregate, sync);
    rows.append(row);
  }
  byId("sources").replaceChildren(rows);
}
function editAccount(source, cell) {
  if (view.editing) return;
  const input = make("input", "", "account-input");
  input.type = "text";
  input.value = source.account;
  input.placeholder = "输入账号，回车保存";
  input.setAttribute("aria-label", source.name + "账号");
  let finished = false;
  const listeners = new AbortController();
  view.editing = input;
  cell.replaceChildren(input);
  input.focus();
  input.select();

  // 失焦和点空白都提交；Esc 明确取消。finished 使多个焦点事件只触发一次。
  async function finish(save) {
    if (finished) return;
    finished = true;
    listeners.abort();
    const value = input.value;
    try {
      if (save && value !== source.account) {
        await window.pywebview.api.account(source.id, value);
        notice("账号已保存。");
      }
    } catch (error) {
      errorMessage(error);
    } finally {
      view.editing = null;
      await refreshOverview(true);
      if (input.isConnected) renderSources(view.snapshot.sources, Boolean(view.snapshot.output));
    }
  }
  input.addEventListener("blur", () => finish(true));
  input.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Escape" || event.key === "Enter") {
      event.preventDefault();
      finish(event.key === "Enter");
    }
  });
  document.addEventListener("pointerdown", event => {
    if (!cell.contains(event.target)) finish(true);
  }, {capture: true, signal: listeners.signal});
}

function showOverview() {
  view.platform = null;
  view.session = null;
  view.browseRequest++;
  view.request++;
  byId("browser").hidden = true;
  byId("overview").hidden = false;
}
async function openPlatform(platform) {
  view.platform = platform;
  view.sessions = [];
  view.catalog = [];
  view.session = null;
  view.project = null;
  view.request++;
  byId("platform-title").textContent = platform.name;
  byId("overview").hidden = true;
  byId("browser").hidden = false;
  byId("sort").value = "recent";
  byId("model").replaceChildren();
  byId("month").replaceChildren();
  renderProjects();
  renderSessions();
  await refreshBrowser(true);
}
async function refreshBrowser(force = false) {
  if (!view.platform || view.busy) return;
  const request = ++view.browseRequest;
  try {
    const source = view.platform.id;
    const [sessions, catalog] = await Promise.all([
      window.pywebview.api.browse(source), window.pywebview.api.projects(source),
    ]);
    if (request !== view.browseRequest) return;
    if (force || JSON.stringify([sessions, catalog]) !== JSON.stringify([view.sessions, view.catalog])) {
      view.sessions = sessions;
      view.catalog = catalog;
      if (view.project !== null && !sessions.some(row => row.project === view.project)
          && !catalog.some(project => project.key === view.project)) view.project = null;
      renderProjects();
      renderSessions();
    }
  } catch (error) {
    if (force && request === view.browseRequest) errorMessage(error);
  }
}
function renderProjects() {
  // 清单与归档分开：没有聊天的项目也进入列表，消息数显示 0。
  const names = new Map(view.catalog.map(project => [project.key, project.name]));
  const counts = new Map(view.catalog.map(project => [project.key, 0]));
  for (const session of view.sessions) counts.set(session.project, (counts.get(session.project) || 0) + session.count);
  const total = view.sessions.reduce((sum, session) => sum + session.count, 0);
  // 给合并平台保留来源明细，防止把本机 Codex 的同步理解成在线账号已接入。
  const codex = view.sessions.filter(row => isCodex(row)).length;
  byId("source-summary").textContent = view.platform.id === "chatgpt"
    ? `ChatGPT ${view.sessions.length - codex} 个会话 · Codex ${codex} 个会话`
    : `${view.sessions.length} 个会话 · ${total} 条消息`;
  const entries = [[null, total], ...[...counts].sort((a, b) => b[1] - a[1]
    || (names.get(a[0]) || a[0]).localeCompare(names.get(b[0]) || b[0], "zh-CN"))];
  const rows = entries.map(([project, count]) => {
    const button = make("button", "", "project-link");
    const fallback = project === null ? "全部项目" : project === "" ? "未识别项目"
      : project.split(" | ").map(path => path.split(/[\\\\/]/).filter(Boolean).at(-1) || path).join("、");
    const stableKey = project?.startsWith("@antigravity/") || project?.startsWith("@chatgpt/") || project?.startsWith("@codex/");
    const name = names.get(project) || (stableKey ? "未命名项目" : fallback);
    button.title = name;
    button.setAttribute("aria-pressed", String(view.project === project));
    button.append(make("span", name), make("span", count, "muted"));
    button.addEventListener("click", () => {
      view.project = project;
      renderProjects();
      renderSessions();
    });
    return button;
  });
  byId("projects").replaceChildren(...rows);
  const projectCount = counts.size - Number(counts.has(""));
  byId("project-count").textContent = projectCount ? projectCount + " 个项目 · 按消息数排行" : "按消息数排行";
}
function setOptions(select, options) {
  const previous = select.value;
  select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  if (options.some(([value]) => value === previous)) select.value = previous;
}
// 兼容本机日志和外部接入两种来源编号。
function isCodex(row) {
  return ["codex", "inbox:codex"].includes(row.source);
}
function renderSessions() {
  const local = view.sessions.filter(row => view.project === null || view.project === row.project);
  const models = new Set(local.flatMap(row => row.models.length ? row.models : [unknownModel]));
  const months = new Set(local.map(row => row.month));
  setOptions(byId("model"), [["", "所有模型"], ...[...models].sort().map(value => [value, value])]);
  const dates = [...months].sort((a, b) => a === unknownMonth ? 1 : b === unknownMonth ? -1 : b.localeCompare(a));
  setOptions(byId("month"), [["", "所有时间"], ...dates.map(value => [value, value])]);
  const model = byId("model").value;
  const month = byId("month").value;
  const sort = byId("sort").value;
  const filtered = local.filter(row => (!model || (row.models.length ? row.models : [unknownModel]).includes(model))
    && (!month || row.month === month));
  filtered.sort((a, b) => b.latest.localeCompare(a.latest) || a.identifier.localeCompare(b.identifier));
  if (sort === "count") filtered.sort((a, b) => b.count - a.count);
  if (sort === "model") filtered.sort((a, b) => (a.models[0] || unknownModel).localeCompare(b.models[0] || unknownModel));
  const rows = filtered.map(session => {
    const tr = make("tr");
    tr.dataset.identifier = sessionKey(session);
    const title = make("td");
    const origin = view.platform.id === "chatgpt" ? (isCodex(session) ? "Codex · " : "ChatGPT · ") : "";
    const open = make("button", origin + (session.title || "未命名会话"), "chat-link");
    open.title = open.textContent;
    open.addEventListener("click", () => selectSession(session));
    title.append(open);
    const modelNames = make("td", session.models.join("、") || unknownModel);
    modelNames.title = modelNames.textContent;
    tr.append(title, modelNames, make("td", session.time), make("td", session.count));
    return tr;
  });
  byId("sessions").replaceChildren(...rows);
  const empty = byId("empty-sessions");
  empty.hidden = Boolean(rows.length);
  empty.textContent = view.project !== null && !local.length ? "此项目暂无本地归档聊天。"
    : view.sessions.length ? "当前筛选下没有会话。"
      : view.platform.id === "gemini-cli" ? "未发现 Gemini 本机命令行日志或接入快照。网页聊天不会自动写入本机。"
      : view.platform.id === "chatgpt" ? "可返回首页导入 ChatGPT 导出文件，或单次更新本机 Codex 聊天。"
      : "此平台暂无本地归档聊天。";
  const selection = filtered.find(item => sessionKey(item) === sessionKey(view.session)) || filtered[0];
  if (sessionKey(selection) !== sessionKey(view.session) || selection?.count !== view.session?.count || !selection) {
    selectSession(selection || null);
  } else {
    // 只改索引时保留当前滚动位置，同时刷新右侧的原标题。
    view.session = selection;
    byId("chat-title").textContent = selection.title || "未命名会话";
    markSelected();
  }
}
// 各入口可能采集到同编号的会话，使用入口与编号共同标记所选记录。
function sessionKey(session) {
  return session ? session.source + "|" + session.identifier : "";
}
function markSelected() {
  for (const row of byId("sessions").rows) row.toggleAttribute("data-selected", row.dataset.identifier === sessionKey(view.session));
}
async function selectSession(session) {
  view.session = session;
  view.offset = 0;
  view.request++;
  markSelected();
  byId("chat-title").textContent = session ? session.title || "未命名会话" : "选择会话";
  byId("chat-details").textContent = session ? session.count + " 条消息" : "";
  byId("messages").replaceChildren();
  byId("more").hidden = true;
  if (session) await loadMessages();
}
async function loadMessages() {
  if (!view.platform || !view.session) return;
  const request = ++view.request;
  byId("more").disabled = true;
  try {
    const data = await window.pywebview.api.messages(view.platform.id, view.session.identifier, view.offset, view.session.source);
    if (request !== view.request) return;
    const entries = data.items.map(message => {
      const card = make("article", "", "message");
      card.dataset.role = message.role === "user" ? "user" : "assistant";
      const label = [message.role === "user" ? "你" : "AI", message.model, message.created_at].filter(Boolean).join(" · ");
      card.append(make("strong", label), make("pre", message.text, "message-text"));
      return card;
    });
    byId("messages").append(...entries);
    view.offset += entries.length;
    byId("more").hidden = view.offset >= data.total || !entries.length;
  } catch (error) {
    if (request === view.request) errorMessage(error);
  } finally {
    byId("more").disabled = false;
  }
}

async function propose(mode) {
  await transact(async () => {
    const proposal = await window.pywebview.api.propose(mode);
    if (!proposal) return;
    const dialog = byId("confirm");
    byId("confirm-heading").textContent = proposal.title || "确认共享文件夹";
    byId("confirm-path").textContent = proposal.path;
    byId("confirm-text").textContent = proposal.prompt;
    dialog.returnValue = "";
    dialog.showModal();
    const result = await new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue), {once: true}));
    if (result === "ok") notice(await window.pywebview.api.confirm(proposal.token, byId("login").checked));
    else await window.pywebview.api.cancel(proposal.token);
  });
}
async function copyText(text) {
  const input = make("textarea");
  input.value = text;
  byId("toast").after(input);
  input.select();
  const ok = document.execCommand("copy");
  input.remove();
  if (!ok) await navigator.clipboard.writeText(text);
}
for (const [button, mode] of [["choose", "select"], ["start", "start"], ["connect", "connect"], ["local", "local"], ["chatgpt", "chatgpt"]]) {
  byId(button).addEventListener("click", () => propose(mode));
}
for (const name of ["stop", "index", "archive", "style", "mcp"]) {
  byId(name).addEventListener("click", () => transact(async () => {
    const result = await window.pywebview.api.action(name);
    if (name === "mcp") {
      await copyText(result);
      notice("已复制本地 MCP 配置。");
    } else notice(result);
  }));
}
for (const id of ["model", "month", "sort"]) byId(id).addEventListener("change", renderSessions);
byId("back").addEventListener("click", showOverview);
byId("home").addEventListener("click", event => { event.preventDefault(); showOverview(); });
byId("more").addEventListener("click", loadMessages);
// 防止拖入文件或网址时将窗口导航到其他页面。
for (const event of ["drop", "dragover"]) document.addEventListener(event, e => e.preventDefault());
window.memoryHubOpenSetup = () => {
  if (window.pywebview?.api) propose("select");
  else setupRequested = true;
};

let ready = false;
async function initialize() {
  if (ready) return;
  ready = true;
  await refreshOverview(true);
  if (setupRequested) propose("select");
  async function poll() {
    await refreshOverview();
    if (view.platform) await refreshBrowser();
    setTimeout(poll, 1800);
  }
  setTimeout(poll, 1800);
}
applyControls();
window.addEventListener("pywebviewready", initialize, {once: true});
if (window.pywebview?.api?.snapshot) initialize();

/* 自定义 LLM 工具工坊 —— Plugin View 前端（官方 AstrBotPluginView Bridge 规范）
 * - 通过 window.AstrBotPluginView（window.AstrBotPluginPage 为别名）与后端通信
 * - endpoint 为插件内相对路径，如 "tools"、"tools/save"
 * - iframe 沙箱禁用 alert/confirm/prompt，改用内联 UI
 * - AI 代写默认使用配置文件指定的模型，页面可切换
 */
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;

async function apiGet(endpoint, params) {
  if (!bridge) throw new Error("未检测到 AstrBot Plugin View Bridge（需 AstrBot >= 4.24.1）");
  return await bridge.apiGet(endpoint, params || {});
}
async function apiPost(endpoint, body) {
  if (!bridge) throw new Error("未检测到 AstrBot Plugin View Bridge（需 AstrBot >= 4.24.1）");
  return await bridge.apiPost(endpoint, body || {});
}

const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])
  );

const state = {
  tools: [],
  editing: null,
  providers: [],
  configDefaultId: "",
  effectiveDefaultId: "",
  sourceHint: "",
};

// ============ 模型列表 ============
async function loadProviders() {
  const sel = $("f-provider");
  try {
    const data = await apiGet("providers");
    state.providers = Array.isArray(data?.providers) ? data.providers : [];
    state.configDefaultId = data?.config_default_id || "";
    state.effectiveDefaultId = data?.effective_default_id || "";
    state.sourceHint = data?.source_hint || "";

    sel.innerHTML = "";
    // 「配置默认」选项
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = state.configDefaultId
      ? `配置默认 (${providerLabel(state.configDefaultId)})`
      : "跟随宿主默认（未在配置指定）";
    sel.appendChild(defOpt);

    state.providers.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.model || p.id}  ·  ${p.type}`;
      sel.appendChild(opt);
    });

    // 默认选中生效的默认模型
    if (state.effectiveDefaultId) sel.value = state.effectiveDefaultId;
    if (!sel.value) sel.value = "";

    updateProviderHint();
  } catch (e) {
    sel.innerHTML = '<option value="">（无法获取模型列表）</option>';
    $("provider-hint").textContent = e.message;
  }
}

function providerLabel(id) {
  const p = state.providers.find((x) => x.id === id);
  return p ? p.model || p.id : id;
}

function updateProviderHint() {
  const chosen = $("f-provider").value;
  if (!chosen) {
    $("provider-hint").textContent = state.configDefaultId
      ? `将使用配置默认模型：${providerLabel(state.configDefaultId)}`
      : "未在配置指定模型，将跟随 AstrBot 宿主默认聊天模型。";
  } else {
    const isConfig = chosen === state.configDefaultId;
    $("provider-hint").textContent = isConfig
      ? `使用配置默认模型：${providerLabel(chosen)}`
      : `手动选择模型：${providerLabel(chosen)}`;
  }
}

// ============ 工具列表 ============
async function loadTools() {
  try {
    const data = await apiGet("tools");
    state.tools = Array.isArray(data?.tools) ? data.tools : [];
    renderList();
  } catch (e) {
    $("list-empty").hidden = false;
    $("list-empty").textContent = "加载失败：" + e.message;
  }
}

function renderList() {
  const ul = $("tool-list");
  ul.innerHTML = "";
  $("list-empty").hidden = state.tools.length > 0;
  state.tools.forEach((t) => {
    const li = document.createElement("li");
    li.className = "tool-item" + (state.editing && state.editing.name === t.name ? " active" : "");
    const enabled = t.enabled !== false;
    li.innerHTML = `
      <div class="ti-main">
        <span class="ti-dot ${enabled ? "on" : "off"}"></span>
        <span class="ti-name">${esc(t.name)}</span>
        <span class="ti-kind">${esc(t.kind)}</span>
      </div>
      <div class="ti-desc">${esc((t.description || "").slice(0, 60))}</div>
      <div class="ti-actions">
        <button class="mini" data-act="toggle">${enabled ? "停用" : "启用"}</button>
        <button class="mini danger" data-act="del">删除</button>
        <span class="confirm" hidden>确认删除？
          <button class="mini danger" data-act="del-yes">是</button>
          <button class="mini" data-act="del-no">否</button>
        </span>
      </div>`;
    li.querySelector(".ti-main").addEventListener("click", () => editTool(t));
    li.querySelector('[data-act="toggle"]').addEventListener("click", (e) => {
      e.stopPropagation();
      toggleTool(t);
    });
    const cf = li.querySelector(".confirm");
    li.querySelector('[data-act="del"]').addEventListener("click", (e) => {
      e.stopPropagation();
      cf.hidden = false;
    });
    li.querySelector('[data-act="del-no"]').addEventListener("click", (e) => {
      e.stopPropagation();
      cf.hidden = true;
    });
    li.querySelector('[data-act="del-yes"]').addEventListener("click", (e) => {
      e.stopPropagation();
      delTool(t);
    });
    ul.appendChild(li);
  });
}

// ============ 编辑 ============
function editTool(t) {
  state.editing = t;
  switchTab("manual");
  $("editor-title").textContent = "编辑：" + t.name;
  $("f-name").value = t.name || "";
  $("f-name").disabled = true;
  $("f-desc").value = t.description || "";
  $("f-kind").value = t.kind === "http" ? "http" : "python";
  $("f-timeout").value = t.timeout || 15;
  $("f-code").value = t.code || "";
  $("f-url").value = t.url || "";
  $("f-method").value = t.method || "GET";
  $("f-headers").value = JSON.stringify(t.headers || {});
  $("f-schema").value = t.params_schema ? JSON.stringify(t.params_schema, null, 2) : "";
  $("f-enabled").checked = t.enabled !== false;
  $("kind-badge").hidden = false;
  $("kind-badge").textContent = t.kind;
  toggleKindFields();
  renderList();
}

function newTool() {
  state.editing = null;
  $("form-manual").reset();
  $("editor-title").textContent = "新建工具";
  $("f-name").disabled = false;
  $("f-timeout").value = 15;
  $("f-enabled").checked = true;
  $("kind-badge").hidden = true;
  $("save-msg").textContent = "";
  $("test-result").hidden = true;
  toggleKindFields();
  renderList();
}

function toggleKindFields() {
  const kind = $("f-kind").value;
  $("python-fields").hidden = kind !== "python";
  $("http-fields").hidden = kind !== "http";
}

async function saveTool(e) {
  e.preventDefault();
  const kind = $("f-kind").value;
  let schema;
  const schemaRaw = $("f-schema").value.trim();
  if (schemaRaw) {
    try {
      schema = JSON.parse(schemaRaw);
    } catch (err) {
      setMsg("save-msg", "参数 Schema 不是合法 JSON", true);
      return;
    }
  }
  let headers = {};
  if (kind === "http" && $("f-headers").value.trim()) {
    try {
      headers = JSON.parse($("f-headers").value);
    } catch (err) {
      setMsg("save-msg", "请求头不是合法 JSON", true);
      return;
    }
  }
  const payload = {
    name: $("f-name").value.trim(),
    description: $("f-desc").value.trim(),
    kind,
    timeout: parseInt($("f-timeout").value, 10) || 15,
    enabled: $("f-enabled").checked,
    code: $("f-code").value,
    url: $("f-url").value.trim(),
    method: $("f-method").value,
    headers,
    params_schema: schema,
  };
  try {
    const data = await apiPost("tools/save", payload);
    setMsg("save-msg", "已保存 ✅");
    state.editing = data.tool;
    $("f-name").disabled = true;
    await loadTools();
    loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}

// ============ AI 代写 ============
async function genTool(e) {
  e.preventDefault();
  const prompt = $("f-prompt").value.trim();
  if (!prompt) return;
  const providerId = $("f-provider").value; // "" 表示用配置默认
  setMsg("gen-msg", "生成中…");
  try {
    const data = await apiPost("tools/generate", {
      prompt,
      provider_id: providerId,
      save: $("f-autosave").checked,
    });
    $("gen-preview").hidden = false;
    $("gen-preview").textContent = JSON.stringify(data.definition, null, 2);
    const used = data.provider || {};
    const usedLabel = used.provider_id ? providerLabel(used.provider_id) : "?";
    const srcMap = { request: "手动选择", config: "配置默认", host: "宿主默认" };
    const srcLabel = srcMap[used.source] || used.source || "";
    setMsg(
      "gen-msg",
      (data.saved ? "已生成并保存 ✅" : "已生成（未保存）") + `　模型：${usedLabel}（${srcLabel}）`
    );
    if (data.saved) {
      await loadTools();
      loadStats();
      editTool(data.saved);
    }
  } catch (err) {
    setMsg("gen-msg", err.message, true);
  }
}

// ============ 试运行 ============
async function testTool() {
  if (!state.editing) {
    $("test-result").hidden = false;
    $("test-result").textContent = "请先选择或保存一个工具";
    return;
  }
  let args;
  try {
    args = JSON.parse($("f-testargs").value || "{}");
  } catch (err) {
    $("test-result").hidden = false;
    $("test-result").textContent = "参数不是合法 JSON";
    return;
  }
  $("test-result").hidden = false;
  $("test-result").textContent = "运行中…";
  try {
    const data = await apiPost("tools/test", { name: state.editing.name, args });
    $("test-result").textContent =
      typeof data.result === "string" ? data.result : JSON.stringify(data.result, null, 2);
    loadLogs();
    loadStats();
  } catch (err) {
    $("test-result").textContent = "❌ " + err.message;
  }
}

// ============ 启停 / 删除 ============
async function toggleTool(t) {
  try {
    await apiPost("tools/toggle", { name: t.name, enabled: t.enabled === false });
    await loadTools();
    loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}
async function delTool(t) {
  try {
    await apiPost("tools/delete", { name: t.name });
    if (state.editing && state.editing.name === t.name) newTool();
    await loadTools();
    loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}

// ============ 日志 / 统计 ============
async function loadLogs() {
  try {
    const data = await apiGet("logs");
    const body = $("log-body");
    body.innerHTML = "";
    (data?.logs || []).forEach((l) => {
      const tr = document.createElement("tr");
      const d = new Date((l.ts || 0) * 1000);
      const ts = isNaN(d.getTime()) ? "-" : d.toLocaleString();
      tr.innerHTML = `<td>${esc(ts)}</td><td>${esc(l.name)}</td><td>${esc(
        l.source
      )}</td><td class="${l.ok ? "ok" : "bad"}">${l.ok ? "成功" : "失败"}</td><td class="detail">${esc(
        l.detail
      )}</td>`;
      body.appendChild(tr);
    });
  } catch (err) {
    /* 静默 */
  }
}
async function loadStats() {
  try {
    const s = await apiGet("stats");
    $("stat-total").textContent = s.total_tools;
    $("stat-enabled").textContent = s.enabled_tools;
    $("stat-calls").textContent = s.recent_calls;
  } catch (err) {
    /* 静默 */
  }
}

// ============ UI 辅助 ============
function setMsg(id, text, isErr) {
  const el = $(id);
  el.textContent = text;
  el.className = "msg" + (isErr ? " err" : " ok");
}
function switchTab(tab) {
  document.querySelectorAll(".tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.tab === tab)
  );
  $("form-manual").hidden = tab !== "manual";
  $("form-ai").hidden = tab !== "ai";
}

// ============ 初始化 ============
async function init() {
  if (bridge && typeof bridge.ready === "function") {
    try {
      await bridge.ready();
      $("bridge-state").textContent = "已连接";
    } catch (e) {
      $("bridge-state").textContent = "桥接就绪失败";
    }
  } else {
    $("bridge-state").textContent = "桥接不可用";
  }

  $("btn-refresh").addEventListener("click", () => {
    loadTools();
    loadStats();
  });
  $("btn-new").addEventListener("click", newTool);
  $("form-manual").addEventListener("submit", saveTool);
  $("form-ai").addEventListener("submit", genTool);
  $("f-kind").addEventListener("change", toggleKindFields);
  $("f-provider").addEventListener("change", updateProviderHint);
  $("btn-test").addEventListener("click", testTool);
  $("btn-refresh-logs").addEventListener("click", loadLogs);
  document.querySelectorAll(".tab").forEach((b) =>
    b.addEventListener("click", () => switchTab(b.dataset.tab))
  );

  await loadProviders();
  await loadTools();
  await loadStats();
  await loadLogs();
}

init();

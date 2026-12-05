/* 自定义 LLM 工具工坊 —— Plugin View 前端
 *
 * 规范要点：
 * - 仅通过 window.AstrBotPluginView（AstrBotPluginPage 为别名）访问后端；
 *   endpoint 为插件内相对路径（tools、tools/save…），由宿主拼接 URL 与鉴权。
 * - iframe 沙箱禁用 alert/confirm/prompt，一律用内联 UI。
 * - 主题由 bridge 注入 data-theme 与 --astrbot-color-*，CSS 直接使用。
 */
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;

const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

/* ---------------- 请求层 ---------------- */
const api = {
  async get(endpoint, params) {
    if (!bridge) throw new Error("未检测到 AstrBot Plugin View Bridge（需 AstrBot >= 4.24.1）");
    return await bridge.apiGet(endpoint, params || {});
  },
  async post(endpoint, body) {
    if (!bridge) throw new Error("未检测到 AstrBot Plugin View Bridge（需 AstrBot >= 4.24.1）");
    return await bridge.apiPost(endpoint, body || {});
  },
};

/* ---------------- 状态 ---------------- */
const state = {
  tools: [],
  editing: null,
  providers: [],
  configDefaultId: "",
  hostDefaultId: "",
  effectiveDefaultId: "",
  modelNames: [],
};

const SOURCE_LABEL = { request: "手动选择", config: "插件配置", host: "宿主默认", none: "无" };

/* ---------------- 模型区块 ---------------- */
function providerLabel(id) {
  if (!id) return "（未指定）";
  const p = state.providers.find((x) => x.id === id);
  return p ? `${p.model || p.id} · ${p.type}` : id;
}

async function loadProviders() {
  const sel = $("f-provider");
  try {
    const data = await api.get("providers");
    state.providers = Array.isArray(data?.providers) ? data.providers : [];
    state.configDefaultId = data?.config_default_id || "";
    state.hostDefaultId = data?.host_default_id || "";
    state.effectiveDefaultId = data?.effective_default_id || "";

    sel.innerHTML = "";
    if (!state.providers.length) {
      const o = document.createElement("option");
      o.value = "";
      o.textContent = "（宿主未配置可用模型）";
      sel.appendChild(o);
      sel.disabled = true;
    } else {
      const auto = document.createElement("option");
      auto.value = "__auto__";
      auto.textContent = state.configDefaultId
        ? `自动（配置默认：${providerLabel(state.configDefaultId)}）`
        : `自动（跟随宿主：${providerLabel(state.hostDefaultId)}）`;
      sel.appendChild(auto);

      state.providers.forEach((p) => {
        const o = document.createElement("option");
        o.value = p.id;
        const marks = [];
        if (p.id === state.configDefaultId) marks.push("配置默认");
        if (p.id === state.hostDefaultId) marks.push("宿主默认");
        const suffix = marks.length ? `  ·  ${marks.join(" / ")}` : "";
        o.textContent = `${p.model || p.id} · ${p.type}${suffix}`;
        sel.appendChild(o);
      });
      sel.disabled = false;
      sel.value = "__auto__";
    }

    // 配置无效提示
    if (data && data.config_raw_id && data.config_valid === false) {
      setTag("tag-config", `配置默认：${data.config_raw_id}（不存在）`);
    } else {
      setTag("tag-config", `配置默认：${providerLabel(state.configDefaultId)}`);
    }
    setTag("tag-host", `宿主默认：${providerLabel(state.hostDefaultId)}`);
    updateModelMeta();
    await refreshModelOptions();
  } catch (e) {
    sel.innerHTML = `<option value="__auto__">自动（模型列表获取失败）</option>`;
    setTag("tag-config", "配置默认：—");
    setTag("tag-host", "宿主默认：—");
    $("provider-hint").textContent = e.message;
  }
}

function setTag(id, text) {
  const el = $(id);
  if (el) el.textContent = text;
}

function selectedProviderId() {
  const v = $("f-provider").value;
  return v === "__auto__" ? "" : v;
}

function updateModelMeta() {
  const chosen = selectedProviderId();
  const effective = chosen || state.effectiveDefaultId;
  setTag(
    "tag-effective",
    `生效模型：${providerLabel(effective)}${chosen ? "（手动）" : "（自动）"}`
  );
  $("provider-hint").textContent = chosen
    ? "本次代写将使用你手动选择的模型。"
    : state.configDefaultId
      ? "使用插件配置 ai_provider_id 指定的模型。"
      : "插件未配置模型，跟随 AstrBot 宿主默认聊天模型。";
}

async function refreshModelOptions() {
  const pid = selectedProviderId() || state.effectiveDefaultId;
  const dl = $("model-options");
  dl.innerHTML = "";
  state.modelNames = [];
  if (!pid) return;
  try {
    const data = await api.get("providers/models", { provider_id: pid });
    state.modelNames = Array.isArray(data?.models) ? data.models : [];
    state.modelNames.forEach((m) => {
      const o = document.createElement("option");
      o.value = m;
      dl.appendChild(o);
    });
  } catch (e) {
    /* 拉取失败不阻塞界面，用户可手填 */
  }
}

/* ---------------- 工具列表 ---------------- */
async function loadTools() {
  try {
    const data = await api.get("tools");
    state.tools = Array.isArray(data?.tools) ? data.tools : [];
    renderList();
  } catch (e) {
    const el = $("list-empty");
    el.hidden = false;
    el.textContent = "加载失败：" + e.message;
  }
}

function renderList() {
  const ul = $("tool-list");
  ul.innerHTML = "";
  $("list-empty").hidden = state.tools.length > 0;
  state.tools.forEach((t) => {
    const li = document.createElement("li");
    const active = state.editing && state.editing.name === t.name;
    li.className = "tool-item" + (active ? " active" : "");
    const on = t.enabled !== false;
    li.innerHTML = `
      <div class="ti-head">
        <span class="dot ${on ? "on" : "off"}"></span>
        <span class="ti-name">${esc(t.name)}</span>
        <span class="ti-kind">${esc(t.kind)}</span>
      </div>
      <div class="ti-desc">${esc((t.description || "（无描述）").slice(0, 70))}</div>
      <div class="ti-actions">
        <button class="mini" data-act="toggle">${on ? "停用" : "启用"}</button>
        <button class="mini danger" data-act="del">删除</button>
        <span class="confirm" hidden>
          确认删除？
          <button class="mini danger" data-act="del-yes">删除</button>
          <button class="mini" data-act="del-no">取消</button>
        </span>
      </div>`;
    li.querySelector(".ti-head").addEventListener("click", () => editTool(t));
    li.querySelector(".ti-desc").addEventListener("click", () => editTool(t));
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

/* ---------------- 编辑器 ---------------- */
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
  $("test-result").hidden = true;
  $("save-msg").textContent = "";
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
  const k = $("f-kind").value;
  $("python-fields").hidden = k !== "python";
  $("http-fields").hidden = k !== "http";
}

async function saveTool(e) {
  e.preventDefault();
  const kind = $("f-kind").value;
  let schema;
  const schemaRaw = $("f-schema").value.trim();
  if (schemaRaw) {
    try {
      schema = JSON.parse(schemaRaw);
    } catch {
      setMsg("save-msg", "参数 Schema 不是合法 JSON", true);
      return;
    }
  }
  let headers = {};
  if (kind === "http" && $("f-headers").value.trim()) {
    try {
      headers = JSON.parse($("f-headers").value);
    } catch {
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
    const data = await api.post("tools/save", payload);
    setMsg("save-msg", "已保存 ✅");
    state.editing = data.tool;
    $("f-name").disabled = true;
    await loadTools();
    await loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}

/* ---------------- AI 代写 ---------------- */
async function genTool(e) {
  e.preventDefault();
  const prompt = $("f-prompt").value.trim();
  if (!prompt) {
    setMsg("gen-msg", "请先填写需求", true);
    return;
  }
  const providerId = selectedProviderId();
  const model = $("f-model").value.trim();
  setMsg("gen-msg", "生成中…");
  try {
    const data = await api.post("tools/generate", {
      prompt,
      provider_id: providerId,
      model,
      save: $("f-autosave").checked,
    });
    $("gen-preview").hidden = false;
    $("gen-preview").textContent = JSON.stringify(data.definition, null, 2);
    const used = data.provider || {};
    const label = providerLabel(used.provider_id) + (used.model ? ` / ${used.model}` : "");
    const src = SOURCE_LABEL[used.source] || used.source || "";
    setMsg(
      "gen-msg",
      `${data.saved ? "已生成并保存 ✅" : "已生成（未保存）"}　模型：${label}（${src}）`
    );
    if (data.saved) {
      await loadTools();
      await loadStats();
      editTool(data.saved);
    }
  } catch (err) {
    setMsg("gen-msg", err.message, true);
  }
}

/* ---------------- 试运行 / 启停 / 删除 ---------------- */
async function testTool() {
  if (!state.editing) {
    showTest("请先选择或保存一个工具");
    return;
  }
  let args;
  try {
    args = JSON.parse($("f-testargs").value || "{}");
  } catch {
    showTest("参数不是合法 JSON");
    return;
  }
  showTest("运行中…");
  try {
    const data = await api.post("tools/test", { name: state.editing.name, args });
    showTest(
      typeof data.result === "string" ? data.result : JSON.stringify(data.result, null, 2)
    );
    await loadLogs();
    await loadStats();
  } catch (err) {
    showTest("❌ " + err.message);
  }
}
function showTest(text) {
  const el = $("test-result");
  el.hidden = false;
  el.textContent = text;
}

async function toggleTool(t) {
  try {
    await api.post("tools/toggle", { name: t.name, enabled: t.enabled === false });
    await loadTools();
    await loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}
async function delTool(t) {
  try {
    await api.post("tools/delete", { name: t.name });
    if (state.editing && state.editing.name === t.name) newTool();
    await loadTools();
    await loadStats();
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
}

/* ---------------- 日志 / 统计 ---------------- */
async function loadLogs() {
  try {
    const data = await api.get("logs");
    const rows = Array.isArray(data?.logs) ? data.logs : [];
    const body = $("log-body");
    body.innerHTML = "";
    $("log-empty").hidden = rows.length > 0;
    rows.forEach((l) => {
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
  } catch {
    /* 静默 */
  }
}
async function loadStats() {
  try {
    const s = await api.get("stats");
    $("stat-total").textContent = s.total_tools ?? 0;
    $("stat-enabled").textContent = s.enabled_tools ?? 0;
    $("stat-calls").textContent = s.recent_calls ?? 0;
  } catch {
    /* 静默 */
  }
}

/* ---------------- UI 辅助 ---------------- */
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

/* ---------------- 初始化 ---------------- */
async function init() {
  if (bridge && typeof bridge.ready === "function") {
    try {
      const ctx = await bridge.ready();
      $("bridge-state").textContent = ctx ? "已连接 AstrBot" : "已连接";
    } catch {
      $("bridge-state").textContent = "桥接就绪失败";
    }
  } else {
    $("bridge-state").textContent = "桥接不可用（AstrBot 版本过低？）";
  }

  $("btn-refresh").addEventListener("click", () => {
    loadTools();
    loadStats();
  });
  $("btn-new").addEventListener("click", newTool);
  $("form-manual").addEventListener("submit", saveTool);
  $("form-ai").addEventListener("submit", genTool);
  $("f-kind").addEventListener("change", toggleKindFields);
  $("f-provider").addEventListener("change", async () => {
    updateModelMeta();
    await refreshModelOptions();
  });
  $("btn-refresh-models").addEventListener("click", refreshModelOptions);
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

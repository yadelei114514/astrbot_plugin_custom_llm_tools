/* 自定义 LLM 工具工坊 —— 前端逻辑
 * 通过 window.AstrBotPluginPage 桥接与后端交互（apiGet/apiPost），
 * 无桥接时降级为同源 fetch 到 /<plugin_name>/...。
 */
(function () {
  "use strict";

  const PLUGIN = "astrbot_plugin_custom_llm_tools";
  const Bridge = window.AstrBotPluginPage || null;

  // ---- 请求封装 ----
  async function apiGet(path) {
    if (Bridge && typeof Bridge.apiGet === "function") {
      const r = await Bridge.apiGet(path, {});
      return unwrap(r);
    }
    const resp = await fetch(`/${PLUGIN}/${path}`, { credentials: "include" });
    return unwrap(await resp.json());
  }
  async function apiPost(path, body) {
    if (Bridge && typeof Bridge.apiPost === "function") {
      const r = await Bridge.apiPost(path, body);
      return unwrap(r);
    }
    const resp = await fetch(`/${PLUGIN}/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
      credentials: "include",
    });
    return unwrap(await resp.json());
  }
  // 后端统一返回 {status, data} 或 {status:"error", message}
  function unwrap(r) {
    if (!r) throw new Error("无响应");
    if (r.status === "error") throw new Error(r.message || "接口错误");
    if (r.data && r.data.status === "error")
      throw new Error(r.data.message || "接口错误");
    if (r.data && typeof r.data === "object" && "data" in r.data) return r.data.data;
    return r.data;
  }

  // ---- 状态 ----
  const state = { tools: [], editing: null, tab: "manual" };

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])
    );

  // ---- 加载工具 ----
  async function loadTools() {
    try {
      const list = await apiGet("tools");
      state.tools = Array.isArray(list) ? list : [];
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
        </div>`;
      li.querySelector(".ti-main").addEventListener("click", () => editTool(t));
      li.querySelector('[data-act="toggle"]').addEventListener("click", (e) => {
        e.stopPropagation();
        toggleTool(t);
      });
      li.querySelector('[data-act="del"]').addEventListener("click", (e) => {
        e.stopPropagation();
        delTool(t);
      });
      ul.appendChild(li);
    });
  }

  // ---- 编辑表单填充 ----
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
    $("f-headers").value = JSON.stringify(t.headers || {}, null, 0);
    $("f-schema").value = t.params_schema
      ? JSON.stringify(t.params_schema, null, 2)
      : "";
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

  // ---- 保存 ----
  async function saveTool(e) {
    e.preventDefault();
    const kind = $("f-kind").value;
    let schema = null;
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
      params_schema: schema || undefined,
    };
    try {
      const saved = await apiPost("tools/save", payload);
      setMsg("save-msg", "已保存 ✅");
      state.editing = saved;
      $("f-name").disabled = true;
      await loadTools();
      loadStats();
    } catch (err) {
      setMsg("save-msg", err.message, true);
    }
  }

  // ---- AI 代写 ----
  async function genTool(e) {
    e.preventDefault();
    const prompt = $("f-prompt").value.trim();
    if (!prompt) return;
    setMsg("gen-msg", "生成中…");
    try {
      const data = await apiPost("tools/generate", {
        prompt,
        save: $("f-autosave").checked,
      });
      const def = data.definition;
      $("gen-preview").hidden = false;
      $("gen-preview").textContent = JSON.stringify(def, null, 2);
      setMsg("gen-msg", data.saved ? "已生成并保存 ✅" : "已生成（未保存）");
      if (data.saved) {
        await loadTools();
        loadStats();
        editTool(data.saved);
      }
    } catch (err) {
      setMsg("gen-msg", err.message, true);
    }
  }

  // ---- 试运行 ----
  async function testTool() {
    if (!state.editing) {
      alert("先选择或保存一个工具");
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
        typeof data.result === "string"
          ? data.result
          : JSON.stringify(data.result, null, 2);
      loadLogs();
      loadStats();
    } catch (err) {
      $("test-result").textContent = "❌ " + err.message;
    }
  }

  // ---- 启停 / 删除 ----
  async function toggleTool(t) {
    try {
      await apiPost("tools/toggle", { name: t.name, enabled: t.enabled === false });
      await loadTools();
      loadStats();
    } catch (err) {
      alert(err.message);
    }
  }
  async function delTool(t) {
    if (!confirm(`确认删除工具 ${t.name}？`)) return;
    try {
      await apiPost("tools/delete", { name: t.name });
      if (state.editing && state.editing.name === t.name) newTool();
      await loadTools();
      loadStats();
    } catch (err) {
      alert(err.message);
    }
  }

  // ---- 日志 & 统计 ----
  async function loadLogs() {
    try {
      const logs = await apiGet("logs");
      const body = $("log-body");
      body.innerHTML = "";
      (logs || []).forEach((l) => {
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

  // ---- UI 辅助 ----
  function setMsg(id, text, isErr) {
    const el = $(id);
    el.textContent = text;
    el.className = "msg" + (isErr ? " err" : " ok");
  }
  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab").forEach((b) =>
      b.classList.toggle("active", b.dataset.tab === tab)
    );
    $("form-manual").hidden = tab !== "manual";
    $("form-ai").hidden = tab !== "ai";
  }

  // ---- 初始化 ----
  async function init() {
    if (Bridge && typeof Bridge.ready === "function") {
      try {
        const info = await Bridge.ready();
        $("bridge-state").textContent = "已连接";
        if (info && info.isDark) document.body.classList.add("dark");
      } catch (e) {
        $("bridge-state").textContent = "桥接就绪失败";
      }
    } else {
      $("bridge-state").textContent = "降级模式(fetch)";
    }

    $("btn-refresh").addEventListener("click", () => {
      loadTools();
      loadStats();
    });
    $("btn-new").addEventListener("click", newTool);
    $("form-manual").addEventListener("submit", saveTool);
    $("form-ai").addEventListener("submit", genTool);
    $("f-kind").addEventListener("change", toggleKindFields);
    $("btn-test").addEventListener("click", testTool);
    $("btn-refresh-logs").addEventListener("click", loadLogs);
    document.querySelectorAll(".tab").forEach((b) =>
      b.addEventListener("click", () => switchTab(b.dataset.tab))
    );

    await loadTools();
    await loadStats();
    await loadLogs();
  }

  document.addEventListener("DOMContentLoaded", init);
})();

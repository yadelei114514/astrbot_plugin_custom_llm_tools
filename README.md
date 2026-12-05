# 自定义 LLM 工具工坊 (astrbot_plugin_custom_llm_tools)

把手动定义或 AI 代写的逻辑，注册成 **LLM 可调用的工具**，附带一套 WebUI 管理页（Plugin Page）。

## 特性

- **手动注册**：聊天命令或网页里写一段 Python 函数体即可成为工具。
- **AI 代写**：描述需求，调用当前默认 LLM Provider 自动生成工具定义（名/描述/参数 schema/代码），可一键保存。
- **动态分发**：注册的工具通过两个固定 LLM 工具暴露给大模型——
  - `custom_tools_list`：列出当前可用工具；
  - `custom_tool_call`：按名字调用任意工具（参数 JSON）。
- **Plugin Page 管理台**：可视化增删改查、启停、试运行、调用日志与概览统计。
- **多种工具类型**：`python`（本地计算）、`http`（请求外部接口）、`ai_generated`（AI 生成，执行同 python）。

> 设计说明：AstrBot 的 `@filter.llm_tool` 是插件加载期静态注册，运行期无法动态挂载新 LLM 工具。本插件因此采用「单入口动态分发」——固定注册 `custom_tool_call`/`custom_tools_list` 两个工具，由它们在运行时按名路由到你注册的任意工具。

## 版本要求

- **AstrBot 最低版本：`>=4.24.1`**。Plugin View（WebUI 自定义页面）能力自 AstrBot v4.24.1 首次正式引入，本插件的 `views/custom-tools/` 管理台依赖它（`window.AstrBotPluginView` Bridge + `context.register_web_api`）。
- **低于 4.24.1 时**：管理页面不可用，但聊天命令（`/tool_list`、`/tool_add`、`/tool_ai` 等）与 LLM 工具（`custom_tool_call` / `custom_tools_list`）仍可正常工作，只是缺少可视化后台。

## 目录结构

```
astrbot_plugin_custom_llm_tools/
├── main.py            # Star 主类：命令 / LLM 工具 / Web API
├── metadata.yaml
├── _conf_schema.json  # 配置项
├── requirements.txt
├── src/
│   ├── store.py       # 工具定义 JSON 存储（线程安全）
│   ├── executor.py    # python / http 工具执行器
│   └── ai_writer.py   # 调用宿主 Provider 生成工具定义
├── views/custom-tools/   # Plugin View 前端（官方 views 规范）
    ├── index.html
    ├── app.js
    └── style.css
```

## 聊天命令

| 命令 | 说明 | 权限 |
| --- | --- | --- |
| `/tool_list`（`工具列表`） | 列出所有工具 | 所有人 |
| `/tool_add <名> \| <描述> \| <代码>` | 手动注册 python 工具 | 管理员 |
| `/tool_del <名>`（`工具删除`） | 删除工具 | 管理员 |
| `/tool_call <名> [JSON参数]` | 手动调用工具 | 所有人 |
| `/tool_ai <需求>`（`AI写工具`） | AI 代写并注册 | 管理员 |

`/tool_add` 示例：

```
/tool_add add_num | 两个数相加 | a=args.get('a',0)
b=args.get('b',0)
result=a+b
```

## Python 工具代码约定

- 代码是**一段语句**（不是函数定义），运行环境预置变量 `args`（dict，调用参数）。
- 用 `args.get('x')` 取参数；用 `result = ...` 或 `return_result(...)` 返回结果。
- 可用：`json`、以及 `len/str/int/float/list/dict/min/max/sum/sorted/enumerate/range` 等安全内建；无 `import`、无文件/网络/系统访问，适合纯计算与字符串/JSON 处理。
- 需要访问外部接口时用 `http` 类型工具。

## Plugin View（WebUI 管理台）

安装并在 AstrBot WebUI 中打开「自定义 LLM 工具工坊」页面即可管理。前端使用官方 Plugin View 规范：`views/custom-tools/index.html` + `type="module"` 脚本，通过宿主注入的 `window.AstrBotPluginView`（`ready/apiGet/apiPost`）与后端通信，endpoint 为插件内相对路径（如 `tools`、`tools/save`），由 SDK 拼接完整 API 地址与鉴权。主题颜色随宿主注入的 CSS 变量（`--astrbot-color-*`）自动适配深/浅色。

后端路由（挂在 `/{plugin_name}` 下）：

- `GET  providers` 可选模型列表（含宿主默认/配置默认/生效默认标记）
- `GET  providers/models?provider_id=` 某服务商支持的模型名列表
- `GET  tools` 列出工具
- `POST tools/save` 新增/更新（body 为工具定义）
- `POST tools/delete` 删除（`{name}`）
- `POST tools/toggle` 启停（`{name, enabled}`）
- `POST tools/test` 试运行（`{name, args}`）
- `POST tools/generate` AI 代写（`{prompt, save}`）
- `GET  logs` 最近调用日志
- `GET  stats` 概览统计

## 配置项（_conf_schema.json）

- `ai_provider_id`：AI 代写默认使用的文本模型 provider id（留空则跟随 AstrBot 宿主默认聊天模型）。页面顶部「AI 模型」区块可临时切换服务商，并可额外指定模型名（留空则用该服务商默认模型）。
- `enable_dynamic_dispatch`：是否启用动态分发（默认 true）
- `max_tools_per_prompt`：单次注入工具数上限（默认 20）
- `exec_timeout`：默认执行超时秒数（默认 15）
- `allow_python_tools`：是否允许 python 工具（默认 true）
- `allow_http_tools`：是否允许 http 工具（默认 true）
- `call_log_limit`：内存保留的调用日志条数（默认 200）

## 安全提示

`python` 工具在宿主进程内以受限命名空间执行，仅暴露安全内建；`http` 工具的目标 URL 由管理员填写。请只注册你信任的工具定义。

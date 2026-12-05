"""自定义 LLM 工具工坊插件。

把手动定义或 AI 代写的逻辑注册成 LLM 可调用的工具，并提供独立的 WebUI
管理页（AstrBot Plugin View）。

设计要点
--------
AstrBot 的 ``@filter.llm_tool`` 在插件加载期静态注册，运行期无法动态挂载新的
LLM 工具。因此采用「单入口动态分发」：

* ``custom_tools_list``：让大模型先列出当前可用的自定义工具；
* ``custom_tool_call``：大模型按名字调用任意已注册工具（参数为 JSON）。

工具定义持久化在插件数据目录的 ``tools.json``，可通过聊天命令或 Web 管理页
增删改查。AI 代写默认使用配置文件里指定的文本模型，页面中可临时切换模型。
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import PermissionType
from astrbot.api.star import Context, Star, StarTools

from .src.ai_writer import generate_tool_definition
from .src.executor import ToolExecError, execute_tool
from .src.providers import (
    SOURCE_HINT,
    get_host_default_provider_id,
    get_provider_models,
    list_providers,
)
from .src.store import ToolStore, is_valid_tool_name

try:  # pragma: no cover - 兼容不同版本的响应封装
    from astrbot.api.web import error_response, json_response, request
except (ImportError, AttributeError):  # pragma: no cover
    # 回退实现：签名与官方保持一致（status_code 为 keyword-only），
    # 且不塞 bridge 不认的私有键，避免错误响应信息丢失。
    def json_response(data: Any, *, status_code: int = 200) -> dict[str, Any]:
        """回退版 JSON 响应构造。"""
        return {"data": data}

    def error_response(msg: str, *, status_code: int = 400) -> dict[str, Any]:
        """回退版错误响应构造。"""
        return {"status": "error", "message": msg}

    request = None  # type: ignore[assignment]

PLUGIN_ID = "astrbot_plugin_custom_llm_tools"


class CustomLlmToolsPlugin(Star):
    """自定义 LLM 工具工坊主类。"""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        """初始化插件：存储、调用日志、Web API 路由。"""
        super().__init__(context)
        self.context = context
        self.config = config
        self.data_dir = str(StarTools.get_data_dir(PLUGIN_ID))
        self.store = ToolStore(self.data_dir)
        log_limit = int(self.config.get("call_log_limit", 200) or 200)
        self.call_logs: deque[dict[str, Any]] = deque(maxlen=log_limit)
        self.web_api_ok = False

        try:
            self._register_web_apis()
        except Exception as exc:  # noqa: BLE001
            # 不静默：已在上层打出失败清单。此处不抛出，保证聊天命令与 LLM 工具仍可用，
            # 但明确标记 Web 管理页不可用。
            self.web_api_ok = False
            logger.error(
                f"[custom_llm_tools] Web 管理页不可用（路由注册失败），"
                f"命令与 LLM 工具仍可正常使用。原因：{exc}"
            )

        logger.info(
            f"[custom_llm_tools] 已加载，共 {len(self.store.list())} 个自定义工具"
        )

    # ================================================================
    # 内部工具
    # ================================================================
    def _log_call(
        self, name: str, args: dict[str, Any], ok: bool, detail: str, source: str
    ) -> None:
        """记录一次工具调用到内存 ring buffer。"""
        self.call_logs.appendleft(
            {
                "ts": time.time(),
                "name": name,
                "args": args,
                "ok": ok,
                "detail": str(detail)[:500],
                "source": source,
            }
        )

    async def _do_execute(
        self, name: str, args: dict[str, Any], source: str
    ) -> tuple[bool, Any]:
        """执行指定工具并记录日志。

        Args:
            name: 工具名。
            args: 调用参数。
            source: 调用来源（command / llm_tool / web_ui）。

        Returns:
            (是否成功, 结果或错误文本)。
        """
        tool = self.store.get(name)
        if tool is None:
            self._log_call(name, args, False, "工具不存在", source)
            return False, f"错误：不存在名为 {name} 的工具"
        timeout = float(tool.get("timeout", self.config.get("exec_timeout", 15)) or 15)
        allow_http = bool(self.config.get("allow_http_tools", True))
        allow_python = bool(self.config.get("allow_python_tools", True))
        try:
            result = await execute_tool(
                tool, args or {}, timeout, allow_python, allow_http
            )
            self._log_call(name, args, True, result, source)
            return True, result
        except ToolExecError as exc:
            self._log_call(name, args, False, str(exc), source)
            return False, str(exc)

    def _config_provider_id(self) -> str:
        """读取配置中的默认 AI 模型 provider id。"""
        return str(self.config.get("ai_provider_id", "") or "").strip()

    # ================================================================
    # Web API 注册（AstrBot Plugin View 后端）
    # ================================================================
    def _register_web_apis(self) -> None:
        """注册所有 Plugin View 后端路由，并汇总失败项，避免管理页静默空白。

        Raises:
            RuntimeError: 存在路由注册失败时抛出，向上明确暴露问题（含失败清单）。
        """
        base = f"/{PLUGIN_ID}"
        routes = [
            (f"{base}/tools", self.api_list_tools, ["GET"], "列出全部自定义工具"),
            (f"{base}/tools/save", self.api_save_tool, ["POST"], "新增或更新工具"),
            (f"{base}/tools/delete", self.api_delete_tool, ["POST"], "删除工具"),
            (f"{base}/tools/toggle", self.api_toggle_tool, ["POST"], "启用/停用工具"),
            (f"{base}/tools/test", self.api_test_tool, ["POST"], "试运行工具"),
            (f"{base}/tools/generate", self.api_generate_tool, ["POST"], "AI 代写工具"),
            (f"{base}/providers", self.api_list_providers, ["GET"], "可选模型列表"),
            (f"{base}/providers/models", self.api_provider_models, ["GET"], "某 Provider 的模型名列表"),
            (f"{base}/logs", self.api_list_logs, ["GET"], "调用日志"),
            (f"{base}/stats", self.api_stats, ["GET"], "概览统计"),
        ]
        failures: list[str] = []
        for path, handler, methods, desc in routes:
            try:
                self.context.register_web_api(path, handler, methods, desc)
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{path} ({type(exc).__name__}: {exc})")
                logger.error(f"[custom_llm_tools] 注册路由 {path} 失败：{exc}")

        self.web_api_ok = not failures
        if failures:
            msg = (
                f"[custom_llm_tools] {len(failures)}/{len(routes)} 条 Web API 路由注册失败，"
                f"管理页将不可用：\n  - " + "\n  - ".join(failures)
            )
            logger.error(msg)
            raise RuntimeError(msg)

    # ---- 工具 CRUD ----
    async def api_list_tools(self) -> Any:
        """列出全部工具。"""
        return json_response({"tools": self.store.list()})

    async def api_save_tool(self) -> Any:
        """保存（新增/更新）工具。"""
        body = await self._read_json_body()
        try:
            tool = self.store.upsert(body)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"tool": tool})

    async def api_delete_tool(self) -> Any:
        """删除工具。"""
        body = await self._read_json_body()
        name = str(body.get("name") or "").strip()
        if not name:
            return error_response("缺少 name", status_code=400)
        if not self.store.delete(name):
            return error_response(f"工具不存在：{name}", status_code=404)
        return json_response({"deleted": name})

    async def api_toggle_tool(self) -> Any:
        """启用/停用工具。"""
        body = await self._read_json_body()
        name = str(body.get("name") or "").strip()
        enabled = bool(body.get("enabled", True))
        try:
            tool = self.store.set_enabled(name, enabled)
        except ValueError as exc:
            return error_response(str(exc), status_code=404)
        return json_response({"tool": tool})

    async def api_test_tool(self) -> Any:
        """试运行工具。"""
        body = await self._read_json_body()
        name = str(body.get("name") or "").strip()
        args = body.get("args") or {}
        if not isinstance(args, dict):
            return error_response("args 必须是对象", status_code=400)
        ok, result = await self._do_execute(name, args, source="web_ui")
        if not ok:
            return error_response(str(result), status_code=502)
        return json_response({"result": result})

    async def api_generate_tool(self) -> Any:
        """AI 代写：按需求生成工具定义（默认用配置模型，可传 provider_id 覆盖）。"""
        body = await self._read_json_body()
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return error_response("缺少 prompt", status_code=400)
        requested_id = str(body.get("provider_id") or "").strip()
        model = str(body.get("model") or "").strip()
        try:
            definition, used = await generate_tool_definition(
                self.context,
                prompt,
                provider_id=requested_id,
                config_default_id=self._config_provider_id(),
                model=model,
            )
        except (RuntimeError, ValueError) as exc:
            return error_response(str(exc), status_code=502)
        saved: dict[str, Any] | None = None
        if body.get("save", False):
            try:
                saved = self.store.upsert(definition)
            except ValueError as exc:
                return error_response(f"生成成功但保存失败：{exc}", status_code=400)
        return json_response(
            {"definition": definition, "saved": saved, "provider": used}
        )

    async def api_list_providers(self) -> Any:
        """列出可选文本模型，并标注宿主默认 / 配置默认 / 实际生效默认。"""
        host_default_id = await get_host_default_provider_id(self.context)
        providers = [
            p.to_dict() for p in list_providers(self.context, host_default_id)
        ]
        config_id = self._config_provider_id()
        # 配置指定的模型若已不存在，则视为未配置
        config_valid = any(p["id"] == config_id for p in providers)
        return json_response(
            {
                "providers": providers,
                "config_default_id": config_id if config_valid else "",
                "config_raw_id": config_id,
                "config_valid": config_valid,
                "host_default_id": host_default_id,
                "effective_default_id": (config_id if config_valid else host_default_id),
                "source_hint": SOURCE_HINT,
            }
        )

    async def api_provider_models(self) -> Any:
        """获取指定 Provider 支持的模型名（会向服务商发起请求）。"""
        provider_id = self._query_get("provider_id")
        if not provider_id:
            return error_response("缺少 provider_id", status_code=400)
        models = await get_provider_models(self.context, provider_id)
        return json_response({"models": models})

    async def api_list_logs(self) -> Any:
        """返回最近的调用日志。"""
        limit = int(self._query_get("limit", "50") or 50)
        return json_response({"logs": list(self.call_logs)[: max(1, limit)]})

    async def api_stats(self) -> Any:
        """概览统计。"""
        tools = self.store.list()
        enabled = sum(1 for t in tools if t.get("enabled", True))
        return json_response(
            {
                "total_tools": len(tools),
                "enabled_tools": enabled,
                "recent_calls": len(self.call_logs),
                "kinds": sorted({t.get("kind", "?") for t in tools}),
            }
        )

    # ---- 请求辅助 ----
    async def _read_json_body(self) -> dict[str, Any]:
        """读取请求 JSON 体。"""
        if request is None:
            return {}
        try:
            body = await request.json(default={})
            return body if isinstance(body, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _query_get(self, key: str, default: str = "") -> str:
        """读取 query 参数。"""
        if request is None:
            return default
        try:
            val = request.query.get(key, default)
            return str(val) if val is not None else default
        except Exception:  # noqa: BLE001
            return default

    # ================================================================
    # 聊天命令
    # ================================================================
    @filter.command("tool_list", alias={"工具列表"})
    async def cmd_tool_list(self, event: AstrMessageEvent):
        """列出当前所有自定义工具。"""
        tools = self.store.list()
        if not tools:
            yield event.plain_result("当前还没有任何自定义工具。用 /tool_add 或 /tool_ai 添加。")
            return
        lines = ["🧰 自定义 LLM 工具清单："]
        for t in tools:
            flag = "✅" if t.get("enabled", True) else "⛔"
            lines.append(
                f"{flag} {t['name']}  [{t.get('kind')}]  {t.get('description', '')[:40]}"
            )
        yield event.plain_result("\n".join(lines))

    @filter.command("tool_add")
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_tool_add(self, event: AstrMessageEvent):
        """手动注册一个 Python 工具：/tool_add <name> | <描述> | <python函数体>"""
        parts = (event.message_str or "").split(" ", 1)
        payload = parts[1] if len(parts) > 1 else ""
        # 只按前两个分隔符切分，剩余整段作为函数体保留，
        # 这样代码里的位或 "|" 不会被误拆。
        segs = payload.split("|", 2)
        if len(segs) < 3:
            yield event.plain_result(
                "用法：/tool_add <工具名> | <描述> | <python函数体>\n"
                "示例：/tool_add add_num | 两个数相加 | a=args.get('a',0)\\nb=args.get('b',0)\\nresult=a+b"
            )
            return
        name, desc, code = segs[0].strip(), segs[1].strip(), segs[2].strip()
        if not is_valid_tool_name(name):
            yield event.plain_result("工具名非法：字母或下划线开头，仅字母/数字/下划线，≤48。")
            return
        try:
            tool = self.store.upsert(
                {
                    "name": name,
                    "description": desc,
                    "kind": "python",
                    "code": code,
                    "params_schema": {"type": "object", "properties": {}},
                }
            )
        except ValueError as exc:
            yield event.plain_result(f"保存失败：{exc}")
            return
        yield event.plain_result(f"✅ 已注册工具 {tool['name']}（可在管理页精修参数 schema）。")

    @filter.command("tool_del", alias={"工具删除"})
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_tool_del(self, event: AstrMessageEvent):
        """删除工具：/tool_del <name>"""
        parts = (event.message_str or "").split(" ", 1)
        name = parts[1].strip() if len(parts) > 1 else ""
        if not name:
            yield event.plain_result("用法：/tool_del <工具名>")
            return
        ok = self.store.delete(name)
        yield event.plain_result(f"{'✅ 已删除' if ok else '❌ 未找到'} 工具 {name}")

    @filter.command("tool_call")
    async def cmd_tool_call(self, event: AstrMessageEvent):
        """手动调用工具：/tool_call <name> <json参数>"""
        parts = (event.message_str or "").split(" ", 2)
        if len(parts) < 2:
            yield event.plain_result('用法：/tool_call <工具名> [JSON参数，如 {"a":1,"b":2}]')
            return
        name = parts[1].strip()
        arg_str = parts[2].strip() if len(parts) > 2 else "{}"
        import json as _json

        try:
            args = _json.loads(arg_str) if arg_str else {}
        except ValueError:
            yield event.plain_result("参数不是合法 JSON。")
            return
        ok, result = await self._do_execute(name, args, source="command")
        if ok:
            yield event.plain_result(f"🔧 {name} 结果：\n{result}")
        else:
            yield event.plain_result(f"❌ 调用失败：{result}")

    @filter.command("tool_ai", alias={"AI写工具"})
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_tool_ai(self, event: AstrMessageEvent):
        """让 AI 代写一个工具：/tool_ai <需求描述>"""
        parts = (event.message_str or "").split(" ", 1)
        prompt = parts[1].strip() if len(parts) > 1 else ""
        if not prompt:
            yield event.plain_result(
                "用法：/tool_ai <需求描述>\n示例：/tool_ai 做一个把摄氏度转华氏度的工具"
            )
            return
        try:
            definition, used = await generate_tool_definition(
                self.context, prompt, config_default_id=self._config_provider_id()
            )
            tool = self.store.upsert(definition)
        except (RuntimeError, ValueError) as exc:
            yield event.plain_result(f"AI 代写失败：{exc}")
            return
        yield event.plain_result(
            f"🤖 AI 已生成并注册工具 {tool['name']}（模型来源：{used.get('source')} {used.get('provider_id')}）\n"
            f"描述：{tool['description']}"
        )

    # ================================================================
    # LLM 工具（动态分发单入口）
    # ================================================================
    @filter.llm_tool("custom_tools_list")
    async def llm_list_tools(self, event: AstrMessageEvent) -> str:
        """列出当前所有已注册的自定义工具及其用途与参数，供你在需要时调用 custom_tool_call。

        当用户需求可能由某个自定义工具完成、但你不确定有哪些工具时，先调用本工具获取清单。
        """
        if not bool(self.config.get("enable_dynamic_dispatch", True)):
            return "动态工具分发已关闭（enable_dynamic_dispatch=false），当前没有可用的自定义工具。"
        tools = self.store.enabled_tools()
        if not tools:
            return "当前没有任何已启用的自定义工具。"
        max_tools = int(self.config.get("max_tools_per_prompt", 20) or 20)
        shown = tools[: max(1, max_tools)]
        lines = ["可用自定义工具："]
        for t in shown:
            params = t.get("params_schema", {}).get("properties", {})
            plist = ", ".join(params.keys()) if params else "无"
            lines.append(f"- {t['name']}: {t.get('description', '')}（参数：{plist}）")
        if len(tools) > len(shown):
            lines.append(f"……另有 {len(tools) - len(shown)} 个工具未列出（受 max_tools_per_prompt 限制）。")
        return "\n".join(lines)

    @filter.llm_tool("custom_tool_call")
    async def llm_call_tool(
        self,
        event: AstrMessageEvent,
        tool_name: str,
        arguments: str = "{}",
    ) -> str:
        """调用一个已注册的自定义工具来完成任务。

        当用户的需求匹配某个自定义工具时（可先用 custom_tools_list 查看有哪些工具），
        用本工具按名字执行它并拿到结果。

        Args:
            tool_name (string): 要调用的自定义工具名，必须来自 custom_tools_list 返回的清单。
            arguments (string): 传给工具的参数字典，必须是合法 JSON 字符串，例如 '{"a":1,"b":2}'。无参数填 '{}'。
        """
        import json as _json

        if not bool(self.config.get("enable_dynamic_dispatch", True)):
            return "动态工具分发已关闭（enable_dynamic_dispatch=false），无法调用自定义工具。"
        name = str(tool_name or "").strip()
        if not name:
            return "错误：必须提供 tool_name。"
        try:
            args = _json.loads(arguments) if arguments else {}
            if not isinstance(args, dict):
                raise ValueError
        except (ValueError, TypeError):
            return "错误：arguments 必须是合法 JSON 对象字符串。"
        ok, result = await self._do_execute(name, args, source="llm_tool")
        if ok:
            return f"工具 {name} 执行结果：\n{result}"
        return f"工具 {name} 执行失败：{result}"

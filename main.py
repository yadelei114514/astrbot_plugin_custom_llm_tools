"""自定义 LLM 工具工坊插件。

把手动定义或 AI 代写的逻辑注册成 LLM 可调用的工具，并提供 WebUI 管理页。

设计要点
--------
AstrBot 的 ``@filter.llm_tool`` 是插件加载期静态注册，运行期无法动态挂载新的
LLM 工具。因此本插件采用「单入口动态分发」：
  * 注册一个固定的 LLM 工具 ``custom_tool_call``，大模型通过它按名字调用
    任意已注册的自定义工具；
  * 注册一个 ``custom_tools_list``，让大模型在需要时先列出当前可用工具。
工具定义持久化在 ``tools.json``，可经聊天命令或 Plugin Page 增删改查。
"""

from __future__ import annotations

from collections import deque
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import PermissionType
from astrbot.api.star import Context, Star, StarTools

from .src.ai_writer import generate_tool_definition
from .src.executor import ToolExecError, execute_tool
from .src.store import ToolStore, is_valid_tool_name

try:  # pragma: no cover - 兼容不同版本的响应封装
    from astrbot.api.web import error_response, json_response
except (ImportError, AttributeError):  # pragma: no cover
    def json_response(data: Any, status_code: int = 200) -> dict[str, Any]:
        """回退版 JSON 响应构造。"""
        return {"status": "ok", "data": data, "_status_code": status_code}

    def error_response(msg: str, status_code: int = 400) -> dict[str, Any]:
        """回退版错误响应构造。"""
        return {"status": "error", "message": msg, "_status_code": status_code}

PLUGIN_ID = "astrbot_plugin_custom_llm_tools"


class CustomLlmToolsPlugin(Star):
    """自定义 LLM 工具工坊主类。"""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        """初始化插件、存储、日志缓冲与 Web API 路由。"""
        super().__init__(context)
        self.context = context
        self.config = config
        self.data_dir = str(StarTools.get_data_dir(PLUGIN_ID))
        self.store = ToolStore(self.data_dir)
        self.call_logs: deque[dict[str, Any]] = deque(
            maxlen=int(self.config.get("call_log_limit", 200) or 200)
        )

        # 注册 Web API（Plugin Page 后台）
        try:
            self._register_web_apis()
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[custom_llm_tools] 注册 Web API 失败：{exc}")

        logger.info(
            f"[custom_llm_tools] 已加载，共 {len(self.store.list())} 个自定义工具"
        )

    # ================================================================
    # 内部工具方法
    # ================================================================
    def _log_call(
        self, name: str, args: dict[str, Any], ok: bool, detail: str, source: str
    ) -> None:
        """记录一次工具调用到内存 ring buffer。"""
        import time

        self.call_logs.appendleft(
            {
                "ts": time.time(),
                "name": name,
                "args": args,
                "ok": ok,
                "detail": detail[:500],
                "source": source,
            }
        )

    async def _do_execute(
        self, name: str, args: dict[str, Any], source: str
    ) -> tuple[bool, Any]:
        """执行指定工具并记录日志，返回 (成功与否, 结果或错误)。"""
        tool = self.store.get(name)
        if tool is None:
            self._log_call(name, args, False, "工具不存在", source)
            return False, f"错误：不存在名为 {name} 的工具"
        timeout = float(tool.get("timeout", self.config.get("exec_timeout", 15)) or 15)
        allow_http = bool(self.config.get("allow_http_tools", True))
        try:
            result = await execute_tool(tool, args or {}, timeout, allow_http)
            self._log_call(name, args, True, str(result), source)
            return True, result
        except ToolExecError as exc:
            self._log_call(name, args, False, str(exc), source)
            return False, str(exc)

    # ================================================================
    # Web API 注册
    # ================================================================
    def _register_web_apis(self) -> None:
        """注册所有 Plugin Page 后端路由。"""
        base = f"/{PLUGIN_ID}"
        routes = [
            (f"{base}/tools", self.api_list_tools, ["GET"], "列出全部自定义工具"),
            (f"{base}/tools/save", self.api_save_tool, ["POST"], "新增或更新工具"),
            (f"{base}/tools/delete", self.api_delete_tool, ["POST", "DELETE"], "删除工具"),
            (f"{base}/tools/toggle", self.api_toggle_tool, ["POST"], "启用/停用工具"),
            (f"{base}/tools/test", self.api_test_tool, ["POST"], "试运行工具"),
            (f"{base}/tools/generate", self.api_generate_tool, ["POST"], "AI 代写工具"),
            (f"{base}/logs", self.api_list_logs, ["GET"], "调用日志"),
            (f"{base}/stats", self.api_stats, ["GET"], "概览统计"),
        ]
        for path, handler, methods, desc in routes:
            try:
                self.context.register_web_api(path, handler, methods, desc)
            except Exception as exc:  # noqa: BLE001
                logger.error(f"[custom_llm_tools] 注册路由 {path} 失败：{exc}")

    # ---- 工具 CRUD 的 Web 处理 ----
    async def api_list_tools(self) -> Any:
        """列出全部工具。"""
        return json_response({"status": "ok", "data": self.store.list()})

    async def api_save_tool(self) -> Any:
        """保存（新增/更新）工具。请求体为工具定义 JSON。"""
        body = await self._read_json_body()
        try:
            tool = self.store.upsert(body)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"status": "ok", "data": tool})

    async def api_delete_tool(self) -> Any:
        """删除工具，请求体或 query 提供 name。"""
        body = await self._read_json_body()
        name = str(body.get("name") or self._query_get("name") or "").strip()
        if not name:
            return error_response("缺少 name", status_code=400)
        ok = self.store.delete(name)
        if not ok:
            return error_response(f"工具不存在：{name}", status_code=404)
        return json_response({"status": "ok", "data": {"deleted": name}})

    async def api_toggle_tool(self) -> Any:
        """启停工具。"""
        body = await self._read_json_body()
        name = str(body.get("name") or "").strip()
        enabled = bool(body.get("enabled", True))
        try:
            tool = self.store.set_enabled(name, enabled)
        except ValueError as exc:
            return error_response(str(exc), status_code=404)
        return json_response({"status": "ok", "data": tool})

    async def api_test_tool(self) -> Any:
        """试运行工具。请求体 {name, args}。"""
        body = await self._read_json_body()
        name = str(body.get("name") or "").strip()
        args = body.get("args") or {}
        if not isinstance(args, dict):
            return error_response("args 必须是对象", status_code=400)
        ok, result = await self._do_execute(name, args, source="web_ui")
        if not ok:
            return error_response(str(result), status_code=502)
        return json_response({"status": "ok", "data": {"result": result}})

    async def api_generate_tool(self) -> Any:
        """AI 代写：根据需求生成工具定义并可选择性保存。请求体 {prompt, save}。"""
        body = await self._read_json_body()
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return error_response("缺少 prompt", status_code=400)
        try:
            definition = await generate_tool_definition(self.context, prompt)
        except (RuntimeError, ValueError) as exc:
            return error_response(str(exc), status_code=502)
        saved: dict[str, Any] | None = None
        if body.get("save", False):
            try:
                saved = self.store.upsert(definition)
            except ValueError as exc:
                return error_response(f"生成成功但保存失败：{exc}", status_code=400)
        return json_response(
            {"status": "ok", "data": {"definition": definition, "saved": saved}}
        )

    async def api_list_logs(self) -> Any:
        """返回最近的调用日志。"""
        limit = int(self._query_get("limit") or 50)
        return json_response(
            {"status": "ok", "data": list(self.call_logs)[: max(1, limit)]}
        )

    async def api_stats(self) -> Any:
        """概览统计：工具数量、启用数、调用总数。"""
        tools = self.store.list()
        enabled = sum(1 for t in tools if t.get("enabled", True))
        return json_response(
            {
                "status": "ok",
                "data": {
                    "total_tools": len(tools),
                    "enabled_tools": enabled,
                    "recent_calls": len(self.call_logs),
                    "kinds": sorted({t.get("kind", "?") for t in tools}),
                },
            }
        )

    # ---- 请求辅助 ----
    async def _read_json_body(self) -> dict[str, Any]:
        """读取请求 JSON 体，失败返回空字典。"""
        try:
            from astrbot.api.web import request
        except (ImportError, AttributeError):
            return {}
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _query_get(self, key: str) -> str:
        """从请求 query 读取字符串参数。"""
        try:
            from astrbot.api.web import request
        except (ImportError, AttributeError):
            return ""
        try:
            q = request.query  # type: ignore[attr-defined]
            return str(q.get(key, "") or "")
        except Exception:  # noqa: BLE001
            return ""

    # ================================================================
    # 聊天命令（手动注册 / 管理）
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
        """手动注册一个 Python 工具。

        用法：/tool_add <name> | <描述> | <python函数体>
        函数体中通过 args.get('x') 取参数，用 result=... 返回。
        """
        raw = event.message_str or ""
        # 去掉命令前缀，取参数部分
        parts = raw.split(" ", 1)
        payload = parts[1] if len(parts) > 1 else ""
        segs = [s.strip() for s in payload.split("|")]
        if len(segs) < 3:
            yield event.plain_result(
                "用法：/tool_add <工具名> | <描述> | <python函数体>\n"
                "示例：/tool_add add_num | 两个数相加 | a=args.get('a',0)\\nb=args.get('b',0)\\nresult=a+b"
            )
            return
        name, desc, code = segs[0], segs[1], "|".join(segs[2:])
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
        yield event.plain_result(f"✅ 已注册工具 {tool['name']}（可在 Plugin Page 精修参数 schema）。")

    @filter.command("tool_del", alias={"工具删除"})
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_tool_del(self, event: AstrMessageEvent):
        """删除工具。用法：/tool_del <name>"""
        parts = (event.message_str or "").split(" ", 1)
        name = parts[1].strip() if len(parts) > 1 else ""
        if not name:
            yield event.plain_result("用法：/tool_del <工具名>")
            return
        ok = self.store.delete(name)
        yield event.plain_result(f"{'✅ 已删除' if ok else '❌ 未找到'} 工具 {name}")

    @filter.command("tool_call")
    async def cmd_tool_call(self, event: AstrMessageEvent):
        """手动调用工具。用法：/tool_call <name> <json参数>"""
        parts = (event.message_str or "").split(" ", 2)
        if len(parts) < 2:
            yield event.plain_result("用法：/tool_call <工具名> [JSON参数，如 {\"a\":1,\"b\":2}]")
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
        """让 AI 代写一个工具。用法：/tool_ai <需求描述>"""
        parts = (event.message_str or "").split(" ", 1)
        prompt = parts[1].strip() if len(parts) > 1 else ""
        if not prompt:
            yield event.plain_result(
                "用法：/tool_ai <需求描述>\n示例：/tool_ai 做一个把摄氏度转华氏度的工具"
            )
            return
        try:
            definition = await generate_tool_definition(self.context, prompt)
            tool = self.store.upsert(definition)
        except (RuntimeError, ValueError) as exc:
            yield event.plain_result(f"AI 代写失败：{exc}")
            return
        yield event.plain_result(
            f"🤖 AI 已生成并注册工具 {tool['name']}\n描述：{tool['description']}\n"
            f"可在 Plugin Page 查看代码并试运行。"
        )

    # ================================================================
    # LLM 工具（动态分发的单入口）
    # ================================================================
    @filter.llm_tool("custom_tools_list")
    async def llm_list_tools(self, event: AstrMessageEvent) -> str:
        """列出当前环境中所有已注册的自定义工具及其用途与参数，供你在需要时调用 custom_tool_call。

        当用户提出的需求可能由某个自定义工具完成、但你不确定有哪些工具时，先调用本工具获取清单。
        """
        tools = self.store.enabled_tools()
        if not tools:
            return "当前没有任何已启用的自定义工具。"
        lines = ["可用自定义工具："]
        for t in tools:
            params = t.get("params_schema", {}).get("properties", {})
            plist = ", ".join(params.keys()) if params else "无"
            lines.append(
                f"- {t['name']}: {t.get('description', '')}（参数：{plist}）"
            )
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

        name = str(tool_name or "").strip()
        if not name:
            return "错误：必须提供 tool_name。"
        try:
            args = _json.loads(arguments) if arguments else {}
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return "错误：arguments 必须是合法 JSON 对象字符串。"
        ok, result = await self._do_execute(name, args, source="llm_tool")
        if ok:
            return f"工具 {name} 执行结果：\n{result}"
        return f"工具 {name} 执行失败：{result}"

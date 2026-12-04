"""自定义 LLM 工具工坊 —— 工具执行器。

将一份工具定义 + 调用参数执行成结果。支持三类实现：

- ``python``：在受限命名空间内执行工具 ``code``（一段函数体），
  参数以 ``args`` 字典注入，结果写入 ``result`` 变量或 ``return_result(...)``。
- ``http``：向目标 URL 发起 GET/POST 请求。
- ``ai_generated``：与 ``python`` 同构（由 AI 生成的代码），仅来源标记不同。
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from typing import Any


class ToolExecError(Exception):
    """工具执行失败。"""


def _run_python(code: str, args: dict[str, Any], timeout: float) -> Any:
    """在受限命名空间中执行 Python 工具代码。

    Args:
        code: 工具函数体源码。
        args: 调用参数，注入为 ``args``。
        timeout: 预留超时（实际由外层 asyncio 控制）。

    Returns:
        代码执行结果（取自 ``result`` 变量）。

    Raises:
        ToolExecError: 代码为空或执行异常。
    """
    if not code.strip():
        raise ToolExecError("python 工具代码为空")

    captured: dict[str, Any] = {}

    def return_result(value: Any) -> None:
        """工具代码可调用此函数显式返回结果。"""
        captured["result"] = value

    safe_builtins = {
        "len": len, "str": str, "int": int, "float": float, "bool": bool,
        "list": list, "dict": dict, "tuple": tuple, "set": set, "range": range,
        "min": min, "max": max, "sum": sum, "abs": abs, "round": round,
        "sorted": sorted, "enumerate": enumerate, "zip": zip, "any": any,
        "all": all, "print": print, "isinstance": isinstance,
        "reversed": reversed, "map": map, "filter": filter, "repr": repr,
        "return_result": return_result,
    }
    namespace: dict[str, Any] = {
        "__builtins__": safe_builtins,
        "args": args or {},
        "json": json,
        "result": None,
    }
    try:
        exec(compile(code, "<custom_llm_tool>", "exec"), namespace, namespace)
    except Exception as exc:  # noqa: BLE001 - 工具代码任意异常都要转成可读错误
        raise ToolExecError(f"python 工具执行异常：{type(exc).__name__}: {exc}") from exc

    if "result" in captured:
        return captured["result"]
    return namespace.get("result")


def _run_http(
    tool: dict[str, Any], args: dict[str, Any], timeout: float
) -> Any:
    """执行 HTTP 请求类工具。

    Args:
        tool: 工具定义（含 url/method/headers）。
        args: 调用参数，GET 作为 query，POST 作为 JSON body。
        timeout: 请求超时秒数。

    Returns:
        响应文本（尽量解析为 JSON）。
    """
    url = str(tool.get("url", "")).strip()
    if not url:
        raise ToolExecError("http 工具的 url 为空")
    method = str(tool.get("method", "GET")).upper()
    headers = {"User-Agent": "AstrBot-CustomLLMTools/1.0"}
    headers.update({str(k): str(v) for k, v in (tool.get("headers") or {}).items()})

    data: bytes | None = None
    if method == "GET":
        if args:
            sep = "&" if ("?" in url) else "?"
            url = url + sep + urllib.parse.urlencode(
                {k: v for k, v in args.items()}
            )
    else:
        body = json.dumps(args or {}, ensure_ascii=False).encode("utf-8")
        data = body
        headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 目标由管理员配置
            text = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        raise ToolExecError(f"http 工具请求失败：{type(exc).__name__}: {exc}") from exc

    try:
        return json.loads(text)
    except ValueError:
        return text


async def execute_tool(
    tool: dict[str, Any],
    args: dict[str, Any],
    timeout: float,
    allow_http: bool = True,
) -> Any:
    """异步执行一个工具定义。

    Args:
        tool: 工具定义。
        args: 调用参数。
        timeout: 超时秒数。
        allow_http: 是否允许 HTTP 类工具。

    Returns:
        工具执行结果。

    Raises:
        ToolExecError: 未知种类、未启用、超时或执行失败。
    """
    if not tool.get("enabled", True):
        raise ToolExecError(f"工具 {tool.get('name')} 已停用")

    kind = tool.get("kind")
    if kind in ("python", "ai_generated"):
        fn = _run_python
        coro = asyncio.to_thread(fn, tool.get("code", ""), args, timeout)
    elif kind == "http":
        if not allow_http:
            raise ToolExecError("HTTP 类工具已被配置禁用")
        coro = asyncio.to_thread(_run_http, tool, args, timeout)
    else:
        raise ToolExecError(f"未知工具种类：{kind}")

    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise ToolExecError(f"工具执行超时（>{timeout}s）") from exc

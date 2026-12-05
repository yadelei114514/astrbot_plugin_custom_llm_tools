"""自定义 LLM 工具工坊 —— AI 代写模块。

根据自然语言需求，调用解析出的文本模型生成一份完整的工具定义
（name / description / params_schema / code）。模型来源由 ``providers``
模块按「前端选择 → 插件配置默认 → 宿主默认」解析。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .providers import resolve_provider

_GEN_SYSTEM_PROMPT = """你是一个 AstrBot 自定义工具代码生成器。根据用户需求，生成一个可被 LLM 调用的工具定义。
只输出一个 JSON 对象，不要输出多余文字、不要用 markdown 代码块包裹。结构：
{
  "name": "工具名，小写字母/数字/下划线，字母或下划线开头，<=48字符",
  "description": "给大模型看的功能说明与何时调用，中文，尽量清晰",
  "params_schema": {"type": "object", "properties": {参数名: {"type": "string|number|boolean|array|object", "description": "说明"}}, "required": ["必填参数名"]},
  "code": "Python 函数体源码字符串"
}
code 约定（重要）：
- 是一段 Python 语句（不是函数定义），运行环境已注入 dict 变量 `args`。
- 用 args.get('参数名') 读取参数。
- 用 `result = ...` 赋值结果，或调用 `return_result(值)`。
- 可用：json，以及 len/str/int/float/list/dict/min/max/sum/sorted/enumerate/range 等安全内建。
- 禁止 import、文件/网络/系统操作，做纯计算或字符串/JSON 处理。
示例（两数相加）：name="add", 参数 a、b 为 number, code="a=args.get('a',0)\\nb=args.get('b',0)\\nresult=a+b"
"""


def _extract_json(text: str) -> dict[str, Any]:
    """从模型输出中稳健提取第一个 JSON 对象。

    Args:
        text: 模型原始输出。

    Returns:
        解析出的字典。

    Raises:
        ValueError: 无法解析出 JSON 对象。
    """
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(text[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("模型未返回合法 JSON 工具定义")


def _response_text(resp: Any) -> str:
    """从 LLMResponse 对象或字符串中取出纯文本。"""
    if isinstance(resp, str):
        return resp
    for attr in ("completion_text", "result", "text", "content"):
        val = getattr(resp, attr, None)
        if isinstance(val, str) and val:
            return val
    return str(resp)


async def _call_provider(provider: Any, prompt: str, model: str = "") -> str:
    """调用 Provider 生成文本。

    Args:
        provider: 已解析的 Provider 实例。
        prompt: 用户需求。
        model: 指定模型名（空则用 Provider 自身默认模型）。

    Returns:
        模型输出文本。

    Raises:
        RuntimeError: Provider 不支持或调用失败。
    """
    text_chat = getattr(provider, "text_chat", None)
    if not callable(text_chat):
        raise RuntimeError("所选 Provider 不支持 text_chat 接口")

    kwargs: dict[str, Any] = {"prompt": prompt, "system_prompt": _GEN_SYSTEM_PROMPT}
    if model:
        kwargs["model"] = model
    try:
        resp = await text_chat(**kwargs)
    except TypeError:
        # 某些 Provider 不接受 system_prompt / model 关键字，退化为拼进 prompt
        merged = f"{_GEN_SYSTEM_PROMPT}\n\n用户需求：{prompt}"
        try:
            resp = await text_chat(prompt=merged, **({"model": model} if model else {}))
        except TypeError:
            resp = await text_chat(prompt=merged)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"调用模型失败：{type(exc).__name__}: {exc}") from exc
    return _response_text(resp)


async def generate_tool_definition(
    context: Any,
    user_prompt: str,
    provider_id: str = "",
    config_default_id: str = "",
    model: str = "",
) -> tuple[dict[str, Any], dict[str, str]]:
    """根据自然语言需求生成工具定义。

    Args:
        context: AstrBot Context。
        user_prompt: 用户对工具的期望描述。
        provider_id: 前端显式选择的 provider id（可空）。
        config_default_id: 插件配置的默认 provider id（可空）。
        model: 指定模型名（可空，空则用 Provider 默认模型）。

    Returns:
        (规范化工具定义, 使用信息 {"provider_id","source"})。

    Raises:
        RuntimeError: 无可用 Provider 或调用失败。
        ValueError: 模型输出无法解析为合法工具定义。
    """
    resolution = await resolve_provider(
        context, requested_id=provider_id, config_default_id=config_default_id
    )
    if not resolution.ok:
        raise RuntimeError("没有可用的文本模型，请先在 AstrBot 配置服务商或指定模型")

    raw = await _call_provider(resolution.provider, user_prompt, model)
    data = _extract_json(raw)

    name = str(data.get("name", "")).strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", name or ""):
        name = "ai_tool_" + str(abs(hash(user_prompt)) % 100000)
    schema = data.get("params_schema")
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})

    definition = {
        "name": name,
        "description": str(data.get("description", "")).strip() or "AI 生成的工具",
        "kind": "ai_generated",
        "params_schema": schema,
        "code": str(data.get("code", "")),
        "source_prompt": user_prompt,
        "enabled": True,
        "timeout": 15,
    }
    used = resolution.to_dict()
    used["model"] = model
    return definition, used

"""自定义 LLM 工具工坊 —— AI 代写模块。

调用宿主默认 LLM Provider，根据用户的自然语言需求，生成一份完整的工具
定义（name / description / params_schema / python code）。对宿主 Provider
的调用采用防腐探测，兼容不同 AstrBot 版本的 Provider 接口。
"""

from __future__ import annotations

import json
import re
from typing import Any

_GEN_SYSTEM_PROMPT = """你是一个 AstrBot 自定义工具代码生成器。根据用户需求，生成一个可被 LLM 调用的工具定义。
只输出一个 JSON 对象，不要输出任何多余文字、不要用 markdown 代码块包裹。JSON 结构如下：
{
  "name": "工具名，小写字母/数字/下划线，字母或下划线开头，<=48字符",
  "description": "给大模型看的功能说明与何时调用，中文，尽量清晰",
  "params_schema": {"type": "object", "properties": {参数名: {"type": "string|number|boolean|array|object", "description": "说明"}}, "required": ["必填参数名"]},
  "code": "Python 函数体源码字符串"
}
关于 code 的约定（非常重要）：
- code 是一段 Python 语句（不是函数定义），运行时环境已注入变量 `args`（一个 dict，即调用参数字典）。
- 使用 args.get('参数名') 读取参数。
- 用 `result = ...` 赋值最终结果，或调用 `return_result(值)`。
- 可用模块/函数：json、以及 len/str/int/float/list/dict/min/max/sum/sorted/enumerate/range 等安全内建。
- 禁止 import、禁止文件/网络/系统操作，做纯计算或字符串/JSON 处理。
- 结果是给大模型看的内容，尽量是字符串或可 JSON 序列化的结构。
示例（计算两数之和）：
name="add_numbers", params_schema 含 a、b 两个 number，code 为 "a=args.get('a',0)\\nb=args.get('b',0)\\nresult=a+b"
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
    text = text.strip()
    # 去除可能的 ```json ... ``` 包裹
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    # 退一步：截取第一个 { 到最后一个 }
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(text[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("模型未返回合法 JSON 工具定义")


async def _call_provider(context: Any, prompt: str) -> str:
    """调用宿主默认 Provider 生成文本。

    Args:
        context: AstrBot Context。
        prompt: 用户需求。

    Returns:
        模型输出的纯文本。

    Raises:
        RuntimeError: 宿主无可用 Provider 或调用失败。
    """
    provider = None
    getter = getattr(context, "get_using_provider", None)
    if callable(getter):
        try:
            provider = getter()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"获取默认 Provider 失败：{exc}") from exc
    if provider is None:
        raise RuntimeError("当前没有可用的默认 LLM Provider，请先在 AstrBot 配置服务商")

    text_chat = getattr(provider, "text_chat", None)
    if not callable(text_chat):
        raise RuntimeError("Provider 不支持 text_chat 接口")

    try:
        resp = await text_chat(prompt=prompt, system_prompt=_GEN_SYSTEM_PROMPT)
    except TypeError:
        # 兼容某些版本不接受 system_prompt 关键字
        resp = await text_chat(prompt=f"{_GEN_SYSTEM_PROMPT}\n\n用户需求：{prompt}")

    if isinstance(resp, str):
        return resp
    # LLMResponse 对象一般有 .completion_text 或 .result
    for attr in ("completion_text", "result", "text", "content"):
        val = getattr(resp, attr, None)
        if isinstance(val, str) and val:
            return val
    return str(resp)


async def generate_tool_definition(context: Any, user_prompt: str) -> dict[str, Any]:
    """根据自然语言需求生成工具定义。

    Args:
        context: AstrBot Context。
        user_prompt: 用户对工具的期望描述。

    Returns:
        规范化后的工具定义字典（kind 固定为 ai_generated）。

    Raises:
        RuntimeError: 生成失败。
        ValueError: 模型输出无法解析为合法工具定义。
    """
    raw = await _call_provider(context, user_prompt)
    data = _extract_json(raw)
    # 补齐与规范化
    name = str(data.get("name", "")).strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", name or ""):
        # 若名字非法，生成一个回退名
        name = "ai_tool_" + str(abs(hash(user_prompt)) % 100000)
    schema = data.get("params_schema")
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return {
        "name": name,
        "description": str(data.get("description", "")).strip() or "AI 生成的工具",
        "kind": "ai_generated",
        "params_schema": schema,
        "code": str(data.get("code", "")),
        "source_prompt": user_prompt,
        "enabled": True,
        "timeout": 15,
    }

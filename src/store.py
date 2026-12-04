"""自定义 LLM 工具工坊 —— 工具定义存储层。

以 JSON 文件持久化用户自定义的 LLM 工具定义。全部字段使用纯 Python 内建
类型，便于直接序列化与经 Web API 往返。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any

# 合法的工具种类
TOOL_KIND_PYTHON = "python"
TOOL_KIND_HTTP = "http"
TOOL_KIND_AI = "ai_generated"
VALID_KINDS = {TOOL_KIND_PYTHON, TOOL_KIND_HTTP, TOOL_KIND_AI}

# 工具名字符约束：字母数字下划线，1..48
_NAME_MAX = 48


def _now() -> float:
    return time.time()


def is_valid_tool_name(name: str) -> bool:
    """校验工具名是否合法。

    Args:
        name: 待校验的工具名。

    Returns:
        合法返回 True，否则 False。
    """
    if not name or len(name) > _NAME_MAX:
        return False
    if not (name[0].isalpha() or name[0] == "_"):
        return False
    return all(c.isalnum() or c == "_" for c in name)


class ToolStore:
    """线程安全的工具定义存储。

    数据形如 ``{"tools": {name: tool_dict, ...}}``，落在插件数据目录下的
    ``tools.json``。
    """

    def __init__(self, data_dir: str) -> None:
        """初始化存储并加载已有数据。

        Args:
            data_dir: 插件数据目录（一般为 StarTools.get_data_dir(...)）。
        """
        self._data_dir = data_dir
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, "tools.json")
        self._lock = threading.RLock()
        self._tools: dict[str, dict[str, Any]] = {}
        self._load()

    # ---- 持久化 ----
    def _load(self) -> None:
        """从磁盘载入工具表，损坏或缺失时初始化为空表。"""
        if not os.path.exists(self._path):
            self._tools = {}
            return
        try:
            with open(self._path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            tools = raw.get("tools") if isinstance(raw, dict) else {}
            self._tools = tools if isinstance(tools, dict) else {}
        except (OSError, ValueError):
            self._tools = {}

    def _flush(self) -> None:
        """原子写回磁盘。"""
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump({"tools": self._tools}, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

    # ---- 查询 ----
    def list(self) -> list[dict[str, Any]]:
        """列出全部工具定义（按更新时间倒序）。"""
        with self._lock:
            items = list(self._tools.values())
        items.sort(key=lambda t: t.get("updated_at", 0), reverse=True)
        return items

    def get(self, name: str) -> dict[str, Any] | None:
        """按名称取单个工具定义。"""
        with self._lock:
            return self._tools.get(name)

    def enabled_tools(self) -> list[dict[str, Any]]:
        """列出所有已启用的工具。"""
        return [t for t in self.list() if t.get("enabled", True)]

    # ---- 写入 ----
    def upsert(self, payload: dict[str, Any]) -> dict[str, Any]:
        """新增或更新一个工具定义。

        Args:
            payload: 工具定义字段，至少包含 ``name``、``description``。

        Returns:
            写入后的完整工具定义。

        Raises:
            ValueError: 名称非法或种类非法。
        """
        name = str(payload.get("name", "")).strip()
        if not is_valid_tool_name(name):
            raise ValueError(
                "工具名非法：需字母或下划线开头，仅含字母/数字/下划线，长度 1-48。"
            )
        kind = str(payload.get("kind", TOOL_KIND_PYTHON))
        if kind not in VALID_KINDS:
            raise ValueError(f"未知工具种类：{kind}")

        params_schema = payload.get("params_schema") or {"type": "object", "properties": {}}
        if not isinstance(params_schema, dict):
            raise ValueError("params_schema 必须是 JSON 对象")

        with self._lock:
            existing = self._tools.get(name, {})
            created_at = existing.get("created_at", _now())
            tool = {
                "name": name,
                "description": str(payload.get("description", "")).strip(),
                "kind": kind,
                "params_schema": params_schema,
                "code": payload.get("code", ""),
                "url": payload.get("url", ""),
                "method": str(payload.get("method", "GET")).upper(),
                "headers": payload.get("headers") or {},
                "enabled": bool(payload.get("enabled", True)),
                "timeout": int(payload.get("timeout", 15) or 15),
                "source_prompt": payload.get("source_prompt", ""),
                "id": existing.get("id", uuid.uuid4().hex[:12]),
                "created_at": created_at,
                "updated_at": _now(),
            }
            self._tools[name] = tool
            self._flush()
            return dict(tool)

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        """启停某工具。"""
        with self._lock:
            tool = self._tools.get(name)
            if tool is None:
                raise ValueError(f"工具不存在：{name}")
            tool["enabled"] = bool(enabled)
            tool["updated_at"] = _now()
            self._flush()
            return dict(tool)

    def delete(self, name: str) -> bool:
        """删除某工具，返回是否删除成功。"""
        with self._lock:
            if name in self._tools:
                del self._tools[name]
                self._flush()
                return True
            return False

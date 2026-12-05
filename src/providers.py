"""自定义 LLM 工具工坊 —— 文本模型 Provider 抽象。

统一封装「AI 代写」使用的模型来源与模型列表获取，优先级：

1. 调用方显式指定的 ``provider_id``（前端下拉手动选择）；
2. 插件配置项 ``ai_provider_id``（配置文件里配置的默认模型）；
3. 空 → 跟随 AstrBot 宿主当前默认聊天模型。

AstrBot 细节说明
----------------
- ``context.get_all_providers()`` 只返回 **Chat_Completion** 类型 Provider，
  因此无需再按类型过滤。
- ``context.get_provider_by_id(id)`` 为同步方法，这里做了 await 兼容。
- ``Provider.meta()`` 返回 ``ProviderMeta``，其中 ``provider_type`` 是
  ``ProviderType`` 枚举，``type`` 是适配器名（openai/gemini/...）。
- ``Provider.get_models()`` 会发起网络请求，仅在显式刷新时调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_DEFAULT_UMO = ""

# 解析来源标记
SOURCE_REQUEST = "request"  # 前端显式选择
SOURCE_CONFIG = "config"  # 插件配置默认
SOURCE_HOST = "host"  # 跟随宿主默认
SOURCE_NONE = "none"  # 无可用模型

SOURCE_HINT = (
    "默认模型取插件配置 ai_provider_id；为空则跟随 AstrBot 宿主默认聊天模型。"
    "页面可临时选择其它模型。"
)


@dataclass(frozen=True)
class ProviderInfo:
    """一个可选文本模型的展示信息。"""

    id: str
    model: str
    type: str
    provider_type: str = ""
    is_host_default: bool = False

    def to_dict(self) -> dict[str, Any]:
        """序列化为前端可用的字典。"""
        return {
            "id": self.id,
            "model": self.model,
            "type": self.type,
            "provider_type": self.provider_type,
            "is_host_default": self.is_host_default,
        }


@dataclass
class ProviderResolution:
    """一次模型解析的结果。"""

    provider: Any | None = None
    provider_id: str = ""
    source: str = SOURCE_NONE
    available: list[ProviderInfo] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """是否成功解析到 Provider。"""
        return self.provider is not None

    def to_dict(self) -> dict[str, Any]:
        """序列化为前端可用的字典。"""
        return {"provider_id": self.provider_id, "source": self.source}


def _read_meta(inst: Any) -> tuple[str, str, str, str] | None:
    """读取 Provider 实例的 (id, model, type, provider_type)。

    Args:
        inst: Provider 实例。

    Returns:
        四元组；无法读取时返回 None。
    """
    meta_fn = getattr(inst, "meta", None)
    if not callable(meta_fn):
        return None
    try:
        meta = meta_fn()
    except Exception:  # noqa: BLE001 - 宿主实现差异时跳过该实例
        return None
    pid = str(getattr(meta, "id", "") or "")
    if not pid:
        return None
    model = str(getattr(meta, "model", "") or "")
    ptype = str(getattr(meta, "type", "") or "")
    # provider_type 可能是枚举，取其 value 或 name
    raw_pt = getattr(meta, "provider_type", "")
    if hasattr(raw_pt, "value"):
        ptype_kind = str(raw_pt.value)
    elif hasattr(raw_pt, "name"):
        ptype_kind = str(raw_pt.name)
    else:
        ptype_kind = str(raw_pt or "")
    return pid, model, ptype, ptype_kind


def list_providers(context: Any, host_default_id: str = "") -> list[ProviderInfo]:
    """列出宿主可用的全部文本 Provider。

    Args:
        context: AstrBot Context。
        host_default_id: 宿主当前默认模型 id，用于标记 is_host_default。

    Returns:
        ProviderInfo 列表；宿主缺少接口时返回空列表。
    """
    getter = getattr(context, "get_all_providers", None)
    if not callable(getter):
        return []
    try:
        insts = getter()
    except Exception:  # noqa: BLE001
        return []

    result: list[ProviderInfo] = []
    for inst in insts or []:
        parsed = _read_meta(inst)
        if parsed is None:
            continue
        pid, model, ptype, ptype_kind = parsed
        result.append(
            ProviderInfo(
                id=pid,
                model=model,
                type=ptype,
                provider_type=ptype_kind,
                is_host_default=(pid == host_default_id),
            )
        )
    return result


async def get_host_default_provider_id(context: Any, umo: str = _DEFAULT_UMO) -> str:
    """获取宿主当前默认聊天模型的 provider id。

    Args:
        context: AstrBot Context。
        umo: 会话来源，空字符串表示全局默认。

    Returns:
        默认 provider id；不可用时返回空字符串。
    """
    fn = getattr(context, "get_current_chat_provider_id", None)
    if callable(fn):
        try:
            res = fn(umo)
            if hasattr(res, "__await__"):
                res = await res
            return str(res or "")
        except Exception:  # noqa: BLE001
            pass
    prov = await _get_using_provider(context, umo)
    if prov is not None:
        parsed = _read_meta(prov)
        if parsed:
            return parsed[0]
    return ""


async def _get_using_provider(context: Any, umo: str = _DEFAULT_UMO) -> Any | None:
    """取宿主当前使用的 Provider 实例（异步接口优先）。"""
    for name in ("get_using_provider_async", "get_using_provider"):
        fn = getattr(context, name, None)
        if not callable(fn):
            continue
        try:
            res = fn(umo)
            if hasattr(res, "__await__"):
                res = await res
            if res is not None:
                return res
        except Exception:  # noqa: BLE001
            continue
    return None


async def _provider_by_id(context: Any, provider_id: str) -> Any | None:
    """按 id 取 Provider 实例（同步接口兼容 await）。"""
    fn = getattr(context, "get_provider_by_id", None)
    if not callable(fn):
        return None
    try:
        res = fn(provider_id)
        if hasattr(res, "__await__"):
            res = await res
        return res
    except Exception:  # noqa: BLE001
        return None


async def resolve_provider(
    context: Any,
    requested_id: str = "",
    config_default_id: str = "",
    umo: str = _DEFAULT_UMO,
) -> ProviderResolution:
    """按优先级解析实际使用的 Provider。

    Args:
        context: AstrBot Context。
        requested_id: 前端显式指定的 provider id。
        config_default_id: 插件配置中的默认 provider id。
        umo: 会话来源。

    Returns:
        ProviderResolution（含 provider 实例、id、来源标记）。
    """
    # 1) 前端显式选择
    if requested_id:
        prov = await _provider_by_id(context, requested_id)
        if prov is not None:
            return ProviderResolution(prov, requested_id, SOURCE_REQUEST)

    # 2) 配置默认
    if config_default_id:
        prov = await _provider_by_id(context, config_default_id)
        if prov is not None:
            return ProviderResolution(prov, config_default_id, SOURCE_CONFIG)

    # 3) 跟随宿主默认
    prov = await _get_using_provider(context, umo)
    if prov is not None:
        parsed = _read_meta(prov)
        pid = parsed[0] if parsed else ""
        return ProviderResolution(prov, pid, SOURCE_HOST)

    # 4) 兜底：可用列表第一个
    getter = getattr(context, "get_all_providers", None)
    if callable(getter):
        try:
            allp = getter()
        except Exception:  # noqa: BLE001
            allp = None
        if allp:
            parsed = _read_meta(allp[0])
            if parsed:
                return ProviderResolution(allp[0], parsed[0], SOURCE_HOST)

    return ProviderResolution(None, "", SOURCE_NONE)


async def get_provider_models(context: Any, provider_id: str) -> list[str]:
    """获取指定 Provider 支持的模型名列表（会发起网络请求）。

    Args:
        context: AstrBot Context。
        provider_id: Provider id。

    Returns:
        模型名列表；不支持或失败时返回空列表。
    """
    prov = await _provider_by_id(context, provider_id)
    if prov is None:
        return []
    fn = getattr(prov, "get_models", None)
    if not callable(fn):
        return []
    try:
        res = fn()
        if hasattr(res, "__await__"):
            res = await res
        if isinstance(res, list):
            return [str(m) for m in res]
    except Exception:  # noqa: BLE001
        return []
    return []

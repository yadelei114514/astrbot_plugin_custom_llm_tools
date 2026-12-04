"""自定义 LLM 工具工坊 —— 文本模型 Provider 抽象。

统一封装「AI 代写」时使用的文本模型来源，遵循以下优先级：

1. 调用方显式指定的 ``provider_id``（前端下拉手动选择）；
2. 插件配置项 ``ai_provider_id``（配置文件里配置的默认模型）；
3. 空字符串 → 跟随 AstrBot 宿主当前选择的默认聊天模型。

对外只暴露稳定的数据结构，AstrBot 内部 Provider 细节收敛在此处。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Provider 相关接口在宿主侧，采用延迟反射，兼容不同版本且不污染顶层导入。
_DEFAULT_UMO = ""

# 解析来源标记
SOURCE_REQUEST = "request"  # 前端显式选择
SOURCE_CONFIG = "config"  # 插件配置默认
SOURCE_HOST = "host"  # 跟随宿主默认
SOURCE_HINT = (
    "默认模型取插件配置 ai_provider_id；为空则跟随宿主默认聊天模型。"
    "页面可临时选择其它模型。"
)


@dataclass(frozen=True)
class ProviderInfo:
    """一个可选文本模型的展示信息。"""

    id: str
    model: str
    type: str

    def to_dict(self) -> dict[str, str]:
        """序列化为前端可用的字典。"""
        return {"id": self.id, "model": self.model, "type": self.type}


def list_providers(context: Any) -> list[ProviderInfo]:
    """列出宿主可用的全部文本 Provider。

    Args:
        context: AstrBot Context。

    Returns:
        ProviderInfo 列表；宿主缺少接口时返回空列表。
    """
    getter = getattr(context, "get_all_providers", None)
    if not callable(getter):
        return []
    try:
        insts = getter()
    except Exception:  # noqa: BLE001 - 宿主接口异常时降级为空
        return []

    result: list[ProviderInfo] = []
    for inst in insts or []:
        try:
            meta = inst.meta()  # type: ignore[attr-defined]
            if str(getattr(meta, "provider_type", "")).endswith("SPEECH_TO_TEXT"):
                continue
            pid = str(getattr(meta, "id", "") or "")
            model = str(getattr(meta, "model", "") or "")
            ptype = str(getattr(meta, "type", "") or "")
        except Exception:  # noqa: BLE001
            continue
        if pid:
            result.append(ProviderInfo(id=pid, model=model, type=ptype))
    return result


async def get_default_provider_id(context: Any, umo: str = _DEFAULT_UMO) -> str:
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
            return str(await fn(umo) or "")
        except Exception:  # noqa: BLE001
            pass
    # 退一步：用 using provider 的 meta.id
    fn2 = getattr(context, "get_using_provider_async", None)
    if callable(fn2):
        try:
            prov = await fn2(umo)
            if prov is not None:
                return str(getattr(prov.meta(), "id", "") or "")
        except Exception:  # noqa: BLE001
            pass
    return ""


async def resolve_provider(
    context: Any,
    requested_id: str = "",
    config_default_id: str = "",
    umo: str = _DEFAULT_UMO,
) -> tuple[Any | None, str, str]:
    """按优先级解析出实际使用的 Provider 实例。

    Args:
        context: AstrBot Context。
        requested_id: 调用方（前端）显式指定的 provider id。
        config_default_id: 插件配置中的默认 provider id。
        umo: 会话来源。

    Returns:
        (provider 实例或 None, 实际使用的 provider id, 来源标记)。
    """
    # 1) 前端显式选择
    if requested_id:
        prov = await _provider_by_id(context, requested_id)
        if prov is not None:
            return prov, requested_id, SOURCE_REQUEST

    # 2) 配置默认
    if config_default_id:
        prov = await _provider_by_id(context, config_default_id)
        if prov is not None:
            return prov, config_default_id, SOURCE_CONFIG

    # 3) 跟随宿主默认
    fn = getattr(context, "get_using_provider_async", None)
    if callable(fn):
        try:
            prov = await fn(umo)
            if prov is not None:
                pid = str(getattr(prov.meta(), "id", "") or "")
                return prov, pid, SOURCE_HOST
        except Exception:  # noqa: BLE001
            pass

    # 4) 最后兜底：可用列表里的第一个
    insts = getattr(context, "get_all_providers", None)
    if callable(insts):
        try:
            allp = insts()
            if allp:
                prov = allp[0]
                pid = str(getattr(prov.meta(), "id", "") or "")
                return prov, pid, SOURCE_HOST
        except Exception:  # noqa: BLE001
            pass
    return None, "", ""


async def _provider_by_id(context: Any, provider_id: str) -> Any | None:
    """按 id 取 Provider 实例（异步接口优先，同步兜底）。"""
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

"""Bot engine resolution — shared by routers, TaskEngine, and pools.

An instance is linked via mcc_instances (instances.bot_id → bots.bot_id),
and each instance declares its ``bot_engine`` ('mcc' | 'mineflayer' | 'rust_afk').
These helpers centralize that lookup so every consumer routes to the same pool.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from vmtools_next.config import get_config

ALL_BOT_ENGINES: tuple[str, ...] = ("mcc", "mineflayer", "rust_afk")
FULL_FEATURE_ENGINES: tuple[str, ...] = ("mineflayer", "rust_afk")


def is_full_feature_engine(engine: str | None) -> bool:
    """判定指定引擎是否支持全功能协议（地图画/投影/仓库扫描/物流/交易/战斗/永昼/插件）。"""
    return str(engine or "").strip().lower() in FULL_FEATURE_ENGINES


def resolve_bot_engine(bot_id: str, db: Session) -> str:
    """Return the bot_engine for a bot, defaulting to the configured engine.

    Falls back to the config default when the bot has no linked instance,
    instead of hardcoding 'mcc' (which would misroute mineflayer/rust_afk bots
    that lack an instance row).
    """
    from vmtools_next.data.models.mcc_remote import MccInstanceModel

    inst = db.query(MccInstanceModel).filter(
        MccInstanceModel.bot_id == bot_id,
        MccInstanceModel.deleted_at.is_(None),
    ).first()
    if inst:
        engine = getattr(inst, "bot_engine", None)
        if engine:
            return engine
    mf_cfg = get_config().mineflayer
    default_engine = getattr(mf_cfg, "default_engine", "mcc") or "mcc"
    return default_engine if default_engine in ALL_BOT_ENGINES else "mcc"


def get_rust_runtime_profile(bot_id: str, db: Session) -> str | None:
    """查询 rust_afk bot 在 afk.yaml 中的运行模式（normal / afk / ultra_afk）。

    非 rust_afk 实例返回 None；若查询异常兜底返回 'normal'。
    """
    from vmtools_next.data.models.mcc_remote import MccInstanceModel

    inst = db.query(MccInstanceModel).filter(
        MccInstanceModel.bot_id == bot_id,
        MccInstanceModel.deleted_at.is_(None),
    ).first()
    if not inst or str(getattr(inst, "bot_engine", "") or "").lower() != "rust_afk":
        return None
    try:
        from vmtools_next.core.afk_config import get_bot_runtime_profile_info
        info = get_bot_runtime_profile_info(
            instance_id=inst.instance_id,
            slug=inst.slug or "",
            bot_id=inst.bot_id or "",
        )
        return str(info.get("profile") or "normal").strip().lower()
    except Exception:
        return "normal"

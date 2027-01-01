"""独立挂机与低内存配置文件加载器（backend/config/afk.yaml）。

设计原则：
  - 与主 config.yaml 解耦，方便单独调优挂机档位、内存上限与各 Bot 覆盖；
  - 支持按文件 mtime 热重载，改完 afk.yaml 后重启对应 Bot 即生效，无需重启后端；
  - 缺失或解析异常时安全回退内置默认值，绝不阻塞主服务启动；
  - 对外提供 `resolve_bot_runtime_config()` 给 `MineflayerProcessManager` 生成
    V8 启动参数与 `bot_main.js` CLI 参数。
"""
from __future__ import annotations

import logging
import os
import pathlib
from dataclasses import dataclass
from typing import Any

import yaml
from pydantic import BaseModel, Field

from vmtools_next.config import get_config_dir

logger = logging.getLogger("vmtools.afk_config")


class AfkProfileConfig(BaseModel):
    """单个运行档位的内存与功能裁剪参数。"""

    max_old_space_size_mb: int = Field(default=0, ge=0, le=8192)
    max_semi_space_size_mb: int = Field(default=0, ge=0, le=512)
    optimize_for_size: bool = False
    view_distance: int = Field(default=0, ge=0, le=32)
    disable_unused_plugins: bool = False
    disable_pathfinder: bool = False
    disabled_handlers: list[str] = Field(default_factory=list)
    unload_far_chunks: bool = False
    chunk_keep_radius: int = Field(default=4, ge=0, le=16)
    chunk_prune_interval_ms: int = Field(default=30000, ge=5000, le=600000)
    gc_interval_ms: int = Field(default=0, ge=0, le=3600000)
    status_interval_ms: int = Field(default=5000, ge=1000, le=300000)


class AutoAfkPluginsConfig(BaseModel):
    """三个挂机内置插件的默认配置（DB plugin_states 优先级更高）。"""

    auto_afk: dict[str, Any] = Field(default_factory=lambda: {
        "apply_on_spawn": False,
        "delay_ms": 6000,
    })
    auto_afkfarm: dict[str, Any] = Field(default_factory=lambda: {
        "apply_on_spawn": False,
        "delay_ms": 6000,
        "ensure_enabled": True,
        "max_reenable_attempts": 2,
    })
    auto_afk_super: dict[str, Any] = Field(default_factory=lambda: {
        "apply_on_spawn": False,
        "delay_ms": 6000,
        "confirm_delay_ms": 6000,
    })


class ChatCompatConfig(BaseModel):
    """聊天编码兼容与乱码折叠配置。"""

    fix_cesu8: bool = True
    fold_replacement_chars: bool = True
    fold_min_run: int = Field(default=3, ge=2, le=50)


class MemoryGuardConfig(BaseModel):
    """内存软告警阈值。"""

    warn_rss_mb: int = Field(default=95, ge=0, le=8192)


def _default_profiles() -> dict[str, AfkProfileConfig]:
    return {
        "normal": AfkProfileConfig(),
        "afk": AfkProfileConfig(
            max_old_space_size_mb=64,
            max_semi_space_size_mb=4,
            optimize_for_size=True,
            view_distance=2,
            disable_unused_plugins=True,
            disable_pathfinder=True,
            disabled_handlers=["printer", "villager_trade", "servux", "combat"],
            unload_far_chunks=True,
            chunk_keep_radius=1,
            chunk_prune_interval_ms=20000,
            gc_interval_ms=60000,
            status_interval_ms=10000,
        ),
        "ultra_afk": AfkProfileConfig(
            max_old_space_size_mb=48,
            max_semi_space_size_mb=2,
            optimize_for_size=True,
            view_distance=2,
            disable_unused_plugins=True,
            disable_pathfinder=True,
            disabled_handlers=[
                "printer", "villager_trade", "servux", "combat",
                "sleep", "movement", "blocks",
            ],
            unload_far_chunks=True,
            chunk_keep_radius=0,
            chunk_prune_interval_ms=15000,
            gc_interval_ms=30000,
            status_interval_ms=15000,
        ),
    }


class AfkConfig(BaseModel):
    """独立挂机配置根模型。"""

    enabled: bool = True
    default_profile: str = "normal"
    profiles: dict[str, AfkProfileConfig] = Field(default_factory=_default_profiles)
    auto_afk_plugins: AutoAfkPluginsConfig = Field(default_factory=AutoAfkPluginsConfig)
    chat_compat: ChatCompatConfig = Field(default_factory=ChatCompatConfig)
    memory_guard: MemoryGuardConfig = Field(default_factory=MemoryGuardConfig)
    bot_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)


@dataclass(frozen=True)
class BotRuntimeArgs:
    """解析后可直接拼入 subprocess 启动命令的参数集合。"""

    profile_name: str
    node_flags: list[str]
    bot_args: list[str]
    status_interval_ms: int
    warn_rss_mb: int


_cache_path: pathlib.Path | None = None
_cache_mtime: float | None = None
_cache_config: AfkConfig | None = None


def resolve_afk_config_path() -> pathlib.Path:
    """解析 afk.yaml 路径（优先环境变量 VMT_AFK_CONFIG_PATH）。"""
    env_path = os.getenv("VMT_AFK_CONFIG_PATH")
    if env_path:
        return pathlib.Path(env_path)
    return get_config_dir() / "afk.yaml"


def load_afk_config(force_reload: bool = False) -> AfkConfig:
    """按文件 mtime 热重载读取 afk.yaml；缺失或解析失败时回退内置默认值。"""
    global _cache_path, _cache_mtime, _cache_config

    path = resolve_afk_config_path()
    try:
        mtime = path.stat().st_mtime if path.is_file() else None
    except OSError:
        mtime = None

    if (
        not force_reload
        and _cache_config is not None
        and _cache_path == path
        and _cache_mtime == mtime
    ):
        return _cache_config

    if mtime is None:
        cfg = AfkConfig()
    else:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError("afk.yaml 根节点必须是字典")
            # 将用户自定义的 profiles 与内置档位合并，避免只改某个档位时丢失其它档位
            merged = dict(raw)
            base_profiles = {k: v.model_dump() for k, v in _default_profiles().items()}
            user_profiles = raw.get("profiles")
            if isinstance(user_profiles, dict):
                for name, val in user_profiles.items():
                    if isinstance(val, dict):
                        base = dict(base_profiles.get(name, {}))
                        base.update(val)
                        base_profiles[name] = base
            merged["profiles"] = base_profiles
            cfg = AfkConfig(**merged)
        except Exception as exc:
            logger.warning("读取挂机配置 %s 失败，回退内置默认值: %s", path, exc)
            cfg = AfkConfig()

    _cache_path = path
    _cache_mtime = mtime
    _cache_config = cfg
    return cfg


def get_afk_plugin_defaults(plugin_name: str) -> dict[str, Any]:
    """获取指定挂机插件在 afk.yaml 中声明的默认配置（不存在返回空字典）。"""
    cfg = load_afk_config()
    if not cfg.enabled:
        return {}
    val = getattr(cfg.auto_afk_plugins, plugin_name, None)
    return dict(val) if isinstance(val, dict) else {}


def _collect_override(cfg: AfkConfig, keys: list[str]) -> tuple[dict[str, Any], str]:
    """合并多个键（instance_id / slug / bot_id）的覆盖项：越靠前优先级越高。

    只取第一个非空覆盖会丢失旧版写在 slug/bot_id 下的其它自定义字段（如
    chunk_keep_radius），因此按优先级从低到高合并，并返回实际命中的最高优先键。
    """
    merged: dict[str, Any] = {}
    source = ""
    for key in reversed(keys):
        if not key:
            continue
        ov = cfg.bot_overrides.get(key)
        if isinstance(ov, dict):
            merged.update(ov)
            source = key
    # source 需要是 keys 中优先级最高且存在的键
    for key in keys:
        if key and isinstance(cfg.bot_overrides.get(key), dict):
            source = key
            break
    return merged, source


def _find_override(cfg: AfkConfig, keys: list[str]) -> dict[str, Any]:
    return _collect_override(cfg, keys)[0]


def resolve_bot_runtime_config(
    *,
    instance_id: str = "",
    slug: str = "",
    bot_id: str = "",
) -> BotRuntimeArgs:
    """结合 afk.yaml 全局默认档位与 Bot 级覆盖，生成 Node 启动参数。"""
    cfg = load_afk_config()
    if not cfg.enabled:
        return BotRuntimeArgs(
            profile_name="normal",
            node_flags=[],
            bot_args=[],
            status_interval_ms=5000,
            warn_rss_mb=0,
        )

    override = _find_override(cfg, [instance_id, slug, bot_id]).copy()
    profile_name = str(override.pop("profile", cfg.default_profile) or "normal").strip().lower()
    base_profile = cfg.profiles.get(profile_name) or cfg.profiles.get("normal") or AfkProfileConfig()

    merged_dict = base_profile.model_dump()
    for k, v in override.items():
        if k in merged_dict:
            merged_dict[k] = v
    profile = AfkProfileConfig(**merged_dict)

    # 1. Node V8 内存参数（Node 18 / 20 / 22 / 24 全版本兼容）
    node_flags: list[str] = []
    if profile.max_old_space_size_mb > 0:
        node_flags.append(f"--max-old-space-size={profile.max_old_space_size_mb}")
    if profile.max_semi_space_size_mb > 0:
        node_flags.append(f"--max-semi-space-size={profile.max_semi_space_size_mb}")
    if profile.optimize_for_size:
        node_flags.append("--optimize-for-size")
    if profile.gc_interval_ms > 0:
        node_flags.append("--expose-gc")

    # 2. bot_main.js CLI 参数
    bot_args: list[str] = [
        "--profile", profile_name,
        "--status-interval", str(profile.status_interval_ms),
        "--utf8-compat", "1" if cfg.chat_compat.fix_cesu8 else "0",
        "--fold-replacement-chars", "1" if cfg.chat_compat.fold_replacement_chars else "0",
        "--fold-min-run", str(cfg.chat_compat.fold_min_run),
    ]
    if profile.view_distance > 0:
        bot_args += ["--view-distance", str(profile.view_distance)]
    if profile.disable_unused_plugins:
        bot_args += ["--disable-unused-plugins", "1"]
    if profile.disable_pathfinder:
        bot_args += ["--disable-pathfinder", "1"]
    if profile.disabled_handlers:
        bot_args += ["--disabled-handlers", ",".join(profile.disabled_handlers)]
    if profile.unload_far_chunks:
        bot_args += [
            "--unload-far-chunks", "1",
            "--chunk-keep-radius", str(profile.chunk_keep_radius),
            "--chunk-prune-interval-ms", str(profile.chunk_prune_interval_ms),
        ]
    if profile.gc_interval_ms > 0:
        bot_args += ["--gc-interval-ms", str(profile.gc_interval_ms)]
    if cfg.memory_guard.warn_rss_mb > 0:
        bot_args += ["--warn-rss-mb", str(cfg.memory_guard.warn_rss_mb)]

    return BotRuntimeArgs(
        profile_name=profile_name,
        node_flags=node_flags,
        bot_args=bot_args,
        status_interval_ms=profile.status_interval_ms,
        warn_rss_mb=cfg.memory_guard.warn_rss_mb,
    )


VALID_PROFILES = ("normal", "afk", "ultra_afk")


def get_bot_runtime_profile_info(
    *,
    instance_id: str = "",
    slug: str = "",
    bot_id: str = "",
) -> dict[str, Any]:
    """返回指定 Bot 当前解析出的运行模式信息（供 App / 网页展示）。"""
    cfg = load_afk_config()
    override_dict, override_key = _collect_override(cfg, [instance_id, slug, bot_id])

    raw_profile = str(override_dict.get("profile") or cfg.default_profile or "normal").strip().lower()
    if raw_profile not in cfg.profiles:
        raw_profile = "normal"

    base_profile = cfg.profiles.get(raw_profile) or AfkProfileConfig()
    merged = base_profile.model_dump()
    for k, v in override_dict.items():
        if k != "profile" and k in merged:
            merged[k] = v

    return {
        "profile": raw_profile,
        "default_profile": cfg.default_profile,
        "override_source": override_key or None,
        "effective": merged,
        "available_profiles": list(VALID_PROFILES),
        "enabled": cfg.enabled,
    }


def set_bot_runtime_profile(
    *,
    instance_id: str,
    profile_name: str,
    slug: str = "",
    bot_id: str = "",
) -> dict[str, Any]:
    """原子更新 afk.yaml 中指定 Bot 的运行模式（仅改 bot_overrides，绝不触碰账号信息）。

    使用 instance_id 作为稳定键写入（避免修改 slug 后丢失配置）；
    若历史上在 slug/bot_id 下存在旧的覆盖项，一并清理其中的 profile 避免被旧值遮蔽。
    """
    global _cache_path, _cache_mtime, _cache_config

    target = str(profile_name or "").strip().lower()
    if target not in VALID_PROFILES:
        raise ValueError(f"不支持的运行模式: {profile_name!r}，可选值: {', '.join(VALID_PROFILES)}")
    if not instance_id or not str(instance_id).strip():
        raise ValueError("instance_id 不能为空")

    path = resolve_afk_config_path()
    if path.is_file():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raw = {}
    else:
        raw = AfkConfig().model_dump()

    overrides = raw.get("bot_overrides")
    if not isinstance(overrides, dict):
        overrides = {}
        raw["bot_overrides"] = overrides

    # 更新稳定键 instance_id（保留该条目下的其它自定义覆盖字段）
    entry = dict(overrides.get(instance_id)) if isinstance(overrides.get(instance_id), dict) else {}
    entry["profile"] = target
    overrides[instance_id] = entry

    # 原子写入临时文件后 replace，避免并发写坏 YAML
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    header = (
        "# VMTools Mineflayer 挂机与低内存独立配置文件（由系统维护，详见 afk.yaml.example）\n"
    )
    body = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    tmp_path.write_text(header + body, encoding="utf-8")
    os.replace(tmp_path, path)

    # 立即失效缓存，确保后续读取与重启即刻生效
    _cache_path = None
    _cache_mtime = None
    _cache_config = None
    return get_bot_runtime_profile_info(instance_id=instance_id, slug=slug, bot_id=bot_id)


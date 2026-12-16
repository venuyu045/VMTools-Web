"""planner3d.py — 投影建造 2.0 的 3D 分层纯函数工具。

全部是纯函数（无 IO、不读 DB、不发请求、不依赖 FastAPI），可直接单测。

坐标系约定：目标 dict 的 x/y/z 是**世界坐标**（调用方已把投影相对坐标加到原点）。
本模块只按 y 分组/排序，不改坐标。
"""
from __future__ import annotations

from typing import Any, Iterable


# ────────────────────────────── 小工具 ──────────────────────────────

def _to_int(v: Any, default: int = 0) -> int:
    """尽量把任意值转 int（"12" / 12.0 / 12 都接受），失败回退 default。"""
    if isinstance(v, bool):
        return int(v)
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return default


def _target_y(t: dict) -> int:
    return _to_int(t.get("y", 0))


# ────────────────────────────── 分层 ──────────────────────────────

def group_by_layer(targets: Iterable[dict]) -> dict[int, list[dict]]:
    """按 y 分组：返回 ``{y: [target, ...]}``。

    - y 一律转 int（"64" → 64）；
    - **同层内保持输入顺序**（list.append 天然稳定）；
    - 非 dict 项直接跳过（容错）。
    """
    layers: dict[int, list[dict]] = {}
    for t in targets or []:
        if not isinstance(t, dict):
            continue
        layers.setdefault(_target_y(t), []).append(t)
    # 返回的 dict 也按 y 升序（Python dict 保序；懒得排序的调用方也能直接用）
    return {y: layers[y] for y in sorted(layers)}


def layer_order(targets: Iterable[dict]) -> list[int]:
    """层 y 升序列表（自下而上）。"""
    return sorted(group_by_layer(targets).keys())


def split_into_layers(targets: Iterable[dict]) -> list[tuple[int, list[dict]]]:
    """返回 ``[(y, [target, ...]), ...]``，按 y 升序——协调器逐层执行就用它。"""
    grouped = group_by_layer(targets)
    return [(y, grouped[y]) for y in sorted(grouped.keys())]


def summarize_layers(targets: Iterable[dict]) -> list[dict]:
    """给状态/测试用的层摘要：``[{"y": 64, "count": 3}, ...]``（y 升序）。"""
    grouped = group_by_layer(targets)
    return [{"y": y, "count": len(grouped[y])} for y in sorted(grouped.keys())]


# ────────────────────────────── blockstate ──────────────────────────────

def split_state(block_state: str) -> tuple[str, dict | None]:
    """把带 blockstate 的方块字符串拆成 ``(name, props|None)``。

    例：
        "minecraft:oak_stairs[facing=north,half=bottom]"
        → ("minecraft:oak_stairs", {"facing": "north", "half": "bottom"})
        "minecraft:stone" → ("minecraft:stone", None)

    说明：name 原样保留命名空间（调用方若要短名自己 strip）；空串 → ("", None)。
    """
    if block_state is None:
        return "", None
    s = str(block_state).strip()
    if not s:
        return "", None
    if s.endswith("]") and "[" in s:
        name, prop_str = s[:-1].split("[", 1)
        props: dict[str, str] = {}
        for kv in prop_str.split(","):
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            k = k.strip()
            if k:
                props[k] = v.strip()
        return name.strip(), (props or None)
    return s, None


def _parse_state_string(state: str) -> dict[str, str]:
    """把 ``"facing=north,half=bottom"`` 或 ``"[facing=north]"`` 这种字符串解析成 dict。"""
    s = str(state).strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    out: dict[str, str] = {}
    for kv in s.split(","):
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


def _state_val_to_str(v: Any) -> str:
    """blockstate 的 value 一律转 str（bool 按 MC 习惯小写 true/false）。"""
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    return str(v)


# ────────────────────────────── 目标归一化 ──────────────────────────────

def normalize_target(raw: dict) -> dict:
    """把一条目标归一化成统一结构（返回新 dict，不改入参）。

    保证：
      - ``x`` / ``y`` / ``z`` 为 int；
      - ``block`` 去掉 ``minecraft:`` 命名空间，且不带 ``[...]`` 后缀（拆进 state）；
      - ``state`` 为 ``dict[str, str]`` 或 ``None``（所有 value 都是 str）；
      - 其它字段原样保留。

    兼容几种输入写法：
      - ``{"x":1,"y":2,"z":3,"block":"minecraft:oak_stairs[facing=north]"}``
      - ``{"x":1,"y":2,"z":3,"block":"oak_stairs","state":{"facing":"north"}}``
      - ``{"x":"1","y":"2","z":"3","block_state":"minecraft:oak_stairs[half=top]"}``
      - state 写成 ``"facing=north,half=bottom"`` 字符串也可。
    """
    if not isinstance(raw, dict):
        raise TypeError("normalize_target 需要 dict，实际是 %r" % type(raw).__name__)
    out = dict(raw)

    out["x"] = _to_int(raw.get("x", 0))
    out["y"] = _to_int(raw.get("y", 0))
    out["z"] = _to_int(raw.get("z", 0))

    # block：优先 block 字段；兼容 block_state / name 两种别名字段
    block_raw = raw.get("block")
    if block_raw is None:
        block_raw = raw.get("block_state", raw.get("name", ""))
    name, inline_state = split_state(str(block_raw or ""))
    if name.startswith("minecraft:"):
        name = name[len("minecraft:"):]
    out["block"] = name

    # state：字符串 / dict 都接受；block 里的内联 state 先垫底，显式 state 覆盖它
    merged: dict[str, str] = {}
    if inline_state:
        for k, v in inline_state.items():
            merged[str(k)] = _state_val_to_str(v)
    state_raw = raw.get("state")
    if isinstance(state_raw, str):
        state_raw = _parse_state_string(state_raw)
    if isinstance(state_raw, dict):
        for k, v in state_raw.items():
            merged[str(k)] = _state_val_to_str(v)
    out["state"] = merged or None
    return out


def normalize_targets(targets: Iterable[dict]) -> list[dict]:
    """对列表逐条 normalize_target（过滤掉非 dict）。"""
    return [normalize_target(t) for t in (targets or []) if isinstance(t, dict)]


__all__ = [
    "group_by_layer",
    "layer_order",
    "split_into_layers",
    "summarize_layers",
    "split_state",
    "normalize_target",
    "normalize_targets",
]

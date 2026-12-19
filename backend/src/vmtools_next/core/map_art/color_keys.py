"""地图画「颜色键」推导（唯一来源）。

``get_supply_config`` 的 ``colors[].color`` 与「颜色→自定义传送指令」字典的 key
（全局 ``map_art_global_config.item_commands`` / 任务级 ``supply_config.item_commands``）
必须使用同一套推导规则——本模块即该规则的唯一实现。
"""

from __future__ import annotations

# 颜色物品后缀（顺序必须与 get_supply_config 既有 colors[] 推导一致：命中即止）
COLOR_SUFFIXES = (
    "_wool",
    "_concrete",
    "_concrete_powder",
    "_terracotta",
    "_stained_glass",
    "_stained_glass_pane",
    "_carpet",
    "_bed",
    "_shulker_box",
    "_banner",
    "_candle",
    "_dye",
)


def color_key_from_item_id(item_id: str) -> str:
    """物品 ID → 颜色键。

    - ``minecraft:light_blue_concrete`` → ``light_blue``
    - ``minecraft:light_blue_wool``     → ``light_blue``
    - ``minecraft:white_concrete``      → ``white``
    - ``stone``                         → ``stone``（无颜色后缀，原样返回）

    步骤：去 ``[...]`` 物品 NBT 后缀 → 取最后一个 ``:`` 后的短名 → 去颜色后缀（命中即止）。
    """
    s = str(item_id or "").strip()
    s = s.split("[")[0]
    short = s.split(":")[-1] if s else ""
    color = short
    for suf in COLOR_SUFFIXES:
        if color.endswith(suf):
            color = color[: -len(suf)]
            break
    return color

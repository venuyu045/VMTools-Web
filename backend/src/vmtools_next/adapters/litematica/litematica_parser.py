"""Litematica Parser — parses .litematic files using nbtlib.

Extends vmtools-backend's litematic_parser.py with:
  - Region/layer slicing
  - Palette → BlockState mapping
  - Alignment with Java LitematicaAdapter method signatures
  - TTLCache for repeated reads

.litematic format:
  gzip → NBT → {Metadata: {...}, Regions: {name: {Position: {...}, Size: {...},
    BlockStatePalette: [...], BlockStates: [long...]}}}
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import logging
import math
import os
from pathlib import Path
from typing import Optional

import nbtlib
from cachetools import TTLCache

from vmtools_next.core.dataclasses import (
    ProjectionInfo, ProjectionMaterialRequirement, MaterialStack,
)

logger = logging.getLogger("vmtools.litematica")

# 防止恶意/异常 .litematic 通过超大 Region 体积或 gzip 炸弹耗尽内存/CPU。
# 默认值可按业务通过环境变量调整；上限只影响异常巨大的投影，常见建筑投影远小于此。
MAX_REGION_VOLUME = int(os.getenv("VMT_LITEMATICA_MAX_REGION_VOLUME", str(8_000_000)))
MAX_TOTAL_VOLUME = int(os.getenv("VMT_LITEMATICA_MAX_TOTAL_VOLUME", str(30_000_000)))
MAX_DECOMPRESSED_BYTES = int(
    os.getenv("VMT_LITEMATICA_MAX_DECOMPRESSED_BYTES", str(128 * 1024 * 1024))
)

# Block → Item mapping (common blocks, extensible)
BLOCK_TO_ITEM = {
    "minecraft:acacia_boat": "minecraft:acacia_boat",
    "minecraft:acacia_button": "minecraft:acacia_button",
    "minecraft:acacia_chest_boat": "minecraft:acacia_chest_boat",
    "minecraft:acacia_door": "minecraft:acacia_door",
    "minecraft:acacia_fence": "minecraft:acacia_fence",
    "minecraft:acacia_fence_gate": "minecraft:acacia_fence_gate",
    "minecraft:acacia_hanging_sign": "minecraft:acacia_hanging_sign",
    "minecraft:acacia_leaves": "minecraft:acacia_leaves",
    "minecraft:acacia_log": "minecraft:acacia_log",
    "minecraft:acacia_planks": "minecraft:acacia_planks",
    "minecraft:acacia_pressure_plate": "minecraft:acacia_pressure_plate",
    "minecraft:acacia_sapling": "minecraft:acacia_sapling",
    "minecraft:acacia_shelf": "minecraft:acacia_shelf",
    "minecraft:acacia_sign": "minecraft:acacia_sign",
    "minecraft:acacia_slab": "minecraft:acacia_slab",
    "minecraft:acacia_stairs": "minecraft:acacia_stairs",
    "minecraft:acacia_trapdoor": "minecraft:acacia_trapdoor",
    "minecraft:acacia_wall_hanging_sign": "minecraft:acacia_wall_hanging_sign",
    "minecraft:acacia_wall_sign": "minecraft:acacia_wall_sign",
    "minecraft:acacia_wood": "minecraft:acacia_wood",
    "minecraft:activator_rail": "minecraft:activator_rail",
    "minecraft:air": "minecraft:air",
    "minecraft:allay": "minecraft:allay",
    "minecraft:allium": "minecraft:allium",
    "minecraft:amethyst_block": "minecraft:amethyst_block",
    "minecraft:amethyst_cluster": "minecraft:amethyst_cluster",
    "minecraft:amethyst_shard": "minecraft:amethyst_shard",
    "minecraft:ancient_debris": "minecraft:ancient_debris",
    "minecraft:andesite": "minecraft:andesite",
    "minecraft:andesite_slab": "minecraft:andesite_slab",
    "minecraft:andesite_stairs": "minecraft:andesite_stairs",
    "minecraft:andesite_wall": "minecraft:andesite_wall",
    "minecraft:angler_pottery_sherd": "minecraft:angler_pottery_sherd",
    "minecraft:anvil": "minecraft:anvil",
    "minecraft:apple": "minecraft:apple",
    "minecraft:archer_pottery_sherd": "minecraft:archer_pottery_sherd",
    "minecraft:area_effect_cloud": "minecraft:area_effect_cloud",
    "minecraft:armadillo": "minecraft:armadillo",
    "minecraft:armadillo_scute": "minecraft:armadillo_scute",
    "minecraft:armor_stand": "minecraft:armor_stand",
    "minecraft:arms_up_pottery_sherd": "minecraft:arms_up_pottery_sherd",
    "minecraft:arrow": "minecraft:arrow",
    "minecraft:attached_melon_stem": "minecraft:attached_melon_stem",
    "minecraft:attached_pumpkin_stem": "minecraft:attached_pumpkin_stem",
    "minecraft:axolotl": "minecraft:axolotl",
    "minecraft:axolotl_bucket": "minecraft:axolotl_bucket",
    "minecraft:azalea": "minecraft:azalea",
    "minecraft:azalea_leaves": "minecraft:azalea_leaves",
    "minecraft:azure_bluet": "minecraft:azure_bluet",
    "minecraft:baked_potato": "minecraft:baked_potato",
    "minecraft:bamboo": "minecraft:bamboo",
    "minecraft:bamboo_block": "minecraft:bamboo_block",
    "minecraft:bamboo_button": "minecraft:bamboo_button",
    "minecraft:bamboo_chest_raft": "minecraft:bamboo_chest_raft",
    "minecraft:bamboo_door": "minecraft:bamboo_door",
    "minecraft:bamboo_fence": "minecraft:bamboo_fence",
    "minecraft:bamboo_fence_gate": "minecraft:bamboo_fence_gate",
    "minecraft:bamboo_hanging_sign": "minecraft:bamboo_hanging_sign",
    "minecraft:bamboo_mosaic": "minecraft:bamboo_mosaic",
    "minecraft:bamboo_mosaic_slab": "minecraft:bamboo_mosaic_slab",
    "minecraft:bamboo_mosaic_stairs": "minecraft:bamboo_mosaic_stairs",
    "minecraft:bamboo_planks": "minecraft:bamboo_planks",
    "minecraft:bamboo_pressure_plate": "minecraft:bamboo_pressure_plate",
    "minecraft:bamboo_raft": "minecraft:bamboo_raft",
    "minecraft:bamboo_sapling": "minecraft:bamboo_sapling",
    "minecraft:bamboo_shelf": "minecraft:bamboo_shelf",
    "minecraft:bamboo_sign": "minecraft:bamboo_sign",
    "minecraft:bamboo_slab": "minecraft:bamboo_slab",
    "minecraft:bamboo_stairs": "minecraft:bamboo_stairs",
    "minecraft:bamboo_trapdoor": "minecraft:bamboo_trapdoor",
    "minecraft:bamboo_wall_hanging_sign": "minecraft:bamboo_wall_hanging_sign",
    "minecraft:bamboo_wall_sign": "minecraft:bamboo_wall_sign",
    "minecraft:barrel": "minecraft:barrel",
    "minecraft:barrier": "minecraft:barrier",
    "minecraft:basalt": "minecraft:basalt",
    "minecraft:bat": "minecraft:bat",
    "minecraft:beacon": "minecraft:beacon",
    "minecraft:bedrock": "minecraft:bedrock",
    "minecraft:bee": "minecraft:bee",
    "minecraft:bee_nest": "minecraft:bee_nest",
    "minecraft:beef": "minecraft:beef",
    "minecraft:beehive": "minecraft:beehive",
    "minecraft:beetroot": "minecraft:beetroot",
    "minecraft:beetroot_seeds": "minecraft:beetroot_seeds",
    "minecraft:beetroot_soup": "minecraft:beetroot_soup",
    "minecraft:beetroots": "minecraft:beetroots",
    "minecraft:bell": "minecraft:bell",
    "minecraft:big_dripleaf": "minecraft:big_dripleaf",
    "minecraft:big_dripleaf_stem": "minecraft:big_dripleaf_stem",
    "minecraft:birch_boat": "minecraft:birch_boat",
    "minecraft:birch_button": "minecraft:birch_button",
    "minecraft:birch_chest_boat": "minecraft:birch_chest_boat",
    "minecraft:birch_door": "minecraft:birch_door",
    "minecraft:birch_fence": "minecraft:birch_fence",
    "minecraft:birch_fence_gate": "minecraft:birch_fence_gate",
    "minecraft:birch_hanging_sign": "minecraft:birch_hanging_sign",
    "minecraft:birch_leaves": "minecraft:birch_leaves",
    "minecraft:birch_log": "minecraft:birch_log",
    "minecraft:birch_planks": "minecraft:birch_planks",
    "minecraft:birch_pressure_plate": "minecraft:birch_pressure_plate",
    "minecraft:birch_sapling": "minecraft:birch_sapling",
    "minecraft:birch_shelf": "minecraft:birch_shelf",
    "minecraft:birch_sign": "minecraft:birch_sign",
    "minecraft:birch_slab": "minecraft:birch_slab",
    "minecraft:birch_stairs": "minecraft:birch_stairs",
    "minecraft:birch_trapdoor": "minecraft:birch_trapdoor",
    "minecraft:birch_wall_hanging_sign": "minecraft:birch_wall_hanging_sign",
    "minecraft:birch_wall_sign": "minecraft:birch_wall_sign",
    "minecraft:birch_wood": "minecraft:birch_wood",
    "minecraft:black_banner": "minecraft:black_banner",
    "minecraft:black_bed": "minecraft:black_bed",
    "minecraft:black_bundle": "minecraft:black_bundle",
    "minecraft:black_candle": "minecraft:black_candle",
    "minecraft:black_candle_cake": "minecraft:black_candle_cake",
    "minecraft:black_carpet": "minecraft:black_carpet",
    "minecraft:black_concrete": "minecraft:black_concrete",
    "minecraft:black_concrete_powder": "minecraft:black_concrete_powder",
    "minecraft:black_dye": "minecraft:black_dye",
    "minecraft:black_glazed_terracotta": "minecraft:black_glazed_terracotta",
    "minecraft:black_harness": "minecraft:black_harness",
    "minecraft:black_shulker_box": "minecraft:black_shulker_box",
    "minecraft:black_stained_glass": "minecraft:black_stained_glass",
    "minecraft:black_stained_glass_pane": "minecraft:black_stained_glass_pane",
    "minecraft:black_terracotta": "minecraft:black_terracotta",
    "minecraft:black_wool": "minecraft:black_wool",
    "minecraft:blackstone": "minecraft:blackstone",
    "minecraft:blackstone_slab": "minecraft:blackstone_slab",
    "minecraft:blackstone_stairs": "minecraft:blackstone_stairs",
    "minecraft:blackstone_wall": "minecraft:blackstone_wall",
    "minecraft:blade_pottery_sherd": "minecraft:blade_pottery_sherd",
    "minecraft:blast_furnace": "minecraft:blast_furnace",
    "minecraft:blaze": "minecraft:blaze",
    "minecraft:blaze_powder": "minecraft:blaze_powder",
    "minecraft:blaze_rod": "minecraft:blaze_rod",
    "minecraft:block_display": "minecraft:block_display",
    "minecraft:blue_banner": "minecraft:blue_banner",
    "minecraft:blue_bed": "minecraft:blue_bed",
    "minecraft:blue_bundle": "minecraft:blue_bundle",
    "minecraft:blue_candle": "minecraft:blue_candle",
    "minecraft:blue_candle_cake": "minecraft:blue_candle_cake",
    "minecraft:blue_carpet": "minecraft:blue_carpet",
    "minecraft:blue_concrete": "minecraft:blue_concrete",
    "minecraft:blue_concrete_powder": "minecraft:blue_concrete_powder",
    "minecraft:blue_dye": "minecraft:blue_dye",
    "minecraft:blue_egg": "minecraft:blue_egg",
    "minecraft:blue_glazed_terracotta": "minecraft:blue_glazed_terracotta",
    "minecraft:blue_harness": "minecraft:blue_harness",
    "minecraft:blue_ice": "minecraft:blue_ice",
    "minecraft:blue_orchid": "minecraft:blue_orchid",
    "minecraft:blue_shulker_box": "minecraft:blue_shulker_box",
    "minecraft:blue_stained_glass": "minecraft:blue_stained_glass",
    "minecraft:blue_stained_glass_pane": "minecraft:blue_stained_glass_pane",
    "minecraft:blue_terracotta": "minecraft:blue_terracotta",
    "minecraft:blue_wool": "minecraft:blue_wool",
    "minecraft:boat": "minecraft:boat",
    "minecraft:bogged": "minecraft:bogged",
    "minecraft:bolt_armor_trim_smithing_template.new": "minecraft:bolt_armor_trim_smithing_template.new",
    "minecraft:bone": "minecraft:bone",
    "minecraft:bone_block": "minecraft:bone_block",
    "minecraft:bone_meal": "minecraft:bone_meal",
    "minecraft:book": "minecraft:book",
    "minecraft:bookshelf": "minecraft:bookshelf",
    "minecraft:bordure_indented_banner_pattern": "minecraft:bordure_indented_banner_pattern",
    "minecraft:bow": "minecraft:bow",
    "minecraft:bowl": "minecraft:bowl",
    "minecraft:brain_coral": "minecraft:brain_coral",
    "minecraft:brain_coral_block": "minecraft:brain_coral_block",
    "minecraft:brain_coral_fan": "minecraft:brain_coral_fan",
    "minecraft:brain_coral_wall_fan": "minecraft:brain_coral_wall_fan",
    "minecraft:bread": "minecraft:bread",
    "minecraft:breeze": "minecraft:breeze",
    "minecraft:breeze_rod": "minecraft:breeze_rod",
    "minecraft:breeze_wind_charge": "minecraft:breeze_wind_charge",
    "minecraft:brewer_pottery_sherd": "minecraft:brewer_pottery_sherd",
    "minecraft:brewing_stand": "minecraft:brewing_stand",
    "minecraft:brick": "minecraft:brick",
    "minecraft:brick_slab": "minecraft:brick_slab",
    "minecraft:brick_stairs": "minecraft:brick_stairs",
    "minecraft:brick_wall": "minecraft:brick_wall",
    "minecraft:bricks": "minecraft:bricks",
    "minecraft:brown_banner": "minecraft:brown_banner",
    "minecraft:brown_bed": "minecraft:brown_bed",
    "minecraft:brown_bundle": "minecraft:brown_bundle",
    "minecraft:brown_candle": "minecraft:brown_candle",
    "minecraft:brown_candle_cake": "minecraft:brown_candle_cake",
    "minecraft:brown_carpet": "minecraft:brown_carpet",
    "minecraft:brown_concrete": "minecraft:brown_concrete",
    "minecraft:brown_concrete_powder": "minecraft:brown_concrete_powder",
    "minecraft:brown_dye": "minecraft:brown_dye",
    "minecraft:brown_egg": "minecraft:brown_egg",
    "minecraft:brown_glazed_terracotta": "minecraft:brown_glazed_terracotta",
    "minecraft:brown_harness": "minecraft:brown_harness",
    "minecraft:brown_mushroom": "minecraft:brown_mushroom",
    "minecraft:brown_mushroom_block": "minecraft:brown_mushroom_block",
    "minecraft:brown_shulker_box": "minecraft:brown_shulker_box",
    "minecraft:brown_stained_glass": "minecraft:brown_stained_glass",
    "minecraft:brown_stained_glass_pane": "minecraft:brown_stained_glass_pane",
    "minecraft:brown_terracotta": "minecraft:brown_terracotta",
    "minecraft:brown_wool": "minecraft:brown_wool",
    "minecraft:brush": "minecraft:brush",
    "minecraft:bubble_column": "minecraft:bubble_column",
    "minecraft:bubble_coral": "minecraft:bubble_coral",
    "minecraft:bubble_coral_block": "minecraft:bubble_coral_block",
    "minecraft:bubble_coral_fan": "minecraft:bubble_coral_fan",
    "minecraft:bubble_coral_wall_fan": "minecraft:bubble_coral_wall_fan",
    "minecraft:bucket": "minecraft:bucket",
    "minecraft:budding_amethyst": "minecraft:budding_amethyst",
    "minecraft:bundle": "minecraft:bundle",
    "minecraft:burn_pottery_sherd": "minecraft:burn_pottery_sherd",
    "minecraft:bush": "minecraft:bush",
    "minecraft:cactus": "minecraft:cactus",
    "minecraft:cactus_flower": "minecraft:cactus_flower",
    "minecraft:cake": "minecraft:cake",
    "minecraft:calcite": "minecraft:calcite",
    "minecraft:calibrated_sculk_sensor": "minecraft:calibrated_sculk_sensor",
    "minecraft:camel": "minecraft:camel",
    "minecraft:campfire": "minecraft:campfire",
    "minecraft:candle": "minecraft:candle",
    "minecraft:candle_cake": "minecraft:candle_cake",
    "minecraft:carrot": "minecraft:carrot",
    "minecraft:carrot_on_a_stick": "minecraft:carrot_on_a_stick",
    "minecraft:carrots": "minecraft:carrots",
    "minecraft:cartography_table": "minecraft:cartography_table",
    "minecraft:carved_pumpkin": "minecraft:carved_pumpkin",
    "minecraft:cat": "minecraft:cat",
    "minecraft:cauldron": "minecraft:cauldron",
    "minecraft:cave_air": "minecraft:cave_air",
    "minecraft:cave_spider": "minecraft:cave_spider",
    "minecraft:cave_vines": "minecraft:cave_vines",
    "minecraft:cave_vines_plant": "minecraft:cave_vines_plant",
    "minecraft:chain": "minecraft:chain",
    "minecraft:chain_command_block": "minecraft:chain_command_block",
    "minecraft:chainmail_boots": "minecraft:chainmail_boots",
    "minecraft:chainmail_chestplate": "minecraft:chainmail_chestplate",
    "minecraft:chainmail_helmet": "minecraft:chainmail_helmet",
    "minecraft:chainmail_leggings": "minecraft:chainmail_leggings",
    "minecraft:charcoal": "minecraft:charcoal",
    "minecraft:cherry_boat": "minecraft:cherry_boat",
    "minecraft:cherry_button": "minecraft:cherry_button",
    "minecraft:cherry_chest_boat": "minecraft:cherry_chest_boat",
    "minecraft:cherry_door": "minecraft:cherry_door",
    "minecraft:cherry_fence": "minecraft:cherry_fence",
    "minecraft:cherry_fence_gate": "minecraft:cherry_fence_gate",
    "minecraft:cherry_hanging_sign": "minecraft:cherry_hanging_sign",
    "minecraft:cherry_leaves": "minecraft:cherry_leaves",
    "minecraft:cherry_log": "minecraft:cherry_log",
    "minecraft:cherry_planks": "minecraft:cherry_planks",
    "minecraft:cherry_pressure_plate": "minecraft:cherry_pressure_plate",
    "minecraft:cherry_sapling": "minecraft:cherry_sapling",
    "minecraft:cherry_shelf": "minecraft:cherry_shelf",
    "minecraft:cherry_sign": "minecraft:cherry_sign",
    "minecraft:cherry_slab": "minecraft:cherry_slab",
    "minecraft:cherry_stairs": "minecraft:cherry_stairs",
    "minecraft:cherry_trapdoor": "minecraft:cherry_trapdoor",
    "minecraft:cherry_wall_hanging_sign": "minecraft:cherry_wall_hanging_sign",
    "minecraft:cherry_wall_sign": "minecraft:cherry_wall_sign",
    "minecraft:cherry_wood": "minecraft:cherry_wood",
    "minecraft:chest": "minecraft:chest",
    "minecraft:chest_boat": "minecraft:chest_boat",
    "minecraft:chest_minecart": "minecraft:chest_minecart",
    "minecraft:chicken": "minecraft:chicken",
    "minecraft:chipped_anvil": "minecraft:chipped_anvil",
    "minecraft:chiseled_bookshelf": "minecraft:chiseled_bookshelf",
    "minecraft:chiseled_copper": "minecraft:chiseled_copper",
    "minecraft:chiseled_deepslate": "minecraft:chiseled_deepslate",
    "minecraft:chiseled_nether_bricks": "minecraft:chiseled_nether_bricks",
    "minecraft:chiseled_polished_blackstone": "minecraft:chiseled_polished_blackstone",
    "minecraft:chiseled_quartz_block": "minecraft:chiseled_quartz_block",
    "minecraft:chiseled_red_sandstone": "minecraft:chiseled_red_sandstone",
    "minecraft:chiseled_resin_bricks": "minecraft:chiseled_resin_bricks",
    "minecraft:chiseled_sandstone": "minecraft:chiseled_sandstone",
    "minecraft:chiseled_stone_bricks": "minecraft:chiseled_stone_bricks",
    "minecraft:chiseled_tuff": "minecraft:chiseled_tuff",
    "minecraft:chiseled_tuff_bricks": "minecraft:chiseled_tuff_bricks",
    "minecraft:chorus_flower": "minecraft:chorus_flower",
    "minecraft:chorus_fruit": "minecraft:chorus_fruit",
    "minecraft:chorus_plant": "minecraft:chorus_plant",
    "minecraft:clay": "minecraft:clay",
    "minecraft:clay_ball": "minecraft:clay_ball",
    "minecraft:clock": "minecraft:clock",
    "minecraft:closed_eyeblossom": "minecraft:closed_eyeblossom",
    "minecraft:coal": "minecraft:coal",
    "minecraft:coal_block": "minecraft:coal_block",
    "minecraft:coal_ore": "minecraft:coal_ore",
    "minecraft:coarse_dirt": "minecraft:coarse_dirt",
    "minecraft:coast_armor_trim_smithing_template.new": "minecraft:coast_armor_trim_smithing_template.new",
    "minecraft:cobbled_deepslate": "minecraft:cobbled_deepslate",
    "minecraft:cobbled_deepslate_slab": "minecraft:cobbled_deepslate_slab",
    "minecraft:cobbled_deepslate_stairs": "minecraft:cobbled_deepslate_stairs",
    "minecraft:cobbled_deepslate_wall": "minecraft:cobbled_deepslate_wall",
    "minecraft:cobblestone": "minecraft:cobblestone",
    "minecraft:cobblestone_slab": "minecraft:cobblestone_slab",
    "minecraft:cobblestone_stairs": "minecraft:cobblestone_stairs",
    "minecraft:cobblestone_wall": "minecraft:cobblestone_wall",
    "minecraft:cobweb": "minecraft:cobweb",
    "minecraft:cocoa": "minecraft:cocoa",
    "minecraft:cocoa_beans": "minecraft:cocoa_beans",
    "minecraft:cod": "minecraft:cod",
    "minecraft:cod_bucket": "minecraft:cod_bucket",
    "minecraft:command_block": "minecraft:command_block",
    "minecraft:command_block_minecart": "minecraft:command_block_minecart",
    "minecraft:comparator": "minecraft:comparator",
    "minecraft:compass": "minecraft:compass",
    "minecraft:composter": "minecraft:composter",
    "minecraft:conduit": "minecraft:conduit",
    "minecraft:cooked_beef": "minecraft:cooked_beef",
    "minecraft:cooked_chicken": "minecraft:cooked_chicken",
    "minecraft:cooked_cod": "minecraft:cooked_cod",
    "minecraft:cooked_mutton": "minecraft:cooked_mutton",
    "minecraft:cooked_porkchop": "minecraft:cooked_porkchop",
    "minecraft:cooked_rabbit": "minecraft:cooked_rabbit",
    "minecraft:cooked_salmon": "minecraft:cooked_salmon",
    "minecraft:cookie": "minecraft:cookie",
    "minecraft:copper_axe": "minecraft:copper_axe",
    "minecraft:copper_block": "minecraft:copper_block",
    "minecraft:copper_boots": "minecraft:copper_boots",
    "minecraft:copper_bulb": "minecraft:copper_bulb",
    "minecraft:copper_chest": "minecraft:copper_chest",
    "minecraft:copper_chestplate": "minecraft:copper_chestplate",
    "minecraft:copper_door": "minecraft:copper_door",
    "minecraft:copper_grate": "minecraft:copper_grate",
    "minecraft:copper_helmet": "minecraft:copper_helmet",
    "minecraft:copper_hoe": "minecraft:copper_hoe",
    "minecraft:copper_horse_armor": "minecraft:copper_horse_armor",
    "minecraft:copper_ingot": "minecraft:copper_ingot",
    "minecraft:copper_leggings": "minecraft:copper_leggings",
    "minecraft:copper_nugget": "minecraft:copper_nugget",
    "minecraft:copper_ore": "minecraft:copper_ore",
    "minecraft:copper_pickaxe": "minecraft:copper_pickaxe",
    "minecraft:copper_shovel": "minecraft:copper_shovel",
    "minecraft:copper_sword": "minecraft:copper_sword",
    "minecraft:copper_trapdoor": "minecraft:copper_trapdoor",
    "minecraft:cornflower": "minecraft:cornflower",
    "minecraft:cow": "minecraft:cow",
    "minecraft:cracked_deepslate_bricks": "minecraft:cracked_deepslate_bricks",
    "minecraft:cracked_deepslate_tiles": "minecraft:cracked_deepslate_tiles",
    "minecraft:cracked_nether_bricks": "minecraft:cracked_nether_bricks",
    "minecraft:cracked_polished_blackstone_bricks": "minecraft:cracked_polished_blackstone_bricks",
    "minecraft:cracked_stone_bricks": "minecraft:cracked_stone_bricks",
    "minecraft:crafter": "minecraft:crafter",
    "minecraft:crafting_table": "minecraft:crafting_table",
    "minecraft:creaking": "minecraft:creaking",
    "minecraft:creaking_heart": "minecraft:creaking_heart",
    "minecraft:creaking_transient": "minecraft:creaking_transient",
    "minecraft:creeper": "minecraft:creeper",
    "minecraft:creeper_banner_pattern": "minecraft:creeper_banner_pattern",
    "minecraft:creeper_head": "minecraft:creeper_head",
    "minecraft:creeper_wall_head": "minecraft:creeper_wall_head",
    "minecraft:crimson_button": "minecraft:crimson_button",
    "minecraft:crimson_door": "minecraft:crimson_door",
    "minecraft:crimson_fence": "minecraft:crimson_fence",
    "minecraft:crimson_fence_gate": "minecraft:crimson_fence_gate",
    "minecraft:crimson_fungus": "minecraft:crimson_fungus",
    "minecraft:crimson_hanging_sign": "minecraft:crimson_hanging_sign",
    "minecraft:crimson_hyphae": "minecraft:crimson_hyphae",
    "minecraft:crimson_nylium": "minecraft:crimson_nylium",
    "minecraft:crimson_planks": "minecraft:crimson_planks",
    "minecraft:crimson_pressure_plate": "minecraft:crimson_pressure_plate",
    "minecraft:crimson_roots": "minecraft:crimson_roots",
    "minecraft:crimson_shelf": "minecraft:crimson_shelf",
    "minecraft:crimson_sign": "minecraft:crimson_sign",
    "minecraft:crimson_slab": "minecraft:crimson_slab",
    "minecraft:crimson_stairs": "minecraft:crimson_stairs",
    "minecraft:crimson_stem": "minecraft:crimson_stem",
    "minecraft:crimson_trapdoor": "minecraft:crimson_trapdoor",
    "minecraft:crimson_wall_hanging_sign": "minecraft:crimson_wall_hanging_sign",
    "minecraft:crimson_wall_sign": "minecraft:crimson_wall_sign",
    "minecraft:crossbow": "minecraft:crossbow",
    "minecraft:crying_obsidian": "minecraft:crying_obsidian",
    "minecraft:cut_copper": "minecraft:cut_copper",
    "minecraft:cut_copper_slab": "minecraft:cut_copper_slab",
    "minecraft:cut_copper_stairs": "minecraft:cut_copper_stairs",
    "minecraft:cut_red_sandstone": "minecraft:cut_red_sandstone",
    "minecraft:cut_red_sandstone_slab": "minecraft:cut_red_sandstone_slab",
    "minecraft:cut_sandstone": "minecraft:cut_sandstone",
    "minecraft:cut_sandstone_slab": "minecraft:cut_sandstone_slab",
    "minecraft:cyan_banner": "minecraft:cyan_banner",
    "minecraft:cyan_bed": "minecraft:cyan_bed",
    "minecraft:cyan_bundle": "minecraft:cyan_bundle",
    "minecraft:cyan_candle": "minecraft:cyan_candle",
    "minecraft:cyan_candle_cake": "minecraft:cyan_candle_cake",
    "minecraft:cyan_carpet": "minecraft:cyan_carpet",
    "minecraft:cyan_concrete": "minecraft:cyan_concrete",
    "minecraft:cyan_concrete_powder": "minecraft:cyan_concrete_powder",
    "minecraft:cyan_dye": "minecraft:cyan_dye",
    "minecraft:cyan_glazed_terracotta": "minecraft:cyan_glazed_terracotta",
    "minecraft:cyan_harness": "minecraft:cyan_harness",
    "minecraft:cyan_shulker_box": "minecraft:cyan_shulker_box",
    "minecraft:cyan_stained_glass": "minecraft:cyan_stained_glass",
    "minecraft:cyan_stained_glass_pane": "minecraft:cyan_stained_glass_pane",
    "minecraft:cyan_terracotta": "minecraft:cyan_terracotta",
    "minecraft:cyan_wool": "minecraft:cyan_wool",
    "minecraft:damaged_anvil": "minecraft:damaged_anvil",
    "minecraft:dandelion": "minecraft:dandelion",
    "minecraft:danger_pottery_sherd": "minecraft:danger_pottery_sherd",
    "minecraft:dark_oak_boat": "minecraft:dark_oak_boat",
    "minecraft:dark_oak_button": "minecraft:dark_oak_button",
    "minecraft:dark_oak_chest_boat": "minecraft:dark_oak_chest_boat",
    "minecraft:dark_oak_door": "minecraft:dark_oak_door",
    "minecraft:dark_oak_fence": "minecraft:dark_oak_fence",
    "minecraft:dark_oak_fence_gate": "minecraft:dark_oak_fence_gate",
    "minecraft:dark_oak_hanging_sign": "minecraft:dark_oak_hanging_sign",
    "minecraft:dark_oak_leaves": "minecraft:dark_oak_leaves",
    "minecraft:dark_oak_log": "minecraft:dark_oak_log",
    "minecraft:dark_oak_planks": "minecraft:dark_oak_planks",
    "minecraft:dark_oak_pressure_plate": "minecraft:dark_oak_pressure_plate",
    "minecraft:dark_oak_sapling": "minecraft:dark_oak_sapling",
    "minecraft:dark_oak_shelf": "minecraft:dark_oak_shelf",
    "minecraft:dark_oak_sign": "minecraft:dark_oak_sign",
    "minecraft:dark_oak_slab": "minecraft:dark_oak_slab",
    "minecraft:dark_oak_stairs": "minecraft:dark_oak_stairs",
    "minecraft:dark_oak_trapdoor": "minecraft:dark_oak_trapdoor",
    "minecraft:dark_oak_wall_hanging_sign": "minecraft:dark_oak_wall_hanging_sign",
    "minecraft:dark_oak_wall_sign": "minecraft:dark_oak_wall_sign",
    "minecraft:dark_oak_wood": "minecraft:dark_oak_wood",
    "minecraft:dark_prismarine": "minecraft:dark_prismarine",
    "minecraft:dark_prismarine_slab": "minecraft:dark_prismarine_slab",
    "minecraft:dark_prismarine_stairs": "minecraft:dark_prismarine_stairs",
    "minecraft:daylight_detector": "minecraft:daylight_detector",
    "minecraft:dead_brain_coral": "minecraft:dead_brain_coral",
    "minecraft:dead_brain_coral_block": "minecraft:dead_brain_coral_block",
    "minecraft:dead_brain_coral_fan": "minecraft:dead_brain_coral_fan",
    "minecraft:dead_brain_coral_wall_fan": "minecraft:dead_brain_coral_wall_fan",
    "minecraft:dead_bubble_coral": "minecraft:dead_bubble_coral",
    "minecraft:dead_bubble_coral_block": "minecraft:dead_bubble_coral_block",
    "minecraft:dead_bubble_coral_fan": "minecraft:dead_bubble_coral_fan",
    "minecraft:dead_bubble_coral_wall_fan": "minecraft:dead_bubble_coral_wall_fan",
    "minecraft:dead_bush": "minecraft:dead_bush",
    "minecraft:dead_fire_coral": "minecraft:dead_fire_coral",
    "minecraft:dead_fire_coral_block": "minecraft:dead_fire_coral_block",
    "minecraft:dead_fire_coral_fan": "minecraft:dead_fire_coral_fan",
    "minecraft:dead_fire_coral_wall_fan": "minecraft:dead_fire_coral_wall_fan",
    "minecraft:dead_horn_coral": "minecraft:dead_horn_coral",
    "minecraft:dead_horn_coral_block": "minecraft:dead_horn_coral_block",
    "minecraft:dead_horn_coral_fan": "minecraft:dead_horn_coral_fan",
    "minecraft:dead_horn_coral_wall_fan": "minecraft:dead_horn_coral_wall_fan",
    "minecraft:dead_tube_coral": "minecraft:dead_tube_coral",
    "minecraft:dead_tube_coral_block": "minecraft:dead_tube_coral_block",
    "minecraft:dead_tube_coral_fan": "minecraft:dead_tube_coral_fan",
    "minecraft:dead_tube_coral_wall_fan": "minecraft:dead_tube_coral_wall_fan",
    "minecraft:debug_stick": "minecraft:debug_stick",
    "minecraft:decorated_pot": "minecraft:decorated_pot",
    "minecraft:deepslate": "minecraft:deepslate",
    "minecraft:deepslate_brick_slab": "minecraft:deepslate_brick_slab",
    "minecraft:deepslate_brick_stairs": "minecraft:deepslate_brick_stairs",
    "minecraft:deepslate_brick_wall": "minecraft:deepslate_brick_wall",
    "minecraft:deepslate_bricks": "minecraft:deepslate_bricks",
    "minecraft:deepslate_coal_ore": "minecraft:deepslate_coal_ore",
    "minecraft:deepslate_copper_ore": "minecraft:deepslate_copper_ore",
    "minecraft:deepslate_diamond_ore": "minecraft:deepslate_diamond_ore",
    "minecraft:deepslate_emerald_ore": "minecraft:deepslate_emerald_ore",
    "minecraft:deepslate_gold_ore": "minecraft:deepslate_gold_ore",
    "minecraft:deepslate_iron_ore": "minecraft:deepslate_iron_ore",
    "minecraft:deepslate_lapis_ore": "minecraft:deepslate_lapis_ore",
    "minecraft:deepslate_redstone_ore": "minecraft:deepslate_redstone_ore",
    "minecraft:deepslate_tile_slab": "minecraft:deepslate_tile_slab",
    "minecraft:deepslate_tile_stairs": "minecraft:deepslate_tile_stairs",
    "minecraft:deepslate_tile_wall": "minecraft:deepslate_tile_wall",
    "minecraft:deepslate_tiles": "minecraft:deepslate_tiles",
    "minecraft:detector_rail": "minecraft:detector_rail",
    "minecraft:diamond": "minecraft:diamond",
    "minecraft:diamond_axe": "minecraft:diamond_axe",
    "minecraft:diamond_block": "minecraft:diamond_block",
    "minecraft:diamond_boots": "minecraft:diamond_boots",
    "minecraft:diamond_chestplate": "minecraft:diamond_chestplate",
    "minecraft:diamond_helmet": "minecraft:diamond_helmet",
    "minecraft:diamond_hoe": "minecraft:diamond_hoe",
    "minecraft:diamond_horse_armor": "minecraft:diamond_horse_armor",
    "minecraft:diamond_leggings": "minecraft:diamond_leggings",
    "minecraft:diamond_ore": "minecraft:diamond_ore",
    "minecraft:diamond_pickaxe": "minecraft:diamond_pickaxe",
    "minecraft:diamond_shovel": "minecraft:diamond_shovel",
    "minecraft:diamond_sword": "minecraft:diamond_sword",
    "minecraft:diorite": "minecraft:diorite",
    "minecraft:diorite_slab": "minecraft:diorite_slab",
    "minecraft:diorite_stairs": "minecraft:diorite_stairs",
    "minecraft:diorite_wall": "minecraft:diorite_wall",
    "minecraft:dirt": "minecraft:dirt",
    "minecraft:dirt_path": "minecraft:dirt_path",
    "minecraft:disc_fragment_5": "minecraft:disc_fragment_5",
    "minecraft:dispenser": "minecraft:dispenser",
    "minecraft:dolphin": "minecraft:dolphin",
    "minecraft:donkey": "minecraft:donkey",
    "minecraft:dragon_breath": "minecraft:dragon_breath",
    "minecraft:dragon_egg": "minecraft:dragon_egg",
    "minecraft:dragon_fireball": "minecraft:dragon_fireball",
    "minecraft:dragon_head": "minecraft:dragon_head",
    "minecraft:dragon_wall_head": "minecraft:dragon_wall_head",
    "minecraft:dried_ghast": "minecraft:dried_ghast",
    "minecraft:dried_kelp": "minecraft:dried_kelp",
    "minecraft:dried_kelp_block": "minecraft:dried_kelp_block",
    "minecraft:dripstone_block": "minecraft:dripstone_block",
    "minecraft:dropper": "minecraft:dropper",
    "minecraft:drowned": "minecraft:drowned",
    "minecraft:dune_armor_trim_smithing_template.new": "minecraft:dune_armor_trim_smithing_template.new",
    "minecraft:echo_shard": "minecraft:echo_shard",
    "minecraft:egg": "minecraft:egg",
    "minecraft:elder_guardian": "minecraft:elder_guardian",
    "minecraft:elytra": "minecraft:elytra",
    "minecraft:emerald": "minecraft:emerald",
    "minecraft:emerald_block": "minecraft:emerald_block",
    "minecraft:emerald_ore": "minecraft:emerald_ore",
    "minecraft:enchanted_book": "minecraft:enchanted_book",
    "minecraft:enchanted_golden_apple": "minecraft:enchanted_golden_apple",
    "minecraft:enchanting_table": "minecraft:enchanting_table",
    "minecraft:end_crystal": "minecraft:end_crystal",
    "minecraft:end_gateway": "minecraft:end_gateway",
    "minecraft:end_portal": "minecraft:end_portal",
    "minecraft:end_portal_frame": "minecraft:end_portal_frame",
    "minecraft:end_rod": "minecraft:end_rod",
    "minecraft:end_stone": "minecraft:end_stone",
    "minecraft:end_stone_brick_slab": "minecraft:end_stone_brick_slab",
    "minecraft:end_stone_brick_stairs": "minecraft:end_stone_brick_stairs",
    "minecraft:end_stone_brick_wall": "minecraft:end_stone_brick_wall",
    "minecraft:end_stone_bricks": "minecraft:end_stone_bricks",
    "minecraft:ender_chest": "minecraft:ender_chest",
    "minecraft:ender_dragon": "minecraft:ender_dragon",
    "minecraft:ender_eye": "minecraft:ender_eye",
    "minecraft:ender_pearl": "minecraft:ender_pearl",
    "minecraft:enderman": "minecraft:enderman",
    "minecraft:endermite": "minecraft:endermite",
    "minecraft:evoker": "minecraft:evoker",
    "minecraft:evoker_fangs": "minecraft:evoker_fangs",
    "minecraft:experience_bottle": "minecraft:experience_bottle",
    "minecraft:experience_orb": "minecraft:experience_orb",
    "minecraft:explorer_pottery_sherd": "minecraft:explorer_pottery_sherd",
    "minecraft:exposed_chiseled_copper": "minecraft:exposed_chiseled_copper",
    "minecraft:exposed_copper": "minecraft:exposed_copper",
    "minecraft:exposed_copper_bulb": "minecraft:exposed_copper_bulb",
    "minecraft:exposed_copper_chest": "minecraft:exposed_copper_chest",
    "minecraft:exposed_copper_door": "minecraft:exposed_copper_door",
    "minecraft:exposed_copper_grate": "minecraft:exposed_copper_grate",
    "minecraft:exposed_copper_trapdoor": "minecraft:exposed_copper_trapdoor",
    "minecraft:exposed_cut_copper": "minecraft:exposed_cut_copper",
    "minecraft:exposed_cut_copper_slab": "minecraft:exposed_cut_copper_slab",
    "minecraft:exposed_cut_copper_stairs": "minecraft:exposed_cut_copper_stairs",
    "minecraft:eye_armor_trim_smithing_template.new": "minecraft:eye_armor_trim_smithing_template.new",
    "minecraft:eye_of_ender": "minecraft:eye_of_ender",
    "minecraft:falling_block": "minecraft:falling_block",
    "minecraft:falling_block_type": "minecraft:falling_block_type",
    "minecraft:farmland": "minecraft:farmland",
    "minecraft:feather": "minecraft:feather",
    "minecraft:fermented_spider_eye": "minecraft:fermented_spider_eye",
    "minecraft:fern": "minecraft:fern",
    "minecraft:field_masoned_banner_pattern": "minecraft:field_masoned_banner_pattern",
    "minecraft:filled_map": "minecraft:filled_map",
    "minecraft:fire": "minecraft:fire",
    "minecraft:fire_charge": "minecraft:fire_charge",
    "minecraft:fire_coral": "minecraft:fire_coral",
    "minecraft:fire_coral_block": "minecraft:fire_coral_block",
    "minecraft:fire_coral_fan": "minecraft:fire_coral_fan",
    "minecraft:fire_coral_wall_fan": "minecraft:fire_coral_wall_fan",
    "minecraft:fireball": "minecraft:fireball",
    "minecraft:firefly_bush": "minecraft:firefly_bush",
    "minecraft:firework_rocket": "minecraft:firework_rocket",
    "minecraft:firework_star": "minecraft:firework_star",
    "minecraft:fishing_bobber": "minecraft:fishing_bobber",
    "minecraft:fishing_rod": "minecraft:fishing_rod",
    "minecraft:fletching_table": "minecraft:fletching_table",
    "minecraft:flint": "minecraft:flint",
    "minecraft:flint_and_steel": "minecraft:flint_and_steel",
    "minecraft:flow_armor_trim_smithing_template.new": "minecraft:flow_armor_trim_smithing_template.new",
    "minecraft:flow_banner_pattern": "minecraft:flow_banner_pattern",
    "minecraft:flow_pottery_sherd": "minecraft:flow_pottery_sherd",
    "minecraft:flower_banner_pattern": "minecraft:flower_banner_pattern",
    "minecraft:flower_pot": "minecraft:flower_pot",
    "minecraft:flowering_azalea": "minecraft:flowering_azalea",
    "minecraft:flowering_azalea_leaves": "minecraft:flowering_azalea_leaves",
    "minecraft:fox": "minecraft:fox",
    "minecraft:friend_pottery_sherd": "minecraft:friend_pottery_sherd",
    "minecraft:frog": "minecraft:frog",
    "minecraft:frogspawn": "minecraft:frogspawn",
    "minecraft:frosted_ice": "minecraft:frosted_ice",
    "minecraft:furnace": "minecraft:furnace",
    "minecraft:furnace_minecart": "minecraft:furnace_minecart",
    "minecraft:ghast": "minecraft:ghast",
    "minecraft:ghast_tear": "minecraft:ghast_tear",
    "minecraft:giant": "minecraft:giant",
    "minecraft:gilded_blackstone": "minecraft:gilded_blackstone",
    "minecraft:glass": "minecraft:glass",
    "minecraft:glass_bottle": "minecraft:glass_bottle",
    "minecraft:glass_pane": "minecraft:glass_pane",
    "minecraft:glistering_melon_slice": "minecraft:glistering_melon_slice",
    "minecraft:globe_banner_pattern": "minecraft:globe_banner_pattern",
    "minecraft:glow_berries": "minecraft:glow_berries",
    "minecraft:glow_ink_sac": "minecraft:glow_ink_sac",
    "minecraft:glow_item_frame": "minecraft:glow_item_frame",
    "minecraft:glow_lichen": "minecraft:glow_lichen",
    "minecraft:glow_squid": "minecraft:glow_squid",
    "minecraft:glowstone": "minecraft:glowstone",
    "minecraft:glowstone_dust": "minecraft:glowstone_dust",
    "minecraft:goat": "minecraft:goat",
    "minecraft:goat_horn": "minecraft:goat_horn",
    "minecraft:gold_block": "minecraft:gold_block",
    "minecraft:gold_ingot": "minecraft:gold_ingot",
    "minecraft:gold_nugget": "minecraft:gold_nugget",
    "minecraft:gold_ore": "minecraft:gold_ore",
    "minecraft:golden_apple": "minecraft:golden_apple",
    "minecraft:golden_axe": "minecraft:golden_axe",
    "minecraft:golden_boots": "minecraft:golden_boots",
    "minecraft:golden_carrot": "minecraft:golden_carrot",
    "minecraft:golden_chestplate": "minecraft:golden_chestplate",
    "minecraft:golden_helmet": "minecraft:golden_helmet",
    "minecraft:golden_hoe": "minecraft:golden_hoe",
    "minecraft:golden_horse_armor": "minecraft:golden_horse_armor",
    "minecraft:golden_leggings": "minecraft:golden_leggings",
    "minecraft:golden_pickaxe": "minecraft:golden_pickaxe",
    "minecraft:golden_shovel": "minecraft:golden_shovel",
    "minecraft:golden_sword": "minecraft:golden_sword",
    "minecraft:granite": "minecraft:granite",
    "minecraft:granite_slab": "minecraft:granite_slab",
    "minecraft:granite_stairs": "minecraft:granite_stairs",
    "minecraft:granite_wall": "minecraft:granite_wall",
    "minecraft:grass": "minecraft:grass",
    "minecraft:grass_block": "minecraft:grass_block",
    "minecraft:gravel": "minecraft:gravel",
    "minecraft:gray_banner": "minecraft:gray_banner",
    "minecraft:gray_bed": "minecraft:gray_bed",
    "minecraft:gray_bundle": "minecraft:gray_bundle",
    "minecraft:gray_candle": "minecraft:gray_candle",
    "minecraft:gray_candle_cake": "minecraft:gray_candle_cake",
    "minecraft:gray_carpet": "minecraft:gray_carpet",
    "minecraft:gray_concrete": "minecraft:gray_concrete",
    "minecraft:gray_concrete_powder": "minecraft:gray_concrete_powder",
    "minecraft:gray_dye": "minecraft:gray_dye",
    "minecraft:gray_glazed_terracotta": "minecraft:gray_glazed_terracotta",
    "minecraft:gray_harness": "minecraft:gray_harness",
    "minecraft:gray_shulker_box": "minecraft:gray_shulker_box",
    "minecraft:gray_stained_glass": "minecraft:gray_stained_glass",
    "minecraft:gray_stained_glass_pane": "minecraft:gray_stained_glass_pane",
    "minecraft:gray_terracotta": "minecraft:gray_terracotta",
    "minecraft:gray_wool": "minecraft:gray_wool",
    "minecraft:green_banner": "minecraft:green_banner",
    "minecraft:green_bed": "minecraft:green_bed",
    "minecraft:green_bundle": "minecraft:green_bundle",
    "minecraft:green_candle": "minecraft:green_candle",
    "minecraft:green_candle_cake": "minecraft:green_candle_cake",
    "minecraft:green_carpet": "minecraft:green_carpet",
    "minecraft:green_concrete": "minecraft:green_concrete",
    "minecraft:green_concrete_powder": "minecraft:green_concrete_powder",
    "minecraft:green_dye": "minecraft:green_dye",
    "minecraft:green_glazed_terracotta": "minecraft:green_glazed_terracotta",
    "minecraft:green_harness": "minecraft:green_harness",
    "minecraft:green_shulker_box": "minecraft:green_shulker_box",
    "minecraft:green_stained_glass": "minecraft:green_stained_glass",
    "minecraft:green_stained_glass_pane": "minecraft:green_stained_glass_pane",
    "minecraft:green_terracotta": "minecraft:green_terracotta",
    "minecraft:green_wool": "minecraft:green_wool",
    "minecraft:grindstone": "minecraft:grindstone",
    "minecraft:guardian": "minecraft:guardian",
    "minecraft:gunpowder": "minecraft:gunpowder",
    "minecraft:guster_banner_pattern": "minecraft:guster_banner_pattern",
    "minecraft:guster_pottery_sherd": "minecraft:guster_pottery_sherd",
    "minecraft:hanging_roots": "minecraft:hanging_roots",
    "minecraft:happy_ghast": "minecraft:happy_ghast",
    "minecraft:harness": "minecraft:harness",
    "minecraft:hay_block": "minecraft:hay_block",
    "minecraft:heart_of_the_sea": "minecraft:heart_of_the_sea",
    "minecraft:heart_pottery_sherd": "minecraft:heart_pottery_sherd",
    "minecraft:heartbreak_pottery_sherd": "minecraft:heartbreak_pottery_sherd",
    "minecraft:heavy_core": "minecraft:heavy_core",
    "minecraft:heavy_weighted_pressure_plate": "minecraft:heavy_weighted_pressure_plate",
    "minecraft:hoglin": "minecraft:hoglin",
    "minecraft:honey_block": "minecraft:honey_block",
    "minecraft:honey_bottle": "minecraft:honey_bottle",
    "minecraft:honeycomb": "minecraft:honeycomb",
    "minecraft:honeycomb_block": "minecraft:honeycomb_block",
    "minecraft:hopper": "minecraft:hopper",
    "minecraft:hopper_minecart": "minecraft:hopper_minecart",
    "minecraft:horn_coral": "minecraft:horn_coral",
    "minecraft:horn_coral_block": "minecraft:horn_coral_block",
    "minecraft:horn_coral_fan": "minecraft:horn_coral_fan",
    "minecraft:horn_coral_wall_fan": "minecraft:horn_coral_wall_fan",
    "minecraft:horse": "minecraft:horse",
    "minecraft:host_armor_trim_smithing_template.new": "minecraft:host_armor_trim_smithing_template.new",
    "minecraft:howl_pottery_sherd": "minecraft:howl_pottery_sherd",
    "minecraft:husk": "minecraft:husk",
    "minecraft:ice": "minecraft:ice",
    "minecraft:illusioner": "minecraft:illusioner",
    "minecraft:infested_chiseled_stone_bricks": "minecraft:infested_chiseled_stone_bricks",
    "minecraft:infested_cobblestone": "minecraft:infested_cobblestone",
    "minecraft:infested_cracked_stone_bricks": "minecraft:infested_cracked_stone_bricks",
    "minecraft:infested_deepslate": "minecraft:infested_deepslate",
    "minecraft:infested_mossy_stone_bricks": "minecraft:infested_mossy_stone_bricks",
    "minecraft:infested_stone": "minecraft:infested_stone",
    "minecraft:infested_stone_bricks": "minecraft:infested_stone_bricks",
    "minecraft:ink_sac": "minecraft:ink_sac",
    "minecraft:interaction": "minecraft:interaction",
    "minecraft:iron_axe": "minecraft:iron_axe",
    "minecraft:iron_bars": "minecraft:iron_bars",
    "minecraft:iron_block": "minecraft:iron_block",
    "minecraft:iron_boots": "minecraft:iron_boots",
    "minecraft:iron_chestplate": "minecraft:iron_chestplate",
    "minecraft:iron_door": "minecraft:iron_door",
    "minecraft:iron_golem": "minecraft:iron_golem",
    "minecraft:iron_helmet": "minecraft:iron_helmet",
    "minecraft:iron_hoe": "minecraft:iron_hoe",
    "minecraft:iron_horse_armor": "minecraft:iron_horse_armor",
    "minecraft:iron_ingot": "minecraft:iron_ingot",
    "minecraft:iron_leggings": "minecraft:iron_leggings",
    "minecraft:iron_nugget": "minecraft:iron_nugget",
    "minecraft:iron_ore": "minecraft:iron_ore",
    "minecraft:iron_pickaxe": "minecraft:iron_pickaxe",
    "minecraft:iron_shovel": "minecraft:iron_shovel",
    "minecraft:iron_sword": "minecraft:iron_sword",
    "minecraft:iron_trapdoor": "minecraft:iron_trapdoor",
    "minecraft:item": "minecraft:item",
    "minecraft:item_display": "minecraft:item_display",
    "minecraft:item_frame": "minecraft:item_frame",
    "minecraft:jack_o_lantern": "minecraft:jack_o_lantern",
    "minecraft:jigsaw": "minecraft:jigsaw",
    "minecraft:jukebox": "minecraft:jukebox",
    "minecraft:jungle_boat": "minecraft:jungle_boat",
    "minecraft:jungle_button": "minecraft:jungle_button",
    "minecraft:jungle_chest_boat": "minecraft:jungle_chest_boat",
    "minecraft:jungle_door": "minecraft:jungle_door",
    "minecraft:jungle_fence": "minecraft:jungle_fence",
    "minecraft:jungle_fence_gate": "minecraft:jungle_fence_gate",
    "minecraft:jungle_hanging_sign": "minecraft:jungle_hanging_sign",
    "minecraft:jungle_leaves": "minecraft:jungle_leaves",
    "minecraft:jungle_log": "minecraft:jungle_log",
    "minecraft:jungle_planks": "minecraft:jungle_planks",
    "minecraft:jungle_pressure_plate": "minecraft:jungle_pressure_plate",
    "minecraft:jungle_shelf": "minecraft:jungle_shelf",
    "minecraft:jungle_sign": "minecraft:jungle_sign",
    "minecraft:jungle_slab": "minecraft:jungle_slab",
    "minecraft:jungle_stairs": "minecraft:jungle_stairs",
    "minecraft:jungle_trapdoor": "minecraft:jungle_trapdoor",
    "minecraft:jungle_wall_hanging_sign": "minecraft:jungle_wall_hanging_sign",
    "minecraft:jungle_wall_sign": "minecraft:jungle_wall_sign",
    "minecraft:jungle_wood": "minecraft:jungle_wood",
    "minecraft:kelp": "minecraft:kelp",
    "minecraft:kelp_plant": "minecraft:kelp_plant",
    "minecraft:killer_bunny": "minecraft:killer_bunny",
    "minecraft:knowledge_book": "minecraft:knowledge_book",
    "minecraft:ladder": "minecraft:ladder",
    "minecraft:lantern": "minecraft:lantern",
    "minecraft:lapis_block": "minecraft:lapis_block",
    "minecraft:lapis_lazuli": "minecraft:lapis_lazuli",
    "minecraft:lapis_ore": "minecraft:lapis_ore",
    "minecraft:large_amethyst_bud": "minecraft:large_amethyst_bud",
    "minecraft:large_fern": "minecraft:large_fern",
    "minecraft:lava": "minecraft:lava",
    "minecraft:lava_bucket": "minecraft:lava_bucket",
    "minecraft:lava_cauldron": "minecraft:lava_cauldron",
    "minecraft:lead": "minecraft:lead",
    "minecraft:leaf_litter": "minecraft:leaf_litter",
    "minecraft:leash_knot": "minecraft:leash_knot",
    "minecraft:leather": "minecraft:leather",
    "minecraft:leather_boots": "minecraft:leather_boots",
    "minecraft:leather_chestplate": "minecraft:leather_chestplate",
    "minecraft:leather_helmet": "minecraft:leather_helmet",
    "minecraft:leather_horse_armor": "minecraft:leather_horse_armor",
    "minecraft:leather_leggings": "minecraft:leather_leggings",
    "minecraft:lectern": "minecraft:lectern",
    "minecraft:lever": "minecraft:lever",
    "minecraft:light": "minecraft:light",
    "minecraft:light_blue_banner": "minecraft:light_blue_banner",
    "minecraft:light_blue_bed": "minecraft:light_blue_bed",
    "minecraft:light_blue_bundle": "minecraft:light_blue_bundle",
    "minecraft:light_blue_candle": "minecraft:light_blue_candle",
    "minecraft:light_blue_candle_cake": "minecraft:light_blue_candle_cake",
    "minecraft:light_blue_carpet": "minecraft:light_blue_carpet",
    "minecraft:light_blue_concrete": "minecraft:light_blue_concrete",
    "minecraft:light_blue_concrete_powder": "minecraft:light_blue_concrete_powder",
    "minecraft:light_blue_dye": "minecraft:light_blue_dye",
    "minecraft:light_blue_glazed_terracotta": "minecraft:light_blue_glazed_terracotta",
    "minecraft:light_blue_harness": "minecraft:light_blue_harness",
    "minecraft:light_blue_shulker_box": "minecraft:light_blue_shulker_box",
    "minecraft:light_blue_stained_glass": "minecraft:light_blue_stained_glass",
    "minecraft:light_blue_stained_glass_pane": "minecraft:light_blue_stained_glass_pane",
    "minecraft:light_blue_terracotta": "minecraft:light_blue_terracotta",
    "minecraft:light_blue_wool": "minecraft:light_blue_wool",
    "minecraft:light_gray_banner": "minecraft:light_gray_banner",
    "minecraft:light_gray_bed": "minecraft:light_gray_bed",
    "minecraft:light_gray_bundle": "minecraft:light_gray_bundle",
    "minecraft:light_gray_candle": "minecraft:light_gray_candle",
    "minecraft:light_gray_candle_cake": "minecraft:light_gray_candle_cake",
    "minecraft:light_gray_carpet": "minecraft:light_gray_carpet",
    "minecraft:light_gray_concrete": "minecraft:light_gray_concrete",
    "minecraft:light_gray_concrete_powder": "minecraft:light_gray_concrete_powder",
    "minecraft:light_gray_dye": "minecraft:light_gray_dye",
    "minecraft:light_gray_glazed_terracotta": "minecraft:light_gray_glazed_terracotta",
    "minecraft:light_gray_harness": "minecraft:light_gray_harness",
    "minecraft:light_gray_shulker_box": "minecraft:light_gray_shulker_box",
    "minecraft:light_gray_stained_glass": "minecraft:light_gray_stained_glass",
    "minecraft:light_gray_stained_glass_pane": "minecraft:light_gray_stained_glass_pane",
    "minecraft:light_gray_terracotta": "minecraft:light_gray_terracotta",
    "minecraft:light_gray_wool": "minecraft:light_gray_wool",
    "minecraft:light_weighted_pressure_plate": "minecraft:light_weighted_pressure_plate",
    "minecraft:lightning_bolt": "minecraft:lightning_bolt",
    "minecraft:lightning_rod": "minecraft:lightning_rod",
    "minecraft:lilac": "minecraft:lilac",
    "minecraft:lily_of_the_valley": "minecraft:lily_of_the_valley",
    "minecraft:lily_pad": "minecraft:lily_pad",
    "minecraft:lime_banner": "minecraft:lime_banner",
    "minecraft:lime_bed": "minecraft:lime_bed",
    "minecraft:lime_bundle": "minecraft:lime_bundle",
    "minecraft:lime_candle": "minecraft:lime_candle",
    "minecraft:lime_candle_cake": "minecraft:lime_candle_cake",
    "minecraft:lime_carpet": "minecraft:lime_carpet",
    "minecraft:lime_concrete": "minecraft:lime_concrete",
    "minecraft:lime_concrete_powder": "minecraft:lime_concrete_powder",
    "minecraft:lime_dye": "minecraft:lime_dye",
    "minecraft:lime_glazed_terracotta": "minecraft:lime_glazed_terracotta",
    "minecraft:lime_harness": "minecraft:lime_harness",
    "minecraft:lime_shulker_box": "minecraft:lime_shulker_box",
    "minecraft:lime_stained_glass": "minecraft:lime_stained_glass",
    "minecraft:lime_stained_glass_pane": "minecraft:lime_stained_glass_pane",
    "minecraft:lime_terracotta": "minecraft:lime_terracotta",
    "minecraft:lime_wool": "minecraft:lime_wool",
    "minecraft:lingering_potion": "minecraft:lingering_potion",
    "minecraft:llama": "minecraft:llama",
    "minecraft:llama_spit": "minecraft:llama_spit",
    "minecraft:lodestone": "minecraft:lodestone",
    "minecraft:lodestone_compass": "minecraft:lodestone_compass",
    "minecraft:loom": "minecraft:loom",
    "minecraft:mace": "minecraft:mace",
    "minecraft:magenta_banner": "minecraft:magenta_banner",
    "minecraft:magenta_bed": "minecraft:magenta_bed",
    "minecraft:magenta_bundle": "minecraft:magenta_bundle",
    "minecraft:magenta_candle": "minecraft:magenta_candle",
    "minecraft:magenta_candle_cake": "minecraft:magenta_candle_cake",
    "minecraft:magenta_carpet": "minecraft:magenta_carpet",
    "minecraft:magenta_concrete": "minecraft:magenta_concrete",
    "minecraft:magenta_concrete_powder": "minecraft:magenta_concrete_powder",
    "minecraft:magenta_dye": "minecraft:magenta_dye",
    "minecraft:magenta_glazed_terracotta": "minecraft:magenta_glazed_terracotta",
    "minecraft:magenta_harness": "minecraft:magenta_harness",
    "minecraft:magenta_shulker_box": "minecraft:magenta_shulker_box",
    "minecraft:magenta_stained_glass": "minecraft:magenta_stained_glass",
    "minecraft:magenta_stained_glass_pane": "minecraft:magenta_stained_glass_pane",
    "minecraft:magenta_terracotta": "minecraft:magenta_terracotta",
    "minecraft:magenta_wool": "minecraft:magenta_wool",
    "minecraft:magma_block": "minecraft:magma_block",
    "minecraft:magma_cream": "minecraft:magma_cream",
    "minecraft:magma_cube": "minecraft:magma_cube",
    "minecraft:mangrove_boat": "minecraft:mangrove_boat",
    "minecraft:mangrove_button": "minecraft:mangrove_button",
    "minecraft:mangrove_chest_boat": "minecraft:mangrove_chest_boat",
    "minecraft:mangrove_door": "minecraft:mangrove_door",
    "minecraft:mangrove_fence": "minecraft:mangrove_fence",
    "minecraft:mangrove_fence_gate": "minecraft:mangrove_fence_gate",
    "minecraft:mangrove_hanging_sign": "minecraft:mangrove_hanging_sign",
    "minecraft:mangrove_leaves": "minecraft:mangrove_leaves",
    "minecraft:mangrove_log": "minecraft:mangrove_log",
    "minecraft:mangrove_planks": "minecraft:mangrove_planks",
    "minecraft:mangrove_pressure_plate": "minecraft:mangrove_pressure_plate",
    "minecraft:mangrove_propagule": "minecraft:mangrove_propagule",
    "minecraft:mangrove_roots": "minecraft:mangrove_roots",
    "minecraft:mangrove_shelf": "minecraft:mangrove_shelf",
    "minecraft:mangrove_sign": "minecraft:mangrove_sign",
    "minecraft:mangrove_slab": "minecraft:mangrove_slab",
    "minecraft:mangrove_stairs": "minecraft:mangrove_stairs",
    "minecraft:mangrove_trapdoor": "minecraft:mangrove_trapdoor",
    "minecraft:mangrove_wall_hanging_sign": "minecraft:mangrove_wall_hanging_sign",
    "minecraft:mangrove_wall_sign": "minecraft:mangrove_wall_sign",
    "minecraft:mangrove_wood": "minecraft:mangrove_wood",
    "minecraft:map": "minecraft:map",
    "minecraft:marker": "minecraft:marker",
    "minecraft:medium_amethyst_bud": "minecraft:medium_amethyst_bud",
    "minecraft:melon": "minecraft:melon",
    "minecraft:melon_seeds": "minecraft:melon_seeds",
    "minecraft:melon_slice": "minecraft:melon_slice",
    "minecraft:melon_stem": "minecraft:melon_stem",
    "minecraft:milk_bucket": "minecraft:milk_bucket",
    "minecraft:minecart": "minecraft:minecart",
    "minecraft:miner_pottery_sherd": "minecraft:miner_pottery_sherd",
    "minecraft:mojang_banner_pattern": "minecraft:mojang_banner_pattern",
    "minecraft:mooshroom": "minecraft:mooshroom",
    "minecraft:moss_block": "minecraft:moss_block",
    "minecraft:moss_carpet": "minecraft:moss_carpet",
    "minecraft:mossy_cobblestone": "minecraft:mossy_cobblestone",
    "minecraft:mossy_cobblestone_slab": "minecraft:mossy_cobblestone_slab",
    "minecraft:mossy_cobblestone_stairs": "minecraft:mossy_cobblestone_stairs",
    "minecraft:mossy_cobblestone_wall": "minecraft:mossy_cobblestone_wall",
    "minecraft:mossy_stone_brick_slab": "minecraft:mossy_stone_brick_slab",
    "minecraft:mossy_stone_brick_stairs": "minecraft:mossy_stone_brick_stairs",
    "minecraft:mossy_stone_brick_wall": "minecraft:mossy_stone_brick_wall",
    "minecraft:mossy_stone_bricks": "minecraft:mossy_stone_bricks",
    "minecraft:mourner_pottery_sherd": "minecraft:mourner_pottery_sherd",
    "minecraft:moving_piston": "minecraft:moving_piston",
    "minecraft:mud": "minecraft:mud",
    "minecraft:mud_brick_slab": "minecraft:mud_brick_slab",
    "minecraft:mud_brick_stairs": "minecraft:mud_brick_stairs",
    "minecraft:mud_brick_wall": "minecraft:mud_brick_wall",
    "minecraft:mud_bricks": "minecraft:mud_bricks",
    "minecraft:muddy_mangrove_roots": "minecraft:muddy_mangrove_roots",
    "minecraft:mule": "minecraft:mule",
    "minecraft:mushroom_stem": "minecraft:mushroom_stem",
    "minecraft:mushroom_stew": "minecraft:mushroom_stew",
    "minecraft:music_disc_11": "minecraft:music_disc_11",
    "minecraft:music_disc_13": "minecraft:music_disc_13",
    "minecraft:music_disc_5": "minecraft:music_disc_5",
    "minecraft:music_disc_blocks": "minecraft:music_disc_blocks",
    "minecraft:music_disc_cat": "minecraft:music_disc_cat",
    "minecraft:music_disc_chirp": "minecraft:music_disc_chirp",
    "minecraft:music_disc_creator": "minecraft:music_disc_creator",
    "minecraft:music_disc_creator_music_box": "minecraft:music_disc_creator_music_box",
    "minecraft:music_disc_far": "minecraft:music_disc_far",
    "minecraft:music_disc_lava_chicken": "minecraft:music_disc_lava_chicken",
    "minecraft:music_disc_mall": "minecraft:music_disc_mall",
    "minecraft:music_disc_mellohi": "minecraft:music_disc_mellohi",
    "minecraft:music_disc_otherside": "minecraft:music_disc_otherside",
    "minecraft:music_disc_pigstep": "minecraft:music_disc_pigstep",
    "minecraft:music_disc_precipice": "minecraft:music_disc_precipice",
    "minecraft:music_disc_relic": "minecraft:music_disc_relic",
    "minecraft:music_disc_stal": "minecraft:music_disc_stal",
    "minecraft:music_disc_strad": "minecraft:music_disc_strad",
    "minecraft:music_disc_tears": "minecraft:music_disc_tears",
    "minecraft:music_disc_wait": "minecraft:music_disc_wait",
    "minecraft:music_disc_ward": "minecraft:music_disc_ward",
    "minecraft:mutton": "minecraft:mutton",
    "minecraft:mycelium": "minecraft:mycelium",
    "minecraft:name_tag": "minecraft:name_tag",
    "minecraft:nautilus_shell": "minecraft:nautilus_shell",
    "minecraft:nether_brick": "minecraft:nether_brick",
    "minecraft:nether_brick_fence": "minecraft:nether_brick_fence",
    "minecraft:nether_brick_slab": "minecraft:nether_brick_slab",
    "minecraft:nether_brick_stairs": "minecraft:nether_brick_stairs",
    "minecraft:nether_brick_wall": "minecraft:nether_brick_wall",
    "minecraft:nether_bricks": "minecraft:nether_bricks",
    "minecraft:nether_gold_ore": "minecraft:nether_gold_ore",
    "minecraft:nether_portal": "minecraft:nether_portal",
    "minecraft:nether_quartz_ore": "minecraft:nether_quartz_ore",
    "minecraft:nether_sprouts": "minecraft:nether_sprouts",
    "minecraft:nether_star": "minecraft:nether_star",
    "minecraft:nether_wart": "minecraft:nether_wart",
    "minecraft:nether_wart_block": "minecraft:nether_wart_block",
    "minecraft:netherite_axe": "minecraft:netherite_axe",
    "minecraft:netherite_block": "minecraft:netherite_block",
    "minecraft:netherite_boots": "minecraft:netherite_boots",
    "minecraft:netherite_chestplate": "minecraft:netherite_chestplate",
    "minecraft:netherite_helmet": "minecraft:netherite_helmet",
    "minecraft:netherite_hoe": "minecraft:netherite_hoe",
    "minecraft:netherite_ingot": "minecraft:netherite_ingot",
    "minecraft:netherite_leggings": "minecraft:netherite_leggings",
    "minecraft:netherite_pickaxe": "minecraft:netherite_pickaxe",
    "minecraft:netherite_scrap": "minecraft:netherite_scrap",
    "minecraft:netherite_shovel": "minecraft:netherite_shovel",
    "minecraft:netherite_sword": "minecraft:netherite_sword",
    "minecraft:netherite_upgrade_smithing_template.new": "minecraft:netherite_upgrade_smithing_template.new",
    "minecraft:netherrack": "minecraft:netherrack",
    "minecraft:note_block": "minecraft:note_block",
    "minecraft:oak_boat": "minecraft:oak_boat",
    "minecraft:oak_button": "minecraft:oak_button",
    "minecraft:oak_chest_boat": "minecraft:oak_chest_boat",
    "minecraft:oak_door": "minecraft:oak_door",
    "minecraft:oak_fence": "minecraft:oak_fence",
    "minecraft:oak_fence_gate": "minecraft:oak_fence_gate",
    "minecraft:oak_hanging_sign": "minecraft:oak_hanging_sign",
    "minecraft:oak_leaves": "minecraft:oak_leaves",
    "minecraft:oak_log": "minecraft:oak_log",
    "minecraft:oak_planks": "minecraft:oak_planks",
    "minecraft:oak_pressure_plate": "minecraft:oak_pressure_plate",
    "minecraft:oak_sapling": "minecraft:oak_sapling",
    "minecraft:oak_shelf": "minecraft:oak_shelf",
    "minecraft:oak_sign": "minecraft:oak_sign",
    "minecraft:oak_slab": "minecraft:oak_slab",
    "minecraft:oak_stairs": "minecraft:oak_stairs",
    "minecraft:oak_trapdoor": "minecraft:oak_trapdoor",
    "minecraft:oak_wall_hanging_sign": "minecraft:oak_wall_hanging_sign",
    "minecraft:oak_wall_sign": "minecraft:oak_wall_sign",
    "minecraft:oak_wood": "minecraft:oak_wood",
    "minecraft:observer": "minecraft:observer",
    "minecraft:obsidian": "minecraft:obsidian",
    "minecraft:ocelot": "minecraft:ocelot",
    "minecraft:ochre_froglight": "minecraft:ochre_froglight",
    "minecraft:ominous_banner": "minecraft:ominous_banner",
    "minecraft:ominous_bottle": "minecraft:ominous_bottle",
    "minecraft:ominous_item_spawner": "minecraft:ominous_item_spawner",
    "minecraft:ominous_trial_key": "minecraft:ominous_trial_key",
    "minecraft:open_eyeblossom": "minecraft:open_eyeblossom",
    "minecraft:orange_banner": "minecraft:orange_banner",
    "minecraft:orange_bed": "minecraft:orange_bed",
    "minecraft:orange_bundle": "minecraft:orange_bundle",
    "minecraft:orange_candle": "minecraft:orange_candle",
    "minecraft:orange_candle_cake": "minecraft:orange_candle_cake",
    "minecraft:orange_carpet": "minecraft:orange_carpet",
    "minecraft:orange_concrete": "minecraft:orange_concrete",
    "minecraft:orange_concrete_powder": "minecraft:orange_concrete_powder",
    "minecraft:orange_dye": "minecraft:orange_dye",
    "minecraft:orange_glazed_terracotta": "minecraft:orange_glazed_terracotta",
    "minecraft:orange_harness": "minecraft:orange_harness",
    "minecraft:orange_shulker_box": "minecraft:orange_shulker_box",
    "minecraft:orange_stained_glass": "minecraft:orange_stained_glass",
    "minecraft:orange_stained_glass_pane": "minecraft:orange_stained_glass_pane",
    "minecraft:orange_terracotta": "minecraft:orange_terracotta",
    "minecraft:orange_tulip": "minecraft:orange_tulip",
    "minecraft:orange_wool": "minecraft:orange_wool",
    "minecraft:oxeye_daisy": "minecraft:oxeye_daisy",
    "minecraft:oxidized_chiseled_copper": "minecraft:oxidized_chiseled_copper",
    "minecraft:oxidized_copper": "minecraft:oxidized_copper",
    "minecraft:oxidized_copper_bulb": "minecraft:oxidized_copper_bulb",
    "minecraft:oxidized_copper_chest": "minecraft:oxidized_copper_chest",
    "minecraft:oxidized_copper_door": "minecraft:oxidized_copper_door",
    "minecraft:oxidized_copper_grate": "minecraft:oxidized_copper_grate",
    "minecraft:oxidized_copper_trapdoor": "minecraft:oxidized_copper_trapdoor",
    "minecraft:oxidized_cut_copper": "minecraft:oxidized_cut_copper",
    "minecraft:oxidized_cut_copper_slab": "minecraft:oxidized_cut_copper_slab",
    "minecraft:oxidized_cut_copper_stairs": "minecraft:oxidized_cut_copper_stairs",
    "minecraft:packed_ice": "minecraft:packed_ice",
    "minecraft:packed_mud": "minecraft:packed_mud",
    "minecraft:painting": "minecraft:painting",
    "minecraft:pale_hanging_moss": "minecraft:pale_hanging_moss",
    "minecraft:pale_moss_block": "minecraft:pale_moss_block",
    "minecraft:pale_moss_carpet": "minecraft:pale_moss_carpet",
    "minecraft:pale_oak_boat": "minecraft:pale_oak_boat",
    "minecraft:pale_oak_button": "minecraft:pale_oak_button",
    "minecraft:pale_oak_chest_boat": "minecraft:pale_oak_chest_boat",
    "minecraft:pale_oak_door": "minecraft:pale_oak_door",
    "minecraft:pale_oak_fence": "minecraft:pale_oak_fence",
    "minecraft:pale_oak_fence_gate": "minecraft:pale_oak_fence_gate",
    "minecraft:pale_oak_hanging_sign": "minecraft:pale_oak_hanging_sign",
    "minecraft:pale_oak_leaves": "minecraft:pale_oak_leaves",
    "minecraft:pale_oak_log": "minecraft:pale_oak_log",
    "minecraft:pale_oak_planks": "minecraft:pale_oak_planks",
    "minecraft:pale_oak_pressure_plate": "minecraft:pale_oak_pressure_plate",
    "minecraft:pale_oak_sapling": "minecraft:pale_oak_sapling",
    "minecraft:pale_oak_shelf": "minecraft:pale_oak_shelf",
    "minecraft:pale_oak_sign": "minecraft:pale_oak_sign",
    "minecraft:pale_oak_slab": "minecraft:pale_oak_slab",
    "minecraft:pale_oak_stairs": "minecraft:pale_oak_stairs",
    "minecraft:pale_oak_trapdoor": "minecraft:pale_oak_trapdoor",
    "minecraft:pale_oak_wall_hanging_sign": "minecraft:pale_oak_wall_hanging_sign",
    "minecraft:pale_oak_wall_sign": "minecraft:pale_oak_wall_sign",
    "minecraft:pale_oak_wood": "minecraft:pale_oak_wood",
    "minecraft:panda": "minecraft:panda",
    "minecraft:paper": "minecraft:paper",
    "minecraft:parrot": "minecraft:parrot",
    "minecraft:pearlescent_froglight": "minecraft:pearlescent_froglight",
    "minecraft:peony": "minecraft:peony",
    "minecraft:petrified_oak_slab": "minecraft:petrified_oak_slab",
    "minecraft:phantom": "minecraft:phantom",
    "minecraft:phantom_membrane": "minecraft:phantom_membrane",
    "minecraft:pig": "minecraft:pig",
    "minecraft:piglin": "minecraft:piglin",
    "minecraft:piglin_banner_pattern": "minecraft:piglin_banner_pattern",
    "minecraft:piglin_brute": "minecraft:piglin_brute",
    "minecraft:piglin_head": "minecraft:piglin_head",
    "minecraft:piglin_wall_head": "minecraft:piglin_wall_head",
    "minecraft:pillager": "minecraft:pillager",
    "minecraft:pink_banner": "minecraft:pink_banner",
    "minecraft:pink_bed": "minecraft:pink_bed",
    "minecraft:pink_bundle": "minecraft:pink_bundle",
    "minecraft:pink_candle": "minecraft:pink_candle",
    "minecraft:pink_candle_cake": "minecraft:pink_candle_cake",
    "minecraft:pink_carpet": "minecraft:pink_carpet",
    "minecraft:pink_concrete": "minecraft:pink_concrete",
    "minecraft:pink_concrete_powder": "minecraft:pink_concrete_powder",
    "minecraft:pink_dye": "minecraft:pink_dye",
    "minecraft:pink_glazed_terracotta": "minecraft:pink_glazed_terracotta",
    "minecraft:pink_harness": "minecraft:pink_harness",
    "minecraft:pink_petals": "minecraft:pink_petals",
    "minecraft:pink_shulker_box": "minecraft:pink_shulker_box",
    "minecraft:pink_stained_glass": "minecraft:pink_stained_glass",
    "minecraft:pink_stained_glass_pane": "minecraft:pink_stained_glass_pane",
    "minecraft:pink_terracotta": "minecraft:pink_terracotta",
    "minecraft:pink_tulip": "minecraft:pink_tulip",
    "minecraft:pink_wool": "minecraft:pink_wool",
    "minecraft:piston": "minecraft:piston",
    "minecraft:piston_head": "minecraft:piston_head",
    "minecraft:pitcher_crop": "minecraft:pitcher_crop",
    "minecraft:pitcher_plant": "minecraft:pitcher_plant",
    "minecraft:pitcher_pod": "minecraft:pitcher_pod",
    "minecraft:player": "minecraft:player",
    "minecraft:player_head": "minecraft:player_head",
    "minecraft:player_wall_head": "minecraft:player_wall_head",
    "minecraft:plenty_pottery_sherd": "minecraft:plenty_pottery_sherd",
    "minecraft:podzol": "minecraft:podzol",
    "minecraft:pointed_dripstone": "minecraft:pointed_dripstone",
    "minecraft:poisonous_potato": "minecraft:poisonous_potato",
    "minecraft:polar_bear": "minecraft:polar_bear",
    "minecraft:polished_andesite": "minecraft:polished_andesite",
    "minecraft:polished_andesite_slab": "minecraft:polished_andesite_slab",
    "minecraft:polished_andesite_stairs": "minecraft:polished_andesite_stairs",
    "minecraft:polished_basalt": "minecraft:polished_basalt",
    "minecraft:polished_blackstone": "minecraft:polished_blackstone",
    "minecraft:polished_blackstone_brick_slab": "minecraft:polished_blackstone_brick_slab",
    "minecraft:polished_blackstone_brick_stairs": "minecraft:polished_blackstone_brick_stairs",
    "minecraft:polished_blackstone_brick_wall": "minecraft:polished_blackstone_brick_wall",
    "minecraft:polished_blackstone_bricks": "minecraft:polished_blackstone_bricks",
    "minecraft:polished_blackstone_button": "minecraft:polished_blackstone_button",
    "minecraft:polished_blackstone_pressure_plate": "minecraft:polished_blackstone_pressure_plate",
    "minecraft:polished_blackstone_slab": "minecraft:polished_blackstone_slab",
    "minecraft:polished_blackstone_stairs": "minecraft:polished_blackstone_stairs",
    "minecraft:polished_blackstone_wall": "minecraft:polished_blackstone_wall",
    "minecraft:polished_deepslate": "minecraft:polished_deepslate",
    "minecraft:polished_deepslate_slab": "minecraft:polished_deepslate_slab",
    "minecraft:polished_deepslate_stairs": "minecraft:polished_deepslate_stairs",
    "minecraft:polished_deepslate_wall": "minecraft:polished_deepslate_wall",
    "minecraft:polished_diorite": "minecraft:polished_diorite",
    "minecraft:polished_diorite_slab": "minecraft:polished_diorite_slab",
    "minecraft:polished_diorite_stairs": "minecraft:polished_diorite_stairs",
    "minecraft:polished_granite": "minecraft:polished_granite",
    "minecraft:polished_granite_slab": "minecraft:polished_granite_slab",
    "minecraft:polished_granite_stairs": "minecraft:polished_granite_stairs",
    "minecraft:polished_tuff": "minecraft:polished_tuff",
    "minecraft:polished_tuff_slab": "minecraft:polished_tuff_slab",
    "minecraft:polished_tuff_stairs": "minecraft:polished_tuff_stairs",
    "minecraft:polished_tuff_wall": "minecraft:polished_tuff_wall",
    "minecraft:popped_chorus_fruit": "minecraft:popped_chorus_fruit",
    "minecraft:poppy": "minecraft:poppy",
    "minecraft:porkchop": "minecraft:porkchop",
    "minecraft:potato": "minecraft:potato",
    "minecraft:potatoes": "minecraft:potatoes",
    "minecraft:potion": "minecraft:potion",
    "minecraft:potted_acacia_sapling": "minecraft:potted_acacia_sapling",
    "minecraft:potted_allium": "minecraft:potted_allium",
    "minecraft:potted_azalea_bush": "minecraft:potted_azalea_bush",
    "minecraft:potted_azure_bluet": "minecraft:potted_azure_bluet",
    "minecraft:potted_bamboo": "minecraft:potted_bamboo",
    "minecraft:potted_birch_sapling": "minecraft:potted_birch_sapling",
    "minecraft:potted_blue_orchid": "minecraft:potted_blue_orchid",
    "minecraft:potted_brown_mushroom": "minecraft:potted_brown_mushroom",
    "minecraft:potted_cactus": "minecraft:potted_cactus",
    "minecraft:potted_cherry_sapling": "minecraft:potted_cherry_sapling",
    "minecraft:potted_closed_eyeblossom": "minecraft:potted_closed_eyeblossom",
    "minecraft:potted_cornflower": "minecraft:potted_cornflower",
    "minecraft:potted_crimson_fungus": "minecraft:potted_crimson_fungus",
    "minecraft:potted_crimson_roots": "minecraft:potted_crimson_roots",
    "minecraft:potted_dandelion": "minecraft:potted_dandelion",
    "minecraft:potted_dark_oak_sapling": "minecraft:potted_dark_oak_sapling",
    "minecraft:potted_dead_bush": "minecraft:potted_dead_bush",
    "minecraft:potted_fern": "minecraft:potted_fern",
    "minecraft:potted_flowering_azalea_bush": "minecraft:potted_flowering_azalea_bush",
    "minecraft:potted_lily_of_the_valley": "minecraft:potted_lily_of_the_valley",
    "minecraft:potted_mangrove_propagule": "minecraft:potted_mangrove_propagule",
    "minecraft:potted_oak_sapling": "minecraft:potted_oak_sapling",
    "minecraft:potted_open_eyeblossom": "minecraft:potted_open_eyeblossom",
    "minecraft:potted_orange_tulip": "minecraft:potted_orange_tulip",
    "minecraft:potted_oxeye_daisy": "minecraft:potted_oxeye_daisy",
    "minecraft:potted_pale_oak_sapling": "minecraft:potted_pale_oak_sapling",
    "minecraft:potted_pink_tulip": "minecraft:potted_pink_tulip",
    "minecraft:potted_poppy": "minecraft:potted_poppy",
    "minecraft:potted_red_mushroom": "minecraft:potted_red_mushroom",
    "minecraft:potted_red_tulip": "minecraft:potted_red_tulip",
    "minecraft:potted_spruce_sapling": "minecraft:potted_spruce_sapling",
    "minecraft:potted_torchflower": "minecraft:potted_torchflower",
    "minecraft:potted_warped_fungus": "minecraft:potted_warped_fungus",
    "minecraft:potted_warped_roots": "minecraft:potted_warped_roots",
    "minecraft:potted_white_tulip": "minecraft:potted_white_tulip",
    "minecraft:potted_wither_rose": "minecraft:potted_wither_rose",
    "minecraft:powder_snow": "minecraft:powder_snow",
    "minecraft:powder_snow_bucket": "minecraft:powder_snow_bucket",
    "minecraft:powder_snow_cauldron": "minecraft:powder_snow_cauldron",
    "minecraft:powered_rail": "minecraft:powered_rail",
    "minecraft:prismarine": "minecraft:prismarine",
    "minecraft:prismarine_brick_slab": "minecraft:prismarine_brick_slab",
    "minecraft:prismarine_brick_stairs": "minecraft:prismarine_brick_stairs",
    "minecraft:prismarine_bricks": "minecraft:prismarine_bricks",
    "minecraft:prismarine_crystals": "minecraft:prismarine_crystals",
    "minecraft:prismarine_shard": "minecraft:prismarine_shard",
    "minecraft:prismarine_slab": "minecraft:prismarine_slab",
    "minecraft:prismarine_stairs": "minecraft:prismarine_stairs",
    "minecraft:prismarine_wall": "minecraft:prismarine_wall",
    "minecraft:prize_pottery_sherd": "minecraft:prize_pottery_sherd",
    "minecraft:pufferfish": "minecraft:pufferfish",
    "minecraft:pufferfish_bucket": "minecraft:pufferfish_bucket",
    "minecraft:pumpkin": "minecraft:pumpkin",
    "minecraft:pumpkin_pie": "minecraft:pumpkin_pie",
    "minecraft:pumpkin_seeds": "minecraft:pumpkin_seeds",
    "minecraft:pumpkin_stem": "minecraft:pumpkin_stem",
    "minecraft:purple_banner": "minecraft:purple_banner",
    "minecraft:purple_bed": "minecraft:purple_bed",
    "minecraft:purple_bundle": "minecraft:purple_bundle",
    "minecraft:purple_candle": "minecraft:purple_candle",
    "minecraft:purple_candle_cake": "minecraft:purple_candle_cake",
    "minecraft:purple_carpet": "minecraft:purple_carpet",
    "minecraft:purple_concrete": "minecraft:purple_concrete",
    "minecraft:purple_concrete_powder": "minecraft:purple_concrete_powder",
    "minecraft:purple_dye": "minecraft:purple_dye",
    "minecraft:purple_glazed_terracotta": "minecraft:purple_glazed_terracotta",
    "minecraft:purple_harness": "minecraft:purple_harness",
    "minecraft:purple_shulker_box": "minecraft:purple_shulker_box",
    "minecraft:purple_stained_glass": "minecraft:purple_stained_glass",
    "minecraft:purple_stained_glass_pane": "minecraft:purple_stained_glass_pane",
    "minecraft:purple_terracotta": "minecraft:purple_terracotta",
    "minecraft:purple_wool": "minecraft:purple_wool",
    "minecraft:purpur_block": "minecraft:purpur_block",
    "minecraft:purpur_pillar": "minecraft:purpur_pillar",
    "minecraft:purpur_slab": "minecraft:purpur_slab",
    "minecraft:purpur_stairs": "minecraft:purpur_stairs",
    "minecraft:quartz": "minecraft:quartz",
    "minecraft:quartz_block": "minecraft:quartz_block",
    "minecraft:quartz_bricks": "minecraft:quartz_bricks",
    "minecraft:quartz_pillar": "minecraft:quartz_pillar",
    "minecraft:quartz_slab": "minecraft:quartz_slab",
    "minecraft:quartz_stairs": "minecraft:quartz_stairs",
    "minecraft:rabbit": "minecraft:rabbit",
    "minecraft:rabbit_foot": "minecraft:rabbit_foot",
    "minecraft:rabbit_hide": "minecraft:rabbit_hide",
    "minecraft:rabbit_stew": "minecraft:rabbit_stew",
    "minecraft:rail": "minecraft:rail",
    "minecraft:raiser_armor_trim_smithing_template.new": "minecraft:raiser_armor_trim_smithing_template.new",
    "minecraft:ravager": "minecraft:ravager",
    "minecraft:raw_copper": "minecraft:raw_copper",
    "minecraft:raw_copper_block": "minecraft:raw_copper_block",
    "minecraft:raw_gold": "minecraft:raw_gold",
    "minecraft:raw_gold_block": "minecraft:raw_gold_block",
    "minecraft:raw_iron": "minecraft:raw_iron",
    "minecraft:raw_iron_block": "minecraft:raw_iron_block",
    "minecraft:recovery_compass": "minecraft:recovery_compass",
    "minecraft:red_banner": "minecraft:red_banner",
    "minecraft:red_bed": "minecraft:red_bed",
    "minecraft:red_bundle": "minecraft:red_bundle",
    "minecraft:red_candle": "minecraft:red_candle",
    "minecraft:red_candle_cake": "minecraft:red_candle_cake",
    "minecraft:red_carpet": "minecraft:red_carpet",
    "minecraft:red_concrete": "minecraft:red_concrete",
    "minecraft:red_concrete_powder": "minecraft:red_concrete_powder",
    "minecraft:red_dye": "minecraft:red_dye",
    "minecraft:red_glazed_terracotta": "minecraft:red_glazed_terracotta",
    "minecraft:red_harness": "minecraft:red_harness",
    "minecraft:red_mushroom": "minecraft:red_mushroom",
    "minecraft:red_mushroom_block": "minecraft:red_mushroom_block",
    "minecraft:red_nether_brick_slab": "minecraft:red_nether_brick_slab",
    "minecraft:red_nether_brick_stairs": "minecraft:red_nether_brick_stairs",
    "minecraft:red_nether_brick_wall": "minecraft:red_nether_brick_wall",
    "minecraft:red_nether_bricks": "minecraft:red_nether_bricks",
    "minecraft:red_sand": "minecraft:red_sand",
    "minecraft:red_sandstone": "minecraft:red_sandstone",
    "minecraft:red_sandstone_slab": "minecraft:red_sandstone_slab",
    "minecraft:red_sandstone_stairs": "minecraft:red_sandstone_stairs",
    "minecraft:red_sandstone_wall": "minecraft:red_sandstone_wall",
    "minecraft:red_shulker_box": "minecraft:red_shulker_box",
    "minecraft:red_stained_glass": "minecraft:red_stained_glass",
    "minecraft:red_stained_glass_pane": "minecraft:red_stained_glass_pane",
    "minecraft:red_terracotta": "minecraft:red_terracotta",
    "minecraft:red_tulip": "minecraft:red_tulip",
    "minecraft:red_wool": "minecraft:red_wool",
    "minecraft:redstone": "minecraft:redstone",
    "minecraft:redstone_block": "minecraft:redstone_block",
    "minecraft:redstone_lamp": "minecraft:redstone_lamp",
    "minecraft:redstone_ore": "minecraft:redstone_ore",
    "minecraft:redstone_torch": "minecraft:redstone_torch",
    "minecraft:redstone_wall_torch": "minecraft:redstone_wall_torch",
    "minecraft:redstone_wire": "minecraft:redstone_wire",
    "minecraft:reinforced_deepslate": "minecraft:reinforced_deepslate",
    "minecraft:repeater": "minecraft:repeater",
    "minecraft:repeating_command_block": "minecraft:repeating_command_block",
    "minecraft:resin_block": "minecraft:resin_block",
    "minecraft:resin_brick": "minecraft:resin_brick",
    "minecraft:resin_brick_slab": "minecraft:resin_brick_slab",
    "minecraft:resin_brick_stairs": "minecraft:resin_brick_stairs",
    "minecraft:resin_brick_wall": "minecraft:resin_brick_wall",
    "minecraft:resin_bricks": "minecraft:resin_bricks",
    "minecraft:resin_clump": "minecraft:resin_clump",
    "minecraft:respawn_anchor": "minecraft:respawn_anchor",
    "minecraft:rib_armor_trim_smithing_template.new": "minecraft:rib_armor_trim_smithing_template.new",
    "minecraft:rooted_dirt": "minecraft:rooted_dirt",
    "minecraft:rose_bush": "minecraft:rose_bush",
    "minecraft:rotten_flesh": "minecraft:rotten_flesh",
    "minecraft:saddle": "minecraft:saddle",
    "minecraft:salmon": "minecraft:salmon",
    "minecraft:salmon_bucket": "minecraft:salmon_bucket",
    "minecraft:sand": "minecraft:sand",
    "minecraft:sandstone": "minecraft:sandstone",
    "minecraft:sandstone_slab": "minecraft:sandstone_slab",
    "minecraft:sandstone_stairs": "minecraft:sandstone_stairs",
    "minecraft:sandstone_wall": "minecraft:sandstone_wall",
    "minecraft:scaffolding": "minecraft:scaffolding",
    "minecraft:scrape_pottery_sherd": "minecraft:scrape_pottery_sherd",
    "minecraft:sculk": "minecraft:sculk",
    "minecraft:sculk_catalyst": "minecraft:sculk_catalyst",
    "minecraft:sculk_sensor": "minecraft:sculk_sensor",
    "minecraft:sculk_shrieker": "minecraft:sculk_shrieker",
    "minecraft:sculk_vein": "minecraft:sculk_vein",
    "minecraft:scute": "minecraft:scute",
    "minecraft:sea_lantern": "minecraft:sea_lantern",
    "minecraft:sea_pickle": "minecraft:sea_pickle",
    "minecraft:seagrass": "minecraft:seagrass",
    "minecraft:sentry_armor_trim_smithing_template.new": "minecraft:sentry_armor_trim_smithing_template.new",
    "minecraft:shaper_armor_trim_smithing_template.new": "minecraft:shaper_armor_trim_smithing_template.new",
    "minecraft:sheaf_pottery_sherd": "minecraft:sheaf_pottery_sherd",
    "minecraft:shears": "minecraft:shears",
    "minecraft:sheep": "minecraft:sheep",
    "minecraft:shelter_pottery_sherd": "minecraft:shelter_pottery_sherd",
    "minecraft:shield": "minecraft:shield",
    "minecraft:short_dry_grass": "minecraft:short_dry_grass",
    "minecraft:short_grass": "minecraft:short_grass",
    "minecraft:shroomlight": "minecraft:shroomlight",
    "minecraft:shulker": "minecraft:shulker",
    "minecraft:shulker_box": "minecraft:shulker_box",
    "minecraft:shulker_bullet": "minecraft:shulker_bullet",
    "minecraft:shulker_shell": "minecraft:shulker_shell",
    "minecraft:silence_armor_trim_smithing_template.new": "minecraft:silence_armor_trim_smithing_template.new",
    "minecraft:silverfish": "minecraft:silverfish",
    "minecraft:skeleton": "minecraft:skeleton",
    "minecraft:skeleton_horse": "minecraft:skeleton_horse",
    "minecraft:skeleton_skull": "minecraft:skeleton_skull",
    "minecraft:skeleton_wall_skull": "minecraft:skeleton_wall_skull",
    "minecraft:skull_banner_pattern": "minecraft:skull_banner_pattern",
    "minecraft:skull_pottery_sherd": "minecraft:skull_pottery_sherd",
    "minecraft:slime": "minecraft:slime",
    "minecraft:slime_ball": "minecraft:slime_ball",
    "minecraft:slime_block": "minecraft:slime_block",
    "minecraft:small_amethyst_bud": "minecraft:small_amethyst_bud",
    "minecraft:small_dripleaf": "minecraft:small_dripleaf",
    "minecraft:small_fireball": "minecraft:small_fireball",
    "minecraft:smithing_table": "minecraft:smithing_table",
    "minecraft:smithing_template": "minecraft:smithing_template",
    "minecraft:smoker": "minecraft:smoker",
    "minecraft:smooth_basalt": "minecraft:smooth_basalt",
    "minecraft:smooth_quartz": "minecraft:smooth_quartz",
    "minecraft:smooth_quartz_slab": "minecraft:smooth_quartz_slab",
    "minecraft:smooth_quartz_stairs": "minecraft:smooth_quartz_stairs",
    "minecraft:smooth_red_sandstone": "minecraft:smooth_red_sandstone",
    "minecraft:smooth_red_sandstone_slab": "minecraft:smooth_red_sandstone_slab",
    "minecraft:smooth_red_sandstone_stairs": "minecraft:smooth_red_sandstone_stairs",
    "minecraft:smooth_sandstone": "minecraft:smooth_sandstone",
    "minecraft:smooth_sandstone_slab": "minecraft:smooth_sandstone_slab",
    "minecraft:smooth_sandstone_stairs": "minecraft:smooth_sandstone_stairs",
    "minecraft:smooth_stone": "minecraft:smooth_stone",
    "minecraft:smooth_stone_slab": "minecraft:smooth_stone_slab",
    "minecraft:sniffer": "minecraft:sniffer",
    "minecraft:sniffer_egg": "minecraft:sniffer_egg",
    "minecraft:snort_pottery_sherd": "minecraft:snort_pottery_sherd",
    "minecraft:snout_armor_trim_smithing_template.new": "minecraft:snout_armor_trim_smithing_template.new",
    "minecraft:snow": "minecraft:snow",
    "minecraft:snow_block": "minecraft:snow_block",
    "minecraft:snow_golem": "minecraft:snow_golem",
    "minecraft:snowball": "minecraft:snowball",
    "minecraft:soul_campfire": "minecraft:soul_campfire",
    "minecraft:soul_fire": "minecraft:soul_fire",
    "minecraft:soul_lantern": "minecraft:soul_lantern",
    "minecraft:soul_sand": "minecraft:soul_sand",
    "minecraft:soul_soil": "minecraft:soul_soil",
    "minecraft:soul_torch": "minecraft:soul_torch",
    "minecraft:soul_wall_torch": "minecraft:soul_wall_torch",
    "minecraft:spawner": "minecraft:spawner",
    "minecraft:spawner_minecart": "minecraft:spawner_minecart",
    "minecraft:spectral_arrow": "minecraft:spectral_arrow",
    "minecraft:spider": "minecraft:spider",
    "minecraft:spider_eye": "minecraft:spider_eye",
    "minecraft:spire_armor_trim_smithing_template.new": "minecraft:spire_armor_trim_smithing_template.new",
    "minecraft:splash_potion": "minecraft:splash_potion",
    "minecraft:sponge": "minecraft:sponge",
    "minecraft:spore_blossom": "minecraft:spore_blossom",
    "minecraft:spruce_boat": "minecraft:spruce_boat",
    "minecraft:spruce_button": "minecraft:spruce_button",
    "minecraft:spruce_chest_boat": "minecraft:spruce_chest_boat",
    "minecraft:spruce_door": "minecraft:spruce_door",
    "minecraft:spruce_fence": "minecraft:spruce_fence",
    "minecraft:spruce_fence_gate": "minecraft:spruce_fence_gate",
    "minecraft:spruce_hanging_sign": "minecraft:spruce_hanging_sign",
    "minecraft:spruce_leaves": "minecraft:spruce_leaves",
    "minecraft:spruce_log": "minecraft:spruce_log",
    "minecraft:spruce_planks": "minecraft:spruce_planks",
    "minecraft:spruce_pressure_plate": "minecraft:spruce_pressure_plate",
    "minecraft:spruce_sapling": "minecraft:spruce_sapling",
    "minecraft:spruce_shelf": "minecraft:spruce_shelf",
    "minecraft:spruce_sign": "minecraft:spruce_sign",
    "minecraft:spruce_slab": "minecraft:spruce_slab",
    "minecraft:spruce_stairs": "minecraft:spruce_stairs",
    "minecraft:spruce_trapdoor": "minecraft:spruce_trapdoor",
    "minecraft:spruce_wall_hanging_sign": "minecraft:spruce_wall_hanging_sign",
    "minecraft:spruce_wall_sign": "minecraft:spruce_wall_sign",
    "minecraft:spruce_wood": "minecraft:spruce_wood",
    "minecraft:spyglass": "minecraft:spyglass",
    "minecraft:squid": "minecraft:squid",
    "minecraft:stick": "minecraft:stick",
    "minecraft:sticky_piston": "minecraft:sticky_piston",
    "minecraft:stone": "minecraft:stone",
    "minecraft:stone_axe": "minecraft:stone_axe",
    "minecraft:stone_brick_slab": "minecraft:stone_brick_slab",
    "minecraft:stone_brick_stairs": "minecraft:stone_brick_stairs",
    "minecraft:stone_brick_wall": "minecraft:stone_brick_wall",
    "minecraft:stone_bricks": "minecraft:stone_bricks",
    "minecraft:stone_button": "minecraft:stone_button",
    "minecraft:stone_hoe": "minecraft:stone_hoe",
    "minecraft:stone_pickaxe": "minecraft:stone_pickaxe",
    "minecraft:stone_pressure_plate": "minecraft:stone_pressure_plate",
    "minecraft:stone_shovel": "minecraft:stone_shovel",
    "minecraft:stone_slab": "minecraft:stone_slab",
    "minecraft:stone_stairs": "minecraft:stone_stairs",
    "minecraft:stone_sword": "minecraft:stone_sword",
    "minecraft:stonecutter": "minecraft:stonecutter",
    "minecraft:stray": "minecraft:stray",
    "minecraft:strider": "minecraft:strider",
    "minecraft:string": "minecraft:string",
    "minecraft:stripped_acacia_log": "minecraft:stripped_acacia_log",
    "minecraft:stripped_acacia_wood": "minecraft:stripped_acacia_wood",
    "minecraft:stripped_bamboo_block": "minecraft:stripped_bamboo_block",
    "minecraft:stripped_birch_log": "minecraft:stripped_birch_log",
    "minecraft:stripped_birch_wood": "minecraft:stripped_birch_wood",
    "minecraft:stripped_cherry_log": "minecraft:stripped_cherry_log",
    "minecraft:stripped_cherry_wood": "minecraft:stripped_cherry_wood",
    "minecraft:stripped_crimson_hyphae": "minecraft:stripped_crimson_hyphae",
    "minecraft:stripped_crimson_stem": "minecraft:stripped_crimson_stem",
    "minecraft:stripped_dark_oak_log": "minecraft:stripped_dark_oak_log",
    "minecraft:stripped_dark_oak_wood": "minecraft:stripped_dark_oak_wood",
    "minecraft:stripped_jungle_log": "minecraft:stripped_jungle_log",
    "minecraft:stripped_jungle_wood": "minecraft:stripped_jungle_wood",
    "minecraft:stripped_mangrove_log": "minecraft:stripped_mangrove_log",
    "minecraft:stripped_mangrove_wood": "minecraft:stripped_mangrove_wood",
    "minecraft:stripped_oak_log": "minecraft:stripped_oak_log",
    "minecraft:stripped_oak_wood": "minecraft:stripped_oak_wood",
    "minecraft:stripped_pale_oak_log": "minecraft:stripped_pale_oak_log",
    "minecraft:stripped_pale_oak_wood": "minecraft:stripped_pale_oak_wood",
    "minecraft:stripped_spruce_log": "minecraft:stripped_spruce_log",
    "minecraft:stripped_spruce_wood": "minecraft:stripped_spruce_wood",
    "minecraft:stripped_warped_hyphae": "minecraft:stripped_warped_hyphae",
    "minecraft:stripped_warped_stem": "minecraft:stripped_warped_stem",
    "minecraft:structure_block": "minecraft:structure_block",
    "minecraft:structure_void": "minecraft:structure_void",
    "minecraft:sugar": "minecraft:sugar",
    "minecraft:sugar_cane": "minecraft:sugar_cane",
    "minecraft:sunflower": "minecraft:sunflower",
    "minecraft:suspicious_gravel": "minecraft:suspicious_gravel",
    "minecraft:suspicious_sand": "minecraft:suspicious_sand",
    "minecraft:suspicious_stew": "minecraft:suspicious_stew",
    "minecraft:sweet_berries": "minecraft:sweet_berries",
    "minecraft:sweet_berry_bush": "minecraft:sweet_berry_bush",
    "minecraft:tadpole": "minecraft:tadpole",
    "minecraft:tadpole_bucket": "minecraft:tadpole_bucket",
    "minecraft:tall_dry_grass": "minecraft:tall_dry_grass",
    "minecraft:tall_grass": "minecraft:tall_grass",
    "minecraft:tall_seagrass": "minecraft:tall_seagrass",
    "minecraft:target": "minecraft:target",
    "minecraft:terracotta": "minecraft:terracotta",
    "minecraft:test_block": "minecraft:test_block",
    "minecraft:test_instance_block": "minecraft:test_instance_block",
    "minecraft:text_display": "minecraft:text_display",
    "minecraft:tide_armor_trim_smithing_template.new": "minecraft:tide_armor_trim_smithing_template.new",
    "minecraft:tinted_glass": "minecraft:tinted_glass",
    "minecraft:tipped_arrow": "minecraft:tipped_arrow",
    "minecraft:tnt": "minecraft:tnt",
    "minecraft:tnt_minecart": "minecraft:tnt_minecart",
    "minecraft:torch": "minecraft:torch",
    "minecraft:torchflower": "minecraft:torchflower",
    "minecraft:torchflower_crop": "minecraft:torchflower_crop",
    "minecraft:torchflower_seeds": "minecraft:torchflower_seeds",
    "minecraft:totem_of_undying": "minecraft:totem_of_undying",
    "minecraft:trader_llama": "minecraft:trader_llama",
    "minecraft:trapped_chest": "minecraft:trapped_chest",
    "minecraft:trial_key": "minecraft:trial_key",
    "minecraft:trial_spawner": "minecraft:trial_spawner",
    "minecraft:trident": "minecraft:trident",
    "minecraft:tripwire": "minecraft:tripwire",
    "minecraft:tripwire_hook": "minecraft:tripwire_hook",
    "minecraft:tropical_fish": "minecraft:tropical_fish",
    "minecraft:tropical_fish_bucket": "minecraft:tropical_fish_bucket",
    "minecraft:tube_coral": "minecraft:tube_coral",
    "minecraft:tube_coral_block": "minecraft:tube_coral_block",
    "minecraft:tube_coral_fan": "minecraft:tube_coral_fan",
    "minecraft:tube_coral_wall_fan": "minecraft:tube_coral_wall_fan",
    "minecraft:tuff": "minecraft:tuff",
    "minecraft:tuff_brick_slab": "minecraft:tuff_brick_slab",
    "minecraft:tuff_brick_stairs": "minecraft:tuff_brick_stairs",
    "minecraft:tuff_brick_wall": "minecraft:tuff_brick_wall",
    "minecraft:tuff_bricks": "minecraft:tuff_bricks",
    "minecraft:tuff_slab": "minecraft:tuff_slab",
    "minecraft:tuff_stairs": "minecraft:tuff_stairs",
    "minecraft:tuff_wall": "minecraft:tuff_wall",
    "minecraft:turtle": "minecraft:turtle",
    "minecraft:turtle_egg": "minecraft:turtle_egg",
    "minecraft:turtle_helmet": "minecraft:turtle_helmet",
    "minecraft:turtle_scute": "minecraft:turtle_scute",
    "minecraft:twisting_vines": "minecraft:twisting_vines",
    "minecraft:twisting_vines_plant": "minecraft:twisting_vines_plant",
    "minecraft:vault": "minecraft:vault",
    "minecraft:verdant_froglight": "minecraft:verdant_froglight",
    "minecraft:vex": "minecraft:vex",
    "minecraft:vex_armor_trim_smithing_template.new": "minecraft:vex_armor_trim_smithing_template.new",
    "minecraft:villager": "minecraft:villager",
    "minecraft:vindicator": "minecraft:vindicator",
    "minecraft:vine": "minecraft:vine",
    "minecraft:void_air": "minecraft:void_air",
    "minecraft:wall_torch": "minecraft:wall_torch",
    "minecraft:wandering_trader": "minecraft:wandering_trader",
    "minecraft:ward_armor_trim_smithing_template.new": "minecraft:ward_armor_trim_smithing_template.new",
    "minecraft:warden": "minecraft:warden",
    "minecraft:warped_button": "minecraft:warped_button",
    "minecraft:warped_door": "minecraft:warped_door",
    "minecraft:warped_fence": "minecraft:warped_fence",
    "minecraft:warped_fence_gate": "minecraft:warped_fence_gate",
    "minecraft:warped_fungus": "minecraft:warped_fungus",
    "minecraft:warped_fungus_on_a_stick": "minecraft:warped_fungus_on_a_stick",
    "minecraft:warped_hanging_sign": "minecraft:warped_hanging_sign",
    "minecraft:warped_hyphae": "minecraft:warped_hyphae",
    "minecraft:warped_nylium": "minecraft:warped_nylium",
    "minecraft:warped_planks": "minecraft:warped_planks",
    "minecraft:warped_pressure_plate": "minecraft:warped_pressure_plate",
    "minecraft:warped_roots": "minecraft:warped_roots",
    "minecraft:warped_shelf": "minecraft:warped_shelf",
    "minecraft:warped_sign": "minecraft:warped_sign",
    "minecraft:warped_slab": "minecraft:warped_slab",
    "minecraft:warped_stairs": "minecraft:warped_stairs",
    "minecraft:warped_stem": "minecraft:warped_stem",
    "minecraft:warped_trapdoor": "minecraft:warped_trapdoor",
    "minecraft:warped_wall_hanging_sign": "minecraft:warped_wall_hanging_sign",
    "minecraft:warped_wall_sign": "minecraft:warped_wall_sign",
    "minecraft:warped_wart_block": "minecraft:warped_wart_block",
    "minecraft:water": "minecraft:water",
    "minecraft:water_bucket": "minecraft:water_bucket",
    "minecraft:water_cauldron": "minecraft:water_cauldron",
    "minecraft:waxed_chiseled_copper": "minecraft:waxed_chiseled_copper",
    "minecraft:waxed_copper_block": "minecraft:waxed_copper_block",
    "minecraft:waxed_copper_bulb": "minecraft:waxed_copper_bulb",
    "minecraft:waxed_copper_chest": "minecraft:waxed_copper_chest",
    "minecraft:waxed_copper_door": "minecraft:waxed_copper_door",
    "minecraft:waxed_copper_grate": "minecraft:waxed_copper_grate",
    "minecraft:waxed_copper_trapdoor": "minecraft:waxed_copper_trapdoor",
    "minecraft:waxed_cut_copper": "minecraft:waxed_cut_copper",
    "minecraft:waxed_cut_copper_slab": "minecraft:waxed_cut_copper_slab",
    "minecraft:waxed_cut_copper_stairs": "minecraft:waxed_cut_copper_stairs",
    "minecraft:waxed_exposed_chiseled_copper": "minecraft:waxed_exposed_chiseled_copper",
    "minecraft:waxed_exposed_copper": "minecraft:waxed_exposed_copper",
    "minecraft:waxed_exposed_copper_bulb": "minecraft:waxed_exposed_copper_bulb",
    "minecraft:waxed_exposed_copper_chest": "minecraft:waxed_exposed_copper_chest",
    "minecraft:waxed_exposed_copper_door": "minecraft:waxed_exposed_copper_door",
    "minecraft:waxed_exposed_copper_grate": "minecraft:waxed_exposed_copper_grate",
    "minecraft:waxed_exposed_copper_trapdoor": "minecraft:waxed_exposed_copper_trapdoor",
    "minecraft:waxed_exposed_cut_copper": "minecraft:waxed_exposed_cut_copper",
    "minecraft:waxed_exposed_cut_copper_slab": "minecraft:waxed_exposed_cut_copper_slab",
    "minecraft:waxed_exposed_cut_copper_stairs": "minecraft:waxed_exposed_cut_copper_stairs",
    "minecraft:waxed_oxidized_chiseled_copper": "minecraft:waxed_oxidized_chiseled_copper",
    "minecraft:waxed_oxidized_copper": "minecraft:waxed_oxidized_copper",
    "minecraft:waxed_oxidized_copper_bulb": "minecraft:waxed_oxidized_copper_bulb",
    "minecraft:waxed_oxidized_copper_chest": "minecraft:waxed_oxidized_copper_chest",
    "minecraft:waxed_oxidized_copper_door": "minecraft:waxed_oxidized_copper_door",
    "minecraft:waxed_oxidized_copper_grate": "minecraft:waxed_oxidized_copper_grate",
    "minecraft:waxed_oxidized_copper_trapdoor": "minecraft:waxed_oxidized_copper_trapdoor",
    "minecraft:waxed_oxidized_cut_copper": "minecraft:waxed_oxidized_cut_copper",
    "minecraft:waxed_oxidized_cut_copper_slab": "minecraft:waxed_oxidized_cut_copper_slab",
    "minecraft:waxed_oxidized_cut_copper_stairs": "minecraft:waxed_oxidized_cut_copper_stairs",
    "minecraft:waxed_weathered_chiseled_copper": "minecraft:waxed_weathered_chiseled_copper",
    "minecraft:waxed_weathered_copper": "minecraft:waxed_weathered_copper",
    "minecraft:waxed_weathered_copper_bulb": "minecraft:waxed_weathered_copper_bulb",
    "minecraft:waxed_weathered_copper_chest": "minecraft:waxed_weathered_copper_chest",
    "minecraft:waxed_weathered_copper_door": "minecraft:waxed_weathered_copper_door",
    "minecraft:waxed_weathered_copper_grate": "minecraft:waxed_weathered_copper_grate",
    "minecraft:waxed_weathered_copper_trapdoor": "minecraft:waxed_weathered_copper_trapdoor",
    "minecraft:waxed_weathered_cut_copper": "minecraft:waxed_weathered_cut_copper",
    "minecraft:waxed_weathered_cut_copper_slab": "minecraft:waxed_weathered_cut_copper_slab",
    "minecraft:waxed_weathered_cut_copper_stairs": "minecraft:waxed_weathered_cut_copper_stairs",
    "minecraft:wayfinder_armor_trim_smithing_template.new": "minecraft:wayfinder_armor_trim_smithing_template.new",
    "minecraft:weathered_chiseled_copper": "minecraft:weathered_chiseled_copper",
    "minecraft:weathered_copper": "minecraft:weathered_copper",
    "minecraft:weathered_copper_bulb": "minecraft:weathered_copper_bulb",
    "minecraft:weathered_copper_chest": "minecraft:weathered_copper_chest",
    "minecraft:weathered_copper_door": "minecraft:weathered_copper_door",
    "minecraft:weathered_copper_grate": "minecraft:weathered_copper_grate",
    "minecraft:weathered_copper_trapdoor": "minecraft:weathered_copper_trapdoor",
    "minecraft:weathered_cut_copper": "minecraft:weathered_cut_copper",
    "minecraft:weathered_cut_copper_slab": "minecraft:weathered_cut_copper_slab",
    "minecraft:weathered_cut_copper_stairs": "minecraft:weathered_cut_copper_stairs",
    "minecraft:weeping_vines": "minecraft:weeping_vines",
    "minecraft:weeping_vines_plant": "minecraft:weeping_vines_plant",
    "minecraft:wet_sponge": "minecraft:wet_sponge",
    "minecraft:wheat": "minecraft:wheat",
    "minecraft:wheat_seeds": "minecraft:wheat_seeds",
    "minecraft:white_banner": "minecraft:white_banner",
    "minecraft:white_bed": "minecraft:white_bed",
    "minecraft:white_bundle": "minecraft:white_bundle",
    "minecraft:white_candle": "minecraft:white_candle",
    "minecraft:white_candle_cake": "minecraft:white_candle_cake",
    "minecraft:white_carpet": "minecraft:white_carpet",
    "minecraft:white_concrete": "minecraft:white_concrete",
    "minecraft:white_concrete_powder": "minecraft:white_concrete_powder",
    "minecraft:white_dye": "minecraft:white_dye",
    "minecraft:white_glazed_terracotta": "minecraft:white_glazed_terracotta",
    "minecraft:white_harness": "minecraft:white_harness",
    "minecraft:white_shulker_box": "minecraft:white_shulker_box",
    "minecraft:white_stained_glass": "minecraft:white_stained_glass",
    "minecraft:white_stained_glass_pane": "minecraft:white_stained_glass_pane",
    "minecraft:white_terracotta": "minecraft:white_terracotta",
    "minecraft:white_tulip": "minecraft:white_tulip",
    "minecraft:white_wool": "minecraft:white_wool",
    "minecraft:wild_armor_trim_smithing_template.new": "minecraft:wild_armor_trim_smithing_template.new",
    "minecraft:wildflowers": "minecraft:wildflowers",
    "minecraft:wind_charge": "minecraft:wind_charge",
    "minecraft:witch": "minecraft:witch",
    "minecraft:wither": "minecraft:wither",
    "minecraft:wither_rose": "minecraft:wither_rose",
    "minecraft:wither_skeleton": "minecraft:wither_skeleton",
    "minecraft:wither_skeleton_skull": "minecraft:wither_skeleton_skull",
    "minecraft:wither_skeleton_wall_skull": "minecraft:wither_skeleton_wall_skull",
    "minecraft:wither_skull": "minecraft:wither_skull",
    "minecraft:wolf": "minecraft:wolf",
    "minecraft:wolf_armor": "minecraft:wolf_armor",
    "minecraft:wooden_axe": "minecraft:wooden_axe",
    "minecraft:wooden_hoe": "minecraft:wooden_hoe",
    "minecraft:wooden_pickaxe": "minecraft:wooden_pickaxe",
    "minecraft:wooden_shovel": "minecraft:wooden_shovel",
    "minecraft:wooden_sword": "minecraft:wooden_sword",
    "minecraft:writable_book": "minecraft:writable_book",
    "minecraft:written_book": "minecraft:written_book",
    "minecraft:yellow_banner": "minecraft:yellow_banner",
    "minecraft:yellow_bed": "minecraft:yellow_bed",
    "minecraft:yellow_bundle": "minecraft:yellow_bundle",
    "minecraft:yellow_candle": "minecraft:yellow_candle",
    "minecraft:yellow_candle_cake": "minecraft:yellow_candle_cake",
    "minecraft:yellow_carpet": "minecraft:yellow_carpet",
    "minecraft:yellow_concrete": "minecraft:yellow_concrete",
    "minecraft:yellow_concrete_powder": "minecraft:yellow_concrete_powder",
    "minecraft:yellow_dye": "minecraft:yellow_dye",
    "minecraft:yellow_glazed_terracotta": "minecraft:yellow_glazed_terracotta",
    "minecraft:yellow_harness": "minecraft:yellow_harness",
    "minecraft:yellow_shulker_box": "minecraft:yellow_shulker_box",
    "minecraft:yellow_stained_glass": "minecraft:yellow_stained_glass",
    "minecraft:yellow_stained_glass_pane": "minecraft:yellow_stained_glass_pane",
    "minecraft:yellow_terracotta": "minecraft:yellow_terracotta",
    "minecraft:yellow_wool": "minecraft:yellow_wool",
    "minecraft:zoglin": "minecraft:zoglin",
    "minecraft:zombie": "minecraft:zombie",
    "minecraft:zombie_head": "minecraft:zombie_head",
    "minecraft:zombie_horse": "minecraft:zombie_horse",
    "minecraft:zombie_villager": "minecraft:zombie_villager",
    "minecraft:zombie_wall_head": "minecraft:zombie_wall_head",
    "minecraft:zombified_piglin": "minecraft:zombified_piglin",
}


def _block_state_to_item_id(block_state: str) -> str:
    """Convert a block state name to an item ID.

    E.g. "minecraft:oak_stairs[facing=north,half=bottom,shape=straight]"
    → "minecraft:oak_stairs"
    """
    base = block_state.split("[")[0] if "[" in block_state else block_state
    return BLOCK_TO_ITEM.get(base, base)


# P2-13：按 (path → (mtime, sha256)) 缓存文件 hash——同一文件在 TTL 窗口内
# 不重复读全文件（parse_file 每次调用都会算 hash，即使缓存命中）。
_file_hash_cache: dict[str, tuple[float, str]] = {}


def _file_sha256(path: str) -> str:
    try:
        st = os.stat(path)
        cached = _file_hash_cache.get(path)
        if cached and cached[0] == st.st_mtime:
            return cached[1]
    except OSError:
        pass
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    digest = h.hexdigest()
    try:
        _file_hash_cache[path] = (os.stat(path).st_mtime, digest)
    except OSError:
        pass
    return digest


class ParsedProjection:
    """Fully parsed .litematic data.

    ⚠️ 坐标口径（坐标铁律，见 docs/dev/map-art-重构方案-2026-10-28.md §三）：
    `layers` / `regions[*]["offset"]` 里的坐标一律是 **0-based 相对坐标**
    （相对全局原点 = 所有 region Position 逐轴最小值），世界坐标 = origin + 相对。
    2026-10-28 B9 修复前，`layers` 存的是 `region.Position + 局部坐标`（既不是相对也不是
    世界坐标），且 `get_layer_blocks` 固定减「第一个 region 的 Position」→ 多 region 必错位。
    """

    def __init__(self):
        self.name: str = ""
        self.author: str = ""
        self.description: str = ""
        self.total_volume: int = 0
        self.total_blocks: int = 0
        # name → {size, position(原始), offset(相对全局原点的偏移), palette, block_count}
        self.regions: dict[str, dict] = {}
        self.materials: dict[str, int] = {}  # item_id → count
        # y(相对全局原点) → [(x_rel, y_rel, z_rel, block_state)]
        self.layers: dict[int, list[tuple[int, int, int, str]]] = {}
        # B9：全局原点（所有 region Position 逐轴最小值；单 region 时 == 该 region 的 Position）
        self.base_position: dict[str, int] = {"x": 0, "y": 0, "z": 0}
        # B9：region 名 → 相对全局原点的偏移（= 自身 Position - base_position）
        self.region_offsets: dict[str, dict[str, int]] = {}


# ──────────────────────────────────────────────
# 纯函数：region 解码 / 坐标归一化（不依赖 nbtlib 具体类型，便于单测直接喂 dict）
# ──────────────────────────────────────────────

def _region_geometry(region_data) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """读一个 region 的 Size/Position，并把负尺寸归一化成正尺寸。

    Litematica 允许负的 Size（表示从 Position 反向延伸）：`sx<0` 等价于
    `sx=-sx, px=px+sx`（旧实现同样处理，行为保持不变）。

    Returns: ((sx, sy, sz), (px, py, pz)) —— 尺寸均非负，Position 已按负尺寸平移。
    """
    size = region_data.get("Size", {}) or {}
    position = region_data.get("Position", {}) or {}
    sx = int(size.get("x", 0) or 0)
    sy = int(size.get("y", 0) or 0)
    sz = int(size.get("z", 0) or 0)
    px = int(position.get("x", 0) or 0)
    py = int(position.get("y", 0) or 0)
    pz = int(position.get("z", 0) or 0)
    if sx < 0:
        sx, px = -sx, px + sx
    if sy < 0:
        sy, py = -sy, py + sy
    if sz < 0:
        sz, pz = -sz, pz + sz
    return (sx, sy, sz), (px, py, pz)


def _palette_names(palette) -> list[str]:
    """BlockStatePalette → 名称列表（保留 Properties，如 `oak_stairs[facing=north]`）。"""
    names: list[str] = []
    for entry in palette or []:
        name = str(entry.get("Name", "minecraft:air"))
        props = entry.get("Properties", {})
        if props:
            prop_str = ",".join(f"{k}={v}" for k, v in props.items())
            names.append(f"{name}[{prop_str}]")
        else:
            names.append(name)
    return names


def _decode_region_states(region_name: str, block_states_raw,
                           palette_names: list[str], expected_volume: int) -> list[int]:
    """解码单个 region 的位流（含 nbtlib Long → int 双保险 + 长度校验）。"""
    if expected_volume <= 0 or expected_volume > MAX_REGION_VOLUME:
        raise ValueError(
            f"region {region_name} 体积非法或过大: {expected_volume}（上限 {MAX_REGION_VOLUME}）"
        )
    palette_bits = max(2, math.ceil(math.log2(max(len(palette_names), 1))))
    # ⚠️ 2026-08-18 双保险：先显式转 int 再传解码器——实测 nbtlib LongArray
    # 在解码函数内部 `[int(x) for x in raw_data]` 转换后结果仍异常（全 0，
    # 外部先转 int 再传则正常 474538 块）→ 在此处先转 int 列表。
    try:
        block_states_int = [int(x) for x in block_states_raw]
    except Exception:
        block_states_int = block_states_raw

    block_indices = _decode_block_states(block_states_int, palette_bits, expected_volume)
    # P2-22：解码长度校验——数据不足时静默截断会导致"解析成功但缺块"
    if len(block_indices) < expected_volume:
        logger.warning(
            "Region %s block states incomplete: %d/%d（投影可能损坏）",
            region_name, len(block_indices), expected_volume,
        )
    return block_indices


def _build_parsed_from_regions(regions, parsed: ParsedProjection) -> ParsedProjection:
    """把 NBT `Regions` 结构（dict / nbtlib Compound 均可）解析进 `parsed`（纯逻辑）。

    **B9 根因修复**：每个 region 用【自身 Position】换算相对坐标，再统一减去全局原点
    （= 所有 region Position 逐轴最小值）归一化到 0-based。旧实现把 `Position + 局部坐标`
    直接当坐标用，且 `get_layer_blocks` 固定减第一个 region 的 Position → 多 region 投影
    必然错位（第二个 region 的块全部偏移到第一个 region 的坐标系里，重叠/越界）。

    单 region：全局原点 == 该 region 的 Position、偏移恒为 (0,0,0) →
    `layers` 与旧实现逐块一致（旧实现存 px+x，新实现存 x；`get_layer_blocks` 输出不变）。

    两趟处理（先只读 Size/Position 算全局框架，再逐 region 解码）→ 不会同时持有
    所有 region 的 block_indices，峰值内存与旧实现相当。
    """
    # 重置（便于同一 parsed 复用/单测多次调用）
    parsed.regions = {}
    parsed.materials = {}
    parsed.layers = {}
    parsed.region_offsets = {}

    geoms: list[tuple[str, object, tuple[int, int, int], tuple[int, int, int]]] = []
    total_volume = 0
    for region_name, region_data in (regions or {}).items():
        size, position = _region_geometry(region_data)
        sx, sy, sz = (int(size[0]), int(size[1]), int(size[2]))
        if sx <= 0 or sy <= 0 or sz <= 0:
            raise ValueError(f"region {region_name} 尺寸非法: {(sx, sy, sz)}")
        volume = sx * sy * sz
        if volume > MAX_REGION_VOLUME:
            raise ValueError(
                f"region {region_name} 体积过大: {volume}（上限 {MAX_REGION_VOLUME}）"
            )
        total_volume += volume
        if total_volume > MAX_TOTAL_VOLUME:
            raise ValueError(f"投影总体积过大: 超过上限 {MAX_TOTAL_VOLUME}")
        geoms.append((str(region_name), region_data, size, position))

    if geoms:
        base = {
            "x": min(g[3][0] for g in geoms),
            "y": min(g[3][1] for g in geoms),
            "z": min(g[3][2] for g in geoms),
        }
    else:
        base = {"x": 0, "y": 0, "z": 0}
    parsed.base_position = base

    for region_name, region_data, (sx, sy, sz), (px, py, pz) in geoms:
        # 相对全局原点的偏移：多 region 各自平移，单 region 恒为 (0,0,0)
        offset = {"x": px - base["x"], "y": py - base["y"], "z": pz - base["z"]}
        parsed.region_offsets[region_name] = offset

        palette_names = _palette_names(region_data.get("BlockStatePalette", []))
        expected_volume = sx * sy * sz
        block_indices = _decode_region_states(
            region_name, region_data.get("BlockStates", []), palette_names, expected_volume)

        parsed.regions[region_name] = {
            "size": {"x": sx, "y": sy, "z": sz},
            # ⚠️ position 保留【原始值】：创建任务时的原点校验（api/routers/build_map_art.py
            # P2-12）读它判断投影是否已平移到 (0,0,0)，不能写成归一化后的 0。
            "position": {"x": px, "y": py, "z": pz},
            "offset": dict(offset),
            "palette": palette_names,
            "block_count": len(block_indices),
        }

        if sx <= 0 or sy <= 0 or not block_indices:
            continue  # 空 region（尺寸为 0 / 无方块数据）→ 只登记元数据

        for idx, palette_idx in enumerate(block_indices):
            if palette_idx >= len(palette_names):
                continue
            block_name = palette_names[palette_idx]
            if block_name == "minecraft:air":
                continue

            # 3D index → 局部坐标（2026-08-14 修复：Litematica 存储顺序为 x→y→z，
            # 即 x 最快、y 次之、z 最慢；旧代码写成 x→z→y 会在多层(y>1)投影时错位）
            x = idx % sx
            y = (idx // sx) % sy
            z = idx // (sx * sy)

            # 局部坐标 → 相对全局原点（0-based）
            rel_x = offset["x"] + x
            rel_y = offset["y"] + y
            rel_z = offset["z"] + z

            # Material count
            item_id = _block_state_to_item_id(block_name)
            parsed.materials[item_id] = parsed.materials.get(item_id, 0) + 1

            # Layer grouping（按相对 Y 分组：多 region 不同高度也不会混层）
            parsed.layers.setdefault(rel_y, []).append((rel_x, rel_y, rel_z, block_name))

    return parsed


def _layer_blocks(parsed: ParsedProjection, layer_index: int, layer_height: int = 6,
                  origin_x: int = 0, origin_y: int = 0, origin_z: int = 0
                  ) -> list[tuple[int, int, int, str]]:
    """从已解析的 layers 取指定层，换算成世界坐标（纯函数，便于单测）。

    `parsed.layers` 已是 0-based 相对坐标（`_build_parsed_from_regions` 归一化过）→
    这里只做 `origin + 相对`；不再需要减「某个 region 的 Position」（B9 前的错位来源）。
    """
    result: list[tuple[int, int, int, str]] = []
    y_start = layer_index * layer_height
    y_end = y_start + layer_height
    for y_offset, blocks in (parsed.layers or {}).items():
        if y_start <= y_offset < y_end:
            for (rel_x, rel_y, rel_z, block_state) in blocks:
                result.append((
                    origin_x + rel_x,
                    origin_y + rel_y,
                    origin_z + rel_z,
                    block_state,
                ))
    return result


class LitematicaParser:
    """Parses .litematic files with TTLCache."""

    _cache: TTLCache = TTLCache(maxsize=16, ttl=3600)

    @classmethod
    async def parse_file(cls, file_path: str) -> ParsedProjection:
        """Parse a .litematic file and return structured data.

        P2-18 优化：解析体（gzip 解压 + nbtlib + 全量遍历）是 CPU/IO 密集的
        同步代码，改到线程池执行（asyncio.to_thread），避免大投影阻塞 event loop。
        """
        # Check cache（sha256 读文件较快，留主线程）
        file_hash = _file_sha256(file_path)
        if file_hash in cls._cache:
            logger.debug("Litematica cache hit: %s", file_path)
            return cls._cache[file_hash]

        logger.info("Parsing litematic: %s", file_path)
        parsed = await asyncio.to_thread(cls._parse_file_sync, file_path)

        # Cache（cachetools TTLCache 内部有锁，线程安全）
        cls._cache[file_hash] = parsed
        logger.info("Parsed litematic: %d blocks, %d materials, %d layers",
                     parsed.total_blocks, len(parsed.materials), len(parsed.layers))
        return parsed

    @classmethod
    def _parse_file_sync(cls, file_path: str) -> ParsedProjection:
        """Synchronous parse body (runs in worker thread via to_thread)."""
        parsed = ParsedProjection()

        # Read NBT（限制解压后字节数，防 gzip 炸弹；超出上限直接拒绝解析）
        with gzip.open(file_path, "rb") as f:
            raw = f.read(MAX_DECOMPRESSED_BYTES + 1)
        if len(raw) > MAX_DECOMPRESSED_BYTES:
            raise ValueError(
                f"投影解压后体积超过上限 {MAX_DECOMPRESSED_BYTES} 字节，已拒绝解析"
            )
        nbt_data = nbtlib.File.parse(io.BytesIO(raw))

        # Metadata
        metadata = nbt_data.get("Metadata", {})
        parsed.name = str(metadata.get("Name", ""))
        parsed.author = str(metadata.get("Author", ""))
        parsed.description = str(metadata.get("Description", ""))
        parsed.total_volume = int(metadata.get("TotalVolume", 0))
        parsed.total_blocks = int(metadata.get("TotalBlocks", 0))

        # Regions（2026-10-28 B9：解码 + 坐标归一化的纯逻辑抽到 _build_parsed_from_regions，
        # 便于无 nbtlib 环境用构造 dict 单测；此处只负责读 NBT 后委派）
        _build_parsed_from_regions(nbt_data.get("Regions", {}), parsed)
        return parsed

    @classmethod
    async def get_projection_info(cls, file_path: str,
                                    origin_x: int = 0, origin_y: int = 0,
                                    origin_z: int = 0) -> ProjectionInfo:
        """Get projection metadata (aligns with Java LitematicaAdapter.getProjectionInfo)."""
        parsed = await cls.parse_file(file_path)
        # 2026-10-28 B9：尺寸 = 所有 region 的【包围盒】（max(Position+Size) - min(Position)），
        # 与 parse_file 里 layers 的 0-based 相对坐标口径一致。
        # 单 region：包围盒恒等于该 region 的 Size（旧实现 max(size) 也是同一个值）→ 行为不变。
        # 旧实现只取 max(各 region 的 Size)、完全不看 Position → 多 region 时尺寸偏小/错位。
        size_x, size_y, size_z = cls.bounding_size(parsed)
        # ⚠️ 2026-08-18：metadata 的 TotalBlocks/TotalVolume 可能为 0（部分导出工具
        # 不写这两个字段，实测 schematic_part_1_2.litematic TotalBlocks=0 但实际
        # 474538 块）→ 以解析出的实际方块数/体积为准，避免任务 total_blocks=0。
        total_blocks = sum(len(blks) for blks in parsed.layers.values())
        total_volume = sum(r["size"]["x"] * r["size"]["y"] * r["size"]["z"]
                           for r in parsed.regions.values())
        return ProjectionInfo(
            name=parsed.name,
            author=parsed.author,
            description=parsed.description,
            total_blocks=total_blocks or parsed.total_blocks,
            total_volume=total_volume or parsed.total_volume,
            size_x=size_x,
            size_y=size_y,
            size_z=size_z,
            region_count=len(parsed.regions),
            region_names=list(parsed.regions.keys()),
            origin_x=origin_x,
            origin_y=origin_y,
            origin_z=origin_z,
            file_path=file_path,
        )

    @staticmethod
    def bounding_size(parsed: ParsedProjection) -> tuple[int, int, int]:
        """所有 region 的包围盒尺寸（逐轴 `max(Position+Size) - min(Position)`）。

        单 region 恒等于该 region 的 Size；无 region 时 (0, 0, 0)。
        与 `_build_parsed_from_regions` 的全局原点（min Position）配套：
        layers 的相对坐标范围就是 `[0, bounding_size)`。
        """
        regions = list((parsed.regions or {}).values())
        if not regions:
            return 0, 0, 0

        def _axis(key: str) -> int:
            lo = 0
            hi = 0
            for i, region in enumerate(regions):
                pos = int((region.get("position") or {}).get(key, 0) or 0)
                size = int((region.get("size") or {}).get(key, 0) or 0)
                if i == 0:
                    lo, hi = pos, pos + size
                else:
                    lo = min(lo, pos)
                    hi = max(hi, pos + size)
            return hi - lo

        return _axis("x"), _axis("y"), _axis("z")

    @classmethod
    async def get_material_requirements(cls, file_path: str) -> list[ProjectionMaterialRequirement]:
        """Get material requirements (aligns with Java getMaterialRequirements)."""
        parsed = await cls.parse_file(file_path)
        return [
            ProjectionMaterialRequirement(
                item_id=item_id,
                display_name=item_id.split(":")[-1].replace("_", " ").title(),
                count=count,
            )
            for item_id, count in parsed.materials.items()
        ]

    @classmethod
    async def get_layer_blocks(cls, file_path: str, layer_index: int,
                                layer_height: int = 6,
                                origin_x: int = 0, origin_y: int = 0,
                                origin_z: int = 0) -> list[tuple[int, int, int, str]]:
        """Get blocks for a specific layer (world coordinates).

        Returns [(world_x, world_y, world_z, block_state), ...]

        2026-10-28 B9 修复：`parsed.layers` 已是 **0-based 相对坐标**（parse_file 里
        按每个 region 自身的 Position 换算，再减去全局原点 = 所有 region Position 的最小值），
        所以这里只需 `origin + 相对`。旧实现固定减「第一个 region 的 Position」——
        多 region 投影时第二个 region 的块会整体平移错位（重叠/越界），单 region 时
        `origin + (Position+局部 - Position) ≡ origin + 局部`，输出逐块一致（回归红线）。
        """
        parsed = await cls.parse_file(file_path)
        return _layer_blocks(parsed, layer_index, layer_height, origin_x, origin_y, origin_z)


def _decode_block_states(raw_data, bits_per_entry: int, expected_count: int) -> list[int]:
    """Decode bit-packed block states array.

    ⚠️ 2026-08-14 修复（核心 bug）：Minecraft 1.16+ 的 BlockStates 是**跨 long 连续
    bit 流**（SimpleBitStorage.get()：bitIndex = index*bits，longIndex = bitIndex>>6，
    offset = bitIndex&63，一个值可能横跨两个相邻 long）。旧实现按 `64//bits` 每 long
    独立解、丢弃每 long 末尾余数位——当 bits 不整除 64 时（如 bits=3），从第
    floor(64/bits)+1 个值起全部错位，导致图案错乱 + 材料统计错误 + 末尾缺块。

    ⚠️ 2026-08-18 修复（实测投影解析空）：nbtlib Long 对象直接做位运算（>>/&/|）
    结果异常（解码全 0 / 错乱，转 int 后正常：474538 块解出 47 万非 air）——
    入口统一转成 int 列表，确保位运算在原生 int 上进行。
    """
    if expected_count < 0 or expected_count > MAX_REGION_VOLUME:
        raise ValueError(f"方块数量过大: {expected_count}（上限 {MAX_REGION_VOLUME}）")
    if not raw_data:
        return [0] * expected_count
    if bits_per_entry <= 0:
        return [0] * expected_count
    # 2026-08-18：nbtlib Long → 原生 int（位运算安全）
    try:
        raw_data = [int(x) for x in raw_data]
    except Exception:
        pass

    mask = (1 << bits_per_entry) - 1
    indices: list[int] = []

    for i in range(expected_count):
        bit_pos = i * bits_per_entry
        long_idx = bit_pos >> 6
        if long_idx >= len(raw_data):
            break
        v = raw_data[long_idx]
        if v < 0:
            v += 1 << 64
        offset = bit_pos & 63
        value = v >> offset
        remaining = 64 - offset
        # 一个值横跨两个相邻 long 时，拼接高位
        if remaining < bits_per_entry and long_idx + 1 < len(raw_data):
            v2 = raw_data[long_idx + 1]
            if v2 < 0:
                v2 += 1 << 64
            value |= v2 << remaining
        indices.append(value & mask)

    return indices


# ──────────────────────────────────────────────
# 投影朝向旋转（2026-08-14）
# ──────────────────────────────────────────────

def rotate_coord_2d(x: int, z: int, rotation: int, size_x: int, size_z: int) -> tuple[int, int]:
    """绕 Y 轴（从上方看）顺时针旋转投影局部坐标。

    rotation: 0=0°(北) / 1=90°(东) / 2=180°(南) / 3=270°(西)。
    投影局部坐标范围 x∈[0,size_x), z∈[0,size_z)；旋转后落回非负象限：
      - 90° 顺时针：x' = size_z-1-z, z' = x（宽↔深互换）
      - 180°        ：x' = size_x-1-x, z' = size_z-1-z
      - 270° 顺时针 ：x' = z, z' = size_x-1-x
    """
    if rotation == 1:
        return size_z - 1 - z, x
    if rotation == 2:
        return size_x - 1 - x, size_z - 1 - z
    if rotation == 3:
        return z, size_x - 1 - x
    return x, z


def rotate_layers(
    layers: dict[int, list[tuple[int, int, int, str]]],
    rotation: int,
    size_x: int,
    size_z: int,
) -> dict[int, list[tuple[int, int, int, str]]]:
    """按朝向旋转投影层（y 分组坐标表），返回旋转后的新层。

    仅旋转 X/Z 平面坐标，Y（层高）不变；rotation 为 0 时原样返回。
    入参 `layers` 必须是 0-based 相对坐标（`parse_file` 已保证，见 B9 修复），
    尺寸用 `LitematicaParser.bounding_size(parsed)` 的 X/Z。
    调用方需同步把尺寸互换（90°/270°时宽深互换）后再落库。
    """
    rotation = int(rotation or 0) % 4
    if not rotation:
        return layers
    out: dict[int, list[tuple[int, int, int, str]]] = {}
    for y, blocks in layers.items():
        rotated: list[tuple[int, int, int, str]] = []
        for wx, wy, wz, block_id in blocks:
            nx, nz = rotate_coord_2d(wx, wz, rotation, size_x, size_z)
            rotated.append((nx, wy, nz, block_id))
        out[y] = rotated
    return out

"""投影建造 2.0 核心层（纯 Python；不依赖 DB / FastAPI 路由）。

包含：
  - ``planner3d``：3D 分层纯函数（group_by_layer / layer_order / split_into_layers /
    summarize_layers / split_state / normalize_target）。
  - ``coordinator3d``：``ProjectionBuildCoordinator3D``（逐层 load→start→锚点走位→层完成→
    下一层；``allow_scaffold`` 开关；``unreachable`` 报告）。
  - ``runner``：``ProjectionBuildRunner`` + ``RUNNERS`` 注册表（供 router 用）。
"""
from .planner3d import (
    group_by_layer,
    layer_order,
    normalize_target,
    normalize_targets,
    split_into_layers,
    split_state,
    summarize_layers,
)
from .coordinator3d import Coordinator3DReport, ProjectionBuildCoordinator3D
from .runner import (
    RUNNERS,
    ProjectionBuildRunner,
    drop_runner,
    get_runner,
    register_runner,
)

__all__ = [
    # planner3d
    "group_by_layer",
    "layer_order",
    "split_into_layers",
    "summarize_layers",
    "split_state",
    "normalize_target",
    "normalize_targets",
    # coordinator3d
    "ProjectionBuildCoordinator3D",
    "Coordinator3DReport",
    # runner
    "ProjectionBuildRunner",
    "RUNNERS",
    "get_runner",
    "drop_runner",
    "register_runner",
]

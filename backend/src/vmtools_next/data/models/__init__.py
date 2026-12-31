"""ORM models package — import all submodules to register tables with Base.metadata."""
from vmtools_next.data.models.warehouse import (  # noqa: F401
    WarehouseModel, MaterialItemModel, ContainerItemModel,
    ScanStatusModel, StorageZoneModel,
    WarehouseScanSnapshotModel, WarehouseScanComparisonModel,
)
from vmtools_next.data.models.auth import (  # noqa: F401
    UserModel, OrganizationModel, WarehouseGroupModel,
)
from vmtools_next.data.models.logistics import (  # noqa: F401
    MccBotModel, LogisticsWaypointModel, LogisticsDropPointModel,
    LogisticsTaskTemplateModel, LogisticsTaskRunModel, LogisticsTaskLogModel,
    OperationLogModel,
)
from vmtools_next.data.models.build import (  # noqa: F401
    BuildTaskModel, BuildLayerModel,
)
from vmtools_next.data.models.build_map_art import (  # noqa: F401
    MapArtTask, MapArtMaterial, MapArtBotAssignment, MapArtBlockState,
    MapArtTaskProgress,
    # 2026-10-28 B10 修复：补齐其余 5 个表类的 re-export——此前只导出 5 个，
    # `from vmtools_next.data.models import MapArtSupplyBox` 会 ImportError。
    MapArtSupplyBox, MapArtSupplyTemplate, MapArtSupplyWarehouse,
    MapArtFoodBox, MapArtGlobalConfig,
)
from vmtools_next.data.models.mcc_session import MccMcpSessionModel  # noqa: F401
from vmtools_next.data.models.plugin import (  # noqa: F401
    PluginStateModel, PluginBotStateModel,
)
from vmtools_next.data.models.monitor import (  # noqa: F401
    AlertRuleModel, AlertHistoryModel, MetricsSnapshotModel,
)
from vmtools_next.data.models.player_tracking import PlayerTrackingOwnerModel  # noqa: F401
from vmtools_next.data.models.lixiangxiang import (  # noqa: F401
    OrganizationInfoModel, MemberModel, LxBaseModel,
    GalleryCategoryModel, GalleryImageModel,
)
from vmtools_next.data.models.fashion import (  # noqa: F401
    FashionIdentityModel, FashionCatalogModel,
    FashionLoadoutModel, FashionAssetModel,
    FashionWardrobeModel,
    FashionWalletModel, FashionOwnershipModel,
    FashionMangoTransactionModel,
)
# 调度中心（2026-12-11 契约二）：服务器维护状态 / 探活历史 / AFK / 任务队列 / Bot 状态快照
from vmtools_next.data.models.dispatch import (  # noqa: F401
    DispatchServerStatus, DispatchProbeHistory, DispatchBotAfk,
    DispatchTaskQueue, BotStatusSnapshot,
)
# 投影建造 2.0（2026-12-16）：3D 多层 + blockstate 投影建造任务
from vmtools_next.data.models.projection_build import ProjectionBuildTask  # noqa: F401
# 芒果方块链接导航 & 我的 Mod 下载/更新公告
from vmtools_next.data.models.community import (  # noqa: F401
    MangoLinkModel, ModItemModel, ModAnnouncementModel,
)
# 容器调试标记多端同步
from vmtools_next.data.models.container_debug import (  # noqa: F401
    ContainerDebugStateModel,
)
# 合作房间（R3 合作标记区）
from vmtools_next.data.models.coop_room import (  # noqa: F401
    CoopRoomModel,
    CoopRoomMemberModel,
    CoopRoomZoneModel,
    CoopRoomCompletedModel,
)
# Mod 设置多设备同步（R10）
from vmtools_next.data.models.mod_settings import ModUserSettingsModel  # noqa: F401
# 综合物资中心（ACE-C）：物流点/容器/库存流水/低库存规则/运输任务
from vmtools_next.data.models.material_center import (  # noqa: F401
    MaterialPointModel,
    MaterialPointContainerModel,
    StockMovementModel,
    MaterialTransportRuleModel,
    MaterialTransportJobModel,
)

__all__ = [
    # warehouse
    "WarehouseModel", "MaterialItemModel", "ContainerItemModel",
    "ScanStatusModel", "StorageZoneModel",
    "WarehouseScanSnapshotModel", "WarehouseScanComparisonModel",
    # auth
    "UserModel", "OrganizationModel", "WarehouseGroupModel",
    # logistics
    "MccBotModel", "LogisticsWaypointModel", "LogisticsDropPointModel",
    "LogisticsTaskTemplateModel", "LogisticsTaskRunModel", "LogisticsTaskLogModel",
    "OperationLogModel",
    # build
    "BuildTaskModel", "BuildLayerModel",
    # build_map_art（全部 10 个表类，B10 补齐；索引文档写「9 张表」，实际含
    # global_config / task_progress 共 10 个 ORM 类）
    "MapArtTask", "MapArtMaterial", "MapArtBotAssignment", "MapArtBlockState",
    "MapArtTaskProgress", "MapArtSupplyBox", "MapArtSupplyTemplate",
    "MapArtSupplyWarehouse", "MapArtFoodBox", "MapArtGlobalConfig",
    # mcc session
    "MccMcpSessionModel",
    # plugin
    "PluginStateModel",
    # monitor
    "AlertRuleModel", "AlertHistoryModel", "MetricsSnapshotModel",
    # player tracking
    "PlayerTrackingOwnerModel",
    # lixiangxiang
    "OrganizationInfoModel", "MemberModel", "LxBaseModel",
    "GalleryCategoryModel", "GalleryImageModel",
    # fashion
    "FashionIdentityModel", "FashionCatalogModel",
    "FashionLoadoutModel", "FashionAssetModel",
    "FashionWardrobeModel",
    "FashionWalletModel", "FashionOwnershipModel",
    "FashionMangoTransactionModel",
    # dispatch（调度中心）
    "DispatchServerStatus", "DispatchProbeHistory", "DispatchBotAfk",
    "DispatchTaskQueue", "BotStatusSnapshot",
    # projection_build（投影建造 2.0）
    "ProjectionBuildTask",
    # community（芒果方块链接 & 我的 Mod / 公告）
    "MangoLinkModel", "ModItemModel", "ModAnnouncementModel",
    # container_debug（容器调试标记多端同步）
    "ContainerDebugStateModel",
    # coop_room（合作房间 / 合作标记区）
    "CoopRoomModel", "CoopRoomMemberModel", "CoopRoomZoneModel", "CoopRoomCompletedModel",
    # mod_settings（Mod 设置多设备同步）
    "ModUserSettingsModel",
    # material_center（综合物资中心 ACE-C）
    "MaterialPointModel", "MaterialPointContainerModel", "StockMovementModel",
    "MaterialTransportRuleModel", "MaterialTransportJobModel",
]

"""综合物资中心（ACE-C）· 核心服务层。

- ``ledger``          库存台账 / 预留 / 在途 / 可用量 / 扫描对账 / 失败退账
- ``machine_monitor`` 红石灯亮灭判定 / 拉杆开关 / 输入输出箱缺料堵料 / TPA 挂假人
- ``transport_engine`` 低库存规则评估 / 运输任务状态机 / 急停 / Bot 当前动作文本

**不包含自动合成、自动采集**（用户：「C 除了不碰自动合成给他做完」）。
"""
from . import ledger, machine_monitor, transport_engine

__all__ = ["ledger", "machine_monitor", "transport_engine"]

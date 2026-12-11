"""播种记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SeedService(BaseModuleService):
    MODULE = "seed"
    ENTITY = "播种记录"
    OPERATION_TERM = "确认播种"
    ACTION_HOLD = None
    LIST_FIELDS = ["播种日期", "田块编号", "种子品种", "播种量斤", "播种方式", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["播种日期", "田块编号", "种子品种", "播种量斤"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认播种": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def relate_seasonplan(self, seed_id: int) -> dict:
        """种子选型播种 → 种植计划关联：从播种记录反查相关种植计划。"""
        from app.store import store
        seed = store.find(self.MODULE, seed_id)
        if not seed:
            return {"ok": False, "error": f"播种记录 {seed_id} 不存在"}
        plans = store.rows("seasonplan")
        variety = seed.get("种子品种", "")
        related = [p for p in plans if variety.casefold() in (p.get("耕种方案", "").casefold())]
        return {
            "ok": True,
            "seed_variety": variety,
            "seed_date": seed.get("播种日期"),
            "plan_count": len(related),
            "plans": related[:5],
        }

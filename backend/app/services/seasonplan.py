"""季末计划领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

领工链路：两个田的经办从各自季末计划提交同一班组同一时段的领工请求，
班组人手只有一份，先提交的一方取得凭据，另一方进入待排；重复提交同一次
领工请求只返回同一次办理结果（幂等）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seedcorrect import HELD_ASSIGN_STATUSES


class SeasonplanService(BaseModuleService):
    MODULE = "seasonplan"
    ENTITY = "季末计划"
    OPERATION_TERM = "发布计划"
    ACTION_HOLD = {'action': '发布计划', 'source': 'change', 'match_field': '生效版本', 'source_status': '待确认', 'message': '本季还有待确认的变更单，请先签收变更。'}
    LIST_FIELDS = ["季度名称", "耕种方案", "植保方案", "收割方案", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["季度名称", "耕种方案", "植保方案"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布计划": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def requisition_crew(self, plan_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """季末计划 → 领工：提交班组时段领工请求并办理。

        办理结果回写播种待办，并关联实际采用的品种。同一领工请求重复
        提交时返回首次办理结果，不重复派班。
        """
        from app.store import store
        crew = str(payload.get("班组编号", "")).strip()
        slot = str(payload.get("作业时段", "")).strip()
        field_no = str(payload.get("田块编号", "")).strip()
        variety = str(payload.get("采用品种", "")).strip()
        if not crew or not slot or not field_no or not variety:
            return {"ok": False, "error": "领工请求缺少班组编号、作业时段、田块编号或采用品种"}
        with store.edit_many(["seasonplan", "laborassign", "seed"]):
            plan = store.find(self.MODULE, plan_id)
            if plan is None:
                return {"ok": False, "error": f"季末计划 {plan_id} 不存在或已归档"}
            # 幂等：同一份领工请求（同计划/班组/时段/田块）重复提交只回同一次结果。
            existing = self._find_existing_requisition(plan_id, crew, slot, field_no)
            if existing is not None:
                return {
                    "ok": True,
                    "idempotent": True,
                    "message": "该领工请求已办理，返回同一次办理结果",
                    "assignment": existing,
                }
            assignment = self._build_assignment(plan, crew, slot, field_no, variety, payload)
            taken = any(
                str(r.get("班组编号", "")).strip() == crew
                and str(r.get("作业时段", "")).strip() == slot
                and r.get("status") in HELD_ASSIGN_STATUSES
                for r in store.rows("laborassign")
            )
            if taken:
                assignment["status"] = "待排"
                assignment["pending"] = True
                assignment["abnormal"] = False
                result_msg = "班组时段已被另一田领走，本请求待排"
            else:
                assignment["status"] = "已派班"
                assignment["pending"] = False
                assignment["abnormal"] = False
                result_msg = "已取得班组人手，领工凭据生效"
            store.rows("laborassign").append(assignment)
            self._write_back_seed_todo(field_no, variety, assignment, result_msg)
            plan["最近领工结果"] = result_msg
            plan["最近领工派班编号"] = assignment["派班编号"]
            return {
                "ok": True,
                "idempotent": False,
                "message": result_msg,
                "assignment": assignment,
            }

    def _find_existing_requisition(
        self, plan_id: int, crew: str, slot: str, field_no: str
    ) -> dict[str, Any] | None:
        from app.store import store
        for row in store.rows("laborassign"):
            if (
                str(row.get("领工来源", "")) == f"seasonplan:{plan_id}"
                and str(row.get("班组编号", "")).strip() == crew
                and str(row.get("作业时段", "")).strip() == slot
                and str(row.get("田块编号", "")).strip() == field_no
            ):
                return row
        return None

    def _build_assignment(
        self,
        plan: dict[str, Any],
        crew: str,
        slot: str,
        field_no: str,
        variety: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        from app.store import store
        rows = store.rows("laborassign")
        next_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        assign_no = f"LABO-{next_id:04d}"
        return {
            "id": next_id,
            "派班编号": assign_no,
            "田块编号": field_no,
            "班组编号": crew,
            "作业时段": slot,
            "采用品种": variety,
            "依据记录": str(payload.get("依据记录", "")).strip(),
            "凭据用途": str(payload.get("凭据用途", "到田观察农事")).strip(),
            "关联更正联": str(payload.get("关联更正联", "")).strip(),
            "领工来源": f"seasonplan:{plan['id']}",
            "登记编号": assign_no,
            "负责人": plan.get("负责人", ""),
            "生效版本": plan.get("生效版本", ""),
            "备注说明": f"由季末计划 {plan.get('登记编号', plan['id'])} 提交领工",
        }

    def _write_back_seed_todo(
        self,
        field_no: str,
        variety: str,
        assignment: dict[str, Any],
        result_msg: str,
    ) -> None:
        """办理结果回写播种待办，并关联实际采用的品种。"""
        from app.store import store
        for seed in store.rows("seed"):
            if str(seed.get("田块编号", "")).strip() != field_no:
                continue
            seed["实际采用品种"] = variety
            seed["待办说明"] = f"[{assignment['派班编号']}] {result_msg}"
            seed["待办关联派班"] = assignment["派班编号"]
            seed["pending"] = assignment.get("pending", False)

"""派班安排领域服务。

一张派班安排就是一张领工凭据：哪个班组、什么时段、到哪块田、凭哪条品种记录出发。
核心约束：
1. 同一班组同一时段只能被一方领到人手（两田并发提交时先到先得，另一方待排）；
2. 播种更正后新建安排只能引用本田已确认的晚熟记录；
3. 已经实际完成的观察保留原品种与时间，不可改、不可撤。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seedcorrect import DONE_ASSIGN_STATUS, HELD_ASSIGN_STATUSES


class LaborAssignService(BaseModuleService):
    MODULE = "laborassign"
    ENTITY = "派班安排"
    OPERATION_TERM = "派班"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "派班编号", "田块编号", "班组编号", "作业时段", "采用品种",
        "依据记录", "凭据用途", "关联更正联", "领工来源", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["派班编号", "田块编号", "班组编号", "作业时段", "采用品种", "依据记录"]
    STATUS_ORDER = ["待排", "已派班", "待出发", "补核保留", "待重排", "观察完成", "已撤回"]
    ACTION_RULES = {
        "提交派班": "待排",
        "确认派班": "已派班",
        "登记出发": "待出发",
        "完成观察": "观察完成",
        "撤回安排": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回安排"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 新建安排走同一把写锁，保证两个经办同时提交时班组占用判定互斥。
        from app.store import store
        with store.edit_many(["laborassign", "seed", "seedcorrect"]):
            return self._create_validated(values)

    def _create_validated(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        variety = str(values.get("采用品种", "")).strip()
        field_no = str(values.get("田块编号", "")).strip()
        # 播种更正后，新建安排只能引用本田已确认的晚熟记录。
        confirmed_late = self._confirmed_late_seed(field_no)
        if not confirmed_late:
            return None, ["本田没有已确认的晚熟播种记录，不能新建派班安排"]
        if not any(str(row.get("种子品种", "")).strip() == variety for row in confirmed_late):
            return None, [f"采用品种「{variety}」不在本田已确认的晚熟记录范围内"]
        basis = str(values.get("依据记录", "")).strip()
        if not any(
            str(row.get("登记编号", "")) == basis or str(row.get("id")) == basis
            for row in confirmed_late
        ):
            return None, [f"依据记录「{basis}」不是本田已确认的晚熟记录"]
        rows = self._module_rows()
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        # 班组时段互斥：已被占用则只能排队，不能重复领人。
        if self._crew_slot_taken(values, exclude_id=None):
            entry["status"] = "待排"
            entry["pending"] = True
            entry["abnormal"] = False
            entry["备注说明"] = (entry.get("备注说明") or "") + "（班组时段已被占用，待排）"
        else:
            entry["status"] = "已派班"
            entry["pending"] = False
            entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _module_rows(self) -> list[dict[str, Any]]:
        from app.store import store
        return store.rows(self.MODULE)

    def _confirmed_late_seed(self, field_no: str) -> list[dict[str, Any]]:
        """本田已确认、且记录本身就是晚熟的播种记录。

        更正前的旧早熟记录即使被回写了「实际采用品种」，其基础品种仍是
        早熟，不得作为更正后新安排的依据；只能引用更正后新建的晚熟记录。
        """
        from app.store import store
        result = []
        for row in store.rows("seed"):
            if row.get("status") != "已确认":
                continue
            if str(row.get("田块编号", "")).strip() != field_no:
                continue
            base_variety = str(row.get("种子品种", ""))
            actual_variety = str(row.get("实际采用品种") or base_variety)
            if "晚熟" in base_variety and "晚熟" in actual_variety:
                result.append(row)
        return result

    def _crew_slot_taken(self, values: dict[str, Any], exclude_id: int | None) -> bool:
        crew = str(values.get("班组编号", "")).strip()
        slot = str(values.get("作业时段", "")).strip()
        for row in self._module_rows():
            if exclude_id is not None and row.get("id") == exclude_id:
                continue
            if (
                str(row.get("班组编号", "")).strip() == crew
                and str(row.get("作业时段", "")).strip() == slot
                and row.get("status") in HELD_ASSIGN_STATUSES
            ):
                return True
        return False

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "确认派班":
            from app.store import store
            with store.edit_many(["laborassign"]):
                return self._confirm_dispatch(entry_id)
        if action == "登记出发":
            from app.store import store
            with store.edit(self.MODULE):
                return self._mark_departure(entry_id)
        if action == "完成观察":
            from app.store import store
            with store.edit(self.MODULE):
                return self._complete_observation(entry_id)
        if action == "撤回安排":
            from app.store import store
            with store.edit_many(["laborassign"]):
                return self._withdraw(entry_id)
        return super().run_action(entry_id, action)

    def _confirm_dispatch(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """手动确认派班仍受班组时段互斥约束，占用未释放时不得插队领人。"""
        from app.store import store
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已派班":
            return entry, "安排已派班"
        if entry.get("status") in ("待重排", "已撤回", "观察完成"):
            return None, f"当前状态「{entry.get('status')}」不能确认派班"
        probe = {"班组编号": entry.get("班组编号", ""), "作业时段": entry.get("作业时段", "")}
        if self._crew_slot_taken(probe, exclude_id=entry_id):
            return None, "班组时段仍被其他凭据占用，本安排保持待排"
        entry["status"] = "已派班"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, "派班已确认，凭据生效"

    def _mark_departure(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        from app.store import store
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        # 撤回重排后原凭据作废，原班组不能再持它出发。
        if entry.get("status") in ("待重排", "已撤回"):
            return None, f"凭据当前为「{entry.get('status')}」，原班组不得再持它出发"
        if entry.get("status") == DONE_ASSIGN_STATUS:
            return None, "观察已实际完成，无需再出发"
        if entry.get("status") == "待出发":
            return entry, "已登记出发"
        if entry.get("status") not in ("已派班", "补核保留"):
            return None, f"当前状态「{entry.get('status')}」不能登记出发"
        entry["status"] = "待出发"
        return entry, "已登记出发，班组可到田"

    def _complete_observation(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        from app.store import store
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == DONE_ASSIGN_STATUS:
            return entry, "观察已完成，历史结果保留原品种与时间"
        if entry.get("status") not in ("已派班", "待出发", "补核保留"):
            return None, f"当前状态「{entry.get('status')}」不能登记观察完成"
        entry["status"] = DONE_ASSIGN_STATUS
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, "观察已完成，品种与时间按凭据固化保留"

    def _withdraw(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        from app.store import store
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == DONE_ASSIGN_STATUS:
            return None, "观察已实际完成，历史安排不可撤回"
        if entry.get("status") == "已撤回":
            return entry, "安排已撤回"
        entry["status"] = "已撤回"
        entry["pending"] = True
        entry["abnormal"] = True
        return entry, "派班安排已撤回"

    # ---- 查询：班组时段占用看板 ----
    def crew_slot_board(self) -> dict[str, Any]:
        from app.store import store
        rows = store.rows(self.MODULE)
        occupied = [
            {
                "派班编号": r.get("派班编号"),
                "班组编号": r.get("班组编号"),
                "作业时段": r.get("作业时段"),
                "田块编号": r.get("田块编号"),
                "status": r.get("status"),
            }
            for r in rows if r.get("status") in HELD_ASSIGN_STATUSES
        ]
        waiting = [
            {
                "派班编号": r.get("派班编号"),
                "班组编号": r.get("班组编号"),
                "作业时段": r.get("作业时段"),
                "田块编号": r.get("田块编号"),
                "status": r.get("status"),
            }
            for r in rows if r.get("status") == "待排"
        ]
        return {
            "ok": True,
            "occupied": occupied,
            "waiting": waiting,
            "occupied_count": len(occupied),
            "waiting_count": len(waiting),
        }

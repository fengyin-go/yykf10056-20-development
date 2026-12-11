"""实播品种更正联领域服务。

同一播种记录的实播品种被更正后，已经派发出去的领工作业不能直接沿用原凭据：
更正联记录原品种、更正确认品种与续办选择（保留原时段补核 / 撤回重排），
并驱动派班安排与播种待办的状态流转。

状态机：
    草稿 → 待确认 —确认更正→ 续办待选 —保留补核→ 补核保留
                          └—撤回重排→ 待重排 —重新排班→ 已重排
    任意非终态 —撤回记录→ 已撤回
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService

# 原班组仍占用人手、不允许其他田领到同一班组的派班状态。
HELD_ASSIGN_STATUSES = ("已派班", "补核保留")
# 已经实际完成的观察不可变，更正后仍保留原品种与时间。
DONE_ASSIGN_STATUS = "观察完成"


class SeedCorrectService(BaseModuleService):
    MODULE = "seedcorrect"
    ENTITY = "实播品种更正联"
    OPERATION_TERM = "确认更正"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "更正联编号", "田块编号", "播种记录编号", "原报品种", "更正品种",
        "原派班安排", "续办方式", "关联新安排", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["更正联编号", "田块编号", "播种记录编号", "原报品种", "更正品种"]
    STATUS_ORDER = ["草稿", "待确认", "续办待选", "补核保留", "待重排", "已重排", "已撤回"]
    ACTION_RULES = {
        "提交确认": "待确认",
        "确认更正": "续办待选",
        "保留补核": "补核保留",
        "撤回重排": "待重排",
        "重新排班": "已重排",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回重排", "撤回记录"]

    # ---- 通用动作骨架的定制：更正联动作要联动派班安排与播种记录 ----
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action in ("保留补核", "撤回重排", "重新排班"):
            from app.store import store
            with store.edit_many(["seedcorrect", "laborassign", "seed"]):
                if action == "保留补核":
                    return self._retain_for_recheck(entry_id)
                if action == "撤回重排":
                    return self._withdraw_for_reschedule(entry_id)
                return self._reschedule(entry_id)
        return super().run_action(entry_id, action)

    def _load_correction(self, entry_id: int) -> dict[str, Any] | None:
        from app.store import store
        return store.find(self.MODULE, entry_id)

    def _related_assign(self, correction: dict[str, Any]) -> dict[str, Any] | None:
        """通过更正联上的原派班安排编号找到原领工凭据。"""
        from app.store import store
        assign_no = correction.get("原派班安排")
        if not assign_no:
            return None
        return next(
            (row for row in store.rows("laborassign")
             if str(row.get("派班编号")) == str(assign_no)),
            None,
        )

    def _retain_for_recheck(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """路径一：保留原时段给本田补核。

        原路线仍可用于核查晚熟出苗，但原凭据不得继续签早熟农事，
        原联降级为仅供补核；同一班组此时段仍被本田占用，另一田保持待排。
        """
        from app.store import store
        correction = self._load_correction(entry_id)
        if correction is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if correction.get("status") != "续办待选":
            return None, "只有续办待选的更正联可以选择保留原时段补核"
        assignment = self._related_assign(correction)
        if assignment is None:
            return None, "更正联缺少原派班安排，无法保留原时段"
        if assignment.get("status") == DONE_ASSIGN_STATUS:
            return None, "原观察已实际完成，保留的是历史记录，无需再办补核"
        if assignment.get("status") != "已派班":
            return None, f"原派班安排当前为「{assignment.get('status')}」，不能保留补核"
        assignment["status"] = "补核保留"
        assignment["凭据用途"] = "仅限补核晚熟出苗，不得再签早熟农事"
        assignment["关联更正联"] = correction["更正联编号"]
        # 原凭据保留原品种与时间（已完成观察的历史不可变），更正品种只挂在更正联上。
        assignment["补核目标品种"] = correction["更正品种"]
        assignment["pending"] = True
        correction["status"] = "补核保留"
        correction["续办方式"] = "保留原时段补核"
        correction["pending"] = False
        correction["abnormal"] = False
        self._write_back_seed_todo(correction, "原时段保留补核，凭据仅限晚熟补核")
        return correction, "原时段已保留给本田补核，原凭据降级为仅供补核"

    def _withdraw_for_reschedule(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """路径二：撤回尚未出发的原安排，让另一田可以领本班。

        原联恢复到待重排状态，原班组不能再持它出发；新时段后续仍可从更正联查到。
        """
        from app.store import store
        correction = self._load_correction(entry_id)
        if correction is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if correction.get("status") != "续办待选":
            return None, "只有续办待选的更正联可以撤回重排"
        assignment = self._related_assign(correction)
        if assignment is None:
            return None, "更正联缺少原派班安排，无法撤回"
        if assignment.get("status") == DONE_ASSIGN_STATUS:
            return None, "原观察已实际完成，历史安排不可撤回"
        if assignment.get("status") not in ("已派班", "补核保留"):
            return None, f"原派班安排当前为「{assignment.get('status')}」，不能撤回"
        assignment["status"] = "待重排"
        assignment["凭据用途"] = "原凭据作废，不得持其出发"
        assignment["关联更正联"] = correction["更正联编号"]
        assignment["补核目标品种"] = correction["更正品种"]
        assignment["pending"] = True
        assignment["abnormal"] = True
        # 原时段释放：另一田同班组同时段的待排请求可以在此后领到人手。
        self._promote_waiting(assignment)
        correction["status"] = "待重排"
        correction["续办方式"] = "撤回原安排重新排班"
        correction["pending"] = True
        correction["abnormal"] = True
        self._write_back_seed_todo(correction, "原安排已撤回待重排，原凭据作废")
        return correction, "原安排已撤回到待重排，原班组不得再持原凭据出发"

    def _reschedule(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """重新排班：把已按晚熟记录新建的派班安排关联回更正联，续办闭环。"""
        from app.store import store
        correction = self._load_correction(entry_id)
        if correction is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if correction.get("status") != "待重排":
            return None, "只有待重排的更正联可以执行重新排班"
        new_assign_no = correction.get("关联新安排")
        if not new_assign_no:
            return None, "尚未按晚熟记录新建派班安排，不能完成重新排班"
        return self._finish_reschedule(correction, new_assign_no)

    def attach_and_reschedule(self, entry_id: int, assign_no: str) -> tuple[dict[str, Any] | None, str]:
        """挂接按晚熟记录新建的派班安排，并一步完成重新排班。"""
        from app.store import store
        with store.edit_many(["seedcorrect", "laborassign", "seed"]):
            correction = self._load_correction(entry_id)
            if correction is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if correction.get("status") != "待重排":
                return None, f"更正联当前为「{correction.get('status')}」，不能重新排班"
            return self._finish_reschedule(correction, assign_no)

    def _finish_reschedule(
        self, correction: dict[str, Any], new_assign_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        from app.store import store
        new_assign = next(
            (row for row in store.rows("laborassign")
             if str(row.get("派班编号")) == str(new_assign_no)),
            None,
        )
        if new_assign is None:
            return None, f"关联的新派班安排 {new_assign_no} 不存在"
        if new_assign.get("status") not in ("已派班", "待出发"):
            return None, f"新派班安排当前为「{new_assign.get('status')}」，不能挂接更正联"
        if str(new_assign.get("田块编号")) != str(correction.get("田块编号")):
            return None, "新安排不属于更正联所在田块，不能关联"
        new_assign["关联更正联"] = correction["更正联编号"]
        correction["关联新安排"] = new_assign_no
        correction["status"] = "已重排"
        correction["续办方式"] = "撤回原安排重新排班"
        correction["pending"] = False
        correction["abnormal"] = False
        self._write_back_seed_todo(correction, f"已按晚熟重新排班，新安排 {new_assign_no}")
        return correction, "更正联已挂接新时段，续办完成"

    def _promote_waiting(self, released: dict[str, Any]) -> None:
        """原时段释放后，另一田同班组同时段的待排安排自动取得人手。"""
        from app.store import store
        for row in store.rows("laborassign"):
            if (
                row.get("status") == "待排"
                and str(row.get("班组编号")) == str(released.get("班组编号"))
                and str(row.get("作业时段")) == str(released.get("作业时段"))
            ):
                row["status"] = "已派班"
                row["pending"] = False
                row["abnormal"] = False

    def _write_back_seed_todo(self, correction: dict[str, Any], result: str) -> None:
        """办理结果回写播种待办，并关联实际采用的品种。"""
        from app.store import store
        seed_id = correction.get("播种记录编号")
        seed = next(
            (row for row in store.rows("seed")
             if str(row.get("登记编号")) == str(seed_id) or str(row.get("id")) == str(seed_id)),
            None,
        )
        if seed is None:
            return
        seed["实际采用品种"] = correction["更正品种"]
        seed["待办说明"] = f"[{correction['更正联编号']}] {result}"
        seed["待办来源更正联"] = correction["更正联编号"]
        seed["pending"] = correction.get("pending", False)

    # ---- 查询：从更正联看续办全貌 ----
    def followup_snapshot(self, entry_id: int) -> dict[str, Any]:
        from app.store import store
        correction = store.find(self.MODULE, entry_id)
        if not correction:
            return {"ok": False, "error": f"更正联 {entry_id} 不存在"}
        assignment = self._related_assign(correction)
        new_assign = None
        new_no = correction.get("关联新安排")
        if new_no:
            new_assign = next(
                (row for row in store.rows("laborassign")
                 if str(row.get("派班编号")) == str(new_no)),
                None,
            )
        return {
            "ok": True,
            "correction": correction,
            "original_assignment": assignment,
            "new_assignment": new_assign,
            "crew_held": bool(assignment and assignment.get("status") in HELD_ASSIGN_STATUSES),
        }

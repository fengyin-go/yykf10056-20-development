"""跨模块业务链路 API：串联多个农事领域服务。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import SERVICES

router = APIRouter(prefix="/api/business", tags=["跨模块业务"])


class CrewRequisition(BaseModel):
    班组编号: str
    作业时段: str
    田块编号: str
    采用品种: str
    依据记录: str | None = ""
    凭据用途: str | None = ""
    关联更正联: str | None = ""


class ReschedulePayload(BaseModel):
    派班编号: str = Field(..., description="按晚熟记录新建的派班安排编号")


@router.get("/field-soil/{field_id}")
def field_to_soil(field_id: int):
    """地块登记 → 土壤检测匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_soil_data(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/field-water/{field_id}")
def field_water_sources(field_id: int):
    """地块 → 灌溉水源匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_water_sources(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/seed-seaplan/{seed_id}")
def seed_to_seasonplan(seed_id: int):
    """种子选型 → 种植计划关联"""
    svc = SERVICES.get("seed")
    if not svc:
        raise HTTPException(500, "seed 服务未就绪")
    result = svc.relate_seasonplan(seed_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "关联失败"))
    return result


@router.get("/fertilize-quality/{fertilize_id}")
def fertilize_to_quality(fertilize_id: int):
    """施肥执行 → 质检建议"""
    svc = SERVICES.get("fertilize")
    if not svc:
        raise HTTPException(500, "fertilize 服务未就绪")
    result = svc.suggest_quality_check(fertilize_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/pesticide-quality/{pesticide_id}")
def pesticide_to_quality(pesticide_id: int):
    """农药喷洒 → 药残检测建议"""
    svc = SERVICES.get("pesticide")
    if not svc:
        raise HTTPException(500, "pesticide 服务未就绪")
    result = svc.suggest_residue_check(pesticide_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/harvest-storage/{harvest_id}")
def harvest_to_storage(harvest_id: int):
    """收割完成 → 仓储入库建议"""
    svc = SERVICES.get("harvest")
    if not svc:
        raise HTTPException(500, "harvest 服务未就绪")
    result = svc.to_storage_entry(harvest_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/drying-quality/{batch_id}")
def drying_to_quality(batch_id: int):
    """烘干完成 → 水分质检建议"""
    svc = SERVICES.get("drying")
    if not svc:
        raise HTTPException(500, "drying 服务未就绪")
    result = svc.suggest_moisture_check(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/task-machine/{task_id}")
def task_to_machine(task_id: int):
    """任务调度 → 农机调配"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.match_machine(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/change-hold-plan")
def change_hold_plan():
    """变更签收 → 种植计划 action_hold 阻塞检查"""
    svc = SERVICES.get("change")
    if not svc:
        raise HTTPException(500, "change 服务未就绪")
    return svc.check_hold_plan()


@router.get("/progress-dashboard")
def progress_dashboard():
    """进度看板 → 汇总所有模块状态"""
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc.aggregate_all_modules()


@router.get("/handover-freeze")
def handover_freeze():
    """农事交接 → 冻结未完成项"""
    svc = SERVICES.get("handover")
    if not svc:
        raise HTTPException(500, "handover 服务未就绪")
    return svc.freeze_incomplete()


@router.post("/seasonplan/{plan_id}/requisition")
def submit_requisition(plan_id: int, payload: CrewRequisition):
    """季末计划 → 领工：两田并发申领同一班组时段，只有一方取得人手。"""
    svc = SERVICES.get("seasonplan")
    if not svc:
        raise HTTPException(500, "seasonplan 服务未就绪")
    result = svc.requisition_crew(plan_id, payload.model_dump())
    if not result.get("ok"):
        status_code = 404 if "不存在" in result.get("error", "") else 409
        raise HTTPException(status_code, result.get("error", "领工办理失败"))
    return result


@router.get("/seedcorrect/{correction_id}/followup")
def correction_followup(correction_id: int):
    """实播品种更正联 → 续办全貌：原安排、新安排与班组占用状态。"""
    svc = SERVICES.get("seedcorrect")
    if not svc:
        raise HTTPException(500, "seedcorrect 服务未就绪")
    result = svc.followup_snapshot(correction_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "更正联查询失败"))
    return result


@router.post("/seedcorrect/{correction_id}/reschedule")
def reschedule_correction(correction_id: int, payload: ReschedulePayload):
    """更正联 → 挂接按晚熟记录新建的派班安排，完成重新排班。"""
    svc = SERVICES.get("seedcorrect")
    if not svc:
        raise HTTPException(500, "seedcorrect 服务未就绪")
    entry, message = svc.attach_and_reschedule(correction_id, payload.派班编号)
    if entry is None:
        raise HTTPException(409, message)
    return {"ok": True, "message": message, "entry": entry}


@router.get("/laborassign/crew-board")
def crew_slot_board():
    """派班安排 → 班组时段占用看板：已占用与待排一目了然。"""
    svc = SERVICES.get("laborassign")
    if not svc:
        raise HTTPException(500, "laborassign 服务未就绪")
    return svc.crew_slot_board()
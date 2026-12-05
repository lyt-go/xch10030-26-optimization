"""保险核对与缺保恢复接口。

路由只做参数整理和错误映射，所有状态判断留在
``app.services.reconciliation``，与通用资源路由的约定一致。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from app.services import reconciliation as recon

router = APIRouter(prefix="/api/reconcile", tags=["保险核对"])


def _body(payload: dict[str, Any] | None) -> dict[str, Any]:
    data = dict(payload or {})
    # 兼容工作台统一的 { values: {...} } 提交格式。
    if isinstance(data.get("values"), dict):
        data = {**data, **data["values"]}
    return data


def _receipt_body(payload: dict[str, Any] | None) -> dict[str, Any]:
    data = _body(payload)
    for key in ("receipt", "回执", "coverage_receipt"):
        if isinstance(data.get(key), dict):
            return {**data, **data[key]}
    return data


def _error(error: recon.ReconcileError) -> HTTPException:
    detail: dict[str, Any] = {"ok": False, "message": error.message}
    if error.checklist is not None:
        detail["checklist"] = error.checklist
    return HTTPException(status_code=error.status_code, detail=detail)


def _detail(case_id: str) -> dict[str, Any]:
    return recon.case_detail(case_id)


# ── 缺保核对单 ────────────────────────────────────────────────────


@router.get("/cases")
def list_cases() -> dict[str, Any]:
    items = recon.list_cases()
    return {"items": items, "total": len(items)}


@router.post("/cases")
def create_case(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        case = recon.create_case(_body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "缺保核对单已生成", "case": case}


@router.get("/cases/{case_id}")
def get_case(case_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, **_detail(case_id)}
    except recon.ReconcileError as error:
        raise _error(error) from error


@router.get("/cases/{case_id}/checklist")
def get_checklist(case_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "checklist": _detail(case_id)["checklist"]}
    except recon.ReconcileError as error:
        raise _error(error) from error


@router.get("/cases/{case_id}/followup")
def get_followup(case_id: str) -> dict[str, Any]:
    try:
        detail = _detail(case_id)
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "followup": detail["followup"], "final": detail["final"]}


# ── 补保回执的接收、重投与采用 ────────────────────────────────────


@router.post("/cases/{case_id}/receipts")
def submit_receipt(case_id: str,
                   payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        receipt, message = recon.submit_receipt(case_id, _receipt_body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    detail = _detail(case_id)
    return {
        "ok": True,
        "message": message,
        "receipt": receipt,
        "case": detail["case"],
        "checklist": detail["checklist"],
        "fee_confirmations": detail["fee_confirmations"],
        "final": detail["final"],
    }


@router.post("/cases/{case_id}/receipts/{receipt_id}/repost")
def repost_receipt(case_id: str, receipt_id: str) -> dict[str, Any]:
    rows = [row for row in recon.list_receipts()
            if str(row.get("id")) == str(receipt_id)
            and str(row.get("关联缺口")) == str(case_id)]
    if not rows:
        raise HTTPException(status_code=404,
                            detail={"ok": False, "message": "回执不属于该缺口"})
    return submit_receipt(case_id, {"回执编号": rows[0].get("回执编号")})


@router.post("/cases/{case_id}/adopt")
def adopt(case_id: str) -> dict[str, Any]:
    try:
        detail = recon.adopt_case(case_id)
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "已选出唯一有效承保依据", **detail}


@router.post("/cases/{case_id}/finalize")
@router.post("/cases/{case_id}/close")
def finalize(case_id: str,
             payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        detail = recon.finalize_case(case_id, _body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "保险核对已结束，盖章险期与唯一正式费用已确定", **detail}


# ── 原借出回执与交接材料、正式延期 ────────────────────────────────


@router.get("/loan-receipts")
def list_loan_receipts() -> dict[str, Any]:
    items = recon.list_loan_receipts()
    return {"items": items, "total": len(items)}


@router.get("/loan-receipts/{loan_id}")
def get_loan_receipt(loan_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "loan_receipt": recon.get_loan_receipt(loan_id)}
    except recon.ReconcileError as error:
        raise _error(error) from error


@router.post("/loan-receipts/{loan_id}/handover-materials")
def add_handover_material(loan_id: str,
                          payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        loan = recon.add_handover_material(loan_id, _body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "交接材料已登记，缺保不影响材料交接", "loan_receipt": loan}


@router.post("/loan-receipts/{loan_id}/formal-loan")
def formal_loan(loan_id: str,
                payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        loan = recon.formal_loan(loan_id, _body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "正式借出已在实际承保期限内办成", "loan_receipt": loan}


@router.post("/loan-receipts/{loan_id}/formal-extension")
@router.post("/loan-receipts/{loan_id}/extension")
def formal_extension(loan_id: str,
                     payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        extension = recon.formal_extension(loan_id, _body(payload))
    except recon.ReconcileError as error:
        raise _error(error) from error
    return {"ok": True, "message": "正式延期已办成", "extension": extension,
            "loan_receipt": recon.get_loan_receipt(loan_id)}


# ── 汇总 ──────────────────────────────────────────────────────────


@router.get("/overview")
def overview() -> dict[str, Any]:
    cases = recon.list_cases()
    receipts = recon.list_receipts()
    return {
        "case_count": len(cases),
        "open_cases": sum(1 for case in cases if not case.get("核对结束")),
        "adopted_cases": sum(1 for case in cases if case.get("采用依据")),
        "receipt_count": len(receipts),
        "effective_fee_count": sum(1 for case in cases
                                   if (case.get("唯一正式费用") or {}).get("确认状态") == "有效"),
        "closed_cases": sum(1 for case in cases
                            if case.get("核对结束") and case.get("延期结束")),
    }

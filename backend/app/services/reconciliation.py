"""保险核对与缺保恢复领域服务。

业务边界：
- 缺少有效承保时先出「缺保核对单」，外借仍可继续整理交接材料；
- 正式借出/正式延期只能在已经实际承保的区间内办成；
- 同一缺口只允许一份有效采用依据、一份有效费用确认，回执按回执编号幂等核销；
- 原借出回执追加延期资料后，原始保险区间与两次原交接时间保持不变、仍可查询。

所有多表写入使用 ``store.edit_many``，在同一 SQLite 写事务内校验并落库，
因此库房页面并发提交新旧公司签返件、重试新公司提交时不会产生双份有效扣费。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from app.store import store

GAP_MODULE = "_gap_case"
RECEIPT_MODULE = "_coverage_receipt"
FEE_MODULE = "_fee_confirmation"
LOAN_RECEIPT_MODULE = "_loan_receipt"
EVENT_MODULE = "_reconcile_event"

# 可以被视为有效承保的保单状态。
COVERING_POLICY_STATUSES = ("已投保", "保障中")
# 视为已经签返、可以进入采用判断的回执状态。
SIGNED_RECEIPT_STATUSES = ("已签返", "已盖章", "已送达")


class ReconcileError(Exception):
    """业务拒绝：路由层据此返回 409 并附缺保核对单摘要。"""

    def __init__(self, message: str, *, checklist: dict[str, Any] | None = None,
                 status_code: int = 409):
        super().__init__(message)
        self.message = message
        self.checklist = checklist
        self.status_code = status_code


# ── 基础工具 ──────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _rows(module: str) -> list[dict[str, Any]]:
    return list(store.rows(module))


def _find(rows: list[dict[str, Any]], entry_id: Any) -> dict[str, Any] | None:
    return next((row for row in rows if str(row.get("id")) == str(entry_id)), None)


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text in ("待定", "-", "—"):
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y/%m/%d", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_period(value: Any) -> tuple[date, date] | None:
    """解析区间：支持 dict（start/end、开始/结束、起/止）与「A至B」字符串。"""
    if isinstance(value, dict):
        start = _parse_date(
            value.get("start") or value.get("开始") or value.get("起") or value.get("from")
        )
        end = _parse_date(
            value.get("end") or value.get("结束") or value.get("止") or value.get("to")
        )
        return (start, end) if start and end else None
    if isinstance(value, str):
        for sep in ("至", "~", "～", " - ", "—"):
            if sep in value:
                left, right = value.split(sep, 1)
                start, end = _parse_date(left), _parse_date(right)
                return (start, end) if start and end else None
    return None


def _iso(day: date) -> str:
    return day.isoformat()


def _period_dict(period: tuple[date, date] | None) -> dict[str, str] | None:
    if not period:
        return None
    return {"start": _iso(period[0]), "end": _iso(period[1])}


def _days(period: tuple[date, date]) -> int:
    return (period[1] - period[0]).days + 1


def _contains(outer: tuple[date, date], inner: tuple[date, date]) -> bool:
    return outer[0] <= inner[0] and inner[1] <= outer[1]


def _subtract(period: tuple[date, date],
              covered: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """从 period 扣除 covered 区间，返回仍未承保的缺口段。"""
    gaps_start = period[0]
    gaps_end = period[1]
    gaps: list[tuple[date, date]] = []
    for cov_start, cov_end in sorted(covered):
        if cov_end < gaps_start or cov_start > gaps_end:
            continue
        if cov_start > gaps_start:
            gaps.append((gaps_start, min(gaps_end, cov_start - timedelta(days=1))))
        gaps_start = max(gaps_start, cov_end + timedelta(days=1))
        if gaps_start > gaps_end:
            break
    if gaps_start <= gaps_end:
        gaps.append((gaps_start, gaps_end))
    return [(start, end) for start, end in gaps if start <= end]


def _artifact_matches(ref: str, code: str, name: str) -> bool:
    text = str(ref or "")
    return bool(text) and ((code and code in text) or (name and name in text))


def _receipt_period(receipt: dict[str, Any]) -> tuple[date, date] | None:
    return _parse_period(receipt.get("承保区间"))


def _receipt_is_valid(receipt: dict[str, Any], gap: tuple[date, date],
                      required_amount: float) -> bool:
    if not receipt.get("有效", True):
        return False
    if receipt.get("签返状态") not in SIGNED_RECEIPT_STATUSES:
        return False
    period = _receipt_period(receipt)
    if not period or not _contains(period, gap):
        return False
    try:
        amount = float(receipt.get("保险金额") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return amount >= required_amount


def _adoption_sort_key(receipt: dict[str, Any]) -> tuple[Any, ...]:
    """采用依据的确定性排序（同日送达时仍可复现）。

    优先已经在交接材料中发出、无法追回改写的承保承诺；其余按送达时间、回执编号。
    与请求到达顺序无关，因此两份确认迟到交错时结果仍可复现。
    """
    dispatched = bool(receipt.get("随交接材料发出"))
    dispatched_order = str(receipt.get("随材料发出时间") or "9999")
    delivered_order = str(receipt.get("送达时间") or "9999")
    return (0 if dispatched else 1, dispatched_order, delivered_order,
            str(receipt.get("回执编号")))


def _receipt_snapshot(receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "回执编号": receipt.get("回执编号"),
        "保险公司": receipt.get("保险公司"),
        "来源方": receipt.get("来源方"),
        "承保区间": receipt.get("承保区间"),
        "保险金额": receipt.get("保险金额"),
        "保费金额": receipt.get("保费金额"),
        "随交接材料发出": receipt.get("随交接材料发出"),
        "送达时间": receipt.get("送达时间"),
        "记账状态": receipt.get("记账状态"),
    }


def _fee_snapshot(fee: dict[str, Any] | None) -> dict[str, Any] | None:
    if not fee:
        return None
    return {
        "确认单号": fee.get("确认单号"),
        "保险公司": fee.get("保险公司"),
        "保费金额": fee.get("保费金额"),
        "确认状态": fee.get("确认状态"),
        "关联回执": fee.get("回执编号"),
        "确认时间": fee.get("确认时间"),
    }


# ── 缺口识别与缺保核对单 ──────────────────────────────────────────


def _covered_intervals(code: str, name: str,
                       include_receipts: bool = True) -> list[dict[str, Any]]:
    """找出某件藏品当前可用的承保依据（有效保单 + 已采用回执）。"""
    bases: list[dict[str, Any]] = []
    for policy in _rows("insurance_policy"):
        if policy.get("status") not in COVERING_POLICY_STATUSES:
            continue
        if not _artifact_matches(policy.get("关联文物", ""), code, name):
            continue
        period = _parse_period(policy.get("保险期限"))
        if period:
            bases.append({
                "类型": "保单", "id": policy["id"],
                "依据号": f"POLICY-{policy['id']}",
                "保险公司": policy.get("保险公司"),
                "区间": _period_dict(period),
                "_period": period,
            })
    if include_receipts:
        cases = {str(case["id"]): case for case in _rows(GAP_MODULE)}
        for receipt in _rows(RECEIPT_MODULE):
            if receipt.get("采用状态") != "已采用" or not receipt.get("有效", True):
                continue
            case = cases.get(str(receipt.get("关联缺口")))
            if not case:
                continue
            if not _artifact_matches(case.get("藏品编号", ""), code, name) and \
                    not _artifact_matches(case.get("藏品名称", ""), code, name):
                continue
            period = _receipt_period(receipt)
            if period:
                bases.append({
                    "类型": "补保回执", "id": receipt["id"],
                    "依据号": receipt.get("回执编号"),
                    "保险公司": receipt.get("保险公司"),
                    "区间": _period_dict(period),
                    "_period": period,
                })
    return bases


def coverage_union(code: str, name: str, period: tuple[date, date]) -> tuple[list, list]:
    """返回 (与 period 有交集的实际承保区间, 可用依据列表)。"""
    bases = _covered_intervals(code, name)
    intervals = [base["_period"] for base in bases
                 if base["_period"] and base["_period"][0] <= period[1]
                 and base["_period"][1] >= period[0]]
    return intervals, bases


def check_loan_coverage(code: str, name: str,
                        period: tuple[date, date]) -> dict[str, Any]:
    """返回某借出期限的承保核对结果与缺口。"""
    covered, bases = coverage_union(code, name, period)
    gaps = _subtract(period, covered)
    return {
        "藏品编号": code,
        "藏品名称": name,
        "借出期限": _period_dict(period),
        "可用依据": [{k: v for k, v in base.items() if not k.startswith("_")}
                     for base in bases],
        "缺口": [_period_dict(gap) for gap in gaps],
        "有有效承保": not gaps,
    }


def build_checklist(case: dict[str, Any],
                    loan_receipt: dict[str, Any] | None = None) -> dict[str, Any]:
    gap_period = _parse_period(case.get("缺口区间"))
    gap_days = _days(gap_period) if gap_period else 0
    return {
        "核对单号": case.get("核对单号"),
        "类型": "缺保核对单",
        "关联借出单": case.get("关联借出单"),
        "借出单号": (loan_receipt or {}).get("借出单号"),
        "藏品编号": case.get("藏品编号"),
        "藏品名称": case.get("藏品名称"),
        "借用单位": case.get("借用单位"),
        "借展项目": case.get("借展项目"),
        "原保险区间": case.get("原保险期限"),
        "缺口区间": case.get("缺口区间"),
        "缺口天数": gap_days,
        "保额要求": case.get("保额要求"),
        "待补单号": case.get("待补单号"),
        "待补单已发出": case.get("待补单已发出"),
        "核对状态": case.get("核对状态"),
        "可继续办理": [
            {"事项": "整理交接材料", "说明": "待核保期间可继续整理、提交交接材料，不因缺保中断"},
            {"事项": "收集承保证明", "说明": "可接收新旧承保公司签返件，按回执编号登记"},
        ],
        "暂不可办理": [
            {"事项": "正式借出", "说明": "只能在已实际承保的期限内办成"},
            {"事项": "正式延期", "说明": "必须先采用一份有效依据并形成唯一正式费用"},
        ],
    }


def _load_case(records: dict[str, list[dict[str, Any]]], case_id: Any) -> dict[str, Any]:
    case = _find(records[GAP_MODULE], case_id)
    if not case:
        raise ReconcileError(f"缺保核对单 {case_id} 不存在", status_code=404)
    return case


def _case_receipts(records: dict[str, list[dict[str, Any]]],
                   case_id: Any) -> list[dict[str, Any]]:
    return [receipt for receipt in records[RECEIPT_MODULE]
            if str(receipt.get("关联缺口")) == str(case_id)]


def _log_event(records: dict[str, list[dict[str, Any]]], case_id: Any,
               kind: str, message: str, **extra: Any) -> None:
    rows = records[EVENT_MODULE]
    rows.append({
        "id": _next_id(rows),
        "关联缺口": case_id,
        "类型": kind,
        "说明": message,
        "时间": _now(),
        **extra,
    })


def _gap_amount(case: dict[str, Any]) -> float:
    try:
        return float(case.get("保额要求") or 0)
    except (TypeError, ValueError):
        return 0.0


def _recompute_adoption(records: dict[str, list[dict[str, Any]]],
                        case: dict[str, Any]) -> dict[str, Any] | None:
    """按确定性优先级选出唯一采用依据，并同步费用确认状态。

    - 同一缺口同时存在新旧公司有效证明时，仅一份可被采用；
    - 已发出的交接材料所依据的承保承诺优先，避免库房材料与系统依据不一致；
    - 回执重投只更新投递次数，不新增费用；费用确认按回执一对一。
    """
    receipts = _case_receipts(records, case["id"])
    fees = records[FEE_MODULE]
    gap = _parse_period(case.get("缺口区间"))
    amount = _gap_amount(case)
    valid = [receipt for receipt in receipts
             if gap and _receipt_is_valid(receipt, gap, amount)]

    chosen: dict[str, Any] | None = None
    existing = _find(receipts, (case.get("采用依据") or {}).get("回执id"))
    if existing and existing in valid:
        chosen = existing
    if chosen is None and valid:
        chosen = sorted(valid, key=_adoption_sort_key)[0]

    for receipt in receipts:
        if chosen and receipt["id"] == chosen["id"]:
            receipt["采用状态"] = "已采用"
            receipt["采用说明"] = (
                "随交接材料发出，保持库房材料一致" if receipt.get("随交接材料发出")
                else "缺口内唯一有效依据，按送达顺序采用"
            )
        elif receipt in valid:
            receipt["采用状态"] = "未采用-重复覆盖"
            receipt["采用说明"] = (
                f"同一缺口已采用 {chosen.get('回执编号') if chosen else '其他依据'}，"
                "不再形成第二份有效扣费确认"
            )
        elif receipt.get("采用状态") == "已采用":
            receipt["采用状态"] = "未采用-依据失效"

    for receipt in valid:
        fee = next((row for row in fees
                    if str(row.get("关联缺口")) == str(case["id"])
                    and str(row.get("关联回执")) == str(receipt["id"])), None)
        if fee is None:
            fee = {
                "id": _next_id(fees),
                "关联缺口": case["id"],
                "关联回执": receipt["id"],
                "回执编号": receipt.get("回执编号"),
                "保险公司": receipt.get("保险公司"),
                "保费金额": receipt.get("保费金额"),
                "确认单号": f"FEE-{case.get('核对单号', case['id'])}-{receipt['id']}",
                "确认时间": "",
                "创建时间": _now(),
            }
            fees.append(fee)
        effective = bool(chosen and receipt["id"] == chosen["id"])
        if effective:
            fee["确认状态"] = "有效"
            fee["确认时间"] = fee.get("确认时间") or _now()
            fee["作废原因"] = ""
            receipt["记账状态"] = "已记账"
        else:
            fee["确认状态"] = "作废-重复承保"
            fee["作废原因"] = f"同一缺口已由 {chosen.get('回执编号') if chosen else '其他依据'} 形成唯一有效扣费"

    used_ids = {str(fee.get("关联回执")) for fee in fees
                if str(fee.get("关联缺口")) == str(case["id"])}
    for receipt in receipts:
        if str(receipt["id"]) not in used_ids and receipt.get("采用状态") == "未采用":
            receipt["采用状态"] = "未采用-待补全区间"

    effective_fee = next((row for row in fees
                          if str(row.get("关联缺口")) == str(case["id"])
                          and row.get("确认状态") == "有效"), None)
    if chosen:
        case["采用依据"] = {
            "回执id": chosen["id"],
            **_receipt_snapshot(chosen),
            "采用原因": chosen.get("采用说明"),
        }
        if not case.get("核对结束"):
            case["核对状态"] = "补保已采用"
        elif not case.get("延期结束"):
            case["核对状态"] = "保险核对已结束"
        else:
            case["核对状态"] = "已结案"
        case["唯一正式费用"] = _fee_snapshot(effective_fee)
    elif not case.get("核对结束"):
        # 核对结束后的采用依据必须保持可查，不因回执失效而被清空。
        case["采用依据"] = None
        case["核对状态"] = "待补保"
        case["唯一正式费用"] = _fee_snapshot(effective_fee)
    return chosen


# ── 案件创建与查询 ────────────────────────────────────────────────


def create_case(payload: dict[str, Any]) -> dict[str, Any]:
    """根据原借出回执识别缺口并生成缺保核对单。"""
    with store.edit_many([LOAN_RECEIPT_MODULE, GAP_MODULE, RECEIPT_MODULE,
                          FEE_MODULE, EVENT_MODULE]) as records:
        loan_receipts = records[LOAN_RECEIPT_MODULE]
        loan = _find(loan_receipts, payload.get("关联借出单") or payload.get("借出单id"))
        if not loan:
            loan_no = payload.get("借出单号")
            loan = next((row for row in loan_receipts if row.get("借出单号") == loan_no), None)
        if not loan:
            raise ReconcileError("找不到对应的原借出回执", status_code=404)

        period = _parse_period(payload.get("核对区间")) or _parse_period(
            loan.get("当前借出期限")) or _parse_period(loan.get("原借出期限"))
        if not period:
            raise ReconcileError("借出回执缺少可核对的借出期限")
        code = loan.get("藏品编号", "")
        name = loan.get("藏品名称", "")
        check = check_loan_coverage(code, name, period)
        if check["有有效承保"]:
            raise ReconcileError("该借出期限已有有效承保，无需生成缺保核对单")
        gap = _parse_period(check["缺口"][0])
        assert gap is not None

        cases = records[GAP_MODULE]
        existing = next((row for row in cases
                         if str(row.get("关联借出单")) == str(loan["id"])
                         and row.get("缺口区间") == _period_dict(gap)
                         and row.get("核对状态") != "已作废"), None)
        if existing:
            return existing

        case_id = _next_id(cases)
        suffix = f"{case_id:04d}"
        case = {
            "id": case_id,
            "核对单号": f"GAP-{datetime.now():%Y}-{suffix}",
            "关联借出单": loan["id"],
            "借出单号": loan.get("借出单号"),
            "关联外借": loan.get("关联外借"),
            "藏品编号": code,
            "藏品名称": name,
            "借用单位": loan.get("借用单位"),
            "借展项目": loan.get("借展项目"),
            "原保险期限": loan.get("原始保险区间") or loan.get("当前保险区间"),
            "借出期限": loan.get("当前借出期限"),
            "缺口区间": _period_dict(gap),
            "缺口天数": _days(gap),
            "保额要求": payload.get("保额要求") or _policy_amount(code, name),
            "核对状态": "待补保",
            "待补单号": f"SUP-{datetime.now():%Y}-{suffix}",
            "待补单已发出": True,
            "待补单发出时间": _now(),
            "待补原因": "借出期限末段没有可用的实际承保",
            "采用依据": None,
            "唯一正式费用": None,
            "正式延期": None,
            "核对结束": False,
            "延期结束": False,
            "结案时间": "",
            "创建时间": _now(),
            "备注说明": payload.get("备注说明", ""),
        }
        cases.append(case)
        _log_event(records, case["id"], "缺保核对单已发出",
                   f"识别缺口 {_period_dict(gap)}，待补单 {case['待补单号']}")
        return case


def _policy_amount(code: str, name: str) -> float:
    amounts = []
    for policy in _rows("insurance_policy"):
        if _artifact_matches(policy.get("关联文物", ""), code, name):
            try:
                amounts.append(float(policy.get("保险金额") or 0))
            except (TypeError, ValueError):
                continue
    return max(amounts, default=0.0)


def case_detail(case_id: Any) -> dict[str, Any]:
    records = {module: _rows(module) for module in
               (GAP_MODULE, RECEIPT_MODULE, FEE_MODULE, LOAN_RECEIPT_MODULE, EVENT_MODULE)}
    return _detail_from_records(records, case_id)


def _detail_from_records(records: dict[str, list[dict[str, Any]]],
                         case_id: Any) -> dict[str, Any]:
    case = _load_case(records, case_id)
    loan = _find(records[LOAN_RECEIPT_MODULE], case.get("关联借出单"))
    receipts = _case_receipts(records, case["id"])
    fees = [fee for fee in records[FEE_MODULE]
            if str(fee.get("关联缺口")) == str(case["id"])]
    effective_fee = next((fee for fee in fees if fee.get("确认状态") == "有效"), None)
    events = [event for event in records[EVENT_MODULE]
              if str(event.get("关联缺口")) == str(case["id"])]
    followup = _followup(case, loan, effective_fee)
    final = _final_artifacts(case, loan, effective_fee, receipts)
    return {
        "case": case,
        "checklist": build_checklist(case, loan),
        "receipts": receipts,
        "fee_confirmations": fees,
        "adopted_basis": case.get("采用依据"),
        "loan_receipt": loan,
        "followup": followup,
        "final": final,
        "events": events,
    }


def _followup(case: dict[str, Any], loan: dict[str, Any] | None,
              effective_fee: dict[str, Any] | None) -> dict[str, Any]:
    insurance_closed = bool(case.get("核对结束") and case.get("采用依据") and effective_fee)
    extension = case.get("正式延期")
    extension_closed = bool(case.get("延期结束") and extension)
    pending = []
    if not case.get("采用依据"):
        pending.append("尚未采用有效承保依据")
    if not effective_fee:
        pending.append("尚未形成唯一正式费用")
    if not insurance_closed:
        pending.append("保险核对未结束")
    if not extension_closed:
        pending.append("外借延期未正式办结")
    return {
        "保险核对已结束": insurance_closed,
        "延期已结束": extension_closed,
        "全部结束": insurance_closed and extension_closed,
        "待办事项": pending,
        "核对状态": case.get("核对状态"),
        "原借出回执可查": bool(loan and loan.get("原始保险区间") and loan.get("原交接时间")),
    }


def _final_artifacts(case: dict[str, Any], loan: dict[str, Any] | None,
                     effective_fee: dict[str, Any] | None,
                     receipts: list[dict[str, Any]]) -> dict[str, Any]:
    adopted = case.get("采用依据") or {}
    extension = case.get("正式延期") or {}
    return {
        "盖章险期": case.get("盖章险期") or adopted.get("承保区间") or extension.get("盖章险期"),
        "唯一正式费用": _fee_snapshot(effective_fee) or extension.get("正式费用"),
        "原借出凭据": None if not loan else {
            "借出单id": loan.get("id"),
            "借出单号": loan.get("借出单号"),
            "原始保险区间": loan.get("原始保险区间"),
            "原借出期限": loan.get("原借出期限"),
            "原交接时间": loan.get("原交接时间"),
            "延期记录": loan.get("延期记录", []),
            "当前保险区间": loan.get("当前保险区间"),
        },
        "唯一采用依据": {
            "回执编号": adopted.get("回执编号"),
            "保险公司": adopted.get("保险公司"),
            "承保区间": adopted.get("承保区间"),
            "采用原因": adopted.get("采用原因"),
        } if adopted else None,
        "回执份数": len(receipts),
        "有效费用份数": 1 if effective_fee else 0,
    }


# ── 补保回执提交（幂等 + 并发安全）────────────────────────────────


def _receipt_number(payload: dict[str, Any]) -> str:
    receipt_no = str(payload.get("回执编号") or payload.get("receipt_no") or "").strip()
    if not receipt_no:
        raise ReconcileError("缺少回执编号，无法按同一回执核销")
    return receipt_no


def _normalise_receipt_payload(payload: dict[str, Any]) -> dict[str, Any]:
    receipt_no = _receipt_number(payload)
    company = str(payload.get("保险公司") or payload.get("company") or "").strip()
    if not company:
        raise ReconcileError("缺少保险公司")
    period = _parse_period(
        payload.get("承保区间")
        or {"start": payload.get("承保开始") or payload.get("start"),
            "end": payload.get("承保结束") or payload.get("end")}
    )
    if not period:
        raise ReconcileError("缺少完整承保区间")
    premium = payload.get("保费金额", payload.get("premium", 0))
    try:
        premium_amount = float(premium or 0)
    except (TypeError, ValueError):
        raise ReconcileError("保费金额必须是数字")
    source = payload.get("来源方") or (
        "新承保公司" if payload.get("新承保") else "原承保公司")
    return {
        "回执编号": receipt_no,
        "保险公司": company,
        "来源方": source,
        "承保区间": _period_dict(period),
        "保险金额": payload.get("保险金额", payload.get("amount", 0)) or 0,
        "保费金额": premium_amount,
        "签返状态": payload.get("签返状态") or payload.get("signed") or "已签返",
        "有效": bool(payload.get("有效", True)) and bool(
            payload.get("承保有效", True)),
        "随交接材料发出": bool(payload.get("随交接材料发出") or payload.get("dispatched_with_handover")),
        "随材料发出时间": payload.get("随材料发出时间") or payload.get("报送时间") or "",
        "送达时间": payload.get("送达时间") or payload.get("delivered_at") or _now(),
        "报送时间": payload.get("报送时间") or payload.get("submitted_at") or _now(),
        "记账状态": payload.get("记账状态") or "未记账",
        "经办人": payload.get("经办人", ""),
        "备注说明": payload.get("备注说明", ""),
    }


def submit_receipt(case_id: Any, payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    receipt_no = _receipt_number(payload)
    with store.edit_many([GAP_MODULE, RECEIPT_MODULE, FEE_MODULE,
                          LOAN_RECEIPT_MODULE, EVENT_MODULE]) as records:
        case = _load_case(records, case_id)
        receipts = records[RECEIPT_MODULE]
        existing = next((row for row in receipts
                         if str(row.get("回执编号")) == receipt_no), None)
        if existing:
            if str(existing.get("关联缺口")) != str(case["id"]):
                raise ReconcileError(
                    f"回执 {receipt_no} 已核销另一缺口，不能重复挂账")
            # 同一回执重投：只记录重投次数与最近送达时间，不新增费用。
            existing["重复投递次数"] = int(existing.get("重复投递次数", 0)) + 1
            existing["最近投递时间"] = _now()
            if payload.get("送达时间"):
                existing["最近送达时间"] = payload["送达时间"]
            _recompute_adoption(records, case)
            _log_event(records, case["id"], "回执重投",
                       f"回执 {receipt_no} 重投，按原缺口核销，未重复计费",
                       **{"回执编号": receipt_no,
                          "重复投递次数": existing["重复投递次数"]})
            message = "同一补保回执重投：已按原缺口核销，未重复增加费用"
            if case.get("核对结束"):
                message += "；核对已结束，采用依据保持不变"
            return existing, message

        normalised = _normalise_receipt_payload(payload)

        receipt = {
            "id": _next_id(receipts),
            "关联缺口": case["id"],
            "关联借出单": case.get("关联借出单"),
            "重复投递次数": 0,
            "最近投递时间": _now(),
            "接收时间": payload.get("接收时间") or _now(),
            **normalised,
        }
        # 新增回执先按未采用登记，再由唯一采用规则决定是否成为依据。
        receipt["采用状态"] = "未采用"
        receipts.append(receipt)
        _recompute_adoption(records, case)
        _log_event(records, case["id"], "接收承保证明",
                   f"接收 {receipt['来源方']} 回执 {receipt['回执编号']}，"
                   f"承保区间 {receipt['承保区间']}")
        return receipt, "补保回执已登记并按唯一采用规则核销缺口"


def adopt_case(case_id: Any) -> dict[str, Any]:
    with store.edit_many([GAP_MODULE, RECEIPT_MODULE, FEE_MODULE,
                          LOAN_RECEIPT_MODULE, EVENT_MODULE]) as records:
        case = _load_case(records, case_id)
        chosen = _recompute_adoption(records, case)
        if not chosen:
            raise ReconcileError(
                "没有可采用的完整有效承保证明，缺口仍未闭合",
                checklist=build_checklist(case, _find(records[LOAN_RECEIPT_MODULE],
                                                      case.get("关联借出单")))
            )
        _log_event(records, case["id"], "采用承保依据",
                   f"采用 {chosen.get('回执编号')}（{chosen.get('保险公司')}）")
        return _detail_from_records(records, case_id)


def finalize_case(case_id: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = payload or {}
    with store.edit_many([GAP_MODULE, RECEIPT_MODULE, FEE_MODULE,
                          LOAN_RECEIPT_MODULE, EVENT_MODULE]) as records:
        case = _load_case(records, case_id)
        if case.get("核对结束"):
            return _detail_from_records(records, case_id)

        chosen = _recompute_adoption(records, case)
        if not chosen:
            raise ReconcileError(
                "缺口尚无完整有效承保证明，不能结束保险核对",
                checklist=build_checklist(case, _find(records[LOAN_RECEIPT_MODULE],
                                                      case.get("关联借出单")))
            )
        effective_fee = next((fee for fee in records[FEE_MODULE]
                              if str(fee.get("关联缺口")) == str(case["id"])
                              and fee.get("确认状态") == "有效"), None)
        if not effective_fee:
            raise ReconcileError("同一缺口未形成唯一正式费用，不能结束保险核对",
                                 checklist=build_checklist(case))

        stamp = payload.get("盖章险期") or chosen.get("承保区间")
        case["核对结束"] = True
        case["核对状态"] = "已结案" if case.get("延期结束") else "保险核对已结束"
        case["盖章险期"] = stamp
        case["盖章说明"] = f"依据 {chosen.get('回执编号')}（{chosen.get('保险公司')}）盖章"
        case["保险核对结束时间"] = _now()
        case["唯一正式费用"] = _fee_snapshot(effective_fee)
        if case.get("延期结束"):
            case["结案时间"] = _now()
        _log_event(records, case["id"], "保险核对结束",
                   f"盖章险期 {_stamp_label(stamp)}，唯一正式费用 {effective_fee.get('确认单号')}")
        return _detail_from_records(records, case_id)


def _stamp_label(stamp: Any) -> str:
    if isinstance(stamp, dict):
        return f"{stamp.get('start')}至{stamp.get('end')}"
    return str(stamp)


# ── 外借：交接材料、正式借出、正式延期 ───────────────────────────


def list_loan_receipts() -> list[dict[str, Any]]:
    return _rows(LOAN_RECEIPT_MODULE)


def get_loan_receipt(loan_id: Any) -> dict[str, Any]:
    loan = _find(_rows(LOAN_RECEIPT_MODULE), loan_id)
    if not loan:
        raise ReconcileError(f"借出回执 {loan_id} 不存在", status_code=404)
    cases = [case for case in _rows(GAP_MODULE)
             if str(case.get("关联借出单")) == str(loan["id"])]
    return {**loan, "关联缺保核对单": [
        {"id": case["id"], "核对单号": case.get("核对单号"),
         "缺保核对单": build_checklist(case, loan)} for case in cases]}


def add_handover_material(loan_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """待核保期间仍可继续办理交接材料，不要求已有承保。"""
    with store.edit_many([LOAN_RECEIPT_MODULE, EVENT_MODULE]) as records:
        loan = _find(records[LOAN_RECEIPT_MODULE], loan_id)
        if not loan:
            raise ReconcileError(f"借出回执 {loan_id} 不存在", status_code=404)
        material = {
            "名称": payload.get("名称") or "交接材料",
            "提交时间": payload.get("提交时间") or _now(),
            "经办人": payload.get("经办人", ""),
            "随附": payload.get("随附", []),
            "说明": payload.get("说明", "缺保待补期间先行整理，不影响材料交接"),
        }
        loan.setdefault("交接材料", []).append(material)
        _log_event(records, loan.get("关联缺口") or _loan_case_id(loan),
                   "交接材料登记",
                   f"借出单 {loan.get('借出单号')} 追加交接材料 {material['名称']}")
        return loan


def formal_loan(loan_id: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """正式借出只在已经实际承保的期限内办成。"""
    payload = payload or {}
    with store.edit_many([LOAN_RECEIPT_MODULE, GAP_MODULE, RECEIPT_MODULE,
                          FEE_MODULE, EVENT_MODULE]) as records:
        loan = _find(records[LOAN_RECEIPT_MODULE], loan_id)
        if not loan:
            raise ReconcileError(f"借出回执 {loan_id} 不存在", status_code=404)
        period = _parse_period(payload.get("借出期限")) or _parse_period(
            loan.get("当前借出期限"))
        if not period:
            raise ReconcileError("缺少借出期限")
        check = check_loan_coverage(loan.get("藏品编号", ""), loan.get("藏品名称", ""), period)
        if not check["有有效承保"]:
            case = _find_case_for_loan(records, loan["id"])
            raise ReconcileError(
                "缺少有效承保，正式借出只能在已实际承保的期限内办成",
                checklist=build_checklist(case, loan) if case else check,
            )
        loan["正式借出"] = {
            "借出期限": _period_dict(period),
            "承保依据": check["可用依据"],
            "办理时间": _now(),
        }
        loan["状态"] = "已借出"
        loan["pending"] = False
        _log_event(records, None, "正式借出",
                   f"借出单 {loan.get('借出单号')} 在承保区间 {_period_dict(period)} 内办成")
        return loan


def _find_case_for_loan(records: dict[str, list[dict[str, Any]]],
                        loan_id: Any) -> dict[str, Any] | None:
    return next((case for case in records[GAP_MODULE]
                 if str(case.get("关联借出单")) == str(loan_id)
                 and case.get("核对状态") != "已作废"), None)


def _loan_case_id(loan: dict[str, Any]) -> Any:
    case = next((row for row in _rows(GAP_MODULE)
                 if str(row.get("关联借出单")) == str(loan.get("id"))), None)
    return case["id"] if case else None


def formal_extension(loan_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """凭缺保核对单办理正式外借延期，并查出采用的唯一有效依据。"""
    with store.edit_many([LOAN_RECEIPT_MODULE, GAP_MODULE, RECEIPT_MODULE,
                          FEE_MODULE, EVENT_MODULE]) as records:
        loan = _find(records[LOAN_RECEIPT_MODULE], loan_id)
        if not loan:
            raise ReconcileError(f"借出回执 {loan_id} 不存在", status_code=404)
        case = _find_case_for_loan(records, loan["id"])
        if not case:
            raise ReconcileError("没有关联的缺保核对单，不能按缺保路径办理延期")
        chosen = _recompute_adoption(records, case)
        if not chosen:
            raise ReconcileError(
                "缺保核对单尚无采用的完整有效依据，正式延期不能办成",
                checklist=build_checklist(case, loan),
            )
        adopted_period = _receipt_period(chosen)
        if not adopted_period:
            raise ReconcileError("采用依据缺少承保区间", checklist=build_checklist(case, loan))

        old_loan_end = _parse_date((loan.get("当前借出期限") or {}).get("end"))
        requested_end = _parse_date(payload.get("延期至") or payload.get("应还日期")) or old_loan_end
        if not requested_end:
            raise ReconcileError("缺少延期后的应还日期")
        segment_start = (old_loan_end + timedelta(days=1)) if old_loan_end else adopted_period[0]
        segment = (segment_start, requested_end)
        if segment[1] < segment[0]:
            raise ReconcileError("延期日期未晚于当前借出截止日，无需延期")
        if not _contains(adopted_period, segment):
            raise ReconcileError(
                f"采用依据 {chosen.get('回执编号')} 的承保区间 "
                f"{chosen.get('承保区间')} 不能覆盖延期段 "
                f"{_period_dict(segment)}，不能办成正式延期",
                checklist=build_checklist(case, loan),
            )

        extension_key = payload.get("延期单号") or (loan.get("延期请求") or {}).get("申请单号") \
            or f"EXT-{loan.get('借出单号')}"
        existing = next((row for row in loan.get("延期记录", [])
                         if row.get("延期单号") == extension_key
                         and row.get("新增区间") == _period_dict(segment)), None)
        if existing:
            return existing

        if case.get("核对结束") and not case.get("采用依据"):
            raise ReconcileError("保险核对已结束但没有记录采用依据，请先复核",
                                 checklist=build_checklist(case, loan))

        effective_fee = next((fee for fee in records[FEE_MODULE]
                              if str(fee.get("关联缺口")) == str(case["id"])
                              and fee.get("确认状态") == "有效"), None)
        if not effective_fee:
            raise ReconcileError("采用依据尚未形成唯一正式费用，不能办理正式延期",
                                 checklist=build_checklist(case, loan))

        extension = {
            "id": len(loan.get("延期记录", [])) + 1,
            "延期单号": extension_key,
            "原借出期限": loan.get("当前借出期限"),
            "延期至": _iso(requested_end),
            "新增区间": _period_dict(segment),
            "采用依据": {
                **_receipt_snapshot(chosen),
                "采用原因": chosen.get("采用说明"),
                "核对单号": case.get("核对单号"),
            },
            "正式费用": _fee_snapshot(effective_fee),
            "盖章险期": chosen.get("承保区间"),
            "办理时间": _now(),
            "状态": "正式生效",
        }
        loan.setdefault("延期记录", []).append(extension)
        loan["当前借出期限"] = {"start": (loan.get("当前借出期限") or {}).get("start") or _iso(segment[0]),
                               "end": _iso(requested_end)}
        current_start = (loan.get("原始保险区间") or {}).get("start") or _iso(adopted_period[0])
        covered_end = min(requested_end, adopted_period[1])
        loan["当前保险区间"] = {"start": current_start, "end": _iso(covered_end)}
        loan["状态"] = "延期已办"
        loan["pending"] = False
        loan["abnormal"] = False

        case["正式延期"] = {
            "延期单号": extension_key,
            "延期至": _iso(requested_end),
            "新增区间": _period_dict(segment),
            "采用依据回执": chosen.get("回执编号"),
            "正式费用确认": effective_fee.get("确认单号"),
            "办理时间": _now(),
        }
        case["延期结束"] = True
        if case.get("核对结束"):
            case["核对状态"] = "已结案"
            case["结案时间"] = _now()
        else:
            case["核对状态"] = "延期已办-保险核对待结束"
        _log_event(records, case["id"], "正式延期",
                   f"借出单 {loan.get('借出单号')} 延期至 {_iso(requested_end)}，"
                   f"采用 {chosen.get('回执编号')}")
        return extension


def list_cases() -> list[dict[str, Any]]:
    return _rows(GAP_MODULE)


def list_receipts() -> list[dict[str, Any]]:
    return _rows(RECEIPT_MODULE)


# ── 供外借管理通用动作复用 ────────────────────────────────────────


def loan_coverage_gate(entry: dict[str, Any]) -> tuple[bool, str]:
    """外借正式借出动作的门禁（仅对已进入缺保核对的外借生效）。

    没有缺保核对单的外借保持原有流程不变；一旦生成了核对单，
    「批准借出」就必须等实际承保完整，避免在缺口内正式借出。
    """
    case = next((row for row in _rows(GAP_MODULE)
                 if str(row.get("关联外借")) == str(entry.get("id"))
                 and row.get("核对状态") != "已作废"), None)
    if not case:
        return True, ""
    period = _parse_period({"start": entry.get("借出日期"), "end": entry.get("应还日期")})
    if not period:
        period = _parse_period(case.get("借出期限"))
    if not period:
        return True, ""
    code = str(entry.get("藏品编号") or case.get("藏品编号") or "")
    name = str(entry.get("藏品名称") or case.get("藏品名称") or "")
    if not name:
        artifact = next((row for row in _rows("artifact_register")
                         if code and code == row.get("藏品编号")), None)
        name = (artifact or {}).get("藏品名称", "")
    check = check_loan_coverage(code, name, period)
    if check["有有效承保"]:
        return True, ""
    return False, (
        f"缺少有效承保，正式借出只能在已实际承保的期限内办成"
        f"，请先办理缺保核对单 {case.get('核对单号')}")

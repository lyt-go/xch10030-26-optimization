"""外借管理领域服务。

「批准借出」是正式借出动作，只能在已实际承保的期限内办成；
缺保时由 ``app.services.reconciliation`` 的缺保核对单继续收材料、办延期，
这里的门禁只做拦阻，不改动核对台账。
"""
from __future__ import annotations

from typing import Any

from app.services import reconciliation
from app.services.base import BaseModuleService


class LoanOutService(BaseModuleService):
    MODULE = "loan_out"
    ENTITY = "借展档案"
    OPERATION_TERM = "提交申请"
    ACTION_HOLD = None
    LIST_FIELDS = ["藏品编号", "借用单位", "借展项目", "借出日期", "应还日期", "经办人", "归还状态", "备注说明"]
    REQUIRED_FIELDS = ["藏品编号", "借用单位", "借展项目"]
    STATUS_ORDER = ["申请中", "已批准", "已借出", "已归还", "逾期未还"]
    ACTION_RULES = {"提交申请": "已批准", "批准借出": "已借出", "确认归还": "已归还", "催还通知": "逾期未还"}
    NEGATIVE_ACTIONS = []

    def _check_action(self, entry: dict[str, Any], action: str) -> str | None:
        if action == "批准借出":
            allowed, message = reconciliation.loan_coverage_gate(entry)
            return None if allowed else message
        return None

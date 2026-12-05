"""保险核对与缺保恢复回归测试。

运行：``backend/.venv/bin/python -m unittest discover -s backend/tests``
存放：``backend/tests``（pytest 在未安装时也能用 unittest 直接跑）。
"""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from datetime import date


def _fresh_db():
    path = tempfile.mkdtemp(prefix="reconcile-")
    os.environ["WORKBENCH_DB"] = os.path.join(path, "workbench.sqlite3")
    return path


class ReconcileCaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = _fresh_db()
        # 重新导入，让 store 指向新的临时库。
        import importlib

        from app import store as store_module

        importlib.reload(store_module)
        from app.services import reconciliation

        cls.recon = reconciliation

    @classmethod
    def tearDownClass(cls):
        import shutil

        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        # 每个用例重置内部台账到种子状态；种子只读，按深拷贝重建。
        from app.store import store

        with store.edit_many(["_gap_case", "_coverage_receipt",
                              "_fee_confirmation", "_loan_receipt",
                              "_reconcile_event"]) as records:
            for module in records:
                fresh = copy.deepcopy(self._seed(module))
                records[module][:] = fresh
                self._seed(module)[:] = copy.deepcopy(fresh)

    @staticmethod
    def _seed(module):
        from app.seed import SEED_ROWS

        return SEED_ROWS[module]

    def _clear_receipts(self):
        from app.store import store

        with store.edit_many(["_coverage_receipt", "_fee_confirmation",
                              "_gap_case"]) as records:
            records["_coverage_receipt"][:] = []
            records["_fee_confirmation"][:] = []
            case = next(row for row in records["_gap_case"] if row["id"] == 1)
            case["采用依据"] = None
            case["唯一正式费用"] = None
            case["核对状态"] = "待补保"

    # ── 缺口与核对单 ──────────────────────────────────────────────

    def test_gap_is_detected_and_checklist_allows_handover(self):
        detail = self.recon.case_detail(1)
        checklist = detail["checklist"]
        self.assertEqual(checklist["缺口区间"], {"start": "2026-12-13", "end": "2026-12-15"})
        self.assertEqual(checklist["缺口天数"], 3)
        self.assertTrue(checklist["待补单已发出"])
        self.assertIn("整理交接材料", [item["事项"] for item in checklist["可继续办理"]])
        self.assertIn("正式延期", [item["事项"] for item in checklist["暂不可办理"]])

    def test_coverage_check_is_clean_after_extension(self):
        self.recon.formal_extension(1, {"延期至": "2026-12-15"})
        result = self.recon.check_loan_coverage(
            "ARTI-0001", "青铜鼎", (date(2026, 9, 15), date(2026, 12, 15)))
        self.assertTrue(result["有有效承保"])
        self.assertEqual(result["缺口"], [])

    # ── 唯一采用依据与唯一有效费用 ────────────────────────────────

    def test_two_companies_one_effective_fee(self):
        self.recon.submit_receipt(1, {"回执编号": "RCPT-NEW-0001"})
        self.recon.submit_receipt(1, {"回执编号": "RCPT-OLD-0001"})
        detail = self.recon.case_detail(1)
        fees = detail["fee_confirmations"]
        effective = [fee for fee in fees if fee["确认状态"] == "有效"]
        self.assertEqual(len(effective), 1)
        self.assertEqual(detail["adopted_basis"]["回执编号"], "RCPT-OLD-0001")
        # 已随交接材料发出的一份不能被后到的新公司回执顶掉。
        self.assertEqual(effective[0]["确认单号"], "FEE-GAP-2026-0001-1")
        self.assertEqual([fee["确认状态"] for fee in fees if fee["确认状态"] != "有效"],
                         ["作废-重复承保"])

    def test_repost_same_receipt_does_not_add_fee(self):
        self.recon.submit_receipt(1, {"回执编号": "RCPT-OLD-0001"})
        before = len(self.recon.case_detail(1)["fee_confirmations"])
        for _ in range(3):
            receipt, message = self.recon.submit_receipt(1, {"回执编号": "RCPT-OLD-0001"})
        after = len(self.recon.case_detail(1)["fee_confirmations"])
        self.assertEqual(before, after)
        self.assertIn("未重复增加费用", message)
        self.assertEqual(receipt["重复投递次数"], 4)

    # ── 正式延期与保险核对结束 ────────────────────────────────────

    def test_extension_records_adopted_basis_and_fee(self):
        extension = self.recon.formal_extension(1, {"延期至": "2026-12-15"})
        self.assertEqual(extension["采用依据"]["回执编号"], "RCPT-OLD-0001")
        self.assertEqual(extension["正式费用"]["确认状态"], "有效")
        self.assertEqual(extension["新增区间"], {"start": "2026-12-13", "end": "2026-12-15"})
        self.assertEqual(self.recon.case_detail(1)["case"]["核对状态"], "延期已办-保险核对待结束")

    def test_finalize_freezes_stamp_fee_and_original_receipt(self):
        self.recon.formal_extension(1, {"延期至": "2026-12-15"})
        detail = self.recon.finalize_case(1)
        final = detail["final"]
        self.assertEqual(final["盖章险期"], {"start": "2026-12-13", "end": "2026-12-15"})
        self.assertEqual(final["唯一正式费用"]["确认单号"], "FEE-GAP-2026-0001-1")
        self.assertEqual(final["有效费用份数"], 1)
        original = final["原借出凭据"]
        self.assertEqual(original["原始保险区间"], {"start": "2026-09-15", "end": "2026-12-12"})
        self.assertEqual([item["时间"] for item in original["原交接时间"]],
                         ["2026-09-10 09:00", "2026-09-16 14:00"])
        self.assertTrue(detail["followup"]["全部结束"])

    def test_finalize_without_valid_coverage_is_rejected(self):
        self._clear_receipts()
        with self.assertRaises(self.recon.ReconcileError) as ctx:
            self.recon.finalize_case(1)
        self.assertIn("有效承保", ctx.exception.message)
        self.assertIsNotNone(ctx.exception.checklist)

    def test_extension_without_coverage_is_rejected_with_checklist(self):
        self._clear_receipts()
        with self.assertRaises(self.recon.ReconcileError) as ctx:
            self.recon.formal_extension(1, {"延期至": "2026-12-15"})
        self.assertIn("有效依据", ctx.exception.message)
        self.assertEqual(ctx.exception.checklist["核对单号"], "GAP-2026-0001")

    def test_formal_loan_requires_actual_coverage(self):
        with self.assertRaises(self.recon.ReconcileError) as ctx:
            self.recon.formal_loan(1, {"借出期限": {"start": "2026-09-15", "end": "2026-12-20"}})
        self.assertIn("已实际承保", ctx.exception.message)

    def test_handover_materials_continue_while_uncovered(self):
        loan = self.recon.add_handover_material(1, {"名称": "补保核对单回执"})
        self.assertEqual(len(loan["交接材料"]), 2)
        self.assertEqual(loan["交接材料"][-1]["名称"], "补保核对单回执")


if __name__ == "__main__":
    unittest.main()

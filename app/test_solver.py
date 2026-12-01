"""求解器与 Web 路由自测。

运行：python -m unittest -v
"""

import html
import random
import re
import unittest

from solver import (
    MAX_W,
    Rule,
    Ticket,
    feasible_branch,
    solve,
    _branches_of,
)
from app import PRESETS, app, ticket_to_csv


def interval(rid, weight, low, high):
    return Rule(rid, "interval", weight=weight, low=low, high=high)


def diff(rid, c):
    return Rule(rid, "diff", max_diff=c)


class SolverPropertyTests(unittest.TestCase):
    def _assert_witness(self, result, old, new):
        self.assertTrue(result.solvable)
        t = result.ticket
        self.assertIsNone(t.validate_hard())
        # 基础规则全部通过
        for r in old + [r for r in new if r.rid != result.target.rid]:
            ok, _ = r.evaluate(t)
            self.assertTrue(ok, f"基础规则 {r.rid} 应通过，实际磅单 {t}")
        # 目标规则必须退回
        ok, _ = result.target.evaluate(t)
        self.assertFalse(ok, "目标规则应退回")
        # 分支条件成立
        from solver import _branch_holds
        self.assertTrue(_branch_holds(t, result.branch))

    def test_solvable_preset_via_solver(self):
        p = PRESETS["solvable"]
        old = [Rule(f"O{i+1}", **r) for i, r in enumerate(p["old"])]
        new = [Rule(f"N{i+1}", **r) for i, r in enumerate(p["new"])]
        target = f"N{p['target']}"
        result = solve(old, new, target)
        self._assert_witness(result, old, new)
        self.assertEqual(result.target.max_diff, 200)

    def test_unsolvable_preset_core_of_two(self):
        p = PRESETS["unsolvable"]
        old = [Rule(f"O{i+1}", **r) for i, r in enumerate(p["old"])]
        new = [Rule(f"N{i+1}", **r) for i, r in enumerate(p["new"])]
        target = f"N{p['target']}"
        result = solve(old, new, target)
        self.assertFalse(result.solvable)
        self.assertEqual({r.rid for r in result.core}, {"O1", "N1"})
        # 核心阻断性：core + 硬约束 + 目标拒收条件 => 全部分支不可行
        base = result.core
        for b in _branches_of(result.target):
            self.assertIsNone(feasible_branch(base, b))
        # 最小性：少任一项 => 至少一个分支可行
        for r in result.core:
            rest = [x for x in base if x.rid != r.rid]
            self.assertTrue(
                any(feasible_branch(rest, b) is not None
                    for b in _branches_of(result.target)),
                f"去掉 {r.rid} 后应当有解",
            )

    def test_target_untriggerable_alone_gives_empty_core(self):
        # 目标规则要求 D>100000，固定限制下不可能触发，阻断集应为空
        new = [interval("N1", "declared_net", 0, MAX_W)]
        result = solve([], new, "N1")
        self.assertFalse(result.solvable)
        self.assertEqual(result.core, [])

    def test_diff_rule_solvable_high_side(self):
        # 目标 diff c=100；存在 D-N>=101 的空间
        old = [interval("O1", "actual_net", 0, 500)]
        new = [diff("N1", 100)]
        result = solve(old, new, "N1")
        self._assert_witness(result, old, new)
        self.assertGreaterEqual(
            result.ticket.declared_net - result.ticket.actual_net, 101
        )

    def test_gross_tare_dependency_blocks_branch(self):
        # G/T 的可达 N 范围为 [400,1000]；目标规则把 N 限定在该整个范围上，
        # 两个拒收分支（N<400 或 N>1000）都无法实现 => 无解，阻断集 {O1,O2}
        old = [interval("O1", "gross", 500, 1000),
               interval("O2", "tare", 0, 100)]
        new = [interval("N1", "actual_net", 400, 1000)]
        result = solve(old, new, "N1")
        self.assertFalse(result.solvable)
        self.assertEqual({r.rid for r in result.core}, {"O1", "O2"})

    def test_boundary_values_zero_and_max(self):
        # 全 0 磅单是合法样单
        t = Ticket(0, 0, 0)
        self.assertIsNone(t.validate_hard())
        self.assertEqual(t.actual_net, 0)
        t2 = Ticket(MAX_W, MAX_W, MAX_W)
        self.assertIsNone(t2.validate_hard())
        bad = Ticket(10, 20, 0)
        self.assertIsNotNone(bad.validate_hard())

    def test_diff_zero_threshold_witness(self):
        res = solve([], [diff("N1", 0)], "N1")
        self.assertTrue(res.solvable)
        self.assertGreaterEqual(
            abs(res.ticket.declared_net - res.ticket.actual_net), 1
        )

    def test_full_domain_upper_bound_construction(self):
        old = [interval("O1", "declared_net", 99990, MAX_W)]
        res = solve(old, [diff("N1", 5)], "N1")
        self.assertTrue(res.solvable)
        self.assertGreaterEqual(
            abs(res.ticket.declared_net - res.ticket.actual_net), 6
        )
        self.assertLessEqual(res.ticket.gross, MAX_W)

    def test_low_branch_witness_uses_zero(self):
        old = [interval("O1", "declared_net", 0, 0)]
        new = [interval("N1", "declared_net", 10, MAX_W)]
        res = solve(old, new, "N1")
        self.assertTrue(res.solvable)
        self.assertEqual(res.ticket.declared_net, 0)
        self.assertEqual(res.branch.branch_type, "interval_low")

    def test_rule_validation(self):
        self.assertIsNotNone(interval("X", "gross", 9, 8).validate())
        self.assertIsNotNone(interval("X", "gross", -1, 8).validate())
        self.assertIsNotNone(diff("X", -1).validate())
        self.assertIsNone(diff("X", 0).validate())

    def test_csv_roundtrip(self):
        import csv as csvmod
        import io
        t = Ticket(5000, 2000, 2950)
        text = ticket_to_csv(t)
        rows = list(csvmod.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["gross_kg", "tare_kg", "declared_net_kg"])
        self.assertEqual(rows[1], ["5000", "2000", "2950"])
        self.assertEqual(len(rows), 2)


class BruteForceCrossCheck(unittest.TestCase):
    """小域 [0,30] 随机规则：穷举所有磅单，与求解器结论交叉验证。"""

    DOMAIN = 30

    def _random_rules(self, rng, prefix, count):
        rules = []
        for i in range(count):
            rid = f"{prefix}{i + 1}"
            if rng.random() < 0.65:
                weight = rng.choice(("gross", "tare", "declared_net", "actual_net"))
                a, b = sorted((rng.randint(0, self.DOMAIN),
                               rng.randint(0, self.DOMAIN)))
                rules.append(Rule(rid, "interval", weight=weight, low=a, high=b))
            else:
                rules.append(Rule(rid, "diff", max_diff=rng.randint(0, self.DOMAIN)))
        return rules

    def _all_tickets(self):
        for g in range(self.DOMAIN + 1):
            for t in range(g + 1):
                for d in range(self.DOMAIN + 1):
                    yield Ticket(g, t, d)

    def _brute_solvable(self, base, target):
        for tk in self._all_tickets():
            if all(r.evaluate(tk)[0] for r in base) and not target.evaluate(tk)[0]:
                return True
        return False

    def test_random_scenarios(self):
        from solver import _branch_holds
        rng = random.Random(20261130)
        checked = {"sat": 0, "unsat": 0}
        # 四条基准区间规则把有效搜索空间压到 [0, DOMAIN]，与暴力枚举空间对齐
        bounds = [
            Rule(f"B{i+1}", "interval", weight=w, low=0, high=self.DOMAIN)
            for i, w in enumerate(("gross", "tare", "declared_net", "actual_net"))
        ]
        for _ in range(60):
            old = self._random_rules(rng, "O", rng.randint(0, 3))
            new = self._random_rules(rng, "N", rng.randint(1, 4))
            target = rng.choice(new)
            base = bounds + old + [r for r in new if r.rid != target.rid]

            result = solve(old, new, target.rid, fixed_rules=bounds)
            expect_sat = self._brute_solvable(base, target)

            if result.solvable:
                checked["sat"] += 1
                self.assertTrue(expect_sat)
                tk = result.ticket
                self.assertIsNone(tk.validate_hard())
                self.assertTrue(all(r.evaluate(tk)[0] for r in base))
                self.assertFalse(target.evaluate(tk)[0])
                self.assertTrue(_branch_holds(tk, result.branch))
            else:
                checked["unsat"] += 1
                self.assertFalse(expect_sat)
                # 阻断性：满足 core（连同基准域规则）的磅单不可能触发目标
                for tk in self._all_tickets():
                    if all(r.evaluate(tk)[0] for r in bounds + result.core):
                        self.assertTrue(
                            target.evaluate(tk)[0],
                            f"core 未挡住磅单 {tk}",
                        )
                # 最小性：少任一项（基准域仍视为固定限制）就存在可触发目标的磅单
                for r in result.core:
                    rest = [x for x in result.core if x.rid != r.rid]
                    self.assertTrue(
                        self._brute_solvable(bounds + rest, target),
                        f"删除 {r.rid} 后仍无解，阻断集非最小",
                    )
        # 两类情形都应被覆盖到
        self.assertGreater(checked["sat"], 10)
        self.assertGreater(checked["unsat"], 10)


def _form_payload(preset_key):
    p = PRESETS[preset_key]
    data = {}
    for i, r in enumerate(p["old"]):
        data[f"old_{i}_kind"] = r["kind"]
        if r["kind"] == "interval":
            data[f"old_{i}_weight"] = r["weight"]
            data[f"old_{i}_low"] = str(r["low"])
            data[f"old_{i}_high"] = str(r["high"])
        else:
            data[f"old_{i}_max_diff"] = str(r["max_diff"])
    for i, r in enumerate(p["new"]):
        data[f"new_{i}_kind"] = r["kind"]
        if r["kind"] == "interval":
            data[f"new_{i}_weight"] = r["weight"]
            data[f"new_{i}_low"] = str(r["low"])
            data[f"new_{i}_high"] = str(r["high"])
        else:
            data[f"new_{i}_max_diff"] = str(r["max_diff"])
    data["target_id"] = f"N{p['target']}"
    return data


class WebRouteTests(unittest.TestCase):
    def setUp(self):
        app.testing = True
        self.client = app.test_client()

    def _solve(self, data):
        return self.client.post("/solve", data=data)

    def _result_page_snapshot(self, preset_key):
        """返回 (结果页 HTML, 下载表单的 (snapshot, digest) 字段值)。"""
        resp = self._solve(_form_payload(preset_key))
        body = resp.get_data(as_text=True)
        snap = re.search(
            r'<input type="hidden" name="snapshot" value="([^"]*)">', body)
        digest = re.search(
            r'<input type="hidden" name="snapshot_digest" value="([^"]*)">', body)
        self.assertIsNotNone(snap, "结果页应内嵌快照")
        self.assertIsNotNone(digest, "结果页应内嵌快照摘要")
        return body, (html.unescape(snap.group(1)), html.unescape(digest.group(1)))

    def _download(self, snapshot):
        return self.client.post("/download", data={
            "snapshot": snapshot[0], "snapshot_digest": snapshot[1],
        })

    def _page_csv(self, body):
        m = re.search(r'<pre class="csv">(.*?)</pre>', body, re.S)
        self.assertIsNotNone(m)
        return html.unescape(m.group(1))

    def test_index_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("新规则触发样单求解", resp.get_data(as_text=True))

    def test_solvable_flow_and_download_gate(self):
        body, snapshot = self._result_page_snapshot("solvable")
        self.assertEqual(self._solve(_form_payload("solvable")).status_code, 200)
        self.assertIn("有解", body)
        self.assertIn("下载样单 CSV", body)

        dl = self._download(snapshot)
        self.assertEqual(dl.status_code, 200)
        self.assertIn("text/csv", dl.headers["Content-Type"])
        self.assertIn("attachment", dl.headers["Content-Disposition"])
        # 下载内容必须与结果页展示的那份 CSV 逐字一致
        self.assertEqual(dl.get_data(as_text=True), self._page_csv(body))
        lines = dl.get_data(as_text=True).strip().split("\n")
        self.assertEqual(len(lines), 2)

    def test_download_ignores_edited_rule_form(self):
        """改填规则但不重新求解时，仍只下载原结果页展示的那份 CSV。"""
        body, snapshot = self._result_page_snapshot("solvable")
        edited = dict(_form_payload("solvable"))
        edited["old_0_high"] = "1000"          # 表单已改，但未重新求解
        edited["new_2_max_diff"] = "0"
        edited["target_id"] = "N1"
        resp = self.client.post("/download", data={
            "snapshot": snapshot[0], "snapshot_digest": snapshot[1],
            **edited,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_data(as_text=True), self._page_csv(body))

    def test_each_result_page_downloads_its_own_csv(self):
        """两个结果页（含其他标签页）各自下载自己展示的那份 CSV。"""
        body_a, snap_a = self._result_page_snapshot("solvable")
        body_b, snap_b = self._result_page_snapshot("solvable")

        # 换一组仍可求解的规则，生成与 A 不同的样单
        other = _form_payload("solvable")
        other["old_0_low"] = "4000"
        other["old_0_high"] = "100000"
        other["old_1_high"] = "100000"
        other["new_0_low"] = "0"
        resp_other = self._solve(other)
        self.assertEqual(resp_other.status_code, 200)
        body_c = resp_other.get_data(as_text=True)
        snap_c = (
            html.unescape(re.search(
                r'<input type="hidden" name="snapshot" value="([^"]*)">',
                body_c).group(1)),
            html.unescape(re.search(
                r'<input type="hidden" name="snapshot_digest" value="([^"]*)">',
                body_c).group(1)),
        )
        csv_c = self._page_csv(body_c)
        self.assertNotEqual(csv_c, self._page_csv(body_a))

        for body, snapshot in ((body_a, snap_a), (body_b, snap_b),
                               (body_c, snap_c)):
            dl = self._download(snapshot)
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(dl.get_data(as_text=True), self._page_csv(body))

        # A 的快照在 C 求解之后依旧只给 A 的样单
        self.assertEqual(self._download(snap_a).get_data(as_text=True),
                         self._page_csv(body_a))

    def test_tampered_snapshot_is_rejected_in_place(self):
        body, snapshot = self._result_page_snapshot("solvable")
        raw, digest = snapshot
        bad = raw.replace('"gross":1000', '"gross":9999')
        self.assertNotEqual(bad, raw)
        resp = self.client.post("/download", data={
            "snapshot": bad, "snapshot_digest": digest})
        self.assertEqual(resp.status_code, 400)
        text = resp.get_data(as_text=True)
        self.assertIn("快照校验失败", text)
        self.assertIn("不能下载", text)
        self.assertNotIn("gross_kg,tare_kg,declared_net_kg", text)

    def test_missing_or_legacy_rule_form_download_is_rejected(self):
        """未携带快照的旧式请求（含页面被清空后的空表单）被拒绝且指明原因。"""
        resp = self.client.post("/download", data=_form_payload("solvable"))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("缺少结果页快照", resp.get_data(as_text=True))
        empty = self.client.post("/download", data={})
        self.assertEqual(empty.status_code, 400)

    def test_gate_failure_reports_reason_on_result_page(self):
        """快照本身可解析但样单不满足闸门时，在原结果页说明原因且不下发文件。"""
        from app import _sign, _snapshot_payload
        from solver import _branches_of
        p = PRESETS["solvable"]
        old = [Rule(f"O{i+1}", **r) for i, r in enumerate(p["old"])]
        new = [Rule(f"N{i+1}", **r) for i, r in enumerate(p["new"])]
        target = new[p["target"] - 1]
        # 一张违反旧版毛重下限、但仍会退回目标规则的样单
        bad_ticket = Ticket(gross=500, tare=400, declared_net=301)
        payload = _snapshot_payload(old, new, target.rid, bad_ticket,
                                    _branches_of(target)[0])
        resp = self.client.post("/download", data={
            "snapshot": payload, "snapshot_digest": _sign(payload)})
        self.assertEqual(resp.status_code, 409)
        body = resp.get_data(as_text=True)
        self.assertIn("复核失败", body)
        self.assertIn("旧版规则 O1 未通过", body)
        # 原结果页仍在：展示该样单与试跑结果，但下载按钮被闸门关闭
        self.assertIn("旧版校验结果", body)
        self.assertIn("500,400,301", body)
        self.assertNotIn("download-form", body)

    def test_unsolvable_flow_blocks_download(self):
        data = _form_payload("unsolvable")
        resp = self._solve(data)
        body = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("无解", body)
        self.assertIn("O1", body)
        self.assertIn("N1", body)
        self.assertNotIn("下载样单 CSV", body)
        self.assertNotIn('name="snapshot"', body)

        dl = self.client.post("/download", data=data)
        self.assertEqual(dl.status_code, 400)

    def test_invalid_input_rejected(self):
        resp = self.client.post("/solve", data={
            "old_0_kind": "interval", "old_0_weight": "gross",
            "old_0_low": "9", "old_0_high": "8",
            "new_0_kind": "diff", "new_0_max_diff": "10",
            "target_id": "N1",
        })
        self.assertEqual(resp.status_code, 400)

    def test_preset_pages_render(self):
        for key in PRESETS:
            resp = self.client.get(f"/?preset={key}")
            self.assertEqual(resp.status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)

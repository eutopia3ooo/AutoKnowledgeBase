"""Offline regression tests for the independent core reviewer."""
from copy import deepcopy
from threading import Barrier
import unittest

from batch_review import review_core
from intake_lab.workbench import code


def sample(count=3, blanks=0):
    quotes = [f"第{i+1}根桥柱承受了{i+2}吨压力。" for i in range(count)]
    pages = ["桥梁试验在室内进行。", "".join(quotes) + "以上仅适用于静载测试。", "横风测试另见附录。"]
    context = dict(title="桥梁受力", text=pages[1], page=2, page_start=0)
    rows, checks, coverage = {}, [], {}
    if quotes:
        claims = []
        rows["x"] = dict(bid="x", claims=claims)
        for quote in quotes:
            lo = pages[1].index(quote)
            item = dict(kind="point", claim=quote, quote=quote, start=lo, end=lo+len(quote))
            claims.append(item)
            checks.append((context, "x", item))
    for i in range(blanks):
        key = f"t{i}"
        pages.append(f"图版说明第{i+1}节。")
        rows[key] = dict(bid=key, claims=[], reason="仅排版说明")
        coverage[key] = dict(decision="no_claim", page=len(pages), reason=rows[key]["reason"],
                             context=dict(page=len(pages), text=pages[-1], page_start=0))
    coverage["refs"] = dict(decision="skip_references", page=3, reason="已确认参考文献")
    return rows, checks, coverage, pages


def authorize(records):
    return dict(items=[dict(id=item["id"], verdict="approve", reason=f"核对 {item['id']} 完毕")
                       for item in reversed(records)])


class CoreReviewTests(unittest.TestCase):
    def test_unbounded_core_count_and_compact_groups(self):
        rows, checks, coverage, pages = sample(73, 9)
        sizes, updates = [], []
        def ask(task, _validate, **kwargs):
            data = kwargs.get("proposals") or kwargs["blocks"]
            sizes.append((task, len(data)))
            reply = authorize(data)
            _validate(reply)
            return reply
        def update(stage, done, total, **extra):
            updates.append((stage, done, total))
        result = review_core(rows, checks, coverage, pages, ask, update)
        self.assertEqual(len(result["approved"]), 73)
        self.assertFalse(result["pending"] or result["gaps_pending"])
        self.assertEqual(sizes, [("review_batch", 8)]*9 + [("review_batch", 1)] +
                         [("review_gap_batch", 4)]*2 + [("review_gap_batch", 1)])
        self.assertIn(("review", 73, 73), updates)
        self.assertEqual(updates[-1], ("review_gap", 9, 9))
        self.assertNotIn("confirmation", coverage["refs"])
        self.assertEqual(coverage["t8"]["confirmation"], "核对 g9 完毕")
        self.assertEqual(result["approved"][code(["x", checks[0][2]])], "核对 p1 完毕")

    def test_deferred_invalid_and_missing_verdict_do_not_drop_peers(self):
        inputs = sample(8)
        def ask(task, **kwargs):
            self.assertEqual(task, "review_batch")
            items = authorize(kwargs["proposals"])["items"]
            items[0].update(verdict="defer", reason="不属于核心贡献")
            items[1].update(quote="模型误抄了原文")
            items[2].update(id="unknown")
            items[3].update(reason=" ")
            items[4].update(verdict="reject", reason="与正文相反")
            items.append(dict(items[5]))
            return dict(items=items)
        result = review_core(*inputs, ask)
        self.assertEqual(set(result["approved"]), {code(["x", c]) for _,_,c in inputs[1][:2]})
        self.assertEqual(len(result["pending"]), 6)
        self.assertEqual(len(set(result["pending"].values())), 5)

    def test_gap_evidence_is_independent_and_not_skipped(self):
        inputs = sample(2, 6)
        def ask(task, **kwargs):
            if task == "review_batch":
                return dict(items=[dict(id="p2", verdict="approve", reason="有引文支持")])
            result = authorize(kwargs["blocks"])
            for row in result["items"]:
                if row["id"] == "g3":
                    row.update(verdict="defer", reason="遗漏关键反例")
                if row["id"] == "g5":
                    row.update(non_claim=False)
            return result
        result = review_core(*inputs, ask)
        self.assertEqual(len(result["approved"]), 1)
        self.assertEqual(len(result["pending"]), 1)
        self.assertEqual(set(result["gaps_pending"]), {"t2", "t4"})
        self.assertNotIn("confirmation", inputs[2]["t2"])
        self.assertIn("confirmation", inputs[2]["t3"])

    def test_context_restored_and_repaired_quote_rechecked(self):
        rows, checks, coverage, pages = sample(1)
        before = code(["x", checks[0][2]])
        tasks = []
        def ask(task, _validate, **kwargs):
            tasks.append(task)
            self.assertIn("试验在室内", kwargs["before"])
            self.assertIn("横风测试", kwargs["after"])
            if task == "repair_core":
                reply = dict(claim="静载条件下第一根桥柱承受两吨压力。", quote=kwargs["text"])
            elif len(tasks) == 1:
                reply = dict(items=[dict(id="p1", verdict="defer", reason="引文过短，缺少适用范围")])
            else:
                self.assertNotIn("reason", kwargs)
                self.assertEqual(kwargs["proposal"]["quote"], pages[1])
                reply = authorize(kwargs["proposals"])
            _validate(reply)
            return reply
        result = review_core(rows, checks, coverage, pages, ask)
        self.assertEqual(tasks, ["review_batch", "repair_core", "review_batch"])
        self.assertEqual(result["repaired"], 1)
        self.assertNotIn(before, result["approved"])
        self.assertIn(code(["x", rows["x"]["claims"][0]]), result["approved"])
        self.assertEqual(checks[0][2]["end"], len(pages[1]))

    def test_unverified_or_disjoint_repair_cannot_replace_the_initial_claim(self):
        for variant in ("cross_page", "disjoint", "defer_again"):
            with self.subTest(variant=variant):
                inputs = sample(1)
                original = deepcopy(inputs[0])
                calls = []
                def ask(task, _validate, **kwargs):
                    calls.append(task)
                    if task == "repair_core":
                        quote = {"cross_page": kwargs["text"]+kwargs["after"],
                                 "disjoint": "静载测试", "defer_again": kwargs["text"]}[variant]
                        reply = dict(claim="仍需核实的陈述", quote=quote)
                    else:
                        reply = dict(items=[dict(id=kwargs["proposals"][0]["id"],
                                                 verdict="repair", reason="跨页断句")])
                    _validate(reply)
                    return reply
                result = review_core(*inputs, ask)
                self.assertFalse(result["approved"] or result["repaired"])
                self.assertEqual(len(result["pending"]), 1)
                self.assertEqual(inputs[0], original)
                self.assertEqual(calls.count("repair_core"), 1)
                self.assertEqual(len(calls), 3 if variant == "defer_again" else 2)

    def test_invalid_quote_and_noncore_skip_model(self):
        rows, checks, coverage, pages = sample(3)
        checks[0][2]["kind"] = "summary"
        checks[1][2]["end"] += 1
        def ask(task, **kwargs):
            self.assertEqual([x["id"] for x in kwargs["proposals"]], ["p3"])
            return authorize(kwargs["proposals"])
        result = review_core(rows, checks, coverage, pages, ask)
        self.assertEqual(len(result["pending"]), 2)
        self.assertEqual(len(result["approved"]), 1)

    def test_pending_extraction_cannot_be_confirmed_as_empty(self):
        rows, checks, coverage, pages = sample(0, 2)
        coverage["t0"].update(extraction_pending="本轮未能完成提炼", confirmation="旧记录")
        def ask(task, **kwargs):
            self.assertEqual(task, "review_gap_batch")
            self.assertEqual([x["page"] for x in kwargs["blocks"]], [5])
            return authorize(kwargs["blocks"])
        result = review_core(rows, checks, coverage, pages, ask)
        self.assertEqual(result["gaps_pending"], {"t0": "本轮未能完成提炼"})
        self.assertNotIn("confirmation", coverage["t0"])
        self.assertIn("confirmation", coverage["t1"])

    def test_review_after_extraction_retains_exact_block_and_proof(self):
        from core_extract import extract_core
        from intake_lab.workbench import Workbench
        pages = ["施工文件与测量方法。", "新桥荷载测量。\n静载实验中挠度下降三成。", "实验室名单。"]
        source = dict(sid="a"*64, name="test.pdf", identity={
            "title": "测量结果", "page_count": len(pages),
            "page_quality": [{"quality": "native"} for _ in pages]})
        def extract(task, _validate, **kwargs):
            reply = dict(claims=[dict(block="b2", lines=[2,2], claim="静载时挠度下降三成")],
                         reason="其余片段未描述新发现")
            _validate(reply)
            return reply
        def review(task, _validate, **kwargs):
            if task == "review_batch":
                self.assertIn(pages[0], kwargs["before"])
                self.assertIn(pages[2], kwargs["after"])
                self.assertEqual(kwargs["proposals"][0]["quote"], pages[1].splitlines()[1])
            return authorize(kwargs.get("proposals") or kwargs["blocks"])
        route = dict(category="工程", topics=[])
        rows, checks, gaps, coverage = extract_core(Workbench, source, pages, route, extract)
        result = review_core(rows, checks, coverage, pages, review)
        self.assertEqual(gaps, 2)
        self.assertEqual(len(result["approved"]), 1)
        self.assertFalse(result["gaps_pending"] or result["pending"])
        self.assertTrue(all(x.get("confirmation") for x in coverage.values()))

    def test_refuses_conflicting_identity_and_context(self):
        inputs = sample(2)
        def ask(task, **kwargs):
            response = authorize(kwargs["proposals"])
            response["items"][0]["start"] = False
            response["items"][1]["claim"] = "另一个命题"
            return response
        result = review_core(*inputs, ask)
        self.assertEqual(len(result["pending"]), 2)
        inputs[3][1] = "页面发生了变化。"
        result = review_core(*inputs, lambda *a, **k: self.fail("不能发送已变化的原文"))
        self.assertEqual(len(result["pending"]), 2)

    def test_single_old_protocol_requires_verbatim_echo(self):
        for valid in (False, True):
            def ask(task, **kwargs):
                if task == "review_gap_batch":
                    return dict(verdict="approve", non_claim=valid, reason="纯排版信息")
                return dict(verdict="approve", reason="静载证据", quote=kwargs["proposal"]["quote"] if valid else "")
            result = review_core(*sample(1,1), ask)
            self.assertEqual(bool(result["approved"]), valid)
            self.assertEqual(bool(result["gaps_pending"]), not valid)

    def test_malformed_batch_isolated_and_network_failures_propagate(self):
        def ask(task, **kwargs):
            if kwargs["proposals"][0]["id"] == "p1":
                return dict(err="malformed")
            return authorize(kwargs["proposals"])
        result = review_core(*sample(6), ask, batch_size=2)
        self.assertEqual((len(result["pending"]), len(result["approved"])), (2, 4))
        def cancel(*args, **kwargs):
            raise RuntimeError("调度中断")
        with self.assertRaisesRegex(RuntimeError, "调度中断"):
            review_core(*sample(7), cancel, workers=2, batch_size=2)

    def test_bounded_parallelism_and_duplicate_rejection(self):
        barrier = Barrier(2)
        def ask(task, **kwargs):
            barrier.wait(timeout=5)
            return authorize(kwargs["proposals"])
        result = review_core(*sample(4), ask, workers=2, batch_size=2)
        self.assertEqual(len(result["approved"]), 4)
        inputs = sample(1)
        inputs[1].append(inputs[1][0])
        with self.assertRaisesRegex(ValueError, "重复"):
            review_core(*inputs, ask)


if __name__ == "__main__":
    unittest.main()

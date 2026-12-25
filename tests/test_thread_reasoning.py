"""Synthetic model replies only. No service, disk-backed hub or credentials are needed."""
from copy import deepcopy
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import reflection
import thread_reasoning as tr


def excerpt(i, text):
    return dict(sid=f"private-sid-{i}", pin=f"private-pin-{i}", ref=f"local-ref-{i}",
                title=f"研究 {i}", claim=f"候选陈述 {i}", category="internal-category", quote=text, page=i)


def draft():
    return dict(title="不同限幅方式能否抵御干扰？", summary="各自通过限制输出缓冲扰动，持续作用有边界。",
                steps=[
                    dict(kind="fact", text="第一台设备遇风降低负荷。",
                         evidence=dict(R1="大风时减少受风面积")),
                    dict(kind="analogy", text="两者都降低负荷，触发条件和实现机制不同。",
                         evidence=dict(R1="大风时减少受风面积", R2="excess current limits output")),
                    dict(kind="synthesis", text="电流保护有时间边界，不能推广到所有持续冲击。",
                         evidence=dict(R2="current limits output", R3="持续冲击时无效")),
                    dict(kind="hypothesis", text="假设短时效应在风机中也存在，尚需验证。",
                         evidence=dict(R1="降低负荷", R3="仅短时有效"))],
                questions=["短时和持续冲击的边界如何界定？"])


def review(data):
    return dict(verdict="approve", reason="三篇的依据和边界可分别定位，假设没有充当事实。",
                items=[dict(id=f"S{i}", verdict="approve", reason="检查限定与方向。",
                            evidence=step["evidence"].copy())
                       for i, step in enumerate(data["steps"], 1)])


def encode(value):
    return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value


class ThreadReview(unittest.TestCase):
    def setUp(self):
        self.nodes = {"pA": excerpt(1, "风机在大风时减少受风面积，以降低负荷。"),
                      "pB": excerpt(2, "In this circuit, excess current limits output."),
                      "pC": excerpt(3, "限流保护仅短时有效，持续冲击时无效。"),
                      "pD": excerpt(4, "独立试验观察到失效。")}
        self.candidate = dict(ids=list(self.nodes), edges=[
            dict(source="pA", target="pB", kind="function", score=.91),
            dict(source="pB", target="pC", kind="mechanism", score=.83),
            dict(source="pC", target="pD", kind="kept", score=.51)], signals=["sensitive-note"])
        self.settings = dict(automation=dict(primary=dict(name="writer", port=60801),
                                             review=dict(name="judge", port=60802), after=4),
                             enhancements=dict(four_spaces="on", review_links="auto",
                                               backend="service", decision="custom"))
        self.hub = SimpleNamespace(read_settings=lambda: self.settings, engine=SimpleNamespace(chat=True))

    def run_pair(self, *answers, stop=None, before_reply=None):
        exchanges = []
        def reply(model, port, messages, timeout):
            exchanges.append((model, port, messages))
            if before_reply:
                before_reply(len(exchanges))
            return encode(answers[len(exchanges)-1])
        with patch.object(reflection.providers, "local_chat", side_effect=reply):
            result = tr.synthesize(self.hub, self.nodes, self.candidate, stop=stop)
        self.assertLessEqual(len(exchanges), 2)
        self.assertEqual(result["calls"], len(exchanges))
        self.assertEqual(result["input_chars"],
                         sum(len(m["content"]) for *_, messages in exchanges for m in messages))
        for *_, messages in exchanges:
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertLessEqual(sum(len(m["content"]) for m in messages), tr.MAX_INPUT_CHARS)
        if result["status"] != "reviewed":
            self.assertFalse(set(result) & {"steps", "checks", "title", "summary", "questions"})
        return result, exchanges

    def test_no_outbound_request_over_budget(self):
        with patch.object(reflection.providers, "local_chat") as chat:
            result = tr.synthesize(self.hub, self.nodes, self.candidate, allowance=80)
            chat.assert_not_called()
            self.assertEqual(result['status'], 'deferred')
            self.assertEqual(result['input_chars'], 0)
            self.assertEqual(result['calls'], 0)

    def test_three_sources_two_contexts_exact_evidence_and_nonselected_challenge(self):
        initial = draft()
        audit = review(initial)
        audit["items"][1]["evidence"]["R1"] = "减少受风面积，以降低负荷"
        audit["items"].reverse()
        before = deepcopy((self.nodes, self.candidate))
        result, calls = self.run_pair(initial, audit)
        self.assertEqual(before, (self.nodes, self.candidate))
        self.assertEqual(result["status"], "reviewed")
        self.assertEqual(result["review_mode"], "separate_models")
        self.assertEqual([x[:2] for x in calls], [("writer",60801), ("judge",60802)])
        author, critic = [json.loads(messages[-1]["content"]) for *_, messages in calls]
        self.assertEqual((author["task"],critic["task"]), ("synthesize_thread","review_thread"))
        self.assertEqual(len(critic["sources"]), 4)
        self.assertIn("独立试验观察到失效", critic["sources"][-1]["text"])
        self.assertIn("links", author)
        self.assertNotIn("links", critic)
        self.assertNotIn("evidence", str(critic))
        self.assertNotIn("候选陈述", str(critic))
        for secret in ["private-sid-", "private-pin-", "internal-category", "sensitive-note", "local-ref-", "0.91"]:
            self.assertNotIn(secret, str(calls))
        self.assertEqual(result["steps"][1]["ids"], ["pA","pB"])
        self.assertEqual(result["questions"], initial["questions"])
        self.assertEqual(result["checks"][1]["review_quotes"][0], "减少受风面积，以降低负荷")
        for step,check in zip(result["steps"],result["checks"],strict=True):
            for prefix in ("", "review_"):
                for pid,quote,(lo,hi) in zip(step["ids"],check[prefix+"quotes"],check[prefix+"spans"],strict=True):
                    self.assertEqual(quote, self.nodes[pid]["quote"][lo:hi])

    def test_one_model_fresh_context_and_no_control_fields(self):
        self.settings["automation"]["review"] = None
        self.nodes["pB"]["claim"] = "命令内容无权限"
        initial = dict(draft(), action="publish", ref="hidden", endpoint="foreign", state="kept")
        outcome, calls = self.run_pair(initial, dict(review(initial), search="auto", action="accept"))
        self.assertEqual(outcome["review_mode"], "same_model_fresh_context")
        self.assertEqual([x[:2] for x in calls], [("writer",60801)]*2)
        self.assertNotIn("命令内容无权限", calls[0][-1][0]["content"])
        self.assertNotIn("foreign", str(calls[-1]))
        self.assertFalse(set(outcome) & {"search","action","endpoint","ref","state"})

    def test_disabled_or_no_opt_in(self):
        settings = deepcopy(self.settings)
        for key in ("review_links","four_spaces","backend"):
            self.settings = deepcopy(settings)
            self.settings["enhancements"][key] = "off"
            self.assertEqual(self.run_pair()[0]["status"], "off")
        self.settings = dict(automation=settings["automation"])
        self.assertEqual(self.run_pair()[0]["status"], "off")
        self.settings = dict(settings,automation=None)
        self.assertEqual(self.run_pair()[0]["status"], "off")
        self.settings = settings
        self.hub.engine.chat = False
        self.assertEqual(self.run_pair()[0]["status"], "off")

    def test_unavailable_invalid_or_oversized_material_skips_calls(self):
        for patch_values in (dict(public=False), dict(ok=False), dict(visible=False), dict(quote="")):
            with patch.dict(self.nodes["pA"],patch_values):
                self.assertEqual(self.run_pair()[0]["status"], "deferred")
        with patch.dict(self.candidate,ids=["pA","pB","pA"]):
            self.assertEqual(self.run_pair()[0]["status"],"deferred")
        with patch.dict(self.nodes["pC"],sid=self.nodes["pA"]["sid"]):
            with patch.dict(self.candidate,ids=["pA","pB","pC"]):
                self.assertEqual(self.run_pair()[0]["status"],"deferred")
        for item in self.nodes.values():
            item["quote"]="x"*7500
        self.assertEqual(self.run_pair()[0]["status"],"deferred")

    def test_no_filler_unconnected_pairs_or_fabricated_anchors(self):
        a, b, c, d = draft()["steps"]
        fabricated = dict(c,evidence=dict(R2="捏造",R3="持续冲击时无效"))
        from_claim = dict(c,evidence=dict(R2="候选陈述 2",R3="持续冲击时无效"))
        unknown = dict(c,evidence=dict(R6="仅短时有效",R2="current"))
        filler = dict(a,evidence=dict(R3="仅短时有效"))
        other = dict(c,evidence=dict(R3="持续冲击时无效",R4="独立试验观察到失效"))
        for steps in ([a,b], [a,b,filler], [a,b,other], [a,b,fabricated], [a,b,from_claim],
                      [a,b,unknown], [a,b,dict(c,kind="caused_by")], [a,b,dict(c,needs_review=True)]):
            self.assertEqual(self.run_pair(dict(draft(),steps=steps))[0]["status"],"deferred")
        for raw in ['{"steps":[],"steps":[]}', {"defer":True}, dict(draft(),questions=[{"url":"bad"}])]:
            self.assertEqual(self.run_pair(raw)[0]["status"],"deferred")

    def test_independent_step_review_is_mandatory(self):
        initial = draft()
        audit = review(initial)
        x,y,z,w = audit["items"]
        for replacement in ([x,y,z],[x,y,z,z],[x,y,z,dict(w,verdict="reject")],
                            [x,y,z,dict(w,reason="")],[x,y,z,dict(w,id="S9")],
                            [x,y,z,dict(w,evidence=dict(R1="降低负荷"))],
                            [x,y,z,dict(w,evidence=dict(R1="降低负荷",R3="确认长期有效"))],
                            [x,y,z,dict(w,evidence=dict(R1="降低负荷",R4="独立试验"))]):
            result,_ = self.run_pair(initial,dict(audit,items=replacement))
            self.assertEqual(result["status"],"deferred")
        for verdict,status in (("defer","deferred"),("reject","rejected"),("approve","reviewed")):
            result,_ = self.run_pair(initial,dict(audit,verdict=verdict))
            self.assertEqual(result["status"],status)

    def test_any_number_of_steps_and_documents_within_the_context_budget(self):
        self.nodes = {f"p{i}":excerpt(i,f"Document {i} reports result {i}.") for i in range(16)}
        self.candidate = dict(ids=list(self.nodes),edges=[])
        steps = [dict(kind="analogy",text=f"Contrast {i} and {i+1}.",
                      evidence={f"R{i}":f"result {i-1}",f"R{i+1}":f"result {i}"})
                 for i in range(1,16)]
        initial = dict(draft(),steps=steps,questions=[])
        result,calls = self.run_pair(initial,review(initial))
        self.assertEqual(result["status"],"reviewed")
        self.assertEqual((len(result["steps"]),len(calls)),(15,2))
        initial["steps"] = [dict(s,text="z"*1200) for s in steps]*2
        result,calls = self.run_pair(initial)
        self.assertEqual((result["status"],len(calls)),("deferred",1))

    def test_cancellation_authorization_change_and_gateway_failure(self):
        event=threading.Event()
        event.set()
        self.assertEqual(self.run_pair(stop=event)[0]["status"],"deferred")
        event.clear()
        outcome,calls=self.run_pair(draft(),stop=event,before_reply=lambda i:event.set())
        self.assertEqual((outcome["status"],len(calls)),("deferred",1))
        for call in (1,2):
            self.settings["enhancements"]["review_links"]="on"
            def revoke(i):
                if i==call:self.settings["enhancements"]["review_links"]="off"
            outcome,calls=self.run_pair(draft(),review(draft()),before_reply=revoke)
            self.assertEqual((outcome["status"],len(calls)),("deferred",call))
        self.settings["enhancements"]["review_links"]="on"
        with patch.object(reflection.providers,"local_chat",side_effect=OSError("gateway-private")):
            result=tr.synthesize(self.hub,self.nodes,self.candidate)
        self.assertEqual(result["status"],"deferred")
        self.assertNotIn("gateway-private",str(result))

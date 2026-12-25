"""Synthetic graphs only. No source documents, model providers or database access."""
import copy
import json
import math
import threading
import unittest

from thread_paths import discover_paths


def records(n, body="原文证据"):
    return {str(i):dict(sid=f"paper{i}",title=f"论文{i}",claim=f"命题{i}",quote=body,page=1,
                        category="同类",ref=f"ref{i}",pin=f"pin{i}") for i in range(n)}


def edge(a,b,kind="point",score=.74):
    return dict(source=str(a),target=str(b),kind=kind,score=score)


def chain(n):
    return [edge(i,i+1) for i in range(n-1)]


def triangle(start):
    return [edge(start,start+1),edge(start+1,start+2),edge(start+2,start)]


class MultiSourceDiscovery(unittest.TestCase):
    def assert_grounded(self,nodes,edges,group):
        self.assertEqual(set(group),{"ids","edges","signals"})
        self.assertGreaterEqual(len({nodes[p]["sid"] for p in group["ids"]}),3)
        self.assertEqual(len(group["ids"]),len(set(group["ids"])))
        reachable = {group["ids"][0]}
        for link in group["edges"]:
            self.assertIn(link,edges)
            a,b = link["source"],link["target"]
            self.assertNotEqual(nodes[a]["sid"],nodes[b]["sid"])
            self.assertTrue({a,b}&reachable)
            reachable.update([a,b])
        self.assertEqual(reachable,set(group["ids"]))

    def test_open_path_cross_space_and_unbounded_depth(self):
        nodes = records(21)
        sequence = ["mechanism","function","structure","point"]
        edges = [edge(i,i+1,sequence[i%4]) for i in range(20)]
        nodes["20"].update(claim="仅当条件不同才成立",category="另一类")
        group, = discover_paths(nodes,edges,focus=["0"])
        self.assert_grounded(nodes,edges,group)
        self.assertEqual(group["ids"],list(nodes))
        self.assertEqual(len(group["edges"]),20)
        cues = " ".join(group["signals"])
        for term in ("多跳","跨空间","跨分类","反例","功能","结构"):
            self.assertIn(term,cues)

    def test_missing_or_same_paper_cannot_bridge(self):
        nodes = records(7)
        nodes["2"]["sid"]=nodes["1"]["sid"]
        nodes["4"]["quote"]="   "
        self.assertEqual(discover_paths(nodes,[edge(0,1),edge(1,2),edge(2,3),edge(4,5),edge(4,6)]),[])
        self.assertEqual(discover_paths(nodes,[edge(0,1),edge(1,7),edge(7,3),edge(5,3)]),[])
        nodes["0"]["sid"]=nodes["3"]["sid"]
        self.assertEqual(discover_paths(nodes,[edge(0,1),edge(1,3),edge(3,2)]),[])

    def test_weak_edges_dangling_and_noise(self):
        nodes = records(4)
        malformed = [edge(1,2,"arbitrary"),edge(1,20),edge(2,2),None,{},["x"]]
        for score in (True,".5",.001,math.nan,math.inf,-.65,2):
            malformed.append(edge(1,2,score=score))
        self.assertEqual(discover_paths(nodes,[edge(0,1),edge(2,3),*malformed]),[])
        self.assertEqual(len(discover_paths(nodes,[edge(0,1,"similar",.08),edge(1,2,"similar",.09)])),1)

    def test_star_with_multiple_hypotheses(self):
        nodes = records(9)
        edges = [edge(i,0,"function") for i in range(1,9)]
        group, = discover_paths(nodes,edges)
        self.assert_grounded(nodes,edges,group)
        self.assertEqual(len(group["ids"]),9)
        self.assertIn("竞争解释","".join(group["signals"]))

    def test_circular_component_repeated_edges_and_direction(self):
        nodes = records(6)
        edges = chain(6)+[edge(5,0,"thread"),edge(1,0,score=.78),edge(1,0,score=.61),edge(2,1,"function")]
        group, = discover_paths(nodes,edges)
        self.assert_grounded(nodes,edges,group)
        self.assertIn(edge(1,0,score=.78),group["edges"])
        self.assertNotIn(edge(0,1),group["edges"])
        self.assertIn(edge(2,1,"function"),group["edges"])
        self.assertIn("回路","".join(group["signals"]))
        self.assertIn("已有脉络","".join(group["signals"]))

    def test_densities_and_bridges_are_different_candidates(self):
        nodes=records(6)
        edges=triangle(0)+triangle(3)+[edge(2,3,"mechanism")]
        groups=discover_paths(nodes,edges)
        self.assertEqual({frozenset(g["ids"]) for g in groups},
                         {frozenset("012"),frozenset("345"),frozenset("012345")})
        for group in groups:
            self.assert_grounded(nodes,edges,group)
        local = [g for g in groups if len(g["ids"])==3]
        self.assertTrue(all("密集" in "".join(g["signals"]) for g in local))

    def test_fresh_sources_prioritized_without_joining_components(self):
        nodes=records(9)
        edges=triangle(0)+triangle(3)+[edge(6,7,"similar",.1),edge(7,8,"similar",.1)]
        for focus in (["paper8"],["8"],"8"):
            group,=discover_paths(nodes,edges,focus=focus,max_candidates=1)
            self.assertEqual(set(group["ids"]),set("678"))
        groups=discover_paths(nodes,edges,max_candidates=2)
        self.assertEqual(len(groups),2)
        self.assertFalse(set(groups[0]["ids"])&set(groups[1]["ids"]))

    def test_no_extra_links_from_same_category(self):
        self.assertEqual(discover_paths(records(8),[]),[])
        self.assertEqual(discover_paths(records(8),[edge(0,1),edge(2,3),edge(4,5)]),[])

    def test_deterministic_no_mutations_and_rotation(self):
        nodes=records(9)
        edges=triangle(0)+triangle(3)+triangle(6)
        before=copy.deepcopy((nodes,edges))
        results=discover_paths(nodes,edges)
        self.assertEqual(results,discover_paths(nodes,edges[::-1]))
        self.assertEqual((nodes,edges),before)
        self.assertGreater(len({tuple(discover_paths(nodes,edges,step=i,max_candidates=1)[0]["ids"])
                                for i in range(9)}),1)
        self.assertEqual(discover_paths(nodes,edges,max_candidates=0),[])

    def test_budget_retains_evidence_unmodified(self):
        nodes=records(26,body="证"*290)
        edges=chain(26)
        groups=discover_paths(nodes,edges,budget=2400,max_candidates=3)
        self.assertTrue(groups)
        for group in groups:
            self.assert_grounded(nodes,edges,group)
            refs=[{k:r[k] for k in ("title","category","claim","quote","page")}
                  for p in group["ids"] for r in [nodes[p]]]
            self.assertLessEqual(len(json.dumps([refs,group],ensure_ascii=False,separators=(",",":"))),2400)
            self.assertTrue(all(len(n["quote"])==290 for n in refs))
        self.assertEqual(discover_paths(nodes,edges,budget=800),[])

    def test_stop_before_and_during_a_walk(self):
        nodes=records(1000)
        stop=threading.Event()
        stop.set()
        self.assertEqual(discover_paths(nodes,chain(1000),stop=stop),[])
        checks=[]
        def cancel():
            checks.append(1)
            return len(checks)>19
        self.assertEqual(discover_paths(nodes,chain(1000),stop=cancel),[])
        self.assertLess(len(checks),26)

    def test_invalid_inputs(self):
        for kw in ({"step":-1},{"budget":"tiny"},{"max_candidates":True}):
            with self.assertRaises(ValueError):
                discover_paths(records(3),chain(3),**kw)


if __name__=="__main__":
    unittest.main()

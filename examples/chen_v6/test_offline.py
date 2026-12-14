"""Regression tests for the public fixture, local evidence and request boundaries."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .__main__ import main
from .evidence import SyntheticFrame, run_evidence
from .long_task.host import TaskRun
from .long_task.planning import compile_plan
from .long_task.policy_ab import check_rules, split_draft
from .long_task.proposals import MODEL, commands, decode, fixture_cases, request_for
from .providers import TextSource, packed
from .supervisor import DecisionError, DEFAULT_TASK, LLMSupervisor
from .verification import symbolic_check


def read(path):
    return json.loads(path.read_bytes())


def cli(path, *flags):
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        return main(["--out", str(path), *flags])


class OfflineReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "paired"
        with patch("http.client.HTTPSConnection", side_effect=AssertionError("unexpected network")):
            if cli(cls.out) != 0:
                raise AssertionError("Offline replay did not finish")
        cls.data = read(cls.out / "summary.json")

    def test_paired_reference(self):
        m = self.data["metrics"]
        self.assertEqual(self.data["model_requests"], 0)
        self.assertEqual(self.data["robot_calls"], 0)
        self.assertFalse(self.data["execution_authorized"])
        self.assertEqual((m["pairs"], m["strict_pairs"]), (5, 4))
        self.assertEqual((m["plan_pairs"], m["same_plans"], m["matched_scenarios"]), (5, 5, 41))
        self.assertTrue(all(not case["same_draft"] for case in m["differences"]))
        self.assertEqual((m["A"]["tokens"], m["B"]["tokens"]), (2059, 5751))
        for arm in self.data["arms"].values():
            stats = arm["metrics"]
            self.assertEqual((stats["compiled"], stats["matched"], stats["cross_passed"]), (5, 41, 4))
            self.assertEqual(stats["outcomes"], {"paused": 26, "query_call": 3, "simulation_complete": 12})
            nodes = [node for case in arm["cases"] for node in case["plan"]["nodes"]]
            self.assertEqual(len(nodes), 12)
            self.assertEqual(sum(len(n["depends_on"] or ()) for n in nodes), 5)

    def test_compact_contract_and_audit(self):
        for side in ("A", "B"):
            for task in self.data["cases"]:
                folder = self.out / side / task["id"]
                plan = read(folder / "plan.json")
                self.assertEqual(set(plan), {"task_id", "execution_authorized", "contract", "nodes"})
                self.assertIs(plan["execution_authorized"], False)
                self.assertNotIn('"reason"', json.dumps(plan))
                self.assertNotIn('"reason"', json.dumps(read(folder / "qwen.json")))
                self.assertTrue(all(x["reason"] for x in read(folder / "logs/reasons.json")["steps"]))
                seen = set()
                for node in plan["nodes"]:
                    self.assertEqual(set(node), {"key", "skills", "depends_on"})
                    self.assertTrue(node["depends_on"] is None or node["depends_on"])
                    self.assertLessEqual(set(node["depends_on"] or []), seen)
                    seen.add(node["key"])
                first = read(folder / "without_observation.json")
                self.assertEqual(first["kind"], "observe")
                self.assertIs(first["execution_authorized"], False)

    def test_failed_check_returns_review_without_second_proposal(self):
        path = self.out.parent / "strict"
        self.assertEqual(cli(path, "--strict"), 1)
        data = read(path / "summary.json")
        m = data["metrics"]
        self.assertEqual((m["pairs"], m["strict_pairs"], m["plan_pairs"]), (4, 4, 4))
        self.assertEqual([m["matched"][k]["tokens"] for k in "AB"], [1608, 4602])
        self.assertEqual([m["matched"][k]["seconds"] for k in "AB"], [8.448, 17.094])
        self.assertEqual(data["cases"][0]["B"]["status"], "review")
        self.assertEqual(len(data["cases"][0]["B"]["calls"]), 1)
        self.assertFalse((path / "B/01/plan.json").exists())
        self.assertTrue((path / "B/01/review.json").is_file())

    def test_no_overwrite_and_complete_checksums(self):
        self.assertEqual(cli(self.out), 2)
        manifest = read(self.out / "checksums.json")
        actual = {p.relative_to(self.out).as_posix(): sha256(p.read_bytes()).hexdigest()
                  for p in self.out.rglob("*") if p.is_file() and p.name != "checksums.json"}
        self.assertEqual(actual, manifest)

    def test_query_preserves_call_and_rejects_corrupt_resume(self):
        plan = read(self.out / "A/05/plan.json")
        run = TaskRun(plan, plan["task_id"])
        request = run.next()
        saved = run.snapshot()
        resumed = TaskRun.resume(plan, saved)
        query = resumed.next()
        self.assertEqual((query["kind"], query["call_id"]), ("query_call", request["call_id"]))
        self.assertEqual(resumed.snapshot(), saved)
        saved["state"]["done"].append("box")
        with self.assertRaises(DecisionError):
            TaskRun.resume(plan, saved)
        with self.assertRaises(DecisionError):
            TaskRun(dict(plan, execution_authorized=True), plan["task_id"])

    def test_no_duplicate_preview_after_unanswered_call(self):
        traces = {t["scenario"]: t for t in self.data["arms"]["A"]["cases"][4]["trials"]}
        for case in ("lost", "no_return", "stale", "duplicate", "wrong_white"):
            self.assertEqual([v["skill"] for v in traces[case]["action_previews"]],
                             ["shelve_bowl", "move_box"])
        self.assertEqual(traces["lost"]["outcome"], "query_call")
        self.assertEqual(traces["stale"]["outcome"], "paused")
        self.assertEqual(traces["restore"]["action_previews"], traces["nominal"]["action_previews"])
        self.assertTrue(traces["restore"]["restart"])

    def test_protected_cup_checked_before_and_after_staging(self):
        traces = {t["scenario"]: t for t in self.data["arms"]["A"]["cases"][4]["trials"]}
        for case, preview_count in (("wrong_white", 2), ("white_moved", 3)):
            t = traces[case]
            self.assertEqual(len(t["action_previews"]), preview_count)
            self.assertEqual(t["completed"], ["shelf", "box"])
            self.assertEqual(t["verified_previews"], 2)
            self.assertEqual(t["outcome"], "paused")


class ProposalChecks(unittest.TestCase):
    def test_illegal_dependencies_and_model_authority(self):
        for payload in ({"depends_on": [2]}, {"depends_on": [1, 1]}, {"depends_on": [True]},
                        {"depends_on": "none"}, {"execute": False}, {"verified": True},
                        {"reason": " "}, {"extra": {"command": "move"}}):
            draft = fixture_cases()[0]["direct"]["draft"]
            draft["steps"][1].update(payload)
            with self.subTest(payload=payload), self.assertRaises(DecisionError):
                split_draft(draft, {})

    def test_missing_predecessors_and_protected_cup(self):
        draft = fixture_cases()[4]["direct"]["draft"]
        draft["steps"][0].pop("depends_on", None)
        self.assertIsNone(split_draft(draft, {})["steps"][0]["depends_on"])
        draft["steps"][-1]["action"] = "把白杯放到棕桌中央"
        with self.assertRaises(DecisionError):
            compile_plan(commands()[4], draft)

    def test_ellipsis_requires_unique_ordered_fragments(self):
        text = commands()[0]
        original = fixture_cases()[0]["policy"]["draft"]
        unchanged = deepcopy(original)
        with self.assertRaises(DecisionError):
            check_rules(text, original)
        review = []
        check_rules(text, original, quote_review=review)
        self.assertEqual(len(review), 1)
        self.assertEqual(original, unchanged)
        with self.assertRaises(DecisionError):
            check_rules(text + text, original, quote_review=[])

    def test_duplicate_keys_and_model_overreach(self):
        with self.assertRaises(DecisionError):
            decode(b'{"id": 1, "id": 2}')
        supervisor = LLMSupervisor(lambda *_a, **_kw: '{"action":"verify"}')
        with self.assertRaises(DecisionError):
            supervisor.decide({"allowed": ["probe"]})


class LocalEvidence(unittest.TestCase):
    def test_inferred_support_never_certifies_contact(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_evidence(Path(tmp))
        a = result["observations"]["explicit_only"]
        b = result["observations"]["depth_candidate"]
        self.assertEqual((a["status"], a["symbolic"]), ("unresolved", "not_run"))
        self.assertEqual((b["status"], b["symbolic"]), ("local_candidate_only", "passed"))
        self.assertFalse(b["physical_contact_verified"])
        self.assertIsNone(b["global_object_id"])
        self.assertFalse(b["execution_authorized"])
        controls = result["controls"]
        self.assertEqual(len(controls), 16)
        self.assertEqual([x["observable"] for x in controls
                          if x["expected"] != "positive" and x["guarded_B"]], ["hidden_spacer"])
        self.assertEqual(sum(x["guarded_A"] for x in controls), 1)
        self.assertEqual(sum(x["guarded_B"] for x in controls), 3)

    def test_wrong_simulated_object_blocks_visit(self):
        frame = SyntheticFrame()
        key = frame.keys["S"]
        rows, _ = frame.measure(key, frame.vision(key))
        with tempfile.TemporaryDirectory() as tmp:
            result = symbolic_check(rows, DEFAULT_TASK, "B", Path(tmp) / "test", fault="wrong_object")
        self.assertEqual(result["symbolic"], "blocked")

    def test_different_views_cannot_share_evidence(self):
        a, b = SyntheticFrame(), SyntheticFrame(offset_mm=91)
        with self.assertRaises(ValueError):
            a.measure(a.keys["S"], b.vision(b.keys["S"]))


class ReceiptBoundary(unittest.TestCase):
    def test_opt_in_and_cache_location(self):
        with self.assertRaises(DecisionError):
            TextSource("online", Path("unused"))
        with self.assertRaises(DecisionError):
            TextSource("cached")
        with self.assertRaises(DecisionError):
            TextSource("fixtures", Path("unused"))

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-unit-test-only"})
    def test_mocked_receipt_and_modified_cache(self):
        draft = fixture_cases()[0]["direct"]["draft"]
        request = request_for(commands()[0])
        response = dict(model=MODEL, choices=[dict(finish_reason="stop",
                        message={"content": json.dumps(draft)})], usage={"total_tokens": 80})
        with tempfile.TemporaryDirectory() as tmp:
            source = TextSource("online", tmp, acknowledge=True, send=lambda *_: (200, packed(response)))
            self.assertEqual(source.obtain(1, "direct", request)["draft"], draft)
            cache = TextSource("cached", tmp)
            self.assertEqual(cache.obtain(1, "direct", request)["draft"], draft)
            self.assertEqual((source.sent, cache.sent), (1, 0))
            with self.assertRaises(DecisionError):
                cache.obtain(1, "direct", request_for("changed"))
            raw = Path(tmp) / "01/direct/response.raw"
            raw.write_bytes(raw.read_bytes() + b" ")
            with self.assertRaises(DecisionError):
                source.obtain(1, "direct", request)
            self.assertEqual(source.sent, 1)

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-unit-test-only"})
    def test_incomplete_receipt_stops_without_billing_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = TextSource("online", tmp, acknowledge=True, send=lambda *_: (200, b'{"choices":[]}'))
            for _ in range(2):
                with self.assertRaises(DecisionError):
                    source.obtain(1, "direct", request_for(commands()[0]))
            self.assertEqual(source.sent, 1)

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-unit-test-only"})
    def test_interrupted_request_is_never_repeated(self):
        def fail(*_args):
            raise TimeoutError()
        with tempfile.TemporaryDirectory() as tmp:
            source = TextSource("online", tmp, acknowledge=True, send=fail)
            for _ in range(2):
                with self.assertRaises(DecisionError):
                    source.obtain(1, "direct", request_for(commands()[0]))
            self.assertEqual(source.sent, 1)


if __name__ == "__main__":
    unittest.main()

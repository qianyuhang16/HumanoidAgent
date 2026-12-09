import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from .runner import fixture_surfaces, run
from .inspection import SurfaceCamera, assess
from .model import INITIAL, advance
from .search import inventory, load_scene
from .upstream import UpstreamPolicy
from . import qwen
from . import paired_surface_619 as paired


def read(path):
    return json.loads(path.read_bytes())


FAKE_KEY = "sk-offline-test-not-a-key"
PAIR = re.compile(r"'location': '(anchor\d+)', 'source_id': \d+, 'label': '[^']*', "
                  r"'description': '([^']*)'")


def answer(hypotheses, fence="json", literal=None):
    literal = json.dumps(hypotheses) if literal is None else literal
    text = f"Justification: offline stub.\n```{fence}\n{literal}\n```"
    return 200, json.dumps({"choices": [{"message": {"role": "assistant", "content": text,
                                                     "reasoning_content": "hidden"}}],
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()


def one(location, hid="h1"):
    return [{"id": hid, "type": "object_existance", "description": f"white bowl on {location}",
             "content": {"bowl1": ["(Obj bowl1)", "(Is bowl1 bowl)", "(White bowl1)",
                                   f"(At bowl1 {location})"]},
             "condition": "", "verification condition": "(At ?o ?l)"}]


class StubModel:
    """Reads only the request: picks an untried anchor whose description mentions a dish."""
    def __init__(self, reply=None):
        self.requests, self.reply = [], reply

    def __call__(self, body, headers, timeout):
        self.requests.append((json.loads(body), headers))
        if self.reply:
            return self.reply(json.loads(body))
        prompt = json.loads(body)["messages"][-1]["content"]
        untried = re.findall(r"anchor\d+", prompt.split("'untried_locations': [", 1)[1].split("]")[0])
        dish = [loc for loc, text in PAIR.findall(prompt) if "dish" in text and loc in untried]
        return answer(one((dish or untried)[0], f"h{len(self.requests)}"))


class SearchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "run"
        self.scene, self.start, self.basis = load_scene()

    def rehearse(self, *, surfaces=None, target="white bowl", **kwargs):
        return asyncio.run(run(self.scene, self.start, self.basis, target, self.out,
                               fixture_surfaces(False) if surfaces is None else surfaces, **kwargs))

    def test_two_rooms_refute_then_confirm_and_bind(self):
        result = self.rehearse()
        self.assertEqual(result["status"], "completed")
        first, second = result["rounds"]
        self.assertEqual([(r["region_id"], r["anchor_id"], r["conclusion"]) for r in (first, second)],
                         [("east", 10, "failure"), ("west", 20, "success")])
        self.assertEqual(first["belief_after"]["target_exists"], "Unknown")
        self.assertIs(first["belief_after"]["supported_at_anchor"], False)
        self.assertIs(second["belief_after"]["target_exists"], True)
        self.assertEqual(first["observation_status"], "completed")
        self.assertFalse((self.out / first["hypothesis_id"] / "verified_delta.json").exists())
        path = self.out / second["hypothesis_id"]
        mem = read(path / "navigation/task_memory.json")
        self.assertEqual([a["segment_kind"] for a in mem["attempts"]], ["exit", "terminal"])
        self.assertEqual(mem["attempts"][-1]["command_id"], second["navigation_command_id"])
        delta = read(path / "verified_delta.json")
        self.assertNotIn(delta["node"]["id"], [n["id"] for n in self.scene["nodes"]])
        self.assertEqual(delta["edge"]["target"], 20)
        self.assertEqual(delta["edge"]["source"], result["binding"]["object_id"])
        journal = self.out / "host/journal"
        obs = read(journal / (second["observation_record_id"] + ".json"))
        check = read(journal / (second["verification_record_id"] + ".json"))
        native = check["payload"]["result"]["verification"]
        ref, = native["evidence"]
        self.assertEqual(native["related_call_id"], obs["call_id"])
        self.assertEqual(native["subject"], second["hypothesis_id"])
        blob = (self.out / "host/resources" / ref["uri"].split(":")[1]).read_bytes()
        self.assertEqual(ref["uri"], "blob:" + hashlib.sha256(blob).hexdigest())
        self.assertEqual(json.loads(blob)["viewpoint"]["navigation_command_id"], second["navigation_command_id"])
        final = read(self.out / "bound-target/task_memory.json")
        self.assertEqual(final["completed_visits"][0]["object_id"], delta["node"]["id"])

    def test_unknown_coverage_stays_unknown_and_obeys_limit(self):
        result = self.rehearse(surfaces={}, limit=1)
        self.assertEqual(result["stop"], "search_budget_exhausted")
        first, = result["rounds"]
        self.assertEqual(first["belief_after"]["supported_at_anchor"], "Unknown")
        self.assertIsNone(result["binding"])
        self.assertFalse((self.out / "bound-target").exists())

    def test_failed_navigation_skips_perception(self):
        result = self.rehearse(nav_faults={"node_001": "wrong_object"})
        self.assertIn("anchor_navigation", result["stop"])
        self.assertFalse(list((self.out / "host/journal").glob("*.json")))

    def test_known_target_bypasses_search(self):
        self.scene["nodes"][0]["object_tag"] = "white bowl"
        result = self.rehearse(surfaces={})
        self.assertEqual(result["rounds"], [])
        self.assertEqual(result["binding"]["object_id"], 10)
        self.assertEqual(result["status"], "completed")

    def test_known_ambiguity_stops_before_navigation(self):
        result = self.rehearse(target="table")
        self.assertEqual(result["stop"], "ambiguous_known_target")
        self.assertIsNone(result["binding"])

    def test_eligibility_requires_observation_and_navigation(self):
        with self.assertRaises(ValueError):
            advance(INITIAL, "verify_support", "success")
        view = {"anchor_id": 20, "anchor_center": [20., 0., 0.], "anchor_extent": [1., 1., 1.]}
        det = fixture_surfaces(False)[20]["detections"][0]
        for alteration, expected in [({"color": "pink"}, "failure"), ({"support_id": 10}, "failure"),
                                     ({"support_id": None}, "uncertain"), ({"bbox_center": []}, "uncertain"),
                                     ({"bbox_center": [99., 0., .54]}, "uncertain")]:
            self.assertEqual(assess({"coverage": "complete", "detections": [dict(det, **alteration)]},
                                    view)[0], expected)
        self.assertEqual(assess({"coverage": "complete", "detections": [det, det]}, view)[0], "uncertain")

    def test_crossed_capture_does_not_bind(self):
        original = SurfaceCamera.execute

        async def stale(camera, request, context):
            return await original(camera, dict(request, navigation_command_id="old-call"), context)

        with patch.object(SurfaceCamera, "execute", stale):
            result = self.rehearse()
        self.assertEqual([r["conclusion"] for r in result["rounds"]], ["uncertain", "uncertain"])
        self.assertIsNone(result["binding"])

    @unittest.skipUnless(os.getenv("HUME_ROOT"), "set HUME_ROOT to run the author checkout")
    def test_author_model_and_feedback_drive_v4(self):
        policy = UpstreamPolicy(os.environ["HUME_ROOT"], fast_downward=os.getenv("V5_FAST_DOWNWARD"))
        result = self.rehearse(policy=policy)
        self.assertEqual(result["status"], "completed")
        first, second = result["rounds"]
        path = self.out / second["hypothesis_id"]
        selection = read(path / "hypothesis.json")["selection"]
        self.assertEqual(selection["generator_method"], "update_hypotheses")
        self.assertEqual(selection["last_feedback"]["observation_record_id"], first["observation_record_id"])
        self.assertEqual(selection["actions"][-1][-1], "anchor20")
        self.assertIn("(At bowl1 anchor20)", (path / "problem.pddl").read_text())
        self.assertIn("verify_" + second["hypothesis_id"], (path / "domain.pddl").read_text())
        self.assertNotIn("bowl1", (path / "navigation/visit_001_binding.json").read_text())

    @unittest.skipUnless(os.getenv("SCENE_619_DIR"), "set SCENE_619_DIR to run the external graph")
    def test_external_619_preserves_both_files(self):
        graph = Path(os.environ["SCENE_619_DIR"])
        with self.assertRaises(ValueError):
            load_scene(graph)
        self.scene, self.start, self.basis = load_scene(graph, True)
        world = fixture_surfaces(True, graph_hash=self.scene["hashes"]["scene_graph.json"])
        table = next(n for n in self.scene["nodes"] if n["id"] == 179)
        bowl = world[179]["detections"][0]
        top = table["bbox_center"][2] + table["bbox_extent"][2] / 2
        self.assertAlmostEqual(bowl["bbox_center"][2] - bowl["bbox_extent"][2] / 2, top, places=4)
        self.assertEqual(bowl["bbox_center"][:2], [round(v, 6) for v in table["bbox_center"][:2]])
        self.assertEqual(fixture_surfaces(True), {})
        result = self.rehearse(surfaces=world)
        self.assertEqual((result["source_node_count"], result["known_target_ids"]), (373, []))
        self.assertEqual((result["rounds"][0]["anchor_id"], result["status"]), (179, "completed"))
        for name, digest in result["source_hashes"].items():
            self.assertEqual(hashlib.sha256((graph / name).read_bytes()).hexdigest(), digest)


@unittest.skipUnless(os.getenv("HUME_ROOT"), "set HUME_ROOT to run the author checkout")
class QwenStubTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "run"
        self.scene, self.start, self.basis = load_scene()
        patcher = patch.dict(os.environ, {qwen.KEY_ENV: FAKE_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def rehearse(self, model, dish_on=None, surfaces=None, policy_class=qwen.QwenPolicy):
        for node in self.scene["nodes"]:
            node["caption"] = "A table near the dish rack." if node["id"] == dish_on else "A table."
        _, anchors, _ = inventory(self.scene)
        captions = {n["id"]: n["caption"] for n in self.scene["nodes"]}
        policy = policy_class(os.environ["HUME_ROOT"], "qwen-test-model", self.out / "model_calls",
                              {a.id: captions[a.id] for a in anchors}, send=model)
        return asyncio.run(run(self.scene, self.start, self.basis, "white bowl", self.out,
                               fixture_surfaces(False) if surfaces is None else surfaces,
                               policy=policy))

    def audit_text(self):
        return "".join(p.read_text(encoding="utf-8") for p in (self.out / "model_calls").iterdir())

    def test_display_order_default_and_reversed_after_first_feedback(self):
        model = StubModel()
        self.rehearse(model)
        texts = [body["messages"][-1]["content"] for body, _ in model.requests]
        self.assertTrue(all(f"'ordering': '{paired.ASCENDING}'" in t for t in texts))
        self.out = self.out.with_name("reversed")
        model = StubModel()
        self.rehearse(model, policy_class=paired.ReversedAfterSeed)
        first, second = [body["messages"][-1]["content"] for body, _ in model.requests]
        self.assertIn(f"'ordering': '{paired.ASCENDING}'", first)
        self.assertLess(first.index("'location': 'anchor10'"), first.index("'location': 'anchor20'"))
        self.assertIn(f"'ordering': '{paired.DESCENDING}'", second)
        self.assertLess(second.rindex("'location': 'anchor20'"), second.rindex("'location': 'anchor10'"))
        sent = read(self.out / "hypothesis-02/hypothesis.json")["selection"]["observation_sent"]
        self.assertEqual([a["source_id"] for a in sent["known_inspectable_anchors"]], [20, 10])
        self.assertIn(repr(sent["known_inspectable_anchors"]), second)
        # PDDL keeps the ascending object list.
        self.assertIn("bowl anchor10 anchor20)", (self.out / "hypothesis-02/problem.pddl").read_text())

    def test_input_change_changes_first_table(self):
        model = StubModel()
        result = self.rehearse(model, dish_on=20)
        self.assertEqual([(r["anchor_id"], r["conclusion"]) for r in result["rounds"]], [(20, "success")])
        self.assertEqual(result["status"], "completed")
        selection = read(self.out / "hypothesis-01/hypothesis.json")["selection"]
        self.assertEqual((selection["generator_method"], selection["actions"][-1]),
                         ("generate", ["verify_h1", "robot", "bowl1", "anchor20"]))
        self.assertIn("(At bowl1 anchor20)", (self.out / "hypothesis-01/problem.pddl").read_text())

        self.out = self.out.with_name("run-b")
        model = StubModel()
        result = self.rehearse(model, dish_on=10)
        self.assertEqual([(r["anchor_id"], r["conclusion"]) for r in result["rounds"]],
                         [(10, "failure"), (20, "success")])
        second = read(self.out / "hypothesis-02/hypothesis.json")["selection"]
        self.assertEqual(second["generator_method"], "update_hypotheses")
        last_prompt = model.requests[1][0]["messages"][-1]["content"]
        self.assertIn("Hypothesis h1 is verified to be false", last_prompt)
        self.assertIn(result["rounds"][0]["observation_record_id"], last_prompt)
        self.assertEqual(len(model.requests), 2)

    def test_audit_has_no_key_no_reasoning_and_no_world(self):
        model = StubModel()
        self.rehearse(model, dish_on=20)
        body, headers = model.requests[0]
        self.assertEqual(headers["Authorization"], "Bearer " + FAKE_KEY)
        self.assertEqual((body["model"], body["enable_thinking"]), ("qwen-test-model", False))
        self.assertNotIn("top_p", body)
        text = self.audit_text()
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("hidden", text)
        self.assertIn('"usage"', text)
        prompt = json.dumps(body)
        for leak in ("camera-track", "support_id", "detections", "geometry_source"):
            self.assertNotIn(leak, prompt)
        self.assertLess(prompt.index("anchor10"), prompt.index("anchor20"))

    def test_http_error_is_an_error_not_a_miss(self):
        model = StubModel(lambda body: (500, b'{"error": "server"}'))
        result = self.rehearse(model)
        self.assertEqual((result["status"], result["stop"]["stage"]), ("error", "hypothesis_proposal"))
        self.assertEqual((result["rounds"], len(model.requests)), ([], 1))
        self.assertFalse((self.out / "hypothesis-01").exists())

    def test_unusable_proposals_are_errors(self):
        for reply in (lambda b: answer(one("anchor10") + one("anchor20", "h2")),
                      lambda b: answer(one("anchor99")),
                      lambda b: (200, b"not json")):
            self.out = self.out.with_name(self.out.name + "x")
            result = self.rehearse(StubModel(reply))
            self.assertEqual((result["status"], result["rounds"]), ("error", []))

    def test_empty_list_is_a_declined_search(self):
        result = self.rehearse(StubModel(lambda body: answer([])))
        self.assertEqual((result["status"], result["stop"]), ("stopped", "model_proposed_no_location"))

    def test_missing_key_sends_nothing(self):
        model = StubModel()
        with patch.dict(os.environ, {qwen.KEY_ENV: ""}):
            result = self.rehearse(model)
        self.assertEqual((result["status"], model.requests), ("error", []))

    def test_python_fence_reaches_author_parser_and_raw_text_is_kept(self):
        literal = repr(one("anchor20"))  # Python literal, single quotes
        result = self.rehearse(StubModel(lambda b: answer(None, "python", literal)))
        self.assertEqual((result["status"], result["rounds"][0]["anchor_id"]), ("completed", 20))
        response = read(self.out / "model_calls/call-01.response.json")
        self.assertIn("```python", response["body"]["choices"][0]["message"]["content"])
        self.assertEqual(response["fence_language_normalized_for_author_parser"], "python->json")
        selection = read(self.out / "hypothesis-01/hypothesis.json")["selection"]
        self.assertEqual(selection["model_hypothesis"]["content"], one("anchor20")[0]["content"])

    def test_unparseable_completion_is_a_proposal_error_with_summary(self):
        broken = "[{'id': 'h1', 'type': 'object_existance',"
        for fence in ("python", "json", ""):
            self.out = self.out.with_name(self.out.name + "x")
            result = self.rehearse(StubModel(lambda b: answer(None, fence, broken)))
            self.assertEqual((result["status"], result["stop"]["error_type"]),
                             ("error", "ProposalRejected"))
            self.assertIn("SyntaxError", result["stop"]["detail"])
            self.assertEqual(read(self.out / "summary.json")["status"], "error")
            self.assertEqual(result["rounds"], [])

    def test_pddl_names_compare_case_insensitively_without_rewriting(self):
        hypothesis = one("ANCHOR20", "H1")
        hypothesis[0]["content"]["bowl1"] = ["(OBJ bowl1) (Is bowl1 Bowl) (White BOWL1)",
                                             "(At bowl1 ANCHOR20)"]
        result = self.rehearse(StubModel(lambda b: answer(hypothesis)))
        self.assertEqual((result["status"], result["rounds"][0]["anchor_id"]), ("completed", 20))
        selection = read(self.out / "hypothesis-01/hypothesis.json")["selection"]
        self.assertEqual(selection["model_hypothesis"]["id"], "H1")
        self.assertEqual(selection["actions"][-1], ["verify_h1", "robot", "bowl1", "anchor20"])
        self.assertIn("verify_H1", (self.out / "hypothesis-01/domain.pddl").read_text())

    def test_no_fallback_choice_when_model_names_a_tried_anchor(self):
        model = StubModel(lambda b: answer(one("anchor10", f"h{len(model.requests)}")))
        result = self.rehearse(model, surfaces={10: {"coverage": "complete", "detections": []}})
        self.assertEqual([r["anchor_id"] for r in result["rounds"]], [10])
        self.assertEqual((result["status"], len(model.requests)), ("error", 2))
        self.assertIn("not an untried", result["stop"]["detail"])


class SeedFixtureTests(unittest.TestCase):
    def test_fixture_is_minimal_and_holds_one_anchor179_hypothesis(self):
        seed = read(paired.SEED_FILE)
        self.assertEqual(set(seed), {"fixture", "source", "scene_hashes", "request_body_sha256_as_sent",
                                     "request_body_sha256_canonical", "canonical_rule",
                                     "assistant_content", "replay_note"})
        text = paired.SEED_FILE.read_text(encoding="utf-8").lower()
        for private in ("authorization", "bearer", "header", "api_key", "chatcmpl", "/users/", "/home/"):
            self.assertNotIn(private, text)
        literal = seed["assistant_content"].split("```json", 1)[1].split("```", 1)[0]
        hypothesis = qwen.single_hypothesis(json.loads(literal), ["anchor130", "anchor179", "anchor351"])
        self.assertIn("(At bowl1 anchor179)", hypothesis["content"]["bowl1"])

    def test_seed_is_replayed_once_and_only_for_the_recorded_request(self):
        seed = read(paired.SEED_FILE)
        sender = paired.SeedThenModel(lambda *a: (200, b"online"), "stub", seed)
        with self.assertRaises(ValueError):
            sender(json.dumps({"model": "other"}).encode(), {}, 1)
        self.assertFalse(sender.log[0]["request_identical_to_recorded"])
        sender = paired.SeedThenModel(lambda *a: (200, b"online"), "stub",
                                      dict(seed, request_body_sha256_canonical=paired.canonical_sha256(
                                          {"model": "x"})))
        status, raw = sender(json.dumps({"model": "x"}).encode(), {}, 1)
        self.assertEqual(json.loads(raw)["choices"][0]["message"]["content"], seed["assistant_content"])
        self.assertEqual(sender(b"{}", {}, 1), (200, b"online"))
        self.assertEqual([c["source"] for c in sender.log],
                         ["seed_replay_of_recorded_qwen_response", "stub"])


@unittest.skipUnless(os.getenv("HUME_ROOT") and os.getenv("SCENE_619_DIR"),
                     "set HUME_ROOT and SCENE_619_DIR to run the paired 619 experiment")
class PairedSurfaceTests(unittest.TestCase):
    def run_pair(self, reverse):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name) / "pair"
        with patch.dict(os.environ, {qwen.KEY_ENV: FAKE_KEY}):
            result = paired.run_pair(Path(os.environ["SCENE_619_DIR"]), os.environ["HUME_ROOT"],
                                     os.getenv("V5_FAST_DOWNWARD"), out, paired.stub_model,
                                     "self_test_stub_model", reverse_display=reverse,
                                     expect=paired.stub_expectation(reverse))
        return out, result

    def test_seed_then_stub_in_both_display_orders(self):
        for reverse, orders in ((False, {"A_bowl_130": [179, 130], "B_bowl_351": [179, 130, 351]}),
                                (True, {"A_bowl_130": [179, 351, 130], "B_bowl_351": [179, 351]})):
            out, result = self.run_pair(reverse)
            self.assertEqual(result["checks_failed"], [])
            for arm, order in orders.items():
                report = result["arms"][arm]
                self.assertEqual([r["anchor_id"] for r in report["rounds"]], order)
                self.assertEqual(report["rounds"][0]["proposal_source"],
                                 "seed_replay_of_recorded_qwen_response")
                self.assertTrue(report["call_sources"][0]["request_identical_to_recorded"])
                self.assertIn("anchor130 anchor179 anchor351)",
                              (out / arm / "hypothesis-02/problem.pddl").read_text())
            self.assertNotIn(FAKE_KEY, "".join(p.read_text(encoding="utf-8")
                                               for p in out.rglob("*.json")))

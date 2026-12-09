import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .runner import fixture_surfaces, run
from .inspection import SurfaceCamera, assess
from .model import INITIAL, advance
from .search import load_scene
from .upstream import UpstreamPolicy


def read(path):
    return json.loads(path.read_bytes())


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

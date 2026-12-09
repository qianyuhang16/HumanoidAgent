"""A fresh, offline search session. V4 owns node planning and arrival verification."""
import copy
import json
from pathlib import Path
import sys
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "src"), str(HERE.parent / "chen_room_recursive" / "planner")]

from primitive_vla.contracts import Domain
from primitive_vla.events import EventBus
from primitive_vla.memory import Memory
from primitive_vla.tools.contracts import ToolSpec
from primitive_vla.tools.execution import ResourceManager
from primitive_vla.tools.hooks import Hooks
from primitive_vla.tools.registry import ToolRegistry
from primitive_vla.tools.router import ToolRouter
from sgtp import room_recursive as v4

from .inspection import OBSERVE, VERIFY, SurfaceCamera, SupportVerifier
from .model import INITIAL, advance, positive_plan
from .search import TableSearch, inventory


def save(path, document):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, allow_nan=False, indent=2)


def fixture_surfaces(external, *, graph_hash=None):
    # Defined independently of the search order. Other viewpoints are unobserved.
    if external and graph_hash != "4f79f1b86ad3335f7a100b65987ad0d4017bea0b78f46deec97d4c31652e1174":
        return {}
    anchor = 179 if external else 20
    # Authored bowl bottom at the known anchor box top. This is fixture geometry.
    center = [-4.128718, -2.134951, .605518] if external else [20., 0., .54]
    bowl = {"track": "camera-track-A", "category": "bowl", "color": "white",
            "support_id": anchor, "bbox_center": center, "bbox_extent": [.15, .15, .08],
            "geometry_source": "synthetic_fixture_placed_on_anchor_bbox_top"}
    world = {anchor: {"coverage": "complete", "detections": [bowl]}}
    if not external:
        world[10] = {"coverage": "complete", "detections": []}
    return world


def navigate(scene, room, dest, label, target_id, directory, record_id, faults=None):
    # Label resolution can be ambiguous for two tables. The explicit selector is
    # the already known anchor (or verified instance), validated by V4 itself.
    selected = dict(visit_event_id="visit_001", status="bound", object_id=target_id,
                    region_id=dest, candidate_object_ids=[], candidate_evidence=[],
                    clarification_question=None, evidence="selected active source instance")
    backend = v4.planner.LocalBackend({"visit_001": selected})
    executor = v4.adapters.SimulatedExecutor(room, faults)
    report = v4.loop.run_task({"record_id": record_id, "visits": [label]}, scene, backend,
                              v4.read_json(v4.DEFAULT_LIBRARY), room, directory, executor,
                              v4.adapters.SimulatedObserver(executor))
    memory = v4.read_json(directory / "task_memory.json")
    if report["stop"]:
        return memory["current_room"], None, report["stop"]
    attempt = memory["attempts"][-1]
    if (memory["completed_visits"] != [{"visit_event_id": "visit_001", "region_id": dest,
                                        "object_id": target_id}]
            or attempt["segment_kind"] != "terminal" or attempt["result"]["conclusion"] != "success"):
        raise ValueError("V4 did not verify the selected terminal instance")
    return memory["current_room"], attempt["command_id"], None


async def run(scene, start, basis, target, out, surfaces, *, limit=3, policy=None,
              nav_faults=None):
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("attempt limit must be 1..10")
    scene = copy.deepcopy(scene)
    out.mkdir(parents=True, exist_ok=False)
    memory = Memory(out / "host")
    registry = ToolRegistry()
    schema = {"type": "object"}
    for name, domain, provider in ((OBSERVE, Domain.STATE, SurfaceCamera(memory, surfaces)),
                                   (VERIFY, Domain.VERIFICATION, SupportVerifier(memory))):
        registry.register(ToolSpec(name, domain, name, schema, schema, "synthetic.search"), provider)
    router = ToolRouter(registry, ResourceManager(), Hooks(memory, EventBus()))
    session_id, task_id = str(uuid4()), str(uuid4())
    regions, anchors, bowls = inventory(scene)
    known = [n for n in scene["nodes"] if n.get("active", True) is True
             and v4.planner.phrase_key(n["object_tag"]) == v4.planner.phrase_key(target)]
    policy = policy or TableSearch()
    history = []
    room = start
    report = dict(status="stopped", task_id=task_id, session_id=session_id, target=target,
                  synthetic=True, scope_basis=basis, source_hashes=scene["hashes"],
                  source_node_count=len(scene["nodes"]), source_edge_count=len(scene["edges"]),
                  bowl_text_mentions=bowls, known_target_ids=[n["id"] for n in known],
                  rounds=[], binding=None, physical_result_verified=False)

    async def invoke(name, arguments, event):
        call = await router.invoke(name, arguments, session_id=session_id, task_id=task_id,
                                   robot_id="fixture", robot_type="fixture")
        if call.status != "completed":
            raise ValueError(f"{name} ended {call.status}: {call.error}")
        record, = memory.search(filters={"session_id": session_id, "task_id": task_id,
                                         "source": name, "call_id": call.id, "event_type": event})
        return memory.evidence(record.id)

    try:
        if len(known) > 1:
            report["stop"] = "ambiguous_known_target"
            return report
        if known:
            obj = known[0]
            binding = dict(object_id=obj["id"], region_id=regions[obj["id"]], basis="source_label")
        else:
            binding = None
        while binding is None and len(history) < limit:
            hops = {}
            for region in {a.region for a in anchors}:
                leg = v4.planner.room_plan.plan_leg(scene["overlay"], room, region)
                if not leg["stop"]:
                    hops.update({a.id: leg["hop_count"] for a in anchors if a.region == region})
            try:
                proposal = policy.propose(target, room, anchors, tuple(history), hops)
            except (RuntimeError, ValueError, SyntaxError, TypeError) as exc:
                # A failed or unusable model answer is an error, never "not found".
                report.update(status="error", stop={"stage": "hypothesis_proposal",
                                                    "error_type": type(exc).__name__,
                                                    "detail": str(exc)})
                return report
            if proposal is None:
                report["stop"] = "no_untried_supported_anchor"
                return report
            if proposal.get("declined"):
                report.update(stop="model_proposed_no_location", declined=proposal)
                return report
            anchor = next((a for a in anchors if a.id == proposal["anchor_id"]), None)
            if (anchor is None or anchor.id not in hops or anchor.id in {i for i, _ in history}
                    or target != "white bowl"):
                raise ValueError("invalid or repeated search proposal")
            hid = f"hypothesis-{len(history) + 1:02d}"
            directory = out / hid
            directory.mkdir()
            anchor_node = next(n for n in scene["nodes"] if n["id"] == anchor.id)
            view = dict(hypothesis_id=hid, target=target, predicate="on", anchor_id=anchor.id,
                        region_id=anchor.region, scene_sha256=v4.planner.sha256_json(scene),
                        anchor_center=anchor_node.get("bbox_center"), anchor_extent=anchor_node.get("bbox_extent"))
            save(directory / "hypothesis.json", {**view, "selection": proposal, "model": positive_plan()})
            for kind in ("domain", "problem"):
                if kind + "_pddl" in proposal:
                    (directory / (kind + ".pddl")).write_text(proposal[kind + "_pddl"], encoding="utf-8")
            entry = dict(view, navigation=str(directory.name + "/navigation"))
            report["rounds"].append(entry)
            room, command, stop = navigate(scene, room, anchor.region, anchor.label, anchor.id,
                                           directory / "navigation", f"{task_id}:{hid}", nav_faults)
            if stop:
                report["stop"] = {"anchor_navigation": stop}
                return report
            view = dict(view, navigation_command_id=command)
            belief = advance(INITIAL, "navigate_anchor")
            obs = await invoke(OBSERVE, view, "tool_finished")
            belief = advance(belief, "observe_surface")
            check = await invoke(VERIFY, {"viewpoint": view, "observation_call_id": obs.call_id,
                                          "observation_record_id": obs.id}, "verification")
            result = check.payload["result"]
            verdict = result["verification"]
            if verdict["subject"] != hid or verdict["related_call_id"] != obs.call_id:
                raise ValueError("uncorrelated verification")
            entry.update(navigation_command_id=command, observation_status=obs.status,
                         observation_record_id=obs.id, verification_record_id=check.id,
                         conclusion=verdict["conclusion"], reason=verdict["reason"],
                         belief_before=INITIAL, belief_after=advance(belief, "verify_support",
                                                                    verdict["conclusion"]))
            save(directory / "feedback.json", entry)
            if hasattr(policy, "feedback"):
                policy.feedback(entry)
            history.append((anchor.id, verdict["conclusion"]))
            if verdict["conclusion"] != "success":
                continue
            ref, = obs.resource_refs
            if not any(r["id"] == ref.id and r["uri"] == ref.uri for r in verdict["evidence"]):
                raise ValueError("positive verification lacks its observation evidence")
            detected = result["payload"]["detection"]
            oid = max(n["id"] for n in scene["nodes"]) + 1
            provenance = dict(verification_record_id=check.id, observation_record_id=obs.id,
                              observation_resource_id=ref.id, synthetic=True)
            node = dict(id=oid, object_tag=target, caption="Confirmed in synthetic tabletop inspection.",
                        active=True, track=detected["track"], bbox_center=detected["bbox_center"],
                        bbox_extent=detected["bbox_extent"], **provenance)
            edge = dict(source=oid, target=anchor.id, relation="a on b", **provenance)
            assignment = dict(object_id=oid, region_id=room, status="assigned")
            save(directory / "verified_delta.json", dict(node=node, edge=edge, assignment=assignment))
            scene["nodes"].append(node)
            scene["edges"].append(edge)
            scene["overlay"]["object_region_index"].append(assignment)
            binding = dict(object_id=oid, region_id=room, basis="verified_discovery", **provenance)
        if binding is None:
            report["stop"] = "search_budget_exhausted"
            return report
        report["binding"] = binding
        _, command, stop = navigate(scene, room, binding["region_id"], target, binding["object_id"],
                                    out / "bound-target", f"{task_id}:bound-target", nav_faults)
        report.update(status="completed" if stop is None else "stopped", stop=stop,
                      final_navigation_command_id=command)
        return report
    except (ValueError, KeyError, TypeError, OSError) as exc:
        report.update(status="error", stop={"error_type": type(exc).__name__, "detail": str(exc)})
        return report
    finally:
        await router.close()
        memory.close()
        save(out / "summary.json", report)

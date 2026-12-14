"""Offline boundary for the frozen V4 symbolic node loop.

Frame-local IDs are never promoted to historical graph IDs. Only a local
simulation is created. A real observer, calibration and authorization are absent.
"""
from .bridge import v4
from .relations import resolve


def symbolic_check(rows, task, arm, directory, *, fault=None):
    pair, gaps = resolve(rows, task, arm)
    outcome = dict(local_pair=None, symbolic="not_run", gaps=gaps, synthetic=True,
                   physical_contact_verified=False, global_object_id=None,
                   independent_arrival=False, execution_authorized=False)
    if pair is None:
        return outcome
    if fault not in (None, "wrong_object", "no_observation", "fail", "unknown"):
        raise ValueError("Unsupported simulation fault")
    child, table = pair
    outcome["local_pair"] = [child["obs"], table["obs"]]
    room = "frame_" + child["frame"]
    nodes = [dict(id=r["id"], object_tag=r["label"], caption=r["name"],
                  bbox_center=r["median_xyz_m"], bbox_extent=r["visible_span_m"])
             for r in rows if r["status"] == "candidate" and r["frame"] == child["frame"]]
    if len({n["id"] for n in nodes}) != len(nodes):
        raise ValueError("Repeated local ID")
    scene = dict(nodes=nodes, edges=[], hashes={}, overlay=dict(
        regions=[dict(region_id=room)], connections=[],
        object_region_index=[dict(object_id=n["id"], region_id=room, status="assigned") for n in nodes]))
    target = child["id"]
    # No recorded binding or preferred ID. Let V4 perform its own exact-label
    # resolution over all local nodes. Only check its answer against our candidate.
    backend = v4.planner.LocalBackend()
    executor = v4.adapters.SimulatedExecutor(room, {"node_001": fault} if fault else None)
    report = v4.loop.run_task(dict(record_id="v6_offline_" + child["frame"], visits=[child["label"]]),
                              scene, backend, v4.read_json(v4.DEFAULT_LIBRARY), room, directory, executor,
                              v4.adapters.SimulatedObserver(executor))
    memory = v4.read_json(directory / "task_memory.json")
    last = memory["attempts"][-1] if memory["attempts"] else {}
    expected = [{"visit_event_id": "visit_001", "region_id": room, "object_id": target}]
    passed = (not report["stop"] and memory["completed_visits"] == expected and
              last.get("segment_kind") == "terminal" and last["result"]["conclusion"] == "success" and
              last["result"].get("synthetic") is True and
              last["result"].get("physical_verification_claimed") is False)
    outcome.update(symbolic="passed" if passed else "blocked", stop=report["stop"],
                   binding_mode="v4_local_exact_label_no_id_injection",
                   confirmed_simulated_visits=memory["completed_visits"],
                   command=last.get("command_id"), id_scope=room, task_memory=directory.name + "/task_memory.json")
    if not passed:
        outcome["gaps"].append("V4 未通过模拟到站核验")
    return outcome

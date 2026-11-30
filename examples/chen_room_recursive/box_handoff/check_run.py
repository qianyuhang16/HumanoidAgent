"""Cross-check the offline summary against the original host journal and resource bytes."""
import hashlib
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_bytes())


def check(root):
    s = read(root / "summary.json")
    records = {p.stem: read(p) for p in (root / "host/journal").glob("*.json")}
    same_task = [r for r in records.values() if
                 (r["session_id"], r["task_id"]) == (s["session_id"], s["task_id"])]
    starts = [r for r in same_task if r["event_type"] == "tool_started" and
              r["source"] == "execution.fixture.whole_box"]
    assert len(starts) == s["box_provider_calls"]
    nav_calls = [r for r in same_task if r["event_type"] == "tool_finished" and
                 r["source"] == "execution.g1.navigate_to_station"]
    assert len(nav_calls) == s["navigation_provider_calls"]
    goal_ids = set()
    for end in nav_calls:
        packet = end["payload"]["result"]["payload"]
        receipt = records[packet["goal_acceptance_record_id"]]
        start, = [r for r in same_task if r["event_type"] == "tool_started"
                  and r["call_id"] == end["call_id"] and r["source"] == end["source"]]
        assert receipt["source"] == "fixture.navigation.action_server"
        assert receipt["event_type"] == "navigation_goal_accepted"
        for key in ("call_id", "task_id", "session_id"):
            assert receipt[key] == end[key]
        for key in ("request_id", "source_action_id"):
            assert receipt["payload"][key] == packet[key] == start["payload"]["arguments"][key]
        goal_id = receipt["payload"]["ros_goal_uuid"]
        assert goal_id == packet["ros_goal_uuid"] and goal_id not in goal_ids
        goal_ids.add(goal_id)
    for record in same_task:
        if record["event_type"] == "handoff_snapshot":
            capture = record["payload"]["capture"]
            receipt = records[capture["correlation"]["source_ref"]]
            assert receipt["id"] == capture["response"]["goal_acceptance_record_id"]
            assert receipt["call_id"] == capture["correlation"]["navigation_call_id"]
            assert receipt["payload"]["ros_goal_uuid"] == record["payload"]["handoff_snapshot"]["scope"]["navigation_goal_id"]
            assert all(capture["correlation"][k] == v for k, v in receipt["payload"].items())
    session = read(root / "host/sessions" / (s["session_id"] + ".json"))
    assert session["status"] == s["status"] and session["task_id"] == s["task_id"]
    if s["scenario"] == "navigation-failure":
        assert not starts and not any(r["event_type"] == "handoff_snapshot" for r in same_task)
        assert s["status"] == "failed" and s["error"]["stage"] == "v4_navigation"
        assert records[s["error"]["record_id"]]["event_type"] == "rehearsal_error"
        native, = nav_calls
        memory = read(root / "v4/task_memory.json")
        attempt, = memory["attempts"]
        assert not memory["completed_nodes"] and not attempt["confirmed_state_advanced"]
        assert attempt["result"]["conclusion"] == s["navigation_stop"]["stop_reason"] == "failure"
        feedback, = attempt["feedback"]["feedback"]
        assert feedback["native_call_id"] == native["call_id"]
        assert feedback["native_feedback"] == native["payload"]["result"]["payload"]
        return
    if s["scenario"] == "missing-acceptance":
        assert not starts and s["status"] == "waiting_user" and s["stop_stage"] == "handoff"
        assert len(nav_calls) == len(read(root / "v4/task_memory.json")["completed_nodes"])
        blocked = read(root / "blocked.json")
        review, = [r["payload"] for r in same_task if r["event_type"] == "box_handoff_review"]
        assert blocked["review"] == review and not review["current_release_eligible"]
        assert "handoff_accepted" in review["reason"] and review["scope"]["navigation_call_id"] == s["nav_call_id"]
        assert not s["ledger_complete"] and not s["ledger"]["effects"]
        return
    if not starts:
        assert s["status"] == "waiting_user" and s["question"] == session["question"]
        assert not nav_calls and s["binding_status"] in {"ambiguous", "needs_environment_context"}
        return
    start, = starts
    cid = s["box_call_id"]
    assert cid == start["call_id"]
    cfg = records[start["payload"]["attempt_config_record_id"]]
    assert cfg["id"] == s["configuration_record_id"]
    config = cfg["payload"]["attempt_config"]
    assert config["object_id"] == s["bound_roles"]["item_id"]
    assert config["floor_zone"] == s["bound_roles"]["receptacle_id"]
    blocked = read(root / "blocked.json")
    assert blocked["provider_calls"] == 0 and "handoff_accepted" in blocked["reason"]
    reviews = [r["payload"] for r in same_task if r["event_type"] == "box_handoff_review"]
    assert blocked["review"] in reviews
    assert any(r["current_release_eligible"] and r["scope"] == blocked["review"]["scope"] for r in reviews)
    nav = read(root / "v4/engineering_plan.json")["execution_report"]["verified_nodes"]
    assert nav[-1]["command_id"] == s["source_action_id"]
    assert len(nav) == s["navigation_provider_calls"]
    station = (s["station_region"], s["selected_station"])
    for phase in ("host_station", "v4_station"):
        assert [(q["region"], q["selected"]) for q in s["queries"]
                if q["phase"] == phase and q["status"] == "ready"] == [station]
    for role, source_id in s["bound_roles"].items():
        phase = "clarified_item" if role == "item_id" and "clarification" in s else role
        query, = [q for q in s["queries"] if q["phase"] == phase and q["status"] == "ready"]
        assert (query["region"], query["selected"]) == (station[0], source_id)
        if role == "item_id":
            assert query["query"]["attributes"]["support_id"] == station[1]
    terminal = read(root / "v4" / nav[-1]["engineering_file"])["command"]
    assert terminal["segment"]["kind"] == "terminal" and terminal["segment"]["region_id"] == station[0]
    assert terminal["segment"]["locked_target_id"] == s["station_v4_id"]
    snapshot, = [r["payload"] for r in same_task if r["event_type"] == "handoff_snapshot"]
    assert snapshot["handoff_snapshot"]["scope"] == blocked["review"]["scope"]
    capture = snapshot["capture"]
    for key, field in (("navigation_call_id", "nav_call_id"), ("ros_goal_uuid", "ros_goal_uuid"),
                       ("request_id", "request_id"), ("source_action_id", "source_action_id")):
        assert capture["correlation"][key] == s[field]
    native, = [r for r in nav_calls if r["call_id"] == s["nav_call_id"]]
    assert native["payload"]["result"]["payload"] == capture["response"]
    assert capture["request"]["source_action_id"] == terminal["command_id"]
    verify, = [r for r in same_task if r["event_type"] == "verification"
               and r["call_id"] == s["verification_call_id"]]
    payload = verify["payload"]["result"]["payload"]
    assert payload == s["verification"] and payload["attempt_config_record_id"] == cfg["id"]
    ledger = max((r for r in same_task if r["event_type"] == "task_working_memory"),
                 key=lambda r: r["timestamp"])["payload"]
    assert ledger == s["ledger"]
    goal, = ledger["goals"]
    assert (goal["item_id"], goal["receptacle_id"]) == (config["object_id"], config["floor_zone"])
    assert goal["execution_call_id"] == cid and goal["verification_record_id"] == verify["id"]
    checks = {c["check"]: c["value"] for c in payload["checks"]}
    assert set(checks) == {"off_table", "stable_on_floor", "inside_floor_zone", "both_hands_released_and_withdrawn"}
    for row in payload["checks"]:
        for rid in row["observation_refs"]:
            assert records[rid]["payload"]["related_call_id"] == cid
    if s["scenario"] == "box-check-failure":
        assert s["pair"]["status"] == "paired" and checks["inside_floor_zone"] is False
        assert payload["conclusion"] == "failure" and s["status"] == "failed"
        assert not ledger["effects"] and not s["ledger_complete"]
    elif s["scenario"] == "missing-image":
        assert s["pair"]["status"] == "unknown" and not s["ledger_complete"]
        assert not ledger["effects"]
        assert checks["inside_floor_zone"] is None and sum(v is True for v in checks.values()) == 3
        assert s["status"] == "waiting_user"
    else:
        assert s["pair"]["status"] == "paired" and s["ledger_complete"] and s["status"] == "completed"
        assert all(v is True for v in checks.values())
        effect, = ledger["effects"]
        assert goal["status"] == "verified_done" and effect["predicate"] == "placed"
        assert effect["value"] is True and effect["validity"] == "valid"
        assert (effect["subject_id"], effect["receptacle_id"]) == (goal["item_id"], goal["receptacle_id"])
        assert effect["verification_record_id"] == verify["id"] and effect["related_call_id"] == cid
        assert set(effect["observation_record_ids"]) == {
            rid for row in payload["checks"] for rid in row["observation_refs"]}
        for side, role in (("before","before"), ("terminal","post_attempt_observe")):
            frame = s["pair"][side]
            source = records[frame["record_id"]]
            ref, = [r for r in source["resource_refs"] if r["id"] == frame["resource_id"]]
            assert ref["metadata"]["role"] == role and source["call_id"] == frame["call_id"]
            assert (frame["call_id"] == cid) == (side == "before")
            digest = ref["uri"].removeprefix("blob:")
            assert hashlib.sha256((root / "host/resources" / digest).read_bytes()).hexdigest() == digest
    if "clarification" in s:
        reply = records[s["clarification"]["user_record_id"]]
        assert reply["session_id"] == s["session_id"] and reply["event_type"] == "user_input"
        assert reply["payload"]["answer"] == s["bound_roles"]["item_id"]


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        check(Path(arg))
        print("Verified", arg)

"""Authored 619 rehearsal inputs. No field calibration, robot drivers or model."""
import asyncio
from dataclasses import asdict, replace
from io import BytesIO
from uuid import uuid4

from PIL import Image
from primitive_vla.contracts import Domain, Record
from primitive_vla.tools.contracts import ToolResult
from scene_memory import SceneMemory, Fact
from scene_memory.handoff_review import HandoffProfile, AdapterSpec, AdapterConfiguration


def scenes(ambiguous):
    rooms, ids, nodes, index = {}, {}, [], []
    for region, labels in (("hall", ["marker"]), ("workroom", ["table", "box", "floor zone"] +
                                              (["box"] if ambiguous else []))):
        objects, facts = [], []
        table_id = None
        for pos, label in enumerate(labels):
            n = len(nodes) + 1
            oid = f"fixture/{region}/{n}"
            obj = dict(object_id=oid, label=label, bbox_center=[float(pos), 0., 0.],
                       bbox_extent=[0.3, 0.3, 0.3], evidence_refs=[f"fixture:obj-{n}"])
            objects.append(obj)
            if label == "table":
                table_id = oid
            if label == "box":
                facts.append(Fact(f"support-{n}", oid, "support_id", table_id, (f"fixture:support-{n}",)))
            ids[region, oid] = n
            nodes.append(dict(id=n, object_tag=label, caption=label, active=True,
                              bbox_center=obj["bbox_center"], bbox_extent=obj["bbox_extent"]))
            index.append(dict(object_id=n, region_id=region, status="assigned"))
        rooms[region] = SceneMemory.from_snapshot(dict(schema_version="stage1.v1", dataset_id="box-rehearsal",
            session_id="fixture", map_version="fixture-619-map", region_id=region, observation_id=region,
            observed_at_ns=0, coordinate_frame="world", length_unit="m", source_kind="synthetic",
            identity_scope="frame_local", status="ok", calibration_id="fixture-calibration",
            pose_source="authored-world-frame", objects=objects),
            relations=[], facts=facts)
    overlay = dict(coordinate_frame="world", length_unit="m", regions=[{"region_id": r} for r in rooms],
                   connections=[dict(portal_id="door", regions=["hall", "workroom"], door_state="open")],
                   object_region_index=index)
    return rooms, ids, dict(nodes=nodes, edges=[], overlay=overlay, hashes={})


def profile_and_checks(memory, session):
    cfg = AdapterConfiguration("box/ckpt_40000", "803_dex3", "619_dexterous", "fixture-v1")
    spec = AdapterSpec(cfg, 2, ("q0","q1"), 2, ("u0","u1"), "fixture:adapter")
    profile = HandoffProfile(profile_id="fixture-station", frame_id="map", map_version="fixture-619-map",
        reference_point="radar_imu", position_tolerance_m=0.1, yaw_tolerance_rad=0.1,
        posture="standing", load="empty", end_effector=cfg.deployed_end_effector, adapter_spec=spec)
    for check, value in (("state_dim",2), ("state_order",list(spec.state_order)),
                         ("action_dim",2), ("action_order",list(spec.action_order))):
        memory.write(Record(session.id, session.task_id, "fixture.adapter", Domain.STATE, "adapter_evidence",
            "recorded", {"adapter_evidence":{"configuration":asdict(cfg), "check":check,
                         "observed":value, "origin":"system"}}))
    return profile


def image(memory, role):
    buf = BytesIO()
    Image.new("RGB",(8,8),{"before":"white","after":"grey","post_attempt_observe":"green"}[role]).save(buf,"PNG")
    ref = memory.put_resource(buf.getvalue(), "image/png", "Synthetic role marker, no scene measurements")
    ref = replace(ref, metadata=dict(camera="head", width=8, height=8, role=role))
    memory.register_resource(ref)
    return ref


class Provider:
    def __init__(self, response):
        self.response, self.calls = response, []

    async def execute(self, arguments, context):
        self.calls.append(context.call_id)
        await asyncio.sleep(0.025)
        return self.response(arguments, context)

    async def cancel(self, context):
        return True


GOAL_SOURCE = "fixture.navigation.action_server"


def nav_response(request, context, memory, *, failed=False):
    goal_uuid = str(uuid4())
    acceptance = memory.write(Record(
        context.session_id, context.task_id, GOAL_SOURCE, Domain.STATE,
        "navigation_goal_accepted", "recorded",
        {"request_id": request["request_id"], "source_action_id": request["source_action_id"],
         "ros_goal_uuid": goal_uuid}, call_id=context.call_id))
    goal = request["goal"]
    pose = {"header":{"frame_id":"map","stamp":{"sec":10,"nanosec":1}},
            "pose":{"position":{"x":goal["g_x"],"y":goal["g_y"],"z":0.0},
                    "orientation":{"x":0.0,"y":0.0,"z":0.0,"w":1.0}}}
    return ToolResult(dict(type="result", request_id=request["request_id"],
        source_action_id=request["source_action_id"], ros_goal_uuid=goal_uuid,
        goal_acceptance_record_id=acceptance.id, data=dict(
        ros_goal_status=6 if failed else 4,
        result=dict(success=not failed, reason="blocked" if failed else "arrived",
                    final_pose=None if failed else pose))))

"""Bridge one V4 command to one native host call in the offline rehearsal."""
import asyncio
from uuid import UUID, uuid4

from embodied_pipeline.room_recursive.node_adapters_v4 import SimulatedExecutor
from primitive_vla.contracts import Domain
from offline_inputs import GOAL_SOURCE


def read_goal_acceptance(memory, session, request, row):
    """Match the provider's acceptance to the terminal packet before V4 admits an arrival."""
    packet = (row.get("result") or {}).get("payload") or {}
    ref = packet.get("goal_acceptance_record_id")
    goal_id = packet.get("ros_goal_uuid")
    if not ref or not isinstance(goal_id, str) or not UUID(goal_id).int or goal_id == request["request_id"]:
        raise ValueError("missing or invalid provider goal identity")
    acceptance = memory.evidence(ref)
    expected = {"request_id": request["request_id"], "source_action_id": request["source_action_id"],
                "ros_goal_uuid": goal_id}
    if (acceptance.session_id != session.id or acceptance.task_id != session.task_id
            or acceptance.source != GOAL_SOURCE or acceptance.domain != Domain.STATE
            or acceptance.event_type != "navigation_goal_accepted" or acceptance.status != "recorded"
            or not row.get("call_id") or acceptance.call_id != row["call_id"]
            or acceptance.payload != expected or any(packet.get(k) != v for k, v in expected.items())):
        raise ValueError("provider goal acceptance does not match this navigation call")
    return acceptance


class Navigation(SimulatedExecutor):
    def __init__(self, start_room, dispatch, frame, station_region, station_id, v4_id):
        super().__init__(start_room)
        self.owner = asyncio.get_running_loop()
        self.dispatch = dispatch
        self.frame = frame
        self.station = (station_region, station_id, v4_id)
        self.captures = {}

    def standpoint(self, segment):
        # Authored map-frame standpoints, independent of node order and object centres.
        if segment["kind"] == "exit" and segment["exit_portal_id"] == "door":
            return dict(g_x=1., g_y=0., g_yaw=0.)
        region, source_id, local_id = self.station
        if (segment["kind"] == "terminal" and segment["region_id"] == region
                and segment["locked_target_id"] == local_id and source_id == "fixture/workroom/2"):
            return dict(g_x=2., g_y=0., g_yaw=0.)
        raise ValueError("no fixture standpoint for the planned navigation node")

    def submit(self, command, prepared):
        cid = command["command_id"]
        if cid in self.captures:
            raise ValueError("duplicate native navigation command")
        request = dict(type="navigate", request_id=str(uuid4()), source_action_id=cid,
                       coordinate_frame=self.frame, goal=self.standpoint(command["segment"]))
        future = asyncio.run_coroutine_threadsafe(self.dispatch(request), self.owner)
        try:
            row, acceptance = future.result(timeout=35)
        except TimeoutError:
            future.cancel()
            raise ValueError("native navigation outcome unknown after timeout")
        if any(old.payload["ros_goal_uuid"] == acceptance.payload["ros_goal_uuid"]
               for _, _, old in self.captures.values()):
            raise ValueError("provider goal UUID already belongs to another node")
        self.captures[cid] = request, row, acceptance
        payload = (row.get("result") or {}).get("payload") or {}
        data = payload.get("data", {})
        result = data.get("result", {})
        correlated = (row.get("status") == "completed" and payload.get("type") == "result"
                      and payload.get("request_id") == request["request_id"])
        arrived = (correlated and data.get("ros_goal_status") == 4
                   and result.get("success") is True and result.get("reason") == "arrived")
        if arrived:
            return super().submit(command, prepared)
        failed = correlated and data.get("ros_goal_status") == 6 and result.get("success") is False
        self.calls[cid] = dict(command_id=cid, status="failed" if failed else "unknown",
                               native_call_id=row.get("call_id"), native_feedback=payload)
        return self.calls[cid]

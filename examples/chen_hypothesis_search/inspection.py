"""Native STATE and VERIFICATION providers. Only the observation provider holds the fixture."""
import hashlib
import json
from math import isfinite

from primitive_vla.tools.contracts import ToolResult, Verification


OBSERVE = "state.hypothesis.inspect_surface"
VERIFY = "verification.hypothesis.check_support"


class SurfaceCamera:
    def __init__(self, memory, surfaces):
        self.memory = memory
        self.surfaces = surfaces

    async def execute(self, request, context):
        anchor = request["anchor_id"]
        # Unspecified viewpoints have unknown coverage. No invented empty observations.
        frame = self.surfaces.get(anchor, {"coverage": "unknown", "detections": []})
        packet = dict(frame, capture_call_id=context.call_id, session_id=context.session_id,
                      task_id=context.task_id, viewpoint=request, synthetic=True)
        ref = self.memory.put_resource(json.dumps(packet, allow_nan=False).encode(),
                                       "application/json", "Authored tabletop observation")
        return ToolResult({"acquired": True}, resource_refs=(ref,))

    async def cancel(self, context):
        return True


def assess(packet, viewpoint):
    """Return an observed instance only for one supported, localized white bowl."""
    rows = packet.get("detections")
    if not isinstance(rows, list):
        return "uncertain", "missing detection list", None
    positives = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("category") or not row.get("color"):
            return "uncertain", "unresolved detection", None
        if (row["category"], row["color"]) != ("bowl", "white"):
            continue
        if type(row.get("support_id")) is not int:
            return "uncertain", "unresolved support relation", None
        if row["support_id"] != viewpoint["anchor_id"]:
            continue
        if not isinstance(row.get("track"), str) or not row["track"].strip():
            return "uncertain", "missing local instance identity", None
        for key in ("bbox_center", "bbox_extent"):
            xyz = row.get(key)
            if not isinstance(xyz, list) or len(xyz) != 3 or not all(
                type(v) in (int, float) and isfinite(v) and (key != "bbox_extent" or v > 0)
                for v in xyz
            ):
                return "uncertain", "missing observed geometry", None
        center, extent = viewpoint.get("anchor_center"), viewpoint.get("anchor_extent")
        if not all(isinstance(x, list) and len(x) == 3 and
                   all(type(v) in (int, float) and isfinite(v) for v in x) for x in (center, extent)):
            return "uncertain", "missing anchor geometry", None
        pt = row["bbox_center"]
        bottom = pt[2] - row["bbox_extent"][2] / 2
        if (min(extent) <= 0 or any(abs(pt[i] - center[i]) > extent[i] / 2 for i in (0, 1))
                or abs(bottom - (center[2] + extent[2] / 2)) > .03):
            return "uncertain", "support annotation conflicts with fixture geometry", None
        positives.append(row)
    if len(positives) == 1:
        return "success", "observed one white bowl supported by this anchor", positives[0]
    if positives or packet.get("coverage") != "complete":
        return "uncertain", "ambiguous detections or incomplete surface coverage", None
    return "failure", "surveyed surface without a matching supported instance", None


class SupportVerifier:
    def __init__(self, memory):
        self.memory = memory

    async def execute(self, request, context):
        view, call_id = request["viewpoint"], request["observation_call_id"]
        refs, detection = (), None
        try:
            record = self.memory.evidence(request["observation_record_id"])
            if ((record.session_id, record.task_id, record.call_id, record.source, record.event_type)
                    != (context.session_id, context.task_id, call_id, OBSERVE, "tool_finished")
                    or record.status != "completed"):
                raise ValueError("observation belongs to another call")
            ref, = record.resource_refs
            blob = self.memory.read_resource(ref.id)
            if ref.uri != "blob:" + hashlib.sha256(blob).hexdigest():
                raise ValueError("observation digest mismatch")
            packet = json.loads(blob)
            if (packet["viewpoint"] != view or packet["capture_call_id"] != call_id
                    or packet["session_id"] != context.session_id or packet["task_id"] != context.task_id
                    or packet["synthetic"] is not True):
                raise ValueError("capture scope differs from the inspection")
            refs = (ref,)
            conclusion, reason, detection = assess(packet, view)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            conclusion, reason = "uncertain", str(exc)
        verdict = Verification(view["hypothesis_id"], conclusion, reason, refs, related_call_id=call_id)
        return ToolResult({"detection": detection}, resource_refs=refs, verification=verdict)

    async def cancel(self, context):
        return True

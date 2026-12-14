"""Small, synthetic example of the separate observation and verification loop."""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json

from .agent import Agent
from .controls import stress_tests, synthetic_scene
from .preflight import preflight
from .supervisor import DEFAULT_TASK, INSTRUCTION, RuleSupervisor


@dataclass(frozen=True)
class Frame:
    frame: str
    rgb: str
    depth: str
    receipt: str


@dataclass(frozen=True)
class Vision:
    key: Frame
    raw: bytes

    def matches(self, key):
        return self.key == key and sha256(self.raw).hexdigest() == key.receipt

    @property
    def result(self):
        if not self.matches(self.key):
            raise ValueError("Vision payload does not match the observation")
        return json.loads(self.raw)


class SyntheticFrame:
    """A sampled table and bowl with a missing direct-support relationship."""

    def __init__(self, *, offset_mm=10, x_mm=0, on_id=None):
        self._rows = synthetic_scene(offset_mm=offset_mm, x_mm=x_mm)
        item, table = self._rows
        item.update(on_id=on_id, median_xyz_m=[x_mm/1000, 0, .78 + offset_mm/1000],
                    visible_span_m=[.14, .14, .065])
        table.update(median_xyz_m=[0, 0, .75], visible_span_m=[1., .6, .03])
        # Use a regular patch for the depth gate and the sampled footprint for verification.
        self.cloud = [(1000, i, j, 750, i, j, 0, 0, 0)
                      for i in range(-500, 501, 50) for j in range(-300, 301, 50)]
        visual = [{k:row[k] for k in ("id","kind","name","color","label","on_id","bbox_2d")}
                  for row in self._rows]
        payload = json.dumps(dict(objects=visual), sort_keys=True).encode()
        depth = json.dumps([self.cloud, self._rows], sort_keys=True).encode()
        key = Frame("S", sha256(b"synthetic-view").hexdigest(), sha256(depth).hexdigest(),
                    sha256(payload).hexdigest())
        self.keys = {key.frame:key}
        self._vision = Vision(key, payload)

    def probe(self, key):
        if key != self.keys["S"]:
            raise ValueError("Unknown depth frame")
        return preflight(self.cloud, 0.0)

    def vision(self, key):
        if not self._vision.matches(key):
            raise ValueError("Unknown synthetic view")
        return self._vision

    def measure(self, key, vision):
        if key != self.keys["S"] or not vision.matches(key):
            raise ValueError("Cross-frame evidence")
        return deepcopy(self._rows), []


def run_evidence(out):
    agent = Agent(RuleSupervisor(), INSTRUCTION, DEFAULT_TASK)
    io = SyntheticFrame()
    reports = {}
    for arm, name in (("A", "explicit_only"), ("B", "depth_candidate")):
        reports[name] = agent.inspect(io, io.keys["S"], arm, "demand", out / name)
    return dict(source="synthetic measurements", model_requests=0, robot_calls=0,
                execution_authorized=False, observations=reports, controls=stress_tests())

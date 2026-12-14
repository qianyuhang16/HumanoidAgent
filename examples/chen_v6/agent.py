"""A bounded evidence loop. Every step is based only on observations acquired so far."""
from dataclasses import asdict
from time import perf_counter

from .relations import resolve
from .supervisor import DecisionError
from .verification import symbolic_check


def view_request(task, key, gaps):
    return {"kind": "request_view", "origin_frame": key.frame, "frame_sha256": key.rgb,
            "task": asdict(task), "missing": list(gaps),
            "observe": "物体底缘、桌面边界和可能的中间容器，优先选择无遮挡侧视角",
            "automatic_selection": False, "command": None}


class Agent:
    """A planning instance owns a single validated task. No robot tools are exposed."""
    def __init__(self, supervisor, instruction, approved, *, hints=()):
        self.supervisor = supervisor
        self.task = supervisor.compile(instruction, approved)
        if self.task != approved:
            raise DecisionError("The supervisor altered the task")
        self.hints = tuple(hints)

    def inspect(self, io, key, arm, strategy, directory, *, prior=None):
        if arm not in ("A", "B") or strategy not in ("eager", "demand"):
            raise ValueError("Unknown experimental configuration")
        if key != io.keys[key.frame]:
            raise ValueError("Unknown evidence source")
        events = []
        report = dict(frame=key.frame, source=asdict(key), strategy=strategy, arm=arm, events=events,
                      supervisor=self.supervisor.name, local_pair=None, symbolic="not_run", gaps=[],
                      execution_authorized=False, physical_contact_verified=False,
                      independent_arrival=False, global_object_id=None, next_view=None)
        memo = prior is not None and prior.matches(key)
        if prior is not None and not memo:
            events.append({"action": "discard_stale_memory"})
        vision = prior if memo and strategy == "demand" else None
        if vision:
            events.append({"action": "reuse_same_frame", "receipt": key.receipt})
        probe = rows = pair = None
        gaps = []
        for _ in range(6):
            child = parent = []
            if vision is not None:
                objects = vision.result["objects"]
                child = [r for r in objects if self.task.child_matches(r)]
                parent = [r for r in objects if self.task.parent_matches(r)]
            if rows is not None:
                if pair:
                    allowed = ["verify", "request_view", "stop"]
                else:
                    allowed = ["request_view", "stop"]
            elif vision is not None:
                if len(child) == len(parent) == 1:
                    link = child[0]["on_id"]
                    if any("承托关系" in w for w in child[0].get("warnings", ())):
                        gaps = ["视觉承托关系无效，不能按漏答补边"]
                        allowed = ["request_view", "stop"]
                    elif link is not None and link != parent[0]["id"]:
                        gaps = ["视觉已给出另一直接承托对象"]
                        allowed = ["request_view", "stop"]
                    elif link is None and arm == "A":
                        gaps = ["本组要求视觉先提出关系"]
                        allowed = ["request_view", "stop"]
                    else:
                        allowed = ["depth", "request_view", "stop"]
                elif child:
                    allowed = ["request_view", "stop"]
                    gaps = ["看到了目标类别，但身份或指定桌面缺失、存在歧义"]
                else:
                    allowed = ["stop"]
                    gaps = ["本帧视觉回执没有指定目标，不能据此排除全场"]
            elif strategy == "eager":
                allowed = ["vision", "stop"]
            elif probe is None:
                allowed = ["probe", "vision", "stop"]
            elif probe.eligible:
                allowed = ["vision", "stop"]
            else:
                allowed = ["stop", "vision"]
                gaps = [probe.reason]
            matching = [{"id": o["id"], "kind": o["kind"], "label": o["label"],
                         "color": o["color"], "on_id": o["on_id"]} for o in child + parent]
            context = dict(request=asdict(self.task), allowed=allowed.copy(), unverified_hints=list(self.hints),
                           observation=matching if vision else None, frame=key.frame,
                           depth_gate=asdict(probe) if probe else None, geometry_checked=rows is not None,
                           local_candidate=[r["obs"] for r in pair] if pair else None, gaps=gaps.copy())
            before = perf_counter()
            action = self.supervisor.decide(context)
            if action not in allowed:
                raise DecisionError("Untrusted decision outside the permitted set")
            event = {"action": action, "available": allowed, "gaps_before": gaps,
                     "decision_ms": round((perf_counter() - before) * 1000, 4)}
            events.append(event)
            if action == "probe":
                probe = io.probe(key)
                event["result"] = asdict(probe)
            elif action == "vision":
                vision = io.vision(key)
                if not vision.matches(key):
                    raise ValueError("Vision belongs to another observation")
                event.update(count=len(vision.result["objects"]), receipt=key.receipt)
                gaps = []
            elif action == "depth":
                rows, _ = io.measure(key, vision)
                start = perf_counter()
                pair, gaps = resolve(rows, self.task, arm)
                event.update(pair=[r["obs"] for r in pair] if pair else None, gaps_after=gaps,
                             relation_ms=round((perf_counter() - start) * 1000, 4))
            elif action == "verify":
                # A model can request verification. Only the frozen verifier produces its result.
                start = perf_counter()
                result = symbolic_check(rows, self.task, arm, directory)
                event["verification_ms"] = round((perf_counter() - start) * 1000, 4)
                event["verdict"] = result["symbolic"]
                report.update(result)
                report["status"] = "local_candidate_only" if result["symbolic"] == "passed" else "unresolved"
                return report
            elif action in ("request_view", "stop"):
                report["gaps"] = gaps or ["当前证据不够，停止"]
                if action == "request_view":
                    report["next_view"] = view_request(self.task, key, report["gaps"])
                report["status"] = "unresolved"
                return report
        raise DecisionError("Evidence step budget exhausted")

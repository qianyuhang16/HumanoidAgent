"""Offline host scheduler. No networking, physical executor or implicit success path."""
from copy import deepcopy
from hashlib import sha256
import json

from ..supervisor import DecisionError
from .contracts import OPS
from .policy import decide


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def exact(a, b):
    return type(a) is type(b) and a == b


class TaskRun:
    """next() returns a request, accept() ingests an independently sourced reply.

    All skill intents are previews; only a simulator in this experiment consumes
    them. A task cannot resume past an unresolved call without its own receipt.
    """
    def __init__(self, plan, task_id, *, retries=1, max_calls=80, skills=None):
        if type(task_id) is not str or not task_id or not 0 <= retries <= 5 or not 1 <= max_calls <= 200:
            raise DecisionError("任务或预算参数无效")
        if plan.get("task_id", task_id) != task_id or plan.get("execution_authorized") is not False:
            raise DecisionError("任务编号不符或计划超出离线范围")
        self.plan = deepcopy(plan)
        self.nodes = {node["key"]: node for node in self.plan["nodes"]}
        self.state = dict(task_id=task_id, plan_hash=digest(plan), scene_version=0,
                          retries=retries, max_calls=max_calls, call_seq=0, frame_seq=-1,
                          session=None, after_call=None, frame_id=None, seen=[], active=None,
                          observations={}, memory={}, done=[], actions_verified=[], gaps={},
                          pending=None, effect=None, terminal=None, log=[],
                          skills=sorted(skills if skills is not None else
                                        {k for op in OPS.values() for k in op.skills}))

    def snapshot(self):
        copy = deepcopy(self.state)
        return dict(state=copy, sha256=digest(copy))

    @classmethod
    def resume(cls, plan, record):
        state = deepcopy(record["state"])
        if digest(state) != record["sha256"] or state["plan_hash"] != digest(plan):
            raise DecisionError("记忆指纹或计划版本不匹配")
        obj = cls(plan, state["task_id"])
        obj.state = state
        return obj

    def event(self, name, **data):
        s = self.state
        s["log"].append(deepcopy(dict(event=name, scene_version=s["scene_version"],
                                      subgoal=s["active"], **data)))

    def stop(self, reason, kind="paused"):
        s = self.state
        item = dict(kind=kind, reason=reason, completed=list(s["done"]),
                    task_id=s["task_id"], execution_authorized=False)
        self.event(kind, decision=item)
        s["terminal"] = item
        return deepcopy(item)

    def _choose(self):
        s = self.state
        for name, node in self.nodes.items():
            if name not in s["done"] and set(node["depends_on"] or ()) <= set(s["done"]):
                return name
        return None

    def _complete(self, goal, why):
        s = self.state
        if goal in s["done"] or not set(self.nodes[goal]["depends_on"] or ()) <= set(s["done"]):
            raise DecisionError("重复确认或缺少前项")
        s["done"].append(goal)
        self.event("goal_verified", goal=goal, frame_id=s["frame_id"], reason=why)

    def _queue(self, req):
        s = self.state
        kind = req["kind"]
        if s["call_seq"] >= s["max_calls"]:
            return self.stop("到达本次调用预算")
        if kind in ("observe", "verify_effect"):
            key = digest([s["active"], s["scene_version"], kind, req["fields"]])
            tries = s["gaps"].get(key, 0)
            if tries >= 1 + s["retries"]:
                return self.stop("补看预算用尽，状态仍未知，保留进度")
            s["gaps"][key] = tries + 1
            req["attempt"] = tries + 1
        s["call_seq"] += 1
        req.update(task_id=s["task_id"], subgoal_id=s["active"],
                   call_id=f'{s["task_id"]}.{s["call_seq"]:03}', scene_version=s["scene_version"],
                   after_call=s["after_call"], execution_authorized=False)
        reason = req.pop("reason", None)
        s["pending"] = deepcopy(req)
        self.event("request", request=req, reason=reason, input_frame=s["frame_id"], verified=list(s["done"]),
                   task_memory=s["memory"], current_facts=s["observations"],
                   verified_calls=s["actions_verified"])
        return deepcopy(req)

    def next(self):
        s = self.state
        if s["terminal"]:
            return deepcopy(s["terminal"])
        if s["pending"]:
            req = s["pending"]
            return dict(kind="query_call", task_id=s["task_id"], call_id=req["call_id"],
                        subgoal_id=req["subgoal_id"], scene_version=s["scene_version"],
                        reason="原调用无明确终态或未交还控制，只查询原编号", execution_authorized=False)
        if s["effect"]:
            return self._queue(dict(kind="verify_effect", reason="核验同次动作结束后的独立观测",
                                    fields=list(s["effect"]["expected"])))
        while True:
            goal = self._choose()
            if not goal:
                if len(s["done"]) != len(self.nodes):
                    return self.stop("存在未满足的计划依赖")
                return self.stop("所有子目标均已通过本次离线核验", kind="simulation_complete")
            s["active"] = goal
            req = decide(self.plan, goal, s["observations"], s["memory"])
            if req["kind"] == "verified_goal":
                self._complete(goal, req["reason"])
                continue
            if req["kind"] == "pause":
                return self.stop(req["reason"])
            if req["kind"] == "skill_preview":
                effective = req.pop("subgoal", goal)
                if effective not in self.nodes or effective in s["done"] or not set(
                        self.nodes[effective]["depends_on"] or ()) <= set(s["done"]):
                    return self.stop("所选技能依赖未满足，需要重新规划")
                if (req["skill"] not in s["skills"] or req["skill"] not in OPS[effective].skills
                        or req["skill"] not in self.nodes[effective]["skills"]):
                    return self.stop("缺少已注册技能 " + req["skill"])
                if not s["observations"]:
                    raise DecisionError("缺少当前观测，不应产生技能意图")
                s["active"] = effective
            return self._queue(req)

    def accept(self, reply):
        s = self.state
        req = s["pending"]
        if not req or s["terminal"]:
            raise DecisionError("没有可接收的请求，禁止重复消费")
        if not isinstance(reply, dict) or any(not exact(reply.get(k), req[k])
                for k in ("task_id", "call_id", "subgoal_id")):
            self.event("reject_foreign_reply", pending_call=req["call_id"])
            raise DecisionError("回执不属于当前任务、子目标或调用")
        if req["kind"] == "skill_preview":
            self._receipt(req, reply)
        else:
            self._observation(req, reply)

    def _receipt(self, req, reply):
        s = self.state
        if not exact(reply.get("scene_version"), s["scene_version"]):
            raise DecisionError("动作回执版本错误")
        self.event("controller_reply", reply=reply)
        if (reply.get("status") not in ("completed", "failed") or reply.get("returned") is not True
                or reply.get("stopped") is not True):
            self.event("control_unresolved", call_id=req["call_id"])
            return
        s["pending"] = None
        s["observations"] = {}
        s["scene_version"] += 1
        s["after_call"] = req["call_id"]
        s["frame_id"] = None
        self.event("invalidate", keys=list(OPS[s["active"]].invalidates), invalidate_all_current=True)
        if reply["status"] == "failed":
            self.stop("动作明确失败，未自动重发")
            return
        s["effect"] = req

    def _observation(self, req, reply):
        s = self.state
        s["pending"] = None
        s["observations"] = {}
        s["frame_id"] = None
        fields = reply.get("facts")
        session, frame, seq = (reply.get(k) for k in ("session", "frame_id", "frame_seq"))
        reject = []
        if not exact(reply.get("scene_version"), s["scene_version"]):
            reject.append("旧场景版本")
        if "after_call" not in reply or not exact(reply["after_call"], req["after_call"]):
            reject.append("不是本次动作后的观测")
        if not isinstance(session, str) or not session or s["session"] not in (None, session):
            reject.append("会话不匹配")
        if not isinstance(frame, str) or not frame or frame in s["seen"]:
            reject.append("帧标识缺失或重复")
        if type(seq) is not int or seq <= s["frame_seq"]:
            reject.append("帧号未向前推进")
        if type(fields) is not dict or reply.get("usable") is not True:
            reject.append("观测不可用")
        if reject:
            self.event("observation_rejected", reasons=reject, reply=reply)
            return
        s.update(session=session, frame_seq=seq, frame_id=frame)
        s["seen"].append(frame)
        observed = {k: deepcopy(fields[k]) for k in req["fields"] if k in fields}
        self.event("observation", frame_id=frame, observed=observed, call_id=req["call_id"],
                   after_call=reply["after_call"], session=session, frame_seq=seq)
        if req["kind"] == "observe":
            s["observations"] = observed
            return
        action = s["effect"]
        expected = action["expected"]
        missing = [k for k in expected if observed.get(k) is None]
        failed = [k for k in expected if k not in missing and not exact(observed[k], expected[k])]
        verdict = "failed" if failed else "unknown" if missing else "passed"
        self.event("verification", action_id=action["call_id"], evidence_id=req["call_id"],
                   frame_id=frame, verdict=verdict, missing=missing, failed=failed)
        if failed:
            self.stop("动作效果与约定不符 " + "、".join(failed))
        elif not missing:
            s["actions_verified"].append(action["call_id"])
            s["effect"] = None
            if action["final"]:
                self._complete(s["active"], "同次动作结果和独立观测均已核实")

"""Independent synthetic scene and controller; no real skills or camera.

The world is not given the planner's expected effects, verdicts, goal labels,
requested next action or test assertions. Its transition function receives only
a typed skill, target and argument map. Observations are linked to their request.
"""
from copy import deepcopy
import json
from dataclasses import dataclass, field

from .host import TaskRun


@dataclass(frozen=True)
class Scenario:
    key: str
    description: str
    initial: dict = field(default_factory=dict)
    faults: tuple = ()


def scenarios(plan):
    """Select test inputs by the operations involved. No expected decision here."""
    goals = {node["key"] for node in plan["nodes"]}
    cases = [Scenario("nominal", "常规条件")]
    if "seats" in goals:
        cases += [Scenario("one_seated", "已有一个合格座位，另给已确认的合成摆水区 A",
                           dict(seated=1, water_region="zone-A", water_space_free=True)),
                  Scenario("full", "座位和水已满足", dict(seated=plan["contract"]["people"],
                                                    waters=plan["contract"]["people"])),
                  Scenario("route", "末座会挡住摆水路线，另给已确认的合成摆水区 B",
                           dict(last_blocks_water=True, water_region="zone-B", water_space_free=True)),
                  Scenario("aisle", "入口被占用", dict(aisle_clear=False))]
    if "layout" in goals:
        cases += [Scenario("matching", "两桌杯序相同", dict(demo_slots=["blue", None, "white"])),
                  Scenario("middle_busy", "中央暂放位被占用", dict(demo_slots=["white", "blocked", "blue"])),
                  Scenario("in_use", "长桌仍有人使用", dict(old_in_use=True)),
                  Scenario("not_ready", "演示桌未获就绪确认", dict(demo_ready=False)),
                  Scenario("ambiguous_tables", "无法区分两个杯组", dict(distinct_tables=False))]
    if "drawer" in goals:
        cases += [Scenario("closed", "抽屉初始关闭", dict(drawer_open=False)),
                  Scenario("ambiguous_carton", "不能区分白盒与大箱", dict(large_box_distinct=False)),
                  Scenario("no_bin", "未找到投放容器", dict(bin_available=False)),
                  Scenario("lid_open", "投放后桶盖未合", faults=("open_lid",))]
    if "retrieve" in goals:
        cases += [Scenario("missing_white", "出发时缺白杯", dict(home_cups=["blue"], small_cups=["white"])),
                  Scenario("on_long", "长桌找到目标杯", dict(long_cups=["blue"])),
                  Scenario("both_present", "起始两杯都在，身份未决", dict(home_cups=["blue", "white"])),
                  Scenario("unknown_long", "长桌被遮挡", dict(long_cups=None)),
                  Scenario("no_cup", "两处均无目标", dict(small_cups=[])),
                  Scenario("not_empty", "取回杯中有液体", dict(cup_empty=False))]
    if "box" in goals:
        cases += [Scenario("loaded", "大箱内仍有物品", dict(box_empty=False)),
                  Scenario("mat_busy", "地垫被占", dict(mat_free=False))]
    if "stage" in goals and "box" in goals:
        cases += [Scenario("cable", "搬箱后中央有线缆", faults=("cable",)),
                  Scenario("occluded", "搬箱后持续遮挡", faults=("occluded",)),
                  Scenario("stale", "连续返回搬箱前的旧帧", faults=("stale",)),
                  Scenario("duplicate", "重复返回上一帧", faults=("duplicate",)),
                  Scenario("retake", "第一次过期，补看后清楚", faults=("stale_once",)),
                  Scenario("no_accept", "未确认可接收搬运控制", dict(control_accepted=False)),
                  Scenario("no_return", "搬箱后控制未交还", faults=("no_return",)),
                  Scenario("unstable", "搬箱后未停稳", faults=("unstable",)),
                  Scenario("lost", "搬箱回执丢失", faults=("lost",)),
                  Scenario("unverified_box", "无法复核搬箱落区", faults=("unknown_mat",)),
                  Scenario("wrong_white", "前后白杯身份不同", faults=("change_identity",)),
                  Scenario("white_moved", "移杯后白杯发生位移", faults=("white_moved",)),
                  Scenario("restore", "搬箱已核验，保存后重开", faults=("restore",))]
    return cases


class Scene:
    def __init__(self, scenario):
        self.facts = dict(
            seated=0, waters=0, aisle_clear=True, center_clear=True, free_chair=True,
            faces_screen=True, water_available=True, last_blocks_water=False,
            water_region=None, water_space_free=None,
            reference_slots=["blue", None, "white"], demo_slots=["white", None, "blue"],
            same_viewpoint=True, reach_clear=True, distinct_tables=True, demo_ready=True,
            old_cups=["blue", "white"], old_in_use=False, storage_free=True, sign_in_ready=False,
            drawer_open=True, drawer_space=True, bowl_inside=False, bowl_bound=True,
            carton_unique=True, large_box_distinct=True, bin_available=True, box_bound=True,
            box_empty=True, mat_free=True, control_accepted=True, shelf_free=True,
            home_cups=["white"], long_cups=[], small_cups=["blue"], carry_allowed=True,
            cup_empty=True, audience_ready=True, bowl_ready=True, other_unchanged=True,
            center="occupied", blue_bound=True, white_bound=True, white_unchanged=True,
            original_id="white-1", current_id="white-1")
        self.facts.update(deepcopy(scenario.initial))
        self.faults = set(scenario.faults)
        self.seq = 0
        self.last_skill = None
        self.actions = []
        self.camera_attempts = 0
        self.borrowed = ({"blue", "white"} - set(self.facts["home_cups"] or []))

    def apply(self, skill, target, params):
        f = self.facts
        self.last_skill = skill
        self.actions.append(dict(skill=skill, target=target, params=deepcopy(params)))
        if skill == "place_seat":
            if not f["free_chair"] or not f["aisle_clear"]:
                return False
            f.update(seated=f["seated"]+1, seat_stable=True, faces_screen=params.get("facing") == "screen")
        elif skill == "place_water":
            region = f["water_region"]
            if (target != "bottled_water" or not f["water_available"] or f["water_space_free"] is not True
                    or not isinstance(region, str) or not region.strip() or params.get("region") != region):
                return False
            f.update(waters=f["waters"]+1, water_stable=True, water_placed_region=region)
        elif skill == "move_slot":
            src, dst = params["src"], params["dst"]
            slots = f["demo_slots"]
            if slots[dst] is not None or not slots[src] or target != "brown."+slots[src]:
                return False
            f["moved_cup"] = slots[src]
            slots[dst], slots[src] = slots[src], None
        elif skill == "store_old_cup":
            if f["old_in_use"] or not f["demo_ready"] or f["demo_slots"] != f["reference_slots"]:
                return False
            if not target.startswith("long.") or target[5:] not in f["old_cups"]:
                return False
            f["stored_cup"] = target[5:]
            f["old_cups"].remove(target[5:])
            f["sign_in_ready"] = not f["old_cups"]
        elif skill == "open_drawer":
            f["drawer_open"] = True
        elif skill == "put_bowl":
            if target != "bowl" or not f["drawer_open"] or not f["drawer_space"]:
                return False
            f["bowl_inside"] = True
        elif skill == "close_drawer":
            f.update(drawer_open=False, drawer_closed=True)
        elif skill == "discard_white_carton":
            if not f["bin_available"] or target != "white_carton":
                return False
            f.update(carton_in_bin=True, lid_closed="open_lid" not in self.faults, large_box_kept=True)
        elif skill == "shelve_bowl":
            f.update(right_shelf=params.get("layer") == 2 and target == "bowl", stable=True, withdrawn=True)
        elif skill == "move_box":
            if not (f["box_empty"] and f["mat_free"] and f["control_accepted"] and target == "empty_box"):
                return False
            exposed = "cable" if "cable" in self.faults else "unknown" if "occluded" in self.faults else "free"
            f.update(mat_free=False, box_off_table=True, released=True, withdrawn=True, stable=True,
                     inside_mat=None if "unknown_mat" in self.faults else params.get("destination") == "mat",
                     pedal_clear=True, workspace_clear=exposed == "free", all_other_unchanged=True,
                     center=exposed, current_id="white-2" if "change_identity" in self.faults else "white-1")
        elif skill == "retrieve_cup":
            if target not in f["small_cups"] or params.get("source") != "small":
                return False
            f["small_cups"].remove(target)
            f["home_cups"] = sorted(f["home_cups"]+[target])
            f.update(returned_same_cup=target in self.borrowed, used_cup=target)
        elif skill == "stage_bowl":
            f["bowl_ready"] = True
        elif skill == "tilt_empty":
            if target not in f["home_cups"] or not f["cup_empty"]:
                return False
            f.update(correct_cup=target in self.borrowed, tilted=True, returned=True, used_cup=target,
                     other_unchanged=target != params.get("protected"))
        elif skill == "stage_blue":
            if f["center"] != "free" or target != "blue":
                return False
            f.update(blue_centered=True, orientation_ok=True, grip_space=True, center="occupied",
                     white_unchanged="white_moved" not in self.faults)
        else:
            return False
        return True

    def respond(self, req):
        reply = {key: req[key] for key in ("task_id", "subgoal_id", "call_id", "scene_version")}
        if req["kind"] == "skill_preview":
            ok = self.apply(req["skill"], req["target"], req["parameters"])
            box = req["skill"] == "move_box"
            return dict(reply, status="unknown" if box and "lost" in self.faults else "completed" if ok else "failed",
                        stopped=not (box and "unstable" in self.faults),
                        returned=not (box and "no_return" in self.faults))
        if req["kind"] not in ("observe", "verify_effect"):
            raise ValueError("The simulator cannot execute host decisions")
        self.seq += 1
        fields = {k: deepcopy(self.facts[k]) for k in req["fields"] if k in self.facts}
        reply.update(frame_id=f"sim-{self.seq:03}", session="synthetic", frame_seq=self.seq,
                     usable=True, facts=fields, after_call=req["after_call"])
        if "center" in req["fields"] and self.last_skill == "move_box":
            self.camera_attempts += 1
            if "stale" in self.faults or ("stale_once" in self.faults and self.camera_attempts == 1):
                reply.update(scene_version=req["scene_version"]-1, after_call=None)
            if "duplicate" in self.faults:
                reply.update(frame_id=f"sim-{self.seq-self.camera_attempts:03}", frame_seq=self.seq-self.camera_attempts)
        return reply


def simulate(plan, scenario, task_id, *, checkpoint=None):
    world = Scene(scenario)
    host = TaskRun(plan, task_id)
    prefix = None
    restored = False
    while True:
        req = host.next()
        if req["kind"] in ("paused", "query_call", "simulation_complete"):
            break
        # Controller progression can never consume a raw Qwen text or its expected outcome.
        allowed = ("kind", "task_id", "subgoal_id", "call_id", "scene_version",
                   "after_call", "skill", "target", "parameters", "fields")
        host.accept(world.respond({k: req[k] for k in allowed if k in req}))
        s = host.state
        if prefix is None and "box" in s["done"]:
            # JSON round trip, including verified calls and evidence source IDs.
            record = json.loads(json.dumps(host.snapshot(), ensure_ascii=False))
            prefix = record["sha256"]
            if checkpoint is not None:
                record = checkpoint(record)
            if "restore" in world.faults:
                host = TaskRun.resume(plan, record)
                restored = True
    state = host.state
    return dict(scenario=scenario.key, description=scenario.description, simulated=True,
                synthetic_changes=scenario.initial, synthetic_faults=list(scenario.faults),
                outcome=req["kind"], reason=req["reason"], completed=state["done"],
                action_previews=world.actions, verified_previews=len(state["actions_verified"]),
                exposure_views=world.camera_attempts, after_box_checkpoint=prefix, restart=restored,
                next=req, state=state, real_calls=0)

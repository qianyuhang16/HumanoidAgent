"""Small, explicit 619 task and skill vocabulary, separate from model text and test cases.

The host can also accept a validated Contract from a scene-understanding adapter.
The local recognizer intentionally accepts a limited subset of Chinese.
"""
from dataclasses import dataclass
import re

from ..supervisor import DecisionError


@dataclass(frozen=True)
class Operation:
    goal: str
    skills: tuple[str, ...]
    requires: tuple[str, ...]
    checks: tuple[str, ...]
    invalidates: tuple[str, ...] = ()


# Typed subgoals. Hand-off conditions here are site assumptions, not model findings.
OPS = {
    "seats": Operation("补齐合格座位", ("place_seat",),
                       ("seated", "free_chair", "aisle_clear", "last_blocks_water"),
                       ("seat_stable", "faces_screen", "aisle_clear", "center_clear")),
    "water": Operation("按人数备好瓶装水", ("place_water",),
                       ("waters", "water_available", "water_region", "water_space_free", "aisle_clear"),
                       ("water_stable", "center_clear", "aisle_clear")),
    "layout": Operation("按参照桌的杯序布置演示桌", ("move_slot",),
                        ("reference_slots", "demo_slots", "same_viewpoint", "reach_clear"),
                        ("layout_matches", "middle_free", "demo_ready")),
    "clear": Operation("新桌就绪后只收长桌杯子", ("store_old_cup",),
                       ("demo_ready", "old_in_use", "old_cups", "storage_free"),
                       ("old_empty", "sign_in_ready", "demo_ready")),
    "drawer": Operation("碗入屉并关好抽屉", ("open_drawer", "put_bowl", "close_drawer"),
                        ("drawer_open", "drawer_space", "bowl_bound"),
                        ("bowl_inside", "drawer_closed")),
    "discard": Operation("只投放白纸盒", ("discard_white_carton",),
                         ("carton_unique", "bin_available", "large_box_distinct"),
                         ("carton_in_bin", "lid_closed", "large_box_kept")),
    "box": Operation("搬空箱至地垫", ("move_box",),
                     ("box_bound", "box_empty", "mat_free", "control_accepted"),
                     ("box_off_table", "released", "withdrawn", "stable", "inside_mat"),
                     ("center", "blue_bound", "white_bound", "workspace_clear")),
    "retrieve": Operation("按出发时缺少的身份找回杯子", ("retrieve_cup",),
                          ("home_cups", "matching_cup", "carry_allowed"),
                          ("returned_same_cup", "other_unchanged")),
    "demo": Operation("以找回的空杯演示倾倒并放回", ("stage_bowl", "tilt_empty"),
                      ("remembered_cup", "both_cups", "cup_empty", "bowl_ready", "audience_ready"),
                      ("correct_cup", "tilted", "returned", "other_unchanged")),
    "shelf": Operation("碗在架子第二层放稳并撤手", ("shelve_bowl",),
                       ("bowl_bound", "shelf_free"),
                       ("right_shelf", "stable", "withdrawn")),
    "stage": Operation("蓝杯置中并保护白杯", ("stage_blue",),
                       ("center", "blue_bound", "white_bound", "white_unchanged"),
                       ("blue_centered", "orientation_ok", "grip_space", "white_unchanged")),
}

# Precedence between *capabilities* when both are requested. Sources are recorded
# explicitly; for example, shelf-before-box is a site protocol, not a grammar rule.
PRECEDENCE = (
    ("layout", "clear", "口令条件", "参照桌保留至演示桌可用"),
    ("retrieve", "demo", "指代约束", "用它指向同次找回的对象"),
    ("shelf", "box", "619 交接约定", "盛放物归位并撤手后交给搬运"),
    ("box", "stage", "619 场景约定", "搬运改变遮挡区域，摆杯需要搬运后新观测"),
    ("discard", "box", "619 场景约定", "投放并复核桶盖后再占用邻近落区"),
)


@dataclass(frozen=True)
class Contract:
    goals: tuple[str, ...]
    people: int = 0
    protected: tuple[str, ...] = ()
    search: str | None = None
    profile: str = "d3-619-rehearsal-v1"

    def __post_init__(self):
        if (not self.goals or len(set(self.goals)) != len(self.goals) or set(self.goals) - OPS.keys()
                or self.profile != "d3-619-rehearsal-v1"):
            raise DecisionError("缺少目标、重复目标或超出 619 能力范围")
        if {"seats", "water"} & set(self.goals) and not (
                type(self.people) is int and 1 <= self.people <= 20):
            raise DecisionError("需确认服务人数")
        if ("retrieve" in self.goals) != (self.search == "borrowed_cup"):
            raise DecisionError("搜索对象与找回目标不匹配")
        for goal, required in (("demo", "retrieve"), ("clear", "layout")):
            if goal in self.goals and required not in self.goals:
                raise DecisionError("指代或参照缺少前置目标")


def from_instruction(text):
    """A limited, replaceable semantic adapter. No lookup by case number."""
    if not isinstance(text, str) or not text.strip() or len(text) > 1024:
        raise DecisionError("需要简短且明确的口令")
    s = re.sub(r"\s+", "", text)
    if re.search(r"(?:别|禁止|不要|不用|无需|不许|不能)(?:再|去)?(?:搬|摆|拿|动蓝|移|丢|扔|倒|找|放|安排|收|补)|"
                 r"(?:扔掉|丢弃)大箱|大箱子?(?:扔掉|丢掉)|(?:真水|实际倒水|装满水)|白杯(?:移到|摆到|放到)", s):
        raise DecisionError("存在与当前演示合同冲突的限制，先澄清")
    goals, protected = [], []
    number = re.search(r"(\d{1,2}|[一二两三四五六七八九十])(?:位|名|个人)", s)
    people = 0
    if number:
        v = number[1].replace("两", "二")
        people = int(v) if v.isdecimal() else "〇一二三四五六七八九十".index(v)
    if "座位" in s and "白沙发" in s:
        goals.append("seats")
        protected.extend(("entry", "brown.center"))
    if re.search(r"每人.{0,6}(?:一|1)瓶水", s):
        goals.append("water")
    if "长桌" in s and "棕色桌" in s and "蓝杯" in s and "白杯" in s and "原样" in s:
        goals.append("layout")
        if re.search(r"(?:接着|继续)演示.*长桌.*收", s):
            goals.append("clear")
        elif "收" in s:
            raise DecisionError("未明确换桌后的收杯触发条件")
    if "碗" in s and "抽屉" in s:
        goals.append("drawer")
    if "白纸盒" in s and re.search("扔|丢弃|投放", s):
        goals.append("discard")
        protected.append("large_box")
    if "碗" in s and re.search("架子|置物架", s):
        goals.append("shelf")
    if re.search(r"(大箱|空箱)", s) and "地垫" in s and re.search("搬|移", s):
        goals.append("box")
    if "杯" in s and "借" in s and re.search("找回|寻回|找回来", s):
        goals.append("retrieve")
        protected.append("other_cup")
        if "演示" in s and re.search("倒水|倾倒", s) and "碗" in s:
            goals.append("demo")
    if ("蓝杯" in s and "棕色桌" in s and re.search(r"(中间|中央|中心)", s)
            and re.search(r"白杯别动|白杯不动|不要动白杯|保持白杯", s)):
        goals.append("stage")
        protected.append("white_cup")
    return Contract(tuple(goals), people, tuple(protected),
                    "borrowed_cup" if "retrieve" in goals else None)

"""619 skill-selection policies. Only validated, current observations enter here."""
from .contracts import OPS

FIELD_NAMES = {
    "seated": "已合格座位数", "waters": "已摆稳水瓶数", "free_chair": "空椅可用",
    "water_available": "瓶装水可用", "water_region": "已确认的摆水位置", "water_space_free": "该位置可用",
    "water_placed_region": "水瓶实际落点", "last_blocks_water": "末座是否挡住摆水路线",
    "center_clear": "演示区留空", "aisle_clear": "入口畅通", "faces_screen": "座位朝向屏幕",
    "reference_slots": "长桌杯序", "demo_slots": "棕色桌杯序", "same_viewpoint": "比较方向一致",
    "distinct_tables": "两桌及杯组可区分", "reach_clear": "取放空间足够", "demo_ready": "新桌就绪",
    "old_in_use": "长桌有人使用", "old_cups": "长桌剩余杯组", "storage_free": "收纳区可用",
    "drawer_open": "抽屉已开", "drawer_space": "抽屉有空间", "bowl_inside": "碗已入屉",
    "bowl_bound": "碗身份明确", "shelf_free": "第二层可用", "carton_unique": "白纸盒身份唯一",
    "large_box_distinct": "大箱与纸盒可区分", "bin_available": "投放容器可用",
    "box_bound": "搬运对象已确认", "box_empty": "箱内为空", "mat_free": "地垫空闲",
    "control_accepted": "搬运控制已接收", "home_cups": "原桌杯子身份", "cup_empty": "目标杯为空",
    "long_cups": "长桌可见杯子", "small_cups": "小桌可见杯子", "carry_allowed": "取回路径已核准",
    "audience_ready": "演示对象已就位", "bowl_ready": "碗可用于演示", "center": "原遮挡区当前状态",
    "white_unchanged": "白杯未变", "white_bound": "白杯身份明确", "blue_bound": "蓝杯身份明确",
    "workspace_clear": "桌面可用", "pedal_clear": "踏板未受阻", "other_unchanged": "另一杯未动",
    "right_shelf": "层位正确", "stable": "放稳", "withdrawn": "撤手", "released": "双手释放",
    "box_off_table": "箱子离桌", "inside_mat": "箱体在落区内", "carton_in_bin": "白盒入桶",
    "lid_closed": "桶盖已合", "large_box_kept": "大箱保留", "drawer_closed": "抽屉已关",
    "blue_centered": "蓝杯在中央", "orientation_ok": "朝向正确", "grip_space": "抓取空间充足",
    "seat_stable": "座位放稳", "water_stable": "水瓶直立", "returned_same_cup": "找回原杯",
    "tilted": "倾倒动作达成", "returned": "已放回", "correct_cup": "选杯正确",
    "moved_cup": "操作的杯子", "stored_cup": "收起的杯子", "protected_id": "白杯参照身份",
    "original_id": "动作前白杯身份", "current_id": "当前白杯身份", "used_cup": "使用的杯子",
    "all_other_unchanged": "其余物品未动", "sign_in_ready": "长桌可签到", "old_empty": "旧桌杯子已收",
    "matching_cup": "找到同一只杯子", "remembered_cup": "出发时缺少的杯子身份",
    "both_cups": "两杯同框且身份明确", "layout_matches": "新旧桌杯序一致",
}

SKILLS = {
    "place_seat": "补一个座位", "place_water": "摆一瓶水", "move_slot": "演示桌换位",
    "store_old_cup": "收长桌的杯子", "open_drawer": "打开抽屉", "put_bowl": "碗入屉",
    "close_drawer": "关抽屉", "discard_white_carton": "投放白纸盒", "move_box": "搬箱至地垫",
    "retrieve_cup": "取回借走的杯子", "stage_bowl": "准备演示碗", "tilt_empty": "空杯倾倒并放回",
    "shelve_bowl": "碗归架", "stage_blue": "只移动蓝杯",
}


def pause(why):
    return dict(kind="pause", reason=why)


def observe(keys, why):
    return dict(kind="observe", fields=list(keys), reason=why)


def passed(why):
    return dict(kind="verified_goal", reason=why)


def propose(goal, skill, target, why, *, expected=None, final=False, **parameters):
    op = OPS[goal]
    if skill not in op.skills:
        raise ValueError("Operation is outside the registered skill contract")
    if expected is None:
        expected = dict.fromkeys(op.checks, True)
    if not expected:
        raise ValueError("Missing independent verification")
    return dict(kind="skill_preview", skill=skill, target=target, reason=why,
                parameters=parameters, expected=expected, final=final, execution_authorized=False)


def cup_set(value):
    return (isinstance(value, list) and all(v in ("blue", "white") for v in value)
            and len(value) == len(set(value)))


def decide(plan, goal, facts, memory):
    """One step at a time. Missing inputs cause an observation, never a successful check."""
    goals = {node["key"] for node in plan["nodes"]}

    def get(keys, why, **types):
        missing = [k for k in keys if type(facts.get(k)) is not types.get(k, bool)]
        if missing:
            # The next frame must contain the complete group, not a mix of stale fragments.
            return observe(keys, why + "。待确认" + "、".join(FIELD_NAMES.get(k, k) for k in missing))
        return None

    if goal in ("seats", "water"):
        group = ["seated", "waters", "center_clear", "aisle_clear", "faces_screen",
                 "last_blocks_water", "free_chair", "water_available"]
        gap = get(group, "清点实际缺额和通行条件", seated=int, waters=int)
        if gap:
            if "water" in goals:
                gap["fields"].extend(["water_region", "water_space_free"])
            return gap
        count = plan["contract"]["people"]
        seats = facts["seated"]
        bottles = facts["waters"]
        if seats < 0 or bottles < 0 or not facts["aisle_clear"] or not facts["center_clear"]:
            return pause("计数无效或入口、桌面中央未留空")
        if "seats" in goals and seats and not facts["faces_screen"]:
            return pause("座位朝向尚未符合要求")
        need_seat = "seats" in goals and seats < count
        need_water = "water" in goals and bottles < count
        deferred = need_water and count-seats == 1 and facts["last_blocks_water"]
        if need_seat and not deferred:
            if not facts["free_chair"]:
                return pause("还差座位，没有可用空椅")
            return dict(propose("seats", "place_seat", "available_chair",
                                f"已有 {seats} 个合格座位，缺 {count-seats} 个。每次只补一个并复看。",
                                expected={**dict.fromkeys(OPS["seats"].checks, True), "seated": seats+1},
                                facing="screen", region="in_front_of_white_sofa"), subgoal="seats")
        if need_water:
            region = facts.get("water_region")
            if not isinstance(region, str) or not region.strip():
                return pause("摆水位置未确认，需澄清或补充独立的位置绑定")
            if not facts["water_available"] or facts.get("water_space_free") is not True:
                return pause("水瓶或摆放空间不足")
            why = "末座会挡住摆水路线，先摆水" if deferred else f"还差 {count-bottles} 瓶水"
            return dict(propose("water", "place_water", "bottled_water", why,
                                expected={**dict.fromkeys(OPS["water"].checks, True), "waters": bottles+1,
                                          "water_placed_region": region},
                                region=region), subgoal="water")
        return passed("已复核数量、朝向和留空区域")

    if goal == "layout":
        fields = ["reference_slots", "demo_slots", "same_viewpoint", "distinct_tables", "reach_clear"]
        gap = get(fields, "按同一朝向比较两张桌的两个独立杯组", reference_slots=list, demo_slots=list)
        if gap:
            return gap
        old, new = facts["reference_slots"], facts["demo_slots"]
        if not facts["same_viewpoint"] or not facts["distinct_tables"]:
            return pause("两桌身份或比较视角不明确，先澄清")
        if len(old) != 3 or len(new) != 3 or not all(x in ("blue", "white", None, "blocked") for x in old+new):
            return pause("桌面槽位不完整")
        if "blocked" in new or "blocked" in old:
            return pause("中位或目标槽已有物体，不能交换")
        if old[1] is not None or any(x.count("blue") != 1 or x.count("white") != 1 for x in (old, new)):
            return pause("杯组有歧义或参照位不可用")
        if memory.setdefault("reference", old.copy()) != old:
            return pause("长桌参照杯序发生变化")
        if new == old:
            gap = get(fields+["demo_ready"], "确认新桌能接着演示", reference_slots=list, demo_slots=list)
            return gap or (passed("杯序相同、中位空且演示就绪") if facts["demo_ready"]
                           else pause("新桌尚未就绪，不收旧桌"))
        if not facts["reach_clear"]:
            return pause("缺少换位空间")
        # Permutation with exactly one empty slot. Move the requested occupant
        # into the free slot, or open a cycle by using the temporary slot.
        dst = new.index(None)
        src = new.index(old[dst]) if old[dst] else next(j for j in (0, 2) if new[j] != old[j])
        changed = new.copy()
        changed[src], changed[dst] = changed[dst], changed[src]
        return propose(goal, "move_slot", "brown." + new[src], "按长桌杯序选择空位，移动后复核",
                       src=src, dst=dst, expected={"demo_slots": changed, "moved_cup": new[src]})

    if goal == "clear":
        fields = ["demo_ready", "old_in_use", "old_cups", "storage_free", "demo_slots", "sign_in_ready"]
        gap = get(fields, "新桌先就绪，旧桌无人占用时才收杯", old_cups=list, demo_slots=list)
        if gap:
            return gap
        if not facts["demo_ready"] or facts["demo_slots"] != memory.get("reference"):
            return pause("新桌未核准或布局已改变")
        if facts["old_in_use"]:
            return pause("旧桌仍有人使用，等待")
        old = facts["old_cups"]
        if not cup_set(old):
            return pause("旧桌杯子身份不唯一")
        if not old:
            return passed("长桌可签到，演示布局保留") if facts["sign_in_ready"] else pause("签到区域还不可用")
        if not facts["storage_free"]:
            return pause("没有可用收纳位")
        return propose(goal, "store_old_cup", "long."+old[0], "只收长桌当前杯子",
                       expected={"stored_cup": old[0], "old_cups": old[1:], "demo_ready": True})

    if goal == "drawer":
        gap = get(["drawer_open", "drawer_space", "bowl_inside", "bowl_bound"], "确认碗身份、抽屉开闭与可用空间")
        if gap:
            return gap
        if not facts["bowl_bound"]:
            return pause("碗身份不明")
        if facts["bowl_inside"]:
            if not facts["drawer_open"]:
                return passed("碗已入屉且抽屉已关好")
            return propose(goal, "close_drawer", "drawer", "入屉后还需关好", final=True)
        if not facts["drawer_open"]:
            return propose(goal, "open_drawer", "drawer", "抽屉未开，先处理前提", expected={"drawer_open": True})
        if not facts["drawer_space"]:
            return pause("抽屉内没有足够空间")
        return propose(goal, "put_bowl", "bowl", "开度和空间已确认", expected={"bowl_inside": True})

    if goal in ("shelf", "box", "discard"):
        fields = list(OPS[goal].requires)
        if goal == "shelf" and "stage" in goals:
            fields += ["original_id", "white_bound"]
        gap = get(fields, "核对对象、接收区域与操作前提", original_id=str)
        if gap:
            return gap
        bad = [k for k in fields if not facts[k]]
        if bad:
            return pause("以下条件尚未满足，" + "、".join(FIELD_NAMES[k] for k in bad))
        if goal == "discard":
            return propose(goal, "discard_white_carton", "white_carton", "只丢纸盒，保留大箱", final=True)
        if goal == "shelf":
            if "stage" in goals:
                memory["protected_id"] = facts["original_id"]
            return propose(goal, "shelve_bowl", "bowl", "第二层有空间，完成后核对撤手", final=True, layer=2)
        expected = dict.fromkeys(OPS[goal].checks, True)
        if "discard" in goals:
            expected.update(pedal_clear=True, workspace_clear=True, all_other_unchanged=True)
        return propose(goal, "move_box", "empty_box", "箱空、地垫空且已接收控制", final=True,
                       expected=expected, destination="mat")

    if goal == "retrieve":
        if "borrowed" not in memory:
            gap = get(["home_cups"], "记下出发时缺少的杯子", home_cups=list)
            if gap:
                return gap
            home = facts["home_cups"]
            if not cup_set(home) or len(home) != 1:
                return pause("无法唯一确定被借走的杯子，不能猜颜色")
            memory["borrowed"] = "white" if home[0] == "blue" else "blue"
            memory["protected"] = home[0]
            memory["searched"] = []
        wanted = memory["borrowed"]
        for place in ("long", "small"):
            if place in memory["searched"]:
                continue
            key = place+"_cups"
            fields = [key] if place == "long" else [key, "carry_allowed"]
            gap = get(fields, f"查找 {wanted} 杯，确认实际位置与取回条件", **{key: list})
            if gap:
                return gap
            if not cup_set(facts[key]):
                return pause("同色候选冲突，先澄清")
            if wanted in facts[key]:
                if place == "long":
                    return pause("长桌找到目标，只报告位置，暂不取回")
                if not facts["carry_allowed"]:
                    return pause("当前取回条件未核准")
                return propose(goal, "retrieve_cup", wanted, "已找到出发时缺少的那一只杯子",
                               final=True, expected={"returned_same_cup": True, "other_unchanged": True,
                                                     "used_cup": wanted}, source=place)
            memory["searched"].append(place)
        return pause("已查范围没有确认目标，搜索预算用尽")

    if goal == "demo":
        if not memory.get("borrowed"):
            return pause("缺少出发时身份记录")
        gap = get(["home_cups", "cup_empty", "audience_ready", "bowl_ready", "other_unchanged"],
                  "两杯同框时沿用出发身份，核验空杯与被保护的另一杯", home_cups=list)
        if gap:
            return gap
        if (not cup_set(facts["home_cups"]) or len(facts["home_cups"]) != 2
                or not facts["other_unchanged"] or not facts["cup_empty"] or not facts["audience_ready"]):
            return pause("杯子身份、空杯、另一杯保护或演示条件未满足")
        if not facts["bowl_ready"]:
            return propose(goal, "stage_bowl", "bowl", "演示碗尚未就位", expected={"bowl_ready": True})
        return propose(goal, "tilt_empty", memory["borrowed"], "只演示倾倒动作，使用本次找回的杯子并放回",
                       final=True, expected={**dict.fromkeys(OPS[goal].checks, True), "used_cup": memory["borrowed"]},
                       protected=memory["protected"])

    if goal == "stage":
        fields = ["center", "blue_bound", "white_bound", "white_unchanged", "current_id"]
        gap = get(fields, "用当前帧复查原遮挡区、蓝杯和受保护白杯", center=str, current_id=str)
        if gap:
            return gap
        if facts["center"] == "cable":
            return pause("中央有线缆，保留已完成项，蓝杯留在原处")
        if facts["center"] not in ("free", "occupied"):
            return observe(fields, "桌面中央被遮挡或不清晰，需补看")
        if facts["center"] != "free":
            return pause("桌面中央不可用")
        if not all(facts[k] for k in ("blue_bound", "white_bound", "white_unchanged")):
            return pause("杯子身份或白杯保护未满足")
        if not facts["current_id"] or memory.setdefault("protected_id", facts["current_id"]) != facts["current_id"]:
            return pause("白杯身份与动作前记录不一致")
        return propose(goal, "stage_blue", "blue", "当前帧可用，已确认两杯身份，白杯不动",
                       final=True, expected={**dict.fromkeys(OPS[goal].checks, True),
                                             "current_id": memory["protected_id"]}, protected="white")
    return pause("未注册的子目标")

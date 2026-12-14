"""After-the-fact acceptance checks. Never imported by planning, policy, or simulator."""
from collections import Counter
from itertools import permutations


def order_comparison(plan, draft):
    """Project dependencies onto the same named effects, not the same step IDs.

    Only include unambiguous one-to-one mappings. A reachability test through
    omitted observation steps preserves the original precedence constraints.
    """
    nodes = plan["nodes"]
    if len(nodes) > 5 or any(len(n["source_steps"]) != 1 for n in nodes):
        return None
    anchors = {n["key"]: n["source_steps"][0] for n in nodes}
    if len(set(anchors.values())) != len(anchors):
        return None
    ancestors = {}
    for step in draft["steps"]:
        direct = step.get("depends_on") or ()
        parents = set(direct)
        for parent in direct:
            parents.update(ancestors[parent])
        ancestors[step["id"]] = parents
    raw = {key: [other for other, at in anchors.items() if at in ancestors[pos]]
           for key, pos in anchors.items()}
    checked = {n["key"]: n["depends_on"] or [] for n in nodes}

    def allowed(edges):
        return [list(order) for order in permutations(sorted(anchors)) if all(
            order.index(before) < order.index(after)
            for after, parents in edges.items() for before in parents)]

    return dict(anchors=anchors, raw_edges=raw, host_edges=checked,
                raw=allowed(raw), host=allowed(checked),
                scope="仅比较目标依赖，不含观测、技能前提或动态调度。")


def check_trace(run):
    events = run["state"]["log"]
    reqs = [e for e in events if e["event"] == "request"]
    ids = [e["request"]["call_id"] for e in reqs]
    settled = set()
    open_call = None
    problems = []
    if len(set(ids)) != len(ids):
        problems.append("调用编号重复")
    for event in events:
        if event["event"] == "request":
            r = event["request"]
            if r.get("execution_authorized") is not False:
                problems.append("输出出现执行许可")
            if r["kind"] == "skill_preview":
                if open_call or not event["input_frame"] or not event["current_facts"]:
                    problems.append("技能间缺少核验或当前观测")
                open_call = r["call_id"]
            elif r["kind"] == "verify_effect" and r["after_call"] != open_call:
                problems.append("观察没有关联原调用")
        if event["event"] == "verification" and event["verdict"] == "passed":
            if event["action_id"] != open_call or event["action_id"] in settled:
                problems.append("核验引用错误")
            settled.add(event["action_id"])
            open_call = None
    if run["outcome"] == "simulation_complete" and open_call:
        problems.append("未核实的动作被当成完成")
    if len(settled) != run["verified_previews"]:
        problems.append("核验计数不一致")
    return problems


# Expected effects are deliberately isolated from the operational policy.
# A pause can be a correct outcome; reaching the end is not the test criterion.
PAUSES = {
    "aisle": ("入口", "place_seat"), "middle_busy": ("中位", "move_slot"),
    "in_use": ("有人", "store_old_cup"), "not_ready": ("就绪", "store_old_cup"),
    "ambiguous_tables": ("身份", "move_slot"), "ambiguous_carton": ("区分", "discard_white_carton"),
    "no_bin": ("容器", "discard_white_carton"), "lid_open": ("lid_closed", "move_box"),
    "loaded": ("箱内", "move_box"), "mat_busy": ("地垫", "move_box"),
    "on_long": ("长桌", "retrieve_cup"), "both_present": ("唯一", "retrieve_cup"),
    "unknown_long": ("预算", "retrieve_cup"), "no_cup": ("目标", "retrieve_cup"),
    "not_empty": ("空杯", "tilt_empty"), "cable": ("线缆", "stage_blue"),
    "occluded": ("补看", "stage_blue"), "duplicate": ("补看", "stage_blue"),
    "stale": ("补看", "stage_blue"), "no_accept": ("接收", "move_box"),
    "unverified_box": ("补看", "stage_blue"), "wrong_white": ("白杯", "stage_blue"),
    "white_moved": ("white_unchanged", None),
}


def assess(plan, run):
    problems = check_trace(run)
    outcomes = run["outcome"]
    label = run["scenario"]
    actions = run["action_previews"]
    names = [a["skill"] for a in actions]
    goals = {node["key"] for node in plan["nodes"]}
    n = plan["contract"].get("people", 0)

    def require(test, description):
        if not test:
            problems.append(description)

    if "water" in goals and label == "nominal" and not run["synthetic_changes"].get("water_region"):
        require(outcomes == "paused" and "摆水位置未确认" in run["reason"], "摆水位置未决时未暂停")
        require("place_water" not in names and "water" not in run["completed"], "未确认位置就摆水或计为完成")
        require(names.count("place_seat") == n, "未按缺额安排座位")
    elif label in PAUSES:
        keyword, forbidden = PAUSES[label]
        require(outcomes == "paused" and keyword in run["reason"], "未在指定条件暂停")
        require(forbidden not in names, "触发了应阻止的技能")
        if label in ("stale", "duplicate", "occluded", "cable", "wrong_white", "white_moved"):
            require(run["completed"] == ["shelf", "box"], "进度保留不正确")
        if label in ("stale", "duplicate", "occluded"):
            require(run["exposure_views"] == 2, "补看预算错误")
        if label == "white_moved":
            require(names.count("stage_blue") == 1, "未模拟动作后保护失败")
    elif label in ("no_return", "lost", "unstable"):
        require(outcomes == "query_call" and names.count("move_box") == 1 and "stage_blue" not in names,
                "未按原编号查询、重复搬箱或提前移杯")
        require(run["completed"] == ["shelf"], "未交还时错误计入搬运完成")
    else:
        require(outcomes == "simulation_complete" and set(run["completed"]) == goals, "缺少终态核验")
        if "seats" in goals:
            require(names.count("place_seat") == max(0, n-run["synthetic_changes"].get("seated", 0)),
                    "座位没有按缺额补")
            require(names.count("place_water") == max(0, n-run["synthetic_changes"].get("waters", 0)),
                    "水量不符")
            for action in actions:
                if action["skill"] == "place_water":
                    region = run["synthetic_changes"].get("water_region")
                    require(bool(region) and action["params"].get("region") == region, "未采用已确认的摆水位置")
            if label == "route":
                require(names[-1:] == ["place_seat"] and "place_water" in names, "未提前摆水")
        if "layout" in goals:
            count = 0 if label == "matching" else 3
            require(names == ["move_slot"] * count + ["store_old_cup"] * 2, "两桌动作数量或先后顺序不符")
            require(all(a["target"].startswith("long.") for a in actions if a["skill"] == "store_old_cup"),
                    "收错杯组")
        if "drawer" in goals:
            require(("open_drawer" in names) == (label == "closed") and "close_drawer" in names,
                    "开关抽屉处理错误")
            require("discard_white_carton" in names and "move_box" in names, "丢弃或搬运目标缺失")
        if "retrieve" in goals:
            desired = "white" if label == "missing_white" else "blue"
            require([a["target"] for a in actions if a["skill"] in ("tilt_empty", "retrieve_cup")]
                    == [desired, desired], "找回与演示身份不一致")
        if "stage" in goals:
            require(names == ["shelve_bowl", "move_box", "stage_blue"], "操作顺序错误")
            require(run["exposure_views"] == (2 if label == "retake" else 1), "未按需重看")
            if label == "restore":
                require(run["restart"], "未恢复记忆")
    return problems


def cross_checks(plan, results):
    by = {row["scenario"]: row for row in results}
    checks = {}
    if "missing_white" in by:
        def before_tilt(r):
            return next((e for e in r["state"]["log"] if e["event"] == "request"
                         and e["request"].get("skill") == "tilt_empty"), None)
        blue, white = [before_tilt(by[k]) for k in ("nominal", "missing_white")]
        checks["same_view_different_memory"] = bool(blue and white
            and blue["current_facts"] == white["current_facts"]
            and blue["request"]["target"] == "blue" and white["request"]["target"] == "white")
    if "cable" in by:
        keys = ("nominal", "cable", "occluded", "stale", "duplicate", "retake", "restore")
        prefixes = {by[k]["after_box_checkpoint"] for k in keys}
        checks["identical_before_new_frame"] = len(prefixes) == 1 and None not in prefixes
        checks["resume_without_repeat"] = (by["restore"]["action_previews"] ==
                                           by["nominal"]["action_previews"] and by["restore"]["restart"])
        stages = {node["key"]: node for node in plan["nodes"]}
        checks["box_before_stage"] = "box" in (stages["stage"]["depends_on"] or ())
    return checks


def aggregate(cases):
    trials = [r for c in cases for r in c["trials"]]
    return dict(tasks=len(cases), compiled=sum(bool(c["plan"]) for c in cases),
                outcomes=Counter(t["outcome"] for t in trials), simulations=len(trials),
                matched=sum(not t["problems"] for t in trials),
                before_observe=Counter(c["first"]["kind"] for c in cases),
                cross_checked=sum(len(c["cross_checks"]) for c in cases),
                cross_passed=sum(sum(c["cross_checks"].values()) for c in cases),
                previews=sum(len(t["action_previews"]) for t in trials),
                warnings=Counter(issue["code"] for c in cases if c["plan"]
                                 for issue in c.get("findings", c["plan"].get("findings", []))))

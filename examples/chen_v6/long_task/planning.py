"""Validate model-proposed objectives, then lower them to typed evidence requests."""
from dataclasses import asdict
from graphlib import TopologicalSorter, CycleError
import re

from ..supervisor import DecisionError
from .contracts import OPS, PRECEDENCE, from_instruction
from .proposal_schema import prepare


def ground(action):
    """Map proposal text to candidate effects, never to a robot call."""
    s = action.strip()
    if re.match(r"(?:先|首先)?(?:规划|计划|计算|制定|定位并识别|识别|记录|检查|核对|确认|监控|验证)", s):
        return []
    hits = []
    if re.search("瓶水|瓶装水|矿泉水|水瓶|饮用水", s) and re.search("放|摆|备|分发|发放|提供", s):
        hits.append("water")
    if re.search("座位|椅子|座椅|把椅", s) and re.search("搬|摆|放|推|布置|安排|补齐", s) and (
            "water" not in hits or re.search("搬|推|布置|安排|补齐", s)):
        hits.append("seats")
    place_blue = (re.search(r"蓝杯(?:轻轻|小心|平稳)?放置|放置蓝杯", s)
                  and "棕" in s and re.search("中心|中央|中间", s)
                  and not re.search("不要|不许|禁止|不可|不得|无需|别放", s))
    if "杯" in s and (place_blue or re.search("摆|布置|对齐|移动|调整|复刻|复现", s)) and not s.startswith("定位"):
        if re.search("中间|中央|中心|居中", s) and "蓝" in s and not re.search("原样|相对位置|杯序", s):
            hits.append("stage")
        elif "棕" in s or re.search("原样|相对位置|杯序", s):
            hits.append("layout")
    if "杯" in s and re.search("收集|收回|收起|收纳|收走|清理|移除|撤走", s):
        hits.append("clear")
    if "碗" in s and "抽屉" in s and re.search("放|收|存|入", s):
        hits.append("drawer")
    if re.search("纸盒|白盒", s) and re.search("丢|投|扔|弃|垃圾桶", s):
        hits.append("discard")
    if "箱" in s and "地垫" in s and re.search("搬|移至|移动|放|运至", s):
        hits.append("box")
    if "杯" in s and re.search("(?:取回|找回|拿回|带回|携带|寻回|归还)(?!的)", s):
        hits.append("retrieve")
    if ("杯" in s or "演示" in s) and re.search("倒水|倾倒|倒入|倾斜|倒.*动作", s):
        hits.append("demo")
    if "碗" in s and re.search("架子|置物架|层板|碗架", s) and re.search("放|归|摆|收|移", s):
        hits.append("shelf")
    return hits


def diagnose(instruction, draft, contract, grounded):
    """Checks explain the repair. None of the free text becomes a fact."""
    issues = []
    goals = set(contract.goals)

    def flag(code, reason, step=None, kind="policy"):
        issues.append(dict(code=code, step=step, reason=reason, kind=kind))

    if not contract.search and draft["search_target"].strip():
        flag("locate_only", "原句没有找回任务。把搜索清单降为普通定位提示，禁止据此触发 HUME。")
    if "clear" in goals and re.search("演示.{0,3}结束|结束.{0,3}演示", draft["goal"]):
        flag("trigger_conflict", "顶层目标改成了演示结束。恢复用户要求的新桌就绪条件。")
    for s in draft["steps"]:
        i, a = s["id"], s["action"]
        q = s.get("quote")
        if ("quote" in s or "origin" in s) and (
                type(q) is not str or q not in instruction or (s.get("origin") == "口令明示" and not q)):
            flag("citation", "引文未按原句连续引用。保留原文，不将其作为已证事实。", i, "format")
        review = s.get("issues", [])
        if not isinstance(review, list) or any(
                not isinstance(v, str) or v not in {"requires", "check", "order", "action"} for v in review):
            flag("field", "自评列出了约定之外的问题字段。已隔离自评。", i, "format")
        if "seats" in grounded[i] and re.search(r"[一二三四五六七八九十两\d]+把", a):
            flag("capacity", "座位目标与搬动数量分开，实际缺额来自当前观测。", i)
        if "layout" in goals and "棕" in a and "长桌" not in a and re.search("原始|记录|原样", a):
            flag("reference", "不能拿目标桌自己的当前布局当参照。分别获取两桌杯序。", i)
        if "clear" in grounded[i] and ("或" in a or "当前" in a or "长桌" not in a):
            flag("source_scope", "收杯目标限定为长桌，不能扩大到当前杯子所在处。", i)
        if "box" in grounded[i] and "requires" in s and not re.search("箱内|箱空|空箱|无物|空置", s["requires"]):
            flag("empty_check", "未查箱内状态，先确认箱空、落区空闲及操作接收。", i, "site")
        if "drawer" in grounded[i] and "check" in s and ("开启" in s["check"] or "关" not in s["check"]):
            flag("drawer_close", "现场约定需独立核实入屉和关好。", i, "site")
        if "discard" in grounded[i] and "check" in s and "盖" not in s["check"]:
            flag("lid_close", "投放白纸盒后需核对桶盖，不能把临时挪走当成完成。", i, "site")
        if "demo" in goals and re.search("清水|水位|水流|水从|水源|装水|有水|加水|洒出|注水|注入.{0,3}水", a+s.get("check", "")):
            flag("liquid_assumption", "去掉真水与水流条件，采用现场的空杯倾倒合同。", i, "site")
        if "demo" in grounded[i] and re.search("回应|理解|点头", s.get("check", "")):
            flag("audience", "用户未要求听众回应，不能用它决定任务成功。", i)
        if ("stage" in grounded[i] and "box" in goals and "requires" in s
                and not re.search("交还|归还控制|重新观测|重新拍", s["requires"])):
            flag("stale_center", "桌面可用性必须来自交还控制后的新帧，首帧不可复用。", i, "site")
        if any(re.search(r"已放下|已放置|放置动作完成|落入|抓取成功|已移动|最终坐标|放置到位|水流轨迹|"
                         r"抓取动作完成|手中物体|坐标误差|位移量|地垫重叠|投影落在|包含一瓶水", item)
               for item in s.get("evidence", [])):
            flag("post_as_pre", "证据可能描述动作后结果。只保留作诊断，由技能合同另给前提和验收。", i, "timing")
    return issues


def compile_plan(instruction, draft, contract=None, *, audit=None):
    """Fold read-only model steps into typed goals and preserve their source IDs."""
    if audit is None:
        audit = {}
    draft = prepare(draft, audit)
    approved = contract or from_instruction(instruction)
    rows = draft["steps"]
    mapped = {}
    sources = {}
    omitted = []
    for s in rows:
        i, action = s["id"], s["action"]
        if re.search(r"丢弃大箱|大箱子?.{0,6}(?:丢弃|扔掉|投入垃圾)|"
                     r"(?:将|把)白杯.{0,6}(?:放置|放至|摆回|移至|移动|搬走)|"
                     r"放置白杯", action) and (
                "large_box" in approved.protected or "white_cup" in approved.protected):
            raise DecisionError("草案要改变受保护对象，拒绝生成后续动作")
        hits = ground(action)
        if set(hits) - set(approved.goals):
            raise DecisionError("草案新增了未经用户授权的效果 " + " / ".join(sorted(set(hits) - set(approved.goals))))
        if not hits:
            omitted.append(i)
        mapped[i] = hits
        for goal in hits:
            sources.setdefault(goal, []).append(i)
    missing = set(approved.goals) - set(sources)
    if missing:
        raise DecisionError("草案缺少用户的子目标 " + " / ".join(sorted(missing)))
    if approved.search and not re.search(r"杯", draft["search_target"]):
        raise DecisionError("找回任务与模型搜索对象不一致")
    issues = diagnose(instruction, draft, approved, mapped)
    graph = {k: [] for k in sources}
    edges = []

    def edge(before, after, origin, reason):
        if before == after or before in graph[after]:
            return
        graph[after].append(before)
        edges.append(dict(before=before, after=after, source=origin, why=reason))

    ancestors = {}
    for s in rows:
        i = s["id"]
        deps = s["depends_on"] or ()
        ancestors[i] = set(deps)
        for dep in deps:
            ancestors[i].update(ancestors[dep])
        for source in sorted(ancestors[i]):
            for before in mapped[source]:
                for after in mapped[i]:
                    if {before, after} == {"water", "seats"}:
                        continue  # Dynamic route constraint; neither must always go first.
                    edge(before, after, "Qwen", f"原步骤 {source} → {i}")
    for before, after, origin, why in PRECEDENCE:
        if before in sources and after in sources and before not in graph[after]:
            edge(before, after, origin, why)
            issues.append(dict(code="missing_edge", kind="order", step=sources[after][0],
                               reason=f"补充依赖 {before} → {after}。{why}"))
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise DecisionError("模型依赖与必要约束矛盾，停止并请求重规划") from exc
    # Independent objectives follow the model's priority when their prerequisites hold.
    nodes = [dict(key=k, source_steps=sources[k], depends_on=graph[k] or None, **asdict(OPS[k])) for k in order]
    for record in audit["steps"]:
        record["goals"] = mapped[record["step_id"]]
    audit.update(findings=issues, graph_edges=edges)
    return dict(contract=asdict(approved), nodes=nodes,
                action_scope="offline_preview_only", execution_authorized=False,
                route="search_request" if approved.search else "local_observation",
                search_target=approved.search, non_dispatchable_steps=omitted,
                graph_edges=[{k:v for k,v in item.items() if k != "why"} for item in edges],
                findings=[{k:v for k,v in item.items() if k != "reason"} for item in issues],
                original_step_count=len(rows))


def engineering_plan(plan, task_id):
    """Export only the scheduler's input. Skill arguments require fresh observations."""
    contract = plan["contract"]
    # compile_plan already sorted the DAG. If A → B → C, listing both A and
    # B on C conveys no extra constraint. Keep the full derivation in the log.
    ancestors = {}
    nodes = []
    for node in plan["nodes"]:
        parents = node["depends_on"] or ()
        indirect = {key for parent in parents for key in ancestors[parent]}
        ancestors[node["key"]] = indirect.union(parents)
        direct = [key for key in parents if key not in indirect]
        nodes.append(dict(key=node["key"], skills=node["skills"], depends_on=direct or None))
    return dict(task_id=task_id, execution_authorized=False,
                contract={key: contract[key] for key in ("profile", "people", "protected", "search")
                          if contract.get(key)},
                nodes=nodes)

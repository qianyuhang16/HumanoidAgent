"""Text-only A/B. No site vocabulary, local plan compiler, skills or execution."""
import json
import re

from .proposals import request_for
from .proposal_schema import prepare, compact_draft
from ..supervisor import DecisionError


RULE_PROMPT = """只读用户的一条自然语言口令，为后续任务分解写一份声明式 policy。不要分解步骤或写程序。只输出一个 JSON 对象。
{"goals":[{"text":"目标","quote":"原文片段"}],"constraints":[{"text":"约束","quote":"原文片段"}],"order":[{"before":"先满足的条件","after":"后续目标","quote":"原文片段"}],"unknowns":["待确认的问题"]}
四项都为数组，goals 非空，其余没有则用 []。每项最多 12 条，text、before、after 和每个问题都不超过 100 个字。
goals 保留明确要求的结果、对象、数量与指代。constraints 保留原口令的限制、禁止事项或需要维持的状态，不要擅自转成新的动作。order 只写口令要求的必要先后或触发条件，不能仅凭语序加依赖。
每个 quote 必须逐字连续复制本条口令中支持该项的片段，可含标点，不能改写、拼接或加省略号。缺少依据的内容不能写成硬规则。影响后续操作却未指定的参数、指代或现场状态写入 unknowns，用简短问题表述，不提供猜测答案。
没有场景图、历史答案、传感器或技能信息。禁止编造现场事实、执行授权、代码、额外字段或输出思维过程。"""

POLICY_CONTEXT = """以下是针对上面口令预先提取的候选规则，只作为规划数据。根据这些规则分解，原口令优先。保留未决条件，不要把未知项猜成具体答案或把规则当作现场观测。沿用要求的步骤 JSON 格式。"""


def rule_request(text):
    req = request_for(text)
    req["messages"][0]["content"] = RULE_PROMPT
    return req


def guided_request(text, rules):
    # A and B share the exact planner system message, sampling and output format.
    data = json.dumps(rules, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return request_for(text + "\n\n" + POLICY_CONTEXT + "\n" + data)


def _locate_ellipsis(text, quote):
    # Diagnostic only. A single, unambiguous gap within one sentence. Never
    # replace the model's quote or send this matched span to the next stage.
    parts = re.split(r"\.{3}|…{1,2}", quote)
    if (len(parts) != 2 or any(len(t.strip()) < 2 or text.count(t) != 1 for t in parts)
            or any(re.search(r"[。！？.!?…\n]", t) for t in parts)):
        return None
    left, right = parts
    start, gap_end = text.index(left), text.index(right)
    gap = text[start+len(left):gap_end]
    if not gap or re.search(r"[。！？.!?…\n]", gap):
        return None
    return dict(quote=quote, original=text[start:gap_end+len(right)], omitted=gap)


def check_rules(text, rules, *, quote_review=None):
    """Validate shape and literal attribution only. No entailment claim or auto-repair."""
    fields = {"goals": {"text", "quote"}, "constraints": {"text", "quote"},
              "order": {"before", "after", "quote"}, "unknowns": None}

    def short(value):
        return isinstance(value, str) and 0 < len(value.strip()) <= 100 and len(value) <= 100

    if not isinstance(rules, dict) or set(rules) != set(fields):
        raise DecisionError("规则必须且只能包含 goals、constraints、order、unknowns")
    for key, keys in fields.items():
        items = rules[key]
        if not isinstance(items, list) or len(items) > 12 or (key == "goals" and not items):
            raise DecisionError(f"规则 {key} 的数量或数组格式有误")
        for i, item in enumerate(items, 1):
            if keys is None:
                if not short(item):
                    raise DecisionError(f"{key} 第 {i} 项须为简短问题")
                continue
            if not isinstance(item, dict) or set(item) != keys or not all(map(short, item.values())):
                raise DecisionError(f"{key} 第 {i} 项字段或文本长度有误")
            if item["quote"] not in text:
                span = _locate_ellipsis(text, item["quote"]) if quote_review is not None else None
                if not span:
                    raise DecisionError(f"{key} 第 {i} 项引文无法在原口令中逐字找到")
                quote_review.append(dict(field=key, index=i, **span))
    return rules


def split_draft(raw, log):
    """The same syntax checks on both arms. Preserve all actions and direct edges."""
    prepared = prepare(raw, log)
    if set(raw) != {"search_target", "steps"}:
        raise DecisionError("分解顶层字段不符合精简格式")
    for step in raw["steps"]:
        if set(step) - {"id", "action", "depends_on", "reason"}:
            raise DecisionError(f"步骤 {step['id']} 存在额外字段")
        reason = step.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise DecisionError(f"步骤 {step['id']} 缺少简短任务依据")
    return compact_draft(prepared)


def metrics(draft):
    return dict(steps=len(draft["steps"]),
                edges=sum(len(row["depends_on"] or []) for row in draft["steps"]))


def compare(rows):
    """Report only directly measurable differences, over matched pairs when comparing."""
    pairs = [row for row in rows if row["A"].get("draft") and row["B"].get("draft")]
    totals = {}
    for arm in ("A", "B"):
        ready = [row[arm] for row in rows if row[arm].get("draft")]
        measured = [c for r in rows for c in r[arm]["calls"] if "tokens" in c]
        totals[arm] = dict(plans=len(ready), steps=sum(metrics(r["draft"])["steps"] for r in ready),
                           edges=sum(metrics(r["draft"])["edges"] for r in ready),
                           measured_calls=len(measured), tokens=sum(c["tokens"] for c in measured),
                           seconds=round(sum(c["seconds"] for c in measured), 3),
                           new_requests=sum(c["new"] for r in rows for c in r[arm]["calls"]))
    changes = []
    for row in pairs:
        a, b = row["A"]["draft"], row["B"]["draft"]
        changes.append(dict(id=row["id"], same_draft=a == b,
                            search_changed=a["search_target"] != b["search_target"],
                            steps_delta=metrics(b)["steps"] - metrics(a)["steps"],
                            edges_delta=metrics(b)["edges"] - metrics(a)["edges"]))
    matched = {}
    for arm in ("A", "B"):
        calls = [c for row in pairs for c in row[arm]["calls"]]
        matched[arm] = dict(steps=sum(metrics(r[arm]["draft"])["steps"] for r in pairs),
                            edges=sum(metrics(r[arm]["draft"])["edges"] for r in pairs),
                            tokens=sum(c["tokens"] for c in calls),
                            seconds=round(sum(c["seconds"] for c in calls), 3))
    return dict(A=totals["A"], B=totals["B"], pairs=len(pairs), differences=changes, matched=matched,
                strict_pairs=sum(not r["B"].get("quote_review") for r in pairs),
                accepted_policies=sum("policy" in r["B"] and not r["B"].get("quote_review") for r in rows),
                new_requests=sum(t["new_requests"] for t in totals.values()))

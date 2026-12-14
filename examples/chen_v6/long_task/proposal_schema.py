"""Read compact proposals and both paid formats without modifying the receipt."""
from copy import deepcopy

from ..supervisor import DecisionError


_REVIEW = ("verdict", "issues", "fix")
_COMMANDS = {"tool_calls", "execute", "command", "execution_authorized", "verified"}


def _reject_commands(value):
    if isinstance(value, dict):
        if _COMMANDS.intersection(value):
            raise DecisionError("模型草案不能授予执行权限")
        for item in value.values():
            _reject_commands(item)
    elif isinstance(value, list):
        for item in value:
            _reject_commands(item)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _condition(value, step_id, key):
    # Both encodings are present in the original five responses. Used for
    # diagnostics only. The host always supplies the actual checks.
    if _text(value):
        return value
    if isinstance(value, list) and value and all(_text(t) for t in value):
        return "；".join(value)
    raise DecisionError(f"步骤 {step_id} 的 {key} 必须是非空文本或非空文本数组")


def _review(row):
    return {key: deepcopy(row[key]) for key in _REVIEW if key in row}


def _step_log(row):
    """Collect even unmapped steps for postmortems. Never infer a missing verdict."""
    reason = row.get("reason", row.get("why"))
    item = {"step_id": row.get("id"), "action": row.get("action"),
            "reason": reason if _text(reason) else None}
    if "why" in row and "reason" in row and row["why"] != row["reason"]:
        item.update(legacy_why=row["why"], supplied_reason=row["reason"], reason=None, conflict=True)
    review = _review(row)
    if review:
        item["step_review"] = review
    return item


def prepare(draft, audit):
    """Return a private diagnostic copy. Explanations go only to the audit log."""
    if (not isinstance(draft, dict) or not isinstance(draft.get("steps"), list)
            or not 1 <= len(draft["steps"]) <= 40):
        raise DecisionError("没有完整的步骤草案")
    _reject_commands(draft)
    rows = draft["steps"]
    audit["steps"] = [_step_log(s) for s in rows if isinstance(s, dict)]
    task_review = _review(draft)
    if task_review:
        audit["task_review"] = task_review
    if not isinstance(draft.get("search_target"), str):
        raise DecisionError("搜索对象字段无效")
    for key in ("goal", "next"):
        if key in draft and not _text(draft[key]):
            raise DecisionError("无效的 " + key)
    for key in ("roles", "protected", "unknowns"):
        if key in draft and (not isinstance(draft[key], list) or not all(map(_text, draft[key]))):
            raise DecisionError("数组结构异常 " + key)

    steps = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != i:
            raise DecisionError("步骤编号缺失、重复或错序")
        if not _text(row.get("action")):
            raise DecisionError(f"缺少步骤 {i} 的 action")
        deps = row.get("depends_on")
        if deps is None:
            deps = []
        if (not isinstance(deps, list) or not all(type(d) is int and 0 < d < i for d in deps)
                or len(deps) != len(set(deps))):
            raise DecisionError(f"步骤 {i} 存在非法依赖")
        s = dict(id=i, action=row["action"], depends_on=deps.copy() or None)
        for key in ("requires", "check"):
            if key in row:
                s[key] = _condition(row[key], i, key)
        for key in ("evidence", "assumptions"):
            if key in row and (not isinstance(row[key], list) or not all(map(_text, row[key]))):
                raise DecisionError(f"步骤 {i} 的 {key} 必须是文本数组")
        if "if_unmet" in row and not _text(row["if_unmet"]):
            raise DecisionError(f"步骤 {i} 的 if_unmet 无效")
        for key in ("quote", "origin", "evidence", "issues"):
            if key in row:
                s[key] = row[key]
        steps.append(s)
    return dict(steps=steps, search_target=draft["search_target"], goal=draft.get("goal", ""))


def compact_draft(draft):
    """Allowlist the public proposal after validation. No model review or reasons."""
    return dict(search_target=draft["search_target"],
                steps=[dict(id=s["id"], action=s["action"], depends_on=s.get("depends_on") or None)
                       for s in draft["steps"]])

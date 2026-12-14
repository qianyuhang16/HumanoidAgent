"""One fixed geometric test, two ways to propose an edge. No action authority."""
from statistics import median

from . import measurements

DISHES = {"plate", "dish", "tray", "bowl", "saucer", "box", "basket", "cup", "container"}


def is_item(o):
    return o["kind"] == "item" and o["status"] == "candidate"


def is_table(o):
    return o["kind"] == "tabletop" and o["status"] == "candidate"


def eligible_pair(obj, table):
    return (is_item(obj) and is_table(table) and obj["frame"] == table["frame"]
            and obj["id"] != table["id"] and obj["obs"] == f"{obj['frame']}-{obj['id']}"
            and table["obs"] == f"{table['frame']}-{table['id']}")


def coverage(a, b):
    x0, y0, x1, y1 = a
    u0, v0, u1, v1 = b
    area = max(0, min(x1, u1) - max(x0, u0)) * max(0, min(y1, v1) - max(y0, v0))
    return area / max(1, (x1 - x0) * (y1 - y0))


def compare(obj, table):
    """Evaluate both arms on identical samples. Invalid/degraded links are not omissions."""
    if not eligible_pair(obj, table):
        raise ValueError("Expected distinct, same-frame measured item and table")
    ok, reason = measurements.support_check(obj, table)
    explicit = obj["on_id"] == table["id"]
    broken = any("承托关系" in w for w in obj.get("warnings", ()))
    missing = obj["on_id"] is None and not broken
    bottom = obj.get("z_p10_p50_p90_m", [None])[0]
    plane = table.get("plane_z_m")
    gap = round(1000 * (bottom - plane)) if bottom is not None and plane is not None else None
    return dict(child=obj["obs"], parent=table["obs"], name=obj["name"], on_id=obj["on_id"],
                A=bool(ok and explicit and not broken), B=bool(ok and (explicit or missing) and not broken),
                geometry=reason, compatible=ok, height_gap_mm=gap,
                origin=("invalid" if broken else "explicit" if explicit else "missing" if missing else "other_parent"))


def audit_pairs(rows):
    pairs = [compare(a, b) for a in rows if is_item(a) for b in rows if is_table(b)]
    return pairs


def review_flags(obj, table, rows):
    """Separate conservative review, shared across arms; do not alter raw A/B counts."""
    flags = []
    if sum(1 for t in rows if is_table(t) and t["frame"] == obj["frame"]
           and compare(obj, t)["B"]) > 1:
        flags.append("存在多个相容桌面")
    if obj["on_id"] is None:
        for other in rows:
            if other["frame"] != obj["frame"] or other["id"] in (obj["id"], table["id"]):
                continue
            overlap = coverage(obj["bbox_2d"], other["bbox_2d"])
            if other["kind"] == "item" and set(other["label"].lower().split()) & DISHES and overlap >= .65:
                flags.append(f"可能隔着 {other['obs']} {other['name']}")
            if other["kind"] == "fixture" and overlap >= .50:
                flags.append(f"与设备 {other['obs']} 大面积重叠")
    if "部分" in obj["name"] or "局部" in obj["name"]:
        flags.append("仅局部可见")
    if table.get("plane_z_m") is None:
        flags.append("缺少桌面拟合高度")
    elif obj.get("z_p10_p50_p90_m") and abs(obj["z_p10_p50_p90_m"][0] - table["plane_z_m"]) > .0300001:
        flags.append("低分位高度偏差超过 30 mm")
    if table.get("samples") and obj.get("samples"):
        for axis in (1, 2, 4, 5):
            span = [p[axis] for _, p in table["samples"]]
            center = median(p[axis] for _, p in obj["samples"])
            if not min(span) <= center <= max(span):
                flags.append("仅靠边界容差才落入桌面范围")
                break
    return flags


def resolve(rows, task, arm):
    """A proposal requires unambiguous, task-specific, same-frame evidence."""
    if arm not in ("A", "B"):
        raise ValueError(arm)
    children = [r for r in rows if task.child_matches(r)]
    tables = [r for r in rows if task.parent_matches(r)]
    if len(children) != 1 or len(tables) != 1:
        return None, ["身份或承托面不唯一" if len(children) > 1 or len(tables) > 1 else "未获得指定物体或桌面"]
    obj, table = children[0], tables[0]
    if not eligible_pair(obj, table):
        return None, ["目标缺少同帧有效测量"]
    edge = compare(obj, table)
    if not edge[arm]:
        reason = {"other_parent": "视觉已给出另一个直接承托对象", "invalid": "原始关系无效，不能按遗漏补边",
                  "missing": "本组要求视觉先提出关系"}.get(edge["origin"])
        return None, [reason if edge["compatible"] and reason else edge["geometry"]]
    flags = review_flags(obj, table, rows)
    return (None, flags) if flags else ((obj, table), [])

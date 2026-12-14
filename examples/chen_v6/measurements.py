"""Check sampled depth in millimeters, except for fields ending in _m."""
from collections import Counter
from statistics import median


def get_plane(candidate, cloud):
    """Estimate a horizontal surface from the densest neighboring height bins."""
    cells = Counter(cloud[i][3] // 10 for i in candidate if 210 <= cloud[i][3] <= 1150)
    if not cells:
        return None, []
    best = max(cells, key=lambda k: (cells[k-1] + cells[k] + cells[k+1], cells[k], -k))
    band = [i for i in candidate if abs(cloud[i][3] - best * 10 - 5) < 24]
    if len(band) < 100:
        return None, []
    height = round(median(cloud[i][3] for i in band))
    kept = [i for i in band if abs(cloud[i][3] - height) <= 17]
    if len(kept) < max(100, len(candidate) * 0.12):
        return None, []
    return height, kept


def support_check(child, parent):
    """Check compatibility before applying the stricter task-specific filters."""
    if parent is None or not child.get("samples") or not parent.get("samples"):
        return False, "缺少有效的三维观测"
    if parent["kind"] not in ("item", "tabletop", "seat"):
        return False, "承托面类型不明确"
    bottom, _, high = child["z_p10_p50_p90_m"]
    plane = parent.get("plane_z_m", parent["z_p10_p50_p90_m"][1])
    if not -0.055 <= bottom - plane <= 0.125 or high - plane < 0.008:
        return False, "物体高度与承托面不符"
    # Columns 1, 2 and 4, 5 use the two alternative heading interpretations.
    for axis in (1, 2, 4, 5):
        span = [sample[axis] for _, sample in parent["samples"]]
        center = median(sample[axis] for _, sample in child["samples"])
        if not min(span) - 65 <= center <= max(span) + 65:
            return False, "物体不在承托片段范围内"
    return True, "同帧承托判断与实测高度、水平范围相容，未验证实际接触"

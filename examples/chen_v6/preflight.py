"""Only depth and approximate floor height are available at this gate."""
from dataclasses import dataclass
import math
from . import measurements


@dataclass(frozen=True)
class Probe:
    eligible: bool
    height_mm: int | None
    valid_points: int
    plane_points: int
    reason: str


def preflight(cloud, floor_z):
    """Depth-only coarse gate for a visible, elevated worktop.

    Unknown floor or almost no valid depth fails open for vision. A negative
    here never asserts the absence of an object. The gate is experiment-only.
    """
    if floor_z is None or not math.isfinite(floor_z):
        return Probe(True, None, 0, 0, "地平面未知，保留视觉检查")
    valid = [i for i, pt in enumerate(cloud) if 200 <= pt[0] <= 4000]
    if len(valid) < 100:
        return Probe(True, None, len(valid), 0, "深度不足，保留视觉检查")
    elevated = [i for i in valid if 400 <= cloud[i][3] - floor_z * 1000 <= 1150]
    h, points = measurements.get_plane(elevated, cloud)
    if h is None:
        return Probe(False, None, len(elevated), 0, "未检出指定高度平面，仅跳过本帧")
    return Probe(True, round(h - floor_z * 1000), len(elevated), len(points), "有候选水平面")

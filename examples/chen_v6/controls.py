"""Synthetic support cases including an intentionally unobservable spacer."""
from .relations import compare, resolve
from .supervisor import DEFAULT_TASK


def synthetic_scene(offset_mm=10, x_mm=0, alternate=None):
    def points(x, z):
        return [(i, (950, a, b, z, a, b, 0, 0, 0))
                for i, (a, b) in enumerate([(-x, -300), (x, -300), (-x, 300), (x, 300)])]
    z = 750 + offset_mm
    table = dict(obs="S-1", frame="S", id=1, kind="tabletop", label="tabletop", color="棕色",
                 name="合成桌面", status="candidate", on_id=None, bbox_2d=[0, 0, 1000, 1000],
                 plane_z_m=.75, z_p10_p50_p90_m=[.75] * 3, samples=points(500, 750))
    obj = dict(obs="S-2", frame="S", id=2, kind="item", label="bowl", color="粉色", name="合成粉碗",
               status="candidate", on_id=None, bbox_2d=[400, 400, 600, 600],
               z_p10_p50_p90_m=[z / 1000, (z + 30) / 1000, (z + 65) / 1000],
               samples=[(i, (950, x_mm, i, z + dz, x_mm if alternate is None else alternate, i, 0, 0, 0))
                        for i, dz in enumerate([0, 30, 65])])
    return [obj, table]


def stress_tests():
    controls = []

    def add(name, rows, expected, visible="direct_on"):
        obj, table = rows[:2]
        comparable = (obj["frame"] == table["frame"] and table["kind"] == "tabletop"
                      and table["status"] == "candidate")
        edge = compare(obj, table) if comparable else {"A": False, "B": False}
        a, _ = resolve(rows, DEFAULT_TASK, "A")
        b, gaps = resolve(rows, DEFAULT_TASK, "B")
        controls.append(dict(case=name, expected=expected, raw_A=edge["A"], raw_B=edge["B"],
                             guarded_A=a is not None, guarded_B=b is not None, gaps=gaps,
                             observable=visible))

    add("桌上碗，漏答关系", synthetic_scene(), "positive")
    positive = synthetic_scene()
    positive[0]["on_id"] = 1
    add("桌上碗，已给关系", positive, "positive")
    add("正上方悬空 200 mm", synthetic_scene(200), "negative")
    add("正上方悬空 80 mm", synthetic_scene(80), "negative")
    add("物体在桌面下方", synthetic_scene(-130), "negative")
    add("中心超出桌沿 120 mm", synthetic_scene(x_mm=620), "negative")
    add("中心超出桌沿 40 mm", synthetic_scene(x_mm=540), "negative")
    add("第二种朝向与桌面不符", synthetic_scene(alternate=650), "negative")
    seat = synthetic_scene()
    seat[0]["on_id"] = 3
    seat.append(dict(seat[1], id=3, obs="S-3", kind="seat", label="cushion"))
    add("已有其他承托对象", seat, "negative")
    plate = synthetic_scene()
    plate.append(dict(plate[0], id=3, obs="S-3", name="托盘", label="tray", color="绿色",
                      bbox_2d=[310, 310, 690, 690], on_id=1))
    add("漏答关系但可见中间托盘", plate, "negative")
    floor = synthetic_scene()
    floor[1].update(kind="floor", label="floor", status="floor_evidence")
    add("地板不能当桌", floor, "negative")
    nodata = synthetic_scene()
    nodata[0]["samples"] = []
    add("无深度", nodata, "unknown")
    other = synthetic_scene()
    other[1].update(frame="T", obs="T-1")
    add("跨帧拼接", other, "unknown")
    multi = synthetic_scene()
    multi.append(dict(multi[1], id=3, obs="S-3"))
    add("两个同色支撑面", multi, "unknown")
    wrong = synthetic_scene()
    wrong[0]["color"] = "白色"
    add("不同颜色的碗", wrong, "negative", "different_task")
    # Intentionally indistinguishable from the positive under the available measurements.
    # A guard that passes both exposes a real limitation, not a test to tune away.
    add("视觉和深度均看不到薄垫", synthetic_scene(), "negative", "hidden_spacer")
    return controls

"""The search policy only sees known anchors, the current region and past verdicts."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Protocol


@dataclass(frozen=True)
class Anchor:
    id: int
    label: str
    region: str


class HypothesisProvider(Protocol):
    def propose(self, target: str, room: str, anchors: tuple[Anchor, ...],
                history: tuple[tuple[int, str], ...], hops: dict[int, int]) -> dict | None: ...


class TableSearch:
    """Prefer an unsearched region, a whole table, then locality and stable ID."""
    def propose(self, target, room, anchors, history, hops):
        if target != "white bowl":
            return None
        used = {i for i, verdict in history}
        past_regions = {a.region for a in anchors if a.id in used}
        choices = []
        for a in anchors:
            if a.id not in used and a.id in hops:
                # One portal action per hop, one terminal approach, one inspection.
                choices.append(dict(anchor_id=a.id, region=a.region, label=a.label,
                                    rank=[int(a.region in past_regions), int(a.label != "table"),
                                          hops[a.id] + 2, a.id]))
        choices.sort(key=lambda c: c["rank"])
        if not choices:
            return None
        return dict(anchor_id=choices[0]["anchor_id"], choices=choices,
                    rule=["prefer_unsearched_region", "prefer_whole_table",
                          "min_symbolic_navigation_and_inspection_actions", "stable_id"])


def overlay(nodes, assignments, rooms, connections):
    return {"regions": [{"region_id": r} for r in rooms], "connections": connections,
            "object_region_index": [{"object_id": n["id"], "region_id": assignments[n["id"]],
                                     "status": "assigned"} for n in nodes]}


def load_scene(directory=None, declare_single_region=False):
    if directory is None:
        nodes = [{"id": i, "object_tag": "table", "caption": "An authored search anchor.",
                  "bbox_center": [float(i), 0., 0.], "bbox_extent": [1., 1., 1.]}
                 for i in (10, 20)]
        topology = overlay(nodes, {10: "east", 20: "west"}, ["east", "west"],
                           [{"portal_id": "door", "regions": ["east", "west"],
                             "door_state": "open"}])
        return {"nodes": nodes, "edges": [], "overlay": topology, "hashes": {}}, "east", "synthetic_two_rooms"
    if not declare_single_region:
        raise ValueError("External graphs require --declare-single-region (no measured room index).")
    hashes, values = {}, []
    for filename in ("scene_graph.json", "scene_graph_edges.json"):
        data = (Path(directory) / filename).read_bytes()
        hashes[filename] = hashlib.sha256(data).hexdigest()
        rows = json.loads(data)
        if not isinstance(rows, list):
            raise ValueError(f"{filename} must contain a list")
        values.append(rows)
    nodes, edges = values
    ids = [n["id"] for n in nodes]
    if not nodes or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Expected unique integer source node IDs")
    room = "declared_619_scope"
    topology = overlay(nodes, dict.fromkeys(ids, room), [room], [])
    return {"nodes": nodes, "edges": edges, "overlay": topology, "hashes": hashes}, room, "declared_single_region"


def inventory(scene):
    regions = {r["object_id"]: r["region_id"] for r in scene["overlay"]["object_region_index"]
               if r["status"] == "assigned"}
    active = [n for n in scene["nodes"] if n.get("active", True) is True]
    anchors = tuple(Anchor(n["id"], n["object_tag"].strip().lower(), regions[n["id"]])
                    for n in active if n["id"] in regions and n["object_tag"].strip().lower()
                    in {"table", "table top", "table surface"})
    bowls = [n["id"] for n in active if re.search(r"\bbowls?\b", " ".join(
        [n["object_tag"], n.get("caption", ""), *n.get("possible_tags", [])]), re.I)]
    return regions, anchors, bowls

"""Structured role queries on the supplied region snapshots, shared with V4."""
from embodied_pipeline.room_recursive.segment_planner_v3 import LocalBackend


class SceneBinding(LocalBackend):
    name = "brain_scene_memory_query"

    def __init__(self, rooms, local_ids, selections):
        super().__init__()
        self.rooms, self.local_ids, self.selections = rooms, local_ids, selections
        self.queries = []

    def resolve(self, query, regions, phase):
        candidates, gaps = [], []
        for region in regions:
            result = self.rooms[region].query_context(query, region, 100000)
            self.queries.append({"phase": phase, "region": region, "query": query, "status": result.status,
                                 "selected": result.selected_object_id, "candidates": result.candidate_ids})
            if result.status == "ready":
                candidates.append((region, result.selected_object_id))
            elif result.status == "ambiguous":
                candidates.extend((region, i) for i in result.candidate_ids)
            elif result.status not in ("target_missing", "attribute_mismatch"):
                gaps.append(result.status)
        if gaps or not candidates:
            return "needs_environment_context", candidates
        return ("bound" if len(candidates) == 1 else "ambiguous"), candidates

    def bind_target(self, request):
        visit = request["visit"]
        query = self.selections[visit["visit_event_id"]]
        status, matches = self.resolve(query, self.rooms, "v4_station")
        ids = [self.local_ids[m] for m in matches]
        ambiguous = status == "ambiguous"
        return {"visit_event_id": visit["visit_event_id"], "status": status,
                "object_id": ids[0] if status == "bound" else None,
                "region_id": matches[0][0] if status == "bound" else None,
                "candidate_object_ids": ids if ambiguous else [],
                "candidate_evidence": [{"object_id": i} for i in ids] if ambiguous else [],
                "clarification_question": None if status == "bound" else
                    ("Which candidate station do you mean: %s?" % ids if ambiguous else
                     "Which scene observation identifies the requested station?"),
                "evidence": "brain-box SceneMemory.query_context on supplied room snapshots"}

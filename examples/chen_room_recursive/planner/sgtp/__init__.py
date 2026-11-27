"""Scene Graph Task Planner: three-stage planning and opt-in room node loops.

The package is a thin command-line wrapper around the authors' unchanged planning
code under ``embodied_pipeline/`` and ``vendor/legacy_engines/``. The room node loop
uses symbolic simulated/replay adapters by default; no robot controller is shipped.
Model requests require explicit live acknowledgement and provider configuration.
"""

RELEASE_NAME = "Scene Graph Task Planner"
RELEASE_VERSION = "scene_graph_task_planner_release_20261127_room_nodes_v4"

__all__ = ["RELEASE_NAME", "RELEASE_VERSION"]

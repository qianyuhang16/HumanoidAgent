# Room-recursive node planning and attempt memory

This example brings the Chen team's Scene Graph Task Planner snapshot
(`97518c2dd930fc0fcf3f83aea4a7c649da30b258`) into the HumanoidAgent integration
branch. The snapshot under `planner/` runs independently from the framework GUI.
Its default executor and observer use a synthetic scene. The 619 bowl skill and
the live observation provider are separate field integrations.

From the HumanoidAgent repository root, run the following with Python 3.10 or later.
Choose a fresh output directory on each run.

```bash
cd examples/chen_room_recursive/planner
python -m sgtp verify-lock
python -m sgtp room-nodes --visit "blue marker" --out-dir runs/arrival
python -m sgtp room-nodes --visit "blue marker" --sim-fault node_001=stall_at_door --out-dir runs/door_stall
```

The last command returns exit code 3 for the expected verification failure.
In `runs/door_stall/task_memory.json`, `attempts` records the dispatched action
and its verdict. The confirmed room stays at the starting room and
`completed_nodes` is empty. The observer port is `observe(command)`.

See the [V4 walkthrough and adapter contract](planner/docs/room_recursive_variant.md)
for replay, the V3 comparison, and the model-backed entry point. Run
`python -m unittest discover -s tests -v` inside `planner/` for the offline tests.

For the table-to-floor box task, the [offline handoff walkthrough](box_handoff/README.md)
connects scene-memory target binding and V4 navigation to operator acceptance,
whole-box dispatch and verification in the task ledger.

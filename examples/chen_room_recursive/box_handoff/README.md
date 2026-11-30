# Table-to-floor box rehearsal

Run the room-recursive V4 planner in this branch against the original
`brain-box-handoff-20261130-3adbed52baa9` Python package. This local entry
combines this checkout's `src/primitive_vla` runtime, its V4 planner and the
provided package's TaskAwareAgent, scene query, handoff and box verification.
It needs Python 3.11+ with Pydantic 2, jsonschema, PyYAML, Pillow and NumPy
in the same environment. The received package imports NumPy when loading its
scene contracts. `brain_runtime/` contains the original Python modules and skill
definitions used by this rehearsal, copied from supplied revision `3adbed52baa9`.
The navigation feedback module validates numeric poses. Navigation and manipulation
providers in the rehearsal are simulated.

To run all seven scenarios from a fresh checkout or source archive on Linux/WSL:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r examples/chen_room_recursive/box_handoff/requirements.txt
PYTHON="$PWD/.venv/bin/python" bash examples/chen_room_recursive/box_handoff/run_suite.sh
```

With dependencies already available, set `PYTHON` to that interpreter and run only
the last command. Each run writes fresh evidence under `~/box-handoff-runs/`.
To compare against another unpacked delivery, set `BRAIN_ROOT` to its root.

From the HumanoidAgent repository root, in a configured environment:

```sh
python -B examples/chen_room_recursive/box_handoff/run_offline.py --brain-root /path/to/brain-box-handoff-20261130-3adbed52baa9 --out runs/box-complete
python -B examples/chen_room_recursive/box_handoff/check_run.py runs/box-complete
```

Use a fresh output directory for each invocation. Run with `--scenario ambiguous`
for two equally eligible boxes, with `--scenario ambiguous --select-box fixture/workroom/5`
to supply an explicit fixture reply in that session, or with `--scenario missing-image`
to omit the post-attempt camera image and the independent floor-zone judgement.
Each run prints its task status. Additional fault cases can use the same two
commands with a new `--out` directory:

| `--scenario` | Expected result |
| --- | --- |
| `missing-acceptance` | Navigation finishes. The native gate records the missing acceptance, the task waits for the operator, and the box provider has zero calls. |
| `navigation-failure` | The native fixture reports `blocked` on the first leg. V4 records a failed attempt. No handoff or box call follows. |
| `box-check-failure` | The attempt has paired images, but the independent floor-zone check is false. The task finishes failed and the ledger has no placed effect. |

Completed and waiting-for-user cases exit 0. The two failure cases exit 3;
run `check_run.py` on their outputs as well. A runtime exception after task
creation records its stage and message in `summary.json` and references a
`rehearsal_error` entry in the native journal. With dependencies installed in
the interpreter, `python -I -B` runs the example from outside the received package.

## Data flow

1. The host reads the instruction and structured selectors in `task.json`.
   `SceneMemory.query_context` selects the station across the supplied region
   snapshots, then the item and destination in the station's region. The item's
   support fact must match the selected station's original ID. The adapter maps
   source-scoped IDs to integer V4 scene IDs; it delegates matching to the
   supplied algorithm. The host asks about ambiguous candidates and re-queries
   with the user's selection in the same session.
2. V4 binds the navigation target through that adapter, plans the hall-to-workroom
   portal and table nodes, and verifies each simulated arrival. Each node goes
   through the host's navigation tool. The host selects the capture keyed by the
   verified terminal command ID and checks the completed visit's station and room.
   The snapshot retains the native call ID, source action ID, request ID and a
   separate fixture ROS goal UUID. The simulated navigation provider issues that UUID
   and journals `navigation_goal_accepted` before returning its terminal packet.
   The host reads that record by ID and checks the session, task, native call,
   request, source action and UUID before admitting the arrival. The handoff
   snapshot's `capture.correlation.source_ref` points to the acceptance record.
   The door and table have authored standpoints.
3. The native dispatch gate rejects pickup while the operator acceptance is
   missing. The rehearsal records that rejection, adds acceptance to the same
   snapshot and calls the offline whole-box provider once. The original
   `tool_started` carries its immutable attempt configuration record ID.
4. The brain tools pair the before and same-attempt terminal images and evaluate
   the four independent observations. The native ledger completes or requests
   more evidence. The separate V4 memory describes the navigation subtask.

## Evidence and scope

- `blocked.json` records the review, snapshot and provider call count at rejection.
- `summary.json` contains the binding trace, native call IDs, images, four checks
  and final ledger when one was bound. `check_run.py` compares the ledger against
  its persisted version and follows the `placed` effect to its execution,
  verification and observation records. `host/journal/` and `host/resources/` hold the source records
  and bytes. `v4/` holds the navigation plans, observations and attempt memory.
- All poses, confirmations, end-effector checks, PNG markers and review values
  are authored fixtures. The script invokes no model, robot, ROS service or
  physical checkpoint. The handoff tools and verifier run from the supplied code.
  The programmatic offline host entry is separate from the field GUI. Field launch
  configuration, real object identities, controller profile, pickup envelope and
  sensor judgements require the selected site's records.

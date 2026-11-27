# Room-recursive V4 node loop and V3 comparison

Both variants are shipped and runnable with Python's standard library. Defaults use
the public synthetic toy scene, its room/portal overlay, the public v0.3.2 catalogue
and a deterministic local planner. No research data is needed. Historical scores in
`results.md` remain historical; they are not results of this port.

## Run offline

```bash
python -m sgtp room-nodes --visit "red marker" "blue marker" "red marker" \
    --via "visit_002@region_c=crate in c" --out-dir runs/nodes1
python -m sgtp room-nodes --visit "blue marker" \
    --sim-fault node_001=stall_at_door --out-dir runs/blocked1
python -m sgtp room-segments --visit "red marker" "blue marker" "red marker" \
    --out-dir runs/segments1
```

Use `--visit` once with ordered phrases. Alternatively use the controlled instruction
template `--instruction "First, go to the red marker; then go to the blue marker; finally,
return to the red marker."`. Unsupported wording stops; there is no arbitrary-language
parser in the local backend. Repeatable `--via VISIT@REGION=PHRASE[#OBJECT_ID]` means
an actual requested local stop. It is never invented by the planner.

For your own data, supply `--scene-dir DIR --overlay FILE --start-region REGION`.
The directory contains `scene_graph.json` and `scene_graph_edges.json`; the overlay
contains regions, portals and object-to-region assignments. All three options are
required together. Start position is a scenario declaration, not a measurement.
`--skill-library FILE` replaces the default public catalogue. Local binding uses
active source nodes, including the inherited default that absent `active` means true.
Source uncertainty and unverified relation annotations remain distinguishable.

## What runs

1. Bind only the current visit's target identity and room using the full-scene index.
   Reuse a confirmed same-task binding on an explicit same-referent revisit; reject
   drift. Do not prebind background roles.
2. BFS selects the minimum room-hop route. Same-room visits have no portal crossing.
   Each next node is a requested local stop, a portal passage or the visit target.
3. Load the current-room slice, decompose this node, bind its local roles and match
   navigation skills. An exit is a topology portal reference, not a fabricated object.
   The visit target is locked; supporting roles can only bind actual local candidates.
4. Write `nodes/node_NNN/engineering_plan.json` before dispatching that node.
5. Obtain terminal adapter feedback, then call `observer.observe(command)` separately.
   Validate observation identity, timestamp and evidence; evaluate Verification.
6. Record one ordered attempt in `task_memory.json` for every submit invocation,
   including lost acknowledgement, missing observation, failure and uncertainty.
   Success atomically commits the attempt together with confirmed state. Other
   verdicts commit the attempt only, preserve confirmed state and stop.
7. Only after successful memory commit may the next node be planned, including another
   node in the same room. Revisits remain separate visit events.

Attempts include target/entities, skills, feedback, reported position, verdict and
evidence references with hashes. Held objects and absent constraints stay explicitly
unknown. Preflight, preparation or dispatch-claim rejection alone is not a dispatched
attempt. Memory uses a durable log followed by atomic snapshot replacement; a
persistence error stops the loop and requires reconciliation.

A portal is successful only if the observation reports the destination room. A door
approach in the original room fails. An object stop requires the expected room and
object in `near_object_ids`. Unknown or failed execution cannot be promoted to success.

## Outputs and repeat-run protection

The output directory must not exist. Root `engineering_plan.json` is an execution
session/evidence report, **not a combined plan**: `plan` is always null and
`usable_as_plan` is always false. `task_status` is `completed` or `stopped`. Only node
artifacts are plans. Inspect `task_memory.json`, `memory_log.jsonl`, `events.jsonl`,
per-node observations/verdicts/dispatch records, and `release_run.json` for provenance.

Before dispatch, the loop exclusively claims the deterministic task/node command ID.
`--dispatch-registry DIR` defaults to a sibling `.node_v4_dispatch_claims` directory.
A new output directory cannot bypass a claim in the same registry. Do not delete
claims to retry unknown actions. This is local claim protection, not a distributed
exactly-once guarantee. No automatic retry, cancellation or resumption is provided.
Pure simulated sessions get a fresh task ID if omitted; replay/external adapters
require an explicit stable `--record-id` and a stable claim registry.

Exit 0 means the session completed in its stated evidence scope; exit 3 means stopped,
with evidence and root JSON; exit 2 means input/preflight error. None proves physical
arrival. V3 `room-segments` instead builds an aggregate symbolic plan without dispatch
or verification and is retained for comparison.

## Observer and execution ports

Built-ins are `--executor simulated|replay:FILE` and `--observer simulated|replay:FILE`.
The simulator is a symbolic test double, not a robot dynamics simulator. Its observer
reads the same symbolic world and reports `independent_of_executor: false`.
Replay files are maps from node ID to feedback or separately captured observation.
Replay never replaces original action times with the replay clock.

External ports use `--executor module:factory`, `--observer module:factory` or
`--verifier module:factory`, with `--acknowledge-adapter-code`, a stable `--record-id`
and `--dispatch-registry DIR`. Factories take no arguments. Adapter code runs locally
and is the caller's responsibility; that acknowledgement is not robot authorization.

- Executor: `mode`, `source`, `prepare(command, binding)`, `submit(command, prepared)`,
  `poll(command_id)` and `cancel(command_id)`, following the controller protocol.
- Observer: `mode`, `source`, `observe(command)`. This is the reserved observation
  skill port. Required observation fields are `observation_id`, `source`, `task_id`,
  `node_id`, `command_id`, `scene_sha256`, finite `observed_at`, `robot_region_id` and
  integer-list `near_object_ids`. Outside the joint simulated mode, independent
  observation must be explicitly attested. Identity must match the command and the
  observation must follow its completed action within 300 seconds.
- Verifier: `verify(command, receipt, observation, evidence)` returns a native
  dataclass-equivalent ToolResult or its serialized dictionary. Its Verification
  binds `subject`, `related_call_id`, conclusion (`success|failure|uncertain`) and
  the persisted observation's URI, media type and digest metadata. The adapter checks
  the result; it does not run a common-framework Agent. Li's containment judge is
  not an arrival verifier and is not used.

The existing GO feedback reducer is reused for correlated GO records. No TCP/ROS
dispatch, real observation skill or physical navigation provider is included.
`physical_arrival_verified` stays false.

Fault demonstrations: `--sim-fault node_001=fail|unknown|stall_at_door|wrong_object|no_observation`
(choose one value). Failure and uncertainty record the attempt and do not plan node 2.

## Optional model planning through the public release route

`--backend model` keeps four callbacks: global target binding, local decomposition,
local role binding and skill matching. It uses the existing vendored audited transport:
`ModelBackend -> llm_transport.request_json -> release_backend.route -> urllib`.
The CLI explicitly selects the live route only after the same authorization checks
used by `plan --backend live`. There is no fallback or HTTP retry.

The following is a **paid opt-in example for the operator**, not part of offline setup:

```bash
python -m sgtp room-nodes --visit "red marker" "blue marker" \
    --out-dir runs/model_nodes1 --backend model --acknowledge-live-api \
    --model YOUR_COMPATIBLE_MODEL_ID --base-url YOUR_COMPATIBLE_BASE_URL/v1 \
    --api-key-env YOUR_EXISTING_KEY_VARIABLE --max-model-requests 40
```

The key is read only from the named environment variable. No model or endpoint is
silently selected by this CLI. Provider compatibility must be checked by the operator;
no live provider was tested for this release update. The executor/observer remain
simulated unless separately replaced. Live planning does not authorize real execution.
`--request-timeout` defaults to 180 seconds. The request count limit is not a monetary
cap. Model artifacts are under `model_requests/`; route decisions are in
`backend_log.jsonl`. A confirmed same-referent revisit saves the global bind request,
but still runs each node's three local stages.

Teammates can supply `--backend module:factory`; that factory receives
`recorded_bindings=` and returns the four-callback planner interface. Arbitrary plugin
code is outside the built-in transport guarantees. `--bindings FILE` supplies explicit
global binding proposals, which undergo the normal identity and drift checks.

## Offline validation

```bash
python -m unittest discover -s tests -v
python -m sgtp verify-lock
```

Tests cover local role grounding, revisits, within-room boundaries, portal destination,
all-verdict attempt memory, persistence failures, dispatch claims, evidence identities,
NaN timestamps, native result serialization and the CLI. Model-route tests replace
`urlopen` behind the real release route; they send no request. The observer plugin test
uses a local test double and confirms missing evidence stops after recording one attempt.

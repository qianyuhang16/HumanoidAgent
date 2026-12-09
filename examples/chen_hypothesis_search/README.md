# Searching for an unbound white bowl

This offline example uses the room-recursive V4 snapshot at `47b5842`. A search
visit initially binds **only a known table or table surface**. V4 plans, simulates
and verifies arrival at that anchor. A separate native STATE call then acquires
a tabletop observation, and a VERIFICATION call tests the hypothesis against it.
Only a positive result introduces a new object ID and a supported-by relation
into the run's scene copy. A final V4 visit binds that observed instance.

## Run

From the repository root, use Python 3.10+ with the repository's `jsonschema`
4.23–4.x and PyYAML 6.x dependencies installed. Every output directory must be new.

```powershell
$hume = 'C:/Users/1/Downloads/HUME-upstream'
python -B -m examples.chen_hypothesis_search --hume-root $hume --out runs/v5-two-rooms

# Set $scene to the external d3_619_graph_20261022_094742_334872/scene directory.
python -B -m examples.chen_hypothesis_search --hume-root $hume --scene-dir $scene --declare-single-region --out runs/v5-619
python -B -m examples.chen_hypothesis_search --target table --scene-dir $scene --declare-single-region --out runs/v5-known-table
```

The two-room fixture explicitly searches the east table, refutes that hypothesis,
then searches the west table. The second V4 visit includes a portal node on the
way to its anchor. A traversed room alone has no inspection result.

The 619 run reads `scene_graph.json` and `scene_graph_edges.json` and records both
digests. The reviewed input has 373 nodes and 91 edges. Its labels, possible tags
and captions have zero mentions of “bowl”. Node 179 is a whole table with a white
marble-patterned top; 130 and 351 are table surfaces, and 118 is a corner.
The explicit single-region declaration supplies a symbolic planning scope.
The synthetic white-bowl capture for anchor 179 applies only to the reviewed node
file digest. Other external inputs default to unknown coverage. No photograph,
pink-bowl footage, measured room partition or robot observation is used.

## Planning backends

- Without `--hume-root`, the deterministic `TableSearch` plugin runs alone.
  Its ranking prefers a previously unsearched region and a whole table, then
  minimizes the estimated portal hops plus two actions (approach and inspection).
  The final tie breaker is the source ID. Each round exports its alternatives,
  ranking, preconditions, predicted positive branch and actual feedback.
- With `--hume-root`, a local checkout of `threefruits/HUME` supplies the author's
  `HypothesisGenerator.generate_hypotheses`, `update_hypotheses` and
  `MobileManipulationPlanner.build_augmented_model`. The exercised revision was
  `c9e170887a037863a77d1d549239ad1ff9e7b55a`. The injected completion client
  provides a deterministic hypothesis based on the public anchor ranking. The
  author code classifies/parses it and augments the PDDL model with a provisional
  bowl and a verification action. A refutation goes through the author's update
  prompt with its observation/verification IDs. Unknown starts a new generation
  with the inconclusive feedback, since the update prompt assumes refutation.
- The default `InspectionPlanReader` supports just this example's two-action
  positive branch. It reads the related provisional object and location back
  from the expanded model. V4 gets the anchor from the grounded `verify_*` action.
  The hypothetical PDDL object `bowl1` never supplies a V4 binding or scene node.
- To run a classical search, also pass `--fast-downward /absolute/path/to/fast-downward.py`.
  This requires a locally **built** Fast Downward installation with its driver
  and search binary. The author's `FastDownwardSolver` runs with `astar(hmax())`
  and its fallback disabled. Provide a POSIX environment for the driver's
  process-group timeout handling. Solver errors stop the run. Neither path uses a
  model SDK, API key, remote planner, simulator service or physical controller.

## Online Qwen hypotheses (paid, opt-in)

`--qwen-model <id>` is the only switch that enables network requests. It requires
`--hume-root`, allows at most 3 rounds and reads the key from `DASHSCOPE_API_KEY`
(never from arguments, never written). Requests go to the fixed endpoint
`https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions` with the
standard library, one attempt per round, no retry.

```bash
read -rs DASHSCOPE_API_KEY && export DASHSCOPE_API_KEY
python -m examples.chen_hypothesis_search --out /fresh/run \
  --scene-dir "$scene" --declare-single-region \
  --hume-root /path/to/HUME --qwen-model qwen3.8-flash \
  [--fast-downward /abs/fast-downward.py]
```

- There is no ranking, preset or recommended anchor. The model sees the known
  inspectable anchors sorted by source ID (label, source caption, region, room
  hops), the untried location symbols and the verified feedback so far. The
  simulated world (detections, support, geometry) never enters a request.
- The author's `HypothesisGenerator.generate` (round 1, or after an inconclusive
  round) or `update_hypotheses` (after a refutation) sends the author's prompts
  through `DashScopeClient`. The returned hypothesis goes unchanged into
  `build_augmented_model`, and the solver's `verify_*` action names the anchor
  V4 navigates to. Exactly one object-existence hypothesis over listed symbols is
  accepted; anything else is an error. Nothing is filled in from fixtures.
- Adaptations, all recorded per call: the client replaces the OpenAI SDK; text
  message parts are joined into strings; `top_p=0` and `frequency_penalty` are
  dropped; `enable_thinking=false` is sent; the author's classification call is
  skipped because every goal predicate is already declared; the observation for
  an update travels in the author's action-history argument, the only state the
  update prompt reads; an opening ```python/```py/```JSON fence tag is renamed to
  ```json before the author's parser sees the text (the literal is untouched and
  the audited response keeps the original). Parser failures are proposal errors.
- PDDL names are compared case-insensitively, as Fast Downward reports them in
  lowercase. The prompt asks for a lowercase id; the hypothesis itself is never
  rewritten and a tried or unlisted location is never replaced by another.
- Audit: `model_calls/call-NN.request.json` (body, redacted header) and
  `call-NN.response.json` (HTTP status, body, usage, elapsed time; any
  `reasoning_content` is removed and flagged). `hypothesis-NN/hypothesis.json`
  holds the observation sent, the model hypothesis, the PDDL and the plan.
- Outcomes are separate: `completed` (exit 0); `stopped` with
  `search_budget_exhausted`, `no_untried_supported_anchor` or
  `model_proposed_no_location` (exit 3, nothing found); `error` for transport,
  HTTP, envelope, unusable proposal or solver failures (exit 4).

## Evidence and bounded replanning

`hypothesis-NN/hypothesis.json` captures model expectations before action.
`domain.pddl` and `problem.pddl` are the corresponding upstream artifacts when
that backend is selected. `navigation/` holds the real V4 per-node plans, verdicts
and attempt memory. Its command ID includes the session task ID and hypothesis ID.
`host/journal/` contains native `ToolRouter` observation and verification records;
`host/resources/` contains the actual synthetic capture bytes. `feedback.json`
ties the hypothesis, arrival command, observation record and verdict together.
`verified_delta.json` is written only for an admitted discovery. `bound-target/`
holds its final V4 navigation, and `summary.json` indexes the session.

A confirmed arrival permits inspection. A completed camera call permits testing.
Neither changes the truth of the hypothesis. One observed white bowl with a
track ID, finite bounds and matching support is sufficient for positive
verification; the fixture also checks horizontal overlap by center and bottom
height within 3 cm of the anchor box top. This is a consistency check on authored
boxes. Complete surface coverage without a matching bowl refutes only the
anchor hypothesis. Global existence stays unknown. Incomplete coverage, ambiguous
instances or inconsistent evidence keep the hypothesis unknown. Replanning
considers each eligible anchor at most once and respects `--max-attempts` (1–10,
default 3). An ambiguous known target, a failed navigation or exhausted search
stops. Exit codes are 0 for completion, 3 for a stopped search and 2 for CLI errors.

`HypothesisProvider.propose` in `search.py` is the replacement point. It receives
the target, current room, immutable known anchors, verdict history and reachable
hop costs. The observer's world is separate. To exercise unknown coverage, pass
`--world empty.json` where `empty.json` contains `{}`. A custom fixture maps
source anchor IDs to `{coverage, detections}`. Each detection reports a local
track, category, color, support ID, center and extent. Coordinates are in the
scene's authored frame. All admitted deltas retain `synthetic: true`.

## Offline checks

```powershell
$env:HUME_ROOT = $hume
$env:SCENE_619_DIR = $scene
python -B -m unittest -v examples.chen_hypothesis_search.test_offline
```

The two external-input tests skip when their respective variables are absent.
To exercise a locally built solver in the upstream test, set `V5_FAST_DOWNWARD`
to its driver. The suite checks same-room and cross-room planning, negative
and uncertain evidence, crossed navigation IDs, the direct known-target path,
the derived binding and both original 619 file hashes.

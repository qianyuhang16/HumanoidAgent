# Searching for an unbound white bowl

[System diagram and experimental results](RESULTS.md) · [Recorded outcomes and input hashes](results_619.json)

This offline example uses the room-recursive V4 snapshot at `47b5842`. A search
visit initially binds **only a known table or table surface**. V4 plans, simulates
and verifies arrival at that anchor. A separate native STATE call then acquires
a tabletop observation, and a VERIFICATION call tests the hypothesis against it.
Only a positive result introduces a new object ID and a supported-by relation
into the run's scene copy. A final V4 visit binds that observed instance.

## Run

### Dependencies

- Python 3.10+ with the repository's runtime dependencies: `jsonschema` 4.23–4.x
  and PyYAML 6.x. Commands run from the repository root; every `--out` directory
  must not exist yet.
- Optional, supplied by you and not bundled: a local checkout of
  [threefruits/HUME](https://github.com/threefruits/HUME) (MIT; exercised at
  `c9e170887a037863a77d1d549239ad1ff9e7b55a`) for `--hume-root`, and a locally
  **built** Fast Downward driver for `--fast-downward` (needs a POSIX system such
  as Linux or WSL).
- Optional external data: the D3-619 scene directory with `scene_graph.json` and
  `scene_graph_edges.json` is not part of this repository. Point `--scene-dir`
  (or `V5_SCENE_DIR` for the paired experiment) at your own copy.

### Two-room demo (no external data)

```bash
python -B -m examples.chen_hypothesis_search --out runs/v5-two-rooms
python -B -m examples.chen_hypothesis_search --out runs/v5-two-rooms-hume --hume-root "$HUME_ROOT"
```

### External 619 graph (WSL/Linux)

```bash
export HUME_ROOT=/path/to/HUME SCENE=/path/to/619/scene FD=/path/to/fast-downward.py
python -B -m examples.chen_hypothesis_search --out runs/v5-619 \
  --scene-dir "$SCENE" --declare-single-region --hume-root "$HUME_ROOT" --fast-downward "$FD"
python -B -m examples.chen_hypothesis_search --out runs/v5-known-table \
  --target table --scene-dir "$SCENE" --declare-single-region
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
- `QwenPolicy.display_order(listed, untried)` decides only the order in which
  anchors and untried locations are shown to the model (default: ascending
  source ID). The PDDL problem always uses ascending order.

## Paired 619 experiment

`python -m examples.chen_hypothesis_search.paired_surface_619` runs two arms on the
619 graph. Arm A hides a synthetic white bowl on table 130, arm B on table 351;
the other two known tables (of 130, 179, 351) are complete and empty. The bowl
uses the runner's fixture parameters, centered on the table box and resting on
its top. Both arms start from one recorded Qwen round-1 proposal (anchor 179),
stored in `fixtures/seed_619_round1.json` as the canonical request-body digest,
the model text and its source. It holds no headers, account data or raw logs.
It is replayed once per arm, only if the current request has that digest (same
619 files, same prompt, `--qwen-model qwen3.8-flash`). No recorded observation is
reused: round 1 is verified in the current world and refutes 179. Each later
round is an `update_hypotheses` request with only that arm's feedback.

```bash
export V5_HUME_ROOT=/path/to/HUME V5_SCENE_DIR=/path/to/619/scene \
       V5_FAST_DOWNWARD=/path/to/fast-downward.py   # or pass the same flags
# No network: stub model after the seed, real Fast Downward.
python -B -m examples.chen_hypothesis_search.paired_surface_619 --out runs/pair-check --self-test
python -B -m examples.chen_hypothesis_search.paired_surface_619 --out runs/pair-check-rev \
  --self-test --reverse-display
# Online (paid): key from the environment, never from arguments.
read -rs DASHSCOPE_API_KEY && export DASHSCOPE_API_KEY
python -B -m examples.chen_hypothesis_search.paired_surface_619 --out runs/pair-online \
  [--reverse-display]
```

- `--reverse-display` keeps the seed request verbatim. From round 2 it shows the
  anchors and untried locations in descending source ID, labelled
  `descending source_id; carries no preference`. Nothing else changes.
- The self-test stub picks the first location it is shown, so the expected
  orders are A 179→130 and B 179→130→351, or with `--reverse-display`
  A 179→351→130 and B 179→351.
- Output: `paired_summary.json` (per arm: rounds, proposal source, generator
  method, solver action, displayed order, verdicts, HTTP status and usage,
  `checks_failed`), each arm's `<arm>.world.json`, and per-arm run directories
  with `call_sources.json` marking the seed replay and every later call.
  Exit 0 when no check failed, otherwise 1; 2 for CLI errors.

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
stops. Exit codes are 0 for completion, 3 for a stopped search, 4 for an error
and 2 for CLI errors.

`HypothesisProvider.propose` in `search.py` is the replacement point. It receives
the target, current room, immutable known anchors, verdict history and reachable
hop costs. The observer's world is separate. To exercise unknown coverage, pass
`--world empty.json` where `empty.json` contains `{}`. A custom fixture maps
source anchor IDs to `{coverage, detections}`. Each detection reports a local
track, category, color, support ID, center and extent. Coordinates are in the
scene's authored frame. All admitted deltas retain `synthetic: true`.

## Offline checks

```bash
export HUME_ROOT=/path/to/HUME SCENE_619_DIR=/path/to/619/scene   # both optional
python -B -m unittest -v examples.chen_hypothesis_search.test_offline
```

Tests that need HUME or the 619 graph skip when their variables are absent.
To exercise a locally built solver in the upstream test, set `V5_FAST_DOWNWARD`
to its driver (also used by the paired test). The suite checks same-room and
cross-room planning, negative and uncertain evidence, crossed navigation IDs,
the direct known-target path, the derived binding, both original 619 file
hashes, the Qwen client with an injected stub transport (no network), the
display order, the seed fixture and both paired-experiment display orders.

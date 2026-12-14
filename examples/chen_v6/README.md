# V6 · Evidence-guided task planning

This example runs independently of the shared platform runtime. It compares two Qwen decomposition strategies under one task contract, then shows how simulated observations affect the next skill decision. A separate local depth experiment reuses the existing V4 planner.

![V6 task compiler and offline host](figures/architecture.svg)

## Run from the repository root

These commands need Python 3.10 or newer and its standard library. Each output directory must be new. The example uses recorded text fixtures and synthetic state. No API key, robot, camera or platform configuration is required.

```bash
python -B -m examples.chen_v6 --out runs/v6-paired
python -B -m examples.chen_v6 --evidence --out runs/v6-depth
python -B -m unittest examples.chen_v6.test_offline -v
```

Open `runs/v6-paired/report.html` for the paired drafts, plans and logs. See `runs/v6-depth/summary.json` for the separate depth experiment. The [experiment protocol](EXPERIMENTS.md) describes the strict subset, synthetic faults and optional paid text requests.

Both strategies yielded the same five compiled plans after task IDs were excluded. The rule-first pass doubled the model calls and used 2.79 times as many tokens. Its rules passed verbatim quotation checks on four tasks. The fifth pair includes a reviewed ellipsis.

Each arm ran through 41 scripted scenarios. In each set, 12 finished, 26 paused and 3 queried a pending call. Matching decisions are a consistency check on deterministic replay. These examples make no claim about physical task success or superiority over V5. See the [main results](https://github.com/StarCo-Lewis/scene-graph-task-planner#does-writing-rules-first-change-the-plan) or the [local protocol](EXPERIMENTS.md).

## Integration boundary

- [Planning and contracts](long_task/) use a limited task vocabulary. The [host](long_task/host.py) stores verified goals and pending calls. Its skill requests are previews only.
- [Local evidence](evidence.py) uses synthetic measurements and the existing [V4 room planner](../chen_room_recursive/planner/). V4 checks a simulated visit. No global scene update occurs.
- The [V5 hypothesis example](../chen_hypothesis_search/README.md), shared tool contracts and platform runtime are unchanged. The shared runtime retains its own setup and dependencies.

On this repository, `codex/chen-v6` carries the example and `codex/chen-v5` preserves the previous V5 commit.

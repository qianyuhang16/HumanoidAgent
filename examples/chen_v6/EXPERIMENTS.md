# V6 experiments

This release contains two independent offline examples. The first replays model drafts and simulates an execution host. The second tests a local spatial relation with synthetic depth. Only the second invokes the V4 room planner.

## Five-instruction replay

**Research question.** Does extracting rules before task decomposition change the plan or the decisions made under the same observations?

Each prompt receives the same instruction. Arm A asks for a compact decomposition. Arm B first requests instruction-grounded rules and then includes these in the decomposition prompt. Both arms use the same model settings, compiler, site contract, host and simulated scenarios. The optional rule pass and the hand-written contract are separate. **Arm A still uses the contract.**

The default replay reads [five instructions](./fixtures/commands.json) and [recorded proposals](./fixtures/proposals.json) from disk. Both files are checked against their SHA-256 digests. The fixture preserves the selected response fields, short task justifications, token counts and recorded durations from a text-only `qwen3.8-flash` experiment. It excludes raw HTTP envelopes and provider identifiers.

| Case | Required outcome, translated from the Chinese instruction | Example check |
| --- | --- | --- |
| 01 | Prepare seats and bottled water for three visitors. Keep the entrance and the center of the brown table clear. | Count existing seats before moving any. |
| 02 | Copy the blue and white cup arrangement to the brown table, then clear the long table when the demonstration can resume. | Check the source layout and readiness before clearing. |
| 03 | Store a bowl, discard the white carton, and move the large box to the mat. | Distinguish the carton from the box that must be kept. |
| 04 | Retrieve the borrowed cup and demonstrate a pouring motion. Leave the other cup in place. | Confirm which cup is missing. The site contract requires an empty-cup demonstration. |
| 05 | Shelve the bowl, move the empty box, and stage the blue cup without moving the white one. | Recheck the table after control returns from the box skill. |

### Results on the five development tasks

| Measure | Direct | Rules first |
| --- | ---: | ---: |
| Model calls | 5 | 10 |
| Tokens | 2,059 | 5,751 |
| Sum of request durations | 10.838 s | 21.790 s |
| Draft steps / dependencies | 15 / 3 | 15 / 5 |
| Compiled goals / dependencies | 12 / 5 | 12 / 5 |
| Skill previews across all scenarios | 87 | 87 |
| Scenario outcomes per arm · finished / paused / queried | 12 / 26 / 3 | 12 / 26 / 3 |

All five compiled pairs matched when task IDs were excluded. The host is deterministic, so matching decisions serve as a consistency check. Each arm ran the same 41 scripted scenarios, including lost replies, incorrect identities and stale observations. The simulator expected a pause or a query in many of these cases. Matching those expectations measures agreement with the test design. These cases were used during development, so they cannot establish how the planner will behave on unseen tasks.

### Quotation check

Only arm B is subject to the rule quotation check. A generated rule in case 01 abbreviates part of a sentence with an ellipsis. The strict check looks for a verbatim span in the command. Literal matching alone cannot establish that a rule is correct.

The strict run excludes that rule set, writes a review record for B/01, and returns status `1` by design. The default fixture run includes the supplemental case. Both fragments around the single ellipsis must occur uniquely and in order within one sentence. The recorded quote remains unchanged. The supplement is never silently enabled for new online requests.

| Matched subset | Direct tokens | Rule-first tokens | Direct duration | Rule-first duration |
| --- | ---: | ---: | ---: | ---: |
| Cases 02–05, strict | 1,608 | 4,602 | 8.448 s | 17.094 s |
| All five with case 01 supplement | 2,059 | 5,751 | 10.838 s | 21.790 s |

To verify the five individual draft differences, inspect the entries in `metrics.differences` in the paired summary. The comparison uses normalized actions, dependencies and search targets.

The durations sum the recorded API times for paired cases. They exclude rejected cases, local processing and queueing outside the original requests. For paired costs read `metrics.matched`. Whole-arm totals also include calls whose drafts were excluded.

### What is measured

The [compiler](./long_task/planning.py) maps proposed steps to a small set of operations, checks the instruction against the [site contract](./long_task/contracts.py), rejects unsupported effects, and adds required dependencies. A node with no prerequisites has `depends_on: null`. The compiler rejects duplicate, forward and cyclic dependencies. A model's short justification is recorded in the audit log and excluded from the plan.

The [replay](./compile.py) reloads the saved plan. The [host](./long_task/host.py) requests observations and previews a skill only when the current facts permit it. A completed skill still needs a matching observation of its effect. A lost reply leaves the original call pending. A repeated request for the next action returns a query for that ID. A skill preview is a simulated call. The simulator never invokes hardware.

![Three simulated outcomes for the same task. A fresh frame permits the last skill, a stale frame causes a pause, and an unanswered call causes a query.](figures/task-05.svg)

*The three rows use the same plan. The case names correspond to the trace files in each run.*

### Reproduce the comparison

Run from the repository root with Python 3.10 or later. Choose a new output directory for each run.

```bash
python -B -m examples.chen_v6 --out runs/v6-paired
python -B -m examples.chen_v6 --strict --out runs/v6-strict
```

### Read a run

| File under the output directory | Contents |
| --- | --- |
| `report.html` | Side-by-side drafts, links to the plans and audit records |
| `summary.json` | Selection criteria, costs, comparisons, checks and per-arm results |
| `A/05/qwen.json` | Compact proposal, without task justifications |
| `A/05/plan.json` | Task ID, offline authorization flag, contract and nodes |
| `A/05/logs/reasons.json` | Short model justifications kept apart from the plan |
| `A/05/logs/stale.json` | Example showing why repeated stale frames pause the run |
| `B/05/policy.json` | Model-written rules in the second arm |
| `checksums.json` | SHA-256 digests of the other output files |

Exit status `0` indicates a complete run with the expected checks. Status `1` indicates an excluded case or failed replay check. Status `2` indicates an input, cache, or setup error. Inspect the output before starting another run.

## Local support evidence

```bash
python -B -m examples.chen_v6 --evidence --out runs/v6-depth
```

![Synthetic depth evidence for a bowl above a table. An unseen spacer can produce the same measurements.](figures/local-evidence.svg)

*The dashed outline illustrates a possible hidden spacer. The illustrated height offset is within the 30 mm check.*

The synthetic observation names a pink bowl and a brown table but supplies no support ID. The explicit-only arm leaves the relation unresolved. The depth arm uses height and footprint consistency to propose a local pair. A V4 simulation then attempts to bind the bowl by label in a one-room scene, with no target ID injected. V4 checks that simulated visit. A pass does not independently verify physical support.

Inspect `summary.json` for both observations and 16 synthetic controls. A visible tray, a second plausible table, a wrong object, and missing depth are reasons to withhold a candidate. An invisible spacer is deliberately indistinguishable from the positive case. This counterexample limits what the measurements can establish. No global scene ID is assigned.

## Optional text requests

For a new, potentially billable study, configure `DASHSCOPE_API_KEY` in the calling environment. The following mode sends the five Chinese text instructions and generated rule context to DashScope Beijing, with up to 15 requests. Keep the cache private and outside the checkout. Use a new output path. No images or robot commands are sent.

```bash
python -B -m examples.chen_v6 --source online --acknowledge-live-api --cache ../v6-private-cache --out runs/v6-online
python -B -m examples.chen_v6 --source cached --cache ../v6-private-cache --out runs/v6-cached
```

The online mode reserves a directory before sending each request. A missing or invalid receipt stops the run without an automatic paid retry. Cached mode never contacts the provider. New replies may differ from the released fixtures. The default offline replays need neither an API key nor access to the provider.

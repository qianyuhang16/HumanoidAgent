# Offline release validation

## November 27 room-recursive release port

Native Windows Python 3.12.10: **129 tests passed**, 0 failures, 0 errors, 0 skips
(14.690 seconds). This includes the original 44 release tests and 85 V3/V4 tests.
The source lock covers 107 files, with no changed, missing or unlisted entries.
An independent copy under `runs/`, with no research workspace on `PYTHONPATH`, also
passed 129 tests (15.085 seconds) and its source lock. The release identifier is
`scene_graph_task_planner_release_20261127_room_nodes_v4`; original November 17
publication metadata is retained as historical provenance.

The V3/V4 tests run entirely inside this release tree using public synthetic inputs.
The V4 checks cover every-verdict attempt memory, success-only confirmed-state
updates, no planning ahead, via nodes, same-room visits, revisits, portal destination,
duplicate claims, evidence identity/digests, malformed timestamps and persistence
errors. The observer module port is exercised with a local test double.

The real public transport route is exercised with fake `urlopen` behind
`llm_transport.request_json -> release_backend.route`: default offline and unacknowledged
live routes refuse without invoking it; acknowledged model planning reaches the fake.
The V4 revisit test uses seven requests (one global binding plus two sets of three
local stages), saving the redundant global rebind. No API, network or hardware call
is made. The default observer shares simulated state and is not an independent sensor.

Run from the release root:

```bash
python -m unittest discover -s tests -v
python -m sgtp verify-lock
```

On Windows, set `TMP`, `TEMP` and `TMPDIR` to the same short writable directory if
your environment otherwise produces long temporary paths. Original release tests
remain enabled; their historical validation record follows.

## Original publication validation

The publication source was validated on November 17, 2026 using native Windows Python 3.12.10 in a separate short-path copy, outside the original research workspace. No dependency installation was required; jsonschema was not installed in this interpreter.

- **44 tests passed**, 0 failures, 0 errors, 0 skips; unittest reported 5.781 seconds.
- The environment inherited no model credentials or proxies. An independent guard blocked network operations and non-Python child processes, including inside the alignment subprocess. No external guard event occurred. The unit suite also deliberately verifies its in-process network stubs.
- The genuine copied three-stage worker completed a synthetic ordered visit 10 → 11 → 10. The topology handoff, ambiguous-target stop and closed-portal route stop passed.
- Default offline refusal and live use without acknowledgment/key produce explicit stops or preflight errors.
- Four local Git filter checks preserved a CRLF Python file and the catalogue bytes with core.autocrlf both true and false. The ignore rules exclude generated runs and .env while allowing .env.example. No remote, commit or global Git configuration was used.
- All catalogue profiles, source locks, copied-file provenance and the loaded-module paths were checked. This confirms tested entry-point closure, not every unused legacy API.
- An additional independent regression probe confirmed that changing the instruction under the same replay scope produces exit 3, incomplete, plan:null and usable_as_plan:false. Identical request bodies remain replayable.

A pre-publication release-only replay implementation matched plan scope without matching request identity. The additional probe exposed an old-answer reuse (10 → 11 → 10 for a newly requested single visit to 11). It was repaired before publication by binding every recorded response to the exact request-body SHA-256; the current format is sgtp_recorded_responses_v2. No semantic validators were relaxed.

These are offline software checks with explicitly synthetic response fixtures. They are not new model results, robot execution, navigation accuracy, a physical safety certification or a rerun of the historical study. Historical results and their limitations are documented separately in [results.md](results.md).

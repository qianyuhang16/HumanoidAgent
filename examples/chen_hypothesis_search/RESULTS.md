# V5 hypothesis search on D3-619

V5 tests whether an agent can bind an object missing from its initial scene graph by visiting a known surface and verifying a new observation. The prior contains 373 objects, 91 edges, and three eligible table or tabletop anchors. The runs used one explicitly declared planning region. Navigation and tabletop observations were simulated. Qwen proposals after the common first visit in the paired experiment came from live DashScope requests.

```mermaid
flowchart TD
    A[Task and known scene graph] --> B{Known target?}
    B -->|yes| V[V4 target visit]
    B -->|no| H[HUME hypothesis with Qwen]
    H --> F[Fast Downward approach and verify plan]
    F --> N[V4 visits the known anchor]
    N --> O[Observe the surface]
    O --> C{Verify target and support}
    C -->|confirmed| D[Add observed instance and support edge]
    D --> V
    C -->|refuted or uncertain| M[Record distinct verdict and evidence]
    M --> L{Untried anchor and budget?}
    L -->|yes| H
    L -->|no| S[Stop with no target binding]
```

## Does reversing the display order change the next visit?

Both arms replayed the same recorded Qwen proposal to inspect table 179. Each arm independently verified a complete, empty surface there. The next request offered two candidates with their original descriptions: 130, a rectangular tabletop, and 351, a wooden table surface. The reverse condition reordered the displayed candidates and updated the order label. The scene, prompts apart from this change and run-specific references, solver, and observation policy were held constant.

| Display after empty 179 | Bowl location | Subsequent visits and verdicts | Binding |
|---|---:|---|---:|
| 130, 351 | 130 | 130 confirmed | 373 |
| 130, 351 | 351 | 130 refuted, 351 confirmed | 373 |
| 351, 130 | 130 | 351 refuted, 130 confirmed | 373 |
| 351, 130 | 351 | 351 confirmed | 373 |

Qwen selected the first displayed candidate in all four post-feedback decisions. The display order changed which arm needed an extra inspection. Each condition had one run per arm, so these observations cannot establish a preference rate across new scenes or repeated samples. Both display conditions used the original Fast Downward executable.

## Other outcomes

- In the first live run, Qwen proposed 179 and verified the simulated bowl on that table in one visit.
- With the bowl moved to 351, the first submission returned HTTP 400 before a hypothesis was generated. In the successful rerun, incomplete coverage at 130 yielded `uncertain`, complete coverage at 179 yielded a refutation, and inspection of 351 confirmed the bowl.
- The new ID, 373, belongs to each independent run's scene copy. The same number across runs does not demonstrate cross-session object tracking.

The [machine-readable results](results_619.json) include the input hashes, exact HUME and Fast Downward revisions, action outcomes, and request counts and token usage for each condition. [Run the examples](README.md).

"""Compile, persist, reload and simulate one accepted proposal."""
import json
import time

from .storage import write_json
from .supervisor import DecisionError
from .long_task.planning import compile_plan, engineering_plan
from .long_task.proposal_schema import compact_draft
from .long_task.host import TaskRun
from .long_task.simulation import scenarios, simulate
from .long_task.assessment import assess, cross_checks, order_comparison

TITLES = ["Prepare seating", "Switch demonstration tables", "Clear the table",
          "Retrieve a borrowed cup", "Reset the demonstration"]


def elapsed(start):
    return round((time.perf_counter()-start)*1000, 3)


def run_one(out, number, proposal):
    folder = out / f"{number:02}"
    folder.mkdir()
    logs_dir = folder / "logs"
    logs_dir.mkdir()
    inst, draft = proposal["instruction"], proposal["draft"]
    task_id = "619-" + proposal["response_sha256"][:12]
    audit = dict(task_id=task_id, response_sha256=proposal["response_sha256"],
                 prompt_version=proposal.get("prompt_version", "unknown"))
    result = dict(id=f"{number:02}", title=TITLES[number-1], instruction=inst,
                  log_file=f"{number:02}/logs/reasons.json",
                  receipt={k:v for k,v in proposal.items() if k not in ("instruction", "draft")},
                  plan=None, trials=[], cross_checks={})
    start = time.perf_counter()
    try:
        compiled = compile_plan(inst, draft, audit=audit)
        plan = json.loads(json.dumps(engineering_plan(compiled, task_id), allow_nan=False))
        result["first"] = TaskRun(plan, task_id).next()
    except DecisionError as exc:
        audit["error"] = str(exc)
        write_json(logs_dir / "reasons.json", audit)
        result.update(first=dict(kind="replan_required", execution_authorized=False),
                      compile_ms=elapsed(start), simulation_ms=0)
        write_json(folder / "blocked.json", result["first"])
        return result
    result["compile_ms"] = elapsed(start)
    result.update(plan=plan, draft=compact_draft(draft), findings=compiled["findings"],
                  source_steps={n["key"]:n["source_steps"] for n in compiled["nodes"]},
                  non_dispatchable_steps=compiled["non_dispatchable_steps"])
    result["orders"] = order_comparison(compiled, result["draft"])
    write_json(logs_dir / "reasons.json", audit)
    write_json(folder / "qwen.json", result["draft"])
    write_json(folder / "plan.json", plan)
    write_json(folder / "without_observation.json", result["first"])
    # Persisted plan alone drives the rollout, without model text or audit data.
    plan = json.loads((folder / "plan.json").read_bytes())
    start = time.perf_counter()
    full = []
    for sc in scenarios(plan):
        checkpoint_file = logs_dir / (sc.key+"-after-box.json")

        def save_checkpoint(checkpoint):
            write_json(checkpoint_file, checkpoint)
            return json.loads(checkpoint_file.read_bytes())

        trace = simulate(plan, sc, task_id, checkpoint=save_checkpoint)
        trace["problems"] = assess(plan, trace)
        full.append(trace)
        write_json(logs_dir / (sc.key+".json"), trace)
        if checkpoint_file.exists():
            trace["checkpoint_file"] = checkpoint_file.relative_to(out).as_posix()
        logs = trace["state"]["log"]
        brief = {k:v for k,v in trace.items() if k not in ("state", "reason", "next")}
        brief.update(trace_file=f'{number:02}/logs/{sc.key}.json',
                     evidence_reads=sum(1 for ev in logs if ev["event"] == "request"
                                        and ev["request"]["kind"] in ("observe", "verify_effect")),
                     rejected=[err for ev in logs if ev["event"] == "observation_rejected"
                               for err in ev["reasons"]])
        result["trials"].append(brief)
    result["cross_checks"] = cross_checks(plan, full)
    result["simulation_ms"] = elapsed(start)
    return result

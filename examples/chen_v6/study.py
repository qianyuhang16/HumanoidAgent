"""Pair direct and rule-first drafts before applying a common offline host."""
from .compile import TITLES, run_one
from .long_task.assessment import aggregate
from .long_task.policy_ab import check_rules, compare, guided_request, rule_request, split_draft
from .long_task.proposals import commands, request_for
from .storage import write_json
from .supervisor import DecisionError


def collect(text_source, number, text, guided, supplement):
    """Only a single instruction and its own rule proposal enter the guided prompt."""
    row = dict(calls=[])
    def ask(stage, request):
        before = text_source.sent
        answer = text_source.obtain(number, stage, request)
        row["calls"].append(dict(stage=stage, new=text_source.sent != before,
                                 **{k:v for k,v in answer.items() if k != "draft"}))
        return answer

    if guided:
        answer = ask("policy", rule_request(text))
        review = [] if supplement else None
        try:
            policy = check_rules(text, answer["draft"], quote_review=review)
        except DecisionError as err:
            row.update(status="review", error=str(err))
            return row, None
        if review:
            row["quote_review"] = review
        row["policy"] = policy
        result = ask("guided", guided_request(text, policy))
    else:
        result = ask("direct", request_for(text))
    try:
        row["draft"] = split_draft(result["draft"], {})
    except DecisionError as err:
        row.update(status="review", error=str(err))
        return row, None
    row["status"] = "ok"
    return row, dict(result, instruction=text, prompt_version="rule-first" if guided else "direct")


def _plan_body(trial):
    return {k:v for k,v in trial["plan"].items() if k != "task_id"}


def _rollout(trial):
    return [(r["scenario"], r["synthetic_changes"], r["synthetic_faults"], r["action_previews"],
             r["outcome"], r["completed"], r["verified_previews"]) for r in trial["trials"]]


def run_study(out, source, *, supplement=None):
    rows = []
    results = {"A": [], "B": []}
    for side in results:
        (out / side).mkdir()
    for number, text in enumerate(commands(), 1):
        row = dict(id=f"{number:02}", title=TITLES[number-1], instruction=text)
        paired = []
        for side in results:
            arm, proposal = collect(source, number, text, side == "B", row["id"] == supplement)
            row[side] = arm
            folder = out / side / row["id"]
            if not proposal:
                folder.mkdir()
                write_json(folder / "review.json", arm)
                continue
            trial = run_one(out / side, number, proposal)
            results[side].append(trial)
            if "policy" in arm:
                write_json(folder / "policy.json", arm["policy"])
            if trial["plan"]:
                paired.append(trial)
            arm["compiled"] = bool(trial["plan"])
        if len(paired) == 2:
            a, b = paired
            row["comparison"] = dict(same_except_task_id=_plan_body(a) == _plan_body(b),
                                     identical_rollout=_rollout(a) == _rollout(b),
                                     scenarios=len(a["trials"]))
        rows.append(row)
    arms = {side:dict(metrics=aggregate(trials), cases=trials) for side, trials in results.items()}
    metrics = compare(rows)
    paired = [row["comparison"] for row in rows if "comparison" in row]
    metrics.update(plan_pairs=len(paired), same_plans=sum(p["same_except_task_id"] for p in paired),
                   matched_scenarios=sum(p["scenarios"] for p in paired if p["identical_rollout"]))
    return dict(mode=source.mode, model_requests=source.sent, robot_calls=0, execution_authorized=False,
                supplement=supplement, metrics=metrics, cases=rows, arms=arms)

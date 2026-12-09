"""Executable propositional inspection model; predictions and evidence stay separate."""

UNKNOWN = "Unknown"
INITIAL = {"arrival_verified": False, "capture_available": False, "target_exists": UNKNOWN,
           "supported_at_anchor": UNKNOWN}
OPERATORS = {
    "navigate_anchor": {"requires": {}, "sets": {"arrival_verified": True}},
    "observe_surface": {"requires": {"arrival_verified": True}, "sets": {"capture_available": True}},
    "verify_support": {"requires": {"arrival_verified": True, "capture_available": True},
                       "branches": {
                           "success": {"supported_at_anchor": True, "target_exists": True},
                           "failure": {"supported_at_anchor": False},
                           "uncertain": {"supported_at_anchor": UNKNOWN}}},
}


def advance(state, operator, conclusion=None):
    op = OPERATORS[operator]
    if any(state[k] != v for k, v in op["requires"].items()):
        raise ValueError(f"unmet search preconditions for {operator}")
    return {**state, **(op["branches"][conclusion] if "branches" in op else op["sets"])}


def positive_plan():
    predicted = INITIAL.copy()
    trace = []
    for action in OPERATORS:
        predicted = advance(predicted, action, "success")
        trace.append({"action": action, "predicted_state": predicted})
    return {"initial": INITIAL, "operators": OPERATORS, "conditional_positive_branch": trace}

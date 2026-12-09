"""Paired 619 surface search: one seed proposal, two worlds with different bowl tables.

Arm A hides a synthetic white bowl on table 130, arm B on table 351; the other two
known tables are observed complete and empty. Each arm starts from the same
recorded Qwen round-1 proposal (anchor179, ``fixtures/seed_619_round1.json``),
replayed once and only if the current request body has the recorded digest. Only
the model text is replayed. Round 1 is then verified in the current world by V4,
the native camera/verification tools and Fast Downward (179 is empty). Every later
hypothesis is an ``update_hypotheses`` call through QwenPolicy/DashScopeClient:
online, or a stub model with ``--self-test``. Arms share no conversation, world,
memory or feedback.

``--reverse-display`` keeps the seed request verbatim. After the seed round it
shows known_inspectable_anchors and untried_locations in descending source ID,
labelled as such. PDDL objects, solver and all other prompt fields are unchanged.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from . import qwen
from .runner import run
from .search import inventory, load_scene

SEED_FILE = Path(__file__).resolve().parent / "fixtures" / "seed_619_round1.json"
ARMS = {"A_bowl_130": 130, "B_bowl_351": 351}
TABLES = (130, 179, 351)
SEED_ANCHOR = 179
BOWL_EXTENT = [.15, .15, .08]  # same parameters as the runner's fixture bowl
ASCENDING = "ascending source_id; carries no preference"
DESCENDING = "descending source_id; carries no preference"
ENVIRONMENT = {"scene_dir": "V5_SCENE_DIR", "hume_root": "V5_HUME_ROOT",
               "fast_downward": "V5_FAST_DOWNWARD"}


def read(path):
    return json.loads(Path(path).read_bytes())


def save(path, document):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2)


def canonical_sha256(body):
    data = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def world_for(scene, bowl_table):
    nodes = {n["id"]: n for n in scene["nodes"]}
    world = {table: {"coverage": "complete", "detections": []} for table in TABLES}
    cx, cy, cz = nodes[bowl_table]["bbox_center"]
    top = cz + nodes[bowl_table]["bbox_extent"][2] / 2
    world[bowl_table]["detections"].append({
        "track": "camera-track-A", "category": "bowl", "color": "white", "support_id": bowl_table,
        "bbox_center": [round(cx, 6), round(cy, 6), round(top + BOWL_EXTENT[2] / 2, 6)],
        "bbox_extent": list(BOWL_EXTENT),
        "geometry_source": "synthetic_fixture_placed_on_anchor_bbox_top"})
    return world


class SeedThenModel:
    """Call 1 replays the fixture text if the request digest matches; later calls use ``model``."""

    def __init__(self, model, model_label, seed=None):
        self.seed = seed or read(SEED_FILE)
        self.model, self.model_label, self.log = model, model_label, []

    def __call__(self, body, headers, timeout):
        call = len(self.log) + 1
        if call == 1:
            digest = canonical_sha256(json.loads(body))
            same = digest == self.seed["request_body_sha256_canonical"]
            self.log.append({"call": 1, "source": "seed_replay_of_recorded_qwen_response",
                             "fixture": self.seed["fixture"], "request_sha256_canonical": digest,
                             "request_identical_to_recorded": same, "network": False,
                             "note": "model text only; no recorded observation is reused"})
            if not same:
                raise ValueError("seed request differs from the recorded request; not replaying")
            message = {"role": "assistant", "content": self.seed["assistant_content"]}
            return 200, json.dumps({"choices": [{"message": message}], "usage": None,
                                    "seed_replay": self.seed["fixture"]}).encode("utf-8")
        self.log.append({"call": call, "source": self.model_label,
                         "network": self.model_label == "online_dashscope"})
        return self.model(body, headers, timeout)


def stub_model(body, headers, timeout):
    """Self-test only: the first untried location in the order the last request shows."""
    messages = json.loads(body)["messages"]
    listed = messages[-1]["content"].rsplit("'untried_locations': [", 1)[1].split("]", 1)[0]
    location = re.findall(r"anchor\d+", listed)[0]
    hid = "h%d" % (sum(m["role"] == "assistant" for m in messages) + 1)
    hypothesis = [{"id": hid, "type": "object_existance", "description": f"white bowl on {location}",
                   "content": {"bowl1": ["(Obj bowl1)", "(Is bowl1 bowl)", "(White bowl1)",
                                         f"(At bowl1 {location})"]},
                   "condition": "", "verification condition": "(At ?o ?l)"}]
    text = "Justification: self-test stub.\n```json\n" + json.dumps(hypothesis) + "\n```"
    return 200, json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}],
                            "usage": None}).encode()


class ReversedAfterSeed(qwen.QwenPolicy):
    """Display order only. The seed request (no feedback yet) stays verbatim."""

    def display_order(self, listed, untried):
        if not self.feedback_rows:
            return super().display_order(listed, untried)
        return list(reversed(listed)), list(reversed(untried)), DESCENDING


def arm_report(out, summary, sources, reverse_display):
    rounds, failures = [], []
    for index, (r, source) in enumerate(zip(summary["rounds"], sources), 1):
        selection = read(out / r["hypothesis_id"] / "hypothesis.json")["selection"]
        sent = selection["observation_sent"]
        rounds.append({"hypothesis_id": r["hypothesis_id"], "anchor_id": r["anchor_id"],
                       "proposal_source": source["source"],
                       "generator_method": selection["generator_method"],
                       "solver": selection["solver"], "verify_action": selection["actions"][-1],
                       "displayed_ordering": sent["ordering"],
                       "displayed_untried_locations": sent["untried_locations"],
                       "conclusion": r.get("conclusion"), "reason": r.get("reason")})
        # The displayed order must agree in the saved selection and the sent body.
        expected = DESCENDING if reverse_display and index > 1 else ASCENDING
        text = read(out / "model_calls" / f"call-{index:02d}.request.json")["body"]["messages"][-1]["content"]
        shown = sent["untried_locations"]
        if (sent["ordering"] != expected or f"'ordering': '{expected}'" not in text
                or f"'untried_locations': {shown!r}" not in text
                or shown != sorted(shown, key=lambda s: int(s[6:]), reverse=expected == DESCENDING)):
            failures.append(f"round {index}: displayed order differs from {expected}")
    responses = [{"file": p.name, **{k: read(p).get(k) for k in ("http_status", "usage")}}
                 for p in sorted((out / "model_calls").glob("call-*.response.json"))]
    return {"status": summary["status"], "stop": summary.get("stop"), "rounds": rounds,
            "binding": summary.get("binding"), "call_sources": sources,
            "responses": responses}, failures


def run_pair(scene_dir, hume_root, fast_downward, out, model, label, *, model_id="qwen3.8-flash",
             reverse_display=False, max_attempts=3, expect=None):
    """Run both arms. ``fast_downward=None`` uses the example's plan reader (tests only)."""
    seed = read(SEED_FILE)
    scene, start, basis = load_scene(scene_dir, True)
    if scene["hashes"] != seed["scene_hashes"]:
        raise ValueError("scene files differ from the graph the seed was recorded on")
    _, anchors, _ = inventory(scene)
    if sorted(a.id for a in anchors) != list(TABLES):
        raise ValueError(f"expected known tables {TABLES}, found {[a.id for a in anchors]}")
    captions = {n["id"]: n.get("caption", "") for n in scene["nodes"]}
    policy_class = ReversedAfterSeed if reverse_display else qwen.QwenPolicy
    out.mkdir(parents=True, exist_ok=False)
    paired = {"mode": label, "seed": {"fixture": seed["fixture"], "anchor_id": SEED_ANCHOR,
                                      "replayed_once_per_arm_as_round_1": True},
              "display": "descending_after_seed" if reverse_display else "ascending",
              "model": model_id, "source_hashes": scene["hashes"],
              "solver": "FastDownwardSolver" if fast_downward else "InspectionPlanReader",
              "arms": {}}
    failures = []
    for arm, bowl_table in ARMS.items():
        world = world_for(scene, bowl_table)
        save(out / f"{arm}.world.json", {str(k): v for k, v in world.items()})
        sender = SeedThenModel(model, label, seed)
        policy = policy_class(hume_root, model_id, out / arm / "model_calls",
                              {a.id: captions[a.id] for a in anchors},
                              fast_downward=fast_downward, send=sender, max_rounds=max_attempts)
        summary = asyncio.run(run(scene, start, basis, "white bowl", out / arm, world,
                                  limit=max_attempts, policy=policy))
        save(out / arm / "call_sources.json", sender.log)
        report, problems = arm_report(out / arm, summary, sender.log, reverse_display)
        report["hidden_bowl_table"] = bowl_table
        paired["arms"][arm] = report
        failures += [f"{arm}: {p}" for p in problems]
        first = report["rounds"][0] if report["rounds"] else {}
        if (first.get("anchor_id"), first.get("conclusion")) != (SEED_ANCHOR, "failure"):
            failures.append(f"{arm}: seed round did not verify 179 as a complete-empty failure")
        if summary["status"] == "error":
            failures.append(f"{arm}: {summary.get('stop')}")
        if expect:
            order = expect(bowl_table)
            if ([r["anchor_id"] for r in report["rounds"]] != order
                    or (summary.get("binding") or {}).get("basis") != "verified_discovery"):
                failures.append(f"{arm}: self-test expected {order} then a verified binding")
    paired["checks_failed"] = failures
    save(out / "paired_summary.json", paired)
    return paired


def stub_expectation(reverse_display):
    order = [351, 130] if reverse_display else [130, 351]
    return lambda table: [SEED_ANCHOR, *order[:order.index(table) + 1]]


def block_network():
    def guard(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "urllib.Request"):
            raise PermissionError(f"self-test blocks network: {event}")
    sys.addaudithook(guard)


def main():
    parser = argparse.ArgumentParser(description="Paired 619 surface search (see module docstring)")
    parser.add_argument("--out", type=Path, required=True, help="fresh directory")
    parser.add_argument("--self-test", action="store_true",
                        help="stub model after the seed round; no network; real Fast Downward")
    parser.add_argument("--reverse-display", action="store_true",
                        help="after the seed round, show anchors/locations in descending ID")
    parser.add_argument("--qwen-model", default="qwen3.8-flash",
                        help="must match the seed's model for the seed digest to match")
    parser.add_argument("--max-attempts", type=int, default=3)
    for name, env in ENVIRONMENT.items():
        value = os.environ.get(env)
        parser.add_argument("--" + name.replace("_", "-"), type=Path,
                            default=Path(value) if value else None, help=f"or env {env}")
    args = parser.parse_args()
    for name, env in ENVIRONMENT.items():
        path = getattr(args, name)
        if path is None or not path.exists():
            parser.error(f"--{name.replace('_', '-')} (or {env}) must name an existing path")
    if args.out.exists():
        parser.error(f"{args.out} already exists")
    if not 1 <= args.max_attempts <= 3:
        parser.error("--max-attempts must be 1..3")
    if args.self_test:
        block_network()
        os.environ[qwen.KEY_ENV] = "self-test-placeholder-not-a-key"
        model, label = stub_model, "self_test_stub_model"
    else:
        if not os.environ.get(qwen.KEY_ENV, "").strip():
            parser.error(f"{qwen.KEY_ENV} is not set")
        model, label = qwen.urllib_send, "online_dashscope"
    try:
        paired = run_pair(args.scene_dir, args.hume_root, args.fast_downward, args.out, model, label,
                          model_id=args.qwen_model, reverse_display=args.reverse_display,
                          max_attempts=args.max_attempts,
                          expect=stub_expectation(args.reverse_display) if args.self_test else None)
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    for arm, report in paired["arms"].items():
        trail = ", ".join(f"{r['anchor_id']}:{r['conclusion']}({r['proposal_source']})"
                          for r in report["rounds"])
        print(f"{arm}: {report['status']} stop={report['stop']} rounds=[{trail}]")
    print(json.dumps({"paired_summary": str(args.out / "paired_summary.json"),
                      "checks_failed": paired["checks_failed"]}, ensure_ascii=False))
    return 1 if paired["checks_failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Release CLI for the room-recursive planners (symbolic, offline by default).

``room-nodes``     v4 node loop: plan ONE node in the current room, write its
                   engineering JSON, dispatch it to an execution adapter, observe,
                   verify, record the attempt in task memory, and only on success
                   advance confirmed state and plan the next node.
``room-segments``  v3 aggregate segment planner (one combined symbolic plan),
                   kept for comparison with the node loop and historical results.

Defaults are release-owned and synthetic: the ``sgtp.toy`` base scene (rooms
a-b-c and b-d, built in memory with its computed overlay), start room
``region_a``, the formal catalogue ``catalogues/skill_catalogue_v0_3_2.release.json``,
the deterministic ``local`` planning backend and, for ``room-nodes``, the symbolic
simulated executor/observer. None of them contacts a model, a network or a robot.

``--backend model`` uses the copied OpenAI-compatible request builder. Its requests
go through the release transport (``llm_transport.request_json`` ->
``release_backend.route``), so the same live authorization as ``plan --backend
live`` applies: ``--acknowledge-live-api``, ``--model``, ``--base-url`` and
``--api-key-env`` naming a non-empty variable. Live requests may incur charges;
there is no retry and no fallback to or from another backend.

Exit codes: 0 completed (v4) / complete plan (v3), 3 controlled stop with
``plan: null`` in the root engineering JSON, 2 usage or input error.
"""

import contextlib
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import uuid

from embodied_pipeline import _legacy, _release
from embodied_pipeline.room_recursive import node_adapters_v4 as adapters
from embodied_pipeline.room_recursive import node_loop_v4 as loop
from embodied_pipeline.room_recursive import segment_model_backend_v3 as model_backend
from embodied_pipeline.room_recursive import segment_planner_v3 as planner

from . import toy

DEFAULT_LIBRARY = _release.CATALOGUE_DIR / "skill_catalogue_v0_3_2.release.json"
BUILTIN_SCENE = "builtin:sgtp_toy_scene_base"
SCENE_FILES = ("scene_graph.json", "scene_graph_edges.json")
VIA_RE = re.compile(r"^(visit_\d{3})@([^=]+)=(.+?)(?:#(\d+))?$")
FAULTS = ("fail", "unknown", "stall_at_door", "wrong_object", "no_observation")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def display_path(path):
    """Release-relative path when inside the release, otherwise as the user gave it."""
    path = Path(path)
    try:
        return path.resolve().relative_to(_release.RELEASE_ROOT).as_posix()
    except ValueError:
        return str(path)


def _sha_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def builtin_scene():
    """The release toy scene (base variant) with its computed overlay; synthetic."""
    nodes, edges = toy.nodes("base"), toy.edges()
    graph_sha = _sha_text(toy._dump(nodes))
    edges_sha = _sha_text(toy._dump(edges))
    overlay = toy.overlay(nodes, graph_sha, edges_sha, "base")
    return {"nodes": nodes, "edges": edges, "overlay": overlay,
            "hashes": {"scene_graph.json": graph_sha, "scene_graph_edges.json": edges_sha,
                       "overlay": _sha_text(toy._dump(overlay))}}


def load_scene(scene_dir, overlay_path):
    if scene_dir is None and overlay_path is None:
        return builtin_scene()
    if scene_dir is None or overlay_path is None:
        raise ValueError("--scene-dir and --overlay must be given together")
    scene_dir = Path(scene_dir)
    hashes = {name: sha256_file(scene_dir / name) for name in SCENE_FILES}
    hashes["overlay"] = sha256_file(overlay_path)
    return {"nodes": read_json(scene_dir / "scene_graph.json"),
            "edges": read_json(scene_dir / "scene_graph_edges.json"),
            "overlay": read_json(overlay_path), "hashes": hashes}


def scene_source(args):
    if args.scene_dir is None:
        return BUILTIN_SCENE
    return {"scene_dir": display_path(args.scene_dir), "overlay": display_path(args.overlay)}


def start_region(args):
    if args.start_region:
        return args.start_region
    if args.scene_dir is None:
        return toy.START_REGION
    raise ValueError("--start-region is required with --scene-dir")


def parse_via(values):
    intents = []
    for value in values or []:
        match = VIA_RE.match(value.strip())
        if not match:
            raise ValueError("--via must be VISIT@REGION=PHRASE[#OBJECT_ID]: " + value)
        intents.append({"visit_event_id": match.group(1), "region_id": match.group(2).strip(),
                        "phrase": match.group(3).strip(),
                        "object_id": int(match.group(4)) if match.group(4) else None})
    return intents


def _factory(value, label):
    module_name, sep, attribute = value.rpartition(":")
    if not sep or not module_name or not attribute:
        raise ValueError(label + " must name module:factory")
    try:
        return getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as exc:
        raise ValueError(label + " " + value + ": " + type(exc).__name__ + ": " + str(exc))


def check_live_options(args):
    """Same authorization as ``plan --backend live``; refuses before any output."""
    if args.backend != "model":
        if args.acknowledge_live_api:
            raise ValueError("--acknowledge-live-api is only meaningful with --backend model")
        return
    if not args.acknowledge_live_api:
        raise ValueError("--backend model requires --acknowledge-live-api; no request made")
    missing = [flag for flag, value in (("--model", args.model), ("--base-url", args.base_url),
                                        ("--api-key-env", args.api_key_env)) if not value]
    if missing:
        raise ValueError("--backend model requires " + ", ".join(missing))
    if not os.environ.get(args.api_key_env, "").strip():
        raise ValueError("Environment variable " + args.api_key_env
                         + " is empty; no request made")
    if type(args.max_model_requests) is not int or args.max_model_requests < 1:
        raise ValueError("--max-model-requests must be a positive integer")


def make_backend(args, out_dir):
    recorded = read_json(args.bindings) if args.bindings else None
    if args.backend == "local":
        return planner.LocalBackend(recorded)
    if args.backend == "model":
        return model_backend.ModelBackend(
            out_dir, model=args.model, base_url=args.base_url, api_key_env=args.api_key_env,
            timeout=args.request_timeout, max_requests=args.max_model_requests,
            recorded_bindings=recorded)
    return _factory(args.backend, "--backend")(recorded_bindings=recorded)


@contextlib.contextmanager
def transport_environment(args, out_dir):
    """Select the release transport's ``live`` route for --backend model only.

    The model backend calls the vendored ``llm_transport.request_json``, which asks
    ``release_backend.route`` first. Outside this context the release default is
    ``offline`` and every request is refused. The previous environment is restored.
    """
    if args.backend != "model":
        yield None
        return
    backend = _legacy.load("release_backend")
    settings = {backend.BACKEND_ENV: "live", backend.ACK_ENV: "1",
                backend.LOG_ENV: str(Path(out_dir).resolve() / "backend_log.jsonl")}
    saved = {key: os.environ.get(key) for key in settings}
    os.environ.update(settings)
    try:
        yield "release_backend live (acknowledged), log backend_log.jsonl"
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _prepare(args):
    out_dir = Path(args.out_dir)
    if out_dir.exists():
        raise FileExistsError("--out-dir must not exist: " + str(out_dir))
    check_live_options(args)
    scene = load_scene(args.scene_dir, args.overlay)
    library = read_json(args.skill_library)
    planner.catalogue_skills(library)  # contract check before anything is written
    return out_dir, scene, library, start_region(args), parse_via(args.via)


def cmd_room_segments(args):
    """v3 aggregate segment plan (comparison baseline); exit 0 complete, 3 stopped."""
    out_dir, scene, library, start, intents = _prepare(args)
    backend = make_backend(args, out_dir)
    out_dir.mkdir(parents=True)
    task = {"record_id": args.record_id or "rr_v3_0001", "scene_id": args.scene_id,
            "instruction": args.instruction, "visits": args.visit, "local_intents": intents}
    with transport_environment(args, out_dir) as route:
        document = planner.plan_task(task, scene, backend, library, start)
    document["input_sha256"] = dict(scene["hashes"],
                                    skill_library=sha256_file(args.skill_library))
    document["release_version"] = _release.RELEASE_VERSION
    document["skill_library_path"] = display_path(args.skill_library)
    document["scene_source"] = scene_source(args)
    document["model_transport_route"] = route
    if args.scene_dir is not None:
        if load_scene(args.scene_dir, args.overlay)["hashes"] != scene["hashes"]:
            document.update(plan=None, usable_as_plan=False,
                            artifact_completeness="incomplete",
                            stop={"stage": "input_integrity", "stop_reason": "inputs_changed"})
    evidence = document.pop("evidence")
    write_new(out_dir / "segment_evidence.json", evidence)
    document["evidence_file"] = "segment_evidence.json"
    write_new(out_dir / "engineering_plan.json", document)
    print(json.dumps({"out_dir": str(out_dir),
                      "artifact_completeness": document["artifact_completeness"],
                      "stop": document["stop"],
                      "steps": None if document["plan"] is None
                      else document["plan"]["step_count"],
                      "model_requests_made": document["backend"].get("model_requests_made")},
                     ensure_ascii=False))
    return 0 if document["usable_as_plan"] else 3


def custom_adapter(value, args):
    if not args.acknowledge_adapter_code:
        raise ValueError("module adapters execute supplied code; use --acknowledge-adapter-code")
    if not args.dispatch_registry:
        raise ValueError("module adapters require --dispatch-registry")
    if not value.rpartition(":")[0]:
        raise ValueError("adapter must be simulated, replay:FILE or module:factory")
    return _factory(value, "adapter")()


def cmd_room_nodes(args):
    """v4 node loop; exit 0 completed in the stated evidence scope, 3 stopped."""
    if args.max_polls < 0:
        raise ValueError("--max-polls must be nonnegative")
    record_id = args.record_id
    if not record_id:
        if args.executor != "simulated" or args.observer != "simulated":
            raise ValueError("replay/external adapters require an explicit stable --record-id")
        record_id = "rr_v4_" + uuid.uuid4().hex
    out, scene, library, start, intents = _prepare(args)
    faults = {}
    for text in args.sim_fault or []:
        node, sep, kind = text.partition("=")
        if not sep or kind not in FAULTS or not node.startswith("node_"):
            raise ValueError("--sim-fault must be node_NNN=" + "|".join(FAULTS))
        faults[node] = kind
    if faults and args.executor != "simulated":
        raise ValueError("--sim-fault requires the simulated executor")
    if args.executor == "simulated":
        executor = adapters.SimulatedExecutor(start, faults)
    elif args.executor.startswith("replay:"):
        executor = adapters.ReplayExecutor(read_json(args.executor[7:]))
    else:
        executor = custom_adapter(args.executor, args)
    if args.observer == "simulated":
        if args.executor != "simulated":
            raise ValueError("simulated observer requires simulated executor")
        observer = adapters.SimulatedObserver(executor)
    elif args.observer.startswith("replay:"):
        observer = adapters.ReplayObserver(read_json(args.observer[7:]))
    else:
        observer = custom_adapter(args.observer, args)
    verifier = (adapters.ArrivalVerifier() if args.verifier == "arrival"
                else custom_adapter(args.verifier, args))
    backend = make_backend(args, out)
    task = {"record_id": record_id, "scene_id": args.scene_id,
            "instruction": args.instruction, "visits": args.visit, "local_intents": intents}
    with transport_environment(args, out) as route:
        doc = loop.run_task(task, scene, backend, library, start, out, executor, observer,
                            verifier, args.dispatch_registry, args.max_polls)
    write_new(out / "release_run.json", {
        "release_version": _release.RELEASE_VERSION,
        "command": "room-nodes", "record_id": record_id,
        "scene_source": scene_source(args), "model_transport_route": route,
        "skill_library_path": display_path(args.skill_library),
        "input_sha256": dict(scene["hashes"], skill_library=sha256_file(args.skill_library)),
        "backend": doc["backend"], "execution_mode": executor.mode,
        "root_artifact_kind": "execution_session_report_not_combined_plan"})
    print(json.dumps({"out_dir": str(out), "record_id": record_id,
                      "artifact_completeness": doc["artifact_completeness"],
                      "stop": doc["stop"],
                      "completed_nodes": len(doc["partial_evidence"]["completed_nodes"]),
                      "recorded_attempts": doc["partial_evidence"]["recorded_attempts"],
                      "execution_mode": executor.mode, "scene_source": scene_source(args),
                      "model_transport_route": route}, ensure_ascii=False))
    return 0 if doc["stop"] is None else 3


def add_common_options(parser):
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--instruction",
                      help="Controlled template, e.g. 'First, go to the red marker; then go "
                           "to the blue marker; finally, return to the red marker.'")
    task.add_argument("--visit", nargs="+", help="Ordered visit phrases, e.g. 'red marker'")
    parser.add_argument("--via", action="append",
                        help="User-requested local stop VISIT@REGION=PHRASE[#OBJECT_ID]; "
                             "repeatable")
    parser.add_argument("--start-region", default=None,
                        help="Default region_a for the built-in toy scene; required otherwise")
    parser.add_argument("--out-dir", required=True, help="New directory (must not exist)")
    parser.add_argument("--scene-dir", default=None,
                        help="Directory with scene_graph.json and scene_graph_edges.json; "
                             "default: built-in synthetic toy scene")
    parser.add_argument("--overlay", default=None,
                        help="Topology overlay JSON; required with --scene-dir")
    parser.add_argument("--skill-library", default=str(DEFAULT_LIBRARY))
    parser.add_argument("--backend", default="local",
                        help="local (default, deterministic, not a model, offline), model "
                             "(live, needs --acknowledge-live-api) or module:factory")
    parser.add_argument("--bindings", default=None,
                        help="JSON {visit_event_id: bind-next document}; validated like any "
                             "other global binding proposal")
    parser.add_argument("--acknowledge-live-api", action="store_true",
                        help="Required with --backend model; may incur provider charges")
    parser.add_argument("--model", default=None, help="Model id (--backend model only)")
    parser.add_argument("--base-url", default=None,
                        help="OpenAI-compatible base URL ending in /v1 (--backend model only)")
    parser.add_argument("--api-key-env", default=None,
                        help="Name of the environment variable holding the key")
    parser.add_argument("--request-timeout", type=float, default=180.0)
    parser.add_argument("--max-model-requests", type=int, default=40)
    parser.add_argument("--record-id", default=None)
    parser.add_argument("--scene-id", default=None)


def add_node_options(parser):
    parser.add_argument("--executor", default="simulated",
                        help="simulated (default), replay:FILE or module:factory")
    parser.add_argument("--observer", default="simulated",
                        help="simulated (default), replay:FILE or module:factory; the factory "
                             "returns an object with observe(command)")
    parser.add_argument("--verifier", default="arrival",
                        help="arrival or module:factory returning serialized/native ToolResult")
    parser.add_argument("--acknowledge-adapter-code", action="store_true",
                        help="Required for module adapters; not robot permission")
    parser.add_argument("--dispatch-registry",
                        help="Persistent claims directory; default: out-dir parent/"
                             ".node_v4_dispatch_claims. Never delete to retry an unknown action.")
    parser.add_argument("--max-polls", type=int, default=10)
    parser.add_argument("--sim-fault", action="append",
                        help="node_NNN=" + "|".join(FAULTS) + "; repeatable")

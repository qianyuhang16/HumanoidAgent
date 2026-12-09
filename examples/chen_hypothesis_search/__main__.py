import argparse
import asyncio
import json
from pathlib import Path

from .runner import fixture_surfaces, run
from .search import inventory, load_scene
from .upstream import UpstreamPolicy


def main():
    parser = argparse.ArgumentParser(description="Offline V5 tabletop hypothesis search")
    parser.add_argument("--out", type=Path, required=True, help="fresh output directory")
    parser.add_argument("--scene-dir", type=Path, help="external 619 node and edge JSON directory")
    parser.add_argument("--declare-single-region", action="store_true")
    parser.add_argument("--target", default="white bowl", help="known source label or white bowl")
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--world", type=Path, help="observer-only synthetic surface captures JSON")
    parser.add_argument("--hume-root", type=Path, help="local author checkout; injected offline completions")
    parser.add_argument("--fast-downward", type=Path, help="local Fast Downward driver (requires --hume-root)")
    parser.add_argument("--qwen-model", help="DashScope model ID; enables paid online hypothesis "
                        "requests (key from DASHSCOPE_API_KEY, requires --hume-root, <=3 rounds)")
    parser.add_argument("--qwen-timeout", type=float, default=60.0)
    args = parser.parse_args()
    if args.fast_downward and not args.hume_root:
        parser.error("--fast-downward requires --hume-root")
    if args.qwen_model is not None:
        if not args.hume_root:
            parser.error("--qwen-model requires --hume-root")
        if not 1 <= args.max_attempts <= 3:
            parser.error("--qwen-model allows at most 3 rounds")
    try:
        scene, start, basis = load_scene(args.scene_dir, args.declare_single_region)
        surfaces = ({int(k): v for k, v in json.loads(args.world.read_bytes()).items()}
                    if args.world else fixture_surfaces(args.scene_dir is not None,
                                                        graph_hash=scene["hashes"].get("scene_graph.json")))
        if args.out.exists():
            raise ValueError(f"{args.out} already exists")
        if args.qwen_model is not None:
            from .qwen import QwenPolicy
            _, anchors, _ = inventory(scene)
            captions = {n["id"]: n.get("caption", "") for n in scene["nodes"]}
            policy = QwenPolicy(args.hume_root, args.qwen_model, args.out / "model_calls",
                                {a.id: captions[a.id] for a in anchors},
                                fast_downward=args.fast_downward, timeout=args.qwen_timeout,
                                max_rounds=args.max_attempts)
        elif args.hume_root:
            policy = UpstreamPolicy(args.hume_root, fast_downward=args.fast_downward)
        else:
            policy = None
        result = asyncio.run(run(scene, start, basis, args.target.strip().lower(), args.out,
                                 surfaces, limit=args.max_attempts, policy=policy))
    except (OSError, RuntimeError, ImportError, ValueError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"summary": str(args.out / "summary.json"), "status": result["status"],
                      "stop": result.get("stop")}))
    return {"completed": 0, "error": 4}.get(result["status"], 3)


if __name__ == "__main__":
    raise SystemExit(main())

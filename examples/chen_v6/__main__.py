"""Two offline experiments. Network access requires an explicit, separate opt-in."""
import argparse
from pathlib import Path
import sys

from .providers import TextSource
from .report import render
from .storage import seal, write_json
from .study import run_study


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="A new output directory")
    p.add_argument("--evidence", action="store_true", help="Run the synthetic depth and V4 verification example")
    p.add_argument("--source", choices=("fixtures", "cached", "online"), default="fixtures")
    p.add_argument("--cache", type=Path, help="Private request directory for online or cached runs only")
    p.add_argument("--acknowledge-live-api", action="store_true",
                   help="Allow up to 15 billable Qwen text requests in online mode")
    quotes = p.add_mutually_exclusive_group()
    quotes.add_argument("--strict", action="store_true", help="Exclude the nonverbatim first fixture")
    quotes.add_argument("--supplement", choices=("01","02","03","04","05"),
                        help="Allow a single unambiguous same-sentence ellipsis for this case")
    args = p.parse_args(argv)
    if args.evidence and (args.source != "fixtures" or args.cache or args.strict or args.supplement):
        p.error("--evidence runs separately from the text study")
    if (args.source == "online") != args.acknowledge_live_api:
        p.error("Online mode requires both --source online and --acknowledge-live-api")
    if args.cache and args.out.resolve().is_relative_to(args.cache.resolve()):
        p.error("Keep output and receipt directories separate")
    if args.cache and args.cache.resolve().is_relative_to(args.out.resolve()):
        p.error("Keep receipt data outside of the output directory")
    try:
        source = TextSource(args.source, args.cache, acknowledge=args.acknowledge_live_api)
        args.out.mkdir(parents=True, exist_ok=False)
        if args.evidence:
            from .evidence import run_evidence
            result = run_evidence(args.out)
            for name, record in result["observations"].items():
                print(name, record["status"], record["symbolic"])
        else:
            if args.source == "online":
                print("Up to 15 paid text requests to DashScope Beijing. No automatic retries.", flush=True)
            supplement = args.supplement or ("01" if args.source == "fixtures" and not args.strict else None)
            result = run_study(args.out, source, supplement=supplement)
            with (args.out / "report.html").open("x", encoding="utf-8", newline="\n") as f:
                f.write(render(result))
            m = result["metrics"]
            print(f'Pairs: {m["pairs"]} ({m["strict_pairs"]} strict). '
                  f'Equal plans: {m["same_plans"]}/{m["plan_pairs"]}. '
                  f'Matched scenarios: {m["matched_scenarios"]}.')
            print("Report:", args.out / "report.html")
        write_json(args.out / "summary.json", result)
        seal(args.out)
        print("Summary:", args.out / "summary.json")
    except (ValueError, OSError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 2
    if not args.evidence:
        for group in result["arms"].values():
            stats = group["metrics"]
            if (stats["compiled"] != stats["tasks"] or stats["matched"] != stats["simulations"]
                    or stats["cross_passed"] != stats["cross_checked"]):
                return 1
        if m["pairs"] != len(result["cases"]):
            print("Review excluded proposals in the report.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

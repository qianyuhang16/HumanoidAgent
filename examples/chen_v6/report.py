"""Offline English report. Source-language instructions remain verbatim."""
from html import escape as esc


def render(result):
    m = result["metrics"]
    paired = m["matched"]
    page = ["""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none'">
<title>V6 | Paired task planning</title><style>
body{max-width:1040px;margin:30px auto;padding:0 4%;font:16px/1.6 system-ui,sans-serif;color:#173848}
a{color:#126680}header{background:#123448;color:white;padding:1.5rem;border-radius:12px}
header a{color:#99ebda}section{border-top:1px solid #ccdfe3;padding:1rem 0}h2{margin:.4em 0}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:15px}article{padding:1em;background:#edf4f8;
border-radius:9px;overflow-wrap:anywhere}article+article{background:#ecf7f3}li{margin-bottom:6px}
small{color:#466277}summary{cursor:pointer;font-weight:bold}details{margin-top:1rem}
@media(max-width:660px){.grid{grid-template-columns:1fr}h1{font-size:24px}}
</style><body><header><b>V6 / FIVE INSTRUCTIONS</b><h1>Does a rule pass change the plan?</h1>"""]
    page.append(f'<p>{m["strict_pairs"]} strict draft pairs. {m["pairs"]} pairs including any supplement. '
                f'{m["same_plans"]} of {m["plan_pairs"]} compiled pairs match after excluding task IDs.</p>'
                f'<p>Source: {esc(result["mode"])}. New model requests: {result["model_requests"]}. '
                'All observations and skill previews are simulated.</p>'
                '<a href="summary.json">Summary JSON</a> · <a href="checksums.json">Checksums</a></header>')
    page.append('<p>Counts and costs below cover paired drafts only. Fixture costs are historical. '
                'The rule-first arm includes rule generation. A pause or status query can be the expected outcome.</p>')
    for key, label in [("A", "Direct"), ("B", "Rule first")]:
        s = paired[key]
        tests = result["arms"][key]["metrics"]
        page.append(f'<p><b>{key} · {label}</b> — {s["steps"]} draft steps, {s["edges"]} dependencies, '
                    f'{s["tokens"]:,} tokens, {s["seconds"]:.3f} s. '
                    f'Across all accepted drafts: {tests["compiled"]} plans, '
                    f'{tests["matched"]}/{tests["simulations"]} expected simulation outcomes.</p>')
    for row in result["cases"]:
        num = row["id"]
        page.append(f'<section><h2>{num} · {esc(row["title"])}</h2>'
                    f'<p lang="zh">{esc(row["instruction"])}</p><div class="grid">')
        for key, label in [("A", "Direct"), ("B", "Rule first")]:
            arm = row[key]
            prefix = f"{key}/{num}"
            page.append(f'<article><b>{key} · {label}</b>')
            if "draft" in arm:
                page.append('<ol lang="zh">')
                for step in arm["draft"]["steps"]:
                    deps = ", ".join(map(str,step["depends_on"] or [])) or "none"
                    page.append(f'<li>{esc(step["action"])}<br><small>Depends on {deps}</small></li>')
                page.append('</ol>')
                if arm.get("compiled"):
                    page.append(f'<a href="{prefix}/plan.json">Plan</a> · ')
                else:
                    page.append("Compilation blocked. ")
                page.append(f'<a href="{prefix}/logs/reasons.json">Audit log</a>')
                if "policy" in arm:
                    page.append(f' · <a href="{prefix}/policy.json">Rules</a>')
            else:
                page.append(f'<p>{esc(arm["error"])}</p>')
            if arm.get("quote_review"):
                page.append('<p>Supplement only. A nonverbatim quote was retained without correction.</p>')
            page.append('</article>')
        page.append('</div>')
        if "comparison" in row:
            pair = row["comparison"]
            page.append(f'<p>Same plan: {pair["same_except_task_id"]}. '
                        f'Same actions and outcomes over {pair["scenarios"]} scenarios: {pair["identical_rollout"]}.</p>')
        page.append("</section>")
    return "".join(page) + "</body></html>"

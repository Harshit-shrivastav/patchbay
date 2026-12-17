"""Turn the local journals into the numbers a write-up needs.

Everything here is arithmetic over recorded runs: token counts reported by the
provider, wall-clock timings measured around the calls, and the step log the
agent wrote. Nothing is estimated except where a line says so.

    patchbay report                 all runs
    patchbay report --compare       cold runs against memory hits
    patchbay report --waste         where the tokens went to die
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


def load_runs(runs_dir: Path) -> list[dict]:
    runs = []
    if not runs_dir.exists():
        return runs
    for path in sorted(runs_dir.glob("*.json")):
        try:
            runs.append(json.loads(path.read_text()))
        except (json.JSONDecodeError, OSError):
            continue
    return runs


@dataclass
class Totals:
    runs: int = 0
    fixed: int = 0
    from_memory: int = 0
    tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    attempts: int = 0
    model_calls: int = 0
    cached_reads: int = 0
    tokens_saved: int = 0
    failed_tool_calls: int = 0
    broken_replies: int = 0


def totals(runs: list[dict]) -> Totals:
    total = Totals()
    for run in runs:
        total.runs += 1
        if run.get("status") == "fixed":
            total.fixed += 1
        if run.get("status") == "fixed-from-memory":
            total.fixed += 1
            total.from_memory += 1
        total.tokens += run.get("input_tokens", 0) + run.get("output_tokens", 0)
        total.input_tokens += run.get("input_tokens", 0)
        total.output_tokens += run.get("output_tokens", 0)
        total.cost += run.get("cost_usd", 0.0)
        total.seconds += run.get("duration_s", 0.0)
        total.attempts += run.get("attempts", 0)
        total.model_calls += run.get("model_calls", 0)
        for step in run.get("steps", []):
            if step.get("kind") == "tool":
                if step.get("cached"):
                    total.cached_reads += 1
                    total.tokens_saved += int(step.get("tokens_saved", 0) or 0)
                if not step.get("ok", True):
                    total.failed_tool_calls += 1
            if step.get("kind") == "model" and step.get("parse_error"):
                total.broken_replies += 1
    return total


def fmt_table(runs: list[dict]) -> str:
    if not runs:
        return "no runs recorded yet; run `patchbay fix` in a repo"
    header = (
        f"{'run':<13}{'repo':<14}{'model':<22}{'status':<18}"
        f"{'att':>4}{'calls':>6}{'tokens':>9}{'cost':>9}{'secs':>7}"
    )
    lines = [header, "-" * len(header)]
    for run in runs:
        tokens = run.get("input_tokens", 0) + run.get("output_tokens", 0)
        lines.append(
            f"{run.get('run_id',''):<13}"
            f"{run.get('repo_name','')[:13]:<14}"
            f"{run.get('model','')[:21]:<22}"
            f"{run.get('status','')[:17]:<18}"
            f"{run.get('attempts',0):>4}"
            f"{run.get('model_calls',0):>6}"
            f"{tokens:>9,}"
            f"{run.get('cost_usd',0):>9.4f}"
            f"{run.get('duration_s',0):>7.1f}"
        )
    return "\n".join(lines)


def whole(value, sign: bool = False) -> str:
    """Format a count without a pointless .0, keeping a sign when asked."""
    value = float(value)
    text = f"{value:.0f}" if value.is_integer() else f"{value:.1f}"
    if sign and value > 0:
        text = "+" + text
    return text


def fmt_compare(runs: list[dict]) -> str:
    cold = [r for r in runs if not r.get("memory_hit")]
    warm = [r for r in runs if r.get("memory_hit")]
    if not cold or not warm:
        return (
            "need at least one cold run and one memory hit to compare; "
            f"have {len(cold)} cold and {len(warm)} warm"
        )

    def mean(items, key):
        return sum(i.get(key, 0) for i in items) / len(items)

    cold_tokens = mean(cold, "input_tokens") + mean(cold, "output_tokens")
    warm_tokens = mean(warm, "input_tokens") + mean(warm, "output_tokens")
    saved_pct = (1 - warm_tokens / cold_tokens) * 100 if cold_tokens else 0
    rows = [
        f"{'':<22}{'cold':>12}{'memory hit':>14}{'change':>12}",
        "-" * 60,
        f"{'model calls':<22}{whole(mean(cold,'model_calls')):>12}{whole(mean(warm,'model_calls')):>14}"
        f"{whole(mean(warm,'model_calls') - mean(cold,'model_calls'), sign=True):>12}",
        f"{'attempts':<22}{whole(mean(cold,'attempts')):>12}{whole(mean(warm,'attempts')):>14}"
        f"{whole(mean(warm,'attempts') - mean(cold,'attempts'), sign=True):>12}",
        f"{'tokens':<22}{cold_tokens:>12,.0f}{warm_tokens:>14,.0f}"
        f"{warm_tokens - cold_tokens:>+12,.0f}",
        f"{'cost usd':<22}{mean(cold,'cost_usd'):>12.4f}{mean(warm,'cost_usd'):>14.4f}"
        f"{mean(warm,'cost_usd') - mean(cold,'cost_usd'):>+12.4f}",
        f"{'seconds':<22}{mean(cold,'duration_s'):>12.1f}{mean(warm,'duration_s'):>14.1f}"
        f"{mean(warm,'duration_s') - mean(cold,'duration_s'):>+12.1f}",
        "",
        f"tokens saved per repeated failure: {saved_pct:.0f}%",
    ]
    return "\n".join(rows)


def fmt_waste(runs: list[dict]) -> str:
    """Where tokens actually went, per run, from the step log."""
    if not runs:
        return "no runs recorded yet"
    out: list[str] = []
    for run in runs:
        steps = run.get("steps", [])
        reads = [s for s in steps if s.get("kind") == "tool" and s.get("name") == "read_file"]
        cached = [s for s in reads if s.get("cached")]
        failed = [s for s in steps if s.get("kind") == "tool" and not s.get("ok", True)]
        broken = [s for s in steps if s.get("kind") == "model" and s.get("parse_error")]
        model_steps = [s for s in steps if s.get("kind") == "model"]
        biggest = max(model_steps, key=lambda s: s.get("input_tokens", 0), default=None)
        prompt_tokens = [s.get("input_tokens", 0) for s in model_steps]
        growth = (prompt_tokens[-1] - prompt_tokens[0]) if len(prompt_tokens) > 1 else 0
        out.append(f"run {run.get('run_id')}  {run.get('repo_name')}  {run.get('status')}")
        out.append(f"  model calls          {len(model_steps)}")
        out.append(f"  prompt tokens        first {prompt_tokens[0] if prompt_tokens else 0:,}"
                   f"  last {prompt_tokens[-1] if prompt_tokens else 0:,}"
                   f"  growth {growth:+,}")
        if biggest:
            out.append(f"  largest prompt       step {biggest.get('n')} at {biggest.get('input_tokens',0):,} tokens")
        out.append(f"  file reads           {len(reads)} ({len(cached)} refused as unchanged,"
                   f" ~{sum(int(s.get('tokens_saved',0) or 0) for s in cached):,} tokens saved)")
        out.append(f"  failed tool calls    {len(failed)}")
        for step in failed:
            head = (step.get("result_head") or "").splitlines()[0][:90]
            out.append(f"    - {step.get('name')}: {head}")
        out.append(f"  unparseable replies  {len(broken)}")
        out.append("")
    return "\n".join(out)


HTML_CSS = """
:root { color-scheme: light dark; }
body { font: 15px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
       margin: 0 auto; max-width: 980px; padding: 40px 24px 80px; color: #1c1c1e; background: #fff; }
h1 { font-size: 26px; margin: 0 0 4px; letter-spacing: -0.02em; }
h2 { font-size: 17px; margin: 36px 0 10px; }
p.sub { color: #6b6b70; margin: 0 0 28px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid #e6e6e9; }
th { color: #6b6b70; font-weight: 600; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
td.num, th.num { text-align: right; }
.good { color: #0a7d33; font-weight: 600; }
.bad { color: #b3261e; font-weight: 600; }
.warn { color: #9a6700; font-weight: 600; }
.cards { display: flex; gap: 12px; flex-wrap: wrap; margin: 18px 0 8px; }
.card { border: 1px solid #e6e6e9; border-radius: 10px; padding: 14px 16px; min-width: 150px; }
.card .k { color: #6b6b70; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; }
.card .v { font-size: 22px; font-weight: 650; margin-top: 4px; font-variant-numeric: tabular-nums; }
pre { background: #f6f6f7; border-radius: 8px; padding: 14px; overflow-x: auto; font-size: 12px; }
@media (prefers-color-scheme: dark) {
  body { background: #131316; color: #e8e8ea; }
  th, td { border-color: #2a2a30; }
  .card { border-color: #2a2a30; }
  pre { background: #1c1c21; }
  p.sub, th, .card .k { color: #9a9aa2; }
}
"""


def _status_class(status: str) -> str:
    if status.startswith("fixed"):
        return "good"
    if status in ("already-green",):
        return "good"
    if status.startswith("budget") or status == "gave-up":
        return "warn"
    return "bad"


def write_html(runs: list[dict], path: Path, settings=None) -> Path:
    """One standalone file: no CDN, no JS, opens anywhere, safe to attach."""
    total = totals(runs)
    cold = [r for r in runs if not r.get("memory_hit")]
    warm = [r for r in runs if r.get("memory_hit")]

    def mean(items, key):
        return sum(i.get(key, 0) for i in items) / len(items) if items else 0

    cold_tokens = mean(cold, "input_tokens") + mean(cold, "output_tokens")
    warm_tokens = mean(warm, "input_tokens") + mean(warm, "output_tokens")

    rows = []
    for run in sorted(runs, key=lambda r: r.get("started", "")):
        tokens = run.get("input_tokens", 0) + run.get("output_tokens", 0)
        rows.append(
            f"<tr><td>{run.get('run_id','')}</td><td>{run.get('repo_name','')}</td>"
            f"<td>{run.get('model','')}</td>"
            f"<td class='{_status_class(run.get('status',''))}'>{run.get('status','')}</td>"
            f"<td class='num'>{run.get('attempts',0)}</td>"
            f"<td class='num'>{run.get('model_calls',0)}</td>"
            f"<td class='num'>{tokens:,}</td>"
            f"<td class='num'>${run.get('cost_usd',0):.4f}</td>"
            f"<td class='num'>{run.get('duration_s',0):.1f}s</td></tr>"
        )

    waste_blocks = []
    for run in runs:
        steps = run.get("steps", [])
        model_steps = [s for s in steps if s.get("kind") == "model"]
        if not model_steps:
            continue
        prompt_tokens = [s.get("input_tokens", 0) for s in model_steps]
        cached = [s for s in steps if s.get("kind") == "tool" and s.get("cached")]
        failed = [s for s in steps if s.get("kind") == "tool" and not s.get("ok", True)]
        waste_blocks.append(
            f"<h3>{run.get('run_id')} · {run.get('repo_name')} · {run.get('status')}</h3>"
            f"<pre>model calls        {len(model_steps)}\n"
            f"prompt tokens      first {prompt_tokens[0]:,} → last {prompt_tokens[-1]:,} "
            f"(growth {prompt_tokens[-1] - prompt_tokens[0]:+,})\n"
            f"largest prompt     {max(prompt_tokens):,} tokens\n"
            f"re-reads refused   {len(cached)} (~{sum(int(s.get('tokens_saved',0) or 0) for s in cached):,} tokens saved)\n"
            f"failed tool calls  {len(failed)}"
            + "".join(
                f"\n  - {s.get('name')}: {(s.get('result_head') or '').splitlines()[0][:88] if (s.get('result_head') or '').splitlines() else ''}"
                for s in failed
            )
            + "</pre>"
        )

    compare = ""
    if cold and warm:
        compare = (
            "<h2>Cold run against a memory hit</h2><table>"
            "<tr><th></th><th class='num'>cold</th><th class='num'>memory hit</th><th class='num'>change</th></tr>"
            f"<tr><td>model calls</td><td class='num'>{whole(mean(cold,'model_calls'))}</td>"
            f"<td class='num'>{whole(mean(warm,'model_calls'))}</td>"
            f"<td class='num'>{whole(mean(warm,'model_calls') - mean(cold,'model_calls'), sign=True)}</td></tr>"
            f"<tr><td>tokens</td><td class='num'>{cold_tokens:,.0f}</td>"
            f"<td class='num'>{warm_tokens:,.0f}</td>"
            f"<td class='num'>{warm_tokens - cold_tokens:+,.0f}</td></tr>"
            f"<tr><td>seconds</td><td class='num'>{mean(cold,'duration_s'):.1f}</td>"
            f"<td class='num'>{mean(warm,'duration_s'):.1f}</td>"
            f"<td class='num'>{mean(warm,'duration_s') - mean(cold,'duration_s'):+.1f}</td></tr>"
            "</table>"
            "<p>The second time this failure shows up it is answered from memory: "
            f"<strong>{warm_tokens:,.0f} tokens instead of {cold_tokens:,.0f}</strong>, "
            f"{whole(mean(warm,'model_calls'))} model calls instead of {whole(mean(cold,'model_calls'))}.</p>"
        )

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Patchbay run report</title><style>{HTML_CSS}</style></head><body>
<h1>Patchbay run report</h1>
<p class="sub">{total.runs} run(s), {total.fixed} fixed, {total.from_memory} answered from memory.
Generated from the local run journals; every token count came from the provider's response.</p>
<div class="cards">
  <div class="card"><div class="k">runs</div><div class="v">{total.runs}</div></div>
  <div class="card"><div class="k">fixed</div><div class="v">{total.fixed}</div></div>
  <div class="card"><div class="k">from memory</div><div class="v">{total.from_memory}</div></div>
  <div class="card"><div class="k">tokens</div><div class="v">{total.tokens:,}</div></div>
  <div class="card"><div class="k">cost</div><div class="v">${total.cost:.4f}</div></div>
  <div class="card"><div class="k">wall clock</div><div class="v">{total.seconds:.0f}s</div></div>
  <div class="card"><div class="k">memory hit rate</div><div class="v">{(total.from_memory / total.runs * 100) if total.runs else 0:.0f}%</div></div>
</div>
<h2>Runs</h2>
<table><tr><th>run</th><th>repo</th><th>model</th><th>status</th><th class="num">attempts</th>
<th class="num">model calls</th><th class="num">tokens</th><th class="num">cost</th><th class="num">time</th></tr>
{''.join(rows) or '<tr><td colspan="9">no runs recorded</td></tr>'}
</table>
{compare}
<h2>Where the tokens went</h2>
{''.join(waste_blocks) or '<p>no model calls recorded</p>'}
<h2>Totals</h2>
<pre>re-reads refused     {total.cached_reads} (~{total.tokens_saved:,} tokens saved)
failed tool calls    {total.failed_tool_calls}
unparseable replies  {total.broken_replies}
model calls          {total.model_calls}
attempts             {total.attempts}</pre>
</body></html>
"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html)
    return path

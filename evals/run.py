"""Standalone gold-set runner with markdown report (F12). Runs every fixture
in evals/fixtures against the real pipeline via `evals.harness`, writes
data/eval_results.json and data/eval_report.md, and exits 0 regardless of how
many gold cases fail — gold-set pass rate is a tracked metric, not a CI gate."""
import asyncio
import json
import time
from collections import defaultdict
from pathlib import Path

from csagent.deps import Deps
from evals.harness import evaluate, load_fixtures, run_case


def aggregate_usage(results: list[dict]) -> dict[str, dict[str, int]]:
    """Sum each component's token counts across per-case result rows (rows
    from crashed cases may lack the ``usage`` key entirely)."""
    totals: dict[str, dict[str, int]] = {}
    for r in results:
        for comp, u in (r.get("usage") or {}).items():
            t = totals.setdefault(comp, {"input_tokens": 0, "output_tokens": 0})
            t["input_tokens"] += u.get("input_tokens", 0)
            t["output_tokens"] += u.get("output_tokens", 0)
    return totals


async def main() -> int:
    """Run every gold fixture end to end, write the JSON results and markdown
    report to `data/`, and print a one-line PASS/FAIL summary per case as it
    completes. A fixture that raises (harness/infra error, not an assertion
    mismatch) is caught and recorded as an `exception:` failure rather than
    aborting the whole run, so one broken case doesn't hide the rest. Always
    returns 0 (see module docstring) — only an uncaught exception here would
    fail the process."""
    deps = Deps.default()
    results = []
    for fixture in load_fixtures():
        started = time.monotonic()
        try:
            case, result, post_states = await run_case(fixture, deps)
            failures = evaluate(fixture, case, result, deps, post_states)
            g = next((r.score for r in result.guardrail_report.results
                      if r.name == "groundedness"), None)
            usage = {k: v.model_dump() for k, v in result.usage.items()}
        except Exception as e:  # a crash is a failure, not an abort
            failures, g, usage = [f"exception: {e!r}"], None, {}
        results.append({"id": fixture["id"], "group": fixture.get("group", "?"),
                        "failures": failures, "groundedness": g, "usage": usage,
                        "latency_s": round(time.monotonic() - started, 1)})
        status = "PASS" if not failures else "FAIL"
        print(f"{status:4} {fixture['id']} ({results[-1]['latency_s']}s)")

    Path("data").mkdir(exist_ok=True)
    Path("data/eval_results.json").write_text(json.dumps(results, indent=2))

    by_group = defaultdict(list)
    for r in results:
        by_group[r["group"]].append(r)
    passed = [r for r in results if not r["failures"]]
    grounded = [r for r in results if r["groundedness"] is not None]
    lines = ["# Gold-Set Eval Report", "",
             f"**{len(passed)}/{len(results)} cases pass**", "",
             "| Group | Pass | Total |", "|---|---|---|"]
    for group, rs in sorted(by_group.items()):
        lines.append(f"| {group} | {sum(1 for r in rs if not r['failures'])} | {len(rs)} |")
    if grounded:
        avg = sum(r["groundedness"] for r in grounded) / len(grounded)
        lines += ["", f"Mean groundedness: {avg:.2f} "
                      f"(PRD §10 target: ≥0.90 grounded rate)"]
    totals = aggregate_usage(results)
    if totals:
        lines += ["", "## Token Usage", "",
                  "*Initial agent turns only — redraft turns from post_decisions are not included.*", "",
                  "| Component | Input | Output | Total |", "|---|---|---|---|"]
        for comp, t in sorted(totals.items()):
            lines.append(f"| {comp} | {t['input_tokens']} | {t['output_tokens']} "
                         f"| {t['input_tokens'] + t['output_tokens']} |")
        gi = sum(t["input_tokens"] for t in totals.values())
        go = sum(t["output_tokens"] for t in totals.values())
        lines.append(f"| **total** | {gi} | {go} | {gi + go} |")
    lines += ["", "## Failures", ""]
    for r in results:
        for f in r["failures"]:
            lines.append(f"- **{r['id']}**: {f}")
    Path("data/eval_report.md").write_text("\n".join(lines) + "\n")
    print(f"\nreport: data/eval_report.md ({len(passed)}/{len(results)} pass)")
    # Report-only: gold-set performance is a metric, never a gate. A shortfall
    # against gold data must not fail a suite or CI — read data/eval_report.md.
    # Only an uncaught harness/infra error (which raises above) is a hard fail.
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

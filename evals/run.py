"""Standalone gold-set runner with markdown report."""
import asyncio
import json
import time
from collections import defaultdict
from pathlib import Path

from csagent.deps import Deps
from evals.harness import evaluate, load_fixtures, run_case


async def main() -> int:
    deps = Deps.default()
    results = []
    for fixture in load_fixtures():
        started = time.monotonic()
        try:
            case, result, post_states = await run_case(fixture, deps)
            failures = evaluate(fixture, case, result, deps, post_states)
            g = next((r.score for r in result.guardrail_report.results
                      if r.name == "groundedness"), None)
        except Exception as e:  # a crash is a failure, not an abort
            failures, g = [f"exception: {e!r}"], None
        results.append({"id": fixture["id"], "group": fixture.get("group", "?"),
                        "failures": failures, "groundedness": g,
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

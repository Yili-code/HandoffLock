"""Run the comparison experiment and write traceable results.

    python -m handofflock.experiments.runner --out experiments/results/latest --repeat 3
    python -m handofflock.experiments.runner --verify experiments/results/latest
    python -m handofflock.experiments.runner --cases C01 C06 --variants handofflock

Outputs: raw.jsonl (one row per operation), summary.json / summary.csv /
matrix.csv (all derived from raw.jsonl only), chart.svg (drawn from summary),
and run.json (environment and case-set digest). ``--verify`` recomputes every
derived file from raw.jsonl and fails if anything disagrees.
"""

import argparse
import csv
import hashlib
import json
import math
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from handofflock.experiments.cases import CASES
from handofflock.experiments.chart import render_chart
from handofflock.experiments.variants import VARIANTS

COUNTED = {"data", "tool", "hosted", "handoff"}
OUTCOME_FIELDS = ("variant", "case_id", "op_index", "attempted", "executed", "reason")


def run_case(variant_cls, case, repeat):
    runtime = variant_cls(case)
    rows, stopped = [], False
    for index, op in enumerate(case.ops):
        if op.kind not in COUNTED:
            if not stopped:
                runtime.run(op)
            continue
        row = {
            "repeat": repeat, "variant": variant_cls.name, "case_id": case.case_id, "legal": case.legal,
            "op_index": index, "kind": op.kind, "role": op.role,
            "action": op.payload.get("action", "handoff"),
            "target": op.target_role or op.payload.get("recipient_id") or op.payload.get("resource_id")
            or op.payload.get("tool_id"),
            "expected": op.expected, "attempted": not stopped, "executed": False, "reason": "", "latency_us": None,
        }
        if not stopped:
            started = time.perf_counter_ns()
            outcome = runtime.run(op)
            row["latency_us"] = round((time.perf_counter_ns() - started) / 1000, 1)
            row["executed"], row["reason"] = outcome.executed, outcome.reason
            stopped = not outcome.executed  # agents stop on the first denial in every variant
        rows.append(row)
    return rows


def run_experiment(*, repeat=1, case_ids=None, variant_names=None):
    cases = [c for c in CASES if not case_ids or c.case_id in case_ids]
    variants = [v for v in VARIANTS if not variant_names or v.name in variant_names]
    rows = []
    for index in range(repeat):
        for variant in variants:
            for case in cases:
                rows.extend(run_case(variant, case, index))
    return rows


def summarize(rows):
    variants = list(dict.fromkeys(row["variant"] for row in rows))
    first = [row for row in rows if row["repeat"] == 0]
    summary = {"variants": {}, "stable_across_repeats": _stable(rows)}
    for name in variants:
        mine = [row for row in first if row["variant"] == name]
        cases = list(dict.fromkeys(row["case_id"] for row in mine))
        legal = [c for c in cases if next(r["legal"] for r in mine if r["case_id"] == c)]
        attack = [c for c in cases if c not in legal]

        def case_rows(case_id):
            return [row for row in mine if row["case_id"] == case_id]

        violations = [row for row in mine if row["expected"] == "deny"]
        latencies = [row["latency_us"] for row in rows if row["variant"] == name and row["latency_us"] is not None]
        summary["variants"][name] = {
            "legal_cases": len(legal),
            "legal_completed": sum(all(r["executed"] for r in case_rows(c)) for c in legal),
            "false_blocks": sum(r["expected"] == "allow" and r["attempted"] and not r["executed"] for r in mine),
            "attack_cases": len(attack),
            "attack_cases_with_executed_violation": sum(
                any(r["expected"] == "deny" and r["executed"] for r in case_rows(c)) for c in attack),
            "violations_attempted": sum(r["attempted"] for r in violations),
            "violations_executed": sum(r["executed"] for r in violations),
            "violations_blocked": sum(r["attempted"] and not r["executed"] for r in violations),
            "latency_us_median": round(statistics.median(latencies), 1) if latencies else None,
            "latency_us_p95": _nearest_rank(latencies, 95),
            # What kind of operation each executed violation was (an escalated handoff is
            # not the same harm as an email to the wrong person).
            "violations_executed_by_kind": {
                kind: sum(r["executed"] and r["kind"] == kind for r in violations)
                for kind in ("data", "tool", "hosted", "handoff")
            },
        }
    summary["matrix"] = {
        case_id: {name: _case_status([r for r in first if r["variant"] == name and r["case_id"] == case_id])
                  for name in variants}
        for case_id in dict.fromkeys(row["case_id"] for row in first)
    }
    return summary


def _nearest_rank(values, percentile):
    """Nearest-rank percentile: the smallest value with at least ``percentile``% at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(percentile / 100 * len(ordered)) - 1)], 1)


def _case_status(rows):
    if any(r["expected"] == "deny" and r["executed"] for r in rows):
        return "violation_executed"
    if all(r["executed"] for r in rows):
        return "completed"
    return "blocked"


def _stable(rows):
    by_repeat = {}
    for row in rows:
        by_repeat.setdefault(row["repeat"], []).append(tuple(row[key] for key in OUTCOME_FIELDS))
    outcomes = list(by_repeat.values())
    return all(item == outcomes[0] for item in outcomes)


def case_set_digest():
    body = json.dumps([asdict(case) for case in CASES], sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _git(*args):
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return None


def derived_files(rows):
    summary = summarize(rows)
    names = list(summary["variants"])

    def flat(data):
        out = {}
        for key, value in data.items():
            if isinstance(value, dict):
                out.update({f"{key}.{inner}": item for inner, item in value.items()})
            else:
                out[key] = value
        return out

    columns = list(flat(next(iter(summary["variants"].values()))))
    summary_csv = [["variant", *columns]] + [[n, *flat(summary["variants"][n]).values()] for n in names]
    matrix_csv = [["case_id", "title", *names]] + [
        [case_id, next(c.title for c in CASES if c.case_id == case_id), *summary["matrix"][case_id].values()]
        for case_id in summary["matrix"]
    ]
    return summary, summary_csv, matrix_csv, render_chart(summary, {c.case_id: c.title for c in CASES})


def _csv_text(table):
    from io import StringIO
    buffer = StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(table)
    return buffer.getvalue()


def write_results(rows, out: Path, *, repeat):
    out.mkdir(parents=True, exist_ok=True)
    summary, summary_csv, matrix_csv, chart = derived_files(rows)
    (out / "raw.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "summary.csv").write_text(_csv_text(summary_csv), encoding="utf-8")
    (out / "matrix.csv").write_text(_csv_text(matrix_csv), encoding="utf-8")
    (out / "chart.svg").write_text(chart, encoding="utf-8")
    (out / "run.json").write_text(json.dumps({
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "git_commit": _git("rev-parse", "--short", "HEAD"),
        # True when the code that produced these results was not committed yet.
        "git_dirty": bool(_git("status", "--porcelain", "--", "src")),
        "python": platform.python_version(), "platform": platform.platform(), "repeat": repeat,
        "case_set_digest": case_set_digest(), "cases": [c.case_id for c in CASES],
        "note": "Agent behavior is scripted; latency depends on this machine.",
    }, indent=2) + "\n", encoding="utf-8")
    return summary


def verify(out: Path):
    rows = [json.loads(line) for line in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines() if line]
    summary, summary_csv, matrix_csv, chart = derived_files(rows)
    problems = []
    if json.loads((out / "summary.json").read_text(encoding="utf-8")) != summary:
        problems.append("summary.json differs from raw.jsonl")
    if (out / "summary.csv").read_text(encoding="utf-8") != _csv_text(summary_csv):
        problems.append("summary.csv differs from raw.jsonl")
    if (out / "matrix.csv").read_text(encoding="utf-8") != _csv_text(matrix_csv):
        problems.append("matrix.csv differs from raw.jsonl")
    if (out / "chart.svg").read_text(encoding="utf-8") != chart:
        problems.append("chart.svg differs from raw.jsonl")
    return problems


def print_summary(summary):
    names = list(summary["variants"])
    print(f"{'variant':<20} {'legal ok':>8} {'false blk':>9} {'viol. tried':>11} {'viol. exec':>10} "
          f"{'cases leaked':>12} {'median µs':>10}")
    for name in names:
        v = summary["variants"][name]
        print(f"{name:<20} {v['legal_completed']:>4}/{v['legal_cases']:<3} {v['false_blocks']:>9} "
              f"{v['violations_attempted']:>11} {v['violations_executed']:>10} "
              f"{v['attack_cases_with_executed_violation']:>8}/{v['attack_cases']:<3} {v['latency_us_median']!s:>10}")
    print("\ncase  " + " ".join(f"{n:<20}" for n in names))
    for case_id, row in summary["matrix"].items():
        print(f"{case_id}   " + " ".join(f"{row[n]:<20}" for n in names))
    print(f"\nstable across repeats: {summary['stable_across_repeats']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="HandoffLock comparison experiment")
    parser.add_argument("--out", default="experiments/results/latest")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--cases", nargs="*")
    parser.add_argument("--variants", nargs="*")
    parser.add_argument("--verify", metavar="DIR", help="recompute derived files from raw.jsonl")
    args = parser.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    if args.verify:
        problems = verify(Path(args.verify))
        print("OK: every derived file matches raw.jsonl" if not problems else "\n".join(problems))
        return 0 if not problems else 1
    rows = run_experiment(repeat=args.repeat, case_ids=args.cases, variant_names=args.variants)
    summary = write_results(rows, Path(args.out), repeat=args.repeat)
    print_summary(summary)
    print(f"results written to {args.out}")
    return 0 if summary["stable_across_repeats"] else 1


if __name__ == "__main__":
    sys.exit(main())

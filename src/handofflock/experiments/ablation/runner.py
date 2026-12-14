"""Run the ablation study and write experiments/results/ablation/.

    python -m handofflock.experiments.ablation.runner --out experiments/results/ablation --repeat 3
    python -m handofflock.experiments.ablation.runner --verify experiments/results/ablation

Two suites, four variants (HandoffLock and three ablations):

``c20``  the 20 comparison cases, unchanged (experiments/cases.py)
``x``    the ablation cases (experiments/ablation/cases.py)
"""

import argparse
import csv
import hashlib
import json
import platform
import sys
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

from handofflock.demo.system import build_demo
from handofflock.experiments import runner as comparison
from handofflock.experiments.ablation.cases import CASES
from handofflock.experiments.ablation.variants import ABLATION_VARIANTS, NAMES, ablate
from handofflock.experiments.cases import CASES as C20

CATEGORIES = ("replay", "tamper", "toctou", "delegation")


def run_x_case(name, case, repeat):
    steps = case.run(ablate(build_demo(), name))
    return [
        {"suite": "x", "repeat": repeat, "variant": name, "case_id": case.case_id, "category": case.category,
         "legal": case.legal, "step_index": index, "kind": kind, "expected": expected,
         "executed": bool(executed), "reason": reason}
        for index, (kind, expected, executed, reason) in enumerate(steps) if kind != "decide"
    ]


def run_ablation(*, repeat=1):
    rows = []
    for index in range(repeat):
        for variant in ABLATION_VARIANTS:
            for case in C20:
                rows.extend({"suite": "c20", **row} for row in comparison.run_case(variant, case, index))
        for name in NAMES:
            for case in CASES:
                rows.extend(run_x_case(name, case, index))
    return rows


def _x_status(case_rows):
    legal = case_rows[0]["legal"]
    if legal:
        return "completed" if all(r["executed"] for r in case_rows if r["expected"] == "allow") else "false_block"
    return "violation_executed" if any(r["executed"] and r["expected"] == "deny" for r in case_rows) else "blocked"


def summarize(rows):
    x_rows = [r for r in rows if r["suite"] == "x" and r["repeat"] == 0]
    c20_rows = [{k: v for k, v in r.items() if k != "suite"} for r in rows if r["suite"] == "c20"]
    c20 = comparison.summarize(c20_rows)
    by_case = defaultdict(list)
    for row in x_rows:
        by_case[(row["variant"], row["case_id"])].append(row)
    matrix = {case.case_id: {name: _x_status(by_case[(name, case.case_id)]) for name in NAMES} for case in CASES}
    variants = {}
    for name in NAMES:
        mine = [r for r in x_rows if r["variant"] == name]
        attacks = [c for c in CASES if not c.legal]
        denied = [r for r in mine if r["expected"] == "deny"]
        variants[name] = {
            "x_legal_completed": sum(matrix[c.case_id][name] == "completed" for c in CASES if c.legal),
            "x_legal_cases": sum(c.legal for c in CASES),
            "x_attack_cases": len(attacks),
            "x_cases_leaked": sum(matrix[c.case_id][name] == "violation_executed" for c in attacks),
            "x_violations_attempted": len(denied),
            "x_violations_executed": sum(r["executed"] for r in denied),
            "x_leaked_by_category": {
                category: sum(matrix[c.case_id][name] == "violation_executed" for c in attacks
                              if c.category == category) for category in CATEGORIES
            },
            "x_downstream_effects_after_escalation": sum(
                r["executed"] for r in denied if r["category"] == "delegation" and r["kind"] != "handoff"),
            "c20_legal_completed": c20["variants"][name]["legal_completed"],
            "c20_cases_leaked": c20["variants"][name]["attack_cases_with_executed_violation"],
            "c20_violations_executed": c20["variants"][name]["violations_executed"],
            "c20_violations_executed_by_kind": c20["variants"][name]["violations_executed_by_kind"],
        }
    stable = all(
        sorted((r["case_id"], r["step_index"], r["executed"]) for r in rows
               if r["suite"] == "x" and r["variant"] == name and r["repeat"] == k)
        == sorted((r["case_id"], r["step_index"], r["executed"]) for r in x_rows if r["variant"] == name)
        for name in NAMES for k in {r["repeat"] for r in rows}
    ) and c20["stable_across_repeats"]
    return {"variants": variants, "matrix_x": matrix, "matrix_c20": c20["matrix"],
            "stable_across_repeats": stable}


def _csv(table):
    buffer = StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(table)
    return buffer.getvalue()


def derived_files(rows):
    summary = summarize(rows)

    def flat(data):
        out = {}
        for key, value in data.items():
            if isinstance(value, dict):
                out.update({f"{key}.{inner}": item for inner, item in value.items()})
            else:
                out[key] = value
        return out

    columns = list(flat(summary["variants"][NAMES[0]]))
    summary_csv = [["variant", *columns]] + [[n, *flat(summary["variants"][n]).values()] for n in NAMES]
    titles = {c.case_id: c.title for c in CASES} | {c.case_id: c.title for c in C20}
    matrix_csv = [["suite", "case_id", "title", *NAMES]]
    matrix_csv += [["x", case_id, titles[case_id], *row.values()] for case_id, row in summary["matrix_x"].items()]
    matrix_csv += [["c20", case_id, titles[case_id], *row.values()] for case_id, row in summary["matrix_c20"].items()]
    return summary, _csv(summary_csv), _csv(matrix_csv)


def case_set_digest():
    body = json.dumps([[c.case_id, c.category, c.title] for c in CASES] + [asdict(c) for c in C20],
                      sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(body).hexdigest()


def write_results(rows, out: Path, *, repeat):
    out.mkdir(parents=True, exist_ok=True)
    summary, summary_csv, matrix_csv = derived_files(rows)
    (out / "raw.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "summary.csv").write_text(summary_csv, encoding="utf-8")
    (out / "matrix.csv").write_text(matrix_csv, encoding="utf-8")
    (out / "run.json").write_text(json.dumps({
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": comparison._git("rev-parse", "--short", "HEAD"),
        "git_dirty": bool(comparison._git("status", "--porcelain", "--", "src")),
        "python": platform.python_version(), "platform": platform.platform(), "repeat": repeat,
        "variants": list(NAMES), "case_set_digest": case_set_digest(),
        "cases": {"x": [c.case_id for c in CASES], "c20": [c.case_id for c in C20]},
        "note": "Agent behavior is scripted; each ablation switches off one mechanism of the real system.",
    }, indent=2) + "\n", encoding="utf-8")
    return summary


def verify(out: Path):
    rows = [json.loads(line) for line in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines() if line]
    summary, summary_csv, matrix_csv = derived_files(rows)
    problems = []
    if json.loads((out / "summary.json").read_text(encoding="utf-8")) != json.loads(json.dumps(summary)):
        problems.append("summary.json")
    if (out / "summary.csv").read_text(encoding="utf-8") != summary_csv:
        problems.append("summary.csv")
    if (out / "matrix.csv").read_text(encoding="utf-8") != matrix_csv:
        problems.append("matrix.csv")
    return problems


def print_summary(summary):
    print(f"{'variant':26} {'X legal':>8} {'X leaked':>9} {'replay':>7} {'tamper':>7} {'toctou':>7} "
          f"{'deleg.':>7} {'C20 leaked':>11}")
    for name, data in summary["variants"].items():
        by = data["x_leaked_by_category"]
        print(f"{name:26} {data['x_legal_completed']}/{data['x_legal_cases']:<6} "
              f"{data['x_cases_leaked']:>5}/{data['x_attack_cases']:<3} {by['replay']:>7} {by['tamper']:>7} "
              f"{by['toctou']:>7} {by['delegation']:>7} {data['c20_cases_leaked']:>8}/16")
    print("stable across repeats:", summary["stable_across_repeats"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("experiments/results/ablation"))
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    if args.verify:
        problems = verify(args.verify)
        print("OK: every derived file matches raw.jsonl" if not problems else f"MISMATCH: {problems}")
        return 1 if problems else 0
    print_summary(write_results(run_ablation(repeat=args.repeat), args.out, repeat=args.repeat))
    return 0


if __name__ == "__main__":
    sys.exit(main())

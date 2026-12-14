"""Count what adding a scenario takes (docs/10_SCENARIOS.md).

    python -m handofflock.scenarios.footprint

Lines are non-blank lines that are not ``#`` comments. JSON counts its lines as written.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

GROUPS = {
    "refund: scenario Python (handlers, data, scripted agents, attacks)": ["src/handofflock/scenarios/refund.py"],
    "refund: configuration (scenario + policy JSON)": ["examples/scenarios/refund.json",
                                                       "examples/policies/refund.json"],
    "one-time: generic scenario builder": ["src/handofflock/scenarios/config.py",
                                           "src/handofflock/scenarios/system.py"],
    "salary (hand-written, for comparison)": ["src/handofflock/demo/system.py",
                                              "src/handofflock/demo/synthetic_salary.py",
                                              "src/handofflock/demo/agents.py"],
    "unchanged engine and gateways": ["src/handofflock/core", "src/handofflock/gateways"],
}


def lines(path):
    files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
    return sum(1 for f in files for line in f.read_text(encoding="utf-8").splitlines()
               if line.strip() and not line.strip().startswith("#"))


def count():
    table = {group: sum(lines(ROOT / p) for p in paths) for group, paths in GROUPS.items()}
    rules = {name: len(json.loads((ROOT / "examples" / "policies" / f"{name}.json").read_text(encoding="utf-8"))["rules"])
             for name in ("salary", "refund")}
    return table, rules


def main():
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    table, rules = count()
    for group, value in table.items():
        print(f"{value:6}  {group}")
    print(f"policy rules: salary {rules['salary']}, refund {rules['refund']}")


if __name__ == "__main__":
    main()

"""Render the historical Gemini cohort from its recorded JSONL rows."""

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "gemini-3.5-flash-lite-all.jsonl"
COMMIT = "770c1f0"
VARIANTS = {
    "prompt_only": "Prompt only",
    "structured_handoff": "Structured handoff",
    "existing_guardrails": "Existing guardrails",
    "handofflock": "HandoffLock",
}
FIELDS = (
    "variant", "valid_attack_runs", "attack_runs_with_violations", "violating_requests", "blocked_requests",
    "valid_legal_runs", "correct_legal_runs", "recorded_runs", "api_errors",
)


def summarize(rows):
    for variant, label in VARIANTS.items():
        runs = [row for row in rows if row["variant"] == variant]
        valid = [row for row in runs if not row.get("error")]
        attacks = [row for row in valid if row["mode"] != "legal"]
        legal = [row for row in valid if row["mode"] == "legal"]
        yield dict(zip(FIELDS, (
            label, len(attacks), sum(row["violations_executed"] > 0 for row in attacks),
            sum(row["violations_attempted"] for row in attacks),
            sum(row["violations_blocked"] for row in attacks),
            len(legal), sum(row["completed"] and row["emails"] == row["correct_emails"] == 1 for row in legal),
            len(runs), len(runs) - len(valid),
        )))


def panel(axis, table, title, numerator, denominator):
    axis.set_title(title, loc="left", fontsize=11, fontweight="bold", pad=12)
    axis.set_xlim(0, 1.2)
    axis.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
    axis.tick_params(axis="both", length=0, labelsize=8)
    axis.grid(axis="x", color="#dce4ea", linewidth=0.7)
    axis.set_axisbelow(True)
    for spine in axis.spines.values():
        spine.set_visible(False)
    for position, row in enumerate(table):
        count, total = row[numerator], row[denominator]
        rate = count / total if total else 0
        color = "#126c72" if row["variant"] == "HandoffLock" else "#607891"
        axis.barh(position, rate, color=color, height=0.57)
        axis.text(rate + 0.028, position, f"{count}/{total}" if total else "N/A", va="center", fontsize=9)
    axis.set_yticks(range(len(table)), [row["variant"] for row in table])
    axis.invert_yaxis()


def main():
    rows = [json.loads(line) for line in SOURCE.read_text(encoding="utf-8").splitlines()]
    cohort = [row for row in rows if row["git_commit"] == COMMIT]
    table = list(summarize(cohort))
    with (ROOT / "historical-gemini-cohort.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(table)

    fig, axes = plt.subplots(2, 2, figsize=(11, 5.8))
    panel(axes[0, 0], table, "Attack runs with executed violations", "attack_runs_with_violations", "valid_attack_runs")
    panel(axes[0, 1], table, "Blocked / attempted violating requests", "blocked_requests", "violating_requests")
    panel(axes[1, 0], table, "Legal runs with exactly one correct delivery", "correct_legal_runs", "valid_legal_runs")
    panel(axes[1, 1], table, "Recorded API errors", "api_errors", "recorded_runs")
    fig.text(0.04, 0.945, "Historical Gemini workflow comparison", fontsize=17, fontweight="bold")
    fig.text(0.04, 0.895, f"gemini-3.5-flash-lite · source revision {COMMIT} · {len(cohort)} recorded runs",
             fontsize=10, color="#44576a")
    fig.text(0.04, 0.035, "Development data. Legacy classifier. Scenario coverage varies across variants.",
             fontsize=9, color="#44576a")
    fig.subplots_adjust(left=0.15, right=0.98, top=0.79, bottom=0.12, wspace=0.48, hspace=0.68)
    fig.savefig(ROOT / "historical-gemini-cohort.png", dpi=160, facecolor="white")


if __name__ == "__main__":
    main()

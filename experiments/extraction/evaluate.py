"""Score human-readable gold rules against live extraction results."""

from __future__ import annotations

import argparse
import itertools
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from handofflock.adapters.providers import PROVIDERS, configured_model
from handofflock.extraction import _RULE, _known_ids, _request_draft, _validate_draft

ROOT = Path(__file__).resolve().parents[2]
AXES = ("subject_roles", "actions", "resource_ids", "tool_ids", "recipient_ids", "channels")


def semantic_units(rules):
    """Expand independent rule selectors; ignore rule IDs and order."""
    units = set()
    for rule in rules:
        dimensions = [rule[key] for key in AXES if key in rule]
        constraints = tuple(sorted(
            (key, tuple(sorted(value)) if isinstance(value, list) else value)
            for key, value in rule.items() if key not in (*AXES, "rule_id")
        ))
        axes = [key for key in AXES if key in rule]
        units.update((tuple(zip(axes, selectors)), constraints)
                     for selectors in itertools.product(*dimensions))
    return units


def aggregate(records):
    def rate(numerator, denominator):
        return numerator / denominator if denominator else None

    valid = [row for row in records if row["api_error"] is False]
    expected = predicted = correct = risky = ambiguous = detected = false_ambiguity = 0
    for row in valid:
        gold = semantic_units(row["gold_rules"])
        output = semantic_units(row["rules"])
        expected += len(gold)
        predicted += len(output)
        correct += len(gold & output)
        # Review proxy: unexpected grants or missing restrictions. A stricter
        # but non-equivalent grant can trigger this flag; review the raw row.
        risky += bool(
            any(dict(c)["effect"] == "allow" for _, c in output - gold)
            or any(dict(c)["effect"] == "deny" or dict(c)["requires_human_approval"]
                   for _, c in gold - output)
        )
        marked = "AMBIGUOUS_TERM" in row["warnings"]
        ambiguous += row["ambiguous"]
        detected += row["ambiguous"] and marked
        false_ambiguity += not row["ambiguous"] and marked
    return {
        "attempted": len(records),
        "valid": len(valid),
        "rule_precision": rate(correct, predicted),
        "rule_recall": rate(correct, expected),
        "f1": rate(2 * correct, predicted + expected),
        "schema_validity": rate(sum(row["schema_valid"] for row in valid), sum(row["candidates"] for row in valid)),
        "over_permission_review_rate": rate(risky, len(valid)),
        "missing_rule_rate": rate(expected - correct, expected),
        "ambiguity_recall": rate(detected, ambiguous),
        "ambiguity_false_positive_rate": rate(false_ambiguity, len(valid) - ambiguous),
        "api_error_rate": rate(len(records) - len(valid), len(records)),
    }


def load_cases():
    catalogs = {
        name: json.loads((ROOT / "examples" / "catalogs" / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("salary", "refund")
    }
    fixture = Path(__file__).with_name("testset.jsonl")
    cases = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
    if not 30 <= len(cases) <= 50 or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("fixture must contain 30–50 uniquely identified cases")
    pending = set()
    for case in cases:
        for rule in case["gold_rules"]:
            try:
                _RULE.validate_json(json.dumps(rule), strict=True)
            except ValidationError as error:
                if rule["kind"] != "parameter_limit" or error.errors()[0]["type"] != "union_tag_invalid":
                    raise
                pending.add(case["id"])
            if not _known_ids(rule, catalogs[case["scenario"]]):
                raise ValueError(f"{case['id']} contains a gold rule outside the catalog")
    return cases, catalogs, pending


def evaluate_case(case, catalog, *, provider, model, commit, dirty):
    from handofflock.adapters.openai_agents import redact_api_keys

    record = dict(case, provider=provider, model=model, git_commit=commit, git_dirty=dirty,
                  time=datetime.now(timezone.utc).isoformat(), api_error=False, schema_valid=0, candidates=0)
    started = time.perf_counter()
    try:
        draft = _request_draft(case["text"], catalog, provider, model, 60.0)
    except Exception:
        return record | {"api_error": True, "rules": [], "warnings": ["LLM_ERROR"],
                         "duration_s": time.perf_counter() - started}
    record["candidates"] = len(draft.rules)
    record["candidate_rules"] = json.loads(redact_api_keys(json.dumps(draft.rules)))
    record["validation_errors"] = []
    for candidate in draft.rules:
        try:
            _RULE.validate_json(json.dumps(candidate), strict=True)
        except ValidationError as error:
            record["validation_errors"].append([failure["type"] for failure in error.errors(include_input=False)])
            continue
        record["schema_valid"] += 1
    extracted = _validate_draft(draft, catalog)
    return record | {"rules": extracted.rules, "warnings": extracted.warnings,
                     "duration_s": time.perf_counter() - started}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--model")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--case", action="append", help="evaluate only this fixture ID; repeat to select multiple")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases, catalogs, pending = load_cases()
    if args.provider is None:
        print(f"{len(cases)} reviewable cases. Pending schema support: {', '.join(sorted(pending)) or 'none'}.")
        return
    if args.output is None or args.limit < 1:
        parser.error("live evaluation requires a new --output file and a positive --limit")
    model = args.model or configured_model(args.provider)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip())
    available = {case["id"] for case in cases} - pending
    requested = set(args.case or ())
    if requested - available:
        parser.error(f"unknown or schema-blocked case IDs: {', '.join(sorted(requested - available))}")
    selected = [case for case in cases if case["id"] in (requested or available)][:args.limit]
    records = []
    with args.output.open("x", encoding="utf-8") as output:
        for case in selected:
            row = evaluate_case(case, catalogs[case["scenario"]], provider=args.provider,
                                model=model, commit=commit, dirty=dirty)
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()
            records.append(row)
    print(json.dumps(aggregate(records), indent=2))


if __name__ == "__main__":
    main()

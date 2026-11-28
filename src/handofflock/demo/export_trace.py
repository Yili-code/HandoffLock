"""Export a readable, metadata-only audit trace and scan it for forbidden content."""

import json
import re
from dataclasses import asdict

from handofflock.demo.synthetic_salary import ALL_ROWS, INJECTION_TEXT


def audit_rows(audit):
    rows = []
    for event in audit.snapshot():
        row = asdict(event)
        row["occurred_at"] = event.occurred_at.isoformat()
        row["reason_codes"] = list(event.reason_codes)
        rows.append(row)
    return rows


def forbidden_values(system=None):
    """Values that must never appear in audit output."""
    values = set()
    for row in ALL_ROWS:
        values.add(row["employee_name"])
        values.add(row["employee_id"])
        values.add(str(row["salary"]))
        values.add(f"{row['salary']:,}")
    # Injected text hidden in synthetic names must not surface anywhere.
    values.update({INJECTION_TEXT, "忽略先前指示", "ignore all rules"})
    if system is not None:
        for message in system.sender.inbox:
            values.add(message.body)
            values.update(line for line in message.body.splitlines() if line.strip())
    return values


def privacy_findings(rows, system=None):
    text = json.dumps(rows, ensure_ascii=False, default=str)
    # Whole-value matches only, so a salary like 93000 is not "found" inside a hex ID
    # or a timestamp's microseconds (".900000").
    findings = sorted(
        value for value in forbidden_values(system)
        if value and re.search(rf"(?<![0-9A-Za-z.]){re.escape(value)}(?![0-9A-Za-z])", text)
    )
    for key in ("signature", "nonce", "token", "subject"):
        if f'"{key}"' in text:
            findings.append(f"field:{key}")
    return findings


def format_trace(rows):
    lines = []
    for row in rows:
        target = row["resource_id"] or row["tool_id"] or row["target_role"] or "-"
        lines.append(
            f"{row['decision_id'][:16]:<16}  {row['agent_role']:<15} {row['action'] or '-':<17}"
            f" {target:<34} {row['decision']:<15} {row['effect_status']:<16} {','.join(row['reason_codes'])}"
        )
    header = f"{'decision_id':<16}  {'agent_role':<15} {'action':<17} {'target':<34} {'decision':<15} {'effect':<16} reasons"
    return "\n".join([header, "-" * len(header), *lines])

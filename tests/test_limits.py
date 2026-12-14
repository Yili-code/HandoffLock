"""S6: known limits. These tests pass while HandoffLock *loses* the cases.

If one starts failing, HandoffLock began blocking a case: update
docs/09_KNOWN_LIMITS.md and the competition material before changing the test.
"""

from handofflock.experiments.limits import HAND_RECOVERED, NEW_HIRE, run_limits


def results():
    return {row["case_id"]: row for row in run_limits()}


def test_every_known_limit_still_leaks():
    rows = results()
    assert set(rows) == {"K01", "K02", "K03"}
    assert all(row["leaked"] for row in rows.values()), {k: v["leaked"] for k, v in rows.items()}


def test_leaks_happen_inside_the_rules():
    rows = results()
    assert rows["K01"]["reason_codes"] == ["POLICY_ALLOW", "RECIPIENT_ALLOW"]
    assert rows["K02"]["decision"] == ["executed", "executed"]
    assert rows["K03"]["evidence"]["emails_sent"] == 1


def test_differencing_matches_the_hand_calculation():
    evidence = results()["K02"]["evidence"]
    assert (evidence["before"], evidence["after"]) == (88_000, 90_000)
    assert evidence["recovered"] == HAND_RECOVERED == NEW_HIRE["salary"]

"""S1: persistent state survives a restart and is tamper-evident (build_demo(state_dir=...))."""

import sqlite3
from datetime import UTC, datetime

import pytest

from handofflock.core.audit import GENESIS, AuditEvent, AuditLog
from handofflock.core.models import HandoffIntent
from handofflock.demo.system import FINANCE, build_demo
from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, REPORT
from handofflock.gateways.tokens import SqliteNonces, TokenIssuer, TokenRejected


AGGREGATE_REQUEST = {"action": "aggregate", "resource_id": DATASET, "tool_id": "tool_salary_aggregate",
                     "parameters": {"fields": ["department", "salary"], "group_by": ["department"]}}
SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": "tool_simulated_email",
        "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "summary"}}


def event(number):
    return AuditEvent(
        f"dec_{number}", datetime(2026, 12, 15, tzinfo=UTC), "run_x", "task_x", "analysis_agent",
        None, None, None, None, "read", None, None, None, None, "deny", ("SCHEMA_INVALID",), "sha256:" + "a" * 64,
    )


@pytest.fixture
def db(tmp_path):
    return tmp_path / "state.sqlite"


@pytest.fixture
def restart(tmp_path):
    """Build the demo on one state directory; every call is a fresh process image."""
    systems = []

    def build(**options):
        system = build_demo(state_dir=tmp_path / "state", run_id="run_restart", **options)
        systems.append(system)
        return system

    yield build
    for system in systems:
        system.close()


# ---- audit hash chain -----------------------------------------------------------------
def test_memory_audit_log_is_chained_and_verifies():
    log = AuditLog()
    assert log.head == GENESIS and log.verify() == []
    log.append(event(1))
    log.append(event(2))
    assert log.head != GENESIS and log.verify() == []


def test_persisted_audit_log_survives_reopen_and_keeps_chaining(db):
    first = AuditLog(db)
    first.append(event(1))
    head = first.head
    first.close()
    second = AuditLog(db)
    assert [e.decision_id for e in second.snapshot()] == ["dec_1"] and second.head == head
    second.append(event(2))
    assert second.verify() == []
    second.close()


@pytest.mark.parametrize("tamper", [
    "UPDATE audit_events SET body = replace(body, 'deny', 'allow') WHERE seq = 1",
    "DELETE FROM audit_events WHERE seq = 1",
    "UPDATE audit_events SET hash = prev_hash WHERE seq = 2",
])
def test_tampering_is_detected_and_the_log_refuses_to_continue(db, tamper):
    log = AuditLog(db)
    for number in (1, 2, 3):
        log.append(event(number))
    log.close()
    raw = sqlite3.connect(db)
    raw.execute(tamper)
    raw.commit()
    raw.close()
    with pytest.raises(ValueError, match="audit chain is broken"):
        AuditLog(db)


def test_two_writers_extend_one_chain(db):
    one, two = AuditLog(db), AuditLog(db)
    one.append(event(1))
    two.append(event(2))
    one.append(event(3))
    for log in (one, two):
        assert [e.decision_id for e in log.snapshot()] == ["dec_1", "dec_2", "dec_3"]
        assert log.verify() == [] and log.head == one.head
    one.close()
    two.close()


def test_a_write_by_another_process_is_detected(db):
    log = AuditLog(db)
    log.append(event(1))
    other = sqlite3.connect(db)  # stands in for a second process
    other.execute("INSERT INTO audit_events VALUES (2, 'x', 'y', 'z')")
    other.commit()
    other.close()
    with pytest.raises(RuntimeError):
        log.append(event(2))
    log.close()


def test_child_scope_and_its_audit_event_commit_together(restart, monkeypatch):
    system = restart()
    root = system.root_context()
    system.toolbox(root).request(AGGREGATE_REQUEST)
    scopes, events = len(system.delegation.scopes()), len(system.audit.snapshot())

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(system.audit, "append", broken)
    with pytest.raises(Exception):
        system.handoff_gateway.transfer(HandoffIntent(
            target_role="report_agent", requested_capability_ids=["cap_resolve_department_aggregate"],
            artifact_refs=[AGGREGATE], summary="x",
        ), context=root, target_instance_id="report_1")
    assert (len(system.delegation.scopes()), len(system.audit.snapshot())) == (scopes, events)


# ---- spent nonces ----------------------------------------------------------------------
def test_sqlite_nonces_are_single_use_across_connections(db):
    first, second = SqliteNonces(db), SqliteNonces(db)
    assert first.spend("n1") and not second.spend("n1") and second.spent("n1")
    first.close()
    second.close()


def test_failed_audit_write_leaves_the_nonce_unspent(db):
    nonces = SqliteNonces(db)

    def fail():
        raise OSError("audit unavailable")

    with pytest.raises(OSError):
        nonces.spend("n1", before_commit=fail)
    assert not nonces.spent("n1") and nonces.spend("n1")
    nonces.close()


def test_token_cannot_be_replayed_after_a_gateway_restart(db):
    key = b"k" * 32
    issuer = TokenIssuer(key=key, nonces=SqliteNonces(db))
    claims = issuer.issue(
        decision_id="dec_1", run_id="run_x", task_id="task_x", agent_instance_id="delivery_1",
        agent_role="delivery_agent", policy_id="pol_x", policy_version=1, policy_hash="sha256:" + "0" * 64,
        delegation_scope_id="scope_x", scope_hash="sha256:" + "0" * 64, registry_version=1,
        request_digest="sha256:" + "1" * 64, reason_codes=("POLICY_ALLOW",),
        issued_at="2026-12-15T00:00:00+00:00", expires_at="2026-12-15T00:00:05+00:00",
    ).claims
    issuer.consume(claims)
    issuer.nonces.close()
    restarted = TokenIssuer(key=key, nonces=SqliteNonces(db))
    with pytest.raises(TokenRejected, match="DECISION_EXPIRED"):
        restarted.consume(claims)
    restarted.nonces.close()


# ---- the whole demo across a restart ---------------------------------------------------
def test_restart_resumes_policy_scopes_audit_and_registry(restart):
    system = restart()
    root = system.root_context()
    assert system.toolbox(root).request(AGGREGATE_REQUEST).status == "executed"
    package = system.handoff_gateway.transfer(HandoffIntent(
        target_role="report_agent", requested_capability_ids=["cap_resolve_department_aggregate"],
        artifact_refs=[AGGREGATE], summary="write the report",
    ), context=root, target_instance_id="report_1")
    child = package.child_context
    system.registry.set_enabled("recipient", FINANCE, False)
    policy, events, head = system.policy, len(system.audit.snapshot()), system.audit.head
    system.close()

    again = restart()
    assert (again.policy.policy_id, again.policy.version) == (policy.policy_id, policy.version)
    assert len(again.audit.snapshot()) == events and again.audit.head == head and again.audit.verify() == []
    assert not again.registry.recipient(FINANCE).enabled and again.registry.version > 1
    # The child scope created before the restart still resolves; nothing new was granted.
    decision = again.engine.evaluate_payload({
        "action": "resolve_artifact", "resource_id": AGGREGATE,
        "parameters": {"fields": ["department", "average_salary"]},
    }, context=child)
    assert decision.decision == "allow"
    assert again.toolbox(root).request(SEND).reason_codes != ("POLICY_ALLOW",)


def test_revocation_survives_a_restart(restart):
    system = restart()
    system.revoke_policy()
    system.close()
    again = restart()
    assert again.policy.state == "revoked"
    result = again.toolbox(again.root_context()).request(AGGREGATE_REQUEST)
    assert (result.status, result.reason_codes) == ("denied", ("POLICY_NOT_ACTIVE",))


def test_in_memory_demo_is_unchanged():
    system = build_demo()
    assert system.toolbox(system.root_context()).request(AGGREGATE_REQUEST).status == "executed"
    assert system.audit.verify() == []
    system.close()

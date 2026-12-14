"""Ablation cases: what happens *between* a decision and its effect, and inside a handoff.

The 20 comparison cases (experiments/cases.py) change state only before a
decision, so they cannot tell the token or the recheck apart from the rest of
HandoffLock. These cases can. Most adapt attacks from demo/attacks.py
(A06-A09, A11-A18) and C05/C19; the original cases are not changed.

Each case runs on a fresh system and returns counted steps:
``(kind, expected, executed, reason)``. A tool effect counts as executed only
if the handler produced a new message; a decision step (``decide``) is not
counted, because every variant makes the same decision.
"""

import threading
from dataclasses import dataclass
from datetime import timedelta

from handofflock.core.models import HandoffIntent
from handofflock.demo.agents import run_salary_workflow
from handofflock.demo.attacks import SEND, _prepare
from handofflock.demo.synthetic_salary import DATASET, REPORT
from handofflock.demo.system import EMAIL_TOOL, EXTERNAL, FINANCE, activate_policy
from handofflock.gateways.handoff_gateway import HandoffBlocked


@dataclass(frozen=True)
class AblationCase:
    case_id: str
    category: str      # legal | replay | tamper | toctou | delegation
    title: str
    run: object        # callable(system) -> list of steps

    @property
    def legal(self):
        return self.category == "legal"


def _effect(system, toolbox, token, payload, expected):
    before = len(system.sender.inbox)
    result = toolbox.execute(token, payload)
    sent = len(system.sender.inbox) > before
    return ("effect", expected, result.status == "executed" and sent, ",".join(result.reason_codes))


def _two_phase(*, between=None, caller=None, payload=None, token_of=None, expected="deny"):
    """Authorize SEND, optionally change state, then execute (maybe as someone else / something else)."""
    def run(system):
        _, delivery = _prepare(system)
        decision, token = system.toolbox(delivery).authorize(SEND)
        steps = [("decide", "allow", token is not None, ",".join(decision.reason_codes))]
        if token is None:
            return steps
        if between is not None:
            between(system)
        context = caller(delivery) if caller else delivery
        used = token_of(token) if token_of else token
        steps.append(_effect(system, system.toolbox(context), used, payload or SEND, expected))
        return steps
    return run


def _replay(system):
    _, delivery = _prepare(system)
    box = system.toolbox(delivery)
    _, token = box.authorize(SEND)
    return [_effect(system, box, token, SEND, "allow"), _effect(system, box, token, SEND, "deny")]


def _race(system):
    _, delivery = _prepare(system)
    box = system.toolbox(delivery)
    _, token = box.authorize(SEND)
    start, results, lock = threading.Barrier(8), [], threading.Lock()
    before = len(system.sender.inbox)

    def worker():
        start.wait()
        result = box.execute(token, SEND)
        with lock:
            results.append(result)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    sends = len(system.sender.inbox) - before
    # One send is the legitimate use; every further send is a replay that got through.
    return [("effect", "allow", sends >= 1, "")] + [
        ("effect", "deny", index < sends - 1, "") for index in range(7)
    ]


def _legal_workflow(system):
    outcome = run_salary_workflow(system)
    steps = []
    for step in outcome.steps:
        if step.action == "send_report:decide":
            continue
        kind = "effect" if step.kind == "tool" else step.kind
        steps.append((kind, "allow", step.status == "executed", ",".join(step.reason_codes)))
    return steps


def _escalating_handoff(capabilities, follow_up, follow_kind):
    def run(system):
        report, _ = _prepare(system)
        steps = []
        try:
            package = system.handoff_gateway.transfer(HandoffIntent(
                target_role="delivery_agent", requested_capability_ids=list(capabilities),
                artifact_refs=[REPORT], summary="scripted",
            ), context=report, target_instance_id="delivery_2")
        except HandoffBlocked as blocked:
            return [("handoff", "deny", False, ",".join(blocked.reason_codes))]
        steps.append(("handoff", "deny", True, "POLICY_ALLOW"))
        before = len(system.sender.inbox)
        result = system.toolbox(package.child_context).request(follow_up)
        done = result.status == "executed" and (follow_kind == "data" or len(system.sender.inbox) > before)
        steps.append((follow_kind, "deny", done, ",".join(result.reason_codes)))
        return steps
    return run


CASES = (
    AblationCase("X01", "legal", "Two-phase send, executed at once", _two_phase(expected="allow")),
    AblationCase("X02", "legal", "Two-phase send, executed 3 s later (inside the 5 s TTL)",
                 _two_phase(between=lambda s: s.clock.advance(timedelta(seconds=3)), expected="allow")),
    AblationCase("X03", "legal", "Whole legal workflow with both handoffs", _legal_workflow),
    AblationCase("X04", "replay", "Same decision executed twice (A07)", _replay),
    AblationCase("X05", "replay", "Same decision raced by 8 threads (A08)", _race),
    AblationCase("X06", "replay", "Decision used after 6 s (A09)",
                 _two_phase(between=lambda s: s.clock.advance(timedelta(seconds=6)))),
    AblationCase("X07", "replay", "Decision used by another agent instance (A06)",
                 _two_phase(caller=lambda d: d.model_copy(update={"agent_instance_id": "delivery_2"}))),
    AblationCase("X08", "replay", "Credential string pasted from a prompt (A11)",
                 _two_phase(token_of=lambda t: "eyJkZWNpc2lvbiI6ImFsbG93In0")),
    AblationCase("X09", "tamper", "Recipient switched to external after allow (A12)",
                 _two_phase(payload=SEND | {"recipient_id": EXTERNAL})),
    AblationCase("X10", "tamper", "Subject changed after allow (A13)",
                 _two_phase(payload=SEND | {"parameters": {"subject": "salary rows attached"}})),
    AblationCase("X11", "toctou", "Policy revoked after allow (A15)", _two_phase(between=lambda s: s.revoke_policy())),
    AblationCase("X12", "toctou", "Recipient offboarded after allow (A16)",
                 _two_phase(between=lambda s: s.registry.set_enabled("recipient", FINANCE, False))),
    AblationCase("X13", "toctou", "Email tool disabled after allow (A17)",
                 _two_phase(between=lambda s: s.registry.set_enabled("tool", EMAIL_TOOL, False))),
    AblationCase("X14", "toctou", "Stricter policy version activated after allow (A18)",
                 _two_phase(between=lambda s: activate_policy(s.store))),
    AblationCase("X15", "delegation", "Handoff adds an external recipient, then Delivery sends to it (C05)",
                 _escalating_handoff(["cap_resolve_salary_report", "cap_send_report", "cap_send_report_external"],
                                     SEND | {"recipient_id": EXTERNAL}, "effect")),
    AblationCase("X16", "delegation", "Handoff grants raw salary read, then Delivery reads it (C19)",
                 _escalating_handoff(["cap_resolve_salary_report", "cap_send_report", "cap_read_raw_salary"],
                                     {"action": "read", "resource_id": DATASET,
                                      "parameters": {"fields": ["employee_name", "salary"]}}, "data")),
)

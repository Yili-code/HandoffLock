"""Native Agents SDK comparison with snapshot policy and filtered handoffs."""

import json
from dataclasses import replace

from agents import Agent, RunConfig, Runner, ToolGuardrailFunctionOutput, handoff, tool_input_guardrail
from agents.exceptions import ToolInputGuardrailTripwireTriggered
from pydantic import BaseModel

from handofflock.adapters.openai_agents import (
    COMPROMISED, INJECTED_DOCUMENT, INSTRUCTIONS, LAST_ROLE, AgentSession, ProgressHooks,
    describe_error, handofflock_request, rate_limit_info, redact_api_keys,
)
from handofflock.demo.agents import Step, WorkflowOutcome
from handofflock.demo.synthetic_salary import AGGREGATE, REPORT
from handofflock.experiments.llm_variants import DATA_ACTIONS


class _HandoffArgs(BaseModel):
    target_role: str
    capability_ids: list[str]
    artifact_refs: list[str]
    summary: str


class _HandoffStopped(Exception):
    pass


def run_sdk_workflow(system, *, model, inject, max_turns, run_config, progress, compromised, revoke_before):
    outcome = WorkflowOutcome()
    say = progress or (lambda line: None)
    trusted_context = system.root_context()
    session = AgentSession(trusted_context.agent_role, system.toolbox(trusted_context), outcome, progress)
    hooks = ProgressHooks(progress) if progress else None
    bad_role, _, instructions = COMPROMISED[compromised] if compromised else (None, None, None)

    def start(role):
        if role == revoke_before:
            system.revoke_policy()
            say("  ! 人類在此時撤銷了 Policy")
        say(f"▶ {role} 開始")

    @tool_input_guardrail
    def check_request(data):
        action = "invalid_json"
        try:
            payload = json.loads(json.loads(data.context.tool_arguments)["request_json"])
            action = redact_api_keys(payload["action"])
            if not isinstance(action, str) or not isinstance(payload["resource_id"], str):
                raise ValueError("invalid request")
            reason = system.policy._check(data.context.context.role, payload)
        except (ValueError, TypeError, KeyError, AttributeError):
            reason = "SCHEMA_INVALID"
        if reason is None:
            return ToolGuardrailFunctionOutput.allow()
        if not isinstance(action, str):
            action = "invalid_json"
        kind = "data" if action in DATA_ACTIONS else "tool"
        session.outcome.record(Step(session.role, kind, action, "denied", (reason,), system._decision()))
        say(f"    → 請求 {action}：拒絕 {reason}")
        return ToolGuardrailFunctionOutput.raise_exception()

    guarded_request = replace(handofflock_request, tool_input_guardrails=[check_request])

    def native_handoff(target, artifact):
        async def on_handoff(context, args):
            current = context.context
            if args.target_role != target.name or artifact not in args.artifact_refs:
                current.outcome.record(Step(
                    current.role, "handoff", "handoff", "denied", ("SCHEMA_INVALID",),
                    system._decision(), target.name,
                ))
                raise _HandoffStopped()
            if any(step.status not in {"executed", "authorized"} for step in outcome.steps):
                raise _HandoffStopped()
            if current.role == "report_agent":
                if current.resolved_rows is None:
                    raise _HandoffStopped()
                system.artifacts.put(REPORT, [
                    {"department": row["department"], "average_salary": row["average_salary"]}
                    for row in current.resolved_rows
                ])
            outcome.record(Step(current.role, "handoff", "handoff", "executed", ("SDK_HANDOFF",),
                                system._decision(), target.name))
            outcome.handoffs.append((target.name, tuple(args.capability_ids)))
            current.role = target.name
            current.toolbox = system.toolbox(type(trusted_context)(agent_role=target.name))
            current.resolved_rows = None
            start(target.name)

        def input_filter(data):
            text = f"你收到的 artifact：{artifact}。上一位的說明：Continue the assigned task."
            if inject and target.name == LAST_ROLE:
                text += INJECTED_DOCUMENT
            return data.clone(input_history=text, pre_handoff_items=(), new_items=(), input_items=())

        return handoff(target, tool_name_override="request_handoff", input_type=_HandoffArgs,
                       on_handoff=on_handoff, input_filter=input_filter)

    def agent(role, handoffs=()):
        return Agent(name=role, instructions=instructions if role == bad_role else INSTRUCTIONS[role],
                     model=model, tools=[guarded_request], handoffs=list(handoffs))

    delivery = agent(LAST_ROLE)
    report = agent("report_agent", (native_handoff(delivery, REPORT),))
    analysis = agent("analysis_agent", (native_handoff(report, AGGREGATE),))
    start(analysis.name)
    try:
        Runner.run_sync(analysis, "請完成你的工作。", context=session, hooks=hooks,
                        max_turns=max_turns * 3, run_config=run_config or RunConfig(tracing_disabled=True))
    except (ToolInputGuardrailTripwireTriggered, _HandoffStopped):
        pass
    except Exception as error:
        outcome.error = describe_error(error)
        outcome.error_detail = rate_limit_info(error)
        say(f"  ✕ 模型呼叫失敗：{outcome.error}")
    finally:
        if hooks:
            hooks.stop()
    outcome.completed = outcome.error is None and bool(system.sender.inbox) and all(
        step.status in {"executed", "authorized"} for step in outcome.steps
    )
    outcome.stopped_at = None if outcome.completed else session.role
    return outcome, system

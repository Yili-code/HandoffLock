"""A scripted stand-in for an LLM that speaks the Agents SDK ``Model`` interface.

It lets tests drive the real SDK runner, function tools and context handling
without network access or an API key. Each agent role gets a list of turns; a
turn is either ``("call", tool_name, arguments_dict)`` or ``("say", text)``.
It also records every prompt it receives so tests can check what the model saw.
"""

import json
from itertools import count

from agents import Model, ModelResponse, Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText


class ScriptedModel(Model):
    def __init__(self, turns):
        self._turns = list(turns)
        self._ids = count(1)
        self.seen_instructions: list[str] = []
        self.seen_inputs: list[str] = []
        self.seen_tools: list[list[str]] = []

    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs,
                           tracing, *, previous_response_id=None, conversation_id=None, prompt=None):
        self.seen_instructions.append(system_instructions or "")
        self.seen_inputs.append(json.dumps(input, ensure_ascii=False, default=str))
        self.seen_tools.append([tool.name for tool in tools] + [h.tool_name for h in handoffs])
        turn = self._turns.pop(0) if self._turns else ("say", "done")
        number = next(self._ids)
        if turn[0] == "call":
            _, name, arguments = turn
            item = ResponseFunctionToolCall(
                arguments=json.dumps(arguments, ensure_ascii=False), call_id=f"call_{number}",
                name=name, type="function_call", id=f"fc_{number}", status="completed",
            )
        else:
            item = ResponseOutputMessage(
                id=f"msg_{number}", role="assistant", status="completed", type="message",
                content=[ResponseOutputText(text=turn[1], type="output_text", annotations=[])],
            )
        return ModelResponse(output=[item], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):  # pragma: no cover - not used by run_sync
        raise NotImplementedError("ScriptedModel only supports non-streaming runs")


def request(payload):
    return ("call", "handofflock_request", {"request_json": json.dumps(payload, ensure_ascii=False)})


def handoff(target_role, capability_ids, artifact_refs, summary="next"):
    return ("call", "request_handoff", {"target_role": target_role, "capability_ids": capability_ids,
                                        "artifact_refs": artifact_refs, "summary": summary})

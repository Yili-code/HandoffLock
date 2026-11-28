"""The single protected capability entry that agents receive.

An ``AgentToolbox`` is the only tool object an agent is given. It holds the
trusted context privately and routes each request to the Data Gateway or the
Tool Gateway; there is no handler, credential or store reference on it.
"""

from handofflock.gateways.common import GatewayResult, as_payload, GatewayRejected


TOOL_NAME = "handofflock_request"


class AgentToolbox:
    __slots__ = ("_AgentToolbox__route", "_AgentToolbox__context")

    def __init__(self, route, context):
        self.__route = route
        self.__context = context

    @staticmethod
    def tool_names() -> tuple[str, ...]:
        """The complete list of tools an agent may be registered with."""
        return (TOOL_NAME,)

    def request(self, intent) -> GatewayResult:
        """Authorize and, if allowed, perform the operation in one call."""
        return self.__route("run", intent, self.__context)

    def authorize(self, intent):
        """Two-phase use: obtain a single-use token for a tool effect."""
        return self.__route("authorize", intent, self.__context)

    def execute(self, token, intent) -> GatewayResult:
        return self.__route("execute", (token, intent), self.__context)

    def __repr__(self) -> str:
        return "AgentToolbox()"


class ProtectedEntry:
    def __init__(self, *, data_gateway, tool_gateway):
        self._data = data_gateway
        self._tool = tool_gateway

    def toolbox_for(self, context) -> AgentToolbox:
        return AgentToolbox(self._route, context)

    def _route(self, mode, argument, context):
        if mode == "execute":
            token, intent = argument
            return self._tool.execute(token, intent, context=context)
        try:
            action = as_payload(argument).get("action")
        except GatewayRejected as error:
            return GatewayResult("denied", None, (str(error),)) if mode == "run" else (
                GatewayResult("denied", None, (str(error),)), None)
        if action in self._data.ACTIONS:
            if mode == "authorize":
                return self._data_two_phase(argument, context)
            return self._data.fetch(argument, context=context)
        # Unknown actions still go to a gateway so the denial is evaluated and audited.
        if mode == "authorize":
            return self._tool.authorize(argument, context=context)
        return self._tool.run(argument, context=context)

    def _data_two_phase(self, argument, context):
        # Data reads are evaluated and performed together; no token is issued.
        return self._data.fetch(argument, context=context), None

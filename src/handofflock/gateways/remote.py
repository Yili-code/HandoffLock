"""Agent-side client for the Gateway service (``build_demo(transport="http")``).

This module imports no gateway, handler, store or key code. ``RemoteSystem``
offers the same surface as ``DemoSystem`` (docs/FINALS_CONTRACT.md C3), but
every call goes to the service process; what this process holds is opaque
context and token handles.

``RemoteSystem`` is the trusted orchestrator's object: it carries the admin
secret. ``AgentClient`` is what an agent process gets: a URL and context
handles, no admin secret.
"""

import json
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from handofflock.gateways.handoff_gateway import HandoffBlocked


class ServiceError(RuntimeError):
    def __init__(self, status, code):
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


@dataclass(frozen=True)
class RemoteResult:
    status: str
    decision_id: str | None
    reason_codes: tuple[str, ...]
    output: object = None
    effect_decision_id: str | None = None

    @property
    def allowed(self) -> bool:
        return self.status == "executed"


@dataclass(frozen=True)
class RemoteContext:
    """Display fields of a context created in the service, plus its handle."""

    handle: str = field(repr=False)
    run_id: str
    task_id: str
    agent_instance_id: str
    agent_role: str
    policy_id: str
    policy_version: int
    delegation_scope_id: str
    authenticated_human_principal: str | None = None


@dataclass(frozen=True)
class RemoteToken:
    handle: str = field(repr=False)


@dataclass(frozen=True)
class RemotePackage:
    child_context: RemoteContext
    artifact_refs: tuple[str, ...]
    summary: str
    child_scope_id: str


@dataclass(frozen=True)
class RemoteMessage:
    message_id: str
    recipient_id: str
    channel: str
    artifact_id: str
    subject: str
    body: str


def _context(data) -> RemoteContext:
    known = RemoteContext.__dataclass_fields__
    return RemoteContext(**{key: value for key, value in data.items() if key in known})


def _result(data) -> RemoteResult:
    return RemoteResult(data["status"], data["decision_id"], tuple(data["reason_codes"]),
                        data.get("output"), data.get("effect_decision_id"))


def _jsonable(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


class AgentClient:
    """HTTP calls an agent may make. Holds no admin secret."""

    def __init__(self, url, *, admin_secret=None, timeout=30):
        self.url = url.rstrip("/")
        self._admin = admin_secret
        self._timeout = timeout

    def call(self, path, body=None, *, admin=False):
        data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.url + path, data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
        if admin and self._admin:
            request.add_header("Authorization", f"Bearer {self._admin}")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            try:
                code = json.loads(error.read()).get("error", "HTTP_ERROR")
            except ValueError:
                code = "HTTP_ERROR"
            raise ServiceError(error.code, code) from None

    def toolbox(self, context: RemoteContext):
        return RemoteToolbox(self, context)

    def transfer(self, intent, *, context: RemoteContext, target_instance_id: str) -> RemotePackage:
        data = self.call("/v1/handoff", {"context": context.handle, "intent": _jsonable(intent),
                                         "target_instance_id": target_instance_id})
        if "blocked" in data:
            raise HandoffBlocked(data["blocked"])
        return RemotePackage(_context(data["child_context"]), tuple(data["artifact_refs"]),
                             data["summary"], data["child_scope_id"])


class RemoteToolbox:
    """Same calls as AgentToolbox; the context and tokens are handles."""

    __slots__ = ("_client", "_context")

    def __init__(self, client, context):
        self._client = client
        self._context = context

    @staticmethod
    def tool_names():
        return ("handofflock_request",)

    def request(self, intent) -> RemoteResult:
        return _result(self._client.call("/v1/request", {"context": self._context.handle,
                                                         "payload": _jsonable(intent)}))

    def authorize(self, intent):
        data = self._client.call("/v1/authorize", {"context": self._context.handle, "payload": _jsonable(intent)})
        return _result(data["result"]), RemoteToken(data["token"]) if data["token"] else None

    def execute(self, token, intent) -> RemoteResult:
        handle = token.handle if isinstance(token, RemoteToken) else token
        return _result(self._client.call("/v1/execute", {"context": self._context.handle, "token": handle,
                                                         "payload": _jsonable(intent)}))

    def __repr__(self):
        return "RemoteToolbox()"


class _Handoffs:
    def __init__(self, client):
        self._client = client

    def transfer(self, intent, *, context, target_instance_id):
        return self._client.transfer(intent, context=context, target_instance_id=target_instance_id)


class _Artifacts:
    def __init__(self, client):
        self._client = client

    def put(self, resource_id, rows):
        self._client.call("/v1/artifacts", {"resource_id": resource_id, "rows": list(rows)}, admin=True)


class _Registry:
    def __init__(self, client):
        self._client = client

    def set_enabled(self, kind, identifier, enabled):
        self._client.call("/v1/registry", {"kind": kind, "identifier": identifier, "enabled": enabled}, admin=True)

    @property
    def version(self):
        return self._client.call("/v1/state", admin=True)["registry_version"]


class _Sender:
    def __init__(self, client):
        self._client = client

    @property
    def inbox(self):
        return [RemoteMessage(**message) for message in self._client.call("/v1/state", admin=True)["inbox"]]


class _Audit:
    def __init__(self, client):
        self._client = client

    def snapshot(self):
        from handofflock.core.audit import event_from_json

        return tuple(event_from_json(body) for body in self._client.call("/v1/state", admin=True)["audit"])

    def verify(self):
        return [] if self._client.call("/v1/state", admin=True)["audit_verified"] else ["audit chain is broken"]


class _Counter:
    def __init__(self, client):
        self._client = client

    @property
    def calls(self):
        return self._client.call("/v1/state", admin=True)["counter"]


class _Handlers:
    def __init__(self, client):
        self.counter = _Counter(client)


class RemoteSystem:
    """The orchestrator's view of a Gateway service; same names as DemoSystem."""

    def __init__(self, client: AgentClient, process=None):
        self.client = client
        self._process = process
        self.handoff_gateway = _Handoffs(client)
        self.artifacts = _Artifacts(client)
        self.registry = _Registry(client)
        self.sender = _Sender(client)
        self.audit = _Audit(client)
        self.handlers = _Handlers(client)
        state = client.call("/v1/state", admin=True)
        self.run_id = state["run_id"]

    @property
    def url(self):
        return self.client.url

    @property
    def policy(self):
        from handofflock.core.models import PolicyDocument

        return PolicyDocument.model_validate(self.client.call("/v1/state", admin=True)["policy"])

    def root_context(self, *, instance="analysis_1") -> RemoteContext:
        return _context(self.client.call("/v1/root_context", {"instance": instance}, admin=True))

    def toolbox(self, context):
        return self.client.toolbox(context)

    def revoke_policy(self):
        self.client.call("/v1/revoke", admin=True)

    def handler_calls(self):
        return sum(self.handlers.counter.calls.values()) + len(self.sender.inbox)

    def close(self):
        if self._process is None:
            return
        try:
            self.client.call("/v1/shutdown", admin=True)
        except (ServiceError, OSError):
            pass
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._process = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def start_service(*, state_dir=None, run_id=None, dataset="basic", small_group=False, rules=None,
                  startup_timeout=30) -> RemoteSystem:
    """Start the Gateway service in a child process and connect to it."""
    import os
    import tempfile

    secret = secrets.token_urlsafe(32)
    command = [sys.executable, "-m", "handofflock.gateways.service", "--dataset", dataset]
    if state_dir is not None:
        command += ["--state-dir", str(state_dir)]
    if run_id is not None:
        command += ["--run-id", run_id]
    if small_group:
        command.append("--small-group")
    rules_file = None
    if rules is not None:
        handle, rules_file = tempfile.mkstemp(suffix=".json")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump([_jsonable(rule) for rule in rules], stream)
        command += ["--rules-file", rules_file]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    process.stdin.write(secret + "\n")
    process.stdin.close()
    line = []
    reader = threading.Thread(target=lambda: line.append(process.stdout.readline()), daemon=True)
    reader.start()
    reader.join(startup_timeout)
    if rules_file is not None:
        os.unlink(rules_file)
    if not line or not line[0].startswith("READY "):
        process.kill()
        raise RuntimeError("gateway service did not start")
    port = int(line[0].split()[1])
    return RemoteSystem(AgentClient(f"http://127.0.0.1:{port}", admin_secret=secret), process)

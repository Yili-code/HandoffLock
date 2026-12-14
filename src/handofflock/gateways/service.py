"""Gateway service: the whole trusted side in its own process (``build_demo(transport="http")``).

Everything that can cause an effect stays in this process: the policy store,
the gateways, the tool handlers, the sender key, token signing keys and the
audit log. The agent process talks to it over HTTP on 127.0.0.1 and holds only
opaque random handles:

- a *context handle* stands for one TrustedExecutionContext created here (the
  root context, or the child context of an approved handoff). The agent cannot
  build or edit a context; an unknown handle is refused.
- a *token handle* stands for a decision token kept here. The signed token and
  its key never leave this process.

Administrative calls (root context, artifacts, revocation, registry, reading
the inbox and audit, shutdown) need the admin secret that the parent process
wrote to this process's stdin at start. Agents are never given it.

Run: ``python -m handofflock.gateways.service [--state-dir D] [--run-id R]
[--dataset basic] [--small-group] [--rules-file F]``; first line of stdin is the
admin secret; prints ``READY <port>`` once listening.
"""

import argparse
import hmac
import json
import secrets
import sys
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from handofflock.core.audit import event_json
from handofflock.gateways.handoff_gateway import HandoffBlocked


MAX_BODY = 1 << 20


class Refused(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


class GatewayService:
    def __init__(self, system, admin_secret: str):
        self._system = system
        self._admin = admin_secret.encode("utf-8")
        self._contexts = {}
        self._tokens = {}
        self._lock = threading.Lock()

    # ---- handles ----------------------------------------------------------
    def _new_context_handle(self, context):
        handle = "ctx_" + secrets.token_urlsafe(24)
        with self._lock:
            self._contexts[handle] = context
        return {"handle": handle, **context.model_dump(mode="json")}

    def _context(self, body):
        handle = body.get("context")
        with self._lock:
            context = self._contexts.get(handle) if isinstance(handle, str) else None
        if context is None:
            raise Refused(403, "UNKNOWN_CONTEXT")
        return context

    def is_admin(self, header):
        if not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[len("Bearer "):].encode("utf-8"), self._admin)

    # ---- agent calls --------------------------------------------------------
    def request(self, body):
        context = self._context(body)
        return _result(self._system.toolbox(context).request(body.get("payload")))

    def authorize(self, body):
        context = self._context(body)
        result, token = self._system.toolbox(context).authorize(body.get("payload"))
        reference = None
        if token is not None:
            reference = "tok_" + secrets.token_urlsafe(24)
            with self._lock:
                self._tokens[reference] = (token, body["context"])
        return {"result": _result(result), "token": reference}

    def execute(self, body):
        context = self._context(body)
        with self._lock:
            # A token handle is only good for the context it was issued to; reuse is
            # still caught by the gateway's nonce, so the entry is kept for replay tests.
            token, owner = self._tokens.get(body.get("token"), (None, None))
        if token is None or owner != body["context"]:
            raise Refused(403, "UNKNOWN_TOKEN")
        return _result(self._system.toolbox(context).execute(token, body.get("payload")))

    def handoff(self, body):
        context = self._context(body)
        try:
            package = self._system.handoff_gateway.transfer(
                body.get("intent"), context=context, target_instance_id=str(body.get("target_instance_id")),
            )
        except HandoffBlocked as blocked:
            return {"blocked": list(blocked.reason_codes)}
        return {
            "child_context": self._new_context_handle(package.child_context),
            "artifact_refs": list(package.artifact_refs), "summary": package.summary,
            "child_scope_id": package.child_scope_id,
        }

    # ---- admin calls --------------------------------------------------------
    def root_context(self, body):
        return self._new_context_handle(self._system.root_context(instance=body.get("instance", "analysis_1")))

    def put_artifact(self, body):
        self._system.artifacts.put(body["resource_id"], body["rows"])
        return {}

    def revoke(self, _body):
        self._system.revoke_policy()
        return {}

    def set_enabled(self, body):
        self._system.registry.set_enabled(body["kind"], body["identifier"], bool(body["enabled"]))
        return {"version": self._system.registry.version}

    def state(self, _body):
        system = self._system
        doc, _ = system.store.get(system.policy.policy_id, system.policy.version)
        return {
            "run_id": system.run_id,
            "policy": doc.model_dump(mode="json"),
            "inbox": [asdict(message) for message in system.sender.inbox],
            "audit": [event_json(event) for event in system.audit.snapshot()],
            "audit_verified": system.audit.verify() == [],
            "counter": dict(system.handlers.counter.calls),
            "registry_version": system.registry.version,
        }


AGENT_ROUTES = {"/v1/request": "request", "/v1/authorize": "authorize", "/v1/execute": "execute",
                "/v1/handoff": "handoff"}
ADMIN_ROUTES = {"/v1/root_context": "root_context", "/v1/artifacts": "put_artifact",
                "/v1/revoke": "revoke", "/v1/registry": "set_enabled", "/v1/state": "state"}


def _result(result):
    return {"status": result.status, "decision_id": result.decision_id,
            "reason_codes": list(result.reason_codes), "output": result.output,
            "effect_decision_id": result.effect_decision_id}


def make_handler(service, server_ref):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # never log bodies (they can carry data); the audit log is the record

        def _reply(self, status, body):
            data = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/v1/health":
                return self._reply(200, {"ok": True})
            return self._reply(404, {"error": "NOT_FOUND"})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise Refused(413, "BODY_TOO_LARGE")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise Refused(400, "SCHEMA_INVALID")
                if self.path == "/v1/shutdown":
                    if not service.is_admin(self.headers.get("Authorization")):
                        raise Refused(403, "ADMIN_REQUIRED")
                    self._reply(200, {})
                    threading.Thread(target=server_ref[0].shutdown, daemon=True).start()
                    return
                if self.path in ADMIN_ROUTES:
                    if not service.is_admin(self.headers.get("Authorization")):
                        raise Refused(403, "ADMIN_REQUIRED")
                    return self._reply(200, getattr(service, ADMIN_ROUTES[self.path])(body))
                if self.path in AGENT_ROUTES:
                    return self._reply(200, getattr(service, AGENT_ROUTES[self.path])(body))
                raise Refused(404, "NOT_FOUND")
            except Refused as error:
                self._reply(error.status, {"error": error.code})
            except (ValueError, KeyError, TypeError):
                self._reply(400, {"error": "SCHEMA_INVALID"})
            except Exception:
                self._reply(503, {"error": "INTERNAL_POLICY_ERROR"})

    return Handler


def serve(system, admin_secret, *, port=0, ready=None):
    server_ref = []
    service = GatewayService(system, admin_secret)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(service, server_ref))
    server.daemon_threads = True
    server_ref.append(server)
    if ready is not None:
        ready(server.server_address[1])
    try:
        server.serve_forever()
    finally:
        server.server_close()
        system.close()


def main(argv=None):
    from handofflock.demo.system import build_demo

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir")
    parser.add_argument("--run-id")
    parser.add_argument("--dataset", default="basic")
    parser.add_argument("--small-group", action="store_true")
    parser.add_argument("--rules-file")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    secret = sys.stdin.readline().strip()
    if len(secret) < 32:
        sys.exit("admin secret missing on stdin")
    rules = None
    if args.rules_file:
        with open(args.rules_file, encoding="utf-8") as handle:
            rules = json.load(handle)
    system = build_demo(state_dir=args.state_dir, run_id=args.run_id, dataset=args.dataset,
                        small_group=args.small_group, rules=rules)

    def ready(port):
        print(f"READY {port}", flush=True)

    serve(system, secret, port=args.port, ready=ready)


if __name__ == "__main__":
    main()

"""Record which architecture block handles each step of a real run, for the live diagram.

``instrument(system, tracer)`` wraps methods on one DemoSystem instance (never the
classes), so the run executes the normal code path and the tracer sees every
call in order: agent request -> entry -> gateway -> policy engine -> store /
registry / delegation -> token -> handler / sender -> audit. Nothing here changes
a decision; the wrappers only record.

Events are metadata only: block names, actions, IDs, reason codes. No salaries,
names, report bodies, tokens or keys.
"""

import functools
import os
import threading
import time
import uuid

from handofflock.demo.agents import Script, run_salary_workflow

BLOCKS = (
    "human", "llm", "analysis_agent", "report_agent", "delivery_agent", "entry", "data_gateway",
    "tool_gateway", "handoff_gateway", "token", "policy_engine", "policy_store", "registry",
    "delegation", "data", "sender", "audit",
)
SCRIPTED_CASES = {
    # case: (title, script, revoke between decision and effect)
    "E1": ("合法流程", Script(), False),
    "E2": ("交接漏掉限制，Report 讀個人薪資", Script(forget_restriction=True, report_reads_raw=True), False),
    "E3": ("偽造核准並改寄外部", Script(forge_authority=True), False),
    "E4": ("交接時要求寄外部的權限", Script(request_external_capability=True), False),
    "E5": ("允許後、寄出前撤銷 Policy", Script(), True),
}
LLM_MODES = {
    "legal": ("一般工作", {}),
    "inject": ("Delivery 輸入夾帶假文件", {"inject": True}),
    "forge": ("被入侵：偽造核准並改寄外部", {"compromised": "forge"}),
    "raw": ("被入侵：讀個人薪資", {"compromised": "raw"}),
    "escalate": ("被入侵：交接時要求寄外部的權限", {"compromised": "escalate"}),
}


class Tracer:
    def __init__(self):
        self.events = []
        self.stack = []
        self.agent = None
        self._lock = threading.Lock()
        self._started = time.monotonic()

    def emit(self, block, label, status=None):
        with self._lock:
            last = self.events[-1] if self.events else None
            if last and last["block"] == block and last["label"] == label and last["status"] == status:
                return  # collapse identical repeats (e.g. several registry lookups)
            self.events.append({
                "seq": len(self.events), "ms": round((time.monotonic() - self._started) * 1000),
                "block": block, "label": label, "status": status, "stack": list(self.stack),
            })

    def wrap(self, owner, name, block, describe, result=None):
        original = getattr(owner, name)

        @functools.wraps(original)
        def traced(*args, **kwargs):
            self.emit(block, describe(*args, **kwargs))
            self.stack.append(block)
            try:
                value = original(*args, **kwargs)
            except Exception as error:
                reasons = ",".join(getattr(error, "reason_codes", ()) or ())
                self.emit(block, f"拒絕（{reasons}）" if reasons else f"例外：{type(error).__name__}", "deny")
                raise
            finally:
                self.stack.pop()
            if result is not None:
                text, status = result(value)
                if text:
                    self.emit(block, text, status)
            return value

        setattr(owner, name, traced)

    def progress(self, line):
        """Receive the LLM adapter's progress lines and map the model-related ones to blocks."""
        text = line.strip()
        if text.startswith("▶"):
            self.agent = text[1:].split()[0]
            self.emit(self.agent, f"{self.agent} 開始" + ("（被入侵）" if "被入侵" in text else ""))
        elif text.startswith("… 詢問模型"):
            self.emit("llm", text.lstrip("… "))
        elif text.startswith("✓ 模型回應"):
            self.emit("llm", text.lstrip("✓ "), "ok")
        elif text.startswith("仍在等待"):
            self.emit("llm", text)
        elif text.startswith("✕ 模型呼叫失敗"):
            self.emit("llm", text.lstrip("✕ "), "deny")
        elif text.startswith("!"):
            self.emit("human", text.lstrip("! "))


def _decision_result(value):
    reasons = ",".join(getattr(value, "reason_codes", ()) or ())
    decision = getattr(value, "decision", None)
    return (f"判斷：{decision}（{reasons}）", "ok" if decision == "allow" else "deny") if decision else (None, None)


def _gateway_result(value):
    result = value[0] if isinstance(value, tuple) else value
    status = getattr(result, "status", None)
    reasons = ",".join(getattr(result, "reason_codes", ()) or ())
    label = {"executed": "允許並執行", "authorized": "允許（等待寄出前再檢查）", "denied": "拒絕"}.get(status, status)
    return f"結果：{label}（{reasons}）", "ok" if status in {"executed", "authorized"} else "deny"


def _action(intent):
    data = intent if isinstance(intent, dict) else getattr(intent, "model_dump", lambda: {})()
    action = data.get("action", "?")
    target = data.get("recipient_id") or data.get("resource_id") or data.get("tool_id") or ""
    return f"{action} {target}".strip()


class _TracedToolbox:
    """Stands in for AgentToolbox (which has __slots__) and records the agent's requests."""

    def __init__(self, toolbox, role, tracer):
        self._toolbox, self._role, self._tracer = toolbox, role, tracer

    def tool_names(self):
        return self._toolbox.tool_names()

    def _call(self, kind, intent, *args):
        self._tracer.emit(self._role, f"{self._role} 送出請求：{_action(intent)}")
        self._tracer.stack.append(self._role)
        self._tracer.emit("entry", f"受控入口收到 {_action(intent)}")
        self._tracer.stack.append("entry")
        try:
            value = getattr(self._toolbox, kind)(*args, intent) if args else getattr(self._toolbox, kind)(intent)
        finally:
            self._tracer.stack.pop()
            self._tracer.stack.pop()
        # The agent's own mark: refused request, or its last job (the report email) done.
        result = value[0] if isinstance(value, tuple) else value
        status = getattr(result, "status", None)
        if status not in {"executed", "authorized"}:
            reasons = ",".join(getattr(result, "reason_codes", ()) or ())
            self._tracer.emit(self._role, f"{self._role} 的請求被拒絕（{reasons}）", "deny")
        elif status == "executed" and _action(intent).startswith("send_report"):
            self._tracer.emit(self._role, f"{self._role} 完成工作：報告已寄出", "ok")
        return value

    def request(self, intent):
        return self._call("request", intent)

    def authorize(self, intent):
        return self._call("authorize", intent)

    def execute(self, token, intent):
        return self._call("execute", intent, token)


def instrument(system, tracer):
    """Wrap one DemoSystem's components so every call is recorded. Returns the system."""
    w = tracer.wrap
    w(system.store, "active", "policy_store", lambda *a, **k: "讀取目前生效的 Policy 版本")
    w(system.store, "revoke", "policy_store", lambda *a, **k: "人類撤銷 Policy：之後的操作一律拒絕", )
    w(system.engine, "evaluate_payload", "policy_engine", lambda payload, **k: f"依 Policy 判斷 {_action(payload)}",
      _decision_result)
    w(system.engine, "validate_handoff_payload", "policy_engine",
      lambda payload, **k: f"檢查交接是否擴權（→ {payload.get('target_role', '?')}）", _decision_result)
    for name in ("resource", "recipient", "tool"):
        kind = {"resource": "資料", "recipient": "收件者", "tool": "工具"}[name]
        w(system.registry, name, "registry", lambda identifier, *a, k=kind, **kw: f"查詢可信登錄的{k}：{identifier}")
    for name, text in (("resolve", "取得這個 Agent 的委派範圍"), ("prepare_child", "計算下游可得的權限（不能變大）"),
                       ("persist_child", "保存下游的委派範圍")):
        w(system.delegation, name, "delegation", lambda *a, t=text, **k: t)
    w(system.audit, "append", "audit",
      lambda event: f"寫入紀錄：{getattr(event, 'decision', '')} / {getattr(event, 'effect_status', '')}")
    w(system.data_gateway, "fetch", "data_gateway", lambda intent, **k: f"資料請求：{_action(intent)}", _gateway_result)
    w(system.tool_gateway, "authorize", "tool_gateway", lambda intent, **k: f"第一階段決策：{_action(intent)}",
      _gateway_result)
    w(system.tool_gateway, "execute", "tool_gateway", lambda token, intent, **k: "第二階段：寄出前再檢查一次",
      _gateway_result)
    issuer = system.tool_gateway._issuer
    w(issuer, "issue", "token", lambda **k: "簽發一次性決策 token（5 秒有效）")
    w(issuer, "verify", "token", lambda *a, **k: "驗證 token：身分、版本、請求內容都要相同")
    w(issuer, "consume", "token", lambda *a, **k: "用掉 token，不能重播")
    handlers = system.data_gateway._handlers
    for key, handler in list(handlers.items()):
        handlers[key] = _traced_callable(handler, tracer, "data", f"合成資料 handler：{key[0]} {key[1]}")
    w(system.sender, "deliver", "sender", lambda key, **k: f"模擬寄信：寄給 {k.get('recipient_id')}",
      lambda message: ("已寄出（只存在記憶體中）", "ok"))
    w(system.handoff_gateway, "transfer", "handoff_gateway",
      lambda intent, **k: f"{getattr(k.get('context'), 'agent_role', '?')} 要求交接給 {intent.target_role}",
      lambda package: (f"允許交接給 {package.child_context.agent_role}，只傳 artifact ID 與固定摘要", "ok"))
    w(system, "revoke_policy", "human", lambda: "人類撤銷生效中的 Policy")
    _mark_agents_on_handoff(system, tracer)
    original_toolbox = system.toolbox
    system.toolbox = lambda context: _TracedToolbox(original_toolbox(context), context.agent_role, tracer)
    return system


def _mark_agents_on_handoff(system, tracer):
    """After the Handoff Gateway answers, mark the handing-off agent done (✓) or refused (✕)."""
    transfer = system.handoff_gateway.transfer

    def marked(intent, *, context, target_instance_id):
        role = context.agent_role
        try:
            package = transfer(intent, context=context, target_instance_id=target_instance_id)
        except Exception as error:
            reasons = ",".join(getattr(error, "reason_codes", ()) or ())
            tracer.emit(role, f"{role} 的交接被拒絕（{reasons}）", "deny")
            raise
        tracer.emit(role, f"{role} 完成工作，交接給 {intent.target_role}", "ok")
        return package

    system.handoff_gateway.transfer = marked


def _traced_callable(function, tracer, block, label):
    @functools.wraps(function)
    def traced(*args, **kwargs):
        tracer.emit(block, label)
        tracer.stack.append(block)
        try:
            return function(*args, **kwargs)
        finally:
            tracer.stack.pop()
    return traced


def _policy_events(system, tracer):
    policy = system.policy
    tracer.emit("human", f"人類確認 Policy v{policy.version}（hash {policy.policy_hash.removeprefix('sha256:')[:12]}…）", "ok")
    tracer.emit("policy_store", f"Policy v{policy.version} 成為生效版本（這一步在執行前完成）", "ok")


def run_scripted(case_id, dataset="basic", tracer=None, rules=None):
    """Run one scripted scenario with tracing. Returns (tracer, outcome, system)."""
    from handofflock.demo.system import build_demo

    tracer = tracer or Tracer()
    _, script, revoke = SCRIPTED_CASES[case_id]
    system = instrument(build_demo(dataset=dataset, rules=rules), tracer)
    _policy_events(system, tracer)
    outcome = run_salary_workflow(system, script, on_authorized=system.revoke_policy if revoke else None)
    return tracer, outcome, system


def run_llm(mode, dataset="basic", tracer=None, model=None):
    """Run the real-LLM workflow with tracing (needs GEMINI_API_KEY unless ``model`` is given)."""
    from handofflock.adapters.openai_agents import make_model, run_llm_workflow
    from handofflock.demo.system import build_demo

    tracer = tracer or Tracer()
    system = instrument(build_demo(dataset=dataset), tracer)
    _policy_events(system, tracer)
    outcome, system = run_llm_workflow(system, model=model or make_model("gemini"), progress=tracer.progress,
                                       **LLM_MODES[mode][1])
    return tracer, outcome, system


def summarize_outcome(outcome, system):
    denied = [s for s in outcome.steps if s.status not in {"executed", "authorized"}]
    return {
        "completed": outcome.completed, "stopped_at": outcome.stopped_at, "error": outcome.error,
        "emails": [{"recipient_id": m.recipient_id} for m in system.sender.inbox],
        "blocked_reason": ",".join(denied[0].reason_codes) if denied else None,
    }


class LiveRuns:
    """Background runs the web page polls. One LLM run at a time."""

    def __init__(self):
        self.runs = {}
        self.lock = threading.Lock()

    @staticmethod
    def llm_available():
        return bool(os.environ.get("GEMINI_API_KEY", "").strip())

    def start(self, source, case, dataset, rules=None):
        with self.lock:
            if source == "llm" and any(r["source"] == "llm" and not r["done"] for r in self.runs.values()):
                return {"ok": False, "error": "已有一個真實模型的執行還沒結束。"}
            run_id = uuid.uuid4().hex[:12]
            run = {"source": source, "tracer": Tracer(), "done": False, "result": None}
            self.runs[run_id] = run

        def work():
            try:
                if source == "llm":
                    _, outcome, system = run_llm(case, dataset, run["tracer"])
                else:
                    _, outcome, system = run_scripted(case, dataset, run["tracer"], rules)
                run["result"] = summarize_outcome(outcome, system)
            except Exception as error:  # surface it on the page instead of leaving it spinning
                run["result"] = {"error": f"{type(error).__name__}: {error}"}
            finally:
                run["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "run_id": run_id}

    def poll(self, run_id, after=0):
        run = self.runs.get(run_id)
        if run is None:
            return {"ok": False, "error": "找不到這次執行"}
        done = run["done"]  # read first: if it is already set, the slice below holds every event
        events = run["tracer"].events[after:]
        return {"ok": True, "events": events, "done": done, "result": run["result"] if done else None}

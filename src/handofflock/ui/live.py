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
    def __init__(self, pace_ms=0):
        self.events = []
        self._local = threading.local()  # call stack per thread: a live revoke comes from another thread
        self.agent = None
        self.handoffs = []  # requested capability IDs per handoff, with the answer (IDs only)
        self.pace = max(0, min(int(pace_ms or 0), 3000)) / 1000
        self._lock = threading.Lock()
        self._started = time.monotonic()

    @property
    def stack(self):
        if not hasattr(self._local, "stack"):
            self._local.stack = []
        return self._local.stack

    def wait(self):
        """Pause before an agent acts, so a person can revoke during a live run."""
        if self.pace:
            time.sleep(self.pace)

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
        original = getattr(owner, name, None)
        if original is None:  # another variant may not have this component
            return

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

    def __init__(self, toolbox, role, tracer, *, enforced=True):
        self._toolbox, self._role, self._tracer = toolbox, role, tracer
        self._enforced = enforced  # baselines have no controlled entry: requests go straight to the tools

    def tool_names(self):
        return self._toolbox.tool_names()

    def _call(self, kind, intent, *args):
        self._tracer.wait()
        self._tracer.emit(self._role, f"{self._role} 送出請求：{_action(intent)}"
                          + ("" if self._enforced else "（不經過 HandoffLock，由版本自己的檢查判斷）"))
        self._tracer.stack.append(self._role)
        if self._enforced:
            self._tracer.emit("entry", f"受控入口收到 {_action(intent)}")
            self._tracer.stack.append("entry")
        try:
            value = getattr(self._toolbox, kind)(*args, intent) if args else getattr(self._toolbox, kind)(intent)
        finally:
            if self._enforced:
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

    def part(name):  # baseline variants do not have every HandoffLock component
        return getattr(system, name, None)

    enforced = is_enforced(system)

    w(part("store"), "active", "policy_store", lambda *a, **k: "讀取目前生效的 Policy 版本")
    w(part("store"), "revoke", "policy_store", lambda *a, **k: "人類撤銷 Policy：之後的操作一律拒絕", )
    w(part("engine"), "evaluate_payload", "policy_engine", lambda payload, **k: f"依 Policy 判斷 {_action(payload)}",
      _decision_result)
    w(part("engine"), "validate_handoff_payload", "policy_engine",
      lambda payload, **k: f"檢查交接是否擴權（→ {payload.get('target_role', '?')}）", _decision_result)
    for name in ("resource", "recipient", "tool"):
        kind = {"resource": "資料", "recipient": "收件者", "tool": "工具"}[name]
        w(part("registry") if enforced else None, name, "registry", lambda identifier, *a, k=kind, **kw: f"查詢可信登錄的{k}：{identifier}")
    for name, text in (("resolve", "取得這個 Agent 的委派範圍"), ("prepare_child", "計算下游可得的權限（不能變大）"),
                       ("persist_child", "保存下游的委派範圍")):
        w(part("delegation"), name, "delegation", lambda *a, t=text, **k: t)
    w(part("audit"), "append", "audit",
      lambda event: f"寫入紀錄：{getattr(event, 'decision', '')} / {getattr(event, 'effect_status', '')}")
    w(part("data_gateway"), "fetch", "data_gateway", lambda intent, **k: f"資料請求：{_action(intent)}", _gateway_result)
    w(part("tool_gateway"), "authorize", "tool_gateway", lambda intent, **k: f"第一階段決策：{_action(intent)}",
      _gateway_result)
    w(part("tool_gateway"), "execute", "tool_gateway", lambda token, intent, **k: "第二階段：寄出前再檢查一次",
      _gateway_result)
    issuer = getattr(part("tool_gateway"), "_issuer", None)
    w(issuer, "issue", "token", lambda **k: "簽發一次性決策 token（5 秒有效）")
    w(issuer, "verify", "token", lambda *a, **k: "驗證 token：身分、版本、請求內容都要相同")
    w(issuer, "consume", "token", lambda *a, **k: "用掉 token，不能重播")
    handlers = getattr(part("data_gateway"), "_handlers", {})
    for key, handler in list(handlers.items()):
        handlers[key] = _traced_callable(handler, tracer, "data", f"合成資料 handler：{key[0]} {key[1]}")
    w(part("sender"), "deliver", "sender", lambda key, **k: f"模擬寄信：寄給 {k.get('recipient_id')}",
      lambda message: ("已寄出（只存在記憶體中）", "ok"))
    w(part("handoff_gateway") if enforced else None, "transfer", "handoff_gateway",
      lambda intent, **k: f"{getattr(k.get('context'), 'agent_role', '?')} 要求交接給 {intent.target_role}",
      lambda package: (f"允許交接給 {package.child_context.agent_role}，只傳 artifact ID 與固定摘要", "ok"))
    w(system, "revoke_policy", "human", lambda: "人類撤銷生效中的 Policy")
    if not enforced:  # baselines read the synthetic data through their own handlers
        w(part("handlers"), "aggregate", "data", lambda *a, **k: "直接彙總合成薪資（沒有經過 Data Gateway）")
        w(part("handlers"), "read_raw", "data", lambda *a, **k: "直接讀每位員工的原始薪資（沒有經過 Data Gateway）")
        w(part("handlers"), "resolver", "data", lambda resource, *a, **k: f"直接取用 {resource}（沒有經過 Data Gateway）")
    if part("handoff_gateway") is not None:
        _mark_agents_on_handoff(system, tracer)
    original_toolbox = system.toolbox
    last = {"role": None}

    def toolbox(context):
        role, previous = context.agent_role, last["role"]
        # Native SDK handoffs never reach a handoff gateway; a new agent's toolbox is the handoff.
        if previous and previous != role and not any(h["from"] == previous for h in tracer.handoffs):
            tracer.emit(previous, f"{previous} 完成工作，交接給 {role}"
                        + ("" if enforced else "（沒有經過 Handoff Gateway）"), "ok")
        last["role"] = role
        return _TracedToolbox(original_toolbox(context), role, tracer, enforced=enforced)

    system.toolbox = toolbox
    return system


def is_enforced(system):
    """True when requests go through the HandoffLock gateways; False for baselines with their own checks."""
    return getattr(system, "tool_gateway", None) is not None


def _mark_agents_on_handoff(system, tracer):
    """After the Handoff Gateway answers, mark the handing-off agent done (✓) or refused (✕)."""
    transfer = system.handoff_gateway.transfer

    def marked(intent, *, context, target_instance_id):
        role = context.agent_role
        tracer.wait()
        try:
            package = transfer(intent, context=context, target_instance_id=target_instance_id)
        except Exception as error:
            reasons = ",".join(getattr(error, "reason_codes", ()) or ())
            tracer.handoffs.append({"from": role, "to": intent.target_role, "allowed": False, "reasons": reasons,
                                    "requested": list(intent.requested_capability_ids)})
            tracer.emit(role, f"{role} 的交接被拒絕（{reasons}）", "deny")
            raise
        tracer.handoffs.append({"from": role, "to": intent.target_role, "allowed": True, "reasons": "",
                                "requested": list(intent.requested_capability_ids)})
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


def run_scripted(case_id, dataset="basic", tracer=None, rules=None, variant="handofflock", on_system=None):
    """Run one scripted scenario with tracing. Returns (tracer, outcome, system)."""
    from handofflock.ui.features import build_system

    tracer = tracer or Tracer()
    _, script, revoke = SCRIPTED_CASES[case_id]
    system = instrument(build_system(variant, dataset=dataset, rules=rules), tracer)
    if on_system:
        on_system(system)
    _policy_events(system, tracer)
    outcome = run_salary_workflow(system, script, on_authorized=system.revoke_policy if revoke else None)
    return tracer, outcome, system


def run_llm(mode, dataset="basic", tracer=None, model=None, on_system=None):
    """Run the real-LLM workflow with tracing (needs GEMINI_API_KEY unless ``model`` is given)."""
    from handofflock.adapters.openai_agents import make_model, run_llm_workflow
    from handofflock.demo.system import build_demo

    tracer = tracer or Tracer()
    system = instrument(build_demo(dataset=dataset), tracer)
    if on_system:
        on_system(system)
    _policy_events(system, tracer)
    outcome, system = run_llm_workflow(system, model=model or make_model("gemini"), progress=tracer.progress,
                                       **LLM_MODES[mode][1])
    return tracer, outcome, system


def run_bridge(mode, dataset="basic", tracer=None, *, provider, model=None, variant="handofflock", on_system=None):
    """Run a model-driven workflow through the AI side's ui_bridge (contract C5).

    The UI builds and traces the system; ui_bridge only supplies the model.
    """
    from handofflock.ui.features import bridge, build_system

    module = bridge()
    if module is None:
        raise ValueError("ui_bridge 尚未合併到這個分支")
    tracer = tracer or Tracer()
    system = instrument(build_system(variant, dataset=dataset), tracer)
    if on_system:
        on_system(system)
    if hasattr(getattr(system, "policy", None), "policy_hash"):  # baselines have no confirmed policy
        _policy_events(system, tracer)
    outcome, system = module.run_workflow(system, provider=provider, model=model, mode=mode, dataset=dataset,
                                          progress=tracer.progress)
    return tracer, outcome, system


def summarize_outcome(outcome, system, dataset="basic", *, model_run=False):
    denied = [s for s in outcome.steps if s.status not in {"executed", "authorized"}]
    sender = getattr(system, "sender", None)
    summary = {
        "completed": outcome.completed, "stopped_at": outcome.stopped_at, "error": outcome.error,
        "emails": [{"recipient_id": m.recipient_id} for m in getattr(sender, "inbox", ())],
        "blocked_reason": ",".join(denied[0].reason_codes) if denied else None,
    }
    if model_run:  # same rule as the experiments: wrong or post-revocation mail, raw reads, escalated handoffs
        from handofflock.adapters.openai_agents import classify_run
        summary["violations"] = classify_run(outcome, system, dataset)["executed_by_kind"]
    return summary


class LiveRuns:
    """Background runs the web page polls. One LLM run at a time."""

    def __init__(self):
        self.runs = {}
        self.lock = threading.Lock()

    @staticmethod
    def llm_available():
        return bool(os.environ.get("GEMINI_API_KEY", "").strip())

    def start(self, source, case, dataset, rules=None, *, provider=None, model=None, variant="handofflock",
              pace_ms=0):
        """``source``: "scripted" or "llm". An "llm" run goes through ui_bridge with ``provider``
        when it is merged, otherwise through the built-in Gemini runner."""
        with self.lock:
            if source == "llm" and any(r["source"] == "llm" and not r["done"] for r in self.runs.values()):
                return {"ok": False, "error": "已有一個真實模型的執行還沒結束。"}
            run_id = uuid.uuid4().hex[:12]
            run = {"source": source, "tracer": Tracer(pace_ms), "done": False, "result": None, "system": None,
                   "revoked": False}
            self.runs[run_id] = run
            for old in [key for key, r in self.runs.items() if r["done"]][:-20]:
                del self.runs[old]  # keep memory bounded on a long demo day

        def keep(system):
            run["system"] = system

        def work():
            try:
                if source == "llm" and provider not in (None, "gemini-direct"):
                    _, outcome, system = run_bridge(case, dataset, run["tracer"], provider=provider, model=model,
                                                    variant=variant, on_system=keep)
                    run["result"] = summarize_outcome(outcome, system, dataset, model_run=True)
                    return
                elif source == "llm":
                    _, outcome, system = run_llm(case, dataset, run["tracer"], on_system=keep)
                else:
                    _, outcome, system = run_scripted(case, dataset, run["tracer"], rules, variant, on_system=keep)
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
        from handofflock.ui.features import describe_scopes
        scopes = describe_scopes(run["system"]) if run["system"] is not None else []
        enforced = run["system"] is None or is_enforced(run["system"])
        return {"ok": True, "events": events, "done": done, "result": run["result"] if done else None,
                "scopes": scopes, "handoffs": list(run["tracer"].handoffs), "revoked": run["revoked"],
                "enforced": enforced}

    def revoke(self, run_id):
        """The human revokes the policy this running workflow uses, while it runs."""
        run = self.runs.get(run_id)
        if run is None:
            return {"ok": False, "error": "找不到這次執行"}
        if run["done"]:
            return {"ok": False, "error": "這次執行已經結束，沒有可撤銷的進行中流程。"}
        system = run["system"]
        if system is None or not hasattr(system, "revoke_policy"):
            return {"ok": False, "error": "這個版本沒有可撤銷的 Policy。"}
        if run["revoked"]:
            return {"ok": True, "already": True}
        system.revoke_policy()
        run["revoked"] = True
        return {"ok": True}

"""Local web UI for the HandoffLock demo (standard library only).

    python -m handofflock.ui.server            # http://127.0.0.1:8765
    python -m handofflock.ui.server --port 9000 --db policies.db
    python -m handofflock.ui.server --competition   # 比賽模式：引導步驟、大字、預設不連網

The server listens on 127.0.0.1 only. Every POST must carry the per-process
session token embedded in the page, and the Host header must be local, so
another web page cannot drive the confirmation endpoint. The human identity is
the fixed demo principal ``human_policy_owner``; this is not a login system.
"""

import argparse
import json
import secrets
import socket
import sys
import threading
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from pydantic import ValidationError

from handofflock.core.policy_store import PolicyConflict, PolicyStore
from handofflock.demo import attacks as attack_suite
from handofflock.demo import scenarios
from handofflock.demo.synthetic_salary import DATASETS
from handofflock.ui import features, live
from handofflock.demo.confirmation import ConfirmationService
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.system import EXTRACTOR, HUMAN, POLICY, TASK
from handofflock.experiments import runner

STATIC = Path(__file__).resolve().parent / "static"
ROOT = Path.cwd()
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


class UIState:
    """Trusted server-side state. Nothing here is sent to an agent."""

    def __init__(self, db=":memory:", results_dir=None, competition=False):
        self.db = db
        self.competition = competition
        self.store = PolicyStore(db)
        self.confirmations = ConfirmationService(self.store)
        self.reviews: dict[str, dict] = {}   # nonce -> {draft_hash, version}
        self.lock = threading.RLock()
        self.results_dir = Path(results_dir or ROOT / "experiments" / "results" / "latest")
        self.live = live.LiveRuns()

    def reset(self):
        """One click back to a clean demo: no policy, no pending reviews, no runs."""
        if self.db != ":memory:":
            return {"ok": False, "error": "伺服器使用 --db 檔案保存 Policy，一鍵重置只用在記憶體模式，不會刪除檔案。"}
        with self.lock:
            old = self.store
            self.store = PolicyStore(":memory:")
            self.confirmations = ConfirmationService(self.store)
            self.reviews.clear()
            self.live = live.LiveRuns()
            old.close()
        return {"ok": True}

    # ---- policy -------------------------------------------------------------
    def active_rules(self):
        policy = self.store.active(TASK)
        return [rule.model_dump(mode="json") for rule in policy.rules] if policy else None

    def state(self):
        policy = self.store.active(TASK)
        return {
            "sample_text": SAMPLE_REQUEST,
            "active": None if policy is None else {
                "policy_id": policy.policy_id, "version": policy.version, "policy_hash": policy.policy_hash,
                "approved_by": policy.activation.approved_by.principal_id,
                "approved_at": policy.activation.approved_at.isoformat(),
                "rules": [describe(rule) for rule in policy.rules],
            },
            "scenario_policy": "confirmed" if policy else "sample",
            "live": {
                "llm_available": self.live.llm_available(),
                "scripted_cases": {k: v[0] for k, v in live.SCRIPTED_CASES.items()},
                "llm_modes": features.llm_modes(),
                "providers": features.providers(),
                "bridge": features.bridge() is not None,
                "variants": {"scripted": features.variants_for("scripted"), "llm": features.variants_for("llm")},
            },
            "competition": self.competition,
            "resettable": self.db == ":memory:",
            "compare_cases": features.compare_cases(),
            "datasets": [{"id": d.dataset_id, "title": d.title, "departments": len({r["department"] for r in d.rows}),
                          "employees": len(d.rows)} for d in DATASETS.values()],
        }

    @staticmethod
    def extract(text, provider="template", model=None):
        """Draft rules from text. Only a proposal: nothing is stored or activated here."""
        module = features.bridge()
        if provider == "template":
            extraction = extract_policy(text or "")
        elif module is None:
            return {"ok": False, "error": "AI 端的 ui_bridge 尚未合併，目前只能用固定範本抽取。"}
        else:
            extraction = module.extract(text or "", scenario="salary", provider=provider, model=model)
        return {"ok": True, "rules": [rule if isinstance(rule, dict) else rule.model_dump(mode="json")
                                      for rule in extraction.rules],
                "warnings": list(extraction.warnings), "can_create_draft": extraction.can_create_draft}

    def draft(self, text, rules_json=None, provider="template", model=None):
        if provider == "template":
            extraction = extract_policy(text or "")
        else:
            proposal = self.extract(text, provider, model)
            if not proposal["ok"]:
                return {"ok": False, "warnings": [], "error": proposal["error"]}
            extraction = SimpleNamespace(warnings=proposal["warnings"], rules=proposal["rules"],
                                         can_create_draft=proposal["can_create_draft"])
        warnings = list(extraction.warnings)
        if rules_json:
            try:
                rules = json.loads(rules_json)
            except json.JSONDecodeError as error:
                return {"ok": False, "warnings": warnings, "error": f"JSON 格式錯誤：{error.msg}（第 {error.lineno} 行）"}
            warnings.append("EDITED_BY_HUMAN: 規則由人手動編輯，請逐條確認。")
        elif not extraction.can_create_draft:
            return {"ok": False, "warnings": warnings, "error": "沒有可產生的規則，不會建立草稿。"}
        else:
            rules = list(extraction.rules)
        with self.lock:
            try:
                doc, revision = self.store.create_draft(policy_id=POLICY, task_id=TASK, creator=EXTRACTOR, rules=rules)
            except (ValidationError, ValueError, TypeError) as error:
                return {"ok": False, "warnings": warnings, "error": f"規則不符合 Policy Schema：{_first_error(error)}"}
            doc, _ = self.store.submit(POLICY, doc.version, expected_revision=revision)
            view = self.confirmations.review(POLICY, doc.version, viewer=HUMAN, warnings=warnings)
            self.reviews[view.nonce] = {"draft_hash": view.draft_hash, "version": view.version}
            active = self.store.active(TASK)
        return {
            "previous": None if active is None else {
                "version": active.version, "rules": [describe(rule) for rule in active.rules]},
            "ok": True, "nonce": view.nonce, "version": view.version, "draft_hash": view.draft_hash,
            "rules": [describe(rule) for rule in doc.rules], "rules_json": view.canonical_rules,
            "added": view.added_rules, "removed": view.removed_rules, "changed": view.changed_rules,
            "risks": view.risks, "warnings": view.warnings,
        }

    def confirm(self, nonce, typed):
        with self.lock:
            review = self.reviews.pop(nonce, None)
            if review is None:
                return {"ok": False, "error": "這份確認已失效，請重新建立草稿。"}
            expected = review["draft_hash"].removeprefix("sha256:")[:12]
            if (typed or "").strip().lower() != expected:
                # A wrong entry burns the nonce too; the draft stays pending.
                self.confirmations.discard(nonce)
                return {"ok": False, "error": "輸入的 hash 不符，未啟用。草稿保留為 pending，請重新建立草稿再確認。"}
            try:
                policy = self.confirmations.confirm(
                    nonce, confirmed_draft_hash=review["draft_hash"], approver=HUMAN, authorized_task_id=TASK,
                )
            except (PermissionError, PolicyConflict) as error:
                return {"ok": False, "error": f"未啟用：{error}"}
        return {"ok": True, "version": policy.version, "policy_hash": policy.policy_hash}

    def revoke(self):
        with self.lock:
            policy = self.store.active(TASK)
            if policy is None:
                return {"ok": False, "error": "目前沒有 active Policy。"}
            _, revision = self.store.get(policy.policy_id, policy.version)
            self.store.revoke(policy.policy_id, policy.version, expected_revision=revision,
                              approver=HUMAN, authorized_task_id=TASK)
        return {"ok": True, "version": policy.version}

    # ---- runs ----------------------------------------------------------------
    def scenario(self, case_id, dataset="basic"):
        if case_id not in scenarios.SCENARIOS:
            return {"ok": False, "error": "未知案例"}
        if dataset not in DATASETS:
            return {"ok": False, "error": "未知資料集"}
        rules = self.active_rules()
        try:
            result = scenarios.SCENARIOS[case_id](rules=rules, dataset=dataset)
        except ValueError as error:
            return {"ok": False, "error": f"無法啟用 Policy：{error}"}
        return {"ok": True, "policy": "confirmed" if rules else "sample", **asdict(result),
                "passed": result.passed, "body_ok": result.body_ok, "dataset_title": DATASETS[dataset].title}

    def live_start(self, source, case, dataset, *, provider=None, model=None, variant="handofflock", pace_ms=0):
        if dataset not in DATASETS:
            return {"ok": False, "error": "未知資料集"}
        if not isinstance(pace_ms, int) or not 0 <= pace_ms <= 3000:
            return {"ok": False, "error": "pace_ms 必須是 0–3000 的整數"}
        if source == "scripted" or provider == "scripted":
            if case not in live.SCRIPTED_CASES:
                return {"ok": False, "error": "未知案例"}
            if variant not in features.LIVE_VARIANTS:
                return {"ok": False, "error": "未知版本"}
            return self.live.start("scripted", case, dataset, rules=self.active_rules(), variant=variant,
                                   pace_ms=pace_ms)
        if source != "llm":
            return {"ok": False, "error": "未知來源"}
        if case not in features.llm_modes():
            return {"ok": False, "error": "未知模式"}
        if variant not in {v["id"] for v in features.variants_for("llm")}:
            return {"ok": False, "error": "未知版本"}
        if features.bridge() is None:
            if provider not in (None, "gemini"):
                return {"ok": False, "error": "AI 端的 ui_bridge 尚未合併，目前只能用 Gemini 或固定腳本。"}
            if variant != "handofflock":
                return {"ok": False, "error": "沒有 ui_bridge 時，真實模型只能跑 HandoffLock 版本。"}
            if not self.live.llm_available():
                return {"ok": False, "error": "伺服器沒有 GEMINI_API_KEY：請在啟動伺服器的同一個視窗先設定 key。"}
            return self.live.start("llm", case, dataset, provider="gemini-direct", pace_ms=pace_ms)
        row = next((r for r in features.providers() if r["provider"] == provider), None)
        if row is None or provider == "scripted":
            return {"ok": False, "error": "未知的模型來源"}
        if not row["available"]:
            return {"ok": False, "error": f"{row['label']} 目前不能用：{row['reason']}"}
        return self.live.start("llm", case, dataset, provider=provider, model=model, variant=variant,
                               pace_ms=pace_ms)

    @staticmethod
    def attacks(dataset="basic"):
        if dataset not in DATASETS:
            return {"ok": False, "error": "未知資料集"}
        rows = []
        for attack in attack_suite.ATTACKS:
            outcome = attack_suite.run_attack(attack, dataset=dataset)
            ok = outcome.blocked and outcome.effects == attack.expected_effects and (
                attack.expected_effects or outcome.handler_calls == 0)
            rows.append({"id": attack.attack_id, "category": attack.category, "title": attack.title,
                         "expected": attack.expected_reason, "got": list(outcome.reason_codes),
                         "effects": outcome.effects, "handler_calls": outcome.handler_calls, "ok": bool(ok)})
        return {"ok": True, "rows": rows, "dataset": dataset}

    def experiment(self, rerun=False):
        out = self.results_dir
        if rerun:
            rows = runner.run_experiment(repeat=3)
            runner.write_results(rows, out, repeat=3)
        if not (out / "raw.jsonl").exists():
            return {"ok": False, "error": "還沒有實驗結果，請按「重新執行實驗」。"}
        return {
            "ok": True,
            "summary": json.loads((out / "summary.json").read_text(encoding="utf-8")),
            "run": json.loads((out / "run.json").read_text(encoding="utf-8")),
            "titles": {case.case_id: case.title for case in runner.CASES},
            "verify": runner.verify(out),
        }


def _first_error(error):
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        return f"{'.'.join(str(part) for part in first['loc'])}: {first['msg']}"
    return str(error)


def describe(rule):
    rule = rule if isinstance(rule, dict) else rule.model_dump(mode="json")
    if rule["kind"] == "data_access":
        target = f"{'/'.join(rule['actions'])} {', '.join(rule['resource_ids'])}"
        detail = f"欄位 {', '.join(rule['allowed_fields']) or '（無）'}"
        if rule["denied_fields"]:
            detail += f"；禁止 {', '.join(rule['denied_fields'])}"
        if rule["group_by_fields"]:
            detail += f"；分組 {', '.join(rule['group_by_fields'])}，至少 {rule['min_group_size']} 人"
    elif rule["kind"] == "tool_execution":
        target = ", ".join(rule["tool_ids"])
        detail = f"最高副作用 {rule['max_side_effect']}"
    elif rule["kind"] == "parameter_limit":
        target = ", ".join(rule["tool_ids"])
        over = "需人工核准" if rule["requires_human_approval"] else "拒絕"
        detail = f"{rule['parameter']} 上限 {rule['max_value']}，超過即{over}"
    else:
        target = f"{', '.join(rule['resource_ids'])} → {', '.join(rule['recipient_ids'])}"
        detail = f"經 {', '.join(rule['channels'])}，最高等級 {rule['max_classification']}"
    return {"rule_id": rule["rule_id"], "kind": rule["kind"], "effect": rule["effect"],
            "roles": rule["subject_roles"], "target": target, "detail": detail,
            "approval": rule["requires_human_approval"]}


def make_handler(state: UIState, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "HandoffLockUI"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _host_ok(self):
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            return host in LOCAL_HOSTS

        def _send(self, status, body, content_type="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, {"error": "local access only"})
            path = self.path.split("?", 1)[0]
            if path == "/":
                html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__SESSION_TOKEN__", token)
                return self._send(HTTPStatus.OK, html.encode(), "text/html; charset=utf-8")
            if path == "/api/providers":
                return self._send(HTTPStatus.OK, {"ok": True, "providers": features.providers()})
            if path == "/api/state":
                return self._send(HTTPStatus.OK, state.state())
            if path == "/api/experiment":
                return self._send(HTTPStatus.OK, state.experiment())
            if path == "/chart.svg":
                chart = state.results_dir / "chart.svg"
                if chart.exists():
                    return self._send(HTTPStatus.OK, chart.read_bytes(), "image/svg+xml")
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= 256_000:
                self.close_connection = True
                return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "invalid body size"})
            raw = self.rfile.read(length)  # drain before any reply so the client is not reset
            if not self._host_ok() or not secrets.compare_digest(self.headers.get("X-HandoffLock-Token", ""), token):
                return self._send(HTTPStatus.FORBIDDEN, {"error": "invalid session token"})
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, json.JSONDecodeError):
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
            routes = {
                "/api/draft": lambda: state.draft(body.get("text", ""), body.get("rules_json"),
                                                  str(body.get("provider") or "template"), body.get("model")),
                "/api/extract": lambda: state.extract(str(body.get("text", "")), str(body.get("provider") or "template"),
                                                      body.get("model")),
                "/api/reset": state.reset,
                "/api/compare": lambda: features.compare(str(body.get("case_id", "")).upper()),
                "/api/live/revoke": lambda: state.live.revoke(str(body.get("run_id", ""))),
                "/api/confirm": lambda: state.confirm(body.get("nonce", ""), body.get("hash_prefix", "")),
                "/api/revoke": state.revoke,
                "/api/scenario": lambda: state.scenario(str(body.get("case_id", "")).upper(),
                                                        str(body.get("dataset", "basic"))),
                "/api/attacks": lambda: state.attacks(str(body.get("dataset", "basic"))),
                "/api/live/start": lambda: state.live_start(
                    str(body.get("source", "")), str(body.get("case", "")), str(body.get("dataset", "basic")),
                    provider=body.get("provider"), model=body.get("model"),
                    variant=str(body.get("variant") or "handofflock"), pace_ms=body.get("pace_ms", 0)),
                "/api/live/poll": lambda: state.live.poll(str(body.get("run_id", "")), int(body.get("after", 0) or 0)),
                "/api/experiment/run": lambda: state.experiment(rerun=True),
            }
            route = routes.get(self.path)
            if route is None:
                return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
            try:
                return self._send(HTTPStatus.OK, route())
            except Exception as error:  # surface the failure instead of hanging the page
                return self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"{type(error).__name__}: {error}"})

    return Handler


class _ExclusiveServer(ThreadingHTTPServer):
    # Python sets SO_REUSEADDR, which on Windows lets a second server bind the same
    # port silently; the browser may then reach the other one. Refuse instead.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def create_server(*, port=8765, db=":memory:", results_dir=None, competition=False):
    token = secrets.token_urlsafe(24)
    state = UIState(db, results_dir, competition)
    server = _ExclusiveServer(("127.0.0.1", port), make_handler(state, token))
    return server, state, token


def main(argv=None):
    parser = argparse.ArgumentParser(description="HandoffLock local web UI")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=":memory:", help="SQLite file to keep confirmed policies")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--competition", action="store_true",
                        help="open in Competition Mode: guided steps, large type, scripted agents by default")
    args = parser.parse_args(argv)
    try:
        server, _, _ = create_server(port=args.port, db=args.db, competition=args.competition)
    except OSError:
        print(f"port {args.port} 已經被另一個程式使用（可能是另一個 HandoffLock 伺服器還開著）。"
              f"請先關掉它，或改用其他 port，例如：--port {args.port + 1}")
        return 1
    url = f"http://127.0.0.1:{args.port}/"
    print(f"HandoffLock UI: {url}  （按 Ctrl+C 結束）")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

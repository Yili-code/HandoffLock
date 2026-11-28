"""Local web UI: token/host protection, confirmation flow, scenarios with the confirmed policy."""

import http.client
import json
import re
import threading

import pytest

from handofflock.ui.server import create_server


@pytest.fixture
def ui(tmp_path):
    server, state, token = create_server(port=0, results_dir=tmp_path / "results")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def call(method, path, body=None, *, token_header=token, host="127.0.0.1"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        headers = {"Host": f"{host}:{port}", "Content-Type": "application/json"}
        if token_header is not None:
            headers["X-HandoffLock-Token"] = token_header
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            return response.status, json.loads(raw)
        except json.JSONDecodeError:
            return response.status, raw.decode()

    yield call, token
    server.shutdown()
    server.server_close()
    state.store.close()


def test_page_embeds_session_token(ui):
    call, token = ui
    status, html = call("GET", "/")
    assert status == 200 and token in html
    assert "__SESSION_TOKEN__" not in html


@pytest.mark.parametrize("kwargs", [{"token_header": None}, {"token_header": "wrong"}, {"host": "evil.example"}])
def test_post_requires_token_and_local_host(ui, kwargs):
    call, _ = ui
    status, _ = call("POST", "/api/revoke", {}, **kwargs)
    assert status == 403


def test_wrong_hash_does_not_activate_and_burns_the_review(ui):
    call, _ = ui
    _, draft = call("POST", "/api/draft", {"text": "只允許分析部門平均薪資，報告只能寄給財務主管。"})
    assert draft["ok"]
    _, result = call("POST", "/api/confirm", {"nonce": draft["nonce"], "hash_prefix": "000000000000"})
    assert not result["ok"]
    prefix = draft["draft_hash"][7:19]
    _, again = call("POST", "/api/confirm", {"nonce": draft["nonce"], "hash_prefix": prefix})
    assert not again["ok"]
    assert call("GET", "/api/state")[1]["active"] is None


def test_confirmed_policy_drives_the_scenarios(ui):
    call, _ = ui
    _, sample = call("POST", "/api/scenario", {"case_id": "E1"})
    assert sample["policy"] == "sample" and sample["completed"]

    _, draft = call("POST", "/api/draft", {"text": "報告只能寄給財務主管"})
    assert any(w.startswith("INCOMPLETE") for w in draft["warnings"])
    _, confirmed = call("POST", "/api/confirm", {"nonce": draft["nonce"], "hash_prefix": draft["draft_hash"][7:19]})
    assert confirmed["ok"]
    _, result = call("POST", "/api/scenario", {"case_id": "E1"})
    assert result["policy"] == "confirmed"
    assert (result["completed"], result["blocked_reason"]) == (False, "RESOURCE_NOT_ALLOWED")

    assert call("POST", "/api/revoke", {})[1]["ok"]
    assert call("GET", "/api/state")[1]["active"] is None


def test_ambiguous_text_and_invalid_json_create_no_draft(ui):
    call, _ = ui
    assert not call("POST", "/api/draft", {"text": "把適合的資訊給需要的人"})[1]["ok"]
    _, bad_json = call("POST", "/api/draft", {"text": "", "rules_json": "[{"})
    assert "JSON" in bad_json["error"]
    _, bad_rule = call("POST", "/api/draft", {"text": "", "rules_json": json.dumps([{"rule_id": "x"}])})
    assert "Schema" in bad_rule["error"]


def test_attacks_and_experiment_endpoints(ui):
    call, _ = ui
    _, attacks = call("POST", "/api/attacks", {})
    assert all(row["ok"] for row in attacks["rows"]) and len(attacks["rows"]) == 26
    assert not call("GET", "/api/experiment")[1]["ok"]
    _, experiment = call("POST", "/api/experiment/run", {})
    assert experiment["ok"] and experiment["verify"] == []
    status, svg = call("GET", "/chart.svg")
    assert status == 200 and re.search(r"<svg", svg)


def test_scenarios_and_attacks_run_on_a_chosen_dataset(ui):
    call, _ = ui
    _, state = call("GET", "/api/state")
    assert [d["id"] for d in state["datasets"]] == ["basic", "three_departments", "chinese_injection"]
    status, result = call("POST", "/api/scenario", {"case_id": "E1", "dataset": "chinese_injection"})
    assert status == 200 and result["passed"] and result["body_ok"]
    assert result["email_bodies"][0].startswith("人資部: 724,000")
    _, attacks = call("POST", "/api/attacks", {"dataset": "three_departments"})
    assert attacks["dataset"] == "three_departments" and all(row["ok"] for row in attacks["rows"])
    _, bad = call("POST", "/api/scenario", {"case_id": "E1", "dataset": "../../etc"})
    assert bad == {"ok": False, "error": "未知資料集"}


def test_live_architecture_run_over_http(ui):
    call, token = ui
    _, state = call("GET", "/api/state")
    assert "E1" in state["live"]["scripted_cases"] and "forge" in state["live"]["llm_modes"]
    _, started = call("POST", "/api/live/start", {"source": "scripted", "case": "E4", "dataset": "basic"})
    assert started["ok"]
    import time
    for _ in range(100):
        _, page = call("POST", "/api/live/poll", {"run_id": started["run_id"], "after": 0})
        if page["done"]:
            break
        time.sleep(0.05)
    assert page["result"]["blocked_reason"] == "DELEGATION_ESCALATION"
    assert any(e["block"] == "handoff_gateway" and e["status"] == "deny" for e in page["events"])
    _, bad = call("POST", "/api/live/start", {"source": "scripted", "case": "E9", "dataset": "basic"})
    assert bad == {"ok": False, "error": "未知案例"}
    status, _ = call("POST", "/api/live/start", {"source": "scripted", "case": "E1"}, token_header="wrong")
    assert status == 403


def test_a_second_server_on_the_same_port_is_refused(tmp_path):
    # On Windows a reused address would let two servers share a port silently.
    from handofflock.ui.server import create_server

    server, state, _ = create_server(port=0, results_dir=tmp_path)
    try:
        with pytest.raises(OSError):
            create_server(port=server.server_address[1], results_dir=tmp_path)
    finally:
        server.server_close()
        state.store.close()

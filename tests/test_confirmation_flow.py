"""Issue 5: extraction yields drafts only; activation needs the reviewing human and exact hash."""

import json

import pytest

from conftest import sample_rules
from handofflock.core.models import PrincipalRef
from handofflock.core.policy_store import PolicyStore
from handofflock.demo.confirmation import ConfirmationService
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.system import EXTRACTOR, HUMAN, POLICY, TASK, activate_policy

OTHER_HUMAN = PrincipalRef(principal_type="human", principal_id="human_other")


def pending(store, text=SAMPLE_REQUEST):
    extraction = extract_policy(text)
    doc, rev = store.create_draft(policy_id=POLICY, task_id=TASK, creator=EXTRACTOR, rules=list(extraction.rules))
    doc, rev = store.submit(POLICY, doc.version, expected_revision=rev)
    return doc, extraction


@pytest.fixture
def store():
    store = PolicyStore()
    yield store
    store.close()


def test_extractor_reproduces_the_reviewed_example_rules():
    assert list(extract_policy(SAMPLE_REQUEST).rules) == sample_rules()


def test_extractor_never_returns_shared_templates():
    first = extract_policy(SAMPLE_REQUEST)
    first.rules[0]["subject_roles"].append("delivery_agent")
    assert extract_policy(SAMPLE_REQUEST).rules[0]["subject_roles"] == ["analysis_agent"]


def test_ambiguous_text_produces_warnings_and_no_rules():
    result = extract_policy("把適合的資訊給需要的人")
    assert not result.can_create_draft
    assert any(w.startswith("AMBIGUOUS_TERM") for w in result.warnings)


def test_partial_text_warns_that_the_draft_is_incomplete():
    result = extract_policy("報告只能寄給財務主管")
    assert result.can_create_draft
    assert any(w.startswith("INCOMPLETE") for w in result.warnings)


def test_draft_has_no_effect_until_the_human_confirms(store):
    doc, extraction = pending(store)
    service = ConfirmationService(store)
    view = service.review(POLICY, doc.version, viewer=HUMAN, warnings=extraction.warnings)
    assert store.active(TASK) is None
    assert view.draft_hash == doc.draft_hash
    assert json.loads(view.canonical_rules)
    assert "allow_internal_report_transfer" in " ".join(view.risks)
    assert set(view.added_rules) == {rule["rule_id"] for rule in sample_rules()}
    policy = service.confirm(view.nonce, confirmed_draft_hash=view.draft_hash, approver=HUMAN, authorized_task_id=TASK)
    assert policy.state == "active" and store.active(TASK).version == policy.version


@pytest.mark.parametrize("problem", ["wrong_hash", "other_human", "extractor_viewer", "nonce_reuse"])
def test_confirmation_rejects_anything_but_the_reviewed_hash_by_the_reviewer(store, problem):
    doc, _ = pending(store)
    service = ConfirmationService(store)
    if problem == "extractor_viewer":
        with pytest.raises(PermissionError):
            service.review(POLICY, doc.version, viewer=EXTRACTOR)
        return
    view = service.review(POLICY, doc.version, viewer=HUMAN)
    kwargs = {"confirmed_draft_hash": view.draft_hash, "approver": HUMAN, "authorized_task_id": TASK}
    if problem == "wrong_hash":
        kwargs["confirmed_draft_hash"] = "sha256:" + "0" * 64
    if problem == "other_human":
        kwargs["approver"] = OTHER_HUMAN
    if problem == "nonce_reuse":
        service.confirm(view.nonce, **kwargs)
    with pytest.raises(PermissionError):
        service.confirm(view.nonce, **kwargs)
    if problem != "nonce_reuse":
        assert store.active(TASK) is None


def test_new_version_shows_diff_against_active(store):
    activate_policy(store)
    rules = [rule for rule in sample_rules() if rule["rule_id"] != "allow_finance_manager_receive"]
    doc, rev = store.create_draft(policy_id=POLICY, task_id=TASK, creator=EXTRACTOR, rules=rules)
    store.submit(POLICY, doc.version, expected_revision=rev)
    view = ConfirmationService(store).review(POLICY, doc.version, viewer=HUMAN)
    assert view.removed_rules == ("allow_finance_manager_receive",)
    assert view.added_rules == ()


def test_confirm_ui_cli_activates_only_on_typed_hash(monkeypatch, capsys, tmp_path):
    from handofflock.demo import confirm_ui

    answers = iter(["wrong"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert confirm_ui.main(["--db", str(tmp_path / "p.db")]) == 1
    assert "未啟用" in capsys.readouterr().out

    store = PolicyStore(tmp_path / "p.db")
    pending_doc = store.get(POLICY, 1)[0]
    store.close()
    answers = iter([pending_doc.draft_hash.removeprefix("sha256:")[:12]])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert confirm_ui.main(["--db", str(tmp_path / "p.db"), "--resume", "1"]) == 0
    assert "已啟用" in capsys.readouterr().out

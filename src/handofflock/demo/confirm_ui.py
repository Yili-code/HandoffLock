"""Terminal confirmation UI for policy activation.

    python -m handofflock.demo.confirm_ui                       # sample sentence, in-memory
    python -m handofflock.demo.confirm_ui --text "..." --db policies.db
    python -m handofflock.demo.confirm_ui --db policies.db --resume 1

The page shows the canonical draft, its hash, diff, risks and extractor
warnings. Activation happens only after the person types the first 12 hex
characters of the displayed hash. The demo identity ``human_policy_owner``
stands in for an authenticated session; this is not a login system.
"""

import argparse
import sys

from handofflock.core.policy_store import PolicyStore
from handofflock.demo.confirmation import ConfirmationService
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.system import EXTRACTOR, HUMAN, POLICY, TASK


def _describe(rule):
    if rule.kind == "data_access":
        target = f"{','.join(rule.actions)} {','.join(rule.resource_ids)} fields={','.join(rule.allowed_fields) or '-'}"
        if rule.denied_fields:
            target += f" deny={','.join(rule.denied_fields)}"
        if rule.group_by_fields:
            target += f" group_by={','.join(rule.group_by_fields)} min_group={rule.min_group_size}"
    elif rule.kind == "tool_execution":
        target = f"invoke {','.join(rule.tool_ids)} max_side_effect={rule.max_side_effect}"
    elif rule.kind == "parameter_limit":
        target = f"invoke {','.join(rule.tool_ids)} {rule.parameter}<={rule.max_value}"
    else:
        target = (f"{','.join(rule.actions)} {','.join(rule.resource_ids)} -> {','.join(rule.recipient_ids)}"
                  f" via {','.join(rule.channels)} max={rule.max_classification}")
    return f"  [{rule.effect.upper():5}] {rule.rule_id:<32} {','.join(rule.subject_roles):<28} {target}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Review and confirm a HandoffLock policy draft")
    parser.add_argument("--text", default=SAMPLE_REQUEST, help="natural-language restriction")
    parser.add_argument("--db", default=":memory:", help="SQLite file for the policy store")
    parser.add_argument("--resume", type=int, metavar="VERSION", help="review an existing pending version")
    args = parser.parse_args(argv)

    store = PolicyStore(args.db)
    try:
        warnings = ()
        if args.resume is None:
            extraction = extract_policy(args.text)
            warnings = extraction.warnings
            print(f"輸入：{args.text}")
            if not extraction.can_create_draft:
                print("未建立草稿：")
                for warning in warnings:
                    print(f"  ! {warning}")
                return 2
            doc, rev = store.create_draft(
                policy_id=POLICY, task_id=TASK, creator=EXTRACTOR, rules=list(extraction.rules),
            )
            doc, _ = store.submit(POLICY, doc.version, expected_revision=rev)
            version = doc.version
        else:
            version = args.resume

        service = ConfirmationService(store)
        view = service.review(POLICY, version, viewer=HUMAN, warnings=warnings)
        doc = store.get(POLICY, version)[0]
        print(f"\nPolicy {view.policy_id} v{view.version}（task {view.task_id}）狀態：pending_confirmation")
        print("規則：")
        for rule in doc.rules:
            print(_describe(rule))
        print(f"\n與目前 active 版本相比：新增 {list(view.added_rules)}，移除 {list(view.removed_rules)}，"
              f"修改 {list(view.changed_rules)}")
        if view.risks:
            print("需要注意：")
            for risk in view.risks:
                print(f"  * {risk}")
        for warning in view.warnings:
            print(f"  ! {warning}")
        print(f"\nDraft hash：{view.draft_hash}")
        expected = view.draft_hash.removeprefix("sha256:")[:12]
        typed = input("確認無誤請輸入 hash 前 12 碼（其他輸入則取消）：").strip().lower()
        if typed != expected:
            print(f"未啟用：輸入不符。草稿保留為 pending，可用 --resume {version} 重新確認。")
            return 1
        policy = service.confirm(
            view.nonce, confirmed_draft_hash=view.draft_hash, approver=HUMAN, authorized_task_id=TASK,
        )
        print(f"已啟用 {policy.policy_id} v{policy.version}；policy_hash={policy.policy_hash}")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())

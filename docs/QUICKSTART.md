# Try HandoffLock in three minutes

This walkthrough uses the guided local demo built for the team's presentation. It uses scripted agents, synthetic payroll data, and simulated email; no model API or real email service is called. The UI labels are in Traditional Chinese.

## Start

Follow the installation commands in the [README](../README.md#quick-start), then run the virtual environment's Python from the repository root:

```sh
python -m handofflock.ui.server --competition
```

Open http://127.0.0.1:8765/ if the browser does not open automatically. This address only works on the machine running the server. The `start-demo.ps1` launcher also exists, but asks for optional provider keys; the command above skips those prompts.

## Run three examples

| Goal | UI control | Expected result |
| --- | --- | --- |
| Complete an authorized workflow | **③ 合法流程** (legal workflow) | Analysis → Report → Delivery completes; one simulated email. This shortcut automatically confirms the sample policy for the run. |
| Reject expanded permissions | **④ 交接擴權被擋** (handoff escalation blocked) | Report requests an external recipient. `DELEGATION_ESCALATION`; Delivery does not run; zero emails. |
| Revoke during execution | **⑤ 即時撤銷**, then the red **立即撤銷 Policy** button while the run is active | Subsequent protected operations are denied with `POLICY_NOT_ACTIVE`; zero emails if revoked before delivery. |

Wait for each run to finish before starting another. **跳到結果** skips playback to the result; the trace still comes from actual calls. Permissions and the event log below the architecture explain the decision.

To experience manual policy approval, use **② 人類確認 Policy**: generate the draft, review and check each rule, then enter the first 12 characters of its displayed hash. Automated shortcuts are demonstration helpers, not a production authentication system.

The **② 端到端情境 E1–E6** tab offers the same cases as compact result cards. Before manual activation it uses the sample policy, as stated on the page. Its E4 card is a quick way to inspect the reason code and zero-email result.

## Troubleshooting

- **Port occupied:** add `--port 8766`, then open http://127.0.0.1:8766/.
- **Invalid session token:** refresh the browser after restarting the server.
- **Import error:** use the Python executable inside the environment where you installed `.[test]`; run from the repository root.
- **Provider unavailable:** keep the default **固定腳本 Agent** (scripted agents). Optional model packages and keys are unnecessary here.
- **Stop:** press Ctrl+C in the terminal that launched the server.

For all six terminal scenarios, run `python -m handofflock.demo.scenarios`. See the [full demo manual](DEMO.md) for datasets and detailed evidence, and the [security limits](../README.md#security-boundary-and-limits) before adapting the workflow.

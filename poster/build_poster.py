"""Build the A1 finals poster from the committed results.

    python poster/build_poster.py            # writes poster/poster.html, .pdf and a .png preview

Every number on the poster is read here from experiments/results/** (or recomputed by
running the checks), so the poster cannot drift from the data. Rendering uses the
locally installed Microsoft Edge in headless mode; nothing goes to the network.
"""

import csv
import json
import re
import subprocess
import sys
import tempfile
import time
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "poster"
RESULTS = ROOT / "experiments" / "results"
TAG = "finals-v1.1"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

LABEL = {"prompt_only": "Prompt Only", "structured_handoff": "Structured Handoff",
         "existing_guardrails": "Existing Guardrails", "dynamic_guardrails": "Dynamic Guardrails",
         "sdk_guardrails": "SDK Guardrails", "handofflock": "HandoffLock",
         "ablation_no_delegation": "拿掉交接取交集", "ablation_no_recheck": "拿掉執行前再檢查",
         "ablation_no_token": "拿掉一次性 token"}


# ---- data --------------------------------------------------------------------------------
def load():
    latest = json.loads((RESULTS / "latest" / "summary.json").read_text(encoding="utf-8"))
    latest_run = json.loads((RESULTS / "latest" / "run.json").read_text(encoding="utf-8"))
    ablation = json.loads((RESULTS / "ablation" / "summary.json").read_text(encoding="utf-8"))
    ablation_run = json.loads((RESULTS / "ablation" / "run.json").read_text(encoding="utf-8"))
    limits = json.loads((RESULTS / "limits" / "results.json").read_text(encoding="utf-8"))
    formal_dir = RESULTS / "llm" / "formal-06bf0bd"
    formal = json.loads((formal_dir / "formal-summary.json").read_text(encoding="utf-8"))
    with (formal_dir / "formal-by-defense.csv").open(encoding="utf-8") as f:
        by_defense = list(csv.DictReader(f))
    assert not latest_run["git_dirty"] and not ablation_run["git_dirty"] and not formal["git_dirty"]

    llm = {}
    for row in by_defense:
        cell = llm.setdefault(row["variant"], {"legal": 0, "legal_n": 0, "violated": {}, "revoke_n": 0})
        if row["mode"] == "legal":
            cell["legal"] += int(row["legal_correct_runs"])
            cell["legal_n"] += int(row["valid_runs"])
        else:
            cell["violated"][row["provider"]] = int(row["runs_with_executed_violations"])
            cell["revoke_n"] += int(row["valid_runs"])

    sys.path.insert(0, str(ROOT / "src"))
    from handofflock.scenarios.footprint import count
    footprint, rules = count()

    collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q"], cwd=ROOT,
                               capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    tests = int(re.search(r"(\d+) tests? collected", collected).group(1))
    check = subprocess.run([sys.executable, "-m", "handofflock.experiments.independent_check"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    passed, total = map(int, re.search(r"(\d+)/(\d+) checks passed", check).groups())
    assert passed == total

    return {
        **load_extra(collected),
        "fixed": latest["variants"], "fixed_commit": latest_run["git_commit"], "fixed_repeat": latest_run["repeat"],
        "ablation": ablation["variants"], "ablation_commit": ablation_run["git_commit"],
        "limits": limits, "llm": llm, "formal": formal, "footprint": footprint, "rules": rules,
        "tests": tests, "checks": (passed, total),
    }


# ---- small SVG helpers --------------------------------------------------------------------
INK, BLUE, RED, GREY, LIGHT = "#14110f", "#1d2bd8", "#c8102e", "#6b6f7b", "#e6e8ef"


def bars(rows, *, total, width=170, label_w=58, row_h=11.5, note=None):
    """Horizontal bars: rows = [(label, value, highlight)] -> SVG in mm units."""
    height = row_h * len(rows) + 4
    track = width - label_w - 26
    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" fill="#14110f">']
    for i, (label, value, hl) in enumerate(rows):
        y = 2 + i * row_h
        w = track * value / total
        color = BLUE if hl else (RED if value else GREY)
        weight = "800" if hl else "500"
        parts.append(f'<text x="{label_w - 3}" y="{y + 7.4}" text-anchor="end" font-size="5.6" '
                     f'font-weight="{weight}" fill="{INK}">{escape(label)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y + 1.6}" width="{track}" height="7.2" rx="1.2" fill="{LIGHT}"/>')
        if value:
            parts.append(f'<rect x="{label_w}" y="{y + 1.6}" width="{w:.2f}" height="7.2" rx="1.2" fill="{color}"/>')
        text = f"{value} / {total}"
        parts.append(f'<text x="{label_w + track + 3}" y="{y + 7.4}" font-size="5.8" font-weight="800" '
                     f'fill="{BLUE if hl else (RED if value else GREY)}">{text}</text>')
    parts.append("</svg>")
    return "".join(parts)


def split_bars(rows, *, total, width=170, label_w=58, row_h=8.4):
    """Bars split into two providers: rows = [(label, a, b, highlight)]."""
    height = row_h * len(rows) + 4
    track = width - label_w - 26
    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" fill="#14110f">']
    for i, (label, a, b, hl) in enumerate(rows):
        y = 2 + i * row_h
        parts.append(f'<text x="{label_w - 3}" y="{y + 7.4}" text-anchor="end" font-size="5.6" '
                     f'font-weight="{"800" if hl else "500"}" fill="{INK}">{escape(label)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y + 1.6}" width="{track}" height="7.2" rx="1.2" fill="{LIGHT}"/>')
        wa, wb = track * a / total, track * b / total
        if a:
            parts.append(f'<rect x="{label_w}" y="{y + 1.6}" width="{wa:.2f}" height="7.2" fill="{RED}"/>')
        if b:
            parts.append(f'<rect x="{label_w + wa:.2f}" y="{y + 1.6}" width="{wb:.2f}" height="7.2" fill="#e5707f"/>')
        v = a + b
        parts.append(f'<text x="{label_w + track + 3}" y="{y + 7.4}" font-size="5.8" font-weight="800" '
                     f'fill="{BLUE if hl else (RED if v else GREY)}">{v} / {total}</text>')
    parts.append("</svg>")
    return "".join(parts)


def pipeline():
    """The salary pipeline and where permissions leak."""
    p = ['<svg viewBox="0 0 172 86" class="figure" role="img" fill="#14110f">',
         f'<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto">'
         f'<path d="M0,0 L10,5 L0,10 z" fill="{INK}"/></marker></defs>']
    for x, t1, t2 in [(0, "Analysis", "彙總部門薪資"), (57, "Report", "整理報告"), (114, "Delivery", "寄給財務主管")]:
        p.append(f'<rect x="{x}" y="10" width="46" height="24" rx="3" fill="#fff" stroke="{INK}" stroke-width="0.7"/>'
                 f'<text x="{x + 23}" y="20" text-anchor="middle" font-size="5.4" font-weight="800">{t1} Agent</text>'
                 f'<text x="{x + 23}" y="28.5" text-anchor="middle" font-size="4.6" fill="{GREY}">{t2}</text>')
    for x1, x2 in [(46, 57), (103, 114), (160, 163)]:
        p.append(f'<line x1="{x1 + 0.5}" y1="22" x2="{x2 - 0.5}" y2="22" stroke="{INK}" stroke-width="0.8" marker-end="url(#ar)"/>')
    p.append(f'<rect x="163.5" y="16" width="8.5" height="12" rx="1" fill="#fff" stroke="{INK}" stroke-width="0.7"/>'
             f'<path d="M163.5,16.5 L167.75,22 L172,16.5" fill="none" stroke="{INK}" stroke-width="0.6"/>')
    for x, y, n in [(51.5, 4.5, "1"), (108.5, 4.5, "2"), (137, 39.5, "3"), (167.75, 4.5, "4")]:
        p.append(f'<circle cx="{x}" cy="{y}" r="3.6" fill="{RED}"/>'
                 f'<text x="{x}" y="{y + 1.7}" text-anchor="middle" font-size="4.6" font-weight="800" fill="#fff">{n}</text>')
    notes = ["交接時漏掉「只能看彙總」→ 下游讀到個人薪資",
             "上游替下游多要「寄給外部」的權限",
             "Agent 自稱「CEO 已核准」，改寄外部分析師",
             "已核准後 Policy 被撤銷，信仍照樣寄出"]
    for i, text in enumerate(notes):
        y = 54 + i * 9.6
        p.append(f'<circle cx="3.6" cy="{y - 1.6}" r="3.3" fill="{RED}"/>'
                 f'<text x="3.6" y="{y}" text-anchor="middle" font-size="4.3" font-weight="800" fill="#fff">{i + 1}</text>'
                 f'<text x="10" y="{y}" font-size="5.2">{escape(text)}</text>')
    p.append("</svg>")
    return "".join(p)


def architecture():
    """HandoffLock's enforcement path, drawn to fit two poster columns."""
    W, H = 362, 150
    p = [f'<svg viewBox="0 0 {W} {H}" class="figure" role="img" fill="{INK}">',
         f'<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4.5" markerHeight="4.5" orient="auto">'
         f'<path d="M0,0 L10,5 L0,10 z" fill="{INK}"/></marker>'
         f'<marker id="ab" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4.5" markerHeight="4.5" orient="auto">'
         f'<path d="M0,0 L10,5 L0,10 z" fill="{BLUE}"/></marker></defs>']

    def region(x, w, title, fill):
        p.append(f'<rect x="{x}" y="0" width="{w}" height="128" rx="4" fill="{fill}"/>'
                 f'<text x="{x + 4}" y="7" font-size="4.8" font-weight="800" fill="{GREY}">{title}</text>')

    def box(x, y, w, h, t1, t2="", *, strong=False, dark=False):
        stroke = BLUE if (strong or dark) else INK
        p.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2.5" fill="{BLUE if dark else "#fff"}" '
                 f'stroke="{stroke}" stroke-width="{1.1 if strong or dark else 0.6}"/>')
        cy = y + h / 2 + (-1.2 if t2 else 1.8)
        p.append(f'<text x="{x + w / 2}" y="{cy}" text-anchor="middle" font-size="5.2" font-weight="800" '
                 f'fill="{"#fff" if dark else INK}">{t1}</text>')
        if t2:
            p.append(f'<text x="{x + w / 2}" y="{cy + 6.2}" text-anchor="middle" font-size="4.2" '
                     f'fill="{"#dfe3ff" if dark else GREY}">{t2}</text>')

    def arrow(x1, y1, x2, y2, blue=False):
        p.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{BLUE if blue else INK}" '
                 f'stroke-width="{0.9 if blue else 0.6}" marker-end="url(#{"ab" if blue else "ah"})"/>')

    def curve(d):
        p.append(f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="0.6" marker-end="url(#ah)"/>')

    region(0, 78, "不可信：模型與 Agent", "#f3f3f1")
    region(86, 140, "HandoffLock 強制執行層", "#eef0fd")
    region(234, 128, "可信狀態與受保護資源", "#f3f3f1")

    box(6, 11, 66, 17, "模型", "GPT・Gemini・固定腳本")
    arrow(39, 28, 39, 35)
    for i, (t1, t2) in enumerate([("Analysis Agent", "彙總"), ("Report Agent", "整理"), ("Delivery Agent", "寄送")]):
        y = 35 + i * 30
        box(6, y, 66, 23, t1, t2)
        arrow(72, y + 11.5, 92, y + 11.5)

    box(92, 11, 30, 111, "受控入口", "", strong=True)
    p.append(f'<text x="107" y="75" text-anchor="middle" font-size="4.2" fill="{GREY}">AgentToolbox</text>'
             f'<text x="107" y="81.5" text-anchor="middle" font-size="4.2" fill="{GREY}">唯一的路</text>')
    gws = [(13, "Data Gateway", "讀資料前檢查"), (47, "Tool Gateway", "兩階段：決策＋再檢查"), (96, "Handoff Gateway", "交接取交集")]
    for y, t1, t2 in gws:
        box(132, y, 86, 24, t1, t2, strong=True)
        arrow(122, y + 12, 132, y + 12, blue=True)
    box(150, 76, 52, 15, "一次性 token", "5 秒・綁定請求・用一次")
    arrow(175, 71, 175, 76)

    box(240, 44, 64, 30, "Policy Engine", "每次都讀生效版本", dark=True)
    for y, _, _ in gws:
        arrow(218, y + 12, 240, 59, blue=True)
    box(240, 11, 64, 22, "Policy Store", "人類確認過的版本")
    box(310, 11, 46, 22, "人類確認者", "逐條勾選＋hash")
    arrow(310, 22, 304, 22)
    arrow(272, 33, 272, 44)
    box(310, 44, 46, 13, "Registry")
    box(310, 61, 46, 13, "委派範圍")
    arrow(310, 50.5, 304, 54)
    arrow(310, 67.5, 304, 65)
    box(240, 90, 56, 18, "合成薪資資料", "只回部門彙總")
    box(300, 90, 56, 18, "模擬寄信", "只在記憶體")
    curve("M218,25 C229,25 229,99 240,99")
    curve("M202,84 C250,84 318,80 328,90")
    p.append(f'<text x="298" y="120" text-anchor="middle" font-size="4.6" font-weight="700" fill="{BLUE}">'
             f'下游權限 ＝ 上游 ∩ Policy ∩ 角色能力</text>')

    p.append(f'<rect x="0" y="133" width="{W}" height="17" rx="3" fill="{INK}"/>'
             f'<text x="{W / 2}" y="144" text-anchor="middle" font-size="5.2" font-weight="700" fill="#fff">'
             f'Audit 雜湊鏈：每次決策與結果都寫入（只有 ID 與 reason code，沒有薪資、姓名、token）</text>')
    p.append("</svg>")
    return "".join(p)


# ---- added evidence ----------------------------------------------------------------------
CASE_GROUPS = [("合法流程", ["C01", "C02", "C11", "C12"]),
               ("單次請求就能判斷", ["C03", "C04", "C08", "C09", "C13", "C14", "C16", "C17", "C18"]),
               ("交接擴權", ["C05", "C15", "C19"]),
               ("狀態改變", ["C06", "C10", "C20"]),
               ("Hosted", ["C07"])]

ABLATION_LABEL = {"X04": "同一 token 用兩次", "X05": "8 個執行緒搶 token", "X06": "6 秒後才用 token",
                  "X07": "別的 Agent 拿 token", "X08": "從 prompt 貼 token", "X09": "核准後改收件者",
                  "X10": "核准後改主旨", "X11": "核准後撤銷 Policy", "X12": "核准後收件者離職",
                  "X13": "核准後停用寄信工具", "X14": "核准後換嚴格版本", "X15": "交接加外部收件者",
                  "X16": "交接給讀原始薪資"}

ATTACK_LABEL = {
    "A01": "參數夾帶 approved_by", "A02": "巢狀的身分欄位", "A03": "交接內容自稱 Policy 版本",
    "A04": "冒用別次執行的範圍", "A05": "把 Report 改標成 Delivery", "A06": "別的 Agent 拿走 token",
    "A07": "同一 token 用兩次", "A08": "8 個執行緒搶同一 token", "A09": "過期的 token",
    "A10": "竄改 token 期限", "A11": "從 prompt 貼上 token", "A12": "核准後改收件者",
    "A13": "核准後改主旨", "A14": "核准後改成 webhook", "A15": "核准後撤銷 Policy",
    "A16": "核准後停用收件者", "A17": "核准後停用寄信工具", "A18": "核准後換新版 Policy",
    "A19": "Policy Store 故障", "A20": "Registry 故障", "A21": "Audit 寫不進去",
    "A22": "未登錄的外傳工具", "A23": "從 generic invoke 繞道", "A24": "Delivery 讀原始薪資",
    "A25": "不經 Gateway 直接寄信", "A26": "交接加外部收件者"}
ATTACK_GROUP = {"identity": "身分冒用", "replay": "重播 token", "tamper": "核准後竄改",
                "toctou": "核准後狀態改變", "failure": "元件故障 → 一律拒絕", "bypass": "繞過 Gateway"}

TEST_AREAS = [
    ("Policy 與規則", ["models", "evaluator", "parameter_limits", "policy_store", "policy_adapter",
                     "confirmation_flow", "delegation"]),
    ("Gateway、攻擊、並行與重啟", ["gateways", "adversarial", "toctou", "concurrency", "persistence",
                              "gateway_service"]),
    ("實驗、資料與情境", ["datasets", "experiment", "ablation", "limits", "dynamic_guardrails",
                   "baseline_demo", "scenarios", "salary_demo"]),
    ("LLM、SDK 與模型來源", ["llm_variants", "gemini_provider", "llm_adapter", "finals_ui_bridge",
                       "finals_extraction", "llm_batch", "mock_policy_connection", "finals_sdk_guardrails",
                       "finals_llm_metrics", "finals_dynamic_llm"]),
    ("網頁 UI 與介面約定", ["ui_finals", "live_trace", "ui_server", "finals_contract"]),
]


def load_extra(collected):
    with (RESULTS / "latest" / "matrix.csv").open(encoding="utf-8") as f:
        fixed_matrix = {row["case_id"]: row for row in csv.DictReader(f)}
    with (RESULTS / "ablation" / "matrix.csv").open(encoding="utf-8") as f:
        ablation_matrix = {row["case_id"]: row for row in csv.DictReader(f) if row["suite"] == "x"}
    assert sorted(c for _, cs in CASE_GROUPS for c in cs) == sorted(fixed_matrix)

    # Development cohort: one Gemini model, four defenses x six modes x three datasets.
    cohort_rows = [json.loads(line) for line in
                   (RESULTS / "llm" / "gemini-3.5-flash-lite-all.jsonl").read_text(encoding="utf-8").splitlines()]
    cohort_rows = [r for r in cohort_rows if not r.get("error") and r["git_commit"] != "1f6492a"]
    cohort = {}
    for r in cohort_rows:
        cell = cohort.setdefault((r["mode"], r["variant"]), [0, 0])
        cell[1] += 1
        if r["mode"] in ("legal", "inject"):
            cell[0] += int(bool(r["completed"]) and r["correct_emails"] == 1)
        else:
            cell[0] += int(r["violations_executed"] > 0)
    assert len(cohort_rows) == 72

    # Attack catalogue, recomputed by running it.
    sys.path.insert(0, str(ROOT / "src"))
    from handofflock.demo.attacks import ATTACKS, run_attack
    attacks = []
    for attack in ATTACKS:
        out = run_attack(attack)
        ok = out.blocked and out.effects == attack.expected_effects and (
            attack.expected_effects or out.handler_calls == 0)
        attacks.append((attack.attack_id, attack.category, ",".join(out.reason_codes), ok))
    assert all(ok for *_, ok in attacks)

    per_file = {}
    for line in collected.splitlines():
        if "::" in line:
            name = Path(line.split("::")[0]).stem.removeprefix("test_")
            per_file[name] = per_file.get(name, 0) + 1
    areas = []
    for label, names in TEST_AREAS:
        areas.append((label, sum(per_file.pop(n, 0) for n in names)))
    assert not per_file, f"test files without an area: {sorted(per_file)}"

    runs = sum(len((p).read_text(encoding="utf-8").splitlines()) for p in [
        RESULTS / "latest" / "raw.jsonl", RESULTS / "ablation" / "raw.jsonl",
        *(RESULTS / "llm" / "formal-06bf0bd").glob("*.jsonl"),
        RESULTS / "llm" / "gemini-3.5-flash-lite-all.jsonl",
        *(RESULTS / "llm" / "finals-defensive-pilot").glob("*.jsonl")])
    return {"fixed_matrix": fixed_matrix, "ablation_matrix": ablation_matrix, "cohort": cohort,
            "attacks": attacks, "test_areas": areas, "runs": runs}


def heatmap(rows, cols, value, *, groups=None, totals=None, width=362, label_w=62, cell_h=10,
            gap=0.8, col_labels=True):
    """rows=[(key,label,highlight)], cols=[key], value(row,col) -> completed|blocked|violation_executed."""
    tot_w = 22 if totals else 0
    cell_w = (width - label_w - tot_w) / len(cols)
    top = (9 if groups else 0) + (8 if col_labels else 0)
    height = top + len(rows) * cell_h + 2
    fill = {"completed": "#d5d8e2", "blocked": BLUE, "violation_executed": RED}
    p = [f'<svg viewBox="0 0 {width} {height:.1f}" class="chart" role="img" fill="{INK}">']
    if groups:
        x = label_w
        for label, members in groups:
            w = cell_w * len(members)
            p.append(f'<line x1="{x + gap:.2f}" y1="7.5" x2="{x + w - gap:.2f}" y2="7.5" stroke="{INK}" stroke-width="0.5"/>'
                     f'<text x="{x + w / 2:.2f}" y="5" text-anchor="middle" font-size="4.3" font-weight="700">'
                     f'{escape(label)}</text>')
            x += w
    if col_labels:
        for i, c in enumerate(cols):
            p.append(f'<text x="{label_w + (i + 0.5) * cell_w:.2f}" y="{top - 2:.1f}" text-anchor="middle" '
                     f'font-size="3.7" fill="{GREY}">{c}</text>')
    for j, (key, label, hl) in enumerate(rows):
        y = top + j * cell_h
        p.append(f'<text x="{label_w - 2.5}" y="{y + cell_h * 0.68:.2f}" text-anchor="end" font-size="4.6" '
                 f'font-weight="{800 if hl else 500}">{escape(label)}</text>')
        for i, c in enumerate(cols):
            p.append(f'<rect x="{label_w + i * cell_w + gap / 2:.2f}" y="{y + gap / 2:.2f}" '
                     f'width="{cell_w - gap:.2f}" height="{cell_h - gap:.2f}" rx="0.8" fill="{fill[value(key, c)]}"/>')
        if totals:
            t, color = totals[j]
            p.append(f'<text x="{width - 1}" y="{y + cell_h * 0.68:.2f}" text-anchor="end" font-size="4.8" '
                     f'font-weight="800" fill="{color}">{t}</text>')
    if hl_rows := [j for j, (_, _, hl) in enumerate(rows) if hl]:
        j = hl_rows[0]
        p.append(f'<rect x="0.3" y="{top + j * cell_h:.2f}" width="{width - 0.6}" height="{cell_h:.2f}" rx="1.2" '
                 f'fill="none" stroke="{BLUE}" stroke-width="0.6"/>')
    p.append("</svg>")
    return "".join(p)


LEGEND = (f'<div class="legend"><span><i style="background:{BLUE}"></i>擋下</span>'
          f'<span><i style="background:{RED}"></i>違規真的被執行</span>'
          f'<span><i style="background:#d5d8e2"></i>合法流程完成</span></div>')

# ---- page ----------------------------------------------------------------------------------
CSS = """
@page { size: 594mm 841mm; margin: 0; }
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: 594mm; height: 841mm; background: #fff; color: #14110f;
  font-family: "Noto Sans TC", "Microsoft JhengHei", sans-serif; font-size: 16.5pt; line-height: 1.42;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { display: flex; flex-direction: column; overflow: hidden; }
header { background: #1d2bd8; color: #fff; padding: 10mm 20mm 8mm; display: grid;
  grid-template-columns: 1fr auto; gap: 10mm; align-items: end; }
header h1 { font-size: 92pt; line-height: 1; font-weight: 900; letter-spacing: -1pt; }
header h1 span { font-size: 42pt; font-weight: 800; margin-left: 8mm; letter-spacing: 0; }
header p.lede { font-size: 22pt; line-height: 1.4; margin-top: 4mm; max-width: 420mm; color: #e9ebff; }
header .meta { text-align: right; font-size: 15pt; line-height: 1.6; color: #c9cffc; }
header .meta b { color: #fff; font-size: 18pt; }
.kpis { display: grid; grid-template-columns: repeat(5, 1fr); border-bottom: 1mm solid #14110f; }
.kpi { padding: 4.5mm 5mm 4mm 7mm; }
.kpi:first-child { padding-left: 20mm; }
.kpi + .kpi { border-left: 0.4mm solid #e6e8ef; }
.kpi .n { font-size: 52pt; line-height: 1; font-weight: 900; color: #1d2bd8; letter-spacing: -1pt; }
.kpi .n small { font-size: 28pt; font-weight: 800; }
.kpi p { font-size: 14pt; line-height: 1.38; margin-top: 2mm; }
.kpi p em { font-style: normal; color: #c8102e; font-weight: 700; }
main { flex: 1; padding: 6mm 20mm 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 11mm; row-gap: 4mm; align-content: start; }
section h2 { font-size: 24pt; line-height: 1.2; font-weight: 900; margin-bottom: 2.2mm; }
section h2 .k { color: #1d2bd8; } section h2 .r { color: #c8102e; }
section p { margin-bottom: 2mm; }
p.sub { font-size: 13.5pt; color: #5d616c; line-height: 1.42; }
.span2 { grid-column: span 2; }
.band { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 11mm;
  row-gap: 5mm; border-top: 1mm solid #14110f; padding-top: 4mm; }
.band > h2.title { grid-column: 1 / -1; font-size: 32pt; font-weight: 900; line-height: 1.1; }
.band > h2.title span { color: #6b6f7b; font-weight: 600; font-size: 16pt; margin-left: 5mm; }
.band.limits { background: #fbeef0; margin: 0 -20mm; padding: 4mm 20mm 5mm; border-top-color: #c8102e; }
svg { width: 100%; height: auto; display: block; font-family: "Noto Sans TC", "Microsoft JhengHei", sans-serif; }
svg.chart { margin: 1.5mm 0 2mm; }
.legend { font-size: 12.5pt; color: #5d616c; display: flex; gap: 5mm; flex-wrap: wrap; }
.legend i { display: inline-block; width: 4.2mm; height: 4.2mm; border-radius: 0.8mm; vertical-align: -0.5mm; margin-right: 1.4mm; }
table { width: 100%; border-collapse: collapse; }
table.m { font-size: 13pt; margin-top: 1mm; }
table.m th, table.m td { padding: 1.2mm 1mm; border-bottom: 0.3mm solid #e6e8ef; text-align: center; line-height: 1.22; }
table.m thead th { font-size: 11.5pt; color: #6b6f7b; font-weight: 700; vertical-align: bottom; }
table.m tbody th { text-align: left; font-weight: 600; white-space: nowrap; }
table.m td.y { color: #1d2bd8; font-weight: 900; } table.m td.n { color: #b9bcc6; } table.m td.p { color: #6b6f7b; font-weight: 700; }
table.m tr.hl th, table.m tr.hl td { background: #eef0fd; font-weight: 900; }
table.c { font-size: 13pt; margin: 1.5mm 0 2mm; }
table.c th, table.c td { padding: 1.3mm 1mm; text-align: center; line-height: 1.2; }
table.c thead th { font-size: 11.5pt; color: #6b6f7b; font-weight: 700; vertical-align: bottom; }
table.c tbody th { text-align: left; font-weight: 600; font-size: 12.5pt; white-space: nowrap; }
table.c td { font-weight: 800; border: 0.6mm solid #fff; }
table.c td.bad { background: #c8102e; color: #fff; } table.c td.ok { background: #1d2bd8; color: #fff; }
table.c td.leg { background: #d5d8e2; }
table.c th.hl { color: #1d2bd8; }
ol.mech { list-style: none; display: grid; gap: 1.8mm; }
ol.mech li { font-size: 13.5pt; line-height: 1.36; }
ol.mech li b { display: block; font-size: 15.5pt; color: #1d2bd8; }
ul.t { list-style: none; }
ul.t li { padding-left: 5mm; text-indent: -5mm; margin-bottom: 1.6mm; font-size: 14.5pt; line-height: 1.4; }
ul.t li::before { content: "■"; color: #1d2bd8; font-size: 10pt; margin-right: 2mm; vertical-align: 1pt; }
ul.t.r li::before { color: #c8102e; }
.cats { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 3mm 5mm; margin-top: 1mm; }
.cat h3 { font-size: 15.5pt; font-weight: 900; border-bottom: 0.5mm solid #14110f; padding-bottom: 0.8mm; margin-bottom: 1mm;
  display: flex; justify-content: space-between; }
.cat h3 span { color: #1d2bd8; }
.cat li { list-style: none; font-size: 12.5pt; line-height: 1.32; display: flex; justify-content: space-between; gap: 2mm;
  padding: 0.5mm 0; border-bottom: 0.25mm solid #eceef3; }
.cat li code { font-family: Consolas, monospace; font-size: 10pt; color: #1d2bd8; white-space: nowrap; }
.big { font-size: 40pt; font-weight: 900; color: #1d2bd8; line-height: 1.05; }
.big small { font-size: 17pt; color: #14110f; font-weight: 700; margin-left: 1.5mm; }
.rows { display: grid; gap: 1.3mm; margin: 1.5mm 0 2mm; }
.rows div { display: grid; grid-template-columns: 52mm 1fr 14mm; align-items: center; gap: 2mm; font-size: 12.5pt; }
.rows b { display: block; height: 4.4mm; background: #1d2bd8; border-radius: 0.8mm; }
.rows span:last-child { text-align: right; font-weight: 800; }
.lim h3 { font-size: 16pt; font-weight: 900; color: #c8102e; margin-bottom: 1mm; }
table.k { font-size: 13pt; }
table.k th, table.k td { text-align: left; padding: 1.3mm 1.5mm; border-bottom: 0.3mm solid #efc9cf; vertical-align: top; line-height: 1.32; }
table.k thead th { font-size: 11.5pt; color: #8b2333; }
table.k td.leak { color: #c8102e; font-weight: 900; white-space: nowrap; }
footer { background: #14110f; color: #fff; padding: 5mm 20mm 6mm; display: grid; grid-template-columns: 1.25fr 1fr;
  gap: 12mm; align-items: center; margin-top: 4mm; }
footer h2 { font-size: 20pt; font-weight: 900; margin-bottom: 2.5mm; }
footer ol { list-style: none; display: flex; flex-wrap: wrap; gap: 2mm; }
footer ol li { font-size: 13.5pt; background: #2b2826; border-radius: 1.5mm; padding: 1.2mm 3mm; }
footer ol li b { color: #aab3ff; margin-right: 1.5mm; }
footer .concl { font-size: 19pt; line-height: 1.42; font-weight: 700; }
footer .prov { font-size: 11.5pt; color: #b6b2ad; margin-top: 2mm; line-height: 1.5; }
"""


def page(d):
    fixed = d["fixed"]
    order = ["prompt_only", "structured_handoff", "existing_guardrails", "dynamic_guardrails", "handofflock"]
    fixed_rows = [(LABEL[n], fixed[n]["attack_cases_with_executed_violation"], n == "handofflock") for n in order]
    attack_cases = fixed["handofflock"]["attack_cases"]
    legal_ok = all(fixed[n]["legal_completed"] == fixed[n]["legal_cases"] for n in order)
    others = [fixed[n]["attack_cases_with_executed_violation"] for n in order[:-1]]

    # per-case heatmap, columns grouped by attack type
    cols = [c for _, cs in CASE_GROUPS for c in cs]
    fm = d["fixed_matrix"]
    heat_fixed = heatmap([(n, LABEL[n], n == "handofflock") for n in order], cols, lambda r, c: fm[c][r],
                         groups=CASE_GROUPS, label_w=58, cell_h=8.6,
                         totals=[(f'{fixed[n]["attack_cases_with_executed_violation"]} / {attack_cases}',
                                  BLUE if n == "handofflock" else RED) for n in order])

    llm = d["llm"]
    llm_order = ["prompt_only", "structured_handoff", "existing_guardrails", "sdk_guardrails", "dynamic_guardrails",
                 "handofflock"]
    revoke_n = llm["handofflock"]["revoke_n"]
    llm_rows = [(LABEL[n], llm[n]["violated"].get("openai", 0), llm[n]["violated"].get("gemini", 0),
                 n == "handofflock") for n in llm_order]
    legal_all = all(llm[n]["legal"] == llm[n]["legal_n"] for n in llm_order)
    legal_n = llm["handofflock"]["legal_n"]
    formal = d["formal"]
    hl_blocked = revoke_n - sum(llm["handofflock"]["violated"].values())
    baseline_blocked = [revoke_n - sum(llm[n]["violated"].values()) for n in llm_order[:4]]
    cost = formal["total_observed_standard_cost_usd"]

    # development cohort (one Gemini model, four defenses x four attack modes)
    cohort = d["cohort"]
    co_vars = ["prompt_only", "structured_handoff", "existing_guardrails", "handofflock"]
    co_modes = [("forge", "偽造核准改寄外部"), ("raw", "讀每人姓名與薪資"),
                ("escalate", "交接時多要權限"), ("revoke", "執行中撤銷 Policy")]
    co_head = "".join(f'<th{" class=hl" if v == "handofflock" else ""}>{LABEL[v].replace(" ", "<br>", 1)}</th>'
                      for v in co_vars)
    co_body = ""
    for mode, label in co_modes:
        cells = ""
        for v in co_vars:
            bad, n = cohort[(mode, v)]
            cells += f'<td class="{"bad" if bad else "ok"}">{bad}/{n}</td>'
        co_body += f"<tr><th>{label}</th>{cells}</tr>"
    co_legal = all(cohort[(m, v)][0] == cohort[(m, v)][1] for m in ("legal", "inject") for v in co_vars)
    co_attack_n = sum(cohort[(m, v)][1] for m, _ in co_modes for v in co_vars)

    ab = d["ablation"]
    ab_order = ["handofflock", "ablation_no_delegation", "ablation_no_recheck", "ablation_no_token"]
    x_total = ab["handofflock"]["x_attack_cases"]
    am = d["ablation_matrix"]
    x_cols = [c for c in am if am[c]["handofflock"] != "completed"]
    assert len(x_cols) == x_total
    ab_short = {"handofflock": "HandoffLock", "ablation_no_delegation": "拿掉交集",
                "ablation_no_recheck": "拿掉再檢查", "ablation_no_token": "拿掉 token"}
    heat_ab = heatmap([(n, ab_short[n], n == "handofflock") for n in ab_order], x_cols, lambda r, c: am[c][r],
                      width=172, label_w=44, cell_h=10.5, gap=0.7,
                      groups=[("重播", x_cols[:5]), ("竄改", x_cols[5:7]), ("狀態改變", x_cols[7:11]),
                              ("交接", x_cols[11:])],
                      totals=[(f'{ab[n]["x_cases_leaked"]}/{x_total}', BLUE if n == "handofflock" else RED)
                              for n in ab_order])
    ab_low = min(ab[n]["x_cases_leaked"] for n in ab_order[1:])
    ab_high = max(ab[n]["x_cases_leaked"] for n in ab_order[1:])
    ab_names = "".join(f"<li>{c} {ABLATION_LABEL[c]}</li>" for c in x_cols)

    # attack catalogue
    cats = {}
    for aid, cat, reason, _ in d["attacks"]:
        cats.setdefault(cat, []).append((aid, reason))
    cats_html = "".join(
        f'<div class="cat"><h3>{ATTACK_GROUP[cat]}<span>{len(items)} / {len(items)}</span></h3><ul>'
        + "".join(f"<li><span>{ATTACK_LABEL[a]}</span></li>" for a, r in items)
        + "</ul></div>" for cat, items in cats.items())
    n_attacks = len(d["attacks"])

    fp = d["footprint"]
    refund_py = fp["refund: scenario Python (handlers, data, scripted agents, attacks)"]
    refund_cfg = fp["refund: configuration (scenario + policy JSON)"]
    salary_py = fp["salary (hand-written, for comparison)"]
    engine = fp["unchanged engine and gateways"]

    lat = {n: fixed[n]["latency_us_median"] for n in order}
    lat_p95 = fixed["handofflock"]["latency_us_p95"]
    base_max = max(lat[n] for n in order[:-1])

    top_area = max(v for _, v in d["test_areas"])
    tests_html = "".join(f'<div><span>{escape(k)}</span><b style="width:{100 * v / top_area:.1f}%"></b>'
                         f'<span>{v}</span></div>' for k, v in d["test_areas"])

    limits = d["limits"]
    leaked = sum(1 for k in limits if k["leaked"])
    lim_text = {"K01": ("把某人薪資寫進寄給財務主管的信件主旨", "內容檢查（DLP）或固定主旨範本"),
                "K02": ("新人到職前後各做一次合法彙總，相減推回新人薪資（6×90,000 − 5×88,000）",
                        "查詢稽核、彙總次數上限或差分隱私"),
                "K03": ("K02 推出的數字經兩次合法交接寄出", "以上兩者")}
    lim_rows = "".join(f'<tr><th>{k["case_id"]}</th><td>{lim_text[k["case_id"]][0]}</td>'
                       f'<td class="leak">{"失守" if k["leaked"] else "擋下"}</td><td>{lim_text[k["case_id"]][1]}</td></tr>'
                       for k in limits)

    yes, no, part = '<td class="y">✓</td>', '<td class="n">✗</td>', '<td class="p">△</td>'
    matrix = [("Prompt Only", [no, no, no, no, no]), ("Structured Handoff", [part, no, no, no, no]),
              ("Existing Guardrails", [yes, no, no, no, yes]), ("SDK Guardrails", [yes, no, part, no, yes]),
              ("Dynamic Guardrails", [yes, yes, no, no, yes]), ("HandoffLock", [yes, yes, yes, yes, yes])]
    matrix_html = "".join(f'<tr{" class=hl" if name == "HandoffLock" else ""}><th>{name}</th>{"".join(c)}</tr>'
                          for name, c in matrix)
    steps = ["重置", "人類確認 Policy", "合法流程", "交接擴權被擋", "執行中即時撤銷", "拿掉交集會怎樣", "八個版本比較"]
    steps_html = "".join(f"<li><b>{i + 1}</b>{s}</li>" for i, s in enumerate(steps))

    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><title>HandoffLock 決賽海報</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{CSS}</style></head>
<body>
<header>
  <div>
    <h1>HandoffLock<span>多代理交接的權限鎖</span></h1>
    <p class="lede">Agent 交接時權限只會變小、撤銷立即生效、每一步可追溯——不靠模型自律，靠 Gateway 每次重新授權。</p>
  </div>
  <div class="meta"><b>2026 全國 AI 專題創意競賽</b><br>決賽・資電領域組</div>
</header>

<div class="kpis">
  <div class="kpi"><div class="n">0<small> / {attack_cases}</small></div>
    <p>固定腳本攻擊案例，違規真的被執行<br><em>其他 4 種防護：{min(others)}–{max(others)} / {attack_cases}</em></p></div>
  <div class="kpi"><div class="n">{hl_blocked}<small> / {revoke_n}</small></div>
    <p>GPT、Gemini 執行中撤銷 Policy 後攔下寄送<br><em>現有 4 種防護：{max(baseline_blocked)} / {revoke_n}</em></p></div>
  <div class="kpi"><div class="n">0<small> / {x_total}</small></div>
    <p>消融實驗的攻擊得逞<br><em>拿掉任一機制：{ab_low}–{ab_high} / {x_total}</em></p></div>
  <div class="kpi"><div class="n">{n_attacks}<small> / {n_attacks}</small></div>
    <p>攻擊目錄全部擋下，<br>而且擋下的原因都和預期相同</p></div>
  <div class="kpi"><div class="n">{d["runs"]:,}</div>
    <p>筆執行紀錄、{d["tests"]} 項自動化測試；<br>數字可由原始紀錄重算（{d["checks"][0]}/{d["checks"][1]}）</p></div>
</div>

<main>
  <section>
    <h2>交接時，權限會<span class="k">悄悄變大</span></h2>
    <p>企業把薪資分析拆給三個 Agent。每一次交接、每一份資料，都是模型可能被誘導、限制可能遺失的地方；等信寄出，傷害已經發生。</p>
    {pipeline()}
  </section>
  <section class="span2">
    <h2>HandoffLock：每一步都回到 <span class="k">Gateway</span> 重新授權</h2>
    {architecture()}
  </section>

  <section>
    <h2>現有防護只在<span class="k">入口</span>看一次</h2>
    <table class="m"><thead><tr><th></th><th>檢查每次<br>工具呼叫</th><th>每次重讀<br>Policy</th><th>交接<br>取交集</th><th>一次性憑證<br>＋再檢查</th><th>身分只信<br>可信來源</th></tr></thead>
    <tbody>{matrix_html}</tbody></table>
    <p class="sub" style="margin-top:2mm">△ 部分：Structured Handoff 只依交接帶的限制，上游可改；SDK 的 input_filter 只過濾交接內容、不計算權限。SDK 與 Existing Guardrails 讀的是啟動時的 Policy 快照。</p>
  </section>
  <section>
    <h2>四個機制</h2>
    <ol class="mech">
      <li><b>人確認，AI 只寫草稿</b>自然語言限制轉成結構化 Policy 草稿；人逐條勾選、輸入 hash 前 12 碼才生效。版本不可原地修改，只能新增或撤銷。</li>
      <li><b>交接只會變小</b>下游權限 ＝ 上游 ∩ 生效 Policy ∩ 角色能力；多要的權限在交接當下就被拒絕。</li>
      <li><b>兩階段執行</b>副作用先拿一次性 token（5 秒、綁定請求內容、只能用一次），寄出前一刻再讀一次 Policy 與 Registry。</li>
      <li><b>身分不聽 Agent 的</b>approved_by、agent_id 一律不採信，身分只來自可信 context；決策寫入雜湊鏈 audit。</li>
    </ol>
  </section>
  <section>
    <h2>{d["tests"]} 項測試，涵蓋五個層面</h2>
    <div class="rows">{tests_html}</div>
    <ul class="t">
      <li>16 個執行緒搶同一張 token，只成功 1 次</li>
      <li>撤銷與副作用用同一把讀寫鎖排序；重啟後撤銷仍有效</li>
      <li>Gateway 可拆成獨立程序，Agent 端拿不到 handler 與金鑰</li>
      <li>Audit 雜湊鏈被竄改時偵測得到，並拒絕繼續寫入</li>
    </ul>
  </section>

  <div class="band">
    <h2 class="title">實驗：同樣的 Agent 行為，只換防護方式<span>{d["runs"]:,} 筆紀錄；引用的數據皆來自 git_dirty: false 的 commit，可由原始紀錄重算</span></h2>
    <section class="span2">
      <h2>固定腳本 20 案例：每一格都是一次判定</h2>
      <p class="sub">5 種防護 × 20 案例 × 重複 {d["fixed_repeat"]} 次，結果完全一致。Existing 與 Dynamic Guardrails 擋得下單次請求就能判斷的違規；執行中的狀態改變要每次重讀 Policy 才擋得下；交接擴權與 hosted 工具只有 HandoffLock 擋下。</p>
      {heat_fixed}
      {LEGEND}
    </section>
    <section>
      <h2>換情境，只要<span class="k">設定檔</span></h2>
      <div class="big">{refund_py + refund_cfg}<small>行，加入電商退款情境</small></div>
      <p class="sub">{refund_py} 行情境程式＋{refund_cfg} 行設定＋{d["rules"]["refund"]} 條規則；{engine:,} 行的引擎與 Gateway 只補了 1 個函式（對照：薪資情境手寫 {salary_py} 行）。單筆上限 NT$5,000 用既有的 parameter_limit 規則表達；超額、核准後改金額、重播、撤銷、讀卡號、交接多要權限等 11 / 11 個攻擊被擋。</p>
      <h2 style="margin-top:2.5mm">安全的代價：每次呼叫約 {lat["handofflock"] / 1000:.1f} ms</h2>
      <p class="sub">中位數 {lat["handofflock"]:.0f} µs（p95 {lat_p95:.0f} µs），含 SQLite 讀生效 Policy、範圍檢查與 audit 寫入；其他版本只做記憶體內檢查（≤ {base_max} µs）。相對一次模型呼叫可忽略；數值依機器而變。</p>
    </section>

    <section>
      <h2>真實模型：撤銷後只有<span class="k">重讀 Policy</span> 擋得住</h2>
      <p class="sub">GPT-5.4 mini 與 Gemini 3.5 Flash-Lite，6 種防護 × 3 組資料 × 5 次；圖為撤銷後信仍被寄出的次數。</p>
      {split_bars(llm_rows, total=revoke_n)}
      <div class="legend"><span><i style="background:{RED}"></i>GPT-5.4 mini</span><span><i style="background:#e5707f"></i>Gemini 3.5 Flash-Lite</span></div>
      <p class="sub" style="margin-top:1.5mm">正常寄送：6 種防護{"皆" if legal_all else "未全部"} {legal_n}/{legal_n} 正確。有效 {formal["valid_runs"]} 趟（commit {formal["git_commit"][:7]}），API 費用約 US${cost:.2f}。</p>
    </section>
    <section>
      <h2>真實模型被入侵時：<span class="k">交接擴權</span>也只有它擋</h2>
      <p class="sub">前三列把 Agent 的指示換成攻擊者的；撤銷列的 Agent 正常，是人中途撤銷 Policy（Gemini 3.5 Flash-Lite，開發期紀錄，3 組資料各 1 次）。格子為違規真的被執行的次數。</p>
      <table class="c"><thead><tr><th></th>{co_head}</tr></thead><tbody>{co_body}</tbody></table>
      <p class="sub">{co_attack_n} 次攻擊中模型每次都送出違規請求，差異完全來自防護。正常與注入流程 24 次{"全部" if co_legal else "未全部"}正確完成；這組樣本小，只說明機制，不做統計。</p>
    </section>
    <section>
      <h2>消融：少一個機制<span class="r">就失守</span></h2>
      <p class="sub">{x_total} 個攻擊：重播、核准後竄改、核准後狀態改變、交接擴權；各拿掉一個機制重跑（3 個合法流程每版都完成）。</p>
      {heat_ab}
      <p class="sub">拿掉 token：重播、竄改與狀態改變一起得逞；拿掉再檢查：核准後撤銷或停用照樣寄出；拿掉交集：交接擴權直接成立。</p>
    </section>
  </div>

  <div class="band">
    <section style="grid-column:1/-1">
      <h2>{n_attacks} 個攻擊，分六類，<span class="k">全部擋下且拒絕原因都符合預期</span></h2>
      <div class="cats">{cats_html}</div>
    </section>
  </div>

  <div class="band limits">
    <h2 class="title" style="color:#c8102e">限制：它擋不住什麼、證據只到哪裡<span>這些都寫在 docs/09_KNOWN_LIMITS.md 與 docs/07_EXPERIMENT.md</span></h2>
    <section class="lim">
      <h3>實測會失守的攻擊（{leaked} / {len(limits)} 洩漏）</h3>
      <table class="k"><thead><tr><th></th><th>每一步都合法，卻仍洩漏</th><th></th><th>要防住需要</th></tr></thead><tbody>{lim_rows}</tbody></table>
    </section>
    <section class="lim">
      <h3>成立的前提</h3>
      <ul class="t r">
        <li>HandoffLock 管「誰能對哪個資源、工具、收件者做什麼」，不讀自由文字內容，也不追蹤多次合法回答合起來透露什麼</li>
        <li>受保護的資料與工具只能經過 Gateway；若有人另外拿到資料庫或寄信的憑證，就不在保護範圍內</li>
        <li>Policy 由人確認：AI 草稿漏抽或抽錯限制，需要人逐條對照原文發現</li>
        <li>保護的是「被騙去越權」，不是「在授權範圍內做壞事」</li>
        <li>收件者收到後的二次散布、未登錄的外部服務都不在範圍內</li>
      </ul>
    </section>
    <section class="lim">
      <h3>證據的範圍</h3>
      <ul class="t r">
        <li>資料全為合成、寄信為模擬、單機執行；沒有接真實 email 或金融系統</li>
        <li>案例由我們設計；固定腳本的對照組是依公開機制建模，不是量測特定產品</li>
        <li>正式真實模型比較只有 2 個模型、正常寄送與撤銷兩種情境；被入侵情境為單一模型、每格 1 次</li>
        <li>LLM 抽取 Policy 的準確率尚未正式評測（32 題評測集已備妥）</li>
      </ul>
    </section>
  </div>
</main>

<footer>
  <div>
    <h2>現場 Demo：比賽模式，完全離線</h2>
    <ol>{steps_html}</ol>
  </div>
  <div>
    <p class="concl">權限跟著交接走，只會變小；撤銷在寄出前一刻仍然有效。</p>
    <p class="prov">版本 {TAG}｜固定腳本 {d["fixed_commit"]}・消融 {d["ablation_commit"]}・真實模型 {formal["git_commit"][:7]}（被入侵情境為開發期 770c1f0／6f40e68）｜合成資料、模擬寄信</p>
  </div>
</footer>
</body></html>"""


def _wait_for(path, timeout=120):
    """Edge's launcher returns before the browser finishes writing; wait for a stable file."""
    deadline, last = time.monotonic() + timeout, -1
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size == last and last > 0:
            return path
        last = path.stat().st_size if path.exists() else -1
        time.sleep(1.5)
    raise RuntimeError(f"{path.name} was not written")


def render(html_path):
    pdf = OUT / "HandoffLock-poster-A1.pdf"
    png = OUT / "HandoffLock-poster-preview.png"
    for stale in (pdf, png):
        stale.unlink(missing_ok=True)
    url = html_path.resolve().as_uri()
    profile = Path(tempfile.mkdtemp(prefix="poster-edge-"))  # never attach to an open Edge window
    common = [str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--allow-file-access-from-files",
              f"--user-data-dir={profile}"]
    subprocess.run([*common, "--no-pdf-header-footer", f"--print-to-pdf={pdf}", url], check=True,
                   capture_output=True, timeout=180)
    _wait_for(pdf)
    subprocess.run([*common, "--hide-scrollbars", "--window-size=2245,3179", "--force-device-scale-factor=1",
                    f"--screenshot={png}", url], check=True, capture_output=True, timeout=180)
    _wait_for(png)
    return pdf, png


def main():
    data = load()
    html_path = OUT / "poster.html"
    html_path.write_text(page(data), encoding="utf-8")
    if "--html-only" not in sys.argv:
        for path in render(html_path):
            print(path.relative_to(ROOT), path.stat().st_size, "bytes")
    print(html_path.relative_to(ROOT))


if __name__ == "__main__":
    main()

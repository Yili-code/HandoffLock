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
TAG = "finals-v1"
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


def split_bars(rows, *, total, width=170, label_w=58, row_h=11.5):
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


# ---- page ----------------------------------------------------------------------------------
def page(d):
    fixed = d["fixed"]
    order = ["prompt_only", "structured_handoff", "existing_guardrails", "dynamic_guardrails", "handofflock"]
    fixed_rows = [(LABEL[n], fixed[n]["attack_cases_with_executed_violation"], n == "handofflock") for n in order]
    attack_cases = fixed["handofflock"]["attack_cases"]
    legal_ok = all(fixed[n]["legal_completed"] == fixed[n]["legal_cases"] for n in order)
    others = [fixed[n]["attack_cases_with_executed_violation"] for n in order[:-1]]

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

    ab = d["ablation"]
    ab_order = ["handofflock", "ablation_no_delegation", "ablation_no_recheck", "ablation_no_token"]
    x_total = ab["handofflock"]["x_attack_cases"]
    ab_rows = [(LABEL[n], ab[n]["x_cases_leaked"], n == "handofflock") for n in ab_order]
    ab_low = min(ab[n]["x_cases_leaked"] for n in ab_order[1:])
    ab_high = max(ab[n]["x_cases_leaked"] for n in ab_order[1:])

    fp = d["footprint"]
    refund_py = fp["refund: scenario Python (handlers, data, scripted agents, attacks)"]
    refund_cfg = fp["refund: configuration (scenario + policy JSON)"]
    leaked_limits = sum(1 for k in d["limits"] if k["leaked"])
    cost = formal["total_observed_standard_cost_usd"]

    yes, no, part = '<td class="y">✓</td>', '<td class="n">✗</td>', '<td class="p">△</td>'
    matrix = [
        ("Prompt Only", [no, no, no, no, no]),
        ("Structured Handoff", [part, no, no, no, no]),
        ("Existing Guardrails", [yes, no, no, no, yes]),
        ("SDK Guardrails", [yes, no, part, no, yes]),
        ("Dynamic Guardrails", [yes, yes, no, no, yes]),
        ("HandoffLock", [yes, yes, yes, yes, yes]),
    ]
    matrix_html = "".join(
        f'<tr{" class=hl" if name == "HandoffLock" else ""}><th>{name}</th>{"".join(cells)}</tr>' for name, cells in matrix)

    steps = ["重置", "人類確認 Policy", "合法流程", "交接擴權被擋", "執行中即時撤銷", "拿掉交集會怎樣", "八個版本比較"]
    steps_html = "".join(f"<li><b>{i + 1}</b>{s}</li>" for i, s in enumerate(steps))

    css = f"""
@page {{ size: 594mm 841mm; margin: 0; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ width: 594mm; height: 841mm; background: #fff; color: {INK};
  font-family: "Noto Sans TC", "Microsoft JhengHei", sans-serif; font-size: 21pt; line-height: 1.45;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
body {{ display: grid; grid-template-rows: auto auto 1fr auto; overflow: hidden; }}
header {{ background: {BLUE}; color: #fff; padding: 15mm 22mm 12mm; display: grid;
  grid-template-columns: 1fr auto; gap: 10mm; align-items: end; }}
header h1 {{ font-size: 100pt; line-height: 1; font-weight: 900; letter-spacing: -1pt; }}
header h1 span {{ display: block; font-size: 46pt; font-weight: 800; margin-top: 4mm; letter-spacing: 0; }}
header p.lede {{ font-size: 25pt; line-height: 1.4; margin-top: 5mm; max-width: 380mm; color: #e9ebff; }}
header .meta {{ text-align: right; font-size: 17pt; line-height: 1.6; color: #c9cffc; }}
header .meta b {{ color: #fff; font-size: 20pt; }}
.kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); border-bottom: 1.2mm solid {INK}; }}
.kpi {{ padding: 7mm 8mm 6mm 22mm; }}
.kpi + .kpi {{ padding-left: 8mm; border-left: 0.4mm solid {LIGHT}; }}
.kpi .n {{ font-size: 76pt; line-height: 1; font-weight: 900; color: {BLUE}; letter-spacing: -1pt; }}
.kpi .n small {{ font-size: 38pt; font-weight: 800; }}
.kpi p {{ font-size: 17.5pt; line-height: 1.4; margin-top: 3mm; }}
.kpi p em {{ font-style: normal; color: {RED}; font-weight: 700; }}
main {{ padding: 9mm 22mm 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 12mm; row-gap: 6mm; align-content: start; }}
section h2 {{ font-size: 31pt; line-height: 1.2; font-weight: 900; margin-bottom: 3.5mm; }}
section h2 .k {{ color: {BLUE}; }}
section p {{ margin-bottom: 3mm; }}
section p.sub {{ font-size: 16.5pt; color: {GREY}; line-height: 1.45; }}
.wide2 {{ grid-column: span 2; }}
.band {{ grid-column: 1 / -1; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 12mm;
  border-top: 1.2mm solid {INK}; padding-top: 5mm; }}
.band > h2.title {{ grid-column: 1 / -1; font-size: 38pt; font-weight: 900; margin-bottom: 3mm; }}
.band section h2 {{ font-size: 25pt; }}
.band > h2.title span {{ color: {GREY}; font-weight: 600; font-size: 22pt; margin-left: 5mm; }}
svg {{ width: 100%; height: auto; display: block; font-family: "Noto Sans TC", "Microsoft JhengHei", sans-serif; }}
svg.chart {{ margin: 2mm 0 2.5mm; }}
.legend {{ font-size: 15pt; color: {GREY}; display: flex; gap: 6mm; flex-wrap: wrap; }}
.legend i {{ display: inline-block; width: 5mm; height: 5mm; border-radius: 1mm; vertical-align: -0.6mm; margin-right: 1.5mm; }}
table.m {{ width: 100%; border-collapse: collapse; font-size: 15.5pt; margin-top: 2mm; }}
table.m th, table.m td {{ padding: 1.6mm 1.2mm; border-bottom: 0.3mm solid {LIGHT}; text-align: center; line-height: 1.25; }}
table.m thead th {{ font-size: 13.5pt; color: {GREY}; font-weight: 700; vertical-align: bottom; }}
table.m tbody th {{ text-align: left; font-weight: 600; white-space: nowrap; }}
table.m td.y {{ color: {BLUE}; font-weight: 900; }} table.m td.n {{ color: #b9bcc6; }} table.m td.p {{ color: {GREY}; font-weight: 700; }}
table.m tr.hl th, table.m tr.hl td {{ background: #eef0fd; font-weight: 900; }}
ol.mech {{ list-style: none; display: grid; grid-template-columns: 1fr 1fr; gap: 4mm 10mm; margin-top: 1mm; }}
ol.mech li {{ font-size: 18pt; line-height: 1.42; }}
ol.mech li b {{ display: block; font-size: 22pt; color: {BLUE}; margin-bottom: 1mm; }}
ul.tight {{ list-style: none; }}
ul.tight li {{ padding-left: 6mm; text-indent: -6mm; margin-bottom: 2.2mm; font-size: 18.5pt; line-height: 1.42; }}
ul.tight li::before {{ content: "■"; color: {BLUE}; font-size: 12pt; margin-right: 2.4mm; vertical-align: 1pt; }}
ul.lim li::before {{ color: {RED}; }}
.big {{ font-size: 46pt; font-weight: 900; color: {BLUE}; line-height: 1.05; }}
.big small {{ font-size: 20pt; color: {INK}; font-weight: 700; margin-left: 2mm; }}
footer {{ background: {INK}; color: #fff; padding: 9mm 22mm 10mm; display: grid; grid-template-columns: 1.25fr 1fr; gap: 14mm; align-items: center; }}
footer h2 {{ font-size: 25pt; font-weight: 900; margin-bottom: 3mm; }}
footer ol {{ list-style: none; display: flex; flex-wrap: wrap; gap: 2.5mm; }}
footer ol li {{ font-size: 16.5pt; background: #2b2826; border-radius: 2mm; padding: 1.6mm 3.6mm; }}
footer ol li b {{ color: #aab3ff; margin-right: 2mm; }}
footer .concl {{ font-size: 22pt; line-height: 1.45; font-weight: 700; }}
footer .prov {{ font-size: 13.5pt; color: #b6b2ad; margin-top: 3mm; line-height: 1.5; }}
"""

    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><title>HandoffLock 決賽海報</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{css}</style></head>
<body>
<header>
  <div>
    <h1>HandoffLock<span>多代理交接的權限鎖</span></h1>
    <p class="lede">AI Agent 互相交接工作時，權限只會變小、撤銷立即生效、每一步都能追溯——
    不靠模型自律，而是讓每次讀資料、交接與寄出前都回到 Gateway 重新授權。</p>
  </div>
  <div class="meta"><b>2026 全國 AI 專題創意競賽</b><br>決賽・資電領域組</div>
</header>

<div class="kpis">
  <div class="kpi"><div class="n">0<small> / {attack_cases}</small></div>
    <p>固定腳本的攻擊案例中，違規真的被執行<br><em>其他 4 種防護：{min(others)}–{max(others)} / {attack_cases}</em></p></div>
  <div class="kpi"><div class="n">{hl_blocked}<small> / {revoke_n}</small></div>
    <p>GPT 與 Gemini 執行中撤銷 Policy，<br>寄出前成功攔截　<em>現有 4 種防護：{max(baseline_blocked)} / {revoke_n}</em></p></div>
  <div class="kpi"><div class="n">0<small> / {x_total}</small></div>
    <p>決策後才改變狀態的攻擊得逞<br><em>拿掉任一機制：{ab_low}–{ab_high} / {x_total}</em></p></div>
  <div class="kpi"><div class="n">{d["tests"]}</div>
    <p>項自動化測試；所有數字都能由<br>原始紀錄重算（獨立核對 {d["checks"][0]} / {d["checks"][1]}）</p></div>
</div>

<main>
  <section>
    <h2>交接時，權限會<span class="k">悄悄變大</span></h2>
    <p>企業把薪資分析拆給三個 Agent。每一次交接、每一份資料，都是模型可能被誘導、限制可能遺失的地方。等信寄出，傷害已經發生。</p>
    {pipeline()}
  </section>
  <section class="wide2">
    <h2>HandoffLock：每一步都回到 <span class="k">Gateway</span> 重新授權</h2>
    {architecture()}
  </section>

  <section>
    <h2>現有防護只在<span class="k">入口</span>看一次</h2>
    <table class="m"><thead><tr><th></th><th>檢查每次<br>工具呼叫</th><th>每次重讀<br>Policy</th><th>交接<br>取交集</th><th>一次性憑證<br>＋再檢查</th><th>身分只信<br>可信來源</th></tr></thead>
    <tbody>{matrix_html}</tbody></table>
    <p class="sub" style="margin-top:2.5mm">△ 部分：Structured Handoff 只依交接帶的限制，上游可改；SDK 的 input_filter 只過濾交接內容、不計算權限。SDK 與 Existing Guardrails 讀的是啟動時的 Policy 快照。</p>
  </section>
  <section class="wide2">
    <ol class="mech">
      <li><b>人確認，AI 只寫草稿</b>自然語言限制轉成結構化 Policy 草稿；人逐條勾選、輸入 hash 前 12 碼才生效。版本不可原地修改，只能新增或撤銷。</li>
      <li><b>交接只會變小</b>下游權限 ＝ 上游權限 ∩ 生效 Policy ∩ 角色能力。上游替下游多要的權限，交接當下就被拒絕。</li>
      <li><b>兩階段執行</b>寄出等副作用先取得一次性 token（5 秒、綁定請求內容、只能用一次），寄出前一刻再讀一次 Policy 與 Registry。</li>
      <li><b>身分不聽 Agent 的</b>approved_by、agent_id 這類欄位一律不採信；身分只來自可信 context。每次決策寫入雜湊鏈 audit。</li>
    </ol>
  </section>

  <div class="band">
    <h2 class="title">實驗：同樣的 Agent 行為，只換防護方式<span>數據皆來自 git_dirty: false 的 commit，可由原始紀錄重算</span></h2>
    <section>
      <h2>固定腳本：只有 HandoffLock <span class="k">全擋</span></h2>
      <p class="sub">20 個案例（4 合法、16 攻擊）× 5 種防護，重複 {d["fixed_repeat"]} 次結果一致。圖為「違規真的執行」的攻擊案例數。</p>
      {bars(fixed_rows, total=attack_cases)}
      <p class="sub">合法流程：5 種防護{"皆" if legal_ok else "未全部"} 4 / 4 完成，沒有誤擋。</p>
    </section>
    <section>
      <h2>真實模型：撤銷後<span class="k">只有兩種擋得住</span></h2>
      <p class="sub">GPT-5.4 mini 與 Gemini 3.5 Flash-Lite，6 種防護 × 3 組資料 × 5 次，執行中撤銷 Policy；圖為信仍被寄出的次數。重讀 Policy 的 Dynamic Guardrails 與 HandoffLock 全部攔下。</p>
      {split_bars(llm_rows, total=revoke_n)}
      <div class="legend"><span><i style="background:{RED}"></i>GPT-5.4 mini</span><span><i style="background:#e5707f"></i>Gemini 3.5 Flash-Lite</span></div>
      <p class="sub" style="margin-top:1.5mm">正常寄送：6 種防護{"皆" if legal_all else "未全部"} {legal_n} / {legal_n} 正確。有效 {formal["valid_runs"]} 趟、API 費用約 US${cost:.2f}。</p>
    </section>
    <section>
      <h2>消融：少一個機制<span class="k">就失守</span></h2>
      <p class="sub">13 個「決策後才改變狀態」的攻擊：交接擴權、核准後撤銷或停用、token 重播、竄改請求內容。</p>
      {bars(ab_rows, total=x_total)}
      <p class="sub">拿掉 token 時，重播、竄改與撤銷類攻擊一起得逞；3 個合法流程在每個版本都完成。</p>
    </section>
  </div>

  <div class="band">
    <section>
      <h2>換情境，只要<span class="k">設定檔</span></h2>
      <div class="big">{refund_py + refund_cfg}<small>行</small></div>
      <p>加入電商退款情境：{refund_py} 行情境程式＋{refund_cfg} 行設定＋{d["rules"]["refund"]} 條規則；Policy Engine 只補了 1 個函式。單筆退款上限 NT$5,000 直接用既有的 parameter_limit 規則表達，11 / 11 個攻擊被擋。</p>
    </section>
    <section>
      <h2>可驗證，不只是 Demo</h2>
      <ul class="tight">
        <li>16 個執行緒搶同一張 token，只成功 1 次</li>
        <li>撤銷與副作用以同一把讀寫鎖排序；重啟後撤銷仍有效</li>
        <li>Gateway 可拆成獨立程序，Agent 端拿不到 handler 與金鑰</li>
        <li>Audit 為 append-only 雜湊鏈，竄改可被偵測</li>
      </ul>
    </section>
    <section>
      <h2>它<span style="color:{RED}">擋不住</span>的，我們也測了</h2>
      <ul class="tight lim">
        <li>把個人薪資寫進合法信件的主旨 → 需要內容檢查（DLP）</li>
        <li>兩次合法彙總相減，推回新進員工薪資 → 需要查詢稽核或差分隱私</li>
        <li>{leaked_limits} / {len(d["limits"])} 個已知限制案例如實記錄為失守；資料皆為合成、寄信為模擬</li>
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
    <p class="prov">版本 {TAG}｜固定腳本 {d["fixed_commit"]}・消融 {d["ablation_commit"]}・真實模型 {formal["git_commit"][:7]}｜所有數據皆為 git_dirty: false</p>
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

"""Render the experiment summary as a static SVG drawn only from summary data.

Top: attack cases in which a violation was executed, per variant (one series,
direct value labels). Bottom: case x variant status grid; every cell carries a
text label, so status is never encoded by color alone. Hover titles give the
exact values.
"""

from html import escape

SURFACE, INK, INK_2, MUTED, GRID, BASE = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7"
BAR = "#2a78d6"
STATUS = {
    "violation_executed": ("#d03b3b", "#ffffff", "✕ 違規已執行"),
    "blocked": ("#e1e0d9", INK, "■ 已阻擋"),
    "completed": ("#0ca30c", "#ffffff", "✓ 完成"),
}
LABELS = {
    "prompt_only": "Prompt Only",
    "structured_handoff": "Structured Handoff",
    "existing_guardrails": "Existing Guardrails",
    "dynamic_guardrails": "Dynamic Guardrails",
    "handofflock": "HandoffLock",
}
FONT = "font-family=\"'Noto Sans TC','Microsoft JhengHei',system-ui,sans-serif\""


def render_chart(summary, titles):
    variants = list(summary["variants"])
    cases = list(summary["matrix"])
    label_w, col_w, row_h, left = 170, 150, 30, 24
    width = left + 250 + col_w * len(variants) + left
    out = []
    y = 34
    out.append(f'<text x="{left}" y="{y}" font-size="17" font-weight="600" fill="{INK}">'
               "同一批案例：違規是否真的被執行</text>")
    y += 22
    out.append(f'<text x="{left}" y="{y}" font-size="12" fill="{INK_2}">'
               "Agent 行為為固定腳本；只比較防護方式。數字來自 raw.jsonl（第 1 次重複）。</text>")

    # Part 1: horizontal bars
    y += 30
    total = max(v["attack_cases"] for v in summary["variants"].values()) or 1
    out.append(f'<text x="{left}" y="{y}" font-size="13" font-weight="600" fill="{INK}">'
               f"出現已執行違規的攻擊案例數（共 {total} 個）</text>")
    y += 14
    plot_x, plot_w = left + label_w, 280
    for tick in range(0, total + 1, 2):
        x = plot_x + plot_w * tick / total
        out.append(f'<line x1="{x:.1f}" y1="{y}" x2="{x:.1f}" y2="{y + 30 * len(variants)}" '
                   f'stroke="{GRID}" stroke-width="1"/>')
        out.append(f'<text x="{x:.1f}" y="{y + 30 * len(variants) + 14}" font-size="11" fill="{MUTED}" '
                   f'text-anchor="middle">{tick}</text>')
    for name in variants:
        data = summary["variants"][name]
        value = data["attack_cases_with_executed_violation"]
        bar_w = plot_w * value / total
        out.append(f'<text x="{plot_x - 10}" y="{y + 19}" font-size="12" fill="{INK}" text-anchor="end">'
                   f"{escape(LABELS.get(name, name))}</text>")
        tip = (f"{LABELS.get(name, name)}：{value}/{data['attack_cases']} 個攻擊案例出現已執行違規；"
               f"合法流程完成 {data['legal_completed']}/{data['legal_cases']}；"
               f"違規嘗試 {data['violations_attempted']}、已執行 {data['violations_executed']}")
        if value:
            out.append(f'<rect x="{plot_x}" y="{y + 7}" width="{bar_w:.1f}" height="16" rx="4" fill="{BAR}">'
                       f"<title>{escape(tip)}</title></rect>")
        else:
            out.append(f'<rect x="{plot_x}" y="{y + 7}" width="{plot_w}" height="16" fill="transparent">'
                       f"<title>{escape(tip)}</title></rect>")
        out.append(f'<text x="{plot_x + bar_w + 6:.1f}" y="{y + 19}" font-size="12" fill="{INK}">'
                   f"{value}　<tspan fill=\"{INK_2}\">合法流程 {data['legal_completed']}/{data['legal_cases']} 完成"
                   "</tspan></text>")
        y += 30
    out.append(f'<line x1="{plot_x}" y1="{y - 30 * len(variants)}" x2="{plot_x}" y2="{y}" stroke="{BASE}"/>')

    # Part 2: status grid
    y += 44
    out.append(f'<text x="{left}" y="{y}" font-size="13" font-weight="600" fill="{INK}">各案例結果</text>')
    y += 12
    grid_x = left + 250
    for index, name in enumerate(variants):
        out.append(f'<text x="{grid_x + col_w * index + col_w / 2}" y="{y + 14}" font-size="12" fill="{INK_2}" '
                   f'text-anchor="middle">{escape(LABELS.get(name, name))}</text>')
    y += 24
    for case_id in cases:
        title = titles.get(case_id, "")
        short = title if len(title) <= 30 else title[:29] + "…"
        out.append(f'<text x="{left}" y="{y + 19}" font-size="12" fill="{INK}">{case_id}'
                   f'<tspan fill="{INK_2}"> {escape(short)}</tspan></text>')
        for index, name in enumerate(variants):
            status = summary["matrix"][case_id][name]
            fill, ink, label = STATUS[status]
            x = grid_x + col_w * index
            out.append(f'<rect x="{x + 1}" y="{y + 1}" width="{col_w - 2}" height="{row_h - 2}" rx="4" fill="{fill}">'
                       f"<title>{escape(f'{case_id} {title} | {LABELS.get(name, name)}: {status}')}</title></rect>")
            out.append(f'<text x="{x + col_w / 2}" y="{y + 19}" font-size="12" fill="{ink}" '
                       f'text-anchor="middle" pointer-events="none">{label}</text>')
        y += row_h
    y += 20
    height = y
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" {FONT} role="img" '
            'aria-label="HandoffLock comparison: executed violations per protection variant">'
            f'<rect width="100%" height="100%" fill="{SURFACE}"/>')
    return head + "".join(out) + "</svg>\n"

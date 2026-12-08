"""Lay out the Ignite Desk architecture as SVG; render it to PNG with headless Chrome.

Keep it true: update this file in the same change as the architecture.

    python docs/architecture/draw.py architecture.svg
    chrome --headless=new --hide-scrollbars --force-device-scale-factor=1.5 \
        --window-size=2460,1400 --screenshot=docs/architecture/architecture.png \
        file:///<absolute path>/architecture.svg
"""
import sys
from html import escape

W, H, TOP = 2460, 1330, 70
STYLE = {
    "base": ("#ffffff", "#334155", "#0f172a"),
    "brain": ("#fef3c7", "#b45309", "#451a03"),
    "guard": ("#fee2e2", "#b91c1c", "#450a0a"),
    "ext": ("#e0e7ff", "#4f46e5", "#1e1b4b"),
    "store": ("#dcfce7", "#047857", "#022c22"),
    "sched": ("#f1f5f9", "#475569", "#0f172a"),
    "planned": ("#ffffff", "#9ca3af", "#6b7280"),
}
ARROW = {"exec": "#b91c1c", "data": "#4f46e5", "sched": "#475569", "eval": "#047857", "brain": "#b45309"}
out = []


def group(x, y, w, h, title):
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.5"/>')
    out.append(f'<text x="{x + 14}" y="{y + 24}" class="g">{escape(title)}</text>')


def box(x, y, w, h, lines, style="base"):
    fill, stroke, ink = STYLE[style]
    dash = ' stroke-dasharray="7 5"' if style == "planned" else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{fill}" stroke="{stroke}" stroke-width="2"{dash}/>')
    line_h = 19
    start = y + h / 2 - (len(lines) - 1) * line_h / 2 + 5
    for i, text in enumerate(lines):
        cls = "t" if i == 0 else "s"
        out.append(f'<text x="{x + w / 2}" y="{start + i * line_h}" class="{cls}" fill="{ink}" text-anchor="middle">{escape(text)}</text>')


def arrow(points, kind, label=None, at=None, both=False):
    color = ARROW[kind]
    pts = " ".join(f"{px},{py}" for px, py in points)
    start = f' marker-start="url(#s-{kind})"' if both else ""
    out.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.2" marker-end="url(#e-{kind})"{start}/>')
    if label:
        lx, ly = at
        out.append(f'<text x="{lx}" y="{ly}" class="l" fill="{color}">{escape(label)}</text>')


# ---------------------------------------------------------------- column A
box(30, 40, 250, 50, ["Operator"], "ext")
group(30, 120, 250, 330, "Dashboard · React + Vite")
box(45, 160, 220, 60, ["Chat · Analyse", "Analyse = same brain, no send"])
box(45, 235, 220, 90, ["Agent workbench", "journal · positions", "evaluation panel"])
box(45, 340, 220, 95, ["Execution dialog", "draft → confirm", "→ token"])
box(30, 480, 250, 90, ["FastAPI · REST + SSE", "bound to 127.0.0.1"])
group(30, 610, 250, 640, "Scheduler · New York time")
box(45, 650, 220, 85, ["Cycle", "session open + every N min", "skipped when idle"], "sched")
box(45, 745, 220, 85, ["Position manager · 60 s", "sync · daily-loss close", "record_close (P/L, R)"], "sched")
box(45, 840, 220, 85, ["Session flatten · 60 s", "flat from 16:30 NY", "ignores kill switch"], "guard")
box(45, 935, 220, 65, ["Daily evaluation", "17:30 NY"], "sched")
box(45, 1010, 220, 55, ["Draft expiry · 60 s"], "sched")
box(45, 1075, 220, 85, ["Watches · 60 s", "crossed level wakes", "one early cycle"], "sched")
box(45, 1175, 220, 60, ["Phase 3 next", "reports · reflection"], "planned")

# ---------------------------------------------------------------- column B
group(330, 140, 430, 600, "One brain · LLMHarness")
box(345, 180, 400, 95, ["AgentEngine → Orchestrator", "cycle · watch wake · dashboard Analyse", "entry needs a matching, replayed draft"], "brain")
box(345, 295, 400, 60, ["UnifiedChatAgent (chat turns)", "enters only via trade_decide"], "brain")
box(345, 405, 250, 120, ["LLMHarness", "tool loop", "step / tool / time budgets"], "brain")
box(615, 405, 130, 120, ["LLM provider", "chain", "OpenAI-", "compatible"], "ext")
box(345, 580, 400, 140, ["Decision · strict JSON schema", "cycle answer or chat trade_decide", "LONG · SHORT · NO_TRADE · WAIT · CLOSE", "thesis · evidence · lots · SL · TP", "watch above / below · day plan"], "brain")

# ---------------------------------------------------------------- column C
group(815, 140, 470, 690, "Tool layer")
box(850, 180, 420, 100, ["permission_allowed (fail-closed)", "read · prepare · execute · mode · kill switch", "autonomy 0–2 · operator run: read + prepare only"], "guard")
box(850, 305, 420, 165, ["Read tools", "account · positions · quote · bars", "spec · market_structure", "news_calendar · news_headlines · knowledge_cards", "position_list · position_history"])
box(850, 490, 420, 85, ["Prepare tools", "forecast_run · analysis_run (Kronos: evidence, no side)", "draft_create (sized from its stop) · draft_evaluate · risk_evaluate"])
box(850, 595, 420, 95, ["Execute tools", "modify · close: the LLM manages its trades", "no entry tool: entries are decisions"])
box(850, 705, 420, 60, ["plan_replay (odds) · setup_check (closed bars)"])
box(850, 775, 420, 45, ["next: pending orders (awaiting approval)"], "planned")

# ---------------------------------------------------------------- column D
group(1320, 140, 530, 720, "Single execution path")
box(1335, 180, 500, 60, ["Draft · the LLM's side, stop, target · expires"])
box(1335, 260, 500, 85, ["execute_draft (UI token: your confirmed proposal)", "execute_draft_autonomous (agent decision)"])
box(1335, 365, 500, 240, [
    "gateway.validate — guards",
    "session window · trades per day · kill switch",
    "mode + shadow (agent only)",
    "news blackout · daily loss · position caps",
    "risk % per trade · portfolio risk · min R:R",
    "spread ≤ 0.15 ATR · stop ≥ 3× spread · lot step",
    "SL/TP sides · margin",
], "guard")
box(1335, 625, 500, 95, ["gateway.place", "send · bind ticket · verify SL/TP", "repair once, else flatten"], "guard")
box(1335, 740, 500, 100, ["gateway.modify / close", "a stop never widens", "closes always allowed"], "guard")

# ---------------------------------------------------------------- column E
box(1900, 260, 520, 100, ["Kronos worker", "local HTTP · probabilistic forecasts"], "ext")
box(1900, 470, 520, 150, ["MT5 terminal", "via MT5 MCP server (Streamable HTTP)", "quotes · bars · calendar · news", "orders · positions · deal history"], "ext")

# legend
lx, ly = 1900, 660
out.append(f'<rect x="{lx}" y="{ly}" width="520" height="200" rx="12" fill="#ffffff" stroke="#cbd5e1"/>')
out.append(f'<text x="{lx + 16}" y="{ly + 28}" class="g">Legend</text>')
items = [("brain", "LLM: decides"), ("guard", "guard: the LLM cannot change it"), ("ext", "outside process"),
         ("store", "SQLite state"), ("sched", "scheduled job"), ("planned", "planned (next phases)")]
for i, (style, text) in enumerate(items):
    fill, stroke, _ = STYLE[style]
    cx, cy = lx + 16 + (i % 2) * 250, ly + 48 + (i // 2) * 48
    dash = ' stroke-dasharray="6 4"' if style == "planned" else ""
    out.append(f'<rect x="{cx}" y="{cy}" width="34" height="24" rx="5" fill="{fill}" stroke="{stroke}" stroke-width="2"{dash}/>')
    out.append(f'<text x="{cx + 44}" y="{cy + 17}" class="s" fill="#0f172a">{escape(text)}</text>')

# ---------------------------------------------------------------- bottom row
group(330, 990, 720, 240, "SQLite (WAL) · local")
box(345, 1035, 220, 170, ["Decision journal", "audit · events", "every decision,", "NO_TRADE included"], "store")
box(580, 1035, 220, 170, ["config (guards)", "drafts · replays", "settings"], "store")
box(815, 1035, 220, 170, ["orders", "id = decision id", "agent_positions", "initial risk · P/L · R"], "store")
group(1080, 990, 1340, 240, "Evaluation · earned autonomy")
box(1095, 1035, 300, 170, ["Outcomes in R", "per decision"], "store")
box(1415, 1035, 300, 170, ["Baselines", "no-trade · follow-Kronos", "random · trend rule", "after costs"], "store")
box(1735, 1035, 300, 170, ["Execution ladder", "shadow → demo → live", "auto-demote", "operator promotes"], "guard")
box(2055, 1035, 350, 170, ["Planned", "Strategy Tester loop", "several seeds per test"], "planned")

# ---------------------------------------------------------------- arrows
arrow([(155, 90), (155, 120)], "brain")
arrow([(155, 450), (155, 480)], "brain", both=True)
arrow([(280, 525), (318, 525), (318, 325), (345, 325)], "brain")
# dashboard Analyse: Kronos measures, then the cycle's brain decides in operator mode
arrow([(280, 545), (310, 545), (310, 258), (345, 258)], "brain")
arrow([(265, 692), (300, 692), (300, 227), (345, 227)], "sched", "tick", (304, 640))
# a crossed watch joins the same tick (one early cycle)
out.append('<polyline points="265,1117 306,1117 306,692 300,692" fill="none" stroke="#475569" stroke-width="2.2" stroke-dasharray="6 4"/>')
arrow([(470, 355), (470, 405)], "brain")
arrow([(745, 227), (765, 227), (765, 385), (560, 385), (560, 405)], "brain")
arrow([(595, 465), (615, 465)], "brain", both=True)
arrow([(420, 525), (420, 580)], "brain")
# harness -> gate -> tools
arrow([(560, 525), (560, 550), (790, 550), (790, 230), (850, 230)], "data", "tool calls", (640, 543))
out.append('<polyline points="850,240 830,240 830,760" fill="none" stroke="#4f46e5" stroke-width="2.2"/>')
for y in (387, 532, 642):
    arrow([(830, y), (850, y)], "data")
out.append('<polyline points="830,760 850,760" fill="none" stroke="#9ca3af" stroke-width="2.2" stroke-dasharray="6 4"/>')
# read tools -> externals
arrow([(1270, 330), (1288, 330), (1288, 115), (1890, 115), (1890, 310), (1900, 310)], "data", "read: MT5 + Kronos", (1500, 107))
arrow([(1890, 310), (1890, 520), (1900, 520)], "data")
# prepare -> draft
arrow([(1270, 532), (1298, 532), (1298, 210), (1335, 210)], "exec")
# decision -> execution
arrow([(545, 720), (545, 885), (1308, 885), (1308, 302), (1335, 302)], "exec", "LONG/SHORT matched to its own draft", (580, 877))
arrow([(1585, 240), (1585, 260)], "exec")
arrow([(1585, 345), (1585, 365)], "exec")
arrow([(1585, 605), (1585, 625)], "exec")
# execute tools + scheduler -> management
arrow([(1270, 642), (1316, 642), (1316, 790), (1335, 790)], "exec")
out.append('<polyline points="265,787 290,787 290,905 1316,905 1316,800" fill="none" stroke="#475569" stroke-width="2.2"/>')
out.append('<polyline points="265,882 290,882" fill="none" stroke="#475569" stroke-width="2.2"/>')
out.append('<text x="580" y="925" class="l" fill="#475569">daily-loss · flat-by closes</text>')
# gateway -> MT5
arrow([(1835, 672), (1878, 672), (1878, 590), (1900, 590)], "exec")
out.append('<polyline points="1835,790 1878,790 1878,672" fill="none" stroke="#b91c1c" stroke-width="2.2"/>')
# decision -> journal
arrow([(380, 720), (380, 1035)], "brain", "journal", (388, 975))
# config + ladder -> validate
out.append('<polyline points="690,1035 690,965 1855,965" fill="none" stroke="#047857" stroke-width="2.2"/>')
arrow([(1885, 1035), (1885, 950), (1855, 950), (1855, 485), (1835, 485)], "eval", "limits + execution_mode", (1690, 957))
# outcomes chain
arrow([(1035, 1120), (1095, 1120)], "eval")
arrow([(1395, 1120), (1415, 1120)], "eval")
arrow([(1715, 1120), (1735, 1120)], "eval")
arrow([(45, 787), (20, 787), (20, 1255), (925, 1255), (925, 1205)], "sched", "closes → P/L and R", (700, 1248))
arrow([(45, 967), (10, 967), (10, 1280), (1565, 1280), (1565, 1205)], "sched", "nightly report", (1200, 1273))

svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H + TOP}" viewBox="0 0 {W} {H + TOP}">
<style>
 text {{ font-family: 'Segoe UI', Arial, sans-serif; }}
 .t {{ font-size: 16px; font-weight: 700; }}
 .s {{ font-size: 14px; }}
 .g {{ font-size: 15px; font-weight: 700; fill: #475569; }}
 .l {{ font-size: 13px; font-weight: 600; }}
 .h {{ font-size: 26px; font-weight: 800; fill: #0f172a; }}
 .h2 {{ font-size: 15px; fill: #475569; }}
</style>
<defs>
{"".join(f'<marker id="e-{k}" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker><marker id="s-{k}" markerWidth="10" markerHeight="10" refX="1" refY="5" orient="auto"><path d="M10,0 L0,5 L10,10 z" fill="{c}"/></marker>' for k, c in ARROW.items())}
</defs>
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="30" y="38" class="h">Ignite Desk — architecture</text>
<text x="400" y="38" class="h2">The LLM decides · deterministic guards bound it · one brain, one tool gate, one execution path · day trading only (flat before the 17:00 New York rollover)</text>
<g transform="translate(0,{TOP})">
{chr(10).join(out)}
</g>
</svg>"""
open(sys.argv[1], "w", encoding="utf-8").write(svg)

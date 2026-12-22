"""Generate the Factor-AI architecture diagram.

Four tiers, top to bottom: Amazon Bedrock AgentCore (the Runtime that hosts
the Coordinator, with Memory, Gateway and the Cedar policy engine), the Strands
agents, the Financial-Guardrail & Telemetry Harness every model call passes
through, and the managed AWS services (Bedrock Knowledge Bases on S3 Vectors and Aurora pgvector,
plus hallucination and drift monitoring with Bedrock evaluation jobs and
EventBridge).

Keeps the original look (white background, solid-fill rounded boxes with drop
shadows, "~ " title prefixes, color emojis and italic sublabels).

Usage:
    python scripts/generate_diagram.py    # rewrites docs/legal.png

Emojis are composited with Pillow because matplotlib cannot render the
color-bitmap NotoColorEmoji font directly.
"""

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import io

# ── palette (sampled from the original docs/legal.png) ───────────────
WHITE      = "#FFFFFF"
BLACK      = "#1A1A1A"
ORANGE     = "#E07407"   # supervisor / bedrock
GREEN      = "#309341"   # risk analysis
AMBER      = "#EDC263"   # cross-reference
PURPLE     = "#40299B"   # knowledge base
# harness family (distinct but in the same saturated register)
CRIMSON    = "#C0392B"   # circuit breaker
TEAL       = "#0E8174"   # budget / loop / guarded model
INDIGO     = "#3B3F9E"   # phoenix
SQUID_INK  = "#232F3E"   # AgentCore tier header
SHADOW     = "#BDBDBD"
DASH_GREY  = "#9E9E9E"
GREY_TEXT  = "#555555"

EMOJI_FONT = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"
DPI = 130

# collected as (data_x_right_anchor, data_y_center, char, target_px)
_emoji_queue = []


def add_shadow(ax, x, y, w, h, radius):
    sh = FancyBboxPatch(
        (x + 0.05, y - 0.06), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=SHADOW, edgecolor="none", zorder=1, alpha=0.55,
    )
    ax.add_patch(sh)


def draw_box(ax, x, y, w, h, title, sublabel=None, *,
             fill=ORANGE, edge=BLACK, text_color=WHITE,
             title_size=11, sub_size=7.6, radius=0.04,
             emoji=None, shadow=True, prefix="~ ", lw=1.6):
    if shadow:
        add_shadow(ax, x, y, w, h, radius)
    box = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fill, edgecolor=edge, linewidth=lw, zorder=2,
    )
    ax.add_patch(box)

    title_txt = f"{prefix}{title}"
    if sublabel:
        t = ax.text(x + w / 2, y + h * 0.66, title_txt,
                    ha="center", va="center", fontsize=title_size,
                    fontweight="bold", color=text_color, zorder=4)
        ax.text(x + w / 2, y + h * 0.28, sublabel,
                ha="center", va="center", fontsize=sub_size,
                fontstyle="italic", color=text_color, zorder=4)
    else:
        t = ax.text(x + w / 2, y + h / 2, title_txt,
                    ha="center", va="center", fontsize=title_size,
                    fontweight="bold", color=text_color, zorder=4)

    if emoji:
        # anchor emoji just right of the box title block, vertically centred
        cy = y + h * 0.66 if sublabel else y + h / 2
        _emoji_queue.append((t, cy, emoji, title_size))


def arrow(ax, x1, y1, x2, y2, color=BLACK, lw=1.5):
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle="-|>", color=color, lw=lw,
                                shrinkA=0, shrinkB=0), zorder=1)


def elbow(ax, x1, y1, x2, y2, color=BLACK, lw=1.5):
    """Vertical-then-horizontal-then-vertical connector."""
    ymid = (y1 + y2) / 2
    ax.plot([x1, x1], [y1, ymid], color=color, lw=lw, zorder=1, solid_capstyle="round")
    ax.plot([x1, x2], [ymid, ymid], color=color, lw=lw, zorder=1, solid_capstyle="round")
    arrow(ax, x2, ymid, x2, y2, color, lw)


def dashed_container(ax, x, y, w, h, label=None, label_color=BLACK):
    box = FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.06",
        facecolor="none", edgecolor=DASH_GREY, linewidth=1.3,
        linestyle=(0, (6, 4)), zorder=0,
    )
    ax.add_patch(box)


def header(ax, cx, y, label, color=BLACK):
    ax.text(cx, y, label, ha="center", va="center", fontsize=10.5,
            fontweight="bold", color=color, zorder=5,
            bbox=dict(boxstyle="round,pad=0.35", facecolor=WHITE,
                      edgecolor=color, linewidth=1.4))


# ── build figure ──────────────────────────────────────────────────────
# Every arrow below starts on one box (or container header) and ends on
# another; none may end in empty space.
FIG_W, FIG_H = 10.6, 20.05
fig, ax = plt.subplots(figsize=(FIG_W, FIG_H))
fig.patch.set_facecolor(WHITE)
fig.subplots_adjust(left=0, right=1, bottom=0, top=1)  # no outer margin
ax.set_facecolor(WHITE)
ax.set_xlim(0, FIG_W)
ax.set_ylim(0, FIG_H)
ax.axis("off")
CX = FIG_W / 2

# title
ax.text(CX, 19.65, "FACTOR-AI", ha="center", va="center",
        fontsize=24, fontweight="bold", color=BLACK)
ax.text(CX, 19.23, "Agentic AI Legal Due Diligence Platform",
        ha="center", va="center", fontsize=12.5, color=GREY_TEXT)

# user / client
draw_box(ax, 3.7, 18.45, 3.2, 0.55, "User / Dashboard / API",
         fill=WHITE, text_color=BLACK, title_size=11.5,
         prefix="", emoji="👤", radius=0.05)
arrow(ax, CX, 18.45, CX, 18.02)

# four equal columns shared by every tier
COL_W, COL_GAP = 2.0, 0.5
COL_X = [0.55 + i * (COL_W + COL_GAP) for i in range(4)]
COL_CX = [x + COL_W / 2 for x in COL_X]
ROW_W = COL_X[3] + COL_W - COL_X[0]

# ── tier 0: Amazon Bedrock AgentCore ─────────────────────────────────
dashed_container(ax, 0.3, 14.65, 10.0, 3.35)
header(ax, CX, 17.83, "AMAZON BEDROCK AGENTCORE", SQUID_INK)

cy, ch = 16.0, 1.3
agentcore_boxes = [
    ("AgentCore\nMemory", "Stores each session's\nconversation turns.", PURPLE, WHITE, "💾"),
    ("AgentCore\nRuntime", "Hosts the Coordinator;\none microVM per session.", ORANGE, WHITE, "⚡"),
    ("AgentCore\nGateway", "MCP tools for the corpus,\nserved by Lambda.", TEAL, WHITE, "🔧"),
    ("Policy\nEngine", "Cedar rules allow or\ndeny each tool call.", CRIMSON, WHITE, "🛡️"),
]
for x0, (title, sub, fill, text_color, emoji) in zip(COL_X, agentcore_boxes):
    draw_box(ax, x0, cy, COL_W, ch, title, sub, fill=fill, text_color=text_color,
             title_size=10.5, sub_size=7.2, emoji=emoji)

cmid = cy + ch / 2
# the Runtime reads and writes Memory and calls Gateway; the policy engine gates Gateway
arrow(ax, COL_X[1], cmid, COL_X[0] + COL_W, cmid, SQUID_INK)
arrow(ax, COL_X[1] + COL_W, cmid, COL_X[2], cmid, SQUID_INK)
arrow(ax, COL_X[3], cmid, COL_X[2] + COL_W, cmid, SQUID_INK)

# observability bar spans all four columns
oy, oh = 15.0, 0.6
draw_box(ax, COL_X[0], oy, ROW_W, oh,
         "AgentCore Observability — traces, logs and metrics to CloudWatch",
         fill=WHITE, text_color=BLACK, title_size=9.6, prefix="",
         emoji="🔭", radius=0.05)
arrow(ax, COL_CX[1], cy, COL_CX[1], oy + oh, SQUID_INK)

# AgentCore Runtime runs the Strands agents below
arrow(ax, CX, 14.65, CX, 14.27, ORANGE)
ax.text(CX + 0.15, 14.46, "Runtime runs the Coordinator", ha="left", va="center",
        fontsize=7.6, fontstyle="italic", color="#B35A00")

# ── tier 1: agents ───────────────────────────────────────────────────
dashed_container(ax, 0.3, 9.85, 10.0, 4.4)
header(ax, CX, 14.08, "MULTI-AGENT CONTRACT ANALYSIS", ORANGE)

coord_y = 12.65
draw_box(ax, 1.9, coord_y, 6.8, 1.0,
         "Coordinator Agent (Strands SDK)",
         "Plans the batch, delegates to the specialist\nagents, and assembles the report.",
         fill=ORANGE, text_color=WHITE, title_size=12, emoji="🎯")
arrow(ax, CX, 13.85, CX, coord_y + 1.0, ORANGE)

ay, ah = 10.1, 1.3
agents = [
    ("Ingestion\nAgent", "Parses PDF, DOCX, TXT\nand chunks provisions.", GREEN, WHITE, "📄"),
    ("Analysis\nAgent", "Detects, scores risk,\nfinds gaps, compares.", AMBER, BLACK, "🔍"),
    ("Knowledge\nAgent", "Searches the corpus,\ndomains, citations.", PURPLE, WHITE, "📚"),
    ("Reporting\nAgent", "Builds the risk report;\nExcel and HTML export.", TEAL, WHITE, "📊"),
]
for x0, (title, sub, fill, text_color, emoji) in zip(COL_X, agents):
    draw_box(ax, x0, ay, COL_W, ah, title, sub, fill=fill, text_color=text_color,
             title_size=10.5, sub_size=7.2, emoji=emoji)
for tx in COL_CX:
    elbow(ax, CX, coord_y, tx, ay + ah, ORANGE)

# agents -> harness: every model call goes through the guardrail
arrow(ax, CX, 9.85, CX, 9.42, INDIGO)
ax.text(CX + 0.15, 9.64, "every model call", ha="left", va="center",
        fontsize=7.6, fontstyle="italic", color=INDIGO)

# ── tier 2: guardrail harness ────────────────────────────────────────
dashed_container(ax, 0.3, 5.75, 10.0, 3.65)
header(ax, CX, 9.23, "FINANCIAL-GUARDRAIL & TELEMETRY HARNESS", INDIGO)

hy, hh = 7.35, 1.3
harness = [
    ("Budget\nTracker", "Per-session token cost\n(\\$3 / \\$15 per 1M).", TEAL, "💰"),
    ("Circuit\nBreaker", "Hard-halts on budget\nor loop breach.", CRIMSON, "🛑"),
    ("Loop\nDetector", "Sliding-window catch of\nrepeated reasoning.", TEAL, "🔁"),
    ("Arize\nPhoenix", "Trace UI and per-step\ntoken audit (OTLP).", INDIGO, "📡"),
]
for x0, (title, sub, fill, emoji) in zip(COL_X, harness):
    draw_box(ax, x0, hy, COL_W, hh, title, sub, fill=fill, text_color=WHITE,
             title_size=10.5, sub_size=7.2, emoji=emoji)

mid = hy + hh / 2
# budget and loop state feed the breaker
arrow(ax, COL_X[0] + COL_W, mid, COL_X[1], mid, INDIGO)
arrow(ax, COL_X[2], mid, COL_X[1] + COL_W, mid, INDIGO)

# guarded model bar spans all four columns, so every vertical arrow lands on it
gy, gh = 6.1, 0.6
draw_box(ax, COL_X[0], gy, ROW_W, gh,
         "GuardedBedrockModel — checks the breaker before every call",
         fill=TEAL, text_color=WHITE, title_size=10, prefix="",
         emoji="🔒", radius=0.05)
# the breaker gates the call; token-usage spans flow up to Phoenix
arrow(ax, COL_CX[1], hy, COL_CX[1], gy + gh, INDIGO)
arrow(ax, COL_CX[3], gy + gh, COL_CX[3], hy, INDIGO)
ax.text(COL_CX[1] + 0.12, (hy + gy + gh) / 2, "allow / halt", ha="left", va="center",
        fontsize=7.4, fontstyle="italic", color=INDIGO)
ax.text(COL_CX[3] + 0.12, (hy + gy + gh) / 2, "token spans", ha="left", va="center",
        fontsize=7.4, fontstyle="italic", color=INDIGO)

# ── Amazon Bedrock ───────────────────────────────────────────────────
by, bh = 4.55, 0.7
draw_box(ax, 2.9, by, 4.8, bh, "Amazon Bedrock",
         fill=ORANGE, text_color=WHITE, title_size=14, prefix="",
         emoji="☁️", radius=0.05)
arrow(ax, CX, gy, CX, by + bh, ORANGE)
arrow(ax, CX, by, CX, 4.17, ORANGE)

# ── tier 3: managed corpus + hallucination monitoring ────────────────
dashed_container(ax, 0.3, 0.35, 10.0, 3.8)
header(ax, CX, 3.98, "CONTRACT CORPUS & HALLUCINATION MONITORING", GREEN)

my, mh = 2.0, 1.3
monitoring = [
    ("Knowledge\nBases", "S3 Vectors, or Aurora\npgvector with images.", PURPLE, WHITE, "🗄️"),
    ("Evaluation\nJobs", "Judge model scores each\nanswer's faithfulness.", ORANGE, WHITE, "🩺"),
    ("Amazon\nEventBridge", "Collects results and\nroutes every event.", INDIGO, WHITE, "⏱️"),
    ("Audit Log\n+ Alerts", "CloudWatch Logs; SNS\nemails reviewers.", CRIMSON, WHITE, "🔔"),
]
for x0, (title, sub, fill, text_color, emoji) in zip(COL_X, monitoring):
    draw_box(ax, x0, my, COL_W, mh, title, sub, fill=fill, text_color=text_color,
             title_size=10.5, sub_size=7.2, emoji=emoji)

mmid = my + mh / 2
# evaluation jobs query the knowledge base; results flow on to review
arrow(ax, COL_X[1], mmid, COL_X[0] + COL_W, mmid, GREEN)
arrow(ax, COL_X[1] + COL_W, mmid, COL_X[2], mmid, GREEN)
arrow(ax, COL_X[2] + COL_W, mmid, COL_X[3], mmid, GREEN)

# drift policy bar: where "hallucination" and "drift" are defined
py_, ph = 0.75, 0.6
draw_box(ax, COL_X[0], py_, ROW_W, ph,
         "Drift policy — hallucination rate, faithfulness floor, drop vs. baseline",
         fill=WHITE, text_color=BLACK, title_size=9.4, prefix="",
         emoji="📏", radius=0.05)
arrow(ax, COL_CX[2], py_ + ph, COL_CX[2], my, GREEN)
ax.text(COL_CX[2] + 0.12, (my + py_ + ph) / 2, "applied to every run", ha="left",
        va="center", fontsize=7.4, fontstyle="italic", color="#1F6B2D")

# ── render + composite emojis with Pillow ────────────────────────────
fig.canvas.draw()
renderer = fig.canvas.get_renderer()
H = int(fig.bbox.height)

buf = io.BytesIO()
fig.savefig(buf, dpi=DPI, facecolor=WHITE, format="png")
plt.close(fig)
buf.seek(0)
canvas = Image.open(buf).convert("RGBA")
scale = canvas.height / H  # savefig dpi vs display dpi

# NotoColorEmoji only ships a 109px strike
base_font = ImageFont.truetype(EMOJI_FONT, 109)


def render_emoji(char, target_px):
    layer = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text((8, 8), char, font=base_font, embedded_color=True)
    bbox = layer.getbbox()
    if not bbox:
        return None
    glyph = layer.crop(bbox)
    ratio = target_px / max(glyph.size)
    return glyph.resize(
        (max(1, int(glyph.width * ratio)), max(1, int(glyph.height * ratio))),
        Image.LANCZOS,
    )


for text_obj, data_cy, char, fontsize in _emoji_queue:
    ext = text_obj.get_window_extent(renderer)  # display px, origin bottom-left
    target = int(fontsize * DPI / 72 * 1.35)
    glyph = render_emoji(char, target)
    if glyph is None:
        continue
    px_right = ext.x1 * scale
    cy_disp = (ext.y0 + ext.y1) / 2.0
    py_center = (H - cy_disp) * scale
    paste_x = int(px_right + 6 * scale)
    paste_y = int(py_center - glyph.height / 2)
    canvas.alpha_composite(glyph, (paste_x, paste_y))

output_path = Path(__file__).resolve().parent.parent / "docs" / "legal.png"
canvas.save(output_path)
print("Saved docs/legal.png", canvas.size)

"""Build the final-presentation deck from the result files (every number on the slides is read from them).

Usage (from the repository root):  pip install python-pptx  &&  python slides/make_deck.py
Writes slides/CSE572_Group31_Final_Presentation.pptx.
"""

from __future__ import annotations

import json
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "slides" / "CSE572_Group31_Final_Presentation.pptx"

INK = RGBColor(0x1B, 0x24, 0x30)      # dominant dark (title, conclusion, text)
AMBER = RGBColor(0xE0, 0x95, 0x2B)    # accent: the "review highlight"
TEAL = RGBColor(0x2E, 0x7D, 0x76)     # secondary: the full agent in charts
MUTED = RGBColor(0x5B, 0x65, 0x73)
TINT = RGBColor(0xF1, 0xF3, 0xF6)     # card background
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GRID = RGBColor(0xDD, 0xE1, 0xE6)
SOFT = RGBColor(0xB8, 0xC4, 0xD2)     # light text on dark
HEAD, BODY = "Cambria", "Calibri"
W, H = Inches(13.333), Inches(7.5)
MX = Inches(0.6)
TEAM = "Hira Naseer · Pranathi Akula · Samhitha Harish · Vidya Shree Gaduputi"
NAMES = {"b1_static": "B1 static analysis", "b3_diff_llm": "B3 diff-only LLM", "b4_context_llm": "B4 LLM + repo",
         "full": "Full agent", "no_requirements": "– requirement check", "no_execution": "– code execution",
         "no_ranking": "– ranking"}


def load() -> dict:
    j = lambda p: json.loads((ROOT / p).read_text())  # noqa: E731
    return {"rev": j("results/review/summary.json"), "ana": j("results/analysis/analysis.json"),
            "inj": j("results/injected/summary.json")}


# --- drawing helpers ---------------------------------------------------------------------------

def text(slide, x, y, w, h, runs, *, size=16, color=INK, font=BODY, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP, name=None, spacing=None):
    """A text box. ``runs`` is a string, or a list of paragraphs; a paragraph is a string or a list of
    (text, {size, color, bold, font, italic}) runs."""
    box = slide.shapes.add_textbox(x, y, w, h)
    if name:
        box.name = name
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    paras = [runs] if isinstance(runs, str) else runs
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        if spacing:
            p.space_after = Pt(spacing)
        for t, o in ([(para, {})] if isinstance(para, str) else para):
            r = p.add_run()
            r.text = t
            f = r.font
            f.size = Pt(o.get("size", size))
            f.bold = o.get("bold", bold)
            f.italic = o.get("italic", False)
            f.name = o.get("font", font)
            f.color.rgb = o.get("color", color)
    return box


def card(slide, x, y, w, h, fill=TINT, name=None):
    s = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, w, h)
    s.adjustments[0] = 0.06
    s.fill.solid()
    s.fill.fore_color.rgb = fill
    s.line.fill.background()
    s.shadow.inherit = False
    if name:
        s.name = name
    return s


def dot(slide, x, y, d, label, fill=AMBER, color=INK, size=16):
    s = slide.shapes.add_shape(MSO_SHAPE.OVAL, x, y, d, d)
    s.fill.solid()
    s.fill.fore_color.rgb = fill
    s.line.fill.background()
    s.shadow.inherit = False
    tf = s.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = label
    r.font.size, r.font.bold, r.font.name, r.font.color.rgb = Pt(size), True, BODY, color
    return s


def background(slide, color):
    f = slide.background.fill
    f.solid()
    f.fore_color.rgb = color


def header(slide, kicker, title, n, total):
    text(slide, MX, Inches(0.45), Inches(10), Inches(0.3), kicker.upper(), size=12, color=AMBER, bold=True,
         name="Kicker")
    text(slide, MX, Inches(0.75), W - 2 * MX, Inches(0.8), title, size=28, font=HEAD, bold=True, name="Title")
    text(slide, W - MX - Inches(3), H - Inches(0.45), Inches(3), Inches(0.25), f"{n} / {total}", size=10,
         color=MUTED, align=PP_ALIGN.RIGHT, name="Page")
    text(slide, MX, H - Inches(0.45), Inches(8), Inches(0.25), "CSE 572 Final · Automated Code-Review Agent",
         size=10, color=MUTED, name="Footer")


def stat(slide, x, y, w, value, label, *, color=INK, vsize=40, lsize=14, lcolor=MUTED):
    text(slide, x, y, w, Inches(0.75), value, size=vsize, color=color, bold=True, font=HEAD)
    text(slide, x, y + Pt(vsize * 1.3), w, Inches(0.9), label, size=lsize, color=lcolor)


def bar_chart(slide, x, y, w, h, cats, vals, colors, *, fmt='0.00', title=None, vmax=None):
    data = CategoryChartData()
    data.categories = cats
    data.add_series("value", vals)
    gf = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, x, y, w, h, data)
    ch = gf.chart
    ch.has_legend = False
    ch.font.size, ch.font.name, ch.font.color.rgb = Pt(13), BODY, INK
    if title:
        ch.has_title = True
        ch.chart_title.text_frame.text = title
        tp = ch.chart_title.text_frame.paragraphs[0]
        tp.runs[0].font.size, tp.runs[0].font.bold, tp.runs[0].font.name = Pt(14), True, BODY
        tp.runs[0].font.color.rgb = INK
    else:
        ch.has_title = False
    plot = ch.plots[0]
    plot.gap_width = 45
    plot.has_data_labels = True
    dl = plot.data_labels
    dl.number_format, dl.number_format_is_linked = fmt, False
    dl.position = XL_LABEL_POSITION.OUTSIDE_END
    dl.font.size, dl.font.name, dl.font.color.rgb = Pt(13), BODY, INK
    ser = plot.series[0]
    for i, c in enumerate(colors):
        pt = ser.points[i]
        pt.format.fill.solid()
        pt.format.fill.fore_color.rgb = c
        pt.format.line.fill.background()
    va, ca = ch.value_axis, ch.category_axis
    va.has_major_gridlines = True
    va.major_gridlines.format.line.color.rgb = GRID
    va.format.line.fill.background()
    va.tick_labels.font.size, va.tick_labels.font.color.rgb = Pt(11), MUTED
    va.tick_labels.number_format, va.tick_labels.number_format_is_linked = fmt.replace(".00", ".0"), False
    va.minimum_scale = 0
    if vmax:
        va.maximum_scale = vmax
    ca.format.line.color.rgb = GRID
    ca.tick_labels.font.size, ca.tick_labels.font.color.rgb = Pt(13), INK
    ca.reverse_order = True  # first category at the top
    va.crosses = va.crosses  # keep default crossing
    return gf


# --- slides --------------------------------------------------------------------------------------

def build(d: dict) -> Presentation:
    rev, ana, inj = d["rev"], d["ana"], d["inj"]
    S = rev["systems"]
    I = inj["systems"]  # noqa: E741
    total = 8
    prs = Presentation()
    prs.slide_width, prs.slide_height = W, H
    blank = prs.slide_layouts[6]

    # 1. Title -----------------------------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, INK)
    text(s, MX, Inches(1.6), Inches(11), Inches(0.4), "CSE 572 DATA MINING · FINAL PRESENTATION · GROUP 31",
         size=14, color=AMBER, bold=True)
    text(s, MX, Inches(2.1), Inches(11.5), Inches(1.9),
         ["Automated Code-Review Agent", "for Agent-Generated Pull Requests"], size=46, color=WHITE, font=HEAD, bold=True)
    text(s, MX, Inches(4.3), Inches(11.5), Inches(0.9),
         f"A tool-using reviewer that checks requirements, runs code and verifies its own claims, "
         f"evaluated on {rev['prs_compared']} held-out PRs with {inj['faults']} injected faults",
         size=20, color=SOFT)
    text(s, MX, Inches(6.2), Inches(11.5), Inches(0.4), TEAM, size=16, color=WHITE)
    s.notes_slide.notes_text_frame.text = (
        "Intro (about 15 s). Introduce the team. Since the oral check we built the whole review agent, ran it and "
        "four comparison systems on the held-out PRs, and measured recall with injected faults.")

    # 2. Problem + recap ------------------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    header(s, "The problem", "AI agents write PRs faster than people review them", 2, total)
    stat(s, MX, Inches(1.85), Inches(4.2), "932,791",
         "agent-authored PRs across 116,211 GitHub repositories (AIDev, to Aug 2025)", vsize=54)
    risks = [("Defects", "Logic errors and insecure code that tests or reading the diff can miss"),
             ("Requirement drift", "The code runs but does not do what the issue asked"),
             ("Needless complexity", "Extra paths that cost review time and add nothing")]
    for i, (t, b) in enumerate(risks):
        y = Inches(1.85) + i * Inches(1.05)
        card(s, Inches(5.3), y, Inches(7.43), Inches(0.9))
        dot(s, Inches(5.5), y + Inches(0.2), Inches(0.5), str(i + 1))
        text(s, Inches(6.2), y + Inches(0.12), Inches(6.3), Inches(0.35), t, size=17, bold=True)
        text(s, Inches(6.2), y + Inches(0.47), Inches(6.3), Inches(0.35), b, size=14, color=MUTED)
    card(s, MX, Inches(5.3), W - 2 * MX, Inches(1.25), fill=TINT)
    text(s, MX + Inches(0.3), Inches(5.45), W - 2 * MX - Inches(0.6), Inches(1.0), [
        [("Dataset (from the oral check). ", {"bold": True}),
         ("100 agent-authored Python PRs, one per repository, from AIDev-pop; 80 development / 20 evaluation, "
          "no repository overlap. Human review comments are held out from every system.", {})],
        [("Question. ", {"bold": True}),
         ("Does checking requirements, running code and verifying claims find more real problems than "
          "simpler reviewers, without flooding the human reviewer?", {})]], size=15, spacing=4)
    s.notes_slide.notes_text_frame.text = (
        "Problem (about 30 s). Agents open PRs at scale and review is the bottleneck. Three risks. Existing review "
        "automation reads the diff of human-written changes; none checks the change against its requirement or "
        "runs it. Recap of the dataset from the oral check in one sentence.")

    # 3. What we built since the oral check ---------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    header(s, "Since the oral check", "All five steps of the agent are now built and run", 3, total)
    steps = [("Context", "Requirement + diff with line numbers"),
             ("Requirements", "Extract them with quotes; judge satisfied, violated or unclear"),
             ("Defect analysis", "Read, search, and run its own tests at head and base (sandboxed)"),
             ("Complexity", "Radon complexity change, duplication, 1–5 maintainability"),
             ("Verify and rank", "Drop unquoted claims, re-check each one, merge, sort")]
    cw, gap = Inches(2.3), Inches(0.183)
    for i, (t, b) in enumerate(steps):
        x = MX + i * (cw + gap)
        card(s, x, Inches(1.85), cw, Inches(2.4))
        dot(s, x + Inches(0.2), Inches(2.05), Inches(0.5), str(i + 1), fill=TEAL, color=WHITE)
        text(s, x + Inches(0.2), Inches(2.7), cw - Inches(0.4), Inches(0.4), t, size=16, bold=True)
        text(s, x + Inches(0.2), Inches(3.15), cw - Inches(0.4), Inches(0.95), b, size=13, color=MUTED)
    text(s, MX, Inches(4.55), Inches(6), Inches(0.35), "Compared against", size=17, bold=True)
    text(s, MX, Inches(4.95), Inches(6), Inches(1.6), [
        [("B1 ", {"bold": True}), ("static analysis only (ruff, bandit)", {})],
        [("B3 ", {"bold": True}), ("same model, diff only", {})],
        [("B4 ", {"bold": True}), ("same model + repository tools, no execution", {})],
        [("Ablations ", {"bold": True}), ("without requirement check, execution, or ranking", {})]], size=15, spacing=3)
    text(s, Inches(7.0), Inches(4.55), Inches(5.7), Inches(0.35), "Setup", size=17, bold=True)
    text(s, Inches(7.0), Inches(4.95), Inches(5.73), Inches(1.6), [
        "Qwen3-Coder-30B-A3B (4-bit) on one RTX 4090",
        "Same model and settings for every LLM system",
        f"3 runs per system on {rev['prs_compared']} evaluation PRs",
        "No evaluation PR used for tuning; code and model hashes frozen"], size=15, spacing=3)
    s.notes_slide.notes_text_frame.text = (
        "What we built (about 35 s). At the oral check only defect detection existed. Now all five steps run. Step 3 "
        "lets the model read the repo and write and run its own tests at both versions in a no-network sandbox. "
        "Step 5 is a second look: every model claim is re-checked against the surrounding code. All LLM systems use "
        "the same local model, so differences come from the method. One evaluation PR could not be fetched.")

    # 4. How we measured recall without labels ------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    header(s, "New evaluation", "No human labels, so we injected faults at known spots", 4, total)
    flow = [("Pick an added line", "Non-test Python, visible in the diff"),
            ("Alter it", "< → <=, and → or, drop not / await, ±1 index, return None"),
            ("All systems review", "The altered PR; tools and tests see the fault"),
            ("Subtract a control", "Spot already flagged on the unaltered PR? Not counted")]
    fw, fg = Inches(2.85), Inches(0.21)
    for i, (t, b) in enumerate(flow):
        x = MX + i * (fw + fg)
        card(s, x, Inches(1.85), fw, Inches(1.9))
        dot(s, x + Inches(0.2), Inches(2.05), Inches(0.5), str(i + 1))
        text(s, x + Inches(0.2), Inches(2.7), fw - Inches(0.4), Inches(0.4), t, size=16, bold=True)
        text(s, x + Inches(0.2), Inches(3.1), fw - Inches(0.4), Inches(0.6), b, size=13, color=MUTED)
    stat(s, MX, Inches(4.2), Inches(2.6), str(inj["faults"]), f"faults in {inj['prs']} PRs that add logic")
    stat(s, Inches(3.5), Inches(4.2), Inches(2.6), "±5 lines", "a defect finding in the same file counts as located")
    stat(s, Inches(6.4), Inches(4.2), Inches(2.6), "Control", "run-1 review of the unaltered PR removes chance hits")
    card(s, Inches(9.4), Inches(4.2), Inches(3.33), Inches(1.75), fill=TINT)
    text(s, Inches(9.6), Inches(4.35), Inches(2.95), Inches(1.95), [
        [("Detected", {"bold": True}), (" = located and not in the control.", {})],
        [("Recall", {"bold": True}), (" = detected / faults, with a bootstrap CI over PRs; McNemar for paired "
                                      "comparisons.", {})]], size=14, spacing=6)
    s.notes_slide.notes_text_frame.text = (
        "Evaluation (about 35 s). Precision and recall need reference labels we do not have. Fault injection gives us "
        "defects whose location we know. The control matters: a system that reports a lot will sometimes land near the "
        "fault by chance, so a location it already flagged before we altered the code does not count. "
        "Faults are synthetic and some may not change behavior, so this is a lower bound on recall, and it says "
        "nothing about precision.")

    # 5. Recall result ------------------------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    order = [k for k in ("full", "no_requirements", "no_execution", "no_ranking", "b4_context_llm", "b3_diff_llm",
                         "b1_static") if k in I]
    best_base = max(("b1_static", "b3_diff_llm", "b4_context_llm"), key=lambda k: I[k]["recall"])
    f, b = I["full"], I[best_base]
    p = inj["mcnemar_full_vs"][best_base]["p"]
    nr = I["no_ranking"]
    if b["detected"] > f["detected"]:
        title = "Simpler LLM reviewers found more injected faults than the full agent"
    elif b["detected"] < f["detected"]:
        title = f"The full agent found the most injected faults ({f['detected']} of {inj['faults']})"
    else:
        title = "The full agent and the best baseline found the same number of faults"
    header(s, "Result 1 · recall on injected faults", title, 5, total)
    bar_chart(s, MX, Inches(1.75), Inches(7.6), Inches(4.9), [NAMES[k] for k in order], [I[k]["recall"] for k in order],
              [TEAL if k == "full" else (SOFT if k.startswith("no_") else MUTED) for k in order],
              fmt="0%", title=f"Recall: detected / {inj['faults']} injected faults in {inj['prs']} PRs",
              vmax=max(0.1, min(1.0, max(I[k]["recall"] for k in order) + 0.1)))
    x0 = Inches(8.6)
    stat(s, x0, Inches(1.85), Inches(4.1), f"{b['recall']:.0%}",
         f"best baseline, {NAMES[best_base]}\n95% CI {b['recall_ci95'][0]:.0%}–{b['recall_ci95'][1]:.0%}", vsize=44)
    stat(s, x0, Inches(3.3), Inches(4.1), f"{f['recall']:.0%}",
         f"full agent\n95% CI {f['recall_ci95'][0]:.0%}–{f['recall_ci95'][1]:.0%}", color=TEAL, vsize=44)
    text(s, x0, Inches(4.75), Inches(4.1), Inches(1.9), [
        f"Before ranking the agent detected {nr['detected']}; the verifier then dropped "
        f"{max(0, nr['detected'] - f['detected'])} real faults.",
        f"Full vs. {NAMES[best_base]}: McNemar p = {p:.2f}. Static analysis alone: {I['b1_static']['detected']}."],
        size=14, color=MUTED, spacing=6)
    s.notes_slide.notes_text_frame.text = (
        f"Result 1 (about 45 s). This is not the result we hypothesized. {NAMES[best_base]} detected {b['detected']} of "
        f"{inj['faults']} faults ({b['recall']:.0%}), the full agent {f['detected']} ({f['recall']:.0%}). The difference is "
        f"not significant (p = {p:.2f}) and the intervals are wide, but the direction is clear. The ablations explain it: "
        f"without ranking the agent detected {nr['detected']}, so the verification step removes real faults along with "
        "noise. Static analysis catches none of these logic faults, which is why an LLM reviewer is useful at all.")

    # 6. Volume and ranking ------------------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    fun = ana["full_funnel"]
    rej = fun["verdict_reject"] / (fun["verdict_keep"] + fun["verdict_reject"])
    header(s, "Result 2 · what the reviewer has to read",
           f"Verification cuts output from {S['no_ranking']['findings_per_pr']:.1f} to "
           f"{S['full']['findings_per_pr']:.1f} findings per PR", 6, total)
    order = ["no_ranking", "b3_diff_llm", "b4_context_llm", "full", "no_requirements", "no_execution", "b1_static"]
    bar_chart(s, MX, Inches(1.75), Inches(7.6), Inches(4.9), [NAMES[k] for k in order],
              [S[k]["findings_per_pr"] for k in order],
              [TEAL if k == "full" else (SOFT if k.startswith("no_") else MUTED) for k in order],
              fmt="0.0", title="Findings per PR (evaluation split, 3 runs)")
    stat(s, x0, Inches(1.85), Inches(4.1), f"{rej:.0%}",
         f"of the model's own claims rejected by the verifier ({fun['verdict_reject']} of "
         f"{fun['verdict_keep'] + fun['verdict_reject']})", color=TEAL, vsize=48)
    tm = ana["type_mix"]
    b3req = tm["b3_diff_llm"].get("requirement_mismatch", 0) / sum(tm["b3_diff_llm"].values())
    stat(s, x0, Inches(3.55), Inches(4.1), f"{b3req:.0%}",
         "of B3's findings are requirement claims, unchecked against code", vsize=36)
    text(s, x0, Inches(5.1), Inches(4.1), Inches(1.5),
         f"{ana['stability']['full']['empty_reviews']} of {ana['stability']['full']['reviews']} full-agent reviews "
         f"report nothing, against {ana['stability']['b3_diff_llm']['empty_reviews']} for B3.",
         size=14, color=MUTED)
    s.notes_slide.notes_text_frame.text = (
        "Result 2 (about 35 s). Recall alone is not enough: a reviewer that reports everything is useless. Before "
        "ranking the agent proposes many candidates, mostly from the complexity step. The verifier rejects most of the "
        "model's own claims, so the final report is short. We cannot measure precision without labels; this is volume.")

    # 7. Cost, stability, complexity ----------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, WHITE)
    header(s, "Other findings", "Cheap enough for every PR, but unstable across runs", 7, total)
    c = ana["complexity"]
    cards3 = [
        (f"{S['full']['median_seconds']:.0f} s", "median per PR for the full agent",
         f"{S['full']['tokens_per_pr'] / 1000:.0f}k tokens and {S['full']['tool_calls_per_pr']:.0f} tool calls per PR, "
         f"against {S['b3_diff_llm']['median_seconds']:.1f} s for the diff-only LLM. Local GPU, no API cost."),
        (f"{ana['stability']['full']['mean_jaccard']:.2f}", "run-to-run overlap of findings (Jaccard)",
         f"B3: {ana['stability']['b3_diff_llm']['mean_jaccard']:.2f}. Tool use takes different paths each run, "
         "so a single run misses things another run finds."),
        (f"ρ = {c['spearman_rating_vs_changed_lines']:.2f}".replace("-", "−"), "model maintainability rating vs. PR size",
         (f"Rating vs. complexity increase ρ = {c['spearman_rating_vs_cc_delta']:.2f}; size and complexity "
          f"themselves ρ = {c['spearman_cc_delta_vs_changed_lines']:.2f}. The rating mostly tracks size.").replace("= -", "= −"))]
    cw, gap = Inches(3.85), Inches(0.39)
    for i, (v, l, body) in enumerate(cards3):
        x = MX + i * (cw + gap)
        card(s, x, Inches(1.9), cw, Inches(3.0))
        text(s, x + Inches(0.3), Inches(2.15), cw - Inches(0.6), Inches(0.8), v, size=44, bold=True, font=HEAD,
             color=TEAL if i == 0 else INK)
        text(s, x + Inches(0.3), Inches(3.05), cw - Inches(0.6), Inches(0.7), l, size=16, bold=True)
        text(s, x + Inches(0.3), Inches(3.85), cw - Inches(0.6), Inches(2.4), body, size=14, color=MUTED)
    s.notes_slide.notes_text_frame.text = (
        "Other findings (about 30 s). Cost is small next to a human review. Stability is low for every LLM system, "
        "which argues for running more than once or treating findings as suggestions. For complexity we had no human "
        "ratings; the model's rating mostly follows PR size, so H3 stays open.")

    # 8. Conclusion ---------------------------------------------------------------------------------
    s = prs.slides.add_slide(blank)
    background(s, INK)
    text(s, MX, Inches(0.6), Inches(11), Inches(0.35), "FINAL FINDINGS", size=14, color=AMBER, bold=True)
    text(s, MX, Inches(1.0), Inches(12), Inches(0.9), "What we learned", size=36, color=WHITE, font=HEAD, bold=True)
    take = [
        ("Recall", f"Repository tools help most: {NAMES[best_base]} found {b['detected']} of {inj['faults']} faults "
                   f"({b['recall']:.0%}), the full agent {f['detected']} ({f['recall']:.0%}), static analysis "
                   f"{I['b1_static']['detected']}."),
        ("Trade-off", f"Verification cut output from {S['no_ranking']['findings_per_pr']:.1f} to "
                      f"{S['full']['findings_per_pr']:.1f} findings per PR, but also dropped real faults "
                      f"({nr['detected']} → {f['detected']} detected): less noise, less recall."),
        ("Limits", f"Synthetic faults, {inj['faults']} of them in {inj['prs']} PRs; no human labels, so no precision; "
                   "low run-to-run stability; one 4-bit local model."),
        ("Next", "Keep test-backed claims through verification; human labels for precision; a larger model; "
                 "the review-time study.")]
    for i, (t, body) in enumerate(take):
        y = Inches(2.15) + i * Inches(1.1)
        dot(s, MX, y + Inches(0.05), Inches(0.5), str(i + 1))
        text(s, MX + Inches(0.75), y, Inches(1.6), Inches(0.6), t, size=20, bold=True, color=WHITE)
        text(s, MX + Inches(2.4), y + Inches(0.04), Inches(9.7), Inches(0.95), body, size=16, color=SOFT)
    text(s, MX, H - Inches(0.75), Inches(12), Inches(0.4),
         "Code, data and every raw review: github.com/Vidya-Shree-G/agent-code-reviewer · Thank you", size=14, color=WHITE)
    s.notes_slide.notes_text_frame.text = (
        "Conclusion (about 30 s). Main message: giving the model the repository helps; our verification step makes the "
        "report shorter but loses real faults, so it needs to be less aggressive on defect claims. Results come from "
        "injected faults, not human labels, and the intervals are wide. Thank you.")
    return prs


if __name__ == "__main__":
    build(load()).save(OUT)
    print(OUT)

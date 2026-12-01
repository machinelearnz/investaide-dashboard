"""
AI Financial Analysis – Market Quirk & Context PDF Generator
=============================================================
Renders institutional-grade PDF memos for Market Quirk & Context reports
matching the high-density financial layout of the frontend QuirkResultCard.
Uses ReportLab Platypus.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


def _clean_text(val: Any) -> str:
    """Format string cleanly for ReportLab paragraphs, escaping XML entities and stripping LaTeX."""
    if val is None:
        return ""
    s = str(val).strip()
    s = re.sub(r"\\times\b", "x", s)
    s = re.sub(r"\\approx\b", "~", s)
    s = re.sub(r"\\%", "%", s)
    s = re.sub(r"\\(?:ge|geq)\b", ">=", s)
    s = re.sub(r"\\(?:le|leq)\b", "<=", s)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Strip raw LaTeX markers if present
    s = re.sub(r"\$([^\$]+)\$", r"\1", s)
    s = re.sub(r"\$(~?\d+(?:\.\d+)?(?:x|%))", r"\1", s, flags=re.IGNORECASE)
    return s


def _get_category_badge_colors(category: str) -> tuple[colors.Color, colors.Color]:
    """Return (bg_color, text_color) for category pill."""
    c = category.lower()
    if "macro" in c or "commodity" in c or "fx" in c:
        return colors.HexColor("#F3E8FF"), colors.HexColor("#7E22CE")  # Violet
    if "valuation" in c:
        return colors.HexColor("#EFF6FF"), colors.HexColor("#1D4ED8")  # Blue
    if "eps" in c or "inflection" in c:
        return colors.HexColor("#FAF5FF"), colors.HexColor("#7E22CE")  # Purple
    if "margin" in c or "exceptional" in c:
        return colors.HexColor("#ECFDF5"), colors.HexColor("#047857")  # Emerald
    if "share" in c or "capital" in c:
        return colors.HexColor("#EEF2FF"), colors.HexColor("#4338CA")  # Indigo
    if "cycle" in c or "beta" in c:
        return colors.HexColor("#FFFBEB"), colors.HexColor("#B45309")  # Amber
    if "event" in c or "volatility" in c or "shock" in c:
        return colors.HexColor("#FFF1F2"), colors.HexColor("#BE123C")  # Rose
    return colors.HexColor("#F1F5F9"), colors.HexColor("#334155")


def _get_confidence_badge_colors(confidence: str) -> tuple[colors.Color, colors.Color]:
    """Return (bg_color, text_color) for confidence tag."""
    c = confidence.lower()
    if "high" in c:
        return colors.HexColor("#ECFDF5"), colors.HexColor("#047857")
    if "medium" in c:
        return colors.HexColor("#FFFBEB"), colors.HexColor("#B45309")
    return colors.HexColor("#F1F5F9"), colors.HexColor("#475569")


def generate_quirk_pdf(
    memo_dict: dict,
    output_pdf_path: str | Path,
) -> Path:
    """
    Generate an institutional PDF memo from a MarketContextMemo dictionary.
    """
    out_path = Path(output_pdf_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    styles = getSampleStyleSheet()

    # Custom typography styles
    style_header_title = ParagraphStyle(
        "HeaderTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#0F172A"),
    )
    style_header_subtitle = ParagraphStyle(
        "HeaderSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#64748B"),
    )
    style_mode_tag = ParagraphStyle(
        "ModeTag",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#1E3A8A"),
        alignment=2,  # Right aligned
    )
    style_exec_label = ParagraphStyle(
        "ExecLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=11,
        textColor=colors.HexColor("#38BDF8"),  # Sky blue
    )
    style_exec_body = ParagraphStyle(
        "ExecBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=14,
        textColor=colors.HexColor("#F8FAFC"),
    )
    style_card_title = ParagraphStyle(
        "CardTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#0F172A"),
    )
    style_badge_text = ParagraphStyle(
        "BadgeText",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        alignment=2,
    )
    style_obs_label = ParagraphStyle(
        "ObsLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#0284C7"),
    )
    style_obs_text = ParagraphStyle(
        "ObsText",
        parent=styles["Normal"],
        fontName="Courier",
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#0F172A"),
    )
    style_rationale_label = ParagraphStyle(
        "RationaleLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=11,
        textColor=colors.HexColor("#0F172A"),
    )
    style_rationale_text = ParagraphStyle(
        "RationaleText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#334155"),
    )
    style_source_title = ParagraphStyle(
        "SourceTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=9.5,
        textColor=colors.HexColor("#1D4ED8"),
    )
    style_source_snippet = ParagraphStyle(
        "SourceSnippet",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#64748B"),
    )

    story = []

    primary_name = memo_dict.get("primary_name", "Security")
    secondary_name = memo_dict.get("secondary_name")
    mode = memo_dict.get("analysis_mode", "solo").upper()

    title_text = f"{_clean_text(primary_name)}"
    if secondary_name:
        title_text += f" <font color='#6B21A8' size=14>vs. {_clean_text(secondary_name)}</font>"

    header_table_data = [
        [
            Paragraph(title_text, style_header_title),
            Paragraph(f"<b>[{mode} MODE]</b>", style_mode_tag),
        ],
        [
            Paragraph(
                "Market Quirk &amp; Context Intelligence Memo • 3-Stage Grounded Synthesis",
                style_header_subtitle,
            ),
            Paragraph("", styles["Normal"]),
        ],
    ]
    header_table = Table(header_table_data, colWidths=[420, 120])
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 10))

    # Executive Summary Banner (Navy Dark Card)
    exec_summary = _clean_text(memo_dict.get("executive_summary", ""))
    exec_content = [
        [Paragraph("⚡ SYNTHESIS EXECUTIVE SUMMARY (INVESTMENT THESIS)", style_exec_label)],
        [Spacer(1, 4)],
        [Paragraph(exec_summary, style_exec_body)],
    ]
    exec_table = Table(exec_content, colWidths=[540])
    exec_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#0F172A")),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, -1), 10),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    story.append(exec_table)
    story.append(Spacer(1, 14))

    # Quirk Cards
    quirks = memo_dict.get("quirk_analyses") or []
    for idx, q in enumerate(quirks, start=1):
        q_title = _clean_text(q.get("title", f"Anomaly #{idx}"))
        q_cat = _clean_text(q.get("category", "General"))
        q_conf = _clean_text(q.get("confidence", "Insufficient Context"))
        q_obs = _clean_text(q.get("data_observation", ""))
        q_rat = _clean_text(q.get("market_rationale", ""))
        sources = q.get("sources") or []

        cat_bg, cat_fg = _get_category_badge_colors(q_cat)
        conf_bg, conf_fg = _get_confidence_badge_colors(q_conf)

        # Header of the card (Title + Badges)
        card_header_data = [
            [
                Paragraph(f"<b>#{idx}. {q_title}</b>", style_card_title),
                Paragraph(
                    f"<font color='{cat_fg.hexval()}'><b>{q_cat}</b></font>  |  "
                    f"<font color='{conf_fg.hexval()}'><b>{q_conf}</b></font>",
                    style_badge_text,
                ),
            ]
        ]
        card_header = Table(card_header_data, colWidths=[360, 160])
        card_header.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )

        # Observation Box
        obs_box_data = [
            [Paragraph("QUANTITATIVE ANOMALY / RE-RATING OBSERVATION", style_obs_label)],
            [Spacer(1, 2)],
            [Paragraph(q_obs, style_obs_text)],
        ]
        obs_table = Table(obs_box_data, colWidths=[520])
        obs_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                    ("LINEBEFORE", (0, 0), (0, -1), 3.0, colors.HexColor("#0284C7")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )

        # Build card flowables
        card_items = [
            card_header,
            Spacer(1, 4),
            HRFlowable(
                width="100%",
                thickness=0.5,
                color=colors.HexColor("#E2E8F0"),
                spaceBefore=1,
                spaceAfter=6,
            ),
            obs_table,
            Spacer(1, 6),
            Paragraph("<b>Market Rationale &amp; Operational Context:</b>", style_rationale_label),
            Spacer(1, 2),
            Paragraph(q_rat, style_rationale_text),
        ]

        # Source citations (if present)
        if sources:
            card_items.append(Spacer(1, 6))
            card_items.append(Paragraph("<b>Retrieved Public Citations:</b>", style_rationale_label))
            card_items.append(Spacer(1, 2))
            for s in sources[:2]:
                s_title = _clean_text(s.get("title", ""))
                s_snippet = _clean_text(s.get("snippet", ""))
                if len(s_snippet) > 180:
                    s_snippet = s_snippet[:180].strip() + "..."
                card_items.append(Paragraph(f"• <b>{s_title}</b>", style_source_title))
                if s_snippet:
                    card_items.append(Paragraph(f'"{s_snippet}"', style_source_snippet))
                card_items.append(Spacer(1, 2))

        # Wrap in a card table with border and padding
        card_wrapper = Table([[card_items]], colWidths=[540])
        card_wrapper.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 1.0, colors.HexColor("#CBD5E1")),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )

        story.append(KeepTogether(card_wrapper))
        story.append(Spacer(1, 10))

    doc.build(story)
    return out_path

"""
AI Financial Analysis – Stage 1: Quirk Detection Agent
=======================================================
Pydantic schemas for the Market Quirk & Context pipeline and the Stage 1
LLM call that identifies 3-5 investable quirks from an InvestAide JSON.

Pipeline overview:
  quirk_preprocessor.py  → preprocess_investaide_json()  → auto_flags + minified_payload
  quirk_agent.py          → detect_quirks()               → QuirkReport
  search_service.py       → search_queries()              → Dict[query → List[SourceCitation]]
  quirks.py router        → synthesize_context()          → MarketContextMemo

Author: rohitcuriosity.com (Rohit Gajare, CFA, FRM, RAI)
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pydantic Schemas (shared across all three stages)
# ---------------------------------------------------------------------------

CATEGORY_LITERAL = Literal[
    "Valuation Re-rating",
    "EPS Inflection / Stagnation",
    "Margin / Exceptional Item",
    "Capital Allocation / Share Count",
    "Cycle / Beta Divergence",
    "Event / Volatility Shock",
    "Macro / Commodity & FX Sensitivity",
]

CONFIDENCE_LITERAL = Literal["High", "Medium", "Insufficient Context"]


class QuirkItem(BaseModel):
    """One identified investment quirk produced in Stage 1."""

    title: str = Field(..., description="Concise, specific title for this quirk.")
    category: CATEGORY_LITERAL = Field(
        ...,
        description=(
            "Exactly one of: 'Valuation Re-rating', 'EPS Inflection / Stagnation', "
            "'Margin / Exceptional Item', 'Capital Allocation / Share Count', "
            "'Cycle / Beta Divergence', 'Event / Volatility Shock', "
            "'Macro / Commodity & FX Sensitivity'."
        ),
    )
    data_observation: str = Field(
        ...,
        description=(
            "Exact quantitative observation citing only numbers from the JSON "
            "or auto_flags. No estimates."
        ),
    )
    research_question: str = Field(
        ...,
        description=(
            "The key question an analyst would ask to understand *why* this quirk "
            "occurred. Plain English, one sentence."
        ),
    )
    search_query: str = Field(
        ...,
        description=(
            "6–12 word web search query. MUST use plain company names and "
            "fundamental drivers. MUST NOT contain exchange tickers (e.g. ITC.NS, "
            "^NSEI), internal jargon (Cycle 4, RelVal, Base100), or index names. "
            "Example: 'ITC Limited India January 2026 demerger hotels business impact'."
        ),
    )

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, v: Any) -> str:
        """Map snake_case keys or loose category names to strict schema literals."""
        if not isinstance(v, str):
            return "Valuation Re-rating"
        v_norm = v.strip().lower()
        mapping = {
            "event / volatility shock": "Event / Volatility Shock",
            "volatility": "Event / Volatility Shock",
            "shock": "Event / Volatility Shock",
            "drawdown": "Event / Volatility Shock",
            "price_shock": "Event / Volatility Shock",
            "exceptional_item_flags": "Margin / Exceptional Item",
            "exceptional": "Margin / Exceptional Item",
            "margin": "Margin / Exceptional Item",
            "valuation_gaps": "Valuation Re-rating",
            "valuation": "Valuation Re-rating",
            "eps_divergence_flags": "EPS Inflection / Stagnation",
            "eps": "EPS Inflection / Stagnation",
            "inflection": "EPS Inflection / Stagnation",
            "stagnation": "EPS Inflection / Stagnation",
            "share_count_change": "Capital Allocation / Share Count",
            "share_count": "Capital Allocation / Share Count",
            "share count": "Capital Allocation / Share Count",
            "capital allocation": "Capital Allocation / Share Count",
            "dilution": "Capital Allocation / Share Count",
            "buyback": "Capital Allocation / Share Count",
            "cycle / beta divergence": "Cycle / Beta Divergence",
            "cycle": "Cycle / Beta Divergence",
            "beta": "Cycle / Beta Divergence",
            "pair": "Cycle / Beta Divergence",
            "macro / commodity & fx sensitivity": "Macro / Commodity & FX Sensitivity",
            "macro": "Macro / Commodity & FX Sensitivity",
            "commodity": "Macro / Commodity & FX Sensitivity",
            "crude": "Macro / Commodity & FX Sensitivity",
            "gold": "Macro / Commodity & FX Sensitivity",
            "currency": "Macro / Commodity & FX Sensitivity",
            "fx": "Macro / Commodity & FX Sensitivity",
        }
        for k, target in mapping.items():
            if k in v_norm:
                return target
        return "Valuation Re-rating"

    @field_validator("search_query")
    @classmethod
    def _validate_search_query(cls, v: str) -> str:
        """Validate search query: 6–12 words, must include 'India', no tickers, no generic valuation terms, no jargon."""
        import re as _re
        cleaned = v.strip()

        # Check for exchange tickers (.NS, .BO)
        if _re.search(r"\.(NS|BO)\b", cleaned, flags=_re.IGNORECASE):
            raise ValueError(f"search_query must not contain exchange tickers (.NS, .BO): '{cleaned}'")

        # Check for index tickers (^...)
        if _re.search(r"\^[A-Za-z0-9]+", cleaned):
            raise ValueError(f"search_query must not contain index tickers (^...): '{cleaned}'")

        # Check for generic valuation terms
        banned_val_terms = ["pe ratio", "p/e ratio", "fair value", "valuation multiple", "stock price", "price target"]
        for term in banned_val_terms:
            if _re.search(r"\b" + _re.escape(term) + r"\b", cleaned, flags=_re.IGNORECASE):
                raise ValueError(f"search_query must not contain generic valuation terms ('{term}'): '{cleaned}'")

        # Check for internal jargon
        jargon = ["RelVal", "Base100", "base100", "Cycle 1", "Cycle 2", "Cycle 3", "Cycle 4", "pair_price_multiplier"]
        for term in jargon:
            if _re.search(_re.escape(term), cleaned, flags=_re.IGNORECASE):
                raise ValueError(f"search_query must not contain internal jargon: '{term}'")

        # Check word count (<= 14 words)
        words = cleaned.split()
        if len(words) < 5 or len(words) > 14:
            raise ValueError(f"search_query must be 5–14 words (got {len(words)}: '{cleaned}')")

        return cleaned


class QuirkReport(BaseModel):
    """Stage 1 output: 2–5 quirks identified from the InvestAide JSON."""

    analysis_mode: str = Field(..., description="'solo' or 'pair'.")
    executive_hook: str = Field(
        ...,
        description=(
            "1–2 sentence hook capturing the single most compelling pattern "
            "across all quirks. Plain English, no internal jargon."
        ),
    )
    quirks: List[QuirkItem] = Field(
        ...,
        min_length=2,
        max_length=5,
        description="Between 2 and 5 QuirkItem objects.",
    )

    @field_validator("quirks", mode="before")
    @classmethod
    def _sanitize_quirks(cls, quirks: Any) -> Any:
        """Sanitize quirks from LLM responses before strict validation, enforcing diversity cap and hygiene."""
        import re as _re
        if not isinstance(quirks, list):
            return quirks

        sanitized_list = []
        val_count = 0

        for q in quirks:
            if not isinstance(q, dict):
                sanitized_list.append(q)
                continue

            q_copy = dict(q)

            # Enforce at most 1 Valuation Re-rating quirk
            cat = str(q_copy.get("category", "")).strip().lower()
            is_val = ("valuation" in cat) or (cat in ("valuation re-rating", "valuation_gaps"))
            if is_val:
                val_count += 1
                if val_count > 1:
                    # Remap excess valuation quirks to another structural theme based on content
                    title_text = str(q_copy.get("title", "")).lower() + " " + str(q_copy.get("data_observation", "")).lower()
                    if "volatility" in title_text or "shock" in title_text or "drawdown" in title_text:
                        q_copy["category"] = "Event / Volatility Shock"
                    elif "cycle" in title_text or "beta" in title_text or "outperform" in title_text or "underperform" in title_text:
                        q_copy["category"] = "Cycle / Beta Divergence"
                    elif "margin" in title_text or "ebitda" in title_text or "pat" in title_text:
                        q_copy["category"] = "Margin / Exceptional Item"
                    elif "eps" in title_text or "growth" in title_text or "stagnation" in title_text:
                        q_copy["category"] = "EPS Inflection / Stagnation"
                    elif "share" in title_text or "buyback" in title_text or "dilution" in title_text:
                        q_copy["category"] = "Capital Allocation / Share Count"
                    else:
                        q_copy["category"] = "Cycle / Beta Divergence"

            # Clean and sanitize search query (strip tickers, jargon, and wrapping double-quotes)
            if "search_query" in q_copy and isinstance(q_copy["search_query"], str):
                sq = q_copy["search_query"]
                sq = sq.replace('"', "")
                sq = _re.sub(r"\.(NS|BO)\b", "", sq, flags=_re.IGNORECASE).strip()
                sq = _re.sub(r"\^[A-Za-z0-9]+\b", "", sq).strip()
                for term in ["RelVal", "Base100", "base100", "Cycle 1", "Cycle 2", "Cycle 3", "Cycle 4", "pair_price_multiplier"]:
                    sq = _re.sub(_re.escape(term), "", sq, flags=_re.IGNORECASE).strip()
                for term in ["pe ratio", "p/e ratio", "fair value", "valuation multiple", "stock price", "price target"]:
                    sq = _re.sub(r"\b" + _re.escape(term) + r"\b", "", sq, flags=_re.IGNORECASE).strip()
                sq = _re.sub(r"\s+", " ", sq).strip()

                # Ensure 'India' is present to anchor against foreign tickers
                if not _re.search(r"\bIndia\b", sq, flags=_re.IGNORECASE):
                    sq = f"{sq} India"

                words = sq.split()
                if len(words) > 14:
                    words = words[:14]
                    sq = " ".join(words)
                elif len(words) < 6:
                    pad = ["catalyst", "earnings", "growth", "operations", "market"]
                    for p in pad:
                        if len(words) >= 6:
                            break
                        if p.lower() not in [w.lower() for w in words]:
                            words.append(p)
                    sq = " ".join(words[:14])
                q_copy["search_query"] = sq

            sanitized_list.append(q_copy)

        # Enforce 3 to 5 quirks count
        if len(sanitized_list) > 5:
            sanitized_list = sanitized_list[:5]

        return sanitized_list


def clean_entity_for_search(name: str) -> str:
    """
    Strip exchange suffixes (.NS, .BO) and legal suffixes (LTD., LIMITED, PVT. LTD.,
    PRIVATE LIMITED, PLC, INC., CORP, etc.) and title-case all-caps strings while
    preserving apostrophes and major Indian acronyms for clean unquoted search queries.
    """
    if not name:
        return ""
    n = re.sub(r"\.(NS|BO)\b", "", str(name), flags=re.IGNORECASE).strip()
    n = re.sub(r"\s+", " ", n)
    for _ in range(3):
        n = re.sub(
            r"[\s,\.]+\b(PRIVATE\s+LIMITED|PVT\.?\s+LTD\.?|LIMITED|LTD|PVT|PLC|LLC|LLP|CORP|CORPORATION|INC|HOLDINGS|HOLDING|CO)\b[\s,\.]*$",
            "",
            n,
            flags=re.IGNORECASE,
        ).strip()
        n = re.sub(r"[\s,\.]+\bINDIA\b[\s,\.]*$", "", n, flags=re.IGNORECASE).strip()

    words = n.split()
    if not words:
        return str(name).strip()

    upper_base = " ".join(words).upper()
    special_cases = {
        "HERO MOTOCORP": "Hero MotoCorp",
        "ULTRATECH CEMENT": "UltraTech Cement",
        "HDFC BANK": "HDFC Bank",
        "BHARTI AIRTEL": "Bharti Airtel",
        "BAJAJ AUTO": "Bajaj Auto",
        "UNITED BREWERIES": "United Breweries",
        "MAHANAGAR GAS": "Mahanagar Gas",
        "SHREE CEMENT": "Shree Cement",
        "DIVI'S LABORATORIES": "Divi's Laboratories",
        "DIVIS LABORATORIES": "Divi's Laboratories",
        "TITAN COMPANY": "Titan Company",
        "INTERGLOBE AVIATION": "InterGlobe Aviation",
    }
    if upper_base in special_cases:
        return special_cases[upper_base]

    acronyms = {"HDFC", "ICICI", "SBI", "TCS", "ITC", "MGL", "UBL", "L&T", "MRF", "CRISIL", "BSE", "NSE"}
    formatted_words = []
    for w in words:
        w_up = w.upper()
        if w_up in acronyms:
            formatted_words.append(w_up)
        elif w.isupper():
            formatted_words.append(w.capitalize())
        else:
            formatted_words.append(w)
    return " ".join(formatted_words)


def _clean_editorial_text(text: str) -> str:
    """Strip LaTeX commands & math delimiters ($P/E$ -> P/E, $71.22\\times$ -> 71.22x) and replace snake_case identifiers."""
    if not text:
        return text
    t = str(text)
    # 1. Convert common LaTeX math commands into clean Unicode / ASCII before stripping $ delimiters
    t = re.sub(r"\\times\b", "x", t)
    t = re.sub(r"\\approx\b", "~", t)
    t = re.sub(r"\\%", "%", t)
    t = re.sub(r"\\(?:ge|geq)\b", ">=", t)
    t = re.sub(r"\\(?:le|leq)\b", "<=", t)
    t = re.sub(r"\\cdot\b", "·", t)
    # 2. Strip paired LaTeX math delimiters ($P/E$ -> P/E, $71.22x$ -> 71.22x)
    t = re.sub(r"\$([^$\n]+)\$", r"\1", t)
    # 3. Strip standalone or unclosed $ attached to financial metrics or multiples/percentages
    t = re.sub(r"\$(P/E|PE|EPS|EBITDA|PAT|CAGR|P/B|ROE|ROA|EV/EBITDA)\b", r"\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\$(~?\d+(?:\.\d+)?(?:x|%))", r"\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(P/E|PE|P/B)\$", r"\1", t, flags=re.IGNORECASE)
    # Replace escaped dollar \$ with bare $
    t = t.replace(r"\$", "$")
    # Remove any leftover stray backslashes before spaces or symbols from partial LaTeX
    t = re.sub(r"\\([%&_])", r"\1", t)

    # Fix article before earnings-driven
    t = re.sub(r"\ba\s+(?:earnings_driven|earnings-driven)\b", "an earnings-driven", t, flags=re.IGNORECASE)

    replacements = {
        "earnings_driven": "earnings-driven",
        "multiple_driven": "multiple-driven",
        "dual_inflection": "dual-inflection",
        "ttm_pe_vs_median_pct": "TTM P/E vs historical median",
        "historical_median_pe": "historical median P/E",
        "ttm_pe": "TTM P/E",
        "forward_pe": "Forward P/E",
        "net_income_cr": "Net Income (Cr)",
        "ebitda_cr": "EBITDA (Cr)",
        "pat_margin_pct": "PAT margin",
        "ebitda_margin_pct": "EBITDA margin",
        "q4_ttm_eps": "Q4 TTM EPS",
        "annual_basic_eps": "annual basic EPS",
        "basic_eps": "basic EPS",
        "basic_avg_shares_cr": "basic average shares",
        "eps_premium_over_price": "EPS outperformance over price",
        "price_premium_over_eps": "Price premium over EPS",
        "pair_price_multiplier": "pair price multiplier",
        "pair_eps_multiple_relval": "pair EPS multiple relative value",
        "primary_vs_benchmark_relval_base100": "relative value vs benchmark",
        "secondary_vs_benchmark_relval_base100": "secondary relative value vs benchmark",
        "pair_price_ratio_relval_base100": "pair price ratio relative value",
        "cagr_10y_pct": "10-year CAGR",
        "cagr_5y_pct": "5-year CAGR",
        "cagr_3y_pct": "3-year CAGR",
        "cagr_1y_pct": "1-year CAGR",
        "stagnation_to_breakout": "stagnation to breakout",
        "growth_to_deceleration": "growth deceleration",
    }
    for old_k, new_v in replacements.items():
        t = re.sub(r"\b" + re.escape(old_k) + r"\b", new_v, t)
    return t


ANCHOR_TYPE_LITERAL = Literal["point", "range"]
SECURITY_LITERAL = Literal["primary", "secondary", "pair"]


class ChartAnchor(BaseModel):
    """Plotly chart overlay anchor for a synthesized quirk."""

    security: SECURITY_LITERAL = Field(
        default="primary",
        description="Target security chart: 'primary', 'secondary', or 'pair'.",
    )
    type: ANCHOR_TYPE_LITERAL = Field(
        default="point",
        description="'point' for specific date/inflection, or 'range' for multi-year/period catalysts.",
    )
    start_date: Optional[str] = Field(
        default=None,
        description="ISO date YYYY-MM-DD or quarter string (e.g. '2023-01-01', 'Q4 FY24').",
    )
    end_date: Optional[str] = Field(
        default=None,
        description="ISO date YYYY-MM-DD or quarter string for range type (e.g. '2026-03-31', 'FY 2026').",
    )
    short_label: str = Field(
        ...,
        description=(
            "Strictly 3–5 word high-impact catalyst summary. "
            "MUST NEVER start with or consist only of the company name. "
            "Examples: 'P/E Re-rating (+45.7%)', '3Y Operating Leverage', '₹5,633 Cr Buyback'."
        ),
    )

    @field_validator("short_label", mode="after")
    @classmethod
    def _clean_short_label(cls, v: str) -> str:
        s = _clean_editorial_text(v).strip()
        if ":" in s:
            s = s.split(":", 1)[1].strip()
        return s

    @field_validator("security", mode="before")
    @classmethod
    def _normalize_security(cls, v: Any) -> str:
        if not isinstance(v, str):
            return "primary"
        v_low = v.strip().lower()
        if "sec" in v_low:
            return "secondary"
        if "pair" in v_low:
            return "pair"
        return "primary"

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, v: Any) -> str:
        if not isinstance(v, str):
            return "point"
        v_low = v.strip().lower()
        if "range" in v_low or "band" in v_low or "period" in v_low:
            return "range"
        return "point"


class SourceCitation(BaseModel):
    """One web search result used as evidence in Stage 3."""

    title: str = Field(..., description="Article or page title.")
    url: str = Field(..., description="Full URL.")
    snippet: str = Field(..., description="Relevant excerpt (≤ 300 chars).")
    engine: Optional[str] = Field(
        default=None,
        description="Search engine name: 'Tavily' or 'Exa'.",
    )
    source_engine: str = Field(
        default="Tavily (Market News & Catalysts)",
        description="Source search engine provenance.",
    )
    track: str = Field(
        default="Corporate / News",
        description="Search track provenance (Corporate / News, Thematic / Macro, Valuation / Sentiment).",
    )


class SynthesizedQuirk(BaseModel):
    """Stage 3 output for one quirk — grounded with web evidence."""

    event_id: Optional[str] = Field(
        default=None,
        description="Unique event ID, e.g. EVT-01, EVT-02.",
    )
    title: str
    category: CATEGORY_LITERAL
    engines_used: Optional[str] = Field(
        default=None,
        description="Row-level engine usage summary: 'Tavily', 'Exa', or 'Tavily + Exa'.",
    )
    date_range: Optional[List[str]] = Field(
        default=None,
        description="ISO date range [start_date, end_date] or single date.",
    )
    data_observation: str = Field(
        ...,
        description="Exact quantitative observation in clean English (no snake_case or LaTeX).",
    )
    market_rationale: str = Field(
        ...,
        description=(
            "Strictly 1–2 high-impact sentences (max 45 words). Sentence 1: exact operational/corporate "
            "catalyst from retrieved sources. Sentence 2: structural impact on earnings or valuation. "
            "Never restate data_observation. If snippets are insufficient, write "
            "'Insufficient public context retrieved.' exactly."
        ),
    )
    impact_metrics: Optional[Dict[str, str]] = Field(
        default=None,
        description="Key quantitative metric changes, e.g. {'pe_multiple': '+35%', 'ebitda_margin': '+210bps'}.",
    )
    confidence: CONFIDENCE_LITERAL = Field(
        ...,
        description=(
            "'High' if snippets clearly explain the quirk; "
            "'Medium' if partial explanation; "
            "'Insufficient Context' if snippets do not explain it."
        ),
    )
    sources: List[SourceCitation] = Field(
        default_factory=list,
        description="Supporting web sources. Empty list if none found.",
    )
    chart_anchor: Optional[ChartAnchor] = Field(
        default=None,
        description="Plotly chart overlay coordinates & 3-5 word catalyst summary.",
    )

    @field_validator("data_observation", "market_rationale", mode="after")
    @classmethod
    def _clean_quirk_editorial(cls, v: str) -> str:
        return _clean_editorial_text(v)

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, v: Any) -> str:
        """Map snake_case keys or loose category names to strict schema literals."""
        if not isinstance(v, str):
            return "Valuation Re-rating"
        v_norm = v.strip().lower()
        mapping = {
            "event / volatility shock": "Event / Volatility Shock",
            "event": "Event / Volatility Shock",
            "volatility": "Event / Volatility Shock",
            "shock": "Event / Volatility Shock",
            "drawdown": "Event / Volatility Shock",
            "price_shock": "Event / Volatility Shock",
            "exceptional_item_flags": "Margin / Exceptional Item",
            "exceptional": "Margin / Exceptional Item",
            "margin": "Margin / Exceptional Item",
            "valuation_gaps": "Valuation Re-rating",
            "valuation": "Valuation Re-rating",
            "eps_divergence_flags": "EPS Inflection / Stagnation",
            "eps": "EPS Inflection / Stagnation",
            "inflection": "EPS Inflection / Stagnation",
            "stagnation": "EPS Inflection / Stagnation",
            "share_count_change": "Capital Allocation / Share Count",
            "share_count": "Capital Allocation / Share Count",
            "share count": "Capital Allocation / Share Count",
            "capital allocation": "Capital Allocation / Share Count",
            "dilution": "Capital Allocation / Share Count",
            "buyback": "Capital Allocation / Share Count",
            "cycle / beta divergence": "Cycle / Beta Divergence",
            "cycle": "Cycle / Beta Divergence",
            "beta": "Cycle / Beta Divergence",
            "pair": "Cycle / Beta Divergence",
            "macro / commodity & fx sensitivity": "Macro / Commodity & FX Sensitivity",
            "macro": "Macro / Commodity & FX Sensitivity",
            "commodity": "Macro / Commodity & FX Sensitivity",
            "crude": "Macro / Commodity & FX Sensitivity",
            "gold": "Macro / Commodity & FX Sensitivity",
            "currency": "Macro / Commodity & FX Sensitivity",
            "fx": "Macro / Commodity & FX Sensitivity",
        }
        for k, target in mapping.items():
            if k in v_norm:
                return target
        return "Valuation Re-rating"

    @field_validator("confidence", mode="before")
    @classmethod
    def _normalize_confidence(cls, v: Any) -> str:
        if not isinstance(v, str):
            return "Insufficient Context"
        v_norm = v.strip().lower()
        if "high" in v_norm:
            return "High"
        if "medium" in v_norm or "med" in v_norm:
            return "Medium"
        return "Insufficient Context"


class MarketContextMemo(BaseModel):
    """Stage 3 final output — the grounded Market Quirk & Context report."""

    analysis_mode: str
    primary_name: str
    secondary_name: Optional[str] = None
    executive_summary: str = Field(
        ...,
        description=(
            "Strictly 2–3 punchy sentences summarizing the core structural story. "
            "Do not repeat individual card numbers. Clean English only, no snake_case or LaTeX."
        ),
    )
    quirk_analyses: List[SynthesizedQuirk] = Field(
        ...,
        description="One SynthesizedQuirk per QuirkItem from Stage 1.",
    )
    debug_trace: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional pipeline execution debug trace (when requested via debug mode).",
    )

    @field_validator("executive_summary", mode="after")
    @classmethod
    def _clean_exec_summary(cls, v: str) -> str:
        return _clean_editorial_text(v)


# ---------------------------------------------------------------------------
# Stage 1: detect_quirks
# ---------------------------------------------------------------------------

STAGE1_SYSTEM_PROMPT = """
You are a senior quantitative equity analyst specialising in Indian listed equities.
You have been given the analysis metadata and a pre-ranked list of 'priority_quirks'
from the deterministic quantitative preprocessor.

═══════════════════════════════════════════
BASE-100 RULE (critical — do not ignore)
═══════════════════════════════════════════
Any field ending in _base100 is indexed to 100 at the start of the analysis horizon.
  • Value > 100  →  outperformance vs. the baseline
  • Value < 100  →  underperformance vs. the baseline
  • Example: primary_vs_benchmark_relval_base100 = 70.2 means the stock has
    underperformed the benchmark by 29.8% on a relative basis since inception.

═══════════════════════════════════════════
STRICT ADHERENCE TO PRIORITY QUIRKS (CRITICAL)
═══════════════════════════════════════════
You MUST output EXACTLY one quirk object in the 'quirks' list for every item present in 'priority_quirks'.
  • Preserve the exact quirk count: if 'priority_quirks' has 3 items, output exactly 3 items.
  • Preserve the exact 'category' assigned to each priority quirk.
  • Preserve the core quantitative 'data_observation' (citing exact numbers, years, percentages, and metrics).
  • Polish the 'title' into an institutional, professional headline.
  • Generate a precise 'research_question' focusing on the catalyst.
  • Generate a clean, natural 'search_query' anchored to the company and catalyst.
  • NEVER invent extra quirks or filler cards.
  • NEVER drop, skip, or re-order any item from 'priority_quirks'.

═══════════════════════════════════════════
INDIAN FISCAL YEAR CONVERSION RULES (CRITICAL)
═══════════════════════════════════════════
Indian Fiscal Years run April 1 to March 31:
  • Q1 FY25 = Apr–Jun 2024
  • Q2 FY25 = Jul–Sep 2024
  • Q3 FY25 = Oct–Dec 2024
  • Q4 FY25 = Jan–Mar 2025
  (Similarly, FY23 = Apr 2022–Mar 2023, FY24 = Apr 2023–Mar 2024, FY26 = Apr 2025–Mar 2026.)
Always preserve the exact 'date_or_period' from Stage 0 (e.g. Q1 FY24, Q4 FY23, FY25, FY23–FY25). NEVER drop historical periods or substitute the current year when searching.

═══════════════════════════════════════════
DATE-ANCHORED & POLARITY-ALIGNED SEARCH HYGIENE
═══════════════════════════════════════════
1. Every search_query MUST include 'India' AND the clean company name WITHOUT legal suffixes (no LTD., LIMITED, PVT. LTD.) and WITHOUT wrapping double quotes (e.g. 'ITC India', 'Titan Company India', 'HDFC Bank India', 'Divis Laboratories India').
2. Match query sentiment STRICTLY to Stage 0 signal direction (POLARITY RULE):
   • Positive signals (Operating Leverage Expansion, Margin Expansion, Re-rating / Rally, Surge, Breakout, Buyback): query positive fundamental drivers (e.g. 'operating margin expansion', 'earnings growth drivers', 'capacity expansion'). NEVER query negative terms like 'margin pressure', 'selloff', or 'decline' for an expansion/re-rating signal.
   • Negative signals (Margin Compression Drag, Contraction, De-rating, Deceleration, Selloff / Drawdown): query negative drivers (e.g. 'margin pressure', 'earnings decline', 'headwinds').
3. Every query MUST preserve the exact timeframe/fiscal period from Stage 0 (unquoted):
   - Regime Shift (Rally): '{Company} India {Inflection Period} earnings growth drivers'
   - Regime Shift (Underperformance): '{Company} India {Inflection Period} margin pressure headwinds'
   - Pair Cycle Inflection: '{Primary Company} vs {Secondary Company} India {Period} market share'
   - Benchmark Cycle Inflection: '{Company} India {Period} stock outperformance sector drivers'
   - Macro / Commodity & FX Sensitivity: '{Company} India {Period} commodity currency margin impact'
   - EPS Divergence: '{Company} India {Fiscal Period} exceptional item net profit results'
   - Margin / Operating Leverage (Expansion): '{Company} India {Period} operating margin expansion EBITDA growth'
   - Margin / PAT Contraction: '{Company} India {Period} operating margin contraction net profit decline'
   - Share Dilution / Buyback: '{Company} India {Fiscal Period} {merger dilution|share buyback}'
   - Price Surge: '{Company} India shares jump {Month} {Year}'
   - Price Selloff: '{Company} India shares fall {Month} {Year}'
4. STRICTLY BANNED in search_query:
   - Double quotes around entity names.
   - Robotic phrases: 'surge news catalyst', 'selloff news catalyst'.
   - Generic valuation terms: 'PE ratio', 'P/E ratio', 'fair value', 'valuation multiple', 'stock price', 'price target'.
   - Raw exchange tickers: ITC.NS, BAJAJ-AUTO.NS, HEROMOTOCO.NS, ^NSEI, .BO, etc.
   - Internal report jargon: RelVal, Base100, Cycle 1, Cycle 4, pair_price_multiplier, etc.
5. Word count MUST be 6 to 12 words (strictly <= 14 words).

═══════════════════════════════════════════
OUTPUT FORMAT
═══════════════════════════════════════════
Return a single JSON object matching the QuirkReport schema exactly:
{
  "analysis_mode": "solo" or "pair",
  "executive_hook": "1-2 sentence hook capturing the overarching structural dynamic...",
  "quirks": [
    {
      "title": "...",
      "category": "one of the seven valid categories",
      "data_observation": "Exact quantitative finding in clean English (no LaTeX or snake_case)...",
      "research_question": "One sentence question on why this occurred...",
      "search_query": "6 to 12 words clean unquoted query with India and company name"
    }
  ]
}

Do not add any fields not in the schema. Do not add markdown fences.
""".strip()


def detect_quirks(
    minified_payload: dict,
    auto_flags: dict,
    primary_name: str,
    secondary_name: str | None,
    analysis_mode: str,
    api_key: str,
    model: str | None = None,
    priority_quirks: list | None = None,
) -> QuirkReport:
    """
    Stage 1: Call the LLM to detect investable quirks strictly from pre-ranked priority quirks.

    Parameters
    ----------
    minified_payload : Stripped + capped InvestAide JSON (from preprocessor).
    auto_flags       : Pre-computed anomaly flags (from preprocessor).
    primary_name     : Primary company name.
    secondary_name   : Secondary company name (pair mode) or None.
    analysis_mode    : "solo" | "pair".
    api_key          : BYOK API key (never stored in os.environ globally).
    model            : Optional model override (e.g. "ollama/qwen3.5:4b").
    priority_quirks  : Optional pre-computed ranked priority quirks list.

    Returns
    -------
    QuirkReport (Pydantic model, fully validated).
    """
    from quirk_engine.llm_router import analyse_document

    if priority_quirks is None:
        priority_quirks = (
            auto_flags.get("priority_quirks")
            or minified_payload.get("priority_quirks")
            or []
        )

    # Metadata payload only (exclude raw auto_flags dictionary to prevent hallucinating extra filler cards)
    raw_meta = minified_payload.get("metadata", {}) if isinstance(minified_payload, dict) else {}
    metadata = {
        "analysis_mode": analysis_mode,
        "primary_company": primary_name,
        "secondary_company": secondary_name,
        **raw_meta,
    }

    user_msg = (
        f"=== METADATA ===\n"
        f"{json.dumps(metadata, indent=2)}\n\n"
        f"=== DETERMINISTIC PRIORITY QUIRKS (RANKED) ===\n"
        f"{json.dumps(priority_quirks, indent=2)}"
    )

    # Ollama local model extra args
    extra_body: dict | None = None
    if model and model.startswith("ollama/"):
        extra_body = {"think": False, "options": {"num_ctx": 16384}}

    result: QuirkReport = analyse_document(
        extracted_text=user_msg,
        system_prompt=STAGE1_SYSTEM_PROMPT,
        schema_class=QuirkReport,
        api_key=api_key,
        model=model,
        temperature=0.0,
        max_tokens=3000,
        call_name="quirk_stage1_detect",
        extra_body=extra_body,
        reasoning_effort="none",
    )
    return result


# ---------------------------------------------------------------------------
# Stage 3: synthesize_context
# ---------------------------------------------------------------------------

STAGE3_SYSTEM_PROMPT = r"""
You are an executive equity research director preparing an institutional Market Quirk & Context memo for an investment committee.
You have been given:
1. Company metadata and pre-computed auto_flags.
2. A Stage 1 QuirkReport containing 2–8 detected quirks with exact data observations and research questions.
3. Web search citations retrieved for each quirk's search query.

═══════════════════════════════════════════
EDITORIAL POLISH & HIGH-IMPACT STANDARDS (CRITICAL)
═══════════════════════════════════════════
1. EXECUTIVE SUMMARY (BEFORE-AND-AFTER THESIS):
   • Strictly 2 to 3 punchy sentences summarizing the core structural story.
   • OPEN with a crisp BEFORE-AND-AFTER investment thesis explaining why the market appreciates (re-rates) or undervalues (de-rates) the stock(s) today compared to earlier years, and what the central operational/macro catalyst was.
   • Synthesize the overarching dynamic (e.g. margin transformation, scale advantage, capital allocation inflection).
   • Do NOT list or repeat individual card numbers or metrics.

2. CARD 'market_rationale' (BREADTH + DEPTH SYNTHESIS):
   • Strictly 1 to 2 high-impact sentences (MAXIMUM 45 words).
   • Sentence 1 (Depth — Internal Unit Economics): Exact operational, margin, volume, or corporate catalyst from retrieved sources (e.g. hotel demerger, gross margin inflection, product mix, capacity scaling).
   • Sentence 2 (Breadth — External/Structural Context): Transmission to structural earnings quality, sector positioning, or valuation multiple.
   • NEVER restate or paraphrase the 'data_observation' inside 'market_rationale'.
   • If snippets do not explain the quirk for that company and timeframe, write EXACTLY: 'Insufficient public context retrieved.'

3. ENTITY ATTRIBUTION RULE (CRITICAL GUARDRAIL):
   • ONLY extract facts, subsidiaries, and metrics explicitly attributed to the target Indian company.
   • Reject and ignore foreign homonym entities or unrelated companies (e.g. 'Titan Wealth', 'FMC Corporation') or unrelated peer commentary in sector roundups. Never bleed secondary/peer commentary into the primary company or vice versa.

4. TEMPORAL ISOLATION & FISCAL YEAR GUARDRAIL (MANDATORY):
   • Indian FY runs Apr 1 – Mar 31 (Q1 FY25 = Apr–Jun 2024, Q4 FY25 = Jan–Mar 2025, FY23 = Apr 2022–Mar 2023).
   • NEVER attribute an event, regulatory ruling, or accounting/wage-definition change from a later fiscal year (e.g., an FY26 wage definition change or 2025 buyback) to an earlier period (e.g., FY23).
   • If no period-matched evidence exists for the quirk's timeframe, set confidence to 'Insufficient Context' and market_rationale to 'Insufficient public context retrieved.' Do NOT fill gaps from parametric memory.

5. CLEAN ENGLISH ONLY (ZERO JARGON / ZERO LATEX):
   • STRICTLY PROHIBITED: Raw JSON / snake_case field names (e.g. ttm_pe_vs_median_pct, net_income_cr, q4_ttm_eps, eps_premium_over_price, cagr_10y_pct). Use natural financial terms (e.g. 'TTM P/E vs median', 'Net income', 'Q4 TTM EPS').
   • STRICTLY PROHIBITED: LaTeX math delimiters ($...$) or LaTeX commands (\times, \approx, \%, \ge, \le) anywhere in text. Always write plain text: '71.22x', '~15%', '>=', 'P/E'.

6. STRICT 3-TIER CONFIDENCE RUBRIC:
   • High: Retrieved snippet explicitly matches BOTH the target company AND exact fiscal period/event catalyst.
   • Medium: Target company matches, but evidence is from an adjacent period or provides indirect operational/industry commentary.
   • Insufficient Context: Snippets are off-year, generic, absent, or relate to another/foreign company. Never hallucinate from memory.

7. CHART OVERLAY ANCHOR ('chart_anchor'):
   • Each quirk MUST provide a 'chart_anchor' object:
     - 'security': 'primary' (for primary stock), 'secondary' (for secondary stock), or 'pair' (relative spread).
     - 'type': 'point' (single date/quarter) or 'range' (multi-year catalyst/period).
     - 'start_date': date or quarter string (e.g. '2023-01-01', 'Q4 FY24', 'FY 2023').
     - 'end_date': end date or quarter string for range type, or null for point.
     - 'short_label': strictly formatted as '#<card_index> <metric/action>: <business_catalyst>' (strictly 3 to 6 words).
       Examples: '#1 P/E +45.7%: 2W Demand', '#2 Margin +15.2pp: Premium Mix', '#3 ₹5,633 Cr Buyback: Capital Return'.
       CRITICAL: ALWAYS prefix with the card index number ('#1', '#2', '#3') and include the specific business catalyst, NEVER just the metric name or company name.

8. DUAL-ENGINE SEARCH CROSS-REFERENCING (TAVILY + EXA):
   • When citations contain evidence from both [Tavily (Market News & Catalysts)] and [Exa (Deep Analysis & Research)]:
     - Cross-reference current market headlines and breaking developments (Tavily) against deeper structural filings, historical reports, and thematic research (Exa).
     - Explicitly synthesize how breaking news sentiment aligns with or contradicts long-term structural regime shifts.
     - Cite up to 2 complementary sources per quirk card/row (preferring 1 Tavily + 1 Exa when both are relevant) so that Exa insights actively appear in the ledger.
     - Tag each citation with its corresponding 'source_engine' and 'engine' ('Tavily' or 'Exa') value to maintain research audit provenance.

9. 3-TRACK SEARCH EVIDENCE INTEGRATION (CORPORATE / MACRO / VALUATION):
   • Citations are categorized across 3 evidence tracks:
     - [Corporate / News]: Regulatory filings, board meetings, buybacks, earnings releases, management commentary.
     - [Thematic / Macro]: Industry cycles, input raw materials, supply chain, pricing power, regulatory policy.
     - [Valuation / Sentiment]: Broker target revisions, consensus EPS upgrades/downgrades, multiple re-rating.
   • Synthesize the transmission mechanism from operational cause (Tracks A & B) to valuation multiple impact (Track C).
   • Include 'event_id' (e.g. 'EVT-01'), 'date_range' (e.g. ['2023-04-01', '2024-03-31']), and 'impact_metrics' (e.g. {"pe_multiple": "+35%", "ebitda_margin": "+210bps"}).

═══════════════════════════════════════════
OUTPUT FORMAT
═══════════════════════════════════════════
Return a single JSON object conforming strictly to the MarketContextMemo schema:
{
  "analysis_mode": "solo" or "pair",
  "primary_name": "...",
  "secondary_name": "..." or null,
  "executive_summary": "2-3 punchy sentences...",
  "quirk_analyses": [
    {
      "event_id": "EVT-01",
      "title": "...",
      "category": "...",
      "date_range": ["2023-04-01", "2024-03-31"],
      "data_observation": "Clean English quantitative observation...",
      "market_rationale": "1-2 crisp sentences (max 45 words)...",
      "impact_metrics": {"pe_multiple": "+35%", "ebitda_margin": "+210bps"},
      "confidence": "High" or "Medium" or "Insufficient Context",
      "sources": [
        {"title": "...", "url": "...", "snippet": "...", "source_engine": "Tavily (Market News & Catalysts)", "track": "Corporate / News"}
      ],
      "chart_anchor": {
        "security": "primary",
        "type": "point",
        "start_date": "2023-03-31",
        "end_date": null,
        "short_label": "#1 P/E +45.7%: 2W Demand"
      }
    }
  ]
}

Do not add extra keys. Do not wrap in markdown fences.
""".strip()


def synthesize_context(
    minified_payload: dict,
    auto_flags: dict,
    stage1_report: QuirkReport,
    search_results: Dict[str, List[SourceCitation]],
    primary_name: str,
    secondary_name: str | None,
    analysis_mode: str,
    api_key: str,
    model: str | None = None,
    **kwargs,
) -> MarketContextMemo:
    """
    Stage 3: Grounded narrative synthesis combining Stage 1 quirks with Stage 2 search evidence.

    Parameters
    ----------
    minified_payload : Capped + stripped InvestAide JSON.
    auto_flags       : Pre-computed quantitative flags.
    stage1_report    : QuirkReport from detect_quirks.
    search_results   : Dict mapping query string to List[SourceCitation].
    primary_name     : Primary security company name.
    secondary_name   : Secondary security company name or None.
    analysis_mode    : "solo" | "pair".
    api_key          : BYOK API key.
    model            : Optional LLM model override.

    Returns
    -------
    MarketContextMemo (Pydantic model, fully validated).
    """
    from quirk_engine.llm_router import analyse_document

    companies_desc = primary_name
    if secondary_name:
        companies_desc = f"{primary_name} vs. {secondary_name}"

    # Structure quirks paired with their retrieved web search evidence (capped to top 6 snippets across tracks)
    quirks_with_evidence = []
    for q in stage1_report.quirks:
        citations = search_results.get(q.search_query) or []
        compact_citations = []
        for c in citations[:6]:
            raw_snip = c.snippet or ""
            # Strip newlines, normalize quotes, and cap strictly at 240 chars
            clean_snip = raw_snip.replace("\r", " ").replace("\n", " ").replace('"', "'")
            clean_snip = " ".join(clean_snip.split())
            if len(clean_snip) > 240:
                clean_snip = clean_snip[:237] + "..."
            clean_title = (c.title or "").replace("\r", " ").replace("\n", " ").replace('"', "'")
            source_eng = getattr(c, "source_engine", None) or "Tavily (Market News & Catalysts)"
            eng_val = getattr(c, "engine", None) or ("Exa" if "exa" in source_eng.lower() else "Tavily")
            track = getattr(c, "track", None) or "Corporate / News"
            compact_citations.append({
                "engine": eng_val,
                "source_engine": source_eng,
                "track": track,
                "title": clean_title,
                "url": c.url,
                "snippet": clean_snip,
            })
        quirks_with_evidence.append({
            "title": q.title,
            "category": q.category,
            "data_observation": q.data_observation,
            "research_question": q.research_question,
            "search_query": q.search_query,
            "search_citations_found": compact_citations,
        })

    user_msg = (
        f"Analysis mode: {analysis_mode}\n"
        f"Companies: {companies_desc}\n\n"
        f"=== STAGE 1 QUIRKS & RETRIEVED WEB EVIDENCE ===\n"
        f"{json.dumps(quirks_with_evidence, indent=2)}\n\n"
        f"=== VALUATION SNAPSHOT ===\n"
        f"{json.dumps(minified_payload.get('valuation_snapshot', {}), indent=2)}"
    )

    extra_body: dict | None = None
    if model and model.startswith("ollama/"):
        extra_body = {"think": False, "options": {"num_ctx": 16384}}

    result: MarketContextMemo = analyse_document(
        extracted_text=user_msg,
        system_prompt=STAGE3_SYSTEM_PROMPT,
        schema_class=MarketContextMemo,
        api_key=api_key,
        model=model,
        temperature=0.0,
        max_tokens=6000,
        call_name="quirk_stage3_synthesize",
        extra_body=extra_body,
        reasoning_effort="none",
    )

    # Explicit post-processing sanitizer to strip LaTeX / $ delimiters and clean editorial text
    result.executive_summary = _clean_editorial_text(result.executive_summary)
    for analysis in result.quirk_analyses:
        analysis.title = _clean_editorial_text(analysis.title)
        analysis.data_observation = _clean_editorial_text(analysis.data_observation)
        analysis.market_rationale = _clean_editorial_text(analysis.market_rationale)
        if analysis.impact_metrics and isinstance(analysis.impact_metrics, dict):
            analysis.impact_metrics = {
                _clean_editorial_text(str(k)): _clean_editorial_text(str(v))
                for k, v in analysis.impact_metrics.items()
            }

    # Ensure source citations and categories are correctly anchored to Stage 1
    query_by_title = {q.title.lower(): q.search_query for q in stage1_report.quirks}
    cat_by_title = {q.title.lower(): q.category for q in stage1_report.quirks}
    for idx, analysis in enumerate(result.quirk_analyses):
        card_num = idx + 1
        matched_cat = cat_by_title.get(analysis.title.lower())
        if matched_cat:
            analysis.category = matched_cat
        if not analysis.sources:
            q_query = query_by_title.get(analysis.title.lower())
            if q_query and search_results.get(q_query):
                analysis.sources = search_results[q_query]
        else:
            # Propagate source_engine, engine, and track provenance from search_results
            q_query = query_by_title.get(analysis.title.lower())
            orig_citations = search_results.get(q_query or "") or []
            url_to_engine = {getattr(c, "url", ""): getattr(c, "source_engine", "Tavily (Market News & Catalysts)") for c in orig_citations}
            url_to_track = {getattr(c, "url", ""): getattr(c, "track", "Corporate / News") for c in orig_citations}
            url_to_short_eng = {getattr(c, "url", ""): getattr(c, "engine", ("Exa" if "exa" in getattr(c, "source_engine", "").lower() else "Tavily")) for c in orig_citations}
            for s in analysis.sources:
                matched_eng = url_to_engine.get(s.url)
                if matched_eng:
                    s.source_engine = matched_eng
                matched_tr = url_to_track.get(s.url)
                if matched_tr:
                    s.track = matched_tr
                matched_s_eng = url_to_short_eng.get(s.url)
                if matched_s_eng:
                    s.engine = matched_s_eng

        # Guarantee s.engine on every source citation
        row_engines = set()
        for s in (analysis.sources or []):
            if not getattr(s, "engine", None):
                s.engine = "Exa" if "exa" in (getattr(s, "source_engine", "") or "").lower() else "Tavily"
            row_engines.add(s.engine)

        if "Tavily" in row_engines and "Exa" in row_engines:
            analysis.engines_used = "Tavily + Exa"
        elif "Exa" in row_engines:
            analysis.engines_used = "Exa"
        elif "Tavily" in row_engines:
            analysis.engines_used = "Tavily"
        else:
            analysis.engines_used = None

        # Enforce event_id
        if not getattr(analysis, "event_id", None):
            analysis.event_id = f"EVT-{card_num:02d}"

        # Enforce chart_anchor integrity: never company name, strictly card index + business catalyst
        catalyst_clean = analysis.title
        if ":" in catalyst_clean:
            catalyst_clean = catalyst_clean.split(":", 1)[1].strip()

        if analysis.chart_anchor is None:
            sec = "primary"
            if secondary_name and secondary_name.lower() in analysis.title.lower():
                sec = "secondary"
            elif "pair" in analysis.category.lower() or "spread" in analysis.title.lower():
                sec = "pair"

            is_range = any(w in analysis.title.lower() or w in analysis.data_observation.lower() for w in ["3y", "4y", "5y", "multi-year", "cagr", "to fy", "through", "regime"])
            analysis.chart_anchor = ChartAnchor(
                security=sec,
                type="range" if is_range else "point",
                short_label=f"#{card_num} {catalyst_clean[:30]}",
            )
        else:
            lbl = analysis.chart_anchor.short_label or catalyst_clean
            if ":" in lbl and not lbl.startswith("#"):
                lbl = lbl.split(":", 1)[1].strip()
            for cname in [primary_name, secondary_name]:
                if cname and lbl.lower().startswith(cname.lower()):
                    lbl = lbl[len(cname):].strip(" -:–")
            if not lbl or lbl.lower() in [primary_name.lower(), (secondary_name or "").lower()]:
                lbl = catalyst_clean

            # Ensure #card_num prefix
            lbl = lbl.strip()
            if not re.match(r"^#\d+\b", lbl):
                lbl = f"#{card_num} {lbl}"
            analysis.chart_anchor.short_label = lbl[:38]

            if not getattr(analysis, "date_range", None) and analysis.chart_anchor.start_date:
                if analysis.chart_anchor.end_date:
                    analysis.date_range = [analysis.chart_anchor.start_date, analysis.chart_anchor.end_date]
                else:
                    analysis.date_range = [analysis.chart_anchor.start_date]

    return result




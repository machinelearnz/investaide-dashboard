"""
AI Financial Analysis – Deterministic InvestAide Pre-Processor
==============================================================
Pure-Python, zero-LLM pre-processor for InvestAide v1.0 JSON payloads.
Validates schema, computes auto_flags, and minifies the payload so Stage 1
(Quirk Detection LLM) only receives pre-digested numbers — never raw arrays.

Schema path (from InvestAide v1.0 JSON):
  metadata.analysis_mode           → "solo" | "pair"
  valuation_snapshot.primary       → ttm_pe, forward_pe, historical_median_pe
  valuation_snapshot.secondary     → same (pair mode only)
  eps_trajectory.primary.quarterly_ttm_eps  → list of {quarter, ttm_eps, ...}
  eps_trajectory.secondary.quarterly_ttm_eps  → (pair mode only)
  annual_financials_4y.primary     → list[4] of {fiscal_year, net_income_cr,
                                      ebitda_cr, pat_margin_pct, ebitda_margin_pct,
                                      basic_eps, basic_avg_shares_cr}
  annual_financials_4y.secondary   → same (pair mode only)
  relative_value_summary.pair_price_multiplier      → pair mode only
  relative_value_summary.pair_eps_multiple_relval   → pair mode only

Author: rohitcuriosity.com (Rohit Gajare, CFA, FRM, RAI)
"""

from __future__ import annotations

import json
import re
from typing import Any

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def preprocess_investaide_json(
    raw: dict,
    cap_ttm_quarters: int = 24,
    minify: bool = True,
) -> dict:
    """
    Validate, compute flags, and minify an InvestAide v1.0 JSON payload.

    Parameters
    ----------
    raw            : Parsed InvestAide JSON dict.
    cap_ttm_quarters : Cap quarterly_ttm_eps arrays to this many quarters
                       (oldest dropped). Default 24, suitable for local LLMs.
    minify         : Strip excess whitespace from string values (default True).

    Returns
    -------
    dict with keys:
        "analysis_mode"  : "solo" | "pair"
        "primary_name"   : str
        "secondary_name" : str | None
        "auto_flags"     : dict  (pre-computed anomaly flags)
        "minified_payload" : dict  (stripped + capped copy of raw, safe to
                                    serialise into the Stage 1 prompt)

    Raises
    ------
    ValueError : on schema_version mismatch or missing required fields.
    """
    _validate_schema(raw)

    metadata = raw["metadata"]
    mode: str = metadata["analysis_mode"]
    primary_name: str = metadata["primary_security"]["name"]
    secondary_name: str | None = (
        metadata.get("secondary_security") or {}
    ).get("name")

    valuation = raw.get("valuation_snapshot", {})
    eps_traj = raw.get("eps_trajectory", {})
    financials = raw.get("annual_financials_4y", {})
    relval = raw.get("relative_value_summary", {})

    # ------------------------------------------------------------------
    # 1. Valuation gaps
    # ------------------------------------------------------------------
    val_primary = valuation.get("primary") or {}
    val_secondary = valuation.get("secondary") or {}

    valuation_gaps: dict = {
        "primary": _valuation_gap_block(val_primary),
    }
    if mode == "pair" and val_secondary:
        valuation_gaps["secondary"] = _valuation_gap_block(val_secondary)

    # ------------------------------------------------------------------
    # 2. Accounting / exceptional item flags
    # ------------------------------------------------------------------
    exceptional_flags: dict = {}
    fin_primary = financials.get("primary") or []
    if fin_primary:
        exceptional_flags["primary"] = _exceptional_item_flags(fin_primary)
    if mode == "pair":
        fin_secondary = financials.get("secondary") or []
        if fin_secondary:
            exceptional_flags["secondary"] = _exceptional_item_flags(fin_secondary)

    # ------------------------------------------------------------------
    # 3. Annual vs. Q4 TTM EPS divergence
    # ------------------------------------------------------------------
    eps_divergence: dict = {}
    q_primary = (eps_traj.get("primary") or {}).get("quarterly_ttm_eps") or []
    if q_primary and fin_primary:
        eps_divergence["primary"] = _eps_divergence_flags(fin_primary, q_primary)
    if mode == "pair":
        q_secondary = (eps_traj.get("secondary") or {}).get("quarterly_ttm_eps") or []
        fin_sec = financials.get("secondary") or []
        if q_secondary and fin_sec:
            eps_divergence["secondary"] = _eps_divergence_flags(fin_sec, q_secondary)

    # ------------------------------------------------------------------
    # 3b. Annual PAT Swings (>= 35% YoY surge or contraction)
    # ------------------------------------------------------------------
    annual_pat_swings: dict = {}
    if fin_primary:
        annual_pat_swings["primary"] = _annual_pat_swing_flags(fin_primary)
    if mode == "pair":
        fin_sec = financials.get("secondary") or []
        if fin_sec:
            annual_pat_swings["secondary"] = _annual_pat_swing_flags(fin_sec)

    # ------------------------------------------------------------------
    # 4. Capital allocation (share count trend)
    # ------------------------------------------------------------------
    share_count: dict = {}
    if fin_primary:
        share_count["primary"] = _share_count_flag(fin_primary)
    if mode == "pair":
        fin_sec = financials.get("secondary") or []
        if fin_sec:
            share_count["secondary"] = _share_count_flag(fin_sec)

    # ------------------------------------------------------------------
    # 5. Cycle inflections
    # ------------------------------------------------------------------
    cycles = raw.get("cycle_performance") or []
    cycle_inflections = _cycle_inflections(cycles, mode)

    # ------------------------------------------------------------------
    # 6. EPS stagnation & breakout detector
    # ------------------------------------------------------------------
    eps_inflection_flags: dict = {
        "primary": _eps_inflection_flags(eps_traj.get("primary") or {}),
    }
    if mode == "pair":
        eps_inflection_flags["secondary"] = _eps_inflection_flags(
            eps_traj.get("secondary") or {}
        )

    # ------------------------------------------------------------------
    # 7. Steep relative divergence flags
    # ------------------------------------------------------------------
    steep_relval_flags = _steep_relval_flags(relval, mode)

    # ------------------------------------------------------------------
    # 8. Pair re-rating spread (pair mode only)
    # ------------------------------------------------------------------
    pair_rerate: dict | None = None
    if mode == "pair":
        ppm = relval.get("pair_price_multiplier")
        pem = relval.get("pair_eps_multiple_relval")
        if ppm is not None and pem is not None:
            try:
                ppm_f = float(ppm)
                pem_f = float(pem)
                pair_rerate = {
                    "pair_price_multiplier": ppm_f,
                    "pair_eps_multiple_relval": pem_f,
                    "spread": round(ppm_f - pem_f, 4),
                    "flag": (
                        "price_premium_over_eps"
                        if ppm_f > pem_f
                        else "eps_premium_over_price"
                    ),
                }
            except (TypeError, ValueError):
                pair_rerate = None

    # ------------------------------------------------------------------
    # 8b. Valuation Regime Shift Detector (v1.3)
    # ------------------------------------------------------------------
    valuation_regime_shifts: dict = {
        "primary": _valuation_regime_shift(
            (eps_traj.get("primary") or {}).get("quarterly_ttm_eps") or [],
            primary_name,
        )
    }
    if mode == "pair":
        valuation_regime_shifts["secondary"] = _valuation_regime_shift(
            (eps_traj.get("secondary") or {}).get("quarterly_ttm_eps") or [],
            secondary_name or "Secondary",
        )

    # ------------------------------------------------------------------
    # 9. Ingest & De-duplicate Event Signals and Volatility Shocks (v1.2)
    # ------------------------------------------------------------------
    vol_shocks_raw = raw.get("volatility_and_shocks") or {}
    event_signals_raw = raw.get("event_signals") or {}
    events_out, vol_out = _ingest_and_dedup_events(event_signals_raw, vol_shocks_raw, mode)

    # ------------------------------------------------------------------
    # 10. Assemble auto_flags
    # ------------------------------------------------------------------
    auto_flags: dict = {
        "valuation_gaps": valuation_gaps,
        "exceptional_item_flags": exceptional_flags,
        "annual_pat_swings": annual_pat_swings,
        "eps_divergence_flags": eps_divergence,
        "share_count_change": share_count,
        "cycle_inflections": cycle_inflections,
        "eps_inflection_flags": eps_inflection_flags,
        "steep_relval_flags": steep_relval_flags,
        "valuation_regime_shifts": valuation_regime_shifts,
        "event_signals": events_out,
        "volatility_and_shocks": vol_out,
    }
    if pair_rerate is not None:
        auto_flags["pair_rerate_spread"] = pair_rerate

    benchmark_meta = raw.get("benchmark_meta") or {}
    if benchmark_meta:
        auto_flags["benchmark_meta"] = benchmark_meta

    # ------------------------------------------------------------------
    # 11. Deterministic Severity Ranker (Top 2-4 Scored Priority Quirks)
    # ------------------------------------------------------------------
    priority_quirks = _build_priority_quirks(
        mode=mode,
        primary_name=primary_name,
        secondary_name=secondary_name,
        auto_flags=auto_flags,
        benchmark_meta=benchmark_meta,
    )
    auto_flags["priority_quirks"] = priority_quirks

    # ------------------------------------------------------------------
    # 12. Minified payload (capped + stripped)
    # ------------------------------------------------------------------
    minified = _minify_payload(raw, cap_ttm_quarters, minify)

    return {
        "analysis_mode": mode,
        "primary_name": primary_name,
        "secondary_name": secondary_name,
        "auto_flags": auto_flags,
        "priority_quirks": priority_quirks,
        "minified_payload": minified,
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _validate_schema(raw: dict) -> None:
    """Validate schema_version and required top-level fields."""
    sv = raw.get("schema_version", "")
    if sv != "1.0":
        raise ValueError(
            f"Unsupported schema_version '{sv}'. Expected '1.0'."
        )
    md = raw.get("metadata", {})
    mode = md.get("analysis_mode")
    if mode not in ("solo", "pair"):
        raise ValueError(
            f"analysis_mode must be 'solo' or 'pair', got '{mode}'."
        )
    if not md.get("primary_security"):
        raise ValueError("metadata.primary_security is required.")


def _safe_float(val: Any) -> float | None:
    """Return float(val) or None if not convertible."""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _pct_diff(actual: float, reference: float) -> float | None:
    """Return (actual - reference) / reference * 100, or None."""
    if reference == 0:
        return None
    return round((actual - reference) / abs(reference) * 100, 2)


def _valuation_gap_block(val_snap: dict) -> dict:
    """
    Compute TTM PE vs. median and Forward PE vs. median percentage gaps.
    """
    ttm_pe = _safe_float(val_snap.get("ttm_pe"))
    fwd_pe = _safe_float(val_snap.get("forward_pe"))
    median_pe = _safe_float(val_snap.get("historical_median_pe"))

    result: dict = {}
    if ttm_pe is not None and median_pe is not None:
        gap = _pct_diff(ttm_pe, median_pe)
        result["ttm_pe"] = ttm_pe
        result["historical_median_pe"] = median_pe
        result["ttm_pe_vs_median_pct"] = gap
        result["ttm_pe_direction"] = (
            "premium" if (gap or 0) > 0 else "discount"
        )

    if fwd_pe is not None and median_pe is not None:
        gap = _pct_diff(fwd_pe, median_pe)
        result["forward_pe"] = fwd_pe
        result["forward_pe_vs_median_pct"] = gap
        result["forward_pe_direction"] = (
            "premium" if (gap or 0) > 0 else "discount"
        )

    return result


def _exceptional_item_flags(fin_rows: list) -> list:
    """
    Flag fiscal years where net_income_cr > ebitda_cr OR
    pat_margin_pct > ebitda_margin_pct (classic exceptional item signature).
    """
    flags = []
    for row in fin_rows:
        ni = _safe_float(row.get("net_income_cr"))
        eb = _safe_float(row.get("ebitda_cr"))
        pm = _safe_float(row.get("pat_margin_pct"))
        em = _safe_float(row.get("ebitda_margin_pct"))
        fy = row.get("fiscal_year", "unknown")

        triggered = []
        if ni is not None and eb is not None and ni > eb:
            triggered.append(
                f"net_income_cr ({ni}) > ebitda_cr ({eb})"
            )
        if pm is not None and em is not None and pm > em:
            triggered.append(
                f"pat_margin_pct ({pm}%) > ebitda_margin_pct ({em}%)"
            )
        if triggered:
            flags.append(
                {
                    "fiscal_year": fy,
                    "flags": triggered,
                    "net_income_cr": ni,
                    "ebitda_cr": eb,
                    "pat_margin_pct": pm,
                    "ebitda_margin_pct": em,
                }
            )
    return flags


def _build_q4_ttm_index(quarterly_rows: list) -> dict[str, float]:
    """
    Return {fiscal_year_label → Q4 TTM EPS}.
    Quarter label format: "Q4 FY25" → fiscal year label "FY 2025".
    Handles both "FY25" and "FY2025" styles in quarter labels.
    """
    idx: dict[str, float] = {}
    for q in quarterly_rows:
        label = (q.get("quarter") or "").strip()
        if not label.startswith("Q4"):
            continue
        eps = _safe_float(q.get("ttm_eps"))
        if eps is None:
            continue
        # Normalise to "FY 20XX"
        m = re.search(r"FY\s*(\d{2,4})", label)
        if not m:
            continue
        yr_str = m.group(1)
        if len(yr_str) == 2:
            yr_int = 2000 + int(yr_str)
        else:
            yr_int = int(yr_str)
        # annual_financials uses "FY 2026" format
        idx[f"FY {yr_int}"] = eps
    return idx


def _eps_divergence_flags(fin_rows: list, quarterly_rows: list) -> list:
    """
    Compare annual basic_eps vs. matching Q4 TTM EPS.
    Flag divergences > 25% (filters timing offsets, catches true exceptional items).
    """
    q4_index = _build_q4_ttm_index(quarterly_rows)
    flags = []
    for row in fin_rows:
        fy = (row.get("fiscal_year") or "").strip()   # e.g. "FY 2026"
        annual_eps = _safe_float(row.get("basic_eps"))
        q4_eps = q4_index.get(fy)
        if annual_eps is None or q4_eps is None or q4_eps == 0:
            continue
        div_pct = round(abs(annual_eps - q4_eps) / abs(q4_eps) * 100, 2)
        if div_pct > 25:
            flags.append(
                {
                    "fiscal_year": fy,
                    "annual_basic_eps": annual_eps,
                    "q4_ttm_eps": q4_eps,
                    "divergence_pct": div_pct,
                    "note": (
                        "annual_eps > q4_ttm" if annual_eps > q4_eps else "q4_ttm > annual_eps"
                    ),
                }
            )
    return flags


def _annual_pat_swing_flags(fin_rows: list) -> list:
    """
    Scan consecutive fiscal years in annual_financials_4y and flag any
    single-year YoY change of >= 35% (surge or contraction) in net_income_cr or basic_eps.
    """
    if not fin_rows or len(fin_rows) < 2:
        return []

    def _extract_year(row: dict) -> int:
        fy_raw = str(row.get("fiscal_year") or "")
        m = re.search(r"(\d{2,4})", fy_raw)
        if m:
            val = int(m.group(1))
            return 2000 + val if val < 100 else val
        return 0

    sorted_rows = sorted(fin_rows, key=_extract_year)
    swings = []

    for i in range(1, len(sorted_rows)):
        prev_row = sorted_rows[i - 1]
        curr_row = sorted_rows[i]

        fy_prev = prev_row.get("fiscal_year") or f"FY {i}"
        fy_curr = curr_row.get("fiscal_year") or f"FY {i+1}"
        m_curr = re.search(r"(\d{2,4})", fy_curr)
        compact_fy = f"FY{m_curr.group(1)[-2:]}" if m_curr else fy_curr

        prev_pat = _safe_float(prev_row.get("net_income_cr"))
        curr_pat = _safe_float(curr_row.get("net_income_cr"))
        prev_eps = _safe_float(prev_row.get("basic_eps"))
        curr_eps = _safe_float(curr_row.get("basic_eps"))

        if prev_pat is not None and curr_pat is not None and abs(prev_pat) > 0:
            pct_change = round(((curr_pat - prev_pat) / abs(prev_pat)) * 100, 1)
            if abs(pct_change) >= 35.0:
                direction = "surge" if pct_change > 0 else "contraction"
                swings.append({
                    "fiscal_year": fy_curr,
                    "compact_fy": compact_fy,
                    "prior_fiscal_year": fy_prev,
                    "prior_pat_cr": prev_pat,
                    "current_pat_cr": curr_pat,
                    "pct_change": pct_change,
                    "direction": direction,
                    "prior_eps": prev_eps,
                    "current_eps": curr_eps,
                })
    return swings


def _share_count_flag(fin_rows: list) -> dict:
    """
    Compute 4-year change in basic_avg_shares_cr.
    Flag as 'buyback' (< -1%), 'dilution' (> +1%), or None.
    fin_rows is assumed newest-first (FY 2026 at index 0).
    """
    shares = [
        _safe_float(r.get("basic_avg_shares_cr")) for r in fin_rows
    ]
    # Filter None
    valid = [(fin_rows[i]["fiscal_year"], shares[i]) for i in range(len(shares)) if shares[i] is not None]
    if len(valid) < 2:
        return {"flag": None, "note": "Insufficient data"}

    newest_fy, newest_val = valid[0]
    oldest_fy, oldest_val = valid[-1]

    if oldest_val == 0:
        return {"flag": None, "note": "oldest share count is zero"}

    change_pct = round((newest_val - oldest_val) / abs(oldest_val) * 100, 2)

    flag = None
    if change_pct < -1:
        flag = "buyback"
    elif change_pct > 1:
        flag = "dilution"

    return {
        "oldest_fiscal_year": oldest_fy,
        "newest_fiscal_year": newest_fy,
        "oldest_avg_shares_cr": oldest_val,
        "newest_avg_shares_cr": newest_val,
        "change_pct_4y": change_pct,
        "flag": flag,
    }


def _cycle_trading_days(cycle: dict) -> int | None:
    """Estimate trading days (Mon-Fri) in a cycle from explicit trading_days or start_date/end_date."""
    if cycle.get("trading_days") is not None:
        try:
            return int(cycle["trading_days"])
        except (TypeError, ValueError):
            pass
    sd_raw = cycle.get("start_date")
    ed_raw = cycle.get("end_date")
    if not sd_raw or not ed_raw:
        return None
    try:
        from datetime import date, timedelta
        sd = date.fromisoformat(str(sd_raw)[:10])
        ed = date.fromisoformat(str(ed_raw)[:10])
        if ed < sd:
            return 0
        total_days = (ed - sd).days + 1
        return sum(1 for k in range(total_days) if (sd + timedelta(days=k)).weekday() < 5)
    except Exception:
        return None


def _cycle_inflections(cycles: list, mode: str) -> list[dict]:
    """
    Scan cycle_performance across distinct cycles (excluding 'Full Period' and
    stub cycles shorter than 30 trading days).
    Flag whenever a security flips from underperforming to outperforming
    (or vice versa) vs. the benchmark (or peer in pair mode).
    """
    valid_cycles = []
    for c in cycles:
        if (c.get("phase") or "").strip().lower() == "full period":
            continue
        td = _cycle_trading_days(c)
        if td is not None and td < 30:
            continue
        valid_cycles.append(c)

    if len(valid_cycles) < 2:
        return []

    inflections: list[dict] = []

    # Primary vs Benchmark
    for i in range(len(valid_cycles) - 1):
        c1, c2 = valid_cycles[i], valid_cycles[i + 1]
        p1 = _safe_float(c1.get("primary_return_pct"))
        b1 = _safe_float(c1.get("benchmark_return_pct"))
        p2 = _safe_float(c2.get("primary_return_pct"))
        b2 = _safe_float(c2.get("benchmark_return_pct"))

        if None not in (p1, b1, p2, b2):
            spread1 = round(p1 - b1, 2)
            spread2 = round(p2 - b2, 2)
            # Check sign flip
            if (spread1 < 0 and spread2 > 0) or (spread1 > 0 and spread2 < 0):
                direction = (
                    "underperformed_to_outperformed"
                    if spread2 > 0
                    else "outperformed_to_underperformed"
                )
                inflections.append({
                    "security": "primary",
                    "vs": "benchmark",
                    "from_cycle": c1.get("phase", f"Cycle {i+1}"),
                    "to_cycle": c2.get("phase", f"Cycle {i+2}"),
                    "to_start_date": c2.get("start_date"),
                    "to_end_date": c2.get("end_date"),
                    "from_spread_pct": spread1,
                    "to_spread_pct": spread2,
                    "inflection": direction,
                })

    # Pair mode: Secondary vs Benchmark and Primary vs Secondary
    if mode == "pair":
        for i in range(len(valid_cycles) - 1):
            c1, c2 = valid_cycles[i], valid_cycles[i + 1]
            s1 = _safe_float(c1.get("secondary_return_pct"))
            b1 = _safe_float(c1.get("benchmark_return_pct"))
            s2 = _safe_float(c2.get("secondary_return_pct"))
            b2 = _safe_float(c2.get("benchmark_return_pct"))
            p1 = _safe_float(c1.get("primary_return_pct"))
            p2 = _safe_float(c2.get("primary_return_pct"))

            # Secondary vs benchmark
            if None not in (s1, b1, s2, b2):
                spread1 = round(s1 - b1, 2)
                spread2 = round(s2 - b2, 2)
                if (spread1 < 0 and spread2 > 0) or (spread1 > 0 and spread2 < 0):
                    direction = (
                        "underperformed_to_outperformed"
                        if spread2 > 0
                        else "outperformed_to_underperformed"
                    )
                    inflections.append({
                        "security": "secondary",
                        "vs": "benchmark",
                        "from_cycle": c1.get("phase", f"Cycle {i+1}"),
                        "to_cycle": c2.get("phase", f"Cycle {i+2}"),
                        "to_start_date": c2.get("start_date"),
                        "to_end_date": c2.get("end_date"),
                        "from_spread_pct": spread1,
                        "to_spread_pct": spread2,
                        "inflection": direction,
                    })

            # Primary vs secondary
            if None not in (p1, s1, p2, s2):
                spread1 = round(p1 - s1, 2)
                spread2 = round(p2 - s2, 2)
                if (spread1 < 0 and spread2 > 0) or (spread1 > 0 and spread2 < 0):
                    direction = (
                        "underperformed_to_outperformed"
                        if spread2 > 0
                        else "outperformed_to_underperformed"
                    )
                    inflections.append({
                        "security": "primary",
                        "vs": "secondary",
                        "from_cycle": c1.get("phase", f"Cycle {i+1}"),
                        "to_cycle": c2.get("phase", f"Cycle {i+2}"),
                        "to_start_date": c2.get("start_date"),
                        "to_end_date": c2.get("end_date"),
                        "from_spread_pct": spread1,
                        "to_spread_pct": spread2,
                        "inflection": direction,
                    })

    return inflections


def _eps_inflection_flags(traj_block: dict) -> list[dict]:
    """
    Compare long-term (cagr_10y_pct, cagr_5y_pct) against recent (cagr_3y_pct, cagr_1y_pct).
    - Flag 'stagnation_to_breakout' if 10Y CAGR is sluggish (< 7%) while 3Y or 5Y CAGR
      accelerates sharply (> 12% or +5% spread).
    - Flag 'growth_to_deceleration' if 5Y/10Y CAGR is positive while 1Y/3Y CAGR
      turns negative or drops by > 8 percentage points.
    """
    flags: list[dict] = []
    c10 = _safe_float(traj_block.get("cagr_10y_pct"))
    c5 = _safe_float(traj_block.get("cagr_5y_pct"))
    c3 = _safe_float(traj_block.get("cagr_3y_pct"))
    c1 = _safe_float(traj_block.get("cagr_1y_pct"))

    # Stagnation to breakout
    if c10 is not None and c10 < 7.0:
        c3_accelerates = (c3 is not None and (c3 > 12.0 or (c3 - c10) >= 5.0))
        c5_accelerates = (c5 is not None and (c5 > 12.0 or (c5 - c10) >= 5.0))
        if c3_accelerates or c5_accelerates:
            flags.append({
                "pattern": "stagnation_to_breakout",
                "cagr_10y_pct": c10,
                "cagr_5y_pct": c5,
                "cagr_3y_pct": c3,
                "cagr_1y_pct": c1,
                "note": f"10Y CAGR is sluggish ({c10}%) while medium-term CAGR accelerated sharply (5Y: {c5}%, 3Y: {c3}%)",
            })

    # Growth to deceleration
    has_positive_lt = (c10 is not None and c10 > 0) or (c5 is not None and c5 > 0)
    if has_positive_lt:
        turns_negative = (c1 is not None and c1 < 0) or (c3 is not None and c3 < 0)
        base_lt = c5 if c5 is not None else c10
        drops_sharply = False
        if base_lt is not None:
            if c1 is not None and (base_lt - c1) > 8.0:
                drops_sharply = True
            if c3 is not None and (base_lt - c3) > 8.0:
                drops_sharply = True
        if turns_negative or drops_sharply:
            flags.append({
                "pattern": "growth_to_deceleration",
                "cagr_10y_pct": c10,
                "cagr_5y_pct": c5,
                "cagr_3y_pct": c3,
                "cagr_1y_pct": c1,
                "note": f"Long-term CAGR was positive (10Y: {c10}%, 5Y: {c5}%) but recent CAGR decelerated sharply or turned negative (3Y: {c3}%, 1Y: {c1}%)",
            })

    return flags


def _steep_relval_flags(relval: dict, mode: str) -> list[dict]:
    """
    Flag sustained underperformance (_base100 < 75) or outperformance (_base100 > 150)
    vs. benchmark or peer.
    """
    flags: list[dict] = []

    p_bm = _safe_float(relval.get("primary_vs_benchmark_relval_base100"))
    if p_bm is not None:
        if p_bm < 75.0:
            flags.append({
                "metric": "primary_vs_benchmark_relval_base100",
                "value": p_bm,
                "flag": "sustained_underperformance",
                "threshold": 75.0,
                "note": f"Primary relative value ({p_bm}) < 75 reflects sustained underperformance vs benchmark",
            })
        elif p_bm > 150.0:
            flags.append({
                "metric": "primary_vs_benchmark_relval_base100",
                "value": p_bm,
                "flag": "sustained_outperformance",
                "threshold": 150.0,
                "note": f"Primary relative value ({p_bm}) > 150 reflects sustained outperformance vs benchmark",
            })

    if mode == "pair":
        s_bm = _safe_float(relval.get("secondary_vs_benchmark_relval_base100"))
        if s_bm is not None:
            if s_bm < 75.0:
                flags.append({
                    "metric": "secondary_vs_benchmark_relval_base100",
                    "value": s_bm,
                    "flag": "sustained_underperformance",
                    "threshold": 75.0,
                    "note": f"Secondary relative value ({s_bm}) < 75 reflects sustained underperformance vs benchmark",
                })
            elif s_bm > 150.0:
                flags.append({
                    "metric": "secondary_vs_benchmark_relval_base100",
                    "value": s_bm,
                    "flag": "sustained_outperformance",
                    "threshold": 150.0,
                    "note": f"Secondary relative value ({s_bm}) > 150 reflects sustained outperformance vs benchmark",
                })

        pair_ratio = _safe_float(relval.get("pair_price_ratio_relval_base100"))
        if pair_ratio is not None:
            if pair_ratio < 75.0:
                flags.append({
                    "metric": "pair_price_ratio_relval_base100",
                    "value": pair_ratio,
                    "flag": "sustained_underperformance",
                    "threshold": 75.0,
                    "note": f"Pair price ratio relative value ({pair_ratio}) < 75 reflects sustained underperformance vs peer",
                })
            elif pair_ratio > 150.0:
                flags.append({
                    "metric": "pair_price_ratio_relval_base100",
                    "value": pair_ratio,
                    "flag": "sustained_outperformance",
                    "threshold": 150.0,
                    "note": f"Pair price ratio relative value ({pair_ratio}) > 150 reflects sustained outperformance vs peer",
                })

    return flags


def _minify_payload(raw: dict, cap_ttm: int, minify: bool) -> dict:
    """
    Deep-copy of raw with:
    - quarterly_ttm_eps arrays capped to `cap_ttm` most-recent entries.
    - String values stripped of leading/trailing whitespace.
    """
    import copy
    payload = copy.deepcopy(raw)

    # Cap quarterly_ttm_eps arrays
    eps_traj = payload.get("eps_trajectory", {})
    for security_key in ("primary", "secondary"):
        sec = eps_traj.get(security_key) or {}
        qtm = sec.get("quarterly_ttm_eps")
        if isinstance(qtm, list) and len(qtm) > cap_ttm:
            sec["quarterly_ttm_eps"] = qtm[:cap_ttm]

    # Strip whitespace
    if minify:
        payload = _strip_strings(payload)

    return payload


def _strip_strings(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strip_strings(item) for item in obj]
    if isinstance(obj, str):
        return obj.strip()
    return obj


# ---------------------------------------------------------------------------
# Quirk Pipeline v1.2 & v1.3: Event Ingestion, De-duplication & Severity Ranking
# ---------------------------------------------------------------------------

def _clean_company_name(name: str) -> str:
    """
    Format clean company name for unquoted financial news search:
    - Strip exchange suffixes (.NS, .BO).
    - Strip trailing legal/entity suffixes (LTD, LIMITED, PVT. LTD., PRIVATE LIMITED, PLC, CORP, INC, CO).
    - Strip trailing 'INDIA'.
    - Preserve proper casing, apostrophes, and acronyms (HDFC, CRISIL, UltraTech, Divi's Laboratories).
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
        return name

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
    title_words = []
    for w in words:
        if w.upper() in acronyms:
            title_words.append(w.upper())
        elif w.isupper():
            title_words.append(w.capitalize())
        else:
            title_words.append(w)
    return " ".join(title_words)


def _month_name(date_or_month_str: str) -> str:
    """Convert '2026-01-15' or '2026-01' to 'January 2026'."""
    if not date_or_month_str:
        return ""
    months = [
        "", "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December"
    ]
    parts = str(date_or_month_str).strip().split("-")
    if len(parts) >= 2:
        try:
            yr = parts[0]
            m_idx = int(parts[1])
            if 1 <= m_idx <= 12:
                return f"{months[m_idx]} {yr}"
        except Exception:
            pass
    return str(date_or_month_str)


def _make_search_query(company_name: str, anchor: str, catalyst: str) -> str:
    """
    Construct a clean, natural Indian financial headline search query (6-12 words)
    containing the clean company name, 'India', and natural financial phrasing.
    Strictly bans raw exchange tickers, index tickers, and internal jargon.
    """
    clean_name = _clean_company_name(company_name)
    parts = [clean_name, "India"]
    if anchor:
        parts.append(str(anchor))
    if catalyst:
        parts.append(str(catalyst))

    raw_combined = " ".join(parts)
    banned_tokens = {
        "relval", "base100", "cycle", "ratio", "multiple",
        "pe", "p/e", "news", "price",
    }
    words = []
    for w in raw_combined.split():
        w_clean = re.sub(r"^[^\w\d\-]+|[^\w\d\-]+$", "", w)
        if not w_clean:
            continue
        if w_clean.lower() in banned_tokens:
            continue
        words.append(w_clean)

    if not any(w.lower() == "india" for w in words):
        words.insert(1, "India")

    if len(words) > 12:
        words = words[:12]
    elif len(words) < 6:
        pad = ["earnings", "financial", "growth", "corporate", "market"]
        for p in pad:
            if len(words) >= 6:
                break
            if p.lower() not in [w.lower() for w in words]:
                words.append(p)

    return " ".join(words)


def _valuation_regime_shift(
    quarterly_rows: list,
    company_name: str,
) -> dict | None:
    """
    Core Detector: valuation_regime_shift (v1.3)
    Compares recent 8 quarters (2 years) against prior quarters 9 through 32 (prior 6 years).
    Triggers if |pe_shift_pct| >= 18.0 OR |eps_growth_shift_pp| >= 8.0.
    Identifies regime_direction ('re-rating' or 'de-rating'), driver_type, and inflection_quarter.
    """
    import statistics

    if not quarterly_rows or len(quarterly_rows) < 12:
        return None

    recent_rows = quarterly_rows[:8]
    prior_rows = quarterly_rows[8:32] if len(quarterly_rows) >= 32 else quarterly_rows[8:]

    r_pe = [
        _safe_float(x.get("trailing_pe"))
        for x in recent_rows
        if _safe_float(x.get("trailing_pe")) is not None and (_safe_float(x.get("trailing_pe")) or 0) > 0
    ]
    p_pe = [
        _safe_float(x.get("trailing_pe"))
        for x in prior_rows
        if _safe_float(x.get("trailing_pe")) is not None and (_safe_float(x.get("trailing_pe")) or 0) > 0
    ]

    r_eps_g = [
        _safe_float(x.get("yoy_growth_pct"))
        for x in recent_rows
        if _safe_float(x.get("yoy_growth_pct")) is not None
    ]
    p_eps_g = [
        _safe_float(x.get("yoy_growth_pct"))
        for x in prior_rows
        if _safe_float(x.get("yoy_growth_pct")) is not None
    ]

    med_r_pe = round(float(statistics.median(r_pe)), 2) if r_pe else None
    med_p_pe = round(float(statistics.median(p_pe)), 2) if p_pe else None

    pe_shift_pct: float | None = None
    if med_r_pe is not None and med_p_pe is not None and med_p_pe > 0:
        pe_shift_pct = round(((med_r_pe / med_p_pe) - 1) * 100, 1)

    med_r_eps_g = round(float(statistics.median(r_eps_g)), 1) if r_eps_g else None
    med_p_eps_g = round(float(statistics.median(p_eps_g)), 1) if p_eps_g else None

    eps_growth_shift_pp: float | None = None
    if med_r_eps_g is not None and med_p_eps_g is not None:
        eps_growth_shift_pp = round(med_r_eps_g - med_p_eps_g, 1)

    has_pe_trigger = pe_shift_pct is not None and abs(pe_shift_pct) >= 18.0
    has_eps_trigger = eps_growth_shift_pp is not None and abs(eps_growth_shift_pp) >= 8.0

    if not (has_pe_trigger or has_eps_trigger):
        return None

    # Determine regime_direction ('re-rating' vs 'de-rating')
    # Primary factor is PE shift if triggered; otherwise EPS growth shift
    if has_pe_trigger and not has_eps_trigger:
        regime_direction = "re-rating" if (pe_shift_pct or 0) > 0 else "de-rating"
        driver_type = "multiple_driven"
    elif has_eps_trigger and not has_pe_trigger:
        regime_direction = "re-rating" if (eps_growth_shift_pp or 0) > 0 else "de-rating"
        driver_type = "earnings_driven"
    else:
        # Both triggered
        pe_dir_pos = (pe_shift_pct or 0) > 0
        eps_dir_pos = (eps_growth_shift_pp or 0) > 0
        if pe_dir_pos == eps_dir_pos:
            regime_direction = "re-rating" if pe_dir_pos else "de-rating"
            driver_type = "dual_inflection"
        else:
            # Divergent moves: P/E direction takes priority for multiple re-rating/de-rating
            regime_direction = "re-rating" if pe_dir_pos else "de-rating"
            driver_type = "multiple_driven"

    # Pinpoint inflection_quarter
    # Scan chronologically from the prior window into the recent window
    # to find the first quarter where trailing_pe (or yoy_growth_pct) crossed
    # and stayed above/below prior median for at least 3 consecutive quarters.
    combined_chronological = prior_rows[::-1] + recent_rows[::-1]
    inflection_quarter = None

    # Look for sustained run starting in the transition window (from index max(0, len(prior_rows) - 8))
    scan_start_idx = max(0, len(prior_rows) - 8)
    primary_metric = "pe" if has_pe_trigger else "eps_g"

    for i in range(scan_start_idx, len(combined_chronological) - 2):
        window = combined_chronological[i:i + 3]
        if primary_metric == "pe" and med_p_pe is not None:
            if regime_direction == "re-rating":
                match = all(
                    _safe_float(w.get("trailing_pe")) is not None
                    and (_safe_float(w.get("trailing_pe")) or 0) > med_p_pe
                    for w in window
                )
            else:
                match = all(
                    _safe_float(w.get("trailing_pe")) is not None
                    and (_safe_float(w.get("trailing_pe")) or 0) < med_p_pe
                    for w in window
                )
        else:
            if regime_direction == "re-rating":
                match = all(
                    _safe_float(w.get("yoy_growth_pct")) is not None
                    and (_safe_float(w.get("yoy_growth_pct")) or 0) > (med_p_eps_g or 0)
                    for w in window
                )
            else:
                match = all(
                    _safe_float(w.get("yoy_growth_pct")) is not None
                    and (_safe_float(w.get("yoy_growth_pct")) or 0) < (med_p_eps_g or 0)
                    for w in window
                )

        if match:
            inflection_quarter = window[0].get("quarter")
            break

    # Fallback inflection quarter if no 3-quarter streak in transition window
    if not inflection_quarter and recent_rows:
        inflection_quarter = recent_rows[-1].get("quarter", "Recent Quarters")

    # Format English observation
    clean_name = _clean_company_name(company_name)
    pe_str = f"its median trailing P/E shifted from {med_p_pe}x to {med_r_pe}x ({pe_shift_pct:+.1f}%)" if (med_p_pe and med_r_pe and pe_shift_pct is not None) else "its valuation multiple shifted"
    eps_str = f"while median YoY EPS growth moved from {med_p_eps_g:+.1f}% to {med_r_eps_g:+.1f}%" if (med_p_eps_g is not None and med_r_eps_g is not None) else ""
    driver_clean = driver_type.replace("_", "-")
    article = "an" if driver_clean.startswith("e") else "a"
    observation = f"{clean_name} underwent {article} {driver_clean} {regime_direction} starting around {inflection_quarter}: {pe_str}, {eps_str}."

    return {
        "regime_direction": regime_direction,
        "driver_type": driver_type,
        "recent_median_pe": med_r_pe,
        "prior_median_pe": med_p_pe,
        "pe_shift_pct": pe_shift_pct,
        "recent_median_eps_growth": med_r_eps_g,
        "prior_median_eps_growth": med_p_eps_g,
        "eps_growth_shift_pp": eps_growth_shift_pp,
        "inflection_quarter": inflection_quarter,
        "data_observation": observation,
    }

    return " ".join(filtered_words)


def _ingest_and_dedup_events(
    event_signals_raw: dict,
    vol_shocks_raw: dict,
    mode: str,
) -> tuple[dict, dict]:
    """
    Ingest volatility_and_shocks and event_signals blocks.
    De-duplicate price_shock_events and idiosyncratic_shocks by YYYY-MM:
    Prioritize price_shock_events (exact catalyst date, true return) and drop overlapping
    rolling-vol idiosyncratic shocks for the same YYYY-MM.
    Retain non-overlapping idiosyncratic shocks.
    Extract rev_vs_pat_divergence, deepest_drawdown, share_count_dynamics, range_breakout_events.
    """
    events_out: dict = {"primary": None, "secondary": None}
    vol_out: dict = {
        "benchmark_annualized_vol_median_pct": _safe_float(vol_shocks_raw.get("benchmark_annualized_vol_median_pct")),
        "primary": None,
        "secondary": None,
    }

    sec_keys = ["primary"]
    if mode == "pair":
        sec_keys.append("secondary")

    for sec in sec_keys:
        ev_sec = event_signals_raw.get(sec) or {}
        vl_sec = vol_shocks_raw.get(sec) or {}

        # 1. Price shock events
        raw_price_shocks = ev_sec.get("price_shock_events") or []
        price_shocks = []
        ps_months = set()
        for ps in raw_price_shocks:
            d = str(ps.get("date") or "")
            m = d[:7] if len(d) >= 7 else str(ps.get("month") or "")
            if m:
                ps_months.add(m)
            price_shocks.append({
                "date": d,
                "month": m,
                "window": ps.get("window", "1d"),
                "stock_return_pct": _safe_float(ps.get("stock_return_pct")),
                "excess_return_vs_benchmark_pct": _safe_float(ps.get("excess_return_vs_benchmark_pct")),
                "volume_multiple": _safe_float(ps.get("volume_multiple")),
                "direction": ps.get("direction", "selloff" if (_safe_float(ps.get("stock_return_pct")) or 0) < 0 else "surge"),
            })

        # 2. Idiosyncratic shocks de-duplicated by YYYY-MM
        raw_id_shocks = vl_sec.get("idiosyncratic_shocks") or []
        deduped_id_shocks = []
        for s in raw_id_shocks:
            d = str(s.get("date") or "")
            m = str(s.get("month") or (d[:7] if len(d) >= 7 else ""))
            # De-duplicate by YYYY-MM: drop if month matches a price shock event
            if m in ps_months:
                continue
            deduped_id_shocks.append({
                "date": d,
                "month": m,
                "vol_vs_benchmark_ratio": _safe_float(s.get("vol_vs_benchmark_ratio")),
                "median_vol_ratio": _safe_float(s.get("median_vol_ratio")),
                "volume_multiple": _safe_float(s.get("volume_multiple")),
                "window_return_pct": _safe_float(s.get("window_return_pct")),
                "shock_type": s.get("shock_type", "volume_confirmed_vol_spike"),
            })

        # 3. Structural event signals
        rev_pat = ev_sec.get("rev_vs_pat_divergence")
        deep_dd_raw = ev_sec.get("deepest_drawdown")
        deep_dd = None
        if isinstance(deep_dd_raw, dict):
            dd_val = _safe_float(
                deep_dd_raw.get("max_drawdown_pct")
                if deep_dd_raw.get("max_drawdown_pct") is not None
                else deep_dd_raw.get("drawdown_pct")
            )
            if dd_val is not None and dd_val <= -25.0:
                deep_dd = deep_dd_raw

        share_dyn_raw = ev_sec.get("share_count_dynamics") or {}
        step_changes = share_dyn_raw.get("step_changes") or []
        cd_raw = share_dyn_raw.get("creeping_dilution") or {}
        share_dyn = {
            "step_changes": step_changes,
            "creeping_dilution": cd_raw if cd_raw.get("flagged") is True else None,
        }
        breakouts = ev_sec.get("range_breakout_events") or []

        events_out[sec] = {
            "price_shock_events": price_shocks,
            "rev_vs_pat_divergence": rev_pat,
            "deepest_drawdown": deep_dd,
            "share_count_dynamics": share_dyn,
            "range_breakout_events": breakouts,
        }

        vol_out[sec] = {
            "current_vol_pct": _safe_float(vl_sec.get("current_vol_pct")),
            "median_vol_pct": _safe_float(vl_sec.get("median_vol_pct")),
            "current_vol_vs_benchmark_ratio": _safe_float(vl_sec.get("current_vol_vs_benchmark_ratio")),
            "median_vol_vs_benchmark_ratio": _safe_float(vl_sec.get("median_vol_vs_benchmark_ratio")),
            "p95_vol_vs_benchmark_ratio": _safe_float(vl_sec.get("p95_vol_vs_benchmark_ratio")),
            "idiosyncratic_shocks": deduped_id_shocks,
        }

    return events_out, vol_out


def _build_priority_quirks(
    mode: str,
    primary_name: str,
    secondary_name: str | None,
    auto_flags: dict,
    benchmark_meta: dict | None = None,
) -> list[dict]:
    """
    Business-First Deterministic Severity Ranker (v1.3)
    Converts auto_flags, valuation_regime_shifts, and event signals into a scored,
    prioritized list of top quirks (Top 2 to 4 items).

    Tiers:
      Tier 1 — Regime Shift & Core Business (Score 90–100):
        - valuation_regime_shift — Score 100 (Lead catalyst card when present)
        - PAT > EBITDA exceptional items — Score 96
        - rev_vs_pat_divergence (operating leverage / margin drag) — Score 94
        - eps_inflection_flags (stagnation_to_breakout / growth_to_deceleration) — Score 92
          (skipped if already captured by an earnings_driven valuation_regime_shift for the same security)
        - Major share_count_dynamics (step_changes, creeping_dilution, or |change_4y| >= 2.0%) — Score 90
      Tier 2 — Market Regime & Earnings Quality (Score 75–88):
        - Annual vs TTM EPS divergence > 25% — Score 84
        - cycle_inflections (recent transitions weighted higher) — Score 80
        - pair_rerating_spread (|spread| > 0.5x) and steep_relval_flags — Score 78
        - deepest_drawdown (<= -30% and trough_date >= '2020-01') — Score 76
      Tier 3 — Recent Event Shocks & Snapshot Valuation (Score 60–72):
        - price_shock_events / idiosyncratic_shocks (>= 2021-01-01, capped at max 1 shock card) — Score 70
        - valuation_gaps (> 20% vs median; only if no regime shift fired for that security, max 1) — Score 65

    Strict filler suppression: ignores share count shifts < 1.0% and margin shifts < 100 bps.
    Pair-mode balance quota: at least 1 pair, 1 primary, 1 secondary when available.
    """
    candidates: list[dict] = []
    sec_keys = ["primary"]
    if mode == "pair":
        sec_keys.append("secondary")

    # Track securities that triggered valuation_regime_shift
    regime_shift_secs: set[str] = set()
    earnings_driven_regime_secs: set[str] = set()

    # ═════════════════════════════════════════════════════════════════
    # 1. TIER 1 CANDIDATES (90 - 100)
    # ═════════════════════════════════════════════════════════════════

    # 1a. Core Detector: Valuation Regime Shift (Score 100)
    v_shifts = auto_flags.get("valuation_regime_shifts") or {}
    for sec in sec_keys:
        v_shift = v_shifts.get(sec)
        if not v_shift:
            continue
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        regime_shift_secs.add(sec)
        driver = v_shift.get("driver_type", "multiple_driven")
        direction = v_shift.get("regime_direction", "re-rating")
        if driver == "earnings_driven":
            earnings_driven_regime_secs.add(sec)

        inf_q = v_shift.get("inflection_quarter") or "Recent Quarters"
        # Extract calendar year from inflection quarter for news search
        inf_m = re.search(r"FY\s*(\d{2,4})", str(inf_q), flags=re.IGNORECASE)
        inf_yr = ("20" + inf_m.group(1)) if (inf_m and len(inf_m.group(1)) == 2) else (inf_m.group(1) if inf_m else "Recent")

        pe_shift = v_shift.get("pe_shift_pct")
        g_shift = v_shift.get("eps_growth_shift_pp")
        shift_detail = f"P/E {pe_shift:+.1f}%" if pe_shift is not None else ""
        if g_shift is not None:
            shift_detail = f"{shift_detail}, EPS Growth {g_shift:+.1f}pp".strip(", ")

        if direction == "re-rating":
            val_query = f"{cname} India stock rally {inf_yr} earnings growth drivers"
        else:
            val_query = f"{cname} India stock underperformance {inf_yr} margin pressure"

        driver_clean = driver.replace("_", "-")
        article = "an" if driver_clean.startswith("e") else "a"

        candidates.append({
            "title": f"{cname}: Structural Valuation {direction.capitalize()} ({inf_q})",
            "category": "Valuation Re-rating",
            "security": sec,
            "severity_tier": 1,
            "score": 100.0,
            "data_observation": v_shift.get("data_observation", f"{cname} underwent {article} {driver_clean} {direction} starting around {inf_q}."),
            "research_question": f"What structural business changes drove the market to {direction} {cname} starting around {inf_q}?",
            "suggested_query": val_query,
            "date_or_period": inf_q,
            "raw_signal": v_shift,
        })

    # 1b. Exceptional Item Flags (PAT > EBITDA or PAT margin > EBITDA margin) — Score 96
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        for item in (auto_flags.get("exceptional_item_flags") or {}).get(sec, []):
            fy = item.get("fiscal_year", "Recent FY")
            ni = item.get("net_income_cr")
            eb = item.get("ebitda_cr")
            pm = item.get("pat_margin_pct")
            em = item.get("ebitda_margin_pct")
            candidates.append({
                "title": f"{cname}: Exceptional Net Income Exceeded EBITDA in {fy}",
                "category": "Margin / Exceptional Item",
                "security": sec,
                "severity_tier": 1,
                "score": 96.0,
                "data_observation": f"In {fy}, net income of ₹{ni:,.2f} Cr exceeded EBITDA of ₹{eb:,.2f} Cr (PAT margin {pm}% vs EBITDA margin {em}%), signaling major non-operating or exceptional income.",
                "research_question": f"What exceptional gain, subsidiary dividend, or tax adjustment caused net income to exceed EBITDA in {fy}?",
                "suggested_query": _make_search_query(cname, "", f"exceptional gain {fy} results"),
                "date_or_period": fy,
                "raw_signal": item,
            })

    # 1b2. Annual PAT Swings (>= 35% YoY surge or contraction) — Score 95
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        for item in (auto_flags.get("annual_pat_swings") or {}).get(sec, []):
            fy = item.get("compact_fy") or item.get("fiscal_year", "Recent FY")
            p_pat = item.get("prior_pat_cr")
            c_pat = item.get("current_pat_cr")
            pct = item.get("pct_change", 0)
            direction = item.get("direction", "contraction")
            dir_title = "Surge" if direction == "surge" else "Contraction"

            candidates.append({
                "title": f"{cname}: Annual PAT {dir_title} of {pct:+.1f}% in {fy}",
                "category": "Margin / Exceptional Item",
                "security": sec,
                "severity_tier": 1,
                "score": 95.0,
                "data_observation": f"In {fy}, net profit (PAT) moved from ₹{p_pat:,.1f} Cr to ₹{c_pat:,.1f} Cr ({pct:+.1f}% YoY), marking a material annual earnings {direction}.",
                "research_question": f"What operational headwinds, margin pressures, or exceptional provisions drove the {pct:+.1f}% PAT {direction} for {cname} in {fy}?",
                "suggested_query": _make_search_query(cname, fy, f"net profit {'decline margin pressure' if pct < 0 else 'earnings growth drivers'}"),
                "date_or_period": fy,
                "raw_signal": item,
            })

    # 1c. Revenue vs PAT Divergence (Operating Leverage Expansion or Margin Compression Drag) — Score 94
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        r_pat = ((auto_flags.get("event_signals") or {}).get(sec) or {}).get("rev_vs_pat_divergence") or {}
        spread = _safe_float(
            r_pat.get("spread_pp")
            if r_pat.get("spread_pp") is not None
            else (r_pat.get("spread_pct") if r_pat.get("spread_pct") is not None else r_pat.get("spread"))
        )
        if spread is not None and abs(spread) >= 1.0:
            period = r_pat.get("period", "3-Year Period")
            r_cagr = _safe_float(
                r_pat.get("rev_cagr_3y_pct")
                if r_pat.get("rev_cagr_3y_pct") is not None
                else r_pat.get("rev_cagr_pct", 0)
            ) or 0
            p_cagr = _safe_float(
                r_pat.get("pat_cagr_3y_pct")
                if r_pat.get("pat_cagr_3y_pct") is not None
                else r_pat.get("pat_cagr_pct", 0)
            ) or 0
            sig = str(r_pat.get("signal") or ("operating_leverage" if p_cagr > r_cagr else "margin_compression"))
            div_label = "Operating Leverage Expansion" if "leverage" in sig.lower() else "Margin Compression Drag"
            margin_kw = "expansion" if "leverage" in sig.lower() else "compression"
            candidates.append({
                "title": f"{cname}: {div_label} over {period}",
                "category": "Margin / Exceptional Item",
                "security": sec,
                "severity_tier": 1,
                "score": 94.0,
                "data_observation": f"Over {period}, revenue CAGR was {r_cagr}% while PAT CAGR was {p_cagr}% (spread of {spread:+.1f}%), indicating {div_label.lower()}.",
                "research_question": f"What structural operational factors drove the {spread:+.1f}% growth spread between revenue and PAT over {period}?",
                "suggested_query": _make_search_query(cname, "", f"operating margin {margin_kw} FY25 FY26"),
                "date_or_period": period,
                "raw_signal": r_pat,
            })

    # 1d. EPS Inflection Flags (stagnation_to_breakout / growth_to_deceleration) — Score 92
    for sec in sec_keys:
        if sec in earnings_driven_regime_secs:
            # Skip if already fully captured by an earnings_driven valuation_regime_shift for the same security
            continue
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        for infl in (auto_flags.get("eps_inflection_flags") or {}).get(sec, []):
            pat = infl.get("pattern", "inflection")
            pat_label = "Stagnation to Breakout" if pat == "stagnation_to_breakout" else "Growth Deceleration"
            c10 = infl.get("cagr_10y_pct")
            c5 = infl.get("cagr_5y_pct")
            c3 = infl.get("cagr_3y_pct")
            c1 = infl.get("cagr_1y_pct")
            candidates.append({
                "title": f"{cname}: EPS {pat_label}",
                "category": "EPS Inflection / Stagnation",
                "security": sec,
                "severity_tier": 1,
                "score": 92.0,
                "data_observation": f"Long-term 10Y EPS CAGR was {c10}% while medium/short-term CAGR shifted to 5Y: {c5}%, 3Y: {c3}%, 1Y: {c1}%.",
                "research_question": f"What fundamental catalyst caused earnings growth to inflect from long-term trends?",
                "suggested_query": _make_search_query(cname, "", "earnings growth acceleration turnaround catalyst"),
                "date_or_period": "Medium-term",
                "raw_signal": infl,
            })

    # 1e. Major Share Count Dynamics (step changes, creeping dilution, or 4Y change >= 2.0%) — Score 90
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        sh_dyn = ((auto_flags.get("event_signals") or {}).get(sec) or {}).get("share_count_dynamics") or {}
        has_dyn_added = False

        # Step changes
        for st in sh_dyn.get("step_changes", []):
            pct = st.get("pct_change", 0)
            fy = st.get("fiscal_year", "")
            st_type = st.get("type", "share_count_step_change")
            if abs(pct) >= 1.5:
                action_kw = "merger dilution" if pct > 0 else "share buyback"
                candidates.append({
                    "title": f"{cname}: {st_type.capitalize()} of {pct:+.1f}% in {fy}",
                    "category": "Capital Allocation / Share Count",
                    "security": sec,
                    "severity_tier": 1,
                    "score": 90.0,
                    "data_observation": f"In {fy}, outstanding shares shifted by {pct:+.1f}% ({st.get('from_shares_cr')} Cr to {st.get('to_shares_cr')} Cr) via {st_type}.",
                    "research_question": f"What strategic rationale drove the {pct:+.1f}% {st_type} in {fy}?",
                    "suggested_query": _make_search_query(cname, "", f"{action_kw} {fy}"),
                    "date_or_period": fy,
                    "raw_signal": st,
                })
                has_dyn_added = True

        # Creeping dilution
        cd = sh_dyn.get("creeping_dilution") or {}
        if cd.get("flagged") is True and (cd.get("total_dilution_pct") or 0) >= 1.5:
            tot_dil = cd.get("total_dilution_pct")
            span = cd.get("span_years", 4)
            candidates.append({
                "title": f"{cname}: Creeping Share Dilution ({tot_dil:+.1f}% over {span} Years)",
                "category": "Capital Allocation / Share Count",
                "security": sec,
                "severity_tier": 1,
                "score": 90.0,
                "data_observation": f"Total shares diluted by {tot_dil:+.1f}% across {span} fiscal years without a single-year restructuring event.",
                "research_question": f"What drove recurring share issuance leading to {tot_dil:+.1f}% cumulative dilution?",
                "suggested_query": _make_search_query(cname, "", f"share dilution equity capital {span} years"),
                "date_or_period": f"{span}-Year Period",
                "raw_signal": cd,
            })
            has_dyn_added = True

        # Fallback to 4-year share_count_change if change >= 2.0%
        if not has_dyn_added:
            sh_4y = (auto_flags.get("share_count_change") or {}).get(sec) or {}
            ch_pct = sh_4y.get("change_pct_4y")
            if ch_pct is not None and abs(ch_pct) >= 2.0:
                flag = sh_4y.get("flag") or ("dilution" if ch_pct > 0 else "buyback")
                action_kw = "merger dilution" if ch_pct > 0 else "share buyback"
                new_fy = sh_4y.get("newest_fiscal_year", "")
                candidates.append({
                    "title": f"{cname}: 4-Year Share Count {flag.capitalize()} ({ch_pct:+.1f}%)",
                    "category": "Capital Allocation / Share Count",
                    "security": sec,
                    "severity_tier": 1,
                    "score": 90.0,
                    "data_observation": f"Basic average shares shifted by {ch_pct:+.1f}% from {sh_4y.get('oldest_fiscal_year')} to {sh_4y.get('newest_fiscal_year')}.",
                    "research_question": f"What capital management decisions drove the 4-year {flag} of {ch_pct:+.1f}%?",
                    "suggested_query": _make_search_query(cname, "", f"{action_kw} {new_fy}"),
                    "date_or_period": "4-Year Period",
                    "raw_signal": sh_4y,
                })

    # ═════════════════════════════════════════════════════════════════
    # 2. TIER 2 CANDIDATES (75 - 88)
    # ═════════════════════════════════════════════════════════════════

    # 2a. Annual vs Q4 TTM EPS Divergence > 25% — Score 86 (consolidated 2+ years) / 84 (single)
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        div_items = (auto_flags.get("eps_divergence_flags") or {}).get(sec, [])
        if not div_items:
            continue

        if len(div_items) >= 2:
            # Group into one single consolidated quirk ordered chronologically
            def _fy_sort_num(x: dict) -> int:
                m = re.search(r"(\d{2,4})", str(x.get("fiscal_year", "")))
                if not m:
                    return 0
                yr = int(m.group(1))
                return 2000 + yr if yr < 100 else yr

            sorted_items = sorted(div_items, key=_fy_sort_num)
            fy_compacts = []
            div_pcts = []
            for it in sorted_items:
                raw_fy = str(it.get("fiscal_year", ""))
                m = re.search(r"(\d{2,4})", raw_fy)
                fy_compacts.append(f"FY{m.group(1)[-2:]}" if m else raw_fy)
                if it.get("divergence_pct") is not None:
                    div_pcts.append(round(float(it["divergence_pct"])))

            period_str = f"{fy_compacts[0]}–{fy_compacts[-1]}"
            div_range_str = f"{min(div_pcts)}%–{max(div_pcts)}%" if div_pcts else "50%+"
            detail_examples = ", ".join(f"{fy_compacts[i]}: {div_pcts[i]}%" for i in range(min(3, len(div_pcts))))

            candidates.append({
                "title": f"{cname}: Recurring Annual vs. Q4 TTM EPS Divergence ({period_str}, {div_range_str})",
                "category": "Margin / Exceptional Item",
                "security": sec,
                "severity_tier": 2,
                "score": 86.0,
                "data_observation": f"Across {period_str}, reported annual basic EPS diverged persistently from reported Q4 TTM EPS by {div_range_str} ({detail_examples}), indicating recurring year-end adjustments, non-operating provisions, or seasonality.",
                "research_question": f"What recurring accounting adjustments, project provisions, or seasonality explain the persistent EPS divergence across {period_str} for {cname}?",
                "suggested_query": f"{cname} India {period_str} exceptional item accounting adjustments net profit",
                "date_or_period": period_str,
                "raw_signal": sorted_items,
            })
        else:
            item = div_items[0]
            fy = item.get("fiscal_year", "Recent FY")
            ann_eps = item.get("annual_basic_eps")
            q4_eps = item.get("q4_ttm_eps")
            div_pct = item.get("divergence_pct")
            fy_year = re.sub(r"[^\d]", "", fy) or fy
            candidates.append({
                "title": f"{cname}: Annual Basic EPS Diverged {div_pct}% from Q4 TTM EPS in {fy}",
                "category": "Margin / Exceptional Item",
                "security": sec,
                "severity_tier": 2,
                "score": 84.0,
                "data_observation": f"In {fy}, annual basic EPS of ₹{ann_eps} diverged by {div_pct}% from reported Q4 TTM EPS of ₹{q4_eps}.",
                "research_question": f"What accounting restatement or year-end adjustment caused annual EPS to diverge from Q4 TTM EPS in {fy}?",
                "suggested_query": f"{cname} India FY {fy_year} exceptional item OR accounting adjustment net profit",
                "date_or_period": fy,
                "raw_signal": item,
            })

    # 2b. Cycle Inflections — Score 80 (prefer recent transitions e.g. Cycle 3 -> Cycle 4 over 2011 transitions)
    for c_inf in auto_flags.get("cycle_inflections") or []:
        sec = c_inf.get("security", "primary")
        vs = c_inf.get("vs", "benchmark")
        from_c = c_inf.get("from_cycle", "Prior Cycle")
        to_c = c_inf.get("to_cycle", "Recent Cycle")
        s1 = c_inf.get("from_spread_pct", 0)
        s2 = c_inf.get("to_spread_pct", 0)
        direction = c_inf.get("inflection", "performance_flip")
        dir_label = "underperformed to outperformed" if direction == "underperformed_to_outperformed" else "outperformed to underperformed"
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        sec_tag = "pair" if vs == "secondary" else sec

        if vs == "secondary":
            partner_name = _clean_company_name(secondary_name or "Peer")
            vs_label = partner_name
            cycle_query = f"{cname} vs {partner_name} stock performance India"
        else:
            vs_label = "Benchmark"
            cycle_query = f"{cname} India stock outperformance underperformance Nifty earnings"

        # Weight score higher for recent cycle transitions
        cycle_nums = [int(n) for n in re.findall(r"\b(?:Cycle\s*)?(\d+)\b", f"{from_c} {to_c}")]
        max_cycle_num = max(cycle_nums) if cycle_nums else 2
        cycle_score = min(83.0, 75.0 + max_cycle_num * 2.0)

        to_sd = c_inf.get("to_start_date")
        to_ed = c_inf.get("to_end_date")
        period_val = f"{to_sd} to {to_ed}" if (to_sd and to_ed) else to_c
        yr_hint = str(to_sd)[:4] if to_sd else ""
        if yr_hint and yr_hint not in cycle_query:
            cycle_query = f"{cycle_query} {yr_hint}"

        candidates.append({
            "title": f"{cname} vs {vs_label}: Performance Inflection ({from_c} to {to_c})",
            "category": "Cycle / Beta Divergence",
            "security": sec_tag,
            "severity_tier": 2,
            "score": cycle_score,
            "data_observation": f"{cname} flipped from {s1:+.1f}% vs {vs_label} in {from_c} to {s2:+.1f}% in {to_c} ({dir_label}).",
            "research_question": f"What market or operating condition caused relative performance vs {vs_label} to flip between {from_c} and {to_c}?",
            "suggested_query": cycle_query,
            "date_or_period": period_val,
            "raw_signal": c_inf,
        })

    # 2c. Pair Re-rating Spread (|spread| > 0.5x in pair mode) — Score 78
    if mode == "pair" and auto_flags.get("pair_rerate_spread"):
        pr = auto_flags["pair_rerate_spread"]
        ppm = pr.get("pair_price_multiplier")
        pem = pr.get("pair_eps_multiple_relval")
        spread = pr.get("spread", 0)
        if abs(spread) >= 0.5:
            p_clean = _clean_company_name(primary_name)
            s_clean = _clean_company_name(secondary_name or "Peer")
            candidates.append({
                "title": f"Pair Valuation Divergence: Price Multiplier Diverges {spread:+.2f}x from EPS Multiple",
                "category": "Cycle / Beta Divergence",
                "security": "pair",
                "severity_tier": 2,
                "score": 78.0,
                "data_observation": f"Pair price multiplier ({ppm:.2f}x) diverged from pair EPS multiple ({pem:.2f}x) by {spread:+.2f}x across the analysis horizon.",
                "research_question": f"Why has the market awarded {p_clean} a persistent valuation multiple expansion over {s_clean}?",
                "suggested_query": _make_search_query(f"{p_clean} {s_clean}", "", "valuation divergence multiple spread"),
                "date_or_period": "Analysis Horizon",
                "raw_signal": pr,
            })

    # 2d. Steep RelVal Flags (< 75 or > 150) — Score 78
    for s_rel in auto_flags.get("steep_relval_flags") or []:
        flag = s_rel.get("flag", "")
        val = s_rel.get("value", 100)
        metric = s_rel.get("metric", "")
        sec = "primary" if "primary" in metric else ("secondary" if "secondary" in metric else "pair")
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name if sec == "secondary" else f"{primary_name} vs {secondary_name}"))
        dir_label = "Sustained Outperformance" if "outperformance" in flag else "Sustained Underperformance"
        candidates.append({
            "title": f"{cname}: {dir_label} (Base 100 RelVal: {val:.1f})",
            "category": "Cycle / Beta Divergence",
            "security": sec,
            "severity_tier": 2,
            "score": 78.0,
            "data_observation": f"Relative value indexed to Base 100 reached {val:.1f}, reflecting {dir_label.lower()} across the horizon.",
            "research_question": f"What structural advantages or headwinds drove sustained relative performance divergence?",
            "suggested_query": _make_search_query(cname, "", "sustained relative outperformance underperformance"),
            "date_or_period": "Analysis Horizon",
            "raw_signal": s_rel,
        })

    # 2d-macro. Macro / Commodity & FX Sensitivity (Score 83.0)
    bmeta = benchmark_meta or auto_flags.get("benchmark_meta") or {}
    b_cat = str(bmeta.get("category") or "").lower()
    if b_cat in ("commodity", "fx"):
        b_label = str(bmeta.get("short_label") or bmeta.get("label") or bmeta.get("id") or "Macro Benchmark")
        b_corr = _safe_float(bmeta.get("return_correlation"))
        b_corr_sec = _safe_float(bmeta.get("secondary_return_correlation"))
        b_hret = _safe_float(bmeta.get("horizon_return_pct"))
        b_beta = _safe_float(bmeta.get("macro_beta"))
        max_abs_corr = max(abs(b_corr or 0.0), abs(b_corr_sec or 0.0))
        if max_abs_corr >= 0.25 or (b_hret is not None and abs(b_hret) >= 25.0):
            cname = _clean_company_name(primary_name)
            b_low = (b_label + " " + str(bmeta.get("id") or "")).lower()
            if "gold" in b_low:
                macro_kw = "gold price tailwinds jewellery demand margin"
            elif "crude" in b_low or "brent" in b_low or "oil" in b_low:
                macro_kw = "crude oil price ATF fuel cost margin"
            else:
                macro_kw = "rupee FX currency revenue export margin"

            corr_txt = f"daily return correlation {b_corr:+.2f}" if b_corr is not None else "macro co-movement"
            beta_txt = f", macro beta {b_beta:+.2f}x" if b_beta is not None else ""
            hret_txt = f"{b_hret:+.1f}%" if b_hret is not None else "significant"
            candidates.append({
                "title": f"{cname}: Sensitivity to {b_label} ({corr_txt})",
                "category": "Macro / Commodity & FX Sensitivity",
                "security": "primary",
                "severity_tier": 2,
                "score": 83.0,
                "data_observation": (
                    f"{b_label} moved {hret_txt} over the horizon with {cname} exhibiting {corr_txt}{beta_txt}."
                ),
                "research_question": (
                    f"How did shifts in {b_label} transmit into {cname}'s operating margins, demand, or earnings trajectory?"
                ),
                "suggested_query": _make_search_query(cname, "", macro_kw),
                "date_or_period": "Analysis Horizon",
                "raw_signal": bmeta,
            })

    # 2e. Deepest Drawdown (drawdown_pct <= -30% and trough_date >= '2020-01') — Score 76
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        dd = ((auto_flags.get("event_signals") or {}).get(sec) or {}).get("deepest_drawdown") or {}
        dd_pct = _safe_float(
            dd.get("max_drawdown_pct")
            if dd.get("max_drawdown_pct") is not None
            else dd.get("drawdown_pct")
        )
        tr = str(dd.get("trough_date") or "")
        if dd_pct is not None and dd_pct <= -30.0 and tr >= "2020-01":
            pk = dd.get("peak_date", "")
            dur = dd.get("underwater_duration_days", 0)
            month_anchor = _month_name(tr)
            recovered = dd.get("recovered", False)
            if dur and dur > 0:
                duration_phrase = f", remaining underwater for {dur} days."
            elif recovered:
                duration_phrase = " before recovering."
            else:
                duration_phrase = " and has not yet recovered its prior peak."
            candidates.append({
                "title": f"{cname}: Deepest Drawdown of {dd_pct:.1f}% ({tr[:7] if tr else 'Trough'})",
                "category": "Event / Volatility Shock",
                "security": sec,
                "severity_tier": 2,
                "score": 76.0,
                "data_observation": f"{cname} suffered a {dd_pct:.1f}% drawdown from {pk} to {tr}{duration_phrase}",
                "research_question": f"What fundamental or macro shock drove the severe {dd_pct:.1f}% peak-to-trough decline?",
                "suggested_query": _make_search_query(cname, "", f"shares fall {month_anchor}"),
                "date_or_period": tr,
                "raw_signal": dd,
            })

    # ═════════════════════════════════════════════════════════════════
    # 3. TIER 3 CANDIDATES (60 - 72)
    # ═════════════════════════════════════════════════════════════════

    # 3a. Recent Event Shocks (date >= "2021-01-01", Score 70, strictly capped at max 1 per memo)
    for sec in sec_keys:
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        ev_sec = (auto_flags.get("event_signals") or {}).get(sec) or {}
        for ps in ev_sec.get("price_shock_events", []):
            d_str = str(ps.get("date") or ps.get("month") or "")
            # Recency Gate: Only consider shocks from the last 5 years (date >= 2021-01-01)
            if d_str < "2021-01-01":
                continue
            exc = ps.get("excess_return_vs_benchmark_pct")
            vm = ps.get("volume_multiple")
            stk_ret = _safe_float(ps.get("stock_return_pct"))
            stk_ret_val = stk_ret if stk_ret is not None else 0.0
            if exc is not None and vm is not None and abs(exc) >= 5.0 and vm >= 2.0:
                month_anchor = _month_name(d_str)
                direction = ps.get("direction", "selloff" if stk_ret_val < 0 else "surge")
                action_kw = f"shares {'jump' if direction == 'surge' else 'fall'} {month_anchor}"
                candidates.append({
                    "title": f"{cname}: {direction.capitalize()} Shock ({exc:+.1f}% vs Benchmark) on {d_str}",
                    "category": "Event / Volatility Shock",
                    "security": sec,
                    "severity_tier": 3,
                    "score": 70.0,
                    "data_observation": f"On {d_str}, {cname} experienced a {direction} with {stk_ret_val:+.1f}% absolute return ({exc:+.1f}% excess return vs benchmark) on {vm:.1f}x average volume.",
                    "research_question": f"What specific catalyst or corporate disclosure triggered the {direction} on {d_str}?",
                    "suggested_query": _make_search_query(cname, "", action_kw),
                    "date_or_period": d_str,
                    "raw_signal": ps,
                })

        # Idiosyncratic Shocks (non-overlapping, date >= 2021-01-01)
        vol_sec = (auto_flags.get("volatility_and_shocks") or {}).get(sec) or {}
        for shock in vol_sec.get("idiosyncratic_shocks", []):
            m = str(shock.get("month") or shock.get("date") or "")
            if m < "2021-01":
                continue
            vr = shock.get("vol_vs_benchmark_ratio")
            vm = shock.get("volume_multiple")
            ret = shock.get("window_return_pct")
            if vr is not None and vm is not None and vr >= 1.5 and vm >= 2.0:
                month_anchor = _month_name(m)
                candidates.append({
                    "title": f"{cname}: Idiosyncratic Volatility Surge ({vr:.2f}x Benchmark) in {m}",
                    "category": "Event / Volatility Shock",
                    "security": sec,
                    "severity_tier": 3,
                    "score": 68.0,
                    "data_observation": f"In {m}, 20-day rolling volatility reached {vr:.2f}x benchmark on {vm:.1f}x volume with {ret:+.1f}% window return.",
                    "research_question": f"What company-specific event drove the idiosyncratic volatility surge in {m}?",
                    "suggested_query": _make_search_query(cname, "", f"volatility spike {month_anchor}"),
                    "date_or_period": m,
                    "raw_signal": shock,
                })

    # 3b. Snapshot Valuation Gaps (> 20% vs median) — Score 65
    # Only include if valuation_regime_shift did NOT already fire for that security; max 1 valuation card per memo
    for sec in sec_keys:
        if sec in regime_shift_secs:
            continue
        cname = _clean_company_name(primary_name if sec == "primary" else (secondary_name or "Secondary"))
        vg = (auto_flags.get("valuation_gaps") or {}).get(sec) or {}
        gap_pct = vg.get("ttm_pe_vs_median_pct")
        med_pe = vg.get("historical_median_pe")
        ttm_pe = vg.get("ttm_pe")
        if gap_pct is not None and abs(gap_pct) >= 20.0 and med_pe is not None and ttm_pe is not None:
            direction = vg.get("ttm_pe_direction", "premium" if gap_pct > 0 else "discount")
            candidates.append({
                "title": f"{cname}: Valuation Trading at {gap_pct:+.1f}% {direction.capitalize()} to Historical Median",
                "category": "Valuation Re-rating",
                "security": sec,
                "severity_tier": 3,
                "score": 65.0,
                "data_observation": f"TTM P/E of {ttm_pe:.1f}x trades at a {gap_pct:+.1f}% {direction} to historical median of {med_pe:.1f}x.",
                "research_question": f"What structural reassessment of growth or return metrics explains this valuation {direction}?",
                "suggested_query": _make_search_query(cname, "", f"valuation {direction} historical median"),
                "date_or_period": "Current",
                "raw_signal": vg,
            })

    # ═════════════════════════════════════════════════════════════════
    # 4. FILTERING & PAIR-MODE BALANCE QUOTA SELECTION
    # ═════════════════════════════════════════════════════════════════
    valid = [c for c in candidates if c["score"] >= 50.0]
    valid.sort(key=lambda x: x["score"], reverse=True)

    selected: list[dict] = []
    val_card_secs: set[str] = set()
    shock_count = 0
    max_items = 8 if mode == "pair" else 6

    def _can_add(c: dict) -> bool:
        nonlocal shock_count
        # Max 1 Valuation Re-rating card per security
        if c["category"] == "Valuation Re-rating":
            sec = c.get("security", "primary")
            if sec in val_card_secs:
                return False
        # Max 2 Event / Volatility Shock cards per memo (date >= 2021-01-01)
        if c["category"] == "Event / Volatility Shock" and shock_count >= 2:
            return False
        if any(s["title"] == c["title"] for s in selected):
            return False
        return True

    def _add(c: dict) -> None:
        nonlocal shock_count
        if c["category"] == "Valuation Re-rating":
            val_card_secs.add(c.get("security", "primary"))
        if c["category"] == "Event / Volatility Shock":
            shock_count += 1
        selected.append(c)

    if mode == "pair":
        # Quota Step 1: Head-to-head pair signal (if present)
        pair_candidates = [c for c in valid if c["security"] == "pair"]
        for pc in pair_candidates:
            if _can_add(pc):
                _add(pc)
                break

        # Quota Step 2: Primary signal (if present)
        prim_candidates = [c for c in valid if c["security"] == "primary"]
        for prc in prim_candidates:
            if _can_add(prc):
                _add(prc)
                break

        # Quota Step 3: Secondary signal (if present)
        sec_candidates = [c for c in valid if c["security"] == "secondary"]
        for sc in sec_candidates:
            if _can_add(sc):
                _add(sc)
                break

        # Quota Step 4: Fill remaining slots up to 8 items by highest score
        for c in valid:
            if len(selected) >= max_items:
                break
            if c not in selected and _can_add(c):
                _add(c)
    else:
        # Solo mode: pick top candidates up to 6 items by highest score
        for c in valid:
            if len(selected) >= max_items:
                break
            if _can_add(c):
                _add(c)

    return selected

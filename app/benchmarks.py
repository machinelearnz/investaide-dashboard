# -*- encoding: utf-8 -*-
"""
InvestAide — Multi-Asset Daily Benchmarks Registry & Calendar Aligner
=====================================================================
Centralizes the declarative BENCHMARK_CATALOG (Equity Indices, Commodities in
Native + INR, and Currencies / FX Baskets) and enforces strict NSE
trading-calendar left-join alignment, return-weighted FX compounding with
dynamic weight normalization, and zero/negative safety guardrails.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)

# Declarative ordered catalog of supported multi-asset benchmarks
BENCHMARK_CATALOG: List[Dict[str, Any]] = [
    # 1. Equity Indices
    {
        "id": "^NSEI",
        "label": "NIFTY 50",
        "short_label": "NIFTY 50",
        "group": "Equity Indices",
        "category": "equity",
        "type": "native",
        "ticker": "^NSEI",
        "unit": "pts",
    },
    {
        "id": "^BSESN",
        "label": "BSE SENSEX",
        "short_label": "BSE SENSEX",
        "group": "Equity Indices",
        "category": "equity",
        "type": "native",
        "ticker": "^BSESN",
        "unit": "pts",
    },
    # 2. Commodities (Native & INR)
    {
        "id": "GC=F",
        "label": "Gold Global Futures (USD/oz)",
        "short_label": "Gold (USD/oz)",
        "group": "Commodities (Native & INR)",
        "category": "commodity",
        "type": "native",
        "ticker": "GC=F",
        "unit": "USD/oz",
    },
    {
        "id": "SYNTH:GOLD_INR",
        "label": "Gold Global Parity INR (₹/10g)",
        "short_label": "Gold Parity (₹/10g)",
        "group": "Commodities (Native & INR)",
        "category": "commodity",
        "type": "formula",
        "tickers": ["GC=F", "INR=X"],
        "formula": "(GC=F * INR=X) / 31.1035 * 10.0",
        "unit": "₹/10g",
    },
    {
        "id": "GOLDBEES.NS",
        "label": "Gold India ETF (GOLDBEES INR)",
        "short_label": "Gold ETF (INR)",
        "group": "Commodities (Native & INR)",
        "category": "commodity",
        "type": "native",
        "ticker": "GOLDBEES.NS",
        "unit": "₹",
    },
    {
        "id": "BZ=F",
        "label": "Brent Crude Oil (USD/bbl)",
        "short_label": "Brent Crude (USD/bbl)",
        "group": "Commodities (Native & INR)",
        "category": "commodity",
        "type": "native",
        "ticker": "BZ=F",
        "unit": "USD/bbl",
    },
    {
        "id": "SYNTH:CRUDE_INR",
        "label": "Brent Crude Oil INR (₹/bbl)",
        "short_label": "Brent Crude (₹/bbl)",
        "group": "Commodities (Native & INR)",
        "category": "commodity",
        "type": "formula",
        "tickers": ["BZ=F", "INR=X"],
        "formula": "BZ=F * INR=X",
        "unit": "₹/bbl",
    },
    # 3. Currencies & FX Baskets
    {
        "id": "INR=X",
        "label": "USD / INR Spot",
        "short_label": "USD/INR Spot",
        "group": "Currencies & FX Baskets",
        "category": "fx",
        "type": "native",
        "ticker": "INR=X",
        "unit": "INR",
    },
    {
        "id": "DX-Y.NYB",
        "label": "ICE US Dollar Index (DXY)",
        "short_label": "US Dollar Index (DXY)",
        "group": "Currencies & FX Baskets",
        "category": "fx",
        "type": "native",
        "ticker": "DX-Y.NYB",
        "unit": "Index",
    },
    {
        "id": "SYNTH:INR_IT_BASKET",
        "label": "IT Revenue-Weighted FX Basket (INR/FCY)",
        "short_label": "IT FX Basket",
        "group": "Currencies & FX Baskets",
        "category": "fx",
        "type": "basket",
        "weights": {
            "INR=X": 0.60,
            "EURINR=X": 0.20,
            "GBPINR=X": 0.12,
            "AUDINR=X": 0.08,
        },
        "unit": "Base 100",
    },
    {
        "id": "SYNTH:INR_TWI_BASKET",
        "label": "Trade-Weighted INR Proxy Basket (INR/FCY)",
        "short_label": "INR TWI Basket",
        "group": "Currencies & FX Baskets",
        "category": "fx",
        "type": "basket",
        "weights": {
            "INR=X": 0.40,
            "EURINR=X": 0.20,
            "CNYINR=X": 0.15,
            "GBPINR=X": 0.10,
            "JPYINR=X": 0.10,
            "HKDINR=X": 0.05,
        },
        "unit": "Base 100",
    },
    # ------------------------------------------------------------------
    # 4. Sector & Thematic Indices (NSE)
    # ------------------------------------------------------------------
    {
        "id": "^NSEBANK",
        "label": "Nifty Bank",
        "short_label": "NIFTY BANK",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXIT",
        "label": "Nifty IT",
        "short_label": "NIFTY IT",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXFMCG",
        "label": "Nifty FMCG",
        "short_label": "NIFTY FMCG",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXPHARMA",
        "label": "Nifty Pharma",
        "short_label": "NIFTY PHARMA",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXAUTO",
        "label": "Nifty Auto",
        "short_label": "NIFTY AUTO",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXMETAL",
        "label": "Nifty Metal",
        "short_label": "NIFTY METAL",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXENERGY",
        "label": "Nifty Energy",
        "short_label": "NIFTY ENERGY",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXREALTY",
        "label": "Nifty Realty",
        "short_label": "NIFTY REALTY",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "NIFTY_FIN_SERVICE.NS",
        "label": "Nifty Financial Services",
        "short_label": "NIFTY FIN SERV",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXINFRA",
        "label": "Nifty Infra",
        "short_label": "NIFTY INFRA",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXPSUBANK",
        "label": "Nifty PSU Bank",
        "short_label": "NIFTY PSU BANK",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXCONSUM",
        "label": "Nifty India Consumption",
        "short_label": "NIFTY CONSUMPTION",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXPSE",
        "label": "Nifty PSE",
        "short_label": "NIFTY PSE",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
    {
        "id": "^CNXMNC",
        "label": "Nifty MNC",
        "short_label": "NIFTY MNC",
        "group": "Sector Indices",
        "category": "equity",
        "type": "native",
        "unit": "pts",
    },
]

NON_CORPORATE_INDEX_TICKERS = {
    "NIFTY_FIN_SERVICE.NS",
    "NIFTY_MIDCAP_100.NS",
}


def is_index_ticker(ticker: Optional[str]) -> bool:
    """Return True if ticker is a market/sector index or synthetic benchmark (no corporate EPS/financials)."""
    if not ticker:
        return False
    t = str(ticker).strip().upper()
    if t.startswith("^") or t.startswith("SYNTH:"):
        return True
    if t in NON_CORPORATE_INDEX_TICKERS:
        return True
    if t in BENCHMARK_BY_ID:
        return True
    return False

BENCHMARK_BY_ID: Dict[str, Dict[str, Any]] = {item["id"]: item for item in BENCHMARK_CATALOG}

BENCHMARK_ALIASES: Dict[str, str] = {
    "NIFTY50": "^NSEI",
    "NIFTY 50": "^NSEI",
    "SENSEX": "^BSESN",
    "BSE SENSEX": "^BSESN",
}


def resolve_benchmark_id(bench_id: Optional[str]) -> str:
    """Resolve legacy aliases (e.g. 'NIFTY50' -> '^NSEI') to canonical catalog IDs."""
    if not bench_id:
        return "^NSEI"
    cleaned = str(bench_id).strip()
    if cleaned in BENCHMARK_BY_ID:
        return cleaned
    upper = cleaned.upper()
    if upper in BENCHMARK_ALIASES:
        return BENCHMARK_ALIASES[upper]
    return cleaned


def get_benchmark_spec(bench_id: Optional[str]) -> Dict[str, Any]:
    """Return full declarative metadata for `bench_id`, with safe equity fallback."""
    rid = resolve_benchmark_id(bench_id)
    if rid in BENCHMARK_BY_ID:
        return dict(BENCHMARK_BY_ID[rid])
    return {
        "id": rid,
        "label": rid,
        "short_label": rid[:22],
        "group": "Equity Indices",
        "category": "equity",
        "type": "native",
        "ticker": rid,
        "unit": "pts",
    }


def get_benchmark_label(bench_id: Optional[str]) -> str:
    return get_benchmark_spec(bench_id)["label"]


def get_benchmark_short_label(bench_id: Optional[str]) -> Optional[str]:
    rid = resolve_benchmark_id(bench_id)
    if rid in BENCHMARK_BY_ID:
        return BENCHMARK_BY_ID[rid]["short_label"]
    return None


def get_grouped_benchmark_choices() -> List[Tuple[str, List[Tuple[str, str]]]]:
    """Return Django `<optgroup>`-compatible grouped choices from BENCHMARK_CATALOG."""
    groups_order: List[str] = []
    grouped: Dict[str, List[Tuple[str, str]]] = {}
    for item in BENCHMARK_CATALOG:
        grp = item["group"]
        if grp not in grouped:
            groups_order.append(grp)
            grouped[grp] = []
        grouped[grp].append((item["id"], item["label"]))
    return [(g, grouped[g]) for g in groups_order]


def normalize_daily_series(raw_series: Optional[pd.Series]) -> pd.Series:
    """
    Strip timezone awareness, normalize timestamps to midnight dates, drop NaNs/non-positive
    outliers where appropriate, and deduplicate keeping the last observation per day.
    """
    if raw_series is None or not isinstance(raw_series, pd.Series) or raw_series.empty:
        return pd.Series(dtype=float)

    s = pd.to_numeric(raw_series, errors="coerce").dropna().copy()
    if s.empty:
        return pd.Series(dtype=float)

    idx = pd.to_datetime(s.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    # Strictly positive guardrail (avoids corrupt 0/negative distortion in futures/log scale)
    s = s[s > 0]
    return s


def download_yfinance_close(ticker: str, start_date: Any, end_date: Any) -> pd.Series:
    """Fetch daily Close/Adj Close series from yfinance with Ticker.history fallback and 15m cache."""
    cache_key = f"ia_bench_close:{ticker}:{str(start_date)[:10]}:{str(end_date)[:10]}"
    try:
        from django.core.cache import cache
        cached = cache.get(cache_key)
        if cached is not None and isinstance(cached, pd.Series) and not cached.empty:
            return cached.copy()
    except Exception:
        cache = None

    temp_data = None
    try:
        downloaded = yf.download(ticker, start=start_date, end=end_date, progress=False)
        if downloaded is not None and not downloaded.empty:
            if isinstance(downloaded.columns, pd.MultiIndex):
                lvl0 = downloaded.columns.get_level_values(0)
                if "Adj Close" in lvl0:
                    temp_data = downloaded.xs("Adj Close", axis=1, level=0)
                elif "Close" in lvl0:
                    temp_data = downloaded.xs("Close", axis=1, level=0)
            else:
                if "Adj Close" in downloaded.columns:
                    temp_data = downloaded["Adj Close"]
                elif "Close" in downloaded.columns:
                    temp_data = downloaded["Close"]
            if isinstance(temp_data, pd.DataFrame):
                temp_data = temp_data.iloc[:, 0]
    except Exception:
        temp_data = None

    if temp_data is None or (isinstance(temp_data, pd.Series) and temp_data.empty):
        try:
            hist = yf.Ticker(ticker).history(start=start_date, end=end_date)
            if hist is not None and not hist.empty:
                if "Adj Close" in hist.columns:
                    temp_data = hist["Adj Close"]
                elif "Close" in hist.columns:
                    temp_data = hist["Close"]
                if isinstance(temp_data, pd.DataFrame):
                    temp_data = temp_data.iloc[:, 0]
        except Exception:
            temp_data = None

    if temp_data is None:
        return pd.Series(dtype=float)
    norm_s = normalize_daily_series(temp_data)
    if not norm_s.empty:
        try:
            from django.core.cache import cache
            cache.set(cache_key, norm_s, timeout=900)
        except Exception:
            pass
    return norm_s


def align_to_nse_calendar(
    raw_series: pd.Series,
    target_nse_index: pd.DatetimeIndex,
) -> pd.Series:
    """
    Left-join raw daily series onto the NSE trading-day DatetimeIndex (never inner-join).
    Applies `.ffill(limit=3).bfill(limit=2)` so US/UK holidays do not drop NSE trading days
    or create NaN gaps inside the active window.
    """
    s = normalize_daily_series(raw_series)
    if s.empty or target_nse_index is None or len(target_nse_index) == 0:
        return pd.Series(dtype=float)

    norm_target = pd.to_datetime(target_nse_index)
    if getattr(norm_target, "tz", None) is not None:
        norm_target = norm_target.tz_localize(None)
    norm_target = norm_target.normalize()

    aligned = s.reindex(norm_target).ffill(limit=3).bfill(limit=2)
    return aligned.where(aligned > 0)


def compute_return_weighted_fx_basket(
    component_series: Dict[str, pd.Series],
    weights: Dict[str, float],
    target_nse_index: pd.DatetimeIndex,
) -> pd.Series:
    """
    Build a Base-100 return-weighted FX basket on `target_nse_index`:
      1. Left-join & normalize each component onto NSE calendar (.ffill(limit=3).bfill(limit=2)).
      2. Compute daily pct returns per component (preserving missing lookback periods as NaN).
      3. Dynamically normalize active weights per row (w_i / sum(w_active)) when minor
         crosses (e.g. CNYINR=X) start later or have gaps.
      4. Compound `(1.0 + r_basket).cumprod() * 100.0` strictly > 0 with zero NaNs.
    """
    if target_nse_index is None or len(target_nse_index) == 0 or not weights:
        return pd.Series(dtype=float)

    norm_target = pd.to_datetime(target_nse_index)
    if getattr(norm_target, "tz", None) is not None:
        norm_target = norm_target.tz_localize(None)
    norm_target = norm_target.normalize()

    returns_dict: Dict[str, pd.Series] = {}
    valid_weights: Dict[str, float] = {}

    for tkr, w in weights.items():
        raw_s = component_series.get(tkr)
        if raw_s is None or raw_s.empty:
            continue
        aligned = align_to_nse_calendar(raw_s, norm_target)
        if aligned.dropna().shape[0] < 2:
            continue
        # Daily simple return; first trading day of each active cross has NaN (ignored on that row)
        r_i = aligned.pct_change()
        # Keep index clean if internal extreme missing gap occurs
        r_i = r_i.replace([np.inf, -np.inf], np.nan)
        returns_dict[tkr] = r_i
        valid_weights[tkr] = float(w)

    if not returns_dict:
        return pd.Series(dtype=float)

    ret_df = pd.DataFrame(returns_dict, index=norm_target)
    w_ser = pd.Series(valid_weights)

    # Row-wise dynamic weight normalization across active components
    active_mask = ret_df.notna()
    active_w_sum = active_mask.mul(w_ser, axis=1).sum(axis=1)
    weighted_ret_sum = ret_df.fillna(0.0).mul(w_ser, axis=1).sum(axis=1)

    r_basket = pd.Series(
        np.where(active_w_sum > 0, weighted_ret_sum / active_w_sum, 0.0),
        index=norm_target,
    ).fillna(0.0)
    # Anchor day 0 at 0.0 return -> index == 100.00
    r_basket.iloc[0] = 0.0
    # Guard against impossible < -99% single-day corrupt return
    factors = (1.0 + r_basket).clip(lower=1e-4)
    basket_level = factors.cumprod() * 100.0
    return basket_level


def fetch_and_align_benchmark(
    benchmark_id: str,
    target_nse_index: Optional[pd.DatetimeIndex],
    sdate: Any,
    edate: Any,
    fetcher: Optional[Callable[[str, Any, Any], pd.Series]] = None,
) -> pd.Series:
    """
    Resolve a native, formula-based, or return-weighted basket benchmark and align it
    strictly onto `target_nse_index` (the NSE equity trading calendar).
    """
    spec = get_benchmark_spec(benchmark_id)
    fetch_fn = fetcher or download_yfinance_close

    # Add 10-day buffer around start/end so holiday boundary ffill/bfill has full context
    try:
        req_s = pd.to_datetime(sdate).tz_localize(None).normalize() - pd.Timedelta(days=10)
    except Exception:
        req_s = sdate
    try:
        req_e = pd.to_datetime(edate).tz_localize(None).normalize() + pd.Timedelta(days=2)
    except Exception:
        req_e = edate

    b_type = spec.get("type", "native")

    if b_type == "native":
        ticker = spec.get("ticker") or spec["id"]
        raw_s = fetch_fn(ticker, req_s, req_e)
        raw_norm = normalize_daily_series(raw_s)
        if target_nse_index is None or len(target_nse_index) == 0:
            return raw_norm
        return align_to_nse_calendar(raw_norm, target_nse_index)

    if b_type == "formula":
        comp_tickers = spec.get("tickers") or []
        comp_map: Dict[str, pd.Series] = {}
        for tkr in comp_tickers:
            comp_map[tkr] = normalize_daily_series(fetch_fn(tkr, req_s, req_e))

        if target_nse_index is None or len(target_nse_index) == 0:
            # Fallback union index when called standalone without an NSE target calendar
            valid_indices = [s.index for s in comp_map.values() if not s.empty]
            if not valid_indices:
                return pd.Series(dtype=float)
            target_idx = valid_indices[0]
            for idx in valid_indices[1:]:
                target_idx = target_idx.union(idx)
        else:
            target_idx = target_nse_index

        aligned_map = {tkr: align_to_nse_calendar(s, target_idx) for tkr, s in comp_map.items()}
        rid = spec["id"]
        if rid == "SYNTH:GOLD_INR":
            gc = aligned_map.get("GC=F", pd.Series(dtype=float))
            inr = aligned_map.get("INR=X", pd.Series(dtype=float))
            out = (gc * inr) / 31.1035 * 10.0
            return out.where(out > 0)
        if rid == "SYNTH:CRUDE_INR":
            bz = aligned_map.get("BZ=F", pd.Series(dtype=float))
            inr = aligned_map.get("INR=X", pd.Series(dtype=float))
            out = bz * inr
            return out.where(out > 0)
        return pd.Series(dtype=float)

    if b_type == "basket":
        weights = spec.get("weights") or {}
        comp_map = {}
        for tkr in weights.keys():
            comp_map[tkr] = normalize_daily_series(fetch_fn(tkr, req_s, req_e))

        if target_nse_index is None or len(target_nse_index) == 0:
            base_s = comp_map.get("INR=X")
            if base_s is None or base_s.empty:
                non_empty = [s for s in comp_map.values() if not s.empty]
                if not non_empty:
                    return pd.Series(dtype=float)
                base_s = non_empty[0]
            target_idx = base_s.index
        else:
            target_idx = target_nse_index

        return compute_return_weighted_fx_basket(comp_map, weights, target_idx)

    return pd.Series(dtype=float)

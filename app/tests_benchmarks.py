"""
Unit Tests for Multi-Asset Daily Benchmarks (Gold, Crude, FX in Native & INR)
and Macro Sensitivity Quirk Generation.
"""

from unittest.mock import patch

import numpy as np
import pandas as pd
from django.test import TestCase

from app.benchmarks import (
    BENCHMARK_BY_ID,
    BENCHMARK_CATALOG,
    align_to_nse_calendar,
    compute_return_weighted_fx_basket,
    fetch_and_align_benchmark,
    get_grouped_benchmark_choices,
    resolve_benchmark_id,
)
from app.forms import ceform_scale, coffee_can_form
from app.ia_stockcharts import ia_calc_risk_metrics, ia_go_table
from quirk_engine.quirk_preprocessor import preprocess_investaide_json


class BenchmarkCatalogAndFormsTests(TestCase):
    def test_catalog_contains_all_11_multi_asset_benchmarks(self):
        self.assertEqual(len(BENCHMARK_CATALOG), 11)
        expected_ids = {
            "^NSEI",
            "^BSESN",
            "GC=F",
            "SYNTH:GOLD_INR",
            "GOLDBEES.NS",
            "BZ=F",
            "SYNTH:CRUDE_INR",
            "INR=X",
            "DX-Y.NYB",
            "SYNTH:INR_IT_BASKET",
            "SYNTH:INR_TWI_BASKET",
        }
        self.assertEqual(set(BENCHMARK_BY_ID.keys()), expected_ids)

    def test_legacy_aliases_and_grouped_choices(self):
        self.assertEqual(resolve_benchmark_id("NIFTY50"), "^NSEI")
        self.assertEqual(resolve_benchmark_id("SENSEX"), "^BSESN")
        self.assertEqual(resolve_benchmark_id("SYNTH:GOLD_INR"), "SYNTH:GOLD_INR")

        groups = get_grouped_benchmark_choices()
        self.assertEqual(len(groups), 3)
        self.assertEqual(groups[0][0], "Equity Indices")
        self.assertEqual(groups[1][0], "Commodities (Native & INR)")
        self.assertEqual(groups[2][0], "Currencies & FX Baskets")

        form = ceform_scale()
        self.assertEqual(form.fields["benchmark"].initial, "^NSEI")
        cc_form = coffee_can_form()
        self.assertEqual(cc_form.fields["benchmark"].initial, "^NSEI")


class BenchmarkCalendarAlignmentAndSyntheticsTests(TestCase):
    def test_nse_calendar_left_join_holiday_fill(self):
        nse_dates = pd.to_datetime([
            "2025-01-01",
            "2025-01-02",
            "2025-01-03",
            "2025-01-06",
            "2025-01-07",
        ])
        # US futures closed on Jan 1 New Year's Day and have no weekend trading
        raw_series = pd.Series(
            [2650.0, 2665.0, 2680.0],
            index=pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
        )
        aligned = align_to_nse_calendar(raw_series, nse_dates)
        self.assertEqual(list(aligned.index), list(nse_dates))
        # Jan 1 gets backfilled (limit=2), Jan 7 gets forward filled (limit=3)
        self.assertAlmostEqual(float(aligned.iloc[0]), 2650.0)
        self.assertAlmostEqual(float(aligned.iloc[4]), 2680.0)
        self.assertFalse(aligned.isna().any())

    @patch("app.benchmarks.download_yfinance_close")
    def test_synthetic_gold_and_crude_inr_formulas(self, mock_dl):
        dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
        gold_usd = pd.Series([3110.35, 3110.35, 3110.35], index=dates)
        brent_usd = pd.Series([80.0, 82.0, 85.0], index=dates)
        usdinr = pd.Series([85.0, 86.0, 87.0], index=dates)

        def _side_effect(ticker, start_date, end_date):
            if ticker == "GC=F":
                return gold_usd
            if ticker == "BZ=F":
                return brent_usd
            if ticker == "INR=X":
                return usdinr
            return pd.Series(dtype=float)

        mock_dl.side_effect = _side_effect

        gold_inr = fetch_and_align_benchmark("SYNTH:GOLD_INR", dates, "2025-01-01", "2025-01-10")
        # (3110.35 * 85.0) / 31.1035 * 10 = 1000 * 85.0 = 85000.0
        self.assertAlmostEqual(float(gold_inr.iloc[0]), 85000.0, places=2)
        self.assertAlmostEqual(float(gold_inr.iloc[2]), 87000.0, places=2)

        crude_inr = fetch_and_align_benchmark("SYNTH:CRUDE_INR", dates, "2025-01-01", "2025-01-10")
        self.assertAlmostEqual(float(crude_inr.iloc[0]), 80.0 * 85.0, places=2)
        self.assertAlmostEqual(float(crude_inr.iloc[2]), 85.0 * 87.0, places=2)

    def test_return_weighted_fx_basket_dynamic_weight_normalization(self):
        dates = pd.to_datetime([
            "2025-01-01", "2025-01-02", "2025-01-03",
            "2025-01-06", "2025-01-07", "2025-01-08",
        ])
        # EURINR starts 4 trading days later (beyond bfill(limit=2) window) -> days 0-1 stay NaN
        inr_s = pd.Series([80.0, 88.0, 88.0, 88.0, 88.0, 88.0], index=dates)  # +10% on day 1
        eur_s = pd.Series([90.0, 99.0], index=dates[4:])  # +10% on day 5

        basket = compute_return_weighted_fx_basket(
            component_series={"INR=X": inr_s, "EURINR=X": eur_s},
            weights={"INR=X": 0.60, "EURINR=X": 0.40},
            target_nse_index=dates,
        )
        # Day 0: Base 100
        self.assertAlmostEqual(float(basket.iloc[0]), 100.0, places=2)
        # Day 1: only INR=X has a return -> active weight normalized to 1.0 -> +10% => 110.0
        self.assertAlmostEqual(float(basket.iloc[1]), 110.0, places=2)
        # Day 5: EURINR=X active return +10% at active weight 0.40 / 1.00 = 0.40 -> +4% => 110.0 * 1.04 = 114.4
        self.assertAlmostEqual(float(basket.iloc[5]), 114.4, places=2)


class MacroRiskMetricsAndQuirkPreprocessorTests(TestCase):
    def test_risk_metrics_and_table_show_macro_sensitivity_and_correlation(self):
        dates = pd.date_range("2024-01-01", periods=10, freq="B")
        bench = pd.Series(np.linspace(50000, 60000, 10), index=dates)
        stk = pd.Series(np.linspace(3000, 3500, 10), index=dates)
        df = pd.DataFrame({"SYNTH:GOLD_INR": bench, "TITAN.NS": stk}, index=dates)
        cycles = [("Bull Cycle 1", "U", 0, 9)]

        rm = ia_calc_risk_metrics(df, cycles, cycle_type="bull_bear", benchmark_category="commodity")
        self.assertIn("Macro Sensitivity (Beta)", rm.columns)
        self.assertIsNotNone(rm.attrs.get("full_corr1"))
        self.assertGreater(rm.attrs["full_corr1"], 0.9)

        tbl_html = ia_go_table(
            rm,
            "s",
            "Relative performance & macro sensitivity",
            benchmark_spec=BENCHMARK_BY_ID["SYNTH:GOLD_INR"],
        )
        self.assertIn("Full-Period Daily Return Correlation", tbl_html)
        self.assertIn("Macro Sensitivity (Beta)", tbl_html)

    def test_preprocessor_emits_macro_sensitivity_priority_quirk_above_shocks(self):
        payload = {
            "schema_version": "1.0",
            "metadata": {
                "analysis_mode": "solo",
                "benchmark": "SYNTH:GOLD_INR",
                "primary_security": {"ticker": "TITAN.NS", "name": "TITAN COMPANY LTD."},
                "secondary_security": None,
            },
            "benchmark_meta": {
                "id": "SYNTH:GOLD_INR",
                "label": "Gold Global Parity INR (₹/10g)",
                "short_label": "Gold Parity INR",
                "category": "commodity",
                "unit": "₹/10g",
                "horizon_return_pct": 145.0,
                "return_correlation": 0.34,
                "macro_beta": 0.48,
            },
            "valuation_snapshot": {},
            "cycle_performance": [],
            "relative_value_summary": {},
            "eps_trajectory": {},
            "annual_financials_4y": {},
            "volatility_and_shocks": {},
            "event_signals": {},
        }
        prep = preprocess_investaide_json(payload)
        macro_quirks = [
            q for q in prep["priority_quirks"]
            if q["category"] == "Macro / Commodity & FX Sensitivity"
        ]
        self.assertEqual(len(macro_quirks), 1)
        self.assertEqual(macro_quirks[0]["score"], 83.0)
        self.assertIn("Titan Company India", macro_quirks[0]["suggested_query"])
        self.assertNotIn('"', macro_quirks[0]["suggested_query"])

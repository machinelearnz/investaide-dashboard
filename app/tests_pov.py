"""
Unit Tests for Instant Client-Side PoV Switching (`__investAidePoVData`,
server payload boundaries, and template control separation).
"""

import json
from unittest.mock import patch

import numpy as np
import pandas as pd
from django.test import Client, TestCase

from app import ia_stockcharts as sc
from app.benchmarks import BENCHMARK_BY_ID


class PoVPayloadAndTemplateTests(TestCase):
    def tearDown(self):
        sc._LAST_REPORT_DATA = {}

    def test_build_pov_payload_exposes_aligned_daily_series_without_precomputing_slices(self):
        dates = pd.date_range("2024-01-01", periods=10, freq="B")
        bench = pd.Series(np.linspace(22000, 23000, 10), index=dates)
        pri = pd.Series(np.linspace(3000, 3400, 10), index=dates)
        sec = pd.Series(np.linspace(1500, 1650, 10), index=dates)
        prices_df = pd.DataFrame({
            "^NSEI": bench,
            "TITAN.NS": pri,
            "TRENT.NS": sec,
            "Phase": [0] * 10,
        }, index=dates)

        cycles = [("Cycle 1 (Bull)", "U", 0, 5), ("Cycle 2 (Bear)", "D", 5, 9)]
        rm_df = sc.ia_calc_risk_metrics(
            prices_df[["^NSEI", "TITAN.NS", "TRENT.NS"]],
            cycles,
            cycle_type="bull_bear",
            benchmark_category="equity",
        )

        sc._LAST_REPORT_DATA = {
            "benchmark": "^NSEI",
            "benchmark_spec": BENCHMARK_BY_ID["^NSEI"],
            "stk_ticker": "TITAN.NS",
            "stk_ticker2": "TRENT.NS",
            "prices_df": prices_df,
            "cycle_anchor_df": prices_df[["^NSEI"]],
            "risk_metric_df": rm_df,
            "cycles": cycles,
            "cycle_type": "bull_bear",
        }

        payload = sc.ia_build_pov_data_payload(y_scale="Log", cycle_type="bull_bear")
        self.assertIsNotNone(payload)
        self.assertEqual(len(payload["dates"]), 10)
        self.assertEqual(len(payload["benchmark_close"]), 10)
        self.assertEqual(len(payload["primary_close"]), 10)
        self.assertEqual(len(payload["secondary_close"]), 10)
        self.assertTrue(payload["has_secondary"])
        self.assertEqual(len(payload["bull_bear_cycles"]), 2)
        self.assertEqual(payload["bull_bear_cycles"][1]["dir"], "D")
        self.assertIsNotNone(payload["full_period_row"])
        self.assertEqual(payload["full_period_row"]["phase"], "Full Period")

        # Confirm zero pre-computed non-bull/bear PoV views on server
        for forbidden_key in ("calendar_year", "financial_year", "quarterly", "monthly", "pov_slices"):
            self.assertNotIn(forbidden_key, payload)

    @patch("app.views.ia_ai_export.build_ai_analysis_payload")
    @patch("app.views.ia_stockcharts.ia_go_volatility_shocks_chart")
    @patch("app.views.ia_stockcharts.ia_get_security_expectations_widget")
    @patch("app.views.ia_stockcharts.ia_get_company_financials_widget")
    @patch("app.views.ia_stockcharts.ia_go_annual_financial_trends_chart")
    @patch("app.views.ia_stockcharts.ia_build_pov_data_payload")
    @patch("app.views.ia_stockcharts.ia_plot_prices")
    def test_index_view_embeds_pov_json_and_instant_view_badge(
        self,
        mock_plot,
        mock_pov,
        mock_fin_chart,
        mock_fin_tbl,
        mock_exp_tbl,
        mock_vol_chart,
        mock_ai_export,
    ):
        mock_plot.return_value = (
            "<div>reset</div>", "<div>tbl</div>", "<div>eps</div>", "<div>eps_g</div>",
            "<div>ttm</div>", "<div>norm</div>", "<div>stk</div>", "<div>ben</div>",
            "OK", "", "", "", "<div>neps</div>"
        )
        mock_pov.return_value = {
            "benchmark_id": "^NSEI",
            "benchmark_short": "NIFTY 50",
            "benchmark_category": "equity",
            "primary_ticker": "TITAN.NS",
            "primary_short": "TITAN",
            "has_secondary": False,
            "dates": ["2025-01-01", "2025-01-02"],
            "benchmark_close": [24000.0, 24100.0],
            "primary_close": [3300.0, 3350.0],
            "secondary_close": None,
            "bull_bear_cycles": [],
            "full_period_row": None,
        }
        mock_fin_chart.return_value = ""
        mock_fin_tbl.return_value = ""
        mock_exp_tbl.return_value = ""
        mock_vol_chart.return_value = ""
        mock_ai_export.return_value = {"schema_version": "1.0"}

        client = Client()
        resp = client.post("/", data={
            "benchmark": "^NSEI",
            "stock_index": "TITAN.NS",
            "secondary_stock": "NA",
            "sdate": "2025-01-01",
            "edate": "2025-01-10",
            "yaxis_type": "log",
            "cycle_type": "bull_bear",
        })
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("investaide-pov-data", html)
        self.assertIn("window.__investAidePoVData", html)
        self.assertIn("Instant View", html)
        self.assertIn("investaide-pov.js", html)

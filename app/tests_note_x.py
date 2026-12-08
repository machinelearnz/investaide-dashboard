"""
Regression Tests for Note X Production Hardening:
  1. Empty/non-dict LLM outputs trigger failover & raise LLMRoutingError (503) instead of ValidationError('')
  2. Auth failures preserve status 401; Captain Quirk API returns 503 on ValidationError/LLMRoutingError
  3. Stage 3 synthesis passes reasoning_effort="none" and max_tokens=6000
  4. Ticker search requires len(q) >= 3 and timeout=2 for Yahoo fallback
  5. Bounded yfinance caching and module cache pruning keep worker RAM & payload compact
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from django.core.cache import cache
from django.test import Client, TestCase
from pydantic import BaseModel

from app import ia_stockcharts as sc
from quirk_engine.llm_router import LLMRoutingError, analyse_document


class _DummySchema(BaseModel):
    summary: str


class LLMFailoverAndEmptyGuardTests(TestCase):
    @patch("quirk_engine.llm_router._get_litellm")
    def test_empty_response_fails_over_to_next_candidate_model(self, mock_get_ltm):
        mock_ltm = MagicMock()
        mock_ltm.AuthenticationError = type("AuthenticationError", (Exception,), {})
        empty_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=""))])
        good_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"summary": "Recovered cleanly"}'))])
        mock_ltm.completion.side_effect = [empty_resp, good_resp]
        mock_get_ltm.return_value = mock_ltm

        res = analyse_document(
            extracted_text="test",
            system_prompt="test",
            schema_class=_DummySchema,
            api_key="dummy_key",
            model="gemini/gemini-3.5-flash-lite",
        )
        self.assertEqual(res.summary, "Recovered cleanly")
        self.assertEqual(mock_ltm.completion.call_count, 2)

    @patch("quirk_engine.llm_router._get_litellm")
    def test_all_empty_responses_raise_llm_routing_error_503(self, mock_get_ltm):
        mock_ltm = MagicMock()
        mock_ltm.AuthenticationError = type("AuthenticationError", (Exception,), {})
        empty_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="   "))])
        mock_ltm.completion.return_value = empty_resp
        mock_get_ltm.return_value = mock_ltm

        with self.assertRaises(LLMRoutingError) as ctx:
            analyse_document(
                extracted_text="test",
                system_prompt="test",
                schema_class=_DummySchema,
                api_key="dummy_key",
                model="gpt-4o",
            )
        self.assertEqual(ctx.exception.status_code, 503)

    @patch("quirk_engine.llm_router.analyse_document")
    def test_stage3_passes_reasoning_effort_none_and_6000_tokens(self, mock_analyse):
        from quirk_engine.quirk_agent import MarketContextMemo, QuirkItem, QuirkReport, synthesize_context

        mock_analyse.return_value = MarketContextMemo(
            analysis_mode="solo",
            primary_name="Titan Company",
            secondary_name=None,
            executive_summary="Summary text.",
            quirk_analyses=[],
        )
        s1 = QuirkReport(
            analysis_mode="solo",
            executive_hook="Hook.",
            quirks=[
                QuirkItem(
                    title="Titan: Test One",
                    category="Valuation Re-rating",
                    data_observation="Obs 1.",
                    research_question="Why 1?",
                    search_query="Titan Company India FY25 jewellery margin growth",
                ),
                QuirkItem(
                    title="Titan: Test Two",
                    category="Margin / Exceptional Item",
                    data_observation="Obs 2.",
                    research_question="Why 2?",
                    search_query="Titan Company India FY24 operating margin expansion",
                ),
            ],
        )
        synthesize_context(
            minified_payload={"valuation_snapshot": {}},
            auto_flags={},
            stage1_report=s1,
            search_results={},
            primary_name="Titan Company",
            secondary_name=None,
            analysis_mode="solo",
            api_key="dummy_key",
            model="gemini/gemini-3.5-flash-lite",
        )
        self.assertEqual(mock_analyse.call_args.kwargs.get("max_tokens"), 6000)
        self.assertEqual(mock_analyse.call_args.kwargs.get("reasoning_effort"), "none")

    @patch("app.ia_captain_quirk_api.detect_quirks")
    def test_analyze_returns_503_on_llm_routing_error(self, mock_detect):
        mock_detect.side_effect = LLMRoutingError("Empty output", status_code=503)
        client = Client()
        payload = {
            "schema_version": "1.0",
            "metadata": {
                "analysis_mode": "solo",
                "primary_security": {"ticker": "TITAN.NS", "name": "TITAN COMPANY LTD."},
                "secondary_security": None,
            },
            "valuation_snapshot": {},
            "cycle_performance": [],
            "relative_value_summary": {},
            "eps_trajectory": {},
            "annual_financials_4y": {"primary": [], "secondary": None},
        }
        resp = client.post(
            "/api/captain-quirk/analyze/",
            data=json.dumps({"context_json": payload}),
            content_type="application/json",
            HTTP_X_LLM_KEY="dummy_key",
        )
        self.assertEqual(resp.status_code, 503)
        self.assertIn("error", resp.json())


class AutocompleteCacheAndCompactionTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        sc._LAST_SECURITY_DATA.clear()
        sc._LAST_SECURITY_EXPECTATIONS.clear()
        sc._LAST_SECURITY_STATEMENTS.clear()
        sc._LAST_REPORT_DATA = {}

    @patch("app.views._get_ticker_search_session")
    def test_ticker_search_skips_yahoo_under_3_chars_and_uses_2s_timeout(self, mock_get_sess):
        client = Client()
        # 'xz' has 0 local matches, but len < 3 must NOT call Yahoo
        r_short = client.get("/api/ticker-search/", {"q": "xz"})
        self.assertEqual(r_short.status_code, 200)
        self.assertEqual(r_short.json()["results"], [])
        mock_get_sess.assert_not_called()

        # 'xyzzz' has len >= 3 -> calls Yahoo with timeout=2
        mock_sess = MagicMock()
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"quotes": [{"symbol": "XYZZZ.NS", "quoteType": "EQUITY", "shortname": "Xyz Co"}]}
        mock_sess.get.return_value = mock_resp
        mock_get_sess.return_value = mock_sess

        r_long = client.get("/api/ticker-search/", {"q": "xyzzz"})
        self.assertEqual(r_long.status_code, 200)
        self.assertEqual(len(r_long.json()["results"]), 1)
        self.assertEqual(mock_sess.get.call_args.kwargs.get("timeout"), 2)

    @patch("app.ia_stockcharts.yf.download")
    def test_equity_download_and_statements_use_cache_and_prune_globals(self, mock_dl):
        dates = pd.date_range("2025-01-01", periods=5, freq="B")
        df = pd.DataFrame({"Adj Close": [100.0, 101.0, 102.0, 103.0, 104.0], "Volume": [1000] * 5}, index=dates)
        mock_dl.return_value = df

        p1, v1 = sc._download_single_equity_series("TITAN.NS", "2025-01-01", "2025-01-10")
        p2, v2 = sc._download_single_equity_series("TITAN.NS", "2025-01-01", "2025-01-10")
        self.assertEqual(mock_dl.call_count, 1)
        self.assertEqual(len(p1), len(p2))

        sc._LAST_SECURITY_DATA["OLD.NS"] = {"last_price": 10.0}
        sc._LAST_SECURITY_DATA["TITAN.NS"] = {"last_price": 3400.0}
        sc._LAST_REPORT_DATA["plot_div_vol_shock"] = "<div>big html</div>"
        sc.ia_prune_session_caches(["TITAN.NS"])
        self.assertNotIn("OLD.NS", sc._LAST_SECURITY_DATA)
        self.assertIn("TITAN.NS", sc._LAST_SECURITY_DATA)
        self.assertNotIn("plot_div_vol_shock", sc._LAST_REPORT_DATA)

    def test_ia_go_graph_outputs_rounded_compact_plotly_div(self):
        dates = pd.date_range("2024-01-01", periods=10, freq="B")
        df = pd.DataFrame({
            "^NSEI": np.linspace(22000.1234567, 23000.9876543, 10),
            "TITAN.NS": np.linspace(3100.1111111, 3500.9999999, 10),
            "Phase": [0, 0, 1, 1, 1, 1, 0, 0, 0, 0],
        }, index=dates)
        html = sc.ia_go_graph(df, 1, 0, "log", "Relative performance")
        self.assertIn("plotly-graph-div", html)
        self.assertNotIn("22000.1234567", html)
        self.assertNotIn("3500.9999999", html)

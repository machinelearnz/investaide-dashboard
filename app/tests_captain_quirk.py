"""
Automated Verification for Captain Quirk Stateless Endpoints
"""

import json
from pathlib import Path
from django.test import TestCase, Client
from unittest.mock import patch, MagicMock

from quirk_engine.quirk_agent import QuirkReport, QuirkItem, MarketContextMemo, SynthesizedQuirk, SourceCitation

SAMPLE_JSON_PATH = Path("D:/Backup/Rohit/Work/New Technologies/Cookie Can Portfolio/AI Financial Analysis/data/itc_solo.json")


class CaptainQuirkAPITests(TestCase):
    def setUp(self):
        self.client = Client()
        with open(SAMPLE_JSON_PATH, "r", encoding="utf-8") as f:
            self.sample_context = json.load(f)

    @patch("app.ia_captain_quirk_api.detect_quirks")
    @patch("app.ia_captain_quirk_api.search_quirks")
    @patch("app.ia_captain_quirk_api.synthesize_context")
    def test_captain_quirk_analyze_success(self, mock_synth, mock_search, mock_detect):
        # Mock Stage 1
        mock_detect.return_value = QuirkReport(
            analysis_mode="solo",
            executive_hook="ITC exhibited strong operational resilience and valuation expansion.",
            quirks=[
                QuirkItem(
                    title="ITC LTD.: Valuation Regime Shift",
                    category="Valuation Re-rating",
                    data_observation="ITC underwent a sustained P/E multiple expansion.",
                    research_question="What structural shift drove the re-rating?",
                    search_query="ITC Limited India hotels demerger value unlocking",
                ),
                QuirkItem(
                    title="ITC LTD.: Operating Margin Inflection",
                    category="Operational Turnaround",
                    data_observation="ITC operating margin expanded by 350 bps over the period.",
                    research_question="What operational efficiencies or mix improvements occurred?",
                    search_query="ITC Limited FMCG operating margins expansion drivers",
                )
            ]
        )

        # Mock Stage 2
        mock_search.return_value = {
            "ITC Limited India hotels demerger value unlocking": [
                SourceCitation(
                    title="ITC Hotels Demerger Approved",
                    url="https://example.com/itc-hotels",
                    snippet="ITC board approved the demerger of its hotel business into ITC Hotels Ltd.",
                )
            ]
        }

        # Mock Stage 3
        mock_synth.return_value = MarketContextMemo(
            analysis_mode="solo",
            primary_name="ITC LTD.",
            executive_summary="ITC demonstrated strong operating resilience accompanied by capital allocation optimization.",
            quirk_analyses=[
                SynthesizedQuirk(
                    title="ITC LTD.: Valuation Regime Shift",
                    category="Valuation Re-rating",
                    data_observation="ITC underwent a sustained P/E multiple expansion from historical troughs.",
                    market_rationale="The board approved the hotels business demerger, unlocking capital efficiency.",
                    confidence="High",
                    sources=[
                        SourceCitation(
                            title="ITC Hotels Demerger Approved",
                            url="https://example.com/itc-hotels",
                            snippet="ITC board approved the demerger of its hotel business.",
                        )
                    ],
                )
            ],
        )

        response = self.client.post(
            "/api/captain-quirk/analyze/",
            data=json.dumps({"context_json": self.sample_context}),
            content_type="application/json",
            HTTP_X_LLM_PROVIDER="google",
            HTTP_X_LLM_MODEL="gemini-2.5-flash",
            HTTP_X_LLM_KEY="test_dummy_key",
            HTTP_X_TAVILY_KEY="test_dummy_tavily",
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("executive_summary", data)
        self.assertIn("quirk_analyses", data)
        self.assertIn("meta", data)
        self.assertEqual(len(data["quirk_analyses"]), 1)
        self.assertEqual(data["meta"]["analysis_mode"], "solo")
        self.assertEqual(data["meta"]["primary_company"], "ITC LTD.")

    @patch("litellm.completion")
    def test_captain_quirk_chat_success(self, mock_litellm):
        mock_choice = MagicMock()
        mock_choice.message.content = "ITC's P/E multiple expansion was driven by consistent cigarette margin stability and the hotel business demerger announcement."
        mock_resp = MagicMock()
        mock_resp.choices = [mock_choice]
        mock_litellm.return_value = mock_resp

        payload = {
            "context_json": self.sample_context,
            "quirk_memo": {
                "executive_summary": "ITC exhibited valuation multiple expansion.",
                "quirk_analyses": [
                    {
                        "title": "Valuation Regime Shift",
                        "data_observation": "P/E expanded from 15x to 28x.",
                        "market_rationale": "Hotels demerger announcement.",
                        "confidence": "High",
                    }
                ],
            },
            "history": [
                {"role": "user", "content": "What is ITC's valuation trend?"},
                {"role": "assistant", "content": "ITC has re-rated upwards."}
            ],
            "question": "Why did the stock re-rate so strongly?",
        }

        response = self.client.post(
            "/api/captain-quirk/chat/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_LLM_KEY="test_dummy_key",
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("answer", data)
        self.assertIn("citations", data)
        self.assertIn("ITC's P/E multiple", data["answer"])

    def test_select_focused_exa_queries_capping(self):
        from quirk_engine.tavily_search import select_focused_exa_queries, TRACK_VALUATION, TRACK_CORPORATE, TRACK_MACRO
        # Create 6 quirks across various categories
        quirks = [
            QuirkItem(title="P/E Expansion", category="Valuation / Multiple Rerating", data_observation="P/E 15x to 28x", research_question="?", search_query="ITC Limited 2021 PE multiple rerating driver"),
            QuirkItem(title="EPS Jump", category="EPS Inflection", data_observation="EPS +40%", research_question="?", search_query="ITC Limited 2022 EPS jump earnings announcement"),
            QuirkItem(title="Board Buyback", category="Capital Allocation / Share Count", data_observation="Buyback 5%", research_question="?", search_query="ITC Limited 2023 share buyback board meeting"),
            QuirkItem(title="Price Drop", category="Event / Volatility Shock", data_observation="Drop 8%", research_question="?", search_query="ITC Limited 2022 budget cigarette excise duty"),
            QuirkItem(title="Margin Compression", category="Margin Shock", data_observation="EBITDA down 200bps", research_question="?", search_query="ITC Limited 2022 raw material paperboards inflation"),
            QuirkItem(title="Operational Shift", category="Operational Turnaround", data_observation="FMCG profit positive", research_question="?", search_query="ITC Limited FMCG segment turnaround operating profitability"),
        ]
        focused = select_focused_exa_queries(quirks, max_exa_queries=4)
        # Verify strictly capped to <= 4 queries
        self.assertLessEqual(len(focused), 4)
        # Verify tracks are assigned
        tracks = [t for _, t in focused]
        self.assertIn(TRACK_VALUATION, tracks)
        self.assertIn(TRACK_CORPORATE, tracks)
        self.assertIn(TRACK_MACRO, tracks)

    def test_clean_search_warnings_sanitization(self):
        from app.ia_captain_quirk_api import _clean_search_warnings

        # Raw SSL/EOF traceback from Exa
        raw_exa_err = [
            "Exa search failed: HTTPSConnectionPool(host='api.exa.ai', port=443): Max retries exceeded ... SSLEOFError(8, '[SSL: UNEXPECTED_EOF_WHILE_READING]')",
            "Exa search failed for 'ITC.NS': ConnectTimeout",
        ]
        cleaned = _clean_search_warnings(raw_exa_err)
        self.assertEqual(cleaned, "⚠️ Exa search temporarily unavailable (connection error) — showing Tavily results only.")
        self.assertNotIn("HTTPSConnectionPool", cleaned)
        self.assertNotIn("SSLEOFError", cleaned)

        # Tavily error
        raw_tavily_err = ["Tavily API Rate or Quota limit reached (HTTP 429)."]
        cleaned_tavily = _clean_search_warnings(raw_tavily_err)
        self.assertEqual(cleaned_tavily, "⚠️ Tavily search temporarily unavailable (connection error) — showing Exa results only.")

        # Both failed
        raw_both_err = ["Exa search failed: timeout", "Tavily search failed: 500"]
        cleaned_both = _clean_search_warnings(raw_both_err)
        self.assertEqual(cleaned_both, "⚠️ Live search temporarily unavailable (connection error) — analysis generated using internal financial data.")

    def test_priority_quirks_capping_and_shock_cap(self):
        from quirk_engine.quirk_preprocessor import _build_priority_quirks

        # Mock auto_flags with multiple signals across primary and secondary
        auto_flags = {
            "valuation_regime_shifts": {
                "primary": {
                    "regime_direction": "re-rating",
                    "driver_type": "multiple_driven",
                    "inflection_quarter": "Q3 FY23",
                    "pe_shift_pct": 35.0,
                    "eps_growth_shift_pp": 8.0,
                },
                "secondary": {
                    "regime_direction": "de-rating",
                    "driver_type": "earnings_driven",
                    "inflection_quarter": "Q1 FY24",
                    "pe_shift_pct": -20.0,
                    "eps_growth_shift_pp": -12.0,
                }
            },
            "exceptional_item_flags": {
                "primary": [
                    {"fiscal_year": "FY24", "net_income_cr": 5000, "ebitda_cr": 4500, "pat_margin_pct": 25.0, "ebitda_margin_pct": 22.0}
                ]
            },
            "event_signals": {
                "primary": {
                    "price_shock_events": [
                        {"date": "2023-05-15", "excess_return_vs_benchmark_pct": 7.5, "volume_multiple": 2.5, "direction": "surge"},
                        {"date": "2023-08-20", "excess_return_vs_benchmark_pct": -6.0, "volume_multiple": 3.0, "direction": "selloff"},
                        {"date": "2024-01-10", "excess_return_vs_benchmark_pct": 8.0, "volume_multiple": 2.2, "direction": "surge"},
                    ],
                    "share_count_dynamics": {
                        "step_changes": [
                            {"fiscal_year": "FY24", "pct_change": -3.5, "type": "buyback", "from_shares_cr": 100, "to_shares_cr": 96.5}
                        ]
                    }
                },
                "secondary": {
                    "price_shock_events": [
                        {"date": "2023-06-10", "excess_return_vs_benchmark_pct": 6.5, "volume_multiple": 2.2, "direction": "surge"}
                    ]
                }
            },
            "steep_relval_flags": [
                {"flag": "sustained_outperformance", "value": 160.0, "metric": "primary_vs_benchmark_relval_base100"}
            ]
        }

        # Solo Mode Cap Test: max 6 items, max 2 shocks
        solo_quirks = _build_priority_quirks(
            mode="solo",
            primary_name="Primary Co",
            secondary_name=None,
            auto_flags=auto_flags,
        )
        self.assertLessEqual(len(solo_quirks), 6)
        solo_shocks = [q for q in solo_quirks if q["category"] == "Event / Volatility Shock"]
        self.assertLessEqual(len(solo_shocks), 2)

        # Pair Mode Cap Test: max 8 items, max 2 shocks
        pair_quirks = _build_priority_quirks(
            mode="pair",
            primary_name="Primary Co",
            secondary_name="Secondary Co",
            auto_flags=auto_flags,
        )
        self.assertLessEqual(len(pair_quirks), 8)
        pair_shocks = [q for q in pair_quirks if q["category"] == "Event / Volatility Shock"]
        self.assertLessEqual(len(pair_shocks), 2)

    def test_source_citation_engine_tag_and_engines_used(self):
        c_tavily = SourceCitation(
            title="Tavily Headline",
            url="https://example.com/news",
            snippet="Market news headline.",
            engine="Tavily",
            source_engine="Tavily (Market News & Catalysts)",
        )
        c_exa = SourceCitation(
            title="Exa Report",
            url="https://example.com/deep",
            snippet="Deep financial analysis.",
            engine="Exa",
            source_engine="Exa (Deep Analysis & Research)",
        )
        self.assertEqual(c_tavily.engine, "Tavily")
        self.assertEqual(c_exa.engine, "Exa")

        q_analysis = SynthesizedQuirk(
            event_id="EVT-01",
            title="Valuation Regime Shift",
            category="Valuation Re-rating",
            data_observation="P/E multiple expanded from 15x to 28x.",
            market_rationale="Demerger of hotel business unlocked multiple expansion.",
            confidence="High",
            engines_used="Tavily + Exa",
            sources=[c_tavily, c_exa],
        )
        self.assertEqual(q_analysis.engines_used, "Tavily + Exa")
        self.assertEqual(len(q_analysis.sources), 2)
        self.assertEqual(q_analysis.sources[0].engine, "Tavily")
        self.assertEqual(q_analysis.sources[1].engine, "Exa")

    def test_search_dual_queries_interleaving(self):
        import asyncio
        from unittest.mock import patch
        from quirk_engine.tavily_search import search_dual_queries

        t_cite1 = SourceCitation(title="T1", url="https://example.com/t1", snippet="Tavily 1", engine="Tavily")
        t_cite2 = SourceCitation(title="T2", url="https://example.com/t2", snippet="Tavily 2", engine="Tavily")
        e_cite1 = SourceCitation(title="E1", url="https://example.com/e1", snippet="Exa 1", engine="Exa")
        e_cite2 = SourceCitation(title="E2", url="https://example.com/e2", snippet="Exa 2", engine="Exa")

        with patch("quirk_engine.tavily_search.search_single_query", return_value=[t_cite1, t_cite2]), \
             patch("quirk_engine.tavily_search.search_exa_single_query", return_value=[e_cite1, e_cite2]):
            loop = asyncio.new_event_loop()
            res = loop.run_until_complete(
                search_dual_queries(
                    queries=["Dabur quarterly performance"],
                    tavily_key="mock_tavily",
                    exa_key="mock_exa",
                )
            )
            loop.close()

            results = res["results"]["Dabur quarterly performance"]
            self.assertEqual(len(results), 4)
            # Verify interleaving: [T1, E1, T2, E2]
            self.assertEqual(results[0].engine, "Tavily")
            self.assertEqual(results[1].engine, "Exa")
            self.assertEqual(results[2].engine, "Tavily")
            self.assertEqual(results[3].engine, "Exa")

    def test_captain_quirk_chat_trivia_guardrail(self):
        payload = {
            "context_json": self.sample_context,
            "quirk_memo": {},
            "history": [],
            "question": "What is the capital of France?",
        }
        response = self.client.post(
            "/api/captain-quirk/chat/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_LLM_KEY="test_dummy_key",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("cannot answer general knowledge", data["answer"])
        self.assertEqual(data["citations"], [])

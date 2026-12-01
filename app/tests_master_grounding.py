"""
Verification Suite for Master Implementation:
  1. Indian Fiscal Quarter mapping (DIVISLAB.NS 20 May 2023 -> Q4 FY23, TITAN.NS 04 Feb 2025 -> Q3 FY25, 08 May 2025 -> Q4 FY25)
  2. Stub cycle (< 30 trading days) filtering & consolidated multi-year EPS divergence
  3. Stage 1 reasoning_effort="none"
  4. Stage 2 single-track category routing (<= 7 queries => <= 14 API calls), Exa query-guided highlights,
     cross-query URL deduplication, noise/factsheet drop, and max-1 static AR PDF cap
  5. Chat entity isolation (foreign collision rejection), strict ISO anchor_date, and redacted chat debug_trace
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import Client, TestCase

from app.ia_captain_quirk_api import _detect_chat_chart_anchor, _to_iso_date_str
from app.ia_stockcharts import ia_map_indian_fiscal_quarter
from quirk_engine.quirk_agent import (
    QuirkItem,
    _clean_editorial_text,
    clean_entity_for_search,
    detect_quirks,
)
from quirk_engine.quirk_preprocessor import _build_priority_quirks, _cycle_inflections
from quirk_engine.tavily_search import (
    SourceCitation,
    TRACK_CORPORATE,
    TRACK_MACRO,
    TRACK_VALUATION,
    _filter_and_deduplicate_citations,
    _normalize_url,
    _sync_exa_search,
    route_single_track_query,
    search_quirks,
)


class IndianFiscalQuarterTests(TestCase):
    def test_announcement_dates_map_to_indian_fy(self):
        # DIVISLAB.NS 20 May 2023 -> Jan-Mar 2023 -> Q4 FY23
        self.assertEqual(ia_map_indian_fiscal_quarter("2023-05-20"), "Q4 FY23")
        # TITAN.NS 04 Feb 2025 -> Oct-Dec 2024 -> Q3 FY25
        self.assertEqual(ia_map_indian_fiscal_quarter("2025-02-04"), "Q3 FY25")
        # TITAN.NS 08 May 2025 -> Jan-Mar 2025 -> Q4 FY25
        self.assertEqual(ia_map_indian_fiscal_quarter("2025-05-08"), "Q4 FY25")
        # Q1 and Q2 announcements
        self.assertEqual(ia_map_indian_fiscal_quarter("2024-08-05"), "Q1 FY25")
        self.assertEqual(ia_map_indian_fiscal_quarter("2024-11-05"), "Q2 FY25")

    def test_period_end_dates_map_to_indian_fy(self):
        self.assertEqual(ia_map_indian_fiscal_quarter("2023-03-31", is_period_end=True), "Q4 FY23")
        self.assertEqual(ia_map_indian_fiscal_quarter("2024-06-30", is_period_end=True), "Q1 FY25")
        self.assertEqual(ia_map_indian_fiscal_quarter("2024-09-30", is_period_end=True), "Q2 FY25")
        self.assertEqual(ia_map_indian_fiscal_quarter("2024-12-31", is_period_end=True), "Q3 FY25")


class PreprocessorStubAndConsolidationTests(TestCase):
    def test_stub_cycles_under_30_trading_days_ignored(self):
        cycles = [
            {
                "phase": "Cycle 1 (Bear)",
                "start_date": "2011-12-01",
                "end_date": "2011-12-20",  # 19-day stub (~14 trading days)
                "benchmark_return_pct": -5.0,
                "primary_return_pct": -12.0,  # Negative spread -7%
            },
            {
                "phase": "Cycle 2 (Bull)",
                "start_date": "2011-12-21",
                "end_date": "2013-05-01",
                "benchmark_return_pct": 25.0,
                "primary_return_pct": 45.0,   # Positive spread +20%
            },
            {
                "phase": "Cycle 3 (Bear)",
                "start_date": "2013-05-02",
                "end_date": "2013-09-01",
                "benchmark_return_pct": -10.0,
                "primary_return_pct": -18.0,  # Negative spread -8%
            },
        ]
        inflections = _cycle_inflections(cycles, mode="solo")
        # Cycle 1 stub must be excluded; only Cycle 2 -> Cycle 3 remains
        self.assertEqual(len(inflections), 1)
        self.assertEqual(inflections[0]["from_cycle"], "Cycle 2 (Bull)")
        self.assertEqual(inflections[0]["to_cycle"], "Cycle 3 (Bear)")

    def test_consolidate_multi_year_eps_divergences(self):
        auto_flags = {
            "eps_divergence_flags": {
                "primary": [
                    {"fiscal_year": "FY 2025", "annual_basic_eps": 10.0, "q4_ttm_eps": 20.0, "divergence_pct": 50.0},
                    {"fiscal_year": "FY 2023", "annual_basic_eps": 5.0, "q4_ttm_eps": 12.0, "divergence_pct": 58.3},
                    {"fiscal_year": "FY 2024", "annual_basic_eps": 7.0, "q4_ttm_eps": 16.0, "divergence_pct": 56.2},
                ]
            }
        }
        quirks = _build_priority_quirks("solo", "VOLTAS LTD.", None, auto_flags)
        eps_div_quirks = [q for q in quirks if "EPS Divergence" in q["title"]]
        self.assertEqual(len(eps_div_quirks), 1)
        self.assertEqual(eps_div_quirks[0]["date_or_period"], "FY23–FY25")


class Stage1AndStage2OptimizationTests(TestCase):
    @patch("quirk_engine.llm_router.analyse_document")
    def test_stage1_passes_reasoning_effort_none(self, mock_analyse):
        mock_analyse.return_value = MagicMock()
        detect_quirks(
            minified_payload={"metadata": {}},
            auto_flags={},
            primary_name="TITAN COMPANY LTD.",
            secondary_name=None,
            analysis_mode="solo",
            api_key="dummy_key",
            model="gemini/gemini-3.5-flash-lite",
            priority_quirks=[{"title": "Test Quirk", "category": "Valuation Re-rating", "score": 100}],
        )
        self.assertEqual(mock_analyse.call_args.kwargs.get("reasoning_effort"), "none")

    def test_single_track_category_routing_and_word_cap(self):
        q_val = QuirkItem(
            title="Titan: Structural Valuation Re-rating",
            category="Valuation Re-rating",
            data_observation="Median P/E expanded from 55x to 82x.",
            research_question="Why did Titan re-rate?",
            search_query='"Titan Company" India FY23 FY24 structural earnings growth drivers expansion',
        )
        q_mar = QuirkItem(
            title="Titan: Operating Leverage Expansion",
            category="Margin / Exceptional Item",
            data_observation="PAT CAGR exceeded revenue CAGR.",
            research_question="What drove operating leverage?",
            search_query='"Titan Company" India FY24 operating margin expansion drivers',
        )
        q_cyc = QuirkItem(
            title="Titan vs Nifty: Performance Inflection",
            category="Cycle / Beta Divergence",
            data_observation="Outperformed benchmark in recent bull cycle.",
            research_question="What drove outperformance?",
            search_query='"Titan Company" India FY23 FY25 jewellery demand',
        )

        r_val, tr_val = route_single_track_query(q_val)
        r_mar, tr_mar = route_single_track_query(q_mar)
        r_cyc, tr_cyc = route_single_track_query(q_cyc)

        self.assertEqual(tr_val, TRACK_VALUATION)
        self.assertEqual(tr_mar, TRACK_CORPORATE)
        self.assertEqual(tr_cyc, TRACK_MACRO)
        self.assertLessEqual(len(r_val.split()), 14)
        self.assertLessEqual(len(r_mar.split()), 14)
        self.assertLessEqual(len(r_cyc.split()), 14)

    def test_cross_query_url_dedup_noise_and_ar_pdf_cap(self):
        self.assertEqual(
            _normalize_url("HTTPS://Example.COM/annual_reports/AR_2025.pdf/?utm_source=exa#page=1"),
            "https://example.com/annual_reports/ar_2025.pdf",
        )
        seen = set()
        ar_cnt = [0]
        raw = [
            SourceCitation(title="MF Factsheet", url="https://fund.com/monthly-factsheet-2025.pdf", snippet="Holdings", engine="Exa"),
            SourceCitation(title="Live Blog", url="https://news.com/stock-market-live-updates-today", snippet="Nifty up", engine="Tavily"),
            SourceCitation(title="Foreign Titan", url="https://uk.example.com/news", snippet="Titan Wealth announces UK acquisition", engine="Tavily"),
            SourceCitation(title="AR 1", url="https://corp.in/annual_reports/AR_2025.pdf?v=1", snippet="Titan revenue rose 18%", engine="Exa"),
            SourceCitation(title="AR 1 Dup", url="https://corp.in/annual_reports/AR_2025.pdf?v=2", snippet="Titan revenue rose 18%", engine="Tavily"),
            SourceCitation(title="AR 2", url="https://corp.in/Annual-Report-2024.pdf", snippet="Annual report FY24", engine="Exa"),
            SourceCitation(title="Real News", url="https://livemint.com/titan-q3-fy25-earnings/", snippet="Titan Jewellery grew 25%", engine="Tavily"),
        ]
        kept, dropped = _filter_and_deduplicate_citations(raw, seen_urls=seen, ar_counter=ar_cnt)
        urls = [c.url for c in kept]
        self.assertEqual(len(urls), 2)
        self.assertIn("https://corp.in/annual_reports/AR_2025.pdf?v=1", urls)
        self.assertIn("https://livemint.com/titan-q3-fy25-earnings/", urls)
        self.assertEqual(ar_cnt[0], 1)
        self.assertEqual(dropped, 5)

    @patch("quirk_engine.tavily_search.search_single_query")
    @patch("quirk_engine.tavily_search.search_exa_single_query")
    def test_stage2_capped_at_7_queries_14_api_calls(self, mock_exa, mock_tavily):
        async def _fake_search(*args, **kwargs):
            return []

        mock_tavily.side_effect = _fake_search
        mock_exa.side_effect = _fake_search

        quirks = [
            QuirkItem(
                title=f"Quirk {i}",
                category="Margin / Exceptional Item",
                data_observation="Obs",
                research_question="Q?",
                search_query=f'"Titan Company" India FY2{i % 6} quarterly revenue catalyst {i}',
            )
            for i in range(9)  # 9 quirks in -> strictly capped at <= 7 queries!
        ]
        loop = asyncio.new_event_loop()
        _, meta = loop.run_until_complete(
            search_quirks(
                quirks=quirks,
                api_key="tav_test",
                exa_key="exa_test",
                return_meta=True,
            )
        )
        loop.close()

        metrics = meta["search_metrics"]
        self.assertLessEqual(metrics["tavily_queries_count"], 7)
        self.assertLessEqual(metrics["exa_queries_count"], 7)
        self.assertLessEqual(metrics["tavily_queries_count"] + metrics["exa_queries_count"], 14)

    def test_exa_search_passes_query_guided_highlights(self):
        fake_exa_cls = MagicMock()
        fake_instance = fake_exa_cls.return_value
        fake_instance.search.return_value = SimpleNamespace(results=[])

        with patch.dict("sys.modules", {"exa_py": SimpleNamespace(Exa=fake_exa_cls)}):
            _sync_exa_search(
                query='"Divis Laboratories" India Q4 FY23 results',
                api_key="exa_dummy",
                max_results=3,
            )

        call_kwargs = fake_instance.search.call_args.kwargs
        self.assertEqual(call_kwargs["num_results"], 6)
        self.assertEqual(
            call_kwargs["contents"],
            {
                "highlights": {
                    "query": '"Divis Laboratories" India Q4 FY23 results',
                    "num_sentences": 3,
                    "max_characters": 450,
                },
                "text": {"max_characters": 450},
            },
        )


class ChatEntityIsolationAndTraceTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.context = {
            "schema_version": "1.0",
            "metadata": {
                "analysis_mode": "solo",
                "primary_security": {"ticker": "TITAN.NS", "name": "TITAN COMPANY LTD."},
                "secondary_security": None,
            },
            "annual_financials_4y": {
                "primary": [
                    {"fiscal_year": "FY 2025", "total_revenue_cr": 60456.0, "net_income_cr": 3337.0, "basic_eps": 37.6}
                ],
                "secondary": None,
            },
        }

    @patch("litellm.completion")
    @patch("quirk_engine.tavily_search.search_dual_queries")
    def test_chat_rejects_foreign_collisions_and_returns_iso_anchor_and_trace(self, mock_dual, mock_llm):
        async def _fake_dual(*args, **kwargs):
            return {
                "results": {
                    kwargs["queries"][0]: [
                        SourceCitation(
                            title="Titan Wealth acquires UK advisor",
                            url="https://uk.example.com/titan-wealth",
                            snippet="Titan Wealth completed another UK wealth acquisition.",
                            engine="Tavily",
                        ),
                        SourceCitation(
                            title="Bajaj Finserv India Q4 FY25",
                            url="https://economictimes.com/bajaj-finserv-q4",
                            snippet="Bajaj Finserv reported strong lending growth in Q4 FY25.",
                            engine="Tavily",
                        ),
                        SourceCitation(
                            title="Titan Company Q4 FY25 Results",
                            url="https://livemint.com/titan-q4-fy25",
                            snippet="Titan Company India posted strong jewellery EBIT growth in Q4 FY25.",
                            engine="Exa",
                        ),
                    ]
                },
                "engines_used": ["Tavily", "Exa"],
                "errors": [],
            }

        mock_dual.side_effect = _fake_dual
        mock_choice = MagicMock()
        mock_choice.message.content = (
            "Titan Company delivered strong jewellery margins in Q4 FY25.\n"
            '<!--CHART_ANCHOR:{"anchor_date":"Q4 FY25","label":"Q4 FY25 Jewellery Margins","target_subplot":"price","security":"primary"}-->'
        )
        mock_llm.return_value = MagicMock(choices=[mock_choice])

        resp = self.client.post(
            "/api/captain-quirk/chat/",
            data=json.dumps({
                "context_json": self.context,
                "quirk_memo": {"executive_summary": "Titan grew cleanly.", "quirk_analyses": []},
                "history": [],
                "question": "Why did Titan jewellery margins expand in Q4 FY25?",
            }),
            content_type="application/json",
            HTTP_X_LLM_KEY="secret_llm_key_should_not_appear",
            HTTP_X_TAVILY_KEY="secret_tavily_key_should_not_appear",
            HTTP_X_EXA_KEY="secret_exa_key_should_not_appear",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        # Entity isolation dropped Titan Wealth (foreign collision) & Bajaj Finserv (unrelated entity), kept Titan Company
        self.assertEqual(len(data["citations"]), 1)
        self.assertEqual(data["citations"][0]["title"], "Titan Company Q4 FY25 Results")
        self.assertEqual(data["debug_trace"]["query_diagnostics"]["filtered_out_count"], 1)
        self.assertNotIn("search_diagnostics", data["debug_trace"])

        # Anchor normalized to strict ISO date
        self.assertEqual(data["chart_anchor"]["anchor_date"], "2025-03-31")
        self.assertEqual(data["chart_anchor"]["label"], "Q4 FY25 Jewellery Margins")
        self.assertEqual(data["chart_anchor"]["target_subplot"], "price")

        # Key-redacted debug trace fields
        dt = data["debug_trace"]
        self.assertEqual(dt["turn_index"], 1)
        self.assertIn("timestamp", dt)
        self.assertIn("question", dt)
        self.assertTrue(len(dt["search_queries"]) >= 1)
        self.assertTrue(all("Titan Company India" in q and '"' not in q for q in dt["search_queries"]))
        self.assertIn("grounded_sources", dt)
        self.assertIn("latency_ms", dt)
        raw_str = json.dumps(data)
        self.assertNotIn("secret_llm_key", raw_str)
        self.assertNotIn("secret_tavily_key", raw_str)
        self.assertNotIn("secret_exa_key", raw_str)


class FinalPolishHygieneAndAnchorTests(TestCase):
    def test_clean_editorial_text_strips_latex_commands_and_delimiters(self):
        raw = r"Median $P/E$ expanded to $71.22\times$ ($\approx 15\%$ above band, PE $\ge 50$ and $\le 80$)."
        cleaned = _clean_editorial_text(raw)
        self.assertEqual(cleaned, "Median P/E expanded to 71.22x (~ 15% above band, PE >= 50 and <= 80).")
        self.assertNotIn("$", cleaned)
        self.assertNotIn("\\", cleaned)

    def test_clean_entity_for_search_unquoted_and_titlecased(self):
        self.assertEqual(clean_entity_for_search("DIVI'S LABORATORIES LTD."), "Divi's Laboratories")
        self.assertEqual(clean_entity_for_search("TITAN COMPANY LIMITED"), "Titan Company")
        self.assertEqual(clean_entity_for_search("HDFC BANK LTD."), "HDFC Bank")
        self.assertEqual(clean_entity_for_search("TCS"), "TCS")

    def test_month_year_chat_anchor_maps_to_15th_and_multiyear_returns_none(self):
        self.assertEqual(_to_iso_date_str("Apr 2017"), "2017-04-15")
        self.assertEqual(_to_iso_date_str("June 2017"), "2017-06-15")
        self.assertEqual(_to_iso_date_str("Mar 2026"), "2026-03-15")

        ctx = {"metadata": {"primary_security": {"ticker": "DIVISLAB.NS", "name": "DIVI'S LABORATORIES LTD."}}}
        pin_apr = _detect_chat_chart_anchor("What drove Divi's rally in Apr 2017?", "Recovery started in Apr 2017.", ctx)
        self.assertIsNotNone(pin_apr)
        self.assertEqual(pin_apr["anchor_date"], "2017-04-15")

        pin_multi = _detect_chat_chart_anchor(
            "Compare FY23-FY26 PAT growth trajectory over the last 4 years",
            "PAT grew steadily across FY23 to FY26.",
            ctx,
        )
        self.assertIsNone(pin_multi)

    def test_macro_track_routing_and_unquoted_queries(self):
        q_macro = QuirkItem(
            title="Titan: Sensitivity to Gold Parity INR",
            category="Macro / Commodity & FX Sensitivity",
            data_observation="Gold moved +85% with strong tailwinds.",
            research_question="How did gold rally impact jewellery demand?",
            search_query='"Titan Company" India gold price jewellery margin',
        )
        # Note QuirkItem validator allows sanitized search_query, route_single_track_query strips quotes
        routed_q, track = route_single_track_query(q_macro)
        self.assertEqual(track, TRACK_MACRO)
        self.assertNotIn('"', routed_q)
        self.assertLessEqual(len(routed_q.split()), 14)

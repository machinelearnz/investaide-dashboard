"""
InvestAide â€” Captain Quirk Stateless Django API Views
======================================================
Stateless REST API endpoints for Captain Quirk:
  - POST /api/captain-quirk/analyze/
  - POST /api/captain-quirk/chat/

Complies strictly with Quirk Invariants:
  - Zero Secret Logging: BYOK keys are handled in-memory only and never logged or stored.
  - Render Free-Tier Safety: 100% stateless execution.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from django.http import JsonResponse, HttpRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

# Lazy-loaded proxies preserve @patch targets (and AsyncMock detection on search_quirks)
# while ensuring quirk_engine / litellm are never imported during Django startup or GET /.
def detect_quirks(*args, **kwargs):
    from quirk_engine.quirk_agent import detect_quirks as _real_detect_quirks
    return _real_detect_quirks(*args, **kwargs)


async def search_quirks(*args, **kwargs):
    from quirk_engine.tavily_search import search_quirks as _real_search_quirks
    return await _real_search_quirks(*args, **kwargs)


def synthesize_context(*args, **kwargs):
    from quirk_engine.quirk_agent import synthesize_context as _real_synthesize_context
    return _real_synthesize_context(*args, **kwargs)

logger = logging.getLogger(__name__)


def _extract_byok_config(request: HttpRequest) -> Dict[str, str]:
    """
    Extract transient BYOK keys from headers with fallback to environment.
    Never logs or persists keys.
    """
    provider = request.headers.get("X-LLM-Provider") or os.environ.get("LLM_PROVIDER", "")
    model = request.headers.get("X-LLM-Model") or os.environ.get("LLM_MODEL", "")
    llm_key = (
        request.headers.get("X-LLM-Key")
        or request.headers.get("X-API-Key")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("GROQ_API_KEY")
        or ""
    ).strip()
    tavily_key = (
        request.headers.get("X-Tavily-Key")
        or os.environ.get("TAVILY_API_KEY")
        or ""
    ).strip()
    exa_key = (
        request.headers.get("X-Exa-Key")
        or os.environ.get("EXA_API_KEY")
        or ""
    ).strip()

    return {
        "provider": provider.strip(),
        "model": model.strip(),
        "llm_key": llm_key,
        "tavily_key": tavily_key,
        "exa_key": exa_key,
    }


def _clean_search_warnings(raw_warnings: List[str]) -> Optional[str]:
    """
    Sanitize technical/network search warnings into concise, user-facing notices.
    Never exposes raw Python socket/SSL/urllib3 stack traces in the UI.
    """
    if not raw_warnings:
        return None

    all_warnings_str = " ".join(raw_warnings).lower()
    exa_failed = "exa" in all_warnings_str
    tavily_failed = "tavily" in all_warnings_str

    if exa_failed and tavily_failed:
        return "⚠️ Live search temporarily unavailable (connection error) — analysis generated using internal financial data."
    elif exa_failed:
        return "⚠️ Exa search temporarily unavailable (connection error) — showing Tavily results only."
    elif tavily_failed:
        return "⚠️ Tavily search temporarily unavailable (connection error) — showing Exa results only."

    return "⚠️ Web search notice: showing available market evidence."


@csrf_exempt
@require_POST
def captain_quirk_analyze(request: HttpRequest) -> JsonResponse:
    """
    POST /api/captain-quirk/analyze/
    Accepts: { "context_json": ... }
    Returns: { "executive_summary": ..., "quirk_analyses": [...], "meta": {...} }
    """
    t_start = time.perf_counter()
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception as exc:
        return JsonResponse({"error": f"Invalid JSON payload: {exc}"}, status=400)

    context_json = payload.get("context_json") or payload
    if not isinstance(context_json, dict):
        return JsonResponse({"error": "context_json must be an object."}, status=400)

    from pydantic import ValidationError
    from quirk_engine.llm_router import LLMRoutingError
    from quirk_engine.quirk_preprocessor import preprocess_investaide_json
    from quirk_engine.tavily_search import TAVILY_ENGINE

    byok = _extract_byok_config(request)

    # Stage 0: Deterministic Preprocessing
    t_prep_start = time.perf_counter()
    try:
        prep = preprocess_investaide_json(context_json)
    except Exception as exc:
        logger.exception("Pre-processor failed: %s", exc)
        return JsonResponse({"error": f"Preprocessing failed: {exc}"}, status=400)
    t_prep_end = time.perf_counter()

    # Stage 1: LLM Quirk Detection
    t_s1_start = time.perf_counter()
    try:
        stage1_report = detect_quirks(
            minified_payload=prep["minified_payload"],
            auto_flags=prep["auto_flags"],
            primary_name=prep["primary_name"],
            secondary_name=prep["secondary_name"],
            analysis_mode=prep["analysis_mode"],
            api_key=byok["llm_key"],
            model=byok["model"] or None,
            priority_quirks=prep.get("priority_quirks"),
        )
    except (LLMRoutingError, ValidationError) as exc:
        logger.exception("Stage 1 Quirk Detection failed: %s", exc)
        status_code = getattr(exc, "status_code", 503)
        return JsonResponse({"error": f"Stage 1 Quirk Detection failed: {exc}"}, status=status_code)
    except Exception as exc:
        logger.exception("Stage 1 Quirk Detection failed: %s", exc)
        return JsonResponse({"error": f"Stage 1 Quirk Detection failed: {exc}"}, status=502)
    t_s1_end = time.perf_counter()

    # Stage 2: Web Search via Tavily + Exa
    t_s2_start = time.perf_counter()
    search_results: Dict[str, List[Any]] = {}
    search_warnings: List[str] = []
    engines_used: List[str] = []
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        search_res_raw = loop.run_until_complete(
            search_quirks(
                quirks=stage1_report.quirks,
                api_key=byok["tavily_key"],
                exa_key=byok["exa_key"],
                error_collector=search_warnings,
                return_meta=True,
            )
        )
        search_metrics: Dict[str, Any] = {}
        if isinstance(search_res_raw, tuple) and len(search_res_raw) == 2:
            search_results, search_meta = search_res_raw
            engines_used = search_meta.get("engines_used", [])
            search_metrics = search_meta.get("search_metrics", {})
        else:
            search_results = search_res_raw or {}
            engines_used = [TAVILY_ENGINE] if byok.get("tavily_key") else []
        loop.close()
    except Exception as exc:
        warn_msg = f"Web Search encountered an error: {exc}"
        logger.warning(warn_msg)
        search_warnings.append(warn_msg)
        search_results = {q.search_query: [] for q in stage1_report.quirks}
        search_metrics = {}
    t_s2_end = time.perf_counter()

    # Stage 3: Grounded Synthesis
    t_s3_start = time.perf_counter()
    try:
        memo = synthesize_context(
            minified_payload=prep["minified_payload"],
            auto_flags=prep["auto_flags"],
            stage1_report=stage1_report,
            search_results=search_results,
            primary_name=prep["primary_name"],
            secondary_name=prep["secondary_name"],
            analysis_mode=prep["analysis_mode"],
            api_key=byok["llm_key"],
            model=byok["model"] or None,
        )
    except (LLMRoutingError, ValidationError) as exc:
        logger.exception("Stage 3 Grounded Synthesis failed: %s", exc)
        status_code = getattr(exc, "status_code", 503)
        return JsonResponse({"error": f"Stage 3 Grounded Synthesis failed: {exc}"}, status=status_code)
    except Exception as exc:
        logger.exception("Stage 3 Grounded Synthesis failed: %s", exc)
        return JsonResponse({"error": f"Stage 3 Grounded Synthesis failed: {exc}"}, status=502)
    t_s3_end = time.perf_counter()

    raw_meta = context_json.get("metadata") or {}
    pri_ticker = (raw_meta.get("primary_security") or {}).get("ticker") or raw_meta.get("primary_ticker") or raw_meta.get("ticker") or ""
    sec_ticker = (raw_meta.get("secondary_security") or {}).get("ticker") or raw_meta.get("secondary_ticker") or ""

    total_latency_ms = round((time.perf_counter() - t_start) * 1000)
    meta = {
        "analysis_mode": prep["analysis_mode"],
        "primary_company": prep["primary_name"],
        "primary_ticker": pri_ticker,
        "secondary_company": prep["secondary_name"],
        "secondary_ticker": sec_ticker,
        "total_latency_ms": total_latency_ms,
        "search_warning": _clean_search_warnings(search_warnings),
        "engines_used": engines_used,
        "search_metrics": search_metrics,
        "stage_latencies_ms": {
            "preprocessing": round((t_prep_end - t_prep_start) * 1000),
            "stage1_detection": round((t_s1_end - t_s1_start) * 1000),
            "stage2_search": round((t_s2_end - t_s2_start) * 1000),
            "stage3_synthesis": round((t_s3_end - t_s3_start) * 1000),
        },
        "quirks_count": len(memo.quirk_analyses),
    }

    # Stateless Pipeline Debug Trace Inspector
    debug_trace = {
        "config": {
            "mode": prep["analysis_mode"],
            "model": byok.get("model") or "default",
            "llm_key_source": "byok" if (request.headers.get("X-LLM-Key") or request.headers.get("X-API-Key")) else ("env" if byok["llm_key"] else "missing"),
            "tavily_key_source": "byok" if request.headers.get("X-Tavily-Key") else ("env" if byok["tavily_key"] else "missing"),
            "exa_key_source": "byok" if request.headers.get("X-Exa-Key") else ("env" if byok["exa_key"] else "missing"),
        },
        "stage0_preprocessor": {
            "priority_quirks": [
                {
                    "title": pq.get("title"),
                    "score": pq.get("score"),
                    "category": pq.get("category"),
                    "date_or_period": pq.get("date_or_period"),
                }
                for pq in (prep.get("priority_quirks") or [])
            ],
            "latency_ms": round((t_prep_end - t_prep_start) * 1000),
        },
        "stage1_detect": {
            "search_queries": [q.search_query for q in stage1_report.quirks if q.search_query],
            "json_repaired": getattr(stage1_report, "_json_repaired", False),
            "latency_ms": round((t_s1_end - t_s1_start) * 1000),
        },
        "stage2_search": {
            "query_diagnostics": search_meta.get("query_diagnostics", []) if "search_meta" in locals() else [],
            "engines_used": engines_used,
            "errors": search_warnings,
            "latency_ms": round((t_s2_end - t_s2_start) * 1000),
        },
        "stage3_synthesize": {
            "item_count": len(memo.quirk_analyses),
            "confidence_counts": {
                "High": sum(1 for q in memo.quirk_analyses if q.confidence == "High"),
                "Medium": sum(1 for q in memo.quirk_analyses if q.confidence == "Medium"),
                "Insufficient Context": sum(1 for q in memo.quirk_analyses if q.confidence == "Insufficient Context"),
            },
            "chart_anchor_count": sum(1 for q in memo.quirk_analyses if q.chart_anchor is not None),
            "json_repaired": getattr(memo, "_json_repaired", False),
            "latency_ms": round((t_s3_end - t_s3_start) * 1000),
        },
        "total_latency_ms": total_latency_ms,
    }

    response_data = {
        "executive_summary": memo.executive_summary,
        "quirk_analyses": [q.model_dump() for q in memo.quirk_analyses],
        "meta": meta,
        "debug_trace": debug_trace,
    }
    return JsonResponse(response_data, status=200)


@csrf_exempt
@require_POST
def captain_quirk_chat(request: HttpRequest) -> JsonResponse:
    """
    POST /api/captain-quirk/chat/
    Accepts: {
        "context_json": {...},
        "quirk_memo": {...},
        "history": [{"role": "user"|"assistant", "content": "..."}],
        "question": "..."
    }
    Returns: { "answer": "...", "citations": [...] }
    """
    from quirk_engine.llm_router import (
        REQUEST_TIMEOUT,
        _build_api_key_kwargs,
        _get_litellm,
        _resolve_model,
    )

    try:
        body = json.loads(request.body.decode("utf-8"))
    except Exception as exc:
        return JsonResponse({"error": f"Invalid JSON payload: {exc}"}, status=400)

    question = (body.get("question") or "").strip()
    if not question:
        return JsonResponse({"error": "question parameter is required."}, status=400)

    context_json = body.get("context_json") or {}
    quirk_memo = body.get("quirk_memo") or {}
    raw_history = body.get("history") or []
    # Cap history strictly at max 6 turns
    history = raw_history[-6:] if len(raw_history) > 6 else raw_history

    byok = _extract_byok_config(request)
    resolved_model = _resolve_model(byok["llm_key"], requested_model=byok["model"], provider=byok["provider"])

    # Domain Guardrail: Reject non-financial trivia immediately
    q_lower = question.lower()
    trivia_keywords = [
        "capital of", "who wrote", "president of", "weather in", "tallest building",
        "tell me a joke", "write a poem", "solve this riddle", "recipe for",
        "movie cast", "sports score", "prime minister of"
    ]
    if any(tk in q_lower for tk in trivia_keywords):
        return JsonResponse({
            "answer": "I am Captain Quirk, specialized in financial equity research, corporate catalysts, and valuation anomalies for Indian equities. I cannot answer general knowledge or non-financial trivia. I can only assist with company financial performance, valuation dynamics, earnings, and market catalysts.",
            "citations": [],
            "chart_anchor": None
        }, status=200)

    # Resolve target entity names cleanly from v1.0 metadata schema (or flat fallbacks)
    meta = context_json.get("metadata") or {}
    pri_sec_obj = meta.get("primary_security") or {}
    sec_sec_obj = meta.get("secondary_security") or {}

    pri_tkr = pri_sec_obj.get("ticker") or meta.get("primary_ticker") or meta.get("ticker") or ""
    pri_name = pri_sec_obj.get("name") or meta.get("company_name") or meta.get("primary_company") or pri_tkr
    sec_tkr = sec_sec_obj.get("ticker") or meta.get("secondary_ticker") or ""
    sec_name = sec_sec_obj.get("name") or meta.get("secondary_company") or meta.get("secondary_name") or sec_tkr

    from quirk_engine.quirk_agent import clean_entity_for_search
    clean_pri = clean_entity_for_search(pri_name) or (pri_tkr or "").replace(".NS", "").replace(".BO", "").strip()
    clean_sec = (clean_entity_for_search(sec_name) or (sec_tkr or "").replace(".NS", "").replace(".BO", "").strip()) if sec_name else ""

    def _core_entity_tokens(comp_name: str, tkr: str) -> List[str]:
        stop = {"limited", "ltd", "ltd.", "pvt", "private", "company", "corp", "corporation", "industries", "india", "the", "of", "and"}
        tokens: List[str] = []
        raw_sym = (tkr or "").replace(".NS", "").replace(".BO", "").strip().lower()
        if raw_sym and len(raw_sym) >= 3:
            tokens.append(raw_sym)
        for w in re.split(r"[^A-Za-z0-9']+", (comp_name or "").lower()):
            w_clean = w.strip("'")
            if w_clean and len(w_clean) >= 3 and w_clean not in stop:
                tokens.append(w_clean)
                if "'" in w:
                    tokens.append(w.replace("'", ""))
        return list(dict.fromkeys(tokens))

    pri_tokens = _core_entity_tokens(clean_pri, pri_tkr)
    sec_tokens = _core_entity_tokens(clean_sec, sec_tkr) if clean_sec else []

    mentions_sec = bool(clean_sec and any(tok in q_lower for tok in sec_tokens))
    mentions_pri = bool(any(tok in q_lower for tok in pri_tokens))
    is_pair_compare = bool(clean_sec and (mentions_sec and (mentions_pri or any(k in q_lower for k in ["vs", "versus", "compare", "comparison", "both", "pair"]))))

    target_comp = clean_sec if (mentions_sec and not is_pair_compare) else clean_pri
    active_tokens = (pri_tokens + sec_tokens) if is_pair_compare else (sec_tokens if (mentions_sec and not is_pair_compare) else pri_tokens)

    # Check if question is purely asking for audited numbers without drivers/catalysts
    fin_statement_keywords = ["pat", "net profit", "net income", "revenue", "ebitda", "sales", "basic eps"]
    causal_keywords = [
        "why", "reason", "driver", "explain", "catalyst", "headwind", "tailwind",
        "competitor", "market share", "management", "guidance", "concall", "acquisition",
        "wage", "margin", "drop", "decline", "surge", "impact", "event", "quarter", "q1", "q2", "q3", "q4",
    ]
    is_pure_financials_q = any(fkw in q_lower for fkw in fin_statement_keywords) and not any(kw in q_lower for kw in causal_keywords)

    search_keywords = [
        "segment", "portfolio", "healthcare", "personal care", "fmcg", "foods", "volume",
        "rural", "urban", "management", "commentary", "guidance", "concall", "presentation",
        "product", "market share", "competitor", "headwind", "tailwind", "inflation",
        "raw material", "copra", "pricing", "why", "catalyst", "news", "reason", "driver",
        "announced", "happen", "acquisition", "demerger", "capex", "quarter", "results",
        "q1", "q2", "q3", "q4", "wage", "margin", "decline", "drop", "surge",
    ]
    needs_search = (not is_pure_financials_q) and (any(kw in q_lower for kw in search_keywords) or (len(question.split()) >= 4 and not any(k in q_lower for k in ["hello", "hi", "who are you", "what can you do"])))

    citations: List[Dict[str, str]] = []
    chat_queries: List[str] = []
    search_diagnostics: Dict[str, Any] = {"tavily_count": 0, "exa_count": 0, "errors": [], "filtered_out_count": 0}
    search_ms = 0
    t_chat_search_start = time.perf_counter()

    if needs_search and (byok["tavily_key"] or byok["exa_key"]):
        try:
            from quirk_engine.tavily_search import (
                EXCLUDE_DOMAINS,
                FOREIGN_COLLISION_PATTERNS,
                _deduplicate_citations,
                search_dual_queries,
            )
            stop_q = {"how", "is", "what", "are", "the", "can", "you", "tell", "me", "about", "please", "explain", "in", "for", "across", "performing", "vs", "versus", "did", "why", "was"}
            clean_q_words = [w for w in question.split() if w.lower().strip("?.,") not in stop_q]
            clean_q = " ".join(clean_q_words[:6]).strip("?.,")

            # Unquoted clean company-entity anchoring: prefix every query with <Company Name> India
            if is_pair_compare and clean_sec:
                entity_prefix = f"{clean_pri} {clean_sec} India"
            elif mentions_sec and clean_sec:
                entity_prefix = f"{clean_sec} India"
            else:
                entity_prefix = f"{clean_pri} India"

            chat_queries = [
                f"{entity_prefix} {clean_q} quarterly results investor presentation".strip(),
                f"{entity_prefix} {clean_q} management commentary earnings call".strip(),
            ]

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            dual_res = loop.run_until_complete(
                search_dual_queries(
                    queries=chat_queries,
                    tavily_key=byok["tavily_key"],
                    exa_key=byok["exa_key"],
                    max_results=3,
                    exclude_domains=EXCLUDE_DOMAINS,
                )
            )
            loop.close()

            res_map = dual_res.get("results") or {}
            all_citations: List[Any] = []
            for q_key, c_list in res_map.items():
                if isinstance(c_list, list):
                    all_citations.extend(c_list)
            deduped = _deduplicate_citations(all_citations)

            # Strict Entity Filtering: require target core name or NSE symbol in title+snippet
            # and explicitly reject foreign homonyms (e.g. "Titan Wealth", "FMC Corporation").
            filtered_citations = []
            dropped_entity = 0
            for c in deduped:
                corpus = f"{getattr(c, 'title', '')} {getattr(c, 'snippet', '')}".lower()
                if any(fc in corpus for fc in FOREIGN_COLLISION_PATTERNS):
                    dropped_entity += 1
                    continue
                if active_tokens and not any(term in corpus for term in active_tokens):
                    dropped_entity += 1
                    continue
                filtered_citations.append(c)

            citations = [c.model_dump() for c in filtered_citations[:6]]

            tav_c = sum(1 for c in citations if c.get("engine") == "Tavily")
            exa_c = sum(1 for c in citations if c.get("engine") == "Exa")
            search_diagnostics = {
                "tavily_count": tav_c,
                "exa_count": exa_c,
                "filtered_out_count": dropped_entity,
                "engines_used": dual_res.get("engines_used", []),
                "errors": dual_res.get("errors", []),
                "top_citations": [
                    {
                        "engine": c.get("engine", "Tavily"),
                        "title": c.get("title"),
                        "url": c.get("url"),
                        "snippet_preview": (c.get("snippet", "")[:120] + "...") if len(c.get("snippet", "") or "") > 120 else c.get("snippet", ""),
                    }
                    for c in citations[:3]
                ],
            }
        except Exception as exc:
            logger.warning("Chat targeted live search failed: %s", exc)
            search_diagnostics["errors"] = [str(exc)]
    search_ms = round((time.perf_counter() - t_chat_search_start) * 1000)

    chat_system_prompt = (
        "You are Captain Quirk, InvestAide's quantitative co-pilot and equity research analyst.\n"
        "Your role: Answer user questions about the analyzed Indian equity concisely, rigorously, and objectively.\n"
        "Grounding Rules:\n"
        "1. FINANCIAL STATEMENT GROUNDING (CRITICAL): Always inspect context_json.annual_financials_4y FIRST for revenue, EBITDA, net profit (PAT), margins, share counts, and basic EPS across FY23–FY26. Cite exact audited figures (₹ Cr, % YoY, basic EPS) before referencing web snippets.\n"
        "2. Strictly answer in 3–5 punchy sentences or clean bullet points.\n"
        "3. ENTITY ISOLATION: Only cite facts explicitly belonging to the target Indian company. Never cite foreign homonyms (e.g. Titan Wealth, FMC Corporation) or unrelated companies.\n"
        "4. TEMPORAL ISOLATION (CRITICAL): Indian FY runs Apr 1–Mar 31 (Q1 FY25 = Apr–Jun 2024, Q4 FY25 = Jan–Mar 2025). NEVER attribute an event or accounting/wage definition change from a later fiscal year (e.g. FY26) to an earlier period (e.g. FY23). If no period-matched evidence exists, state Insufficient Context / unavailable rather than guessing.\n"
        "5. CLEAN TEXT ONLY: Zero LaTeX math delimiters ($...$), zero LaTeX commands (\\times, \\approx, \\%, \\ge, \\le), and zero raw snake_case field names (write 'TTM P/E vs median', '71.22x', '~15%').\n"
        "6. Actively synthesize grounded Tavily and Exa citations when relevant and period-matched (including macro/commodity/FX context when benchmark_meta shows commodity or currency exposure).\n"
        "7. CHART OVERLAY PINNING (STRICT ISO DATE):\n"
        "If your response explains a specific dated event, quarter (e.g. Q4 FY23 -> 2023-03-31, Q3 FY25 -> 2024-12-31), OR month-year period (e.g. Apr 2017 -> 2017-04-15, June 2017 -> 2017-06-15, Mar 2026 -> 2026-03-15), append on the very last line:\n"
        '<!--CHART_ANCHOR:{"anchor_date":"YYYY-MM-DD","label":"Short 3-4 word label","target_subplot":"price"|"pe","security":"primary"|"secondary"}-->\n'
        "Reserve omitting this tag strictly for multi-year (>12 months) spans or non-temporal conceptual questions."
    )

    context_snippet = {
        "metadata": context_json.get("metadata"),
        "benchmark_meta": context_json.get("benchmark_meta"),
        "annual_financials_4y": context_json.get("annual_financials_4y"),
        "valuation_snapshot": context_json.get("valuation_snapshot"),
        "eps_trajectory": context_json.get("eps_trajectory"),
        "cycle_performance": context_json.get("cycle_performance"),
        "auto_flags": context_json.get("auto_flags"),
        "executive_summary": quirk_memo.get("executive_summary"),
        "quirk_analyses": quirk_memo.get("quirk_analyses"),
    }

    messages = [{"role": "system", "content": chat_system_prompt}]
    
    # Add context as first system/assistant grounding
    grounding_msg = (
        f"=== INVESTAIDE CONTEXT & QUIRK MEMO ===\n{json.dumps(context_snippet, indent=2)}\n\n"
    )
    if citations:
        grounding_msg += f"=== TARGETED WEB CITATIONS ===\n{json.dumps(citations, indent=2)}\n\n"

    messages.append({"role": "user", "content": f"Context grounding:\n{grounding_msg}"})
    messages.append({"role": "assistant", "content": "I have ingested the InvestAide context, Quirk memo, and citations. How can I help you analyze these anomalies?"})

    for h in history:
        r = h.get("role", "user")
        c = h.get("content", "")
        if r in ("user", "assistant") and c:
            messages.append({"role": r, "content": c})

    messages.append({"role": "user", "content": question})

    api_key_kwargs = _build_api_key_kwargs(resolved_model, byok["llm_key"])

    t_synth_start = time.perf_counter()
    try:
        litellm_mod = _get_litellm()
        response = litellm_mod.completion(
            model=resolved_model,
            messages=messages,
            max_tokens=600,
            temperature=0.0,
            timeout=REQUEST_TIMEOUT,
            **api_key_kwargs,
        )
        raw_msg = getattr(response.choices[0].message, "content", None) if getattr(response, "choices", None) else None
        answer = (raw_msg or "").strip()
        if not answer:
            return JsonResponse({"error": "Chat model returned an empty response. Please try again."}, status=503)
    except Exception as exc:
        logger.exception("Chat completion failed: %s", exc)
        return JsonResponse({"error": f"Chat completion failed: {exc}"}, status=502)
    synthesis_ms = round((time.perf_counter() - t_synth_start) * 1000)

    chart_anchor = None
    anchor_json_repaired = False
    anchor_match = re.search(r"<!--CHART_ANCHOR:(.*?)-->", answer, flags=re.DOTALL)
    if anchor_match:
        raw_anchor = anchor_match.group(1).strip()
        try:
            chart_anchor = json.loads(raw_anchor)
        except Exception:
            try:
                import json_repair
                chart_anchor = json_repair.loads(raw_anchor)
                anchor_json_repaired = True
            except Exception:
                chart_anchor = None
        answer = answer[:anchor_match.start()].strip()

    if chart_anchor is None:
        chart_anchor = _detect_chat_chart_anchor(question, answer, context_snippet)
    else:
        chart_anchor = _normalize_chat_chart_anchor(chart_anchor, question, answer, context_snippet)

    from quirk_engine.quirk_agent import _clean_editorial_text
    clean_answer = _clean_editorial_text(answer)

    turn_idx = len(history) // 2 + 1
    debug_trace = {
        "turn_index": turn_idx,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "question": question,
        "search_queries": chat_queries if (needs_search and (byok["tavily_key"] or byok["exa_key"])) else [],
        "query_diagnostics": search_diagnostics,
        "grounded_sources": [
            {
                "engine": c.get("engine", "Tavily"),
                "title": c.get("title"),
                "url": c.get("url"),
            }
            for c in citations
        ],
        "json_repaired": anchor_json_repaired,
        "latency_ms": search_ms + synthesis_ms,
        # Preserved UI Query Trace fields:
        "resolution_path": "live_tavily_exa_search" if (needs_search and citations) else "context_json_only",
        "anchored_queries": chat_queries if (needs_search and (byok["tavily_key"] or byok["exa_key"])) else [],
        "stage_latencies_ms": {
            "search_ms": search_ms,
            "synthesis_ms": synthesis_ms,
        },
    }

    return JsonResponse({
        "answer": clean_answer,
        "citations": citations,
        "chart_anchor": chart_anchor,
        "debug_trace": debug_trace,
    }, status=200)


def _to_iso_date_str(raw_val: Any) -> Optional[str]:
    """Convert ISO date, Indian fiscal quarter ('Q4 FY23'), fiscal year ('FY25'), or Month Year to YYYY-MM-DD."""
    if not raw_val:
        return None
    s = str(raw_val).strip()

    # Direct ISO YYYY-MM-DD
    m_iso = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", s)
    if m_iso:
        return m_iso.group(1)

    # Quarter in Indian FY: Q1 FY25 -> 2024-06-30, Q2 -> 2024-09-30, Q3 -> 2024-12-31, Q4 -> 2025-03-31
    m_q = re.search(r"\bQ([1-4])\s*FY\s*(\d{2,4})\b", s, flags=re.IGNORECASE)
    if m_q:
        q_num = int(m_q.group(1))
        yr = int(m_q.group(2))
        if yr < 100:
            yr += 2000
        if q_num == 1:
            return f"{yr - 1}-06-30"
        if q_num == 2:
            return f"{yr - 1}-09-30"
        if q_num == 3:
            return f"{yr - 1}-12-31"
        return f"{yr}-03-31"

    # Fiscal Year: FY25 / FY 2025 -> 2025-03-31
    m_fy = re.search(r"\bFY\s*(\d{2,4})\b", s, flags=re.IGNORECASE)
    if m_fy:
        yr = int(m_fy.group(1))
        if yr < 100:
            yr += 2000
        return f"{yr}-03-31"

    # Month Year: Apr 2017 -> 2017-04-15, June 2017 -> 2017-06-15, Mar 2026 -> 2026-03-15
    m_my = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s,-]*(20\d{2})\b", s, flags=re.IGNORECASE)
    if m_my:
        month_num = {"jan": "01", "feb": "02", "mar": "03", "apr": "04", "may": "05", "jun": "06", "jul": "07", "aug": "08", "sep": "09", "oct": "10", "nov": "11", "dec": "12"}
        mk = m_my.group(1).lower()[:3]
        return f"{m_my.group(2)}-{month_num[mk]}-15"

    # Bare 4-digit year -> end of year
    m_yr = re.search(r"\b(20\d{2})\b", s)
    if m_yr:
        return f"{m_yr.group(1)}-06-30"

    return None


def _normalize_chat_chart_anchor(raw_anchor: Any, question: str, answer: str, context_snippet: dict) -> Optional[dict]:
    """Normalize chat chart_anchor to strict ISO anchor_date + 3-4 word label + target_subplot."""
    if not isinstance(raw_anchor, dict):
        return _detect_chat_chart_anchor(question, answer, context_snippet)

    from quirk_engine.quirk_agent import _clean_editorial_text
    raw_date = raw_anchor.get("anchor_date") or raw_anchor.get("start_date") or raw_anchor.get("date")
    iso_date = _to_iso_date_str(raw_date)
    if not iso_date:
        return _detect_chat_chart_anchor(question, answer, context_snippet)

    raw_lbl = raw_anchor.get("label") or raw_anchor.get("short_label") or "Pinned Catalyst"
    clean_lbl = " ".join(_clean_editorial_text(str(raw_lbl)).split()[:4]) or "Pinned Catalyst"

    sub = str(raw_anchor.get("target_subplot") or "price").strip().lower()
    target_sub = "pe" if sub == "pe" else "price"

    sec_raw = str(raw_anchor.get("security") or "primary").strip().lower()
    sec = "secondary" if "sec" in sec_raw else "primary"

    return {
        "anchor_date": iso_date,
        "label": clean_lbl,
        "target_subplot": target_sub,
        "security": sec,
        "type": "point",
        "start_date": iso_date,
        "end_date": None,
        "short_label": clean_lbl,
    }


def _detect_chat_chart_anchor(question: str, answer: str, context_snippet: dict) -> Optional[dict]:
    """Fallback detector to build a strict ISO chart_anchor when user asks about a dated event or period."""
    combined = f"{question} {answer}".lower()

    # Determine security
    sec = "primary"
    meta = context_snippet.get("metadata") or {}
    sec_name = (meta.get("secondary_security") or {}).get("name") or meta.get("secondary_company") or meta.get("secondary_name") or ""
    if sec_name and sec_name.lower() in combined:
        sec = "secondary"

    target_sub = "pe" if any(w in combined for w in ["p/e", "pe multiple", "valuation", "re-rating", "multiple"]) else "price"

    # 1. COVID crash / cycle shock
    if any(k in combined for k in ["covid", "pandemic", "march 2020", "drawdown of -46", "drawdown of -4"]):
        return {
            "anchor_date": "2020-03-23",
            "label": "COVID-19 Market Crash",
            "target_subplot": "price",
            "security": sec,
            "type": "point",
            "start_date": "2020-03-23",
            "end_date": None,
            "short_label": "COVID-19 Market Crash",
        }

    # 2. Specific Quarter (e.g. Q4 FY24, Q3 FY21)
    q_match = re.search(r"\bQ([1-4])\s*FY\s*(\d{2,4})\b", f"{question} {answer}", flags=re.IGNORECASE)
    if q_match:
        q_str = q_match.group(0).upper()
        iso_dt = _to_iso_date_str(q_str)
        if iso_dt:
            lbl = f"{q_str} Catalyst"
            return {
                "anchor_date": iso_dt,
                "label": lbl,
                "target_subplot": target_sub,
                "security": sec,
                "type": "point",
                "start_date": iso_dt,
                "end_date": None,
                "short_label": lbl,
            }

    # 2.5 Specific Month + Year (e.g. "Apr 2017", "June 2017", "Mar 2026") -> YYYY-MM-15
    my_match = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s,-]*(20\d{2})\b",
        question,
        flags=re.IGNORECASE,
    ) or re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s,-]*(20\d{2})\b",
        answer,
        flags=re.IGNORECASE,
    )
    if my_match:
        my_raw = f"{my_match.group(1)} {my_match.group(2)}"
        iso_dt = _to_iso_date_str(my_raw)
        if iso_dt:
            lbl = f"{my_match.group(1)[:3].title()} {my_match.group(2)}"
            return {
                "anchor_date": iso_dt,
                "label": lbl,
                "target_subplot": target_sub,
                "security": sec,
                "type": "point",
                "start_date": iso_dt,
                "end_date": None,
                "short_label": lbl,
            }

    # Skip fallback pinning for broad multi-year (>12 months) overview questions without specific dates
    q_fys = {m.upper().replace(" ", "") for m in re.findall(r"\bFY\s*\d{2,4}\b", question, flags=re.IGNORECASE)}
    q_yrs = set(re.findall(r"\b(20\d{2})\b", question))
    if (
        len(q_fys) > 1
        or len(q_yrs) > 1
        or re.search(r"\b(?:20\d{2}|FY\s*\d{2,4})\s*(?:-|to|–|—)\s*(?:20\d{2}|FY\s*\d{2,4})\b", question, flags=re.IGNORECASE)
        or re.search(r"\b(?:last|past|over|multi[- ]?)\s*(?:2|3|4|5|10|15)?\s*years?\b", question, flags=re.IGNORECASE)
    ):
        return None

    # 3. Specific Fiscal Year in Question (e.g. "FY26 PAT", "FY25 margin")
    fy_match = re.search(r"\bFY\s*(\d{2,4})\b", question, flags=re.IGNORECASE)
    if fy_match:
        fy_raw = fy_match.group(0).upper()
        iso_dt = _to_iso_date_str(fy_raw)
        if iso_dt:
            lbl = f"{fy_raw} Earnings Event"
            return {
                "anchor_date": iso_dt,
                "label": lbl,
                "target_subplot": target_sub,
                "security": sec,
                "type": "point",
                "start_date": iso_dt,
                "end_date": None,
                "short_label": lbl,
            }

    # 4. Specific Calendar Year in Question (e.g. "reason for earnings decline in 2021")
    yr_match = re.search(r"\b(20\d{2})\b", question)
    if yr_match:
        yr = yr_match.group(1)
        iso_dt = f"{yr}-06-30"
        short_lbl = f"{yr} Catalyst"
        if any(w in q_lower_txt for q_lower_txt in [question.lower()] if any(t in q_lower_txt for t in ["decline", "fall", "drop"])):
            short_lbl = f"{yr} Decline"
        elif any(t in question.lower() for t in ["growth", "rally", "surge"]):
            short_lbl = f"{yr} Growth"
        return {
            "anchor_date": iso_dt,
            "label": short_lbl,
            "target_subplot": target_sub,
            "security": sec,
            "type": "point",
            "start_date": iso_dt,
            "end_date": None,
            "short_label": short_lbl,
        }

    return None

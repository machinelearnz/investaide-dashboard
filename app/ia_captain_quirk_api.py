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
from typing import Any, Dict, List, Optional

from django.http import JsonResponse, HttpRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from quirk_engine.quirk_agent import (
    MarketContextMemo,
    QuirkReport,
    SourceCitation,
    detect_quirks,
    synthesize_context,
)
from quirk_engine.quirk_preprocessor import preprocess_investaide_json
from quirk_engine.tavily_search import (
    search_quirks,
    search_queries,
    search_single_query,
    EXCLUDE_DOMAINS,
    TAVILY_ENGINE,
    EXA_ENGINE,
)
from quirk_engine.llm_router import analyse_document, REQUEST_TIMEOUT, _build_api_key_kwargs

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
        stage1_report: QuirkReport = detect_quirks(
            minified_payload=prep["minified_payload"],
            auto_flags=prep["auto_flags"],
            primary_name=prep["primary_name"],
            secondary_name=prep["secondary_name"],
            analysis_mode=prep["analysis_mode"],
            api_key=byok["llm_key"],
            model=byok["model"] or None,
            priority_quirks=prep.get("priority_quirks"),
        )
    except Exception as exc:
        logger.exception("Stage 1 Quirk Detection failed: %s", exc)
        return JsonResponse({"error": f"Stage 1 Quirk Detection failed: {exc}"}, status=502)
    t_s1_end = time.perf_counter()

    # Stage 2: Web Search via Tavily + Exa
    t_s2_start = time.perf_counter()
    search_results: Dict[str, List[SourceCitation]] = {}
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
        memo: MarketContextMemo = synthesize_context(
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
    except Exception as exc:
        logger.exception("Stage 3 Grounded Synthesis failed: %s", exc)
        return JsonResponse({"error": f"Stage 3 Grounded Synthesis failed: {exc}"}, status=502)
    t_s3_end = time.perf_counter()

    total_latency_ms = round((time.perf_counter() - t_start) * 1000)
    meta = {
        "analysis_mode": prep["analysis_mode"],
        "primary_company": prep["primary_name"],
        "secondary_company": prep["secondary_name"],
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

    response_data = {
        "executive_summary": memo.executive_summary,
        "quirk_analyses": [q.model_dump() for q in memo.quirk_analyses],
        "meta": meta,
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
    import litellm
    from quirk_engine.llm_router import _resolve_model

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

    # Resolve target entity names
    meta = context_json.get("metadata") or {}
    pri_tkr = meta.get("primary_ticker") or meta.get("ticker") or ""
    pri_name = meta.get("company_name") or meta.get("primary_company") or pri_tkr
    clean_pri = " ".join([w for w in pri_name.split() if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^")])
    if not clean_pri:
        clean_pri = pri_tkr.replace(".NS", "").replace(".BO", "")

    sec_tkr = meta.get("secondary_ticker") or ""
    sec_name = meta.get("secondary_company") or meta.get("secondary_name") or sec_tkr
    clean_sec = " ".join([w for w in sec_name.split() if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^")]) if sec_name else ""

    target_comp = clean_pri
    if clean_sec and clean_sec.lower() in q_lower:
        target_comp = clean_sec

    # Two-Step Chat Flow: Check if question needs live external search
    search_keywords = [
        "segment", "portfolio", "healthcare", "personal care", "fmcg", "foods", "volume",
        "rural", "urban", "management", "commentary", "guidance", "concall", "presentation",
        "product", "market share", "competitor", "headwind", "tailwind", "inflation",
        "raw material", "copra", "pricing", "why", "catalyst", "news", "reason",
        "announced", "happen", "acquisition", "demerger", "capex", "quarter", "results",
        "q1", "q2", "q3", "q4", "fy24", "fy25", "fy26", "fy23", "fy22"
    ]
    needs_search = any(kw in q_lower for kw in search_keywords) or (len(question.split()) >= 4 and not any(k in q_lower for k in ["hello", "hi", "who are you", "what can you do"]))

    citations: List[Dict[str, str]] = []
    if needs_search and (byok["tavily_key"] or byok["exa_key"]):
        try:
            from quirk_engine.tavily_search import search_dual_queries, _deduplicate_citations
            clean_q_words = [w for w in question.split() if w.lower() not in ["how", "is", "what", "are", "the", "can", "you", "tell", "me", "about", "please", "explain", "in", "for", "across", "performing"]]
            clean_q = " ".join(clean_q_words[:6])

            chat_queries = [
                f"{target_comp} {clean_q} quarterly performance investor presentation",
                f"{target_comp} {clean_q} management commentary conference call results",
                f"{target_comp} {clean_q} business growth segment highlights",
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
            all_citations: List[SourceCitation] = []
            for q_key, c_list in res_map.items():
                if isinstance(c_list, list):
                    all_citations.extend(c_list)
            deduped = _deduplicate_citations(all_citations)
            citations = [c.model_dump() for c in deduped[:6]]
        except Exception as exc:
            logger.warning("Chat targeted live search failed: %s", exc)

    chat_system_prompt = (
        "You are Captain Quirk, InvestAide's quantitative co-pilot and equity research analyst.\n"
        "Your role: Answer user questions about the analyzed stock(s) concisely, rigorously, and objectively.\n"
        "Grounding Rules:\n"
        "1. Strictly answer in 3–5 punchy sentences or clean bullet points.\n"
        "2. Ground your answers in the provided InvestAide Context JSON, Quirk Memo, and live web citations.\n"
        "3. Zero raw LaTeX ($P/E$) — write plain text P/E.\n"
        "4. Zero raw snake_case (e.g. write 'TTM P/E vs median' instead of 'ttm_pe_vs_median_pct').\n"
        "5. If live web citations from Tavily or Exa are provided, actively synthesize their facts, percentages, segment results, and management commentary to answer the user's specific inquiry.\n"
        "6. If neither the context payload nor the retrieved citations contain the answer, state what specific information is unavailable.\n"
        "7. CHART OVERLAY PINNING (CRITICAL):\n"
        "If your response discusses or explains a specific dated event, quarter, inflection, or period on the chart (e.g. COVID crash March 2020, 2021 earnings decline, Q4 FY24 inflection, FY23-26 volume recovery), append on the very last line:\n"
        '<!--CHART_ANCHOR:{"type":"point"|"range","start_date":"YYYY-MM-DD or quarter","end_date":"YYYY-MM-DD or null","short_label":"3-5 word catalyst","target_subplot":"price"|"pe","security":"primary"|"secondary"|"pair"}-->\n'
        "Otherwise, if answering general conceptual questions, omit this tag completely."
    )

    context_snippet = {
        "metadata": context_json.get("metadata"),
        "valuation_snapshot": context_json.get("valuation_snapshot"),
        "cycle_performance": context_json.get("cycle_performance"),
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

    try:
        response = litellm.completion(
            model=resolved_model,
            messages=messages,
            max_tokens=600,
            temperature=0.0,
            timeout=REQUEST_TIMEOUT,
            **api_key_kwargs,
        )
        answer = response.choices[0].message.content.strip()
    except Exception as exc:
        logger.exception("Chat completion failed: %s", exc)
        return JsonResponse({"error": f"Chat completion failed: {exc}"}, status=502)

    chart_anchor = None
    anchor_match = re.search(r"<!--CHART_ANCHOR:(.*?)-->", answer, flags=re.DOTALL)
    if anchor_match:
        raw_anchor = anchor_match.group(1).strip()
        try:
            chart_anchor = json.loads(raw_anchor)
        except Exception:
            try:
                import json_repair
                chart_anchor = json_repair.loads(raw_anchor)
            except Exception:
                chart_anchor = None
        answer = answer[:anchor_match.start()].strip()

    if chart_anchor is None:
        chart_anchor = _detect_chat_chart_anchor(question, answer, context_snippet)

    from quirk_engine.quirk_agent import _clean_editorial_text
    clean_answer = _clean_editorial_text(answer)

    return JsonResponse({
        "answer": clean_answer,
        "citations": citations,
        "chart_anchor": chart_anchor
    }, status=200)


def _detect_chat_chart_anchor(question: str, answer: str, context_snippet: dict) -> Optional[dict]:
    """Fallback detector to build a chart_anchor when user asks about a dated event or period."""
    combined = f"{question} {answer}".lower()

    # Determine security
    sec = "primary"
    meta = context_snippet.get("metadata") or {}
    sec_name = meta.get("secondary_company") or meta.get("secondary_name") or ""
    if sec_name and sec_name.lower() in combined:
        sec = "secondary"

    # 1. COVID crash / cycle shock
    if any(k in combined for k in ["covid", "pandemic", "march 2020", "drawdown of -46", "drawdown of -4"]):
        return {
            "type": "range",
            "start_date": "2020-01-01",
            "end_date": "2020-03-31",
            "short_label": "COVID-19 Drawdown",
            "target_subplot": "price",
            "security": sec,
        }

    # 2. Specific Quarter (e.g. Q4 FY24, Q3 FY21)
    q_match = re.search(r"\bQ([1-4])\s*FY\s*(\d{2,4})\b", f"{question} {answer}", flags=re.IGNORECASE)
    if q_match:
        q_str = q_match.group(0).upper()
        target_sub = "pe" if any(w in combined for w in ["p/e", "pe multiple", "valuation", "re-rating", "multiple"]) else "price"
        return {
            "type": "point",
            "start_date": q_str,
            "end_date": None,
            "short_label": f"{q_str} Catalyst",
            "target_subplot": target_sub,
            "security": sec,
        }

    # 3. Specific Year in Question (e.g. "reason for earnings decline in 2021")
    yr_match = re.search(r"\b(20\d{2})\b", question)
    if yr_match:
        yr = yr_match.group(1)
        target_sub = "pe" if any(w in combined for w in ["p/e", "valuation", "re-rating"]) else "price"
        short_lbl = f"{yr} Inflection"
        if "decline" in question.lower() or "fall" in question.lower() or "drop" in question.lower():
            short_lbl = f"{yr} Decline"
        elif "growth" in question.lower() or "rally" in question.lower():
            short_lbl = f"{yr} Growth"
        return {
            "type": "range",
            "start_date": f"{yr}-01-01",
            "end_date": f"{yr}-12-31",
            "short_label": short_lbl,
            "target_subplot": target_sub,
            "security": sec,
        }

    return None

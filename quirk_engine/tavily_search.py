"""
quirk_engine — Search Service (Tavily + Exa Dual-Engine)
=========================================================
Pure-Python async web search retrieval using Tavily Search API and Exa Search API.
Returns structured SourceCitation objects tagged with provenance for Quirk investigation.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import logging
import os
import ssl
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

import httpx

from quirk_engine.quirk_agent import QuirkItem, SourceCitation

logger = logging.getLogger(__name__)

import re

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
DEFAULT_MAX_RESULTS = 3
MAX_STAGE2_QUERIES = 7
REQUEST_TIMEOUT_SECONDS = 15.0

# Provenance Tags
TAVILY_ENGINE = "Tavily (Market News & Catalysts)"
EXA_ENGINE = "Exa (Deep Analysis & Research)"

# Search Tracks
TRACK_CORPORATE = "Corporate / News"
TRACK_MACRO = "Thematic / Macro"
TRACK_VALUATION = "Valuation / Sentiment"
ALL_TRACKS = [TRACK_CORPORATE, TRACK_MACRO, TRACK_VALUATION]

# Noise & Static PDF Filters
NOISE_URL_PATTERNS: Tuple[str, ...] = (
    "factsheet",
    "fund-factsheets",
    "icav",
    "umbrella-fund",
    "new-wealth-series",
    "semi-annual-report",
    "stock-market-live-updates",
    "share-market-nifty-sensex-live",
)

STATIC_AR_PATTERNS: Tuple[str, ...] = (
    "annual_reports/",
    "annual-report-",
    "ar_202",
)

FOREIGN_COLLISION_PATTERNS: Tuple[str, ...] = (
    "titan wealth",
    "fmc corporation",
    "fmc corp",
    "titan machinery",
    "titan international",
    "titan medical",
)


def _normalize_url(raw_url: str) -> str:
    """
    Normalize URL by stripping query parameters/fragments, trailing slashes,
    and lowercasing (`url.split("?")[0].rstrip("/").lower()` semantics)
    for deterministic deduplication across engines and queries.
    """
    if not raw_url:
        return ""
    try:
        clean = raw_url.strip().split("#")[0].split("?")[0].rstrip("/").lower()
        return clean
    except Exception:
        return raw_url.strip().rstrip("/").lower()


def _is_noise_citation(url: str, title: str = "", snippet: str = "") -> bool:
    """Return True if citation URL is a mutual fund factsheet/live-blog or foreign name collision."""
    u_low = (url or "").lower()
    if any(pat in u_low for pat in NOISE_URL_PATTERNS):
        return True
    corpus = f"{title} {snippet}".lower()
    if any(col in corpus for col in FOREIGN_COLLISION_PATTERNS):
        return True
    return False


def _is_static_annual_report(url: str) -> bool:
    u_low = (url or "").lower()
    return any(pat in u_low for pat in STATIC_AR_PATTERNS)


def _filter_and_deduplicate_citations(
    citations: List[SourceCitation],
    seen_urls: Optional[set] = None,
    ar_counter: Optional[List[int]] = None,
    limit: Optional[int] = None,
) -> Tuple[List[SourceCitation], int]:
    """
    Filter out noisy factsheets/live-blogs/foreign-collisions, enforce at most 1
    static Annual Report PDF per run, and deduplicate by normalized URL.
    Returns (filtered_list, dropped_count).
    """
    if seen_urls is None:
        seen_urls = set()
    if ar_counter is None:
        ar_counter = [0]

    kept: List[SourceCitation] = []
    dropped = 0
    for c in citations:
        url = getattr(c, "url", "") or ""
        title = getattr(c, "title", "") or ""
        snippet = getattr(c, "snippet", "") or ""
        norm = _normalize_url(url)
        if not norm:
            dropped += 1
            continue
        if _is_noise_citation(url, title, snippet):
            dropped += 1
            continue
        if _is_static_annual_report(url):
            if ar_counter[0] >= 1:
                dropped += 1
                continue
        if norm in seen_urls:
            dropped += 1
            continue

        seen_urls.add(norm)
        if _is_static_annual_report(url):
            ar_counter[0] += 1
        kept.append(c)
        if limit is not None and len(kept) >= limit:
            break

    return kept, dropped


def _deduplicate_citations(citations: List[SourceCitation]) -> List[SourceCitation]:
    """Deduplicate citations by normalized URL while preserving first-seen provenance and noise filters."""
    kept, _ = _filter_and_deduplicate_citations(citations)
    return kept


def _should_verify_ssl() -> bool:
    """Check if SSL verification should be enabled (default: True, disable via TAVILY_VERIFY_SSL=false)."""
    env_val = os.environ.get("TAVILY_VERIFY_SSL", "").strip().lower()
    if env_val in ("0", "false", "no", "off"):
        return False
    return True

# Mandatory exclusion list per Quirk Invariants
EXCLUDE_DOMAINS: List[str] = [
    "tavily.com",
    "investing.com",
    "screener.in",
    "simplywall.st",
    "tradingview.com",
    "moneycontrol.com/forum",
    "quora.com",
    "wikipedia.org",
    "stocktwits.com",
    "tickertape.in",
    "stockanalysis.com",
    "digrin.com",
    "tracxn.com",
    "nirmalbang.com",
    "marketsmojo.com",
    "studocu.com",
    "alphastreet.com",
    "companiesmarketcap.com",
    "tickeron.com",
    "chittorgarh.com",
    "koalagains.com",
    "multibagg.ai",
    "indmoney.com",
    "youtube.com",
]


def get_tavily_api_key(override_key: Optional[str] = None) -> str:
    """Resolve Tavily API key from argument or environment."""
    return (
        override_key
        or os.environ.get("TAVILY_API_KEY")
        or ""
    ).strip()


def get_exa_api_key(override_key: Optional[str] = None) -> str:
    """Resolve Exa API key from argument or environment."""
    return (
        override_key
        or os.environ.get("EXA_API_KEY")
        or ""
    ).strip()


async def search_single_query(
    query: str,
    api_key: Optional[str] = None,
    max_results: int = DEFAULT_MAX_RESULTS,
    client: Optional[httpx.AsyncClient] = None,
    exclude_domains: Optional[List[str]] = None,
    error_collector: Optional[List[str]] = None,
    track: str = TRACK_CORPORATE,
) -> List[SourceCitation]:
    """
    Search Tavily for a single query and return top SourceCitation objects.
    Falls back gracefully to an empty list on failure or missing API key.
    Excludes quote/screener clutter domains by default.
    """
    resolved_key = get_tavily_api_key(api_key)

    if not resolved_key:
        msg = "Tavily Search API key not configured. Grounding with public web news is disabled."
        logger.info(msg)
        if error_collector is not None and msg not in error_collector:
            error_collector.append(msg)
        return []

    domains_to_exclude = list(EXCLUDE_DOMAINS if exclude_domains is None else exclude_domains)

    payload: Dict[str, Any] = {
        "api_key": resolved_key,
        "query": query,
        "search_depth": "basic",
        "topic": "finance",
        "max_results": max(max_results, 5),
        "include_answer": False,
        "include_raw_content": False,
        "exclude_domains": domains_to_exclude,
    }
    q_low = query.lower()
    if "india" in q_low or ".ns" in q_low or ".bo" in q_low:
        payload["country"] = "india"

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=_should_verify_ssl())
        own_client = True

    async def _post_tavily(req_payload: Dict[str, Any]) -> httpx.Response:
        try:
            return await client.post(TAVILY_SEARCH_URL, json=req_payload)
        except (httpx.ConnectError, ssl.SSLError) as exc:
            err_str = str(exc)
            if "certificate verify failed" in err_str or "self-signed certificate" in err_str or "CERTIFICATE_VERIFY_FAILED" in err_str:
                logger.warning(
                    "Tavily SSL verification failed (self-signed cert in proxy/network). Retrying '%s' with verify=False...",
                    query,
                )
                async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=False) as insecure_client:
                    return await insecure_client.post(TAVILY_SEARCH_URL, json=req_payload)
            raise

    try:
        response = await _post_tavily(payload)

        if response.status_code == 400:
            err_txt = response.text.lower()
            payload_fallback = dict(payload)
            changed = False
            for opt_key in ("country", "topic", "exclude_domains"):
                if opt_key in err_txt or opt_key in payload_fallback:
                    if opt_key == "exclude_domains" and "exclude_domains" not in err_txt:
                        continue
                    payload_fallback.pop(opt_key, None)
                    changed = True
            if changed:
                logger.warning("Tavily API returned 400; retrying without optional filter params.")
                response = await _post_tavily(payload_fallback)

        if response.status_code in (401, 403):
            msg = f"Tavily API Authentication failed (HTTP {response.status_code}). Please check your Tavily API key."
            logger.warning(msg)
            if error_collector is not None and msg not in error_collector:
                error_collector.append(msg)
            return []
        elif response.status_code in (429, 432):
            msg = f"Tavily API Rate or Quota limit reached (HTTP {response.status_code})."
            logger.warning(msg)
            if error_collector is not None and msg not in error_collector:
                error_collector.append(msg)
            return []

        response.raise_for_status()
        data = response.json()

        results = data.get("results") or []
        citations: List[SourceCitation] = []
        for r in results:
            title = (r.get("title") or "Web Source").strip()
            url = (r.get("url") or "").strip()
            content = (r.get("content") or "").strip()
            snippet = content[:300] if len(content) > 300 else content

            if url and snippet and not _is_noise_citation(url, title, snippet):
                citations.append(
                    SourceCitation(
                        title=title,
                        url=url,
                        snippet=snippet,
                        engine="Tavily",
                        source_engine=TAVILY_ENGINE,
                        track=track,
                    )
                )
        return citations[:max(max_results, 5)]
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        msg = f"Tavily search HTTP {code} error for '{query}'"
        logger.warning(msg)
        if error_collector is not None and msg not in error_collector:
            error_collector.append(msg)
        return []
    except Exception as exc:
        msg = f"Tavily search failed for '{query}': {exc}"
        logger.warning(msg)
        if error_collector is not None and msg not in error_collector:
            error_collector.append(msg)
        return []
    finally:
        if own_client:
            await client.aclose()


EXA_SEARCH_URL = "https://api.exa.ai/search"
MAX_EXA_RETRIES = 2


def _sync_exa_search(
    query: str,
    api_key: str,
    max_results: int = 3,
    exclude_domains: Optional[List[str]] = None,
    start_published_date: Optional[str] = None,
) -> List[SourceCitation]:
    """
    Call Exa using exa-py with query-guided highlights to avoid Page-1 TOC boilerplate:
    contents={"highlights": {"query": query, "num_sentences": 3, "max_characters": 450}, "text": {"max_characters": 450}}
    Fetches num_results=max(max_results, 6) for cross-query deduplication headroom.
    """
    from exa_py import Exa

    exa = Exa(api_key=api_key, timeout=15.0)
    fetch_count = max(max_results, 6)
    kwargs: Dict[str, Any] = {
        "type": "auto",
        "num_results": fetch_count,
        "contents": {
            "highlights": {"query": query, "num_sentences": 3, "max_characters": 450},
            "text": {"max_characters": 450},
        },
    }
    if exclude_domains:
        kwargs["exclude_domains"] = exclude_domains
    if start_published_date:
        kwargs["start_published_date"] = start_published_date

    try:
        res = exa.search(query, **kwargs)
    except Exception as exc:
        err_msg = str(exc).lower()
        if "exclude_domains" in err_msg or "excludedomains" in err_msg:
            kwargs.pop("exclude_domains", None)
            res = exa.search(query, **kwargs)
        elif "highlights" in err_msg or "query" in err_msg:
            kwargs["contents"] = {"highlights": {"max_characters": 450}, "text": {"max_characters": 450}}
            res = exa.search(query, **kwargs)
        else:
            raise

    citations: List[SourceCitation] = []
    results = getattr(res, "results", []) or []
    for r in results:
        url = (getattr(r, "url", None) or (r.get("url") if isinstance(r, dict) else "") or "").strip()
        title = (getattr(r, "title", None) or (r.get("title") if isinstance(r, dict) else "") or "Exa Research Source").strip()
        highlights = getattr(r, "highlights", None) or (r.get("highlights") if isinstance(r, dict) else [])
        text = getattr(r, "text", None) or (r.get("text") if isinstance(r, dict) else "")

        # Extract snippet from query-guided highlights (joined) with fallback to text
        if highlights and isinstance(highlights, list) and len(highlights) > 0:
            raw_snippet = " ... ".join([str(h).strip() for h in highlights if h])
        else:
            raw_snippet = str(text or "")

        # Sanitize quotes and newlines
        clean_snippet = " ".join(raw_snippet.replace("\r", " ").replace("\n", " ").split())
        clean_snippet = clean_snippet.replace('"', "'")
        snippet = clean_snippet[:450] if len(clean_snippet) > 450 else clean_snippet

        if url and snippet and not _is_noise_citation(url, title, snippet):
            citations.append(
                SourceCitation(
                    title=title,
                    url=url,
                    snippet=snippet,
                    engine="Exa",
                    source_engine=EXA_ENGINE,
                    track=TRACK_CORPORATE,
                )
            )
    return citations


async def search_exa_single_query(
    query: str,
    api_key: Optional[str] = None,
    max_results: int = 3,
    exclude_domains: Optional[List[str]] = None,
    start_published_date: Optional[str] = None,
    error_collector: Optional[List[str]] = None,
    track: str = TRACK_CORPORATE,
    client: Optional[httpx.AsyncClient] = None,
    semaphore: Optional[asyncio.Semaphore] = None,
) -> List[SourceCitation]:
    """
    Search Exa using exa-py with automatic retries and exponential backoff,
    bounded by a concurrency semaphore.
    """
    resolved_key = get_exa_api_key(api_key)
    if not resolved_key:
        return []

    domains_to_exclude = list(EXCLUDE_DOMAINS if exclude_domains is None else exclude_domains)

    async with (semaphore or nullcontext()):
        for attempt in range(MAX_EXA_RETRIES + 1):
            try:
                citations = await asyncio.to_thread(
                    _sync_exa_search,
                    query=query,
                    api_key=resolved_key,
                    max_results=max_results,
                    exclude_domains=domains_to_exclude,
                    start_published_date=start_published_date,
                )
                for c in citations:
                    c.track = track
                return citations
            except Exception as exc:
                err_str = str(exc)
                if any(code in err_str for code in ["401", "403"]):
                    msg = "Exa API Authentication failed. Please check your Exa API key."
                    logger.warning(msg)
                    if error_collector is not None and msg not in error_collector:
                        error_collector.append(msg)
                    return []
                elif any(code in err_str for code in ["429", "432"]):
                    msg = "Exa API Rate or Quota limit reached."
                    logger.warning(msg)
                    if error_collector is not None and msg not in error_collector:
                        error_collector.append(msg)
                    return []

                if attempt < MAX_EXA_RETRIES:
                    backoff = 0.5 * (attempt + 1)
                    logger.info("Exa network notice for '%s' (%s). Retrying in %.1fs...", query, exc, backoff)
                    await asyncio.sleep(backoff)
                else:
                    msg = f"Exa search failed for '{query}': {exc}"
                    logger.warning(msg)
                    if error_collector is not None and msg not in error_collector:
                        error_collector.append(msg)
                    return []
    return []


def _cap_query_words(query: str, max_words: int = 14) -> str:
    """Ensure a search query never exceeds `max_words` space-separated tokens."""
    words = query.split()
    return " ".join(words[:max_words])


def route_single_track_query(quirk: QuirkItem) -> Tuple[str, str]:
    """
    Single-track category router (replaces 4x Cartesian query fan-out).
    Routes each Stage-0/Stage-1 QuirkItem to exactly ONE matching search track
    and emits 1 concise unquoted query (<= 14 words):
      - Valuation Re-rating       -> TRACK_VALUATION (valuation / broker track)
      - Margin / Exceptional Item -> TRACK_CORPORATE (quarterly earnings / EBITDA track)
      - EPS Inflection            -> TRACK_CORPORATE (quarterly earnings / EBITDA track)
      - Capital Allocation / Shock -> TRACK_CORPORATE (corporate filings / action track)
      - Cycle / Beta Divergence   -> TRACK_MACRO     (sector / market-share track)
      - Macro / Commodity & FX    -> TRACK_MACRO     (commodity / FX sensitivity track)
    """
    base_query = (getattr(quirk, "search_query", None) or getattr(quirk, "title", None) or "").strip().replace('"', "")
    category = (getattr(quirk, "category", "") or "").strip()
    cat_low = category.lower()
    q_low = base_query.lower()

    clean_words = [
        w for w in base_query.split()
        if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^")
    ]
    existing_low = {w.strip('",.:;()').lower() for w in clean_words}

    if "macro" in cat_low or "commodity" in cat_low or "fx" in cat_low:
        track = TRACK_MACRO
        if "gold" in q_low:
            extras = ["gold", "jewellery", "demand", "margin"]
        elif any(k in q_low for k in ["crude", "brent", "oil", "aviation"]):
            extras = ["crude", "fuel", "margin"]
        elif any(k in q_low for k in ["rupee", "fx", "currency", "dollar", "inr"]):
            extras = ["rupee", "currency", "margin"]
        else:
            extras = ["macro", "commodity", "margin"]
    elif "valuation" in cat_low:
        track = TRACK_VALUATION
        extras = ["broker", "target"]
    elif "cycle" in cat_low or "beta" in cat_low:
        track = TRACK_MACRO
        extras = ["sector", "market", "share"]
    elif "margin" in cat_low or "exceptional" in cat_low or "eps" in cat_low:
        track = TRACK_CORPORATE
        extras = ["quarterly", "earnings", "EBITDA"]
    elif "capital" in cat_low or "share" in cat_low:
        track = TRACK_CORPORATE
        extras = ["board", "filing"]
    elif "event" in cat_low or "shock" in cat_low:
        track = TRACK_CORPORATE
        extras = ["exchange", "filing"]
    else:
        track = TRACK_CORPORATE
        extras = ["quarterly", "earnings"]

    merged = list(clean_words)
    for kw in extras:
        if len(merged) >= 14:
            break
        if kw.lower() not in existing_low:
            merged.append(kw)
            existing_low.add(kw.lower())

    return _cap_query_words(" ".join(merged), 14), track


def generate_3track_queries(quirk: QuirkItem) -> List[Tuple[str, str]]:
    """
    Backward-compatible helper delegating to single-track category routing.
    Returns a single routed (query, track) tuple <= 14 words.
    """
    return [route_single_track_query(quirk)]


def select_focused_exa_queries(
    quirks: List[QuirkItem],
    max_exa_queries: int = 4,
) -> List[Tuple[str, str]]:
    """
    Select at most 3-4 focused, high-leverage search queries for Exa across 3 tracks:
    1. Valuation & Financial Performance (TRACK_VALUATION)
    2. Corporate Governance & Capital Allocation (TRACK_CORPORATE)
    3. Industry Macro & Sector Shocks (TRACK_MACRO)
    Prevents query explosion and socket exhaustion.
    """
    if not quirks:
        return []

    # Extract base entity name from first quirk query or title
    first_query = (getattr(quirks[0], "search_query", None) or getattr(quirks[0], "title", None) or "").strip()
    entity_words = [
        w for w in first_query.split()
        if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^") and not w.isdigit()
    ]
    entity_name = " ".join(entity_words[:3]) if entity_words else "Company"

    selected: List[Tuple[str, str]] = []
    seen_tracks = set()

    track_configs = [
        (TRACK_VALUATION, ["valuation", "eps", "multiple", "rerating", "growth", "pe"],
         f"{entity_name} valuation multiple rerating earnings consensus institutional research"),
        (TRACK_CORPORATE, ["capital", "share", "shock", "event", "governance", "promoter", "board", "buyback", "dilution"],
         f"{entity_name} corporate governance management board capital allocation leadership announcements"),
        (TRACK_MACRO, ["margin", "operating", "cycle", "industry", "sector", "turnaround", "demand", "commodity"],
         f"{entity_name} industry sector demand commodity raw material pricing power macro trend"),
    ]

    for target_track, keywords, fallback_q in track_configs:
        matched_quirk = None
        for q in quirks:
            cat = (getattr(q, "category", "") or "").lower()
            title = (getattr(q, "title", "") or "").lower()
            if any(k in cat or k in title for k in keywords):
                matched_quirk = q
                break

        if matched_quirk and target_track not in seen_tracks:
            base_q = (getattr(matched_quirk, "search_query", None) or getattr(matched_quirk, "title", None) or "").strip()
            clean_q = " ".join([w for w in base_q.split() if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^")])
            if target_track == TRACK_VALUATION:
                query_str = f"{clean_q} valuation multiple rerating institutional research"
            elif target_track == TRACK_CORPORATE:
                query_str = f"{clean_q} corporate governance board capital allocation leadership"
            else:
                query_str = f"{clean_q} industry sector cycle raw material pricing power"
            selected.append((query_str, target_track))
            seen_tracks.add(target_track)
        elif target_track not in seen_tracks and len(selected) < max_exa_queries:
            selected.append((fallback_q, target_track))
            seen_tracks.add(target_track)

    return selected[:max_exa_queries]


async def search_dual_queries(
    queries: Union[List[str], List[Tuple[str, str]]],
    tavily_key: Optional[str] = None,
    exa_key: Optional[str] = None,
    max_results: int = DEFAULT_MAX_RESULTS,
    exclude_domains: Optional[List[str]] = None,
    error_collector: Optional[List[str]] = None,
    start_published_date: Optional[str] = None,
    focused_exa_queries: Optional[List[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Execute multiple search queries across Tavily and Exa concurrently.
    Accepts list of queries (strings) or list of (query, track) tuples for Tavily,
    and an optional focused set of up to 3-4 queries for Exa.
    Deduplicates merged results by normalized URL, applies provenance tagging,
    and returns results alongside timing metrics and error metadata.
    """
    t_search_start = time.perf_counter()
    if not queries:
        return {
            "results": {},
            "engines_used": [],
            "errors": [],
            "search_metrics": {"tavily_ms": 0, "exa_ms": 0, "total_search_ms": 0},
        }

    parsed_queries: List[Tuple[str, str]] = []
    for item in queries:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            parsed_queries.append((str(item[0]), str(item[1])))
        else:
            parsed_queries.append((str(item), TRACK_CORPORATE))

    resolved_tavily = get_tavily_api_key(tavily_key)
    resolved_exa = get_exa_api_key(exa_key)

    engines_used: List[str] = []
    if resolved_tavily:
        engines_used.append(TAVILY_ENGINE)
    if resolved_exa:
        engines_used.append(EXA_ENGINE)

    if not engines_used:
        msg = "Neither Tavily nor Exa Search API key configured. Grounding with web news is disabled."
        if error_collector is not None and msg not in error_collector:
            error_collector.append(msg)
        return {
            "results": {q_txt: [] for q_txt, _ in parsed_queries},
            "engines_used": [],
            "errors": list(error_collector or [msg]),
            "search_metrics": {"tavily_ms": 0, "exa_ms": 0, "total_search_ms": 0},
        }

    # Cap queries at MAX_STAGE2_QUERIES (<= 7 queries => <= 14 total API calls)
    parsed_queries = parsed_queries[:MAX_STAGE2_QUERIES]

    # Determine Exa queries (capped to <= 7)
    target_exa_queries: List[Tuple[str, str]] = []
    if resolved_exa:
        if focused_exa_queries:
            target_exa_queries = focused_exa_queries[:MAX_STAGE2_QUERIES]
        else:
            target_exa_queries = parsed_queries[:MAX_STAGE2_QUERIES]

    tavily_results: List[Any] = []
    exa_results: List[Any] = []
    tavily_ms = 0
    exa_ms = 0

    async def _run_tavily():
        nonlocal tavily_ms, tavily_results
        if not resolved_tavily:
            tavily_results = [[] for _ in parsed_queries]
            return
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=_should_verify_ssl()) as client:
            tavily_tasks = [
                search_single_query(
                    query=q_txt,
                    api_key=resolved_tavily,
                    max_results=max_results,
                    client=client,
                    exclude_domains=exclude_domains,
                    error_collector=error_collector,
                    track=track,
                )
                for q_txt, track in parsed_queries
            ]
            tavily_results = await asyncio.gather(*tavily_tasks, return_exceptions=True)
        tavily_ms = round((time.perf_counter() - t0) * 1000)

    async def _run_exa():
        nonlocal exa_ms, exa_results
        if not resolved_exa or not target_exa_queries:
            exa_results = [[] for _ in target_exa_queries]
            return
        t0 = time.perf_counter()
        exa_semaphore = asyncio.Semaphore(2)
        async with httpx.AsyncClient(timeout=20.0, verify=_should_verify_ssl()) as client:
            exa_tasks = [
                search_exa_single_query(
                    query=q_txt,
                    api_key=resolved_exa,
                    max_results=max_results,
                    exclude_domains=exclude_domains,
                    start_published_date=start_published_date,
                    error_collector=error_collector,
                    track=track,
                    client=client,
                    semaphore=exa_semaphore,
                )
                for q_txt, track in target_exa_queries
            ]
            exa_results = await asyncio.gather(*exa_tasks, return_exceptions=True)
        exa_ms = round((time.perf_counter() - t0) * 1000)

    # Execute Tavily and Exa concurrently
    await asyncio.gather(_run_tavily(), _run_exa(), return_exceptions=True)

    # Index Exa citations by track and query
    exa_citations_by_track: Dict[str, List[SourceCitation]] = {
        TRACK_CORPORATE: [],
        TRACK_MACRO: [],
        TRACK_VALUATION: [],
    }
    exa_citations_by_query: Dict[str, List[SourceCitation]] = {}

    for (eq_txt, etrack), res in zip(target_exa_queries, exa_results):
        if isinstance(res, list):
            exa_citations_by_query[eq_txt] = res
            if etrack in exa_citations_by_track:
                exa_citations_by_track[etrack].extend(res)
            else:
                exa_citations_by_track[TRACK_CORPORATE].extend(res)

    # Cross-query run-level deduplication & static AR PDF cap
    run_seen_urls: set = set()
    ar_counter: List[int] = [0]
    total_dups_dropped = 0

    citations_map: Dict[str, List[SourceCitation]] = {}
    filtered_tavily_by_query: Dict[str, List[SourceCitation]] = {}
    filtered_exa_by_query: Dict[str, List[SourceCitation]] = {}

    for i, (q_txt, track) in enumerate(parsed_queries):
        t_raw: List[SourceCitation] = []
        t_res = tavily_results[i] if i < len(tavily_results) else []
        if isinstance(t_res, list):
            t_raw = t_res

        e_raw: List[SourceCitation] = []
        if q_txt in exa_citations_by_query:
            e_raw = exa_citations_by_query[q_txt]
        elif not focused_exa_queries and track in exa_citations_by_track and exa_citations_by_track[track]:
            e_raw = exa_citations_by_track[track]

        t_list, d_t = _filter_and_deduplicate_citations(
            t_raw, seen_urls=run_seen_urls, ar_counter=ar_counter, limit=max_results
        )
        e_list, d_e = _filter_and_deduplicate_citations(
            e_raw, seen_urls=run_seen_urls, ar_counter=ar_counter, limit=max_results
        )
        total_dups_dropped += d_t + d_e
        filtered_tavily_by_query[q_txt] = t_list
        filtered_exa_by_query[q_txt] = e_list

        # Interleave Tavily and Exa results per query: [tavily_0, exa_0, tavily_1, exa_1, ...]
        interleaved: List[SourceCitation] = []
        max_len = max(len(t_list), len(e_list))
        for idx in range(max_len):
            if idx < len(t_list):
                interleaved.append(t_list[idx])
            if idx < len(e_list):
                interleaved.append(e_list[idx])

        citations_map[q_txt] = interleaved

    query_diagnostics: List[Dict[str, Any]] = []
    for i, (q_txt, track) in enumerate(parsed_queries):
        t_res = tavily_results[i] if i < len(tavily_results) else []
        t_err = str(t_res) if isinstance(t_res, Exception) else None
        t_list = filtered_tavily_by_query.get(q_txt, [])

        e_err = None
        e_list = filtered_exa_by_query.get(q_txt, [])

        top_interleaved = [
            {
                "engine": getattr(c, "engine", "Tavily"),
                "title": c.title,
                "url": c.url,
                "snippet_preview": (c.snippet[:120] + "...") if len(c.snippet or "") > 120 else (c.snippet or ""),
            }
            for c in citations_map.get(q_txt, [])[:3]
        ]

        query_diagnostics.append({
            "query": q_txt,
            "track": track,
            "tavily_count": len(t_list),
            "exa_count": len(e_list),
            "tavily_error": t_err,
            "exa_error": e_err,
            "top_interleaved_results": top_interleaved,
        })

    total_search_ms = round((time.perf_counter() - t_search_start) * 1000)
    return {
        "results": citations_map,
        "engines_used": engines_used,
        "errors": list(error_collector or []),
        "search_metrics": {
            "tavily_ms": tavily_ms,
            "exa_ms": exa_ms,
            "total_search_ms": total_search_ms,
            "tavily_queries_count": len(parsed_queries) if resolved_tavily else 0,
            "exa_queries_count": len(target_exa_queries) if resolved_exa else 0,
            "duplicates_or_noise_dropped": total_dups_dropped,
            "static_ar_pdfs_retained": ar_counter[0],
        },
        "query_diagnostics": query_diagnostics,
    }


async def search_queries(
    queries: Union[List[str], List[Tuple[str, str]]],
    api_key: Optional[str] = None,
    exa_key: Optional[str] = None,
    max_results: int = DEFAULT_MAX_RESULTS,
    exclude_domains: Optional[List[str]] = None,
    error_collector: Optional[List[str]] = None,
    start_published_date: Optional[str] = None,
) -> Dict[str, List[SourceCitation]]:
    """
    Execute multiple search queries concurrently (supports dual Tavily + Exa).
    Returns mapping of query -> List[SourceCitation].
    """
    dual_res = await search_dual_queries(
        queries=queries,
        tavily_key=api_key,
        exa_key=exa_key,
        max_results=max_results,
        exclude_domains=exclude_domains,
        error_collector=error_collector,
        start_published_date=start_published_date,
    )
    return dual_res["results"]


async def search_quirks(
    quirks: List[QuirkItem],
    api_key: Optional[str] = None,
    exa_key: Optional[str] = None,
    max_results: int = DEFAULT_MAX_RESULTS,
    exclude_domains: Optional[List[str]] = None,
    error_collector: Optional[List[str]] = None,
    start_published_date: Optional[str] = None,
    return_meta: bool = False,
) -> Union[Dict[str, List[SourceCitation]], Tuple[Dict[str, List[SourceCitation]], Dict[str, Any]]]:
    """
    Execute 3-track parallel fan-out search (Tavily + Exa) for each detected QuirkItem:
    - Track A: Corporate / News
    - Track B: Thematic / Macro
    - Track C: Valuation / Sentiment
    Returns mapping of quirk.search_query -> deduplicated citations across all 3 tracks.
    """
    if not quirks:
        return ({}, {"engines_used": [], "errors": [], "search_metrics": {}}) if return_meta else {}

    resolved_tavily = get_tavily_api_key(api_key)
    resolved_exa = get_exa_api_key(exa_key)

    engines_used: List[str] = []
    if resolved_tavily:
        engines_used.append(TAVILY_ENGINE)
    if resolved_exa:
        engines_used.append(EXA_ENGINE)

    if not engines_used:
        msg = "Neither Tavily nor Exa Search API key configured. Grounding with web news is disabled."
        if error_collector is not None and msg not in error_collector:
            error_collector.append(msg)
        empty_map = {q.search_query: [] for q in quirks if q.search_query}
        return (empty_map, {"engines_used": [], "errors": list(error_collector or [msg]), "search_metrics": {}}) if return_meta else empty_map

    # Build single-track category-routed queries (1 query per quirk, capped at <= 7)
    quirk_routed_map: List[Tuple[QuirkItem, str]] = []
    unique_specs: List[Tuple[str, str]] = []
    seen_queries = set()

    for q in quirks:
        if not q.search_query:
            continue
        routed_q, track = route_single_track_query(q)
        quirk_routed_map.append((q, routed_q))
        if routed_q not in seen_queries and len(unique_specs) < MAX_STAGE2_QUERIES:
            seen_queries.add(routed_q)
            unique_specs.append((routed_q, track))

    dual_res = await search_dual_queries(
        queries=unique_specs,
        tavily_key=api_key,
        exa_key=exa_key,
        max_results=max_results,
        exclude_domains=exclude_domains,
        error_collector=error_collector,
        start_published_date=start_published_date,
        focused_exa_queries=unique_specs if resolved_exa else [],
    )
    query_citations_map = dual_res.get("results", {})

    # Map citations back to each quirk's original Stage 1 search_query
    quirk_results: Dict[str, List[SourceCitation]] = {}
    for q, routed_q in quirk_routed_map:
        quirk_results[q.search_query] = list(query_citations_map.get(routed_q, []))

    if return_meta:
        meta = {
            "engines_used": dual_res.get("engines_used", []),
            "errors": dual_res.get("errors", []),
            "search_metrics": dual_res.get("search_metrics", {}),
            "query_diagnostics": dual_res.get("query_diagnostics", []),
        }
        return quirk_results, meta
    return quirk_results

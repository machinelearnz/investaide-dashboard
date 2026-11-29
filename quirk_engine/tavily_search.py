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

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
DEFAULT_MAX_RESULTS = 3
REQUEST_TIMEOUT_SECONDS = 15.0

# Provenance Tags
TAVILY_ENGINE = "Tavily (Market News & Catalysts)"
EXA_ENGINE = "Exa (Deep Analysis & Research)"

# Search Tracks
TRACK_CORPORATE = "Corporate / News"
TRACK_MACRO = "Thematic / Macro"
TRACK_VALUATION = "Valuation / Sentiment"
ALL_TRACKS = [TRACK_CORPORATE, TRACK_MACRO, TRACK_VALUATION]


def _normalize_url(raw_url: str) -> str:
    """
    Normalize URL by lowercasing scheme/host and stripping query parameters,
    fragments, and trailing slashes for clean deduplication across engines.
    """
    if not raw_url:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw_url.strip())
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        path = parsed.path.rstrip("/")
        return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))
    except Exception:
        return raw_url.strip().rstrip("/")


def _deduplicate_citations(citations: List[SourceCitation]) -> List[SourceCitation]:
    """Deduplicate citations by normalized URL while preserving first-seen provenance."""
    seen_urls = set()
    deduped: List[SourceCitation] = []
    for c in citations:
        norm = _normalize_url(c.url)
        if not norm:
            continue
        if norm not in seen_urls:
            seen_urls.add(norm)
            deduped.append(c)
    return deduped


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

    payload = {
        "api_key": resolved_key,
        "query": query,
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
        "exclude_domains": domains_to_exclude,
    }

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=_should_verify_ssl())
        own_client = True

    try:
        try:
            response = await client.post(TAVILY_SEARCH_URL, json=payload)
        except (httpx.ConnectError, ssl.SSLError) as exc:
            err_str = str(exc)
            if "certificate verify failed" in err_str or "self-signed certificate" in err_str or "CERTIFICATE_VERIFY_FAILED" in err_str:
                logger.warning(
                    "Tavily SSL verification failed (self-signed cert in proxy/network). Retrying '%s' with verify=False...",
                    query,
                )
                async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=False) as insecure_client:
                    response = await insecure_client.post(TAVILY_SEARCH_URL, json=payload)
            else:
                raise

        if response.status_code == 400 and "exclude_domains" in response.text:
            logger.warning("Tavily API rejected exclude_domains parameter. Retrying without it.")
            payload_fallback = dict(payload)
            payload_fallback.pop("exclude_domains", None)
            try:
                response = await client.post(TAVILY_SEARCH_URL, json=payload_fallback)
            except (httpx.ConnectError, ssl.SSLError) as exc:
                err_str = str(exc)
                if "certificate verify failed" in err_str or "self-signed certificate" in err_str or "CERTIFICATE_VERIFY_FAILED" in err_str:
                    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, verify=False) as insecure_client:
                        response = await insecure_client.post(TAVILY_SEARCH_URL, json=payload_fallback)
                else:
                    raise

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
        for r in results[:max_results]:
            title = (r.get("title") or "Web Source").strip()
            url = (r.get("url") or "").strip()
            content = (r.get("content") or "").strip()
            snippet = content[:300] if len(content) > 300 else content

            if url and snippet:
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
        return citations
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
    Call Exa using exa-py with contents options:
    contents={"highlights": {"max_characters": 400}, "text": {"max_characters": 400}}
    Extracts snippet from highlights (joined) with fallback to text, sanitizes quotes/newlines.
    """
    from exa_py import Exa

    exa = Exa(api_key=api_key, timeout=15.0)
    kwargs: Dict[str, Any] = {
        "type": "auto",
        "num_results": max_results,
        "contents": {"highlights": {"max_characters": 400}, "text": {"max_characters": 400}},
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
        else:
            raise

    citations: List[SourceCitation] = []
    results = getattr(res, "results", []) or []
    for r in results:
        url = (getattr(r, "url", None) or (r.get("url") if isinstance(r, dict) else "") or "").strip()
        title = (getattr(r, "title", None) or (r.get("title") if isinstance(r, dict) else "") or "Exa Research Source").strip()
        highlights = getattr(r, "highlights", None) or (r.get("highlights") if isinstance(r, dict) else [])
        text = getattr(r, "text", None) or (r.get("text") if isinstance(r, dict) else "")

        # Extract snippet from highlights (joined) with fallback to text
        if highlights and isinstance(highlights, list) and len(highlights) > 0:
            raw_snippet = " ... ".join([str(h).strip() for h in highlights if h])
        else:
            raw_snippet = str(text or "")

        # Sanitize quotes and newlines
        clean_snippet = " ".join(raw_snippet.replace("\r", " ").replace("\n", " ").split())
        clean_snippet = clean_snippet.replace('"', "'")
        snippet = clean_snippet[:400] if len(clean_snippet) > 400 else clean_snippet

        if url and snippet:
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


def generate_3track_queries(quirk: QuirkItem) -> List[Tuple[str, str]]:
    """
    Generate 3 date-anchored queries for a QuirkItem across 3 tracks:
    1. Track A (Corporate / News): Corporate filings, quarterly earnings, buybacks, board meetings, guidance.
    2. Track B (Thematic / Macro): Sector headwinds/tailwinds, commodity input cycles, regulatory shifts, competitor dynamics.
    3. Track C (Valuation / Sentiment): Broker notes, consensus earnings revisions, multiple re-rating, institutional flows.
    """
    base_query = (getattr(quirk, "search_query", None) or getattr(quirk, "title", None) or "").strip()
    category = getattr(quirk, "category", "") or ""

    clean_words = [w for w in base_query.split() if not w.endswith(".NS") and not w.endswith(".BO") and not w.startswith("^")]
    clean_base = " ".join(clean_words) if clean_words else base_query

    queries: List[Tuple[str, str]] = []

    # Track A: Hard News / Corporate Announcements
    if "Capital Allocation" in category or "Share Count" in category:
        q_corp = f"{clean_base} share buyback rights issue promoter dilution board meeting"
    elif "Margin" in category or "Exceptional" in category:
        q_corp = f"{clean_base} quarterly earnings EBITDA operating margin results"
    elif "EPS" in category:
        q_corp = f"{clean_base} quarterly net profit PAT revenue earnings announcement"
    elif "Event" in category or "Shock" in category:
        q_corp = f"{clean_base} exchange filing news clarification price reaction"
    else:
        q_corp = f"{clean_base} quarterly earnings financial results announcements"
    queries.append((q_corp, TRACK_CORPORATE))

    # Track B: Thematic / Macro Catalysts
    if "Margin" in category:
        q_macro = f"{clean_base} input raw material commodity prices supply chain industry pricing power"
    elif "Valuation" in category or "Cycle" in category:
        q_macro = f"{clean_base} industry cycle sector demand tailwinds regulatory policy market share"
    elif "Capital Allocation" in category:
        q_macro = f"{clean_base} capital expenditure debt repayment industry capacity expansion"
    else:
        q_macro = f"{clean_base} industry sector headwinds tailwinds macro demand trend"
    queries.append((q_macro, TRACK_MACRO))

    # Track C: Valuation & Consensus Sentiment
    if "Valuation" in category:
        q_val = f"{clean_base} PE multiple expansion broker rerating target price upgrade"
    elif "EPS" in category:
        q_val = f"{clean_base} consensus EPS estimates revision broker target upgrade downgrade"
    else:
        q_val = f"{clean_base} broker research note target price institutional sentiment"
    queries.append((q_val, TRACK_VALUATION))

    return queries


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

    # Determine Exa queries (capped to max 4)
    target_exa_queries: List[Tuple[str, str]] = []
    if resolved_exa:
        if focused_exa_queries:
            target_exa_queries = focused_exa_queries[:4]
        else:
            target_exa_queries = parsed_queries[:4]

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

    citations_map: Dict[str, List[SourceCitation]] = {}
    for i, (q_txt, track) in enumerate(parsed_queries):
        t_list: List[SourceCitation] = []
        t_res = tavily_results[i] if i < len(tavily_results) else []
        if isinstance(t_res, list):
            t_list = t_res

        e_list: List[SourceCitation] = []
        if q_txt in exa_citations_by_query:
            e_list = exa_citations_by_query[q_txt]
        elif track in exa_citations_by_track and exa_citations_by_track[track]:
            e_list = exa_citations_by_track[track]

        # Interleave Tavily and Exa results per query: [tavily_0, exa_0, tavily_1, exa_1, ...]
        interleaved: List[SourceCitation] = []
        max_len = max(len(t_list), len(e_list))
        for idx in range(max_len):
            if idx < len(t_list):
                interleaved.append(t_list[idx])
            if idx < len(e_list):
                interleaved.append(e_list[idx])

        citations_map[q_txt] = _deduplicate_citations(interleaved)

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
        },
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

    # Build 3-track queries for each quirk
    quirk_query_specs: List[Tuple[QuirkItem, List[Tuple[str, str]]]] = []
    all_flat_specs: List[Tuple[str, str]] = []

    for q in quirks:
        if not q.search_query:
            continue
        track_queries = generate_3track_queries(q)
        specs = [(q.search_query, TRACK_CORPORATE)] + track_queries
        quirk_query_specs.append((q, specs))
        all_flat_specs.extend(specs)

    # Unique query specs to prevent duplicate API requests
    unique_specs: List[Tuple[str, str]] = []
    seen_queries = set()
    for q_txt, track in all_flat_specs:
        if q_txt not in seen_queries:
            seen_queries.add(q_txt)
            unique_specs.append((q_txt, track))

    # Focused Exa queries capped at 3-4 to avoid rate limits & SSL exhaustion
    focused_exa = select_focused_exa_queries(quirks, max_exa_queries=4) if resolved_exa else []

    dual_res = await search_dual_queries(
        queries=unique_specs,
        tavily_key=api_key,
        exa_key=exa_key,
        max_results=max_results,
        exclude_domains=exclude_domains,
        error_collector=error_collector,
        start_published_date=start_published_date,
        focused_exa_queries=focused_exa,
    )
    query_citations_map = dual_res.get("results", {})

    # Combine citations per quirk across its 3 tracks
    quirk_results: Dict[str, List[SourceCitation]] = {}
    for q, specs in quirk_query_specs:
        all_q_citations: List[SourceCitation] = []
        for q_txt, _ in specs:
            all_q_citations.extend(query_citations_map.get(q_txt, []))
        quirk_results[q.search_query] = _deduplicate_citations(all_q_citations)

    if return_meta:
        meta = {
            "engines_used": dual_res.get("engines_used", []),
            "errors": dual_res.get("errors", []),
            "search_metrics": dual_res.get("search_metrics", {}),
        }
        return quirk_results, meta
    return quirk_results

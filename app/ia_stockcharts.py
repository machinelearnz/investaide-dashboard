import pandas as pd
import yfinance as yf
import numpy as np
import pandas_datareader as wb
import datetime as dt
from plotly.offline import plot
from plotly.graph_objs import Scatter
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots

try:
    import curl_cffi.requests
    _orig_cffi_init = curl_cffi.requests.Session.__init__
    def _new_cffi_init(self, *args, **kwargs):
        kwargs['verify'] = False
        _orig_cffi_init(self, *args, **kwargs)
    curl_cffi.requests.Session.__init__ = _new_cffi_init
except Exception:
    pass
import math
import copy
debug = 0
if debug :
    import ia_stock_index_info as ia_sinfo
    import bse_quarterly as bse_res
    import benchmarks as ia_bench
else:
    from . import ia_stock_index_info as ia_sinfo
    from . import bse_quarterly as bse_res
    from . import benchmarks as ia_bench
# import seaborn as sn
# import matplotlib as plt
# sklearn KMeans and TSNE are lazily imported inside ia_get_clusters() to optimize startup RAM


# Module-level session cache to store computed earnings, trailing EPS, YoY growth, and valuation multiples
_LAST_SECURITY_DATA = {}
_LAST_SECURITY_EXPECTATIONS = {}
_LAST_SECURITY_STATEMENTS = {}
_LAST_REPORT_DATA = {}
_LAST_VOLUME_DF = pd.DataFrame()
_SHARED_YF_SESSION = None


def _get_shared_yf_session():
    """Reuse one Chrome-impersonated curl_cffi Session across yfinance lookups."""
    global _SHARED_YF_SESSION
    if _SHARED_YF_SESSION is None:
        try:
            from curl_cffi import requests as cffi_req
            _SHARED_YF_SESSION = cffi_req.Session(impersonate="chrome")
        except Exception:
            _SHARED_YF_SESSION = False
    return _SHARED_YF_SESSION or None


def _safe_cache_get(key):
    try:
        from django.core.cache import cache
        return cache.get(key)
    except Exception:
        return None


def _safe_cache_set(key, val, timeout=900):
    try:
        from django.core.cache import cache
        cache.set(key, val, timeout=timeout)
    except Exception:
        pass


def ia_prune_session_caches(keep_tickers=None):
    """Retain only active request tickers in module globals and drop large transient blobs."""
    global _LAST_SECURITY_DATA, _LAST_SECURITY_EXPECTATIONS, _LAST_SECURITY_STATEMENTS, _LAST_VOLUME_DF
    keep_set = {str(t).strip() for t in (keep_tickers or []) if t and str(t).strip().upper() != "NA"}
    for store in (_LAST_SECURITY_DATA, _LAST_SECURITY_EXPECTATIONS, _LAST_SECURITY_STATEMENTS):
        stale = [k for k in list(store.keys()) if k not in keep_set]
        for k in stale:
            store.pop(k, None)
    if isinstance(_LAST_REPORT_DATA, dict):
        _LAST_REPORT_DATA.pop('plot_div_vol_shock', None)
    _LAST_VOLUME_DF = pd.DataFrame()


def ia_get_ticker_statements(ticker_symbol):
    """Fetch and 15m-cache Yahoo annual & quarterly statements once per ticker."""
    if not ticker_symbol:
        return {}
    ckey = f"ia_stmt:{ticker_symbol}"
    cached = _safe_cache_get(ckey)
    if isinstance(cached, dict) and cached:
        return cached

    t = yf.Ticker(ticker_symbol)
    raw_inc_ann = _get_stmt(t, 'income_stmt', 'financials')
    raw_inc_qtr = _get_stmt(t, 'quarterly_income_stmt', 'quarterly_financials')
    raw_bs_ann = _get_stmt(t, 'balance_sheet')
    raw_bs_qtr = _get_stmt(t, 'quarterly_balance_sheet')
    raw_cf_ann = _get_stmt(t, 'cash_flow', 'cashflow')
    raw_cf_qtr = _get_stmt(t, 'quarterly_cash_flow')
    fin_curr = None
    try:
        fin_curr = t.info.get("financialCurrency") if hasattr(t, "info") and t.info else None
    except Exception:
        pass

    bundle = {
        'raw_inc_ann': raw_inc_ann,
        'raw_inc_qtr': raw_inc_qtr,
        'raw_bs_ann': raw_bs_ann,
        'raw_bs_qtr': raw_bs_qtr,
        'raw_cf_ann': raw_cf_ann,
        'raw_cf_qtr': raw_cf_qtr,
        'financial_currency': fin_curr,
    }
    if any(df is not None and not df.empty for df in (raw_inc_ann, raw_inc_qtr, raw_bs_ann, raw_bs_qtr, raw_cf_ann, raw_cf_qtr)):
        _safe_cache_set(ckey, bundle, timeout=900)
    return bundle


def ia_get_ticker_meta(ticker_symbol):
    """Fetch and 15m-cache Yahoo info + fast_info using shared Chrome session."""
    if not ticker_symbol:
        return {}, {}
    ckey = f"ia_meta:{ticker_symbol}"
    cached = _safe_cache_get(ckey)
    if isinstance(cached, dict) and 'info' in cached:
        return cached.get('info', {}), cached.get('fast_info', {})

    sess = _get_shared_yf_session()
    t = yf.Ticker(ticker_symbol, session=sess) if sess else yf.Ticker(ticker_symbol)
    info = {}
    fast_info = {}
    try:
        raw_info = t.info or {}
        if isinstance(raw_info, dict):
            info = raw_info
    except Exception as e:
        print(f"Warning: t.info failed for {ticker_symbol}: {e}")
    try:
        raw_fi = t.fast_info
        if raw_fi:
            fast_info = dict(raw_fi) if isinstance(raw_fi, dict) else {
                k: raw_fi.get(k) for k in ("marketCap", "market_cap", "lastPrice", "last_price", "shares") if raw_fi.get(k) is not None
            }
    except Exception:
        pass

    if info or fast_info:
        _safe_cache_set(ckey, {'info': info, 'fast_info': fast_info}, timeout=900)
    return info, fast_info


def ia_get_security_display_name(ticker_symbol):
    """Resolve clean display name from local map or cached Yahoo metadata."""
    if not ticker_symbol:
        return ""
    local = ia_sinfo.stock_name_code_map.get(ticker_symbol, [None, None, None])[2]
    if local:
        return local
    try:
        info, _ = ia_get_ticker_meta(ticker_symbol)
        return info.get('shortName') or info.get('longName') or ticker_symbol
    except Exception:
        return ticker_symbol

def _load_consensus_cache(ticker):
    try:
        import json, os
        cache_path = os.path.join(os.path.dirname(__file__), 'consensus_cache.json')
        if os.path.exists(cache_path):
            with open(cache_path, 'r', encoding='utf-8') as f:
                all_cache = json.load(f)
                return all_cache.get(ticker)
    except Exception as e:
        print(f"Error loading consensus cache: {e}")
    return None

def _save_consensus_cache(ticker, data):
    try:
        import json, os
        cache_path = os.path.join(os.path.dirname(__file__), 'consensus_cache.json')
        existing = {}
        if os.path.exists(cache_path):
            with open(cache_path, 'r', encoding='utf-8') as f:
                existing = json.load(f)
        existing[ticker] = data
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump(existing, f, indent=2)
    except Exception as e:
        print(f"Error saving consensus cache for {ticker}: {e}")

### This file contains all the stock graph plot functions

def ia_plot_similar_stocks(stock_list, sdate, edate):
    amt_const = 1
    ticker_list = list(ia_sinfo.stock_name_code_map.keys())
    if stock_list and stock_list[0] in ticker_list:
        ticker_list.remove(stock_list[0])
    stock_count = len(ticker_list)

    full_prices_raw, act_sdate, missing_stocks, act_edate = ia_get_prices(stock_list + ticker_list, sdate, edate)
    if full_prices_raw is None or full_prices_raw.empty or full_prices_raw.dropna(how='all').empty:
        return pd.DataFrame(columns=["stock", "dist"])

    full_prices_norm = ia_norm_price(full_prices_raw)

    try:
        temp_write = pd.ExcelWriter(r".\similar.xlsx")
        full_prices_raw.to_excel(temp_write, sheet_name="raw prices")
        temp_write.save()
    except Exception:
        temp_write = None

    port_init_inv = amt_const
    print("#######", stock_count)
    for count in range(0, min(stock_count, max(0, len(full_prices_norm.columns) - 1))):
        try:
            full_prices_norm[full_prices_norm.columns[count + 1]] = full_prices_norm[full_prices_norm.columns[count + 1]] * port_init_inv
        except Exception:
            pass

    similar_df = get_similar_stock(full_prices_norm)
    if temp_write is not None:
        try:
            similar_df.to_excel(temp_write, sheet_name="analysis")
            temp_write.save()
        except Exception:
            pass

    return similar_df


def ia_plot_port_prices(stock_list, sdate, edate, y_scale, port_df):
    amt_const = 1
    ticker_list = port_df['ticker'].tolist() if (port_df is not None and 'ticker' in port_df.columns) else []
    stock_count = port_df.shape[0] if port_df is not None else 0

    full_prices_raw, act_sdate, missing_stocks, act_edate = ia_get_prices(stock_list + ticker_list, sdate, edate)

    if full_prices_raw is None or full_prices_raw.empty or full_prices_raw.dropna(how='all').empty or len(full_prices_raw) == 0:
        empty_plot = "<div><h6 style=\"text-align:center; color:orange;\">No stock price data available for the portfolio tickers.</h6></div>"
        empty_tbl = "<div><h6 style=\"text-align:center; color:orange;\">No data available.</h6></div>"
        msg = "Unable to fetch price data for the requested tickers."
        msg_list = missing_stocks if missing_stocks else "No data available"
        return (empty_plot, empty_tbl, empty_tbl, empty_plot, empty_plot, empty_plot, empty_plot, msg, msg_list)

    try:
        full_prices_raw = full_prices_raw.loc[act_sdate:]
    except Exception:
        pass

    try:
        full_prices_raw.to_excel(ia_sinfo.log_writer, sheet_name="port_fprraw")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    print("&&&&&&&&&&&&&&&&&&&&&&&&&&&")
    print(full_prices_raw.isnull().any(axis=1))
    try:
        max_ed = full_prices_raw[full_prices_raw.isnull().any(axis=1)].index[0]
        null_iloc = full_prices_raw.index.get_loc(max_ed)
        full_prices_norm = full_prices_raw.iloc[0: null_iloc - 1]
    except Exception:
        max_ed = full_prices_raw.index[-1] if len(full_prices_raw.index) > 0 else edate
        full_prices_norm = full_prices_raw
    print(full_prices_norm)
    print(act_sdate)
    print(max_ed)

    full_prices_norm = ia_norm_price(full_prices_norm)
    try:
        full_prices_norm.to_excel(ia_sinfo.log_writer, sheet_name="port_fprnorm")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    port_init_inv = (port_df['normwt'] * amt_const).tolist() if (port_df is not None and 'normwt' in port_df.columns) else [1] * stock_count
    print("#######", stock_count)
    for count in range(0, min(stock_count, max(0, len(full_prices_norm.columns) - 1))):
        try:
            full_prices_norm[full_prices_norm.columns[count + 1]] = full_prices_norm[full_prices_norm.columns[count + 1]] * port_init_inv[count]
        except Exception:
            pass

    Decline = 0.25
    combo_df = copy.deepcopy(full_prices_norm)
    if not combo_df.empty and len(combo_df.columns) > 0:
        combo_df['port'] = combo_df.sum(axis=1) - combo_df[combo_df.columns[0]]
        idx_port_df = pd.DataFrame()
        idx_port_df["index"] = combo_df[combo_df.columns[0]]
        idx_port_df["port"] = combo_df["port"]
    else:
        idx_port_df = pd.DataFrame()

    cycles = ia_get_cycle_dates(idx_port_df, Decline)
    prices_df = ia_populate_cycle(idx_port_df, cycles)

    pdiv2, pdiv1, pdiv_scat = ia_go_treeplot(full_prices_norm, "Portfolio Exposure")
    pdiv3 = ia_go_graph(idx_port_df, 1, 0, y_scale, "Relative performance over the period")

    norm_reset_df = ia_reset_returns(ia_norm_price(idx_port_df), cycles)
    norm_reset_df = ia_populate_cycle(norm_reset_df, cycles)

    pdiv4 = ia_go_graph(norm_reset_df, 1, 1, y_scale, "Relative performance across cycles")

    ben_spec_port = ia_bench.get_benchmark_spec(stock_list[0]) if stock_list else None
    ben_cat_port = (ben_spec_port or {}).get("category", "equity")
    if prices_df is not None and not prices_df.empty and prices_df.shape[1] >= 2 and cycles:
        risk_metric_df = ia_calc_risk_metrics(prices_df[[prices_df.columns[0], prices_df.columns[1]]], cycles, benchmark_category=ben_cat_port)
    else:
        risk_metric_df = pd.DataFrame()

    tbl_port_metric = "macro sensitivity" if ben_cat_port in ("commodity", "fx") else "beta"
    pdiv5 = ia_go_table(risk_metric_df, "s", f"Relative performance & {tbl_port_metric} across cycles", benchmark_spec=ben_spec_port)
    pdiv6 = pdiv5

    if sdate != act_sdate:
        msg = "Analysis conducted from : " + (act_sdate.strftime("%d-%m-%Y") if hasattr(act_sdate, 'strftime') else str(act_sdate))
        msg_list = missing_stocks
    else:
        msg = "Analysis conducted from : " + (sdate.strftime("%d-%m-%Y") if hasattr(sdate, 'strftime') else str(sdate))
        msg_list = "All stock data available"

    return (pdiv4, pdiv5, pdiv6, pdiv3, pdiv2, pdiv1, pdiv_scat, msg, msg_list)


def ia_plot_prices(stock_list, sdate, edate, y_scale, cycle_type="bull_bear"):
    Decline = 0.25

    orig_prices_df, act_sdate, missing_stocks, act_edate = ia_get_prices(stock_list, sdate, edate)

    if orig_prices_df is None or orig_prices_df.empty or orig_prices_df.dropna(how='all').empty or len(orig_prices_df) == 0:
        empty_plot = "<div><h4 style=\"text-align:center; color:orange;\"><b>No stock price data available for the selected dates/tickers.</b></h4></div>"
        empty_tbl = "<div><h4 style=\"text-align:center; color:orange;\"><b>No data available.</b></h4></div>"
        missing_info = ", ".join([f"{k}: {v}" for k, v in missing_stocks.items()]) if missing_stocks else "No data retrieved"
        msg = f"Unable to fetch price data ({missing_info})"
        return (empty_plot, empty_tbl, empty_tbl, empty_plot, empty_plot, empty_plot, empty_plot, empty_plot, msg, "", "", "")

    # Auto-align prices_df to common overlapping date window where all valid assets have data
    valid_price_cols = [c for c in orig_prices_df.columns if orig_prices_df[c].dropna().shape[0] > 0]
    if valid_price_cols:
        first_valids = [orig_prices_df[c].first_valid_index() for c in valid_price_cols]
        last_valids = [orig_prices_df[c].last_valid_index() for c in valid_price_cols]
        comm_s = max(first_valids)
        comm_e = min(last_valids)
        act_s_ts = pd.to_datetime(act_sdate).normalize()
        act_e_ts = pd.to_datetime(act_edate).normalize()
        final_s = max(comm_s, act_s_ts)
        final_e = min(comm_e, act_e_ts)
        prices_df = orig_prices_df.loc[final_s:final_e].dropna(subset=valid_price_cols)
        act_sdate = final_s
        act_edate = final_e
    else:
        prices_df = orig_prices_df

    if prices_df.empty:
        prices_df = orig_prices_df

    norm_prices_df = ia_norm_price(prices_df)

    # Resolve benchmark catalog metadata (Equity Index vs Commodity / FX)
    ben_id_resolved = ia_bench.resolve_benchmark_id(stock_list[0] if stock_list else "^NSEI")
    bench_spec = ia_bench.get_benchmark_spec(ben_id_resolved)
    bench_cat = bench_spec.get("category", "equity")

    # Keep cycle windows anchored to equity market cycles even when benchmark is commodity/FX
    cycle_anchor_df = prices_df
    if bench_cat != "equity" and len(prices_df.columns) >= 2:
        try:
            nifty_s = ia_bench.fetch_and_align_benchmark("^NSEI", prices_df.index, act_sdate, act_edate)
            if nifty_s is not None and not nifty_s.dropna().empty:
                cycle_anchor_df = pd.DataFrame({"^NSEI": nifty_s}, index=prices_df.index).dropna()
                if len(cycle_anchor_df) < 30:
                    cycle_anchor_df = prices_df[[prices_df.columns[1]]]
            else:
                cycle_anchor_df = prices_df[[prices_df.columns[1]]]
        except Exception:
            cycle_anchor_df = prices_df[[prices_df.columns[1]]]

    cycles = ia_get_cycles_by_type(cycle_anchor_df, cycle_type=cycle_type, bear_decline=Decline)

    prices_df = ia_populate_cycle(prices_df, cycles)
    norm_prices_df = ia_populate_cycle(norm_prices_df, cycles)

    # Primary Security Earnings & Valuation Multiples
    from app.benchmarks import is_index_ticker
    stk_ticker = stock_list[1] if len(stock_list) > 1 else None
    eps_df, ttm_eps, yoy_growth = (pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float))
    pe_data = None
    if stk_ticker and not prices_df.empty and not is_index_ticker(stk_ticker):
        eps_df, ttm_eps, yoy_growth = ia_get_earnings_data(stk_ticker)
        if not ttm_eps.empty and len(prices_df.columns) >= 2:
            pe_data = ia_calc_daily_pe(prices_df[prices_df.columns[1]], ttm_eps, yoy_growth=yoy_growth)

    # Secondary Security Earnings & Valuation Multiples
    stk_ticker2 = stock_list[2] if (len(stock_list) > 2 and stock_list[2] and str(stock_list[2]).upper() != "NA") else None
    eps_df2, ttm_eps2, yoy_growth2 = (pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float))
    pe_data2 = None
    if stk_ticker2 and not prices_df.empty and len(prices_df.columns) >= 3 and not is_index_ticker(stk_ticker2):
        eps_df2, ttm_eps2, yoy_growth2 = ia_get_earnings_data(stk_ticker2)
        if not ttm_eps2.empty:
            pe_data2 = ia_calc_daily_pe(prices_df[prices_df.columns[2]], ttm_eps2, yoy_growth=yoy_growth2)

    # Cache security data for robust expectations fallback
    global _LAST_SECURITY_DATA
    if stk_ticker:
        last_p = None
        if len(prices_df.columns) >= 2 and not prices_df[prices_df.columns[1]].dropna().empty:
            last_p = float(prices_df[prices_df.columns[1]].dropna().iloc[-1])
        _LAST_SECURITY_DATA[stk_ticker] = {
            'eps_df': eps_df,
            'ttm_eps': ttm_eps,
            'yoy_growth': yoy_growth,
            'pe_data': pe_data,
            'last_price': last_p
        }
    if stk_ticker2:
        last_p2 = None
        if len(prices_df.columns) >= 3 and not prices_df[prices_df.columns[2]].dropna().empty:
            last_p2 = float(prices_df[prices_df.columns[2]].dropna().iloc[-1])
        _LAST_SECURITY_DATA[stk_ticker2] = {
            'eps_df': eps_df2,
            'ttm_eps': ttm_eps2,
            'yoy_growth': yoy_growth2,
            'pe_data': pe_data2,
            'last_price': last_p2
        }

    # Individual charts & tables for primary security
    plot_div_ttm_eps = ia_go_ttm_eps_chart(eps_df, stk_ticker, sdate=act_sdate, edate=act_edate) if stk_ticker else ""
    tbl_div_eps = ia_go_eps_table(eps_df, prices_df[prices_df.columns[1]] if len(prices_df.columns) >= 2 else None, stk_ticker) if stk_ticker else ""

    # Individual charts & tables for secondary security
    plot_div_ttm_eps2 = ia_go_ttm_eps_chart(eps_df2, stk_ticker2, sdate=act_sdate, edate=act_edate) if stk_ticker2 else ""
    tbl_div_eps2 = ia_go_eps_table(eps_df2, prices_df[prices_df.columns[2]] if len(prices_df.columns) >= 3 else None, stk_ticker2) if stk_ticker2 else ""

    # Embedded comparison: Growth chart with grouped bars & dual CAGR lines
    plot_div_eps_growth = ia_go_growth_graph(eps_df, stk_ticker, sdate=act_sdate, edate=act_edate, eps_df2=eps_df2, ticker_symbol2=stk_ticker2) if stk_ticker else ""

    # Embedded comparison: Normalized (Base 100) Cumulative TTM EPS Trajectory & Relative Value
    plot_div_norm_eps = ia_go_norm_ttm_eps_chart(eps_df, stk_ticker, sdate=act_sdate, edate=act_edate, eps_df2=eps_df2, ticker_symbol2=stk_ticker2, norm_prices_df=norm_prices_df) if stk_ticker else ""

    bench_chart_title = f"{bench_spec['label']} ({bench_spec['unit']})"
    pdiv1 = ia_go_graph(
        prices_df[[prices_df.columns[0], prices_df.columns[-1]]],
        1,
        "r",
        y_scale,
        bench_chart_title,
        pe_data=None,
        benchmark_spec=bench_spec,
    ) if len(prices_df.columns) >= 2 else "<div></div>"
    
    # Primary Stock Price individual chart with P/E corridor
    pdiv2 = ia_go_graph(prices_df[[prices_df.columns[1], prices_df.columns[-1]]], 1, "b", y_scale, f"Stock price ({short_name(stk_ticker)})", pe_data=pe_data) if len(prices_df.columns) >= 2 else "<div></div>"
    
    # Secondary Stock Price individual chart with P/E corridor
    pdiv2_sec = ia_go_graph(prices_df[[prices_df.columns[2], prices_df.columns[-1]]], 1, "b", y_scale, f"Stock price ({short_name(stk_ticker2)})", pe_data=pe_data2) if (stk_ticker2 and len(prices_df.columns) >= 3) else ""

    # Embedded comparison: Relative Performance over the period (Base 100 + P/E & PEG subcharts)
    pe_combo = None
    if pe_data or pe_data2:
        pe_combo = {
            'pe1': pe_data,
            'pe2': pe_data2,
            'sname1': short_name(stk_ticker),
            'sname2': short_name(stk_ticker2) if stk_ticker2 else None,
            'daily_pe': pe_data.get('daily_pe') if pe_data else None,
            'daily_peg_plot': pe_data.get('daily_peg_plot') if pe_data else None,
            'median_pe': pe_data.get('median_pe') if pe_data else None,
            'upper_pe': pe_data.get('upper_pe') if pe_data else None,
            'lower_pe': pe_data.get('lower_pe') if pe_data else None,
            'median_peg': pe_data.get('median_peg') if pe_data else None
        }
    pdiv3 = ia_go_graph(norm_prices_df, 1, 0, y_scale, "Relative performance over the period", pe_data=pe_combo, benchmark_spec=bench_spec)

    norm_reset_df = ia_reset_returns(ia_norm_price(prices_df), cycles)
    norm_reset_df = ia_populate_cycle(norm_reset_df, cycles)

    cycle_title_map = {
        "bull_bear": "market cycles",
        "calendar_year": "calendar years",
        "financial_year": "financial years",
        "quarterly": "quarters",
        "monthly": "months",
    }
    c_period_name = cycle_title_map.get(cycle_type, "cycles")
    pdiv4 = ia_go_graph(norm_reset_df, 1, 1, y_scale, f"Relative performance across {c_period_name}", benchmark_spec=bench_spec)

    # Embedded comparison: Risk Metrics Table (Primary & Secondary vs Benchmark)
    eval_cols = [prices_df.columns[0], prices_df.columns[1]]
    if stk_ticker2 and len(prices_df.columns) >= 3 and prices_df.columns[2] != 'Phase':
        eval_cols.append(prices_df.columns[2])
    risk_metric_df = ia_calc_risk_metrics(
        prices_df[eval_cols],
        cycles,
        cycle_type=cycle_type,
        benchmark_category=bench_cat,
    ) if (prices_df is not None and not prices_df.empty and cycles) else pd.DataFrame()

    tbl_title_metric = "macro sensitivity" if bench_cat in ("commodity", "fx") else "beta"
    pdiv5 = ia_go_table(
        risk_metric_df,
        "s",
        f"Relative performance & {tbl_title_metric} across {c_period_name}",
        benchmark_spec=bench_spec,
    )

    try:
        orig_prices_df.to_csv('origprices.csv')
        prices_df.to_csv('prices.csv')
        norm_prices_df.to_csv('norm_prices.csv')
        norm_reset_df.to_csv('norm_reset.csv')
        risk_metric_df.to_csv('risk_metrics.csv')
    except Exception:
        pass

    req_s = pd.to_datetime(sdate).normalize()
    cur_s = pd.to_datetime(act_sdate).normalize()
    if cur_s > req_s:
        align_note = f" (auto-aligned to earliest available data: {cur_s.strftime('%d-%m-%Y')})"
    else:
        align_note = ""
    msg = f"Analysis conducted from : {cur_s.strftime('%d-%m-%Y')} to {pd.to_datetime(act_edate).strftime('%d-%m-%Y')}{align_note}"

    # ---------------------------------------------------------
    # Relative Volatility & Volume Shock Detection
    # ---------------------------------------------------------
    global _LAST_VOLUME_DF
    volume_df = _LAST_VOLUME_DF.reindex(prices_df.index).copy() if not _LAST_VOLUME_DF.empty else pd.DataFrame()
    from . import ia_volatility
    ben_sym = ben_id_resolved
    vol_analysis = ia_volatility.build_relative_volatility_analysis(
        prices_df=prices_df,
        volume_df=volume_df,
        benchmark=ben_sym,
        primary_ticker=stk_ticker,
        secondary_ticker=stk_ticker2,
        primary_name=short_name(stk_ticker) if stk_ticker else None,
        secondary_name=short_name(stk_ticker2) if stk_ticker2 else None,
        benchmark_name=short_name(ben_sym)
    )
    plot_div_vol_shock = ia_volatility.build_volatility_shocks_plotly_chart(vol_analysis)

    global _LAST_REPORT_DATA
    _LAST_REPORT_DATA = {
        'benchmark': ben_id_resolved,
        'benchmark_spec': bench_spec,
        'stk_ticker': stk_ticker,
        'stk_ticker2': stk_ticker2,
        'prices_df': prices_df,
        'cycle_anchor_df': cycle_anchor_df,
        'volume_df': volume_df,
        'vol_analysis': vol_analysis,
        'plot_div_vol_shock': plot_div_vol_shock,
        'norm_prices_df': norm_prices_df,
        'risk_metric_df': risk_metric_df,
        'cycles': cycles,
        'cycle_type': cycle_type,
        'act_sdate': act_sdate,
        'act_edate': act_edate,
        'eps_df': eps_df,
        'eps_df2': eps_df2,
        'pe_data': pe_data,
        'pe_data2': pe_data2,
    }

    return (pdiv4, pdiv5, tbl_div_eps, plot_div_eps_growth, plot_div_ttm_eps, pdiv3, pdiv2, pdiv1, msg, pdiv2_sec, plot_div_ttm_eps2, tbl_div_eps2, plot_div_norm_eps)


def ia_build_pov_data_payload(y_scale="Log", cycle_type="bull_bear"):
    """
    Build the compact JSON payload for `window.__investAidePoVData`.
    Exposes only already-aligned daily series used by Plotly plus the
    `bull_bear_cycles` & `full_period_row` (does NOT precompute calendar,
    financial year, quarterly, or monthly views on the server).
    """
    rep = _LAST_REPORT_DATA or {}
    prices_df = rep.get('prices_df')
    if prices_df is None or not isinstance(prices_df, pd.DataFrame) or prices_df.empty or prices_df.shape[1] < 2:
        return None

    mkt_col = prices_df.columns[0]
    pri_col = prices_df.columns[1]
    has_sec = bool(
        rep.get('stk_ticker2')
        and prices_df.shape[1] >= 3
        and str(prices_df.columns[2]) != 'Phase'
    )
    sec_col = prices_df.columns[2] if has_sec else None

    bench_spec = rep.get('benchmark_spec') or ia_bench.get_benchmark_spec(rep.get('benchmark') or str(mkt_col))
    bench_cat = str(bench_spec.get('category', 'equity') or 'equity').lower()
    bench_short = bench_spec.get('short_label') or short_name(mkt_col)
    pri_short = short_name(pri_col)
    sec_short = short_name(sec_col) if has_sec else None

    if rep.get('cycle_type') == 'bull_bear':
        bb_cycles = rep.get('cycles') or []
        bb_rm_df = rep.get('risk_metric_df')
    else:
        anchor_df = rep.get('cycle_anchor_df')
        bb_cycles = ia_get_cycles_by_type(anchor_df, cycle_type="bull_bear", bear_decline=0.25) if (anchor_df is not None and not anchor_df.empty) else []
        eval_cols = [mkt_col, pri_col] + ([sec_col] if has_sec else [])
        bb_rm_df = ia_calc_risk_metrics(
            prices_df[eval_cols],
            bb_cycles,
            cycle_type="bull_bear",
            benchmark_category=bench_cat,
        ) if bb_cycles else pd.DataFrame()

    def _f(v, decimals=4):
        if v is None or pd.isna(v):
            return None
        try:
            fv = float(v)
            if not math.isfinite(fv):
                return None
            return round(fv, decimals)
        except Exception:
            return None

    def _rm_row_to_dict(row):
        sd = row.get('Start Date')
        ed = row.get('End Date')
        sd_str = sd.strftime("%Y-%m-%d") if hasattr(sd, 'strftime') else (str(sd) if pd.notna(sd) else None)
        ed_str = ed.strftime("%Y-%m-%d") if hasattr(ed, 'strftime') else (str(ed) if pd.notna(ed) else None)

        mkt_ret = None
        pri_ret = None
        pri_beta = None
        sec_ret = None
        sec_beta = None

        for col in row.index:
            cl = str(col).lower()
            if cl == f"{str(bench_short).lower()} return" or cl in ("benchmark return", "market return"):
                mkt_ret = _f(row[col], 1)
            elif cl == f"{str(pri_short).lower()} return" or cl == "stock return":
                pri_ret = _f(row[col], 1)
            elif cl == "beta" or cl == "macro sensitivity (beta)" or cl == f"{str(pri_short).lower()} beta" or cl == f"{str(pri_short).lower()} macro sensitivity (beta)":
                pri_beta = _f(row[col], 2)
            elif has_sec and sec_short and cl == f"{str(sec_short).lower()} return":
                sec_ret = _f(row[col], 1)
            elif has_sec and sec_short and cl in (f"{str(sec_short).lower()} beta", f"{str(sec_short).lower()} macro sensitivity (beta)"):
                sec_beta = _f(row[col], 2)

        return {
            "phase": str(row.get('Phase', '')),
            "start_date": sd_str,
            "end_date": ed_str,
            "benchmark_return_pct": mkt_ret,
            "primary_return_pct": pri_ret,
            "primary_beta": pri_beta,
            "secondary_return_pct": sec_ret,
            "secondary_beta": sec_beta,
        }

    bull_bear_rows = []
    full_period_row = None
    if bb_rm_df is not None and isinstance(bb_rm_df, pd.DataFrame) and not bb_rm_df.empty:
        for idx, row in bb_rm_df.iterrows():
            rd = _rm_row_to_dict(row)
            if rd["phase"].strip() == "Full Period":
                full_period_row = rd
            else:
                if isinstance(idx, (int, np.integer)) and int(idx) < len(bb_cycles):
                    c_tup = bb_cycles[int(idx)]
                    rd["dir"] = str(c_tup[1])
                    rd["start_idx"] = int(c_tup[2])
                    rd["end_idx"] = int(min(len(prices_df.index) - 1, c_tup[3]))
                bull_bear_rows.append(rd)

    dates_list = [idx.strftime("%Y-%m-%d") for idx in prices_df.index]
    bench_series = [_f(v, 4) for v in prices_df[mkt_col].tolist()]
    pri_series = [_f(v, 4) for v in prices_df[pri_col].tolist()]
    sec_series = [_f(v, 4) for v in prices_df[sec_col].tolist()] if has_sec else None

    full_corr1 = bb_rm_df.attrs.get("full_corr1") if (bb_rm_df is not None and hasattr(bb_rm_df, "attrs")) else None
    full_corr2 = bb_rm_df.attrs.get("full_corr2") if (bb_rm_df is not None and hasattr(bb_rm_df, "attrs")) else None

    return {
        "benchmark_id": str(bench_spec.get("id") or mkt_col),
        "benchmark_short": bench_short,
        "benchmark_label": bench_spec.get("label") or bench_short,
        "benchmark_unit": bench_spec.get("unit") or "pts",
        "benchmark_category": bench_cat,
        "primary_ticker": rep.get('stk_ticker') or str(pri_col),
        "primary_short": pri_short,
        "secondary_ticker": rep.get('stk_ticker2') if has_sec else None,
        "secondary_short": sec_short,
        "has_secondary": has_sec,
        "initial_yaxis": str(y_scale or "log").lower(),
        "initial_cycle_type": str(cycle_type or rep.get('cycle_type') or "bull_bear"),
        "full_corr1": _f(full_corr1, 3),
        "full_corr2": _f(full_corr2, 3),
        "dates": dates_list,
        "benchmark_close": bench_series,
        "primary_close": pri_series,
        "secondary_close": sec_series,
        "bull_bear_cycles": bull_bear_rows,
        "full_period_row": full_period_row,
    }

def ia_go_volatility_shocks_chart():
    """Returns the cached Plotly HTML div for Relative Volatility & Volume Shock Detection."""
    return _LAST_REPORT_DATA.get('plot_div_vol_shock', '')

def ia_get_financials(comp, exch, sdate, edate):
    cname = ia_sinfo.stock_name_code_map.get(comp, [None, None, comp])[2]
    tbl_div_fin = ia_get_company_financials_widget(comp, sname=cname)
    msg = f"Audited corporate financial statements for {cname}"
    return (tbl_div_fin, "", msg)



def ia_reset_returns(ip_df, cycles):
    if ip_df is None or ip_df.empty or not cycles or len(ip_df.columns) == 0:
        return pd.DataFrame()

    op_df = pd.DataFrame(index=ip_df.index)

    mkt_col = ip_df.columns[0]
    stk_cols = [c for c in ip_df.columns[1:] if c != 'Phase']

    for ctr in range(0, len(cycles)):
        op_df[mkt_col + " " + str(ctr)] = np.nan
        for sc in stk_cols:
            sname = short_name(sc)
            op_df[sc + " " + str(ctr)] = np.nan
            rel_label = f"RelVal {sname} {ctr}" if len(stk_cols) > 1 else f"RelVal {ctr}"
            op_df[rel_label] = np.nan
        if len(stk_cols) >= 2:
            sname1 = short_name(stk_cols[0])
            sname2 = short_name(stk_cols[1])
            op_df[f"RelVal {sname1} vs {sname2} {ctr}"] = np.nan

    for ctr in range(0, len(cycles)):
        try:
            s_iloc = cycles[ctr][2]
            e_iloc = cycles[ctr][3]
            if s_iloc < len(ip_df.index):
                base_mkt = ip_df[mkt_col].iloc[s_iloc]
                if base_mkt != 0 and not pd.isna(base_mkt):
                    sub_mkt = 100 * ip_df[mkt_col].iloc[s_iloc:e_iloc + 1] / base_mkt
                    op_df.iloc[s_iloc:e_iloc + 1, op_df.columns.get_loc(mkt_col + " " + str(ctr))] = sub_mkt

                sub_stk_dict = {}
                for sc in stk_cols:
                    base_stk = ip_df[sc].iloc[s_iloc]
                    if base_stk != 0 and not pd.isna(base_stk):
                        sub_stk = 100 * ip_df[sc].iloc[s_iloc:e_iloc + 1] / base_stk
                        sub_stk_dict[sc] = sub_stk
                        op_df.iloc[s_iloc:e_iloc + 1, op_df.columns.get_loc(sc + " " + str(ctr))] = sub_stk

                        if base_mkt != 0 and not pd.isna(base_mkt):
                            sub_rel = sub_stk / sub_mkt.replace(0, np.nan)
                            sname = short_name(sc)
                            rel_label = f"RelVal {sname} {ctr}" if len(stk_cols) > 1 else f"RelVal {ctr}"
                            op_df.iloc[s_iloc:e_iloc + 1, op_df.columns.get_loc(rel_label)] = sub_rel

                if len(stk_cols) >= 2:
                    sc1 = stk_cols[0]
                    sc2 = stk_cols[1]
                    if sc1 in sub_stk_dict and sc2 in sub_stk_dict:
                        sub_pair = sub_stk_dict[sc1] / sub_stk_dict[sc2].replace(0, np.nan)
                        sname1 = short_name(sc1)
                        sname2 = short_name(sc2)
                        pair_label = f"RelVal {sname1} vs {sname2} {ctr}"
                        op_df.iloc[s_iloc:e_iloc + 1, op_df.columns.get_loc(pair_label)] = sub_pair
        except Exception:
            pass

    return op_df


def ia_calc_risk_metrics(prices_df, cycles, cycle_type="bull_bear", benchmark_category="equity"):
    is_macro = str(benchmark_category or "equity").lower() in ("commodity", "fx")
    beta_col_solo = "Macro Sensitivity (Beta)" if is_macro else "beta"
    beta_col_suffix = " Macro Sensitivity (Beta)" if is_macro else " Beta"

    if prices_df is None or prices_df.empty or prices_df.shape[1] < 2 or not cycles or len(prices_df) == 0:
        return pd.DataFrame(columns=["Phase", "Start Date", "End Date", beta_col_solo, "Stock Return", "Benchmark Return"])

    mkt_idx = prices_df.columns[0]
    stk_idx = prices_df.columns[1]
    has_sec = (prices_df.shape[1] >= 3 and prices_df.columns[2] != 'Phase')
    stk_idx2 = prices_df.columns[2] if has_sec else None

    sname_mkt = short_name(mkt_idx)
    sname_stk = short_name(stk_idx)
    sname_stk2 = short_name(stk_idx2) if has_sec else None

    if has_sec:
        cols = [
            "Phase", "Start Date", "End Date",
            sname_mkt + " Return",
            sname_stk + " Return", sname_stk + beta_col_suffix,
            sname_stk2 + " Return", sname_stk2 + beta_col_suffix,
        ]
    else:
        cols = ["Phase", "Start Date", "End Date", beta_col_solo, sname_stk + " Return", sname_mkt + " Return"]

    rm_df = pd.DataFrame(columns=cols, index=list(range(0, len(cycles) + 1)))
    rm_df.attrs["benchmark_category"] = benchmark_category
    rm_df.attrs["full_corr1"] = None
    rm_df.attrs["full_corr2"] = None
    rm_df.attrs["sname_mkt"] = sname_mkt
    rm_df.attrs["sname_stk"] = sname_stk
    rm_df.attrs["sname_stk2"] = sname_stk2

    for phase in range(0, len(cycles)):
        try:
            sd_iloc = cycles[phase][2]
            ed_iloc = min(len(prices_df.index) - 1, cycles[phase][3])

            if cycle_type == "bull_bear":
                dir_label = "Bull" if cycles[phase][1] == "U" else "Bear"
                rm_df.loc[phase, "Phase"] = f"Cycle {phase + 1} ({dir_label})"
            else:
                rm_df.loc[phase, "Phase"] = str(cycles[phase][0])

            if sd_iloc < len(prices_df.index):
                rm_df.loc[phase, "Start Date"] = prices_df.index[sd_iloc].date()
                rm_df.loc[phase, "End Date"] = prices_df.index[ed_iloc].date()

                mini_df = prices_df.iloc[sd_iloc:ed_iloc + 1]
                if not mini_df.empty and len(mini_df) > 1:
                    mini_ret_df = np.log(mini_df / mini_df.shift(1)).dropna()
                    cov_mtx = mini_ret_df.cov()
                    if not cov_mtx.empty and cov_mtx.shape[0] > 1 and cov_mtx.iloc[0, 0] > 1e-12:
                        if has_sec:
                            rm_df.loc[phase, sname_stk + beta_col_suffix] = np.round(cov_mtx.iloc[1, 0] / cov_mtx.iloc[0, 0], 2)
                            if cov_mtx.shape[0] > 2:
                                rm_df.loc[phase, sname_stk2 + beta_col_suffix] = np.round(cov_mtx.iloc[2, 0] / cov_mtx.iloc[0, 0], 2)
                        else:
                            rm_df.loc[phase, beta_col_solo] = np.round(cov_mtx.iloc[1, 0] / cov_mtx.iloc[0, 0], 2)

                s_start = prices_df[stk_idx].iloc[sd_iloc]
                s_end = prices_df[stk_idx].iloc[ed_iloc]
                m_start = prices_df[mkt_idx].iloc[sd_iloc]
                m_end = prices_df[mkt_idx].iloc[ed_iloc]

                if m_start != 0 and not pd.isna(m_start):
                    rm_df.loc[phase, sname_mkt + " Return"] = round(np.round((m_end / m_start - 1), 3) * 100, 1)
                if s_start != 0 and not pd.isna(s_start):
                    rm_df.loc[phase, sname_stk + " Return"] = round(np.round((s_end / s_start - 1), 3) * 100, 1)

                if has_sec and stk_idx2:
                    s2_start = prices_df[stk_idx2].iloc[sd_iloc]
                    s2_end = prices_df[stk_idx2].iloc[ed_iloc]
                    if s2_start != 0 and not pd.isna(s2_start):
                        rm_df.loc[phase, sname_stk2 + " Return"] = round(np.round((s2_end / s2_start - 1), 3) * 100, 1)
        except Exception:
            pass

    try:
        rm_df.loc[len(cycles), "Phase"] = "Full Period"
        if len(prices_df.index) > 0:
            rm_df.loc[len(cycles), "Start Date"] = prices_df.index[0].date()
            rm_df.loc[len(cycles), "End Date"] = prices_df.index[-1].date()
            mini_df = prices_df
            if not mini_df.empty and len(mini_df) > 1:
                mini_ret_df = np.log(mini_df / mini_df.shift(1)).dropna()
                cov_mtx = mini_ret_df.cov()
                if not cov_mtx.empty and cov_mtx.shape[0] > 1 and cov_mtx.iloc[0, 0] > 1e-12:
                    if has_sec:
                        rm_df.loc[len(cycles), sname_stk + beta_col_suffix] = np.round(cov_mtx.iloc[1, 0] / cov_mtx.iloc[0, 0], 2)
                        if cov_mtx.shape[0] > 2:
                            rm_df.loc[len(cycles), sname_stk2 + beta_col_suffix] = np.round(cov_mtx.iloc[2, 0] / cov_mtx.iloc[0, 0], 2)
                    else:
                        rm_df.loc[len(cycles), beta_col_solo] = np.round(cov_mtx.iloc[1, 0] / cov_mtx.iloc[0, 0], 2)
                try:
                    c1 = mini_ret_df.iloc[:, 1].corr(mini_ret_df.iloc[:, 0])
                    if pd.notna(c1) and np.isfinite(c1):
                        rm_df.attrs["full_corr1"] = round(float(c1), 3)
                    if has_sec and mini_ret_df.shape[1] > 2:
                        c2 = mini_ret_df.iloc[:, 2].corr(mini_ret_df.iloc[:, 0])
                        if pd.notna(c2) and np.isfinite(c2):
                            rm_df.attrs["full_corr2"] = round(float(c2), 3)
                except Exception:
                    pass

            s_start = prices_df[stk_idx].iloc[0]
            s_end = prices_df[stk_idx].iloc[-1]
            m_start = prices_df[mkt_idx].iloc[0]
            m_end = prices_df[mkt_idx].iloc[-1]
            if m_start != 0 and not pd.isna(m_start):
                rm_df.loc[len(cycles), sname_mkt + " Return"] = round(np.round((m_end / m_start - 1), 3) * 100, 1)
            if s_start != 0 and not pd.isna(s_start):
                rm_df.loc[len(cycles), sname_stk + " Return"] = round(np.round((s_end / s_start - 1), 3) * 100, 1)

            if has_sec and stk_idx2:
                s2_start = prices_df[stk_idx2].iloc[0]
                s2_end = prices_df[stk_idx2].iloc[-1]
                if s2_start != 0 and not pd.isna(s2_start):
                    rm_df.loc[len(cycles), sname_stk2 + " Return"] = round(np.round((s2_end / s2_start - 1), 3) * 100, 1)
    except Exception:
        pass

    return rm_df

def ia_get_cycles_by_type(prices_df, cycle_type="bull_bear", bear_decline=0.25):
    if prices_df is None or prices_df.empty or len(prices_df) < 2 or len(prices_df.columns) == 0:
        return []

    if cycle_type == "bull_bear":
        return ia_get_cycle_dates(prices_df, bear_decline)

    d = pd.to_datetime(prices_df.index)
    n = len(d)
    if n < 2:
        return []

    cycles = []

    if cycle_type == "calendar_year":
        years = sorted(list(set(d.year)))
        prev_e = 0
        for i, y in enumerate(years):
            matching = np.where(d.year == y)[0]
            if len(matching) == 0:
                continue
            cur_e = matching[-1]
            cur_s = 0 if i == 0 else prev_e
            if cur_s < cur_e:
                m_start = prices_df.iloc[cur_s, 0]
                m_end = prices_df.iloc[cur_e, 0]
                p_dir = "D" if m_end < m_start else "U"
                cycles.append((f"CY {y}", p_dir, cur_s, cur_e))
                prev_e = cur_e

    elif cycle_type == "financial_year":
        fy_list = []
        for dt_val in d:
            fy_start = dt_val.year if dt_val.month >= 4 else dt_val.year - 1
            fy_list.append(fy_start)
        fy_series = pd.Series(fy_list, index=d)
        unique_fys = sorted(list(set(fy_list)))
        prev_e = 0
        for i, fy in enumerate(unique_fys):
            matching = np.where(fy_series == fy)[0]
            if len(matching) == 0:
                continue
            cur_e = matching[-1]
            cur_s = 0 if i == 0 else prev_e
            if cur_s < cur_e:
                m_start = prices_df.iloc[cur_s, 0]
                m_end = prices_df.iloc[cur_e, 0]
                p_dir = "D" if m_end < m_start else "U"
                cycles.append((f"FY {fy}-{str(fy + 1)[-2:]}", p_dir, cur_s, cur_e))
                prev_e = cur_e

    elif cycle_type == "quarterly":
        q_tuples = [(dt_val.year, (dt_val.month - 1) // 3 + 1) for dt_val in d]
        unique_qs = []
        for q in q_tuples:
            if q not in unique_qs:
                unique_qs.append(q)
        prev_e = 0
        for i, q in enumerate(unique_qs):
            matching = np.where([qt == q for qt in q_tuples])[0]
            if len(matching) == 0:
                continue
            cur_e = matching[-1]
            cur_s = 0 if i == 0 else prev_e
            if cur_s < cur_e:
                m_start = prices_df.iloc[cur_s, 0]
                m_end = prices_df.iloc[cur_e, 0]
                p_dir = "D" if m_end < m_start else "U"
                cycles.append((f"Q{q[1]} {q[0]}", p_dir, cur_s, cur_e))
                prev_e = cur_e

    elif cycle_type == "monthly":
        m_tuples = [(dt_val.year, dt_val.month) for dt_val in d]
        unique_ms = []
        for m in m_tuples:
            if m not in unique_ms:
                unique_ms.append(m)
        prev_e = 0
        for i, m in enumerate(unique_ms):
            matching = np.where([mt == m for mt in m_tuples])[0]
            if len(matching) == 0:
                continue
            cur_e = matching[-1]
            cur_s = 0 if i == 0 else prev_e
            if cur_s < cur_e:
                m_start = prices_df.iloc[cur_s, 0]
                m_end = prices_df.iloc[cur_e, 0]
                p_dir = "D" if m_end < m_start else "U"
                month_name = d[cur_e].strftime("%b %Y")
                cycles.append((month_name, p_dir, cur_s, cur_e))
                prev_e = cur_e

    return cycles


def ia_get_cycle_dates(prices_df, bear_decline):
    if prices_df is None or prices_df.empty or len(prices_df) < 2 or len(prices_df.columns) == 0:
        return []

    avg_period = 1
    bull_rise = 1 / (1 - bear_decline) - 1
    smooth_price_df = prices_df.iloc[:].rolling(window=avg_period).mean().copy()
    smooth_price_df.iloc[0:avg_period - 1] = prices_df.iloc[0:avg_period - 1]
    cname = smooth_price_df.columns[0]

    if smooth_price_df[cname].dropna().empty:
        return []

    try:
        idx_gmax = smooth_price_df[cname].idxmax()
        idx_gmin = smooth_price_df[cname].idxmin()
    except Exception:
        return []

    if pd.isna(idx_gmax) or pd.isna(idx_gmin):
        return []

    print("$$$$ Peaks in full period $$$$$ : ", idx_gmax, idx_gmin)

    if idx_gmax > idx_gmin:
        init_dir = "D"
    else:
        init_dir = "U"

    n_rows = smooth_price_df.shape[0]
    if n_rows == 0:
        return []

    watermark = [np.nan] * n_rows
    direction = [init_dir] * n_rows
    wmk2dt_ret = [np.nan] * n_rows
    toggle = [0] * n_rows

    series_vals = smooth_price_df[cname].values
    watermark[0] = series_vals[0]
    wmk2dt_ret[0] = 0

    toggle_list = [0]

    for count in range(1, n_rows):
        pret = wmk2dt_ret[count - 1]
        pdirec = direction[count - 1]

        if (pdirec == "U") and (pret > 0):
            watermark[count] = series_vals[count - 1]
        elif (pdirec == "D") and (pret < 0):
            watermark[count] = series_vals[count - 1]
        elif (pret >= bull_rise) or (pret <= -1 * bear_decline):
            watermark[count] = series_vals[count - 1]
        else:
            watermark[count] = watermark[count - 1]

        prev_wmk = watermark[count]
        if prev_wmk != 0 and not pd.isna(prev_wmk):
            wmk2dt_ret[count] = series_vals[count] / prev_wmk - 1
        else:
            wmk2dt_ret[count] = 0

        if watermark[count] == watermark[count - 1]:
            direction[count] = direction[count - 1]
        else:
            if watermark[count] < watermark[count - 1]:
                direction[count] = "D"
            else:
                direction[count] = "U"

        if direction[count] == direction[count - 1]:
            toggle[count] = 0
        else:
            toggle_list.append(count)
            toggle[count] = 1

    toggle[0] = 1
    toggle[-1] = 1
    toggle_list.append(n_rows - 1)

    smooth_price_df['watermark'] = watermark
    smooth_price_df['direction'] = direction
    smooth_price_df['wmk2dt_ret'] = wmk2dt_ret
    smooth_price_df['toggle'] = toggle

    phases = len(toggle_list) - 1
    if phases < 1:
        return []

    indices = []
    s_iloc = 0

    for phase in range(0, phases):
        pst_iloc = toggle_list[phase]
        pen_iloc = toggle_list[phase + 1]
        p_dir = direction[pen_iloc - 1]

        try:
            if p_dir == "U":
                p_peak = smooth_price_df[cname].iloc[pst_iloc:pen_iloc - 1].idxmax()
            else:
                p_peak = smooth_price_df[cname].iloc[pst_iloc:pen_iloc - 1].idxmin()

            e_iloc = smooth_price_df.index.get_loc(p_peak)
            indices.append((p_peak, p_dir, s_iloc, e_iloc))
            s_iloc = e_iloc
        except Exception:
            pass

    try:
        p_peak = smooth_price_df.index[pen_iloc]
        p_dir = direction[pen_iloc - 1]
        indices.append((p_peak, p_dir, s_iloc, pen_iloc))
    except Exception:
        pass

    cycles = indices
    last_ph = len(cycles)

    if last_ph >= 2 and cycles[last_ph - 1][1] == cycles[last_ph - 2][1]:
        tpl1 = (cycles[last_ph - 2][0], cycles[last_ph - 2][1], cycles[last_ph - 2][2], cycles[last_ph - 1][3])
        cycles.pop()
        cycles.pop()
        cycles.append(tpl1)

    return cycles




def _download_single_equity_series(ticker, sdate, edate):
    """Download price and volume series for a single ticker via yfinance / pandas_datareader (15m cached)."""
    ckey = f"ia_ohlcv:{ticker}:{str(sdate)[:10]}:{str(edate)[:10]}"
    cached = _safe_cache_get(ckey)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] is not None and not cached[0].empty:
        c_vol = cached[1].copy() if cached[1] is not None else None
        return cached[0].copy(), c_vol

    temp_data = None
    temp_vol = None
    try:
        downloaded = yf.download(ticker, start=sdate, end=edate, progress=False)
        if downloaded is not None and not downloaded.empty:
            if isinstance(downloaded.columns, pd.MultiIndex):
                lvl0 = downloaded.columns.get_level_values(0)
                if 'Adj Close' in lvl0:
                    temp_data = downloaded.xs('Adj Close', axis=1, level=0)
                elif 'Close' in lvl0:
                    temp_data = downloaded.xs('Close', axis=1, level=0)
                if 'Volume' in lvl0:
                    temp_vol = downloaded.xs('Volume', axis=1, level=0)
            else:
                if 'Adj Close' in downloaded.columns:
                    temp_data = downloaded['Adj Close']
                elif 'Close' in downloaded.columns:
                    temp_data = downloaded['Close']
                if 'Volume' in downloaded.columns:
                    temp_vol = downloaded['Volume']
            if isinstance(temp_data, pd.DataFrame):
                temp_data = temp_data.iloc[:, 0]
            if isinstance(temp_vol, pd.DataFrame):
                temp_vol = temp_vol.iloc[:, 0]
    except Exception:
        temp_data = None
        temp_vol = None

    if temp_data is None or temp_data.empty:
        try:
            sess = _get_shared_yf_session()
            t = yf.Ticker(ticker, session=sess) if sess else yf.Ticker(ticker)
            hist = t.history(start=sdate, end=edate)
            if hist is not None and not hist.empty:
                if isinstance(hist.columns, pd.MultiIndex):
                    lvl0 = hist.columns.get_level_values(0)
                    if 'Adj Close' in lvl0:
                        temp_data = hist.xs('Adj Close', axis=1, level=0)
                    elif 'Close' in lvl0:
                        temp_data = hist.xs('Close', axis=1, level=0)
                    if 'Volume' in lvl0:
                        temp_vol = hist.xs('Volume', axis=1, level=0)
                else:
                    if 'Adj Close' in hist.columns:
                        temp_data = hist['Adj Close']
                    elif 'Close' in hist.columns:
                        temp_data = hist['Close']
                    if 'Volume' in hist.columns:
                        temp_vol = hist['Volume']
                if isinstance(temp_data, pd.DataFrame):
                    temp_data = temp_data.iloc[:, 0]
                if isinstance(temp_vol, pd.DataFrame):
                    temp_vol = temp_vol.iloc[:, 0]
        except Exception:
            temp_data = None
            temp_vol = None

    if temp_data is None or temp_data.empty:
        try:
            reader_df = wb.DataReader(ticker, data_source="yahoo", start=sdate, end=edate)
            if 'Adj Close' in reader_df.columns:
                temp_data = reader_df['Adj Close']
            elif 'Close' in reader_df.columns:
                temp_data = reader_df['Close']
            if 'Volume' in reader_df.columns:
                temp_vol = reader_df['Volume']
            if isinstance(temp_data, pd.DataFrame):
                temp_data = temp_data.iloc[:, 0]
            if isinstance(temp_vol, pd.DataFrame):
                temp_vol = temp_vol.iloc[:, 0]
        except Exception:
            temp_data = None
            temp_vol = None

    if temp_data is not None and not temp_data.empty:
        _safe_cache_set(ckey, (temp_data, temp_vol), timeout=900)
    return temp_data, temp_vol


def ia_get_prices(stock_list, sdate, edate):
    cleaned_inputs = [str(t).strip() for t in stock_list if t and str(t).upper() != "NA"]
    ticker_list = [ia_bench.resolve_benchmark_id(t) if i == 0 else t for i, t in enumerate(cleaned_inputs)]

    stk_price_df = pd.DataFrame()
    stk_volume_df = pd.DataFrame()

    missing_stocks = {}
    req_sdate = pd.to_datetime(sdate).tz_localize(None).normalize() if sdate else None
    req_edate = pd.to_datetime(edate).tz_localize(None).normalize() if edate else None
    min_sdate = req_sdate
    max_edate = req_edate

    first_is_bench = bool(ticker_list and ticker_list[0] in ia_bench.BENCHMARK_BY_ID)
    bench_id = ticker_list[0] if first_is_bench else None
    fetch_first = ticker_list[1:] if first_is_bench else ticker_list

    # 1. Fetch NSE equity tickers first to establish NSE trading-day index
    for ticker in fetch_first:
        if not ticker or str(ticker).upper() == "NA":
            continue
        temp_data, temp_vol = _download_single_equity_series(ticker, sdate, edate)
        if temp_data is not None and not temp_data.empty and len(temp_data) > 0:
            temp_data = ia_bench.normalize_daily_series(temp_data)
            stk_price_df[ticker] = temp_data

            if temp_vol is not None and not temp_vol.empty and len(temp_vol) > 0:
                if hasattr(temp_vol.index, 'tz') and temp_vol.index.tz is not None:
                    temp_vol.index = temp_vol.index.tz_localize(None)
                temp_vol.index = pd.to_datetime(temp_vol.index).normalize()
                stk_volume_df[ticker] = temp_vol

            try:
                t_first = temp_data.index[0]
                t_last = temp_data.index[-1]
                if req_sdate is not None and t_first > req_sdate:
                    missing_stocks[ticker] = f"Data starts {t_first.strftime('%d-%m-%Y')}"
                if req_edate is not None and t_last < req_edate:
                    missing_stocks[ticker] = f"Data ends {t_last.strftime('%d-%m-%Y')}"
            except Exception:
                pass
        else:
            missing_stocks[ticker] = "No data available"
            if stk_price_df.shape[0] > 0:
                stk_price_df[ticker] = np.nan
            else:
                stk_price_df[ticker] = pd.Series(dtype=float)

    # 2. Align catalogued benchmark (Equity Index, Commodity, or FX Basket) strictly onto NSE dates
    if bench_id:
        valid_eq_cols = [c for c in stk_price_df.columns if stk_price_df[c].dropna().shape[0] > 0]
        target_nse_index = None
        if valid_eq_cols:
            eq_firsts = [stk_price_df[c].first_valid_index() for c in valid_eq_cols]
            eq_lasts = [stk_price_df[c].last_valid_index() for c in valid_eq_cols]
            eq_s = max(eq_firsts)
            eq_e = min(eq_lasts)
            if req_sdate is not None:
                eq_s = max(eq_s, req_sdate)
            if req_edate is not None:
                eq_e = min(eq_e, req_edate)
            eq_slice = stk_price_df.loc[eq_s:eq_e].dropna(subset=valid_eq_cols)
            if not eq_slice.empty:
                target_nse_index = eq_slice.index

        bench_series = ia_bench.fetch_and_align_benchmark(
            bench_id,
            target_nse_index=target_nse_index,
            sdate=sdate,
            edate=edate,
        )
        if bench_series is not None and not bench_series.dropna().empty:
            valid_bench = bench_series.dropna()
            try:
                b_first = valid_bench.index[0]
                b_last = valid_bench.index[-1]
                if req_sdate is not None and b_first > req_sdate:
                    missing_stocks[bench_id] = f"Data starts {b_first.strftime('%d-%m-%Y')}"
                if req_edate is not None and b_last < req_edate:
                    missing_stocks[bench_id] = f"Data ends {b_last.strftime('%d-%m-%Y')}"
            except Exception:
                pass

            if target_nse_index is not None:
                stk_price_df.insert(0, bench_id, bench_series.reindex(stk_price_df.index))
            else:
                stk_price_df[bench_id] = bench_series
        else:
            missing_stocks[bench_id] = "No data available"
            if stk_price_df.shape[0] > 0:
                stk_price_df.insert(0, bench_id, np.nan)
            else:
                stk_price_df[bench_id] = pd.Series(dtype=float)

    # Preserve exact requested column order
    ordered_cols = [c for c in ticker_list if c in stk_price_df.columns]
    if ordered_cols:
        stk_price_df = stk_price_df[ordered_cols]

    # Determine common overlapping date window across all valid tickers
    valid_cols = [c for c in stk_price_df.columns if stk_price_df[c].dropna().shape[0] > 0]
    if valid_cols:
        first_valids = [stk_price_df[c].first_valid_index() for c in valid_cols]
        last_valids = [stk_price_df[c].last_valid_index() for c in valid_cols]
        common_start = max(first_valids)
        common_end = min(last_valids)
        if req_sdate is not None:
            common_start = max(common_start, req_sdate)
        if req_edate is not None:
            common_end = min(common_end, req_edate)

        min_sdate = common_start
        max_edate = common_end
        stk_price_df = stk_price_df.loc[min_sdate:max_edate].dropna(subset=valid_cols)
        if not stk_volume_df.empty:
            stk_volume_df = stk_volume_df.reindex(stk_price_df.index)

    global _LAST_VOLUME_DF
    _LAST_VOLUME_DF = stk_volume_df.copy()

    return stk_price_df, min_sdate, missing_stocks, max_edate


def ia_norm_price(ip_df):
    if isinstance(ip_df, tuple):
        ip_df = ip_df[0]
    if ip_df is None or not isinstance(ip_df, (pd.DataFrame, pd.Series)) or ip_df.empty or len(ip_df) == 0:
        return ip_df
    try:
        first_row = ip_df.iloc[0]
        if isinstance(first_row, (pd.Series, np.ndarray)):
            first_row = first_row.replace(0, np.nan)
        elif first_row == 0:
            first_row = np.nan
        norm_df = 100 * ip_df / first_row
        return norm_df
    except Exception:
        return ip_df


def ia_populate_cycle(ip_df, cycles):
    if ip_df is None or ip_df.empty:
        return ip_df

    ip_df = ip_df.copy()
    phase_arr = [0] * ip_df.shape[0]
    if cycles:
        for count in range(0, len(cycles)):
            ph = 0 if cycles[count][1] == "U" else 1
            try:
                s_idx = max(0, cycles[count][2])
                e_idx = min(ip_df.shape[0], cycles[count][3])
                for i in range(s_idx, e_idx):
                    phase_arr[i] = ph
            except Exception:
                pass

    ip_df['Phase'] = phase_arr
    return ip_df


def ia_go_table(rm_df, size, title, benchmark_spec=None):
    if rm_df is None or rm_df.empty:
        return f'<div style="padding: 2.5rem; text-align: center; color: #64748B; font-family: \'Plus Jakarta Sans\', sans-serif; font-size: 0.8125rem;"><i class="fas fa-table mb-2" style="font-size: 1.5rem; opacity: 0.5; display: block;"></i>{title} (No Data Available)</div>'

    cols = list(rm_df.columns)
    max_h = '460px' if size == 's' else ('650px' if size == 'm' else '500px')

    bench_cat = (benchmark_spec or {}).get("category") or rm_df.attrs.get("benchmark_category", "equity")
    full_corr1 = rm_df.attrs.get("full_corr1")
    full_corr2 = rm_df.attrs.get("full_corr2")
    corr_banner = ""
    if str(bench_cat).lower() in ("commodity", "fx") and (full_corr1 is not None or full_corr2 is not None):
        b_lbl = (benchmark_spec or {}).get("short_label") or rm_df.attrs.get("sname_mkt") or "Macro Benchmark"
        s1_lbl = rm_df.attrs.get("sname_stk") or "Primary"
        s2_lbl = rm_df.attrs.get("sname_stk2")
        parts = []
        if full_corr1 is not None:
            parts.append(f"{s1_lbl} vs {b_lbl}: <strong style=\"color:#38BDF8;\">{full_corr1:+.2f}</strong>")
        if full_corr2 is not None and s2_lbl:
            parts.append(f"{s2_lbl} vs {b_lbl}: <strong style=\"color:#10B981;\">{full_corr2:+.2f}</strong>")
        if parts:
            corr_banner = (
                '<div style="padding: 8px 14px; background: rgba(14, 140, 228, 0.12); '
                'border-bottom: 1px solid rgba(56, 169, 246, 0.25); font-family: \'Plus Jakarta Sans\', sans-serif; '
                'font-size: 0.78rem; color: #CBD5E1; display: flex; flex-wrap: wrap; gap: 14px; align-items: center;">'
                '<span style="color:#38BDF8; font-weight:700; text-transform:uppercase; font-size:0.7rem; letter-spacing:0.05em;">'
                'Full-Period Daily Return Correlation</span>'
                f'<span>{" &nbsp;|&nbsp; ".join(parts)}</span>'
                '</div>'
            )

    html = [
        f'<div class="ia-grid-scroll-wrap" style="max-height: {max_h}; overflow-y: auto; overflow-x: auto; -webkit-overflow-scrolling: touch; border-radius: 8px; border: 1px solid rgba(30, 41, 59, 0.7); background: #0D131F;">',
        corr_banner,
        '  <style>',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar { width: 8px; height: 8px; }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-track { background: #090D15; border-radius: 4px; }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-thumb { background: #1E293B; border-radius: 4px; border: 1px solid rgba(255, 255, 255, 0.08); }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-thumb:hover { background: #38BDF8; }',
        '    .ia-grid-tbl { width: 100%; border-collapse: separate; border-spacing: 0; font-family: "JetBrains Mono", monospace; font-size: 0.8125rem; margin: 0; }',
        '    .ia-grid-tbl th { position: sticky; top: 0; z-index: 10; background: #131B2B; color: #38A9F6; font-family: "Plus Jakarta Sans", sans-serif; font-weight: 700; font-size: 0.72rem; letter-spacing: 0.05em; text-transform: uppercase; padding: 11px 14px; text-align: center; border-bottom: 2px solid rgba(56, 169, 246, 0.4); border-right: 1px solid rgba(255, 255, 255, 0.08); white-space: nowrap; box-shadow: 0 2px 4px rgba(0,0,0,0.3); }',
        '    .ia-grid-tbl th:last-child { border-right: none; }',
        '    .ia-grid-tbl td { padding: 9px 14px; text-align: center; color: #F8FAFC; border-bottom: 1px solid rgba(255, 255, 255, 0.06); border-right: 1px solid rgba(255, 255, 255, 0.06); white-space: nowrap; }',
        '    .ia-grid-tbl td:last-child { border-right: none; }',
        '    .ia-grid-tbl tbody tr:hover td { background: rgba(56, 169, 246, 0.08); }',
        '    .ia-grid-tbl tr.ia-row-full-period td { background: rgba(14, 140, 228, 0.18) !important; font-weight: 700; color: #38BDF8 !important; border-top: 2px solid rgba(56, 169, 246, 0.5); border-bottom: none; position: sticky; bottom: 0; z-index: 5; }',
        '  </style>',
        '  <table class="ia-grid-tbl">',
        '    <thead>',
        '      <tr>'
    ]

    for col in cols:
        html.append(f'        <th>{col}</th>')
    html.append('      </tr>')
    html.append('    </thead>')
    html.append('    <tbody>')

    for idx, row in rm_df.iterrows():
        is_full = (str(row.get('Phase', '')).strip() == 'Full Period')
        row_cls = ' class="ia-row-full-period"' if is_full else ''
        html.append(f'      <tr{row_cls}>')
        for col in cols:
            val = row[col]
            if pd.isna(val):
                disp = "-"
                style = ""
            elif isinstance(val, (int, float, np.number)):
                if 'Return' in col:
                    color = '#34D399' if val > 0 else ('#F43F5E' if val < 0 else '#F8FAFC')
                    disp = f"{val:.1f}"
                    style = f' style="color: {color};"'
                elif 'beta' in col.lower():
                    disp = f"{val:.2f}"
                    style = ""
                else:
                    disp = f"{val:.2f}" if isinstance(val, float) else f"{val}"
                    style = ""
            else:
                disp = str(val)
                style = ""
            html.append(f'        <td{style}>{disp}</td>')
        html.append('      </tr>')

    html.append('    </tbody>')
    html.append('  </table>')
    html.append('</div>')
    return '\n'.join(html)


def ia_map_indian_fiscal_quarter(dt_val, is_period_end: bool = False) -> str:
    """
    Map a quarterly period-end or earnings announcement date to Indian Fiscal Quarters.
    Indian Fiscal Year runs Apr 1 -> Mar 31 (e.g. FY23 ends 31 Mar 2023):
      - Apr–Jun -> Q1 FY(year + 1)
      - Jul–Sep -> Q2 FY(year + 1)
      - Oct–Dec -> Q3 FY(year + 1)
      - Jan–Mar -> Q4 FY(year)

    yfinance `get_earnings_dates()` timestamps represent earnings announcement dates
    (~10 to 60 days after quarter close):
      - Jan–Mar announcement -> Oct–Dec quarter -> Q3 FY(year)
      - Apr–Jun announcement -> Jan–Mar quarter -> Q4 FY(year)
      - Jul–Sep announcement -> Apr–Jun quarter -> Q1 FY(year + 1)
      - Oct–Dec announcement -> Jul–Sep quarter -> Q2 FY(year + 1)

    If `is_period_end=True` or the date falls in the closing week of a quarter
    (last week of Mar/Jun/Sep/Dec), treat it directly as the period-end date.
    """
    ts = pd.to_datetime(dt_val)
    m = ts.month
    y = ts.year
    is_q_end_boundary = is_period_end or (m in (3, 6, 9, 12) and ts.day >= 25)
    if is_q_end_boundary:
        if 4 <= m <= 6:
            q_num, fy_end = 1, y + 1
        elif 7 <= m <= 9:
            q_num, fy_end = 2, y + 1
        elif 10 <= m <= 12:
            q_num, fy_end = 3, y + 1
        else:
            q_num, fy_end = 4, y
    else:
        if 1 <= m <= 3:
            q_num, fy_end = 3, y
        elif 4 <= m <= 6:
            q_num, fy_end = 4, y
        elif 7 <= m <= 9:
            q_num, fy_end = 1, y + 1
        else:
            q_num, fy_end = 2, y + 1
    return f"Q{q_num} FY{str(fy_end)[-2:]}"


def ia_get_earnings_data(ticker_symbol):
    """
    Retrieves quarterly earnings dates and Reported EPS using yfinance (15m cached),
    computes rolling 4-quarter TTM EPS, and returns (earnings_df, ttm_eps_series).
    """
    if not ticker_symbol:
        return pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float)

    ckey = f"ia_earn:{ticker_symbol}"
    cached = _safe_cache_get(ckey)
    if isinstance(cached, tuple) and len(cached) == 3 and cached[0] is not None and not cached[0].empty:
        return cached[0].copy(), cached[1].copy(), cached[2].copy()

    try:
        t = yf.Ticker(ticker_symbol)
        ed = t.get_earnings_dates(limit=100)
        try:
            if ed is not None and len(ed) >= 95:
                ed_prev = t.get_earnings_dates(limit=100, offset=100)
                if ed_prev is not None and not ed_prev.empty:
                    ed = pd.concat([ed, ed_prev])
        except Exception:
            pass
        if ed is None or ed.empty or 'Reported EPS' not in ed.columns:
            return pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float)

        # Normalize datetime index to tz-naive
        ed_clean = ed.copy()
        ed_clean.index = pd.to_datetime(ed_clean.index).normalize()
        try:
            ed_clean.index = ed_clean.index.tz_localize(None)
        except TypeError:
            pass

        # De-duplicate index if any
        ed_clean = ed_clean[~ed_clean.index.duplicated(keep='last')]

        # Extract Reported EPS
        rep_eps = ed_clean['Reported EPS'].dropna().sort_index(ascending=True)
        if rep_eps.empty:
            return pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float)

        # Compute rolling 4-quarter TTM EPS
        ttm_eps = rep_eps.rolling(window=4).sum().dropna()

        # Compute quarterly YoY growth in rolling 4-quarter TTM EPS (compared with 4 quarters prior)
        yoy_growth = (ttm_eps.pct_change(periods=4) * 100).dropna()

        # Build clean earnings dataframe sorted descending
        eps_records = []
        for dt_idx, val in rep_eps.sort_index(ascending=False).items():
            t_val = ttm_eps.get(dt_idx, np.nan)
            g_val = yoy_growth.get(dt_idx, np.nan)
            q_label = ia_map_indian_fiscal_quarter(dt_idx, is_period_end=False)
            eps_records.append({
                "Date": dt_idx,
                "Quarter": q_label,
                "Announcement Date": dt_idx.strftime("%d %b %Y"),
                "Reported EPS": val,
                "TTM EPS": t_val,
                "YoY Growth": g_val
            })

        eps_df = pd.DataFrame(eps_records)
        if not eps_df.empty:
            _safe_cache_set(ckey, (eps_df, ttm_eps, yoy_growth), timeout=900)
        return eps_df, ttm_eps, yoy_growth
    except Exception:
        return pd.DataFrame(), pd.Series(dtype=float), pd.Series(dtype=float)


def ia_calc_daily_pe(stock_series, ttm_eps, yoy_growth=None):
    """
    Forward-fills rolling 4-quarter TTM EPS onto the stock's daily price calendar,
    computes daily Trailing P/E = Price / TTM EPS, and calculates historical valuation benchmarks:
    median PE, +1 SD upper band, -1 SD lower band.
    Optionally computes daily Trailing TTM PEG = daily PE / YoY EPS Growth Rate.
    """
    if stock_series is None or stock_series.empty or ttm_eps is None or ttm_eps.empty:
        return None

    try:
        # Normalize stock index
        stk_clean = stock_series.copy()
        stk_clean.index = pd.to_datetime(stk_clean.index).normalize()
        try:
            stk_clean.index = stk_clean.index.tz_localize(None)
        except TypeError:
            pass

        # Normalize ttm_eps index
        ttm_clean = ttm_eps.copy()
        ttm_clean.index = pd.to_datetime(ttm_clean.index).normalize()
        try:
            ttm_clean.index = ttm_clean.index.tz_localize(None)
        except TypeError:
            pass
        ttm_clean = ttm_clean[~ttm_clean.index.duplicated(keep='last')]

        # Reindex, forward-fill, and backward-fill for earliest periods onto stock calendar
        daily_ttm_eps = ttm_clean.reindex(stk_clean.index, method='ffill').bfill()
        daily_pe = (stk_clean / daily_ttm_eps.replace(0, np.nan)).dropna()

        if daily_pe.empty:
            return None

        # Valuation corridor statistics
        med_pe = float(daily_pe.median())
        sd_pe = float(daily_pe.std()) if len(daily_pe) > 1 else 0.0
        up_pe = med_pe + sd_pe
        lo_pe = max(0.0, med_pe - sd_pe)

        res = {
            "daily_pe": daily_pe,
            "median_pe": med_pe,
            "std_pe": sd_pe,
            "upper_pe": up_pe,
            "lower_pe": lo_pe
        }

        # Daily Trailing TTM PEG = daily PE / YoY EPS Growth Rate (%)
        if yoy_growth is not None and not yoy_growth.empty:
            growth_clean = yoy_growth.copy()
            growth_clean.index = pd.to_datetime(growth_clean.index).normalize()
            try:
                growth_clean.index = growth_clean.index.tz_localize(None)
            except TypeError:
                pass
            growth_clean = growth_clean[~growth_clean.index.duplicated(keep='last')]
            daily_growth = growth_clean.reindex(stk_clean.index, method='ffill').bfill()

            daily_peg = daily_pe / daily_growth.replace(0, np.nan)
            daily_peg_plot = daily_peg.copy()
            # Mask out non-positive growth for clean visualization
            daily_peg_plot[daily_growth <= 0] = np.nan
            daily_peg_plot = daily_peg_plot.clip(lower=0, upper=15)

            # Historical Median TTM PEG on positive growth data
            valid_peg = daily_peg[daily_growth > 0].dropna()
            med_peg = float(valid_peg.median()) if not valid_peg.empty else None

            res["daily_growth"] = daily_growth
            res["daily_peg"] = daily_peg
            res["daily_peg_plot"] = daily_peg_plot
            res["median_peg"] = med_peg

        return res
    except Exception:
        return None


def ia_go_eps_table(eps_df, stock_series, ticker_symbol):
    """
    Renders the Quarterly & Trailing (TTM) EPS Ledger in a scrollable, sticky-header table.
    Shows: Fiscal Quarter, Announcement Date, Reported Qtr EPS, Rolling 4Q TTM EPS, YoY TTM Growth (%), Stock Price on Date, Trailing P/E, TTM PEG.
    """
    sname = short_name(ticker_symbol)
    if eps_df is None or eps_df.empty:
        return f'<div style="padding: 2.5rem; text-align: center; color: #64748B; font-family: \'Plus Jakarta Sans\', sans-serif; font-size: 0.8125rem;"><i class="fas fa-file-invoice-dollar mb-2" style="font-size: 1.5rem; opacity: 0.5; display: block;"></i>Quarterly & TTM EPS Ledger for {sname} (No Data Available)</div>'

    # Align stock price to announcement date
    stk_lookup = stock_series.copy() if stock_series is not None and not stock_series.empty else pd.Series(dtype=float)
    if not stk_lookup.empty:
        stk_lookup.index = pd.to_datetime(stk_lookup.index).normalize()
        try:
            stk_lookup.index = stk_lookup.index.tz_localize(None)
        except TypeError:
            pass

    html = [
        '<div class="ia-grid-scroll-wrap" style="max-height: 460px; overflow-y: auto; overflow-x: auto; -webkit-overflow-scrolling: touch; border-radius: 8px; border: 1px solid rgba(30, 41, 59, 0.7); background: #0D131F;">',
        '  <style>',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar { width: 8px; height: 8px; }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-track { background: #090D15; border-radius: 4px; }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-thumb { background: #1E293B; border-radius: 4px; border: 1px solid rgba(255, 255, 255, 0.08); }',
        '    .ia-grid-scroll-wrap::-webkit-scrollbar-thumb:hover { background: #38BDF8; }',
        '    .ia-eps-tbl { width: 100%; border-collapse: separate; border-spacing: 0; font-family: "JetBrains Mono", monospace; font-size: 0.8125rem; margin: 0; }',
        '    .ia-eps-tbl th { position: sticky; top: 0; z-index: 10; background: #131B2B; color: #38A9F6; font-family: "Plus Jakarta Sans", sans-serif; font-weight: 700; font-size: 0.72rem; letter-spacing: 0.05em; text-transform: uppercase; padding: 11px 14px; text-align: center; border-bottom: 2px solid rgba(56, 169, 246, 0.4); border-right: 1px solid rgba(255, 255, 255, 0.08); white-space: nowrap; box-shadow: 0 2px 4px rgba(0,0,0,0.3); }',
        '    .ia-eps-tbl th:last-child { border-right: none; }',
        '    .ia-eps-tbl td { padding: 9px 14px; text-align: center; color: #F8FAFC; border-bottom: 1px solid rgba(255, 255, 255, 0.06); border-right: 1px solid rgba(255, 255, 255, 0.06); white-space: nowrap; }',
        '    .ia-eps-tbl td:last-child { border-right: none; }',
        '    .ia-eps-tbl tbody tr:hover td { background: rgba(56, 169, 246, 0.08); }',
        '  </style>',
        '  <table class="ia-eps-tbl">',
        '    <thead>',
        '      <tr>',
        '        <th>Fiscal Quarter</th>',
        '        <th>Announcement Date</th>',
        f'        <th>{sname} Qtr EPS</th>',
        f'        <th>Rolling 4Q TTM EPS</th>',
        '        <th>YoY TTM Growth</th>',
        f'        <th>{sname} Price</th>',
        '        <th>Trailing P/E</th>',
        '        <th>TTM PEG</th>',
        '      </tr>',
        '    </thead>',
        '    <tbody>'
    ]

    for _, row in eps_df.iterrows():
        dt_val = row['Date']
        qtr_str = row['Quarter']
        ann_date = row['Announcement Date']
        rep_eps = row['Reported EPS']
        ttm_val = row['TTM EPS']
        g_val = row.get('YoY Growth', np.nan)

        # Price on date
        p_val = np.nan
        if not stk_lookup.empty:
            p_val = stk_lookup.asof(dt_val)

        p_str = f"₹{p_val:.2f}" if pd.notna(p_val) else "-"
        rep_str = f"₹{rep_eps:.2f}" if pd.notna(rep_eps) else "-"
        ttm_str = f"₹{ttm_val:.2f}" if pd.notna(ttm_val) else "-"

        if pd.notna(g_val):
            g_prefix = "+" if g_val > 0 else ""
            g_color = "#34D399" if g_val >= 0 else "#EF4444"
            g_str = f"{g_prefix}{g_val:.1f}%"
        else:
            g_color = "#94A3B8"
            g_str = "-"

        if pd.notna(p_val) and pd.notna(ttm_val) and ttm_val > 0:
            pe_calc = p_val / ttm_val
            pe_str = f"{pe_calc:.1f}x"
        else:
            pe_calc = np.nan
            pe_str = "-"

        if pd.notna(pe_calc) and pd.notna(g_val) and g_val > 0:
            peg_calc = pe_calc / g_val
            peg_str = f"{peg_calc:.2f}x"
            peg_style = ' style="color: #2DD4BF; font-weight: 700;"'
        else:
            peg_str = "-"
            peg_style = ""

        html.append('      <tr>')
        html.append(f'        <td style="color: #38BDF8; font-weight: 700;">{qtr_str}</td>')
        html.append(f'        <td>{ann_date}</td>')
        html.append(f'        <td style="color: #34D399; font-weight: 600;">{rep_str}</td>')
        html.append(f'        <td style="color: #FACC15; font-weight: 700;">{ttm_str}</td>')
        html.append(f'        <td style="color: {g_color}; font-weight: 700;">{g_str}</td>')
        html.append(f'        <td>{p_str}</td>')
        html.append(f'        <td style="color: #C084FC; font-weight: 700;">{pe_str}</td>')
        html.append(f'        <td{peg_style}>{peg_str}</td>')
        html.append('      </tr>')

    html.append('    </tbody>')
    html.append('  </table>')
    html.append('</div>')
    return '\n'.join(html)


def ia_go_ttm_eps_chart(eps_df, ticker_symbol, sdate=None, edate=None):
    """
    Renders the Trailing (TTM) & Absolute Quarterly EPS Trajectory chart.
    Features:
    - Chronological quarterly order from left (oldest) to right (latest).
    - Rolling 4Q TTM EPS as Histogram (Bars) + Continuous Trendline with markers.
    - Absolute Quarterly Reported EPS as Time Series (Bars + Line).
    - Historical Median TTM EPS Benchmark reference line.
    - Interactive 1-click View Mode buttons:
        1. 'Both (TTM & Quarterly)' - full comparative view
        2. 'TTM EPS (Histogram & Trend)' - focused on rolling annual earnings
        3. 'Absolute Quarterly EPS' - focused on quarterly seasonal earnings
    """
    sname = short_name(ticker_symbol)
    if eps_df is None or eps_df.empty or 'TTM EPS' not in eps_df.columns:
        fig = go.Figure()
        fig.update_layout(
            title=dict(
                text=f"Quarterly & Trailing (TTM) EPS Trajectory ({sname}) - No Data Available",
                font=dict(color="#94A3B8", size=13, family="Plus Jakarta Sans"),
                x=0.01,
                y=0.98
            ),
            paper_bgcolor="#0D131F",
            plot_bgcolor="#0D131F"
        )
        return plot(fig, output_type='div', include_plotlyjs=False)

    q_df = eps_df.sort_values('Date', ascending=True).dropna(subset=['Reported EPS']).copy()
    if sdate:
        try:
            s_dt = pd.to_datetime(sdate).normalize()
            filtered_df = q_df[q_df['Date'] >= s_dt]
            if not filtered_df.empty:
                q_df = filtered_df
        except Exception:
            pass
    if edate:
        try:
            e_dt = pd.to_datetime(edate).normalize()
            filtered_df = q_df[q_df['Date'] <= e_dt]
            if not filtered_df.empty:
                q_df = filtered_df
        except Exception:
            pass

    if q_df.empty:
        q_df = eps_df.sort_values('Date', ascending=True).dropna(subset=['Reported EPS']).tail(16).copy()

    med_ttm = float(q_df['TTM EPS'].dropna().median()) if not q_df['TTM EPS'].dropna().empty else None

    # Customdata: [Quarter, Announcement Date, YoY Growth]
    growth_strs = [f"{g:+.1f}%" if pd.notna(g) else "-" for g in q_df.get('YoY Growth', [np.nan]*len(q_df))]
    cdata = np.stack((q_df['Quarter'], q_df['Announcement Date'], growth_strs), axis=-1)

    fig = go.Figure()

    # Trace 0: Rolling 4Q TTM EPS Histogram (Bars)
    fig.add_trace(go.Bar(
        x=q_df['Date'],
        y=q_df['TTM EPS'],
        name="Rolling 4Q TTM EPS",
        marker=dict(
            color='rgba(16, 185, 129, 0.75)',
            line=dict(color='#10B981', width=1.5)
        ),
        customdata=cdata,
        hovertemplate="%{fullData.name}: ₹%{y:.2f} (%{customdata[2]} YoY)<extra></extra>"
    ))

    # Trace 1: Rolling 4Q TTM EPS Trendline
    fig.add_trace(go.Scatter(
        x=q_df['Date'],
        y=q_df['TTM EPS'],
        mode='lines+markers',
        name="TTM EPS Trend",
        line=dict(color='#34D399', width=2.5, shape='spline'),
        marker=dict(size=6, color='#F8FAFC', line=dict(color='#059669', width=1.5)),
        customdata=cdata,
        hovertemplate="%{fullData.name}: ₹%{y:.2f}<extra></extra>"
    ))

    # Trace 2: Quarterly Reported EPS Bars
    fig.add_trace(go.Bar(
        x=q_df['Date'],
        y=q_df['Reported EPS'],
        name="Quarterly Reported EPS",
        marker=dict(
            color='rgba(56, 189, 248, 0.7)',
            line=dict(color='#38BDF8', width=1.5)
        ),
        customdata=cdata,
        hovertemplate="%{fullData.name}: ₹%{y:.2f}<extra></extra>"
    ))

    # Trace 3: Quarterly Reported EPS Trendline
    fig.add_trace(go.Scatter(
        x=q_df['Date'],
        y=q_df['Reported EPS'],
        mode='lines+markers',
        name="Quarterly EPS Trend",
        line=dict(color='#38BDF8', width=2, dash='dot', shape='spline'),
        marker=dict(size=5, color='#38BDF8'),
        customdata=cdata,
        hovertemplate="%{fullData.name}: ₹%{y:.2f}<extra></extra>"
    ))

    # Trace 4: Historical Median Benchmark Line
    if med_ttm is not None:
        fig.add_trace(go.Scatter(
            x=q_df['Date'],
            y=[med_ttm] * len(q_df),
            mode='lines',
            line=dict(color='#FACC15', width=1.5, dash='dash'),
            name=f"Historical Median (₹{med_ttm:.2f})",
            hovertemplate="%{fullData.name}: ₹%{y:.2f}<extra></extra>"
        ))

    fig.update_layout(
        paper_bgcolor="#0D131F",
        plot_bgcolor="#0D131F",
        font=dict(family="JetBrains Mono, monospace", color="#94A3B8", size=10),
        xaxis=dict(
            tickmode='array',
            tickvals=q_df['Date'],
            ticktext=q_df['Quarter'],
            tickangle=-30,
            showgrid=True,
            gridcolor="rgba(255, 255, 255, 0.05)",
            tickfont=dict(color="#94A3B8", size=9),
            rangeslider=dict(visible=False)
        ),
        yaxis=dict(
            title=dict(text="EPS (₹)", font=dict(color="#F8FAFC", size=10)),
            showgrid=True,
            gridcolor="rgba(255, 255, 255, 0.05)",
            tickfont=dict(color="#94A3B8", size=9),
            tickprefix="₹"
        ),
        barmode='group',
        bargap=0.3,
        bargroupgap=0.1,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0.01,
            font=dict(color="#F8FAFC", size=9),
            bgcolor="rgba(13, 19, 31, 0.7)"
        ),
        hoverlabel=dict(
            bgcolor="rgba(15, 23, 42, 0.78)",
            bordercolor="rgba(148, 163, 184, 0.3)",
            font=dict(size=11, color="#e2e8f0", family="Plus Jakarta Sans, sans-serif")
        ),
        hovermode="x unified",
        margin=dict(l=55, r=25, t=35, b=35),
        height=380
    )

    return plot(fig, output_type='div', include_plotlyjs=False)


def ia_go_norm_ttm_eps_chart(eps_df, ticker_symbol, sdate=None, edate=None, eps_df2=None, ticker_symbol2=None, norm_prices_df=None):
    """
    Renders Normalized (Base 100) Cumulative Trajectory:
    1. EPS Base: Normalized Cumulative TTM EPS for Primary & Secondary Securities.
    2. Price Relative Value: Stock 1 vs Benchmark, Stock 2 vs Benchmark, and Stock 1 vs Stock 2 (Base 100).
    Allows direct visual comparison between earnings expansion and market price outperformance.
    """
    sname1 = short_name(ticker_symbol)
    has_dual = (eps_df2 is not None and not eps_df2.empty and ticker_symbol2 and str(ticker_symbol2).upper() != "NA")
    sname2 = short_name(ticker_symbol2) if has_dual else None

    if eps_df is None or eps_df.empty or 'TTM EPS' not in eps_df.columns:
        fig = go.Figure()
        fig.update_layout(
            title=f"Normalized TTM EPS & Relative Value Comparison ({sname1}) - No Data Available",
            paper_bgcolor="#0D131F",
            plot_bgcolor="#0D131F",
            font=dict(color="#94A3B8")
        )
        return plot(fig, output_type='div', include_plotlyjs=False)

    def _prepare_ttm_df(df, s_date, e_date):
        q = df.dropna(subset=['TTM EPS']).sort_values('Date', ascending=True).copy()
        q = q[q['TTM EPS'] > 0]
        if s_date:
            try:
                s_dt = pd.to_datetime(s_date).normalize()
                filtered = q[q['Date'] >= s_dt]
                if not filtered.empty:
                    q = filtered
            except Exception:
                pass
        if e_date:
            try:
                e_dt = pd.to_datetime(e_date).normalize()
                filtered = q[q['Date'] <= e_dt]
                if not filtered.empty:
                    q = filtered
            except Exception:
                pass
        return q

    q_df1 = _prepare_ttm_df(eps_df, sdate, edate)
    if q_df1.empty:
        fig = go.Figure()
        fig.update_layout(
            title=f"Normalized TTM EPS & Relative Value Comparison ({sname1}) - No Data in Range",
            paper_bgcolor="#0D131F",
            plot_bgcolor="#0D131F",
            font=dict(color="#94A3B8")
        )
        return plot(fig, output_type='div', include_plotlyjs=False)

    q_df2 = _prepare_ttm_df(eps_df2, sdate, edate) if has_dual else pd.DataFrame()
    if has_dual and q_df2.empty:
        has_dual = False

    # Calculate Base 100 for Primary Security EPS
    base_ttm1 = float(q_df1['TTM EPS'].iloc[0])
    latest_ttm1 = float(q_df1['TTM EPS'].iloc[-1])
    q_df1['Norm_TTM_EPS'] = 100.0 * q_df1['TTM EPS'] / base_ttm1
    cum_pct1 = ((latest_ttm1 / base_ttm1) - 1.0) * 100.0
    days1 = (q_df1['Date'].iloc[-1] - q_df1['Date'].iloc[0]).days
    yrs1 = max(0.1, days1 / 365.25)
    cagr1 = ((latest_ttm1 / base_ttm1) ** (1.0 / yrs1) - 1.0) * 100.0 if yrs1 >= 0.5 and base_ttm1 > 0 else None

    # Calculate Base 100 for Secondary Security EPS (if present)
    base_ttm2 = None
    latest_ttm2 = None
    cum_pct2 = None
    cagr2 = None
    if has_dual:
        base_ttm2 = float(q_df2['TTM EPS'].iloc[0])
        latest_ttm2 = float(q_df2['TTM EPS'].iloc[-1])
        q_df2['Norm_TTM_EPS'] = 100.0 * q_df2['TTM EPS'] / base_ttm2
        cum_pct2 = ((latest_ttm2 / base_ttm2) - 1.0) * 100.0
        days2 = (q_df2['Date'].iloc[-1] - q_df2['Date'].iloc[0]).days
        yrs2 = max(0.1, days2 / 365.25)
        cagr2 = ((latest_ttm2 / base_ttm2) ** (1.0 / yrs2) - 1.0) * 100.0 if yrs2 >= 0.5 and base_ttm2 > 0 else None

    # Calculate Price Relative Value Series (Base 100)
    has_prices = (norm_prices_df is not None and not norm_prices_df.empty and len(norm_prices_df.columns) >= 2)
    rel_val1 = None
    rel_val2 = None
    rel_val_pair = None
    bench_name = "Benchmark"
    if has_prices:
        mkt_c = norm_prices_df.columns[0]
        stk1_c = norm_prices_df.columns[1]
        stk2_c = norm_prices_df.columns[2] if (len(norm_prices_df.columns) >= 3 and norm_prices_df.columns[2] != 'Phase') else None
        bench_name = short_name(mkt_c)

        s1_series = norm_prices_df[stk1_c].dropna()
        mkt_series = norm_prices_df[mkt_c].dropna()
        c_idx1 = s1_series.index.intersection(mkt_series.index)
        if not c_idx1.empty:
            rel_val1 = (s1_series.loc[c_idx1] / mkt_series.loc[c_idx1].replace(0, np.nan)) * 100.0
            rel_val1 = rel_val1.dropna()

        if stk2_c and stk2_c in norm_prices_df.columns:
            s2_series = norm_prices_df[stk2_c].dropna()
            c_idx2 = s2_series.index.intersection(mkt_series.index)
            if not c_idx2.empty:
                rel_val2 = (s2_series.loc[c_idx2] / mkt_series.loc[c_idx2].replace(0, np.nan)) * 100.0
                rel_val2 = rel_val2.dropna()

            c_idx_p = s1_series.index.intersection(s2_series.index)
            if not c_idx_p.empty:
                rel_val_pair = (s1_series.loc[c_idx_p] / s2_series.loc[c_idx_p].replace(0, np.nan)) * 100.0
                rel_val_pair = rel_val_pair.dropna()

    # Generate Top Executive Stat Cards
    cagr1_str = f"{cagr1:+.1f}% p.a." if cagr1 is not None else "N/A"
    cagr2_str = f"{cagr2:+.1f}% p.a." if cagr2 is not None else "N/A"
    q_start1 = q_df1['Quarter'].iloc[0] if 'Quarter' in q_df1.columns else ""
    q_end1 = q_df1['Quarter'].iloc[-1] if 'Quarter' in q_df1.columns else ""

    cards_html = []
    # Row 1: EPS Fundamental Base Cards
    cards_html.append('<div style="display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; padding: 12px 14px; background: rgba(13, 19, 31, 0.4); border-radius: 8px;">')

    # Card 1: Primary Security EPS
    cards_html.append(f'''
      <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(250, 204, 21, 0.25); border-left: 4px solid #FACC15; border-radius: 8px; padding: 10px 14px;">
        <div style="display: flex; justify-content: space-between; align-items: baseline;">
          <span style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">[{sname1}] TTM EPS Growth</span>
          <span style="font-size: 0.7rem; color: #64748B;">{q_start1} → {q_end1}</span>
        </div>
        <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
          <span style="font-size: 1.25rem; font-weight: 800; color: {'#34D399' if cum_pct1 >= 0 else '#F87171'}; font-family: 'JetBrains Mono', monospace;">{cum_pct1:+.1f}%</span>
          <span style="font-size: 0.75rem; color: #FACC15; font-weight: 600; font-family: 'JetBrains Mono', monospace;">CAGR: {cagr1_str}</span>
        </div>
        <div style="font-size: 0.72rem; color: #94A3B8;">Base: <b>₹{base_ttm1:.2f}</b> → Latest: <b>₹{latest_ttm1:.2f}</b></div>
      </div>
    ''')

    # Card 2: Secondary Security EPS (if dual)
    mult1 = latest_ttm1 / base_ttm1
    mult2 = (latest_ttm2 / base_ttm2) if (has_dual and base_ttm2 and base_ttm2 > 0) else 1.0
    if has_dual:
        q_start2 = q_df2['Quarter'].iloc[0] if 'Quarter' in q_df2.columns else ""
        q_end2 = q_df2['Quarter'].iloc[-1] if 'Quarter' in q_df2.columns else ""
        cards_html.append(f'''
          <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(52, 211, 153, 0.25); border-left: 4px solid #34D399; border-radius: 8px; padding: 10px 14px;">
            <div style="display: flex; justify-content: space-between; align-items: baseline;">
              <span style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">[{sname2}] TTM EPS Expansion</span>
              <span style="font-size: 0.7rem; color: #64748B;">{q_start2} → {q_end2}</span>
            </div>
            <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
              <span style="font-size: 1.25rem; font-weight: 800; color: {'#34D399' if cum_pct2 >= 0 else '#F87171'}; font-family: 'JetBrains Mono', monospace;">{cum_pct2:+.1f}%</span>
              <span style="font-size: 0.75rem; color: #34D399; font-weight: 600; font-family: 'JetBrains Mono', monospace;">CAGR: {cagr2_str}</span>
            </div>
            <div style="font-size: 0.72rem; color: #94A3B8;">Base: <b>₹{base_ttm2:.2f}</b> → Latest: <b>₹{latest_ttm2:.2f}</b></div>
          </div>
        ''')

        # Card 3: Relative EPS Multiple
        rel_diff = ((mult1 / mult2) - 1.0) * 100.0 if mult2 > 0 else 0.0
        lead_name = sname1 if rel_diff >= 0 else sname2
        lead_color = "#FACC15" if rel_diff >= 0 else "#34D399"
        cards_html.append(f'''
          <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(167, 139, 250, 0.25); border-left: 4px solid #A78BFA; border-radius: 8px; padding: 10px 14px;">
            <div style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Relative EPS Outperformance</div>
            <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
              <span style="font-size: 1.25rem; font-weight: 800; color: {lead_color}; font-family: 'JetBrains Mono', monospace;">{abs(rel_diff):.1f}%</span>
              <span style="font-size: 0.75rem; color: #A78BFA; font-weight: 600;">{lead_name} leading</span>
            </div>
            <div style="font-size: 0.72rem; color: #94A3B8;">Expansion multiple: <b>{mult1:.2f}x</b> vs <b>{mult2:.2f}x</b></div>
          </div>
        ''')

    cards_html.append('</div>')

    # Row 2: Price Relative Value Cards (when price data available)
    if has_prices and rel_val1 is not None and not rel_val1.empty:
        cards_html.append('<div style="display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; padding: 12px 14px; background: rgba(13, 19, 31, 0.4); border-radius: 8px;">')

        # RelVal Card 1: Stock 1 vs Benchmark
        latest_rv1 = float(rel_val1.iloc[-1])
        rv1_chg = latest_rv1 - 100.0
        cards_html.append(f'''
          <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(56, 189, 248, 0.25); border-left: 4px solid #38BDF8; border-radius: 8px; padding: 10px 14px;">
            <div style="display: flex; justify-content: space-between; align-items: baseline;">
              <span style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">[{sname1}] vs Benchmark (RelVal)</span>
              <span style="font-size: 0.7rem; color: #38BDF8; font-weight: 700;">Base 100</span>
            </div>
            <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
              <span style="font-size: 1.25rem; font-weight: 800; color: {'#34D399' if rv1_chg >= 0 else '#F87171'}; font-family: 'JetBrains Mono', monospace;">{latest_rv1:.1f}</span>
              <span style="font-size: 0.75rem; color: {'#34D399' if rv1_chg >= 0 else '#F87171'}; font-weight: 600; font-family: 'JetBrains Mono', monospace;">({rv1_chg:+.1f}%)</span>
            </div>
            <div style="font-size: 0.72rem; color: #94A3B8;">Price Outperformance: <b>{latest_rv1/100.0:.2f}x</b> vs {bench_name}</div>
          </div>
        ''')

        # RelVal Card 2: Stock 2 vs Benchmark (if dual)
        if has_dual and rel_val2 is not None and not rel_val2.empty:
            latest_rv2 = float(rel_val2.iloc[-1])
            rv2_chg = latest_rv2 - 100.0
            cards_html.append(f'''
              <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(167, 139, 250, 0.25); border-left: 4px solid #A78BFA; border-radius: 8px; padding: 10px 14px;">
                <div style="display: flex; justify-content: space-between; align-items: baseline;">
                  <span style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">[{sname2}] vs Benchmark (RelVal)</span>
                  <span style="font-size: 0.7rem; color: #A78BFA; font-weight: 700;">Base 100</span>
                </div>
                <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
                  <span style="font-size: 1.25rem; font-weight: 800; color: {'#34D399' if rv2_chg >= 0 else '#F87171'}; font-family: 'JetBrains Mono', monospace;">{latest_rv2:.1f}</span>
                  <span style="font-size: 0.75rem; color: {'#34D399' if rv2_chg >= 0 else '#F87171'}; font-weight: 600; font-family: 'JetBrains Mono', monospace;">({rv2_chg:+.1f}%)</span>
                </div>
                <div style="font-size: 0.72rem; color: #94A3B8;">Price Outperformance: <b>{latest_rv2/100.0:.2f}x</b> vs {bench_name}</div>
              </div>
            ''')

        # RelVal Card 3: Stock 1 vs Stock 2 (if dual)
        if has_dual and rel_val_pair is not None and not rel_val_pair.empty:
            latest_rv_p = float(rel_val_pair.iloc[-1])
            rv_p_chg = latest_rv_p - 100.0
            pair_lead = sname1 if latest_rv_p >= 100.0 else sname2
            pair_lead_col = "#38BDF8" if latest_rv_p >= 100.0 else "#A78BFA"
            eps_ratio = (mult1 / mult2) if mult2 > 0 else 1.0
            cards_html.append(f'''
              <div style="flex: 1; min-width: 220px; background: #0B111E; border: 1px solid rgba(251, 113, 133, 0.25); border-left: 4px solid #FB7185; border-radius: 8px; padding: 10px 14px;">
                <div style="display: flex; justify-content: space-between; align-items: baseline;">
                  <span style="font-size: 0.72rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Pair RelVal [{sname1} vs {sname2}]</span>
                  <span style="font-size: 0.7rem; color: {pair_lead_col}; font-weight: 700;">{pair_lead} leading</span>
                </div>
                <div style="display: flex; align-items: baseline; gap: 8px; margin: 3px 0;">
                  <span style="font-size: 1.25rem; font-weight: 800; color: #FB7185; font-family: 'JetBrains Mono', monospace;">{latest_rv_p:.1f}</span>
                  <span style="font-size: 0.75rem; color: #FB7185; font-weight: 600; font-family: 'JetBrains Mono', monospace;">({rv_p_chg:+.1f}%)</span>
                </div>
                <div style="font-size: 0.72rem; color: #94A3B8;">Price Ratio: <b>{latest_rv_p/100.0:.2f}x</b> (vs EPS Multiple: <b>{eps_ratio:.2f}x</b>)</div>
              </div>
            ''')

        cards_html.append('</div>')

    # Build Plotly Figure
    fig = go.Figure()

    # Determine date span for Base 100 line
    all_dates = list(q_df1['Date'])
    if has_dual:
        all_dates.extend(list(q_df2['Date']))
    if has_prices and not norm_prices_df.empty:
        all_dates.extend(list(norm_prices_df.index))
    all_dates = sorted(all_dates)
    min_dt = all_dates[0]
    max_dt = all_dates[-1]

    # Baseline: 100
    fig.add_trace(go.Scatter(
        x=[min_dt, max_dt],
        y=[100, 100],
        mode='lines',
        line=dict(color="rgba(148, 163, 184, 0.45)", width=1.5, dash="dash"),
        name="Base 100 (Inception)",
        hoverinfo="skip"
    ))

    # Trace 1: Primary Security EPS Base
    cdata1 = []
    for _, row in q_df1.iterrows():
        qtr = str(row.get('Quarter', ''))
        ann = str(row.get('Announcement Date', ''))
        act = float(row.get('TTM EPS', 0.0))
        chg = ((act / base_ttm1) - 1.0) * 100.0
        cdata1.append([act, chg, qtr, ann])

    fig.add_trace(go.Scatter(
        x=q_df1['Date'],
        y=q_df1['Norm_TTM_EPS'],
        mode='lines+markers',
        line=dict(color="#FACC15", width=2.8, shape="spline"),
        marker=dict(size=7, color="#FACC15", symbol="circle", line=dict(width=1.5, color="#FFFFFF")),
        name=f"[{sname1}] Normalized TTM EPS" if has_dual else f"{sname1} Normalized TTM EPS",
        customdata=np.array(cdata1),
        hovertemplate="%{fullData.name}: %{y:.1f} (₹%{customdata[0]:.2f} | %{customdata[1]:+.1f}%)<extra></extra>"
    ))

    # Trace 2: Secondary Security EPS Base (if dual)
    if has_dual:
        cdata2 = []
        for _, row in q_df2.iterrows():
            qtr = str(row.get('Quarter', ''))
            ann = str(row.get('Announcement Date', ''))
            act = float(row.get('TTM EPS', 0.0))
            chg = ((act / base_ttm2) - 1.0) * 100.0
            cdata2.append([act, chg, qtr, ann])

        fig.add_trace(go.Scatter(
            x=q_df2['Date'],
            y=q_df2['Norm_TTM_EPS'],
            mode='lines+markers',
            line=dict(color="#34D399", width=2.8, shape="spline"),
            marker=dict(size=7, color="#34D399", symbol="circle", line=dict(width=1.5, color="#FFFFFF")),
            name=f"[{sname2}] Normalized TTM EPS",
            customdata=np.array(cdata2),
            hovertemplate="%{fullData.name}: %{y:.1f} (₹%{customdata[0]:.2f} | %{customdata[1]:+.1f}%)<extra></extra>"
        ))

    # Trace 3: Relative Value Stock 1 vs Benchmark
    if rel_val1 is not None and not rel_val1.empty:
        rv1_cdata = np.array([[v - 100.0] for v in rel_val1.values])
        fig.add_trace(go.Scatter(
            x=rel_val1.index,
            y=rel_val1.values,
            mode='lines',
            line=dict(color="#38BDF8", width=2.0),
            name=f"RelVal: [{sname1}] vs Benchmark",
            customdata=rv1_cdata,
            hovertemplate="%{fullData.name}: %{y:.1f} (%{customdata[0]:+.1f}%)<extra></extra>"
        ))

    # Trace 4: Relative Value Stock 2 vs Benchmark (if dual)
    if has_dual and rel_val2 is not None and not rel_val2.empty:
        rv2_cdata = np.array([[v - 100.0] for v in rel_val2.values])
        fig.add_trace(go.Scatter(
            x=rel_val2.index,
            y=rel_val2.values,
            mode='lines',
            line=dict(color="#A78BFA", width=2.0),
            name=f"RelVal: [{sname2}] vs Benchmark",
            customdata=rv2_cdata,
            hovertemplate="%{fullData.name}: %{y:.1f} (%{customdata[0]:+.1f}%)<extra></extra>"
        ))

    # Trace 5: Relative Value Stock 1 vs Stock 2 (if dual)
    if has_dual and rel_val_pair is not None and not rel_val_pair.empty:
        rv_pair_cdata = np.array([[v / 100.0, v - 100.0] for v in rel_val_pair.values])
        fig.add_trace(go.Scatter(
            x=rel_val_pair.index,
            y=rel_val_pair.values,
            mode='lines',
            line=dict(color="#FB7185", width=2.2, dash="solid"),
            name=f"RelVal: [{sname1}] vs [{sname2}]",
            customdata=rv_pair_cdata,
            hovertemplate="Pair RelVal: %{y:.1f} (%{customdata[0]:.2f}x | %{customdata[1]:+.1f}%)<extra></extra>"
        ))

    fig.update_layout(
        autosize=True,
        height=480,
        paper_bgcolor="#0D131F",
        plot_bgcolor="#090D15",
        font=dict(color="#F8FAFC", family="Plus Jakarta Sans, sans-serif"),
        margin=dict(l=55, r=25, t=35, b=45),
        hoverlabel=dict(
            bgcolor="rgba(15, 23, 42, 0.78)",
            bordercolor="rgba(148, 163, 184, 0.3)",
            font=dict(size=11, color="#e2e8f0", family="Plus Jakarta Sans, sans-serif")
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0.01,
            bgcolor="rgba(13, 19, 31, 0.85)",
            bordercolor="rgba(255, 255, 255, 0.12)",
            borderwidth=1,
            font=dict(size=10.5, family="Plus Jakarta Sans, sans-serif")
        ),
        xaxis=dict(
            showgrid=True,
            gridcolor="rgba(30, 41, 59, 0.7)",
            zerolinecolor="#1E293B",
            linecolor="#334155",
            tickfont=dict(color="#94A3B8", size=10, family="JetBrains Mono, monospace")
        ),
        yaxis=dict(
            title=dict(text="Normalized Value & EPS Base (Base 100)", font=dict(color="#94A3B8", size=11, family="Plus Jakarta Sans, sans-serif")),
            showgrid=True,
            gridcolor="rgba(30, 41, 59, 0.7)",
            zerolinecolor="#1E293B",
            linecolor="#334155",
            rangemode="tozero",
            tickfont=dict(color="#94A3B8", size=10, family="JetBrains Mono, monospace")
        ),
        hovermode="x unified"
    )

    plot_html = plot(fig, output_type='div', include_plotlyjs=False)
    return "".join(cards_html) + plot_html


def ia_go_growth_graph(eps_df, ticker_symbol, sdate=None, edate=None, eps_df2=None, ticker_symbol2=None):
    """
    Renders Quarterly YoY Growth in Rolling 4-Quarter TTM EPS.
    Supports single security or dual securities (grouped bars, dual trendlines, dual CAGRs & dual KPI strips).
    """
    sname = short_name(ticker_symbol)
    has_dual = (eps_df2 is not None and not eps_df2.empty and ticker_symbol2 and str(ticker_symbol2).upper() != "NA")
    sname2 = short_name(ticker_symbol2) if has_dual else None

    if eps_df is None or eps_df.empty or 'YoY Growth' not in eps_df.columns:
        fig = go.Figure()
        fig.update_layout(
            title=f"Quarterly YoY TTM EPS Growth for {sname} (No Data Available)",
            paper_bgcolor="#0D131F",
            font=dict(color="#94A3B8")
        )
        return plot(fig, output_type='div', include_plotlyjs=False)

    def _prepare_qdf(df, s_date, e_date):
        q = df.dropna(subset=['YoY Growth']).sort_values('Date', ascending=True).copy()
        if s_date:
            try:
                s_dt = pd.to_datetime(s_date).normalize()
                q = q[q['Date'] >= s_dt]
            except Exception:
                pass
        if e_date:
            try:
                e_dt = pd.to_datetime(e_date).normalize()
                q = q[q['Date'] <= e_dt]
            except Exception:
                pass
        return q

    q_df1 = _prepare_qdf(eps_df, sdate, edate)
    if q_df1.empty:
        fig = go.Figure()
        fig.update_layout(
            title=f"Quarterly YoY TTM EPS Growth for {sname} (No Data in Range)",
            paper_bgcolor="#0D131F",
            font=dict(color="#94A3B8")
        )
        return plot(fig, output_type='div', include_plotlyjs=False)

    q_df2 = _prepare_qdf(eps_df2, sdate, edate) if has_dual else pd.DataFrame()
    if has_dual and q_df2.empty:
        has_dual = False

    def _calc_cagrs(full_df, vis_df):
        full_sorted = full_df.dropna(subset=['TTM EPS']).sort_values('Date', ascending=True).reset_index(drop=True)
        if vis_df.empty:
            return [], {}, 0.0
        latest_rec = vis_df.iloc[-1]
        latest_dt = latest_rec['Date']
        latest_ttm = float(latest_rec['TTM EPS'])

        matches = full_sorted[full_sorted['Date'] == latest_dt].index
        idx_latest = matches[0] if len(matches) > 0 else len(full_sorted) - 1

        date_to_prior = {}
        for i in range(4, len(full_sorted)):
            c_dt = full_sorted.iloc[i]['Date']
            p_rec = full_sorted.iloc[i - 4]
            date_to_prior[c_dt] = {
                'prior_ttm': float(p_rec['TTM EPS']),
                'prior_qtr': p_rec['Quarter'],
                'prior_date': p_rec['Announcement Date']
            }

        cagr_configs = [
            (1, 4, "1-Yr Growth", "#38BDF8", "dash"),
            (3, 12, "3-Yr CAGR", "#A78BFA", "dashdot"),
            (5, 20, "5-Yr CAGR", "#F59E0B", "dash"),
            (10, 40, "10-Yr CAGR", "#EC4899", "dashdot"),
            (20, 80, "20-Yr CAGR", "#14B8A6", "dash"),
        ]

        cagr_results = []
        for yrs, qtrs, label, color, dash in cagr_configs:
            idx_base = idx_latest - qtrs
            if idx_base >= 0:
                base_rec = full_sorted.iloc[idx_base]
                base_ttm = float(base_rec['TTM EPS'])
                if base_ttm > 0 and latest_ttm > 0:
                    cagr_val = ((latest_ttm / base_ttm) ** (1.0 / yrs) - 1.0) * 100.0
                    diff_val = latest_ttm - base_ttm
                    cagr_results.append({
                        'years': yrs,
                        'quarters': qtrs,
                        'label': label,
                        'color': color,
                        'dash': dash,
                        'cagr': cagr_val,
                        'base_ttm': base_ttm,
                        'latest_ttm': latest_ttm,
                        'diff': diff_val,
                        'base_qtr': base_rec['Quarter'],
                        'latest_qtr': latest_rec['Quarter'],
                    })
        med_val = float(vis_df['YoY Growth'].median()) if not vis_df.empty else 0.0
        return cagr_results, date_to_prior, med_val

    cagrs1, date_to_prior1, med_growth1 = _calc_cagrs(eps_df, q_df1)
    cagrs2, date_to_prior2, med_growth2 = _calc_cagrs(eps_df2, q_df2) if has_dual else ([], {}, 0.0)

    fig = go.Figure()

    # Build traces for Primary Security
    cdata1 = []
    bar_texts1 = []
    for _, r in q_df1.iterrows():
        p_info = date_to_prior1.get(r['Date'], {})
        p_ttm = p_info.get('prior_ttm', np.nan)
        diff = (r['TTM EPS'] - p_ttm) if pd.notna(p_ttm) else np.nan
        p_qtr = p_info.get('prior_qtr', 'Prior 4Q')
        diff_str = f"{diff:+.2f}" if pd.notna(diff) else "-"
        pttm_str = f"{p_ttm:.2f}" if pd.notna(p_ttm) else "-"
        cdata1.append([r['Quarter'], f"{r['TTM EPS']:.2f}", r['Announcement Date'], pttm_str, diff_str, p_qtr])
        bar_texts1.append(f"{r['YoY Growth']:+.1f}%")

    if not has_dual:
        bar_colors1 = ['#10B981' if v >= 0 else '#EF4444' for v in q_df1['YoY Growth']]
    else:
        bar_colors1 = ['#FACC15' if v >= 0 else '#EF4444' for v in q_df1['YoY Growth']]

    fig.add_trace(go.Bar(
        x=q_df1['Date'],
        y=q_df1['YoY Growth'],
        text=bar_texts1,
        textposition='outside',
        textfont=dict(color="#FACC15" if has_dual else "#94A3B8", size=9, family="JetBrains Mono, monospace"),
        marker=dict(color=bar_colors1, line=dict(color='rgba(255, 255, 255, 0.1)', width=1)),
        name=f"{sname} Growth" if has_dual else "Quarterly YoY Growth",
        customdata=np.array(cdata1),
        hovertemplate="%{fullData.name}: %{y:+.1f}% (TTM: ₹%{customdata[1]} | Chg: ₹%{customdata[4]})<extra></extra>"
    ))

    # Primary Trendline
    fig.add_trace(go.Scatter(
        x=q_df1['Date'],
        y=q_df1['YoY Growth'],
        mode='lines+markers',
        line=dict(color='#FACC15' if has_dual else '#38BDF8', width=2, shape='spline'),
        marker=dict(size=5, color='#F8FAFC', line=dict(color='#CA8A04' if has_dual else '#0284C7', width=1)),
        name=f"{sname} Trend" if has_dual else "Growth Trend",
        hoverinfo="skip"
    ))

    # If Dual, add Secondary Security traces
    if has_dual:
        cdata2 = []
        bar_texts2 = []
        for _, r in q_df2.iterrows():
            p_info = date_to_prior2.get(r['Date'], {})
            p_ttm = p_info.get('prior_ttm', np.nan)
            diff = (r['TTM EPS'] - p_ttm) if pd.notna(p_ttm) else np.nan
            p_qtr = p_info.get('prior_qtr', 'Prior 4Q')
            diff_str = f"{diff:+.2f}" if pd.notna(diff) else "-"
            pttm_str = f"{p_ttm:.2f}" if pd.notna(p_ttm) else "-"
            cdata2.append([r['Quarter'], f"{r['TTM EPS']:.2f}", r['Announcement Date'], pttm_str, diff_str, p_qtr])
            bar_texts2.append(f"{r['YoY Growth']:+.1f}%")

        bar_colors2 = ['#10B981' if v >= 0 else '#F43F5E' for v in q_df2['YoY Growth']]

        fig.add_trace(go.Bar(
            x=q_df2['Date'],
            y=q_df2['YoY Growth'],
            text=bar_texts2,
            textposition='outside',
            textfont=dict(color="#10B981", size=9, family="JetBrains Mono, monospace"),
            marker=dict(color=bar_colors2, line=dict(color='rgba(255, 255, 255, 0.1)', width=1)),
            name=f"{sname2} Growth",
            customdata=np.array(cdata2),
            hovertemplate="%{fullData.name}: %{y:+.1f}% (TTM: ₹%{customdata[1]} | Chg: ₹%{customdata[4]})<extra></extra>"
        ))

        # Secondary Trendline
        fig.add_trace(go.Scatter(
            x=q_df2['Date'],
            y=q_df2['YoY Growth'],
            mode='lines+markers',
            line=dict(color='#10B981', width=2, shape='spline'),
            marker=dict(size=5, color='#F8FAFC', line=dict(color='#059669', width=1)),
            name=f"{sname2} Trend",
            hoverinfo="skip"
        ))

    # Multi-horizon Benchmark Lines for Primary
    all_x = sorted(list(set(list(q_df1['Date']) + (list(q_df2['Date']) if has_dual else []))))
    fig.add_trace(go.Scatter(
        x=all_x,
        y=[med_growth1] * len(all_x),
        mode='lines',
        line=dict(color='#FACC15' if has_dual else '#94A3B8', width=1.5, dash='dot'),
        name=f"[{sname}] Median ({med_growth1:+.1f}%)" if has_dual else f"Period Median ({med_growth1:+.1f}%)",
        hovertemplate="%{fullData.name}: %{y:+.1f}%<extra></extra>"
    ))

    if has_dual:
        fig.add_trace(go.Scatter(
            x=all_x,
            y=[med_growth2] * len(all_x),
            mode='lines',
            line=dict(color='#10B981', width=1.5, dash='dot'),
            name=f"[{sname2}] Median ({med_growth2:+.1f}%)",
            hovertemplate="%{fullData.name}: %{y:+.1f}%<extra></extra>"
        ))

    fig.update_layout(
        barmode='group' if has_dual else 'relative',
        paper_bgcolor="#0D131F",
        plot_bgcolor="#090D15",
        font=dict(color="#F8FAFC", family="Plus Jakarta Sans, sans-serif"),
        showlegend=True,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0.01,
            font=dict(color="#94A3B8", size=9.5, family="JetBrains Mono, monospace"),
            bgcolor="rgba(13, 19, 31, 0.8)",
            bordercolor="rgba(255, 255, 255, 0.08)",
            borderwidth=1
        ),
        hoverlabel=dict(
            bgcolor="rgba(15, 23, 42, 0.78)",
            bordercolor="rgba(148, 163, 184, 0.3)",
            font=dict(size=11, color="#e2e8f0", family="Plus Jakarta Sans, sans-serif")
        ),
        margin=dict(l=45, r=40, t=40, b=35),
        height=450 if has_dual else 420,
        hovermode="x unified"
    )
    fig.update_xaxes(
        mirror=True,
        gridcolor="rgba(30, 41, 59, 0.7)",
        zerolinecolor="#1E293B",
        tickfont=dict(color="#94A3B8", size=10, family="JetBrains Mono, monospace")
    )
    fig.update_yaxes(
        title=dict(text="YoY Growth Rate (%)", font=dict(color="#38BDF8", size=11, family="Plus Jakarta Sans, sans-serif")),
        mirror=True,
        gridcolor="rgba(30, 41, 59, 0.7)",
        zeroline=True,
        zerolinecolor="#475569",
        tickfont=dict(color="#38BDF8", size=10, family="JetBrains Mono, monospace")
    )

    plot_html = plot(fig, output_type='div', include_plotlyjs=False)

    def _render_chips(s_tag, s_color, med_val, q_count, c_list):
        chips = []
        chips.append(f'''
          <div class="ia-cagr-chip" onclick="iaToggleCagrLine('Median', this)" style="flex: 1 1 140px; min-width: 140px; background: #090D15; border: 1px solid rgba(148, 163, 184, 0.2); border-left: 3px solid {s_color}; border-radius: 8px; padding: 8px 12px; cursor: pointer; transition: all 0.2s ease;">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <span style="font-size: 0.6875rem; font-weight: 700; color: {s_color}; text-transform: uppercase;">{s_tag} Median</span>
              <span style="font-size: 0.65rem; color: #64748B;">{q_count} Qtrs</span>
            </div>
            <div style="font-size: 1.15rem; font-weight: 800; color: #F8FAFC; font-family: 'JetBrains Mono', monospace;">{med_val:+.1f}%</div>
          </div>
        ''')
        for c in c_list:
            diff_sign = "+" if c['diff'] >= 0 else ""
            cagr_color = "#10B981" if c['cagr'] >= 0 else "#EF4444"
            chips.append(f'''
              <div class="ia-cagr-chip" style="flex: 1 1 150px; min-width: 150px; background: #090D15; border: 1px solid rgba(255, 255, 255, 0.08); border-left: 3px solid {c['color']}; border-radius: 8px; padding: 8px 12px; cursor: default; transition: all 0.2s ease;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 2px;">
                  <span style="font-size: 0.6875rem; font-weight: 700; color: {c['color']}; text-transform: uppercase;">{s_tag} {c['label']}</span>
                  <span style="font-size: 0.65rem; color: #64748B;">{c['base_qtr']}→{c['latest_qtr']}</span>
                </div>
                <div style="font-size: 1.15rem; font-weight: 800; color: {cagr_color}; font-family: 'JetBrains Mono', monospace;">{c['cagr']:+.1f}%</div>
                <div style="font-size: 0.6875rem; color: #94A3B8; font-family: 'JetBrains Mono', monospace; margin-top: 2px;">
                  ₹{c['base_ttm']:.2f} → ₹{c['latest_ttm']:.2f} <span style="color: {'#34D399' if c['diff']>=0 else '#F87171'}; font-weight: 600;">({diff_sign}₹{c['diff']:.2f})</span>
                </div>
              </div>
            ''')
        return chips

    kpi_cards1 = _render_chips(sname, "#FACC15" if has_dual else "#94A3B8", med_growth1, len(q_df1), cagrs1)
    if not has_dual:
        summary_bar = f'''
        <div style="padding: 12px 16px; background: #0D131F; border-bottom: 1px solid rgba(30, 41, 59, 0.7); display: flex; flex-wrap: wrap; gap: 10px;">
          {''.join(kpi_cards1)}
        </div>
        '''
    else:
        kpi_cards2 = _render_chips(sname2, "#10B981", med_growth2, len(q_df2), cagrs2)
        summary_bar = f'''
        <div style="padding: 12px 16px; background: #0D131F; border-bottom: 1px solid rgba(30, 41, 59, 0.7); display: flex; flex-direction: column; gap: 8px;">
          <div style="display: flex; flex-wrap: wrap; gap: 8px;">
            {''.join(kpi_cards1)}
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 8px;">
            {''.join(kpi_cards2)}
          </div>
        </div>
        '''

    return summary_bar + plot_html


# ---------------------------------------------------------------------------
# Corporate Financial Statements Engine (yfinance)
# ---------------------------------------------------------------------------

INCOME_STATEMENT_SCHEMA = {
    "Revenue & Cost": [
        ("Total Revenue", ["Total Revenue"]),
        ("Operating Revenue", ["Operating Revenue", "Total Revenue"]),
        ("Cost Of Revenue", ["Cost Of Revenue", "Reconciled Cost Of Revenue"]),
        ("Gross Profit", ["Gross Profit"]),
    ],
    "Operating Line": [
        ("Operating Expense", ["Operating Expense"]),
        ("EBITDA", ["EBITDA", "Normalized EBITDA"]),
        ("EBIT", ["EBIT"]),
        ("Operating Income", ["Operating Income"]),
    ],
    "Bottom Line": [
        ("Pretax Income", ["Pretax Income"]),
        ("Tax Provision", ["Tax Provision"]),
        ("Net Income Common Stockholders", ["Net Income Common Stockholders"]),
        ("Net Income Continuous Operations", ["Net Income Continuous Operations", "Net Income From Continuing Operation Net Minority Interest"]),
    ],
    "Per-Share & Share Counts": [
        ("Basic EPS", ["Basic EPS"]),
        ("Diluted EPS", ["Diluted EPS"]),
        ("Basic Average Shares", ["Basic Average Shares"]),
        ("Diluted Average Shares", ["Diluted Average Shares"]),
    ]
}

BALANCE_SHEET_SCHEMA = {
    "Assets": [
        ("Total Assets", ["Total Assets"]),
        ("Current Assets", ["Current Assets"]),
        ("Cash And Cash Equivalents", ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"]),
        ("Net PPE", ["Net PPE"]),
        ("Goodwill And Other Intangible Assets", ["Goodwill And Other Intangible Assets"]),
    ],
    "Liabilities": [
        ("Total Liabilities Net Minority Interest", ["Total Liabilities Net Minority Interest"]),
        ("Current Liabilities", ["Current Liabilities"]),
        ("Total Debt", ["Total Debt"]),
        ("Long Term Debt", ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"]),
        ("Current Debt", ["Current Debt", "Current Debt And Capital Lease Obligation"]),
    ],
    "Equity & Capital Structure": [
        ("Stockholders Equity", ["Stockholders Equity"]),
        ("Common Stock Equity", ["Common Stock Equity"]),
        ("Retained Earnings", ["Retained Earnings"]),
        ("Ordinary Shares Number", ["Ordinary Shares Number"]),
        ("Share Issued", ["Share Issued"]),
    ],
    "Liquidity & Working Capital": [
        ("Working Capital", ["Working Capital"]),
        ("Net Debt", ["Net Debt"]),
        ("Invested Capital", ["Invested Capital"]),
    ]
}

CASH_FLOW_SCHEMA = {
    "Operating Activities": [
        ("Operating Cash Flow", ["Operating Cash Flow"]),
        ("Cash Flow From Continuing Operating Activities", ["Cash Flow From Continuing Operating Activities", "Operating Cash Flow"]),
        ("Depreciation Amortization Depletion", ["Depreciation Amortization Depletion", "Depreciation And Amortization", "Depreciation"]),
        ("Change In Working Capital", ["Change In Working Capital"]),
    ],
    "Investing Activities": [
        ("Investing Cash Flow", ["Investing Cash Flow"]),
        ("Capital Expenditure", ["Capital Expenditure"]),
        ("Net PPE Purchase And Sale", ["Net PPE Purchase And Sale"]),
        ("Net Business Purchase And Sale", ["Net Business Purchase And Sale"]),
    ],
    "Financing Activities": [
        ("Financing Cash Flow", ["Financing Cash Flow"]),
        ("Cash Dividends Paid", ["Cash Dividends Paid"]),
        ("Repurchase Of Capital Stock", ["Repurchase Of Capital Stock", "Common Stock Payments"]),
        ("Common Stock Issuance / Payments", ["Common Stock Issuance", "Issuance Of Capital Stock", "Common Stock Payments", "Net Common Stock Issuance"]),
        ("Long Term Debt Issuance / Payments", ["Long Term Debt Issuance", "Issuance Of Debt", "Long Term Debt Payments", "Repayment Of Debt", "Net Issuance Payments Of Debt"]),
    ],
    "Free Cash Flow & Net Cash": [
        ("Free Cash Flow", ["Free Cash Flow"]),
        ("Changes In Cash", ["Changes In Cash"]),
        ("End Cash Position", ["End Cash Position"]),
    ]
}

KEY_HIGHLIGHT_ROWS = {
    "Total Revenue", "Gross Profit", "Operating Income", "Net Income Common Stockholders",
    "Total Assets", "Total Liabilities Net Minority Interest", "Stockholders Equity",
    "Operating Cash Flow", "Free Cash Flow"
}


def _get_stmt(ticker_obj, primary_attr, fallback_attr=None):
    try:
        df = getattr(ticker_obj, primary_attr, None)
        if df is not None and not df.empty:
            return df
    except Exception:
        pass
    if fallback_attr:
        try:
            df = getattr(ticker_obj, fallback_attr, None)
            if df is not None and not df.empty:
                return df
        except Exception:
            pass
    return pd.DataFrame()


def ia_extract_statement(raw_df, schema, max_cols=4):
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()
    # Select the most recent max_cols periods, then arrange chronologically (old on left, latest on right)
    recent_cols = sorted(raw_df.columns, reverse=True)[:max_cols]
    chronological_cols = sorted(recent_cols)
    df = raw_df[chronological_cols].copy()

    rows = []
    row_labels = []

    for section_name, items in schema.items():
        row_labels.append(f"__SECTION__{section_name}")
        rows.append({col: np.nan for col in df.columns})

        for display_name, candidates in items:
            val_series = None
            for cand in candidates:
                if cand in df.index:
                    val_series = df.loc[cand]
                    break

            if val_series is None and display_name == "Net Debt":
                if "Total Debt" in df.index and "Cash And Cash Equivalents" in df.index:
                    val_series = df.loc["Total Debt"] - df.loc["Cash And Cash Equivalents"]
            elif val_series is None and display_name == "Free Cash Flow":
                if "Operating Cash Flow" in df.index and "Capital Expenditure" in df.index:
                    val_series = df.loc["Operating Cash Flow"] - df.loc["Capital Expenditure"]

            row_labels.append(display_name)
            if val_series is not None:
                rows.append(val_series.to_dict())
            else:
                rows.append({col: np.nan for col in df.columns})

    return pd.DataFrame(rows, index=row_labels)


def ia_format_stmt_col_date(dt_val, is_quarterly=False):
    try:
        ts = pd.to_datetime(dt_val)
        if is_quarterly:
            return f"{ts.strftime('%b %Y')}<br><span style='font-size:0.68rem; color:#64748B;'>{ts.strftime('%d %b %Y')}</span>"
        else:
            return f"FY {ts.year}<br><span style='font-size:0.68rem; color:#64748B;'>{ts.strftime('%d %b %Y')}</span>"
    except Exception:
        return str(dt_val)


def ia_format_stmt_val(label, val):
    if pd.isna(val) or val is None:
        return "-"
    try:
        num = float(val)
        if "EPS" in label:
            return f"₹{num:.2f}"
        elif "Shares" in label or "Share Issued" in label:
            cr_shares = num / 1e7
            return f"{cr_shares:,.2f} Cr"
        else:
            in_cr = num / 1e7
            prefix = "₹" if in_cr >= 0 else "-₹"
            return f"{prefix}{abs(in_cr):,.1f} Cr"
    except Exception:
        return str(val)


def ia_render_statement_table(df, is_quarterly=False, is_cash_flow=False):
    if df is None or df.empty or len(df.columns) == 0:
        if is_cash_flow and is_quarterly:
            return '''
            <div style="padding: 2.5rem 1.5rem; text-align: center; color: #94A3B8; background: #0D131F;">
              <i class="fas fa-file-invoice-dollar mb-2" style="font-size: 1.6rem; color: #38BDF8; opacity: 0.85; display: block;"></i>
              <span style="font-weight: 700; color: #F8FAFC; font-size: 0.875rem;">Quarterly Cash Flow Statements Not Published</span>
              <p style="margin-top: 8px; font-size: 0.8125rem; color: #94A3B8; max-width: 560px; margin-left: auto; margin-right: auto; line-height: 1.6;">
                Indian corporate reporting under SEBI regulations mandates annual Cash Flow statements. Please select <a href="javascript:void(0)" onclick="iaSwitchStmt(document.querySelector('[data-stmt=inc]'), 'inc')" style="color: #38BDF8; font-weight: 700; text-decoration: underline;">Income Statement</a> or <a href="javascript:void(0)" onclick="iaSwitchStmt(document.querySelector('[data-stmt=bs]'), 'bs')" style="color: #38BDF8; font-weight: 700; text-decoration: underline;">Balance Sheet</a> to view Quarterly performance, or view Cash Flow in <a href="javascript:void(0)" onclick="iaSwitchPeriod(document.querySelector('[data-period=ann]'), 'ann')" style="color: #34D399; font-weight: 700; text-decoration: underline;">Annual (4 Years)</a> mode.
              </p>
            </div>
            '''
        return '<div style="padding: 2.5rem; text-align: center; color: #64748B; font-size: 0.8125rem;">No Financial Statement Data Available</div>'

    html = [
        '<div class="table-responsive ia-stmt-tbl-wrap" style="max-height: 480px; overflow-y: auto; overflow-x: auto; border: 1px solid rgba(30, 41, 59, 0.7); border-radius: 8px; background: #0D131F !important;">',
        '  <table class="ia-stmt-tbl" style="margin: 0; width: 100%; border-collapse: separate; border-spacing: 0; font-family: \'JetBrains Mono\', monospace; font-size: 0.8125rem; background: #0D131F !important;">',
        '    <thead>',
        '      <tr>',
        '        <th class="ia-stmt-col-header" style="position: sticky; top: 0; left: 0; z-index: 20; background: #131B2B !important; color: #38BDF8 !important; font-family: \'Plus Jakarta Sans\', sans-serif; font-weight: 700; font-size: 0.72rem; letter-spacing: 0.05em; text-transform: uppercase; padding: 11px 16px; border-bottom: 2px solid rgba(56, 189, 248, 0.4); border-right: 1px solid rgba(255, 255, 255, 0.08); width: 32%; min-width: 180px; box-shadow: 2px 0 4px rgba(0,0,0,0.3); -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;">Key Line Item</th>'
    ]

    for col in df.columns:
        c_label = ia_format_stmt_col_date(col, is_quarterly=is_quarterly)
        html.append(f'        <th class="ia-stmt-col-data" style="position: sticky; top: 0; z-index: 10; background: #131B2B !important; color: #38BDF8 !important; font-family: \'Plus Jakarta Sans\', sans-serif; font-weight: 700; font-size: 0.72rem; letter-spacing: 0.05em; text-transform: uppercase; padding: 11px 16px; text-align: right; border-bottom: 2px solid rgba(56, 189, 248, 0.4); border-right: 1px solid rgba(255, 255, 255, 0.08); width: 17%; min-width: 90px; -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;">{c_label}</th>')

    html.append('      </tr>')
    html.append('    </thead>')
    html.append('    <tbody>')

    for row_name in df.index:
        if row_name.startswith("__SECTION__"):
            sec_title = row_name.replace("__SECTION__", "")
            colspan = len(df.columns) + 1
            html.append('      <tr style="background: #0F2238 !important;">')
            html.append(f'        <td colspan="{colspan}" style="padding: 8px 16px; background: #0F2238 !important; color: #38BDF8 !important; font-family: \'Plus Jakarta Sans\', sans-serif; font-weight: 800; font-size: 0.75rem; letter-spacing: 0.06em; text-transform: uppercase; border-bottom: 1px solid rgba(56, 189, 248, 0.2); -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;"><i class="fas fa-caret-right mr-2" style="opacity: 0.7;"></i>{sec_title}</td>')
            html.append('      </tr>')
            continue

        is_highlight = row_name in KEY_HIGHLIGHT_ROWS
        row_bg = 'background: rgba(14, 140, 228, 0.08);' if is_highlight else ''
        text_color = '#38BDF8' if is_highlight else '#F8FAFC'
        font_weight = 'font-weight: 700;' if is_highlight else 'font-weight: 500;'
        cell_bg = '#111928' if is_highlight else '#0D131F'

        html.append(f'      <tr style="{row_bg}">')
        html.append(f'        <td class="ia-stmt-cell-header" style="position: sticky; left: 0; z-index: 5; background: {cell_bg} !important; padding: 9px 16px; color: {text_color} !important; {font_weight} border-bottom: 1px solid rgba(255, 255, 255, 0.06); border-right: 1px solid rgba(255, 255, 255, 0.08); box-shadow: 2px 0 4px rgba(0,0,0,0.2); -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;">{row_name}</td>')

        for col in df.columns:
            val = df.loc[row_name, col]
            val_str = ia_format_stmt_val(row_name, val)
            num_color = '#34D399' if is_highlight else '#E2E8F0'
            if str(val_str).startswith("-₹"):
                num_color = '#F87171'
            html.append(f'        <td class="ia-stmt-cell-data" style="padding: 9px 16px; text-align: right; background: {cell_bg} !important; color: {num_color} !important; {font_weight} border-bottom: 1px solid rgba(255, 255, 255, 0.06); border-right: 1px solid rgba(255, 255, 255, 0.06); -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;">{val_str}</td>')

        html.append('      </tr>')

    html.append('    </tbody>')
    html.append('  </table>')
    html.append('</div>')
    return '\n'.join(html)


def ia_go_annual_financial_trends_chart(ticker_symbol, sname=None, raw_inc=None, raw_bs=None, raw_cf=None):
    if not ticker_symbol or str(ticker_symbol).startswith("^"):
        return ""
    if not sname:
        try:
            sname = ia_sinfo.stock_name_code_map.get(ticker_symbol, [None, None, ticker_symbol])[2]
        except Exception:
            sname = str(ticker_symbol).replace(".NS", "").replace(".BO", "")

    try:
        if raw_inc is None or raw_bs is None or raw_cf is None:
            bundle = ia_get_ticker_statements(ticker_symbol)
            if raw_inc is None:
                raw_inc = bundle.get('raw_inc_ann')
            if raw_bs is None:
                raw_bs = bundle.get('raw_bs_ann')
            if raw_cf is None:
                raw_cf = bundle.get('raw_cf_ann')
    except Exception as e:
        print(f"Error fetching data for annual trends chart ({ticker_symbol}): {e}")
        return ""

    if raw_inc is None or raw_inc.empty:
        return ""

    # 4 most recent annual periods in chronological order (old on left, latest on right)
    recent_cols = sorted(raw_inc.columns, reverse=True)[:4]
    years_cols = sorted(recent_cols)

    year_labels = []
    rev_vals = []
    op_vals = []
    pat_vals = []
    debt_vals = []
    ocf_vals = []

    for c in years_cols:
        ts = pd.to_datetime(c)
        year_labels.append(f"FY {ts.year}")

        # 1. Revenues
        rev = np.nan
        for cand in ["Total Revenue", "Operating Revenue"]:
            if cand in raw_inc.index and c in raw_inc.columns and not pd.isna(raw_inc.loc[cand, c]):
                rev = float(raw_inc.loc[cand, c]) / 1e7
                break
        rev_vals.append(rev if not np.isnan(rev) else 0)

        # 2. Operating Profits
        op = np.nan
        for cand in ["Operating Income", "EBIT"]:
            if cand in raw_inc.index and c in raw_inc.columns and not pd.isna(raw_inc.loc[cand, c]):
                op = float(raw_inc.loc[cand, c]) / 1e7
                break
        op_vals.append(op if not np.isnan(op) else 0)

        # 3. Net Profit
        pat = np.nan
        for cand in ["Net Income Common Stockholders", "Net Income Continuous Operations"]:
            if cand in raw_inc.index and c in raw_inc.columns and not pd.isna(raw_inc.loc[cand, c]):
                pat = float(raw_inc.loc[cand, c]) / 1e7
                break
        pat_vals.append(pat if not np.isnan(pat) else 0)

        # 4. Debt
        debt = np.nan
        if raw_bs is not None and not raw_bs.empty:
            for cand in ["Total Debt", "Long Term Debt"]:
                if cand in raw_bs.index and c in raw_bs.columns and not pd.isna(raw_bs.loc[cand, c]):
                    debt = float(raw_bs.loc[cand, c]) / 1e7
                    break
        debt_vals.append(debt if not np.isnan(debt) else 0)

        # 5. Operating Cash Flows
        ocf = np.nan
        if raw_cf is not None and not raw_cf.empty:
            for cand in ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"]:
                if cand in raw_cf.index and c in raw_cf.columns and not pd.isna(raw_cf.loc[cand, c]):
                    ocf = float(raw_cf.loc[cand, c]) / 1e7
                    break
        ocf_vals.append(ocf if not np.isnan(ocf) else 0)

    fig = go.Figure()

    fig.add_trace(go.Bar(
        x=year_labels,
        y=rev_vals,
        name="Total Revenue",
        marker_color="#38BDF8",
        hovertemplate="<b>Total Revenue</b>: ₹%{y:,.1f} Cr<br>Period: %{x}<extra></extra>"
    ))

    fig.add_trace(go.Bar(
        x=year_labels,
        y=op_vals,
        name="Operating Profit (EBIT)",
        marker_color="#FACC15",
        hovertemplate="<b>Operating Profit</b>: ₹%{y:,.1f} Cr<br>Period: %{x}<extra></extra>"
    ))

    fig.add_trace(go.Bar(
        x=year_labels,
        y=pat_vals,
        name="Net Profit (PAT)",
        marker_color="#34D399",
        hovertemplate="<b>Net Profit</b>: ₹%{y:,.1f} Cr<br>Period: %{x}<extra></extra>"
    ))

    fig.add_trace(go.Bar(
        x=year_labels,
        y=debt_vals,
        name="Total Debt",
        marker_color="#FB7185",
        hovertemplate="<b>Total Debt</b>: ₹%{y:,.1f} Cr<br>Period: %{x}<extra></extra>"
    ))

    fig.add_trace(go.Bar(
        x=year_labels,
        y=ocf_vals,
        name="Operating Cash Flow",
        marker_color="#C084FC",
        hovertemplate="<b>Operating Cash Flow</b>: ₹%{y:,.1f} Cr<br>Period: %{x}<extra></extra>"
    ))

    fig.update_layout(
        barmode='group',
        bargroupgap=0.12,
        bargap=0.25,
        title=dict(
            text=f"Annual Financial Trajectory — 4-Year Growth ({sname})",
            font=dict(color="#F8FAFC", size=13),
            x=0.01,
            y=0.98
        ),
        paper_bgcolor="#0D131F",
        plot_bgcolor="#090D15",
        font=dict(color="#F8FAFC", family="Plus Jakarta Sans, sans-serif"),
        showlegend=True,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(color="#94A3B8", size=10, family="JetBrains Mono, monospace")
        ),
        margin=dict(l=45, r=30, t=65, b=35),
        height=400,
        hovermode="x unified"
    )

    fig.update_xaxes(
        mirror=True,
        gridcolor="rgba(30, 41, 59, 0.7)",
        zerolinecolor="#1E293B",
        tickfont=dict(color="#94A3B8", size=11, family="JetBrains Mono, monospace")
    )

    fig.update_yaxes(
        title=dict(text="Amount (₹ Crores)", font=dict(color="#38BDF8", size=11, family="Plus Jakarta Sans, sans-serif")),
        mirror=True,
        gridcolor="rgba(30, 41, 59, 0.7)",
        zeroline=True,
        zerolinecolor="#475569",
        tickfont=dict(color="#38BDF8", size=10, family="JetBrains Mono, monospace")
    )

    return plot(fig, output_type='div', include_plotlyjs=False)


def ia_get_company_financials_widget(ticker_symbol, sname=None):
    if not ticker_symbol or str(ticker_symbol).startswith("^"):
        return ""

    if not sname:
        try:
            sname = ia_sinfo.stock_name_code_map.get(ticker_symbol, [None, None, ticker_symbol])[2]
        except Exception:
            sname = str(ticker_symbol).replace(".NS", "").replace(".BO", "")

    try:
        bundle = ia_get_ticker_statements(ticker_symbol)
        raw_inc_ann = bundle.get('raw_inc_ann')
        raw_inc_qtr = bundle.get('raw_inc_qtr')
        raw_bs_ann = bundle.get('raw_bs_ann')
        raw_bs_qtr = bundle.get('raw_bs_qtr')
        raw_cf_ann = bundle.get('raw_cf_ann')
        raw_cf_qtr = bundle.get('raw_cf_qtr')
        fin_curr = bundle.get('financial_currency')

        global _LAST_SECURITY_STATEMENTS
        _LAST_SECURITY_STATEMENTS[ticker_symbol] = {
            'raw_inc_ann': raw_inc_ann,
            'raw_bs_ann': raw_bs_ann,
            'raw_cf_ann': raw_cf_ann,
            'financial_currency': fin_curr,
        }
    except Exception as e:
        print(f"Error fetching statements for {ticker_symbol}: {e}")
        return ""

    # Check if any data exists
    all_empty = all(df is None or df.empty for df in [raw_inc_ann, raw_inc_qtr, raw_bs_ann, raw_bs_qtr, raw_cf_ann, raw_cf_qtr])
    if all_empty:
        return f'''
        <div class="card" style="background: #0D131F; border: 1px solid rgba(30, 41, 59, 0.8); border-radius: 12px; margin-bottom: 24px;">
          <div class="card-header" style="background: #111928; border-bottom: 1px solid rgba(30, 41, 59, 0.8); padding: 16px 20px;">
            <h4 style="font-size: 0.9375rem; font-weight: 700; color: #F8FAFC; margin: 0;">
              Corporate Financial Statements ({sname})
            </h4>
          </div>
          <div class="card-body" style="padding: 2.5rem; text-align: center; color: #64748B; font-size: 0.8125rem;">
            <i class="fas fa-file-invoice-dollar mb-2" style="font-size: 1.5rem; opacity: 0.5; display: block;"></i>
            No financial statement filings found on yfinance for {sname} ({ticker_symbol}).
          </div>
        </div>
        '''

    # Extract 4 Annual periods and 5 Quarters (arranged chronologically)
    inc_ann = ia_extract_statement(raw_inc_ann, INCOME_STATEMENT_SCHEMA, max_cols=4)
    inc_qtr = ia_extract_statement(raw_inc_qtr, INCOME_STATEMENT_SCHEMA, max_cols=5)
    bs_ann = ia_extract_statement(raw_bs_ann, BALANCE_SHEET_SCHEMA, max_cols=4)
    bs_qtr = ia_extract_statement(raw_bs_qtr, BALANCE_SHEET_SCHEMA, max_cols=5)
    cf_ann = ia_extract_statement(raw_cf_ann, CASH_FLOW_SCHEMA, max_cols=4)
    cf_qtr = ia_extract_statement(raw_cf_qtr, CASH_FLOW_SCHEMA, max_cols=5)

    h_inc_ann = ia_render_statement_table(inc_ann, is_quarterly=False)
    h_inc_qtr = ia_render_statement_table(inc_qtr, is_quarterly=True)
    h_bs_ann = ia_render_statement_table(bs_ann, is_quarterly=False)
    h_bs_qtr = ia_render_statement_table(bs_qtr, is_quarterly=True)
    h_cf_ann = ia_render_statement_table(cf_ann, is_quarterly=False)
    h_cf_qtr = ia_render_statement_table(cf_qtr, is_quarterly=True, is_cash_flow=True)

    widget_html = f'''
    <style>
      .btn-stmt-tab {{
        background: transparent;
        border: none;
        color: #94A3B8;
        padding: 6px 14px;
        border-radius: 6px;
        font-size: 0.78rem;
        font-weight: 600;
        cursor: pointer;
        transition: all 0.2s ease;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }}
      .btn-stmt-tab:hover {{
        color: #F8FAFC;
      }}
      .btn-stmt-tab.active {{
        background: #0284C7;
        color: #FFFFFF;
        box-shadow: 0 2px 6px rgba(2, 132, 199, 0.4);
      }}
      .btn-period-pill {{
        background: transparent;
        border: none;
        color: #94A3B8;
        padding: 5px 14px;
        border-radius: 9999px;
        font-size: 0.75rem;
        font-weight: 600;
        cursor: pointer;
        transition: all 0.2s ease;
        display: inline-flex;
        align-items: center;
      }}
      .btn-period-pill:hover {{
        color: #F8FAFC;
      }}
      .btn-period-pill.active {{
        background: #38BDF8;
        color: #090D15;
        font-weight: 700;
      }}
      .ia-stmt-pane {{
        display: none;
      }}
      .ia-stmt-pane.active {{
        display: block;
      }}
    </style>

    <div class="card" style="background: #0D131F; border: 1px solid rgba(30, 41, 59, 0.8); border-radius: 12px; margin-bottom: 24px; box-shadow: 0 4px 20px rgba(0, 0, 0, 0.4); overflow: hidden;">
      <div class="card-header" style="background: #111928; border-bottom: 1px solid rgba(30, 41, 59, 0.8); padding: 14px 20px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px;">
        <div style="display: flex; align-items: center; gap: 10px;">
          <i class="fas fa-file-invoice-dollar" style="color: #38BDF8; font-size: 1.15rem;"></i>
          <h4 style="font-size: 0.9375rem; font-weight: 700; color: #F8FAFC; margin: 0;">
            Corporate Financial Statements ({sname})
          </h4>
          <span style="background: rgba(56, 189, 248, 0.15); color: #38BDF8; border: 1px solid rgba(56, 189, 248, 0.3); padding: 3px 8px; border-radius: 6px; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.05em; text-transform: uppercase;">
            Audited Filings
          </span>
        </div>

        <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap;">
          <!-- Statement Tabs -->
          <div id="stmt-tabs-group" style="display: inline-flex; border-radius: 8px; background: #090D15; padding: 3px; border: 1px solid rgba(255, 255, 255, 0.08);">
            <button type="button" class="btn-stmt-tab active" data-stmt="inc" onclick="iaSwitchStmt(this, 'inc')">
              <i class="fas fa-chart-line"></i> Income Statement
            </button>
            <button type="button" class="btn-stmt-tab" data-stmt="bs" onclick="iaSwitchStmt(this, 'bs')">
              <i class="fas fa-balance-scale"></i> Balance Sheet
            </button>
            <button type="button" class="btn-stmt-tab" data-stmt="cf" onclick="iaSwitchStmt(this, 'cf')">
              <i class="fas fa-money-bill-wave"></i> Cash Flow
            </button>
          </div>

          <!-- Period Toggle (Annual vs Quarterly) -->
          <div id="period-pills-group" style="display: inline-flex; border-radius: 9999px; background: #090D15; padding: 3px; border: 1px solid rgba(56, 189, 248, 0.2);">
            <button type="button" class="btn-period-pill active" data-period="ann" onclick="iaSwitchPeriod(this, 'ann')">Annual (4 Years)</button>
            <button type="button" class="btn-period-pill" data-period="qtr" onclick="iaSwitchPeriod(this, 'qtr')">Quarterly (5 Quarters)</button>
          </div>
        </div>
      </div>

      <div class="card-body p-0">
        <!-- Income Statement Panes -->
        <div id="pane-inc-ann" class="ia-stmt-pane active">
          {h_inc_ann}
        </div>
        <div id="pane-inc-qtr" class="ia-stmt-pane">
          {h_inc_qtr}
        </div>

        <!-- Balance Sheet Panes -->
        <div id="pane-bs-ann" class="ia-stmt-pane">
          {h_bs_ann}
        </div>
        <div id="pane-bs-qtr" class="ia-stmt-pane">
          {h_bs_qtr}
        </div>

        <!-- Cash Flow Panes -->
        <div id="pane-cf-ann" class="ia-stmt-pane">
          {h_cf_ann}
        </div>
        <div id="pane-cf-qtr" class="ia-stmt-pane">
          {h_cf_qtr}
        </div>
      </div>

      <div style="padding: 10px 20px; background: #090D15; border-top: 1px solid rgba(30, 41, 59, 0.6); font-size: 0.72rem; color: #64748B; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;">
        <span><i class="fas fa-info-circle mr-1" style="color: #38BDF8;"></i> All monetary values in ₹ Crores (divided by 10,000,000) unless per-share (EPS). Share counts in Crores.</span>
        <span>Source: Official yfinance corporate filings</span>
      </div>
    </div>

    <script>
      window.iaActiveStmt = 'inc';
      window.iaActivePeriod = 'ann';

      function iaUpdateStmtPanes() {{
        var panes = document.querySelectorAll('.ia-stmt-pane');
        for (var i = 0; i < panes.length; i++) {{
          panes[i].classList.remove('active');
          panes[i].style.display = 'none';
        }}
        var activeId = 'pane-' + window.iaActiveStmt + '-' + window.iaActivePeriod;
        var activeEl = document.getElementById(activeId);
        if (activeEl) {{
          activeEl.classList.add('active');
          activeEl.style.display = 'block';
        }}
      }}

      function iaSwitchStmt(btn, stmt) {{
        if (!btn) return;
        window.iaActiveStmt = stmt;
        // If clicking Cash Flow and currently on Quarterly, auto-switch to Annual (4 Years)
        if (stmt === 'cf' && window.iaActivePeriod === 'qtr') {{
          window.iaActivePeriod = 'ann';
          var annPill = document.querySelector('[data-period="ann"]');
          if (annPill) {{
            document.querySelectorAll('.btn-period-pill').forEach(function(b) {{ b.classList.remove('active'); }});
            annPill.classList.add('active');
          }}
        }}
        document.querySelectorAll('.btn-stmt-tab').forEach(function(b) {{ b.classList.remove('active'); }});
        btn.classList.add('active');
        iaUpdateStmtPanes();
      }}

      function iaSwitchPeriod(btn, period) {{
        if (!btn) return;
        window.iaActivePeriod = period;
        // If clicking Quarterly and currently on Cash Flow, auto-switch to Income Statement
        if (period === 'qtr' && window.iaActiveStmt === 'cf') {{
          window.iaActiveStmt = 'inc';
          var incBtn = document.querySelector('[data-stmt="inc"]');
          if (incBtn) {{
            document.querySelectorAll('.btn-stmt-tab').forEach(function(b) {{ b.classList.remove('active'); }});
            incBtn.classList.add('active');
          }}
        }}
        document.querySelectorAll('.btn-period-pill').forEach(function(b) {{ b.classList.remove('active'); }});
        btn.classList.add('active');
        iaUpdateStmtPanes();
      }}
    </script>
    '''
    return widget_html


def ia_get_security_expectations_widget(ticker_symbol, sname=None):
    if not ticker_symbol or str(ticker_symbol).startswith("^"):
        return ""

    if not sname:
        try:
            sname = ia_sinfo.stock_name_code_map.get(ticker_symbol, [None, None, ticker_symbol])[2]
        except Exception:
            sname = str(ticker_symbol).replace(".NS", "").replace(".BO", "")

    info = {}
    fast_info = {}
    try:
        info, fast_info = ia_get_ticker_meta(ticker_symbol)
    except Exception as e:
        print(f"Error initializing ticker for {ticker_symbol}: {e}")
        return ""


    # 1. Market Cap (with fast_info fallback)
    market_cap = info.get("marketCap")
    if market_cap is None and fast_info:
        try:
            market_cap = fast_info.get("marketCap") or fast_info.get("market_cap")
        except Exception:
            pass

    # Current Market Price (with fast_info fallback)
    current_price = info.get("currentPrice") or info.get("regularMarketPrice")
    if current_price is None and fast_info:
        try:
            current_price = fast_info.get("lastPrice") or fast_info.get("last_price")
        except Exception:
            pass

    # 2. One Year Forward EPS Estimate
    forward_eps = info.get("forwardEps")
    # 3. Forward P/E
    forward_pe = info.get("forwardPE")
    # 4. TTM P/E
    trailing_pe = info.get("trailingPE")
    # Analyst Target Prices
    target_low = info.get("targetLowPrice")
    target_high = info.get("targetHighPrice")
    target_median = info.get("targetMedianPrice")
    target_mean = info.get("targetMeanPrice")

    # If live Yahoo consensus data is found, persist it to disk cache
    if forward_eps is not None or target_mean is not None:
        _save_consensus_cache(ticker_symbol, {
            'ticker': ticker_symbol,
            'sname': sname,
            'target_low': float(target_low) if target_low else None,
            'target_median': float(target_median) if target_median else None,
            'target_mean': float(target_mean) if target_mean else None,
            'target_high': float(target_high) if target_high else None,
            'forward_eps': float(forward_eps) if forward_eps else None,
            'forward_pe': float(forward_pe) if forward_pe else None,
            'trailing_pe': float(trailing_pe) if trailing_pe else None,
            'is_consensus': True
        })

    # Direct Yahoo quoteSummary fallback with cookie + crumb negotiation if consensus fields are missing
    if all(x is None for x in [forward_eps, forward_pe, target_mean, target_low]):
        try:
            import json
            res_dict = None
            # Strategy 1: curl_cffi with Chrome impersonation (bypasses datacenter Cloudflare bot protection)
            try:
                from curl_cffi import requests as cffi_req
                sess = cffi_req.Session(impersonate="chrome")
                sess.get("https://fc.yahoo.com", timeout=4)
                crumb_res = sess.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=4)
                if crumb_res.status_code == 200 and crumb_res.text:
                    crumb = crumb_res.text.strip()
                    q_url = f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ticker_symbol}?crumb={crumb}&modules=financialData,defaultKeyStatistics,summaryDetail"
                    qs_res = sess.get(q_url, timeout=5)
                    if qs_res.status_code == 200:
                        q_data = json.loads(qs_res.text)
                        res_list = q_data.get('quoteSummary', {}).get('result', [])
                        if res_list:
                            res_dict = res_list[0]
            except Exception as e:
                print(f"curl_cffi crumb fetch note for {ticker_symbol}: {e}")

            # Strategy 2: Standard requests fallback
            if not res_dict:
                try:
                    import requests as py_req
                    sess = py_req.Session()
                    sess.headers.update({
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
                    })
                    sess.get("https://fc.yahoo.com", timeout=4)
                    crumb_res = sess.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=4)
                    if crumb_res.status_code == 200 and crumb_res.text:
                        crumb = crumb_res.text.strip()
                        q_url = f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ticker_symbol}?crumb={crumb}&modules=financialData,defaultKeyStatistics,summaryDetail"
                        qs_res = sess.get(q_url, timeout=5)
                        if qs_res.status_code == 200:
                            q_data = json.loads(qs_res.text)
                            res_list = q_data.get('quoteSummary', {}).get('result', [])
                            if res_list:
                                res_dict = res_list[0]
                except Exception as e:
                    print(f"standard requests crumb fetch note for {ticker_symbol}: {e}")

            if res_dict:
                fin = res_dict.get('financialData', {})
                stat = res_dict.get('defaultKeyStatistics', {})
                sm = res_dict.get('summaryDetail', {})
                def _raw(d, k):
                    v = d.get(k)
                    return v.get('raw') if isinstance(v, dict) else v

                if market_cap is None:
                    market_cap = _raw(sm, 'marketCap') or _raw(stat, 'marketCap')
                if current_price is None:
                    current_price = _raw(fin, 'currentPrice')
                if forward_eps is None:
                    forward_eps = _raw(stat, 'forwardEps')
                if forward_pe is None:
                    forward_pe = _raw(stat, 'forwardPE') or _raw(sm, 'forwardPE')
                if trailing_pe is None:
                    trailing_pe = _raw(sm, 'trailingPE')
                if target_low is None:
                    target_low = _raw(fin, 'targetLowPrice')
                if target_high is None:
                    target_high = _raw(fin, 'targetHighPrice')
                if target_median is None:
                    target_median = _raw(fin, 'targetMedianPrice')
                if target_mean is None:
                    target_mean = _raw(fin, 'targetMeanPrice')
        except Exception:
            pass

    # Tier 1 Fallback: Persistent consensus cache (for tickers on Render Free Tier)
    cached_consensus = _load_consensus_cache(ticker_symbol)
    if not cached_consensus:
        raw_sym = str(ticker_symbol).replace(".NS", "").replace(".BO", "")
        for k in [f"{raw_sym}.NS", f"{raw_sym}.BO", raw_sym]:
            cached_consensus = _load_consensus_cache(k)
            if cached_consensus:
                break

    if cached_consensus:
        if forward_eps is None:
            forward_eps = cached_consensus.get("forward_eps")
        if forward_pe is None:
            forward_pe = cached_consensus.get("forward_pe")
        if trailing_pe is None:
            trailing_pe = cached_consensus.get("trailing_pe")
        if target_low is None:
            target_low = cached_consensus.get("target_low")
        if target_median is None:
            target_median = cached_consensus.get("target_median")
        if target_mean is None:
            target_mean = cached_consensus.get("target_mean")
        if target_high is None:
            target_high = cached_consensus.get("target_high")

    # Tier 2 Fallback: Fundamental Valuation Multiples from BSE Quarterly Earnings
    is_fundamental_projection = False
    sec_data = _LAST_SECURITY_DATA.get(ticker_symbol, {})
    if not sec_data:
        raw_sym = str(ticker_symbol).replace(".NS", "").replace(".BO", "")
        for k, v in _LAST_SECURITY_DATA.items():
            if str(k).replace(".NS", "").replace(".BO", "") == raw_sym:
                sec_data = v
                break

    if current_price is None and sec_data.get('last_price'):
        current_price = sec_data.get('last_price')

    ttm_eps_series = sec_data.get('ttm_eps')
    pe_data_dict = sec_data.get('pe_data')
    eps_df = sec_data.get('eps_df')

    latest_ttm_eps = None
    if ttm_eps_series is not None and hasattr(ttm_eps_series, 'dropna'):
        clean_s = ttm_eps_series.dropna()
        if not clean_s.empty:
            latest_ttm_eps = float(clean_s.iloc[-1])

    # Trailing P/E Calculation
    if trailing_pe is None:
        if current_price and latest_ttm_eps and latest_ttm_eps > 0:
            trailing_pe = round(float(current_price) / float(latest_ttm_eps), 2)
        else:
            trailing_eps = info.get("trailingEps")
            if current_price and trailing_eps:
                try:
                    cp = float(current_price)
                    te = float(trailing_eps)
                    if te > 0:
                        trailing_pe = round(cp / te, 2)
                except Exception:
                    pass

    # Forward EPS Calculation
    if forward_eps is None:
        if latest_ttm_eps and latest_ttm_eps > 0:
            est_growth = 0.12  # Baseline 12% annual expansion
            if eps_df is not None and not eps_df.empty:
                for g_col in ['TTM_YoY_Growth', 'YoY_Growth', 'Growth']:
                    if g_col in eps_df.columns:
                        g_vals = eps_df[g_col].dropna()
                        if len(g_vals) >= 4:
                            med_g = float(g_vals.tail(8).median())
                            est_growth = min(max(med_g / 100.0, -0.10), 0.25)
                            break
            forward_eps = round(latest_ttm_eps * (1.0 + est_growth), 2)
            is_fundamental_projection = True

    # Forward P/E Calculation
    if forward_pe is None and current_price and forward_eps and float(forward_eps) > 0:
        forward_pe = round(float(current_price) / float(forward_eps), 2)

    # Target Prices Calculation from Historical P/E Multiples
    if any(x is None for x in [target_low, target_median, target_mean, target_high]):
        med_pe = None
        low_pe = None
        high_pe = None
        if pe_data_dict:
            med_pe = pe_data_dict.get('median_pe')
            low_pe = pe_data_dict.get('lower_pe')
            high_pe = pe_data_dict.get('upper_pe')
        
        if not med_pe and trailing_pe:
            med_pe = float(trailing_pe)
            low_pe = med_pe * 0.85
            high_pe = med_pe * 1.25

        if med_pe and forward_eps and float(forward_eps) > 0:
            f_eps = float(forward_eps)
            if not low_pe:
                low_pe = med_pe * 0.85
            if not high_pe:
                high_pe = med_pe * 1.25

            calc_median = round(f_eps * med_pe, 2)
            calc_low = round(f_eps * low_pe, 2)
            calc_high = round(f_eps * high_pe, 2)
            calc_mean = round((calc_low + calc_median + calc_high) / 3.0, 2)

            if target_low is None: target_low = calc_low
            if target_median is None: target_median = calc_median
            if target_high is None: target_high = calc_high
            if target_mean is None: target_mean = calc_mean
            is_fundamental_projection = True

    # If all items are None, don't show an empty card
    if all(x is None for x in [market_cap, forward_eps, forward_pe, trailing_pe, target_low, target_high, target_median, target_mean]):
        return ""

    # Formatter helpers
    def fmt_cur(val):
        if val is None or pd.isna(val):
            return "-"
        try:
            return f"₹{float(val):,.2f}"
        except Exception:
            return str(val)

    # Market Cap formatting in Crores
    mcap_str = "-"
    if market_cap is not None and not pd.isna(market_cap):
        try:
            cr_val = float(market_cap) / 1e7
            mcap_str = f"₹{cr_val:,.1f} Cr"
        except Exception:
            mcap_str = str(market_cap)

    # Forward EPS formatting
    fwd_eps_str = "-"
    if forward_eps is not None and not pd.isna(forward_eps):
        try:
            fwd_eps_str = f"₹{float(forward_eps):.2f}"
        except Exception:
            fwd_eps_str = str(forward_eps)

    # Forward P/E formatting
    fwd_pe_str = "-"
    if forward_pe is not None and not pd.isna(forward_pe):
        try:
            fwd_pe_str = f"{float(forward_pe):.2f}x"
        except Exception:
            fwd_pe_str = str(forward_pe)

    # TTM P/E formatting
    ttm_pe_str = "-"
    if trailing_pe is not None and not pd.isna(trailing_pe):
        try:
            ttm_pe_str = f"{float(trailing_pe):.2f}x"
        except Exception:
            ttm_pe_str = str(trailing_pe)

    # Target Prices formatting
    t_mean_str = fmt_cur(target_mean)
    t_median_str = fmt_cur(target_median)
    t_low_str = fmt_cur(target_low)
    t_high_str = fmt_cur(target_high)
    cur_price_str = fmt_cur(current_price)

    upside_badge = ""
    if current_price and target_mean:
        try:
            cp = float(current_price)
            tm = float(target_mean)
            if cp > 0:
                upside_pct = (tm / cp - 1) * 100
                if upside_pct >= 0:
                    upside_badge = f'<span style="color: #34D399; font-weight: 700; font-size: 0.75rem;"><i class="fas fa-arrow-up mr-1"></i>+{upside_pct:.1f}% Upside</span>'
                else:
                    upside_badge = f'<span style="color: #F87171; font-weight: 700; font-size: 0.75rem;"><i class="fas fa-arrow-down mr-1"></i>{upside_pct:.1f}% Downside</span>'
        except Exception:
            pass

    cur_price_sub = f"CMP: {cur_price_str}" if current_price else ""
    if upside_badge:
        cur_price_sub += f" &bull; {upside_badge}"

    badge_label = "Fundamental Projections" if is_fundamental_projection else "Consensus Projections"
    fwd_eps_sub = "Fundamental 12M Forward EPS" if is_fundamental_projection else "Consensus 12M Forward EPS"
    fwd_pe_sub = "Price / Projected 1-Yr EPS" if is_fundamental_projection else "Price / 1-Yr Forward EPS"
    target_header = "Fundamental Target Price Distribution (12-Month Horizon)" if is_fundamental_projection else "Analyst Target Price Distribution (12-Month Horizon)"
    target_median_sub = "Median Multiple" if is_fundamental_projection else "Median Target"
    target_mean_sub = "Multiple Average" if is_fundamental_projection else "Consensus Average"
    target_high_sub = "Bullish Multiple" if is_fundamental_projection else "Bullish Ceiling"

    global _LAST_SECURITY_EXPECTATIONS
    _LAST_SECURITY_EXPECTATIONS[ticker_symbol] = {
        'cmp': current_price,
        'market_cap': market_cap,
        'forward_eps': forward_eps,
        'forward_pe': forward_pe,
        'trailing_pe': trailing_pe,
        'target_low': target_low,
        'target_median': target_median,
        'target_mean': target_mean,
        'target_high': target_high,
        'upside_pct': upside_pct if 'upside_pct' in locals() else None,
    }

    html = f'''
    <div class="card ia-expectations-compact-card" style="background: #0D131F; border: 1px solid rgba(30, 41, 59, 0.8); border-radius: 10px; margin-top: 0px; margin-bottom: 14px; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.3); overflow: hidden;">
      <div class="card-header" style="background: #111928; border-bottom: 1px solid rgba(30, 41, 59, 0.8); padding: 8px 14px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px;">
          <i class="fas fa-crosshairs" style="color: #38BDF8; font-size: 0.9rem;"></i>
          <h4 style="font-size: 0.825rem; font-weight: 700; color: #F8FAFC; margin: 0;">
            Security Profile & Market Expectations ({sname})
          </h4>
          <span style="background: rgba(56, 189, 248, 0.15); color: #38BDF8; border: 1px solid rgba(56, 189, 248, 0.3); padding: 1px 6px; border-radius: 4px; font-size: 0.65rem; font-weight: 700; letter-spacing: 0.05em; text-transform: uppercase;">
            {badge_label}
          </span>
        </div>
        <div style="font-size: 0.72rem; color: #94A3B8; font-family: 'JetBrains Mono', monospace;">
          {cur_price_sub}
        </div>
      </div>

      <div class="card-body" style="padding: 10px 14px;">
        <!-- Top 4 Primary Metric Cards (Compact) -->
        <div class="row" style="margin: 0 -6px;">
          <!-- 1. Market Cap -->
          <div class="col-lg-3 col-sm-6" style="padding: 3px 6px;">
            <div style="background: #090D15; border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 6px; padding: 8px 10px; height: 100%;">
              <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 3px;">
                <span style="font-size: 0.68rem; color: #94A3B8; text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em;">Market Cap</span>
                <i class="fas fa-coins" style="color: #38BDF8; opacity: 0.85; font-size: 0.78rem;"></i>
              </div>
              <div style="font-size: 1.05rem; font-weight: 800; color: #F8FAFC; font-family: 'JetBrains Mono', monospace;">
                {mcap_str}
              </div>
              <div style="font-size: 0.65rem; color: #64748B; margin-top: 2px;">
                Total Capitalization
              </div>
            </div>
          </div>

          <!-- 2. One Year Forward EPS Estimate -->
          <div class="col-lg-3 col-sm-6" style="padding: 3px 6px;">
            <div style="background: #090D15; border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 6px; padding: 8px 10px; height: 100%;">
              <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 3px;">
                <span style="font-size: 0.68rem; color: #94A3B8; text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em;">1-Yr Forward EPS</span>
                <i class="fas fa-chart-line" style="color: #34D399; opacity: 0.85; font-size: 0.78rem;"></i>
              </div>
              <div style="font-size: 1.05rem; font-weight: 800; color: #34D399; font-family: 'JetBrains Mono', monospace;">
                {fwd_eps_str}
              </div>
              <div style="font-size: 0.65rem; color: #64748B; margin-top: 2px;">
                {fwd_eps_sub}
              </div>
            </div>
          </div>

          <!-- 3. Forward P/E -->
          <div class="col-lg-3 col-sm-6" style="padding: 3px 6px;">
            <div style="background: #090D15; border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 6px; padding: 8px 10px; height: 100%;">
              <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 3px;">
                <span style="font-size: 0.68rem; color: #94A3B8; text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em;">Forward P/E</span>
                <i class="fas fa-percentage" style="color: #C084FC; opacity: 0.85; font-size: 0.78rem;"></i>
              </div>
              <div style="font-size: 1.05rem; font-weight: 800; color: #C084FC; font-family: 'JetBrains Mono', monospace;">
                {fwd_pe_str}
              </div>
              <div style="font-size: 0.65rem; color: #64748B; margin-top: 2px;">
                {fwd_pe_sub}
              </div>
            </div>
          </div>

          <!-- 4. TTM P/E -->
          <div class="col-lg-3 col-sm-6" style="padding: 3px 6px;">
            <div style="background: #090D15; border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 6px; padding: 8px 10px; height: 100%;">
              <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 3px;">
                <span style="font-size: 0.68rem; color: #94A3B8; text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em;">TTM P/E</span>
                <i class="fas fa-history" style="color: #FACC15; opacity: 0.85; font-size: 0.78rem;"></i>
              </div>
              <div style="font-size: 1.05rem; font-weight: 800; color: #FACC15; font-family: 'JetBrains Mono', monospace;">
                {ttm_pe_str}
              </div>
              <div style="font-size: 0.65rem; color: #64748B; margin-top: 2px;">
                Price / Trailing 12M EPS
              </div>
            </div>
          </div>
        </div>

        <!-- 4. Analyst Target Prices Corridor Breakdown (Compact) -->
        <div style="margin-top: 8px; padding-top: 8px; border-top: 1px solid rgba(255, 255, 255, 0.06);">
          <div style="font-size: 0.68rem; color: #94A3B8; text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em; margin-bottom: 6px;">
            <i class="fas fa-arrows-alt-h mr-1" style="color: #38BDF8;"></i> {target_header}
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 8px;">
            <!-- Low -->
            <div style="flex: 1; min-width: 120px; background: #090D15; padding: 6px 10px; border-radius: 6px; border-left: 3px solid #F87171;">
              <div style="font-size: 0.65rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Target Low</div>
              <div style="font-size: 0.88rem; font-weight: 700; color: #F87171; font-family: 'JetBrains Mono', monospace; margin: 1px 0;">{t_low_str}</div>
              <div style="font-size: 0.65rem; color: #64748B;">Bearish Floor</div>
            </div>
            <!-- Median -->
            <div style="flex: 1; min-width: 120px; background: #090D15; padding: 6px 10px; border-radius: 6px; border-left: 3px solid #38BDF8;">
              <div style="font-size: 0.65rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Target Median</div>
              <div style="font-size: 0.88rem; font-weight: 700; color: #38BDF8; font-family: 'JetBrains Mono', monospace; margin: 1px 0;">{t_median_str}</div>
              <div style="font-size: 0.65rem; color: #64748B;">{target_median_sub}</div>
            </div>
            <!-- Mean -->
            <div style="flex: 1; min-width: 120px; background: #090D15; padding: 6px 10px; border-radius: 6px; border-left: 3px solid #FACC15;">
              <div style="font-size: 0.65rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Target Mean</div>
              <div style="font-size: 0.88rem; font-weight: 700; color: #FACC15; font-family: 'JetBrains Mono', monospace; margin: 1px 0;">{t_mean_str}</div>
              <div style="font-size: 0.65rem; color: #64748B;">{target_mean_sub}</div>
            </div>
            <!-- High -->
            <div style="flex: 1; min-width: 120px; background: #090D15; padding: 6px 10px; border-radius: 6px; border-left: 3px solid #34D399;">
              <div style="font-size: 0.65rem; color: #94A3B8; font-weight: 600; text-transform: uppercase;">Target High</div>
              <div style="font-size: 0.88rem; font-weight: 700; color: #34D399; font-family: 'JetBrains Mono', monospace; margin: 1px 0;">{t_high_str}</div>
              <div style="font-size: 0.65rem; color: #64748B;">{target_high_sub}</div>
            </div>
          </div>
        </div>
      </div>
    </div>
    '''
    return html


def get_similar_stock(port_df):
    if port_df is None or port_df.empty or port_df.shape[0] < 2 or port_df.shape[1] < 2:
        return pd.DataFrame(columns=["stock", "dist"])

    mini_df = port_df
    mini_ret_df = np.log(mini_df / mini_df.shift(1))
    if len(mini_ret_df.index) > 0:
        mini_ret_df = mini_ret_df.drop(mini_ret_df.index[0])

    if mini_ret_df.empty or mini_ret_df.shape[1] < 2:
        return pd.DataFrame(columns=["stock", "dist"])

    sel_stock_df = mini_ret_df[mini_ret_df.columns[0]]
    stock_univ_df = mini_ret_df.drop([mini_ret_df.columns[0]], axis=1)
    similar_df = pd.DataFrame(columns=["stock", "dist"])

    for count in range(0, stock_univ_df.shape[1]):
        stock = stock_univ_df.columns[count]
        distance = math.sqrt(sum((sel_stock_df - stock_univ_df[stock]) ** 2))
        similar_df.loc[count] = [stock, distance]

    similar_df = similar_df.sort_values(axis=0, by=["dist"])
    return similar_df


def get_beta_port(port_df):
    if port_df is None or port_df.empty or port_df.shape[0] < 2:
        return pd.DataFrame(), [], pd.DataFrame(), pd.DataFrame()

    mini_df = port_df
    mini_ret_df = np.log(mini_df / mini_df.shift(1))
    cov_mtx = mini_ret_df.cov()
    corr_mtx = mini_ret_df.corr()
    if cov_mtx.empty or cov_mtx.shape[0] == 0 or cov_mtx.iloc[0, 0] == 0:
        beta_list = [0] * max(0, port_df.shape[1] - 1)
    else:
        beta_series = cov_mtx.iloc[0] / cov_mtx.iloc[0, 0]
        beta_list = beta_series.tolist()[1:]

    return (cov_mtx, beta_list, corr_mtx, mini_ret_df)


def short_name(long_name):
    if long_name == "index" or long_name == "port":
        return long_name
    resolved_bench = ia_bench.resolve_benchmark_id(str(long_name))
    if resolved_bench in ia_bench.BENCHMARK_BY_ID:
        return ia_bench.get_benchmark_short_label(resolved_bench)
    sym_clean = str(long_name).replace(".NS", "").replace(".BO", "").strip().upper()
    if sym_clean == "TCS":
        return "TATA CONSULTANCY"
    try:
        raw_coname = str(ia_sinfo.stock_name_code_map[long_name][2]).strip()
        coname_words = raw_coname.split()
        if len(coname_words) > 1:
            coname = coname_words[0] + " " + coname_words[1]
        else:
            coname = coname_words[0]
        coname = coname.rstrip(",. ")
        # Avoid chopping words mid-way (e.g. "TATA CONSULTANCY" was cut to 15 chars "TATA CONSULTANC")
        if len(coname) <= 22:
            return coname
        return coname[:22]
    except Exception:
        return str(long_name).replace(".NS", "").replace(".BO", "")[:22]


def change_headers(port_df):
    renamed_df = port_df.copy()
    col_names = renamed_df.columns.tolist()
    new_names = []
    for cname in col_names:
        new_names.append(short_name(cname))

    renamed_df.columns = new_names
    return renamed_df


def get_kmean_cluster(pret_df, ncluster):
    if pret_df is None or pret_df.empty or pret_df.shape[1] <= 1:
        return [], np.zeros((0, 2)), []

    try:
        pret_df.to_excel(ia_sinfo.log_writer, sheet_name="kmean_pret")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    pret_Tdf = pret_df.transpose()
    if len(pret_Tdf.index) > 0:
        pret_Tdf = pret_Tdf.drop([pret_Tdf.index[0]])
    cols = list(range(1, pret_Tdf.shape[1]))
    if len(cols) == 0:
        return [], np.zeros((0, 2)), []
    x = pret_Tdf.iloc[:, cols].fillna(0)

    try:
        x.to_excel(ia_sinfo.log_writer, sheet_name="kmean_x")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    actual_clusters = min(ncluster, max(1, x.shape[0]))
    from sklearn.cluster import KMeans
    from sklearn.manifold import TSNE
    kmeans5 = KMeans(n_clusters=actual_clusters)
    cluster_list = kmeans5.fit_predict(x)
    nlist = []
    for elem in cluster_list:
        nlist.append("Cluster :" + str(elem + 1))

    perplexity_val = min(50, max(1, x.shape[0] - 1))
    tsne = TSNE(n_components=2, verbose=0, perplexity=perplexity_val, max_iter=500)
    try:
        tsne_results = tsne.fit_transform(x)
    except Exception:
        tsne_results = np.zeros((x.shape[0], 2))

    return nlist, tsne_results, cluster_list


def unique_groups(co_score_df, factor):
    unique_group = {}
    if co_score_df is None or co_score_df.empty:
        return unique_group, []

    companies = co_score_df.index.tolist()
    count = len(companies)
    if count == 0:
        return unique_group, []

    max_score = co_score_df.iloc[0][co_score_df.columns[0]]
    if pd.isna(max_score) or max_score == 0:
        max_score = 1

    grp_count = 0
    for row in range(0, count):
        ridx = co_score_df.index[row]
        for col in range(row, count):
            colname = co_score_df.columns[col]
            score = co_score_df.loc[ridx][colname]
            if score > max_score * factor:
                existing = 0
                for grp in list(unique_group.keys()):
                    if colname in unique_group[grp]:
                        existing = 1
                        if ridx == colname:
                            grp_count += 1
                        break
                if existing == 1:
                    continue

                if ridx != colname:
                    try:
                        unique_group[grp_count].append(colname)
                    except Exception:
                        unique_group[grp_count] = [colname]
                else:
                    grp_count += 1
                    unique_group[grp_count] = [colname]

    ug2 = {}
    count = 0
    for grp in list(unique_group.keys()):
        count += 1
        ug2[count] = unique_group[grp]

    unique_group = ug2

    unique_list = []
    for co in companies:
        found = False
        for grp in list(unique_group.keys()):
            if co in unique_group[grp]:
                unique_list.append("Group : " + str(int(grp)))
                found = True
                break
        if not found:
            unique_list.append("Group : 1")

    return unique_group, unique_list


def create_groups(clust_iter_df):
    if clust_iter_df is None or clust_iter_df.empty:
        return []

    companies = clust_iter_df.index.tolist()
    iter_count = clust_iter_df.shape[1]
    co_score_df = pd.DataFrame(index=companies, columns=companies)
    for co in companies:
        for co2 in companies:
            score = 0
            for ic in range(0, iter_count):
                colname = "iter " + str(int(ic))
                if colname in clust_iter_df.columns and (clust_iter_df.loc[co][colname] == clust_iter_df.loc[co2][colname]):
                    score += 1
            co_score_df.loc[co][co2] = score

    try:
        co_score_df.to_excel(ia_sinfo.log_writer, sheet_name="co_score_df")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    ug, clist = unique_groups(co_score_df, 0.69)

    max_len = 0
    for grp in list(ug.keys()):
        if len(ug[grp]) > max_len:
            max_len = len(ug[grp])

    for grp in list(ug.keys()):
        if len(ug[grp]) < max_len:
            for ct in range(len(ug[grp]), max_len):
                ug[grp].append("NA")

    try:
        tdf = pd.DataFrame(ug)
        tdf.to_excel(ia_sinfo.log_writer, sheet_name="iter_cluster")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    return clist


def iterate_clusters(pret_df, no_clusters, no_iteration):
    if pret_df is None or pret_df.empty or pret_df.shape[1] <= 1:
        return pd.DataFrame(), []

    temp_list = pret_df.columns.tolist()
    clust_df = pd.DataFrame(index=temp_list[1:])

    for iter in range(0, no_iteration):
        cluster_list, pca_result, num_clist = get_kmean_cluster(pret_df, no_clusters)
        if len(num_clist) == len(clust_df.index):
            clust_df["iter " + str(int(iter))] = num_clist

    try:
        clust_df.to_excel(ia_sinfo.log_writer, sheet_name="cluster_iter")
        ia_sinfo.log_writer.save()
    except Exception:
        pass

    clust_norm_list = create_groups(clust_df)

    return clust_df, clust_norm_list


def ia_go_treeplot(port_df, title):
    if port_df is None or port_df.empty or port_df.shape[0] < 2 or port_df.shape[1] < 2:
        fig = go.Figure()
        fig.update_layout(title=title + " (Insufficient Data)", paper_bgcolor="#0D131F", font=dict(color="#94A3B8"))
        empty_div = plot(fig, output_type='div', include_plotlyjs=False)
        return (empty_div, empty_div, empty_div)

    port_df = change_headers(port_df)
    cov_df, beta_list, corr_df, pret_df = get_beta_port(port_df)
    port_df = port_df.drop([port_df.columns[0]], axis=1)

    if port_df.empty or len(port_df.columns) == 0:
        fig = go.Figure()
        fig.update_layout(title=title + " (Insufficient Data)", paper_bgcolor="#0D131F", font=dict(color="#94A3B8"))
        empty_div = plot(fig, output_type='div', include_plotlyjs=False)
        return (empty_div, empty_div, empty_div)

    st_series = port_df.iloc[0]
    en_series = port_df.iloc[-1]
    mini_df = pd.DataFrame(columns=["stock", "start", "end", "beta"], index=st_series.index.tolist())
    mini_df["stock"] = st_series.index.tolist()
    mini_df["start"] = st_series.values.tolist()
    mini_df["end"] = en_series.values.tolist()
    mini_df["gain"] = round((mini_df["end"] / mini_df["start"].replace(0, np.nan) - 1) * 100, 1).fillna(0)
    mini_df["gain"] = [str(elem) + " %" for elem in mini_df["gain"].values.tolist()]
    mini_df["beta"] = beta_list if len(beta_list) == len(mini_df) else [0] * len(mini_df)
    cluster_list, pca_result, num_clist = get_kmean_cluster(pret_df, min(7, max(1, len(st_series))))
    cl_iter_df, cl_iter_list = iterate_clusters(pret_df, min(5, max(1, len(st_series))), 29)
    mini_df["sector"] = cl_iter_list if len(cl_iter_list) == len(mini_df) else ["Sector 1"] * len(mini_df)

    ht = 600

    pca_df = pd.DataFrame(pca_result if len(pca_result) == len(st_series) else np.zeros((len(st_series), 2)), columns=["dim1", "dim2"])
    pca_df["stock"] = st_series.index.tolist()
    pca_df["sector"] = cluster_list if len(cluster_list) == len(pca_df) else ["Cluster 1"] * len(pca_df)
    pca_df["size"] = en_series.values.tolist()
    pca_df["size"] = pca_df["size"].fillna(1.0)

    fig_scat = px.scatter(pca_df, x="dim1", y="dim2", size="size", color="sector", hover_name="stock")
    fig_scat.update_layout(autosize=True, height=ht, paper_bgcolor="#0D131F", plot_bgcolor="#090D15", font=dict(color="#F8FAFC"))

    fig = px.treemap(mini_df, path=["sector", "stock", "gain"], values="end", color="beta",
                     color_continuous_scale='RdBu_r')
    fig.update_layout(autosize=True, height=ht, paper_bgcolor="#0D131F", font=dict(color="#F8FAFC"))

    if not corr_df.empty:
        corr_df["cmean"] = corr_df.mean(axis=1)
        rmean = corr_df.mean(axis=0)
        corr_df.loc["rmean"] = rmean.values.tolist()
        corr_df = corr_df.sort_values(axis=0, by=["cmean"])
        corr_df = corr_df.sort_values(axis=1, by=["rmean"])
        fig_corr = go.Figure()
        fig_corr.add_trace(go.Heatmap(z=corr_df.values, x=corr_df.index.values, y=corr_df.columns.values, colorscale='Viridis'))
        fig_corr.update_layout(autosize=True, height=max(400, corr_df.shape[0] * 32), paper_bgcolor="#0D131F", font=dict(color="#F8FAFC"))
    else:
        fig_corr = go.Figure()

    return (plot(fig, output_type='div', include_plotlyjs=False), plot(fig_corr, output_type='div', include_plotlyjs=False), plot(fig_scat, output_type='div', include_plotlyjs=False))


def ia_go_graph(prices_df, mode, m2, y_scale, title, pe_data=None, benchmark_spec=None):
    if prices_df is None or prices_df.empty or len(prices_df.columns) == 0 or len(prices_df) == 0:
        fig = go.Figure()
        fig.update_layout(title=title + " (No Data Available)", paper_bgcolor="#0D131F", font=dict(color="#94A3B8"))
        return plot(fig, output_type='div', include_plotlyjs=False)

    has_phase = (len(prices_df.columns) > 1 and prices_df.columns[-1] == 'Phase')
    price_cols = prices_df.columns[0:-1] if has_phase else prices_df.columns
    eval_cols = [c for c in price_cols if not str(c).startswith("RelVal ")]

    try:
        mx = 100
        mn = 1
        if len(eval_cols) > 0:
            first_series = prices_df[eval_cols[0]].dropna()
            if len(first_series) > 0:
                mx = np.nanmax(first_series)
                mn = np.nanmin(first_series)
            for col in eval_cols[1:]:
                col_series = prices_df[col].dropna()
                if len(col_series) > 0:
                    mx = max(np.nanmax(col_series), mx)
                    mn = min(np.nanmin(col_series), mn)
    except Exception:
        mx = 100
        mn = 1

    if np.isnan(mx) or mx <= 0:
        mx = 100
    if np.isnan(mn) or mn <= 0:
        mn = 1

    # Extract composite pe_data if passed (for dual security comparison)
    pe1 = pe_data.get('pe1', pe_data) if isinstance(pe_data, dict) else None
    pe2 = pe_data.get('pe2') if isinstance(pe_data, dict) else None
    sname1 = pe_data.get('sname1') if isinstance(pe_data, dict) else None
    sname2 = pe_data.get('sname2') if isinstance(pe_data, dict) else None

    has_pe = False
    if isinstance(pe_data, dict):
        if 'daily_pe' in pe_data and pe_data['daily_pe'] is not None and not pe_data['daily_pe'].empty:
            has_pe = True
        elif pe1 and isinstance(pe1, dict) and 'daily_pe' in pe1 and pe1['daily_pe'] is not None and not pe1['daily_pe'].empty:
            has_pe = True
        elif pe2 and isinstance(pe2, dict) and 'daily_pe' in pe2 and pe2['daily_pe'] is not None and not pe2['daily_pe'].empty:
            has_pe = True

    has_secondary = (m2 == 1 or m2 == 0)
    has_peg = False
    if has_pe:
        if 'daily_peg_plot' in pe_data and pe_data['daily_peg_plot'] is not None and not pe_data['daily_peg_plot'].dropna().empty:
            has_peg = True
        elif pe1 and isinstance(pe1, dict) and 'daily_peg_plot' in pe1 and pe1['daily_peg_plot'] is not None and not pe1['daily_peg_plot'].dropna().empty:
            has_peg = True
        elif pe2 and isinstance(pe2, dict) and 'daily_peg_plot' in pe2 and pe2['daily_peg_plot'] is not None and not pe2['daily_peg_plot'].dropna().empty:
            has_peg = True

    if has_pe:
        fig = make_subplots(
            rows=2, cols=1,
            shared_xaxes=True,
            vertical_spacing=0.04,
            row_heights=[0.60, 0.40] if has_peg else [0.65, 0.35],
            specs=[[{"secondary_y": has_secondary}], [{"secondary_y": has_peg}]]
        )
    else:
        fig = go.Figure()

    def _add_primary_trace(trace):
        if has_pe:
            fig.add_trace(trace, row=1, col=1, secondary_y=False)
        else:
            fig.add_trace(trace)

    def _add_relval_trace(trace):
        if has_pe:
            fig.add_trace(trace, row=1, col=1, secondary_y=True)
        else:
            trace.yaxis = "y2"
            fig.add_trace(trace)

    def _round_plot_vals(vals, decimals=2):
        try:
            return np.round(np.asarray(vals, dtype=float), decimals)
        except Exception:
            return vals

    # Contrast shading during bear/recession cycles (compressed to step boundaries)
    if mode == 1 and has_phase and len(prices_df.index) > 0:
        p_arr = np.asarray(prices_df['Phase'].fillna(0).values, dtype=float)
        n_ph = len(p_arr)
        if n_ph > 2:
            edge_mask = np.zeros(n_ph, dtype=bool)
            edge_mask[0] = True
            edge_mask[-1] = True
            edge_mask[1:] |= (p_arr[1:] != p_arr[:-1])
            edge_mask[:-1] |= (p_arr[:-1] != p_arr[1:])
            ph_x = prices_df.index[edge_mask]
            ph_y = np.round(mx * 1.05, 0) * p_arr[edge_mask]
        else:
            ph_x = prices_df.index
            ph_y = np.round(mx * 1.05, 0) * p_arr
        _add_primary_trace(go.Scatter(
            x=ph_x,
            y=ph_y,
            line=dict(color='rgba(244, 63, 94, 0.28)', width=1, dash='dot'),
            fill='tozeroy',
            fillcolor='rgba(244, 63, 94, 0.12)',
            mode='lines',
            name='Bear Phase / Downturn',
            showlegend=(m2 == 1 or m2 == 0),
            hoverinfo='skip',
            hovertemplate=None
        ))

    COLOR_BENCHMARK = "#38BDF8"  # Electric Sky Blue for Market Index
    COLOR_STOCK = "#FACC15"      # Radiant Yellow for Primary Stock Price
    COLOR_STOCK2 = "#10B981"     # Emerald Green for Secondary Stock Price
    COLOR_RELVAL = "#FB923C"     # Vivid Warm Tangerine for Primary Relative Value
    COLOR_RELVAL2 = "#F472B6"    # Soft Rose for Secondary Relative Value
    COLOR_RELVAL_PAIR = "#A78BFA" # Vivid Lavender for Primary vs Secondary Relative Value
    COLOR_PE = "#C084FC"         # Soft Violet for Primary TTM P/E
    COLOR_PE2 = "#F59E0B"        # Warm Amber for Secondary TTM P/E
    COLOR_PEG = "#2DD4BF"        # Teal for Primary PEG
    COLOR_PEG2 = "#EC4899"       # Pink for Secondary PEG
    palette = ["#0E8CE4", "#10B981", "#38BDF8", "#F59E0B", "#A855F7", "#EC4899", "#E2E8F0"]

    if m2 == 1:
        rel_cols = [c for c in price_cols if str(c).startswith("RelVal ")]
        asset_cols = [c for c in price_cols if not str(c).startswith("RelVal ")]

        distinct_bases = []
        for c in asset_cols:
            b = c.rsplit(' ', 1)[0] if ' ' in str(c) else str(c)
            if b not in distinct_bases:
                distinct_bases.append(b)
        num_assets = max(1, len(distinct_bases))

        # Relative performance across cycles: Blue for Benchmark, Yellow for Primary, Green for Secondary
        bench_disp_m1 = (benchmark_spec or {}).get("short_label") or (short_name(distinct_bases[0]) if distinct_bases else "Benchmark")
        for ctr, col in enumerate(asset_cols):
            asset_idx = ctr % num_assets
            base_col = col.rsplit(' ', 1)[0] if ' ' in str(col) else str(col)
            cycle_idx = col.rsplit(' ', 1)[1] if ' ' in str(col) else str(ctr // num_assets)
            display_name = short_name(base_col)

            if asset_idx == 0:
                cur_color = COLOR_BENCHMARK
                group_name = f"Benchmark ({display_name})"
            elif asset_idx == 1:
                cur_color = COLOR_STOCK
                group_name = f"Stock ({display_name})" if num_assets > 2 else "Stock Price"
            else:
                cur_color = COLOR_STOCK2
                group_name = f"Stock ({display_name})"

            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            _add_primary_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 2),
                line=dict(color=cur_color, width=2.2),
                mode='lines',
                name=display_name,
                legendgroup=group_name,
                showlegend=(ctr < num_assets),
                hovertemplate="%{fullData.name}: %{y:.1f}<extra></extra>"
            ))

        # Relative Value: Stock / Benchmark ratio & Primary vs Secondary (disabled by default, enabled on click)
        seen_rel_groups = set()
        for r_idx, col in enumerate(rel_cols):
            cycle_idx = col.rsplit(' ', 1)[1] if ' ' in str(col) else str(r_idx)
            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            is_sec = False
            is_pair = False
            if len(distinct_bases) >= 3:
                s1_disp = short_name(distinct_bases[1])
                s2_disp = short_name(distinct_bases[2])
                if f"vs {s2_disp}" in str(col) or " vs " in str(col):
                    is_pair = True
                    r_color = COLOR_RELVAL_PAIR
                    rel_label = f"Relative Value ({s1_disp} / {s2_disp})"
                    grp_name = f"RelVal {s1_disp} vs {s2_disp}"
                elif s2_disp in str(col):
                    is_sec = True
                    r_color = COLOR_RELVAL2
                    rel_label = f"Relative Value ({s2_disp} / {bench_disp_m1})"
                    grp_name = f"RelVal {s2_disp}"
                else:
                    r_color = COLOR_RELVAL
                    rel_label = f"Relative Value ({s1_disp} / {bench_disp_m1})"
                    grp_name = f"RelVal {s1_disp}"
            else:
                rel_label = f"Relative Value (Stock / {bench_disp_m1})"
                grp_name = "Relative Value"
                r_color = COLOR_RELVAL

            show_leg = (grp_name not in seen_rel_groups)
            seen_rel_groups.add(grp_name)

            _add_relval_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 3),
                line=dict(color=r_color, width=2.2),
                mode='lines',
                name=rel_label,
                legendgroup=grp_name,
                showlegend=show_leg,
                visible="legendonly",
                hovertemplate="%{fullData.name}: %{y:.2f}x<extra></extra>"
            ))

    elif m2 == "r":
        for col in price_cols:
            col_spec = benchmark_spec or ia_bench.get_benchmark_spec(col)
            display_name = col_spec.get("short_label") or short_name(col)
            unit = col_spec.get("unit", "pts")
            if unit == "₹":
                bench_hover = "%{fullData.name}: ₹%{y:,.2f}<extra></extra>"
            elif str(unit).startswith("₹"):
                bench_hover = "%{fullData.name}: ₹%{y:,.2f} (" + str(unit) + ")<extra></extra>"
            elif "USD" in str(unit):
                bench_hover = "%{fullData.name}: USD %{y:,.2f} (" + str(unit) + ")<extra></extra>"
            else:
                bench_hover = "%{fullData.name}: %{y:,.2f} " + str(unit) + "<extra></extra>"

            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            _add_primary_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 2),
                line=dict(color=COLOR_BENCHMARK, width=2.2),
                mode='lines',
                name=display_name,
                hovertemplate=bench_hover
            ))

    elif m2 == "b":
        for col in price_cols:
            display_name = short_name(col)
            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            _add_primary_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 2),
                line=dict(color=COLOR_STOCK, width=2.2),
                mode='lines',
                name=display_name,
                hovertemplate="%{fullData.name}: ₹%{y:,.2f}<extra></extra>"
            ))

    elif m2 == 0:
        for ctr, col in enumerate(price_cols):
            if ctr == 0:
                cur_color = COLOR_BENCHMARK
            elif ctr == 1:
                cur_color = COLOR_STOCK
            elif ctr == 2:
                cur_color = COLOR_STOCK2
            else:
                cur_color = palette[ctr % len(palette)]

            display_name = short_name(col)
            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            _add_primary_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 2),
                line=dict(color=cur_color, width=2.2),
                mode='lines',
                name=display_name,
                hovertemplate="%{fullData.name}: %{y:.1f}<extra></extra>"
            ))

        if len(price_cols) >= 2:
            bench_disp_m0 = (benchmark_spec or {}).get("short_label") or short_name(price_cols[0])
            rel_series1 = (prices_df[price_cols[1]] / prices_df[price_cols[0]].replace(0, np.nan)).dropna()
            if not rel_series1.empty:
                sname1_disp = short_name(price_cols[1])
                rel_title1 = f"Relative Value ({sname1_disp} / {bench_disp_m0})" if len(price_cols) >= 3 else f"Relative Value (Stock / {bench_disp_m0})"

                _add_relval_trace(go.Scatter(
                    x=rel_series1.index,
                    y=_round_plot_vals(rel_series1.values, 3),
                    line=dict(color=COLOR_RELVAL, width=2.2),
                    mode='lines',
                    name=rel_title1,
                    visible="legendonly",
                    hovertemplate="%{fullData.name}: %{y:.2f}x<extra></extra>"
                ))

        if len(price_cols) >= 3:
            bench_disp_m0 = (benchmark_spec or {}).get("short_label") or short_name(price_cols[0])
            rel_series2 = (prices_df[price_cols[2]] / prices_df[price_cols[0]].replace(0, np.nan)).dropna()
            if not rel_series2.empty:
                sname2_disp = short_name(price_cols[2])
                rel_title2 = f"Relative Value ({sname2_disp} / {bench_disp_m0})"

                _add_relval_trace(go.Scatter(
                    x=rel_series2.index,
                    y=_round_plot_vals(rel_series2.values, 3),
                    line=dict(color=COLOR_RELVAL2, width=2.2),
                    mode='lines',
                    name=rel_title2,
                    visible="legendonly",
                    hovertemplate="%{fullData.name}: %{y:.2f}x<extra></extra>"
                ))

            # Relative Value: Primary Security vs Secondary Security
            rel_series_pair = (prices_df[price_cols[1]] / prices_df[price_cols[2]].replace(0, np.nan)).dropna()
            if not rel_series_pair.empty:
                rel_title_pair = f"Relative Value ({sname1_disp} / {sname2_disp})"

                _add_relval_trace(go.Scatter(
                    x=rel_series_pair.index,
                    y=_round_plot_vals(rel_series_pair.values, 3),
                    line=dict(color=COLOR_RELVAL_PAIR, width=2.2),
                    mode='lines',
                    name=rel_title_pair,
                    visible="legendonly",
                    hovertemplate="%{fullData.name}: %{y:.2f}x<extra></extra>"
                ))

    else:
        for ctr, col in enumerate(price_cols):
            cur_color = COLOR_BENCHMARK if ctr == 0 else (COLOR_STOCK if ctr == 1 else palette[ctr % len(palette)])
            display_name = short_name(col)
            col_series = prices_df[col].dropna()
            if col_series.empty:
                continue

            _add_primary_trace(go.Scatter(
                x=col_series.index,
                y=_round_plot_vals(col_series.values, 2),
                line=dict(color=cur_color, width=2.2),
                mode='lines',
                name=display_name,
                hovertemplate="%{fullData.name}: ₹%{y:,.2f}<extra></extra>"
            ))

    # Row 2 Valuation Corridor & Multiple Traces
    if has_pe:
        p_dict1 = pe1 if (pe1 and 'daily_pe' in pe1) else (pe_data if 'daily_pe' in pe_data else None)
        p_dict2 = pe2 if (pe2 and 'daily_pe' in pe2) else None
        sn1 = sname1 or "Stock"
        sn2 = sname2 or "Secondary Stock"

        def _align_series(s):
            if s is None or s.empty:
                return pd.Series(dtype=float)
            s = s.copy()
            target_idx = prices_df.index
            if target_idx.tz is not None:
                if s.index.tz is None:
                    try:
                        s.index = s.index.tz_localize(target_idx.tz)
                    except Exception:
                        s.index = pd.to_datetime(s.index).tz_localize(target_idx.tz)
                else:
                    s.index = s.index.tz_convert(target_idx.tz)
            else:
                if s.index.tz is not None:
                    s.index = s.index.tz_localize(None)
            return s.reindex(target_idx, method='ffill').bfill().dropna()

        # Primary Security P/E Corridor / Line
        if p_dict1:
            pe_series1 = _align_series(p_dict1.get("daily_pe"))
            if not pe_series1.empty:
                med_pe1 = p_dict1.get("median_pe")
                up_pe1 = p_dict1.get("upper_pe")
                lo_pe1 = p_dict1.get("lower_pe")

                # Single stock mode: render full +-1 SD corridor band (2-point span)
                if not p_dict2 and up_pe1 is not None and lo_pe1 is not None and len(pe_series1) >= 2:
                    band_x = [pe_series1.index[0], pe_series1.index[-1]]
                    fig.add_trace(go.Scatter(
                        x=band_x,
                        y=[round(float(up_pe1), 2), round(float(up_pe1), 2)],
                        line=dict(color="rgba(244, 63, 94, 0.45)", width=1, dash="dash"),
                        mode="lines",
                        name="+1 SD (Overvalued Band)",
                        showlegend=False,
                        hoverinfo="skip"
                    ), row=2, col=1, secondary_y=False if has_peg else None)

                    fig.add_trace(go.Scatter(
                        x=band_x,
                        y=[round(float(lo_pe1), 2), round(float(lo_pe1), 2)],
                        line=dict(color="rgba(52, 211, 153, 0.45)", width=1, dash="dash"),
                        fill='tonexty',
                        fillcolor='rgba(56, 189, 248, 0.05)',
                        mode="lines",
                        name="-1 SD (Undervalued Band)",
                        showlegend=False,
                        hoverinfo="skip"
                    ), row=2, col=1, secondary_y=False if has_peg else None)

                # Primary Median PE Reference Line
                if med_pe1 is not None and not np.isnan(med_pe1) and len(pe_series1) >= 2:
                    med1_r = round(float(med_pe1), 2)
                    fig.add_trace(go.Scatter(
                        x=[pe_series1.index[0], pe_series1.index[-1]],
                        y=[med1_r, med1_r],
                        line=dict(color="#C084FC" if p_dict2 else "#94A3B8", width=1.5, dash="dot"),
                        mode="lines",
                        name=f"[{sn1}] Median P/E ({med_pe1:.1f}x)" if p_dict2 else f"Median P/E ({med_pe1:.1f}x)",
                        showlegend=bool(p_dict2),
                        hovertemplate="%{fullData.name}: %{y:.1f}x<extra></extra>"
                    ), row=2, col=1, secondary_y=False if has_peg else None)

                # Primary TTM P/E Line
                fig.add_trace(go.Scatter(
                    x=pe_series1.index,
                    y=_round_plot_vals(pe_series1.values, 2),
                    line=dict(color=COLOR_PE, width=2.2),
                    mode="lines",
                    name=f"[{sn1}] TTM P/E" if p_dict2 else "TTM P/E Ratio",
                    hovertemplate="%{fullData.name}: %{y:.1f}x<extra></extra>"
                ), row=2, col=1, secondary_y=False if has_peg else None)

        # Secondary Security P/E Line
        if p_dict2:
            pe_series2 = _align_series(p_dict2.get("daily_pe"))
            if not pe_series2.empty:
                med_pe2 = p_dict2.get("median_pe")
                if med_pe2 is not None and not np.isnan(med_pe2) and len(pe_series2) >= 2:
                    med2_r = round(float(med_pe2), 2)
                    fig.add_trace(go.Scatter(
                        x=[pe_series2.index[0], pe_series2.index[-1]],
                        y=[med2_r, med2_r],
                        line=dict(color=COLOR_PE2, width=1.5, dash="dot"),
                        mode="lines",
                        name=f"[{sn2}] Median P/E ({med_pe2:.1f}x)",
                        showlegend=True,
                        hovertemplate="%{fullData.name}: %{y:.1f}x<extra></extra>"
                    ), row=2, col=1, secondary_y=False if has_peg else None)

                fig.add_trace(go.Scatter(
                    x=pe_series2.index,
                    y=_round_plot_vals(pe_series2.values, 2),
                    line=dict(color=COLOR_PE2, width=2.2),
                    mode="lines",
                    name=f"[{sn2}] TTM P/E",
                    hovertemplate="%{fullData.name}: %{y:.1f}x<extra></extra>"
                ), row=2, col=1, secondary_y=False if has_peg else None)

        # TTM PEG Ratio (Dual-Axis Sub-chart in Row 2)
        if has_peg:
            ref_idx = prices_df.index
            # PEG = 1.0 (Fair Value) reference line (2-point span)
            if len(ref_idx) >= 2:
                fig.add_trace(go.Scatter(
                    x=[ref_idx[0], ref_idx[-1]],
                    y=[1.0, 1.0],
                    line=dict(color="rgba(45, 212, 191, 0.45)", width=1.2, dash="dash"),
                    mode="lines",
                    name="PEG = 1.0 (Fair Value)",
                    showlegend=False,
                    hoverinfo="skip"
                ), row=2, col=1, secondary_y=True)

            if p_dict1 and p_dict1.get("daily_peg_plot") is not None:
                peg_s1 = _align_series(p_dict1.get("daily_peg_plot"))
                if not peg_s1.empty:
                    med_peg1 = p_dict1.get("median_peg")
                    if med_peg1 is None and not peg_s1.empty:
                        med_peg1 = float(peg_s1.median())
                    if not p_dict2 and med_peg1 is not None and not np.isnan(med_peg1) and len(peg_s1) >= 2:
                        mpg1_r = round(float(med_peg1), 2)
                        fig.add_trace(go.Scatter(
                            x=[peg_s1.index[0], peg_s1.index[-1]],
                            y=[mpg1_r, mpg1_r],
                            line=dict(color="#5EEAD4", width=1.5, dash="dot"),
                            mode="lines",
                            name=f"Median TTM PEG ({med_peg1:.2f}x)",
                            showlegend=False,
                            hovertemplate="%{fullData.name}: %{y:.2f}<extra></extra>"
                        ), row=2, col=1, secondary_y=True)

                    fig.add_trace(go.Scatter(
                        x=peg_s1.index,
                        y=_round_plot_vals(peg_s1.values, 2),
                        line=dict(color=COLOR_PEG, width=2.0),
                        mode="lines",
                        name=f"[{sn1}] TTM PEG" if p_dict2 else "TTM PEG Ratio",
                        hovertemplate="%{fullData.name}: %{y:.2f}<extra></extra>"
                    ), row=2, col=1, secondary_y=True)

            if p_dict2 and p_dict2.get("daily_peg_plot") is not None:
                peg_s2 = _align_series(p_dict2.get("daily_peg_plot"))
                if not peg_s2.empty:
                    fig.add_trace(go.Scatter(
                        x=peg_s2.index,
                        y=_round_plot_vals(peg_s2.values, 2),
                        line=dict(color=COLOR_PEG2, width=2.0),
                        mode="lines",
                        name=f"[{sn2}] TTM PEG",
                        hovertemplate="%{fullData.name}: %{y:.2f}<extra></extra>"
                    ), row=2, col=1, secondary_y=True)

    try:
        if y_scale == "log":
            low_r = math.log(max(0.01, round(mn * .95, 2)), 10)
            high_r = math.log(max(0.02, round(mx * 1.05, 2)), 10)
            y_range = [low_r, high_r]
        else:
            y_range = [round(mn * .95, 2), round(mx * 1.05, 2)]
    except Exception:
        y_range = None

    if has_pe:
        fig.update_layout(
            autosize=True,
            height=580,
            paper_bgcolor="#0D131F",
            plot_bgcolor="#090D15",
            font=dict(color="#F8FAFC", family="Plus Jakarta Sans, sans-serif"),
            title=dict(text=title, font=dict(color="#F8FAFC", size=13), x=0.01, y=0.98),
            showlegend=True,
            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.02,
                xanchor="left",
                x=0.01,
                font=dict(color="#94A3B8", size=10, family="JetBrains Mono, monospace")
            ),
            hoverlabel=dict(
                bgcolor="rgba(15, 23, 42, 0.78)",
                bordercolor="rgba(148, 163, 184, 0.3)",
                font=dict(size=11, color="#e2e8f0", family="Plus Jakarta Sans, sans-serif")
            ),
            margin=dict(l=35, r=40, t=65, b=35),
            hovermode="x unified"
        )
        y1_cfg = dict(mirror=True, type=y_scale, gridcolor="rgba(30, 41, 59, 0.7)", zerolinecolor="#1E293B")
        if y_range is not None:
            y1_cfg["range"] = y_range
        fig.update_yaxes(y1_cfg, row=1, col=1, secondary_y=False)

        if has_secondary:
            fig.update_yaxes(
                title=dict(text="Relative Value (Ratio)", font=dict(color=COLOR_RELVAL, size=11, family="Plus Jakarta Sans, sans-serif")),
                showgrid=False,
                zeroline=False,
                type="linear",
                rangemode="nonnegative",
                tickfont=dict(color=COLOR_RELVAL, size=10, family="JetBrains Mono, monospace"),
                row=1, col=1, secondary_y=True
            )

        # Calculate default ceiling for TTM P/E to avoid wasting space on extreme spikes
        pe_max = 0
        if p_dict1 and "daily_pe" in p_dict1 and p_dict1["daily_pe"] is not None:
            s1 = p_dict1["daily_pe"].dropna()
            if not s1.empty:
                pe_max = max(pe_max, float(s1.max()))
        if p_dict2 and "daily_pe" in p_dict2 and p_dict2["daily_pe"] is not None:
            s2 = p_dict2["daily_pe"].dropna()
            if not s2.empty:
                pe_max = max(pe_max, float(s2.max()))

        if pe_max > 150:
            pe_range = [0, 150]
        elif pe_max > 0:
            pe_range = [0, min(150, max(30, math.ceil(pe_max * 1.15 / 10) * 10))]
        else:
            pe_range = [0, 150]

        if has_peg:
            fig.update_yaxes(
                title=dict(text="TTM P/E", font=dict(color=COLOR_PE, size=11, family="Plus Jakarta Sans, sans-serif")),
                mirror=True,
                gridcolor="rgba(30, 41, 59, 0.7)",
                zerolinecolor="#1E293B",
                rangemode="tozero",
                range=pe_range,
                tickfont=dict(color=COLOR_PE, size=10, family="JetBrains Mono, monospace"),
                row=2, col=1, secondary_y=False
            )
            fig.update_yaxes(
                title=dict(text="TTM PEG", font=dict(color="#2DD4BF", size=11, family="Plus Jakarta Sans, sans-serif")),
                showgrid=False,
                zeroline=False,
                type="linear",
                rangemode="nonnegative",
                tickfont=dict(color="#2DD4BF", size=10, family="JetBrains Mono, monospace"),
                row=2, col=1, secondary_y=True
            )
        else:
            fig.update_yaxes(
                title=dict(text="TTM P/E", font=dict(color=COLOR_PE, size=11, family="Plus Jakarta Sans, sans-serif")),
                mirror=True,
                gridcolor="rgba(30, 41, 59, 0.7)",
                zerolinecolor="#1E293B",
                rangemode="tozero",
                range=pe_range,
                tickfont=dict(color=COLOR_PE, size=10, family="JetBrains Mono, monospace"),
                row=2, col=1
            )
        fig.update_xaxes(mirror=True, gridcolor="rgba(30, 41, 59, 0.7)", zerolinecolor="#1E293B", showticklabels=False, row=1, col=1)
        fig.update_xaxes(mirror=True, gridcolor="rgba(30, 41, 59, 0.7)", zerolinecolor="#1E293B", row=2, col=1)

    else:
        yaxis_cfg = dict(
            mirror=True,
            type=y_scale,
            gridcolor="rgba(30, 41, 59, 0.7)",
            zerolinecolor="#1E293B"
        )
        if m2 == "r" and benchmark_spec:
            b_unit = benchmark_spec.get("unit", "pts")
            b_label = benchmark_spec.get("short_label") or benchmark_spec.get("label") or "Level"
            yaxis_cfg["title"] = dict(
                text=f"{b_label} ({b_unit})",
                font=dict(color="#94A3B8", size=11, family="Plus Jakarta Sans, sans-serif")
            )
        if y_range is not None:
            yaxis_cfg["range"] = y_range

        fig.update_layout(
            autosize=True,
            height=500,
            paper_bgcolor="#0D131F",
            plot_bgcolor="#090D15",
            hovermode="x unified",
            hoverlabel=dict(
                bgcolor="rgba(15, 23, 42, 0.78)",
                bordercolor="rgba(148, 163, 184, 0.3)",
                font=dict(size=11, color="#e2e8f0", family="Plus Jakarta Sans, sans-serif")
            ),
            font=dict(color="#F8FAFC", family="Plus Jakarta Sans, sans-serif"),
            title=dict(text=title, font=dict(color="#F8FAFC", size=13), x=0.01, y=0.98),
            showlegend=True,
            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.02,
                xanchor="left",
                x=0.01,
                font=dict(color="#94A3B8", size=11, family="JetBrains Mono, monospace")
            ),
            margin=dict(l=30, r=40, t=65, b=35),
            yaxis=yaxis_cfg,
            yaxis2=dict(
                title=dict(text="Relative Value (Ratio)", font=dict(color=COLOR_RELVAL, size=11, family="Plus Jakarta Sans, sans-serif")),
                overlaying="y",
                side="right",
                type="linear",
                rangemode="nonnegative",
                showgrid=False,
                zeroline=False,
                tickfont=dict(color=COLOR_RELVAL, size=10, family="JetBrains Mono, monospace")
            )
        )
        fig.update_xaxes(mirror=True, gridcolor="rgba(30, 41, 59, 0.7)", zerolinecolor="#1E293B")

    return plot(fig, output_type='div', include_plotlyjs=False)


def ia_st2tk(stock_list):
    master_dict = {"NIFTY50": "^NSEI",
                   "SENSEX": "^BSESN",

                   "AJANTA PHARMA": "AJANTPHARM.NS",
                   "ASIAN PAINTS": "ASIANPAINT.NS",
                   "BANDHAN BK": "BANDHANBNK.NS",
                   "BLUEDART": "BLUEDART.NS",
                   "CADILA HEALTH": "CADILAHC.NS",
                   "CASTROL IND": "CASTROLIND.NS",
                   "CRISIL": "CRISIL.NS",
                   "DIVIS LAB": "DIVISLAB.NS",
                   "DR LAL PATH": "LALPATHLAB.NS",
                   "EICHER MOT": "EICHERMOT.NS",
                   "HCL TECH": "HCLTECH.NS",
                   "HDFC BK": "HDFCBANK.NS",
                   "HDFC LIFE": "HDFCLIFE.NS",
                   "ICICI LOMBARD": "ICICIGI.NS",
                   "INDUSIND BK": "INDUSINDBK.NS",
                   "INFO EDGE": "NAUKRI.NS",
                   "INFOSYS": "INFY.NS",
                   "ITC": "ITC.NS",
                   "JUBI FOOD": "JUBLFOOD.NS",
                   "LT INFOTECH": "LTI.NS",
                   "LIC HOUSING": "LICHSGFIN.NS",
                   "LUPIN": "LUPIN.NS",
                   "MARUTI": "MARUTI.NS",
                   "MOTHERSON": "MOTHERSUMI.NS",
                   "PAGE IND": "PAGEIND.NS",
                   "SHREE CEM": "SHREECEM.NS",
                   "SUN PHARMA": "SUNPHARMA.NS",
                   "TCS": "TCS.NS",
                   "TATA MOT": "TATAMOTORS.NS",
                   "TITAN": "TITAN.NS",
                   "ULTRATECH": "ULTRACEMCO.NS",
                   "UNITED SPIRITS": "MCDOWELL-N.NS",
                   "UTI AMC": "UTIAMC.NS",
                   "VMART": "VMART.NS",

                   }

    ticker_list = []

    for stock in stock_list:

        try:
            ticker_list.append(master_dict[stock])
        except:
            ticker_list.append("ERR: Ticker not found")

    return ticker_list


SL = ["^NSEI", "ITC.NS"]
#SL = ["^NSEI"]
# SL = ["^NSEI", "BANDHANBNK.NS", "ITC.NS"]
stdate = dt.date(2019, 12, 31)
endate = dt.date(2021, 5, 4)

#fname = r"D:\Backup\Rohit\Work\New Technologies\Cookie Can Portfolio\Black Dashboard\black-dashboard-django\Portfolio Template.xlsx"
#ccan_port_df = pd.read_excel(fname, sheet_name="Portfolio", engine="openpyxl")
#ccan_port_df = ccan_port_df.loc[ccan_port_df['company'] != "x"]
#ccan_port_df = ccan_port_df[ccan_port_df['company'].notna()]

#cl_fname = r"D:\Backup\Rohit\Work\New Technologies\Cookie Can Portfolio\Black Dashboard\black-dashboard-django\app\data_monitor.xlsx"
#cluster_df = pd.read_excel(cl_fname, sheet_name="cluster_iter", engine="openpyxl")
#cluster_df.index = cluster_df[cluster_df.columns[0]].tolist()
#cluster_df = cluster_df.drop([cluster_df.columns[0]], axis=1)
#create_groups(cluster_df)
#ia_plot_port_prices(SL, stdate, endate, "log", ccan_port_df)
# ia_plot_similar_stocks(SL,stdate,endate)
# ia_plot_similar_stocks(SL,stdate,endate, "log", ccan_port_df)
# df, ignore1, ignore2 = ia_get_prices(SL,stdate,endate)
#ia_plot_prices(SL, stdate, endate, "log")
# cycles = ia_get_cycle_dates(df, 0.25)
# ia_calc_risk_metrics(df, cycles)

#ia_get_financials("ITC.NS", "bse", stdate, endate)

# pdf = ia_get_prices(SL, stdate, endate,"xxx" )
# list1 = ia_get_cycle_dates(pdf,0.25)
# print(list1)
# https://towardsdatascience.com/visualization-with-plotly-express-comprehensive-guide-eb5ee4b50b57
# https://towardsdatascience.com/visualization-with-plotly-express-comprehensive-guide-eb5ee4b50b57

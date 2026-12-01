/**
 * InvestAide — Captain Quirk Client Controller (`captain-quirk.js`)
 * =================================================================
 * Orchestrates:
 *   1. Automatic activation when charts finish rendering.
 *   2. Floating Co-Pilot Action Tab & Slide-Over Drawer for chart browsing.
 *   3. Ticker-locked caching to prevent insights from disappearing during pan/zoom.
 *   4. Calling POST /api/captain-quirk/analyze/ with BYOK headers.
 *   5. Synchronized dual-chat (Inline + Floating Drawer) with clean reset on new stock.
 */

(function () {
  let quirkMemo = null;
  let chatHistory = [];
  let activeTicker = null;
  let isAnalyzing = false;

  // Unified Overlay Registry (persists ledger overlays & chat pins across relayouts)
  window.__quirkLedgerOverlays = window.__quirkLedgerOverlays || {};
  window.__quirkChatPins = window.__quirkChatPins || [];
  window.__quirkDebugTrace = window.__quirkDebugTrace || null;

  function cleanEditorialUiText(str) {
    if (!str) return '';
    return String(str)
      .replace(/\\times\b/g, 'x')
      .replace(/\\approx\b/g, '~')
      .replace(/\\%/g, '%')
      .replace(/\\(?:ge|geq)\b/g, '>=')
      .replace(/\\(?:le|leq)\b/g, '<=')
      .replace(/\\cdot\b/g, '·')
      .replace(/\$([^$\n]+)\$/g, '$1')
      .replace(/\$(P\/E|PE|EPS|EBITDA|PAT|CAGR|P\/B|ROE|ROA|EV\/EBITDA)\b/gi, '$1')
      .replace(/\$(~?\d+(?:\.\d+)?(?:x|%))/gi, '$1')
      .replace(/\b(P\/E|PE|P\/B)\$/gi, '$1')
      .replace(/\\\$/g, '$');
  }

  function getPrimaryTicker(contextOverride) {
    const context = contextOverride || getContextData();
    if (quirkMemo && quirkMemo.meta && quirkMemo.meta.primary_ticker) {
      return String(quirkMemo.meta.primary_ticker).trim();
    }
    if (context && context.metadata) {
      const m = context.metadata;
      const fromSec = m.primary_security && m.primary_security.ticker;
      if (fromSec) return String(fromSec).trim();
      if (m.primary_ticker) return String(m.primary_ticker).trim();
      if (m.ticker) return String(m.ticker).trim();
    }
    const el = document.getElementById('primary_ticker') || document.getElementById('id_stock_index');
    if (el && el.value && el.value.trim()) return el.value.trim();
    return activeTicker || null;
  }

  function formatCompactDate(dateStr) {
    if (!dateStr) return '';
    const s = String(dateStr).trim();
    const fyM = s.match(/FY\s*(\d{2,4})/i);
    if (fyM) {
      const yr = fyM[1].length === 4 ? fyM[1].slice(2) : fyM[1];
      return `FY${yr}`;
    }
    const qM = s.match(/(Q[1-4])\s*(?:FY)?\s*(\d{2,4})/i);
    if (qM) {
      const yr = qM[2].length === 4 ? qM[2].slice(2) : qM[2];
      return `${qM[1].toUpperCase()} FY${yr}`;
    }
    const isoM = s.match(/^(\d{4})-(\d{2})(?:-(\d{2}))?/);
    if (isoM) {
      const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
      const mIdx = parseInt(isoM[2], 10) - 1;
      const mName = (mIdx >= 0 && mIdx < 12) ? monthNames[mIdx] : isoM[2];
      const yr = isoM[1].slice(2);
      return `${mName} '${yr}`;
    }
    return s;
  }

  function formatCompactDateRange(startStr, endStr) {
    const startCompact = formatCompactDate(startStr);
    const endCompact = formatCompactDate(endStr);
    if (startCompact && endCompact && startCompact !== endCompact) {
      const mStart = startCompact.match(/^([A-Za-z]{3})\s+'(\d{2})$/);
      const mEnd = endCompact.match(/^([A-Za-z]{3})\s+'(\d{2})$/);
      if (mStart && mEnd && mStart[2] === mEnd[2]) {
        return `${mStart[1]}–${mEnd[1]} '${mStart[2]}`;
      }
      return `${startCompact}–${endCompact}`;
    }
    return startCompact || endCompact || '';
  }

  function getContextData() {
    if (window.currentInvestAideContext) {
      return window.currentInvestAideContext;
    }
    const dataEl = document.getElementById('investaide-ai-context-data');
    if (dataEl && dataEl.textContent.trim()) {
      try {
        const parsed = JSON.parse(dataEl.textContent.trim());
        window.currentInvestAideContext = parsed;
        return parsed;
      } catch (e) {
        console.warn('Failed to parse #investaide-ai-context-data:', e);
      }
    }
    return null;
  }

  function getInitialChatHtml() {
    return `
      <div class="d-flex align-items-start gap-2">
        <div style="background: #0E8CE4; color: #FFF; width: 24px; height: 24px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.72rem; font-weight: bold; flex-shrink: 0;">CQ</div>
        <div style="background: #131D2E; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 9px 13px; color: #E2E8F0; font-size: 0.82rem; line-height: 1.45; max-width: 88%;">
          I have analyzed the quantitative context and web evidence for this company. Ask me any follow-up questions regarding valuation anomalies, margin inflection, or corporate catalysts.
        </div>
      </div>
    `;
  }

  function resetChatPanes() {
    const inlinePane = document.getElementById('cq-chat-history');
    const drawerPane = document.getElementById('cq-drawer-chat-history');
    const html = getInitialChatHtml();
    if (inlinePane) inlinePane.innerHTML = html;
    if (drawerPane) drawerPane.innerHTML = html;
  }

  function initCaptainQuirk(forceReset = false) {
    const context = getContextData();
    const container = document.getElementById('captain-quirk-container');
    const floatingBtn = document.getElementById('cq-floating-btn');
    if (!container) return;

    // Determine current primary ticker / entity
    const currentTicker = getPrimaryTicker(context);

    // Check if analysis has run: either context JSON exists, subtabs nav exists, OR plotly charts exist on page
    const hasNav = !!document.querySelector('.ia-subtabs-nav-wrap');
    const hasCharts = !!document.querySelector('#ia-analysis-window .plotly-graph-div, #ia-analysis-window .js-plotly-plot');
    const hasContext = !!(context && (context.valuation_snapshot || context.metadata));
    const isReady = hasNav || hasCharts || hasContext;

    if (!isReady) {
      container.style.display = 'none';
      if (floatingBtn) floatingBtn.style.display = 'none';
      return;
    }

    // Always reveal floating widget & container when context is available
    container.style.display = 'block';
    if (floatingBtn) floatingBtn.style.display = 'flex';

    // Update Drawer ticker title
    const drawerTickerEl = document.getElementById('cq-drawer-ticker');
    if (drawerTickerEl && currentTicker) {
      drawerTickerEl.innerText = `${currentTicker} • Ready for analysis`;
    }

    // GUARD: If ticker is unchanged and analysis already ran, DO NOT reset state on chart zoom/pan!
    if (!forceReset && currentTicker && activeTicker === currentTicker && quirkMemo !== null) {
      const actCard = document.getElementById('cq-activation-card');
      const loadCard = document.getElementById('cq-loading-card');
      const resArea = document.getElementById('cq-results-area');
      if (actCard) actCard.style.display = 'none';
      if (loadCard) loadCard.style.display = 'none';
      if (resArea) resArea.style.display = 'block';

      // Keep floating button dot synced
      setFloatingStatus('ready', 'Active');
      syncFloatingBadgeWithByok();
      updateOverlayPillCount();
      return;
    }

    // Only perform full reset if ticker changed or explicit forceReset
    if (forceReset || (currentTicker && currentTicker !== activeTicker)) {
      activeTicker = currentTicker;
      quirkMemo = null;
      chatHistory = [];
      eventOverlayStates = {};
      window.__quirkLedgerOverlays = {};
      window.__quirkChatPins = [];
      window.__quirkDebugTrace = null;
      window._lastQuirkDebugTrace = null;
      currentCategoryFilter = 'all';
      currentEngineFilter = 'all';
      resetChatPanes();

      // Reset inline views
      const actCard = document.getElementById('cq-activation-card');
      const loadCard = document.getElementById('cq-loading-card');
      const resArea = document.getElementById('cq-results-area');
      if (actCard) actCard.style.display = 'block';
      if (loadCard) loadCard.style.display = 'none';
      if (resArea) resArea.style.display = 'none';

      // Reset drawer views
      const drawerNotSummoned = document.getElementById('cq-drawer-not-summoned');
      const drawerLoading = document.getElementById('cq-drawer-loading');
      const drawerSummary = document.getElementById('cq-drawer-summary-card');
      const drawerChat = document.getElementById('cq-drawer-chat-section');
      if (drawerNotSummoned) drawerNotSummoned.style.display = 'block';
      if (drawerLoading) drawerLoading.style.display = 'none';
      if (drawerSummary) drawerSummary.style.display = 'none';
      if (drawerChat) drawerChat.style.display = 'none';

      // Floating button indicates ready to summon
      setFloatingStatus('idle', 'Ask AI');
      updateOverlayPillCount();
    }
  }

  function setFloatingStatus(state, text) {
    const dot = document.getElementById('cq-floating-dot');
    const textEl = document.getElementById('cq-floating-status-text');
    if (textEl && text) textEl.innerText = text;
    if (!dot) return;

    if (state === 'busy') {
      dot.style.background = '#38BDF8';
      dot.style.boxShadow = '0 0 8px #38BDF8';
    } else if (state === 'ready') {
      dot.style.background = '#10B981';
      dot.style.boxShadow = '0 0 8px #10B981';
    } else {
      dot.style.background = '#F59E0B';
      dot.style.boxShadow = '0 0 6px #F59E0B';
    }
  }

  // Floating Drawer Visibility Controls
  function isDrawerOpen() {
    const drawer = document.getElementById('cq-floating-drawer');
    if (!drawer) return false;
    return drawer.classList.contains('open') ||
           drawer.style.transform === 'translateX(0)' ||
           drawer.style.transform === 'translateX(0px)' ||
           drawer.style.transform === 'translateX(0%)';
  }

  function openDrawer() {
    const drawer = document.getElementById('cq-floating-drawer');
    const backdrop = document.getElementById('cq-drawer-backdrop');
    if (drawer) {
      drawer.classList.add('open');
      drawer.style.transform = 'translateX(0)';
    }
    if (backdrop) {
      backdrop.style.display = 'block';
      requestAnimationFrame(() => {
        backdrop.style.opacity = '1';
      });
    }
  }

  function closeDrawer() {
    const drawer = document.getElementById('cq-floating-drawer');
    const backdrop = document.getElementById('cq-drawer-backdrop');
    if (drawer) {
      drawer.classList.remove('open');
      drawer.style.transform = 'translateX(100%)';
    }
    if (backdrop) {
      backdrop.style.opacity = '0';
      setTimeout(() => {
        backdrop.style.display = 'none';
      }, 250);
    }
  }

  function toggleDrawer() {
    if (isDrawerOpen()) {
      closeDrawer();
    } else {
      openDrawer();
    }
  }

  // Handle Quirk Analysis Execution
  async function summonCaptainQuirk() {
    if (isAnalyzing) return;

    let context = getContextData();
    if (!context) {
      try {
        const resp = await fetch('/api/ai-analysis-json/');
        if (resp.ok) {
          context = await resp.json();
          window.currentInvestAideContext = context;
        }
      } catch (e) {
        console.warn('Fallback fetch to /api/ai-analysis-json/ failed:', e);
      }
    }

    if (!context) {
      alert('Please run a stock analysis first to generate the valuation context.');
      return;
    }

    isAnalyzing = true;
    setFloatingStatus('busy', 'Thinking...');

    // Inline elements
    const activationCard = document.getElementById('cq-activation-card');
    const loadingCard = document.getElementById('cq-loading-card');
    const resultsArea = document.getElementById('cq-results-area');
    const progressText = document.getElementById('cq-progress-text');
    const progressLine = document.getElementById('cq-progress-line');
    const progressBadge = document.getElementById('cq-progress-badge');

    // Drawer elements
    const drawerNotSummoned = document.getElementById('cq-drawer-not-summoned');
    const drawerLoading = document.getElementById('cq-drawer-loading');
    const drawerProgressText = document.getElementById('cq-drawer-progress-text');

    if (activationCard) activationCard.style.display = 'none';
    if (loadingCard) loadingCard.style.display = 'block';
    if (resultsArea) resultsArea.style.display = 'none';

    if (drawerNotSummoned) drawerNotSummoned.style.display = 'none';
    if (drawerLoading) drawerLoading.style.display = 'block';

    // Step 1
    const setStep = (stepNum, text, pct) => {
      if (progressText) progressText.innerText = `${stepNum}. ${text}`;
      if (progressBadge) progressBadge.innerText = `Step ${stepNum} of 3`;
      if (progressLine) progressLine.style.width = pct;
      if (drawerProgressText) drawerProgressText.innerText = `${stepNum}. ${text}`;
    };

    setStep(1, 'Detecting regime shifts & fundamental anomalies...', '33%');

    // Simulate 3-step UX feedback while server is processing
    const t1 = setTimeout(() => {
      setStep(2, 'Grounding anomalies with live financial news & filings...', '66%');
    }, 2800);

    const t2 = setTimeout(() => {
      setStep(3, 'Synthesizing executive investment thesis & factoids...', '92%');
    }, 6000);

    const headers = {
      'Content-Type': 'application/json',
      ...(window.RC_BYOK ? window.RC_BYOK.getHeaders() : {})
    };

    fetch('/api/captain-quirk/analyze/', {
      method: 'POST',
      headers: headers,
      body: JSON.stringify({ context_json: context })
    })
      .then(async (res) => {
        clearTimeout(t1);
        clearTimeout(t2);
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.error || `Server returned ${res.status}: ${res.statusText}`);
        }
        return res.json();
      })
      .then((data) => {
        isAnalyzing = false;
        quirkMemo = data;

        // Store debug trace globally with chat_turns array for session export
        window.__quirkDebugTrace = data.debug_trace
          ? { ...data.debug_trace, chat_turns: [] }
          : { chat_turns: [] };
        window._lastQuirkDebugTrace = window.__quirkDebugTrace;
        const traceEl = document.getElementById('cq-debug-trace-json');
        if (traceEl && window.__quirkDebugTrace) {
          traceEl.textContent = JSON.stringify(window.__quirkDebugTrace, null, 2);
        }
        // Show debug controls if trace present
        const debugControls = document.getElementById('cq-debug-controls');
        if (debugControls && data.debug_trace) {
          debugControls.style.display = 'inline-flex';
        }

        setFloatingStatus('ready', 'Active');
        syncFloatingBadgeWithByok();

        // Finish progress line
        if (progressLine) progressLine.style.width = '100%';

        setTimeout(() => {
          if (loadingCard) loadingCard.style.display = 'none';
          if (drawerLoading) drawerLoading.style.display = 'none';
          renderQuirkMemo(data);
          if (resultsArea) resultsArea.style.display = 'block';
        }, 300);
      })
      .catch((err) => {
        isAnalyzing = false;
        clearTimeout(t1);
        clearTimeout(t2);
        setFloatingStatus('idle', 'Error');
        if (loadingCard) loadingCard.style.display = 'none';
        if (activationCard) activationCard.style.display = 'block';
        if (drawerLoading) drawerLoading.style.display = 'none';
        if (drawerNotSummoned) drawerNotSummoned.style.display = 'block';
        alert(`Captain Quirk analysis failed: ${err.message}`);
      });
  }

  function getCategoryBadgeClass(category) {
    if (!category) return 'cq-badge-rerating';
    const c = category.toLowerCase();
    if (c.includes('macro') || c.includes('commodity') || c.includes('fx')) return 'cq-badge-macro';
    if (c.includes('shock') || c.includes('event')) return 'cq-badge-shock';
    if (c.includes('turnaround') || c.includes('operational')) return 'cq-badge-operational';
    if (c.includes('capital') || c.includes('dilution')) return 'cq-badge-capital';
    return 'cq-badge-rerating';
  }

  function renderQuirkMemo(memo) {
    // 0. Search Warning Banner
    const warningEl = document.getElementById('cq-search-warning');
    const warningTextEl = document.getElementById('cq-search-warning-text');
    if (warningEl && warningTextEl) {
      if (memo.meta && memo.meta.search_warning) {
        warningTextEl.innerText = memo.meta.search_warning;
        warningEl.style.display = 'block';
      } else {
        warningEl.style.display = 'none';
      }
    }

    // 1. Executive Summary (Inline)
    const execEl = document.getElementById('cq-executive-summary');
    if (execEl) execEl.innerText = cleanEditorialUiText(memo.executive_summary || '');

    // Runtime badge
    const metaEl = document.getElementById('cq-meta-runtime');
    if (metaEl && memo.meta) {
      const sm = memo.meta.search_metrics || {};
      let timingBreakdown = '';
      if (sm.tavily_ms || sm.exa_ms) {
        const parts = [];
        if (sm.tavily_ms) parts.push(`Tavily: ${sm.tavily_ms}ms`);
        if (sm.exa_ms) parts.push(`Exa: ${sm.exa_ms}ms`);
        timingBreakdown = ` (${parts.join(', ')})`;
      }
      const engines = (memo.meta.engines_used && memo.meta.engines_used.length > 0)
        ? ` | 🔍 ${memo.meta.engines_used.map(e => e.includes('Exa') ? 'Exa' : 'Tavily').join(' + ')}${timingBreakdown}`
        : '';
      metaEl.innerText = `${memo.meta.total_latency_ms || 0}ms | ${memo.meta.analysis_mode.toUpperCase()}${engines}`;
    }

    // 2. Tabular Catalyst Ledger (Inline Table)
    const ledgerBodyEl = document.getElementById('cq-ledger-body');
    const listEl = document.getElementById('cq-cards-list');
    const countEl = document.getElementById('cq-cards-count');
    const quirks = memo.quirk_analyses || [];
    if (countEl) countEl.innerText = `${quirks.length} Items`;

    // Smart Auto-Overlay Default: Enable only top 3-4 highest-confidence dated items
    eventOverlayStates = {};
    const datedCandidateIndices = [];
    quirks.forEach((q, idx) => {
      const anchor = q.chart_anchor;
      const hasExplicitDate = (anchor && (anchor.start_date || anchor.short_label)) || (q.date_range && q.date_range[0]) || q.date_or_period;
      const hasTextWithDate = /(?:Q[1-4]\s*FY\s*\d{2,4}|FY\s*\d{2,4}|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*20\d{2}\b|\b20\d{2}\b|recent)/i.test(`${q.title || ''} ${q.data_observation || ''}`);
      if (hasExplicitDate || hasTextWithDate) {
        datedCandidateIndices.push(idx);
      }
    });

    datedCandidateIndices.sort((a, b) => {
      const confA = quirks[a].confidence === 'High' ? 2 : (quirks[a].confidence === 'Medium' ? 1 : 0);
      const confB = quirks[b].confidence === 'High' ? 2 : (quirks[b].confidence === 'Medium' ? 1 : 0);
      if (confA !== confB) return confB - confA;
      return a - b;
    });

    const autoEnableSet = new Set(datedCandidateIndices.slice(0, 4));
    quirks.forEach((q, idx) => {
      eventOverlayStates[idx] = autoEnableSet.has(idx);
    });

    // Auto-plot top 3-4 dated items onto charts by default
    if (autoEnableSet.size > 0) {
      overlaysActive = true;
      document.querySelectorAll('.chk-quirk-overlays').forEach(cb => { cb.checked = true; });
    }

    if (listEl) listEl.innerHTML = '';

    if (ledgerBodyEl) {
      ledgerBodyEl.innerHTML = '';
      quirks.forEach((q, idx) => {
        const tr = document.createElement('tr');
        tr.className = 'cq-ledger-row';
        tr.setAttribute('data-category', (q.category || '').toLowerCase());

        // Compute row-level engines
        const engSet = new Set();
        (q.sources || []).forEach(s => {
          const eng = s.engine || ((s.source_engine && s.source_engine.includes('Exa')) ? 'Exa' : 'Tavily');
          if (eng) engSet.add(eng);
        });
        const rowEngineLabel = engSet.has('Tavily') && engSet.has('Exa')
          ? 'Tavily + Exa'
          : (engSet.has('Exa') ? 'Exa' : (engSet.has('Tavily') ? 'Tavily' : (q.engines_used || '')));

        const filterEnginesVal = `${rowEngineLabel} ${Array.from(engSet).join(' ')} ${(q.sources || []).map(s => s.source_engine || '').join(' ')}`.toLowerCase();
        tr.setAttribute('data-engines', filterEnginesVal);

        const badgeClass = getCategoryBadgeClass(q.category);
        const confColor = q.confidence === 'High' ? '#10B981' : (q.confidence === 'Medium' ? '#38BDF8' : '#F59E0B');
        const eventId = q.event_id || `EVT-${String(idx + 1).padStart(2, '0')}`;

        // Date range display
        let rawStart = q.chart_anchor && q.chart_anchor.start_date;
        let rawEnd = q.chart_anchor && q.chart_anchor.end_date;
        if (!rawStart && q.date_range && q.date_range.length > 0) {
          rawStart = q.date_range[0];
          rawEnd = q.date_range[1] || null;
        }
        const compactDate = formatCompactDateRange(rawStart, rawEnd);

        // Target security name
        let targetSecName = memo.meta && memo.meta.primary_company ? memo.meta.primary_company : 'Primary';
        const anchorSec = q.chart_anchor && q.chart_anchor.security;
        if (anchorSec === 'secondary') {
          targetSecName = memo.meta && memo.meta.secondary_company ? memo.meta.secondary_company : 'Secondary';
        } else if (anchorSec === 'pair') {
          const pName = memo.meta && memo.meta.primary_company ? memo.meta.primary_company : 'Primary';
          const sName = memo.meta && memo.meta.secondary_company ? memo.meta.secondary_company : 'Secondary';
          targetSecName = `${pName} vs ${sName}`;
        }

        // Impact metric chips
        let impactMetricsHtml = '';
        if (q.impact_metrics && typeof q.impact_metrics === 'object' && Object.keys(q.impact_metrics).length > 0) {
          const chips = Object.entries(q.impact_metrics).map(([k, v]) => {
            const cleanKey = k.replace(/_/g, ' ').toUpperCase();
            return `<span class="badge me-1 mb-1" style="background: rgba(16, 185, 129, 0.15); color: #34D399; border: 1px solid rgba(16, 185, 129, 0.35); font-size: 0.68rem; padding: 2px 6px; border-radius: 4px; font-weight: 600;">${cleanKey}: ${v}</span>`;
          }).join(' ');
          impactMetricsHtml = `<div class="d-flex align-items-center gap-1 flex-wrap mt-1">${chips}</div>`;
        }

        // Citations rendering with color-coded Tavily (cyan) / Exa (violet) badge & +N more toggle
        let sourcesHtml = '';
        if (q.sources && q.sources.length > 0) {
          const maxInitial = 2;
          const visibleSources = q.sources.slice(0, maxInitial);
          const extraSources = q.sources.slice(maxInitial);

          function renderCitationPill(s) {
            const isExa = (s.engine === 'Exa') || (s.source_engine || '').includes('Exa');
            const engName = isExa ? 'Exa' : 'Tavily';
            const engBadgeBg = isExa ? 'rgba(168, 85, 247, 0.2)' : 'rgba(56, 189, 248, 0.2)';
            const engBadgeColor = isExa ? '#C084FC' : '#38BDF8';
            const engBorderColor = isExa ? '#A855F7' : '#38BDF8';
            const cleanTitle = s.title || 'Source Citation';
            return `
              <div class="cq-source-pill d-inline-flex align-items-center mb-1 me-2" style="background: rgba(15, 23, 42, 0.85); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 4px; padding: 2px 6px; font-size: 0.72rem; max-width: 100%;">
                <span class="badge me-1" style="background: ${engBadgeBg}; color: ${engBadgeColor}; border: 1px solid ${engBorderColor}50; font-size: 0.6rem; padding: 1px 4px; font-weight: 700;">
                  ${engName}
                </span>
                <a href="${s.url}" target="_blank" rel="noopener noreferrer" title="${s.snippet || cleanTitle}" style="color: #CBD5E1; text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 200px;">
                  🔗 ${cleanTitle}
                </a>
              </div>
            `;
          }

          const visibleHtml = visibleSources.map(renderCitationPill).join('');
          let extraHtml = '';
          if (extraSources.length > 0) {
            const extraId = `cq-extra-sources-${idx}`;
            extraHtml = `
              <span id="${extraId}" style="display: none;">
                ${extraSources.map(renderCitationPill).join('')}
              </span>
              <button type="button" class="btn btn-sm btn-link p-0 cq-toggle-more-btn" onclick="const el=document.getElementById('${extraId}'); const isClosed=el.style.display==='none'; el.style.display=isClosed?'inline':'none'; this.innerText=isClosed?'Show less':'+${extraSources.length} more';" style="color: #38BDF8; font-size: 0.7rem; text-decoration: none; font-weight: 600; margin-left: 4px;">
                +${extraSources.length} more
              </button>
            `;
          }
          sourcesHtml = `<div class="d-flex flex-wrap align-items-center mt-2">${visibleHtml}${extraHtml}</div>`;
        }

        // Row-level engine tag badge
        let rowEnginesHtml = '';
        if (rowEngineLabel) {
          const isDual = rowEngineLabel.includes('+');
          const isExaOnly = rowEngineLabel === 'Exa';
          const engTagBg = isDual ? 'rgba(168, 85, 247, 0.12)' : (isExaOnly ? 'rgba(168, 85, 247, 0.12)' : 'rgba(56, 189, 248, 0.12)');
          const engTagColor = isDual ? '#C084FC' : (isExaOnly ? '#C084FC' : '#38BDF8');
          const engTagBorder = isDual ? 'rgba(168, 85, 247, 0.3)' : (isExaOnly ? 'rgba(168, 85, 247, 0.3)' : 'rgba(56, 189, 248, 0.3)');
          rowEnginesHtml = `<span class="badge" style="background: ${engTagBg}; color: ${engTagColor}; border: 1px solid ${engTagBorder}; font-size: 0.65rem; padding: 2px 6px;">🔍 ${rowEngineLabel}</span>`;
        }

        // Overlay button
        const hasChartAnchor = !!(q.chart_anchor && (q.chart_anchor.start_date || (q.date_range && q.date_range[0])));
        const canOverlay = hasChartAnchor;

        const isOverlayActive = canOverlay && (eventOverlayStates[idx] !== false);
        const overlayBtnClass = isOverlayActive ? 'active' : '';
        const overlayBtnText = isOverlayActive ? '⚡ Overlaid' : '➕ Overlay';
        const overlayBtnBg = isOverlayActive ? 'rgba(56, 189, 248, 0.2)' : 'rgba(30, 41, 59, 0.6)';
        const overlayBtnBorder = isOverlayActive ? '#38BDF8' : 'rgba(56, 189, 248, 0.25)';
        const overlayBtnColor = isOverlayActive ? '#38BDF8' : '#94A3B8';

        let overlayBtnHtml = '';
        if (canOverlay) {
          overlayBtnHtml = `
            <button type="button" class="btn btn-sm btn-event-overlay ${overlayBtnClass}" data-event-idx="${idx}" onclick="window.iaToggleSingleEventOverlay(${idx})" style="background: ${overlayBtnBg}; border: 1px solid ${overlayBtnBorder}; color: ${overlayBtnColor}; font-size: 0.7rem; font-weight: 600; padding: 3px 8px; border-radius: 4px; cursor: pointer; transition: all 0.15s ease;">
              ${overlayBtnText}
            </button>
          `;
        } else {
          overlayBtnHtml = `
            <button type="button" class="btn btn-sm disabled" disabled style="opacity: 0.45; cursor: not-allowed; background: rgba(30, 41, 59, 0.3); border: 1px solid rgba(100, 116, 139, 0.2); color: #64748B; font-size: 0.68rem; padding: 2px 7px; border-radius: 4px;">
              ⚡ Unavailable
            </button>
          `;
        }

        tr.innerHTML = `
          <!-- Col 1: ID / Period -->
          <td style="padding: 12px 12px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="d-flex flex-column" style="gap: 5px;">
              <span class="badge" style="background: rgba(56, 189, 248, 0.15); color: #38BDF8; font-family: 'JetBrains Mono', monospace; font-size: 0.72rem; font-weight: 700; border: 1px solid rgba(56, 189, 248, 0.3); padding: 3px 6px; width: fit-content;">
                ${eventId}
              </span>
              ${compactDate ? `<span style="color: #94A3B8; font-size: 0.72rem; font-family: 'JetBrains Mono', monospace;">📅 ${compactDate}</span>` : ''}
            </div>
          </td>

          <!-- Col 2: Security & Category -->
          <td style="padding: 12px 14px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="d-flex flex-column" style="gap: 6px;">
              <span style="color: #F8FAFC; font-weight: 700; font-size: 0.82rem; line-height: 1.3;">${targetSecName}</span>
              <span class="badge ${badgeClass}" style="font-size: 0.68rem; padding: 3px 7px; border-radius: 4px; width: fit-content;">
                ${q.category || 'Quirk'}
              </span>
            </div>
          </td>

          <!-- Col 3: Quantitative Signal -->
          <td style="padding: 12px 14px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="mb-1" style="color: #F1F5F9; font-weight: 600; font-size: 0.82rem; line-height: 1.35;">${cleanEditorialUiText(q.title)}</div>
            <p class="mb-1" style="color: #94A3B8; font-size: 0.78rem; line-height: 1.4;">${cleanEditorialUiText(q.data_observation)}</p>
            ${impactMetricsHtml}
          </td>

          <!-- Col 4: Grounded Rationale & Sources -->
          <td style="padding: 12px 14px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="d-flex align-items-center justify-content-between mb-1" style="gap: 8px;">
              <span style="font-size: 0.68rem; color: #10B981; text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Catalyst & Context</span>
              ${rowEnginesHtml}
            </div>
            <p class="mb-1" style="color: #E2E8F0; font-size: 0.8rem; line-height: 1.42;">${cleanEditorialUiText(q.market_rationale)}</p>
            ${sourcesHtml}
          </td>

          <!-- Col 5: Confidence / Chart -->
          <td style="padding: 12px 14px; vertical-align: top; text-align: center; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="d-flex flex-column align-items-center" style="gap: 8px;">
              <span class="badge" style="background: rgba(255,255,255,0.05); color: ${confColor}; font-size: 0.68rem; padding: 3px 6px; border: 1px solid ${confColor}40;">
                ${q.confidence || 'Medium'}
              </span>
              ${overlayBtnHtml}
            </div>
          </td>
        `;

        ledgerBodyEl.appendChild(tr);
      });
    }

    // 3. Update Floating Drawer State
    const drawerSummaryCard = document.getElementById('cq-drawer-summary-card');
    const drawerSummaryText = document.getElementById('cq-drawer-summary-text');
    const drawerQuirkCount = document.getElementById('cq-drawer-quirk-count');
    const drawerChatSection = document.getElementById('cq-drawer-chat-section');
    const drawerNotSummoned = document.getElementById('cq-drawer-not-summoned');

    if (drawerSummaryCard) drawerSummaryCard.style.display = 'block';
    if (drawerChatSection) drawerChatSection.style.display = 'flex';
    if (drawerNotSummoned) drawerNotSummoned.style.display = 'none';

    if (drawerSummaryText) drawerSummaryText.innerText = memo.executive_summary || '';
    if (drawerQuirkCount) drawerQuirkCount.innerText = `${quirks.length} Quirks Detected`;

    // Auto-plot overlays if active
    if (overlaysActive) {
      setTimeout(() => applyCurrentOverlaysToPlotly(), 250);
    }
    updateOverlayPillCount();
  }

  // Handle Synchronized Follow-up Chat
  function handleSendMessage(userQuery) {
    const inlineInput = document.getElementById('cq-chat-input');
    const drawerInput = document.getElementById('cq-drawer-chat-input');

    let question = userQuery;
    if (!question) {
      if (inlineInput && inlineInput.value.trim()) {
        question = inlineInput.value.trim();
      } else if (drawerInput && drawerInput.value.trim()) {
        question = drawerInput.value.trim();
      }
    }
    if (!question) return;

    if (inlineInput) inlineInput.value = '';
    if (drawerInput) drawerInput.value = '';

    // Append user bubble to BOTH panes
    appendChatBubble('user', question);

    // Append temporary typing bubble to BOTH panes
    const typingId = 'typing-' + Date.now();
    appendTypingIndicator(typingId);

    const payload = {
      context_json: getContextData(),
      quirk_memo: quirkMemo || {},
      history: chatHistory.slice(-6),
      question: question
    };

    const headers = {
      'Content-Type': 'application/json',
      ...(window.RC_BYOK ? window.RC_BYOK.getHeaders() : {})
    };

    fetch('/api/captain-quirk/chat/', {
      method: 'POST',
      headers: headers,
      body: JSON.stringify(payload)
    })
      .then(async (res) => {
        removeTypingIndicators(typingId);
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || `Error ${res.status}`);
        }
        return res.json();
      })
      .then((data) => {
        if (!window.__quirkDebugTrace) {
          window.__quirkDebugTrace = { chat_turns: [] };
        }
        if (!Array.isArray(window.__quirkDebugTrace.chat_turns)) {
          window.__quirkDebugTrace.chat_turns = [];
        }
        if (data.debug_trace) {
          const turnObj = {
            ...data.debug_trace,
            turn_index: window.__quirkDebugTrace.chat_turns.length + 1
          };
          window.__quirkDebugTrace.chat_turns.push(turnObj);
        }
        window._lastQuirkDebugTrace = window.__quirkDebugTrace;
        const traceEl = document.getElementById('cq-debug-trace-json');
        if (traceEl && window.__quirkDebugTrace) {
          traceEl.textContent = JSON.stringify(window.__quirkDebugTrace, null, 2);
        }

        appendChatBubble('assistant', data.answer, data.citations, data.chart_anchor, data.debug_trace);
        chatHistory.push({ role: 'user', content: question });
        chatHistory.push({ role: 'assistant', content: data.answer });
        if (chatHistory.length > 6) chatHistory = chatHistory.slice(-6);
      })
      .catch((err) => {
        removeTypingIndicators(typingId);
        appendChatBubble('assistant', `⚠️ Could not complete follow-up: ${err.message}`);
      });
  }

  function appendTypingIndicator(typingId) {
    ['cq-chat-history', 'cq-drawer-chat-history'].forEach(paneId => {
      const pane = document.getElementById(paneId);
      if (!pane) return;
      const typingEl = document.createElement('div');
      typingEl.className = 'd-flex align-items-start gap-2 ' + typingId;
      typingEl.innerHTML = `
        <div style="background: #0E8CE4; color: #FFF; width: 24px; height: 24px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.72rem; font-weight: bold; flex-shrink: 0;">CQ</div>
        <div style="background: #131D2E; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 8px 12px; color: #94A3B8; font-size: 0.8rem; font-style: italic;">
          Researching context & citations...
        </div>
      `;
      pane.appendChild(typingEl);
      pane.scrollTop = pane.scrollHeight;
    });
  }

  function removeTypingIndicators(typingId) {
    document.querySelectorAll('.' + typingId).forEach(el => el.remove());
  }

  function appendChatBubble(role, text, citations, chartAnchor, debugTrace) {
    let pinSucceeded = false;
    let pinnedPinId = null;
    if (role !== 'user' && chartAnchor && (chartAnchor.anchor_date || chartAnchor.start_date)) {
      const resPin = pinChatOverlay(chartAnchor, { scrollToChart: false });
      if (resPin === true) {
        pinSucceeded = true;
        if (window.__quirkChatPins && window.__quirkChatPins.length > 0) {
          pinnedPinId = window.__quirkChatPins[window.__quirkChatPins.length - 1].id;
        }
      }
    }

    const cleanMsgText = cleanEditorialUiText(text);

    ['cq-chat-history', 'cq-drawer-chat-history'].forEach(paneId => {
      const historyPane = document.getElementById(paneId);
      if (!historyPane) return;

      const wrap = document.createElement('div');
      wrap.className = 'd-flex align-items-start gap-2';

      if (role === 'user') {
        wrap.style.justifyContent = 'flex-end';
        wrap.innerHTML = `
          <div style="background: #0E8CE4; color: #FFFFFF; border-radius: 8px; padding: 8px 13px; font-size: 0.82rem; max-width: 82%; line-height: 1.45;">
            ${cleanMsgText}
          </div>
        `;
      } else {
        let citHtml = '';
        if (citations && citations.length > 0) {
          citHtml = `
            <div class="mt-2 pt-2 border-top border-secondary" style="font-size: 0.72rem; color: #94A3B8;">
              <b>Grounded Sources:</b>
              ${citations.map(c => {
                const isExa = (c.source_engine || c.engine || '').includes('Exa');
                const badge = isExa ? '<span style="font-size:0.6rem; color:#c084fc; background:rgba(168,85,247,0.15); border:1px solid rgba(168,85,247,0.4); padding:1px 4px; border-radius:3px; margin-left:3px;">Exa</span>' : '<span style="font-size:0.6rem; color:#38bdf8; background:rgba(56,189,248,0.15); border:1px solid rgba(56,189,248,0.4); padding:1px 4px; border-radius:3px; margin-left:3px;">Tavily</span>';
                return `<a href="${c.url}" target="_blank" rel="noopener noreferrer" style="color: #38BDF8; margin-left: 5px;">${c.title}</a>${badge}`;
              }).join(', ')}
            </div>
          `;
        }

        let pinHtml = '';
        const anchorLbl = (chartAnchor && (chartAnchor.label || chartAnchor.short_label)) || 'Event';
        if (pinSucceeded) {
          pinHtml = `
            <div class="mt-2 pt-2 border-top border-secondary d-flex align-items-center justify-content-between flex-wrap" style="gap: 6px;">
              <button type="button" class="btn btn-sm btn-pin-chart d-inline-flex align-items-center gap-1" style="background: rgba(16, 185, 129, 0.2); border: 1px solid #10B981; color: #10B981; font-size: 0.72rem; padding: 3px 8px; border-radius: 6px; cursor: pointer; transition: all 0.2s;">
                <span>✓ Pinned to Chart${pinnedPinId ? ' (' + pinnedPinId + ')' : ''} (View ↑)</span>
              </button>
            </div>
          `;
        } else if (chartAnchor || debugTrace) {
          pinHtml = `
            <div class="mt-2 pt-2 border-top border-secondary d-flex align-items-center flex-wrap" style="gap: 6px;">
              <span class="badge" style="background: rgba(100, 116, 139, 0.14); border: 1px solid rgba(100, 116, 139, 0.3); color: #94A3B8; font-size: 0.68rem; padding: 3px 8px; border-radius: 6px; font-weight: 500;" title="${chartAnchor ? 'Requested anchor (' + anchorLbl + ') fell outside plotted trading dates' : 'Conceptual or multi-period response'}">
                No single date anchor
              </span>
            </div>
          `;
        }

        // Debug Query Trace toggle (assistant messages only, hidden in print)
        let debugHtml = '';
        if (debugTrace) {
          const traceId = 'cq-chat-trace-' + Date.now() + '-' + paneId;
          const path = debugTrace.resolution_path || 'context_json_only';
          const queries = (debugTrace.search_queries || debugTrace.anchored_queries || []).map(q => `<div style="color:#94A3B8; font-size:0.68rem; margin-top:2px;">↳ ${q}</div>`).join('');
          const diagObj = debugTrace.query_diagnostics || debugTrace.search_diagnostics || {};
          const tav = diagObj.tavily_count || 0;
          const exa = diagObj.exa_count || 0;
          const errs = (diagObj.errors || []).slice(0, 2).join('; ');
          const latSearch = (debugTrace.stage_latencies_ms || {}).search_ms || 0;
          const latSynth = (debugTrace.stage_latencies_ms || {}).synthesis_ms || 0;
          debugHtml = `
            <div class="quirk-debug-controls mt-2 pt-1" style="border-top: 1px dashed rgba(100,116,139,0.3);">
              <button type="button" onclick="document.getElementById('${traceId}').style.display = document.getElementById('${traceId}').style.display === 'none' ? 'block' : 'none'" style="background: none; border: none; color: #64748B; font-size: 0.68rem; cursor: pointer; padding: 0; text-decoration: underline dotted;">🐞 Query Trace</button>
              <div id="${traceId}" class="quirk-debug-drawer" style="display:none; margin-top:6px; background: rgba(5,10,20,0.9); border: 1px solid rgba(100,116,139,0.3); border-radius:4px; padding:8px; font-size:0.68rem; font-family: 'JetBrains Mono', monospace; color:#94A3B8;">
                <div><b style="color:#38BDF8;">Path:</b> ${path}</div>
                ${queries ? `<div style="margin-top:4px;"><b style="color:#38BDF8;">Queries:</b>${queries}</div>` : ''}
                <div style="margin-top:4px;"><b style="color:#38BDF8;">Results:</b> Tavily: ${tav}, Exa: ${exa} | Search: ${latSearch}ms, Synthesis: ${latSynth}ms</div>
                ${errs ? `<div style="color:#F59E0B; margin-top:3px;">⚠️ ${errs}</div>` : ''}
              </div>
            </div>
          `;
        }

        wrap.innerHTML = `
          <div style="background: #0E8CE4; color: #FFF; width: 24px; height: 24px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.72rem; font-weight: bold; flex-shrink: 0;">CQ</div>
          <div style="background: #131D2E; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 9px 13px; color: #E2E8F0; font-size: 0.82rem; line-height: 1.5; max-width: 88%;">
            ${cleanMsgText}
            ${citHtml}
            ${pinHtml}
            ${debugHtml}
          </div>
        `;

        if (pinSucceeded) {
          const pinBtn = wrap.querySelector('.btn-pin-chart');
          if (pinBtn) {
            pinBtn.addEventListener('click', function() {
              if (window.iaPinChatOverlay) {
                window.iaPinChatOverlay(chartAnchor, { scrollToChart: true });
              }
            });
          }
        }
      }

      historyPane.appendChild(wrap);
      historyPane.scrollTop = historyPane.scrollHeight;
    });
  }

  // Bind Events on DOM Ready / Immediate
  function bindCaptainQuirkEvents() {
    initCaptainQuirk();

    // Initial BYOK dot sync on page load
    syncFloatingBadgeWithByok();

    // Debounced Observer: Only resets if the underlying active stock ticker actually changes
    let debounceTimer = null;
    const obsTarget = document.getElementById('ia-analysis-window');
    if (obsTarget && window.MutationObserver) {
      const observer = new MutationObserver(() => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => {
          const currentCtx = getContextData();
          const currentTkr = getPrimaryTicker(currentCtx);
          if (currentTkr !== activeTicker) {
            initCaptainQuirk(true);
          }
        }, 400);
      });
      observer.observe(obsTarget, { childList: true });
    }

    // Floating Button — Case A / B / C click handler
    const floatingBtn = document.getElementById('cq-floating-btn');
    if (floatingBtn) {
      floatingBtn.addEventListener('click', (e) => {
        e.stopPropagation();

        const context = getContextData();
        const hasContext = !!(context && (context.valuation_snapshot || context.metadata));

        if (!hasContext) {
          // Case C: No ticker analyzed yet — scroll to search bar & highlight it
          const searchForm = document.getElementById('parameters-form-card') ||
                             document.getElementById('stock-search-group') ||
                             document.querySelector('.ia-search-form, #ia-search-form, form[id*=search]');
          if (searchForm) {
            searchForm.scrollIntoView({ behavior: 'smooth', block: 'center' });
            searchForm.style.transition = 'box-shadow 0.3s ease';
            searchForm.style.boxShadow = '0 0 0 3px rgba(56,189,248,0.6)';
            setTimeout(() => { searchForm.style.boxShadow = ''; }, 2000);
          }
          return;
        }

        if (quirkMemo !== null) {
          // Case B: Memo already rendered — switch to Quirk subtab, scroll to Memo & focus chat
          if (window.iaSwitchSubTab) window.iaSwitchSubTab('quirk');
          const memoTarget = document.getElementById('cq-results-area') || document.getElementById('captain-quirk-container');
          if (memoTarget) {
            const quirkContainer = document.getElementById('captain-quirk-container');
            if (quirkContainer) quirkContainer.style.display = 'block';
            memoTarget.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }
          setTimeout(() => {
            const chatInput = document.getElementById('quirk-chat-input') || document.getElementById('cq-chat-input');
            if (chatInput) chatInput.focus();
          }, 350);
        } else {
          // Case A: Context exists but Quirk not summoned yet — reveal, switch tab, scroll, summon
          if (window.iaSwitchSubTab) window.iaSwitchSubTab('quirk');
          const quirkContainer = document.getElementById('captain-quirk-container');
          if (quirkContainer) {
            quirkContainer.style.display = 'block';
            quirkContainer.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }
          if (!isAnalyzing) {
            setTimeout(() => summonCaptainQuirk(), 300);
          }
        }
      });
    }

    // Drawer Close Buttons
    const drawerCloseBtn = document.getElementById('cq-drawer-close-btn');
    if (drawerCloseBtn) drawerCloseBtn.addEventListener('click', closeDrawer);

    const backdrop = document.getElementById('cq-drawer-backdrop');
    if (backdrop) backdrop.addEventListener('click', closeDrawer);

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeDrawer();
    });

    // Scroll to Full Memo button inside drawer
    const scrollBtn = document.getElementById('cq-drawer-scroll-btn');
    if (scrollBtn) {
      scrollBtn.addEventListener('click', () => {
        closeDrawer();
        if (window.iaSwitchSubTab) window.iaSwitchSubTab('quirk');
        const mainContainer = document.getElementById('captain-quirk-container');
        if (mainContainer) {
          mainContainer.scrollIntoView({ behavior: 'smooth' });
        }
      });
    }

    // Summon buttons (bind all elements with .btn-trigger-summon)
    document.querySelectorAll('.btn-trigger-summon').forEach(btn => {
      btn.addEventListener('click', summonCaptainQuirk);
    });
    const mainSummonBtn = document.getElementById('btn-summon-quirk');
    if (mainSummonBtn) {
      mainSummonBtn.addEventListener('click', summonCaptainQuirk);
    }

    // Print button
    const printBtn = document.getElementById('btn-print-memo');
    if (printBtn) {
      printBtn.addEventListener('click', () => window.print());
    }

    // Clear chat (clears both panes)
    const clearBtn = document.getElementById('btn-clear-chat');
    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        chatHistory = [];
        resetChatPanes();
      });
    }

    // Chat submit (Inline)
    const chatSubmit = document.getElementById('cq-chat-submit');
    if (chatSubmit) {
      chatSubmit.addEventListener('click', () => handleSendMessage());
    }
    const chatInput = document.getElementById('cq-chat-input');
    if (chatInput) {
      chatInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          handleSendMessage();
        }
      });
    }

    // Chat submit (Drawer)
    const drawerChatSubmit = document.getElementById('cq-drawer-chat-submit');
    if (drawerChatSubmit) {
      drawerChatSubmit.addEventListener('click', () => handleSendMessage());
    }
    const drawerChatInput = document.getElementById('cq-drawer-chat-input');
    if (drawerChatInput) {
      drawerChatInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          handleSendMessage();
        }
      });
    }

    // Starter chips (both inline and drawer)
    document.querySelectorAll('.cq-chip').forEach((chip) => {
      chip.addEventListener('click', function () {
        const q = this.getAttribute('data-question');
        handleSendMessage(q);
      });
    });
  }

  if (document.readyState !== 'loading') {
    bindCaptainQuirkEvents();
  } else {
    document.addEventListener('DOMContentLoaded', bindCaptainQuirkEvents);
  }

  // -------------------------------------------------------------------------
  // Captain Quirk Chart Overlays (Plotly Shapes & Catalyst Annotations)
  // -------------------------------------------------------------------------
  let overlaysActive = false;
  let eventOverlayStates = {};
  let currentCategoryFilter = 'all';
  let currentEngineFilter = 'all';

  function hexToRgba(hex, alpha) {
    let c = (hex || '#38BDF8').replace('#', '');
    if (c.length === 3) c = c.split('').map(x => x + x).join('');
    const num = parseInt(c, 16);
    return `rgba(${(num >> 16) & 255}, ${(num >> 8) & 255}, ${num & 255}, ${alpha})`;
  }

  function parseDateToIso(dateStr, isStart = false) {
    if (!dateStr) return null;
    const s = String(dateStr).trim();

    // 1. Direct ISO: YYYY-MM-DD
    const isoM = s.match(/\b(20\d{2}-\d{2}-\d{2})\b/);
    if (isoM) return isoM[1];

    // 2. Quarter in FY: Q1 FY24, Q4 FY2026, Q3 FY23 (must precede bare FY match)
    const qM = s.match(/Q([1-4])\s*FY\s*(\d{2,4})/i);
    if (qM) {
      const qNum = parseInt(qM[1], 10);
      let yr = parseInt(qM[2], 10);
      if (yr < 100) yr += 2000;
      if (isStart) {
        if (qNum === 1) return `${yr - 1}-04-01`;
        if (qNum === 2) return `${yr - 1}-07-01`;
        if (qNum === 3) return `${yr - 1}-10-01`;
        if (qNum === 4) return `${yr}-01-01`;
      } else {
        if (qNum === 1) return `${yr - 1}-06-30`;
        if (qNum === 2) return `${yr - 1}-09-30`;
        if (qNum === 3) return `${yr - 1}-12-31`;
        if (qNum === 4) return `${yr}-03-31`;
      }
    }

    // 3. Fiscal Year: FY 2024, FY24, FY 26
    const fyM = s.match(/FY\s*(\d{2,4})/i);
    if (fyM) {
      let yr = parseInt(fyM[1], 10);
      if (yr < 100) yr += 2000;
      return isStart ? `${yr - 1}-04-01` : `${yr}-03-31`;
    }

    // 4. Month Year: March 2020, Dec 2021
    const myM = s.match(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*(20\d{2})\b/i);
    if (myM) {
      const monthsStart = { jan: '01-01', feb: '02-01', mar: '03-01', apr: '04-01', may: '05-01', jun: '06-01', jul: '07-01', aug: '08-01', sep: '09-01', oct: '10-01', nov: '11-01', dec: '12-01' };
      const monthsEnd = { jan: '01-31', feb: '02-28', mar: '03-31', apr: '04-30', may: '05-31', jun: '06-30', jul: '07-31', aug: '08-31', sep: '09-30', oct: '10-31', nov: '11-30', dec: '12-31' };
      const mKey = myM[1].toLowerCase().slice(0, 3);
      return `${myM[2]}-${isStart ? monthsStart[mKey] : monthsEnd[mKey]}`;
    }

    // 5. Bare 4-digit Year: 2023, 2026
    const yrM = s.match(/\b(20\d{2})\b/);
    if (yrM) {
      const yr = yrM[1];
      return isStart ? `${yr}-01-01` : `${yr}-12-31`;
    }

    // 6. Loose "Recent" / "Recent Quarters" fallback: default to 2 years ago
    if (/recent/i.test(s)) {
      const d = new Date();
      if (isStart) {
        d.setFullYear(d.getFullYear() - 2);
      }
      return d.toISOString().slice(0, 10);
    }

    return null;
  }

  function extractCatalystLabel(q, idx) {
    const cardPrefix = (typeof idx === 'number') ? `#${idx + 1} ` : '';
    if (q.chart_anchor && q.chart_anchor.short_label) {
      let lbl = q.chart_anchor.short_label.trim();
      if (lbl.includes(':') && !lbl.startsWith('#')) {
        lbl = lbl.split(':', 2)[1].trim();
      }
      if (lbl) {
        if (!lbl.startsWith('#') && cardPrefix) {
          lbl = cardPrefix + lbl;
        }
        return lbl;
      }
    }
    const title = q.title || 'Catalyst';
    let clean = title;
    if (title.includes(':')) {
      clean = title.split(':', 2)[1].trim();
    }
    return cardPrefix + clean.trim();
  }

  function getQuirkSecurity(q, context) {
    if (q.chart_anchor && q.chart_anchor.security) {
      const s = q.chart_anchor.security.toLowerCase();
      if (s === 'secondary' || s === 'pair') return s;
      return 'primary';
    }
    const title = (q.title || '').toLowerCase();
    const cat = (q.category || '').toLowerCase();
    if (cat.includes('pair') || cat.includes('spread') || title.includes('pair')) {
      return 'pair';
    }
    const secName = (context && context.metadata && (context.metadata.secondary_company || context.metadata.secondary_name)) || '';
    if (secName && title.includes(secName.toLowerCase())) {
      return 'secondary';
    }
    return 'primary';
  }

  function extractQuirkOverlays(targetType, plotEl) {
    // Benchmark chart (NIFTY50): strictly do NOT stamp stock-specific overlays
    if (targetType === 'benchmark') {
      return { shapes: [], annotations: [] };
    }

    const shapes = [];
    const annotations = [];
    const seenItems = new Set();
    const context = getContextData();
    const hasSubplots = !!(plotEl && plotEl.layout && (plotEl.layout.yaxis2 || plotEl.layout.yaxis3));

    // Determine target subplot yref for Price (Row 1) vs Valuation (Row 2)
    let peYref = 'y2 domain';
    if (plotEl && plotEl.layout) {
      if (plotEl.layout.yaxis2 && plotEl.layout.yaxis2.domain && plotEl.layout.yaxis2.domain[1] > 0.55) {
        // row 1 has secondary y (yaxis2) in pair mode, so row 2 is yaxis3
        peYref = 'y3 domain';
      }
    }

    // Query chart x-axis range for boundary clamping
    let xMin = null;
    let xMax = null;
    if (plotEl && plotEl.layout && plotEl.layout.xaxis && Array.isArray(plotEl.layout.xaxis.range)) {
      xMin = plotEl.layout.xaxis.range[0];
      xMax = plotEl.layout.xaxis.range[1];
    }
    const clampDate = (iso) => {
      if (!iso) return iso;
      if (xMin && iso < xMin) return xMin;
      if (xMax && iso > xMax) return xMax;
      return iso;
    };

    // Stagger counters with safe top padding to prevent overlapping pills or clipping behind headers
    let topSubplotCount = 0;
    let bottomSubplotCount = 0;
    const staggerLevels = [0.90, 0.76, 0.62];

    // 1. Synthesized Quirk Analyses
    if (quirkMemo && quirkMemo.quirk_analyses && quirkMemo.quirk_analyses.length > 0) {
      quirkMemo.quirk_analyses.forEach((q, idx) => {
        // Individual overlay toggle guard
        if (eventOverlayStates[idx] === false) return;
        const quirkSec = getQuirkSecurity(q, context);
        // Security routing guard
        if (targetType === 'primary' && quirkSec !== 'primary' && quirkSec !== 'pair') return;
        if (targetType === 'secondary' && quirkSec !== 'secondary' && quirkSec !== 'pair') return;

        const cat = (q.category || '').toLowerCase();
        let color = '#38BDF8';
        if (cat.includes('shock') || cat.includes('event')) color = '#F43F5E';
        else if (cat.includes('operational') || cat.includes('margin') || cat.includes('eps')) color = '#10B981';
        else if (cat.includes('capital') || cat.includes('share') || cat.includes('buyback')) color = '#F59E0B';

        const isValuation = cat.includes('valuation') || cat.includes('re-rating') || cat.includes('p/e') || cat.includes('multiple');
        const shortLabel = extractCatalystLabel(q, idx);

        let yPos;
        if (isValuation) {
          yPos = staggerLevels[bottomSubplotCount % 3];
          bottomSubplotCount++;
        } else {
          yPos = staggerLevels[topSubplotCount % 3];
          topSubplotCount++;
        }

        const anchor = q.chart_anchor || {};
        const isRange = anchor.type === 'range' || /(?:3y|4y|5y|multi-year|cagr|to fy|through|regime)/i.test(`${q.title || ''} ${q.data_observation || ''}`);
        const eventId = q.event_id || `EVT-${String(idx + 1).padStart(2, '0')}`;
        let catalystClean = shortLabel;
        if (catalystClean.startsWith('#')) {
          catalystClean = catalystClean.replace(/^#\d+\s*/, '');
        }
        if (catalystClean.includes(':')) {
          catalystClean = catalystClean.split(':', 2)[1].trim();
        }

        const cleanRationale = (q.market_rationale || q.data_observation || '').replace(/"/g, "'");
        const fullQuirkText = `${q.title || ''} ${q.data_observation || ''} ${q.market_rationale || ''} ${q.date_or_period || ''}`;

        if (isRange) {
          // Range band: start_date to end_date
          let startDateStr = anchor.start_date || (q.date_range && q.date_range[0]) || q.date_or_period;
          let endDateStr = anchor.end_date || (q.date_range && q.date_range[1]);

          if (!startDateStr || !endDateStr) {
            const rangeM = fullQuirkText.match(/(?:Q[1-4]\s*FY\s*\d{2,4}|FY\s*\d{2,4}|\b20\d{2})\s*(?:to|-|–|through)\s*(?:Q[1-4]\s*FY\s*\d{2,4}|FY\s*\d{2,4}|\b20\d{2})/i);
            if (rangeM) {
              const parts = rangeM[0].split(/(?:to|-|–|through)/i);
              startDateStr = startDateStr || parts[0].trim();
              endDateStr = endDateStr || parts[1].trim();
            }
          }

          if (!startDateStr) {
            const singleM = fullQuirkText.match(/(?:Q[1-4]\s*FY\s*\d{2,4}|FY\s*\d{2,4}|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*20\d{2}\b|\b20\d{2}\b)/i);
            if (singleM) {
              startDateStr = singleM[0].trim();
            } else {
              startDateStr = 'Recent';
            }
          }

          if (!endDateStr) {
            endDateStr = new Date().toISOString().slice(0, 10);
          }

          const isoStart = parseDateToIso(startDateStr, true);
          const isoEnd = parseDateToIso(endDateStr, false);

          const seenKey = `range_${eventId}_${isoStart}_${isoEnd}`;
          if (isoStart && isoEnd && !seenItems.has(seenKey)) {
            seenItems.add(seenKey);

            const clampedStart = clampDate(isoStart);
            const clampedEnd = clampDate(isoEnd);

            // 1. Crisp vertical dotted line at start_date (onset)
            shapes.push({
              type: 'line',
              x0: clampedStart,
              x1: clampedStart,
              y0: 0,
              y1: 1,
              yref: 'paper',
              line: {
                color: color,
                width: 1.5,
                dash: 'dot'
              },
              _is_quirk_overlay: true
            });

            // 2. Only shade short spans (<= 180 days); multi-year spans (e.g. EVT-03, EVT-04) keep clean vertical onset lines
            const spanDays = (new Date(isoEnd) - new Date(isoStart)) / 86400000;
            if (isFinite(spanDays) && spanDays > 0 && spanDays <= 180) {
              shapes.push({
                type: 'rect',
                x0: clampedStart,
                x1: clampedEnd,
                y0: 0,
                y1: 1,
                yref: 'paper',
                fillcolor: hexToRgba(color, 0.08),
                line: { width: 0 },
                _is_quirk_overlay: true
              });
            }

            const compactDate = formatCompactDateRange(startDateStr, endDateStr);
            const pillText = compactDate
              ? `⚡ ${eventId} ${catalystClean} (${compactDate})`
              : `⚡ ${eventId} ${catalystClean}`;

            annotations.push({
              x: clampedStart,
              y: yPos,
              yref: hasSubplots ? (isValuation ? peYref : 'y domain') : 'paper',
              xanchor: 'left',
              yanchor: 'top',
              text: pillText,
              hovertext: `${isoStart} → ${isoEnd}: ${cleanRationale}`,
              hoverinfo: 'text',
              showarrow: false,
              bgcolor: 'rgba(11, 16, 27, 0.95)',
              bordercolor: color,
              borderwidth: 1.5,
              borderpad: 4,
              font: {
                size: 10,
                color: '#F8FAFC',
                family: 'Plus Jakarta Sans, sans-serif',
                weight: 600
              },
              _is_quirk_overlay: true
            });
          }
        } else {
          // Point catalyst: vertical line + badge
          let dateStr = anchor.start_date || (q.date_range && q.date_range[0]) || q.date_or_period;
          if (!dateStr) {
            const singleM = fullQuirkText.match(/(?:Q[1-4]\s*FY\s*\d{2,4}|FY\s*\d{2,4}|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*20\d{2}\b|\b20\d{2}\b)/i);
            if (singleM) {
              dateStr = singleM[0].trim();
            } else {
              dateStr = 'Recent';
            }
          }
          const isoDate = parseDateToIso(dateStr, false);

          const seenKey = `point_${eventId}_${isoDate}`;
          if (isoDate && !seenItems.has(seenKey)) {
            seenItems.add(seenKey);

            const clampedDate = clampDate(isoDate);

            // Crisp vertical dotted onset line
            shapes.push({
              type: 'line',
              x0: clampedDate,
              x1: clampedDate,
              y0: 0,
              y1: 1,
              yref: 'paper',
              line: {
                color: color,
                width: 1.5,
                dash: 'dot'
              },
              _is_quirk_overlay: true
            });

            const compactPointDate = formatCompactDate(dateStr);
            const pillText = compactPointDate
              ? `⚡ ${eventId} ${catalystClean} (${compactPointDate})`
              : `⚡ ${eventId} ${catalystClean}`;

            annotations.push({
              x: clampedDate,
              y: yPos,
              yref: hasSubplots ? (isValuation ? peYref : 'y domain') : 'paper',
              xanchor: 'left',
              yanchor: 'top',
              text: pillText,
              hovertext: `${isoDate}: ${cleanRationale}`,
              hoverinfo: 'text',
              showarrow: false,
              bgcolor: 'rgba(11, 16, 27, 0.95)',
              bordercolor: color,
              borderwidth: 1.5,
              borderpad: 4,
              font: {
                size: 10,
                color: '#F8FAFC',
                family: 'Plus Jakarta Sans, sans-serif',
                weight: 600
              },
              _is_quirk_overlay: true
            });
          }
        }
      });
    }

    // 2. Preprocessor Fallback (Valuation Regime Shifts) if Quirk not yet run
    if (context && (!quirkMemo || !quirkMemo.quirk_analyses || quirkMemo.quirk_analyses.length === 0)) {
      const autoFlags = context.auto_flags || {};
      const vShifts = autoFlags.valuation_regime_shifts || {};
      const secKey = targetType === 'secondary' ? 'secondary' : 'primary';
      const vs = vShifts[secKey];

      if (vs) {
        const infQ = vs.inflection_quarter;
        const d = parseDateToIso(infQ, true);
        if (d && !seenItems.has(`regime_${d}`)) {
          seenItems.add(`regime_${d}`);
          shapes.push({
            type: 'line',
            x0: d,
            x1: d,
            y0: 0,
            y1: 1,
            yref: 'paper',
            line: { color: '#38BDF8', width: 1.5, dash: 'dot' },
            _is_quirk_overlay: true
          });
          annotations.push({
            x: d,
            y: 0.88,
            yref: hasSubplots ? 'y2 domain' : 'paper',
            xanchor: 'left',
            text: `⚡ Valuation ${vs.regime_direction === 're-rating' ? 'Re-rating' : 'De-rating'} (${infQ})`,
            showarrow: false,
            bgcolor: 'rgba(11, 16, 27, 0.92)',
            bordercolor: '#38BDF8',
            borderwidth: 1,
            borderpad: 4,
            font: { size: 10, color: '#F8FAFC', family: 'Plus Jakarta Sans, sans-serif' }
          });
        }
      }
    }

    window.__quirkLedgerOverlays[targetType] = { shapes, annotations };
    return { shapes, annotations };
  }

  function snapAnchorToPlot(anchor, plotEl) {
    if (!anchor || !plotEl || !Array.isArray(plotEl.data)) return null;
    const rawAnchorDate = anchor.anchor_date || anchor.start_date;
    const isoTarget = parseDateToIso(rawAnchorDate, true);
    if (!isoTarget) return null;

    const targetMs = new Date(isoTarget + 'T00:00:00Z').getTime();
    if (!isFinite(targetMs)) return null;

    const isPe = (anchor.target_subplot || '').toLowerCase() === 'pe';
    let targetTrace = null;
    if (isPe) {
      targetTrace = plotEl.data.find(t => {
        const nm = (t.name || '').toLowerCase();
        return Array.isArray(t.x) && t.x.length > 0 && (nm.includes('ttm p/e') || nm.includes('p/e ratio'));
      });
    } else {
      targetTrace = plotEl.data.find(t => {
        const nm = (t.name || '').toLowerCase();
        const ya = t.yaxis || 'y';
        return ya === 'y' && Array.isArray(t.x) && t.x.length > 0 &&
          !nm.includes('bear phase') && !nm.includes('sd') && !nm.includes('median') &&
          !nm.includes('peg') && !nm.includes('relative value');
      });
    }
    if (!targetTrace) {
      targetTrace = plotEl.data.find(t => Array.isArray(t.x) && t.x.length > 0 && Array.isArray(t.y) && t.y.length > 0);
    }
    if (!targetTrace || !Array.isArray(targetTrace.x) || !Array.isArray(targetTrace.y)) return null;

    const traceX = targetTrace.x;
    const traceY = targetTrace.y;
    const yAxisShort = targetTrace.yaxis || 'y';
    const yAxisLayoutKey = yAxisShort === 'y' ? 'yaxis' : ('yaxis' + yAxisShort.slice(1));
    const yAxisLayout = (plotEl.layout && plotEl.layout[yAxisLayoutKey]) || {};
    const isLog = (yAxisLayout.type === 'log');

    let minMs = Infinity;
    let maxMs = -Infinity;
    let bestIdx = -1;
    let bestDiff = Infinity;
    let bestMs = targetMs;

    for (let i = 0; i < traceX.length; i++) {
      const yVal = Number(traceY[i]);
      if (!isFinite(yVal) || (isLog && yVal <= 0)) continue;
      const xIso = String(traceX[i]).slice(0, 10);
      const ms = new Date(xIso + 'T00:00:00Z').getTime();
      if (!isFinite(ms)) continue;
      if (ms < minMs) minMs = ms;
      if (ms > maxMs) maxMs = ms;
      const diff = Math.abs(ms - targetMs);
      if (diff < bestDiff) {
        bestDiff = diff;
        bestIdx = i;
        bestMs = ms;
      }
    }

    if (bestIdx === -1 || !isFinite(minMs) || !isFinite(maxMs)) return null;
    // Ensure target falls within reasonable range of chart history (+-90 days)
    const maxAllowanceMs = 90 * 86400000;
    if (targetMs < (minMs - maxAllowanceMs) || targetMs > (maxMs + maxAllowanceMs)) {
      return null;
    }

    const rawY = Number(traceY[bestIdx]);
    const yCoord = (isLog && rawY > 0) ? Math.log10(rawY) : rawY;
    const snappedX = traceX[bestIdx];
    const isoDate = String(snappedX).slice(0, 10);
    const ratio = (maxMs > minMs) ? ((bestMs - minMs) / (maxMs - minMs)) : (bestIdx / Math.max(1, traceX.length - 1));
    const isRightEdge = ratio >= 0.80;

    return {
      snappedX,
      isoDate,
      yCoord,
      xRef: targetTrace.xaxis || 'x',
      yRef: yAxisShort,
      isRightEdge,
      isPe
    };
  }

  function buildChatPinOverlay(pin, plotEl) {
    const snapped = snapAnchorToPlot(pin, plotEl);
    if (!snapped) return null;

    const color = snapped.isPe ? '#38BDF8' : '#F59E0B';
    const domainYRef = snapped.yRef === 'y' ? 'y domain' : `${snapped.yRef} domain`;
    const labelText = cleanEditorialUiText(pin.label || pin.short_label || 'Pinned Event');

    return {
      shape: {
        type: 'line',
        x0: snapped.snappedX,
        x1: snapped.snappedX,
        xref: snapped.xRef,
        y0: 0,
        y1: 1,
        yref: domainYRef,
        line: { color: color, width: 2, dash: 'dash' },
        _is_quirk_overlay: true,
        _is_chat_pin: true
      },
      annotation: {
        x: snapped.snappedX,
        y: snapped.yCoord,
        xref: snapped.xRef,
        yref: snapped.yRef,
        xanchor: snapped.isRightEdge ? 'right' : 'left',
        ax: snapped.isRightEdge ? -18 : 18,
        ay: -28,
        text: `📌 ${pin.id} ${labelText}`,
        hovertext: `${snapped.isoDate}: ${labelText}`,
        hoverinfo: 'text',
        showarrow: true,
        arrowhead: 2,
        arrowsize: 1,
        arrowcolor: color,
        bgcolor: 'rgba(11, 16, 27, 0.95)',
        bordercolor: color,
        borderwidth: 1.5,
        borderpad: 4,
        font: { size: 10, color: '#F8FAFC', family: 'Plus Jakarta Sans, sans-serif', weight: 600 },
        _is_quirk_overlay: true,
        _is_chat_pin: true
      }
    };
  }

  function pinChatOverlay(anchor, opts = {}) {
    if (!anchor || !window.Plotly) return false;

    const sec = (anchor.security === 'secondary') ? 'secondary' : 'primary';
    const targetCardId = sec === 'secondary' ? 'ia-secondary-stock-card' : 'ia-primary-stock-card';
    const card = document.getElementById(targetCardId);
    if (!card) return false;
    const plotEl = card.querySelector('.plotly-graph-div, .js-plotly-plot');
    if (!plotEl) return false;

    const snapped = snapAnchorToPlot(anchor, plotEl);
    if (!snapped) return false;

    const label = cleanEditorialUiText(anchor.label || anchor.short_label || 'Pinned Event');
    const targetSubplot = (anchor.target_subplot || 'price').toLowerCase() === 'pe' ? 'pe' : 'price';

    const existing = window.__quirkChatPins.find(
      p => p.security === sec && p.anchor_date === snapped.isoDate && p.label === label && p.target_subplot === targetSubplot
    );
    if (!existing) {
      const pinId = `CHAT-${String(window.__quirkChatPins.length + 1).padStart(2, '0')}`;
      window.__quirkChatPins.push({
        id: pinId,
        security: sec,
        anchor_date: snapped.isoDate,
        label: label,
        target_subplot: targetSubplot
      });
    }

    // Synchronize checkboxes so overlays render cleanly together
    document.querySelectorAll('.chk-quirk-overlays').forEach((chk) => {
      chk.checked = true;
    });
    overlaysActive = true;
    reapplyAllOverlays();
    updateOverlayPillCount();

    if (opts && opts.scrollToChart === true) {
      if (window.iaSwitchSubTab) window.iaSwitchSubTab('charts');
      setTimeout(() => {
        card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }, 150);
    }
    return true;
  }

  function getOverlayCount() {
    if (!quirkMemo || !Array.isArray(quirkMemo.quirk_analyses)) return 0;
    return quirkMemo.quirk_analyses.filter((q, idx) => {
      const hasAnchor = q.chart_anchor && q.chart_anchor.short_label;
      const isEnabled = eventOverlayStates[idx] !== false;
      return hasAnchor && isEnabled;
    }).length;
  }

  function getTotalOverlayCount() {
    if (!quirkMemo || !Array.isArray(quirkMemo.quirk_analyses)) return 0;
    return quirkMemo.quirk_analyses.filter(q => q.chart_anchor && q.chart_anchor.short_label).length;
  }

  function updateOverlayPillCount() {
    const pillText = document.getElementById('ia-chart-overlay-count-text');
    if (!pillText) return;
    const activeCount = getOverlayCount();
    const totalCount = getTotalOverlayCount();
    if (totalCount === 0) {
      pillText.innerHTML = 'Active Overlays: <b>0 Events Overlaid</b>';
    } else if (overlaysActive) {
      pillText.innerHTML = `Active Overlays: <b>${activeCount} of ${totalCount} Events Overlaid</b>`;
    } else {
      pillText.innerHTML = `Active Overlays: <span style="color: #94A3B8;">Hidden (${totalCount} available)</span>`;
    }
  }

  function reapplyAllOverlays() {
    if (!window.Plotly) return;

    const targetConfigs = [
      { id: 'ia-primary-stock-card', type: 'primary' },
      { id: 'ia-secondary-stock-card', type: 'secondary' },
      { id: 'ia-benchmark-stock-card', type: 'benchmark' }
    ];

    targetConfigs.forEach(cfg => {
      const card = document.getElementById(cfg.id);
      if (!card) return;
      const plotEl = card.querySelector('.plotly-graph-div, .js-plotly-plot');
      if (!plotEl) return;

      if (!plotEl._ia_baseline_shapes) {
        plotEl._ia_baseline_shapes = (plotEl.layout && Array.isArray(plotEl.layout.shapes))
          ? JSON.parse(JSON.stringify(plotEl.layout.shapes))
          : [];
      }
      if (!plotEl._ia_baseline_annotations) {
        plotEl._ia_baseline_annotations = (plotEl.layout && Array.isArray(plotEl.layout.annotations))
          ? JSON.parse(JSON.stringify(plotEl.layout.annotations))
          : [];
      }

      if (overlaysActive) {
        const ledgerOut = extractQuirkOverlays(cfg.type, plotEl);
        const chatShapes = [];
        const chatAnnotations = [];
        if (cfg.type !== 'benchmark' && Array.isArray(window.__quirkChatPins)) {
          window.__quirkChatPins.forEach((pin) => {
            const pSec = pin.security === 'secondary' ? 'secondary' : 'primary';
            if (pSec === cfg.type) {
              const built = buildChatPinOverlay(pin, plotEl);
              if (built) {
                chatShapes.push(built.shape);
                chatAnnotations.push(built.annotation);
              }
            }
          });
        }
        const combinedShapes = [...plotEl._ia_baseline_shapes, ...ledgerOut.shapes, ...chatShapes];
        const combinedAnnotations = [...plotEl._ia_baseline_annotations, ...ledgerOut.annotations, ...chatAnnotations];

        Plotly.relayout(plotEl, {
          shapes: combinedShapes,
          annotations: combinedAnnotations
        });
      } else {
        Plotly.relayout(plotEl, {
          shapes: plotEl._ia_baseline_shapes || [],
          annotations: plotEl._ia_baseline_annotations || []
        });
      }
    });
  }

  function applyCurrentOverlaysToPlotly() {
    reapplyAllOverlays();
  }

  function toggleSingleEventOverlay(eventIdx) {
    if (typeof eventOverlayStates[eventIdx] === 'undefined') {
      eventOverlayStates[eventIdx] = false;
    } else {
      eventOverlayStates[eventIdx] = !eventOverlayStates[eventIdx];
    }

    if (eventOverlayStates[eventIdx]) {
      overlaysActive = true;
      document.querySelectorAll('.chk-quirk-overlays').forEach((chk) => {
        chk.checked = true;
      });
    }

    document.querySelectorAll(`.btn-event-overlay[data-event-idx="${eventIdx}"]`).forEach(btn => {
      const isActive = eventOverlayStates[eventIdx] !== false;
      btn.classList.toggle('active', isActive);
      btn.style.background = isActive ? 'rgba(56, 189, 248, 0.2)' : 'rgba(30, 41, 59, 0.6)';
      btn.style.borderColor = isActive ? '#38BDF8' : 'rgba(56, 189, 248, 0.25)';
      btn.style.color = isActive ? '#38BDF8' : '#94A3B8';
      btn.innerText = isActive ? '⚡ Overlaid' : '➕ Overlay';
    });

    applyCurrentOverlaysToPlotly();
    updateOverlayPillCount();
  }

  function toggleQuirkOverlays(enabled) {
    overlaysActive = !!enabled;
    document.querySelectorAll('.chk-quirk-overlays').forEach((chk) => {
      chk.checked = overlaysActive;
    });

    // Synchronize individual event buttons
    document.querySelectorAll('.btn-event-overlay').forEach(btn => {
      const idx = parseInt(btn.getAttribute('data-event-idx'), 10);
      eventOverlayStates[idx] = overlaysActive;
      btn.classList.toggle('active', overlaysActive);
      btn.style.background = overlaysActive ? 'rgba(56, 189, 248, 0.2)' : 'rgba(30, 41, 59, 0.6)';
      btn.style.borderColor = overlaysActive ? '#38BDF8' : 'rgba(56, 189, 248, 0.25)';
      btn.style.color = overlaysActive ? '#38BDF8' : '#94A3B8';
      btn.innerText = overlaysActive ? '⚡ Overlaid' : '➕ Overlay';
    });

    applyCurrentOverlaysToPlotly();
    updateOverlayPillCount();
  }

  function filterEvents(filterType, filterVal, triggerEl) {
    if (filterType === 'category') currentCategoryFilter = filterVal;
    if (filterType === 'engine') currentEngineFilter = filterVal;

    document.querySelectorAll(`.cq-filter-pill[data-filter-type="${filterType}"]`).forEach((btn) => {
      btn.classList.toggle('active', btn === triggerEl);
    });

    const rows = document.querySelectorAll('.cq-ledger-row, .cq-event-card-item');
    let visibleCount = 0;
    rows.forEach((row) => {
      const rowCat = (row.getAttribute('data-category') || '').toLowerCase();
      const rowEngines = (row.getAttribute('data-engines') || '').toLowerCase();

      const matchCat = (currentCategoryFilter === 'all') || rowCat.includes(currentCategoryFilter.toLowerCase());
      const matchEngine = (currentEngineFilter === 'all') || rowEngines.includes(currentEngineFilter.toLowerCase());

      if (matchCat && matchEngine) {
        row.style.display = '';
        visibleCount++;
      } else {
        row.style.display = 'none';
      }
    });

    const countEl = document.getElementById('cq-cards-count');
    if (countEl) {
      countEl.innerText = `Showing ${visibleCount} of ${rows.length} Items`;
    }
  }

  // ─── BYOK Status Sync Helpers ───────────────────────────────────────────────
  function _hasByokKey() {
    if (window.RC_BYOK) {
      if (typeof window.RC_BYOK.hasKeys === 'function' && window.RC_BYOK.hasKeys()) return true;
      if (typeof window.RC_BYOK.getConfig === 'function') {
        const cfg = window.RC_BYOK.getConfig();
        if (cfg && (cfg.llmApiKey || cfg.llm_key || cfg.gemini_key || cfg.openai_key || cfg.groq_key)) return true;
      }
    }
    return false;
  }

  function syncFloatingBadgeWithByok() {
    if (isAnalyzing) return;
    if (_hasByokKey()) {
      if (quirkMemo !== null) {
        setFloatingStatus('ready', 'Active');
      } else {
        setFloatingStatus('ready', 'Ready');
      }
    } else {
      if (quirkMemo !== null) {
        setFloatingStatus('ready', 'Active');
      } else {
        setFloatingStatus('idle', 'Ask AI');
      }
    }
  }

  // Sync floating Quirk button with <byok-settings> modal updates and DOM load
  window.addEventListener('rc-byok-updated', function () {
    syncFloatingBadgeWithByok();
    const warn = document.getElementById('cq-search-warning');
    if (warn && _hasByokKey()) {
      warn.style.display = 'none';
    }
  });
  document.addEventListener('DOMContentLoaded', syncFloatingBadgeWithByok);

  // Master Trigger for Captain Quirk (Invoked by Header Button or Direct Call)
  function triggerCaptainQuirk() {
    // 1. Switch to Quirk Events & Memo subtab
    if (window.iaSwitchSubTab) {
      window.iaSwitchSubTab('quirk');
    }
    // 2. Open Persistent Chat Drawer
    openDrawer();

    // 3. If analysis context is available, but Quirk hasn't been summoned yet, summon it now!
    if (!isAnalyzing && quirkMemo === null) {
      summonCaptainQuirk();
    }
  }

  // ─── Debug Trace Inspector ───────────────────────────────────────────────────
  function iaToggleDebugTrace() {
    const drawer = document.getElementById('cq-debug-drawer');
    if (!drawer) return;
    drawer.style.display = (drawer.style.display === 'none' || !drawer.style.display) ? 'block' : 'none';
  }

  function iaExportDebugTrace() {
    const trace = window.__quirkDebugTrace || window._lastQuirkDebugTrace;
    if (!trace) {
      alert('No debug trace available yet. Run Captain Quirk first.');
      return;
    }
    const ticker = (getPrimaryTicker() || 'UNKNOWN').replace(/[^A-Za-z0-9._-]/g, '_');
    const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    const filename = `quirk_trace_${ticker}_${ts}.json`;
    const blob = new Blob([JSON.stringify(trace, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 1000);
  }

  // Global activation hook
  window.initCaptainQuirk = initCaptainQuirk;
  window.openCaptainQuirkDrawer = openDrawer;
  window.closeCaptainQuirkDrawer = closeDrawer;
  window.toggleCaptainQuirkDrawer = toggleDrawer;
  window.summonCaptainQuirk = summonCaptainQuirk;
  window.triggerCaptainQuirk = triggerCaptainQuirk;
  window.iaToggleQuirkOverlays = toggleQuirkOverlays;
  window.iaToggleSingleEventOverlay = toggleSingleEventOverlay;
  window.iaFilterEvents = filterEvents;
  window.iaPinChatOverlay = pinChatOverlay;
  window.reapplyAllOverlays = reapplyAllOverlays;
  window.applyCurrentOverlaysToPlotly = reapplyAllOverlays;
  window.iaToggleDebugTrace = iaToggleDebugTrace;
  window.iaExportDebugTrace = iaExportDebugTrace;
})();

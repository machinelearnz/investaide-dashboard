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
    const currentTicker = (context && context.metadata && (context.metadata.primary_ticker || context.metadata.ticker)) || null;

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

      // Keep floating button dot green
      setFloatingStatus('ready', 'Active');
      updateOverlayPillCount();
      return;
    }

    // Only perform full reset if ticker changed or explicit forceReset
    if (forceReset || (currentTicker && currentTicker !== activeTicker)) {
      activeTicker = currentTicker;
      quirkMemo = null;
      chatHistory = [];
      eventOverlayStates = {};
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
  function openDrawer() {
    const drawer = document.getElementById('cq-floating-drawer');
    const backdrop = document.getElementById('cq-drawer-backdrop');
    if (drawer) {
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
      drawer.style.transform = 'translateX(100%)';
    }
    if (backdrop) {
      backdrop.style.opacity = '0';
      setTimeout(() => {
        backdrop.style.display = 'none';
      }, 250);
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
        setFloatingStatus('ready', 'Active');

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
    if (execEl) execEl.innerText = memo.executive_summary || '';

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
      const hasDate = (anchor && (anchor.start_date || anchor.short_label)) || (q.date_range && q.date_range[0]);
      if (hasDate) {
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
          <td style="padding: 12px 14px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06); white-space: nowrap; min-width: 115px; width: 115px;">
            <div class="d-flex flex-column" style="gap: 5px;">
              <span class="badge" style="background: rgba(56, 189, 248, 0.15); color: #38BDF8; font-family: 'JetBrains Mono', monospace; font-size: 0.72rem; font-weight: 700; border: 1px solid rgba(56, 189, 248, 0.3); padding: 3px 6px; width: fit-content;">
                ${eventId}
              </span>
              ${compactDate ? `<span style="color: #94A3B8; font-size: 0.72rem; font-family: 'JetBrains Mono', monospace; white-space: nowrap;">📅 ${compactDate}</span>` : ''}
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
            <div class="mb-1" style="color: #F1F5F9; font-weight: 600; font-size: 0.82rem; line-height: 1.35;">${q.title}</div>
            <p class="mb-1" style="color: #94A3B8; font-size: 0.78rem; line-height: 1.4;">${q.data_observation}</p>
            ${impactMetricsHtml}
          </td>

          <!-- Col 4: Grounded Rationale & Sources -->
          <td style="padding: 12px 14px; vertical-align: top; border-bottom: 1px solid rgba(255, 255, 255, 0.06);">
            <div class="d-flex align-items-center justify-content-between mb-1" style="gap: 8px;">
              <span style="font-size: 0.68rem; color: #10B981; text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Catalyst & Context</span>
              ${rowEnginesHtml}
            </div>
            <p class="mb-1" style="color: #E2E8F0; font-size: 0.8rem; line-height: 1.42;">${q.market_rationale}</p>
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
        appendChatBubble('assistant', data.answer, data.citations, data.chart_anchor);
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

  function appendChatBubble(role, text, citations, chartAnchor) {
    ['cq-chat-history', 'cq-drawer-chat-history'].forEach(paneId => {
      const historyPane = document.getElementById(paneId);
      if (!historyPane) return;

      const wrap = document.createElement('div');
      wrap.className = 'd-flex align-items-start gap-2';

      if (role === 'user') {
        wrap.style.justifyContent = 'flex-end';
        wrap.innerHTML = `
          <div style="background: #0E8CE4; color: #FFFFFF; border-radius: 8px; padding: 8px 13px; font-size: 0.82rem; max-width: 82%; line-height: 1.45;">
            ${text}
          </div>
        `;
      } else {
        let citHtml = '';
        if (citations && citations.length > 0) {
          citHtml = `
            <div class="mt-2 pt-2 border-top border-secondary" style="font-size: 0.72rem; color: #94A3B8;">
              <b>Grounded Sources:</b>
              ${citations.map(c => {
                const isExa = (c.source_engine || '').includes('Exa');
                const badge = isExa ? '<span style="font-size:0.6rem; color:#c084fc; background:rgba(168,85,247,0.15); border:1px solid rgba(168,85,247,0.4); padding:1px 4px; border-radius:3px; margin-left:3px;">Exa</span>' : '<span style="font-size:0.6rem; color:#38bdf8; background:rgba(56,189,248,0.15); border:1px solid rgba(56,189,248,0.4); padding:1px 4px; border-radius:3px; margin-left:3px;">Tavily</span>';
                return `<a href="${c.url}" target="_blank" style="color: #38BDF8; margin-left: 5px;">${c.title}</a>${badge}`;
              }).join(', ')}
            </div>
          `;
        }

        let pinHtml = '';
        if (chartAnchor && (chartAnchor.start_date || chartAnchor.short_label)) {
          pinHtml = `
            <div class="mt-2 pt-2 border-top border-secondary d-flex align-items-center justify-content-between flex-wrap" style="gap: 6px;">
              <button type="button" class="btn btn-sm btn-pin-chart d-inline-flex align-items-center gap-1" style="background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.35); color: #38BDF8; font-size: 0.72rem; padding: 3px 8px; border-radius: 6px; cursor: pointer; transition: all 0.2s;" onmouseover="this.style.background='rgba(56, 189, 248, 0.25)'" onmouseout="this.style.background='rgba(56, 189, 248, 0.12)'">
                <span>📌 Pin to Chart (${chartAnchor.short_label || 'Event'})</span>
              </button>
            </div>
          `;
        }

        wrap.innerHTML = `
          <div style="background: #0E8CE4; color: #FFF; width: 24px; height: 24px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.72rem; font-weight: bold; flex-shrink: 0;">CQ</div>
          <div style="background: #131D2E; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 9px 13px; color: #E2E8F0; font-size: 0.82rem; line-height: 1.5; max-width: 88%;">
            ${text}
            ${citHtml}
            ${pinHtml}
          </div>
        `;

        if (chartAnchor) {
          const pinBtn = wrap.querySelector('.btn-pin-chart');
          if (pinBtn) {
            pinBtn.addEventListener('click', function() {
              if (window.iaPinChatOverlay) {
                window.iaPinChatOverlay(chartAnchor);
              }
              this.innerHTML = '<span>✓ Pinned to Chart</span>';
              this.style.background = 'rgba(16, 185, 129, 0.2)';
              this.style.borderColor = '#10B981';
              this.style.color = '#10B981';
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

    // Debounced Observer: Only resets if the underlying active stock ticker actually changes
    let debounceTimer = null;
    const obsTarget = document.getElementById('ia-analysis-window');
    if (obsTarget && window.MutationObserver) {
      const observer = new MutationObserver(() => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => {
          const currentCtx = getContextData();
          const currentTkr = (currentCtx && currentCtx.metadata && (currentCtx.metadata.primary_ticker || currentCtx.metadata.ticker)) || null;
          if (currentTkr !== activeTicker) {
            initCaptainQuirk(true);
          }
        }, 400);
      });
      observer.observe(obsTarget, { childList: true });
    }

    // Floating Button Toggle
    const floatingBtn = document.getElementById('cq-floating-btn');
    if (floatingBtn) {
      floatingBtn.addEventListener('click', () => {
        const drawer = document.getElementById('cq-floating-drawer');
        if (drawer && drawer.style.transform === 'translateX(0px)') {
          closeDrawer();
        } else {
          openDrawer();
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

    // 2. Fiscal Year: FY 2024, FY24, FY 26
    const fyM = s.match(/FY\s*(\d{2,4})/i);
    if (fyM) {
      let yr = parseInt(fyM[1], 10);
      if (yr < 100) yr += 2000;
      return isStart ? `${yr - 1}-04-01` : `${yr}-03-31`;
    }

    // 3. Quarter in FY: Q1 FY24, Q4 FY2026, Q3 FY23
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

    // Stagger counters to prevent overlapping pills on the same subplot
    let topSubplotCount = 0;
    let bottomSubplotCount = 0;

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

        // Calculate staggered vertical coordinate (0.98, 0.86, 0.74)
        let yPos;
        const staggerLevels = [0.98, 0.86, 0.74];
        if (isValuation) {
          yPos = staggerLevels[bottomSubplotCount % 3];
          bottomSubplotCount++;
        } else {
          yPos = staggerLevels[topSubplotCount % 3];
          topSubplotCount++;
        }

        const anchor = q.chart_anchor || {};
        const isRange = anchor.type === 'range' || /(?:3y|4y|5y|multi-year|cagr|to fy|through|regime)/i.test(q.title + ' ' + q.data_observation);
        const eventId = q.event_id || `EVT-${String(idx + 1).padStart(2, '0')}`;
        let catalystClean = shortLabel;
        if (catalystClean.startsWith('#')) {
          catalystClean = catalystClean.replace(/^#\d+\s*/, '');
        }
        if (catalystClean.includes(':')) {
          catalystClean = catalystClean.split(':', 2)[1].trim();
        }

        const cleanRationale = (q.market_rationale || q.data_observation || '').replace(/"/g, "'");

        if (isRange) {
          // Range band: start_date to end_date
          let startDateStr = anchor.start_date;
          let endDateStr = anchor.end_date;

          if (!startDateStr || !endDateStr) {
            const text = `${q.title} ${q.data_observation}`;
            const rangeM = text.match(/(?:FY\s*\d{2,4}|\b20\d{2})\s*(?:to|-|through)\s*(FY\s*\d{2,4}|\b20\d{2})/i);
            if (rangeM) {
              const parts = rangeM[0].split(/(?:to|-|through)/i);
              startDateStr = startDateStr || parts[0].trim();
              endDateStr = endDateStr || parts[1].trim();
            } else {
              startDateStr = startDateStr || q.title;
              endDateStr = endDateStr || new Date().toISOString().slice(0, 10);
            }
          }

          const isoStart = parseDateToIso(startDateStr, true);
          const isoEnd = parseDateToIso(endDateStr, false);

          if (isoStart && isoEnd && !seenItems.has(`range_${isoStart}_${isoEnd}`)) {
            seenItems.add(`range_${isoStart}_${isoEnd}`);

            // 1. Crisp vertical dotted line at start_date (onset) for EVERY active overlay
            shapes.push({
              type: 'line',
              x0: isoStart,
              x1: isoStart,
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

            // 2. Shaded rect between isoStart and isoEnd
            shapes.push({
              type: 'rect',
              x0: isoStart,
              x1: isoEnd,
              y0: 0,
              y1: 1,
              yref: 'paper',
              fillcolor: hexToRgba(color, 0.08),
              line: { width: 0 },
              _is_quirk_overlay: true
            });

            const compactDate = formatCompactDateRange(startDateStr, endDateStr);
            const pillText = compactDate
              ? `⚡ ${eventId} ${catalystClean} (${compactDate})`
              : `⚡ ${eventId} ${catalystClean}`;

            annotations.push({
              x: isoStart,
              y: yPos,
              yref: hasSubplots ? (isValuation ? 'y2 domain' : 'y domain') : 'paper',
              xanchor: 'left',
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
          const dateStr = anchor.start_date || q.title || q.data_observation;
          const isoDate = parseDateToIso(dateStr, false);

          if (isoDate && !seenItems.has(`point_${isoDate}_${shortLabel}`)) {
            seenItems.add(`point_${isoDate}_${shortLabel}`);

            // Crisp vertical dotted onset line
            shapes.push({
              type: 'line',
              x0: isoDate,
              x1: isoDate,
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
              x: isoDate,
              y: yPos,
              yref: hasSubplots ? (isValuation ? 'y2 domain' : 'y domain') : 'paper',
              xanchor: 'left',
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
            type: 'rect',
            x0: d,
            x1: new Date().toISOString().slice(0, 10),
            y0: 0,
            y1: 1,
            yref: 'paper',
            fillcolor: 'rgba(56, 189, 248, 0.08)',
            line: { width: 0 }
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

    return { shapes, annotations };
  }

  function pinChatOverlay(anchor) {
    if (!anchor || !window.Plotly) return;

    let targetCardId = 'ia-primary-stock-card';
    if (anchor.security === 'secondary') {
      targetCardId = 'ia-secondary-stock-card';
    }

    const card = document.getElementById(targetCardId);
    if (!card) return;
    const plotEl = card.querySelector('.plotly-graph-div');
    if (!plotEl) return;

    if (!plotEl._ia_baseline_shapes) {
      plotEl._ia_baseline_shapes = (plotEl.layout && Array.isArray(plotEl.layout.shapes))
        ? JSON.parse(JSON.stringify(plotEl.layout.shapes)) : [];
    }
    if (!plotEl._ia_baseline_annotations) {
      plotEl._ia_baseline_annotations = (plotEl.layout && Array.isArray(plotEl.layout.annotations))
        ? JSON.parse(JSON.stringify(plotEl.layout.annotations)) : [];
    }

    const isoStart = parseDateToIso(anchor.start_date, true);
    const isoEnd = parseDateToIso(anchor.end_date || anchor.start_date, false);
    if (!isoStart) return;

    const isPe = (anchor.target_subplot || '').toLowerCase() === 'pe';
    const hasSubplots = !!(plotEl.layout && (plotEl.layout.yaxis2 || plotEl.layout.yaxis3));
    const yref = hasSubplots ? (isPe ? 'y2 domain' : 'y domain') : 'paper';
    const yPos = isPe ? 0.84 : 0.94;
    const color = isPe ? '#38BDF8' : '#F59E0B';
    const label = anchor.short_label || 'Pinned Event';

    const currentShapes = (plotEl.layout && Array.isArray(plotEl.layout.shapes)) ? [...plotEl.layout.shapes] : [];
    const currentAnnotations = (plotEl.layout && Array.isArray(plotEl.layout.annotations)) ? [...plotEl.layout.annotations] : [];

    if (anchor.type === 'range' && isoEnd && isoEnd !== isoStart) {
      currentShapes.push({
        type: 'rect',
        x0: isoStart,
        x1: isoEnd,
        y0: 0,
        y1: 1,
        yref: 'paper',
        fillcolor: hexToRgba(color, 0.12),
        line: { color: color, width: 1.5, dash: 'dot' },
        _is_quirk_overlay: true
      });
      currentAnnotations.push({
        x: isoStart,
        y: yPos,
        yref: yref,
        xanchor: 'left',
        text: `📌 ${label}`,
        showarrow: false,
        bgcolor: 'rgba(11, 16, 27, 0.95)',
        bordercolor: color,
        borderwidth: 1.5,
        borderpad: 4,
        font: { size: 10, color: '#F8FAFC', family: 'Plus Jakarta Sans, sans-serif', weight: 600 },
        _is_quirk_overlay: true
      });
    } else {
      currentShapes.push({
        type: 'line',
        x0: isoStart,
        x1: isoStart,
        y0: 0,
        y1: 1,
        yref: 'paper',
        line: { color: color, width: 2, dash: 'dash' },
        _is_quirk_overlay: true
      });
      currentAnnotations.push({
        x: isoStart,
        y: yPos,
        yref: yref,
        text: `📌 ${label}`,
        showarrow: true,
        arrowhead: 2,
        arrowsize: 1,
        arrowcolor: color,
        bgcolor: 'rgba(11, 16, 27, 0.95)',
        bordercolor: color,
        borderwidth: 1.5,
        borderpad: 4,
        font: { size: 10, color: '#F8FAFC', family: 'Plus Jakarta Sans, sans-serif', weight: 600 },
        _is_quirk_overlay: true
      });
    }

    Plotly.relayout(plotEl, { shapes: currentShapes, annotations: currentAnnotations });

    // Synchronize checkboxes
    document.querySelectorAll('.chk-quirk-overlays').forEach((chk) => {
      chk.checked = true;
    });
    overlaysActive = true;
    updateOverlayPillCount();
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

  function applyCurrentOverlaysToPlotly() {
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
        const { shapes, annotations } = extractQuirkOverlays(cfg.type, plotEl);
        const combinedShapes = [...plotEl._ia_baseline_shapes, ...shapes];
        const combinedAnnotations = [...plotEl._ia_baseline_annotations, ...annotations];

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

  // Sync floating Quirk button with <byok-settings> modal updates
  window.addEventListener('rc-byok-updated', function () {
    const statusText = document.getElementById('cq-floating-status-text');
    if (statusText && (statusText.innerText === 'Error' || !isAnalyzing)) {
      if (quirkMemo !== null) {
        setFloatingStatus('ready', 'Active');
      } else {
        setFloatingStatus('idle', 'Ask AI');
      }
    }
    const warn = document.getElementById('cq-search-warning');
    if (warn && window.RC_BYOK && window.RC_BYOK.getTavilyKey && window.RC_BYOK.getTavilyKey()) {
      warn.style.display = 'none';
    }
  });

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

  // Global activation hook
  window.initCaptainQuirk = initCaptainQuirk;
  window.openCaptainQuirkDrawer = openDrawer;
  window.closeCaptainQuirkDrawer = closeDrawer;
  window.summonCaptainQuirk = summonCaptainQuirk;
  window.triggerCaptainQuirk = triggerCaptainQuirk;
  window.iaToggleQuirkOverlays = toggleQuirkOverlays;
  window.iaToggleSingleEventOverlay = toggleSingleEventOverlay;
  window.iaFilterEvents = filterEvents;
  window.iaPinChatOverlay = pinChatOverlay;
  window.applyCurrentOverlaysToPlotly = applyCurrentOverlaysToPlotly;
})();

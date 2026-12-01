/* ==========================================================================
 * InvestAide Instant Client-Side PoV Engine
 * Decouples View / PoV Controls (Y-Axis Scale & Cycle Breakdown) from
 * server data ingestion: < 10ms client switching with zero network reloads.
 * ========================================================================== */
(function (root) {
  'use strict';

  const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const CYCLE_LABELS = {
    bull_bear: 'Bull & Bear Cycles',
    calendar_year: 'Calendar Year',
    financial_year: 'Financial Year',
    quarterly: 'Quarterly',
    monthly: 'Monthly'
  };
  const CYCLE_CHART_SUFFIX = {
    bull_bear: 'market cycles',
    calendar_year: 'calendar years',
    financial_year: 'financial years',
    quarterly: 'quarters',
    monthly: 'months'
  };

  function getScaleControlEl() {
    return document.getElementById('id_yaxis_type') || document.getElementById('id_y_axis_scale');
  }

  function getCycleControlEl() {
    return document.getElementById('id_cycle_type') || document.getElementById('id_cycle_breakdown');
  }

  function getActiveScale() {
    const el = getScaleControlEl();
    if (el && el.value) {
      return String(el.value).toLowerCase() === 'linear' ? 'linear' : 'log';
    }
    const pov = root.__investAidePoVData;
    if (pov && pov.initial_yaxis) {
      return String(pov.initial_yaxis).toLowerCase() === 'linear' ? 'linear' : 'log';
    }
    return 'log';
  }

  function formatReturnNum(val) {
    if (val === null || val === undefined || !isFinite(val)) return '-';
    return Number(val).toFixed(1);
  }

  function formatBetaNum(val) {
    if (val === null || val === undefined || !isFinite(val)) return 'N/A';
    return Number(val).toFixed(2);
  }

  function returnColor(val) {
    if (val === null || val === undefined || !isFinite(val)) return '#F8FAFC';
    if (val > 0) return '#34D399';
    if (val < 0) return '#F43F5E';
    return '#F8FAFC';
  }

  function calcOlsBeta(stockArr, benchArr, startIdx, endIdx) {
    if (!Array.isArray(stockArr) || !Array.isArray(benchArr)) return null;
    if (endIdx <= startIdx) return null;

    const rs = [];
    const rb = [];
    for (let t = startIdx + 1; t <= endIdx; t++) {
      const sPrev = stockArr[t - 1];
      const sCurr = stockArr[t];
      const bPrev = benchArr[t - 1];
      const bCurr = benchArr[t];
      if (
        sPrev === null || sPrev === undefined || sCurr === null || sCurr === undefined ||
        bPrev === null || bPrev === undefined || bCurr === null || bCurr === undefined ||
        sPrev <= 0 || bPrev <= 0
      ) {
        continue;
      }
      const rS = (sCurr / sPrev) - 1;
      const rB = (bCurr / bPrev) - 1;
      if (isFinite(rS) && isFinite(rB)) {
        rs.push(rS);
        rb.push(rB);
      }
    }

    const n = rb.length;
    if (n < 3) return null;

    let sumS = 0;
    let sumB = 0;
    for (let i = 0; i < n; i++) {
      sumS += rs[i];
      sumB += rb[i];
    }
    const meanS = sumS / n;
    const meanB = sumB / n;

    let covSum = 0;
    let varSum = 0;
    for (let i = 0; i < n; i++) {
      const ds = rs[i] - meanS;
      const db = rb[i] - meanB;
      covSum += ds * db;
      varSum += db * db;
    }

    const varB = varSum / (n - 1);
    if (!isFinite(varB) || varB <= 1e-12) return null;
    const cov = covSum / (n - 1);
    const beta = cov / varB;
    if (!isFinite(beta)) return null;
    return Math.round(beta * 100) / 100;
  }

  function calcCumReturnPct(arr, startIdx, endIdx) {
    if (!Array.isArray(arr) || endIdx < startIdx) return null;
    const s = arr[startIdx];
    const e = arr[endIdx];
    if (s === null || s === undefined || e === null || e === undefined || s <= 0) return null;
    const pct = ((e / s) - 1) * 100;
    return isFinite(pct) ? Math.round(pct * 10) / 10 : null;
  }

  function computeBucketStats(pov, startIdx, endIdx) {
    const benchArr = pov.benchmark_close || [];
    const priArr = pov.primary_close || [];
    const secArr = pov.has_secondary ? (pov.secondary_close || []) : null;

    return {
      benchmark_return_pct: calcCumReturnPct(benchArr, startIdx, endIdx),
      primary_return_pct: calcCumReturnPct(priArr, startIdx, endIdx),
      primary_beta: calcOlsBeta(priArr, benchArr, startIdx, endIdx),
      secondary_return_pct: secArr ? calcCumReturnPct(secArr, startIdx, endIdx) : null,
      secondary_beta: secArr ? calcOlsBeta(secArr, benchArr, startIdx, endIdx) : null
    };
  }

  function parseDateParts(isoDate) {
    const parts = String(isoDate || '').split('-');
    if (parts.length < 2) return null;
    const year = parseInt(parts[0], 10);
    const month = parseInt(parts[1], 10);
    if (!isFinite(year) || !isFinite(month) || month < 1 || month > 12) return null;
    return { year, month };
  }

  function getBucketKeyAndLabel(isoDate, viewMode) {
    const p = parseDateParts(isoDate);
    if (!p) return null;
    const { year, month } = p;

    if (viewMode === 'calendar_year') {
      return { key: String(year), label: `CY ${year}` };
    }
    if (viewMode === 'financial_year') {
      const fyYear = month >= 4 ? year + 1 : year;
      return { key: `FY${fyYear}`, label: `FY${fyYear}` };
    }
    if (viewMode === 'quarterly') {
      let q = 4;
      let fyYear = year;
      if (month >= 4 && month <= 6) {
        q = 1;
        fyYear = year + 1;
      } else if (month >= 7 && month <= 9) {
        q = 2;
        fyYear = year + 1;
      } else if (month >= 10 && month <= 12) {
        q = 3;
        fyYear = year + 1;
      }
      const fyShort = String(fyYear).slice(-2);
      return { key: `${fyYear}-Q${q}`, label: `Q${q} FY${fyShort}` };
    }
    if (viewMode === 'monthly') {
      const mm = String(month).padStart(2, '0');
      return { key: `${year}-${mm}`, label: `${MONTH_NAMES[month - 1]} ${year}` };
    }
    return null;
  }

  function computeBuckets(pov, viewMode) {
    if (!pov || !Array.isArray(pov.dates) || pov.dates.length === 0) return [];

    if (viewMode === 'bull_bear') {
      const serverCycles = pov.bull_bear_cycles || [];
      return serverCycles.map((c) => ({
        phase: c.phase,
        dir: c.dir || 'U',
        startIdx: c.start_idx,
        endIdx: c.end_idx,
        startDate: c.start_date,
        endDate: c.end_date,
        benchmark_return_pct: c.benchmark_return_pct,
        primary_return_pct: c.primary_return_pct,
        primary_beta: c.primary_beta,
        secondary_return_pct: c.secondary_return_pct,
        secondary_beta: c.secondary_beta,
        fromServer: true
      }));
    }

    const dates = pov.dates;
    const buckets = [];
    let currentKey = null;
    let currentBucket = null;

    for (let i = 0; i < dates.length; i++) {
      const info = getBucketKeyAndLabel(dates[i], viewMode);
      if (!info) continue;
      if (info.key !== currentKey) {
        if (currentBucket) buckets.push(currentBucket);
        currentKey = info.key;
        currentBucket = {
          phase: info.label,
          startIdx: i,
          endIdx: i,
          startDate: dates[i],
          endDate: dates[i]
        };
      } else {
        currentBucket.endIdx = i;
        currentBucket.endDate = dates[i];
      }
    }
    if (currentBucket) buckets.push(currentBucket);

    const benchArr = pov.benchmark_close || [];
    return buckets.map((b) => {
      const stats = computeBucketStats(pov, b.startIdx, b.endIdx);
      const bStart = benchArr[b.startIdx];
      const bEnd = benchArr[b.endIdx];
      const dir = (bStart && bEnd && bEnd < bStart) ? 'D' : 'U';
      return {
        ...b,
        dir,
        benchmark_return_pct: stats.benchmark_return_pct,
        primary_return_pct: stats.primary_return_pct,
        primary_beta: stats.primary_beta,
        secondary_return_pct: stats.secondary_return_pct,
        secondary_beta: stats.secondary_beta,
        fromServer: false
      };
    });
  }

  function computePrimaryYAxisBounds(plotEl) {
    if (!plotEl || !Array.isArray(plotEl.data)) return null;
    let mn = Infinity;
    let mx = -Infinity;
    for (let i = 0; i < plotEl.data.length; i++) {
      const tr = plotEl.data[i];
      if (!tr || !Array.isArray(tr.y)) continue;
      if (tr.visible === false || tr.visible === 'legendonly') continue;
      const ya = tr.yaxis || 'y';
      if (ya !== 'y') continue;
      const nm = String(tr.name || '').toLowerCase();
      if (nm.includes('bear phase') || nm.includes('relative value')) continue;

      for (let j = 0; j < tr.y.length; j++) {
        const v = Number(tr.y[j]);
        if (isFinite(v) && v > 0) {
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        }
      }
    }
    if (!isFinite(mn) || !isFinite(mx) || mx <= 0) return null;
    return { mn, mx };
  }

  function computeAxisRangeForType(mn, mx, targetType) {
    const lowLin = Math.round(mn * 0.95 * 100) / 100;
    const highLin = Math.round(mx * 1.05 * 100) / 100;
    if (targetType === 'log') {
      return [
        Math.log10(Math.max(0.01, lowLin)),
        Math.log10(Math.max(0.02, highLin))
      ];
    }
    return [lowLin, highLin];
  }

  function applyYAxisScalePoV(scaleVal) {
    const targetType = String(scaleVal || 'log').toLowerCase() === 'linear' ? 'linear' : 'log';
    const scaleLabel = targetType === 'linear' ? 'Linear' : 'Log';

    const pdfScaleEl = document.getElementById('pdf-param-scale');
    if (pdfScaleEl) pdfScaleEl.textContent = scaleLabel;

    if (root.__investAidePoVData) {
      root.__investAidePoVData.initial_yaxis = targetType;
    }

    if (typeof root.Plotly === 'undefined') return;

    const cardSelectors = [
      '#ia-primary-stock-card .plotly-graph-div',
      '#ia-secondary-stock-card .plotly-graph-div',
      '#ia-normalized-movement-card .plotly-graph-div',
      '#ia-benchmark-stock-card .plotly-graph-div',
      '#ia-cycle-reset-card .plotly-graph-div'
    ];

    const relayoutPromises = [];
    cardSelectors.forEach((sel) => {
      const plotEl = document.querySelector(sel);
      if (!plotEl || !plotEl.layout) return;

      const update = { 'yaxis.type': targetType };
      const bounds = computePrimaryYAxisBounds(plotEl);
      if (bounds) {
        update['yaxis.autorange'] = false;
        update['yaxis.range'] = computeAxisRangeForType(bounds.mn, bounds.mx, targetType);
      } else {
        update['yaxis.autorange'] = true;
      }

      // Sync local layout flag cleanly so immediate overlay recalculations see targetType
      if (plotEl.layout.yaxis) {
        plotEl.layout.yaxis.type = targetType;
      }
      const p = root.Plotly.relayout(plotEl, update);
      if (p && typeof p.then === 'function') {
        relayoutPromises.push(p);
      }
    });

    const finalizeOverlays = () => {
      if (typeof root.reapplyAllOverlays === 'function') {
        root.reapplyAllOverlays();
      }
    };

    if (relayoutPromises.length > 0) {
      Promise.all(relayoutPromises).then(finalizeOverlays).catch(finalizeOverlays);
    } else {
      finalizeOverlays();
    }
  }

  function buildRebasedTrace(xVals, yVals, name, legendGroup, color, showLegend, isRelVal) {
    const nPts = yVals.length;
    const markerSizes = nPts > 1 ? new Array(nPts - 1).fill(0).concat([8]) : [8];
    const markerWidths = nPts > 1 ? new Array(nPts - 1).fill(0).concat([1.8]) : [1.8];

    const trace = {
      x: xVals,
      y: yVals,
      type: 'scatter',
      mode: 'lines+markers',
      line: { color: color, width: 2.2 },
      marker: {
        size: markerSizes,
        color: color,
        symbol: 'circle',
        line: { width: markerWidths, color: '#FFFFFF' }
      },
      name: name,
      legendgroup: legendGroup,
      showlegend: !!showLegend,
      hovertemplate: isRelVal
        ? '%{fullData.name}: %{y:.2f}x<extra></extra>'
        : '%{fullData.name}: %{y:.1f}<extra></extra>'
    };

    if (isRelVal) {
      trace.yaxis = 'y2';
      trace.visible = 'legendonly';
    }
    return trace;
  }

  function updateCycleResetChart(pov, buckets, viewMode) {
    if (typeof root.Plotly === 'undefined') return;
    const container = document.getElementById('ia-cycle-reset-container');
    if (!container) return;
    const plotEl = container.querySelector('.plotly-graph-div');
    if (!plotEl) return;

    const dates = pov.dates || [];
    const benchArr = pov.benchmark_close || [];
    const priArr = pov.primary_close || [];
    const secArr = pov.has_secondary ? (pov.secondary_close || []) : null;

    const benchShort = pov.benchmark_short || 'Benchmark';
    const priShort = pov.primary_short || 'Stock';
    const secShort = pov.secondary_short || 'Secondary';
    const hasSec = Boolean(pov.has_secondary && Array.isArray(secArr));

    const COLOR_BENCHMARK = '#38BDF8';
    const COLOR_STOCK = '#FACC15';
    const COLOR_STOCK2 = '#10B981';
    const COLOR_RELVAL = '#FB923C';
    const COLOR_RELVAL2 = '#F472B6';
    const COLOR_RELVAL_PAIR = '#A78BFA';

    const traces = [];
    let mn = 100;
    let mx = 100;

    // 1. Optional Bear Phase / Downturn shading only in bull_bear mode
    const rawTraces = [];
    for (let ctr = 0; ctr < buckets.length; ctr++) {
      const b = buckets[ctr];
      if (b.startIdx === undefined || b.endIdx === undefined || b.endIdx <= b.startIdx) continue;

      const xSlice = dates.slice(b.startIdx, b.endIdx + 1);
      const baseB = benchArr[b.startIdx];
      const baseP = priArr[b.startIdx];
      const baseS = hasSec ? secArr[b.startIdx] : null;

      let subB = null;
      if (baseB && baseB > 0) {
        subB = [];
        for (let i = b.startIdx; i <= b.endIdx; i++) {
          const val = 100 * (benchArr[i] / baseB);
          subB.push(val);
          if (isFinite(val) && val > 0) {
            if (val < mn) mn = val;
            if (val > mx) mx = val;
          }
        }
        rawTraces.push(buildRebasedTrace(
          xSlice, subB, benchShort, `Benchmark (${benchShort})`, COLOR_BENCHMARK, ctr === 0, false
        ));
      }

      let subP = null;
      if (baseP && baseP > 0) {
        subP = [];
        for (let i = b.startIdx; i <= b.endIdx; i++) {
          const val = 100 * (priArr[i] / baseP);
          subP.push(val);
          if (isFinite(val) && val > 0) {
            if (val < mn) mn = val;
            if (val > mx) mx = val;
          }
        }
        rawTraces.push(buildRebasedTrace(
          xSlice,
          subP,
          priShort,
          hasSec ? `Stock (${priShort})` : 'Stock Price',
          COLOR_STOCK,
          ctr === 0,
          false
        ));
      }

      let subS = null;
      if (hasSec && baseS && baseS > 0) {
        subS = [];
        for (let i = b.startIdx; i <= b.endIdx; i++) {
          const val = 100 * (secArr[i] / baseS);
          subS.push(val);
          if (isFinite(val) && val > 0) {
            if (val < mn) mn = val;
            if (val > mx) mx = val;
          }
        }
        rawTraces.push(buildRebasedTrace(
          xSlice, subS, secShort, `Stock (${secShort})`, COLOR_STOCK2, ctr === 0, false
        ));
      }

      // Relative value legendonly traces
      if (subP && subB) {
        const rv1 = subP.map((v, k) => (subB[k] > 0 ? v / subB[k] : null));
        const rv1Label = hasSec
          ? `Relative Value (${priShort} / ${benchShort})`
          : `Relative Value (Stock / ${benchShort})`;
        rawTraces.push(buildRebasedTrace(
          xSlice,
          rv1,
          rv1Label,
          hasSec ? `RelVal ${priShort}` : 'Relative Value',
          COLOR_RELVAL,
          ctr === 0,
          true
        ));
      }

      if (hasSec && subS && subB) {
        const rv2 = subS.map((v, k) => (subB[k] > 0 ? v / subB[k] : null));
        rawTraces.push(buildRebasedTrace(
          xSlice,
          rv2,
          `Relative Value (${secShort} / ${benchShort})`,
          `RelVal ${secShort}`,
          COLOR_RELVAL2,
          ctr === 0,
          true
        ));
      }

      if (hasSec && subP && subS) {
        const rvPair = subP.map((v, k) => (subS[k] > 0 ? v / subS[k] : null));
        rawTraces.push(buildRebasedTrace(
          xSlice,
          rvPair,
          `Relative Value (${priShort} / ${secShort})`,
          `RelVal ${priShort} vs ${secShort}`,
          COLOR_RELVAL_PAIR,
          ctr === 0,
          true
        ));
      }
    }

    if (viewMode === 'bull_bear' && dates.length > 0) {
      const phaseFlags = new Array(dates.length).fill(0);
      buckets.forEach((b) => {
        if (b.dir === 'D' && b.startIdx !== undefined && b.endIdx !== undefined) {
          for (let i = Math.max(0, b.startIdx); i < Math.min(dates.length, b.endIdx); i++) {
            phaseFlags[i] = 1;
          }
        }
      });
      const ceilY = Math.round(mx * 1.05);
      traces.push({
        x: dates,
        y: phaseFlags.map((p) => p * ceilY),
        type: 'scatter',
        mode: 'lines',
        line: { color: 'rgba(244, 63, 94, 0.28)', width: 1, dash: 'dot' },
        fill: 'tozeroy',
        fillcolor: 'rgba(244, 63, 94, 0.12)',
        name: 'Bear Phase / Downturn',
        showlegend: true,
        hoverinfo: 'skip'
      });
    }

    rawTraces.forEach((t) => traces.push(t));

    const yScale = getActiveScale();
    const yRange = computeAxisRangeForType(mn, mx, yScale);
    const chartTitle = `Relative performance across ${CYCLE_CHART_SUFFIX[viewMode] || 'cycles'}`;

    const existingLayout = plotEl.layout ? JSON.parse(JSON.stringify(plotEl.layout)) : {};
    existingLayout.title = Object.assign({}, existingLayout.title || {}, { text: chartTitle });
    existingLayout.yaxis = Object.assign({}, existingLayout.yaxis || {}, {
      type: yScale,
      autorange: false,
      range: yRange,
      mirror: true,
      gridcolor: 'rgba(30, 41, 59, 0.7)',
      zerolinecolor: '#1E293B'
    });
    existingLayout.yaxis2 = existingLayout.yaxis2 || {
      title: { text: 'Relative Value (Ratio)', font: { color: COLOR_RELVAL, size: 11, family: 'Plus Jakarta Sans, sans-serif' } },
      overlaying: 'y',
      side: 'right',
      type: 'linear',
      rangemode: 'nonnegative',
      showgrid: false,
      zeroline: false,
      tickfont: { color: COLOR_RELVAL, size: 10, family: 'JetBrains Mono, monospace' }
    };

    root.Plotly.react(plotEl, traces, existingLayout, { responsive: true });
  }

  function updateRegressionTable(pov, buckets) {
    const container = document.getElementById('ia-regression-table-container');
    if (!container) return;
    const tbl = container.querySelector('.ia-grid-tbl');
    if (!tbl) return;
    const tbody = tbl.querySelector('tbody');
    if (!tbody) return;

    const hasSec = Boolean(pov.has_secondary);
    const allRows = buckets.slice();
    if (pov.full_period_row) {
      allRows.push({
        phase: 'Full Period',
        startDate: pov.full_period_row.start_date,
        endDate: pov.full_period_row.end_date,
        benchmark_return_pct: pov.full_period_row.benchmark_return_pct,
        primary_return_pct: pov.full_period_row.primary_return_pct,
        primary_beta: pov.full_period_row.primary_beta,
        secondary_return_pct: pov.full_period_row.secondary_return_pct,
        secondary_beta: pov.full_period_row.secondary_beta
      });
    }

    const htmlRows = allRows.map((r) => {
      const isFull = String(r.phase || '').trim() === 'Full Period';
      const clsAttr = isFull ? ' class="ia-row-full-period"' : '';
      const phaseTxt = r.phase || '';
      const sdTxt = r.startDate || r.start_date || '-';
      const edTxt = r.endDate || r.end_date || '-';

      if (hasSec) {
        const bRet = r.benchmark_return_pct;
        const pRet = r.primary_return_pct;
        const pBeta = r.primary_beta;
        const sRet = r.secondary_return_pct;
        const sBeta = r.secondary_beta;
        return `
          <tr${clsAttr}>
            <td>${phaseTxt}</td>
            <td>${sdTxt}</td>
            <td>${edTxt}</td>
            <td style="color: ${returnColor(bRet)};">${formatReturnNum(bRet)}</td>
            <td style="color: ${returnColor(pRet)};">${formatReturnNum(pRet)}</td>
            <td>${formatBetaNum(pBeta)}</td>
            <td style="color: ${returnColor(sRet)};">${formatReturnNum(sRet)}</td>
            <td>${formatBetaNum(sBeta)}</td>
          </tr>
        `;
      }

      const bRet = r.benchmark_return_pct;
      const pRet = r.primary_return_pct;
      const pBeta = r.primary_beta;
      return `
        <tr${clsAttr}>
          <td>${phaseTxt}</td>
          <td>${sdTxt}</td>
          <td>${edTxt}</td>
          <td>${formatBetaNum(pBeta)}</td>
          <td style="color: ${returnColor(pRet)};">${formatReturnNum(pRet)}</td>
          <td style="color: ${returnColor(bRet)};">${formatReturnNum(bRet)}</td>
        </tr>
      `;
    });

    tbody.innerHTML = htmlRows.join('');
  }

  function renderCycleBreakdownPoV(viewMode) {
    const mode = viewMode || 'bull_bear';
    const cycleEl = getCycleControlEl();
    let displayLabel = CYCLE_LABELS[mode] || 'Bull & Bear Cycles';
    if (cycleEl && cycleEl.selectedOptions && cycleEl.selectedOptions.length > 0) {
      displayLabel = cycleEl.selectedOptions[0].text;
    }
    const pdfCycleEl = document.getElementById('pdf-param-cycle');
    if (pdfCycleEl) pdfCycleEl.textContent = displayLabel;

    const pov = root.__investAidePoVData;
    if (!pov) return null;

    const buckets = computeBuckets(pov, mode);
    updateCycleResetChart(pov, buckets, mode);
    updateRegressionTable(pov, buckets);
    return buckets;
  }

  function syncPdfHeaderLabels() {
    const scaleEl = getScaleControlEl();
    if (scaleEl) {
      const pdfScaleEl = document.getElementById('pdf-param-scale');
      if (pdfScaleEl) {
        pdfScaleEl.textContent = String(scaleEl.value || '').toLowerCase() === 'linear' ? 'Linear' : 'Log';
      }
    }
    const cycleEl = getCycleControlEl();
    if (cycleEl) {
      const pdfCycleEl = document.getElementById('pdf-param-cycle');
      if (pdfCycleEl) {
        const lbl = (cycleEl.selectedOptions && cycleEl.selectedOptions.length > 0)
          ? cycleEl.selectedOptions[0].text
          : (CYCLE_LABELS[cycleEl.value] || 'Bull & Bear Cycles');
        pdfCycleEl.textContent = lbl;
      }
    }
  }

  function bindPoVControls() {
    if (typeof document === 'undefined') return;

    syncPdfHeaderLabels();

    const scaleControls = document.querySelectorAll('#id_yaxis_type, #id_y_axis_scale');
    scaleControls.forEach((el) => {
      if (el._iaPovBound) return;
      el._iaPovBound = true;
      el.addEventListener('change', function (e) {
        if (e && e.preventDefault) e.preventDefault();
        if (e && e.stopPropagation) e.stopPropagation();
        if (root.__investAidePoVData) {
          applyYAxisScalePoV(el.value);
        } else {
          syncPdfHeaderLabels();
        }
      });
    });

    const cycleControls = document.querySelectorAll('#id_cycle_type, #id_cycle_breakdown');
    cycleControls.forEach((el) => {
      if (el._iaPovBound) return;
      el._iaPovBound = true;
      el.addEventListener('change', function (e) {
        if (e && e.preventDefault) e.preventDefault();
        if (e && e.stopPropagation) e.stopPropagation();
        if (root.__investAidePoVData) {
          renderCycleBreakdownPoV(el.value);
        } else {
          syncPdfHeaderLabels();
        }
      });
    });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', bindPoVControls);
    } else {
      bindPoVControls();
    }
  }

  const api = {
    applyYAxisScalePoV,
    renderCycleBreakdownPoV,
    computeBuckets,
    computeBucketStats,
    calcOlsBeta,
    calcCumReturnPct,
    computeAxisRangeForType,
    getBucketKeyAndLabel,
    syncPdfHeaderLabels,
    bindPoVControls
  };

  root.InvestAidePoV = api;
  root.renderCycleBreakdownPoV = renderCycleBreakdownPoV;
  root.applyYAxisScalePoV = applyYAxisScalePoV;

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);

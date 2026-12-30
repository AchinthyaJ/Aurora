'use strict';
(function () {
  const byId = id => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const safeStr = (v, max = 4000) => typeof v === 'string' ? v.slice(0, max) : '';
  const isNum = v => typeof v === 'number' && Number.isFinite(v);
  const clear = id => { const n = byId(id); if (n) n.textContent = ''; };

  function fmtBytes(b) {
    if (!isNum(b) || b < 0) return '—';
    if (b < 1024) return b + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KiB';
    if (b < 1024 * 1024 * 1024) return (b / (1024 * 1024)).toFixed(2) + ' MiB';
    return (b / (1024 * 1024 * 1024)).toFixed(2) + ' GiB';
  }
  function fmtKib(k) { return isNum(k) && k >= 0 ? fmtBytes(k * 1024) : '—'; }
  function fmtDurSec(s) {
    if (!isNum(s) || s < 0) return '—';
    if (s < 60) return s.toFixed(s < 10 ? 2 : 1) + 's';
    const m = Math.floor(s / 60);
    const rem = Math.floor(s % 60);
    if (m < 60) return m + 'm ' + rem + 's';
    const h = Math.floor(m / 60);
    return h + 'h ' + (m % 60) + 'm';
  }
  function fmtShortHash(h) {
    const s = safeStr(h, 128);
    return s.length > 16 ? s.slice(0, 12) + '…' + s.slice(-4) : (s || '—');
  }
  function colorTypeName(ct, bd) {
    const map = { 0: 'Gray', 2: 'RGB', 3: 'Indexed', 4: 'Gray+A', 6: 'RGBA' };
    const name = map[ct] || ('Type ' + ct);
    return (isNum(bd) && bd > 0 ? bd + '-bit ' : '') + name;
  }
  function statusPillClass(st) {
    if (st === 'FAILED' || st === 'CRASHED' || st === 'MISSING' || st === 'MISMATCH') return 'pill pill-err';
    if (st === 'INTERRUPTED' || st === 'TIMED_OUT' || st === 'UNVERIFIED') return 'pill pill-warn';
    if (st === 'COMPLETED' || st === 'MATCH') return 'pill pill-ok';
    if (st === 'STARTED') return 'pill pill-info';
    return 'pill pill-muted';
  }
  function addKv(dl, key, val, mono) {
    const wrap = el('div', 'kv-item');
    wrap.append(el('dt', '', key));
    wrap.append(el('dd', mono ? 'mono' : '', (val === undefined || val === null || val === '') ? 'Unavailable' : String(val)));
    dl.append(wrap);
  }
  function addKpi(grid, label, value, sub, tone) {
    const card = el('div', 'kpi' + (tone ? ' kpi-' + tone : ''));
    card.append(el('div', 'kpi-label', label));
    card.append(el('div', 'kpi-value', value));
    if (sub) card.append(el('div', 'kpi-sub', sub));
    grid.append(card);
  }

  let hasReport = false;
  let currentImages = [];
  let lbIdx = 0;
  let activeChartDrawers = [];
  let activeStartupDrawer = () => {};
  let activeTab = 'overview';
  let tabButtons = [];
  let onJumpFailures = () => {};

  const requestOpen = () => window.webkit?.messageHandlers?.aurora?.postMessage({ capability: 'inspector.open_dialog' });
  byId('open-report-btn').addEventListener('click', requestOpen);
  byId('empty-open-btn').addEventListener('click', requestOpen);

  function showEmpty(errMsg) {
    hasReport = false;
    byId('empty-state').hidden = false;
    byId('tabbar').hidden = true;
    byId('main-content').hidden = true;
    byId('bundle-subtitle').textContent = 'No report loaded · Drop a .aurbug file or click Open';
    const ee = byId('empty-error');
    if (errMsg) {
      ee.textContent = safeStr(errMsg, 500);
      ee.hidden = false;
    } else {
      ee.hidden = true;
    }
  }

  function showBannerError(errMsg) {
    if (!hasReport) {
      showEmpty(errMsg);
      return;
    }
    const banner = byId('alert-banner');
    banner.textContent = 'Could not open report: ' + safeStr(errMsg, 500);
    banner.hidden = false;
  }

  function selectTab(id) {
    activeTab = id;
    for (const btn of tabButtons) btn.setAttribute('aria-selected', btn.dataset.tab === id ? 'true' : 'false');
    for (const panel of document.querySelectorAll('.panel')) panel.hidden = panel.dataset.tab !== id;
    if (id === 'resources') for (const d of activeChartDrawers) d(null);
    if (id === 'overview') activeStartupDrawer();
  }

  // Lightbox (registered once)
  function openLightbox(idx) {
    if (!currentImages.length) return;
    lbIdx = (idx + currentImages.length) % currentImages.length;
    const it = currentImages[lbIdx];
    const dims = (isNum(it.width) && isNum(it.height)) ? (' · ' + it.width + '×' + it.height) : '';
    byId('lightbox-title').textContent = it.file + dims + (isNum(it.bytes) ? ' · ' + fmtBytes(it.bytes) : '') + '  (' + (lbIdx + 1) + '/' + currentImages.length + ')';
    const img = byId('lb-img');
    img.src = it.file + '?v=' + Date.now();
    img.alt = it.file;
    byId('lb-stage').classList.remove('zoomed');
    byId('lb-zoom').textContent = '1:1 Zoom';
    byId('lightbox').hidden = false;
  }
  function closeLightbox() { byId('lightbox').hidden = true; }
  function toggleZoom() {
    const zoomed = byId('lb-stage').classList.toggle('zoomed');
    byId('lb-zoom').textContent = zoomed ? 'Fit' : '1:1 Zoom';
  }
  byId('lb-close').addEventListener('click', closeLightbox);
  byId('lb-prev').addEventListener('click', () => openLightbox(lbIdx - 1));
  byId('lb-next').addEventListener('click', () => openLightbox(lbIdx + 1));
  byId('lb-zoom').addEventListener('click', toggleZoom);
  byId('lb-img').addEventListener('click', toggleZoom);
  byId('jump-failures').addEventListener('click', () => onJumpFailures());
  document.addEventListener('keydown', e => {
    if (byId('lightbox').hidden) return;
    if (e.key === 'Escape') closeLightbox();
    else if (e.key === 'ArrowLeft') openLightbox(lbIdx - 1);
    else if (e.key === 'ArrowRight') openLightbox(lbIdx + 1);
  });

  function renderReport(data) {
    if (!data || typeof data !== 'object') {
      showEmpty('Report data is empty or invalid.');
      return;
    }
    hasReport = true;
    closeLightbox();
    byId('empty-state').hidden = true;
    byId('empty-error').hidden = true;
    byId('tabbar').hidden = false;
    byId('main-content').hidden = false;
    byId('alert-banner').hidden = true;
    byId('startup-card').hidden = true;
    byId('jump-failures').hidden = true;

    for (const id of ['tabs', 'kpi-grid', 'failures', 'overview-snapshot', 'event-chips',
      'events-body', 'resource-kpis', 'resource-charts', 'env-cards', 'dep-kpis', 'dep-chips',
      'dep-body', 'shots-grid', 'bundle-kv', 'manifest-body', 'redactions-kv', 'excluded-chips']) {
      clear(id);
    }
    const kindSel = byId('event-kind');
    kindSel.textContent = '';
    const allOpt = el('option', '', 'All kinds');
    allOpt.value = 'ALL';
    kindSel.append(allOpt);
    byId('event-search').value = '';
    byId('dep-search').value = '';
    byId('dep-table-wrap').hidden = false;
    byId('dep-search').hidden = false;
    byId('dependencies-fallback').hidden = true;
    byId('dep-empty').hidden = true;

    const bundle = data.bundle || {};
    const report = data.report || {};
    const fusion = report.fusion || null;
    const env = data.environment || {};
    const deps = data.dependencies || {};
    const redactions = data.redactions || {};
    const events = Array.isArray(data.events) ? data.events : [];
    const resources = data.resources || {};
    const samples = Array.isArray(resources.samples)
      ? resources.samples.slice(0, 3600).filter(s => s && isNum(s.t_ms) && s.t_ms >= 0)
      : [];
    const resSummary = resources.summary || report.resources_summary || null;
    const compDetail = data.comparison_detail && Array.isArray(data.comparison_detail.libraries)
      ? data.comparison_detail
      : null;
    const rawImages = Array.isArray(data.images) ? data.images : [];
    const images = rawImages.map(item => {
      if (typeof item === 'string') return { file: item, bytes: null, width: null, height: null, bit_depth: null, color_type: null, sha256: '' };
      return item && typeof item === 'object' ? item : null;
    }).filter(it => it && /^shot-[0-9]{3}\.png$/.test(safeStr(it.file, 32)));
    currentImages = images;
    const cacheBust = '?v=' + Date.now();

    const dropped = isNum(report.dropped_events) ? report.dropped_events : 0;
    const refused = isNum(report.refused_screenshots) ? report.refused_screenshots : 0;
    const failureEvents = events.filter(e => ['FAILED', 'INTERRUPTED', 'TIMED_OUT'].includes(e?.status));
    const eventTimes = events.map(e => isNum(e?.t_s) ? e.t_s : null).filter(t => t !== null);
    const evDur = eventTimes.length >= 2 ? Math.max(...eventTimes) - Math.min(...eventTimes)
      : (eventTimes.length === 1 ? eventTimes[0] : 0);
    const totalDur = (fusion && isNum(fusion.duration_s) && fusion.duration_s > 0) ? fusion.duration_s
      : (resSummary && isNum(resSummary.duration_ms) && resSummary.duration_ms > 0 ? resSummary.duration_ms / 1000 : evDur);

    const subParts = [];
    if (bundle.file_name) subParts.push(safeStr(bundle.file_name, 128));
    if (isNum(bundle.bytes)) subParts.push(fmtBytes(bundle.bytes));
    if (fusion && fusion.started_utc) subParts.push(safeStr(fusion.started_utc, 32));
    byId('bundle-subtitle').textContent = subParts.join(' · ') || 'Local diagnostic report';

    // Tabs
    const tabDefs = [
      { id: 'overview', label: 'Overview' },
      { id: 'events', label: 'Events', count: events.length, alert: failureEvents.length > 0 },
      { id: 'resources', label: 'Resources', count: samples.length },
      { id: 'environment', label: 'Environment' },
      { id: 'dependencies', label: 'Dependencies', count: compDetail ? compDetail.summary.total : 0, alert: compDetail ? (compDetail.summary.mismatch + compDetail.summary.missing > 0) : false },
      { id: 'screenshots', label: 'Screenshots', count: images.length },
      { id: 'bundle', label: 'Bundle & Privacy', count: Array.isArray(bundle.entries) ? bundle.entries.length : 0 },
    ];
    tabButtons = [];
    const tabsEl = byId('tabs');
    for (const t of tabDefs) {
      const btn = el('button', 'tab-btn', t.label);
      btn.type = 'button';
      btn.dataset.tab = t.id;
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', 'false');
      if (typeof t.count === 'number' && t.count > 0) {
        btn.append(el('span', 'tab-count' + (t.alert ? ' tab-count-alert' : ''), t.count));
      }
      btn.addEventListener('click', () => selectTab(t.id));
      tabButtons.push(btn);
      tabsEl.append(btn);
    }

    // Alert banner
    const alerts = [];
    if (failureEvents.length > 0) alerts.push(failureEvents.length + ' failure/interruption event' + (failureEvents.length === 1 ? '' : 's'));
    if (dropped > 0) alerts.push(dropped + ' dropped event' + (dropped === 1 ? '' : 's'));
    if (refused > 0) alerts.push(refused + ' refused screenshot' + (refused === 1 ? '' : 's'));
    if (compDetail && compDetail.summary.mismatch > 0) alerts.push(compDetail.summary.mismatch + ' library digest mismatch' + (compDetail.summary.mismatch === 1 ? '' : 'es'));
    if (alerts.length) {
      const banner = byId('alert-banner');
      banner.textContent = 'Attention: ' + alerts.join(' · ') + '.';
      banner.hidden = false;
    }

    // Overview KPIs
    const kpiGrid = byId('kpi-grid');
    addKpi(kpiGrid, 'Duration', fmtDurSec(totalDur), fusion && fusion.stop_reason ? safeStr(fusion.stop_reason, 48) : 'Recorded span', '');
    addKpi(kpiGrid, 'Events', String(events.length), failureEvents.length + ' failures / interruptions', failureEvents.length > 0 ? 'danger' : '');
    addKpi(kpiGrid, 'Dropped / Refused', dropped + ' / ' + refused, 'Events / screenshots', (dropped > 0 || refused > 0) ? 'warn' : '');
    const capShots = isNum(redactions.screenshots_captured) ? redactions.screenshots_captured : images.length;
    addKpi(kpiGrid, 'Screenshots', String(images.length), capShots > images.length ? (capShots + ' captured, ' + (capShots - images.length) + ' omitted') : 'Included in report', '');
    const peakRss = resSummary && isNum(resSummary.peak_rss_kib) ? resSummary.peak_rss_kib
      : (samples.length ? Math.max(...samples.map(s => isNum(s.peak_rss_kib) ? s.peak_rss_kib : 0)) : -1);
    addKpi(kpiGrid, 'Peak RSS', peakRss >= 0 ? fmtKib(peakRss) : 'Unavailable',
      resSummary && resSummary.rss_trend && resSummary.rss_trend !== 'unknown' ? ('Trend: ' + resSummary.rss_trend) : (samples.length + ' samples'),
      resSummary && resSummary.rss_trend === 'growing' ? 'warn' : '');
    if (resSummary && isNum(resSummary.cpu_ms_delta)) {
      const util = (isNum(resSummary.duration_ms) && resSummary.duration_ms > 0)
        ? ((resSummary.cpu_ms_delta / resSummary.duration_ms) * 100).toFixed(1) + '% avg CPU'
        : 'Single sample';
      addKpi(kpiGrid, 'CPU delta', resSummary.cpu_ms_delta + ' ms', util, '');
    } else {
      addKpi(kpiGrid, 'CPU samples', samples.length ? String(samples.length) : 'Unavailable', 'Host process only', '');
    }
    if (compDetail && compDetail.summary.total > 0) {
      const s = compDetail.summary;
      const tone = (s.mismatch > 0 || s.missing > 0) ? 'warn' : (s.match === s.total ? 'ok' : '');
      addKpi(kpiGrid, 'Libraries', s.match + '/' + s.total + ' match',
        s.mismatch + ' mismatch · ' + s.missing + ' missing', tone);
    } else {
      addKpi(kpiGrid, 'Libraries', 'Unavailable', 'No comparable lock in report', '');
    }

    // Description & failures spotlight
    byId('description').textContent = safeStr(data.note, 4000) || 'No description provided by the reporter.';
    const failEl = byId('failures');
    if (failureEvents.length === 0) {
      failEl.append(el('p', 'empty-msg', 'No failure, timeout, or interruption events recorded.'));
    } else {
      byId('jump-failures').hidden = false;
      for (const fe of failureEvents.slice(0, 8)) {
        const item = el('div', 'failure-item');
        item.append(el('div', 'mono', (isNum(fe.t_s) ? fe.t_s.toFixed(3) + 's' : '—') + '  ' + safeStr(fe.status, 24) + '  ' + safeStr(fe.kind, 40)));
        if (fe.detail) item.append(el('div', '', safeStr(fe.detail, 240)));
        failEl.append(item);
      }
      if (failureEvents.length > 8) failEl.append(el('p', 'muted small', '+ ' + (failureEvents.length - 8) + ' more in Events tab.'));
    }

    // Quick snapshot (never substitute local host data!)
    const snapDl = byId('overview-snapshot');
    const hw = env.hardware || {};
    const os = hw.os || {};
    const cpu = hw.cpu || {};
    const mem = hw.memory || {};
    const app = env.application || {};
    addKv(snapDl, 'Application', (app.name || 'Unavailable') + (app.profile ? ' (' + app.profile + ')' : ''));
    addKv(snapDl, 'OS / Kernel', (os.pretty_name || os.id || 'Unavailable') + (os.kernel ? ' · ' + os.kernel : ''));
    addKv(snapDl, 'CPU', (cpu.model || 'Unavailable') + (isNum(cpu.logical_cpus) ? ' (' + cpu.logical_cpus + ' threads)' : ''));
    addKv(snapDl, 'Memory', isNum(mem.total_bytes) ? fmtBytes(mem.total_bytes) + (isNum(mem.available_bytes) ? ' (' + fmtBytes(mem.available_bytes) + ' free)' : '') : 'Unavailable');
    addKv(snapDl, 'Display server', os.display_server || (fusion && fusion.display_backend) || 'Unavailable');
    if (fusion) {
      addKv(snapDl, 'GTK / WebKit', (fusion.gtk_version || '?') + ' / ' + (fusion.webkit_version || '?'), true);
      if (fusion.window) addKv(snapDl, 'Window', fusion.window.width + '×' + fusion.window.height + ' @ ' + (fusion.window.scale_factor || 1) + 'x', true);
      addKv(snapDl, 'Recorded (UTC)', fusion.started_utc || 'Unavailable', true);
    }

    activeStartupDrawer = function () {
      if (!fusion || !fusion.startup_ms) return;
      const st = fusion.startup_ms;
      const stages = [
        ['GTK init', st.gtk_init],
        ['WebView init', st.webview_init],
        ['Load started', st.load_started],
        ['Load committed', st.load_committed],
        ['Load finished', st.load_finished],
        ['App ready', st.app_ready],
      ].filter(([, v]) => isNum(v) && v >= 0);
      if (!stages.length) return;
      byId('startup-card').hidden = false;
      const canvas = byId('startup-canvas');
      const maxV = Math.max(...stages.map(([, v]) => v), 1);
      const W = 960, rowH = 30, padL = 135, padR = 85, padT = 18, padB = 22;
      canvas.width = W;
      canvas.height = padT + stages.length * rowH + padB;
      const ctx = canvas.getContext('2d');
      ctx.clearRect(0, 0, W, canvas.height);
      ctx.font = '12px ui-monospace, Menlo, monospace';
      stages.forEach(([label, val], idx) => {
        const y = padT + idx * rowH;
        const barW = Math.max(4, (val / maxV) * (W - padL - padR));
        ctx.fillStyle = '#526b75';
        ctx.textAlign = 'right';
        ctx.fillText(label, padL - 12, y + 16);
        ctx.fillStyle = '#e7eff0';
        ctx.fillRect(padL, y + 5, W - padL - padR, 14);
        ctx.fillStyle = idx === stages.length - 1 ? '#0a7a70' : '#2563eb';
        ctx.fillRect(padL, y + 5, barW, 14);
        ctx.fillStyle = '#122933';
        ctx.textAlign = 'left';
        ctx.fillText(val.toFixed(1) + ' ms', padL + barW + 8, y + 16);
      });
    };

    // Events tab
    let eventStatusFilter = 'ALL';
    let eventSortAsc = true;
    const eventCounts = { ALL: events.length, FAILURES: failureEvents.length };
    const eventKinds = new Set();
    for (const ev of events) {
      const st = safeStr(ev?.status, 32) || 'UNKNOWN';
      eventCounts[st] = (eventCounts[st] || 0) + 1;
      if (ev?.kind) eventKinds.add(safeStr(ev.kind, 48));
    }
    for (const k of Array.from(eventKinds).sort()) {
      const opt = el('option', '', k);
      opt.value = k;
      kindSel.append(opt);
    }
    const eventChipButtons = [];
    function updateEventChips() {
      for (const b of eventChipButtons) b.setAttribute('aria-pressed', b.dataset.status === eventStatusFilter ? 'true' : 'false');
    }
    for (const st of ['ALL', 'FAILURES', 'FAILED', 'INTERRUPTED', 'TIMED_OUT', 'STARTED', 'COMPLETED', 'UNKNOWN']) {
      const count = eventCounts[st] || 0;
      if (st !== 'ALL' && count === 0) continue;
      const btn = el('button', 'chip', (st === 'FAILURES' ? 'Failures' : st) + ' (' + count + ')');
      btn.type = 'button';
      btn.dataset.status = st;
      btn.setAttribute('aria-pressed', st === 'ALL' ? 'true' : 'false');
      btn.addEventListener('click', () => { eventStatusFilter = st; updateEventChips(); renderEvents(); });
      eventChipButtons.push(btn);
      byId('event-chips').append(btn);
    }
    onJumpFailures = () => {
      eventStatusFilter = 'FAILURES';
      updateEventChips();
      renderEvents();
      selectTab('events');
    };
    byId('event-search').oninput = renderEvents;
    kindSel.onchange = renderEvents;
    byId('event-sort').textContent = 'Oldest first';
    byId('event-sort').onclick = () => {
      eventSortAsc = !eventSortAsc;
      byId('event-sort').textContent = eventSortAsc ? 'Oldest first' : 'Newest first';
      renderEvents();
    };
    function renderEvents() {
      const q = byId('event-search').value.trim().toLowerCase();
      const kindF = kindSel.value;
      const body = byId('events-body');
      body.textContent = '';
      const indexed = events.map((ev, i) => ({ ev, i, prevT: i > 0 && isNum(events[i - 1]?.t_s) ? events[i - 1].t_s : null }));
      const filtered = indexed.filter(({ ev }) => {
        const st = safeStr(ev?.status, 32);
        if (eventStatusFilter === 'FAILURES' && !['FAILED', 'INTERRUPTED', 'TIMED_OUT'].includes(st)) return false;
        if (eventStatusFilter !== 'ALL' && eventStatusFilter !== 'FAILURES' && st !== eventStatusFilter) return false;
        if (kindF !== 'ALL' && safeStr(ev?.kind, 48) !== kindF) return false;
        if (q) {
          const hay = [ev?.id, ev?.kind, ev?.status, ev?.detail].map(x => safeStr(x, 256)).join(' ').toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      if (!eventSortAsc) filtered.reverse();
      byId('events-empty').hidden = filtered.length > 0;
      for (const { ev, i, prevT } of filtered) {
        const st = safeStr(ev?.status, 32) || 'UNKNOWN';
        const isFail = ['FAILED', 'INTERRUPTED', 'TIMED_OUT'].includes(st);
        const tr = el('tr', 'row-click' + (isFail ? ' row-fail' : ''));
        tr.append(el('td', 'mono muted', String(i + 1)));
        tr.append(el('td', 'mono', isNum(ev?.t_s) ? ev.t_s.toFixed(3) + 's' : '—'));
        let delta = '—';
        if (isNum(ev?.t_s) && prevT !== null) {
          const dms = Math.round((ev.t_s - prevT) * 1000);
          delta = (dms >= 0 ? '+' : '') + dms + 'ms';
        }
        tr.append(el('td', 'mono muted', delta));
        const stTd = el('td');
        stTd.append(el('span', statusPillClass(st), st));
        tr.append(stTd);
        tr.append(el('td', 'mono', safeStr(ev?.kind, 48)));
        tr.append(el('td', '', safeStr(ev?.detail, 400)));
        const detailTr = el('tr', 'row-detail');
        detailTr.hidden = true;
        const detailTd = el('td');
        detailTd.colSpan = 6;
        detailTd.append(el('pre', 'code-box', JSON.stringify(ev, null, 2)));
        detailTr.append(detailTd);
        tr.addEventListener('click', () => { detailTr.hidden = !detailTr.hidden; });
        body.append(tr, detailTr);
      }
    }
    renderEvents();

    // Resources tab
    if (resources.scope) byId('resource-scope').textContent = safeStr(resources.scope, 120) + ' (excludes separate WebKit child processes)';
    const resKpis = byId('resource-kpis');
    addKpi(resKpis, 'Samples', String(samples.length), resSummary && isNum(resSummary.duration_ms) ? fmtDurSec(resSummary.duration_ms / 1000) : '', '');
    if (resSummary) {
      if (isNum(resSummary.cpu_ms_delta)) addKpi(resKpis, 'CPU Delta', resSummary.cpu_ms_delta + ' ms', '', '');
      if (isNum(resSummary.peak_rss_kib)) addKpi(resKpis, 'Peak RSS', fmtKib(resSummary.peak_rss_kib), resSummary.rss_trend ? 'Trend: ' + resSummary.rss_trend : '', resSummary.rss_trend === 'growing' ? 'warn' : '');
      if (isNum(resSummary.rss_growth_kib)) addKpi(resKpis, 'RSS Growth', (resSummary.rss_growth_kib >= 0 ? '+' : '-') + fmtKib(Math.abs(resSummary.rss_growth_kib)).replace('—', '0 B'), fmtKib(resSummary.rss_start_kib) + ' → ' + fmtKib(resSummary.rss_end_kib), '');
      if (isNum(resSummary.max_threads)) addKpi(resKpis, 'Max Threads', String(resSummary.max_threads), '', '');
      if (isNum(resSummary.max_fds)) addKpi(resKpis, 'Max Open FDs', String(resSummary.max_fds), '', '');
      if (isNum(resSummary.major_faults_delta)) addKpi(resKpis, 'Major Faults Δ', String(resSummary.major_faults_delta), 'Minor Δ: ' + (resSummary.minor_faults_delta ?? '—'), '');
      if (isNum(resSummary.ctx_switches_delta)) addKpi(resKpis, 'Ctx Switches Δ', String(resSummary.ctx_switches_delta), '', '');
    }
    byId('resources-raw').textContent = JSON.stringify(resources, null, 2);

    const chartDefs = [
      { title: 'CPU time (cumulative ms)', fmt: v => Math.round(v) + ' ms', series: [
        { key: 'cpu_ms', label: 'Total CPU', color: '#0a7a70', sw: 'sw-teal' },
        { key: 'user_cpu_ms', label: 'User CPU', color: '#2563eb', sw: 'sw-blue' },
        { key: 'sys_cpu_ms', label: 'Sys CPU', color: '#d97706', sw: 'sw-amber' },
      ]},
      { title: 'Memory footprint (RSS)', fmt: v => fmtKib(v), series: [
        { key: 'peak_rss_kib', label: 'Peak RSS', color: '#b91c1c', sw: 'sw-red' },
        { key: 'rss_kib', label: 'Current RSS', color: '#0a7a70', sw: 'sw-teal' },
      ]},
      { title: 'Virtual memory (VmSize)', fmt: v => fmtKib(v), series: [
        { key: 'vsize_kib', label: 'VmSize', color: '#7c3aed', sw: 'sw-purple' },
      ]},
      { title: 'Threads & Open File Descriptors', fmt: v => String(Math.round(v)), series: [
        { key: 'threads', label: 'Threads', color: '#2563eb', sw: 'sw-blue' },
        { key: 'fds', label: 'Open FDs', color: '#d97706', sw: 'sw-amber' },
      ]},
      { title: 'Page faults (cumulative)', fmt: v => String(Math.round(v)), series: [
        { key: 'minor_faults', label: 'Minor', color: '#475569', sw: 'sw-slate' },
        { key: 'major_faults', label: 'Major', color: '#b91c1c', sw: 'sw-red' },
      ]},
      { title: 'Context switches (cumulative)', fmt: v => String(Math.round(v)), series: [
        { key: 'vol_ctx_switches', label: 'Voluntary', color: '#0a7a70', sw: 'sw-teal' },
        { key: 'invol_ctx_switches', label: 'Involuntary', color: '#d97706', sw: 'sw-amber' },
      ]},
    ];
    activeChartDrawers = [];
    const chartsRoot = byId('resource-charts');
    for (const def of chartDefs) {
      const activeSeries = def.series.filter(sr => samples.some(s => isNum(s[sr.key]) && s[sr.key] >= 0));
      if (!activeSeries.length) continue;
      const card = el('div', 'chart-card');
      const head = el('div', 'card-head');
      head.append(el('h2', '', def.title));
      const legend = el('div', 'chart-legend');
      for (const sr of activeSeries) {
        const item = el('span', 'legend-item');
        item.append(el('span', 'legend-swatch ' + sr.sw));
        item.append(document.createTextNode(sr.label));
        legend.append(item);
      }
      head.append(legend);
      const canvas = el('canvas', 'chart-canvas');
      canvas.width = 960; canvas.height = 190;
      card.append(head, canvas);
      chartsRoot.append(card);
      const draw = hoverIdx => {
        const W = 960, H = 190, pL = 78, pR = 20, pT = 16, pB = 28;
        const plotW = W - pL - pR, plotH = H - pT - pB;
        const ctx = canvas.getContext('2d');
        ctx.clearRect(0, 0, W, H);
        const tMin = samples[0].t_ms, tMax = Math.max(samples[samples.length - 1].t_ms, tMin + 1);
        let yMax = 0;
        for (const sr of activeSeries) for (const s of samples) if (isNum(s[sr.key]) && s[sr.key] > yMax) yMax = s[sr.key];
        if (yMax <= 0) yMax = 1;
        const xOf = t => pL + ((t - tMin) / (tMax - tMin)) * plotW;
        const yOf = v => pT + plotH - (v / yMax) * plotH;
        ctx.strokeStyle = '#e2ecee'; ctx.lineWidth = 1; ctx.fillStyle = '#526b75';
        ctx.font = '11px ui-monospace, Menlo, monospace'; ctx.textAlign = 'right';
        for (let g = 0; g <= 4; g++) {
          const val = yMax * (g / 4), y = yOf(val);
          ctx.beginPath(); ctx.moveTo(pL, y); ctx.lineTo(W - pR, y); ctx.stroke();
          ctx.fillText(def.fmt(val), pL - 8, y + 4);
        }
        ctx.textAlign = 'center';
        for (let g = 0; g <= 4; g++) {
          const t = tMin + (tMax - tMin) * (g / 4);
          ctx.fillText((t / 1000).toFixed(1) + 's', xOf(t), H - 8);
        }
        for (const sr of activeSeries) {
          ctx.strokeStyle = sr.color; ctx.lineWidth = 2.2; ctx.beginPath();
          let started = false;
          for (const s of samples) {
            if (!isNum(s[sr.key]) || s[sr.key] < 0) continue;
            const x = xOf(s.t_ms), y = yOf(s[sr.key]);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          }
          ctx.stroke();
          if (samples.length === 1 && isNum(samples[0][sr.key])) {
            ctx.fillStyle = sr.color; ctx.beginPath(); ctx.arc(xOf(samples[0].t_ms), yOf(samples[0][sr.key]), 4, 0, Math.PI * 2); ctx.fill();
          }
        }
        if (isNum(hoverIdx) && hoverIdx >= 0 && hoverIdx < samples.length) {
          const hs = samples[hoverIdx], hx = xOf(hs.t_ms);
          ctx.strokeStyle = '#94a3b8'; ctx.lineWidth = 1; ctx.setLineDash([4, 3]);
          ctx.beginPath(); ctx.moveTo(hx, pT); ctx.lineTo(hx, pT + plotH); ctx.stroke(); ctx.setLineDash([]);
          const lines = ['t = ' + (hs.t_ms / 1000).toFixed(2) + 's'];
          for (const sr of activeSeries) {
            if (isNum(hs[sr.key]) && hs[sr.key] >= 0) {
              ctx.fillStyle = sr.color; ctx.beginPath(); ctx.arc(hx, yOf(hs[sr.key]), 3.5, 0, Math.PI * 2); ctx.fill();
              lines.push(sr.label + ': ' + def.fmt(hs[sr.key]));
            }
          }
          const bw = 200, bh = 14 + lines.length * 15;
          const bx = hx + 12 + bw > W - pR ? hx - 12 - bw : hx + 12;
          ctx.fillStyle = 'rgba(11, 52, 65, 0.92)'; ctx.fillRect(bx, pT + 6, bw, bh);
          ctx.fillStyle = '#fff'; ctx.textAlign = 'left';
          lines.forEach((ln, li) => ctx.fillText(ln, bx + 9, pT + 22 + li * 15));
        }
      };
      canvas.addEventListener('mousemove', evt => {
        const rect = canvas.getBoundingClientRect();
        const x = ((evt.clientX - rect.left) / (rect.width || 1)) * 960;
        const tMin = samples[0].t_ms, tMax = Math.max(samples[samples.length - 1].t_ms, tMin + 1);
        const frac = Math.max(0, Math.min(1, (x - 78) / (960 - 78 - 20)));
        const targetT = tMin + frac * (tMax - tMin);
        let best = 0, bestD = Infinity;
        for (let i = 0; i < samples.length; i++) {
          const d = Math.abs(samples[i].t_ms - targetT);
          if (d < bestD) { bestD = d; best = i; }
        }
        draw(best);
      });
      canvas.addEventListener('mouseleave', () => draw(null));
      activeChartDrawers.push(draw);
    }
    if (!activeChartDrawers.length) chartsRoot.append(el('div', 'card', 'No resource samples recorded in this report.'));

    // Environment tab
    const envCards = byId('env-cards');
    function makeEnvCard(title) {
      const c = el('div', 'card');
      const h = el('div', 'card-head'); h.append(el('h2', '', title));
      const dl = el('dl', 'kv-grid'); c.append(h, dl); envCards.append(c);
      return { card: c, dl };
    }
    const osCard = makeEnvCard('Operating System');
    addKv(osCard.dl, 'Distribution', os.pretty_name || os.id);
    addKv(osCard.dl, 'ID / Version', os.id ? (os.id + (os.version_id ? ' ' + os.version_id : '')) : null);
    addKv(osCard.dl, 'Kernel', os.kernel, true);
    addKv(osCard.dl, 'Display server', os.display_server);
    if (isNum(os.uptime_s)) addKv(osCard.dl, 'System uptime', fmtDurSec(os.uptime_s));
    if (hw.loadavg) addKv(osCard.dl, 'Load average', hw.loadavg, true);

    const hwCard = makeEnvCard('Hardware');
    addKv(hwCard.dl, 'CPU model', cpu.model);
    addKv(hwCard.dl, 'Architecture', cpu.architecture);
    addKv(hwCard.dl, 'Cores (logical / physical)', (cpu.logical_cpus ?? '—') + ' / ' + (cpu.physical_cores ?? '—'));
    addKv(hwCard.dl, 'RAM total', isNum(mem.total_bytes) ? fmtBytes(mem.total_bytes) : 'Unavailable');
    if (isNum(mem.available_bytes)) addKv(hwCard.dl, 'RAM available', fmtBytes(mem.available_bytes));
    if (isNum(mem.swap_total_bytes)) addKv(hwCard.dl, 'Swap (free / total)', fmtBytes(mem.swap_free_bytes) + ' / ' + fmtBytes(mem.swap_total_bytes));
    if (isNum(mem.total_bytes) && mem.total_bytes > 0 && isNum(mem.available_bytes)) {
      const prog = el('progress', 'mem-bar');
      prog.max = mem.total_bytes;
      prog.value = Math.max(0, mem.total_bytes - mem.available_bytes);
      hwCard.card.append(prog);
      hwCard.card.append(el('div', 'muted small', 'System memory used at capture: ' + fmtBytes(mem.total_bytes - mem.available_bytes) + ' of ' + fmtBytes(mem.total_bytes)));
    }
    if (Array.isArray(cpu.features) && cpu.features.length) {
      const fc = el('div', 'chips chips-static');
      for (const f of cpu.features) fc.append(el('span', 'chip-static', safeStr(f, 32)));
      hwCard.card.append(fc);
    }

    const appCard = makeEnvCard('Application & Build');
    addKv(appCard.dl, 'Name', app.name);
    addKv(appCard.dl, 'Profile', app.profile);
    addKv(appCard.dl, 'Aurora version', app.aurora_version, true);
    addKv(appCard.dl, 'arthac version', app.arthac, true);
    addKv(appCard.dl, 'Optimization', app.optimization_flag, true);
    addKv(appCard.dl, 'Git revision', app.git_revision, true);
    addKv(appCard.dl, 'Build fingerprint', app.build_fingerprint, true);
    if (app.target) addKv(appCard.dl, 'Target', (app.target.triple || '') + ' (' + (app.target.abi || '') + ')', true);

    const bin = env.dependencies && env.dependencies.binary && typeof env.dependencies.binary === 'object' ? env.dependencies.binary : null;
    if (bin) {
      const binCard = makeEnvCard('Executable Binary');
      addKv(binCard.dl, 'SHA-256', bin.sha256, true);
      if (bin.build_id) addKv(binCard.dl, 'GNU Build ID', bin.build_id, true);
      if (isNum(bin.size_bytes)) addKv(binCard.dl, 'Size', fmtBytes(bin.size_bytes));
      if (bin.elf && typeof bin.elf === 'object') {
        addKv(binCard.dl, 'ELF', (bin.elf.class || '') + ' · ' + (bin.elf.type || '') + ' · ' + (bin.elf.machine || ''));
        if (bin.elf.interpreter) addKv(binCard.dl, 'Interpreter', bin.elf.interpreter, true);
      }
    }
    if (fusion) {
      const fc = makeEnvCard('Fusion Runtime');
      addKv(fc.dl, 'Framework', fusion.framework);
      addKv(fc.dl, 'GTK / WebKit', (fusion.gtk_version || '?') + ' / ' + (fusion.webkit_version || '?'), true);
      addKv(fc.dl, 'Display backend', fusion.display_backend);
      addKv(fc.dl, 'Dev mode', fusion.dev_mode ? 'true' : 'false');
      if (fusion.window) {
        const w = fusion.window;
        addKv(fc.dl, 'Window', w.width + '×' + w.height + ' (scale ' + (w.scale_factor || 1) + 'x)', true);
        addKv(fc.dl, 'Window flags', ['borderless=' + w.borderless, 'composited=' + w.composited, 'maximized=' + w.maximized, 'fullscreen=' + w.fullscreen].join(', '), true);
      }
      if (fusion.screen && fusion.screen.width > 0) {
        addKv(fc.dl, 'Primary monitor', fusion.screen.width + '×' + fusion.screen.height + ' (scale ' + (fusion.screen.scale_factor || 1) + 'x)', true);
      }
      if (isNum(fusion.capabilities_count)) addKv(fc.dl, 'Allowed capabilities', String(fusion.capabilities_count));
      if (fusion.replay) addKv(fc.dl, 'Masked regions', String(fusion.replay.masked_regions_count ?? 0));
      addKv(fc.dl, 'Started (UTC)', fusion.started_utc || 'Unavailable', true);
      addKv(fc.dl, 'Stopped (UTC)', fusion.stopped_utc || 'Unavailable', true);
      addKv(fc.dl, 'Stop reason', fusion.stop_reason || 'Unavailable');
    }
    byId('environment-raw').textContent = JSON.stringify(env, null, 2);

    // Dependencies tab
    byId('dependencies-raw').textContent = JSON.stringify(deps, null, 2);
    let depStatusFilter = 'ALL';
    if (compDetail && compDetail.summary.total > 0) {
      const s = compDetail.summary;
      const dk = byId('dep-kpis');
      addKpi(dk, 'Total', String(s.total), '', '');
      addKpi(dk, 'Match', String(s.match), '', s.match > 0 ? 'ok' : '');
      addKpi(dk, 'Mismatch', String(s.mismatch), '', s.mismatch > 0 ? 'danger' : '');
      addKpi(dk, 'Missing', String(s.missing), '', s.missing > 0 ? 'warn' : '');
      addKpi(dk, 'Unverified', String(s.unverified), '', '');
      const depBtns = [];
      for (const st of ['ALL', 'MISMATCH', 'MISSING', 'UNVERIFIED', 'MATCH']) {
        const cnt = st === 'ALL' ? s.total : (s[st.toLowerCase()] || 0);
        if (st !== 'ALL' && cnt === 0) continue;
        const b = el('button', 'chip', st + ' (' + cnt + ')');
        b.type = 'button'; b.dataset.status = st;
        b.setAttribute('aria-pressed', st === 'ALL' ? 'true' : 'false');
        b.addEventListener('click', () => {
          depStatusFilter = st;
          for (const x of depBtns) x.setAttribute('aria-pressed', x.dataset.status === st ? 'true' : 'false');
          renderDeps();
        });
        depBtns.push(b); byId('dep-chips').append(b);
      }
      function renderDeps() {
        const q = byId('dep-search').value.trim().toLowerCase();
        const body = byId('dep-body'); body.textContent = '';
        const rows = compDetail.libraries.filter(row => {
          if (depStatusFilter !== 'ALL' && row.status !== depStatusFilter) return false;
          if (q && !(safeStr(row.soname, 200) + ' ' + safeStr(row.local_location, 256)).toLowerCase().includes(q)) return false;
          return true;
        });
        byId('dep-empty').hidden = rows.length > 0;
        for (const row of rows) {
          const tr = el('tr');
          const stTd = el('td'); stTd.append(el('span', statusPillClass(row.status), row.status)); tr.append(stTd);
          tr.append(el('td', 'mono', safeStr(row.soname, 128)));
          const expTd = el('td', 'mono', fmtShortHash(row.expected_sha256)); expTd.title = safeStr(row.expected_sha256, 128); tr.append(expTd);
          const locTd = el('td', 'mono', row.local_sha256 ? fmtShortHash(row.local_sha256) : '—'); locTd.title = safeStr(row.local_sha256, 128); tr.append(locTd);
          const szText = (isNum(row.expected_size) && row.expected_size >= 0 ? fmtBytes(row.expected_size) : '—')
            + (isNum(row.local_size) && row.local_size >= 0 && row.local_size !== row.expected_size ? ' → ' + fmtBytes(row.local_size) : '');
          tr.append(el('td', 'mono', szText));
          tr.append(el('td', 'mono muted', row.local_location || '—'));
          body.append(tr);
        }
      }
      byId('dep-search').oninput = renderDeps;
      renderDeps();
    } else {
      byId('dep-table-wrap').hidden = true;
      byId('dep-search').hidden = true;
      const fb = byId('dependencies-fallback');
      fb.textContent = safeStr(data.comparison, 16000) || 'No comparable library inventory recorded in this report.';
      fb.hidden = false;
    }

    // Screenshots tab
    const shotsGrid = byId('shots-grid');
    byId('shots-meta').textContent = images.length + ' included · ' + refused + ' refused' +
      (isNum(redactions.masked_regions_count) ? ' · ' + redactions.masked_regions_count + ' masked regions configured' : '');
    byId('shots-empty').hidden = images.length > 0;
    images.forEach((it, idx) => {
      const card = el('button', 'shot-card'); card.type = 'button';
      const img = new Image(); img.className = 'shot-thumb'; img.src = it.file + cacheBust; img.alt = it.file;
      const info = el('div', 'shot-info');
      info.append(el('span', 'shot-name', it.file));
      const meta = [];
      if (isNum(it.width) && isNum(it.height)) meta.push(it.width + '×' + it.height);
      if (isNum(it.bytes)) meta.push(fmtBytes(it.bytes));
      if (isNum(it.color_type)) meta.push(colorTypeName(it.color_type, it.bit_depth));
      info.append(el('div', 'muted', meta.join(' · ') || 'Validated PNG'));
      if (it.sha256) info.append(el('div', 'mono muted small', fmtShortHash(it.sha256)));
      card.append(img, info);
      card.addEventListener('click', () => openLightbox(idx));
      shotsGrid.append(card);
    });

    // Bundle & Privacy tab
    const bKv = byId('bundle-kv');
    addKv(bKv, 'File', bundle.file_name || 'Unavailable', true);
    addKv(bKv, 'Size', isNum(bundle.bytes) ? fmtBytes(bundle.bytes) + ' (' + bundle.bytes + ' B)' : 'Unavailable');
    addKv(bKv, 'Bundle SHA-256', bundle.sha256 || 'Unavailable', true);
    const manBody = byId('manifest-body');
    for (const en of (Array.isArray(bundle.entries) ? bundle.entries : [])) {
      const tr = el('tr');
      tr.append(el('td', 'mono', safeStr(en?.name, 128)));
      tr.append(el('td', 'mono', isNum(en?.bytes) ? fmtBytes(en.bytes) : '—'));
      tr.append(el('td', 'mono muted', safeStr(en?.sha256, 128)));
      manBody.append(tr);
    }
    const rKv = byId('redactions-kv');
    addKv(rKv, 'Policy', redactions.policy);
    addKv(rKv, 'Screenshots included', redactions.screenshots_included === true ? 'yes' : (redactions.screenshots_included === false ? 'no' : null));
    addKv(rKv, 'Screenshots captured / refused', (redactions.screenshots_captured ?? '—') + ' / ' + (redactions.screenshots_refused ?? refused));
    addKv(rKv, 'Masked regions configured', redactions.masked_regions_count !== undefined ? String(redactions.masked_regions_count) : null);
    addKv(rKv, 'Dropped events', String(redactions.dropped_events ?? dropped));
    for (const cat of (Array.isArray(redactions.excluded_categories) ? redactions.excluded_categories : [])) {
      byId('excluded-chips').append(el('span', 'chip-static', 'excluded: ' + safeStr(cat, 64)));
    }
    byId('limits').textContent = safeStr(data.limits, 2000);
    byId('report-raw').textContent = JSON.stringify(report, null, 2);
    byId('redactions-raw').textContent = JSON.stringify(redactions, null, 2);

    selectTab(tabDefs.some(t => t.id === activeTab) ? activeTab : 'overview');
  }

  async function fetchCurrentReport() {
    try {
      const resp = await fetch('aurora://app/report-data.json?v=' + Date.now(), { cache: 'no-store' });
      if (!resp.ok) {
        if (!hasReport) showEmpty('');
        return;
      }
      const parsed = await resp.json();
      renderReport(parsed);
    } catch (e) {
      showBannerError('Could not load report data.');
    }
  }

  window.addEventListener('aurora:report-loaded', fetchCurrentReport);
  window.addEventListener('aurora:report-error', evt => showBannerError(evt?.detail?.message || 'Failed to open report.'));

  const embedded = byId('data');
  if (embedded && embedded.textContent.trim()) {
    try {
      renderReport(JSON.parse(embedded.textContent));
    } catch (_) {
      showEmpty('Embedded report data could not be parsed.');
    }
  } else {
    showEmpty('');
  }

  window.webkit?.messageHandlers?.aurora?.postMessage({ capability: 'app.ready' });
})();

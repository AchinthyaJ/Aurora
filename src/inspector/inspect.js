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

  // Plain-English labels for technical values
  const STATUS_LABEL = {
    FAILED: 'Failed',
    INTERRUPTED: 'Stopped early',
    TIMED_OUT: 'Timed out',
    STARTED: 'Started',
    COMPLETED: 'Done',
    UNKNOWN: 'Unknown',
    MATCH: 'Same',
    MISMATCH: 'Different',
    MISSING: 'Not installed',
    UNVERIFIED: 'Could not check',
    EXACT_MATCH: 'Exact match',
    COMPATIBLE_SUBSTITUTE: 'Different ABI nearby',
    VERSION_MISMATCH: 'Version mismatch',
    Matched: 'Matched',
    Approximated: 'Approximated',
    Mismatched: 'Mismatched',
    Unavailable: 'Unavailable',
    Unverified: 'Unverified',
  };
  const KIND_LABEL = {
    recording: 'Recording',
    page_load: 'Page load',
    window_state: 'Window',
    window_resize: 'Resize',
    web_process: 'App engine',
    ipc: 'App action',
    navigation: 'Navigation',
    asset: 'File load',
    settings: 'Settings',
    screenshot: 'Screenshot',
    application_shutdown: 'App closed',
    application_crash: 'App crash',
    js_error: 'App error (JS)',
    promise_rejection: 'Background error',
    ui_click: 'Click',
    ui_change: 'Input changed',
    lifecycle: 'App state',
  };
  const TREND_LABEL = {
    growing: 'Rising',
    flat: 'Steady',
    decreasing: 'Dropping',
    unknown: 'Not enough data',
  };
  const EXCLUDED_LABEL = {
    cookies_and_auth: 'Cookies & logins',
    http_traffic: 'Web requests',
    ipc_payloads: 'Message contents',
    console_text: 'Console logs',
    environment_variables: 'System settings',
    user_identifiers: 'Your name & PC name',
    non_system_paths: 'Private folders',
  };
  const friendlyStatus = s => STATUS_LABEL[s] || s || 'Unknown';
  const friendlyKind = k => KIND_LABEL[k] || (k ? k.replace(/_/g, ' ') : 'Other');
  const friendlyTrend = t => TREND_LABEL[t] || 'Not enough data';
  const friendlyYesNo = b => b === true ? 'Yes' : (b === false ? 'No' : 'Not recorded');

  function fmtBytes(b) {
    if (!isNum(b) || b < 0) return '—';
    if (b < 1024) return b + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
    if (b < 1024 * 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + ' MB';
    return (b / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
  }
  function fmtKib(k) { return isNum(k) && k >= 0 ? fmtBytes(k * 1024) : '—'; }
  function fmtDurSec(s) {
    if (!isNum(s) || s < 0) return '—';
    if (s < 60) return s.toFixed(s < 10 ? 1 : 0) + ' sec';
    const m = Math.floor(s / 60);
    const rem = Math.floor(s % 60);
    if (m < 60) return m + 'm ' + rem + 's';
    const h = Math.floor(m / 60);
    return h + 'h ' + (m % 60) + 'm';
  }
  function fmtShortHash(h) {
    const s = safeStr(h, 128);
    return s.length > 16 ? s.slice(0, 10) + '…' + s.slice(-4) : (s || '—');
  }
  function colorTypeName(ct, bd) {
    const map = { 0: 'Black & white', 2: 'Color', 3: 'Palette image', 4: 'Grayscale', 6: 'Color image' };
    return map[ct] || 'PNG image';
  }
  function statusPillClass(st) {
    if (st === 'FAILED' || st === 'CRASHED' || st === 'MISSING' || st === 'MISMATCH' || st === 'VERSION_MISMATCH' || st === 'Mismatched') return 'pill pill-err';
    if (st === 'INTERRUPTED' || st === 'TIMED_OUT' || st === 'UNVERIFIED' || st === 'COMPATIBLE_SUBSTITUTE' || st === 'Approximated' || st === 'Unverified' || st === 'Unavailable') return 'pill pill-warn';
    if (st === 'COMPLETED' || st === 'MATCH' || st === 'EXACT_MATCH' || st === 'Matched') return 'pill pill-ok';
    if (st === 'STARTED') return 'pill pill-info';
    return 'pill pill-muted';
  }
  function addKv(dl, key, val, mono) {
    const wrap = el('div', 'kv-item');
    wrap.append(el('dt', '', key));
    wrap.append(el('dd', mono ? 'mono' : '', (val === undefined || val === null || val === '') ? 'Not recorded' : String(val)));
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

  // Theme toggle (light/dark, follows system preference initially)
  const cssVar = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const themeBtn = byId('theme-toggle');
  function applyTheme(dark) {
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    themeBtn.textContent = dark ? 'Light mode' : 'Dark mode';
    if (hasReport) {
      if (activeTab === 'overview') activeStartupDrawer();
      if (activeTab === 'resources') for (const d of activeChartDrawers) d(null);
    }
  }
  const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  applyTheme(prefersDark);
  themeBtn.addEventListener('click', () => {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    applyTheme(!isDark);
  });

  function showEmpty(errMsg) {
    hasReport = false;
    byId('empty-state').hidden = false;
    byId('tabbar').hidden = true;
    byId('main-content').hidden = true;
    byId('bundle-subtitle').textContent = 'Drop a .aurbug file or click Open';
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
    banner.textContent = 'Could not open that file: ' + safeStr(errMsg, 500);
    banner.hidden = false;
  }

  function selectTab(id) {
    activeTab = id;
    for (const btn of tabButtons) btn.setAttribute('aria-selected', btn.dataset.tab === id ? 'true' : 'false');
    for (const panel of document.querySelectorAll('.panel')) panel.hidden = panel.dataset.tab !== id;
    if (id === 'resources') for (const d of activeChartDrawers) d(null);
    if (id === 'overview') activeStartupDrawer();
  }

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
    byId('lb-zoom').textContent = 'Full size';
    byId('lightbox').hidden = false;
  }
  function closeLightbox() { byId('lightbox').hidden = true; }
  function toggleZoom() {
    const zoomed = byId('lb-stage').classList.toggle('zoomed');
    byId('lb-zoom').textContent = zoomed ? 'Fit to window' : 'Full size';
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
      showEmpty('This report file looks empty or unreadable.');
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
      'dep-body', 'shots-grid', 'bundle-kv', 'manifest-body', 'redactions-kv', 'excluded-chips',
      'recon-backends', 'recon-compare-body', 'recon-deps-body', 'recon-limits']) {
      clear(id);
    }
    const kindSel = byId('event-kind');
    kindSel.textContent = '';
    const allOpt = el('option', '', 'All types');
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
    if (fusion && fusion.started_utc) subParts.push(safeStr(fusion.started_utc, 32).replace('T', ' ').replace('Z', ' UTC'));
    byId('bundle-subtitle').textContent = subParts.join(' · ') || 'Bug report viewer';

    // Friendly tabs
    const tabDefs = [
      { id: 'overview', label: 'Summary' },
      { id: 'events', label: 'Activity', count: events.length, alert: failureEvents.length > 0 },
      { id: 'resources', label: 'Performance', count: samples.length },
      { id: 'environment', label: 'Device & App' },
      { id: 'dependencies', label: 'Libraries', count: compDetail ? compDetail.summary.total : 0, alert: compDetail ? (compDetail.summary.mismatch + compDetail.summary.missing > 0) : false },
      { id: 'reconstruct', label: 'Reconstruct' },
      { id: 'screenshots', label: 'Screenshots', count: images.length },
      { id: 'bundle', label: 'Details & Privacy' },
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

    // Friendly alert banner
    const alerts = [];
    if (failureEvents.length > 0) alerts.push(failureEvents.length + ' problem' + (failureEvents.length === 1 ? '' : 's') + ' recorded');
    if (dropped > 0) alerts.push(dropped + ' step' + (dropped === 1 ? '' : 's') + ' skipped (limit reached)');
    if (refused > 0) alerts.push(refused + ' screenshot' + (refused === 1 ? '' : 's') + ' skipped');
    if (compDetail && compDetail.summary.mismatch > 0) alerts.push(compDetail.summary.mismatch + ' library version difference' + (compDetail.summary.mismatch === 1 ? '' : 's'));
    if (alerts.length) {
      const banner = byId('alert-banner');
      banner.textContent = 'Heads up: ' + alerts.join(' · ') + '.';
      banner.hidden = false;
    }

    // Summary KPIs
    const kpiGrid = byId('kpi-grid');
    addKpi(kpiGrid, 'Recording length', fmtDurSec(totalDur), fusion && fusion.stop_reason ? safeStr(fusion.stop_reason, 48) : '', '');
    addKpi(kpiGrid, 'Steps recorded', String(events.length), failureEvents.length > 0 ? (failureEvents.length + ' problem' + (failureEvents.length === 1 ? '' : 's')) : 'No problems', failureEvents.length > 0 ? 'danger' : 'ok');
    addKpi(kpiGrid, 'Skipped', (dropped + refused) > 0 ? (dropped + ' steps · ' + refused + ' images') : 'None', (dropped + refused) > 0 ? 'Some info could not be saved' : 'Everything captured', (dropped > 0 || refused > 0) ? 'warn' : '');
    const capShots = isNum(redactions.screenshots_captured) ? redactions.screenshots_captured : images.length;
    addKpi(kpiGrid, 'Screenshots', String(images.length), capShots > images.length ? ((capShots - images.length) + ' left out by user') : 'Shared in report', '');
    const peakRss = resSummary && isNum(resSummary.peak_rss_kib) ? resSummary.peak_rss_kib
      : (samples.length ? Math.max(...samples.map(s => isNum(s.peak_rss_kib) ? s.peak_rss_kib : 0)) : -1);
    addKpi(kpiGrid, 'Most memory used', peakRss >= 0 ? fmtKib(peakRss) : 'Not recorded',
      resSummary && resSummary.rss_trend && resSummary.rss_trend !== 'unknown' ? ('Usage: ' + friendlyTrend(resSummary.rss_trend)) : '',
      resSummary && resSummary.rss_trend === 'growing' ? 'warn' : '');
    if (resSummary && isNum(resSummary.cpu_ms_delta)) {
      const util = (isNum(resSummary.duration_ms) && resSummary.duration_ms > 0)
        ? ((resSummary.cpu_ms_delta / resSummary.duration_ms) * 100).toFixed(1) + '% average'
        : 'From 1 check';
      addKpi(kpiGrid, 'CPU used', (resSummary.cpu_ms_delta / 1000).toFixed(2) + ' sec', util, '');
    } else {
      addKpi(kpiGrid, 'CPU used', 'Not recorded', '', '');
    }
    if (compDetail && compDetail.summary.total > 0) {
      const s = compDetail.summary;
      const tone = (s.mismatch > 0 || s.missing > 0) ? 'warn' : (s.match === s.total ? 'ok' : '');
      addKpi(kpiGrid, 'System libraries', s.match + ' of ' + s.total + ' same',
        (s.mismatch + s.missing) > 0 ? (s.mismatch + ' different · ' + s.missing + ' missing') : 'All match this PC', tone);
    } else {
      addKpi(kpiGrid, 'System libraries', 'Not recorded', '', '');
    }

    // Description & problems found
    byId('description').textContent = safeStr(data.note, 4000) || 'The user did not add a note.';
    const failEl = byId('failures');
    if (failureEvents.length === 0) {
      failEl.append(el('p', 'empty-msg', 'No crashes, errors, or interruptions were recorded.'));
    } else {
      byId('jump-failures').hidden = false;
      for (const fe of failureEvents.slice(0, 8)) {
        const item = el('div', 'failure-item');
        item.append(el('div', 'mono', (isNum(fe.t_s) ? fe.t_s.toFixed(1) + 's' : '—') + ' · ' + friendlyStatus(fe.status) + ' · ' + friendlyKind(fe.kind)));
        if (fe.detail) item.append(el('div', '', safeStr(fe.detail, 240)));
        failEl.append(item);
      }
      if (failureEvents.length > 8) failEl.append(el('p', 'muted small', '+ ' + (failureEvents.length - 8) + ' more in Activity tab.'));
    }

    // At a glance (never substitute local PC values)
    const snapDl = byId('overview-snapshot');
    const hw = env.hardware || {};
    const os = hw.os || {};
    const cpu = hw.cpu || {};
    const mem = hw.memory || {};
    const app = env.application || {};
    addKv(snapDl, 'App', (app.name || 'Not recorded') + (app.profile ? ' (' + app.profile + ' build)' : ''));
    addKv(snapDl, 'System', (os.pretty_name || os.id || 'Not recorded') + (os.kernel ? ' · kernel ' + os.kernel : ''));
    addKv(snapDl, 'Processor', (cpu.model || 'Not recorded') + (isNum(cpu.logical_cpus) ? ' (' + cpu.logical_cpus + ' threads)' : ''));
    addKv(snapDl, 'Memory', isNum(mem.total_bytes) ? fmtBytes(mem.total_bytes) + (isNum(mem.available_bytes) ? ' (' + fmtBytes(mem.available_bytes) + ' free)' : '') : 'Not recorded');
    addKv(snapDl, 'Display', os.display_server || (fusion && fusion.display_backend) || 'Not recorded');
    if (fusion) {
      addKv(snapDl, 'Window engine', 'GTK ' + (fusion.gtk_version || '?') + ' / WebKit ' + (fusion.webkit_version || '?'));
      if (fusion.window) addKv(snapDl, 'Window size', fusion.window.width + '×' + fusion.window.height);
      addKv(snapDl, 'Recorded on', fusion.started_utc ? fusion.started_utc.replace('T', ' ').replace('Z', ' UTC') : 'Not recorded');
    }

    activeStartupDrawer = function () {
      if (!fusion || !fusion.startup_ms) return;
      const st = fusion.startup_ms;
      const stages = [
        ['Window system', st.gtk_init],
        ['Browser engine', st.webview_init],
        ['Page loading', st.load_started],
        ['Page received', st.load_committed],
        ['Page finished', st.load_finished],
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
      const cText = cssVar('--canvas-text') || '#526b75';
      const cGrid = cssVar('--canvas-grid') || '#e7eff0';
      const cInk = cssVar('--ink') || '#122933';
      ctx.clearRect(0, 0, W, canvas.height);
      ctx.font = '12px system-ui, sans-serif';
      stages.forEach(([label, val], idx) => {
        const y = padT + idx * rowH;
        const barW = Math.max(6, (val / maxV) * (W - padL - padR));
        ctx.fillStyle = cText;
        ctx.textAlign = 'right';
        ctx.fillText(label, padL - 12, y + 16);
        ctx.fillStyle = cGrid;
        ctx.fillRect(padL, y + 5, W - padL - padR, 14);
        ctx.fillStyle = idx === stages.length - 1 ? '#0b9b8d' : '#3b82f6';
        ctx.fillRect(padL, y + 5, barW, 14);
        ctx.fillStyle = cInk;
        ctx.textAlign = 'left';
        ctx.fillText(val.toFixed(0) + ' ms', padL + barW + 8, y + 16);
      });
    };

    // Activity tab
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
      const opt = el('option', '', friendlyKind(k));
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
      const lbl = st === 'ALL' ? 'All' : (st === 'FAILURES' ? 'Problems' : friendlyStatus(st));
      const btn = el('button', 'chip', lbl + ' (' + count + ')');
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
          const hay = [ev?.id, ev?.kind, friendlyKind(ev?.kind), ev?.status, friendlyStatus(ev?.status), ev?.detail]
            .map(x => safeStr(x, 256)).join(' ').toLowerCase();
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
        tr.append(el('td', 'mono', isNum(ev?.t_s) ? ev.t_s.toFixed(1) + 's' : '—'));
        let delta = '—';
        if (isNum(ev?.t_s) && prevT !== null) {
          const dms = Math.round((ev.t_s - prevT) * 1000);
          delta = dms >= 1000 ? ('+' + (dms / 1000).toFixed(1) + 's') : ('+' + dms + 'ms');
        }
        tr.append(el('td', 'mono muted', delta));
        const stTd = el('td');
        stTd.append(el('span', statusPillClass(st), friendlyStatus(st)));
        tr.append(stTd);
        tr.append(el('td', '', friendlyKind(safeStr(ev?.kind, 48))));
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

    // Performance tab
    byId('resource-scope').textContent = 'Measured for the main app window (excludes browser helper processes)';
    const resKpis = byId('resource-kpis');
    addKpi(resKpis, 'Checks taken', String(samples.length), resSummary && isNum(resSummary.duration_ms) ? fmtDurSec(resSummary.duration_ms / 1000) : '', '');
    if (resSummary) {
      if (isNum(resSummary.cpu_ms_delta)) addKpi(resKpis, 'CPU used', (resSummary.cpu_ms_delta / 1000).toFixed(2) + ' sec', '', '');
      if (isNum(resSummary.peak_rss_kib)) addKpi(resKpis, 'Most memory used', fmtKib(resSummary.peak_rss_kib), resSummary.rss_trend ? friendlyTrend(resSummary.rss_trend) : '', resSummary.rss_trend === 'growing' ? 'warn' : '');
      if (isNum(resSummary.rss_growth_kib)) addKpi(resKpis, 'Memory change', (resSummary.rss_growth_kib >= 0 ? '+' : '-') + fmtKib(Math.abs(resSummary.rss_growth_kib)).replace('—', '0 B'), fmtKib(resSummary.rss_start_kib) + ' → ' + fmtKib(resSummary.rss_end_kib), '');
      if (isNum(resSummary.max_threads)) addKpi(resKpis, 'Most threads', String(resSummary.max_threads), '', '');
      if (isNum(resSummary.max_fds)) addKpi(resKpis, 'Most open files', String(resSummary.max_fds), '', '');
      if (isNum(resSummary.major_faults_delta)) addKpi(resKpis, 'Disk reads (faults)', String(resSummary.major_faults_delta), 'In-memory: ' + (resSummary.minor_faults_delta ?? '—'), '');
      if (isNum(resSummary.ctx_switches_delta)) addKpi(resKpis, 'Task switches', String(resSummary.ctx_switches_delta), '', '');
    }
    byId('resources-raw').textContent = JSON.stringify(resources, null, 2);

    const chartDefs = [
      { title: 'CPU usage over time', fmt: v => (v / 1000).toFixed(2) + 's', series: [
        { key: 'cpu_ms', label: 'Total CPU', color: '#0a7a70', sw: 'sw-teal' },
        { key: 'user_cpu_ms', label: 'App work', color: '#2563eb', sw: 'sw-blue' },
        { key: 'sys_cpu_ms', label: 'System work', color: '#d97706', sw: 'sw-amber' },
      ]},
      { title: 'Memory usage over time', fmt: v => fmtKib(v), series: [
        { key: 'peak_rss_kib', label: 'Highest used', color: '#b91c1c', sw: 'sw-red' },
        { key: 'rss_kib', label: 'Current', color: '#0a7a70', sw: 'sw-teal' },
      ]},
      { title: 'Reserved memory (virtual)', fmt: v => fmtKib(v), series: [
        { key: 'vsize_kib', label: 'Reserved', color: '#7c3aed', sw: 'sw-purple' },
      ]},
      { title: 'Threads & open files', fmt: v => String(Math.round(v)), series: [
        { key: 'threads', label: 'Threads', color: '#2563eb', sw: 'sw-blue' },
        { key: 'fds', label: 'Open files', color: '#d97706', sw: 'sw-amber' },
      ]},
      { title: 'Memory page faults', fmt: v => String(Math.round(v)), series: [
        { key: 'minor_faults', label: 'Fast (in memory)', color: '#475569', sw: 'sw-slate' },
        { key: 'major_faults', label: 'Slow (from disk)', color: '#b91c1c', sw: 'sw-red' },
      ]},
      { title: 'Task switches', fmt: v => String(Math.round(v)), series: [
        { key: 'vol_ctx_switches', label: 'Normal', color: '#0a7a70', sw: 'sw-teal' },
        { key: 'invol_ctx_switches', label: 'Forced', color: '#d97706', sw: 'sw-amber' },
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
        const cGrid = cssVar('--canvas-grid') || '#e2ecee';
        const cText = cssVar('--canvas-text') || '#526b75';
        ctx.clearRect(0, 0, W, H);
        const tMin = samples[0].t_ms, tMax = Math.max(samples[samples.length - 1].t_ms, tMin + 1);
        let yMax = 0;
        for (const sr of activeSeries) for (const s of samples) if (isNum(s[sr.key]) && s[sr.key] > yMax) yMax = s[sr.key];
        if (yMax <= 0) yMax = 1;
        const xOf = t => pL + ((t - tMin) / (tMax - tMin)) * plotW;
        const yOf = v => pT + plotH - (v / yMax) * plotH;
        ctx.strokeStyle = cGrid; ctx.lineWidth = 1; ctx.fillStyle = cText;
        ctx.font = '11px system-ui, sans-serif'; ctx.textAlign = 'right';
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
          const pts = [];
          for (const s of samples) if (isNum(s[sr.key]) && s[sr.key] >= 0) pts.push([xOf(s.t_ms), yOf(s[sr.key])]);
          if (pts.length >= 2) {
            ctx.save();
            ctx.globalAlpha = 0.1;
            ctx.fillStyle = sr.color;
            ctx.beginPath();
            ctx.moveTo(pts[0][0], pT + plotH);
            for (const p of pts) ctx.lineTo(p[0], p[1]);
            ctx.lineTo(pts[pts.length - 1][0], pT + plotH);
            ctx.closePath();
            ctx.fill();
            ctx.restore();
          }
          ctx.strokeStyle = sr.color; ctx.lineWidth = 2.4; ctx.beginPath();
          pts.forEach((p, idx) => { if (idx === 0) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]); });
          ctx.stroke();
          if (pts.length === 1) {
            ctx.fillStyle = sr.color; ctx.beginPath(); ctx.arc(pts[0][0], pts[0][1], 4.5, 0, Math.PI * 2); ctx.fill();
          }
        }
        if (isNum(hoverIdx) && hoverIdx >= 0 && hoverIdx < samples.length) {
          const hs = samples[hoverIdx], hx = xOf(hs.t_ms);
          ctx.strokeStyle = '#94a3b8'; ctx.lineWidth = 1; ctx.setLineDash([4, 3]);
          ctx.beginPath(); ctx.moveTo(hx, pT); ctx.lineTo(hx, pT + plotH); ctx.stroke(); ctx.setLineDash([]);
          const lines = ['At ' + (hs.t_ms / 1000).toFixed(1) + ' sec'];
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
    if (!activeChartDrawers.length) chartsRoot.append(el('div', 'card', 'No performance measurements were saved in this report.'));

    // Device & App tab
    const envCards = byId('env-cards');
    function makeEnvCard(title) {
      const c = el('div', 'card');
      const h = el('div', 'card-head'); h.append(el('h2', '', title));
      const dl = el('dl', 'kv-grid'); c.append(h, dl); envCards.append(c);
      return { card: c, dl };
    }
    const osCard = makeEnvCard('Operating system');
    addKv(osCard.dl, 'System', os.pretty_name || os.id);
    addKv(osCard.dl, 'Version', os.id ? (os.id + (os.version_id && os.version_id !== 'UNKNOWN' ? ' ' + os.version_id : '')) : null);
    addKv(osCard.dl, 'Kernel', os.kernel && os.kernel !== 'UNKNOWN' ? os.kernel : null, true);
    addKv(osCard.dl, 'Display system', os.display_server && os.display_server !== 'UNKNOWN' ? os.display_server : null);
    if (isNum(os.uptime_s)) addKv(osCard.dl, 'PC uptime', fmtDurSec(os.uptime_s));
    if (hw.loadavg) addKv(osCard.dl, 'System load (1 / 5 / 15m)', hw.loadavg, true);

    const hwCard = makeEnvCard('Hardware');
    addKv(hwCard.dl, 'Processor', cpu.model && cpu.model !== 'UNKNOWN' ? cpu.model : null);
    addKv(hwCard.dl, 'Chip type', cpu.architecture);
    addKv(hwCard.dl, 'Cores (virtual / real)', (cpu.logical_cpus ?? '—') + ' / ' + (cpu.physical_cores ?? '—'));
    addKv(hwCard.dl, 'Memory total', isNum(mem.total_bytes) ? fmtBytes(mem.total_bytes) : null);
    if (isNum(mem.available_bytes)) addKv(hwCard.dl, 'Memory free', fmtBytes(mem.available_bytes));
    if (isNum(mem.swap_total_bytes)) addKv(hwCard.dl, 'Swap (free / total)', fmtBytes(mem.swap_free_bytes) + ' / ' + fmtBytes(mem.swap_total_bytes));
    if (isNum(mem.total_bytes) && mem.total_bytes > 0 && isNum(mem.available_bytes)) {
      const prog = el('progress', 'mem-bar');
      prog.max = mem.total_bytes;
      prog.value = Math.max(0, mem.total_bytes - mem.available_bytes);
      hwCard.card.append(prog);
      hwCard.card.append(el('div', 'muted small', fmtBytes(mem.total_bytes - mem.available_bytes) + ' of ' + fmtBytes(mem.total_bytes) + ' memory in use when recorded'));
    }
    if (Array.isArray(cpu.features) && cpu.features.length) {
      const fc = el('div', 'chips chips-static');
      for (const f of cpu.features) fc.append(el('span', 'chip-static', safeStr(f, 32)));
      hwCard.card.append(fc);
    }

    const appCard = makeEnvCard('App & build');
    addKv(appCard.dl, 'Name', app.name && app.name !== 'UNKNOWN' ? app.name : null);
    addKv(appCard.dl, 'Build type', app.profile && app.profile !== 'UNKNOWN' ? app.profile : null);
    addKv(appCard.dl, 'Aurora version', app.aurora_version && app.aurora_version !== 'UNKNOWN' ? app.aurora_version : null, true);
    if (app.arthac && app.arthac !== 'UNKNOWN') addKv(appCard.dl, 'Compiler', app.arthac, true);
    if (app.git_revision && app.git_revision !== 'UNKNOWN') addKv(appCard.dl, 'Code revision', app.git_revision, true);
    if (app.build_fingerprint && app.build_fingerprint !== 'UNKNOWN') addKv(appCard.dl, 'Build fingerprint', app.build_fingerprint, true);

    const bin = env.dependencies && env.dependencies.binary && typeof env.dependencies.binary === 'object' ? env.dependencies.binary : null;
    if (bin) {
      const binCard = makeEnvCard('App file');
      addKv(binCard.dl, 'Fingerprint (SHA-256)', bin.sha256, true);
      if (bin.build_id) addKv(binCard.dl, 'Build ID', bin.build_id, true);
      if (isNum(bin.size_bytes)) addKv(binCard.dl, 'File size', fmtBytes(bin.size_bytes));
      if (bin.elf && typeof bin.elf === 'object') {
        addKv(binCard.dl, 'Format', (bin.elf.class || '') + ' · ' + (bin.elf.type || '') + ' · ' + (bin.elf.machine || ''));
      }
    }
    if (fusion) {
      const fc = makeEnvCard('Window & engine');
      addKv(fc.dl, 'Framework', fusion.framework);
      addKv(fc.dl, 'Engine versions', 'GTK ' + (fusion.gtk_version || '?') + ' / WebKit ' + (fusion.webkit_version || '?'));
      addKv(fc.dl, 'Display system', fusion.display_backend);
      addKv(fc.dl, 'Developer mode', friendlyYesNo(fusion.dev_mode));
      if (fusion.window) {
        const w = fusion.window;
        addKv(fc.dl, 'Window size', w.width + '×' + w.height + (w.scale_factor > 1 ? ' (' + w.scale_factor + 'x)' : ''));
        addKv(fc.dl, 'Full screen / Maximized', friendlyYesNo(w.fullscreen) + ' / ' + friendlyYesNo(w.maximized));
        addKv(fc.dl, 'Frameless window', friendlyYesNo(w.borderless));
      }
      if (fusion.screen && fusion.screen.width > 0) {
        addKv(fc.dl, 'Screen size', fusion.screen.width + '×' + fusion.screen.height + (fusion.screen.scale_factor > 1 ? ' (' + fusion.screen.scale_factor + 'x)' : ''));
      }
      if (isNum(fusion.capabilities_count)) addKv(fc.dl, 'Allowed app actions', String(fusion.capabilities_count));
      if (fusion.replay) addKv(fc.dl, 'Hidden screenshot areas', String(fusion.replay.masked_regions_count ?? 0));
      addKv(fc.dl, 'Started', fusion.started_utc ? fusion.started_utc.replace('T', ' ').replace('Z', ' UTC') : null);
      addKv(fc.dl, 'Ended', fusion.stopped_utc ? fusion.stopped_utc.replace('T', ' ').replace('Z', ' UTC') : null);
      addKv(fc.dl, 'Why recording stopped', fusion.stop_reason);
    }
    byId('environment-raw').textContent = JSON.stringify(env, null, 2);

    // Libraries tab
    byId('dependencies-raw').textContent = JSON.stringify(deps, null, 2);
    let depStatusFilter = 'ALL';
    if (compDetail && compDetail.summary.total > 0) {
      const s = compDetail.summary;
      const dk = byId('dep-kpis');
      addKpi(dk, 'Checked', String(s.total), '', '');
      addKpi(dk, 'Same', String(s.match), '', s.match > 0 ? 'ok' : '');
      addKpi(dk, 'Different', String(s.mismatch), '', s.mismatch > 0 ? 'danger' : '');
      addKpi(dk, 'Not installed', String(s.missing), '', s.missing > 0 ? 'warn' : '');
      addKpi(dk, 'Could not check', String(s.unverified), '', '');
      const depBtns = [];
      for (const st of ['ALL', 'MISMATCH', 'MISSING', 'UNVERIFIED', 'MATCH']) {
        const cnt = st === 'ALL' ? s.total : (s[st.toLowerCase()] || 0);
        if (st !== 'ALL' && cnt === 0) continue;
        const lbl = st === 'ALL' ? 'All' : friendlyStatus(st);
        const b = el('button', 'chip', lbl + ' (' + cnt + ')');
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
          const stTd = el('td'); stTd.append(el('span', statusPillClass(row.status), friendlyStatus(row.status))); tr.append(stTd);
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
      fb.textContent = safeStr(data.comparison, 16000) || 'No library list was saved in this report.';
      fb.hidden = false;
    }

    // Reconstruct tab
    const recon = data.reconstruction && typeof data.reconstruction === 'object' ? data.reconstruction : null;
    if (recon && recon.backends) {
      const bkEl = byId('recon-backends');
      const bkNames = [
        ['linux_ns', 'Linux sandbox'],
        ['bwrap', 'bubblewrap'],
        ['docker', 'Docker'],
        ['systemd_run', 'systemd limits'],
        ['cgroup_v2', 'cgroup v2'],
        ['vm_backend', 'VM (full OS)'],
      ];
      for (const [k, label] of bkNames) {
        const info = recon.backends[k];
        if (!info) continue;
        const ok = info.available === true;
        bkEl.append(el('span', 'pill ' + (ok ? 'pill-ok' : 'pill-muted'), label + ': ' + (ok ? 'available' : (info.status || 'unavailable'))));
      }
    }
    const cmpBody = byId('recon-compare-body');
    const fieldLabel = {
      build_fingerprint: 'App build',
      architecture: 'Chip type',
      os_id: 'Operating system',
      kernel: 'Kernel',
      cpu_model: 'Processor',
      logical_cpus: 'CPU threads',
      memory_total_bytes: 'Memory',
      cpu_governor: 'Power mode',
      locale: 'Language (locale)',
      timezone: 'Time zone',
      display_server: 'Display system',
    };
    for (const row of (recon && Array.isArray(recon.comparisons) ? recon.comparisons : [])) {
      const tr = el('tr');
      tr.append(el('td', '', fieldLabel[row.field] || row.field));
      tr.append(el('td', 'mono', safeStr(row.recorded, 80)));
      tr.append(el('td', 'mono', safeStr(row.current, 80)));
      const stTd = el('td');
      stTd.append(el('span', statusPillClass(row.status), friendlyStatus(row.status)));
      tr.append(stTd);
      tr.append(el('td', 'muted small', safeStr(row.note, 200)));
      cmpBody.append(tr);
    }
    const rDeps = recon && recon.dependencies && Array.isArray(recon.dependencies.items) ? recon.dependencies.items : [];
    byId('recon-approval-note').textContent = (recon && recon.approval_required)
      ? 'Approval required before installing any missing or different libraries (nothing was downloaded).'
      : 'No downloads needed.';
    const rdBody = byId('recon-deps-body');
    for (const row of rDeps) {
      const tr = el('tr');
      const stTd = el('td');
      stTd.append(el('span', statusPillClass(row.status), friendlyStatus(row.status)));
      tr.append(stTd);
      tr.append(el('td', 'mono', safeStr(row.soname, 128)));
      tr.append(el('td', 'mono muted', row.local_location || '—'));
      tr.append(el('td', 'muted small', safeStr(row.note, 200)));
      rdBody.append(tr);
    }
    const rlEl = byId('recon-limits');
    for (const lim of (recon && Array.isArray(recon.limitations) ? recon.limitations : ['No reconstruction plan saved.'])) {
      rlEl.append(el('div', 'muted small', '• ' + safeStr(lim, 240)));
    }
    const fname = safeStr(bundle.file_name, 128) || 'report.aurbug';
    byId('recon-commands').textContent =
      '# Prepare an offline reconstruction package (never downloads automatically)\n' +
      'aurora replay prepare "' + fname + '"\n\n' +
      '# View the reconstruction plan as JSON\n' +
      'aurora replay plan "' + fname + '"\n\n' +
      '# Run reproduction with recorded limits (requires an .aurora HTTP fixture)\n' +
      'aurora replay run "' + fname + '" --environment=recorded';

    // Screenshots tab
    const shotsGrid = byId('shots-grid');
    byId('shots-meta').textContent = images.length + ' shown · ' + refused + ' skipped' +
      (isNum(redactions.masked_regions_count) && redactions.masked_regions_count > 0
        ? ' · ' + redactions.masked_regions_count + ' private area' + (redactions.masked_regions_count === 1 ? '' : 's') + ' hidden'
        : '');
    byId('shots-empty').hidden = images.length > 0;
    images.forEach((it, idx) => {
      const card = el('button', 'shot-card'); card.type = 'button';
      const img = new Image(); img.className = 'shot-thumb'; img.src = it.file + cacheBust; img.alt = it.file;
      const info = el('div', 'shot-info');
      info.append(el('span', 'shot-name', 'Screenshot ' + (idx + 1)));
      const meta = [];
      if (isNum(it.width) && isNum(it.height)) meta.push(it.width + '×' + it.height);
      if (isNum(it.bytes)) meta.push(fmtBytes(it.bytes));
      if (isNum(it.color_type)) meta.push(colorTypeName(it.color_type, it.bit_depth));
      info.append(el('div', 'muted', meta.join(' · ') || 'Image'));
      card.append(img, info);
      card.addEventListener('click', () => openLightbox(idx));
      shotsGrid.append(card);
    });

    // Details & Privacy tab
    const bKv = byId('bundle-kv');
    addKv(bKv, 'File name', bundle.file_name, true);
    addKv(bKv, 'File size', isNum(bundle.bytes) ? fmtBytes(bundle.bytes) : null);
    addKv(bKv, 'Fingerprint (SHA-256)', bundle.sha256, true);
    const manBody = byId('manifest-body');
    for (const en of (Array.isArray(bundle.entries) ? bundle.entries : [])) {
      const tr = el('tr');
      tr.append(el('td', 'mono', safeStr(en?.name, 128)));
      tr.append(el('td', 'mono', isNum(en?.bytes) ? fmtBytes(en.bytes) : '—'));
      tr.append(el('td', 'mono muted', safeStr(en?.sha256, 128)));
      manBody.append(tr);
    }
    const rKv = byId('redactions-kv');
    addKv(rKv, 'Privacy rule', redactions.policy);
    addKv(rKv, 'Screenshots included', friendlyYesNo(redactions.screenshots_included));
    addKv(rKv, 'Screenshots taken / skipped', (redactions.screenshots_captured ?? '—') + ' / ' + (redactions.screenshots_refused ?? refused));
    addKv(rKv, 'Hidden screenshot areas', redactions.masked_regions_count !== undefined ? String(redactions.masked_regions_count) : null);
    addKv(rKv, 'Skipped steps', String(redactions.dropped_events ?? dropped));
    for (const cat of (Array.isArray(redactions.excluded_categories) ? redactions.excluded_categories : [])) {
      const key = safeStr(cat, 64);
      byId('excluded-chips').append(el('span', 'chip-static', 'Left out: ' + (EXCLUDED_LABEL[key] || key.replace(/_/g, ' '))));
    }
    byId('limits').textContent = 'Skipped steps: ' + dropped + ' · Skipped screenshots: ' + refused;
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
      showEmpty('This report could not be read.');
    }
  } else {
    showEmpty('');
  }

  window.webkit?.messageHandlers?.aurora?.postMessage({ capability: 'app.ready' });
})();

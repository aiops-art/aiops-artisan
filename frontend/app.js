/* AIOps Artisan 前端逻辑（对应 index.html / app.css） */
'use strict';

const API = location.origin + '/api';

const state = {
  incidents: [],
  incidentId: null,
  incSort: restoreFilter('incSort', 'last_seen_at'),
  incOrder: restoreFilter('incOrder', 'desc'),
  clusters: [],
  assets: [],
  assetAlerts: [],
  assetGroups: [],
  assetGroup: restoreFilter('assetGroup', ''),
  runbooks: [],
  editingRunbookId: null,
  kbTab: 'search',
  kbType: '',
  kbResults: [],
  kbAiMessages: [],
  kbAiBusy: false,
  kbRbOpen: false,
  settings: null,
  view: 'incidents',
  silences: [],
  noise: null,
  resolveIncidentId: null,
  resolveVerdict: 'true_positive',
  lastFaultReport: null,
  remPlans: [],
  currentPlanId: null,
  dash: null,
  clusterFilter: restoreFilter('clusterFilter', ''),
  incidentsTotal: 0,
  dateFilter: restoreFilter('dateFilter', ''),
  operator: 'user',
};

const $ = (id) => document.getElementById(id);
const FILTER_STORE = 'aiops.filters.v1';
function persistFilter(key, val) {
  try {
    const all = JSON.parse(localStorage.getItem(FILTER_STORE) || '{}');
    all[key] = val;
    localStorage.setItem(FILTER_STORE, JSON.stringify(all));
  } catch (_) {}
  return val;
}
function restoreFilter(key, def = '') {
  try {
    const all = JSON.parse(localStorage.getItem(FILTER_STORE) || '{}');
    return Object.prototype.hasOwnProperty.call(all, key) ? all[key] : def;
  } catch (_) { return def; }
}
function emptyState(title, hint = '') {
  return `<div class="empty"><div class="big">${esc(title)}</div>${hint ? `<div class="hint">${esc(hint)}</div>` : ''}</div>`;
}
function showError(el, err, label = '加载失败') {
  const msg = err && err.message ? err.message : '未知错误，请刷新重试';
  if (el) el.innerHTML = emptyState(label, msg);
  toast(`${label}: ${msg}`, true);
}
const esc = (s) => (s ?? '').toString().replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
const padNum = (n) => String(n).padStart(2, '0');
function parseUtc(s) {
  if (!s) return null;
  let t = String(s).trim();
  if (!/[zZ]$|[+-]\d\d:?\d\d$/.test(t)) t = t.replace(' ', 'T') + 'Z'; // 后端为 UTC-naive
  const d = new Date(t);
  return isNaN(d.getTime()) ? null : d;
}
// 统一按浏览器本地时区展示；原始 UTC 值放 hover title
const fmtTime = (s) => {
  const d = parseUtc(s);
  if (!d) return '-';
  return `${d.getFullYear()}-${padNum(d.getMonth() + 1)}-${padNum(d.getDate())} ${padNum(d.getHours())}:${padNum(d.getMinutes())}:${padNum(d.getSeconds())}`;
};
const utcTitle = (s) => (s ? `UTC ${String(s).replace('T', ' ').slice(0, 19)}` : '');
const fmtTimeTip = (s) => {
  if (!parseUtc(s)) return '<span>-</span>';
  return `<span title="${esc(utcTitle(s))}">${esc(fmtTime(s))}</span>`;
};

function sevBadge(v) {
  const s = (v || 'info').toLowerCase();
  const cls = ['critical', 'error', 'warning', 'info'].includes(s) ? s : 'info';
  return `<span class="badge badge-${cls}">${esc((v || 'info').toUpperCase())}</span>`;
}

const STATUS_LABEL = { open: '待处理', ack: '已确认', resolved: '已解决' };
function statusBadge(v) {
  const s = (v || 'open').toLowerCase();
  const cls = ['open', 'ack', 'resolved'].includes(s) ? s : 'muted';
  return `<span class="badge badge-${cls}">${esc(STATUS_LABEL[s] || (v || '').toUpperCase())}</span>`;
}

const _toastQueue = [];
let _toastBusy = false;
function renderMore(elId, shown, total, handler) {
  const el = $(elId);
  if (!el) return;
  if (shown < total) {
    el.style.display = '';
    el.innerHTML = `<button class="btn btn-sm" onclick="${handler}">加载更多（已显示 ${shown} / 共 ${total}）</button>`;
  } else {
    el.style.display = 'none';
  }
}

function toast(msg, isErr = false) {
  _toastQueue.push({ msg, isErr: !!isErr });
  if (!_toastBusy) showNextToast();
}
function showNextToast() {
  const t = $('toast');
  const next = _toastQueue.shift();
  if (!next) { _toastBusy = false; return; }
  _toastBusy = true;
  t.textContent = next.msg;
  t.classList.toggle('err', next.isErr);
  t.classList.add('show');
  clearTimeout(window._tt);
  window._tt = setTimeout(() => {
    t.classList.remove('show');
    setTimeout(showNextToast, 180);
  }, next.isErr ? 4000 : 2800);
}

function authHeaders(extra) {
  const out = Object.assign({}, extra || {});
  const tok = localStorage.getItem('aiops_token');
  if (tok) out['X-API-Token'] = tok;
  const sess = localStorage.getItem('aiops_session');
  if (sess) out['Authorization'] = 'Bearer ' + sess;
  return Object.keys(out).length ? out : undefined;
}
async function req(path, opt) {
  const o = Object.assign({}, opt || {});
  const h = authHeaders(o.headers);
  if (h) o.headers = h;
  const r = await fetch(API + path, o);
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.text()).slice(0, 200); } catch (e) { /* ignore */ }
    throw new Error(`HTTP ${r.status} ${detail}`);
  }
  return r.status === 204 ? null : r.json();
}
async function reqPage(path) {
  const h = authHeaders();
  const r = await fetch(API + path, h ? { headers: h } : undefined);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const data = await r.json();
  const hdr = parseInt(r.headers.get('X-Total-Count') || '', 10);
  return { data, total: isNaN(hdr) ? data.length : hdr };
}
const jget = (p) => req(p);
const jpost = (p) => req(p, { method: 'POST' });
const jjson = (p, method, body) => req(p, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

/* ---------------- 路由 / 导航 ---------------- */
const VALID_VIEWS = ['incidents', 'assets', 'graph', 'runbooks', 'remediation', 'ops', 'quality', 'trends', 'security', 'reports', 'sla', 'inspections', 'knowledge', 'settings'];

function parseHash() {
  const raw = (location.hash || '').replace(/^#/, '');
  const [pathPart, queryPart] = raw.split('?');
  const seg = pathPart.split('/');
  const view = seg[0] || 'incidents';
  const id = seg[1] ? decodeURIComponent(seg[1]) : null;
  const params = {};
  if (queryPart) new URLSearchParams(queryPart).forEach((v, k) => { params[k] = v; });
  return { view, id, params };
}

function setHash(view, id, params) {
  let h = '#' + view + (id ? '/' + encodeURIComponent(id) : '');
  const qs = new URLSearchParams();
  if (params) Object.entries(params).forEach(([k, v]) => { if (v) qs.set(k, v); });
  const q = qs.toString();
  if (q) h += '?' + q;
  if (location.hash !== h) history.replaceState(null, '', h);
}

function incidentHashParams() {
  const p = {};
  if ($('statusFilter').value) p.status = $('statusFilter').value;
  if (state.clusterFilter) p.cluster = state.clusterFilter;
  if ($('sevFilter').value) p.sev = $('sevFilter').value;
  if (state.dateFilter) p.date = state.dateFilter;
  const q = ($('q').value || '').trim();
  if (q) p.q = q;
  if (state.incSort && state.incSort !== 'last_seen_at') p.sort = state.incSort;
  if (state.incOrder && state.incOrder !== 'desc') p.order = state.incOrder;
  return p;
}

function syncIncidentHash() {
  if (state.view === 'incidents') setHash('incidents', state.incidentId, incidentHashParams());
}

function applyNavCollapsed() {
  const on = localStorage.getItem('aiops_nav_collapsed') === '1';
  const shell = document.querySelector('.shell');
  if (shell) shell.classList.toggle('nav-collapsed', on);
  const b = $('navCollapseBtn');
  if (b) { b.textContent = on ? '»' : '«'; b.title = on ? '展开菜单' : '收起菜单'; b.setAttribute('aria-label', b.title); }
}

function toggleNavCollapse() {
  const shell = document.querySelector('.shell');
  const on = shell && shell.classList.contains('nav-collapsed');
  try { localStorage.setItem('aiops_nav_collapsed', on ? '0' : '1'); } catch (e) {}
  applyNavCollapsed();
}

function toggleMobileNav(force) {
  const sb = document.querySelector('.sidebar');
  const ov = $('navOverlay');
  if (!sb || !ov) return;
  const on = force !== undefined ? !!force : !sb.classList.contains('open');
  sb.classList.toggle('open', on);
  ov.classList.toggle('open', on);
}

function switchView(v, opts = {}) {
  if (!document.getElementById('view-' + v)) return;
  if (window.innerWidth <= 720) toggleMobileNav(false);
  state.view = v;
  document.querySelectorAll('.view').forEach((el) => el.classList.toggle('active', el.id === 'view-' + v));
  document.querySelectorAll('.nav-item').forEach((el) => el.classList.toggle('active', el.dataset.view === v));
  if (!opts.skipHash) {
    if (v === 'incidents') setHash('incidents', state.incidentId, incidentHashParams());
    else setHash(v);
  }
  if (v === 'incidents') refreshAll();
  if (v === 'assets') loadAssets();
  if (v === 'graph') loadGraph();
  if (v === 'remediation') { loadRemediation(); loadChangeWindows(); }
  if (v === 'ops') loadOps();
  if (v === 'sla') loadSla();
  if (v === 'inspections') loadInspections();
  if (v === 'knowledge') { const tb = state.kbTab || 'search'; applyKbTab(tb); if (tb === 'ai') renderKbAi(); else loadKnowledge(); loadRunbooks().catch(() => {}); }
  if (v === 'quality') loadQuality();
  if (v === 'trends') loadTrends();
  if (v === 'security') loadSecurity();
  if (v === 'reports') loadReports();
  if (v === 'settings') loadSettings();
}

function bindNav() {
  document.querySelectorAll('.nav-item').forEach((el) => {
    el.addEventListener('click', () => switchView(el.dataset.view));
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); switchView(el.dataset.view); }
    });
  });
  document.querySelectorAll('#settingsTabs .tab').forEach((tab) => {
    tab.addEventListener('click', () => switchSettingsTab(tab.dataset.tab));
  });
}

function switchSettingsTab(name) {
  const _r = state.session && state.session.role;
  if (name === 'traffic' && _r === 'viewer') name = 'engine';
  document.querySelectorAll('#settingsTabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('#view-settings .tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + name));
  if (name === 'integrations' && (!_r || _r === 'admin')) { loadSsoConfig(); loadLlmConfig(); }
  if (name === 'traffic' && _r !== 'viewer') loadTraffic();
  if (name === 'rules') loadRuleFiles();
}

/* ---------------- 事件中心 ---------------- */
async function refreshAll() {
  await Promise.all([loadDashboard(), loadIncidents()]);
}

async function loadDashboard() {
  const d = await jget('/dashboard');
  state.dash = d;
  $('m_total').textContent = d.incidents_total;
  $('m_open').textContent = d.incidents_open;
  $('m_critical').textContent = d.critical_open;
  $('m_noise').textContent = d.noise_reduction_pct + '%';
  $('m_noise_sub').innerHTML = `原始告警 ${d.alerts_total} 条 · <span class="kpi-link" onclick="switchView('quality')">查看告警质量</span>`;
  const navInc = $('navIncidents');
  navInc.textContent = d.incidents_open;
  navInc.classList.toggle('hot', d.incidents_open > 0);
  renderDist();
}

function renderDist() {
  const d = state.dash;
  if (!d) return;
  const clusters = d.by_cluster || [];
  const totalAll = clusters.reduce((a, c) => a + (c.total || 0), 0);
  const openAll = clusters.reduce((a, c) => a + (c.open || 0), 0);
  const sel = $('clusterFilter');
  if (!sel) return;
  const opts = [`<option value="">全部集群（${openAll} 待处理 / ${totalAll}）</option>`];
  clusters.forEach((c) => {
    opts.push(`<option value="${esc(c.cluster)}">${esc(c.cluster)}（${c.open} / ${c.total}）</option>`);
  });
  sel.innerHTML = opts.join('');
  sel.value = state.clusterFilter || '';
}

function setClusterFilter(name) {
  state.clusterFilter = persistFilter('clusterFilter', name || '');
  const sel = $('clusterFilter');
  if (sel) sel.value = state.clusterFilter;
  loadIncidents();
}

function activeFilterSummary() {
  const parts = [];
  if (state.dateFilter) parts.push(`日期 ${state.dateFilter}`);
  if (state.clusterFilter) parts.push(`集群 ${state.clusterFilter}`);
  if ($('statusFilter').value) parts.push(`状态 ${$('statusFilter').value}`);
  if ($('sevFilter').value) parts.push(`级别 ${$('sevFilter').value}`);
  if (($('q').value || '').trim()) parts.push(`关键词 "${$('q').value.trim()}"`);
  return parts.join(' · ');
}

function updateFilterUi() {
  const active = !!(state.dateFilter || state.clusterFilter || $('statusFilter').value || $('sevFilter').value || ($('q').value || '').trim());
  const btn = $('clearFilters');
  if (btn) btn.style.display = active ? '' : 'none';
}

function clearFilters() {
  state.clusterFilter = persistFilter('clusterFilter', '');
  state.dateFilter = persistFilter('dateFilter', '');
  $('statusFilter').value = '';
  $('sevFilter').value = '';
  $('q').value = '';
  if ($('clusterFilter')) $('clusterFilter').value = '';
  renderDist();
  loadIncidents();
}

const INC_STATUS_OPTS = [['', '全部'], ['open', '待处理'], ['ack', '已确认'], ['resolved', '已解决']];
function renderIncStatusSeg() {
  const el = $('incStatusSeg');
  if (!el) return;
  const cur = $('statusFilter') ? $('statusFilter').value : '';
  el.innerHTML = INC_STATUS_OPTS.map(([v, l]) => `<div class="seg-item ${cur === v ? 'active' : ''}" onclick="setIncStatus('${v}')">${l}</div>`).join('');
}
function setIncStatus(v) {
  $('statusFilter').value = v || '';
  renderIncStatusSeg();
  loadIncidents();
}

function updateIncSortUi() {
  document.querySelectorAll('#view-incidents th.sortable').forEach((th) => {
    const k = th.dataset.sort;
    const ind = th.querySelector('.sort-ind');
    if (!ind) return;
    if (k === state.incSort) ind.textContent = state.incOrder === 'asc' ? '▲' : '▼';
    else ind.textContent = '';
  });
}
function setIncSort(key) {
  if (state.incSort === key) {
    state.incOrder = persistFilter('incOrder', state.incOrder === 'desc' ? 'asc' : 'desc');
  } else {
    state.incSort = persistFilter('incSort', key);
    state.incOrder = persistFilter('incOrder', (key === 'severity' || key === 'status' || key === 'service') ? 'asc' : 'desc');
  }
  updateIncSortUi();
  loadIncidents();
}

function renderIncidentTable() {
  const list = state.incidents;
  const fsum = activeFilterSummary();
  const total = state.incidentsTotal || list.length;
  const count = list.length < total ? `已显示 ${list.length} / 共 ${total} 条` : `共 ${total} 条`;
  $('list_meta').textContent = count;
  updateFilterUi();
  renderIncStatusSeg();
  updateIncSortUi();
  syncIncidentHash();
  if (!list.length) {
    $('inc_rows').innerHTML = `<tr><td colspan="4">${emptyState('暂无事件', '接入 Alertmanager / Zabbix 等监控源，或执行资产扫描后生成事件。')}</td></tr>`;
    return;
  }
  $('inc_rows').innerHTML = list.map((i) => `
    <tr class="clickable ${state.incidentId === i.id ? 'selected' : ''}" onclick="openIncident(${i.id})">
      <td><div class="cell-main">${esc(i.service)}</div>
          <div class="cell-sub mono">${esc(i.cluster)}</div></td>
      <td><div class="cell-main inc-main">
            ${sevBadge(i.severity)}${statusBadge(i.status)}${i.silenced ? '<span class="badge badge-muted">静默</span>' : ''}
            <span class="inc-title">${esc(i.title)}</span></div>
          <div class="cell-sub inc-sub">${esc(i.root_cause || '待确认')} · 置信度 ${i.confidence || 0}%</div></td>
      <td style="text-align:center"><span class="mono muted">${i.alert_count}</span></td>
      <td class="muted mono nowrap" style="font-size:12.5px">${fmtTimeTip(i.last_seen_at)}</td>
    </tr>`).join('');
}

const INC_PAGE = 30;
let _searchTimer = null;

function onIncidentSearch() {
  updateFilterUi();
  clearTimeout(_searchTimer);
  _searchTimer = setTimeout(() => loadIncidents().catch((e) => toast('搜索失败: ' + e.message, true)), 280);
}

function updateIncMore() {
  const wrap = $('inc_more');
  if (!wrap) return;
  const shown = state.incidents.length;
  const total = state.incidentsTotal || shown;
  if (shown < total) {
    wrap.style.display = '';
    wrap.innerHTML = `<button class="btn btn-sm" onclick="loadIncidents({ append: true })">加载更多（已显示 ${shown} / 共 ${total}）</button>`;
  } else {
    wrap.style.display = 'none';
  }
}

async function loadIncidents(opts = {}) {
  const append = !!opts.append;
  const params = new URLSearchParams();
  const status = $('statusFilter').value;
  const sev = $('sevFilter').value;
  const q = ($('q').value || '').trim();
  if (status) params.set('status', status);
  if (state.clusterFilter) params.set('cluster', state.clusterFilter);
  if (state.dateFilter) params.set('date', state.dateFilter);
  if (sev) params.set('severity', sev);
  if (q) params.set('q', q);
  const limit = append ? INC_PAGE : Math.max(INC_PAGE, state.incidents.length);
  params.set('limit', String(Math.min(limit, 500)));
  params.set('offset', String(append ? state.incidents.length : 0));
  if (state.incSort && state.incSort !== 'last_seen_at') params.set('sort', state.incSort);
  if (state.incOrder && state.incOrder !== 'desc') params.set('order', state.incOrder);
  const { data, total } = await reqPage('/incidents?' + params.toString());
  state.incidents = append ? state.incidents.concat(data) : data;
  state.incidentsTotal = total;
  renderIncidentTable();
  updateIncMore();
  if (state.incidentId && state.incidents.some((i) => i.id === state.incidentId)) openIncident(state.incidentId, false);
}

async function openIncident(id, rerender = true) {
  state.incidentId = id;
  syncIncidentHash();
  if (rerender) renderIncidentTable();
  const drawer = $('incidentDrawer');
  const overlay = $('drawerOverlay');
  drawer.classList.add('open');
  overlay.classList.add('open');
  document.body.style.overflow = 'hidden';
  $('drawer_title').textContent = `事件 #${id}`;
  $('drawer_sub').innerHTML = '';
  $('drawer_body').innerHTML = '<div class="empty"><div class="big">加载中...</div></div>';

  let i, fb = null, faultReports = [], similar = [];
  let chg = { changes: [], window_minutes: 60 };
  try {
    const [a, b, c, d, e] = await Promise.all([
      jget('/incidents/' + id),
      jget(`/incidents/${id}/changes`).catch(() => ({ changes: [], window_minutes: 60 })),
      jget(`/incidents/${id}/feedback`).catch(() => null),
      jget(`/ai/reports?type=incident_fault&target_id=${id}&limit=1`).catch(() => []),
      jget(`/incidents/${id}/similar`).catch(() => ({ similar: [] })),
    ]);
    i = a; chg = b; fb = c; faultReports = d || []; similar = (e && e.similar) || [];
  }
  catch (e) {
    if (String(e.message || '').includes('404')) {
      toast(`事件 #${id} 不存在`, true);
      closeIncidentDrawer();
      state.incidentId = null;
      syncIncidentHash();
      renderIncidentTable();
      return;
    }
    showError($('drawer_body'), e, '事件详情加载失败');
    return;
  }

  $('drawer_title').textContent = i.title;
  const fbBadge = fb ? (fb.verdict === 'false_positive'
    ? `<span class="badge badge-warning">误报${fb.reason ? ' · ' + esc(fb.reason) : ''}</span>`
    : '<span class="badge badge-resolved">有效告警</span>') : '';
  $('drawer_sub').innerHTML = `<span class="mono muted">#${i.id}</span>${sevBadge(i.severity)}${statusBadge(i.status)}
    ${i.silenced ? '<span class="badge badge-muted">静默</span>' : ''}${fbBadge}
    <span class="tag">集群 ${esc(i.cluster)}</span>
    <span class="tag">NS ${esc(i.namespace)}</span>
    <span class="tag">告警 ${i.alert_count}</span>
    <span class="muted mono">${fmtTimeTip(i.started_at)}</span>`;

  const actions = `
    <button class="btn btn-sm" onclick="collectEvidence(${id})">采集证据</button>
    <button class="btn btn-sm" onclick="analyzeIncident(${id})">LLM 分析</button>
    <button class="btn btn-sm" onclick="rescoreIncident(${id})">重算根因</button>
    <button class="btn btn-sm" onclick="notifyIncident(${id})">推送通知</button>
    <button class="btn btn-sm" onclick="genFaultReport(${id})">${faultReports.length ? '重新生成故障报告' : '生成故障报告'}</button>
    <button class="btn btn-sm" onclick="genPlanForIncident(${id})">生成自愈计划</button>
    <a class="btn btn-sm" href="/api/incidents/${id}/report" target="_blank" rel="noopener">导出复盘</a>
    ${i.status !== 'resolved'
      ? `<button class="btn btn-sm" onclick="ackIncident(${id})">确认</button><button class="btn btn-sm btn-primary" onclick="openResolveModal(${id})">标记解决</button>`
      : '<span class="badge badge-resolved">已解决</span>'}`;

  $('drawer_body').innerHTML = `
    <div class="drawer-actions">${actions}</div>

    <div class="drawer-section">
      <h4>根因判断</h4>
      <div class="cause">${esc(i.root_cause || '待确认')}</div>
      <div class="summary-text">${esc(i.summary || '-')}</div>
      <div class="conf">
        <span class="muted" style="font-size:11.5px">置信度</span>
        <div class="bar"><i style="width:${Math.max(0, Math.min(100, i.confidence || 0))}%"></i></div>
        <span class="mono">${i.confidence || 0}%</span>
      </div>
    </div>

    ${similar.length ? `
    <div class="drawer-section">
      <h4>相似历史事件 <span class="muted">${similar.length} 条 · 点卡片打开</span></h4>
      ${similar.map((sm) => `
        <div class="change-card" style="cursor:pointer" onclick="openIncident(${sm.id})">
          <div class="top"><span class="mono muted">#${sm.id}</span><span class="name">${esc(sm.title)}</span>
            ${sm.score >= 5 ? '<span class="badge badge-warning">高度相似</span>' : ''}</div>
          <div class="desc">根因：${esc(sm.root_cause || '-')} · 置信度 ${sm.confidence || 0}% · ${sm.duration_sec != null ? '用时 ' + fmtDur(sm.duration_sec) : '已解决'}</div>
          <div class="foot"><span>${sm.resolved_at ? '解决于 ' + fmtTimeTip(sm.resolved_at) : ''}</span></div>
        </div>`).join('')}
    </div>` : ''}

    <div class="drawer-section">
      <h4>AI 故障复盘报告 ${faultReports.length ? `<span class="muted">#${faultReports[0].id} · ${faultReports[0].fallback ? '模板降级' : 'LLM ' + esc(faultReports[0].model)} · ${esc(fmtTime(faultReports[0].created_at))}</span>` : ''}</h4>
      ${faultReports.length ? `
        <pre class="code" id="fault_report_md" style="max-height:340px">${esc(state.lastFaultReport && state.lastFaultReport.id === faultReports[0].id ? state.lastFaultReport.content_md : '')}</pre>
        <div class="drawer-actions" style="margin-top:8px">
          <button class="btn btn-sm" onclick="loadFaultReport(${faultReports[0].id})">查看全文</button>
          <button class="btn btn-sm" onclick="downloadFaultReport(${faultReports[0].id})">下载 .md</button>
        </div>` : '<div class="change-none">暂无故障复盘报告，点击上方「生成故障报告」按现有数据生成（LLM 未启用时自动模板降级）。</div>'}
    </div>

    <div class="drawer-section">
      <h4>近期变更 <span class="muted">故障前 ${chg.window_minutes || 60} 分钟内 · ${chg.changes.length} 条</span></h4>
      ${chg.changes.length ? chg.changes.map((c) => `
        <div class="change-card">
          <div class="top">
            <span class="badge badge-accent">${esc(c.source || 'manual')}</span>
            <span class="name">${esc(c.service)}${c.version ? ' · ' + esc(c.version) : ''}</span>
            ${c.minutes_before != null ? `<span class="badge badge-muted">提前 ${c.minutes_before} 分钟</span>` : ''}
          </div>
          <div class="desc">${esc(c.summary || '-')}</div>
          <div class="foot">
            <span>${fmtTimeTip(c.occurred_at)}</span>
            ${c.operator ? `<span>操作人 ${esc(c.operator)}</span>` : ''}
            <span>集群 ${esc(c.cluster || '*')} · ${esc(c.env || '-')}</span>
            ${c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener">查看变更</a>` : ''}
          </div>
        </div>`).join('') : '<div class="change-none">该时间窗内没有匹配的发布/配置变更（可通过 POST /api/changes 推送变更事件）</div>'}
    </div>

    <div class="drawer-section">
      <h4>处置建议</h4>
      <pre class="code">${esc(i.suggestion || '-')}</pre>
    </div>

    <div class="drawer-section">
      <h4>证据链 <span class="muted">${(i.evidences || []).length} 条</span></h4>
      <div class="timeline">
        ${(i.evidences || []).map((e) => `
          <div class="tl-item">
            <div class="tl-rail"><span class="tl-dot ${esc(e.type || '')}"></span><span class="tl-line"></span></div>
            <div>
              <div class="tl-top"><span class="tl-type">${esc(e.type || 'evidence')}</span><span class="tl-time">${fmtTimeTip(e.created_at)}</span></div>
              <div class="tl-content">${esc(e.content || '')}</div>
              <div class="tl-src">source: ${esc(e.source || '-')}</div>
            </div>
          </div>`).join('') || '<div class="muted">暂无证据，可点击「采集证据」</div>'}
      </div>
    </div>

    <div class="drawer-section">
      <h4>关联告警 <span class="muted">${(i.alerts || []).length} 条</span></h4>
      ${(i.alerts || []).map((a) => `
        <div class="alert-card">
          <div class="top"><span class="name">${esc(a.alertname)}</span>${sevBadge(a.severity)}
            <span class="mono muted">${esc(a.status || '')}</span></div>
          <div class="desc">${esc(a.summary || a.description || '-')}</div>
          <div class="tl-src">instance: ${esc(a.instance || '-')} · ${fmtTimeTip(a.starts_at)}</div>
        </div>`).join('') || '<div class="muted">暂无告警</div>'}
    </div>`;
}

function closeIncidentDrawer() {
  $('incidentDrawer').classList.remove('open');
  $('drawerOverlay').classList.remove('open');
  document.body.style.overflow = '';
  state.incidentId = null;
  renderIncidentTable();
  syncIncidentHash();
}

async function ackIncident(id) { await jpost(`/incidents/${id}/ack`); toast('已确认'); await refreshAll(); await openIncident(id, false); }
async function resolveIncident(id) { await jpost(`/incidents/${id}/resolve`); toast('已标记解决'); await refreshAll(); await openIncident(id, false); }

function openResolveModal(id) {
  state.resolveIncidentId = id;
  state.resolveVerdict = 'true_positive';
  document.querySelectorAll('#resolveVerdict .seg-item').forEach((el) => el.classList.toggle('active', el.dataset.verdict === 'true_positive'));
  $('resolveReason').value = '';
  $('resolveComment').value = '';
  $('resolveModal').classList.add('show');
}
function closeResolveModal() { $('resolveModal').classList.remove('show'); state.resolveIncidentId = null; }
function setResolveVerdict(v) {
  state.resolveVerdict = v;
  document.querySelectorAll('#resolveVerdict .seg-item').forEach((el) => el.classList.toggle('active', el.dataset.verdict === v));
}
async function submitResolve() {
  const id = state.resolveIncidentId;
  if (!id) return;
  try {
    await jjson(`/incidents/${id}/feedback`, 'POST', {
      verdict: state.resolveVerdict,
      reason: state.resolveVerdict === 'false_positive' ? $('resolveReason').value : '',
      comment: $('resolveComment').value.trim(),
    });
    await jpost(`/incidents/${id}/resolve`);
    closeResolveModal();
    toast('已解决，并记录告警质量反馈');
    await refreshAll();
    await openIncident(id, false);
  } catch (e) { toast('提交失败: ' + e.message, true); }
}
async function collectEvidence(id) {
  try { const r = await jpost(`/incidents/${id}/collect`); toast(`采集到 ${r.added} 条证据`); await openIncident(id, false); }
  catch (e) { toast('采集失败: ' + e.message, true); }
}
async function analyzeIncident(id) {
  try {
    const r = await jpost(`/incidents/${id}/analyze`);
    toast(r.fallback ? 'LLM 降级：' + r.reason : 'LLM 分析完成');
    await refreshAll(); await openIncident(id, false);
  } catch (e) { toast('分析失败: ' + e.message, true); }
}
async function rescoreIncident(id) {
  try { await jpost(`/incidents/${id}/rescore`); toast('已按规则重算根因'); await refreshAll(); await openIncident(id, false); }
  catch (e) { toast('重算失败: ' + e.message, true); }
}
async function notifyIncident(id) {
  try {
    const r = await jpost(`/incidents/${id}/notify`);
    toast(r.sent ? `通知已推送（${r.provider}）` : '未发送：' + (r.reason || '渠道未配置'), !r.sent);
    await openIncident(id, false);
  } catch (e) { toast('推送失败: ' + e.message, true); }
}

async function seedDemo() {
  try {
    await jpost('/demo/seed');
    toast('Demo 数据已加载');
    await refreshAll();
    if (state.view === 'incidents' && state.incidents[0]) openIncident(state.incidents[0].id);
  } catch (e) { toast('加载失败: ' + e.message, true); }
}

async function genFaultReport(id) {
  try {
    toast('生成故障报告中...');
    const r = await jjson('/ai/reports', 'POST', { type: 'incident_fault', target_id: String(id) });
    state.lastFaultReport = r;
    toast(r.fallback ? '已生成（模板降级：' + (r.structured ? 'LLM 未启用/失败' : '') + '）' : `已生成（LLM ${r.model}，${r.duration_ms}ms）`);
    await refreshAll();
    await openIncident(id, false);
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

async function loadFaultReport(reportId) {
  try {
    const r = await jget('/ai/reports/' + reportId);
    state.lastFaultReport = r;
    if ($('fault_report_md')) $('fault_report_md').textContent = r.content_md;
    toast('已加载报告 #' + reportId);
  } catch (e) { toast('加载失败: ' + e.message, true); }
}

async function downloadFaultReport(reportId) {
  try {
    const r = state.lastFaultReport && state.lastFaultReport.id === reportId
      ? state.lastFaultReport : await jget('/ai/reports/' + reportId);
    const blob = new Blob([r.content_md || ''], { type: 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `fault-report-${reportId}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) { toast('下载失败: ' + e.message, true); }
}

/* ---------------- 资产中心 ---------------- */
function metricBars(m) {
  const keys = Object.keys(m || {});
  if (!keys.length) return '<div class="muted" style="font-size:11px">暂无指标</div>';
  return keys.slice(0, 4).map((k) => {
    const v = Number(m[k] || 0);
    const hi = ['cpu', 'mem', 'disk', 'usage', 'bandwidth'].includes(k) && v >= 88;
    const unit = k === 'latency' ? 'ms' : k === 'packets' ? 'kpps' : k === 'requests' ? 'qps' : '%';
    return `<div class="mbar"><span>${esc(k)}</span><div class="track"><i class="fill ${hi ? 'hi' : ''}" style="width:${Math.max(2, Math.min(100, v))}%"></i></div><span class="val">${v}${unit}</span></div>`;
  }).join('');
}

async function loadAssets() {
  try {
    const [d, al] = await Promise.all([jget('/assets/dashboard'), jget('/asset-alerts')]);
    state.assetAlerts = al;
    state.assetGroups = (d.groups || []).map((g) => ({ key: g.key, label: g.label, count: g.count }));
    state.assets = (d.groups || []).flatMap((g) => (g.assets || []).map((a) => ({ ...a, group_label: g.label })));
    state.assetDash = d;

    $('a_total').textContent = d.stats.total;
    $('a_crit').textContent = d.alertSummary.critical;
    $('a_warn').textContent = d.alertSummary.warning;
    $('a_ok').textContent = d.alertSummary.ok;
    $('a_scan').textContent = d.scan.lastScanTime ? fmtTime(new Date(d.scan.lastScanTime).toISOString()) : '-';
    $('a_scan_sub').textContent = `${d.scan.scannerCount} 扫描器 · ${d.scan.regionCount} region` + (d.scan.lastJobStatus ? ` · ${d.scan.lastJobStatus}` : '');
    $('navAssets').textContent = d.stats.total;

    renderAssetSeg();
    renderAssets();
    renderAssetAlerts();
  } catch (e) {
    showError($('asset_list'), e, '资产加载失败');
  }
}

function renderAssetSeg() {
  const groups = [{ key: '', label: '全部', count: state.assets.length }, ...state.assetGroups];
  $('assetSeg').innerHTML = groups.map((g) =>
    `<div class="seg-item ${state.assetGroup === g.key ? 'active' : ''}" onclick="setAssetGroup('${esc(g.key)}')">${esc(g.label)}<b>${g.count}</b></div>`).join('');
}

function setAssetGroup(key) { state.assetGroup = persistFilter('assetGroup', key); renderAssetSeg(); renderAssets(); }

function renderAssets() {
  const g = state.assetGroup;
  const q = ($('aq').value || '').toLowerCase().trim();
  const list = state.assets.filter((a) => (!g || a.group_name === g) &&
    (!q || [a.id, a.name, a.service, a.region].join(' ').toLowerCase().includes(q)));
  $('asset_meta').textContent = `共 ${list.length} 个资产`;
  if (!list.length) {
    $('asset_list').innerHTML = '<div class="empty"><div class="big">无匹配资产</div><div class="hint">点击右上角「重新扫描」执行资产纳管。</div></div>';
    return;
  }
  const byGroup = {};
  list.forEach((a) => { (byGroup[a.group_label] = byGroup[a.group_label] || []).push(a); });
  $('asset_list').innerHTML = Object.keys(byGroup).map((label) =>
    `<div class="group-label">${esc(label)} · ${byGroup[label].length}</div><div class="asset-grid">` +
    byGroup[label].map((a) => `
      <div class="acard" onclick="openAsset('${esc(a.id)}')">
        <h4>${esc(a.name)}</h4>
        <div class="sub">${esc(a.service)} · ${esc(a.region)} · ${a.status === 'Running' ? '<span class="badge badge-resolved">RUNNING</span>' : '<span class="badge badge-warning">' + esc(a.status.toUpperCase()) + '</span>'}</div>
        ${metricBars(a.metrics)}
      </div>`).join('') + '</div>').join('');
}

function renderAssetAlerts() {
  $('aa_meta').textContent = `活跃 ${state.assetAlerts.length} 条`;
  $('aa_rows').innerHTML = state.assetAlerts.length
    ? state.assetAlerts.slice(0, 50).map((x) => `
      <tr>
        <td class="mono muted nowrap">${fmtTimeTip(x.triggered_at)}</td>
        <td class="mono">${esc(x.asset_id)}</td>
        <td>${esc(x.asset_service)}</td>
        <td>${sevBadge(x.severity)}</td>
        <td class="mono">${esc(x.metric)}</td>
        <td class="mono">${x.value} / ${x.threshold}</td>
        <td>${x.incident_id ? `<button class="btn btn-sm" onclick="gotoIncident(${x.incident_id})">#${x.incident_id}</button>` : '-'}</td>
      </tr>`).join('')
    : '<tr><td colspan="7"><div class="empty"><div class="big">暂无活跃资产告警</div></div></td></tr>';
}

function gotoIncident(id) { switchView('incidents'); openIncident(id); }

async function openAsset(id) {
  $('assetModal').classList.add('show');
  $('am_title').textContent = id;
  $('am_body').innerHTML = '<div class="empty"><div class="big">加载中...</div></div>';
  try {
    const a = await jget('/assets/' + encodeURIComponent(id));
    $('am_title').textContent = `${a.name}（${a.service}）`;
    const ms = Object.entries(a.metrics || {})
      .map(([k, v]) => `<div class="kv"><span>${esc(k)}</span><span class="mono">${v}</span></div>`).join('') || '<div class="muted">暂无指标</div>';
    const al = (a.alerts || []).map((x) =>
      `<div class="kv"><span>${sevBadge(x.severity)} <span class="mono">${esc(x.metric)}</span></span><span class="mono">${x.value}/${x.threshold} · ${fmtTimeTip(x.triggered_at)}${x.resolved_at ? ' · 已恢复' : ''}</span></div>`
    ).join('') || '<div class="muted">暂无告警</div>';
    $('am_body').innerHTML = `
      <div class="kv"><span>ID</span><span class="mono">${esc(a.id)}</span></div>
      <div class="kv"><span>分组 / 区域</span><span>${esc(a.group_label || a.group_name)} · ${esc(a.region)}</span></div>
      <div class="kv"><span>状态 / 规格</span><span>${esc(a.status)} · ${esc(a.spec || '-')}</span></div>
      <div class="kv"><span>CMS 命名空间</span><span class="mono">${esc(a.cms_namespace || '-')} / ${esc(a.cms_dimension_key || '-')}</span></div>
      <div class="drawer-section"><h4>最新指标</h4>${ms}</div>
      <div class="drawer-section"><h4>历史告警</h4>${al}</div>
      <div class="modal-foot" style="justify-content:flex-start">
        <button class="btn btn-primary" onclick="genPlanForAsset('${esc(a.id)}')">为该资产生成处置计划</button>
      </div>`;
  } catch (e) { $('am_body').textContent = '加载失败: ' + e.message; }
}
function closeAssetModal() { $('assetModal').classList.remove('show'); }

async function startAssetScan() {
  try {
    toast('资产扫描中...');
    const r = await jpost('/assets/scan/start');
    await loadAssets();
    toast(`扫描完成：${r.total} 资产，新增告警 ${r.alerts_created}，恢复 ${r.alerts_resolved}`);
  } catch (e) { toast('扫描失败: ' + e.message, true); }
}

async function genAssetReport() {
  try {
    const r = await jjson('/ai/reports', 'POST', { type: 'asset_health', params: {} });
    if (state.view === 'reports') {
      await loadReports();
      await openReport(r.id);
    } else {
      $('asset_report_panel').style.display = 'block';
      $('asset_report').textContent = r.content_md || '';
      $('asset_report_meta').textContent = `报告 #${r.id} · 分析资产 ${(r.structured && r.structured.scope && r.structured.scope.assets) || '-'} 个 · `
        + (r.fallback ? '模板降级（LLM 未启用/失败）' : `LLM ${r.model}`) + ` · ${r.duration_ms}ms`;
    }
    toast('巡检报告已生成');
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

/* ---------------- 资产拓扑 ---------------- */
const GRAPH_GROUPS = ['network', 'app-tier', 'k8s-cluster', 'data-tier', 'infra-edge'];
const GRAPH_LABELS = { network: '网络层', 'app-tier': '业务应用', 'k8s-cluster': 'K8s 集群', 'data-tier': '数据服务', 'infra-edge': '基础设施' };
const GRAPH_COLORS = { 'data-tier': '#58a6ff', 'k8s-cluster': '#3fb950', 'app-tier': '#e8703a', network: '#b48cf0', 'infra-edge': '#f0883e' };
const GRAPH_PER = 8;

async function loadGraph() {
  try {
    const g = await jget('/asset-graph');
    const present = GRAPH_GROUPS.filter((k) => g.nodes.some((n) => n.group === k));
    const groups = present.length ? present : GRAPH_GROUPS;
    const byGroup = {};
    g.nodes.forEach((n) => { (byGroup[n.group] = byGroup[n.group] || []).push(n); });
    groups.forEach((k) => { byGroup[k] = byGroup[k] || []; });

    // 宽度自适应容器（不再固定 1220 导致横向溢出）
    const wrapEl = $('graph_wrap');
    const wrapW = (wrapEl && wrapEl.clientWidth ? wrapEl.clientWidth : 1180) - 2;
    const width = Math.max(860, wrapW);
    const padTop = 56, gapY = 62, nodeH = 44;
    const colW = width / Math.max(groups.length, 1);
    const nodeW = Math.max(112, Math.min(200, colW - 26));
    const labelMax = Math.max(8, Math.floor((nodeW - 30) / 7));
    const pos = {};
    let maxRows = 1;
    groups.forEach((k, ci) => {
      const nodes = byGroup[k].slice(0, GRAPH_PER);
      maxRows = Math.max(maxRows, nodes.length);
      const x = ci * colW + (colW - nodeW) / 2;
      nodes.forEach((n, ri) => { pos[n.id] = { x, y: padTop + ri * gapY, n, group: k }; });
    });
    const height = padTop + maxRows * gapY + 26;

    const defs = `<defs>
      ${groups.map((k) => `<marker id="arr-${k}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="${GRAPH_COLORS[k] || '#8b949e'}"/></marker>`).join('')}
      <filter id="gGlow" x="-60%" y="-60%" width="220%" height="220%">
        <feGaussianBlur stdDeviation="2.4" result="blur"/>
        <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
      </filter>
    </defs>`;

    const panels = groups.map((k, ci) => {
      const color = GRAPH_COLORS[k] || '#8b949e';
      const x = ci * colW;
      return `<g>
        <rect x="${x + 6}" y="8" width="${colW - 12}" height="${height - 16}" rx="10" fill="${color}0d" stroke="${color}33"/>
        <text class="g-head" x="${x + colW / 2}" y="34" text-anchor="middle" fill="${color}">${esc(GRAPH_LABELS[k] || k)} (${byGroup[k].length})</text>
      </g>`;
    }).join('');

    const edges = g.edges.filter((e) => pos[e.source] && pos[e.target]);
    const linesHtml = edges.map((e, idx) => {
      const sPos = pos[e.source], tPos = pos[e.target];
      const color = GRAPH_COLORS[sPos.group] || '#8b949e';
      const x1 = sPos.x + nodeW, y1 = sPos.y + nodeH / 2;
      const x2 = tPos.x, y2 = tPos.y + nodeH / 2;
      const cx = (x1 + x2) / 2;
      const d = `M${x1},${y1} C${cx},${y1} ${cx},${y2} ${x2},${y2}`;
      const dur = (2.2 + (idx % 5) * 0.25).toFixed(2);
      return `<g>
        <path class="g-edge-base" d="${d}" stroke="${color}33"/>
        <path class="g-edge-flow" d="${d}" stroke="${color}" stroke-dasharray="10 10" marker-end="url(#arr-${sPos.group})" style="animation-delay:-${(idx * 0.11).toFixed(2)}s"><title>${esc(e.source)} → ${esc(e.target)}${e.relation ? ' · ' + esc(e.relation) : ''}</title></path>
        <circle class="g-flow-dot" r="3" fill="${color}" filter="url(#gGlow)"><animateMotion dur="${dur}s" repeatCount="indefinite" path="${d}"/></circle>
      </g>`;
    }).join('');

    const boxes = Object.values(pos).map((p) => {
      const color = GRAPH_COLORS[p.group] || '#8b949e';
      const down = p.n.status !== 'Running';
      const stroke = down ? '#5a6677' : color;
      const dotFill = down ? '#8b949e' : '#3fb950';
      const pulse = down ? '' : `<animate attributeName="opacity" values="1;0.35;1" dur="${(1.8 + (p.n.id.length % 4) * 0.3).toFixed(1)}s" repeatCount="indefinite"/>`;
      return `<g class="g-node ${down ? 'bad' : ''}" onclick="openAsset('${esc(p.n.id)}')" style="cursor:pointer">
        <title>${esc(p.n.label || p.n.id)} · ${esc(p.n.service)} · ${esc(p.n.status)}</title>
        <rect x="${p.x}" y="${p.y}" width="${nodeW}" height="${nodeH}" rx="8" fill="#111821" stroke="${stroke}" stroke-opacity="${down ? 0.7 : 0.9}"/>
        <circle cx="${p.x + 14}" cy="${p.y + 15}" r="4" fill="${dotFill}">${pulse}</circle>
        <text class="g-node-label" x="${p.x + 24}" y="${p.y + 19}">${esc(String(p.n.label || p.n.id).slice(0, labelMax))}</text>
        <text class="g-node-sub" x="${p.x + 14}" y="${p.y + 35}">${esc(p.n.service)}</text>
      </g>`;
    }).join('');

    $('graph_wrap').innerHTML = `<svg viewBox="0 0 ${width} ${height}" style="width:100%;height:auto;display:block" preserveAspectRatio="xMinYMin meet" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="资产拓扑图">${defs}${panels}${linesHtml}${boxes}</svg>`;
    const truncated = Object.keys(pos).length < g.nodes.length;
    $('graph_meta').textContent = `节点 ${g.nodes.length} · 边 ${g.edges.length}（动态流向）` + (truncated ? ` · 每层最多展示 ${GRAPH_PER} 个` : '');
    if ($('graph_group_legend')) {
      $('graph_group_legend').innerHTML = GRAPH_GROUPS.map((k) => `<span><i class="legend-dot" style="background:${GRAPH_COLORS[k]}33;border-color:${GRAPH_COLORS[k]}"></i>${esc(GRAPH_LABELS[k])}</span>`).join('');
    }
  } catch (e) {
    showError($('graph_wrap'), e, '拓扑加载失败');
  }
}

/* ---------------- Runbook ---------------- */
function stepCount(s) { return (s || '').split(/\n/).filter((x) => x.trim()).length; }

async function loadRunbooks() {
  try {
    state.runbooks = await jget('/runbooks');
    const _nrb = $('navRunbooks'); if (_nrb) _nrb.textContent = state.runbooks.length;
    const _kbc = $('kb_rb_count'); if (_kbc) _kbc.textContent = state.runbooks.length ? '(' + state.runbooks.length + ')' : '';
    $('rb_meta').textContent = `共 ${state.runbooks.length} 条`;
    $('rb_rows').innerHTML = state.runbooks.length
      ? state.runbooks.map((rb) => `
        <tr class="clickable" onclick="previewRunbook(${rb.id})">
          <td class="mono muted">${rb.id}</td>
          <td class="cell-main">${esc(rb.name)}</td>
          <td><span class="tag">${esc(rb.service)}</span></td>
          <td class="muted">${esc(rb.symptom)}</td>
          <td class="muted">${stepCount(rb.steps_md)} 步</td>
          <td class="nowrap">
            <button class="btn btn-sm" onclick="event.stopPropagation();showRunbookModal(${rb.id})">编辑</button>
            <button class="btn btn-sm btn-danger" onclick="event.stopPropagation();deleteRunbook(${rb.id})">删除</button>
          </td>
        </tr>`).join('')
      : `<tr><td colspan="6"><div class="empty"><div class="big">暂无 Runbook</div><div class="hint">点击右上角「新建 Runbook」，或加载 Demo 数据。</div></div></td></tr>`;
  } catch (e) { toast('Runbook 加载失败: ' + e.message, true); }
}

async function previewRunbook(id) {
  const rb = state.runbooks.find((x) => x.id === id);
  $('rb_preview').textContent = rb ? rb.steps_md : '选择一行查看步骤';
  const box = $('rb_versions');
  if (!box) return;
  box.innerHTML = '<div class="muted">版本加载中...</div>';
  try {
    const d = await jget('/runbooks/' + id + '/versions?limit=10');
    const items = d.items || [];
    box.innerHTML = items.length ? items.map(v => `
      <div class="change-card" style="margin-top:8px">
        <div class="top"><span class="name">v${v.version} · ${esc(v.action)}</span><span class="muted" style="font-size:12px">${esc(v.actor||'-')} · ${fmtTime(v.created_at||'')}</span></div>
        <div class="muted" style="font-size:12px;margin:4px 0">${esc(v.reason||'')}${v.ticket?' · '+esc(v.ticket):''}</div>
        <div class="drawer-actions"><button class="btn btn-sm" onclick="rollbackRunbook(${id}, ${v.version})">回滚到此版本</button></div>
      </div>`).join('') : '<div class="muted">暂无版本记录</div>';
  } catch (e) { box.innerHTML = '<div class="muted">版本加载失败：' + esc(e.message||String(e)) + '</div>'; }
}

async function rollbackRunbook(id, version) {
  const reason = prompt('回滚原因（可选）', '误修改回滚') || '';
  const ticket = prompt('工单/变更单（可选）', '') || '';
  try {
    await jjson('/runbooks/' + id + '/rollback', 'POST', {version, reason, ticket});
    toast('Runbook 已回滚到 v' + version);
    await loadRunbooks();
    await previewRunbook(id);
  } catch (e) { toast('回滚失败: ' + (e.message||e), true); }
}

function showRunbookModal(id) {
  state.editingRunbookId = id || null;
  const rb = id ? state.runbooks.find((x) => x.id === id) : null;
  $('rb_modal_title').textContent = rb ? '编辑 Runbook' : '新建 Runbook';
  $('rb_name').value = rb ? rb.name : '';
  $('rb_service').value = rb ? rb.service : '*';
  $('rb_symptom').value = rb ? rb.symptom : '';
  $('rb_steps').value = rb ? rb.steps_md : '';
  $('runbookModal').classList.add('show');
  $('rb_name').focus();
}

function closeRunbookModal() {
  $('runbookModal').classList.remove('show');
  state.editingRunbookId = null;
}

async function saveRunbook() {
  const payload = {
    name: $('rb_name').value.trim(),
    service: $('rb_service').value.trim() || '*',
    symptom: $('rb_symptom').value.trim(),
    steps_md: $('rb_steps').value.trim(),
  };
  if (!payload.name) { toast('请填写名称', true); return; }
  const editing = state.editingRunbookId;
  try {
    await jjson('/runbooks' + (editing ? '/' + editing : ''), editing ? 'PUT' : 'POST', payload);
    closeRunbookModal();
    await loadRunbooks();
    toast(editing ? '已更新' : '已创建');
  } catch (e) { toast('保存失败: ' + e.message, true); }
}

async function deleteRunbook(id) {
  const ok = await openPrompt({ title: '删除 Runbook', message: `确认删除 Runbook #${id}？删除后不可恢复。`, confirmText: '删除', danger: true });
  if (!ok) return;
  try { await req('/runbooks/' + id, { method: 'DELETE' }); await loadRunbooks(); toast('已删除'); }
  catch (e) { toast('删除失败: ' + e.message, true); }
}

/* ---------------- 设置 / 接入 / 通知 / 审计 ---------------- */
function renderIntegrations(secretOn = false) {
  $('webhook_url').textContent = location.origin + '/api/webhook/alertmanager';
  const hdr = secretOn
    ? "        http_config:\n          authorization:\n            type: Bearer\n            credentials: '<你的 WEBHOOK_SECRET>'\n"
    : '';
  $('am_yaml').textContent = `receivers:\n  - name: 'aiops-artisan'\n    webhook_configs:\n      - url: '${location.origin}/api/webhook/alertmanager'\n${hdr}        send_resolved: true\n\nroute:\n  receiver: 'aiops-artisan'`;
}

let _auditLimit = 50;
function loadAuditMore(reset) {
  if (reset === true) _auditLimit = 50;
  else _auditLimit += 50;
  loadSettings().catch((e) => toast('加载失败: ' + e.message, true));
}
async function loadAudit() { return loadSettings(); }

function _jsonText(v) {
  if (v === null || v === undefined || v === '') return '';
  try { return typeof v === 'string' ? v : JSON.stringify(v, null, 2); } catch { return String(v); }
}
function _jsonBlock(v) {
  const text = _jsonText(v);
  return text === '' ? '<div class="muted">-</div>' : `<pre class="code" style="max-height:260px;overflow:auto">${esc(text)}</pre>`;
}

function _simpleDiff(before, after) {
  const b = (before || '').split('\n');
  const a = (after || '').split('\n');
  if (!before && !after) return '<div class="muted">-</div>';
  const out = [];
  const max = Math.max(b.length, a.length);
  // simple line-by-line diff (not LCS) - good enough for config snapshots
  let i=0,j=0;
  while (i < b.length || j < a.length) {
    const bl = i < b.length ? b[i] : null;
    const al = j < a.length ? a[j] : null;
    if (bl === al) { out.push('  ' + (bl ?? '')); i++; j++; }
    else {
      // lookahead for small alignments
      const aNext = a.indexOf(bl, j);
      const bNext = b.indexOf(al, i);
      if (bl !== null && (aNext === -1 || (bNext !== -1 && bNext < aNext))) { out.push('- ' + bl); i++; }
      else if (al !== null) { out.push('+ ' + al); j++; }
      else { i++; j++; }
    }
    if (out.length > 400) { out.push('... (truncated)'); break; }
  }
  const html = out.map(line => {
    const cls = line.startsWith('+ ') ? ' style="color:#3fb950"' : line.startsWith('- ') ? ' style="color:#f85149"' : '';
    return `<div${cls}>${esc(line)}</div>`;
  }).join('');
  return `<pre class="code" style="max-height:260px;overflow:auto;white-space:pre-wrap">${html}</pre>`;
}

function openAuditDetail(i) {
  const a = (window._auditLogs || [])[i];
  if (!a) return;
  $('audit_modal_title').textContent = `审计详情 #${a.id} · ${a.action || ''}`;
  const meta = [
    ['时间', fmtTime(a.created_at||'')],
    ['动作', a.action||'-'],
    ['对象', a.target||'-'],
    ['执行者', (a.actor||'-') + (a.role?` (${a.role})`:'')],
    ['结果', a.result||'-'],
    ['来源IP', a.source_ip||'-'],
    ['Request-Id', a.request_id||'-'],
    ['详情', a.detail||'-'],
  ];
  $('audit_modal_body').innerHTML = `
    <div class="kv-grid" style="margin-bottom:12px">${meta.map(([k,v])=>`<div class="kv"><span class="k">${esc(k)}</span><span class="v mono" style="word-break:break-all">${esc(String(v))}</span></div>`).join('')}</div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div><div class="meta" style="margin-bottom:6px">before</div>${_jsonBlock(a.before)}</div>
      <div><div class="meta" style="margin-bottom:6px">after</div>${_jsonBlock(a.after)}</div>
    </div>`;
  $('auditModal').classList.add('show');
}
function closeAuditModal() { $('auditModal').classList.remove('show'); }

function saveApiToken() {
  const v = ($('api_token_input').value || '').trim();
  if (v) localStorage.setItem('aiops_token', v); else localStorage.removeItem('aiops_token');
  toast(v ? 'Token 已保存到本浏览器' : '已清除本地 Token');
}

async function loadSettings() {
  const _role = state.session && state.session.role;
  if (_role === 'viewer') {
    const ps = state.publicSettings || {};
    const dm = ps.data_mode === 'demo' ? 'DEMO 数据' : String(ps.data_mode || '-');
    $('engine_body').innerHTML = `
      <div style="max-width:560px">
        <div class="kv"><span>当前角色</span><span class="mono">viewer（只读）</span></div>
        <div class="kv"><span>数据模式</span><span>${esc(dm)}</span></div>
        <div class="kv"><span>登录认证</span><span>${ps.auth_enabled === false ? '未开启' : '已开启（会话 / 服务令牌）'}</span></div>
      </div>
      <div class="muted" style="margin-top:12px;font-size:12.5px">访问统计、引擎详细状态、接入配置、通知渠道与操作审计需 operator / admin 角色；当前角色仅可查询业务数据与发起只读类操作。</div>`;
    switchSettingsTab('engine');
    return;
  }
  try {
    const s = await jget('/settings');
    state.settings = s;
    renderIntegrations(!!s.webhook_secret_configured);
    if ($('api_token_input')) $('api_token_input').value = localStorage.getItem('aiops_token') || '';
    if ($('ret_days') && s.retention_days) $('ret_days').value = s.retention_days;
    if ($('webhook_secret_hint')) {
      $('webhook_secret_hint').innerHTML = s.webhook_secret_configured
        ? '已启用：请求需带 <span class="mono">X-Webhook-Token</span> 头'
        : '未启用（.env 设置 WEBHOOK_SECRET 后开启校验）';
    }
    const c = s.collectors;
    const l = s.llm;
    const r = s.rules;
    const yes = '<span class="badge badge-resolved">已启用</span>';
    const no = '<span class="badge badge-muted">未启用</span>';

    $('engine_body').innerHTML = `
      <div class="kv"><span>规则引擎</span><span>${r.count} 条规则 · <span class="mono">${esc(r.file.split('/').pop())}</span></span></div>
      <div class="kv"><span>证据采集器</span><span>Prometheus ${c.prometheus ? yes : no}　Loki ${c.loki ? yes : no}　K8s ${c.kubernetes ? yes : no}　Zabbix ${c.zabbix ? yes : no}　Demo ${c.demo ? yes : no}</span></div>
      <div class="kv"><span>LLM Adapter</span><span>${l.enabled ? '已启用 · ' + esc(l.provider) + ' / ' + esc(l.model) : '未启用（规则降级）'}</span></div>
      <div class="kv"><span>通知渠道</span><span>${s.notify.configured ? '已启用 · ' + esc(s.notify.provider) + (s.notify.signed ? ' · 已加签' : '') + ' · 最低级别 ' + esc(s.notify.min_severity) : '未启用（在 .env 配置 NOTIFY_* 后生效）'}</span></div>
      <div class="kv"><span>鉴权</span><span>${s.auth_enabled ? '已启用 X-API-Token' : '关闭'}</span></div>
      <div class="kv"><span>聚合时间窗</span><span>${s.incident_window_minutes} 分钟</span></div>
      <div class="drawer-section"><h4>规则清单</h4>
        <pre class="code">${r.rules.map((x) => `- ${x.id}: ${x.root_cause} (${x.confidence}%)`).join('\n')}</pre>
      </div>`;

    $('notify_body').innerHTML = `
      <div class="kv"><span>渠道开关</span><span>${s.notify.enabled ? yes : no}</span></div>
      <div class="kv"><span>渠道类型</span><span class="mono">${esc(s.notify.provider)}</span></div>
      <div class="kv"><span>Webhook 配置</span><span>${s.notify.configured ? '<span class="badge badge-resolved">已配置</span>' : '<span class="badge badge-muted">未配置</span>'}</span></div>
      <div class="kv"><span>加签</span><span>${s.notify.signed ? '已开启 HMAC 加签' : '未开启'}</span></div>
      <div class="kv"><span>最低推送级别</span><span class="mono">${esc(s.notify.min_severity)}</span></div>
      <div class="drawer-section">
        <h4>环境变量示例</h4>
        <pre class="code">NOTIFY_ENABLED=true
NOTIFY_PROVIDER=feishu          # feishu | dingtalk | slack | webhook
NOTIFY_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/&lt;token&gt;
NOTIFY_SECRET=                  # 机器人开启加签时填写
NOTIFY_MIN_SEVERITY=critical</pre>
      </div>
      <div class="drawer-section">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
          <h4 style="margin:0">通知渠道（多渠道 + 路由）</h4>
          <div class="panel-actions">
            <button class="btn btn-sm" onclick="loadNotifyChannels()">刷新</button>
            <button class="btn btn-sm btn-primary" onclick="openChannelModal()">新增渠道</button>
          </div>
        </div>
        <div class="meta" id="channels_meta" style="margin-bottom:10px">-</div>
        <div id="notify_channels"><div class="empty"><div class="big">加载中...</div></div></div>
      </div>
`;

    const _role2 = state.session && state.session.role;
    const _canAudit = !_role2 || _role2 === 'admin';
    const aAct = $('audit_action') ? $('audit_action').value.trim() : '';
    const aActor = $('audit_actor') ? $('audit_actor').value.trim() : '';
    const aRes = $('audit_result') ? $('audit_result').value : '';
    const aq = '/audit?limit=' + _auditLimit + (aAct?('&action='+encodeURIComponent(aAct)):'') + (aActor?('&actor='+encodeURIComponent(aActor)):'') + (aRes?('&result='+encodeURIComponent(aRes)):'');
    const logsDoc = _canAudit ? await reqPage(aq) : { data: [], total: 0 };
    const logs = logsDoc.data;
    $('audit_meta').textContent = !_canAudit ? '需要 admin 角色查看操作审计' : (logs.length < logsDoc.total ? `已显示 ${logs.length} / 共 ${logsDoc.total} 条` : `共 ${logs.length} 条`);
    window._auditLogs = logs;
    $('audit_rows').innerHTML = logs.length
      ? logs.map((a, i) => `
        <tr class="clickable" onclick="openAuditDetail(${i})">
          <td class="mono muted nowrap">${fmtTimeTip(a.created_at)}</td>
          <td class="mono">${esc(a.action)}</td>
          <td>${esc(a.target || '-')}</td>
          <td>${esc(a.actor)}${a.role ? ` <span class="muted">(${esc(a.role)})</span>` : ''}</td>
          <td><span class="badge ${a.result==='ok'?'badge-resolved':'badge-critical'}">${esc(a.result||'ok')}</span></td>
          <td class="muted">${esc(a.source_ip || '-')}</td>
          <td class="muted">${esc((a.detail || '').slice(0,80))}</td>
        </tr>`).join('')
      : '<tr><td colspan="7"><div class="empty"><div class="big">暂无审计记录</div></div></td></tr>';
    renderMore('audit_more', logs.length, logsDoc.total, 'loadAuditMore()');
    loadInboundStats().catch(() => {});
    loadNotifyChannels().catch(() => {});
  } catch (e) {
    const readonly = String(e.message || '').includes('403');
    $('engine_body').innerHTML = readonly
      ? '<div class="empty"><div class="big">只读模式</div><div class="hint">当前角色（viewer）仅可查看业务数据；引擎状态 / 接入配置 / 通知渠道 / 审计需 operator 及以上角色。</div></div>'
      : `<div class="empty"><div class="big">设置加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

/* ---------------- AI 报告历史（报告中心） ---------------- */
let _reportLimit = 50;
async function loadReports(opts = {}) {
  try {
    _reportLimit = opts.more ? _reportLimit + 50 : 50;
    const type = $('rep_type') ? $('rep_type').value : '';
    const { data: list, total } = await reqPage('/ai/reports?limit=' + _reportLimit + (type ? `&type=${encodeURIComponent(type)}` : ''));
    $('report_rows').innerHTML = list.length ? list.map((r) => `
      <tr class="clickable" onclick="openReport(${r.id})">
        <td class="mono muted">#${r.id}</td>
        <td><span class="badge ${r.type === 'incident_fault' ? 'badge-critical' : 'badge-info'}">${r.type === 'incident_fault' ? '故障复盘' : '资产巡检'}</span></td>
        <td class="cell-main">${esc(r.title)}</td>
        <td class="mono muted">${esc(r.target_id || '-')}</td>
        <td>${r.fallback ? '<span class="badge badge-muted">模板降级</span>' : `<span class="badge badge-resolved">AI</span> <span class="muted mono">${esc(r.model)}</span>`}</td>
        <td class="mono muted nowrap">${fmtTimeTip(r.created_at)}</td>
        <td class="nowrap">
          <button class="btn btn-sm" onclick="event.stopPropagation();openReport(${r.id})">查看</button>
          <button class="btn btn-sm btn-danger" onclick="event.stopPropagation();deleteReport(${r.id})">删除</button>
        </td>
      </tr>`).join('')
      : '<tr><td colspan="7"><div class="empty"><div class="big">暂无报告</div><div class="hint">在事件抽屉生成故障报告，或在资产中心生成巡检报告。</div></div></td></tr>';
    renderMore('rep_more', list.length, total, 'loadReportsMore()');
  } catch (e) {
    $('report_rows').innerHTML = `<tr><td colspan="7"><div class="empty"><div class="big">加载失败</div><div class="hint">${esc(e.message)}</div></div></td></tr>`;
  }
}
function switchReportTab(name) {
  document.querySelectorAll('#reportTabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('#view-reports .tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'rtab-' + name));
}
function loadReportsMore() { loadReports({ more: true }); }

async function openReport(id) {
  if (state.view === 'reports') setHash('reports', id);
  try {
    const r = await jget('/ai/reports/' + id);
    const v = $('report_view');
    v.style.display = 'block';
    v.innerHTML = `
      <div class="panel-head" style="padding:12px 16px;border-bottom:1px solid var(--line)">
        <div><h3>${esc(r.title)}</h3>
          <div class="meta">#${r.id} · ${r.type === 'incident_fault' ? '故障复盘' : '资产巡检'} · ${r.fallback ? '模板降级' : 'LLM ' + esc(r.model)} · ${r.duration_ms}ms · ${fmtTimeTip(r.created_at)}</div>
        </div>
        <div class="panel-actions">
          <button class="btn btn-sm" onclick="copyReportText(${r.id})">复制 Markdown</button>
          <button class="btn btn-sm" onclick="downloadReportById(${r.id})">下载 .md</button>
        </div>
      </div>
      <div class="panel-body"><pre class="code" style="max-height:460px">${esc(r.content_md || '')}</pre></div>`;
    window._lastReportText = r.content_md || '';
    v.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) { toast('加载失败: ' + e.message, true); }
}

/* ---------------- 多监控源接入状态 ---------------- */
const INBOUND_SOURCES = [
  {
    key: 'alertmanager',
    label: 'Alertmanager / Prometheus 系',
    hint: 'Prometheus / Thanos / Mimir / VictoriaMetrics 原生支持；也可用通用入口接收同构 payload',
    sample: {
      receiver: 'aiops-artisan', status: 'firing',
      alerts: [{
        status: 'firing',
        labels: { alertname: 'HighMemoryUsage', severity: 'critical', service: 'checkout-api', cluster: 'prod-k8s', namespace: 'prod', instance: '10.0.0.12:9100' },
        annotations: { summary: '内存使用率 > 90%', description: 'node memory pressure' },
        startsAt: '2026-12-24T01:00:00Z',
      }],
    },
  },
  {
    key: 'zabbix',
    label: 'Zabbix（Webhook 媒介类型）',
    hint: '需传 triggerid / event_value(1=problem,0=recovery) / host / trigger / severity / tags；兼容 problems.get 批量结构',
    sample: {
      source: 'zabbix', eventid: '10001', triggerid: '555', event_value: 1,
      host: 'web-01', hostgroup: 'prod-web', trigger: 'High CPU load',
      severity: 'High', item_value: '95.2', clock: 1766000000,
      tags: [{ tag: 'service', value: 'checkout-api' }, { tag: 'cluster', value: 'prod-k8s' }],
    },
  },
  {
    key: 'grafana',
    label: 'Grafana Alerting',
    hint: 'Contact point → Webhook；payload 与 Alertmanager 同构，alertname 缺失时回退 annotations.title / alert_rule_uid',
    sample: {
      status: 'firing',
      alerts: [{
        status: 'firing',
        labels: { alertname: 'GrafanaHighLatency', severity: 'warning', service: 'order-api', cluster: 'staging-k8s' },
        annotations: { summary: 'P99 latency > 2s', description: 'p99=2.4s' },
        startsAt: '2026-12-24T01:00:00Z', fingerprint: 'gf-1',
      }],
    },
  },
  {
    key: 'aliyun',
    label: '阿里云 CloudMonitor',
    hint: '报警规则 → 通知方式 Webhook；alertState OK→resolved，level 1→critical / 2→warning / 3-4→info',
    sample: {
      product: 'ECS', metricName: 'cpu_total', namespace: 'acs_ecs_dashboard',
      ruleName: 'ecs-cpu-high', alertName: 'ECSCpuHigh', instanceName: 'i-bp1abc',
      curValue: '95.5', expression: 'Average(cpu_total) > 90', alertState: 'ALERT',
      level: 1, region: 'cn-shanghai', timestamp: 1766000000000,
    },
  },
  {
    key: 'generic',
    label: '通用（自建脚本 / UptimeKuma / CI）',
    hint: '扁平对象或 {"alerts":[...]}；适合任何能发 HTTP 的监控/CI 系统',
    sample: {
      alertname: 'CertExpiringSoon', severity: 'critical', service: 'edge-gateway',
      cluster: 'prod-k8s', status: 'firing', summary: 'cert expires in 5 days', source: 'uptime',
    },
  },
];

function copyText(text) {
  if (navigator.clipboard) {
    navigator.clipboard.writeText(text).then(() => toast('已复制'), () => toast('复制失败，请手动选择', true));
  } else {
    toast('当前环境不支持剪贴板，请手动复制', true);
  }
}

async function loadInboundStats() {
  try {
    const r = await jget('/webhooks/inbound?days=7');
    const bySrc = {};
    (r.sources || []).forEach((x) => { bySrc[x.source] = x; });
    $('inbound_meta').textContent = `最近 ${r.window_days} 天接收统计 · WEBHOOK_SECRET ${r.secret_configured ? '已启用（请求需带 X-Webhook-Token）' : '未启用'}`;
    $('inbound_sources').innerHTML = INBOUND_SOURCES.map((src) => {
      const st = bySrc[src.key] || {};
      const url = location.origin + '/api/webhooks/' + src.key;
      const statusBadge = !st.last_status
        ? '<span class="badge badge-muted">尚未接收</span>'
        : (st.last_status === 'ok'
          ? '<span class="badge badge-resolved">接收正常</span>'
          : `<span class="badge badge-warning">最近${st.last_status === 'rejected' ? '被拒绝' : '解析失败'}</span>`);
      return `<div class="change-card" style="margin-bottom:10px">
        <div class="top"><span class="name">${esc(src.label)}</span><span class="tag">${esc(src.key)}</span>${statusBadge}</div>
        <div class="desc">${esc(src.hint)}</div>
        <div class="foot" style="margin-top:6px">
          <span class="mono">${esc(url)}</span>
          <button class="btn btn-sm" onclick="copyText('${esc(url)}')">复制 URL</button>
        </div>
        <div class="foot" style="margin-top:4px">
          <span>今日 ${st.today || 0} 条</span>
          <span>累计 ${st.total || 0} 条</span>
          <span>非 ok ${st.errors || 0} 条</span>
          <span>${st.last_at ? '最近 ' + fmtTimeTip(st.last_at) : '最近 -'}</span>
          ${st.last_result ? `<span class="muted">${esc(st.last_result)}</span>` : ''}
        </div>
        <details style="margin-top:6px"><summary class="muted" style="cursor:pointer;font-size:12px">样例 payload</summary>
          <pre class="code" style="margin-top:6px;max-height:190px">${esc(JSON.stringify(src.sample, null, 2))}</pre>
        </details>
      </div>`;
    }).join('');
  } catch (e) {
    $('inbound_sources').innerHTML = `<div class="empty"><div class="big">接入状态加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

function copyReportText(id) {
  const text = window._lastReportText || '';
  if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast('已复制 Markdown')).catch(() => toast('复制失败', true));
  else toast('浏览器不支持剪贴板', true);
}

async function downloadReportById(id) {
  try {
    const r = await jget('/ai/reports/' + id);
    const blob = new Blob([r.content_md || ''], { type: 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `report-${id}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) { toast('下载失败: ' + e.message, true); }
}

async function deleteReport(id) {
  const ok = await openPrompt({ title: '删除报告', message: `确认删除报告 #${id}？删除后不可恢复。`, confirmText: '删除', danger: true });
  if (!ok) return;
  try {
    await req('/ai/reports/' + id, { method: 'DELETE' });
    toast('已删除');
    await loadReports();
    if ($('report_view').style.display !== 'none') $('report_view').style.display = 'none';
  } catch (e) { toast('删除失败: ' + e.message, true); }
}

/* ---------------- 历史趋势 / 安全态势 ---------------- */
function fmtDur(sec) {
  if (sec == null) return '-';
  if (sec < 60) return sec + 's';
  if (sec < 3600) return Math.floor(sec / 60) + 'm' + (sec % 60) + 's';
  return Math.floor(sec / 3600) + 'h' + Math.floor((sec % 3600) / 60) + 'm';
}

function svgBars(series, labels, drill = false) {
  const w = 680, h = 190, padL = 34, padR = 10, padT = 10, padB = 26;
  const max = Math.max(1, ...series.flatMap((x) => x.values));
  const n = labels.length || 1;
  const innerW = w - padL - padR, innerH = h - padT - padB, gw = innerW / n;
  const bw = Math.min(16, (gw * 0.66) / series.length);
  let g = '';
  [0, 0.5, 1].forEach((f) => {
    const y = padT + innerH * (1 - f);
    g += `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#233349" stroke-dasharray="3 3"/>`
      + `<text x="2" y="${y + 3}" fill="#7e8da2" font-size="10">${Math.round(max * f)}</text>`;
  });
  let b = '';
  labels.forEach((lb, i) => {
    const cx = padL + gw * i + gw / 2;
    const hit = drill ? ` onclick="drillToDate('${esc(lb)}')" style="cursor:pointer"` : '';
    b += `<text x="${cx}" y="${h - 8}" text-anchor="middle" fill="#7e8da2" font-size="10"${hit}>${esc(String(lb).slice(5))}</text>`;
    series.forEach((sr, si) => {
      const v = sr.values[i] || 0;
      const bh = innerH * (v / max);
      const x = cx - (bw * series.length) / 2 + si * bw;
      const y = padT + innerH - bh;
      b += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(1, bw - 1).toFixed(1)}" height="${Math.max(0, bh).toFixed(1)}" rx="1.5" fill="${sr.color}"${hit}><title>${esc(sr.name)} ${esc(lb)}: ${v}</title></rect>`;
    });
  });
  return `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:220px">${g}${b}</svg>`;
}

function svgLine(points, color, opts = {}) {
  if (!points || !points.length) return '<div class="empty"><div class="big">暂无数据</div></div>';
  const w = 680, h = 190, padL = 38, padR = 12, padT = 10, padB = 26;
  const vals = points.map((p) => p.value);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi === lo) hi = lo + 1;
  const pad = (hi - lo) * 0.1; lo -= pad; hi += pad;
  const innerW = w - padL - padR, innerH = h - padT - padB;
  const X = (i) => padL + (points.length === 1 ? innerW / 2 : innerW * i / (points.length - 1));
  const Y = (v) => padT + innerH * (1 - (v - lo) / (hi - lo));
  let g = '';
  [0, 0.5, 1].forEach((f) => {
    const y = padT + innerH * (1 - f);
    g += `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#233349" stroke-dasharray="3 3"/>`
      + `<text x="2" y="${y + 3}" fill="#7e8da2" font-size="10">${(lo + (hi - lo) * f).toFixed(0)}</text>`;
  });
  const path = points.map((p, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(p.value).toFixed(1)}`).join(' ');
  const dots = points.map((p, i) => {
    const d = opts.drill && p.ts && p.ts.length >= 10 && !p.synthetic ? ` onclick="drillToDate('${esc(String(p.ts).slice(0, 10))}')" style="cursor:pointer"` : '';
    return `<circle cx="${X(i).toFixed(1)}" cy="${Y(p.value).toFixed(1)}" r="2.6" fill="${p.synthetic ? '#d6a02c' : color}"${d}><title>${esc(String(p.ts || '').slice(0, 16).replace('T', ' '))} · ${p.value}${p.synthetic ? ' (synthetic)' : ''}</title></circle>`;
  }).join('');
  let xl = '';
  const idxs = points.length > 1 ? [0, points.length - 1] : [0];
  idxs.forEach((i) => { xl += `<text x="${X(i)}" y="${h - 8}" text-anchor="middle" fill="#7e8da2" font-size="10">${esc(String(points[i].ts || '').slice(5, 10))}</text>`; });
  return `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:220px"><path d="${path}" fill="none" stroke="${color}" stroke-width="1.8"/>${dots}${g}${xl}</svg>`;
}

function drillToDate(d) {
  if (!d) return;
  state.dateFilter = persistFilter('dateFilter', d);
  state.clusterFilter = persistFilter('clusterFilter', '');
  $('statusFilter').value = '';
  $('sevFilter').value = '';
  $('q').value = '';
  switchView('incidents');
}

function exportTrendsCsv() {
  const t = state.trends;
  if (!t || !t.daily || !t.daily.length) { toast('暂无趋势数据可导出', true); return; }
  const cols = ['date', 'incidents', 'alerts', 'critical', 'warning', 'resolved', 'mttr_avg_sec', 'silenced', 'suppressed'];
  const lines = [cols.join(',')].concat(t.daily.map((d) => cols.map((c) => (d[c] == null ? '' : d[c])).join(',')));
  const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `aiops-trends-${t.window_days}d-${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
  toast('已导出 CSV');
}

async function loadTrends() {
  try {
    const days = parseInt($('trend_days').value || '7', 10);
    const t = await jget('/trends/ops?days=' + days);
    state.trends = t;
    const labels = t.daily.map((d) => d.date);
    $('t_inc').textContent = t.totals.incidents;
    $('t_inc_sub').textContent = `最近 ${days} 天`;
    $('t_alerts').textContent = t.totals.alerts;
    $('t_resolved').textContent = t.totals.resolved;
    $('t_mttr').textContent = fmtDur(t.totals.avg_mttr_sec);
    const sil = t.daily.reduce((a, d) => a + (d.silenced || 0), 0);
    const sup = t.daily.reduce((a, d) => a + (d.suppressed || 0), 0);
    $('t_silence').textContent = `${sil} / ${sup}`;
    $('trend_ops_chart').innerHTML = svgBars([
      { name: '事件', color: '#5b9cf6', values: t.daily.map((d) => d.incidents) },
      { name: '告警', color: '#d6a02c', values: t.daily.map((d) => d.alerts) },
    ], labels, true);
    $('trend_sev_chart').innerHTML = svgBars([
      { name: 'critical', color: '#f26b63', values: t.daily.map((d) => d.critical) },
      { name: 'warning', color: '#d6a02c', values: t.daily.map((d) => d.warning) },
    ], labels, true);
    const mp = t.daily.filter((d) => d.mttr_avg_sec != null).map((d) => ({ ts: d.date, value: d.mttr_avg_sec }));
    $('trend_mttr_chart').innerHTML = mp.length ? svgLine(mp, '#a78bfa', { drill: true }) : '<div class="empty"><div class="big">窗口内暂无已解决事件</div></div>';

    let list = state.assets.length ? state.assets : await jget('/assets');
    if (!list.length) { $('trend_metric_chart').innerHTML = '<div class="empty"><div class="big">暂无资产</div></div>'; return; }
    state.assets = list;
    const sel = $('tm_asset'), cur = sel.value;
    sel.innerHTML = list.map((a) => `<option value="${esc(a.id)}">${esc(a.id)} (${esc(a.service)})</option>`).join('');
    if (cur && list.some((a) => a.id === cur)) sel.value = cur;
    await loadMetricTrend(true);
  } catch (e) {
    $('trend_ops_chart').innerHTML = `<div class="empty"><div class="big">趋势加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

async function loadMetricTrend(resetMetric) {
  const asset = $('tm_asset').value;
  const days = $('tm_days').value;
  if (!asset) return;
  try {
    if (resetMetric) {
      const probe = await jget(`/trends/metrics?asset_id=${encodeURIComponent(asset)}&metric=cpu&days=${days}`);
      const avail = probe.available_metrics || [];
      const msel = $('tm_metric'), cur = msel.value;
      msel.innerHTML = avail.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join('') || '<option value="">无指标</option>';
      if (cur && avail.includes(cur)) msel.value = cur;
      if (!msel.value && avail.length) msel.value = avail[0];
    }
    const metric = $('tm_metric').value;
    if (!metric) { $('trend_metric_chart').innerHTML = '<div class="empty"><div class="big">该资产暂无指标历史</div></div>'; return; }
    const r = await jget(`/trends/metrics?asset_id=${encodeURIComponent(asset)}&metric=${encodeURIComponent(metric)}&days=${days}`);
    $('trend_metric_meta').textContent = `${asset} · ${metric} · ${r.points.length} 个数据点`
      + (r.has_synthetic ? ' · 含演示回填（synthetic，黄点）' : '');
    $('trend_metric_chart').innerHTML = svgLine(r.points, '#5b9cf6');
  } catch (e) {
    $('trend_metric_chart').innerHTML = `<div class="empty"><div class="big">指标趋势加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

async function seedMetricHistory() {
  try {
    const days = parseInt($('trend_days').value || '7', 10);
    const r = await jpost(`/assets/seed-history?days=${days}`);
    toast(`已生成 ${r.inserted} 条演示指标历史（${r.assets} 资产 × ${r.days} 天）`);
    await loadTrends();
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

async function loadSecurity() {
  try {
    const p = await jget('/security/posture');
    state.security = p;
    $('s_score').textContent = p.score;
    $('s_score_sub').textContent = p.score >= 90 ? '健康' : (p.score >= 70 ? '需关注' : '风险较高');
    $('s_pass').textContent = p.summary.pass;
    $('s_warn').textContent = p.summary.warn;
    $('s_fail').textContent = p.summary.fail;
    $('s_alerts').textContent = p.security_alerts.total;
    $('s_alerts_sub').textContent = `关联事件 ${p.security_alerts.incidents}`;
    $('sec_meta').textContent = `最近 ${p.window_days} 天 · 生成于 ${fmtTimeTip(p.generated_at)}`;
    const badge = (st) => st === 'pass' ? '<span class="badge badge-resolved">通过</span>'
      : (st === 'warn' ? '<span class="badge badge-warning">警告</span>' : '<span class="badge badge-critical">失败</span>');
    $('sec_checks').innerHTML = (p.checks || []).map((c) => `
      <tr><td><span class="tag">${esc(c.category)}</span></td><td class="cell-main">${esc(c.title)}</td>
        <td>${badge(c.status)}</td><td class="muted">${esc(c.detail)}</td><td class="muted">${esc(c.suggestion || '-')}</td></tr>`).join('');
    $('sec_alert_meta').textContent = `共 ${p.security_alerts.total} 条（关键词匹配）`;
    $('sec_alert_rows').innerHTML = p.security_alerts.items.length ? p.security_alerts.items.map((a) => `
      <tr><td class="mono muted nowrap">${fmtTimeTip(a.created_at)}</td><td class="cell-main">${esc(a.alertname)}</td>
        <td>${esc(a.service)}</td><td>${sevBadge(a.severity)}</td><td class="muted">${esc(a.summary || '-')}</td></tr>`).join('')
      : '<tr><td colspan="5"><div class="empty"><div class="big">窗口内无安全类告警</div></div></td></tr>';
    $('sec_tls_meta').textContent = p.tls_configured ? `已配置 ${p.tls.length} 个目标` : '未配置 SECURITY_TLS_TARGETS';
    $('sec_tls').innerHTML = p.tls.length ? p.tls.map((t) => `
      <div class="kv"><span>${esc(t.target)} ${badge(t.status)}</span>
        <span>${esc(t.detail)}${t.not_after ? ' · 到期 ' + fmtTimeTip(t.not_after) : ''}</span></div>`).join('')
      : '<div class="empty"><div class="big">未配置 TLS 巡检目标</div><div class="hint">在 .env 设置 SECURITY_TLS_TARGETS=host1:443,host2:443 后检查证书到期</div></div>';
    try {
      const h = await jget('/security/history?days=30');
      const pts = h.points || [];
      $('sec_history_meta').textContent = `最近 ${h.window_days} 天 · ${pts.length} 个采样点（每次打开本页记录，1 小时内合并）`;
      $('sec_history_chart').innerHTML = pts.length
        ? svgLine(pts.map((x) => ({ ts: x.ts, value: x.score })), '#3fb950')
        : '<div class="empty"><div class="big">暂无评分历史</div><div class="hint">打开本页即记录评分快照</div></div>';
    } catch (e) {
      $('sec_history_chart').innerHTML = `<div class="empty"><div class="big">评分历史加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
    }
  } catch (e) {
    $('sec_checks').innerHTML = `<tr><td colspan="5"><div class="empty"><div class="big">安全态势加载失败</div><div class="hint">${esc(e.message)}</div></div></td></tr>`;
  }
}

/* ---------------- 自愈中心（Remediation） ---------------- */
const PLAN_STATUS_LABEL = { draft: '建议(L0)', pending_approval: '待审批', approved: '已审批', rejected: '已驳回', executing: '执行中', succeeded: '成功', failed: '失败', cancelled: '已取消' };
function loadRemediationMore() { loadRemediation({ more: true }); }
function planStatusBadge(st) {
  const cls = { draft: 'badge-muted', pending_approval: 'badge-warning', approved: 'badge-info', rejected: 'badge-muted', executing: 'badge-info', succeeded: 'badge-resolved', failed: 'badge-critical', cancelled: 'badge-muted' }[st] || 'badge-muted';
  return `<span class="badge ${cls}">${esc(PLAN_STATUS_LABEL[st] || st)}</span>`;
}
function riskBadge(r) {
  const cls = { low: 'badge-resolved', medium: 'badge-warning', high: 'badge-critical' }[r] || 'badge-muted';
  return `<span class="badge ${cls}">${esc((r || '').toUpperCase())}</span>`;
}
function actionStatusBadge(st) {
  const m = { done: ['badge-resolved', '已完成'], failed: ['badge-critical', '失败'], skipped: ['badge-muted', '跳过'], manual_required: ['badge-warning', '需人工'], pending: ['badge-info', '待处理'], approved: ['badge-info', '已批准'], executing: ['badge-info', '执行中'] };
  const [cls, txt] = m[st] || ['badge-muted', st];
  return `<span class="badge ${cls}">${esc(txt)}</span>`;
}

let _planLimit = 50;
async function loadRemediation(opts = {}) {
  try {
    _planLimit = opts.more ? _planLimit + 50 : 50;
    const { data, total } = await reqPage('/remediation/plans?limit=' + _planLimit);
    state.remPlans = data;
    state.remPlansTotal = total;
    const pending = state.remPlans.filter((p) => p.status === 'pending_approval').length;
    const nav = $('navRemediation');
    nav.textContent = pending;
    nav.classList.toggle('hot', pending > 0);
    renderRemPlans();
  } catch (e) {
    $('plan_rows').innerHTML = `<tr><td colspan="8"><div class="empty"><div class="big">加载失败</div><div class="hint">${esc(e.message)}</div></div></td></tr>`;
  }
}

function renderRemPlans() {
  const f = $('plan_status_filter').value;
  const list = state.remPlans.filter((p) => !f || p.status === f);
  const pending = state.remPlans.filter((p) => p.status === 'pending_approval').length;
  const total = state.remPlansTotal || list.length;
  $('plan_meta').textContent = (state.remPlans.length < total ? `已显示 ${state.remPlans.length} / 共 ${total} 条` : `共 ${list.length} 条`) + (pending ? ` · 待审批 ${pending}` : '');
  renderMore('plan_more', state.remPlans.length, total, 'loadRemediationMore()');
  $('plan_rows').innerHTML = list.length ? list.map((p) => `
    <tr class="clickable" onclick="openPlan(${p.id})">
      <td class="mono muted">#${p.id}</td>
      <td class="mono">${p.incident_id ? '#' + p.incident_id : (p.asset_id ? esc(p.asset_id.slice(0, 16)) : '-')}</td>
      <td><div class="cell-main">${esc(p.title)}</div><div class="cell-sub">${esc(p.summary || '')}</div></td>
      <td>${p.mode === 'executable' ? '<span class="badge badge-info">L1 受控</span>' : '<span class="badge badge-muted">L0 建议</span>'}</td>
      <td class="nowrap">${p.action_count} 个 · ${riskBadge(p.max_risk)}</td>
      <td>${planStatusBadge(p.status)}</td>
      <td class="mono muted nowrap">${fmtTimeTip(p.created_at)}</td>
      <td><button class="btn btn-sm" onclick="event.stopPropagation();openPlan(${p.id})">查看</button></td>
    </tr>`).join('')
    : '<tr><td colspan="8"><div class="empty"><div class="big">暂无处置计划</div><div class="hint">点击「新建计划」，或在事件抽屉里「生成自愈计划」。</div></div></td></tr>';
}

async function openPlan(id) {
  state.currentPlanId = id;
  if (state.view === 'remediation') setHash('remediation', id);
  $('planModal').classList.add('show');
  $('plan_title').textContent = '处置计划 #' + id;
  $('plan_body').innerHTML = '<div class="empty"><div class="big">加载中...</div></div>';
  try {
    const p = await jget('/remediation/plans/' + id);
    $('plan_title').textContent = `${p.title}（#${p.id}）`;
    const editable = ['draft', 'approved', 'executing'].includes(p.status);
    const acts = (p.actions || []).map((a) => {
      const canRecord = editable && ['pending', 'approved', 'executing'].includes(a.status);
      return `
      <div class="change-card">
        <div class="top">
          <span class="mono muted">${a.seq}.</span>${riskBadge(a.risk)}
          <span class="name">${esc(a.action_name)}</span>
          <span class="tag">${esc(a.action_key)}</span>
          <span class="tag">目标 ${esc(a.target)}</span>
          ${actionStatusBadge(a.status)}
        </div>
        ${a.reason ? `<div class="desc">${esc(a.reason)}</div>` : ''}
        <div class="foot" style="display:block;line-height:1.75">
          <div>预检：${(a.precheck || []).map((x) => esc(x)).join('；') || '-'}</div>
          <div>回滚：${esc(a.rollback || '-')}</div>
          ${a.output ? `<div>输出：${esc(a.output)}</div>` : ''}
        </div>
        ${canRecord ? `<div class="drawer-actions" style="margin:8px 0 0">
          <button class="btn btn-sm" onclick="recordAction(${p.id}, ${a.id}, 'done')">标记完成</button>
          <button class="btn btn-sm btn-danger" onclick="recordAction(${p.id}, ${a.id}, 'failed')">标记失败</button>
        </div>` : ''}
      </div>`;
    }).join('') || '<div class="muted">无动作</div>';

    let btns = '';
    if (p.status === 'pending_approval') {
      btns = `<button class="btn btn-primary" onclick="approvePlan(${p.id})">审批通过</button>
              <button class="btn btn-danger" onclick="rejectPlan(${p.id})">驳回</button>`;
    } else if (p.status === 'draft') {
      btns = '<span class="muted" style="font-size:12px">L0 建议模式：按动作清单人工执行后，逐个标记完成/失败</span>';
    }
    const pre = (p.result || {}).precheck || {};
    const preKeys = Object.keys(pre);
    const preFail = preKeys.filter((k) => pre[k].status === 'fail').length;
    const preLine = preKeys.length ? `<div class="kv"><span>预检结果</span><span>${preFail ? `<span class="badge badge-critical">${preFail} 项未通过</span>` : '<span class="badge badge-resolved">通过</span>'} · 已预检 ${preKeys.length} 个动作${p.result && p.result.precheck_blocked ? ` · 拦截：${p.result.precheck_blocked.map((x) => '#' + x).join(' ')}` : ''}</span></div>` : '';
    const ra = (p.result || {}).risk_approval;
    const raBadge = ra ? (ra.status === 'approved' ? '<span class="badge badge-resolved">已通过</span>'
      : (ra.status === 'rejected' ? '<span class="badge badge-critical">已驳回</span>'
        : '<span class="badge badge-warning">待 IM 审批</span>')) : '';
    const raLine = ra ? `<div class="kv"><span>高危动作审批</span><span>${raBadge}`
      + (ra.channel ? ` · 渠道 ${esc(ra.channel)}` : '')
      + (ra.sent === false ? ` · 未发送（${esc(ra.reason || '通知渠道未配置')}）` : '')
      + (ra.requested_at && ra.status === 'pending' ? ` · 发起 ${fmtTimeTip(ra.requested_at)}` : '')
      + (ra.decided_at ? ` · 决定 ${fmtTimeTip(ra.decided_at)} by ${esc(ra.decided_by || '-')}` : '')
      + '</span></div>' : '';
    $('plan_body').innerHTML = `
      <div class="kv"><span>关联</span><span>${p.incident_id ? `<a href="javascript:void(0)" onclick="closePlanModal();switchView('incidents');openIncident(${p.incident_id})">事件 #${p.incident_id}</a>` : esc(p.asset_id || '-')}</span></div>
      <div class="kv"><span>模式 / 状态</span><span>${p.mode === 'executable' ? 'L1 受控执行' : 'L0 建议'} · ${planStatusBadge(p.status)}</span></div>
      <div class="kv"><span>问题描述</span><span>${esc(p.issue || '-')}</span></div>
      <div class="kv"><span>摘要</span><span>${esc(p.summary || '-')}</span></div>
      <div class="kv"><span>创建 / 审批</span><span>${fmtTimeTip(p.created_at)} · by ${esc(p.created_by)}${p.approved_by ? ` · 审批 ${esc(p.approved_by)} @${fmtTimeTip(p.approved_at)}` : ''}${p.rejected_reason ? ` · 驳回原因：${esc(p.rejected_reason)}` : ''}${p.executed_at ? ` · 回填 @${fmtTimeTip(p.executed_at)}` : ''}</span></div>
      ${preLine}
      ${raLine}
      <div class="drawer-section"><h4>动作清单（${(p.actions || []).length}）</h4>${acts}</div>
      ${btns ? `<div class="modal-foot" style="justify-content:flex-start">${btns}</div>` : ''}`;
  } catch (e) { $('plan_body').textContent = '加载失败: ' + e.message; }
}

function closePlanModal() {
  $('planModal').classList.remove('show');
  state.currentPlanId = null;
  if (state.view === 'remediation') setHash('remediation');
}

async function approvePlan(id) {
  try {
    await jjson(`/remediation/plans/${id}/approve`, 'POST', { approved_by: state.operator, comment: '' });
    toast('已审批通过');
    await loadRemediation();
    await openPlan(id);
  } catch (e) { toast('审批失败: ' + e.message, true); }
}

async function rejectPlan(id) {
  const reason = await openPrompt({
    title: `驳回处置计划 #${id}`,
    message: '请填写驳回原因（必填），会记录到计划的审批留痕中。',
    input: { label: '驳回原因', placeholder: '如：回滚步骤不完整', required: true, rows: 2 },
    confirmText: '确认驳回',
    danger: true,
  });
  if (!reason) return;
  try {
    await jjson(`/remediation/plans/${id}/reject`, 'POST', { rejected_by: state.operator, reason });
    toast('已驳回');
    await loadRemediation();
    await openPlan(id);
  } catch (e) { toast('驳回失败: ' + e.message, true); }
}

async function recordAction(planId, actionId, status) {
  const output = await openPrompt({
    title: status === 'done' ? `标记完成 · 动作 #${actionId}` : `标记失败 · 动作 #${actionId}`,
    message: status === 'done' ? '填写执行结果备注（可选）。' : '填写失败原因（可选）。',
    input: { label: status === 'done' ? '执行结果备注' : '失败原因', placeholder: '可选', required: false, rows: 2 },
    confirmText: '提交',
    danger: status !== 'done',
  });
  if (output === null) return;
  try {
    await jjson(`/remediation/plans/${planId}/record-result`, 'POST', {
      items: [{ action_id: actionId, status, output: output || '' }],
      executed_by: state.operator,
    });
    toast(status === 'done' ? '已记录完成' : '已记录失败');
    await loadRemediation();
    await openPlan(planId);
  } catch (e) { toast('回填失败: ' + e.message, true); }
}

async function openNewPlanModal() {
  $('pn_assets').value = '';
  $('pn_issue').value = '';
  const sel = $('pn_incident');
  sel.innerHTML = '<option value="">不关联事件</option>';
  try {
    const list = state.incidents.length ? state.incidents : await jget('/incidents');
    sel.innerHTML += list.slice(0, 60).map((i) => `<option value="${i.id}">#${i.id} ${esc(i.title)}</option>`).join('');
  } catch (e) { /* 忽略 */ }
  $('planNewModal').classList.add('show');
}
function closeNewPlanModal() { $('planNewModal').classList.remove('show'); }

async function createPlan() {
  const inc = $('pn_incident').value;
  const assetIds = $('pn_assets').value.split(',').map((x) => x.trim()).filter(Boolean);
  const issue = $('pn_issue').value.trim();
  if (!inc && !assetIds.length) { toast('请选择关联事件或填写资产 ID', true); return; }
  try {
    const body = { issue: issue || null };
    if (inc) body.incident_id = parseInt(inc, 10);
    if (assetIds.length) body.asset_ids = assetIds;
    const p = await jjson('/remediation/plans', 'POST', body);
    closeNewPlanModal();
    toast('计划已生成（#' + p.id + '）');
    await loadRemediation();
    await openPlan(p.id);
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

async function genPlanForIncident(id) {
  try {
    toast('生成自愈计划中...');
    const p = await jjson('/remediation/plans', 'POST', { incident_id: id });
    closeIncidentDrawer();
    switchView('remediation');
    await loadRemediation();
    await openPlan(p.id);
    toast('计划已生成（#' + p.id + '）');
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

async function genPlanForAsset(assetId) {
  try {
    toast('生成自愈计划中...');
    const p = await jjson('/remediation/plans', 'POST', { asset_ids: [assetId] });
    closeAssetModal();
    switchView('remediation');
    await loadRemediation();
    await openPlan(p.id);
    toast('计划已生成（#' + p.id + '）');
  } catch (e) { toast('生成失败: ' + e.message, true); }
}

/* ---------------- 告警质量（静默 / 抑制 / 噪声 / 误报） ---------------- */
async function loadQuality() {
  try {
    const [a, sl] = await Promise.all([jget('/analytics/noise'), jget('/silences?active_only=true')]);
    state.noise = a; state.silences = sl;
    const fb = a.feedback || {};
    const slRows = sl.length ? sl.map((x) => `
      <tr>
        <td class="mono muted">#${x.id}</td>
        <td><span class="badge ${x.kind === 'maintenance' ? 'badge-warning' : 'badge-info'}">${esc(x.kind)}</span></td>
        <td class="mono">${esc(x.service)} / ${esc(x.cluster)} / ${esc(x.alertname)}</td>
        <td>${esc(x.reason || '-')}</td>
        <td class="mono muted nowrap">${fmtTimeTip(x.ends_at)}</td>
        <td><button class="btn btn-sm btn-danger" onclick="deleteSilence(${x.id})">删除</button></td>
      </tr>`).join('')
      : '<tr><td colspan="6"><div class="empty"><div class="big">当前没有生效的静默 / 维护窗口</div></div></td></tr>';
    const noiseRows = (a.top_alertnames || []).map((x) => `
      <tr>
        <td class="mono">${esc(x.alertname)}</td>
        <td>${x.total}</td>
        <td>${x.silenced}</td>
        <td>${x.suppressed}</td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">暂无告警</td></tr>';
    const ruleRows = (a.rule_hits || []).map((x) => `<tr><td>${esc(x.root_cause)}</td><td>${x.total}</td></tr>`).join('') || '<tr><td colspan="2" class="muted">暂无事件</td></tr>';
    const fpReasons = (fb.false_positive_reasons || []).map((x) => `<span class="chip">${esc(x.reason)}<b>${x.total}</b></span>`).join('') || '<span class="muted">暂无</span>';

    const qt = state.qualityTab || 'analysis';
    $('quality_body').innerHTML = `
      <div class="tabs" id="qualityTabs">
        <div class="tab ${qt === 'analysis' ? 'active' : ''}" data-tab="analysis" onclick="switchQualityTab('analysis')">质量分析</div>
        <div class="tab ${qt === 'rules' ? 'active' : ''}" data-tab="rules" onclick="switchQualityTab('rules')">治理规则 <span class="muted">静默 ${a.active_silences} 条</span></div>
      </div>
      <div class="tab-panel ${qt === 'analysis' ? 'active' : ''}" id="qtab-analysis">
        <div class="kpis">
          <div class="kpi"><div class="kpi-label">原始告警（${a.window_days} 天）</div><div class="kpi-value">${a.alerts_total}</div></div>
          <div class="kpi"><div class="kpi-label">静默命中</div><div class="kpi-value">${a.silenced_alerts}</div></div>
          <div class="kpi"><div class="kpi-label">抑制命中</div><div class="kpi-value">${a.suppressed_alerts}</div></div>
          <div class="kpi"><div class="kpi-label">误报率</div><div class="kpi-value">${fb.false_positive_rate ?? 0}%</div><div class="kpi-sub">有效 ${fb.true_positive || 0} · 误报 ${fb.false_positive || 0}</div></div>
          <div class="kpi"><div class="kpi-label">生效静默</div><div class="kpi-value">${a.active_silences}</div></div>
        </div>
        <div class="drawer-section">
          <h4>噪声排行 Top 告警</h4>
          <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
            <table>
              <thead><tr><th>alertname</th><th style="width:90px">总数</th><th style="width:90px">静默</th><th style="width:90px">抑制</th></tr></thead>
              <tbody>${noiseRows}</tbody>
            </table>
          </div>
        </div>
        <div class="drawer-section">
          <h4>规则命中（按根因）</h4>
          <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
            <table>
              <thead><tr><th>根因判断</th><th style="width:90px">事件数</th></tr></thead>
              <tbody>${ruleRows}</tbody>
            </table>
          </div>
        </div>
        <div class="drawer-section">
          <h4>误报原因分布</h4>
          <div class="chips" style="margin-bottom:0">${fpReasons}</div>
        </div>
        <div class="drawer-section">
          <h4>调优建议 <span class="muted">误报反馈回流</span></h4>
          <div id="tuning_list"><div class="muted">加载中...</div></div>
        </div>
      </div>
      <div class="tab-panel ${qt === 'rules' ? 'active' : ''}" id="qtab-rules">
        <div class="drawer-section" style="margin-top:0">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
            <div><h4 style="margin:0">静默 / 维护窗口</h4><div class="muted" style="font-size:12px;margin-top:2px">命中的告警不进入事件流；到期自动失效</div></div>
            <button class="btn btn-primary btn-sm" onclick="openSilenceModal()">新建静默</button>
          </div>
          <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
            <table>
              <thead><tr><th style="width:60px">ID</th><th style="width:100px">类型</th><th>匹配范围</th><th>原因</th><th style="width:160px">截止时间</th><th style="width:80px"></th></tr></thead>
              <tbody>${slRows}</tbody>
            </table>
          </div>
        </div>
      </div>`;
    loadTuningSuggestions();
  } catch (e) {
    $('quality_body').innerHTML = `<div class="empty"><div class="big">告警质量加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

function switchQualityTab(name) {
  state.qualityTab = name;
  document.querySelectorAll('#qualityTabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('#quality_body .tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'qtab-' + name));
}

let _tuning = [];
async function loadTuningSuggestions() {
  const el = $('tuning_list');
  if (!el) return;
  try {
    const r = await jget('/analytics/tuning-suggestions?days=30');
    _tuning = r.suggestions || [];
    if (!_tuning.length) {
      el.innerHTML = `<div class="muted">近 30 天暂无调优建议（误报 ${r.totals.false_positive} / 有效 ${r.totals.true_positive}，误报率 ${r.totals.false_positive_rate}%）</div>`;
      return;
    }
    el.innerHTML = _tuning.map((x, idx) => `
      <div class="change-card" style="margin-bottom:8px">
        <div class="top"><span class="name">${esc(x.title)}</span>
          <span class="badge ${x.type === 'silence_draft' ? 'badge-info' : 'badge-muted'}">${x.type === 'silence_draft' ? '静默草稿' : '阈值建议'}</span></div>
        <div class="desc">${esc(x.message)}</div>
        ${x.type === 'silence_draft' ? `<div class="drawer-actions" style="margin:6px 0 0"><button class="btn btn-sm btn-primary" onclick="applyTuning(${idx})">采纳（创建 24h 静默）</button></div>` : ''}
      </div>`).join('');
  } catch (e) { el.innerHTML = `<div class="muted">加载失败: ${esc(e.message)}</div>`; }
}

async function applyTuning(idx) {
  const x = _tuning[idx];
  if (!x || !x.payload) return;
  try {
    const r = await jjson('/analytics/tuning/apply', 'POST', x.payload);
    toast(`已创建静默 #${r.silence_id}`);
    await loadQuality();
  } catch (e) { toast('采纳失败: ' + e.message, true); }
}

let silenceKind = 'silence';

function openSilenceModal() {
  silenceKind = 'silence';
  setSilenceKind('silence');
  $('sl_service').value = '';
  $('sl_cluster').value = '';
  $('sl_alertname').value = '';
  $('sl_severity').value = '*';
  $('sl_minutes').value = '60';
  $('sl_reason').value = '';
  ['sl_service', 'sl_cluster', 'sl_alertname', 'sl_minutes', 'sl_reason'].forEach((id) => { $(id).style.borderColor = ''; });
  $('silenceModal').classList.add('show');
}

function closeSilenceModal() { $('silenceModal').classList.remove('show'); }

function setSilenceKind(k) {
  silenceKind = k;
  document.querySelectorAll('#sl_kind .seg-item').forEach((el) => el.classList.toggle('active', el.dataset.kind === k));
}

function applySilenceTemplate(t) {
  if (t === 'drill') {
    setSilenceKind('maintenance');
    $('sl_service').value = '*'; $('sl_cluster').value = '*'; $('sl_alertname').value = '*';
    $('sl_severity').value = '*'; $('sl_minutes').value = '15'; $('sl_reason').value = '全局演练';
  } else if (t === 'cluster') {
    setSilenceKind('maintenance');
    $('sl_service').value = '*'; $('sl_alertname').value = '*'; $('sl_severity').value = '*';
    $('sl_minutes').value = '120'; $('sl_reason').value = '维护窗口';
    $('sl_cluster').value = state.clusterFilter || '';
    if (!$('sl_cluster').value) { $('sl_cluster').placeholder = '填写集群名'; $('sl_cluster').focus(); }
  } else if (t === 'service') {
    setSilenceKind('silence');
    $('sl_cluster').value = '*'; $('sl_alertname').value = '*'; $('sl_severity').value = '*';
    $('sl_minutes').value = '30'; $('sl_reason').value = '单服务静默';
    if (!$('sl_service').value || $('sl_service').value === '*') { $('sl_service').value = ''; $('sl_service').focus(); }
  }
}

async function createSilence() {
  const reason = $('sl_reason').value.trim();
  const minutes = parseInt($('sl_minutes').value || '0', 10);
  let bad = false;
  if (!reason) { $('sl_reason').style.borderColor = 'var(--crit)'; bad = true; }
  if (!(minutes >= 1 && minutes <= 10080)) { $('sl_minutes').style.borderColor = 'var(--crit)'; bad = true; }
  if (bad) { toast('请填写原因，且持续时长需在 1~10080 分钟之间', true); return; }
  const payload = {
    kind: silenceKind,
    service: $('sl_service').value.trim() || '*',
    cluster: $('sl_cluster').value.trim() || '*',
    alertname: $('sl_alertname').value.trim() || '*',
    severity: $('sl_severity').value || '*',
    reason,
    duration_minutes: minutes,
  };
  try {
    await jjson('/silences', 'POST', payload);
    closeSilenceModal();
    toast('静默已创建');
    await loadQuality();
  } catch (e) { toast('创建失败: ' + e.message, true); }
}

async function deleteSilence(id) {
  try {
    await req('/silences/' + id, { method: 'DELETE' });
    toast('静默已删除');
    await loadQuality();
  } catch (e) { toast('删除失败: ' + e.message, true); }
}

async function previewRetention() {
  try {
    const days = parseInt($('ret_days').value || '90', 10) || 90;
    const r = await jget('/maintenance/retention?days=' + days);
    const c = r.counts || {};
    $('ret_result').textContent = `超过 ${r.days} 天：审计 ${c.audit_logs || 0} · 变更 ${c.changes || 0} · AI 报告 ${c.ai_reports || 0} · 安全快照 ${c.security_snapshots || 0}，合计 ${r.total} 条（cutoff ${fmtTime(r.cutoff)}）`;
  } catch (e) { toast('预览失败: ' + e.message, true); }
}

async function pruneRetention() {
  const days = parseInt($('ret_days').value || '90', 10) || 90;
  const ok = await openPrompt({
    title: '数据清理',
    message: `将永久删除超过 ${days} 天的审计日志 / 变更事件 / AI 报告 / 安全评分快照（不影响事件与告警）。建议先点「预览待清理数量」。`,
    confirmText: '确认清理',
    danger: true,
  });
  if (!ok) return;
  try {
    const r = await jpost('/maintenance/prune?days=' + days + '&dry_run=false');
    toast(`已清理 ${r.total_deleted} 条`);
    $('ret_result').textContent = `已清理：审计 ${r.deleted.audit_logs} · 变更 ${r.deleted.changes} · AI 报告 ${r.deleted.ai_reports} · 安全快照 ${r.deleted.security_snapshots}，合计 ${r.total_deleted} 条`;
    await loadSettings();
  } catch (e) { toast('清理失败: ' + e.message, true); }
}

/* ---------------- 通知渠道（多渠道 + 路由） ---------------- */
let _channels = [];

async function loadNotifyChannels() {
  try {
    const r = await jget('/notify/channels');
    _channels = r.channels || [];
    $('channels_meta').textContent = `${_channels.length} 个渠道` + (r.legacy_env_configured ? ' · .env 里仍配置了单渠道（存在 DB 渠道时以 DB 路由为准）' : '');
    $('notify_channels').innerHTML = _channels.length ? _channels.map((c) => `
      <div class="change-card" style="margin-bottom:8px">
        <div class="top"><span class="name">${esc(c.name)}</span><span class="tag">${esc(c.provider)}</span>
          ${c.enabled ? '<span class="badge badge-resolved">启用</span>' : '<span class="badge badge-muted">停用</span>'}
          <span class="tag">≥ ${esc(c.min_severity)}</span></div>
        <div class="desc mono" style="word-break:break-all">${esc(c.webhook_url)}</div>
        <div class="foot">
          <span>集群: ${esc(c.clusters || '*')}</span><span>服务: ${esc(c.services || '*')}</span>
          <span>事件: ${esc(c.events || '')}</span><span>${c.secret_configured ? '已配加签密钥' : '无加签'}</span>
        </div>
        <div class="drawer-actions" style="margin:6px 0 0">
          <button class="btn btn-sm" onclick="openChannelModal(${c.id})">编辑</button>
          <button class="btn btn-sm" onclick="testChannel(${c.id})">发送测试</button>
          <button class="btn btn-sm btn-danger" onclick="deleteChannel(${c.id})">删除</button>
        </div>
      </div>`).join('') : '<div class="empty"><div class="big">暂无渠道</div><div class="hint">点击「新增渠道」配置飞书 / 钉钉 / 企微 通知，可按级别 / 集群 / 服务 / 事件路由</div></div>';
  } catch (e) {
    $('notify_channels').innerHTML = `<div class="empty"><div class="big">渠道加载失败</div><div class="hint">${esc(e.message)}</div></div>`;
  }
}

function openChannelModal(id) {
  const c = id ? _channels.find((x) => x.id === id) : null;
  $('ch_modal_title').textContent = c ? `编辑渠道 #${c.id}` : '新增通知渠道';
  $('ch_id').value = c ? c.id : '';
  $('ch_name').value = c ? c.name : '';
  $('ch_provider').value = c ? (c.provider === 'lark' ? 'feishu' : c.provider) : 'feishu';
  $('ch_url').value = c ? c.webhook_url : '';
  $('ch_secret').value = '';
  $('ch_secret').placeholder = c && c.secret_configured ? '已配置，留空不修改' : '可选';
  $('ch_min_sev').value = c ? c.min_severity : 'info';
  $('ch_clusters').value = c ? c.clusters : '*';
  $('ch_services').value = c ? c.services : '*';
  $('ch_events').value = c ? c.events : 'firing,resolved,risk_approval';
  $('ch_enabled').checked = c ? !!c.enabled : true;
  $('channelModal').classList.add('show');
}

function closeChannelModal() { $('channelModal').classList.remove('show'); }

async function saveChannel() {
  const id = $('ch_id').value;
  const payload = {
    name: $('ch_name').value.trim(), provider: $('ch_provider').value,
    webhook_url: $('ch_url').value.trim(), secret: $('ch_secret').value.trim(),
    min_severity: $('ch_min_sev').value,
    clusters: $('ch_clusters').value.trim() || '*',
    services: $('ch_services').value.trim() || '*',
    events: $('ch_events').value.trim() || 'firing,resolved,risk_approval',
    enabled: $('ch_enabled').checked,
  };
  try {
    if (id) await jjson('/notify/channels/' + id, 'PUT', payload);
    else await jjson('/notify/channels', 'POST', payload);
    closeChannelModal();
    toast('渠道已保存');
    await loadNotifyChannels();
  } catch (e) { toast('保存失败: ' + e.message, true); }
}

async function testChannel(id) {
  try {
    const r = await jpost(`/notify/channels/${id}/test`);
    toast(r.sent ? `测试消息已发送（${r.provider}）` : '发送失败：' + (r.reason || '未知'), !r.sent);
  } catch (e) { toast('测试失败: ' + e.message, true); }
}

async function deleteChannel(id) {
  const ok = await openPrompt({ title: '删除通知渠道', message: `确认删除渠道 #${id}？删除后不再向该渠道推送。`, confirmText: '删除', danger: true });
  if (!ok) return;
  try { await req('/notify/channels/' + id, { method: 'DELETE' }); toast('已删除'); await loadNotifyChannels(); }
  catch (e) { toast('删除失败: ' + e.message, true); }
}

async function testNotify() {
  try {
    const r = await jpost('/settings/notify/test');
    toast(r.sent ? `测试通知已发送（${r.provider}）` : '未发送：' + (r.reason || '渠道未配置'), !r.sent);
  } catch (e) { toast('测试失败: ' + e.message, true); }
}

async function reloadRules() {
  try {
    const r = await jpost('/settings/rules/reload');
    await loadSettings();
    toast(`已加载 ${r.count} 条规则`);
  } catch (e) { toast('重载失败: ' + e.message, true); }
}

async function sendTestAlert() {
  const now = new Date().toISOString();
  const body = {
    receiver: 'aiops-artisan',
    status: 'firing',
    alerts: [{
      status: 'firing',
      labels: { alertname: 'HighCPUThrottling', severity: 'warning', service: 'demo-worker', namespace: 'prod', cluster: 'prod-k8s' },
      annotations: { summary: 'CPU throttling detected', description: 'container throttled > 30%' },
      startsAt: now,
      fingerprint: 'test-' + Date.now(),
    }],
  };
  try {
    const r = await jjson('/webhook/alertmanager', 'POST', body);
    await refreshAll();
    toast(`测试告警已接入，新增 ${r.created_alerts} 条告警`);
  } catch (e) { toast('发送失败: ' + e.message, true); }
}

/* ---------------- 全局事件 / 启动 ---------------- */
/* ---------------- 通用确认 / 输入弹窗 ---------------- */
let _promptResolve = null;
let _promptOpts = null;

function openPrompt(opts) {
  return new Promise((resolve) => {
    _promptResolve = resolve;
    _promptOpts = opts || {};
    $('pm_title').textContent = opts.title || '确认';
    $('pm_msg').textContent = opts.message || '';
    const field = $('pm_field');
    const input = $('pm_input');
    if (opts.input) {
      field.style.display = '';
      $('pm_label').textContent = opts.input.label || '内容';
      input.value = opts.input.value || '';
      input.placeholder = opts.input.placeholder || '';
      input.rows = opts.input.rows || 2;
      input.style.borderColor = '';
    } else {
      field.style.display = 'none';
    }
    const ok = $('pm_ok');
    ok.textContent = opts.confirmText || '确认';
    ok.className = 'btn ' + (opts.danger ? 'btn-danger' : 'btn-primary');
    $('promptModal').classList.add('show');
    if (opts.input) setTimeout(() => input.focus(), 30);
  });
}

function cancelPrompt() {
  const r = _promptResolve;
  _promptResolve = null;
  _promptOpts = null;
  $('promptModal').classList.remove('show');
  if (r) r(null);
}

function submitPrompt() {
  const o = _promptOpts || {};
  let val = true;
  if (o.input) {
    val = $('pm_input').value.trim();
    if (o.input.required && !val) {
      $('pm_input').style.borderColor = 'var(--crit)';
      $('pm_input').focus();
      toast('请填写' + (o.input.label || '内容'), true);
      return;
    }
  }
  const r = _promptResolve;
  _promptResolve = null;
  _promptOpts = null;
  $('promptModal').classList.remove('show');
  if (r) r(val);
}

function bindGlobalKeys() {
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Tab') {
      const box = document.querySelector('.modal.show .modal-box') || document.querySelector('#incidentDrawer.open');
      if (!box) return;
      const focusables = Array.from(box.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'))
        .filter((el) => el.offsetParent !== null);
      if (!focusables.length) return;
      const first = focusables[0], last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      else if (!box.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
      return;
    }
    if (e.key !== 'Escape') return;
    if ($('promptModal').classList.contains('show')) cancelPrompt();
    else if ($('channelModal').classList.contains('show')) closeChannelModal();
    else if ($('silenceModal').classList.contains('show')) closeSilenceModal();
    else if ($('runbookModal').classList.contains('show')) closeRunbookModal();
    else if ($('planNewModal').classList.contains('show')) closeNewPlanModal();
    else if ($('planModal').classList.contains('show')) closePlanModal();
    else if ($('opsRunModal').classList.contains('show')) closeOpsRunModal();
    else if ($('opsDetailModal').classList.contains('show')) closeOpsDetail();
    else if ($('windowModal').classList.contains('show')) closeWindowModal();
    else if ($('sloModal').classList.contains('show')) closeSloModal();
    else if ($('inspModal').classList.contains('show')) closeInspModal();
    else if ($('periodicModal').classList.contains('show')) closePeriodicReport();
    else if ($('resolveModal').classList.contains('show')) closeResolveModal();
    else if ($('assetModal').classList.contains('show')) closeAssetModal();
    else if ($('incidentDrawer').classList.contains('open')) closeIncidentDrawer();
  });
}

function setConnection(ok, text) {
  const cb = $('connBadge');
  if (cb) {
    cb.className = 'badge ' + (ok ? 'badge-resolved' : 'badge-critical');
    cb.textContent = ok ? '在线' : '后端断开';
  }
}

function applyRoute() {
  const { view, id, params } = parseHash();
  if (view === 'runbooks') {
    history.replaceState(null, '', '#knowledge');
    state.kbTab = 'search';
    switchView('knowledge', { skipHash: true });
    setTimeout(scrollToRunbooks, 80);
    return;
  }
  const v = VALID_VIEWS.includes(view) ? view : 'incidents';
  if (v === 'knowledge') state.kbTab = 'search';
  if (v === 'incidents') {
    $('statusFilter').value = params.status || '';
    $('sevFilter').value = params.sev || '';
    $('q').value = params.q || '';
    state.clusterFilter = params.cluster || '';
    state.dateFilter = params.date || '';
    state.incSort = params.sort || 'last_seen_at';
    state.incOrder = params.order || 'desc';
  }
  switchView(v, { skipHash: true });
  const num = id ? parseInt(id, 10) : NaN;
  if (!isNaN(num)) {
    if (v === 'incidents') openIncident(num, false);
    else if (v === 'remediation') openPlan(num);
    else if (v === 'reports') openReport(num);
  } else if (v === 'incidents' && state.incidentId) {
    closeIncidentDrawer();
  }
}

async function init() {
  bindNav();
  bindGlobalKeys();
  renderIntegrations();
  document.querySelectorAll('.modal').forEach((el) => {
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
  });

  try { applyNavCollapsed(); document.querySelectorAll('.nav-item').forEach((el) => { const l = el.querySelector('.label'); if (l) el.title = l.textContent.trim(); }); } catch (e) {}
  const gateOk = await authGate();
  if (!gateOk) return;

  applyRoute();
  window.addEventListener('hashchange', () => applyRoute());
  let _graphResizeTimer = null;
  window.addEventListener('resize', () => {
    if (state.view !== 'graph') return;
    clearTimeout(_graphResizeTimer);
    _graphResizeTimer = setTimeout(() => loadGraph().catch(() => {}), 200);
  });

  try {
    await refreshAll();
    loadRunbooks().catch(() => {});
    jget('/assets/summary').then((s) => { $('navAssets').textContent = s.total; }).catch(() => {});
    setConnection(true, '本地运行中');
    jget('/settings/public').then((s) => {
      state.publicSettings = s;
      const eb = $('envBadge');
      if (eb) {
        eb.textContent = s.data_mode === 'demo' ? 'DEMO 数据' : 'LIVE 数据';
        eb.className = 'badge ' + (s.data_mode === 'demo' ? 'badge-warning' : 'badge-resolved');
      }
      state.operator = s.operator || 'user';
      const ob = $('operatorBadge');
      if (ob) ob.textContent = '操作人 ' + (state.session && state.session.name ? (state.session.name + (state.session.role ? '（' + state.session.role + '）' : '')) : state.operator);
    }).catch(() => {
      const eb = $('envBadge');
      if (eb) { eb.textContent = 'DEMO 数据'; eb.className = 'badge badge-warning'; }
      const ob = $('operatorBadge');
      if (ob) ob.textContent = '操作人 ' + (state.session && state.session.name ? (state.session.name + (state.session.role ? '（' + state.session.role + '）' : '')) : 'user');
    });
  } catch (e) {
    setConnection(false, '后端未连接');
    $('inc_rows').innerHTML = `<tr><td colspan="4"><div class="empty"><div class="big">加载失败</div><div class="hint">${esc(e.message)}，请确认后端已启动。</div></div></td></tr>`;
  }

  // 30s 心跳：后端断开/恢复即时反映到连接状态
  let down = false;
  setInterval(async () => {
    try {
      await jget('/health');
      if (down) { down = false; toast('后端连接已恢复'); }
      setConnection(true, '本地运行中');
    } catch (e) {
      if (!down) { down = true; toast('后端连接中断，请检查服务是否存活', true); }
      setConnection(false, '后端未连接');
    }
  }, 30000);
}

document.addEventListener('DOMContentLoaded', init);


/* ---------------- 运维指令 ---------------- */
let opsCommands = [];
let opsCurrentTpl = null;
const OPS_RISK_META = { low: ['低危', 'badge-resolved'], medium: ['中危', 'badge-warning'], high: ['高危', 'badge-critical'] };
const OPS_STATUS_META = {
  pending_approval: ['待审批', 'badge-warning'], running: ['执行中', 'badge-info'],
  succeeded: ['成功', 'badge-resolved'], failed: ['失败', 'badge-critical'], rejected: ['已驳回', 'badge-muted'],
};
function opsRiskBadge(r) { const m = OPS_RISK_META[r] || [r, 'badge-muted']; return `<span class="badge ${m[1]}">${esc(m[0])}</span>`; }
function opsStatusBadge(s) { const m = OPS_STATUS_META[s] || [s, 'badge-muted']; return `<span class="badge ${m[1]}">${esc(m[0])}</span>`; }

async function loadOps() {
  try {
    const [c, r] = await Promise.all([jget('/ops/commands'), jget('/ops/runs?limit=50')]);
    opsCommands = c.commands || [];
    renderOpsCommands();
    renderOpsRuns(r.runs || [], r.total || 0);
  } catch (e) { toast('加载运维指令失败: ' + e.message, true); }
}

function renderOpsCommands() {
  $('ops_cmd_count').textContent = `共 ${opsCommands.length} 个模板`;
  $('ops_cmds').innerHTML = opsCommands.map((t) => {
    const ps = ((t.params || t.extra_vars || []).join(', ')) || '-';
    return `<tr>
      <td><strong>${esc(t.name || t.id)}</strong><div class="cell-sub mono">${esc(t.id)}</div></td>
      <td><span class="tag">${esc(t.type)}</span></td>
      <td class="muted">${esc(t.target_kind || 'host')}</td>
      <td>${opsRiskBadge(t.risk)}${t.readonly ? ' <span class="badge badge-muted">只读</span>' : ''}</td>
      <td class="muted">${esc(ps)}</td>
      <td class="mono muted" style="font-size:12px">${esc(t.command || t.playbook || '-')}</td>
      <td><button class="btn btn-sm" onclick="openOpsRun('${esc(t.id)}')">发起</button></td>
    </tr>`;
  }).join('');
}

function renderOpsRuns(runs, total) {
  $('ops_run_count').textContent = total ? `共 ${total} 条` : '';
  if (!runs.length) {
    $('ops_runs').innerHTML = '<tr><td colspan="6" class="muted" style="text-align:center;padding:20px">暂无执行记录，从上方模板点「发起」跑一条</td></tr>';
    return;
  }
  $('ops_runs').innerHTML = runs.map((x) => {
    const act = [`<button class="btn btn-sm" onclick="openOpsDetail(${x.id})">详情</button>`];
    if (x.status === 'pending_approval') {
      if (x.risk === 'high') {
        if (!(x.risk_approval || {}).sent) act.push(`<button class="btn btn-sm btn-primary" onclick="opsDemoApprove(${x.id})" title="演示闭环：未配置通知渠道时模拟 IM 审批">模拟 IM 审批</button>`);
        else act.push('<span class="muted" style="font-size:12px">待 IM 审批</span>');
      } else {
        act.push(`<button class="btn btn-sm btn-primary" onclick="opsApprove(${x.id})">通过</button>`);
        act.push(`<button class="btn btn-sm" onclick="opsReject(${x.id})">驳回</button>`);
      }
    }
    return `<tr>
      <td class="mono muted">#${x.id}</td>
      <td><strong>${esc(x.name)}</strong> <span class="tag">${esc(x.type)}</span> ${opsRiskBadge(x.risk)}${x.simulated ? ' <span class="badge badge-muted" title="演示模拟执行器输出">模拟</span>' : (x.executor === 'local_ansible' ? ' <span class="badge badge-info" title="本机 ansible-runner 真实执行 ansible-playbook">ansible-runner</span>' : ' <span class="badge badge-info">外部执行器</span>')}</td>
      <td class="mono">${esc(x.target)}</td>
      <td>${opsStatusBadge(x.status)}</td>
      <td class="muted" style="font-size:12px">${esc(x.requested_by || '-')} · ${fmtTimeTip(x.created_at)}</td>
      <td class="row-actions">${act.join(' ')}</td>
    </tr>`;
  }).join('');
}

function openOpsRun(tid) {
  const t = opsCommands.find((c) => c.id === tid);
  if (!t) { toast('模板不存在', true); return; }
  opsCurrentTpl = t;
  $('ops_run_title').textContent = `发起：${t.name || t.id}`;
  const ps = t.params || t.extra_vars || [];
  const kindLabel = t.target_kind === 'cluster' ? '集群名' : (t.target_kind === 'service' ? '服务名' : '主机名 / IP');
  const paramHtml = ps.map((name) => `<div class="field"><label for="ops_p_${esc(name)}">参数 ${esc(name)}（必填）</label><input id="ops_p_${esc(name)}" class="input" placeholder="如 ${name === 'service' ? 'nginx' : name === 'namespace' ? 'prod' : '值'}" autocomplete="off" /></div>`).join('');
  const riskHint = t.risk === 'low' ? '低危只读指令：提交后立即执行。'
    : t.risk === 'medium' ? '中危指令：提交后进入待审批，在列表点「通过」后执行。'
      : '高危指令：提交后发送 IM 审批链接（含确认页 + 审批人白名单），通过后才执行；未配置通知渠道时可点「模拟 IM 审批」。';
  $('ops_run_body').innerHTML = `
    <div class="kv"><span>类型 <span class="tag">${esc(t.type)}</span> · 目标 <span class="mono">${esc(t.target_kind || 'host')}</span></span><span>${opsRiskBadge(t.risk)}${t.readonly ? ' <span class="badge badge-muted">只读</span>' : ''}</span></div>
    <div class="kv"><span class="mono" style="font-size:12px">${esc(t.command || t.playbook || '-')}</span></div>
    <div class="muted" style="font-size:12px;margin:8px 0 12px">${esc(t.description || '')}${riskHint}${t.risk==='high' && !t.readonly ? ' <b>R2 高危写操作必须填写关联事件 ID。</b>' : ''}</div>
    <div class="field"><label for="ops_target">目标（${kindLabel}，禁止空格与 shell 符号）</label><input id="ops_target" class="input" placeholder="${t.target_kind === 'cluster' ? '如 prod-k8s' : '如 web-01'}" autocomplete="off" /></div>
    ${paramHtml}
    <div class="field"><label for="ops_incident">关联事件 ID${t.risk==='high' && !t.readonly ? '（R2 必填）' : '（可选）'}</label><input id="ops_incident" class="input" placeholder="如 1" autocomplete="off" /></div>
    <div class="field"><label style="display:flex;gap:8px;align-items:center"><input id="ops_dry_run" type="checkbox" /> dry-run（仅预检/渲染，不执行）</label></div>`;
  $('ops_run_submit').textContent = t.risk === 'low' ? '立即执行' : '提交审批';
  $('opsRunModal').classList.add('show');
  setTimeout(() => { const el = $('ops_target'); if (el) el.focus(); }, 30);
}
function closeOpsRunModal() { $('opsRunModal').classList.remove('show'); opsCurrentTpl = null; }

async function submitOpsRun() {
  const t = opsCurrentTpl;
  if (!t) return;
  const target = ($('ops_target').value || '').trim();
  if (!target) { toast('请填写目标', true); return; }
  const params = {};
  for (const name of (t.params || t.extra_vars || [])) {
    const el = $('ops_p_' + name);
    params[name] = el ? el.value.trim() : '';
  }
  const body = { template_id: t.id, target, params };
  const inc = ($('ops_incident').value || '').trim();
  if (inc) body.incident_id = parseInt(inc, 10);
  body.dry_run = !!($('ops_dry_run') && $('ops_dry_run').checked);
  if (t.risk === 'high' && !t.readonly && !body.dry_run && !body.incident_id) { toast('R2 高危写操作必须填写关联事件 ID', true); return; }
  try {
    const run = await jjson('/ops/runs', 'POST', body);
    closeOpsRunModal();
    if (run.status === 'succeeded') toast(`指令 #${run.id} 执行成功`);
    else if (run.status === 'dry_run') toast(`指令 #${run.id} dry-run 完成（未执行）`);
    else if (run.status === 'pending_approval') toast(`指令 #${run.id} 已提交，待审批`);
    else toast(`指令 #${run.id} 状态：${run.status}`);
    await loadOps();
    openOpsDetail(run.id);
  } catch (e) { toast('提交失败: ' + (e.message || e), true); }
}

function closeOpsDetail() { $('opsDetailModal').classList.remove('show'); }

async function openOpsDetail(id) {
  $('ops_detail_title').textContent = `执行详情 #${id}`;
  $('ops_detail_body').innerHTML = '加载中...';
  $('opsDetailModal').classList.add('show');
  try {
    const x = await jget('/ops/runs/' + id);
    $('ops_detail_title').innerHTML = `执行详情 #${x.id} · ${esc(x.name)}`;
    const ra = x.risk_approval || {};
    const pre = x.precheck_result || {};
    const preHtml = (pre.checks || []).map((c) => `<li>${c.status === 'pass' ? '✅' : '⚠️'} ${esc(c.name)}：${esc(c.detail || '')}</li>`).join('');
    let actions = '';
    if (x.status === 'pending_approval') {
      if (x.risk === 'high') {
        actions = ra.sent
          ? `<div class="muted" style="margin-top:10px">高危指令：审批消息已通过通知渠道发送（${esc(ra.channel || '-')}），请在 IM 中点击签名链接审批。</div>`
          : `<div class="muted" style="margin-top:10px">高危指令：未配置通知渠道，演示环境可模拟 IM 审批。</div><button class="btn btn-primary btn-sm" style="margin-top:8px" onclick="opsDemoApprove(${x.id})">模拟 IM 审批通过（演示）</button>`;
      } else {
        actions = `<div style="margin-top:10px"><button class="btn btn-primary btn-sm" onclick="opsApprove(${x.id})">审批通过</button> <button class="btn btn-sm" onclick="opsReject(${x.id})">驳回</button></div>`;
      }
    }
    $('ops_detail_body').innerHTML = `
      <div class="kv"><span>状态 ${opsStatusBadge(x.status)} ${opsRiskBadge(x.risk)} ${x.readonly ? '<span class="badge badge-muted">只读</span>' : ''}</span><span>${x.simulated ? '<span class="badge badge-muted">演示模拟器</span>' : (x.executor === 'local_ansible' ? '<span class="badge badge-info">本机 ansible-runner（真实 ansible-playbook）</span>' : '<span class="badge badge-info">外部执行器</span>')}</span></div>
      <div class="kv"><span>目标 <span class="mono">${esc(x.target)}</span> · 类型 <span class="tag">${esc(x.type)}</span> · 模板 <span class="mono">${esc(x.template_id)}</span></span><span class="muted">发起 ${esc(x.requested_by || '-')} · ${fmtTimeTip(x.created_at)}</span></div>
      <div class="kv"><span class="muted">审批人 ${esc(x.approved_by || '-')} · 耗时 ${x.duration_ms != null ? x.duration_ms + 'ms' : '-'} · 退出码 ${x.exit_code != null ? x.exit_code : '-'}</span></div>
      ${x.rejected_reason ? `<div class="muted" style="margin-top:6px">驳回原因：${esc(x.rejected_reason)}</div>` : ''}
      <div class="ops-section-title">命令 / 模板</div>
      <pre class="ops-pre">${esc(x.command_rendered || '')}</pre>
      <div class="ops-section-title">预检（${esc(pre.status || '-')}）</div>
      <ul class="ops-precheck">${preHtml}</ul>
      ${ra.status ? `<div class="ops-section-title">高危审批</div><div class="muted" style="font-size:12px">审批状态：${esc(ra.status)} · 已发送：${ra.sent ? '是' : '否'}${ra.channel ? '（' + esc(ra.channel) + '）' : ''}${ra.decided_by ? ' · 审批人：' + esc(ra.decided_by) : ''}${ra.demo ? ' · 演示模拟' : ''}${ra.comment ? ' · 备注：' + esc(ra.comment) : ''}</div>` : ''}
      ${actions}
      <div class="ops-section-title">输出</div>
      <pre class="ops-pre">${esc(x.output || '（尚未执行，无输出）')}</pre>`;
  } catch (e) {
    $('ops_detail_body').innerHTML = `<div class="muted">加载失败：${esc(e.message || String(e))}</div>`;
  }
}

async function opsApprove(id) {
  try {
    await jjson(`/ops/runs/${id}/approve`, 'POST', {});
    toast(`指令 #${id} 已通过并执行`);
    await loadOps(); openOpsDetail(id);
  } catch (e) { toast('审批失败: ' + (e.message || e), true); }
}
async function opsReject(id) {
  const reason = await openPrompt({ title: '驳回运维指令', message: `确认驳回指令 #${id}？驳回后不会执行。`, confirmText: '驳回', danger: true,
    input: { label: '驳回原因', required: true, placeholder: '如：变更窗口未到' } });
  if (reason === null) return;
  try {
    await jjson(`/ops/runs/${id}/reject`, 'POST', { reason });
    toast(`指令 #${id} 已驳回`);
    await loadOps(); openOpsDetail(id);
  } catch (e) { toast('驳回失败: ' + (e.message || e), true); }
}
async function opsDemoApprove(id) {
  try {
    await jjson(`/ops/runs/${id}/demo-approve`, 'POST', {});
    toast(`指令 #${id} 模拟 IM 审批通过并执行`);
    await loadOps(); openOpsDetail(id);
  } catch (e) { toast('演示审批失败: ' + (e.message || e), true); }
}


/* ---------------- 登录页（SSO + DEMO） ---------------- */
async function authFetch(path, opt) {
  const tok = localStorage.getItem('aiops_session');
  const headers = Object.assign({}, (opt && opt.headers) || {});
  if (tok) headers['Authorization'] = 'Bearer ' + tok;
  if (opt && opt.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  const r = await fetch(API + path, Object.assign({}, opt || {}, { headers }));
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.text()).slice(0, 200); } catch (e) { /* ignore */ }
    throw new Error(`HTTP ${r.status} ${detail}`);
  }
  return r.status === 204 ? null : r.json();
}
function applyRoleUi() {
  const role = (state.session && state.session.role) || 'admin';
  document.body.classList.toggle('role-nonadmin', role !== 'admin');
  document.body.classList.toggle('role-viewer', role === 'viewer');
}
function showLogin() { const el = $('loginScreen'); if (el) { el.classList.add('ready'); el.classList.remove('hidden'); } }
function hideLogin() { const el = $('loginScreen'); if (el) { el.classList.remove('ready'); el.classList.add('hidden'); } }
function _sessionTokenValid(tok) {
  try {
    const part = String(tok || '').split('.')[0];
    const payload = JSON.parse(atob(part.replace(/-/g, '+').replace(/_/g, '/')));
    return payload && payload.exp && payload.exp * 1000 > Date.now();
  } catch (e) { return false; }
}

async function authGate() {
  try {
    const params = new URLSearchParams(location.search);
    const ssoErr = params.get('sso_error');
    if (ssoErr) {
      showLogin();
      $('loginError').textContent = 'SSO 登录失败：' + ssoErr + '（请检查 SSO 配置或重试）';
    }
  } catch (e) { /* ignore */ }
  // 本地会话未过期时先隐藏遮罩，避免刷新时闪现登录页；后面 /auth/me 校验失败会再显示
  if (_sessionTokenValid(localStorage.getItem('aiops_session')) || localStorage.getItem('aiops_has_session') === '1') hideLogin();
  let cfg = null;
  try { cfg = await authFetch('/auth/config'); } catch (e) { return true; }  // 后端未起时交给后续错误提示
  if (!cfg || !cfg.login_page_enabled) { hideLogin(); return true; }
  state.ssoEnabled = !!cfg.sso_enabled;
  const label = $('loginSsoLabel');
  if (label) label.textContent = cfg.sso_enabled ? ('SSO 账号登录（' + (cfg.sso_provider || 'SSO') + '）') : 'SSO 账号登录';
  const btn = $('btnLoginSso');
  if (btn) btn.disabled = false;
  const hint = $('loginSsoHint');
  if (hint) {
    hint.style.display = cfg.sso_enabled ? 'none' : '';
    hint.textContent = 'SSO 登录暂未开通，Demo 请使用开发模式登录';
  }
  const aw = $('loginAdminWrap');
  if (aw) aw.style.display = cfg.admin_login_enabled ? '' : 'none';
  try {
    const me = await authFetch('/auth/me');
    if (me && me.logged_in) {
      localStorage.setItem('aiops_has_session', '1');
      state.session = me;
      applyRoleUi();
      hideLogin();
      const lo = $('btnLogout');
      if (lo) lo.style.display = '';
      return true;
    }
  } catch (e) { /* ignore */ }
  localStorage.removeItem('aiops_has_session');
  showLogin();
  return false;
}

async function loginDemo() {
  $('loginError').textContent = '';
  try {
    const data = await authFetch('/auth/demo-login', { method: 'POST' });
    localStorage.setItem('aiops_session', data.token);
    localStorage.setItem('aiops_has_session', '1');
    state.session = { logged_in: true, name: data.name, role: data.role };
    applyRoleUi();
    hideLogin();
    const lo = $('btnLogout');
    if (lo) lo.style.display = '';
    await initAfterLogin();
    toast('已进入 DEMO 演示模式');
  } catch (e) {
    $('loginError').textContent = '进入演示模式失败：' + (e.message || e);
  }
}

async function loginAdmin() {
  $('loginError').textContent = '';
  const password = (($('adminPassword') && $('adminPassword').value) || '').trim();
  if (!password) { $('loginError').textContent = '请输入管理员密码'; return; }
  try {
    const data = await authFetch('/auth/admin-login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    });
    localStorage.setItem('aiops_session', data.token);
    localStorage.setItem('aiops_has_session', '1');
    state.session = { logged_in: true, name: data.name, role: data.role };
    applyRoleUi();
    hideLogin();
    const lo = $('btnLogout');
    if (lo) lo.style.display = '';
    const pw = $('adminPassword');
    if (pw) pw.value = '';
    await initAfterLogin();
    toast('已登录管理员');
  } catch (e) {
    $('loginError').textContent = '管理员登录失败：' + (e.message || e);
  }
}

async function initAfterLogin() {
  applyRoute();
  window.addEventListener('hashchange', () => applyRoute());
  let _graphResizeTimer2 = null;
  window.addEventListener('resize', () => {
    if (state.view !== 'graph') return;
    clearTimeout(_graphResizeTimer2);
    _graphResizeTimer2 = setTimeout(() => loadGraph().catch(() => {}), 200);
  });
  try {
    await refreshAll();
    loadRunbooks().catch(() => {});
    jget('/assets/summary').then((s) => { $('navAssets').textContent = s.total; }).catch(() => {});
    setConnection(true, '本地运行中');
    jget('/settings/public').then((s) => {
      state.publicSettings = s;
      const eb = $('envBadge');
      if (eb) {
        eb.textContent = s.data_mode === 'demo' ? 'DEMO 数据' : 'LIVE 数据';
        eb.className = 'badge ' + (s.data_mode === 'demo' ? 'badge-warning' : 'badge-resolved');
      }
      state.operator = s.operator || 'user';
      const ob = $('operatorBadge');
      if (ob) ob.textContent = '操作人 ' + (state.session && state.session.name ? (state.session.name + (state.session.role ? '（' + state.session.role + '）' : '')) : state.operator);
    }).catch(() => {
      const eb = $('envBadge');
      if (eb) { eb.textContent = 'DEMO 数据'; eb.className = 'badge badge-warning'; }
    });
  } catch (e) {
    setConnection(false, '后端未连接');
    $('inc_rows').innerHTML = `<tr><td colspan="4"><div class="empty"><div class="big">加载失败</div><div class="hint">${esc(e.message)}，请确认后端已启动。</div></div></td></tr>`;
  }
  let down = false;
  setInterval(async () => {
    try {
      await jget('/health');
      if (down) { down = false; toast('后端连接已恢复'); }
      setConnection(true, '本地运行中');
    } catch (e) {
      if (!down) { down = true; toast('后端连接中断，请检查服务是否存活', true); }
      setConnection(false, '后端未连接');
    }
  }, 30000);
}

function loginSso() {
  if (!state.ssoEnabled) {
    toast('SSO 登录暂未开通，Demo 请使用开发模式登录');
    return;
  }
  window.location.href = API + '/auth/sso/start';
}

async function logoutSession() {
  try { await authFetch('/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  localStorage.removeItem('aiops_session');
  localStorage.removeItem('aiops_has_session');
  state.session = null;
  location.hash = '';
  location.reload();
}


/* ---------------- 登录与 SSO 后台配置 ---------------- */
async function loadSsoConfig() {
  try {
    const c = await jget('/auth/sso-config');
    const b = $('sso_cfg_badge');
    b.textContent = c.enabled ? ('已配置 · ' + (c.source === 'db' ? '后台配置' : '环境变量')) : '未配置';
    b.className = 'badge ' + (c.enabled ? 'badge-resolved' : 'badge-muted');
    $('sso_provider').value = c.provider || '';
    $('sso_authorize_url').value = c.authorize_url || '';
    $('sso_token_url').value = c.token_url || '';
    $('sso_userinfo_url').value = c.userinfo_url || '';
    $('sso_client_id').value = c.client_id || '';
    $('sso_redirect_uri').value = c.redirect_uri || '';
    $('sso_scopes').value = c.scopes || '';
    $('sso_client_secret').value = '';
    $('sso_client_secret').placeholder = c.client_secret_set ? '已配置，留空不修改' : '未配置';
  } catch (e) {
    const b = $('sso_cfg_badge');
    if (b) { b.textContent = '加载失败'; b.className = 'badge badge-critical'; }
  }
}
let _llmClearKey = false;
async function loadLlmConfig() {
  try {
    const c = await jget('/settings/llm-config');
    const b = $('llm_cfg_badge');
    b.textContent = c.enabled ? ('已启用 · ' + (c.source === 'db' ? '后台配置' : '环境变量')) : ('未启用 · ' + (c.source === 'db' ? '后台配置' : '环境变量'));
    b.className = 'badge ' + (c.enabled ? 'badge-resolved' : 'badge-muted');
    $('llm_enabled').value = c.enabled ? 'true' : 'false';
    $('llm_provider').value = c.provider || '';
    $('llm_base_url').value = c.base_url || '';
    $('llm_model').value = c.model || '';
    $('llm_timeout').value = c.timeout || 20;
    $('llm_api_key').value = '';
    $('llm_api_key').placeholder = c.api_key_set ? '已配置，留空不修改' : '未配置（本地模型可留空）';
    _llmClearKey = false;
  } catch (e) {
    const b = $('llm_cfg_badge');
    if (b) { b.textContent = '加载失败'; b.className = 'badge badge-critical'; }
  }
}
function _llmFormBody() {
  const body = {
    enabled: $('llm_enabled').value === 'true',
    provider: $('llm_provider').value.trim(),
    base_url: $('llm_base_url').value.trim(),
    model: $('llm_model').value.trim(),
    timeout: parseInt($('llm_timeout').value, 10) || 20,
  };
  const key = $('llm_api_key').value.trim();
  if (key) body.api_key = key;
  if (_llmClearKey) body.clear_key = true;
  return body;
}
function clearLlmKey() {
  _llmClearKey = true;
  $('llm_api_key').value = '';
  $('llm_api_key').placeholder = '保存后清除已配置 Key';
  toast('保存后将清除 API Key');
}
async function saveLlmConfig() {
  try {
    const r = await jjson('/settings/llm-config', 'PUT', _llmFormBody());
    toast(r.enabled ? ('LLM 配置已保存并启用：' + r.model) : 'LLM 配置已保存（未启用，使用规则 + 模板降级）');
    await loadLlmConfig();
    loadSettings().catch(() => {});
  } catch (e) { toast('保存失败: ' + (e.message || e), true); }
}
async function testLlmConfig() {
  const el = $('llm_test_result');
  if (el) el.textContent = '测试中...';
  try {
    const r = await jjson('/settings/llm-config/test', 'POST', _llmFormBody());
    if (el) el.textContent = r.ok ? `✅ 连通成功 · ${r.model} · ${r.latency_ms}ms · 回复「${r.reply || ''}」` : `❌ 失败：${r.error}`;
    toast(r.ok ? 'LLM 连通测试通过' : ('LLM 连通测试失败: ' + r.error), !r.ok);
  } catch (e) {
    if (el) el.textContent = '❌ 测试失败：' + (e.message || e);
  }
}
async function saveSsoConfig() {
  const body = {
    provider: $('sso_provider').value.trim(),
    authorize_url: $('sso_authorize_url').value.trim(),
    token_url: $('sso_token_url').value.trim(),
    userinfo_url: $('sso_userinfo_url').value.trim(),
    client_id: $('sso_client_id').value.trim(),
    redirect_uri: $('sso_redirect_uri').value.trim(),
    scopes: $('sso_scopes').value.trim(),
  };
  const sec = $('sso_client_secret').value.trim();
  if (sec) body.client_secret = sec;
  try {
    const r = await jjson('/auth/sso-config', 'PUT', body);
    toast(r.enabled ? 'SSO 配置已保存，登录页已启用 SSO' : 'SSO 配置已保存（字段不完整，暂未启用）');
    loadSsoConfig();
  } catch (e) { toast('保存失败: ' + (e.message || e), true); }
}


/* ---------------- 访问统计（nginx access log） ---------------- */
async function loadTraffic() {
  const body = $('traffic_body');
  if (!body) return;
  const days = $('traffic_days') ? $('traffic_days').value : '7';
  body.innerHTML = '<div class="empty"><div class="big">加载中...</div></div>';
  try {
    const d = await jget('/analytics/traffic?days=' + encodeURIComponent(days));
    if (!d.available) {
      body.innerHTML = `<div class="empty"><div class="big">未找到访问日志</div><div class="hint">${esc(d.hint || d.error || '')}（ACCESS_LOG_PATH=${esc(d.path || '')}）</div></div>`;
      return;
    }
    const s = d.summary || {};
    const st = d.status || {};
    const daily = (d.daily || []).slice().reverse();
    const maxHour = Math.max(1, ...(d.hourly || [0]));
    const hourBars = (d.hourly || []).map((n, h) => `<div class="th-bar" title="${h}:00 · ${n} 次"><div style="height:${Math.round((n / maxHour) * 36) + (n ? 2 : 0)}px"></div><span>${h}</span></div>`).join('');
    body.innerHTML = `
      <div class="kpis" style="margin-bottom:14px">
        <div class="kpi"><div class="kpi-label">页面访问 PV</div><div class="kpi-value">${s.pv ?? 0}</div><div class="kpi-sub">GET / 成功（含 304）</div></div>
        <div class="kpi"><div class="kpi-label">独立访客 UV</div><div class="kpi-value">${s.uv ?? 0}</div><div class="kpi-sub">访问页面去重 IP · 全部请求 IP ${s.uv_all ?? 0}</div></div>
        <div class="kpi"><div class="kpi-label">API 请求</div><div class="kpi-value">${s.api ?? 0}</div><div class="kpi-sub">总请求 ${s.total ?? 0} · 静态资源 ${s.static ?? 0}</div></div>
        <div class="kpi"><div class="kpi-label">异常 / 限流</div><div class="kpi-value">${(s.err4 || 0) + (s.err5 || 0)}</div><div class="kpi-sub">4xx ${s.err4 || 0} · 5xx ${s.err5 || 0} · 429 ${st["429"] || 0}</div></div>
      </div>
      <div class="muted" style="font-size:12.5px;margin-bottom:12px">窗口 ${esc((d.window || {}).start || '')} ~ ${esc((d.window || {}).end || '')} · 首条请求 ${esc((d.window || {}).first_req || '-')} · 最近请求 ${esc((d.window || {}).last_req || '-')} · 脚本/爬虫 UA 请求 ${s.bot_reqs ?? 0} 次${(s.excluded_ips || []).length ? ' · 已排除 IP ' + esc((s.excluded_ips || []).join(', ')) + '（' + (s.excluded_reqs || 0) + ' 次请求）' : ''} · DEMO 登录成功 ${s.demo_login_ok ?? 0} / 限流 ${s.demo_login_429 ?? 0}</div>

      <div class="drawer-section" style="margin-top:0">
        <h4>按天趋势</h4>
        <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
          <table><thead><tr><th>日期</th><th>页面访问 PV</th><th>独立访客 UV</th><th>API 请求</th><th>总请求</th><th>4xx/5xx</th></tr></thead>
          <tbody>${daily.length ? daily.map((x) => `<tr><td class="mono">${esc(x.date)}</td><td>${x.pv}</td><td>${x.uv}</td><td>${x.api}</td><td>${x.total}</td><td>${x.errors}</td></tr>`).join('') : '<tr><td colspan="6" class="muted">窗口内无请求</td></tr>'}</tbody></table>
        </div>
      </div>

      <div class="drawer-section">
        <h4>24 小时请求分布 <span class="muted">（全部请求，窗口内合计）</span></h4>
        <div class="th-bars">${hourBars}</div>
      </div>

      <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div class="drawer-section" style="margin:0">
          <h4>访问路径 Top 10</h4>
          <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
            <table><thead><tr><th>方法 + 路径</th><th style="width:70px">次数</th></tr></thead>
            <tbody>${(d.top_paths || []).length ? d.top_paths.map((x) => `<tr><td class="mono" style="font-size:12px">${esc(x.path)}</td><td>${x.count}</td></tr>`).join('') : '<tr><td colspan="2" class="muted">暂无</td></tr>'}</tbody></table>
          </div>
        </div>
        <div class="drawer-section" style="margin:0">
          <h4>来源 IP Top 10</h4>
          <div class="table-wrap" style="border:1px solid var(--line);border-radius:8px">
            <table><thead><tr><th>IP</th><th style="width:60px">请求</th><th>UA</th></tr></thead>
            <tbody>${(d.top_ips || []).length ? d.top_ips.map((x) => `<tr><td class="mono">${esc(x.ip)}</td><td>${x.count}</td><td class="muted" style="font-size:11.5px">${x.bot ? '<span class="badge badge-muted">脚本</span> ' : ''}${esc(x.ua || '-')}</td></tr>`).join('') : '<tr><td colspan="3" class="muted">暂无</td></tr>'}</tbody></table>
          </div>
        </div>
      </div>

      <div class="drawer-section">
        <h4>状态码分布</h4>
        <div class="chips" style="margin-bottom:0">
          <span class="chip">2xx<b>${st["2xx"] ?? 0}</b></span><span class="chip">3xx<b>${st["3xx"] ?? 0}</b></span><span class="chip">4xx<b>${st["4xx"] ?? 0}</b></span><span class="chip">5xx<b>${st["5xx"] ?? 0}</b></span>
          <span class="chip">401<b>${st["401"] ?? 0}</b></span><span class="chip">403<b>${st["403"] ?? 0}</b></span><span class="chip">404<b>${st["404"] ?? 0}</b></span><span class="chip">429<b>${st["429"] ?? 0}</b></span>
        </div>
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="empty"><div class="big">访问统计加载失败</div><div class="hint">${esc(e.message || e)}</div></div>`;
  }
}

/* ---------------- 变更窗口 / 发布冻结 ---------------- */
async function loadChangeWindows() {
  try {
    const d = await jget('/change-windows');
    $('cw_status_meta').textContent = d.enforce_window ? '窗口强制：开（写操作须在 window 内）' : '窗口强制：关（freeze 始终生效）';
    $('cw_list').innerHTML = (d.windows || []).length ? d.windows.map((w) => `<tr>
      <td><strong>${esc(w.name)}</strong></td>
      <td>${w.kind === 'freeze' ? '<span class="badge badge-critical">发布冻结</span>' : '<span class="badge badge-info">变更窗口</span>'}</td>
      <td class="mono">${esc(w.scope)}</td>
      <td class="muted" style="font-size:12px">${fmtTimeTip(w.start_at)}</td>
      <td class="muted" style="font-size:12px">${fmtTimeTip(w.end_at)}</td>
      <td>${w.active ? '<span class="badge badge-warning">生效中</span>' : '<span class="badge badge-muted">未生效/已过期</span>'}</td>
      <td class="muted">${esc(w.reason || '-')}</td>
      <td><button class="btn btn-sm" onclick="delWindow(${w.id})">删除</button></td></tr>`).join('')
      : '<tr><td colspan="8" class="muted" style="text-align:center;padding:18px">暂无变更窗口 / 冻结</td></tr>';
  } catch (e) { /* 忽略 */ }
}
function openWindowModal() { $('cw_name').value = ''; $('cw_kind').value = 'freeze'; $('cw_scope').value = 'all'; $('cw_start').value = ''; $('cw_end').value = ''; $('cw_reason').value = ''; $('windowModal').classList.add('show'); }
function closeWindowModal() { $('windowModal').classList.remove('show'); }
function localInputToUtc(v) {
  if (!v) return '';
  const d = new Date(v);  // datetime-local 按浏览器本地时区解析
  if (isNaN(d.getTime())) return '';
  return d.toISOString().slice(0, 19);  // 提交 UTC（后端存 UTC-naive）
}
async function saveWindow() {
  const body = { name: $('cw_name').value.trim(), kind: $('cw_kind').value, scope: $('cw_scope').value.trim() || 'all',
    start_at: localInputToUtc($('cw_start').value), end_at: localInputToUtc($('cw_end').value), reason: $('cw_reason').value.trim() };
  if (!body.name || !body.start_at || !body.end_at) { toast('名称 / 起止时间必填', true); return; }
  try { await jjson('/change-windows', 'POST', body); closeWindowModal(); toast('已保存'); loadChangeWindows(); }
  catch (e) { toast('保存失败: ' + (e.message || e), true); }
}
async function delWindow(id) {
  const ok = await openPrompt({ title: '删除变更窗口', message: '确认删除该变更窗口 / 冻结？', confirmText: '删除', danger: true });
  if (ok === null) return;
  try { await jjson('/change-windows/' + id, 'DELETE'); toast('已删除'); loadChangeWindows(); } catch (e) { toast('删除失败: ' + (e.message || e), true); }
}

/* ---------------- SLO / SLA ---------------- */
function slaStatusBadge(st) {
  if (st === 'ok') return '<span class="badge badge-resolved">正常</span>';
  if (st === 'at_risk') return '<span class="badge badge-warning">风险</span>';
  return '<span class="badge badge-critical">违约</span>';
}
function _min(v) { return v == null ? '-' : (Math.round(v * 10) / 10) + ' 分钟'; }
function _pct(v) { return v == null ? '-' : v + '%'; }
function _pct1(v) { return v == null ? '-' : (Math.round(v * 10) / 10) + '%'; }
function _burn(v) { return v == null ? '-' : (Math.round(v * 10) / 10) + '×'; }
async function loadSla() {
  try {
    const d = await jget('/sla/overview?days=30');
    const o = d.overall;
    $('sla_avail').textContent = _pct1(o.availability_pct);
    $('sla_avail_sub').textContent = `目标 ≥${o.availability_target_pct}% · ${o.incidents} 个事件`;
    const slos = d.slos || [];
    const okSlos = slos.filter((x) => x.status === 'ok').length;
    const breached = slos.filter((x) => x.status === 'breached').length;
    const atRisk = slos.filter((x) => x.status === 'at_risk').length;
    $('sla_slo_ok').textContent = slos.length ? `${okSlos} / ${slos.length}` : '-';
    $('sla_slo_ok_sub').textContent = slos.length
      ? (okSlos === slos.length ? '全部达标'
        : [breached ? `违约 ${breached}` : '', atRisk ? `风险 ${atRisk}` : ''].filter(Boolean).join(' · '))
      : '未配置 SLO';
    $('sla_compliance').textContent = _pct1(o.sla_compliance_pct);
    $('sla_compliance_sub').textContent = `达标 ${o.sla_within || 0} / ${o.incidents} 个事件`;
    $('sla_budget').textContent = _pct1(o.budget_remaining_pct);
    $('sla_budget_sub').textContent = `燃烧率 ${_burn(o.burn_rate)} · 已用 ${Math.round(o.budget_consumed_minutes || 0)}/${Math.round(o.budget_minutes || 0)} 分钟`;
    $('sla_slo_meta').textContent = slos.length ? `共 ${slos.length} 个 SLO` : '';
    const slaMetric = (lbl, val, tgt, cls) => `<div class="sla-metric ${cls || ''}"><div class="lbl">${lbl}</div><div class="val">${val}</div><div class="tgt">${tgt}</div></div>`;
    $('sla_slos').innerHTML = slos.length ? slos.map((s) => {
      const availOk = s.availability_pct >= s.availability_target_pct;
      const burnCls = s.burn_rate >= 1 ? 'crit' : (s.burn_rate >= 0.75 ? 'warn' : 'ok');
      const svcLabel = (!s.service || s.service === '*') ? '全部服务' : s.service;
      return `<div class="sla-card">
        <div class="sla-card-head">
          <span class="name">${esc(s.name)}</span>
          <span class="svc">${esc(svcLabel)} · 窗口 ${s.window_days || 30} 天</span>
          <span class="spacer"></span>
          ${slaStatusBadge(s.status)}
          <button class="btn btn-sm" onclick="delSlo(${s.id})">删除</button>
        </div>
        <div class="sla-metrics">
          ${slaMetric('可用性', _pct1(s.availability_pct), `目标 ≥${s.availability_target_pct}%`, availOk ? 'ok' : 'crit')}
          ${slaMetric('MTTA', _min(s.mtta_avg_min), `目标 ≤${s.mtta_target_min} 分钟`, s.mtta_avg_min != null && s.mtta_avg_min <= s.mtta_target_min ? 'ok' : '')}
          ${slaMetric('MTTR', _min(s.mttr_avg_min), `目标 ≤${s.mttr_target_min} 分钟`, s.mttr_avg_min != null && s.mttr_avg_min <= s.mttr_target_min ? 'ok' : '')}
          ${slaMetric('SLA 达成率', _pct1(s.sla_compliance_pct), `达标 ${s.sla_within || 0} / ${s.incidents} 个事件`, '')}
          ${slaMetric('错误预算', _pct1(s.budget_remaining_pct), `燃烧率 ${_burn(s.burn_rate)}`, burnCls)}
        </div>
      </div>`;
    }).join('') : '<div class="empty"><div class="big">暂无 SLO</div><div class="hint">点右上角「新增 SLO」设置可用性 / MTTA / MTTR 目标</div></div>';
    const svcs = d.services || [];
    $('sla_svc_meta').textContent = svcs.length ? `共 ${svcs.length} 个服务` : '';
    $('sla_services').innerHTML = svcs.length ? svcs.map((s) => {
      const bar = Math.max(0, Math.min(100, Number(s.availability_pct) || 0));
      return `<tr>
      <td><strong>${esc(s.service)}</strong>${s.target_source === 'slo' ? ' <span class="badge badge-info">有 SLO</span>' : ''}</td>
      <td>${s.incidents} / ${s.resolved}</td>
      <td>${_min(s.mtta_avg_min)}</td>
      <td>${_min(s.mttr_avg_min)}</td>
      <td><span class="sla-bar"><i style="width:${bar}%"></i></span>${_pct1(s.availability_pct)}</td></tr>`;
    }).join('') : '<tr><td colspan="5" class="muted" style="text-align:center;padding:18px">窗口内无事件</td></tr>';
  } catch (e) { toast('加载 SLA 失败: ' + (e.message || e), true); }
}
function openSloModal() { $('slo_name').value = ''; $('slo_service').value = '*'; $('slo_target').value = '99.9'; $('slo_mtta').value = '5'; $('slo_mttr').value = '30'; $('slo_days').value = '30'; $('sloModal').classList.add('show'); }
function closeSloModal() { $('sloModal').classList.remove('show'); }
async function saveSlo() {
  const body = { name: $('slo_name').value.trim(), service: $('slo_service').value.trim() || '*',
    availability_target: parseFloat($('slo_target').value), mtta_target_min: parseInt($('slo_mtta').value, 10) || 5,
    mttr_target_min: parseInt($('slo_mttr').value, 10) || 30, window_days: parseInt($('slo_days').value, 10) || 30 };
  if (!body.name) { toast('请填写 SLO 名称', true); return; }
  try { await jjson('/slos', 'POST', body); closeSloModal(); toast('SLO 已保存'); loadSla(); }
  catch (e) { toast('保存失败: ' + (e.message || e), true); }
}
async function delSlo(id) {
  const ok = await openPrompt({ title: '删除 SLO', message: '确认删除该 SLO？', confirmText: '删除', danger: true });
  if (ok === null) return;
  try { await jjson('/slos/' + id, 'DELETE'); toast('已删除'); loadSla(); } catch (e) { toast('删除失败: ' + (e.message || e), true); }
}

/* ---------------- 定时巡检 ---------------- */
let _inspTemplates = [];
async function loadInspections() {
  try {
    const [p, r, c] = await Promise.all([jget('/inspections/plans'), jget('/inspections/runs?limit=50'), jget('/ops/commands')]);
    _inspTemplates = (c.commands || []).filter((t) => t.readonly);
    const plans = p.plans || [];
    $('insp_plan_meta').textContent = `共 ${plans.length} 个巡检计划`;
    $('insp_plans').innerHTML = plans.length ? plans.map((x) => `<tr>
      <td><strong>${esc(x.name)}</strong></td><td><span class="tag">${esc(x.template_id)}</span></td><td class="mono">${esc(x.target)}</td>
      <td>${esc((x.params || {}).threshold != null ? (x.params || {}).threshold + '%' : '90%')}</td>
      <td class="muted">${x.interval_minutes} 分钟</td><td class="muted" style="font-size:12px">${fmtTimeTip(x.last_run_at)}</td>
      <td><button class="btn btn-sm btn-primary" onclick="runInspPlan(${x.id})">立即执行</button> <button class="btn btn-sm" onclick="delInspPlan(${x.id})">删除</button></td></tr>`).join('')
      : '<tr><td colspan="7" class="muted" style="text-align:center;padding:18px">暂无巡检计划</td></tr>';
    const runs = r.runs || [];
    $('insp_runs').innerHTML = runs.length ? runs.map((x) => `<tr>
      <td class="muted" style="font-size:12px">${fmtTimeTip(x.created_at)}</td><td><strong>${esc(x.plan_name)}</strong></td><td class="mono">${esc(x.target)}</td>
      <td>${x.status === 'ok' ? '<span class="badge badge-resolved">正常</span>' : (x.status === 'anomaly' ? '<span class="badge badge-critical">异常</span>' : '<span class="badge badge-critical">失败</span>')}</td>
      <td class="muted">${esc(x.summary || '-')}</td>
      <td>${x.incident_id ? `<a href="#incidents/${x.incident_id}" class="mono">#${x.incident_id}</a>` : '-'}</td></tr>`).join('')
      : '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">暂无巡检记录</td></tr>';
  } catch (e) { toast('加载巡检失败: ' + (e.message || e), true); }
}
async function openInspModal() {
  try {
    if (!_inspTemplates.length) {
      const c = await jget('/ops/commands');
      _inspTemplates = (c.commands || []).filter((t) => t.readonly);
    }
  } catch (e) { /* ignore */ }
  $('insp_name').value = ''; $('insp_target').value = ''; $('insp_threshold').value = '90'; $('insp_interval').value = '60';
  $('insp_template').innerHTML = _inspTemplates.map((t) => `<option value="${esc(t.id)}">${esc(t.name || t.id)}（${esc(t.type)}）</option>`).join('');
  renderInspParams();
  $('inspModal').classList.add('show');
}
function closeInspModal() { $('inspModal').classList.remove('show'); }
function renderInspParams() {
  const t = _inspTemplates.find((x) => x.id === $('insp_template').value);
  const ps = t ? (t.params || t.extra_vars || []) : [];
  $('insp_params').innerHTML = ps.map((name) => `<div class="field"><label>参数 ${esc(name)}（必填）</label><input id="insp_p_${esc(name)}" class="input" autocomplete="off" /></div>`).join('');
}
async function saveInspPlan() {
  const t = _inspTemplates.find((x) => x.id === $('insp_template').value);
  if (!t) { toast('请选择模板', true); return; }
  const params = { threshold: parseFloat($('insp_threshold').value) || 90 };
  for (const name of (t.params || t.extra_vars || [])) {
    const el = $('insp_p_' + name);
    params[name] = el ? el.value.trim() : '';
  }
  const body = { name: $('insp_name').value.trim() || (t.name || t.id), template_id: t.id, target: $('insp_target').value.trim(),
    params, interval_minutes: parseInt($('insp_interval').value, 10) || 60 };
  if (!body.target) { toast('请填写目标', true); return; }
  try { await jjson('/inspections/plans', 'POST', body); closeInspModal(); toast('巡检计划已创建'); loadInspections(); }
  catch (e) { toast('保存失败: ' + (e.message || e), true); }
}
async function runInspPlan(id) {
  try {
    const r = await jjson(`/inspections/plans/${id}/run`, 'POST', {});
    toast(`巡检完成：${r.status === 'ok' ? '正常' : '异常'} · ${r.summary || ''}`);
    loadInspections();
  } catch (e) { toast('执行失败: ' + (e.message || e), true); }
}
async function delInspPlan(id) {
  const ok = await openPrompt({ title: '删除巡检计划', message: '确认删除该巡检计划？', confirmText: '删除', danger: true });
  if (ok === null) return;
  try { await jjson('/inspections/plans/' + id, 'DELETE'); toast('已删除'); loadInspections(); } catch (e) { toast('删除失败: ' + (e.message || e), true); }
}
async function runDueInspections() {
  try { const r = await jjson('/inspections/run-due', 'POST', {}); toast(`已运行 ${r.count || 0} 个到期巡检`); loadInspections(); }
  catch (e) { toast('执行失败: ' + (e.message || e), true); }
}

/* ---------------- 知识检索 ---------------- */
const KB_TYPE_LABEL = { runbook: ['Runbook', 'badge-resolved'], incident: ['历史事件', 'badge-warning'], report: ['AI 报告', 'badge-info'], ops_run: ['运维指令', 'badge-muted'] };
const KB_TYPES = ['runbook', 'incident', 'report', 'ops_run'];
function applyKbTab(name) {
  state.kbTab = ['search', 'ai'].includes(name) ? name : 'search';
  document.querySelectorAll('#kbTabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === state.kbTab));
  document.querySelectorAll('#view-knowledge .tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'kb-tab-' + state.kbTab));
}
function toggleKbRunbooks(force) {
  const on = typeof force === 'boolean' ? force : !state.kbRbOpen;
  state.kbRbOpen = on;
  const body = $('kb_rb_body');
  if (body) body.style.display = on ? '' : 'none';
  const c = $('kb_rb_caret');
  if (c) c.textContent = on ? '▾' : '▸';
  if (on) loadRunbooks().catch(() => {});
}
function scrollToRunbooks() {
  toggleKbRunbooks(true);
  const el = $('kb-tab-runbooks');
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
function switchKbTab(name) {
  if (name === 'runbooks') { scrollToRunbooks(); return; }
  applyKbTab(name);
  if (state.kbTab === 'ai') { renderKbAi(); setTimeout(() => { const el = $('kb_ai_q'); if (el) el.focus(); }, 40); }
  else setTimeout(() => { const el = $('kb_q'); if (el) el.focus(); }, 40);
}
function refreshKbTab() {
  loadRunbooks().catch(() => {});
  if ((state.kbTab || 'search') === 'ai') renderKbAi();
  else loadKnowledge();
}
function openRunbooks() {
  switchView('knowledge');
  loadRunbooks().catch(() => {});
  setTimeout(scrollToRunbooks, 80);
}
function openKnowledge() {
  state.kbTab = 'search';
  switchView('knowledge');
  applyKbTab('search');
  setTimeout(() => { const el = $('kb_q'); if (el) el.focus(); }, 80);
}
function renderKbTypes() {
  const el = $('kb_types');
  if (!el) return;
  const rs = state.kbResults || [];
  if (!rs.length) { el.innerHTML = ''; return; }
  const counts = {};
  rs.forEach((x) => { counts[x.type] = (counts[x.type] || 0) + 1; });
  const cur = state.kbType || '';
  const chips = [`<div class="chip clickable ${cur === '' ? 'active' : ''}" onclick="setKbType('')">全部<b>${rs.length}</b></div>`];
  KB_TYPES.forEach((t) => {
    if (!counts[t]) return;
    const m = KB_TYPE_LABEL[t] || [t];
    chips.push(`<div class="chip clickable ${cur === t ? 'active' : ''}" onclick="setKbType('${t}')">${esc(m[0])}<b>${counts[t]}</b></div>`);
  });
  el.innerHTML = chips.join('');
}
function setKbType(t) {
  state.kbType = t || '';
  renderKbTypes();
  renderKbResults();
}
function renderKbResults() {
  const all = state.kbResults || [];
  const rs = (state.kbType || '') ? all.filter((x) => x.type === state.kbType) : all;
  $('kb_results').innerHTML = rs.length ? rs.map((x) => {
    const m = KB_TYPE_LABEL[x.type] || [x.type, 'badge-muted'];
    return `<div class="change-card" style="cursor:pointer" onclick="${x.link === '#runbooks' ? 'openRunbooks()' : `location.hash='${esc(x.link)}'`}">
      <div class="top"><span class="name">${esc(x.title)}</span><span class="badge ${m[1]}">${esc(m[0])}</span><span class="muted" style="font-size:12px">#${x.id} · score ${x.score}</span></div>
      <div class="muted" style="font-size:12.5px;margin-top:4px">${esc(x.snippet || '')}</div></div>`;
  }).join('') : '<div class="muted">没有匹配结果</div>';
}
async function loadKnowledge() {
  const q = ($('kb_q').value || '').trim();
  if (!q) { $('kb_results').innerHTML = '<div class="muted">输入关键词后回车搜索</div>'; $('kb_meta').textContent = ''; state.kbResults = []; renderKbTypes(); return; }
  $('kb_results').innerHTML = '<div class="muted">搜索中...</div>';
  try {
    const d = await jget('/knowledge/search?q=' + encodeURIComponent(q));
    $('kb_meta').textContent = `命中 ${d.total || 0} 条 · ${d.engine || ''}`;
    state.kbResults = d.results || [];
    state.kbType = '';
    renderKbTypes();
    renderKbResults();
  } catch (e) { $('kb_results').innerHTML = `<div class="muted">搜索失败：${esc(e.message || String(e))}</div>`; }
}

/* ---------------- 知识检索 · AI 问答 ---------------- */
async function askKnowledgeAI() {
  if (state.kbAiBusy) return;
  const el = $('kb_ai_q');
  const q = ((el && el.value) || '').trim();
  if (!q) return;
  state.kbAiBusy = true;
  const msgs = state.kbAiMessages || (state.kbAiMessages = []);
  const hist = msgs.slice(-6).map((m) => ({ role: m.role, content: m.content }));
  msgs.push({ role: 'user', content: q });
  if (el) el.value = '';
  renderKbAi();
  $('kb_ai_meta').textContent = 'AI 思考中…';
  try {
    const d = await jjson('/knowledge/chat', 'POST', { q, history: hist });
    if (d && d.ok) {
      msgs.push({ role: 'assistant', content: d.answer || '', citations: d.citations || [], engine: d.engine || '' });
    } else {
      msgs.push({ role: 'assistant', fallback: true,
        content: '大模型暂不可用（' + ((d && d.reason) || '未知原因') + '），以下为知识库检索结果：',
        results: (d && d.results) || [], citations: (d && d.citations) || [], engine: (d && d.engine) || '' });
    }
  } catch (e) {
    const msg = String((e && e.message) || e);
    const detail = msg.indexOf('503') >= 0 ? 'AI 问答未启用（需服务端 KB_AI_ENABLED=true）' : msg;
    msgs.push({ role: 'assistant', content: '请求失败：' + detail, fallback: true });
  }
  state.kbAiBusy = false;
  $('kb_ai_meta').textContent = '';
  renderKbAi();
}
function clearKbAi() {
  state.kbAiMessages = [];
  renderKbAi();
  const el = $('kb_ai_q'); if (el) el.focus();
}
function renderKbAi() {
  const el = $('kb_ai_msgs');
  if (!el) return;
  const msgs = state.kbAiMessages || [];
  if (!msgs.length) { el.innerHTML = '<div class="muted">输入问题后回车，例如：磁盘告警怎么处理</div>'; return; }
  el.innerHTML = msgs.map((m) => {
    if (m.role === 'user') {
      return `<div class="change-card" style="margin-bottom:8px"><div class="top"><span class="name">你</span></div><div style="margin-top:4px;white-space:pre-wrap">${esc(m.content)}</div></div>`;
    }
    const cites = (m.citations || []).length
      ? '<div style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px">' + m.citations.map((c) => {
          const mm = KB_TYPE_LABEL[c.type] || [c.type, 'badge-muted'];
          const click = c.link === '#runbooks' ? 'openRunbooks()' : `location.hash='${esc(c.link)}'`;
          return `<span class="chip clickable" title="${esc(c.title)}" onclick="${click}">[${c.index}] ${esc(mm[0])} · ${esc(String(c.title || '').slice(0, 22))}</span>`;
        }).join('') + '</div>'
      : '';
    const fbResults = (m.fallback && (m.results || []).length)
      ? '<div style="margin-top:8px">' + m.results.map((x) => {
          const mm = KB_TYPE_LABEL[x.type] || [x.type, 'badge-muted'];
          const click = x.link === '#runbooks' ? 'openRunbooks()' : `location.hash='${esc(x.link)}'`;
          return `<div class="change-card" style="cursor:pointer;margin-top:6px" onclick="${click}"><div class="top"><span class="name">${esc(x.title)}</span><span class="badge ${mm[1]}">${esc(mm[0])}</span></div><div class="muted" style="font-size:12.5px;margin-top:4px">${esc(x.snippet || '')}</div></div>`;
        }).join('') + '</div>'
      : '';
    const tag = m.fallback ? '<span class="badge badge-warning">检索降级</span>' : '<span class="badge badge-info">AI 回答</span>';
    const engine = m.engine ? `<span class="muted" style="font-size:12px">${esc(m.engine)}</span>` : '';
    return `<div class="change-card" style="margin-bottom:8px"><div class="top"><span class="name">AI</span>${tag}${engine}</div><div style="margin-top:4px;white-space:pre-wrap">${esc(m.content)}</div>${cites}${fbResults}</div>`;
  }).join('');
  el.scrollTop = el.scrollHeight;
}

/* ---------------- 周期运行报告 ---------------- */
async function openPeriodicReport() {
  $('periodic_md').textContent = '加载中...';
  $('periodicModal').classList.add('show');
  try {
    const d = await jget('/reports/periodic?days=7');
    $('periodic_md').textContent = d.markdown || '';
  } catch (e) { $('periodic_md').textContent = '加载失败：' + (e.message || e); }
}
function closePeriodicReport() { $('periodicModal').classList.remove('show'); }

/* ---------------- 规则热编辑 & 模板报告 ---------------- */
function _ruleEls(kind) {
  return kind === 'rca'
    ? { ta: $('rca_rules_text'), badge: $('rca_rule_count') }
    : { ta: $('inhibit_rules_text'), badge: $('inhibit_rule_count') };
}

async function loadRuleFiles() {
  try {
    const d = await jget('/rules');
    for (const f of (d.files || [])) {
      const { ta, badge } = _ruleEls(f.kind);
      if (ta) ta.value = f.text || '';
      if (badge) badge.textContent = f.count + ' 条规则';
    }
  } catch (e) { toast('加载规则失败: ' + e.message, true); }
}

async function saveRuleFile(kind) {
  const ta = _ruleEls(kind).ta;
  if (!ta) return;
  const reason = ($(kind + '_reason')?.value || '').trim();
  const ticket = ($(kind + '_ticket')?.value || '').trim();
  try {
    const r = await jjson('/rules/' + kind, 'PUT', { text: ta.value, reason, ticket });
    toast(kind === 'rca' ? 'RCA 规则已保存并热加载（' + r.count + ' 条）' : '抑制规则已保存（' + r.count + ' 条）');
    await loadRuleFiles();
    await loadRuleVersions(kind);
  } catch (e) { toast('保存规则失败: ' + e.message, true); }
}

async function loadRuleVersions(kind) {
  const box = $(kind + '_versions');
  if (!box) return;
  box.innerHTML = '<div class="muted">版本加载中...</div>';
  try {
    const d = await jget('/rules/' + kind + '/versions?limit=10');
    const items = d.items || [];
    box.innerHTML = items.length ? items.map(v => `
      <div class="change-card" style="margin-top:8px">
        <div class="top"><span class="name">v${v.version} · ${esc(v.action)}</span><span class="muted" style="font-size:12px">${esc(v.actor||'-')} · ${fmtTime(v.created_at||'')}</span></div>
        <div class="muted" style="font-size:12px;margin:4px 0">${esc(v.reason||'(无原因)')}${v.ticket?' · '+esc(v.ticket):''} · ${esc(v.diff_summary||'')}</div>
        <div class="drawer-actions"><button class="btn btn-sm" onclick="rollbackRuleVersion('${kind}', ${v.version})">回滚到此版本</button></div>
      </div>`).join('') : '<div class="muted">暂无版本记录</div>';
  } catch (e) { box.innerHTML = '<div class="muted">版本加载失败：' + esc(e.message||String(e)) + '</div>'; }
}

async function rollbackRuleVersion(kind, version) {
  const reason = prompt('回滚原因（可选）', '规则回滚') || '';
  const ticket = prompt('工单/变更单（可选）', '') || '';
  try {
    await jjson('/rules/' + kind + '/rollback', 'POST', { version, reason, ticket });
    toast('规则已回滚到 v' + version);
    await loadRuleFiles();
    await loadRuleVersions(kind);
  } catch (e) { toast('回滚失败: ' + (e.message||e), true); }
}

async function genTemplateReport(kind) {
  try {
    toast('正在生成模板报告...');
    const r = await jjson('/ai/reports', 'POST', { type: kind, params: {} });
    await loadReports();
    await openReport(r.id);
  } catch (e) { toast('生成报告失败: ' + e.message, true); }
}

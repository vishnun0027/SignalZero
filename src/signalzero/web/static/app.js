/* SignalZero configuration UI. No build step, no dependencies.
 * All server data is inserted as text nodes, never as HTML. */
'use strict';

// ── Helpers ──────────────────────────────────────────────────────────────────

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'style') el.style.cssText = value; // CSSOM is allowed by the CSP; style attributes are not
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
    else if (key === 'value') el.value = value;
    else if (key === 'checked') el.checked = Boolean(value);
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function safeUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : '#';
}

function extLink(url, text) {
  return h('a', { href: safeUrl(url), target: '_blank', rel: 'noopener noreferrer' }, text);
}

class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

function detailText(data) {
  if (!data) return '';
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
  }
  return '';
}

async function api(method, path, body) {
  const options = { method, headers: {}, credentials: 'same-origin' };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (err) {
    throw new ApiError('Cannot reach the server. Check your connection.', 0, null);
  }
  let data = null;
  try { data = await response.json(); } catch (err) { /* empty or non-JSON body */ }
  if (response.status === 401 && !path.startsWith('/api/auth/')) {
    showLogin();
    throw new ApiError('Sign in required.', 401, data);
  }
  if (!response.ok) throw new ApiError(detailText(data) || `Request failed (HTTP ${response.status}).`, response.status, data);
  return data;
}

function toast(message, kind = 'ok') {
  const el = h('div', { class: `toast ${kind}` }, message);
  document.getElementById('toasts').append(el);
  setTimeout(() => el.remove(), kind === 'error' ? 8000 : 4000);
}

async function withBusy(button, fn) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = 'Working…';
  try {
    return await fn();
  } catch (err) {
    if (err.status !== 401) toast(err.message, 'error');
    return undefined;
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function relTime(iso) {
  if (!iso) return 'never';
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  const units = [[60, 'second', 1], [3600, 'minute', 60], [86400, 'hour', 3600], [604800, 'day', 86400], [Infinity, 'week', 604800]];
  const [, unit, size] = units.find(([limit]) => abs < limit);
  const value = Math.round(seconds / size);
  return new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' }).format(value, unit);
}

function fmtDate(iso) {
  return iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '';
}

function duration(run) {
  if (!run.started_at) return '';
  const end = run.finished_at ? new Date(run.finished_at) : new Date();
  const s = Math.max(0, Math.round((end - new Date(run.started_at)) / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

const STATUS_KIND = {
  succeeded: 'ok', delivered: 'ok', ready: 'info', ok: 'ok', not_modified: 'ok',
  running: 'info', queued: 'info', failed: 'err', error: 'err', interrupted: 'warn', skipped: 'warn',
  rejected: 'muted', empty: 'warn',
  emerging: 'info', growing: 'ok', mainstream: 'muted', false_positive: 'warn',
  breakthrough: 'ok', notable: 'info', incremental: 'muted',
};

function badge(text, kind) {
  return h('span', { class: `badge ${kind || STATUS_KIND[text] || ''}` }, String(text).replace(/_/g, ' '));
}

function score(value) {
  return value === null || value === undefined ? '' : Number(value).toFixed(1);
}

function pageHead(title, subtitle, ...actions) {
  return h('div', { class: 'page-head' },
    h('div', null, h('h1', null, title), subtitle ? h('p', { class: 'muted' }, subtitle) : null),
    actions.length ? h('div', { class: 'btn-row' }, actions) : null);
}

function resultBox(result) {
  return h('div', { class: `result ${result.ok ? 'ok' : 'err'}` },
    h('strong', null, result.message),
    result.details && result.details.length ? h('ul', null, result.details.map((d) => h('li', null, d))) : null);
}

// Tag editor for list settings.
function tagEditor(initial, placeholder) {
  let values = [...(initial || [])];
  const input = h('input', { type: 'text', placeholder: placeholder || 'Type and press Enter' });
  const box = h('div', { class: 'tags' });
  const listeners = [];
  const changed = () => listeners.forEach((fn) => fn());

  function render() {
    box.replaceChildren(...values.map((v, i) => h('span', { class: 'chip' }, v,
      h('button', { type: 'button', 'aria-label': `Remove ${v}`, onclick: () => { values.splice(i, 1); render(); changed(); } }, '×'))), input);
  }
  function addFromInput() {
    const parts = input.value.split(',').map((s) => s.trim()).filter(Boolean);
    for (const p of parts) if (!values.some((v) => v.toLowerCase() === p.toLowerCase())) values.push(p);
    input.value = '';
    render();
    input.focus();
    if (parts.length) changed();
  }
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); addFromInput(); }
    else if (e.key === 'Backspace' && !input.value && values.length) { values.pop(); render(); changed(); }
  });
  input.addEventListener('blur', () => { if (input.value.trim()) addFromInput(); });
  box.addEventListener('click', (e) => { if (e.target === box) input.focus(); });
  render();
  return {
    el: box,
    get value() { return input.value.trim() ? [...values, ...input.value.split(',').map((s) => s.trim()).filter(Boolean)] : [...values]; },
    onChange(fn) { listeners.push(fn); },
  };
}

// ── App shell ────────────────────────────────────────────────────────────────

const app = document.getElementById('app');
let refreshTimer = null;
let currentVersion = '';

function setRefresh(fn, ms) {
  clearInterval(refreshTimer);
  refreshTimer = fn ? setInterval(() => { if (!document.hidden) fn(); }, ms) : null;
}

function showLogin(passwordConfigured = true) {
  setRefresh(null);
  document.getElementById('topbar').hidden = true;
  const password = h('input', { type: 'password', id: 'password', autocomplete: 'current-password', required: true });
  const error = h('p', { class: 'error', hidden: true });
  const button = h('button', { class: 'btn', type: 'submit' }, 'Sign in');
  const form = h('form', {
    class: 'card',
    onsubmit: async (e) => {
      e.preventDefault();
      error.hidden = true;
      button.disabled = true;
      try {
        await api('POST', '/api/auth/login', { password: password.value });
        start();
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
        password.select();
      } finally {
        button.disabled = false;
      }
    },
  },
  h('div', { class: 'field' }, h('label', { for: 'password' }, 'Admin password'), password),
  error, button);
  if (!passwordConfigured) {
    form.replaceChildren(h('h2', null, 'Sign-in is not set up'),
      h('p', null, 'Set ADMIN_PASSWORD in the server\'s .env file and restart the app container.'));
  }
  app.replaceChildren(h('div', { class: 'login' },
    h('div', { class: 'brand' }, 'SignalZero'), form));
  if (passwordConfigured) password.focus();
}

const PAGES = { dashboard: renderDashboard, signals: renderSignals, papers: renderPapers, runs: renderRuns, settings: renderSettings };

async function route() {
  const [page, arg] = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('/');
  const render = PAGES[page] || renderDashboard;
  document.querySelectorAll('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.page === page));
  setRefresh(null);
  app.replaceChildren(h('p', { class: 'muted loading' }, 'Loading…'));
  try {
    await render(arg);
  } catch (err) {
    if (err.status === 401) return;
    app.replaceChildren(h('div', { class: 'card' }, h('h2', null, 'Something went wrong'), h('p', null, err.message),
      h('button', { class: 'btn ghost', onclick: route }, 'Try again')));
  }
}

async function start() {
  let state;
  try {
    state = await api('GET', '/api/auth/state');
  } catch (err) {
    app.replaceChildren(h('div', { class: 'card' }, h('h2', null, 'Server unavailable'), h('p', null, err.message)));
    return;
  }
  currentVersion = state.version;
  if (!state.authenticated) { showLogin(state.password_configured); return; }
  document.getElementById('topbar').hidden = false;
  route();
}

document.getElementById('logout').addEventListener('click', async () => {
  try { await api('POST', '/api/auth/logout', {}); } catch (err) { /* already signed out */ }
  showLogin();
});
window.addEventListener('hashchange', route);
document.addEventListener('DOMContentLoaded', start);

// ── Dashboard ────────────────────────────────────────────────────────────────

const TYPE_LABELS = {
  cross_field: 'Cross-field citations', vocab_drift: 'Vocabulary drift',
  convergent: 'Convergent research', hn_community: 'HackerNews traction',
};

function healthItem(title, state, detail) {
  return h('div', { class: 'tile health' }, h('span', { class: `dot ${state}` }),
    h('div', null, h('div', { class: 'title' }, title), h('div', { class: 'sub' }, detail)));
}

function jobRow(job, refresh) {
  const last = job.last_run;
  const active = job.active_run;
  let action;
  if (active) action = badge(active.status);
  else {
    action = h('button', {
      class: 'btn small ghost', type: 'button', disabled: Boolean(job.blocked_reason), title: job.blocked_reason || '',
      onclick: (e) => withBusy(e.currentTarget, async () => {
        const res = await api('POST', `/api/jobs/${job.name}/run`, {});
        toast(res.message, 'info');
        refresh();
      }),
    }, 'Run now');
  }
  return h('tr', null,
    h('td', null, h('div', { class: 'cell-title' }, job.label), h('div', { class: 'cell-sub' }, job.description)),
    h('td', null, last ? [badge(last.status), ' ', h('span', { class: 'muted small', title: fmtDate(last.finished_at) }, relTime(last.finished_at))] : h('span', { class: 'muted' }, 'Never run'),
      last && last.error ? h('div', { class: 'cell-sub' }, last.error.slice(0, 160)) : null),
    h('td', null, job.scheduled ? (job.next_run ? h('span', { title: fmtDate(job.next_run) }, relTime(job.next_run)) : h('span', { class: 'muted' }, job.blocked_reason ? 'Not configured' : 'Off')) : h('span', { class: 'muted' }, 'Manual only')),
    h('td', { class: 'num' }, action));
}

function tile(label, value, sub) {
  return h('div', { class: 'tile' }, h('div', { class: 'label' }, label), h('div', { class: 'value' }, value), h('div', { class: 'sub' }, sub || ''));
}

async function renderDashboard() {
  const s = await api('GET', '/api/status');
  const sig = s.signals;
  const p = s.papers;
  const worker = s.worker;
  const issues = s.issues.length
    ? h('ul', { class: 'issues' }, s.issues.map((i) => h('li', { class: `issue ${i.level}` }, h('span', { class: 'lvl' }, i.level), h('span', null, i.message))))
    : h('p', { class: 'muted' }, 'No problems found. Everything needed to read papers, detect signals and send alerts is set up.');

  app.replaceChildren(
    pageHead('Dashboard', `SignalZero ${s.version}`,
      h('button', { class: 'btn', type: 'button', onclick: (e) => withBusy(e.currentTarget, async () => {
        const res = await api('POST', '/api/jobs/pipeline/run', {});
        toast(res.message, 'info');
        renderDashboard();
      }) }, 'Run pipeline now')),
    h('div', { class: 'grid cols-4' },
      healthItem('Database', s.database.ok ? 'ok' : 'err', s.database.ok ? `pgvector ${s.database.pgvector || '?'} · schema ${s.database.schema}` : 'Unreachable'),
      healthItem('Worker', worker.ok ? 'ok' : 'err', worker.ok ? (worker.current_job ? `Running ${worker.current_job}` : `Idle · seen ${worker.age_seconds}s ago`) : (worker.seen ? `Last seen ${worker.age_seconds}s ago` : 'Never seen')),
      healthItem('AI provider', s.ai_configured ? 'ok' : 'err', s.ai_configured ? `${s.llm_24h.calls} calls today · ${s.llm_24h.failures} failed` : 'No API key'),
      healthItem('Alerts', s.delivery_channels.length ? 'ok' : 'warn', s.delivery_channels.length ? s.delivery_channels.join(' and ') : 'No channel')),
    h('div', { class: 'card' }, h('h2', null, 'Configuration'), issues),
    h('div', { class: 'grid cols-6' },
      tile('Emerging', sig.by_status.emerging, `${sig.new_7d} new in 7 days`),
      tile('Growing', sig.by_status.growing, ''),
      tile('Waiting for a brief', sig.waiting, ''),
      tile('Alerted', sig.alerted_7d, 'in the last 7 days'),
      tile('Papers', p.total, `${p.new_24h} added today`),
      tile('Citation graph', s.graph.citations, `${s.graph.works} papers`)),
    h('div', { class: 'card' }, h('h2', null, 'Signals by detector'),
      h('div', { class: 'grid cols-4' }, Object.entries(TYPE_LABELS).map(([k, label]) => tile(label, sig.by_type[k] || 0, '')))),
    h('div', { class: 'card' }, h('h2', null, 'Jobs'),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', null, 'Job'), h('th', null, 'Last run'), h('th', null, 'Next run'), h('th', null, ''))),
        h('tbody', null, s.jobs.map((j) => jobRow(j, renderDashboard))))),
      h('p', { class: 'muted small', style: 'margin:10px 0 0' }, `AI usage in the last 24 hours: ${s.llm_24h.calls} calls, ${Number(s.llm_24h.tokens).toLocaleString()} tokens.`)),
  );
  setRefresh(async () => { if (location.hash.startsWith('#/dashboard') || !location.hash) { try { await renderDashboard(); } catch (err) { /* keep last view */ } } }, 10000);
}

// ── Signals ──────────────────────────────────────────────────────────────────

const signalFilters = { status: '', type: '', q: '' };

function arxivLink(id) {
  return extLink(`https://arxiv.org/abs/${encodeURIComponent(id)}`, id);
}

function detailItems(d) {
  const rows = [];
  const add = (label, value) => { if (value !== undefined && value !== null && value !== '' && !(Array.isArray(value) && !value.length)) rows.push([label, value]); };
  add('Title', d.title || d.paper_title);
  add('Origin field', d.origin_field);
  add('Citing fields', (d.all_citing_fields || d.citing_fields || []).join(', '));
  add('Field spread', d.field_spread);
  add('Citations', d.total_citations !== undefined ? `${d.total_citations} (${d.influential_count ?? 0} influential)` : undefined);
  add('Z-score', d.z_score !== undefined ? Number(d.z_score).toFixed(2) : undefined);
  add('Term', d.term);
  add('Frequency', d.current_rel_freq !== undefined ? `${Number(d.current_rel_freq).toFixed(4)} (before: ${Number(d.mean_prior).toFixed(4)})` : undefined);
  add('Mentions today', d.count);
  add('Cluster size', d.cluster_size);
  add('Novelty', d.novelty_score !== undefined ? Number(d.novelty_score).toFixed(2) : undefined);
  add('HackerNews', d.points !== undefined ? `${d.points} points, ${d.comments ?? 0} comments` : undefined);
  if (d.hn_url) rows.push(['Discussion', extLink(d.hn_url, d.hn_title || d.hn_url)]);
  if (Array.isArray(d.papers)) rows.push(['Cluster', h('ul', null, d.papers.map((x) => h('li', null, arxivLink(x.arxiv_id), ' ', x.title)))]);
  return rows;
}

function signalRow(s, refresh) {
  const detail = h('tr', { hidden: true }, h('td', { colspan: 6 }, signalDetail(s, refresh)));
  const row = h('tr', { class: 'clickable', onclick: () => { detail.hidden = !detail.hidden; } },
    h('td', null, h('div', { class: 'cell-title' }, s.subject || `Signal ${s.id}`),
      s.brief ? h('div', { class: 'cell-sub truncate' }, s.brief.split('\n')[0]) : h('div', { class: 'cell-sub' }, s.attempts >= 3 ? 'No brief: analysis gave up' : 'Waiting for analysis')),
    h('td', null, TYPE_LABELS[s.type] || s.type),
    h('td', null, badge(s.status), s.assessment ? [' ', badge(s.assessment)] : null),
    h('td', { class: 'num conf' }, Number(s.confidence).toFixed(2)),
    h('td', { title: fmtDate(s.created_at) }, relTime(s.created_at)),
    h('td', null, s.notified_at ? h('span', { class: 'small', title: fmtDate(s.notified_at) }, 'Alerted') : ''));
  return [row, detail];
}

function signalDetail(s, refresh) {
  const status = h('select', { 'aria-label': 'Status' },
    ['emerging', 'growing', 'mainstream', 'false_positive'].map((v) => h('option', { value: v, selected: s.status === v }, v.replace('_', ' '))));
  const save = h('button', { class: 'btn small', type: 'button', onclick: (e) => withBusy(e.currentTarget, async () => {
    await api('PATCH', `/api/signals/${s.id}`, { status: status.value });
    toast('Status saved.');
    refresh();
  }) }, 'Save status');
  const again = h('button', { class: 'btn ghost small', type: 'button', onclick: (e) => withBusy(e.currentTarget, async () => {
    await api('POST', `/api/signals/${s.id}/reanalyse`, {});
    toast('Queued for a new brief in the next analysis run.');
    refresh();
  }) }, 'Write a new brief');
  const items = detailItems(s.trigger_details || {});
  return h('div', null,
    s.brief ? h('div', { class: 'brief' }, s.brief) : null,
    s.last_error ? h('p', { class: 'error' }, `Last analysis error: ${s.last_error}`) : null,
    h('dl', { class: 'kv' },
      h('dt', null, 'Papers'), h('dd', null, (s.paper_ids || []).flatMap((id, i) => (i ? [', ', arxivLink(id)] : [arxivLink(id)]))),
      items.flatMap(([k, v]) => [h('dt', null, k), h('dd', null, v instanceof Node ? v : String(v))])),
    h('div', { class: 'btn-row', style: 'margin-top:12px' }, status, save, again));
}

async function renderSignals() {
  let offset = 0;
  const body = h('tbody');
  const count = h('span', { class: 'muted small' });
  const more = h('button', { class: 'btn ghost', type: 'button', hidden: true }, 'Load more');

  async function load(reset) {
    if (reset) { offset = 0; body.replaceChildren(); }
    const params = new URLSearchParams({ limit: '50', offset: String(offset) });
    for (const [k, v] of Object.entries(signalFilters)) if (v !== '') params.set(k, v);
    const response = await fetch(`/api/signals?${params}`, { credentials: 'same-origin' });
    if (response.status === 401) { showLogin(); return; }
    if (!response.ok) throw new ApiError(`Request failed (HTTP ${response.status}).`, response.status, null);
    const rows = await response.json();
    const total = Number(response.headers.get('X-Total-Count') || rows.length);
    const refresh = () => load(true);
    rows.forEach((s) => body.append(...signalRow(s, refresh)));
    offset += rows.length;
    count.textContent = `${total} signal${total === 1 ? '' : 's'}`;
    more.hidden = offset >= total;
    if (!total) body.append(h('tr', null, h('td', { colspan: 6, class: 'empty' }, 'No signals match.')));
  }
  more.addEventListener('click', (e) => withBusy(e.currentTarget, () => load(false)));

  const status = h('select', { id: 'f-status', onchange: () => { signalFilters.status = status.value; load(true); } },
    [['', 'All'], ['emerging', 'Emerging'], ['growing', 'Growing'], ['mainstream', 'Mainstream'], ['false_positive', 'False positive']]
      .map(([v, label]) => h('option', { value: v, selected: signalFilters.status === v }, label)));
  const type = h('select', { id: 'f-type', onchange: () => { signalFilters.type = type.value; load(true); } },
    [['', 'All'], ...Object.entries(TYPE_LABELS)].map(([v, label]) => h('option', { value: v, selected: signalFilters.type === v }, label)));
  let timer;
  const search = h('input', { type: 'text', id: 'f-q', placeholder: 'Subject, term or brief', value: signalFilters.q,
    oninput: () => { clearTimeout(timer); timer = setTimeout(() => { signalFilters.q = search.value; load(true); }, 300); } });

  app.replaceChildren(
    pageHead('Signals', 'What the detectors found. Click a signal for its brief and evidence.'),
    h('div', { class: 'card' },
      h('div', { class: 'filters' },
        h('div', null, h('label', { for: 'f-status' }, 'Status'), status),
        h('div', null, h('label', { for: 'f-type' }, 'Detector'), type),
        h('div', { class: 'grow' }, h('label', { for: 'f-q' }, 'Search'), search),
        count),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', null, 'Signal'), h('th', null, 'Detector'), h('th', null, 'Status'), h('th', { class: 'num' }, 'Confidence'), h('th', null, 'Found'), h('th', null, ''))),
        body)),
      h('div', { class: 'btn-row', style: 'justify-content:center;margin-top:12px' }, more)));
  await load(true);
}

// ── Papers ───────────────────────────────────────────────────────────────────

let papersQuery = '';

async function renderPapers() {
  let offset = 0;
  const body = h('tbody');
  const count = h('span', { class: 'muted small' });
  const more = h('button', { class: 'btn ghost', type: 'button', hidden: true }, 'Load more');

  async function load(reset) {
    if (reset) { offset = 0; body.replaceChildren(); }
    const params = new URLSearchParams({ limit: '50', offset: String(offset) });
    if (papersQuery) params.set('q', papersQuery);
    const res = await api('GET', `/api/papers?${params}`);
    for (const p of res.papers) {
      const citations = p.s2_checked_at ? `${p.citation_count ?? 0} (${p.influential_citation_count ?? 0} influential)` : 'Not checked yet';
      body.append(h('tr', null,
        h('td', null, h('div', { class: 'cell-title' }, extLink(`https://arxiv.org/abs/${encodeURIComponent(p.arxiv_id)}`, p.title)),
          h('div', { class: 'cell-sub truncate' }, (p.authors || []).slice(0, 6).join(', '))),
        h('td', null, p.primary_category || ''),
        h('td', null, p.published_date || ''),
        h('td', { class: 'num' }, citations),
        h('td', { class: 'num' }, p.signals ? String(p.signals) : '')));
    }
    offset += res.papers.length;
    count.textContent = `${res.total} paper${res.total === 1 ? '' : 's'}`;
    more.hidden = offset >= res.total;
    if (!res.total) body.append(h('tr', null, h('td', { colspan: 5, class: 'empty' }, 'No papers match.')));
  }
  more.addEventListener('click', (e) => withBusy(e.currentTarget, () => load(false)));

  let timer;
  const search = h('input', { type: 'text', id: 'p-q', placeholder: 'Title, abstract or arXiv id', value: papersQuery,
    oninput: () => { clearTimeout(timer); timer = setTimeout(() => { papersQuery = search.value.trim(); load(true); }, 300); } });

  app.replaceChildren(
    pageHead('Papers', 'Papers read from arXiv, with citation counts from Semantic Scholar.'),
    h('div', { class: 'card' },
      h('div', { class: 'filters' }, h('div', { class: 'grow' }, h('label', { for: 'p-q' }, 'Search'), search), count),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', null, 'Paper'), h('th', null, 'Category'), h('th', null, 'Published'), h('th', { class: 'num' }, 'Citations'), h('th', { class: 'num' }, 'Signals'))),
        body)),
      h('div', { class: 'btn-row', style: 'justify-content:center;margin-top:12px' }, more)));
  await load(true);
}

// ── Settings forms ───────────────────────────────────────────────────────────

let settingsCache = null;

function timezoneList() {
  try { return Intl.supportedValuesOf('timeZone'); } catch (err) { return ['UTC']; }
}

function buildField(field, state) {
  const id = `f-${field.key}`;
  const wrap = h('div', { class: 'field' });
  const error = h('div', { class: 'error', hidden: true });
  let control;
  let read;

  if (field.type === 'bool') {
    const input = h('input', { type: 'checkbox', id, checked: field.value });
    control = h('label', { class: 'check', for: id }, input, field.label);
    read = () => input.checked;
    input.addEventListener('change', () => state.touch(field.key));
  } else if (field.type === 'list') {
    const editor = tagEditor(field.value, 'Type a topic and press Enter');
    control = editor.el;
    read = () => editor.value;
    editor.onChange(() => state.touch(field.key));
  } else if (field.secret) {
    const input = h('input', { type: 'password', id, autocomplete: 'new-password', spellcheck: 'false',
      placeholder: field.is_set ? `Saved (${field.hint}). Type to replace.` : (field.placeholder || 'Not set') });
    const clear = h('input', { type: 'checkbox' });
    control = h('div', null, input, field.is_set && field.source === 'saved'
      ? h('label', { class: 'check small', style: 'margin-top:6px' }, clear, 'Remove the saved value') : null);
    input.addEventListener('input', () => state.touch(field.key));
    clear.addEventListener('change', () => { input.disabled = clear.checked; state.touch(field.key); });
    read = () => (clear.checked ? '' : input.value);
    state.secretTyped[field.key] = () => clear.checked || input.value !== '';
  } else {
    const attrs = { id, value: field.value ?? '', placeholder: field.placeholder || '', spellcheck: 'false' };
    if (field.type === 'int' || field.type === 'float') {
      Object.assign(attrs, { type: 'number', min: field.min ?? null, max: field.max ?? null, step: field.type === 'int' ? 1 : (field.max <= 1 ? 0.01 : 0.1) });
    } else {
      attrs.type = field.type === 'url' ? 'url' : 'text';
    }
    if (field.type === 'timezone') attrs.list = 'tz-list';
    const input = h('input', attrs);
    control = input;
    input.addEventListener('input', () => state.touch(field.key));
    read = () => {
      if (field.type === 'int' || field.type === 'float') return input.value === '' ? input.value : Number(input.value);
      return input.value;
    };
    if (field.type === 'timezone' && !document.getElementById('tz-list')) {
      document.body.append(h('datalist', { id: 'tz-list' }, timezoneList().map((z) => h('option', { value: z }))));
    }
  }

  const source = { saved: 'Saved here', env: 'From .env', default: 'Default', error: 'Unreadable' }[field.source] || field.source;
  const meta = h('div', { class: 'field-meta' },
    h('span', { class: `badge ${field.source === 'saved' ? 'info' : field.source === 'error' ? 'err' : ''}` }, source),
    field.source === 'saved' ? h('button', { class: 'link-btn', type: 'button', onclick: () => state.reset(field.key) },
      field.secret ? 'Use .env or default' : 'Reset to default') : null);

  if (field.type === 'bool') wrap.append(h('div', { class: 'field-head' }, control, meta));
  else wrap.append(h('div', { class: 'field-head' }, h('label', { for: id }, field.label), meta), control);
  if (field.help) wrap.append(h('div', { class: 'help' }, field.help));
  if (field.type !== 'bool' && !field.secret && field.default !== null && field.default !== undefined && field.default !== '' && !(Array.isArray(field.default) && !field.default.length)) {
    wrap.append(h('div', { class: 'help' }, `Default: ${Array.isArray(field.default) ? field.default.join(', ') : field.default}`));
  }
  wrap.append(error);
  state.readers[field.key] = read;
  state.errors[field.key] = (msg) => {
    wrap.classList.toggle('invalid', Boolean(msg));
    error.textContent = msg || '';
    error.hidden = !msg;
  };
  return wrap;
}

function groupForm(group, onSaved) {
  const state = {
    readers: {}, errors: {}, secretTyped: {}, dirty: new Set(),
    touch(key) { this.dirty.add(key); saveBtn.disabled = false; },
    async reset(key) {
      await save({ [key]: null }, `Reset ${group.fields.find((f) => f.key === key).label}.`);
    },
    changes(forTest = false) {
      const out = {};
      for (const f of group.fields) {
        if (f.secret) {
          if (this.secretTyped[f.key] && this.secretTyped[f.key]()) out[f.key] = this.readers[f.key]();
        } else if (forTest || this.dirty.has(f.key)) {
          out[f.key] = this.readers[f.key]();
        }
      }
      return out;
    },
  };
  const result = h('div');
  const saveBtn = h('button', { class: 'btn', type: 'submit', disabled: true }, 'Save');

  async function save(values, message) {
    Object.values(state.errors).forEach((fn) => fn(null));
    try {
      const res = await api('PUT', `/api/settings/${group.key}`, { values });
      toast(message || `${group.label} saved.`);
      onSaved(res.group);
    } catch (err) {
      if (err.status === 422 && err.data && err.data.errors) {
        for (const [key, msg] of Object.entries(err.data.errors)) (state.errors[key] || (() => {}))(msg);
        toast('Some values need fixing.', 'error');
      } else if (err.status !== 401) {
        toast(err.message, 'error');
      }
    }
  }

  const fields = group.fields.map((f) => buildField(f, state));
  const testBtn = group.test ? h('button', { class: 'btn ghost', type: 'button', onclick: (e) => withBusy(e.currentTarget, async () => {
    result.replaceChildren(h('p', { class: 'muted small' }, 'Testing…'));
    try {
      result.replaceChildren(resultBox(await api('POST', `/api/settings/${group.key}/test`, { values: state.changes(true) })));
    } catch (err) {
      if (err.status === 422 && err.data && err.data.errors) {
        for (const [key, msg] of Object.entries(err.data.errors)) (state.errors[key] || (() => {}))(msg);
      }
      result.replaceChildren(resultBox({ ok: false, message: err.message }));
    }
  }) }, 'Test connection') : null;

  return h('form', {
    class: 'card', novalidate: true,
    onsubmit: (e) => {
      e.preventDefault();
      const values = state.changes();
      if (!Object.keys(values).length) { toast('Nothing changed.', 'info'); return; }
      withBusy(saveBtn, () => save(values));
    },
  },
  h('h2', null, group.label), h('p', { class: 'muted' }, group.description),
  fields,
  h('div', { class: 'btn-row' }, saveBtn, testBtn),
  result);
}

async function loadSettings() {
  settingsCache = (await api('GET', '/api/settings')).groups;
  return settingsCache;
}

async function renderSettings(selected) {
  const groups = (await loadSettings()).filter((g) => g.page === 'settings');
  const current = groups.find((g) => g.key === selected) || groups[0];
  const holder = h('div');
  const show = (group) => holder.replaceChildren(groupForm(group, (updated) => show(updated)));
  show(current);
  app.replaceChildren(
    pageHead('Settings', 'Changes apply to the next job without a restart. Values from .env are used until you save your own.'),
    h('div', { class: 'split' },
      h('nav', { class: 'side-nav', 'aria-label': 'Settings sections' },
        groups.map((g) => h('a', { href: `#/settings/${g.key}`, class: g.key === current.key ? 'active' : '' }, g.label))),
      holder));
}

// ── Runs ─────────────────────────────────────────────────────────────────────

let runsJob = '';

async function renderRuns() {
  const body = h('tbody');
  const open = new Set();

  async function load() {
    const res = await api('GET', `/api/runs?limit=100${runsJob ? `&job=${encodeURIComponent(runsJob)}` : ''}`);
    body.replaceChildren();
    for (const r of res.runs) {
      const details = h('tr', { hidden: !open.has(r.id) }, h('td', { colspan: 7 }, h('pre', null, JSON.stringify(r.stats, null, 2))));
      const row = h('tr', { class: 'clickable', onclick: () => { details.hidden = !details.hidden; if (details.hidden) open.delete(r.id); else open.add(r.id); } },
        h('td', { class: 'num' }, r.id), h('td', null, r.job), h('td', null, r.trigger), h('td', null, badge(r.status)),
        h('td', { title: fmtDate(r.started_at || r.queued_at) }, relTime(r.started_at || r.queued_at)),
        h('td', null, duration(r)),
        h('td', null, r.error ? h('span', { class: 'small', title: r.error }, r.error.slice(0, 140)) : ''));
      body.append(row, details);
    }
    if (!res.runs.length) body.append(h('tr', null, h('td', { colspan: 7, class: 'empty' }, 'No runs yet.')));
    const active = res.runs.some((r) => r.status === 'queued' || r.status === 'running');
    setRefresh(active ? () => load().catch(() => {}) : null, 4000);
  }

  const job = h('select', { id: 'runs-job', onchange: () => { runsJob = job.value; load(); } },
    [['', 'All jobs'], ['pipeline', 'Full pipeline'], ['ingest', 'Read papers'], ['detect', 'Detect'], ['analyse', 'Analyse'], ['digest', 'Weekly digest'], ['purge', 'Clean up']]
      .map(([v, label]) => h('option', { value: v, selected: runsJob === v }, label)));

  app.replaceChildren(
    pageHead('Runs', 'Job history. Click a run to see its statistics.',
      h('button', { class: 'btn ghost', type: 'button', onclick: (e) => withBusy(e.currentTarget, load) }, 'Refresh')),
    h('div', { class: 'card' },
      h('div', { class: 'filters' }, h('div', null, h('label', { for: 'runs-job' }, 'Job'), job)),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', { class: 'num' }, '#'), h('th', null, 'Job'), h('th', null, 'Trigger'), h('th', null, 'Status'), h('th', null, 'Started'), h('th', null, 'Duration'), h('th', null, 'Error'))),
        body))));
  await load();
}

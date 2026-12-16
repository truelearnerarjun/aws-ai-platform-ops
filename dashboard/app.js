// AI Ops Console. Static ES modules, no build step.
import { api, ApiError, MOCK, opsKey, onKeyChange } from './api.js';
import { renderMarkdown } from './markdown.js';
import { mountArch, setDemoLive, setApiLive, traceSteps } from './arch.js';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const EVENTS_EVERY = 10_000;
const STATUS_EVERY = 30_000;
const RUN_EVERY = 4_000;

const TYPES = [
  ['plan_review', 'Plan review'],
  ['drift', 'Drift'],
  ['incident', 'Incident'],
  ['remediation', 'Remediation'],
  ['deploy', 'Deploy'],
  ['demo', 'Demo'],
  ['chat', 'ChatOps'],
];
const TYPE_LABEL = Object.fromEntries(TYPES);
const SEVERITIES = ['info', 'low', 'medium', 'high', 'critical'];
const SEV_LABEL = { info: 'Info', low: 'Low', medium: 'Medium', high: 'High', critical: 'Critical' };

const state = {
  status: null,
  statusAt: 0,
  apiOk: null,
  events: [],
  eventsLoaded: false,
  filter: 'all',
  expanded: new Set(),
  key: opsKey.get(),
  chat: { messages: [], busy: false, remaining: null },
  chaosBusy: false,
  demoPending: null, // { action, since }
  run: null,
};

/* ---------- formatting ---------- */

function pad(n) { return String(n).padStart(2, '0'); }

function clock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h > 0 ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

function ago(isoString) {
  const t = Date.parse(isoString);
  if (Number.isNaN(t)) return '';
  const d = Date.now() - t;
  if (d < 45_000) return 'just now';
  if (d < 3_600_000) return `${Math.round(d / 60_000)} min ago`;
  if (d < 86_400_000) return `${Math.round(d / 3_600_000)} h ago`;
  const days = Math.round(d / 86_400_000);
  return days === 1 ? 'yesterday' : `${days} days ago`;
}

const timeFmt = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
const fullFmt = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
const dayFmt = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' });

function dayLabel(date) {
  const today = new Date();
  const y = new Date(); y.setDate(today.getDate() - 1);
  if (date.toDateString() === today.toDateString()) return 'Today';
  if (date.toDateString() === y.toDateString()) return 'Yesterday';
  return dayFmt.format(date);
}

function prettyModel(id) {
  const m = String(id || '').match(/claude-([a-z]+)-(\d+)-(\d+)/i);
  if (!m) return String(id || 'Unknown');
  return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}.${m[3]}`;
}

function money(n) {
  if (typeof n !== 'number' || Number.isNaN(n)) return '?';
  return `$${n.toFixed(n >= 100 ? 0 : 2)}`;
}

function setText(el, text) { if (el && el.textContent !== text) el.textContent = text; }

function h(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k.startsWith('data-') || k.startsWith('aria-') || k === 'role' || k === 'id' || k === 'type' || k === 'href' || k === 'title' || k === 'hidden') node.setAttribute(k, v === true ? '' : v);
    else node[k] = v;
  }
  kids.flat().forEach((c) => { if (c != null && c !== false) node.append(c); });
  return node;
}

function icon(id, cls = 'ic') {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('class', cls);
  s.setAttribute('aria-hidden', 'true');
  const u = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  u.setAttribute('href', `#${id}`);
  s.append(u);
  return s;
}

/* ---------- tooltips for aria-disabled controls ---------- */

const tip = $('#tip');
let tipFor = null;

function showTip(target) {
  const text = target.getAttribute('aria-disabled') === 'true' ? target.dataset.tip : '';
  if (!text) { hideTip(); return; }
  tipFor = target;
  tip.textContent = text;
  tip.hidden = false;
  target.setAttribute('aria-describedby', 'tip');
  const r = target.getBoundingClientRect();
  const tw = tip.offsetWidth;
  const th = tip.offsetHeight;
  let left = r.left + r.width / 2 - tw / 2;
  left = Math.max(8, Math.min(left, window.innerWidth - tw - 8));
  let top = r.top - th - 8;
  if (top < 8) top = r.bottom + 8;
  tip.style.left = `${left + window.scrollX}px`;
  tip.style.top = `${top + window.scrollY}px`;
}

function hideTip() {
  if (tipFor) tipFor.removeAttribute('aria-describedby');
  tipFor = null;
  tip.hidden = true;
}

document.addEventListener('pointerover', (e) => {
  const t = e.target.closest('[data-tip]');
  if (t) showTip(t); else if (tipFor) hideTip();
});
document.addEventListener('focusin', (e) => {
  const t = e.target.closest('[data-tip]');
  if (t) showTip(t); else hideTip();
});
document.addEventListener('focusout', hideTip);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideTip(); });
window.addEventListener('scroll', () => { if (tipFor) hideTip(); }, { passive: true });

function gate(el, reason) {
  if (!el) return;
  if (reason) {
    el.setAttribute('aria-disabled', 'true');
    el.dataset.tip = reason;
  } else {
    el.removeAttribute('aria-disabled');
    delete el.dataset.tip;
  }
  if (tipFor === el) showTip(el);
}

const blocked = (el) => el.getAttribute('aria-disabled') === 'true';

/* ---------- status header ---------- */

function demoState() {
  const d = state.status && state.status.demo;
  if (!d) return null;
  return d;
}

function renderStatus() {
  const s = state.status;
  const demo = demoState();
  const pill = $('#stat-demo');
  const link = $('#demo-link');
  const waiting = state.apiOk === false ? 'Unavailable' : 'Checking';

  if (state.demoPending) {
    pill.dataset.state = 'pending';
    setText($('#demo-word'), state.demoPending.action === 'up' ? 'Launching' : 'Tearing down');
  } else if (!demo) {
    pill.dataset.state = 'unknown';
    setText($('#demo-word'), s ? 'Unknown' : waiting);
  } else {
    pill.dataset.state = demo.up ? 'up' : 'down';
    setText($('#demo-word'), demo.up ? 'Up' : 'Parked');
  }
  if (demo && demo.up && demo.url) {
    const href = /^https?:\/\//i.test(demo.url) ? demo.url : null;
    link.hidden = !href;
    if (href) link.href = href;
  } else {
    link.hidden = true;
  }
  tickCountdown();

  // Pipeline
  const p = s && s.pipeline;
  const pp = $('#stat-pipeline');
  if (p && p.latest) {
    const st = String(p.latest.status || 'Unknown');
    pp.dataset.state = /succeed/i.test(st) ? 'ok' : /fail|stop|cancel/i.test(st) ? 'bad' : /progress|running/i.test(st) ? 'busy' : 'unknown';
    setText($('#pipeline-value'), st.replace(/([a-z])([A-Z])/g, '$1 $2'));
    const commit = p.latest.commit ? String(p.latest.commit).slice(0, 7) : '';
    setText($('#pipeline-extra'), [commit, p.latest.started_at ? ago(p.latest.started_at) : ''].filter(Boolean).join(', '));
    pp.title = `${p.name || 'Pipeline'}${p.latest.started_at ? `, started ${fullFmt.format(new Date(p.latest.started_at))}` : ''}`;
  } else {
    pp.dataset.state = 'unknown';
    setText($('#pipeline-value'), s ? 'No runs yet' : waiting);
    setText($('#pipeline-extra'), '');
  }

  // Budget
  const b = s && s.budget;
  const bb = $('#stat-budget');
  if (b && typeof b.limit === 'number' && b.limit > 0) {
    setText($('#budget-value'), `${money(b.actual)} of ${money(b.limit)}`);
    const pct = Math.min(100, (Number(b.actual) / b.limit) * 100);
    const fc = Math.min(100, (Number(b.forecast) / b.limit) * 100);
    $('#budget-bar').style.width = `${pct}%`;
    const fcEl = $('#budget-fc');
    fcEl.hidden = !(b.forecast > 0);
    fcEl.style.left = `${fc}%`;
    bb.dataset.state = b.actual >= b.limit ? 'bad' : b.forecast > b.limit ? 'warn' : 'ok';
    bb.title = `Actual ${money(b.actual)}, forecast ${money(b.forecast)} by month end, budget ${money(b.limit)}`;
  } else {
    setText($('#budget-value'), s ? 'Not reported' : waiting);
    $('#budget-bar').style.width = '0';
    $('#budget-fc').hidden = true;
  }

  // Models
  const m = s && s.models;
  if (m) {
    setText($('#models-value'), m.fast === m.deep ? prettyModel(m.fast) : `${prettyModel(m.fast)} and ${prettyModel(m.deep)}`);
    $('#stat-models').title = `Fast: ${m.fast}\nDeep: ${m.deep}`;
  } else {
    setText($('#models-value'), waiting);
  }

  // Auto-remediation
  const auto = $('#stat-auto');
  if (s && typeof s.auto_remediate === 'boolean') {
    auto.dataset.state = s.auto_remediate ? 'on' : 'off';
    setText($('#auto-value'), s.auto_remediate ? 'On' : 'Off');
    auto.title = s.auto_remediate
      ? 'Allow-listed actions run when Claude is at least 70% confident'
      : 'Claude recommends actions; a human applies them';
  } else if (!s) {
    setText($('#auto-value'), waiting);
  }

  setDemoLive(state.demoPending ? null : demo ? !!demo.up : null);
  renderDemoPanel();
  updateGates();
}

function tickCountdown() {
  const demo = demoState();
  const el = $('#demo-countdown');
  if (demo && demo.up && demo.expires_at && !state.demoPending) {
    const left = Date.parse(demo.expires_at) - Date.now();
    setText(el, left > 0 ? `${clock(left)} left` : 'Shutting down');
  } else if (state.demoPending) {
    setText(el, clock(Date.now() - state.demoPending.since));
  } else {
    setText(el, '');
  }
  const ds = $('#demo-state-left');
  if (ds && demo && demo.expires_at) {
    const left = Date.parse(demo.expires_at) - Date.now();
    setText(ds, left > 0 ? clock(left) : '0:00');
  }
}

/* ---------- API health banner ---------- */

function setApiOk(ok, err) {
  const prev = state.apiOk;
  state.apiOk = ok;
  const banner = $('#api-banner');
  banner.hidden = ok;
  if (!ok && err) console.warn('Ops API call failed:', err.status ?? '', err.message);
  if (!ok) {
    setText($('#api-banner-text'), state.eventsLoaded || state.status
      ? 'Showing the last data received. Retrying every 30 seconds.'
      : `${err && err.message ? err.message : 'No response.'} Retrying every 30 seconds.`);
  }
  setApiLive(ok);
  if (prev !== ok) updateGates();
}

/* ---------- gating of protected actions ---------- */

function updateGates() {
  const key = state.key;
  const apiDown = state.apiOk === false;
  const demo = demoState();
  const demoUp = !!(demo && demo.up);
  const pending = state.demoPending;
  const noKey = 'Add an operator key first';

  // Chaos
  let chaosReason = null;
  if (apiDown) chaosReason = 'The Ops API is unreachable';
  else if (!key) chaosReason = 'Add an operator key to inject chaos';
  else if (pending) chaosReason = 'Wait for the demo build to finish';
  else if (!demoUp) chaosReason = 'Launch the demo environment first';
  else if (!state.eventsLoaded) chaosReason = 'Waiting for the event timeline to load';
  else if (state.chaosBusy) chaosReason = 'Sending';
  gate($('#chaos-go'), chaosReason);

  const why = $('#chaos-why');
  if (!apiDown && !pending && state.status && !demoUp) {
    why.hidden = false;
    setText(why, 'Chaos needs a running demo service. Launch the demo environment below; it is ready in about 5 minutes and shuts itself down on a timer.');
  } else if (apiDown) {
    why.hidden = false;
    setText(why, 'The Ops API is not responding, so chaos and demo controls are paused.');
  } else {
    why.hidden = true;
  }

  // Demo
  gate($('#demo-up'), apiDown ? 'The Ops API is unreachable' : !key ? 'Add an operator key to launch the demo' : pending ? 'A demo build is already running' : null);
  gate($('#demo-down'), apiDown ? 'The Ops API is unreachable' : !key ? 'Add an operator key to tear down the demo' : pending ? 'A demo build is already running' : !demoUp ? 'The demo environment is already down' : null);
  setText($('#demo-up'), demoUp ? 'Extend timer' : 'Launch demo');

  // Chat
  const chatReason = apiDown ? 'The Ops API is unreachable'
    : !key ? 'Add an operator key to chat'
      : state.chat.remaining === 0 ? 'The daily chat limit is used up'
        : state.chat.busy ? 'Waiting for the answer' : null;
  gate($('#chat-send'), chatReason);
  $$('#suggest .sugg').forEach((b) => gate(b, chatReason));
  const input = $('#chat-input');
  const inputLocked = apiDown || !key || state.chat.remaining === 0;
  input.readOnly = inputLocked;
  input.setAttribute('aria-disabled', inputLocked ? 'true' : 'false');
  input.placeholder = !key ? 'Add an operator key to ask questions'
    : state.chat.remaining === 0 ? 'Daily limit reached. Try again tomorrow.'
      : 'Ask about health, incidents, deploys or spend';
  $('#chat').dataset.locked = !key ? 'yes' : 'no';
  setText($('#chat-intro-text'), key
    ? 'Ask about health, the last incident, recent changes or spend. Claude picks the tools it needs.'
    : 'Chat is for operators: each answer calls Claude on Bedrock. Add an operator key to ask. Read-only visitors can still follow every event in the timeline.');
}

/* ---------- operator key dialog ---------- */

const dlg = $('#key-dialog');

function renderKeyButton() {
  const btn = $('#key-button');
  btn.dataset.on = state.key ? 'yes' : 'no';
  setText($('#key-button-text'), state.key ? 'Operator mode' : 'Add operator key');
  btn.setAttribute('aria-label', state.key ? 'Operator mode is on. Manage operator key' : 'Add operator key');
}

function openKeyDialog(message = '') {
  $('#key-input').value = '';
  setText($('#key-msg'), message);
  $('#key-forget').hidden = !state.key;
  if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
  $('#key-input').focus();
}

$('#key-button').addEventListener('click', () => openKeyDialog(MOCK ? 'Preview mode: any key works. Type "wrong" to see a rejection.' : ''));
$('#key-cancel').addEventListener('click', () => dlg.close());
$('#key-forget').addEventListener('click', () => {
  opsKey.clear();
  dlg.close();
  toastChat('Operator key removed from this tab.');
});

$('#key-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const value = $('#key-input').value.trim();
  if (!value) { setText($('#key-msg'), 'Enter the key first.'); return; }
  const save = $('#key-save');
  save.setAttribute('aria-busy', 'true');
  setText($('#key-msg'), 'Checking the key with the Ops API.');
  const previous = opsKey.get();
  opsKey.set(value);
  try {
    await api.authCheck();
    setText($('#key-msg'), 'Key accepted.');
    dlg.close();
  } catch (err) {
    if (previous) opsKey.set(previous); else opsKey.clear();
    setText($('#key-msg'), err.status === 401 || err.status === 403
      ? 'The Ops API rejected this key. Check the value in SSM at /aiops/ops-api-key.'
      : `Could not check the key: ${err.message}`);
  } finally {
    save.removeAttribute('aria-busy');
  }
});

onKeyChange((key) => {
  state.key = key;
  renderKeyButton();
  updateGates();
});

function handleAuthError(err) {
  // CloudFront/OAC signing failures also answer 403, but with {"Message": ...}, not {"error": ...}.
  if (err instanceof ApiError && (err.status === 401 || err.status === 403) && err.data && typeof err.data.error === 'string') {
    opsKey.clear();
    openKeyDialog('The Ops API rejected the saved key. Enter it again.');
    return true;
  }
  return false;
}

/* ---------- event timeline ---------- */

const cards = new Map(); // event_id -> { li, ev }

function chipCounts() {
  const counts = { all: state.events.length };
  TYPES.forEach(([t]) => { counts[t] = 0; });
  state.events.forEach((e) => { if (counts[e.type] != null) counts[e.type] += 1; });
  return counts;
}

function renderChips() {
  const wrap = $('#chips');
  const counts = chipCounts();
  const items = [['all', 'All'], ...TYPES];
  if (!wrap.childElementCount) {
    items.forEach(([t, label]) => {
      const b = h('button', { type: 'button', class: 'chip', 'data-type': t, 'aria-pressed': String(state.filter === t) },
        t === 'all' ? null : icon(`t-${t}`), h('span', { class: 'chip-l', text: label }), h('span', { class: 'chip-n' }));
      b.addEventListener('click', () => setFilter(t));
      wrap.append(b);
    });
    wrap.addEventListener('keydown', (e) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
      const btns = $$('.chip', wrap);
      const i = btns.indexOf(document.activeElement);
      if (i < 0) return;
      e.preventDefault();
      const n = e.key === 'Home' ? 0 : e.key === 'End' ? btns.length - 1 : (i + (e.key === 'ArrowRight' ? 1 : -1) + btns.length) % btns.length;
      btns[n].focus();
    });
  }
  $$('.chip', wrap).forEach((b) => {
    const t = b.dataset.type;
    b.setAttribute('aria-pressed', String(state.filter === t));
    setText($('.chip-n', b), String(counts[t] ?? 0));
    b.setAttribute('aria-label', `${t === 'all' ? 'All' : TYPE_LABEL[t]}, ${counts[t] ?? 0} events`);
  });
}

function setFilter(t) {
  state.filter = t;
  renderChips();
  renderEvents();
}

function facts(ev) {
  const d = ev.details && typeof ev.details === 'object' ? ev.details : {};
  const out = [];
  const add = (k, v) => { if (v != null && v !== '') out.push([k, String(v)]); };
  switch (ev.type) {
    case 'incident': {
      const a = d.analysis || {};
      add('Alarm', d.alarm && d.alarm.name);
      if (typeof a.confidence === 'number') add('Confidence', `${Math.round(a.confidence * 100)}%`);
      add('Recommended', a.recommended_action && a.recommended_action.replace(/_/g, ' '));
      add('Model', a.model && prettyModel(a.model));
      if (d.remediation) add('Remediation', `${d.remediation.action || ''} ${d.remediation.status || ''}`.trim());
      break;
    }
    case 'remediation':
      add('Action', d.action && d.action.replace(/_/g, ' '));
      add('Status', d.status);
      add('Detail', d.detail);
      break;
    case 'plan_review':
      add('Layer', d.layer);
      add('Verdict', d.verdict && d.verdict.replace(/_/g, ' '));
      add('Risk', d.risk_score != null ? `${d.risk_score} / 100` : null);
      if (d.counts) add('Plan', `+${d.counts.create ?? 0}  ~${d.counts.update ?? 0}  -${d.counts.delete ?? 0}  ±${d.counts.replace ?? 0}`);
      break;
    case 'drift':
      add('Layer', d.layer);
      add('Exit code', d.exit_code);
      add('Resources changed', d.changed);
      break;
    default:
      Object.entries(d).forEach(([k, v]) => {
        if (out.length < 4 && (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean')) add(k.replace(/_/g, ' '), v);
      });
  }
  return out;
}

function buildCard(ev) {
  const sev = SEVERITIES.includes(ev.severity) ? ev.severity : 'info';
  const type = TYPE_LABEL[ev.type] ? ev.type : 'chat';
  const detailId = `ev-d-${ev.event_id}`;
  const when = new Date(ev.created_at);
  const valid = !Number.isNaN(when.getTime());

  const head = h('button', { type: 'button', class: 'ev-head', 'aria-expanded': 'false', 'aria-controls': detailId },
    h('span', { class: 'ev-meta' },
      icon(`t-${type}`, 'ic ev-ic'),
      h('span', { class: 'ev-type', text: TYPE_LABEL[type] || ev.type }),
      h('span', { class: 'sev', 'data-sev': sev, text: SEV_LABEL[sev] }),
      h('span', { class: 'ev-src', text: ev.source || '' })),
    h('span', { class: 'ev-title', text: ev.title || '(untitled event)' }),
    icon('i-chev', 'ic ev-chev'));

  const detail = h('div', { class: 'ev-detail', id: detailId, hidden: true });
  const f = facts(ev);
  if (f.length) {
    const dl = h('dl', { class: 'facts' });
    f.forEach(([k, v]) => dl.append(h('div', {}, h('dt', { text: k }), h('dd', { text: v }))));
    detail.append(dl);
  }
  detail.append(renderMarkdown(ev.summary || '_No summary._', { headingBase: 4 }));
  if (ev.details && typeof ev.details === 'object' && Object.keys(ev.details).length) {
    const raw = h('details', { class: 'raw' }, h('summary', { text: 'Raw details' }), h('pre', {}, h('code', { text: JSON.stringify(ev.details, null, 2) })));
    detail.append(raw);
  }
  detail.append(h('p', { class: 'ev-foot', text: `${valid ? fullFmt.format(when) : ev.created_at}, event ${ev.event_id}` }));

  head.addEventListener('click', () => toggleCard(ev.event_id));

  const li = h('li', { class: 'ev', 'data-id': ev.event_id, 'data-sev': sev, 'data-type': type },
    h('time', { class: 'ev-time', dateTime: ev.created_at, title: valid ? fullFmt.format(when) : '' },
      h('span', { class: 'ev-clock', text: valid ? timeFmt.format(when) : '' }),
      h('span', { class: 'ev-ago', 'data-ago': ev.created_at, text: ago(ev.created_at) })),
    h('span', { class: 'ev-dot', 'aria-hidden': 'true' }),
    h('div', { class: 'ev-body' }, head, detail));
  return li;
}

function toggleCard(id, force) {
  const c = cards.get(id);
  if (!c) return;
  const open = force ?? !state.expanded.has(id);
  if (open) state.expanded.add(id); else state.expanded.delete(id);
  $('.ev-head', c.li).setAttribute('aria-expanded', String(open));
  $('.ev-detail', c.li).hidden = !open;
  c.li.classList.toggle('open', open);
}

function renderEvents() {
  const list = $('#events');
  const empty = $('#events-empty');
  const visible = state.events.filter((e) => state.filter === 'all' || e.type === state.filter);

  const frag = document.createDocumentFragment();
  let lastDay = '';
  visible.forEach((ev) => {
    let c = cards.get(ev.event_id);
    if (!c) {
      c = { li: buildCard(ev), ev };
      cards.set(ev.event_id, c);
      if (state.expanded.has(ev.event_id)) toggleCard(ev.event_id, true);
    }
    const d = new Date(ev.created_at);
    const label = Number.isNaN(d.getTime()) ? '' : dayLabel(d);
    if (label && label !== lastDay) {
      frag.append(h('li', { class: 'ev-day', 'aria-hidden': 'true', text: label }));
      lastDay = label;
    }
    frag.append(c.li);
  });
  list.replaceChildren(frag);

  if (!state.eventsLoaded) {
    empty.hidden = false;
    empty.replaceChildren(h('p', { class: 'empty-t', text: state.apiOk === false ? 'Events could not be loaded.' : 'Loading events.' }),
      state.apiOk === false ? h('p', { text: 'The timeline fills in when the Ops API answers again.' }) : null);
  } else if (!visible.length) {
    empty.hidden = false;
    empty.replaceChildren(
      h('p', { class: 'empty-t', text: state.filter === 'all' ? 'No events yet.' : `No ${TYPE_LABEL[state.filter].toLowerCase()} events in the last 30 days.` }),
      h('p', { text: state.filter === 'all'
        ? 'Open a pull request to get an AI plan review, or launch the demo and inject a failure to start an incident.'
        : 'Pick another type above, or All to see everything.' }),
    );
  } else {
    empty.hidden = true;
  }
}

function refreshAgo() {
  $$('[data-ago]').forEach((n) => setText(n, ago(n.dataset.ago)));
  const p = state.status && state.status.pipeline;
  if (p && p.latest) {
    const commit = p.latest.commit ? String(p.latest.commit).slice(0, 7) : '';
    setText($('#pipeline-extra'), [commit, p.latest.started_at ? ago(p.latest.started_at) : ''].filter(Boolean).join(', '));
  }
}

export function focusEvent(id) {
  if (!cards.has(id)) return;
  if (state.filter !== 'all' && cards.get(id).ev.type !== state.filter) setFilter('all');
  toggleCard(id, true);
  const c = cards.get(id);
  c.li.scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
  $('.ev-head', c.li).focus({ preventScroll: true });
}

/* ---------- data loading ---------- */

async function loadEvents() {
  let data;
  try {
    data = await api.events(100);
  } catch (err) {
    setApiOk(false, err);
    renderEvents();
    return;
  }
  const list = Array.isArray(data.events) ? data.events : [];
  list.forEach((e) => {
    if (typeof e.details === 'string') {
      try { e.details = JSON.parse(e.details); } catch { e.details = { raw: e.details }; }
    }
  });
  list.sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));
  // Rebuild cards whose content changed (rare: events are append-only).
  list.forEach((e) => {
    const c = cards.get(e.event_id);
    if (c && (c.ev.summary !== e.summary || c.ev.title !== e.title)) cards.delete(e.event_id);
  });
  state.events = list;
  const firstLoad = !state.eventsLoaded;
  state.eventsLoaded = true;
  setApiOk(true);
  if (firstLoad) updateGates();
  renderChips();
  renderEvents();
  if (state.run) evaluateRun();
}

async function loadStatus() {
  let s;
  try {
    s = await api.status();
  } catch (err) {
    setApiOk(false, err);
    renderStatus();
    return;
  }
  state.status = s;
  state.statusAt = Date.now();
  if (state.demoPending) {
    const up = !!(s.demo && s.demo.up);
    const wanted = state.demoPending.action === 'up';
    const changedSince = s.demo && s.demo.updated_at && Date.parse(s.demo.updated_at) > state.demoPending.since - 60_000;
    if ((up === wanted && (wanted ? changedSince : true)) || Date.now() - state.demoPending.since > 20 * 60_000) {
      const done = state.demoPending;
      state.demoPending = null;
      setText($('#demo-msg'), done.action === 'up' && up ? 'The demo environment is up.' : done.action === 'down' && !up ? 'The demo environment is down.' : 'The demo build did not change the state. Check CodeBuild aiops-demo.');
    }
  }
  setApiOk(true);
  renderStatus();
  if (state.run) evaluateRun();
}

async function loadHealth() {
  try {
    const hres = await api.health();
    if (hres && hres.version) setText($('#api-version'), `API ${hres.version}`);
  } catch { /* banner handled by other calls */ }
}

/* ---------- polling ---------- */

const timers = {};
const generations = {};

function schedule(name, fn, every) {
  clearTimeout(timers[name]);
  const gen = (generations[name] || 0) + 1;
  generations[name] = gen;
  const delay = () => (typeof every === 'function' ? every() : every);
  const loop = async () => {
    if (generations[name] !== gen) return;
    if (!document.hidden) await fn();
    if (generations[name] !== gen) return;
    timers[name] = setTimeout(loop, delay());
  };
  timers[name] = setTimeout(loop, delay());
}

function startPolling() {
  schedule('events', loadEvents, () => (state.run && !state.run.finished ? RUN_EVERY : EVENTS_EVERY));
  schedule('status', loadStatus, () => (state.demoPending ? 10_000 : state.run && !state.run.finished ? 5_000 : STATUS_EVERY));
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { loadEvents(); loadStatus(); }
});

$('#api-retry').addEventListener('click', () => { loadStatus(); loadEvents(); loadHealth(); });

setInterval(tickCountdown, 1000);
setInterval(refreshAgo, 30_000);

/* ---------- segmented controls ---------- */

function segValue(group) {
  const on = $('[aria-checked="true"]', group);
  return on ? Number(on.dataset.value) : null;
}

function wireSeg(group) {
  const btns = $$('[role="radio"]', group);
  const select = (b) => {
    btns.forEach((x) => { x.setAttribute('aria-checked', String(x === b)); x.tabIndex = x === b ? 0 : -1; });
  };
  btns.forEach((b) => {
    b.tabIndex = b.getAttribute('aria-checked') === 'true' ? 0 : -1;
    b.addEventListener('click', () => select(b));
    b.addEventListener('keydown', (e) => {
      const i = btns.indexOf(b);
      let n = null;
      if (e.key === 'ArrowRight' || e.key === 'ArrowDown') n = (i + 1) % btns.length;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') n = (i - 1 + btns.length) % btns.length;
      if (n != null) { e.preventDefault(); select(btns[n]); btns[n].focus(); }
    });
  });
}
wireSeg($('#chaos-duration'));
wireSeg($('#demo-hours'));

/* ---------- demo control ---------- */

function renderDemoPanel() {
  const el = $('#demo-state');
  const demo = demoState();
  if (state.demoPending) {
    el.replaceChildren(state.demoPending.action === 'up'
      ? 'A CodeBuild job is applying the demo layer: ALB, WAF, ECS service and alarms. It takes about 5 minutes.'
      : 'A CodeBuild job is destroying the demo layer. The platform layer stays up at near-zero idle cost.');
    return;
  }
  if (!demo) {
    el.replaceChildren(state.apiOk === false ? 'Demo state is unavailable while the Ops API is unreachable.' : 'Checking the demo environment.');
    return;
  }
  if (!demo.up) {
    el.replaceChildren('Parked. The demo layer is destroyed between sessions so the platform costs almost nothing at rest. Launch it to get a public URL and a 2-task ECS service.');
    return;
  }
  const svc = demo.service && typeof demo.service === 'object' ? demo.service : null;
  const parts = [];
  parts.push('Running ');
  if (demo.image_tag) parts.push(h('code', { text: String(demo.image_tag).slice(0, 12) }), ' ');
  if (svc) parts.push(`with ${svc.running ?? '?'} of ${svc.desired ?? '?'} tasks healthy${svc.pending ? `, ${svc.pending} starting` : ''}. `);
  else parts.push('. ');
  if (demo.expires_at) {
    parts.push('Shuts down automatically in ', h('strong', { id: 'demo-state-left', class: 'num', text: clock(Date.parse(demo.expires_at) - Date.now()) }), '.');
  }
  el.replaceChildren(...parts);
}

$('#demo-up').addEventListener('click', async (e) => {
  const btn = e.currentTarget;
  if (blocked(btn)) { showTip(btn); return; }
  const hours = segValue($('#demo-hours')) || 2;
  btn.setAttribute('aria-busy', 'true');
  setText($('#demo-msg'), 'Starting the demo build.');
  try {
    const res = await api.demo('up', hours);
    state.demoPending = { action: 'up', since: Date.now() };
    setText($('#demo-msg'), `Build ${res.build_id || ''} started for ${hours} h. This panel updates when the environment is ready.`);
    renderStatus();
    startPolling();
  } catch (err) {
    if (!handleAuthError(err)) setText($('#demo-msg'), `Could not start the demo: ${err.message}`);
  } finally {
    btn.removeAttribute('aria-busy');
  }
});

let downArmed = 0;
$('#demo-down').addEventListener('click', async (e) => {
  const btn = e.currentTarget;
  if (blocked(btn)) { showTip(btn); return; }
  if (Date.now() - downArmed > 5000) {
    downArmed = Date.now();
    setText(btn, 'Confirm tear down');
    btn.dataset.armed = 'yes';
    setText($('#demo-msg'), 'Select again within 5 seconds to destroy the demo layer.');
    setTimeout(() => {
      if (btn.dataset.armed === 'yes' && Date.now() - downArmed >= 5000) {
        delete btn.dataset.armed;
        setText(btn, 'Tear down');
        setText($('#demo-msg'), '');
      }
    }, 5100);
    return;
  }
  downArmed = 0;
  delete btn.dataset.armed;
  setText(btn, 'Tear down');
  btn.setAttribute('aria-busy', 'true');
  try {
    const res = await api.demo('down');
    state.demoPending = { action: 'down', since: Date.now() };
    setText($('#demo-msg'), `Build ${res.build_id || ''} started. The demo layer is being destroyed.`);
    renderStatus();
    startPolling();
  } catch (err) {
    if (!handleAuthError(err)) setText($('#demo-msg'), `Could not tear down: ${err.message}`);
  } finally {
    btn.removeAttribute('aria-busy');
  }
});

/* ---------- Chaos Lab and response stepper ---------- */

const STEPS = ['inject', 'alarm', 'analyze', 'remediate', 'resolved'];
const ALARM_PATIENCE = 8 * 60_000;
const RUN_MAX = 20 * 60_000;

function stepEl(name) { return $(`#steps li[data-step="${name}"]`); }

function startRun(mode, seconds) {
  state.run = {
    mode, seconds,
    seen: new Set(state.events.map((e) => e.event_id)),
    clickedAt: Date.now(),
    injectedAt: null,
    injectDetail: '',
    injectError: null,
    states: {},
    remediationSeenAt: null,
    finished: false,
  };
  $('#run').hidden = false;
  STEPS.forEach((s) => {
    const li = stepEl(s);
    li.dataset.state = 'pending';
    li.style.transitionDelay = '';
    setText($('.step-d', li), '');
  });
  setText($('#run-title'), `Response to ${mode === 'cpu' ? 'CPU burn' : mode} chaos`);
  evaluateRun();
}

function stepLink(text, id) {
  const b = h('button', { type: 'button', class: 'btn-text step-link', text });
  b.addEventListener('click', () => focusEvent(id));
  return b;
}

function serviceSettled() {
  const raw = state.status && state.status.demo && state.status.demo.service;
  const svc = raw && typeof raw === 'object' ? raw : null;
  if (!svc) return false;
  const deps = Array.isArray(svc.deployments) ? svc.deployments : [];
  return (svc.running ?? 0) >= (svc.desired ?? 1) && !svc.pending
    && !deps.some((d) => /IN_PROGRESS/i.test(d.rollout_state || ''));
}

// The responder writes the incident and remediation events together, so an incident
// without a remediation event usually means no action will run. Explain why.
function noRemediationReason(incident, planned, now) {
  const a = (incident.details && incident.details.analysis) || {};
  if (planned && planned.status === 'skipped') return `Skipped by guardrails: ${planned.detail || 'auto-remediation not allowed'}. A human decides.`;
  if (planned && planned.status === 'failed') return null;
  if (a.recommended_action === 'none') return 'No action needed: Claude judged that ECS recovers on its own.';
  if (a.auto_remediate_allowed === false) return 'Skipped by guardrails: confidence or policy did not allow an automatic action. A human decides.';
  if (state.status && state.status.auto_remediate === false) return 'Auto-remediation is off. Claude recommended an action for a human to apply.';
  const run = state.run;
  if (run && run.incidentSeenAt && now - run.incidentSeenAt > 90_000) return 'No automatic action recorded, possibly the 10-minute cooldown. The incident email has the recommendation.';
  return null;
}

function evaluateRun() {
  const run = state.run;
  if (!run) return;
  const now = Date.now();
  const fresh = state.events.filter((e) => !run.seen.has(e.event_id));
  // Oldest first among new events
  const chron = [...fresh].reverse();
  const incident = chron.find((e) => e.type === 'incident');
  const incId = incident && incident.details && incident.details.incident_id;
  const remediation = chron.find((e) => e.type === 'remediation' && (!incId || !e.details || !e.details.incident_id || e.details.incident_id === incId));
  const resolvedEv = chron.find((e) => e.details && (e.details.resolved === true || (e.details.alarm && e.details.alarm.state === 'OK')));

  const st = {};
  const det = {};
  let skipReason = null;
  if (incident && !run.incidentSeenAt) run.incidentSeenAt = now;

  // 1. inject
  if (run.injectError) { st.inject = 'failed'; det.inject = run.injectError; }
  else if (!run.injectedAt) { st.inject = 'active'; det.inject = 'Sending the request to the demo service.'; }
  else { st.inject = 'done'; det.inject = run.injectDetail || 'Chaos enabled.'; }

  if (st.inject === 'done') {
    // 2 + 3. alarm and analysis arrive together in the incident event
    if (incident) {
      const d = incident.details || {};
      const a = d.analysis || {};
      st.alarm = 'done';
      det.alarm = [`${(d.alarm && d.alarm.name) || 'CloudWatch alarm'} went to ALARM`, (d.alarm && d.alarm.time) ? ` at ${timeFmt.format(new Date(d.alarm.time))}` : '', '.'].join('');
      st.analyze = 'done';
      det.analyze = [
        `${a.model ? prettyModel(a.model) : 'Claude'} found the root cause`,
        typeof a.confidence === 'number' ? ` with ${Math.round(a.confidence * 100)}% confidence` : '',
        a.recommended_action ? ` and recommends ${a.recommended_action.replace(/_/g, ' ')}. ` : '. ',
      ].join('');
      det.analyzeLink = incident.event_id;
    } else {
      st.alarm = 'active';
      const waited = now - run.injectedAt;
      det.alarm = waited > ALARM_PATIENCE
        ? `No alarm after ${clock(waited)}. The failure may have been too short or too mild to cross the alarm threshold.`
        : `Waiting for CloudWatch, ${clock(waited)} so far. Alarms need 1 to 3 minutes of bad data.`;
      st.analyze = 'pending';
      det.analyze = 'Starts when the alarm fires: Step Functions collects metrics and logs, then asks Claude for a root cause.';
    }

    // 4. remediation
    const planned = incident && incident.details && incident.details.remediation;
    if (remediation) {
      if (!run.remediationSeenAt) run.remediationSeenAt = now;
      const rs = (remediation.details && remediation.details.status) || 'done';
      st.remediate = rs === 'failed' ? 'failed' : rs === 'skipped' ? 'skipped' : 'done';
      det.remediate = remediation.title || (remediation.details && remediation.details.detail) || 'Remediation recorded.';
      det.remediateLink = remediation.event_id;
    } else if (incident && (skipReason = noRemediationReason(incident, planned, now))) {
      if (!run.remediationSeenAt) run.remediationSeenAt = now;
      st.remediate = 'skipped';
      det.remediate = skipReason;
    } else if (incident) {
      st.remediate = 'active';
      det.remediate = 'Checking guardrails, then applying the allow-listed action on ECS.';
    } else {
      st.remediate = 'pending';
      det.remediate = 'Only scale out, rollback or force a new deployment, on this one service, at most once per 10 minutes.';
    }

    // 5. resolved
    const statusFresh = run.remediationSeenAt && state.statusAt > run.remediationSeenAt;
    if (resolvedEv || ((st.remediate === 'done' || st.remediate === 'skipped') && statusFresh && serviceSettled())) {
      st.resolved = 'done';
      const rawSvc = state.status && state.status.demo && state.status.demo.service;
      const svc = rawSvc && typeof rawSvc === 'object' ? rawSvc : null;
      det.resolved = `Service settled${svc ? ` with ${svc.running} of ${svc.desired} tasks running` : ''}. ${clock(now - run.clickedAt)} from injection to recovery, no human involved.`;
    } else if (st.remediate === 'done' || st.remediate === 'skipped') {
      st.resolved = 'active';
      det.resolved = 'Waiting for the ECS deployment to finish and targets to pass health checks.';
    } else if (st.remediate === 'failed') {
      st.resolved = 'failed';
      det.resolved = 'Remediation failed. The incident email has the details for a human.';
    } else {
      st.resolved = 'pending';
      det.resolved = 'Healthy targets and a completed ECS deployment.';
    }
  } else {
    ['alarm', 'analyze', 'remediate', 'resolved'].forEach((s) => { st[s] = 'pending'; det[s] = ''; });
  }

  // Paint
  let newlyDone = 0;
  const announce = [];
  STEPS.forEach((s) => {
    const li = stepEl(s);
    const prev = li.dataset.state;
    if (prev !== st[s]) {
      if (st[s] === 'done' && prev !== 'done') {
        li.style.transitionDelay = reducedMotion() ? '0ms' : `${newlyDone * 420}ms`;
        newlyDone += 1;
        announce.push(`${$('.step-t', li).textContent}: ${det[s]}`);
      } else if (st[s] === 'failed' || st[s] === 'skipped') {
        announce.push(`${$('.step-t', li).textContent} ${st[s]}: ${det[s]}`);
      }
      li.dataset.state = st[s];
      li.setAttribute('aria-current', st[s] === 'active' ? 'step' : 'false');
    }
    const d = $('.step-d', li);
    const linkId = s === 'analyze' ? det.analyzeLink : s === 'remediate' ? det.remediateLink : null;
    const sig = `${det[s]}|${linkId || ''}`;
    if (d.dataset.sig !== sig) {
      d.dataset.sig = sig;
      d.replaceChildren(det[s] || '');
      if (linkId) d.append(' ', stepLink(s === 'analyze' ? 'Read the analysis' : 'See the event', linkId));
    }
  });
  if (announce.length) setText($('#run-live'), announce.join(' '));

  run.states = st;
  traceSteps(st);

  const finished = st.resolved === 'done' || st.resolved === 'failed' || st.inject === 'failed' || now - run.clickedAt > RUN_MAX;
  if (finished && !run.finished) {
    run.finished = true;
    setText($('#run-title'), st.resolved === 'done' ? 'Recovered without a human' : st.inject === 'failed' ? 'Chaos was not injected' : 'Response ended');
    startPolling();
  }
  $('#run').dataset.result = st.resolved === 'done' ? 'ok' : finished ? 'ended' : 'live';
}

setInterval(() => { if (state.run && !state.run.finished) evaluateRun(); }, 1000);

$('#run-reset').addEventListener('click', () => {
  state.run = null;
  $('#run').hidden = true;
  traceSteps({});
  startPolling();
});

$('#chaos-go').addEventListener('click', async (e) => {
  const btn = e.currentTarget;
  if (blocked(btn)) { showTip(btn); return; }
  const mode = ($('#chaos-modes input:checked') || {}).value || 'errors';
  const seconds = segValue($('#chaos-duration')) || 120;
  state.chaosBusy = true;
  updateGates();
  startRun(mode, seconds);
  startPolling();
  try {
    const res = await api.chaos(mode, seconds);
    state.run.injectedAt = Date.now();
    state.run.injectDetail = res.detail ? `${res.detail}.`.replace(/\.\.$/, '.') : `Chaos mode ${mode} enabled for ${seconds} s.`;
  } catch (err) {
    if (state.run) state.run.injectError = `The Ops API refused: ${err.message}`;
    handleAuthError(err);
  } finally {
    state.chaosBusy = false;
    updateGates();
    evaluateRun();
    if (state.run && !state.run.injectError) loadEvents();
  }
});

/* ---------- chat ---------- */

const log = $('#chat-log');

function scrollLog() {
  log.scrollTo({ top: log.scrollHeight, behavior: reducedMotion() ? 'auto' : 'smooth' });
}

function toastChat(text) {
  log.append(h('p', { class: 'msg-note', text }));
  scrollLog();
}

function renderQuota() {
  const r = state.chat.remaining;
  setText($('#chat-quota'), r == null ? '' : r === 0 ? 'No questions left today' : `${r} question${r === 1 ? '' : 's'} left today`);
  $('#chat-quota').dataset.low = r != null && r <= 10 ? 'yes' : 'no';
}

function userBubble(text) {
  return h('div', { class: 'msg msg-user' }, h('p', { class: 'msg-who vh', text: 'You' }), h('p', { class: 'msg-text', text }));
}

function aiBubble(res) {
  const body = h('div', { class: 'msg msg-ai' }, h('p', { class: 'msg-who', text: 'AI SRE' }));
  const calls = Array.isArray(res.tool_calls) ? res.tool_calls : [];
  if (calls.length) {
    const ul = h('ul', { class: 'tools', 'aria-label': `Tools used: ${calls.length}` });
    calls.forEach((c) => {
      const input = c && c.input && Object.keys(c.input).length ? JSON.stringify(c.input) : '';
      ul.append(h('li', { class: 'tool', title: input ? `${c.name} ${input}` : c.name }, icon('i-tool'), h('span', { text: String((c && c.name) || 'tool') })));
    });
    body.append(ul);
  }
  body.append(renderMarkdown(res.reply || '_No answer._', { headingBase: 4 }));
  if (res.usage && (res.usage.input_tokens || res.usage.output_tokens)) {
    body.append(h('p', { class: 'msg-usage', text: `${res.usage.input_tokens ?? 0} tokens in, ${res.usage.output_tokens ?? 0} out` }));
  }
  return body;
}

async function sendChat(text) {
  const q = text.trim();
  if (!q || state.chat.busy) return;
  const intro = $('#chat-intro');
  if (intro) intro.classList.add('compact');
  state.chat.messages.push({ role: 'user', content: q });
  log.append(userBubble(q));
  const pending = h('div', { class: 'msg msg-ai msg-pending', 'aria-label': 'AI SRE is working' },
    h('p', { class: 'msg-who', text: 'AI SRE' }),
    h('p', { class: 'thinking' }, h('span', { class: 'dots', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')), 'Calling tools and reading the results'));
  log.append(pending);
  scrollLog();
  state.chat.busy = true;
  updateGates();
  try {
    let windowed = state.chat.messages.slice(-11);
    while (windowed.length && windowed[0].role !== 'user') windowed = windowed.slice(1);
    const res = await api.chat(windowed);
    state.chat.messages.push({ role: 'assistant', content: String(res.reply || '').trim() || '(no answer)' });
    if (typeof res.remaining_today === 'number') state.chat.remaining = res.remaining_today;
    pending.replaceWith(aiBubble(res));
    renderQuota();
  } catch (err) {
    state.chat.messages.pop();
    let msg = err.message;
    if (err.status === 429) { state.chat.remaining = 0; renderQuota(); msg = 'The daily chat limit is used up. It resets at midnight UTC.'; }
    else if (handleAuthError(err)) msg = 'The operator key was rejected. Add it again and resend.';
    const retry = h('button', { type: 'button', class: 'btn-text', text: 'Try again' });
    retry.addEventListener('click', () => { errEl.remove(); sendChat(q); });
    const errEl = h('div', { class: 'msg msg-err', role: 'alert' }, h('p', { text: msg }), err.status === 429 ? null : retry);
    pending.replaceWith(errEl);
  } finally {
    state.chat.busy = false;
    updateGates();
    scrollLog();
  }
}

$('#chat-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const btn = $('#chat-send');
  if (blocked(btn)) { showTip(btn); return; }
  const input = $('#chat-input');
  const text = input.value;
  if (!text.trim()) { input.focus(); return; }
  input.value = '';
  sendChat(text);
});

$('#chat-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $('#chat-form').requestSubmit();
  }
});

$('#chat-input').addEventListener('focus', () => {
  if (!state.key && state.apiOk !== false) showTip($('#chat-send'));
});

$$('#suggest .sugg').forEach((b) => b.addEventListener('click', () => {
  if (blocked(b)) { showTip(b); return; }
  sendChat(b.textContent);
}));

/* ---------- boot ---------- */

mountArch($('#arch'));
if (MOCK) { $('#mock-note').hidden = false; window.__aiops = state; }
renderKeyButton();
renderChips();
renderEvents();
renderStatus();
renderQuota();
updateGates();

Promise.all([loadStatus(), loadEvents(), loadHealth()]).finally(startPolling);

'use strict';
// Shared by the laptop wall (index.html) and the TV page (tv.html): helpers, the status language, every threshold (health) and the headline strip.
const $ = id => document.getElementById(id);
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const c of kids.flat(2)) if (c != null && c !== false) e.append(c instanceof Node ? c : String(c));
  return e;
}
const fmt = (x, d = 1) => x == null || isNaN(x) ? '-' : Math.abs(x) >= 1000 ? Math.round(x).toLocaleString() : (+x).toFixed(d).replace(/\.0+$/, '');
const num = x => fmt(x, Math.abs(x) >= 100 ? 0 : Math.abs(x) >= 10 ? 1 : 2);
let SKEW = 0;  // server clock minus this screen's clock: the Spark stamps local times without a zone, so every age is measured on the server's clock
const nowMs = () => Date.now() + SKEW;
const ago = ts => { if (!ts) return ''; const s = (nowMs() - new Date(ts).getTime()) / 1000; return s < 60 ? Math.round(s) + 's' : s < 3600 ? Math.round(s / 60) + 'm' : s < 86400 ? (s / 3600).toFixed(1) + 'h' : Math.round(s / 86400) + 'd'; };
const dur = x => x == null ? '' : x < 90 ? Math.round(x) + ' s' : x < 5400 ? Math.round(x / 60) + ' min' : x < 172800 ? (x / 3600).toFixed(1) + ' h' : Math.round(x / 86400) + ' d';
const hhmm = ts => (ts || '').slice(11, 16);
const mbs = x => x == null ? '-' : x < 0.05 ? '0' : x < 10 ? x.toFixed(1) : Math.round(x);
const A = S => S.status?.sys?.act || {};
const cap = t => t ? t[0].toUpperCase() + t.slice(1) : t;
const short = t => (t || '').split('/').pop();

// status language: colour AND shape. ● normal  ▲ warning  ✖ critical
const GLYPH = { ok: '●', warn: '▲', bad: '✖' };
const COLOR = { ok: 'pass', warn: 'warn', bad: 'fail' };
const lvl = (v, warn, bad, low = false) => v == null || isNaN(v) ? null : low ? (v < bad ? 'bad' : v < warn ? 'warn' : 'ok') : (v >= bad ? 'bad' : v >= warn ? 'warn' : 'ok');
const worst = (...l) => l.includes('bad') ? 'bad' : l.includes('warn') ? 'warn' : l.includes('ok') ? 'ok' : null;
const SG = { running: '▶', waiting: '◌', queued: '◌', blocked: '✖', fail: '✖', failed: '✖', pass: '✔', done: '✔', stale: '◷', stopped: '■', stopping: '▲', cancelled: '⊘' };
const SC = { running: 'run', waiting: 'muted', queued: 'muted', blocked: 'bad', fail: 'bad', failed: 'bad', pass: 'ok', done: 'ok', stale: 'warn', stopped: 'muted', stopping: 'warn', cancelled: 'muted' };
const statusTag = (st, label) => h('span', { class: 'st ' + (SC[st] || 'muted') }, (SG[st] || '·') + ' ' + (label ?? st));
const FAM = { build: '■ build', engine: '◆ engine', python: '▸ python', agent: '✦ agent', container: '▣ container', session: '○ session', other: '· other' };
const lcls = l => l === 'bad' ? 'bad' : l === 'warn' ? 'warn' : '';
const recent = t => /(second|minute|hour)/.test(t) && !/day|week|month/.test(t);

function spark(values, opts = {}) {
  const NS = 'http://www.w3.org/2000/svg', W = 140, H = 26;
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('preserveAspectRatio', 'none'); svg.setAttribute('aria-hidden', 'true');
  const v = values.filter(x => x != null && !isNaN(x));
  if (v.length < 2) return svg;
  let lo = opts.min ?? Math.min(...v), hi = opts.max ?? Math.max(...v);
  if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
  const pts = values.map((x, i) => x == null ? null : [i / (values.length - 1) * (W - 4) + 2, H - 3 - (x - lo) / (hi - lo) * (H - 6)]).filter(Boolean);
  const col = opts.color ? `var(--${opts.color})` : 'var(--series)';
  const p = document.createElementNS(NS, 'path');
  p.setAttribute('d', 'M' + pts.map(q => q.map(n => n.toFixed(1)).join(',')).join('L')); p.setAttribute('fill', 'none'); p.setAttribute('stroke', col);
  p.setAttribute('stroke-width', '1.5'); p.setAttribute('vector-effect', 'non-scaling-stroke');
  const last = pts[pts.length - 1], c = document.createElementNS(NS, 'circle');
  c.setAttribute('cx', last[0]); c.setAttribute('cy', last[1]); c.setAttribute('r', '2'); c.setAttribute('fill', col);
  svg.append(p, c);
  return svg;
}
const miniCell = (hist, i) => h('td', { class: 'mini' }, spark((hist || []).map(r => r[i])));
const bar = (pct, level) => h('span', { class: 'pbar', title: fmt(pct, 0) + '%' }, h('i', { class: level || '', style: `width:${Math.max(0, Math.min(100, pct || 0))}%` }));
const sparkBox = (label, series, o = {}) => h('div', {}, label, spark(series, o));

// ---------- every threshold lives here: the readings, the headline and the attention list all read it ----------
const READING_KEYS = new Set(['mem', 'avail', 'cpu', 'disk', 'gtemp', 'gpow', 'throttle', 'load']);  // already shown by a reading, so not repeated under Needs attention
function health(S) {
  if (S.now) SKEW = Date.parse(S.now) - Date.now();
  const st = S.status, s = st?.sys, a = s?.act || {}, x = a.gpu_extra || {}, g = s?.gpu || {}, psi = a.psi || {};
  const L = {}, issues = [];
  const set = (key, level, text) => { L[key] = level; if (level === 'warn' || level === 'bad') issues.push({ level, text, key }); };
  if (s) {
    const total = s.mem_total_gb, used = total - s.mem_available_gb;
    set('mem', lvl(used / total * 100, 75, 90), `Memory ${fmt(used)} of ${fmt(total)} GiB in use`);
    set('avail', lvl(s.mem_available_gb, 16, 6, true), `Only ${fmt(s.mem_available_gb)} GiB memory available`);
    set('load', lvl(s.load[0] / s.cpus, 0.8, 1.2), `CPU load ${s.load[0]} on ${s.cpus} cores`);
    set('disk', worst(lvl(s.disk_free_gb / s.disk_total_gb * 100, 15, 8, true), lvl(s.disk_free_gb, 200, 100, true)), `Disk ${fmt(100 - s.disk_free_gb / s.disk_total_gb * 100, 0)}% used, ${fmt(s.disk_free_gb, 0)} GB free`);
    set('gtemp', lvl(+g['temperature.gpu'], 75, 85), `GPU temperature ${g['temperature.gpu']} °C`);
  }
  const lim = +x['power.limit'];
  if (lim) set('gpow', lvl(+g['power.draw'] / lim * 100, 85, 97), `GPU power ${g['power.draw']} W of ${lim} W limit`);
  set('cpu', lvl(a.cpu_pct, 80, 95), `CPU busy ${a.cpu_pct}%`);
  set('pmem', lvl(psi.memory_some, 5, 20), `Tasks waiting on memory ${psi.memory_some}% of the time`);
  set('pio', lvl(psi.io_some, 10, 30), `Tasks waiting on disk ${psi.io_some}% of the time`);
  const temps = Object.values(a.temps || {});
  if (temps.length) set('temp', lvl(Math.max(...temps), 75, 90), `Sensor at ${fmt(Math.max(...temps), 0)} °C`);
  if (st && !S.monitor_only) set('queue', lvl((st.committed_gb + (st.foreign_gb || 0)) / st.config.budget_gb * 100, 75, 95), `Queue memory ${fmt(st.committed_gb + (st.foreign_gb || 0), 0)} of ${st.config.budget_gb} GB budget`);
  for (const t of x.throttle || []) { issues.push({ level: t.level, text: `GPU throttled: ${t.name}`, key: 'throttle' }); L.throttle = worst(L.throttle, t.level); }
  if (!S.daemon_ok) issues.push({ level: 'bad', text: S.monitor_only ? 'Machine telemetry is unavailable' : 'The queue daemon is not running: nothing new will start' });
  for (const c of a.exited || []) {
    const m = /Exited \((\d+)\) (.*) ago/.exec(c.status);
    if (m && m[1] !== '0' && recent(m[2])) issues.push({ level: 'warn', text: `Container ${c.name} exited with code ${m[1]} ${m[2]} ago` });
  }
  const vm = a.vm || {};
  if (vm.oom_kill_new > 0) issues.push({ level: 'bad', text: `The OOM killer fired ${vm.oom_kill_new} time(s) since the cockpit started` });
  if (vm.swap_out_mb_s >= 1) issues.push({ level: vm.swap_out_mb_s >= 20 ? 'bad' : 'warn', text: `Swapping out ${vm.swap_out_mb_s} MB/s` });
  for (const w of a.tailnet?.health || []) issues.push({ level: 'warn', text: `Tailscale: ${w}` });
  for (const [k, v] of Object.entries(a.net || {})) if (v.err_delta > 0) issues.push({ level: 'warn', text: `Network ${k}: ${v.err_delta} new errors or drops` });
  for (const t of S.board.tasks) {
    if (t.status === 'fail' || t.status === 'blocked') issues.push({ level: 'bad', text: `${t.task} ${t.status}: ${t.title}` });
    else if (t.stale) issues.push({ level: 'warn', text: `${t.task}: no update for ${ago(t.last)} while ${t.status}` });
  }
  for (const p of S.board.alerts.filter(p => !p.resolved).slice(0, 8))
    if (!S.board.tasks.some(t => t.task === p.task && (t.status === 'fail' || t.status === 'blocked')))
      issues.push({ level: p.severity === 'error' || p.kind === 'failed' ? 'bad' : 'warn', text: `${p.task}: ${p.title}`, ts: p.ts });
  issues.sort((p, q) => (q.level === 'bad') - (p.level === 'bad'));
  return { L, issues, overall: issues.some(i => i.level === 'bad') ? 'bad' : issues.length ? 'warn' : 'ok' };
}

// ---------- the five-second read: one sentence, then four readings ----------
function strip(S) {
  const s = S.status?.sys, a = A(S), g = s?.gpu || {}, x = a.gpu_extra || {}, H = S.h, L = H.L, J = S.status?.jobs || [], T = S.board.tasks, V = S.vitals || [];
  const running = T.filter(t => t.status === 'running' && !t.stale).length + J.filter(j => ['running', 'stopping'].includes(j.state)).length;
  const busy = (a.cpu_pct || 0) >= 30 || +g['utilization.gpu'] >= 10 || running > 0;
  const queued = J.filter(j => j.state === 'queued').length;
  const done = T.filter(t => ['done', 'pass'].includes(t.status)).sort((p, q) => (q.last > p.last) - (q.last < p.last))[0], dm = done?.metrics.find(m => m.name === 'Duration');
  const top = H.issues[0];
  const lead = top ? h('div', { class: 'lead ' + (top.level === 'bad' ? 'bad' : 'warn') }, GLYPH[top.level] + ' ' + cap(top.text), H.issues.length > 1 ? h('span', { class: 'muted', style: 'font-size:12px;font-weight:400' }, `  +${H.issues.length - 1} more`) : null)
    : h('div', { class: 'lead ok' }, '● All normal');
  const headline = h('div', { class: 'headline' }, lead, h('div', { class: 'rest' },
    h('span', {}, busy ? `Machine busy${running ? ` (${running} running)` : ''}` : 'Machine idle'), S.monitor_only ? null : h('span', {}, queued ? `${queued} queued` : 'Queue empty'),
    done ? h('span', {}, `Last: ${short(done.task)} ${dm ? 'completed in ' + dur(dm.value) : 'done ' + ago(done.last) + ' ago'}`) : null));
  const reading = (label, value, unit, segs, level, sub) => h('div', { class: 'reading' + (level && level !== 'ok' ? ' lv-' + level : '') },
    h('div', { class: 'rk' }, level && level !== 'ok' ? h('span', { class: 'g ' + level }, GLYPH[level] + ' ') : null, label), h('div', { class: 'rv' }, value, h('small', {}, ' ' + unit)),
    h('div', { class: 'rbar' }, segs.map(([w, c, o]) => h('i', { style: `width:${Math.max(0, Math.min(100, w))}%;background:${c};${o ? 'opacity:' + o : ''}` }))), h('div', { class: 'rs', title: sub }, sub));
  const lc = l => `var(--${COLOR[l] || 'series'})`;
  const cells = [headline];
  if (s) {
    const total = s.mem_total_gb, avail = s.mem_available_gb, used = total - avail, cache = Math.min(s.page_cache_gb || 0, avail), dpct = 100 - s.disk_free_gb / s.disk_total_gb * 100;
    const gl = worst(L.gtemp, L.gpow, L.throttle), cl = worst(L.cpu, L.load), ml = worst(L.mem, L.avail);
    cells.push(
      reading('CPU', a.cpu_pct == null ? '-' : fmt(a.cpu_pct, 0), '%', [[a.cpu_pct || 0, lc(cl)]], cl, `load ${s.load[0]} · ${s.cpus} cores`),
      reading(g.devices ? 'GPU peak utilization' : 'GPU', isNaN(+g['utilization.gpu']) ? '-' : g['utilization.gpu'], '%', [[+g['utilization.gpu'] || 0, lc(gl)]], gl, `${g['temperature.gpu']} °C · ${fmt(+g['power.draw'], 0)} W${g.devices ? ` · ${g.devices.length} GPUs` : x.pstate ? ` · ${x.pstate}` : ''}${(x.throttle || []).length ? ' · throttled' : ''}`),
      reading('RAM available', fmt(avail), 'GiB', [[used / total * 100, lc(ml)], [cache / total * 100, 'var(--series)', .5]], ml, `${fmt(used)} in use of ${fmt(total, 0)} GiB · ${fmt(cache, 0)} cache`),
      reading('Disk free', fmt(s.disk_free_gb, 0), 'GB', [[dpct, lc(L.disk)]], L.disk, `${fmt(dpct, 0)}% used of ${fmt(s.disk_total_gb, 0)} GB`));
  }
  $('strip').replaceChildren(...cells);
}

// ---------- pies: only where the slices say something ----------
function arcPath(cx, cy, r, ri, a0, a1) {
  const p = (a, rr) => [cx + rr * Math.sin(a), cy - rr * Math.cos(a)].map(n => n.toFixed(2));
  const big = a1 - a0 > Math.PI ? 1 : 0, [x0, y0] = p(a0, r), [x1, y1] = p(a1, r), [x2, y2] = p(a1, ri), [x3, y3] = p(a0, ri);
  return `M${x0},${y0}A${r},${r} 0 ${big} 1 ${x1},${y1}L${x2},${y2}A${ri},${ri} 0 ${big} 0 ${x3},${y3}Z`;
}
function pie(title, slices, centre, unit = '') {
  const NS = 'http://www.w3.org/2000/svg', live = slices.filter(s => s.v >= 0.05), tot = live.reduce((a, s) => a + s.v, 0), svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '0 0 100 100'); svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', `${title}: ${live.map(s => `${s.l} ${fmt(s.v)}${unit}`).join(', ')}`);
  let a = 0;
  for (const s of live) {
    // Leave a resolvable arc gap when one slice fills the donut.
    const sweep = Math.min(s.v / tot * 2 * Math.PI, 2 * Math.PI - 1e-3), path = document.createElementNS(NS, 'path');
    path.setAttribute('d', arcPath(50, 50, 46, 30, a, a + sweep)); path.setAttribute('fill', s.c); path.setAttribute('stroke', 'var(--panel)'); path.setAttribute('stroke-width', '1');
    const t = document.createElementNS(NS, 'title'); t.textContent = `${s.l}: ${fmt(s.v)}${unit} (${fmt(s.v / tot * 100, 0)}%)`; path.append(t); svg.append(path); a += sweep;
  }
  const t = document.createElementNS(NS, 'text'); t.setAttribute('x', 50); t.setAttribute('y', 57); t.setAttribute('text-anchor', 'middle'); t.setAttribute('font-size', 20); t.setAttribute('fill', 'var(--ink)'); t.setAttribute('font-weight', 700); t.setAttribute('font-family', 'inherit'); t.textContent = centre; svg.append(t);
  return h('div', { class: 'pie' }, svg, h('div', { style: 'min-width:0' }, h('div', { class: 't' }, title), ...live.slice(0, 6).map(s => h('div', { class: 'lg', title: `${s.l}: ${fmt(s.v)}${unit}` }, h('i', { style: `background:${s.c}` }), s.g ? s.g + ' ' : '', `${s.l} `, h('b', { class: 'pie-amount' }, fmt(s.v, s.v < 10 ? 1 : 0) + unit), h('span', { class: 'muted pie-share' }, ` ${fmt(s.v / tot * 100, 0)}%`)))));
}

// ---------- agents and their work: shared by the laptop wall and the TV page ----------
(() => {
  const st = document.createElement('style');
  st.textContent = `
.agh { display: flex; gap: 8px; align-items: baseline; margin-top: 5px; font-weight: 700; white-space: nowrap; overflow: hidden; }
.agh .n { font-weight: 400; color: var(--muted); }
.agt { padding: 2px 0 3px 10px; border-left: 2px solid var(--line); margin-left: 3px; }
.agt .l1 { display: flex; gap: 8px; align-items: baseline; white-space: nowrap; overflow: hidden; }
.agt .l1 .tn { font-weight: 700; } .agt .l1 > .muted { overflow: hidden; text-overflow: ellipsis; }
.agt .ago { margin-left: auto; color: var(--muted); white-space: nowrap; }
.agt .now { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.agt .trail { color: var(--muted); font-size: .92em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.agt .pb { height: 4px; background: var(--line); border-radius: 2px; margin: 2px 0; overflow: hidden; } .agt .pb i { display: block; height: 100%; background: var(--run); }
.agt .prob { margin-top: 1px; padding: 1px 6px; border-left: 3px solid var(--warn); background: color-mix(in srgb, var(--warn) 10%, transparent); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.agt .prob.bad { border-left-color: var(--fail); background: color-mix(in srgb, var(--fail) 13%, transparent); }
.agt.one { display: flex; gap: 8px; align-items: baseline; white-space: nowrap; overflow: hidden; border-left-color: var(--pass); }
.agt.one .muted { overflow: hidden; text-overflow: ellipsis; }
.sess { display: flex; gap: 8px; align-items: baseline; white-space: nowrap; overflow: hidden; padding: 1px 0 1px 10px; }
.sess .cwd { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.sess .chip { padding: 0 6px; border-radius: var(--r); background: var(--chip); border: 1px solid var(--line); }
.report .rl.prob { border-left: 3px solid var(--warn); padding-left: 7px; background: color-mix(in srgb, var(--warn) 9%, transparent); }
.report .rl.okk b { color: var(--pass); }
.report .rl.mach { color: var(--muted); font-size: .85em; }
.report .rl.item { padding-left: 14px; }
`;
  document.head.append(st);
})();

function taskBlock(t) {
  const pr = t.progress, pct = pr && pr.total ? Math.min(100, pr.done / pr.total * 100) : null, before = (t.trail || []).slice(0, -1).slice(-2).reverse();
  const prob = t.problem || (t.stale ? { severity: 'warn', title: `No update for ${ago(t.last)} while ${t.status}`, ts: t.last } : null);
  return h('div', { class: 'agt', title: t.text || '' },
    h('div', { class: 'l1' }, statusTag(t.stale ? 'stale' : t.status, t.stale ? 'stale' : t.status || t.kind), h('span', { class: 'tn' }, t.task), h('span', { class: 'muted' }, `for ${t.by} · started ${ago(t.first)} ago`), h('span', { class: 'ago' }, `last post ${ago(t.last)} ago`)),
    pct != null ? h('div', { class: 'pb' }, h('i', { style: `width:${pct}%` })) : null,
    h('div', { class: 'now' }, h('b', {}, 'Now: '), t.title, pr ? h('span', { class: 'muted' }, `  ${num(pr.done)}${pr.total ? ' of ' + num(pr.total) : ''} ${pr.unit || ''}${pct != null ? ' · ' + fmt(pct, 0) + '%' : ''}${t.eta ? ' · eta ' + t.eta.slice(11, 16) : ''}`) : ''),
    before.length ? h('div', { class: 'trail' }, 'Before: ' + before.map(x => `${hhmm(x[0])} ${x[1]} ${x[2]}`).join('  ←  ')) : null,
    prob ? h('div', { class: 'prob ' + (prob.severity === 'error' ? 'bad' : '') }, h('span', { class: 'g ' + (prob.severity === 'error' ? 'bad' : 'warn') }, prob.severity === 'error' ? '✖' : '▲'), ' ', h('b', {}, 'Problem: '), prob.title, h('span', { class: 'muted' }, ` (${ago(prob.ts)} ago${prob.text ? ': ' + prob.text.slice(0, 140) : ''})`)) : null);
}

// Who is doing what, where it is, and what is wrong. Machine activity found by the watcher is kept apart from agents that post their own work.
function agentsView(S, o = {}) {
  const T = S.board.tasks, sess = A(S).agents || [], out = [];
  const finished = t => ['done', 'pass'].includes(t.status) && !t.stale && !t.problem;
  const real = T.filter(t => t.agent !== 'cockpit-watch'), watch = T.filter(t => t.agent === 'cockpit-watch');
  if (sess.length) {
    out.push(h('div', { class: 'agh' }, 'Agent sessions on this machine', h('span', { class: 'n' }, `${sess.filter(s => s.state === 'active').length} active of ${sess.length}`)));
    sess.slice(0, o.maxSessions ?? 6).forEach(s => out.push(h('div', { class: 'sess', title: s.cmd }, h('span', { class: s.state === 'active' ? 'ok' : 'muted' }, s.state === 'active' ? '● active' : '○ idle'), h('b', {}, '✦ ' + s.kind), h('span', { class: 'muted' }, s.user), h('span', { class: 'cwd' }, s.cwd || '?'),
      s.session ? h('span', { class: 'chip' }, 'tmux ' + s.session) : null, h('span', { class: 'muted', style: 'margin-left:auto' }, `up ${dur(s.age_s)}${s.state === 'active' ? ' · ' + fmt(s.cpu, 0) + '% CPU' : ''}`))));
  }
  const by = {};
  for (const t of real) (by[t.agent] ||= []).push(t);
  const latest = ts => ts.reduce((a, t) => t.last > a ? t.last : a, ''), nProb = ts => ts.filter(t => t.problem || t.stale).length;
  const agents = Object.entries(by).sort((a, b) => nProb(b[1]) - nProb(a[1]) || (latest(b[1]) > latest(a[1]) ? 1 : -1));
  if (!agents.length) out.push(h('div', { class: 'muted', style: 'padding:3px 0 3px 10px' }, 'No agent has posted tasks yet. Agents post with: sparkctl post --task … --kind progress --title … --by …'));
  for (const [agent, ts] of agents) {
    const live = ts.filter(t => !finished(t)), done = ts.filter(finished), probs = nProb(ts);
    out.push(h('div', { class: 'agh' }, h('span', { class: probs ? 'bad' : 'run' }, probs ? '✖' : '✦'), agent, h('span', { class: 'n' }, `${live.length} open · ${done.length} done${probs ? ` · ${probs} with problems` : ''} · last post ${ago(latest(ts))} ago`)));
    live.slice(0, o.maxTasks ?? 5).forEach(t => out.push(taskBlock(t)));
    done.slice(0, o.maxDone ?? 3).forEach(t => out.push(h('div', { class: 'agt one' }, statusTag('done'), h('b', {}, short(t.task)), h('span', { class: 'muted' }, t.title), h('span', { class: 'ago' }, ago(t.last) + ' ago'))));
  }
  const run = watch.filter(t => t.status === 'running' && !t.stale);
  out.push(h('div', { class: 'agh' }, 'Machine activity', h('span', { class: 'n' }, `auto-discovered · ${run.length} running · ${watch.length - run.length} finished`)));
  run.slice(0, o.maxWatch ?? 3).forEach(t => out.push(h('div', { class: 'agt one', style: 'border-left-color:var(--run)' }, statusTag('running'), h('b', {}, short(t.task)), h('span', { class: 'muted' }, t.title), h('span', { class: 'ago' }, ago(t.first) + ' ago'))));
  return out;
}

// The agent's status report: work first (problems, working on, finished), performance last and small.
function renderReport(text) {
  let sec = '';
  return text.split('\n').map(l => l.replace(/\s+$/, '')).filter(l => l.trim()).map((l, i) => {
    const m = /^([A-Z][A-Za-z ]{2,40}):\s*(.*)$/.exec(l);
    if (i === 0) return h('div', { class: 'rl first' }, l);
    if (m) {
      sec = m[1].toLowerCase(); const none = /^(none|nothing)\.?$/i.test(m[2]);
      return h('div', { class: 'rl' + (sec === 'problems' ? (none ? ' okk' : ' prob') : sec === 'machine' ? ' mach' : '') }, h('b', {}, (sec === 'problems' ? (none ? '● ' : '▲ ') : '') + m[1] + (m[2] ? ': ' : ':')), m[2]);
    }
    return h('div', { class: 'rl item' + (sec === 'problems' ? ' prob' : '') }, l.replace(/^[-•]\s*/, ''));
  });
}

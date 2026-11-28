// Fleet sizing page: how many robots of each type this site needs, what they cost and when they pay back.
import { $, api, S, toast } from './app.js';

let R = null, chartObj = null, inited = false, repTimer = null;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const KIND = { box_pick: 'Box pick', high_pick: 'High-shelf pick', pallet_move: 'Pallet move', inventory_scan: 'Inventory scan', transport: 'Transport' };
const typeLabel = (k, r) => ((r && r.meta.types[k]) || (S.MAP && S.MAP.types[k]) || { label: k }).label.split(' (')[0];
const money = (v, cur) => v == null ? '—' : cur + Math.round(v).toLocaleString();

export async function showSizing() {
  if (!inited) {
    inited = true;
    $('szRun').onclick = run;
    $('szApply').onclick = applyFleet;
    $('szEcon').addEventListener('input', () => { clearTimeout(repTimer); repTimer = setTimeout(reprice, 450); });
    S.listeners.push(w => { if (w === 'map' && S.page === 'sizing') buildEcon(R && R.econ_in); });
  }
  const d = await api.get('/api/sizing/defaults').catch(() => null);
  if (d) S.econDefaults = d;
  try { R = await api.get('/api/sizing/latest'); } catch (e) { R = null; }
  buildEcon(R && R.econ_in);
  render();
}

function buildEcon(prev = {}) {
  const d = S.econDefaults; if (!d || !S.MAP) return;
  prev = prev || {};
  const v = (k, dv) => prev[k] ?? dv;
  const types = R && R.meta.layout === S.MAP.layout ? R.meta.types : S.MAP.types;
  const unit = { ...(R && R.economics ? R.economics.prices : d.unit_cost), ...(prev.unit_cost || {}) };
  const man = { ...d.manual_min, ...(prev.manual_min || {}) };
  const f = (id, label, val, step = 1, hint = '') => `<div class="field"><label>${label}${hint ? ` <span class="hint">${hint}</span>` : ''}</label><input id="${id}" type="number" step="${step}" value="${val}"></div>`;
  $('szEcon').innerHTML = `
    <div class="formgrid">
      <div class="field"><label>Currency</label><select id="ec_currency">${['€', '$', '£', '₺', 'PKR '].map(c => `<option ${c.trim() === String(v('currency', d.currency)).trim() ? 'selected' : ''}>${c}</option>`).join('')}</select></div>
      ${f('ec_labour', 'Labour cost per hour', v('labour_per_hour', d.labour_per_hour), 0.5, 'fully loaded')}
      ${f('ec_shifts', 'Shifts per year', v('shifts_per_year', d.shifts_per_year), 10)}
      ${f('ec_hps', 'Hours per shift', v('hours_per_shift', d.hours_per_shift), 0.5)}
      ${f('ec_years', 'Years to compare', v('years', d.years), 1)}
      ${f('ec_integ', 'Installation & integration %', v('integration_pct', d.integration_pct), 1, 'one-off')}
      ${f('ec_maint', 'Maintenance % per year', v('maintenance_pct', d.maintenance_pct), 0.5)}
      ${f('ec_soft', 'Software per robot per year', v('software_per_robot', d.software_per_robot), 100)}
      ${f('ec_kwh', 'Energy price per kWh', v('energy_per_kwh', d.energy_per_kwh), 0.01)}
    </div>
    <div class="h2" style="margin:14px 0 6px">Robot price</div>
    <div class="formgrid">${Object.keys(types).map(k => f('ec_u_' + k, typeLabel(k, R), unit[k] ?? 30000, 1000)).join('')}</div>
    <div class="h2" style="margin:14px 0 6px">Minutes a person needs for the same job</div>
    <div class="formgrid">${Object.keys(KIND).filter(k => k !== 'transport').map(k => f('ec_m_' + k, KIND[k], man[k], 0.5)).join('')}</div>`;
}

function readEcon() {
  const n = id => { const e = $(id); return e && e.value !== '' ? +e.value : undefined; };
  const unit = {}, man = {};
  document.querySelectorAll('[id^="ec_u_"]').forEach(e => unit[e.id.slice(5)] = +e.value);
  document.querySelectorAll('[id^="ec_m_"]').forEach(e => man[e.id.slice(5)] = +e.value);
  return { currency: $('ec_currency') ? $('ec_currency').value : '€', labour_per_hour: n('ec_labour'), shifts_per_year: n('ec_shifts'), hours_per_shift: n('ec_hps'), years: n('ec_years'),
    integration_pct: n('ec_integ'), maintenance_pct: n('ec_maint'), software_per_robot: n('ec_soft'), energy_per_kwh: n('ec_kwh'), unit_cost: unit, manual_min: man };
}

async function run() {
  const b = $('szRun'); b.disabled = true; $('szBar').style.width = '3%';
  try {
    const body = { target_on_time: +$('szTarget').value, load_factor: +$('szLoad').value, shift_hours: +$('szHours').value, runs: +$('szRuns').value, econ: readEcon() };
    const { job } = await api.post('/api/sizing', body);
    for (let i = 0; ; i++) {
      const j = await api.get('/api/sizing/' + job);
      $('szBar').style.width = Math.min(95, 5 + i * 2.2) + '%';
      $('szStatus').textContent = j.status === 'running' ? `${j.step} · ${j.candidates} fleets simulated, ${j.done} shifts` : j.status === 'error' ? 'Error: ' + j.error : '';
      if (j.status !== 'running') { if (j.result) { R = j.result; render(); } break; }
      await new Promise(r => setTimeout(r, 1000));
    }
    $('szBar').style.width = '100%';
  } catch (e) { $('szStatus').textContent = e.message; }
  b.disabled = false;
}

async function reprice() {
  if (!R) return;
  try { R = await api.post('/api/sizing/economics', { econ: readEcon() }); render(); } catch (e) { /* operator without results yet */ }
}

async function applyFleet() {
  if (!R || R.recommended == null) return;
  const c = R.candidates.find(x => x.id === R.recommended);
  try {
    await api.post('/api/sim/fleet', { robot_counts: c.counts });
    toast('The live shift now runs the recommended fleet.', true);
    location.hash = 'ops';
  } catch (e) { toast(e.message); }
}

const fleetTxt = (counts, r) => Object.entries(counts).map(([k, n]) => `<span class="fl"><b>${n}</b> ${esc(typeLabel(k, r))}</span>`).join('');

function render() {
  const has = !!R;
  $('szResult').style.display = has ? '' : 'none';
  $('szEmpty').style.display = has ? 'none' : '';
  if (!has) return;
  const m = R.meta, E = Object.fromEntries(R.economics.rows.map(e => [e.id, e])), cur = R.economics.assumptions.currency;
  const C = Object.fromEntries(R.candidates.map(c => [c.id, c]));
  const rec = R.recommended != null ? C[R.recommended] : null, now = C[R.current];
  const stale = S.MAP && m.layout !== S.MAP.layout;
  $('szMeta').textContent = `${m.site} · volume ×${m.load_factor} · ${m.runs} × ${m.shift_hours} h shifts per fleet · target ${m.target_on_time}% on time (SLA ${Math.round(m.sla_s / 60)} min) · ${R.candidates.length} fleets in ${R.seconds} s · ${R.finished}` + (stale ? ' · ⚠ made for another layout' : '');
  $('szApply').disabled = !rec || stale;
  const er = rec ? E[rec.id] : null;
  const head = (label, val, sub, cls = '') => `<div class="headline"><label>${label}</label><div class="big ${cls}">${val}</div><div class="sub">${sub}</div></div>`;
  $('szHead').innerHTML = rec ? (
    head('Recommended fleet', `${er.robots} robots`, fleetTxt(rec.counts, R)) +
    head('Investment', money(er.capex, cur), `${money(er.hardware, cur)} robots + installation`) +
    head('Payback', er.payback_months != null ? er.payback_months + ' months' : 'none', `saves ${money(er.net_year, cur)} per year after running costs`, er.payback_months != null && er.payback_months <= 36 ? '' : 'neg') +
    head(`${R.economics.assumptions.years}-year result`, money(er.net_total, cur), `≈ ${er.people_per_shift} people per shift doing the same work`, er.net_total >= 0 ? '' : 'neg'))
    : head('Recommended fleet', 'none found', 'No fleet in the search meets the target. See the notes below.', 'neg');
  $('szNotes').innerHTML = (R.notes || []).map(n => `<li>${esc(n)}</li>`).join('');
  // table
  const order = [...R.candidates].sort((a, b) => (E[a.id].hardware - E[b.id].hardware) || (a.id - b.id));
  const types = Object.keys(m.types);
  $('szTable').innerHTML = `<tr><th>Fleet</th>${types.map(t => `<th>${esc(typeLabel(t, R))}</th>`).join('')}<th>On time</th><th>Served</th><th>Avg wait</th><th>Busiest type</th><th>Investment</th><th>Payback</th><th></th></tr>` +
    order.map(c => {
      const s = c.summary, e = E[c.id], u = s.util_by_type, busy = types.reduce((a, t) => (u[t] || 0) > (u[a] || 0) ? t : a, types[0]);
      const tag = c.tags.includes('recommended') ? '<span class="chip done">recommended</span>' : c.tags.includes('current') ? '<span class="chip queued">current</span>' : c.tags.includes('headroom') ? '<span class="chip moving">+1 headroom</span>' : '';
      const cls = c.tags.includes('recommended') ? ' class="rec"' : '';
      return `<tr${cls}><td>${c.tags.includes('current') ? 'Current' : c.tags.includes('recommended') ? 'Recommended' : '#' + c.id}</td>${types.map(t => `<td>${c.counts[t] ?? 0}${now && c.counts[t] !== now.counts[t] ? `<small class="${c.counts[t] > now.counts[t] ? 'up' : 'dn'}"> ${c.counts[t] > now.counts[t] ? '+' : ''}${c.counts[t] - now.counts[t]}</small>` : ''}</td>`).join('')}
        <td class="${s.on_time >= m.target_on_time ? 'okc' : 'badc'}">${s.on_time}%</td><td class="${s.served >= m.served_min ? 'okc' : 'badc'}">${s.served}%</td><td>${Math.round(s.avg_wait)} s</td>
        <td>${esc(typeLabel(busy, R))} ${Math.round(u[busy] || 0)}%</td><td>${money(e.capex, cur)}</td><td>${e.payback_months != null ? e.payback_months + ' mo' : '—'}</td><td>${tag}</td></tr>`;
    }).join('');
  // chart: every simulated fleet, investment vs on-time
  const pts = order.map(c => ({ x: E[c.id].capex / 1000, y: c.summary.on_time, c }));
  const color = p => p.c.tags.includes('recommended') ? '#3ddc97' : p.c.tags.includes('current') ? '#6cc4ff' : p.c.ok ? '#2E9FE8' : '#ff5d6c';
  if (chartObj) chartObj.destroy();
  chartObj = new Chart($('chSizing'), {
    type: 'scatter',
    data: { datasets: [
      { label: 'Simulated fleets', data: pts, pointRadius: pts.map(p => p.c.tags.includes('recommended') || p.c.tags.includes('current') ? 8 : 5), pointBackgroundColor: pts.map(color), pointBorderColor: '#06122d' },
      { label: `Target ${m.target_on_time}%`, type: 'line', data: [{ x: Math.min(...pts.map(p => p.x)) * 0.97, y: m.target_on_time }, { x: Math.max(...pts.map(p => p.x)) * 1.03, y: m.target_on_time }], borderColor: '#f5a524', borderDash: [5, 4], pointRadius: 0, borderWidth: 1.5 },
    ] },
    options: { responsive: true, maintainAspectRatio: false, animation: { duration: 200 },
      plugins: { legend: { labels: { color: '#93a8cc', boxWidth: 10, font: { size: 11 } } },
        tooltip: { backgroundColor: '#06122d', borderColor: '#24438a', borderWidth: 1, callbacks: { label: ctx => { const p = ctx.raw; if (!p.c) return ctx.dataset.label; return [`${Object.entries(p.c.counts).map(([k, n]) => n + ' ' + typeLabel(k, R)).join(', ')}`, `${p.y}% on time · ${cur}${Math.round(p.x)}k`]; } } } },
      scales: { x: { title: { display: true, text: `Investment (${cur.trim()} thousand)`, color: '#93a8cc' }, ticks: { color: '#93a8cc' }, grid: { color: 'rgba(120,160,255,.10)' } },
        y: { title: { display: true, text: 'Orders on time %', color: '#93a8cc' }, ticks: { color: '#93a8cc' }, grid: { color: 'rgba(120,160,255,.10)' }, suggestedMax: 100 } } },
  });
}

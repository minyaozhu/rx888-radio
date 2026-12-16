// SPDX-License-Identifier: GPL-3.0-or-later
// WSPR Propagation: beacons heard (great-circle lines from home), the latest spots and a band waterfall.
'use strict';

const $ = (id) => document.getElementById(id);
const api = async (p, o) => { const r = await fetch(p, o); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.json(); };
const esc = (x) => String(x ?? '').replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
const utc = (t) => new Date(t * 1000).toISOString().slice(11, 16);
const BANDS = ['160m', '80m', '60m', '40m', '30m', '20m', '17m', '15m', '12m', '10m', '6m'];
// bandColor, worldMap: worldmap.js (the FT8 page's map)

function gridLL(g) {
  if (!g || !/^[A-R]{2}\d{2}([A-X]{2})?$/i.test(g)) return null;
  g = g.toUpperCase();
  let lon = (g.charCodeAt(0) - 65) * 20 - 180 + (+g[2]) * 2, lat = (g.charCodeAt(1) - 65) * 10 - 90 + (+g[3]);
  if (g.length >= 6) { lon += (g.charCodeAt(4) - 65) * (2 / 24) + 1 / 24; lat += (g.charCodeAt(5) - 65) / 24 + 1 / 48; } else { lon += 1; lat += 0.5; }
  return [lat, lon];
}

const S = {spots: [], info: null, home: null, sel: null};       // sel: 'call|band' (a station on one band)
// a station's dot or line on the map, or its row in the table, selects it (again: unselects)
const map = worldMap('#map', {pickLines: true, onPick: (id) => selectId(S.sel === id ? null : id)});

// ------------------------------------------------------------------ one band everywhere
// As on the FT8 page: the band filter (map, table), the band waterfall and Listen move together; "all" leaves the
// other two where they are. Selecting a station moves the waterfall and Listen to its band (and the filter, unless
// it shows all bands), and the waterfall highlights its transmissions.
function setBand(b, from) {
  if (b !== $('band').value) {
    $('band').value = b;
    if (S.sel && b && !S.sel.endsWith('|' + b)) S.sel = null;
    draw();
  }
  if (b) syncBand(b, from);
}
function syncBand(b, from) {
  if ($('band').value && $('band').value !== b) return setBand(b, from);
  if (from !== 'listen' && window.hfListen && hfListen.setBand) hfListen.setBand(b);
  if (from !== 'fall' && window.wsprFall) wsprFall.setBand(b);
}
window.pageSetBand = setBand;
function selectId(id) {
  S.sel = id;
  if (id) syncBand(id.split('|')[1]);
  draw();
  if (window.wsprFall) wsprFall.draw();
}
$('legend').innerHTML = BANDS.map((b) => `<span><i style="background:${bandColor(b)}"></i>${b}</span>`).join('') + '<span>· line width = signal strength</span>';

function draw() {
  const cut = Date.now() / 1000 - +$('hours').value * 3600, band = $('band').value;
  const spots = S.spots.filter((s) => s.t > cut && (!band || s.band === band) && (!window.statsReset || statsReset.keep(s.t)));
  const best = new Map();                                  // one line per station and band: its best SNR
  for (const s of spots) { const k = s.call + '|' + s.band; if (!best.has(k) || s.snr > best.get(k).snr) best.set(k, s); }
  const heard = new Map();                                 // spots per station, for the dot size
  for (const s of spots) heard.set(s.call, (heard.get(s.call) || 0) + 1);
  const now = Date.now() / 1000, rows = [...best.values()].filter((s) => gridLL(s.grid));
  const fade = (t) => Math.max(0.3, 1 - (now - t) / (+$('hours').value * 3600));
  const far = rows.filter((s) => s.km).sort((a, b) => b.km - a.km).slice(0, 5);
  map.set({
    home: S.home, homeLabel: `Home · ${S.info ? S.info.qth : ''}`,
    lines: S.home ? rows.map((s) => ({id: s.call + '|' + s.band, from: S.home, to: gridLL(s.grid), band: s.band,
      w: Math.max(1, Math.min(4, (s.snr + 30) / 7)), op: 0.7 * fade(s.t), sel: S.sel === s.call + '|' + s.band,
      title: `${s.call} ${s.grid} · ${s.band} · SNR ${s.snr} dB${s.km ? ' · ' + Math.round(s.km).toLocaleString() + ' km' : ''}`})) : [],
    stations: rows.map((s) => ({id: s.call + '|' + s.band, ll: gridLL(s.grid), band: s.band, n: heard.get(s.call), op: fade(s.t),
      sel: S.sel === s.call + '|' + s.band,
      title: `${s.call} ${s.grid} · ${s.band} · SNR ${s.snr} dB${s.dbm != null ? ' · ' + s.dbm + ' dBm' : ''}${s.km ? ' · ' + Math.round(s.km).toLocaleString() + ' km' : ''} · ${utcPt(s.t)}`})),
    labels: [...far, ...rows.filter((s) => S.sel === s.call + '|' + s.band)].map((s) => ({ll: gridLL(s.grid), text: s.call})),
  });
  const calls = new Set(spots.map((s) => s.call));
  $('fSpots').textContent = spots.length; $('fSt').textContent = calls.size;
  const f = spots.filter((s) => s.km).sort((a, b) => b.km - a.km)[0];
  $('fFar').textContent = f ? `${f.call} · ${Math.round(f.km).toLocaleString()} km (${f.band})` : '–';
  $('spots').innerHTML = spots.slice(0, 200).map((s) => `<tr data-grid="${esc(s.grid || '')}" data-id="${esc(s.call + '|' + s.band)}"${S.sel === s.call + '|' + s.band ? ' class="sel"' : ''}><td>${utcPtCell(s.t)}</td><td style="color:${bandColor(s.band)}">${s.band}</td>
    <td>${esc(s.call)}</td><td>${esc(s.grid || '')}</td><td>${s.snr}</td><td>${s.km ? Math.round(s.km).toLocaleString() : ''}</td></tr>`).join('')
    || '<tr><td colspan="6" class="shut">No spots in this period.</td></tr>';
}
$('spots').addEventListener('click', (e) => {
  const tr = e.target.closest('tr[data-grid]'); if (!tr) return;
  selectId(tr.dataset.id); map.focus(gridLL(tr.dataset.grid));
});
$('hours').addEventListener('change', draw);
if (window.statsReset) statsReset.onChange(draw);
$('band').addEventListener('change', () => setBand($('band').value, 'filter'));

function drawMonitor() {
  const i = S.info; if (!i) return;
  $('fMon').className = 'live' + (i.running ? '' : ' off');
  $('fMon').lastChild.textContent = i.running ? `on · ${i.bands.filter((b) => !b.parked).length}/${i.bands.length} bands hearing` : 'stopped';
  $('monBtn').textContent = i.running ? 'Stop WSPR monitor' : 'Start WSPR monitor';
  const notice = !i.decoder ? 'wsprd is not built (see README, WSPR).'
    : !i.running ? 'The WSPR monitor is stopped. Start it to decode beacons every 2 minutes on 11 bands.'
    : i.bands.every((b) => b.parked) ? 'The receiver is on VHF right now, so WSPR is paused; it decodes whenever the HF input is selected. “Switch receiver here” keeps it there.'
    : !S.spots.length ? 'Listening. Spots appear 2 minutes at a time (each beacon transmits for 110 s from an even minute).' : '';
  $('notice').textContent = notice; $('notice').style.display = notice ? '' : 'none';
}
$('monBtn').addEventListener('click', async () => {
  $('monBtn').disabled = true;
  try { S.info = await api('/api/wspr', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({on: !S.info.running})}); }
  catch (e) { alert(e.message); }
  $('monBtn').disabled = false; drawMonitor();
});

async function refresh() {
  try {
    S.info = await api('/api/wspr');
    S.home = gridLL(S.info.qth);
    if (window.hfListen) hfListen.setBands(S.info.bands);
    S.spots = await api(`/api/wspr/spots?since=${Date.now() / 1000 - 24 * 3600}&limit=20000`);
    // every band the monitor decodes (not just those with spots), so the waterfall and Listen can sync to any of them
    const bands = [...new Set(S.info.bands.map((b) => b.band).concat(S.spots.map((s) => s.band)))].sort((a, b) => BANDS.indexOf(a) - BANDS.indexOf(b));
    const prev = $('band').value;
    $('band').innerHTML = '<option value="">all</option>' + bands.map((b) => `<option>${b}</option>`).join('');
    $('band').value = bands.includes(prev) ? prev : '';
    drawMonitor(); draw();
    if (window.wsprFall) { wsprFall.drawBands(); wsprFall.draw(); }
  } catch (e) { $('notice').textContent = 'rxapp not reachable: ' + e.message; $('notice').style.display = ''; }
}
refresh(); setInterval(refresh, 20000);

// the spectrum tile (minispec.js): every band decoded, each band's WSPR segment (dial + 1400-1600 Hz) shaded (the
// band picked stronger); zoom: the picked band's segment
window.miniSpecRange = () => {
  const bands = ((S.info && S.info.bands) || []).slice().sort((a, b) => a.dial_hz - b.dial_hz);
  if (!bands.length) return null;
  const segs = bands.map((b) => ({lo: b.dial_hz + 1400, hi: b.dial_hz + 1600, label: b.band, on: b.band === $('band').value}));
  const lo = segs[0].lo, hi = segs[segs.length - 1].hi, pad = (hi - lo) * 0.02;
  const pick = bands.find((b) => b.band === $('band').value);
  return {lo: Math.max(0, lo - pad), hi: hi + pad, label: `WSPR · ${bands.length} bands · ${(lo / 1e6).toFixed(2)}–${(hi / 1e6).toFixed(2)} MHz`, segs,
          zoom: pick ? {lo: pick.dial_hz + 1000, hi: pick.dial_hz + 2000, label: `WSPR ${pick.band} · ${((pick.dial_hz + 1500) / 1e3).toFixed(1)} kHz`,
                        marks: [{f: pick.dial_hz + 1400, label: ''}, {f: pick.dial_hz + 1600, label: ''}]} : null};
};

// ------------------------------------------------------------------ band waterfall (bandfall.js)
// WSPR sits in 1400-1600 Hz of the dial's USB audio; a beacon is 4 tones 1.46 Hz apart (6 Hz wide) for 110.6 s
// from 1 s into an even minute. So rxapp's rows (rxapp/bandfall.py) are 8192 samples (1.46 Hz bins, a row every
// 0.68 s) of 1380-1620 Hz, and the page shows the last 10 minutes (5 slots). wsprd's frequency is the signal's centre; drift (Hz/min) is ignored.
window.wsprFall = window.bandFall && bandFall({
  api: '/api/wspr/waterfall', what: 'WSPR', hzLo: 1380, hzHi: 1620, keep: 600, slot: () => (S.info && S.info.slot_sec) || 120,
  tick: [10, 50], listSlots: 5, countWord: 'spots',
  bands: () => (S.info && S.info.bands) || [],
  defaultBand: () => $('band').value,
  counts: () => {
    const cut = Date.now() / 1000 - +$('hours').value * 3600, by = new Map();
    for (const s of S.spots) {
      if (s.t <= cut || (window.statsReset && !statsReset.keep(s.t))) continue;
      const b = by.get(s.band) || {n: 0, calls: new Set()};
      b.n++; b.calls.add(s.call); by.set(s.band, b);
    }
    return by;
  },
  decodes: (band, since) => {
    const dial = ((S.info && S.info.bands) || []).find((b) => b.band === band);
    if (!dial) return [];
    return S.spots.filter((s) => s.band === band && s.t > since).map((s) => {
      const hz = s.freq_hz - dial.dial_hz, t0 = s.t + 1 + (s.dt || 0);
      return {id: s.id, s, t: s.t, hz, lo: hz - 3, hi: hz + 3, t0, t1: t0 + 110.6, text: s.msg || `${s.call} ${s.grid || ''} ${s.dbm ?? ''}`,
              color: bandColor(s.band), score: s.snr, time: utc(s.t)};
    });
  },
  role: (d) => (S.sel === d.s.call + '|' + d.s.band ? 'a' : ''),
  pick: (d) => selectId(d.s.call + '|' + d.s.band),
  onBand: (b) => setBand(b, 'fall'),
});

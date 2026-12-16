// SPDX-License-Identifier: GPL-3.0-or-later
// Band waterfall for the weak-signal pages: one band's audio as the decoder hears it, like WSJT-X's waterfall,
// with every decode drawn as a stripe over its trace and labelled. The FT8 / FT4 page (ft8viz.js) and the WSPR
// page (wspr.js) each make one with bandFall({...}), saying what their decodes look like; the page's markup has
// #fallPanel with #fallBands (one-hot band buttons), #fallNote, #fall (canvas) and #fallList.
//
// The rows come from rxapp (rxapp/bandfall.py): the monitors hear every band all the time the receiver is on HF,
// and rxapp keeps each band's rows for the whole window, stamped in air time like the decodes. So a band shows
// its recent past at once; the page asks for the whole window when the band changes, then for newer rows every
// second. Rows are bytes, dB = db_floor + v * db_step. The band buttons show each band's count of decodes in
// the page's window; exactly one is on.
'use strict';
function bandFall(o) {
  // o: {api (rows: GET api?band=&since=), hzLo, hzHi, keep, slot(), tick: [minor, major] Hz, listSlots, countWord, what,
  //     bands() -> [{band, dial_hz}], counts() -> Map(band -> {n, calls: Set}), defaultBand() -> band,
  //     decodes(band, since) -> [{id, t, hz, lo, hi, t0, t1, text, color, score, time}],
  //     role(d) -> '' | 'a' | 'b' (a: the selected station, b: the other end of a selected link),
  //     pick(d), onBand(band) (the user chose a band here)}
  const $f = (id) => document.getElementById(id);
  if (!$f('fallPanel')) return null;
  const F = {band: null, rows: [], info: null, last: 0, busy: false, hits: [], list: []};   // rows: {t, v: Uint8Array}
  const esc = (x) => String(x ?? '').replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);

  // ---------------------------------------------------------------- rows from rxapp
  async function poll(fresh) {
    if (!cur || F.busy || (document.hidden && !fresh)) return;
    const band = cur;
    if (band !== F.band || fresh) { F.band = band; F.rows = []; F.last = 0; }
    F.busy = true;
    try {
      const r = await fetch(`${o.api}?band=${encodeURIComponent(band)}&since=${F.last}`);
      if (!r.ok) throw new Error(r.statusText);
      const d = await r.json();
      if (band !== F.band || !d) return;                     // the band changed while asking
      F.info = d;
      const raw = atob(d.rows), all = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) all[i] = raw.charCodeAt(i);
      d.t.forEach((t, i) => F.rows.push({t, v: all.subarray(i * d.bins, (i + 1) * d.bins)}));
      if (d.t.length) F.last = d.t[d.t.length - 1];
      const cut = Date.now() / 1000 - o.keep;
      while (F.rows.length && F.rows[0].t < cut) F.rows.shift();
      const dial = o.bands().find((b) => b.band === band);
      const age = F.rows.length ? Date.now() / 1000 - F.rows[F.rows.length - 1].t : Infinity;
      $f('fallNote').textContent = age < 6 ? `live · ${dial ? (dial.dial_hz / 1e3).toFixed(1) + ' kHz USB · ' : ''}from the ${o.what} monitor`
        : F.rows.length ? 'no new audio: the receiver is off HF (or the monitor stopped)'
        : `no audio for ${band} yet: the ${o.what} monitor runs while the receiver is on HF`;
    } catch (e) { $f('fallNote').textContent = 'rxapp not reachable'; }
    finally { F.busy = false; }
    draw();
  }

  // ---------------------------------------------------------------- drawing
  // the selected station ('a') white, and with a map link picked, the station at its other end ('b') amber
  const HI = {a: {ink: '#fff', fill: 'rgba(255,255,255,0.18)', col: 'rgba(255,255,255,0.07)'},
              b: {ink: '#ffd84a', fill: 'rgba(255,216,74,0.2)', col: 'rgba(255,216,74,0.08)'}};
  const img = document.createElement('canvas');
  function draw() {
    const cv = $f('fall'), W = cv.clientWidth, H = cv.clientHeight, dpr = devicePixelRatio || 1;
    if (!W) return;
    if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
    const c = cv.getContext('2d'); c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const th = window.specTheme ? specTheme.t() : null, SLOT = o.slot();
    c.fillStyle = th ? th.bg : '#1f2630'; c.fillRect(0, 0, W, H);
    const AX = 18, PH = H - AX, now = Date.now() / 1000, pxs = PH / o.keep;            // px per second
    const yOf = (t) => AX + (now - t) * pxs, xOf = (hz) => (hz - o.hzLo) / (o.hzHi - o.hzLo) * W;
    // the rows: one image (one line per row), each line drawn at its row's air time (gaps stay empty)
    const I = F.info;
    if (F.rows.length && I) {
      const nb = I.bins, n = F.rows.length;
      if (img.width !== nb || img.height !== n) { img.width = nb; img.height = n; }
      const ic = img.getContext('2d'), id = ic.createImageData(nb, n), lut = th ? th.lut : null;
      const all = []; for (const r of F.rows) for (let k = 0; k < nb; k += 7) all.push(r.v[k]);
      all.sort((a, b) => a - b);
      const lo = all[Math.floor(all.length * 0.3)], span = 30 / I.db_step;            // 30 dB above the floor
      for (let j = 0; j < n; j++) {
        const r = F.rows[j].v;
        for (let k = 0; k < nb; k++) {
          const v = Math.max(0, Math.min(255, ((r[k] - lo) / span) * 255 | 0)), q = (j * nb + k) * 4;
          if (lut) { id.data[q] = lut[v * 3]; id.data[q + 1] = lut[v * 3 + 1]; id.data[q + 2] = lut[v * 3 + 2]; } else id.data[q] = id.data[q + 1] = id.data[q + 2] = v;
          id.data[q + 3] = 255;
        }
      }
      ic.putImageData(id, 0, 0);
      c.imageSmoothingEnabled = false;
      const x0 = xOf(I.hz_lo), w = xOf(I.hz_lo + nb * I.bin_hz) - x0, h = Math.max(1, I.hop * pxs);
      for (let j = 0; j < n; j++) {
        const y = yOf(F.rows[j].t + I.hop / 2);
        if (y + h < AX || y > H) continue;
        c.drawImage(img, 0, j, nb, 1, x0, y, w, h + 0.5);
      }
    }
    // axis: audio offset
    c.fillStyle = th ? th.bar : '#29323d'; c.fillRect(0, 0, W, AX);
    c.font = '11px "IBM Plex Mono",ui-monospace,monospace'; c.textBaseline = 'middle';
    c.fillStyle = th ? th.gridText : '#8995a2'; c.strokeStyle = th ? th.grid : '#313b47';
    const [minor, major] = o.tick;
    for (let hz = Math.ceil(o.hzLo / minor) * minor; hz <= o.hzHi; hz += minor) {
      const x = Math.round(xOf(hz)) + 0.5;
      c.beginPath(); c.moveTo(x, AX - (hz % major ? 3 : 6)); c.lineTo(x, AX); c.stroke();
      if (hz % major === 0 && hz < o.hzHi) c.fillText(hz + (hz === Math.ceil(o.hzLo / major) * major ? ' Hz' : ''), x + 3, AX / 2);
    }
    // slot boundaries
    c.setLineDash([4, 4]); c.strokeStyle = th ? th.muted : '#9aa7b4'; c.globalAlpha = 0.55;
    for (let t = Math.floor(now / SLOT) * SLOT; t > now - o.keep; t -= SLOT) {
      const y = Math.round(yOf(t)) + 0.5; c.beginPath(); c.moveTo(0, y); c.lineTo(W, y); c.stroke();
    }
    c.setLineDash([]); c.globalAlpha = 1;
    // every decode as a stripe over its trace; the selected station(s) stand out, with a column at their offset
    F.hits = [];
    const list = F.band ? o.decodes(F.band, now - o.keep - SLOT) : [];
    for (const d of list) d.role = o.role(d);
    F.list = list;
    for (const k of ['a', 'b']) {
      const last = list.find((d) => d.role === k);
      if (!last) continue;
      const x0 = xOf(last.lo), x1 = Math.max(x0 + 3, xOf(last.hi));
      c.fillStyle = HI[k].col; c.fillRect(x0, AX, x1 - x0, PH);
    }
    const stripes = [];
    for (const d of list) {
      const x0 = xOf(d.lo), x1 = Math.max(x0 + 3, xOf(d.hi)), y0 = yOf(d.t1), y1 = yOf(d.t0);
      if (y1 < AX || y0 > H) continue;
      const hi = HI[d.role];
      if (hi) { c.fillStyle = hi.fill; c.fillRect(x0, y0, x1 - x0, y1 - y0); }
      c.strokeStyle = hi ? hi.ink : d.color; c.globalAlpha = hi ? 1 : 0.55; c.lineWidth = hi ? 2 : 1;
      c.strokeRect(x0 + 0.5, Math.max(AX, y0) + 0.5, x1 - x0 - 1, y1 - Math.max(AX, y0) - 1);
      c.globalAlpha = 1; c.lineWidth = 1;
      stripes.push({d, x0: x0 - 2, x1: x1 + 2, y0, y1});
    }
    // the decodes' text: at the slot's top, stacked when they collide
    const placed = [];
    c.font = '600 11px "IBM Plex Mono",ui-monospace,monospace'; c.textBaseline = 'bottom';
    for (const d of list.slice().sort((a, b) => a.lo - b.lo)) {
      const x = Math.min(xOf(d.lo), W - 40), w = c.measureText(d.text).width + 6;
      let y = yOf(d.t + SLOT) + 14;                                       // just below the slot's top line
      while (placed.some((p) => p.x < x + w && x < p.x + p.w && Math.abs(p.y - y) < 13)) y += 13;
      if (y > H || y < AX + 12) continue;
      placed.push({x, y, w});
      const hi = HI[d.role];
      c.fillStyle = 'rgba(0,0,0,0.55)'; c.fillRect(x - 1, y - 13, w, 13);
      c.fillStyle = d.color; c.fillRect(x - 1, y - 13, 2, 13);
      c.fillStyle = hi ? hi.ink : d.color; c.fillText(d.text, x + 4, y - 1);
      if (hi) { c.strokeStyle = hi.ink; c.strokeRect(x - 1.5, y - 13.5, w + 1, 14); }
      F.hits.push({d, x0: x - 1, x1: x - 1 + w, y0: y - 13, y1: y});
    }
    F.hits.push(...stripes);             // labels win where they overlap a stripe
    if (!F.rows.length) {
      c.fillStyle = th ? th.muted : '#9aa7b4'; c.textBaseline = 'middle'; c.font = '13px "Barlow",system-ui,sans-serif';
      c.fillText(F.info ? 'no audio for this band in the window' : 'loading…', 12, AX + 24);
    }
    drawList(now, SLOT);
  }
  function drawList(now, SLOT) {         // the band's decodes of the last slots, newest slot first, by frequency
    const last = F.list.filter((d) => d.t >= now - o.listSlots * SLOT - 2).sort((a, b) => b.t - a.t || a.hz - b.hz);
    const html = last.map((d) => `<li data-id="${esc(d.id)}"${d.role ? ' class="on"' : ''}><span class="hz">${Math.round(d.hz)}</span><span class="sc">${Math.round(d.score)}</span>
      <span class="m" style="border-left:3px solid ${d.color}">${esc(d.text)}</span><span class="ts">${esc(d.time)}</span></li>`).join('')
      || `<li class="none">${F.band ? 'no decodes on ' + esc(F.band) + ' in the last slots' : ''}</li>`;
    const ul = $f('fallList');
    if (ul._html !== html) { ul._html = html; ul.innerHTML = html; }
  }
  function pick(d) { if (d) { o.pick(d); draw(); } }

  // ---------------------------------------------------------------- the band: one-hot buttons
  let cur = '';
  function drawBands() {
    const bands = o.bands().slice().sort((a, b) => a.dial_hz - b.dial_hz).map((b) => b.band);
    if (!bands.length) return;
    if (!bands.includes(cur)) { const p = o.defaultBand(); cur = bands.includes(p) ? p : bands.includes('20m') ? '20m' : bands[0]; }
    const by = o.counts();
    const html = bands.map((b) => { const c = by.get(b) || {n: 0, calls: new Set()};
      return `<button type="button" role="radio" aria-checked="${b === cur}" data-band="${b}" title="${b}: ${c.n} ${o.countWord} · ${c.calls.size} stations">`
        + `<i style="background:${bandColor(b)}"></i>${b}<small>${c.n}</small></button>`; }).join('');
    const el = $f('fallBands');
    if (el._html !== html) { el._html = html; el.innerHTML = html; }    // only when it changed: a redraw between press and release eats the click
  }
  function choose(b) {
    cur = b; drawBands();
    F.band = b; F.rows = []; F.last = 0; draw();
    poll(true);                                // the band's whole window at once
  }
  function setBand(b) {                  // the page moves the waterfall to a band (its band sync)
    if (!o.bands().some((x) => x.band === b) || (F.band === b && cur === b)) return;
    choose(b);
  }

  // ---------------------------------------------------------------- wiring
  $f('fallBands').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-band]'); if (!btn || btn.dataset.band === cur) return;
    choose(btn.dataset.band);
    o.onBand(cur);
  });
  const hitAt = (e) => {
    const b = $f('fall').getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    return F.hits.find((p) => x >= p.x0 && x <= p.x1 && y >= p.y0 && y <= p.y1);
  };
  $f('fall').addEventListener('mousemove', (e) => {
    const h = hitAt(e);
    $f('fall').style.cursor = h ? 'pointer' : 'default';
    $f('fall').title = h ? `${h.d.text} · ${Math.round(h.d.hz)} Hz · ${Math.round(h.d.score)}` : '';
  });
  $f('fall').addEventListener('click', (e) => { const h = hitAt(e); if (h) pick(h.d); });
  $f('fallList').addEventListener('click', (e) => {
    const li = e.target.closest('li[data-id]'); if (li) pick(F.list.find((d) => String(d.id) === li.dataset.id));
  });
  new ResizeObserver(() => draw()).observe($f('fall'));
  setInterval(() => { drawBands(); if (!F.band && cur) choose(cur); else poll(); }, 1000);   // new rows; new decodes come by the page's polling
  addEventListener('load', () => { if (window.specTheme && specTheme.onChange) specTheme.onChange(draw); });   // spectheme.js loads later
  return {setBand, draw, drawBands, band: () => cur};
}

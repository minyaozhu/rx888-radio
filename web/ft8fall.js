// SPDX-License-Identifier: GPL-3.0-or-later
// Band waterfall on the FT8 / FT4 page (after ft8viz.js, whose S, SLOT, PHASES, phase, select and esc it uses):
// one band's 3 kHz, as the decoder hears it, like WSJT-X's waterfall. A USB channel at the band's dial
// frequency streams its audio here (not played); every 2048 samples (~0.17 s at 12 kHz, 5.9 Hz bins, about one
// FT8 tone apart) are one row, newest at the top. Each decode is written on its trace: at its audio offset
// (hz), at the top of its slot, coloured by where the QSO is. Slot boundaries are dashed. Beside it, the band's
// decodes of the last slots by frequency (WSJT-X's Band Activity); clicking one, or a label, selects it.
'use strict';
(function () {
  const box = document.getElementById('fallPanel');
  if (!box) return;
  const N = 2048, HZ_MAX = 3000, KEEP_S = 75;
  const F = {ssrc: null, band: null, ws: null, rate: 12000, buf: new Float32Array(0), rows: [], hits: [], on: false, retry: null};
  const $f = (id) => document.getElementById(id);
  const req = async (m, p, b) => { const r = await fetch(p, b === undefined ? {method: m} : {method: m, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.json(); };

  // ---------------------------------------------------------------- FFT (radix 2, in place)
  const hann = new Float32Array(N).map((_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1)));
  const re = new Float32Array(N), im = new Float32Array(N);
  function fft() {
    for (let i = 1, j = 0; i < N; i++) {
      let bit = N >> 1; for (; j & bit; bit >>= 1) j ^= bit; j ^= bit;
      if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; }
    }
    for (let len = 2; len <= N; len <<= 1) {
      const a = -2 * Math.PI / len, wr = Math.cos(a), wi = Math.sin(a);
      for (let i = 0; i < N; i += len) {
        let cr = 1, ci = 0;
        for (let k = 0; k < len / 2; k++) {
          const p = i + k, q = p + len / 2, tr = re[q] * cr - im[q] * ci, ti = re[q] * ci + im[q] * cr;
          re[q] = re[p] - tr; im[q] = im[p] - ti; re[p] += tr; im[p] += ti;
          const nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
        }
      }
    }
  }
  function row(samples) {               // dB per bin, 0..HZ_MAX
    for (let i = 0; i < N; i++) { re[i] = samples[i] * hann[i]; im[i] = 0; }
    fft();
    const nb = Math.min(N / 2, Math.ceil(HZ_MAX / (F.rate / N))), out = new Float32Array(nb);
    for (let k = 0; k < nb; k++) out[k] = 10 * Math.log10(re[k] * re[k] + im[k] * im[k] + 1e-12);
    return out;
  }

  // ---------------------------------------------------------------- audio in
  function onAudio(e) {
    const rate = new DataView(e.data).getUint32(0, true), pcm = new Int16Array(e.data, 4);
    if (!pcm.length) return;
    F.rate = rate;
    const b = new Float32Array(F.buf.length + pcm.length); b.set(F.buf);
    for (let k = 0; k < pcm.length; k++) b[F.buf.length + k] = pcm[k] / 32768;
    F.buf = b;
    const now = Date.now() / 1000;
    let added = false;
    while (F.buf.length >= N) {
      F.rows.push({t: now - (F.buf.length - N) / rate, db: row(F.buf.subarray(0, N))});
      F.buf = F.buf.slice(N); added = true;
    }
    if (added) { const cut = now - KEEP_S; while (F.rows.length && F.rows[0].t < cut) F.rows.shift(); draw(); }
  }
  function connect() {
    clearTimeout(F.retry);
    if (F.ws) { F.ws.onmessage = F.ws.onclose = null; F.ws.close(); F.ws = null; }
    if (!F.on || !F.ssrc) return;
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + `/ws/audio/${F.ssrc}`);
    ws.binaryType = 'arraybuffer';
    ws.onmessage = onAudio;
    ws.onclose = (e) => {                // rxapp restart or a blip; 4404: the channel is gone, make it again
      if (F.ws !== ws || !F.on) return;
      F.ws = null;
      F.retry = setTimeout(async () => {
        if (!F.on) return;
        try { if (e.code === 4404) F.ssrc = await make(); } catch (err) { /* rxapp still starting */ }
        connect();
      }, 1000);
    };
    F.ws = ws;
  }
  const dialOf = (band) => ((S.info && S.info.bands) || []).find((b) => b.band === band);
  const make = async () => (await req('POST', '/api/channels', {freq_hz: dialOf(F.band).dial_hz, mode: 'usb', band: 'hf', label: 'ft8 waterfall'})).ssrc;

  async function start() {
    F.band = $f('fallBand').value;
    if (!dialOf(F.band)) return;
    $f('fallNote').textContent = 'starting…';
    try {
      const h = await req('GET', '/api/health');
      if (h.band !== 'hf') { $f('fallNote').textContent = 'the receiver is on VHF; the waterfall runs when it is back on HF'; return; }
      F.ssrc = await make();
      F.on = true; F.rows = []; F.buf = new Float32Array(0);
      connect();
      $f('fallNote').textContent = `${(dialOf(F.band).dial_hz / 1e3).toFixed(1)} kHz USB · 0–3000 Hz`;
    } catch (e) { $f('fallNote').textContent = 'could not start: ' + e.message; }
    sync();
  }
  function stop() {
    F.on = false; connect();
    if (F.ssrc) { fetch(`/api/channels/${F.ssrc}`, {method: 'DELETE'}).catch(() => {}); F.ssrc = null; }
    $f('fallNote').textContent = ''; sync(); draw();
  }
  async function retune() {
    F.band = $f('fallBand').value; F.rows = []; F.buf = new Float32Array(0);
    try { await req('PATCH', `/api/channels/${F.ssrc}`, {freq_hz: dialOf(F.band).dial_hz, mode: 'usb'}); }
    catch (e) { stop(); return start(); }
    $f('fallNote').textContent = `${(dialOf(F.band).dial_hz / 1e3).toFixed(1)} kHz USB · 0–3000 Hz`;
    draw();
  }
  function sync() { $f('fallBtn').textContent = F.on ? 'Stop' : 'Start'; $f('fallBtn').setAttribute('aria-pressed', F.on ? 'true' : 'false'); }

  // ---------------------------------------------------------------- drawing
  const img = document.createElement('canvas');
  function decodes(now) {               // this band's decodes whose slot is on screen, by frequency
    if (!F.band) return [];
    const out = [];
    for (let i = S.all.length - 1; i >= 0 && S.all[i].t > now - KEEP_S - SLOT; i--) if (S.all[i].band === F.band) out.push(S.all[i]);
    return out;
  }
  function draw() {
    const cv = $f('fall'), W = cv.clientWidth, H = cv.clientHeight, dpr = devicePixelRatio || 1;
    if (!W) return;
    if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
    const c = cv.getContext('2d'); c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const th = window.specTheme ? specTheme.t() : null;
    c.fillStyle = th ? th.bg : '#1f2630'; c.fillRect(0, 0, W, H);
    const AX = 18, PH = H - AX, now = Date.now() / 1000, pxs = PH / KEEP_S;           // px per second
    const yOf = (t) => AX + (now - t) * pxs, xOf = (hz) => hz / HZ_MAX * W;
    // the rows: one image, row i at its arrival time
    if (F.rows.length) {
      const nb = F.rows[0].db.length, n = F.rows.length;
      if (img.width !== nb || img.height !== n) { img.width = nb; img.height = n; }
      const ic = img.getContext('2d'), id = ic.createImageData(nb, n), lut = th ? th.lut : null;
      const all = []; for (const r of F.rows) for (let k = 0; k < nb; k += 7) all.push(r.db[k]);
      all.sort((a, b) => a - b);
      const lo = all[Math.floor(all.length * 0.3)], span = 30;
      for (let j = 0; j < n; j++) {
        const r = F.rows[n - 1 - j].db;
        for (let k = 0; k < nb; k++) {
          const v = Math.max(0, Math.min(255, ((r[k] - lo) / span) * 255 | 0)), o = (j * nb + k) * 4;
          if (lut) { id.data[o] = lut[v * 3]; id.data[o + 1] = lut[v * 3 + 1]; id.data[o + 2] = lut[v * 3 + 2]; } else id.data[o] = id.data[o + 1] = id.data[o + 2] = v;
          id.data[o + 3] = 255;
        }
      }
      ic.putImageData(id, 0, 0);
      const top = yOf(F.rows[n - 1].t), bottom = yOf(F.rows[0].t);
      c.imageSmoothingEnabled = false;
      c.drawImage(img, 0, 0, nb, n, 0, top, nb * (F.rate / N) / HZ_MAX * W, Math.max(1, bottom - top));
    }
    // axis: audio offset
    c.fillStyle = th ? th.bar : '#29323d'; c.fillRect(0, 0, W, AX);
    c.font = '11px "IBM Plex Mono",ui-monospace,monospace'; c.textBaseline = 'middle';
    c.fillStyle = th ? th.gridText : '#8995a2'; c.strokeStyle = th ? th.grid : '#313b47';
    for (let hz = 0; hz <= HZ_MAX; hz += 250) {
      const x = Math.round(xOf(hz)) + 0.5;
      c.beginPath(); c.moveTo(x, AX - (hz % 500 ? 3 : 6)); c.lineTo(x, AX); c.stroke();
      if (hz % 500 === 0 && hz < HZ_MAX) c.fillText(hz + (hz ? '' : ' Hz'), x + 3, AX / 2);
    }
    // slot boundaries
    c.setLineDash([4, 4]); c.strokeStyle = th ? th.muted : '#9aa7b4'; c.globalAlpha = 0.55;
    for (let t = Math.floor(now / SLOT) * SLOT; t > now - KEEP_S; t -= SLOT) {
      const y = Math.round(yOf(t)) + 0.5; c.beginPath(); c.moveTo(0, y); c.lineTo(W, y); c.stroke();
    }
    c.setLineDash([]); c.globalAlpha = 1;
    // decodes on their traces: the label sits at the slot's start (the trace's bottom end), stacked when they collide
    F.hits = [];
    const placed = [];
    c.font = '600 11px "IBM Plex Mono",ui-monospace,monospace'; c.textBaseline = 'bottom';
    for (const r of decodes(now).sort((a, b) => a.hz - b.hz)) {
      const x = xOf(r.hz), w = c.measureText(r.msg).width + 6;
      let y = yOf(r.t + SLOT) + 14;                                       // just below the slot's top line
      while (placed.some((p) => p.x < x + w && x < p.x + p.w && Math.abs(p.y - y) < 13)) y += 13;
      if (y > H || y < AX + 12) continue;
      placed.push({x, y, w});
      const col = getComputedStyle(document.documentElement).getPropertyValue(PHASES[phase(r)].v).trim() || '#fff';
      c.fillStyle = 'rgba(0,0,0,0.55)'; c.fillRect(x - 1, y - 13, w, 13);
      c.fillStyle = col; c.fillRect(x - 1, y - 13, 2, 13);
      c.fillStyle = S.sel === r ? '#fff' : col; c.fillText(r.msg, x + 4, y - 1);
      if (S.sel === r) { c.strokeStyle = '#fff'; c.strokeRect(x - 1.5, y - 13.5, w + 1, 14); }
      F.hits.push({r, x0: x - 1, x1: x - 1 + w, y0: y - 13, y1: y});
    }
    if (!F.rows.length) {
      c.fillStyle = th ? th.muted : '#9aa7b4'; c.textBaseline = 'middle'; c.font = '13px "Barlow",system-ui,sans-serif';
      c.fillText(F.on ? 'waiting for audio…' : 'Press Start to see the band', 12, AX + 24);
    }
    drawList(now);
  }
  function drawList(now) {
    const last = decodes(now).filter((r) => r.t >= now - 3 * SLOT - 2).sort((a, b) => b.t - a.t || a.hz - b.hz);
    const html = last.map((r) => `<li data-id="${r.id}"${S.sel === r ? ' class="on"' : ''}><span class="hz">${Math.round(r.hz)}</span><span class="sc">${r.score.toFixed(0)}</span>
      <span class="m" style="border-left:3px solid var(${PHASES[phase(r)].v})">${esc(r.msg)}</span><span class="ts">${new Date(r.t * 1000).toISOString().slice(14, 19)}</span></li>`).join('')
      || `<li class="none">${F.band ? 'no decodes on ' + esc(F.band) + ' in the last slots' : ''}</li>`;
    const ul = $f('fallList');
    if (ul._html !== html) { ul._html = html; ul.innerHTML = html; }
  }
  function pick(r) { if (r && typeof select === 'function') { select(r, false); draw(); } }

  // ---------------------------------------------------------------- wiring
  function fillBands() {
    const bands = ((S.info && S.info.bands) || []).map((b) => b.band);
    const key = bands.join();
    if (!bands.length || $f('fallBand')._key === key) return;
    $f('fallBand')._key = key;
    const was = $f('fallBand').value;
    $f('fallBand').innerHTML = bands.map((b) => `<option>${b}</option>`).join('');
    $f('fallBand').value = bands.includes(was) ? was : bands.includes(S.band) ? S.band : bands.includes('20m') ? '20m' : bands[0];
  }
  $f('fallBtn').addEventListener('click', () => (F.on ? stop() : start()));
  $f('fallBand').addEventListener('change', () => { if (F.on) retune(); else { F.band = $f('fallBand').value; draw(); } });
  $f('fall').addEventListener('click', (e) => {
    const b = $f('fall').getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    const h = F.hits.find((p) => x >= p.x0 && x <= p.x1 && y >= p.y0 && y <= p.y1); if (h) pick(h.r);
  });
  $f('fallList').addEventListener('click', (e) => {
    const li = e.target.closest('li[data-id]'); if (li) pick(S.all.find((r) => r.id === +li.dataset.id));
  });
  addEventListener('pagehide', () => { if (F.ssrc) fetch(`/api/channels/${F.ssrc}`, {method: 'DELETE', keepalive: true}).catch(() => {}); });
  new ResizeObserver(() => draw()).observe($f('fall'));
  setInterval(() => { fillBands(); if (!F.band) F.band = $f('fallBand').value; if (!F.on) draw(); }, 1000);   // new decodes (ft8viz polls every 5 s)
  addEventListener('load', () => { if (window.specTheme && specTheme.onChange) specTheme.onChange(draw); });   // spectheme.js loads later
})();

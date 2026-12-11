// SPDX-License-Identifier: GPL-3.0-or-later
// Broadcast TV tab: pick a channel, watch one of its programs (HLS from rxapp, played with hls.js or natively in
// Safari), record it, find the stations on the air, play back recordings. rxapp/tv.py does the work.
'use strict';
(function () {
  const $ = (id) => document.getElementById(id);
  const chanSel = $('chan'), video = $('video');
  let st = {}, hls = null, playing = null, scanning = false;

  const lowHz = (n) => n <= 4 ? 54e6 + (n - 2) * 6e6 : n <= 6 ? 76e6 + (n - 5) * 6e6
    : n <= 13 ? 174e6 + (n - 7) * 6e6 : 470e6 + (n - 14) * 6e6;
  const mhz = (n) => ((lowHz(n) + 3e6) / 1e6).toFixed(0);
  for (let n = 2; n <= 36; n++) chanSel.add(new Option(`${n} · ${mhz(n)} MHz`, n));
  try { chanSel.value = localStorage.getItem('tv.channel') || '20'; } catch (e) { chanSel.value = '20'; }

  async function api(path, body, method) {
    const r = await fetch('/api/tv' + path, body === undefined && !method ? {cache: 'no-store'} :
      {method: method || 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || r.statusText);
    return j;
  }
  const say = (t) => { $('msg').textContent = t || ''; };

  // ---- the player
  function attach() {
    const src = '/api/tv/live/live.m3u8';
    if (playing === src) return;
    detach();
    playing = src;
    if (window.Hls && Hls.isSupported()) {
      hls = new Hls({liveSyncDurationCount: 3, manifestLoadingMaxRetry: 30, manifestLoadingRetryDelay: 1000});
      hls.loadSource(src); hls.attachMedia(video);
      hls.on(Hls.Events.ERROR, (_, d) => {
        if (!d.fatal) return;
        if (d.type === Hls.ErrorTypes.NETWORK_ERROR) hls.startLoad(); else if (d.type === Hls.ErrorTypes.MEDIA_ERROR) hls.recoverMediaError();
      });
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = src;
    } else { say('This browser cannot play HLS video.'); return; }
    play();
  }
  // The browser may refuse to start with sound (no click on this page yet): start muted rather than not at all.
  function play() {
    video.play().catch(() => {
      if (video.muted) return;
      video.muted = true;
      video.play().then(() => say('Playing muted: the browser wanted a click first. Unmute with the speaker button.')).catch(() => {});
    });
  }
  // A gap in the stream's timeline (a fade, a moment of lost data) leaves the player waiting at the hole for
  // ever: if the picture hasn't moved for 4 s while playing, jump to the live edge, and if that doesn't help,
  // load the stream again.
  let lastT = -1, stuckSince = 0, jumps = 0;
  setInterval(() => {
    if (!playing || video.paused) { stuckSince = 0; return; }
    const now = Date.now();
    if (video.currentTime !== lastT) { lastT = video.currentTime; stuckSince = 0; jumps = 0; return; }
    if (!stuckSince) { stuckSince = now; return; }
    if (now - stuckSince < 4000) return;
    stuckSince = now;
    const edge = hls && hls.liveSyncPosition;
    if (edge && jumps < 2 && edge > video.currentTime + 1) { jumps++; video.currentTime = edge; play(); }
    else { jumps = 0; const p = playing; detach(); if (p) attach(); }
  }, 1000);

  function detach() {
    if (hls) { hls.destroy(); hls = null; }
    if (playing) { video.removeAttribute('src'); video.load(); }
    playing = null;
  }

  // ---- state
  const dur = (s) => { s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return `${m}:${String(s % 60).padStart(2, '0')}`; };
  function render() {
    const on = !['off', 'error'].includes(st.state) && st.state !== 'scanning';
    const noTv = !!(window.REGION && !REGION.tv);
    $('watch').disabled = noTv || scanning || st.state === 'scanning' || (st.missing || []).length > 0;
    $('stop').disabled = !on;
    $('scan').disabled = noTv || on || scanning || st.state === 'scanning' || (st.missing || []).length > 0;
    const rec = $('rec');
    rec.disabled = st.state !== 'live';
    rec.classList.toggle('on', !!st.recording);
    rec.setAttribute('aria-pressed', st.recording ? 'true' : 'false');
    rec.textContent = st.recording ? '■ Stop recording' : '● Record';
    $('rectime').textContent = st.recording ? `REC ${dur(Date.now() / 1000 - st.recording.started)}` : '';

    // Europe and elsewhere (the region setting): over-the-air TV is DVB-T / DVB-T2, which this can't decode
    const miss = st.missing || [];
    $('missing').hidden = !miss.length && !noTv;
    $('missing').textContent = noTv ? 'This decodes ATSC 1.0 TV (North America, South Korea). DVB-T / DVB-T2, used in your region, isn\'t supported.'
      : miss.length ? 'Needs: ' + miss.join('; ') : '';

    const progs = $('progs');
    progs.replaceChildren(...(st.programs || []).filter((p) => p.kind === 'tv').map((p) => {
      const b = document.createElement('button');
      b.className = 'prog'; b.type = 'button';
      b.setAttribute('aria-pressed', p.program === st.program ? 'true' : 'false');
      b.textContent = p.major != null ? `${p.major}.${p.minor}` : `Program ${p.program}`;
      const s = document.createElement('small'); s.textContent = p.name || `program ${p.program}`;
      b.append(s);
      b.onclick = async () => {
        if (p.program === st.program) return;
        try { st = await api('/program', {program: p.program}); detach(); render(); } catch (e) { say(e.message); }
      };
      return b;
    }));

    const cls = st.state === 'live' ? 'live' : st.state === 'error' ? 'err' : on ? 'wait' : '';
    const label = {off: 'Off', tuning: 'Tuning…', searching: 'Locking on…', live: 'Live', scanning: 'Searching stations', error: 'Error'}[st.state] || st.state;
    const f = [`<span><span class="dot ${cls}"></span>${label}</span>`];
    if (st.channel) f.push(`<span><b>CH</b>${st.channel} · ${(st.center_hz / 1e6).toFixed(0)} MHz</span>`);
    if (on && st.packets_s) f.push(`<span><b>STREAM</b>${st.mbps.toFixed(1)} Mb/s</span>`);
    if (on && st.iq && st.iq.lost_ms) f.push(`<span><b>IQ LOST</b>${(st.iq.lost_ms / 1000).toFixed(1)} s</span>`);
    if (on && st.bad_pct != null) f.push(`<span><b>ERRORS</b>${st.bad_pct < 0.05 ? '<0.05' : st.bad_pct.toFixed(st.bad_pct < 10 ? 2 : 0)} %</span>`);
    $('facts').innerHTML = f.join('');
    if (st.error) say(st.error);              // also why it stopped: another tab took the tuner
    renderReceiver(st.receiver);

    if (st.state === 'live' && st.live) attach(); else if (st.state !== 'live') detach();
    renderStations();
  }

  // who has the receiver (instead of the other pages' "Switch receiver here" button: Watch / Find stations take it,
  // Stop gives it back to the page that had it)
  function renderReceiver(rx) {
    const el = $('rxLine');
    if (!el || !rx) return;
    const b = (cls, text) => { const x = document.createElement('b'); if (cls) x.className = cls; x.textContent = text; return x; };
    const back = (l) => (l === 'rotating through all windows' ? 'the voice session rotating through all windows' : l);
    if (rx.held) {
      el.replaceChildren('Receiver: ', b('held', 'held by the TV'), ` · Stop gives it back to ${back(rx.returns_to)}`);
    } else if (rx.focus === 'pause') {
      el.replaceChildren('Receiver: ', b('', 'paused for manual tuning'), ' · Watch or Find stations takes it');
    } else {
      el.replaceChildren('Receiver: on ', b('', rx.label), ' · Watch or Find stations takes it, Stop gives it back');
    }
  }

  function renderStations() {
    const tb = $('stations'), list = st.stations || [];
    if (!list.length) {
      tb.innerHTML = `<tr><td colspan="5" class="empty">${scanning ? 'Searching…' : 'None found yet. Find stations takes about a minute.'}</td></tr>`;
      return;
    }
    tb.replaceChildren(...list.map((s) => {
      const tr = document.createElement('tr');
      const can = s.kind === 'atsc1';
      tr.innerHTML = `<td>${s.channel}</td><td>${mhz(s.channel)}</td>
        <td><span class="tag ${can ? 'ok' : ''}" title="${can ? 'ATSC 1.0: can be decoded here' : 'No pilot: probably ATSC 3.0, which this can\'t decode'}">${can ? 'ATSC 1.0' : 'ATSC 3.0?'}</span></td>
        <td class="num">${s.level_db.toFixed(0)} dB</td><td></td>`;
      if (can) {
        const b = document.createElement('button'); b.textContent = 'Watch';
        b.disabled = scanning || st.state === 'scanning';
        b.onclick = () => { chanSel.value = s.channel; start(); };
        tr.lastElementChild.append(b);
      }
      return tr;
    }));
  }

  let wasRecording = null;
  async function refresh() {
    try { st = await api(''); render(); } catch (e) { return; /* rxapp restarting */ }
    const rec = st.recording ? st.recording.file : '';
    if (wasRecording !== null && rec !== wasRecording) loadRecs();   // started or ended, here or elsewhere
    wasRecording = rec;
  }

  async function start() {
    say('');
    try { localStorage.setItem('tv.channel', chanSel.value); } catch (e) { /* private window */ }
    $('watch').disabled = true;
    try { detach(); st = await api('/start', {channel: +chanSel.value}); } catch (e) { say(e.message); }
    render();
  }
  $('watch').onclick = start;
  $('stop').onclick = async () => {
    $('stop').disabled = true;
    try { st = await api('/stop'); } catch (e) { say(e.message); }
    detach(); render(); loadRecs();
  };
  $('rec').onclick = async () => {
    $('rec').disabled = true;
    try { st = await api('/record', {on: !st.recording}); } catch (e) { say(e.message); }
    render(); loadRecs();
  };
  $('scan').onclick = async () => {
    scanning = true; say(''); render();
    const bar = $('scanBar'); bar.hidden = false;
    try {
      const found = await postStream('/api/tv/scan', {}, (p) => {
        bar.firstElementChild.style.width = `${100 * p.done / p.total}%`;
        $('scanNote').textContent = `channel ${p.done} of ${p.total} · ${p.found.length} found`;
        st.stations = p.found; renderStations();
      });
      $('scanNote').textContent = `${found.length} station${found.length === 1 ? '' : 's'} found`;
    } catch (e) { say(e.message); $('scanNote').textContent = ''; }
    scanning = false; bar.hidden = true;
    refresh();
  };

  // ---- recordings
  const size = (b) => b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b > 1e6 ? `${(b / 1e6).toFixed(0)} MB` : `${Math.max(1, Math.round(b / 1e3))} kB`;
  async function loadRecs() {
    let list = [];
    try { list = await (await fetch('/api/tv/recordings', {cache: 'no-store'})).json(); } catch (e) { return; }
    const tb = $('recs');
    if (!list.length) { tb.innerHTML = '<tr><td colspan="5" class="empty">No recordings yet.</td></tr>'; return; }
    tb.replaceChildren(...list.map((r) => {
      const tr = document.createElement('tr');
      const t = new Date(r.started * 1000);
      const len = r.ended ? dur(r.ended - r.started) : (st.recording && st.recording.file === r.file ? 'recording' : '—');
      tr.innerHTML = `<td>${t.toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'})}</td>
        <td>${r.label}${r.name ? ' · ' + r.name : ''} <span class="empty">(ch ${r.channel})</span></td>
        <td class="num">${len}</td><td class="num">${size(r.bytes || 0)}</td><td class="row" style="justify-content:flex-end"></td>`;
      const cell = tr.lastElementChild, url = '/api/tv/recordings/' + encodeURIComponent(r.file);
      const play = document.createElement('button'); play.textContent = 'Play';
      play.onclick = () => {
        const v = document.createElement('video'); v.controls = true; v.src = url; v.autoplay = true;
        $('player').replaceChildren(v);
      };
      const dl = document.createElement('a'); dl.href = url; dl.download = r.file; dl.textContent = 'Download';
      dl.className = 'mono'; dl.style.fontSize = '13px';
      const del = document.createElement('button'); del.textContent = 'Delete';
      del.disabled = len === 'recording';
      del.onclick = async () => {
        if (!confirm(`Delete ${r.file}?`)) return;
        try { await api('/recordings/' + encodeURIComponent(r.file), undefined, 'DELETE'); } catch (e) { say(e.message); }
        $('player').replaceChildren(); loadRecs();
      };
      cell.append(play, dl, del);
      return tr;
    }));
  }

  // ---- spectrum: the channel's 8 MHz as tv_iq sees it, five times a second, with a waterfall under it. A tile in
  // the header's top right corner like the other tabs' (minispec.js), drawn in the same spectrum theme (spectheme.js),
  // but fed from the TV receiver itself rather than the shared panel feed: 7.8 kHz bins of exactly this channel.
  const specCv = $('spec'), wfCv = $('wf');
  let smooth = null, range = null, specBusy = false, lastSpecT = 0, lastSp = null;
  const T = () => window.specTheme ? specTheme.t() : {bg: '#1f2630', grid: '#313b47', gridText: '#8995a2', trace: '#6cc4ff', mark: '#e98fc0', lut: null};
  if (window.specTheme) $('specBar').append(specTheme.button());
  function fit(cv) {
    const dpr = window.devicePixelRatio || 1, w = Math.round(cv.clientWidth * dpr), h = Math.round(cv.clientHeight * dpr);
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; return true; }
    return false;
  }
  function blank(note) {
    const t = T();
    for (const cv of [specCv, wfCv]) { fit(cv); const c = cv.getContext('2d'); c.fillStyle = t.bg; c.fillRect(0, 0, cv.width, cv.height); }
    if (note) {
      const c = specCv.getContext('2d'), dpr = window.devicePixelRatio || 1;
      c.fillStyle = t.gridText; c.font = `${12 * dpr}px -apple-system, system-ui, sans-serif`; c.textAlign = 'center';
      c.fillText(note, specCv.width / 2, specCv.height / 2); c.textAlign = 'left';
    }
  }
  function drawSpec(sp, scroll) {
    const t = T(), db = sp.db, n = db.length, f0 = sp.center_hz - sp.span_hz / 2, binHz = sp.span_hz / n;
    const bin = (hz) => (hz - f0) / binHz;
    if (scroll) {
      if (!smooth || smooth.length !== n) smooth = Float32Array.from(db);
      else for (let i = 0; i < n; i++) smooth[i] += 0.35 * (db[i] - smooth[i]);
    }
    // scale from what's inside the channel, eased so it doesn't jump
    const lo0 = Math.max(0, Math.floor(bin(sp.channel_hz[0]))), hi0 = Math.min(n, Math.ceil(bin(sp.channel_hz[1])));
    const inband = Array.from(smooth.slice(lo0, hi0)).sort((a, b) => a - b);
    const want = [inband[Math.floor(inband.length * 0.02)] - 25, inband[inband.length - 1] + 6];
    range = range ? [range[0] + 0.1 * (want[0] - range[0]), range[1] + 0.1 * (want[1] - range[1])] : want;
    const [dbLo, dbHi] = range;

    const resized = fit(specCv);
    const c = specCv.getContext('2d'), W = specCv.width, H = specCv.height, d = window.devicePixelRatio || 1;
    const x = (i) => (i / n) * W, y = (v) => H - ((v - dbLo) / (dbHi - dbLo)) * H;
    c.fillStyle = t.bg; c.fillRect(0, 0, W, H);
    c.font = `${10 * d}px ui-monospace, Menlo, monospace`;
    // outside the 6 MHz channel: dimmed
    c.fillStyle = t.grid; c.globalAlpha = 0.45;
    c.fillRect(0, 0, x(bin(sp.channel_hz[0])), H); c.fillRect(x(bin(sp.channel_hz[1])), 0, W, H);
    c.globalAlpha = 1;
    // grid: every MHz, every 10 dB
    c.strokeStyle = t.grid; c.fillStyle = t.gridText; c.lineWidth = 1;
    for (let mhz = Math.ceil(f0 / 1e6); mhz * 1e6 <= f0 + sp.span_hz; mhz++) {
      const px = Math.round(x(bin(mhz * 1e6))) + 0.5;
      c.beginPath(); c.moveTo(px, 0); c.lineTo(px, H); c.stroke();
      c.fillText(`${mhz} MHz`, px + 3 * d, H - 4 * d);
    }
    for (let v = Math.ceil(dbLo / 10) * 10; v < dbHi; v += 10) {
      const py = Math.round(y(v)) + 0.5;
      c.beginPath(); c.moveTo(0, py); c.lineTo(W, py); c.stroke();
      c.fillText(`${v}`, 3 * d, py - 3 * d);
    }
    // pilot
    const pp = Math.round(x(bin(sp.pilot_hz))) + 0.5;
    c.strokeStyle = t.mark; c.lineWidth = d; c.setLineDash([3 * d, 3 * d]);
    c.beginPath(); c.moveTo(pp, 0); c.lineTo(pp, H); c.stroke(); c.setLineDash([]);
    c.fillStyle = t.mark; c.fillText('pilot', pp + 3 * d, 12 * d);
    // this frame faintly, the average on top; only the channel and a little either side (radiod's filter ends at
    // ±3.2 MHz, and beyond it there is nothing to draw)
    const t0 = Math.max(0, Math.floor(bin(sp.channel_hz[0] - 0.2e6))), t1 = Math.min(n, Math.ceil(bin(sp.channel_hz[1] + 0.2e6)));
    const trace = (arr, width, alpha) => {
      c.strokeStyle = t.trace; c.lineWidth = width * d; c.globalAlpha = alpha; c.beginPath();
      for (let i = t0; i < t1; i++) { const px = x(i + 0.5), py = Math.min(H, y(arr[i])); i > t0 ? c.lineTo(px, py) : c.moveTo(px, py); }
      c.stroke(); c.globalAlpha = 1;
    };
    trace(db, 1, 0.3);
    trace(smooth, 1.3, 1);

    // waterfall: one CSS pixel per spectrum, newest on top (105 px at five a second: about 20 s)
    const wr = fit(wfCv) || resized;
    const w = wfCv.getContext('2d'), WW = wfCv.width, WH = wfCv.height, rh = Math.max(1, Math.round(d));
    if (wr) { w.fillStyle = t.bg; w.fillRect(0, 0, WW, WH); }
    if (scroll) {
      w.drawImage(wfCv, 0, 0, WW, WH - rh, 0, rh, WW, WH - rh);
      const row = w.createImageData(WW, rh);
      for (let px = 0; px < WW; px++) {
        const i = Math.min(n - 1, Math.floor(px / WW * n));
        const k = i < t0 || i >= t1 ? 0 : Math.max(0, Math.min(255, Math.round((db[i] - dbLo) / (dbHi - dbLo) * 255)));
        const rgb = t.lut ? [t.lut[k * 3], t.lut[k * 3 + 1], t.lut[k * 3 + 2]] : [k, k, k];
        for (let r = 0; r < rh; r++) row.data.set([rgb[0], rgb[1], rgb[2], 255], (r * WW + px) * 4);
      }
      w.putImageData(row, 0, 0);
    }

    // readout: in-band level, pilot above the data, ripple (multipath shows as dips and tilt)
    const pilotBin = Math.round(bin(sp.pilot_hz)), mid = inband[Math.floor(inband.length / 2)];
    const flat = Array.from(smooth.slice(Math.floor(bin(sp.channel_hz[0] + 0.5e6)), Math.ceil(bin(sp.channel_hz[1] - 0.3e6)))).sort((a, b) => a - b);
    const ripple = (flat[Math.floor(flat.length * 0.95)] - flat[Math.floor(flat.length * 0.05)]) / 2;
    const pilotUp = Math.max(...Array.from(smooth.slice(pilotBin - 2, pilotBin + 3))) - mid;
    $('specLabel').textContent = `CH ${st.channel} · ${(sp.channel_hz[0] / 1e6).toFixed(0)}–${(sp.channel_hz[1] / 1e6).toFixed(0)} MHz`;
    $('specFacts').innerHTML = `in-band <em>${mid.toFixed(0)} dB</em> · ` +
      `<span title="How far the pilot stands above the data around it">pilot <em>+${pilotUp.toFixed(1)} dB</em></span> · ` +
      `<span title="Half the spread of the in-band level; a flat channel is under ±2 dB, multipath makes dips">ripple <em>±${ripple.toFixed(1)} dB</em></span>`;
  }
  let specShown = null;
  async function pollSpec() {
    const on = ['tuning', 'searching', 'live'].includes(st.state);
    if (!on) {
      if (specShown !== 'off') {
        specShown = 'off'; smooth = null; range = null; lastSp = null;
        $('specLabel').textContent = 'TV channel'; $('specFacts').textContent = '';
        $('specSt').textContent = st.state === 'scanning' ? 'searching stations' : 'off'; $('specSt').className = 'ms-st';
        blank('Watch a channel to see its spectrum');
      }
      return;
    }
    if (specBusy || document.hidden) return;
    specBusy = true;
    try {
      const r = await fetch('/api/tv/spectrum', {cache: 'no-store'});
      if (r.status === 200) {
        const sp = await r.json();
        if (sp.t !== lastSpecT) {
          lastSpecT = sp.t; lastSp = sp; specShown = 'live'; drawSpec(sp, true);
          $('specSt').textContent = st.state === 'live' ? '● live' : 'locking on…';
          $('specSt').className = 'ms-st' + (st.state === 'live' ? ' live' : '');
        }
      } else if (specShown !== 'wait') {
        specShown = 'wait'; $('specSt').textContent = 'tuning…'; $('specSt').className = 'ms-st'; blank('Tuning…');
      }
    } catch (e) { /* rxapp restarting */ }
    specBusy = false;
  }
  if (window.specTheme) specTheme.onChange(() => { if (lastSp) { fit(wfCv); const w = wfCv.getContext('2d'); w.fillStyle = T().bg; w.fillRect(0, 0, wfCv.width, wfCv.height); drawSpec(lastSp, false); } else blank(specShown === 'wait' ? 'Tuning…' : 'Watch a channel to see its spectrum'); });
  window.addEventListener('resize', () => { if (lastSp) drawSpec(lastSp, false); else blank(specShown === 'wait' ? 'Tuning…' : 'Watch a channel to see its spectrum'); });
  setInterval(pollSpec, 200);

  refresh(); loadRecs();
  setInterval(refresh, 1500);
  setInterval(() => { if (st.recording) loadRecs(); }, 10000);
})();

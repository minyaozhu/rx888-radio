// SPDX-License-Identifier: GPL-3.0-or-later
// Broadcast Radio: Bay Area AM/FM stations and scheduled shortwave broadcasters; scan, then click to listen.
'use strict';

const $ = (id) => document.getElementById(id);
const api = async (p, opts) => {
  const r = await fetch(p, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};
const post = (p, b) => api(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
const esc = (x) => String(x ?? '').replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
const khz = (f) => (f / 1e3).toLocaleString(undefined, {maximumFractionDigits: 1});
const mhzs = (f) => (f / 1e6).toFixed(1);

// the region's broadcast bands (window.REGION from /api/region.js; US values if it didn't load)
const BC = window.REGION || {mw: [530e3, 1700e3, 10e3], fm: [88.1e6, 107.9e6, 200e3]};
const S = {stereo: {}, stereoAt: 0, sec: 'am', st: null, sw: null, hits: {am: {}, fm: {}, sw: {}}, scanned: {}, playing: null, chans: {}};

// ------------------------------------------------------------------ receiver input
// AM and shortwave need the HF input; FM the VHF tuner at the station's frequency. If the receiver can
// already hear it and another page holds the receiver there (Airband, FT8 ...), leave that hold alone and
// just listen. If it can hear it but the voice session is rotating, hold it so it doesn't move away
// mid-listen. Only when it can't hear it does this page take the receiver over.
// scan: an FM scan steps the tuner across the band and puts it back, so being on VHF is enough.
async function ensureInput(sec, freq, scan = false) {
  const [h, f] = await Promise.all([api('/api/health'), api('/api/voice/focus')]);
  const fm = sec === 'fm';
  const canHear = fm ? h.band === 'vhf' && (scan || (h.vhf && h.vhf.center_hz && Math.abs(h.vhf.center_hz - freq) < 3.5e6))   // window +-4.2 MHz, less the channel's width
    : h.band === 'hf';
  if (canHear && f.focus) {
    note(`Listening on what the receiver already hears; it stays with ${f.label || f.focus}.`);
    return;
  }
  if (canHear) {                                    // the rotation would move it: hold it here
    await post('/api/voice/focus', {focus: fm ? 'pause' : 'hf'});
    note(fm ? 'FM: the voice-session rotation is paused so the tuner stays here.' : 'AM / shortwave: the receiver is held on the HF input (FT8, WSPR and SSTV run too).');
    return;
  }
  if (fm) {
    await post('/api/voice/focus', {focus: 'pause'});
    if (h.band !== 'vhf' || !h.vhf || Math.abs((h.vhf.center_hz || 0) - freq) > 3.5e6) await post('/api/band', {band: 'vhf', center_hz: freq});
    note('FM: the receiver is on the VHF tuner and the voice-session rotation is paused.');
  } else {
    if (f.focus !== 'hf') await post('/api/voice/focus', {focus: 'hf'});
    if (h.band !== 'hf') { await post('/api/band', {band: 'hf'}); await new Promise((r) => setTimeout(r, 1500)); }
    note('AM / shortwave: the receiver is held on the HF input (FT8, WSPR and SSTV run too); the VHF rotation is paused.');
  }
}
function note(t) { $('noticeText').textContent = t; $('notice').style.display = ''; }
$('resume').addEventListener('click', async () => {
  stop();
  await post('/api/voice/focus', {focus: null});
  $('notice').style.display = 'none';
});

// ------------------------------------------------------------------ player
const audio = {ctx: null, gain: null, ws: null, next: 0, ssrc: null, retry: null};
async function play(item) {
  const sec = item.sec, freq = item.freq_hz, band = sec === 'fm' ? 'vhf' : 'hf', mode = sec === 'fm' ? 'wfm' : 'am';
  $('nowName').textContent = 'Tuning…'; $('nowMeta').textContent = '';
  try {
    await ensureInput(sec, freq);
    let ssrc = S.chans[band];
    if (ssrc) {
      try { await api(`/api/channels/${ssrc}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({freq_hz: freq, mode})}); }
      catch (e) { ssrc = null; }
    }
    if (!ssrc) { ssrc = (await post('/api/channels', {freq_hz: freq, mode, band, label: 'broadcast'})).ssrc; S.chans[band] = ssrc; }
    if (sec === 'fm') await setStereo(stereoPref());
    if (!audio.ctx) { audio.ctx = new AudioContext(); audio.gain = audio.ctx.createGain(); audio.gain.connect(audio.ctx.destination); }
    audio.ctx.resume(); audio.gain.gain.value = +$('vol').value;
    connect(ssrc);
    audioFocus.claim(stop);
    S.playing = {sec, freq};
    $('nowName').textContent = item.title;
    $('nowMeta').textContent = `${sec === 'fm' ? mhzs(freq) + ' MHz' : khz(freq) + ' kHz'} · ${item.sub || ''}`;
    $('stop').disabled = false;
    $('stereoWrap').style.display = sec === 'fm' ? '' : 'none';
  } catch (e) { $('nowName').textContent = 'Could not tune'; $('nowMeta').textContent = e.message; }
  draw();
}
function connect(ssrc) {
  clearTimeout(audio.retry); audio.retry = null;      // a pending reconnect is for the stream being replaced
  if (audio.ws) { const w = audio.ws; audio.ws = null; w.onmessage = w.onclose = null; w.close(); }
  audio.ssrc = ssrc;
  if (!ssrc) return;
  audio.next = 0;
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + `/ws/audio/${ssrc}`);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (e) => {
    const hdr = new DataView(e.data).getUint32(0, true), rate = hdr & 0x7fffffff, nch = hdr >>> 31 ? 2 : 1;
    if (nch === 2) S.stereoAt = performance.now();
    const pcm = new Int16Array(e.data, 4), frames = Math.floor(pcm.length / nch);
    if (!frames) return;
    const buf = audio.ctx.createBuffer(nch, frames, rate);
    for (let c = 0; c < nch; c++) { const out = buf.getChannelData(c); for (let k = 0; k < frames; k++) out[k] = pcm[k * nch + c] / 32768; }
    const src = audio.ctx.createBufferSource(); src.buffer = buf; src.connect(audio.gain);
    const now = audio.ctx.currentTime;
    if (audio.next < now + 0.05 || audio.next > now + 1.0) audio.next = now + 0.25;
    src.start(audio.next); audio.next += buf.duration;
  };
  // Server restart or network blip: reconnect while still listening, to the channel still wanted. The old
  // version reconnected to the ssrc it was opened with, and a timer left over from a dead channel replaced
  // the next station's stream about a second after it started. 4404: the channel is gone, make a new one.
  ws.onclose = (e) => {
    if (audio.ws !== ws || !S.playing) return;
    audio.ws = null;
    audio.retry = setTimeout(async () => {
      audio.retry = null;
      if (!S.playing || audio.ssrc !== ssrc) return;
      try { if (e.code === 4404) { const p = S.playing, band = p.sec === 'fm' ? 'vhf' : 'hf'; S.chans[band] = (await post('/api/channels', {freq_hz: p.freq, mode: p.sec === 'fm' ? 'wfm' : 'am', band, label: 'broadcast'})).ssrc; if (p.sec === 'fm') await setStereo(stereoPref()); } } catch (err) { /* rxapp still starting: try again */ }
      connect(e.code === 4404 ? S.chans[S.playing.sec === 'fm' ? 'vhf' : 'hf'] : ssrc);
    }, 1000);
  };
  audio.ws = ws;
}
// FM stereo: kept per browser; stereo needs a strong signal, mono is quieter on weak stations
const stereoPref = () => { try { return localStorage.getItem('rx.stereo') !== '0'; } catch (e) { return true; } };
async function setStereo(on) {
  $('stereo').checked = on;
  const ssrc = S.chans.vhf; if (!ssrc) return;
  try { await api(`/api/channels/${ssrc}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({stereo: on})}); }
  catch (e) { $('nowMeta').textContent = e.message; }
}
$('stereo').addEventListener('change', () => {
  try { localStorage.setItem('rx.stereo', $('stereo').checked ? '1' : '0'); } catch (e) { /* private window */ }
  setStereo($('stereo').checked);
});
function stop() {
  audioFocus.release();
  connect(null); S.playing = null; $('stereoWrap').style.display = 'none';
  $('nowName').textContent = 'Nothing playing'; $('nowMeta').textContent = 'pick a station below'; $('stop').disabled = true;
  draw();
}
$('stop').addEventListener('click', stop);
setInterval(() => {                        // the live stereo light
  const on = S.playing && S.playing.sec === 'fm' && performance.now() - S.stereoAt < 1500;
  $('stLive').style.display = S.playing && S.playing.sec === 'fm' ? '' : 'none';
  $('stLive').classList.toggle('on', !!on); $('stLive').textContent = on ? '● STEREO' : 'MONO';
}, 400);
$('vol').addEventListener('input', () => { if (audio.gain) audio.gain.gain.value = +$('vol').value; });

// ------------------------------------------------------------------ scanning
const SW_BANDS = () => (S.sw ? S.sw.bands : []);
function selectedBands() { return [...document.querySelectorAll('#bands input:checked')].map((x) => x.value); }
// Stations show up as the scan finds them (postStream: ndjson.js), not all at the end: SW bands all at once, FM
// tuner window by tuner window (and its stereo check the same way).
$('scan').addEventListener('click', async () => {
  $('scan').disabled = true;
  const sec = S.sec;                       // the section being scanned, even if you switch while it runs
  const swBands = selectedBands().length ? selectedBands() : SW_BANDS().map((b) => b.name);
  S.scanning = {sec, bands: sec === 'sw' ? swBands : []};   // the spectrum tile shows all of it while it runs
  try {
    if (sec === 'sw') {
      const bands = swBands;
      await ensureInput('sw');
      // all the selected bands at once (one capture each, side by side): about as long as one band
      let found = 0, nb = 0;
      $('scanNote').textContent = `scanning ${bands.length} band${bands.length === 1 ? '' : 's'}…`;
      await postStream('/api/scans/stream', {bands}, (r) => {
        nb++;
        if (!r.error) { for (const h of r.hits) S.hits.sw[Math.round(h.freq_hz / 5000) * 5000] = h.snr_db; found += r.hits.length; }
        $('scanNote').textContent = `scanning… ${nb}/${bands.length} bands, ${found} stations so far`;
        draw();
      });
    } else {
      await ensureInput(sec, (BC.fm[0] + BC.fm[1]) / 2, true);
      const what = sec === 'fm' ? `scanning ${BC.fm[0] / 1e6}–${BC.fm[1] / 1e6} MHz (the tuner steps across the band, ~25 s)`
        : `scanning ${BC.mw[0] / 1e3}–${BC.mw[1] / 1e3} kHz`;
      const H = S.hits[sec] = {};
      $('scanNote').textContent = what + '…'; draw();
      const r = await postStream(`/api/scan/${sec}/stream`, {}, (hits) => {
        for (const h of hits) { const k = Math.round(h.freq_hz); H[k] = Math.max(H[k] ?? -99, h.snr_db); }
        $('scanNote').textContent = `${what}… ${Object.keys(H).length} stations so far`;
        draw();
      });
      S.hits[sec] = {};                  // the final list: measured against the whole band's noise floor
      for (const h of r.hits) S.hits[sec][Math.round(h.freq_hz)] = h.snr_db;
      draw();
      if (sec === 'fm' && r.hits.length) {
        $('scanNote').textContent = `checking ${r.hits.length} stations for stereo…`;
        try {
          S.stereo = (await postStream('/api/broadcast/fm/stereo/stream', {freqs_hz: r.hits.map((h) => h.freq_hz)},
            (part) => { S.stereo = {...S.stereo, ...part}; draw(); })).known;
        } catch (e) { /* the scan result stands */ }
      }
    }
    S.scanned[sec] = Date.now();
    $('scanNote').textContent = `scanned ${new Date().toLocaleTimeString([], {hour12: false})}`;
  } catch (e) { $('scanNote').textContent = 'scan failed: ' + e.message; }
  S.scanning = null;
  $('scan').disabled = false;
  draw();
});

// ------------------------------------------------------------------ tables
function sigCell(snr) {
  if (snr == null) return '<span class="lanesub">–</span>';
  return `<span class="sig"><b style="width:${Math.max(4, Math.min(100, snr * 2))}%"></b></span>${snr.toFixed(0)} dB`;
}
function hitFor(sec, f) {
  const H = S.hits[sec];
  if (sec === 'sw') return H[Math.round(f / 5000) * 5000];
  const tol = sec === 'fm' ? 60e3 : 2e3;
  let best = null;
  for (const [k, v] of Object.entries(H)) if (Math.abs(+k - f) <= tol && (best == null || v > best)) best = v;
  return best;
}
function stereoOf(f) {
  if (S.sec !== 'fm') return undefined;
  const v = S.stereo[String(Math.round(f / 1e5) * 100)];
  return !v ? undefined : v.stereo === true ? true : v.weak ? 'weak' : v.stereo === false ? false : v.heard === false ? 'none' : undefined;
}
const stSign = (st) => st === true ? ' <span class="st" title="Stereo: the pilot is decoded here">ST</span>'
  : st === 'weak' ? ' <span class="st mono" title="Too weak here for stereo: the audio keeps dropping below the squelch">weak</span>'
  : st === false ? ' <span class="st mono" title="Comes in clearly, but without a stereo pilot">mono</span>'
  : st === 'none' ? ' <span class="st mono" title="Not heard here at the last check">–</span>' : '';
function rowsFor() {
  const q = $('find').value.trim().toLowerCase(), only = $('heardOnly').checked;
  const rows = [];
  if (S.sec === 'am' || S.sec === 'fm') {
    const list = S.st ? S.st[S.sec] : [];
    for (const s of list) rows.push({sec: S.sec, freq_hz: s.freq_hz, title: s.call, sub: `${s.city} · ${s.format}`, cols: [s.call, s.city, s.format], snr: hitFor(S.sec, s.freq_hz), st: stereoOf(s.freq_hz)});
    const known = new Set(list.map((s) => Math.round(s.freq_hz / (S.sec === 'fm' ? 1e5 : 1e4))));
    for (const [f, snr] of Object.entries(S.hits[S.sec])) {        // heard but not in the list
      if (!known.has(Math.round(+f / (S.sec === 'fm' ? 1e5 : 1e4)))) rows.push({sec: S.sec, freq_hz: +f, title: 'Unlisted station', sub: 'not in the Bay Area list', cols: ['?', '', 'heard, not in the list'], snr, st: stereoOf(+f)});
    }
  } else {
    const bands = selectedBands();
    const sched = (S.sw ? S.sw.now : []).filter((x) => !bands.length || bands.includes(x.band));
    const byF = new Map();
    for (const x of sched) {
      const k = Math.round(x.khz * 1000 / 5000) * 5000;
      if (!byF.has(k)) byF.set(k, []);
      byF.get(k).push(x);
    }
    for (const [f, xs] of byF) {
      const names = [...new Set(xs.map((x) => x.station))];
      rows.push({sec: 'sw', freq_hz: f, title: names.join(' / '), sub: `${[...new Set(xs.map((x) => x.language))].join(', ')} → ${[...new Set(xs.map((x) => x.target_name))].join(', ')}`,
        cols: [names.join(' / '), [...new Set(xs.map((x) => x.language))].join(', '), [...new Set(xs.map((x) => x.target_name))].join(', '), xs.map((x) => eibiPt(x.time)).join(', '), xs[0].itu, xs[0].band],
        snr: hitFor('sw', f)});
    }
    for (const [f, snr] of Object.entries(S.hits.sw)) {
      if (byF.has(+f)) continue;
      const b = SW_BANDS().find((x) => +f >= x.start_hz && +f <= x.stop_hz);
      if (!b || (bands.length && !bands.includes(b.name))) continue;
      rows.push({sec: 'sw', freq_hz: +f, title: 'Unscheduled signal', sub: 'not in EiBi for this hour', cols: ['unscheduled signal', '', '', '', '', b.name], snr});
    }
  }
  return rows.filter((r) => (!only || r.snr != null) && (!q || (r.title + ' ' + r.sub).toLowerCase().includes(q)))
    .sort((a, b) => a.freq_hz - b.freq_hz);
}
function draw() {
  const sw = S.sec === 'sw';
  $('thead').innerHTML = sw ? '<tr><th>kHz</th><th>Station (EiBi, now)</th><th>Language</th><th>Target</th><th>UTC · PT</th><th>From</th><th>Band</th><th>Signal</th><th></th></tr>'
    : `<tr><th>${S.sec === 'fm' ? 'MHz' : 'kHz'}</th><th>Station</th><th>City</th><th>Format</th><th>Signal</th><th></th></tr>`;
  const rows = rowsFor();
  $('rows').innerHTML = rows.map((r, i) => {
    const playing = S.playing && S.playing.sec === r.sec && Math.abs(S.playing.freq - r.freq_hz) < 1;
    const f = r.sec === 'fm' ? mhzs(r.freq_hz) : khz(r.freq_hz);
    return `<tr data-i="${i}" class="${playing ? 'playing' : ''} ${S.scanned[S.sec] && r.snr == null ? 'dim' : ''}"><td>${f}</td>
      ${r.cols.map((c, k) => `<td class="${k === 0 ? 'name' : ''}">${esc(c)}${k === 0 ? stSign(r.st) : ''}</td>`).join('')}<td>${sigCell(r.snr)}</td>
      <td><button class="smallbtn" data-i="${i}">${playing ? '● playing' : 'Listen'}</button></td></tr>`;
  }).join('') || `<tr><td colspan="9" class="lanesub">${sw ? 'Nothing scheduled in these bands right now.' : 'No stations.'}</td></tr>`;
  S.rows = rows;
  $('bands').style.display = sw ? '' : 'none';
}
$('rows').addEventListener('click', (e) => { const b = e.target.closest('button[data-i]'); if (b) play(S.rows[+b.dataset.i]); });
document.querySelectorAll('[data-sec]').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('[data-sec]').forEach((x) => x.classList.toggle('on', x === b));
  S.sec = b.dataset.sec;
  $('scanNote').textContent = S.scanned[S.sec] ? `scanned ${new Date(S.scanned[S.sec]).toLocaleTimeString([], {hour12: false})}` : 'not scanned yet';
  draw();
}));
$('heardOnly').addEventListener('change', draw);
$('find').addEventListener('input', draw);

async function load() {
  S.st = await api('/api/broadcast/stations');
  try { S.stereo = await api('/api/broadcast/fm/stereo'); } catch (e) { /* none yet */ }
  try {
    S.sw = await api('/api/broadcast/sw/now');
    $('bands').innerHTML = S.sw.bands.map((b) => `<label><input type="checkbox" value="${b.name}">${b.name}</label>`).join('')
      + `<span class="lanesub" style="align-self:center">schedule: ${esc(S.sw.file || 'none')} · ${S.sw.now.length} broadcasts scheduled now</span>`;
    $('bands').addEventListener('change', draw);
  } catch (e) { $('bands').innerHTML = `<span class="lanesub">no shortwave schedule: ${esc(e.message)}</span>`; }
  $('scanNote').textContent = 'not scanned yet';
  draw();
}
load();
setInterval(async () => {                 // the shortwave schedule changes on the hour and half hour
  try { S.sw = await api('/api/broadcast/sw/now'); if (S.sec === 'sw') draw(); } catch (e) { /* ignore */ }
}, 5 * 60000);

// the spectrum tile (minispec.js): around the station playing
// scanning: the whole section (shortwave: its meter bands marked, the one being scanned lit), the part being
// captured highlighted, zoom: just that part; else the section's band, the station playing shaded (zoom: around it)
// (the region's AM / FM bands: 530-1700 kHz and 88.1-107.9 MHz in the US, 531-1602 kHz and 87.5-108 MHz in Europe)
const SEC_BAND = {am: [BC.mw[0] - 10e3, BC.mw[1] + 20e3, `AM broadcast · ${(BC.mw[0] - 10e3) / 1e3}–${(BC.mw[1] + 20e3) / 1e3} kHz`],
                  sw: [2.3e6, 26.1e6, 'Shortwave broadcast · 2.3–26.1 MHz'],
                  fm: [BC.fm[0] - 0.4e6, BC.fm[1] + 0.2e6, `FM broadcast · ${((BC.fm[0] - 0.4e6) / 1e6).toFixed(1)}–${((BC.fm[1] + 0.2e6) / 1e6).toFixed(1)} MHz`]};
window.miniSpecRange = () => {
  const sc = S.scanning;
  if (sc && SEC_BAND[sc.sec]) {
    const [lo, hi, label] = SEC_BAND[sc.sec], live = miniSpec.scan();
    const segs = sc.sec === 'sw' ? SW_BANDS().filter((b) => sc.bands.includes(b.name)).map((b) => ({lo: b.start_hz, hi: b.stop_hz,
      label: b.name, on: !!(live && live.lo != null && live.band_lo < b.stop_hz && live.band_hi > b.start_hz)})) : [];
    return {lo, hi, label: `${sc.sec.toUpperCase()} scan · ${label.replace('Shortwave', 'SW')}`, segs,
            zoom: live ? miniSpec.scanRange(`${sc.sec.toUpperCase()} scan, this part`) : null};
  }
  const b = SEC_BAND[S.sec];
  if (!b) return null;
  // listening stays on the band (the station shaded); the tile's zoom button looks closer at the station
  const here = S.playing && S.playing.freq >= b[0] && S.playing.freq <= b[1];
  const play = here ? [{f: S.playing.freq, play: true, width: S.playing.sec === 'fm' ? 180e3 : 9e3, label: 'listening'}] : [];
  const zoom = here ? miniSpec.around(S.playing.freq, S.playing.sec === 'fm' ? 'wfm' : 'am') : null;
  return {lo: b[0], hi: b[1], label: b[2], marks: play, zoom};
};

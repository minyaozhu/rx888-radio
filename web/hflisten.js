// SPDX-License-Identifier: GPL-3.0-or-later
// Listen on the weak-signal pages (FT8, FT4, WSPR): a band picker and a Listen button in #listenBox. It plays
// the band's dial frequency in USB, so the whole 3 kHz the decoder hears comes through as tones (FT8's 8-tone
// warble every 15 s, WSPR's slow drift near 1500 Hz). The page gives its bands with hfListen.setBands([{band,
// dial_hz}]) and may start a band with hfListen.play(band). On HF already (the monitors' input) it just
// listens and leaves the receiver to whichever page holds it; on VHF it takes the receiver over to HF, like
// the SSB and CW pages.
'use strict';
(function () {
  const box = document.getElementById('listenBox');
  if (!box) return;
  const api = async (p, o) => { const r = await fetch(p, o); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.json(); };
  const send = (m, p, b) => api(p, {method: m, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
  const LABEL = 'weak-signal listen';

  box.innerHTML = `<b>LISTEN</b><select id="hlBand" aria-label="Band to listen to" style="padding:5px 6px;font-size:12px"></select>
    <button id="hlBtn" type="button" style="min-width:0;padding:7px 11px;font-size:12px">Listen</button>
    <input id="hlVol" type="range" min="0" max="2" step="0.05" value="1" aria-label="Volume" style="width:70px;vertical-align:middle">
    <em id="hlNote" style="font-style:normal;color:var(--muted)"></em>`;
  const $ = (id) => document.getElementById(id);
  let bands = [];
  const P = {ssrc: null, playing: null};                 // playing: {band, freq}
  const audio = {ctx: null, gain: null, ws: null, next: 0, ssrc: null, retry: null};

  function draw() {
    $('hlBtn').textContent = P.playing ? 'Stop' : 'Listen';
    $('hlBtn').setAttribute('aria-pressed', P.playing ? 'true' : 'false');
    if (P.playing) $('hlNote').textContent = `${(P.playing.freq / 1e3).toFixed(1)} kHz USB`;
  }
  function setBands(list) {
    const next = (list || []).map((b) => ({band: b.band, dial_hz: b.dial_hz})).sort((a, b) => a.dial_hz - b.dial_hz);
    const key = next.map((b) => b.band + b.dial_hz).join();
    if (key === bands.map((b) => b.band + b.dial_hz).join()) return;
    const was = $('hlBand').value;
    bands = next;
    $('hlBand').innerHTML = bands.map((b) => `<option value="${b.band}">${b.band} · ${(b.dial_hz / 1e3).toFixed(1)}</option>`).join('');
    const pick = P.playing ? P.playing.band : was || (bands.find((b) => b.band === '20m') || bands[0] || {}).band;
    if (pick) $('hlBand').value = pick;
    $('hlBtn').disabled = !bands.length;
  }

  async function ensureHF() {
    const [h, f] = await Promise.all([api('/api/health'), api('/api/voice/focus')]);
    if (h.band === 'hf') return;
    if (f.focus !== 'hf') await send('POST', '/api/voice/focus', {focus: 'hf'});
    await send('POST', '/api/band', {band: 'hf'});
    await new Promise((r) => setTimeout(r, 1500));
  }
  const create = async (freq) => (await send('POST', '/api/channels', {freq_hz: freq, mode: 'usb', band: 'hf', label: LABEL})).ssrc;

  async function play(band) {
    const b = bands.find((x) => x.band === band);
    if (!b) return;
    $('hlBand').value = band;
    const freq = b.dial_hz;
    $('hlNote').textContent = 'tuning…';
    try {
      await ensureHF();
      if (P.ssrc) { try { await send('PATCH', `/api/channels/${P.ssrc}`, {freq_hz: freq, mode: 'usb'}); } catch (e) { P.ssrc = null; } }
      if (!P.ssrc) P.ssrc = await create(freq);
      if (!audio.ctx) { audio.ctx = new AudioContext(); audio.gain = audio.ctx.createGain(); audio.gain.connect(audio.ctx.destination); }
      audio.ctx.resume(); audio.gain.gain.value = +$('hlVol').value;
      if (!P.playing || audio.ssrc !== P.ssrc) connect(P.ssrc);
      if (window.audioFocus) audioFocus.claim(stop);
      P.playing = {band, freq};
    } catch (e) { $('hlNote').textContent = 'could not tune: ' + e.message; }
    draw();
  }
  function connect(ssrc) {
    clearTimeout(audio.retry); audio.retry = null;
    if (audio.ws) { const w = audio.ws; audio.ws = null; w.onmessage = w.onclose = null; w.close(); }
    audio.ssrc = ssrc;
    if (!ssrc) return;
    audio.next = 0;
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + `/ws/audio/${ssrc}`);
    ws.binaryType = 'arraybuffer';
    ws.onmessage = (e) => {
      const rate = new DataView(e.data).getUint32(0, true), pcm = new Int16Array(e.data, 4);
      if (!pcm.length) return;
      const buf = audio.ctx.createBuffer(1, pcm.length, rate), out = buf.getChannelData(0);
      for (let k = 0; k < pcm.length; k++) out[k] = pcm[k] / 32768;
      const src = audio.ctx.createBufferSource(); src.buffer = buf; src.connect(audio.gain);
      const now = audio.ctx.currentTime;
      if (audio.next < now + 0.05 || audio.next > now + 1.0) audio.next = now + 0.2;
      src.start(audio.next); audio.next += buf.duration;
    };
    // rxapp restart or network blip: reconnect to the channel still wanted; 4404 means it's gone, make a new one
    ws.onclose = (e) => {
      if (audio.ws !== ws || !P.playing) return;
      audio.ws = null;
      audio.retry = setTimeout(async () => {
        audio.retry = null;
        if (!P.playing || audio.ssrc !== ssrc) return;
        try { if (e.code === 4404) P.ssrc = await create(P.playing.freq); } catch (err) { /* rxapp still starting: try again */ }
        connect(e.code === 4404 ? P.ssrc : ssrc);
      }, 1000);
    };
    audio.ws = ws;
  }
  function stop() {
    if (window.audioFocus) audioFocus.release();
    connect(null); P.playing = null;
    if (P.ssrc) { fetch(`/api/channels/${P.ssrc}`, {method: 'DELETE'}).catch(() => {}); P.ssrc = null; }
    $('hlNote').textContent = '';
    draw();
  }

  $('hlBtn').addEventListener('click', () => (P.playing ? stop() : play($('hlBand').value)));
  $('hlBand').addEventListener('change', () => {
    if (P.playing) play($('hlBand').value);
    if (window.pageSetBand) pageSetBand($('hlBand').value, 'listen');     // the FT8 / FT4 and WSPR pages keep their bands in step
  });
  // the page moves Listen to a band (the FT8 / FT4 page's band sync): retune if it's playing
  function setBand(band) {
    if (!bands.some((b) => b.band === band) || $('hlBand').value === band) return;
    $('hlBand').value = band;
    if (P.playing) play(band);
  }
  $('hlVol').addEventListener('input', () => { if (audio.gain) audio.gain.gain.value = +$('hlVol').value; });
  addEventListener('pagehide', () => { if (P.ssrc) fetch(`/api/channels/${P.ssrc}`, {method: 'DELETE', keepalive: true}).catch(() => {}); });
  $('hlBtn').disabled = true;

  window.hfListen = {setBands, setBand, play, stop, get freq() { return P.playing ? P.playing.freq : null; }};
})();

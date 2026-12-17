# SPDX-License-Identifier: GPL-3.0-or-later
"""Band scans (from the spectrum) and channel recordings (from RTP)."""

import asyncio
import logging
import math
import time
import wave
from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np

from .config import CONFIG
from .region import REGION
from .spectrum import LeasedSpectrumStream
from .vhf import WINDOW_HZ

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Band:
    name: str
    start_hz: float
    stop_hz: float
    step_hz: float          # channel grid; 0 = find peaks anywhere
    mode: str
    first_hz: Optional[float] = None   # first grid channel, if not start_hz
    band: str = "hf"                   # which input: hf | vhf


BANDS: Dict[str, Band] = {b.name: b for b in [
    Band("am", *REGION.mw, "am"),                    # 530-1700 kHz on 10 kHz, or 531-1602 on 9 kHz (Europe)
    Band("120m", 2.3e6, 2.495e6, 5e3, "am"),
    Band("90m", 3.2e6, 3.4e6, 5e3, "am"),
    Band("75m", 3.9e6, 4.0e6, 5e3, "am"),
    Band("60m", 4.75e6, 5.06e6, 5e3, "am"),
    Band("49m", 5.9e6, 6.2e6, 5e3, "am"),
    Band("41m", 7.2e6, 7.45e6, 5e3, "am"),
    Band("31m", 9.4e6, 9.9e6, 5e3, "am"),
    Band("25m", 11.6e6, 12.1e6, 5e3, "am"),
    Band("22m", 13.57e6, 13.87e6, 5e3, "am"),
    Band("19m", 15.1e6, 15.8e6, 5e3, "am"),
    Band("16m", 17.48e6, 17.9e6, 5e3, "am"),
    Band("13m", 21.45e6, 21.85e6, 5e3, "am"),
    Band("wwv", 2.5e6, 25e6, 0, "am"),       # handled specially: the WWV frequencies
    # amateur phone segments, as the region's band plan has them (rxapp/region.py); LSB below 10 MHz
    *[Band(n, lo, hi, 0, "lsb" if hi < 10e6 else "usb") for n, (lo, hi) in REGION.phone.items()],
    # 60 m where it is a band rather than channels (IARU Region 1): searched like the others, USB
    *([Band("60m-ham", *REGION.sixty_segment, 0, "usb")] if REGION.sixty_segment else []),
    Band("cb", 26.965e6, 27.405e6, 10e3, "am"),
    Band("fm", REGION.fm[0], REGION.fm[1], REGION.fm[2], "wfm", band="vhf"),
    Band("air", 118.0e6, 136.975e6, REGION.air_grid_hz, "am", band="vhf"),     # 25 kHz, or 8.33 in Europe
    Band("2m", *REGION.band_2m, 0, "nfm", band="vhf"),
    *([Band("wx", min(REGION.weather_hz), max(REGION.weather_hz), 25e3, "nfm", band="vhf")] if REGION.weather_hz else []),
]}

# JS8Call's dials (USB, 0-3 kHz above), beside FT8's and FT4's (rxapp/ft8.py), for digital_mask
JS8_DIALS_HZ = (1.842e6, 3.578e6, 7.078e6, 10.130e6, 14.078e6, 18.104e6, 21.078e6, 24.922e6, 28.078e6)


def digital_mask(freqs) -> np.ndarray:
    """True where FT8, FT4 or JS8 signals sit (each dial to 3.2 kHz above it). A phone segment can include them:
    Region 1's 40 m phone starts at 7.053 MHz and its 60 m one holds the 5.357 MHz FT8 dial, so the SSB page's
    strongest "voice" was FT8 (issue #1); Australia's 40 m phone starts at 7.075, on FT8 too."""
    from .ft8 import FT4, FT8
    dials = [f for _, f in FT8.dials] + [f for _, f in FT4.dials] + list(JS8_DIALS_HZ)
    freqs = np.asarray(freqs, float)
    out = np.zeros(freqs.shape, bool)
    for d in dials:
        out |= (freqs >= d - 200) & (freqs <= d + 3200)
    return out


FM_GHOST_DB = 20.0          # a 100 kHz-raster FM hit this much weaker than a neighbour is its sideband
WWV_HZ = [2.5e6, 5e6, 10e6, 15e6, 20e6, 25e6]
NICE_BINS = [10, 25, 50, 100, 250, 500, 1000, 2000, 2500, 5000, 10000, 15000]


class Scanner:
    """Band scans on a private spectrum channel, so the display's view never moves."""

    def __init__(self, spectrum, store):
        self.spectrum = spectrum      # the display's Spectrum (for its radio and bin count)
        self.store = store
        self.lock = asyncio.Lock()    # one scan at a time
        self.ctl_lock = asyncio.Lock()  # spectrum channels opened and closed one at a time (capture_many)
        self.bins = spectrum.bins
        self.active = None            # (lo_hz, hi_hz) being captured now (RF), for the spectrum tiles' highlight
        self.band_range = None        # (lo_hz, hi_hz) of the whole scan running (the tiles show all of it)
        self.survey_stop = False

    def state(self):
        """What a scan is doing, for the spectrum tiles: the whole range and the part being captured now."""
        if self.band_range is None and self.active is None:
            return None
        lo, hi = self.band_range or self.active
        a = self.active
        return {"band_lo": lo, "band_hi": hi, "lo": a[0] if a else None, "hi": a[1] if a else None}

    def _clamp(self, center_hz: float, bin_hz: float) -> float:
        """An HF capture's center, moved in so the whole capture is inside the receiver's coverage."""
        half = self.bins * bin_hz / 2
        return min(max(center_hz, half), CONFIG.max_freq_hz - half) if 2 * half < CONFIG.max_freq_hz \
            else CONFIG.max_freq_hz / 2

    async def _capture(self, center_hz: float, bin_hz: float, frames: int, timeout: float = 15.0,
                       clamp: bool = True, mark: bool = True):
        """Average `frames` spectrum frames (linear power) from a temporary spectrum channel. mark: show the
        captured range on the spectrum tiles (capture_many marks all of its captures at once instead)."""
        half = self.bins * bin_hz / 2
        if clamp:
            center_hz = self._clamp(center_hz, bin_hz)
        mark = mark and clamp         # HF: the capture is the range (VHF: _capture_vhf sets the tuner window)
        if mark:
            self.active = (center_hz - half, center_hz + half)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def on_frame(st):
            db = st.spectrum.bin_power_db
            if db is not None and len(db):
                loop.call_soon_threadsafe(q.put_nowait, np.asarray(db, np.float64))

        stream = LeasedSpectrumStream(control=self.spectrum.radio.ctl, frequency_hz=center_hz, bin_count=self.bins,
                                resolution_bw=bin_hz, on_spectrum=on_frame)
        async with self.ctl_lock:     # radiod's control socket: one channel set up or torn down at a time
            await asyncio.to_thread(stream.start)
        acc, n, t0 = None, 0, time.time()
        try:
            for _ in range(2):        # the first frames can predate the full configuration
                await asyncio.wait_for(q.get(), timeout)
            while n < frames and time.time() - t0 < timeout:
                p = 10 ** (await asyncio.wait_for(q.get(), timeout) / 10)
                acc = p if acc is None else acc + p
                n += 1
        finally:
            async with self.ctl_lock:
                await asyncio.to_thread(stream.stop)
            if mark:
                self.active = None
        if n == 0:
            raise TimeoutError("no spectrum frames")
        freqs = center_hz + (np.arange(len(acc)) - len(acc) // 2) * bin_hz
        return freqs, 10 * np.log10(acc / n), n

    async def scan(self, name: str, frames: int = 20, min_snr: float = 8.0, on_hits=None):
        """on_hits([{freq_hz, snr_db}]): called as stations are found, window by window (a VHF scan steps the tuner
        across the band; WWV checks one frequency at a time; an HF band is one capture, so its hits come at once).
        The returned result is the final word: its floor is the whole band's."""
        band = BANDS[name]
        emit = (lambda hits: on_hits([{"freq_hz": f, "snr_db": round(s, 1)} for f, s in hits])) if on_hits else None
        radio = self.spectrum.radio
        if band.band != radio.band:
            raise ValueError(f"{name} is a {band.band.upper()} band; switch the input to {band.band.upper()} first")
        async with self.lock:
            self.band_range = (2.5e6 - 5e4, 25e6 + 5e4) if name == "wwv" else (band.start_hz, band.stop_hz)
            try:
                return await self._scan_locked(name, band, frames, min_snr, emit)
            finally:
                self.band_range = None

    async def _scan_locked(self, name, band, frames, min_snr, emit):
        radio = self.spectrum.radio
        if name == "wwv":
            return await self._scan_wwv(frames, emit)
        width = band.stop_hz - band.start_hz
        if band.band == "vhf":
            if self.spectrum.sweeping:          # the scan needs the tuner
                await self.spectrum.ensure_live(radio.vhf.center_hz)
            bin_hz = 2500.0 if band.step_hz >= 100e3 else 500.0
            def window(f, d):                      # stations in this tuner window, against its own floor
                inb = (f >= band.start_hz) & (f <= band.stop_hz)
                if emit and inb.any():
                    fl = float(np.percentile(d[inb], 30))
                    emit(self._grid_hits(band, f, d, fl, min_snr) if band.step_hz
                         else self._peak_hits(f, d, inb, fl, min_snr, bin_hz))
            freqs, db, n = await self._capture_vhf(band.start_hz, band.stop_hz, bin_hz, frames, window)
        else:
            center, bin_hz = self._hf_plan(band)
            freqs, db, n = await self._capture(center, bin_hz, frames)
        return self._result(name, band, freqs, db, n, bin_hz, min_snr, emit)

    def _hf_plan(self, band):
        """An HF band's single capture: its center and the finest bin size whose capture covers the band."""
        width = band.stop_hz - band.start_hz
        bin_hz = next(b for b in NICE_BINS if b * self.bins >= width * 1.1)
        if band.step_hz:
            bin_hz = min(bin_hz, max(NICE_BINS[0], band.step_hz / 4))
            while bin_hz * self.bins < width * 1.1:
                bin_hz *= 2
        return (band.start_hz + band.stop_hz) / 2, bin_hz

    def _result(self, name, band, freqs, db, n, bin_hz, min_snr, emit=None):
        inband = (freqs >= band.start_hz) & (freqs <= band.stop_hz)
        floor = float(np.percentile(db[inband], 30))
        if not band.step_hz and band.mode in ("lsb", "usb"):        # a phone search: not the data modes in it
            inband &= ~digital_mask(freqs)
        hits = self._grid_hits(band, freqs, db, floor, min_snr) if band.step_hz \
            else self._peak_hits(freqs, db, inband, floor, min_snr, bin_hz)
        if emit and band.band == "hf":
            emit(hits)
        sid = self.store.add_scan(name, band.start_hz, band.stop_hz, band.step_hz, bin_hz, n, floor, hits)
        self.store.event("scan", band=name, stations=len(hits))
        return {"scan_id": sid, "band": name, "mode": band.mode, "floor_db": floor, "bin_hz": bin_hz,
                "frames": n, "hits": [{"freq_hz": f, "snr_db": round(s, 1)} for f, s in hits]}

    async def capture_many(self, specs, frames: int, on_done=None):
        """Several HF captures at the same time: specs [(center_hz, bin_hz)], each averaged over `frames` frames.
        radiod digitizes all of HF at once and serves many spectrum channels side by side, and a capture's time
        is waiting for its frames (radiod sends ~10 a second, whatever the range), so N captures take about as
        long as one. on_done(i, (freqs, db, n) or an exception) as each finishes; returns them in spec order.
        The spectrum tiles show the whole span being captured."""
        centers = [(self._clamp(c, b), b) for c, b in specs]
        if not centers:
            return []
        self.active = (min(c - self.bins * b / 2 for c, b in centers), max(c + self.bins * b / 2 for c, b in centers))

        async def one(i, c, b):
            try:
                r = await self._capture(c, b, frames, mark=False)
            except Exception as e:              # one capture failing doesn't stop the others
                log.warning("capture at %.3f MHz: %s", c / 1e6, e)
                r = e
            if on_done:
                try:
                    on_done(i, r)
                except Exception as e:          # nor does a result that can't be read
                    log.warning("capture at %.3f MHz: %s", c / 1e6, e)
                    r = e
            return r
        try:
            return await asyncio.gather(*(one(i, c, b) for i, (c, b) in enumerate(centers)))
        finally:
            self.active = None

    async def scan_many(self, names, frames: int = 20, min_snr: float = 8.0, on_band=None):
        """HF bands scanned all at once (capture_many): each band's result as scan() returns it, in the order
        given; on_band(result) as each finishes. A band that couldn't be captured gives {"band", "error"}."""
        bands = [BANDS[n] for n in names]
        if any(b.band != "hf" or b.name == "wwv" for b in bands):
            raise ValueError("scan_many takes HF bands only (not WWV)")
        if self.spectrum.radio.band != "hf":
            raise ValueError("these are HF bands; switch the input to HF first")
        plans = [self._hf_plan(b) for b in bands]
        out = [None] * len(bands)

        def done(i, r):
            b = bands[i]
            if not isinstance(r, Exception):
                try:
                    out[i] = self._result(b.name, b, *r[:3], plans[i][1], min_snr)
                except Exception as e:          # e.g. no bins inside the band
                    r = e
            if isinstance(r, Exception):
                out[i] = {"band": b.name, "error": str(r) or type(r).__name__}
            if on_band:
                on_band(out[i])
        async with self.lock:
            self.band_range = (min(b.start_hz for b in bands), max(b.stop_hz for b in bands)) if bands else None
            try:
                await self.capture_many(plans, frames, done)
            finally:
                self.band_range = None
        return out

    # -- the UHF / VHF survey (the UHF survey page's live chart) -----------------------------------------
    SURVEY_BIN_HZ = 4000.0           # 2048 bins: 8.2 MHz per capture, 7.4 MHz of it used
    SURVEY_CELL_HZ = 100e3           # what the chart shows: the strongest in each 100 kHz

    def stop_survey(self):
        self.survey_stop = True

    async def survey(self, lo_hz: float, hi_hz: float, secs: float = 1.5, on_window=None) -> dict:
        """Step the VHF tuner across [lo, hi]; in each window keep the average and the peak of every bin over `secs`,
        in dB above that window's floor (its 30th percentile), the strongest per 100 kHz cell. on_window({start,
        av, mx}) with each window's cells (start: the cell index from lo). The tuner goes back where it was.
        stop_survey() ends it after the window in progress."""
        radio = self.spectrum.radio
        if radio.band != "vhf":
            raise ValueError("the survey uses the VHF tuner: switch the input to VHF first")
        if not (24e6 <= lo_hz < hi_hz <= 1700e6):
            raise ValueError("survey range: 24-1700 MHz, low < high")
        cells = int(round((hi_hz - lo_hz) / self.SURVEY_CELL_HZ))
        av = [None] * cells
        mx = [None] * cells
        self.survey_stop = False
        async with self.lock:
            if self.spectrum.sweeping:
                await self.spectrum.ensure_live(radio.vhf.center_hz)
            home = radio.vhf.center_hz
            use = min(self.bins * self.SURVEY_BIN_HZ, 2 * WINDOW_HZ) * 0.9
            centers = list(np.arange(lo_hz + use / 2, hi_hz + use / 2, use))
            self.band_range = (lo_hz, hi_hz)
            t0 = time.time()
            try:
                for k, c in enumerate(centers):
                    if self.survey_stop:
                        break
                    self.active = (c - use / 2, c + use / 2)
                    await radio.move_tuner(c)
                    await asyncio.sleep(0.2)            # PLL settle
                    f, a_db, m_db = await self._capture_peak(radio.vhf.if_hz, self.SURVEY_BIN_HZ, secs)
                    rf = radio.vhf.to_rf(f)
                    keep = (np.abs(rf - c) <= use / 2) & (rf >= lo_hz) & (rf < hi_hz)
                    if not keep.any():
                        continue
                    floor = float(np.percentile(a_db[keep], 30))
                    idx = ((rf[keep] - lo_hz) // self.SURVEY_CELL_HZ).astype(int)
                    a_up, m_up = a_db[keep] - floor, m_db[keep] - floor
                    first, last = int(idx.min()), int(idx.max())
                    out_a, out_m = [], []
                    for i in range(first, last + 1):
                        sel = idx == i
                        if not sel.any():
                            out_a.append(None)
                            out_m.append(None)
                            continue
                        av[i] = round(float(a_up[sel].max()), 1)
                        mx[i] = round(float(m_up[sel].max()), 1)
                        out_a.append(av[i])
                        out_m.append(mx[i])
                    if on_window:
                        on_window({"start": first, "av": out_a, "mx": out_m, "window": k + 1, "windows": len(centers)})
            finally:
                self.active = self.band_range = None
                await radio.move_tuner(home)
        return {"made": time.time(), "range_mhz": [lo_hz / 1e6, hi_hz / 1e6], "step_hz": self.SURVEY_CELL_HZ,
                "secs_per_window": secs, "windows": len(centers), "stopped": self.survey_stop,
                "took_sec": round(time.time() - t0, 1), "av": av, "mx": mx}

    async def _capture_peak(self, center_hz: float, bin_hz: float, secs: float, timeout: float = 15.0):
        """Like _capture, for `secs` seconds, keeping the average and the peak (max hold) of every bin."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def on_frame(st):
            db = st.spectrum.bin_power_db
            if db is not None and len(db):
                loop.call_soon_threadsafe(q.put_nowait, np.asarray(db, np.float64))

        stream = LeasedSpectrumStream(control=self.spectrum.radio.ctl, frequency_hz=center_hz, bin_count=self.bins,
                                      resolution_bw=bin_hz, on_spectrum=on_frame)
        await asyncio.to_thread(stream.start)
        acc = peak = None
        n = 0
        try:
            for _ in range(2):                          # the first frames can predate the full configuration
                await asyncio.wait_for(q.get(), timeout)
            t0 = time.time()
            while time.time() - t0 < secs or n < 3:
                d = await asyncio.wait_for(q.get(), timeout)
                p = 10 ** (d / 10)
                acc = p if acc is None else acc + p
                peak = d if peak is None else np.maximum(peak, d)
                n += 1
        finally:
            await asyncio.to_thread(stream.stop)
        freqs = center_hz + (np.arange(len(acc)) - len(acc) // 2) * bin_hz
        return freqs, 10 * np.log10(acc / n), peak

    async def _capture_vhf(self, start_hz, stop_hz, bin_hz, frames, on_window=None):
        """Step the tuner across [start, stop] and stitch the (un-inverted) IF spectra.

        This moves the tuner for every VHF channel, so listening is interrupted for the
        few seconds a scan takes; the tuner goes back where it was afterwards.
        """
        radio = self.spectrum.radio
        home = radio.vhf.center_hz
        span = min(self.bins * bin_hz, 2 * WINDOW_HZ)
        use = span * 0.9                               # skip the filter skirts at the edges
        centers = list(np.arange(start_hz + use / 2, stop_hz + use / 2, use))
        all_f, all_db, n_min = [], [], frames
        try:
            for c in centers:
                self.active = (c - use / 2, c + use / 2)
                await radio.move_tuner(c)
                await asyncio.sleep(0.2)               # PLL settle
                f_if, db, n = await self._capture(radio.vhf.if_hz, bin_hz, frames, clamp=False)
                rf = radio.vhf.to_rf(f_if)
                keep = np.abs(rf - c) <= use / 2
                order = np.argsort(rf[keep])
                all_f.append(rf[keep][order])
                all_db.append(db[keep][order])
                n_min = min(n_min, n)
                if on_window:
                    on_window(all_f[-1], all_db[-1])
        finally:
            self.active = None
            await radio.move_tuner(home)
        return np.concatenate(all_f), np.concatenate(all_db), n_min

    @staticmethod
    def _grid_hits(band, freqs, db, floor, min_snr):
        first = band.first_hz or band.start_hz
        n = int(round((band.stop_hz - first) / band.step_hz))
        tol = max(band.step_hz * 0.15, (freqs[1] - freqs[0]) * 1.5)
        snrs = {}
        for k in range(n + 1):
            f0 = first + k * band.step_hz
            m = np.abs(freqs - f0) <= tol
            if m.any():
                snrs[k] = float(db[m].max() - floor)
        # FM on a 100 kHz raster (Europe): a strong station's sidebands (+-75 kHz deviation) reach the next channel,
        # which then reads as a station 20+ dB weaker (11 of 60 hits in one scan, issue #1). On the 200 kHz raster
        # the neighbours are clear of them.
        ghosts = band.mode == "wfm" and band.step_hz < 150e3
        hits = [(first + k * band.step_hz, snr) for k, snr in snrs.items() if snr >= min_snr
                and not (ghosts and max(snrs.get(k - 1, -999), snrs.get(k + 1, -999)) - snr >= FM_GHOST_DB)]
        return sorted(hits, key=lambda h: -h[1])

    @staticmethod
    def _peak_hits(freqs, db, inband, floor, min_snr, bin_hz):
        """Local maxima at least 3 kHz apart (SSB signals off any grid)."""
        k = max(1, int(3000 / bin_hz))
        idx = np.where(inband)[0]
        hits = []
        for i in idx:
            lo, hi = max(0, i - k), min(len(db), i + k + 1)
            if db[i] == db[lo:hi].max() and db[i] - floor >= min_snr:
                hits.append((float(round(freqs[i] / 100) * 100), float(db[i] - floor)))
        return sorted(hits, key=lambda h: -h[1])[:60]

    async def _scan_wwv(self, frames, emit=None):
        hits = []
        floors = []
        for f0 in WWV_HZ:
            if f0 >= CONFIG.max_freq_hz:
                continue
            freqs, db, n = await self._capture(f0, 50, frames)
            floor = float(np.percentile(db, 30))
            snr = float(db[np.abs(freqs - f0) <= 150].max() - floor)
            floors.append(floor)
            hits.append((f0, snr))
            if emit:
                emit([(f0, snr)])
        sid = self.store.add_scan("wwv", WWV_HZ[0], WWV_HZ[-1], 0, 50, frames, float(np.mean(floors)), hits)
        return {"scan_id": sid, "band": "wwv", "mode": "am", "bin_hz": 50, "frames": frames,
                "hits": [{"freq_hz": f, "snr_db": round(s, 1)} for f, s in hits]}


class Recorder:
    """Writes a channel's audio to a WAV file while subscribed to its RTP stream."""

    def __init__(self, rtp, store, ch):
        self.rtp, self.store, self.ch = rtp, store, ch
        CONFIG.recordings_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.path = CONFIG.recordings_dir / f"{stamp}_{ch.freq_hz / 1e3:.0f}kHz_{ch.mode}.wav"
        self.w = wave.open(str(self.path), "wb")
        self.nch = 2 if ch.mode == "wfm" and getattr(ch, "stereo", False) else 1
        self.w.setnchannels(self.nch)
        self.w.setsampwidth(2)
        self.w.setframerate(ch.sample_rate)
        self.samples = 0
        self.peak = 0
        self.start = time.time()
        self.rid = store.add_recording(freq_hz=ch.freq_hz, mode=ch.mode, label=ch.label,
                                       path=str(self.path), start=self.start)
        rtp.subscribe(ch.ssrc, self._on_pcm)

    def _on_pcm(self, pcm: bytes, ts, seq):
        if self.nch == 2 and self.rtp.channels(self.ch.ssrc) == 1:     # the pilot dropped: mono into both
            pcm = np.repeat(np.frombuffer(pcm, "<i2"), 2).tobytes()
        self.w.writeframes(pcm)
        a = np.frombuffer(pcm, "<i2")
        self.samples += len(a)
        if len(a):
            self.peak = max(self.peak, int(np.abs(a.astype(np.int32)).max()))

    def stop(self):
        self.rtp.unsubscribe(self.ch.ssrc, self._on_pcm)
        self.w.close()
        secs = self.samples / self.ch.sample_rate
        peak = 20 * math.log10(max(self.peak, 1) / 32768)
        self.store.finish_recording(self.rid, time.time(), secs, peak)
        return {"id": self.rid, "path": str(self.path), "seconds": round(secs, 1), "peak_dbfs": round(peak, 1)}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Waterfall rows for the weak-signal monitors' bands (FT8, FT4, WSPR), kept for the page's whole window.

The monitors hear every band all the time the receiver is on HF, so the band waterfall on the FT8 / FT4 and
WSPR pages needn't wait for audio of its own: rxapp turns each band's audio into rows as it comes (every second,
the newest complete stretch) and keeps the last `keep` seconds, and a page asks for them
(`GET /api/<mode>/waterfall?band=&since=`): switching bands shows the band's recent past at once.

The audio comes from the monitor's Feed, cut on the same air-time clock the decoder uses (RTP timestamps
anchored by the least-delayed packet, less radiod's filter delay), so a decode's dt lines up with its trace.
A row is one Hann-windowed FFT of N samples (no overlap), the power of bins hz_lo..hz_hi in dB per bin
(normalised so white noise of power s^2 reads 10 log s^2), quantised to half a dB in a byte.
While the receiver is off HF the feeds get no audio and the rows simply stop: the page shows the gap.
"""

import asyncio
import base64
import logging
import math
import time
from collections import deque
from typing import Dict, Optional

import numpy as np

from .ft8 import LATENCY_SEC, RATE

log = logging.getLogger(__name__)

DB_FLOOR = -100.0          # byte v -> dB = DB_FLOOR + v / 2  (-100 .. +27.5 dB)
READY_SEC = 1.0            # and at most this recent: packets arrive ~0.3 s late


class Fall:
    """Rows for every band of one monitor."""

    def __init__(self, n: int, hz_lo: float, hz_hi: float, keep: float):
        self.n, self.keep, self.hop = n, keep, n / RATE
        bin_hz = RATE / n
        self.k0, self.k1 = int(hz_lo // bin_hz), min(n // 2, int(math.ceil(hz_hi / bin_hz)))
        self.win = np.hanning(n).astype(np.float32)
        self.norm = float((self.win ** 2).sum())
        self.rows: Dict[str, deque] = {}           # band -> (t: centre of the row in air time, bytes)
        self.next_t: Dict[str, float] = {}         # band -> air time of the next row's first sample

    def info(self) -> dict:
        bin_hz = RATE / self.n
        return {"hop": self.hop, "bin_hz": bin_hz, "hz_lo": self.k0 * bin_hz, "bins": self.k1 - self.k0,
                "keep": self.keep, "db_floor": DB_FLOOR, "db_step": 0.5}

    # -- on the event loop: take the audio --------------------------------------------------
    def take(self, feeds: dict, now: float) -> list:
        """(band, t, samples) for every band with new complete rows. Reads the feed from its newest packet
        back, so it costs the new audio only (the feed's deque is changed only on this loop)."""
        jobs = []
        for band in [b for b in self.rows if b not in feeds]:        # the monitor dropped the band
            self.rows.pop(band, None)
            self.next_t.pop(band, None)
        for band, feed in feeds.items():
            self.rows.setdefault(band, deque())
            off = feed.offset()
            if off is None or not feed.chunks:
                continue
            off -= LATENCY_SEC
            last = feed.chunks[-1]
            # rows only for audio that has come: a burst of late packets (a busy moment) is waited for, not
            # skipped. A real gap (paused off HF) has newer audio after it, so it's passed over as a gap.
            ready = min(now - READY_SEC, (last[0] + len(last[1])) / RATE + off)
            t = self.next_t.get(band)
            if t is None or t < now - self.keep or t > ready:              # first rows, or after a long gap:
                oldest = feed.chunks[0][0] / RATE + off                     # from the oldest audio the feed
                t = math.ceil(max(oldest, now - self.keep) / self.hop) * self.hop   # still holds

            k = int((ready - t) // self.hop)
            if k <= 0:
                continue
            s0, n = int(round((t - off) * RATE)), k * self.n
            out, got = np.zeros(n, np.int16), 0
            for ts, a in reversed(feed.chunks):
                if ts + len(a) <= s0:
                    break
                i, j = max(ts, s0), min(ts + len(a), s0 + n)
                if j > i:
                    out[i - s0:j - s0] = a[i - ts:j - ts]
                    got += j - i
            self.next_t[band] = t + k * self.hop
            if got >= 0.5 * n:                                             # else paused (off HF): a gap
                jobs.append((band, t, out))
        return jobs

    # -- off the loop: the FFTs -------------------------------------------------------------
    def rows_of(self, t: float, a: np.ndarray) -> list:
        k = len(a) // self.n
        x = a[:k * self.n].astype(np.float32).reshape(k, self.n) * (self.win / 32768.0)
        p = np.abs(np.fft.rfft(x, axis=1)[:, self.k0:self.k1]) ** 2 / self.norm
        q = np.clip((10 * np.log10(p + 1e-12) - DB_FLOOR) * 2, 0, 255).astype(np.uint8)
        return [(t + (i + 0.5) * self.hop, q[i].tobytes()) for i in range(k)]

    def put(self, band: str, rows: list, now: float):
        d = self.rows.setdefault(band, deque())
        d.extend(rows)
        while d and d[0][0] < now - self.keep:
            d.popleft()

    def get(self, band: str, since: float = 0.0) -> dict:
        rows = [r for r in self.rows.get(band, ()) if r[0] > since]
        return {**self.info(), "band": band, "t": [round(r[0], 3) for r in rows],
                "rows": base64.b64encode(b"".join(r[1] for r in rows)).decode()}


class Falls:
    """Keeps the rows of the FT8, FT4 and WSPR monitors' bands, once a second."""

    def __init__(self, monitors: dict):
        # monitors: name -> (getter of the monitor, Fall)
        self.monitors = monitors
        self._task: Optional[asyncio.Task] = None

    def start(self):
        self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None

    def get(self, name: str, band: str, since: float = 0.0) -> Optional[dict]:
        m = self.monitors.get(name)
        return m[1].get(band, since) if m else None

    async def _loop(self):
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            for mon, fall in self.monitors.values():
                try:
                    jobs = fall.take(dict(mon().feeds), now)
                    if jobs:
                        done = await asyncio.to_thread(lambda: [(b, fall.rows_of(t, a)) for b, t, a in jobs])
                        for band, rows in done:
                            fall.put(band, rows, now)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("waterfall rows")

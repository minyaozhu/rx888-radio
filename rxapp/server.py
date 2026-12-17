# SPDX-License-Identifier: GPL-3.0-or-later
"""FastAPI server: REST for channels/scans/recordings, WebSockets for audio, spectrum, status.

Run:  .venv/bin/python -m rxapp          (then open http://127.0.0.1:8090)
"""

import asyncio
import json
import logging
import multiprocessing
import os
import re
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional, Union

import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import BAND_MODES, CONFIG, MODES, RADIOD_CONFS, RUNTIME, VHF_MAX_HZ, VHF_MIN_HZ, parse_lna
from .adsb import AdsbFeed
from .auth import Auth, AuthMiddleware
from .broadcast import Eibi, stations as broadcast_stations
from . import ssb
from .panels import PanelHub
from .vhf import WINDOW_HZ
from .bandfall import Fall, Falls
from .ft8 import FT4, Ft8, conversations
from . import sessions
from .incidents import build_session
from .junctions import Junctions
from .wspr import WsprMonitor, grid_ll, km_between
from .cw import CwMonitor
from .hfgain import GAIN_MAX, SLIDER_MIN, HfGain
from .jobs import BANDS, Recorder, Scanner
from .region import REGION, REGIONS, centre as region_centre, info as region_info_dict, load as region_load
from .monitor import Monitor
from .radio import Radio
from .rtp import RtpHub
from .spectrum import Spectrum
from .sstvmon import SstvMonitor
from . import tv as tvmod
from .ssbvoice import SsbTranscriber
from .p25live import P25Live, soften_wav
from .store import Store
from .supervisor import Supervisor

log = logging.getLogger("rxapp")
WEB = Path(__file__).resolve().parent.parent / "web"


class State:
    store: Store
    radio: Radio
    rtp: RtpHub
    spectrum: Spectrum
    scanner: Scanner
    supervisor: Supervisor
    monitor: Monitor
    hfgain: HfGain
    ft8: Ft8
    ft4: Ft8
    wspr: WsprMonitor
    cw: CwMonitor
    sstv: SstvMonitor
    ssbv: SsbTranscriber
    p25live: P25Live
    adsb: AdsbFeed
    jx: Junctions
    tv: tvmod.Tv
    recorders: Dict[int, Recorder] = {}


S = State()


@asynccontextmanager
async def lifespan(app):
    S.store = Store(CONFIG.db_path)
    S.radio = Radio()
    S.radio.store_event = S.store.event
    S.spectrum = Spectrum(S.radio)
    S.supervisor = Supervisor(S.radio, S.spectrum, S.store)
    await S.supervisor.ensure_radiod()
    await S.radio.connect()
    S.rtp = RtpHub(CONFIG.iface_addr, CONFIG.rtp_port)
    await S.rtp.join(S.radio.pcm_group)
    await S.spectrum.start()
    S.scanner = Scanner(S.spectrum, S.store)
    S.supervisor.busy = S.scanner.lock.locked
    S.supervisor.start()
    S.monitor = Monitor(S.radio, S.rtp, S.scanner, S.store)
    await S.monitor.start()

    def any_ssrc():
        st = S.spectrum._stream
        if st is not None and st.ssrc:
            return st.ssrc
        return next((c.ssrc for c in S.radio.active()), None)

    S.hfgain = HfGain(S.radio, S.supervisor._probe, any_ssrc)
    S.supervisor.on_restart.append(lambda: S.hfgain.apply(restarted=True))
    await S.hfgain.apply(restarted=True)
    S.hfgain.start()
    S.ft8 = Ft8(S.radio, S.rtp, S.store)
    S.ft4 = Ft8(S.radio, S.rtp, S.store, FT4)
    S.wspr = WsprMonitor(S.radio, S.rtp, S.store)
    if RUNTIME.wspr_bands:
        try:
            await S.wspr.start(RUNTIME.wspr_bands)
        except Exception as e:
            log.warning("could not restart WSPR: %s", e)
    # each band's waterfall rows, kept for the page's window (the FT8/FT4 and WSPR pages' band waterfall)
    S.falls = Falls({"ft8": (lambda: S.ft8, Fall(2048, 0, 3000, 90)), "ft4": (lambda: S.ft4, Fall(2048, 0, 3000, 90)),
                     "wspr": (lambda: S.wspr, Fall(8192, 1380, 1620, 600))})
    S.falls.start()
    S.cw = CwMonitor(S.radio, S.rtp, S.store)
    if RUNTIME.cw_bands:
        try:
            await S.cw.start(RUNTIME.cw_bands)
        except Exception as e:
            log.warning("could not restart the CW skimmer: %s", e)
    for mon in (S.ft8, S.ft4):           # a monitor that was on: carry on
        if mon.saved_bands:
            try:
                await mon.start(mon.saved_bands)
            except Exception as e:
                log.warning("could not restart %s: %s", mon.proto.name, e)
    S.jx = Junctions()                  # highway junctions for placing public-safety calls (offline table)
    # the adsb.fi feed's circle: around the Bay, or the receiver's locator when that is elsewhere (rxapp/region.py)
    S.adsb = AdsbFeed(*region_centre(RUNTIME.qth, (37.6, -122.2)), enabled=RUNTIME.adsb_feed)
    S.adsb.start()                      # fetches only while a page is asking for aircraft
    S.ssbv = SsbTranscriber(S.radio, S.rtp, CONFIG.data_dir / "ssb", enabled=RUNTIME.ssb_transcribe)
    S.ssbv.start()
    S.p25live = P25Live(CONFIG.data_dir / "p25")
    await S.p25live.start()            # dsd-fme's decoded voice, for the P25 page's Listen
    S.sstv = SstvMonitor(S.radio, S.rtp, S.store)
    if RUNTIME.sstv_on:
        try:
            await S.sstv.start()
        except Exception as e:
            log.warning("could not restart the SSTV monitor: %s", e)
    if RUNTIME.band == "vhf":           # come back on the input that was selected last time
        try:
            await S.radio.switch_band("vhf", RUNTIME.vhf_center_hz)
            await S.spectrum.band_changed("hf")
        except Exception as e:
            log.warning("could not restore VHF: %s", e)
    S.tv = tvmod.Tv(S.radio, S.spectrum, CONFIG.data_dir, get_focus=_focus_now, set_focus=_write_focus,
                    event=S.store.event)
    S.radio.on_takeover = S.tv.taken_over               # another tab tuning stops the TV instead of failing
    S.panels = PanelHub(S.radio, S.spectrum)
    S.panels.scan_state = S.scanner.state                # the spectrum tiles show a scan's range and highlight its window
    S.panels.start()
    S.store.event("app_start")
    log.info("rxapp ready on http://%s:%d", CONFIG.host, CONFIG.port)
    yield
    if S.tv.state != "off":
        try:
            await S.tv.stop()            # the recording finished, the tuner and the voice session put back
        except Exception as e:
            log.warning("tv: %s", e)
    for ssrc, rec in list(S.recorders.items()):
        rec.stop()
    await S.monitor.stop()
    await S.falls.stop()
    if _INC_POOL is not None:
        _INC_POOL.shutdown(wait=False, cancel_futures=True)
    await S.ft8.stop(save=False)
    await S.ft4.stop(save=False)
    await S.wspr.stop(save=False)
    await S.cw.stop(save=False)
    await S.sstv.stop(save=False)
    await S.ssbv.stop()
    S.p25live.stop()
    await S.adsb.stop()
    await S.panels.stop()
    await S.hfgain.stop()
    await S.supervisor.stop()
    await S.spectrum.stop()
    await S.radio.close()
    S.rtp.close()
    S.store.event("app_stop")


app = FastAPI(title="rxapp", lifespan=lifespan)
app.add_middleware(AuthMiddleware, auth=Auth(CONFIG.data_dir / "auth.json"))   # remote (proxied) requests need a login


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Browsers must re-check the page and its scripts, so a reload always gets the current UI."""
    resp = await call_next(request)
    if not request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---------------------------------------------------------------- REST
class NewChannel(BaseModel):
    freq_hz: float
    mode: str = "am"
    label: str = ""
    band: Optional[str] = None
    kind: str = "listen"                # listen (a page's own) | air | safety (voice_session.py's recorders)
    keep_tuner: bool = False            # VHF outside the tuner window: stay parked rather than move the tuner
    squelch_db: Optional[List[float]] = None   # FM squelch [open, close] dB SNR instead of radiod's [8, 7]


class ChannelUpdate(BaseModel):
    freq_hz: Optional[float] = None
    mode: Optional[str] = None
    label: Optional[str] = None
    filter_hz: Optional[List[float]] = None     # [low, high] Hz around the carrier; [] = the mode's preset
    stereo: Optional[bool] = None               # WFM: FM stereo on / off


class SpectrumView(BaseModel):
    center_hz: Optional[float] = None
    bin_hz: Optional[float] = None


def _channel(ssrc):
    ch = S.radio.channels.get(ssrc)
    if ch is None:
        raise HTTPException(404, f"no channel {ssrc}")
    return ch


@app.get("/api/info")
async def info():
    return {"modes": list(MODES), "band_modes": BAND_MODES, "bands": {k: vars(b) for k, b in BANDS.items()},
            "max_freq_hz": CONFIG.max_freq_hz, "vhf_range_hz": [VHF_MIN_HZ, VHF_MAX_HZ],
            "adc_rates_hz": sorted(RADIOD_CONFS), "adc_rate_hz": RUNTIME.adc_rate_hz,
            "band": S.radio.band, "vhf": S.radio.vhf.info(), "spectrum": S.spectrum.info(),
            "hf_gain": {"db": RUNTIME.hf_gain_db, "min": SLIDER_MIN, "max": GAIN_MAX}}


# ---------------------------------------------------------------- region (rxapp/region.py)
class RegionPick(BaseModel):
    region: Optional[str] = None        # a key of rxapp/region.py REGIONS: us, ca, iaru1, uk, iaru2, iaru3, au, ...
    qth: Optional[str] = None           # the receiver's Maidenhead locator (as on the FT8 page)


# what this rxapp started with: the ADS-B area and the voice session's position reference are set from it at start
_START_ADSB_CENTRE = region_centre(RUNTIME.qth, (37.6, -122.2))


@app.get("/api/region")
async def region_info():
    """The regional frequencies in use (APRS, band plans, FM raster, ...) and the receiver's locator. "saved" is
    the setting; "next" what the next start of rxapp and voice_session.py will use (RXAPP_REGION wins), "env" set
    when RXAPP_REGION overrides the setting, "restart" whether a restart is needed for what was saved to take
    effect (another region, or a locator that moves the ADS-B area)."""
    nxt = region_load().name                       # what the next start picks (RXAPP_REGION wins over the setting)
    moved = region_centre(RUNTIME.qth, (37.6, -122.2)) != _START_ADSB_CENTRE
    return {**region_info_dict(REGION, RUNTIME.qth), "saved": RUNTIME.region, "next": nxt,
            "env": bool(os.environ.get("RXAPP_REGION")), "restart": nxt != REGION.name or moved}


@app.get("/api/region.js")
async def region_js():
    """The same, for pages to load before their own scripts: <script src="/api/region.js"></script> sets
    window.REGION synchronously, so constants built at load (presets, band plans) can use it."""
    body = "window.REGION = " + json.dumps(region_info_dict(REGION, RUNTIME.qth)) + ";\n" + _REGION_VIEW_JS
    return Response(body, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


# a map's opening view: the page's own when it is local to the receiver (within local_km of the locator), else the
# locator's centre (rxapp/region.py centre(): the same rule for the ADS-B reference)
_REGION_VIEW_JS = """window.regionView = function (lat, lon, zoom) {
  var r = window.REGION, h = r && r.home, k = Math.PI / 180;
  if (!h) return {lat: lat, lon: lon, zoom: zoom};
  var s = Math.pow(Math.sin((lat - h[0]) * k / 2), 2) + Math.cos(h[0] * k) * Math.cos(lat * k) * Math.pow(Math.sin((lon - h[1]) * k / 2), 2);
  if (6371 * 2 * Math.asin(Math.sqrt(Math.min(1, s))) <= r.local_km) return {lat: lat, lon: lon, zoom: zoom};
  return {lat: h[0], lon: h[1], zoom: Math.min(zoom, 9)};
};
"""


@app.post("/api/region")
async def region_set(body: RegionPick):
    """The Settings panel (index.html): the region and / or the locator. Saved now; the region takes effect when
    rxapp and voice_session.py next start, the locator on the maps when a page reloads."""
    if body.region is not None and body.region not in REGIONS:
        raise HTTPException(400, f"region is one of {', '.join(REGIONS)}")
    g = (body.qth or "").strip()
    if body.qth is not None and not re.fullmatch(r"[A-Ra-r]{2}\d{2}([A-Xa-x]{2})?", g):
        raise HTTPException(400, "give a Maidenhead locator like CM87 or JO91ab")
    if body.region is not None:
        RUNTIME.region = body.region
    if body.qth is not None:
        RUNTIME.qth = g[:2].upper() + g[2:4] + g[4:].lower()
    RUNTIME.save()
    S.store.event("region", region=RUNTIME.region, qth=RUNTIME.qth)
    return await region_info()


class BandSwitch(BaseModel):
    band: str
    center_hz: Optional[float] = None


class Coverage(BaseModel):
    adc_rate_hz: float


class VhfGain(BaseModel):
    vga: int


class VhfLna(BaseModel):
    lna: Union[int, str, None] = 0      # a fixed gain code 0-15, or "auto" (or null) for the chip's AGC


class TunerGain(BaseModel):
    lna: Optional[int] = None          # a fixed code 0-15; None: the tuner chip's AGC
    mixer: Optional[int] = None
    lna_cap: Optional[int] = None      # the old API: a fixed LNA code (it was never an AGC ceiling)
    mixer_cap: Optional[int] = None    # the code the mixer's AGC starts from (None: unchanged)


class HfGainSet(BaseModel):
    gain_db: Optional[float] = None     # None = automatic


@app.post("/api/band")
async def set_band(body: BandSwitch):
    """Select the HF input or the VHF/UHF tuner (optionally centred on center_hz)."""
    old = S.radio.band
    try:
        if body.band == "vhf" and old == "vhf" and body.center_hz:
            await S.radio.move_tuner(body.center_hz)
        else:
            await S.radio.switch_band(body.band, body.center_hz)
    except ValueError as e:
        raise HTTPException(400, str(e))
    for ssrc, rec in list(S.recorders.items()):       # recordings can't continue on a parked channel
        if S.radio.channels.get(ssrc) is None or S.radio.channels[ssrc].parked:
            S.recorders.pop(ssrc).stop()
    if body.band != old:
        await S.spectrum.band_changed(old)
        await S.hfgain.apply()          # manual HF gain back on HF; auto (rxapp's AGC) on VHF
    return await info()


@app.post("/api/coverage")
async def set_coverage(body: Coverage):
    """HF coverage: restart radiod at 64.8 MS/s (0-32 MHz) or 129.6 MS/s (0-64 MHz)."""
    try:
        await S.supervisor.set_coverage(body.adc_rate_hz)
    except ValueError as e:
        raise HTTPException(400, str(e))
    for mon in (S.ft8, S.ft4):           # 6 m comes and goes with the coverage
        if mon.running:
            await mon.start(mon.saved_bands)
    if S.cw.running:
        await S.cw.start(RUNTIME.cw_bands)
    return await info()


@app.post("/api/hf/gain")
async def hf_gain(body: HfGainSet):
    """HF front-end gain in dB (-41.5..+34; below -10 dB the attenuator is used), or null for auto."""
    await S.hfgain.set(body.gain_db)
    return {"db": RUNTIME.hf_gain_db, **S.hfgain.last}


@app.post("/api/vhf/gain")
async def vhf_gain(body: VhfGain):
    RUNTIME.vga = max(0, min(15, body.vga))
    RUNTIME.save()
    await S.radio.vhf.set_vga(RUNTIME.vga)
    return S.radio.vhf.info()


@app.post("/api/vhf/lna")
async def vhf_lna(body: VhfLna):
    """The R828D's LNA (the Radio page's LNA control): a fixed code 0-15, or "auto" for the chip's own AGC.
    Applied at once while the tuner is on (on HF, when it next switches to VHF) and saved (settings.json vhf_lna).
    "auto" suits a quiet site; with strong signals it overloads the ADC (see README, VHF)."""
    RUNTIME.vhf_lna = parse_lna(body.lna)
    RUNTIME.save()
    await S.radio.vhf.set_gains(RUNTIME.vhf_lna, None)
    return S.radio.vhf.info()


@app.post("/api/vhf/tuner_gain")
async def vhf_tuner_gain(body: TunerGain):
    """The R828D's LNA and mixer gain: a fixed code 0-15 each, or null for the chip's own AGC. Not saved: rxapp
    starts with the LNA at settings.json's vhf_lna (fixed 0 unless set to "auto") and the mixer on its AGC."""
    await S.radio.vhf.set_gains(body.lna, body.mixer, body.lna_cap, body.mixer_cap)
    return S.radio.vhf.info()


class Ft8Set(BaseModel):
    on: bool
    bands: Optional[list] = None        # band names ("40m", ...); None = every band the coverage allows


class Qth(BaseModel):
    grid: str


def _digital_mode_routes(name: str):
    """/api/ft8/... and /api/ft4/...: the same endpoints over the monitor and table of that protocol."""
    mon = lambda: getattr(S, name)

    @app.get(f"/api/{name}", name=f"{name}_info")
    async def info_():
        return mon().info()

    @app.post(f"/api/{name}", name=f"{name}_set")
    async def set_(body: Ft8Set):
        try:
            if body.on:
                await mon().start(body.bands)
            else:
                await mon().stop()
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
        return mon().info()

    @app.post(f"/api/{name}/qth", name=f"{name}_qth")
    async def qth_(body: Qth):
        """The receiver's Maidenhead locator, for distances and the home marker on the map."""
        g = body.grid.strip()
        if not re.fullmatch(r"[A-Ra-r]{2}\d{2}([A-Xa-x]{2})?", g):
            raise HTTPException(400, "give a Maidenhead locator like CM87 or CM87tj")
        RUNTIME.qth = g[:2].upper() + g[2:4] + g[4:].lower()
        RUNTIME.save()
        return mon().info()

    @app.get(f"/api/{name}/decodes", name=f"{name}_decodes")
    async def decodes_(since: float = 0, after_id: int = 0, band: Optional[str] = None, limit: int = 500):
        """Newest first. Poll with after_id = the largest id seen (slots on different bands finish apart)."""
        sql, args = f"SELECT * FROM {name} WHERE t > ? AND id > ?", [since, after_id]
        if band:
            sql, args = sql + " AND band = ?", args + [band]
        return await asyncio.to_thread(S.store.query, sql + " ORDER BY t DESC, band, hz LIMIT ?", args + [min(limit, 50000)])

    @app.get(f"/api/{name}/waterfall", name=f"{name}_waterfall")
    async def waterfall_(band: str, since: float = 0.0):
        """The band's waterfall rows after `since` (rxapp/bandfall.py): t (air time of each row's centre) and
        rows (base64, one byte per bin per row: dB = db_floor + v * db_step)."""
        return S.falls.get(name, band, since)

    @app.get(f"/api/{name}/conversations", name=f"{name}_conversations")
    async def conversations_(hours: float = 1.0, band: Optional[str] = None):
        sql, args = f"SELECT * FROM {name} WHERE t > ?", [time.time() - hours * 3600]
        if band:
            sql, args = sql + " AND band = ?", args + [band]
        return conversations(S.store.query(sql + " ORDER BY t, id", args))

    @app.get(f"/api/{name}/stats", name=f"{name}_stats")
    async def stats_(hours: float = 24.0):
        """Decodes and distinct stations per band, and per band per 15 min for a heat map."""
        t0 = time.time() - hours * 3600
        per_band = S.store.query("SELECT band, COUNT(*) AS decodes, COUNT(DISTINCT from_call) AS stations "
                                 f"FROM {name} WHERE t > ? GROUP BY band", (t0,))
        buckets = S.store.query("SELECT band, CAST(t / 900 AS INTEGER) * 900 AS t, COUNT(*) AS n "
                                f"FROM {name} WHERE t > ? GROUP BY band, CAST(t / 900 AS INTEGER)", (t0,))
        return {"per_band": per_band, "buckets": buckets}


_digital_mode_routes("ft8")
_digital_mode_routes("ft4")


@app.get("/api/wspr")
async def wspr_info():
    return S.wspr.info()


@app.post("/api/wspr")
async def wspr_set(body: Ft8Set):
    try:
        if body.on:
            await S.wspr.start(body.bands)
        else:
            await S.wspr.stop()
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return S.wspr.info()


@app.get("/api/wspr/waterfall")
async def wspr_waterfall(band: str, since: float = 0.0):
    """The band's WSPR waterfall rows after `since`, as /api/ft8/waterfall."""
    return S.falls.get("wspr", band, since)


@app.get("/api/wspr/spots")
async def wspr_spots(since: float = 0, after_id: int = 0, limit: int = 5000):
    """WSPR spots, newest first (poll with after_id)."""
    return S.store.query("SELECT * FROM wspr WHERE t > ? AND id > ? ORDER BY t DESC, band LIMIT ?",
                         (since, after_id, min(limit, 50000)))


@app.get("/api/cw")
async def cw_info():
    return S.cw.info()


@app.post("/api/cw")
async def cw_set(body: Ft8Set):
    try:
        if body.on:
            await S.cw.start(body.bands)
        else:
            await S.cw.stop()
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return S.cw.info()


@app.get("/api/cw/live")
async def cw_live(band: Optional[str] = None):
    """Signals being decoded now: frequency, speed, SNR and their latest text."""
    return S.cw.live(band)


@app.get("/api/cw/spots")
async def cw_spots(since: float = 0, after_id: int = 0, limit: int = 2000):
    """Calls heard after CQ / DE / TEST, newest first."""
    return S.store.query("SELECT * FROM cw_spots WHERE t > ? AND id > ? ORDER BY t DESC LIMIT ?",
                         (since, after_id, min(limit, 20000)))


@app.get("/api/cw/text")
async def cw_text(since: float = 0, band: Optional[str] = None, limit: int = 200):
    """Finished transmissions (a signal's text from its first to its last character), newest first."""
    sql, args = "SELECT * FROM cw_text WHERE t_end > ?", [since]
    if band:
        sql, args = sql + " AND band = ?", args + [band]
    return S.store.query(sql + " ORDER BY t_end DESC LIMIT ?", args + [min(limit, 5000)])


@app.get("/api/propagation")
async def propagation(minutes: float = 30):
    """Which bands are open now: per band, WSPR spots and FT8/FT4 decodes in the last `minutes`, distinct
    stations, and the farthest station heard (from grids)."""
    t0 = time.time() - minutes * 60
    me = grid_ll(RUNTIME.qth)
    bands = {}
    def row(b):
        return bands.setdefault(b, {"band": b, "wspr": 0, "ft8": 0, "ft4": 0, "cw": 0, "stations": set(), "far_km": 0, "far_call": None})
    for r in S.store.query("SELECT band, call, grid, km FROM wspr WHERE t > ?", (t0,)):
        x = row(r["band"]); x["wspr"] += 1; x["stations"].add(r["call"])
        if r["km"] and r["km"] > x["far_km"]:
            x["far_km"], x["far_call"] = r["km"], r["call"]
    for table in ("ft8", "ft4"):
        for r in S.store.query(f"SELECT band, from_call, extra FROM {table} WHERE t > ?", (t0,)):
            x = row(r["band"]); x[table] += 1
            if r["from_call"]:
                x["stations"].add(r["from_call"])
            g = (r["extra"] or "").split(" ")[0]
            if g and g != "RR73":
                d = km_between(me, grid_ll(g))
                if d and d > x["far_km"]:
                    x["far_km"], x["far_call"] = round(d, 1), r["from_call"]
    for r in S.store.query("SELECT band, call FROM cw_spots WHERE t > ?", (t0,)):
        x = row(r["band"]); x["cw"] += 1; x["stations"].add(r["call"])
    out = []
    for x in bands.values():
        x["stations"] = len(x["stations"])
        out.append(x)
    return {"minutes": minutes, "qth": RUNTIME.qth, "bands": out}


class SstvSet(BaseModel):
    on: bool


@app.get("/api/sstv")
async def sstv_info():
    return S.sstv.info()


@app.post("/api/sstv")
async def sstv_set(body: SstvSet):
    if body.on:
        await S.sstv.start()
    else:
        await S.sstv.stop()
    return S.sstv.info()


@app.get("/api/sstv/pictures")
async def sstv_pictures(limit: int = 200):
    return S.store.query("SELECT id, t, band, freq_hz, mode, complete, width, height FROM sstv "
                         "ORDER BY t DESC, id LIMIT ?", (min(limit, 2000),))


def _sstv_row(pid):
    r = S.store.query("SELECT * FROM sstv WHERE id = ?", (pid,))
    if not r:
        raise HTTPException(404, f"no picture {pid}")
    return r[0]


@app.get("/api/sstv/live/{band}.png")
async def sstv_live(band: str):
    """The picture being received on a band right now, as decoded so far."""
    path = S.sstv.dir / f"live_{Path(band).name}.png"
    if not path.exists():
        raise HTTPException(404, "nothing being received on that band")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/sstv/pictures/{pid}.png")
async def sstv_png(pid: int):
    return FileResponse(_sstv_row(pid)["png"], media_type="image/png")


@app.get("/api/sstv/pictures/{pid}.wav")
async def sstv_wav(pid: int):
    r = _sstv_row(pid)
    return FileResponse(r["wav"], media_type="audio/wav", filename=Path(r["wav"]).name)


@app.delete("/api/sstv/pictures/{pid}")
async def sstv_delete(pid: int):
    r = _sstv_row(pid)
    S.store._exec("DELETE FROM sstv WHERE id = ?", (pid,))
    Path(r["png"]).unlink(missing_ok=True)
    if not S.store.query("SELECT 1 FROM sstv WHERE wav = ?", (r["wav"],)):   # last picture from that audio
        Path(r["wav"]).unlink(missing_ok=True)
    return {"ok": True}


# ---------------------------------------------------------------- voice sessions (airband, public safety)
AIRBAND_DIR = CONFIG.data_dir / "airband"
SAFETY_DIR = CONFIG.data_dir / "safety"
MARINE_DIR = CONFIG.data_dir / "marine"
APRS_DIR = CONFIG.data_dir / "aprs"
P25_DIR = CONFIG.data_dir / "p25"
UHF_DIR = CONFIG.data_dir / "uhf"


def _session_dir(base: Path, name: Optional[str]) -> Path:
    if name:
        d = base / Path(name).name
        if not d.is_dir():
            raise HTTPException(404, f"no session {name}")
        return d
    dirs = sorted(p for p in base.glob("*") if p.is_dir()) if base.exists() else []
    if not dirs:
        raise HTTPException(404, "no session yet (run voice_session.py)")
    return dirs[-1]


def _jsonl(path: Path):
    return sessions.jsonl(path)            # read once, then only what's appended (rxapp/sessions.py)


def _session_info(base: Path, session: Optional[str]):
    d = _session_dir(base, session)
    status = {}
    try:
        status = json.loads((d / "status.json").read_text())
    except (OSError, ValueError):
        pass
    live = bool(status) and time.time() - status.get("t", 0) < 10
    return {"session": d.name, "live": live, "status": status,
            "sessions": sorted((p.name for p in base.glob("*") if p.is_dir()), reverse=True)}


def _session_transmissions(base: Path, session: Optional[str], after: int):
    """Transmissions in order (index = position); later transcripts (transcripts.jsonl) win."""
    return sessions.transmissions(_session_dir(base, session))[max(after + 1, 0):]


def _session_clip(base: Path, session: str, name: str):
    path = _session_dir(base, session) / Path(name).name
    if path.suffix != ".wav" or not path.exists():
        raise HTTPException(404, "no such clip")
    return FileResponse(path, media_type="audio/wav")


@app.get("/api/airband")
async def airband_info(session: Optional[str] = None):
    """The latest (or a named) airband session: its live status and the other sessions."""
    return _session_info(AIRBAND_DIR, session)


@app.get("/api/airband/transmissions")
async def airband_transmissions(session: Optional[str] = None, after: int = -1):
    return _session_transmissions(AIRBAND_DIR, session, after)


@app.get("/api/airband/clip/{session}/{name}")
async def airband_clip(session: str, name: str):
    return _session_clip(AIRBAND_DIR, session, name)


@app.get("/api/safety")
async def safety_info(session: Optional[str] = None):
    """The latest (or a named) public-safety session (recordings are kept 7 days)."""
    return _session_info(SAFETY_DIR, session)


@app.get("/api/safety/transmissions")
async def safety_transmissions(session: Optional[str] = None, after: int = -1):
    return _session_transmissions(SAFETY_DIR, session, after)


@app.get("/api/safety/clip/{session}/{name}")
async def safety_clip(session: str, name: str):
    return _session_clip(SAFETY_DIR, session, name)


@app.get("/api/marine")
async def marine_info(session: Optional[str] = None):
    """The latest (or a named) marine session: marine voice, NOAA weather channels, AIS state."""
    return _session_info(MARINE_DIR, session)


@app.get("/api/marine/transmissions")
async def marine_transmissions(session: Optional[str] = None, after: int = -1):
    return _session_transmissions(MARINE_DIR, session, after)


@app.get("/api/marine/clip/{session}/{name}")
async def marine_clip(session: str, name: str):
    return _session_clip(MARINE_DIR, session, name)


@app.get("/api/marine/vessels")
async def marine_vessels(session: Optional[str] = None):
    """Vessels decoded from AIS in this session (AIS-catcher via voice_session.py), with tracks."""
    d = _session_dir(MARINE_DIR, session)
    try:
        return json.loads((d / "vessels.json").read_text())
    except (OSError, ValueError):
        return {"t": None, "messages": 0, "vessels": [], "running": False, "error": None}


@app.get("/api/aprs")
async def aprs_info(session: Optional[str] = None):
    """The latest (or a named) APRS session's live status."""
    return _session_info(APRS_DIR, session)


@app.get("/api/aprs/stations")
async def aprs_stations(session: Optional[str] = None, since: float = 0.0):
    """APRS stations heard on the region's APRS frequency (rxapp/region.py: 144.390 MHz in North America, 144.800
    in IARU Region 1), decoded by multimon-ng + aprslib via voice_session.py, with tracks.
    since (the page's Reset stats): only stations heard since then, with their packets since then."""
    d = _session_dir(APRS_DIR, session)
    try:
        out = json.loads((d / "stations.json").read_text())
    except (OSError, ValueError):
        return {"t": None, "packets": 0, "stations": [], "running": False, "error": None}
    if since:
        pk = [p for p in _jsonl(d / "packets.jsonl") if (p.get("t") or 0) >= since]
        n = Counter((p.get("object_name") or p.get("from") or "").strip() for p in pk)
        out["packets"] = len(pk)
        out["stations"] = [{**s, "packets": n.get(s["name"], 0)} for s in out.get("stations", [])
                           if (s.get("last") or 0) >= since]
    return out


@app.get("/api/aprs/packets")
async def aprs_packets(session: Optional[str] = None, limit: int = 300):
    """The latest raw packets, newest first."""
    d = _session_dir(APRS_DIR, session)
    return list(reversed(_jsonl(d / "packets.jsonl")[-min(limit, 5000):]))


@app.get("/api/uhf")
async def uhf_info(session: Optional[str] = None):
    """UHF business and public safety (450-470 MHz): the latest (or a named) session's live status."""
    return _session_info(UHF_DIR, session)


@app.get("/api/uhf/transmissions")
async def uhf_transmissions(session: Optional[str] = None, after: int = -1):
    return _session_transmissions(UHF_DIR, session, after)


@app.get("/api/uhf/clip/{session}/{name}")
async def uhf_clip(session: str, name: str):
    return _session_clip(UHF_DIR, session, name)


@app.get("/api/p25")
async def p25_info(session: Optional[str] = None):
    """The latest (or a named) P25 session's live status."""
    return _session_info(P25_DIR, session)


@app.get("/api/p25/trunk")
async def p25_trunk(session: Optional[str] = None):
    """The 700 MHz trunked system as dsd-fme decodes it (rxapp/p25.py via voice_session.py): system IDs,
    control-channel lock, talkgroups heard in the last hour (encrypted or not) and the latest grants."""
    d = _session_dir(P25_DIR, session)
    try:
        return json.loads((d / "p25.json").read_text())
    except (OSError, ValueError):
        return {"t": None, "running": False, "error": None, "system": {}, "talkgroups": [], "grants": []}


@app.get("/api/p25/calls")
async def p25_calls(session: Optional[str] = None, limit: int = 300):
    """Recorded calls, newest first: talkgroup, radio ID, length, clip name, encrypted or not, and the
    transcript once voice_session.py has one (text; transcribed true, even when no words were found)."""
    return await asyncio.to_thread(_p25_call_list, session, min(limit, 2000))   # off the event loop: audio runs there


_P25_TEXT: Dict[str, tuple] = {}


def _p25_transcripts(path: Path) -> dict:
    """The session's transcripts by clip, read again only when the file has grown."""
    try:
        st = path.stat()
    except OSError:
        return {}
    hit = _P25_TEXT.get(str(path))
    if hit and hit[0] == (st.st_size, st.st_mtime):
        return hit[1]
    text = {r["clip"]: r for r in _jsonl(path) if r.get("clip")}
    _P25_TEXT.pop(str(path), None)
    _P25_TEXT[str(path)] = ((st.st_size, st.st_mtime), text)
    while len(_P25_TEXT) > 3:                        # the sessions looked at most recently
        _P25_TEXT.pop(next(iter(_P25_TEXT)))
    return text


def _p25_call_list(session: Optional[str], limit: int):
    from .p25 import list_calls
    d = _session_dir(P25_DIR, session)
    try:
        j = json.loads((d / "p25.json").read_text())
    except (OSError, ValueError):
        j = {}
    calls = list_calls(d / "calls", limit=limit, enc_calls=j.get("enc_calls", []), enc_tgs=set(j.get("enc_tgs", [])))
    text = _p25_transcripts(d / "transcripts.jsonl")     # voice_session.py's Whisper transcripts, by clip
    for c in calls:
        r = text.get(c["clip"])
        if r is not None:
            c["text"], c["text_hint"], c["transcribed"] = r.get("text", ""), r.get("text_atc", ""), True
    return calls


@app.get("/api/p25/threads")
async def p25_threads(session: Optional[str] = None, limit: int = 600):
    """Recorded calls as conversations (rxapp/p25.py threads): one talkgroup, calls less than 30 s apart."""
    from .p25 import threads
    calls = await p25_calls(session, limit)
    live = _session_info(P25_DIR, session).get("live")
    return threads(calls, now=None if live else (max((c["t"] + c["secs"] for c in calls), default=0) + 1e6))


_SUMMARY = None


def _summarizer():
    global _SUMMARY
    if _SUMMARY is None:
        from .geo import Geocoder
        from .summary import Summarizer
        _SUMMARY = Summarizer(Geocoder(CONFIG.data_dir / "geocode_cache.json"))
    return _SUMMARY


@app.get("/api/p25/summary")
async def p25_summary_status(session: Optional[str] = None):
    """The situation summary of a P25 session: the one being written (job: step, state) and the last one made.
    A session without one yet (the recorder restarted) shows the latest from an earlier session, with its name
    (last.session), so a restart doesn't take the report and its map off the page."""
    d = _session_dir(P25_DIR, session)
    st = _summarizer().status(d)
    if st["last"] is None:
        st["last"] = await asyncio.to_thread(_earlier_summary, d)
    return st


def _earlier_summary(d: Path) -> Optional[dict]:
    for e in sorted((x for x in d.parent.glob("*") if x.is_dir() and x.name < d.name), reverse=True):
        try:
            out = json.loads((e / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(out, dict) and out.get("text"):
            return {**out, "session": e.name}
    return None


@app.post("/api/p25/summary")
async def p25_summary_start(session: Optional[str] = None, minutes: int = 60):
    """Summarize a session's transcribed calls of the last `minutes` (0: all of it) with a local model in LM Studio
    (rxapp/summary.py; the transcripts never leave this computer), then pins its incidents on a map: the places it
    names are looked up with OpenStreetMap (rxapp/geo.py). Runs in the background: poll GET /api/p25/summary."""
    if minutes < 0 or minutes > 7 * 24 * 60:
        raise HTTPException(400, "minutes: 0 (whole session) to a week")
    d = _session_dir(P25_DIR, session)
    from .p25 import threads as make_threads
    threads = make_threads(await asyncio.to_thread(_p25_call_list, d.name, 1_000_000))
    if not _summarizer().start(d, threads, minutes):
        raise HTTPException(409, "a summary is already being written")
    return _summarizer().status(d)


@app.post("/api/p25/summary/pins")
async def p25_summary_pins(session: Optional[str] = None):
    """Pin the incidents of the session's last summary on the map (for one written before the map existed)."""
    d = _session_dir(P25_DIR, session)
    if not (d / "summary.json").exists():
        raise HTTPException(404, "no summary yet")
    try:
        started = _summarizer().start_pins(d)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    if not started:
        raise HTTPException(409, "a summary is already being written")
    return _summarizer().status(d)


@app.get("/api/p25/clip/{session}/{name}")
async def p25_clip(session: str, name: str):
    path = _session_dir(P25_DIR, session) / "calls" / Path(name).name
    if path.suffix != ".wav" or not path.exists():
        raise HTTPException(404, "no such clip")
    # softened like the live audio (rxapp/p25live.py: quieter, top rolled off, holes concealed); the file itself,
    # which Whisper reads, stays as dsd-fme wrote it
    data = await asyncio.to_thread(lambda: soften_wav(path.read_bytes()))
    return Response(data, media_type="audio/wav")


# Grouping a session into incidents is pure Python and takes seconds for a session days long: in a thread it would
# hold the interpreter lock that long, starving the event loop, which reads every channel's audio (the socket
# overflowed: 2-3 s holes on every band, FT8 slots skipped). So it runs in a process of its own, which reads the
# session's files itself; at most every INCIDENTS_EVERY s while the session grows, one build at a time.
INCIDENTS_EVERY = 15.0
_INC: dict = {"key": None, "val": None, "t": 0.0, "fut": None}
_INC_POOL: Optional[ProcessPoolExecutor] = None


def _incidents_pool() -> ProcessPoolExecutor:
    global _INC_POOL
    if _INC_POOL is None:
        _INC_POOL = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
    return _INC_POOL


@app.get("/api/safety/incidents")
async def safety_incidents(session: Optional[str] = None):
    """Public-safety incidents in a session: transmissions grouped by place, unit and type, each with its type,
    place (a highway junction or a town), track, units, state (open / closed: cleared, cancelled, quiet) and a
    timeline of its transmissions (plates, phone numbers, addresses and names taken out). See rxapp/incidents.py."""
    info = _session_info(SAFETY_DIR, session)
    d = SAFETY_DIR / info["session"]
    recs = sessions.transmissions(d)
    key = (info["session"], len(recs), recs[-1].get("text") if recs else None, int(time.time() // 60) if info["live"] else 0)
    same = _INC["key"] is not None and _INC["key"][0] == key[0]
    if _INC["key"] != key and _INC["fut"] is None and not (same and time.time() - _INC["t"] < INCIDENTS_EVERY):
        _INC["fut"] = asyncio.get_running_loop().run_in_executor(
            _incidents_pool(), build_session, str(d), time.time() if info["live"] else None)
        _INC["fut_key"] = key
    fut = _INC["fut"]
    if fut is not None and (not same or fut.done()):          # another session's (or no) list: wait for this one
        try:
            val = await asyncio.shield(fut)
        finally:
            if _INC["fut"] is fut:
                _INC["fut"] = None
        _INC.update(key=_INC.pop("fut_key", key), val=val, t=time.time())
        if _INC["key"][0] != key[0]:                          # that was another session's build: now this one
            return await safety_incidents(session)
    return {"session": info["session"], "junctions": bool(S.jx), "incidents": _INC["val"] or []}


# ---------------------------------------------------------------- receiver focus (voice_session.py reads this)
FOCUS_FILE = CONFIG.data_dir / "voice_control.json"
FOCUS_VALUES = {"air": "airband windows", "safety": "public-safety windows", "marine": "the marine window (AIS, marine radio, weather)",
                "aprs": f"the APRS window ({REGION.aprs_hz / 1e6:.3f} MHz)",
                "p25": "the 700 MHz P25 trunked system",
                "uhf": "the UHF business and public-safety windows (450-470 MHz)",
                "hf": "the HF input (FT8, SSTV, low band)",
                "pause": "paused for manual tuning"}


class Focus(BaseModel):
    focus: Optional[str] = None         # air | safety | marine | hf | pause | window:<name> | null (rotate through everything)


def _focus_now():
    try:
        return json.loads(FOCUS_FILE.read_text()).get("focus")
    except (OSError, ValueError):
        return None


def _write_focus(focus):
    FOCUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    FOCUS_FILE.write_text(json.dumps({"focus": focus, "since": time.time()}))
    S.store.event("voice_focus", focus=focus)


@app.get("/api/voice/focus")
async def get_focus():
    try:
        d = json.loads(FOCUS_FILE.read_text())
    except (OSError, ValueError):
        d = {"focus": None}
    return {**d, "label": focus_label(d.get("focus"))}


def focus_label(f):
    if f and f.startswith("window:"):
        return f"the {f[7:]} window"
    return FOCUS_VALUES.get(f, "rotating through all windows")


@app.post("/api/voice/focus")
async def set_focus(body: Focus):
    """Hold the voice session on one kind of window (the pages' "switch the receiver here" buttons), or on one
    window by name ("window:lowband", the names voice_session.py was started with)."""
    if body.focus is not None and body.focus not in FOCUS_VALUES and not re.fullmatch(r"window:[A-Za-z0-9_-]{1,32}", body.focus):
        raise HTTPException(400, f"focus is one of {', '.join(FOCUS_VALUES)}, window:<name> or null")
    if S.tv.held and body.focus != "pause":
        await S.tv.taken_over()                     # the TV stops and gives the tuner back
        if S.tv.held:
            raise HTTPException(409, "the TV tab is searching for stations; wait for it or stop it there")
    _write_focus(body.focus)
    return await get_focus()


# ---------------------------------------------------------------- ignored frequencies (voice_session.py reads this)
IGNORE_FILE = CONFIG.data_dir / "voice_ignore.json"


class IgnoreFreq(BaseModel):
    freq_hz: float
    ignore: bool = True


def _ignored():
    try:
        return sorted({float(round(f)) for f in json.loads(IGNORE_FILE.read_text()).get("hz", [])})
    except (OSError, ValueError, TypeError, AttributeError):
        return []


@app.get("/api/voice/ignore")
async def get_ignored():
    return {"hz": _ignored()}


@app.post("/api/voice/ignore")
async def set_ignored(body: IgnoreFreq):
    """Leave a frequency out of the voice session (no channel, no recording, no transcript), e.g. a local carrier
    that keys up without voice; ignore=false puts it back. The session picks the change up within a second."""
    if not 1e6 <= body.freq_hz <= 2e9:
        raise HTTPException(400, "freq_hz: 1 MHz to 2 GHz")
    hz = set(_ignored())
    (hz.add if body.ignore else hz.discard)(float(round(body.freq_hz)))
    IGNORE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = IGNORE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"hz": sorted(hz)}))
    tmp.replace(IGNORE_FILE)
    S.store.event("voice_ignore", freq_hz=body.freq_hz, ignore=body.ignore)
    return {"hz": sorted(hz)}


# ---------------------------------------------------------------- controller key bindings (web/controller.js)
CONTROLLER_FILE = CONFIG.data_dir / "controller.json"


@app.get("/api/controller")
async def get_controller():
    """Key / dial bindings for the tab shell: {"bindings": {"Shift+BracketRight": "tune_up_fast", ...}} or {} = defaults."""
    try:
        return json.loads(CONTROLLER_FILE.read_text())
    except (OSError, ValueError):
        return {}


@app.put("/api/controller")
async def put_controller(body: dict):
    b = body.get("bindings")
    if b is not None and not (isinstance(b, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in b.items())):
        raise HTTPException(400, "bindings is an object of combo -> action")
    CONTROLLER_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTROLLER_FILE.write_text(json.dumps({"bindings": b} if b is not None else {}, indent=1))
    return await get_controller()


# ---------------------------------------------------------------- SSB voice (HF)
@app.get("/api/ssb/channels")
async def ssb_channels():
    return ssb.channels(CONFIG.max_freq_hz)


class SsbBeat(BaseModel):
    ssrc: int
    transcribe: bool = True
    autotune: bool = False


class StatsReset(BaseModel):
    page: str
    on: bool = True                       # false: count everything again


STATS_PAGES = {"airband", "safety", "uhf", "marine", "aprs", "p25", "ft8", "ft4", "wspr", "cw", "sstv"}


@app.get("/api/stats/reset")
async def stats_reset_get():
    """When each page's counts were last reset ({page: unix time}); pages count only what came after."""
    return RUNTIME.stats_reset


@app.post("/api/stats/reset")
async def stats_reset_set(body: StatsReset):
    """Reset a page's counts (start counting now), or undo that. Nothing is deleted: pages filter by time."""
    if body.page not in STATS_PAGES:
        raise HTTPException(400, f"unknown page {body.page!r}")
    if body.on:
        RUNTIME.stats_reset[body.page] = round(time.time(), 1)
    else:
        RUNTIME.stats_reset.pop(body.page, None)
    RUNTIME.save()
    return RUNTIME.stats_reset


class SsbTranscribeSet(BaseModel):
    on: bool


@app.get("/api/ssb/transcribe")
async def ssb_transcribe_status():
    """Transcription of what the SSB Voice page plays: on/off, the channel it's on, utterances heard."""
    return S.ssbv.status()


@app.post("/api/ssb/transcribe")
async def ssb_transcribe_set(body: SsbTranscribeSet):
    S.ssbv.set_enabled(body.on)
    RUNTIME.ssb_transcribe = body.on
    RUNTIME.save()
    return S.ssbv.status()


@app.post("/api/ssb/transcribe/beat")
async def ssb_transcribe_beat(body: SsbBeat):
    """The page is playing this channel: transcribe and / or auto-tune it (until the heartbeats stop,
    rxapp/ssbvoice.py)."""
    S.ssbv.beat(body.ssrc, body.transcribe, body.autotune)
    return S.ssbv.status()


@app.get("/api/ssb/transcripts")
async def ssb_transcripts(after: float = 0.0, limit: int = 300, empty: bool = False):
    """Utterances with their text, newest first; empty=true also lists the ones Whisper found no words in."""
    return S.ssbv.transcripts(after=after, limit=min(limit, 2000), include_empty=empty)


@app.get("/api/ssb/clip/{day}/{name}")
async def ssb_clip(day: str, name: str):
    path = CONFIG.data_dir / "ssb" / Path(day).name / Path(name).name
    if path.suffix != ".wav" or not path.exists():
        raise HTTPException(404, "no such clip")
    return FileResponse(path, media_type="audio/wav")


class SsbCheck(BaseModel):
    group: Optional[str] = None          # one group (ham | air | mil | marine), or every listed channel
    skip: List[List[float]] = []         # [lo_hz, hi_hz] ranges already searched (a band scan): channels in them are left out


def _ssb_items(body: SsbCheck):
    return [c for c in ssb.channels(CONFIG.max_freq_hz)["channels"]
            if c["reachable"] and (body.group is None or c["group"] == body.group)
            and not any(len(r) == 2 and r[0] <= c["freq_hz"] <= r[1] for r in body.skip)]


@app.post("/api/ssb/check/stream")
async def ssb_check_stream(body: SsbCheck):
    """The channel check as NDJSON: {"partial": [{freq_hz, snr_db}]} per spectrum window, then {"done": result}."""
    items = _ssb_items(body)

    async def run(emit):
        return {"t": time.time(), "results": await ssb.check(S.scanner, items, on_results=emit)}
    return _ndjson(run)


@app.post("/api/ssb/check")
async def ssb_check(body: SsbCheck):
    """Signal in each listed channel's voice band right now (one spectrum capture per ~430 kHz of channels)."""
    items = _ssb_items(body)
    try:
        return {"t": time.time(), "results": await ssb.check(S.scanner, items)}
    except ValueError as e:
        raise HTTPException(409, str(e))


# ---------------------------------------------------------------- broadcast (AM / FM / shortwave)
_eibi: Optional[Eibi] = None


async def _schedule() -> Eibi:
    global _eibi
    if _eibi is None:                    # loads (and if needed downloads) the season's schedule on first use
        _eibi = await asyncio.to_thread(Eibi, CONFIG.data_dir / "eibi")
    return _eibi


# FM stereo: which stations send the 19 kHz pilot. Probed by opening a stereo WFM channel on every station in
# a tuner window at once and counting the stereo packets radiod sends (it sends stereo only with the pilot).
FM_STEREO_FILE = CONFIG.data_dir / "fm_stereo.json"
FM_PACKETS_PER_S = 150          # radiod's WFM output: 48 kHz in 320-frame packets


def _fm_stereo() -> Dict:
    try:
        return json.loads(FM_STEREO_FILE.read_text())
    except (OSError, ValueError):
        return {}


class StereoProbe(BaseModel):
    freqs_hz: List[float]
    seconds: float = 2.5


@app.get("/api/broadcast/fm/stereo")
async def fm_stereo_known():
    """{"<kHz>": {"stereo": true | false | null (no audio: squelched), "t": unix time}} from earlier probes."""
    return _fm_stereo()


@app.post("/api/broadcast/fm/stereo")
async def fm_stereo_probe(body: StereoProbe):
    return await _fm_stereo_run(body)


@app.post("/api/broadcast/fm/stereo/stream")
async def fm_stereo_probe_stream(body: StereoProbe):
    """The stereo probe as NDJSON: {"partial": {"<kHz>": verdict}} per tuner window, then {"done": result}."""
    return _ndjson(lambda emit: _fm_stereo_run(body, emit))


async def _fm_stereo_run(body: StereoProbe, emit=None):
    if S.radio.band != "vhf":
        raise HTTPException(409, "FM is on the VHF tuner; switch the input to VHF first")
    freqs = sorted({round(f / 1e5) * 1e5 for f in body.freqs_hz if REGION.fm[0] - 0.1e6 <= f <= REGION.fm[1] + 0.2e6})[:60]
    use = 2 * WINDOW_HZ * 0.85                     # stay clear of the tuner window's edges
    groups, i = [], 0
    while i < len(freqs):
        g = [f for f in freqs[i:] if f - freqs[i] <= use]
        groups.append(g)
        i += len(g)
    home = S.radio.vhf.center_hz
    known, out = _fm_stereo(), {}
    async with S.scanner.lock:                     # not under a scan
        try:
            for g in groups:
                if not all(S.radio.vhf.in_window(f) and abs(f - S.radio.vhf.center_hz) < use / 2 for f in g):
                    await S.radio.move_tuner((g[0] + g[-1]) / 2)
                chans, base = [], {}
                for f in g:
                    ch = await S.radio.create(f, "wfm", label="stereo probe", kind="probe", band="vhf")
                    await S.radio.tune(ch.ssrc, stereo=True)
                    S.rtp.subscribe(ch.ssrc, _noop_pcm)          # the hub learns channel counts only for subscribers
                    chans.append(ch)
                await asyncio.sleep(0.5)                          # let the stereo decoders settle
                for ch in chans:
                    base[ch.ssrc] = (S.rtp.packets[ch.ssrc], S.rtp.stereo_packets[ch.ssrc])
                wait = max(1.0, min(body.seconds, 6.0))
                await asyncio.sleep(wait)
                for ch in chans:
                    total = S.rtp.packets[ch.ssrc] - base[ch.ssrc][0]
                    st = S.rtp.stereo_packets[ch.ssrc] - base[ch.ssrc][1]
                    # audio flows at ~150 packets/s; much less means the squelch keeps closing: a weak signal,
                    # too weak for the stereo decoder whatever the station sends
                    weak = total < 0.8 * FM_PACKETS_PER_S * wait
                    verdict = None if total < 20 else True if st >= 0.3 * total else None if weak else False
                    out[f"{ch.freq_hz / 1e3:.0f}"] = {"stereo": verdict, "weak": weak and total >= 20, "t": time.time(),
                                                      "packets": total, "heard": total > 0}
                    S.rtp.unsubscribe(ch.ssrc, _noop_pcm)
                    await S.radio.remove(ch.ssrc)
                if emit:
                    emit({f"{ch.freq_hz / 1e3:.0f}": out[f"{ch.freq_hz / 1e3:.0f}"] for ch in chans})
        finally:
            for ch in [c for c in list(S.radio.channels.values()) if c.kind == "probe"]:
                S.rtp.unsubscribe(ch.ssrc, _noop_pcm)
                await S.radio.remove(ch.ssrc)
            if home and abs((S.radio.vhf.center_hz or 0) - home) > 1:
                await S.radio.move_tuner(home)
    for k, v in out.items():                       # the latest says how it is now
        known[k] = v
    FM_STEREO_FILE.write_text(json.dumps(known))
    return {"results": out, "known": known}


def _noop_pcm(pcm, ts, seq):
    pass


@app.get("/api/broadcast/stations")
async def broadcast_station_list():
    """Bay Area AM and FM stations (call sign, city, format)."""
    return broadcast_stations()


@app.get("/api/broadcast/sw/now")
async def broadcast_sw_now(band: Optional[str] = None):
    """Shortwave broadcasts scheduled right now (EiBi), within one broadcast band or all of them."""
    e = await _schedule()
    sw = [b for b in BANDS.values() if b.band == "hf" and b.mode == "am" and b.step_hz == 5e3]
    if band:
        sw = [b for b in sw if b.name == band]
        if not sw:
            raise HTTPException(404, f"no shortwave band {band}")
    out = []
    for b in sw:
        for x in e.on_air(b.start_hz / 1e3, b.stop_hz / 1e3):
            out.append({**x, "band": b.name})
    return {"file": e.file, "bands": [{"name": b.name, "start_hz": b.start_hz, "stop_hz": b.stop_hz} for b in sw],
            "now": sorted(out, key=lambda x: x["khz"])}


@app.get("/api/adsb")
async def adsb(since: float = 0.0):
    """Aircraft around the Bay from the adsb.fi open-data feed, with track points newer than `since`, merged with
    the aircraft this receiver heard itself (voice_session.py's ADS-B hops, adsb.json in the airband session):
    those carry heard_here (when last heard), heard_msgs, and stand on their own when adsb.fi doesn't list them."""
    snap = S.adsb.snapshot(since)
    local = _local_adsb()
    return merge_adsb(snap, local, since)


class AdsbFeedSwitch(BaseModel):
    on: bool


@app.post("/api/adsb/feed")
async def adsb_feed(body: AdsbFeedSwitch):
    """Turn the adsb.fi online feed on or off (kept across restarts). Off: nothing is fetched, and the map
    shows only the aircraft this receiver heard itself."""
    S.adsb.set_enabled(body.on)
    RUNTIME.adsb_feed = body.on
    RUNTIME.save()
    return {"feed": S.adsb.enabled}


def _local_adsb() -> dict:
    """The live airband session's adsb.json, if it was written in the last few minutes."""
    try:
        d = _session_dir(AIRBAND_DIR, None)
        p = d / "adsb.json"
        if time.time() - p.stat().st_mtime > 300:
            return {}
        return json.loads(p.read_text())
    except (HTTPException, OSError, ValueError):
        return {}


def merge_adsb(snap: dict, local: dict, since: float = 0.0) -> dict:
    """adsb.fi aircraft plus this receiver's: a match by ICAO address gets heard_here; one adsb.fi doesn't list
    is added from our own decode (position, altitude, speed, track and trail as heard here)."""
    out = {**snap, "local": {k: local.get(k) for k in ("t", "hops", "every", "secs", "busy", "plan",
                                                     "messages")} if local else None}
    mine = {a["hex"]: a for a in local.get("aircraft", [])} if local else {}
    planes = []
    for a in snap.get("aircraft", []):
        m = mine.pop(a["hex"].lower(), None)
        if m:
            a = {**a, "heard_here": m["heard"], "heard_msgs": m["messages"]}
        planes.append(a)
    for hx, m in mine.items():
        if m.get("lat") is None:
            continue                                    # identity or speed only: nothing to put on the map
        planes.append({"hex": hx, "flight": m.get("flight") or "", "type": "", "reg": "", "lat": m["lat"], "lon": m["lon"],
                       "alt": m.get("alt"), "ground": False, "gs": m.get("gs"), "track": m.get("track"), "rate": m.get("rate"),
                       "squawk": "", "t": m["t"], "heard_here": m["heard"], "heard_msgs": m["messages"], "only_here": True,
                       "trail": [p for p in m.get("trail", []) if p[0] > since]})
    out["aircraft"] = planes
    return out


@app.get("/api/health")
async def health():
    return S.supervisor.health


@app.get("/api/channels")
async def channels():
    return [c.to_dict() | {"recording": c.ssrc in S.recorders} for c in S.radio.channels.values()]


# who may make a channel here: a page listening ("listen") or a voice_session.py window (its profile's service)
CHANNEL_KINDS = ("listen", "air", "safety", "marine", "uhf", "aprs", "p25")


@app.post("/api/channels")
async def create_channel(body: NewChannel):
    if (body.band or S.radio.band) == "vhf" and S.radio.band == "vhf":
        await S.spectrum.ensure_live(body.freq_hz)
    try:
        if body.kind not in CHANNEL_KINDS:
            raise ValueError(f"kind is one of {', '.join(CHANNEL_KINDS)}")
        sq = body.squelch_db
        if sq is not None and not (len(sq) == 2 and 0 <= sq[1] < sq[0] <= 30):
            raise ValueError("squelch_db is [open, close] dB with 0 <= close < open <= 30")
        ch = await S.radio.create(body.freq_hz, body.mode, body.label, kind=body.kind, band=body.band,
                                  move_tuner=not body.keep_tuner, squelch=sq)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ch.to_dict()


@app.patch("/api/channels/{ssrc}")
async def update_channel(ssrc: int, body: ChannelUpdate):
    ch = _channel(ssrc)
    if ch.kind != "listen":       # a monitor's channel: retuning it would silently break the monitor
        raise HTTPException(409, f"channel {ssrc} belongs to the {ch.kind} monitor and can't be retuned")
    if ssrc in S.recorders and (body.mode not in (None, ch.mode)):
        raise HTTPException(409, "stop the recording before changing mode")
    if ch.band == "vhf" and S.spectrum.sweeping and body.freq_hz is not None:
        await S.spectrum.ensure_live(body.freq_hz)     # tuning means listening: tuner back to live
    try:
        flt = ... if body.filter_hz is None else body.filter_hz
        if flt is not ... and flt and not (len(flt) == 2 and -150e3 <= flt[0] < flt[1] <= 150e3):
            raise ValueError("filter_hz is [low, high] in Hz, low < high, within ±150 kHz")
        ch = await S.radio.tune(ssrc, body.freq_hz, body.mode, body.label, flt, body.stereo)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ch.to_dict()


@app.delete("/api/channels/{ssrc}")
async def delete_channel(ssrc: int):
    if _channel(ssrc).kind == "watch":
        raise HTTPException(409, "this channel belongs to a watch; delete the watch instead")
    if _channel(ssrc).kind in ("ft8", "ft4", "wspr", "cw"):
        raise HTTPException(409, f"this channel belongs to the {_channel(ssrc).kind.upper()} monitor; stop it on its tab")
    if _channel(ssrc).kind == "sstv":
        raise HTTPException(409, "this channel belongs to the SSTV monitor; stop it on the SSTV tab")
    if ssrc in S.recorders:
        S.recorders.pop(ssrc).stop()
    await S.radio.remove(ssrc)
    return {"ok": True}


@app.get("/api/channels/{ssrc}/status")
async def channel_status(ssrc: int):
    _channel(ssrc)
    ch = await S.radio.refresh(ssrc)
    return ch.to_dict()


@app.post("/api/channels/{ssrc}/record")
async def start_recording(ssrc: int):
    ch = _channel(ssrc)
    if ssrc in S.recorders:
        raise HTTPException(409, "already recording")
    if ch.parked:
        raise HTTPException(409, f"this channel is on {ch.band.upper()}; switch the input to record it")
    S.recorders[ssrc] = Recorder(S.rtp, S.store, ch)
    return {"recording": True, "path": str(S.recorders[ssrc].path)}


@app.delete("/api/channels/{ssrc}/record")
async def stop_recording(ssrc: int):
    rec = S.recorders.pop(ssrc, None)
    if rec is None:
        raise HTTPException(404, "not recording")
    return rec.stop()


@app.get("/api/spectrum")
async def spectrum_info():
    return S.spectrum.info()


@app.post("/api/spectrum")
async def spectrum_view(body: SpectrumView):
    await S.spectrum.configure(body.center_hz, body.bin_hz)
    return S.spectrum.info()


class ScanBands(BaseModel):
    bands: List[str]


@app.post("/api/scans/stream")
async def scans_stream(body: ScanBands, frames: int = 20, min_snr: float = 8.0):
    """Several HF bands scanned at the same time (a band's scan takes ~2 s of waiting for spectrum frames, so
    together they take about as long as one). NDJSON: {"partial": <a band's scan result>} as each finishes (or
    {"partial": {"band", "error"}}), then {"done": [all of them, in the order asked]}."""
    for b in body.bands:
        if b not in BANDS:
            raise HTTPException(404, f"unknown band {b}")
    return _ndjson(lambda emit: S.scanner.scan_many(body.bands, frames, min_snr, on_band=emit))


@app.post("/api/scan/{band}")
async def scan(band: str, frames: int = 20, min_snr: float = 8.0):
    if band not in BANDS:
        raise HTTPException(404, f"unknown band {band}")
    try:
        return await S.scanner.scan(band, frames, min_snr)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/scan/{band}/stream")
async def scan_stream(band: str, frames: int = 20, min_snr: float = 8.0):
    """The scan as NDJSON: {"partial": [{freq_hz, snr_db}]} as stations are found, then {"done": <the scan result>}
    (whose hits replace the partial ones: they are measured against the whole band's floor)."""
    if band not in BANDS:
        raise HTTPException(404, f"unknown band {band}")
    return _ndjson(lambda emit: S.scanner.scan(band, frames, min_snr, on_hits=emit))


def _ndjson(run):
    """Stream a long operation: run(emit) is a coroutine that calls emit(x) with each partial result and returns
    the final one. Lines: {"partial": x} ..., then {"done": result} or {"error": message}. The operation finishes
    even if the page goes away (a scan stores its result, a tuner sweep puts the tuner back)."""
    q: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            q.put_nowait({"done": await run(lambda x: q.put_nowait({"partial": x}))})
        except HTTPException as e:
            q.put_nowait({"error": e.detail})
        except (ValueError, RuntimeError, TimeoutError) as e:
            q.put_nowait({"error": str(e) or type(e).__name__})
        except Exception as e:
            log.exception("streamed operation")
            q.put_nowait({"error": f"internal error: {e}"})
        finally:
            q.put_nowait(None)

    task = asyncio.create_task(work())

    async def lines():
        while (m := await q.get()) is not None:
            yield json.dumps(m) + "\n"
        await task

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- TV (tv.py)
class TvStart(BaseModel):
    channel: int
    program: Optional[int] = None


class TvProgram(BaseModel):
    program: int


class TvRecord(BaseModel):
    on: bool


class TvScan(BaseModel):
    channels: Optional[List[int]] = None        # None = all of 2-36


@app.get("/api/tv")
async def tv_info():
    """The TV's state, plus who has the receiver: the page's "Receiver: ..." line (the TV takes it on Watch / Find
    stations and gives it back on Stop, so the page has no "switch receiver here" button)."""
    focus = _focus_now()
    rx = {"held": S.tv.held, "focus": focus, "label": focus_label(focus),
          "returns_to": focus_label(S.tv.prev_focus) if S.tv.held else None}
    return {**S.tv.info(), "receiver": rx}


@app.get("/api/tv/spectrum")
async def tv_spectrum():
    """The TV channel's power spectrum, five times a second while watching; 204 when there is none."""
    sp = S.tv.channel_spectrum()
    return sp if sp else Response(status_code=204)


@app.post("/api/tv/start")
async def tv_start(body: TvStart):
    """Watch RF channel `channel` (2-36). Pauses the voice session and holds the tuner until /api/tv/stop."""
    try:
        await S.tv.start(body.channel, body.program)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return S.tv.info()


@app.post("/api/tv/stop")
async def tv_stop():
    await S.tv.stop()
    return S.tv.info()


@app.post("/api/tv/program")
async def tv_program(body: TvProgram):
    try:
        await S.tv.select(body.program)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return S.tv.info()


@app.post("/api/tv/record")
async def tv_record(body: TvRecord):
    try:
        await S.tv.set_recording(body.on)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return S.tv.info()


class TvDump(BaseModel):
    seconds: float = 30


@app.post("/api/tv/dump")
async def tv_dump(body: TvDump):
    """Save the next `seconds` (max 600) of the raw transport stream, all programs, to rxapp_data/tv/dumps."""
    try:
        return {"file": str(S.tv.dump(body.seconds))}
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/tv/scan")
async def tv_scan(body: TvScan):
    """Look for stations, channel by channel (about 1.5 s each). NDJSON: {"partial": {done, total, found}} per
    channel, then {"done": [stations]}. The tuner and the voice session are put back afterwards."""
    for n in body.channels or []:
        if n not in tvmod.CHANNELS:
            raise HTTPException(400, f"TV channels are {tvmod.CHANNELS[0]} to {tvmod.CHANNELS[-1]}")
    return _ndjson(lambda emit: S.tv.find_stations(body.channels, on_progress=emit))


@app.get("/api/tv/live/{name}")
async def tv_live(name: str):
    """The live picture as HLS: live.m3u8, its fMP4 header init.mp4 and its two-second segments."""
    if not tvmod.LIVE_NAME.fullmatch(name):
        raise HTTPException(404, "no such file")
    f = S.tv.live_dir / name
    if not f.exists():
        raise HTTPException(404, "not live yet")
    kind = {".m3u8": "application/vnd.apple.mpegurl", ".m4s": "video/iso.segment"}.get(f.suffix, "video/mp4")
    return FileResponse(f, media_type=kind, headers={"Cache-Control": "no-cache"})


@app.get("/api/tv/recordings")
async def tv_recordings():
    return tvmod.recordings(S.tv.rec_dir)


@app.get("/api/tv/recordings/{name}")
async def tv_recording(name: str):
    if not tvmod.RECORDING_NAME.fullmatch(name) or not (S.tv.rec_dir / name).exists():
        raise HTTPException(404, "no such recording")
    return FileResponse(S.tv.rec_dir / name, media_type="video/mp4")


@app.delete("/api/tv/recordings/{name}")
async def tv_delete_recording(name: str):
    if not tvmod.RECORDING_NAME.fullmatch(name) or not (S.tv.rec_dir / name).exists():
        raise HTTPException(404, "no such recording")
    if S.tv.recording and S.tv.recording.get("file") == name:
        raise HTTPException(409, "still recording; stop it first")
    (S.tv.rec_dir / name).unlink()
    (S.tv.rec_dir / name).with_suffix(".json").unlink(missing_ok=True)
    return {"ok": True}


SURVEY_LAST = CONFIG.data_dir / "survey_last.json"
SURVEY_PAGES = ("uhf", "lband")          # each survey page keeps its own last survey


def _survey_file(page: str) -> Path:
    if page not in SURVEY_PAGES:
        raise HTTPException(404, f"no survey page {page!r}")
    return SURVEY_LAST if page == "uhf" else SURVEY_LAST.with_name(f"survey_last_{page}.json")


@app.post("/api/survey/stream")
async def survey_stream(lo_mhz: float = 200.0, hi_mhz: float = 1000.0, secs: float = 1.5, page: str = "uhf"):
    """A live VHF / UHF survey for a survey page (uhf: 200-1000 MHz, lband: 1000-1700 MHz), as NDJSON:
    {"partial": {start, av, mx, window, windows}} per tuner window (cells of 100 kHz from lo_mhz, dB above that
    window's floor), then {"done": the whole survey}, also kept as that page's last survey. It steps the tuner, so
    the voice session must be paused ("pause" focus)."""
    out = _survey_file(page)
    focus = None
    try:
        focus = json.loads(FOCUS_FILE.read_text()).get("focus")
    except (OSError, ValueError):
        pass
    if focus != "pause":
        raise HTTPException(409, "pause the voice session first (it would move the tuner during the survey)")
    secs = max(0.5, min(secs, 20.0))

    async def run(emit):
        r = await S.scanner.survey(lo_mhz * 1e6, hi_mhz * 1e6, secs, on_window=emit)
        out.write_text(json.dumps(r))
        return {k: v for k, v in r.items() if k not in ("av", "mx")}
    return _ndjson(run)


@app.post("/api/survey/stop")
async def survey_stop():
    """End the running survey after the tuner window in progress (the tuner goes back where it was)."""
    S.scanner.stop_survey()
    return {"stopping": True}


@app.get("/api/survey/last")
async def survey_last(page: str = "uhf"):
    """A survey page's last live survey (null if none yet)."""
    try:
        return json.loads(_survey_file(page).read_text())
    except (OSError, ValueError):
        return None


@app.get("/api/scans")
async def scans(band: Optional[str] = None, limit: int = 50):
    q = "SELECT s.*, COUNT(d.freq_hz) AS stations FROM scans s LEFT JOIN detections d ON d.scan_id = s.id"
    args = []
    if band:
        q += " WHERE s.band = ?"
        args.append(band)
    q += " GROUP BY s.id ORDER BY s.t DESC LIMIT ?"
    return S.store.query(q, args + [limit])


@app.get("/api/scans/{sid}")
async def scan_detail(sid: int):
    s = S.store.query("SELECT * FROM scans WHERE id = ?", (sid,))
    if not s:
        raise HTTPException(404)
    hits = S.store.query("SELECT freq_hz, snr_db FROM detections WHERE scan_id = ? ORDER BY snr_db DESC", (sid,))
    return s[0] | {"hits": hits}


@app.get("/api/occupancy/{band}")
async def occupancy(band: str, hours: float = 24):
    """For the dashboard: per channel, how often it was heard and its median SNR."""
    since = time.time() - hours * 3600
    nscans = S.store.query("SELECT COUNT(*) AS n FROM scans WHERE band = ? AND t >= ?", (band, since))[0]["n"]
    rows = S.store.query(
        "SELECT d.freq_hz, COUNT(*) AS heard, AVG(d.snr_db) AS mean_snr, MAX(d.snr_db) AS max_snr "
        "FROM detections d JOIN scans s ON s.id = d.scan_id WHERE s.band = ? AND s.t >= ? "
        "GROUP BY d.freq_hz ORDER BY d.freq_hz", (band, since))
    return {"band": band, "scans": nscans, "channels": rows}


@app.get("/api/timeline/{band}")
async def timeline(band: str, hours: float = 24):
    since = time.time() - hours * 3600
    return S.store.query(
        "SELECT s.t, d.freq_hz, d.snr_db FROM detections d JOIN scans s ON s.id = d.scan_id "
        "WHERE s.band = ? AND s.t >= ? ORDER BY s.t", (band, since))


@app.get("/api/recordings")
async def recordings(limit: int = 100):
    return S.store.query("SELECT * FROM recordings ORDER BY start DESC LIMIT ?", (limit,))


@app.get("/api/recordings/{rid}/audio")
async def recording_audio(rid: int):
    r = S.store.query("SELECT path FROM recordings WHERE id = ?", (rid,))
    if not r or not Path(r[0]["path"]).exists():
        raise HTTPException(404)
    return FileResponse(r[0]["path"], media_type="audio/wav", filename=Path(r[0]["path"]).name)


@app.get("/api/events")
async def events(limit: int = 100):
    return S.store.query("SELECT * FROM events ORDER BY t DESC LIMIT ?", (limit,))


@app.get("/api/health/history")
async def health_history(hours: float = 24):
    return S.store.query("SELECT * FROM health WHERE t >= ? ORDER BY t", (time.time() - hours * 3600,))


class NewSchedule(BaseModel):
    band: str
    every_min: float = 10


class NewWatch(BaseModel):
    freq_hz: float
    mode: str = "am"
    label: str = ""
    snr_db: float = 10
    transcribe: bool = False


@app.get("/api/schedules")
async def schedules():
    return S.monitor.schedules()


@app.post("/api/schedules")
async def add_schedule(body: NewSchedule):
    try:
        return {"id": S.monitor.add_schedule(body.band, max(1.0, body.every_min))}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/schedules/{sid}")
async def delete_schedule(sid: int):
    S.monitor.delete_schedule(sid)
    return {"ok": True}


@app.get("/api/watches")
async def watches():
    return S.monitor.watch_list()


@app.post("/api/watches")
async def add_watch(body: NewWatch):
    try:
        return {"id": await S.monitor.add_watch(body.freq_hz, body.mode, body.label, body.snr_db, body.transcribe)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/watches/{wid}")
async def delete_watch(wid: int):
    await S.monitor.delete_watch(wid)
    return {"ok": True}


# ---------------------------------------------------------------- WebSockets
@app.websocket("/ws/p25/audio")
async def ws_p25_audio(ws: WebSocket, tg: Optional[int] = None):
    """Live P25 voice (rxapp/p25live.py): follows activity, or only talkgroup `tg`. Frames as /ws/audio's."""
    await ws.accept()
    try:
        await S.p25live.serve(ws, tg)
    except (WebSocketDisconnect, RuntimeError):
        pass


@app.get("/api/p25/live")
async def p25_live():
    """Live voice: seconds since dsd-fme last sent audio, listeners, and each slot's current talkgroup."""
    return S.p25live.status()


@app.websocket("/ws/audio/{ssrc}")
async def ws_audio(ws: WebSocket, ssrc: int, since: Optional[float] = None):
    """Binary frames: u32 header (LE) + int16 LE PCM. Header: sample rate, with the top bit set when the
    PCM is stereo (L, R interleaved). since (epoch s, at most rtp.RECENT_SEC back): first the channel's audio
    from then on, which the hub kept, so a page switching to a channel that just keyed up hears it from the start."""
    await ws.accept()
    if ssrc not in S.radio.channels:
        await ws.close(code=4404)
        return
    q: asyncio.Queue = asyncio.Queue(maxsize=50 + 400)
    if since:
        ch = S.radio.channels.get(ssrc)
        hdr = np.array([ch.sample_rate if ch else 12000], "<u4").tobytes()
        for pcm in S.rtp.recent(ssrc, max(float(since), time.time() - 6.0)):
            try:
                q.put_nowait(hdr + pcm)           # before subscribing, in the same loop turn: no gap, no repeat
            except asyncio.QueueFull:
                break

    def on_pcm(pcm, ts, seq):
        ch = S.radio.channels.get(ssrc)
        rate = ch.sample_rate if ch else 12000
        if S.rtp.channels(ssrc) == 2:             # radiod sends stereo only while it hears the pilot
            rate |= 0x80000000
        try:
            q.put_nowait(np.array([rate], "<u4").tobytes() + pcm)
        except asyncio.QueueFull:
            pass  # slow client: drop rather than build latency

    S.rtp.subscribe(ssrc, on_pcm)
    try:
        while True:
            await ws.send_bytes(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        S.rtp.unsubscribe(ssrc, on_pcm)


@app.websocket("/ws/spectrum")
async def ws_spectrum(ws: WebSocket):
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=4)

    def on_frame(f):
        if q.full():
            q.get_nowait()
        q.put_nowait(f)

    S.spectrum.subs.append(on_frame)
    try:
        while True:
            f = await q.get()
            await ws.send_bytes(f.to_bytes())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if on_frame in S.spectrum.subs:
            S.spectrum.subs.remove(on_frame)


@app.websocket("/ws/panels")
async def ws_panels(ws: WebSocket):
    """The Radio page's panel grid: send {"ranges": [[lo_hz, hi_hz], ...]}; frames come back (see panels.py)."""
    await ws.accept()
    if S.spectrum.sweeping:                # an old wide VHF view would keep the tuner moving
        await S.spectrum.ensure_live(S.radio.vhf.center_hz)
    try:
        await S.panels.serve(ws)
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass


@app.websocket("/ws/status")
async def ws_status(ws: WebSocket):
    """Once a second: channel levels/SNR, radiod health, spectrum view."""
    await ws.accept()
    try:
        while True:
            for ch in S.radio.active():
                await S.radio.refresh(ch.ssrc)
            await ws.send_json({
                "band": S.radio.band, "vhf": S.radio.vhf.info(), "adc_rate_hz": RUNTIME.adc_rate_hz,
                "hf_gain_db": RUNTIME.hf_gain_db,
                "max_freq_hz": CONFIG.max_freq_hz,
                "t": time.time(),
                "channels": [c.to_dict() | {"recording": c.ssrc in S.recorders} for c in S.radio.channels.values()],
                "health": S.supervisor.health, "spectrum": S.spectrum.info(),
                "scanning": S.scanner.lock.locked()})
            await asyncio.sleep(1)
    except (WebSocketDisconnect, RuntimeError):
        pass


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Pages are small and change with rxapp: have browsers re-check them (scripts are versioned with ?v=)."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css")):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")

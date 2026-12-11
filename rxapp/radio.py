# SPDX-License-Identifier: GPL-3.0-or-later
"""Channel control on top of ka9q-python's RadiodControl.

rxapp owns the channels it creates. Each one is created with a finite lifetime and
refreshed by a keepalive, so if rxapp dies radiod drops them on its own instead of
demodulating forever.
"""

import asyncio
import logging
import math
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, Optional

from ka9q import RadiodControl

from .addr import maddr
from .config import BAND_MODES, CONFIG, MODES, RUNTIME, VHF_MAX_HZ, VHF_MIN_HZ
from .vhf import WINDOW_HZ, Vhf

SLIDE_MARGIN_HZ = 0.4e6     # tuning past the window's edge: keep the channel this far inside it

log = logging.getLogger(__name__)

LIFETIME_FRAMES = 1500        # radiod frames are 20 ms: 30 s without a refresh
KEEPALIVE_SEC = 10
STALL_SEC = 5                 # no new output packets for this long: re-create the channel
AGC_MODES = {"am", "sam", "usb", "lsb", "cwu", "cwl"}
AGC_CHECK_SEC = 1.5                 # after a channel opens: when to check its AGC really is on (_ensure_agc)
AGC_RETRY_SEC = 30.0                # a status poll that finds it off again switches it on at most this often
HF_SEED_DB = 90.0             # HF linear channels settle at 72-97 dB here; used when no neighbour's gain is known yet
SEED_MARGIN_DB = 10           # a borrowed gain is raised by this: the AGC comes down fast but climbs ~20 dB/s


@dataclass
class Channel:
    ssrc: int
    freq_hz: float
    mode: str
    label: str = ""
    kind: str = "listen"            # listen | watch | ft8
    band: str = "hf"                # hf | vhf
    sample_rate: int = 12000
    parked: bool = False            # True: not in radiod (other band selected)
    filter_hz: Optional[tuple] = None  # (low, high) audio passband instead of the preset's
    stereo: bool = False            # WFM: decode FM stereo (two interleaved channels at 48 kHz)
    fixed_rate: Optional[int] = None  # output sample rate instead of the mode's (CW skimmer: 48 kHz wide USB)
    squelch: Optional[tuple] = None   # FM squelch (open, close) dB instead of radiod's 8 / 7 (voice_session's recorders)
    packets: Optional[int] = None   # radiod's output packet count, for stall detection
    packets_t: Optional[float] = None
    reopens: int = 0
    created: float = field(default_factory=time.time)
    opened: float = 0.0             # when the channel was last (re)created in radiod: its AGC settles from here
    # Latest status from radiod
    power_db: Optional[float] = None
    noise_db: Optional[float] = None
    snr_db: Optional[float] = None
    gain_db: Optional[float] = None
    updated: Optional[float] = None

    def to_dict(self):
        return asdict(self)


def agc_seed(ch, channels) -> Optional[float]:
    """Gain to start a new channel's AGC from. radiod starts it low and climbs slowly, so a fresh channel is
    silent for ~4 s. Its own last gain if it had one (re-created after a band switch), else the nearest
    settled channel's on the same input, raised a little (a narrower filter needs more gain; too much is
    corrected at once)."""
    if ch.mode not in AGC_MODES:
        return None
    if ch.gain_db is not None:
        return max(-100.0, min(ch.gain_db, 100.0))                      # radiod refuses gains outside +-100 dB
    near = [c for c in channels if c is not ch and not c.parked and c.band == ch.band
            and c.mode in AGC_MODES and c.gain_db is not None]
    if not near:          # gains are only known once something polled status (e.g. right after a restart)
        return HF_SEED_DB if ch.band == "hf" else None
    return min(min(near, key=lambda c: abs(c.freq_hz - ch.freq_hz)).gain_db + SEED_MARGIN_DB, 100.0)   # radiod's limit


def estimate_snr(status: dict) -> Optional[float]:
    """Channel SNR from radiod status: baseband power vs noise density over the filter width."""
    p, n0 = status.get("baseband_power"), status.get("noise_density")
    lo, hi = status.get("low_edge"), status.get("high_edge")
    if None in (p, n0, lo, hi) or hi <= lo:
        return None
    noise = n0 + 10 * math.log10(hi - lo)
    return 10 * math.log10(max(10 ** ((p - noise) / 10) - 1, 1e-3))  # signal over noise, not (S+N)/N


def squelched(status: dict) -> bool:
    """Is the channel silent because its SNR squelch is shut? radiod sends no audio then (an FM channel tuned
    where nothing is on the air): the signal is below the squelch's open level. A channel with a signal above it
    and still no audio has really stalled. (A "main" FM channel left on a P25 frequency was re-created every
    6 s for 12 hours, Nov 2026.)"""
    if not status.get("snr_squelch_enable"):
        return False
    snr, level = estimate_snr(status), status.get("squelch_open")
    return snr is None or level is None or snr < level


class Radio:
    def __init__(self):
        self.status_addr = maddr(CONFIG.status_name)
        self.pcm_group = maddr(CONFIG.pcm_name)
        self.ctl: Optional[RadiodControl] = None
        self.channels: Dict[int, Channel] = {}
        self._keepalive: Optional[asyncio.Task] = None
        self.last_status_ok: Optional[float] = None
        self.band = "hf"
        self.vhf = Vhf()
        self.on_tuner_move = []          # async callbacks (the spectrum follows the tuner)
        self.vhf_paused = False          # a VHF sweep owns the tuner; VHF channels are parked
        self.held_by: Optional[str] = None   # a feature that needs the tuner where it put it (the TV); others can't move it
        self.on_takeover = None              # async callback: another tab wants the tuner; the holder lets go if it can
        self.store_event = lambda kind, **kw: None
        self._agc_checks = set()         # _ensure_agc tasks (kept so they aren't garbage-collected mid-run)
        self._agc_sem = asyncio.Semaphore(4)   # a band switch reopens ~50 channels: check a few at a time, not
        self._agc_fixed = {}             # all at once on the shared thread pool; ssrc -> when refresh() last fixed it

    # -- lifecycle -------------------------------------------------------
    async def connect(self):
        self.ctl = await asyncio.to_thread(
            RadiodControl, self.status_addr, client_id="rxapp", interface=CONFIG.iface_addr)
        self._keepalive = asyncio.create_task(self._keepalive_loop())
        log.info("radiod control at %s, audio group %s", self.status_addr, self.pcm_group)

    async def close(self):
        if self._keepalive:
            self._keepalive.cancel()
        for ssrc in list(self.channels):
            await self.remove(ssrc)
        if self.vhf.active:
            await self.vhf.disable()     # leave the radio on HF for the next user
        if self.ctl:
            await asyncio.to_thread(self.ctl.close)

    # -- channels --------------------------------------------------------
    # A channel keeps its real (RF) frequency and its band. On VHF radiod actually
    # demodulates the tuner's inverted IF, so _radiod_params() maps it. Channels of the
    # band not in use are "parked": kept here, absent from radiod.
    def _check(self, freq_hz: float, mode: str, band: str):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; choose from {', '.join(MODES)}")
        if mode not in BAND_MODES[band]:
            raise ValueError(f"{mode.upper()} isn't offered on {band.upper()}; use {', '.join(BAND_MODES[band])}")
        if band == "hf" and not 0 < freq_hz < CONFIG.max_freq_hz:
            raise ValueError(f"{freq_hz / 1e6:.4f} MHz is outside 0-{CONFIG.max_freq_hz / 1e6:.1f} MHz (HF input)")
        if band == "vhf" and not VHF_MIN_HZ <= freq_hz <= VHF_MAX_HZ:
            raise ValueError(f"{freq_hz / 1e6:.3f} MHz is outside the VHF tuner's "
                             f"{VHF_MIN_HZ / 1e6:.0f}-{VHF_MAX_HZ / 1e6:.0f} MHz")

    def _radiod_params(self, ch):
        preset, rate = MODES[ch.mode]
        if ch.band == "vhf":
            return self.vhf.to_if(ch.freq_hz), MODES[self.vhf.radiod_mode(ch.mode)][0], rate
        return ch.freq_hz, preset, ch.fixed_rate or rate

    async def _open(self, ch):
        freq, preset, rate = self._radiod_params(ch)
        await asyncio.to_thread(
            self.ctl.create_channel, frequency_hz=freq, preset=preset, sample_rate=rate,
            agc_enable=1, destination=self.pcm_group, ssrc=ch.ssrc, lifetime=LIFETIME_FRAMES)
        # a gain command switches radiod's AGC off (manual gain), so the seed goes first and the AGC is switched
        # on after it, starting from the seed. (The other way round left channels stuck at a fixed gain: AM
        # broadcast at the 100 dB an SSB neighbour suggests, every sample clipped.) create_channel's agc flag
        # doesn't take on this radiod either; without AGC the audio sits near -55 dBFS.
        seed = agc_seed(ch, list(self.channels.values()))
        if seed is not None:
            await asyncio.to_thread(self.ctl.set_gain, ch.ssrc, seed)
        await asyncio.to_thread(self.ctl.set_agc, ch.ssrc, True)
        if ch.filter_hz:
            await asyncio.to_thread(self.ctl.set_filter, ch.ssrc, *ch.filter_hz)
        if ch.mode == "wfm" and ch.stereo:
            await asyncio.to_thread(self.ctl.set_output_channels, ch.ssrc, 2)
        if ch.squelch:              # radiod's FM squelch (not its SNR squelch, which stays off), every (re)open
            await asyncio.to_thread(self.ctl.set_squelch, ch.ssrc, False, *ch.squelch)
        ch.parked, ch.opened = False, time.time()
        if ch.mode in AGC_MODES:
            self._agc_checks.add(asyncio.create_task(self._ensure_agc(ch, ch.opened)))
            for t in [t for t in self._agc_checks if t.done()]:
                self._agc_checks.discard(t)

    async def _ensure_agc(self, ch, opened: float, tries: int = 3):
        """Check, once the commands have landed, that radiod really runs the channel's AGC, and switch it on
        again if not. The commands are UDP: when a band switch reopens ~50 channels at once (~200 commands in a
        burst), one can be lost, and a lost AGC-on after the gain seed leaves the channel at that fixed gain. An
        AM broadcast station at a 90 dB seed came out with 91% of its samples clipped."""
        for _ in range(tries):
            await asyncio.sleep(AGC_CHECK_SEC)
            if ch.opened != opened or ch.parked or ch.mode not in AGC_MODES or ch.ssrc not in self.channels:
                return                               # closed, reopened or retuned to another mode since
            async with self._agc_sem:
                d = await self.status(ch.ssrc, timeout=2.0)
            if d is None or d.get("agc_enable") is not False:
                return
            log.warning("channel %d (%.1f kHz %s): AGC was off at %.0f dB gain; switching it on",
                        ch.ssrc, ch.freq_hz / 1e3, ch.mode, d.get("gain") or 0)
            await asyncio.to_thread(self.ctl.set_agc, ch.ssrc, True)

    async def _close(self, ch):
        ch.parked = True
        try:
            await asyncio.to_thread(self.ctl.remove_channel, ch.ssrc)
        except Exception as e:  # radiod may already have dropped it
            log.warning("remove %d: %s", ch.ssrc, e)

    def active(self):
        return [c for c in self.channels.values() if not c.parked]

    async def create(self, freq_hz: float, mode: str = "am", label: str = "", kind: str = "listen",
                     band: Optional[str] = None, filter_hz: Optional[tuple] = None, move_tuner: bool = True,
                     rate: Optional[int] = None, squelch: Optional[tuple] = None) -> Channel:
        band = band or self.band
        self._check(freq_hz, mode, band)
        if band == "vhf" and band == self.band and not self.vhf_paused and not self.vhf.in_window(freq_hz):
            if not move_tuner:
                pass                             # e.g. a page re-making its channel after a restart: stay parked
            else:
                await self.move_tuner(freq_hz)
        ssrc = secrets.randbelow(0x7FFFFFFF - 1000) + 1000  # stay clear of radiod's static channels
        ch = Channel(ssrc=ssrc, freq_hz=freq_hz, mode=mode, label=label, kind=kind, band=band,
                     sample_rate=rate or MODES[mode][1] or 48000, parked=True, filter_hz=filter_hz,
                     fixed_rate=rate if band == "hf" else None, squelch=tuple(squelch) if squelch else None)
        self.channels[ssrc] = ch
        if band == self.band and not (band == "vhf" and self.vhf_paused) and \
                not (band == "vhf" and not self.vhf.in_window(freq_hz)):
            await self._open(ch)
        log.info("created %s %s channel %d at %.3f kHz (%s)%s", band, kind, ssrc, freq_hz / 1e3, mode,
                 "" if band == self.band else " (parked)")
        return ch

    async def tune(self, ssrc: int, freq_hz: Optional[float] = None, mode: Optional[str] = None,
                   label: Optional[str] = None, filter_hz=..., stereo: Optional[bool] = None) -> Channel:
        """filter_hz: (low, high) passband in Hz around the carrier, None for the mode's preset, ... to keep."""
        ch = self.channels[ssrc]
        freq_hz = ch.freq_hz if freq_hz is None else freq_hz
        mode = ch.mode if mode is None else mode
        self._check(freq_hz, mode, ch.band)
        old_mode = ch.mode
        ch.freq_hz, ch.mode = freq_hz, mode
        if mode != old_mode:
            ch.filter_hz = None                  # a new mode starts from its preset's passband
        if filter_hz is not ...:
            ch.filter_hz = tuple(filter_hz) if filter_hz else None
        stereo_changed = stereo is not None and stereo != ch.stereo
        if stereo is not None:
            ch.stereo = stereo
        if label is not None:
            ch.label = label
        if ch.parked and ch.kind == "listen" and ch.band == "vhf" == self.band and not self.vhf_paused:
            # someone is listening on a channel the tuner's window has left: bring the tuner to it
            # (move_tuner opens it, with its mode, filter and stereo)
            if self.vhf.in_window(freq_hz):
                await self._open(ch)                   # already inside: just open it
            else:
                await self._bring_into_window(freq_hz)
            return ch
        if ch.parked:
            return ch
        if ch.band == "vhf" and self.vhf_paused:
            return ch
        if ch.band == "vhf" and not self.vhf.in_window(freq_hz):
            await self._bring_into_window(freq_hz)   # re-maps every VHF channel, this one included
        else:
            freq, preset, rate = self._radiod_params(ch)
            await asyncio.to_thread(self.ctl.set_frequency, ssrc, freq)
        if mode != old_mode or (filter_hz is not ... and not ch.filter_hz):
            freq, preset, rate = self._radiod_params(ch)        # the preset also restores its own filter
            await asyncio.to_thread(self.ctl.set_preset, ssrc, preset)
            if rate:
                await asyncio.to_thread(self.ctl.set_sample_rate, ssrc, rate)
            await asyncio.to_thread(self.ctl.set_agc, ssrc, True)
            if ch.mode in AGC_MODES:
                self._agc_checks.add(asyncio.create_task(self._ensure_agc(ch, ch.opened)))
            ch.sample_rate = rate or 48000          # WFM: radiod's output is always 48 kHz
        if ch.filter_hz and (filter_hz is not ... or mode != old_mode):
            await asyncio.to_thread(self.ctl.set_filter, ssrc, *ch.filter_hz)
        if ch.mode == "wfm" and (stereo_changed or mode != old_mode):
            await asyncio.to_thread(self.ctl.set_output_channels, ssrc, 2 if ch.stereo else 1)
        return ch

    async def pause_vhf(self):
        """Hand the tuner to a sweep: park every VHF channel."""
        self.vhf_paused = True
        for ch in self.active():
            if ch.band == "vhf":
                await self._close(ch)

    async def resume_vhf(self, center_hz: float):
        """Sweep finished: tuner to center_hz, VHF channels in the window come back."""
        self.vhf_paused = False
        await self.move_tuner(center_hz)

    async def _bring_into_window(self, freq_hz: float):
        """Tuning on past the edge slides the window along (the new range comes in a step at a time);
        a jump further away centres it on the new frequency."""
        c0 = self.vhf.center_hz or freq_hz
        if abs(freq_hz - c0) < 2 * WINDOW_HZ:
            side = 1 if freq_hz > c0 else -1
            await self.move_tuner(freq_hz - side * (WINDOW_HZ - SLIDE_MARGIN_HZ))
        else:
            await self.move_tuner(freq_hz)

    async def _take_over(self, by: Optional[str]):
        """Another tab wants the tuner: the holder (the TV) stops and gives it back if it can, else refuse."""
        if self.held_by and by != self.held_by and self.on_takeover is not None:
            await self.on_takeover()
        self._check_hold(by)

    def _check_hold(self, by: Optional[str]):
        if self.held_by and by != self.held_by:
            raise ValueError(f"the tuner is in use by the {self.held_by.upper()} tab; stop it there first")

    async def move_tuner(self, center_hz: float, by: Optional[str] = None):
        """Retune the VHF tuner so center_hz sits at the IF, and re-map the VHF channels. While a feature holds the
        tuner (held_by), only it may move it (by=)."""
        await self._take_over(by)
        await self.vhf.retune(center_hz)
        if self.band == "vhf" and not self.vhf_paused and not by:   # come back here after a restart (not to a TV channel)
            RUNTIME.vhf_center_hz = self.vhf.center_hz
            RUNTIME.save()
        for ch in list(self.channels.values()):
            if ch.band != "vhf" or self.band != "vhf" or self.vhf_paused:
                continue
            if self.vhf.in_window(ch.freq_hz):
                if ch.parked:
                    await self._open(ch)          # back inside the tuner's window
                else:
                    await asyncio.to_thread(self.ctl.set_frequency, ch.ssrc, self.vhf.to_if(ch.freq_hz))
            elif not ch.parked:
                await self._close(ch)             # outside the window: pause until the tuner returns
        for cb in self.on_tuner_move:
            await cb()

    async def switch_band(self, band: str, center_hz: Optional[float] = None, by: Optional[str] = None):
        if band not in ("hf", "vhf"):
            raise ValueError("band is hf or vhf")
        if band == self.band and (band == "hf" or center_hz is None):
            return
        await self._take_over(by)
        for ch in self.active():
            await self._close(ch)
        self.vhf_paused = False
        if band == "vhf":
            center = center_hz or self.vhf.center_hz or 97.4e6
            await self.vhf.enable(center)
        else:
            await self.vhf.disable()
        self.band = band
        for ch in list(self.channels.values()):   # pages can add channels while this awaits
            if ch.band == band:
                if band == "vhf" and not self.vhf.in_window(ch.freq_hz):
                    continue                      # outside the tuner window; stays parked
                await self._open(ch)
        log.info("band -> %s", band)
        RUNTIME.band, RUNTIME.vhf_center_hz = band, self.vhf.center_hz
        RUNTIME.save()
        self.store_event("band", band=band, center_hz=self.vhf.center_hz if band == "vhf" else None)

    async def restore(self):
        """After radiod restarted: re-select VHF if we were on it, re-create our channels."""
        if self.band == "vhf":
            await self.vhf.enable(self.vhf.center_hz)   # radiod's start-up resets the antenna switch
        n = 0
        for ch in list(self.channels.values()):   # pages can add channels while this awaits
            if not ch.parked:
                await self._open(ch)
                n += 1
        log.info("restored %d channels", n)

    async def remove(self, ssrc: int):
        ch = self.channels.pop(ssrc, None)
        if ch is not None and not ch.parked:
            await self._close(ch)

    # -- status ----------------------------------------------------------
    async def status(self, ssrc: int, timeout: float = 1.0) -> Optional[dict]:
        try:
            st = await asyncio.to_thread(self.ctl.poll_status, ssrc, timeout)
        except Exception:
            return None
        self.last_status_ok = time.time()
        return st.to_dict()

    async def refresh(self, ssrc: int) -> Optional[Channel]:
        ch = self.channels.get(ssrc)
        if ch is None or ch.parked:
            return ch
        d = await self.status(ssrc)
        if d is None:
            return ch
        if d.get("output_samprate"):
            ch.sample_rate = int(d["output_samprate"])
        await self._check_stall(ch, d.get("output_data_packets"), squelched(d))
        now = time.time()
        if d.get("agc_enable") is False and ch.mode in AGC_MODES and now - ch.opened > AGC_CHECK_SEC \
                and now - self._agc_fixed.get(ch.ssrc, 0) > AGC_RETRY_SEC:     # (see _ensure_agc) not every poll
            self._agc_fixed[ch.ssrc] = now
            log.warning("channel %d (%.1f kHz %s): AGC was off; switching it on", ch.ssrc, ch.freq_hz / 1e3, ch.mode)
            await asyncio.to_thread(self.ctl.set_agc, ch.ssrc, True)
        ch.power_db, ch.noise_db = d.get("baseband_power"), d.get("noise_density")
        ch.gain_db, ch.snr_db, ch.updated = d.get("gain"), estimate_snr(d), time.time()
        return ch

    async def _check_stall(self, ch, packets, quiet: bool = False):
        """A channel whose output stops (seen right after an input switch) is re-created. Not one whose squelch
        is shut (quiet: see squelched): its silence is the squelch, and re-creating it changes nothing."""
        now = time.time()
        if packets is None:
            return
        if quiet or ch.packets is None or packets != ch.packets:
            ch.packets, ch.packets_t = packets, now
            return
        if now - ch.packets_t >= STALL_SEC:
            log.warning("channel %d (%.3f kHz) produced no audio for %.0f s; re-creating it",
                        ch.ssrc, ch.freq_hz / 1e3, now - ch.packets_t)
            await self._close(ch)
            await self._open(ch)
            ch.reopens += 1
            ch.packets, ch.packets_t = None, now
            self.store_event("channel_reopen", ssrc=ch.ssrc, freq_hz=ch.freq_hz)

    async def _keepalive_loop(self):
        while True:
            await asyncio.sleep(KEEPALIVE_SEC)
            for ssrc in [c.ssrc for c in self.active()]:
                try:
                    await asyncio.to_thread(self.ctl.set_channel_lifetime, ssrc, LIFETIME_FRAMES)
                except Exception as e:
                    log.warning("keepalive %d: %s", ssrc, e)

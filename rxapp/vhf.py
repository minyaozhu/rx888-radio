# SPDX-License-Identifier: GPL-3.0-or-later
"""The RX-888's VHF/UHF path (R828D tuner) driven alongside radiod.

radiod keeps sampling the ADC as on HF; this module flips the antenna switch to the
tuner and programs it over USB control transfers (via ka9q-radio's rx888_vhf_demo
driver). The tuner mixes the wanted signal down to an IF around 4.57 MHz with the
local oscillator above the signal (LO = RF + IF), so the spectrum arrives inverted:

    f_if = IF - (f_rf - center)        center = RF frequency at the IF centre

Channels are radiod channels at f_if; sidebands swap (USB <-> LSB).
"""

import asyncio
import logging
import sys
import threading
import time
from typing import Optional

from .config import CONFIG, RUNTIME, VHF_MAX_HZ, VHF_MIN_HZ

sys.path.insert(0, str(CONFIG.radiod_script.parent.parent / "tools" / "ka9q-radio" / "rx888_vhf_demo"))
import rx888_vhf  # noqa: E402
import usb.core  # noqa: E402
import usb.util  # noqa: E402

log = logging.getLogger(__name__)

HF_GPIO = 0            # radiod's GPIO word on HF with dither and randomizer off
# Usable half-width around the IF. Measured with the 8 MHz channel filter: the IF passband is
# flat from ~0.3 to ~10.5 MHz, so +-4.2 MHz around 4.57 MHz (IF 0.37-8.77 MHz) is all in it.
WINDOW_HZ = 4.2e6
SWAP = {"usb": "lsb", "lsb": "usb", "cwu": "cwl", "cwl": "cwu"}


class Vhf:
    def __init__(self):
        self.active = False
        self.center_hz: Optional[float] = None
        self.if_hz = rx888_vhf.IF_CARRIER
        self.locked = None
        self._rx = None
        self._lock = threading.Lock()
        # the tuner's first two stages: None = the chip's own AGC (the default), or a fixed gain code 0-15
        self.lna: Optional[int] = None
        self.mixer: Optional[int] = None
        # with the AGC on, the gain code still matters: the chip treats it as a ceiling (measured: code 15 under
        # AGC gave ~20 dB more out of the tuner than code 0, the init value)
        self.lna_cap = 0
        self.mixer_cap = 0
        self.relocks = 0                 # times the lock check found the PLL unlocked and set it again

    # -- frequency mapping ---------------------------------------------------
    def to_if(self, rf_hz: float) -> float:
        return self.if_hz - (rf_hz - self.center_hz)

    def to_rf(self, if_hz: float) -> float:
        return self.center_hz + (self.if_hz - if_hz)

    @staticmethod
    def radiod_mode(mode: str) -> str:
        return SWAP.get(mode, mode)

    def in_window(self, rf_hz: float) -> bool:
        return self.center_hz is not None and abs(rf_hz - self.center_hz) <= WINDOW_HZ

    # -- hardware (blocking; run in a thread) ------------------------------------
    def _drop_handle(self):
        """Forget our USB handle: after the RX-888 drops off USB and comes back, the old one is dead."""
        if self._rx is not None:
            try:
                usb.util.dispose_resources(self._rx.dev)
            except Exception:
                pass
        self._rx = None

    def _robust(self, fn, *args):
        """Run a tuner operation; if the USB handle has gone stale (the radio re-enumerated), reopen
        the device, re-program the tuner from scratch and try once more. The demo driver calls
        sys.exit() on USB failures, which would take the whole server down: turn that into an error
        the supervisor can retry."""
        for attempt in (1, 2):
            try:
                return fn(*args)
            except (usb.core.USBError, SystemExit, OSError) as e:
                log.warning("VHF tuner USB error (%s)%s", e, "; reopening the device" if attempt == 1 else "")
                with self._lock:
                    self._drop_handle()
                if attempt == 2:
                    raise RuntimeError(f"VHF tuner not reachable over USB: {e}") from None
                if fn != self._enable_raw:              # the tuner lost its programming: start over,
                    fn = self._enable_raw                # at the frequency that was asked for
                time.sleep(1.0)

    def _enable(self, center_hz):
        return self._robust(self._enable_raw, center_hz)

    def _enable_raw(self, center_hz):
        with self._lock:
            if self._rx is None:
                self._rx = rx888_vhf.RX888()
            rx = self._rx
            rx.check_alive()
            rx.enter_vhf(HF_GPIO, False)
            rx.clkb_on(rx888_vhf.R828D_REF_HZ)
            rx.r828d_init()
            self._apply_gains(rx)
            rx.set_vga_gain(RUNTIME.vga)
            self.if_hz = rx.if_hz
            self.locked = rx.r828d_set_freq(int(center_hz))
            self.center_hz = float(center_hz)
            self.active = True
        log.info("VHF on: tuner at %.3f MHz, IF %.3f MHz, PLL %s", center_hz / 1e6, self.if_hz / 1e6,
                 "locked" if self.locked else "NOT locked")

    def _retune(self, center_hz):
        return self._robust(self._retune_raw, center_hz)

    def _retune_raw(self, center_hz):
        with self._lock:
            self.locked = self._rx.r828d_set_freq(int(center_hz))
            self.center_hz = float(center_hz)
        log.info("VHF tuner -> %.3f MHz (PLL %s)", center_hz / 1e6, "locked" if self.locked else "NOT locked")

    def _check_lock(self):
        """The R828D's VCO can drift out of lock while it sits on one frequency (it does when hot): read the lock
        bit, and if it's gone, set the PLL again. Returns the lock state, or None when the tuner is off."""
        with self._lock:
            if self._rx is None or not self.active or self.center_hz is None:
                return None
            if self._rx.pll_locked():
                self.locked = True
                return True
            self.locked = self._rx.r828d_set_freq(int(self.center_hz))
            self.relocks += 1
        log.warning("VHF tuner PLL lost lock at %.3f MHz; set again: %s (relock #%d)", self.center_hz / 1e6,
                    "locked" if self.locked else "NOT locked", self.relocks)
        return self.locked

    async def check_lock(self):
        try:
            return await asyncio.to_thread(self._check_lock)
        except (usb.core.USBError, SystemExit, OSError) as e:
            log.warning("VHF lock check: %s", e)
            return None

    def _disable(self):
        with self._lock:
            if self._rx is not None:
                try:
                    self._rx.standby(HF_GPIO)
                except (usb.core.USBError, SystemExit, OSError) as e:   # radio re-enumerated: it's on HF anyway
                    log.warning("VHF standby: %s", e)
                    self._drop_handle()
            self.active = False
        log.info("VHF off, back to HF")

    def _apply_gains(self, rx):
        # AGC bits: 1 = the chip sets the gain (bench-confirmed polarity, see rx888_vhf.R828D_INIT)
        rx.set_lna_gain(self.lna_cap if self.lna is None else self.lna)
        rx.set_lna_agc(self.lna is None)
        rx.set_mixer_gain(self.mixer_cap if self.mixer is None else self.mixer)
        rx.set_mixer_agc(self.mixer is None)

    def _set_gains(self, lna, mixer, lna_cap=None, mixer_cap=None):
        with self._lock:
            self.lna = None if lna is None else max(0, min(15, int(lna)))
            self.mixer = None if mixer is None else max(0, min(15, int(mixer)))
            if lna_cap is not None:
                self.lna_cap = max(0, min(15, int(lna_cap)))
            if mixer_cap is not None:
                self.mixer_cap = max(0, min(15, int(mixer_cap)))
            if self._rx is not None and self.active:
                try:
                    self._apply_gains(self._rx)
                except (usb.core.USBError, SystemExit, OSError) as e:
                    log.warning("VHF tuner gain: %s", e)
                    self._drop_handle()
        log.info("VHF tuner gain: LNA %s, mixer %s", f"auto (code {self.lna_cap})" if self.lna is None else self.lna,
                 f"auto (code {self.mixer_cap})" if self.mixer is None else self.mixer)

    def _set_vga(self, vga):
        with self._lock:
            if self._rx is not None and self.active:
                try:
                    self._rx.set_vga_gain(vga)
                except (usb.core.USBError, SystemExit, OSError) as e:
                    log.warning("VHF gain: %s", e)
                    self._drop_handle()

    async def enable(self, center_hz):
        if not VHF_MIN_HZ <= center_hz <= VHF_MAX_HZ:
            raise ValueError(f"VHF tuner range is {VHF_MIN_HZ / 1e6:.0f}-{VHF_MAX_HZ / 1e6:.0f} MHz")
        await asyncio.to_thread(self._enable, center_hz)

    async def retune(self, center_hz):
        if not VHF_MIN_HZ <= center_hz <= VHF_MAX_HZ:
            raise ValueError(f"VHF tuner range is {VHF_MIN_HZ / 1e6:.0f}-{VHF_MAX_HZ / 1e6:.0f} MHz")
        await asyncio.to_thread(self._retune, center_hz)

    async def disable(self):
        await asyncio.to_thread(self._disable)

    async def set_vga(self, vga):
        await asyncio.to_thread(self._set_vga, vga)

    async def set_gains(self, lna: Optional[int], mixer: Optional[int], lna_cap: Optional[int] = None,
                        mixer_cap: Optional[int] = None):
        """Fix the tuner's LNA and/or mixer gain (code 0-15), or None to leave it to the chip's AGC, which then
        uses lna_cap / mixer_cap (0-15; None keeps the current one) as its ceiling."""
        await asyncio.to_thread(self._set_gains, lna, mixer, lna_cap, mixer_cap)

    def info(self):
        return {"active": self.active, "center_hz": self.center_hz, "if_hz": self.if_hz,
                "locked": self.locked, "relocks": self.relocks, "window_hz": WINDOW_HZ, "vga": RUNTIME.vga,
                "lna": f"auto/{self.lna_cap}" if self.lna is None else self.lna,
                "mixer": f"auto/{self.mixer_cap}" if self.mixer is None else self.mixer}

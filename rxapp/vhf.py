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
        # the tuner's first two stages: a fixed gain code 0-15, or None for the chip's own AGC.
        # LNA: settings.json vhf_lna, fixed 0 by default (the chip's AGC overloads the ADC on strong signals: see
        # config.py). Mixer: its AGC, with gain code mixer_cap (the code it starts from).
        self.lna: Optional[int] = RUNTIME.vhf_lna
        self.mixer: Optional[int] = None
        self.mixer_cap = 0
        self.relocks = 0                 # times the lock check found the PLL unlocked and set it again
        self._warned_old_patch = False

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
            if not hasattr(self._rx, "pll_locked"):           # a ka9q-radio clone patched before pll_locked was added
                if not self._warned_old_patch:
                    self._warned_old_patch = True
                    log.warning("VHF lock check off: tools/ka9q-radio lacks pll_locked(); re-apply "
                                "ka9q/ka9q-radio-macos.patch (see ka9q/README.md)")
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
        # The two AGC bits are opposite ways round. LNA, reg 0x05 bit 4: 1 = gain fixed at the code, 0 = the chip's
        # AGC (measured on FM stations: with the bit set the level follows the code, -70/-47/-28 dB at 0/8/15; with
        # it clear it holds at -29 whatever the code; the ExtIO_sddc r82xx driver agrees). Mixer, reg 0x07 bit 4:
        # 1 = AGC. Written here rather than with set_lna_agc(), which upstream has backwards (fixed in
        # ka9q/ka9q-radio-macos.patch; a clone patched before then would invert it).
        rx.set_lna_gain(0 if self.lna is None else self.lna)
        rx._wr_mask(0x05, 0x00 if self.lna is None else 0x10, 0x10)
        rx.set_mixer_gain(self.mixer_cap if self.mixer is None else self.mixer)
        rx.set_mixer_agc(self.mixer is None)

    def _set_gains(self, lna, mixer, lna_cap=None, mixer_cap=None):
        with self._lock:
            if lna is None and lna_cap is not None:   # the old API's "AGC with ceiling N" was really fixed code N
                lna = lna_cap
            self.lna = None if lna is None else max(0, min(15, int(lna)))
            self.mixer = None if mixer is None else max(0, min(15, int(mixer)))
            if mixer_cap is not None:
                self.mixer_cap = max(0, min(15, int(mixer_cap)))
            if self._rx is not None and self.active:
                try:
                    self._apply_gains(self._rx)
                except (usb.core.USBError, SystemExit, OSError) as e:
                    log.warning("VHF tuner gain: %s", e)
                    self._drop_handle()
        log.info("VHF tuner gain: LNA %s, mixer %s", "AGC" if self.lna is None else f"fixed {self.lna}",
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
        """Fix the tuner's LNA and/or mixer gain (code 0-15), or None for the chip's AGC. lna_cap (the old API)
        means a fixed LNA code; mixer_cap is the code the mixer's AGC starts from (None keeps it)."""
        await asyncio.to_thread(self._set_gains, lna, mixer, lna_cap, mixer_cap)

    def info(self):
        return {"active": self.active, "center_hz": self.center_hz, "if_hz": self.if_hz,
                "locked": self.locked, "relocks": self.relocks, "window_hz": WINDOW_HZ, "vga": RUNTIME.vga,
                "lna": "auto" if self.lna is None else self.lna,
                "mixer": f"auto/{self.mixer_cap}" if self.mixer is None else self.mixer}

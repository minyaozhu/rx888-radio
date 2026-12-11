# SPDX-License-Identifier: GPL-3.0-or-later
"""Regional radio conventions: what differs between the US (ITU Region 2) and Europe (IARU Region 1).

rxapp started as a San Francisco Bay Area receiver, so frequencies like APRS on 144.390 MHz were fixed. The
region setting picks the values that depend on where the receiver is:

    us     APRS 144.390, 2 m 144-148, 70 cm 420-450, FRS / GMRS, NOAA weather radio, 25 kHz airband,
           AM broadcast 530-1700 kHz on 10 kHz, FM broadcast 88.1-107.9 on 200 kHz, the five US 60 m channels,
           SSTV 80 m 3.845 / 40 m 7.171, ATSC TV
    iaru1  APRS 144.800, 2 m 144-146, 70 cm 430-440, PMR446, no NOAA, 8.33 kHz airband,
           AM broadcast 531-1602 kHz on 9 kHz, FM broadcast 87.5-108.0 on 100 kHz, 60 m 5351.5-5366.5 kHz
           (WRC-15), the Region 1 phone segments, SSTV 80 m 3.735 / 40 m 7.165, no ATSC (DVB-T isn't decoded)

Set with "region" in rxapp_data/settings.json or RXAPP_REGION (the environment wins); read once at start, so
rxapp and voice_session.py need a restart after a change. Things specific to one site (the Bay's airband
sectors, public-safety systems, station lists) are not regional and stay as they are.

The map pages centre on the receiver's locator (settings "qth"): a page's own default view is kept when it lies
within LOCAL_KM of the locator (a Bay Area locator keeps the Bay views), else the map opens on the locator.
"""

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

from .config import CONFIG


@dataclass(frozen=True)
class Region:
    name: str
    label: str
    aprs_hz: float
    band_2m: Tuple[float, float]
    band_70cm: Tuple[float, float]
    personal: Tuple[float, float, str]                 # licence-free personal radio: lo, hi, label
    weather_hz: Tuple[float, ...]                      # NOAA weather radio (listen only); none outside the US
    mw: Tuple[float, float, float]                     # AM (medium wave) broadcast: first, last channel, raster
    fm: Tuple[float, float, float]                     # FM broadcast: first channel, last channel, raster
    air_grid_hz: float                                 # airband channel raster: 25 kHz, or 8.33 kHz (25 / 3)
    # amateur phone segments the SSB page searches: scanner band -> (lo, hi)
    phone: Dict[str, Tuple[float, float]]
    # 60 m: fixed channels (kHz, note) where the band is channelised, else a segment searched like the others
    sixty_channels: Tuple[Tuple[float, str], ...]
    sixty_segment: Optional[Tuple[float, float]]
    sstv: Tuple[Tuple[str, float, str], ...]           # SSTV calling frequencies: band, Hz, sideband
    wspr_60m_hz: float                                 # WSPR's 60 m dial
    tv: Optional[str]                                  # "atsc" where the TV page can decode, else None
    notes: Tuple[str, ...] = field(default=())


US = Region(
    name="us", label="United States (ITU Region 2)",
    aprs_hz=144.390e6, band_2m=(144e6, 148e6), band_70cm=(420e6, 450e6),
    personal=(462e6, 468e6, "FRS / GMRS"),
    weather_hz=(162.400e6, 162.425e6, 162.450e6, 162.475e6, 162.500e6, 162.525e6, 162.550e6),
    mw=(530e3, 1700e3, 10e3), fm=(88.1e6, 107.9e6, 200e3), air_grid_hz=25e3,
    phone={"160m": (1.8e6, 2.0e6), "80m": (3.6e6, 4.0e6), "40m": (7.125e6, 7.3e6), "20m": (14.15e6, 14.35e6),
           "17m": (18.11e6, 18.168e6), "15m": (21.2e6, 21.45e6), "12m": (24.93e6, 24.99e6), "10m": (28.3e6, 28.85e6)},
    sixty_channels=((5330.5, "US amateur 60 m channel (USB, 100 W ERP)"), (5346.5, "US amateur 60 m channel"),
                    (5357.0, "US amateur 60 m channel"), (5371.5, "US amateur 60 m channel"),
                    (5403.5, "US amateur 60 m channel")),
    sixty_segment=None,
    sstv=(("80m", 3.845e6, "lsb"), ("40m", 7.171e6, "lsb"), ("20m", 14.230e6, "usb"),
          ("20m-alt", 14.233e6, "usb"), ("15m", 21.340e6, "usb"), ("10m", 28.680e6, "usb")),
    wspr_60m_hz=5.2872e6, tv="atsc")

IARU1 = Region(
    name="iaru1", label="Europe, Africa, Middle East (IARU Region 1)",
    aprs_hz=144.800e6, band_2m=(144e6, 146e6), band_70cm=(430e6, 440e6),
    personal=(446.0e6, 446.2e6, "PMR446"),
    weather_hz=(),
    mw=(531e3, 1602e3, 9e3), fm=(87.5e6, 108.0e6, 100e3), air_grid_hz=25e3 / 3,
    # IARU Region 1 band plan: the parts phone is used in
    phone={"160m": (1.843e6, 2.0e6), "80m": (3.6e6, 3.8e6), "40m": (7.053e6, 7.2e6), "20m": (14.125e6, 14.35e6),
           "17m": (18.111e6, 18.168e6), "15m": (21.151e6, 21.45e6), "12m": (24.931e6, 24.99e6), "10m": (28.3e6, 29.1e6)},
    sixty_channels=(),
    sixty_segment=(5.354e6, 5.366e6),       # WRC-15 5351.5-5366.5 kHz; phone above the CW part, below weak-signal
    sstv=(("80m", 3.735e6, "lsb"), ("40m", 7.165e6, "lsb"), ("20m", 14.230e6, "usb"),
          ("20m-alt", 14.233e6, "usb"), ("15m", 21.340e6, "usb"), ("10m", 28.680e6, "usb")),
    wspr_60m_hz=5.3647e6, tv=None,
    notes=("TV: the TV page decodes ATSC 1.0 (North America); DVB-T / DVB-T2 isn't supported.",))

REGIONS: Dict[str, Region] = {r.name: r for r in (US, IARU1)}


def load(path=None) -> Region:
    """The region in use: RXAPP_REGION, else settings.json's "region", else the US."""
    name = os.environ.get("RXAPP_REGION")
    if not name:
        try:
            name = json.loads((path or CONFIG.data_dir / "settings.json").read_text()).get("region")
        except (OSError, ValueError, AttributeError):
            name = None
    return REGIONS.get(str(name or "us").lower(), US)


REGION = load()


# ---- the receiver's locator, for the maps ------------------------------------------------------------------
GRID = re.compile(r"^[A-R]{2}\d{2}([a-x]{2})?$", re.I)


def grid_ll(g: str) -> Optional[Tuple[float, float]]:
    """Maidenhead locator (4 or 6 characters) -> (lat, lon) of its centre, or None."""
    if not g or not GRID.match(g):
        return None
    g = g.upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6:
        lon += (ord(g[4]) - 65) * (2 / 24) + 1 / 24
        lat += (ord(g[5]) - 65) / 24 + 1 / 48
    else:
        lon, lat = lon + 1, lat + 0.5
    return lat, lon


LOCAL_KM = 250.0      # a view or reference this close to the locator is the receiver's own (a 4-character square is
                      # ~180 x 110 km and the receiver can sit near its edge: the Bay pages are up to ~100 km off CM87's centre)


def km(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1.0, h)))


def centre(grid: str, default: Tuple[float, float]) -> Tuple[float, float]:
    """Where a map or a position reference goes: the default if it is local to the receiver (within LOCAL_KM of
    the locator), else the locator's centre; the default too when there is no valid locator."""
    c = grid_ll(grid)
    if c is None or km(c, default) <= LOCAL_KM:
        return default
    return c


def info(region: Region, qth: str) -> dict:
    """What the pages get (/api/region, /api/region.js)."""
    d = asdict(region)
    d["regions"] = {r.name: r.label for r in REGIONS.values()}
    d["qth"] = qth
    d["home"] = grid_ll(qth)
    d["local_km"] = LOCAL_KM
    return d


def sixty_ssb_channels(region: Region) -> List[tuple]:
    """The SSB page's 60 m entries for the channel list (group, kHz, mode, name, note)."""
    return [("ham", k, "usb", f"60 m channel {i + 1}", note) for i, (k, note) in enumerate(region.sixty_channels)]

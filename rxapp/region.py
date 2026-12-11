# SPDX-License-Identifier: GPL-3.0-or-later
"""Regional radio conventions: what differs between countries and ITU / IARU regions.

rxapp started as a San Francisco Bay Area receiver, so frequencies like APRS on 144.390 MHz were fixed. The
region setting picks the values that depend on where the receiver is:

    us     APRS 144.390, 2 m 144-148, 70 cm 420-450, FRS / GMRS, NOAA weather radio, 25 kHz airband,
           AM broadcast 530-1700 kHz on 10 kHz, FM broadcast 88.1-107.9 on 200 kHz, the five US 60 m channels,
           SSTV 80 m 3.845 / 40 m 7.171, ATSC TV
    iaru1  APRS 144.800, 2 m 144-146, 70 cm 430-440, PMR446, no NOAA, 8.33 kHz airband,
           AM broadcast 531-1602 kHz on 9 kHz, FM broadcast 87.5-108.0 on 100 kHz, 60 m 5351.5-5366.5 kHz
           (WRC-15), the Region 1 phone segments, SSTV 80 m 3.735 / 40 m 7.165, no ATSC (DVB-T isn't decoded)
    ca     as the US; 70 cm 430-450
    iaru2  the Americas outside the US and Canada: APRS 144.390, FRS, FM on 100 kHz, WRC-15 60 m, no NOAA, no ATSC
    uk     as Region 1
    iaru3  Asia-Pacific: APRS 144.390, 2 m 144-148, PMR446, AM on 9 kHz, FM on 100 kHz, 25 kHz airband
    au     APRS 145.175, UHF CB 476-477 MHz, 70 cm 420-450, AM 531-1701 kHz
    nz     APRS 144.575, PRS 476-477 MHz
    jp     APRS 144.660, FM 76-95 MHz, licence-free 421-422 MHz radios, 2 m 144-146, no 60 m
    cn     APRS 144.640, licence-free 409 MHz radios, no 60 m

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
from dataclasses import asdict, dataclass, field, replace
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
    notes=("TV: the TV page decodes ATSC 1.0 (North America, South Korea); DVB-T / DVB-T2 isn't supported.",))

# ---- the rest of the world: the three ITU / IARU regions as defaults, and the countries that differ most from
# theirs. Where a country's value isn't listed it is its region's.
_SSTV_INTL = (("80m", 3.735e6, "lsb"), ("40m", 7.165e6, "lsb"), ("20m", 14.230e6, "usb"), ("20m-alt", 14.233e6, "usb"),
              ("15m", 21.340e6, "usb"), ("10m", 28.680e6, "usb"))
_WRC15 = (5.354e6, 5.366e6)                          # 60 m, WRC-15 5351.5-5366.5 kHz: the phone part
_NO_TV = ("TV: the TV page decodes ATSC 1.0 (North America, South Korea); DVB-T, ISDB-T and DTMB aren't supported.",)

# Region 2 outside the US and Canada (Latin America, Caribbean): APRS mostly 144.390 (Brazil 145.570, Argentina
# 144.930), FM on 100 kHz, the IARU Region 2 band plan; TV mostly ISDB-T
IARU2 = replace(US, name="iaru2", label="Americas outside the US and Canada (IARU Region 2)",
                band_70cm=(430e6, 440e6), personal=(462e6, 468e6, "FRS"), weather_hz=(),
                fm=(88.0e6, 108.0e6, 100e3),
                phone={"160m": (1.843e6, 2.0e6), "80m": (3.6e6, 4.0e6), "40m": (7.05e6, 7.3e6), "20m": (14.15e6, 14.35e6),
                       "17m": (18.111e6, 18.168e6), "15m": (21.15e6, 21.45e6), "12m": (24.931e6, 24.99e6), "10m": (28.3e6, 29.3e6)},
                sixty_channels=(), sixty_segment=_WRC15, wspr_60m_hz=5.3647e6, tv=None, notes=_NO_TV)
# Canada: as the US (APRS, FRS / GMRS, Weatheradio Canada on the NOAA channels, ATSC, the same 60 m channels),
# 70 cm 430-450
CA = replace(US, name="ca", label="Canada", band_70cm=(430e6, 450e6),
             sixty_channels=tuple((k, "Canadian amateur 60 m channel") for k, _ in US.sixty_channels))
# Region 3 (Asia-Pacific): APRS mostly 144.390, PMR446 in many countries, the IARU Region 3 band plan
IARU3 = replace(IARU1, name="iaru3", label="Asia-Pacific (IARU Region 3)", aprs_hz=144.390e6,
                band_2m=(144e6, 148e6), air_grid_hz=25e3, mw=(531e3, 1602e3, 9e3),
                phone={"160m": (1.843e6, 2.0e6), "80m": (3.6e6, 3.9e6), "40m": (7.06e6, 7.3e6), "20m": (14.15e6, 14.35e6),
                       "17m": (18.111e6, 18.168e6), "15m": (21.15e6, 21.45e6), "12m": (24.931e6, 24.99e6), "10m": (28.3e6, 29.3e6)},
                notes=_NO_TV)
AU = replace(IARU3, name="au", label="Australia", aprs_hz=145.175e6, band_70cm=(420e6, 450e6),
             personal=(476.425e6, 477.4e6, "UHF CB"), mw=(531e3, 1701e3, 9e3), fm=(87.6e6, 107.9e6, 100e3),
             phone={"160m": (1.843e6, 1.875e6), "80m": (3.6e6, 3.8e6), "40m": (7.075e6, 7.3e6), "20m": (14.15e6, 14.35e6),
                    "17m": (18.111e6, 18.168e6), "15m": (21.15e6, 21.45e6), "12m": (24.931e6, 24.99e6), "10m": (28.3e6, 29.3e6)})
NZ = replace(AU, name="nz", label="New Zealand", aprs_hz=144.575e6, band_70cm=(430e6, 440e6),
             personal=(476.425e6, 477.4e6, "PRS (UHF CB)"), mw=(531e3, 1611e3, 9e3), fm=(88.0e6, 108.0e6, 100e3),
             phone={**AU.phone, "160m": (1.843e6, 1.95e6), "80m": (3.6e6, 3.9e6)})
# Japan: FM 76-95 MHz, APRS 144.660, 2 m 144-146, licence-free "tokutei shōdenryoku" radios at 421-422 / 440 MHz;
# narrow, scattered HF phone allocations; no 60 m; ISDB-T TV
JP = replace(IARU3, name="jp", label="Japan", aprs_hz=144.660e6, band_2m=(144e6, 146e6),
             personal=(421.5e6, 422.3e6, "Licence-free (tokutei shōdenryoku)"), fm=(76.0e6, 95.0e6, 100e3),
             phone={"160m": (1.9075e6, 1.9125e6), "80m": (3.535e6, 3.575e6), "40m": (7.06e6, 7.2e6), "20m": (14.15e6, 14.35e6),
                    "17m": (18.111e6, 18.168e6), "15m": (21.15e6, 21.45e6), "12m": (24.931e6, 24.99e6), "10m": (28.3e6, 29.3e6)},
             sixty_segment=None)
# China: APRS 144.640, licence-free radios at 409.75-409.99 MHz, 40 m to 7.2, no 60 m; DTMB TV
CN = replace(IARU3, name="cn", label="China", aprs_hz=144.640e6, personal=(409.75e6, 409.99e6, "Licence-free 409 MHz"),
             fm=(87.5e6, 108.0e6, 100e3), phone={**IARU3.phone, "40m": (7.06e6, 7.2e6)}, sixty_segment=None)
# United Kingdom: Region 1, with its own 60 m allocation (the WRC-15 part is the one shared with everyone)
UK = replace(IARU1, name="uk", label="United Kingdom", notes=_NO_TV)

REGIONS: Dict[str, Region] = {r.name: r for r in (US, CA, IARU2, IARU1, UK, IARU3, AU, NZ, JP, CN)}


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

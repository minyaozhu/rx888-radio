# rx888-radio

Tools for driving an **RX-888 MkII** SDR from a Mac (Apple Silicon): **rxapp**, a browser SDR and monitoring app built on ka9q-radio's `radiod`; macOS ports of ka9q-radio and ka9q-web; SoapySDDC/SDR++ setup; and Python scripts that talk to the hardware directly.

> **Newer project: [SDR Monitor](https://github.com/minyaozhu/sdr-monitor)** grew out of this one and is where I add new
> features now. An RX-888 alone covers 0–64 MHz there; adding a USRP B210 brings airband, FM, P25 and TV. If you want
> VHF through the RX-888's own tuner, stay here.

![Bay Airband, Live: a map of the San Francisco Bay Area with its airports; SFO, Palo Alto, Moffett and San José arrivals labelled by call sign; the Listen panel following whichever tower or approach channel is on the air](docs/images/airband-map.webp)

*Bay Airband, Live (`/airband.html`): every airband channel in the RX-888's VHF window recorded and
transcribed on the Mac at once. Airports light up when their tower is on the air; the arrivals shown are
placed along the SFO approach from the controllers' instructions. (The page can now also overlay real positions
and tracks from the [adsb.fi](https://adsb.fi) ADS-B feed, matched to the call signs in the transcripts.) Listen
follows whichever channel is talking.*

![The timeline: one lane per flight (United 1387, American 2331, Delta 2038, United 1905, Alaska 1369…) with each transmission as a dot coloured by phase: check-in, speed/altitude, vector, traffic, cleared, handoff](docs/images/airband-timeline.webp)

*The same session as a timeline: one lane per flight, each call coloured by phase, from check-in to the
handoff to the tower. Scrub or Play to replay; click a dot to read the transcript and hear the clip.*

**Hear one:** [▶ American 2105 on NorCal Approach, 135.650 MHz (5 s, AAC)](docs/audio/american2105-cleared-ils28r.m4a)
([WAV](docs/audio/american2105-cleared-ils28r.wav)), 23 Oct 2026, 11:49 PDT. Whisper's transcript:
*"210 knots and cleared ILS to a right, American 2105"*, a read-back of a speed and an ILS approach
clearance to SFO's runway 28R. Recorded by `voice_session.py` and cleaned the same way the transcriber
sees it (carrier removed, 250–3200 Hz, normalised).

![FT8 Skywatch: a world map with the stations decoded on 160, 80 and 40 m (N6DF, K0PJH, WU8T, TI2SD, 7P8GE), lines joining stations that are calling each other (one reaching 7P8GE in Lesotho), the selected message "TI2SD N6DF CM87" explained, and the per-station timeline below](docs/images/ft8-skywatch.webp)

*FT8 Skywatch (`/#digital`, the FT8 / FT4 / WSPR tab): every FT8 message decoded on all HF bands at once, on a
world map and one timeline lane per station. Click a message to read it in plain words: here N6DF answering
TI2SD in Costa Rica with its grid. Stations that never send a grid are placed by call-sign prefix.*

![Band waterfall: 40 m FT8 as the decoder hears it, 0-3000 Hz across, the last 75 s down the page with dashed 15-second slot lines; each decode written on its trace (CQ W7WKR CN97, VE3APT AK6XK RR73, HA7NPU AK6XK -25), coloured by the stage of the contact, and the latest slots' decodes listed by frequency at the right](docs/images/ft8-waterfall.webp)

*The band waterfall on the same page: one band's 3 kHz live, like WSJT-X's, with every decode written on its
own trace and coloured by where the contact is (CQ, report, roger, 73). Click one to read it.*

![The Radio tab: four spectrum + waterfall panels. 0–2 MHz zoomed to the AM broadcast band with its stations as bright peaks; the whole 2–30 MHz HF range; FM broadcast and airband from the VHF tuner, greyed because the receiver is on HF and they show their last picture. The spectra are colour-coded persistence displays: the trace coloured by level, a fading purple trail behind it](docs/images/radio-panels.webp)

*The Radio tab (`/#radio`): four panels, each on its own range, live where the receiver is listening (here the
HF input: the AM band and 2–30 MHz) and showing their last picture elsewhere (FM broadcast and airband, from the
VHF tuner). Shift + wheel or Shift + dial zooms a panel; "Fit 8.4 MHz" follows the VHF tuner's window. The
spectrum is a persistence display: the live trace coloured by level over a trail that fades in about a second.*

## The hardware

- **HF direct sampling:** LTC2208 16-bit ADC, up to ~130 MSPS, covering roughly 0–64 MHz in one stream.
- **VHF/UHF:** R828D tuner, about 25 MHz–1.8 GHz.
- **Interface:** Cypress FX3 over USB 3. The firmware (`SDDC_FX3.img`) must be loaded into the FX3's RAM on every plug-in; until then it shows up as `04b4:00f3` (bootloader), and afterwards as `04b4:00f1`.
- It needs a real USB 3 (SuperSpeed) link for full sample rates.

## What's here

| Script | What it does |
|---|---|
| **`rxapp/`** | **Your own SDR app: HF (0–32 or 0–64 MHz) and VHF/UHF inputs, browser waterfall, click-to-tune, audio, scans, FT8, FT4 and WSPR on every band at once with world maps and band conditions, a CW skimmer (every Morse signal decoded at once, with spots), an SSTV picture monitor, a live Bay Area airband map, a public-safety monitor (CHP low band, VHF-high), maritime (AIS ships, marine radio, NOAA weather), APRS, SSB voice channels, server-side monitoring, auto-recovery. `./run_rxapp.sh`, then http://127.0.0.1:8090: tabs for RX-888 Radio, Broadcast (AM / SW / FM), SSB, HF Weak Signal (FT8 / FT4 / WSPR / CW), Airband, Public safety (with Maritime), P25, SSTV, Survey (UHF and L-band) and TV. See [rxapp/README.md](rxapp/README.md)** |
| **`voice_session.py`** | **Records and transcribes every voice channel in view at once, rotating through windows: airband approach and towers, CHP's low band (HF input), VHF-high public safety. Feeds the Airband and Public safety tabs. See [rxapp/README.md](rxapp/README.md#voice-sessions-airband-and-public-safety)** (`airband_session.py` is the old name and still works) |
| `probe.py` | Finds the RX-888, reports firmware state and USB link speed |
| `rx888/usb.py` | USB discovery (VID/PID for bootloader and SDDC states) |
| `am_scan.py` | Scans the AM broadcast band through SoapySDDC, tries several IF gains, lists stations by SNR; `--tune` sets SDR++ to the strongest |
| `rx888/sddc.py` | Direct control: HF/VHF port, gain, VHF tuner, ADC rate, sample stream |
| `fm_scan.py` | Scans the FM band on the VHF input; `--tune` sets SDR++ to the strongest station (WFM) |
| `ka9q/` | ka9q-radio (radiod, multichannel) ported to macOS; see [ka9q/README.md](ka9q/README.md) |
| `run_sdrpp.sh` | Launches the locally built SDR++ with the official SoapySDDC driver |

## Setup

Using a coding agent (Codex, Claude Code, Antigravity…)? Point it at [AGENTS.md](AGENTS.md): the build order with
checks, a code map, the project's conventions and what it must never do.

On an Apple-silicon Mac with [Homebrew](https://brew.sh):

```bash
git clone https://github.com/minyaozhu/rx888-radio.git && cd rx888-radio
./setup.sh                  # --region iaru1 --grid KO02 for your region and locator; --p25, --tv, --minimal, --help
./run_rxapp.sh              # then open http://127.0.0.1:8090
```

`setup.sh` installs the Homebrew packages, builds ka9q-radio and the decoders in `tools/` at the exact versions in
[tools/versions.txt](tools/versions.txt) with this repo's macOS patches, installs the Python packages in
[requirements.lock](requirements.lock), writes first settings from
[settings.example.json](settings.example.json), and runs the tests. It can be run again at any time: finished parts
are skipped, and your settings and data are left alone. The folder's path can't contain spaces. Whisper's speech
model (about 1.6 GB) downloads itself the first time something is transcribed.

Outside the US, pick the region in **⚙ Settings** (top bar) and restart, or set it before the first start:
`"region": "iaru1"` in `rxapp_data/settings.json` (or `RXAPP_REGION=iaru1`), for European frequencies (APRS
144.800, PMR446, 8.33 kHz airband, the IARU Region 1 band plan, 9 kHz AM and 100 kHz FM broadcast rasters); set
your locator there too, so the maps open on you. See
[rxapp/README.md, Region](rxapp/README.md#region).

Firmware: nothing to download. The RX-888's firmware comes with ka9q-radio (`tools/ka9q-radio/share/SDDC_FX3.img`), and radiod loads it into the radio at each start.

## SDR++ with the RX-888 (via the official SoapySDDC driver)

The RX-888 runs in SDR++ through its **SoapySDR** input and **SoapySDDC**, the SoapySDR driver from the official [ik1xpv/ExtIO_sddc](https://github.com/ik1xpv/ExtIO_sddc) project. It's the same core that Windows HDSDR users run: HF and VHF ports, RF attenuation (−31.5–0 dB) and IF gain (−24.6–+33.1 dB), 2–64 MSPS, 10 kHz–1800 MHz, and a NEON-optimized downconverter on Apple Silicon. It also uploads the firmware itself (embedded in the driver).

```bash
brew install cmake fftw glfw volk rtaudio soapysdr

# Driver
git clone --depth 1 https://github.com/ik1xpv/ExtIO_sddc.git tools/ExtIO_sddc
cmake -S tools/ExtIO_sddc -B tools/ExtIO_sddc/build -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64
cmake --build tools/ExtIO_sddc/build -j10

# SDR++ with the SoapySDR input
git clone --depth 1 https://github.com/AlexandreRouma/SDRPlusPlus.git tools/SDRPlusPlus
cmake -S tools/SDRPlusPlus -B tools/SDRPlusPlus/build -DCMAKE_BUILD_TYPE=Release -DOPT_BUILD_SOAPY_SOURCE=ON -DOPT_BUILD_AIRSPY_SOURCE=OFF -DOPT_BUILD_AIRSPYHF_SOURCE=OFF -DOPT_BUILD_HACKRF_SOURCE=OFF -DOPT_BUILD_PLUTOSDR_SOURCE=OFF -DOPT_BUILD_RTL_SDR_SOURCE=OFF -DOPT_BUILD_AUDIO_SOURCE=OFF -DOPT_BUILD_DISCORD_PRESENCE=OFF
make -C tools/SDRPlusPlus/build -j10
```

`tools/soapysddc_macos.patch` fixes an off-by-one in the driver's USB string handling (the device label picked up random bytes after the serial, so SDR++ never matched its saved settings). Apply it after cloning: `git -C tools/ExtIO_sddc apply ../soapysddc_macos.patch`.

Python scripts that use the driver (`am_scan.py`) run in `.venv-soapy`, which sees Homebrew's SoapySDR bindings:

```bash
/opt/homebrew/bin/python3.15 -m venv --system-site-packages .venv-soapy
.venv-soapy/bin/pip install numpy pyusb
.venv-soapy/bin/python am_scan.py --tune
```

Close SDR++ before running a script: only one program can hold the RX-888. At HF the driver tunes about 850 Hz high; `am_scan.py` allows for it.

`run_sdrpp.sh` points `SOAPY_SDR_PLUGIN_PATH` at the driver build, so nothing is installed system-wide. Check the driver alone with `SOAPY_SDR_PLUGIN_PATH=tools/ExtIO_sddc/build/SoapySDDC SoapySDRUtil --probe="driver=SDDC"`. The run root (`tools/SDRPlusPlus/root_dev`) is a copy of `root/` plus a `modules/` folder of links to the built `.dylib` files.

In the SoapySDR source menu: antenna **HF** for 0–64 MHz (AM broadcast, shortwave, ham bands), **VHF** for FM broadcast, airband and above.

### Superseded: SDR++'s own SDDC input

SDR++ also has a built-in `sddc_source`, but it's an unfinished stub (hard-coded serial and firmware path, VHF port selected while doing HF direct sampling, USB reads that overflow on macOS and wedge the device). `tools/sdrpp_sddc_macos.patch` makes it work for HF, but it has no gain or port controls. Use the SoapySDR input instead. (The patch's firmware path reads `@ROOT@/fw/SDDC_FX3.img`; replace `@ROOT@` with this folder before applying it.)

## Roadmap

- **ADS-B from the RX-888 itself.** The map shows aircraft from the adsb.fi feed today; the 1090 MHz
  demodulator (`rxapp/modes.py`) is ready and tested, but the current antenna hears nothing at 1090 MHz (see
  [rxapp/README.md](rxapp/README.md#ads-b-not-yet)); needs a 1090 MHz antenna, or a second dongle.
- Infer aircraft positions from what controllers say (altitudes on known approach paths, "N miles south of",
  named fixes), with uncertainty circles.
- Wider live VHF window (~10 MHz) by moving the tuner IF up and opening its widest filter.
- Stereo and RDS for WFM.

## Feedback

Questions, bug reports and ideas are welcome as [GitHub issues](https://github.com/minyaozhu/rx888-radio/issues);
pull requests too.

## License

GPL-3.0-or-later (see [LICENSE](LICENSE)), matching ka9q-radio, whose patched sources and configs this repo ships.
Every source file carries an `SPDX-License-Identifier` line.

## Credits and third-party licenses

This repo contains only its own code, configuration and the patches below. The programs and libraries it uses
are fetched or installed separately (`tools/` is git-ignored) and stay under their own licenses. If you
redistribute a bundle that includes any of them, include each one's license file, and for the GPL ones the
corresponding source.

**Patched here** (each patch is under the license of the project it modifies)

| Project | License | Patch |
|---|---|---|
| [ka9q-radio](https://github.com/ka9q/ka9q-radio) (Phil Karn, KA9Q) | GPL-3.0 | `ka9q/ka9q-radio-macos.patch` |
| [ka9q-web](https://github.com/wa2n-code/ka9q-web) | GPL-3.0 | `ka9q/ka9q-web-macos.patch` |
| [onion](https://github.com/davidmoreno/onion) | GPL-2.0-or-later or Apache-2.0 | `ka9q/onion-macos.patch` |
| [SDR++](https://github.com/AlexandreRouma/SDRPlusPlus) | GPL-3.0 | `tools/sdrpp_sddc_macos.patch` |
| [ExtIO_sddc / SoapySDDC](https://github.com/ik1xpv/ExtIO_sddc) | MIT | `tools/soapysddc_macos.patch` |

**Run as separate programs** (built into `tools/`, see the READMEs)

| Program | License | Used for |
|---|---|---|
| [ft8_lib](https://github.com/kgoba/ft8_lib) | MIT | FT8 / FT4 decoding |
| [WSJT-X](https://wsjt.sourceforge.io/) `lib/wsprd` | GPL-3.0 | WSPR decoding (its Fortran OSD routine replaced by a C stub) |
| [AIS-catcher](https://github.com/jvde-github/AIS-catcher) | GPL-3.0 | AIS ship positions |
| [multimon-ng](https://github.com/EliasOenal/multimon-ng) | GPL-2.0 | APRS (AFSK1200) |

**Python packages** (`requirements.txt`)

| Package | License |
|---|---|
| numpy, scipy, pyusb, uvicorn | BSD |
| FastAPI, ka9q-python, mlx-whisper (OpenAI Whisper weights: MIT), sstv | MIT |
| pyModeS | GPL-3.0 |
| aprslib | GPL-2.0-or-later |

**In the browser** (loaded from CDNs): fonts [Barlow, Barlow Condensed](https://fonts.google.com/specimen/Barlow) and
[IBM Plex Mono](https://github.com/IBM/plex) (SIL Open Font License 1.1, served by Google Fonts, so pages that use them
contact fonts.googleapis.com), [Leaflet](https://leafletjs.com) (BSD-2-Clause),
[D3](https://d3js.org) and [topojson-client](https://github.com/topojson/topojson-client) (ISC),
[world-atlas](https://github.com/topojson/world-atlas) (ISC, from public-domain Natural Earth data).

**Data and services** (fetched at run time; not stored in this repo)

| Source | Terms | How rxapp complies |
|---|---|---|
| [OpenStreetMap](https://www.openstreetmap.org/copyright) map tiles | ODbL data; [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) | Attribution on every map; light, interactive use only |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) data via a [Geofabrik](https://download.geofabrik.de) extract | ODbL 1.0 | Only to build `rxapp/data/junctions.json` (which streets meet which highway, and where): a derived table kept in the repo with the attribution in its `source` field and `rxapp/junctions.py` |
| [adsb.fi](https://adsb.fi) open data | Personal, non-commercial use; attribution | Credited on the airband map; ≤ 1 request/s |
| [EiBi](http://www.eibispace.de) shortwave schedule | Free to use | Downloaded per season into `rxapp_data/eibi/` |
| Wikipedia, *List of radio stations in the San Francisco Bay Area* | CC BY-SA 4.0 | Only call signs, frequencies, cities and formats (facts) in `rxapp/broadcast.py`, with the source named |
| [AirNav](https://www.airnav.com) / FAA airport frequencies | Public facts | Frequencies only |
| HF voice channels in `rxapp/ssb.py` (ICAO Pacific MWARA / VOLMET, USAF HFGCS, USCG, amateur band plans) | Public facts | Frequencies and names only, compiled for this repo |

**Optional tools mentioned** (not included): [Karabiner-Elements](https://karabiner-elements.pqrs.org) (public domain,
The Unlicense) for the dial rule in `karabiner/` (our own JSON), and Ulanzi Studio (Ulanzi's own app, proprietary) for
the Ulanzi Dial. Ulanzi is a trademark of its owner, named only to say which device this works with.

**Radio content.** The audio clip and screenshots in `docs/` are the author's own receptions: the 5 s clip is air
traffic control (NorCal Approach, 135.650 MHz); the screenshots show OpenStreetMap tiles with their attribution and
airline flight numbers heard on the air (positions inferred from the controllers' instructions). Recordings and
transcripts (`rxapp_data/`, `recordings/*.wav`) are git-ignored and stay local; in the US, 47 U.S.C. § 605
limits divulging the contents of radio communications other than broadcast, amateur, CB and distress traffic, so
check the rules before publishing recordings or transcripts, especially of public-safety channels.

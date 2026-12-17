# rxapp

A browser SDR and monitoring app for the RX-888, built on ka9q-radio's `radiod` (the macOS port in
[`../ka9q`](../ka9q/README.md)). `radiod` owns the radio and demodulates any number of channels at once;
rxapp is its only client.

```
RX-888 ─USB─▶ radiod ──multicast (loopback)──▶ rxapp (FastAPI) ──HTTP/WebSocket──▶ browser
                status/commands 5006, RTP audio 5004
```

## Run

```bash
./run_rxapp.sh            # starts radiod too if it isn't running; open http://127.0.0.1:8090
```

To run it at login and keep it running: see `service/com.rx888.rxapp.plist` (a LaunchAgent).
Only one rxapp runs at a time (a lock on `rxapp_data/rxapp.lock`; a second one waits up to 30 s for the first to
exit, then gives up), and stopping it takes at most ~5 s even with pages connected. Before both, a stopped rxapp
waited for its pages' websockets to close and could live on for hours with every background job still running:
nine copies once drove the receiver at the same time.
Only one program can use the RX-888, so stop rxapp before using SDR++, ka9q-web's radiod session
or the SoapySDDC scripts.

### Region

rxapp started as a San Francisco Bay Area receiver. The frequencies that depend on where you are follow a
**region** setting (`rxapp/region.py`): the three ITU / IARU regions, and the countries whose values differ most
from their region's. `us` is the default. Pick it in
**⚙ Settings** in the top bar (with the *Home* locator), or set `"region": "iaru1"` in `rxapp_data/settings.json`,
or `RXAPP_REGION=iaru1` (wins over both; the panel then shows the region greyed out). It is read when rxapp and
`voice_session.py` start, so restart both after a change: the panel says so until then. `GET /api/region` says
what is in use and what the next start will pick (`next`, `restart`); `POST /api/region {"region", "qth"}` sets
either. A new locator shows on the maps when a page reloads; one that moves the ADS-B area also needs a restart.

| | `us` | `iaru1` |
|---|---|---|
| APRS | 144.390 MHz | 144.800 MHz |
| 2 m / 70 cm (Listen presets; the 2 m band scan) | 144–148 / 420–450 MHz | 144–146 / 430–440 MHz |
| Personal radio (Listen preset) | FRS / GMRS 462–468 MHz | PMR446 446.0–446.2 MHz |
| Weather radio | NOAA 162.400–162.550 (marine window, `wx` scan) | none |
| Airband channel raster | 25 kHz | 8.33 kHz (25 kHz channels are on it too) |
| AM broadcast | 530–1700 kHz, 10 kHz | 531–1602 kHz, 9 kHz |
| FM broadcast | 88.1–107.9 MHz, 200 kHz | 87.5–108.0 MHz, 100 kHz |
| Amateur phone segments (SSB scan, click-to-tune sideband) | US band plan | IARU Region 1 band plan (80 m to 3.8, 40 m 7.053–7.2 MHz) |
| 60 m | the five US channels (SSB list) | 5351.5–5366.5 kHz (WRC-15), searched as a band on the SSB page; WSPR dial 5.3647 MHz |
| SSTV calling | 80 m 3.845, 40 m 7.171 MHz | 80 m 3.735, 40 m 7.165 MHz |
| TV | ATSC 1.0 | not available: DVB-T / DVB-T2 isn't decoded (the TV page says so) |

The other profiles start from one of those two and change what differs:

| Region | Starts from | Differs |
|---|---|---|
| `ca` Canada | `us` | 70 cm 430–450 MHz (Weatheradio Canada is on the NOAA channels; ATSC TV) |
| `iaru2` Americas outside the US and Canada | `us` | FRS, no NOAA, FM 88–108 MHz on 100 kHz, IARU Region 2 phone segments, 60 m WRC-15 band, no ATSC (APRS: 144.390 in most countries; Brazil 145.570, Argentina 144.930) |
| `uk` United Kingdom | `iaru1` | (its own profile, for UK-specific values as they come up) |
| `iaru3` Asia-Pacific | `iaru1` | APRS 144.390, 2 m 144–148 MHz, 25 kHz airband, IARU Region 3 phone segments |
| `au` Australia | `iaru3` | APRS 145.175, UHF CB 476.425–477.400 MHz, 70 cm 420–450, AM 531–1701 kHz, WIA phone segments |
| `nz` New Zealand | `au` | APRS 144.575, PRS (UHF CB), 70 cm 430–440, AM 531–1611 kHz |
| `jp` Japan | `iaru3` | APRS 144.660, FM 76–95 MHz, 2 m 144–146, licence-free radios 421.5–422.3 MHz, the narrow JA phone allocations, no 60 m |
| `cn` China | `iaru3` | APRS 144.640, licence-free radios 409.75–409.99 MHz, 40 m to 7.2 MHz, no 60 m |

Only `us` and `ca` have a TV the TV page can decode (ATSC); 8.33 kHz airband spacing is `iaru1` and `uk`.

Pages get these from `/api/region.js` (sets `window.REGION` before their own scripts run). The maps (APRS,
airband, public safety, maritime, P25 summary) and the ADS-B position reference and adsb.fi circle follow the
receiver's locator (the *Home* field on the FT8 page, settings.json `qth`): each keeps its Bay Area view while
that is within 250 km of the locator, and otherwise opens on the locator. What is specific to the Bay (the airband
page's airports and sectors, the public-safety and P25 systems, the broadcast station list, the Whisper prompts)
isn't regional and stays as it is: elsewhere those pages still find and record what keys up, but their names and
places are the Bay's. 8.33 kHz channels are shown by frequency (118.0083), not by their channel name (118.010).

## What it does

| | |
|---|---|
| **Inputs** | **HF** (direct sampling) or **VHF** (the R828D tuner, 24–1700 MHz), switched from the page. HF **coverage** 0–32 MHz (radiod at 64.8 MS/s) or 0–64 MHz (129.6 MS/s, ~90% of one core); switching restarts radiod and restores the channels. |
| **Listen** | A 2 × 2 grid of spectrum + waterfall panels, each on its own range: presets (0–2 MHz, 2–30 MHz, amateur and broadcast bands, FM, airband, 2 m, VHF-high, marine, NOAA, UHF 400–470, 70 cm, FRS/GMRS) or a custom range. Defaults: 0–2 MHz, 2–30 MHz, airband, UHF 400–470 MHz; the choice is kept in the browser. The receiver sees one input at a time. On HF every HF panel is live, each with its own radiod spectrum channel (2048 bins, 5 fps). On VHF only the tuner's 8.4 MHz window is live (shaded on VHF panels). The rest of each panel keeps the last picture, greyed, and the panel says how old it is ("seen 4 min ago · receiver on VHF"); it catches up whenever the voice session or you move the receiver there. Each panel is half spectrum, half waterfall. Level grid lines every 10 dB, each labelled at the left (the same on every tab's spectrum tile). The spectrum is a persistence display: every live frame leaves a fading trail (half-life about a second), coloured by how often each pixel was hit lately (brief signals blue / purple, the steady floor and carriers orange / yellow), under the live trace coloured by level (blue weak → red strong); last-seen parts stay grey. VHF panels have **Fit 8.4 MHz**: the panel shows just the tuner's window, full width, following the tuner (or, when the receiver is elsewhere, the last window it saw in that range). **Shift + wheel** (or a trackpad pinch) zooms a panel around the pointer, and **Shift + ← / →** (so Shift + a dial that sends arrows) zooms the panel last pointed at around the tuned frequency; ✕ next to the zoom resets it. An HF panel then gets a spectrum channel for just the zoomed range, so detail sharpens (2048 bins over whatever is shown, down to 5 kHz); HF panels can also zoom out to the whole input. VHF panels zoom within their range, down to 100 kHz (the tuner window's bins are 4 kHz). A zoomed panel follows the tuning: when the channel it was showing reaches its edge, the view scrolls just enough to keep it 8 % inside (an HF panel's feed covers a quarter span either side, so scrolling needs no new feed until the view leaves that margin). On VHF, tuning past the tuner window's edge slides the tuner too, keeping the channel 0.4 MHz inside the window, rather than re-centring it; a jump of more than one window (a click elsewhere, a typed frequency) still centres it. Fit panels follow the tuner as soon as it moves. Click a panel to tune; it switches the input or moves the tuner if needed, and pauses the voice session. ←/→ or the wheel step (Option + ←/→: ×10). (`/ws/panels`, `rxapp/panels.py`.) **Gain**: HF −41.5…+34 dB (below −10 dB the attenuator) or Auto; VHF tuner IF gain 0–15. HF modes AM, SAM, USB, LSB, CW, NFM; VHF modes WFM (stereo), NFM, AM. Audio in the browser over a WebSocket, S-meter and SNR. |
| **FM stereo** | WFM channels decode stereo (radiod's 19 kHz pilot decoder, 48 kHz L/R) with a *Stereo* switch on the Radio and Broadcast pages, kept per browser (default on); untick for mono, which is quieter on weak stations. radiod switches a stereo channel between stereo and mono by itself as it finds or loses the pilot, with a payload type per format; rxapp learns each payload type's channel count (timestamp step against payload size) and marks every audio frame (header top bit), so mono stretches play right instead of as garbled half-frames. Recordings of a stereo channel are stereo WAVs (mono stretches written to both channels). A live STEREO / MONO light shows what is playing. After an FM scan the Broadcast page probes the stations heard (one stereo channel on each, a tuner window at a time, ~3 s per window) and marks them **ST** or *mono*; results are kept in `rxapp_data/fm_stereo.json` (`GET/POST /api/broadcast/fm/stereo`). `PATCH /api/channels/{ssrc} {stereo: true}`. |
| **Bandwidth** | A *BW* menu per channel: AM/SAM 3–12 kHz, USB/LSB 1.8–3.6 kHz, CW 100 Hz–1 kHz, NFM 6–20 kHz, WFM 150–220 kHz, plus the mode's preset width (default). The panels shade the real passband. A new mode goes back to its default. `PATCH /api/channels/{ssrc} {filter_hz: [low, high]}` (`[]` = preset). |
| **Channels** | Any number at once (radiod demodulates them all); the Radio page tunes and records one, the other pages make their own. |
| **Scan** | HF: AM broadcast, shortwave broadcast bands, ham bands (peak finding for SSB), CB, WWV propagation check. VHF: FM broadcast, airband, 2 m, NOAA weather; bands wider than the tuner window are scanned in steps (FM: 4 steps, ~25 s), which briefly moves the tuner. HF scans use their own spectrum channel, so the display doesn't move. Run from the Broadcast and SSB pages, or `POST /api/scan/{band}`. The pages use the streaming twins (`…/stream`, NDJSON) and show stations as they are found: band by band, FM window by window (~6 s each), the FM stereo check and the SSB channel check capture by capture. On a 100 kHz FM raster a hit 20 dB or more below a neighbour 100 kHz away is dropped: it's that station's sideband, not a station (the 200 kHz raster's neighbours are clear of them). A phone-band search leaves out the FT8, FT4 and JS8 sub-bands inside it (each dial to 3.2 kHz above), which Region 1's 40 and 60 m and Australia's 40 m phone segments include. |
| **Monitor** (server-side) | Scheduled scans (default: AM every 10 min, WWV every 30 min) and *watches*: a channel recorded automatically whenever its SNR rises above a threshold, optionally transcribed on-device. API: `/api/schedules`, `/api/watches`, `/api/recordings`. |
| **FT8** (server-side) | Every FT8 band at once (160 m–10 m, plus 6 m with 0–64 MHz coverage): one USB channel per dial frequency, cut into 15 s UTC slots and decoded with ft8_lib. Shown on the FT8 / FT4 page (map and per-station timeline). Keeps running across restarts; pauses while VHF is selected. |
| **Airband** (with `voice_session.py`) | Every airband channel in the tuner's 8.4 MHz window recorded and transcribed at once, alternating between the NorCal approach and Bay Area tower windows; a live map page with all Bay Area airports. See [Airband](#airband). |
| **Public safety** (with `voice_session.py`) | CHP's low band (HF input) and VHF-high conventional channels, recorded and transcribed; digital transmissions logged, not decoded; 7-day retention. See [Public safety](#public-safety). |
| **SSTV** (server-side) | Watches the SSTV calling frequencies (3.845 and 7.171 MHz LSB; 14.230, 14.233, 21.340, 28.680 MHz USB) and decodes every picture into a gallery, with the audio kept. |
| **TV** | Over-the-air ATSC 1.0 TV from the VHF tuner: *Find stations*, pick a channel and one of its programs, watch it in the page (GNU Radio's 8VSB receiver, ffmpeg to HLS), *Record* to MP4, with the channel's spectrum and waterfall. Holds the tuner and pauses the voice session while on; another tab tuning stops it. See [Broadcast TV](#broadcast-tv). |
| **History** | Occupancy per channel, detections over time, receiver health (IF power, RF gain, spectrum rate, ADC overloads), event log: `/api/occupancy/{band}`, `/api/timeline/{band}`, `/api/health/history`, `/api/events`. |
| **SSB voice** | Known HF voice channels (amateur nets and calling frequencies, Pacific aviation and VOLMET, USAF HFGCS, Coast Guard) with a voice-band signal check, and conversations found anywhere in the amateur phone bands. See [SSB voice](#ssb-voice). |
| **Recovery** | A supervisor restarts radiod when it stops answering (USB unplug, crash) and re-creates every channel with the same SSRC; open pages reconnect and re-create their channel. |

Every tab other than Listen has a **spectrum tile** in its top right corner (`web/minispec.js`), always on that tab's own range: airband 118–137 MHz, the voice windows a tab uses (UHF voice: both its windows side by side), the decoded bands for FT8 / FT4 / WSPR / CW / SSTV, a survey's whole sweep (UHF 200–1000, L-band 1000–1700 MHz), SSB's section (Amateur 160–10 m) when nothing plays. It never shows what the receiver happens to be on instead: parts the receiver isn't on keep their last picture, greyed, with its age. Public safety's two windows are on different inputs (low band on HF, VHF-high on the tuner), so its tile shows the one the receiver is on, else low band.

## How VHF works with radiod

radiod's RX-888 driver has no working VHF support ("VHF tuner does not work yet"), but it doesn't need
it: radiod keeps sampling the ADC as on HF, and rxapp flips the RX-888's antenna switch to the tuner and
programs the R828D over USB control transfers (`rxapp/vhf.py`, using ka9q-radio's
`rx888_vhf_demo/rx888_vhf.py`). The tuner mixes the wanted signal to a 4.57 MHz IF with its LO above the
signal, so the IF spectrum is inverted:

    radiod frequency = 4.57 MHz − (RF − tuner centre)       (USB/LSB swap)

The R828D's PLL can drift out of lock while it sits on one frequency (this one does when it runs hot). On VHF
the supervisor reads the lock bit every check and, if it has gone, sets the PLL again; `/api/health` counts
these as `vhf.relocks`.

Channels keep their real frequency and band; rxapp maps them, flips and relabels the spectrum, and moves
the tuner when you tune outside its ±4.2 MHz window (channels outside the window pause until it returns).
The tuner's LNA runs at a fixed gain code (`"vhf_lna"` in `rxapp_data/settings.json`, 0 by default) and its
mixer on its own AGC, with the IF VGA at 6 (adjustable, "Tuner gain"); radiod's RF AGC then holds the ADC at
about −20 dBFS.

**The LNA: fixed code 0, or `"auto"` at a quiet site.** The R828D's two AGC bits are opposite ways round: the
LNA's (reg 0x05 bit 4) is 1 = fixed at the code, 0 = the chip's AGC; the mixer's (0x07 bit 4) is 1 = AGC.
ka9q-radio's `rx888_vhf.py` has the LNA's backwards, so until Dec 2026 rxapp's "LNA AGC" was really the LNA
fixed at code 0, its lowest gain, as a tester found (issue #1); `rxapp/vhf.py` now writes the bit
itself and `ka9q/ka9q-radio-macos.patch` fixes the driver. Measured on FM stations, the level follows the code
with the bit set (−70 / −47 / −28 dB at 0 / 8 / 15) and holds at −29 dB with the AGC, so the AGC runs the LNA
~40 dB hotter than code 0. That suits a quiet site (the tester's: airband 46 transmissions in 30 min
instead of 2, APRS 67 packets instead of 10). In the Bay it floods the ADC, overloads in 15 s:

| window | fixed code 0 (the default) | the chip's LNA AGC |
|---|---:|---:|
| FM, 100 MHz | 0 | 36.6 million |
| airband, 120.6 MHz | 0 | 0 |
| P25, 773.45 MHz | 74 thousand | 13.1 million |

So the default stays code 0 (unchanged); pick **LNA: Auto** (or a code 1–15) on the Radio page where signals are
weaker, and watch `ad_over` in `/api/health`. The control applies at once while the tuner is on (on HF, at the
next switch to VHF) and is saved (`"vhf_lna"` in `settings.json`; `POST /api/vhf/lna {"lna": "auto" | 0-15}`).
`POST /api/vhf/tuner_gain {"lna": null}` tries the AGC without saving it. Expect a burst of ADC overloads for a second or two right
after switching to VHF while radiod's AGC settles. Channels that stop producing audio for 5 s (seen once,
right after a switch) are re-created automatically, except one whose SNR squelch is shut (an FM channel where
nothing is on the air sends no audio; re-creating it every 6 s, as happened for 12 hours, changes nothing).

Channels of the input not in use are *parked* (kept by rxapp, absent from radiod); HF watches and HF scan
schedules pause while VHF is selected, and the other way round.

## HF gain

Manual gain goes to radiod as RF gain (AD8370) plus attenuation (PE4312). radiod's own RF AGC turns
off for good after the first manual command, so **Auto** is rxapp's AGC (`rxapp/hfgain.py`), holding the
ADC between −26 and −15 dBFS like radiod's. The same amplifier sits in the VHF tuner's IF path, so on VHF
the gain is always automatic and a manual HF value comes back when you return to HF.

## FT8

Needs ft8_lib's decoder, built into `tools/ft8_lib` (not committed):

```bash
git clone --depth 1 https://github.com/kgoba/ft8_lib.git tools/ft8_lib
make -C tools/ft8_lib decode_ft8 CFLAGS="-O3 -DHAVE_STPCPY -I. -include stdio.h"   # stdio.h: current macOS SDKs
```

Slot timing comes from RTP timestamps, anchored to the wall clock by the least-delayed packet, and
corrected for radiod's ~0.3 s filter delay; measured decode `dt` is centred on 0 like WSJT-X. The host
clock must be right (macOS keeps it NTP-synced). `score` is ft8_lib's rough SNR estimate, not WSJT-X's.
Decodes are in the `ft8` table of `rxapp_data/rxapp.sqlite`; the audio isn't kept.

**Listen** (FT8, FT4 and WSPR pages, `web/hflisten.js`): pick a band and press Listen to hear its dial
frequency in USB, the same 3 kHz the decoder gets (FT8's warbling tones every 15 s, WSPR's faint steady tones
near 1500 Hz); the selected message's *listen to 40m* link does the same for its band. Changing the band while
listening retunes. It plays alongside the monitors (a separate `listen` channel) and, on the HF input, leaves
the receiver to whichever page holds it; on VHF it takes the receiver to HF, like the SSB and CW pages. The
spectrum tile marks the passband being heard. CW has its own Listen (click a signal).

**Band waterfall** (FT8 / FT4 page; `web/bandfall.js`, shared with the WSPR page): one band's 3 kHz as the decoder hears it, like WSJT-X's
waterfall, for the last 75 s (374 px tall). The monitors hear every band all the time the receiver is on HF, so
rxapp makes the rows itself (`rxapp/bandfall.py`, once a second from each band's monitor audio: 2048 samples, 5.9 Hz
bins, a row every 0.17 s, kept 90 s; WSPR: 8192 samples, 1380–1620 Hz, kept 10 min) and the page fetches them
(`GET /api/ft8|ft4|wspr/waterfall?band=&since=`, rows as bytes, half a dB a step): picking a band shows its recent
past at once, with no Start and no channel of its own. The rows are stamped on the decoder's air-time clock, so
stripes sit on their traces; while the receiver is off HF the rows stop and the gap shows. Listen sits in the
waterfall's controls and plays the waterfall's band (its own band picker is hidden there; the band buttons pick it). Each decode is written on its trace, at its
audio offset, at the top of its slot, coloured by where the QSO is; slot boundaries are dashed. Beside it, the
band's decodes of the last three slots by frequency (WSJT-X's Band Activity); clicking one, or a label, selects
the message. It only runs while the receiver is on HF. Each decode is also outlined as a stripe over its trace
(its tones' width, 50 Hz for FT8 and 83 Hz for FT4, and length, from 0.5 s into the slot plus its `dt`); hover
one to read it, click it to select it.

The waterfall's band is a row of one-hot buttons, one per band decoded, each with its colour and its message
count in the window (they replaced the side panel's Bands list; the side panel keeps the 5 farthest stations).

**Everything on one band, one station.** On the FT8 / FT4 page the band filter (map, timeline and lists), the
waterfall's band and Listen's band move together: changing any one changes the other two, and the map then
shows that band's stations only. The filter's *all* leaves the other two where they are. Selecting a station,
on the map, the timeline, the farthest list or the waterfall, moves the waterfall and Listen to its band and
highlights it everywhere: its dot on the map, its lane, and on the waterfall every one of its transmissions as a
white stripe, with a faint column at its frequency and its lines in the decode list. Clicking a link on the map (who
is calling whom) selects that message and highlights both its stations on the waterfall: the sender white, the
station it's sent to amber.

**FT8 Skywatch** (`/ft8.html`, linked from the FT8 tab) shows the decodes like the
[airband page](https://minyaozhu.github.io/malahit-airband-monitor/): a world map (stations at their grid
centre, coloured by band; hollow when placed only by callsign prefix; lines from each station to the one
it's calling; rings for CQ) and a timeline with one lane per station, dots coloured by message phase
(CQ → answer + grid → report → roger + report → RR73/73). Scrub or Play to replay a window of 15 min to
24 h; at the end of the slider it follows live. Click a dot or station to read the message in plain
English, with distance from your locator ("Home", default CM87; `POST /api/ft8/qth`). The map libraries
(d3, topojson, world-atlas) load from jsDelivr, so the page needs internet.

API: `GET/POST /api/ft8` (status / `{on, bands}`), `GET /api/ft8/decodes?after_id=`,
`GET /api/ft8/conversations?hours=`, `GET /api/ft8/stats?hours=`.

## FT4

The FT8 monitor also runs as an FT4 monitor (`Ft8(..., proto=FT4)`): 7.5 s slots on the FT4 dial frequencies
(3.575, 7.0475, 10.140, 14.080, 18.104, 21.140, 24.919, 28.180, 50.318 MHz), `decode_ft8 -ft4`, table `ft4`, API
`/api/ft4/...` (the same endpoints as FT8). Each slot is decoded twice, the second time with its first 0.4 s cut
(the Malahit toolkit found ft8_lib's FT4 decoder missing signals that start later than ~0.5 s into the file);
the results are merged. Tested end to end with a signal from ft8_lib's `gen_ft8 -ft4`. FT4 is shown
on the FT8 / FT4 page (`ft8.html?proto=ft4`, the page's FT8 / FT4 switch); each mode has a Start/Stop for its monitor.

## SSTV

Each SSTV channel's last 20 s of audio is checked every 5 s (`analyse` / `looks_like_sstv`): a capture
starts when at least 0.48 of the 300–3000 Hz energy is in SSTV's 1500–2300 Hz picture band, at most 0.25
is at 300–1100 Hz where speech lives, and there's some 1200 Hz line sync at a mode's line period
(≥ 0.10). Band noise sits near 0.33 / 0.33. Synthetic SSTV down to −3 dB SNR passes in every common mode.
The earlier rule (sync ≥ 0.25 and 1100–2350 Hz energy ≥ 0.45) fired again and again on an 80 m voice
net, whose syllable gaps look like line sync. A capture includes the 40 s before the trigger (so the
VIS header that names the mode is in it) and ends 20 s after SSTV stops (or at 6 min). It is
band-limited to 1050–2350 Hz and goes to the [`sstv`](https://pypi.org/project/sstv/) decoder (a Rust
crate: Martin, Scottie, Robot, PD, Pasokon, Wrasse modes). The band-limiting moves that decoder's
limit on synthetic HF noise from about 20 dB SNR to 12–15 dB; below that it returns nothing, even
with a clean VIS header. When the package finds nothing, `rxapp/sstvdec.py` decodes it the way slowrx and MMSSTV do: no VIS
header needed, so a picture already under way still decodes. It finds the mode and the exact line period from the autocorrelation
of a 1200 Hz sync likelihood (the shortest period wins, since Robot 72 = 2 × Robot 36 and Scottie DX = 7 ×
Robot 36). Each line's sync is measured, and a robust straight-line fit through them places every line,
so a noisy or missing pulse doesn't move its line. The picture is the densest cluster of lines whose
sync lands on the fit. Each pixel is the mean instantaneous frequency over its time; Robot and PD use
full-swing YCbCr. The timing tables (Martin M1/M2, Scottie S1/S2/DX, Robot 36/72, PD50–PD290) were
checked against the package's encoder: every component lands within 0.4 ms. On synthetic HF noise
(300–2700 Hz) it gets the mode and the whole picture down to 0 dB SNR, recognizable even at −3 dB; the
package gives up below 12–15 dB. Noise alone and the saved 80 m voice-net captures give no picture
(fold contrast at most 3.0 against a 4.0 gate). A 5-minute PD290 capture decodes in 0.3 s. Pictures go to
`rxapp_data/sstv/` and the `sstv` table. The last 10 captures with no picture are kept in
`rxapp_data/sstv/failed/` to see why. Each channel's first 30 s are ignored because its AGC settling looks
like sync, and that restarts whenever the channel is re-created: switching the input to VHF parks the
channels and switching back re-creates them.

API: `GET/POST /api/sstv` (status / `{on}`), `GET /api/sstv/pictures`, `GET /api/sstv/pictures/{id}.png|.wav`,
`DELETE /api/sstv/pictures/{id}`.

## The web app

http://127.0.0.1:8090 is a tab bar with one page per feature: **RX-888 Radio** (`radio.html`: tuning, waterfall, listen,
record), **Broadcast** (`broadcast.html`: AM / SW / FM), **SSB** (`ssb.html`), **HF Weak Signal** (FT8, FT4, WSPR and CW: one tab with a four-way
switch: `ft8.html?proto=ft8`, `ft8.html?proto=ft4`, `wspr.html`, `cw.html`; old `#ft8`, `#ft4`, `#wspr` and `#cw`
links land on the right one), **Airband**
(`airband.html`), **Public safety** (a two-way switch: `safety.html` for CHP low band and VHF-high, `marine.html` for maritime: AIS
ships, marine radio, NOAA weather; old `#marine` links land on it), **APRS**
(`aprs.html`), **Survey** (what's on the air across the VHF/UHF tuner: one tab with a two-way switch,
`uhf.html` for 200–1000 MHz and `lband.html` for 1.0–1.7 GHz; old `#uhf` and `#lband` links land on the right
one), **TV** (`tv.html`) and **SSTV** (`sstv.html`: the monitor's frequencies with a
live detector meter and Listen, a *Receiving now* window where a picture builds up line by line while it's
being received (the capture is decoded every 5 s), and the picture gallery with a full-size viewer). A page is loaded the first time its tab is opened and then
kept, so audio playing in one tab keeps playing in another; the address names the tab (`/#airband`). The bar
shows radiod's health.

**Sharing the receiver.** A page that needs the receiver only takes it over when the receiver can't hear what
you picked: Broadcast and SSB play on whatever the receiver already hears (an FM station inside the
current tuner window, AM / shortwave / SSB while it is on HF) and leave the hold of whichever page has it
(Airband, FT8 …) alone; only if the voice session is rotating do they hold it in place. The Radio tab tunes freely
inside the current input and window, and pauses the voice session when it switches input or tunes past the window.
**One page plays audio at a time**: starting to listen on any page stops the audio on every other rxapp page
(`web/audiofocus.js`, a BroadcastChannel shared by the tab frames and other browser tabs).

**Switch receiver here.** Each page has a button that holds the voice session on that page's windows until
released: Airband → approach and towers; Public safety → low band and VHF-high; FT8 / FT4 / WSPR, SSB and SSTV → the HF window (FT8 and
SSTV then run all the time); Radio → *pause* the session altogether, for manual tuning. It switches at once
rather than waiting for a quiet moment. (`GET/POST /api/voice/focus {focus: air|safety|hf|pause|null}`, kept in
`rxapp_data/voice_control.json`, which the session reads every second.)

## Voice sessions (airband and public safety)

`voice_session.py` runs next to rxapp and rotates through *windows*: pieces of spectrum the RX-888 sees at
once, an 8.4 MHz slice through the VHF tuner or the same slice of the HF input (direct sampling). The RX-888's
input switch means HF and VHF are never heard at the same time, so each window gets its share:

```bash
.venv/bin/python voice_session.py --dwell 300 --service-dwell air=60 \
    --windows lowband:hf:42.6:safety,vhfhigh:vhf:155.0:safety,approach:vhf:135.7,towers:vhf:120.6 \
    --preload 42.5,42.28,44.94,41.1,152.8775,154.0025,158.4375,135.65,133.95,134.5,120.5,118.3,124.0,118.6
```

`--dwell` is the seconds on each window before moving on; `--service-dwell SERVICE=SECONDS,...` overrides it
for one kind of window (here the airband windows switch every minute, public safety every 5 minutes).
If rxapp refuses or fails a switch (another page moving the tuner, rxapp restarting), the session stays on
the window it was on and tries again 5 s later.
Window syntax `name:band:centre_MHz[:service]`; service `air` (AM, 25 kHz grid) or `safety` (FM, 2.5 kHz grid).
While the low-band window is on, the FT8 and SSTV monitors (HF) run too. Output goes to
`rxapp_data/airband/<stamp>/` and `rxapp_data/safety/<stamp>/`.
A restart of `voice_session.py` starts a new session; an open Airband, Public safety, APRS, Maritime or P25
page moves to it by itself (its live audio follows), unless an older session was picked in its list to read.

## Public safety

**Band switch.** *Low band* / *VHF-high* / *Both* under the header holds the voice session on one public-safety
window, or on both in turn (5 minutes each: the RX-888 hears one input at a time). Underneath it is the voice
focus `window:<name>` (`POST /api/voice/focus {"focus": "window:lowband"}`), which holds the session on any one
of the windows it was started with; *Both* is the `safety` focus, the same as *Switch receiver here*.

*Follow activity* on this page is tuned for FM dispatch. It follows channels that **carry speech**: each channel's
share of recent transmissions with words, from the page's own transcripts, counting neighbours within 12.5 kHz (a
wide data signal shows up on several grid points). The low band has strong channels that key up all day with
data, tones or carrier and no words (41.1 MHz here, ~85 % wordless): picking the strongest keyed signal kept
landing on them. A channel needs a third of its recent transmissions with words to be followed (new channels
earn their place after a couple of transmissions), the most talkative goes first, a key-up within 5 kHz of the
channel playing counts as that channel, and a channel that usually has words (≥ 0.7) cuts in on one that rarely
does (< 0.5). It stays on the channel playing for 4 s after it goes quiet, so a unit's reply comes through, and
moves only to a channel keyed for 0.8 s. Maritime has the 3 s hang and 0.8 s minimum. (Airband keeps its quicker 0.8 s hand-off.)
By the time it moves, the first 1–2 s of the transmission has gone (the 0.8 s wait plus the status reaching the
page), which cut off short calls: so it asks for the audio from the key-up (`/ws/audio/{ssrc}?since=`, from the
session's `keyed_t0` minus 0.4 s). rxapp keeps every channel's last 6 s of RTP packets (`rtp.RtpHub.recent`,
at most 400 per channel) and sends those first, then the live audio; the page plays it that far behind real time
and catches up when the channel goes quiet.

The other half of "the voice is often muted": radiod's FM squelch opens at 8 dB SNR over the 12.5 kHz channel,
while the session counts a key-up at +12 dB in one spectrum bin, only ~5–7 dB over the channel. About half the
low-band key-ups came with no audio at all (live, and in the recordings) and the rest 0.2–0.6 s late. The
session's FM channels (safety, UHF, marine, APRS) now ask for a 3 / 1 dB squelch (`POST /api/channels`
`squelch_db: [open, close]`, applied by rxapp whenever it opens the channel, e.g. after a tuner move): in a
150 s test every key-up had audio, starting ~0.4 s before the key-up was seen.

- **What's in reach.** Most Bay Area city police use trunked digital systems on UHF/700/800 MHz, many
  encrypted, and the antenna is weak there anyway. In the clear and in reach: **CHP's low band** (39–46 MHz,
  analog FM; 42.500 MHz is CHP San Jose dispatch "Ruby", 42.280 its mobiles) on the HF input, and
  **VHF-high** conventional channels (150.8–162 MHz: sheriffs, fire, parks, college police) through the tuner.
- **Finding transmissions on FM.** 12.5 kHz channels on a 2.5 kHz raster (~3,300 grid points per window), so:
  a carrier must hold for 3 spectrum frames (single-frame noise peaks opened dozens of channels a minute
  without this); neighbouring grid points that tie on one peak resolve to one; a carrier within 25 kHz of one
  10 dB stronger is its sideband; and a carrier within 6 kHz of a known channel is that channel.
- **Digital** (P25/DMR/NXDN) transmissions are recognised by a steady level and a flat spectrum (averaged
  over 40 ms segments, so a DMR repeater's 30 ms slot pattern doesn't read as tonal), logged as digital and not
  transcribed. Nothing is decoded. Most of the strongest VHF-high signals here are DMR repeaters (150.8975,
  151.67, 151.9775, 153.47 MHz): an FM receiver plays them as a steady buzz. The check isn't made on the low
  band, which is analog and whose weak, hissy speech can look as steady and flat.
- **Transcription** as for airband, with a police/CHP vocabulary hint (10-codes, 11-codes, highways).
- **Incidents** (`rxapp/incidents.py`, `GET /api/safety/incidents`). Transmissions are grouped into incidents,
  each with a type, a place, the units on it, a state and a timeline:
  - *Type* from the radio codes and words: CHP 11-codes (11-79…11-83 collisions by severity, 11-25 hazard,
    11-26 disabled), vehicle and penal code sections (23152 DUI, 23103 reckless, 23109 speed contest, 20001/20002
    hit and run, 211, 245, 459, 10851, 5150…) and words ("mattress", "swerving", "all-around fire"). The most
    serious type seen names the incident. Only the plain transcript is read for this: the reading with the
    police vocabulary hint invents calls ("Oh." → "BOLO, ambulance, fire.").
  - *Place*: "southbound 880 just north of Brokaw" is placed where Brokaw Road meets I-880, from a table of every
    named street meeting each Bay Area highway (`rxapp/junctions.py`, `rxapp/data/junctions.json`, 6,900
    junctions built from OpenStreetMap). The lookup forgives transcription: a highway number that doesn't meet that
    street is corrected ("80" → 880, "North 911" → 101, "Northbound Navy" → 880), street names match loosely
    ("Doherty" → Dougherty Road, "Auto Mall" → Auto Mall Parkway, "Brokaw" → East Brokaw Road), "south of the 101"
    finds the interchange, and a few highways are known by their street name (CA 262 = Mission Boulevard). A
    circle shows how sure the place is (about 0.4 km for "at", 1 km for "north of", more for a loose match).
    Failing that, a town named in the call (town centre, 3 km). House numbers are never used.
  - *Grouping*: a transmission joins an open incident on the same dispatch system within 2 km of it, or the
    incident of the unit it starts with ("12-3-45, I'm 97"); a highway number that could be 280 or 880 is read
    near that unit's incident. A unit sent somewhere new starts a new incident.
  - *State and timeline*: en route, on scene (97), tow (11-85), ambulance, clear (98), cancelled (10-22); an
    incident closes when a unit clears it, when it is cancelled, or after 90 minutes without a mention.
  - *Privacy*: the incident view takes out plates (also spelled phonetically), phone numbers, addresses and names
    after words like "booked" or "Officer", and does not show a records check's reply at all (name, date of birth,
    licence, probation). It is rule-based, so a stray surname can still get through; everything stays local.
  - Measured on a week of recordings (425 transcribed calls): 90 typed, 52 placed at a highway junction (about
    48 of them right), 82 placed in all.
- **Map.** Incidents as dots coloured by type, with the confidence circle, a track when the place moves, and a
  label while open; closed ones fade. Click one (or pick it from the Incidents list) for its timeline: every
  transmission with its unit, status, type and place, and a play button.
- **The page** (`safety.html`): live transcript with radio codes explained on hover (common meanings; agencies
  differ), filters by channel and text, a play button on every line (and *play on* to carry on through the
  next transmissions), Listen with Follow activity (which skips channels without speech, so it stays quiet rather than play a
  digital channel's buzz), a per-channel timeline (voice / digital / no speech), the
  incidents, and the codes heard. It says when the receiver is away on another window.
- **Retention: 7 days.** The session deletes public-safety recordings and transcript lines older than 7 days
  every hour. They stay in `rxapp_data/` (not in git).
- Listening to unencrypted public-safety radio is generally legal in the US; publishing or acting on what you
  hear is restricted. Keep it on this machine.

API: `GET /api/safety?session=`, `GET /api/safety/transmissions?session=&after=`, `GET /api/safety/incidents?session=`,
`GET /api/safety/clip/{session}/{wav}`.

A session runs for days (31,000 transmissions, 9.8 MB of `transmissions.jsonl` after three), and the pages poll
every second, so rxapp keeps it light on its event loop, which also reads every channel's audio:
`rxapp/sessions.py` reads each session file once and then only the lines appended, and the incidents (seconds of
pure Python for a long session) are built in a worker process of their own, at most every 15 s while the session
grows. Built in a thread, they held the interpreter lock long enough for the audio socket to overflow: 2–3 s holes
on every band, every few seconds, while the Public Safety page was open (FT8 slots skipped, gaps in the waterfall).

The junction table is rebuilt from an OpenStreetMap extract (a minute, no server involved):
`curl -LO https://download.geofabrik.de/north-america/us/california/norcal-latest.osm.pbf` (655 MB; keep it in
`rxapp_data/osm/`), `pip install osmium`, then `python -m rxapp.junctions --pbf rxapp_data/osm/norcal-latest.osm.pbf`.

## Controller (keys, macro pads, the Ulanzi Dial)

The **🎛 Controller** button in the tab bar maps keys to radio actions that work from every tab: tune up/down
(one step or ten), step size, volume, listen/stop, mode, span, centre, next/previous channel, add channel,
HF/VHF, scan, record, and switching tabs. A small display at the bottom of the window shows the result
(e.g. *88.600 MHz WFM*). Click **Assign** next to an action, then press a key, a dial button or turn the knob:
whatever it sends is recorded. Bindings are kept in `rxapp_data/controller.json` (`GET/PUT /api/controller`).

Defaults: → / ← tune (Option: ×10; Shift: zoom the panel; Control: tuning step; Command: bandwidth), `]` / `[` tune (Shift: ×10), `.` / `,` step (`/` cycles), `=` / `-` volume, `L` listen, `M` mode (Shift: back),
`Z` zoom (Shift: out), `C` centre, `N` channel (Shift: back), `B` HF/VHF, `S` scan, Page Up/Down tabs.

**Ulanzi Dial** (D100H): its knob sends the Mac's volume keys, which web pages never see, and macOS's own
per-device remapping (`hidutil` UserKeyMapping) does not apply to it. With
[Karabiner-Elements](https://karabiner-elements.pqrs.org), the rule in `karabiner/ulanzi-dial.json` (copy it to
`~/.config/karabiner/assets/complex_modifications/`, then Complex Modifications > Add predefined rule > Enable)
turns the knob into ← / → (tune) and its press into `/` (next tuning step), for that device only. Its buttons
send Cmd+C/V/Z/Y and media keys. Keys reach rxapp only while its browser window is in front. Ulanzi Studio sends the dial's keys without modifier flags, so rxapp remembers Shift / Control / Option / Command held on the Mac's keyboard and applies them to the dial (Shift + dial zoom, Control + dial step, Command + dial bandwidth).

## SSB voice

`ssb.html` (tab *SSB*), styled like the broadcast page. Four sections:
- **Amateur:** QRP and SSB calling frequencies, the US 60 m channels, the Maritime Mobile Service and Hurricane Watch
  nets. A scan also searches the 160–10 m phone segments for conversations ("activity"), placing the dial about 600 Hz
  from the speech-energy peak.
- **Aviation:** San Francisco Radio's Pacific families (CEP, NP) and Honolulu VOLMET.
- **Military:** USAF HFGCS.
- **Marine:** Coast Guard distress and safety channels, and NMC Point Reyes weather.

*Scan* measures each listed channel's voice band (300–2700 Hz above the dial for USB, below for LSB) against the
local noise floor, one spectrum capture per ~430 kHz of channels, all captured at once (`POST /api/ssb/check {group}`; the list is
`GET /api/ssb/channels`, from `rxapp/ssb.py`). *Listen* opens the page's own USB/LSB channel. While listening,
±100 / ±500 Hz buttons nudge the tuning and a button flips the sideband. Like AM and shortwave, it holds the HF input.

## Broadcast (AM / SW / FM)

`broadcast.html` (tab *Broadcast*): Bay Area AM and FM stations (`rxapp/broadcast.py`, from Wikipedia's list
of Bay Area stations) and shortwave broadcasters scheduled this hour in the 120 m-13 m bands, from the EiBi
schedule (eibispace.de; downloaded for the current season, A = summer, B = winter, into `rxapp_data/eibi/`).
*Scan* runs the band scanner (the shortwave bands all at once, `POST /api/scans/stream`) and adds a signal column (stations heard but not listed show as unlisted /
unscheduled); *Listen* creates the page's own channel (AM, or WFM on the VHF tuner) and plays it. AM and
shortwave hold the receiver on the HF input, FM pauses the voice session and moves the tuner; *Resume rotation*
gives the receiver back. API: `/api/broadcast/stations`, `/api/broadcast/sw/now?band=`, and the scanner's
`/api/scan/{am|fm|49m|...}`.

## WSPR

`rxapp/wspr.py`: one USB channel per WSPR dial frequency (1.8366, 3.5686, 5.2872, 7.0386, 10.1387, 14.0956,
18.1046, 21.0946, 24.9246, 28.1246, 50.293 MHz), cut into 2-minute slots on even UTC minutes (the FT8
monitor's RTP timing, with a 150 s buffer), each decoded with WSJT-X's `wsprd`. Spots go to the `wspr` table
with the distance from this station's locator. `/api/wspr` (status, `{on}`), `/api/wspr/spots`, and
`/api/propagation?minutes=30`: per band, WSPR spots and FT8/FT4 decodes, stations and the farthest one heard,
i.e. which bands are open. Page `wspr.html`: the FT8 page's world map (`web/worldmap.js`: d3, Natural Earth, no
tiles) with great-circle lines from home to each beacon (coloured by band, width by SNR) and the latest
spots (`/api/propagation` is no longer shown on it). The page has the same **band waterfall** as the FT8 page (`web/bandfall.js`), set for WSPR: 1380–1620 Hz
of the dial's USB audio, 8192-sample rows (1.46 Hz bins, one WSPR tone apart, a row every 0.68 s), the last 10
minutes; each spot a stripe 6 Hz wide centred on wsprd's frequency, 110.6 s long from 1 s into its even minute,
labelled with its message; the last five slots' spots listed beside it. Band and station are kept in step as on
the FT8 page: the band filter, the waterfall's one-hot band buttons (with each band's spot count in the *Last*
window) and Listen move together, and selecting a beacon (its dot, its line from home, which is now clickable, its
row in the spots table, or its stripe) moves the waterfall and Listen to its band and highlights it on all of
them. Runs while the HF input is selected. Tested end to end with a
beacon synthesised from `wsprsim`'s symbols, decoded at about -15 dB SNR.

Build wsprd (C only; its optional Fortran OSD decoder, used only with `-o`, is replaced by a stub):

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/WSJTX/wsjtx.git tools/wsjtx
git -C tools/wsjtx sparse-checkout set lib/wsprd
cd tools/wsjtx/lib/wsprd
printf 'void osdwspr_(float s[], unsigned char a[], int *d, unsigned char c[], int *h, float *m){*h=999;*m=999;}\n' > osd_stub.c
clang -O3 -ffast-math -o wsprd wsprd.c wsprsim_utils.c wsprd_utils.c tab.c fano.c jelinek.c nhash.c metric_tables.c osd_stub.c \
      -I/opt/homebrew/include -L/opt/homebrew/lib -lfftw3f -lm
clang -O3 -o wsprsim wsprsim.c wsprsim_utils.c wsprd_utils.c tab.c fano.c nhash.c -lm      # test signals
```

## CW skimmer

`rxapp/cw.py`: every Morse signal in the bottom 24 kHz of each band at once (160 m 1.817, 80 m 3.515, 40 m 7.010,
30 m 10.103, 20 m 14.010, 17 m 18.070, 15 m 21.010, 12 m 24.890, 10 m 28.010, 6 m 50.080 MHz and up). No external
decoder: one USB channel per band at 48 kHz output (`Radio.create(..., rate=48000)`, filter 0.2-23.8 kHz), a
short-time FFT (1024 points: 47 Hz bins, a frame every 5.3 ms), each frame divided by its own median so radiod's
AGC and the noise floor cancel out. A bin keyed often enough, and the peak of its neighbours, gets a `Tone` (the
last 4 s of spectra are replayed into it, so the first characters aren't lost). A `Tone` slices its bin's level
into key-down / key-up runs (threshold half-way between its tracked mark and space levels, 2-frame debounce,
key-downs shorter than half a dot merged back into the gap), learns the sender's dot length from the runs
(two-means on log durations: dots and inner gaps against dashes and letter gaps) and decodes. Noise is kept out
by `Tone.plausible`: SNR at least 6 dB, under 50 WPM, and text that isn't mostly E T I A M N. A key-down that
never lifts for 8 s is a carrier and is dropped.

Spots: a call after CQ (and contest / activity words: SS, WW, TEST, POTA...), DE or TEST, decoded at least twice
(one decode is too often a bust, AL4A heard as AL4E); the same call on a band is spotted again after 10 min.
Table `cw_spots`; a signal's whole text goes to `cw_text` when it has been quiet 15 s. `GET/POST /api/cw`
(`{on, bands}`; persisted in settings.json `cw_bands`), `/api/cw/live` (signals now: frequency, WPM, SNR, text),
`/api/cw/spots`, `/api/cw/text`; `/api/propagation` counts CW spots too. Page `cw.html`, laid out like the FT8 page: a world map
of the stations spotted in the window (`worldmap.js`; placed by call prefix, so drawn hollow like FT8 stations
without a grid: country, or call area in the US, Canada, Australia and Russia; lines from home for the last 10 min,
rings on stations on the air now), the selected station (country, ~distance, speed, its live text), the farthest
stations, spots; below, the signals by band with their text as it arrives and the log. Click a spot or a signal to
listen (a `cwu` channel: 400 Hz filter, heard as a 500 Hz tone).

Tested on synthetic bands (`tests/test_rxapp.py`: four stations 8-43 WPM, two of them 150 Hz apart, noise and a
carrier) and on the air during the November 2026 Sweepstakes: strong stations decode cleanly ("AJ6V 370 B AJ6V
59 SCV"); weak or crowded ones come out partly garbled, as with any skimmer.

## APRS

A VHF window (`aprs:vhf:146.0:aprs`) in the rotation: while it's on, the session takes radiod's FM audio on
144.390 MHz, resamples it to 22,050 Hz and pipes it into multimon-ng (`-a AFSK1200 -A`); each TNC2 line is
parsed with [aprslib](https://pypi.org/project/aprslib/) (positions, compressed, Mic-E, objects, weather) and
tracked per station (`rxapp/aprs.py`): `rxapp_data/aprs/<stamp>/packets.jsonl` and `stations.json`.
`/api/aprs`, `/api/aprs/stations`, `/api/aprs/packets`. Page `aprs.html`: stations on the Bay map by type
(car, house, weather station, digipeater...), tracks, station list, raw packets. Tested with AX.25 frames
generated as Bell 202 audio (`tests/afsk.py`). With the current antenna 144.390 MHz stayed below the noise
in a 2-minute check, so nothing was decoded on the air yet.

Build multimon-ng: `git clone --depth 1 https://github.com/EliasOenal/multimon-ng.git tools/multimon-ng &&
cmake -S tools/multimon-ng -B tools/multimon-ng/build && cmake --build tools/multimon-ng/build -j`

## P25 (700 MHz trunked)

A VHF window held on demand (`p25:vhf:773.45:p25:hold`; the page's "Switch receiver here"). The 700 MHz system
heard here (WACN BEE00, SYSID 5E4, NAC 5E1, site 1) is Motorola simulcast: control channel 772.30625 MHz,
voice on Phase 2 TDMA channels (identifier 3: 762.00625 MHz + 12.5 kHz steps, two slots per carrier),
seen at 772.606, 772.906, 773.181, 774.406 and 774.681 MHz. With the tuner at 773.45 MHz all of these are in
its window (the bridge accepts retunes within ±1.95 MHz of the centre). `rxapp/p25.py` (P25Receiver) opens a radiod IQ channel, demodulates it itself (`CqpskDemod`: matched filter and the phase change per symbol; radiod's FM discriminator gave 16% error-free voice frames on this simulcast system, this gives 94%; dsd-fme then runs with `-mc`). Previously it opened a radiod `nfm` channel (flat FM discriminator, 48 kHz) and
serves it on TCP 127.0.0.1:17355 to [dsd-fme](https://github.com/lwvmobile/dsd-fme) (`-i tcp -ft -mq -T`),
whose rigctl client (127.0.0.1:14532) asks for voice channels: each `F <Hz>` retunes that radiod channel. On
the air, `-mq` (CQPSK, for simulcast) cut frame errors from about 40% (C4FM, `-mc`) to under 10%.
dsd-fme records each unencrypted call (`-P`, `calls/`) and its console is parsed (`Trunk`): system,
channel plan (identifier updates), and every grant (talkgroup, radio, voice channel, encrypted or not),
in `rxapp_data/p25/<stamp>/p25.json`. The site broadcasts secondary control channels (771.85625, 772.15625
and 772.45625 MHz) and now and then moves its control channel to one of them: after 30 s without a sync the
recorder tries the next one in turn (the primary, the broadcast secondaries, any within ±1.95 MHz), where it
used to wait on 772.30625 MHz for minutes. Encrypted talkgroups (ALG 0x84, AES-256, seen) appear in the activity
but can't be heard. No ADS-B hops in this window: a hop would drop the control channel mid-call. Pausing
the session stops dsd-fme. Recordings are deleted after 7 days like the public-safety ones, and are never
published. `/api/p25`, `/api/p25/trunk`, `/api/p25/calls`, `/api/p25/clip/{session}/{name}`; page
`p25.html` (talkgroups in the last hour, recorded calls with "play new calls", grants).

What you hear is softened (`rxapp/p25live.py` `Smoother`, `Concealer`), live and recorded calls alike. dsd-fme
drives every call to nearly full scale (speech about −18 dBFS, peaks −0.8 dBFS: 9 dB louder than the airband) and
its vocoder is bright and harsh. So the audio is taken down 8 dB (speech about −26 dBFS, like the other tabs) and
gently low-passed (2nd order at 2.8 kHz: −1 dB at 2.5 kHz, −5 dB at 3 kHz, −13 dB at 3.4 kHz). Frames the decoder
dropped are filled with the last frame fading out smoothly, and sound after a hole fades in over 5 ms, so neither
clicks. The clip endpoint serves the softened version (mono); the WAV files Whisper reads stay as dsd-fme wrote them.

**Situation summary** (`rxapp/summary.py`, `rxapp/geo.py`): a button on the P25 tab (last 30 min / 1 h / 3 h /
whole session) has a local model in LM Studio (Qwen4 35B A3B, on 127.0.0.1:1234, loaded on demand and unloaded
after 15 min idle; if LM Studio already has it loaded with a 32k context that copy is used, and a copy with less
context is unloaded first, since two copies don't fit in 48 GB) read the transcripts and write an overview, the incidents (merged across talkgroups, with
times and status), other activity and what each talkgroup carries. Long spans are summarized in parts, then
together. The transcripts never leave this computer. The model then lists each incident's place, and those
places (address, cross streets or business, and city; nothing else) are looked up with OpenStreetMap: Nominatim
(1 request/s, cached in `rxapp_data/geocode_cache.json`, limited to Santa Clara County) and Overpass for where two
streets meet. The page shows numbered pins on an OpenStreetMap map next to the report (which scrolls in its own
box). Kept as `summary.json` in the session folder; a session without one yet (the recorder restarted) shows the
latest from an earlier session, labelled with its name, until Summarize writes one. Gemma 4 26B A4B was tried: 10-15x faster but it mixed up and
invented incidents. `GET/POST /api/p25/summary?minutes=`, `POST /api/p25/summary/pins`.
Conversations list the latest call first.

Build (macOS): `brew install libsndfile pulseaudio`, then
`git clone --depth 1 https://github.com/szechyjs/mbelib.git tools/mbelib`,
`cmake -S tools/mbelib -B tools/mbelib/build -DCMAKE_INSTALL_PREFIX=$PWD/tools/local -DCMAKE_POLICY_VERSION_MINIMUM=3.5 && cmake --build tools/mbelib/build -j && cmake --install tools/mbelib/build`,
`git clone --depth 1 https://github.com/lwvmobile/dsd-fme.git tools/dsd-fme`, `git -C tools/dsd-fme apply ../../rxapp/patches/dsd-fme-skip-encrypted.patch` (lets `DSD_FME_SKIP_ENC=1` stop it following encrypted calls; unpatched, they are followed and only labelled), and
`cmake -S tools/dsd-fme -B tools/dsd-fme/build -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DMBE_INCLUDE_DIR=$PWD/tools/local/include -DMBE_LIBRARY=$PWD/tools/local/lib/libmbe.dylib -DPULSEAUDIO_INCLUDE_DIR=/opt/homebrew/opt/pulseaudio/include -DPULSEAUDIO_LIBRARY=/opt/homebrew/opt/pulseaudio/lib/libpulse.dylib -DPULSEAUDIO_SIMPLE_LIBRARY=/opt/homebrew/opt/pulseaudio/lib/libpulse-simple.dylib -DPULSEAUDIO_MAINLOOP_LIBRARY=/opt/homebrew/opt/pulseaudio/lib/libpulse-mainloop-glib.dylib -DCURSES_INCLUDE_PATH=/opt/homebrew/opt/ncurses/include -DCURSES_LIBRARY=/opt/homebrew/opt/ncurses/lib/libncursesw.dylib && cmake --build tools/dsd-fme/build -j`.

## UHF business and public safety

Two VHF-tuner windows held on demand: `uhf454:vhf:454.2:uhf:hold` (450.0–458.4 MHz) and
`uhf463:vhf:462.9:uhf:hold` (458.8–467.0 MHz). The page's Lower / Upper / Both buttons pick one or alternate.
Profile `UHF` in `voice_session.py`: 12.5 kHz FM channels on the 6.25 kHz raster, found, recorded,
digital-checked and transcribed like public safety, with a business-radio Whisper prompt. FRS/GMRS
(462.5500–462.7250 and 467.5500–467.7250 MHz) are personal radios and left out. The 200–1000 MHz survey
found at least 14 busy channels here (451.39–454.34 and 461.82–464.72 MHz, busy 5–85% of the time).
T-band (470–512 MHz; 483.31 and 490.21 MHz came and went) isn't covered yet. Recordings go to
`rxapp_data/uhf/<stamp>` and are deleted after 7 days. `/api/uhf`, `/api/uhf/transmissions`,
`/api/uhf/clip/{session}/{name}`. Page `uhfvoice.html` is the Public safety page's script (`safety.js`)
with `<html data-service="uhf">`: same transcript, timeline and live listening, no incidents map.

## Maritime

An on-demand marine window (`marine:vhf:159.9:marine:hold`, visited only while the receiver is held on it from
the Maritime tab): marine voice on 25 kHz channels (ch 16, VTS 12/14, Coast Guard 22A, ...; not DSC ch 70)
recorded and transcribed; NOAA weather radio (162.400-162.550) as listen-only channels; and AIS: a 96 kHz
float IQ channel at 162.000 MHz (created as float: switching later mixes formats; conjugated, since the tuner
inverts) piped into AIS-catcher (`tools/AIS-catcher`, `-r CF32 . -o 5`), with vessels and 2-hour tracks in
`rxapp_data/marine/<stamp>/vessels.json` (`rxapp/ais.py`). Page `marine.html`: ships on the Bay map by type,
vessel list, weather radio, marine transcript. API `/api/marine`, `/api/marine/transmissions`,
`/api/marine/vessels`, `/api/marine/clip/...`. With the current antenna no AIS or marine voice was heard (NOAA
weather +4 to +11 dB); ships need line of sight to the Bay.

Build AIS-catcher: `git clone --depth 1 https://github.com/jvde-github/AIS-catcher.git tools/AIS-catcher &&
cmake -S tools/AIS-catcher -B tools/AIS-catcher/build -DCMAKE_BUILD_TYPE=Release && cmake --build tools/AIS-catcher/build -j`

## Airband

The airband windows of a voice session watch radiod's spectrum of the whole tuner window (a private spectrum
stream; the page's view is untouched):

```bash
.venv/bin/python voice_session.py --windows approach:vhf:135.7,towers:vhf:120.6 --dwell 60 \
    --preload 135.65,133.95,134.5,135.1,120.5,118.3,124.0,118.6,119.0,119.55,120.2,119.8,118.1,119.7
```

- **Windows.** The tuner shows 8.4 MHz at a time, so the session alternates: *approach* (131.6–137 MHz,
  NorCal Approach and some ATIS) and *towers* (118–124.7 MHz: the towers of SFO, OAK, SJC, PAO, SQL, NUQ, HWD,
  RHV, LVK, CCR and APC, most of their grounds, NorCal departure). It switches after `--dwell` seconds, in a
  quiet moment (or a minute later regardless). `--center` alone watches one window.
- **Capture.** A transmission is an AM carrier on the 25 kHz grid rising 12 dB over the window's median
  floor; it ends 0.7 s after the carrier goes. Only the strongest channel in a cluster counts (a strong carrier
  spills into its neighbours), a cluster lit across 3+ channels with no clear peak is a wide non-voice signal
  and is ignored, and a carrier that never goes away is a spur (keyed 90 % of a minute; ignored for 10 minutes,
  then looked at again, as a long call or a burst of local noise can look like one). The minute counts the
  frames in which the channel was in view, not just its own samples: a channel not yet open is only sampled
  while keyed, so a blip and an ordinary call a minute later used to read as 100 % (issue #1). Leaving the
  *hf* focus aims the receiver at the session's window again, even when there was no HF window to go to (else
  the session listened to HF on its VHF grid and filled its 64 channels with shortwave). At 64 channels a new
  one closes the idle channel heard longest ago, rather than being refused for the rest of the session. A carrier that comes and goes without voice
  (a local stuck transmitter) is left out with the **Ignore … MHz** button under the selected transmission
  (the ignored ones are listed below it; × hears one again). rxapp keeps the list in
  `rxapp_data/voice_ignore.json` (`GET`/`POST /api/voice/ignore {"freq_hz", "ignore"}`) and the session picks a
  change up within a second: the channel is closed and a transmission in progress dropped. `--ignore MHz,...`
  ignores frequencies from the command line (not undone by the button). Each channel that keys up gets an rxapp channel
  of kind `air` (the page can listen to it but not retune it); its audio is cut by the carrier timing.
- **Transcription.** On-device Whisper (mlx-whisper, large-v3-turbo) on DC-removed, 250–3200 Hz band-passed,
  normalised audio (fed the raw AM, Whisper called almost everything "no speech"). Two readings per
  transmission: plain, and with an ATC vocabulary prompt. Sound captions ("BELL RINGS") are dropped.
  Whisper reads without timestamps: with them, a clip whose reading ends on 0.00 kept mlx-whisper reading the
  same audio forever, and every transmission queued behind it went untranscribed.
  `--retranscribe <session dir>` redoes a session.
- **Files.** `rxapp_data/airband/<stamp>/`: one WAV per transmission, `transmissions.jsonl`
  (`transcripts.jsonl` after a re-transcription), `status.json` (live: channels, who is on the air, window).

![Bay Airband, Live: the map](../docs/images/airband-map.webp)

![Bay Airband, Live: the per-flight timeline](../docs/images/airband-timeline.webp)

**The page** (`/airband.html`, after the Malahit toolkit's
[Quiet Bridge Arrivals](https://minyaozhu.github.io/malahit-airband-monitor/)):

- A Bay Area map (Leaflet + OpenStreetMap) with 12 airports and their tower/ground/ATIS frequencies
  (`web/bayair.js`, from AirNav / the FAA Chart Supplement). An airport lights up with the latest words while one
  of its frequencies is on the air; NorCal sectors show as chips under the map.
- **Spectrum tile**: the whole airband, 118–137 MHz. The window the receiver is on is live and shaded green;
  the other window keeps its last picture (shaded, with how old it is), and 124.8–131.6 MHz, which no window
  covers, stays empty. **Zoom in** shows the current window, or the channel being listened to, close up. ★ saves the current view as
  the default for that browser, ⌂ returns to it.
- Flights are picked out of the transcripts (airline + number, joining split numbers like "United 15, 75";
  or the number ending a read-back) and phases from key words. A flight talking to a tower sits at that
  airport; one with NorCal Approach sits along the SFO Quiet Bridge arrival path at the furthest stage it has
  been told. **These are inferred, not radar positions**, and are replaced by the real ADS-B position when the
  flight can be matched.
- **Aircraft (ADS-B).** Real positions from the [adsb.fi](https://adsb.fi) open-data feed (the RX-888's antenna
  can't hear 1090 MHz; see below): every aircraft within 45 NM, pointing along its track, coloured by
  altitude, with its last 20 minutes as a trail. rxapp polls the feed every 5 s, and only while a page is
  open (`rxapp/adsb.py`; adsb.fi allows 1 request/s for personal, non-commercial use, with attribution).
  Scrubbing the timeline moves the planes to where they were then. A flight named in a transcript is matched
  to its ADS-B call sign ("American 2105" → AAL2105; a bare "…5616" only if exactly one airline flight ends in
  it), ringed and labelled, and the transmission's detail shows where it really was when it talked.
- **Listen**: *Follow activity* (default) stays on a channel while it is active and jumps to whoever is on
  the air once it has been quiet for 0.8 s; or *Loudest*, or one frequency.
- Timeline with one lane per flight, scrub/Play, and the transcript log with a play button on every line
  (*play on* carries on through the next transmissions); click a call to read it (both readings). Earlier sessions are in the *Session* menu.

API: `GET /api/adsb?since=` (aircraft and track points newer than `since`), `GET /api/airband?session=` (status, sessions), `GET /api/airband/transmissions?session=&after=`,
`GET /api/airband/clip/{session}/{wav}`.

## ADS-B

The airband map shows aircraft from the adsb.fi open-data feed (`rxapp/adsb.py`), and marks the ones this
receiver heard itself with a dashed ring ("heard by this receiver" in the legend and tooltips).

Those come from hops, which are **off by default** (each one takes the tuner off the window, so voice is lost and
other pages' views jump; turn them on with `--adsb-plan`). When on, during any VHF window `voice_session.py` moves the tuner to 1091 MHz, records a
2 MS/s IQ channel and moves back (the tuner is away the hop's length plus ~0.1 s, and voice in that time is
lost). The hops adapt to how busy voice has been in the window over the last two minutes: silent, 5 s every
10 s; on the air 15% of the time, 3 s every 20 s; 30% or more, 2 s every 30 s; interpolated in between
(`--adsb-plan 0:5:10,15:3:20,30:2:30`, as busy%:hop s:interval s; `--adsb-plan off`, the default, turns them off). A
window just started counts as busy until it has 30 s of history. A hop waits for 3 s of silence after the last
transmission, since a reply usually follows within that, unless it is half an interval overdue.

The **Online feed (adsb.fi)** checkbox on the Airband page turns the feed off (`POST /api/adsb/feed
{"on": false}`, kept in settings.json): nothing is fetched, and the map shows only this receiver's aircraft. `rxapp/modes.py` finds the frames (dump1090's
preamble test and PPM slicing) and pyModeS checks the CRC and decodes them; positions come from single
messages against a reference point (the aircraft's last position, or the Bay), since a 2 s hop may not
catch the even/odd pair a global decode needs. The aircraft go to `adsb.json` in the airband session, and
`/api/adsb` merges them with the feed by ICAO address (`heard_here`, `heard_msgs`; `only_here` for one
the feed doesn't list). No hops while the receiver is on an HF window or paused.

Reception: an earlier antenna heard nothing at 1090 MHz. With the current one (November 2026) a 2 s hop
gets a few messages, from the nearest aircraft: enough to mark some planes, not a full picture.

## Broadcast TV

The **TV** tab (`tv.html`, `rxapp/tv.py`) plays over-the-air ATSC 1.0 TV and records it. A US TV channel is 6 MHz
wide and fits in the tuner's 8.4 MHz window, so radiod hands the whole channel over as one 8 MS/s IQ channel
centred on the IF (complex float, ±3.2 MHz filter). From there, one process each:

    radiod --IQ--> rxapp/tv_iq.py --> rxapp/tv_atsc.py (GNU Radio's 8VSB receiver) --MPEG-TS--> rxapp
        --> ffmpeg: H.264 + AAC as HLS (fMP4 segments) in rxapp_data/tv/live (what the page plays, with hls.js)
        --> ffmpeg: the same as an MP4 in rxapp_data/tv/recordings (while recording)

- **Programs.** A channel carries several programs (26.1, 26.3...); rxapp reads their numbers and names from the
  station's PSIP virtual channel table (PID 0x1FFB) and the page shows one button each. The first one plays.
  Switching restarts only the picture's encoder (~3 s).
- **Tuning.** RF channels 2–36 (54–608 MHz; 37 and up went to the 600 MHz auction). The tuner's IF is below
  the signal, which flips the spectrum; `tv_atsc.py --invert` puts it back. The receiver locks on in 5–20 s.
- **Finding stations.** *Find stations* tunes to each channel for about 1.5 s and looks at the spectrum: an
  ATSC 1.0 station is a flat 6 MHz block with its pilot 309 kHz above the lower edge; a block without a pilot is
  marked *ATSC 3.0?* (OFDM, not decodable here). The list is kept in `rxapp_data/tv/stations.json`.
  From this antenna (28 Nov 2026): channels 5, 19, 20, 22, 35 and 36.
- **Recording.** *Record* writes the program being watched as a fragmented MP4 (H.264 CRF 21, AAC 160 kb/s,
  deinterlaced), so a recording cut short still plays. About 45 MB a minute at 720p60. The recordings list plays,
  downloads and deletes them.
- **Spectrum.** In the top right corner, like the other tabs' spectrum tiles (same size and ☀ / ☾ theme), the
  channel's 8 MHz as `tv_iq` receives it: 1,024 bins (7.8 kHz), 32 FFTs
  averaged, five times a second (`spec` lines on its stderr), turned the right way round (the IF flips it), with
  a waterfall, the channel's edges and its pilot marked. The readout gives the in-band level, how far the pilot
  stands above the data, and the ripple across the channel: a flat channel is within about ±2 dB, and
  multipath shows as dips. It costs next to no CPU, and leaves the receiver's shared spectrum view alone.
- **The tuner.** Watching or searching holds the tuner: the voice session is paused (focus `pause`) and its
  focus is put back on Stop. Another tab that needs the tuner takes it: a tuner move or band switch from
  elsewhere (Radio page tuning, a scan, a channel outside the window) or a voice focus change stops the TV first
  (`Radio.on_takeover` → `Tv.taken_over`), leaves the focus to that tab, and the TV page says "stopped: another
  tab took the tuner". Only a station search refuses (409/400) until it finishes. Spectrum sweeps wait while
  the TV holds the tuner. TV also lets go when it gives up after 5 demodulator restarts. So the TV page has no
  "Switch receiver here" button: a line under the title says who has the receiver ("on airband windows · Watch or
  Find stations takes it", or "held by the TV · Stop gives it back to airband windows"; `/api/tv` `receiver`).
- **The IQ.** `tv_iq.py` receives radiod's RTP itself rather than through `pcmrecord -c`: after lost packets
  pcmrecord could leave the IQ shifted by part of a sample, and the demodulator then never locked again (100%
  errors until restarted). tv_iq fills a gap in the RTP timestamps (which count complex samples) with that many
  zero samples, and drains the socket into a 2 s buffer from a thread of its own: macOS caps a socket's buffer at
  8 MB (0.13 s of IQ), and GNU Radio, sharing the CPU, pauses longer than that now and then. It reports what was
  lost; the page shows it as *IQ lost*.
- **CPU.** About 4.5 of the Mac's cores while watching (demodulator 2.0, radiod 1.4, ffmpeg 0.6, kernel 0.4,
  tv_iq 0.3); no thread of the demodulator is busier than ~40% of a core, and tv_iq loses nothing, so it keeps
  up. Two savings were measured offline on a 12 s recording of channel 36 (clean, and with noise down to the
  threshold) and are kept as options, not used: radiod's 16-bit floats (`ENCODING_F16`, `tv_iq.py --f16`; half
  the 64 MB/s, every packet decoded the same as 32-bit) and 1.25 samples a symbol (`tv_atsc.py --sps 1.25`; 13%
  less demodulator CPU, faster to settle on weak signals). Together they took 4.8 → 4.2 cores live, but TV lost
  lock often that evening, so both were put back to rule them out; it kept losing lock without them (3 times in
  5 minutes, with a clean spectrum), so they weren't the cause, but they stay off until that is understood.
- **Tuner gain.** TV kept losing lock for 15–25 s every minute or two on a clean, steady signal. Saving the IQ
  around a loss and replaying it showed why: the channel sat only 2–4 dB above the point where 8VSB decoding
  fails (about 22 dB over the noise; failure at 18–20 dB), and now and then dropped 2–4 dB across the whole
  channel in a third of a second while the noise stayed put. The noise is set after the R828D's LNA and mixer;
  the LNA is fixed at code 0 (what was thought to be an AGC "ceiling" was the fixed gain: see the VHF section).
  Code 4 while TV held the tuner took channel 36's errors from 0.73% to 0.01% in a minute, but over an hour it
  only cut the losses from about 36 to about 21 an hour, and then a strong signal overloaded the ADC (37 million
  samples) and TV gave up. So TV keeps code 0 (`TUNER_LNA_CODE`) and puts back `vhf_lna` when it lets go; the
  real fix is more signal (antenna aimed at the transmitters, or a preamp).
  `POST /api/vhf/tuner_gain {lna, mixer, mixer_cap}` sets it by hand for tests (not saved; `lna_cap`, the old
  name, is taken as a fixed LNA code).
- **Giving up.** After 5 demodulator restarts in a row TV shows "the demodulator keeps failing" and gives the
  tuner back, so the voice session resumes without anyone pressing Stop.
- **Sound in step with the picture.** An AC-3 frame lost to reception leaves a 32 ms hole in the sound's
  timeline. Chrome plays sound samples back to back, so every hole put the sound further ahead of the picture
  (8.5 s of holes in 100 s of channel 20 with a fade). ffmpeg fills holes over 10 ms with silence
  (`aresample=async=1:min_hard_comp=0.01`), which moves no sound, only fills: the live audio is then frame after
  frame with no gaps, in step with the picture. Recordings get the same.
- **fMP4, not MPEG-TS, segments.** Given TS segments, hls.js rebuilds the AAC header itself and, in Chrome,
  labels plain AAC-LC as HE-AAC (`mp4a.40.5`). A few seconds in, Chrome's decoder then turns every 21 ms frame
  into twice as many samples and plays it an octave low: speech muffled past understanding, though ffmpeg's own
  decode of the same segments was perfect. Measured in the page: from the third second on, every 10 ms of what
  Chrome played matched the stream an octave down (r = 0.98) and the sound's centroid fell from 850 to 480 Hz.
  With fMP4 segments hls.js passes ffmpeg's header (`mp4a.40.2`) through untouched.
- **Diagnosis.** `POST /api/tv/dump {seconds}` saves the raw transport stream (every program, errors and all)
  to `rxapp_data/tv/dumps`; `GET /api/tv` also reports `iq` (packets, lost ms, gaps) and the encoders' dropped
  chunks.
- **Needs** radiod with the `estimate_noise` fix in `ka9q/ka9q-radio-macos.patch` (an unpatched radiod crashes on
  any channel wider than about 2 MS/s), `brew install gnuradio ffmpeg` (rxapp finds GNU Radio's Python from
  `gnuradio-companion`'s first line, or `RXAPP_GR_PYTHON`). The page lists what's missing.

`GET /api/tv`, `POST /api/tv/start {channel, program?}`, `/api/tv/stop`, `/api/tv/program {program}`,
`/api/tv/record {on}`, `/api/tv/scan` (NDJSON progress), `GET /api/tv/live/{live.m3u8|init.mp4|segNNNNN.m4s}`, `GET /api/tv/spectrum`,
`GET/DELETE /api/tv/recordings[/{file}]`, `POST /api/tv/dump {seconds}`.

## Design notes

- **No mDNS.** radiod derives each multicast address from its name (`make_maddr`, an FNV-1 hash);
  `rxapp/addr.py` does the same, so nothing depends on Bonjour resolving radiod's groups.
- **Loopback multicast.** radiod runs with `ttl = 0`, so every socket joins on 127.0.0.1.
- **Commands via [ka9q-python](https://github.com/HamSCI/ka9q-python)**, audio via rxapp's own RTP receiver
  (`rxapp/rtp.py`): ka9q-python's stream helpers assume the default interface and its
  `ensure_channel` verification times out on macOS, but its control and status calls work.
- **Channels expire on their own.** Each is created with a 30 s lifetime and refreshed every 10 s, so a
  crashed rxapp never leaves radiod demodulating forever. AGC is enabled with an explicit command after
  creation (the flag in the create command doesn't take on this radiod; without it audio sits near −55 dBFS).
  radiod starts a new channel's AGC at low gain and climbs ~20 dB/s, so a fresh channel was silent for ~4 s;
  `agc_seed` gives it a starting gain (its own last gain, or the nearest settled channel's + 10 dB), and
  audio is at full level within half a second.
  Commands are UDP, and a band switch reopens ~50 channels at once: a lost AGC-on after the gain seed left a
  channel at that fixed gain (AM broadcast at 90 dB, 91% of samples clipped). So 1.5 s after a channel opens
  rxapp reads radiod's status and switches AGC on again if it's off (a few channels at a time), and a status
  poll that finds it off does the same, at most every 30 s.
  Spectrum streams (display, panels, scans, voice_session.py) are `LeasedSpectrumStream`s with the same lease;
  stopping one cuts its lifetime to 1 s. ka9q-python's `remove_channel` only tunes a channel to 0 Hz, and
  radiod deletes it only when its lifetime runs out, so a stream without one leaks a channel on every
  rebuild. `python -m rxapp.reap [--apply]` removes such leftovers (spectrum, 0 Hz, not rxapp's).
- **Nothing slow on the event loop.** Audio to the pages (`/ws/audio`) is relayed on it, so a request that holds
  it for 0.5 s drops 0.5 s of every stream: the P25 tab's call list (thousands of recordings, polled every 2 s)
  cut FM audio every 2 s. File listings and database queries that can take long run in a thread
  (`asyncio.to_thread`), and the P25 call list parses each recording once.
- **SNR** is estimated as baseband power over (noise density × filter width).
- **Storage**: `rxapp_data/rxapp.sqlite` (scans, detections, recordings, health, events) and
  `rxapp_data/recordings/*.wav`.

## API (selection)

| Method | Path | |
|---|---|---|
| GET | `/api/health` | radiod/front-end health |
| GET/POST | `/api/channels` | list / create `{freq_hz, mode, label}` |
| PATCH/DELETE | `/api/channels/{ssrc}` | retune `{freq_hz, mode}` / remove |
| POST/DELETE | `/api/channels/{ssrc}/record` | start / stop recording |
| POST | `/api/spectrum` | move/zoom the view `{center_hz, bin_hz}` |
| POST | `/api/scan/{band}` | scan now |
| POST | `/api/scan/{band}/stream` | the same scan as NDJSON: `{"partial": [hits]}` as found, then `{"done": result}` or `{"error": msg}` |
| POST | `/api/scans/stream` `{bands}` | several HF bands scanned at the same time (each is ~2 s of waiting for radiod's ~10 spectrum frames a second, so 8 bands take ~4 s, not ~19 s); a band's result per partial |
| POST | `/api/ssb/check/stream`, `/api/broadcast/fm/stereo/stream` | the SSB channel check and FM stereo probe, streamed the same way |
| GET/POST | `/api/tv`, `/api/tv/start`, `/api/tv/stop`, `/api/tv/record`, `/api/tv/scan` | broadcast TV (see [Broadcast TV](#broadcast-tv)) |
| GET/POST/DELETE | `/api/schedules`, `/api/watches` | server-side monitoring |
| GET | `/api/occupancy/{band}`, `/api/timeline/{band}`, `/api/health/history` | dashboard data |
| WS | `/ws/audio/{ssrc}` | u32 sample rate + int16 LE PCM per frame |
| WS | `/ws/spectrum` | f64 center, f32 bin width, u32 n, n × f32 dB |
| WS | `/ws/status` | channels, health, view, once a second |

## Known limits

- **VHF tuner gain** is the IF VGA ("Gain") and the LNA ("LNA": a fixed code or Auto) on the Radio page; one
  setting for every VHF window (no AGC for airband only). Very strong local signals may need a lower "Gain".
- **WFM is mono** (radiod's `wfm` preset with `mono = yes`); no RDS.
- **Transcription needs a one-time macOS permission.** Watches with *transcribe* call the Malahit toolkit's
  `Transcribe.app`; run it once from Terminal and allow Speech Recognition:
  `open -W -n ../Malahit/tools/Transcribe.app --args <some.wav> /tmp/out.txt`.
- **Power is relative.** The S-meter shows radiod's baseband power (dB), not calibrated dBm.
- Several browser tabs share the server's channels; each page uses the first listen channel.
- **USB drops.** This RX-888 has dropped off USB several times (it re-enumerates, sometimes on another bus).
  radiod's supervisor restarts it; the VHF tuner code then reopens its USB handle and re-programs the tuner
  (it used to call `sys.exit` and take rxapp down). A cable or port change is still worth trying.
- **One tuner.** Airband, FM and ADS-B all share the VHF tuner's 8.4 MHz window, and while the input is on VHF
  the FT8/SSTV monitors (HF) pause.

## Tests

```bash
.venv/bin/python -m pytest tests/test_rxapp.py
```

They need the ka9q-radio clone (`tools/ka9q-radio`, see [ka9q/README.md](../ka9q/README.md)): the VHF code
imports its `rx888_vhf_demo` driver. No radio is needed.

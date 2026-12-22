#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Set up rxapp from a fresh clone: Homebrew packages, the outside programs at the commits in tools/versions.txt
# (with our macOS patches), the Python packages in requirements.lock, first settings, and the tests.
# Safe to run again: finished parts are skipped, your settings and data are never touched. No radio needed.
#
#   ./setup.sh                              everything except P25 and TV
#   ./setup.sh --p25 --tv                   also dsd-fme (P25 voice) and GNU Radio + ffmpeg (TV)
#   ./setup.sh --minimal                    only the radio server, Python, FT8/FT4 and WSPR
#   ./setup.sh --region iaru1 --grid KO02   your region and Maidenhead locator, for the first settings
#
# Also: --no-brew (check the Homebrew packages, install nothing), --no-tests. JOBS=4 ./setup.sh limits the build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
P25=0 TV=0 EXTRA=1 BREW=1 TESTS=1 REGION="" GRID=""
JOBS="${JOBS:-$(sysctl -n hw.ncpu 2>/dev/null || echo 4)}"

say()  { printf '\n==> %s\n' "$*"; }
die()  { printf '\nsetup.sh: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --p25) P25=1 ;;
    --tv) TV=1 ;;
    --minimal) EXTRA=0 ;;
    --no-brew) BREW=0 ;;
    --no-tests) TESTS=0 ;;
    --region) [ $# -ge 2 ] || die "--region needs a value"; REGION="$2"; shift ;;
    --grid) [ $# -ge 2 ] || die "--grid needs a value"; GRID="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; die "unknown option $1" ;;
  esac
  shift
done

# ---------------------------------------------------------------- this Mac
[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || die "this needs an Apple-silicon Mac"
case "$ROOT" in *[[:space:]]*) die "the folder's path has a space in it ($ROOT): ka9q-radio's build can't handle that" ;; esac
xcode-select -p >/dev/null 2>&1 || die "install Apple's command line tools first: xcode-select --install"
command -v brew >/dev/null || die "install Homebrew first: https://brew.sh"
if [ -n "$GRID" ]; then
  [[ "$GRID" =~ ^[A-Ra-r]{2}[0-9]{2}([A-Xa-x]{2})?$ ]] || die "--grid takes a Maidenhead locator like CM87 or KO02gw"
fi

# ---------------------------------------------------------------- Homebrew
say "Homebrew packages"
PKGS="cmake pkgconf libusb fftw ncurses opus iniparser portaudio libsamplerate libogg gdbm glib gettext libcsv"
[ $P25 = 1 ] && PKGS="$PKGS libsndfile pulseaudio"
[ $TV = 1 ] && PKGS="$PKGS gnuradio ffmpeg"
PY=""
for p in python3.13 "$(brew --prefix)/opt/python@3.13/bin/python3.13"; do     # one that runs (a pyenv shim may not)
  if "$p" -c 'import venv' >/dev/null 2>&1; then PY="$p"; break; fi
done
[ -n "$PY" ] || [ -x .venv/bin/python ] || PKGS="$PKGS python@3.13"
missing=""
for p in $PKGS; do brew list --versions "$p" >/dev/null 2>&1 || missing="$missing $p"; done
if [ -z "$missing" ]; then echo "all installed"
elif [ $BREW = 0 ]; then die "missing Homebrew packages:$missing"
else HOMEBREW_NO_INSTALL_UPGRADE=1 brew install $missing
fi
[ -n "$PY" ] || PY="$(brew --prefix)/opt/python@3.13/bin/python3.13"
HB="$(brew --prefix)"

# ---------------------------------------------------------------- outside programs, at their pinned commits
field() { awk -v n="$1" -v f="$2" '$1 == n { print $f }' tools/versions.txt; }

# fetch <folder>: tools/<folder> at its pinned commit with our patch on. Changes of your own there stop it.
fetch() {
  local name="$1" dir="tools/$1" url sha patch
  url="$(field "$name" 2)" sha="$(field "$name" 3)" patch="$(field "$name" 4)"
  [ -n "$sha" ] || die "$name isn't in tools/versions.txt"
  if [ ! -e "$dir/.git" ]; then
    [ ! -e "$dir" ] || die "$dir exists but isn't a git clone: move it away and run setup.sh again"
    git init -q "$dir"
    git -C "$dir" remote add origin "$url"
  fi
  if [ "$(git -C "$dir" rev-parse -q --verify HEAD 2>/dev/null || true)" != "$sha" ]; then
    echo "$name: getting ${sha:0:7}"
    if git -C "$dir" rev-parse -q --verify HEAD >/dev/null 2>&1; then           # an older pin: take our patch off
      [ "$patch" = - ] || git -C "$dir" apply -R "$ROOT/$patch" 2>/dev/null || true
      [ -z "$(git -C "$dir" status --porcelain -uno)" ] ||
        die "$dir has changes and isn't at the pinned commit $sha: save them, delete the folder and run setup.sh again"
    fi
    if [ "$name" = wsjtx ]; then                                             # only the WSPR decoder's folder
      git -C "$dir" sparse-checkout set lib/wsprd
      git -C "$dir" config remote.origin.promisor true
      git -C "$dir" config remote.origin.partialclonefilter blob:none
      git -C "$dir" fetch -q --depth 1 --filter=blob:none origin "$sha"
    else
      git -C "$dir" fetch -q --depth 1 origin "$sha"
    fi
    git -C "$dir" -c advice.detachedHead=false checkout -q "$sha"
    rm -f "$dir/.rxapp-built"
  fi
  if [ "$patch" != - ] && ! git -C "$dir" apply --check -R "$ROOT/$patch" 2>/dev/null; then
    git -C "$dir" apply "$ROOT/$patch" || die "$patch doesn't apply to $dir"
    rm -f "$dir/.rxapp-built"
  fi
}

# build <folder> <program it makes> <function>: skipped when that program was built from this commit and patch
build() {
  local name="$1" out="$2" fn="$3" dir="tools/$1" patch want log
  fetch "$name"
  patch="$(field "$name" 4)"
  want="$(field "$name" 3) $([ "$patch" = - ] || shasum "$patch" | cut -d' ' -f1)"
  if [ -e "$out" ] && [ "$(cat "$dir/.rxapp-built" 2>/dev/null || true)" = "$want" ]; then
    echo "$name: built"
    return
  fi
  echo "$name: building"
  log="$dir/.rxapp-build.log"
  # not "if ! $fn": bash ignores set -e inside a function whose result is tested
  ( set +e; ( set -e; "$fn" ) >"$log" 2>&1 </dev/null; echo $? >"$log.status" )
  if [ "$(cat "$log.status")" != 0 ] || [ ! -e "$out" ]; then
    tail -30 "$log" >&2
    die "$name didn't build; the full log is $log"
  fi
  rm -f "$log.status"
  echo "$want" > "$dir/.rxapp-built"
}

build_ka9q() {                                      # radiod, its RX-888 driver and tools; the firmware is in share/
  local k="$ROOT/tools/ka9q-radio"
  make -C "$k/src" -j"$JOBS" ENABLE_RX888=1 pkgdatadir="$k/share" pkglibdir="$k/src" statedir="$ROOT/ka9q/state" \
       radiod rx888.so control monitor pcmrecord tune
}
build_ft8() {                                       # stdio.h: current macOS SDKs; gen_ft8 makes the tests' signals
  make -C tools/ft8_lib decode_ft8 gen_ft8 CFLAGS="-O3 -DHAVE_STPCPY -I. -include stdio.h"
}
build_wsprd() {                                     # C only: its optional Fortran OSD decoder becomes a stub
  cd tools/wsjtx/lib/wsprd
  printf 'void osdwspr_(float s[], unsigned char a[], int *d, unsigned char c[], int *h, float *m){*h=999;*m=999;}\n' > osd_stub.c
  clang -O3 -ffast-math -o wsprd wsprd.c wsprsim_utils.c wsprd_utils.c tab.c fano.c jelinek.c nhash.c \
        metric_tables.c osd_stub.c -I"$HB/include" -L"$HB/lib" -lfftw3f -lm
  clang -O3 -o wsprsim wsprsim.c wsprsim_utils.c wsprd_utils.c tab.c fano.c nhash.c -lm       # the tests' signals
}
build_multimon() {
  cmake -S tools/multimon-ng -B tools/multimon-ng/build -DCMAKE_BUILD_TYPE=Release
  cmake --build tools/multimon-ng/build -j"$JOBS"
}
build_ais() {
  cmake -S tools/AIS-catcher -B tools/AIS-catcher/build -DCMAKE_BUILD_TYPE=Release
  cmake --build tools/AIS-catcher/build -j"$JOBS"
}
build_mbelib() {
  cmake -S tools/mbelib -B tools/mbelib/build -DCMAKE_INSTALL_PREFIX="$ROOT/tools/local" -DCMAKE_POLICY_VERSION_MINIMUM=3.5
  cmake --build tools/mbelib/build -j"$JOBS"
  cmake --install tools/mbelib/build
}
build_dsd() {
  local pa="$HB/opt/pulseaudio" nc="$HB/opt/ncurses"
  cmake -S tools/dsd-fme -B tools/dsd-fme/build -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
        -DMBE_INCLUDE_DIR="$ROOT/tools/local/include" -DMBE_LIBRARY="$ROOT/tools/local/lib/libmbe.dylib" \
        -DPULSEAUDIO_INCLUDE_DIR="$pa/include" -DPULSEAUDIO_LIBRARY="$pa/lib/libpulse.dylib" \
        -DPULSEAUDIO_SIMPLE_LIBRARY="$pa/lib/libpulse-simple.dylib" \
        -DPULSEAUDIO_MAINLOOP_LIBRARY="$pa/lib/libpulse-mainloop-glib.dylib" \
        -DCURSES_INCLUDE_PATH="$nc/include" -DCURSES_LIBRARY="$nc/lib/libncursesw.dylib"
  cmake --build tools/dsd-fme/build -j"$JOBS"
}

say "Radio server and decoders (tools/)"
build ka9q-radio tools/ka9q-radio/src/radiod build_ka9q
[ -s tools/ka9q-radio/share/SDDC_FX3.img ] || die "the RX-888 firmware is missing from tools/ka9q-radio/share"
mkdir -p ka9q/state/repeaters.d
build ft8_lib tools/ft8_lib/decode_ft8 build_ft8
build wsjtx tools/wsjtx/lib/wsprd/wsprd build_wsprd
if [ $EXTRA = 1 ]; then
  build multimon-ng tools/multimon-ng/build/multimon-ng build_multimon
  build AIS-catcher tools/AIS-catcher/build/AIS-catcher build_ais
fi
if [ $P25 = 1 ]; then
  build mbelib tools/local/lib/libmbe.dylib build_mbelib
  build dsd-fme tools/dsd-fme/build/dsd-fme build_dsd
fi

# ---------------------------------------------------------------- Python
say "Python packages (.venv)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt -c requirements.lock

# ---------------------------------------------------------------- first settings: never over existing ones
say "Settings"
if [ -e rxapp_data/settings.json ]; then
  echo "keeping your rxapp_data/settings.json"
  [ -z "$REGION$GRID" ] || echo "(--region / --grid not applied: change them in the app's Settings and on the FT8 page)"
else
  mkdir -p rxapp_data
  .venv/bin/python - "$REGION" "$GRID" <<'PY'
import json, sys
from rxapp.region import REGIONS
region, grid = sys.argv[1:]
d = json.load(open("settings.example.json"))
if region:
    if region not in REGIONS:
        sys.exit(f"setup.sh: --region is one of {', '.join(REGIONS)}")
    d["region"] = region
if grid:
    d["qth"] = grid[:2].upper() + grid[2:4] + grid[4:].lower()
json.dump(d, open("rxapp_data/settings.json", "w"), indent=2)
print(f"wrote rxapp_data/settings.json (region {d['region']}, locator {d['qth']})")
if not grid:
    print("  the locator is the San Francisco Bay's: set yours in Home on the FT8 page")
PY
fi

if [ $TESTS = 1 ]; then
  say "Tests (no radio needed)"
  .venv/bin/python -m pytest -q tests
fi

say "Ready"
echo "Plug the RX-888 into a USB 3 port, then:  ./run_rxapp.sh"
echo "and open http://127.0.0.1:8090"

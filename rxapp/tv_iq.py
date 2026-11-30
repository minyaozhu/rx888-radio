# SPDX-License-Identifier: GPL-3.0-or-later
"""radiod's IQ channel for the TV tab -> raw complex float32 on stdout, for tv_atsc.py.

Replaces `pcmrecord -c -r`, which after a burst of lost packets could leave the stream shifted by part of a sample
(the demodulator then never locked again until restarted). Here every packet is whole complex samples, and a gap
in the RTP timestamps (which count complex samples) is filled with that many zero samples, so the samples stay
aligned and on time whatever is lost. Every 2 s a line on stderr: `stats <packets> <lost samples> <gaps>`; five
times a second `spec <base64 float16 dB>`, the IQ's power spectrum (SPEC_BINS bins, lowest frequency first, as
received: the tuner's low-side IF flips it, so the reader turns it round).

Usage: python -m rxapp.tv_iq GROUP PORT SSRC [INTERFACE] [--f16]
"""
import base64
import queue
import socket
import struct
import sys
import threading
import time

import numpy as np

SAMPLE = 8                    # complex float32: what goes to the demodulator
F16_SAMPLE = 4                # complex float16: what radiod sends with --f16 (half the bytes; see wire())
MAX_FILL = 2_000_000          # a longer gap (radiod restarted) restarts the timestamps instead of writing zeros
FLUSH = 1 << 16
BUFFER_BYTES = 128 << 20     # 2 s of IQ
SPEC_BINS = 1024              # 7.8 kHz each at 8 MS/s
SPEC_FRAMES = 32              # FFTs averaged per spectrum
SPEC_SEC = 0.2


class Depacketizer:
    """RTP packets of one SSRC -> whole complex samples, gaps filled with zeros."""
    def __init__(self, ssrc: int, sample: int = SAMPLE):
        self.ssrc = ssrc
        self.sample = sample                                        # bytes per complex sample on the wire
        self.expect = None
        self.packets = self.lost = self.gaps = 0

    def feed(self, buf, n: int, out: bytearray):
        """Append packet buf[:n]'s samples (after any zeros for a gap before it) to out."""
        if n < 12 or buf[0] >> 6 != 2:
            return
        seq, ts, ss = struct.unpack_from("!HII", buf, 2)
        if ss != self.ssrc:
            return
        off = 12 + 4 * (buf[0] & 0x0F)
        if buf[0] & 0x10:                                           # header extension
            off += 4 + 4 * struct.unpack_from("!H", buf, off + 2)[0]
        end = n - (buf[n - 1] if buf[0] & 0x20 else 0)              # padding
        k = (end - off) // self.sample
        if k <= 0:
            return
        if self.expect is not None:
            d = (ts - self.expect) & 0xFFFFFFFF
            if d >= 0x80000000:
                return                                              # late or repeated packet: already past it
            if 0 < d <= MAX_FILL:
                out += bytes(d * self.sample)
                self.lost += d
                self.gaps += 1
        out += memoryview(buf)[off:off + k * self.sample]
        self.expect = (ts + k) & 0xFFFFFFFF
        self.packets += 1


def spectrum(iq: np.ndarray) -> np.ndarray:
    """Average power spectrum (dB, lowest frequency first) of complex samples, SPEC_BINS bins."""
    k = len(iq) // SPEC_BINS
    x = iq[:k * SPEC_BINS].reshape(k, SPEC_BINS) * np.hanning(SPEC_BINS).astype(np.float32)
    p = (np.abs(np.fft.fft(x, axis=1)) ** 2).mean(0) / SPEC_BINS
    return 10 * np.log10(np.fft.fftshift(p) + 1e-20)


class SpecCollector:
    """Takes SPEC_FRAMES FFT frames from the chunks going by every SPEC_SEC, then has a spectrum ready."""
    def __init__(self):
        self.parts, self.n, self.t = [], 0, 0.0

    def feed(self, chunk: bytes, now: float):
        if now - self.t < SPEC_SEC:
            return None
        want = SPEC_FRAMES * SPEC_BINS - self.n
        iq = np.frombuffer(chunk, np.complex64, count=min(want, len(chunk) // SAMPLE))
        self.parts.append(iq.copy())
        self.n += len(iq)
        if self.n < SPEC_FRAMES * SPEC_BINS:
            return None
        db = spectrum(np.concatenate(self.parts))
        self.parts, self.n, self.t = [], 0, now
        return db


def to_f32(raw, f16: bool) -> bytes:
    """Wire samples -> complex float32 for the demodulator. Float16 (radiod's F16LE) halves the 64 MB/s from radiod;
    with 11 bits of mantissa (~66 dB) and no clipping it decoded packet for packet the same as float32 in tests."""
    return np.frombuffer(raw, "<f2").astype(np.float32).tobytes() if f16 else bytes(raw)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    f16 = "--f16" in sys.argv[1:]
    group, port, ssrc = args[0], int(args[1]), int(args[2])
    iface = args[3] if len(args) > 3 else "127.0.0.1"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)      # macOS's ceiling (kern.ipc.maxsockbuf): 0.13 s
    s.bind((group, port))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + socket.inet_aton(iface))
    # The socket holds only 0.13 s, and the demodulator pauses longer than that now and then (it shares the CPU):
    # this thread keeps draining the socket into memory, up to BUFFER_SEC, while the main thread writes to it.
    q: "queue.Queue[bytes]" = queue.Queue()
    held = [0]
    lock = threading.Lock()
    dp = Depacketizer(ssrc, F16_SAMPLE if f16 else SAMPLE)
    over = [0]

    def receive():
        buf = bytearray(65536)
        pending = bytearray()
        while True:
            dp.feed(buf, s.recv_into(buf), pending)
            if len(pending) >= FLUSH:
                size = len(pending) // dp.sample * SAMPLE
                with lock:
                    full = held[0] + size > BUFFER_BYTES
                    if not full:
                        held[0] += size
                if full:
                    over[0] += len(pending) // dp.sample      # the demodulator is far behind: drop, keep receiving
                else:
                    q.put(to_f32(pending, f16))
                pending.clear()

    threading.Thread(target=receive, daemon=True).start()
    out = sys.stdout.buffer
    t_stats = time.time()
    spec = SpecCollector()
    while True:
        chunk = q.get()
        with lock:
            held[0] -= len(chunk)
        out.write(chunk)
        now = time.time()
        db = spec.feed(chunk, now)
        if db is not None:
            sys.stderr.write("spec " + base64.b64encode(db.astype("<f2").tobytes()).decode() + "\n")
            sys.stderr.flush()
        if now - t_stats >= 2:
            sys.stderr.write(f"stats {dp.packets} {dp.lost + over[0]} {dp.gaps}\n")
            sys.stderr.flush()
            t_stats = now


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass

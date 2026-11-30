# SPDX-License-Identifier: GPL-3.0-or-later
"""ATSC 1.0 (8VSB) demodulator for rxapp's TV tab: complex float IQ on stdin, MPEG transport stream on stdout.

Runs under GNU Radio's own Python (Homebrew's gnuradio keeps a venv of its own), not rxapp's, so it imports nothing
from rxapp. Usage: python tv_atsc.py SAMPLE_RATE [--invert] [--sps N]. --invert conjugates the input: the R828D tuner's
low-side IF flips the spectrum, so the pilot that sits at the channel's lower edge arrives at its upper edge.
GNU Radio's atsc_rx does the rest: pilot lock, symbol timing, field sync, equalizer, trellis, deinterleave,
Reed-Solomon, derandomize. Packets it couldn't correct keep their transport-error bit set.
"""
import sys

from gnuradio import blocks, dtv, gr


def main():
    rate = float(sys.argv[1])
    # samples per symbol the receiver resamples to (symbol rate 10.76 MHz). 1.5, GNU Radio's usual. 1.25 used 13% less
    # CPU on a recording and settled faster on weak signals; it is not the default only because it was tried on an
    # evening when TV lost lock often for some other reason (see rxapp/README.md, CPU).
    sps = float(sys.argv[sys.argv.index("--sps") + 1]) if "--sps" in sys.argv else 1.5
    tb = gr.top_block()
    src = blocks.file_descriptor_source(gr.sizeof_gr_complex, 0, False)
    sink = blocks.file_descriptor_sink(gr.sizeof_char, 1)
    rx = dtv.atsc_rx(rate, sps)
    if "--invert" in sys.argv[2:]:
        tb.connect(src, blocks.conjugate_cc(), rx, sink)
    else:
        tb.connect(src, rx, sink)
    tb.run()


if __name__ == "__main__":
    main()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the tests as the US region whatever this machine's settings.json picks: rxapp/region.py is read when the
modules are imported, and the tests' expectations (band edges, APRS, 60 m channels) are the US ones. The tests
that check other regions set RXAPP_REGION themselves (in a child process) or patch what they need."""
import os

os.environ["RXAPP_REGION"] = "us"

# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a Qualcomm Android headset's adb and EDL steps (overpressure.edl)."""

import sys

from overpressure import edl as _same
from overpressure.edl import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

# SPDX-License-Identifier: Unlicense
"""Headset interface 2: USB access on Linux and Windows, a headset's USB modes (overpressure.usbaccess)."""

import sys

from overpressure import usbaccess as _same
from overpressure.usbaccess import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

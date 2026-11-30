# SPDX-License-Identifier: Unlicense
"""Headset interface 2: an Alpine recovery in a stock boot image (overpressure.recovery_ramdisk)."""

import sys

from overpressure import recovery_ramdisk as _same
from overpressure.recovery_ramdisk import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

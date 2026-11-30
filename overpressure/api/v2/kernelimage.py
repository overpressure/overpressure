# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a boot image with another kernel (overpressure.kernelimage)."""

import sys

from overpressure import kernelimage as _same
from overpressure.kernelimage import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

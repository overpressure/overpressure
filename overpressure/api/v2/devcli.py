# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a headset's development loop on the command line (overpressure.devcli)."""

import sys

from overpressure import devcli as _same
from overpressure.devcli import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

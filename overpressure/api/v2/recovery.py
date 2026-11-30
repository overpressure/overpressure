# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a headset's own systems and USB modes, the executor's side (overpressure.recovery)."""

import sys

from overpressure import recovery as _same
from overpressure.recovery import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

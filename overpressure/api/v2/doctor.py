# SPDX-License-Identifier: Unlicense
"""Headset interface 2: dependency checks (overpressure.doctor)."""

import sys

from overpressure import doctor as _same
from overpressure.doctor import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

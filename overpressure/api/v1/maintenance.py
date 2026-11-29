# SPDX-License-Identifier: Unlicense
"""Headset interface 1: a headset's own systems and USB modes, the executor's side (overpressure.maintenance), 1.16."""

import sys

from overpressure import maintenance as _same
from overpressure.maintenance import *  # noqa: F403  # interface 1 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

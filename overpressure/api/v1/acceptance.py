# SPDX-License-Identifier: Unlicense
"""Headset interface 1: the acceptance runner's scaffolding (overpressure.acceptance), since 1.16."""

import sys

from overpressure import acceptance as _same
from overpressure.acceptance import *  # noqa: F403  # interface 1 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

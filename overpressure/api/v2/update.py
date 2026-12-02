# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a headset's update: its build tree, manifest and signature (overpressure.update)."""

import sys

from overpressure import update as _same
from overpressure.update import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

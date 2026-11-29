# SPDX-License-Identifier: Unlicense
"""Headset interface 1: a look at a headset on USB without changing it (overpressure.look), since 1.16."""

import sys

from overpressure import look as _same
from overpressure.look import *  # noqa: F403  # interface 1 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

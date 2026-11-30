# SPDX-License-Identifier: Unlicense
"""Headset interface 2: the building blocks of a headset's workflows (overpressure.roles)."""

import sys

from overpressure import roles as _same
from overpressure.roles import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

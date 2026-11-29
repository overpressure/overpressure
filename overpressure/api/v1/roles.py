# SPDX-License-Identifier: Unlicense
"""Headset interface 1: the building blocks of a headset's workflows (overpressure.roles), since 1.16."""

import sys

from overpressure import roles as _same
from overpressure.roles import *  # noqa: F403  # interface 1 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

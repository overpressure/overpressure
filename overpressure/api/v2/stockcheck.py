# SPDX-License-Identifier: Unlicense
"""Plugin API 2 (since 2.5): a backup's stock partitions against a known-good build (overpressure.stockcheck)."""

import sys

from overpressure import stockcheck as _same
from overpressure.stockcheck import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

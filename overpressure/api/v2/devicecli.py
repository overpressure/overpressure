# SPDX-License-Identifier: Unlicense
"""Headset interface 2: a Qualcomm Android headset's device commands (overpressure.devicecli)."""

import sys

from overpressure import devicecli as _same
from overpressure.devicecli import *  # noqa: F403  # interface 2 is the module as it is: its names, for type checkers

sys.modules[__name__] = _same  # at run time the module itself: one module, so a patch reaches every caller

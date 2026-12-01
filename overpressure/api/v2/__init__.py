# SPDX-License-Identifier: Unlicense
"""Headset interface 2 (overpressure.headset.SUPPORTED names its newest minor): what a headset may use.

    from overpressure.api.v2 import REPO, qualcomm
    from overpressure.api.v2.headset import Headset, Step

Its modules and every name in them, with their signatures: docs/reference/api.md, which
scripts/api-reference.py writes.

Each module is today's own module (the same object at run time, so a patch in a test reaches every caller).
Once interface 3 changes one, its module here becomes an adapter that keeps interface 2's behaviour. Interface 1
(overpressure's recovery and the recovery, which interface 2 calls overpressure's recovery) is retired.
"""

from overpressure import REPO

__all__ = ["REPO"]

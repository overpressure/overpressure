# SPDX-License-Identifier: Unlicense
"""The headsets: one package per codename, each with its tooling (docs/adding-a-headset.md).

The headsets lie in the data root's devices/ (overpressure.REPO), which in a checkout is this folder; the app's
engine keeps this package beside its code and the downloaded headsets in the owner's data folder: both are its path.
"""

import json
import unittest
from pathlib import Path

from overpressure import REPO

_HEADSETS = REPO / "devices"
if _HEADSETS.resolve() != Path(__file__).resolve().parent and str(_HEADSETS) not in __path__:
    __path__.insert(0, str(_HEADSETS))  # the data root's first: a downloaded headset before a clone's


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    """Discover each headset's tests that this overpressure runs; one it refuses is one skipped test with the reason.

    A headset made for a retired interface (headset.RETIRED) cannot even be imported: its tests wait for its move.
    """
    from overpressure import headset  # noqa: PLC0415  # the package loads without it, as the app's engine has it

    for base in dict.fromkeys(Path(folder) for folder in __path__):
        for folder in sorted(p for p in base.iterdir() if (p / headset.MANIFEST).is_file() and (p / "tests").is_dir()):
            try:
                data = json.loads((folder / headset.MANIFEST).read_text(encoding="utf-8"))
                problem = headset.refusal(folder.name, data if isinstance(data, dict) else {})
            except (OSError, ValueError) as exc:
                problem = f"its {headset.MANIFEST} cannot be read: {exc}"
            if problem:
                tests.addTest(unittest.FunctionTestCase(_skipped(f"{folder.name}: {problem}")))
                continue
            tests.addTests(loader.discover(str(folder / "tests"), pattern or "test*.py", str(base.parent)))
    return tests


def _skipped(reason: str):  # noqa: ANN202  # a test function
    def test() -> None:
        raise unittest.SkipTest(reason)

    return test

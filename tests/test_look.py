# SPDX-License-Identifier: Unlicense
"""overpressure's look at a headset on USB (overpressure.look), on fakes for the bus, the port and the programs."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from overpressure import headset as headsets
from overpressure import localconfig, look
from overpressure.usbaccess import UsbMode

EDL = UsbMode("EDL", "05c6", "9008")
FASTBOOT = UsbMode("fastboot", "18d1", "d00d")


class LookTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def at(self, answer: str = "", *, port: bool = True, on_bus: tuple[UsbMode, ...] = ()) -> look.Look:
        ids = {(int(m.vendor, 16), int(m.product, 16)) for m in on_bus}
        return look.Look(
            localconfig.DeviceSettings(),
            self.work,
            self.work / "install",
            "fake",
            runner=lambda *_a, **_k: answer,
            port_open=lambda *_: port,
            bus=lambda vendor, product: int((vendor, product) in ids),
            listing=None,
        )

    def test_our_own_system_answers_as_the_maintenance_or_the_installed_system(self):
        found = self.at(f"{look.ANSWERED}\noverpressure-init\nrecovery\n80").own_system()
        assert found is not None
        self.assertEqual(found.facts, (("Running", "Maintenance system"), ("Battery", "80 %")))
        self.assertEqual(found.workflows, ("install", "restore"))
        (self.work / "installed.json").write_text("{}")
        found = self.at(f"{look.ANSWERED}\nsystemd\nboot\n55").own_system()
        assert found is not None
        self.assertEqual(found.facts[0], ("Running", "Installed system"))
        self.assertEqual(found.facts[-1], ("Installed by", "This computer"))
        self.assertEqual(found.workflows, ("upgrade", "check", "restore"))
        # It refuses this computer's key: another computer's install, only the way back fits.
        found = self.at("Permission denied (publickey).").own_system()
        assert found is not None
        self.assertEqual((found.workflows, found.note), (("restore",), look.NO_KEY))
        self.assertIsNone(self.at(port=False).own_system())
        self.assertIn("overpressure.part=recovery", look.OWN_SYSTEM)

    def test_edl_mode_and_nothing_at_all(self):
        found = self.at(on_bus=(EDL,)).found((FASTBOOT,), EDL)
        self.assertEqual((found.state, found.workflows), (headsets.EDL, ("restore",)))
        self.assertEqual(self.at(port=False).found((FASTBOOT,), EDL).state, headsets.ABSENT)
        self.assertEqual(self.at(port=False, on_bus=(FASTBOOT,)).found((FASTBOOT,), EDL).state, headsets.UNKNOWN)


if __name__ == "__main__":
    unittest.main()

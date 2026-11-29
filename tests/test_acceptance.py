# SPDX-License-Identifier: Unlicense
"""overpressure's acceptance runner's scaffolding (overpressure.acceptance): what it checks without a headset."""

from __future__ import annotations

import unittest

from overpressure import acceptance, qualcomm


class AcceptanceTests(unittest.TestCase):
    def test_stage_1_proves_this_run_on_this_headset(self):
        serial = "0x1234abcd"
        chip = qualcomm.chip_id(serial)
        self.assertTrue(acceptance.proven(f"run-1\n{serial}", "run-1", chip))
        self.assertFalse(acceptance.proven(f"run-2\n{serial}", "run-1", chip))
        self.assertFalse(acceptance.proven("run-1", "run-1", chip))

    def test_a_preflight_passes_only_with_one_summary_of_passed_checks(self):
        acceptance.validate_preflight("PREFLIGHT: 12 passed, 0 failed\n")
        for output in ("PREFLIGHT: 12 passed, 1 failed\n", "nothing\n", "PREFLIGHT: 0 passed, 0 failed\n"):
            with self.assertRaises(ValueError):
                acceptance.validate_preflight(output)

    def test_a_writable_system_counts_read_only_only_as_the_root_in_super(self):
        mounts = "/dev/root / ext4 rw,noatime 0 0\n/dev/sda20 /data ext4 rw 0 0"
        storage = "BLOCK sda7 0\nBLOCK sda20 0"
        view, blocks = acceptance.system_counted_read_only(mounts, storage, "/dev/sda7")
        self.assertIn("/dev/root / ext4 ro,noatime", view)
        self.assertIn("/dev/sda20 /data ext4 rw", view)
        self.assertEqual(blocks.splitlines(), ["BLOCK sda7 1", "BLOCK sda20 0"])

    def test_a_headset_without_a_bootloader_authorization_sends_none(self):
        self.assertEqual(
            acceptance.AcceptanceRunner.authorization(
                acceptance.AcceptanceRunner.__new__(acceptance.AcceptanceRunner), 1
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()

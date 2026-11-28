# SPDX-License-Identifier: Unlicense
"""overpressure.keep: a secret the owner keeps (the Wi-Fi password), protected for this user."""

from __future__ import annotations

import stat
import sys
import tempfile
import unittest
from pathlib import Path

from overpressure import keep

SECRET = "wifi pässword ✓"  # noqa: S105  # a test value, no real password


class KeepTests(unittest.TestCase):
    def test_an_encoded_value_comes_back_and_nothing_stays_nothing(self):
        sealed = keep.seal(SECRET, platform="linux")
        self.assertTrue(sealed.startswith(keep.ENCODED))
        self.assertNotIn(SECRET, sealed)
        self.assertEqual(keep.unseal(sealed), SECRET)
        self.assertEqual((keep.seal(""), keep.unseal("")), ("", ""))

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows'")
    def test_windows_encrypts_it_for_this_user(self):
        sealed = keep.seal(SECRET)
        self.assertTrue(sealed.startswith(keep.DPAPI))
        self.assertEqual(keep.unseal(sealed), SECRET)
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            keep.unseal(keep.DPAPI + "AAAA")  # not this user's blob

    def test_a_value_of_another_kind_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown kind"):
            keep.unseal("plain text")

    @unittest.skipIf(sys.platform == "win32", "Windows has no such file modes")
    def test_the_settings_file_is_its_owners_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text("{}", encoding="utf-8")
            path.chmod(0o644)
            keep.protect_file(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()

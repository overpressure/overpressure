# SPDX-License-Identifier: Unlicense
"""overpressure.stockcheck: a backup's partitions against a build's pinned images."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from overpressure import backup, stockcheck

#: The vendor's images, as a build's OTA holds them; the backup's partitions are longer (zero-padded).
IMAGES = {"xbl": b"xbl image " * 100, "aop": b"aop image " * 50, "boot": b"boot image " * 300}


def pin(name: str, image: bytes) -> stockcheck.Pin:
    """Return the pin of @p image as partition @p name."""
    return stockcheck.Pin(name, len(image), hashlib.sha256(image).hexdigest())


PINS = tuple(pin(name, image) for name, image in IMAGES.items())


class CheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.partitions = {
            "lun1/xbl.bin": IMAGES["xbl"] + bytes(4096),
            "lun2/xblbak.bin": b"another" + bytes(4096),
            "lun4/aop.bin": IMAGES["aop"] + bytes(4096),
            "lun4/boot.bin": IMAGES["boot"] + bytes(8192),
        }
        self.write()

    def write(self):
        for name, data in self.partitions.items():
            (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / name).write_bytes(data)
        files = {name: backup.digest(self.folder / name) for name in self.partitions}
        (self.folder / "manifest.json").write_text(json.dumps({"schema": 1, "files": files}))

    def test_a_backup_of_the_build_matches(self):
        result = stockcheck.check(self.folder, "5.13.7-global-seko", PINS)
        self.assertTrue(result.ok)
        self.assertEqual(result.matched, ("xbl", "aop", "boot"))
        self.assertEqual(result.summary(), "5.13.7-global-seko: 3 of 3 match")

    def test_a_changed_partition_differs(self):
        self.partitions["lun4/aop.bin"] = b"AOP image " + IMAGES["aop"][10:] + bytes(4096)
        self.write()
        result = stockcheck.check(self.folder, "b", PINS)
        self.assertFalse(result.ok)
        self.assertEqual((result.matched, result.differs, result.missing), (("xbl", "boot"), ("aop",), ()))
        self.assertEqual(result.summary(), "b: 2 of 3 match; differ: aop")

    def test_a_change_past_the_image_does_not_count(self):
        self.partitions["lun4/boot.bin"] = IMAGES["boot"] + b"the partition's own tail"
        self.write()
        self.assertTrue(stockcheck.check(self.folder, "b", PINS).ok)

    def test_a_partition_the_backup_lacks_or_holds_shorter_is_missing(self):
        del self.partitions["lun1/xbl.bin"]
        self.partitions["lun4/boot.bin"] = IMAGES["boot"][:-1]
        (self.folder / "lun1/xbl.bin").unlink()
        self.write()
        result = stockcheck.check(self.folder, "b", PINS)
        self.assertEqual((result.matched, result.differs, result.missing), (("aop",), (), ("xbl", "boot")))
        self.assertEqual(result.summary(), "b: 1 of 3 match; not in the backup: xbl, boot")

    def test_two_images_of_a_partition_are_no_answer(self):
        self.partitions["lun5/aop.img"] = IMAGES["aop"]
        self.write()
        self.assertEqual(stockcheck.check(self.folder, "b", PINS).missing, ("aop",))


if __name__ == "__main__":
    unittest.main()

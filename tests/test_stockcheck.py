# SPDX-License-Identifier: Unlicense
"""overpressure.stockcheck: a backup's partitions against a build's pinned images."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from overpressure import backup, lp, stockcheck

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

    def super_with(self, vendor: bytes, odm: bytes) -> None:
        """Put a super with logical partitions vendor and odm, holding @p vendor and @p odm, into the backup."""
        layout = lp.Layout(size=8 << 20, alignment=1 << 20, alignment_offset=0)
        region, extents = lp.build(layout, "main", 0, [("vendor", 1 << 20), ("odm", 1 << 20)])
        image = bytearray(region) + bytearray(layout.size - len(region))
        for name, data in (("vendor", vendor), ("odm", odm)):
            start = extents[name][0].start
            image[start : start + len(data)] = data
        self.partitions["lun0/super.bin"] = bytes(image)
        self.write()

    def test_a_logical_partition_is_read_inside_super(self):
        vendor, odm = b"vendor image " * 1000, b"odm image " * 100
        self.super_with(vendor, odm)
        pins = (pin("vendor", vendor), pin("odm", odm), pin("product", b"product"))
        pins = tuple(stockcheck.Pin(p.partition, p.size, p.sha256, within="super") for p in pins)
        result = stockcheck.check(self.folder, "b", (*pins, PINS[0]))
        self.assertEqual((result.matched, result.differs, result.missing), (("vendor", "odm", "xbl"), (), ("product",)))
        self.super_with(vendor, b"ODM image " + odm[10:])
        self.assertEqual(stockcheck.check(self.folder, "b", pins).differs, ("odm",))

    def test_without_super_or_its_metadata_the_logical_partitions_are_missing(self):
        within = stockcheck.Pin("vendor", 4, "0" * 64, within="super")
        self.assertEqual(stockcheck.check(self.folder, "b", (within,)).missing, ("vendor",))
        self.partitions["lun0/super.bin"] = bytes(1 << 20)
        self.write()
        self.assertEqual(stockcheck.check(self.folder, "b", (within,)).missing, ("vendor",))


if __name__ == "__main__":
    unittest.main()

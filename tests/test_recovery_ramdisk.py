# SPDX-License-Identifier: Unlicense
"""overpressure.recovery_ramdisk: kernel arguments, the repacked stock image, the overlay and the test boot image."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

from overpressure import bootimg, cpio, recovery_ramdisk


def stock_image(cmdline: bytes = b"console=ttyMSM0 quiet") -> bootimg.BootImage:
    """Return a parsed stock-like boot image with this kernel command line."""
    return bootimg.parse(
        bootimg.BootImage(2, 4096, b"kernel", gzip.compress(b"old"), dtb=b"dtb", cmdline=cmdline).pack()
    )


class RecoveryRamdiskTests(unittest.TestCase):
    def test_arguments_are_appended_once(self):
        stock = stock_image()
        self.assertEqual(
            recovery_ramdisk.kernel_cmdline(stock, ["quiet", "a=1", "a=1"]), ["console=ttyMSM0", "quiet", "a=1"]
        )

    def test_the_stock_image_keeps_everything_but_the_ramdisk(self):
        stock = stock_image()
        tree = cpio.Tree()
        tree.add_file("init", b"#!/bin/sh\n", 0o755)
        image = bootimg.parse(recovery_ramdisk.assemble(stock, gzip.compress(tree.to_cpio()), ["a=1"]))
        self.assertEqual((image.kernel, image.dtb), (stock.kernel, stock.dtb))
        self.assertIn("a=1", image.full_cmdline.split())
        with self.assertRaises(AssertionError):  # a ramdisk without /init never ships
            recovery_ramdisk.assemble(stock, gzip.compress(cpio.Tree().to_cpio()), [])

    def test_overlay_modes_and_line_endings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/tool").write_bytes(b"#!/bin/sh\r\necho hi\r\n")
            (root / "etc").mkdir()
            (root / "etc/conf").write_bytes(b"a=1\r\n")
            (root / ".gitkeep").write_bytes(b"")
            tree = cpio.Tree()
            recovery_ramdisk.add_overlay(tree, root)
            tool, conf = tree.get("usr/bin/tool"), tree.get("etc/conf")
            assert tool is not None
            assert conf is not None
            self.assertEqual(tool.data, b"#!/bin/sh\necho hi\n")
            self.assertEqual(tool.mode & 0o777, 0o755)
            self.assertEqual(conf.mode & 0o777, 0o644)
            self.assertIsNone(tree.get(".gitkeep"))


class PrepareImageTests(unittest.TestCase):
    """The acceptance runner's test boot image: the recovery ramdisk image with a run's key, ID and deadlines."""

    INFO: ClassVar[dict] = {"kernel": "Linux version 4.19.81 test", "stock": "test"}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        tree = cpio.Tree()
        tree.add_file("etc/overpressure/build-info", json.dumps(self.INFO).encode())
        tree.add_file("init", b"#!/bin/sh\n", 0o755)
        tree.add_file("usr/libexec/overpressure/recovery-watch", b"#!/bin/sh\n", 0o755)
        tree.add_file("etc/inittab", b"::respawn:/usr/libexec/overpressure/svc recovery-watch\n")
        tree.mkdir("root", 0o700)
        self.recovery_ramdisk = bootimg.BootImage(2, 4096, b"kernel", gzip.compress(tree.to_cpio()), dtb=b"dtb")
        self.source = self.folder / "recovery_ramdisk.img"
        self.source.write_bytes(self.recovery_ramdisk.pack())

    def test_image_contains_only_expected_instrumentation(self):
        result = recovery_ramdisk.prepare_image(self.source, self.folder, "nonce", b"ssh-ed25519 TEST")
        image = bootimg.parse((self.folder / "test-boot.img").read_bytes())
        entries = dict(cpio.read_cpio(gzip.decompress(image.ramdisk)))
        self.assertEqual(image.kernel, b"kernel")
        self.assertEqual(image.dtb, b"dtb")
        self.assertIn("overpressure.test_run=nonce", image.full_cmdline)
        self.assertEqual(entries["root/.ssh/authorized_keys"].data, b"ssh-ed25519 TEST\n")
        self.assertEqual(entries["root/.ssh/authorized_keys"].mode & 0o777, 0o600)
        self.assertEqual(result["build_info"], self.INFO)

    def test_rejects_writable_and_qemu_images(self):
        original = bootimg.parse(self.source.read_bytes())
        variant = self.folder / "variant.img"
        for option in ("overpressure.rw=1", "overpressure.rw", "overpressure.selftest=1", "overpressure.selftest"):
            variant.write_bytes(original.with_cmdline(option).pack())
            with self.subTest(option), self.assertRaises(ValueError):
                recovery_ramdisk.prepare_image(variant, self.folder, "nonce", b"ssh-ed25519 TEST")


if __name__ == "__main__":
    unittest.main()

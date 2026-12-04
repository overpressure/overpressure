# SPDX-License-Identifier: Unlicense
"""overpressure.kernelimage: a boot image's command line rewritten by key, archives appended to its ramdisk."""

import contextlib
import gzip
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from overpressure import bootimg, cpio, kernelimage


class CommandLineTests(unittest.TestCase):
    def test_a_later_word_replaces_an_earlier_one_with_its_key(self):
        self.assertEqual(
            kernelimage.keyed_words(("panic=5", "ro"), ("panic=10",), ("quiet",)), ("ro", "panic=10", "quiet")
        )

    def test_the_stock_words_go_and_the_new_ones_come_last(self):
        line = kernelimage.command_line(
            "androidboot.hardware=qcom console=ttyMSM0 panic=1 keep=me",
            ("panic=5", "ro"),
            ("androidboot.", "console="),
            511,
        )
        self.assertEqual(line, "keep=me panic=5 ro")

    def test_a_trace_names_one_kernel_function(self):
        self.assertIn("ftrace_graph_filter=qcom_smem_probe", kernelimage.trace_words("qcom_smem_probe"))
        with self.assertRaises(ValueError):
            kernelimage.trace_words("a b")


class RamdiskTests(unittest.TestCase):
    def test_archives_follow_the_ramdisk_in_order(self):
        tree = cpio.Tree()
        tree.add_file("etc/x/build-info", b"{}\n")
        data = kernelimage.appended(b"base", tree)
        self.assertTrue(data.startswith(b"base"))
        nodes = dict(cpio.read_cpio(gzip.decompress(data[4:])))
        self.assertEqual(nodes["etc/x/build-info"].data, b"{}\n")
        self.assertIn("etc/x", nodes)  # the tree made the parent directories

    def test_an_appended_archive_is_the_same_on_every_host(self):
        # gzip's header holds the time and the host's system (Python writes 255): both pinned, mtime 0 and Unix.
        tree = cpio.Tree()
        tree.add_file("init", b"#!/bin/sh\n", 0o755)
        header = kernelimage.appended(b"", tree)[:10]
        self.assertEqual(header[:3], b"\x1f\x8b\x08")  # a gzip member, deflated
        self.assertEqual((header[4:8], header[9]), (bytes(4), 3))


RECIPE = kernelimage.BootRecipe(
    words=("root=PARTLABEL=super", "ro", "overpressure.root=installed", "panic=5"),
    stock_only=("androidboot.", "console="),
    limit=511,
)


def recovery_image(cmdline: str = "console=ttyMSM0 androidboot.x=1 keep=1 panic=0 overpressure.part=recovery") -> bytes:
    """Return a recovery image (header v2) with a ramdisk, a recovery_dtbo and @p cmdline."""
    tree = cpio.Tree()
    tree.add_file("init", b"#!/bin/sh\n", 0o755)
    ramdisk = gzip.compress(tree.to_cpio(), mtime=0)
    source = bootimg.BootImage(2, 4096, b"old kernel", ramdisk, recovery_dtbo=b"dtbo", dtb=b"old dtb")
    return source.with_cmdline(cmdline).pack()


class InstalledBootTests(unittest.TestCase):
    """The installed system's boot image from the recovery image and a headset's recipe."""

    def test_the_kernel_replaces_the_recovery_s_and_nothing_of_the_recovery_stays(self):
        image = bootimg.parse(kernelimage.installed_boot(recovery_image(), b"new kernel", b"new dtb", RECIPE))
        self.assertEqual(
            (image.kernel, image.dtb, image.ramdisk, image.recovery_dtbo), (b"new kernel", b"new dtb", b"", b"")
        )
        # The stock words its kernel does not take and the recovery's go; its own come last, panic= replaced by key.
        self.assertEqual(
            image.full_cmdline.split(),
            ["keep=1", "root=PARTLABEL=super", "ro", "overpressure.root=installed", "panic=5"],
        )

    def test_the_same_parts_give_the_same_bytes(self):
        one = kernelimage.installed_boot(recovery_image(), b"k", b"d", RECIPE)
        self.assertEqual(one, kernelimage.installed_boot(recovery_image(), b"k", b"d", RECIPE))

    def test_only_overpressure_s_recovery_is_a_base(self):
        with self.assertRaisesRegex(ValueError, "not overpressure's recovery"):
            kernelimage.installed_boot(recovery_image("console=ttyMSM0"), b"k", b"d", RECIPE)

    def test_a_line_over_the_limit_is_refused(self):
        tight = kernelimage.BootRecipe(RECIPE.words, RECIPE.stock_only, 20)
        with self.assertRaisesRegex(ValueError, "the bootloader passes only 20"):
            kernelimage.installed_boot(recovery_image(), b"k", b"d", tight)

    def test_a_recipe_is_taken_only_exactly(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        good = {"words": ["ro"], "stock_only": ["androidboot."], "limit": 511}
        path = tmp / kernelimage.BOOT_RECIPE
        path.write_text(json.dumps(good), encoding="utf-8")
        self.assertEqual(kernelimage.boot_recipe(path), kernelimage.BootRecipe(("ro",), ("androidboot.",), 511))
        for bad in (
            {**good, "extra": 1},
            {"words": ["ro"], "limit": 511},
            {**good, "words": []},
            {**good, "words": ["ro", ""]},
            {**good, "limit": "511"},
            {**good, "limit": 0},
        ):
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.subTest(bad), self.assertRaises(ValueError):
                kernelimage.boot_recipe(path)

    def test_the_command_writes_what_the_function_makes(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        files = {"recovery.img": recovery_image(), "Image.gz": b"kernel", "x.dtb": b"dtb"}
        for name, data in files.items():
            (tmp / name).write_bytes(data)
        recipe = tmp / kernelimage.BOOT_RECIPE
        recipe.write_text(
            json.dumps({"words": list(RECIPE.words), "stock_only": list(RECIPE.stock_only), "limit": 511}),
            encoding="utf-8",
        )
        argv = ["installed-boot", *(str(tmp / n) for n in files), str(recipe), str(tmp / "boot.img")]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(kernelimage.main(argv), 0)
        self.assertEqual(
            (tmp / "boot.img").read_bytes(), kernelimage.installed_boot(recovery_image(), b"kernel", b"dtb", RECIPE)
        )


if __name__ == "__main__":
    unittest.main()

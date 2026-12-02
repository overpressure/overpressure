# SPDX-License-Identifier: Unlicense
"""A boot image with another kernel: a stock header's image with Valve's kernel, its device tree and command line.

A headset on Valve's kernel boots it from an image whose header comes from one of its own (the stock boot or
recovery image, or one built from it): kernel and device tree replaced, the command line rewritten (the stock
words Valve's kernel does not take dropped, the headset's words merged by their key, the bootloader's limit kept),
archives appended to the ramdisk, the signature cleared, and the packed image parsed back to check it. A headset
adds what is its own: its words, its the recovery's archives, AVB for a chained partition (avb.with_stock_vbmeta).

The installed system's boot image (installed_boot) is made from the headset's recovery image, as its recovery
partition holds it, the kernel release's Image.gz and device tree, and the headset's recipe (boot.json in its
folder: its words, the stock words its kernel does not take, the bootloader's limit). Nothing per unit or per
computer goes into it, so a computer and the headset itself make the same bytes:

    python -m overpressure.kernelimage installed-boot RECOVERY IMAGE_GZ DTB BOOT_JSON OUT
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import bootimg, compress, cpio

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

#: --debug: every driver probe logged (the RAM console then ends with the probe a stalled boot waits for), every
#: task and CPU on a panic, msm's debug output, and a hard lockup a panic.
DEBUG = (
    "initcall_debug",
    "dd.dyndbg=+p",
    "ignore_loglevel",
    "panic_sys_info=tasks,all_bt",
    "drm.debug=0x1e",
    "nmi_watchdog=panic",
)


def trace_words(function: str) -> tuple[str, ...]:
    """Return the words that record the function graph below one kernel function and print it on a panic."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function):
        msg = f"not a kernel function name: {function!r}"
        raise ValueError(msg)
    return ("ftrace=function_graph", f"ftrace_graph_filter={function}", "ftrace_dump_on_oops", "trace_buf_size=64K")


def keyed_words(*groups: Iterable[str]) -> tuple[str, ...]:
    """Merge command line words; a later word replaces an earlier one with its key."""
    keyed: dict[str, str] = {}
    for word in (w for group in groups for w in group):
        keyed.pop(word.split("=")[0], None)
        keyed[word.split("=")[0]] = word
    return tuple(keyed.values())


def command_line(stock: str, extra: Iterable[str], drop: tuple[str, ...], limit: int) -> str:
    """Return @p stock's words without those @p extra replaces by key or that start with @p drop, then @p extra.

    A line longer than @p limit bytes (what the bootloader passes) raises ValueError.
    """
    extra = tuple(extra)
    keys = {e.split("=")[0] for e in extra}
    words = [w for w in stock.split() if w.split("=")[0] not in keys and not w.startswith(drop)]
    line = " ".join(words + list(extra))
    if len(line) > limit:
        msg = f"the command line has {len(line)} bytes; the bootloader passes only {limit}"
        raise ValueError(msg)
    return line


def files_archive(files: dict[str, Path]) -> cpio.Tree:
    """Archive each file at its path (the tree makes the parent directories)."""
    tree = cpio.Tree()
    for path, source in files.items():
        tree.add_file(path, source.read_bytes())
    return tree


def appended(ramdisk: bytes, *trees: cpio.Tree) -> bytes:
    """Append each archive to the ramdisk; the kernel unpacks them in order."""
    # compress.gzip_compress: the same bytes on every host and Python (a pinned OS byte).
    return ramdisk + b"".join(compress.gzip_compress(tree.to_cpio()) for tree in trees)


def with_kernel(  # noqa: PLR0913  # the image and what replaces its parts
    base: bootimg.BootImage,
    kernel: bytes,
    dtb: bytes,
    cmdline: str,
    ramdisk: bytes,
    *,
    recovery_dtbo: bool = True,
) -> bytes:
    """Return @p base packed with @p kernel, @p dtb, @p cmdline and @p ramdisk, its signature cleared, checked.

    Without @p recovery_dtbo the image drops its recovery_dtbo (a boot partition's: the bootloader applies the dtbo
    partition's overlay).
    """
    image = base.with_cmdline(cmdline)
    image.kernel, image.dtb = kernel, dtb
    if not recovery_dtbo:
        image.recovery_dtbo = b""
    image.ramdisk = ramdisk
    image.boot_signature = b""
    data = image.pack()
    check = bootimg.parse(data)
    if (check.kernel, check.dtb, check.ramdisk, check.recovery_dtbo) != (kernel, dtb, ramdisk, image.recovery_dtbo):
        msg = "the image failed validation"
        raise RuntimeError(msg)
    return data


#: A headset's recipe for its installed system's boot image, in its folder.
BOOT_RECIPE = "boot.json"
#: The recovery's own words (overpressure.part=recovery, a test run's): never the installed system's.
RECOVERY_WORDS = ("overpressure.",)


@dataclass(frozen=True)
class BootRecipe:
    """How a headset's installed system's boot image is made from its recovery image (BOOT_RECIPE)."""

    words: tuple[str, ...]  #: the installed system's words: its root, its first process, its kernel's options
    stock_only: tuple[str, ...]  #: the beginnings of the stock words its kernel does not take
    limit: int  #: the bytes of command line the bootloader passes


def boot_recipe(path: Path) -> BootRecipe:
    """Return the recipe in @p path (BOOT_RECIPE); ValueError for one that is not exactly a recipe."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    words, stock_only, limit = raw.get("words"), raw.get("stock_only"), raw.get("limit")
    texts = (words, stock_only)
    if (
        set(raw) != {"words", "stock_only", "limit"}
        or not all(isinstance(v, list) and v and all(isinstance(w, str) and w for w in v) for v in texts)
        or type(limit) is not int
        or limit <= 0
    ):
        msg = f"{path} is no boot recipe (words, stock_only, limit)"
        raise ValueError(msg)
    return BootRecipe(tuple(words), tuple(stock_only), limit)


def installed_boot(recovery: bytes, kernel: bytes, dtb: bytes, recipe: BootRecipe) -> bytes:
    """Return the installed system's boot image: @p recovery's header with @p kernel and @p dtb, by @p recipe.

    No ramdisk (the kernel mounts the system image itself), no recovery_dtbo (the bootloader applies the dtbo
    partition's overlay), the recovery's words dropped with the stock ones its kernel does not take.
    """
    base = bootimg.parse(recovery)
    if "overpressure.part=recovery" not in base.full_cmdline.split():
        msg = "the image is not overpressure's recovery"
        raise ValueError(msg)
    cmdline = command_line(
        base.full_cmdline, keyed_words(recipe.words), recipe.stock_only + RECOVERY_WORDS, recipe.limit
    )
    return with_kernel(base, kernel, dtb, cmdline, b"", recovery_dtbo=False)


def main(argv: Sequence[str] | None = None) -> int:
    """Write the installed system's boot image (installed-boot), on a computer or on the headset."""
    ap = argparse.ArgumentParser(prog="python -m overpressure.kernelimage", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    made = sub.add_parser("installed-boot", help="the installed system's boot image from the recovery image")
    for name, what in (
        ("recovery", "the recovery image (its partition, or the file it was written from)"),
        ("image", "the kernel release's Image.gz"),
        ("dtb", "the kernel release's device tree"),
        ("recipe", f"the headset's {BOOT_RECIPE}"),
        ("out", "the boot image to write"),
    ):
        made.add_argument(name, type=Path, help=what)
    args = ap.parse_args(argv)
    data = installed_boot(
        args.recovery.read_bytes(), args.image.read_bytes(), args.dtb.read_bytes(), boot_recipe(args.recipe)
    )
    args.out.write_bytes(data)
    print(f"{args.out} {len(data)} bytes", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

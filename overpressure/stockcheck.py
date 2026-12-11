# SPDX-License-Identifier: Unlicense
"""A backup's stock partitions against a known-good build: which match the vendor's images, which don't.

A headset pins, for each build it knows, the size and SHA-256 of the vendor's image of each partition it checks
(its full OTA's, say). A partition is longer than its image: its first SIZE bytes are compared. Since plugin API
2.6 a pin may name a logical partition inside another (a dynamic partition in super, Pin.within), read through
that partition's own metadata (overpressure.lp) as the device maps it. The pins are
hashes, not the vendor's files, so a headset may publish them. What a mismatch means is the headset's to say:
check() only tells which partitions match, which differ and which the backup doesn't hold.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from dataclasses import dataclass, field
from typing import IO, TYPE_CHECKING

from . import backup, lp

if TYPE_CHECKING:
    import io
    from collections.abc import Iterable
    from pathlib import Path

#: How much of an image is read at a time.
CHUNK = 1 << 20


@dataclass(frozen=True)
class Pin:
    """A partition's known-good image: its size and SHA-256; @p within names the partition that holds a logical one."""

    partition: str
    size: int
    sha256: str
    within: str = field(default="", kw_only=True)


@dataclass(frozen=True)
class Result:
    """What check() found for one build: the partitions that match, that differ and that the backup doesn't hold."""

    build: str
    matched: tuple[str, ...]
    differs: tuple[str, ...]
    missing: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """Tell whether every pinned partition is in the backup and matches."""
        return not self.differs and not self.missing

    def summary(self) -> str:
        """Return the result in one line, for a log."""
        parts = [f"{len(self.matched)} of {len(self.matched) + len(self.differs) + len(self.missing)} match"]
        if self.differs:
            parts.append("differ: " + ", ".join(self.differs))
        if self.missing:
            parts.append("not in the backup: " + ", ".join(self.missing))
        return f"{self.build}: " + "; ".join(parts)


def prefix_sha256(file: IO[bytes] | io.RawIOBase, size: int) -> str | None:
    """Return the SHA-256 of the first @p size bytes of @p file from its start; None when it is shorter."""
    digest = hashlib.sha256()
    left = size
    file.seek(0)
    while left:
        data = file.read(min(CHUNK, left))
        if not data:
            return None
        digest.update(data)
        left -= len(data)
    return digest.hexdigest()


class _Images:
    """A backup's partition images, each opened once, and the logical partitions inside one."""

    def __init__(self, folder: Path, stack: contextlib.ExitStack) -> None:
        self.folder = folder
        self.stack = stack
        self.manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.open: dict[str, IO[bytes] | None] = {}
        self.logical: dict[str, dict[str, tuple[lp.Extent, ...]] | None] = {}

    def image(self, name: str) -> IO[bytes] | None:
        """Return partition @p name's one image, open; None when the backup holds none or several."""
        if name not in self.open:
            names = backup.partition_names(self.manifest, name)
            self.open[name] = self.stack.enter_context((self.folder / names[0]).open("rb")) if len(names) == 1 else None
        return self.open[name]

    def read(self, pin: Pin) -> IO[bytes] | io.RawIOBase | None:
        """Return what @p pin describes, readable from its start; None when the backup doesn't hold it."""
        if not pin.within:
            return self.image(pin.partition)
        container = self.image(pin.within)
        if container is None:
            return None
        if pin.within not in self.logical:
            try:
                self.logical[pin.within] = lp.partitions(container)
            except lp.LpError:
                self.logical[pin.within] = None
        extents = (self.logical[pin.within] or {}).get(pin.partition)
        return None if extents is None else lp.LogicalPartition(container, extents)


def check(folder: Path, build: str, pins: Iterable[Pin]) -> Result:
    """Compare the backup in @p folder with @p build's @p pins, partition by partition.

    A partition the backup holds no single image of, or a shorter one, is missing, and so is a logical one its
    container's metadata doesn't list; the manifest is read, not verified (the backup's own check does that).
    """
    matched: list[str] = []
    differs: list[str] = []
    missing: list[str] = []
    with contextlib.ExitStack() as stack:
        images = _Images(folder, stack)
        for pin in pins:
            file = images.read(pin)
            found = None if file is None else prefix_sha256(file, pin.size)
            if found is None:
                missing.append(pin.partition)
            elif found == pin.sha256:
                matched.append(pin.partition)
            else:
                differs.append(pin.partition)
    return Result(build, tuple(matched), tuple(differs), tuple(missing))

# SPDX-License-Identifier: Unlicense
"""A backup's stock partitions against a known-good build: which match the vendor's images, which don't.

A headset pins, for each build it knows, the size and SHA-256 of the vendor's image of each partition it checks
(its full OTA's, say). A partition is longer than its image: its first SIZE bytes are compared. The pins are
hashes, not the vendor's files, so a headset may publish them. What a mismatch means is the headset's to say:
check() only tells which partitions match, which differ and which the backup doesn't hold.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import backup

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

#: How much of an image is read at a time.
CHUNK = 1 << 20


@dataclass(frozen=True)
class Pin:
    """A partition's known-good image: its size and SHA-256."""

    partition: str
    size: int
    sha256: str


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


def prefix_sha256(path: Path, size: int) -> str | None:
    """Return the SHA-256 of the first @p size bytes of @p path; None when it is shorter."""
    digest = hashlib.sha256()
    left = size
    with path.open("rb") as f:
        while left:
            data = f.read(min(CHUNK, left))
            if not data:
                return None
            digest.update(data)
            left -= len(data)
    return digest.hexdigest()


def check(folder: Path, build: str, pins: Iterable[Pin]) -> Result:
    """Compare the backup in @p folder with @p build's @p pins, partition by partition.

    A partition the backup holds no single image of, or a shorter one, is missing; the manifest is read, not
    verified (the backup's own check does that).
    """
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    matched: list[str] = []
    differs: list[str] = []
    missing: list[str] = []
    for pin in pins:
        names = backup.partition_names(manifest, pin.partition)
        found = prefix_sha256(folder / names[0], pin.size) if len(names) == 1 else None
        if found is None:
            missing.append(pin.partition)
        elif found == pin.sha256:
            matched.append(pin.partition)
        else:
            differs.append(pin.partition)
    return Result(build, tuple(matched), tuple(differs), tuple(missing))

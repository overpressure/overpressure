# SPDX-License-Identifier: Unlicense
"""A headset's update: what installs a release on the headset without a computer (overpressure#88).

A headset release carries its update: the build tree (what Recovery.build_tree sends a headset for an install, as
one file) and a manifest naming the release, the overpressure release it ships with, the tree's and the kernel's
SHA-256 and the lowest recovery that installs it. Everything the headset's build downloads is pinned by hashes
inside the tree (packages.json, the packages release's SHA256SUMS and packages.lock, the build host's rootfs,
kernel.json), so a signature over the manifest covers the whole system; the release workflow signs it (Ed25519)
and the headset's recovery checks it before it installs anything.

The tree is written reproducibly (write_tree): the same files give the same bytes, whenever and wherever they were
checked out on a POSIX file system: entries sorted, one time for all, root as their owner, modes 0644 or 0755, no
time in gzip's header. The manifest's bytes are canonical (dumps): the signature is over exactly those, and loads
takes nothing it does not know.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import io
import json
import re
import stat
import tarfile
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

#: The manifest's format; loads refuses a newer one, which a newer recovery reads.
FORMAT = 1
#: The update's files in a release: the manifest, its signature, the build tree.
MANIFEST = "manifest.json"
SIGNATURE = "manifest.json.sig"
TREE = "tree.tar.gz"
#: What a build tree never takes (Recovery.build_tree leaves them out too): caches and Git's own.
SKIPPED = frozenset({"__pycache__", ".git", ".ruff_cache"})
#: gzip's level: the tree is mostly source, small either way; a fixed level keeps the bytes the same.
LEVEL = 9

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_CODENAME = re.compile(r"^[a-z][a-z0-9-]*$")


def skipped(path: str) -> bool:
    """Return whether the tree path @p path lies in a folder no build tree takes (SKIPPED)."""
    return any(part in SKIPPED for part in Path(path).parts)


def _entries(source: Path, arcname: str) -> Iterator[tuple[str, Path]]:
    """Yield @p source as @p arcname and, for a folder, everything below it, sorted by name; SKIPPED left out."""
    yield arcname, source
    if source.is_dir() and not source.is_symlink():
        for child in sorted(source.iterdir(), key=lambda p: p.name):
            name = f"{arcname}/{child.name}"
            if not skipped(name):
                yield from _entries(child, name)


def _info(path: Path, arcname: str, mtime: int) -> tarfile.TarInfo:
    """Return @p path's tar header as every copy of it gets it: @p mtime, root's, 0644 or 0755."""
    info = tarfile.TarInfo(arcname)
    info.mtime, info.uid, info.gid, info.uname, info.gname = mtime, 0, 0, "", ""
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        info.type, info.linkname, info.mode = tarfile.SYMTYPE, str(path.readlink()), 0o777
    elif stat.S_ISDIR(mode):
        info.type, info.mode = tarfile.DIRTYPE, 0o755
    elif stat.S_ISREG(mode):
        info.size, info.mode = path.stat().st_size, 0o755 if mode & 0o111 else 0o644
    else:
        msg = f"{path} is neither a file, a folder nor a link"
        raise ValueError(msg)
    return info


def write_tree(
    target: IO[bytes], sources: Iterable[tuple[str, Path]], *, mtime: int, extra: Mapping[str, bytes] | None = None
) -> None:
    """Write @p sources (tree path, where it is here) as a reproducible gzip-compressed tar to @p target.

    @p mtime is every entry's time (the build's, SOURCE_DATE_EPOCH); @p extra adds files by their bytes (a flavour).
    Entries go in the order of @p sources, each folder's below it sorted by name.
    """
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=target, compresslevel=LEVEL, mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for arcname, source in sources:
            for name, path in _entries(source, arcname):
                info = _info(path, name, mtime)
                if info.isreg():
                    with path.open("rb") as data:
                        tar.addfile(info, data)
                else:
                    tar.addfile(info)
        for name, data in sorted((extra or {}).items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, mtime
            tar.addfile(info, io.BytesIO(data))


def sha256_file(path: Path) -> str:
    """Return @p path's SHA-256."""
    digest = hashlib.sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclasses.dataclass(frozen=True)
class Manifest:
    """What an update installs, and what checks it; the release workflow signs its canonical bytes (dumps)."""

    headset: str  #: the headset's codename
    version: str  #: the headset release's version
    commit: str  #: the headset release's commit (the build records it)
    epoch: int  #: the build's time, SOURCE_DATE_EPOCH
    overpressure: str  #: the overpressure release the update ships with
    overpressure_commit: str  #: its commit
    recovery: str  #: the lowest overpressure release whose recovery installs this update
    tree: str  #: SHA-256 of TREE
    tree_bytes: int  #: TREE's size
    kernel: dict[str, str]  #: the kernel release's files the boot image is made of, by name: their SHA-256
    format: int = FORMAT


def dumps(manifest: Manifest) -> bytes:
    """Return @p manifest's canonical bytes: keys sorted, one space of indent, LF, a final newline."""
    return (json.dumps(dataclasses.asdict(manifest), indent=1, sort_keys=True) + "\n").encode()


def _sha256(value: object) -> bool:
    """Return whether @p value is a SHA-256 as the manifest writes it (64 lower-case hex digits)."""
    return isinstance(value, str) and _SHA256.match(value) is not None


def _field(data: Mapping[str, Any], name: str, kind: type, pattern: re.Pattern[str] | None = None) -> Any:  # noqa: ANN401  # one of the manifest's types, checked here
    value = data.get(name)
    if type(value) is not kind or (pattern is not None and not (isinstance(value, str) and pattern.match(value))):
        msg = f"the update's manifest has no valid {name}"
        raise ValueError(msg)
    return value


def loads(data: bytes) -> Manifest:
    """Return the manifest in @p data; ValueError for one that is not exactly a manifest of FORMAT."""
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        msg = "the update's manifest is no JSON"
        raise ValueError(msg) from error
    if not isinstance(raw, dict):
        msg = "the update's manifest is no JSON object"
        raise ValueError(msg)  # noqa: TRY004  # a manifest that is not one is a bad value, as the other refusals
    fmt = raw.get("format")
    if type(fmt) is not int or fmt > FORMAT:
        msg = f"the update's manifest has format {fmt!r}; this one reads up to {FORMAT}: a newer recovery installs it"
        raise ValueError(msg)
    names = {field.name for field in dataclasses.fields(Manifest)}
    unknown = sorted(set(raw) - names)
    if unknown:
        msg = f"the update's manifest has fields this one does not know: {', '.join(unknown)}"
        raise ValueError(msg)
    named = _field(raw, "kernel", dict)
    kernel = {name: digest for name, digest in named.items() if isinstance(name, str) and _sha256(digest)}
    if not kernel or len(kernel) != len(named):
        msg = "the update's manifest has no valid kernel"
        raise ValueError(msg)
    epoch, size = _field(raw, "epoch", int), _field(raw, "tree_bytes", int)
    if epoch <= 0 or size <= 0:
        msg = "the update's manifest has no valid epoch or tree_bytes"
        raise ValueError(msg)
    return Manifest(
        headset=_field(raw, "headset", str, _CODENAME),
        version=_field(raw, "version", str),
        commit=_field(raw, "commit", str, _COMMIT),
        epoch=epoch,
        overpressure=_field(raw, "overpressure", str),
        overpressure_commit=_field(raw, "overpressure_commit", str, _COMMIT),
        recovery=_field(raw, "recovery", str),
        tree=_field(raw, "tree", str, _SHA256),
        tree_bytes=size,
        kernel=dict(kernel),
        format=fmt,
    )


def problems(manifest: Manifest, tree: Path, kernel: Mapping[str, Path] | None = None) -> list[str]:
    """Return what in @p tree (TREE) and @p kernel (the kernel files by name) differs from @p manifest; [] when none.

    Each kernel file the manifest names must be there with its SHA-256; @p kernel None checks the tree alone.
    """
    found: list[str] = []
    if not tree.is_file():
        return [f"no {TREE}"]
    if tree.stat().st_size != manifest.tree_bytes or sha256_file(tree) != manifest.tree:
        found.append(f"{TREE} is not the one the manifest names")
    if kernel is not None:
        for name, digest in sorted(manifest.kernel.items()):
            path = kernel.get(name)
            if path is None or not path.is_file():
                found.append(f"no kernel file {name}")
            elif sha256_file(path) != digest:
                found.append(f"the kernel file {name} is not the one the manifest names")
    return found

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

A release's update is one file, CODENAME-VERSION.update.tar, with the manifest, its signature and the tree (make,
sign, pack). The signature is Ed25519 over the manifest's bytes, made and checked with OpenSSL (pkeyutl -rawin):
the release workflow signs with the headset's private key, and the recovery checks with the public key in its image,
the same command (check here, the runtime's update.sh on the headset).
"""

from __future__ import annotations

import argparse
import dataclasses
import gzip
import hashlib
import io
import json
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from . import CODE, version

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from .headset import Headset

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
#: The lowest overpressure release whose recovery installs an update of FORMAT (its writer's update apply).
RECOVERY = "2026.12.0b1"
#: A release's update: CODENAME-VERSION plus this, MANIFEST, SIGNATURE and TREE in one tar.
SUFFIX = ".update.tar"
#: An Ed25519 signature's bytes.
SIGNATURE_BYTES = 64

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
#: The headset's build stamp as its build records it: git describe's words (a tag, a count, a commit), or a commit.
_DESCRIBE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,79}$")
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
    commit: str  #: the headset release's build stamp as its build records it (git describe's words)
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
        commit=_field(raw, "commit", str, _DESCRIBE),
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


@dataclasses.dataclass(frozen=True)
class Build:
    """What a headset's update is made of (Headset.update_build): its build tree, its stamps and its kernel."""

    sources: tuple[tuple[str, Path], ...]  #: the build tree: each tree path and where it is here (Profile.build_tree)
    epoch: int  #: the build's time, SOURCE_DATE_EPOCH (the headset's commit's)
    commit: str  #: the headset's build stamp (git describe's words)
    kernel: dict[str, str]  #: the kernel release's files the boot image is made of, by name: their SHA-256


def make(  # noqa: PLR0913  # the release's names, keyword-only
    build: Build, out: Path, *, headset: str, version: str, overpressure: str, overpressure_commit: str
) -> Manifest:
    """Write @p build's TREE and its MANIFEST into @p out for the release @p version of @p headset; return it.

    @p overpressure and @p overpressure_commit name the overpressure release whose files the tree holds.
    """
    out.mkdir(parents=True, exist_ok=True)
    tree = out / TREE
    with tree.open("wb") as target:
        write_tree(target, build.sources, mtime=build.epoch)
    manifest = Manifest(
        headset=headset,
        version=version,
        commit=build.commit,
        epoch=build.epoch,
        overpressure=overpressure,
        overpressure_commit=overpressure_commit,
        recovery=RECOVERY,
        tree=sha256_file(tree),
        tree_bytes=tree.stat().st_size,
        kernel=dict(build.kernel),
    )
    (out / MANIFEST).write_bytes(dumps(loads(dumps(manifest))))  # only a manifest loads takes
    return manifest


def openssl() -> str:
    """Return OpenSSL's program, which signs and checks updates; RuntimeError without one."""
    found = shutil.which("openssl")
    if not found:
        msg = "no openssl on this computer: it signs and checks a headset's updates"
        raise RuntimeError(msg)
    return found


def sign(out: Path, key: Path) -> None:
    """Sign @p out's MANIFEST with the Ed25519 private key @p key (PEM) into its SIGNATURE."""
    argv = [openssl(), "pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(out / MANIFEST)]
    done = subprocess.run(  # noqa: S603  # OpenSSL, by path, no shell
        [*argv, "-out", str(out / SIGNATURE)], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )
    written = (out / SIGNATURE).stat().st_size if (out / SIGNATURE).is_file() else 0
    if done.returncode or written != SIGNATURE_BYTES:
        msg = f"signing the update failed: {done.stderr.strip() or 'no Ed25519 signature'}"
        raise RuntimeError(msg)


def signed(manifest: Path, signature: Path, public: Path) -> bool:
    """Return whether @p signature is @p manifest's, made with the private half of @p public (PEM)."""
    argv = [openssl(), "pkeyutl", "-verify", "-pubin", "-inkey", str(public), "-rawin", "-in", str(manifest)]
    done = subprocess.run(  # noqa: S603  # OpenSSL, by path, no shell
        [*argv, "-sigfile", str(signature)], stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    return done.returncode == 0


def pack(out: Path, name: str) -> Path:
    """Put @p out's MANIFEST, SIGNATURE and TREE into one tar, @p out/@p name plus SUFFIX: the release's update."""
    asset = out / f"{name}{SUFFIX}"
    with tarfile.open(asset, "w", format=tarfile.PAX_FORMAT) as tar:
        for member in (MANIFEST, SIGNATURE, TREE):
            info = tarfile.TarInfo(member)
            info.size, info.mode = (out / member).stat().st_size, 0o644
            with (out / member).open("rb") as data:
                tar.addfile(info, data)
    return asset


def unpack(asset: Path, into: Path) -> None:
    """Take @p asset's MANIFEST, SIGNATURE and TREE into @p into; ValueError for any other member or a missing one."""
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(asset) as tar:
        members = tar.getmembers()
        names = [m.name for m in members]
        if sorted(names) != sorted((MANIFEST, SIGNATURE, TREE)) or not all(m.isreg() for m in members):
            msg = f"{asset.name} is no update: it holds {', '.join(names) or 'nothing'}"
            raise ValueError(msg)
        for member in members:
            source = tar.extractfile(member)
            if source is None:
                msg = f"{asset.name}'s {member.name} cannot be read"
                raise ValueError(msg)
            with source, (into / member.name).open("wb") as target:
                shutil.copyfileobj(source, target)


def check(folder: Path, public: Path, kernel: Mapping[str, Path] | None = None) -> Manifest:
    """Return the update in @p folder once its signature checks against @p public and its files against its manifest.

    ValueError says why it does not: no manifest or signature, a signature of another key or another manifest, a
    manifest this one does not take, a tree or a kernel file (@p kernel, by name) that is not the one it names.
    """
    manifest, signature = folder / MANIFEST, folder / SIGNATURE
    if not manifest.is_file() or not signature.is_file():
        msg = "the update has no manifest or no signature"
        raise ValueError(msg)
    if not signed(manifest, signature, public):
        msg = "the update's signature does not check against this headset's key"
        raise ValueError(msg)
    loaded = loads(manifest.read_bytes())
    found = problems(loaded, folder / TREE, kernel)
    if found:
        raise ValueError("; ".join(found))
    return loaded


def _release(headset: Headset) -> tuple[str, str]:
    """Return @p headset's codename and its release's version (headset.json), a preview's as its image names it.

    A development version takes its commit's time as the development number, as build-userspace.sh names the image
    (version.preview_of): from the headset's Git checkout, else the time a release's archive wrote into headset.json.
    Otherwise the updater would find a preview's own image newer than an update made from a later commit.
    """
    info = json.loads((headset.root / "headset.json").read_text(encoding="utf-8"))
    if (headset.root / ".git").exists():
        when = version.checkout_time(headset.root)
    else:
        when = version.committed_at(str(info.get("date", "")))
    return info["codename"], version.preview_of(info["version"], when)


def _make(headset: Headset, out: Path, key: Path) -> int:
    build = headset.update_build()
    if build is None:
        print(f"{headset.info.name} has no updates", flush=True)
        return 1
    codename, release = _release(headset)
    ours, commit = version.python_version(CODE), version.commit(CODE)
    if not ours or not _COMMIT.match(commit):
        print(f"{CODE} names no overpressure release and commit (pyproject.toml, Git)", flush=True)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        manifest = make(build, work, headset=codename, version=release, overpressure=ours, overpressure_commit=commit)
        sign(work, key)
        out.mkdir(parents=True, exist_ok=True)
        asset = pack(work, f"{codename}-{release}")
        target = out / asset.name
        shutil.copyfile(asset, target)
    print(f"{target}: {codename} {release} with overpressure {ours}, tree {manifest.tree[:12]}", flush=True)
    return 0


def _check(asset: Path, public: Path) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            unpack(asset, Path(tmp))
            manifest = check(Path(tmp), public)
        except ValueError as error:
            print(f"{asset.name}: {error}", flush=True)
            return 1
    print(f"{asset.name}: {manifest.headset} {manifest.version}, signed, its tree whole", flush=True)
    return 0


def main(headset: Headset, args: list[str]) -> int:
    """Make a release's update, or check one (overpressure --device CODENAME update ...)."""
    ap = argparse.ArgumentParser(prog="overpressure update", description="A headset release's signed update.")
    sub = ap.add_subparsers(dest="command", required=True)
    made = sub.add_parser("make", help="build, sign and pack this checkout's update into OUT (the release workflow)")
    made.add_argument("out", type=Path)
    made.add_argument("--key", type=Path, required=True, help="the headset's Ed25519 private key (PEM)")
    checked = sub.add_parser("check", help="check an update's signature and its files")
    checked.add_argument("update", type=Path, help=f"a release's CODENAME-VERSION{SUFFIX}")
    checked.add_argument("--key", type=Path, required=True, help="the headset's Ed25519 public key (PEM)")
    parsed = ap.parse_args(args)
    if parsed.command == "make":
        return _make(headset, parsed.out, parsed.key)
    return _check(parsed.update, parsed.key)

#!/usr/bin/env python3
# SPDX-License-Identifier: Unlicense
"""The app's release files: its version for the bundle, and the updater's manifest (docs/develop/releasing.md).

    python scripts/app-manifest.py version                      the bundle's version (semver), from pyproject.toml
    python scripts/app-manifest.py collect --system S --out DIR this system's update file and signature, renamed
    python scripts/app-manifest.py write --tag TAG DIR          DIR's files into DIR/overpressure-app.json

`tauri build` with createUpdaterArtifacts signs each system's update file (the Windows installer, the macOS app as
a .tar.gz, the Linux AppImage) with the key in TAURI_SIGNING_PRIVATE_KEY, beside it as FILE.sig. collect copies
the one it made under the name the release carries (overpressure-app-SYSTEM-CPU.EXT); write reads every such pair
and names each in the manifest with its URL among TAG's files. The app's core installs from that manifest once its
engine has picked the release (overpressure/appupdate.py).

The files people install from where that is not the update file go along: macOS's disk image, and Linux's .deb and
.rpm, which packages.overpressure.org serves to apt and dnf (an app installed from them leaves its updates to the
package manager). A beta's .deb gets the version Debian sorts below its stable release (2026.12.0~beta.3, as
Tauri's bundler writes the .rpm's since tauri-bundler 2.10.5); Tauri writes the .deb's as the semver
(2026.12.0-beta.3), which dpkg would sort above 2026.12.0.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from overpressure import appupdate  # noqa: E402  # this checkout's
from overpressure import version as own_version  # noqa: E402

#: Where tauri build leaves each system's update file, under target/release/bundle/, and what it is in the release.
UPDATE_FILES = {
    "windows-x86_64": ("nsis/*-setup.exe", "setup.exe"),
    "darwin-aarch64": ("macos/*.app.tar.gz", "app.tar.gz"),
    "linux-x86_64": ("appimage/*.AppImage", "AppImage"),
}
#: What people download to install where it is not the update file: macOS's disk image (the app to drag to
#: Applications), Linux's packages for apt and dnf. They carry no updater signature; the updater takes the update file.
INSTALL_FILES = {
    "darwin-aarch64": (("dmg/*.dmg", "dmg"),),
    "linux-x86_64": (("deb/*.deb", "deb"), ("rpm/*.rpm", "rpm")),
}
PREFIX = "overpressure-app-"
DOWNLOADS = "https://github.com/overpressure/overpressure/releases/download"


def bundle_version(root: Path = ROOT) -> str:
    """Return the bundle's version: pyproject.toml's, in semver."""
    return appupdate.semver(own_version.python_version(root))


def collect(system: str, bundle: Path, out: Path) -> Path:
    """Copy SYSTEM's update file and its signature from BUNDLE into OUT under the release's names; return the file.

    Where people install from other files (INSTALL_FILES: macOS's disk image, Linux's packages), they go along too;
    a .deb gets Debian's spelling of its version (debian_version).
    """
    pattern, extension = UPDATE_FILES[system]
    found = sorted(bundle.glob(pattern))
    if len(found) != 1 or not found[0].with_name(found[0].name + ".sig").is_file():
        msg = f"one signed {pattern} under {bundle}, found {[p.name for p in found]}"
        raise SystemExit(msg)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{PREFIX}{system}.{extension}"
    shutil.copy2(found[0], target)
    shutil.copy2(found[0].with_name(found[0].name + ".sig"), target.with_name(target.name + ".sig"))
    for install_pattern, install_extension in INSTALL_FILES.get(system, ()):
        images = sorted(bundle.glob(install_pattern))
        if len(images) != 1:
            msg = f"one {install_pattern} under {bundle}, found {[p.name for p in images]}"
            raise SystemExit(msg)
        copy = out / f"{PREFIX}{system}.{install_extension}"
        shutil.copy2(images[0], copy)
        if install_extension == "deb":
            sort_debian(copy)
    return target


def debian_version(version: str) -> str:
    """Return a semver as Debian sorts it: a pre-release after ~, below its release (2026.12.0-beta.3 is ~beta.3).

    Debian reads 2026.12.0-beta.3 as version 2026.12.0, revision beta.3: newer than 2026.12.0 itself.
    """
    release, dash, pre = version.partition("-")
    return f"{release}~{pre}" if dash else version


def sort_debian(package: Path) -> None:
    """Give the .deb @p package Debian's spelling of its version (debian_version), rebuilt with dpkg-deb."""
    with tempfile.TemporaryDirectory() as folder:
        tree = Path(folder) / "tree"
        unpack = ["dpkg-deb", "-R", str(package), str(tree)]
        subprocess.run(unpack, check=True)  # noqa: S603  # dpkg-deb from PATH, on the release's own file
        control = tree / "DEBIAN" / "control"
        lines = control.read_text(encoding="utf-8").splitlines()
        fields = [
            f"Version: {debian_version(line.split(':', 1)[1].strip())}" if line.startswith("Version:") else line
            for line in lines
        ]
        control.write_text("\n".join(fields) + "\n", encoding="utf-8", newline="\n")
        subprocess.run(  # noqa: S603  # a fixed command
            ["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(tree), str(package)],  # noqa: S607  # the same
            check=True,
            capture_output=True,
        )


def manifest(tag: str, folder: Path, notes: str = "", now: dt.datetime | None = None) -> dict:
    """Return the updater's manifest for TAG from the update files and signatures in FOLDER."""
    platforms = {}
    for system, (_pattern, extension) in UPDATE_FILES.items():
        name = f"{PREFIX}{system}.{extension}"
        signature = folder / (name + ".sig")
        if (folder / name).is_file() and signature.is_file():
            platforms[system] = {
                "signature": signature.read_text(encoding="utf-8").strip(),
                "url": f"{DOWNLOADS}/{tag}/{name}",
            }
    if not platforms:
        msg = f"no signed update file in {folder}"
        raise SystemExit(msg)
    when = (now or dt.datetime.now(dt.UTC)).replace(microsecond=0)
    return {
        "version": appupdate.semver(tag),
        "notes": notes,
        "pub_date": when.isoformat().replace("+00:00", "Z"),
        "platforms": platforms,
    }


def main(argv: list[str]) -> int:
    """Run one of the commands."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version")
    collecting = commands.add_parser("collect")
    collecting.add_argument("--system", required=True, choices=sorted(UPDATE_FILES))
    collecting.add_argument("--bundle", type=Path, default=ROOT / "app/src-tauri/target/release/bundle")
    collecting.add_argument("--out", type=Path, required=True)
    writing = commands.add_parser("write")
    writing.add_argument("--tag", required=True)
    writing.add_argument("--notes", type=Path, help="the release's notes (Markdown)")
    writing.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    if args.command == "version":
        print(bundle_version())
    elif args.command == "collect":
        print(collect(args.system, args.bundle, args.out))
    else:
        notes = args.notes.read_text(encoding="utf-8") if args.notes else ""
        data = manifest(args.tag, args.folder, notes)
        path = args.folder / appupdate.MANIFEST
        with path.open("w", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(data, indent=1) + "\n")
        print(f"{path}: {', '.join(data['platforms'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

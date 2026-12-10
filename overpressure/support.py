# SPDX-License-Identifier: Unlicense
"""Logs for a bug report, in one zip: the installer's records and the headset's own, this computer's identifiers masked.

    overpressure support-bundle FILE

The zip holds about.txt (this overpressure, the headset's release, this computer's system), the installer's
records of the headset under installer/ (out/install/<codename>/: each step's log and every workflow's state),
the logs of the evidence folders those name under evidence/ (where a stopped step's programs say why), and
what the headset adds under headset/ (Headset.support_files: its own logs, its device's bundle). Every text
file is masked: the values of the serial settings (recorded, a developer's .env, the environment), what the
headset names (Headset.support_masks) and this computer's home folder; a binary file goes in as it is (a
headset's own bundle masks itself). Nothing is sent anywhere: the owner reads the file and attaches it to a bug report.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import platform
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

from . import REPO, catalogue, install, linux, localconfig, version
from .headset import manifest

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .headset import Headset

#: The window's button, and how a headset's texts point at it (the window's words stay here, as backup's do).
SAVE_LABEL = "Save logs\N{HORIZONTAL ELLIPSIS}"
HOW_TO_SAVE = f"{SAVE_LABEL} in the window writes them into one file (overpressure support-bundle FILE)"
SUFFIX = ".zip"
#: What a masked value becomes.
SERIAL, HOME = "<serial>", "~"
#: A shorter value is not masked: it would match all over the logs and says nothing about the headset.
SHORTEST = 6
#: How a step's log names the folder with its evidence (a headset's cycle: the programs it ran, their own logs).
EVIDENCE = "evidence:"
#: What of an evidence folder goes in: its logs and records, not the images and readbacks beside them; the newest
#: folders the logs name, at most this many, and each file at most this big.
EVIDENCE_FILES = (".log", ".json", ".txt")
EVIDENCE_FOLDERS = 5
EVIDENCE_BYTES = 2 << 20


def identifiers(env: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """Return what to mask in the logs and what it becomes: the serial settings' values and the home folder."""
    try:
        settings = localconfig.parse(env.read_text(encoding="utf-8"))
    except OSError:
        settings = {}
    found: dict[str, str] = {}
    for key, value in [*settings.items(), *environ.items()]:
        if "SERIAL" in key.upper() and len(value.strip()) >= SHORTEST:
            found[value.strip()] = SERIAL
    home = str(Path.home())
    if len(home) >= SHORTEST:
        found[home] = HOME
        found[home.replace("\\", "/")] = HOME
    return found


def mask(text: str, found: Mapping[str, str]) -> str:
    """Return @p text with every value of @p found replaced by its mask, the longest first."""
    for value in sorted(found, key=len, reverse=True):
        text = text.replace(value, found[value])
    return text


def evidence_folders(logs: Path, out: Path) -> list[Path]:
    """Return the evidence folders the step logs under @p logs name, those in @p out only, the newest last.

    A step that stops says why in its own log, beside its evidence ("evidence: FOLDER"); the installer's log only
    names the failed program. A folder named elsewhere, or gone, is left out.
    """
    named: list[Path] = []
    for log in sorted(logs.rglob("*.log")) if logs.is_dir() else ():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            text = line.strip()
            if not text.startswith(EVIDENCE):
                continue
            folder = Path(text[len(EVIDENCE) :].strip()).expanduser()
            if folder.is_dir() and out.resolve() in folder.resolve().parents and folder not in named:
                named.append(folder)
    return sorted(named, key=lambda folder: folder.stat().st_mtime)[-EVIDENCE_FOLDERS:]


def copy_evidence(folders: list[Path], target: Path) -> None:
    """Copy each evidence folder's logs and records (EVIDENCE_FILES, up to EVIDENCE_BYTES each) under @p target."""
    for folder in folders:
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix in EVIDENCE_FILES and path.stat().st_size <= EVIDENCE_BYTES:
                copy = target / folder.name / path.relative_to(folder)
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, copy)


def headset_version(codename: str, root: Path) -> str:
    """Return the headset release in devices/CODENAME in the machine spelling, a preview's with its commit's time."""
    data = manifest(root / "devices" / codename)
    found = str(data.get("version", ""))
    if version.channel(found) == version.PREVIEW:
        found = version.preview_of(found, version.committed_at(str(data.get("date", ""))))
    commit = str(data.get("commit", ""))
    return found + (f", commit {commit[:12]}" if commit and not commit.startswith("$") else "")


def about(headset: Headset, root: Path) -> str:
    """Return the bundle's about.txt: this overpressure, the headset's release and build image, this system.

    Overpressure's version comes from its own code; @p root is the data folder, where the headsets are.
    """
    codename = headset.info.codename
    lines = [
        version.describe(),
        f"headset: {headset.info.name} ({codename}) {headset_version(codename, root) or 'version unknown'}",
        f"headset download: {catalogue.identity(codename, root) or 'not downloaded'}",
        f"build image: {linux.IMAGE}",
        f"installed with: {install.installed_release(codename) or 'no finished install on this computer'}",
        f"computer: {platform.platform()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
    ]
    return "\n".join(lines) + "\n"


def bundle(  # noqa: PLR0913  # the headset and the file; where things are keyword-only, for tests
    headset: Headset,
    target: Path,
    *,
    root: Path = REPO,
    records: Path = install.OUT,
    env: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    """Write the bundle of @p headset to @p target (a zip); return its members."""
    environ = os.environ if environ is None else environ
    # The serials the installer recorded count as the environment's: masked the same way.
    found = identifiers(
        env if env is not None else localconfig.ROOT / ".env",
        {**(localconfig.records(root) if env is None else {}), **environ},
    )
    unmasked = None
    try:
        found.update({value: text for value, text in headset.support_masks().items() if len(value) >= SHORTEST})
    except Exception as exc:  # noqa: BLE001  # the logs are still worth saving: the owner is told to read them
        unmasked = f"the headset's own identifiers could not be listed, so they are not masked: {exc}\n"
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        if unmasked is not None:
            (work / "unmasked.txt").write_text(unmasked, encoding="utf-8")
        (work / "about.txt").write_text(about(headset, root), encoding="utf-8")
        logs = records / headset.info.codename
        if logs.is_dir():
            shutil.copytree(logs, work / "installer", ignore=shutil.ignore_patterns("*.lock"))
        copy_evidence(evidence_folders(logs, records.parent), work / "evidence")
        own = work / "headset"
        own.mkdir()
        try:
            headset.support_files(own)
        except Exception as exc:  # noqa: BLE001  # the installer's logs are worth sending without the headset's own
            (own / "error.txt").write_text(f"the headset's own files are missing: {exc}\n", encoding="utf-8")
        members = []
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(p for p in work.rglob("*") if p.is_file()):
                name = path.relative_to(work).as_posix()
                data = path.read_bytes()
                with contextlib.suppress(UnicodeDecodeError):  # a binary goes in as it is
                    data = mask(data.decode("utf-8"), found).encode("utf-8")
                archive.writestr(name, data)
                members.append(name)
    return members


def main(headset: Headset, argv: list[str]) -> int:
    """Write the support bundle to FILE and list what it holds."""
    parser = argparse.ArgumentParser(prog="overpressure support-bundle", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="the zip to write")
    args = parser.parse_args(argv)
    target = args.file if args.file.suffix else args.file.with_suffix(SUFFIX)
    print("Collecting the installer's logs and the headset's own", flush=True)
    try:
        members = bundle(headset, target)
    except OSError as exc:
        print(f"error: the logs could not be saved: {exc}", file=sys.stderr)
        return 1
    for name in members:
        print(f"  {name}")
    print("Your headset's serial numbers and other identifiers and your home folder are masked; read it first.")
    print(f"Saved to {target}")
    return 0

# SPDX-License-Identifier: Unlicense
"""A Qualcomm Android headset's device commands: its identity, its backup over EDL and the writes back.

    overpressure --device CODENAME device probe|check-unlocked|verify-backup|backup|stage|restore-abl|restore-all ...

Each command that touches the headset previews by default; --execute operates on it, and only on the one its saved
identity names (--confirm-device). A headset's tooling derives its commands from DeviceCommands: its identity's
checks (read_identity), the properties its probe reads, and its own commands (its unlock, say).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from . import android, process, qualcomm
from .android import run
from .backup import digest, partition_names, save_new, verified_backup, verified_backup_shown
from .fastboot import Fastboot
from .qualcomm import DumpProgress, backup_commands, capture_backup, chip_id, edl_command, write_verified

if TYPE_CHECKING:
    from .localconfig import DeviceSettings

#: How long the headset has to leave fastboot once told to restart into it, then to be back there.
LEAVE_FASTBOOT_SECONDS, BACK_IN_FASTBOOT_SECONDS = 30, 120
#: The time the bootloader's waits use; tests replace it.
CLOCK: process.Timing = process.Clock()


def confirm(args: argparse.Namespace, identity: dict) -> None:
    """Refuse to execute unless --confirm-device names the identity's serial."""
    if args.execute and args.confirm_device != identity["serial"]:
        msg = "Execution requires --confirm-device matching the saved ADB serial"
        raise ValueError(msg)


def restart_bootloader(fastboot: str, serial: str) -> None:
    """Restart the headset into its bootloader and wait for its new session (macOS: Fastboot.restart_bootloader).

    A restart too quick to be seen leaving goes on after the bound: a check at the end still decides. One that does
    not come back ends there with nothing more sent.
    """
    headset = Fastboot(fastboot, serial, lambda argv, timeout: run(argv, timeout=int(timeout)))
    try:
        seen = headset.restart_bootloader(CLOCK, LEAVE_FASTBOOT_SECONDS, BACK_IN_FASTBOOT_SECONDS)
    except RuntimeError as exc:
        msg = (
            f"The headset did not come back to its bootloader within {BACK_IN_FASTBOOT_SECONDS} s of the restart; "
            f"nothing more was sent to it ({exc})"
        )
        raise ValueError(msg) from exc
    if not seen:
        print(f"the headset was not seen leaving fastboot within {LEAVE_FASTBOOT_SECONDS} s", file=sys.stderr)


def unlock_step(fastboot: str, serial: str, command: list[str]) -> None:
    """Run one fastboot command of an unlock; a flashing command refused as done already counts.

    A headset unlocked before refuses the unlock with "Device already : unlocked!". The check after the
    bootloader's restart still decides.
    """
    try:
        run([fastboot, "-s", serial, *command], timeout=120)
    except ValueError as exc:
        if command[0] != "flashing" or not re.search(r"already\s*:?\s*unlocked", str(exc), re.IGNORECASE):
            raise
        print(f"{' '.join(command)}: the headset is unlocked already", file=sys.stderr)


def run_dump(command: list[str], timeout: int = 60) -> str:
    """Run an EDL dump as android.run does, the partition it reads shown as it goes (qualcomm.DumpProgress).

    A failed one raises process.CommandFailed, whose whole output the backup's edl.log takes (capture_backup).
    """
    print(">> " + subprocess.list2cmdline(command), file=sys.stderr)
    try:
        output = process.run_streamed(command, timeout, DumpProgress())
    except process.CommandFailed:
        raise
    except RuntimeError as exc:
        raise process.CommandFailed(str(exc), "") from exc
    # macOS' libusb warns about transfers its caller retries and completes ("transfer error: timed out")
    if re.search(r"\b(?:FAILED|ERROR)\b", re.sub(r"(?m)^libusb: warning .*$", "", output), re.IGNORECASE):
        msg = f"Command failed: {output[-800:]}"
        raise process.CommandFailed(msg, output)
    return output


def image_arg(text: str) -> tuple[str, Path]:
    """Return restore-all's --image PARTITION=FILE as (partition, file)."""
    label, _, file = text.partition("=")
    if not label or not file:
        msg = f"--image takes PARTITION=FILE, not {text!r}"
        raise ValueError(msg)
    return label, Path(file)


def _turn_off(program: Path | str, loader: Path) -> bool:
    """Turn off an EDL device whose loader an earlier session started (Firehose's power off); tell whether it left.

    That loader names no serial, and on Linux it keeps running between sessions, so every later session meets it:
    only EDL mode entered afresh, by hand from off, names the serial again. Nothing is written. On Linux the loader
    powers off only once its last message is read (qualcomm.drain_until_gone).
    """
    try:
        run([str(a) for a in qualcomm.edl_ng(program, loader, "reset", "--mode", "Off")], 60)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return False
    return qualcomm.drain_until_gone(time)


def restore_all(args: argparse.Namespace, manifest: dict) -> None:
    """Write the whole verified backup back over EDL, each write read back (qualcomm.write_back); preview by default.

    Before any write, one read-only session at edl-ng's debug level names the serial, which must be
    @p args.edl_serial (the settings'), and each LUN's own size, which must be the backup's: a broken partition
    table does not change them. A device that names no serial runs an earlier session's loader: it is turned off
    (_turn_off), for EDL mode by hand. userdata and metadata get zeros at their start, the other partitions a
    backup leaves out stay as they are. The headset stays in EDL mode afterwards.
    """
    plan = qualcomm.write_back_plan(args.backup, manifest)
    images = dict(image_arg(text) for text in args.image or ())
    if images:  # the caller's own images in place of the backup's (a headset's debug start's boot image)
        plan = qualcomm.with_images(plan, images, args.work.resolve() / "images")
    size = sum(write.size for write in plan) / (1 << 30)
    program = android.executable(args.edl)
    if not args.execute:
        for write in plan:
            image = write.image or f"zeros:{write.size}"
            words = ["write-sector", str(write.start), str(image), "--lun", str(write.lun)]
            print(subprocess.list2cmdline([str(a) for a in qualcomm.edl_ng(program, args.loader, *words)]))
        print(f"{len(plan)} writes, {size:.2f} GiB, each read back and compared (preview: nothing was written)")
        return
    if args.edl_backend != "edl-ng":
        msg = "restore-all writes through edl-ng: pass --edl-backend edl-ng"
        raise ValueError(msg)
    if not args.edl_serial:
        msg = "restore-all needs --edl-serial (the settings' EDL serial): only that headset may be written"
        raise ValueError(msg)
    work, backup_folder = args.work.resolve(), args.backup.resolve()
    if work == backup_folder or backup_folder in work.parents:
        msg = "--work must lie outside the backup, which stays as it is"
        raise ValueError(msg)
    output = run([str(a) for a in qualcomm.edl_ng(program, args.loader, "--loglevel", "Debug", "printgpt")], 300)
    if not qualcomm.serial_shown(output):
        if _turn_off(program, args.loader):
            msg = (
                "the EDL device ran an earlier session's loader, which names no serial: nothing was written; it is "
                "turned off now: hold both volume buttons while plugging in USB, and run this again"
            )
        else:
            msg = (
                "the EDL device runs an earlier session's loader and names no serial: nothing was written; power the "
                "headset off (power key held 10 s), then hold both volume buttons while plugging in USB, and run this "
                "again"
            )
        raise RuntimeError(msg)
    qualcomm.check_edl_serial(output, args.edl_serial)
    backup = {lun: qualcomm.backup_lun_sectors(args.backup, lun) for lun in manifest["luns"]}
    qualcomm.check_storage(backup, qualcomm.storage_sectors(output))
    qualcomm.write_back(
        plan, program, args.loader, args.work, lambda argv, timeout: run([str(a) for a in argv], int(timeout))
    )
    print(f"Wrote {len(plan)} partitions ({size:.2f} GiB), each read back; the headset is in EDL mode, not reset.")


#: The command line's help: this module's own words.
DESCRIPTION = __doc__


class DeviceCommands:
    """The device command line: the generic commands, and a headset's own (add_own, run_own)."""

    prog = "overpressure device"
    description = DESCRIPTION
    #: The properties the probe reads besides the fingerprint and the OEM state, by the identity's key.
    MODEL_PROPERTIES: ClassVar[dict[str, str]] = {}
    #: Where the probe saves the identity by default.
    IDENTITY: ClassVar[Path] = Path("backup/device.json")
    #: The partitions stage and restore-abl may write over EDL (regular expressions).
    STAGE_PARTITIONS = r"(?:abl|devinfo)(?:_[ab])?"
    RESTORE_PARTITIONS = r"abl(?:_[ab])?"
    #: The commands that read the saved identity and the backup (the headset's own may add to them).
    WITH_IDENTITY: ClassVar[tuple[str, ...]] = ("backup", "stage", "restore-abl", "restore-all")

    # -- what a headset provides -------------------------------------------------------------------
    def settings(self) -> DeviceSettings:
        """Return the headset's settings (its tools)."""
        raise NotImplementedError

    def read_identity(self, path: Path) -> dict:
        """Read the saved identity and refuse another headset (the headset's own checks)."""
        identity = json.loads(path.read_text(encoding="utf-8"))
        if identity.get("schema") != 1 or not identity.get("serial"):
            msg = "Invalid device identity"
            raise ValueError(msg)
        chip_id(str(identity["chip_id"]))
        return identity

    def add_own(self, sub: argparse._SubParsersAction) -> None:
        """Add the headset's own commands to @p sub."""

    def run_own(self, args: argparse.Namespace, identity: dict | None) -> bool:  # noqa: ARG002  # a headset's own use them
        """Run one of the headset's own commands; tell whether it was one (@p identity: read for WITH_IDENTITY)."""
        return False

    # -- the command line ----------------------------------------------------------------------------
    def parser(self) -> argparse.ArgumentParser:
        """Return the device command line's parser."""
        ap = argparse.ArgumentParser(prog=self.prog, description=self.description)
        sub = ap.add_subparsers(dest="command", required=True)
        probe = sub.add_parser("probe", help="read the stock system's identity of the headset via ADB")
        probe.add_argument("--adb", help="adb to run (default: the settings' tool)")
        probe.add_argument("--serial")
        probe.add_argument("--output", type=Path, default=self.IDENTITY)
        check = sub.add_parser("check-unlocked", help="read fastboot unlock state; fail closed")
        check.add_argument("--fastboot", help="fastboot to run (default: the settings' tool)")
        check.add_argument("--serial")
        check.add_argument("--critical", action="store_true")
        verify = sub.add_parser("verify-backup")
        verify.add_argument("--backup", type=Path, required=True)
        for name in ("backup", "stage", "restore-abl", "restore-all"):
            p = sub.add_parser(name, help="preview by default; --execute operates on the headset")
            self.add_identity(p)
            p.add_argument(
                "--edl",
                help="the EDL client to run (default: edl-ng as the settings name it, the one overpressure tools "
                "fetches; edl for --edl-backend bkerler)",
            )
            p.add_argument("--edl-backend", choices=("bkerler", "edl-ng"), default="edl-ng")
            p.add_argument("--edl-script", help="alternative: path to bkerler/edl's top-level edl.py")
            p.add_argument("--edl-python", default=sys.executable, help="Python environment for --edl-script")
            p.add_argument("--loader", required=True, help="user-supplied compatible signed Firehose ELF")
            if name == "backup":
                p.add_argument(
                    "--include-userdata",
                    action="store_true",
                    help="full userdata partition, potentially hundreds of GB",
                )
                p.add_argument(
                    "--resume",
                    action="store_true",
                    help="go on with the unfinished backup in --backup: what it read whole is not read again",
                )
                p.add_argument(
                    "--edl-luns",
                    nargs="+",
                    type=int,
                    choices=range(8),
                    help="edl-ng only: all LUNs found by the device's printgpt scan",
                )
            if name in ("stage", "restore-abl"):
                p.add_argument("--partition", required=True, help="exact partition name from the captured GPT")
                p.add_argument("--readback", type=Path, required=True)
            if name == "restore-all":
                p.add_argument("--edl-serial", help="the headset's EDL serial (the settings'); needed with --execute")
                p.add_argument(
                    "--work",
                    type=Path,
                    default=Path("out/restore-all"),
                    help="where each write is read back, not the backup",
                )
                p.add_argument(
                    "--image",
                    action="append",
                    metavar="PARTITION=FILE",
                    help="FILE in place of the backup's image of PARTITION, padded to its size (a headset's first "
                    "start after the restore: PICO OS's debug start); repeatable",
                )
            if name == "stage":
                p.add_argument("--image", type=Path, required=True)
                p.add_argument("--sha256", required=True, help="expected image hash from your trusted source")
        self.add_own(sub)
        return ap

    @staticmethod
    def add_identity(p: argparse.ArgumentParser) -> None:
        """Add what a command that reads the saved identity and the backup takes."""
        p.add_argument("--identity", type=Path, required=True)
        p.add_argument("--backup", type=Path, required=True)
        p.add_argument("--execute", action="store_true")
        p.add_argument("--confirm-device", help="saved ADB serial; EDL physical identity must be checked manually")

    def default_tools(self, args: argparse.Namespace) -> None:
        """Fill an --adb, --fastboot or --edl not given with the settings' tool, as the installer runs it.

        The EDL client is edl-ng, the one overpressure tools fetches; bkerler/edl's is edl on PATH.
        """
        for tool in ("adb", "fastboot"):
            if hasattr(args, tool) and getattr(args, tool) is None:
                setattr(args, tool, self.settings().tool(tool))
        if hasattr(args, "edl") and args.edl is None:
            args.edl = str(self.settings().edl_program()) if args.edl_backend == "edl-ng" else "edl"

    @staticmethod
    def require_client(args: argparse.Namespace) -> None:
        """Refuse a run whose EDL client is not there, by name and with the fix, before anything is made or read."""
        if args.edl_script:
            return  # bkerler/edl's script through --edl-python, which runs this
        program = android.executable(args.edl)
        if shutil.which(program) or Path(program).is_file():
            return
        fix = (
            "overpressure tools fetches edl-ng, or pass --edl PATH"
            if args.edl_backend == "edl-ng"
            else "install bkerler/edl, or pass --edl PATH"
        )
        msg = f"the EDL client {args.edl} is not there: {fix}"
        raise FileNotFoundError(msg)

    def dispatch(self, args: argparse.Namespace) -> None:  # noqa: C901, PLR0911, PLR0912, PLR0915  # one branch per command, as verified on hardware
        """Run one device command; previews unless --execute."""
        self.default_tools(args)
        if args.command not in self.WITH_IDENTITY and self.run_own(args, None):
            return
        if args.command == "probe":
            serial = android.select_device(args.adb, args.serial, run)
            base = [args.adb, "-s", serial, "shell"]
            identity = {
                "schema": 1,
                "serial": serial,
                "fingerprint": run([*base, "getprop", "ro.build.fingerprint"]),
                "oem_state": run([*base, "getprop", "ro.oem.state"]),
                "chip_id": chip_id(run([*base, "cat", "/sys/devices/soc0/serial_number"])),
                **{key: run([*base, "getprop", prop]) for key, prop in self.MODEL_PROPERTIES.items()},
            }
            save_new(args.output, identity)
            print(f"Saved {args.output}; use 'overpressure match' with fingerprint and oem_state")
            return
        if args.command == "check-unlocked":
            serial = android.select_device(args.fastboot, args.serial, run)
            android.check_unlock(args.fastboot, serial, critical=args.critical, runner=run)
            return
        if args.command == "verify-backup":
            manifest = verified_backup_shown(args.backup)
            print(f"Verified {len(manifest['files'])} files for {manifest['identity']['serial']}")
            return

        identity = self.read_identity(args.identity)
        confirm(args, identity)
        if getattr(args, "execute", False) and hasattr(args, "edl"):
            self.require_client(args)
        if args.command == "backup":
            # What a stopped edl-ng backup of this headset already read whole: skipped, so it goes on from there.
            done = {lun: qualcomm.dumped(args.backup, lun) for lun in args.edl_luns or []} if args.resume else {}
            commands = backup_commands(args, done)
            if not args.execute:
                for command in commands:
                    print(subprocess.list2cmdline(command))
                return
            capture_backup(
                args.backup,
                commands,
                identity,
                backend=args.edl_backend,
                luns=args.edl_luns,
                include_userdata=args.include_userdata,
                runner=run_dump,
                resume=args.resume,
            )
            print("Backup captured. Run verify-backup and retain an independent copy before modifying the device.")
            return

        manifest = verified_backup(args.backup)
        if manifest["identity"] != identity:
            msg = "Backup belongs to a different identity record"
            raise ValueError(msg)
        if self.run_own(args, identity):
            return
        if args.command in ("stage", "restore-abl"):
            allowed = self.RESTORE_PARTITIONS if args.command == "restore-abl" else self.STAGE_PARTITIONS
            if not re.fullmatch(allowed, args.partition):
                msg = "Only explicit ABL/devinfo partition names are accepted"
                raise ValueError(msg)
            matches = partition_names(manifest, args.partition)
            if len(matches) != 1:
                msg = "Partition must have exactly one matching verified backup image"
                raise ValueError(msg)
            original = args.backup / matches[0]
            image = args.image if args.command == "stage" else original
            image = image.resolve()
            info = digest(image)
            if info["size"] > original.stat().st_size:
                msg = "Image exceeds backed-up partition size"
                raise ValueError(msg)
            if args.command == "stage" and info["sha256"] != args.sha256.lower():
                msg = "Engineering image SHA-256 does not match supplied value"
                raise ValueError(msg)
            command = edl_command(args, "w", args.partition, str(image))
            if not args.execute:
                print(subprocess.list2cmdline(command))
                return
            write_verified(
                command,
                lambda path: edl_command(args, "r", args.partition, path),
                image,
                readback=args.readback,
                backup=args.backup,
                runner=run,
            )
            print("Image bytes verified by EDL readback; no reboot performed.")
            return
        if args.command == "restore-all":
            restore_all(args, manifest)

    def main(self, argv: list[str] | None = None) -> int:
        """Run the device command line; errors end in a message and exit code 1."""
        args = self.parser().parse_args(argv)
        try:
            self.dispatch(args)
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            RuntimeError,  # restore-all: another headset, a stale session, a readback that differs
            ET.ParseError,
            subprocess.TimeoutExpired,
            process.CommandFailed,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0

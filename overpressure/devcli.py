# SPDX-License-Identifier: Unlicense
"""A headset's development loop on the command line: overpressure's recovery client by hand.

    overpressure --device CODENAME dev image|flash|connect|recovery|install|normal|installed|reboot|edl|restore ...

  image              the recovery image for recovery and the test boot image, in the work folder
  flash              write the recovery image to recovery (fastboot) and start it
  connect            log in to overpressure's recovery
  recovery           into overpressure's recovery, until normal
  install            the headset builds its system and installs it: boot, super, data; starts it (--packages DIR:
                     with the changed recipes of that checkout of overpressure/packages; --only build|start: one
                     half, the system into super or the rest from that build)
  normal             from overpressure's recovery into the installed system
  installed          connect to the running installed system
  reboot             what misc and boot select, also from fastboot
  edl                into EDL mode from the maker's system, overpressure's recovery or the installed system
  restore            back to the stock system from the backup: system, boot, recovery, fresh data
  restore-partition  one partition from the backup
  ssh COMMAND...     run a command on the headset

A headset's tooling derives its command line from DevCommands: its client (make) and its
own commands (add_own, run_own; before_headset for one that needs no headset).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .headset import FLAVOURS
from .recovery import BUILD_ONLY, RESTORABLE, RESTORE_PARTS, START_ONLY

if TYPE_CHECKING:
    from .recovery import Recovery


#: The command line's help: this module's own words.
DESCRIPTION = __doc__


class DevCommands:
    """The development loop's command line: the generic commands, and a headset's own."""

    prog = "overpressure dev"
    description = DESCRIPTION
    #: The commands that take no arguments and are the client's method of that name (dashes: underscores).
    PLAIN: tuple[str, ...] = ("image", "flash", "connect", "reboot", "normal", "recovery", "installed")

    # -- what a headset provides -------------------------------------------------------------------
    def make(self) -> Recovery:
        """Return the headset's recovery client, with its settings."""
        raise NotImplementedError

    def add_own(self, sub: argparse._SubParsersAction) -> None:
        """Add the headset's own commands to @p sub."""

    def before_headset(self, args: argparse.Namespace) -> int | None:  # noqa: ARG002  # a headset's own use them
        """Run one of the headset's own commands that needs no headset; None when it is none."""
        return None

    def run_own(self, dev: Recovery, args: argparse.Namespace) -> int | None:  # noqa: ARG002  # a headset's own use them
        """Run one of the headset's own commands; None when it is none."""
        return None

    # -- the command line ----------------------------------------------------------------------------
    def parser(self) -> argparse.ArgumentParser:
        """Return the command line's parser."""
        ap = argparse.ArgumentParser(
            prog=self.prog, description=self.description, formatter_class=argparse.RawDescriptionHelpFormatter
        )
        sub = ap.add_subparsers(dest="command", required=True)
        for name in (*self.PLAIN, "edl"):
            sub.add_parser(name)
        inst = sub.add_parser("install")
        inst.add_argument("--format-data", action="store_true", help="format userdata even if it holds data")
        inst.add_argument("--boot", type=Path, help="the boot image to install instead of the kernel's")
        inst.add_argument(
            "--packages",
            type=Path,
            metavar="DIR",
            help="a checkout of overpressure/packages, whose changed recipes the headset builds",
        )
        inst.add_argument(
            "--download-on-headset",
            action="store_true",
            help="send none of this computer's downloads: the headset downloads everything through its connection",
        )
        inst.add_argument(
            "--only",
            choices=(BUILD_ONLY, START_ONLY),
            help="one half: build the system into super, or go on from that build (boot image, keys, start)",
        )
        inst.add_argument(
            "--flavour",
            choices=sorted(k for k, f in FLAVOURS.items() if f.available),
            help="the system to build (default: the one this computer installed last, else steamos)",
        )
        restore = sub.add_parser(
            "restore", help="back to the stock system from the backup: system, boot, recovery, data"
        )
        restore.add_argument(
            "--installed",
            action="store_true",
            help="the system is installed, also where this computer did not record it",
        )
        restore.add_argument(
            "--only",
            choices=RESTORE_PARTS,
            help="one part of an installed system's restore, the headset in overpressure's recovery (recovery: or in "
            "fastboot)",
        )
        restore.add_argument(
            "--debug-start",
            action="store_true",
            help="the stock system's first start with USB debugging on, where the headset has one (its boot image "
            "goes back with the restore's last step)",
        )
        restore_part = sub.add_parser("restore-partition")
        restore_part.add_argument("partition", choices=RESTORABLE)
        restore_part.add_argument("--no-reboot", action="store_true")
        shell = sub.add_parser("ssh")
        shell.add_argument("words", nargs="+")
        staged = sub.add_parser(
            "stage-update", help="stage a release's signed update on the installed system, as its updater does"
        )
        staged.add_argument("update", type=Path, help="the release's CODENAME-VERSION.update.tar")
        staged.add_argument("--request", action="store_true", help="the recovery's next start installs it")
        self.add_own(sub)
        return ap

    def dispatch(self, dev: Recovery, args: argparse.Namespace) -> int:
        """Run one command on @p dev; return its exit status."""
        own = self.run_own(dev, args)
        if own is not None:
            return own
        if args.command == "install":
            dev.install(
                format_data=args.format_data,
                boot=args.boot,
                packages=args.packages,
                send_downloads=not args.download_on_headset,
                only=args.only or "",
                flavour=args.flavour or "",
            )
        elif args.command == "restore":
            dev.restore(installed=args.installed, only=args.only, debug_start=args.debug_start)
        elif args.command == "restore-partition":
            dev.restore_partition(args.partition, reboot=not args.no_reboot)
        elif args.command == "ssh":
            print(dev.ssh(" ".join(args.words), 600, check=False))
        elif args.command == "stage-update":
            dev.stage_update(args.update, request=args.request)
        elif args.command == "edl":
            dev.to_edl()
            print("the headset is in EDL mode; edl-ng's reset or a long press of the power key starts it again")
        else:
            getattr(dev, args.command.replace("-", "_"))()
        return 0

    def main(self, argv: list[str] | None = None) -> int:
        """Run the command line; errors end in a message and exit code 1."""
        args = self.parser().parse_args(argv)
        early = self.before_headset(args)
        if early is not None:
            return early
        try:
            return self.dispatch(self.make(), args)
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

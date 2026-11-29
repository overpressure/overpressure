# SPDX-License-Identifier: Unlicense
"""A Qualcomm Android headset's adb and EDL steps (since 1.16): the executor's side of its maker's system and EDL mode.

Into EDL mode from the maker's system (adb), edl-ng sessions with the headset's loader (their output in a log),
the device identified by its serial before anything is written, a stale session freed and entered afresh, the reset
back into the maker's system and the wait until it has booted, adb's server released for fastboot, and the backup's
partitions. A headset's class derives from QualcommHeadset and names its USB modes, its maker's system and what it
waits for before leaving it (before_leaving_stock).
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, ClassVar, TypeVar

from . import android, qualcomm, usbaccess
from . import backup as backups
from .process import run, until

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from .localconfig import DeviceSettings
    from .process import Timing
    from .usbaccess import UsbMode

T = TypeVar("T")
#: How long a just-started adb server may list no device before none counts (adb_devices).
ADB_LIST_SECONDS = 5


class QualcommHeadset[S: DeviceSettings]:
    """Waits and adb/EDL steps of a Qualcomm Android headset; the headset's class names its modes and words."""

    #: Its USB modes, and the ones adb and fastboot use (a tool that meets one this user may not open says how).
    usb_modes: ClassVar[Sequence[UsbMode]] = ()
    adb_mode: ClassVar[UsbMode | None] = None
    fastboot_mode: ClassVar[UsbMode | None] = None
    #: Its maker's system in words, and the way out of a stale EDL session.
    STOCK: ClassVar[str] = "the stock system"
    EDL_RESTART: ClassVar[str] = "Hold the power button until the headset restarts, then start this again."

    def tool_modes(self) -> dict[str, UsbMode]:
        """Return the USB mode each tool opens, as usbaccess.guard takes them."""
        modes = {"adb": self.adb_mode, "fastboot": self.fastboot_mode}
        return {tool: mode for tool, mode in modes.items() if mode is not None}

    def before_leaving_stock(self) -> None:
        """Wait until the maker's system may be left (a headset's own: its MCU, say)."""

    def __init__(
        self,
        settings: S,
        folder: Path,
        runner: Callable[..., str] = run,
        clock: Timing = time,
        edl_count: Callable[[], int] = qualcomm.edl_devices,
    ) -> None:
        """Work on the headset @p settings name, with evidence in @p folder; tests pass fakes."""
        self.s = settings
        self.folder = folder
        # adb and fastboot meeting a device Linux does not let this user open: NoAccessError with the fix.
        self.run = usbaccess.guard(runner, self.usb_modes, self.tool_modes(), clock)
        self.clock = clock
        self.edl_count = edl_count
        self.usb_reader: Callable[[], bool] | None = None  #: tests: what reads the EDL device's pipe
        self.stale_reader: Callable[[], int] | None = None  #: tests: what reads a broken session's leftovers

    def until(self, name: str, seconds: float, operation: Callable[[], T]) -> T:
        """Retry @p operation until it succeeds, for at most @p seconds."""
        return until(name, seconds, operation, self.clock)

    def wait_stock(self, seconds: float = 300) -> str:
        """Wait until the maker's system has finished booting; return its build fingerprint."""
        return android.wait_booted(
            self.s.tool("adb"), self.s.adb_serial, self.run, self.clock, seconds=seconds, system=self.STOCK
        )

    def enter_edl(self) -> None:
        """Bring the headset from the maker's system to EDL, unless it is the one EDL device already.

        The maker's system is left only once the headset allows it (before_leaving_stock).
        """
        if self.edl_count() != 1:
            self.before_leaving_stock()
        qualcomm.enter_edl(
            self.s.tool("adb"), self.s.adb_serial, self.run, self.clock, edl_count=self.edl_count, modes=self.usb_modes
        )

    def edl(self, *words: str | Path, log: str, timeout: float = 600) -> str:
        """Run edl-ng with the headset's loader; its output goes to @p log.log in the evidence folder.

        A device that does not answer (a stale EDL session) fails in plain words, with the way out.
        """
        path = self.folder / f"{log}.log"
        try:
            return self.run(qualcomm.edl_ng(self.s.edl_program(), self.s.path("loader"), *words), timeout, log=path)
        except RuntimeError as exc:
            try:
                output = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                output = ""
            if qualcomm.unanswered(output + str(exc)):
                msg = f"{qualcomm.NO_ANSWER} Nothing was written to it. {self.EDL_RESTART}"
                raise RuntimeError(msg) from exc
            raise

    def reset_to_stock(self, log: str) -> str:
        """Reset from EDL (edl-ng's plain reset mode), then wait for the maker's system.

        Once the headset stayed off after the final reset, with nothing on USB, and only a hard
        reset by the user brought the maker's system back: the cycle then stops and says so instead of
        retrying anything.
        """
        self.edl("reset", "--mode", "Reset", log=log)
        self.drain()  # Linux: the loader resets only once its last message is read
        try:
            return self.wait_stock()
        except RuntimeError as exc:
            where = "still in EDL" if self.edl_count() else "no ADB or EDL device"
            msg = (
                f"{self.STOCK} did not come up after the EDL reset ({where}): hard reset needed; "
                "hold the power button until the headset restarts, nothing is retried"
            )
            raise RuntimeError(msg) from exc

    def release_adb(self) -> None:
        """Stop the adb server (not on Windows), so that fastboot reaches the headset.

        It starts with the first adb command and keeps running; on Linux it can keep hold of the
        headset when it comes back in fastboot mode, and fastboot then does not list it (root's
        fastboot does). The next adb command starts it again; Windows' drivers keep the two apart.
        """
        android.release_usb(self.s.tool("adb"), lambda argv: self.run(argv, 15, check=False))

    def drain(self) -> None:
        """After a power command, read the headset's USB pipe until it leaves (qualcomm.drain_until_gone)."""
        qualcomm.drain_until_gone(self.clock, reader=self.usb_reader)

    def check_edl_serial(self, output: str) -> None:
        """edl-ng reports the device serial when it connects: only the configured headset may be written."""
        qualcomm.check_edl_serial(output, self.s.edl_serial)

    def identify(self) -> None:
        """Identify the EDL device in a read-only session before anything is written: only the configured headset.

        A headset that still runs the Firehose loader of an earlier session names no serial, and one whose
        earlier session broke mid-transfer answers nothing useful (edl-ng's writes time out, its answers arrive
        garbled, or it finds no mode at all): either is freed and enters EDL mode afresh (free_edl, no storage
        written), then identified again. The sessions that follow in the same step need no check.
        """
        try:
            output = self.edl("printgpt", log="edl-identify", timeout=120)
        except RuntimeError as exc:
            try:  # edl-ng's output went to its log; the error may only name it
                logged = (self.folder / "edl-identify.log").read_text(encoding="utf-8", errors="replace")
            except OSError:
                logged = ""
            text = qualcomm.failed_output(exc) + logged
            if not (qualcomm.link_lost(text) or qualcomm.unanswered(text)):
                raise
            print("   the EDL device does not answer a new session: freeing its loader", flush=True)
            output = ""
        if not qualcomm.serial_shown(output):
            print("   entering EDL mode afresh, from the system that starts", flush=True)
            self.free_edl("edl-free")
            output = self.edl("printgpt", log="edl-identify-again", timeout=120)
        self.check_edl_serial(output)

    def free_edl(self, log: str) -> None:
        """Free the EDL device's loader and enter EDL mode afresh from what starts; nothing is written to storage.

        What the loader still sends is read first, then it restarts normally (qualcomm.unstick, overpressure 1.12;
        before, the restart alone): its restart into a fresh EDL session is acknowledged but left undone after a
        session. What starts takes it to EDL mode again (again_in_edl: the maker's system through adb;
        maintenance.QualcommMaintenance's also our own systems), where the first session names the serial. A device
        that takes no restart (no loader runs: its greeting has passed) needs the power button.
        """
        program, loader = self.s.edl_program(), self.s.path("loader")

        def runner(argv: list[str | Path], timeout: float) -> str:
            return self.run(argv, timeout, log=self.folder / f"{log}.log")

        unstick = getattr(qualcomm, "unstick", None)
        try:
            if unstick is None:
                runner(qualcomm.reboot_argv(program, loader), 60)
            else:
                read = unstick(
                    program,
                    loader,
                    runner,
                    self.clock,
                    **({"read": self.stale_reader} if self.stale_reader is not None else {}),
                )
                if read:
                    print(f"   read {read} bytes the loader still sent", flush=True)
        except RuntimeError as exc:
            msg = f"{qualcomm.NO_ANSWER} Nothing was written to it. {self.EDL_RESTART}"
            raise RuntimeError(msg) from exc
        self.drain()  # Linux: the loader restarts only once its last message is read

        def gone() -> None:
            if self.edl_count():
                msg = "the headset is still in EDL mode"
                raise RuntimeError(msg)

        self.until("the headset to leave EDL mode", qualcomm.RESTART_SECONDS, gone)
        self.again_in_edl()
        usbaccess.require(qualcomm.EDL_MODE, self.usb_modes, self.clock)

    def again_in_edl(self) -> None:
        """Enter EDL mode again after free_edl's normal restart: from the maker's system, through adb (enter_edl)."""
        self.wait_stock()
        self.enter_edl()

    def identity_chip(self) -> int | None:
        """Return the SoC ID the headset's identity record holds, None without a readable one."""
        try:
            return qualcomm.chip_id(str(json.loads(self.s.path("identity").read_text(encoding="utf-8"))["chip_id"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def adb_devices(self) -> list[str]:
        """Return the serials adb lists ready ("device"), oldest first as adb lists them.

        On Linux and macOS the fastboot check stops adb's server (release_adb); the next adb command starts a new
        one, which lists no device in its first moments. An empty list is only taken as such after a few seconds.
        """
        adb = self.s.tool("adb")
        deadline = self.clock.monotonic() + ADB_LIST_SECONDS
        while True:
            output = self.run([adb, "devices"], 15, check=False)
            serials = list(android.device_rows(output, ("device",)))
            if serials or self.clock.monotonic() >= deadline:
                return serials
            self.clock.sleep(1)

    def stock_booted(self) -> str:
        """Return the maker's system's build fingerprint once it has booted on this headset; raise while not (one look).

        The headset is the adb device whose SoC ID is its identity's, whatever its serial: under another bootloader the
        maker's system may report another one, and another Android device on this computer is never taken for it.
        Without an identity record only the saved serial counts.
        """
        adb, saved = self.s.tool("adb"), self.s.adb_serial
        chip = self.identity_chip()
        serials = self.adb_devices()
        for serial in sorted(serials, key=lambda s: s != saved):  # the saved serial first
            if chip is None and serial != saved:
                continue
            lines = self.run(
                [
                    adb,
                    "-s",
                    serial,
                    "shell",
                    "getprop sys.boot_completed; cat /sys/devices/soc0/serial_number; getprop ro.build.fingerprint",
                ],
                15,
                check=False,
            ).splitlines()
            try:
                soc = qualcomm.chip_id(lines[1]) if len(lines) > 1 else None
            except ValueError:
                soc = None
            if chip is not None and soc != chip:
                continue  # another device, or one that does not answer yet
            if not lines or lines[0].strip() != "1":
                break
            if serial != saved:
                # Not the serial itself: the logs mask only the serials .env names.
                print(
                    f"   {self.STOCK} answers with another adb serial than the saved one (its SoC ID matches)",
                    flush=True,
                )
            return lines[2].strip() if len(lines) > 2 else ""  # noqa: PLR2004  # the third line: the fingerprint
        msg = f"{self.STOCK} has not finished booting"
        raise RuntimeError(msg)

    def stock_partition(self, name: str) -> tuple[Path, dict]:
        """Return a partition's image in the backup and its manifest entry."""
        return backups.partition_image(self.s.path("backup"), name)

    def stock_boot(self) -> tuple[Path, dict]:
        """Return the stock boot image of the backup and its manifest entry."""
        return self.stock_partition("boot")

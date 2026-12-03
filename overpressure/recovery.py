# SPDX-License-Identifier: Unlicense
"""A headset's own systems over its USB link, and its moves between USB modes: the executor's side.

overpressure's runtime runs on the headset as overpressure's recovery (in recovery) and below its installed system;
overpressure-install is its writer there. This is the PC's side: SSH to either system, the waits for them, the
install (the boot image, the system image, the data partition, the keys, the stock system's files), the build on
the headset with this PC's downloads, the boot mode, the wipe of the way back. Modes moves the headset between the
bootloader (fastboot), its maker's system (adb), overpressure's recovery and the installed system.

A headset's tooling mixes them into its own class and names what is its own: a Profile (names and paths) and the
hooks below (how its identity is proven, its partitions' sizes, what it needs before leaving its maker's system).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, ClassVar, TypeVar, cast

from . import (
    CODE,
    android,
    avb,
    backup,
    bootimg,
    contract,
    edl,
    headset,
    install,
    power,
    prefetch,
    process,
    progress,
    qualcomm,
    recovery_ramdisk,
    ssh,
    update,
    usbaccess,
    web,
)
from .fastboot import NOT_IN_FASTBOOT
from .fastboot import flash as flash_image

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from .localconfig import DeviceSettings
    from .process import Timing
    from .usbaccess import UsbMode

T = TypeVar("T")

#: The port the headset's own systems take SSH on.
SSH_PORT = 22
#: What the headset echoes when it answers over SSH, and how long it may take to (a system that is still starting).
REACHED = "reachable"
REACH_SECONDS = 60.0
#: The headset runs our installed system: the maker's system and data are gone, a restore brings them back. Written
#: by an install, and by any login to the installed system (remember_installed), with the flavour it says it is: it
#: is this computer's note of what the headset showed, never what lets this computer upgrade or check it.
INSTALLED = "installed.json"
#: The installed image's flavour line (build-userspace.sh's version file); an image built before flavours has none.
FLAVOUR_LINE = "grep -h '^flavour=' /usr/share/*/version 2>/dev/null | head -n 1"
#: Written as an install's build starts, before it formats the data partition and writes the system
#: partition: a build that fails leaves the maker's system gone too, so a restore must bring all of it back.
BUILDING = "building.json"
#: The installed system's identity file (on the data partition, overpressure-install keys).
INSTALL_ID = "/etc/overpressure/install-id"
#: Command-line word naming the partition a recovery image was written for (overpressure.part=recovery).
PART_MARK = "overpressure.part="
#: This boot's random ID: a reboot is over once another one answers.
BOOT_ID = "/proc/sys/kernel/random/boot_id"
#: What the installed system shows: PID 1's name, its install ID and the SoC serial.
INSTALLED_PROOF = ("/proc/1/comm", INSTALL_ID, "/sys/devices/soc0/serial_number")
#: The start of an image that tells whether a partition may hold it (write_partition).
PREFIX_BYTES = 1 << 20
#: How long the headset's build may take, and the headset's loopback port where this PC's connection is meanwhile:
#: a SOCKS proxy (ssh -R).
BUILD_SECONDS = 7200
PROXY_PORT = 1080
#: What a headset's build downloads from, through this PC: the project's releases, Holo, the Frame's packages.
DOWNLOAD_HOSTS = (
    "https://github.com",
    "https://holo-packages.steamos.cloud",
    "https://steamdeck-packages.steamos.cloud",
)
#: The battery as overpressure's systems show it; below MIN_WRITE_PERCENT an install or a restore starts only on a
#: charging battery: a headset that switches off halfway is recoverable, the write is lost.
BATTERY = "/sys/class/power_supply/battery"
MIN_WRITE_PERCENT = 20
#: The recovery image a headset's image step makes in its work folder, and its record (recovery_sha256).
RECOVERY_IMAGE = "dev-recovery.img"
RECOVERY_RECORD = "dev-image.json"
#: Boot images written through fastboot: the recovery image to recovery, stock boot back.
BOOT_PARTITIONS = ("boot", "recovery")
#: Partitions written back from the backup through fastboot.
RESTORABLE = ("boot", "recovery", "misc")
#: The parts of an installed system's restore, in order, and the backup's images each writes.
RESTORE_PARTS = ("system", "data", "recovery")
RESTORE_IMAGES: dict[str, tuple[str, ...]] = {"system": ("super", "boot"), "data": (), "recovery": ("recovery",)}
#: How long the headset has to show up in EDL mode after our system's restart into it, and why not.
EDL_SECONDS = 90.0
EDL_NOT_REACHED = (
    "the headset is not the one device in EDL mode: its kernel may not restart into it, or another EDL device is "
    "connected"
)
#: Seconds without an answer after a restart before the link gets what it needs once (link_retry).
LINK_RETRY_SECONDS = 60
#: How long a session waits for the headset's own writer, and how often it asks: the recovery menu's factory reset
#: or update holds it (overpressure-install busy), and every write of the PC's would be refused meanwhile.
WRITER_WAIT_SECONDS = 3600
WRITER_POLL_SECONDS = 10
#: The partition the system's file system goes to (overpressure-install's OP_SYSTEM_PART).
SYSTEM_PART = "super"
#: The parts of an install as its progress names them (progress.begin), for a task of these parts (Task.parts; the
#: window shows it as one task; a headset may run the halves as tasks of their own: BUILD_ONLY and
#: START_ONLY).
SEND, BUILD, START = 1, 2, 3
#: An install's halves (install's only): the system built into super, then the rest and its start.
BUILD_ONLY, START_ONLY = "build", "start"


def installed_flavour(work: Path) -> str:
    """Return the flavour the headset's installed system last showed, as the @p work folder records it (INSTALLED).

    An install recorded before flavours, and none at all, is SteamOS: an upgrade builds what is installed.
    """
    try:
        data = json.loads((work / INSTALLED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    flavour = data.get("flavour") if isinstance(data, dict) else None
    return flavour if isinstance(flavour, str) and flavour else headset.STEAMOS.key


def record_installed(work: Path, flavour: str) -> None:
    """Record in @p work that the headset's installed system answered, with the @p flavour it said it is (INSTALLED).

    An image built before flavours names none: SteamOS. What else the record holds (an install's build) stays.
    """
    try:
        record = json.loads((work / INSTALLED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    if not isinstance(record, dict):
        record = {}
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    record.update({"since": record.get("since") or now, "flavour": flavour or headset.STEAMOS.key})
    work.mkdir(parents=True, exist_ok=True)
    (work / INSTALLED).write_text(json.dumps(record) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Profile:
    """A headset's names and paths for its own systems: what overpressure's runtime holds as its values."""

    stock: str  #: its maker's system in words ("PICO OS")
    image_prefix: str  #: PREFIX in its userspace/build.sh: the label PREFIX-system, PREFIX-userspace.manifest.json
    headset_dir: str  #: its folder in the build tree, as the build reads it ("devices/phoenix")
    build_tree: tuple[str, ...]  #: what its build reads: overpressure's paths, then its own under headset_dir
    host: str = "172.16.42.1"  #: its address on the USB link (OP_IP)
    installer: str = "overpressure-install"  #: The recovery's writer
    reboot: str = "reboot"  #: The recovery's restart program (OP_REBOOT)
    session_unit: str = ""  #: unused: the build runs in overpressure's recovery only
    data_part: str = "userdata"
    data_label: str = "overpressure-data"
    wipe_parts: tuple[str, ...] = ("userdata", "metadata")  #: what the way back wipes
    run_id: str = "dev-loop"  #: the install ID it writes, as its recovery image's run
    download_hosts: tuple[str, ...] = DOWNLOAD_HOSTS

    @property
    def codename(self) -> str:
        """Return the headset's codename: its folder's name."""
        return self.headset_dir.rsplit("/", 1)[-1]

    @property
    def build_dir(self) -> str:
        """Return where the headset builds its own system: its data partition's /var/tmp."""
        return f"var/tmp/{self.image_prefix}-build"


class UnreachableError(RuntimeError, process.Final):
    """The headset answers over USB neither in its maker's system, in fastboot nor in its own; the message says why."""


def unanswered(stock: str, host: str, *, linux: bool | None = None) -> str:
    """Return why the headset cannot be restarted into fastboot, and what to check, in the owner's words."""
    text = (
        f"The headset answers neither in {stock}, in fastboot nor in its own system (SSH to {host}), so it cannot "
        "be restarted into fastboot. Check that it is on and plugged in, then try again."
    )
    if sys.platform == "linux" if linux is None else linux:
        text += " overpressure doctor names what this computer lacks for the headset's USB link."
    return text


#: Where an update is staged on the data partition, relative to its root (overpressure-install's UPDATE_DIR).
UPDATE_DIR = "var/lib/overpressure/update"


def tree_source(headset_dir: str, folder: Path, name: str) -> Path:
    """Return where the build tree's @p name is here: under @p headset_dir the headset's @p folder, else CODE.

    The app's engine keeps overpressure's files apart from the data root, which holds the headsets; in a checkout
    both are one folder. An install (Recovery.build_source) and a release's update (Headset.update_build) take the
    same files.
    """
    part = headset_dir + "/"
    return folder / name.removeprefix(part) if name.startswith(part) else CODE / name


def unreachable(urls: Sequence[str] = DOWNLOAD_HOSTS) -> list[str]:
    """Return the hosts of @p urls this PC gets no answer from, each with why."""
    found = []
    for url in urls:
        why = web.answers(url)
        if why:
            found.append(f"{url.split('//', 1)[1]} ({why})")
    return found


class _Counting:
    """A writable stream that counts what goes through it on a progress meter (the downloads sent)."""

    def __init__(self, sink: IO[bytes], meter: progress.Meter) -> None:
        """Count what is written to @p sink on @p meter."""
        self.sink = sink
        self.meter = meter

    def write(self, data: bytes) -> int:
        """Write @p data and count it."""
        written = self.sink.write(data)
        self.meter.add(len(data))
        return written

    def flush(self) -> None:
        """Flush the sink."""
        self.sink.flush()


class Modes[S: DeviceSettings]:
    """Moves between a headset's USB modes: its bootloader (fastboot), its maker's system (adb) and our own (SSH).

    The headset's class provides run, until, clock, s (DeviceSettings) and release_adb, and names its USB modes.
    """

    s: S
    clock: Timing
    #: Its USB modes (usbaccess), and the one of its bootloader.
    usb_modes: ClassVar[Sequence[UsbMode]] = ()
    fastboot_mode: ClassVar[UsbMode | None] = None
    profile: Profile

    def run(self, argv: list, timeout: float = 60, *, stdin: int | IO[bytes] | None = None, check: bool = True) -> str:
        """Run @p argv; return its output (the headset's class does)."""
        raise NotImplementedError

    def until(self, name: str, seconds: float, operation: Callable[[], T]) -> T:
        """Retry @p operation until it returns, for up to @p seconds (the headset's class does)."""
        raise NotImplementedError

    def release_adb(self) -> None:
        """Stop the adb server, which on Linux holds a headset in fastboot (the headset's class may)."""

    def before_leaving_stock(self) -> None:
        """Wait until the maker's system may be left, before its restart into the bootloader (a headset's own)."""

    def reach(self, seconds: float = REACH_SECONDS) -> None:
        """Return once the headset's own system answers (Recovery)."""
        raise NotImplementedError

    def ssh_reboot(self, command: str) -> None:
        """Restart the headset through its own system (Recovery)."""
        raise NotImplementedError

    def remember_installed(self) -> None:
        """Record what the headset's own system that answers now is, when it is the installed system (Recovery)."""

    def in_fastboot(self) -> bool:
        """Tell whether fastboot lists the configured headset now."""
        if not self.s.fastboot_serial:
            return False
        self.release_adb()
        return self.fastboot_listed()

    def fastboot_listed(self) -> bool:
        """Tell whether fastboot lists the headset now, by its whole serial.

        Without a known serial (.env has none before the install's unlock), the one device in fastboot
        is the headset, and its serial is learnt (learn_fastboot_serial); with none or several, it is not.
        """
        output = self.run([self.s.tool("fastboot"), "devices"], 30, check=False)
        rows = list(android.device_rows(output, ("fastboot",)))
        if self.s.fastboot_serial:
            return self.s.fastboot_serial in rows
        if len(rows) == 1:
            self.learn_fastboot_serial(rows[0])
            return True
        return False

    def start_from_fastboot(self) -> bool:
        """Start the headset's normal boot when it waits in fastboot; tell whether it did."""
        self.release_adb()
        if not self.fastboot_listed():
            return False
        self.fastboot("reboot")
        return True

    def learn_fastboot_serial(self, serial: str) -> None:
        """Take @p serial, the one device in fastboot, as the headset's; the installer also writes it to .env."""
        self.s.fastboot_serial = serial

    def fastboot(self, *words: str | Path, timeout: float = 60) -> str:
        """Run fastboot on the configured headset; return its output. Without its serial it refuses."""
        if not self.s.fastboot_serial:
            msg = "the headset's fastboot serial is not known: bring it into fastboot mode first"
            raise RuntimeError(msg)
        return self.run([self.s.tool("fastboot"), "-s", self.s.fastboot_serial, *words], timeout)

    def to_fastboot(self) -> None:
        """From the maker's system (ADB, once before_leaving_stock allows) or our own (SSH) into the bootloader.

        The headset in fastboot is found by its whole serial, or learnt as the one device there when .env
        has none yet (fastboot_listed).
        """
        denial = usbaccess.Denial(self.clock)

        def ready() -> None:
            listed = self.fastboot_listed()
            # fastboot leaves out a device it may not even read: Linux before udev grants it, or without a rule.
            denial.see(
                not listed and self.fastboot_mode is not None and bool(usbaccess.denied(self.fastboot_mode)),
                lambda: usbaccess.message(self.fastboot_mode, self.usb_modes) if self.fastboot_mode else "",
            )
            if not listed:
                raise RuntimeError(NOT_IN_FASTBOOT)

        self.release_adb()
        if self.fastboot_listed():
            return
        if self.fastboot_mode is not None and usbaccess.denied(self.fastboot_mode):  # in fastboot, not usable yet
            self.until("fastboot", 180, ready)
            return
        adb_rows = android.device_rows(self.run([self.s.tool("adb"), "devices"], 30, check=False), ("device",))
        maker = bool(self.s.adb_serial) and self.s.adb_serial in adb_rows
        # That look started the adb server again, which on Linux holds the headset in fastboot.
        self.release_adb()
        if maker:
            self.before_leaving_stock()
            self.run([self.s.tool("adb"), "-s", self.s.adb_serial, "reboot", "bootloader"], 30)
            self.release_adb()  # that command started the server again
        else:
            self.reach()
            self.remember_installed()  # what an upgrade builds again: the flavour the installed system says it is
            self.ssh_reboot(
                f"systemctl reboot --reboot-argument=bootloader 2>/dev/null || {self.profile.reboot} bootloader"
            )
        self.until("fastboot", 180, ready)


class Recovery[S: DeviceSettings](Modes[S]):
    """A headset's own systems over its USB link: SSH, the waits for them, the install, the build, the way back.

    The headset's class names its Profile and provides what is its own: how overpressure's recovery and its
    installed system prove they are this headset's (authenticate, same_headset), its partitions' sizes, its stock
    system's files (prepare_stock), what it checks before an install, and its build's commit and date.
    """

    work: Path  #: this computer's key, known hosts, images and records for the headset
    out: Path  #: the data root's out/: where the headset's build manifest goes

    # -- what a headset provides -------------------------------------------------------------
    def authenticate(self) -> None:
        """Refuse an SSH endpoint that is not overpressure's recovery on this headset; mark it authenticated."""
        raise NotImplementedError

    def same_headset(self, serial: str) -> bool:
        """Tell whether the SoC serial the installed system shows is this headset's."""
        raise NotImplementedError

    def partition_size(self, name: str) -> int:
        """Return the size of partition @p name, as the headset's backup has it."""
        raise NotImplementedError

    def prepare_stock(self) -> str:
        """Make the archive of the stock system's files (work/stock-files.tar.gz); return its manifest's SHA-256."""
        raise NotImplementedError

    def before_login(self) -> None:
        """Do what the recovery's link needs before a login (a headset's own, after a start)."""

    def link_retry(self) -> None:
        """Do what the link needs when nothing answered for a while after a restart (a headset's own)."""

    def check_before_install(self) -> None:
        """Refuse an install on what the headset's running recovery shows (a headset's own)."""

    def installed_started(self) -> None:
        """Record what the installed system that answers now was built from (a headset's own)."""

    def build_epoch(self) -> int:
        """Return the build's time, SOURCE_DATE_EPOCH (the headset's commit's)."""
        raise NotImplementedError

    def build_commit(self) -> str:
        """Return the headset's commit as the build records it."""
        raise NotImplementedError

    def headset_folder(self) -> Path:
        """Return the headset's folder on this computer (its tooling's parent): what Profile.headset_dir stands for."""
        raise NotImplementedError

    def build_source(self, name: str) -> Path:
        """Return where the build tree's NAME is here: the headset's in its folder, overpressure's in CODE.

        The app's engine keeps overpressure's files apart from the data root, which holds the headsets; in a checkout
        both are one folder.
        """
        return tree_source(self.profile.headset_dir, self.headset_folder(), name)

    def prefetch_cache(self) -> Path:
        """Return this computer's copy of the headset's downloads (prefetch), laid out as its build folder."""
        raise NotImplementedError

    def owner_key(self) -> tuple[Path | None, str]:
        """Return the owner's own public key file (None: none), and the settings key that names it."""
        own = self.s.path("ssh_public_key") if self.s.ssh_public_key else None
        return own, self.s.key("ssh_public_key")

    def recovery_ramdisk_image(self) -> Path:
        """Return the headset's recovery ramdisk image (the runtime on its stock kernel): what image() starts from."""
        raise NotImplementedError

    def with_kernel(self, recovery: bytes, stock_path: Path) -> bytes:  # noqa: ARG002  # a headset's own uses it
        """Return the recovery image @p recovery with the headset's own kernel for it; as it is by default.

        @p stock_path is the stock recovery partition's image in the backup.
        """
        return recovery

    def kernel_record(self) -> dict[str, str]:
        """Return what the recovery image's record says of its kernel (with_kernel's)."""
        return {}

    def stock_recovery(self) -> tuple[Path, bytes]:
        """Return the stock recovery partition's image from the backup, checked against its manifest."""
        folder = self.s.path("backup")
        if not (folder / "manifest.json").is_file():
            msg = backup.missing(folder, "the boot images are made from it")
            raise ValueError(msg)
        return backup.verified_partition(folder, "recovery")

    def authorize_fastboot(self) -> None:
        """Send the bootloader's per-session authorization for a write, where the headset's needs one."""

    def stock_partition(self, name: str) -> tuple[Path, dict]:
        """Return a partition's image in the backup and its manifest entry."""
        return backup.partition_image(self.s.path("backup"), name)

    def stock_boot(self) -> tuple[Path, dict]:
        """Return the stock boot image of the backup and its manifest entry."""
        return self.stock_partition("boot")

    def wait_stock(self, seconds: float = 300) -> str:
        """Wait until the maker's system has booted; return its build fingerprint (edl.QualcommHeadset)."""
        raise NotImplementedError

    def first_start_boot(self, stock: Path) -> Path:
        """Return the boot image of the stock system's debug start after a restore, made from its own @p stock one.

        The stock system's first start with USB debugging on, so that a restore goes on without the
        owner (restore --debug-start); the restore's last step writes @p stock back. None by default: ValueError.
        """
        msg = f"{self.profile.stock} has no debug start here ({stock.name} stays)"
        raise ValueError(msg)

    def enter_edl(self) -> None:
        """Bring the headset from the maker's system into EDL mode (edl.QualcommHeadset)."""
        raise NotImplementedError

    def edl_count(self) -> int:
        """Return how many EDL devices are on USB (edl.QualcommHeadset's)."""
        raise NotImplementedError

    # -- the executor ----------------------------------------------------------------------------
    def image(self) -> None:
        """Build the recovery image for recovery (dev-recovery.img) and the test boot image in the work folder."""
        source = self.recovery_ramdisk_image()
        if not source.exists():
            msg = f"missing {source}: build the headset's recovery ramdisk image first"
            raise ValueError(msg)
        key = self.work / "id_ed25519"
        if not key.exists():
            self.run([self.s.ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", key])
        # Long deadlines: the dev image waits for the next attempt instead of rebooting.
        info = recovery_ramdisk.prepare_image(
            source,
            self.work,
            self.profile.run_id,
            key.with_name("id_ed25519.pub").read_bytes(),
            connect_timeout=600,
            test_timeout=3600,
        )
        (self.work / "test-boot.img").replace(self.work / "dev-boot.img")
        # The same image for recovery, marked so the recovery can tell which partition started it.
        # Booting recovery, the ABL loads the device-tree overlay from the image itself
        # (recovery_dtbo); without one it falls back to fastboot. It comes from the headset's own stock
        # recovery in its EDL backup (as the recovery's boot image), the whole partition with its AVB footer,
        # so it stays private like the rest of out/dev.
        stock_path, stock = self.stock_recovery()
        dtbo = bootimg.parse(stock).recovery_dtbo
        if not dtbo:
            msg = "the stock recovery image has no recovery_dtbo"
            raise RuntimeError(msg)
        boot = bootimg.parse((self.work / "dev-boot.img").read_bytes())
        recovery = boot.with_cmdline(f"{boot.full_cmdline} {PART_MARK}recovery")
        recovery.recovery_dtbo = dtbo
        recovery = recovery.pack()
        if bootimg.parse(recovery).recovery_dtbo != dtbo:
            msg = "the recovery image failed validation"
            raise RuntimeError(msg)
        # recovery is a chained AVB partition: the whole partition, with stock's vbmeta behind it.
        recovery = avb.with_stock_vbmeta(stock, recovery)
        # The headset's kernel for overpressure's recovery, where it has one of its own (with_kernel).
        recovery = self.with_kernel(recovery, stock_path)
        (self.work / "dev-recovery.img").write_bytes(recovery)
        info["recovery_sha256"] = hashlib.sha256(recovery).hexdigest()
        info.update(self.kernel_record())
        (self.work / "dev-image.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        print(f"out/dev/dev-boot.img {info['boot_sha256']}")
        print(f"out/dev/dev-recovery.img {info['recovery_sha256']}")

    def ssh_argv(self, command: str) -> list:
        """Return the ssh command line that runs @p command on the headset.

        Every command renews the host contact: the dev image's maximum runtime counts from the
        last one (recovery-watch), so it ends abandoned sessions, not ones in use.
        """
        command = f"{{ cut -d. -f1 /proc/uptime > {contract.CONTACT}; }} 2>/dev/null; {command}"
        return ssh.argv(self.s.ssh, self.ssh_keys(), self.work / "known_hosts", f"root@{self.profile.host}", command)

    def ssh_keys(self) -> list[Path]:
        """Return the keys SSH offers: this computer's, then the owner's own private key that Settings names.

        The owner's key reaches the installed system of a headset another computer installed, where the owner's
        public key was enrolled. overpressure's recovery takes any computer on the cable, with or without a key.
        """
        own = self.s.path("ssh_private_key") if self.s.ssh_private_key else None
        return [self.work / "id_ed25519", *([own] if own is not None and own.is_file() else [])]

    def listens(self) -> bool:
        """Tell whether the headset's own system takes connections on its link.

        overpressure's recovery or the installed system, whichever computer installed it: no login, so nothing
        counts against this computer.
        """
        try:
            with socket.create_connection((self.profile.host, SSH_PORT), timeout=2):
                return True
        except OSError:
            return False

    def refuses_this_computer(self) -> bool:
        """Tell whether the headset's own system answers on its link but lets this computer in with none of its keys.

        Then another computer installed it, and its installed system runs: overpressure's recovery takes any computer
        on the cable (an empty root password, which ssh's batch mode logs in with), and the installed system the keys
        its install enrolled, the owner's own among them. The restore then reaches the recovery another way
        (roles.Roles.restore_start_recovery). One login: a refused one counts against this computer on the installed
        system (OpenSSH's PerSourcePenalties), which then refuses the next connections for a while.
        """
        if not self.listens():
            return False  # nothing of ours answers there: fastboot, EDL, the stock system or nothing
        return not self.answers()

    def ssh(
        self, command: str, timeout: float = 30, stdin: int | IO[bytes] | None = None, *, check: bool = True
    ) -> str:
        """Run @p command on the headset; return its output."""
        return self.run(self.ssh_argv(command), timeout, stdin=stdin, check=check)

    def ssh_reboot(self, command: str) -> None:
        """Run @p command, which restarts the headset; the USB link goes down with it.

        Whether ssh returns or runs out of time (a vanished link ends no connection on Linux) is
        the restart's own end: what comes next waits for the system that starts.
        """
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.ssh(command, 15, check=False)

    def answers(self) -> bool:
        """Tell whether the headset's own system (the recovery or the installed system) answers over SSH now."""
        (self.work / "known_hosts").unlink(missing_ok=True)  # each system has its own host key
        try:
            output = self.ssh(f"echo {REACHED}", 10, check=False)
        except subprocess.TimeoutExpired:
            return False
        return REACHED in output.split()

    def reach(self, seconds: float = REACH_SECONDS) -> None:
        """Return once the headset's own system answers over SSH, for a restart through it.

        A restart sent to a headset that does not answer is lost, and the wait for what comes next would run
        out without a word on why: raise UnreachableError, which says what to check.
        """
        end = self.clock.monotonic() + seconds
        while not self.answers():
            if self.clock.monotonic() >= end:
                raise UnreachableError(unanswered(self.profile.stock, self.profile.host))
            self.clock.sleep(2)

    def installed_running(self) -> bool:
        """Tell whether the installed system answers over SSH now: its PID 1 is systemd (the recovery's is not)."""
        (self.work / "known_hosts").unlink(missing_ok=True)  # each system has its own host key
        try:
            output = self.ssh("cat /proc/1/comm", 10, check=False)
        except subprocess.TimeoutExpired:
            return False
        return output.strip().splitlines()[-1:] == ["systemd"]

    def remember_installed(self) -> None:
        """Record the installed system that answers now (INSTALLED), with the flavour its image says it is.

        Any computer the installed system lets in may upgrade, check and restore it: what it runs is the headset's to
        say, not this computer's memory of an install. The overpressure's recovery that answers instead changes
        nothing here.
        """
        (self.work / "known_hosts").unlink(missing_ok=True)  # each system has its own host key
        try:
            lines = self.ssh(f"cat /proc/1/comm; {FLAVOUR_LINE}", 10, check=False).strip().splitlines()
        except subprocess.TimeoutExpired:
            return
        if lines[:1] != ["systemd"]:
            return
        flavour = next((line.removeprefix("flavour=") for line in lines[1:] if line.startswith("flavour=")), "")
        record_installed(self.work, flavour)

    def enrolled_keys(self) -> bytes:
        """Return the installed system's authorized_keys.

        This PC's key, and the owner's own when .env names one: the recovery adds them to the keys enrolled before
        (overpressure-install keys), and only these logins does the system take, on USB and on Wi-Fi
        (docs/internals/security.md).
        """
        this_pc = (self.work / "id_ed25519.pub").read_bytes()
        own = self.s.path("ssh_public_key") if self.s.ssh_public_key else None
        keys = ssh.authorized_keys(this_pc, own, self.s.key("ssh_public_key"))
        print(f"SSH: keys only; enrolled {len(keys.splitlines())} key(s), this PC's is {self.work / 'id_ed25519'}")
        return keys

    def write_keys(self) -> None:
        """Write the enrolled keys and the install ID to the data partition (the installer keys).

        The installed system reads them there: /root and /etc's changes live on the data
        partition. They are never in the system image or a boot image (docs/internals/security.md).
        """
        size = self.partition_size(self.profile.data_part)
        keys = self.enrolled_keys()
        with tempfile.TemporaryFile() as stream:
            stream.write(keys)
            stream.seek(0)
            output = self.ssh(
                f"{self.profile.installer} keys --size {size} --id {self.profile.run_id}", 60, stdin=stream
            )
        if output.splitlines()[-1:] != [f"keys {len(keys.splitlines())}"]:
            msg = "the headset did not confirm the keys"
            raise RuntimeError(msg)

    def write_stock(self, want: str | None = None) -> None:
        """Write the stock system's files to the data partition (the installer's stock) unless it holds them already.

        They come from the headset's own backup (prepare_stock, or @p want: the archive that made already):
        the system image holds none of them, and super's copy of the stock system is gone once the system image
        is written.
        """
        archive = self.work / "stock-files.tar.gz"
        want = want or self.prepare_stock()
        size = self.partition_size(self.profile.data_part)
        if self.ssh(f"{self.profile.installer} stock-hash --size {size}", 60).split()[-1:] == [want]:
            print(f"{self.profile.data_part} holds {self.profile.stock}'s files already", flush=True)
            return
        digest = backup.digest(archive)
        print(f"writing {self.profile.stock}'s files ({digest['size'] >> 20} MiB) to userdata", flush=True)
        with archive.open("rb") as stream:
            output = self.ssh(
                f"{self.profile.installer} stock --size {size} --bytes {digest['size']} --sha256 {digest['sha256']}",
                300,
                stdin=stream,
            )
        if output.splitlines()[-1:] != [f"stock {want}"]:
            msg = f"the headset did not confirm {self.profile.stock}'s files"
            raise RuntimeError(msg)

    def connect(self, *, flashed: bool = True) -> str:
        """Log in to the running recovery; return the partition it started from, checked by readback.

        @p flashed: right after a flash, a partition that does not hold out/dev's image is a failed
        write. Otherwise (dev recovery: the restore, a repeated install) an earlier dev image of this
        computer's (its key and the headset's serial answered) is only noted: dev flash writes the current one.
        """
        # The recovery makes new host keys on every boot.
        (self.work / "known_hosts").unlink(missing_ok=True)
        self.before_login()
        self.until("recovery SSH", 120, self.authenticate)
        self.wait_writer()
        # The partition the running recovery came from, by its command line.
        name = "recovery" if f"{PART_MARK}recovery" in self.ssh("cat /proc/cmdline", 10).split() else "boot"
        # The flash is verified by reading that partition back from the running recovery.
        image = self.work / f"dev-{name}.img"
        if (self.work / RECOVERY_RECORD).exists() and image.exists():
            expected = json.loads((self.work / RECOVERY_RECORD).read_text(encoding="utf-8")).get(f"{name}_sha256")
            output = self.ssh(f"{self.profile.installer} hash {name} {image.stat().st_size}", 60).split()
            if output[:1] != [expected]:
                if flashed:
                    msg = f"{name} does not hold out/dev/dev-{name}.img (readback differs)"
                    raise RuntimeError(msg)
                print(
                    f"the recovery authenticated, started from {name}, holding an earlier dev image of this computer's"
                )
                return name
        print(f"the recovery authenticated, started from {name}, which holds the dev image")
        return name

    def wait_writer(self) -> None:
        """Return once the headset's own writer is free: the recovery menu's factory reset or update holds it.

        A recovery from before the menu answers no "busy" (its writer has no such command): it is free.
        """
        end = self.clock.monotonic() + WRITER_WAIT_SECONDS
        told = False
        while True:
            last = self.ssh(f"{self.profile.installer} busy", 30, check=False).strip().splitlines()[-1:]
            if not last or not last[0].startswith("busy"):
                return
            what = last[0].removeprefix("busy").strip() or "its own task"
            if not told:
                print(f"the headset is busy ({what}): waiting until it is done", flush=True)
                told = True
            if self.clock.monotonic() >= end:
                msg = f"the headset stayed busy ({what}) for {WRITER_WAIT_SECONDS // 60} minutes"
                raise RuntimeError(msg)
            self.clock.sleep(WRITER_POLL_SECONDS)

    def holds_dev_image(self) -> bool:
        """Tell whether recovery holds out/dev's current dev image, read back from the running recovery.

        The images are made anew when the install starts over: a recovery that answers may be an
        earlier one, which dev install refuses (connect). Only the current one spares the flash.
        """
        image = self.work / RECOVERY_IMAGE
        try:
            expected = json.loads((self.work / RECOVERY_RECORD).read_text(encoding="utf-8")).get("recovery_sha256")
        except (OSError, ValueError, AttributeError):
            return False
        if not expected or not image.is_file():
            return False
        try:
            output = self.ssh(f"{self.profile.installer} hash recovery {image.stat().st_size}", 60, check=False).split()
        except subprocess.TimeoutExpired:
            return False
        return output[:1] == [expected]

    def check_battery(self) -> None:
        """Refuse partition writes on an almost empty battery that does not charge (power.headset_refusal)."""
        reading = self.ssh(f"cat {BATTERY}/capacity {BATTERY}/status 2>/dev/null", 10, check=False)
        refusal = power.headset_refusal(reading, MIN_WRITE_PERCENT)
        if refusal:
            raise RuntimeError(refusal)
        if not reading.split()[:1] or not reading.split()[0].isdigit():
            print("warning: the battery's charge is unknown; keep the headset connected", flush=True)

    def write_partition(
        self,
        name: str,
        image: Path,
        timeout: int,
        meter: progress.Meter | None = None,
    ) -> None:
        """Stream an image (the installed system's boot image) to its partition through overpressure's recovery.

        The backup's partition size bounds it; the installer checks the stream and reads it back.
        @p meter counts the bytes sent (an image the partition holds already counts at once);
        without one, the image's own meter prints the progress lines.
        """
        size = self.partition_size(name)
        digest = backup.digest(image)
        with image.open("rb") as head:
            prefix = head.read(PREFIX_BYTES)
        prefix_bytes, prefix_sha = len(prefix), hashlib.sha256(prefix).hexdigest()
        # An update rewrites only what changed: the partition may hold the image already. Its first
        # MiB tells a different image at once (the file system's superblock is in it); only a
        # match is worth hashing the whole image on the headset.
        quick = self.ssh(f"{self.profile.installer} hash {name} {prefix_bytes}", 30).split()
        if quick[:1] == [prefix_sha]:
            held = self.ssh(f"{self.profile.installer} hash {name} {digest['size']}", timeout).split()
            if held[:1] == [digest["sha256"]]:
                print(f"{name} holds {image.name} already", flush=True)
                if meter is not None:
                    meter.add(digest["size"])
                return
        print(f"writing {image.name} ({digest['size'] >> 20} MiB) to {name}", flush=True)
        meter = meter or progress.Meter(
            digest["size"], lambda done, total: f"writing {name}: {progress.mib(done, total)}"
        )
        with image.open("rb") as stream, progress.feed(stream, meter) as pipe:
            output = self.ssh(
                f"{self.profile.installer} write {name} --size {size} --bytes {digest['size']}"
                f" --sha256 {digest['sha256']}",
                timeout,
                stdin=pipe,
            )
        if output.splitlines()[-1:] != [f"written {name} {digest['sha256']}"]:
            msg = f"the headset did not confirm {name}"
            raise RuntimeError(msg)

    def build_tree(
        self,
        target: IO[bytes],
        packages: Path | None = None,
        prefetched: Sequence[str] = (),
        cache: Path | None = None,
        flavour: str = "",
    ) -> None:
        """Write what the headset's build reads (Profile.build_tree, build_source) as a gzip-compressed tar.

        @p flavour, the system the owner chose, goes along as the file flavour (build-on-headset.sh reads it); without
        it the build takes its default.
        @p packages, a checkout of overpressure/packages, goes along as packages/: the build takes its recipes that
        differ from the pinned commit's (build-userspace.sh --packages), as in the build container. @p prefetched,
        files of this PC's downloads in @p cache (prefetch_cache), go along as prefetch/, laid out as the
        build folder: build-on-headset.sh puts each into place. They are compressed already: gzip's fastest level.
        """

        def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
            return None if update.skipped(info.name) else info  # the update's tree leaves out the same

        cache = cache or self.prefetch_cache()
        with tarfile.open(fileobj=target, mode="w:gz", compresslevel=1) as tar:
            for name in self.profile.build_tree:
                tar.add(self.build_source(name), arcname=name, filter=keep)
            if packages is not None:
                tar.add(packages, arcname="packages", filter=keep)
            for path in prefetched:
                tar.add(cache / prefetch.local(path), arcname=f"prefetch/{path}")
            if flavour:
                data = flavour.encode()
                info = tarfile.TarInfo("flavour")
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))

    def prefetched(self, cache: Path | None = None) -> list[str]:
        """Return this PC's downloads for the headset (prefetch_cache): all of them go with the build.

        The build lies on the data partition, which only the recovery's build mounts.
        """
        return prefetch.manifest(cache or self.prefetch_cache())

    @contextlib.contextmanager
    def tree_stream(
        self, packages: Path | None, prefetched: Sequence[str], cache: Path | None = None, flavour: str = ""
    ) -> Generator[IO[bytes], None, None]:
        """Yield the read end of a pipe that carries build_tree's tar, written as it is read: no copy on disk."""
        cache = cache or self.prefetch_cache()
        size = sum((cache / prefetch.local(path)).stat().st_size for path in prefetched)
        if prefetched:
            print(f"sending {len(prefetched)} downloaded files to the headset ({size >> 20} MiB)", flush=True)
        meter = progress.Meter(size, lambda done, total: f"sending the downloads: {progress.mib(done, total)}")
        read, write = os.pipe()

        def pump() -> None:
            try:
                with os.fdopen(write, "wb") as sink:
                    target = (
                        cast("IO[bytes]", _Counting(sink, meter)) if prefetched else sink
                    )  # tarfile only writes to it
                    self.build_tree(target, packages, prefetched, cache, flavour)
                progress.begin(BUILD, "building the system on the headset")  # all sent: the build goes on there
            except OSError:
                pass  # the headset stopped reading: ssh's exit status says why

        thread = threading.Thread(target=pump, daemon=True)
        thread.start()
        with os.fdopen(read, "rb") as source:
            yield source
        thread.join(10)

    def build_on_headset(self, packages: Path | None = None, *, send_downloads: bool = True, flavour: str = "") -> dict:
        """Build the system on the headset itself, from overpressure's recovery, and put it in super.

        The build tree goes over SSH, and overpressure's build/build-on-headset.sh runs it with the headset's
        folder on the data partition, in a build host of Holo's rootfs (the installer build). Everything it
        downloads comes through this PC's connection, a SOCKS proxy on the headset's loopback (ssh -R). Then the
        installer makes the system's file system on super straight from the build's image root
        (build-system-image.sh), and checks it there. Returns what super holds: its file system's bytes and the
        build's identity (its manifest's SHA-256). @p send_downloads False: none of this PC's downloads go along.
        @p flavour is the system to build (headset.Flavour's key); empty: the build's default.
        """
        epoch, commit = self.build_epoch(), self.build_commit()
        proxy = f"socks5h://127.0.0.1:{PROXY_PORT}"
        size = self.partition_size(self.profile.data_part)
        command = (
            f"{self.profile.installer} build --size {size} --system-size {self.partition_size(SYSTEM_PART)}"
            f" --epoch {epoch} --commit {commit} --proxy {proxy} --now {int(time.time())}"
        )
        argv = self.ssh_argv(command)
        argv[-2:-2] = ["-o", "ExitOnForwardFailure=yes", "-R", f"127.0.0.1:{PROXY_PORT}"]
        prefetched = self.prefetched() if send_downloads else []
        progress.begin(
            SEND, "sending the build and the downloads to the headset" if prefetched else "sending the build"
        )
        print("building the system on the headset", flush=True)
        started = time.monotonic()
        lines: list[str] = []

        def line(text: str) -> None:
            print(text, flush=True)
            lines.append(text)
            if text.startswith(">> writing the system to "):  # build-on-headset.sh --system: the build's end
                progress.say(f"writing the system to {SYSTEM_PART}")  # the headset tells nothing until done

        with self.tree_stream(packages, prefetched, flavour=flavour) as tree:
            process.run_streamed(argv, BUILD_SECONDS, line, stdin=tree)
        print(f"built on the headset in {time.monotonic() - started:.0f} s", flush=True)
        done = (lines[-1:] or [""])[0].split()
        if done[:2] != ["built", SYSTEM_PART] or len(done) != 4:  # noqa: PLR2004  # built PART BYTES BUILD_ID
            msg = f"the headset did not confirm {SYSTEM_PART}"
            raise RuntimeError(msg)
        # The installed system's checks find the build by its manifest (out/*/PREFIX-userspace.manifest.json), whose
        # SHA-256 is the build's identity: its bytes as the headset has them, LF also on Windows.
        name = f"{self.profile.image_prefix}-userspace.manifest.json"
        manifest = self.out / "headset" / name
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            self.ssh(f"{self.profile.installer} build-file --size {size} out/{name}", 30) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return {"bytes": int(done[2]), "build": done[3]}

    def install_inputs(self, boot: Path) -> None:
        """Check what the install needs from this PC before anything is written: the boot image, the downloads."""
        if not boot.is_file():
            msg = f"missing {boot}: run overpressure dev boot-image"
            raise ValueError(msg)
        # The headset downloads through this PC: a PC without the internet stops here, before anything is written.
        missing = unreachable(self.profile.download_hosts)
        if missing:
            msg = (
                f"this computer reaches no {', '.join(missing)}: the headset builds its system from there through "
                "this computer's internet connection. Connect it and start again; nothing was written"
            )
            raise RuntimeError(msg)

    def half_inputs(self, boot: Path, only: str) -> None:
        """Check what install's half @p only needs before anything is written (the whole: install_inputs)."""
        if only not in ("", BUILD_ONLY, START_ONLY):
            msg = f"no install half {only!r} (only {BUILD_ONLY} or {START_ONLY})"
            raise ValueError(msg)
        if only != START_ONLY:
            self.install_inputs(boot)
            return
        if not boot.is_file():
            msg = f"missing {boot}: run overpressure dev boot-image"
            raise ValueError(msg)
        if not (self.work / INSTALLED).is_file():
            msg = "no system built on the headset yet: build it first (overpressure dev install --only build)"
            raise RuntimeError(msg)

    def format_userdata(self, *, always: bool) -> None:
        """Format userdata from overpressure's recovery when it holds no data yet, or @p always."""
        status = self.ssh(f"{self.profile.installer} status", 30)
        if always or f"data: {self.profile.data_label}" not in status.splitlines():
            size = self.partition_size(self.profile.data_part)
            progress.say(f"formatting {self.profile.data_part}")
            done = self.ssh(f"{self.profile.installer} format-data --size {size}", 900).splitlines()[-1:]
            if done != [f"formatted {self.profile.data_part}"]:
                msg = f"formatting {self.profile.data_part} failed"
                raise RuntimeError(msg)

    def install(  # noqa: PLR0913  # the install's options, keyword-only
        self,
        *,
        format_data: bool = False,
        boot: Path | None = None,
        packages: Path | None = None,
        send_downloads: bool = True,
        only: str = "",
        flavour: str = "",
    ) -> None:
        """Install from overpressure's recovery, then start the installed system.

        The headset builds its system itself on its data partition (formatted first if it holds no data yet,
        or when asked) and its file system goes straight into super (build_on_headset); the installed system's
        boot image goes to boot, and the enrolled keys, the install ID and the stock system's files onto the data
        partition. @p boot replaces the boot image; @p packages, a checkout of overpressure/packages, gives the
        build its changed recipes. @p send_downloads: False sends none of this PC's downloads, and the
        headset downloads everything itself, through this PC's connection. @p only runs one half:
        BUILD_ONLY ends once the system is in super, START_ONLY goes on from such a build (the boot image, the keys,
        the stock system's files, the start), each a task of the installer's own. @p flavour is the system to build
        (headset.Flavour's key); empty: the one this computer installed last (an upgrade), else SteamOS.
        """
        if packages is not None and not (packages / "build" / "packages.sh").is_file():
            msg = f"{packages} is no checkout of overpressure/packages"
            raise ValueError(msg)
        boot = boot or self.work.parent / "kernel/valve-boot.img"
        # The stock system's files first, before a build or a write: a backup they cannot be read from changes nothing.
        stock = self.prepare_stock()
        self.half_inputs(boot, only)
        # A repeat after an install that got as far as starting the system: back into the recovery first.
        if self.in_fastboot():
            print("the headset is in fastboot: into overpressure's recovery to repeat the install", flush=True)
            self.recovery()
        elif self.installed_running():
            print("the installed system runs: into overpressure's recovery to install", flush=True)
            self.recovery()
        if self.connect() != "recovery":
            msg = "install runs from overpressure's recovery in recovery (overpressure dev recovery)"
            raise RuntimeError(msg)
        self.check_before_install()
        self.check_battery()
        if only != START_ONLY:
            self.build_system(
                format_data=format_data,
                packages=packages,
                send_downloads=send_downloads,
                flavour=flavour or self.installed_flavour(),
            )
            if only == BUILD_ONLY:
                return
        progress.begin(START, "writing the boot image")
        meter = progress.Meter(
            boot.stat().st_size, lambda done, total: f"writing boot: {progress.mib(done, total)}", end=0.3
        )
        self.write_partition("boot", boot, 120, meter)
        progress.say("adding this computer's key", 0.4)
        self.write_keys()
        progress.say(f"{self.profile.stock}'s files from the backup", 0.5)
        self.write_stock(stock)
        progress.say("starting the installed system", 0.6)
        self.normal()
        progress.say("removing the build's files", 0.9)
        self.remove_build()

    def installed_flavour(self) -> str:
        """Return the flavour this computer's last install built (installed_flavour)."""
        return installed_flavour(self.work)

    def build_system(
        self, *, format_data: bool, packages: Path | None, send_downloads: bool, flavour: str = ""
    ) -> None:
        """Build the system on the headset into super and record it (INSTALLED): the install's first half.

        BUILDING is recorded before the first write, so that a build that fails still gets the whole restore.
        """
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        (self.work / BUILDING).write_text(json.dumps({"since": now}) + "\n", encoding="utf-8")
        # The build lives on the data partition: formatted first when it holds no data (or when asked).
        self.format_userdata(always=format_data)
        # From here on the stock system is gone until a restore writes it back.
        flavour = flavour or headset.STEAMOS.key
        built = self.build_on_headset(packages=packages, send_downloads=send_downloads, flavour=flavour)
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        (self.work / INSTALLED).write_text(
            json.dumps({"build": built["build"], "since": now, "flavour": flavour}) + "\n", encoding="utf-8"
        )
        (self.work / BUILDING).unlink(missing_ok=True)

    def stage_update(self, asset: Path, *, request: bool = False) -> None:
        """Stage a release's update on the installed system's data partition, as its updater does (docs: updates).

        The update's three files, the kernel files its manifest names (this computer's, checked against it), every
        download its build needs (this computer's prefetch) and the flavour this computer installed go into
        UPDATE_DIR, replacing what was staged. With @p request an install request too: the recovery's next start
        installs it. The recovery checks it all again before it writes anything.
        """
        if not self.installed_running():
            msg = "stage an update while the installed system runs (overpressure dev installed)"
            raise RuntimeError(msg)
        kernel_dir = self.work.parent / "kernel"
        with tempfile.TemporaryDirectory() as tmp:
            unpacked = Path(tmp)
            update.unpack(asset, unpacked)
            manifest = update.loads((unpacked / update.MANIFEST).read_bytes())
            kernel = {name: kernel_dir / name for name in manifest.kernel}
            found = update.problems(manifest, unpacked / update.TREE, kernel)
            if found:
                msg = f"{'; '.join(found)}: overpressure kernel fetch puts the release's kernel files in {kernel_dir}"
                raise ValueError(msg)
            cache = self.prefetch_cache()
            files = [(name, unpacked / name) for name in (update.MANIFEST, update.SIGNATURE, update.TREE)]
            files += [(f"kernel/{name}", path) for name, path in sorted(kernel.items())]
            files += [(f"prefetch/{path}", cache / prefetch.local(path)) for path in self.prefetched(cache)]
            extra = {"flavour": f"{self.installed_flavour() or headset.STEAMOS.key}\n".encode()}
            if request:
                extra["request"] = b""
            size = sum(path.stat().st_size for _, path in files)
            print(f"staging {manifest.headset} {manifest.version} on the headset ({size >> 20} MiB)", flush=True)
            meter = progress.Meter(size, lambda done, total: f"staging the update: {progress.mib(done, total)}")
            folder = f"/data/{UPDATE_DIR}"
            with self.files_stream(files, extra, meter) as stream:
                self.ssh(f"rm -rf {folder} && mkdir -p {folder} && tar -x -C {folder}", 3600, stdin=stream)
        print(f"staged in {folder}" + (", the install requested" if request else ""), flush=True)

    @contextlib.contextmanager
    def files_stream(
        self, files: Sequence[tuple[str, Path]], extra: dict[str, bytes], meter: progress.Meter
    ) -> Generator[IO[bytes], None, None]:
        """Yield the read end of a pipe that carries @p files (name, path) and @p extra (name, bytes) as a tar."""
        read, write = os.pipe()

        def pump() -> None:
            try:
                with os.fdopen(write, "wb") as sink:
                    target = cast("IO[bytes]", _Counting(sink, meter))  # tarfile only writes to it
                    with tarfile.open(fileobj=target, mode="w|") as tar:
                        for name, path in files:
                            tar.add(path, arcname=name)
                        for name, data in extra.items():
                            info = tarfile.TarInfo(name)
                            info.size = len(data)
                            tar.addfile(info, io.BytesIO(data))
            except OSError:
                pass  # the headset stopped reading: ssh's exit status says why

        thread = threading.Thread(target=pump, daemon=True)
        thread.start()
        with os.fdopen(read, "rb") as source:
            yield source
        thread.join(10)

    def remove_build(self) -> None:
        """Remove the headset's build folder, once the installed system runs: the install leaves nothing of it.

        The folder holds the build host, the build root, the image and the PC's downloads, about 15 GB of a data
        partition of 104 GB. The PC keeps the downloads, so the next upgrade builds from scratch without downloading
        them again. It runs here in the installed system, whose data partition is writable, so it also clears what an
        install that stopped left. Nothing may be mounted below it (a build that stopped binds /sys and /dev there):
        then it refuses, and rm never crosses into another file system anyway.
        """
        folder = f"/data/{self.profile.build_dir}"
        output = self.ssh(
            f"if grep -q ' {folder}/' /proc/mounts; then echo mounted; "
            f"else rm -rf --one-file-system {folder} && [ ! -e {folder} ] && echo removed; fi",
            600,
        )
        if output.splitlines()[-1:] != ["removed"]:
            msg = f"the build's files in {folder} were not removed" + (
                ": something is still mounted below it (restart the headset, then install again)"
                if "mounted" in output.split()
                else ""
            )
            raise RuntimeError(msg)

    def normal(self) -> None:
        """From overpressure's recovery into the installed system: clear the recovery request.

        The recovery makes new host keys on every boot, also one the dev loop did not start (edl-ng's reset after dev
        edl): the old key goes, and the recovery that answers proves itself first, as connect has it do.
        """
        (self.work / "known_hosts").unlink(missing_ok=True)
        self.authenticate()
        if self.ssh(f"{self.profile.installer} bootmode normal", 30).splitlines()[-1:] != ["bootmode normal"]:
            msg = "could not clear the recovery request in misc"
            raise RuntimeError(msg)
        (self.work / "state.json").unlink(missing_ok=True)
        self.ssh_reboot(self.profile.reboot)
        # Only the installed system's systemd passes wait_installed: no fixed wait for the reboot.
        self.clock.sleep(3)
        self.wait_installed()

    def installed(self) -> None:
        """Connect to the running installed system (after a reboot, or a power-on away from the PC)."""
        self.wait_installed()

    def recovery(self) -> None:
        """Start overpressure's recovery, which then stays until "dev normal".

        From fastboot with the ABL's reboot-recovery (it keeps the request in misc), from Linux
        through it.
        """
        (self.work / "state.json").unlink(missing_ok=True)
        self.to_fastboot()
        self.fastboot("reboot", "recovery")
        # From fastboot nothing else answers: connect retries until the recovery does.
        if self.connect(flashed=False) != "recovery":
            msg = "overpressure's recovery did not start from recovery"
            raise RuntimeError(msg)

    def wait_installed(self, previous_boot: str = "") -> None:
        """Wait for the installed system's systemd, reached over the USB link.

        Its install ID and the SoC serial (same_headset) prove it is this headset's. With @p previous_boot, the boot
        of that ID does not count: it is the one going down.
        """

        def installed() -> None:
            # overpressure's recovery makes new host keys on every boot; the installed system keeps
            # its own. Neither may be pinned against the other.
            (self.work / "known_hosts").unlink(missing_ok=True)
            lines = self.ssh(f"cat {' '.join(INSTALLED_PROOF)}", 10).splitlines()
            if len(lines) != len(INSTALLED_PROOF) or lines[1] != self.profile.run_id or not self.same_headset(lines[2]):
                msg = "the SSH endpoint is not this headset's installed system"
                raise RuntimeError(msg)
            if lines[0] != "systemd":
                msg = "systemd is not running yet"
                raise RuntimeError(msg)
            if previous_boot and self.boot_id() == previous_boot:
                msg = "the boot before the reboot still answers"
                raise RuntimeError(msg)

        self.until("installed system", 240, installed)
        self.remember_installed()
        self.installed_started()

    def boot_id(self) -> str:
        """Return the running boot's random ID."""
        lines = [line for line in self.ssh(f"cat {BOOT_ID}", 10).splitlines() if line.strip()]
        if not lines:
            msg = "no boot ID"
            raise RuntimeError(msg)
        return lines[-1].strip()

    def started(self, previous_boot: str = "") -> str:
        """Return what started after a reboot of an installed headset.

        "recovery" (overpressure's recovery) or "installed" (the installed system's systemd), by
        PID 1 and the kernel command line. When nothing answered for a while, the link gets what it needs
        once (link_retry: a headset's own, such as a recovery that needs the Windows NCM initialization).
        """
        started = self.clock.monotonic()
        initialized = [False]

        def which() -> str:
            # overpressure's recovery makes new host keys on every boot; the installed system keeps
            # its own.
            (self.work / "known_hosts").unlink(missing_ok=True)
            try:
                comm, _, cmdline = self.ssh("cat /proc/1/comm /proc/cmdline", 10).partition("\n")
            except RuntimeError:
                if not initialized[0] and self.clock.monotonic() - started > LINK_RETRY_SECONDS:
                    initialized[0] = True
                    self.link_retry()
                raise
            if previous_boot and self.boot_id() == previous_boot:
                msg = "the boot before the reboot still answers"
                raise RuntimeError(msg)
            if comm.strip() == "systemd":
                return "installed"
            if f"{PART_MARK}recovery" in cmdline.split():
                return "recovery"
            msg = "neither the installed system nor overpressure's recovery is running"
            raise RuntimeError(msg)

        return self.until("the recovery or the installed system", 240, which)

    def wipe_data(self) -> None:
        """Wipe the data partitions (Profile.wipe_parts), then clear misc's recovery request (a restore's data part)."""
        for name in self.profile.wipe_parts:
            size = self.partition_size(name)
            if self.ssh(f"{self.profile.installer} wipe {name} --size {size}", 300).splitlines()[-1:] != [
                f"wiped {name}"
            ]:
                msg = f"wiping {name} failed"
                raise RuntimeError(msg)
        if self.ssh(f"{self.profile.installer} bootmode normal", 30).splitlines()[-1:] != ["bootmode normal"]:
            msg = "could not clear the recovery request in misc"
            raise RuntimeError(msg)

    def recovery_running(self) -> bool:
        """Tell whether this computer's recovery answers now, started from the recovery partition and authenticated."""
        (self.work / "known_hosts").unlink(missing_ok=True)  # the recovery makes new host keys on every boot
        command = f"test -e {contract.TEST_AUTHENTICATED} && grep -qw {PART_MARK}recovery /proc/cmdline && echo ready"
        try:
            output = self.ssh(command, 10, check=False)
        except subprocess.TimeoutExpired:
            return False
        return output.strip().splitlines()[-1:] == ["ready"]

    def to_edl(self) -> None:
        """From the stock system (ADB, as enter_edl) or our own (SSH) into EDL mode, as the one EDL device there.

        Our systems restart with the argument "edl", which the headset's kernel turns into EDL mode (qcom_scm sets the
        boot ROM's bit, the restart is a warm one); the reboot program -r passes it in the recovery, which has no
        systemd. A kernel without that restart starts the system again instead, and the wait runs out saying so.
        """
        if self.edl_count() == 1:
            return
        self.release_adb()
        adb_rows = android.device_rows(self.run([self.s.tool("adb"), "devices"], 30, check=False), ("device",))
        self.release_adb()  # that look started the adb server again
        if self.s.adb_serial and self.s.adb_serial in adb_rows:
            self.enter_edl()
            return
        self.reach()
        self.ssh_reboot(f"systemctl reboot --reboot-argument=edl 2>/dev/null || {self.profile.reboot} -r edl")

        def one() -> None:
            if self.edl_count() != 1:
                raise RuntimeError(EDL_NOT_REACHED)

        self.until("EDL mode", EDL_SECONDS, one)
        usbaccess.require(qualcomm.EDL_MODE, self.usb_modes, self.clock)

    def again_in_edl(self) -> None:
        """Enter EDL mode again after free_edl's normal restart, from the stock system or our own systems (to_edl)."""

        def started() -> None:
            self.release_adb()
            rows = android.device_rows(self.run([self.s.tool("adb"), "devices"], 30, check=False), ("device",))
            self.release_adb()
            if not (self.s.adb_serial in rows or self.answers()):
                msg = f"neither {self.profile.stock} nor the headset's own system answers yet"
                raise RuntimeError(msg)

        self.until(f"{self.profile.stock} or the headset's own system", 300, started)
        self.to_edl()

    def check_boot_partition(self, image: Path, name: str = "boot") -> None:
        """Run the acceptance runner's checks before it writes a boot image.

        An unlocked bootloader and exactly one non-slotted partition of that name, of the
        backed-up size.
        """
        if name not in BOOT_PARTITIONS:
            msg = f"{name} is not a boot image partition"
            raise ValueError(msg)
        try:
            state = self.fastboot("oem", "device-info")
        except RuntimeError:
            state = self.fastboot("getvar", "unlocked")
        if not android.unlocked(state):
            msg = "the bootloader is locked or its state is unknown"
            raise RuntimeError(msg)
        size = android.single_partition_size(self.fastboot("getvar", "all"), name)
        if size is None:
            msg = f"only a single, non-slotted {name} partition is supported"
            raise RuntimeError(msg)
        _, expected = self.stock_partition(name)
        if size != expected["size"] or image.stat().st_size > expected["size"]:
            msg = f"the {name} partition or the image does not fit the backup's {name} size"
            raise RuntimeError(msg)

    def flash_boot(self, image: Path, name: str = "boot") -> None:
        """Write a boot image to boot or recovery, then start that partition's image."""
        self.to_fastboot()
        self.check_boot_partition(image, name)
        # A bootloader's per-session authorization, where the headset's needs one.
        self.authorize_fastboot()
        # A whole-partition image (recovery's) goes sparse, as the ABL crashed on a large raw one.
        flash_image(self.fastboot, name, image)
        self.fastboot("reboot", *([] if name == "boot" else [name]))

    def restore_partition(self, name: str, *, reboot: bool = True) -> None:
        """Write a partition back from the backup through fastboot.

        The image must match the backup manifest and the partition its backed-up size.
        """
        if name not in RESTORABLE:
            msg = f"{name} is not restored through fastboot"
            raise ValueError(msg)
        stock, expected = self.stock_partition(name)
        if backup.digest(stock) != expected:
            msg = f"{stock} differs from the backup manifest"
            raise RuntimeError(msg)
        self.to_fastboot()
        size = android.single_partition_size(self.fastboot("getvar", "all"), name)
        if size is None or size != expected["size"]:
            msg = f"the {name} partition does not match the backup"
            raise RuntimeError(msg)
        self.authorize_fastboot()
        # The ABL crashed receiving the 100 MiB recovery raw; sparse, it gets the data blocks.
        flash_image(self.fastboot, name, stock, above=0, sparse_path=self.work / f"restore-{name}.simg")
        if reboot:
            self.fastboot("reboot")
        print(f"{name} restored from the backup")

    def flash(self) -> None:
        """Write the dev image to recovery, where it starts as overpressure's recovery."""
        image = self.work / RECOVERY_IMAGE
        if not image.exists():
            msg = "run overpressure dev image first"
            raise ValueError(msg)
        self.s.require("adb_serial", "fastboot_serial")
        self.flash_boot(image, "recovery")
        print("dev image flashed to recovery; overpressure's recovery is starting")

    def reboot(self) -> None:
        """Reboot the headset, also from fastboot, where a device deadline leaves it; no flash needed.

        It starts overpressure's recovery while misc holds its request (dev recovery), else what
        boot holds, the installed system.
        """
        (self.work / "state.json").unlink(missing_ok=True)
        fastboot = self.s.tool("fastboot")
        previous = ""
        self.release_adb()
        if self.s.fastboot_serial and self.s.fastboot_serial in self.run([fastboot, "devices"], 30, check=False):
            self.fastboot("reboot")
        else:
            try:
                previous = self.boot_id()
            except RuntimeError:
                previous = ""
            self.ssh_reboot(f"systemctl reboot 2>/dev/null || {self.profile.reboot}")
        # The boot that answers next must be another one; no fixed wait for the reboot.
        self.clock.sleep(3)
        if (self.work / INSTALLED).exists() and self.started(previous) == "installed":
            self.wait_installed(previous)
            return
        self.connect()

    def restore(self, *, installed: bool = False, only: str | None = None, debug_start: bool = False) -> None:
        """Leave the loop: the backup's stock boot image, then the stock system. ABL stays engineering.

        With the system installed (dev install, as this computer's record says or @p installed tells
        for a headset another computer installed), or a build of it started (BUILDING: the build wrote the data and
        system partitions), the stock system's system, recovery and data come back too; @p only: one part of that,
        @p debug_start: its first start a debug start (restore_installed).
        """
        self.s.require("adb_serial", "fastboot_serial")
        if installed or only or any((self.work / record).exists() for record in (INSTALLED, BUILDING)):
            self.restore_installed(only, debug_start=debug_start)
            return
        if debug_start:
            msg = "a debug start is a restore of an installed system's (--installed)"
            raise ValueError(msg)
        stock, expected = self.stock_boot()
        if backup.digest(stock) != expected:
            msg = f"{stock} differs from the backup manifest"
            raise RuntimeError(msg)
        self.flash_boot(stock)
        (self.work / "state.json").unlink(missing_ok=True)
        print(f"{self.profile.stock}: {self.wait_stock()}")

    def restore_installed(self, only: str | None = None, *, debug_start: bool = False) -> None:
        """Bring back the stock system as the backup has it, from overpressure's recovery.

        Super and boot are written back (checked against the manifest, read back), userdata and
        metadata wiped (the stock system's own data was not in the backup; it formats both and starts its
        first-time setup), misc cleared; then stock recovery goes back through fastboot, and PICO
        OS starts. @p only: one of those parts (RESTORE_PARTS), from where the installer's earlier
        tasks left the headset: system and data in a running overpressure's recovery, recovery from it
        or from fastboot. @p debug_start: boot gets the headset's debug start instead
        (first_start_boot), whose USB debugging the restore's last step leaves the stock system by, writing the
        backup's boot back.
        """
        parts = RESTORE_PARTS if only is None else (only,)
        images = {}
        for name in (name for part in parts for name in RESTORE_IMAGES[part]):
            path, expected = self.stock_partition(name)
            if backup.digest(path) != expected:
                msg = f"{path} differs from the backup manifest"
                raise RuntimeError(msg)
            images[name] = path
        if only is None:
            # A fresh recovery boot from wherever the headset is: the installed system, the
            # overpressure's recovery or fastboot (connect alone waits for a recovery that may not run).
            self.recovery()
        elif only in ("system", "data") and self.connect(flashed=False) != "recovery":
            # Its writes go through overpressure's recovery the installer's earlier task started: only it, proven
            # by its login, never the installed system that answers on the same address.
            msg = "the restore's system and data parts run from overpressure's recovery in recovery (dev recovery)"
            raise RuntimeError(msg)
        if "system" in parts:
            # Made before anything is written: a debug start this headset cannot make changes nothing.
            boot = self.first_start_boot(images["boot"]) if debug_start else images["boot"]
            self.check_battery()
            self.write_partition("super", images["super"], 3600)
            self.write_partition("boot", boot, 300)
        if "data" in parts:
            self.wipe_data()
        if "recovery" not in parts:
            return
        self.restore_partition("recovery")
        (self.work / INSTALLED).unlink(missing_ok=True)
        (self.work / BUILDING).unlink(missing_ok=True)
        (self.work / "state.json").unlink(missing_ok=True)
        print(
            f"{self.profile.stock} is starting with fresh data: its first-time setup follows on the headset "
            "(adb stays off until developer mode is enabled again, or the restore's debug start has it on)"
        )


class QualcommRecovery[S: DeviceSettings](edl.QualcommHeadset[S], Recovery[S]):
    """A Qualcomm headset's recovery client: its adb and EDL steps (edl.QualcommHeadset) with its own systems.

    A headset's development class derives from this, not from the two in either order: after a stale EDL session's
    restart, EDL mode is entered again from whatever starts, the maker's system or our own (Recovery's), where the
    adb and EDL steps alone know only the maker's; and Recovery's placeholders for those steps stay behind them.
    """

    def again_in_edl(self) -> None:
        """Enter EDL mode again after free_edl's normal restart, from the stock system or our own (Recovery's)."""
        Recovery.again_in_edl(self)


class InRun[S: DeviceSettings](Modes[S]):
    """A headset's recovery client inside an installer task: replug asks, the serials it learns recorded.

    A stop ends its waits, one that runs out asks for a replug (install.replug_until), and a fastboot serial it
    learns is recorded as the unlock records it. Mixed in before the headset's own class: class AskingDev(InRun,
    Dev). The headset's class names its USB modes and may name why its USB link is up without its address.
    """

    ctx: install.Context
    #: The client's waits in the owner's words.
    WAITS: ClassVar[dict[str, str]] = {
        "fastboot": "fastboot mode",
        "NCM gadget": "overpressure's recovery",
        "recovery SSH": "overpressure's recovery",
    }

    def link_problem(self) -> str:
        """Return why the headset's USB link is up without its address, and the fix; empty when it is not."""
        return ""

    def until(self, name: str, seconds: float, operation: Callable[[], T]) -> T:
        """Wait as install.replug_until does: a replug asked for when it runs out."""
        what = self.WAITS.get(name, name)
        return install.replug_until(self.ctx, what, seconds, operation, modes=self.usb_modes, link=self.link_problem)

    def learn_fastboot_serial(self, serial: str) -> None:
        """Take the one device in fastboot as the headset, and record its serial."""
        self.s.fastboot_serial = serial
        self.ctx.set_setting(self.s.key("fastboot_serial"), serial)

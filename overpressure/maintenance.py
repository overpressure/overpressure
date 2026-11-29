# SPDX-License-Identifier: Unlicense
"""A headset's own systems over its USB link, and its moves between USB modes: the executor's side (since 1.16).

overpressure's runtime runs on the headset as its maintenance system (in recovery) and below its installed system;
overpressure-install is its writer there. This is the PC's side: SSH to either system, the waits for them, the
install (the boot image, the system image, the data partition, the keys, the stock system's files), the build on
the headset with this PC's downloads, the boot mode, the wipe of the way back. Modes moves the headset between the
bootloader (fastboot), its maker's system (adb), the maintenance system and the installed system.

A headset's tooling mixes them into its own class and names what is its own: a Profile (names and paths) and the
hooks below (how its identity is proven, its partitions' sizes, what it needs before leaving its maker's system).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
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
    install,
    power,
    prefetch,
    process,
    progress,
    qualcomm,
    ssh,
    stage1,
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

#: What the headset echoes when it answers over SSH, and how long it may take to (a system that is still starting).
REACHED = "reachable"
REACH_SECONDS = 60.0
#: Written by an install: the maker's system and data are gone, a restore brings them back.
INSTALLED = "installed.json"
#: The installed system's identity file (on the data partition, overpressure-install keys).
INSTALL_ID = "/etc/overpressure/install-id"
#: Command-line word naming the partition a maintenance image was written for (overpressure.part=recovery).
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
#: The maintenance image a headset's image step makes in its work folder, and its record (recovery_sha256).
MAINTENANCE_IMAGE = "dev-recovery.img"
MAINTENANCE_RECORD = "dev-image.json"
#: Boot images written through fastboot: the maintenance image to recovery, stock boot back.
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
#: The parts of an install as its progress names them (progress.begin), for a task of these parts (Task.parts).
SEND, BUILD, WRITE, START = 1, 2, 3, 4


@dataclass(frozen=True)
class Profile:
    """A headset's names and paths for its own systems (since 1.16): what overpressure's runtime holds as its values."""

    stock: str  #: its maker's system in words ("PICO OS")
    image_prefix: str  #: PREFIX in its userspace/build.sh: PREFIX-system.img, PREFIX-userspace.manifest.json
    headset_dir: str  #: its folder in the build tree, as the build reads it ("devices/phoenix")
    build_tree: tuple[str, ...]  #: what its build reads: overpressure's paths, then its own under headset_dir
    host: str = "172.16.42.1"  #: its address on the USB link (OP_IP)
    installer: str = "overpressure-install"  #: the maintenance system's writer
    reboot: str = "reboot"  #: the maintenance system's restart program (OP_REBOOT)
    session_unit: str = ""  #: the installed system's session, stopped while it builds
    data_part: str = "userdata"
    data_label: str = "overpressure-data"
    wipe_parts: tuple[str, ...] = ("userdata", "metadata")  #: what the way back wipes
    run_id: str = "dev-loop"  #: the install ID it writes, as its maintenance image's run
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
        """Return once the headset's own system answers (Maintenance)."""
        raise NotImplementedError

    def ssh_reboot(self, command: str) -> None:
        """Restart the headset through its own system (Maintenance)."""
        raise NotImplementedError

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
            self.ssh_reboot(
                f"systemctl reboot --reboot-argument=bootloader 2>/dev/null || {self.profile.reboot} bootloader"
            )
        self.until("fastboot", 180, ready)


class Maintenance[S: DeviceSettings](Modes[S]):
    """A headset's own systems over its USB link: SSH, the waits for them, the install, the build, the way back.

    The headset's class names its Profile and provides what is its own: how its maintenance system and its
    installed system prove they are this headset's (authenticate, same_headset), its partitions' sizes, its stock
    system's files (prepare_stock), what it checks before an install, and its build's commit and date.
    """

    work: Path  #: this computer's key, known hosts, images and records for the headset
    out: Path  #: the data root's out/: where the headset's build manifest goes

    # -- what a headset provides -------------------------------------------------------------
    def authenticate(self) -> None:
        """Refuse an SSH endpoint that is not this headset's maintenance system; mark it authenticated."""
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
        """Do what the maintenance system's link needs before a login (a headset's own, after a start)."""

    def link_retry(self) -> None:
        """Do what the link needs when nothing answered for a while after a restart (a headset's own)."""

    def check_before_install(self) -> None:
        """Refuse an install on what the headset's running maintenance system shows (a headset's own)."""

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
        part = self.profile.headset_dir + "/"
        return self.headset_folder() / name.removeprefix(part) if name.startswith(part) else CODE / name

    def prefetch_cache(self) -> Path:
        """Return this computer's copy of the headset's downloads (prefetch), laid out as its build folder."""
        raise NotImplementedError

    def owner_key(self) -> tuple[Path | None, str]:
        """Return the owner's own public key file (None: none), and the settings key that names it."""
        own = self.s.path("ssh_public_key") if self.s.ssh_public_key else None
        return own, self.s.key("ssh_public_key")

    def stage1_image(self) -> Path:
        """Return the headset's stage-1 image (overpressure's runtime on its stock kernel): what image() starts from."""
        raise NotImplementedError

    def with_kernel(self, recovery: bytes, stock_path: Path) -> bytes:  # noqa: ARG002  # a headset's own uses it
        """Return the maintenance image @p recovery with the headset's own kernel for it; as it is by default.

        @p stock_path is the stock recovery partition's image in the backup.
        """
        return recovery

    def kernel_record(self) -> dict[str, str]:
        """Return what the maintenance image's record says of its kernel (with_kernel's)."""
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

    def enter_edl(self) -> None:
        """Bring the headset from the maker's system into EDL mode (edl.QualcommHeadset)."""
        raise NotImplementedError

    def edl_count(self) -> int:
        """Return how many EDL devices are on USB (edl.QualcommHeadset's)."""
        raise NotImplementedError

    # -- the executor ----------------------------------------------------------------------------
    def image(self) -> None:
        """Build the maintenance image for recovery (dev-recovery.img) and the test boot image in the work folder."""
        source = self.stage1_image()
        if not source.exists():
            msg = f"missing {source}: build the headset's stage-1 image first"
            raise ValueError(msg)
        key = self.work / "id_ed25519"
        if not key.exists():
            self.run([self.s.ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", key])
        # Long deadlines: the dev image waits for the next attempt instead of rebooting.
        info = stage1.prepare_image(
            source,
            self.work,
            self.profile.run_id,
            key.with_name("id_ed25519.pub").read_bytes(),
            connect_timeout=600,
            test_timeout=3600,
        )
        (self.work / "test-boot.img").replace(self.work / "dev-boot.img")
        # The same image for recovery, marked so stage 1 can tell which partition started it.
        # Booting recovery, the ABL loads the device-tree overlay from the image itself
        # (recovery_dtbo); without one it falls back to fastboot. It comes from the headset's own stock
        # recovery in its EDL backup (as stage 1's boot image), the whole partition with its AVB footer,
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
        # The headset's kernel for its maintenance system, where it has one of its own (with_kernel).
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
        return ssh.argv(
            self.s.ssh, self.work / "id_ed25519", self.work / "known_hosts", f"root@{self.profile.host}", command
        )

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
        """Tell whether the headset's own system (stage 1 or the installed system) answers over SSH now."""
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
        """Tell whether the installed system answers over SSH now: its first process is systemd (stage 1's is not)."""
        (self.work / "known_hosts").unlink(missing_ok=True)  # each system has its own host key
        try:
            output = self.ssh("cat /proc/1/comm", 10, check=False)
        except subprocess.TimeoutExpired:
            return False
        return output.strip().splitlines()[-1:] == ["systemd"]

    def enrolled_keys(self) -> bytes:
        """Return the installed system's authorized_keys.

        This PC's key, and the owner's own when .env names one. These are the only logins the
        system takes, on USB and on Wi-Fi (docs/security.md).
        """
        this_pc = (self.work / "id_ed25519.pub").read_bytes()
        own = self.s.path("ssh_public_key") if self.s.ssh_public_key else None
        keys = ssh.authorized_keys(this_pc, own, self.s.key("ssh_public_key"))
        print(f"SSH: keys only; enrolled {len(keys.splitlines())} key(s), this PC's is {self.work / 'id_ed25519'}")
        return keys

    def write_keys(self) -> None:
        """Write the enrolled keys and the install ID to the data partition (the installer keys).

        The installed system reads them there: /root and /etc's changes live on the data
        partition. They are never in the system image or a boot image (docs/security.md).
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
        """Log in to the running stage 1; return the partition it started from, checked by readback.

        @p flashed: right after a flash, a partition that does not hold out/dev's image is a failed
        write. Otherwise (dev recovery: the restore, a repeated install) an earlier dev image of this
        computer's (its key and the headset's serial answered) is only noted: dev flash writes the current one.
        """
        # Stage 1 makes new host keys on every boot.
        (self.work / "known_hosts").unlink(missing_ok=True)
        self.before_login()
        self.until("stage-1 SSH", 120, self.authenticate)
        # The partition the running stage 1 came from, by its command line.
        name = "recovery" if f"{PART_MARK}recovery" in self.ssh("cat /proc/cmdline", 10).split() else "boot"
        # The flash is verified by reading that partition back from the running stage 1.
        image = self.work / f"dev-{name}.img"
        if (self.work / MAINTENANCE_RECORD).exists() and image.exists():
            expected = json.loads((self.work / MAINTENANCE_RECORD).read_text(encoding="utf-8")).get(f"{name}_sha256")
            output = self.ssh(f"{self.profile.installer} hash {name} {image.stat().st_size}", 60).split()
            if output[:1] != [expected]:
                if flashed:
                    msg = f"{name} does not hold out/dev/dev-{name}.img (readback differs)"
                    raise RuntimeError(msg)
                print(
                    f"stage 1 authenticated, started from {name}, which holds an earlier dev image of this computer's"
                )
                return name
        print(f"stage 1 authenticated, started from {name}, which holds the dev image")
        return name

    def holds_dev_image(self) -> bool:
        """Tell whether recovery holds out/dev's current dev image, read back from the running stage 1.

        The images are made anew when the install starts over: a maintenance system that answers may be an
        earlier one, which dev install refuses (connect). Only the current one spares the flash.
        """
        image = self.work / MAINTENANCE_IMAGE
        try:
            expected = json.loads((self.work / MAINTENANCE_RECORD).read_text(encoding="utf-8")).get("recovery_sha256")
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

    @staticmethod
    def image_record(image: Path) -> dict | None:
        """Return what build-system-image.sh recorded of @p image (IMAGE.json), when only its compressed copy is kept.

        Its size, hash and first MiB's hash: what write_partition needs of the image itself.
        """
        record, compressed = image.with_name(image.name + ".json"), image.with_name(image.name + ".zst")
        if image.is_file() or not (record.is_file() and compressed.is_file()):
            return None
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
            return {k: data[k] for k in ("bytes", "sha256", "prefix_bytes", "prefix_sha256")}
        except (OSError, ValueError, KeyError) as exc:
            msg = f"{record} is not build-system-image.sh's record: build the system image again"
            raise ValueError(msg) from exc

    @classmethod
    def image_there(cls, image: Path) -> bool:
        """Tell whether @p image can be written: the image itself, or its compressed copy and record."""
        return image.is_file() or cls.image_record(image) is not None

    @staticmethod
    def stream_size(image: Path) -> int:
        """Return the bytes write_partition sends for @p image: its compressed copy's, when the build made one."""
        compressed = image.with_name(image.name + ".zst")
        return (compressed if compressed.is_file() else image).stat().st_size

    def write_partition(
        self,
        name: str,
        image: Path,
        timeout: int,
        meter: progress.Meter | None = None,
        *,
        from_data: dict | None = None,
    ) -> None:
        """Stream an image to boot or super through the maintenance stage 1 (the installer).

        The backup's partition size bounds it; the installer checks the stream and reads it back.
        @p meter counts the bytes sent (an image the partition holds already counts at once);
        without one, the image's own meter prints the progress lines. @p from_data: the image is
        on the data partition (its record, with its path there: build_on_headset), and stage 1
        writes it from there.
        """
        size = self.partition_size(name)
        recorded = from_data or self.image_record(image)
        if recorded is None:
            digest = backup.digest(image)
            with image.open("rb") as head:
                prefix = head.read(PREFIX_BYTES)
            prefix_bytes, prefix_sha = len(prefix), hashlib.sha256(prefix).hexdigest()
        else:
            digest = {"size": recorded["bytes"], "sha256": recorded["sha256"]}
            prefix_bytes, prefix_sha = recorded["prefix_bytes"], recorded["prefix_sha256"]
        # An update rewrites only what changed: the partition may hold the image already. Its first
        # MiB tells a different image at once (the file system's superblock is in it); only a
        # match is worth hashing the whole image on the headset.
        quick = self.ssh(f"{self.profile.installer} hash {name} {prefix_bytes}", 30).split()
        if quick[:1] == [prefix_sha]:
            held = self.ssh(f"{self.profile.installer} hash {name} {digest['size']}", timeout).split()
            if held[:1] == [digest["sha256"]]:
                print(f"{name} holds {image.name} already", flush=True)
                if meter is not None and from_data is None:
                    meter.add(self.stream_size(image))
                return
        if from_data is not None:
            print(f"writing {from_data['path']} from the data partition to {name}", flush=True)
            progress.say(f"writing {name} from the data partition")  # the headset tells nothing until it is done
            output = self.ssh(
                f"{self.profile.installer} write {name} --size {size} --bytes {digest['size']}"
                f" --sha256 {digest['sha256']} --zstd --from-data {from_data['path']}",
                timeout,
            )
            if output.splitlines()[-1:] != [f"written {name} {digest['sha256']}"]:
                msg = f"the headset did not confirm {name}"
                raise RuntimeError(msg)
            return
        # The system image goes compressed when its build made a copy of exactly this image.
        compressed = image.with_name(image.name + ".zst")
        record = image.with_name(image.name + ".zst.sha256")
        zstd = compressed.is_file() and record.is_file() and record.read_text().split()[:1] == [digest["sha256"]]
        source = compressed if zstd else image
        print(f"writing {source.name} ({source.stat().st_size >> 20} MiB) to {name}", flush=True)
        meter = meter or progress.Meter(
            source.stat().st_size, lambda done, total: f"writing {name}: {progress.mib(done, total)}"
        )
        with source.open("rb") as stream, progress.feed(stream, meter) as pipe:
            output = self.ssh(
                f"{self.profile.installer} write {name} --size {size} --bytes {digest['size']}"
                f" --sha256 {digest['sha256']}" + (" --zstd" if zstd else ""),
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
    ) -> None:
        """Write what the headset's build reads (Profile.build_tree, build_source) as a gzip-compressed tar.

        @p packages, a checkout of overpressure/packages, goes along as packages/: the build takes its recipes that
        differ from the pinned commit's (build-userspace.sh --packages), as in the build container. @p prefetched,
        files of this PC's downloads in @p cache (prefetch_cache), go along as prefetch/, laid out as the
        build folder: build-on-headset.sh puts each into place. They are compressed already: gzip's fastest level.
        """

        def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
            parts = Path(info.name).parts
            return None if "__pycache__" in parts or ".git" in parts or ".ruff_cache" in parts else info

        cache = cache or self.prefetch_cache()
        with tarfile.open(fileobj=target, mode="w:gz", compresslevel=1) as tar:
            for name in self.profile.build_tree:
                tar.add(self.build_source(name), arcname=name, filter=keep)
            if packages is not None:
                tar.add(packages, arcname="packages", filter=keep)
            for path in prefetched:
                tar.add(cache / prefetch.local(path), arcname=f"prefetch/{path}")

    def prefetched(self, *, stage1: bool, cache: Path | None = None) -> list[str]:
        """Return this PC's downloads for the headset (prefetch_cache) its build folder lacks.

        The installed system's build folder says what it holds (an upgrade sends what changed); the maintenance
        stage 1's lies on the data partition, which only its build mounts: all of them go.
        """
        cache = cache or self.prefetch_cache()
        listed = prefetch.manifest(cache)
        if not listed or stage1:
            return listed
        folders = " ".join(sorted({path.rsplit("/", 1)[0] for path in listed}))
        found = self.ssh(
            f"cd /data/{self.profile.build_dir} 2>/dev/null && "
            f"find {folders} -maxdepth 1 -type f -printf '%s %p\\n' 2>/dev/null; true",
            120,
        )
        held: dict[str, str] = {}
        for line in found.splitlines():
            size, _, path = line.partition(" ")
            held[path] = size
        return [path for path in listed if held.get(path) != str((cache / prefetch.local(path)).stat().st_size)]

    @contextlib.contextmanager
    def tree_stream(
        self, packages: Path | None, prefetched: Sequence[str], cache: Path | None = None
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
                    self.build_tree(target, packages, prefetched, cache)
                progress.begin(BUILD, "building the system on the headset")  # all sent: the build goes on there
            except OSError:
                pass  # the headset stopped reading: ssh's exit status says why

        thread = threading.Thread(target=pump, daemon=True)
        thread.start()
        with os.fdopen(read, "rb") as source:
            yield source
        thread.join(10)

    def build_on_headset(self, *, stage1: bool, packages: Path | None = None) -> dict:
        """Build the system on the headset itself.

        The build tree goes over SSH, and overpressure's build/build-on-headset.sh runs it with the headset's
        folder on the data partition, in a build host of Holo's rootfs: from the installed system (its session
        stops for it), or with @p stage1 from the maintenance stage 1 through the installer build
        (the first install). Everything it downloads comes through this PC's connection, a SOCKS
        proxy on the headset's loopback (ssh -R). Returns the system image's record, with the
        image's path on the data partition, for the maintenance stage 1's write.
        """
        epoch, commit = self.build_epoch(), self.build_commit()
        proxy = f"socks5h://127.0.0.1:{PROXY_PORT}"
        if stage1:
            size = self.partition_size(self.profile.data_part)
            command = (
                f"{self.profile.installer} build --size {size} --epoch {epoch} --commit {commit} --proxy {proxy}"
                f" --now {int(time.time())}"
            )
            read = f"{self.profile.installer} build-file --size {size} "
        else:
            base = f"/data/{self.profile.build_dir}"
            command = (
                f"systemctl stop {self.profile.session_unit}; rm -rf {base}/src && mkdir -p {base}/src && "
                f"tar -xzf - -C {base}/src && SOURCE_DATE_EPOCH={epoch} OVERPRESSURE_COMMIT={commit} "
                f"ALL_PROXY={proxy} sh {base}/src/overpressure/build/build-on-headset.sh {base} "
                f"{base}/src/{self.profile.headset_dir}"
            )
            read = f"cat {base}/"
        argv = self.ssh_argv(command)
        argv[-2:-2] = ["-o", "ExitOnForwardFailure=yes", "-R", f"127.0.0.1:{PROXY_PORT}"]
        progress.begin(SEND, "sending the build and the downloads to the headset")
        prefetched = self.prefetched(stage1=stage1)
        print("building the system on the headset", flush=True)
        started = time.monotonic()
        with self.tree_stream(packages, prefetched) as tree:
            process.run_streamed(argv, BUILD_SECONDS, lambda line: print(line, flush=True), stdin=tree)
        print(f"built on the headset in {time.monotonic() - started:.0f} s", flush=True)
        record = json.loads(self.ssh(f"{read}out/{self.profile.image_prefix}-system.img.json", 30))
        record["path"] = f"{self.profile.build_dir}/out/{self.profile.image_prefix}-system.img.zst"
        # The installed system's checks find the build by its manifest (out/*/PREFIX-userspace.manifest.json).
        manifest = self.out / "headset" / f"{self.profile.image_prefix}-userspace.manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            self.ssh(f"{read}out/{self.profile.image_prefix}-userspace.manifest.json", 30) + "\n", encoding="utf-8"
        )
        return record

    def install_inputs(
        self, system: Path, boot: Path, *, on_headset: bool, format_data: bool, packages: Path | None = None
    ) -> dict | None:
        """Check the install's images; with @p on_headset, the record of what the installed system built.

        The installed system builds when it runs and its data stays (its fan runs there); otherwise
        the maintenance stage 1 builds after formatting (install), and this returns None.
        """
        needed = [(boot, "overpressure dev boot-image")]
        if not on_headset:
            needed.append((system, "the System image for super step"))
        for path, hint in needed:
            if not self.image_there(path):
                msg = f"missing {path}: run {hint}"
                raise ValueError(msg)
        if not on_headset:
            return None
        # The headset downloads through this PC: a PC without the internet stops here, before anything is written.
        missing = unreachable(self.profile.download_hosts)
        if missing:
            msg = (
                f"this computer reaches no {', '.join(missing)}: the headset builds its system from there through "
                "this computer's internet connection. Connect it and start again; nothing was written"
            )
            raise RuntimeError(msg)
        if format_data or not self.installed_running():
            return None
        return self.build_on_headset(stage1=False, packages=packages)

    def format_userdata(self, *, always: bool) -> None:
        """Format userdata from the maintenance stage 1 when it holds no data yet, or @p always."""
        status = self.ssh(f"{self.profile.installer} status", 30)
        if always or f"data: {self.profile.data_label}" not in status.splitlines():
            size = self.partition_size(self.profile.data_part)
            progress.say(f"formatting {self.profile.data_part}")
            done = self.ssh(f"{self.profile.installer} format-data --size {size}", 900).splitlines()[-1:]
            if done != [f"formatted {self.profile.data_part}"]:
                msg = f"formatting {self.profile.data_part} failed"
                raise RuntimeError(msg)

    def install(
        self,
        system: Path,
        *,
        format_data: bool = False,
        boot: Path | None = None,
        on_headset: bool = False,
        packages: Path | None = None,
    ) -> None:
        """Install from the maintenance stage 1, then start the installed system.

        The installed system's boot image goes to boot, the system image to super, and userdata is
        formatted if it holds no data yet (or when asked); the enrolled keys and the install ID go
        onto it. @p boot replaces the boot image. @p on_headset: the headset builds the system
        image itself (build_on_headset), its installed system when it runs and keeps its data, else
        the maintenance stage 1 after formatting, and stage 1 writes it from the data partition; @p packages, a
        checkout of overpressure/packages, gives that build its changed recipes.
        """
        if packages is not None and not on_headset:
            msg = "--packages goes with --on-headset: the build container takes it from build-userspace.sh"
            raise ValueError(msg)
        if packages is not None and not (packages / "headsets" / self.profile.codename / "layers").is_file():
            msg = f"{packages} is no checkout of overpressure/packages"
            raise ValueError(msg)
        boot = boot or self.work.parent / "kernel/valve-boot.img"
        # The stock system's files first, before a build or a write: a backup they cannot be read from changes nothing.
        stock = self.prepare_stock()
        built = self.install_inputs(system, boot, on_headset=on_headset, format_data=format_data, packages=packages)
        if built is not None:  # built by the installed system: into the maintenance system, which writes it
            progress.begin(WRITE, "into the maintenance system")
        # A repeat after an install that got as far as starting the system: back into stage 1 first.
        if self.in_fastboot():
            print("the headset is in fastboot: into the maintenance system to repeat the install", flush=True)
            self.recovery()
        elif self.installed_running():
            print("the installed system runs: into the maintenance system to repeat the install", flush=True)
            self.recovery()
        if self.connect() != "recovery":
            msg = "install runs from the maintenance stage 1 in recovery (overpressure dev recovery)"
            raise RuntimeError(msg)
        self.check_before_install()
        self.check_battery()
        # From here on the stock system is gone until a restore writes it back.
        (self.work / INSTALLED).write_text(
            json.dumps(
                {
                    "system": str(system),
                    "since": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        if on_headset and built is None:
            # The build lives on the data partition: formatted first, then built there by stage 1.
            self.format_userdata(always=format_data)
            format_data = False
            built = self.build_on_headset(stage1=True, packages=packages)
        # The writes on one meter: boot, then super (but one the headset writes from its data partition).
        progress.begin(WRITE, "writing the system to the headset")
        sizes = {"boot": self.stream_size(boot), "super": 0 if built else self.stream_size(system)}
        current = {"name": "boot"}
        meter = progress.Meter(
            sum(sizes.values()), lambda done, total: f"writing {current['name']}: {progress.mib(done, total)}"
        )
        for name, image, timeout in (("boot", boot, 120), ("super", system, 1800)):
            current["name"] = name
            self.write_partition(name, image, timeout, meter, from_data=built if name == "super" else None)
        progress.begin(START, "the data partition")
        self.format_userdata(always=format_data)
        progress.say("adding this computer's key", 0.1)
        self.write_keys()
        progress.say(f"{self.profile.stock}'s files from the backup", 0.2)
        self.write_stock(stock)
        progress.say("starting the installed system", 0.3)
        self.normal()
        progress.say("removing the build's files", 0.9)
        self.remove_build()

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
        """From the maintenance stage 1 into the installed system: clear the recovery request.

        Stage 1 makes new host keys on every boot, also one the dev loop did not start (edl-ng's reset after dev
        edl): the old key goes, and the stage 1 that answers proves itself first, as connect has it do.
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
        """Start the maintenance stage 1, which then stays until "dev normal".

        From fastboot with the ABL's reboot-recovery (it keeps the request in misc), from Linux
        through it.
        """
        (self.work / "state.json").unlink(missing_ok=True)
        self.to_fastboot()
        self.fastboot("reboot", "recovery")
        # From fastboot nothing else answers: connect retries until stage 1 does.
        if self.connect(flashed=False) != "recovery":
            msg = "the maintenance stage 1 did not start from recovery"
            raise RuntimeError(msg)

    def wait_installed(self, previous_boot: str = "") -> None:
        """Wait for the installed system's systemd, reached over the USB link.

        Its install ID and the SoC serial (same_headset) prove it is this headset's. With @p previous_boot, the boot
        of that ID does not count: it is the one going down.
        """

        def installed() -> None:
            # The maintenance stage 1 makes new host keys on every boot; the installed system keeps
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

        "maintenance" (stage 1 from recovery) or "installed" (the installed system's systemd), by
        PID 1 and the kernel command line. When nothing answered for a while, the link gets what it needs
        once (link_retry: a headset's own, such as a maintenance system that needs the Windows NCM initialization).
        """
        started = self.clock.monotonic()
        initialized = [False]

        def which() -> str:
            # The maintenance stage 1 makes new host keys on every boot; the installed system keeps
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
                return "maintenance"
            msg = "neither the installed system nor the maintenance stage 1 is running"
            raise RuntimeError(msg)

        return self.until("stage 1 or the installed system", 240, which)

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

    def maintenance_running(self) -> bool:
        """Tell whether this computer's maintenance stage 1 answers now, started from recovery and authenticated."""
        (self.work / "known_hosts").unlink(missing_ok=True)  # stage 1 makes new host keys on every boot
        command = f"test -e {contract.TEST_AUTHENTICATED} && grep -qw {PART_MARK}recovery /proc/cmdline && echo ready"
        try:
            output = self.ssh(command, 10, check=False)
        except subprocess.TimeoutExpired:
            return False
        return output.strip().splitlines()[-1:] == ["ready"]

    def to_edl(self) -> None:
        """From the stock system (ADB, as enter_edl) or our own (SSH) into EDL mode, as the one EDL device there.

        Our systems restart with the argument "edl", which the headset's kernel turns into EDL mode (qcom_scm sets the
        boot ROM's bit, the restart is a warm one); the reboot program -r passes it in stage 1, which has no systemd. A
        kernel without that restart starts the system again instead, and the wait runs out saying so.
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
        """Write the dev image to recovery, where it starts as the maintenance stage 1."""
        image = self.work / MAINTENANCE_IMAGE
        if not image.exists():
            msg = "run overpressure dev image first"
            raise ValueError(msg)
        self.s.require("adb_serial", "fastboot_serial")
        self.flash_boot(image, "recovery")
        print("dev image flashed to recovery; the maintenance stage 1 is starting")

    def reboot(self) -> None:
        """Reboot the headset, also from fastboot, where a device deadline leaves it; no flash needed.

        It starts the maintenance stage 1 while misc holds its request (dev recovery), else what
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

    def restore(self, *, installed: bool = False, only: str | None = None) -> None:
        """Leave the loop: the backup's stock boot image, then the stock system. ABL stays engineering.

        With the system installed (dev install, as this computer's record says or @p installed tells
        for a headset another computer installed), the stock system's system, recovery and data come back too;
        @p only: one part of that (restore_installed).
        """
        self.s.require("adb_serial", "fastboot_serial")
        if installed or only or (self.work / INSTALLED).exists():
            self.restore_installed(only)
            return
        stock, expected = self.stock_boot()
        if backup.digest(stock) != expected:
            msg = f"{stock} differs from the backup manifest"
            raise RuntimeError(msg)
        self.flash_boot(stock)
        (self.work / "state.json").unlink(missing_ok=True)
        print(f"{self.profile.stock}: {self.wait_stock()}")

    def restore_installed(self, only: str | None = None) -> None:
        """Bring back the stock system as the backup has it, from the maintenance stage 1.

        Super and boot are written back (checked against the manifest, read back), userdata and
        metadata wiped (the stock system's own data was not in the backup; it formats both and starts its
        first-time setup), misc cleared; then stock recovery goes back through fastboot, and PICO
        OS starts. @p only: one of those parts (RESTORE_PARTS), from where the installer's earlier
        tasks left the headset: system and data in a running maintenance stage 1, recovery from it
        or from fastboot.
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
            # A fresh maintenance boot from wherever the headset is: the installed system, the
            # maintenance stage 1 or fastboot (connect alone waits for a stage 1 that may not run).
            self.recovery()
        if "system" in parts:
            self.check_battery()
            self.write_partition("super", images["super"], 3600)
            self.write_partition("boot", images["boot"], 300)
        if "data" in parts:
            self.wipe_data()
        if "recovery" not in parts:
            return
        self.restore_partition("recovery")
        (self.work / INSTALLED).unlink(missing_ok=True)
        (self.work / "state.json").unlink(missing_ok=True)
        print(
            f"{self.profile.stock} is starting with fresh data: its first-time setup follows on the headset "
            "(adb stays off until developer mode is enabled again)"
        )


class QualcommMaintenance[S: DeviceSettings](edl.QualcommHeadset[S], Maintenance[S]):
    """A Qualcomm headset's maintenance client: its adb and EDL steps (edl.QualcommHeadset) with its own systems.

    A headset's development class derives from this, not from the two in either order: after a stale EDL session's
    restart, EDL mode is entered again from whatever starts, the maker's system or our own (Maintenance's), where the
    adb and EDL steps alone know only the maker's; and Maintenance's placeholders for those steps stay behind them.
    """

    def again_in_edl(self) -> None:
        """Enter EDL mode again after free_edl's normal restart, from the stock system or our own (Maintenance's)."""
        Maintenance.again_in_edl(self)


class InRun[S: DeviceSettings](Modes[S]):
    """A headset's maintenance client inside an installer task: replug asks, the serials it learns recorded.

    A stop ends its waits, one that runs out asks for a replug (install.replug_until), and a fastboot serial it
    learns is recorded as the unlock records it. Mixed in before the headset's own class: class AskingDev(InRun,
    Dev). The headset's class names its USB modes and may name why its USB link is up without its address.
    """

    ctx: install.Context
    #: The client's waits in the owner's words.
    WAITS: ClassVar[dict[str, str]] = {
        "fastboot": "fastboot mode",
        "NCM gadget": "the maintenance system",
        "stage-1 SSH": "the maintenance system",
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

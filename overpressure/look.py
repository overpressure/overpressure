# SPDX-License-Identifier: Unlicense
"""A headset on USB, looked at without changing it (Headset.assess): the executor's part, since 1.16.

The quickest first, each bounded by seconds: the USB bus for EDL mode (enumeration only: an EDL loader's session
would have to be ended by hand; without pyusb this system's own device listing, read once), the bootloader when the
bus holds the headset in fastboot mode, its maker's system over adb, our own system on its USB network (SSH's port,
then its first process, over this computer's key), and the maker's system without USB debugging. Where neither the
bus nor a listing can be read, the bootloader is asked last. Nothing is written, restarted or started on the
headset. A headset's look derives from Look and answers what is its own: its maker's system (maker_system), its
bootloader (bootloader), and the workflows that fit.
"""

from __future__ import annotations

import socket
import subprocess
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from . import REPO, install, ssh
from . import headset as headsets
from .headset import Found
from .maintenance import INSTALLED, PART_MARK
from .process import run
from .qualcomm import usb_count, usb_ids

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from .localconfig import DeviceSettings
    from .process import Timing
    from .usbaccess import UsbMode

#: How long our own system's SSH port may take to answer.
PORT_SECONDS = 1.5
#: What our own system is asked over SSH, after a line of its own (ANSWERED: what SSH itself prints, such as a refused
#: key, comes before it or alone): its first process (systemd: the installed system), whether it was started from
#: recovery (the maintenance system), and its battery.
ANSWERED = "overpressure-look"
OWN_SYSTEM = (
    f"echo {ANSWERED}; cat /proc/1/comm; grep -qw {PART_MARK}recovery /proc/cmdline && echo recovery || echo boot; "
    "cat /sys/class/power_supply/battery/capacity; grep -h '^commit=' /usr/share/*/version 2>/dev/null | head -n 1"
)
#: The installed image's record of the headset's tree it was built from (build-userspace.sh's version file).
BUILT = "commit="
NOT_ANSWERING = "The headset is on USB but does not answer yet. Wait a moment; if it stays so, restart it."
NO_KEY = "This computer did not install the system on it and has no key for it."
EDL_WAY_OUT = "Hold the power button for about 10 s to restart it."


def port_open(host: str, port: int, seconds: float) -> bool:
    """Tell whether @p host accepts a TCP connection on @p port within @p seconds."""
    try:
        with socket.create_connection((host, port), timeout=seconds):
            return True
    except OSError:
        return False


@dataclass
class Look:
    """One look at the headset @p settings name; tests pass fakes for the programs, the port and the bus."""

    settings: DeviceSettings
    work: Path  #: this computer's SSH key for the headset (the maintenance client's work folder)
    out: Path  #: the installer's records (install.OUT): what this computer installed
    codename: str
    runner: Callable[..., str] = run
    port_open: Callable[[str, int, float], bool] | None = None
    bus: Callable[[int, int], int | None] = usb_count
    #: This system's own listing of USB devices (vendor, product), where the bus cannot be read: read once a look.
    listing: Callable[[], list[tuple[int, int]]] | None = usb_ids
    backup_there: Callable[[], bool] = lambda: True  #: whether this computer has the headset's backup (Restore)
    clock: Timing = time
    host: str = "172.16.42.1"  #: our own system's address on the USB link
    devices: Path = REPO / "devices"  #: where this computer's headset support lies (the downloaded headset.json)
    _listed: list[tuple[int, int]] | None = field(default=None, init=False, repr=False)

    #: The maker's system with USB debugging off (its setup), and what to do then; None: it shows no such mode.
    STOCK_WITHOUT_DEBUGGING: ClassVar[UsbMode | None] = None
    TURN_ON_DEBUGGING: ClassVar[str] = ""
    STOCK: ClassVar[str] = "the stock system"

    # -- what a headset answers ------------------------------------------------------------------
    def maker_system(self) -> Found | None:
        """Return the maker's system when it answers over adb; None when it does not."""
        return None

    def bootloader(self) -> Found | None:
        """Return the headset in its bootloader (fastboot); None when it does not answer there."""
        return None

    def edl_workflows(self) -> tuple[str, ...]:
        """Return what fits a headset in EDL mode: the restore with this computer's backup."""
        return ("restore",) if self.backup_there() else ()

    # -- the look ---------------------------------------------------------------------------------
    def found(self, modes: tuple[UsbMode, ...], edl: UsbMode) -> Found:
        """Return what runs on the headset, and the workflows that fit (the headset's keys: install, upgrade, ...)."""
        self._listed = None  # this look's own listing, read when the bus cannot be
        if self.count(edl):
            return Found(headsets.EDL, "Emergency download mode", workflows=self.edl_workflows(), note=EDL_WAY_OUT)
        fastboot = next((m for m in modes if m.name.startswith("fastboot")), None)
        in_fastboot = self.count(fastboot) if fastboot is not None else 0  # None: the bus cannot tell here
        # adb answers at once; our own system may take the port's timeout.
        probes: list[Callable[[], Found | None]] = [self.maker_system, self.own_system]
        if in_fastboot:
            probes.insert(0, self.bootloader)
        elif in_fastboot is None:
            probes.append(self.bootloader)
        for probe in probes:
            found = probe()
            if found is not None:
                return found
        off = self.STOCK_WITHOUT_DEBUGGING
        if off is not None and self.count(off):
            return Found(headsets.MAKER, self.STOCK, workflows=("install",), note=self.TURN_ON_DEBUGGING)
        if any(self.count(mode) for mode in modes):
            return Found(headsets.UNKNOWN, note=NOT_ANSWERING)
        return Found(headsets.ABSENT)

    def count(self, mode: UsbMode) -> int | None:
        """Return how many devices of @p mode are on USB: the bus, else this system's own listing; None: neither."""
        ids = (int(mode.vendor, 16), int(mode.product, 16))
        found = self.bus(*ids)
        if found is not None or self.listing is None:
            return found
        if self._listed is None:
            self._listed = self.listing()
        return self._listed.count(ids)

    def own_system(self) -> Found | None:
        """Return our own system when it answers on the USB network: installed, or the maintenance one."""
        if not (self.port_open or port_open)(self.host, 22, PORT_SECONDS):
            return None
        release = install.installed_release(self.codename, self.out)
        ours = (self.work / INSTALLED).is_file()  # what the upgrade and the check need (Headset.workflow_problem)
        version = "" if not release or release == "development checkout" else release.split()[0]
        argv = ssh.argv(
            self.settings.ssh, self.work / "id_ed25519", self.work / "look_known_hosts", f"root@{self.host}", OWN_SYSTEM
        )
        (self.work / "look_known_hosts").unlink(missing_ok=True)  # the maintenance system makes new keys each boot
        try:
            output = [line.strip() for line in self.runner(argv, 10, check=False).splitlines()]
        except (OSError, subprocess.SubprocessError):
            output = []
        lines = output[output.index(ANSWERED) + 1 :] if ANSWERED in output else []
        if len(lines) < 2 or lines[1] not in ("boot", "recovery"):  # noqa: PLR2004  # its first process, where it started
            return Found(headsets.OVERPRESSURE, "overpressure", version, workflows=("restore",), note=NO_KEY)
        facts = []
        if lines[2:3] and lines[2].isdigit():
            facts.append(("Battery", f"{lines[2]} %"))
        if lines[0] == "systemd" and lines[1] == "boot":
            facts.insert(0, ("Running", "Installed system"))
            workflows: tuple[str, ...] = ("upgrade", "check", "restore")
        else:
            facts.insert(0, ("Running", "Maintenance system"))
            workflows = ("install", "restore")
        built = next((line.removeprefix(BUILT) for line in lines[2:] if line.startswith(BUILT)), "")
        if lines[0] == "systemd" and built:
            facts.append(("Built from", self.built_from(built)))
        if ours:
            facts.append(("Installed by", "This computer"))
        return Found(headsets.OVERPRESSURE, "overpressure", version, tuple(facts), workflows)

    def built_from(self, commit: str) -> str:
        """Return the installed system's tree commit, short, beside the support this computer has (headset.json)."""
        here = str(headsets.manifest(self.devices / self.codename).get("commit") or "")
        if not here or here.startswith(commit) or commit.startswith(here):
            return commit[:7] + (" (this support's)" if here else "")
        return f"{commit[:7]} (the support here: {here[:7]})"

    def adb_rows(self, adb: str) -> dict[str, str]:
        """Return adb's devices by serial with their state (device, unauthorized, recovery, sideload, ...)."""
        output = self.runner([adb, "devices"], 15, check=False)
        rows = {}
        for line in output.splitlines()[1:]:
            words = line.split()
            if len(words) >= 2:  # noqa: PLR2004  # the serial and the state
                rows[words[0]] = words[1]
        return rows

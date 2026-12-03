# SPDX-License-Identifier: Unlicense
"""A headset on USB, looked at without changing it (Headset.assess): the executor's part.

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

from . import catalogue, install, ssh, tools
from . import headset as headsets
from .headset import Found
from .process import run
from .qualcomm import usb_count, usb_ids
from .recovery import INSTALLED, PART_MARK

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
#: recovery (overpressure's recovery), its battery, and the installed image's commit and flavour.
ANSWERED = "overpressure-look"
#: What ssh says when the system refuses every key offered.
DENIED = "Permission denied"
OWN_SYSTEM = (
    f"echo {ANSWERED}; cat /proc/1/comm; grep -qw {PART_MARK}recovery /proc/cmdline && echo recovery || echo boot; "
    "cat /sys/class/power_supply/battery/capacity; grep -h '^commit=' /usr/share/*/version 2>/dev/null | head -n 1; "
    "grep -h '^flavour=' /usr/share/*/version 2>/dev/null | head -n 1"
)
#: The installed image's record of the headset's tree commit it was built from (build-userspace.sh's version file).
BUILT = "commit="
#: The installed image's flavour (headset.Flavour's key); an image built before flavours has none and is SteamOS.
FLAVOUR = "flavour="
#: The keys our system last refused (look.Look.own_system), in the work folder, and for how long the look does not
#: offer them again: each refused login counts against this computer (OpenSSH's PerSourcePenalties: 5 s each,
#: enforced from 15 s, up to 10 min), and a look every few seconds would soon have it refuse every connection, a key
#: that gets in among them.
REFUSED = "look_refused"
REFUSED_SECONDS = 600
NOT_ANSWERING = "The headset is on USB but does not answer yet. Wait a moment; if it stays so, restart it."
#: A headset on USB on a computer without adb, whose download failed: the reason follows.
NO_TOOLS = "The headset is on USB, but this computer has no adb to talk to it yet, and its download failed: "
NO_KEY = (
    "This computer did not install the system on it, and the system takes none of its keys. Restore to stock reaches "
    "it through overpressure's recovery, which takes any computer on the cable: with your own SSH private key, or "
    "started by hand. It needs the headset's backup: import it from the computer that installed it."
)
#: A headset another computer installed, which the owner's own key (Settings) reaches: no upgrade from here.
OTHER_COMPUTER = "Another computer installed it; your own SSH key (Settings) reaches it."
EDL_WAY_OUT = "Hold the power button for about 10 s to restart it."


def port_open(host: str, port: int, seconds: float) -> bool:
    """Tell whether @p host accepts a TCP connection on @p port within @p seconds."""
    try:
        with socket.create_connection((host, port), timeout=seconds):
            return True
    except OSError:
        return False


def fetch_tool(tool: tools.Tool) -> object:
    """Fetch the pinned host @p tool without a word (overpressure.tools.fetch): the look's default fetch."""
    return tools.fetch(tool, log=lambda _line: None)


#: The fetch a look uses unless it names its own (Look.fetch); the tests' stand-in downloads nothing.
DEFAULT_FETCH: Callable[[tools.Tool], object] = fetch_tool


@dataclass
class Look:
    """One look at the headset @p settings name; tests pass fakes for the programs, the port and the bus."""

    settings: DeviceSettings
    work: Path  #: this computer's SSH key for the headset (the recovery client's work folder)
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
    #: Fetches a pinned host tool (None: DEFAULT_FETCH): a fresh computer has adb only once something fetched it.
    fetch: Callable[[tools.Tool], object] | None = None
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
    def adb_problem(self) -> str:
        """Fetch the pinned platform-tools when this computer has no adb of its own yet; return why it failed, or "".

        The install's first task fetches them, but the look comes before it: without adb the maker's system answers
        nothing, and a fresh computer would take a headset in it for one that does not answer.
        """
        if self.settings.platform_tools or tools.installed(tools.PLATFORM_TOOLS):
            return ""
        try:
            (self.fetch or DEFAULT_FETCH)(tools.PLATFORM_TOOLS)
        except (OSError, ValueError) as exc:
            return str(exc)
        return ""

    def found(self, modes: tuple[UsbMode, ...], edl: UsbMode) -> Found:
        """Return what runs on the headset, and the workflows that fit (the headset's keys: install, upgrade, ...)."""
        self._listed = None  # this look's own listing, read when the bus cannot be
        if self.count(edl):
            return Found(headsets.EDL, "Emergency download mode", workflows=self.edl_workflows(), note=EDL_WAY_OUT)
        # Only a headset on USB is worth the download; one in EDL mode needs none.
        on_usb = [mode for mode in modes if self.count(mode)]
        problem = self.adb_problem() if on_usb else ""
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
        if on_usb:
            return Found(headsets.UNKNOWN, note=NO_TOOLS + problem if problem else NOT_ANSWERING)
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

    def keys(self) -> list[Path]:
        """Return the keys the look offers: this computer's, then the owner's own private key Settings names."""
        own = self.settings.path("ssh_private_key") if self.settings.ssh_private_key else None
        return [self.work / "id_ed25519", *([own] if own is not None and own.is_file() else [])]

    def answer(self, keys: list[Path]) -> list[str]:
        """Return our system's answer to OWN_SYSTEM over @p keys, after its ANSWERED line; [] for none.

        A refusal of the keys is recorded (REFUSED), so that the next looks do not offer them again for a while.
        """
        argv = ssh.argv(self.settings.ssh, keys, self.work / "look_known_hosts", f"root@{self.host}", OWN_SYSTEM)
        (self.work / "look_known_hosts").unlink(missing_ok=True)  # overpressure's recovery makes new keys each boot
        try:
            output = [line.strip() for line in self.runner(argv, 10, check=False).splitlines()]
        except (OSError, subprocess.SubprocessError):
            output = []
        lines = output[output.index(ANSWERED) + 1 :] if ANSWERED in output else []
        if len(lines) < 2 or lines[1] not in ("boot", "recovery"):  # noqa: PLR2004  # its first process, where it started
            if any(DENIED in line for line in output):  # the keys refused: not the link
                self.work.mkdir(parents=True, exist_ok=True)
                (self.work / REFUSED).write_text("\n".join(map(str, keys)) + "\n", encoding="utf-8")
            return []
        (self.work / REFUSED).unlink(missing_ok=True)
        return lines

    def refused_lately(self, keys: list[Path]) -> bool:
        """Tell whether our system refused these very @p keys within REFUSED_SECONDS (the work folder's REFUSED)."""
        marker = self.work / REFUSED
        try:
            same = marker.read_text(encoding="utf-8").split("\n")[:-1] == [str(key) for key in keys]
            return same and time.time() - marker.stat().st_mtime < REFUSED_SECONDS
        except OSError:
            return False

    def own_system(self) -> Found | None:
        """Return our own system when it answers on the USB network: installed, or overpressure's recovery."""
        if not (self.port_open or port_open)(self.host, 22, PORT_SECONDS):
            # Gone (it restarts, perhaps into overpressure's recovery): a refusal of the system before counts no more.
            (self.work / REFUSED).unlink(missing_ok=True)
            return None
        release = install.installed_release(self.codename, self.out)
        ours = (self.work / INSTALLED).is_file()  # what the upgrade and the check need (Headset.workflow_problem)
        version = "" if not release or release == "development checkout" else release.split()[0]
        # overpressure's recovery takes any computer, with or without a key; the installed system only the keys its
        # install enrolled. The same keys refused a moment ago: no login that fails again.
        keys = [key for key in self.keys() if key.is_file()]
        owners_key = any(key != self.work / "id_ed25519" for key in keys)
        lines = self.answer(keys) if not self.refused_lately(keys) else []
        if not lines:
            return Found(headsets.OVERPRESSURE, "overpressure", version, workflows=("restore",), note=NO_KEY)
        facts = []
        if lines[2:3] and lines[2].isdigit():
            facts.append(("Battery", f"{lines[2]} %"))
        if lines[0] == "systemd" and lines[1] == "boot":
            facts.insert(0, ("Running", "Installed system"))
            flavour = next((line.removeprefix(FLAVOUR) for line in lines[2:] if line.startswith(FLAVOUR)), "")
            facts.insert(1, ("System", headsets.FLAVOURS.get(flavour or headsets.STEAMOS.key, headsets.STEAMOS).name))
            workflows: tuple[str, ...] = ("upgrade", "check", "restore")
        else:
            facts.insert(0, ("Running", "overpressure's recovery"))
            workflows = ("install", "restore")
        built = next((line.removeprefix(BUILT) for line in lines[2:] if line.startswith(BUILT)), "")
        if lines[0] == "systemd" and built and version and catalogue.version_key(version) is None:
            version = f"{version} {built[:7]}"  # a branch's install: its commit, as the support's shows it
        if ours:
            facts.append(("Installed by", "This computer"))
        elif owners_key and lines[0] == "systemd" and lines[1] == "boot":  # the owner's own key got in
            facts.append(("Installed by", "Another computer"))
            workflows = ("check", "restore")
            return Found(headsets.OVERPRESSURE, "overpressure", version, tuple(facts), workflows, OTHER_COMPUTER)
        return Found(headsets.OVERPRESSURE, "overpressure", version, tuple(facts), workflows)

    def adb_rows(self, adb: str) -> dict[str, str]:
        """Return adb's devices by serial with their state (device, unauthorized, recovery, sideload, ...)."""
        output = self.runner([adb, "devices"], 15, check=False)
        rows = {}
        for line in output.splitlines()[1:]:
            words = line.split()
            if len(words) >= 2:  # noqa: PLR2004  # the serial and the state
                rows[words[0]] = words[1]
        return rows

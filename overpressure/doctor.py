# SPDX-License-Identifier: Unlicense
"""What this host has and lacks for a headset's workflow: overpressure doctor.

Every check names what it is needed for (the builds, working on the headset, ...), what was found, how to fix
it when it is missing, and whose it is (its role): the owner's (what this computer must have), the
installer's (what the installer downloads or records itself) or development's (what only work on the tooling
needs). `overpressure doctor` shows the owner's; --development shows all. The checks only look: they run version
queries, read files and settings, and install, build or register nothing. The generic ones cover
the host (Python, its pinned packages, OpenSSH) and the build container, where
every Linux-root step runs (its engine installed and running, its image, the aarch64 handler; the
image holds every Linux tool of the builds by construction); a headset adds its own through
Headset.dependencies(), built from the checks here that every Qualcomm Android headset shares (its
DeviceSettings, the EDL backup and tools, adb and fastboot, the USB access: udev rules on Linux, drivers on
Windows; the Windows USB link) and its own.
"""

from __future__ import annotations

import dataclasses
import importlib.metadata
import importlib.util
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import REPO, linux, localconfig, usbaccess, usblink, windows_ncm

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from .headset import Headset
    from .localconfig import DeviceSettings

OK, MISSING, OPTIONAL, WARNING = "ok", "missing", "optional", "warning"
MARK = {OK: "ok", MISSING: "MISSING", OPTIONAL: "optional", WARNING: "warning"}
#: What the checks of a headset's settings and tools are needed for, unless the headset names it.
HEADSET = "working on the headset"
EDL = "EDL"
#: The fixes' common beginning: the pinned host tools.
FETCH = "overpressure tools"
#: What the build container's checks are needed for: builds on this computer, the owner's choice (a headset
#: may build its own system, as the PICO 4 does), so they are never missing.
BUILDS = "builds on this computer (build container)"
#: Whose a check is (Check.role): what the owner must have on this computer; what the installer
#: downloads or records itself (the host tools, the serials, the backup, the unlock files); what only
#: development needs (the build container, the acceptance runner's link).
OWNER, INSTALLER, DEVELOPMENT = "owner", "installer", "development"


@dataclass(frozen=True)
class Check:
    """One thing the workflow needs, and whether this host has it."""

    name: str
    needed_for: str  #: the part of the workflow that needs it
    status: str  #: ok, missing (needed), optional (missing, not needed), warning
    detail: str = ""  #: what was found, or why it is missing
    fix: str = ""  #: how to get it, when it is not ok
    role: str = OWNER  #: whose it is: OWNER, INSTALLER or DEVELOPMENT


def run_tool(argv: Sequence[str], timeout: float = 30) -> tuple[int, str]:
    """Return a program's exit status and combined output; (127, reason) when it cannot start."""
    try:
        process = subprocess.run(  # noqa: S603  # the checks' fixed version queries, no shell
            [str(a) for a in argv],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            cwd=REPO,
        )
    except FileNotFoundError:
        return 127, f"{argv[0]}: not found"
    except OSError as exc:
        return 127, f"{argv[0]}: {exc}"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]}: no answer within {timeout:.0f} s"
    return process.returncode, process.stdout.decode("utf-8", "replace").strip()


def has_module(name: str) -> bool:
    """Tell whether this Python can import the top-level module @p name, without importing it."""
    return importlib.util.find_spec(name) is not None


@dataclass
class Host:
    """What the checks may ask of this host; tests pass fakes."""

    platform: str = sys.platform
    run: Callable[[Sequence[str], float], tuple[int, str]] = run_tool
    which: Callable[[str], str | None] = shutil.which
    linux_cache: dict[str, dict[str, str]] = field(default_factory=dict)
    has_module: Callable[[str], bool] = has_module

    @property
    def engine(self) -> str:
        """Return the container engine's program (overpressure/linux.py)."""
        return linux.engine(self.which)

    def container_ready(self) -> bool:
        """Tell whether the build container's image is built."""
        return self.run([self.engine, "image", "inspect", linux.image()], 30)[0] == 0

    def linux(self, script: str, timeout: float = 90) -> dict[str, str]:
        """Return the KEY=VALUE lines that @p script prints in the build container (a probe: unnamed).

        {} when the image is not pulled (the checks name it); cached per script.
        """
        if script not in self.linux_cache:
            if not self.container_ready():
                self.linux_cache[script] = {}
                return {}
            code, out = self.run(linux.run_argv(["bash", "-c", script], tool=self.engine), timeout)
            values = {}
            for line in out.splitlines():
                key, sep, value = line.partition("=")
                if sep and key.strip().isidentifier():
                    values[key.strip()] = value.strip()
            self.linux_cache[script] = values if code == 0 else {}
        return self.linux_cache[script]


def version_check(host: Host, name: str, argv: Sequence[str], needed_for: str, fix: str) -> Check:
    """Check a program that answers a version query: its first output line, or how to get it."""
    code, out = host.run(argv, 30)
    if code == 0:
        return Check(name, needed_for, OK, (out.splitlines() or [""])[0][:120])
    return Check(name, needed_for, MISSING, (out.splitlines() or [""])[-1][:120], fix)


def env_check(root: Path = REPO, needed_for: str = HEADSET) -> Check:
    """Check that overpressure has records of the headset (its serials), or a developer's .env names them.

    Named ".env", as the interface knows it; the installer provides what it checks.
    """
    found = next((p for p in (root / localconfig.RECORDS, root / ".env") if p.exists()), None)
    return Check(
        ".env",
        needed_for,
        OK if found else MISSING,
        str(found) if found else "nothing recorded about the headset yet",
        "" if found else "the installer records the headset's serials when it finds it",
        INSTALLER,
    )


def serial_checks(settings: DeviceSettings, needed_for: str = HEADSET, edl_needed_for: str = EDL) -> list[Check]:
    """Check that the headset's adb, fastboot and EDL serials are set."""
    checks = []
    for name, what in (
        ("adb_serial", "adb devices"),
        ("fastboot_serial", "fastboot devices"),
        ("edl_serial", "edl-ng's Serial Number"),
    ):
        value = getattr(settings, name)
        checks.append(
            Check(
                settings.key(name),
                needed_for if name != "edl_serial" else edl_needed_for,
                OK if value else MISSING,
                "set" if value else "empty",
                "" if value else f"the installer records it when it finds the headset ({what})",
                INSTALLER,
            )
        )
    return checks


def backup_check(folder: Path, needed_for: str = HEADSET, fix: str = "overpressure device backup") -> Check:
    """Check the EDL backup: its manifest, and every file in it present at its recorded size.

    The images are not hashed here (gigabytes); every write checks them against the manifest.
    """
    manifest = folder / "manifest.json"
    try:
        files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError) as exc:
        return Check("EDL backup", needed_for, MISSING, f"{manifest}: {exc}"[:120], fix, INSTALLER)
    short = [
        name
        for name, entry in files.items()
        if not (folder / name).is_file() or (folder / name).stat().st_size != entry.get("size")
    ]
    if short:
        return Check(
            "EDL backup",
            needed_for,
            MISSING,
            f"{len(short)} of {len(files)} files missing or of another size: " + ", ".join(short[:3]),
            fix,
            INSTALLER,
        )
    return Check(
        "EDL backup", needed_for, OK, f"{len(files)} files (sizes; every write checks their hashes)", role=INSTALLER
    )


def loader_check(
    settings: DeviceSettings, needed_for: str = EDL, fix: str = "the headset's signed Firehose loader"
) -> Check:
    """Check that the Firehose loader the loader setting names is there."""
    loader = settings.path("loader")
    return Check(
        "Firehose loader",
        needed_for,
        OK if loader.is_file() else MISSING,
        str(loader) if loader.is_file() else f"no {loader}",
        "" if loader.is_file() else fix,
        INSTALLER,
    )


def edl_tool_check(host: Host, settings: DeviceSettings, needed_for: str = EDL) -> Check:
    """Check that edl-ng is there: the edl setting's, the fetched one or one on PATH.

    A setting that names a missing file is what to fix: fetching the tools would not change it.
    """
    edl = settings.edl_program()
    found = edl.is_file() or (not edl.is_absolute() and host.which(str(edl)))
    fix = FETCH
    if settings.edl:
        fix = f"{settings.key('edl')} names a file that is not there: remove it to use the fetched edl-ng"
    return Check(
        "edl-ng",
        needed_for,
        OK if found else MISSING,
        str(edl) if found else f"no {edl}",
        "" if found else fix,
        INSTALLER,
    )


def tool_checks(host: Host, settings: DeviceSettings, needed_for: str = HEADSET) -> list[Check]:
    """Check adb and fastboot by their version queries."""
    fix = FETCH + f" (or Android platform-tools of your own, in {settings.key('platform_tools')})"
    return [
        dataclasses.replace(version_check(host, name, argv, needed_for, fix), role=INSTALLER)
        for name, argv in (
            ("adb", [settings.tool("adb"), "version"]),
            ("fastboot", [settings.tool("fastboot"), "--version"]),
        )
    ]


def ncm_checks(host: Host, settings: DeviceSettings) -> list[Check]:
    """Windows only: the Python with pyusb and libusb-package, and UsbDk behind it."""
    if host.platform != "win32":
        return []
    needed_for = "the USB network link on Windows"
    fix = PACKAGE_FIX + " (pyusb, libusb-package), and UsbDk: winget install daynix.UsbDk (admin)"
    python = settings.ncm()
    if python is None:
        detail = f"this Python lacks pyusb or libusb-package, and no {settings.key('ncm_python')}"
        return [Check("NCM Python", needed_for, MISSING, detail, fix, DEVELOPMENT)]
    code, out = host.run(windows_ncm.command(python), 30)
    try:
        state = json.loads(out.splitlines()[-1]) if code == 0 and out else {}
    except ValueError:
        state = {}
    if state.get("status") == "ready":
        versions = ", ".join(f"{k} {v}" for k, v in (state.get("dependencies") or {}).items())
        return [Check("NCM Python and UsbDk", needed_for, OK, versions, role=DEVELOPMENT)]
    last = (out.splitlines() or ["no answer"])[-1][:120]
    return [Check("NCM Python and UsbDk", needed_for, MISSING, last, fix, DEVELOPMENT)]


def link_check(
    host: Host, gadget: usblink.Gadget, needed_for: str = HEADSET, found: Sequence[usblink.Link] | None = None
) -> list[Check]:
    """Linux only, while the headset's own system is plugged in: its USB network link has the headset's lease.

    Another NetworkManager profile can take the headset's interface (usblink); nothing to check without it.
    """
    if host.platform != "linux":
        return []
    found = usblink.links(gadget) if found is None else found
    if not found:
        return []
    name = "the headset's USB network link"
    wrong = usblink.problem(gadget, found, platform=host.platform, nmcli=host.which("nmcli") is not None)
    if not wrong:
        return [Check(name, needed_for, OK, f"{found[0].name} has {gadget.host_ip}")]
    detail, _, commands = wrong.partition("\n\n")
    return [Check(name, needed_for, MISSING, detail, commands.replace("\n", " && "))]


def usb_check(  # noqa: PLR0913  # the host and the modes; where the rules and the distribution are keyword-only
    host: Host,
    modes: Sequence[usbaccess.UsbMode],
    needed_for: str = HEADSET,
    *,
    dirs: Sequence[Path] = usbaccess.RULE_DIRS,
    release: Path = usbaccess.OS_RELEASE,
    groups: Iterable[str] | None = None,
) -> list[Check]:
    """Linux only: check that the installed udev rules let this user open each of the headset's USB @p modes.

    A mode that carries a drive also needs udev's watch on it off: the watch's loop on a drive the
    headset changes keeps udev busy, and the headset's network link then never comes up.
    The fix installs the distribution's Android udev rules, or names the rules to add where none cover
    a mode; overpressure installs nothing itself.
    """
    if host.platform != "linux" or not modes:
        return []
    missing, files = usbaccess.missing_modes(modes, dirs=dirs, groups=groups)
    watched = usbaccess.watched_modes(modes, files)
    name = "USB access to the headset"
    if not missing and not watched:
        named = ", ".join(m.name for m in modes if m.access)
        return [Check(name, needed_for, OK, "udev rules let you use it" + (f" in {named}" if named else ""))]
    details = []
    if missing:
        details.append("no udev rule lets you use it in " + ", ".join(m.name for m in missing))
    if watched:
        details.append(
            "udev watches its drive in " + ", ".join(m.name for m in watched) + ", which can keep its network link down"
        )
    fix = usbaccess.fix(missing, release=release, files=files, watched=watched)
    return [Check(name, needed_for, MISSING, "; ".join(details), fix)]


def driver_check(
    host: Host, modes: Sequence[usbaccess.UsbMode], needed_for: str = HEADSET, *, inf: Path | None = None
) -> list[Check]:
    """Windows only: check that a driver package is installed for each of the headset's USB @p modes that needs one.

    Without it the headset is on the bus in that mode, but adb, fastboot and edl-ng do not see it, and a workflow
    that takes it there stops half-way; the check reads the installed packages (usbaccess.missing_drivers), so the
    headset need not be connected. overpressure installs no driver itself.
    """
    wanted = [mode for mode in modes if mode.driver]
    if host.platform != "win32" or not wanted:
        return []
    missing = usbaccess.missing_drivers(wanted, inf=inf)
    name = "USB drivers for the headset"
    if not missing:
        return [Check(name, needed_for, OK, "installed for " + ", ".join(mode.name for mode in wanted))]
    detail = "no driver for " + ", ".join(f"{mode.name} ({usbaccess.hardware_id(mode)})" for mode in missing)
    return [Check(name, needed_for, MISSING, detail, "; ".join(f"install {mode.driver}" for mode in missing))]


#: The pinned packages (pyproject.toml) and what works without them.
PACKAGE_FIX = "the app brings it with its Python; in a development checkout, uv sync"


def package_checks(host: Host) -> list[Check]:
    """Check the pinned Python packages: brotli for the stock OTA, pyusb with libusb for EDL devices, truststore.

    Without brotli the brotli command decompresses (missing only when neither is there); without
    pyusb this system's own listing counts EDL devices.
    """
    checks = []
    if host.has_module("brotli"):
        checks.append(Check("brotli (Python)", "the stock firmware", OK, "the package decompresses the OTA"))
    else:
        command = host.which("brotli")
        checks.append(
            Check(
                "brotli (Python)",
                "the stock firmware",
                OPTIONAL if command else MISSING,
                f"not installed; the brotli command at {command} decompresses instead"
                if command
                else "not installed, and no brotli command",
                PACKAGE_FIX,
            )
        )
    usb = host.has_module("usb") and host.has_module("libusb_package")
    checks.append(
        Check(
            "pyusb and libusb-package",
            EDL,
            OK if usb else OPTIONAL,
            "count EDL devices" if usb else "not installed; EDL devices are counted by this system's own listing",
            "" if usb else PACKAGE_FIX,
        )
    )
    trusted = host.has_module("truststore")
    checks.append(
        Check(
            "truststore (Python)",
            "downloads",
            OK if trusted else OPTIONAL,
            "HTTPS is verified by this system's own verifier"
            if trusted
            else "not installed: Python's own verifier, which on Windows trusts only the roots already in its"
            " certificate store",
            "" if trusted else PACKAGE_FIX,
        )
    )
    return checks


def host_checks(host: Host, *, builds: bool = True) -> list[Check]:
    """Return the checks every headset's workflow shares; @p builds False leaves out the build container's."""
    checks = []
    version = sys.version_info
    checks.append(
        Check(
            "Python",
            "everything",
            OK if version >= (3, 12) else MISSING,
            f"{version.major}.{version.minor}.{version.micro}",
            "Python 3.12 or newer (the app's own)",
        )
    )
    checks.extend(package_checks(host))
    for tool in ("ssh", "ssh-keygen"):
        path = host.which(tool)
        checks.append(
            Check(
                tool,
                "working on the headset",
                OK if path else MISSING,
                path or "not on PATH",
                ""
                if path
                else 'OpenSSH (Windows 10/11: optional feature "OpenSSH Client"; Linux: apt install openssh-client)',
            )
        )
    if builds:
        checks.extend(dataclasses.replace(c, role=DEVELOPMENT) for c in container_checks(host))
    return checks


#: The one fix for the builds' engine, whichever the owner picks and however it runs its containers.
ENGINE = "Docker or Podman"
ENGINE_FIX = "install Docker (docs.docker.com/get-docker) or Podman (podman.io) and have it running"
BINFMT_FIX = "none needed: each build registers it; if a build fails on it: overpressure container binfmt"
#: The memory the userspace build wants in the container: its C++ units take about 1.5 GiB a job.
ENGINE_MEMORY = 8 << 30
MEMORY_FIX = (
    "give the engine 8 GiB or more (Docker Desktop: Settings, Resources, Memory limit; "
    "Podman: podman machine set --memory)"
)


def engine_memory(info: str) -> int | None:
    """Return the engine's memory in bytes from its info output, or None when it names none.

    Docker prints "Total Memory: 15.63GiB", Podman "memTotal: 16777404416".
    """
    for line in info.splitlines():
        key, _, value = line.strip().partition(":")
        value = value.strip()
        if key == "memTotal" and value.isdigit():
            return int(value)
        if key == "Total Memory":
            for unit, shift in (("GiB", 30), ("MiB", 20)):
                if value.endswith(unit):
                    try:
                        return int(float(value[: -len(unit)]) * (1 << shift))
                    except ValueError:
                        return None
    return None


#: The aarch64 handler by its ELF magic, whatever it is named, with its flags; the engine's architecture.
BINFMT_PROBE = (
    "echo arch=$(uname -m); for f in /proc/sys/fs/binfmt_misc/*; do grep -qsx enabled $f && "
    "grep -qsx 'magic 7f454c460201010000000000000000000200b700' $f && "
    "echo binfmt=${f##*/} $(sed -n 's/^flags: //p' $f) && break; done; true"
)


def container_checks(host: Host) -> list[Check]:
    """Check the build container, for builds on this computer: Docker or Podman answers, its image, the handler.

    Only whether an engine answers counts: how it runs its containers (a VM, WSL, a service,
    rootless) is the owner's choice and none of the builds' business.
    """
    tool = host.engine
    if host.which(tool) is None:
        return [Check(ENGINE, BUILDS, OPTIONAL, "neither docker nor podman is on PATH", ENGINE_FIX)]
    code, out = host.run([tool, "info"], 30)
    if code != 0:
        last = (out.splitlines() or ["no answer"])[-1][:120]
        return [Check(ENGINE, BUILDS, OPTIONAL, f"{Path(tool).name} does not answer: {last}", ENGINE_FIX)]
    checks = [Check(ENGINE, BUILDS, OK, Path(tool).name)]
    memory = engine_memory(out)
    if memory is not None and memory < ENGINE_MEMORY:
        checks.append(
            Check(
                "build container memory",
                BUILDS,
                WARNING,
                f"{memory / 2**30:.1f} GiB: the userspace build runs fewer jobs and takes much longer",
                MEMORY_FIX,
            )
        )
    if not host.container_ready():
        fix = "overpressure container pull"
        checks.append(Check("build container image", BUILDS, OPTIONAL, f"{linux.image()} not pulled", fix))
        return checks
    checks.append(Check("build container image", BUILDS, OK, linux.image()))
    state = host.linux(BINFMT_PROBE)
    arch, found = state.get("arch", ""), state.get("binfmt", "")
    name, _, flags = found.partition(" ")
    if arch and arch != "x86_64":
        checks.append(Check("aarch64 handler", BUILDS, OK, f"the engine is {arch}: it runs arm64 programs itself"))
    elif "F" in flags:
        checks.append(Check("aarch64 handler", BUILDS, OK, f"{name}, flags {flags}"))
    else:
        detail = f"{name} without the F flag" if name else "none yet"
        checks.append(Check("aarch64 handler", BUILDS, OPTIONAL, detail + ": the build registers its own", BINFMT_FIX))
    return checks


def run(headset: Headset | None = None, host: Host | None = None, *, builds: bool = True) -> list[Check]:
    """Run every check: the host's, then the headset's.

    @p builds False runs none of the build container's: they start the container (a probe in it),
    which the installer does not need, and whose engine asks the owner to share the data folder with it.
    """
    host = host or Host()
    checks = host_checks(host, builds=builds)
    if headset is not None:
        for probe in headset.dependencies():
            try:
                checks.extend(probe(host))
            except Exception as exc:  # noqa: BLE001  # a broken probe must not hide the others
                checks.append(Check(getattr(probe, "__name__", "check"), "?", WARNING, f"the check failed: {exc}"))
    return checks


def failed(checks: Iterable[Check]) -> list[Check]:
    """Return the checks of what is needed and missing."""
    return [c for c in checks if c.status == MISSING]


def owners(checks: Iterable[Check]) -> list[Check]:
    """Return the owner's checks: what this computer must have; the installer gets the rest itself."""
    return [c for c in checks if c.role == OWNER]


def report(checks: Sequence[Check], *, hidden: int = 0) -> str:
    """Return the checks grouped by what they are needed for, the fixes below each missing one.

    @p hidden: how many checks the owner's view left out, which its last line names.
    """
    lines, groups = [], {}
    for check in checks:
        groups.setdefault(check.needed_for, []).append(check)
    width = max((len(c.name) for c in checks), default=10)
    for needed_for, group in groups.items():
        lines.append(f"{needed_for}:")
        for c in group:
            lines.append(f"  {MARK[c.status]:<8} {c.name:<{width}}  {c.detail}")
            if c.fix and c.status != OK:
                lines.append(f"  {'':<8} {'':<{width}}  -> {c.fix}")
    missing = failed(checks)
    lines.append("")
    lines.append(
        f"{len(missing)} missing"
        + (": " + ", ".join(c.name for c in missing) if missing else ": everything needed is there")
    )
    if hidden:
        lines.append(
            f"The installer downloads or records the rest itself ({hidden} more checks: overpressure doctor "
            "--development)."
        )
    return "\n".join(lines)

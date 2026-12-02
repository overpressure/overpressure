# SPDX-License-Identifier: Unlicense
"""What a headset gives overpressure: its identity, its commands and its workflow steps.

Each headset lives in its own repository (overpressure/<codename>, with its own releases) and is
dropped into devices/<codename>/ (overpressure/catalogue.py): its sources, image recipes, scripts,
tests and documents, and headset.json, which names the headset interface (API) it was made for; a
headset made for another one is listed as refused, not loaded. Its Python tooling, the package
devices/<codename>/tooling, exports HEADSET, an instance of a Headset subclass. The command line
passes each of its commands on to the module that implements it, and the window shows its steps:
each step is a command line with parameters, so everything the window does can be repeated in a
terminal word for word. A headset may also give an
installer's plan (install_plan: stages of tasks built on those commands, overpressure/install.py)
and what the window's finished page says and offers after it (after_install); with more than the
install (workflows and plan: an upgrade, the way back), the window asks which right after the
headset. backup_set and adopt_backup let the installer export and import its backup.

A new headset needs: devices/<codename>/tooling/__init__.py with HEADSET, the command modules
that build its images and talk to it (any transport: fastboot, ADB, EDL, SSH, ...), and the
steps that string them together. docs/develop/adding-a-headset.md walks through it.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import re
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import REPO

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from types import ModuleType

    from .fastboot import RamBootTarget
    from .install import Ask, Stage
    from .update import Build
    from .usbaccess import UsbMode

#: The headset interface, MAJOR.MINOR (docs/develop/adding-a-headset.md#the-headset-interface): each major this
#: overpressure runs, with its newest minor. A minor only adds to its major; a change that breaks one makes a new
#: major, and the old one stays, as its module overpressure.api.vMAJOR, until it is retired (RETIRED).
SUPPORTED: dict[int, int] = {2: 2}
#: The newest interface: what a new headset is made for.
API = f"{max(SUPPORTED)}.{SUPPORTED[max(SUPPORTED)]}"
#: The majors this overpressure no longer runs, each with the last overpressure version that ran it.
RETIRED: dict[int, str] = {1: "2026.11.0b1"}
#: A headset folder's description of itself: devices/<codename>/headset.json.
MANIFEST = "headset.json"
#: The interface from which a headset runs on overpressure's runtime (docs/internals/runtime.md) unless it says
#: otherwise:
#: one made for an older interface brings its own /init, PID 1 and preinit.
RUNTIME_SINCE = (1, 8)


@dataclass(frozen=True)
class Info:
    """What names and describes a headset."""

    codename: str  #: devices/<codename>, also the --device name
    name: str  #: the product's name
    soc: str = ""
    summary: str = ""


@dataclass(frozen=True)
class Flavour:
    """A system the install can put on a headset (docs/develop/adding-a-headset.md#flavours).

    Every flavour runs on the same kernel, recovery and hardware layer; each has its own image definition in
    overpressure/packages (headsets/CODENAME/KEY) and its own part of the build (overpressure/build/flavours/KEY.sh).
    """

    key: str  #: the build's --flavour, the installed system's record (flavour= in its version file)
    name: str  #: as the owner sees it
    summary: str  #: what it is, in a sentence
    #: It can be installed. One that cannot yet is still offered, with its note, and never chosen.
    available: bool = True
    note: str = ""


#: Valve's SteamOS as on the Steam Frame: every headset's first flavour, and the one a headset.json without
#: "flavours" has.
STEAMOS = Flavour(
    "steamos",
    "SteamOS",
    "Valve's SteamOS, as on the Steam Frame: Steam with your library, SteamVR and Steam Link.",
)
#: Linux with open-source VR in place of Steam and SteamVR (overpressure/overpressure#40): not built yet.
OVERPRESSURE_OS = Flavour(
    "overpressure-os",
    "overpressure OS",
    "Linux with open-source VR in place of Steam and SteamVR: an OpenXR runtime and shell, Linux apps and PC VR "
    "streaming.",
    available=False,
    note="Not available yet",
)
#: The flavours this overpressure knows, by key; a headset.json's "flavours" names which of them it offers.
FLAVOURS: dict[str, Flavour] = {f.key: f for f in (STEAMOS, OVERPRESSURE_OS)}


def flavours_of(data: dict) -> tuple[Flavour, ...]:
    """Return the flavours a headset.json (@p data) offers, in its order: its known "flavours", else SteamOS alone.

    A key this overpressure does not know is left out (a newer headset's), and so is the list when none is known.
    """
    keys = data.get("flavours")
    known = tuple(FLAVOURS[k] for k in keys if isinstance(k, str) and k in FLAVOURS) if isinstance(keys, list) else ()
    return known or (STEAMOS,)


@dataclass(frozen=True)
class Command:
    """A command of the command line: a module whose main(argv) takes the rest of the words.

    The module is named within the headset's tooling package, dotted when it is in a subpackage (stock.image). With
    keep, the command word itself is passed on first (one module, several commands). headset
    says whether it touches the headset (the disclaimer and the power check come first): every use
    (True), none (False, the default), or only these subcommands (the word after it).
    """

    module: str
    help: str
    keep: bool = False
    headset: bool | tuple[str, ...] = False


@dataclass(frozen=True)
class Param:
    """A parameter of a step: its value goes into the command line in place of {name}."""

    name: str
    label: str
    default: str = ""
    kind: str = "text"  #: text, path (a file or folder), choice or flag
    choices: tuple[str, ...] = ()
    help: str = ""
    #: A flag's word, given when the flag is on ("1"); for another kind, the option given before its value, both
    #: left out when the value is empty ("--flavour").
    option: str = ""


@dataclass(frozen=True)
class Step:
    """One action of the workflow, as the window offers it.

    argv is the command line after "overpressure --device CODENAME" (a command of the
    headset), or a program relative to the headset's folder when script is set. A word that is
    a parameter in braces takes its value (dropped when empty; a flag gives its option when on),
    and braces inside a word are filled in the same way.
    """

    key: str
    title: str
    group: str  #: "Setup", "Image" or "Headset"
    argv: tuple[str, ...]
    help: str = ""
    params: tuple[Param, ...] = ()
    script: bool = False  #: argv[0] is a program in the headset's folder
    linux_root: bool = False  #: runs as root in the build container (overpressure/linux.py)
    writes: bool = False  #: writes to the headset: the window asks first

    def command(self, values: dict[str, str]) -> list[str]:
        """Return the command line with @p values in place of the parameters."""
        by_name = {p.name: p for p in self.params}
        words = []
        for word in self.argv:
            name = word[1:-1] if word.startswith("{") and word.endswith("}") else None
            if name in by_name:
                param, value = by_name[name], values.get(name, by_name[name].default)
                if param.kind == "flag":
                    if value == "1":
                        words.append(param.option)
                    continue
                if value == "":
                    continue
                words.extend([param.option, str(value)] if param.option else [str(value)])
            else:
                words.append(
                    word.format(**{k: values.get(k, by_name[k].default) for k in by_name}) if "{" in word else word
                )
        return words


#: The installer's workflow every headset with an installer has; its state stays where it always was.
INSTALL = "install"


@dataclass(frozen=True)
class Workflow:
    """Something the installer does with a headset, chosen right after the headset: install, upgrade, restore.

    Each has its own plan of stages (Headset.plan) and its own resumable state; the window offers
    them in this order, each with its summary.
    """

    key: str  #: the plan's name: install --workflow KEY
    title: str  #: the window's card and the stepper's caption
    summary: str  #: what it does and what it keeps or erases, in one or two sentences
    erases: bool = False  #: it erases the headset's data
    #: It changes the headset. One that only looks, such as a check, starts afresh every time and
    #: leaves the other workflows' progress, and the record of what was installed, as they are.
    changes: bool = True


@dataclass(frozen=True)
class Action:
    """A choice on the installer's finished page: another workflow, or Advanced mode at one of the headset's steps."""

    label: str
    step: str = ""  #: the key of the step Advanced mode opens at
    workflow: str = ""  #: the workflow it starts instead (its start page)


#: The states a look at the headset finds it in (Found.state).
ABSENT = "absent"  #: nothing on USB that is this headset
MAKER = "maker"  #: its maker's system runs (PICO OS, Horizon OS, ...)
OVERPRESSURE = "overpressure"  #: overpressure's system runs: installed, or overpressure's recovery
BOOTLOADER = "bootloader"  #: in its bootloader (fastboot)
MAKER_RECOVERY = "maker-recovery"  #: its maker's recovery (PICO OS's, say): not overpressure's
EDL = "edl"  #: the SoC's emergency download mode (Qualcomm EDL)
UNKNOWN = "unknown"  #: there, but not readable: what it runs is not known
STATES = (ABSENT, MAKER, OVERPRESSURE, BOOTLOADER, MAKER_RECOVERY, EDL, UNKNOWN)


@dataclass(frozen=True)
class Found:
    """What a look at the headset found, without changing it (Headset.assess).

    state is one of STATES; system and version name what runs ("PICO OS", "5.13.8"); facts are short
    label-value pairs for the owner ("Bootloader", "Locked"). workflows are the workflows that fit this
    state, the recommended one first: none when nothing fits the headset as it is. note says, in one
    sentence, what the owner does next then, or why nothing fits (USB debugging to allow, a build not
    supported).
    """

    state: str
    system: str = ""
    version: str = ""
    facts: tuple[tuple[str, str], ...] = ()
    workflows: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class BackupSet:
    """A headset's backup on this computer: what an export carries and where an import puts it.

    The folder is a verified backup (manifest.json, overpressure/backup.py) whose manifest names the
    headset's identity; files are the other files the way back needs on another computer, by their
    name in the archive; settings are the .env values it needs (the headset's serials).
    """

    folder: Path
    identity: Path
    files: dict[str, Path] = field(default_factory=dict)
    settings: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AfterInstall:
    """What the installer's finished page says and offers: the generic window knows no headset's OS or store."""

    title: str = "Installed"
    text: str = "Your headset is ready."
    actions: tuple[Action, ...] = ()


def tools_step() -> Step:
    """Return the window's step for overpressure's tool fetcher."""
    return Step(
        "tools",
        "Fetch the host tools",
        "Setup",
        ("tools",),
        "Downloads the pinned platform-tools (adb, fastboot) and edl-ng, each checked by SHA-256, "
        "into cache/tools. Settings that name your own copies still take precedence.",
    )


def ram_boot_step(image: str, help_text: str = "") -> Step:
    """Return the window's step for overpressure's RAM boot, with the headset's default image."""
    return Step(
        "ram-boot",
        "RAM boot (writes nothing)",
        "Headset",
        ("ram-boot", "{image}"),
        help_text
        or "fastboot boot: the image runs from RAM and the next normal boot starts what the "
        "partitions hold. A bootloader without fastboot boot refuses it.",
        (Param("image", "Boot image", image, "path"),),
    )


class Headset(ABC):
    """A supported headset."""

    info: Info

    @property
    def root(self) -> Path:
        """Its folder, devices/<codename>: where its tooling package was found (the data root's, or CODE's)."""
        module = sys.modules.get(type(self).__module__)
        path = Path(getattr(module, "__file__", None) or "")
        if path.name == "__init__.py" and path.parent.name == "tooling" and path.parent.parent.parent.name == "devices":
            return path.parent.parent
        return REPO / "devices" / self.info.codename

    @abstractmethod
    def commands(self) -> dict[str, Command]:
        """Its command line: command word -> module of its tooling package."""

    def steps(self) -> Sequence[Step]:
        """Its workflow for the window, in order: building its images, then working on it."""
        return ()

    def dependencies(self) -> Sequence[Callable]:
        """Return its checks for overpressure doctor.

        They are callables that take an overpressure.doctor.Host and return overpressure.doctor.Check
        objects.
        """
        return ()

    def usb_modes(self) -> Sequence[UsbMode]:
        """Return the ways it appears on USB that the host's tools open (adb, fastboot, EDL).

        On Linux each needs a udev rule that grants the user its device: the doctor checks the
        installed rules for them (overpressure.usbaccess). A USB network needs none.
        """
        return ()

    def ram_boot(self) -> RamBootTarget | None:
        """How it boots an image from RAM (overpressure ram-boot), or None."""
        return None

    def update_build(self) -> Build | None:
        """Return what its releases' updates are made of (overpressure update make, interface 2.2), or None: no updates.

        The build tree an install sends (recovery.tree_source for each of its Profile.build_tree), the build's
        stamps and the SHA-256 of the kernel files its boot image is made of.
        """
        return None

    def install_plan(self) -> Sequence[Stage]:
        """Return its installer's stages (overpressure install); empty: it has no installer."""
        return ()

    def workflows(self) -> Sequence[Workflow]:
        """Return what its installer does, in the window's order: the install alone unless it has more."""
        if not tuple(self.install_plan()):
            return ()
        return (Workflow(INSTALL, "Install", f"Installs overpressure's system on the {self.info.name}."),)

    def plan(self, workflow: str) -> Sequence[Stage]:
        """Return the stages of WORKFLOW (overpressure install --workflow WORKFLOW)."""
        return self.install_plan() if workflow == INSTALL else ()

    def questions(self, workflow: str, found: Found | None = None) -> Sequence[Ask]:  # noqa: ARG002  # a headset's own lists them
        """Return what WORKFLOW asks the owner, answered before it starts: none by default.

        The app shows them on the ready page and hands the answers to the engine (install --early): a task's
        ctx.ask() of one of them takes its answer without asking. A consent, a form (a field's setting fills it in
        from the owner's settings), or an action to do first (plug the headset in). What the owner does mid-run is
        no question: Context.instruct_until waits it out. @p found is the latest look at the headset (assess), None
        when there is none: an action it shows done already (the headset plugged in, answering) is left out, and
        the app's server answers it for the engine. Without @p found, every question: what the engine may ask.
        """
        return ()

    def flavours(self) -> Sequence[Flavour]:
        """Return the systems the install can put on this headset, the default first (headset.json's "flavours")."""
        return flavours_of(manifest(self.root))

    def workflow_problem(self, workflow: str) -> str:  # noqa: ARG002  # a headset's own rule may use it
        """Return why WORKFLOW cannot run now, in plain words, or "" when it can."""
        return ""

    def assess(self) -> Found | None:
        """Look at the headset on USB without changing it: what it runs and what fits that.

        Only reads: a device list, a property, a getvar, a file over SSH; never a write, a reboot or a session
        that has to be ended (an EDL loader). It returns within seconds, ABSENT when no headset is there.
        None: this headset cannot tell, and the app offers its workflows without a look.
        """
        return None

    def after_install(self) -> AfterInstall:
        """Return what the window's finished page says and offers once its installer has run."""
        return AfterInstall()

    def finished_page(self, workflow: str) -> AfterInstall:
        """Return what the window's finished page says and offers once WORKFLOW has run (the install: after_install)."""
        if workflow == INSTALL:
            return self.after_install()
        title = next((w.title for w in self.workflows() if w.key == workflow), workflow)
        return AfterInstall(f"{title}: done", f"The {self.info.name} is ready.")

    def backup_set(self) -> BackupSet | None:
        """Return its backup on this computer as .env names it (overpressure backup), or None."""
        return None

    def adopt_backup(self, imported: BackupSet) -> None:  # noqa: ARG002  # a headset's own keeps it
        """Make an imported backup this computer's: the .env settings that name it and its serials."""
        msg = f"the {self.info.name} keeps no backup in overpressure"
        raise ValueError(msg)

    def settle_files(self) -> None:  # noqa: B027  # optional: only a headset that moved its files has any
        """Move its files from where an earlier release kept them, once; nothing by default.

        overpressure calls it as it starts and after a download, before anything reads them: the PICO 4's backup
        moves from the shared backup/ into its own folder there (localconfig.take_over). It must be quick, and a
        file it cannot move now must stay findable where it is.
        """

    def support_files(self, folder: Path) -> None:  # noqa: B027  # optional: a headset's own adds its files there
        """Add the headset's own files for a bug report into FOLDER: its logs, its device's bundle.

        overpressure's support bundle (overpressure/support.py) already holds the installer's records and masks
        this computer's identifiers in every text file; the headset adds what only it knows. None by default.
        """

    def support_masks(self) -> dict[str, str]:
        """Return what else a bug report must not show, each value with what it becomes.

        Identifiers only the headset knows, such as a code derived from its chip, which its tools write into
        their logs: the support bundle masks them in every text file as it masks the serials. None by default.
        """
        return {}

    def touches(self, argv: list[str]) -> bool:
        """Tell whether the command line ARGV (argv[0] its command word) touches the headset; help never does."""
        if any(word in ("-h", "--help") for word in argv[1:]):
            return False
        command = self.commands().get(argv[0]) if argv else None
        if command is None or isinstance(command.headset, bool):
            return bool(command and command.headset)
        return len(argv) > 1 and argv[1] in command.headset

    def main(self, argv: list[str]) -> int:
        """Run a command of its command line (argv[0] is the command word)."""
        cmd = self.commands()[argv[0]]
        module = importlib.import_module(f"devices.{self.info.codename}.tooling.{cmd.module}")
        entry: Callable[[list[str]], int | None] = module.main
        return entry(argv if cmd.keep else argv[1:]) or 0


@dataclass
class Registry:
    """The headsets in devices/, by codename; refused: those this overpressure cannot run, and why."""

    headsets: dict[str, Headset] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)

    def get(self, codename: str) -> Headset:
        """Return the headset CODENAME; KeyError names the known ones, or why it was refused."""
        try:
            return self.headsets[codename]
        except KeyError:
            if codename in self.refused:
                msg = f"devices/{codename}: {self.refused[codename]}"
                raise KeyError(msg) from None
            known = ", ".join(sorted(self.headsets)) or "none"
            msg = (
                f"no headset {codename!r} in devices/ (known: {known});"
                f" overpressure headset add {codename} downloads one"
            )
            raise KeyError(msg) from None


def manifest(folder: Path) -> dict:
    """Return a headset folder's headset.json (codename, name, version, api, commit, date), {} if missing or broken."""
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def api_version(value: object) -> tuple[int, int] | None:
    """Return a headset.json api ("1.2"; a bare 1 is 1.0) as (major, minor), None when it is none."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value, 0
    if isinstance(value, str) and re.fullmatch(r"\d+\.\d+", value):
        major, minor = value.split(".")
        return int(major), int(minor)
    return None


def runs_on_runtime(folder: Path) -> bool:
    """Return whether FOLDER's headset is made for an interface on overpressure's runtime (RUNTIME_SINCE).

    The headset is the nearest folder at or above FOLDER with a headset.json; without one, False.
    """
    for candidate in (folder, *folder.parents):
        if (candidate / MANIFEST).is_file():
            version = api_version(manifest(candidate).get("api"))
            return version is not None and version >= RUNTIME_SINCE
    return False


def runs() -> str:
    """Return the interfaces this overpressure runs, in words."""
    return ", ".join(f"{major}.0 to {major}.{minor}" for major, minor in sorted(SUPPORTED.items()))


def api_problem(value: object) -> str:
    """Return why this overpressure cannot run a headset made for interface VALUE, "" when it can."""
    version = api_version(value)
    if version is None:
        return f"its headset interface {value!r} is no MAJOR.MINOR"
    major, minor = version
    needs = f"it needs headset interface {major}.{minor}"
    if major in RETIRED:
        return f"{needs}, which overpressure {RETIRED[major]} was the last to run: update the headset"
    if major not in SUPPORTED or minor > SUPPORTED[major]:
        newer = major > max(SUPPORTED) or major in SUPPORTED
        return f"{needs}, this overpressure runs {runs()}: " + ("update overpressure" if newer else "use an older one")
    return ""


def refusal(codename: str, data: dict) -> str:
    """Return why a headset folder with headset.json DATA cannot run here, or "" when it can."""
    if not data:
        return f"no {MANIFEST}: not a headset release (overpressure headset add {codename})"
    if data.get("codename") != codename:
        return f"{MANIFEST} names {data.get('codename')!r}"
    problem = api_problem(data.get("api"))
    if problem:
        return (
            f"release {data.get('version', '?')}: {problem}, or download another release"
            f" (overpressure headset releases {codename})"
        )
    return ""


#: What each module imported by import_fresh was imported from: its files' stamps, by module name.
_STAMPS: dict[str, tuple[tuple[int, int, int], ...]] = {}


def _stamp(files: Iterable[Path]) -> tuple[tuple[int, int, int], ...]:
    """Return what tells @p files apart from earlier ones of the same name: inode, size and time; 0s when missing."""
    return tuple(_file_stamp(path) for path in files)


def _file_stamp(path: Path) -> tuple[int, int, int]:
    """Return @p path's inode, size and time; 0s when it is missing."""
    try:
        found = path.stat()
    except OSError:
        return (0, 0, 0)
    return (found.st_ino, found.st_size, found.st_mtime_ns)


def import_fresh(name: str, files: Iterable[Path]) -> ModuleType:
    """Import module NAME, anew when FILES changed since this process imported it.

    A long-lived process (the app's server) keeps what it imported. A download replaces a headset's folder
    (another release, another branch): then the package and every module under it are imported again, so that
    the process runs the headset it has on disk, not the one it started with.
    """
    stamp = _stamp(files)
    if _STAMPS.get(name, stamp) != stamp:
        top = name.rsplit(".", 1)[0]  # devices.phoenix of devices.phoenix.tooling: the whole headset
        for loaded in [n for n in sys.modules if n == top or n.startswith(top + ".")]:
            del sys.modules[loaded]
        importlib.invalidate_caches()
    _STAMPS[name] = stamp
    return importlib.import_module(name)


def settle(registry: Registry, *, checkout: bool = False) -> None:
    """Let each headset of REGISTRY move its files from an earlier layout (Headset.settle_files).

    A headset that cannot move them now keeps them where they are, and its next start tries again. A
    development checkout's files stay as they are (its tests run the command line there) unless CHECKOUT says
    so: overpressure settle.
    """
    if (REPO / ".git").exists() and not checkout:
        return
    for headset in registry.headsets.values():
        with contextlib.suppress(OSError, ValueError):
            headset.settle_files()


def discover() -> Registry:
    """Every devices/<codename>/tooling package that exports HEADSET, whose headset.json this interface runs.

    The headsets live in the data root's devices/ (REPO; in a checkout its own folder): they name their files
    relative to it, as the build container's /work does. A headset whose folder a download replaced since this
    process imported it is imported anew (import_fresh).
    """
    registry = Registry()
    for folder in sorted((REPO / "devices").glob("*/tooling/__init__.py")):
        codename = folder.parent.parent.name
        refused = refusal(codename, manifest(folder.parent.parent))
        if refused:
            registry.refused[codename] = refused
            continue
        root = folder.parent.parent
        module = import_fresh(f"devices.{codename}.tooling", (folder, root / MANIFEST))
        headset = getattr(module, "HEADSET", None)
        if isinstance(headset, Headset):
            if headset.info.codename != codename:
                msg = f"devices/{codename} declares codename {headset.info.codename!r}"
                raise ValueError(msg)
            registry.headsets[codename] = headset
    return registry

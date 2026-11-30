# SPDX-License-Identifier: Unlicense
"""Advanced mode's model: the headset's steps, their command lines and processes, and the checks.

Every step is a command line of overpressure or a script of the headset (overpressure.headset.Step); Advanced
mode shows that command line as it will run, so whatever it does can be repeated in a terminal. The app's server
(serve.py) runs one step at a time, never while the installer runs (builds share their caches), and a step that
writes to the headset asks first.
"""

from __future__ import annotations

import contextlib
import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol

from overpressure import REPO, doctor, runner

if TYPE_CHECKING:
    import subprocess

    from overpressure.engines import Item
    from overpressure.headset import Headset, Param, Registry, Step

GROUPS = ("Setup", "Image", "Headset")

DOCTOR = "doctor"  # the Setup group's first item: the dependency checks

#: What the build container sees of paths in Linux: /var/tmp (the volume) and /work (the repository).
CONTAINER_TOPS = (PurePosixPath("/var/tmp"), PurePosixPath("/work"))  # noqa: S108  # the container's volume, not a temporary file


@dataclass(frozen=True)
class Entry:
    """An entry of the steps list: a step's key (or DOCTOR) and its title."""

    key: str
    title: str


class Steps:
    """The chosen headset's steps: which one is selected, the values of their parameters, the command line."""

    def __init__(self, registry: Registry, headset: Headset | None = None) -> None:
        """Show HEADSET's steps, else the first headset of REGISTRY's; the checks are selected first."""
        self.registry = registry
        self.headset = headset or next(iter(registry.headsets.values()), None)
        self.values: dict[tuple[str, str], dict[str, str]] = {}  # (codename, step) -> its parameters' values
        self.selected = DOCTOR

    def choose(self, codename: str) -> None:
        """Show the headset CODENAME's steps (the window's choice); a step it lacks gives way to the checks."""
        self.headset = self.registry.get(codename)
        if self.step() is None:
            self.selected = DOCTOR

    def codename(self) -> str:
        """Return the chosen headset's codename, or "" without one."""
        return self.headset.info.codename if self.headset is not None else ""

    def about(self) -> str:
        """Return the line under the headset's name: its SoC and summary."""
        if self.headset is None:
            return ""
        return " · ".join(x for x in (self.headset.info.soc, self.headset.info.summary) if x)

    def steps(self) -> list[Step]:
        """Return the chosen headset's steps, in its order."""
        return list(self.headset.steps()) if self.headset is not None else []

    def groups(self) -> list[tuple[str, list[Entry]]]:
        """Return the list's groups in order, each with its entries; the checks come first in Setup."""
        steps = self.steps()
        groups = []
        for group in GROUPS:
            entries = [Entry(DOCTOR, "Check dependencies")] if group == GROUPS[0] else []
            entries += [Entry(s.key, s.title) for s in steps if s.group == group]
            if entries:
                groups.append((group, entries))
        return groups

    def has(self, key: str) -> bool:
        """Tell whether KEY is the checks or one of the chosen headset's steps."""
        return key == DOCTOR or any(s.key == key for s in self.steps())

    def select(self, key: str) -> bool:
        """Select KEY (a step, or DOCTOR); False, and nothing changes, when there is none."""
        if not self.has(key):
            return False
        self.selected = key
        return True

    def step(self) -> Step | None:
        """Return the selected step, or None while the checks are selected."""
        return next((s for s in self.steps() if s.key == self.selected), None)

    def values_of(self, step: Step) -> dict[str, str]:
        """Return STEP's values, its defaults until they are changed; kept per headset and step."""
        return self.values.setdefault((self.codename(), step.key), {p.name: p.default for p in step.params})

    def set_value(self, name: str, value: str) -> None:
        """Set the selected step's parameter NAME."""
        step = self.step()
        if step is not None:
            self.values_of(step)[name] = value

    def argv(self, step: Step | None = None) -> list[str]:
        """Return the process STEP (else the selected one) is on this host, or [] without one.

        A Linux-root step's paths inside the repository are passed relative to it, as the container sees them.
        """
        step = step or self.step()
        if step is None or self.headset is None:
            return []
        values = dict(self.values_of(step))
        if step.linux_root:
            for param in step.params:
                found = container_path(values.get(param.name, "")) if param.kind == "path" else None
                if found:
                    values[param.name] = found
        return runner.process(self.headset, step, values)

    def problem(self, step: Step | None = None) -> str:
        """Return why STEP (else the selected one) cannot run with its values, or "" when it can.

        The build container sees the repository (at /work) and /var/tmp only: a Linux-root step's
        path elsewhere is refused before the run.
        """
        step = step or self.step()
        if step is None or not step.linux_root:
            return ""
        values = self.values_of(step)
        for param in step.params:
            value = values.get(param.name, "").strip()
            if param.kind == "path" and value and container_path(value) is None:
                return (
                    f"{param.label}: {value} is outside the repository. The build container sees only the "
                    f"repository and /var/tmp: choose a path inside {REPO}, or one under /var/tmp."
                )
        return ""

    def command(self) -> str:
        """Return the selected step's command line as one would type it in this host's terminal."""
        argv = self.argv()
        return runner.display(argv) if argv else ""

    def help(self, step: Step) -> str:
        """Return what STEP does, and where it runs and whether it writes to the headset."""
        notes = [step.help] if step.help else []
        if step.linux_root:
            notes.append("Runs on Linux as root, in the build container.")
        if step.writes:
            notes.append("Writes to the headset: asks before it starts.")
        return " ".join(notes)


def browse(step: Step, param: Param) -> str:
    """Return what PARAM's browse button picks: "file", "folder", or "" for none.

    A Linux-root step's path under /var/tmp is in the build container's volume, which this host's
    dialog cannot pick; a default whose last part has a dot names a file.
    """
    if param.kind != "path" or (step.linux_root and param.default.startswith("/")):
        return ""
    return "file" if "." in param.default.rsplit("/", 1)[-1] else "folder"


def container_path(value: str, root: Path = REPO) -> str | None:
    """Return VALUE as the build container sees it, or None when it cannot.

    A path under /var/tmp (the volume) or /work (the repository) stays as it is; one in the repository
    becomes relative to it; anything else is outside what the container sees.
    """
    value = value.strip()
    posix = PurePosixPath(value.replace("\\", "/"))
    if value.startswith("/") and any(posix == top or top in posix.parents for top in CONTAINER_TOPS):
        return value
    path = Path(value)
    if not path.is_absolute() and not value.startswith("/"):
        path = root / path
    if not path.is_absolute():
        return None
    # Lexically (.. folded, links not followed): the container mounts the repository's folder as it is.
    with contextlib.suppress(ValueError):
        return Path(os.path.abspath(path)).relative_to(os.path.abspath(root)).as_posix()  # noqa: PTH100  # resolve() follows links
    return None


def relative(path: str, root: Path = REPO) -> str:
    """Return a picked PATH relative to the repository with forward slashes, when it is inside it."""
    with contextlib.suppress(ValueError):
        return Path(path).relative_to(root).as_posix()
    return path


class StepProcess:
    """A step's program on this host (runner.run on a thread): its lines and its exit into a queue."""

    def __init__(self) -> None:
        """Start with nothing running."""
        self.items: queue.Queue[Item] = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.argv: list[str] = []
        self.stopping = False
        self.lock = threading.Lock()

    def start(self, argv: list[str]) -> None:
        """Run ARGV from the repository root; an exit item follows its last line."""
        with self.lock:
            self.proc, self.argv, self.stopping = None, argv, False

        def started(proc: subprocess.Popen) -> None:
            with self.lock:
                self.proc = proc
                if self.stopping:  # stop came before the program had started
                    threading.Thread(target=runner.stop, args=(proc, argv), daemon=True).start()

        def work() -> None:
            try:
                code = runner.run(argv, lambda line: self.items.put(("line", line)), started)
            except Exception as exc:  # noqa: BLE001  # any end must reach the job, or the server stays busy
                self.items.put(("line", f"error: {exc or type(exc).__name__}"))
                code = -1
            with self.lock:
                if self.proc is not None and self.proc.stdout is not None:
                    self.proc.stdout.close()  # read to its end: runner.run leaves it open
            self.items.put(("exit", code))

        threading.Thread(target=work, daemon=True).start()

    def stop(self) -> None:
        """End the running program; a build's container with it (runner.stop, off the server's thread)."""
        with self.lock:
            self.stopping = True
            proc = self.proc if self.proc is not None and self.proc.poll() is None else None
        if proc is not None:
            threading.Thread(target=runner.stop, args=(proc, self.argv), daemon=True).start()


class DemoProcess:
    """--demo's stand-in for a step's program: a few lines of output, then success; nothing runs."""

    LINES = 8

    def __init__(self, *, pace: float = 1.0) -> None:
        """Print a line every PACE quarter seconds (0 in tests)."""
        self.pace = pace
        self.items: queue.Queue[Item] = queue.Queue()
        self.stopping = threading.Event()

    def start(self, argv: list[str]) -> None:
        """Pretend to run ARGV."""
        self.stopping.clear()

        def work() -> None:
            for n in range(1, self.LINES + 1):
                if self.stopping.wait(0.25 * self.pace):
                    self.items.put(("exit", 1))
                    return
                self.items.put(("line", f"demo: line {n} of {self.LINES} of {argv[-1]} (nothing runs in the demo)"))
            self.items.put(("exit", 0))

        threading.Thread(target=work, daemon=True).start()

    def stop(self) -> None:
        """End the pretence at its next line."""
        self.stopping.set()


class Process(Protocol):
    """What runs a step's program: StepProcess, DemoProcess, a test's fake."""

    items: queue.Queue[Item]

    def start(self, argv: list[str]) -> None:
        """Start ARGV; its lines, then its exit, arrive in items."""

    def stop(self) -> None:
        """End it; its exit arrives in items."""


def demo_checks(_headset: Headset | None) -> list[doctor.Check]:
    """Return --demo's checks: one of each status, nothing is looked at."""
    return [
        doctor.Check("Python", "everything", doctor.OK, "3.12.15"),
        doctor.Check("ssh", doctor.HEADSET, doctor.OK, "/usr/bin/ssh"),
        doctor.Check(
            "USB access to the headset",
            doctor.HEADSET,
            doctor.MISSING,
            "no udev rule lets you use it in fastboot mode",
            "sudo pacman -S android-udev, then sudo udevadm trigger",
        ),
        doctor.Check("adb", doctor.HEADSET, doctor.OK, "Android Debug Bridge version 1.0.41", role=doctor.INSTALLER),
        doctor.Check(
            "build container memory",
            doctor.BUILDS,
            doctor.WARNING,
            "5.6 GiB: the userspace build runs fewer jobs and takes much longer",
            role=doctor.DEVELOPMENT,
        ),
        doctor.Check(
            "NCM Python and UsbDk",
            "the USB network link on Windows",
            doctor.OPTIONAL,
            "not needed here",
            role=doctor.DEVELOPMENT,
        ),
    ]

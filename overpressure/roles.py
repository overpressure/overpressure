# SPDX-License-Identifier: Unlicense
"""The executor's building blocks for a headset's workflows: the tasks every headset's plan shares.

A headset's plan (Headset.plan) derives from Roles and lists its stages: its own tasks (its unlock, its probe) beside
these, like a playbook beside the roles it uses. Roles runs the headset's steps (step_task), checks this computer
(check_computer), finds the headset in its maker's system (find), asks for Wi-Fi and the owner's SSH key and writes
the Wi-Fi profile, writes and starts overpressure's recovery with the done checks that let a run whose progress is
gone go on (prepared, flashed), and runs the installed system's checks (check_part). What is the headset's own comes
through hooks: client (its recovery client in this task), step_values, and the texts below.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from . import REPO, android, doctor, process, qualcomm, runner, ssh, tools, usbaccess, wifi
from . import backup as backups
from .install import Ask, Context, Failed, Field, Option, Task, replug_until
from .process import until

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .doctor import Check
    from .headset import Headset, Step
    from .localconfig import DeviceSettings
    from .recovery import Recovery
    from .usbaccess import UsbMode

#: What a failure in a task that changes nothing says, unless it says more itself.
NOTHING_CHANGED = "Nothing was changed on your headset."
AGAIN = "Start the installer again to go on where it stopped."
UNCHANGED = NOTHING_CHANGED + " " + AGAIN
#: Where a check that failed leaves the headset.
CHECK_WHERE = (
    "Nothing was changed: the system stays installed. Save logs has what the checks found; you can run them "
    "again any time."
)
#: How long the owner has to plug in and allow USB debugging, and to set the maker's system up again.
PLUG_IN_SECONDS = 600
SETUP_SECONDS = 1800
#: Where a failure over EDL leaves the headset, in the stock system's words (a headset words its own).
EDL_WHERE = (
    "Your headset may be in EDL mode (its screen stays dark); nothing was written to it. Keep the cable in and start "
    "the installer again: it goes on from there."
)
STALE_EDL_WHERE = (
    "Nothing was written to your headset. Restart it (hold the power button until it starts again), then start the "
    "installer again."
)
LINK_LOST_WHERE = (
    "The USB link to the headset dropped during the backup; nothing was written to it. Restart it, plug it in "
    "directly (no hub), then start the installer again: the backup goes on where it stopped."
)
#: The restore's task that starts overpressure's recovery (restore_start_recovery), and the one that writes the stock
#: system's own recovery back (the restore's part "recovery", a partition's name): their ids, the state's keys.
START_RECOVERY, STOCK_RECOVERY = "start-recovery", "stock-recovery"


def part_task(part: str) -> str:
    """Return the id of the restore's task that writes its @p part (dev restore --only PART)."""
    return STOCK_RECOVERY if part == "recovery" else part


#: What the restore's task that starts overpressure's recovery remembers of where it found the headset: the stock
#: system ran (its writes are not needed), only EDL mode (the whole backup over EDL); and what the stock bootloader's
#: first write records. STOCK_STUCK (the stock bootloader first) is an earlier overpressure's: plugins still read it.
STOCK_RAN = "pico-os"
STOCK_STUCK = "pico-os-stuck"
EDL_ONLY = "edl"
#: How the restore reaches a headset another computer installed (reach_ask): its id and field, its choices, and the
#: field of the owner's private key.
REACH, REACH_KEY, REACH_HAND, REACH_KEY_FILE = "reach", "key", "hand", "private_key"
BOOTLOADER_WRITTEN = "written"
#: The owner's own SSH public key, as the install keeps it in the work folder (Settings names it).
OWNER_KEY = "owner-key.pub"


def computer_problems(found: Sequence[Check]) -> str:
    """Return the doctor's failed checks as one message with their fixes."""
    lines = ["This computer needs a few things first:"]
    for check in found:
        lines.append(f"- {check.name} ({check.needed_for}): {check.detail}")
        if check.fix:
            lines.append(f"  How: {check.fix}")
    return "\n".join(lines)


def newer(output: Path, *inputs: Path) -> bool:
    """Tell whether @p output is there and not older than any of @p inputs that are there (folders: their files)."""
    if not output.is_file():
        return False
    files = [f for p in inputs for f in ([p] if p.is_file() else p.rglob("*") if p.is_dir() else []) if f.is_file()]
    return all(output.stat().st_mtime >= f.stat().st_mtime for f in files)


def reach_ask(*, recovery_by_hand: bool = False) -> Ask:
    """Return the restore's question how it reaches a headset another computer installed: a key, or by hand.

    @p recovery_by_hand: the headset has a way into overpressure's recovery with its buttons (Roles.RECOVERY_BY_HAND);
    without one, by hand is EDL mode, and the whole backup goes back over EDL.
    """
    key = Field(REACH_KEY_FILE, "Private key", setting="ssh_private_key", path=True)
    hand = (
        "You start overpressure's recovery with the headset's buttons when the restore asks: no key needed."
        if recovery_by_hand
        else "You put the headset into EDL mode with its buttons when the restore asks: no key needed. The whole "
        "backup then goes back over EDL."
    )
    return Ask(
        REACH,
        "form",
        "How should the restore reach the headset?",
        "This computer did not install the system on it, and the system takes none of its keys. The restore writes "
        "your backup through overpressure's recovery, which takes any computer on the cable: your own SSH key "
        "restarts the headset there, or you start it by hand.",
        fields=(
            Field(
                REACH,
                "Way in",
                options=(
                    Option(
                        REACH_KEY,
                        "With my SSH private key",
                        "The key whose public half the install added. The headset restarts into overpressure's "
                        "recovery by itself; Settings keeps where the key is, never the key.",
                        fields=(key,),
                    ),
                    Option(REACH_HAND, "By hand", hand),
                ),
            ),
        ),
    )


class Roles[S: DeviceSettings]:
    """The tasks a headset's plan shares; the headset's plan derives from it and names what is its own."""

    #: The headset's settings class (its .env keys), its USB modes and its maker's system's adb mode.
    settings_class: type[S]
    usb_modes: Sequence[UsbMode] = ()
    adb_mode: UsbMode | None = None
    #: What the installer finds out and writes itself, so the doctor's check of it does not count; what the
    #: installer does not need of the doctor's checks.
    PROVIDED: ClassVar[set[str]] = {".env"}
    NOT_INSTALLED: ClassVar[set[str]] = {doctor.BUILDS}
    #: The ask find waits on, and the maker's system's name in its words.
    PLUG_IN: ClassVar[Ask | None] = None
    STOCK: ClassVar[str] = "the stock system"
    #: What a failure over EDL says of where the headset is (EDL_WHERE and the others), in the headset's words.
    EDL_WHERE: ClassVar[str] = EDL_WHERE
    STALE_EDL_WHERE: ClassVar[str] = STALE_EDL_WHERE
    LINK_LOST_WHERE: ClassVar[str] = LINK_LOST_WHERE
    #: The restore's ask to plug in, what it tells of a headset that starts nothing from its bootloader, one in EDL mode
    #: only and one that answers on no link; the ask to enter EDL mode by hand; how long it waits for each.
    RESTORE_PLUG_IN: ClassVar[Ask | None] = None
    NO_START: ClassVar[str] = "The headset does not start from its bootloader: the whole backup goes back over EDL."
    EDL_RESTORE: ClassVar[str] = "The headset is in EDL mode: the whole backup goes back over EDL."
    SILENT: ClassVar[str] = (
        "The headset answers on no link (not its stock system, not its own system, not its bootloader): the whole "
        "backup goes back over EDL."
    )
    EDL_BY_HAND: ClassVar[Ask | None] = None
    #: The ask to start overpressure's recovery by hand, with the headset's buttons (None: it has no way in by hand,
    #: and a headset another computer installed goes into EDL mode by hand instead); how long the restore waits.
    RECOVERY_BY_HAND: ClassVar[Ask | None] = None
    RECOVERY_SECONDS: ClassVar[float] = 300
    SILENT_SECONDS: ClassVar[float] = 60
    LEAVE_FASTBOOT_SECONDS: ClassVar[float] = 30
    BACK_IN_FASTBOOT_SECONDS: ClassVar[float] = 120
    EDL_SECONDS: ClassVar[float] = 180

    newer = staticmethod(newer)

    def __init__(  # noqa: PLR0913  # the headset, where things live, and the host's hooks keyword-only for tests
        self,
        headset: Headset,
        *,
        root: Path = REPO,
        work: Path,
        computer: Callable[[], list[Check]] | None = None,
        edl_count: Callable[[], int] = qualcomm.edl_devices,
        edl_denied: Callable[[], bool] | None = None,
    ) -> None:
        """Run @p headset's workflows from @p root (its out/), with this computer's files for it in @p work.

        @p edl_count counts the EDL devices; @p edl_denied tells whether this user may not open one (tests; Linux's
        device files otherwise).
        """
        self.headset = headset
        self.root = root
        self.work = work
        # The build container's checks only where the plan installs builds: they start the container.
        self.computer = computer or (lambda: doctor.run(headset, builds=doctor.BUILDS not in self.NOT_INSTALLED))
        self.steps: dict[str, Step] = {step.key: step for step in headset.steps()}
        self._prepared: bool | None = None  #: this run's answer of prepared(), asked once
        self._flashed: bool | None = None  #: this run's answer of flashed(), asked once
        self.edl_count = edl_count
        self.edl_denied = edl_denied
        self.usb_reader: Callable[[], bool] | None = None  #: tests: what reads the EDL device's pipe
        self.stale_reader: Callable[[], int] | None = None  #: tests: what reads a broken session's leftovers

    # -- what a headset provides ----------------------------------------------------------------
    def client(self, ctx: Context) -> Recovery:
        """Return the headset's recovery client for a task's @p ctx: its waits ask for a replug (InRun)."""
        raise NotImplementedError

    def link(self, ctx: Context) -> Recovery:
        """Return the headset's recovery client for one command over its link, without a task's waits."""
        return self.client(ctx)

    def before_edl(self, ctx: Context, settings: S) -> None:
        """Wait until the maker's system may leave for EDL mode (a headset's own: its MCU, say)."""

    def saved_identity(self, ctx: Context) -> dict:
        """Return the headset's saved identity record (its probe's), which a backup's manifest names."""
        raise NotImplementedError

    def backup_there(self, ctx: Context) -> bool:
        """Tell whether the settings name a complete backup of this headset."""
        raise NotImplementedError

    def capture_backup(self, ctx: Context, settings: S, folder: Path, luns: list[int], *, resume: bool = False) -> None:
        """Read every partition but userdata of @p luns into @p folder; @p resume goes on."""
        raise NotImplementedError

    def verify_backup(self, ctx: Context, folder: Path) -> None:
        """Check every file of the backup in @p folder against its manifest."""
        raise NotImplementedError

    def step_values(self, ctx: Context, key: str) -> dict[str, str]:  # noqa: ARG002  # a headset's own may use them
        """Return the values of the headset's step @p key as this run sets them (its parameters' defaults else)."""
        return {}

    # -- the headset's steps ----------------------------------------------------------------------
    def argv(self, ctx: Context, key: str) -> list[str]:
        """Return the headset's step @p key as this host runs it."""
        return runner.process(self.headset, self.steps[key], self.step_values(ctx, key))

    def command(self, *words: str | Path) -> list[str]:
        """Return a command of the headset's command line (one that is no step of the window)."""
        return [sys.executable, "-m", "overpressure", "--device", self.headset.info.codename, *map(str, words)]

    def step_task(  # noqa: PLR0913  # the step, its words, and what the task adds keyword-only
        self,
        key: str,
        title: str,
        estimate: str,
        *,
        done: Callable[[Context], bool] | None = None,
        where: str = "",
        parts: tuple = (),
    ) -> Task:
        """Return a task that runs the headset's step @p key (it writes to the headset when the step does)."""

        def run(ctx: Context) -> None:
            self.run_step(ctx, key)

        return Task(key, title, run, estimate, self.steps[key].writes, done, where, parts)

    def run_step(self, ctx: Context, key: str) -> None:
        """Run the headset's step @p key."""
        ctx.run(self.argv(ctx, key))

    def out(self, *parts: str) -> Path:
        """Return a path under the data root's out/."""
        return self.root.joinpath("out", *parts)

    # -- this computer ------------------------------------------------------------------------------
    @staticmethod
    def tools_there(_ctx: Context) -> bool:
        """Tell whether this host's pinned tools are fetched."""
        return all(tools.installed(tool) for tool in tools.ARCHIVE_TOOLS.values())

    def check_computer(self, ctx: Context) -> None:
        """Run the doctor's checks; what the installer does not provide itself and fails stops the run."""
        found = [
            c
            for c in doctor.owners(self.computer())
            if c.name not in self.PROVIDED and c.needed_for not in self.NOT_INSTALLED
        ]
        for check in found:
            ctx.log(f"{check.status}: {check.name} ({check.needed_for}): {check.detail}")
            if check.status == doctor.WARNING:
                ctx.note(f"{check.name}: {check.detail}" + (f" ({check.fix})" if check.fix else ""), "warning")
        problems = doctor.failed(found)
        if problems:
            raise Failed(computer_problems(problems), UNCHANGED)

    # -- the headset in its maker's system -------------------------------------------------------
    def find(  # noqa: C901  # one wait, what it tells
        self, ctx: Context, ask: Ask | None = None, *, instruct: bool = False, waiting: str = ""
    ) -> None:
        """Ask the owner to plug in (@p ask, PLUG_IN); wait for exactly one adb device and record its serial.

        With @p instruct the ask is an instruction the run waits out by itself (a reset, the maker's setup): the
        headset answering adb is its end, within SETUP_SECONDS. With @p waiting there is nothing for the owner to
        do (a start that answers adb by itself): @p waiting is the task's progress, no instruction is shown, and
        the wait's hints (the cable, USB debugging) are not told either.
        """
        ask = ask or self.PLUG_IN
        if ask is None:
            msg = "the headset's plan names no PLUG_IN ask"
            raise RuntimeError(msg)
        if not (instruct or waiting):
            ctx.ask(ask)
        settings = ctx.settings(self.settings_class)
        adb = settings.tool("adb")
        told: set[str] = set()
        denial = usbaccess.Denial(ctx.clock)
        mode = self.adb_mode

        def one() -> str:
            output = ctx.output([adb, "devices"], 30, check=False)
            blocked = usbaccess.unusable(output, mode) if mode is not None else False
            if mode is not None:
                denial.see(blocked, lambda: usbaccess.message(mode, self.usb_modes))
            if blocked:
                msg = "the headset is there, but not usable yet"  # udev grants it a moment late
                raise RuntimeError(msg)
            rows = android.device_rows(output)
            ready = [serial for serial, state in rows.items() if state == "device"]
            if len(rows) > 1:
                problem = "More than one Android device is connected: unplug the others."
            elif rows and not ready:
                problem = "Put the headset on and accept the USB debugging prompt."
            elif not ready:
                problem = "No headset on USB yet: check the cable and USB debugging."
            else:
                return ready[0]
            if problem not in told and not waiting:
                told.add(problem)
                ctx.note(problem, "warning")
            raise RuntimeError(problem)

        try:
            if waiting:
                ctx.progress(None, waiting)
                serial = until("the headset on USB", SETUP_SECONDS, one, ctx.clock)
            elif instruct:
                serial = ctx.instruct_until(ask, "the headset on USB", SETUP_SECONDS, one)
            else:
                serial = until("the headset on USB", PLUG_IN_SECONDS, one, ctx.clock)
        except usbaccess.NoAccessError as exc:
            raise Failed(str(exc), UNCHANGED) from exc
        except RuntimeError as exc:
            raise Failed(str(exc).split(": ", 1)[-1], UNCHANGED) from exc
        ctx.set_setting(settings.key("adb_serial"), serial)

    @staticmethod
    def consented(ctx: Context, later: Sequence[str]) -> bool:
        """Tell whether the consent is needed no more: every write it covers is done."""
        return all(ctx.completed(task) for task in later)

    # -- overpressure's recovery --------------------------------------------------------------------
    def prepared(self, ctx: Context) -> bool:
        """Tell whether the headset was prepared before this run: this computer's recovery answers on it.

        It was found, checked, backed up, unlocked and given that recovery then, by this computer: a run
        whose progress is gone (a new release of the headset's tooling starts over) goes on with the install instead
        of waiting for the maker's system, which may be gone. Asked once per run: without overpressure's recovery it
        takes up to 10 s, and what this run flashes is checked by its own tasks.
        """
        if self._prepared is None:
            self._prepared = self.client(ctx).recovery_running() is True
            if self._prepared:
                ctx.log("overpressure's recovery from this computer answers: the headset is prepared already")
        return self._prepared

    def flashed(self, ctx: Context) -> bool:
        """Tell whether the flash is done: the headset was prepared and recovery holds this run's recovery image.

        The image tasks make the images anew when the install starts over, so an earlier recovery is
        flashed again (the install refuses to go on from it). Asked once, when the flash comes up, after them.
        """
        if self._flashed is None:
            self._flashed = self.prepared(ctx) and self.client(ctx).holds_dev_image() is True
            if self.prepared(ctx) and not self._flashed:
                ctx.log("recovery holds an earlier recovery: this one is flashed")
        return self._flashed

    def flash_task(self, title: str, where: str) -> Task:
        """Return the task that writes this version's recovery to recovery and starts it (the flash step).

        The way into fastboot runs here, where a wait that runs out asks for a replug and waits again; the step
        then finds the headset there and only writes.
        """

        def run(ctx: Context) -> None:
            self.client(ctx).to_fastboot()
            self.run_step(ctx, "flash")

        return Task("flash", title, run, "about 3 min", self.steps["flash"].writes, done=self.flashed, where=where)

    def start_recovery_task(self, title: str, where: str) -> Task:
        """Return the flash and the login as one task: this version's recovery, started.

        Skipped as the flash is: a recovery that holds it already, with its system answering.
        """

        def run(ctx: Context) -> None:
            self.client(ctx).to_fastboot()
            self.run_step(ctx, "flash")
            self.client(ctx).connect()

        return Task("flash", title, run, "about 4 min", self.steps["flash"].writes, done=self.flashed, where=where)

    def connect_task(self, where: str) -> Task:
        """Return the task that logs in to overpressure's recovery the flash started, here; it only reads."""

        def run(ctx: Context) -> None:
            self.client(ctx).connect()

        # Skipped only with the flash: a flash in this run restarts the headset, whose new system this logs in to.
        return Task(
            "connect-recovery", "Connect to overpressure's recovery", run, "about 1 min", done=self.flashed, where=where
        )

    # -- the owner's network and key ---------------------------------------------------------------
    @staticmethod
    def wifi(ctx: Context) -> None:
        """Ask for Wi-Fi now, so the owner can leave during the install: the answer in memory, a skip in the state."""
        wifi.remember(ctx)

    def ssh_key(self, ctx: Context) -> None:
        """Ask for the owner's own SSH public key: a file the settings name, which the install adds to its keys."""
        settings = ctx.settings(self.settings_class)
        if settings.ssh_public_key:
            ctx.note(f"Your SSH key comes from {settings.path('ssh_public_key')} (Settings).")
            return
        line = ssh.ask_public_key(ctx)
        if not line:
            ctx.note("No SSH key of yours: this computer's own key logs in to the headset.")
            return
        path = self.work / OWNER_KEY
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(line.encode() + b"\n")
        shown = path.relative_to(REPO).as_posix() if path.is_relative_to(REPO) else str(path)
        ctx.set_setting(settings.key("ssh_public_key"), shown)
        ctx.note("The install adds your SSH key to the headset; upgrades keep it.")

    def wifi_profile(self, ctx: Context) -> None:
        """Write the Wi-Fi profile to the installed system over SSH: the keyfile on stdin, never in an argv."""
        # Skipped in an earlier run: not asked twice; after a restart a network's password is gone: asked again.
        ssid, password = wifi.held(ctx)
        if not ssid:
            ctx.note("No Wi-Fi set up: join a network in the headset's settings.")
            return
        ctx.run(self.link(ctx).ssh_argv(wifi.COMMAND), stdin=wifi.keyfile(ssid, password, str(uuid.uuid4())))
        ctx.note("The headset joins your Wi-Fi network when it is in range.")

    # -- the installed system's checks ---------------------------------------------------------------
    def check_part_task(self, part: str, title: str, estimate: str) -> Task:
        """Return one row of the check workflow's checklist: the check step's @p part.

        Its warnings show under its row; a failed check stops the checklist there and changes nothing.
        """
        return Task(f"check-{part}", title, lambda ctx: self.check_part(ctx, part), estimate, where=CHECK_WHERE)

    def check_part(self, ctx: Context, part: str) -> None:
        """Run the check step's @p part as the installer's check; show the warnings its result records."""
        ctx.run([*self.argv(ctx, "check"), "--installer", "--part", part])
        runs = sorted(p for p in self.work.glob(f"check-*-{part}") if (p / "result.json").is_file())
        for warning in self.warnings(runs[-1]) if runs else ():
            ctx.note(warning, "warning")

    def acceptance_checks(self, ctx: Context) -> None:
        """Run the check step whole as the installer's check; show the warnings its result records."""
        ctx.run([*self.argv(ctx, "check"), "--installer"])
        runs = sorted(p for p in self.work.glob("check-*") if (p / "result.json").is_file())
        for warning in self.warnings(runs[-1]) if runs else ():
            ctx.note(warning, "warning")

    @staticmethod
    def warnings(run: Path) -> list[str]:
        """Return the warnings a check run's result.json records."""
        try:
            result = json.loads((run / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [str(w) for w in result.get("warnings") or []]

    # -- the backup over EDL (Qualcomm) ---------------------------------------------------------------
    def enter_edl(self, ctx: Context, settings: S) -> None:
        """Bring the headset from the stock system to EDL, unless it is the one EDL device already."""
        if self.edl_count() != 1:
            self.before_edl(ctx, settings)
        try:
            qualcomm.enter_edl(
                settings.tool("adb"),
                settings.adb_serial,
                lambda argv, timeout=60: ctx.output(argv, timeout),
                ctx.clock,
                edl_count=self.edl_count,
                modes=self.usb_modes,
                denied=self.edl_denied,
            )
        except usbaccess.NoAccessError as exc:
            raise Failed(str(exc), self.EDL_WHERE) from exc

    def free_edl(self, ctx: Context, settings: S) -> None:
        """Free the EDL device's loader, restart into the stock system and enter EDL mode afresh; nothing is written.

        What the loader still sends is read first, then it restarts normally (qualcomm.unstick): a restart into a
        fresh EDL session is left undone after a session. A device that takes no restart (no loader runs: its
        greeting has passed) needs the power button.
        """
        try:
            qualcomm.unstick(
                settings.edl_program(), settings.path("loader"), ctx.output, ctx.clock, read=self.stale_reader
            )
        except RuntimeError as exc:
            raise Failed(qualcomm.NO_ANSWER, self.STALE_EDL_WHERE) from exc
        qualcomm.drain_until_gone(ctx.clock, reader=self.usb_reader)  # Linux: read its last message

        def gone() -> None:
            if self.edl_count():
                msg = "the headset is still in EDL mode"
                raise RuntimeError(msg)

        until("the headset to leave EDL mode", qualcomm.RESTART_SECONDS, gone, ctx.clock)
        android.wait_booted(
            settings.tool("adb"),
            settings.adb_serial,
            lambda argv, timeout=60: ctx.output(argv, timeout, check=False),
            ctx.clock,
            system=self.STOCK,
        )
        self.enter_edl(ctx, settings)

    def backup(self, ctx: Context) -> None:
        """EDL, its partition table for the LUNs and the serial, then a full backup without userdata, verified."""
        resume = self.backup_folder(ctx)
        settings = ctx.settings(self.settings_class)
        ctx.progress(None, "Starting EDL mode")
        self.enter_edl(ctx, settings)
        ctx.progress(None, "Reading the partition table")
        printgpt = qualcomm.edl_ng(settings.edl_program(), settings.path("loader"), "printgpt")

        def read_table() -> str:
            """Read the partition table, again while the device does not answer yet (a read only)."""
            return qualcomm.first_session(lambda: ctx.output(printgpt, 180, check=False), ctx.clock)

        table = read_table()
        if not qualcomm.serial_shown(table):
            # An earlier session's loader still runs (a resumed backup), or one broke mid-transfer and still sends
            # the rest (a lost link, or no mode found at all): it is freed, the stock system starts, and EDL mode is
            # entered
            # afresh from there, where the first session names the serial.
            ctx.progress(None, f"Freeing EDL mode and entering it again through {self.STOCK}")
            self.free_edl(ctx, settings)
            ctx.progress(None, "Reading the partition table")
            table = read_table()
        if qualcomm.unanswered(table):
            raise Failed(qualcomm.NO_ANSWER, self.STALE_EDL_WHERE)
        serial, luns = qualcomm.edl_serial(table), qualcomm.edl_luns(table)
        if not serial or not luns:
            last = next((line.strip() for line in reversed(table.splitlines()) if line.strip()), "")
            msg = "EDL did not show the headset's serial number and partition table" + (f": {last}" if last else ".")
            raise Failed(msg)
        if settings.edl_serial and settings.edl_serial != serial:
            msg = f"The headset in EDL mode is not the one {settings.key('edl_serial')} in .env names."
            raise Failed(msg)
        ctx.set_setting(settings.key("edl_serial"), serial)
        folder = settings.path("backup")
        try:
            self.capture_backup(ctx, settings, folder, luns, resume=resume)
        except Failed as exc:
            if qualcomm.unanswered(str(exc)):
                raise Failed(qualcomm.NO_ANSWER, self.STALE_EDL_WHERE) from exc
            if qualcomm.link_lost(str(exc)):
                raise Failed(qualcomm.LINK_LOST, self.LINK_LOST_WHERE) from exc
            raise
        ctx.progress(None, "Checking the backup")
        self.verify_backup(ctx, folder)
        # Back to the stock system: the engineering bootloader's step enters EDL afresh from there (adb reboot edl). A
        # restart into EDL from this session's loader is not carried out after a whole backup.
        ctx.progress(None, "Restarting the headset into the stock system")
        ctx.output(qualcomm.reboot_argv(settings.edl_program(), settings.path("loader")), 60, check=False)
        # Linux: the loader restarts only once its last message is read (Windows' driver reads it itself).
        qualcomm.drain_until_gone(ctx.clock, reader=self.usb_reader)
        android.wait_booted(
            settings.tool("adb"),
            settings.adb_serial,
            lambda argv, timeout=60: ctx.output(argv, timeout, check=False),
            ctx.clock,
            system=self.STOCK,
        )
        ctx.note(
            f"Your backup is in {folder}: it is your way back to {self.STOCK}. Keep a copy somewhere safe: "
            f"{backups.HOW_TO_EXPORT}."
        )

    def backup_folder(self, ctx: Context) -> bool:
        """Choose the backup's folder: this headset's unfinished one goes on (True), any other stays as it is."""
        settings = ctx.settings(self.settings_class)
        if not settings.path("backup").exists() or self.backup_there(ctx):
            return False
        if self.unfinished_here(ctx):
            ctx.note(f"{settings.path('backup')} holds this headset's unfinished backup: it goes on from there.")
            return True
        # Beside the backup there: a headset's backups share its own folder (backup/CODENAME/).
        new = settings.path("backup").with_name("stock-" + dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S"))
        folder = new.relative_to(REPO).as_posix() if new.is_relative_to(REPO) else str(new)
        ctx.note(
            f"{settings.path('backup')} holds another or an unfinished backup: it stays, this one goes to {folder}."
        )
        ctx.set_setting(settings.key("backup"), folder)
        return False

    def unfinished_here(self, ctx: Context) -> bool:
        """Tell whether .env's backup folder holds this headset's unfinished backup, which can go on."""
        settings = ctx.settings(self.settings_class)
        try:
            identity = self.saved_identity(ctx)
        except (OSError, ValueError, KeyError):
            return False
        return qualcomm.unfinished(settings.path("backup")) == identity

    # -- the way back to the stock system --------------------------------------------------------------
    def stock_running(self, ctx: Context) -> bool:
        """Tell whether the headset .env names answers adb now: the stock system runs, its system is stock already."""
        settings = ctx.settings(self.settings_class)
        rows = android.device_rows(ctx.output([settings.tool("adb"), "devices"], 30, check=False), ("device",))
        return bool(settings.adb_serial) and settings.adb_serial in rows

    def restore_start_recovery(self, ctx: Context) -> None:
        """Look where the headset is, on every run, and start overpressure's recovery for the restore's writes.

        Nothing this computer recorded decides it. A run goes on with the restore an earlier one stopped in only when
        that run ended after this look (Context.stopped_after) and the headset carries no installed system, which no
        step of the restore leaves on it (resume). Otherwise what earlier runs did after this look is forgotten
        (Context.forget_after), and the headset tells:
        - the stock system answers adb: its system is stock already, only its bootloader goes back (STOCK_RAN);
        - EDL mode: no bootloader starts any more, the whole backup goes back over EDL (EDL_ONLY);
        - an installed system that lets this computer in with none of its keys: another computer installed it, and
          overpressure's recovery, which takes any computer, is reached another way (reach_recovery);
        - waiting in its bootloader: it is started, and what comes up tells (after_fastboot); one that comes back to
          its bootloader, or brings up nothing, gets the whole backup over EDL from EDL mode by hand (NO_START);
        - nothing on any link a while after the plug-in (silent): EDL mode by hand, the whole backup (SILENT).
        Any other carries overpressure's recovery or the installed system, which restarts into it.
        """
        if self.RESTORE_PLUG_IN is not None:
            ctx.ask(self.RESTORE_PLUG_IN)
        dev = self.client(ctx)
        if self.resume(ctx, dev):
            return
        ctx.forget_after()
        if self.stock_running(ctx):
            ctx.note(f"{self.STOCK} runs on the headset already: only its bootloader is left.")
            ctx.remember(STOCK_RAN)
            return
        if self.edl_count() != 1 and dev.refuses_this_computer():  # another computer installed it
            dev = self.reach_recovery(ctx, dev)
        elif self.edl_count() != 1 and not dev.listens() and dev.start_from_fastboot():
            started = self.from_fastboot(ctx, dev)
            if started is None:
                return
            dev = started
        elif self.silent(ctx, dev):
            # A recovery that never comes up on USB (misc starts it at every boot), or nothing that starts at all:
            # nothing but EDL mode reaches it, and only the whole backup brings back recovery and misc too.
            ctx.note(self.SILENT)
            self.edl_by_hand(ctx)
        if self.edl_count() == 1:
            ctx.note(self.EDL_RESTORE)
            ctx.remember(EDL_ONLY)
            return
        ctx.remember("")
        dev.recovery()

    def resume(self, ctx: Context, dev: Recovery) -> bool:
        """Go on with the restore an earlier run stopped in after the look; tell whether it does.

        Only where that run stopped after the look (Context.stopped_after) and the headset is where the restore leaves
        it: its steps leave it in overpressure's recovery (a restore through it), its bootloader, EDL mode or the stock
        system, never in an installed system. One that runs one, or a recovery that answers where the restore's route
        never went through it, says the headset changed since. Its route stands; one through overpressure's recovery
        starts it again when a write through it is left and it does not run.
        """
        if not ctx.stopped_after():
            return False
        route = ctx.recall(START_RECOVERY)
        if dev.listens() and (route or not dev.answers() or dev.installed_running()):
            return False
        ctx.note("The restore goes on where it stopped.")
        written = all(ctx.completed(part_task(part)) for part in ("system", "data"))
        if route == "" and not written and not dev.recovery_running():
            dev.recovery()
        return True

    def from_fastboot(self, ctx: Context, dev: Recovery) -> Recovery | None:
        """Tell from what comes up after the bootloader how the restore reaches the headset; None: it needs no recovery.

        The stock system: its system is stock already (STOCK_RAN). Its own system: as found on its link, another
        computer's reached another way (reach_recovery). Nothing, or its bootloader again: EDL mode by hand, for the
        whole backup (NO_START). Return the client that reaches it.
        """
        found = self.after_fastboot(ctx, dev)
        if found == STOCK_RAN:
            ctx.note(f"{self.STOCK} started from the bootloader: only its bootloader is left.")
            ctx.remember(STOCK_RAN)
            return None
        if not found:
            ctx.note(self.NO_START)
            self.edl_by_hand(ctx)
            return dev
        return self.reach_recovery(ctx, dev) if dev.refuses_this_computer() else dev

    def after_fastboot(self, ctx: Context, dev: Recovery) -> str:
        """Return what comes up once the headset, started from its bootloader, has left it.

        STOCK_RAN: the stock system answers adb. "own": its own system answers on its link (overpressure's recovery
        or an installed system). "": it came back to its bootloader, or nothing answered within
        BACK_IN_FASTBOOT_SECONDS.
        """

        def listed() -> bool:
            dev.release_adb()  # Linux: an adb server can hold the headset in fastboot, which then is not listed
            return dev.fastboot_listed()

        until = ctx.clock.monotonic() + self.LEAVE_FASTBOOT_SECONDS
        while listed():
            if ctx.clock.monotonic() >= until:
                return ""  # it never left
            ctx.clock.sleep(2)
        until = ctx.clock.monotonic() + self.BACK_IN_FASTBOOT_SECONDS
        while ctx.clock.monotonic() < until:
            ctx.clock.sleep(5)
            if self.stock_running(ctx):
                return STOCK_RAN
            if dev.listens():
                return "own"
            if listed():
                return ""
        return ""

    def silent(self, ctx: Context, dev: Recovery) -> bool:
        """Tell whether the headset answers on no link for SILENT_SECONDS: not EDL, its bootloader or its own system.

        A system that is still starting answers within that time; one that does not is a recovery that never comes up
        on USB, or a headset that starts nothing at all.
        """
        end = ctx.clock.monotonic() + self.SILENT_SECONDS
        while True:
            if self.edl_count() == 1 or dev.listens() or dev.fastboot_listed():
                return False
            if ctx.clock.monotonic() >= end:
                return True
            ctx.clock.sleep(5)

    def reach_recovery(self, ctx: Context, dev: Recovery) -> Recovery:
        """Reach overpressure's recovery on a headset whose installed system lets in none of this computer's keys.

        Another computer installed it. The recovery takes any computer on the cable: the owner's own private key
        (reach_ask, kept in Settings by its location) reaches the installed system, which the restore then restarts
        into it; without one, or when it does not get in, the owner starts it by hand (RECOVERY_BY_HAND). A headset
        without that way in goes into EDL mode by hand, for the whole backup over EDL. Return the client that
        reaches it.
        """
        settings = ctx.settings(self.settings_class)
        values = ctx.ask(reach_ask(recovery_by_hand=self.RECOVERY_BY_HAND is not None))
        if values.get(REACH) == REACH_KEY:
            path = values.get(REACH_KEY_FILE, "").strip()
            problem = ssh.private_key_problem(Path(path))
            if problem:
                ctx.note(f"{problem}: by hand, then.", "warning")
            else:
                ctx.set_setting(settings.key("ssh_private_key"), path)
                dev = self.client(ctx)  # with the key now
                if dev.answers():
                    ctx.note("Your own SSH key reaches the headset: it restarts into overpressure's recovery itself.")
                    return dev
                ctx.note("Your SSH key does not reach the headset either: by hand, then.", "warning")
        if self.RECOVERY_BY_HAND is None:
            self.edl_by_hand(ctx)
            return dev
        self.recovery_by_hand(ctx, dev)
        return dev

    def recovery_by_hand(self, ctx: Context, dev: Recovery) -> None:
        """Have the owner start overpressure's recovery with the headset's buttons (RECOVERY_BY_HAND); wait for it.

        The recovery lets this computer in, the installed system does not: the wait ends at the first login.
        """
        if self.RECOVERY_BY_HAND is None:
            msg = "the headset's plan names no RECOVERY_BY_HAND instruction"
            raise RuntimeError(msg)

        def in_recovery() -> None:
            if not (dev.listens() and dev.answers()):
                msg = "overpressure's recovery does not answer yet"
                raise RuntimeError(msg)

        ctx.instruct_until(self.RECOVERY_BY_HAND, "overpressure's recovery", self.RECOVERY_SECONDS, in_recovery)

    def back_in_fastboot(self, ctx: Context, dev: Recovery) -> bool:
        """Tell whether the headset, started from fastboot, comes back to it instead of starting the stock system.

        It leaves fastboot to start; within BACK_IN_FASTBOOT_SECONDS it is back there (it cannot start the stock
        system), or the stock system answers on adb, or neither (its setup, without USB debugging yet): then it starts.
        """

        def listed() -> bool:
            dev.release_adb()  # Linux: an adb server can hold the headset in fastboot, which then is not listed
            return dev.fastboot_listed()

        until = ctx.clock.monotonic() + self.LEAVE_FASTBOOT_SECONDS
        while listed():
            if ctx.clock.monotonic() >= until:
                return True  # it never left
            ctx.clock.sleep(2)
        until = ctx.clock.monotonic() + self.BACK_IN_FASTBOOT_SECONDS
        while ctx.clock.monotonic() < until:
            ctx.clock.sleep(5)
            if self.stock_running(ctx):
                return False
            if listed():
                return True
        return False

    def edl_by_hand(self, ctx: Context) -> None:
        """Have the owner put the headset into EDL mode, unless it is the one EDL device already; wait for it."""
        if self.edl_count() == 1:
            return

        def in_edl() -> None:
            if self.edl_count() != 1:
                msg = "the headset is not the one device in EDL mode"
                raise RuntimeError(msg)

        if self.EDL_BY_HAND is None:
            msg = "the headset's plan names no EDL_BY_HAND instruction"
            raise RuntimeError(msg)
        try:
            ctx.instruct_until(self.EDL_BY_HAND, "EDL mode", self.EDL_SECONDS, in_edl)
        except process.Final:
            raise
        except RuntimeError:
            replug_until(ctx, "EDL mode", self.EDL_SECONDS, in_edl)

    def recovery_started(self, ctx: Context) -> bool:  # the restore's look's done check
        """Tell whether the restore's look can be skipped: only going on with a run that took EDL mode.

        A run that stopped after the look on the EDL route or the stuck bootloader's leaves the headset where no
        recovery answers, so looking again finds nothing new. Every other run looks where the headset is first.
        """
        return bool(ctx.stopped_after()) and ctx.recall(START_RECOVERY) in (STOCK_STUCK, EDL_ONLY)

    def restore_part(self, part: str, *options: str) -> Callable[[Context], None]:
        """Return the task that writes the restore's @p part from the backup (dev restore --only PART @p options).

        @p options: dev restore's own, --debug-start for the system part where the headset has one.
        """

        def run(ctx: Context) -> None:
            if part == "recovery":  # into fastboot here, where the wait can ask for a replug
                self.client(ctx).to_fastboot()
            ctx.run([*self.argv(ctx, "restore"), "--installed", "--only", part, *options])

        return run

    @staticmethod
    def restore_written(part: str) -> Callable[[Context], bool]:
        """Return the done check of the restore's @p part: written in an earlier run, or not needed (stock, EDL)."""
        return lambda ctx: (
            ctx.completed(part_task(part)) or ctx.recall(START_RECOVERY) in (STOCK_RAN, STOCK_STUCK, EDL_ONLY)
        )

# SPDX-License-Identifier: Unlicense
"""overpressure.roles: the tasks every headset's plan shares, on a fake headset and its maker's system.

Finding the headset, the backup over EDL and its stale sessions, the recovery's done checks, the owner's
Wi-Fi and SSH key, this computer's checks, the check workflow's rows and the way back to the stock system; beside
them the recovery client's serial in a run (recovery.InRun).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, override
from unittest import mock

from overpressure import doctor, install, localconfig, qualcomm, recovery, roles, ssh, usbaccess, wifi
from overpressure.doctor import Check
from overpressure.headset import Headset, Info, Step
from overpressure.install import Ask, Context, Engine, Stage, Task

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from overpressure.headset import Command

#: Made-up values: no real headset's.
ADB, FASTBOOT, EDL = "ADBFAKE1", "FBFAKE1", "0A1B2C3D"
PASSWORD = "correct horse battery"  # noqa: S105  # a made-up secret the tests look for
SSID = "Home Net"
PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExampleExample me@laptop"
STOCK = "Maker OS"
BUILD = "Maker/fake/fake:1/1.0/test:user/dev-keys"
INFO = Info("fake", "Fake headset")
ADB_MODE = usbaccess.UsbMode(f"{STOCK} with USB debugging", "1234", "0001")
#: What the doctor checks for a link only the stock kernel needs, which the fake's installer never uses.
STOCK_LINK = "the stock kernel's USB link"
PRINTGPT = f"""[INFO]  Serial Number: {EDL}
[INFO]  --- GPT Header LUN 0 ---
[INFO]  --- Partitions LUN 0 ---
[INFO]  --- GPT Header LUN 1 ---
[INFO]  --- Partitions LUN 1 ---
[INFO]  --- GPT Header LUN 2 ---
"""
UNANSWERED = (
    "[ERROR] An unexpected error occurred in 'printgpt': "
    "Cannot proceed: Device mode is Unknown or could not be determined."
)


@dataclass
class FakeSettings(localconfig.DeviceSettings):
    PREFIX = "FAKE_"


class FakeHeadset(Headset):
    """A headset whose steps are the recovery's flash, the installed system's check and the restore."""

    info = INFO

    def commands(self) -> dict[str, Command]:
        return {}

    def steps(self) -> Sequence[Step]:
        return (
            Step("flash", "overpressure's recovery", "Headset", ("dev", "flash"), writes=True),
            Step("check", "Check", "Headset", ("dev", "check")),
            Step("restore", "Restore", "Headset", ("dev", "restore"), writes=True),
        )


class Plan(roles.Roles[FakeSettings]):
    """The fake headset's plan on the roles: its words, and its backup as two programs (a dump and its check)."""

    settings_class = FakeSettings
    usb_modes = (ADB_MODE, qualcomm.EDL_MODE)
    adb_mode = ADB_MODE
    PROVIDED: ClassVar[set[str]] = {".env", FakeSettings.key("adb_serial"), "EDL backup"}
    NOT_INSTALLED: ClassVar[set[str]] = {doctor.BUILDS, STOCK_LINK}
    PLUG_IN = Ask("plug-in", "action", "Connect your headset", "Turn on USB debugging, then plug the headset in.")
    STOCK = STOCK
    EDL_WHERE = "The fake headset is in EDL mode; nothing was written. Run the command above."
    STALE_EDL_WHERE = "Nothing was written. Hold the fake headset's power button, then start the installer again."
    LINK_LOST_WHERE = "Nothing was written. Try another port: the backup goes on from where it stopped."
    RESTORE_PLUG_IN = Ask("plug-in", "action", "Connect your headset", "Plug the headset in.")
    EDL_BY_HAND = Ask("edl", "action", "Put the headset into EDL mode", "Hold both volume buttons.")
    STOPPED_EARLY = f"The install stopped early: {STOCK} is still on the fake headset."
    STUCK = f"The fake headset does not start {STOCK}: its stock bootloader goes back first."
    EDL_RESTORE = "The fake headset is in EDL mode: the whole backup goes back over EDL."

    def __init__(self, root: Path, dev: mock.Mock, *, edl_count: Callable[[], int], trail: list[str]) -> None:
        super().__init__(FakeHeadset(), root=root, work=root / "out" / "dev", computer=list, edl_count=edl_count)
        self.dev: Any = dev  #: the recovery client every task gets
        self.trail = trail  #: what happened, in order: the hooks' calls beside the commands

    @override
    def client(self, ctx: Context) -> recovery.Recovery:
        return self.dev

    @override
    def before_edl(self, ctx: Context, settings: FakeSettings) -> None:
        self.trail.append("before_edl")

    @override
    def saved_identity(self, ctx: Context) -> dict:
        return json.loads(ctx.settings(FakeSettings).path("identity").read_text(encoding="utf-8"))

    @override
    def backup_there(self, ctx: Context) -> bool:
        settings = ctx.settings(FakeSettings)
        try:
            manifest = json.loads((settings.path("backup") / "manifest.json").read_text(encoding="utf-8"))
            return bool(settings.edl_serial) and manifest.get("identity") == self.saved_identity(ctx)
        except (OSError, ValueError):
            return False

    @override
    def capture_backup(
        self, ctx: Context, settings: FakeSettings, folder: Path, luns: list[int], *, resume: bool = False
    ) -> None:
        ctx.run(["fake-dump", folder, "--luns", *map(str, luns), *(["--resume"] if resume else [])])

    @override
    def verify_backup(self, ctx: Context, folder: Path) -> None:
        ctx.run(["fake-verify", folder])


class Run(recovery.InRun[FakeSettings]):
    """The recovery client inside an installer task; fastboot lists one device."""

    def __init__(self, ctx: Context, settings: FakeSettings) -> None:
        self.ctx = ctx
        self.s = settings

    @override
    def run(self, argv: list, timeout: float = 60, *, stdin: object = None, check: bool = True) -> str:
        return f"{FASTBOOT}\tfastboot\n" if argv[-1] == "devices" else ""


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Recorder:
    """A UI that records events and answers asks from a script: a list gives one answer per ask, then none."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.events: list[dict] = []
        self.answers = answers
        self.stop: Callable[[], None] | None = None

    def start(self, stop: Callable[[], None]) -> None:
        self.stop = stop

    def emit(self, event: dict) -> None:
        self.events.append(event)

    def answer(self, ask: Ask) -> dict | None:
        answer = self.answers.get(ask.id)
        if isinstance(answer, list):
            return answer.pop(0) if answer else None
        return answer

    def finished(self) -> dict:
        return next(e for e in self.events if e["event"] == "finished")

    def notes(self) -> list[str]:
        return [e["text"] for e in self.events if e["event"] == "note"]

    def statuses(self) -> dict[str, str]:
        return {e["task"]: e["status"] for e in self.events if e["event"] == "task"}


def yes(*ids: str) -> dict[str, Any]:
    """Return answers that accept each of @p ids without values."""
    return {i: {"answer": i, "accepted": True, "values": {}} for i in ids}


class Harness(unittest.TestCase):
    """A fake headset on this computer's USB: adb's, edl-ng's and the plan's programs answer from the test."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = self.root / ".env"
        self.identity = self.root / "backup" / "device.json"
        self.backup = self.root / "backup" / "stock"
        values = {
            "IDENTITY": self.identity,
            "BACKUP": self.backup,
            "LOADER": self.root / "firehose.elf",
            "EDL": self.root / "edl-ng",
            "PLATFORM_TOOLS": self.root / "pt",
        }
        self.env.write_text(
            "".join(f"{FakeSettings.PREFIX}{k}={v.as_posix()}\n" for k, v in values.items()), encoding="utf-8"
        )
        mine = {k: v for k, v in os.environ.items() if not k.startswith(FakeSettings.PREFIX)}  # .env's alone
        environ = mock.patch.dict(os.environ, mine, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        self.edl = 0  #: EDL devices on USB
        self.leftovers: list[int] = []  #: what a broken session's loader still sends
        self.drained: list[int] = []  #: each read of the loader's last message
        self.spawned: list[tuple[list[str], bytes | None, bool]] = []
        self.captured: list[str] = []
        self.checks: list[Check] = []
        #: A test's own answer to a short command (its text) or a child program (its argv), before the fakes'.
        self.override: Callable[[str], tuple[int, str] | None] = lambda _text: None
        self.spawn_override: Callable[[list[str], Callable[[str], None]], int | None] = lambda _argv, _line: None
        self.dev = mock.Mock()
        self.dev.recovery_running.return_value = False
        self.dev.refuses_this_computer.return_value = False  # this computer installed it: its key gets in
        self.dev.listens.return_value = True  # its own system answers on its link
        self.dev.start_from_fastboot.return_value = False  # not waiting in its bootloader
        self.dev.ssh_argv.side_effect = lambda command: ["ssh", "root@fake", command]
        self.plan = self.new_plan()

    def new_plan(self) -> Plan:
        plan = Plan(self.root, self.dev, edl_count=lambda: self.edl, trail=self.captured)
        plan.computer = lambda: self.checks
        plan.stale_reader = lambda: self.leftovers.pop(0) if self.leftovers else 0
        plan.usb_reader = lambda: self.drained.append(1) or True
        return plan

    # -- the fakes -----------------------------------------------------------------------------
    def spawn(self, argv: list[str], stdin: bytes | None, writes: bool, line: Callable[[str], None]) -> int:  # noqa: FBT001  # the Spawn signature
        self.spawned.append((argv, stdin, writes))
        code = self.spawn_override(argv, line)
        if code is not None:
            return code
        line("ok")
        return 0

    def capture(self, argv: list[str], _timeout: float) -> tuple[int, str]:
        text = " ".join([Path(argv[0]).stem, *argv[1:]])
        self.captured.append(text)
        found = self.override(text)
        if found is not None:
            return found
        if text == "adb devices":
            return 0, f"List of devices attached\n{ADB}\tdevice\n"
        if text.endswith("reboot edl"):
            self.edl = 1
        elif "reset --mode Reset" in text:  # out of EDL, into the stock system
            self.edl = 0
        elif "getprop sys.boot_completed" in text:
            return 0, f"1\n{BUILD}"
        elif "printgpt" in text:
            return 0, PRINTGPT
        return 0, ""

    def engine(self, tasks: Sequence[Task], ui: Recorder, clock: FakeClock | None = None) -> Engine:
        return Engine(
            INFO,
            (Stage("s", "Stage", "", tuple(tasks)),),
            ui,
            root=self.root / "out" / "install",
            env=self.env,
            spawn=self.spawn,
            capture=self.capture,
            clock=clock or FakeClock(),
            battery=lambda: "",
        )

    def run_tasks(self, *tasks: Task, answers: dict[str, Any] | None = None) -> Recorder:
        ui = Recorder(answers or {})
        self.engine(tasks, ui).run()
        return ui

    def settings(self) -> FakeSettings:
        return localconfig.load(FakeSettings, self.env, {})

    def programs(self, name: str) -> list[list[str]]:
        return [argv for argv, _, _ in self.spawned if argv[0] == name]

    def find(self) -> Task:
        return Task("find", "Find the headset", self.plan.find, "a few seconds", where=roles.UNCHANGED)

    def save_identity(self, serial: str = ADB) -> dict:
        record = {"schema": 1, "serial": serial, "fingerprint": BUILD}
        self.identity.parent.mkdir(parents=True, exist_ok=True)
        self.identity.write_text(json.dumps(record), encoding="utf-8")
        return record


class FindTests(Harness):
    """The headset in its maker's system: exactly one adb device, its serial recorded."""

    def test_several_devices_or_none_end_in_words(self):
        self.override = lambda text: (0, f"{ADB}\tdevice\nOTHER\tdevice\n") if text == "adb devices" else None
        ui = self.run_tasks(self.find(), answers=yes("plug-in"))
        self.assertEqual(ui.finished()["task"], "find")
        self.assertIn("More than one Android device", ui.finished()["error"])
        self.assertEqual(ui.notes(), ["More than one Android device is connected: unplug the others."])  # said once
        self.assertNotIn(FakeSettings.key("adb_serial"), self.env.read_text(encoding="utf-8"))

    def test_a_wait_with_nothing_to_do_asks_nothing_and_shows_only_its_progress(self):
        # A start that answers adb by itself (PICO OS's debug start): no card, no hints about the cable.
        looks = iter(["List of devices attached\n", f"List of devices attached\n{ADB}\tdevice\n"])
        self.override = lambda text: (0, next(looks)) if text == "adb devices" else None
        task = Task("find", "Find the headset", lambda ctx: self.plan.find(ctx, waiting="It starts"), "a moment")
        ui = self.run_tasks(task)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertEqual(ui.notes(), [])
        self.assertFalse([e for e in ui.events if e["event"] in ("ask", "instruct")])
        self.assertIn("It starts", [e.get("text") for e in ui.events if e["event"] == "progress"])
        self.assertIn(ADB, self.env.read_text(encoding="utf-8"))

    def test_a_stop_ends_the_wait_for_a_headset_that_is_never_plugged_in(self):
        polls, clock = [], FakeClock()
        ui = Recorder(yes("plug-in"))

        def empty(text: str) -> tuple[int, str] | None:
            if text != "adb devices":
                return None
            polls.append(clock.now)
            if len(polls) == 3:  # the window's Stop, while it waits
                assert ui.stop is not None
                ui.stop()
            return 0, "List of devices attached\n"

        self.override = empty
        self.assertEqual(self.engine((self.find(),), ui, clock).run(), "stopped")
        self.assertEqual(len(polls), 3)
        self.assertLess(clock.now, roles.PLUG_IN_SECONDS / 10)  # not the ten minutes it waits at most
        self.assertEqual((ui.finished()["task"], ui.finished()["where"]), ("find", roles.UNCHANGED))
        self.assertNotIn(FakeSettings.key("adb_serial"), self.env.read_text(encoding="utf-8"))

    def test_adb_without_access_stops_the_search_with_the_fix(self):
        listing = f"List of devices attached\n{ADB}\tno permissions (missing udev rules?); see [x]\n"
        self.override = lambda text: (0, listing) if text == "adb devices" else None
        ui = self.run_tasks(self.find(), answers=yes("plug-in"))
        finished = ui.finished()
        self.assertEqual((finished["status"], finished["task"]), ("failed", "find"))
        self.assertIn(f"may not use the headset in {STOCK} with USB debugging", finished["error"])
        self.assertIn(roles.NOTHING_CHANGED, finished["where"])
        self.assertNotIn(FakeSettings.key("adb_serial"), self.env.read_text(encoding="utf-8"))

    def test_access_that_udev_grants_a_moment_late_is_waited_for(self):
        replies = iter([f"List of devices attached\n{ADB}\tno permissions; see [x]\n"])
        self.override = lambda text: (0, next(replies, f"{ADB}\tdevice\n")) if text == "adb devices" else None
        ui = self.run_tasks(self.find(), answers=yes("plug-in"))
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertEqual(self.settings().adb_serial, ADB)


class BackupTests(Harness):
    """The backup over EDL: the partition table, a session left by an earlier one, a link that broke."""

    def backup_task(self) -> Task:
        return Task(
            "backup", "Back up the headset", self.plan.backup, done=self.plan.backup_there, where="In EDL mode."
        )

    def run_backup(self) -> Recorder:
        return self.run_tasks(self.find(), self.backup_task(), answers=yes("plug-in"))

    def test_the_backup_reads_the_partition_table_over_edl_and_goes_back_to_the_stock_system(self):
        ui = self.run_backup()
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        settings = self.settings()
        self.assertEqual((settings.adb_serial, settings.edl_serial), (ADB, EDL))
        # The firmware LUNs first, userdata's last; then every file checked.
        (dump,) = self.programs("fake-dump")
        self.assertEqual((Path(dump[1]), dump[2:]), (self.backup, ["--luns", "1", "2", "0"]))
        self.assertEqual([Path(argv[1]) for argv in self.programs("fake-verify")], [self.backup])
        # The headset's hook before it leaves the stock system, then EDL; after the backup a normal restart, its
        # last message read (Linux), and the stock system started: a restart into EDL is left undone after it.
        steps = ("before_edl", f"-s {ADB} reboot edl", "printgpt", "reset --mode Reset", "sys.boot_completed")
        order = [next(n for n, text in enumerate(self.captured) if step in text) for step in steps]
        self.assertEqual(order, sorted(order))
        self.assertFalse(any("reset --mode Edl" in text for text in self.captured))
        self.assertEqual(self.drained, [1])
        self.assertTrue(any(f"it is your way back to {STOCK}" in note for note in ui.notes()), ui.notes())

    def test_another_headset_in_edl_or_a_table_without_its_serial_is_never_backed_up(self):
        key, env = FakeSettings.key("edl_serial"), self.env.read_text(encoding="utf-8")
        for name, saved, table, error in (
            # .env names this computer's headset: another one in EDL mode is not backed up, and .env keeps its serial.
            ("another EDL serial", "OTHERFAKE", PRINTGPT, f"is not the one {key} in .env names"),
            # Even a fresh session (through the stock system) shows neither serial nor partitions.
            ("no serial or LUNs", "", "[INFO]  Detected device mode: Firehose\n", "did not show the headset's serial"),
        ):
            with self.subTest(name):
                self.env.write_text(env + (f"{key}={saved}\n" if saved else ""), encoding="utf-8")
                shutil.rmtree(self.root / "out", ignore_errors=True)  # a fresh run, not the last one's state
                self.edl, self.spawned = 0, []
                self.override = lambda text, table=table: (0, table) if "printgpt" in text else None
                finished = self.run_backup().finished()
                self.assertEqual((finished["status"], finished["task"]), ("failed", "backup"))
                self.assertIn(error, finished["error"])
                self.assertEqual(self.programs("fake-dump"), [])
                self.assertEqual(self.settings().edl_serial, saved)

    def test_a_headset_in_edl_mode_already_is_not_taken_out_of_the_stock_system(self):
        ctx = mock.Mock(clock=FakeClock())
        ctx.output.side_effect = lambda argv, timeout=60, **_: self.capture([str(a) for a in argv], timeout)[1]
        self.edl = 1
        self.plan.enter_edl(ctx, FakeSettings(adb_serial=ADB))
        self.assertEqual(self.captured, [])
        self.edl = 0
        self.plan.enter_edl(ctx, FakeSettings(adb_serial=ADB))
        self.assertEqual(self.captured[0], "before_edl")
        self.assertTrue(self.captured[1].endswith(f"-s {ADB} reboot edl"), self.captured)

    def test_edl_without_access_stops_the_backup_before_edl_ng_runs(self):
        self.plan.edl_denied = lambda: True
        ui = self.run_backup()
        finished = ui.finished()
        self.assertEqual((finished["status"], finished["task"]), ("failed", "backup"))
        self.assertIn("may not use the headset in EDL mode", finished["error"])
        self.assertEqual(finished["where"], Plan.EDL_WHERE)
        self.assertFalse(any("printgpt" in text for text in self.captured))
        self.assertEqual(self.spawned, [])

    def test_a_stale_edl_session_at_the_partition_table_says_how_to_start_afresh(self):
        stale = "Passive read timed out (no initial data from device).\n" + UNANSWERED
        self.override = lambda text: (1, stale) if "printgpt" in text else None
        ui = self.run_backup()
        finished = ui.finished()
        self.assertEqual((finished["status"], finished["task"]), ("failed", "backup"))
        self.assertEqual((finished["error"], finished["where"]), (qualcomm.NO_ANSWER, Plan.STALE_EDL_WHERE))
        self.assertEqual(self.programs("fake-dump"), [])

    def test_a_sahara_handshake_that_fails_again_says_how_to_start_afresh_without_a_reset_first(self):
        # edl-ng 1.6 on macOS, a session that no longer answers: libusb fails the handshake with a stalled pipe,
        # and a reset into EDL would need the very session that does not answer.
        failed = (
            "[ERROR] Handshake failed: LibUsbDotNet error: Pipe\n"
            "[WARN] Initial Sahara handshake failed, attempting reset and retry...\n"
            "[ERROR] An unexpected error occurred in 'printgpt': Sahara handshake failed even after reset."
        )
        self.override = lambda text: (1, failed) if "printgpt" in text or "reset --mode" in text else None
        ui = self.run_backup()
        finished = ui.finished()
        self.assertEqual((finished["error"], finished["where"]), (qualcomm.NO_ANSWER, Plan.STALE_EDL_WHERE))
        self.assertFalse(any("reset --mode Edl" in text for text in self.captured))
        self.assertEqual(self.programs("fake-dump"), [])

    def test_a_loader_left_running_enters_edl_afresh_through_the_stock_system_for_the_serial(self):
        replies = iter(["[INFO]  Detected device mode: Firehose\n" + PRINTGPT.split("Serial", maxsplit=1)[0]])
        self.override = lambda text: (0, next(replies, PRINTGPT)) if "printgpt" in text else None
        ui = self.run_backup()
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        texts = self.captured
        # A restart into a fresh EDL session is left undone after a session: a normal one, then adb's from there.
        freed = next(n for n, text in enumerate(texts) if "reset --mode" in text)
        self.assertIn("reset --mode Reset", texts[freed])
        again = next(n for n, text in enumerate(texts) if n > freed and text.endswith("reboot edl"))
        self.assertIn("printgpt", next(text for text in texts[again:] if "edl-ng" in text))
        self.assertEqual(self.settings().edl_serial, EDL)

    def test_a_session_that_broke_mid_transfer_is_read_out_then_restarted_for_the_serial(self):
        # A backup cut off mid-read: its loader still sends the rest, and the next session reads those bytes as
        # its answers. What is left is read first, then the loader takes the restart, and EDL mode is entered afresh.
        replies = iter(["[ERROR] Exception: '.', hexadecimal value 0x00, is an invalid character.\n"])
        self.leftovers = [3693, 0]

        def answer(text: str) -> tuple[int, str] | None:
            if "printgpt" in text:
                return 0, next(replies, PRINTGPT)
            if "--mode" in text:
                self.captured[-1] += f" (left to read: {len(self.leftovers)})"
            return None

        self.override = answer
        ui = self.run_backup()
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        freed = [text for text in self.captured if "reset --mode Reset" in text]
        self.assertTrue(freed[0].endswith("(left to read: 0)"), freed)  # read out before the restart
        self.assertEqual(self.settings().edl_serial, EDL)

    def test_a_stale_edl_session_in_the_dump_says_the_same(self):
        def dump(argv: list[str], line: Callable[[str], None]) -> int | None:
            if argv[0] != "fake-dump":
                return None
            line("error: Command failed: " + UNANSWERED)
            return 1

        self.spawn_override = dump
        finished = self.run_backup().finished()
        self.assertEqual((finished["task"], finished["error"]), ("backup", qualcomm.NO_ANSWER))
        self.assertEqual(finished["where"], Plan.STALE_EDL_WHERE)
        self.assertEqual(self.programs("fake-verify"), [])

    def test_a_link_that_timed_out_mid_backup_says_to_restart_and_that_it_goes_on(self):
        def dump(argv: list[str], line: Callable[[str], None]) -> int | None:
            if argv[0] != "fake-dump":
                return None
            line(r"error: Command failed: \.\COM5 timed out.")
            return 1

        self.spawn_override = dump
        finished = self.run_backup().finished()
        self.assertEqual((finished["task"], finished["error"]), ("backup", qualcomm.LINK_LOST))
        self.assertEqual(finished["where"], Plan.LINK_LOST_WHERE)

    def test_an_unfinished_backup_folder_stays_and_the_new_one_goes_elsewhere(self):
        self.backup.mkdir(parents=True)
        (self.backup / "edl.log").write_text("half a dump", encoding="utf-8")
        self.assertEqual(self.run_backup().finished()["status"], "done")
        new = Path(self.settings().backup)
        self.assertEqual((new.parent, new.name[:6]), (self.backup.parent, "stock-"))  # beside the one there
        self.assertTrue((self.backup / "edl.log").exists())
        (dump,) = self.programs("fake-dump")
        self.assertEqual(Path(dump[1]), new)
        self.assertNotIn("--resume", dump)

    def test_this_headsets_unfinished_backup_goes_on_where_it_stopped(self):
        record = {"identity": self.save_identity()}
        self.backup.mkdir(parents=True)
        (self.backup / qualcomm.UNFINISHED).write_text(json.dumps(record), encoding="utf-8")
        self.run_backup()
        self.assertEqual(Path(self.settings().backup), self.backup)
        (dump,) = self.programs("fake-dump")
        self.assertIn("--resume", dump)
        # Another headset's unfinished backup stays as it is: this one goes elsewhere, from the start.
        record["identity"]["serial"] = "SOMEONE"
        (self.backup / qualcomm.UNFINISHED).write_text(json.dumps(record), encoding="utf-8")
        self.spawned.clear()
        self.run_backup()
        new = Path(self.settings().backup)
        self.assertEqual((new.parent, new.name[:6]), (self.backup.parent, "stock-"))
        (dump,) = self.programs("fake-dump")
        self.assertNotIn("--resume", dump)


class RecoverySystemTests(Harness):
    """The recovery's flash and login, and the done checks of a headset prepared before this run."""

    def tasks(self) -> tuple[Task, ...]:
        return (
            Task("find", "Find the headset", self.plan.find, done=self.plan.prepared, where=roles.UNCHANGED),
            self.plan.flash_task("overpressure's recovery", "In fastboot or starting overpressure's recovery."),
            self.plan.connect_task("In overpressure's recovery."),
        )

    def test_a_prepared_headset_is_asked_once_and_goes_on_without_the_stock_system(self):
        # Its progress is gone (a new release starts over), and overpressure's recovery from this computer answers: the
        # stock system may be gone, so nothing may wait for it, and recovery holds this run's image already.
        self.dev.recovery_running.return_value = True
        self.dev.holds_dev_image.return_value = True
        ui = self.run_tasks(*self.tasks())
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertFalse([e for e in ui.events if e["event"] == "ask"])
        self.assertEqual((self.captured, self.spawned), ([], []))
        self.assertEqual(ui.statuses(), {"find": "skipped", "flash": "skipped", "connect-recovery": "skipped"})
        self.dev.recovery_running.assert_called_once_with()  # asked once per run: it may take 10 s
        self.dev.holds_dev_image.assert_called_once_with()
        self.dev.to_fastboot.assert_not_called()
        self.dev.connect.assert_not_called()

    def test_the_flash_waits_for_fastboot_here_and_the_login_follows_it(self):
        # Prepared, but recovery holds an earlier recovery, which the install would refuse.
        self.dev.recovery_running.return_value = True
        self.dev.holds_dev_image.return_value = False
        order: list[str] = []
        self.dev.to_fastboot.side_effect = lambda: order.append("fastboot")
        self.dev.connect.side_effect = lambda: order.append("connect")

        def flash(argv: list[str], _line: Callable[[str], None]) -> int | None:
            order.append(" ".join(argv[-2:]))
            return None

        self.spawn_override = flash
        tasks = self.tasks()
        self.assertTrue(tasks[1].writes)  # the flash step's
        ui = self.run_tasks(*tasks)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        # The way into fastboot runs here, where a wait asks for a replug; the step only writes; then the login.
        self.assertEqual(order, ["fastboot", "dev flash", "connect"])
        self.dev.connect.assert_called_once_with()
        self.assertEqual(ui.statuses()["find"], "skipped")
        logged = [e["line"] for e in ui.events if e["event"] == "log"]
        self.assertIn("recovery holds an earlier recovery: this one is flashed", logged)
        # As one task (1.17): the same order, one row, skipped as the flash is.
        order.clear()
        self.dev.connect.reset_mock()
        plan = self.new_plan()
        task = plan.start_recovery_task("Start overpressure's recovery", "In fastboot or overpressure's recovery.")
        self.assertEqual((task.id, task.writes), ("flash", True))
        ui = self.run_tasks(task)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertEqual(order, ["fastboot", "dev flash", "connect"])
        self.dev.holds_dev_image.return_value = True
        done = self.new_plan().start_recovery_task("", "").done
        self.assertTrue(done is not None and done(mock.Mock()))
        # A headset not prepared before is flashed without a look at its recovery.
        self.dev.reset_mock()
        self.dev.recovery_running.return_value = False
        self.assertFalse(self.new_plan().flashed(mock.Mock()))
        self.dev.holds_dev_image.assert_not_called()


class CheckTests(Harness):
    def test_a_check_part_runs_the_check_step_and_shows_the_warnings_of_its_last_run(self):
        runs = (
            ("check-20261117-090000-session", "an earlier run's"),
            ("check-20261118-090000-session", "SteamVR saw no controllers: turn them on"),
            ("check-20261118-100000-imu", "another part's"),
        )
        for name, warning in runs:
            (self.plan.work / name).mkdir(parents=True)
            (self.plan.work / name / "result.json").write_text(json.dumps({"warnings": [warning]}), encoding="utf-8")
        (self.plan.work / "check-20261119-090000-session").mkdir()  # a run cut off: no result
        task = self.plan.check_part_task("session", "SteamVR on the panels", "about 4 min")
        self.assertEqual((task.id, task.where, task.writes), ("check-session", roles.CHECK_WHERE, False))
        ui = self.run_tasks(task)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        (argv,) = [argv for argv, _, _ in self.spawned]
        self.assertEqual(argv[-5:], ["dev", "check", "--installer", "--part", "session"])
        notes = [(e["level"], e["text"]) for e in ui.events if e["event"] == "note"]
        self.assertEqual(notes, [("warning", "SteamVR saw no controllers: turn them on")])
        (self.plan.work / "check-20261118-100000-imu" / "result.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.plan.warnings(self.plan.work / "check-20261118-100000-imu"), [])


class OwnerTests(Harness):
    """The owner's Wi-Fi network and SSH key: asked early, the network written last, a secret nowhere else."""

    def tasks(self) -> tuple[Task, ...]:
        return (
            Task("wifi", "Wi-Fi (optional)", self.plan.wifi, "a minute"),
            Task("ssh-key", "Your SSH key (optional)", self.plan.ssh_key, "a minute"),
            Task("wifi-profile", "Wi-Fi on the headset", self.plan.wifi_profile, writes=True),
        )

    def test_the_wifi_password_reaches_the_headset_on_stdin_only(self):
        answers = {"wifi": {"answer": "wifi", "accepted": True, "values": {"ssid": SSID, "password": PASSWORD}}}
        ui = self.run_tasks(*self.tasks(), answers=answers | yes("ssh-key"))
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        ((argv, data, writes),) = [s for s in self.spawned if s[1] is not None]
        self.assertEqual((argv, writes), (["ssh", "root@fake", wifi.COMMAND], True))
        self.assertTrue(all(PASSWORD not in word and SSID not in word for word in argv))
        self.assertIn(f"psk={PASSWORD}".encode(), data or b"")
        self.assertIn(f"ssid={SSID}".encode(), data or b"")
        self.assertNotIn(PASSWORD, json.dumps(ui.events))
        self.assertNotIn(SSID, json.dumps(ui.events))
        for path in (self.root / "out" / "install" / INFO.codename).iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(PASSWORD, text, path.name)
            self.assertNotIn(SSID, text, path.name)
        self.assertNotIn(PASSWORD, self.env.read_text(encoding="utf-8"))
        self.assertTrue(any("Wi-Fi" in note for note in ui.notes()), ui.notes())

    def test_no_wifi_writes_no_profile(self):
        ui = self.run_tasks(*self.tasks(), answers=yes("wifi", "ssh-key"))
        self.assertEqual(ui.finished()["status"], "done")
        self.assertFalse([1 for _, data, _ in self.spawned if data is not None])
        self.assertTrue(any("No Wi-Fi" in note for note in ui.notes()), ui.notes())

    def test_a_skipped_wifi_is_not_asked_again_in_a_later_run(self):
        ui = self.run_tasks(*self.tasks(), answers=yes("wifi", "ssh-key"))
        self.assertEqual(ui.finished()["status"], "done")
        state = self.root / "out" / "install" / INFO.codename / install.STATE
        record = json.loads(state.read_text(encoding="utf-8"))
        record["tasks"].pop("wifi-profile")  # a later run, after a stop before the profile
        state.write_text(json.dumps(record), encoding="utf-8")
        ui = self.run_tasks(*self.tasks())  # nothing answers: an ask would stop the run
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertFalse([e for e in ui.events if e["event"] == "ask"])

    def test_the_owners_ssh_key_goes_to_the_settings_for_the_install(self):
        answers = yes("wifi")
        answers["ssh-key"] = {"answer": "ssh-key", "accepted": True, "values": {"key": PUBLIC_KEY}}
        ui = self.run_tasks(*self.tasks(), answers=answers)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        path = self.settings().path("ssh_public_key")
        self.assertEqual(
            (path, path.read_text(encoding="utf-8")), (self.plan.work / roles.OWNER_KEY, PUBLIC_KEY + "\n")
        )
        # A later install takes the key the settings name without asking.
        (self.root / "out" / "install" / INFO.codename / install.STATE).unlink()
        ui = self.run_tasks(*self.tasks(), answers=yes("wifi"))
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertNotIn("ssh-key", [e.get("id") for e in ui.events if e["event"] == "ask"])
        self.assertTrue(any(n.startswith("Your SSH key comes from") for n in ui.notes()), ui.notes())

    def test_no_private_key_is_taken_for_a_public_one(self):
        answers = yes("wifi")
        private = {"answer": "ssh-key", "accepted": True, "values": {"key": "-----BEGIN OPENSSH PRIVATE KEY-----"}}
        answers["ssh-key"] = [private, {"answer": "ssh-key", "accepted": True, "values": {}}]
        ui = self.run_tasks(*self.tasks(), answers=answers)
        self.assertEqual(ui.finished()["status"], "done", ui.finished())
        self.assertIn(ssh.NO_PUBLIC_KEY, ui.notes())
        self.assertEqual(self.settings().ssh_public_key, "")
        self.assertFalse((self.plan.work / roles.OWNER_KEY).exists())


class ComputerTests(Harness):
    def test_a_plan_that_installs_no_builds_runs_none_of_the_build_containers_checks(self):
        # They start the container, whose engine asks the owner to share the data folder with it.
        class Installs(roles.Roles[FakeSettings]):
            NOT_INSTALLED: ClassVar[set[str]] = {doctor.BUILDS}

        class Builds(roles.Roles[FakeSettings]):
            NOT_INSTALLED: ClassVar[set[str]] = set()

        for kind, builds in ((Installs, False), (Builds, True)):
            plan = kind(FakeHeadset(), root=self.root, work=self.root / "out" / "dev", edl_count=lambda: 0)
            with mock.patch.object(roles.doctor, "run", return_value=[]) as run:
                plan.computer()
            self.assertIs(run.call_args.kwargs["builds"], builds)

    def test_the_doctor_ignores_what_the_installer_provides(self):
        self.checks = [
            Check(FakeSettings.key("adb_serial"), doctor.HEADSET, doctor.MISSING, "empty"),
            Check("EDL backup", doctor.HEADSET, doctor.MISSING, "none"),
            Check("build container image", doctor.BUILDS, doctor.MISSING, "not pulled", "overpressure container pull"),
            Check("NCM helper", STOCK_LINK, doctor.MISSING, "not there", "install it"),
            Check("adb", doctor.HEADSET, doctor.OK, "found"),
            Check("git config", "build", doctor.WARNING, "none", "git config"),
        ]
        doctor_task = Task("doctor", "Everything else this computer needs", self.plan.check_computer, where="here")
        ui = self.run_tasks(doctor_task)
        self.assertEqual(ui.statuses()["doctor"], "done")
        notes = [(e["level"], e["text"]) for e in ui.events if e["event"] == "note"]
        self.assertEqual(notes, [("warning", "git config: none (git config)")])
        # Every check it looked at is in the details, also the ones that passed; none of what it provides.
        logged = [e["line"] for e in ui.events if e["event"] == "log" and e.get("task") == "doctor"]
        self.assertIn(f"ok: adb ({doctor.HEADSET}): found", logged)
        self.assertIn("warning: git config (build): none", logged)
        for name in (FakeSettings.key("adb_serial"), "EDL backup", "build container", "NCM helper"):
            self.assertFalse(any(name in line for line in logged), name)
        self.checks.append(Check("ssh", doctor.HEADSET, doctor.MISSING, "not on PATH", "OpenSSH"))
        (self.root / "out" / "install" / INFO.codename / install.STATE).unlink()  # a fresh start: it runs again
        finished = self.run_tasks(doctor_task).finished()
        self.assertEqual((finished["task"], finished["where"]), ("doctor", roles.UNCHANGED))
        for fact in ("ssh", doctor.HEADSET, "not on PATH", "OpenSSH"):  # the check, its finding and its fix
            self.assertIn(fact, finished["error"])


class RestoreTests(Harness):
    """The way back: where the restore finds the headset decides which writes it needs."""

    def ctx(self, listing: str = "List of devices attached\n") -> mock.Mock:
        ctx = mock.Mock(clock=FakeClock())
        ctx.settings.return_value = mock.Mock(adb_serial=ADB, tool=mock.Mock(return_value="adb"))
        ctx.output.return_value = listing
        ctx.stopped_after.return_value = False  # no earlier run to go on with
        return ctx

    def stopped(self, tasks: dict, **more: object) -> None:
        """Record this computer's install as it stopped: @p tasks' statuses, and @p more of its state."""
        record = self.root / "out" / "install" / INFO.codename / install.STATE
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"schema": 1, "tasks": tasks, **more}), encoding="utf-8")

    def test_the_restore_takes_the_installed_path_unless_the_stock_system_runs(self):
        ctx = self.ctx()
        self.plan.restore_start_recovery(ctx)
        self.assertEqual(ctx.ask.call_args.args[0], Plan.RESTORE_PLUG_IN)
        ctx.remember.assert_called_once_with("")
        self.dev.recovery.assert_called_once_with()
        self.dev.reset_mock()
        ctx = self.ctx(f"List of devices attached\n{ADB}\tdevice\n")
        self.plan.restore_start_recovery(ctx)
        self.assertEqual(self.dev.method_calls, [])
        ctx.note.assert_called_once()
        self.assertIn(STOCK, ctx.note.call_args.args[0])  # the stock system runs already
        ctx.remember.assert_called_once_with(roles.STOCK_RAN)
        # Its writes are not needed; one an earlier run wrote is done too; any other runs.
        for recalled, completed, done in ((roles.STOCK_RAN, False, True), ("", True, True), ("", False, False)):
            ctx.recall.return_value, ctx.completed.return_value = recalled, completed
            self.assertEqual(self.plan.restore_written("system")(ctx), done, (recalled, completed))
        # The look runs on every run, whatever an earlier one recorded, unless the run goes on in EDL mode.
        ctx.completed.return_value = True
        for stopped, route, skipped in (
            (False, roles.EDL_ONLY, False),
            (True, roles.STOCK_RAN, False),
            (True, "", False),
            (True, roles.EDL_ONLY, True),
            (True, roles.STOCK_STUCK, True),
        ):
            ctx.stopped_after.return_value, ctx.recall.return_value = stopped, route
            self.assertEqual(self.plan.recovery_started(ctx), skipped, (stopped, route))

    def test_a_headset_waiting_in_its_bootloader_is_started_and_what_comes_up_decides(self):
        # This computer's install records say it stopped before overpressure's recovery: they decide nothing.
        self.stopped({"backup": {"status": "done"}, "stage-abl": {"status": "failed"}})
        for found, route, notes in (
            (roles.STOCK_RAN, roles.STOCK_RAN, 1),  # the stock system: its system is stock, only the bootloader
            ("own", "", 0),  # its own system: overpressure's recovery from there
            ("", roles.EDL_ONLY, 2),  # nothing, or its bootloader again: the whole backup from EDL mode by hand
        ):
            self.edl = 0
            self.dev.reset_mock()
            self.dev.listens.return_value = False
            self.dev.start_from_fastboot.return_value = True
            self.dev.refuses_this_computer.return_value = False
            ctx = self.ctx()
            with (
                mock.patch.object(self.plan, "after_fastboot", return_value=found),
                mock.patch.object(self.plan, "edl_by_hand", side_effect=lambda _ctx: setattr(self, "edl", 1)) as edl,
            ):
                self.plan.restore_start_recovery(ctx)
            self.dev.start_from_fastboot.assert_called_once_with()
            ctx.remember.assert_called_once_with(route)
            self.assertEqual(self.dev.recovery.called, route == "", found)
            self.assertEqual(edl.called, route == roles.EDL_ONLY, found)
            self.assertEqual(len(ctx.note.call_args_list), notes, found)
        self.assertEqual(ctx.note.call_args_list[0].args[0], Plan.NO_START)

    def test_what_comes_up_after_the_bootloader(self):
        ctx = mock.Mock(clock=FakeClock())
        dev = mock.Mock()

        def comes_up(fastboot: list[bool], adb: list[bool], link: list[bool]) -> str:
            dev.fastboot_listed.side_effect = iter(fastboot)
            dev.listens.side_effect = iter(link)
            with mock.patch.object(self.plan, "stock_running", side_effect=iter(adb)):
                return self.plan.after_fastboot(ctx, dev)

        self.assertEqual(comes_up([True, False, False, True], [False, False], [False, False]), "")  # back
        self.assertEqual(comes_up([False], [True], []), roles.STOCK_RAN)
        self.assertEqual(comes_up([False], [False], [True]), "own")
        self.assertEqual(comes_up([True] * 100, [], []), "")  # it never left
        self.assertEqual(comes_up([False] * 100, [False] * 100, [False] * 100), "")  # nothing comes

    def test_this_computers_install_records_decide_nothing(self):
        # This computer's install stopped early, but the headset runs a system another data folder installed.
        self.stopped({"tools": {"status": "skipped"}, "prefetch": {"status": "done"}})
        ctx = self.ctx()
        self.plan.restore_start_recovery(ctx)
        self.dev.start_from_fastboot.assert_not_called()
        self.dev.recovery.assert_called_once_with()
        ctx.remember.assert_called_once_with("")

    def test_a_headset_that_answers_on_no_link_gets_its_whole_backup_over_edl_by_hand(self):
        # A recovery that never comes up on USB, which misc starts at every boot: only EDL mode reaches it.
        self.dev.listens.return_value = False
        self.dev.fastboot_listed.return_value = False
        ctx = self.ctx()
        with mock.patch.object(self.plan, "edl_by_hand", side_effect=lambda _ctx: setattr(self, "edl", 1)) as hand:
            self.plan.restore_start_recovery(ctx)
        hand.assert_called_once_with(ctx)
        self.assertGreaterEqual(ctx.clock.monotonic(), Plan.SILENT_SECONDS)  # it waited for a system still starting
        self.assertEqual([c.args[0] for c in ctx.note.call_args_list], [Plan.SILENT, Plan.EDL_RESTORE])
        ctx.remember.assert_called_once_with(roles.EDL_ONLY)
        self.dev.recovery.assert_not_called()
        # One whose system comes up meanwhile is not silent: the installed path.
        self.edl = 0
        self.dev.reset_mock()
        self.dev.refuses_this_computer.return_value = False
        self.dev.fastboot_listed.return_value = False
        self.dev.listens.side_effect = [False, False, True]
        ctx = self.ctx()
        with mock.patch.object(self.plan, "edl_by_hand") as hand:
            self.plan.restore_start_recovery(ctx)
        hand.assert_not_called()
        self.dev.recovery.assert_called_once_with()

    def test_a_headset_found_in_edl_gets_its_whole_backup_over_edl_instead_of_the_other_writes(self):
        self.edl = 1
        ctx = self.ctx()
        self.plan.restore_start_recovery(ctx)
        self.dev.recovery.assert_not_called()
        self.dev.start_from_fastboot.assert_not_called()
        ctx.remember.assert_called_once_with(roles.EDL_ONLY)
        ctx.note.assert_called_once_with(Plan.EDL_RESTORE)
        ctx.recall.side_effect = lambda task: roles.EDL_ONLY if task == roles.START_RECOVERY else ""
        ctx.completed.return_value = False
        for part in ("system", "data", "recovery"):
            self.assertTrue(self.plan.restore_written(part)(ctx), part)
        self.dev.recovery_running.assert_not_called()

    def test_a_headset_another_computer_installed_restarts_into_the_recovery_with_the_owners_key(self):
        # The owner's private key (Settings) gets into its installed system: nothing refused, nothing to ask. The
        # restore restarts it into overpressure's recovery, which takes any computer, and writes from there.
        self.dev.refuses_this_computer.return_value = False
        ctx = self.ctx()
        self.plan.restore_start_recovery(ctx)
        self.dev.recovery.assert_called_once_with()
        self.dev.to_edl.assert_not_called()
        self.assertNotIn(roles.REACH, [c.args[0].id for c in ctx.ask.call_args_list])
        ctx.remember.assert_called_once_with("")

    def test_without_a_key_that_gets_in_the_restore_asks_how_and_reaches_the_recovery(self):
        self.dev.refuses_this_computer.return_value = True
        key = self.root / "id_ed25519"
        key.write_text("private", encoding="utf-8")
        by_hand = Ask("recovery", "action", "Start overpressure's recovery", "Hold volume up while switching it on.")
        for way, answers, has_way_in, end in (
            (roles.REACH_HAND, False, True, "recovery by hand"),  # the headset's buttons start the recovery
            (roles.REACH_HAND, False, False, "edl by hand"),  # a headset without that way in: EDL mode by hand
            (roles.REACH_KEY, True, True, "key"),  # a key now: kept in Settings, the restore restarts it
            (roles.REACH_KEY, False, True, "recovery by hand"),  # a key that does not get in either: by hand after all
        ):
            self.dev.reset_mock()
            self.edl = 0
            self.dev.answers.return_value = answers
            ctx = self.ctx()
            ctx.settings.return_value.ssh_private_key = ""
            ctx.settings.return_value.key.side_effect = lambda name: f"FAKE_{name.upper()}"

            def ask(question: Ask, way: str = way) -> dict[str, str]:
                if question.id == roles.REACH:
                    return {roles.REACH: way, roles.REACH_KEY_FILE: str(key)}
                return {}

            ctx.ask.side_effect = ask
            with (
                mock.patch.object(Plan, "RECOVERY_BY_HAND", by_hand if has_way_in else None),
                mock.patch.object(self.plan, "edl_by_hand", side_effect=lambda _ctx: setattr(self, "edl", 1)) as edl,
                mock.patch.object(self.plan, "recovery_by_hand") as recovery_by_hand,
            ):
                self.plan.restore_start_recovery(ctx)
            case = f"{way}, {end}"
            self.assertIn(roles.REACH, [c.args[0].id for c in ctx.ask.call_args_list])
            self.assertEqual(edl.called, end == "edl by hand", case)
            self.assertEqual(recovery_by_hand.called, end == "recovery by hand", case)
            self.dev.to_edl.assert_not_called()
            if way == roles.REACH_KEY:  # the key's location is kept, never the key
                ctx.set_setting.assert_called_once_with("FAKE_SSH_PRIVATE_KEY", str(key))
            if end == "edl by hand":
                ctx.remember.assert_called_once_with(roles.EDL_ONLY)
                self.dev.recovery.assert_not_called()
            else:  # overpressure's recovery: the restore's own writes
                ctx.remember.assert_called_once_with("")
                self.dev.recovery.assert_called_once_with()

    def test_the_recovery_by_hand_waits_for_the_first_login(self):
        # The installed system refuses this computer, overpressure's recovery lets it in: the wait ends there.
        by_hand = Ask("recovery", "action", "Start overpressure's recovery", "Hold volume up while switching it on.")
        ctx = self.ctx()
        tries = []

        def instruct_until(ask: Ask, _what: str, seconds: float, operation: Callable[[], object]) -> object:
            self.assertIs(ask, by_hand)
            self.assertEqual(seconds, Plan.RECOVERY_SECONDS)
            for answered in (False, False, True):  # the installed system, the restart, then the recovery
                self.dev.answers.return_value = answered
                tries.append(answered)
                try:
                    return operation()
                except RuntimeError:
                    continue
            self.fail("the wait did not end at the recovery's login")
            return None

        ctx.instruct_until.side_effect = instruct_until
        self.dev.listens.return_value = True
        with mock.patch.object(Plan, "RECOVERY_BY_HAND", by_hand):
            self.plan.recovery_by_hand(ctx, self.dev)
        self.assertEqual(tries, [False, False, True])
        with mock.patch.object(Plan, "RECOVERY_BY_HAND", None), self.assertRaises(RuntimeError):
            self.plan.recovery_by_hand(ctx, self.dev)  # a headset without a way in by hand never gets here

    def test_the_question_shows_the_key_file_only_under_its_choice(self):
        for way_in in (True, False):
            ask = roles.reach_ask(recovery_by_hand=way_in)
            field = ask.event()["fields"][0]
            self.assertEqual([o["value"] for o in field["options"]], [roles.REACH_KEY, roles.REACH_HAND])
            sub = field["options"][0]["fields"][0]
            self.assertEqual(
                (sub["name"], sub["setting"], sub["path"]), (roles.REACH_KEY_FILE, "ssh_private_key", True)
            )
            self.assertEqual(field["options"][1]["fields"], [])
            # By hand: the recovery with the headset's buttons where it has that way in, EDL mode otherwise.
            self.assertEqual("EDL" in field["options"][1]["text"], not way_in)
            # The key file is needed only while its choice is: by hand needs nothing more.
            self.assertEqual([f.name for f in ask.needed({roles.REACH: roles.REACH_KEY})], [roles.REACH_KEY_FILE])
            self.assertEqual(ask.needed({roles.REACH: roles.REACH_HAND}), [])
            self.assertEqual([f.name for f in ask.every_field()], [roles.REACH, roles.REACH_KEY_FILE])

    def test_a_restore_goes_on_only_where_the_headset_is_where_it_stopped(self):
        # 6 December 2026: a restore an older app stopped (its route "the stock system ran") went on days later on a
        # headset that ran the installed system again: it skipped every write and waited for the stock system.
        recall: dict[str, str] = {}
        for route, listens, answers, installed, goes_on in (
            ("", True, True, True, False),  # this computer's installed system runs: the headset changed since
            ("", True, False, False, False),  # another computer's installed system
            ("", True, True, False, True),  # overpressure's recovery, where a restore through it leaves it
            (roles.STOCK_RAN, True, True, False, False),  # a recovery the stock system's route never went through
            (roles.STOCK_RAN, False, False, False, True),  # its bootloader, EDL mode or the stock system
        ):
            recall[roles.START_RECOVERY] = route
            self.dev.reset_mock()
            self.dev.listens.return_value, self.dev.answers.return_value = listens, answers
            self.dev.installed_running.return_value = installed
            self.dev.refuses_this_computer.return_value = listens and not answers
            ctx = self.ctx()
            ctx.stopped_after.return_value = True
            ctx.recall.side_effect = lambda task: recall.get(task, "")
            with mock.patch.object(self.plan, "reach_recovery", return_value=self.dev):
                self.plan.restore_start_recovery(ctx)
            case = (route, listens, answers, installed)
            self.assertEqual(ctx.forget_after.called, not goes_on, case)
            if goes_on:  # its route stands
                ctx.remember.assert_not_called()
            else:  # it looks afresh: the headset's own system restarts into overpressure's recovery
                ctx.remember.assert_called_once_with("")
                self.dev.recovery.assert_called_once_with()
        # Going on through overpressure's recovery starts it again where a write through it is left.
        recall[roles.START_RECOVERY] = ""
        for running, written, starts in ((False, False, True), (True, False, False), (False, True, False)):
            self.dev.reset_mock()
            self.dev.listens.return_value, self.dev.answers.return_value = True, True
            self.dev.installed_running.return_value = False
            self.dev.recovery_running.return_value = running
            ctx = self.ctx()
            ctx.stopped_after.return_value = True
            ctx.completed.return_value = written
            ctx.recall.side_effect = lambda task: recall.get(task, "")
            self.plan.restore_start_recovery(ctx)
            self.assertEqual(self.dev.recovery.called, starts, (running, written))
            ctx.forget_after.assert_not_called()

    def test_a_headset_is_stuck_when_it_comes_back_to_fastboot_and_starts_when_the_stock_system_answers(self):
        ctx = mock.Mock(clock=FakeClock())
        dev = mock.Mock()

        def answers(fastboot: list[bool], adb: list[bool]) -> bool:
            dev.fastboot_listed.side_effect = iter(fastboot)
            with mock.patch.object(self.plan, "stock_running", side_effect=iter(adb)):
                return self.plan.back_in_fastboot(ctx, dev)

        # It leaves fastboot, then shows up there again: it cannot start the stock system.
        self.assertTrue(answers([True, False, False, True], [False, False]))
        # It leaves fastboot, then the stock system answers on adb.
        self.assertFalse(answers([False, False], [False, True]))
        # It never leaves fastboot.
        self.assertTrue(answers([True] * 100, []))
        # Neither comes (the stock system's setup, USB debugging not on yet): it starts.
        self.assertFalse(answers([False] * 100, [False] * 100))
        dev.release_adb.assert_called()  # before each look: an adb server can hold it in fastboot

    def test_each_part_of_the_restore_runs_on_its_own_and_recovery_reaches_fastboot_here(self):
        ctx = mock.Mock()
        with mock.patch.object(self.plan, "argv", side_effect=lambda _ctx, key: ["python", "dev", key]):
            self.plan.restore_part("system")(ctx)
            self.dev.to_fastboot.assert_not_called()
            self.plan.restore_part("recovery")(ctx)
        self.dev.to_fastboot.assert_called_once_with()
        argvs = [c.args[0] for c in ctx.run.call_args_list]
        self.assertEqual(
            argvs, [["python", "dev", "restore", "--installed", "--only", p] for p in ("system", "recovery")]
        )
        # dev restore's own options follow the part: a headset's debug start.
        ctx = mock.Mock()
        with mock.patch.object(self.plan, "argv", side_effect=lambda _ctx, key: ["python", "dev", key]):
            self.plan.restore_part("system", "--debug-start")(ctx)
        self.assertEqual(ctx.run.call_args.args[0][-3:], ["--only", "system", "--debug-start"])


class InRunTests(unittest.TestCase):
    def test_a_fastboot_serial_learnt_in_a_run_is_recorded(self):
        ctx = mock.Mock()
        client = Run(ctx, FakeSettings(adb_serial=ADB, platform_tools="pt"))
        self.assertTrue(client.fastboot_listed())  # the one device in fastboot is the headset
        self.assertEqual(client.s.fastboot_serial, FASTBOOT)
        ctx.set_setting.assert_called_once_with(FakeSettings.key("fastboot_serial"), FASTBOOT)
        self.assertTrue(client.fastboot_listed())  # by its serial now: nothing more to learn
        ctx.set_setting.assert_called_once()


class NewerTests(unittest.TestCase):
    def test_an_output_counts_while_none_of_its_inputs_is_newer(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output, source, tree = root / "out.img", root / "recipe", root / "overlay"
            (tree / "etc").mkdir(parents=True)
            for path in (source, tree / "etc" / "file"):
                path.write_text("x", encoding="utf-8")
                os.utime(path, (1000, 1000))
            self.assertFalse(roles.newer(output, source))  # nothing made yet
            output.write_text("x", encoding="utf-8")
            os.utime(output, (2000, 2000))
            self.assertTrue(roles.newer(output, source, tree, root / "gone"))  # an input not there counts for nothing
            os.utime(tree / "etc" / "file", (3000, 3000))
            self.assertFalse(roles.newer(output, source, tree))  # a folder's files count


if __name__ == "__main__":
    unittest.main()

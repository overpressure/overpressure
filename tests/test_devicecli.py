# SPDX-License-Identifier: Unlicense
"""overpressure.devicecli: a headset's device commands (probe, backup, stage, restore-abl, restore-all), on fakes.

A fake headset's commands: overpressure's, two model properties, and one command of its own that reads the identity
and the backup. The programs (adb, fastboot, EDL) are fakes of devicecli.run.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import patch

from overpressure import devicecli, localconfig, process

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Example(devicecli.DeviceCommands):
    """A fake headset's device commands: its tools, the model properties its probe reads, and its own seal."""

    MODEL_PROPERTIES: ClassVar[dict[str, str]] = {"model": "ro.example.model", "memory": "ro.example.memory"}
    WITH_IDENTITY: ClassVar[tuple[str, ...]] = (*devicecli.DeviceCommands.WITH_IDENTITY, "seal")

    def __init__(self, settings: localconfig.DeviceSettings | None = None) -> None:
        self.tools = settings or localconfig.DeviceSettings(platform_tools="/opt/example-tools")

    def settings(self) -> localconfig.DeviceSettings:
        """Return the fake's settings."""
        return self.tools

    def add_own(self, sub: argparse._SubParsersAction) -> None:
        """Add the seal, a command that reads the identity and the backup."""
        self.add_identity(sub.add_parser("seal"))

    def run_own(self, args: argparse.Namespace, identity: dict | None) -> bool:
        """Run the seal once the identity and its backup are checked."""
        if args.command != "seal" or identity is None:
            return False
        if args.execute:
            devicecli.run(["sealer", identity["serial"]])
        else:
            sys.stdout.write(f"sealer {identity['serial']}\n")  # its preview
        return True


COMMANDS = Example()

IDENTITY: dict[str, Any] = {
    "schema": 1,
    "serial": "ABC",
    "chip_id": 1234567,
    "fingerprint": "Maker/example/EX1:10/1.0/build:user/dev-keys",
    "oem_state": "true",
}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.identity = self.root / "device.json"
        self.record = dict(IDENTITY)
        self.identity.write_text(json.dumps(self.record))
        self.backup = self.root / "backup"
        self.backup.mkdir()
        (self.backup / "abl.bin").write_bytes(b"original stock ABL")
        self.manifest = {
            "schema": 1,
            "identity": self.record,
            "files": {"abl.bin": devicecli.digest(self.backup / "abl.bin")},
        }
        (self.backup / "manifest.json").write_text(json.dumps(self.manifest))
        self.loader = self.root / "loader.elf"
        self.loader.write_bytes(b"test loader")
        self.image = self.root / "engineering.elf"
        self.image.write_bytes(b"engineering")
        self.readback = self.root / "readback.bin"
        # The EDL client is there (require_client): the programs themselves are fakes of devicecli.run.
        self.enterContext(patch.object(devicecli.shutil, "which", return_value="edl"))

    def args(self, command: str) -> list[str]:
        args = [command, "--identity", str(self.identity), "--backup", str(self.backup)]
        if command != "seal":
            args += ["--loader", str(self.loader), "--edl-backend", "bkerler"]
        if command in ("stage", "restore-abl"):
            args += ["--partition", "abl", "--readback", str(self.readback)]
        if command == "stage":
            args += ["--image", str(self.image), "--sha256", devicecli.digest(self.image)["sha256"]]
        return args

    def call(self, args: list[str]) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return COMMANDS.main(args)

    def test_previews_never_contact_tools(self):
        with patch.object(devicecli, "run") as run, patch.object(devicecli, "run_dump") as dump:
            for command in ("backup", "stage", "restore-abl", "seal"):
                self.assertEqual(self.call(self.args(command)), 0, command)
            run.assert_not_called()
            dump.assert_not_called()

    def test_python_edl_entrypoint_keeps_arguments_separate(self):
        script = self.root / "tool with spaces" / "edl.py"
        args = COMMANDS.parser().parse_args(
            [*self.args("backup"), "--edl-script", str(script), "--edl-python", "venv/python.exe"]
        )
        command = devicecli.edl_command(args, "rl", str(self.backup), "--genxml")
        # Relative tool paths become absolute: CreateProcess rejects "venv/python.exe".
        self.assertEqual(command[:3], [str(Path("venv/python.exe").resolve()), str(script.resolve()), "rl"])
        self.assertIn("--memory=ufs", command)

    def test_the_default_client_is_edl_ng_as_the_settings_name_it(self):
        args = COMMANDS.parser().parse_args(
            ["backup", "--identity", str(self.identity), "--backup", str(self.backup), "--loader", str(self.loader)]
        )
        COMMANDS.default_tools(args)
        self.assertEqual(args.edl_backend, "edl-ng")
        self.assertEqual(args.edl, str(COMMANDS.settings().edl_program()))
        args = COMMANDS.parser().parse_args([*self.args("backup")])
        COMMANDS.default_tools(args)
        self.assertEqual(args.edl, "edl")  # bkerler/edl's, on PATH

    def test_a_missing_client_is_refused_by_name_before_the_backup_folder_is_made(self):
        fresh = self.root / "fresh"
        args = [
            *("backup", "--identity", str(self.identity), "--backup", str(fresh), "--loader", str(self.loader)),
            *("--edl", str(self.root / "missing" / "edl-ng.exe"), "--edl-luns", "4", "0"),
            *("--execute", "--confirm-device", "ABC"),
        ]
        err = io.StringIO()
        with (
            patch.object(devicecli.shutil, "which", return_value=None),
            patch.object(devicecli, "run_dump") as dump,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(COMMANDS.main(args), 1)
        dump.assert_not_called()
        self.assertIn("the EDL client", err.getvalue())
        self.assertIn("edl-ng.exe is not there: overpressure tools fetches edl-ng", err.getvalue())
        self.assertFalse(fresh.exists())

    def test_native_backend_requires_explicit_luns_and_keeps_commands_read_only(self):
        base = [*self.args("backup"), "--edl-backend", "edl-ng", "--edl", "native tool.exe"]
        self.assertEqual(self.call(base), 1)
        self.assertEqual(self.call([*base, "--edl-luns", "0", "0"]), 1)
        args = COMMANDS.parser().parse_args([*base, "--edl-luns", "4", "0"])
        commands = devicecli.backup_commands(args)
        self.assertEqual(len(commands), 2)
        for command, lun in zip(commands, (4, 0), strict=True):
            self.assertEqual(command[:3], ["native tool.exe", "--memory", "Ufs"])
            self.assertEqual(command[5], "dump-rawprogram")
            self.assertEqual(Path(command[6]), (self.backup / f"lun{lun}").resolve())
            # Android's cache and the crash dumps are never kept (no install or restore needs them).
            self.assertEqual(command[7:], ["--lun", str(lun), "--skip", "cache,rawdump,logdump,userdata"])
        args.include_userdata = True
        self.assertEqual(devicecli.backup_commands(args)[0][-2:], ["--skip", "cache,rawdump,logdump"])
        self.assertEqual(devicecli.edl_command(args, "r", "abl", "read.bin")[5:], ["read-part", "abl", "read.bin"])
        self.assertEqual(devicecli.edl_command(args, "w", "abl", "write.bin")[5:], ["write-part", "abl", "write.bin"])

    def test_a_resumed_backup_skips_what_the_stopped_dump_read_whole(self):
        lun = self.backup / "lun4"
        lun.mkdir(parents=True)
        (lun / "rawprogram4.xml").write_text(
            '<data><program filename="abl.bin" label="abl" num_partition_sectors="1" SECTOR_SIZE_IN_BYTES="4096" '
            'physical_partition_number="4" /><program filename="xbl.bin" label="xbl" num_partition_sectors="1" '
            'SECTOR_SIZE_IN_BYTES="4096" physical_partition_number="4" /></data>'
        )
        (lun / "abl.bin").write_bytes(b"x" * 4096)
        base = [*self.args("backup"), "--edl-backend", "edl-ng", "--edl", "edl-ng", "--edl-luns", "4", "0"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(COMMANDS.main([*base, "--resume"]), 0)
        skips = [line.split("--skip ", 1)[1] for line in out.getvalue().splitlines() if "--skip" in line]
        self.assertEqual(skips, ["cache,rawdump,logdump,userdata,abl", "cache,rawdump,logdump,userdata"])

    def test_the_dump_shows_its_partitions_and_fails_on_an_error(self):
        script = "import sys; sys.stdout.write('Dumping aop: 50.0% (1 / 2 MiB)\\rDumping aop: 100.0%\\n')"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("Dumping aop: 100.0%", devicecli.run_dump([sys.executable, "-c", script]))
        self.assertEqual(out.getvalue().splitlines(), ["progress: reading aop (50%)", "progress: reading aop (100%)"])
        with self.assertRaisesRegex(process.CommandFailed, "failed"), contextlib.redirect_stderr(io.StringIO()):
            devicecli.run_dump([sys.executable, "-c", "print('ERROR: no answer')"])
        noise = "print('libusb: warning [darwin_transfer_status] transfer error: timed out'); print('Dump completed')"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("Dump completed", devicecli.run_dump([sys.executable, "-c", noise]))
        stalled = "print('libusb: error [submit_bulk_transfer] bulk transfer failed (dir = In): pipe is stalled')"
        with self.assertRaises(process.CommandFailed), contextlib.redirect_stderr(io.StringIO()):
            devicecli.run_dump([sys.executable, "-c", stalled])
        # The error keeps the output's end; the backup's edl.log takes all of it from the error.
        script = "print('first line'); print('x' * 2000); print('ERROR: QUD write to COM5 timed out')"
        with self.assertRaises(process.CommandFailed) as caught, contextlib.redirect_stderr(io.StringIO()):
            devicecli.run_dump([sys.executable, "-c", script])
        self.assertIn("first line", caught.exception.output)
        self.assertNotIn("first line", str(caught.exception))

    def test_backup_requires_recovery_files_and_does_not_overwrite(self):
        args = [*self.args("backup"), "--execute", "--confirm-device", "ABC"]
        with patch.object(devicecli, "run_dump") as run:
            self.assertEqual(self.call(args), 1)
            run.assert_not_called()
        fresh = self.root / "fresh"
        args[args.index("--backup") + 1] = str(fresh)

        def fake(command: list[str], timeout: float = 60) -> str:  # noqa: ARG001  # devicecli.run_dump's signature
            for name in ("abl.bin", "boot.bin", "devinfo.bin", "gpt_main0.bin", "rawprogram0.xml"):
                (fresh / name).write_bytes(b"test recovery data")
            return "OK"

        with patch.object(devicecli, "run_dump", side_effect=fake):
            self.assertEqual(self.call(args), 0)
        self.assertEqual(len(devicecli.verified_backup(fresh)["files"]), 5)
        incomplete = self.root / "incomplete"
        args[args.index("--backup") + 1] = str(incomplete)
        with patch.object(devicecli, "run_dump", return_value="OK"):
            self.assertEqual(self.call(args), 1)
        self.assertFalse((incomplete / "manifest.json").exists())

    def test_stage_validates_image_partition_and_readback_before_write(self):
        base = [*self.args("stage"), "--execute", "--confirm-device", "ABC"]
        with patch.object(devicecli, "run") as run:
            for flag, value in (
                ("--sha256", "0" * 64),
                ("--partition", "boot"),
                ("--partition", "abl_a"),
                ("--readback", str(self.backup / "new.bin")),
            ):
                args = base.copy()
                args[args.index(flag) + 1] = value
                self.assertEqual(self.call(args), 1, (flag, value))
            self.image.write_bytes(b"oversize" * 100)
            self.assertEqual(self.call(base), 1)
            run.assert_not_called()

    def test_tampered_backup_blocks_every_write(self):
        # The headset's own command too: it runs only once the backup is verified.
        (self.backup / "abl.bin").write_bytes(b"tampered")
        with patch.object(devicecli, "run") as run:
            for command in ("stage", "restore-abl", "seal"):
                self.assertEqual(self.call([*self.args(command), "--execute", "--confirm-device", "ABC"]), 1, command)
            run.assert_not_called()

    def test_a_write_to_another_headset_is_refused(self):
        with patch.object(devicecli, "run") as run:
            for command in ("stage", "restore-abl", "seal"):
                self.assertEqual(self.call([*self.args(command), "--execute", "--confirm-device", "OTHER"]), 1)
            run.assert_not_called()
        with patch.object(devicecli, "run") as run:
            self.assertEqual(self.call([*self.args("seal"), "--execute", "--confirm-device", "ABC"]), 0)
            run.assert_called_once_with(["sealer", "ABC"])

    def test_write_and_readback(self):
        commands = []

        def fake(command: list[str], timeout: float = 60) -> str:  # noqa: ARG001  # devicecli.run's signature
            commands.append(command)
            if command[1] == "r":
                Path(command[3]).write_bytes(self.image.read_bytes() + b"padding")
            return "OK"

        with patch.object(devicecli, "run", side_effect=fake):
            self.assertEqual(self.call([*self.args("stage"), "--execute", "--confirm-device", "ABC"]), 0)
        self.assertEqual([c[1] for c in commands], ["w", "r"])
        self.assertEqual((self.backup / "abl.bin").read_bytes(), b"original stock ABL")

    def test_bad_readback_is_failure(self):
        def fake(command: list[str], timeout: float = 60) -> str:  # noqa: ARG001  # devicecli.run's signature
            if command[1] == "r":
                Path(command[3]).write_bytes(b"bad")
            return "OK"

        with patch.object(devicecli, "run", side_effect=fake):
            self.assertEqual(self.call([*self.args("stage"), "--execute", "--confirm-device", "ABC"]), 1)

    def test_restore_uses_original(self):
        commands = []

        def fake(command: list[str], timeout: float = 60) -> str:  # noqa: ARG001  # devicecli.run's signature
            commands.append(command)
            if command[1] == "r":
                Path(command[3]).write_bytes((self.backup / "abl.bin").read_bytes())
            return "OK"

        with patch.object(devicecli, "run", side_effect=fake):
            self.assertEqual(self.call([*self.args("restore-abl"), "--execute", "--confirm-device", "ABC"]), 0)
        self.assertEqual(Path(commands[0][3]), (self.backup / "abl.bin").resolve())


class ProbeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "probed.json"

    def probe(self, commands: Example, run: Callable[..., str], *extra: str, code: int = 0) -> tuple[Any, str]:
        """Run the probe with @p run as its programs; return the device selection's mock and what it printed."""
        err = io.StringIO()
        with (
            patch.object(devicecli, "run", side_effect=run),
            patch.object(devicecli.android, "select_device", return_value="ABC") as select,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(commands.main(["probe", *extra, "--output", str(self.output)]), code)
        return select, err.getvalue()

    def test_the_probe_records_the_identity_and_the_headsets_model_properties(self):
        answers = {
            "ro.build.fingerprint": IDENTITY["fingerprint"],
            "ro.oem.state": "true",
            "ro.example.model": "Example 1",
            "ro.example.memory": "DDR4",
        }

        def run(argv: list[str], *_: object, **__: object) -> str:
            return answers.get(argv[-1], "0x1234")

        self.probe(COMMANDS, run, "--adb", "adb")
        record = json.loads(self.output.read_text())
        self.assertEqual(
            record,
            {
                "schema": 1,
                "serial": "ABC",
                "fingerprint": IDENTITY["fingerprint"],
                "oem_state": "true",
                "chip_id": 0x1234,
                "model": "Example 1",
                "memory": "DDR4",
            },
        )
        # A record is never overwritten.
        _select, said = self.probe(COMMANDS, run, "--adb", "adb", code=1)
        self.assertIn("exists", said)
        self.assertEqual(json.loads(self.output.read_text())["model"], "Example 1")

    def test_the_probe_runs_the_settings_adb_unless_one_is_named(self):
        # With platform-tools of the settings' and none on PATH, as the installer runs it.
        commands = Example(localconfig.DeviceSettings(platform_tools="/opt/fetched-tools"))
        fetched = commands.settings().tool("adb")
        seen: list[str] = []

        def run(argv: list[str], *_: object, **__: object) -> str:
            seen.append(argv[0])
            return "0x1234"

        select, _said = self.probe(commands, run)
        self.assertEqual(select.call_args.args[0], fetched)
        self.assertEqual(set(seen), {fetched})
        seen.clear()
        self.output.unlink()
        self.probe(commands, run, "--adb", "/opt/adb")
        self.assertEqual(set(seen), {"/opt/adb"})


class BootloaderTests(unittest.TestCase):
    """restart_bootloader and unlock_step, the parts of a headset's unlock every bootloader shares."""

    def restarting_headset(self, commands: list[list[str]], gone: int = 2) -> Callable[..., str]:
        """Fake fastboot for a headset that leaves USB for @p gone listings after each restart into its bootloader."""
        state = {"gone": 0}

        def fake(command: list[str], timeout: float = 60) -> str:  # noqa: ARG001  # devicecli.run's signature
            commands.append(command)
            if command[-1] == "devices":
                if state["gone"]:
                    state["gone"] -= 1
                    return ""
                return "ABC fastboot"
            if command[-2:] == ["reboot", "bootloader"]:
                state["gone"] = gone
            return "OKAY"

        return fake

    def restart(self, fake: Callable[..., str], clock: FakeClock) -> str:
        """Restart into the bootloader, then send one command; return what it printed."""
        err = io.StringIO()
        with (
            patch.object(devicecli, "run", side_effect=fake),
            patch.object(devicecli, "CLOCK", clock),
            contextlib.redirect_stderr(err),
        ):
            devicecli.restart_bootloader("fastboot", "ABC")
            devicecli.unlock_step("fastboot", "ABC", ["oem", "device-info"])
        return err.getvalue()

    def test_nothing_is_sent_after_a_restart_until_the_headset_is_back(self):
        # macOS: fastboot's reboot returns while the headset is still listed; a command sent then fails
        # writing to the leaving headset ("could not clear input pipe").
        commands: list[list[str]] = []
        self.restart(self.restarting_headset(commands, gone=3), FakeClock())
        (restart,) = [i for i, command in enumerate(commands) if command[-2:] == ["reboot", "bootloader"]]
        # Not listed three times (it left), then listed again (back), then the next command.
        self.assertEqual([command[-1] for command in commands[restart + 1 : restart + 5]], ["devices"] * 4)
        self.assertEqual(commands[restart + 5 :], [["fastboot", "-s", "ABC", "oem", "device-info"]])

    def test_a_restart_too_quick_to_be_seen_goes_on_after_its_bound(self):
        commands: list[list[str]] = []
        clock = FakeClock()
        said = self.restart(self.restarting_headset(commands, gone=0), clock)
        self.assertEqual(commands[-1][-2:], ["oem", "device-info"])
        self.assertIn("not seen leaving fastboot", said)
        # The restart waited out its bound once, and no longer.
        self.assertGreaterEqual(clock.now, devicecli.LEAVE_FASTBOOT_SECONDS)
        self.assertLess(clock.now, devicecli.LEAVE_FASTBOOT_SECONDS + 2)

    def test_a_headset_that_does_not_come_back_gets_nothing_more(self):
        commands: list[list[str]] = []
        clock = FakeClock()
        with self.assertRaisesRegex(ValueError, "did not come back to its bootloader"):
            self.restart(self.restarting_headset(commands, gone=10**6), clock)
        # Nothing after the restart but listings.
        first = next(i for i, command in enumerate(commands) if command[-2:] == ["reboot", "bootloader"])
        self.assertTrue(all(command[-1] == "devices" for command in commands[first + 1 :]))
        self.assertGreaterEqual(clock.now, devicecli.BACK_IN_FASTBOOT_SECONDS)

    def test_an_unlock_refused_as_done_already_counts_and_any_other_refusal_stops(self):
        done = "Command failed (1): FAILED (remote: '\\tDevice already : unlocked!')"
        with patch.object(devicecli, "run", side_effect=ValueError(done)), contextlib.redirect_stderr(io.StringIO()):
            for command in (["flashing", "unlock"], ["flashing", "unlock_critical"]):
                devicecli.unlock_step("fastboot", "ABC", command)
            with self.assertRaisesRegex(ValueError, "already"):
                devicecli.unlock_step("fastboot", "ABC", ["oem", "setenforce", "0"])  # only a flashing command
        with (
            patch.object(devicecli, "run", side_effect=ValueError("FAILED (remote: 'locked')")),
            self.assertRaisesRegex(ValueError, "locked"),
        ):
            devicecli.unlock_step("fastboot", "ABC", ["flashing", "unlock"])


SECTOR = 4096
SECTORS = 64  # the fake headset's one LUN


class RestoreAllTests(unittest.TestCase):
    """device restore-all: a one-LUN backup written back through a fake edl-ng that holds the LUN's bytes."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.identity = self.root / "device.json"
        self.identity.write_text(json.dumps(IDENTITY))
        self.backup = self.root / "backup"
        folder = self.backup / "lun0"
        folder.mkdir(parents=True)
        rows = [
            ("PrimaryGPT", "gpt_main0.bin", "0", 6),
            ("BackupGPT", "gpt_backup0.bin", "NUM_DISK_SECTORS-5.", 5),
            ("abl", "abl.bin", "6", 4),
            ("userdata", "userdata.bin", "10", 40),
        ]
        programs = "".join(
            f'<program filename="{name}" label="{label}" start_sector="{start}" num_partition_sectors="{n}" '
            f'SECTOR_SIZE_IN_BYTES="{SECTOR}" physical_partition_number="0" />'
            for label, name, start, n in rows
        )
        (folder / "rawprogram0.xml").write_text(f"<data>{programs}</data>")
        header = b"EFI PART" + bytes(24) + (SECTORS - 1).to_bytes(8, "little")
        files = {
            "gpt_main0.bin": bytes(SECTOR) + header.ljust(SECTOR, b"\0") + bytes(4 * SECTOR),
            "gpt_backup0.bin": b"B" * 5 * SECTOR,
            "abl.bin": b"A" * 4 * SECTOR,
        }  # userdata is never kept: it gets zeros
        for name, data in files.items():
            (folder / name).write_bytes(data)
        manifest = {
            "schema": 1,
            "identity": IDENTITY,
            "luns": [0],
            "files": {f"lun0/{name}": devicecli.digest(folder / name) for name in files},
        }
        (self.backup / "manifest.json").write_text(json.dumps(manifest))
        self.loader = self.root / "loader.elf"
        self.loader.write_bytes(b"test loader")
        self.disk = bytearray(b"\xff" * SECTORS * SECTOR)
        self.storage = f'"total_blocks": {SECTORS}\nUFS Current LUN Number: = 0x0'
        self.serial = "Serial Number: EDL1"
        self.commands: list[list[str]] = []

    def edl(self, argv: list[str], _timeout: float = 60) -> str:
        self.commands.append(argv)
        if "printgpt" in argv:
            return f"{self.serial}\n{self.storage}"
        at = argv.index("write-sector") if "write-sector" in argv else argv.index("read-sector")
        start = int(argv[at + 1]) * SECTOR
        if argv[at] == "write-sector":
            data = Path(argv[at + 2]).read_bytes()
            self.disk[start : start + len(data)] = data
        else:
            Path(argv[at + 3]).write_bytes(bytes(self.disk[start : start + int(argv[at + 2]) * SECTOR]))
        return "OK"

    def call(self, *extra: str) -> tuple[int, str]:
        self.enterContext(patch.object(devicecli.shutil, "which", return_value="edl-ng"))
        args = [
            "restore-all",
            *("--identity", str(self.identity), "--backup", str(self.backup), "--loader", str(self.loader)),
            *("--edl-backend", "edl-ng", "--edl", "edl-ng", "--work", str(self.root / "work")),
            *extra,
        ]
        out = io.StringIO()
        with (
            patch.object(devicecli, "run", side_effect=self.edl),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            code = COMMANDS.main(args)
        return code, out.getvalue()

    def execute(self, *extra: str) -> tuple[int, str]:
        return self.call("--execute", "--confirm-device", "ABC", "--edl-serial", "EDL1", *extra)

    def test_the_preview_lists_every_write_and_contacts_nothing(self):
        code, out = self.call()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands, [])
        self.assertEqual(out.count("write-sector"), 4)
        self.assertIn(f"write-sector {SECTORS - 5} ", out)  # the backup GPT at the LUN's end
        self.assertIn("4 writes", out)

    def test_every_partition_goes_back_and_userdata_gets_zeros_at_its_start(self):
        code, out = self.execute()
        self.assertEqual(code, 0, out)
        disk = bytes(self.disk)
        self.assertEqual(disk[6 * SECTOR : 10 * SECTOR], b"A" * 4 * SECTOR)
        self.assertEqual(disk[(SECTORS - 5) * SECTOR :], b"B" * 5 * SECTOR)
        self.assertEqual(disk[10 * SECTOR : 50 * SECTOR], bytes(40 * SECTOR))
        self.assertEqual(disk[50 * SECTOR : (SECTORS - 5) * SECTOR], b"\xff" * 9 * SECTOR)  # outside any write
        words = [next(w for w in c if w in ("printgpt", "write-sector", "read-sector")) for c in self.commands]
        self.assertEqual(words, ["printgpt", *["write-sector", "read-sector"] * 4])  # each write read back

    def test_nothing_is_written_to_another_headset_a_stale_session_or_other_luns(self):
        for serial, storage, message in (
            ("Serial Number: EDL2", self.storage, "not the configured headset"),
            ("Detected device mode: Firehose", self.storage, "earlier session"),
            (self.serial, f'"total_blocks": {SECTORS * 2}\nUFS Current LUN Number: = 0x0', "128 sectors"),
            (self.serial, '"total_blocks": 8\nUFS Current LUN Number: = 0x1', "LUNs"),
        ):
            self.serial, self.storage, self.commands = serial, storage, []
            code, out = self.execute()
            self.assertEqual(code, 1, message)
            self.assertIn(message, out)
            self.assertEqual([c for c in self.commands if "write-sector" in c], [])

    def test_execution_needs_the_serial_edl_ng_and_a_work_folder_outside_the_backup(self):
        for extra, message in (
            (("--execute", "--confirm-device", "ABC"), "--edl-serial"),
            (("--execute", "--confirm-device", "XYZ", "--edl-serial", "EDL1"), "--confirm-device"),
        ):
            code, out = self.call(*extra)
            self.assertEqual(code, 1, message)
            self.assertIn(message, out)
        code, out = self.execute("--work", str(self.backup / "work"))
        self.assertEqual(code, 1)
        self.assertIn("outside the backup", out)
        code, out = self.execute("--edl-backend", "bkerler")
        self.assertEqual(code, 1)
        self.assertIn("edl-ng", out)
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()

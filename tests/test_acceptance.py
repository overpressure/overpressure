# SPDX-License-Identifier: Unlicense
"""overpressure's acceptance runner's scaffolding (overpressure.acceptance), against a fake headset.

The fake headset answers adb, fastboot, SSH and HTTP as a headset's stock system, its bootloader and its stage 1
would; a test runner gives it generic words in place of a headset's own.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import patch

from overpressure import acceptance, backup, bootimg, cpio, evidence, qualcomm

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The fake headset's serial, SoC ID and its stock system's fingerprint.
SERIAL = "TESTSERIAL"
CHIP_ID = 1234567
FINGERPRINT = "Maker/testset/MODEL1:10/1.0/test:user/dev-keys"


def report(run_id: str) -> bytes:
    """Build the headset's report archive for this run."""
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content in (("summary.txt", b"kernel"), ("system.txt", run_id.encode()), ("dmesg.txt", b"boot")):
            entry = tarfile.TarInfo("report/" + name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return output.getvalue()


class TestRunner(acceptance.AcceptanceRunner):
    """A headset's runner with generic words and a bootloader that wants a per-session authorization."""

    FINGERPRINT = r"Maker/testset/\S+"
    STOCK = "the maker's system"
    NAME = "a test headset"
    PREFIX = "testset"
    STATUS_MARKER = b"Testset Linux"
    REBOOT = "testset-reboot"
    #: A headset's checks of the installed system set it; assertions() then holds storage to that system's policy.
    installed = False

    def authorization(self, chip_id: int) -> list[str]:
        """Return a token derived from the SoC ID, as a bootloader's unlock might want."""
        return ["oem", f"token-{chip_id}", "unlock"]


class AcceptanceTests(unittest.TestCase):
    def test_stage_1_proves_this_run_on_this_headset(self):
        serial = "0x1234abcd"
        chip = qualcomm.chip_id(serial)
        self.assertTrue(acceptance.proven(f"run-1\n{serial}", "run-1", chip))
        self.assertFalse(acceptance.proven(f"run-2\n{serial}", "run-1", chip))
        self.assertFalse(acceptance.proven("run-1", "run-1", chip))

    def test_the_preflight_is_overpressures_with_the_headsets_hook(self):
        script = acceptance.AcceptanceRunner.PREFLIGHT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('. "$D/hook.sh"', script)  # the headset's own checks and facts
        for hook in ("headset_checks", "headset_facts"):
            self.assertIn(hook, script)
        self.assertIn('echo "PREFLIGHT: $pass passed, $fail failed"', script)  # what validate_preflight reads
        self.assertIsNone(acceptance.AcceptanceRunner.PREFLIGHT_HOOK)

    def test_a_preflight_passes_only_with_one_summary_of_passed_checks(self):
        acceptance.validate_preflight("ok test\nPREFLIGHT: 12 passed, 0 failed\n")
        for output in (
            "PREFLIGHT: 12 passed, 1 failed\n",
            "nothing\n",
            "",
            "PREFLIGHT: 0 passed, 0 failed\n",
            "PREFLIGHT: 12 passed, 0 failed\nPREFLIGHT: 12 passed, 0 failed\n",
        ):
            with self.assertRaises(ValueError):
                acceptance.validate_preflight(output)

    def test_reports_must_identify_this_boot(self):
        acceptance.validate_report(report("current"), "current")
        with self.assertRaises(ValueError):
            acceptance.validate_report(report("old"), "current")
        with self.assertRaises(tarfile.TarError):
            acceptance.validate_report(b"not a report", "current")

    def test_a_writable_system_counts_read_only_only_as_the_root_in_super(self):
        mounts = "/dev/root / ext4 rw,noatime 0 0\n/dev/sda20 /data ext4 rw 0 0"
        storage = "BLOCK sda7 0\nBLOCK sda20 0"
        view, blocks = acceptance.system_counted_read_only(mounts, storage, "/dev/sda7")
        self.assertIn("/dev/root / ext4 ro,noatime", view)
        self.assertIn("/dev/sda20 /data ext4 rw", view)
        self.assertEqual(blocks.splitlines(), ["BLOCK sda7 1", "BLOCK sda20 0"])

    def test_a_headset_without_a_bootloader_authorization_sends_none(self):
        self.assertEqual(
            acceptance.AcceptanceRunner.authorization(
                acceptance.AcceptanceRunner.__new__(acceptance.AcceptanceRunner), 1
            ),
            [],
        )


class UserspaceStateTests(unittest.TestCase):
    def test_an_image_that_links_the_stock_system_s_files_gets_the_gpu_imu_and_session_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "testset-userspace.tar.zst"
            archive.write_bytes(b"archive")
            sha = hashlib.sha256(b"archive").hexdigest()
            manifest = archive.with_name("testset-userspace.manifest.json")
            for extra, expected in (({"stock_links": {"usr/lib/firmware/gpu.fw": "/var"}}, True), ({}, False)):
                manifest.write_text(json.dumps({"archive": {"sha256": sha}, "packages": {}, **extra}))
                state = acceptance.userspace_state(archive, "testset")
                self.assertEqual((state["gpu_firmware"], state["sensor_data"]), (expected, expected))
            # The archive goes once the system image is built; its manifest tells what the headset runs.
            archive.unlink()
            self.assertEqual(acceptance.userspace_state(archive, "testset")["sha256"], sha)
            self.assertEqual(acceptance.manifest_archive_sha256(archive, "testset"), sha)


class FakeClock:
    """Virtual time for the runner: waits and deadlines pass without real sleeping."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


class InstalledSystemTests(unittest.TestCase):
    """The installed system's storage, as a headset's checks of it run assertions()."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        args = argparse.Namespace(command="dev-check", out=Path(temp.name) / "check", serial=SERIAL, host="h")
        self.runner = TestRunner(args)
        self.runner.installed = True
        self.runner.result["build_info"] = {"kernel": "Linux version 7.2.0-test test"}
        self.scenario = ""

    def fake_ssh(self, command: str, _timeout: float = 30) -> str:
        answers = {"uname -m": "aarch64", "uname -r": "7.2.0-test", "id -u": "0"}
        if command in answers:
            return answers[command]
        if "SHELL-" in command:
            return "SHELL-42"
        if command.startswith("[ -e /.overpressure-writable ]"):
            return {"writable": "/dev/sda7", "writable-elsewhere": "/dev/sda7", "writable-other-root": "other"}.get(
                self.scenario, ""
            )
        if command.startswith("for d in /sys/class/block"):
            system = "0" if self.scenario in ("storage", "writable", "writable-elsewhere") else "1"
            other = "0" if self.scenario == "writable-elsewhere" else "1"
            return f"BLOCK sda 0\nBLOCK sda7 {system}\nBLOCK sda16 0\nBLOCK sda9 {other}"
        if command == "cat /proc/mounts":
            root = "rw" if self.scenario in ("writable", "writable-elsewhere") else "ro"
            return f"/dev/root / ext4 {root},noatime 0 0\n/dev/sda16 /data ext4 rw,noatime 0 0"
        raise AssertionError(command)

    def check(self) -> None:
        with patch.object(self.runner, "ssh", side_effect=self.fake_ssh):
            self.runner.assertions("-userspace")

    def test_the_read_only_system_passes_with_its_evidence(self):
        self.check()
        self.assertTrue((self.runner.folder / "storage-userspace.txt").exists())
        self.assertTrue((self.runner.folder / "mounts-userspace.txt").exists())

    def test_the_system_made_writable_passes(self):
        # steamos-readonly disable: super and the root writable until enable or the next upgrade.
        self.scenario = "writable"
        self.check()

    def test_a_writable_root_that_is_not_super_fails(self):
        self.scenario = "writable-other-root"
        with self.assertRaisesRegex(ValueError, "not the system image in super"):
            self.check()

    def test_with_the_system_writable_every_other_partition_stays_read_only(self):
        self.scenario = "writable-elsewhere"
        with self.assertRaisesRegex(ValueError, "writable disk or partition"):
            self.check()

    def test_a_writable_partition_fails(self):
        self.scenario = "storage"
        with self.assertRaisesRegex(ValueError, "writable disk or partition"):
            self.check()


class FlashRunTests(unittest.TestCase):
    """flash-run end to end: the stock system, its bootloader and stage 1 faked, every command recorded."""

    INFO: ClassVar[dict] = {"kernel": "Linux version 4.19.81 test", "stock": "test"}

    @classmethod
    def setUpClass(cls) -> None:
        # One source image for every test: Windows' real-time scan of a freshly written
        # boot image costs about a quarter of a second on its first read.
        cls.shared = tempfile.TemporaryDirectory()
        cls.image = Path(cls.shared.name) / "stage1.img"
        tree = cpio.Tree()
        tree.add_file("etc/overpressure/build-info", json.dumps(cls.INFO).encode())
        tree.add_file("init", b"#!/bin/sh\n", 0o755)
        tree.add_file("usr/libexec/overpressure/recovery-watch", b"#!/bin/sh\n", 0o755)
        tree.add_file("etc/inittab", b"::respawn:/usr/libexec/overpressure/svc recovery-watch\n")
        tree.mkdir("root", 0o700)
        cls.image.write_bytes(bootimg.BootImage(2, 4096, b"kernel", gzip.compress(tree.to_cpio()), dtb=b"dtb").pack())

    @classmethod
    def tearDownClass(cls) -> None:
        cls.shared.cleanup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.clock = FakeClock()
        clock = patch.object(evidence, "time", self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.args = argparse.Namespace(
            command="flash-run",
            serial=SERIAL,
            fastboot_serial=None,
            adb="adb",
            fastboot="fastboot",
            ssh="ssh",
            ssh_keygen="ssh-keygen",
            image=self.image,
            out=self.root / "flash-results",
            host="172.16.42.1",
            boot_timeout=1,
            report_timeout=1,
            recovery_timeout=3,
            backup=self.root / "backup",
            confirm_device=SERIAL,
        )
        self.calls: list[list[str]] = []
        self.stock = True
        self.scenario = ""
        self.restored = False
        # The verified backup that flash-run restores the stock boot image from.
        self.args.backup.mkdir()
        stock = bootimg.parse(self.image.read_bytes())
        stock.ramdisk = b"original stock ramdisk"
        (self.args.backup / "boot.bin").write_bytes(stock.pack().ljust(65536, b"\0"))
        self.backup_manifest: dict[str, Any] = {
            "schema": 1,
            "identity": {
                "schema": 1,
                "serial": SERIAL,
                "fingerprint": FINGERPRINT,
                "oem_state": "true",
                "chip_id": CHIP_ID,
            },
            "files": {"boot.bin": backup.digest(self.args.backup / "boot.bin")},
        }
        self.save_backup_manifest()
        self.runner = TestRunner(self.args)

    def save_backup_manifest(self) -> None:
        (self.args.backup / "manifest.json").write_text(json.dumps(self.backup_manifest))

    def fake_adb(self, argv: list[str]) -> str:
        if "getprop ro.build.fingerprint" in argv[-1]:
            if not self.stock or (self.scenario == "recovery" and self.runner.moved):
                msg = "the stock system did not return"
                raise ValueError(msg)
            return f"{FINGERPRINT}\ntrue\n{CHIP_ID}\n1"
        if "preflight.sh" in argv[-1] and "OP_PREFLIGHT_DIR=" in argv[-1] and "OP_REBOOT=testset-reboot" in argv[-1]:
            return (
                "PREFLIGHT: 20 passed, 1 failed" if self.scenario == "preflight" else "PREFLIGHT: 21 passed, 0 failed"
            )
        if argv[-2:] == ["reboot", "bootloader"]:
            self.stock = False
        return ""

    def fake_fastboot(self, argv: list[str]) -> str:
        if argv[-1] == "devices":
            return f"{SERIAL} fastboot"
        if argv[-1] == "device-info":
            return "Device unlocked: false" if self.scenario == "locked" else "Device unlocked: true"
        if argv[-2:] == ["getvar", "all"]:
            output = "(bootloader) partition-size:boot: " + ("0x20000" if self.scenario == "size" else "0x10000")
            if self.scenario == "slotted":
                output += "\n(bootloader) partition-size:boot_a: 0x10000\n(bootloader) partition-size:boot_b: 0x10000"
            return output
        if argv[3:5] == ["flash", "boot"]:
            self.fake_boot_write(restoring=Path(argv[-1]).name == "stock-boot.img")
        if argv[-1] == "reboot":
            self.stock = self.restored if self.runner.flash_mode and self.runner.boot_attempted else True
        return "OKAY"

    def fake_boot_write(self, *, restoring: bool) -> None:
        # Journalled first: whatever the write does, the result already says how to undo it.
        journal = json.loads((self.runner.folder / "result.json").read_text())
        self.assertTrue(journal["boot_restore_required"])
        self.assertTrue(journal["manual_restore_commands"])
        if self.scenario == "interrupted-write" and not restoring:
            raise KeyboardInterrupt
        if (self.scenario == "restore-write" and restoring) or (self.scenario == "flash-write" and not restoring):
            msg = "flash failed after partial write"
            raise ValueError(msg)
        if restoring:
            self.restored = True
        elif self.scenario == "restore-tamper":
            Path(self.runner.result["stock_boot"]["path"]).write_bytes(b"changed")

    def fake_ssh(self, command: str) -> str:  # noqa: PLR0911  # one answer per command stage 1 answers
        answers = {
            "cat /etc/overpressure/build-info": json.dumps({} if self.scenario == "build" else self.INFO),
            "uname -m": "aarch64",
            "uname -r": "4.19.81",
            "id -u": "0",
            "cat /proc/mounts": "rootfs / rootfs rw 0 0",
        }
        if command in answers:
            return answers[command]
        if "test-run" in command:
            return ("wrong-run" if self.scenario == "identity" else self.runner.run_id) + f"\n{CHIP_ID}"
        if "SHELL-" in command:
            return "SHELL-42"
        if command.startswith("for d in /sys/class/block"):
            return "BLOCK sda 1\nBLOCK sda1 " + ("0" if self.scenario == "storage" else "1")
        if command.startswith("head -c "):
            return ("bad" if self.scenario == "readback" else self.runner.result["boot_sha256"]) + "  -"
        if command.startswith("test -s"):
            return "READY"
        if "testset-reboot" in command:
            self.stock = "bootloader" not in command
        return "boot log"

    def fake_command(self, command_line: Sequence[object], timeout: float = 30) -> str:  # noqa: ARG002  # command's

        argv = list(map(str, command_line))
        self.calls.append(argv)
        if argv[0] == "ncm-python":
            if argv[-1] == "--check":
                if self.scenario == "ncm-dependencies":
                    msg = "NCM dependencies missing"
                    raise ValueError(msg)
                return json.dumps({"status": "ready"})
            if self.scenario == "ncm-device":
                msg = "NCM gadget did not appear"
                raise ValueError(msg)
            return json.dumps({"status": "initialized", "serial": self.args.fastboot_serial or self.args.serial})
        if argv[0] == "ssh-keygen":
            (self.runner.folder / "id_ed25519").write_text("private")
            (self.runner.folder / "id_ed25519.pub").write_text("ssh-ed25519 AAAATEST")
            return ""
        fakes = {"adb": self.fake_adb, "fastboot": self.fake_fastboot, "ssh": lambda a: self.fake_ssh(a[-1])}
        if argv[0] in fakes:
            return fakes[argv[0]](argv)
        raise AssertionError(argv)

    def fake_http(self, endpoint: str, _timeout: float = 15) -> bytes:
        if self.scenario == "http":
            msg = "HTTP unavailable"
            raise OSError(msg)
        if endpoint == "cgi-bin/status":
            return b"Testset Linux"
        if endpoint == "cgi-bin/log?boot":
            return self.runner.run_id.encode()
        return report(self.runner.run_id)

    def execute(self) -> int:
        with (
            patch.object(self.runner, "command", side_effect=self.fake_command),
            patch.object(self.runner, "http", side_effect=self.fake_http),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return self.runner.execute()

    def test_success_preserves_image_and_collects_verified_recovery(self):
        before = self.image.read_bytes()
        self.assertEqual(self.execute(), 0)
        self.assertEqual(self.image.read_bytes(), before)
        result = json.loads((self.runner.folder / "result.json").read_text())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["recovery"], "verified")
        self.assertEqual(result["identity"]["chip_id"], CHIP_ID)

        self.assertNotEqual(result["boot_sha256"], result["source_sha256"])
        self.assertFalse((self.runner.folder / "id_ed25519").exists())
        self.assertTrue((self.runner.folder / "report.tar.gz").exists())
        image = bootimg.parse((self.runner.folder / "test-boot.img").read_bytes())
        tree = dict(cpio.read_cpio(gzip.decompress(image.ramdisk)))
        self.assertEqual(tree["etc/overpressure/test-connect-timeout"].data, b"31\n")
        self.assertEqual(tree["etc/overpressure/test-timeout"].data, b"302\n")
        self.assertTrue(any(cmd[-1] == "touch /run/overpressure/test-authenticated" for cmd in self.calls))
        for cmd in self.calls:
            if cmd[0] in ("adb", "fastboot") and cmd[-1] != "devices":
                self.assertEqual(cmd[1:3], ["-s", SERIAL])

    def test_preflight_failure_never_reboots(self):
        self.scenario = "preflight"
        self.assertEqual(self.execute(), 1)
        self.assertFalse(any("reboot" in command for command in self.calls))
        self.assertEqual(self.runner.result["recovery"], "not_needed")

    def test_ncm_dependencies_are_checked_before_reboot(self):
        self.args.windows_ncm_python = "ncm-python"
        self.scenario = "ncm-dependencies"
        self.assertEqual(self.execute(), 1)
        self.assertFalse(self.runner.moved)
        self.assertFalse(any(cmd[0] in ("adb", "fastboot") for cmd in self.calls))

    def test_ncm_initialization_runs_once_before_ssh(self):
        self.args.windows_ncm_python = "ncm-python"
        self.args.boot_timeout = 3
        self.assertEqual(self.execute(), 0)
        requests = [n for n, cmd in enumerate(self.calls) if cmd[0] == "ncm-python" and "--serial" in cmd]
        self.assertEqual(len(requests), 1)
        first_ssh = next(n for n, cmd in enumerate(self.calls) if cmd[0] == "ssh")
        self.assertLess(requests[0], first_ssh)
        self.assertEqual(self.runner.result["windows_ncm"]["status"], "initialized")
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_ncm_failure_still_restores_stock_boot(self):
        self.args.windows_ncm_python = "ncm-python"
        self.scenario = "ncm-device"
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.runner.result["recovery"], "verified")
        self.assertFalse(self.runner.result["boot_restore_required"])

    def test_lock_failure_returns_to_stock(self):
        self.scenario = "locked"
        self.assertEqual(self.execute(), 1)
        self.assertFalse(self.runner.boot_attempted)
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_writable_partition_fails_and_recovers(self):
        self.scenario = "storage"
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.runner.result["recovery"], "verified")
        self.assertTrue(any("testset-reboot" in command[-1] for command in self.calls if command[0] != "adb"))

    def test_build_mismatch_fails(self):
        self.scenario = "build"
        self.assertEqual(self.execute(), 1)
        self.assertIn("metadata", self.runner.result["error"])

    def test_http_failure_still_collects_recovery_log(self):
        self.scenario = "http"
        self.assertEqual(self.execute(), 1)
        self.assertTrue((self.runner.folder / "recovery-boot.log").exists())
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_wrong_ssh_target_is_never_rebooted(self):
        self.scenario = "identity"
        self.assertEqual(self.execute(), 1)
        self.assertFalse(any("testset-reboot" in command[-1] for command in self.calls if command[0] != "adb"))
        self.assertFalse(any("test-authenticated" in command[-1] for command in self.calls))

    def test_recovery_failure_is_not_a_pass(self):
        self.scenario = "recovery"
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.runner.result["recovery"], "failed")

    def test_explicit_flash_run_restores_original_boot_and_verifies_the_stock_system(self):
        self.assertEqual(self.execute(), 0)
        flashes = [cmd for cmd in self.calls if cmd[0] == "fastboot" and cmd[3:5] == ["flash", "boot"]]
        self.assertEqual([Path(cmd[-1]).name for cmd in flashes], ["test-boot.img", "stock-boot.img"])
        self.assertEqual(self.runner.result["boot_restore"], "android_boot_verified")
        self.assertFalse(self.runner.result["boot_restore_required"])
        self.assertEqual(
            (self.runner.folder / "stock-boot.img").read_bytes(), (self.args.backup / "boot.bin").read_bytes()
        )
        self.assertTrue((self.runner.folder / "boot-readback.txt").exists())
        self.assertTrue(any("testset-reboot bootloader" in cmd[-1] for cmd in self.calls))
        self.assertFalse(any("flashing" in cmd or "erase" in cmd for cmd in self.calls))

    def test_the_bootloader_s_authorization_precedes_every_boot_write(self):
        self.assertEqual(self.execute(), 0)
        fastboot = [cmd[3:] for cmd in self.calls if cmd[0] == "fastboot" and cmd[-1] != "devices"]
        authorization = ["oem", f"token-{CHIP_ID}", "unlock"]
        writes = [n for n, words in enumerate(fastboot) if words[:2] == ["flash", "boot"]]
        self.assertEqual(len(writes), 2)
        for write in writes:
            self.assertEqual(fastboot[write - 1], authorization)
        # The commands that flash stock boot back by hand send it first too.
        manual = self.runner.result["manual_restore_commands"]
        self.assertEqual(manual[0][3:], authorization)
        self.assertEqual(manual[1][3:5], ["flash", "boot"])

    def test_partial_boot_write_still_restores_stock(self):
        self.scenario = "flash-write"
        self.assertEqual(self.execute(), 1)
        self.assertTrue(self.restored)
        self.assertEqual(self.runner.result["recovery"], "verified")
        self.assertFalse(self.runner.result["boot_restore_required"])

    def test_interrupted_boot_write_still_restores_stock(self):
        self.scenario = "interrupted-write"
        self.assertEqual(self.execute(), 1)
        self.assertTrue(self.restored)
        self.assertEqual(self.runner.result["recovery"], "verified")
        self.assertFalse(self.runner.result["boot_restore_required"])
        self.assertFalse(any(check["status"] == "running" for check in self.runner.result["checks"]))

    def test_failed_stock_write_preserves_recovery_requirement(self):
        self.scenario = "restore-write"
        self.assertEqual(self.execute(), 1)
        self.assertTrue(self.runner.result["boot_restore_required"])
        self.assertEqual(self.runner.result["recovery"], "failed")
        # Only the initial stage-1 boot may reboot; a failed restoration stays in fastboot.
        self.assertEqual(sum(cmd[0] == "fastboot" and cmd[-1] == "reboot" for cmd in self.calls), 1)
        self.assertTrue(self.runner.result["manual_restore_commands"])

    def test_changed_pinned_restore_image_is_never_flashed(self):
        self.scenario = "restore-tamper"
        self.assertEqual(self.execute(), 1)
        self.assertTrue(self.runner.result["boot_restore_required"])
        self.assertIn("changed", self.runner.result["recovery_error"])
        self.assertFalse(self.restored)

    def test_readback_mismatch_fails_and_restores(self):
        self.scenario = "readback"
        self.assertEqual(self.execute(), 1)
        self.assertIn("readback", self.runner.result["error"])
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_wrong_backup_identity_never_reboots(self):
        self.backup_manifest["identity"]["chip_id"] += 1
        self.save_backup_manifest()
        self.assertEqual(self.execute(), 1)
        self.assertIn("identity", self.runner.result["error"])
        self.assertFalse(self.runner.moved)

    def test_backup_tampering_never_reboots(self):
        (self.args.backup / "boot.bin").write_bytes(b"changed")
        self.assertEqual(self.execute(), 1)
        self.assertIn("integrity", self.runner.result["error"])
        self.assertFalse(self.runner.moved)

    def test_different_stock_kernel_never_reboots(self):
        stock = bootimg.parse((self.args.backup / "boot.bin").read_bytes())
        stock.kernel = b"different kernel"
        (self.args.backup / "boot.bin").write_bytes(stock.pack().ljust(65536, b"\0"))
        self.backup_manifest["files"]["boot.bin"] = backup.digest(self.args.backup / "boot.bin")
        self.save_backup_manifest()
        self.assertEqual(self.execute(), 1)
        self.assertIn("kernel", self.runner.result["error"])
        self.assertFalse(self.runner.moved)

    def test_live_partition_size_mismatch_never_flashes(self):
        self.scenario = "size"
        self.assertEqual(self.execute(), 1)
        self.assertIn("size", self.runner.result["error"])
        self.assertFalse(any("flash" in cmd for cmd in self.calls))
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_slotted_partition_never_flashes(self):
        self.scenario = "slotted"
        self.assertEqual(self.execute(), 1)
        self.assertIn("non-slotted", self.runner.result["error"])
        self.assertFalse(any("flash" in cmd for cmd in self.calls))
        self.assertEqual(self.runner.result["recovery"], "verified")

    def test_flash_confirmation_mismatch_never_reboots(self):
        self.args.confirm_device = "WRONG"
        self.assertEqual(self.execute(), 1)
        self.assertIn("confirm-device", self.runner.result["error"])
        self.assertFalse(self.runner.moved)


if __name__ == "__main__":
    unittest.main()

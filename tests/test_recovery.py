# SPDX-License-Identifier: Unlicense
"""overpressure's side of a headset's own systems (overpressure.recovery), on a fake headset."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import IO, TYPE_CHECKING
from unittest import mock

from overpressure import CODE, localconfig, prefetch, progress, recovery, update, usbaccess

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    Answer = str | Callable[[], str]

PROFILE = recovery.Profile(
    stock="Maker OS",
    image_prefix="fake",
    headset_dir="devices/fake",
    build_tree=("pyproject.toml", "overpressure/build", "devices/fake/scripts"),
    installer="fake-install",
    reboot="fake-reboot",
    wipe_parts=("userdata", "metadata", "cache"),
)
#: The SoC serial the fake headset's installed system shows, and how overpressure's recovery proves itself.
SOC = "SOC1"
PROOF = "cat /etc/fake-proof"
PROVEN = {PROOF: f"dev-loop {SOC}"}
#: Its bootloader on USB (generic IDs), and its stock system's files as prepare_stock makes them.
FASTBOOT = usbaccess.UsbMode("fastboot mode", "f00d", "0002")
STOCK_ARCHIVE = b"stock archive"
STOCK_SHA = "5" * 64


def sha(data: bytes) -> str:
    """Return @p data's SHA-256, as the installer confirms a write."""
    return hashlib.sha256(data).hexdigest()


def drain(stdin: int | IO[bytes] | None) -> None:
    """Read a fake child's stdin to its end, as the real one would: a writer feeding it waits for it to read."""
    if isinstance(stdin, int):
        while os.read(stdin, 1 << 20):
            pass
    elif stdin is not None:
        stdin.read()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Fake(recovery.QualcommRecovery[localconfig.DeviceSettings]):
    """A headset as a headset's class makes one (its adb and EDL steps and the recovery client).

    Its commands answer from a table (the longest part of the command that matches; a callable answers when called),
    else from its state: the devices fastboot and adb list.
    """

    profile = PROFILE
    usb_modes = (FASTBOOT,)
    fastboot_mode = FASTBOOT
    STOCK = PROFILE.stock

    def __init__(self, work: Path, table: Mapping[str, Answer]) -> None:
        self.work = work
        self.folder = work
        self.out = work.parent / "out"
        self.s = localconfig.DeviceSettings(
            adb_serial="ADB1",
            fastboot_serial="FB1",
            backup=str(work.parent / "backup"),
            identity=str(work.parent / "device.json"),
        )
        self.clock = Clock()
        self.table: dict[str, Answer] = dict(table)
        self.commands: list[str] = []
        self.left_stock = False
        self.packages: Path | None = None  # what the build took (build_on_headset)
        self.flavour = ""  # the flavour the build took (build_on_headset)
        self.fastboot_rows: list[str] = []  # what fastboot devices lists
        self.adb_rows: list[str] = []  # what adb devices lists
        self.edl_devices = 0  # EDL devices on USB
        self.edl_count = lambda: self.edl_devices
        self.usb_reader = lambda: True
        self.stale_reader = None
        self.sizes = {"userdata": 4096, "metadata": 1024, "cache": 2048, "boot": 8192, "super": 1 << 20}
        self.stock_error: Exception | None = None  # prepare_stock: a backup whose files cannot be read
        self.refusal = ""  # check_before_install: what the running recovery shows is refused

    def run(
        self,
        argv: Sequence[object],
        timeout: float = 60,  # noqa: ARG002  # the fake answers by command
        *,
        stdin: int | IO[bytes] | None = None,
        check: bool = True,  # noqa: ARG002  # process.run's keyword
        log: Path | None = None,  # noqa: ARG002  # process.run's keyword
    ) -> str:
        drain(stdin)
        text = " ".join([Path(str(argv[0])).stem, *(str(a) for a in argv[1:])])
        self.commands.append(text)
        found = [k for k in self.table if k in text]
        if found:
            answer = self.table[max(found, key=len)]
            return answer if isinstance(answer, str) else answer()
        if text.endswith("fastboot devices"):
            return "".join(f"{s}\tfastboot\n" for s in self.fastboot_rows)
        if text.endswith("adb devices"):
            return "List of devices attached\n" + "".join(f"{s}\tdevice\n" for s in self.adb_rows)
        return ""

    def authenticate(self) -> None:
        if self.ssh(PROOF, 10).split() != [self.profile.run_id, SOC]:
            msg = "the SSH endpoint is not overpressure's recovery on this headset"
            raise RuntimeError(msg)

    def same_headset(self, serial: str) -> bool:
        return serial == SOC

    def partition_size(self, name: str) -> int:
        return self.sizes[name]

    def prepare_stock(self) -> str:
        if self.stock_error is not None:
            raise self.stock_error
        (self.work / "stock-files.tar.gz").write_bytes(STOCK_ARCHIVE)
        return STOCK_SHA

    def check_before_install(self) -> None:
        self.commands.append("check before install")
        if self.refusal:
            raise ValueError(self.refusal)

    def authorize_fastboot(self) -> None:
        self.commands.append("authorize")

    def build_epoch(self) -> int:
        return 1700000000

    def build_commit(self) -> str:
        return "abc123"

    def headset_folder(self) -> Path:
        return self.work.parent / "fake-headset"

    def prefetch_cache(self) -> Path:
        return self.work.parent / "cache"

    def before_leaving_stock(self) -> None:
        self.left_stock = True


def silent() -> str:
    """Answer as ssh to a headset that does not answer: it runs out of time."""
    msg = "ssh"
    raise subprocess.TimeoutExpired(msg, 10)


class HeadsetFixture(unittest.TestCase):
    """The fake headset, its backup (stock boot) and its work folder."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "work").mkdir()
        self.boot = b"stock boot partition"
        self.backup(boot=self.boot)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def backup(self, **images: bytes) -> Path:
        """Add @p images to the fake headset's backup (lun0/NAME.bin), with their manifest entries."""
        folder = self.root / "backup"
        (folder / "lun0").mkdir(parents=True, exist_ok=True)
        manifest = folder / "manifest.json"
        files = json.loads(manifest.read_text())["files"] if manifest.exists() else {}
        for name, data in images.items():
            (folder / f"lun0/{name}.bin").write_bytes(data)
            files[f"lun0/{name}.bin"] = {"size": len(data), "sha256": sha(data)}
        manifest.write_text(json.dumps({"schema": 1, "files": files}))
        return folder

    def fake(self, answers: Mapping[str, Answer] | None = None) -> Fake:
        return Fake(self.root / "work", answers or {})


class RecoveryTests(HeadsetFixture):
    def test_the_owners_private_key_is_offered_after_this_computers(self):
        fake = self.fake()
        self.assertEqual(fake.ssh_keys(), [fake.work / "id_ed25519"])
        own = self.root / "own_key"
        fake.s = dataclasses.replace(fake.s, ssh_private_key=str(own))
        self.assertEqual(fake.ssh_keys(), [fake.work / "id_ed25519"])  # a file that is not there is left out
        own.write_text("private", encoding="utf-8")
        self.assertEqual(fake.ssh_keys(), [fake.work / "id_ed25519", own])
        argv = fake.ssh_argv("true")
        self.assertEqual([argv[i + 1] for i, word in enumerate(argv) if word == "-i"], [fake.work / "id_ed25519", own])

    def test_only_a_system_that_lets_this_computer_in_with_none_of_its_keys_refuses_it(self):
        # overpressure's recovery takes any computer on the cable (its empty root password, without a key); the
        # installed system only the keys its install enrolled, the owner's own among them. One login decides.
        fake = self.fake()
        own = self.root / "own_key"
        own.write_text("private", encoding="utf-8")
        fake.s = dataclasses.replace(fake.s, ssh_private_key=str(own))
        answers = {
            "nothing": ("root@192.0.2.1: Permission denied (publickey).", True),
            "a key, or the recovery without one": (recovery.REACHED, False),
        }
        with mock.patch.object(recovery.socket, "create_connection"):
            for taken, (answer, refused) in answers.items():
                fake.table[f"echo {recovery.REACHED}"] = answer
                self.assertEqual(fake.refuses_this_computer(), refused, taken)
            self.assertEqual(fake.commands[-1].count("-i"), 2)  # this computer's key and the owner's offered
        # Nothing of ours answers there (fastboot, EDL, the stock system): no refusal, and no login.
        logins = len(fake.commands)
        with mock.patch.object(recovery.socket, "create_connection", side_effect=OSError("refused")):
            self.assertFalse(fake.refuses_this_computer())
        self.assertEqual(len(fake.commands), logins)

    def test_the_profile_names_the_build_folder_and_the_codename(self):
        self.assertEqual(PROFILE.build_dir, "var/tmp/fake-build")
        self.assertEqual(PROFILE.codename, "fake")

    def test_the_build_tree_takes_overpressures_files_and_the_headsets_from_their_own_folders(self):
        fake = self.fake()
        self.assertEqual(fake.build_source("pyproject.toml"), CODE / "pyproject.toml")
        self.assertEqual(fake.build_source("devices/fake/scripts"), self.root / "fake-headset" / "scripts")

    def test_a_host_without_an_answer_is_named_with_why(self):
        reasons = {"https://github.com": "its TLS certificate is not trusted (unable to get issuer certificate)"}
        web = types.SimpleNamespace(answers=lambda url: reasons.get(url, ""))
        with mock.patch.object(recovery, "web", web):
            self.assertEqual(
                recovery.unreachable(),
                ["github.com (its TLS certificate is not trusted (unable to get issuer certificate))"],
            )
        self.assertIn("Maker OS", recovery.unanswered("Maker OS", PROFILE.host, linux=False))
        # On Linux the error points to the doctor (the host's USB access).
        self.assertIn("overpressure doctor", recovery.unanswered("Maker OS", PROFILE.host, linux=True))
        self.assertNotIn("doctor", recovery.unanswered("Maker OS", PROFILE.host, linux=False))

    def test_recovery_holds_the_recovery_image_by_its_readback(self):
        fake = self.fake({"fake-install hash recovery 9": "e" * 64})
        self.assertFalse(fake.holds_dev_image())  # nothing made: nothing to compare
        (fake.work / recovery.RECOVERY_IMAGE).write_bytes(b"recovery!")
        (fake.work / recovery.RECOVERY_RECORD).write_text(json.dumps({"recovery_sha256": "e" * 64}))
        self.assertTrue(fake.holds_dev_image())
        (fake.work / recovery.RECOVERY_RECORD).write_text(json.dumps({"recovery_sha256": "a" * 64}))
        self.assertFalse(fake.holds_dev_image())

    def test_a_partition_that_holds_the_image_is_not_written_again(self):
        image = self.root / "boot.img"
        image.write_bytes(b"boot image")
        digest = sha(b"boot image")
        fake = self.fake({f"fake-install hash boot {len(b'boot image')}": digest})
        fake.write_partition("boot", image, 60)
        self.assertFalse([c for c in fake.commands if "fake-install write" in c])

    def test_write_partition_hashes_the_partition_only_when_its_start_matches(self):
        image = self.root / "big.img"
        data = b"A" * (recovery.PREFIX_BYTES + 10)
        image.write_bytes(data)
        digest = sha(data)
        answers = {
            f"fake-install hash boot {recovery.PREFIX_BYTES}": "0" * 64,
            "fake-install write boot": f"written boot {digest}",
        }
        fake = self.fake(answers)
        fake.write_partition("boot", image, 60)
        # Another image's first MiB differs: the whole partition is never hashed for it.
        self.assertFalse(any(f"fake-install hash boot {len(data)}" in c for c in fake.commands))
        self.assertTrue(fake.commands[-1].endswith(f"--bytes {len(data)} --sha256 {digest}"))
        # A first MiB that matches is worth hashing the whole image there.
        fake.table[f"fake-install hash boot {recovery.PREFIX_BYTES}"] = sha(data[: recovery.PREFIX_BYTES])
        fake.table[f"fake-install hash boot {len(data)}"] = "0" * 64
        fake.commands.clear()
        fake.write_partition("boot", image, 60)
        self.assertIn(f"fake-install hash boot {len(data)}", fake.commands[1])
        self.assertIn("fake-install write boot", fake.commands[-1])

    def test_the_way_back_wipes_the_headsets_data_partitions_and_clears_the_boot_mode(self):
        fake = self.fake(
            {f"fake-install wipe {n}": f"wiped {n}" for n in PROFILE.wipe_parts}
            | {"fake-install bootmode normal": "bootmode normal"}
        )
        fake.wipe_data()
        wiped = [c.split("fake-install ")[-1] for c in fake.commands if "fake-install" in c]
        self.assertEqual(
            wiped,
            [
                "wipe userdata --size 4096",
                "wipe metadata --size 1024",
                "wipe cache --size 2048",
                "bootmode normal",
            ],
        )

    def test_every_command_renews_the_host_contact(self):
        argv = self.fake().ssh_argv("fake-check --seconds 30")
        self.assertEqual(
            argv[-1],
            "{ cut -d. -f1 /proc/uptime > /run/overpressure/host-contact; } 2>/dev/null; fake-check --seconds 30",
        )

    def test_which_system_runs_by_its_first_process(self):
        self.assertTrue(self.fake({"cat /proc/1/comm": "systemd\n"}).installed_running())
        self.assertFalse(self.fake({"cat /proc/1/comm": "overpressure-init\n"}).installed_running())
        self.assertFalse(self.fake({"cat /proc/1/comm": silent}).installed_running())

    def test_the_installed_system_that_answers_is_recorded_with_the_flavour_it_says_it_is(self):
        # Whichever computer installed it: an upgrade builds what the headset runs, not what this computer once did.
        fake = self.fake({"cat /proc/1/comm": "systemd\nflavour=overpressure-os\n"})
        record = fake.work / recovery.INSTALLED
        self.assertFalse(record.exists())
        fake.remember_installed()
        self.assertEqual(recovery.installed_flavour(fake.work), "overpressure-os")
        since = json.loads(record.read_text(encoding="utf-8"))["since"]
        fake.table["cat /proc/1/comm"] = "systemd\n"  # an image built before flavours: SteamOS
        fake.remember_installed()
        self.assertEqual(recovery.installed_flavour(fake.work), "steamos")
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["since"], since)
        record.unlink()
        fake.table["cat /proc/1/comm"] = "overpressure-init\n"  # overpressure's recovery: nothing to record
        fake.remember_installed()
        self.assertFalse(record.exists())

    def test_leaving_the_installed_system_for_fastboot_records_what_it_runs_first(self):
        fake = self.fake()

        def into_fastboot() -> str:
            fake.fastboot_rows = ["FB1"]
            return ""

        fake.table = {
            f"echo {recovery.REACHED}": recovery.REACHED,
            "cat /proc/1/comm": "systemd\nflavour=overpressure-os\n",
            "--reboot-argument=bootloader": into_fastboot,
        }
        fake.to_fastboot()
        self.assertEqual(recovery.installed_flavour(fake.work), "overpressure-os")
        self.assertLess(
            next(i for i, c in enumerate(fake.commands) if "flavour=" in c),
            next(i for i, c in enumerate(fake.commands) if "reboot-argument" in c),
        )

    def test_a_restart_command_that_outlives_its_link_is_its_end(self):
        def vanished() -> str:
            msg = "ssh"
            raise subprocess.TimeoutExpired(msg, 15)  # Linux: the USB link went down with the restart

        fake = self.fake({"fake-reboot": vanished})
        fake.ssh_reboot("fake-reboot")
        self.assertTrue(any("fake-reboot" in c for c in fake.commands))


class LoginTests(HeadsetFixture):
    """The login to the running recovery, and the move into the installed system."""

    def test_a_session_waits_while_the_headsets_menu_holds_the_writer(self):
        answers = iter(["busy wipe-data", "busy wipe-data", "idle"])
        fake = self.fake(PROVEN | {"cat /proc/cmdline": "console=x", "fake-install busy": lambda: next(answers)})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fake.connect()
        self.assertEqual(sum("fake-install busy" in c for c in fake.commands), 3)
        self.assertEqual(fake.clock.monotonic(), 2 * recovery.WRITER_POLL_SECONDS)
        self.assertEqual(out.getvalue().count("the headset is busy (wipe-data)"), 1)  # said once

    def test_a_recovery_without_the_menu_is_never_busy(self):
        fake = self.fake(PROVEN | {"cat /proc/cmdline": "console=x", "fake-install busy": "usage: fake-install ..."})
        with contextlib.redirect_stdout(io.StringIO()):
            fake.connect()
        self.assertEqual(fake.clock.monotonic(), 0)

    def test_a_writer_that_stays_busy_ends_the_wait(self):
        fake = self.fake({"fake-install busy": "busy wipe-data"})
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "stayed busy"):
            fake.wait_writer()
        self.assertGreaterEqual(fake.clock.monotonic(), recovery.WRITER_WAIT_SECONDS)

    def test_connect_reads_back_the_partition_that_started(self):
        fake = self.fake(
            PROVEN | {"cat /proc/cmdline": "console=x overpressure.part=recovery", "fake-install hash": "e" * 64}
        )
        (fake.work / "dev-recovery.img").write_bytes(b"recovery image")
        (fake.work / "dev-image.json").write_text(json.dumps({"boot_sha256": "f" * 64, "recovery_sha256": "e" * 64}))
        self.assertEqual(fake.connect(), "recovery")
        self.assertTrue(any("fake-install hash recovery " in c for c in fake.commands))
        self.assertFalse(any("fake-install hash boot " in c for c in fake.commands))

    def test_connect_verifies_the_flashed_image(self):
        fake = self.fake(PROVEN | {"fake-install hash": "f" * 64})
        (fake.work / "dev-boot.img").write_bytes(b"recovery image")
        (fake.work / "dev-image.json").write_text(json.dumps({"boot_sha256": "f" * 64}))
        fake.connect()
        (fake.work / "dev-image.json").write_text(json.dumps({"boot_sha256": "0" * 64}))
        with self.assertRaisesRegex(RuntimeError, "readback differs"):
            fake.connect()
        # Not right after a flash (the restore): an earlier image of this computer's goes on.
        self.assertEqual(fake.connect(flashed=False), "boot")

    def test_normal_meets_a_recovery_system_the_loop_did_not_start(self):
        # A restart it did not send starts overpressure's recovery with new host keys: the old one must not refuse it.
        fake = self.fake(PROVEN | {"bootmode normal": "bootmode normal"})
        known = fake.work / "known_hosts"
        known.write_text(f"{PROFILE.host} ssh-ed25519 OLDKEY\n")
        with mock.patch.object(fake, "ssh_reboot"), mock.patch.object(fake, "wait_installed"):
            fake.normal()
        self.assertFalse(known.exists())
        sent = [c for c in fake.commands if PROOF in c or "bootmode normal" in c]
        self.assertIn(PROOF, sent[0])  # the proof before the write to misc
        # Another overpressure's recovery on the headset is refused before misc is touched.
        other = self.fake({PROOF: "dev-loop SOC2"})
        with self.assertRaisesRegex(RuntimeError, "not overpressure.s recovery on this headset"):
            other.normal()
        self.assertFalse(any("bootmode normal" in c for c in other.commands))

    def test_reboot_from_fastboot_restarts_the_recovery_system_without_a_flash(self):
        fake = self.fake(PROVEN)
        fake.fastboot_rows = ["FB1"]
        fake.reboot()
        self.assertIn("fastboot -s FB1 reboot", fake.commands)
        self.assertFalse(any("flash" in c for c in fake.commands))
        self.assertFalse(any("systemctl reboot" in c for c in fake.commands))
        fake.commands.clear()
        fake.fastboot_rows = []
        fake.reboot()
        self.assertTrue(any("systemctl reboot" in c for c in fake.commands))
        self.assertNotIn("fastboot -s FB1 reboot", fake.commands)

    def test_reboot_of_an_installed_headset_ends_where_the_bootloader_went(self):
        # boot holds the installed system: without the recovery request it comes back.
        (self.root / "work" / recovery.INSTALLED).write_text("{}")
        proof = f"cat {' '.join(recovery.INSTALLED_PROOF)}"
        fake = self.fake({"cat /proc/1/comm /proc/cmdline": "systemd\nconsole=x", proof: f"systemd\ndev-loop\n{SOC}"})
        fake.reboot()
        self.assertTrue(any(recovery.INSTALL_ID in c for c in fake.commands))
        self.assertFalse(any(PROOF in c for c in fake.commands))
        # With the request in misc, overpressure's recovery starts from recovery.
        fake = self.fake(
            PROVEN
            | {
                "cat /proc/1/comm /proc/cmdline": "overpressure-init\nconsole=x overpressure.part=recovery",
                "cat /proc/cmdline": "console=x overpressure.part=recovery",
            }
        )
        fake.reboot()
        self.assertTrue(any(PROOF in c for c in fake.commands))
        self.assertFalse(any(recovery.INSTALL_ID in c for c in fake.commands))

    def test_reboot_waits_for_another_boot_not_a_fixed_time(self):
        (self.root / "work" / recovery.INSTALLED).write_text("{}")
        # Before the reboot, then twice the old boot still answering, then the new one.
        boots = iter(["old", "old", "old"])
        fake = self.fake(
            {
                recovery.BOOT_ID: lambda: next(boots, "new") + "\n",
                "cat /proc/1/comm /proc/cmdline": "systemd\nconsole=x",
                f"cat {' '.join(recovery.INSTALLED_PROOF)}": f"systemd\ndev-loop\n{SOC}",
            }
        )
        fake.reboot()
        self.assertEqual(sum(recovery.BOOT_ID in c for c in fake.commands), 5)
        # 3 s, then a retry for each of the two answers of the old boot (every 3 s).
        self.assertEqual(fake.clock.monotonic(), 9)


class ModesTests(HeadsetFixture):
    """The moves between the bootloader (fastboot), the maker's system (adb), our own systems (SSH) and EDL mode."""

    def test_into_fastboot_from_the_makers_system_waits_for_it_first(self):
        listed = iter(["", "", "FB1\tfastboot\n"])
        fake = self.fake({"adb devices": "List of devices attached\nADB1\tdevice\n"})
        table = fake.table
        fake.table = table | {"fastboot devices": ""}

        def run(argv: list, _timeout: float = 60, **_: object) -> str:
            text = " ".join(str(a) for a in argv)
            fake.commands.append(text)
            if text.endswith("fastboot devices"):
                return next(listed)
            answer = table.get("adb devices", "") if text.endswith("adb devices") else ""
            return answer if isinstance(answer, str) else answer()

        fake.run = run  # ty: ignore[invalid-assignment]  # the fake's run, by the command's end
        fake.to_fastboot()
        self.assertTrue(fake.left_stock)
        self.assertIn("adb -s ADB1 reboot bootloader", " | ".join(fake.commands))

    def test_linux_stops_the_adb_server_before_it_looks_for_fastboot(self):
        # The adb server can keep hold of the headset in fastboot: fastboot then does not list it.
        fake = self.fake()
        fake.fastboot_rows = ["FB1"]
        with mock.patch.object(sys, "platform", "linux"):
            fake.to_fastboot()
        texts = [c for c in fake.commands if "kill-server" in c or c.endswith("fastboot devices")]
        self.assertTrue(texts[0].endswith("adb kill-server"), texts)

    def test_from_our_own_system_fastboot_looks_only_without_an_adb_server(self):
        # Looking for the maker's system (adb devices) starts the server again; on Linux it then holds the
        # headset in fastboot, and the wait for fastboot never sees it.
        fake = self.fake()

        def into_fastboot() -> str:
            fake.fastboot_rows = ["FB1"]
            return ""

        fake.table = {f"echo {recovery.REACHED}": recovery.REACHED, "--reboot-argument=bootloader": into_fastboot}
        with mock.patch.object(sys, "platform", "linux"):
            fake.to_fastboot()
        server = False
        for text in fake.commands:
            if text.endswith("adb kill-server"):
                server = False
            elif text.startswith("adb "):
                server = True
            elif text.endswith("fastboot devices"):
                self.assertFalse(server, fake.commands)
        self.assertTrue(any("fake-reboot bootloader" in c for c in fake.commands))
        self.assertEqual(fake.fastboot_rows, ["FB1"])

    def test_a_headset_that_does_not_answer_is_not_restarted_and_the_error_says_why(self):
        # A Linux host whose udev never set up the headset's network: SSH runs out of time, a restart would be lost.
        fake = self.fake({f"echo {recovery.REACHED}": silent})
        with self.assertRaises(recovery.UnreachableError) as caught:
            fake.to_fastboot()
        self.assertGreaterEqual(fake.clock.monotonic(), recovery.REACH_SECONDS)
        self.assertFalse(any("reboot-argument" in c for c in fake.commands))
        self.assertIn("cannot be restarted into fastboot", str(caught.exception))

    def test_a_headset_that_answers_late_is_restarted(self):
        answers = iter(["", "", f"{recovery.REACHED}\n"])
        fake = self.fake()

        def into_fastboot() -> str:
            fake.fastboot_rows = ["FB1"]
            return ""

        fake.table = {
            f"echo {recovery.REACHED}": lambda: next(answers),
            "--reboot-argument=bootloader": into_fastboot,
        }
        fake.to_fastboot()
        self.assertEqual(fake.fastboot_rows, ["FB1"])

    def test_a_headset_in_fastboot_that_udev_grants_late_is_waited_for_not_restarted(self):
        # Linux: fastboot leaves out a device it may not read; the bus holds it until udev grants it.
        fake = self.fake()
        grants = iter([[Path("/dev/bus/usb/001/006")]] * 3)

        def denied(_mode: object) -> list[Path]:
            found = next(grants, [])
            if not found:
                fake.fastboot_rows = ["FB1"]
            return found

        with mock.patch.object(recovery.usbaccess, "denied", denied):
            fake.to_fastboot()
        self.assertEqual(fake.fastboot_rows, ["FB1"])
        self.assertFalse(any("reboot" in c or recovery.REACHED in c for c in fake.commands))

    def test_a_headset_in_fastboot_that_stays_denied_stops_with_the_fix(self):
        fake = self.fake()
        with (
            mock.patch.object(recovery.usbaccess, "denied", return_value=[Path("/dev/bus/usb/001/006")]),
            self.assertRaisesRegex(usbaccess.NoAccessError, "in fastboot mode over USB"),
        ):
            fake.to_fastboot()

    def test_fastboot_finds_the_headset_by_its_whole_serial(self):
        # Part of a serial is no match: an empty one used to match every listing.
        fake = self.fake()
        fake.fastboot_rows = ["FB1"]
        fake.s.fastboot_serial = "FB"
        self.assertFalse(fake.fastboot_listed())
        fake.s.fastboot_serial = "FB1"
        self.assertTrue(fake.fastboot_listed())

    def test_an_unknown_fastboot_serial_is_learnt_from_the_one_device_in_fastboot(self):
        # The settings have no fastboot serial before the install's unlock: a restore after an early stop.
        fake = self.fake()
        fake.s.fastboot_serial = ""
        fake.fastboot_rows = ["FB1"]
        with mock.patch.object(sys, "platform", "linux"):
            fake.to_fastboot()
        self.assertEqual(fake.s.fastboot_serial, "FB1")
        fake.fastboot("reboot", "recovery")
        self.assertIn("fastboot -s FB1 reboot recovery", fake.commands)
        self.assertFalse(any("-s  " in c or c.endswith("-s") for c in fake.commands))

    def test_without_a_known_serial_several_devices_in_fastboot_are_none(self):
        fake = self.fake()
        fake.s.fastboot_serial = ""
        fake.fastboot_rows = ["FB1", "FB2"]
        self.assertFalse(fake.fastboot_listed())
        self.assertEqual(fake.s.fastboot_serial, "")
        with self.assertRaisesRegex(RuntimeError, "fastboot serial is not known"):
            fake.fastboot("reboot")

    def test_a_headset_waiting_in_fastboot_starts_its_normal_boot(self):
        fake = self.fake()
        fake.fastboot_rows = ["FB1"]
        self.assertTrue(fake.start_from_fastboot())
        self.assertIn("fastboot -s FB1 reboot", fake.commands)
        fake.fastboot_rows = []
        self.assertFalse(self.fake().start_from_fastboot())

    def test_our_system_restarts_into_edl_without_the_buttons(self):
        fake = self.fake()

        def restart() -> str:
            fake.edl_devices = 1  # the headset leaves USB and comes back in EDL mode
            return ""

        fake.table = {f"echo {recovery.REACHED}": recovery.REACHED, "--reboot-argument=edl": restart}
        fake.to_edl()
        sent = [c for c in fake.commands if "--reboot-argument=edl" in c]
        # overpressure's recovery has no systemd: its reboot program passes the same argument there.
        self.assertEqual(len(sent), 1)
        self.assertIn("systemctl reboot --reboot-argument=edl 2>/dev/null || fake-reboot -r edl", sent[0])
        self.assertFalse(any(" reboot edl" in c for c in fake.commands))  # no adb: the maker's system is not running

    def test_the_makers_system_goes_into_edl_through_adb(self):
        fake = self.fake()

        def restart() -> str:
            fake.edl_devices = 1
            return ""

        fake.table = {"reboot edl": restart}
        fake.adb_rows = ["ADB1"]
        fake.to_edl()
        self.assertTrue(fake.left_stock)  # only once the headset allows it
        self.assertTrue(any(c.endswith("-s ADB1 reboot edl") for c in fake.commands))
        self.assertFalse(any("--reboot-argument=edl" in c for c in fake.commands))

    def test_after_a_stale_sessions_restart_our_own_system_takes_it_back_to_edl(self):
        # free_edl's normal restart starts the installed system, not the maker's: the way back is through it.
        fake = self.fake()

        def restart() -> str:
            fake.edl_devices = 1
            return ""

        fake.table = {f"echo {recovery.REACHED}": recovery.REACHED, "--reboot-argument=edl": restart}
        fake.again_in_edl()
        self.assertEqual(fake.edl_devices, 1)
        self.assertEqual(sum("--reboot-argument=edl" in c for c in fake.commands), 1)
        self.assertFalse(any("getprop" in c for c in fake.commands))  # no wait for the maker's system

    def test_after_a_stale_sessions_restart_the_makers_system_takes_it_back_to_edl(self):
        fake = self.fake()

        def restart() -> str:
            fake.edl_devices = 1
            return ""

        fake.table = {"reboot edl": restart}
        fake.adb_rows = ["ADB1"]
        fake.again_in_edl()
        self.assertTrue(any(c.endswith("-s ADB1 reboot edl") for c in fake.commands))
        self.assertFalse(any("--reboot-argument=edl" in c for c in fake.commands))

    def test_a_kernel_without_the_edl_restart_runs_out_saying_so(self):
        # It starts the system again instead.
        fake = self.fake({f"echo {recovery.REACHED}": recovery.REACHED, "--reboot-argument=edl": ""})
        with self.assertRaisesRegex(RuntimeError, "may not restart into it"):
            fake.to_edl()
        self.assertGreaterEqual(fake.clock.monotonic(), recovery.EDL_SECONDS)

    def test_a_headset_in_edl_already_is_left_alone(self):
        fake = self.fake()
        fake.edl_devices = 1
        fake.to_edl()
        self.assertEqual(fake.commands, [])


class FlashTests(HeadsetFixture):
    """The writes through fastboot: the recovery image to recovery, and the backup's partitions back."""

    def fastboot(self, fake: Fake, partitions: Sequence[tuple[str, int]], *, unlocked: str = "true") -> None:
        """Let @p fake's bootloader wait in fastboot, its unlock state and partition sizes as given."""
        fake.fastboot_rows = ["FB1"]
        fake.table |= {
            "oem device-info": f"(bootloader) Device unlocked: {unlocked}",
            "getvar all": "\n".join(f"(bootloader) partition-size:{name}: {hex(size)}" for name, size in partitions),
        }

    def test_a_boot_image_needs_an_unlocked_single_boot_partition_of_the_backup_size(self):
        image = self.root / "work/dev-boot.img"
        image.write_bytes(b"recovery image")
        for unlocked, partitions, message in (
            ("false", [("boot", len(self.boot))], "locked"),
            ("true", [("boot_a", len(self.boot)), ("boot_b", len(self.boot))], "non-slotted"),
            ("true", [("boot", 4096)], "size"),
        ):
            fake = self.fake()
            self.fastboot(fake, partitions, unlocked=unlocked)
            with self.assertRaisesRegex(RuntimeError, message):
                fake.flash_boot(image)
            self.assertFalse(any(" flash " in c for c in fake.commands))
            self.assertNotIn("authorize", fake.commands)

    def test_recovery_gets_the_same_checks_and_is_started(self):
        stock_recovery = b"stock recovery partition"
        self.backup(recovery=stock_recovery)
        image = self.root / "work" / recovery.RECOVERY_IMAGE
        image.write_bytes(b"recovery image")
        fake = self.fake()
        self.fastboot(fake, [("boot", len(self.boot)), ("recovery", len(stock_recovery))])
        fake.flash()
        flash = fake.commands.index(f"fastboot -s FB1 flash recovery {image}")
        self.assertEqual(fake.commands[flash - 1], "authorize")  # the bootloader's authorization, where it needs one
        self.assertEqual(fake.commands[flash + 1], "fastboot -s FB1 reboot recovery")
        # The backup's size counts, not the boot partition's.
        fake = self.fake()
        self.fastboot(fake, [("boot", len(self.boot)), ("recovery", 4096)])
        with self.assertRaisesRegex(RuntimeError, "recovery partition"):
            fake.flash()
        self.assertFalse(any(" flash recovery " in c for c in fake.commands))
        # Any other partition is refused before fastboot is asked anything.
        fake = self.fake()
        with self.assertRaisesRegex(ValueError, "not a boot image partition"):
            fake.check_boot_partition(image, "super")
        self.assertEqual(fake.commands, [])

    def test_restore_flashes_the_verified_backup_boot_image(self):
        fake = self.fake({"getprop sys.boot_completed": "1\nMaker/fake:user"})
        self.fastboot(fake, [("boot", len(self.boot))])
        fake.restore()
        flash = [c for c in fake.commands if " flash boot " in c]
        self.assertEqual(flash, [f"fastboot -s FB1 flash boot {self.root / 'backup/lun0/boot.bin'}"])
        self.assertEqual(fake.commands[fake.commands.index(flash[0]) - 1], "authorize")
        self.assertIn("fastboot -s FB1 reboot", fake.commands)
        (self.root / "backup/lun0/boot.bin").write_bytes(b"changed")
        fake = self.fake()
        self.fastboot(fake, [("boot", len(self.boot))])
        with self.assertRaisesRegex(RuntimeError, "differs"):
            fake.restore()
        self.assertFalse(any(" flash " in c for c in fake.commands))

    def test_restore_after_an_install_brings_back_system_boot_recovery_and_fresh_data(self):
        images = {name: f"stock {name}".encode().ljust(8192, b"\0") for name in ("super", "recovery")}
        self.backup(**images)
        fake = self.fake(
            PROVEN
            | {
                "cat /proc/cmdline": "console=x overpressure.part=recovery",
                "fake-install write super": f"written super {sha(images['super'])}",
                "fake-install write boot": f"written boot {sha(self.boot)}",
                "fake-install bootmode normal": "bootmode normal",
            }
            | {f"fake-install wipe {n}": f"wiped {n}" for n in PROFILE.wipe_parts}
        )
        self.fastboot(fake, [("boot", len(self.boot)), ("recovery", 8192)])  # the way into overpressure's recovery
        (fake.work / recovery.INSTALLED).write_text("{}")
        fake.restore()
        # From wherever the headset was, a fresh recovery boot before the first write.
        reboot = fake.commands.index("fastboot -s FB1 reboot recovery")
        first_write = next(i for i, c in enumerate(fake.commands) if "fake-install write super" in c)
        self.assertLess(reboot, first_write)
        steps = [
            c.split("; ")[-1].split(" --")[0]
            for c in fake.commands
            if ("fake-install" in c and "fake-install hash" not in c and "fake-install busy" not in c)
            or " flash " in c
            or c == "authorize"
        ]
        self.assertEqual(
            steps,
            [
                "fake-install write super",
                "fake-install write boot",
                "fake-install wipe userdata",
                "fake-install wipe metadata",
                "fake-install wipe cache",
                "fake-install bootmode normal",
                "authorize",
                f"fastboot -s FB1 flash recovery {fake.work / 'restore-recovery.simg'}",
            ],
        )
        self.assertIn("--size 1024", next(c for c in fake.commands if "wipe metadata" in c))
        self.assertFalse((fake.work / recovery.INSTALLED).exists())
        # One part (the installer's tasks): from the running recovery as it is, no fresh boot.
        fake.commands.clear()
        fake.restore(only="data")
        self.assertNotIn("fastboot -s FB1 reboot recovery", fake.commands)
        writes = [c.split("; ")[-1].split(" --")[0] for c in fake.commands if "fake-install" in c and "busy" not in c]
        self.assertEqual(
            writes,
            [
                "fake-install wipe userdata",
                "fake-install wipe metadata",
                "fake-install wipe cache",
                "fake-install bootmode normal",
            ],
        )


class DebugStartTests(HeadsetFixture):
    """The restore's debug start: the stock system's first start with the headset's own boot image for it."""

    def test_the_system_part_writes_the_debug_start_s_boot_image_and_a_headset_without_one_writes_nothing(self):
        images = {"super": b"stock super".ljust(8192, b"\0")}
        self.backup(**images)
        debug = self.root / "debug-boot.img"
        debug.write_bytes(b"debug start boot")
        fake = self.fake(
            PROVEN
            | {
                "cat /proc/cmdline": "console=x overpressure.part=recovery",
                "fake-install write super": f"written super {sha(images['super'])}",
                "fake-install write boot": f"written boot {sha(debug.read_bytes())}",
            }
        )
        made = []
        fake.first_start_boot = lambda stock: made.append(stock) or debug
        fake.restore(installed=True, only="system", debug_start=True)
        self.assertEqual([p.name for p in made], ["boot.bin"])  # made from the backup's own boot image
        boot = next(c for c in fake.commands if "fake-install write boot" in c)
        self.assertIn(f"--sha256 {sha(debug.read_bytes())}", boot)
        # A recovery that started from boot, not from the recovery partition (not the installer's): nothing written.
        fake = self.fake(PROVEN | {"cat /proc/cmdline": "console=x overpressure.part=boot"})
        with (
            mock.patch.object(fake, "first_start_boot", return_value=debug),
            self.assertRaisesRegex(RuntimeError, "overpressure's recovery in recovery"),
        ):
            fake.restore(installed=True, only="system", debug_start=True)
        self.assertFalse([c for c in fake.commands if "fake-install write" in c])
        # A headset with no debug start of its own: refused before anything is written.
        fake = self.fake(PROVEN | {"cat /proc/cmdline": "console=x overpressure.part=recovery"})
        with self.assertRaisesRegex(ValueError, "no debug start"):
            fake.restore(installed=True, only="system", debug_start=True)
        self.assertFalse([c for c in fake.commands if "fake-install write" in c])
        # Only an installed system's restore has one.
        with self.assertRaisesRegex(ValueError, "--installed"):
            fake.restore(debug_start=True)


class InstallTests(HeadsetFixture):
    """The install from overpressure's recovery: boot, super, the data partition, the keys, the stock files."""

    def install_setup(
        self,
        *,
        cmdline: str = "console=x overpressure.part=recovery",
        data: str = "none",
        held: Sequence[str] = (),
        confirmed_boot: bytes = b"install boot",
        battery: str = "80\nDischarging\n",
    ) -> Fake:
        """Return a headset in overpressure's recovery, ready for an install; its build stands in (built)."""
        work = self.root / "work"
        (work / "id_ed25519.pub").write_bytes(b"ssh-ed25519 PC\n")
        (self.root / "kernel").mkdir(exist_ok=True)
        (self.root / "kernel/valve-boot.img").write_bytes(b"install boot")  # the default boot image
        boot_sha = sha(confirmed_boot)
        holds = {"fake-install hash boot ": boot_sha} if "boot" in held else {}
        fake = self.fake(
            PROVEN
            | holds
            | {
                f"cat {recovery.BATTERY}/capacity": battery,
                "cat /proc/cmdline": cmdline,
                "cat /proc/1/comm": "overpressure-init",  # overpressure's recovery runs
                "fake-install write boot": f"written boot {boot_sha}",
                "fake-install status": f"bootmode: boot-recovery\nsystem: fake-system\ndata: {data}",
                "fake-install format-data": "formatted userdata",
                "fake-install keys": "keys 1",
                "fake-install stock-hash": STOCK_SHA if "stock" in held else "none",
                "fake-install stock --": f"stock {STOCK_SHA}",
                "fake-install bootmode normal": "bootmode normal",
                f"cat {' '.join(recovery.INSTALLED_PROOF)}": f"systemd\ndev-loop\n{SOC}",
                "rm -rf --one-file-system": "removed",
            }
        )

        def built(packages: Path | None = None, **options: object) -> dict:
            fake.commands.append(f"fake-install build --system-size {fake.partition_size('super')}")
            fake.packages = packages
            fake.flavour = str(options.get("flavour", ""))
            return {"bytes": 4096, "build": "b" * 64}

        fake.build_on_headset = built
        return fake

    @staticmethod
    def writes(fake: Fake) -> list[str]:
        """Return the installer's commands that change something, and the restart."""
        return [
            c
            for c in fake.commands
            if ("fake-install" in c and "fake-install hash" not in c and "fake-install busy" not in c)
            or c.endswith("fake-reboot")
        ]

    def test_install_writes_boot_and_super_formats_new_data_and_starts_it(self):
        fake = self.install_setup()
        fake.install()
        steps = self.writes(fake)
        self.assertEqual(
            [s.split("; ")[-1].split(" --")[0] for s in steps],
            [
                "fake-install status",
                "fake-install format-data",
                "fake-install build",
                "fake-install write boot",
                "fake-install keys",
                "fake-install stock-hash",
                "fake-install stock",
                "fake-install bootmode normal",
                "fake-reboot",
            ],
        )
        # The headset's own check comes first, before any write.
        self.assertLess(fake.commands.index("check before install"), fake.commands.index(steps[0]))
        # The stock system's files go to the data partition: the archive's size and hash.
        self.assertIn(f"--bytes {len(STOCK_ARCHIVE)} --sha256 {sha(STOCK_ARCHIVE)}", steps[6])
        # The data partition formatted first, then the build, which puts the system in super (its size from the
        # headset's partitions), then the default boot image.
        self.assertIn("--size 4096", steps[1])
        self.assertIn(f"--system-size {1 << 20}", steps[2])
        self.assertIn(f"--size 8192 --bytes {len(b'install boot')} ", steps[3])
        # The keys and the install ID go to the data partition, never into an image.
        self.assertIn("fake-install keys --size 4096 --id dev-loop", steps[4])
        self.assertEqual(json.loads((fake.work / recovery.INSTALLED).read_text())["build"], "b" * 64)

    def test_install_in_two_halves_writes_what_the_whole_does(self):
        # 1.17: the build into super, then the rest and its start, each a task of the installer's own.
        fake = self.install_setup()
        with self.assertRaisesRegex(RuntimeError, "build it first"):
            fake.install(only=recovery.START_ONLY)  # nothing built yet: nothing written
        self.assertFalse(self.writes(fake))
        fake.install(only=recovery.BUILD_ONLY)
        built = [s.split("; ")[-1].split(" --")[0] for s in self.writes(fake)]
        self.assertEqual(built[-1], "fake-install build")
        self.assertTrue((fake.work / recovery.INSTALLED).is_file())
        fake.install(only=recovery.START_ONLY)
        started = [s.split("; ")[-1].split(" --")[0] for s in self.writes(fake)][len(built) :]
        self.assertNotIn("fake-install build", started)
        whole = self.install_setup()
        whole.install()
        expected = [s.split("; ")[-1].split(" --")[0] for s in self.writes(whole)]
        self.assertEqual(
            [s for s in started if s != "fake-install status"], expected[expected.index("fake-install write boot") :]
        )
        with self.assertRaisesRegex(ValueError, "no install half"):
            fake.install(only="both")

    def test_a_build_that_fails_leaves_the_whole_restore(self):
        # The build formats the data partition and writes super before it ends: a failure leaves the maker's system
        # gone, so a plain restore must bring all of it back, not only the boot image.
        fake = self.install_setup()
        seen: list[bool] = []
        with (
            mock.patch.object(fake, "format_userdata", side_effect=lambda **_k: seen.append(self.building(fake))),
            mock.patch.object(fake, "build_on_headset", side_effect=RuntimeError("the build failed")),
            self.assertRaisesRegex(RuntimeError, "the build failed"),
        ):
            fake.install(only=recovery.BUILD_ONLY)
        self.assertEqual(seen, [True])  # recorded before the first write
        self.assertFalse((fake.work / recovery.INSTALLED).exists())
        with mock.patch.object(fake, "restore_installed") as whole:
            fake.restore()
        whole.assert_called_once_with(None, debug_start=False)
        # A build that ends records the install instead.
        fake.install(only=recovery.BUILD_ONLY)
        self.assertFalse(self.building(fake))
        self.assertTrue((fake.work / recovery.INSTALLED).exists())

    @staticmethod
    def building(fake: recovery.Recovery) -> bool:
        return (fake.work / recovery.BUILDING).exists()

    def test_install_reads_the_stock_files_before_anything_is_written(self):
        # A backup whose stock files cannot be read fails before boot and super, the headset as it was.
        fake = self.install_setup()
        fake.stock_error = RuntimeError("the backup's libraries are not known")
        with self.assertRaisesRegex(RuntimeError, "not known"):
            fake.install()
        self.assertFalse(self.writes(fake))
        self.assertFalse((fake.work / recovery.INSTALLED).exists())

    def test_the_headsets_own_check_refuses_before_any_write(self):
        fake = self.install_setup()
        fake.refusal = "the panel is not verified"
        with self.assertRaisesRegex(ValueError, "not verified"):
            fake.install()
        self.assertFalse(self.writes(fake))
        self.assertFalse((fake.work / recovery.INSTALLED).exists())

    def test_install_reports_its_progress_the_writes_first(self):
        fake = self.install_setup()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fake.install()
        shown = [found for found in map(progress.parse, out.getvalue().splitlines()) if found is not None]
        writes = [f for f, text in shown if text.startswith("writing ") and f is not None]
        self.assertEqual(writes, sorted(writes))  # the boot image, on its meter
        self.assertAlmostEqual(writes[-1], 0.3)  # the boot image fills the start's first 30 %
        begun = [found[0] + 1 for found in map(progress.parse_part, out.getvalue().splitlines()) if found is not None]
        # The build's parts are its own (build_on_headset, which stands in here): then the boot image, the start.
        self.assertEqual(begun, [recovery.START])  # the boot, the keys, the files and the start: one part
        self.assertEqual(
            [text for _, text in shown if not text.startswith("writing ")],
            [
                "formatting userdata",
                "adding this computer's key",
                "Maker OS's files from the backup",
                "starting the installed system",
                "removing the build's files",
            ],
        )

    def test_install_leaves_no_build_files_on_the_headset(self):
        fake = self.install_setup()
        fake.install()
        # The last thing it does, in the installed system: the whole build folder goes, never through a mount.
        last = fake.commands[-1]
        self.assertIn(f"rm -rf --one-file-system /data/{PROFILE.build_dir}", last)
        self.assertIn(f"grep -q ' /data/{PROFILE.build_dir}/' /proc/mounts", last)

    def test_the_build_folder_is_not_removed_while_something_is_mounted_below_it(self):
        fake = self.fake({"rm -rf --one-file-system": "mounted"})
        with self.assertRaisesRegex(RuntimeError, "something is still mounted below it"):
            fake.remove_build()

    def test_install_refuses_keys_the_headset_did_not_confirm(self):
        fake = self.install_setup()
        fake.table["fake-install keys"] = "keys 0"
        with self.assertRaisesRegex(RuntimeError, "did not confirm the keys"):
            fake.install()
        self.assertFalse(any("bootmode normal" in c for c in fake.commands))

    def test_a_repeated_install_on_the_running_system_goes_back_to_the_recovery_system_first(self):
        # The last install got as far as starting the system; repeating it needs overpressure's recovery again.
        fake = self.install_setup()
        order: list[str] = []
        fake.installed_running = lambda: order.append("probe") is None  # the installed system answers
        fake.recovery = lambda: order.append("recovery")
        fake.install()
        self.assertEqual(order, ["probe", "recovery"])
        self.assertTrue(any("fake-install write boot" in c for c in fake.commands))

    def test_a_repeated_install_from_fastboot_goes_into_the_recovery_system_first(self):
        # A repeat that stopped in fastboot on its way to overpressure's recovery.
        fake = self.install_setup()
        fake.fastboot_rows = ["FB1"]
        order: list[str] = []
        fake.installed_running = lambda: order.append("probe") is None
        fake.recovery = lambda: order.append("recovery")
        fake.install()
        self.assertEqual(order, ["recovery"])  # no SSH probe of a headset in fastboot

    def test_install_takes_another_boot_image(self):
        fake = self.install_setup(confirmed_boot=b"other boot image")
        other = self.root / "other-boot.img"
        other.write_bytes(b"other boot image")
        fake.install(boot=other)
        write = next(c for c in fake.commands if "fake-install write boot" in c)
        self.assertIn(f"--bytes {len(b'other boot image')} ", write)
        self.assertIn(sha(b"other boot image"), write)

    def test_install_skips_a_boot_partition_that_holds_its_image(self):
        fake = self.install_setup(data=PROFILE.data_label, held=("boot",))
        fake.install()
        self.assertFalse(any("fake-install write boot" in c for c in fake.commands))

    def test_install_refuses_an_empty_battery_before_any_write(self):
        fake = self.install_setup(battery="7\nDischarging\n")
        with self.assertRaisesRegex(RuntimeError, "battery is at 7 %"):
            fake.install()
        self.assertFalse(any("fake-install write" in c for c in fake.commands))
        self.assertFalse((fake.work / recovery.INSTALLED).exists())

    def test_install_keeps_existing_data(self):
        fake = self.install_setup(data=PROFILE.data_label)
        fake.install()
        self.assertFalse(any("format-data" in c for c in fake.commands))

    def test_install_runs_only_from_the_recovery_system(self):
        fake = self.install_setup(cmdline="console=x")
        with self.assertRaisesRegex(RuntimeError, "overpressure's recovery"):
            fake.install()
        self.assertFalse(self.writes(fake))

    def test_a_headset_build_without_the_internet_stops_before_any_write(self):
        fake = self.install_setup()
        with (
            mock.patch.object(recovery, "unreachable", return_value=["packages.example.org (no answer)"]),
            self.assertRaisesRegex(RuntimeError, "reaches no packages.example.org.*nothing was written"),
        ):
            fake.install()
        self.assertFalse([c for c in fake.commands if "fake-install" in c or "reboot" in c])

    def test_the_headsets_build_takes_a_packages_checkout_along_without_its_git(self):
        fake = self.install_setup()
        packages, code = self.root / "packages", self.root / "engine"
        for name in (
            packages / "build/packages.sh",
            packages / "headsets/fake/steamos/layers",
            packages / "fake/fake-base/PKGBUILD",
            packages / ".git/config",
            packages / "build/__pycache__/x.pyc",
            code / "pyproject.toml",
            code / "overpressure/build/build-on-headset.sh",
            code / "overpressure/build/__pycache__/x.pyc",
            self.root / "fake-headset/scripts/build.sh",
            self.root / "fake-headset/scripts/.ruff_cache/x",
        ):
            name.parent.mkdir(parents=True, exist_ok=True)
            name.write_text("x", encoding="utf-8")
        # The app's layout: overpressure's files in its engine, the headset in the data root, apart.
        with mock.patch.object(recovery, "CODE", code), tempfile.TemporaryFile() as tree:
            fake.build_tree(tree, packages=packages, flavour="steamos")
            tree.seek(0)
            with tarfile.open(fileobj=tree, mode="r:gz") as tar:
                chosen = tar.extractfile("flavour")
                self.assertEqual(chosen.read() if chosen else b"", b"steamos")  # build-on-headset.sh reads it
            tree.seek(0)
            with tarfile.open(fileobj=tree, mode="r:gz") as tar:
                names = tar.getnames()
        for name in (
            "pyproject.toml",
            "overpressure/build/build-on-headset.sh",
            "devices/fake/scripts/build.sh",
            "packages/headsets/fake/steamos/layers",
            "packages/fake/fake-base/PKGBUILD",
        ):
            self.assertIn(name, names)
        self.assertFalse([n for n in names if ".git" in n or "__pycache__" in n or ".ruff_cache" in n])
        script = (CODE / "overpressure/build/build-on-headset.sh").read_text(encoding="utf-8")
        self.assertIn('packages="--packages /build/src/packages"', script)
        # The packages pin before the system's write too: a headset's before_build fetches from it (the PICO 4's
        # fan), and the write stopped on its unset commit on the headset.
        self.assertLess(
            script.index("repository=$(field repository) commit=$(field commit)"),
            script.index('if [ -n "$system" ]; then'),
        )
        with self.assertRaisesRegex(ValueError, "no checkout of overpressure/packages"):
            fake.install(packages=self.root / "nothing")
        self.assertFalse(self.writes(fake))
        fake.install(packages=packages)
        self.assertEqual(fake.packages, packages)  # the build takes it

    def test_the_install_builds_the_chosen_flavour_and_an_upgrade_the_one_installed(self):
        fake = self.install_setup()
        fake.install(flavour="other")
        self.assertEqual(fake.flavour, "other")
        record = json.loads((fake.work / recovery.INSTALLED).read_text(encoding="utf-8"))
        self.assertEqual(record["flavour"], "other")
        fake.install()  # an upgrade names none: the one installed
        self.assertEqual(fake.flavour, "other")
        (fake.work / recovery.INSTALLED).write_text('{"build": "b"}', encoding="utf-8")  # before flavours
        self.assertEqual(fake.installed_flavour(), "steamos")

    def test_the_headset_builds_its_system_and_puts_it_in_super_straight_from_its_image_root(self):
        fake = self.fake()
        seen: list[str] = []
        streamed: list[tuple[list, bytes]] = []
        build = "b" * 64

        def ssh(command: str, *_: object, **__: object) -> str:
            seen.append(command)
            return '{\n "schema": 2\n}' if "manifest.json" in command else ""

        def run_streamed(argv: list, _seconds: float, on_line: Callable[[str], None], **kwargs: object) -> str:
            stdin = kwargs["stdin"]
            assert isinstance(stdin, io.BufferedIOBase | io.RawIOBase | io.IOBase)
            streamed.append((argv, stdin.read()))
            on_line(">> the build")
            # The build takes minutes once everything is sent: by then the sender has begun its part.
            deadline = time.monotonic() + 10
            while recovery.BUILD not in begun_parts() and time.monotonic() < deadline:
                time.sleep(0.01)
            for line in (">> writing the system to /dev/sdx", f"built super 4096 {build}"):
                on_line(line)
            return ""

        fake.ssh = ssh
        out = io.StringIO()

        def begun_parts() -> list[int]:
            lines = out.getvalue().splitlines()
            return [found[0] + 1 for found in map(progress.parse_part, lines) if found is not None]

        with (
            mock.patch.object(recovery.process, "run_streamed", run_streamed),
            mock.patch.object(Fake, "build_tree", lambda _self, target, *_, **__: target.write(b"tree")),
            contextlib.redirect_stdout(out),
        ):
            built = fake.build_on_headset()
        self.assertEqual(built, {"bytes": 4096, "build": build})
        # Its parts: the send, the build once everything is sent, then the system's write onto super.
        self.assertEqual(begun_parts(), [recovery.SEND, recovery.BUILD])  # the write onto super is the build's end
        ((argv, tree),) = streamed
        self.assertEqual(tree, b"tree")
        # The headset downloads through this PC: a SOCKS proxy on its loopback.
        self.assertEqual(argv[argv.index("-R") + 1], f"127.0.0.1:{recovery.PROXY_PORT}")
        self.assertIn(
            f"fake-install build --size 4096 --system-size {1 << 20} --epoch 1700000000 --commit abc123", argv[-1]
        )
        self.assertIn("fake-install build-file --size 4096 out/fake-userspace.manifest.json", seen)
        # For the installed checks, which find the build by its manifest's hash: the headset's bytes, LF on Windows too.
        manifest = fake.out / "headset/fake-userspace.manifest.json"
        self.assertEqual(manifest.read_bytes(), b'{\n "schema": 2\n}\n')

    def test_a_build_that_names_no_system_is_no_install(self):
        fake = self.fake()

        def run_streamed(_argv: list, _seconds: float, on_line: Callable[[str], None], **_: object) -> str:
            on_line("built")  # a recovery that only builds (no --system-size): nothing in super
            return ""

        with (
            mock.patch.object(recovery.process, "run_streamed", run_streamed),
            mock.patch.object(Fake, "build_tree", lambda _self, target, *_, **__: target.write(b"tree")),
            self.assertRaisesRegex(RuntimeError, "did not confirm super"),
        ):
            fake.build_on_headset()


class PrefetchTests(unittest.TestCase):
    """The install sends this PC's downloads with the build's tree, as pacman names each."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.listed = ["downloads/host/server", f"{prefetch.PACKAGE_CACHE}/alsa-1:1.6-1-aarch64.pkg.tar.zst"]
        for path, data in zip(self.listed, (b"server\n", b"alsa"), strict=True):
            local = self.cache / prefetch.local(path)
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
        (self.cache / prefetch.MANIFEST).write_text("".join(f"{p}\n" for p in self.listed))
        self.fake = Fake(self.cache / "work", {})

    def test_the_tree_carries_them_under_prefetch_with_their_real_names(self):
        out = io.BytesIO()
        with mock.patch.object(self.fake, "profile", dataclasses.replace(PROFILE, build_tree=())):
            self.fake.build_tree(out, None, self.listed, self.cache)
        with tarfile.open(fileobj=io.BytesIO(out.getvalue()), mode="r:gz") as tar:
            names = tar.getnames()
            alsa = tar.extractfile(f"prefetch/{self.listed[1]}")
            self.assertIsNotNone(alsa)
            self.assertEqual(alsa.read() if alsa else b"", b"alsa")
        self.assertEqual(names, [f"prefetch/{p}" for p in self.listed])

    def test_the_build_gets_all_of_them(self):
        self.assertEqual(self.fake.prefetched(cache=self.cache), self.listed)

    def test_without_downloads_nothing_goes(self):
        (self.cache / prefetch.MANIFEST).unlink()
        self.assertEqual(self.fake.prefetched(cache=self.cache), [])


class StageUpdateTests(HeadsetFixture):
    """A release's update staged on the installed system, as its updater will: the recovery's layout."""

    def made(self) -> Path:
        """Return a release's update file (an unchecked signature: staging leaves that to the recovery)."""
        source = self.root / "tree/overpressure"
        source.mkdir(parents=True)
        (source / "build.sh").write_bytes(b"echo build\n")
        kernel = self.root / "out/kernel"
        kernel.mkdir(parents=True)
        (kernel / "Image.gz").write_bytes(b"kernel")
        build = update.Build(
            sources=(("overpressure", source),),
            epoch=1700000000,
            commit="2026.12.1-0-gabc",
            kernel={"Image.gz": hashlib.sha256(b"kernel").hexdigest()},
        )
        out = self.root / "update"
        update.make(
            build, out, headset="fake", version="2026.12.1", overpressure="2026.12.1", overpressure_commit="e" * 40
        )
        (out / update.SIGNATURE).write_bytes(b"s" * update.SIGNATURE_BYTES)
        return update.pack(out, "fake-2026.12.1")

    def test_the_update_its_kernel_its_downloads_and_the_request_go_to_the_data_partition(self):
        fake = self.fake()
        fake.work.parent.joinpath("kernel").mkdir(parents=True, exist_ok=True)
        (fake.work.parent / "kernel/Image.gz").write_bytes(b"kernel")
        cache = fake.prefetch_cache()
        (cache / "root/packages").mkdir(parents=True)
        (cache / "root/packages/a.pkg.tar.zst").write_bytes(b"package")
        asset = self.made()
        sent: list[tuple[str, bytes]] = []

        def ssh(command: str, *_: object, **kwargs: object) -> str:
            stdin = kwargs.get("stdin")
            assert stdin is not None
            sent.append((command, stdin.read()))  # ty: ignore[unresolved-attribute]  # the stream files_stream yields
            return ""

        fake.ssh = ssh
        with (
            mock.patch.object(Fake, "installed_running", return_value=True),
            mock.patch.object(Fake, "prefetched", return_value=["root/packages/a.pkg.tar.zst"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            fake.stage_update(asset, request=True)
        command, data = sent[0]
        folder = f"/data/{recovery.UPDATE_DIR}"
        self.assertEqual(command, f"rm -rf {folder} && mkdir -p {folder} && tar -x -C {folder}")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = tar.getnames()
            flavour = tar.extractfile("flavour")
            assert flavour is not None
            self.assertEqual(flavour.read(), b"steamos\n")
        self.assertEqual(
            names,
            [
                update.MANIFEST,
                update.SIGNATURE,
                update.TREE,
                "kernel/Image.gz",
                "prefetch/root/packages/a.pkg.tar.zst",
                "flavour",
                "request",
            ],
        )

    def test_a_kernel_file_this_computer_lacks_stops_it_before_anything_is_sent(self):
        fake = self.fake()
        asset = self.made()
        fake.ssh = mock.Mock()
        with (
            mock.patch.object(Fake, "installed_running", return_value=True),
            self.assertRaisesRegex(ValueError, "no kernel file Image.gz"),
        ):
            fake.stage_update(asset)
        fake.ssh.assert_not_called()

    def test_only_the_running_installed_system_takes_one(self):
        fake = self.fake()
        with (
            mock.patch.object(Fake, "installed_running", return_value=False),
            self.assertRaisesRegex(RuntimeError, "installed system runs"),
        ):
            fake.stage_update(self.root / "none.update.tar")


if __name__ == "__main__":
    unittest.main()

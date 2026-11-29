# SPDX-License-Identifier: Unlicense
"""overpressure's side of a headset's own systems (overpressure.maintenance), on a fake headset."""

from __future__ import annotations

import hashlib
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from overpressure import CODE, localconfig, maintenance

PROFILE = maintenance.Profile(
    stock="Maker OS",
    image_prefix="fake",
    headset_dir="devices/fake",
    build_tree=("pyproject.toml", "devices/fake/scripts"),
    installer="fake-install",
    reboot="fake-reboot",
    wipe_parts=("userdata", "metadata", "cache"),
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Fake(maintenance.Maintenance[localconfig.DeviceSettings]):
    """A headset whose commands answer from a table: the longest command start that matches."""

    profile = PROFILE

    def __init__(self, work: Path, table: dict[str, str]) -> None:
        self.work = work
        self.out = work.parent / "out"
        self.s = localconfig.DeviceSettings(adb_serial="ADB1", fastboot_serial="FB1")
        self.clock = Clock()
        self.table = table
        self.commands: list[str] = []
        self.left_stock = False

    def run(self, argv: list, timeout: float = 60, *, stdin: object = None, check: bool = True) -> str:  # noqa: ARG002  # the fake answers by command
        text = " ".join(str(a) for a in argv)
        self.commands.append(text)
        found = [k for k in self.table if k in text]
        return self.table[max(found, key=len)] if found else ""

    def until(self, name: str, seconds: float, operation):  # noqa: ANN001, ARG002  # the cycle's wait, a few tries
        for _ in range(4):
            try:
                return operation()
            except RuntimeError:
                self.clock.sleep(1)
        return operation()

    def partition_size(self, name: str) -> int:
        return {"userdata": 4096, "metadata": 1024, "cache": 2048, "boot": 8192}[name]

    def headset_folder(self) -> Path:
        return self.work.parent / "fake-headset"

    def before_leaving_stock(self) -> None:
        self.left_stock = True


class MaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "work").mkdir()

    def fake(self, answers: dict[str, str] | None = None) -> Fake:
        return Fake(self.root / "work", answers or {})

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
        with mock.patch.object(maintenance, "web", web):
            self.assertEqual(
                maintenance.unreachable(),
                ["github.com (its TLS certificate is not trusted (unable to get issuer certificate))"],
            )
        self.assertIn("Maker OS", maintenance.unanswered("Maker OS", PROFILE.host, linux=False))
        # On Linux the error points to the doctor (the host's USB access).
        self.assertIn("overpressure doctor", maintenance.unanswered("Maker OS", PROFILE.host, linux=True))
        self.assertNotIn("doctor", maintenance.unanswered("Maker OS", PROFILE.host, linux=False))

    def test_recovery_holds_the_maintenance_image_by_its_readback(self):
        fake = self.fake({"fake-install hash recovery 9": "e" * 64})
        self.assertFalse(fake.holds_dev_image())  # nothing made: nothing to compare
        (fake.work / maintenance.MAINTENANCE_IMAGE).write_bytes(b"recovery!")
        (fake.work / maintenance.MAINTENANCE_RECORD).write_text(json.dumps({"recovery_sha256": "e" * 64}))
        self.assertTrue(fake.holds_dev_image())
        (fake.work / maintenance.MAINTENANCE_RECORD).write_text(json.dumps({"recovery_sha256": "a" * 64}))
        self.assertFalse(fake.holds_dev_image())

    def test_a_partition_that_holds_the_image_is_not_written_again_and_one_from_data_is(self):
        image = self.root / "boot.img"
        image.write_bytes(b"boot image")
        sha = hashlib.sha256(b"boot image").hexdigest()
        fake = self.fake({f"fake-install hash boot {len(b'boot image')}": sha})
        fake.write_partition("boot", image, 60)
        self.assertFalse([c for c in fake.commands if "fake-install write" in c])
        record = {"bytes": 4096, "sha256": "d" * 64, "prefix_bytes": 1024, "prefix_sha256": "f" * 64, "path": "x.zst"}
        fake = self.fake({"fake-install write boot": f"written boot {'d' * 64}"})
        fake.write_partition("boot", self.root / "nowhere.img", 60, from_data=record)
        self.assertTrue(fake.commands[-1].endswith(f"--sha256 {'d' * 64} --zstd --from-data x.zst"))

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
            return table.get("adb devices", "") if text.endswith("adb devices") else ""

        fake.run = run  # ty: ignore[invalid-assignment]  # the fake's run, by the command's end
        fake.to_fastboot()
        self.assertTrue(fake.left_stock)
        self.assertIn("adb -s ADB1 reboot bootloader", " | ".join(fake.commands))


if __name__ == "__main__":
    unittest.main()

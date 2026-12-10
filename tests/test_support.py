# SPDX-License-Identifier: Unlicense
"""The logs for a bug report: the installer's records and the headset's own, this computer's identifiers masked."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from overpressure import support
from overpressure.headset import Command, Headset, Info

SERIAL = "PA8250FAKE0001"  # a made-up serial, the shape of a real one
CODE = "codeFAKE0002"  # a made-up code a headset's tools derive from its chip


class Owned(Headset):
    """A headset that adds its own files: a log, and a binary that goes in as it is."""

    info = Info("owned", "Owned headset", "SoC", "test")

    def commands(self) -> dict[str, Command]:
        """Return no commands: the bundle needs none."""
        return {}

    def support_files(self, folder: Path) -> None:
        """Add a log naming the serial and a binary."""
        (folder / "tool.log").write_text(f"adb -s {SERIAL} shell\n", encoding="utf-8")
        (folder / "blob.bin").write_bytes(b"\xff\xfe" + SERIAL.encode())

    def support_masks(self) -> dict[str, str]:
        """Name its code, and a value too short to mask."""
        return {CODE: "<code>", "ab": "<short>"}


class Broken(Owned):
    def support_files(self, folder: Path) -> None:  # noqa: ARG002  # it fails before it adds anything
        """Fail as a headset's own collection may."""
        msg = "the headset did not answer"
        raise RuntimeError(msg)


class Unlisted(Owned):
    def support_masks(self) -> dict[str, str]:
        """Fail as reading the headset's identity may."""
        msg = "no identity record"
        raise OSError(msg)


class AboutTests(unittest.TestCase):
    def test_the_headsets_version_a_previews_with_its_commits_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "devices" / "phoenix"
            folder.mkdir(parents=True)
            (folder / "headset.json").write_text(
                '{"codename": "phoenix", "version": "2026.12.0.dev0", "api": "2.0",'
                ' "commit": "4d8f977012345678", "date": "1796298840"}',
                encoding="utf-8",
            )
            self.assertEqual(support.headset_version("phoenix", root), "2026.12.0.dev202612031154, commit 4d8f97701234")
            (folder / "headset.json").write_text(
                '{"version": "2026.12.0b3", "commit": "$Format:%H$"}', encoding="utf-8"
            )
            self.assertEqual(support.headset_version("phoenix", root), "2026.12.0b3")


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.records = self.folder / "out" / "install"
        logs = self.records / "owned"
        (logs / "restore").mkdir(parents=True)
        (logs / "stage-abl.log").write_text(f"timed out: adb: device '{SERIAL}' not found\n", encoding="utf-8")
        (logs / "restore" / "state.json").write_text('{"schema": 1, "tasks": {}}', encoding="utf-8")
        (self.records / "lock").write_text("", encoding="utf-8")
        self.env = self.folder / ".env"
        self.env.write_text(
            f"PICO4_ADB_SERIAL={SERIAL}\nPICO4_FASTBOOT_SERIAL=\nPICO4_FIRMWARE=5.13.7\n", encoding="utf-8"
        )
        self.target = self.folder / "logs.zip"

    def bundle(self, headset: Headset) -> zipfile.ZipFile:
        support.bundle(headset, self.target, root=self.folder, records=self.records, env=self.env, environ={})
        return zipfile.ZipFile(self.target)

    def test_the_installer_s_records_and_the_headset_s_own_files_are_in_it(self):
        with self.bundle(Owned()) as archive:
            names = archive.namelist()
        self.assertEqual(
            names,
            [
                "about.txt",
                "headset/blob.bin",
                "headset/tool.log",
                "installer/restore/state.json",
                "installer/stage-abl.log",
            ],
        )

    def test_serials_and_the_home_folder_are_masked_in_text_and_a_binary_goes_in_as_it_is(self):
        home = str(Path.home())
        log = self.records / "owned" / "stage-abl.log"
        log.write_text(log.read_text(encoding="utf-8") + f"backup in {home}/overpressure/backup\n", encoding="utf-8")
        with self.bundle(Owned()) as archive:
            text = archive.read("installer/stage-abl.log").decode()
            own = archive.read("headset/tool.log").decode()
            blob = archive.read("headset/blob.bin")
        self.assertNotIn(SERIAL, text + own)
        self.assertIn(f"device '{support.SERIAL}' not found", text)
        self.assertIn(f"backup in {support.HOME}/overpressure/backup", text)
        self.assertIn(SERIAL.encode(), blob)  # a headset's own binary bundle masks itself

    def test_what_the_headset_names_is_masked_in_every_text_file(self):
        log = self.records / "owned" / "unlock.log"
        log.write_bytes(f">> fastboot -s {SERIAL} oem {CODE} unlock\nab\n".encode())  # LF on every host
        with self.bundle(Owned()) as archive:
            text = archive.read("installer/unlock.log").decode()
        self.assertEqual(text, f">> fastboot -s {support.SERIAL} oem <code> unlock\nab\n")  # "ab": too short

    def test_the_logs_of_the_evidence_folders_the_logs_name_are_in_it_masked(self):
        # A stopped cycle names its evidence; why it stopped is only in the log of the program it ran there.
        cycle = self.folder / "out" / "cycle-20261206-223335"
        (cycle / "restore-all" / "images").mkdir(parents=True)
        (cycle / "restore-all.log").write_text(f"Serial Number: {SERIAL}\nerror: names no serial\n", encoding="utf-8")
        (cycle / "restore-all" / "progress.json").write_text("{}", encoding="utf-8")
        (cycle / "restore-all" / "images" / "boot.img").write_bytes(b"\0" * 16)  # an image: never in it
        (cycle / "huge.log").write_bytes(b"x" * (support.EVIDENCE_BYTES + 1))
        elsewhere = self.folder / "private"
        elsewhere.mkdir()
        (elsewhere / "notes.txt").write_text("not the installer's", encoding="utf-8")
        log = self.records / "owned" / "restore" / "restore-all.log"
        log.write_text(
            f"STOPPED: python3 failed (1); see restore-all.log\nevidence: {cycle}\nevidence: {elsewhere}\n"
            f"evidence: {self.folder / 'out' / 'gone'}\n",
            encoding="utf-8",
        )
        with self.bundle(Owned()) as archive:
            names = archive.namelist()
            text = archive.read("evidence/cycle-20261206-223335/restore-all.log").decode()
        self.assertEqual(  # no image, no huge log, nothing from a folder outside out/
            {n for n in names if n.startswith("evidence/")},
            {
                "evidence/cycle-20261206-223335/restore-all.log",
                "evidence/cycle-20261206-223335/restore-all/progress.json",
            },
        )
        self.assertNotIn(SERIAL, text)
        self.assertIn("error: names no serial", text)

    def test_the_headset_s_identifiers_failing_saves_the_logs_and_says_they_are_not_masked(self):
        with self.bundle(Unlisted()) as archive:
            names = archive.namelist()
            note = archive.read("unmasked.txt").decode()
            text = archive.read("installer/stage-abl.log").decode()
        self.assertIn("headset/tool.log", names)
        self.assertIn("not masked: no identity record", note)
        self.assertNotIn(SERIAL, text)  # the serials still are

    def test_a_short_or_empty_serial_setting_masks_nothing(self):
        found = support.identifiers(self.env, {"PICO4_EDL_SERIAL": "1a2b"})
        self.assertNotIn("", found)
        self.assertNotIn("1a2b", found)
        self.assertNotIn("5.13.7", found)  # not a serial setting

    def test_the_headset_s_own_files_failing_leaves_the_installer_s(self):
        with self.bundle(Broken()) as archive:
            names = archive.namelist()
            error = archive.read("headset/error.txt").decode()
        self.assertIn("installer/stage-abl.log", names)
        self.assertIn("the headset did not answer", error)

    def test_the_command_lists_what_it_saved_and_ends_with_where(self):
        out = io.StringIO()
        with (
            mock.patch.object(support, "bundle", return_value=["about.txt", "installer/stage-abl.log"]),
            redirect_stdout(out),
        ):
            self.assertEqual(support.main(Owned(), [str(self.folder / "logs")]), 0)
        lines = out.getvalue().splitlines()
        self.assertIn("  installer/stage-abl.log", lines)
        self.assertEqual(lines[-1], f"Saved to {self.folder / 'logs.zip'}")


if __name__ == "__main__":
    unittest.main()

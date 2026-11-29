# SPDX-License-Identifier: Unlicense
"""overpressure.localconfig: .env, a headset's key prefix, and the settings every Qualcomm Android headset has."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from overpressure import localconfig, tools


@dataclass
class Example(localconfig.DeviceSettings):
    PREFIX = "EXAMPLE_"

    firmware: str = "1.0"


class DeviceSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = mock.patch.object(tools, "CACHE", self.root / "tools-cache")  # no fetched tools
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_headsets_keys_and_defaults(self):
        env = self.root / ".env"
        env.write_text("EXAMPLE_ADB_SERIAL=A1\nEXAMPLE_EDL=tools/edl-ng\nOTHER_ADB_SERIAL=B2\nEXAMPLE_FIRMWARE=2.0\n")
        s = localconfig.load(Example, env, {"EXAMPLE_FASTBOOT_SERIAL": "F1"})
        self.assertEqual((s.adb_serial, s.fastboot_serial, s.edl_serial, s.firmware), ("A1", "F1", "", "2.0"))
        self.assertEqual(s.key("edl_serial"), "EXAMPLE_EDL_SERIAL")
        self.assertEqual(
            (s.identity, s.backup, s.loader), ("backup/device.json", "backup/stock", "assets/firehose.elf")
        )
        self.assertEqual(s.edl_program(), localconfig.ROOT / "tools/edl-ng")
        with self.assertRaisesRegex(ValueError, "not recorded EXAMPLE_EDL_SERIAL yet"):
            s.require("adb_serial", "edl_serial")

    def test_an_empty_value_keeps_the_default(self):
        env = self.root / ".env"
        env.write_text("EXAMPLE_FIRMWARE=\nEXAMPLE_BACKUP=\n")
        s = localconfig.load(Example, env, {})
        self.assertEqual((s.firmware, s.backup), ("1.0", "backup/stock"))
        self.assertEqual(localconfig.load(Example, env, {"EXAMPLE_FIRMWARE": "2.0"}).firmware, "2.0")

    def test_edl_ng_and_the_ncm_python_fall_back_to_what_is_there(self):
        s = Example()
        self.assertEqual(s.edl_program(), Path("edl-ng" + localconfig.EXE))  # from PATH
        with mock.patch.object(localconfig.sys, "platform", "linux"):
            self.assertIsNone(s.ncm())  # Windows only
        with mock.patch.object(localconfig.sys, "platform", "win32"):
            with mock.patch.object(localconfig.importlib.util, "find_spec", return_value=object()):
                self.assertEqual(s.ncm(), Path(localconfig.sys.executable))  # this Python has the packages
            with mock.patch.object(localconfig.importlib.util, "find_spec", side_effect=lambda m: m != "usb" or None):
                self.assertIsNone(s.ncm())  # without pyusb
        s.ncm_python = "tools/python"
        self.assertEqual(s.ncm(), localconfig.ROOT / "tools/python")

    def test_parse_skips_comments_and_strips_quotes(self):
        values = localconfig.parse(
            "# headset\nEXAMPLE_ADB_SERIAL=ABC  # the ADB serial\n\n"
            "EXAMPLE_EDL='C:/tools/edl ng/edl-ng.exe'\nEXAMPLE_FIRMWARE=\"2.0\"\n"
        )
        self.assertEqual(
            values,
            {"EXAMPLE_ADB_SERIAL": "ABC", "EXAMPLE_EDL": "C:/tools/edl ng/edl-ng.exe", "EXAMPLE_FIRMWARE": "2.0"},
        )
        with self.assertRaisesRegex(ValueError, "line 1"):
            localconfig.parse("no assignment\n")

    def test_the_environment_overrides_the_file_and_paths_are_rooted(self):
        env = self.root / ".env"
        env.write_text("EXAMPLE_ADB_SERIAL=FILE\nEXAMPLE_BACKUP=backup/stock-1\n", encoding="utf-8")
        s = localconfig.load(Example, env, {"EXAMPLE_ADB_SERIAL": "ENV"})
        self.assertEqual(s.adb_serial, "ENV")
        self.assertEqual(s.path("backup"), localconfig.ROOT / "backup/stock-1")
        self.assertEqual(s.tool("adb"), "adb")  # none fetched: from PATH
        s.platform_tools = "/opt/platform-tools"
        self.assertEqual(Path(s.tool("fastboot")), Path("/opt/platform-tools") / ("fastboot" + localconfig.EXE))


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = self.root / ".env"
        self.example = self.root / ".env.example"
        self.example.write_text("# the serials\nEXAMPLE_ADB_SERIAL=\n\n# the firmware\nEXAMPLE_FIRMWARE=1.0\n")

    def test_a_missing_env_starts_from_the_example(self):
        localconfig.update({"EXAMPLE_ADB_SERIAL": "A1"}, self.env, self.example)
        self.assertEqual(
            self.env.read_text(), "# the serials\nEXAMPLE_ADB_SERIAL=A1\n\n# the firmware\nEXAMPLE_FIRMWARE=1.0\n"
        )
        self.assertEqual(localconfig.load(Example, self.env, {}).adb_serial, "A1")

    def test_other_lines_stay_duplicates_go_and_new_keys_are_added(self):
        kept = b"OTHER=1  # kept\r\n# EXAMPLE_EDL_SERIAL=commented\r\n"
        self.env.write_bytes(b"# mine\r\nEXAMPLE_ADB_SERIAL=old\r\n" + kept + b"EXAMPLE_ADB_SERIAL=dup\r\n")
        localconfig.update({"EXAMPLE_ADB_SERIAL": "A2", "EXAMPLE_EDL_SERIAL": "E1"}, self.env, self.example)
        self.assertEqual(
            self.env.read_bytes(), b"# mine\r\nEXAMPLE_ADB_SERIAL=A2\r\n" + kept + b"EXAMPLE_EDL_SERIAL=E1\r\n"
        )

    def test_values_are_quoted_when_they_would_not_survive_bare(self):
        values = {"EXAMPLE_BACKUP": "backup/my stock #1", "EXAMPLE_EDL": " padded", "EXAMPLE_LOADER": "'quoted'"}
        localconfig.update(values, self.env, self.example)
        self.assertEqual({k: v for k, v in localconfig.parse(self.env.read_text()).items() if k in values}, values)
        with self.assertRaisesRegex(ValueError, "one line"):
            localconfig.update({"EXAMPLE_EDL": "a\nb"}, self.env, self.example)
        with self.assertRaisesRegex(ValueError, "both kinds"):
            localconfig.update({"EXAMPLE_EDL": "a \"b\" 'c' "}, self.env, self.example)

    def test_a_hard_link_stays_one_file(self):
        self.env.write_text("EXAMPLE_ADB_SERIAL=\n")
        link = self.root / "linked.env"
        try:
            link.hardlink_to(self.env)
        except OSError:  # a file system without hard links
            self.skipTest("no hard links here")
        localconfig.update({"EXAMPLE_ADB_SERIAL": "A3"}, self.env, self.example)
        self.assertEqual(link.read_text(), "EXAMPLE_ADB_SERIAL=A3\n")


class StoreTests(unittest.TestCase):
    """The records, the owner's settings and a developer's overrides, each over the one before."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = mock.patch.object(localconfig, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_layers(self):
        self.assertEqual(localconfig.load(Example, environ={}).adb_serial, "")
        localconfig.update({"EXAMPLE_ADB_SERIAL": "A1", "EXAMPLE_SSH_PUBLIC_KEY": "me.pub"})  # as the installer
        self.assertEqual(localconfig.records(), {"EXAMPLE_ADB_SERIAL": "A1"})
        self.assertEqual(localconfig.owner_settings(), {"ssh_public_key": "me.pub"})  # the owner's, any headset's
        s = localconfig.load(Example, environ={})
        self.assertEqual((s.adb_serial, s.ssh_public_key), ("A1", "me.pub"))
        self.assertFalse((self.root / ".env").exists())  # nothing writes a .env
        # A developer's .env, then the environment, over both.
        (self.root / ".env").write_text("EXAMPLE_ADB_SERIAL=DEV\n", encoding="utf-8")
        self.assertEqual(localconfig.load(Example, environ={}).adb_serial, "DEV")
        self.assertEqual(localconfig.load(Example, environ={"EXAMPLE_ADB_SERIAL": "ENV"}).adb_serial, "ENV")

    def test_a_record_never_says_where_a_program_comes_from(self):
        localconfig.record({"EXAMPLE_EDL": "cache/edl-ng/edl-ng.exe", "EXAMPLE_FIRMWARE": "2.0"})
        s = localconfig.load(Example, environ={})
        self.assertEqual((s.edl, s.firmware), ("", "2.0"))
        with self.assertRaisesRegex(ValueError, "one line"):
            localconfig.record({"EXAMPLE_ADB_SERIAL": "a\nb"})

    def test_an_earlier_env_is_migrated_once_and_kept(self):
        env = self.root / ".env"
        env.write_text(
            "# mine\nEXAMPLE_ADB_SERIAL=A1\nEXAMPLE_EDL=cache/edl-ng/edl-ng.exe\nEXAMPLE_FIRMWARE=\n"
            "EXAMPLE_SSH_PUBLIC_KEY=me.pub\nOVERPRESSURE_PRIVATE_WORDS=x\n",
            encoding="utf-8",
        )
        localconfig.record({"EXAMPLE_EDL_SERIAL": "E1"})
        kept = localconfig.retire()
        self.assertEqual(kept, self.root / ".env.old")
        self.assertFalse(env.exists())
        self.assertEqual(localconfig.records(), {"EXAMPLE_ADB_SERIAL": "A1", "EXAMPLE_EDL_SERIAL": "E1"})
        self.assertEqual(localconfig.owner_settings(), {"ssh_public_key": "me.pub"})
        self.assertIsNone(localconfig.retire())  # once
        env.write_text("EXAMPLE_ADB_SERIAL=A2\n", encoding="utf-8")
        self.assertEqual(localconfig.retire(), self.root / ".env.old.2")
        self.assertEqual(localconfig.records()["EXAMPLE_ADB_SERIAL"], "A1")  # what is recorded stays

    def test_a_checkouts_env_is_the_developers(self):
        (self.root / ".git").mkdir()
        (self.root / ".env").write_text("EXAMPLE_ADB_SERIAL=DEV\n", encoding="utf-8")
        self.assertIsNone(localconfig.retire())
        self.assertTrue((self.root / ".env").exists())
        self.assertEqual(localconfig.records(), {})


if __name__ == "__main__":
    unittest.main()


@dataclass
class Own(localconfig.DeviceSettings):
    PREFIX = "OWN_"
    CODENAME = "own"

    engineering_abl: str = "assets/engineering-abl.elf"


class OwnFolderTests(unittest.TestCase):
    """A headset's own folders under backup/ and assets/ (CODENAME), and the move into them from the shared ones."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = mock.patch.object(localconfig, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, *names: str) -> None:
        for name in names:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(name, encoding="utf-8")

    def test_the_defaults_are_in_its_own_folders(self):
        s = Own()
        self.assertEqual(
            (s.backup, s.identity, s.loader, s.engineering_abl),
            ("backup/own/stock", "backup/own/device.json", "assets/own/firehose.elf", "assets/own/engineering-abl.elf"),
        )
        self.assertEqual(Example().backup, "backup/stock")  # a headset without a codename: the shared places
        self.assertEqual(localconfig.own_place("backup/own/stock", "own"), "backup/own/stock")
        self.assertEqual(localconfig.own_place("out/dev", "own"), "out/dev")
        self.assertEqual(localconfig.own_place("C:/data/backup", "own"), "C:/data/backup")

    def test_the_move_and_the_records_that_name_a_moved_place(self):
        self.put(
            "backup/stock/manifest.json",
            "backup/stock-2/unfinished.json",
            "backup/device.json",
            "backup/device-2.json",
            "backup/other/device.json",  # another headset's own folder
            "backup/MOVED.txt",
            "assets/firehose.elf",
            "assets/engineering-abl.elf",
            "assets/stock-slam-1/x",
        )
        localconfig.record(
            {"OWN_BACKUP": "backup/stock-2", "OWN_IDENTITY": "backup/device-2.json", "X_BACKUP": "backup/x"}
        )
        moved = localconfig.take_over(Own)
        self.assertEqual(
            sorted(moved),
            [
                "assets/engineering-abl.elf",
                "assets/firehose.elf",
                "backup/device-2.json",
                "backup/device.json",
                "backup/stock",
                "backup/stock-2",
            ],
        )
        for name in ("backup/other/device.json", "backup/MOVED.txt", "assets/stock-slam-1/x"):
            self.assertTrue((self.root / name).is_file(), name)
        self.assertEqual(
            localconfig.records(),
            {"OWN_BACKUP": "backup/own/stock-2", "OWN_IDENTITY": "backup/own/device-2.json", "X_BACKUP": "backup/x"},
        )
        s = localconfig.load(Own, environ={})
        self.assertEqual((s.backup, s.identity), ("backup/own/stock-2", "backup/own/device-2.json"))
        self.assertEqual(localconfig.take_over(Own), [])  # once
        self.assertEqual(localconfig.take_over(Example), [])  # a headset without a codename moves nothing

    def test_nothing_there_is_replaced_and_a_file_not_moved_is_found_where_it_is(self):
        self.put("backup/stock/manifest.json", "backup/own/stock/manifest.json", "assets/firehose.elf")
        with mock.patch.object(Path, "rename", side_effect=PermissionError("in use")):
            self.assertEqual(localconfig.take_over(Own), [])
        self.assertTrue((self.root / "backup/stock/manifest.json").is_file())
        s = localconfig.load(Own, environ={})
        self.assertEqual((s.backup, s.loader), ("backup/own/stock", "assets/firehose.elf"))  # each where it is
        # A developer's .env naming the shared place finds the file once it moved.
        (self.root / ".env").write_text("OWN_LOADER=assets/firehose.elf\n", encoding="utf-8")
        localconfig.take_over(Own)
        self.assertEqual(localconfig.load(Own, environ={}).loader, "assets/own/firehose.elf")

    def test_a_development_checkout_moves_only_when_asked(self):
        from overpressure import headset  # noqa: PLC0415  # only here

        calls = []
        fake = mock.Mock(settle_files=lambda: calls.append("moved"))
        registry = headset.Registry({"own": fake})
        with mock.patch.object(headset, "REPO", self.root):
            headset.settle(registry)
            (self.root / ".git").mkdir()
            headset.settle(registry)  # a checkout's tests run the command line: its files stay
            headset.settle(registry, checkout=True)  # overpressure settle
        self.assertEqual(calls, ["moved", "moved"])

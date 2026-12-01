# SPDX-License-Identifier: Unlicense
"""overpressure's command lines for a headset (devcli, devicecli) and its adb and EDL steps (edl), on fakes."""

from __future__ import annotations

import argparse
import unittest
from pathlib import Path
from unittest import mock

from overpressure import devcli, devicecli, edl, localconfig, recovery


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Dev(devcli.DevCommands):
    def __init__(self) -> None:
        self.client = mock.Mock()

    def make(self):  # the fake client
        return self.client


class DevCommandsTests(unittest.TestCase):
    def test_each_command_runs_its_method(self):
        commands = Dev()
        self.assertEqual(commands.main(["recovery"]), 0)
        commands.client.recovery.assert_called_once_with()
        self.assertEqual(commands.main(["install"]), 0)
        commands.client.install.assert_called_once_with(
            format_data=False, boot=None, packages=None, send_downloads=True, only="", flavour=""
        )
        commands.client.install.reset_mock()
        self.assertEqual(commands.main(["install", "--download-on-headset"]), 0)
        self.assertFalse(commands.client.install.call_args.kwargs["send_downloads"])
        # Each half on its own (1.17): the build into super, then the rest and its start.
        for half in (recovery.BUILD_ONLY, recovery.START_ONLY):
            self.assertEqual(commands.main(["install", "--only", half]), 0)
            self.assertEqual(commands.client.install.call_args.kwargs["only"], half)
        self.assertEqual(commands.main(["restore", "--only", "data"]), 0)
        commands.client.restore.assert_called_once_with(installed=False, only="data", debug_start=False)
        commands.client.normal.side_effect = RuntimeError("no headset")
        with mock.patch("sys.stderr"):
            self.assertEqual(commands.main(["normal"]), 1)


class DeviceCommandsTests(unittest.TestCase):
    def test_a_write_needs_the_saved_serial_and_the_generic_commands_are_there(self):
        identity = {"serial": "ABC"}
        devicecli.confirm(argparse.Namespace(execute=False, confirm_device=None), identity)  # a preview
        with self.assertRaisesRegex(ValueError, "confirm-device"):
            devicecli.confirm(argparse.Namespace(execute=True, confirm_device="XYZ"), identity)
        usage = devicecli.DeviceCommands().parser().format_usage()
        for command in ("probe", "verify-backup", "backup", "stage", "restore-all"):
            self.assertIn(command, usage)


class QualcommTests(unittest.TestCase):
    def test_an_empty_adb_list_counts_only_after_a_few_seconds(self):
        answers = iter(["List of devices attached\n", "List of devices attached\nABC\tdevice\n"])
        clock = Clock()
        headset = edl.QualcommHeadset(localconfig.DeviceSettings(), Path(), lambda *_a, **_k: next(answers), clock)
        self.assertEqual(headset.adb_devices(), ["ABC"])
        self.assertEqual(clock.now, 1)


if __name__ == "__main__":
    unittest.main()

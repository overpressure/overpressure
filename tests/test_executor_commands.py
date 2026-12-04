# SPDX-License-Identifier: Unlicense
"""overpressure's dev command line (devcli), on a fake client."""

from __future__ import annotations

import unittest
from unittest import mock

from overpressure import devcli, recovery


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


if __name__ == "__main__":
    unittest.main()

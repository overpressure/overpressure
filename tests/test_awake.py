# SPDX-License-Identifier: Unlicense
"""Keeping the computer awake while a command touches the headset, on each system, with fakes."""

from __future__ import annotations

import io
import subprocess
import unittest

from overpressure import awake


class Holder:
    """A fake holder process: refused ones end at once, a holding one runs until it is ended."""

    def __init__(self, argv: list[str], *, refused: bool) -> None:
        self.argv = argv
        self.refused = refused
        self.ended = False

    def wait(self, timeout: float | None = None) -> int:
        if self.refused or self.ended:
            return 1
        raise subprocess.TimeoutExpired(self.argv, timeout or 0)

    def terminate(self) -> None:
        self.ended = True


class AwakeTests(unittest.TestCase):
    def test_windows_holds_the_system_on_this_thread_and_clears_it_at_the_end(self):
        calls: list[int] = []
        out = io.StringIO()
        with awake.keep_awake("win32", out=out, set_state=lambda flags: calls.append(flags) or 1) as held:
            self.assertTrue(held)
            self.assertEqual(calls, [awake.ES_CONTINUOUS | awake.ES_SYSTEM_REQUIRED])
        self.assertEqual(calls[-1], awake.ES_CONTINUOUS)  # cleared
        self.assertEqual(out.getvalue(), "")
        # Refused: the run goes on, with a warning.
        with awake.keep_awake("win32", out=out, set_state=lambda _flags: 0) as held:
            self.assertFalse(held)
        self.assertIn("may sleep", out.getvalue())

    def test_linux_blocks_sleep_idle_and_the_lid_while_this_process_runs(self):
        started: list[Holder] = []

        def popen(argv: list[str], **_kwargs: object) -> Holder:
            # polkit refuses the lid switch here: the second holder, without it, holds.
            started.append(Holder(argv, refused="handle-lid-switch" in " ".join(argv)))
            return started[-1]

        which = lambda name: f"/usr/bin/{name}"  # noqa: E731  # the fake's lookup
        with awake.keep_awake("linux", out=io.StringIO(), which=which, popen=popen) as held:  # ty: ignore[invalid-argument-type]  # the fake process
            self.assertTrue(held)
        first, second = (h.argv for h in started)
        self.assertEqual(first[:2], ["/usr/bin/systemd-inhibit", "--what=sleep:idle:handle-lid-switch"])
        self.assertIn("--mode=block", first)
        self.assertEqual(second[1], "--what=sleep:idle")
        self.assertEqual(second[-4:-2], ["/usr/bin/tail", second[-3]])  # tail --pid=PID: ends with this process
        self.assertTrue(second[-3].startswith("--pid="))
        self.assertTrue(started[1].ended)  # released at the end

    def test_macos_runs_caffeinate_for_this_process(self):
        argvs = awake.holder_argv("darwin", 42, which=lambda name: f"/usr/bin/{name}")
        self.assertEqual(argvs, [["/usr/bin/caffeinate", "-i", "-w", "42"]])

    def test_without_a_way_to_hold_it_the_run_goes_on_and_says_so(self):
        out = io.StringIO()
        with awake.keep_awake("linux", out=out, which=lambda _name: None) as held:
            self.assertFalse(held)
        self.assertIn("no systemd-inhibit", out.getvalue())
        out = io.StringIO()
        refused = lambda argv, **_k: Holder(argv, refused=True)  # noqa: E731  # every holder refused
        with awake.keep_awake("darwin", out=out, which=lambda n: n, popen=refused) as held:  # ty: ignore[invalid-argument-type]  # the fake process
            self.assertFalse(held)
        self.assertIn("no caffeinate", out.getvalue())


if __name__ == "__main__":
    unittest.main()

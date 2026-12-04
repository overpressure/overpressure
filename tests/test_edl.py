# SPDX-License-Identifier: Unlicense
"""A Qualcomm Android headset's adb and EDL steps (overpressure.edl), on a fake headset behind fake tools."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

from overpressure import edl, localconfig, qualcomm

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The fake headset's SoC ID, as its identity record holds it, and its maker's system's build fingerprint.
SOC = 1234567
FINGERPRINT = "Maker/fake/device:1/1.0/test:user/dev-keys"
#: What edl-ng shows of a session that met the Firehose loader of an earlier one: no serial.
FIREHOSE = "[INFO]  Detected device mode: Firehose\n--- Partitions LUN 0 ---"
NO_MODE = "[ERROR] Cannot proceed: Device mode is Unknown or could not be determined.\n"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Headset(edl.QualcommHeadset[localconfig.DeviceSettings]):
    """A headset whose maker's system is Maker OS, and which asks it before leaving it (a headset's own wait)."""

    STOCK = "Maker OS"

    def before_leaving_stock(self) -> None:
        """Ask the maker's system whether it may be left."""
        self.run([self.s.tool("adb"), "-s", self.s.adb_serial, "shell", "getprop fake.ready"], 30)


class EdlTests(unittest.TestCase):
    """The fake headset: in its maker's system (adb) or in EDL mode, its EDL sessions answering as set."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "evidence"
        self.folder.mkdir()
        (self.root / "device.json").write_text(json.dumps({"schema": 1, "serial": "ADB1", "chip_id": SOC}))
        self.settings = localconfig.DeviceSettings(
            adb_serial="ADB1",
            edl_serial="EDL1",
            identity=str(self.root / "device.json"),
            backup=str(self.root / "backup"),
            loader=str(self.root / "loader.elf"),
            edl=str(self.root / "edl-ng"),
        )
        self.calls: list[list[str]] = []
        self.edl = 0  # EDL devices on USB
        self.edl_output = "Serial Number: EDL1"  # what a session's handshake names
        self.edl_outputs: list[str] = []  # the next printgpt sessions' outputs, before edl_output
        self.edl_broken: list[str] = []  # the next printgpt sessions that fail, with their logs
        self.leftovers: list[int] = []  # what a broken session's loader still sends
        self.adb_listed: dict[str, int] = {"ADB1": SOC}  # adb devices: serial -> SoC ID
        self.booted = True  # the maker's system answers sys.boot_completed with 1
        self.clock = Clock()
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def fake(
        self,
        argv: Sequence[object],
        _timeout: float = 60,
        *,
        check: bool = True,  # noqa: ARG002  # process.run's keyword
        log: Path | None = None,
    ) -> str:
        words = [Path(str(argv[0])).stem, *(str(a) for a in argv[1:])]
        self.calls.append(words)
        text = " ".join(words)
        output = ""
        if "reboot edl" in text:
            self.edl = 1
        elif "reset --mode Reset" in text:
            self.edl = 0  # it leaves EDL mode and starts its maker's system
        elif "soc0/serial_number" in text:  # one device's boot state, SoC ID and fingerprint
            chip = self.adb_listed.get(words[words.index("-s") + 1])
            output = f"{1 if self.booted else 0}\n{chip}\n{FINGERPRINT}" if chip is not None else ""
        elif words[0] == "adb" and words[-1] == "devices":
            output = "List of devices attached\n" + "".join(f"{s}\tdevice\n" for s in self.adb_listed)
        elif "getprop sys.boot_completed" in text:
            output = f"1\n{FINGERPRINT}" if self.booted else ""
        elif "printgpt" in text and self.edl_broken:
            assert log is not None
            log.write_text(self.edl_broken.pop(0))
            msg = f"edl-ng failed (1); see {log.name}"
            raise RuntimeError(msg)
        elif "printgpt" in text:
            output = self.edl_outputs.pop(0) if self.edl_outputs else self.edl_output
        if log is not None:
            log.write_text(output)
        return output

    def read_leftovers(self) -> int:
        self.calls.append(["read-leftovers"])
        return self.leftovers.pop(0) if self.leftovers else 0

    def make(self) -> Headset:
        headset = Headset(self.settings, self.folder, self.fake, self.clock, lambda: self.edl)
        headset.stale_reader = self.read_leftovers
        headset.usb_reader = lambda: True  # the device left at once
        return headset

    def texts(self) -> list[str]:
        return [" ".join(c) for c in self.calls]

    def steps(self) -> list[str]:
        names = []
        for text in self.texts():
            for marker, name in (
                ("getprop fake.ready", "leave"),
                ("reboot edl", "adb-edl"),
                ("printgpt", "identify"),
                ("reset", "edl-reset"),
                ("getprop sys.boot_completed", "stock"),
            ):
                if marker in text:
                    names.append(name)
        return names

    def test_a_stuck_session_is_drained_restarted_and_entered_afresh_through_the_stock_system(self):
        # Its restart into a fresh EDL session is left undone after a session: it restarts normally (Reset), what
        # the loader still sends is read first, and adb takes it back to EDL mode.
        cases = (
            # The Firehose loader of an earlier session still runs; edl-ng's session then names no serial.
            ("loader left running", [FIREHOSE], [], []),
            # An earlier session's readback broke: its loader still sends the rest, and edl-ng's next session
            # meets those bytes as answers ("hexadecimal value 0x00") and its writes time out.
            (
                "broke mid-transfer",
                [],
                [
                    (
                        "[ERROR] Exception: '.', hexadecimal value 0x00, is an invalid character.\n"
                        "[ERROR] Error accessing LUN 2: QUD write to \\\\.\\COM8 timed out.\n"
                    )
                ],
                [3693],
            ),
            # On Windows a read cut off in the middle leaves edl-ng no mode to find: the loader still sends the rest.
            ("no mode after a cut-off read", [], [NO_MODE], [4645470]),
        )
        for name, outputs, broken, leftovers in cases:
            with self.subTest(name):
                self.calls, self.edl = [], 1
                self.edl_outputs, self.edl_broken, self.leftovers = outputs, broken, leftovers
                self.make().identify()
                self.assertEqual(self.steps(), ["identify", "edl-reset", "stock", "leave", "adb-edl", "identify"])
                texts = self.texts()
                restart = next(i for i, t in enumerate(texts) if "--mode Reset" in t)
                self.assertLess(texts.index("read-leftovers"), restart)

    def test_a_first_session_too_early_runs_again_before_anything_is_freed(self):
        # Windows, right after the headset appeared: the serial port busy, the handshake getting EndImageTx; the
        # next session answers without a restart.
        self.edl = 1
        self.edl_broken = [
            (
                "[ERROR] CreateFile(COM5) failed with Win32 error 170\n"
                "[ERROR] Handshake failed: Expected Sahara HELLO, received EndImageTx\n"
            )
        ]
        self.make().identify()
        self.assertEqual(self.steps(), ["identify", "identify"])

    def test_a_device_that_takes_no_restart_needs_the_power_button(self):
        # No loader runs (the greeting has passed): the restart cannot be sent either.
        self.edl = 1
        self.edl_broken = [NO_MODE]
        headset = self.make()
        real = headset.run

        def no_restart(argv: Sequence[object], timeout: float = 60, **kwargs: object) -> str:
            if "reset" in [str(a) for a in argv]:
                msg = "edl-ng failed (1); see edl-free.log"
                raise RuntimeError(msg)
            return real(argv, timeout, **kwargs)

        headset.run = no_restart  # the fake in the runner's place
        with self.assertRaises(RuntimeError) as caught:
            headset.identify()
        self.assertIn(qualcomm.NO_ANSWER, str(caught.exception))
        self.assertIn(Headset.EDL_RESTART, str(caught.exception))
        self.assertEqual(self.steps(), ["identify"])  # no other session

    def test_any_other_failure_of_the_first_session_stops_the_step(self):
        self.edl = 1
        self.edl_broken = ["[ERROR] Loader file not found\n"]
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.make().identify()
        self.assertEqual(self.steps(), ["identify"])

    def test_the_pipe_is_read_after_each_power_command(self):
        # Linux: the loader carries out a reset only once its last message is read.
        self.edl = 1
        self.edl_outputs = [FIREHOSE]
        headset = self.make()
        reads: list[str] = []
        headset.usb_reader = lambda: reads.append(self.steps()[-1]) is None  # read once; the device then left
        headset.identify()
        headset.reset_to_stock("reset-final")
        self.assertEqual(reads, ["edl-reset", "edl-reset"])  # after the restart that frees it and the final reset
        self.assertEqual(
            self.steps(), ["identify", "edl-reset", "stock", "leave", "adb-edl", "identify", "edl-reset", "stock"]
        )

    def test_a_headset_that_does_not_restart_is_not_identified_in_its_old_session(self):
        self.edl = 1
        self.edl_outputs = [FIREHOSE]
        headset = self.make()
        headset.edl_count = lambda: 1  # the restart command is sent, but the device never leaves USB
        with self.assertRaisesRegex(RuntimeError, "leave EDL mode"):
            headset.identify()
        self.assertEqual(self.steps(), ["identify", "edl-reset"])  # no second session with the old loader

    def test_a_fresh_session_of_another_headset_is_still_refused(self):
        self.edl = 1
        self.edl_outputs = [FIREHOSE]
        self.edl_output = "Serial Number: OTHER"
        with self.assertRaisesRegex(RuntimeError, "not the configured headset"):
            self.make().identify()
        self.assertEqual(self.steps()[-1], "identify")

    def test_another_edl_device_is_refused_in_the_first_session(self):
        self.edl = 1
        self.edl_output = "Serial Number: OTHER"
        with self.assertRaisesRegex(RuntimeError, "not the configured headset"):
            self.make().identify()
        self.assertEqual(self.steps(), ["identify"])  # nothing freed, nothing restarted

    def test_the_stock_system_is_found_by_the_headsets_soc_id_whatever_its_serial(self):
        # Under another bootloader the maker's system may answer with another serial.
        self.adb_listed = {"PHONE1": 7654321, "OTHER1": SOC}
        self.assertEqual(self.make().stock_booted(), FINGERPRINT)
        asked = [w[w.index("-s") + 1] for w in self.calls if "soc0/serial_number" in " ".join(w)]
        self.assertEqual(asked, ["PHONE1", "OTHER1"])  # the phone answered with another SoC ID: not the headset

    def test_another_android_device_is_never_taken_for_the_headset(self):
        # The headset still boots: only a phone answers adb, and it has finished booting.
        self.adb_listed = {"PHONE1": 7654321}
        with self.assertRaisesRegex(RuntimeError, "Maker OS has not finished booting"):
            self.make().stock_booted()

    def test_without_an_identity_only_the_saved_serial_counts(self):
        (self.root / "device.json").unlink()
        self.adb_listed = {"OTHER1": SOC}
        with self.assertRaisesRegex(RuntimeError, "Maker OS has not finished booting"):
            self.make().stock_booted()
        self.adb_listed = {"ADB1": SOC}
        self.assertTrue(self.make().stock_booted())

    def test_a_headset_that_stays_off_after_the_reset_needs_a_hard_reset_and_nothing_is_retried(self):
        self.edl = 1
        self.booted = False  # nothing answers adb after the reset
        with self.assertRaisesRegex(RuntimeError, r"(?s)Maker OS.*no ADB or EDL device.*hard reset"):
            self.make().reset_to_stock("reset-final")
        self.assertEqual(self.steps().count("edl-reset"), 1)
        headset = self.make()
        headset.edl_count = lambda: 1
        with self.assertRaisesRegex(RuntimeError, r"\(still in EDL\): hard reset needed"):
            headset.reset_to_stock("reset-final")

    def test_the_stock_system_is_left_for_edl_only_once_the_headset_allows_it(self):
        headset = Headset(self.settings, self.folder, self.fake, self.clock, lambda: 0)
        with self.assertRaisesRegex(RuntimeError, "EDL"):  # no EDL device appears
            headset.enter_edl()
        self.assertEqual(self.steps(), ["leave", "adb-edl"])
        # The one EDL device already: neither asked nor restarted.
        self.calls.clear()
        self.edl = 1
        self.make().enter_edl()
        self.assertEqual(self.calls, [])

    def test_an_empty_adb_list_counts_only_after_a_few_seconds(self):
        # A new adb server (the fastboot check stopped the last one) lists no device in its first moments.
        answers = iter(["List of devices attached\n", "List of devices attached\nABC\tdevice\n"])
        headset = edl.QualcommHeadset(localconfig.DeviceSettings(), Path(), lambda *_a, **_k: next(answers), self.clock)
        self.assertEqual(headset.adb_devices(), ["ABC"])
        self.assertEqual(self.clock.now, 1)

    def test_a_stale_edl_session_fails_in_plain_words(self):
        def stale(argv: Sequence[object], _timeout: float = 60, *, log: Path | None = None, **_kwargs: object) -> str:
            # edl-ng's output goes to its log; process.run's error then only names the log.
            assert log is not None
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(f"Passive read timed out\n{NO_MODE}")
            msg = f"{Path(str(argv[0])).name} failed (1); see {log.name}"
            raise RuntimeError(msg)

        headset = Headset(self.settings, self.folder, stale, self.clock, lambda: 1)
        with self.assertRaises(RuntimeError) as caught:
            headset.edl("read-part", "boot", "boot.bin", log="boot-readback")
        self.assertIn(qualcomm.NO_ANSWER, str(caught.exception))
        self.assertIn(Headset.EDL_RESTART, str(caught.exception))

        def broken(_argv: Sequence[object], _timeout: float = 60, **_kwargs: object) -> str:
            msg = "edl-ng failed (2); see other.log"
            raise RuntimeError(msg)

        headset = Headset(self.settings, self.folder, broken, self.clock, lambda: 1)
        with self.assertRaisesRegex(RuntimeError, r"failed \(2\)"):  # any other failure stays as it was
            headset.edl("read-part", "boot", "boot.bin", log="other")


if __name__ == "__main__":
    unittest.main()

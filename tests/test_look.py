# SPDX-License-Identifier: Unlicense
"""overpressure's look at a headset on USB (overpressure.look), on fakes for the bus, the port and the programs."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

from overpressure import headset as headsets
from overpressure import localconfig, look, tools
from overpressure.headset import Found
from overpressure.recovery import INSTALLED
from overpressure.usbaccess import UsbMode

EDL = UsbMode("EDL", "05c6", "9008")
FASTBOOT = UsbMode("fastboot", "18d1", "d00d")
ADB = UsbMode("Maker OS with USB debugging", "1234", "0001")
MAKER_OFF = UsbMode("Maker OS without USB debugging", "1234", "0002")
MODES = (ADB, FASTBOOT, EDL)


def ids(mode: UsbMode) -> tuple[int, int]:
    """Return @p mode's vendor and product as numbers."""
    return int(mode.vendor, 16), int(mode.product, 16)


@dataclass
class Maker(look.Look):
    """A headset's look whose maker's system and bootloader answer as told; what the look asked is kept in order."""

    STOCK_WITHOUT_DEBUGGING = MAKER_OFF
    TURN_ON_DEBUGGING = "Turn on USB debugging in Maker OS's settings, then look again."
    STOCK = "Maker OS"

    maker: Found | None = None
    loader: Found | None = None
    asked: list[str] = field(default_factory=list)

    def maker_system(self) -> Found | None:
        """Return the maker's system as told."""
        self.asked.append("maker")
        return self.maker

    def bootloader(self) -> Found | None:
        """Return the bootloader as told."""
        self.asked.append("bootloader")
        return self.loader


class Fakes:
    """The SSH answer, the bus's devices and the SSH port; what ran and how often the listing was read are kept."""

    def __init__(self) -> None:
        self.answer = ""
        self.bus: dict[tuple[int, int], int] = {}
        self.port = False
        self.ran: list[list[str]] = []
        self.listings = 0

    def run(self, argv: list, _timeout: float = 0, **_kw: object) -> str:
        self.ran.append([str(w) for w in argv])
        return self.answer

    def count(self, vendor: int, product: int) -> int | None:
        return self.bus.get((vendor, product), 0)

    def listed(self) -> list[tuple[int, int]]:
        self.listings += 1
        return [key for key, n in self.bus.items() for _ in range(n)]


class LookTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        (self.work / "id_ed25519").write_text("key", encoding="utf-8")  # this computer's key: the look logs in

    def at(self, answer: str = "", *, port: bool = True, on_bus: tuple[UsbMode, ...] = ()) -> look.Look:
        found = {ids(m) for m in on_bus}
        return look.Look(
            localconfig.DeviceSettings(),
            self.work,
            self.work / "install",
            "fake",
            runner=lambda *_a, **_k: answer,
            port_open=lambda *_: port,
            bus=lambda vendor, product: int((vendor, product) in found),
            listing=None,
        )

    def test_our_own_system_answers_as_the_recovery_or_the_installed_system(self):
        found = self.at(f"{look.ANSWERED}\noverpressure-init\nrecovery\n80").own_system()
        assert found is not None
        self.assertEqual(found.facts, (("Running", "overpressure's recovery"), ("Battery", "80 %")))
        self.assertEqual(found.workflows, ("install", "restore"))
        (self.work / "installed.json").write_text("{}")
        found = self.at(f"{look.ANSWERED}\nsystemd\nboot\n55").own_system()
        assert found is not None
        self.assertEqual(found.facts[0], ("Running", "Installed system"))
        self.assertEqual(found.facts[-1], ("Installed by", "This computer"))
        self.assertEqual(found.workflows, ("upgrade", "check", "restore"))
        # It refuses this computer's key: another computer's install, only the way back fits.
        found = self.at("Permission denied (publickey).").own_system()
        assert found is not None
        self.assertEqual((found.workflows, found.note), (("restore",), look.NO_KEY))
        self.assertIsNone(self.at(port=False).own_system())

    def test_a_branchs_install_shows_its_commit_beside_the_branch_name(self):
        answer = f"{look.ANSWERED}\nsystemd\nboot\n55\ncommit=b1e3c14d2c54aa"
        for release, version in (
            ("feat/phoenix-next da27a276abae1923", "feat/phoenix-next b1e3c14"),  # as the hero shows the support's
            ("2026.11.0b1 e2faacb67981b872", "2026.11.0b1"),  # a release's version says enough
        ):
            with mock.patch.object(look.install, "installed_release", return_value=release):
                found = self.at(answer).own_system()
            assert found is not None
            self.assertEqual(found.version, version)
            self.assertNotIn("Built from", dict(found.facts))  # no fact of its own
        # overpressure's recovery was built from nothing of the kind.
        with mock.patch.object(look.install, "installed_release", return_value="feat/phoenix-next da27a276"):
            recovery = f"{look.ANSWERED}\noverpressure-init\nrecovery\n80\ncommit=b1e3c14"
            found = self.at(recovery).own_system()
        assert found is not None
        self.assertEqual(found.version, "feat/phoenix-next")

    def test_edl_mode_and_nothing_at_all(self):
        found = self.at(on_bus=(EDL,)).found((FASTBOOT,), EDL)
        self.assertEqual((found.state, found.workflows), (headsets.EDL, ("restore",)))
        self.assertEqual(self.at(port=False).found((FASTBOOT,), EDL).state, headsets.ABSENT)
        self.assertEqual(self.at(port=False, on_bus=(FASTBOOT,)).found((FASTBOOT,), EDL).state, headsets.UNKNOWN)


class OrderTests(unittest.TestCase):
    """The look's order: the bus first, then the bootloader, the maker's system and our own as the bus says."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        (self.work / "id_ed25519").write_text("key", encoding="utf-8")  # this computer's key: the look logs in
        self.fakes = Fakes()
        # A fresh computer: no fetched tools; a fetch is recorded, never a download.
        patcher = mock.patch.object(tools, "CACHE", self.work / "tools-cache")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.look = Maker(
            localconfig.DeviceSettings(),
            self.work,
            self.work / "install",
            "fake",
            runner=self.fakes.run,
            port_open=self.port,
            bus=self.fakes.count,
            listing=self.fakes.listed,
            fetch=lambda tool: self.look.asked.append(f"fetch {tool.name}"),
        )

    def port(self, _host: str, _port: int, _seconds: float) -> bool:
        self.look.asked.append("ssh")
        return self.fakes.port

    def found(self) -> Found:
        return self.look.found(MODES, EDL)

    def test_edl_mode_is_seen_on_the_bus_alone(self):
        self.fakes.bus[ids(EDL)] = 1
        found = self.found()
        self.assertEqual((found.state, found.workflows, found.note), (headsets.EDL, ("restore",), look.EDL_WAY_OUT))
        self.assertEqual((self.fakes.ran, self.look.asked), ([], []))  # no loader, no tool: the bus only

    def test_where_the_bus_cannot_be_read_edl_mode_is_seen_in_the_systems_own_listing(self):
        self.look.bus = lambda _vendor, _product: None
        self.fakes.bus[ids(EDL)] = 1
        found = self.found()
        self.assertEqual((found.state, found.workflows), (headsets.EDL, ("restore",)))
        self.assertEqual((self.fakes.ran, self.look.asked), ([], []))
        del self.fakes.bus[ids(EDL)]
        self.found()
        self.assertEqual(self.fakes.listings, 2)  # once a look, for every mode it counts

    def test_the_maker_system_without_usb_debugging_says_how_to_turn_it_on(self):
        self.fakes.bus[ids(MAKER_OFF)] = 1
        found = self.found()
        self.assertEqual((found.state, found.system, found.workflows), (headsets.MAKER, "Maker OS", ("install",)))
        self.assertEqual(found.note, Maker.TURN_ON_DEBUGGING)

    def test_a_maker_system_that_answers_ends_the_look_before_ssh(self):
        self.look.maker = Found(headsets.MAKER, "Maker OS", "1.0", workflows=("install",))
        self.fakes.port = True
        self.assertEqual(self.found(), self.look.maker)
        self.assertEqual(self.look.asked, ["maker"])  # adb answered: no wait on SSH

    def test_the_bootloader_is_asked_only_when_the_bus_holds_it_and_then_first(self):
        self.look.loader = Found(headsets.BOOTLOADER, "Bootloader", workflows=("install", "restore"))
        self.assertEqual(self.found(), Found(headsets.ABSENT))
        self.assertEqual(self.look.asked, ["maker", "ssh"])
        self.look.asked.clear()
        self.fakes.bus[ids(FASTBOOT)] = 1
        self.fakes.port = True
        self.assertEqual(self.found(), self.look.loader)
        # The bus said fastboot: no SSH wait (and on a fresh computer fastboot, from platform-tools, first).
        self.assertEqual(self.look.asked, ["fetch platform-tools", "bootloader"])

    def test_where_the_bus_cannot_be_read_the_bootloader_is_asked_last(self):
        self.look.bus = lambda _vendor, _product: None
        self.look.listing = None  # no listing either
        self.look.loader = Found(headsets.BOOTLOADER, "Bootloader", workflows=("install", "restore"))
        self.assertEqual(self.found(), self.look.loader)
        self.assertEqual(self.look.asked, ["maker", "ssh", "bootloader"])

    def test_a_headset_on_usb_that_answers_nothing_is_unknown(self):
        self.fakes.bus[ids(ADB)] = 1
        found = self.found()
        self.assertEqual((found.state, found.note), (headsets.UNKNOWN, look.NOT_ANSWERING))

    def test_a_fresh_computer_fetches_adb_before_it_asks_the_maker_system(self):
        # The install's first task fetches the host tools, but the look comes first; without adb the
        # maker's system answered nothing, and the headset looked like one that does not answer.
        self.assertEqual(self.found(), Found(headsets.ABSENT))
        self.assertNotIn("fetch platform-tools", self.look.asked)  # nothing on USB: no download
        self.look.asked.clear()
        self.fakes.bus[ids(ADB)] = 1
        self.found()
        self.assertEqual(self.look.asked[:2], ["fetch platform-tools", "maker"])
        # A developer's own platform-tools: nothing fetched.
        self.look.asked.clear()
        self.look.settings = localconfig.DeviceSettings(platform_tools="/opt/platform-tools")
        self.found()
        self.assertNotIn("fetch platform-tools", self.look.asked)

    def test_a_failed_download_of_adb_says_so_instead_of_a_headset_that_does_not_answer(self):
        def offline(_tool: tools.Tool) -> None:
            msg = "dl.google.com: no connection"
            raise OSError(msg)

        self.look.fetch = offline
        self.fakes.bus[ids(ADB)] = 1
        found = self.found()
        self.assertEqual((found.state, found.note), (headsets.UNKNOWN, look.NO_TOOLS + "dl.google.com: no connection"))

    def test_what_ssh_prints_before_the_answer_is_not_the_headsets(self):
        self.fakes.port = True
        self.fakes.answer = f"Warning: Permanently added the host.\r\n{look.ANSWERED}\nsystemd\nboot\n80\n"
        (self.work / INSTALLED).write_text("{}", encoding="utf-8")
        found = self.found()
        self.assertEqual((found.state, found.system), (headsets.OVERPRESSURE, "overpressure"))
        self.assertEqual(found.workflows, ("upgrade", "check", "restore"))
        self.assertEqual(
            found.facts,
            (
                ("Running", "Installed system"),
                ("System", "SteamOS"),  # an image built before flavours names none: SteamOS
                ("Battery", "80 %"),
                ("Installed by", "This computer"),
            ),
        )

    def test_a_system_another_computer_installed_that_the_owners_key_reaches_offers_check_and_restore(self):
        self.fakes.port = True
        own = self.work / "own_key"
        own.write_text("private", encoding="utf-8")
        self.look.settings.ssh_private_key = str(own)
        self.fakes.answer = f"{look.ANSWERED}\nsystemd\nboot\n80\n"  # no record of this computer's
        found = self.found()
        self.assertEqual((found.workflows, found.note), (("check", "restore"), look.OTHER_COMPUTER))
        self.assertIn(("Installed by", "Another computer"), found.facts)
        self.assertEqual(self.fakes.ran[-1].count("-i"), 2)  # this computer's key, then the owner's
        self.assertIn(str(own), self.fakes.ran[-1])

    def test_a_refused_key_is_not_offered_again_for_a_while_until_the_headset_restarts(self):
        # Every refused login counts against this computer (sshd's per-source penalties): a look every few seconds
        # would soon have the headset refuse every connection, a key that gets in among them.
        self.fakes.port = True
        self.fakes.answer = "root@192.0.2.1: Permission denied (publickey)."
        self.assertEqual(self.found().note, look.NO_KEY)
        self.assertEqual(self.found().note, look.NO_KEY)
        self.assertEqual(len(self.fakes.ran), 1)  # the second look did not log in again
        own = self.work / "own_key"
        own.write_text("private", encoding="utf-8")
        self.look.settings.ssh_private_key = str(own)  # other keys now: they are tried
        self.fakes.answer = f"{look.ANSWERED}\nsystemd\nboot\n80\n"
        self.assertEqual(self.found().note, look.OTHER_COMPUTER)
        self.assertEqual(len(self.fakes.ran), 2)
        self.assertFalse((self.work / look.REFUSED).exists())  # answered: nothing refused any more
        # Refused again; then the headset restarts (its port goes quiet), perhaps into overpressure's recovery: the
        # next look logs in again.
        self.fakes.answer = "root@192.0.2.1: Permission denied (publickey)."
        self.found()
        self.assertTrue((self.work / look.REFUSED).exists())
        self.fakes.port = False
        self.assertIsNone(self.look.own_system())
        self.assertFalse((self.work / look.REFUSED).exists())

    def test_overpressures_recovery_lets_a_computer_without_a_key_in(self):
        # Its empty root password takes any computer on the cable: the look logs in without a key and offers what
        # the recovery offers, whichever computer installed the headset.
        self.fakes.port = True
        (self.work / "id_ed25519").unlink(missing_ok=True)
        self.fakes.answer = f"{look.ANSWERED}\nsh\nrecovery\n80\n"
        found = self.found()
        self.assertEqual(len(self.fakes.ran), 1)
        self.assertNotIn("-i", self.fakes.ran[0])  # no key file to offer
        self.assertEqual((found.workflows, found.note), (("install", "restore"), ""))
        self.assertIn(("Running", "overpressure's recovery"), found.facts)

    def test_the_installed_systems_flavour_is_shown_by_its_name(self):
        self.fakes.port = True
        self.fakes.answer = f"{look.ANSWERED}\nsystemd\nboot\n80\ncommit=abc\nflavour=overpressure-os\n"
        (self.work / INSTALLED).write_text("{}", encoding="utf-8")
        self.assertIn(("System", "overpressure OS"), self.found().facts)
        self.fakes.answer = f"{look.ANSWERED}\nsh\nrecovery\n80\n"
        self.assertNotIn("System", dict(self.found().facts))  # the recovery runs: no system to name

    def test_a_system_this_computer_has_no_key_for_offers_only_the_way_back(self):
        self.fakes.port = True
        found = self.found()
        self.assertEqual((found.state, found.workflows, found.note), (headsets.OVERPRESSURE, ("restore",), look.NO_KEY))
        # What OpenSSH prints for a missing or refused key is no answer of the headset's.
        self.fakes.answer = (
            "Warning: Identity file id_ed25519 not accessible: No such file or directory.\r\n"
            "root@192.0.2.1: Permission denied (publickey)."
        )
        found = self.found()
        self.assertEqual((found.workflows, found.note, found.facts), (("restore",), look.NO_KEY, ()))


if __name__ == "__main__":
    unittest.main()

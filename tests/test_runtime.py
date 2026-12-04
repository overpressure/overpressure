# SPDX-License-Identifier: Unlicense
"""The headset runtime: its names, its library's defaults, the PC's side and the recovery's use of it.

The runtime is docs/internals/runtime.md's subject.

tests/test_recovery_policy.sh checks the recovery policy's decisions; overpressure/packages' common/overpressure-base
tests the installed system's share in its build.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from overpressure import contract, headset, recovery, recovery_ramdisk, updater

RUNTIME = recovery_ramdisk.RUNTIME
LIB = RUNTIME / "usr/libexec/overpressure"


def text(path: Path) -> str:
    """Return a runtime file's text."""
    return path.read_text(encoding="utf-8")


def files() -> list[Path]:
    """Return every file of the runtime."""
    return sorted(p for p in RUNTIME.rglob("*") if p.is_file())


def defaults() -> dict[str, str]:
    """Return the library's OP_ defaults, as it assigns them."""
    found = {}
    for line in text(LIB / "lib.sh").splitlines():
        match = re.match(r"^(OP_[A-Z_]+)=(.*)$", line)
        if match:
            found[match.group(1)] = match.group(2).strip('"')
    return found


class NameTests(unittest.TestCase):
    def test_no_headset_is_named(self) -> None:
        # A headset's names belong to its overlay and its packages.
        for path in files():
            for word in ("pico4", "PICO", "P4_", "phoenix"):
                self.assertNotIn(word, text(path), f"{path.relative_to(RUNTIME)}: {word}")

    def test_the_words_carry_the_prefix(self) -> None:
        # boot_arg reads overpressure.NAME, and nothing else reads the command line's own words.
        self.assertIn(f'local word key="{contract.WORD}$1="', text(LIB / "lib.sh"))

    def test_the_paths_are_the_contracts(self) -> None:
        values = defaults()
        self.assertEqual(values["OP_RUN"], contract.RUN)
        self.assertEqual(values["OP_LIB"], contract.LIB)
        self.assertIn(f"[ ! -r {contract.HEADSET} ] || . {contract.HEADSET}", text(LIB / "lib.sh"))

    def test_the_recovery_deadline_reads_the_hosts_files(self) -> None:
        watch = text(LIB / "recovery-watch")
        self.assertIn(f"[ -s {contract.TEST_RUN} ]", watch)
        self.assertIn(f"cat {contract.TEST_CONNECT_TIMEOUT}", watch)
        self.assertIn(f"cat {contract.TEST_TIMEOUT}", watch)
        self.assertIn('"$OP_RUN/host-contact"', watch)
        self.assertEqual(contract.CONTACT, f"{contract.RUN}/host-contact")
        self.assertIn('"$OP_RUN/test-authenticated"', watch)
        self.assertEqual(contract.TEST_AUTHENTICATED, f"{contract.RUN}/test-authenticated")
        # A login stops the deadline: the runtime's own profile marks it.
        self.assertIn('"$OP_RUN/no-autoreboot"', watch)
        self.assertIn(f"touch {contract.RUN}/no-autoreboot", text(RUNTIME / "etc/profile.d/overpressure.sh"))


class LibraryTests(unittest.TestCase):
    def test_every_value_a_headset_gives_has_a_default(self) -> None:
        values = defaults()
        for name in ("OP_NAME", "OP_STOCK", "OP_IP", "OP_HOST_IP", "OP_PREFIX", "OP_USB_MANUFACTURER"):
            self.assertIn(name, values)
        for name in ("OP_USB_PRODUCT", "OP_REBOOT", "OP_PROBE", "OP_DATA_PART", "OP_DATA_LABEL", "OP_DATA_MARKER"):
            self.assertIn(name, values)
        self.assertEqual(values["OP_REBOOT"], "reboot")
        # The runtime's own probe, which the status page and the login banner name too.
        self.assertEqual(values["OP_PROBE"], "overpressure-probe")
        self.assertTrue((RUNTIME / "usr/bin" / values["OP_PROBE"]).is_file())

    def test_the_headsets_values_come_after_the_defaults(self) -> None:
        lib = text(LIB / "lib.sh")
        self.assertLess(lib.index("OP_DATA_MARKER="), lib.index(f". {contract.HEADSET}"))

    def test_the_recovery_system_arms_the_hardware_watchdog(self) -> None:
        # A hang that stops every process stops recovery-watch too: the SoC's watchdog ends it, as in the
        # installed system (RuntimeWatchdogSec=30s).
        self.assertIn("::respawn:/usr/libexec/overpressure/svc watchdog\n", text(RUNTIME / "etc/inittab"))
        svc = text(LIB / "svc")
        self.assertIn("exec watchdog -F -T 30 -t 10 /dev/watchdog", svc)
        self.assertLess(svc.index("[ -c /dev/watchdog ] || idle"), svc.index("exec watchdog"))

    def test_the_programs_use_the_headsets_reboot_and_probe(self) -> None:
        self.assertIn('"$OP_REBOOT" bootloader', text(LIB / "recovery-watch"))
        self.assertIn('"$OP_PROBE" --boot', text(RUNTIME / "init"))

    def test_an_update_s_install_holds_the_writer_and_needs_no_computer(self) -> None:
        writer = text(RUNTIME / "usr/bin/overpressure-install")
        self.assertIn('update) [ "${2:-}" != apply ] || hold_writer "update apply" ;;', writer)
        apply = writer[writer.index("update_apply() {") :]
        apply = apply[: apply.index("\n}\n")]
        # Offline and without the PC's contact mark (the menu would show Connected to a computer).
        self.assertIn("UPDATE_LOCAL=1 build", apply)
        self.assertNotIn("--proxy", apply)
        self.assertIn('[ -n "${UPDATE_LOCAL:-}" ] ||', writer)
        # Checked before anything is written; the boot image made by kernelimage in the build's host.
        self.assertLess(apply.index("update_staged"), apply.index("with_data take_request"))
        self.assertIn("--boot", writer[writer.index("make_boot() {") :])
        build = text(RUNTIME.parent / "build/build-on-headset.sh")
        self.assertIn("python3 -m overpressure.kernelimage installed-boot /dev/block/by-name/recovery", build)
        # The build host's python from the locked files, offline: pacman 7 downloads a cached package again
        # without its signature file.
        self.assertIn("pacman -U --noconfirm --needed", build)
        self.assertLess(build.index("locked=$(host_lock"), build.index('elif [ -s "$base/downloads/host/server" ]'))
        # The usage text is the whole header, up to the line before the first source.
        lines = writer.splitlines()
        end = next(i for i, line in enumerate(lines) if line.startswith(". /usr/libexec/"))  # the line before, 1-based
        self.assertIn(f"sed -n '3,{end}s/", writer)
        self.assertIn("update apply", "\n".join(lines[:end]))

    def test_the_build_records_its_recovery_for_the_updater(self) -> None:
        # The updater refuses an update whose lowest recovery is newer than the one that built the system.
        writer = text(RUNTIME / "usr/bin/overpressure-install")
        self.assertIn(f"RECOVERY_RECORD={updater.RECOVERY_RECORD}\n", writer)
        self.assertIn(f"UPDATE_DIR={updater.STAGE}\n", writer)
        self.assertEqual(recovery.UPDATE_DIR, updater.STAGE)
        self.assertIn(f"UPDATE_BATTERY={updater.BATTERY}\n", writer)
        build = writer[writer.index("build() {") :]
        self.assertLess(
            build.index('mount_data "$dev" "$mnt"'),
            build.index('cp /etc/overpressure/build-info "$mnt/$RECOVERY_RECORD"'),
        )
        # A factory reset keeps it, whatever the headset keeps: without it no update installs.
        reset = writer[writer.index("wipe_data() {") :]
        self.assertIn('data_reset "$mnt" "$OP_RESET_KEEP $RECOVERY_RECORD"', reset)

    def test_every_writing_command_holds_the_writer(self) -> None:
        writer = text(RUNTIME / "usr/bin/overpressure-install")
        held = re.search(r"^(.*)\) hold_writer \"\$1\" ;;$", writer, re.MULTILINE)
        self.assertIsNotNone(held)
        assert held is not None
        commands = {word.strip() for word in held.group(1).split("|")}
        self.assertEqual(commands, {"write", "format-data", "keys", "stock", "build", "wipe", "wipe-data", "bootmode"})
        # Read-only commands never take it: the PC asks busy while the menu's wipe holds it.
        self.assertFalse(commands & {"hash", "busy", "status", "stock-hash", "build-file"})
        self.assertIn("BUSY=75", writer)

    def test_lib_keeps_the_helpers_released_packages_call(self) -> None:
        # The installed system takes lib.sh from here and overpressure-base from a packages release: a helper that
        # a released overpressure-base calls stays, renamed ones as aliases (without it preinit left the governor).
        lib = text(LIB / "lib.sh")
        for helper in ("log", "boot_arg", "cmdline_arg", "stage1_arg"):
            self.assertRegex(lib, rf"(?m)^{helper}\(\) {{$")
        self.assertIn('stage1_arg() {\n\tboot_arg "$@"\n}', lib)

    def test_the_menu_runs_only_where_the_headset_draws_it(self) -> None:
        self.assertEqual(defaults()["OP_UI"], "")
        inittab = text(RUNTIME / "etc/inittab")
        svc = text(LIB / "svc")
        for service in ("recovery-menu", "recovery-ui"):
            self.assertIn(f"::respawn:/usr/libexec/overpressure/svc {service}\n", inittab)
            entry = svc[svc.index(f"\n{service})") :]
            self.assertLess(entry.index('[ -n "$OP_UI" ] || idle'), entry.index("exec"))
        self.assertIn('exec "$OP_UI" "$OP_RUN/ui"', svc)
        # The menu replaces the deadlines to the bootloader only while it shows and no PC proved a test run.
        watch = text(LIB / "recovery-watch")
        self.assertIn('if menu_up && [ "$acknowledged" != 1 ]; then', watch)
        self.assertIn('"$OP_REBOOT" poweroff', watch)
        # The menu leaves the recovery through leave, which clears misc's bootloader message first.
        menu = text(LIB / "recovery-menu")
        for action in ("leave\n", "leave bootloader\n", "leave poweroff\n"):
            self.assertIn(f"\t\t{action}", menu)
        self.assertIn("overpressure-install bootmode normal", menu[menu.index("leave() {") :])

    def test_a_system_partition_that_stays_read_only_still_unmounts_the_data(self) -> None:
        # writable dies on failure; in a subshell its exit only fails the install, past the data's cleanup.
        writer = text(RUNTIME / "usr/bin/overpressure-install")
        self.assertIn('! (writable "$sys")', writer)
        self.assertIn('umount "$mnt"', writer[writer.index('! (writable "$sys")') :])

    def test_only_the_status_page_may_restart_the_headset_or_run_the_probe(self) -> None:
        # A page on another site could post to the headset's address; it cannot read this start's token.
        www = RUNTIME / "srv/www"
        for script in ("reboot", "probe"):
            self.assertIn('web_allowed "', text(www / "cgi-bin" / script), script)
        self.assertIn("web_token", text(www / "cgi-bin/token"))
        self.assertNotIn("Access-Control-Allow-Origin", text(www / "cgi-bin/token"))
        self.assertIn("fetch('/cgi-bin/token'", text(www / "index.html"))

    def test_the_gadget_takes_the_headsets_strings(self) -> None:
        gadget = text(LIB / "usb-gadget")
        self.assertIn('write "$OP_USB_MANUFACTURER" "$G/strings/0x409/manufacturer"', gadget)
        self.assertIn('write "$OP_USB_PRODUCT" "$G/strings/0x409/product"', gadget)

    def test_the_ssh_keys_reach_the_system_only_on_its_data_partition(self) -> None:
        # A boot image has no ramdisk to carry them: overpressure's recovery writes them onto the data
        # partition, where /root lives (the headset's OP_DATA_LABEL checked), and sets it read-only again.
        install = text(RUNTIME / "usr/bin/overpressure-install")
        keys = install[install.index("keys() {") : install.index("wipe() {")]
        self.assertIn("dev=$(data_dev", keys)
        self.assertIn('"$mnt/root/.ssh/authorized_keys"', keys)
        self.assertIn("readonly_again", keys)
        # The install ID goes to the /etc overlay's upper layer, where the dev loop reads it back.
        self.assertIn(f'> "$mnt/etc/upper/{recovery.INSTALL_ID.removeprefix("/etc/")}"', keys)

    @unittest.skipUnless(shutil.which("awk"), "awk runs the merge")
    def test_the_keys_enrolled_before_stay(self) -> None:
        # Another computer's install or upgrade adds its keys: one that replaced them would lock every other
        # computer, and the owner's own key, out of the installed system.
        install = text(RUNTIME / "usr/bin/overpressure-install")
        keys = install[install.index("keys() {") : install.index("wipe() {")]
        program = re.search(r"awk '([^']+)'", keys)
        assert program is not None
        self.assertIn('"$STATE/authorized_keys" "$mnt/root/.ssh/authorized_keys"', keys)
        with tempfile.TemporaryDirectory() as tmp:
            new, old = Path(tmp) / "new", Path(tmp) / "old"
            new.write_text("ssh-ed25519 AAAA this-pc\nssh-ed25519 BBBB owner\n", encoding="utf-8", newline="\n")
            old.write_text(
                "ssh-ed25519 BBBB owner-before\nssh-ed25519 CCCC other-pc\n# a comment\nssh-ed25519 CCCC twice\n",
                encoding="utf-8",
                newline="\n",
            )
            awk = shutil.which("awk") or "awk"
            merged = subprocess.run(  # noqa: S603  # awk from PATH with the script's own program, a test file
                [awk, program.group(1), str(new), str(old)], capture_output=True, text=True, check=True
            ).stdout
        self.assertEqual(
            merged.splitlines(),
            ["ssh-ed25519 AAAA this-pc", "ssh-ed25519 BBBB owner", "ssh-ed25519 CCCC other-pc"],
        )


class RecoveryRamdiskTests(unittest.TestCase):
    def headset(self, root: Path, api: object) -> Path:
        """Return the initramfs/ overlay of a headset folder in ROOT made for interface API."""
        (root / "headset.json").write_text(json.dumps({"codename": "fake", "api": api}), encoding="utf-8")
        (root / "initramfs").mkdir()
        return root / "initramfs"

    def test_a_headset_made_for_1_8_or_newer_takes_the_runtime(self) -> None:
        # Interface 1.8 adds it; a headset made for an older one (phoenix's releases) brings its own init.
        for api, expected in (("1.8", True), ("1.10", True), ("2.0", True), ("1.7", False), (1, False), ("x", False)):
            with self.subTest(api=api), tempfile.TemporaryDirectory() as tmp:
                overlay = self.headset(Path(tmp), api)
                self.assertIsNone(recovery_ramdisk.Spec(overlay=overlay).runtime)
                self.assertEqual(recovery_ramdisk.takes_runtime(recovery_ramdisk.Spec(overlay=overlay)), expected)
                self.assertEqual(headset.runs_on_runtime(overlay / "deeper"), expected)

    def test_a_headset_may_decide_either_way(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = self.headset(Path(tmp), "1.8")
            self.assertFalse(recovery_ramdisk.takes_runtime(recovery_ramdisk.Spec(overlay=overlay, runtime=False)))
        with tempfile.TemporaryDirectory() as tmp:
            overlay = self.headset(Path(tmp), "1.7")
            self.assertTrue(recovery_ramdisk.takes_runtime(recovery_ramdisk.Spec(overlay=overlay, runtime=True)))

    def test_without_a_headset_json_there_is_no_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(recovery_ramdisk.takes_runtime(recovery_ramdisk.Spec(overlay=Path(tmp))))

    def test_the_runtime_has_its_init_and_inittab(self) -> None:
        for name in ("init", "etc/inittab", f"{contract.LIB[1:]}/overpressure-init", f"{contract.LIB[1:]}/svc"):
            self.assertTrue((RUNTIME / name).is_file(), name)
        for line in text(RUNTIME / "etc/inittab").splitlines():
            if line.startswith("::respawn:"):
                self.assertTrue(line.startswith(f"::respawn:{contract.LIB}/svc "), line)


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Unlicense
"""scripts/bundle-app.py: the app's bundled Python comes from the pinned uv, on every system."""

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bundle_app", ROOT / "scripts" / "bundle-app.py")
assert SPEC is not None
assert SPEC.loader is not None
bundle_app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bundle_app)


class PinTests(unittest.TestCase):
    def test_every_system_gets_the_start_scripts_uv(self):
        systems = {
            ("win32", "AMD64"): "uv-x86_64-pc-windows-msvc.zip",
            ("win32", "ARM64"): "uv-aarch64-pc-windows-msvc.zip",
            ("linux", "x86_64"): "uv-x86_64-unknown-linux-musl.tar.gz",
            ("linux", "aarch64"): "uv-aarch64-unknown-linux-musl.tar.gz",
            ("darwin", "x86_64"): "uv-x86_64-apple-darwin.tar.gz",
            ("darwin", "arm64"): "uv-aarch64-apple-darwin.tar.gz",
        }
        for (system, machine), asset in systems.items():
            with self.subTest(system=system, machine=machine):
                version, found, digest = bundle_app.uv_pin(system, machine)
                self.assertEqual((version, found), (bundle_app.UV_VERSION, asset))
                self.assertRegex(digest, "^[0-9a-f]{64}$")

    def test_on_macos_every_mach_o_of_the_engine_is_signed_ad_hoc(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "python" / "lib").mkdir(parents=True)
            (folder / "python" / "python3").write_bytes(b"\xcf\xfa\xed\xfe" + bytes(8))  # arm64 program
            (folder / "python" / "lib" / "_ssl.so").write_bytes(b"\xca\xfe\xba\xbe" + bytes(8))  # universal
            (folder / "python" / "lib" / "os.py").write_text("import sys\n", encoding="utf-8")
            (folder / "python" / "empty").write_bytes(b"")
            found = bundle_app.machos(folder)
            self.assertEqual([p.name for p in found], ["_ssl.so", "python3"])
            with mock.patch.object(bundle_app, "run") as ran:
                bundle_app.sign_ad_hoc(folder)
            self.assertEqual(ran.call_args.args[0][:4], ["codesign", "--force", "--sign", "-"])
            self.assertEqual(ran.call_args.args[0][4:], found)

    def test_a_system_without_a_pin_stops_the_bundle(self):
        for system, machine in (("linux", "riscv64"), ("win32", "x86")):
            with self.subTest(system=system, machine=machine), self.assertRaises(SystemExit):
                bundle_app.uv_pin(system, machine)

    def test_the_bundle_carries_what_the_engine_reads_at_run_time(self):
        for name in bundle_app.ROOT_FILES:
            self.assertTrue((ROOT / name).is_file(), name)
        # Tk is trimmed: nothing imports it.
        imports = re.compile(r"^\s*(?:import|from) (?:tkinter|idlelib|turtledemo)\b", re.MULTILINE)
        users = {p.name for p in (ROOT / "overpressure").rglob("*.py") if imports.search(p.read_text(encoding="utf-8"))}
        self.assertEqual(users, set())


if __name__ == "__main__":
    unittest.main()

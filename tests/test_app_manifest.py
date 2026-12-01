# SPDX-License-Identifier: Unlicense
"""scripts/app-manifest.py: the updater's manifest names each system's signed update file among the release's."""

import datetime as dt
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("app_manifest", ROOT / "scripts" / "app-manifest.py")
assert SPEC is not None
assert SPEC.loader is not None
app_manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app_manifest)


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

    def test_collected_files_go_into_the_manifest_with_their_signatures(self):
        bundle = self.temp / "bundle"
        (bundle / "nsis").mkdir(parents=True)
        (bundle / "nsis" / "overpressure_2026.12.0-beta.3_x64-setup.exe").write_bytes(b"installer")
        (bundle / "nsis" / "overpressure_2026.12.0-beta.3_x64-setup.exe.sig").write_text("c2lnbmF0dXJl\n")
        out = self.temp / "out"
        collected = app_manifest.collect("windows-x86_64", bundle, out)
        self.assertEqual(collected.name, "overpressure-app-windows-x86_64.setup.exe")
        when = dt.datetime(2026, 12, 3, 11, 54, tzinfo=dt.UTC)
        data = app_manifest.manifest("2026.12.0b3", out, "Notes", when)
        self.assertEqual(data["version"], "2026.12.0-beta.3")
        self.assertEqual(data["pub_date"], "2026-12-03T11:54:00Z")
        self.assertEqual(
            data["platforms"],
            {
                "windows-x86_64": {
                    "signature": "c2lnbmF0dXJl",
                    "url": "https://github.com/overpressure/overpressure/releases/download/2026.12.0b3/"
                    "overpressure-app-windows-x86_64.setup.exe",
                }
            },
        )

    def test_macos_brings_its_disk_image_for_first_installs_beside_the_update_file(self):
        bundle = self.temp / "bundle"
        (bundle / "macos").mkdir(parents=True)
        (bundle / "dmg").mkdir()
        (bundle / "macos" / "overpressure.app.tar.gz").write_bytes(b"app")
        (bundle / "macos" / "overpressure.app.tar.gz.sig").write_text("c2ln\n")
        (bundle / "dmg" / "overpressure_2026.12.0_aarch64.dmg").write_bytes(b"image")
        out = self.temp / "out"
        app_manifest.collect("darwin-aarch64", bundle, out)
        self.assertEqual((out / "overpressure-app-darwin-aarch64.dmg").read_bytes(), b"image")
        data = app_manifest.manifest("2026.12.0", out)
        self.assertTrue(data["platforms"]["darwin-aarch64"]["url"].endswith(".app.tar.gz"))  # the updater's
        (bundle / "dmg" / "overpressure_2026.12.0_aarch64.dmg").unlink()
        with self.assertRaises(SystemExit):  # a macOS build without its disk image
            app_manifest.collect("darwin-aarch64", bundle, self.temp / "again")

    def test_linux_brings_its_packages_for_apt_and_dnf_beside_the_update_file(self):
        bundle = self.temp / "bundle"
        for folder in ("appimage", "deb", "rpm"):
            (bundle / folder).mkdir(parents=True)
        (bundle / "appimage" / "overpressure_2026.12.0_amd64.AppImage").write_bytes(b"image")
        (bundle / "appimage" / "overpressure_2026.12.0_amd64.AppImage.sig").write_text("c2ln\n")
        (bundle / "deb" / "overpressure_2026.12.0_amd64.deb").write_bytes(b"deb")
        (bundle / "rpm" / "overpressure-2026.12.0-1.x86_64.rpm").write_bytes(b"rpm")
        out = self.temp / "out"
        with mock.patch.object(app_manifest, "sort_debian") as sort:
            app_manifest.collect("linux-x86_64", bundle, out)
        sort.assert_called_once_with(out / "overpressure-app-linux-x86_64.deb")
        self.assertEqual((out / "overpressure-app-linux-x86_64.rpm").read_bytes(), b"rpm")
        data = app_manifest.manifest("2026.12.0", out)
        self.assertTrue(data["platforms"]["linux-x86_64"]["url"].endswith(".AppImage"))  # the updater's

    def test_debian_sorts_a_beta_below_its_release(self):
        self.assertEqual(app_manifest.debian_version("2026.12.0-beta.3"), "2026.12.0~beta.3")
        self.assertEqual(app_manifest.debian_version("2026.12.0-dev.4"), "2026.12.0~dev.4")
        self.assertEqual(app_manifest.debian_version("2026.12.0"), "2026.12.0")

    @unittest.skipUnless(shutil.which("dpkg-deb"), "needs dpkg-deb (Debian, Ubuntu)")
    def test_a_debs_version_is_rewritten_in_place(self):
        tree = self.temp / "tree"
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN" / "control").write_text(
            "Package: overpressure\nVersion: 2026.12.0-beta.3\nArchitecture: amd64\nMaintainer: x\nDescription: x\n",
            encoding="utf-8",
        )
        package = self.temp / "overpressure.deb"
        build = ["dpkg-deb", "--root-owner-group", "--build", str(tree), str(package)]
        subprocess.run(build, check=True, capture_output=True)  # noqa: S603  # dpkg-deb from PATH, a test file
        app_manifest.sort_debian(package)
        field = ["dpkg-deb", "-f", str(package), "Version"]
        shown = subprocess.run(field, check=True, capture_output=True, text=True).stdout  # noqa: S603  # the same
        self.assertEqual(shown.strip(), "2026.12.0~beta.3")

    def test_an_unsigned_or_missing_build_is_refused(self):
        (self.temp / "nsis").mkdir()
        (self.temp / "nsis" / "overpressure_1_x64-setup.exe").write_bytes(b"")
        with self.assertRaises(SystemExit):
            app_manifest.collect("windows-x86_64", self.temp, self.temp / "out")
        with self.assertRaises(SystemExit):
            app_manifest.manifest("2026.12.0", self.temp / "out")

    def test_the_bundle_takes_pyprojects_version_in_semver(self):
        self.assertRegex(app_manifest.bundle_version(), r"^\d+\.\d+\.\d+(-(beta|dev)\.\d+)?$")


if __name__ == "__main__":
    unittest.main()

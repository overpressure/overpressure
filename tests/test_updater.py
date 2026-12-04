# SPDX-License-Identifier: Unlicense
"""The installed system's updater with fakes for the feed, the downloads, update.sh's check and the restart."""

from __future__ import annotations

import ast
import hashlib
import io
import itertools
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from overpressure import updater

CODENAME = "phoenix"
INSTALLED = "2026.12.0b1"
NEWER = "2026.12.0b2"
KERNEL = b"the kernel"
#: The fake prefetch in an update's tree: what its build downloads, with a package epoch's colon kept as "%3A" in
#: the cache, and a progress line as overpressure.progress writes it.
FAKE_PREFETCH = """
import pathlib, sys
args = sys.argv[1:]
assert args[0] == "fetch", args
headset, cache = pathlib.Path(args[1]), pathlib.Path(args[2])
flavour = args[args.index("--flavour") + 1] if "--flavour" in args else ""
assert (headset / "kernel.json").is_file(), headset
package = "zlib-1:1.3.1-2.pkg" if sys.platform != "win32" else "zlib.pkg"  # no colon in a Windows file name
names = ["downloads/host/root.tar", "root/downloads/packages/" + package]
for name in names:
    path = cache / name.replace(":", "%3A")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name + " " + flavour + (" unbuffered" if "-u" in sys.orig_argv else ""))
(cache / "manifest.txt").write_text("".join(n + "\\n" for n in names))
print("overpressure 50.0%: downloading the headset's packages: 1 of 2 MiB", flush=True)
print("overpressure 100.0%: downloading the headset's packages: 2 of 2 MiB", flush=True)
"""


def tar(files: dict[str, bytes], *, gz: bool = False) -> bytes:
    """Return a tar (gzip's with @p gz) of @p files."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") if gz else tarfile.open(fileobj=out, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def update_file(version: str = NEWER, *, recovery: str = "2026.12.0b1", fail_prefetch: bool = False) -> bytes:
    """Return an update as update.py lays it out (its signature is the fake check's word "good")."""
    prefetch = FAKE_PREFETCH + ("\nsys.exit('no network')\n" if fail_prefetch else "")
    tree = tar(
        {
            "overpressure/__init__.py": b"",
            "overpressure/prefetch.py": prefetch.encode(),
            "devices/phoenix/kernel.json": json.dumps(
                {"repository": "overpressure/linux", "tag": "phoenix/7.2-11"}
            ).encode(),
            "devices/phoenix/headset.json": json.dumps({"codename": CODENAME}).encode(),
        },
        gz=True,
    )
    manifest = {
        "headset": CODENAME,
        "version": version,
        "recovery": recovery,
        "kernel": {"Image.gz": hashlib.sha256(KERNEL).hexdigest()},
        "tree": hashlib.sha256(tree).hexdigest(),
    }
    return tar({"manifest.json": json.dumps(manifest).encode(), "manifest.json.sig": b"good", "tree.tar.gz": tree})


def release(version: str, *, prerelease: bool = False, asset: bool = True, draft: bool = False) -> dict[str, Any]:
    """Return @p version's release as GitHub's API lists it, with this headset's update unless not @p asset."""
    name = f"{CODENAME}-{version}.update.tar"
    return {
        "tag_name": version,
        "name": f"PICO 4 {version}",
        "body": "Changes\n- one\n- two\n- three\n- four\n- five\n- six\n- seven",
        "prerelease": prerelease,
        "draft": draft,
        "html_url": f"https://github.com/overpressure/phoenix/releases/tag/{version}",
        "assets": [{"name": name, "size": 1, "browser_download_url": f"https://example.invalid/{name}"}]
        if asset
        else [],
    }


class Response(io.BytesIO):
    """A download's response; with @p drop_after its connection drops after that many bytes."""

    def __init__(self, data: bytes, status: int = 200, drop_after: int | None = None) -> None:
        super().__init__(data if drop_after is None else data[:drop_after])
        self.status = status
        self.headers = {"Content-Length": str(len(data))}
        self.drops = drop_after is not None

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        if not chunk and self.drops:
            msg = "the connection dropped"
            raise ConnectionResetError(msg)
        return chunk


class Web:
    """The network: each URL's bytes; a Range request gets the rest (206), or the whole when the server ignores it."""

    def __init__(self, files: dict[str, bytes], *, ranges: bool = True) -> None:
        self.files = files
        self.ranges = ranges
        self.asked: list[urllib.request.Request] = []
        self.drop: dict[str, int] = {}  # a URL whose next whole download drops after so many bytes

    def __call__(self, request: urllib.request.Request) -> Response:
        self.asked.append(request)
        url = request.full_url
        if url not in self.files:
            msg = f"no {url}"
            raise urllib.error.URLError(msg)
        data = self.files[url]
        start = request.get_header("Range")
        if start and self.ranges:
            return Response(data[int(start.removeprefix("bytes=").rstrip("-")) :], 206)
        return Response(data, drop_after=self.drop.pop(url, None))


class UpdaterTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.paths = updater.Paths.below(self.root)
        self.paths.release.parent.mkdir(parents=True)
        self.record(INSTALLED)
        self.paths.values.parent.mkdir(parents=True)
        self.paths.values.write_text("OP_HEADSET_DIR=devices/phoenix\nOP_REBOOT=pico4-reboot\n", encoding="utf-8")
        (self.paths.data / updater.RECOVERY_RECORD).parent.mkdir(parents=True)
        (self.paths.data / updater.RECOVERY_RECORD).write_text(json.dumps({"overpressure": "2026.12.0b1"}))
        self.feed = [release(NEWER, prerelease=True), release(INSTALLED, prerelease=True)]
        self.web = Web({})
        self.serve(NEWER, update_file())
        self.runs: list[list[str]] = []
        self.signature_ok = True
        self.ticks = itertools.count(1_000_000, 2)  # 2 s a reading
        self.updater = updater.Updater(
            paths=self.paths,
            opener=self.web,
            run=self.program,
            environ={},
            clock=lambda: float(next(self.ticks)),
            alive=lambda _pid: False,
            free=lambda _path: 100 << 30,
        )

    def record(self, version: str, flavour: str = "steamos") -> None:
        record = {"headset": CODENAME, "version": version, "repository": "overpressure/phoenix", "flavour": flavour}
        self.paths.release.write_text(json.dumps(record), encoding="utf-8")

    def serve(self, version: str, data: bytes) -> None:
        self.web.files["https://api.github.com/repos/overpressure/phoenix/releases?per_page=30"] = b""
        self.web.files[f"https://example.invalid/{CODENAME}-{version}.update.tar"] = data
        self.web.files["https://github.com/overpressure/linux/releases/download/phoenix/7.2-11/Image.gz"] = KERNEL
        for entry in self.feed:
            if entry["tag_name"] == version:
                entry["assets"][0]["size"] = len(data)

    def program(self, argv: list[Any], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """update.sh's update_check (the signature is "good", the tree its manifest's), and systemctl."""
        argv = [str(a) for a in argv]
        self.runs.append(argv)
        if argv[0] != "sh":
            return subprocess.CompletedProcess(argv, 0, "", "")
        folder = Path(argv[4])
        try:
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            signature = (folder / "manifest.json.sig").read_bytes()
            tree = hashlib.sha256((folder / "tree.tar.gz").read_bytes()).hexdigest()
        except OSError:
            return subprocess.CompletedProcess(argv, 1, "the update has no manifest or no signature\n", "")
        if signature != b"good" or not self.signature_ok:
            return subprocess.CompletedProcess(argv, 1, "the update's signature does not check\n", "")
        if tree != manifest["tree"]:
            return subprocess.CompletedProcess(argv, 1, "tree.tar.gz is not the one the manifest names\n", "")
        return subprocess.CompletedProcess(argv, 0, f"update {manifest['headset']} {manifest['version']}\n", "")

    def feed_bytes(self) -> None:
        self.web.files["https://api.github.com/repos/overpressure/phoenix/releases?per_page=30"] = json.dumps(
            self.feed
        ).encode()

    def status(self) -> dict[str, Any]:
        return json.loads((self.paths.run / "status.json").read_text(encoding="utf-8"))


class VersionTests(unittest.TestCase):
    def test_versions_order_as_their_releases(self):
        order = ["2026.11.0", "2026.12.0b1.dev202612011200", "2026.12.0b1", "2026.12.0b2", "2026.12.0", "2026.12.1"]
        keys = [updater.version_key(v) for v in order]
        self.assertEqual(keys, sorted(keys, key=lambda k: k or ()))
        self.assertEqual(len(set(keys)), len(keys))
        self.assertIsNone(updater.version_key("v1.0-beta.5"))
        self.assertEqual(updater.version_key("v2026.12.1"), updater.version_key("2026.12.1"))

    def test_betas_and_previews_follow_betas(self):
        self.assertTrue(updater.prerelease("2026.12.0b1"))
        self.assertTrue(updater.prerelease("2026.12.1.dev202612011200"))
        self.assertFalse(updater.prerelease("2026.12.0"))


class ChannelTests(unittest.TestCase):
    def test_a_beta_takes_the_newest_beta_or_stable_release(self):
        feed = [release("2026.12.0b2", prerelease=True), release("2026.12.0"), release("2026.12.0b1", prerelease=True)]
        offer = updater.newest(feed, "2026.12.0b1", CODENAME)
        self.assertIsNotNone(offer)
        assert offer is not None
        self.assertEqual(offer.version, "2026.12.0")
        self.assertEqual(offer.notes.splitlines(), ["Changes", "- one", "- two", "- three", "- four", "- five"])
        self.assertEqual(offer.title, "PICO 4 2026.12.0")

    def test_a_stable_release_never_gets_a_beta(self):
        feed = [release("2026.12.1b0", prerelease=True), release("2026.12.0")]
        self.assertIsNone(updater.newest(feed, "2026.12.0", CODENAME))
        feed.append(release("2026.12.1b1"))  # named a beta, even if the release is not marked one
        self.assertIsNone(updater.newest(feed, "2026.12.0", CODENAME))

    def test_only_a_newer_published_release_with_this_headsets_update_counts(self):
        feed = [
            release("2026.12.2", draft=True),
            release("2026.12.1", asset=False),
            release("2026.11.0"),
            {"tag_name": "v1.0-beta.5", "assets": []},
        ]
        self.assertIsNone(updater.newest(feed, "2026.12.0", CODENAME))
        self.assertIsNone(updater.newest([release("2026.12.1")], "2026.12.0", "hollywood"))

    def test_an_unreadable_installed_release_is_refused(self):
        with self.assertRaisesRegex(updater.Refused, "no version"):
            updater.newest([], "unknown", CODENAME)


class CheckTests(UpdaterTestCase):
    def test_a_newer_release_is_offered(self):
        self.feed_bytes()
        offer = self.updater.check()
        assert offer is not None
        self.assertEqual(offer.version, NEWER)
        status = self.status()
        self.assertEqual((status["state"], status["installed"]), ("available", INSTALLED))
        self.assertEqual(status["available"]["version"], NEWER)
        request = self.web.asked[0]
        self.assertEqual(request.get_header("User-agent"), "overpressure-update")

    def test_a_current_headset_says_so(self):
        self.record(NEWER)
        self.feed_bytes()
        self.assertIsNone(self.updater.check())
        self.assertEqual((self.status()["state"], self.status()["current"]), ("idle", True))

    def test_a_development_feed_replaces_the_releases(self):
        self.updater.environ[updater.FEED_VARIABLE] = "http://172.16.42.2:8000/releases.json"
        self.web.files["http://172.16.42.2:8000/releases.json"] = json.dumps(self.feed).encode()
        self.assertIsNotNone(self.updater.check())
        self.assertEqual(self.web.asked[0].full_url, "http://172.16.42.2:8000/releases.json")

    def test_no_feed_and_no_record_are_refused_with_their_reason(self):
        with self.assertRaisesRegex(updater.Refused, "could not be read"):
            updater.Updater(paths=self.paths, opener=Web({}), run=self.program, environ={}).check()
        self.paths.release.unlink()
        with self.assertRaisesRegex(updater.Refused, "no release record"):
            self.updater.check()


class DownloadTests(UpdaterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.feed_bytes()

    def test_a_download_stages_the_update_as_the_recovery_reads_it(self):
        self.assertEqual(self.updater.download(), NEWER)
        stage = self.paths.data / updater.STAGE
        self.assertEqual(
            sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()),
            sorted(
                [
                    "flavour",
                    "kernel/Image.gz",
                    "manifest.json",
                    "manifest.json.sig",
                    "prefetch/downloads/host/root.tar",
                    "prefetch/root/downloads/packages/"
                    + ("zlib-1:1.3.1-2.pkg" if sys.platform != "win32" else "zlib.pkg"),
                    "tree.tar.gz",
                ]
            ),
        )
        self.assertEqual((stage / "flavour").read_text(), "steamos\n")
        self.assertEqual((stage / "kernel/Image.gz").read_bytes(), KERNEL)
        # The release's own prefetch ran from its tree, for the installed flavour.
        # Unbuffered: its progress comes through the pipe as it prints it.
        self.assertEqual(
            (stage / "prefetch/downloads/host/root.tar").read_text(), "downloads/host/root.tar steamos unbuffered"
        )
        self.assertFalse((self.paths.data / updater.WORK).exists())
        self.assertEqual((self.status()["state"], self.status()["available"]["version"]), ("ready", NEWER))
        self.assertEqual(self.updater.status()["state"], "ready")
        # Downloaded once: a second download finds it staged.
        asked = len(self.web.asked)
        self.assertEqual(self.updater.download(), NEWER)
        self.assertEqual(len(self.web.asked), asked + 1)  # the feed alone

    def test_a_download_that_stopped_goes_on_where_it_stopped(self):
        url = f"https://example.invalid/{CODENAME}-{NEWER}.update.tar"
        self.web.drop[url] = 100
        with self.assertRaisesRegex(updater.Refused, "try again to go on"):
            self.updater.download()
        part = self.paths.data / updater.WORK / "update.tar"
        self.assertEqual(part.stat().st_size, 100)
        self.assertEqual(self.updater.status()["state"], "failed")  # its process is gone
        self.assertEqual(self.updater.download(), NEWER)
        ranged = [r for r in self.web.asked if r.full_url == url and r.get_header("Range")]
        self.assertEqual([r.get_header("Range") for r in ranged], ["bytes=100-"])

    def test_a_server_that_sends_it_whole_again_is_taken_whole(self):
        self.web.ranges = False
        work = self.paths.data / updater.WORK
        work.mkdir(parents=True)
        (work / "version").write_text(NEWER)
        (work / "update.tar").write_bytes(b"x" * 10)
        self.assertEqual(self.updater.download(), NEWER)

    def test_a_stopped_download_of_another_release_is_dropped(self):
        work = self.paths.data / updater.WORK
        work.mkdir(parents=True)
        (work / "version").write_text("2026.12.0b9")
        (work / "stale").write_text("x")
        self.updater.download()
        self.assertFalse((self.paths.data / updater.STAGE / "stale").exists())

    def test_an_update_that_does_not_check_is_refused_before_it_runs(self):
        self.signature_ok = False
        with self.assertRaisesRegex(updater.Refused, "signature does not check"):
            self.updater.download()
        self.assertFalse((self.paths.data / updater.WORK / "tree").exists())
        self.assertFalse((self.paths.data / updater.STAGE).exists())

    def test_an_update_for_a_newer_recovery_needs_a_computer(self):
        self.serve(NEWER, update_file(recovery="2026.12.1"))
        self.feed_bytes()
        with self.assertRaisesRegex(updater.Refused, r"recovery 2026\.12\.1 or newer, the headset's is 2026\.12\.0b1"):
            self.updater.download()
        (self.paths.data / updater.RECOVERY_RECORD).unlink()  # a recovery older than its record
        with self.assertRaisesRegex(updater.Refused, "the headset's is older: a computer installs it"):
            self.updater.download()
        self.assertFalse((self.paths.data / updater.WORK / "tree").exists())

    def test_a_kernel_file_that_differs_is_refused(self):
        self.web.files["https://github.com/overpressure/linux/releases/download/phoenix/7.2-11/Image.gz"] = b"other"
        with self.assertRaisesRegex(updater.Refused, "kernel file Image.gz is not the one"):
            self.updater.download()

    def test_a_failed_prefetch_says_why(self):
        self.serve(NEWER, update_file(fail_prefetch=True))
        self.feed_bytes()
        with self.assertRaisesRegex(updater.Refused, "no network"):
            self.updater.download()

    def test_too_little_space_is_refused_before_the_download(self):
        self.updater.free = lambda _path: 5 << 30
        with self.assertRaisesRegex(updater.Refused, "needs about 20 GB free on the headset, 5 GB are"):
            self.updater.download()
        self.assertFalse((self.paths.data / updater.WORK).exists())

    def test_the_progress_is_written_for_the_page(self):
        seen: list[dict[str, Any]] = []
        write = self.updater.write_status

        def recording(state: str, **values: object) -> None:
            write(state, **values)
            seen.append(self.status())

        self.updater.write_status = recording  # watching what is written
        self.updater.download()
        parts = [(s["part"], s["done"], s["total"]) for s in seen if s["state"] == "downloading"]
        self.assertIn(("packages", 0, 0), parts)  # before its size is known
        self.assertLess(parts.index(("packages", 0, 0)), parts.index(("packages", 1 << 20, 2 << 20)))
        self.assertIn(("packages", 2 << 20, 2 << 20), parts)
        self.assertIn("kernel", {p[0] for p in parts})
        self.assertEqual([s["state"] for s in seen][-1], "ready")


@unittest.skipIf(sys.platform == "win32", "Linux's file names")
class LayoutTests(unittest.TestCase):
    def test_a_package_epoch_gets_its_colon_back_and_nothing_leaves_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache, prefetch = Path(tmp, "cache"), Path(tmp, "prefetch")
            (cache / "p").mkdir(parents=True)
            (cache / "p/zlib-1%3A1.3.1-2.pkg").write_text("z")
            (cache / "manifest.txt").write_text("p/zlib-1:1.3.1-2.pkg\n")
            updater.Updater.lay_out(cache, prefetch)
            self.assertEqual((prefetch / "p/zlib-1:1.3.1-2.pkg").read_text(), "z")
            (cache / "manifest.txt").write_text("../outside\n")
            with self.assertRaisesRegex(updater.Refused, "outside its folder"):
                updater.Updater.lay_out(cache, prefetch)


class InstallTests(UpdaterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.feed_bytes()
        self.updater.download()
        self.runs.clear()
        self.power = self.paths.power / "battery"
        self.power.mkdir(parents=True)
        (self.power / "type").write_text("Battery\n")

    def battery(self, capacity: int, status: str) -> None:
        (self.power / "capacity").write_text(f"{capacity}\n")
        (self.power / "status").write_text(f"{status}\n")

    def test_the_install_requests_it_and_restarts_into_the_recovery(self):
        self.battery(80, "Discharging")
        self.assertEqual(self.updater.install(), NEWER)
        self.assertTrue((self.paths.data / updater.STAGE / "request").is_file())
        self.assertEqual(self.runs[-1], ["systemctl", "reboot", "--reboot-argument=recovery"])
        self.assertEqual(self.status()["state"], "installing")

    def test_a_low_battery_is_refused_unless_it_charges(self):
        self.battery(30, "Discharging")
        with self.assertRaisesRegex(updater.Refused, "below 40 %"):
            self.updater.install()
        self.assertFalse((self.paths.data / updater.STAGE / "request").exists())
        self.battery(30, "Charging")
        self.updater.install()

    def test_too_little_space_for_the_build_is_refused(self):
        self.battery(80, "Discharging")
        self.updater.free = lambda _path: 10 << 30
        with self.assertRaisesRegex(updater.Refused, "the install needs about 15 GB"):
            self.updater.install()

    def test_nothing_downloaded_is_refused(self):
        shutil.rmtree(self.paths.data / updater.STAGE)
        with self.assertRaisesRegex(updater.Refused, "no update is downloaded"):
            self.updater.install()
        self.assertEqual(self.runs, [])


class StatusTests(UpdaterTestCase):
    def test_after_a_restart_a_staged_update_is_ready_and_nothing_is_idle(self):
        self.assertEqual(self.updater.status(), {"state": "idle", "installed": INSTALLED})
        self.feed_bytes()
        self.updater.download()
        (self.paths.run / "status.json").unlink()
        status = self.updater.status()
        self.assertEqual((status["state"], status["available"]), ("ready", {"version": NEWER}))
        self.assertFalse((self.paths.run / "status.json").exists())  # read-only

    def test_a_step_whose_process_is_gone_has_failed(self):
        self.updater.write_status("downloading", part="packages", done=1, total=2)
        self.assertEqual(self.updater.status()["state"], "failed")
        self.updater.alive = lambda _pid: True
        self.assertEqual(self.updater.status()["state"], "downloading")

    def test_main_writes_a_refusal_for_the_page(self):
        self.paths.release.unlink()
        with unittest.mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(updater.main(["check"], self.updater), 1)
        self.assertIn("no release record", err.getvalue())
        self.assertEqual((self.status()["state"], self.status()["step"]), ("failed", "check"))
        with unittest.mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(updater.main(["status"], self.updater), 0)
        self.assertEqual(json.loads(out.getvalue())["state"], "failed")

    def test_a_scheduled_check_offline_leaves_the_status_as_it_was_and_does_not_fail(self):
        self.feed_bytes()
        self.updater.check()
        before = self.status()
        self.web.files.clear()  # offline
        with unittest.mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(updater.main(["check", "--scheduled"], self.updater), 0)
        self.assertIn("the releases could not be read", err.getvalue())
        self.assertEqual(self.status(), before)
        (self.paths.run / "status.json").unlink()
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(updater.main(["check", "--scheduled"], self.updater), 0)
        self.assertFalse((self.paths.run / "status.json").exists())

    def test_a_check_by_hand_offline_fails_with_its_reason(self):
        self.feed_bytes()
        self.web.files.clear()  # offline
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(updater.main(["check"], self.updater), 1)
        self.assertEqual(self.status()["state"], "failed")
        self.assertIn("the releases could not be read", self.status()["reason"])

    def test_a_scheduled_check_refused_otherwise_still_fails(self):
        self.paths.release.unlink()
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(updater.main(["check", "--scheduled"], self.updater), 1)

    @unittest.skipIf(sys.platform == "win32", "Linux's lock")
    def test_a_step_while_another_runs_is_refused_and_writes_nothing(self):
        self.updater.write_status("downloading", part="packages", done=1, total=2)
        before = self.status()
        with updater.one_at_a_time(self.paths.run), unittest.mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(updater.main(["check"], self.updater), 1)
        self.assertIn("another step of the updater runs", err.getvalue())
        self.assertEqual(self.status(), before)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl"), "Linux with OpenSSL")
class RecoveryCheckTests(unittest.TestCase):
    def test_the_updater_checks_with_the_recoverys_own_update_sh(self):
        # An update as the release workflow makes and signs it (update.py), checked by update.sh as the recovery does.
        from overpressure import update  # noqa: PLC0415  # the computer's side, which the updater never imports

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key, other = root / "key.pem", root / "other.pem"
            for pem in (key, other):
                for argv in (
                    ["genpkey", "-algorithm", "ed25519", "-out", pem],
                    ["pkey", "-in", pem, "-pubout", "-out", pem.with_suffix(".pub")],
                ):
                    # OpenSSL from PATH, with this test's own words and files.
                    subprocess.run(["openssl", *argv], check=True)  # noqa: S603, S607  # a key made for this test
            (root / "src/overpressure").mkdir(parents=True)
            (root / "src/overpressure/build.sh").write_text("echo build\n")
            build = update.Build(
                sources=(("overpressure", root / "src/overpressure"),),
                epoch=1796167985,
                commit="2026.12.1-0-gabc",
                kernel={"Image.gz": "c" * 64},
            )
            made = root / "made"
            update.make(
                build,
                made,
                headset=CODENAME,
                version="2026.12.1",
                overpressure="2026.12.1",
                overpressure_commit="e" * 40,
            )
            update.sign(made, key)
            checks = Path(updater.__file__).parent / "runtime/usr/libexec/overpressure/update.sh"
            own = updater.Updater(paths=updater.Paths(checks=checks, key=key.with_suffix(".pub")))
            self.assertEqual(own.checked(made, CODENAME), "2026.12.1")
            with self.assertRaisesRegex(updater.Refused, "another headset"):
                own.checked(made, "hollywood")
            stranger = updater.Updater(paths=updater.Paths(checks=checks, key=other.with_suffix(".pub")))
            with self.assertRaisesRegex(updater.Refused, "signature does not check"):
                stranger.checked(made, CODENAME)


class StandaloneTests(unittest.TestCase):
    def test_the_updater_takes_the_standard_library_alone(self):
        # It runs on the headset, where nothing of overpressure is installed.
        source = Path(updater.__file__).read_text(encoding="utf-8")
        modules = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                modules |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.split(".")[0])
        self.assertLessEqual(modules, set(sys.stdlib_module_names) | {"__future__"})
        self.assertTrue(source.startswith("#!/usr/bin/python3\n"))


if __name__ == "__main__":
    unittest.main()

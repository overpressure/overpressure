# SPDX-License-Identifier: Unlicense
"""A headset's update: its reproducible build tree, its manifest and its signature (overpressure/update.py)."""

import contextlib
import dataclasses
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest import mock

from overpressure import update, updater

if TYPE_CHECKING:
    from overpressure.headset import Headset

EPOCH = 1796167985
SHA = "a" * 64
COMMIT = "b" * 40


def manifest(**changes: object) -> update.Manifest:
    """Return a valid manifest, with @p changes."""
    base = update.Manifest(
        headset="phoenix",
        version="2026.12.1",
        commit=COMMIT,
        epoch=EPOCH,
        overpressure="2026.12.1",
        overpressure_commit=COMMIT,
        recovery="2026.12.1",
        tree=SHA,
        tree_bytes=1234,
        kernel={"Image.gz": SHA, "sm8250-pico4-phoenix.dtb": SHA},
    )
    return dataclasses.replace(base, **changes)


class TreeTests(unittest.TestCase):
    """The build tree as the same bytes from the same files."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def checkout(self, name: str, order: tuple[str, ...]) -> Path:
        """Make a small checkout under @p name, its files made in @p order."""
        root = self.tmp / name
        for top in ("overpressure", "devices/fake"):
            (root / top).mkdir(parents=True, exist_ok=True)
        files = {
            "overpressure/build/build.sh": b"#!/bin/sh\necho build\n",
            "overpressure/update.py": b"print('update')\n",
            "overpressure/__pycache__/update.cpython-312.pyc": b"cache",
            "devices/fake/headset.json": b'{"codename": "fake"}\n',
            "devices/fake/.git/HEAD": b"ref: refs/heads/main\n",
        }
        for rel in order:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[rel])
        script = root / "overpressure/build/build.sh"
        if os.name == "posix" and script.exists():
            script.chmod(0o775)
        return root

    def tree(self, root: Path) -> bytes:
        out = io.BytesIO()
        sources = [("overpressure", root / "overpressure"), ("devices/fake", root / "devices/fake")]
        update.write_tree(out, sources, mtime=EPOCH, extra={"flavour": b"steamos"})
        return out.getvalue()

    def test_the_same_files_give_the_same_bytes(self) -> None:
        names = (
            "overpressure/build/build.sh",
            "overpressure/update.py",
            "overpressure/__pycache__/update.cpython-312.pyc",
            "devices/fake/headset.json",
            "devices/fake/.git/HEAD",
        )
        first = self.checkout("one", names)
        time.sleep(0.01)
        second = self.checkout("two", tuple(reversed(names)))  # made in another order, at another time
        os.utime(second / "overpressure/update.py", (1, 1))
        self.assertEqual(self.tree(first), self.tree(second))

    def test_the_tree_holds_the_files_sorted_as_root_s_at_one_time(self) -> None:
        root = self.checkout(
            "one", ("overpressure/update.py", "overpressure/build/build.sh", "devices/fake/headset.json")
        )
        data = self.tree(root)
        self.assertEqual(data[4:8], b"\0\0\0\0", "gzip's header carries no time")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            members = tar.getmembers()
        self.assertEqual(
            [m.name for m in members],
            [
                "overpressure",
                "overpressure/build",
                "overpressure/build/build.sh",
                "overpressure/update.py",
                "devices/fake",
                "devices/fake/headset.json",
                "flavour",
            ],
        )
        for member in members:
            self.assertEqual((member.mtime, member.uid, member.gid, member.uname, member.gname), (EPOCH, 0, 0, "", ""))
            self.assertIn(member.mode, (0o644, 0o755))
        self.assertEqual({m.name: m.mode for m in members if m.isdir()}["overpressure/build"], 0o755)
        if os.name == "posix":  # an executable stays one
            self.assertEqual({m.name: m.mode for m in members}["overpressure/build/build.sh"], 0o755)

    def test_caches_and_git_never_go_along(self) -> None:
        self.assertTrue(update.skipped("overpressure/__pycache__/x.pyc"))
        self.assertTrue(update.skipped("devices/fake/.git/HEAD"))
        self.assertTrue(update.skipped("overpressure/.ruff_cache"))
        self.assertFalse(update.skipped("overpressure/gitignore.py"))
        root = self.checkout("one", ("overpressure/__pycache__/update.cpython-312.pyc", "devices/fake/.git/HEAD"))
        with tarfile.open(fileobj=io.BytesIO(self.tree(root))) as tar:
            self.assertEqual(sorted(tar.getnames()), ["devices/fake", "flavour", "overpressure"])

    def test_a_tree_is_gzip_of_a_pax_tar(self) -> None:
        root = self.checkout("one", ("overpressure/update.py",))
        raw = gzip.decompress(self.tree(root))
        self.assertEqual(len(raw) % 512, 0)


class ManifestTests(unittest.TestCase):
    """The manifest's canonical bytes, what it accepts and what it checks."""

    def test_the_bytes_are_canonical_and_load_back(self) -> None:
        data = update.dumps(manifest())
        self.assertTrue(data.endswith(b"}\n"))
        self.assertNotIn(b"\r", data)
        self.assertEqual(data, (json.dumps(json.loads(data), indent=1, sort_keys=True) + "\n").encode())
        self.assertEqual(update.loads(data), manifest())
        self.assertEqual(update.dumps(update.loads(data)), data)

    def test_a_manifest_is_taken_only_exactly(self) -> None:
        good = json.loads(update.dumps(manifest()))
        cases = {
            "no JSON": b"{",
            "a list": b"[]",
            "a newer format": {**good, "format": update.FORMAT + 1},
            "an unknown field": {**good, "extra": 1},
            "a missing field": {k: v for k, v in good.items() if k != "tree"},
            "a short hash": {**good, "tree": "abc"},
            "an upper-case hash": {**good, "tree": SHA.upper()},
            "a string for a number": {**good, "tree_bytes": "1234"},
            "a bool for a number": {**good, "epoch": True},
            "no kernel files": {**good, "kernel": {}},
            "a bad kernel hash": {**good, "kernel": {"Image.gz": "x"}},
            "a codename with capitals": {**good, "headset": "Phoenix"},
            "a build stamp with a space": {**good, "commit": "2026 12"},
            "a short overpressure commit": {**good, "overpressure_commit": "abc123"},
        }
        for what, value in cases.items():
            data = value if isinstance(value, bytes) else json.dumps(value).encode()
            with self.subTest(what), self.assertRaises(ValueError):
                update.loads(data)

    def test_the_tree_and_the_kernel_are_checked_against_it(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        tree, image, dtb = tmp / update.TREE, tmp / "Image.gz", tmp / "phoenix.dtb"
        tree.write_bytes(b"tree")
        image.write_bytes(b"kernel")
        dtb.write_bytes(b"dtb")
        digest = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (tree, image, dtb)}
        good = manifest(tree=digest[tree], tree_bytes=4, kernel={"Image.gz": digest[image], "phoenix.dtb": digest[dtb]})
        files = {"Image.gz": image, "phoenix.dtb": dtb}
        self.assertEqual(update.problems(good, tree, files), [])
        self.assertEqual(update.problems(good, tree), [])
        tree.write_bytes(b"TREE")  # same size, other bytes
        self.assertEqual(update.problems(good, tree, files), [f"{update.TREE} is not the one the manifest names"])
        tree.write_bytes(b"tree")
        dtb.write_bytes(b"other")
        self.assertEqual(
            update.problems(good, tree, files), ["the kernel file phoenix.dtb is not the one the manifest names"]
        )
        self.assertEqual(update.problems(good, tree, {"Image.gz": image}), ["no kernel file phoenix.dtb"])
        self.assertEqual(update.problems(good, tmp / "none"), [f"no {update.TREE}"])


OPENSSL = shutil.which("openssl")


def keypair(folder: Path, name: str) -> tuple[Path, Path]:
    """Make an Ed25519 key pair in @p folder: its private and its public key (PEM)."""
    private, public = folder / f"{name}.pem", folder / f"{name}.pub"
    tool = OPENSSL or "openssl"
    for argv in (
        [tool, "genpkey", "-algorithm", "ed25519", "-out", str(private)],
        [tool, "pkey", "-in", str(private), "-pubout", "-out", str(public)],
    ):
        subprocess.run(argv, check=True, capture_output=True)  # noqa: S603  # OpenSSL, by path
    return private, public


@unittest.skipUnless(OPENSSL, "no openssl")
class SignatureTests(unittest.TestCase):
    """An update signed with the headset's key checks; anything else does not."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.key, self.public = keypair(self.tmp, "headset")
        _, self.other = keypair(self.tmp, "other")
        source = self.tmp / "checkout"
        (source / "overpressure").mkdir(parents=True)
        (source / "overpressure/build.sh").write_bytes(b"#!/bin/sh\n")
        self.build = update.Build(
            sources=(("overpressure", source / "overpressure"),),
            epoch=EPOCH,
            commit="2026.12.1-0-gabc",
            kernel={"Image.gz": SHA},
        )

    def made(self) -> Path:
        out = self.tmp / "out"
        update.make(
            self.build, out, headset="fake", version="2026.12.1", overpressure="2026.12.1", overpressure_commit=COMMIT
        )
        update.sign(out, self.key)
        return out

    def test_a_signed_update_checks_and_names_its_release(self) -> None:
        out = self.made()
        self.assertEqual((out / update.SIGNATURE).stat().st_size, update.SIGNATURE_BYTES)
        found = update.check(out, self.public)
        self.assertEqual((found.headset, found.version, found.recovery), ("fake", "2026.12.1", update.RECOVERY))
        self.assertEqual(found.tree, update.sha256_file(out / update.TREE))

    def test_another_key_a_changed_manifest_or_tree_is_refused(self) -> None:
        out = self.made()
        with self.assertRaisesRegex(ValueError, "signature does not check"):
            update.check(out, self.other)
        manifest = (out / update.MANIFEST).read_bytes()
        (out / update.MANIFEST).write_bytes(manifest.replace(b"2026.12.1", b"2026.12.9", 1))
        with self.assertRaisesRegex(ValueError, "signature does not check"):
            update.check(out, self.public)
        (out / update.MANIFEST).write_bytes(manifest)
        tree = (out / update.TREE).read_bytes()
        (out / update.TREE).write_bytes(tree[:-1] + bytes([tree[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "tree.tar.gz is not the one"):
            update.check(out, self.public)
        (out / update.SIGNATURE).unlink()
        with self.assertRaisesRegex(ValueError, "no manifest or no signature"):
            update.check(out, self.public)

    def test_the_release_s_file_holds_the_three_and_nothing_else(self) -> None:
        out = self.made()
        asset = update.pack(out, "fake-2026.12.1")
        self.assertEqual(asset.name, "fake-2026.12.1.update.tar")
        into = self.tmp / "staged"
        update.unpack(asset, into)
        self.assertEqual(update.check(into, self.public).version, "2026.12.1")
        extra = self.tmp / "extra.tar"
        with tarfile.open(extra, "w") as tar:
            tar.add(out / update.MANIFEST, update.MANIFEST)
            tar.add(out / update.TREE, "../escape")
        with self.assertRaisesRegex(ValueError, "is no update"):
            update.unpack(extra, self.tmp / "refused")
        self.assertFalse((self.tmp / "escape").exists())

    def test_the_command_makes_and_checks_a_headset_s_update(self) -> None:
        root = self.tmp / "devices/fake"
        root.mkdir(parents=True)
        (root / "headset.json").write_text('{"codename": "fake", "version": "2026.12.1"}', encoding="utf-8")
        headset = cast(
            "Headset",
            types.SimpleNamespace(root=root, info=types.SimpleNamespace(name="Fake"), update_build=lambda: self.build),
        )
        out = self.tmp / "release"
        # The overpressure release the update ships with: this checkout's, here a fixed one.
        with (
            mock.patch.object(update.version, "python_version", return_value="2026.12.1"),
            mock.patch.object(update.version, "commit", return_value=COMMIT),
        ):
            self.assertEqual(update.main(headset, ["make", str(out), "--key", str(self.key)]), 0)
        asset = out / "fake-2026.12.1.update.tar"
        self.assertTrue(asset.is_file())
        self.assertEqual(update.main(headset, ["check", str(asset), "--key", str(self.public)]), 0)
        self.assertEqual(update.main(headset, ["check", str(asset), "--key", str(self.other)]), 1)
        none = cast(
            "Headset",
            types.SimpleNamespace(root=root, info=types.SimpleNamespace(name="Fake"), update_build=lambda: None),
        )
        self.assertEqual(update.main(none, ["make", str(out), "--key", str(self.key)]), 1)

    def made_names(self, info: dict[str, str], *, checkout: dt.datetime | None = None) -> list[str]:
        """Make the fake headset's update from headset.json @p info, a Git checkout of @p checkout's time; its names."""
        root = self.tmp / "devices/fake"
        root.mkdir(parents=True, exist_ok=True)
        (root / "headset.json").write_text(json.dumps({"codename": "fake", **info}), encoding="utf-8")
        shutil.rmtree(root / ".git", ignore_errors=True)
        if checkout is not None:
            (root / ".git").mkdir()
        headset = cast(
            "Headset",
            types.SimpleNamespace(root=root, info=types.SimpleNamespace(name="Fake"), update_build=lambda: self.build),
        )
        out = self.tmp / "made"
        shutil.rmtree(out, ignore_errors=True)
        with (
            mock.patch.object(update.version, "python_version", return_value="2026.12.1"),
            mock.patch.object(update.version, "commit", return_value=COMMIT),
            mock.patch.object(update.version, "checkout_time", return_value=checkout),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(update.main(headset, ["make", str(out), "--key", str(self.key)]), 0)
        return sorted(path.name for path in out.iterdir())

    def test_a_preview_s_update_is_named_by_its_commit_s_time_as_its_image(self) -> None:
        when = dt.datetime(2026, 12, 3, 11, 54, tzinfo=dt.UTC)
        self.assertEqual(
            self.made_names({"version": "2026.12.1b2.dev0"}, checkout=when),
            ["fake-2026.12.1b2.dev202612031154.update.tar"],
        )
        # A release's archive of main: the time git archive wrote into headset.json.
        self.assertEqual(
            self.made_names({"version": "2026.12.1b2.dev0", "date": str(int(when.timestamp()))}),
            ["fake-2026.12.1b2.dev202612031154.update.tar"],
        )

    def test_a_release_s_update_keeps_its_plain_version(self) -> None:
        when = dt.datetime(2026, 12, 3, 11, 54, tzinfo=dt.UTC)
        self.assertEqual(self.made_names({"version": "2026.12.1b2"}, checkout=when), ["fake-2026.12.1b2.update.tar"])
        self.assertEqual(
            self.made_names({"version": "2026.12.1", "date": str(int(when.timestamp()))}), ["fake-2026.12.1.update.tar"]
        )

    def test_a_later_preview_s_update_is_offered_to_an_earlier_preview_and_not_back(self) -> None:
        earlier = dt.datetime(2026, 12, 3, 11, 54, tzinfo=dt.UTC)
        later = earlier + dt.timedelta(hours=5)
        name = self.made_names({"version": "2026.12.1b2.dev0"}, checkout=later)[0]
        version = name.removeprefix("fake-").removesuffix(".update.tar")
        feed = [{"tag_name": version, "prerelease": True, "assets": [{"name": name, "browser_download_url": "u"}]}]
        installed = update.version.preview_of("2026.12.1b2.dev0", earlier)  # as build-userspace.sh names the image
        offer = updater.newest(feed, installed, "fake")
        self.assertIsNotNone(offer)
        assert offer is not None
        self.assertEqual(offer.version, version)
        self.assertIsNone(updater.newest(feed, version, "fake"))
        backwards = self.made_names({"version": "2026.12.1b2.dev0"}, checkout=earlier)[0]
        feed[0]["tag_name"] = backwards.removeprefix("fake-").removesuffix(".update.tar")
        feed[0]["assets"][0]["name"] = backwards
        self.assertIsNone(updater.newest(feed, update.version.preview_of("2026.12.1b2.dev0", later), "fake"))


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Unlicense
"""A headset's update: its reproducible build tree and its manifest (overpressure/update.py)."""

import dataclasses
import gzip
import hashlib
import io
import json
import os
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from overpressure import update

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
            "a short commit": {**good, "commit": "abc123"},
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


if __name__ == "__main__":
    unittest.main()

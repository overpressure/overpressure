# SPDX-License-Identifier: Unlicense
"""overpressure.ota: OTA members checked against the zip, and partition images from a full OTA's block images.

The block images are applied as AOSP's updater writes them.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from overpressure import ota

if TYPE_CHECKING:
    from typing import Self

B = ota.BLOCK


class Host:
    """A host's answer to fastest()'s range: the archive's size, the seconds it takes, or a failure."""

    def __init__(self, size: int, seconds: float, clock: list[float], error: Exception | None = None) -> None:
        self.size, self.seconds, self.clock, self.error = size, seconds, clock, error

    def __enter__(self) -> Self:
        if self.error is not None:
            raise self.error
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Range": f"bytes 0-0/{self.size}"}

    def read(self, amount: int) -> bytes:
        self.clock[0] += self.seconds * amount / ota.PROBE  # the probe in pieces, at the host's rate
        return bytes(amount)


class MirrorTests(unittest.TestCase):
    def test_the_fastest_host_with_the_same_archive_wins(self):
        clock = [0.0]
        hosts = {
            "https://slow.example/a.zip": Host(1000, 1.2, clock),  # 3.5 MB/s
            "https://fast.example/a.zip": Host(1000, 0.2, clock),  # 21 MB/s
            "https://other.example/a.zip": Host(999, 0.1, clock),  # another archive, faster still
            "https://down.example/a.zip": Host(1000, 0, clock, TimeoutError("timed out")),
            "https://crawling.example/a.zip": Host(1000, 200, clock),  # 0.02 MB/s: measured for PROBE_SECONDS only
        }
        with mock.patch.object(ota.web, "open_once", lambda request, _timeout: hosts[request.full_url]):
            self.assertEqual(ota.fastest(list(hosts), 1000, lambda _m: None, clock=lambda: clock[0]), list(hosts)[1])
        self.assertLess(
            clock[0], 1.5 + 2 * ota.PROBE_SECONDS
        )  # the crawling host: its time and one more piece, not 200 s
        with (
            mock.patch.object(ota.web, "open_once", lambda request, _timeout: hosts[request.full_url]),
            self.assertRaises(OSError),
        ):
            ota.fastest(["https://down.example/a.zip"], 1000, lambda _m: None)


class TransferListTests(unittest.TestCase):
    def test_new_blocks_in_order_zero_and_erase_left_empty(self):
        data = b"".join(bytes([i + 1]) * B for i in range(3))
        transfer = "4\n8\n0\n0\nerase 2,0,8\nnew 2,5,7\nzero 2,0,2\nnew 2,2,3\n"
        out = io.BytesIO()
        size = ota.apply_transfer_list(transfer, io.BytesIO(data), out)
        image = out.getvalue()
        self.assertEqual(size, 8 * B)
        self.assertEqual(len(image), 8 * B)
        self.assertEqual(image[5 * B : 6 * B], b"\x01" * B)
        self.assertEqual(image[6 * B : 7 * B], b"\x02" * B)
        self.assertEqual(image[2 * B : 3 * B], b"\x03" * B)
        self.assertEqual(image[0 : 2 * B], bytes(2 * B))
        self.assertEqual(image[7 * B :], bytes(B))

    def test_blocks_beyond_the_headers_count_stay_in_the_image(self):
        # The header counts the blocks the update writes; a list that erases others ends further out (PICO OS
        # 5.13.7's system: dm-verity's FEC and the AVB footer in the partition's last blocks).
        data = bytes([1]) * B + bytes([2]) * B
        out = io.BytesIO()
        size = ota.apply_transfer_list("4\n2\n0\n0\nerase 2,1,5\nnew 4,0,1,5,6\nzero 2,1,5\n", io.BytesIO(data), out)
        self.assertEqual(size, 6 * B)
        self.assertEqual(out.getvalue()[5 * B :], bytes([2]) * B)

    def test_short_data_and_unknown_commands_refused(self):
        with self.assertRaises(ValueError):
            ota.apply_transfer_list("4\n4\n0\n0\nnew 2,0,2\n", io.BytesIO(bytes(B)), io.BytesIO())
        with self.assertRaises(ValueError):
            ota.apply_transfer_list("4\n4\n0\n0\nmove 2,0,1\n", io.BytesIO(), io.BytesIO())
        with self.assertRaisesRegex(ValueError, "malformed range set"):
            ota.apply_transfer_list("4\n4\n0\n0\nnew 3,0,2,5\n", io.BytesIO(bytes(4 * B)), io.BytesIO())


def ext4_blocks(blocks: int) -> bytes:
    """Return a partition's new data: @p blocks blocks with an ext4 superblock magic in the first."""
    data = bytearray(blocks * B)
    data[0x438:0x43A] = b"\x53\xef"
    data[B:] = bytes(range(256)) * ((blocks - 1) * B // 256)
    return bytes(data)


class RebuildImageTests(unittest.TestCase):
    """The block image decompressed by the brotli package, or by the brotli command without it."""

    def setUp(self):
        self.brotli = ota.brotli_module()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.data = ext4_blocks(40)
        (self.dir / "system.transfer.list").write_bytes(b"4\n40\n0\n0\nnew 2,0,40\n")

    def write(self, payload: bytes) -> None:
        (self.dir / "system.new.dat.br").write_bytes(payload)

    @unittest.skipUnless(ota.brotli_module(), "the brotli package (uv sync) is not installed")
    def test_the_package_streams_the_image(self):
        assert self.brotli is not None
        self.write(self.brotli.compress(self.data))
        ota.rebuild_image(self.dir, "system", self.dir / "system.img", lambda _line: None)
        self.assertEqual((self.dir / "system.img").read_bytes(), self.data)

    @unittest.skipUnless(ota.brotli_module(), "the brotli package (uv sync) is not installed")
    def test_bounded_reads_give_the_whole_stream(self):
        assert self.brotli is not None
        big = bytes(3 * ota.CHUNK) + self.data  # zeros: a high ratio, more output than one call's limit
        reader = ota.BrotliReader(io.BytesIO(self.brotli.compress(big)), self.brotli, chunk=7)
        parts = []
        while True:
            part = reader.read(100_000)
            if not part:
                break
            self.assertLessEqual(len(part), 100_000)
            parts.append(part)
        self.assertEqual(b"".join(parts), big)
        self.assertEqual(ota.BrotliReader(io.BytesIO(self.brotli.compress(big)), self.brotli).read(), big)

    @unittest.skipUnless(ota.brotli_module(), "the brotli package (uv sync) is not installed")
    def test_truncated_corrupt_and_overlong_streams_are_refused(self):
        assert self.brotli is not None
        packed = self.brotli.compress(self.data)
        for payload, error in (
            (packed[: len(packed) // 2], "ends|before"),
            (b"\xff" * 64, "corrupt|ends"),
            (self.brotli.compress(self.data + bytes(B)), "more data"),
        ):
            with self.subTest(error=error):
                self.write(payload)
                with self.assertRaisesRegex(ValueError, error):
                    ota.rebuild_image(self.dir, "system", self.dir / "system.img", lambda _line: None)
                self.assertFalse((self.dir / "system.img").exists())

    def test_the_command_without_the_package(self):
        self.write(b"compressed")
        calls = []

        class Brotli:
            def __init__(self, argv: list[str], stdin: int, stdout: int) -> None:
                assert stdin == subprocess.DEVNULL  # it reads the file, never the engine's stdin
                calls.append((argv, stdout))
                self.stdout = io.BytesIO(outer.data)

            def wait(self) -> int:
                return 0

        outer = self
        with mock.patch.object(ota.subprocess, "Popen", Brotli):
            ota.rebuild_image(
                self.dir,
                "system",
                self.dir / "system.img",
                lambda _line: None,
                package=lambda: None,
                which=lambda _name: "/usr/bin/brotli",
            )
        self.assertEqual((self.dir / "system.img").read_bytes(), self.data)
        self.assertEqual(calls[0][0], ["/usr/bin/brotli", "-d", "-c", str(self.dir / "system.new.dat.br")])

    def test_neither_package_nor_command_says_how_to_get_one(self):
        self.write(b"compressed")
        with self.assertRaisesRegex(SystemExit, "brotli"):
            ota.rebuild_image(
                self.dir,
                "system",
                self.dir / "system.img",
                lambda _line: None,
                package=lambda: None,
                which=lambda _n: None,
            )


def field(number: int, value: int | bytes) -> bytes:
    """Encode one protobuf field: a varint for a number below 128, else length-delimited bytes."""
    if isinstance(value, int):
        return bytes([number << 3, value])
    return bytes([number << 3 | 2, len(value)]) + value


class BarePayloadTests(unittest.TestCase):
    def test_a_bare_payload_gives_the_partition_asked_for(self):
        def partition(name: str, offset: int) -> bytes:
            extent = field(1, 0) + field(2, 1)
            operation = field(1, 0) + field(2, offset) + field(3, 8) + field(6, extent)
            return field(1, name.encode()) + field(7, field(1, 8)) + field(8, operation)

        manifest = field(3, 8) + field(13, partition("boot", 0)) + field(13, partition("recovery", 8))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "payload.bin"
            path.write_bytes(b"CrAU" + struct.pack(">QQI", 2, len(manifest), 0) + manifest + b"bootbootrecovery")

            def log(_line: str) -> None:
                return None

            self.assertEqual(ota.fetch_boot_image(str(path), log=log), b"bootboot")
            self.assertEqual(ota.fetch_boot_image(str(path), log=log, partition="recovery"), b"recovery")


class ZipImageTests(unittest.TestCase):
    def test_either_image_out_of_an_ota_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            zip_path = Path(temp) / "ota.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("boot.img", b"ANDROID!boot")
                zf.writestr("recovery.img", b"ANDROID!recovery")

            def log(_line: str) -> None:
                return None

            self.assertEqual(ota.fetch_boot_image(str(zip_path), log=log), b"ANDROID!boot")
            self.assertEqual(ota.fetch_boot_image(str(zip_path), log=log, partition="recovery"), b"ANDROID!recovery")


class ExtractTests(unittest.TestCase):
    def test_copied_members_land_with_a_manifest_and_are_kept(self):
        with tempfile.TemporaryDirectory() as temp:
            zip_path, out = Path(temp) / "ota.zip", Path(temp) / "stock"
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("boot.img", b"ANDROID!" + bytes(5000))
                zf.writestr("firmware-update/NON-HLOS.bin", b"modem" * 1000)
                zf.writestr("unused.bin", b"x")
            copied = {"boot.img": "boot.img", "modem.bin": "firmware-update/NON-HLOS.bin"}
            manifest = ota.extract("build-1", str(zip_path), out, copied, {}, log=lambda _line: None)
            self.assertEqual(sorted(manifest["files"]), ["boot.img", "modem.bin"])
            self.assertEqual((out / "modem.bin").read_bytes(), b"modem" * 1000)
            self.assertEqual(json.loads((out / "manifest.json").read_text())["firmware"], "build-1")
            self.assertFalse((out / "download" / "unused.bin").exists())
            # A member already downloaded intact is kept; a corrupt one is fetched again.
            (out / "download" / "boot.img").write_bytes(b"corrupt")
            kept = out / "download" / "firmware-update" / "NON-HLOS.bin"
            os.utime(kept, ns=(10**18, 10**18))
            ota.extract("build-1", str(zip_path), out, copied, {}, log=lambda _line: None)
            self.assertEqual(kept.stat().st_mtime_ns, 10**18)
            self.assertEqual((out / "boot.img").read_bytes()[:8], b"ANDROID!")

    def test_members_for_copies_and_block_images(self):
        members = set(ota.members_needed({"a.bin": "dir/a.bin"}, {"system.img": "system"}))
        self.assertEqual(members, {"dir/a.bin", "system.new.dat.br", "system.transfer.list"})


class Remote(ota.payload.Source):
    """A zip as a server gives it: parallel reads, each recorded; @p broken offsets fail once."""

    parallel = True

    def __init__(self, data: bytes, broken: tuple[int, ...] = ()) -> None:
        self.data, self.size, self.broken, self.reads = data, len(data), set(broken), []

    def read_at(self, offset: int, length: int) -> bytes:
        self.reads.append(offset)
        if offset in self.broken:
            self.broken.discard(offset)
            msg = "connection reset"
            raise OSError(msg)
        return self.data[offset : offset + length]


class ParallelDownloadTests(unittest.TestCase):
    """A member in parts over several connections, resumed after an interruption, refused when corrupt."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        chunk = mock.patch.object(ota, "CHUNK", 1000)
        chunk.start()
        self.addCleanup(chunk.stop)
        self.member = bytes(range(256)) * 40  # ten parts and a bit
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("system.new.dat.br", self.member)
            archive.writestr("system.transfer.list", b"4\n1\n0\n0\n" * 300, zipfile.ZIP_DEFLATED)
        self.zip = buffer.getvalue()

    def download(self, src: Remote, name: str) -> Path:
        info = ota.zip_infos(ota.payload.FileSource(str(self.zip_file())))[name]
        path = self.dir / "download" / name
        ota.download_member(src, info, path, log=lambda _line: None)
        return path

    def zip_file(self) -> Path:
        path = self.dir / "ota.zip"
        path.write_bytes(self.zip)
        return path

    def test_parts_resume_after_a_failed_one(self):
        # The last of eleven parts fails: it starts only once three of the first eight are written.
        start = self.zip.index(self.member)
        broken = Remote(self.zip, broken=(start + 10000,))
        with self.assertRaisesRegex(OSError, "connection reset"):
            self.download(broken, "system.new.dat.br")
        resumed = Remote(self.zip)
        path = self.download(resumed, "system.new.dat.br")
        self.assertEqual(path.read_bytes(), self.member)
        self.assertIn(start + 10000, resumed.reads)
        self.assertLessEqual(len([r for r in resumed.reads if r >= start]), 8)  # not the parts already there
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["system.new.dat.br"])

    def test_a_deflated_member_is_inflated_and_a_corrupt_one_removed(self):
        self.assertEqual(self.download(Remote(self.zip), "system.transfer.list").read_bytes(), b"4\n1\n0\n0\n" * 300)
        start = self.zip.index(self.member)
        corrupt = self.zip[:start] + b"x" + self.zip[start + 1 :]
        with self.assertRaisesRegex(ValueError, "CRC/size mismatch"):
            self.download(Remote(corrupt), "system.new.dat.br")
        self.assertFalse(any((self.dir / "download").glob("system.new.dat.br*")))


class PinnedMemberTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = b"the loader"
        self.item = ota.PinnedMember(
            "https://vendor.example/ota.zip", "dir/loader.elf", len(self.data), hashlib.sha256(self.data).hexdigest()
        )
        self.reads = []

    def read(self, item: ota.PinnedMember) -> bytes:
        self.reads.append(item)
        return self.data

    def test_the_member_is_hash_checked_before_it_is_written(self):
        path = self.root / "assets" / "loader.elf"
        lines = []
        self.assertEqual(ota.fetch_pinned(self.item, path, lines.append, self.read), path)
        self.assertEqual((path.read_bytes(), self.reads), (self.data, [self.item]))
        ota.fetch_pinned(self.item, path, lines.append, self.read)
        self.assertEqual(len(self.reads), 1)  # already there: not read again
        other = self.root / "other.elf"
        for data in (b"another file", self.data + b"\0"):
            self.data = data
            with self.assertRaisesRegex(
                ValueError, "dir/loader.elf from https://vendor.example/ota.zip is not the known"
            ):
                ota.fetch_pinned(self.item, other, lines.append, self.read)
            self.assertFalse(other.exists())

    def test_a_pinned_member_is_read_from_its_zip(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("dir/loader.elf", self.data)
        zip_path = self.root / "ota.zip"
        zip_path.write_bytes(buffer.getvalue())
        item = ota.PinnedMember(str(zip_path), self.item.member, self.item.size, self.item.sha256)
        self.assertEqual(ota.read_pinned(item, log=lambda _line: None), self.data)

    def zip_with(self, name: str, members: dict[str, bytes]) -> str:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for member, data in members.items():
                archive.writestr(member, data)
        path = self.root / name
        path.write_bytes(buffer.getvalue())
        return str(path)

    def file_with(self, name: str, data: bytes) -> str:
        path = self.root / name
        path.write_bytes(data)
        return str(path)

    def test_a_plugin_adds_its_own_fields_to_a_pinned_member(self):
        @dataclasses.dataclass(frozen=True)
        class Own(ota.PinnedMember):
            setting: str

        own = Own("https://vendor.example/ota.zip", "loader.elf", 1, "00", "loader", copies=("https://copy.example/x",))
        self.assertEqual((own.setting, own.mirrors, own.copies), ("loader", (), ("https://copy.example/x",)))

    def test_each_source_that_fails_is_left_out_until_one_gives_the_known_file(self):
        item = ota.PinnedMember(
            self.zip_with("another.zip", {"dir/loader.elf": b"another loader"}),  # another build in its place
            "dir/loader.elf",
            len(self.data),
            self.item.sha256,
            mirrors=(str(self.root / "gone.zip"), self.zip_with("without.zip", {"dir/other": b""})),
            copies=(self.file_with("short.elf", self.data[:-1]), self.file_with("loader.elf", self.data)),
        )
        lines = []
        self.assertEqual(ota.read_pinned(item, lines.append), self.data)
        left_out = [line for line in lines if line.endswith("left out for this run")]
        self.assertEqual(len(left_out), 4, lines)  # the zips, then the copies, local files in their order
        self.assertIn("another file (SHA-256", left_out[0])
        self.assertIn("no dir/loader.elf in its zip", left_out[2])
        self.assertIn(f"another file ({len(self.data) - 1} bytes)", left_out[3])
        self.assertIn("loader.elf: 10 bytes, SHA-256 checked", lines[-1])

        broken = dataclasses.replace(item, copies=item.copies[:1])
        with self.assertRaisesRegex(ota.web.DownloadError, "none of its 4 sources gives the known file"):
            ota.read_pinned(broken, lambda _line: None)
        with self.assertRaisesRegex(ota.web.DownloadError, "none of its 4 sources"):
            ota.fetch_pinned(broken, self.root / "assets" / "loader.elf", lambda _line: None)
        self.assertFalse((self.root / "assets" / "loader.elf").exists())

    def test_the_fastest_source_is_read_first_and_a_host_that_fails_its_probe_never(self):
        clock = [0.0]
        local = {
            "https://slow.example/ota.zip": self.zip_with("ota.zip", {"dir/loader.elf": self.data}),
            "https://fast.example/loader.elf": self.file_with("fast.elf", self.data),
        }
        hosts = {
            "https://slow.example/ota.zip": Host(5000, 2.0, clock),
            "https://down.example/ota.zip": Host(5000, 0, clock, TimeoutError("timed out")),
            "https://fast.example/loader.elf": Host(len(self.data), 0.1, clock),
            "https://other.example/loader.elf": Host(len(self.data) + 1, 0.01, clock),  # another file, faster still
        }
        item = ota.PinnedMember(
            "https://slow.example/ota.zip",
            "dir/loader.elf",
            len(self.data),
            self.item.sha256,
            mirrors=("https://down.example/ota.zip",),
            copies=("https://other.example/loader.elf", "https://fast.example/loader.elf"),
        )
        opened = []

        def open_source(url: str, _log: object) -> ota.payload.Source:
            opened.append(url)
            return ota.payload.FileSource(local[url])

        with (
            mock.patch.object(ota.web, "open_once", lambda request, _timeout: hosts[request.full_url]),
            mock.patch.object(ota.payload, "open_source", open_source),
        ):
            self.assertEqual(ota.read_pinned(item, lambda _line: None, clock=lambda: clock[0]), self.data)
            self.assertEqual(opened, ["https://fast.example/loader.elf"])
            local["https://fast.example/loader.elf"] = self.file_with("bad.elf", b"x" * len(self.data))
            opened.clear()
            self.assertEqual(ota.read_pinned(item, lambda _line: None, clock=lambda: clock[0]), self.data)
            self.assertEqual(opened, ["https://fast.example/loader.elf", "https://slow.example/ota.zip"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Unlicense
"""Stock firmware from a vendor's OTA: a partition's image, or a full block OTA's partitions.

Android OTAs come in two kinds. A classic (non-A/B) block OTA is a zip whose members are the
small images (``boot.img``, ``recovery.img``, firmware files) and, per big partition, a
brotli-compressed ``NAME.new.dat.br`` with the ``NAME.transfer.list`` that places its blocks.
An A/B OTA holds a ``payload.bin`` (:mod:`overpressure.payload`). For URLs only what is needed is
downloaded (HTTP Range requests: the zip's central directory and the members, a member's parts
over several connections at once, resumed after an interruption), and every member is checked
against the CRC-32 the zip records; the brotli package (pinned, see pyproject.toml)
decompresses the block images, the brotli command where a Python lacks it. A headset keeps a
catalog of its vendor's builds (``{"builds": {NAME: {"url": ...}}}``) and says which members it
needs. A PinnedMember is one
file out of a remote zip, pinned by its size and SHA-256 and checked before it is written; it may have
several sources (the same zip on other hosts, the file itself elsewhere), tried fastest first, each one
that fails left out for the run.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import shutil
import struct
import subprocess
import time
import urllib.request
import zipfile
import zlib
from concurrent import futures
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

from . import payload, progress, web

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence

CHUNK = 8 * 1024 * 1024
#: Range requests one member downloads with at once: PICO's server gives each connection about 3 MB/s.
CONNECTIONS = 8
#: The share of an extraction's progress its downloads stand for; rebuilding the block images has the rest.
DOWNLOADS = 0.85
BLOCK = 4096
#: The transfer list versions AOSP's block OTAs write.
TRANSFER_LIST_VERSIONS = range(1, 5)
#: From this version on, two more header lines count the stash.
TRANSFER_LIST_STASH_VERSION = 2


def load_catalog(path: str | os.PathLike[str]) -> dict:
    """Return a headset's catalog of its vendor's builds: name -> {"url": ..., ...}."""
    return json.loads(Path(path).read_text(encoding="utf-8"))["builds"]


#: How much of each host fastest() reads, from the archive's middle: enough to tell 3 MB/s from 20 MB/s.
PROBE = 4 << 20
#: How long a host may take to answer the probe at all.
PROBE_SECONDS = 15


def sources(build: Mapping[str, Any]) -> list[str]:
    """Return a catalog build's URLs: its url, then its mirrors (the same archive on the vendor's other hosts)."""
    return [build["url"], *build.get("mirrors", ())]


def _where(url: str) -> str:
    """Return a source's host for the log: plain HTTP said as such, a local file by its path."""
    if url.startswith("https://"):
        return url.split("/")[2]
    if url.startswith("http://"):
        return f"{url.split('/')[2]} (plain HTTP)"
    return url


def _rates(
    urls: Sequence[str],
    size: int | None,
    log: Callable[[str], None],
    *,
    probe: int,
    clock: Callable[[], float],
) -> list[tuple[float, str]]:
    """Return each URL of @p urls that answers, with its rate in bytes per second, in the order of @p urls.

    One range of @p probe bytes, from the middle of a file of @p size bytes (from its start when @p size is
    None: any size then), for at most PROBE_SECONDS. A host that answers with another size (another file), an
    error or nothing is left out and logged; a local file is not probed and counts as the fastest.
    """
    rates: list[tuple[float, str]] = []
    start = 0 if size is None else max(0, size // 2 - probe // 2)
    for url in urls:
        if not url.startswith(("http://", "https://")):
            rates.append((float("inf"), url))
            continue
        request = urllib.request.Request(  # noqa: S310  # http(s), checked above
            url, headers={"Range": f"bytes={start}-{start + probe - 1}", "User-Agent": payload.USER_AGENT}
        )
        began = clock()
        read = 0
        try:
            with web.open_once(request, PROBE_SECONDS) as answer:
                total = answer.headers.get("Content-Range", "").rpartition("/")[2]
                # A slow host is measured by what it sends within PROBE_SECONDS, not waited for to the end.
                while read < probe and clock() - began < PROBE_SECONDS:
                    chunk = answer.read(min(256 << 10, probe - read))
                    if not chunk:
                        break
                    read += len(chunk)
        except (OSError, http.client.HTTPException) as exc:
            log(f"  {_where(url)}: {web.describe(exc)}")
            continue
        if not read:
            log(f"  {_where(url)}: sends nothing, left out")
            continue
        if size is not None and total != str(size):
            log(f"  {_where(url)}: {total} bytes, not {size}: another file, left out")
            continue
        rate = read / max(clock() - began, 1e-6)
        log(f"  {_where(url)}: {rate / 1e6:.1f} MB/s")
        rates.append((rate, url))
    return rates


def fastest(
    urls: Sequence[str],
    size: int,
    log: Callable[[str], None] = print,
    *,
    probe: int = PROBE,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Return the URL of @p urls that serves the archive fastest, by one range of @p probe bytes from its middle.

    A host that answers with another size than @p size (another archive), an error or no answer within
    PROBE_SECONDS is left out; what is read from the one chosen is checked as everywhere else (CRC-32, pins).
    Raises OSError when no host answers.
    """
    rates = _rates(urls, size, log, probe=probe, clock=clock)
    if not rates:
        msg = f"none of the archive's {len(urls)} hosts answers"
        raise OSError(msg)
    return max(rates, key=lambda rate: rate[0])[1]


def _member_start(src: payload.Source, info: zipfile.ZipInfo) -> int:
    """Where a zip member's data begins, after its local file header."""
    local = src.read_at(info.header_offset, 30)
    if local[:4] != b"PK\x03\x04":
        msg = f"bad local file header for {info.filename}"
        raise ValueError(msg)
    name_len, extra_len = struct.unpack_from("<HH", local, 26)
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        msg = f"{info.filename}: unsupported zip compression method {info.compress_type}"
        raise ValueError(msg)
    return info.header_offset + 30 + name_len + extra_len


def stream_member(
    src: payload.Source,
    info: zipfile.ZipInfo,
    out: IO[bytes],
    log: Callable[[str], None] = print,
    meter: progress.Meter | None = None,
) -> None:
    """Write a zip member's data into @p out, checked against its CRC-32; @p meter counts what is downloaded."""
    start = _member_start(src, info)
    inflater = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    crc, done, written = 0, 0, 0
    while done < info.compress_size:
        chunk = src.read_at(start + done, min(CHUNK, info.compress_size - done))
        done += len(chunk)
        data = inflater.decompress(chunk) if inflater else chunk
        crc = zlib.crc32(data, crc)
        out.write(data)
        written += len(data)
        if meter is not None:
            meter.add(len(chunk))
        elif done % (256 * 1024 * 1024) < CHUNK or done == info.compress_size:
            log(f"  {info.filename}: {done * 100 // max(info.compress_size, 1):3d}% ({done / 1e6:.0f} MB)")
    if inflater:
        tail = inflater.flush()
        crc = zlib.crc32(tail, crc)
        out.write(tail)
        written += len(tail)
    if written != info.file_size or crc != info.CRC:
        msg = f"{info.filename}: CRC/size mismatch after download (corrupt transfer?)"
        raise ValueError(msg)


def zip_infos(src: payload.Source) -> dict[str, zipfile.ZipInfo]:
    """Return a zip's members by name, from its central directory."""
    with zipfile.ZipFile(io.BufferedReader(payload.SourceFile(src), buffer_size=65536)) as zf:
        return {info.filename: info for info in zf.infolist()}


def read_member(src: payload.Source, name: str, log: Callable[[str], None] = print) -> bytes:
    """Return a zip member's data, checked against its CRC-32."""
    info = zip_infos(src)[name]
    log(f"  {name}: {info.compress_size / 1e6:.1f} MB compressed, {info.file_size / 1e6:.1f} MB unpacked")
    out = io.BytesIO()
    stream_member(src, info, out, log)
    log(f"  {name}: CRC-32 {info.CRC:08x} verified against the zip directory")
    return out.getvalue()


#: How much of each pinned member's source the ranking reads: a member is a few hundred kB, so how soon a host
#: answers counts as much as its rate.
PINNED_PROBE = 1 << 20


@dataclass(frozen=True)
class PinnedMember:
    """One file in a vendor's remote zip, pinned by its size and SHA-256.

    Since interface 2.4 it may have more sources than its zip at @p url: @p mirrors, the same zip on other hosts,
    and @p copies, URLs that serve the file itself. Both are keyword-only, so a subclass adds its own fields.
    """

    url: str
    member: str
    size: int
    sha256: str
    mirrors: tuple[str, ...] = field(default=(), kw_only=True)
    copies: tuple[str, ...] = field(default=(), kw_only=True)


def _read_copy(url: str, size: int, log: Callable[[str], None]) -> bytes:
    """Return a pinned member's copy: the file itself at @p url, which must be @p size bytes."""
    src = payload.open_source(url, log)
    if src.size != size:
        msg = f"another file ({src.size} bytes)"
        raise ValueError(msg)
    return src.read_at(0, size)


def read_pinned(
    item: PinnedMember,
    log: Callable[[str], None] = print,
    *,
    probe: int = PINNED_PROBE,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Return a pinned member's data from the fastest of its sources that gives the known file.

    Every source is ranked by one range of @p probe bytes (a host that does not answer, or a copy of another
    size, is left out), then read fastest first: the member out of a zip over HTTP ranges (CRC-32 checked), a
    copy whole, each checked against the size and SHA-256. A source that fails or gives another file is left
    out for the run and the next one is read. Raises web.DownloadError (an OSError) when none gives it.
    """
    zips = (item.url, *item.mirrors)
    count = len(zips) + len(item.copies)
    log(f"{item.member}: {count} source{'s' if count > 1 else ''}")
    ranked = sorted(
        [
            *_rates(zips, None, log, probe=probe, clock=clock),
            *_rates(item.copies, item.size, log, probe=probe, clock=clock),
        ],
        key=lambda rate: -rate[0],
    )
    for _rate, url in ranked:
        try:
            if url in item.copies:
                data = _read_copy(url, item.size, log)
            else:
                data = read_member(payload.open_source(url, log), item.member, log)
        except KeyError:
            log(f"  {_where(url)}: no {item.member} in its zip, left out for this run")
            continue
        except (OSError, http.client.HTTPException, ValueError, zipfile.BadZipFile) as exc:
            log(f"  {_where(url)}: {web.describe(exc)}, left out for this run")
            continue
        found = hashlib.sha256(data).hexdigest()
        if found != item.sha256 or len(data) != item.size:
            log(f"  {_where(url)}: another file (SHA-256 {found}), left out for this run")
            continue
        log(f"  {item.member} from {_where(url)}: {item.size} bytes, SHA-256 checked")
        return data
    msg = f"{item.member}: none of its {count} sources gives the known file (each one's reason is logged above)"
    raise web.DownloadError(msg)


def fetch_pinned[P: PinnedMember](
    item: P, path: Path, log: Callable[[str], None] = print, read: Callable[[P], bytes] | None = None
) -> Path:
    """Put a pinned member at @p path unless it is there already; return the path.

    Only its member is read from an archive (@p read, by default read_pinned: the fastest of its sources that
    gives the known file), a few MB of an archive of gigabytes. A size or hash mismatch writes nothing.
    """
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == item.sha256:
        log(f"{path}: already there")
        return path
    data = read(item) if read is not None else read_pinned(item, log)
    found = hashlib.sha256(data).hexdigest()
    if found != item.sha256 or len(data) != item.size:
        msg = f"{item.member} from {item.url} is not the known file (SHA-256 {found}): nothing written"
        raise ValueError(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    log(f"{path}: {item.size} bytes, SHA-256 checked")
    return path


def fetch_boot_image(
    location: str, cache_dir: str | None = None, log: Callable[[str], None] = print, partition: str = "boot"
) -> bytes:
    """Return the raw stock boot.img, or another partition's image such as recovery's.

    LOCATION is an .img file, an OTA zip or payload, or the URL of one.
    """
    cached: Path | None = None
    if cache_dir and location.startswith(("http://", "https://")):
        key = location.rstrip("/").rsplit("/", 1)[-1]
        cached = Path(cache_dir, "stock", f"{key}.{partition}.img")
        if cached.exists():
            log(f"  using cached {cached}")
            return cached.read_bytes()

    src = payload.open_source(location, log)
    magic = src.read_at(0, 8)
    if magic == b"ANDROID!":
        data = src.read_at(0, src.size)
    elif magic[:4] == payload.PAYLOAD_MAGIC:
        data = payload.extract_partition(payload.read_payload(src), partition, log)
    elif magic[:4] == b"PK\x03\x04":
        names = set(zip_infos(src))
        if f"{partition}.img" in names:
            data = read_member(src, f"{partition}.img", log)
        elif "payload.bin" in names:
            data = payload.extract_partition(payload.read_payload(payload.payload_from(location, log)), partition, log)
        else:
            msg = f"zip contains neither {partition}.img nor payload.bin"
            raise ValueError(msg)
    else:
        msg = f"{location}: not a boot image, OTA zip or payload (magic {magic!r})"
        raise ValueError(msg)

    if isinstance(src, payload.HttpSource):
        log(f"  downloaded {src.downloaded / 1e6:.1f} MB of a {src.size / 1e9:.2f} GB file")
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        part = cached.with_name(cached.name + ".part")
        part.write_bytes(data)
        part.replace(cached)
    return data


def parse_rangeset(text: str) -> list[tuple[int, int]]:
    """Return a transfer list's range set ("4,0,10,20,30": two ranges) as (first, end) block pairs."""
    values = [int(v) for v in text.split(",")]
    if values[0] != len(values) - 1 or values[0] % 2:
        msg = f"malformed range set {text!r}"
        raise ValueError(msg)
    return [(values[i], values[i + 1]) for i in range(1, len(values), 2)]


def _highest_block(commands: list[str]) -> int:
    """Return the end of the highest block range @p commands name.

    A transfer list's header counts the blocks the update writes, not the partition: a list that erases blocks it
    does not write counts fewer, and its last blocks (dm-verity's FEC, the AVB footer) lie beyond the count.
    """
    ends = [
        end
        for line in commands
        if line.partition(" ")[2].strip()
        for _first, end in parse_rangeset(line.partition(" ")[2])
    ]
    return max(ends, default=0)


def apply_transfer_list(transfer_list: str, new_data: IO[bytes], out: IO[bytes]) -> int:
    """Rebuild a partition image from a full OTA's transfer list and its decompressed new data.

    As AOSP's block-based OTA writes it: 'new' takes the next blocks of the data in order, 'zero'
    and 'erase' leave zeros. Returns the image's size in bytes.
    """
    lines = transfer_list.splitlines()
    version, total = int(lines[0]), int(lines[1])
    if version not in TRANSFER_LIST_VERSIONS:
        msg = f"unsupported transfer list version {version}"
        raise ValueError(msg)
    commands = lines[4:] if version >= TRANSFER_LIST_STASH_VERSION else lines[2:]
    for line in commands:
        if not line.strip():
            continue
        cmd, _, arg = line.partition(" ")
        if cmd == "new":
            for first, end in parse_rangeset(arg):
                out.seek(first * BLOCK)
                left = (end - first) * BLOCK
                while left:
                    data = new_data.read(min(left, CHUNK))
                    if not data:
                        msg = "the new data ends before the transfer list"
                        raise ValueError(msg)
                    out.write(data)
                    left -= len(data)
        elif cmd in ("zero", "erase"):
            continue  # a fresh file is zero already
        else:
            msg = f"a full OTA's transfer list has no {cmd!r} command"
            raise ValueError(msg)
    size = max(total, _highest_block(commands)) * BLOCK
    out.seek(0, io.SEEK_END)
    if out.tell() < size:  # trailing zero blocks: extend (truncate need not)
        out.seek(size - 1)
        out.write(b"\0")
    out.truncate(size)
    return size


def member_ok(path: Path, info: zipfile.ZipInfo) -> bool:
    """Tell whether PATH holds the member already: its size and CRC-32 match."""
    if not path.exists() or path.stat().st_size != info.file_size:
        return False
    crc = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            crc = zlib.crc32(chunk, crc)
    return crc == info.CRC


def _parts_there(raw: Path, size: int) -> set[int]:
    """Return the parts an interrupted download left in @p raw (RAW.parts); start it afresh without."""
    record = raw.with_name(raw.name + "s")
    count = -(-size // CHUNK)
    if record.exists() and raw.exists() and raw.stat().st_size == size:
        return {int(n) for n in record.read_text(encoding="ascii").split() if n.isdigit() and int(n) < count}
    record.unlink(missing_ok=True)
    with raw.open("wb") as out:
        out.truncate(size)
    return set()


def _fetch_parts(  # noqa: PLR0913  # the range, where it goes; what to tell keyword-only
    src: payload.Source,
    start: int,
    size: int,
    raw: Path,
    *,
    log: Callable[[str], None],
    meter: progress.Meter | None,
) -> None:
    """Download @p size bytes of @p src from @p start into @p raw, CHUNK by CHUNK, resuming.

    Up to CONNECTIONS parts run at once where the source allows it. Each part is written once its
    request returned all of its bytes, and its number then goes into RAW.parts, so that an
    interrupted download fetches only the parts that are missing.
    """
    record = raw.with_name(raw.name + "s")
    count = -(-size // CHUNK)
    done = _parts_there(raw, size)
    add = meter.add if meter is not None else (lambda _n: None)
    if done:
        log(f"  {raw.name}: resuming, {len(done)} of {count} parts there")
    add(sum(min(CHUNK, size - n * CHUNK) for n in done))

    def part(n: int) -> tuple[int, bytes]:
        length = min(CHUNK, size - n * CHUNK)
        data = src.read_at(start + n * CHUNK, length)
        if len(data) != length:
            msg = f"part {n} of {raw.name}: {len(data)} of {length} bytes"
            raise OSError(msg)
        return n, data

    todo = iter([n for n in range(count) if n not in done])
    workers = CONNECTIONS if src.parallel else 1
    with (
        raw.open("r+b") as out,
        record.open("a", encoding="ascii") as parts,
        futures.ThreadPoolExecutor(workers) as pool,
    ):
        running: set[futures.Future[tuple[int, bytes]]] = set()
        try:
            while True:
                while len(running) < workers and (n := next(todo, None)) is not None:
                    running.add(pool.submit(part, n))
                if not running:
                    break
                finished, running = futures.wait(running, return_when=futures.FIRST_COMPLETED)
                for future in finished:
                    n, data = future.result()
                    out.seek(n * CHUNK)
                    out.write(data)
                    out.flush()
                    parts.write(f"{n}\n")
                    parts.flush()
                    add(len(data))
        except BaseException:
            for future in running:
                future.cancel()
            raise


def download_member(
    src: payload.Source,
    info: zipfile.ZipInfo,
    path: Path,
    log: Callable[[str], None] = print,
    meter: progress.Meter | None = None,
) -> None:
    """Download one zip member into @p path, checked against its CRC-32; keep it if it is there.

    Its bytes come in parallel range requests (_fetch_parts) into PATH.part, which an interrupted
    download resumes; a member that fails its CRC-32 is removed, parts and all.
    """
    if member_ok(path, info):
        log(f"  {info.filename}: already downloaded")
        if meter is not None:
            meter.add(info.compress_size)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_name(path.name + ".part")
    record = raw.with_name(raw.name + "s")
    _fetch_parts(src, _member_start(src, info), info.compress_size, raw, log=log, meter=meter)
    record.unlink(missing_ok=True)
    if info.compress_type == zipfile.ZIP_STORED:
        ok = member_ok(raw, info)
        if ok:
            raw.replace(path)
    else:
        unpacked = path.with_name(path.name + ".unpacked")
        ok = _inflate(raw, info, unpacked)
        if ok:
            unpacked.replace(path)
        unpacked.unlink(missing_ok=True)
    raw.unlink(missing_ok=True)
    if not ok:
        msg = f"{info.filename}: CRC/size mismatch after download (corrupt transfer?)"
        raise ValueError(msg)


def _inflate(raw: Path, info: zipfile.ZipInfo, path: Path) -> bool:
    """Inflate a deflated member's bytes from @p raw into @p path; tell whether its size and CRC-32 match."""
    inflater = zlib.decompressobj(-15)
    crc, written = 0, 0
    with raw.open("rb") as packed, path.open("wb") as out:
        while True:
            chunk = packed.read(CHUNK)
            data = inflater.decompress(chunk) if chunk else inflater.flush()
            crc = zlib.crc32(data, crc)
            written += len(data)
            out.write(data)
            if not chunk:
                break
    return written == info.file_size and crc == info.CRC


class BrotliReader(io.RawIOBase):
    """A brotli stream, decompressed as it is read: a few MB in memory whatever the image's size."""

    def __init__(self, source: IO[bytes], module: Any, chunk: int = 1 << 16) -> None:  # noqa: ANN401  # the brotli module has no types
        """Decompress @p source with @p module (the brotli package), reading @p chunk bytes at a time."""
        super().__init__()
        self._source = source
        self._decompressor = module.Decompressor()
        self._error = module.error
        self._chunk = chunk
        self._pending = b""
        self._offset = 0
        self._eof = False
        # brotli 1.2 bounds each call's output; an older one returns all of it.
        self._limited = hasattr(self._decompressor, "can_accept_more_data")

    def readable(self) -> bool:
        """Tell io that this stream can be read."""
        return True

    def _fill(self) -> None:
        try:
            if self._limited and not self._decompressor.can_accept_more_data():
                self._pending = self._decompressor.process(b"", output_buffer_limit=CHUNK)
            else:
                data = self._source.read(self._chunk)
                if not data:
                    if not self._decompressor.is_finished():
                        msg = "the brotli stream ends early"
                        raise ValueError(msg)
                    self._eof, self._pending, self._offset = True, b"", 0
                    return
                if self._limited:
                    self._pending = self._decompressor.process(data, output_buffer_limit=CHUNK)
                else:
                    self._pending = self._decompressor.process(data)
        except self._error as exc:
            msg = f"corrupt brotli data: {exc}"
            raise ValueError(msg) from exc
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        """Return up to @p size decompressed bytes (all that is left for -1); b"" at the end."""
        while self._offset >= len(self._pending) and not self._eof:
            self._fill()
        if size < 0:
            rest = [self._pending[self._offset :]]
            self._offset = len(self._pending)
            while not self._eof:
                self._fill()
                rest.append(self._pending)
                self._offset = len(self._pending)
            return b"".join(rest)
        data = self._pending[self._offset : self._offset + size]
        self._offset += len(data)
        return data


def brotli_module() -> Any | None:  # noqa: ANN401  # the brotli module has no types
    """Return the brotli package, None when this Python lacks it (plain python without uv)."""
    try:
        import brotli  # noqa: PLC0415  # optional: the app carries it, uv sync installs it
    except ImportError:
        return None
    return brotli


@contextlib.contextmanager
def decompressed(
    path: Path, package: Callable[[], Any] = brotli_module, which: Callable[[str], str | None] = shutil.which
) -> Generator[IO[bytes], None, None]:
    """Yield @p path's brotli stream decompressed: by the brotli package, else by the brotli command.

    @p package finds the package (None: this Python lacks it); the command is the fallback then.
    """
    module = package()
    if module is not None:
        with path.open("rb") as source:
            yield cast("IO[bytes]", BrotliReader(source, module))
        return
    command = which("brotli")
    if command is None:
        msg = (
            "decompressing the OTA needs the brotli package (the app carries it, uv sync installs it) "
            "or the brotli command"
        )
        raise SystemExit(msg)
    proc = subprocess.Popen(  # noqa: S603  # the brotli found on PATH, on a file of the OTA
        [command, "-d", "-c", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
    )
    stdout = cast("IO[bytes]", proc.stdout)  # stdout=PIPE
    try:
        yield stdout
        stdout.read()
    finally:
        stdout.close()
        code = proc.wait()
    if code != 0:
        msg = f"brotli failed on {path.name} ({code})"
        raise SystemExit(msg)


def rebuild_image(  # noqa: PLR0913  # the image; the decompressor's choice keyword-only for tests
    download: Path,
    name: str,
    out_path: Path,
    log: Callable[[str], None] = print,
    *,
    package: Callable[[], Any] = brotli_module,
    which: Callable[[str], str | None] = shutil.which,
) -> None:
    """Rebuild an ext4 image from NAME.new.dat.br and NAME.transfer.list.

    The brotli package decompresses it as a stream; without the package, the brotli command does.
    """
    transfer = (download / f"{name}.transfer.list").read_text(encoding="ascii")
    tmp = out_path.with_name(out_path.name + ".part")
    log(f">> {out_path.name} from {name}.new.dat.br")
    with decompressed(download / f"{name}.new.dat.br", package, which) as stream:
        with tmp.open("wb") as out:
            size = apply_transfer_list(transfer, stream, out)
        if stream.read(1):
            msg = f"{name}.new.dat.br holds more data than its transfer list places"
            raise ValueError(msg)
    with tmp.open("rb") as f:
        f.seek(0x438)  # ext4 superblock magic
        if f.read(2) != b"\x53\xef":
            msg = f"{out_path.name} is not an ext4 image"
            raise ValueError(msg)
    tmp.replace(out_path)
    log(f"  {out_path.name}: {size / 1e6:.0f} MB")


def sha256(path: Path) -> str:
    """Return a file's SHA-256, in hex."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def members_needed(copied: Mapping[str, str], block_images: Mapping[str, str]) -> Iterable[str]:
    """Yield the OTA members a set of copied files and block images needs."""
    yield from copied.values()
    for base in block_images.values():
        yield f"{base}.new.dat.br"
        yield f"{base}.transfer.list"


def extract(  # noqa: PLR0913  # the build, its OTA, the output and what to take; log keyword-only
    label: str,
    location: str,
    output: Path,
    copied: Mapping[str, str],
    block_images: Mapping[str, str],
    *,
    log: Callable[[str], None] = print,
) -> dict:
    """Extract a full block OTA's files into @p output.

    @p copied (output name -> member) as they are, @p block_images (output name -> base name)
    rebuilt from their transfer lists, and manifest.json with every file's SHA-256. The members
    stay under output/download and are fetched again only when missing or corrupt; a rebuilt image
    stays while the manifest says it is this build's.
    """
    output.mkdir(parents=True, exist_ok=True)
    download = output / "download"
    src = payload.open_source(location, log)
    everything = zip_infos(src)
    infos = {name: everything[name] for name in members_needed(copied, block_images)}
    log(f">> {label}: {sum(i.compress_size for i in infos.values()) / 1e9:.1f} GB of OTA members")
    # The downloads are most of it, up to DOWNLOADS of the progress; the rebuilt images have the rest.
    current = {"name": ""}
    meter = progress.Meter(
        sum(i.compress_size for i in infos.values()),
        lambda done, total: f"downloading {current['name']}: {progress.mib(done, total)}",
        end=DOWNLOADS,
        out=log,
    )
    for name, info in infos.items():
        current["name"] = name
        download_member(src, info, download / name, log, meter)
    for out_name, member in copied.items():
        shutil.copyfile(download / member, output / out_name)
    previous = {}
    if (output / "manifest.json").exists():
        old = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        previous = old["files"] if old.get("firmware") == label and old.get("source") == location else {}
    files = {name: sha256(output / name) for name in copied}
    for n, (out_name, base) in enumerate(block_images.items()):
        log(progress.line(f"rebuilding {out_name}", DOWNLOADS + (1 - DOWNLOADS) * n / max(len(block_images), 1)))
        path = output / out_name
        digest = sha256(path) if path.exists() else ""
        if previous.get(out_name) != digest or not digest:
            rebuild_image(download, base, path, log)
            digest = sha256(path)
        files[out_name] = digest
    manifest = {"schema": 1, "firmware": label, "source": location, "files": files}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    log(f">> {output}: {', '.join(files)}")
    return manifest

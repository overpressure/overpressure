#!/usr/bin/python3
# SPDX-License-Identifier: Unlicense
"""The installed system's updater: a newer release of this headset, fetched over its own network for the recovery.

It runs on the headset as /usr/bin/overpressure-update (build-userspace.sh installs this file), as root, with
Python's standard library alone: nothing of overpressure is installed there. Its steps, one at a time:

- check: the newest release on the headset's channel (its repository's releases; a beta follows betas, a stable
  release never gets one) that carries an update for this headset. Nothing is downloaded.
- download: that release's update, checked as the recovery checks it (update.sh) before anything of it runs, then
  the kernel files its manifest names and everything its build downloads, by the release's own prefetch from its
  tree, staged where the recovery installs it from (docs/internals/updates.md). A download that stopped goes on.
- install: the battery, the space for the build, the install request, and the restart into the recovery.
- status: where it stands, as status.json in the run folder says it for Overpressure Settings.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

#: The release feed: the headset's repository's releases, newest first (GitHub's API), unless the environment names
#: another feed of the same form (a development server; nothing in the image sets it).
FEED = "https://api.github.com/repos/{repository}/releases?per_page=30"
FEED_VARIABLE = "OVERPRESSURE_UPDATE_FEED"
#: A kernel release's file (overpressure/linux's releases, as the tree's kernel.json pins them).
KERNEL_URL = "https://github.com/{repository}/releases/download/{tag}/{name}"
#: The staged update, below the data partition's root, as overpressure-install reads it (UPDATE_DIR), and the
#: download in progress beside it, which becomes it once it is whole and checks.
STAGE = "var/lib/overpressure/update"
WORK = "var/lib/overpressure/update.part"
#: The recovery's build-info, as the recovery that built the installed system left it (overpressure-install build).
RECOVERY_RECORD = "var/lib/overpressure/recovery.json"
#: The update's three files, as update.py names them.
MANIFEST, SIGNATURE, TREE = "manifest.json", "manifest.json.sig", "tree.tar.gz"
#: The battery the recovery's install needs off the cable (overpressure-install's UPDATE_BATTERY), in per cent.
BATTERY = 40
#: Free space on the data partition: a download (the update and the build's downloads, about 3 GB) and the build
#: beside it (its host, its root and the image, about 15 GB, the downloads moved into it).
DOWNLOAD_SPACE = 20 << 30
BUILD_SPACE = 15 << 30
#: The notes' lines a status carries.
NOTES_LINES = 6
CHUNK = 1 << 20
TIMEOUT = 60
#: The states of a step that runs (status.json): its process still lives, or it stopped.
BUSY = frozenset({"checking", "downloading", "installing"})
#: How often a running download writes its status, in seconds.
STATUS_SECONDS = 1.0
_VERSION = re.compile(r"^v?(?P<release>\d+(?:\.\d+){1,2})(?:b(?P<beta>\d+))?(?:\.dev(?P<dev>\d+))?$")
_MIB = re.compile(r"(\d+) of (\d+) MiB")

type Version = tuple[tuple[int, ...], tuple[int, int], tuple[int, int]]
type Opener = Callable[[urllib.request.Request], IO[bytes]]


class Refused(Exception):  # noqa: N818  # a refusal with its reason, not an error of the program
    """A step this headset refuses, with the reason in one line the owner reads."""


class Unreachable(Refused):
    """The releases' feed can't be read: offline, say, or the server refused."""


def version_key(text: str) -> Version | None:
    """Return the order of the release @p text (2026.12.0b1.dev202612011200 < 2026.12.0b1 < 2026.12.0), or None."""
    match = _VERSION.match(text)
    if not match:
        return None
    release = tuple(int(n) for n in match["release"].split("."))
    release += (0,) * (3 - len(release))
    beta = (0, int(match["beta"])) if match["beta"] is not None else (1, 0)
    dev = (0, int(match["dev"])) if match["dev"] is not None else (1, 0)
    return release, beta, dev


def prerelease(text: str) -> bool:
    """Return whether the release @p text is a beta or a preview: its headset follows betas."""
    key = version_key(text)
    return key is not None and (key[1][0] == 0 or key[2][0] == 0)


@dataclass(frozen=True)
class Offer:
    """A newer release that carries an update for this headset."""

    version: str
    title: str
    notes: str  #: its notes' first lines
    url: str  #: the update's download
    bytes: int  #: the update's size (the build's downloads come on top)
    page: str = ""  #: the release's page


def newest(releases: list[dict[str, Any]], installed: str, codename: str) -> Offer | None:
    """Return the newest release in @p releases (the feed) newer than @p installed with an update for @p codename.

    A headset on a beta or a preview takes betas and stable releases; one on a stable release only stable ones.
    """
    own = version_key(installed)
    if own is None:
        msg = f"the installed release {installed} has no version this updater reads"
        raise Refused(msg)
    best: tuple[Version, Offer] | None = None
    for release in releases:
        version = str(release.get("tag_name", "")).removeprefix("v")
        key = version_key(version)
        if key is None or release.get("draft") or key <= own:
            continue
        if (release.get("prerelease") or prerelease(version)) and not prerelease(installed):
            continue
        name = f"{codename}-{version}.update.tar"
        asset = next((a for a in release.get("assets", ()) if a.get("name") == name), None)
        if asset is None or (best is not None and key <= best[0]):
            continue
        notes = "\n".join(line.rstrip() for line in str(release.get("body") or "").strip().splitlines()[:NOTES_LINES])
        offer = Offer(
            version=version,
            title=str(release.get("name") or version),
            notes=notes,
            url=str(asset["browser_download_url"]),
            bytes=int(asset.get("size", 0)),
            page=str(release.get("html_url", "")),
        )
        best = key, offer
    return best[1] if best else None


def shell_values(text: str) -> dict[str, str]:
    """Return the NAME=value lines of a headset's values (etc/overpressure/headset), quotes taken off."""
    return {name: value.strip("\"'") for name, value in re.findall(r"^([A-Z][A-Z0-9_]*)=(\S*)$", text, re.MULTILINE)}


@dataclass(frozen=True)
class Paths:
    """Where the updater reads and writes, on the headset (a test moves them all below one folder)."""

    release: Path = Path("/usr/lib/overpressure/release.json")
    key: Path = Path("/etc/overpressure/update.pub")
    values: Path = Path("/etc/overpressure/headset")
    checks: Path = Path("/usr/libexec/overpressure/update.sh")
    data: Path = Path("/data")
    run: Path = Path("/run/overpressure/update")
    power: Path = Path("/sys/class/power_supply")

    @classmethod
    def below(cls, root: Path) -> Paths:
        """Return the same paths below @p root."""
        return cls(**{name: root / path.as_posix().lstrip("/") for name, path in asdict(cls()).items()})


def _urlopen(request: urllib.request.Request) -> IO[bytes]:
    return urllib.request.urlopen(request, timeout=TIMEOUT)  # noqa: S310  # https URLs of the feed and its releases


@dataclass
class Updater:
    """The updater's steps, with what they touch passed in (the headset's paths, the network, programs, the clock)."""

    paths: Paths = field(default_factory=Paths)
    opener: Opener = _urlopen
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    environ: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    clock: Callable[[], float] = time.time
    python: str = sys.executable
    alive: Callable[[int], bool] = lambda pid: Path(f"/proc/{pid}").is_dir()
    free: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free
    written: float = field(default=0.0, init=False)

    # -- where things are -------------------------------------------------------------------------------------

    @property
    def stage(self) -> Path:
        """Return the staged update's folder."""
        return self.paths.data / STAGE

    @property
    def work(self) -> Path:
        """Return the download's folder while it runs."""
        return self.paths.data / WORK

    def release(self) -> dict[str, str]:
        """Return the installed release's record (build-userspace.sh writes it into the image)."""
        try:
            record = json.loads(self.paths.release.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            msg = f"this system has no release record ({self.paths.release}): a computer updates it"
            raise Refused(msg) from error
        if not isinstance(record, dict) or not all(record.get(name) for name in ("headset", "version", "repository")):
            msg = f"the release record {self.paths.release} names no headset, version and repository"
            raise Refused(msg)
        return {name: str(value) for name, value in record.items()}

    def headset_dir(self, codename: str) -> str:
        """Return the headset's folder in an update's tree (its values' OP_HEADSET_DIR, else devices/CODENAME)."""
        with contextlib.suppress(OSError):
            folder = shell_values(self.paths.values.read_text(encoding="utf-8")).get("OP_HEADSET_DIR", "")
            if folder:
                return folder
        return f"devices/{codename}"

    def recovery_version(self) -> str:
        """Return the overpressure release of the recovery that built the installed system, "" when unknown."""
        try:
            record = json.loads((self.paths.data / RECOVERY_RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return str(record.get("overpressure", "")) if isinstance(record, dict) else ""

    # -- status -----------------------------------------------------------------------------------------------

    def write_status(self, state: str, **values: object) -> None:
        """Write status.json: @p state, @p values, the installed release and the step's process, whole or not at all."""
        status = {
            "state": state,
            "installed": self.release_or_none().get("version", ""),
            "time": int(self.clock()),
            "pid": os.getpid(),
            **values,
        }
        self.paths.run.mkdir(parents=True, exist_ok=True)
        part = self.paths.run / "status.json.part"
        part.write_text(json.dumps(status, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        part.replace(self.paths.run / "status.json")
        self.written = self.clock()

    def release_or_none(self) -> dict[str, str]:
        """Return the release record, or nothing when there is none."""
        try:
            return self.release()
        except Refused:
            return {}

    def status(self) -> dict[str, Any]:
        """Return where the updater stands, without writing anything (the session's user reads it too).

        The last step's status.json, where a step that ended without its last word (stopped, its process gone) has
        failed; without one (after a restart) or when it says idle, the update staged on the data partition, if any.
        """
        status: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            read = json.loads((self.paths.run / "status.json").read_text(encoding="utf-8"))
            status = read if isinstance(read, dict) else {}
        if status.get("state") in BUSY and not self.alive(int(status.get("pid", 0))):
            status |= {"state": "failed", "reason": "the step stopped before its end: try again to go on"}
        if status.get("state", "idle") == "idle":
            staged = self.staged()
            if staged:
                status |= {"state": "ready", "available": {"version": staged}}
        installed = self.release_or_none().get("version", "")
        return {"state": "idle", **status, "installed": installed}

    # -- checks -----------------------------------------------------------------------------------------------

    def checked(self, folder: Path, codename: str) -> str:
        """Return the version of the update in @p folder once update.sh's update_check passes; refuse otherwise."""
        done = self.run(
            ["sh", "-c", '. "$0" && update_check "$1" "$2" "$3"', self.paths.checks, folder, self.paths.key, codename],
            capture_output=True,
            text=True,
            check=False,
        )
        words = done.stdout.strip().splitlines()[-1:] or [done.stderr.strip() or "the update's check failed"]
        if done.returncode != 0:
            raise Refused(words[0])
        return words[0].split()[-1]

    def staged(self) -> str:
        """Return the version of the update staged for the recovery, "" when none is staged whole and checked."""
        record = self.release_or_none()
        if not record or not (self.stage / MANIFEST).is_file():
            return ""
        try:
            return self.checked(self.stage, record["headset"])
        except Refused:
            return ""

    def battery_low(self) -> bool:
        """Return whether a battery is below BATTERY per cent and nothing charges it (overpressure-install's test)."""
        for supply in sorted(self.paths.power.glob("*")):
            try:
                if (supply / "type").read_text(encoding="ascii").strip() != "Battery":
                    continue
                capacity = int((supply / "capacity").read_text(encoding="ascii"))
            except (OSError, ValueError):
                continue
            with contextlib.suppress(OSError):
                if (supply / "status").read_text(encoding="ascii").strip() in {"Charging", "Full"}:
                    continue
            if capacity < BATTERY:
                return True
        return False

    def need_space(self, needed: int, what: str) -> None:
        """Refuse when the data partition has less than @p needed bytes free for @p what."""
        free = self.free(self.paths.data)
        if free < needed:
            msg = f"{what} needs about {needed >> 30} GB free on the headset, {free >> 30} GB are: make room, try again"
            raise Refused(msg)

    # -- steps ------------------------------------------------------------------------------------------------

    def check(self) -> Offer | None:
        """Find the newest release for this headset on its channel; write status available, or idle when current."""
        record = self.release()
        self.write_status("checking")
        url = self.environ.get(FEED_VARIABLE) or FEED.format(repository=record["repository"])
        request = urllib.request.Request(  # noqa: S310  # the feed's https URL, or a development feed by choice
            url, headers={"Accept": "application/vnd.github+json", "User-Agent": "overpressure-update"}
        )
        try:
            with self.opener(request) as response:
                releases = json.loads(response.read())
        except OSError as error:
            msg = f"the releases could not be read ({error})"
            raise Unreachable(msg) from error
        except ValueError as error:
            msg = f"the releases could not be read ({error})"
            raise Refused(msg) from error
        if not isinstance(releases, list):
            msg = "the releases' feed holds no list of releases"
            raise Refused(msg)
        offer = newest(releases, record["version"], record["headset"])
        if offer is None:
            self.write_status("idle", current=True)
        elif self.staged() == offer.version:
            self.write_status("ready", available=asdict(offer))
        else:
            self.write_status("available", available=asdict(offer))
        return offer

    def download(self) -> str:
        """Download and stage the newest release's update; return its version ("" when the headset is current)."""
        offer = self.check()
        if offer is None:
            return ""
        if self.staged() == offer.version:
            return offer.version
        record = self.release()
        codename, flavour = record["headset"], record.get("flavour", "")
        self.need_space(DOWNLOAD_SPACE, "the download and the build")
        work = self.work
        if (work / "version").is_file() and (work / "version").read_text(encoding="utf-8").strip() != offer.version:
            shutil.rmtree(work)  # a download of another release that stopped
        work.mkdir(parents=True, exist_ok=True)
        (work / "version").write_text(f"{offer.version}\n", encoding="utf-8")
        offered = asdict(offer)
        manifest = self.signed(offer, work, codename)
        tree = work / "tree"
        shutil.rmtree(tree, ignore_errors=True)
        tree.mkdir()
        with tarfile.open(work / TREE) as archive:
            archive.extractall(tree, filter="data")
        folder = self.headset_dir(codename)
        self.kernel(manifest, json.loads((tree / folder / "kernel.json").read_text(encoding="utf-8")), work, offered)
        self.prefetch(tree, folder, work / "cache", flavour, offered)
        self.lay_out(work / "cache", work / "prefetch")
        (work / "flavour").write_text(f"{flavour or 'steamos'}\n", encoding="utf-8")
        for leftover in (work / "cache", tree):
            shutil.rmtree(leftover)
        for leftover in (work / "update.tar", work / "version"):
            leftover.unlink()
        self.checked(work, codename)
        if self.stage.exists():
            shutil.rmtree(self.stage)
        work.rename(self.stage)
        self.write_status("ready", available=offered)
        return offer.version

    def signed(self, offer: Offer, work: Path, codename: str) -> dict[str, Any]:
        """Download @p offer's update into @p work; return its manifest once it checks and this recovery takes it."""
        asset = work / "update.tar"
        self.fetch(offer.url, asset, offer.bytes, lambda d, t: self.progress(asdict(offer), "update", d, t))
        self.unpack(asset, work)
        if self.checked(work, codename) != offer.version:
            msg = f"the update's manifest names another release than {offer.version}"
            raise Refused(msg)
        manifest = json.loads((work / MANIFEST).read_text(encoding="utf-8"))
        needs, have = str(manifest.get("recovery", "")), self.recovery_version()
        needed, held = version_key(needs), version_key(have)
        if needed is None or held is None or held < needed:
            msg = f"this update needs overpressure's recovery {needs} or newer, the headset's is {have or 'older'}: "
            raise Refused(msg + "a computer installs it")
        return manifest

    def kernel(self, manifest: dict[str, Any], pin: dict[str, Any], work: Path, offered: dict[str, Any]) -> None:
        """Download the kernel files @p manifest names from the kernel release @p pin names, each checked."""
        kernel = work / "kernel"
        kernel.mkdir(exist_ok=True)
        for name, sha in sorted(manifest.get("kernel", {}).items()):
            if PurePosixPath(name).name != name or name.startswith("."):
                msg = f"the update's kernel file {name} is no plain name"
                raise Refused(msg)
            if not (kernel / name).is_file() or sha256(kernel / name) != sha:
                (kernel / name).unlink(missing_ok=True)
                url = KERNEL_URL.format(repository=pin["repository"], tag=pin["tag"], name=name)
                self.fetch(url, kernel / name, 0, lambda d, t: self.progress(offered, "kernel", d, t))
            if sha256(kernel / name) != sha:
                (kernel / name).unlink()
                msg = f"the kernel file {name} is not the one the update names"
                raise Refused(msg)

    def install(self) -> str:
        """Request the staged update's install and restart into the recovery, which installs it; return its version."""
        version = self.staged()
        if not version:
            msg = "no update is downloaded: check for updates and download one first"
            raise Refused(msg)
        if self.battery_low():
            msg = f"the battery is below {BATTERY} %: charge the headset or plug it in, then try again"
            raise Refused(msg)
        self.need_space(BUILD_SPACE, "the install")
        (self.stage / "request").write_bytes(b"")
        self.write_status("installing", available={"version": version})
        if hasattr(os, "sync"):  # Linux's; a computer's tests have none on Windows
            os.sync()
        self.run(["systemctl", "reboot", "--reboot-argument=recovery"], check=True)
        return version

    # -- downloads --------------------------------------------------------------------------------------------

    def progress(self, offer: dict[str, Any], part: str, done: int, total: int) -> None:
        """Write the download's status, at most every STATUS_SECONDS (and at each part's end)."""
        if done < total and self.clock() - self.written < STATUS_SECONDS:
            return
        self.write_status("downloading", available=offer, part=part, done=done, total=total)

    def fetch(self, url: str, path: Path, size: int, report: Callable[[int, int], None]) -> None:
        """Download @p url to @p path, going on from what a stopped download left; @p size is its length, 0 unknown."""
        have = path.stat().st_size if path.is_file() else 0
        if size and have == size:
            report(have, size)
            return
        if size and have > size:
            path.unlink()
            have = 0
        headers = {"User-Agent": "overpressure-update"}
        if have:
            headers["Range"] = f"bytes={have}-"
        request = urllib.request.Request(url, headers=headers)  # noqa: S310  # the release's https download
        try:
            with self.opener(request) as response:
                if have and getattr(response, "status", 200) != 206:  # noqa: PLR2004  # Partial Content
                    have = 0  # the server sends it whole
                total = size or have + int(getattr(response, "headers", {}).get("Content-Length", 0) or 0)
                with path.open("ab" if have else "wb") as out:
                    done = have
                    while chunk := response.read(CHUNK):
                        out.write(chunk)
                        done += len(chunk)
                        report(done, max(total, done))
        except OSError as error:
            msg = f"the download stopped ({error}): try again to go on"
            raise Refused(msg) from error
        if size and path.stat().st_size != size:
            msg = f"the download of {path.name} ended at {path.stat().st_size} of {size} bytes: try again to go on"
            raise Refused(msg)

    @staticmethod
    def unpack(asset: Path, folder: Path) -> None:
        """Unpack the update's three files from @p asset into @p folder, and nothing else."""
        names = {MANIFEST, SIGNATURE, TREE}
        try:
            with tarfile.open(asset) as archive:
                members = [m for m in archive.getmembers() if m.name in names and m.isfile()]
                if {m.name for m in members} != names:
                    msg = "the update file does not hold a manifest, its signature and a tree"
                    raise Refused(msg)
                archive.extractall(folder, members=members, filter="data")
        except tarfile.TarError as error:
            asset.unlink()
            msg = f"the update file is no update ({error}): try again"
            raise Refused(msg) from error

    def prefetch(self, tree: Path, folder: str, cache: Path, flavour: str, offer: dict[str, Any]) -> None:
        """Download everything the release's build takes, by the release's own prefetch (its tree's overpressure)."""
        # Unbuffered (-u): its progress lines come through the pipe as it prints them, not in lumps at its end.
        argv = [self.python, "-u", "-m", "overpressure.prefetch", "fetch", str(tree / folder), str(cache)]
        if flavour:
            argv += ["--flavour", flavour]
        env = {**self.environ, "PYTHONPATH": str(tree)}
        # Its size is known once it has looked at what is missing: until then the page shows the part without a size.
        self.write_status("downloading", available=offer, part="packages", done=0, total=0)
        last = ""
        with subprocess.Popen(  # noqa: S603  # this Python, the release's checked tree
            argv,
            cwd=tree,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as child:
            for line in child.stdout or ():
                last = line.strip() or last
                found = _MIB.search(line)
                if found:
                    self.progress(offer, "packages", int(found[1]) << 20, int(found[2]) << 20)
        if child.returncode != 0:
            msg = f"downloading the release's packages failed ({last}): try again to go on"
            raise Refused(msg)

    @staticmethod
    def lay_out(cache: Path, prefetch: Path) -> None:
        """Link the prefetch's files (its manifest.txt) into @p prefetch, laid out as the build's folder takes them.

        The cache keeps a package epoch's ":" as "%3A" (a computer's cache, readable on Windows); the build wants
        the real names. Links on one file system: nothing is copied.
        """
        shutil.rmtree(prefetch, ignore_errors=True)
        for name in (cache / "manifest.txt").read_text(encoding="utf-8").split():
            if name.startswith("/") or ".." in PurePosixPath(name).parts:
                msg = f"the prefetch names {name}, outside its folder"
                raise Refused(msg)
            source = cache / name.replace(":", "%3A")
            if not source.is_file():
                source = cache / name
            target = prefetch / name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, target)


def sha256(path: Path) -> str:
    """Return @p path's SHA-256."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


@contextlib.contextmanager
def one_at_a_time(run: Path) -> Generator[None, None, None]:
    """Hold the updater's lock while a step runs: a second step refuses."""
    run.mkdir(parents=True, exist_ok=True)
    with (run / "lock").open("w") as lock:
        if sys.platform != "win32":  # the headset's Linux; a computer's tests take no lock
            import fcntl  # noqa: PLC0415  # Linux's alone

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                msg = "another step of the updater runs"
                raise Refused(msg) from error
        yield


def main(argv: Sequence[str] | None = None, updater: Updater | None = None) -> int:
    """Run a step: check, download, install or status (docs/internals/updates.md, "The updater")."""
    ap = argparse.ArgumentParser(prog="overpressure-update", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("step", choices=("check", "download", "install", "status"))
    ap.add_argument(
        "--scheduled", action="store_true", help="a check the timer starts: a failure leaves the status as it was"
    )
    args = ap.parse_args(argv)
    updater = updater or Updater()
    if args.step == "status":
        print(json.dumps(updater.status(), indent=1, sort_keys=True))
        return 0
    try:
        # Refused here, while another step runs, nothing is written: the running step's status stays.
        with one_at_a_time(updater.paths.run):
            step(updater, args.step, scheduled=args.scheduled)
    except Refused as refusal:
        print(f"overpressure-update: {refusal}", file=sys.stderr)
        # The timer's check offline: nothing for the owner to do, so no failed unit (a degraded system) for it.
        if args.scheduled and args.step == "check" and isinstance(refusal, Unreachable):
            return 0
        return 1
    return 0


def step(updater: Updater, name: str, *, scheduled: bool = False) -> None:
    """Run the step @p name; a refusal is written into the status, but a @p scheduled check's leaves it as it was."""
    status = updater.paths.run / "status.json"
    before = status.read_bytes() if status.is_file() else None
    try:
        if name == "check":
            offer = updater.check()
            print(f"newer: {offer.version} ({offer.title})" if offer else "current")
        elif name == "download":
            version = updater.download()
            print(f"ready: {version}" if version else "current")
        else:
            print(f"installing: {updater.install()}")
    except Refused as refusal:
        with contextlib.suppress(OSError):
            if scheduled and name == "check":  # offline now and then: nothing for the owner to do
                if before is None:
                    status.unlink(missing_ok=True)
                else:
                    status.write_bytes(before)
            else:
                updater.write_status("failed", reason=str(refusal), step=name)
        raise


if __name__ == "__main__":
    sys.exit(main())
